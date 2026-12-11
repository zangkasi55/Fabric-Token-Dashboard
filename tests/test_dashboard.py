import copy
import json
import re
import unittest
import uuid

from token_dashboard.dashboard import (
    TABLE_COLUMNS,
    TABLE_NAME,
    dashboard_to_json,
    make_dashboard,
    validate_dashboard,
)

CLUSTER = "https://trd-example.z0.kusto.fabric.microsoft.com"
DATABASE = "171ef526-9c3d-4a3e-9fa9-6a4bf8f644be"
WORKSPACE = "0d5c4b3a-2e1f-4a5b-8c7d-9e0f1a2b3c4d"
RANGE_FILTER = "where Day >= _from and Day < _to"


def build(**overrides):
    args = dict(cluster_uri=CLUSTER, database=DATABASE, workspace_id=WORKSPACE,
                title="Token usage")
    args.update(overrides)
    return make_dashboard(**args)


def tiles_on(dashboard, page_name):
    page_id = next(p["id"] for p in dashboard["pages"] if p["name"].startswith(page_name))
    return [t for t in dashboard["tiles"] if t["pageId"] == page_id]


def query_for(dashboard, tile):
    query_id = tile["queryRef"]["queryId"]
    return next(q for q in dashboard["queries"] if q["id"] == query_id)


class ShapeTests(unittest.TestCase):
    def setUp(self):
        self.d = build()

    def test_validates_clean(self):
        self.assertEqual(validate_dashboard(self.d), [])

    def test_top_level_matches_documented_definition(self):
        self.assertEqual(self.d["schema_version"], "52")
        self.assertEqual(self.d["autoRefresh"], {"enabled": False})
        self.assertEqual(self.d["baseQueries"], [])
        self.assertEqual(set(self.d), {"schema_version", "title", "autoRefresh", "baseQueries",
                                       "tiles", "dataSources", "pages", "parameters", "queries"})

    def test_data_source_uses_database_item_id(self):
        (source,) = self.d["dataSources"]
        self.assertEqual(source["kind"], "manual-kusto")
        self.assertEqual(source["scopeId"], "kusto")
        self.assertEqual(source["database"], DATABASE)
        self.assertEqual(source["clusterUri"], CLUSTER)
        self.assertEqual(source["name"], "Token usage")
        self.assertNotIn("workspace", source)

    def test_custom_source_label(self):
        d = build(data_source_name="AI gateway usage")
        self.assertEqual(d["dataSources"][0]["name"], "AI gateway usage")

    def test_pages(self):
        self.assertEqual([p["name"] for p in self.d["pages"]],
                         ["Overview", "Agents", "Teams", "Users (admin only)"])

    def test_duration_parameter_on_all_pages(self):
        (param,) = self.d["parameters"]
        self.assertEqual(param["kind"], "duration")
        self.assertEqual(param["beginVariableName"], "_startTime")
        self.assertEqual(param["endVariableName"], "_endTime")
        self.assertEqual(param["showOnPages"], {"kind": "all"})
        self.assertEqual(param["defaultValue"], {"kind": "dynamic", "count": 30, "unit": "days"})

    def test_all_ids_are_rfc4122_and_unique(self):
        for section in ("pages", "tiles", "queries", "dataSources", "parameters"):
            ids = [e["id"] for e in self.d[section]]
            self.assertEqual(len(ids), len(set(ids)), section)
            for value in ids:
                self.assertEqual(str(uuid.UUID(value)), value)
                self.assertEqual(uuid.UUID(value).variant, uuid.RFC_4122)

    def test_each_query_referenced_exactly_once(self):
        refs = [t["queryRef"]["queryId"] for t in self.d["tiles"] if "queryRef" in t]
        self.assertEqual(sorted(refs), sorted(q["id"] for q in self.d["queries"]))
        self.assertEqual(len(refs), len(set(refs)))

    def test_queries_bind_inline_to_source(self):
        source_id = self.d["dataSources"][0]["id"]
        for q in self.d["queries"]:
            self.assertEqual(q["dataSource"], {"kind": "inline", "dataSourceId": source_id})

    def test_visual_types(self):
        kinds = {t["visualType"] for t in self.d["tiles"]}
        self.assertEqual(kinds, {"card", "timechart", "table", "column", "markdownCard"})
        for page in ("Overview", "Agents", "Teams", "Users"):
            page_kinds = {t["visualType"] for t in tiles_on(self.d, page)}
            self.assertIn("card", page_kinds, page)
            self.assertIn("timechart", page_kinds, page)
        for page in ("Agents", "Teams", "Users"):
            self.assertIn("table", {t["visualType"] for t in tiles_on(self.d, page)}, page)

    def test_card_value_column_is_produced(self):
        for tile in self.d["tiles"]:
            if tile["visualType"] == "card":
                column = tile["visualOptions"]["multiStat__valueColumn"]
                self.assertIn(f'["{column}"]', query_for(self.d, tile)["text"], tile["title"])

    def test_color_rule_ids_unique(self):
        ids = [r["id"] for t in self.d["tiles"] for r in t["visualOptions"].get("colorRules", [])]
        self.assertTrue(ids)
        self.assertEqual(len(ids), len(set(ids)))
        for value in ids:
            uuid.UUID(value)

    def test_deterministic_and_scoped(self):
        self.assertEqual(build(), self.d)
        other = build(workspace_id="11111111-2222-4333-8444-555555555555")
        self.assertNotEqual(other["tiles"][0]["id"], self.d["tiles"][0]["id"])

    def test_json_round_trip(self):
        self.assertEqual(json.loads(dashboard_to_json(self.d)), self.d)


