# Fabric Token Dashboard

A Microsoft Fabric **Real-Time Dashboard** backed by an **Eventhouse / KQL database** that shows language-model token usage flowing through Azure API Management (APIM).

It is delivered as a source package: extract, configure, check, then install. The package does **not** create a Power BI Org App, a Rayfin app, or a CI/CD task.

## Manuals

- [Sample dashboard](docs/SAMPLE_DASHBOARD.md) — four-page preview, native Fabric definition, and synthetic data.
- [User manual](docs/USER_GUIDE.md) — open the dashboard and interpret all four pages.
- [Installation manual](docs/INSTALLATION.md) — verify the ZIP, run the demo, and validate a private Fabric sandbox.
- [Architecture diagram](docs/ARCHITECTURE.md) — see the data flow and download the editable Excalidraw source.
- [Operations runbook](docs/OPERATIONS.md) — reconcile loads, manage access, and recover from refresh failures.

## What you get

| Tab | Shows |
|---|---|
| Overview | Total prompt, completion and total tokens; trend over the snapshot window; unknown/unattributed share |
| Agents | Tokens by agent (one agent = one APIM **subscription ID**) |
| Teams | Tokens by team (current Entra `department`, a local mapping, or `Unmapped team`) |
| Users | Tokens by pseudonymous user |

### Data scope

