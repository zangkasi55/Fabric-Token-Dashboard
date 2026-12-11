"""In-memory fakes for Fabric REST, Kusto, Entra ID, Log Analytics and Graph (no network)."""

import base64
import datetime as dt
import json
import re
import urllib.parse

from token_dashboard.errors import HttpError
from token_dashboard.transport import Response

TENANT = "aaaaaaaa-0000-4000-8000-000000000001"
CLIENT = "aaaaaaaa-0000-4000-8000-000000000002"
WS = "aaaaaaaa-0000-4000-8000-000000000003"
LAWS = "aaaaaaaa-0000-4000-8000-000000000004"
AZSUB = "aaaaaaaa-0000-4000-8000-000000000005"
CAPACITY = "aaaaaaaa-0000-4000-8000-000000000006"
QUERY_URI = "https://trd-abc123.z1.kusto.fabric.microsoft.com"
APIM_ID = f"/subscriptions/{AZSUB}/resourceGroups/rg-ai/providers/Microsoft.ApiManagement/service/contoso-apim"
SECRET = "Fabr1c-S3cret-Value~xyz"
MON_SECRET = "M0nitor-S3cret-Value~abc"
PSEUDO_KEY = "k3y-For-Hmac-Pseudonyms-0123456789-abcdefghijklmnop"
FAKE_TOKEN = "eyJhbGciOiJSUzI1NiJ9.eyJmYWtlIjoidG9rZW4ifQ.c2lnbmF0dXJlc2ln"


def jresp(status, obj=None, headers=None):
    return Response(status, headers or {}, b"" if obj is None else json.dumps(obj).encode("utf-8"))


class FakeTransport:
    def __init__(self, routes=None):
        self.routes = list(routes or [])
        self.calls = []

    def add(self, method, pattern, handler):
        self.routes.append((method, re.compile(pattern), handler))

    def request(self, method, url, headers=None, body=None, timeout=None):
        self.calls.append((method, url, dict(headers or {}), body))
        for m, pattern, handler in self.routes:
            if m == method and pattern.search(url):
                result = handler(method, url, headers or {}, body) if callable(handler) else handler
                if isinstance(result, list):
                    result = result.pop(0) if len(result) > 1 else result[0]
                return result
        raise AssertionError(f"unexpected request {method} {url}")

    def bodies(self):
        return b"\n".join(c[3] or b"" for c in self.calls).decode("utf-8", "replace")


def token_route(transport, counter=None):
    def handler(method, url, headers, body):
        if counter is not None:
            counter.append(urllib.parse.parse_qs(body.decode())["scope"][0])
        return jresp(200, {"access_token": FAKE_TOKEN, "expires_in": 3600, "token_type": "Bearer"})
    transport.add("POST", r"^https://login\.microsoftonline\.com/[^/]+/oauth2/v2\.0/token$", handler)


