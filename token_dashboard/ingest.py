"""APIM -> Log Analytics source query, response parsing and transformation into TokenUsageDaily rows.

Token semantics (documented for admins):
* Only measured LLM token counts from ApiManagementGatewayLlmLog are used (no estimates, no prices).
* Records are scoped to ONE configured APIM resource (_ResourceId) in a possibly shared workspace.
* Streaming/large responses can produce several LLM log records with a SequenceNumber. Records are
  collapsed per (resource, CorrelationId, model RequestId) and the MAX of each token column is taken,
  never the sum of chunk rows. Distinct non-blank RequestIds under one correlation stay separate; all
  blank-RequestId records of one correlation collapse into one call (may undercount; reported).
* TotalTokens uses the logged TotalTokens; when it is missing/zero it falls back to Prompt+Completion.
* User attribution (off by default) reads ONLY BackendRequestHeaders[<header>] for APIs listed in
  trusted_api_ids, whose inbound policy must overwrite that header from a validated JWT `oid` claim.
  Frontend RequestHeaders are never read because a client can supply them.
"""

import datetime as dt
import re
import time
from dataclasses import dataclass

from .auth import LOG_ANALYTICS_SCOPE
from .errors import SafetyError, SourceError
from .privacy import normalize_oid
from .schema import UNKNOWN_USER_KEY, UNMAPPED_AGENT, UNMAPPED_TEAM, UsageRow, totals, validate_rows
from .transport import HttpClient

LA_ORIGIN = "https://api.loganalytics.azure.com"
LA_MAX_ROWS = 500000
GATEWAY_SKEW = dt.timedelta(hours=1)
UTC = dt.timezone.utc

SOURCE_COLUMNS = ("Day", "ApimSubscriptionId", "UserOid", "PromptTokens", "CompletionTokens", "TotalTokens",
                  "Requests", "LogRecords", "UnmatchedRequests", "AmbiguousRequests", "BlankRequestIdCalls")


@dataclass(frozen=True)
class Window:
    start_day: dt.date
    end_day_exclusive: dt.date
    start: dt.datetime
    end: dt.datetime

    @property
    def days(self):
        return (self.end_day_exclusive - self.start_day).days


def make_window(lookback_days, now=None):
    now = (now or dt.datetime.now(UTC)).astimezone(UTC).replace(microsecond=0)
    today = now.date()
    start_day = today - dt.timedelta(days=lookback_days - 1)
    start = dt.datetime.combine(start_day, dt.time(0), tzinfo=UTC)
    return Window(start_day=start_day, end_day_exclusive=today + dt.timedelta(days=1), start=start, end=now)


def iso_z(value):
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def kql_str(value):
    """Quote a pre-validated identifier-like value; refuse anything that could break out of the literal."""
    text = str(value)
    if any(ch in text for ch in "\"'\\\r\n`") or any(ord(ch) < 32 for ch in text):
        raise SafetyError("Refusing to embed an unsafe value in KQL")
    return f'"{text}"'


def header_variants(name):
    variants = [name, name.lower(), "-".join(p[:1].upper() + p[1:].lower() for p in name.split("-")), name.upper()]
    out = []
    for v in variants:
        if v not in out:
            out.append(v)
    return out


