"""Configuration loading and validation. The config file holds non-secret IDs only."""

import copy
import json
import os
import re
from dataclasses import dataclass, field

from .errors import ConfigError

UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
DEPLOYMENT_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,38}[a-z0-9]$")
KUSTO_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
DISPLAY_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.()-]{0,99}$")
ENV_NAME_RE = re.compile(r"^[A-Z_][A-Z0-9_]{0,63}$")
HEADER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,63}$")
API_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,255}$")
APIM_RESOURCE_RE = re.compile(
    r"^/subscriptions/(?P<sub>[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"
    r"/resourceGroups/(?P<rg>[A-Za-z0-9._()-]{1,90})"
    r"/providers/Microsoft\.ApiManagement/service/(?P<name>[A-Za-z][A-Za-z0-9-]{0,49})$",
    re.IGNORECASE,
)
SENSITIVE_HEADERS = {
    "authorization", "proxy-authorization", "cookie", "set-cookie", "ocp-apim-subscription-key",
    "api-key", "x-api-key", "x-functions-key", "x-ms-client-principal",
}
SAMPLE_SUFFIX_DEPLOY = "-sample"
SAMPLE_SUFFIX_KUSTO = "_sample"
SAMPLE_SUFFIX_DISPLAY = " (sample)"
ROLES = ("fabric", "monitor", "graph")
DEFAULT_SECRET_ENV = {
    "fabric": "TD_FABRIC_CLIENT_SECRET",
    "monitor": "TD_MONITOR_CLIENT_SECRET",
    "graph": "TD_GRAPH_CLIENT_SECRET",
}
DEFAULT_PSEUDONYM_ENV = "TD_PSEUDONYM_KEY"


@dataclass(frozen=True)
class Identity:
    role: str
    label: str
    type: str
    client_id: str = ""
    client_secret_env: str = ""

    def cache_key(self):
        return (self.type, self.client_id.lower(), self.client_secret_env)


@dataclass
class Attribution:
    enabled: bool = False
    backend_header: str = "x-token-user-oid"
    trusted_api_ids: tuple = ()


