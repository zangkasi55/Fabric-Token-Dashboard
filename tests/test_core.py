"""Core installer/ingestion tests. Stdlib unittest, mock transports only, no network.

Run: python -m unittest discover -s tests -v
"""

import base64
import copy
import csv
import datetime as dt
import io
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
import unittest.mock
import urllib.request

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(TESTS_DIR)
sys.path.insert(0, ROOT)
sys.path.insert(0, TESTS_DIR)

from fakes import (APIM_ID, CLIENT, FAKE_TOKEN, LAWS, MON_SECRET, PSEUDO_KEY, QUERY_URI, SECRET, TENANT, WS,  # noqa: E402
                   FakeFabric, FakeKusto, FakeTransport, jresp, token_route)

from token_dashboard import cli  # noqa: E402
from token_dashboard.auth import ClientSecretCredential, ManagedIdentityCredential  # noqa: E402
from token_dashboard.config import Attribution, load_config, parse_config  # noqa: E402
from token_dashboard.deploy import ensure_deployment, pick_item  # noqa: E402
from token_dashboard.demo import run_demo  # noqa: E402
from token_dashboard.errors import (ConfigError, ConflictError, DataValidationError, HttpError,  # noqa: E402
                                    SafetyError, SourceError)
from token_dashboard.fabric import FabricClient  # noqa: E402
from token_dashboard.graph import GraphDirectory  # noqa: E402
from token_dashboard.ingest import (SOURCE_COLUMNS, LogAnalyticsSource, SourceRow, build_source_query,  # noqa: E402
                                    build_usage_rows, kql_str, make_window, parse_source_response)
from token_dashboard.kusto import (KustoClient, build_snapshot_plan, read_stats, validate_query_uri,  # noqa: E402
                                   verify_schema, write_snapshot)
from token_dashboard.mapping import Mappings, load_agent_map  # noqa: E402
from token_dashboard.privacy import Pseudonymizer, load_pseudonymizer  # noqa: E402
from token_dashboard.redact import Log, clear_registered_secrets, redact, register_secret  # noqa: E402
from token_dashboard.schema import TABLE, UNMAPPED_AGENT, UNMAPPED_TEAM, UsageRow, validate_rows  # noqa: E402
from token_dashboard.state import StateStore  # noqa: E402
from token_dashboard.transport import HttpClient, Response, UrllibTransport, extract_error  # noqa: E402

OID1 = "12345678-1234-4234-8234-123456789abc"
OID2 = "87654321-4321-4321-8321-cba987654321"
OID3 = "0f0f0f0f-1111-4222-8333-444455556666"
NOW = dt.datetime(2026, 12, 11, 5, 0, 0, tzinfo=dt.timezone.utc)


def no_sleep(_seconds):
    return None


def quiet_log():
    return Log(stream=io.StringIO(), err_stream=io.StringIO())


def log_text(log):
    return log.stream.getvalue() + log.err_stream.getvalue()


def base_raw(**overrides):
    raw = {
        "deployment_name": "ai-tokens",
        "tenant_id": TENANT,
        "identities": {
            "fabric": {"type": "client_secret", "client_id": CLIENT, "client_secret_env": "TD_FABRIC_CLIENT_SECRET"},
            "monitor": {"type": "client_secret", "client_id": CLIENT, "client_secret_env": "TD_MONITOR_CLIENT_SECRET"},
            "graph": {"same_as": "monitor"},
        },
        "fabric": {"workspace_id": WS},
        "source": {"log_analytics_workspace_id": LAWS, "apim_resource_id": APIM_ID, "lookback_days": 3,
                   "user_attribution": {"enabled": True, "trusted_api_ids": ["chat-api"]}},
        "mappings": {"agent_map_csv": "agents.csv"},
        "graph": {"enabled": True},
        "load": {"keep_history_days": 30},
    }
    raw.update(overrides)
    return raw


ENV = {"TD_FABRIC_CLIENT_SECRET": SECRET, "TD_MONITOR_CLIENT_SECRET": MON_SECRET, "TD_PSEUDONYM_KEY": PSEUDO_KEY}


class TempDirCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="_t_", dir=TESTS_DIR)
        clear_registered_secrets()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write_config(self, raw=None):
        path = os.path.join(self.tmp, "config.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(raw or base_raw(), fh)
        with open(os.path.join(self.tmp, "agents.csv"), "w", encoding="utf-8") as fh:
            fh.write("\ufeffapim_subscription_id,agent_name\nhr-assistant,HR Assistant\n")
        return path


# ---------------------------------------------------------------------------------------------
class ConfigTests(TempDirCase):
    def test_example_config_rejects_placeholders(self):
        with self.assertRaisesRegex(ConfigError, "placeholder"):
            load_config(os.path.join(ROOT, "config.example.json"))

    def test_valid_config_and_sample_isolation(self):
        path = self.write_config()
        live = load_config(path)
        sample = load_config(path, sample=True)
        self.assertEqual(live.mode, "live")
        self.assertEqual(sample.deployment_name, "ai-tokens-sample")
        self.assertNotEqual(live.eventhouse_name, sample.eventhouse_name)
        self.assertNotEqual(live.database_name, sample.database_name)
        self.assertNotEqual(live.dashboard_name, sample.dashboard_name)
        self.assertEqual(sample.required_roles(), ("fabric",))
        self.assertEqual(live.identity_for("graph").client_secret_env, "TD_MONITOR_CLIENT_SECRET")

    def test_rejections(self):
        cases = [
            ({"tenant_id": "not-a-guid"}, "tenant_id"),
            ({"source": {"apim_resource_id": "/subscriptions/x/resourceGroups/rg\"/providers/Microsoft.ApiManagement/service/a"}},
             "apim_resource_id"),
            ({"source": {"user_attribution": {"enabled": True}}}, "trusted_api_ids"),
            ({"source": {"user_attribution": {"backend_header": "Authorization"}}}, "credential header"),
            ({"identities": {"fabric": {"client_id": CLIENT, "client_secret": "x"}}}, "Secrets must not"),
            ({"fabric": {"workspace_id": WS, "database_name": "Usage_sample"}}, "sample suffix"),
            ({"unknown_key": 1}, "Unknown top-level"),
            ({"load": {"keep_history_days": 1}}, "keep_history_days"),
        ]
        for override, pattern in cases:
            raw = base_raw()
            for k, v in override.items():
                if isinstance(v, dict) and isinstance(raw.get(k), dict) and k != "identities":
                    merged = copy.deepcopy(raw[k])
                    merged.update(v)
                    raw[k] = merged
                else:
                    raw[k] = v
            with self.subTest(pattern=pattern):
                with self.assertRaisesRegex(ConfigError, pattern):
                    parse_config(raw)

    def test_show_config_never_prints_secrets(self):
        path = self.write_config()
        log = quiet_log()
        rc = cli.main(["show-config", "--config", path], env=ENV, transport=FakeTransport(), log=log)
        self.assertEqual(rc, 0)
        out = log_text(log)
        for secret in (SECRET, MON_SECRET, PSEUDO_KEY):
            self.assertNotIn(secret, out)
        view = json.loads(log.stream.getvalue())
        self.assertTrue(view["identities"]["fabric"]["client_secret_env_is_set"])
        self.assertTrue(view["privacy"]["pseudonym_key_is_set"])

    def test_cli_help_mentions_commands(self):
        parser = cli.build_parser()
        text = parser.format_help()
        for cmd in ("demo", "genkey", "show-config", "source-query", "doctor", "install", "refresh"):
            self.assertIn(cmd, text)


# ---------------------------------------------------------------------------------------------
class TransportAndRedactionTests(unittest.TestCase):
    def setUp(self):
        clear_registered_secrets()

    def test_redaction(self):
        register_secret("SuperSecretValue123")
        text = redact(f"x SuperSecretValue123 Authorization: Bearer abc.def {FAKE_TOKEN} client_secret=zzz")
        self.assertNotIn("SuperSecretValue123", text)
        self.assertNotIn(FAKE_TOKEN, text)
        self.assertNotIn("zzz", text)

    def test_origin_guard_and_redirects(self):
        t = FakeTransport()
        t.add("GET", r"^https://api\.fabric\.microsoft\.com/redir", jresp(302, None, {"Location": "https://evil.example.com"}))
        http = HttpClient(t, "Fabric REST", ["https://api.fabric.microsoft.com"], sleep=no_sleep)
        with self.assertRaises(SafetyError):
            http.request("GET", "https://evil.example.com/v1/x", headers={"Authorization": "Bearer t"})
        with self.assertRaises(SafetyError):
            http.request("GET", "https://api.fabric.microsoft.com.evil.example.com/v1")
        with self.assertRaises(SafetyError):
            http.request("GET", "https://api.fabric.microsoft.com/redir")
        self.assertEqual(len(t.calls), 1)

    def test_safe_retry_bounded_and_unsafe_not_retried(self):
        sleeps = []
        t = FakeTransport()
        t.add("GET", "/read", [jresp(429, None, {"Retry-After": "999"}), jresp(503), jresp(200, {"ok": 1})])
        t.add("POST", "/create", jresp(503))
        http = HttpClient(t, "svc", ["https://api.fabric.microsoft.com"], sleep=sleeps.append)
        self.assertEqual(http.request("GET", "https://api.fabric.microsoft.com/read", safe_retry=True).status, 200)
        self.assertLessEqual(max(sleeps), 60.0)
        resp = http.request("POST", "https://api.fabric.microsoft.com/create", json_body={})
        self.assertEqual(resp.status, 503)
        self.assertEqual(sum(1 for c in t.calls if c[1].endswith("/create")), 1)

    def test_error_messages_are_not_reflected(self):
        code, detail, rid = extract_error({"error": {"code": "SemanticError", "message": f"user {OID1} query x"}})
        self.assertEqual(code, "SemanticError")
        self.assertNotIn(OID1, detail)
        http = HttpClient(FakeTransport(), "Log Analytics", ["https://api.loganalytics.azure.com"])
        with self.assertRaises(HttpError) as ctx:
            http.raise_for_status(Response(400, {}, json.dumps({"error": {"code": "BadArgumentError",
                                                                          "message": f"secret {OID1}"}}).encode()))
        self.assertIn("BadArgumentError", str(ctx.exception))
        self.assertNotIn(OID1, str(ctx.exception))
        code, detail, _ = extract_error({"error": "invalid_client",
                                         "error_description": "AADSTS7000215: Invalid client secret provided. Trace ID: x"})
        self.assertEqual((code, detail), ("invalid_client", "AADSTS7000215"))

    def test_imds_opener_bypasses_proxy(self):
        proxy = "http://proxy.invalid:3128"
        patched = {k: v for k, v in os.environ.items() if k.lower() not in ("no_proxy", "http_proxy", "https_proxy")}
        patched.update({"http_proxy": proxy, "HTTP_PROXY": proxy, "https_proxy": proxy, "HTTPS_PROXY": proxy})
        with unittest.mock.patch.dict(os.environ, patched, clear=True):
            transport = UrllibTransport()
        imds = transport.opener_for("http://169.254.169.254/metadata/identity/oauth2/token")
        default = transport.opener_for("https://api.fabric.microsoft.com/v1")
        self.assertIsNot(imds, default)

        def proxied(opener):
            return [h for h in opener.handlers if isinstance(h, urllib.request.ProxyHandler) and h.proxies]
        # The environment proxy is honoured for HTTPS service calls but never for the metadata endpoint.
        self.assertTrue(proxied(default))
        self.assertEqual(proxied(imds), [])
        self.assertFalse(any(isinstance(h, urllib.request.ProxyHandler) for h in imds.handle_open.get("http", [])))

    def test_client_secret_credential_caches_and_redacts(self):
        t = FakeTransport()
        scopes = []
        token_route(t, scopes)
        cred = ClientSecretCredential(t, TENANT, CLIENT, SECRET, "fabric", sleep=no_sleep)
        self.assertEqual(cred.get_token("https://api.fabric.microsoft.com/.default"), FAKE_TOKEN)
        cred.get_token("https://api.fabric.microsoft.com/.default")
        self.assertEqual(len(t.calls), 1)
        self.assertNotIn(SECRET, repr(cred))
        self.assertNotIn(SECRET, redact(f"leak {SECRET}"))

    def test_managed_identity_uses_imds(self):
        t = FakeTransport()

        def imds(method, url, headers, body):
            self.assertEqual(headers.get("Metadata"), "true")
            self.assertIn("resource=https%3A%2F%2Fapi.fabric.microsoft.com", url)
            return jresp(200, {"access_token": FAKE_TOKEN, "expires_in": "3600"})
        t.add("GET", r"^http://169\.254\.169\.254/metadata/identity/oauth2/token\?", imds)
        cred = ManagedIdentityCredential(t, "", "fabric", sleep=no_sleep)
        self.assertEqual(cred.get_token("https://api.fabric.microsoft.com/.default"), FAKE_TOKEN)


# ---------------------------------------------------------------------------------------------
class SourceQueryTests(unittest.TestCase):
    def test_query_reads_only_backend_headers_for_trusted_apis(self):
        window = make_window(3, NOW)
        q = build_source_query(APIM_ID, window, Attribution(True, "x-token-user-oid", ("chat-api",)))
        self.assertIn("BackendRequestHeaders", q)
        self.assertIsNone(re.search(r"(?<!Backend)RequestHeaders", q))
        self.assertIn('dynamic(["chat-api"])', q)
        self.assertIn(APIM_ID.lower(), q)
        self.assertIn("join kind=leftouter Gateway on ResourceKey, CorrelationKey", q)
        self.assertIn("by ResourceKey, CorrelationKey, ModelRequestKey", q)
        self.assertNotIn("sum(PromptTokens) by ResourceKey", q)
        self.assertIn("max(tolong(PromptTokens))", q)

    def test_query_without_attribution_never_touches_headers(self):
        q = build_source_query(APIM_ID, make_window(3, NOW), Attribution(False, "x-token-user-oid", ()))
        self.assertNotIn("RequestHeaders", q)

    def test_query_preserves_per_call_grain_and_unmatched_coverage(self):
        q = build_source_query(APIM_ID, make_window(3, NOW), Attribution(False, "", ()))
        gateway, llm = q.split("let Llm = ", 1)
        calls, joined = llm.split("\nLlm\n", 1)
        for branch in (gateway, calls):
            self.assertIn("where isnotempty(CorrelationKey)", branch)
        self.assertIn("ModelRequestKey = tostring(RequestId)", calls)
        self.assertIn("by ResourceKey, CorrelationKey, ModelRequestKey", calls)
        for count in ("PromptTokens", "CompletionTokens", "TotalTokens"):
            self.assertIn(f"max(tolong({count}))", calls)
        self.assertIn("join kind=leftouter Gateway on ResourceKey, CorrelationKey", joined)
        self.assertIn("countif(isnull(GatewayMatched))", joined)
        self.assertIn("countif(isempty(ModelRequestKey))", joined)
        self.assertIn('iff(array_length(Subscriptions) == 1, tostring(Subscriptions[0]), "")', gateway)
        self.assertIn('iff(array_length(Users) == 1, tostring(Users[0]), "")', gateway)

    def test_kql_literal_guard(self):
        for bad in ('a"b', "a'b", "a\\b", "a\nb"):
            with self.assertRaises(SafetyError):
                kql_str(bad)

    def _payload(self, rows, extra=None):
        payload = {"tables": [{"name": "PrimaryResult", "columns": [{"name": c} for c in SOURCE_COLUMNS],
                               "rows": rows}]}
        payload.update(extra or {})
        return payload

    def test_parse_rejects_partial_and_malformed(self):
        good = ["2026-12-10T00:00:00Z", "hr-assistant", OID1, 10, 5, 15, 1, 2, 0, 0, 0]
        self.assertEqual(len(parse_source_response(self._payload([good]))), 1)
        with self.assertRaisesRegex(SourceError, "partial"):
            parse_source_response(self._payload([good], {"error": {"code": "PartialError"}}))
        for bad in (["2026-12-10T05:00:00Z"] + good[1:], good[:3] + [-1] + good[4:], good[:3] + ["10"] + good[4:],
                    good[:5]):
            with self.assertRaises(SourceError):
                parse_source_response(self._payload([bad]))
        with self.assertRaisesRegex(SourceError, "missing"):
            parse_source_response({"tables": [{"name": "PrimaryResult", "columns": [{"name": "Day"}], "rows": []}]})

    def test_fetch_uses_fixed_origin_and_workspace(self):
        t = FakeTransport()
        token_route(t)
        seen = {}

        def la(method, url, headers, body):
            seen["url"] = url
            seen["body"] = json.loads(body)
            return jresp(200, self._payload([]))
        t.add("POST", r"^https://api\.loganalytics\.azure\.com/v1/workspaces/[^/]+/query$", la)
        cred = ClientSecretCredential(t, TENANT, CLIENT, MON_SECRET, "monitor", sleep=no_sleep)
        src = LogAnalyticsSource(t, cred, LAWS, APIM_ID, Attribution(False, "x-token-user-oid", ()), sleep=no_sleep)
        self.assertEqual(src.fetch(make_window(2, NOW)), [])
        self.assertIn(LAWS, seen["url"])
        self.assertIn("/", seen["body"]["timespan"])


# ---------------------------------------------------------------------------------------------
class TransformTests(unittest.TestCase):
    def setUp(self):
        self.window = make_window(3, NOW)
        self.day = self.window.start_day + dt.timedelta(days=1)
        self.pseudo = Pseudonymizer(PSEUDO_KEY.encode())
        self.maps = Mappings(agent_map={"hr-assistant": "HR Assistant"}, team_map={OID2: "Finance"},
                             department_map={"sales dept": "Sales"})

    def test_mapping_pseudonymization_and_aggregation(self):
        src = [
            SourceRow(self.day, "HR-Assistant", OID1.upper(), 10, 5, 15, 1, 2),
            SourceRow(self.day, "hr-assistant", OID1, 20, 10, 30, 2, 2),
            SourceRow(self.day, "hr-assistant", OID2, 1, 1, 2, 1),
            SourceRow(self.day, "other-sub", "not-a-guid", 3, 3, 6, 1),
            SourceRow(self.day, "", "", 4, 4, 8, 1, unmatched_requests=1),
            SourceRow(self.day, "hr-assistant", OID3, 5, 5, 10, 1),
        ]
        rows, q = build_usage_rows(src, self.maps, self.pseudo, self.window, departments={OID1: "Sales Dept",
                                                                                          OID3: None})
        by_user = {r.user_key: r for r in rows if r.user_key}
        k1 = self.pseudo.user_key(OID1)
        self.assertEqual(by_user[k1].total_tokens, 45)
        self.assertEqual(by_user[k1].requests, 3)
        self.assertEqual(by_user[k1].team, "Sales")
        self.assertEqual(by_user[self.pseudo.user_key(OID2)].team, "Finance")
        self.assertEqual(by_user[self.pseudo.user_key(OID3)].team, UNMAPPED_TEAM)
        unknown = [r for r in rows if not r.user_key]
        self.assertEqual({r.agent for r in unknown}, {UNMAPPED_AGENT})
        self.assertEqual(sum(r.total_tokens for r in unknown), 14)
        self.assertEqual(q["rejected_user_value_requests"], 1)
        self.assertEqual(q["unmatched_gateway_requests"], 1)
        blob = json.dumps([r.as_csv_row() for r in rows])
        for oid in (OID1, OID2, OID3):
            self.assertNotIn(oid, blob.lower())
        rows2, _ = build_usage_rows(list(reversed(src)), self.maps, self.pseudo, self.window,
                                    departments={OID1: "Sales Dept", OID3: None})
        self.assertEqual(rows, rows2)

    def test_pseudonymizer(self):
        self.assertEqual(self.pseudo.user_key(OID1), self.pseudo.user_key("{" + OID1.upper() + "}"))
        self.assertRegex(self.pseudo.user_key(OID1), r"^[0-9a-f]{32}$")
        self.assertNotEqual(self.pseudo.user_key(OID1), Pseudonymizer(b"x" * 40).user_key(OID1))
        self.assertEqual(self.pseudo.user_key("bad"), "")
        with self.assertRaises(ConfigError):
            Pseudonymizer(b"short")

    def test_key_from_env(self):
        cfg = parse_config(base_raw())
        with self.assertRaises(ConfigError):
            load_pseudonymizer(cfg, {})
        with self.assertRaises(ConfigError):
            load_pseudonymizer(cfg, {"TD_PSEUDONYM_KEY": "a" * 40})
        self.assertIsInstance(load_pseudonymizer(cfg, ENV), Pseudonymizer)

    def test_out_of_window_and_limits(self):
        with self.assertRaises(SourceError):
            build_usage_rows([SourceRow(self.window.start_day - dt.timedelta(days=1), "a", "", 1, 1, 2, 1)],
                             self.maps, self.pseudo, self.window)
        src = [SourceRow(self.day, f"s{i}", "", 1, 1, 2, 1) for i in range(5)]
        self.maps.agent_map.update({f"s{i}": f"Agent {i}" for i in range(5)})
        with self.assertRaisesRegex(SourceError, "max_rows"):
            build_usage_rows(src, self.maps, self.pseudo, self.window, max_rows=4)

    def test_validate_rows(self):
        row = UsageRow(self.day, "A", "", "T", 1, 1, 2, 1)
        validate_rows([row])
        with self.assertRaises(DataValidationError):
            validate_rows([row, row])
        with self.assertRaises(DataValidationError):
            validate_rows([UsageRow(self.day, "A", "", "T", -1, 1, 2, 1)])
        with self.assertRaises(DataValidationError):
            validate_rows([UsageRow(self.day, "A", "RAWUSER", "T", 1, 1, 2, 1)])

    def test_mapping_csv_rules(self):
        tmp = tempfile.mkdtemp(prefix="_t_", dir=TESTS_DIR)
        try:
            path = os.path.join(tmp, "a.csv")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("apim_subscription_id,agent_name\nx,One\nX,Two\n")
            with self.assertRaisesRegex(ConfigError, "conflicting"):
                load_agent_map(path)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("apim_subscription_id,agent_name\nx,Unmapped agent\n")
            with self.assertRaisesRegex(ConfigError, "reserved"):
                load_agent_map(path)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------------------------
class GraphTests(unittest.TestCase):
    def _graph(self, responder, max_users=100):
        t = FakeTransport()
        token_route(t)
        t.add("POST", r"^https://graph\.microsoft\.com/v1\.0/\$batch$", responder)
        cred = ClientSecretCredential(t, TENANT, CLIENT, MON_SECRET, "graph", sleep=no_sleep)
        return GraphDirectory(t, cred, max_users, sleep=no_sleep), t

    @staticmethod
    def _reply(statuses):
        def handler(method, url, headers, body):
            reqs = json.loads(body)["requests"]
            out = []
            for r in reqs:
                oid = r["url"].split("/")[2].split("?")[0]
                status = statuses(oid)
                item = {"id": r["id"], "status": status, "headers": {"Retry-After": "1"}}
                if status == 200:
                    item["body"] = {"id": oid, "department": "Sales"}
                out.append(item)
            return jresp(200, {"responses": out})
        return handler

    def test_departments_with_404_and_retry(self):
        calls = {"n": 0}

        def statuses(oid):
            if oid == OID2:
                return 404
            if oid == OID3:
                calls["n"] += 1
                return 429 if calls["n"] == 1 else 200
            return 200
        graph, t = self._graph(self._reply(statuses))
        result = graph.departments([OID1, OID2, OID3, "junk"])
        self.assertEqual(result, {OID1: "Sales", OID2: None, OID3: "Sales"})
        self.assertIn("$select=id,department", t.bodies())

    def test_forbidden_fails_closed(self):
        graph, _ = self._graph(self._reply(lambda oid: 403))
        with self.assertRaisesRegex(SourceError, "Nothing was replaced"):
            graph.departments([OID1])
        graph, _ = self._graph(lambda *a: jresp(403, {"error": {"code": "Authorization_RequestDenied"}}))
        with self.assertRaises(SourceError):
            graph.departments([OID1])

    def test_bound_and_mismatch(self):
        graph, _ = self._graph(self._reply(lambda oid: 200), max_users=1)
        with self.assertRaisesRegex(SourceError, "max_users"):
            graph.departments([OID1, OID2])

        def wrong(method, url, headers, body):
            reqs = json.loads(body)["requests"]
            return jresp(200, {"responses": [{"id": r["id"], "status": 200, "body": {"id": OID3}} for r in reqs]})
        graph, _ = self._graph(wrong)
        with self.assertRaises(SourceError):
            graph.departments([OID1])


# ---------------------------------------------------------------------------------------------
class KustoTests(unittest.TestCase):
    def setUp(self):
        self.window = make_window(3, NOW)
        self.rows = [UsageRow(self.window.start_day + dt.timedelta(days=i % 3), f"Agent \"{i}\" ,x", "",
                              "Team, with comma", i, i, 2 * i, 1) for i in range(60)]
        self.rows = sorted(self.rows)

    def test_query_uri_validation(self):
        self.assertEqual(validate_query_uri(QUERY_URI + "/"), QUERY_URI)
        for bad in ("http://trd-a.z1.kusto.fabric.microsoft.com", "https://evil.com",
                    "https://trd.kusto.fabric.microsoft.com.evil.com", QUERY_URI + "/db", QUERY_URI + ":8443",
                    "https://user:pw@trd-a.z1.kusto.fabric.microsoft.com"):
            with self.assertRaises(SafetyError):
                validate_query_uri(bad)

    def test_client_posts_db_and_csl_with_query_uri_audience(self):
        t = FakeTransport()
        scopes = []
        token_route(t, scopes)
        fk = FakeKusto().install(t)
        cred = ClientSecretCredential(t, TENANT, CLIENT, SECRET, "fabric", sleep=no_sleep)
        client = KustoClient(t, cred, QUERY_URI, "TokenUsage", sleep=no_sleep)
        client.mgmt(".create-merge table X (A:string)")
        body = json.loads(t.calls[-1][3])
        self.assertEqual(body, {"db": "TokenUsage", "csl": ".create-merge table X (A:string)"})
        self.assertEqual(scopes, [QUERY_URI + "/.default"])
        self.assertEqual(fk.commands, [".create-merge table X (A:string)"])

    def test_metadata_audience_validation(self):
        t = FakeTransport()
        t.add("GET", r"/v1/rest/auth/metadata$", [jresp(200, {"AzureAD": {"KustoServiceResourceId": "https://kusto.kusto.windows.net"}})])
        client = KustoClient(t, None, QUERY_URI, "db", audience_mode="metadata")
        self.assertEqual(client.scope(), "https://kusto.kusto.windows.net/.default")
        self.assertNotIn("Authorization", t.calls[0][2])
        t2 = FakeTransport()
        t2.add("GET", r"/v1/rest/auth/metadata$", jresp(200, {"AzureAD": {"KustoServiceResourceId": "https://evil.example.com"}}))
        with self.assertRaises(SafetyError):
            KustoClient(t2, None, QUERY_URI, "db", audience_mode="metadata").scope()

    def test_plan_chunking_is_bounded_and_deterministic(self):
        plan = build_snapshot_plan(self.rows, self.window, 30, 4000, 50)
        self.assertGreater(len(plan.appends), 1)
        self.assertTrue(all(len(c.encode()) <= 4000 for c in plan.appends))
        again = build_snapshot_plan(list(self.rows), self.window, 30, 4000, 50)
        self.assertEqual(plan.all_commands(), again.all_commands())
        parsed = [r for c in plan.appends for r in FakeKusto._parse_datatable(c)]
        self.assertEqual([(r.day, r.agent, r.team, r.total_tokens) for r in self.rows],
                         [(p[0], p[1], p[3], p[6]) for p in parsed])
        with self.assertRaises(DataValidationError):
            build_snapshot_plan(self.rows[:1], self.window, 30, 10, 50)

    def _kusto_with_history(self, **kw):
        fk = FakeKusto(**kw)
        for cmd in ("TokenUsageDaily (Day:datetime, Agent:string, UserKey:string, Team:string, PromptTokens:long, "
                    "CompletionTokens:long, TotalTokens:long, Requests:long)",):
            fk.execute(".create-merge table " + cmd)
            fk.execute(".create-merge table " + cmd.replace("TokenUsageDaily", "TokenUsageDaily_Staging"))
        old = self.window.start_day - dt.timedelta(days=5)
        ancient = self.window.start_day - dt.timedelta(days=400)
        in_window = self.window.start_day
        fk.tables[TABLE] = [(old, "Old", "", "T", 1, 1, 2, 1), (ancient, "Ancient", "", "T", 1, 1, 2, 1),
                            (in_window, "Stale", "", "T", 9, 9, 18, 9)]
        return fk

    def test_snapshot_replaces_window_keeps_history(self):
        fk = self._kusto_with_history()
        result = write_snapshot(fk, self.rows, self.window, 30, 4000, 50, False, quiet_log())
        agents = {r[1] for r in fk.tables[TABLE]}
        self.assertIn("Old", agents)
        self.assertNotIn("Ancient", agents)
        self.assertNotIn("Stale", agents)
        self.assertEqual(result["rows_written"], 60)
        self.assertEqual(len(fk.tables[TABLE]), 61)
        self.assertEqual(fk.tables["TokenUsageDaily_Staging"], [])

    def test_snapshot_rerun_is_stable(self):
        fk = self._kusto_with_history()
        write_snapshot(fk, self.rows, self.window, 30, 4000, 50, False, quiet_log())
        first = sorted(fk.tables[TABLE])
        write_snapshot(fk, self.rows, self.window, 30, 4000, 50, False, quiet_log())
        self.assertEqual(first, sorted(fk.tables[TABLE]))

    def test_empty_source_preserves_previous_data(self):
        fk = self._kusto_with_history()
        before = list(fk.tables[TABLE])
        with self.assertRaises(SourceError):
            write_snapshot(fk, [], self.window, 30, 4000, 50, False, quiet_log())
        self.assertEqual(before, fk.tables[TABLE])
        self.assertFalse(any(c.startswith(".set-or-replace TokenUsageDaily <|") for c in fk.commands))

    def test_staging_mismatch_never_swaps(self):
        fk = self._kusto_with_history(drop_one_append_row=True)
        before = list(fk.tables[TABLE])
        with self.assertRaisesRegex(SafetyError, "NOT replaced"):
            write_snapshot(fk, self.rows, self.window, 30, 4000, 50, False, quiet_log())
        self.assertEqual(before, fk.tables[TABLE])

    def test_confirmed_empty_override_replaces_only_the_window(self):
        fk = self._kusto_with_history()
        result = write_snapshot(fk, [], self.window, 30, 4000, 50, True, quiet_log())
        self.assertEqual(result["rows_written"], 0)
        self.assertEqual([row[1] for row in fk.tables[TABLE]], ["Old"])

    def test_failed_final_verification_reports_uncertain_snapshot(self):
        fk = self._kusto_with_history()
        original = list(fk.tables[TABLE])
        query = fk.query

        def fail_final_read(csl):
            if csl.startswith(TABLE + " | summarize"):
                return [{"Rows": 1}]
            return query(csl)

        fk.query = fail_final_read
        with self.assertRaisesRegex(SafetyError, "Post-load verification failed.*Pause consumption"):
            write_snapshot(fk, self.rows, self.window, 30, 4000, 50, False, quiet_log())
        self.assertNotEqual(original, fk.tables[TABLE])
        self.assertTrue(fk.tables["TokenUsageDaily_Staging"])

    def test_unconfirmed_swap_retains_staging_for_reconciliation(self):
        fk = self._kusto_with_history()
        mgmt = fk.mgmt

        def lose_swap_response(csl):
            result = mgmt(csl)
            if csl.startswith(f".set-or-replace {TABLE} <|"):
                raise HttpError("Kusto", 503)
            return result

        fk.mgmt = lose_swap_response
        with self.assertRaisesRegex(SafetyError, "replacement was not confirmed.*Pause consumption"):
            write_snapshot(fk, self.rows, self.window, 30, 4000, 50, False, quiet_log())
        self.assertEqual(fk.tables[TABLE], fk.tables["TokenUsageDaily_Staging"])

    def test_failed_append_never_swaps(self):
        fk = self._kusto_with_history(fail_on=".append TokenUsageDaily_Staging")
        before = list(fk.tables[TABLE])
        with self.assertRaises(HttpError):
            write_snapshot(fk, self.rows, self.window, 30, 4000, 50, False, quiet_log())
        self.assertEqual(before, fk.tables[TABLE])

    def test_schema_check_tolerates_parentheses_and_rejects_drift(self):
        fk = FakeKusto(paren_schema=True)
        for cmd in __import__("token_dashboard.kusto", fromlist=["table_commands"]).table_commands():
            fk.execute(cmd)
        verify_schema(fk)
        fk.schemas[TABLE] = "Day:datetime, Agent:string"
        with self.assertRaises(SafetyError):
            verify_schema(fk)

    def test_stats_missing_columns_rejected(self):
        class Bad:
            def query(self, csl):
                return [{"Rows": 3, "WindowRows": 0}]
        with self.assertRaisesRegex(SafetyError, "missing"):
            read_stats(Bad(), TABLE, self.window.start_day)

        class NullWithRows:
            def query(self, csl):
                return [{"Rows": 3, "PromptTokens": None, "CompletionTokens": 1, "TotalTokens": 1, "Requests": 1,
                         "WindowRows": 0, "WindowTotalTokens": None}]
        with self.assertRaises(SafetyError):
            read_stats(NullWithRows(), TABLE, self.window.start_day)


# ---------------------------------------------------------------------------------------------
def make_dash(cluster_uri, database, workspace_id, title, min_team_users=5):
    return {"title": title, "dataSources": [{"clusterUri": cluster_uri, "database": database,
                                             "workspace": workspace_id}], "min": min_team_users}


class DeployTests(TempDirCase):
    def setUp(self):
        super().setUp()
        self.config = load_config(self.write_config(), sample=True)
        self.store = StateStore(os.path.join(self.tmp, "state"), self.config.deployment_name)

    def _fabric(self, fake):
        t = FakeTransport()
        token_route(t)
        fake.install(t)
        cred = ClientSecretCredential(t, TENANT, CLIENT, SECRET, "fabric", sleep=no_sleep)
        return FabricClient(t, cred, sleep=no_sleep), t

    def _deploy(self, client, fk, dash=make_dash):
        return ensure_deployment(self.config, client, self.store, lambda uri, db: fk, quiet_log(),
                                 make_dashboard=dash, sleep=no_sleep)

    def test_fresh_install_then_idempotent_rerun(self):
        fake = FakeFabric(page_size=1)
        client, t = self._fabric(fake)
        fake.add_item("Eventhouse", "Other1")
        fake.add_item("Eventhouse", "Other2")
        fk = FakeKusto()
        state, _ = self._deploy(client, fk)
        self.assertEqual([c[0] for c in fake.creates], ["eventhouses", "kqlDatabases", "kqlDashboards"])
        db_req = fake.creates[1][1]
        self.assertEqual(db_req["creationPayload"], {"databaseType": "ReadWrite",
                                                     "parentEventhouseItemId": state["eventhouse_id"]})
        dash_req = fake.creates[2][1]
        part = dash_req["definition"]["parts"][0]
        self.assertEqual((part["path"], part["payloadType"]), ("RealTimeDashboard.json", "InlineBase64"))
        doc = json.loads(base64.b64decode(part["payload"]))
        self.assertEqual(doc["dataSources"][0]["database"], state["database_id"])
        self.assertEqual(doc["dataSources"][0]["clusterUri"], QUERY_URI)
        self.assertTrue(all("[token-dashboard:ai-tokens-sample]" in c[1]["description"] for c in fake.creates))
        self.assertTrue(any("continuationToken=" in c[1] for c in t.calls))
        self._deploy(client, fk)
        self.assertEqual(len(fake.creates), 3)
        self.assertEqual(fake.updates, [])
        self.config.dashboard_title = "Changed title"
        self._deploy(client, fk)
        self.assertEqual(len(fake.updates), 1)

    def test_resume_by_marker_without_state(self):
        fake = FakeFabric()
        client, _ = self._fabric(fake)
        self._deploy(client, FakeKusto())
        os.remove(self.store.path)
        self._deploy(client, FakeKusto())
        self.assertEqual(len(fake.creates), 3)
        self.assertEqual(len(fake.updates), 1)

    def test_unrelated_same_name_item_is_never_touched(self):
        fake = FakeFabric()
        client, t = self._fabric(fake)
        fake.add_item("Eventhouse", self.config.eventhouse_name, "someone else's eventhouse")
        with self.assertRaises(ConflictError):
            self._deploy(client, FakeKusto())
        self.assertEqual(fake.creates, [])
        self.assertFalse(any(c[0] == "POST" and "api.fabric" in c[1] for c in t.calls))

    def test_foreign_operation_location_rejected(self):
        fake = FakeFabric(foreign_location=True)
        client, t = self._fabric(fake)
        with self.assertRaises(SafetyError):
            self._deploy(client, FakeKusto())
        self.assertFalse(any("evil.example.com" in c[1] for c in t.calls))

    def test_foreign_continuation_uri_not_followed(self):
        fake = FakeFabric(page_size=1, foreign_continuation=True)
        client, t = self._fabric(fake)
        for i in range(3):
            fake.add_item("Eventhouse", f"E{i}")
        self.assertEqual(len(client.list_items(WS, "Eventhouse")), 3)
        self.assertFalse(any("evil.example.com" in c[1] for c in t.calls))

    def test_no_capacity_fails_before_create(self):
        fake = FakeFabric(capacity=False)
        client, _ = self._fabric(fake)
        with self.assertRaisesRegex(ConfigError, "capacity"):
            self._deploy(client, FakeKusto())
        self.assertEqual(fake.creates, [])

    def test_pick_item_drift(self):
        items = [{"id": "x", "displayName": "Renamed", "description": "[token-dashboard:a]"}]
        with self.assertRaises(ConflictError):
            pick_item(items, "Name", "x", "[token-dashboard:a]", "Eventhouse", quiet_log())
        item, how = pick_item([{"id": "y", "displayName": "Name", "description": "[token-dashboard:a]"}],
                              "Name", "gone", "[token-dashboard:a]", "Eventhouse", quiet_log())
        self.assertEqual((item["id"], how), ("y", "marker"))


# ---------------------------------------------------------------------------------------------
class EndToEndCliTests(TempDirCase):
    def _transport(self, fabric=None, kusto=None):
        t = FakeTransport()
        token_route(t)
        (fabric or FakeFabric(lro=False)).install(t)
        (kusto or FakeKusto()).install(t)
        return t

    def test_sample_install_twice_is_idempotent_and_isolated(self):
        path = self.write_config()
        fabric, kusto = FakeFabric(), FakeKusto()
        t = self._transport(fabric, kusto)
        log = quiet_log()
        rc = cli.main(["install", "--config", path, "--sample"], env={"TD_FABRIC_CLIENT_SECRET": SECRET},
                      transport=t, log=log)
        self.assertEqual(rc, 0, log_text(log))
        self.assertTrue(kusto.tables[TABLE])
        self.assertEqual({c[1]["displayName"] for c in fabric.creates},
                         {"TokenUsageEventhouse_sample", "TokenUsage_sample", "AI Token Usage (sample)"})
        snapshot = sorted(kusto.tables[TABLE])
        rc = cli.main(["install", "--config", path, "--sample"], env={"TD_FABRIC_CLIENT_SECRET": SECRET},
                      transport=t, log=log)
        self.assertEqual(rc, 0, log_text(log))
        self.assertEqual(len(fabric.creates), 3)
        self.assertEqual(fabric.updates, [])
        self.assertEqual(snapshot, sorted(kusto.tables[TABLE]))
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, ".token-dashboard-state", "ai-tokens-sample.json")))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, ".token-dashboard-state", "ai-tokens.json")))
        self.assertNotIn(SECRET, log_text(log))
        self.assertNotIn(FAKE_TOKEN, log_text(log))

    def _la_rows(self):
        today = dt.datetime.now(dt.timezone.utc).date()
        d0 = (today - dt.timedelta(days=1)).isoformat() + "T00:00:00Z"
        return [
            [d0, "hr-assistant", OID1.upper(), 100, 50, 150, 2, 3, 0, 0, 0],
            [d0, "hr-assistant", OID2, 10, 5, 15, 1, 1, 0, 0, 1],
            [d0, "unknown-sub", "", 7, 3, 10, 1, 1, 1, 0, 0],
            [d0, "hr-assistant", "spoofed", 1, 1, 2, 1, 1, 0, 0, 0],
        ]

    def _live_transport(self, fabric, kusto, la_handler, graph_status=200):
        t = self._transport(fabric, kusto)
        t.add("POST", r"^https://api\.loganalytics\.azure\.com/v1/workspaces/[^/]+/query$", la_handler)

        def graph(method, url, headers, body):
            if graph_status != 200:
                return jresp(graph_status, {"error": {"code": "Authorization_RequestDenied", "message": OID1}})
            out = []
            for r in json.loads(body)["requests"]:
                oid = r["url"].split("/")[2].split("?")[0]
                out.append({"id": r["id"], "status": 200 if oid == OID1 else 404,
                            "body": {"id": oid, "department": "Sales"} if oid == OID1 else {}})
            return jresp(200, {"responses": out})
        t.add("POST", r"^https://graph\.microsoft\.com/v1\.0/\$batch$", graph)
        return t

    def _la_ok(self, method, url, headers, body):
        return jresp(200, {"tables": [{"name": "PrimaryResult", "columns": [{"name": c} for c in SOURCE_COLUMNS],
                                       "rows": self._la_rows()}]})

    def test_live_install_refresh_privacy_and_failures(self):
        path = self.write_config()
        fabric, kusto = FakeFabric(), FakeKusto()
        t = self._live_transport(fabric, kusto, self._la_ok)
        log = quiet_log()
        rc = cli.main(["install", "--config", path], env=ENV, transport=t, log=log)
        self.assertEqual(rc, 0, log_text(log))
        rows = kusto.tables[TABLE]
        teams = {r[3] for r in rows}
        self.assertIn("Sales", teams)
        self.assertIn(UNMAPPED_TEAM, teams)
        self.assertIn("HR Assistant", {r[1] for r in rows})
        self.assertIn(UNMAPPED_AGENT, {r[1] for r in rows})
        sent = t.bodies() + log_text(log)
        kusto_bodies = "\n".join(kusto.commands)
        for oid in (OID1, OID2):
            self.assertNotIn(oid, kusto_bodies.lower())
            self.assertNotIn(oid, log_text(log).lower())
        for secret in (SECRET, MON_SECRET, PSEUDO_KEY):
            self.assertNotIn(secret, log_text(log))
        self.assertIn(OID1, sent)  # only in the Graph $batch request body
        good = sorted(rows)

        # Partial Log Analytics result: exit 1, previous snapshot preserved.
        t2 = self._live_transport(fabric, kusto, lambda *a: jresp(200, {"tables": [], "error": {"code": "Partial"}}))
        log2 = quiet_log()
        self.assertEqual(cli.main(["refresh", "--config", path], env=ENV, transport=t2, log=log2), 1)
        self.assertEqual(good, sorted(kusto.tables[TABLE]))
        self.assertTrue(any("ZmFpbGVk" in c for c in kusto.load_log))  # base64("failed")

        # Graph 403: fail closed, previous snapshot preserved, raw message not echoed.
        t3 = self._live_transport(fabric, kusto, self._la_ok, graph_status=403)
        log3 = quiet_log()
        previous_log_count = len(kusto.load_log)
        self.assertEqual(cli.main(["refresh", "--config", path, "--verbose"], env=ENV, transport=t3, log=log3), 1)
        self.assertEqual(good, sorted(kusto.tables[TABLE]))
        self.assertEqual(len(kusto.load_log), previous_log_count + 1)
        self.assertIn("ZmFpbGVk", kusto.load_log[-1])
        self.assertNotIn(OID1, log_text(log3))
        for secret in (SECRET, MON_SECRET, PSEUDO_KEY, FAKE_TOKEN):
            self.assertNotIn(secret, log_text(log3))

        # Normal refresh with rotated credential values still works (same resources).
        env2 = dict(ENV, TD_FABRIC_CLIENT_SECRET="R0tated-Secret-Value~1")
        t4 = self._live_transport(fabric, kusto, self._la_ok)
        log4 = quiet_log()
        self.assertEqual(cli.main(["refresh", "--config", path], env=env2, transport=t4, log=log4), 0, log_text(log4))
        self.assertEqual(good, sorted(kusto.tables[TABLE]))

    def test_refresh_refuses_state_bound_to_other_workspace_or_source(self):
        path = self.write_config()
        fabric, kusto = FakeFabric(), FakeKusto()
        t = self._live_transport(fabric, kusto, self._la_ok)
        self.assertEqual(cli.main(["install", "--config", path], env=ENV, transport=t, log=quiet_log()), 0)
        writes_before = len(kusto.commands)
        other_ws = "cccccccc-0000-4000-8000-000000000009"
        for override in ({"fabric": {"workspace_id": other_ws}},
                         {"source": dict(base_raw()["source"], log_analytics_workspace_id=other_ws)},
                         {"tenant_id": other_ws}):
            raw = base_raw(**override)
            self.write_config(raw)
            log = quiet_log()
            rc = cli.main(["refresh", "--config", path], env=ENV, transport=t, log=log)
            self.assertEqual(rc, 1, override)
            self.assertIn("bound to a different", log_text(log))
            self.assertEqual(len(kusto.commands), writes_before)

    def test_refresh_dry_run_writes_nothing(self):
        path = self.write_config()
        kusto = FakeKusto()
        t = self._live_transport(FakeFabric(), kusto, self._la_ok)
        log = quiet_log()
        self.assertEqual(cli.main(["refresh", "--config", path, "--dry-run"], env=ENV, transport=t, log=log), 0,
                         log_text(log))
        self.assertEqual(kusto.commands, [])
        self.assertFalse(any("kusto" in c[1] for c in t.calls))

    def test_install_dry_run_is_offline(self):
        path = self.write_config()
        t = FakeTransport()
        log = quiet_log()
        self.assertEqual(cli.main(["install", "--config", path, "--dry-run"], env=ENV, transport=t, log=log), 0,
                         log_text(log))
        self.assertEqual(t.calls, [])

    def test_doctor_offline_and_online(self):
        path = self.write_config()
        log = quiet_log()
        self.assertEqual(cli.main(["doctor", "--config", path, "--offline"], env=ENV, transport=FakeTransport(),
                                  log=log), 0, log_text(log))
        log = quiet_log()
        self.assertEqual(cli.main(["doctor", "--config", path, "--offline"], env={}, transport=FakeTransport(),
                                  log=log), 1)
        fabric = FakeFabric()
        t = self._live_transport(fabric, FakeKusto(), lambda *a: jresp(200, {"tables": [{"name": "PrimaryResult",
            "columns": [{"name": "Table"}, {"name": "Records"}, {"name": "WithBackendUserHeader"}],
            "rows": [["LlmLog", 5, None], ["GatewayTrustedApis", 5, 4]]}]}))
        t.add("GET", r"^https://graph\.microsoft\.com/v1\.0/users\?", jresp(200, {"value": []}))
        log = quiet_log()
        self.assertEqual(cli.main(["doctor", "--config", path], env=ENV, transport=t, log=log), 0, log_text(log))
        self.assertFalse(any(c[0] == "POST" and "api.fabric" in c[1] for c in t.calls))
        self.assertEqual(fabric.creates, [])

    def test_source_query_command(self):
        path = self.write_config()
        log = quiet_log()
        self.assertEqual(cli.main(["source-query", "--config", path], env={}, transport=FakeTransport(), log=log), 0)
        self.assertIn("ApiManagementGatewayLlmLog", log.stream.getvalue())


