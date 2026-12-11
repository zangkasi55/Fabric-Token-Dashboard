"""Command-line entry point: python install.py <command> [options]."""

import argparse
import json
import os
import sys
import time

from . import __version__
from .auth import CredentialSet
from .config import load_config
from .demo import run_demo
from .deploy import describe, ensure_deployment, load_make_dashboard, resolve_existing
from .doctor import run_doctor
from .errors import TokenDashboardError
from .fabric import FabricClient
from .ingest import build_source_query, make_window
from .kusto import KustoClient
from .privacy import generate_key
from .redact import Log, redact
from .refresh import run_refresh
from .state import StateStore, default_state_dir
from .transport import OfflineTransport, UrllibTransport

EPILOG = """quick start:
  python install.py demo                                         offline demo, no credentials
  python install.py genkey                                       create a TD_PSEUDONYM_KEY value
  python install.py show-config --config config.json             effective config, no secrets
  python install.py doctor --config config.json                  read-only readiness checks
  python install.py source-query --config config.json            KQL to review/run in Log Analytics
  python install.py install --config config.json --sample        isolated sample deployment (Fabric credentials only)
  python install.py install --config config.json                 live deployment + first refresh
  python install.py refresh --config config.json                 recurring refresh (schedule it yourself)
"""


def build_parser():
    parser = argparse.ArgumentParser(prog="python install.py", description=(
        "Install and refresh the Microsoft Fabric AI token usage dashboard (Eventhouse + Real-Time Dashboard)."),
        epilog=EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--version", action="version", version=f"token-dashboard {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="command")

    def common(p, needs_config=True):
        if needs_config:
            p.add_argument("--config", required=True, help="path to config.json (non-secret IDs only)")
            p.add_argument("--sample", action="store_true",
                           help="use the isolated sample deployment (derived '-sample' names, synthetic data)")
            p.add_argument("--state-dir", help="local state directory (default: .token-dashboard-state next to config)")
        p.add_argument("--verbose", action="store_true", help="more diagnostic output (still redacted)")

    p = sub.add_parser("demo", help="offline demo with synthetic data; writes files only")
    common(p, needs_config=False)
    p.add_argument("--output", default="demo_output", help="output folder (default: demo_output)")
    p.add_argument("--days", type=int, default=14, help="days of synthetic data, 1-30 (default 14)")

    p = sub.add_parser("genkey", help="print a new random pseudonymization key for TD_PSEUDONYM_KEY")
    common(p, needs_config=False)

    p = sub.add_parser("show-config", help="print the effective configuration without secrets")
    common(p)

    p = sub.add_parser("source-query", help="print the Log Analytics KQL a live refresh would run")
    common(p)

    p = sub.add_parser("doctor", help="read-only permission and source checks")
    common(p)
    p.add_argument("--offline", action="store_true", help="only local checks, no network")

    p = sub.add_parser("install", help="create or update Fabric items, then run the first refresh")
    common(p)
    p.add_argument("--dry-run", action="store_true", help="show the plan only; no network, no writes")
    p.add_argument("--skip-refresh", action="store_true", help="deploy items without loading data")
    p.add_argument("--allow-empty", action="store_true", help="allow an empty source to replace the window")

    p = sub.add_parser("refresh", help="reload the rolling window into TokenUsageDaily")
    common(p)
    p.add_argument("--dry-run", action="store_true", help="read and validate source data; write nothing")
    p.add_argument("--allow-empty", action="store_true", help="allow an empty source to replace the window")
    return parser


def _store(config, args):
    return StateStore(args.state_dir or default_state_dir(config), config.deployment_name)


def _kusto_factory(transport, cred, config):
    def factory(query_uri, database):
        return KustoClient(transport, cred, query_uri, database, config.kusto_audience)
    return factory


def cmd_install(args, env, transport, log):
    config = load_config(args.config, sample=args.sample)
    store = _store(config, args)
    if args.dry_run:
        log.step(f"Install plan ({config.mode}) - dry run, no network")
        log.info(f"  workspace {config.workspace_id} (must already exist on a Fabric capacity)")
        for kind, name in (("Eventhouse", config.eventhouse_name), ("KQL database (ReadWrite)", config.database_name),
                           ("Real-Time Dashboard", config.dashboard_name)):
            log.info(f"  {kind}: '{name}'  description marker: {describe(kind, config).split(' ')[-1]}")
        log.info("  tables: TokenUsageDaily, TokenUsageDaily_Staging, TokenUsageLoadLog (.create-merge)")
        log.info(f"  refresh window: {config.lookback_days} day(s); history kept: {config.keep_history_days or 'window only'}")
        log.info(f"  local state: {store.path}")
        load_make_dashboard()
        log.ok("Dry run complete; nothing was contacted or written")
        return 0
    creds = CredentialSet(config, env, transport)
    fabric_cred = creds.get("fabric")
    with store.lock():
        state, kusto = ensure_deployment(config, FabricClient(transport, fabric_cred), store,
                                         _kusto_factory(transport, fabric_cred, config), log)
        if args.skip_refresh:
            log.ok("Install complete (refresh skipped)")
            return 0
        log.step("First refresh")
        run_refresh(config, env, transport, store, log, state=state, creds=creds, kusto=kusto,
                    allow_empty=True if args.allow_empty else None)
    log.ok(f"Install complete. Open '{config.dashboard_name}' in workspace {config.workspace_id}.")
    return 0


def cmd_refresh(args, env, transport, log):
    config = load_config(args.config, sample=args.sample)
    store = _store(config, args)
    creds = CredentialSet(config, env, transport)
    if args.dry_run:
        run_refresh(config, env, OfflineTransport() if config.sample else transport, store, log, creds=creds,
                    dry_run=True)
        return 0
    with store.lock():
        state = resolve_existing(config, FabricClient(transport, creds.get("fabric")), store, log)
        run_refresh(config, env, transport, store, log, state=state, creds=creds,
                    allow_empty=True if args.allow_empty else None)
    return 0


def cmd_show_config(args, env, log):
    config = load_config(args.config, sample=args.sample)
    view = config.public_view(env)
    view["state_file"] = _store(config, args).path
    log.info(json.dumps(view, indent=2))
    return 0


def cmd_doctor(args, env, transport, log):
    config = load_config(args.config, sample=args.sample)
    report = run_doctor(config, env, OfflineTransport() if args.offline else transport, log, offline=args.offline)
    if report.failed:
        log.error("Doctor found blocking problems (see FAIL lines)")
        return 1
    log.ok("Doctor finished without blocking problems")
    return 0


def main(argv=None, env=None, transport=None, log=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    env = dict(os.environ) if env is None else env
    log = log or Log(verbose=getattr(args, "verbose", False))
    if not args.command:
        parser.print_help()
        return 2
    transport = transport or UrllibTransport()
    started = time.monotonic()
    try:
        if args.command == "demo":
            if not 1 <= args.days <= 30:
                parser.error("--days must be between 1 and 30")
            run_demo(args.output, args.days, log)
            return 0
        if args.command == "genkey":
            log.info(generate_key())
            log.warn("Store this value as the TD_PSEUDONYM_KEY environment variable / secret and keep it unchanged.")
            return 0
        if args.command == "show-config":
            return cmd_show_config(args, env, log)
        if args.command == "source-query":
            config = load_config(args.config, sample=False)
            if args.sample:
                log.warn("--sample uses synthetic data; showing the live source query instead")
            log.info(build_source_query(config.apim_resource_id, make_window(config.lookback_days),
                                        config.attribution))
            return 0
        if args.command == "doctor":
            return cmd_doctor(args, env, transport, log)
        if args.command == "install":
            return cmd_install(args, env, transport, log)
        if args.command == "refresh":
            return cmd_refresh(args, env, transport, log)
    except TokenDashboardError as exc:
        log.error(str(exc))
        return exc.exit_code
    except KeyboardInterrupt:
        log.error("Interrupted; rerun the same command to resume safely")
        return 130
    except Exception as exc:  # noqa: BLE001 - never dump locals/bodies; show type only
        log.error(f"Unexpected {type(exc).__name__}: {redact(str(exc))[:300]}")
        if getattr(args, "verbose", False):
            import traceback
            log.debug(redact(traceback.format_exc()))
        return 1
    finally:
        log.debug(f"elapsed {time.monotonic() - started:.1f}s")
    return 2


if __name__ == "__main__":
    sys.exit(main())