@dataclass
class Config:
    path: str
    base_dir: str
    deployment_name: str
    tenant_id: str
    identities: dict
    workspace_id: str
    eventhouse_name: str
    database_name: str
    dashboard_name: str
    dashboard_title: str
    kusto_audience: str
    la_workspace_id: str
    apim_resource_id: str
    lookback_days: int
    attribution: Attribution
    agent_map_csv: str
    team_map_csv: str
    department_map_csv: str
    graph_enabled: bool
    graph_max_users: int
    pseudonym_key_env: str
    min_team_users: int
    keep_history_days: int
    allow_empty_replace: bool
    max_rows: int
    max_command_bytes: int
    chunk_rows: int
    sample: bool = False
    raw: dict = field(default_factory=dict, repr=False)

    @property
    def mode(self):
        return "sample" if self.sample else "live"

    def identity_for(self, role):
        if role not in ROLES:
            raise ConfigError(f"Unknown identity role {role}")
        seen = []
        current = role
        while True:
            entry = self.identities.get(current)
            if entry is None:
                raise ConfigError(f"identities.{role} is not configured")
            if isinstance(entry, str):
                if entry in seen or entry == current:
                    raise ConfigError(f"identities.{role}: circular same_as reference")
                seen.append(current)
                current = entry
                continue
            return Identity(role=role, label=role if current == role else f"{role} (same as {current})",
                            type=entry["type"], client_id=entry.get("client_id", ""),
                            client_secret_env=entry.get("client_secret_env", ""))

    def required_roles(self):
        if self.sample:
            return ("fabric",)
        roles = ["fabric", "monitor"]
        if self.graph_enabled:
            roles.append("graph")
        return tuple(roles)

    def for_sample(self):
        clone = copy.copy(self)
        clone.sample = True
        clone.deployment_name = self.deployment_name + SAMPLE_SUFFIX_DEPLOY
        clone.eventhouse_name = self.eventhouse_name + SAMPLE_SUFFIX_KUSTO
        clone.database_name = self.database_name + SAMPLE_SUFFIX_KUSTO
        clone.dashboard_name = self.dashboard_name + SAMPLE_SUFFIX_DISPLAY
        clone.dashboard_title = self.dashboard_title + SAMPLE_SUFFIX_DISPLAY
        clone.graph_enabled = False
        clone.attribution = Attribution(enabled=True, backend_header=self.attribution.backend_header,
                                        trusted_api_ids=("sample-api",))
        return clone

    def resolve_path(self, value):
        if not value:
            return ""
        return value if os.path.isabs(value) else os.path.normpath(os.path.join(self.base_dir, value))

    def public_view(self, env=None):
        """Config summary safe to print: names of env vars and whether they are set, never values."""
        env = os.environ if env is None else env
        idents = {}
        for role in ROLES:
            if role not in self.identities:
                continue
            ident = self.identity_for(role)
            entry = {"type": ident.type, "client_id": ident.client_id or None}
            if ident.label != role:
                entry["same_as"] = self.identities[role]
            if ident.type == "client_secret":
                entry["client_secret_env"] = ident.client_secret_env
                entry["client_secret_env_is_set"] = bool(env.get(ident.client_secret_env))
            entry["required_for_this_mode"] = role in self.required_roles()
            idents[role] = entry
        key_value = env.get(self.pseudonym_key_env, "")
        return {
            "mode": self.mode,
            "deployment_name": self.deployment_name,
            "tenant_id": self.tenant_id,
            "identities": idents,
            "fabric": {
                "workspace_id": self.workspace_id,
                "eventhouse_name": self.eventhouse_name,
                "database_name": self.database_name,
                "dashboard_name": self.dashboard_name,
                "dashboard_title": self.dashboard_title,
                "kusto_audience": self.kusto_audience,
            },
            "source": None if self.sample else {
                "log_analytics_workspace_id": self.la_workspace_id,
                "apim_resource_id": self.apim_resource_id,
                "lookback_days": self.lookback_days,
                "user_attribution": {
                    "enabled": self.attribution.enabled,
                    "backend_header": self.attribution.backend_header,
                    "trusted_api_ids": list(self.attribution.trusted_api_ids),
                },
            },
            "sample_source": {"lookback_days": self.lookback_days, "synthetic": True} if self.sample else None,
            "mappings": {
                "agent_map_csv": self.agent_map_csv or None,
                "team_map_csv": self.team_map_csv or None,
                "department_map_csv": self.department_map_csv or None,
            },
            "graph": {"enabled": self.graph_enabled, "max_users": self.graph_max_users},
            "privacy": {
                "pseudonym_key_env": self.pseudonym_key_env,
                "pseudonym_key_is_set": bool(key_value),
                "pseudonym_key_used": "built-in sample key" if self.sample else self.pseudonym_key_env,
                "min_team_users": self.min_team_users,
            },
            "load": {
                "keep_history_days": self.keep_history_days,
                "allow_empty_replace": self.allow_empty_replace,
                "max_rows": self.max_rows,
                "max_command_bytes": self.max_command_bytes,
                "chunk_rows": self.chunk_rows,
            },
        }


def _section(raw, name, allowed):
    value = raw.get(name, {})
    if value is None:
        value = {}
    if not isinstance(value, dict):
        raise ConfigError(f"'{name}' must be an object")
    unknown = [k for k in value if k not in allowed and not k.startswith("_")]
    if unknown:
        raise ConfigError(f"Unknown key(s) in '{name}': {', '.join(sorted(unknown))}")
    return value


def _uuid(value, name, required=True):
    if value in (None, "") and not required:
        return ""
    if not isinstance(value, str) or not UUID_RE.match(value):
        raise ConfigError(f"{name} must be a GUID (got {'an empty value' if not value else 'an invalid value'})")
    if value.strip("0-") == "":
        raise ConfigError(f"{name} is still the all-zero placeholder; set your real ID")
    return value.lower()


def _int(value, name, lo, hi, default):
    if value is None:
        value = default
    if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
        raise ConfigError(f"{name} must be an integer between {lo} and {hi}")
    return value


def _bool(value, name, default):
    if value is None:
        return default
    if not isinstance(value, bool):
        raise ConfigError(f"{name} must be true or false")
    return value


def _match(value, regex, name, default=None):
    if value in (None, "") and default is not None:
        value = default
    if not isinstance(value, str) or not regex.match(value):
        raise ConfigError(f"{name} has an invalid value")
    return value


def _not_sample_name(value, name):
    low = value.lower()
    if low.endswith(SAMPLE_SUFFIX_DEPLOY) or low.endswith(SAMPLE_SUFFIX_KUSTO) or low.endswith(SAMPLE_SUFFIX_DISPLAY):
        raise ConfigError(f"{name} must not end with a sample suffix; sample names are derived automatically")


