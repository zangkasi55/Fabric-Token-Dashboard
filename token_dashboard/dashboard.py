"""Native Microsoft Fabric Real-Time Dashboard definition for token usage.

``make_dashboard`` returns the content of the ``RealTimeDashboard.json``
definition part (schema version 52). The installer serialises and Base64
encodes it; this module performs no network calls.

Source table (fixed contract, UTC daily grain)::

    TokenUsageDaily(Day:datetime, Agent:string, UserKey:string, Team:string,
                    PromptTokens:long, CompletionTokens:long, TotalTokens:long,
                    Requests:long)
"""

from __future__ import annotations

import json
import re
import uuid
from typing import Any
from urllib.parse import urlparse

__all__ = [
    "SCHEMA_VERSION",
    "TABLE_NAME",
    "TABLE_COLUMNS",
    "GRID_COLUMNS",
    "make_dashboard",
    "dashboard_to_json",
    "validate_dashboard",
]

SCHEMA_VERSION = "52"
TABLE_NAME = "TokenUsageDaily"
TABLE_COLUMNS = (
    ("Day", "datetime"),
    ("Agent", "string"),
    ("UserKey", "string"),
    ("Team", "string"),
    ("PromptTokens", "long"),
    ("CompletionTokens", "long"),
    ("TotalTokens", "long"),
    ("Requests", "long"),
)
GRID_COLUMNS = 24
DEFAULT_DATA_SOURCE_NAME = "Token usage"
UNMAPPED_TEAM = "Unmapped team"
UNMAPPED_AGENT = "Unmapped agent"

START_VAR = "_startTime"
END_VAR = "_endTime"
RANGE_VARS = [END_VAR, START_VAR]

# Stable namespace so reruns for the same workspace/database keep the same IDs.
_ID_NAMESPACE = uuid.UUID("6f1d8c2e-3b7a-4f55-9a0e-2c4b8d7e1a90")

_TOP_LEVEL_KEYS = {
    "$schema", "schema_version", "id", "title", "eTag", "autoRefresh",
    "baseQueries", "dataSources", "pages", "tiles", "parameters", "queries",
}
_REQUIRED_TOP_LEVEL = {
    "schema_version", "title", "tiles", "baseQueries", "parameters",
    "dataSources", "pages", "queries",
}
_MANUAL_KUSTO_KEYS = {
    "kind", "id", "name", "scopeId", "clusterUri", "database",
    "queryResultsCacheMaxAge",
}
_QUERY_VISUALS = {"card", "table", "timechart", "column"}
_MARKDOWN_VISUAL = "markdownCard"

# Used in every range-bound query: a UTC day [Day, Day+1d) is counted when it
# overlaps the half-open selection [_startTime, _endTime).
_RANGE_PREFIX = (
    "let _from = startofday(_startTime);\n"
    "let _to = _endTime;\n"
    f"let _usage = {TABLE_NAME}\n"
    "    | where Day >= _from and Day < _to;\n"
)
_ACTIVE = "(Requests > 0 or TotalTokens > 0)"
_KUSTO_VAR = re.compile(r"(?<![A-Za-z0-9_])(_[A-Za-z][A-Za-z0-9_]*)")


# ---------------------------------------------------------------------------
# Input validation
# ---------------------------------------------------------------------------