class QueryTests(unittest.TestCase):
    def setUp(self):
        self.d = build()

    def test_used_variables_match_text(self):
        for q in self.d["queries"]:
            present = sorted(v for v in ("_endTime", "_startTime")
                             if re.search(rf"(?<![A-Za-z0-9_]){v}\b", q["text"]))
            self.assertEqual(q["usedVariables"], present)

    def test_half_open_utc_day_filter(self):
        ranged = [q for q in self.d["queries"] if q["usedVariables"]]
        self.assertGreater(len(ranged), 15)
        for q in ranged:
            self.assertIn("let _from = startofday(_startTime);", q["text"])
            self.assertIn("let _to = _endTime;", q["text"])
            self.assertIn(RANGE_FILTER, q["text"])
            self.assertNotIn("between", q["text"])

    def test_only_fixed_table_and_columns(self):
        known = {name for name, _ in TABLE_COLUMNS}
        for q in self.d["queries"]:
            self.assertIn(TABLE_NAME, q["text"])
            for name in re.findall(r"\b(PromptTokens|CompletionTokens|TotalTokens|Requests|UserKey|Team|Agent|Day)\b", q["text"]):
                self.assertIn(name, known)

    def test_exact_distinct_counts(self):
        for q in self.d["queries"]:
            self.assertNotIn("dcount", q["text"])
            self.assertNotIn("hll", q["text"])

    def test_team_threshold_and_exact_users(self):
        teams = [t for t in tiles_on(self.d, "Teams") if "queryRef" in t]
        self.assertEqual(len(teams), 4)
        for tile in teams:
            text = query_for(self.d, tile)["text"]
            self.assertIn("let _minUsers = 5;", text)
            self.assertIn("isnotempty(UserKey)", text)
            self.assertIn("summarize by Team, UserKey", text)
            self.assertIn("ActiveUsers >= _minUsers", text)

    def test_custom_threshold(self):
        d = build(min_team_users=8)
        texts = [query_for(d, t)["text"] for t in tiles_on(d, "Teams") if "queryRef" in t]
        self.assertTrue(all("let _minUsers = 8;" in text for text in texts))
        self.assertEqual(validate_dashboard(d), [])

    def test_freshness_is_latest_covered_day(self):
        tile = next(t for t in self.d["tiles"] if t["title"] == "Latest data day (UTC)")
        q = query_for(self.d, tile)
        self.assertIn("max(Day)", q["text"])
        self.assertEqual(q["usedVariables"], [])
        coverage = next(t for t in self.d["tiles"] if t["title"] == "Data coverage and freshness")
        text = query_for(self.d, coverage)["text"]
        for label in ("Latest data day (UTC)", "Tokens without a user key",
                      "Unmapped team", "Unmapped agent", "UTC days counted"):
            self.assertIn(label, text)

    def test_trend_does_not_extend_past_latest_data(self):
        tile = next(t for t in self.d["tiles"] if t["title"] == "Daily tokens (UTC days)")
        text = query_for(self.d, tile)["text"]
        self.assertIn("min_of(_to - 1tick, coalesce(_lastCovered", text)

    def test_users_page_is_pseudonymous_and_not_ranked(self):
        for tile in tiles_on(self.d, "Users"):
            if "queryRef" in tile:
                text = query_for(self.d, tile)["text"]
                self.assertNotIn("top ", text)
                self.assertNotIn("rank", text.lower())
        table = next(t for t in tiles_on(self.d, "Users") if t["visualType"] == "table")
        self.assertIn('order by ["User key"] asc', query_for(self.d, table)["text"])
        note = next(t for t in tiles_on(self.d, "Users") if t["visualType"] == "markdownCard")
        self.assertIn("administrators only", note["markdownText"])
        self.assertIn("does not restrict access", note["markdownText"])

    def test_no_cost_names_or_m365_claims(self):
        blob = dashboard_to_json(self.d).lower()
        for word in ("cost", "credit", "price", "$", "upn", "email", "displayname\": \"user",
                     "copilot", "leaderboard", "performance"):
            self.assertNotIn(word, blob, word)


