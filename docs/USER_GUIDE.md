# Fabric Token Dashboard user manual

For authorized operations staff reviewing model-token usage through one Azure API Management (APIM) gateway. This is a native **Fabric Real-Time Dashboard**, not a Power BI report or Org App.

Try the [four-page sample walkthrough](SAMPLE_DASHBOARD.md) with fictional data before opening a workspace.

## Open the dashboard

1. Sign in to [Microsoft Fabric](https://app.fabric.microsoft.com/) with your approved work account.
2. Open the workspace your dashboard owner assigned. In the private sandbox, open **AI Token Usage (sample)**. In live, open **AI Token Usage** or the name your owner configured.
3. Check that you are in the intended workspace before interpreting any totals. The sample contains synthetic data. If you cannot open the dashboard, contact its owner rather than asking someone to send you an export.

## Read the four pages

| Page | What to do |
|---|---|
| **Overview** | Select the time range. Read total, input and output tokens separately from model requests. Check **Latest data day (UTC)** and the coverage table before reporting a trend. |
| **Agents** | Investigate high volume or a change in average tokens per request. Check the detail table for `Unmapped agent`. An agent is mapped from an APIM subscription ID, not identified by a model or by an Azure subscription. Trend charts group smaller categories into **Other agents**; check table totals for reconciliation. |
| **Teams** | Compare only teams visible for the chosen range. By default, a team needs at least five distinct active identified users in that range. A team that disappears after a filter change may be below the threshold; that does not mean zero activity. |
| **Users (admin only)** | Use pseudonymous keys only for approved operational investigations. Check **Tokens without a user key** before interpreting user coverage. Do not re-identify users, rank employees, or use this dashboard for performance assessments. |

## Interpret totals and gaps

- Select a custom UTC range from midnight to midnight for comparisons. For example, `Dec 1 00:00 UTC` to `Dec 8 00:00 UTC` includes Dec 1–7. Relative ranges can count an overlapping UTC day and may include today's partial data. Check **UTC days counted** on Overview.
- **Latest data day** is the latest UTC day with usage loaded, not the job run time. If data is old, ask the operator to check the most recent runner result; changing the time range does not start an ingestion job.
- **Total tokens** uses the positive logged total where available, otherwise input plus output. **Model requests** counts model calls, not unique conversations or users. Streaming records for the same call are reduced to per-call maxima.
- `Unmapped agent`, `Unmapped team` and empty user keys mean attribution is missing, not that usage did not occur. Calls without correlation IDs are excluded; a missing request ID can reduce the count. Off-gateway calls are outside scope.
- Named live teams and pseudonymous users may be absent because attribution is off by default. The Teams display threshold is **not** an access control, and the Users page label is **not** a permission boundary. Anyone allowed to open the dashboard can navigate to every page.
- The dashboard does not show prices, spend, Copilot credits, or Microsoft 365 Copilot usage.

## Report an issue

Send the dashboard owner the page and tile names, selected UTC range, latest data day and a sanitized error description. Do not send raw identifiers, prompts, credentials or private exports. Operators can follow the [operations runbook](OPERATIONS.md); technical tile details are in [Dashboard](DASHBOARD.md).

## สรุปสำหรับผู้ใช้

เปิดแดชบอร์ดใน Microsoft Fabric จาก workspace ที่ได้รับอนุญาต แล้วเลือกช่วงเวลา UTC
ตรวจ **Latest data day (UTC)** ก่อนอ่านยอดและหลีกเลี่ยงการเทียบวันปัจจุบันที่ยังไม่ครบวัน
ข้อมูลใน **AI Token Usage (sample)** เป็นข้อมูลสมมติ ส่วน `Unmapped` หมายถึงระบุที่มาไม่ได้ ไม่ใช่ยอดศูนย์
หน้าทีมอาจไม่แสดงกลุ่มที่ต่ำกว่าเกณฑ์ และหน้า Users ใช้คีย์นามแฝงเท่านั้น
ห้ามใช้ข้อมูลเพื่อจัดอันดับพนักงานหรือแชร์กับผู้ที่ไม่ได้รับอนุญาต
