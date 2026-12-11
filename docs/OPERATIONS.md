# Operations

## Sample vs live

| | Sample (`--sample`) | Live |
|---|---|---|
| Data | Generated test data | Bounded snapshot from the approved APIM / Log Analytics source |
| Workspace | Private sandbox | Dedicated, restricted operations workspace |
| Secrets needed | `TD_FABRIC_CLIENT_SECRET` (or a managed identity) | Also `TD_MONITOR_CLIENT_SECRET`, `TD_PSEUDONYM_KEY`, and `TD_GRAPH_CLIENT_SECRET` if Graph is enabled |
| Item names | Suffixed `-sample` / `_sample` / ` (sample)` | As configured |
| State file (default: next to the config) | `.token-dashboard-state/<deployment_name>-sample.json` | `.token-dashboard-state/<deployment_name>.json` |

Keep the sample and live installs in separate workspaces, each with its own config file. The sample suffix keeps sample item names apart from live ones, but it does not isolate the data. Never point a sample install at a live workspace.

## First smoke check

Run this check after each install. Repeat it after any change to roles or configuration.

1. **ACLs.** Check who has access to the workspace. Only authorized operations administrators should appear, and nothing should be shared outside that group.
2. **Totals.**
   - Check the runner exit code and CLI output first. `TokenUsageLoadLog` is best effort and preflight failures can leave no row.
   - For a successful run, compare the log's `TotalTokens` with `TokenUsageDaily` over `Day >= WindowStartUtc and Day < WindowEndUtc`. The log covers only the newly loaded window, not retained history. The end may be mid-day; that day's aggregate contains only records read before the cutoff. Reconcile Overview against the same **closed UTC days**, not the dashboard's default range.
   - For live data, generate the KQL with `python install.py source-query --config config.json`, set its bounds to the exact recorded UTC window, then run it in Log Analytics. Compare tokens and requests with `TokenUsageDaily`; the log has no `Requests` column. Investigate differences before promotion.
3. **Unknowns.** Review the share of usage that is unattributed: rows with an empty `UserKey`, rows with `Agent` set to `Unmapped agent`, and rows with `Team` set to `Unmapped team`. A high share usually means one of these:
   - the identity policy or diagnostics are missing;
   - the agent mapping is out of date;
   - the Graph lookup is not set up.
4. **Identity header (optional live G4 only).** After approval, run the tests below in `ApiManagementGatewayLogs`:
   - A signed-in caller records their own validated `oid` in `BackendRequestHeaders`.
   - A signed-in caller who sends a forged header still records their own `oid`, never the value they sent.
   - An unauthenticated or non-user caller who sends the header is rejected, or logged with no identity.
   - An API that is not opted in logs no identity value.
   - `RequestHeaders` contains no identity header.
   - Neither column contains `Authorization` or subscription keys.
5. **Privacy.** Check the serving, staging and load-log tables for raw user IDs, names, emails, prompts, completions or request/response bodies. With a separate account that has no workspace access, confirm it cannot open either the dashboard or the KQL database.

## Routine refresh

- Schedule `python install.py refresh --config config.json` only after live pilot approval. Inject secrets from the approved job runner's secret store.
- Keep the same `--state-dir` between runs. It goes after the command name, for example `refresh --config config.json --state-dir DIR`.
- Treat exit code `1` (failure) or `2` (configuration) as an alert.
- Use the runner's exit code and CLI output as the primary evidence; check `TokenUsageLoadLog` when a row is available.
- Allow only one refresh at a time. Configure the runner so it does not start a new run while one is still running.
- Failed, partial and invalid source reads preserve the previous snapshot. Use `--allow-empty` only for an approved, confirmed-empty source.

## Snapshot recovery

If the replacement is not confirmed or final verification fails, assume the
serving table may have changed. The CLI reports the failure; if a load-log row
can be written, it records generic `failed` status and the exception class.
There is no automatic rollback.

1. Pause the scheduler and tell viewers not to rely on the snapshot.
2. Run `refresh --dry-run` with the same config and state directory. Review the
   source window and totals before a validated `refresh`, or use an approved
   recovery procedure. The real refresh re-reads the source.
3. Reconcile the restored data against the source for the matching UTC window
   before resuming consumption or scheduling.

## Changes

- **Opting in an API:** apply the identity policy to the API, add the header to the backend allowlist only, add the API ID to `source.user_attribution.trusted_api_ids`, and rerun the identity header tests. When an API is opted out, remove it from both the allowlist and `trusted_api_ids`.
- **Log Analytics retention:** for opted-in users, the raw `oid` in `BackendRequestHeaders` is personal data. Review the workspace's retention and access under your privacy policy.
- **Agent mapping:** update it when APIM subscriptions are added or retired.
- **Local team mapping:** this file is optional and stays outside version control. Keep it in a location with restricted access.
- **Pseudonym key:** rotating the key re-pseudonymizes every user. Users from before the rotation will no longer match users after it. Rotate the key only on purpose, using `genkey`.
- **Offboarding:** remove workspace access and rotate the service principal secrets according to your policy.

## Troubleshooting

| Symptom | Check |
|---|---|
| `doctor` exit code 2 | Fix the invalid config or CLI input. |
| `doctor` exit code 1 | Read the `FAIL` lines. Missing secret variables are named, not printed; `show-config` shows which variables are set. |
| `doctor` fails on Graph | `identities.graph` defaults to `same_as: monitor`. Grant the Graph permission to that app, or configure a separate Graph app (see the README section *Identities and roles*). |
| `doctor` fails on Fabric | Check the tenant setting *Service principals can use Fabric APIs*, the workspace role, and that the workspace has capacity |
| `.set-or-replace` denied | Confirm the principal has Workspace Contributor or higher on this workspace. That role inherits Table Admin. |
| Users all unattributed | Check the backend request header allowlist, and that the JWT policy sets the header |
| No rows from Log Analytics | Check the diagnostic setting, the resource-specific tables, the Analytics plan, the Reader role and the time window |
| All teams `Unmapped team` | Check the Graph app consent and that `department` is populated, or provide a local mapping |
