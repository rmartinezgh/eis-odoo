# Part of ph_eis. See LICENSE file for full copyright and licensing details.
"""Version-isolated compatibility helpers for Odoo 20 (and future Odoo 19 backport)."""

import re
from datetime import date, datetime
from zoneinfo import ZoneInfo

MANILA_TZ = ZoneInfo("Asia/Manila")


def get_manila_now() -> datetime:
    """Return current timezone-aware datetime in Asia/Manila."""
    return datetime.now(MANILA_TZ)


def to_manila_date(value) -> date:
    """Convert a date or datetime (naive treated as UTC) to an Asia/Manila date."""
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=ZoneInfo("UTC"))
        return value.astimezone(MANILA_TZ).date()
    if isinstance(value, date):
        return value
    raise ValueError(f"Unsupported date value: {value!r}")


def parse_ph_tin_and_branch(vat: str | bool | None, branch_code: str | bool | None = None) -> tuple[str, str]:
    """Extract 9-digit numeric TIN and 5-digit zero-padded branch code.

    Examples:
        "123-456-789-001" -> ("123456789", "00001")
        "123-456-789-00101" -> ("123456789", "00101")
        "123456789", branch_code="101" -> ("123456789", "00101")
        "", None -> ("", "00000")
    """
    raw_vat = (vat or "").strip() if isinstance(vat, str) else ""
    digits = re.sub(r"\D", "", raw_vat)
    tin = digits[:9] if len(digits) >= 9 else digits

    raw_branch = ""
    if isinstance(branch_code, str) and branch_code.strip():
        raw_branch = re.sub(r"\D", "", branch_code.strip())
    elif len(digits) > 9:
        raw_branch = digits[9:]

    if not raw_branch:
        branch_padded = "00000"
    elif len(raw_branch) <= 5:
        branch_padded = raw_branch.zfill(5)
    else:
        branch_padded = raw_branch

    return tin, branch_padded


def get_partner_branch_code(partner) -> str:
    """Read l10n_ph_branch_code safely (Odoo 20 has it; Odoo 19 does not)."""
    if hasattr(partner, "l10n_ph_branch_code") and partner.l10n_ph_branch_code:
        return partner.l10n_ph_branch_code
    return ""


def get_company_is_vat_registered(company) -> bool:
    """Read l10n_ph_is_vat_registered safely (Odoo 20 has it; Odoo 19 does not)."""
    if hasattr(company, "l10n_ph_is_vat_registered"):
        return bool(company.l10n_ph_is_vat_registered)
    return True
