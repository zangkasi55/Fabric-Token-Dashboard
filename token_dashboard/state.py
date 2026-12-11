"""Local deployment state (item IDs and hashes only, never secrets) and a single-runner lock."""

import contextlib
import json
import os
import time

from .errors import ConfigError, TokenDashboardError

STATE_VERSION = 1
STALE_LOCK_SECONDS = 6 * 3600


class StateStore:
    def __init__(self, directory, deployment_name):
        self.directory = os.path.abspath(directory)
        self.deployment_name = deployment_name
        self.path = os.path.join(self.directory, f"{deployment_name}.json")
        self.lock_path = os.path.join(self.directory, f"{deployment_name}.lock")

    def load(self):
        if not os.path.isfile(self.path):
            return {}
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except ValueError:
            raise ConfigError(f"State file is corrupt: {self.path}. Move it aside; the next install will "
                              "re-discover items by name and deployment marker.") from None
        if not isinstance(data, dict) or data.get("version") != STATE_VERSION:
            raise ConfigError(f"State file has an unsupported format: {self.path}")
        if data.get("deployment_name") != self.deployment_name:
            raise ConfigError("State file belongs to another deployment")
        return data

    def save(self, data):
        os.makedirs(self.directory, mode=0o700, exist_ok=True)
        data = dict(data)
        data["version"] = STATE_VERSION
        data["deployment_name"] = self.deployment_name
        tmp = self.path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, sort_keys=True)
            fh.write("\n")
        os.replace(tmp, self.path)
        return data

    @contextlib.contextmanager
    def lock(self):
        os.makedirs(self.directory, mode=0o700, exist_ok=True)
        try:
            fd = os.open(self.lock_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            age = time.time() - os.path.getmtime(self.lock_path)
            hint = " It looks stale; delete it if no other run is active." if age > STALE_LOCK_SECONDS else ""
            raise TokenDashboardError(f"Another install/refresh holds {self.lock_path}.{hint}") from None
        try:
            with os.fdopen(fd, "w") as fh:
                fh.write(str(os.getpid()))
            yield
        finally:
            with contextlib.suppress(OSError):
                os.remove(self.lock_path)


def default_state_dir(config):
    return os.path.join(config.base_dir, ".token-dashboard-state")
