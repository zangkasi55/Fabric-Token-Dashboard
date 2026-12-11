"""Eventhouse (Kusto) data plane: schema, validated rolling snapshot and verification.

Requires Database Admin (or Table Admin on the installer's tables plus Database User) on the dedicated
KQL database; Fabric workspace Admin/Member/Contributor inherit admin on Eventhouse databases.
"""

import base64
import datetime as dt
import re
import time
import urllib.parse
import uuid
from dataclasses import dataclass, field

from .errors import DataValidationError, SafetyError, SourceError, TokenDashboardError
from .schema import (COLUMNS, LOAD_LOG_COLUMNS, LOAD_LOG_TABLE, STAGING_TABLE, TABLE, USER_KEY_RE,
                     schema_text, totals)
from .transport import HttpClient

KUSTO_HOST_RE = re.compile(
    r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+kusto\.fabric\.microsoft\.com$")
TRUSTED_METADATA_AUDIENCES = {"https://kusto.kusto.windows.net"}
STAT_KEYS = ("Rows", "PromptTokens", "CompletionTokens", "TotalTokens", "Requests")


def validate_query_uri(uri):
    """Accept only https://<host>.kusto.fabric.microsoft.com (no port, path, query or credentials)."""
    if not isinstance(uri, str):
        raise SafetyError("Eventhouse query URI is missing")
    parts = urllib.parse.urlsplit(uri.strip())
    host = (parts.hostname or "").lower()
    if (parts.scheme.lower() != "https" or parts.username or parts.password or parts.port
            or parts.query or parts.fragment or parts.path not in ("", "/") or not KUSTO_HOST_RE.match(host)):
        raise SafetyError("Eventhouse query URI is not a trusted https://*.kusto.fabric.microsoft.com origin")
    return f"https://{host}"


def b64(text):
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def kql_day(day):
    return f"datetime({day.isoformat()})"


def kql_ts(value):
    return "datetime(" + value.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") + ")"