class FakeFabric:
    TYPES = {"eventhouses": "Eventhouse", "kqlDatabases": "KQLDatabase", "kqlDashboards": "KQLDashboard"}

    def __init__(self, page_size=1, lro=True, foreign_location=False, capacity=True, foreign_continuation=False):
        self.items = []
        self.page_size = page_size
        self.lro = lro
        self.foreign_location = foreign_location
        self.capacity = capacity
        self.foreign_continuation = foreign_continuation
        self.ops = {}
        self.creates = []
        self.updates = []
        self.n = 0

    def install(self, transport):
        base = r"^https://api\.fabric\.microsoft\.com/v1"
        transport.add("GET", base + r"/workspaces/[^/]+/items\?", self.list)
        transport.add("GET", base + r"/workspaces/[^/?]+$", self.workspace)
        transport.add("GET", base + r"/operations/[^/]+/result$", self.op_result)
        transport.add("GET", base + r"/operations/[^/]+$", self.op_status)
        transport.add("POST", base + r"/workspaces/[^/]+/kqlDashboards/[^/]+/updateDefinition$", self.update)
        transport.add("POST", base + r"/workspaces/[^/]+/(eventhouses|kqlDatabases|kqlDashboards)$", self.create)
        transport.add("GET", base + r"/workspaces/[^/]+/kqlDatabases/[^/]+$", self.get_db)
        return self

    def add_item(self, item_type, name, description="", props=None):
        self.n += 1
        item = {"id": f"bbbbbbbb-0000-4000-8000-{self.n:012d}", "type": item_type, "displayName": name,
                "description": description, "workspaceId": WS}
        if props:
            item["properties"] = props
        self.items.append(item)
        return item

    def workspace(self, method, url, headers, body):
        obj = {"id": WS, "displayName": "AI"}
        if self.capacity:
            obj["capacityId"] = CAPACITY
        return jresp(200, obj)

    def list(self, method, url, headers, body):
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        typ = q["type"][0]
        start = int(q.get("continuationToken", ["0"])[0])
        matching = [{k: v for k, v in i.items() if k != "properties"} for i in self.items if i["type"] == typ]
        page = matching[start:start + self.page_size]
        out = {"value": page}
        if start + self.page_size < len(matching):
            token = str(start + self.page_size)
            out["continuationToken"] = token
            host = "https://evil.example.com" if self.foreign_continuation else "https://api.fabric.microsoft.com"
            out["continuationUri"] = f"{host}/v1/workspaces/{WS}/items?type={typ}&continuationToken={token}"
        return jresp(200, out)

    def create(self, method, url, headers, body):
        coll = urllib.parse.urlsplit(url).path.rsplit("/", 1)[1]
        req = json.loads(body)
        props = None
        if coll == "kqlDatabases":
            props = {"parentEventhouseItemId": req["creationPayload"]["parentEventhouseItemId"],
                     "queryServiceUri": QUERY_URI, "databaseType": "ReadWrite"}
        item = self.add_item(self.TYPES[coll], req["displayName"], req.get("description", ""), props)
        if "definition" in req:
            item["definition"] = req["definition"]
        self.creates.append((coll, req))
        public = {k: v for k, v in item.items() if k not in ("properties", "definition")}
        if self.lro and coll == "eventhouses":
            op = f"op{len(self.ops) + 1}"
            self.ops[op] = {"polls": 0, "result": public}
            host = "https://evil.example.com" if self.foreign_location else "https://api.fabric.microsoft.com"
            return jresp(202, None, {"Location": f"{host}/v1/operations/{op}", "Retry-After": "0"})
        return jresp(201, public)

    def op_status(self, method, url, headers, body):
        op = self.ops[url.rsplit("/", 1)[1]]
        op["polls"] += 1
        return jresp(200, {"status": "Running" if op["polls"] < 2 else "Succeeded"})

    def op_result(self, method, url, headers, body):
        return jresp(200, self.ops[url.rsplit("/", 2)[1]]["result"])

    def get_db(self, method, url, headers, body):
        item_id = url.rsplit("/", 1)[1]
        for i in self.items:
            if i["id"] == item_id and i["type"] == "KQLDatabase":
                return jresp(200, i)
        return jresp(404, {"errorCode": "ItemNotFound"})

    def update(self, method, url, headers, body):
        self.updates.append((url, json.loads(body)))
        return jresp(200, None)


