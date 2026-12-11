"""Optional Microsoft Graph lookup of department for observed Entra user object IDs.

Application permission: User.Read.All (admin consent). Only GET /users/{id}?$select=id,department is
issued, through JSON $batch (20 per batch). 404 or empty department -> Unmapped team. 401/403 or a
persistent failure aborts the refresh (fail closed) so known-bad labels are never written.
"""

import time

from .auth import GRAPH_SCOPE
from .errors import SourceError
from .privacy import normalize_oid
from .transport import HttpClient, parse_retry_after, status_guidance

GRAPH_ORIGIN = "https://graph.microsoft.com"
BATCH_SIZE = 20
MAX_ATTEMPTS = 5


class GraphDirectory:
    def __init__(self, transport, credential, max_users, sleep=time.sleep):
        self.http = HttpClient(transport, "Microsoft Graph", [GRAPH_ORIGIN], sleep=sleep)
        self.credential = credential
        self.max_users = max_users
        self.sleep = sleep

    def _headers(self):
        return {"Authorization": "Bearer " + self.credential.get_token(GRAPH_SCOPE)}

    def probe(self):
        """Read-only permission probe used by doctor."""
        resp = self.http.request("GET", f"{GRAPH_ORIGIN}/v1.0/users?$top=1&$select=id",
                                 headers=self._headers(), safe_retry=True)
        self.http.raise_for_status(resp)
        return True

    def departments(self, oids):
        """Return {oid: department or None}. Raises SourceError when the lookup cannot be trusted."""
        wanted = sorted({normalize_oid(o) for o in oids} - {""})
        if len(wanted) > self.max_users:
            raise SourceError(f"Graph lookup needs {len(wanted)} users, above graph.max_users={self.max_users}; "
                              "raise the limit deliberately or shorten the lookback")
        result = {}
        for start in range(0, len(wanted), BATCH_SIZE):
            result.update(self._batch(wanted[start:start + BATCH_SIZE]))
        return result

    def _batch(self, oids):
        pending = {str(i + 1): oid for i, oid in enumerate(oids)}
        found = {}
        for attempt in range(1, MAX_ATTEMPTS + 1):
            body = {"requests": [{"id": rid, "method": "GET", "url": f"/users/{oid}?$select=id,department"}
                                 for rid, oid in pending.items()]}
            resp = self.http.request("POST", f"{GRAPH_ORIGIN}/v1.0/$batch", headers=self._headers(),
                                     json_body=body, safe_retry=True)
            if resp.status in (401, 403):
                raise SourceError(f"Microsoft Graph denied the user lookup (HTTP {resp.status}); "
                                  f"{status_guidance(resp.status)}. Grant User.Read.All application permission "
                                  "with admin consent, or set graph.enabled=false. Nothing was replaced.")
            payload = self.http.json_or_raise(resp)
            responses = payload.get("responses") if isinstance(payload, dict) else None
            if not isinstance(responses, list):
                raise SourceError("Microsoft Graph $batch returned an unexpected shape; nothing was replaced")
            retry, wait = {}, 0.0
            for item in responses:
                if not isinstance(item, dict):
                    raise SourceError("Microsoft Graph $batch returned an unexpected item")
                rid = str(item.get("id"))
                if rid not in pending:
                    continue
                oid = pending[rid]
                status = item.get("status")
                if status == 200:
                    body_item = item.get("body") if isinstance(item.get("body"), dict) else {}
                    if normalize_oid(str(body_item.get("id", ""))) != oid:
                        raise SourceError("Microsoft Graph returned a user that does not match the request")
                    dept = body_item.get("department")
                    found[oid] = dept if isinstance(dept, str) and dept.strip() else None
                elif status == 404:
                    found[oid] = None
                elif status in (401, 403):
                    raise SourceError("Microsoft Graph denied a user lookup; check User.Read.All admin consent. "
                                      "Nothing was replaced.")
                elif status == 429 or (isinstance(status, int) and 500 <= status < 600):
                    retry[rid] = oid
                    headers = item.get("headers") if isinstance(item.get("headers"), dict) else {}
                    wait = max(wait, parse_retry_after(headers.get("Retry-After"), 2.0 * attempt, 60.0))
                else:
                    raise SourceError(f"Microsoft Graph user lookup failed with HTTP {status}; nothing was replaced")
            missing = [rid for rid in pending if rid not in retry and pending[rid] not in found]
            if missing:
                raise SourceError("Microsoft Graph $batch omitted responses; nothing was replaced")
            if not retry:
                return found
            pending = retry
            if attempt < MAX_ATTEMPTS:
                self.sleep(wait)
        raise SourceError("Microsoft Graph kept throttling or failing user lookups; nothing was replaced")
