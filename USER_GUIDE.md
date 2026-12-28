# BIR EIS User Guide (Accounting Staff)

This guide covers daily operations in Odoo 20 with the `ph_eis` module.

---

## 1. Checking Your EIS Dashboard

Go to **Accounting → Configuration → BIR EIS → Dashboard & Setup Checklist**.

- Review the counters for **Pending / In Progress**, **Accepted by BIR**, **Rejected / Error**, and **Overdue (Past SLA)**.
- Check the **RMC 98-2026 EIS Certification Countdown** (6 months from your Permit to Issue date).
- Confirm all green checks on the Setup Checklist before issuing official e-invoices.

> `[Screenshot placeholder: BIR EIS Dashboard & Setup Checklist]`

---

## 2. Issuing a Regular E-Invoice

1. Create and **Post** a Customer Invoice as usual in Odoo.
   - Make sure every product line has a Philippine tax whose Tax Group is mapped (VATable, Zero-Rated, VAT-Exempt, or RBE Local Sales).
   - If the buyer is a Philippine company without a TIN, enter their 9-digit TIN on the Contact record (or, if genuinely unregistered, check **Confirm Unregistered PH Company Buyer** on the invoice's **BIR EIS** tab to use `000000000`).
2. Open the **BIR EIS** tab on the posted invoice:
   - Click **Preview JSON** to inspect the exact Annex B payload before signing.
   - Click **Validate** or **Generate & Sign** to sign the e-invoice (`generate` mode).
   - Click **Send to BIR (Queue)** (or use **Send & Print** with **BIR EIS E-Invoice** checked) to enqueue the invoice for scheduled transmission (`sandbox` or `production` mode).
3. Click **Send & Print** to email the PDF and signed `.json` file to the buyer, or print a physical copy if the buyer requests one.

> `[Screenshot placeholder: Invoice Form — BIR EIS Tab and Send & Print Dialog]`

### Mixed-Tax Invoices

If one invoice contains both VATable and VAT-Exempt (or Zero-Rated) items, `ph_eis` automatically generates **one EIS document per tax class** sharing the same `CompInvoiceId` with distinct `EisUniqueId` values. Their totals always reconcile to the Odoo invoice to the centavo.

---

## 3. Correcting a Signed E-Invoice (Credit Notes)

Once an e-invoice is signed, Odoo blocks **Reset to Draft**, **Cancel**, and **Delete** on that invoice.

1. Open the posted invoice and click **Credit Note** (Reverse).
2. Select the required **BIR EIS Correction Code**:
   - `01` — Error
   - `02` — Duplication
   - `03` — Addition / Reduction
   - `04` — Cancellation
   - `05` — Return
   - `09` — Others
3. Enter optional **BIR EIS Correction Remarks (`Rmk1`)** (max 500 characters).
4. Post the Credit Note and validate/queue it. `ph_eis` automatically links `PrevUniqueId` to the original document of the matching tax class.

> `[Screenshot placeholder: Credit Note Reversal Wizard with BIR EIS Correction Code]`

---

## 4. Handling BIR Rejections

If BIR rejects a document (status **Rejected**):

1. Open the invoice's **BIR EIS** tab and read the plain-English **BIR Result Message** (for example, `ERR001` TIN issue or `SYN004` schema issue).
2. Fix the underlying data (e.g., partner/company details or tax mapping) or create a replacement document with a new `EisUniqueId`. The rejected document stays preserved in history and links to its replacement.

---

## 5. Downtime Recovery (Manual Invoices)

If Odoo or your network was down and you issued BIR-authorized manual invoices:

1. Enter and post the corresponding invoices in Odoo.
2. Go to **Accounting → Configuration → BIR EIS → Downtime Recovery** (requires **EIS Manager** role).
3. Either add lines manually or upload a CSV with columns `invoice_name,manual_invoice_no` and click **Load CSV Rows**.
4. Click **Apply Downtime Numbers**. Duplicate manual numbers are blocked automatically.

> `[Screenshot placeholder: Downtime Recovery Wizard]`

---

## 6. Reconciliation & Data Export

- **Reconciliation Report:** Go to **Accounting → Configuration → BIR EIS → Reconciliation Report**, choose a date range, and click **Run Reconciliation** to spot missing, rejected, or mismatched invoices. Click **Export CSV** for audit workpapers.
- **Full Data Export (EIS Manager):** Go to **Export EIS Records (JSON/CSV)** to download a `.zip` archive containing all `.json` payloads, `.jws` signatures, and a `manifest.csv` with SHA-256 hashes.
