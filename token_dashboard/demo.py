"""Offline demo: synthetic data through the real pipeline, no network and no credentials."""

import csv
import json
from base64 import b64decode
import os
from collections import defaultdict

from . import sample
from .deploy import dashboard_definition, load_make_dashboard
from .errors import TokenDashboardError
from .ingest import build_usage_rows, make_window
from .kusto import build_snapshot_plan, table_commands
from .privacy import SAMPLE_KEY, Pseudonymizer
from .refresh import quality_lines
from .schema import COLUMNS, UNMAPPED_TEAM

DEMO_CLUSTER = "https://demo-cluster.z0.kusto.fabric.microsoft.com"
DEMO_DATABASE_ID = "11111111-2222-4333-8444-555555555555"
DEMO_WORKSPACE_ID = "66666666-7777-4888-9999-aaaaaaaaaaaa"


class _DemoConfig:
    dashboard_title = "AI Token Usage (demo)"

    def __init__(self, min_team_users):
        self.min_team_users = min_team_users


def summarize(rows, min_team_users):
    by_agent = defaultdict(lambda: [0, 0])
    team_tokens = defaultdict(int)
    team_users = defaultdict(set)
    users = set()
    for r in rows:
        by_agent[r.agent][0] += r.total_tokens
        by_agent[r.agent][1] += r.requests
        team_tokens[r.team] += r.total_tokens
        if r.user_key:
            team_users[r.team].add(r.user_key)
            users.add(r.user_key)
    teams, small_tokens, small_count = [], 0, 0
    for team in sorted(team_tokens):
        if team != UNMAPPED_TEAM and len(team_users[team]) < min_team_users:
            small_tokens += team_tokens[team]
            small_count += 1
        else:
            teams.append((team, team_tokens[team], len(team_users[team])))
    if small_count:
        teams.append((f"Teams below {min_team_users} users ({small_count} combined)", small_tokens, None))
    return {"agents": sorted((a, v[0], v[1]) for a, v in by_agent.items()), "teams": teams, "users": len(users)}


def run_demo(output_dir, days, log, now=None, min_team_users=5):
    window = make_window(days, now)
    source_rows, mappings = sample.generate(window)
    rows, quality = build_usage_rows(source_rows, mappings, Pseudonymizer(SAMPLE_KEY), window)
    os.makedirs(output_dir, exist_ok=True)

    csv_path = os.path.join(output_dir, "TokenUsageDaily.csv")
    with open(csv_path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow([c for c, _ in COLUMNS])
        for r in rows:
            writer.writerow(r.as_csv_row())

    plan = build_snapshot_plan(rows, window, 0, 1000000, 2000)
    kql_path = os.path.join(output_dir, "snapshot_commands.kql")
    with open(kql_path, "w", encoding="utf-8") as fh:
        fh.write("// Management commands a refresh would run (demo data, not executed).\n\n")
        for cmd in table_commands() + plan.all_commands():
            fh.write(cmd + "\n\n")

    written = [csv_path, kql_path]
    try:
        definition, _ = dashboard_definition(load_make_dashboard(), DEMO_CLUSTER, DEMO_DATABASE_ID,
                                             DEMO_WORKSPACE_ID, _DemoConfig(min_team_users))
        doc = json.loads(b64decode(definition["parts"][0]["payload"]).decode("utf-8"))
        dash_path = os.path.join(output_dir, "RealTimeDashboard.json")
        with open(dash_path, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=2, sort_keys=True)
        written.append(dash_path)
    except TokenDashboardError as exc:
        log.warn(f"Dashboard definition skipped: {exc}")

    summary = summarize(rows, min_team_users)
    lines = [f"Demo window (UTC): {window.start_day} .. {window.end_day_exclusive} (exclusive), today is partial",
             "Data quality:"] + ["  " + q for q in quality_lines(quality)]
    lines.append("Tokens by agent (total tokens, model calls):")
    lines += [f"  {a:<24} {t:>12,} {n:>8,}" for a, t, n in summary["agents"]]
    lines.append(f"Tokens by team (teams with fewer than {min_team_users} identified users are combined):")
    lines += [f"  {t:<40} {v:>12,}" + (f"  users={u}" if u is not None else "") for t, v, u in summary["teams"]]
    lines.append(f"Distinct pseudonymous users: {summary['users']} (per-user rows use HMAC keys only)")
    summary_path = os.path.join(output_dir, "summary.txt")
    with open(summary_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    written.append(summary_path)
    for line in lines:
        log.info(line)
    log.ok(f"Demo files in {output_dir}: " + ", ".join(os.path.basename(p) for p in written))
    return {"rows": rows, "quality": quality, "files": written, "summary": summary}
