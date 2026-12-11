"""Target table contract shared with the dashboard definition. Do not change without coordination."""

import datetime as dt
import re
from dataclasses import dataclass

from .errors import DataValidationError

TABLE = "TokenUsageDaily"
STAGING_TABLE = "TokenUsageDaily_Staging"
LOAD_LOG_TABLE = "TokenUsageLoadLog"

COLUMNS = (
    ("Day", "datetime"),
    ("Agent", "string"),
    ("UserKey", "string"),
    ("Team", "string"),
    ("PromptTokens", "long"),
    ("CompletionTokens", "long"),
    ("TotalTokens", "long"),
    ("Requests", "long"),
)

LOAD_LOG_COLUMNS = (
    ("RunTimeUtc", "datetime"),
    ("Deployment", "string"),
    ("Mode", "string"),
    ("WindowStartUtc", "datetime"),
    ("WindowEndUtc", "datetime"),
    ("Rows", "long"),
    ("TotalTokens", "long"),
    ("Status", "string"),
    ("Notes", "string"),
)

UNMAPPED_AGENT = "Unmapped agent"
UNMAPPED_TEAM = "Unmapped team"
UNKNOWN_USER_KEY = ""

MAX_LONG = 2 ** 63 - 1
MAX_LABEL_LEN = 256
USER_KEY_RE = re.compile(r"^[0-9a-f]{32}$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


def schema_text(columns=COLUMNS):
    return ", ".join(f"{name}:{ctype}" for name, ctype in columns)


@dataclass(frozen=True, order=True)
class UsageRow:
    day: dt.date
    agent: str
    user_key: str
    team: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    requests: int

    def key(self):
        return (self.day, self.agent, self.user_key, self.team)

    def as_csv_row(self):
        return [self.day.isoformat() + "T00:00:00Z", self.agent, self.user_key, self.team,
                self.prompt_tokens, self.completion_tokens, self.total_tokens, self.requests]


def clean_label(value):
    """Normalize a display label; return '' if unusable."""
    if value is None:
        return ""
    text = " ".join(str(value).split())
    if _CONTROL_RE.search(text):
        return ""
    return text


def _check_label(name, value, idx):
    if not isinstance(value, str) or not value:
        raise DataValidationError(f"row {idx}: {name} must be a non-empty string")
    if len(value) > MAX_LABEL_LEN or _CONTROL_RE.search(value) or value != value.strip():
        raise DataValidationError(f"row {idx}: {name} label is too long or contains control/edge whitespace")


def _check_long(name, value, idx):
    if isinstance(value, bool) or not isinstance(value, int):
        raise DataValidationError(f"row {idx}: {name} must be an integer")
    if value < 0 or value > MAX_LONG:
        raise DataValidationError(f"row {idx}: {name} is out of range")


def validate_rows(rows, window_start=None, window_end_exclusive=None):
    """Validate every row before anything is written. Raises DataValidationError."""
    seen = set()
    for idx, row in enumerate(rows):
        if not isinstance(row, UsageRow):
            raise DataValidationError(f"row {idx}: not a UsageRow")
        if not isinstance(row.day, dt.date) or isinstance(row.day, dt.datetime):
            raise DataValidationError(f"row {idx}: Day must be a date")
        if window_start and row.day < window_start:
            raise DataValidationError(f"row {idx}: Day {row.day} is before the window start")
        if window_end_exclusive and row.day >= window_end_exclusive:
            raise DataValidationError(f"row {idx}: Day {row.day} is after the window end")
        _check_label("Agent", row.agent, idx)
        _check_label("Team", row.team, idx)
        if row.user_key != UNKNOWN_USER_KEY and not USER_KEY_RE.match(row.user_key or ""):
            raise DataValidationError(f"row {idx}: UserKey must be empty or a 32-char lowercase hex pseudonym")
        for name in ("prompt_tokens", "completion_tokens", "total_tokens", "requests"):
            _check_long(name, getattr(row, name), idx)
        if row.requests == 0 and row.total_tokens > 0:
            raise DataValidationError(f"row {idx}: tokens without requests")
        if row.key() in seen:
            raise DataValidationError(f"row {idx}: duplicate Day/Agent/UserKey/Team")
        seen.add(row.key())
    return True


def totals(rows):
    out = {"Rows": 0, "PromptTokens": 0, "CompletionTokens": 0, "TotalTokens": 0, "Requests": 0}
    for r in rows:
        out["Rows"] += 1
        out["PromptTokens"] += r.prompt_tokens
        out["CompletionTokens"] += r.completion_tokens
        out["TotalTokens"] += r.total_tokens
        out["Requests"] += r.requests
    return out