class ValidationTests(unittest.TestCase):
    def test_rejects_bad_inputs(self):
        bad = [
            dict(cluster_uri="http://x.kusto.fabric.microsoft.com"),
            dict(cluster_uri="https://"),
            dict(cluster_uri="https://u:p@x.kusto.fabric.microsoft.com"),
            dict(database="TokenUsageDb"),
            dict(workspace_id="my-workspace"),
            dict(title=""),
            dict(title="two\nlines"),
            dict(min_team_users=0),
            dict(min_team_users=True),
            dict(min_team_users=5.0),
            dict(data_source_name=" "),
        ]
        for overrides in bad:
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                build(**overrides)

    def test_installer_positional_contract(self):
        d = make_dashboard(CLUSTER, DATABASE, WORKSPACE, "AI Token Usage (sample)", 5)
        self.assertEqual(validate_dashboard(d), [])
        self.assertEqual(d["title"], "AI Token Usage (sample)")
        self.assertEqual(d["dataSources"][0]["clusterUri"], CLUSTER)

    def test_database_uuid_normalised(self):
        d = build(database=DATABASE.upper())
        self.assertEqual(d["dataSources"][0]["database"], DATABASE)

    def test_validator_catches_shared_query(self):
        d = build()
        d["tiles"][1]["queryRef"]["queryId"] = d["tiles"][0]["queryRef"]["queryId"]
        problems = validate_dashboard(d)
        self.assertTrue(any("referenced 2 times" in p for p in problems))
        self.assertTrue(any("referenced 0 times" in p for p in problems))

    def test_validator_catches_bad_uuid_and_overlap(self):
        d = build()
        d["tiles"][0]["id"] = "my-tile-0001-0000-0000-000000000001"
        d["tiles"][1]["layout"] = dict(d["tiles"][0]["layout"])
        problems = validate_dashboard(d)
        self.assertTrue(any("RFC 4122" in p for p in problems))
        self.assertTrue(any("overlaps" in p for p in problems))

    def test_validator_catches_schema_violations(self):
        d = build()
        d["dataSources"][0]["workspace"] = WORKSPACE
        d["extra"] = 1
        d["queries"][0]["usedVariables"] = []
        d["tiles"][0]["layout"]["width"] = 30
        problems = validate_dashboard(d)
        for needle in ("unexpected property workspace", "unexpected top-level property extra",
                       "usedVariables", "grid"):
            self.assertTrue(any(needle in p for p in problems), needle)

    def test_validator_does_not_mutate(self):
        d = build()
        snapshot = copy.deepcopy(d)
        validate_dashboard(d)
        self.assertEqual(d, snapshot)


if __name__ == "__main__":
    unittest.main()