def build_source_query(resource_id, window, attribution):
    lines = [
        f"let WindowStart = datetime({iso_z(window.start)});",
        f"let WindowEnd = datetime({iso_z(window.end)});",
        f"let ApimResource = {kql_str(resource_id.lower())};",
    ]
    if attribution.enabled:
        if not attribution.trusted_api_ids:
            raise SafetyError("User attribution requires trusted_api_ids")
        api_list = ", ".join(kql_str(a.lower()) for a in attribution.trusted_api_ids)
        lines.append(f"let TrustedApis = dynamic([{api_list}]);")
        picks = ", ".join(
            f'iff(gettype(BackendRequestHeaders[{kql_str(v)}]) == "string", '
            f'tostring(BackendRequestHeaders[{kql_str(v)}]), "")'
            for v in header_variants(attribution.backend_header))
        user_expr = (
            f'    | extend UserCandidates = set_difference(pack_array({picks}), dynamic([""]))\n'
            '    | extend RawUser = iff(tolower(ApiId) in (TrustedApis) and gettype(BackendRequestHeaders) == "dictionary"'
            ' and array_length(UserCandidates) == 1, tostring(UserCandidates[0]), "")\n'
        )
    else:
        user_expr = '    | extend RawUser = ""\n'
    lines.append(
        "let Gateway = ApiManagementGatewayLogs\n"
        f"    | where TimeGenerated >= WindowStart - {int(GATEWAY_SKEW.total_seconds() // 60)}m"
        f" and TimeGenerated < WindowEnd + {int(GATEWAY_SKEW.total_seconds() // 60)}m\n"
        "    | extend ResourceKey = tolower(_ResourceId)\n"
        "    | where ResourceKey == ApimResource\n"
        "    | extend CorrelationKey = tolower(tostring(CorrelationId))\n"
        "    | where isnotempty(CorrelationKey)\n"
        + user_expr +
        "    | extend SubscriptionValue = tostring(ApimSubscriptionId)\n"
        "    | summarize Subscriptions = make_set_if(SubscriptionValue, isnotempty(SubscriptionValue), 4),"
        " Users = make_set_if(RawUser, isnotempty(RawUser), 4) by ResourceKey, CorrelationKey\n"
        "    | project ResourceKey, CorrelationKey, GatewayMatched = true,\n"
        "        ApimSubscriptionId = iff(array_length(Subscriptions) == 1, tostring(Subscriptions[0]), \"\"),\n"
        "        UserOid = iff(array_length(Users) == 1, tostring(Users[0]), \"\"),\n"
        "        GatewayConflict = array_length(Subscriptions) > 1 or array_length(Users) > 1;"
    )
    lines.append(
        "let Llm = ApiManagementGatewayLlmLog\n"
        "    | where TimeGenerated >= WindowStart and TimeGenerated < WindowEnd\n"
        "    | extend ResourceKey = tolower(_ResourceId)\n"
        "    | where ResourceKey == ApimResource\n"
        "    | extend CorrelationKey = tolower(tostring(CorrelationId)), ModelRequestKey = tostring(RequestId)\n"
        "    | where isnotempty(CorrelationKey)\n"
        "    | summarize RequestTime = min(TimeGenerated), PromptMax = max(tolong(PromptTokens)),"
        " CompletionMax = max(tolong(CompletionTokens)), TotalMax = max(tolong(TotalTokens)),"
        " LogRecords = count() by ResourceKey, CorrelationKey, ModelRequestKey;"
    )
    lines.append(
        "Llm\n"
        "| join kind=leftouter Gateway on ResourceKey, CorrelationKey\n"
        "| extend PromptTokens = iff(isnull(PromptMax) or PromptMax < 0, long(0), PromptMax),"
        " CompletionTokens = iff(isnull(CompletionMax) or CompletionMax < 0, long(0), CompletionMax)\n"
        "| extend TotalTokens = iff(isnull(TotalMax) or TotalMax <= 0, PromptTokens + CompletionTokens, TotalMax)\n"
        "| extend Day = startofday(RequestTime)\n"
        "| summarize PromptTokens = sum(PromptTokens), CompletionTokens = sum(CompletionTokens),"
        " TotalTokens = sum(TotalTokens), Requests = count(), LogRecords = sum(LogRecords),"
        " UnmatchedRequests = countif(isnull(GatewayMatched)), AmbiguousRequests = countif(GatewayConflict == true),"
        " BlankRequestIdCalls = countif(isempty(ModelRequestKey)) by Day, ApimSubscriptionId, UserOid\n"
        "| project " + ", ".join(SOURCE_COLUMNS) + "\n"
        "| order by Day asc, ApimSubscriptionId asc, UserOid asc"
    )
    return "\n".join(lines)


@dataclass(frozen=True)
class SourceRow:
    day: dt.date
    subscription_id: str
    user_oid: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    requests: int
    log_records: int = 0
    unmatched_requests: int = 0
    ambiguous_requests: int = 0
    blank_request_id_calls: int = 0


_DAY_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,9}))?(Z|[+-]00:00)?$")


def parse_utc_day(value):
    """Accept only a UTC midnight timestamp, e.g. 2026-12-10T00:00:00Z or ...T00:00:00.0000000Z."""
    match = _DAY_RE.match(value.strip()) if isinstance(value, str) else None
    if not match:
        raise SourceError("Source returned an invalid Day value")
    date_text, hh, mm, ss, frac, _tz = match.groups()
    if (hh, mm, ss) != ("00", "00", "00") or (frac and frac.strip("0")):
        raise SourceError("Source returned a Day that is not a UTC day boundary")
    try:
        return dt.date.fromisoformat(date_text)
    except ValueError:
        raise SourceError("Source returned an invalid Day value") from None


