# Fabric Token Dashboard installation manual

**Preview status:** The installer passed 89 tests from a clean extraction, generated the offline demo, and completed a credential-free sample dry run. Live Fabric item creation, tile rendering and permissions are not yet verified. Start with a private sandbox.

## 1. Download and verify

1. Open the [public preview release](https://github.com/zangkasi55/Fabric-Token-Dashboard/releases/tag/v0.1.0-preview) and download `Fabric-Token-Dashboard-Installer-Hardened.zip`. A GitHub account is not required to download it. Installing into Fabric still requires authorized workspace access.
2. Compare the SHA-256 with the release notes before extracting. On Windows PowerShell:

   ```powershell
   $zip = Join-Path $HOME 'Downloads\Fabric-Token-Dashboard-Installer-Hardened.zip'
   $expected = 'f743e2ecc150aaec092fda77cc7aa32c5cb1c75aa810d30b3e9d5df923330c45'
   if ((Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash -ne $expected) {
       throw 'Installer checksum mismatch. Do not extract.'
   }
   $destination = Join-Path $env:LOCALAPPDATA 'FabricTokenDashboard\preview-0.1.0'
   if (Test-Path -LiteralPath $destination) { throw 'Choose a new extraction folder.' }
   Expand-Archive -LiteralPath $zip -DestinationPath $destination
   Set-Location (Join-Path $destination 'Fabric-Token-Dashboard-Installer')
   python --version
   ```

   For later releases, use that release's own checksum. Keep local state on a restricted, non-synced runner directory.
3. Use Python **3.10 or newer**. No third-party Python dependencies are required.

## 2. Run the offline demo

```powershell
python install.py demo
python -m unittest discover -s tests
```

The demo writes `demo_output` with a synthetic CSV, KQL snapshot commands, `RealTimeDashboard.json` and a summary. It does not connect to or create items in Fabric. Its generated definition is not proof of successful browser rendering.

See the [frozen sample dashboard and downloadable files](SAMPLE_DASHBOARD.md) for a no-install walkthrough.

## 3. Validate a synthetic sandbox (G1)

Ask the workspace owner for a **private, capacity-backed Fabric workspace**, separate from live. Have the administrator enable **Service principals can use Fabric APIs** for the authorized identity and grant Contributor or higher on the target workspace only. `doctor` probes authorized read access and capacity; it does not prove write access. Use a service principal with secret injection from your approved secret store, or the supported Azure VM/VMSS managed identity path documented in the [README](../README.md#identities-and-roles).

Create `config.sandbox.json` beside `install.py`:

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
  "fabric": {
    "workspace_id": "<sandbox-workspace-id>"
  }
}
```

Replace all three ID placeholders. Do not copy the full example unchanged: every section present is validated, including unused sections in sample mode. Store only non-secret settings in JSON. Then run these steps in order; stop on any failure:

```powershell
# No network, writes or credentials needed:
python install.py install --config config.sandbox.json --sample --dry-run

# After approved credential injection into the process environment:
python install.py doctor --config config.sandbox.json --sample

# Only after doctor succeeds and the workspace owner approves writes:
python install.py install --config config.sandbox.json --sample
```

The installer creates a sample Eventhouse, KQL database and Real-Time Dashboard plus three tables, then loads synthetic data. It does **not** create the workspace, grant permissions, share items, configure APIM diagnostics, or schedule jobs. The sample state file is `.token-dashboard-state/ai-token-usage-sample.json` beside the config by default. Sample suffixes do not isolate access within a shared workspace.

Open **AI Token Usage (sample)**. Verify all four pages and the time selector, the UTC freshness card, and reconciled totals using the [smoke check](OPERATIONS.md#first-smoke-check). Inspect all three tables for prohibited data. Have a separate account without workspace access confirm it cannot open either the dashboard or the KQL database. Re-run using the same UTC window and verify totals and no duplicates. Capture evidence before promoting; G1 has not been performed for the preview.

## 4. Prepare and validate a live pilot (G2–G3)

1. Use a **different restricted workspace** and `config.json`. Start from `config.example.json`; fill in the intended Fabric workspace, APIM resource and Log Analytics workspace IDs. The platform owner must configure both resource-specific tables, `ApiManagementGatewayLlmLog` and `ApiManagementGatewayLogs`, in the same Log Analytics workspace on the Analytics plan. The monitor identity needs Log Analytics Reader or equivalent. Review the example agent map and replace it with approved labels if needed.
2. Leave `source.user_attribution.enabled` and `graph.enabled` **false** until separately approved (G4). Keep credentials and the required live pseudonym key in the approved secret store. The README describes supported identity settings and `genkey`; never paste secrets into configuration, logs, issues or chat.
3. Review the plan and source query, then validate the source without writes:

   ```powershell
   python install.py show-config --config config.json
   python install.py install --config config.json --dry-run
   python install.py source-query --config config.json
   python install.py doctor --config config.json
   python install.py refresh --config config.json --dry-run
   ```

4. Only after approval and successful checks, run `python install.py install --config config.json`. If using `--state-dir`, pass the same persistent path on subsequent install and refresh runs.
5. Reconcile tokens and model requests with Log Analytics over the exact recorded UTC window. Compare Overview with the serving table for the same **closed UTC days**, not all retained history. Review attribution coverage, baseline the unknown categories, and recheck privacy and access. Only then arrange a single-instance external runner with alerts for exit code `1` (failure) or `2` (configuration). Use the [recovery runbook](OPERATIONS.md#snapshot-recovery) if replacement or verification cannot be confirmed.

## คู่มือย่อภาษาไทย

ดาวน์โหลด ZIP จาก GitHub ได้โดยไม่ต้องลงชื่อเข้าใช้ ตรวจ SHA-256 แล้วแตกไฟล์ลงโฟลเดอร์ใหม่
ใช้ Python 3.10 ขึ้นไปและรัน `python install.py demo` เพื่อทดลองแบบออฟไลน์
สำหรับการติดตั้งจริงของชุดข้อมูลสมมติ ให้ใช้ workspace ทดสอบส่วนตัวที่มี Fabric capacity
สร้าง `config.sandbox.json` แยกจากข้อมูลจริง รัน `install --sample --dry-run`
แล้วให้ผู้ดูแลตั้งค่า credential ผ่าน secret store และรัน `doctor --sample` ก่อนติดตั้ง
ตรวจทั้งสี่หน้า ยอดตามช่วง UTC และสิทธิ์เข้าถึงก่อนพิจารณาใช้ข้อมูลจริง
อย่าเปิด Graph หรือการระบุผู้ใช้จนกว่าจะผ่านการอนุมัติแยกต่างหาก