- **Included:** tokens from instrumented APIM language-model calls that return usage.
- **Not included:** Microsoft 365 Copilot or Copilot Studio usage and credits. These are not available from this source.
- **Never stored in Fabric:** prompts, completions, request or response bodies, raw user IDs, names, or email addresses. Users appear only as keyed pseudonyms. (The source Log Analytics workspace does hold the raw `oid` for opted-in users. See [Per-user attribution](#per-user-attribution-optional-trusted-only).)
- **Agent mapping:** uses the APIM *subscription ID*. It does not use the subscription key or the Azure subscription ID.

### Privacy model

- Install into a **dedicated, capacity-backed Fabric workspace** that only authorized operations administrators can access.
- Everyone who can open the dashboard sees the same data, including per-user pseudonyms. There is **no row-level security** and **no automatic sharing**.
- The Teams tab shows only teams with **at least 5 distinct identified active users** (`privacy.min_team_users`). This threshold affects the display only. It is not an access control, and the data underneath stays visible to dashboard viewers.

## Prerequisites

### APIM diagnostics

Send both of these to the **same Log Analytics workspace** as resource-specific tables on the **Analytics** table plan, so they can be joined:
- the GenAI gateway log category → `ApiManagementGatewayLlmLog`
- the gateway logs → `ApiManagementGatewayLogs`

### Per-user attribution (optional, trusted only)

Turn this on only for APIs that the identity policy below covers and that you have opted in. On every opted-in API, an administrator updates the existing validated tenant JWT policy so that it:
1. takes `oid` only from the validated token;
2. uses [`set-header`](https://learn.microsoft.com/en-us/azure/api-management/set-header-policy) with `exists-action="override"` to write that value into one dedicated identity header. This always replaces any value the client sent.

A starting policy is shipped in `examples/apim-user-header-policy.xml`. Review it before use.

The identity header must never come through untrusted:
- On an opted-in API, any request without a validated user token must be rejected, or reach the backend with the header removed (`exists-action="delete"`).
- On **every other API or route** whose logs are captured, the policy must also delete this header before the backend request.

**Diagnostics allowlist**
- Add only that one header name, and only to the **backend request** header allowlist of the APIM Azure Monitor diagnostics for the opted-in APIs. The value then appears in `BackendRequestHeaders` in [`ApiManagementGatewayLogs`](https://learn.microsoft.com/en-us/azure/azure-monitor/reference/tables/apimanagementgatewaylogs).
- Do **not** add it to the frontend request allowlist. `RequestHeaders` holds the client's value from before the policy runs.
- Do **not** log `Authorization`, subscription keys, any other header, or any request or response body.

**Before you enable attribution, all of these tests must pass:**
- **Positive test:** a signed-in user's call records that user's validated `oid`.
- **Forged header, valid user:** a signed-in user sends a different value in the header. The call must record the caller's own validated `oid`, never the value they sent.
- **Forged header, no user:** an unauthenticated or non-user caller (for example, app-only) sends the header. The call must be rejected, or logged with no identity and shown as unattributed.
- **Other routes:** a call to an API that is not opted in, with the header set, must log no identity value.

**Personal data:** for opted-in users, the raw validated `oid` is stored in Log Analytics (`BackendRequestHeaders`). This is personal data, so retention and access for that workspace must follow your privacy policy. Fabric and the dashboard store only its keyed pseudonym. Prompts, completions and bodies are never logged.

### Identities and roles

These are assigned by your administrators. The installer never assigns permissions.

Each role (`fabric`, `monitor`, `graph`) under `identities` is one of these types:
- `client_secret`: an Entra service principal (`client_id`). The secret is read from an environment variable.
- `managed_identity`: only on an Azure VM or VM scale set, through the instance metadata service (IMDS). `client_id` is optional and selects a user-assigned identity.

A role can also reuse another role's identity with `"same_as": "<role>"`.

**Graph identity.** In `config.example.json`, `identities.graph` is set to `{"same_as": "monitor"}`. With that setting, Graph lookups use the monitor app and `TD_MONITOR_CLIENT_SECRET`.

We recommend a separate, least-privilege Graph app. To use one:
1. Replace that entry in `identities.graph` with `{"type": "client_secret", "client_id": "<graph app id>", "client_secret_env": "TD_GRAPH_CLIENT_SECRET"}`.
2. Set `graph.enabled` to `true`.

Graph is ignored in sample mode.

Delegated (user) sign-in is not supported.

| Role | Needs |
|---|---|
| `fabric` | The tenant setting **Service principals can use Fabric APIs** enabled for this principal; **Workspace Contributor** or higher, scoped to the dedicated workspace only. Under the [Fabric/Kusto RBAC model](https://learn.microsoft.com/en-us/kusto/access-control/role-based-access-control?view=microsoft-fabric), Contributor inherits Admin on every Eventhouse, KQL database and table in that workspace, including Table Admin for `.set-or-replace`. No separate data-plane grant is needed. |
| `monitor` | **Log Analytics Reader**, or an approved equivalent, on the Log Analytics workspace. Live only. |
| `graph` | Optional; live only. Use a **separate** app with application permission `User.Read.All` and admin consent. It looks up only the user IDs that appear in the data, with `$select=id,department`. Microsoft Teams membership is not used. |

The installer requires **Python 3.10 or later**.

## Configuration

`config.json` holds only non-secret IDs and settings. The loader rejects any secret placed in it.

| Key | Meaning |
|---|---|
| `deployment_name`, `tenant_id` | Deployment label and Entra tenant (one tenant for all identities) |
| `identities.<role>` | `type`, `client_id`, `client_secret_env` (or `same_as`) |
| `fabric.workspace_id` | Target capacity-backed workspace |
| `fabric.eventhouse_name`, `database_name`, `dashboard_name`, `dashboard_title` | Item names. Defaults: `TokenUsageEventhouse`, `TokenUsage`, `AI Token Usage`. |
| `source.log_analytics_workspace_id`, `source.apim_resource_id` | Approved source. Required for live. |
| `source.lookback_days` | Rolling window, 1–30 days. Default 14. |
| `source.user_attribution` | `enabled` (default `false`), `backend_header` (default `x-token-user-oid`), `trusted_api_ids` (the opted-in APIM API IDs; required when enabled) |
| `mappings.agent_map_csv` | CSV with columns `apim_subscription_id,agent_name` (template: `examples/agent_map.csv`) |
| `mappings.team_map_csv` | CSV with columns `user_object_id,team`. Optional; overrides Graph. (template: `examples/team_map.csv`) |
| `mappings.department_map_csv` | CSV with columns `department,team`. Optional; renames Graph departments. (template: `examples/department_map.csv`) |
| `graph.enabled`, `graph.max_users` | Department lookup. Default off, 5000 users. |
| `privacy.pseudonym_key_env`, `privacy.min_team_users` | Pseudonym key variable; Teams display threshold (minimum and default 5) |
| `load.*` | `keep_history_days` (default 180), `allow_empty_replace` (default `false`), plus row and size limits |

Mapping paths are relative to the config file.

The team map contains raw user object IDs. Keep it outside version control in a location with restricted access.

## Secrets

Credentials come from the **process environment**, a VM managed identity, or a scheduler that injects them from an **access-controlled secret store**. Never put them in `config.json`, the ZIP file, tickets, or chat. Do not use `.env` files.

| Default variable | Needed for | Override in config |
|---|---|---|
| `TD_FABRIC_CLIENT_SECRET` | `fabric` identity of type `client_secret`. Needed for sample and live. | `identities.fabric.client_secret_env` |
| `TD_MONITOR_CLIENT_SECRET` | `monitor` identity of type `client_secret`. Live only. | `identities.monitor.client_secret_env` |
| `TD_GRAPH_CLIENT_SECRET` | `graph` identity with its own `client_secret` entry. Live only, when `graph.enabled` is set. Not used while `identities.graph` is `same_as`. | `identities.graph.client_secret_env` |
| `TD_PSEUDONYM_KEY` | Keyed user pseudonyms. At least 32 bytes; create it with `genkey`. Live only; sample uses a built-in key. Keep it stable and secret. | `privacy.pseudonym_key_env` |

Set only the variables your mode needs. Set each one separately, in the current session only, so nothing lands in shell history. Skip any role that uses a managed identity or `same_as`.

**PowerShell** (one block per variable)

```powershell
$s = Read-Host "TD_FABRIC_CLIENT_SECRET" -AsSecureString
$env:TD_FABRIC_CLIENT_SECRET = [System.Net.NetworkCredential]::new("", $s).Password
Remove-Variable s
# Live only, repeat for: TD_MONITOR_CLIENT_SECRET, TD_PSEUDONYM_KEY, and TD_GRAPH_CLIENT_SECRET if a separate Graph identity is enabled
```

**Bash** (one line per variable)

```bash
read -rsp "TD_FABRIC_CLIENT_SECRET: " TD_FABRIC_CLIENT_SECRET && export TD_FABRIC_CLIENT_SECRET && echo
# Live only:
read -rsp "TD_MONITOR_CLIENT_SECRET: " TD_MONITOR_CLIENT_SECRET && export TD_MONITOR_CLIENT_SECRET && echo
read -rsp "TD_PSEUDONYM_KEY: " TD_PSEUDONYM_KEY && export TD_PSEUDONYM_KEY && echo
# Only if graph.enabled is true and identities.graph has its own client_secret entry:
read -rsp "TD_GRAPH_CLIENT_SECRET: " TD_GRAPH_CLIENT_SECRET && export TD_GRAPH_CLIENT_SECRET && echo
```

For scheduled runs, have your approved job runner inject these variables from its secret store.

## Getting started: sample first

**1. Local demo.** This step needs no network, sign-in or secrets.

```bash
python install.py demo                 # writes demo_output/ (options: --output DIR, --days 1-30)
python -m unittest discover -s tests
```

**2. Sample install in a private sandbox.**

Create `config.sandbox.json` with just these fields. Replace each placeholder
with a real, non-secret ID for the approved private, capacity-backed sandbox.

```json
{
  "deployment_name": "ai-token-usage",
  "tenant_id": "<sandbox-tenant-id>",
  "identities": {
    "fabric": {
      "type": "client_secret",
      "client_id": "<fabric-app-client-id>",
      "client_secret_env": "TD_FABRIC_CLIENT_SECRET"
    }
  },
  "fabric": {"workspace_id": "<sandbox-workspace-id>"}
}
```

Every section present is validated, even in sample mode and during an install
dry run. If you copy the full example instead, remove unused sections with
placeholders or replace those values. Never put secret values in the file.

The sample run:
- uses only the `fabric` identity;
- loads generated test data;
- disables Graph;
- uses a built-in, non-secret pseudonym key;
- appends `-sample`, `_sample` or ` (sample)` to item names;
- keeps its own state file.

Preview the plan without credentials or network access:

```bash
python install.py install --config config.sandbox.json --sample --dry-run
```

Then inject `TD_FABRIC_CLIENT_SECRET` from your approved secret store (unless
using managed identity), run the read-only checks, and install only in the
approved sandbox:

```bash
python install.py show-config --config config.sandbox.json --sample
python install.py doctor      --config config.sandbox.json --sample
python install.py install     --config config.sandbox.json --sample
```

Open the **AI Token Usage (sample)** dashboard, check all 4 tabs, and run the smoke check in [docs/OPERATIONS.md](docs/OPERATIONS.md).

**3. Live install.**

```bash
cp config.example.json config.json
```

Fill in `config.json`:
- the dedicated operations workspace;
- the source;
- the identities;
- the mappings.

The example config points `mappings.agent_map_csv` at the template `examples/agent_map.csv`. Copy the templates you need to a location with restricted access (for example `mappings/`, which git ignores), fill them in, and update `mappings.*` to point at the copies.

Create the pseudonym key once and store its output directly in your secret store. Don't write it to a file in the package.

```bash
python install.py genkey
```

Set the live secrets, then run:

```bash
python install.py show-config  --config config.json
python install.py source-query --config config.json   # review, and optionally run, in Log Analytics
python install.py doctor       --config config.json
python install.py install      --config config.json --dry-run
python install.py refresh      --config config.json --dry-run   # reads and validates the source; writes nothing
python install.py install      --config config.json
```

`install` is designed to create or update the Eventhouse, KQL database, tables and dashboard, then run a first refresh. To skip that refresh, add `--skip-refresh`. A dashboard whose definition has not changed is not rewritten. The live install has not been tested against a live tenant (see [Platform boundary](#platform-boundary)), so check the results in the workspace.

## Commands

Run `python install.py <command> --help` to see the full options for any command.

| Command | Purpose |
|---|---|
| `demo [--output DIR] [--days N]` | Offline demo with generated data. Writes local files only. |
| `genkey` | Print a new random value for `TD_PSEUDONYM_KEY` |
| `show-config --config FILE [--sample]` | Show the effective config. Secrets are never printed; only whether each variable is set. |
| `source-query --config FILE` | Print the Log Analytics KQL that a live refresh runs |
| `doctor --config FILE [--sample] [--offline]` | Read-only permission and source checks. `--offline` runs local checks only. |
| `install --config FILE [--sample] [--dry-run] [--skip-refresh] [--allow-empty]` | Create or update the Fabric items, then run the first refresh. `--dry-run` shows the plan only, with no network calls and no writes. |
| `refresh --config FILE [--sample] [--dry-run] [--allow-empty]` | Reload the rolling window. `--dry-run` reads and validates the source but writes nothing. |

**Options that go after the command name:**
- Every command accepts `--verbose`. Its output is still redacted.
- Commands that take `--config` also accept `--state-dir DIR`. The default is `.token-dashboard-state/` next to the config file.

For example:

```bash
python install.py refresh --config config.json --state-dir /secure/state --verbose
```

The state file is `<deployment_name>.json`. A sample run uses `<deployment_name>-sample.json`.

| Exit code | Meaning |
|---|---|
| `0` | Success |
| `1` | Failure |
| `2` | Configuration or usage error |

`--allow-empty` overrides the protection that keeps the previous snapshot. Use it only when you have confirmed that the source really is empty.

## Data model and refresh

| Table | Contents |
|---|---|
| `TokenUsageDaily` | `Day`, `Agent`, `UserKey`, `Team`, `PromptTokens`, `CompletionTokens`, `TotalTokens`, `Requests` |
| `TokenUsageDaily_Staging` | Same schema. Emptied after each load. |
| `TokenUsageLoadLog` | One row per run: time, mode, window, rows, total tokens, status, notes |

Values used when an item can't be matched:

| Column | Value | Meaning |
|---|---|---|
| `Agent` | `Unmapped agent` | The APIM subscription ID is not in the agent map |
| `Team` | `Unmapped team` | No team from the local map or Graph |
| `UserKey` | empty string | No trusted identity |

Otherwise, `UserKey` is a 32-character lowercase-hex keyed hash (HMAC).

How a refresh runs:
1. It stages the kept history (`load.keep_history_days`) together with a new rolling window (`source.lookback_days`) from the configured APIM resource only.
2. It checks the staged totals.
3. It runs `.set-or-replace` into `TokenUsageDaily` and checks the result again.

Partial, invalid or failed source reads always block replacement. Empty reads
also block it by default; use `--allow-empty` or `load.allow_empty_replace` only
for an approved, confirmed-empty source. A failure during replacement or final
verification requires the [recovery procedure](docs/OPERATIONS.md#snapshot-recovery);
there is no automatic rollback.

No schedule is created automatically. Run `refresh` from an approved job runner, and make sure two runs never overlap.

To review the exact KQL that a refresh runs, use `python install.py source-query --config config.json`.

## Platform boundary

This package has **not** been tested against a live tenant deployment. Check it first with sample data in a private sandbox. Then check a live install yourself, using the smoke check, before anyone relies on it.

It does not deploy:
- Power BI Org App items
- CI/CD tasks
- role assignments
- APIM policy changes
- diagnostic settings or header allowlists
- refresh schedules
- dashboard sharing

See [docs/OPERATIONS.md](docs/OPERATIONS.md) for the first smoke check and for running the package day to day.

## References

- [APIM set-header policy](https://learn.microsoft.com/en-us/azure/api-management/set-header-policy)
- [Kusto RBAC in Fabric](https://learn.microsoft.com/en-us/kusto/access-control/role-based-access-control?view=microsoft-fabric)
- [APIM LLM logs](https://learn.microsoft.com/en-us/azure/api-management/api-management-howto-llm-logs)
- [ApiManagementGatewayLogs table](https://learn.microsoft.com/en-us/azure/azure-monitor/reference/tables/apimanagementgatewaylogs)
- [Log Analytics query API access](https://learn.microsoft.com/en-us/azure/azure-monitor/logs/api/access-api)
- [Graph: Get user](https://learn.microsoft.com/en-us/graph/api/user-get?view=graph-rest-1.0)
- [Fabric API identity support](https://learn.microsoft.com/en-us/rest/api/fabric/articles/identity-support)
- [Fabric workspace roles](https://learn.microsoft.com/en-us/fabric/fundamentals/roles-workspaces)
- [Kusto ingest from query (`.set-or-replace`)](https://learn.microsoft.com/en-us/kusto/management/data-ingestion/ingest-from-query?view=microsoft-fabric)
