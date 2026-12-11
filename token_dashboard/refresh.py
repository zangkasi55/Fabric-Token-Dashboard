"""Refresh pipeline: read source -> map -> pseudonymize -> validate -> verified snapshot."""

import datetime as dt
import time

from . import sample
from .auth import CredentialSet
from .deploy import check_state_binding
from .errors import SafetyError, TokenDashboardError
from .graph import GraphDirectory
from .ingest import LogAnalyticsSource, build_usage_rows, collect_user_oids, make_window
from .kusto import KustoClient, load_log_command, verify_schema, write_snapshot
from .mapping import Mappings
from .privacy import load_pseudonymizer

UTC = dt.timezone.utc


def read_source(config, env, transport, creds, window, log, sleep=time.sleep):
    """Return (source_rows, mappings, departments) without writing anything."""
    if config.sample:
        log.info("Using synthetic sample data (no source credentials needed)")
        rows, mappings = sample.generate(window)
        return rows, mappings, None
    mappings = Mappings.from_config(config)
    source = LogAnalyticsSource(transport, creds.get("monitor"), config.la_workspace_id,
                                config.apim_resource_id, config.attribution, sleep=sleep)
    log.info(f"Querying Log Analytics for {window.start_day} .. {window.end:%Y-%m-%dT%H:%M}Z (UTC)")
    rows = source.fetch(window)
    departments = None
    if config.graph_enabled:
        oids, _ = collect_user_oids(rows)
        need = sorted(o for o in oids if o not in mappings.team_map)
        log.info(f"Looking up department for {len(need)} user(s) in Microsoft Graph")
        departments = GraphDirectory(transport, creds.get("graph"), config.graph_max_users, sleep=sleep).departments(need)
    return rows, mappings, departments


def quality_lines(quality):
    total = quality.get("totaltokens", 0) or 0

    def pct(v):
        return f"{(100.0 * v / total):.1f}%" if total else "n/a"

    return [
        f"rows={quality.get('rows', 0)} days={quality.get('days', 0)} requests={quality.get('requests', 0)} "
        f"total_tokens={total} distinct_pseudonymous_users={quality.get('distinct_users', 0)}",
        f"unmapped agent tokens {pct(quality['unmapped_agent_tokens'])}, unknown user tokens "
        f"{pct(quality['unknown_user_tokens'])}, unmapped team tokens {pct(quality['unmapped_team_tokens'])}",
        f"gateway-unmatched calls={quality['unmatched_gateway_requests']} ambiguous calls="
        f"{quality['ambiguous_gateway_requests']} blank-RequestId calls={quality['blank_request_id_calls']} "
        f"rejected user header values (calls)={quality['rejected_user_value_requests']}",
    ]


def run_refresh(config, env, transport, store, log, state=None, creds=None, kusto=None, now=None,
                dry_run=False, allow_empty=None, sleep=time.sleep):
    creds = creds or CredentialSet(config, env, transport, sleep=sleep)
    window = make_window(config.lookback_days, now)
    pseudonymizer = load_pseudonymizer(config, env)
    allow_empty = config.allow_empty_replace if allow_empty is None else allow_empty

    if not dry_run and kusto is None:
        state = state or store.load()
        if not state.get("query_uri") or not state.get("database_name"):
            raise SafetyError("Deployment state has no database; run install first")
        check_state_binding(state, config)
        if state.get("mode") != config.mode or state.get("workspace_id") != config.workspace_id:
            raise SafetyError("Deployment state does not match this mode/workspace; refusing to write")
        kusto = KustoClient(transport, creds.get("fabric"), state["query_uri"], state["database_name"],
                            config.kusto_audience, sleep=sleep)
        verify_schema(kusto)

    run_time = dt.datetime.now(UTC).replace(microsecond=0)
    try:
        source_rows, mappings, departments = read_source(config, env, transport, creds, window, log, sleep)
        rows, quality = build_usage_rows(source_rows, mappings, pseudonymizer, window, departments,
                                         config.max_rows)
    except TokenDashboardError as exc:
        if not dry_run and kusto is not None:
            _append_log(kusto, log, run_time, config, window, 0, 0, "failed", type(exc).__name__)
        raise
    for line in quality_lines(quality):
        log.info("  " + line)
    if dry_run:
        log.ok("Dry run: nothing was written")
        return {"dry_run": True, "quality": quality, "rows": rows, "window": window}

    try:
        result = write_snapshot(kusto, rows, window, config.keep_history_days, config.max_command_bytes,
                                config.chunk_rows, allow_empty, log)
    except TokenDashboardError as exc:
        _append_log(kusto, log, run_time, config, window, 0, 0, "failed", type(exc).__name__)
        raise
    notes = (f"unmapped_agent_tokens={quality['unmapped_agent_tokens']}; unknown_user_tokens="
             f"{quality['unknown_user_tokens']}; unmapped_team_tokens={quality['unmapped_team_tokens']}; "
             f"unmatched={quality['unmatched_gateway_requests']}; ambiguous={quality['ambiguous_gateway_requests']}; "
             f"blank_request_id={quality['blank_request_id_calls']}")
    _append_log(kusto, log, run_time, config, window, result["rows_written"], quality["totaltokens"],
                "succeeded", notes)
    log.ok(f"Snapshot verified: {result['rows_written']} window row(s) written, {result['history_rows_kept']} "
           f"history row(s) kept, table now {result['table_rows']} row(s)")
    st = store.load()
    st["last_refresh"] = {"run_time_utc": run_time.isoformat(), "window_start_day": window.start_day.isoformat(),
                          "rows_written": result["rows_written"], "table_rows": result["table_rows"],
                          "table_total_tokens": result["table_total_tokens"]}
    store.save(st)
    return {"dry_run": False, "quality": quality, "result": result, "window": window}


def _append_log(kusto, log, run_time, config, window, rows, total, status, notes):
    try:
        kusto.mgmt(load_log_command(run_time, config.deployment_name, config.mode, window, rows, total, status, notes))
    except Exception as exc:  # noqa: BLE001 - load log is informational only
        log.warn(f"Could not append to TokenUsageLoadLog ({type(exc).__name__})")
