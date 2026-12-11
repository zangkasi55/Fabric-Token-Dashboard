"""Idempotent Fabric deployment: Eventhouse -> dedicated KQL database -> tables -> Real-Time Dashboard.

Reuse rules: an item is reused only when its exact type and display name match AND it is recorded in
local state or carries this deployment's marker in its description. A same-named item without either is
an unrelated item and is never modified. Permissions are never changed.
"""

import hashlib
import json
import time

from .errors import ConfigError, ConflictError, SafetyError, TokenDashboardError
from .fabric import inline_part
from .kusto import ensure_tables, validate_query_uri

DASHBOARD_PART = "RealTimeDashboard.json"


def marker(config):
    return f"[token-dashboard:{config.deployment_name}]"


def describe(kind, config):
    return (f"{kind} for the AI token usage dashboard ({config.mode}). "
            f"Managed by the token-dashboard installer. {marker(config)}")


def pick_item(items, name, state_id, mark, kind, log):
    """Return (item, how) where how is 'state', 'marker' or 'absent'."""
    if state_id:
        by_id = next((i for i in items if str(i.get("id", "")).lower() == state_id.lower()), None)
        if by_id is not None:
            if by_id.get("displayName") != name:
                raise ConflictError(f"The {kind} recorded in local state is now named "
                                    f"'{by_id.get('displayName')}', not '{name}'. Rename it back or update "
                                    "config.json; nothing was changed.")
            return by_id, "state"
        log.warn(f"The {kind} recorded in local state no longer exists (drift); looking it up by name")
    same = [i for i in items if str(i.get("displayName", "")).lower() == name.lower()]
    for item in same:
        if item.get("displayName") == name and mark in str(item.get("description") or ""):
            return item, "marker"
    if same:
        raise ConflictError(f"A {kind} named '{name}' already exists but is not managed by this deployment. "
                            "Choose another name in config.json; the existing item was not modified.")
    return None, "absent"


def load_make_dashboard():
    try:
        from .dashboard import make_dashboard  # noqa: PLC0415 - lazy: owned by a separate module
    except ModuleNotFoundError as exc:
        if exc.name in ("token_dashboard.dashboard", __package__ + ".dashboard"):
            raise TokenDashboardError("token_dashboard/dashboard.py is missing from this package") from None
        raise
    return make_dashboard


def dashboard_definition(make_dashboard, query_uri, database_id, workspace_id, config):
    try:
        doc = make_dashboard(query_uri, database_id, workspace_id, config.dashboard_title, config.min_team_users)
    except (ValueError, TypeError) as exc:
        raise TokenDashboardError(f"Dashboard definition rejected its inputs: {exc}") from None
    if not isinstance(doc, dict):
        raise TokenDashboardError("make_dashboard() must return a dict")
    canonical = json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return {"parts": [inline_part(DASHBOARD_PART, doc)]}, digest


def wait_for_database(fabric, workspace_id, database_id, sleep=time.sleep, attempts=20, delay=6.0):
    for attempt in range(attempts):
        db = fabric.get_item(workspace_id, "kqlDatabases", database_id)
        props = (db or {}).get("properties") or {}
        if db and props.get("queryServiceUri"):
            return db
        if attempt + 1 < attempts:
            sleep(delay)
    raise TokenDashboardError("The KQL database has no query URI yet; rerun the same command in a few minutes")


def check_workspace(fabric, config):
    ws = fabric.get_workspace(config.workspace_id)
    if not isinstance(ws, dict) or not ws.get("capacityId"):
        raise ConfigError("The Fabric workspace is not assigned to a capacity; assign a Fabric (F/P/trial) "
                          "capacity first. Nothing was created.")
    return ws


def source_fingerprint(config):
    if config.sample:
        return "sample"
    text = f"{config.la_workspace_id}|{config.apim_resource_id}".lower()
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def binding(config):
    """What a deployment state is bound to. Credentials (client IDs/secrets) are deliberately excluded so
    they can be rotated; changing tenant, workspace, item names or the APIM source needs fresh state."""
    return {"tenant_id": config.tenant_id, "workspace_id": config.workspace_id, "mode": config.mode,
            "eventhouse_name": config.eventhouse_name, "database_name": config.database_name,
            "source_fingerprint": source_fingerprint(config)}


def check_state_binding(state, config):
    if not state:
        return
    if state.get("mode") and state["mode"] != config.mode:
        raise SafetyError("Local state belongs to the other (sample/live) mode; refusing to mix them")
    for key, want in binding(config).items():
        have = state.get(key)
        if have is not None and str(have).lower() != str(want).lower():
            raise ConflictError(f"Local state for '{config.deployment_name}' is bound to a different {key} than "
                                "config.json. A different tenant, workspace, item name or APIM source needs a new "
                                "deployment_name or --state-dir (credential changes alone are fine). "
                                "Nothing was changed.")


_check_state_binding = check_state_binding


