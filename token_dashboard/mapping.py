"""Admin-maintained CSV mappings: APIM subscription -> agent, user object ID -> team, department -> team."""

import csv
import io
import os

from .errors import ConfigError
from .privacy import normalize_oid
from .schema import MAX_LABEL_LEN, UNMAPPED_AGENT, UNMAPPED_TEAM, clean_label

MAX_CSV_BYTES = 10 * 1024 * 1024
RESERVED = {UNMAPPED_AGENT.lower(), UNMAPPED_TEAM.lower()}


def _read_csv(path, required, label):
    if not os.path.isfile(path):
        raise ConfigError(f"{label} file not found: {path}")
    if os.path.getsize(path) > MAX_CSV_BYTES:
        raise ConfigError(f"{label} file is larger than {MAX_CSV_BYTES} bytes")
    with open(path, "r", encoding="utf-8-sig", newline="") as fh:
        text = fh.read()
    lines = [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    reader = csv.DictReader(io.StringIO("\n".join(lines)))
    headers = [h.strip().lower() for h in (reader.fieldnames or [])]
    missing = [c for c in required if c not in headers]
    if missing:
        raise ConfigError(f"{label} must have columns {', '.join(required)} (missing {', '.join(missing)})")
    rows = []
    for line_no, row in enumerate(reader, start=2):
        rows.append((line_no, {str(k).strip().lower(): (v or "") for k, v in row.items() if k is not None}))
    return rows


def _label(value, label, line_no):
    text = clean_label(value)
    if not text or len(text) > MAX_LABEL_LEN:
        raise ConfigError(f"{label} line {line_no}: label is empty, too long or has control characters")
    if text.lower() in RESERVED:
        raise ConfigError(f"{label} line {line_no}: '{text}' is a reserved label")
    return text


def _put(mapping, key, value, label, line_no):
    if key in mapping and mapping[key] != value:
        raise ConfigError(f"{label} line {line_no}: conflicting duplicate key")
    mapping[key] = value


def load_agent_map(path):
    """apim_subscription_id,agent_name -> {lowercase subscription id: agent}."""
    out = {}
    if not path:
        return out
    for line_no, row in _read_csv(path, ("apim_subscription_id", "agent_name"), "Agent map"):
        sub = row["apim_subscription_id"].strip().lower()
        if not sub or len(sub) > 256 or clean_label(sub) != sub:
            raise ConfigError(f"Agent map line {line_no}: invalid apim_subscription_id")
        _put(out, sub, _label(row["agent_name"], "Agent map", line_no), "Agent map", line_no)
    return out


def load_team_map(path):
    """user_object_id,team -> {oid: team}."""
    out = {}
    if not path:
        return out
    for line_no, row in _read_csv(path, ("user_object_id", "team"), "Team map"):
        oid = normalize_oid(row["user_object_id"])
        if not oid:
            raise ConfigError(f"Team map line {line_no}: user_object_id must be a GUID")
        _put(out, oid, _label(row["team"], "Team map", line_no), "Team map", line_no)
    return out


def load_department_map(path):
    """department,team -> {lowercase department: team}."""
    out = {}
    if not path:
        return out
    for line_no, row in _read_csv(path, ("department", "team"), "Department map"):
        dept = clean_label(row["department"]).lower()
        if not dept:
            raise ConfigError(f"Department map line {line_no}: department is empty")
        _put(out, dept, _label(row["team"], "Department map", line_no), "Department map", line_no)
    return out


class Mappings:
    def __init__(self, agent_map=None, team_map=None, department_map=None):
        self.agent_map = agent_map or {}
        self.team_map = team_map or {}
        self.department_map = department_map or {}

    @classmethod
    def from_config(cls, config):
        return cls(load_agent_map(config.resolve_path(config.agent_map_csv)),
                   load_team_map(config.resolve_path(config.team_map_csv)),
                   load_department_map(config.resolve_path(config.department_map_csv)))

    def agent_for(self, subscription_id):
        key = (subscription_id or "").strip().lower()
        return self.agent_map.get(key, UNMAPPED_AGENT) if key else UNMAPPED_AGENT

    def team_for(self, oid, departments):
        """Local team map wins, then Graph department (optionally remapped), else Unmapped team."""
        if not oid:
            return UNMAPPED_TEAM
        if oid in self.team_map:
            return self.team_map[oid]
        dept = clean_label((departments or {}).get(oid) or "")
        if not dept or len(dept) > MAX_LABEL_LEN or dept.lower() in RESERVED:
            return UNMAPPED_TEAM
        return self.department_map.get(dept.lower(), dept)
