"""Fabric Core REST client: workspace, item listing (paginated), creation with LRO polling, definitions.

Create calls are never retried automatically; an interrupted create is resumed on the next run by
finding the item by exact type + name + deployment marker.
"""

import base64
import json
import time
import urllib.parse

from .auth import FABRIC_SCOPE
from .errors import HttpError, SafetyError, TokenDashboardError
from .transport import HttpClient, origin_of, parse_retry_after

FABRIC_ORIGIN = "https://api.fabric.microsoft.com"
API = FABRIC_ORIGIN + "/v1"
LRO_STATES_RUNNING = {"notstarted", "running", "undefined"}


class FabricClient:
    def __init__(self, transport, credential, sleep=time.sleep, clock=time.monotonic,
                 lro_timeout=900, max_pages=100):
        self.http = HttpClient(transport, "Fabric REST", [FABRIC_ORIGIN], sleep=sleep)
        self.credential = credential
        self.sleep = sleep
        self.clock = clock
        self.lro_timeout = lro_timeout
        self.max_pages = max_pages

    def _headers(self):
        return {"Authorization": "Bearer " + self.credential.get_token(FABRIC_SCOPE)}

    def _get(self, url, ok=(200,)):
        resp = self.http.request("GET", url, headers=self._headers(), safe_retry=True)
        return self.http.json_or_raise(resp, ok)

    # ---- reads -------------------------------------------------------------------------------
    def get_workspace(self, workspace_id):
        return self._get(f"{API}/workspaces/{workspace_id}")

    def list_items(self, workspace_id, item_type):
        base = f"{API}/workspaces/{workspace_id}/items"
        url = base + "?" + urllib.parse.urlencode({"type": item_type})
        items, seen_tokens = [], set()
        for _ in range(self.max_pages):
            page = self._get(url)
            values = page.get("value") if isinstance(page, dict) else None
            if not isinstance(values, list):
                raise SafetyError("Fabric item list had an unexpected shape")
            items.extend(v for v in values if isinstance(v, dict) and v.get("type") == item_type)
            token = page.get("continuationToken")
            if not token:
                return items
            if token in seen_tokens:
                raise SafetyError("Fabric pagination repeated a continuation token")
            seen_tokens.add(token)
            cont_uri = page.get("continuationUri")
            if cont_uri and self._same_path(cont_uri, base):
                url = cont_uri
            else:
                url = base + "?" + urllib.parse.urlencode({"type": item_type, "continuationToken": token})
        raise SafetyError("Fabric item listing exceeded the page limit")

    @staticmethod
    def _same_path(url, base):
        try:
            return (origin_of(url) == FABRIC_ORIGIN
                    and urllib.parse.urlsplit(url).path.rstrip("/") == urllib.parse.urlsplit(base).path.rstrip("/"))
        except SafetyError:
            return False

    def get_item(self, workspace_id, collection, item_id):
        """GET a typed item; returns None on 404."""
        resp = self.http.request("GET", f"{API}/workspaces/{workspace_id}/{collection}/{item_id}",
                                 headers=self._headers(), safe_retry=True)
        if resp.status == 404:
            return None
        return self.http.json_or_raise(resp)

    # ---- writes ------------------------------------------------------------------------------
    def create_item(self, workspace_id, collection, body):
        resp = self.http.request("POST", f"{API}/workspaces/{workspace_id}/{collection}",
                                 headers=self._headers(), json_body=body, safe_retry=False)
        if resp.status in (200, 201):
            return self.http.json_or_raise(resp, (200, 201))
        if resp.status == 202:
            return self._wait_lro(resp, want_result=True)
        self.http.raise_for_status(resp, (200, 201, 202))
        return None

    def update_definition(self, workspace_id, collection, item_id, definition):
        url = f"{API}/workspaces/{workspace_id}/{collection}/{item_id}/updateDefinition"
        resp = self.http.request("POST", url, headers=self._headers(), json_body={"definition": definition},
                                 safe_retry=False)
        if resp.status == 200:
            return True
        if resp.status == 202:
            self._wait_lro(resp, want_result=False)
            return True
        self.http.raise_for_status(resp, (200, 202))
        return False

    # ---- long running operations -------------------------------------------------------------
    def _operation_url(self, location):
        if not location:
            raise SafetyError("Fabric accepted the request but returned no operation Location")
        if origin_of(location) != FABRIC_ORIGIN or not urllib.parse.urlsplit(location).path.startswith("/v1/operations/"):
            raise SafetyError("Fabric operation Location is not a trusted api.fabric.microsoft.com operation URL")
        return location.split("?")[0].split("#")[0].rstrip("/")

    def _wait_lro(self, resp, want_result):
        op_url = self._operation_url(resp.header("Location"))
        deadline = self.clock() + self.lro_timeout
        wait = parse_retry_after(resp.header("Retry-After"), 5.0, 30.0)
        while True:
            self.sleep(max(wait, 1.0))
            state = self._get(op_url)
            status = str((state or {}).get("status", "")).lower()
            if status == "succeeded":
                break
            if status == "failed":
                err = state.get("error") if isinstance(state.get("error"), dict) else {}
                code = str(err.get("errorCode") or "")
                raise HttpError("Fabric operation", 200, code if code.replace("_", "").isalnum() else "",
                                "long-running operation failed")
            if status not in LRO_STATES_RUNNING:
                raise SafetyError("Fabric operation returned an unexpected status")
            if self.clock() > deadline:
                raise TokenDashboardError("Fabric operation did not finish in time; rerun the same command later "
                                          "to resume (existing items are found and reused)")
            wait = 5.0
        if not want_result:
            return None
        return self._get(op_url + "/result")


def inline_part(path, payload_obj):
    data = json.dumps(payload_obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return {"path": path, "payload": base64.b64encode(data).decode("ascii"), "payloadType": "InlineBase64"}
