# Part of ph_eis. See LICENSE file for full copyright and licensing details.
"""Plain-English mapping for every BIR EIS API error code (Guide v2.3 §§ 7.1.3.3 & 7.3.3.7)."""

from __future__ import annotations

# API / Header / Body / Data / Server errors (Guide § 7.1.3.3)
API_ERROR_CATALOG: dict[str, tuple[str, str]] = {
    "E01": (
        "Invalid EIS Cert Number (accreditationId).",
        "Verify the 8-character EIS Cert Number in Accounting > Settings > BIR EIS against your BIR EIS Certification Portal.",
    ),
    "E02": (
        "Invalid Application ID.",
        "Check that the Application ID matches the EIS Cert Number in the BIR EIS Certification Portal.",
    ),
    "E03": (
        "Expired or invalid authentication token.",
        "The system will automatically refresh the session token once and retry.",
    ),
    "E04": (
        "Invalid HMAC signature.",
        "Verify the Application Secret Key (for login) or refresh the session token, and confirm the API path configuration.",
    ),
    "E05": (
        "Invalid request datetime.",
        "Ensure your Odoo server clock is synced via NTP (must be within 10 minutes of BIR server time in Asia/Manila).",
    ),
    "E06": (
        "Expired EIS signing key-pair.",
        "Generate a new Digital Signing Key-pair in the BIR EIS Certification Portal and update your private key and Key-Pair ID.",
    ),
    "E07": (
        "Non-whitelisted IP address.",
        "Add your Odoo server's fixed public IP address to the IP Whitelisting PTT list in the BIR EIS Certification Portal.",
    ),
    "E08": (
        "Sandbox EIS Cert Number is locked.",
        "Your application is under BIR approval or already certified/PTT-approved; sandbox testing is no longer available.",
    ),
    "E11": (
        "Invalid request body JSON.",
        "Check the submission payload formatting and contact support if the issue persists.",
    ),
    "E12": (
        "Invalid EIS Key-Pair ID (kid).",
        "Verify the Key-Pair ID in Accounting > Settings > BIR EIS matches the active key in the BIR portal.",
    ),
    "E13": (
        "Expired EIS Key-Pair ID.",
        "Generate a new Digital Signing Key-pair in the BIR portal and update Odoo's key configuration.",
    ),
    "E14": (
        "Duplicate Submit ID.",
        "This batch was already received by BIR. Query the result using the existing Submit ID instead of resending.",
    ),
    "E15": (
        "Invalid or expired Submit ID.",
        "The Submit ID does not exist or has expired on BIR servers. Verify the submission history.",
    ),
    "E16": (
        "Result document does not exist yet.",
        "BIR has not generated a processing result for this Submit ID yet. Poll again shortly.",
    ),
    "E17": (
        "Callback URL is missing.",
        "Configure the Callback Service Endpoint in the BIR EIS Certification Portal if using push callbacks.",
    ),
    "E18": (
        "Invalid response body sent by taxpayer system.",
        "Check the callback endpoint response structure against Guide § 7.4.3.",
    ),
    "E19": (
        "Too frequent sandbox requests (rate limit).",
        "BIR Sandbox allows at most one API call every 10 seconds. Wait 10 seconds before retrying.",
    ),
    "E21": (
        "BIR could not decrypt the 'data' field.",
        "Verify the BIR EIS Public Key (for login) or refresh your session key (for invoice submission).",
    ),
    "E22": (
        "Invalid JSON inside the decrypted 'data' field.",
        "Check your credentials and invoice JSON formatting.",
    ),
    "E23": (
        "Invalid BIR Portal User ID or Password.",
        "Verify your EIS Certification Portal User ID and Password in your server secrets configuration.",
    ),
    "E24": (
        "Invalid temporary authKey format.",
        "Retry authentication; the 32-character authKey will be regenerated automatically.",
    ),
    "E31": (
        "Invalid callback response body.",
        "Ensure the Odoo callback controller returns the expected JSON acknowledgment.",
    ),
    "E99": (
        "BIR EIS internal server error.",
        "Temporary BIR server issue. The system will automatically retry with exponential backoff.",
    ),
}

# Batch Fail Reason Codes (Guide § 7.3.3.7.2)
FAIL_REASON_CATALOG: dict[str, tuple[str, str]] = {
    "FRS001": (
        "Submit ID does not exist on BIR EIS.",
        "Confirm whether the batch was successfully submitted; if not received, create a new submission.",
    ),
    "FRS002": (
        "BIR failed to decrypt the submitted invoice batch.",
        "Refresh the session token and re-submit the documents in a new batch.",
    ),
}

