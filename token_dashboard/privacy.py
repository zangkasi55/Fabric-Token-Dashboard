"""Stable HMAC pseudonymization of Entra user object IDs."""

import hashlib
import hmac
import re
import secrets

from .errors import ConfigError
from .redact import register_secret

MIN_KEY_BYTES = 32
OID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
# Public, non-secret key used ONLY for synthetic sample data (demo and --sample installs).
SAMPLE_KEY = b"token-dashboard-sample-data-only-not-a-secret-key-v1"
_DOMAIN = b"token-dashboard:user:v1:"


def normalize_oid(value):
    """Return a lowercase GUID string or '' when the value is not a well-formed object ID."""
    if not isinstance(value, str):
        return ""
    text = value.strip().lower()
    if text.startswith("{") and text.endswith("}"):
        text = text[1:-1]
    return text if OID_RE.match(text) else ""


class Pseudonymizer:
    def __init__(self, key):
        if not isinstance(key, bytes) or len(key) < MIN_KEY_BYTES:
            raise ConfigError(f"Pseudonymization key must be at least {MIN_KEY_BYTES} bytes")
        self._key = key

    def __repr__(self):
        return "Pseudonymizer(key=[REDACTED])"

    def user_key(self, oid):
        norm = normalize_oid(oid)
        if not norm:
            return ""
        return hmac.new(self._key, _DOMAIN + norm.encode("ascii"), hashlib.sha256).hexdigest()[:32]


def load_pseudonymizer(config, env):
    if config.sample:
        return Pseudonymizer(SAMPLE_KEY)
    value = env.get(config.pseudonym_key_env, "")
    if not value:
        raise ConfigError(f"Environment variable {config.pseudonym_key_env} is not set. Create one with "
                          "'python install.py genkey' and keep the same value for every refresh.")
    key = value.encode("utf-8")
    if len(key) < MIN_KEY_BYTES:
        raise ConfigError(f"{config.pseudonym_key_env} must be at least {MIN_KEY_BYTES} bytes")
    if len(set(value)) < 8:
        raise ConfigError(f"{config.pseudonym_key_env} looks low-entropy; generate one with 'python install.py genkey'")
    register_secret(value)
    return Pseudonymizer(key)


def generate_key():
    return secrets.token_urlsafe(48)