def _require_uuid(value: Any, name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a UUID string")
    try:
        parsed = uuid.UUID(value.strip())
    except ValueError:
        raise ValueError(f"{name} must be a UUID (the Fabric item ID)") from None
    return str(parsed)


def _require_label(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    if "\n" in value or "\r" in value:
        raise ValueError(f"{name} must not contain line breaks")
    return value.strip()


def _require_cluster_uri(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("cluster_uri must be a string")
    uri = value.strip()
    parsed = urlparse(uri)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("cluster_uri must be an https:// Eventhouse query URI")
    if parsed.query or parsed.fragment or parsed.username or parsed.password:
        raise ValueError("cluster_uri must not contain credentials, query or fragment")
    return uri


def _require_min_users(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError("min_team_users must be an integer >= 1")
    return value


# ---------------------------------------------------------------------------
# KQL
# ---------------------------------------------------------------------------

def _q_sum_card(column: str, label: str) -> str:
    return (
        _RANGE_PREFIX
        + "_usage\n"
        + f'| summarize ["{label}"] = sum({column})\n'
        + f'| extend ["{label}"] = coalesce(["{label}"], long(0))'
    )


def _q_active_users_card(label: str) -> str:
    return (
        _RANGE_PREFIX
        + "_usage\n"
        + f"| where isnotempty(UserKey) and {_ACTIVE}\n"
        + "| summarize by UserKey\n"
        + "| count\n"
        + f'| project ["{label}"] = Count'
    )


def _q_freshness_card() -> str:
    return (
        f"{TABLE_NAME}\n"
        "| summarize LatestDay = max(Day)\n"
        '| project ["Latest data day (UTC)"] = iff(isnull(LatestDay), "No data yet", '
        'format_datetime(LatestDay, "yyyy-MM-dd")),\n'
        '    ["Days behind"] = datetime_diff("day", startofday(now()), startofday(LatestDay))'
    )


def _q_daily_trend() -> str:
    return (
        _RANGE_PREFIX
        + f"let _lastCovered = toscalar({TABLE_NAME} | summarize max(Day));\n"
        + "let _daily = _usage\n"
        + "    | summarize InputTokens = sum(PromptTokens), OutputTokens = sum(CompletionTokens),"
        + " AllTokens = sum(TotalTokens) by Day = startofday(Day);\n"
        + "range Day from _from to min_of(_to - 1tick, coalesce(_lastCovered, _from - 1d)) step 1d\n"
        + "| join kind=leftouter _daily on Day\n"
        + "| project Day,\n"
        + '    ["Input tokens"] = coalesce(InputTokens, long(0)),\n'
        + '    ["Output tokens"] = coalesce(OutputTokens, long(0)),\n'
        + '    ["Total tokens"] = coalesce(AllTokens, long(0))\n'
        + "| order by Day asc"
    )


def _q_coverage() -> str:
    def pct(column: str) -> str:
        return (
            f'iff(Tokens > 0, strcat(tostring(round(100.0 * {column} / Tokens, 1)), "%"), "n/a")'
        )

    return (
        _RANGE_PREFIX
        + f"let _latest = toscalar({TABLE_NAME} | summarize max(Day));\n"
        + "let _days = toscalar(_usage | summarize by D = startofday(Day) | count);\n"
        + "_usage\n"
        + "| summarize Tokens = sum(TotalTokens),\n"
        + "    NoUserKey = sumif(TotalTokens, isempty(UserKey)),\n"
        + f'    UnmappedTeam = sumif(TotalTokens, Team == "{UNMAPPED_TEAM}"),\n'
        + f'    UnmappedAgent = sumif(TotalTokens, Agent == "{UNMAPPED_AGENT}"),\n'
        + "    FirstDay = min(Day), LastDay = max(Day)\n"
        + "| extend Tokens = coalesce(Tokens, long(0))\n"
        + "| project Rows = pack_array(\n"
        + '    bag_pack("Check", "Latest data day (UTC)", "Value", iff(isnull(_latest), "No data yet", '
        + 'format_datetime(_latest, "yyyy-MM-dd"))),\n'
        + '    bag_pack("Check", "UTC days counted", "Value", strcat(format_datetime(_from, "yyyy-MM-dd"), '
        + '" to ", format_datetime(startofday(_to - 1tick), "yyyy-MM-dd"))),\n'
        + '    bag_pack("Check", "Days with data in range", "Value", tostring(_days)),\n'
        + '    bag_pack("Check", "Data found from / to", "Value", iff(isnull(FirstDay), "No data in range", '
        + 'strcat(format_datetime(FirstDay, "yyyy-MM-dd"), " to ", format_datetime(LastDay, "yyyy-MM-dd")))),\n'
        + f'    bag_pack("Check", "Tokens without a user key", "Value", {pct("NoUserKey")}),\n'
        + f'    bag_pack("Check", "Tokens in {UNMAPPED_TEAM}", "Value", {pct("UnmappedTeam")}),\n'
        + f'    bag_pack("Check", "Tokens in {UNMAPPED_AGENT}", "Value", {pct("UnmappedAgent")}))\n'
        + "| mv-expand Rows\n"
        + "| project Check = tostring(Rows.Check), Value = tostring(Rows.Value)"
    )


def _q_active_agents_card() -> str:
    return (
        _RANGE_PREFIX
        + "_usage\n"
        + f"| where {_ACTIVE}\n"
        + "| summarize by Agent\n"
        + "| count\n"
        + '| project ["Active agents"] = Count'
    )


def _q_avg_per_request_card() -> str:
    return (
        _RANGE_PREFIX
        + "_usage\n"
        + "| summarize AllTokens = sum(TotalTokens), ModelRequests = sum(Requests)\n"
        + '| project ["Avg tokens per request"] = iff(coalesce(ModelRequests, long(0)) > 0, '
        + "round(1.0 * AllTokens / ModelRequests, 0), real(null))"
    )


def _q_agent_trend() -> str:
    return (
        _RANGE_PREFIX
        + "let _top = _usage | summarize T = sum(TotalTokens) by Agent | top 8 by T desc | project Agent;\n"
        + "_usage\n"
        + '| project Day = startofday(Day), Agent = iff(Agent in (_top), Agent, "Other agents"), TotalTokens\n'
        + '| summarize ["Total tokens"] = sum(TotalTokens) by Day, Agent\n'
        + "| order by Day asc"
    )


def _q_agent_column() -> str:
    return (
        _RANGE_PREFIX
        + "_usage\n"
        + '| summarize ["Input tokens"] = sum(PromptTokens), ["Output tokens"] = sum(CompletionTokens),'
        + " AllTokens = sum(TotalTokens) by Agent\n"
        + "| top 15 by AllTokens desc\n"
        + "| project-away AllTokens"
    )


def _q_agent_table() -> str:
    return (
        _RANGE_PREFIX
        + "let _total = toscalar(_usage | summarize sum(TotalTokens));\n"
        + "let _users = _usage\n"
        + f"    | where isnotempty(UserKey) and {_ACTIVE}\n"
        + "    | summarize by Agent, UserKey\n"
        + "    | summarize ActiveUsers = count() by Agent;\n"
        + "_usage\n"
        + "| summarize InputTokens = sum(PromptTokens), OutputTokens = sum(CompletionTokens),\n"
        + "    AllTokens = sum(TotalTokens), ModelRequests = sum(Requests) by Agent\n"
        + "| join kind=leftouter _users on Agent\n"
        + "| project Agent,\n"
        + '    ["Input tokens"] = InputTokens,\n'
        + '    ["Output tokens"] = OutputTokens,\n'
        + '    ["Total tokens"] = AllTokens,\n'
        + '    ["Model requests"] = ModelRequests,\n'
        + '    ["Active users"] = coalesce(ActiveUsers, long(0)),\n'
        + '    ["Avg tokens per request"] = iff(ModelRequests > 0, round(1.0 * AllTokens / ModelRequests, 0), real(null)),\n'
        + '    ["Share of tokens (%)"] = iff(_total > 0, round(100.0 * AllTokens / _total, 1), real(null))\n'
        + '| order by ["Total tokens"] desc'
    )


def _team_prefix(min_users: int) -> str:
    # Exact distinct users: one row per (Team, UserKey), then count rows.
    return (
        _RANGE_PREFIX
        + f"let _minUsers = {min_users};\n"
        + "let _eligible = _usage\n"
        + f"    | where isnotempty(UserKey) and {_ACTIVE}\n"
        + "    | summarize by Team, UserKey\n"
        + "    | summarize ActiveUsers = count() by Team\n"
        + "    | where ActiveUsers >= _minUsers;\n"
    )


def _q_teams_shown_card(min_users: int) -> str:
    return (
        _team_prefix(min_users)
        + "_eligible\n"
        + "| count\n"
        + '| project ["Teams shown"] = Count'
    )


def _q_team_column(min_users: int) -> str:
    return (
        _team_prefix(min_users)
        + "_usage\n"
        + "| where Team in ((_eligible | project Team))\n"
        + '| summarize ["Total tokens"] = sum(TotalTokens) by Team\n'
        + '| order by ["Total tokens"] desc'
    )


def _q_team_trend(min_users: int) -> str:
    return (
        _team_prefix(min_users)
        + "let _listed = _usage | where Team in ((_eligible | project Team));\n"
        + "let _top = _listed | summarize T = sum(TotalTokens) by Team | top 8 by T desc | project Team;\n"
        + "_listed\n"
        + '| project Day = startofday(Day), Team = iff(Team in (_top), Team, "Other listed teams"), TotalTokens\n'
        + '| summarize ["Total tokens"] = sum(TotalTokens) by Day, Team\n'
        + "| order by Day asc"
    )


def _q_team_table(min_users: int) -> str:
    return (
        _team_prefix(min_users)
        + "_usage\n"
        + "| where Team in ((_eligible | project Team))\n"
        + "| summarize InputTokens = sum(PromptTokens), OutputTokens = sum(CompletionTokens),\n"
        + "    AllTokens = sum(TotalTokens), ModelRequests = sum(Requests) by Team\n"
        + "| join kind=inner _eligible on Team\n"
        + "| project Team,\n"
        + '    ["Active users"] = ActiveUsers,\n'
        + '    ["Input tokens"] = InputTokens,\n'
        + '    ["Output tokens"] = OutputTokens,\n'
        + '    ["Total tokens"] = AllTokens,\n'
        + '    ["Model requests"] = ModelRequests,\n'
        + '    ["Avg tokens per request"] = iff(ModelRequests > 0, round(1.0 * AllTokens / ModelRequests, 0), real(null))\n'
        + '| order by ["Total tokens"] desc'
    )


def _q_unattributed_card() -> str:
    return (
        _RANGE_PREFIX
        + "_usage\n"
        + "| where isempty(UserKey)\n"
        + '| summarize ["Tokens without a user key"] = sum(TotalTokens)\n'
        + '| extend ["Tokens without a user key"] = coalesce(["Tokens without a user key"], long(0))'
    )


def _q_daily_active_users() -> str:
    return (
        _RANGE_PREFIX
        + "_usage\n"
        + f"| where isnotempty(UserKey) and {_ACTIVE}\n"
        + "| summarize by Day = startofday(Day), UserKey\n"
        + '| summarize ["Active users"] = count() by Day\n'
        + "| order by Day asc"
    )


def _q_user_table() -> str:
    return (
        _RANGE_PREFIX
        + "_usage\n"
        + "| where isnotempty(UserKey)\n"
        + "| summarize InputTokens = sum(PromptTokens), OutputTokens = sum(CompletionTokens),\n"
        + "    AllTokens = sum(TotalTokens), ModelRequests = sum(Requests),\n"
        + "    DaySet = make_set(startofday(Day)), AgentSet = make_set(Agent), TeamSet = make_set(Team)\n"
        + "    by UserKey\n"
        + '| project ["User key"] = UserKey,\n'
        + '    Teams = strcat_array(array_sort_asc(TeamSet), ", "),\n'
        + '    ["Input tokens"] = InputTokens,\n'
        + '    ["Output tokens"] = OutputTokens,\n'
        + '    ["Total tokens"] = AllTokens,\n'
        + '    ["Model requests"] = ModelRequests,\n'
        + '    ["Active days"] = array_length(DaySet),\n'
        + '    ["Agents used"] = array_length(AgentSet)\n'
        + '| order by ["User key"] asc'
    )


# ---------------------------------------------------------------------------
# Visual options (shapes follow Microsoft-published schema 52 exports)
# ---------------------------------------------------------------------------

def _chart_options() -> dict:
    return {
        "multipleYAxes": {
            "base": {
                "id": "-1",
                "label": "",
                "columns": [],
                "yAxisMaximumValue": None,
                "yAxisMinimumValue": None,
                "yAxisScale": "linear",
                "horizontalLines": [],
            },
            "additional": [],
            "showMultiplePanels": False,
        },
        "hideLegend": False,
        "legendLocation": "bottom",
        "xColumnTitle": "",
        "xColumn": None,
        "yColumns": None,
        "seriesColumns": None,
        "xAxisScale": "linear",
        "verticalLine": "",
        "crossFilterDisabled": False,
        "drillthroughDisabled": False,
        "crossFilter": [],
        "drillthrough": [],
    }


def _table_options() -> dict:
    return {
        "table__enableRenderLinks": False,
        "colorRulesDisabled": True,
        "colorStyle": "light",
        "crossFilterDisabled": False,
        "drillthroughDisabled": False,
        "crossFilter": [],
        "drillthrough": [],
        "table__renderLinks": [],
        "colorRules": [],
    }


def _color_rule(rule_id: str, operator: str, column: str | None, value: str,
                color: str, icon: str) -> dict:
    return {
        "id": rule_id,
        "ruleType": "colorByCondition",
        "applyToColumn": None,
        "hideText": False,
        "applyTo": "cells",
        "conditions": [{"operator": operator, "column": column, "values": [value]}],
        "chainingOperator": "and",
        "colorStyle": "bold",
        "color": color,
        "tag": "",
        "icon": icon,
        "ruleName": "",
        "visualType": "card",
    }


def _card_options(value_column: str, rules: list[dict]) -> dict:
    return {
        "multiStat__textSize": "auto",
        "multiStat__valueColumn": value_column,
        "colorRulesDisabled": not rules,
        "colorStyle": "light",
        "colorRules": rules,
    }


# ---------------------------------------------------------------------------
# Builder
# ---------------------------------------------------------------------------

class _Builder:
    def __init__(self, seed: str, data_source_id: str) -> None:
        self._seed = seed
        self.data_source_id = data_source_id
        self.tiles: list[dict] = []
        self.queries: list[dict] = []

    def uid(self, label: str) -> str:
        return str(uuid.uuid5(_ID_NAMESPACE, f"{self._seed}|{label}"))

    def query_tile(self, key: str, page_id: str, title: str, visual: str,
                   layout: tuple[int, int, int, int], text: str,
                   options: dict) -> None:
        query_id = self.uid(f"query:{key}")
        used = sorted(set(_KUSTO_VAR.findall(text)) & set(RANGE_VARS))
        self.queries.append({
            "dataSource": {"kind": "inline", "dataSourceId": self.data_source_id},
            "text": text,
            "id": query_id,
            "usedVariables": used,
        })
        self.tiles.append({
            "id": self.uid(f"tile:{key}"),
            "title": title,
            "visualType": visual,
            "pageId": page_id,
            "layout": _layout(layout),
            "queryRef": {"kind": "query", "queryId": query_id},
            "visualOptions": options,
        })

    def note_tile(self, key: str, page_id: str, title: str,
                  layout: tuple[int, int, int, int], markdown: str) -> None:
        self.tiles.append({
            "id": self.uid(f"tile:{key}"),
            "title": title,
            "visualType": _MARKDOWN_VISUAL,
            "pageId": page_id,
            "layout": _layout(layout),
            "markdownText": markdown,
            "visualOptions": {},
        })

    def activity_card(self, key: str, page_id: str, title: str, x: int, y: int,
                      w: int, text: str, column: str, color: str) -> None:
        rule = _color_rule(self.uid(f"rule:{key}"), ">", None, "0", color, "completed")
        self.query_tile(key, page_id, title, "card", (x, y, w, 4), text,
                        _card_options(column, [rule]))


def _layout(box: tuple[int, int, int, int]) -> dict:
    x, y, width, height = box
    return {"x": x, "y": y, "width": width, "height": height}


def make_dashboard(cluster_uri: str, database: str, workspace_id: str, title: str,
                   min_team_users: int = 5, *,
                   data_source_name: str = DEFAULT_DATA_SOURCE_NAME) -> dict:
    """Build the ``RealTimeDashboard.json`` content (schema version 52).

    ``database`` is the KQL database *item ID* (UUID), not its display name.
    ``workspace_id`` is validated and seeds deterministic UUIDv5 IDs; the
    ``manual-kusto`` data source in schema 52 has no workspace property.
    """
    cluster = _require_cluster_uri(cluster_uri)
    database_id = _require_uuid(database, "database")
    workspace = _require_uuid(workspace_id, "workspace_id")
    dashboard_title = _require_label(title, "title")
    source_name = _require_label(data_source_name, "data_source_name")
    min_users = _require_min_users(min_team_users)

    seed = f"{workspace}|{database_id}"
    b = _Builder(seed, str(uuid.uuid5(_ID_NAMESPACE, f"{seed}|datasource")))
    page = {name: b.uid(f"page:{name}") for name in ("overview", "agents", "teams", "users")}

    # Overview ---------------------------------------------------------------
    p = page["overview"]
    b.activity_card("ov_total", p, "Total tokens", 0, 0, 4,
                    _q_sum_card("TotalTokens", "Total tokens"), "Total tokens", "blue")
    b.activity_card("ov_input", p, "Input tokens", 4, 0, 4,
                    _q_sum_card("PromptTokens", "Input tokens"), "Input tokens", "blue")
    b.activity_card("ov_output", p, "Output tokens", 8, 0, 4,
                    _q_sum_card("CompletionTokens", "Output tokens"), "Output tokens", "green")
    b.activity_card("ov_requests", p, "Model requests", 12, 0, 4,
                    _q_sum_card("Requests", "Model requests"), "Model requests", "blue")
    b.activity_card("ov_users", p, "Active users", 16, 0, 4,
                    _q_active_users_card("Active users"), "Active users", "green")
    freshness_rules = [
        _color_rule(b.uid("rule:ov_fresh_ok"), "<", "Days behind", "3", "green", "completed"),
        _color_rule(b.uid("rule:ov_fresh_late"), ">", "Days behind", "2", "yellow", "warning"),
    ]
    b.query_tile("ov_fresh", p, "Latest data day (UTC)", "card", (20, 0, 4, 4),
                 _q_freshness_card(), _card_options("Latest data day (UTC)", freshness_rules))
    b.query_tile("ov_trend", p, "Daily tokens (UTC days)", "timechart", (0, 4, 16, 9),
                 _q_daily_trend(), _chart_options())
    b.query_tile("ov_coverage", p, "Data coverage and freshness", "table", (16, 4, 8, 9),
                 _q_coverage(), _table_options())

    # Agents -----------------------------------------------------------------
    p = page["agents"]
    b.activity_card("ag_active", p, "Active agents", 0, 0, 6,
                    _q_active_agents_card(), "Active agents", "blue")
    b.query_tile("ag_avg", p, "Avg tokens per request", "card", (6, 0, 6, 4),
                 _q_avg_per_request_card(), _card_options("Avg tokens per request", []))
    b.note_tile("ag_note", p, "About agents", (12, 0, 12, 4),
                "**Agent** is the AI application or gateway subscription that sent the model call. "
                f"*{UNMAPPED_AGENT}* collects calls that could not be matched to a known agent. "
                "Input = prompt tokens, output = completion tokens.")
    b.query_tile("ag_trend", p, "Daily total tokens by agent", "timechart", (0, 4, 14, 8),
                 _q_agent_trend(), _chart_options())
    b.query_tile("ag_column", p, "Input and output tokens by agent", "column", (14, 4, 10, 8),
                 _q_agent_column(), _chart_options())
    b.query_tile("ag_table", p, "Agent detail", "table", (0, 12, 24, 9),
                 _q_agent_table(), _table_options())

    # Teams ------------------------------------------------------------------
    p = page["teams"]
    b.activity_card("tm_shown", p, f"Teams with {min_users}+ active users", 0, 0, 6,
                    _q_teams_shown_card(min_users), "Teams shown", "green")
    b.note_tile("tm_note", p, "How teams are shown", (6, 0, 18, 4),
                f"Only teams with **at least {min_users} distinct active users** in the selected range "
                "appear on this page (users without a user key are not counted). This is a display "
                "rule, not access control: totals on other pages include all teams.")
    b.query_tile("tm_column", p, "Total tokens by team", "column", (0, 4, 10, 8),
                 _q_team_column(min_users), _chart_options())
    b.query_tile("tm_trend", p, "Daily total tokens by team", "timechart", (10, 4, 14, 8),
                 _q_team_trend(min_users), _chart_options())
    b.query_tile("tm_table", p, "Team detail", "table", (0, 12, 24, 9),
                 _q_team_table(min_users), _table_options())

    # Users (admin only by governance) ----------------------------------------
    p = page["users"]
    b.note_tile("us_note", p, "Admin-only page", (0, 0, 12, 4),
                "**For designated administrators only.** Users appear as pseudonymous keys, "
                "never names. This label does not restrict access: anyone who can open the "
                "dashboard can open this page, so limit who can open the whole dashboard.")
    b.activity_card("us_users", p, "Users with activity", 12, 0, 6,
                    _q_active_users_card("Users with activity"), "Users with activity", "green")
    b.query_tile("us_unattributed", p, "Tokens without a user key", "card", (18, 0, 6, 4),
                 _q_unattributed_card(), _card_options("Tokens without a user key", []))
    b.query_tile("us_dau", p, "Daily active users", "timechart", (0, 4, 24, 7),
                 _q_daily_active_users(), _chart_options())
    b.query_tile("us_table", p, "Usage by user key", "table", (0, 11, 24, 10),
                 _q_user_table(), _table_options())

    return {
        "schema_version": SCHEMA_VERSION,
        "title": dashboard_title,
        "autoRefresh": {"enabled": False},
        "baseQueries": [],
        "tiles": b.tiles,
        "dataSources": [{
            "id": b.data_source_id,
            "name": source_name,
            "clusterUri": cluster,
            "database": database_id,
            "kind": "manual-kusto",
            "scopeId": "kusto",
        }],
        "pages": [
            {"name": "Overview", "id": page["overview"]},
            {"name": "Agents", "id": page["agents"]},
            {"name": "Teams", "id": page["teams"]},
            {"name": "Users (admin only)", "id": page["users"]},
        ],
        "parameters": [{
            "kind": "duration",
            "id": b.uid("parameter:time-range"),
            "displayName": "Time range",
            "description": "UTC days that overlap the selected range are included.",
            "beginVariableName": START_VAR,
            "endVariableName": END_VAR,
            "defaultValue": {"kind": "dynamic", "count": 30, "unit": "days"},
            "showOnPages": {"kind": "all"},
        }],
        "queries": b.queries,
    }


def dashboard_to_json(dashboard: dict) -> str:
    """Serialise a dashboard definition deterministically (UTF-8 safe)."""
    return json.dumps(dashboard, indent=2, ensure_ascii=False) + "\n"


# ---------------------------------------------------------------------------
# Offline structural validation
# ---------------------------------------------------------------------------

def _is_uuid(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    try:
        return str(uuid.UUID(value)) == value
    except ValueError:
        return False


def _is_label(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip()) and "\n" not in value and "\r" not in value


def validate_dashboard(dashboard: dict) -> list[str]:
    """Return a list of problems; empty means the definition passed.

    Covers the schema 52 top level and ``manual-kusto`` data source rules from
    the public schema, plus the load-time rules Microsoft documents (RFC 4122
    IDs, unique IDs per category, each query referenced exactly once). Tile,
    query and parameter sub-schemas are checked against published exports.
    """
    errors: list[str] = []
    if not isinstance(dashboard, dict):
        return ["dashboard must be an object"]

    keys = set(dashboard)
    for missing in sorted(_REQUIRED_TOP_LEVEL - keys):
        errors.append(f"missing top-level property {missing}")
    for extra in sorted(keys - _TOP_LEVEL_KEYS):
        errors.append(f"unexpected top-level property {extra}")
    if dashboard.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"schema_version must be {SCHEMA_VERSION!r}")
    if not _is_label(dashboard.get("title")):
        errors.append("title must be a non-empty single-line string")
    auto = dashboard.get("autoRefresh")
    if auto is not None and not (isinstance(auto, dict) and isinstance(auto.get("enabled"), bool)):
        errors.append("autoRefresh.enabled must be a boolean")

    def items(name: str) -> list:
        value = dashboard.get(name, [])
        if not isinstance(value, list):
            errors.append(f"{name} must be an array")
            return []
        return value

    pages, tiles, queries = items("pages"), items("tiles"), items("queries")
    sources, params, base_queries = items("dataSources"), items("parameters"), items("baseQueries")

    for name, entries in (("pages", pages), ("tiles", tiles), ("queries", queries),
                          ("dataSources", sources), ("parameters", params),
                          ("baseQueries", base_queries)):
        seen: set[str] = set()
        for index, entry in enumerate(entries):
            entry_id = entry.get("id") if isinstance(entry, dict) else None
            if not _is_uuid(entry_id):
                errors.append(f"/{name}/{index}/id is not an RFC 4122 UUID")
            elif entry_id in seen:
                errors.append(f"/{name}/{index}/id is duplicated")
            else:
                seen.add(entry_id)

    if not pages:
        errors.append("pages must contain at least one page")
    for index, page in enumerate(pages):
        if set(page) != {"id", "name"} or not _is_label(page.get("name")):
            errors.append(f"/pages/{index} must have exactly id and a non-empty name")
    page_ids = {p.get("id") for p in pages}

    source_ids = set()
    for index, source in enumerate(sources):
        source_ids.add(source.get("id"))
        if source.get("kind") != "manual-kusto":
            errors.append(f"/dataSources/{index}/kind must be manual-kusto")
        if source.get("scopeId") != "kusto":
            errors.append(f"/dataSources/{index}/scopeId must be kusto")
        for field in ("name", "clusterUri", "database"):
            if not isinstance(source.get(field), str):
                errors.append(f"/dataSources/{index}/{field} must be a string")
        for extra in sorted(set(source) - _MANUAL_KUSTO_KEYS):
            errors.append(f"/dataSources/{index} has unexpected property {extra}")

    variables: set[str] = set()
    for index, param in enumerate(params):
        if param.get("kind") == "duration":
            for field in ("beginVariableName", "endVariableName"):
                if not isinstance(param.get(field), str):
                    errors.append(f"/parameters/{index}/{field} is required")
                else:
                    variables.add(param[field])
            if not _is_label(param.get("displayName")):
                errors.append(f"/parameters/{index}/displayName must be a non-empty string")
            if not isinstance(param.get("defaultValue"), dict):
                errors.append(f"/parameters/{index}/defaultValue is required")
            show = param.get("showOnPages", {})
            if show.get("kind") == "selection":
                if not set(show.get("pageIds", [])) <= page_ids:
                    errors.append(f"/parameters/{index}/showOnPages references unknown page")
            elif show.get("kind") != "all":
                errors.append(f"/parameters/{index}/showOnPages.kind must be all or selection")
        elif isinstance(param.get("variableName"), str):
            variables.add(param["variableName"])

    query_ids = set()
    for index, query in enumerate(queries):
        query_ids.add(query.get("id"))
        ref = query.get("dataSource", {})
        if ref.get("kind") != "inline" or ref.get("dataSourceId") not in source_ids:
            errors.append(f"/queries/{index}/dataSource must be inline and reference a data source")
        if set(ref) - {"kind", "dataSourceId"}:
            errors.append(f"/queries/{index}/dataSource must not carry connection details")
        text = query.get("text")
        if not isinstance(text, str) or not text.strip():
            errors.append(f"/queries/{index}/text must be non-empty")
            continue
        used = query.get("usedVariables")
        if not isinstance(used, list):
            errors.append(f"/queries/{index}/usedVariables must be an array")
            continue
        referenced = {v for v in _KUSTO_VAR.findall(text) if v in variables}
        if set(used) != referenced:
            errors.append(f"/queries/{index}/usedVariables {sorted(used)} != referenced {sorted(referenced)}")
        if not set(used) <= variables:
            errors.append(f"/queries/{index}/usedVariables names an undeclared parameter")

    references: dict[str, int] = {}

    def count_ref(query_id: Any) -> None:
        references[query_id] = references.get(query_id, 0) + 1

    occupied: dict[str, set[tuple[int, int]]] = {}
    for index, tile in enumerate(tiles):
        where = f"/tiles/{index}"
        if tile.get("pageId") not in page_ids:
            errors.append(f"{where}/pageId references unknown page")
        if not _is_label(tile.get("title")):
            errors.append(f"{where}/title must be a non-empty single-line string")
        if not isinstance(tile.get("visualOptions"), dict):
            errors.append(f"{where}/visualOptions must be an object")
        visual = tile.get("visualType")
        if visual == _MARKDOWN_VISUAL:
            if "queryRef" in tile or not isinstance(tile.get("markdownText"), str):
                errors.append(f"{where} markdown tiles need markdownText and no queryRef")
        elif visual in _QUERY_VISUALS:
            ref = tile.get("queryRef", {})
            if ref.get("kind") != "query" or not _is_uuid(ref.get("queryId")) or set(ref) != {"kind", "queryId"}:
                errors.append(f"{where}/queryRef must be {{kind: query, queryId: <uuid>}}")
            else:
                count_ref(ref["queryId"])
        else:
            errors.append(f"{where}/visualType {visual!r} is not used by this package")
        layout = tile.get("layout", {})
        box = [layout.get(k) for k in ("x", "y", "width", "height")]
        if not all(isinstance(v, int) and not isinstance(v, bool) for v in box):
            errors.append(f"{where}/layout needs integer x, y, width, height")
            continue
        x, y, width, height = box
        if x < 0 or y < 0 or width < 1 or height < 1 or x + width > GRID_COLUMNS:
            errors.append(f"{where}/layout is outside the {GRID_COLUMNS}-column grid")
            continue
        cells = {(cx, cy) for cx in range(x, x + width) for cy in range(y, y + height)}
        page_cells = occupied.setdefault(tile.get("pageId"), set())
        if cells & page_cells:
            errors.append(f"{where}/layout overlaps another tile")
        page_cells |= cells

    for base in base_queries:
        count_ref(base.get("queryId"))
    for param in params:
        source = param.get("dataSource")
        if isinstance(source, dict) and isinstance(source.get("queryRef"), dict):
            count_ref(source["queryRef"].get("queryId"))

    for query_id in sorted(query_ids, key=str):
        if references.get(query_id, 0) != 1:
            errors.append(f"query {query_id} is referenced {references.get(query_id, 0)} times (must be 1)")
    for query_id in sorted(set(references) - query_ids, key=str):
        errors.append(f"reference to unknown query {query_id}")
    for page_id in page_ids:
        if page_id not in occupied:
            errors.append(f"page {page_id} has no tiles")
    return errors


if __name__ == "__main__":  # pragma: no cover - manual rendering helper
    import argparse
    import sys

    parser = argparse.ArgumentParser(description="Render RealTimeDashboard.json to stdout")
    parser.add_argument("--cluster-uri", required=True)
    parser.add_argument("--database-id", required=True, help="KQL database item ID (UUID)")
    parser.add_argument("--workspace-id", required=True)
    parser.add_argument("--title", default="Token usage")
    parser.add_argument("--min-team-users", type=int, default=5)
    args = parser.parse_args()
    rendered = make_dashboard(args.cluster_uri, args.database_id, args.workspace_id,
                              args.title, args.min_team_users)
    problems = validate_dashboard(rendered)
    if problems:
        sys.stderr.write("\n".join(problems) + "\n")
        sys.exit(1)
    sys.stdout.write(dashboard_to_json(rendered))