# Per-document Processing Result Codes (Guide § 7.3.3.7.3)
RESULT_STATUS_CATALOG: dict[str, tuple[str, str]] = {
    "SUC001": (
        "Accepted by BIR EIS.",
        "No further action required.",
    ),
    "SYN002": (
        "Invalid JWS digital signature.",
        "Verify that your signing private key and Key-Pair ID (kid) match the public key registered in the BIR portal, then regenerate and re-sign.",
    ),
    "SYN003": (
        "Duplicate EisUniqueId.",
        "This EIS Unique ID is already registered with BIR. Do not resend; check your existing accepted documents.",
    ),
    "SYN004": (
        "Invalid e-invoice JSON schema.",
        "Check required fields, data types, string lengths, and number formats against Annex B, fix the invoice, and issue a replacement document.",
    ),
    "ERR001": (
        "The BIR does not recognize your Seller TIN.",
        "Check your company's 9-digit TIN in Settings > Companies against your BIR Form 2303.",
    ),
    "ERR002": (
        "Issuance date error.",
        "Ensure IssueDtm is a valid YYYYMMDD date, is not in the future relative to transmission time, and matches the first 8 digits of EisUniqueId.",
    ),
    "ERR003": (
        "Transmission datetime error.",
        "Check server clock synchronization (Asia/Manila) and retry.",
    ),
    "ERR004": (
        "Total Sales Amount / VAT Amount error.",
        "Ensure Total Net Sales After Discount and VAT Amount have the same sign, and that VAT Amount is 0.00 for Exempt (03) or Zero-Rated (02) sales.",
    ),
    "ERR005": (
        "Classification code error.",
        "Check DocType, TransClass, SellerInfo.Type, and CorrectionCd values against Annex B.",
    ),
    "ERR006": (
        "EIS Cert Number mismatch in EisUniqueId.",
        "Ensure digits 9–16 of EisUniqueId match your company's active EIS Cert Number.",
    ),
    "ERR007": (
        "PrevUniqueId error.",
        "Verify that PrevUniqueId belongs to a previously accepted e-invoice of your company (and is blank for non-correction invoices).",
    ),
    "ERR011": (
        "Invalid Document Type (DocType).",
        "Use only '01' (Invoice) or '03' (Credit Memo / Credit Note). Never send '02'.",
    ),
    "ERR012": (
        "Invalid Seller Type.",
        "Verify Seller Type in Accounting > Settings > BIR EIS (0 = VAT, 1 = Non-VAT, 2 = RBE) against BIR registration.",
    ),
    "ERR013": (
        "Local Sales of RBEs (Class 04) not permitted for non-RBE seller.",
        "Only Registered Business Enterprises (Seller Type 2) may use TransClass '04'. Update your tax mapping or Seller Type.",
    ),
    "ERR014": (
        "Invalid Transaction Classification (TransClass).",
        "Check Accounting > Configuration > BIR EIS > Tax Group Mappings (valid values: 01, 02, 03, 04).",
    ),
    "ERR015": (
        "This TIN and Branch Code is not registered with BIR as an RBE.",
        "Verify your RBE status with BIR or change Seller Type from '2 - RBE' to '0 - VAT' or '1 - Non-VAT'.",
    ),
    "ERR999": (
        "Other undefined BIR EIS error.",
        "Review the raw BIR description below and contact BIR EIS support if the cause is unclear.",
    ),
}

RETRYABLE_ERROR_CODES = frozenset({"E99", "E19"})


def is_retryable_error_code(code: str | None) -> bool:
    return (code or "").strip().upper() in RETRYABLE_ERROR_CODES


def format_bir_error(code: str | None, raw_description: str = "") -> str:
    """Format a BIR code into a plain-English explanation + next action."""
    norm = (code or "").strip().upper()
    entry = (
        RESULT_STATUS_CATALOG.get(norm)
        or API_ERROR_CATALOG.get(norm)
        or FAIL_REASON_CATALOG.get(norm)
    )
    if entry:
        explanation, action = entry
        msg = f"{norm}: {explanation} {action}"
        if raw_description and raw_description.strip() and norm == "ERR999":
            msg += f" (BIR details: {raw_description.strip()})"
        return msg
    if norm:
        return f"{norm}: {raw_description or 'Unknown BIR EIS error.'}"
    return raw_description or "Unknown BIR EIS error."
