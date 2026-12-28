# Philippines BIR EIS E-Invoicing for Odoo 20 (`ph_eis`)

> **Important Notice:** This add-on is software licensed to an individual Philippine taxpayer for deployment on the taxpayer's own infrastructure. It is **not** a BIR-accredited third-party service provider platform, nor is it "BIR approved" or "BIR certified". Each taxpayer must independently obtain their own Permit to Issue (PTI), complete BIR EIS Sandbox Certification, and obtain a Permit to Transmit (PTT) from the Bureau of Internal Revenue.

## Overview

`ph_eis` (with its automatic companion glue module `ph_eis_discount`) enables a Philippine business running **Odoo 20.0 (Community or Enterprise, Python 3.12+)** to:

1. Convert posted customer invoices and credit notes into BIR **Annex B (CAS v2.2)** JSON, automatically splitting mixed-tax invoices by transaction classification (`01` VATable, `02` Zero-Rated, `03` VAT-Exempt, `04` Local Sales of RBEs) with centavo-exact reconciliation.
2. Validate, sign (RS256 JWS), and store immutable e-invoice documents on the taxpayer's own Odoo server.
3. Deliver e-invoices electronically to buyers (PDF + signed UTF-8 `.json` attachment) via Odoo's **Send & Print** flow.
4. Execute the BIR EIS Sandbox Certification test suite (5-step polling or 7-step with callback) and export a sanitized evidence `.zip` folder.
5. Queue, transmit, poll, and reconcile live e-invoices directly with the BIR EIS API once PTT approval is granted.

## Architecture & RMC 110-2026 Compliance Model

- **Direct taxpayer-to-BIR connection only:** No vendor cloud, middleware, shared gateway, proxy, relay, central storage, or telemetry.
- **One legal entity (one 9-digit TIN) per database:** Head office and registered branches sharing the same 9-digit TIN are supported; activating a second 9-digit TIN in the same database is blocked.
- **Zero external Python dependencies:** Uses only `requests` and `cryptography` (already bundled with Odoo 20).

## Installation

> **Do NOT use "Apps → Import Module":** Odoo's Import Module UI only supports data-only (XML/CSV) modules and ignores Python files. `ph_eis` requires **self-hosted Odoo 20 (Community or Enterprise)** or **Odoo.sh**.

1. Copy `ph_eis/` and `ph_eis_discount/` into your Odoo 20 custom addons path (`addons_path` in `odoo.conf`) and restart Odoo.
2. Ensure Odoo's official `account` and `l10n_ph` modules are installed.
3. Update the Apps list and install **`ph_eis`**.
   - If `l10n_ph_invoice` is installed, **`ph_eis_discount`** installs automatically to map Senior Citizen (`sc`) and PWD (`pwd`) line discounts to BIR document-level `Discount.ScAmt` / `Discount.PwdAmt`.

## Fixed Public IP & Network Requirements

The BIR EIS API whitelists outbound source IP addresses:

- Your Odoo server must route outbound HTTPS (`TCP 443`) traffic to the BIR EIS host (`https://eis-cert.bir.gov.ph` for sandbox; BIR-supplied host for production) through a **fixed (static) public IP address** registered in the BIR EIS Certification Portal.
- Synchronize your server clock via **NTP** (BIR rejects requests with >10 minutes clock skew from `Asia/Manila` time with `E05`).
- Keep TLS certificate verification enabled at all times (enforced in code).

## Operating Modes

Configure per company in **Accounting → Configuration → Settings → BIR EIS**:

| Mode | Behavior |
|---|---|
| `disabled` | Default after install. No EIS processing occurs. |
| `generate` | Validates, builds, signs, and stores JSON; delivers to buyers; never contacts BIR. |
| `sandbox` | Connects to BIR Sandbox (`https://eis-cert.bir.gov.ph`). Watermarks PDFs **"TEST – NOT A VALID INVOICE"**. |
| `production` | Sends live e-invoices. Locked behind EIS Administrator permissions, PTI, EIS Cert, PTT, production host, credentials, passing connection test, and explicit confirmation checkbox. |

## Related Documentation

- [USER_GUIDE.md](USER_GUIDE.md) — Daily operations for accounting staff.
- [ADMIN_GUIDE.md](ADMIN_GUIDE.md) — Secret management, key rotation, backups, callbacks, and neutralization.
- [CERTIFICATION_CHECKLIST.md](CERTIFICATION_CHECKLIST.md) — End-to-end BIR portal & sandbox certification steps.
- [SECURITY.md](SECURITY.md) — Threat model, controls, and BIR protocol security notes.
- [OPEN_QUESTIONS.md](OPEN_QUESTIONS.md) — Unresolved BIR specification items and configurable defaults.
- [CHANGELOG.md](CHANGELOG.md) — Release history.

## License

`OPL-1` (Odoo Proprietary License v1.0).