def _as_count(value, column):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise SourceError(f"Source returned an invalid {column} value")
    return value


def parse_source_response(payload):
    """Parse the Log Analytics query API JSON. Partial results are refused."""
    if not isinstance(payload, dict):
        raise SourceError("Log Analytics returned an unexpected response shape; nothing was replaced")
    if payload.get("error"):
        raise SourceError("Log Analytics returned a partial result or error; nothing was replaced")
    tables = payload.get("tables")
    if not isinstance(tables, list) or not tables:
        raise SourceError("Log Analytics response has no tables; nothing was replaced")
    table = next((t for t in tables if isinstance(t, dict) and t.get("name") == "PrimaryResult"), tables[0])
    columns = table.get("columns") if isinstance(table, dict) else None
    rows = table.get("rows") if isinstance(table, dict) else None
    if not isinstance(columns, list) or not isinstance(rows, list):
        raise SourceError("Log Analytics table has an unexpected shape; nothing was replaced")
    names = [c.get("name") if isinstance(c, dict) else None for c in columns]
    missing = [c for c in SOURCE_COLUMNS if c not in names]
    if missing:
        raise SourceError(f"Log Analytics result is missing column(s): {', '.join(missing)}")
    if len(rows) >= LA_MAX_ROWS:
        raise SourceError("Log Analytics result reached the service row limit and may be truncated; "
                          "shorten source.lookback_days. Nothing was replaced.")
    idx = {name: names.index(name) for name in SOURCE_COLUMNS}
    out = []
    for row in rows:
        if not isinstance(row, list) or len(row) != len(names):
            raise SourceError("Log Analytics returned a malformed row; nothing was replaced")
        sub = row[idx["ApimSubscriptionId"]]
        user = row[idx["UserOid"]]
        if sub is None:
            sub = ""
        if user is None:
            user = ""
        if not isinstance(sub, str) or not isinstance(user, str):
            raise SourceError("Log Analytics returned a non-string identifier column")
        out.append(SourceRow(
            day=parse_utc_day(row[idx["Day"]]),
            subscription_id=sub.strip(),
            user_oid=user.strip(),
            prompt_tokens=_as_count(row[idx["PromptTokens"]], "PromptTokens"),
            completion_tokens=_as_count(row[idx["CompletionTokens"]], "CompletionTokens"),
            total_tokens=_as_count(row[idx["TotalTokens"]], "TotalTokens"),
            requests=_as_count(row[idx["Requests"]], "Requests"),
            log_records=_as_count(row[idx["LogRecords"]], "LogRecords"),
            unmatched_requests=_as_count(row[idx["UnmatchedRequests"]], "UnmatchedRequests"),
            ambiguous_requests=_as_count(row[idx["AmbiguousRequests"]], "AmbiguousRequests"),
            blank_request_id_calls=_as_count(row[idx["BlankRequestIdCalls"]], "BlankRequestIdCalls"),
        ))
    return out


