"""Entra ID credentials: client secret (from an environment variable) or managed identity."""

import time
import urllib.parse

from .errors import AuthError, ConfigError, HttpError
from .redact import register_secret
from .transport import IMDS_ORIGIN, HttpClient

LOGIN_ORIGIN = "https://login.microsoftonline.com"
FABRIC_SCOPE = "https://api.fabric.microsoft.com/.default"
LOG_ANALYTICS_SCOPE = "https://api.loganalytics.azure.com/.default"
GRAPH_SCOPE = "https://graph.microsoft.com/.default"
EXPIRY_SKEW = 300


class _CachedCredential:
    def __init__(self, clock=time.time):
        self._cache = {}
        self._clock = clock

    def get_token(self, scope):
        cached = self._cache.get(scope)
        if cached and cached[1] - EXPIRY_SKEW > self._clock():
            return cached[0]
        token, expires_in = self._fetch(scope)
        register_secret(token)
        self._cache[scope] = (token, self._clock() + max(60, int(expires_in)))
        return token

    def _fetch(self, scope):  # pragma: no cover - abstract
        raise NotImplementedError


class ClientSecretCredential(_CachedCredential):
    def __init__(self, transport, tenant_id, client_id, client_secret, label, sleep=time.sleep, clock=time.time):
        super().__init__(clock)
        if not client_secret:
            raise ConfigError(f"{label}: client secret is empty")
        register_secret(client_secret)
        self.tenant_id = tenant_id
        self.client_id = client_id
        self._secret = client_secret
        self.label = label
        self.http = HttpClient(transport, f"Entra ID token ({label})", [LOGIN_ORIGIN], sleep=sleep)

    def __repr__(self):
        return f"ClientSecretCredential(label={self.label!r}, client_id={self.client_id!r}, secret=[REDACTED])"

    def _fetch(self, scope):
        url = f"{LOGIN_ORIGIN}/{self.tenant_id}/oauth2/v2.0/token"
        form = urllib.parse.urlencode({
            "grant_type": "client_credentials",
            "client_id": self.client_id,
            "client_secret": self._secret,
            "scope": scope,
        }).encode("ascii")
        resp = self.http.request("POST", url, headers={"Content-Type": "application/x-www-form-urlencoded"},
                                 data=form, safe_retry=True)
        try:
            payload = self.http.json_or_raise(resp)
        except HttpError as exc:
            raise AuthError(f"Could not get a token for {self.label} ({scope}): {exc}") from None
        token = payload.get("access_token")
        if not isinstance(token, str) or not token:
            raise AuthError(f"Token response for {self.label} had no access_token")
        return token, payload.get("expires_in", 3600)


class ManagedIdentityCredential(_CachedCredential):
    """Azure VM / VMSS managed identity through the instance metadata service."""

    def __init__(self, transport, client_id, label, sleep=time.sleep, clock=time.time):
        super().__init__(clock)
        self.client_id = client_id
        self.label = label
        self.http = HttpClient(transport, f"Managed identity ({label})", [IMDS_ORIGIN], sleep=sleep)

    def __repr__(self):
        return f"ManagedIdentityCredential(label={self.label!r}, client_id={self.client_id!r})"

    def _fetch(self, scope):
        resource = scope[: -len("/.default")] if scope.endswith("/.default") else scope
        params = {"api-version": "2018-02-01", "resource": resource}
        if self.client_id:
            params["client_id"] = self.client_id
        url = f"{IMDS_ORIGIN}/metadata/identity/oauth2/token?" + urllib.parse.urlencode(params)
        resp = self.http.request("GET", url, headers={"Metadata": "true"}, safe_retry=True, timeout=30)
        try:
            payload = self.http.json_or_raise(resp)
        except HttpError as exc:
            raise AuthError(f"Managed identity token failed for {self.label}: {exc}") from None
        token = payload.get("access_token")
        if not isinstance(token, str) or not token:
            raise AuthError(f"Managed identity response for {self.label} had no access_token")
        return token, payload.get("expires_in", 3600)


def build_credential(identity, tenant_id, env, transport, sleep=time.sleep, clock=time.time):
    """identity is a config.Identity (resolved, not a same_as reference)."""
    if identity.type == "managed_identity":
        return ManagedIdentityCredential(transport, identity.client_id, identity.label, sleep=sleep, clock=clock)
    secret = env.get(identity.client_secret_env, "")
    if not secret:
        raise ConfigError(
            f"Environment variable {identity.client_secret_env} is not set (client secret for the "
            f"{identity.label} identity)")
    return ClientSecretCredential(transport, tenant_id, identity.client_id, secret, identity.label,
                                  sleep=sleep, clock=clock)


class CredentialSet:
    """Builds and shares credentials per distinct identity (same_as reuses one instance)."""

    def __init__(self, config, env, transport, sleep=time.sleep, clock=time.time):
        self.config = config
        self.env = env
        self.transport = transport
        self.sleep = sleep
        self.clock = clock
        self._by_key = {}

    def get(self, role):
        identity = self.config.identity_for(role)
        key = identity.cache_key()
        if key not in self._by_key:
            self._by_key[key] = build_credential(identity, self.config.tenant_id, self.env, self.transport,
                                                 sleep=self.sleep, clock=self.clock)
        return self._by_key[key]
