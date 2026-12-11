"""Non-writing readiness checks. Only GETs, Kusto .show/read queries and count-only Log Analytics queries."""

import time

from .auth import FABRIC_SCOPE, CredentialSet
from .deploy import check_workspace, load_make_dashboard, marker, pick_item
from .errors import ConflictError, TokenDashboardError
from .fabric import FabricClient
from .graph import GraphDirectory
from .ingest import LogAnalyticsSource
from .kusto import KustoClient, validate_query_uri, verify_schema
from .mapping import Mappings
from .privacy import load_pseudonymizer

PASS, WARN, FAIL, INFO = "PASS", "WARN", "FAIL", "INFO"


class _QuietLog:
    def warn(self, msg):
        pass


class Report:
    def __init__(self, log):
        self.log = log
        self.items = []

    def add(self, level, name, detail=""):
        self.items.append((level, name, detail))
        self.log.info(f"[{level}] {name}" + (f": {detail}" if detail else ""))

    @property
    def failed(self):
        return any(level == FAIL for level, _, _ in self.items)


def _check(report, name, fn, ok_detail=""):
    try:
        value = fn()
        report.add(PASS, name, ok_detail if not callable(ok_detail) else ok_detail(value))
        return value
    except TokenDashboardError as exc:
        report.add(FAIL, name, str(exc))
        return None


def run_doctor(config, env, transport, log, offline=False, sleep=time.sleep):
    report = Report(log)
    report.add(PASS, "Config", f"{config.mode} deployment '{config.deployment_name}'")
    for role in config.required_roles():
        ident = config.identity_for(role)
        if ident.type == "managed_identity":
            report.add(INFO, f"Identity {role}", "managed identity (works only on an Azure host with IMDS)")
        elif env.get(ident.client_secret_env):
            report.add(PASS, f"Identity {role}", f"{ident.client_secret_env} is set")
        else:
            report.add(FAIL, f"Identity {role}", f"environment variable {ident.client_secret_env} is not set")
    _check(report, "Pseudonymization key", lambda: load_pseudonymizer(config, env),
           "built-in sample key" if config.sample else f"{config.pseudonym_key_env} is valid")
    if not config.sample:
        maps = _check(report, "Mapping files", lambda: Mappings.from_config(config),
                      lambda m: f"{len(m.agent_map)} agent(s), {len(m.team_map)} user team(s), "
                                f"{len(m.department_map)} department mapping(s)")
        if maps is not None and not maps.agent_map:
            report.add(WARN, "Agent map", "empty; every APIM subscription will show as 'Unmapped agent'")
        if config.attribution.enabled:
            report.add(INFO, "User attribution", f"BackendRequestHeaders['{config.attribution.backend_header}'] "
                       f"for API IDs {', '.join(config.attribution.trusted_api_ids)}")
        else:
            report.add(INFO, "User attribution", "off (all usage shows with an empty UserKey)")
        if not config.graph_enabled:
            report.add(INFO, "Graph", "disabled; teams come from team_map_csv or 'Unmapped team'")
    _check(report, "Dashboard module", load_make_dashboard)
    if offline:
        report.add(INFO, "Network checks", "skipped (--offline)")
        return report

    creds = CredentialSet(config, env, transport, sleep=sleep)
    fabric_cred = _check(report, "Fabric token", lambda: (creds.get("fabric").get_token(FABRIC_SCOPE), creds.get("fabric"))[1])
    if fabric_cred is not None:
        fabric = FabricClient(transport, fabric_cred, sleep=sleep)
        if _check(report, "Fabric workspace", lambda: check_workspace(fabric, config), "capacity assigned") is not None:
            mark = marker(config)
            found = {}
            for item_type, name, label in (("Eventhouse", config.eventhouse_name, "Eventhouse"),
                                           ("KQLDatabase", config.database_name, "KQL database"),
                                           ("KQLDashboard", config.dashboard_name, "Real-Time Dashboard")):
                try:
                    item, how = pick_item(fabric.list_items(config.workspace_id, item_type), name, None, mark,
                                          label, _QuietLog())
                    found[item_type] = item
                    report.add(PASS if item else INFO, label,
                               "managed by this deployment" if item else "not created yet")
                except ConflictError as exc:
                    report.add(FAIL, label, str(exc))
                except TokenDashboardError as exc:
                    report.add(FAIL, label, str(exc))
            db = found.get("KQLDatabase")
            if db:
                def _schema():
                    full = fabric.get_item(config.workspace_id, "kqlDatabases", db["id"]) or {}
                    uri = validate_query_uri((full.get("properties") or {}).get("queryServiceUri"))
                    kusto = KustoClient(transport, fabric_cred, uri, config.database_name, config.kusto_audience,
                                        sleep=sleep)
                    verify_schema(kusto)
                _check(report, "Eventhouse tables", _schema, "schema matches")
    if not config.sample:
        monitor = _check(report, "Log Analytics identity", lambda: creds.get("monitor"))
        if monitor is not None:
            source = LogAnalyticsSource(transport, monitor, config.la_workspace_id, config.apim_resource_id,
                                        config.attribution, sleep=sleep)
            counts = _check(report, "Log Analytics read (last 1 day, counts only)", source.probe)
            for row in counts or []:
                level = WARN if not row.get("Records") else INFO
                detail = f"{row.get('Records', 0)} record(s)"
                if "WithBackendUserHeader" in row:
                    detail += f", {row.get('WithBackendUserHeader', 0)} with the backend user header"
                    if row.get("Records") and not row.get("WithBackendUserHeader"):
                        level = WARN
                report.add(level, f"Source {row.get('Table')}", detail)
        if config.graph_enabled:
            graph_cred = _check(report, "Graph identity", lambda: creds.get("graph"))
            if graph_cred is not None:
                _check(report, "Graph User.Read.All probe",
                       lambda: GraphDirectory(transport, graph_cred, config.graph_max_users, sleep=sleep).probe())
    report.add(INFO, "Kusto write permission", "not probed (doctor never writes); install verifies by running "
               ".create-merge. Workspace Contributor or higher inherits database admin on the Eventhouse.")
    return report
