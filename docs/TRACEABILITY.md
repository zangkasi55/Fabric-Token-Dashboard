# Fabric Token Dashboard requirement traceability

Requirement IDs refer to the Fabric Token Dashboard Specification supplied
with the baseline. The automated checks are offline. They exercise generated
KQL text and mocked service behavior, not execution or rendering in Fabric.
G1–G4 are the specification's manual acceptance gates and remain open.

| Must requirements | Automated evidence or manual acceptance gate |
|---|---|
| INS-01, INS-02 | `ConfigTests.test_cli_help_mentions_commands`, `DemoTests` |
| INS-03, INS-04 | `EndToEndCliTests.test_install_dry_run_is_offline`, `test_refresh_dry_run_writes_nothing`; run a credential-free sample plan at G1 and a live read-only dry run at G2 |
| INS-05, INS-06 | `EndToEndCliTests.test_doctor_offline_and_online`, `test_sample_install_twice_is_idempotent_and_isolated`; G1 confirms real read access and isolation |
| CFG-01, CFG-02, CFG-03 | `ConfigTests`, `EndToEndCliTests.test_refresh_refuses_state_bound_to_other_workspace_or_source` |
| SEC-01, SEC-02, SEC-03, SEC-04 | `ConfigTests`, `TransportAndRedactionTests`, `EndToEndCliTests.test_live_install_refresh_privacy_and_failures`; inspect the release file list and configure approved secret injection before G1/G2 |
| SEC-05, SEC-06 | `DeployTests`, `EndToEndCliTests`; G1/G2 confirm authorized roles and read access; G3 confirms writes. Tenant settings, role changes, sharing and diagnostics are performed separately by their owners |
| DIM-01–DIM-05 | `SourceQueryTests`, `TransformTests`; validate mappings and unknown categories at G2/G3 and trusted identity at G4 |
| MET-01–MET-06 | `SourceQueryTests.test_query_preserves_per_call_grain_and_unmatched_coverage`, `TransformTests`; G2/G3 check KQL execution and exact source totals for the recorded UTC window |
| MET-07, MET-08 | `test_dashboard.py`: `test_exact_distinct_counts`, `test_team_threshold_and_exact_users`, `test_freshness_is_latest_covered_day`; verify time selection and freshness in Fabric at G1 |
| PRV-01–PRV-05 | `ConfigTests`, `TransformTests`, `EndToEndCliTests.test_live_install_refresh_privacy_and_failures`, `test_dashboard.py`; scan all three tables and test denied access with a separate account at G1/G3 |
| PRV-06, PRV-07 | G4 only: approved opt-in, retention review and the identity-header checks in [Operations](OPERATIONS.md#first-smoke-check) |
| REF-01–REF-05 | `KustoTests`, `EndToEndCliTests.test_live_install_refresh_privacy_and_failures`; verify idempotency and reconcile a real load at G1/G3 |
| REF-06–REF-09 | `StateTests`, `EndToEndCliTests`; G3 verifies single-runner configuration, exit-code alerts and reconciliation, before external scheduling is enabled |
| DSH-01–DSH-03 | `test_dashboard.py`; G1 verifies portal data-source binding, all four pages and coverage tiles |

See [Dashboard](DASHBOARD.md#first-check-after-install) for the portal checks
and [Operations](OPERATIONS.md#snapshot-recovery) for snapshot recovery.