def _identity(raw, role):
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ConfigError(f"identities.{role} must be an object")
    for forbidden in ("client_secret", "secret", "password", "certificate"):
        if forbidden in raw:
            raise ConfigError("Secrets must not be stored in the config file; use client_secret_env")
    allowed = {"type", "client_id", "client_secret_env", "same_as"}
    unknown = [k for k in raw if k not in allowed and not k.startswith("_")]
    if unknown:
        raise ConfigError(f"Unknown key(s) in identities.{role}: {', '.join(sorted(unknown))}")
    if raw.get("same_as"):
        target = raw["same_as"]
        if target not in ROLES or target == role:
            raise ConfigError(f"identities.{role}.same_as must name another role ({', '.join(ROLES)})")
        if len([k for k in raw if not k.startswith("_")]) != 1:
            raise ConfigError(f"identities.{role}: same_as cannot be combined with other keys")
        return target
    itype = raw.get("type", "client_secret")
    if itype == "client_secret":
        return {
            "type": itype,
            "client_id": _uuid(raw.get("client_id"), f"identities.{role}.client_id"),
            "client_secret_env": _match(raw.get("client_secret_env"), ENV_NAME_RE,
                                        f"identities.{role}.client_secret_env", DEFAULT_SECRET_ENV[role]),
        }
    if itype == "managed_identity":
        return {"type": itype,
                "client_id": _uuid(raw.get("client_id"), f"identities.{role}.client_id", required=False)}
    raise ConfigError(f"identities.{role}.type must be 'client_secret' or 'managed_identity'")