def kql_long(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0 or value > 2 ** 63 - 1:
        raise DataValidationError("Invalid long value")
    return str(value)


def datatable_expr(rows):
    """Inline datatable; every free-text label is base64 and decoded inside the query."""
    head = ("datatable(Day:datetime, AgentB64:string, UserKey:string, TeamB64:string, PromptTokens:long, "
            "CompletionTokens:long, TotalTokens:long, Requests:long)[\n")
    body = []
    for r in rows:
        if r.user_key and not USER_KEY_RE.match(r.user_key):
            raise DataValidationError("UserKey is not a pseudonym")
        body.append(f'{kql_day(r.day)},"{b64(r.agent)}","{r.user_key}","{b64(r.team)}",'
                    f"{kql_long(r.prompt_tokens)},{kql_long(r.completion_tokens)},"
                    f"{kql_long(r.total_tokens)},{kql_long(r.requests)}")
    return (head + ",\n".join(body) + "\n]\n| project Day, Agent = base64_decode_tostring(AgentB64), UserKey, "
            "Team = base64_decode_tostring(TeamB64), PromptTokens, CompletionTokens, TotalTokens, Requests")


def table_commands():
    return [
        f".create-merge table {TABLE} ({schema_text(COLUMNS)})",
        f".create-merge table {STAGING_TABLE} ({schema_text(COLUMNS)})",
        f".create-merge table {LOAD_LOG_TABLE} ({schema_text(LOAD_LOG_COLUMNS)})",
    ]


def stats_query(table, window_start_day):
    w = kql_day(window_start_day)
    return (f"{table} | summarize Rows = count(), PromptTokens = sum(PromptTokens), "
            f"CompletionTokens = sum(CompletionTokens), TotalTokens = sum(TotalTokens), Requests = sum(Requests), "
            f"WindowRows = countif(Day >= {w}), WindowTotalTokens = sumif(TotalTokens, Day >= {w})")


@dataclass
class SnapshotPlan:
    prepare: list
    appends: list
    swap: str
    cleanup: str
    history_start_day: object
    expected: dict = field(default_factory=dict)

    def all_commands(self):
        return list(self.prepare) + list(self.appends) + [self.swap, self.cleanup]


def _chunk_commands(rows, chunk_rows, max_bytes):
    out = []

    def emit(part):
        cmd = f".append {STAGING_TABLE} <| " + datatable_expr(part)
        if len(cmd.encode("utf-8")) <= max_bytes:
            out.append(cmd)
        elif len(part) == 1:
            raise DataValidationError("A single row exceeds load.max_command_bytes")
        else:
            mid = len(part) // 2
            emit(part[:mid])
            emit(part[mid:])

    for start in range(0, len(rows), chunk_rows):
        emit(rows[start:start + chunk_rows])
    return out


def build_snapshot_plan(rows, window, keep_history_days, max_command_bytes, chunk_rows):
    w = kql_day(window.start_day)
    if keep_history_days:
        history_start = window.end_day_exclusive - dt.timedelta(days=keep_history_days)
        base = f"{TABLE} | where Day >= {kql_day(history_start)} and Day < {w}"
    else:
        history_start = None
        base = f"{TABLE} | take 0"
    return SnapshotPlan(
        prepare=[f".set-or-replace {STAGING_TABLE} <| {base}"],
        appends=_chunk_commands(list(rows), chunk_rows, max_command_bytes),
        swap=f".set-or-replace {TABLE} <| {STAGING_TABLE}",
        cleanup=f".clear table {STAGING_TABLE} data",
        history_start_day=history_start,
        expected=totals(rows),
    )


class KustoClient:
    def __init__(self, transport, credential, query_uri, database, audience_mode="query_uri", sleep=time.sleep):
        self.origin = validate_query_uri(query_uri)
        self.http = HttpClient(transport, "Eventhouse (Kusto)", [self.origin], sleep=sleep)
        self.credential = credential
        self.database = database
        self.audience_mode = audience_mode
        self._scope = None

    def scope(self):
        if self._scope:
            return self._scope
        if self.audience_mode == "metadata":
            resp = self.http.request("GET", self.origin + "/v1/rest/auth/metadata", safe_retry=True)
            payload = self.http.json_or_raise(resp)
            resource = ""
            if isinstance(payload, dict) and isinstance(payload.get("AzureAD"), dict):
                resource = str(payload["AzureAD"].get("KustoServiceResourceId") or "").rstrip("/").lower()
            if resource not in TRUSTED_METADATA_AUDIENCES and resource != self.origin:
                raise SafetyError("Eventhouse auth metadata returned an untrusted audience; "
                                  "use fabric.kusto_audience='query_uri'")
            self._scope = resource + "/.default"
        else:
            self._scope = self.origin + "/.default"
        return self._scope

    def _post(self, path, csl, safe_retry):
        headers = {
            "Authorization": "Bearer " + self.credential.get_token(self.scope()),
            "x-ms-client-request-id": f"TokenDashboard;{uuid.uuid4()}",
            "x-ms-app": "token-dashboard",
        }
        resp = self.http.request("POST", self.origin + path, headers=headers,
                                 json_body={"db": self.database, "csl": csl}, safe_retry=safe_retry, timeout=600)
        return parse_v1(self.http.json_or_raise(resp))

    def mgmt(self, csl):
        return self._post("/v1/rest/mgmt", csl, safe_retry=False)

    def mgmt_read(self, csl):
        return self._post("/v1/rest/mgmt", csl, safe_retry=True)

    def query(self, csl):
        return self._post("/v1/rest/query", csl, safe_retry=True)


def parse_v1(payload):
    tables = payload.get("Tables") if isinstance(payload, dict) else None
    if not isinstance(tables, list) or not tables:
        raise SafetyError("Eventhouse returned an unexpected response shape")
    first = tables[0]
    cols = [c.get("ColumnName") for c in first.get("Columns", []) if isinstance(c, dict)]
    rows = first.get("Rows", [])
    if not isinstance(rows, list):
        raise SafetyError("Eventhouse returned an unexpected rows shape")
    return [dict(zip(cols, r)) for r in rows if isinstance(r, list)]


def _norm_schema(text):
    """Whitespace-insensitive, tolerant of one optional outer pair of parentheses."""
    norm = "".join(str(text or "").split()).lower()
    if norm.startswith("(") and norm.endswith(")"):
        norm = norm[1:-1]
    return norm


def ensure_tables(kusto):
    for cmd in table_commands():
        kusto.mgmt(cmd)
    verify_schema(kusto)


def verify_schema(kusto):
    for table, cols in ((TABLE, COLUMNS), (STAGING_TABLE, COLUMNS), (LOAD_LOG_TABLE, LOAD_LOG_COLUMNS)):
        rows = kusto.mgmt_read(f".show table {table} cslschema")
        if len(rows) != 1 or "Schema" not in rows[0] or not isinstance(rows[0]["Schema"], str):
            raise SafetyError(f"Could not read the schema of {table}; refusing to continue")
        if _norm_schema(rows[0]["Schema"]) != _norm_schema(schema_text(cols)):
            raise SafetyError(f"Table {table} exists with an unexpected schema; refusing to modify it")


def read_stats(kusto, table, window_start_day):
    rows = kusto.query(stats_query(table, window_start_day))
    if len(rows) != 1:
        raise SafetyError(f"Could not read verification totals from {table}")
    row = rows[0]
    keys = STAT_KEYS + ("WindowRows", "WindowTotalTokens")
    missing = [k for k in keys if k not in row]
    if missing:
        raise SafetyError(f"Verification result for {table} is missing column(s): {', '.join(missing)}")

    def as_int(key):
        value = row[key]
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise SafetyError(f"Unexpected verification value {key} for {table}")
        return value

    out = {"Rows": as_int("Rows"), "WindowRows": as_int("WindowRows")}
    for key in keys:
        if key in out:
            continue
        scope_rows = out["WindowRows"] if key == "WindowTotalTokens" else out["Rows"]
        # sum()/sumif() over zero rows may be null; null is accepted only when the counted scope is empty.
        out[key] = 0 if row[key] is None and scope_rows == 0 else as_int(key)
    return {k: out[k] for k in keys}


def write_snapshot(kusto, rows, window, keep_history_days, max_command_bytes, chunk_rows, allow_empty, log):
    """Stage history + new window, verify, then atomically replace only the installer's table."""
    if not rows and not allow_empty:
        raise SourceError("Source returned no rows for the window; previous data was preserved "
                          "(use --allow-empty to replace the window with nothing)")
    plan = build_snapshot_plan(rows, window, keep_history_days, max_command_bytes, chunk_rows)
    expected = plan.expected
    for cmd in plan.prepare:
        kusto.mgmt(cmd)
    base = read_stats(kusto, STAGING_TABLE, window.start_day)
    if base["WindowRows"] != 0:
        raise SafetyError("Staging contained window rows before the load; aborting without changes")
    log.info(f"Staging {expected['Rows']} rows in {len(plan.appends)} command(s); "
             f"keeping {base['Rows']} history row(s)")
    for cmd in plan.appends:
        kusto.mgmt(cmd)
    staged = read_stats(kusto, STAGING_TABLE, window.start_day)
    want = {k: base[k] + expected[k] for k in STAT_KEYS}
    want["WindowRows"] = expected["Rows"]
    want["WindowTotalTokens"] = expected["TotalTokens"]
    if staged != want:
        raise SafetyError("Staged data did not match the validated rows; the dashboard table was NOT replaced")
    recovery = "Pause consumption, restore with a validated refresh or approved recovery, then reconcile."
    try:
        kusto.mgmt(plan.swap)
    except TokenDashboardError as exc:
        raise SafetyError(f"Snapshot replacement was not confirmed. {recovery} Cause: {exc}") from exc
    try:
        final = read_stats(kusto, TABLE, window.start_day)
    except TokenDashboardError as exc:
        raise SafetyError(f"Post-load verification failed on {TABLE}. {recovery} Cause: {exc}") from exc
    if final != staged:
        raise SafetyError(f"Post-load verification mismatch on {TABLE}. {recovery}")
    try:
        kusto.mgmt(plan.cleanup)
    except Exception as exc:  # noqa: BLE001 - cleanup is best effort, data is already verified
        log.warn(f"Could not clear staging table: {type(exc).__name__}")
    return {"rows_written": expected["Rows"], "history_rows_kept": base["Rows"], "table_rows": final["Rows"],
            "table_total_tokens": final["TotalTokens"], "commands": len(plan.appends),
            "history_start_day": plan.history_start_day.isoformat() if plan.history_start_day else None}


def load_log_command(run_time, deployment, mode, window, rows, total_tokens, status, notes):
    values = [kql_ts(run_time), f'"{b64(deployment)}"', f'"{b64(mode)}"', kql_ts(window.start), kql_ts(window.end),
              kql_long(rows), kql_long(total_tokens), f'"{b64(status)}"', f'"{b64(notes[:2000])}"']
    return (f".append {LOAD_LOG_TABLE} <| datatable(RunTimeUtc:datetime, DeploymentB64:string, ModeB64:string, "
            "WindowStartUtc:datetime, WindowEndUtc:datetime, Rows:long, TotalTokens:long, StatusB64:string, "
            "NotesB64:string)[" + ",".join(values) + "]\n| project RunTimeUtc, Deployment = base64_decode_tostring("
            "DeploymentB64), Mode = base64_decode_tostring(ModeB64), WindowStartUtc, WindowEndUtc, Rows, TotalTokens, "
            "Status = base64_decode_tostring(StatusB64), Notes = base64_decode_tostring(NotesB64)")