class LogAnalyticsSource:
    def __init__(self, transport, credential, workspace_id, resource_id, attribution, sleep=time.sleep):
        self.http = HttpClient(transport, "Log Analytics", [LA_ORIGIN], sleep=sleep)
        self.credential = credential
        self.workspace_id = workspace_id
        self.resource_id = resource_id
        self.attribution = attribution

    def _query(self, kql, start, end):
        url = f"{LA_ORIGIN}/v1/workspaces/{self.workspace_id}/query"
        body = {"query": kql, "timespan": f"{iso_z(start)}/{iso_z(end)}"}
        headers = {"Authorization": "Bearer " + self.credential.get_token(LOG_ANALYTICS_SCOPE),
                   "Prefer": "wait=600"}
        resp = self.http.request("POST", url, headers=headers, json_body=body, safe_retry=True, timeout=660)
        return self.http.json_or_raise(resp)

    def fetch(self, window):
        kql = build_source_query(self.resource_id, window, self.attribution)
        payload = self._query(kql, window.start - GATEWAY_SKEW, window.end + GATEWAY_SKEW)
        return parse_source_response(payload)

    def probe(self, days=1):
        """Read-only coverage probe for doctor: counts only, no identifiers returned."""
        res = kql_str(self.resource_id.lower())
        lines = [f"let ApimResource = {res};",
                 "let L = ApiManagementGatewayLlmLog | where TimeGenerated > ago(%dd) "
                 "| where tolower(_ResourceId) == ApimResource | count | project Table = \"LlmLog\", Records = Count;" % days]
        if self.attribution.enabled:
            api_list = ", ".join(kql_str(a) for a in self.attribution.trusted_api_ids)
            hdr = kql_str(self.attribution.backend_header)
            lines.append(
                "let G = ApiManagementGatewayLogs | where TimeGenerated > ago(%dd) "
                "| where tolower(_ResourceId) == ApimResource "
                f"| where tolower(ApiId) in (dynamic([{api_list}])) "
                f"| summarize Records = count(), WithBackendUserHeader = countif(isnotempty(tostring(BackendRequestHeaders[{hdr}]))) "
                "| project Table = \"GatewayTrustedApis\", Records, WithBackendUserHeader;" % days)
        else:
            lines.append("let G = ApiManagementGatewayLogs | where TimeGenerated > ago(%dd) "
                         "| where tolower(_ResourceId) == ApimResource | count "
                         "| project Table = \"Gateway\", Records = Count;" % days)
        lines.append("union L, G")
        end = dt.datetime.now(UTC).replace(microsecond=0)
        payload = self._query("\n".join(lines), end - dt.timedelta(days=days), end)
        if not isinstance(payload, dict) or payload.get("error") or not payload.get("tables"):
            raise SourceError("Log Analytics probe returned a partial or unexpected result")
        table = payload["tables"][0]
        names = [c.get("name") for c in table.get("columns", [])]
        return [dict(zip(names, r)) for r in table.get("rows", [])]


def collect_user_oids(source_rows):
    valid, rejected = set(), 0
    for r in source_rows:
        if r.user_oid:
            oid = normalize_oid(r.user_oid)
            if oid:
                valid.add(oid)
            else:
                rejected += r.requests
    return valid, rejected


def build_usage_rows(source_rows, mappings, pseudonymizer, window, departments=None, max_rows=None):
    """Map, pseudonymize and aggregate. Raw object IDs never leave this function."""
    agg = {}
    quality = {"source_rows": len(source_rows), "rejected_user_value_requests": 0, "log_records": 0,
               "unmatched_gateway_requests": 0, "ambiguous_gateway_requests": 0, "blank_request_id_calls": 0,
               "unmapped_agent_tokens": 0, "unknown_user_tokens": 0, "unmapped_team_tokens": 0}
    users = set()
    for r in source_rows:
        if r.day < window.start_day or r.day >= window.end_day_exclusive:
            raise SourceError("Source returned a day outside the requested window; nothing was replaced")
        oid = normalize_oid(r.user_oid) if r.user_oid else ""
        if r.user_oid and not oid:
            quality["rejected_user_value_requests"] += r.requests
        agent = mappings.agent_for(r.subscription_id)
        team = mappings.team_for(oid, departments)
        user_key = pseudonymizer.user_key(oid) if oid else UNKNOWN_USER_KEY
        if user_key:
            users.add(user_key)
        key = (r.day, agent, user_key, team)
        cur = agg.setdefault(key, [0, 0, 0, 0])
        cur[0] += r.prompt_tokens
        cur[1] += r.completion_tokens
        cur[2] += r.total_tokens
        cur[3] += r.requests
        quality["log_records"] += r.log_records
        quality["unmatched_gateway_requests"] += r.unmatched_requests
        quality["ambiguous_gateway_requests"] += r.ambiguous_requests
        quality["blank_request_id_calls"] += r.blank_request_id_calls
        if agent == UNMAPPED_AGENT:
            quality["unmapped_agent_tokens"] += r.total_tokens
        if not user_key:
            quality["unknown_user_tokens"] += r.total_tokens
        if team == UNMAPPED_TEAM:
            quality["unmapped_team_tokens"] += r.total_tokens
    rows = sorted(UsageRow(day=k[0], agent=k[1], user_key=k[2], team=k[3], prompt_tokens=v[0],
                           completion_tokens=v[1], total_tokens=v[2], requests=v[3]) for k, v in agg.items())
    if max_rows is not None and len(rows) > max_rows:
        raise SourceError(f"{len(rows)} rows exceed load.max_rows={max_rows}; nothing was replaced "
                          "(rows are never silently truncated)")
    validate_rows(rows, window.start_day, window.end_day_exclusive)
    quality.update({"distinct_users": len(users), "days": len({r.day for r in rows})})
    quality.update({k.lower(): v for k, v in totals(rows).items()})
    return rows, quality