def parse_config(raw, path="config.json"):
    if not isinstance(raw, dict):
        raise ConfigError("Config root must be a JSON object")
    top_allowed = {"deployment_name", "tenant_id", "identities", "fabric", "source", "mappings",
                   "graph", "privacy", "load"}
    unknown = [k for k in raw if k not in top_allowed and not k.startswith("_")]
    if unknown:
        raise ConfigError(f"Unknown top-level key(s): {', '.join(sorted(unknown))}")

    deployment = _match(raw.get("deployment_name"), DEPLOYMENT_RE, "deployment_name")
    _not_sample_name(deployment, "deployment_name")
    tenant = _uuid(raw.get("tenant_id"), "tenant_id")

    ids_raw = _section(raw, "identities", set(ROLES))
    identities = {}
    for role in ROLES:
        parsed = _identity(ids_raw.get(role), role)
        if parsed is not None:
            identities[role] = parsed

    fab = _section(raw, "fabric", {"workspace_id", "eventhouse_name", "database_name", "dashboard_name",
                                   "dashboard_title", "kusto_audience"})
    eventhouse = _match(fab.get("eventhouse_name"), KUSTO_NAME_RE, "fabric.eventhouse_name", "TokenUsageEventhouse")
    database = _match(fab.get("database_name"), KUSTO_NAME_RE, "fabric.database_name", "TokenUsage")
    dashboard = _match(fab.get("dashboard_name"), DISPLAY_NAME_RE, "fabric.dashboard_name", "AI Token Usage")
    title = _match(fab.get("dashboard_title"), DISPLAY_NAME_RE, "fabric.dashboard_title", dashboard)
    for value, name in ((eventhouse, "fabric.eventhouse_name"), (database, "fabric.database_name"),
                        (dashboard, "fabric.dashboard_name"), (title, "fabric.dashboard_title")):
        _not_sample_name(value, name)
    audience = fab.get("kusto_audience", "query_uri") or "query_uri"
    if audience not in ("query_uri", "metadata"):
        raise ConfigError("fabric.kusto_audience must be 'query_uri' or 'metadata'")

    src = _section(raw, "source", {"log_analytics_workspace_id", "apim_resource_id", "lookback_days",
                                   "user_attribution"})
    la_ws = _uuid(src.get("log_analytics_workspace_id"), "source.log_analytics_workspace_id", required=False)
    apim = src.get("apim_resource_id") or ""
    if apim:
        m = APIM_RESOURCE_RE.match(apim)
        if not m:
            raise ConfigError("source.apim_resource_id must look like /subscriptions/<guid>/resourceGroups/<rg>/"
                              "providers/Microsoft.ApiManagement/service/<name>")
        if m.group("rg").endswith("."):
            raise ConfigError("source.apim_resource_id has an invalid resource group name")
        apim = apim.lower()
    lookback = _int(src.get("lookback_days"), "source.lookback_days", 1, 30, 14)
    ua_raw = src.get("user_attribution") or {}
    if not isinstance(ua_raw, dict):
        raise ConfigError("source.user_attribution must be an object")
    unknown = [k for k in ua_raw if k not in {"enabled", "backend_header", "trusted_api_ids"} and not k.startswith("_")]
    if unknown:
        raise ConfigError(f"Unknown key(s) in source.user_attribution: {', '.join(sorted(unknown))}")
    ua_enabled = _bool(ua_raw.get("enabled"), "source.user_attribution.enabled", False)
    header = _match(ua_raw.get("backend_header"), HEADER_RE, "source.user_attribution.backend_header",
                    "x-token-user-oid")
    if header.lower() in SENSITIVE_HEADERS:
        raise ConfigError("source.user_attribution.backend_header must not be a credential header")
    api_ids = ua_raw.get("trusted_api_ids") or []
    if not isinstance(api_ids, list):
        raise ConfigError("source.user_attribution.trusted_api_ids must be a list")
    api_ids = tuple(sorted({_match(a, API_ID_RE, "source.user_attribution.trusted_api_ids[]").lower()
                            for a in api_ids}))
    if ua_enabled and not api_ids:
        raise ConfigError("source.user_attribution.enabled requires at least one trusted_api_ids entry "
                          "(APIM API IDs whose policy overwrites the backend user header)")

    maps = _section(raw, "mappings", {"agent_map_csv", "team_map_csv", "department_map_csv"})
    for key in ("agent_map_csv", "team_map_csv", "department_map_csv"):
        if maps.get(key) is not None and not isinstance(maps.get(key), str):
            raise ConfigError(f"mappings.{key} must be a path string or null")

    graph = _section(raw, "graph", {"enabled", "max_users"})
    privacy = _section(raw, "privacy", {"pseudonym_key_env", "min_team_users"})
    load = _section(raw, "load", {"keep_history_days", "allow_empty_replace", "max_rows", "max_command_bytes",
                                  "chunk_rows"})
    keep_history = _int(load.get("keep_history_days"), "load.keep_history_days", 0, 3650, 180)
    if keep_history and keep_history < lookback:
        raise ConfigError("load.keep_history_days must be 0 (window only) or >= source.lookback_days")

    abspath = os.path.abspath(path)
    return Config(
        path=abspath,
        base_dir=os.path.dirname(abspath),
        deployment_name=deployment,
        tenant_id=tenant,
        identities=identities,
        workspace_id=_uuid(fab.get("workspace_id"), "fabric.workspace_id"),
        eventhouse_name=eventhouse,
        database_name=database,
        dashboard_name=dashboard,
        dashboard_title=title,
        kusto_audience=audience,
        la_workspace_id=la_ws,
        apim_resource_id=apim,
        lookback_days=lookback,
        attribution=Attribution(enabled=ua_enabled, backend_header=header, trusted_api_ids=api_ids),
        agent_map_csv=maps.get("agent_map_csv") or "",
        team_map_csv=maps.get("team_map_csv") or "",
        department_map_csv=maps.get("department_map_csv") or "",
        graph_enabled=_bool(graph.get("enabled"), "graph.enabled", False),
        graph_max_users=_int(graph.get("max_users"), "graph.max_users", 1, 100000, 5000),
        pseudonym_key_env=_match(privacy.get("pseudonym_key_env"), ENV_NAME_RE, "privacy.pseudonym_key_env",
                                 DEFAULT_PSEUDONYM_ENV),
        min_team_users=_int(privacy.get("min_team_users"), "privacy.min_team_users", 5, 1000, 5),
        keep_history_days=keep_history,
        allow_empty_replace=_bool(load.get("allow_empty_replace"), "load.allow_empty_replace", False),
        max_rows=_int(load.get("max_rows"), "load.max_rows", 1, 2000000, 250000),
        max_command_bytes=_int(load.get("max_command_bytes"), "load.max_command_bytes", 65536, 4000000, 1000000),
        chunk_rows=_int(load.get("chunk_rows"), "load.chunk_rows", 1, 50000, 2000),
        raw=raw,
    )


def check_mode_requirements(config):
    """Mode-specific checks (live needs source settings; identities required per mode)."""
    for role in config.required_roles():
        config.identity_for(role)
    if not config.sample:
        if not config.la_workspace_id:
            raise ConfigError("source.log_analytics_workspace_id is required for live install/refresh")
        if not config.apim_resource_id:
            raise ConfigError("source.apim_resource_id is required for live install/refresh")


def load_config(path, sample=False):
    if not path or not os.path.isfile(path):
        raise ConfigError(f"Config file not found: {path}")
    if os.path.getsize(path) > 1024 * 1024:
        raise ConfigError("Config file is unexpectedly large")
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            raw = json.load(fh)
    except ValueError as exc:
        raise ConfigError(f"Config file is not valid JSON (line {getattr(exc, 'lineno', '?')})") from None
    config = parse_config(raw, path)
    if sample:
        config = config.for_sample()
    check_mode_requirements(config)
    return config
