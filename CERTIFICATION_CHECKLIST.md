# BIR EIS Certification & Go-Live Checklist

Use this checklist to track your taxpayer organization from initial BIR registration through Sandbox Certification and Production Permit to Transmit (PTT).

> **Note:** Deadlines and BIR circulars can change. Always confirm current filing dates with your RDO / Large Taxpayers Service and the official BIR EIS portal.

---

## Phase A: Pre-Certification & Portal Registration

- [ ] **1. Verify Company Tax Profile:** Confirm your 9-digit TIN, 5-digit branch code (`00000` for Head Office), RDO code, Registered Name, and Trade Name in **Settings → Companies** against BIR Form 2303.
- [ ] **2. Obtain Permit to Issue (PTI) (RMC 98-2026):** Record your PTI Number and PTI Approval Date in **Accounting → Settings → BIR EIS**. (Note: EIS Certification is due within 6 months of PTI approval.)
- [ ] **3. Configure Tax Group & Charge Mappings:** Map every sales tax group in **Accounting → Configuration → BIR EIS → Tax Group Mappings** (`01`, `02`, `03`, `04`) and map any service/non-taxable charge products.
- [ ] **4. Register on BIR EIS Certification Portal:** Obtain your **Sandbox EIS Cert Number (8 chars)**, **Application ID**, **Application Secret Key**, and **Portal User ID / Password**.
- [ ] **5. Generate & Register Signing Key-Pair:** Generate a 2048-bit RSA key-pair, upload the public key to the BIR portal, and record the BIR-issued **Key-Pair ID (`kid`)**.
- [ ] **6. Whitelist Fixed Public IP:** Register your Odoo server's static outbound public IP in the BIR portal and check **Fixed Public IP Whitelisted with BIR** in Odoo.
- [ ] **7. Configure Server Secrets:** Load Sandbox password, Application Secret Key, and RSA Private Key via server environment variables or `odoo.conf` (see `ADMIN_GUIDE.md`).

---

## Phase B: Sandbox Certification Testing

- [ ] **8. Set Operating Mode to `Sandbox`:** Confirm PDFs show the `"TEST – NOT A VALID INVOICE"` watermark.
- [ ] **9. Run Connection Test:** Click **Test BIR Connection** in the Dashboard or Sandbox Certification Runner and verify `Authentication` succeeds.
- [ ] **10. Execute Sandbox Certification Runner:** Open **Accounting → Configuration → BIR EIS → Sandbox Certification Runner** (EIS Administrator):
  - Standard polling integration: run the **5-step suite**.
  - If using push callbacks: enable the callback endpoint and run the **7-step suite**.
- [ ] **11. Download Evidence Folder:** Click **Download Evidence Folder (.zip)** and verify it contains `00_summary_report.txt`, `01_step_results.csv`, `payloads/*.json`, and `jws/*.jws` with all steps **PASSED**.
- [ ] **12. Submit for BIR Evaluation:** Submit the certification test results in the BIR EIS Certification Portal and await your **Production EIS Cert Number** and **EIS Certification Date**.

---

## Phase C: Permit to Transmit (PTT) & Production Activation

- [ ] **13. Obtain PTT & Production Host:** Once BIR directs sales reporting and issues your **Permit to Transmit (PTT)**, record the PTT Number, PTT Date, Production EIS Cert Number, Production API Host, Production Application ID, Portal User ID, and Production Key-Pair ID.
- [ ] **14. Configure Production Secrets:** Load Production credentials into server environment variables / `odoo.conf` (separate from Sandbox).
- [ ] **15. Run Production Connection Test:** Verify authentication succeeds against the Production host.
- [ ] **16. Enable Production Mode:** As an **EIS Administrator**, check **Confirm Live Production Transmission**, switch Operating Mode to `Production`, and save. Odoo logs who enabled Production and when.
- [ ] **17. Verify First Live Reconciliation:** After your first production day, run **Reconciliation Report** and confirm all posted invoices match accepted BIR EIS documents.