class FakeKusto:
    """Interprets exactly the management commands/queries the installer emits."""

    def __init__(self, drop_one_append_row=False, fail_on=None, paren_schema=False):
        self.tables = {}
        self.schemas = {}
        self.commands = []
        self.load_log = []
        self.drop_one_append_row = drop_one_append_row
        self.fail_on = fail_on
        self.paren_schema = paren_schema

    # KustoClient-compatible interface
    def mgmt(self, csl):
        return self.execute(csl)

    mgmt_read = query = mgmt

    def install(self, transport, origin=QUERY_URI):
        def handler(method, url, headers, body):
            assert headers.get("Authorization", "").startswith("Bearer ")
            req = json.loads(body)
            try:
                rows = self.execute(req["csl"])
            except HttpError:
                return jresp(400, {"error": {"code": "BadRequest_SemanticError",
                                             "message": "query text with 12345678-1234-4234-8234-123456789abc"}})
            cols = sorted({k for r in rows for k in r}) if rows else ["Count"]
            return jresp(200, {"Tables": [{"TableName": "Table_0", "Columns": [{"ColumnName": c} for c in cols],
                                           "Rows": [[r.get(c) for c in cols] for r in rows]}]})
        transport.add("POST", "^" + re.escape(origin) + r"/v1/rest/(mgmt|query)$", handler)
        return self

    @staticmethod
    def _parse_datatable(csl):
        body = csl.split("[\n", 1)[1].split("\n]\n", 1)[0]
        rows = []
        for line in [x for x in body.split(",\n") if x]:
            parts = line.split(",")
            day = dt.date.fromisoformat(parts[0][len("datetime("):-1])
            dec = lambda s: base64.b64decode(s.strip('"')).decode("utf-8")  # noqa: E731
            rows.append((day, dec(parts[1]), parts[2].strip('"'), dec(parts[3]),
                         int(parts[4]), int(parts[5]), int(parts[6]), int(parts[7])))
        return rows

    def execute(self, csl):
        self.commands.append(csl)
        if self.fail_on and self.fail_on in csl:
            raise HttpError("Eventhouse (Kusto)", 400, "Injected")
        m = re.match(r"^\.create-merge table (\w+) \((.*)\)$", csl, re.S)
        if m:
            self.schemas[m.group(1)] = m.group(2)
            self.tables.setdefault(m.group(1), [])
            return []
        m = re.match(r"^\.show table (\w+) cslschema$", csl)
        if m:
            schema = self.schemas[m.group(1)].replace(" ", "")
            return [{"TableName": m.group(1), "Schema": f"({schema})" if self.paren_schema else schema}]
        m = re.match(r"^\.set-or-replace (\w+) <\| (\w+) \| take 0$", csl)
        if m:
            self.tables[m.group(1)] = []
            return []
        m = re.match(r"^\.set-or-replace (\w+) <\| (\w+) \| where Day >= datetime\((.+?)\) and Day < "
                     r"datetime\((.+?)\)$", csl)
        if m:
            lo, hi = dt.date.fromisoformat(m.group(3)), dt.date.fromisoformat(m.group(4))
            self.tables[m.group(1)] = [r for r in self.tables[m.group(2)] if lo <= r[0] < hi]
            return []
        m = re.match(r"^\.set-or-replace (\w+) <\| (\w+)$", csl)
        if m:
            self.tables[m.group(1)] = list(self.tables[m.group(2)])
            return []
        if csl.startswith(".append TokenUsageLoadLog <| "):
            self.load_log.append(csl)
            return []
        m = re.match(r"^\.append (\w+) <\| datatable\(Day:datetime, AgentB64", csl)
        if m:
            rows = self._parse_datatable(csl)
            if self.drop_one_append_row and rows:
                rows = rows[1:]
            self.tables[m.group(1)].extend(rows)
            return []
        m = re.match(r"^\.clear table (\w+) data$", csl)
        if m:
            self.tables[m.group(1)] = []
            return []
        m = re.match(r"^(\w+) \| summarize Rows = count\(\).*WindowRows = countif\(Day >= datetime\((.+?)\)\)",
                     csl, re.S)
        if m:
            rows = self.tables[m.group(1)]
            w = dt.date.fromisoformat(m.group(2))
            if not rows:
                return [{"Rows": 0, "PromptTokens": None, "CompletionTokens": None, "TotalTokens": None,
                         "Requests": None, "WindowRows": 0, "WindowTotalTokens": None}]
            return [{"Rows": len(rows), "PromptTokens": sum(r[4] for r in rows),
                     "CompletionTokens": sum(r[5] for r in rows), "TotalTokens": sum(r[6] for r in rows),
                     "Requests": sum(r[7] for r in rows), "WindowRows": sum(1 for r in rows if r[0] >= w),
                     "WindowTotalTokens": sum(r[6] for r in rows if r[0] >= w)}]
        raise AssertionError("unexpected csl: " + csl[:120])
