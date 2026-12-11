"""Secret redaction and console logging."""

import re
import sys
import threading

_LOCK = threading.Lock()
_SECRETS = set()

_PATTERNS = [
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9\-._~+/]+=*"), "Bearer [REDACTED]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*"), "[REDACTED-JWT]"),
    (re.compile(r"(?i)(client_secret|client_assertion|access_token|refresh_token|password|sig)=([^&\s\"']+)"), r"\1=[REDACTED]"),
    (re.compile(r"(?i)(\"(?:client_secret|access_token|refresh_token|password)\"\s*:\s*\")[^\"]*\""), r"\1[REDACTED]\""),
]


def register_secret(value):
    if isinstance(value, bytes):
        try:
            value = value.decode("utf-8")
        except UnicodeDecodeError:
            return
    if value and len(value) >= 6:
        with _LOCK:
            _SECRETS.add(value)


def clear_registered_secrets():
    with _LOCK:
        _SECRETS.clear()


def redact(text):
    if text is None:
        return ""
    text = str(text)
    with _LOCK:
        secrets = sorted(_SECRETS, key=len, reverse=True)
    for secret in secrets:
        if secret in text:
            text = text.replace(secret, "[REDACTED]")
    for pattern, repl in _PATTERNS:
        text = pattern.sub(repl, text)
    return text


class Log:
    """Minimal console logger; every line passes through redact()."""

    def __init__(self, stream=None, err_stream=None, verbose=False):
        self.stream = stream or sys.stdout
        self.err_stream = err_stream or sys.stderr
        self.verbose = verbose

    def _write(self, stream, prefix, msg):
        stream.write(redact(f"{prefix}{msg}") + "\n")
        stream.flush()

    def info(self, msg):
        self._write(self.stream, "", msg)

    def step(self, msg):
        self._write(self.stream, "==> ", msg)

    def ok(self, msg):
        self._write(self.stream, "[ok] ", msg)

    def warn(self, msg):
        self._write(self.err_stream, "[warn] ", msg)

    def error(self, msg):
        self._write(self.err_stream, "[error] ", msg)

    def debug(self, msg):
        if self.verbose:
            self._write(self.err_stream, "[debug] ", msg)
