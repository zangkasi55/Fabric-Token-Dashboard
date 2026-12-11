# Fabric Token Dashboard sample

Explore the four pages of the native Fabric Real-Time Dashboard with a fixed synthetic dataset. The tables below are an **offline preview calculated from the sample CSV**, not screenshots or results from a running Fabric workspace.

- [Download the native dashboard definition (JSON)](sample/RealTimeDashboard.json)
- [Download the synthetic token-usage data (CSV)](sample/TokenUsageDaily.csv)

The dataset contains 267 rows from **December 2–8, 2026 (UTC)**, including a smaller, simulated partial day on December 8. The walkthrough below uses only the **six closed days**: December 2 at 00:00 UTC to December 8 at 00:00 UTC, end exclusive. Expect **December 8** on the dashboard's *Latest data day (UTC)* card if all sample rows are loaded: that card reports the latest loaded day regardless of the selected range.

## 1. Overview

| Metric | Closed-day sample |
|---|---:|
| Total tokens | 2,032,676 |
| Input tokens | 1,485,023 |
| Output tokens | 547,653 |
| Model requests | 1,186 |
| Active identified users | 44 |

**Daily total tokens (UTC)** — each `#` represents approximately 25,000 tokens.

```text
Dec 02  #################       418,185
Dec 03  #####################   530,221
Dec 04  ##################      443,749
Dec 05  ####                     99,552
Dec 06  ###                      81,753
Dec 07  ##################      459,216
```

## 2. Agents

| Agent | Total tokens | Model requests |
|---|---:|---:|
| IT Helpdesk Bot | 757,880 | 414 |
| Sales Copilot | 479,330 | 269 |
| Finance Analyst | 411,943 | 242 |
| HR Assistant | 230,821 | 144 |
| Legal Reviewer | 105,328 | 78 |
| Unmapped agent | 47,374 | 39 |

## 3. Teams

| Team visible at the default threshold | Active identified users | Total tokens |
|---|---:|---:|
| Sales | 12 | 577,836 |
| IT Operations | 10 | 465,105 |
| Human Resources | 8 | 337,533 |
| Finance | 7 | 258,747 |

The Legal and Unmapped team groups fall below the default threshold of five active identified users in this range. Their usage still counts in Overview. The threshold only changes the Teams page display; it is not access control.

## 4. Users (admin only)

The sample has **44 active fictional users** and **249,007 tokens without a user key** in the selected range. A few example rows, in key order:

| Synthetic user key | Total tokens | Model requests |
|---|---:|---:|
| `07832a467ac062ce26d33032f24400df` | 22,563 | 11 |
| `0d8ae2097862179f714005295765ca11` | 69,894 | 36 |
| `0f06ad0fc5b6cee23802a755c6f19978` | 20,271 | 11 |

These keys are generated from fictitious identities. In a live installation, the Users page is not separately permissioned; restrict access to the entire dashboard and workspace.

## Reproduce or try in Fabric

Run this from the repository root to regenerate the fixed sample locally with the existing offline pipeline:

```powershell
@'
import datetime as dt
from token_dashboard.demo import run_demo
from token_dashboard.redact import Log

run_demo("demo_output", 7, Log(), now=dt.datetime(2026, 12, 8, 12, tzinfo=dt.timezone.utc))
'@ | python -
```

The JSON uses **placeholder** Fabric connections and does not embed the CSV. To render a sample in Fabric, use the [sandbox installation steps](INSTALLATION.md#3-validate-a-synthetic-sandbox-g1): the installer binds the real sandbox Eventhouse and generates fresh sample data, so its totals can differ from this frozen example. For manual use of the JSON, see [the target-specific export procedure](DASHBOARD.md#importing-a-rendered-file-optional). Do not replace an existing production dashboard with the offline sample.

**สรุปภาษาไทย:** ตัวอย่างนี้ใช้ข้อมูลสมมติและแสดงผลคำนวณแบบออฟไลน์ ไม่ใช่ภาพจาก Fabric จริง ดาวน์โหลด JSON และ CSV ได้จากด้านบน หากต้องการทดลองใน Fabric ให้ติดตั้งโหมด `--sample` ใน workspace ทดสอบส่วนตัว