# ---------------------------------------------------------------------------------------------
class DemoTests(TempDirCase):
    def test_demo_is_offline_and_complete(self):
        out = os.path.join(self.tmp, "demo")
        t = FakeTransport()
        log = quiet_log()
        rc = cli.main(["demo", "--output", out, "--days", "7"], env={}, transport=t, log=log)
        self.assertEqual(rc, 0, log_text(log))
        self.assertEqual(t.calls, [])
        for name in ("TokenUsageDaily.csv", "snapshot_commands.kql", "summary.txt", "RealTimeDashboard.json"):
            self.assertTrue(os.path.isfile(os.path.join(out, name)), name)
        with open(os.path.join(out, "TokenUsageDaily.csv"), encoding="utf-8") as fh:
            data = list(csv.reader(fh))
        self.assertEqual(data[0], ["Day", "Agent", "UserKey", "Team", "PromptTokens", "CompletionTokens",
                                   "TotalTokens", "Requests"])
        self.assertGreater(len(data), 10)
        self.assertTrue(all(re.fullmatch(r"[0-9a-f]{32}|", r[2]) for r in data[1:]))
        with open(os.path.join(out, "summary.txt"), encoding="utf-8") as fh:
            summary = fh.read()
        self.assertIn("Teams below 5 users", summary)
        self.assertNotIn("Legal ", summary.split("Tokens by team")[1].split("Distinct")[0].replace("Legal Reviewer", ""))

    def test_demo_is_stable_for_same_day(self):
        a = run_demo(os.path.join(self.tmp, "a"), 5, quiet_log(), now=NOW)
        b = run_demo(os.path.join(self.tmp, "b"), 5, quiet_log(), now=NOW)
        self.assertEqual(a["rows"], b["rows"])


class StateTests(TempDirCase):
    def test_lock_and_atomic_save(self):
        store = StateStore(self.tmp, "x-dep")
        store.save({"a": 1})
        self.assertEqual(store.load()["a"], 1)
        with store.lock():
            with self.assertRaises(Exception):
                with store.lock():
                    pass
        with store.lock():
            pass


if __name__ == "__main__":
    unittest.main()