def ensure_deployment(config, fabric, store, kusto_factory, log, make_dashboard=None, sleep=time.sleep):
    state = store.load()
    check_state_binding(state, config)
    state.update(binding(config))
    mark = marker(config)
    ws_id = config.workspace_id

    log.step("Checking workspace capacity")
    check_workspace(fabric, config)

    log.step(f"Eventhouse '{config.eventhouse_name}'")
    eh, how = pick_item(fabric.list_items(ws_id, "Eventhouse"), config.eventhouse_name,
                        state.get("eventhouse_id"), mark, "Eventhouse", log)
    if eh is None:
        eh = fabric.create_item(ws_id, "eventhouses", {"displayName": config.eventhouse_name,
                                                       "description": describe("Eventhouse", config)})
        how = "created"
    if not isinstance(eh, dict) or not eh.get("id"):
        raise TokenDashboardError("Fabric did not return the Eventhouse ID; rerun to resume")
    log.ok(f"Eventhouse {how}")
    state["eventhouse_id"] = eh["id"]
    store.save(state)

    log.step(f"KQL database '{config.database_name}'")
    db, how = pick_item(fabric.list_items(ws_id, "KQLDatabase"), config.database_name,
                        state.get("database_id"), mark, "KQL database", log)
    if db is None:
        db = fabric.create_item(ws_id, "kqlDatabases", {
            "displayName": config.database_name,
            "description": describe("KQL database", config),
            "creationPayload": {"databaseType": "ReadWrite", "parentEventhouseItemId": eh["id"]},
        })
        how = "created"
    if not isinstance(db, dict) or not db.get("id"):
        raise TokenDashboardError("Fabric did not return the KQL database ID; rerun to resume")
    full = wait_for_database(fabric, ws_id, db["id"], sleep=sleep)
    props = full.get("properties") or {}
    if str(props.get("parentEventhouseItemId", "")).lower() != eh["id"].lower():
        raise ConflictError("The KQL database belongs to a different Eventhouse; nothing was changed")
    if str(props.get("databaseType", "ReadWrite")).lower() != "readwrite":
        raise ConflictError("The KQL database is not a ReadWrite database; nothing was changed")
    query_uri = validate_query_uri(props.get("queryServiceUri"))
    log.ok(f"KQL database {how}")
    state.update({"database_id": db["id"], "database_name": config.database_name, "query_uri": query_uri})
    store.save(state)

    log.step("Tables (create-merge, schema verified)")
    kusto = kusto_factory(query_uri, config.database_name)
    ensure_tables(kusto)
    log.ok("Tables ready: TokenUsageDaily, TokenUsageDaily_Staging, TokenUsageLoadLog")

    log.step(f"Real-Time Dashboard '{config.dashboard_name}'")
    make_dashboard = make_dashboard or load_make_dashboard()
    definition, digest = dashboard_definition(make_dashboard, query_uri, db["id"], ws_id, config)
    dash, how = pick_item(fabric.list_items(ws_id, "KQLDashboard"), config.dashboard_name,
                          state.get("dashboard_id"), mark, "Real-Time Dashboard", log)
    if dash is None:
        dash = fabric.create_item(ws_id, "kqlDashboards", {"displayName": config.dashboard_name,
                                                           "description": describe("Real-Time Dashboard", config),
                                                           "definition": definition})
        if not isinstance(dash, dict) or not dash.get("id"):
            raise TokenDashboardError("Fabric did not return the dashboard ID; rerun to resume")
        log.ok("Dashboard created")
    elif how == "marker" or state.get("dashboard_definition_sha256") != digest:
        fabric.update_definition(ws_id, "kqlDashboards", dash["id"], definition)
        log.ok("Dashboard definition updated")
    else:
        log.ok("Dashboard unchanged")
    state.update({"dashboard_id": dash["id"], "dashboard_definition_sha256": digest})
    return store.save(state), kusto


def resolve_existing(config, fabric, store, log):
    """Read-only lookup used by refresh when local state is missing. Never creates anything."""
    state = store.load()
    check_state_binding(state, config)
    if state.get("database_id") and state.get("query_uri"):
        state.update(binding(config))
        return store.save(state)
    mark = marker(config)
    eh, _ = pick_item(fabric.list_items(config.workspace_id, "Eventhouse"), config.eventhouse_name,
                      state.get("eventhouse_id"), mark, "Eventhouse", log)
    db, _ = pick_item(fabric.list_items(config.workspace_id, "KQLDatabase"), config.database_name,
                      state.get("database_id"), mark, "KQL database", log)
    if not eh or not db:
        raise TokenDashboardError("This deployment is not installed yet; run 'python install.py install' first")
    full = fabric.get_item(config.workspace_id, "kqlDatabases", db["id"]) or {}
    props = full.get("properties") or {}
    if str(props.get("parentEventhouseItemId", "")).lower() != eh["id"].lower():
        raise ConflictError("The KQL database belongs to a different Eventhouse; nothing was changed")
    state.update(binding(config))
    state.update({"eventhouse_id": eh["id"], "database_id": db["id"],
                  "query_uri": validate_query_uri(props.get("queryServiceUri"))})
    return store.save(state)
