"""Deterministic synthetic source data for the offline demo and --sample installs.

All identities are synthetic (uuid5 from a fixed namespace). Values for a given UTC day are stable
regardless of the run date, so reruns are idempotent.
"""

import datetime as dt
import random
import uuid

from .ingest import SourceRow
from .mapping import Mappings

_NS = uuid.UUID("6f1b8f4e-3c55-4a8e-9a57-1d2f0c7b9e10")

AGENTS = [
    ("sample-hr-assistant", "HR Assistant"),
    ("sample-it-helpdesk", "IT Helpdesk Bot"),
    ("sample-sales-copilot", "Sales Copilot"),
    ("sample-finance-analyst", "Finance Analyst"),
    ("sample-legal-reviewer", "Legal Reviewer"),
]
UNMAPPED_SUBSCRIPTION = "sample-unregistered-app"
TEAMS = [
    ("Human Resources", 8, ["sample-hr-assistant", "sample-it-helpdesk"]),
    ("IT Operations", 10, ["sample-it-helpdesk", "sample-finance-analyst"]),
    ("Sales", 12, ["sample-sales-copilot", "sample-it-helpdesk"]),
    ("Finance", 7, ["sample-finance-analyst", "sample-sales-copilot"]),
    ("Legal", 3, ["sample-legal-reviewer"]),
]
UNTEAMED_USERS = 4


def _users():
    users = []
    n = 0
    for team, size, agents in TEAMS:
        for _ in range(size):
            n += 1
            users.append((str(uuid.uuid5(_NS, f"sample-user-{n}")), team, agents))
    for _ in range(UNTEAMED_USERS):
        n += 1
        users.append((str(uuid.uuid5(_NS, f"sample-user-{n}")), None, ["sample-it-helpdesk"]))
    return users


def sample_mappings():
    team_map = {oid: team for oid, team, _ in _users() if team}
    return Mappings(agent_map={sub: name for sub, name in AGENTS}, team_map=team_map)


def generate(window):
    """Return (source_rows, mappings) for every day in the window (today is partial-day sized)."""
    users = _users()
    rows = []
    day = window.start_day
    while day < window.end_day_exclusive:
        rng = random.Random(day.toordinal() * 7919 + 17)
        weekend = day.weekday() >= 5
        partial = 0.4 if day == window.end_day_exclusive - dt.timedelta(days=1) else 1.0
        for oid, _team, agents in users:
            if rng.random() < (0.75 if weekend else 0.2):
                continue
            for sub in agents:
                if rng.random() < 0.35:
                    continue
                calls = max(1, int(rng.randint(1, 9) * partial))
                prompt = sum(rng.randint(250, 2400) for _ in range(calls))
                completion = sum(rng.randint(80, 900) for _ in range(calls))
                rows.append(SourceRow(day, sub, oid, prompt, completion, prompt + completion, calls,
                                      log_records=calls + rng.randint(0, 2)))
        for sub in [s for s, _ in AGENTS] + [UNMAPPED_SUBSCRIPTION]:
            calls = max(1, int(rng.randint(2, 12) * partial * (0.3 if weekend else 1)))
            prompt = sum(rng.randint(200, 1500) for _ in range(calls))
            completion = sum(rng.randint(60, 600) for _ in range(calls))
            rows.append(SourceRow(day, sub, "", prompt, completion, prompt + completion, calls,
                                  log_records=calls, unmatched_requests=1 if sub == UNMAPPED_SUBSCRIPTION else 0))
        rows.append(SourceRow(day, "sample-it-helpdesk", "not-a-guid", 500, 200, 700, 1, log_records=1))
        day += dt.timedelta(days=1)
    return rows, sample_mappings()
