# Part of ph_eis. See LICENSE file for full copyright and licensing details.
"""Pure-Python BIR EIS Annex B (CAS_v2.2) JSON builder and validator.

Zero Odoo ORM dependency so it can be unit-tested in isolation.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from decimal import Decimal, ROUND_HALF_UP
from typing import Callable

from .crypto import generate_eis_unique_id, sha256_hex

SCHEMA_VERSION = "CAS_v2.2"
CENTAVO = Decimal("0.01")
ZERO = Decimal("0.00")

VALID_DOC_TYPES = {"01", "03"}
VALID_TRANS_CLASSES = {"01", "02", "03", "04"}
VALID_SELLER_TYPES = {"0", "1", "2"}
VALID_CORRECTION_CODES = {"01", "02", "03", "04", "05", "09"}
UNMANAGED_PREV_UNIQUE_ID = "0" * 24
UNREGISTERED_BUYER_TIN = "0" * 9

MAX_ITEMS_PER_DOC = 1000
UNIQUE_ID_RE = re.compile(r"^[0-9]{8}[A-Z0-9]{8}[A-Z0-9]{8}$")
DATE_YYYYMMDD_RE = re.compile(r"^[0-9]{8}$")
TIN_RE = re.compile(r"^[0-9]{9}$")
BRANCH_RE = re.compile(r"^[0-9]{5}$")
CURRENCY_RE = re.compile(r"^[A-Z]{3}$")


class EisValidationError(Exception):
    """Raised when an invoice fails BIR EIS Annex B validation rules."""

    def __init__(self, errors: list[str] | str):
        if isinstance(errors, str):
            errors = [errors]
        self.errors = errors
        super().__init__("\n".join(errors))


def q2(value: Decimal | int | str) -> Decimal:
    """Quantize a Decimal/int/str to 2 decimal places using ROUND_HALF_UP. Never accepts float."""
    if isinstance(value, float):
        raise TypeError("float is forbidden for monetary values; pass Decimal or str.")
    return Decimal(value).quantize(CENTAVO, rounding=ROUND_HALF_UP)


class _DecimalNumber(float):
    """Marker subclass so json.dumps emits exact 2-decimal JSON numbers without quotes."""


def _render_json_with_exact_decimals(obj) -> str:
    """Serialize dict/list containing Decimals as exact 2-decimal JSON numbers, UTF-8 preserved."""
    def _serialize(val, indent_level=0) -> str:
        if isinstance(val, Decimal):
            return f"{q2(val):.2f}"
        if isinstance(val, bool):
            return "true" if val else "false"
        if val is None:
            return "null"
        if isinstance(val, int):
            return str(val)
        if isinstance(val, str):
            return json.dumps(val, ensure_ascii=False)
        if isinstance(val, list):
            if not val:
                return "[]"
            items = ", ".join(_serialize(x, indent_level + 1) for x in val)
            return f"[{items}]"
        if isinstance(val, dict):
            pairs = ", ".join(
                f"{json.dumps(k, ensure_ascii=False)}: {_serialize(v, indent_level + 1)}"
                for k, v in val.items()
            )
            return f"{{{pairs}}}"
        raise TypeError(f"Unsupported JSON type: {type(val).__name__}")

    return _serialize(obj)


@dataclass(frozen=True)
class EisPartyInput:
    tin: str
    branch_cd: str
    reg_nm: str
    business_nm: str = ""
    email: str = ""
    reg_addr: str = ""
    seller_type: str = ""  # Only used for SellerInfo ("0", "1", "2")
    dev_addr: str = ""     # Only used for BuyerInfo
    air_num: str = ""
    air_num_dt: str = ""
    lad_num: str = ""
    lad_num_dt: str = ""


@dataclass(frozen=True)
class EisLineInput:
    nm: str
    desc: str
    qty: Decimal            # Always positive; sign is on unit_cost / amounts for credit notes
    unit: str
    unit_cost: Decimal      # PHP net of VAT, before line/privilege discounts (negative for credit note)
    sales_amt: Decimal      # PHP net of VAT, before line/privilege discounts (negative for credit note)
    reg_dscnt_amt: Decimal  # PHP regular item discount
    spe_dscnt_amt: Decimal  # PHP special/conditional item discount
    trans_class: str        # "01", "02", "03", "04"
    vat_amt: Decimal = ZERO # Actual posted VAT for this line (in PHP)
    sc_amt: Decimal = ZERO  # Senior Citizen privilege discount from line (reported at doc level)
    pwd_amt: Decimal = ZERO # PWD privilege discount from line (reported at doc level)


@dataclass(frozen=True)
class EisForCurInput:
    currency: str
    conv_rate: Decimal
    forex_amt: Decimal


@dataclass(frozen=True)
class EisInvoiceInput:
    comp_invoice_id: str
    issue_dtm: str          # YYYYMMDD (Manila time)
    eis_cert_number: str    # 8-char EIS Certification ID
    doc_type: str           # "01" or "03"
    corr_yn: str            # "Y" or "N"
    seller: EisPartyInput
    buyer: EisPartyInput
    lines: list[EisLineInput]
    ptu_num: str
    expected_total_net_amt_pay: Decimal  # Posted Odoo invoice net payable in PHP for centavo check
    correction_cd: str = ""
    prev_unique_ids_by_class: dict[str, str] = field(default_factory=dict)
    extra_prev_unique_ids: list[str] = field(default_factory=list)
    rmk1: str = ""
    doc_reg_amt: Decimal = ZERO
    doc_spe_amt: Decimal = ZERO
    rmk2: str = ""
    other_tax_rev: Decimal = ZERO
    other_non_tax_charge: Decimal = ZERO
    withhold_income: Decimal = ZERO
    withhold_bus_vat: Decimal = ZERO
    withhold_bus_pt: Decimal = ZERO
    deduct_withhold_bus_pt: bool = True
    allow_rbe_vat: bool = False
    for_cur: EisForCurInput | None = None
    vat_by_class: dict[str, Decimal] | None = None
    unique_id_generator: Callable[[str, str], str] | None = None


@dataclass(frozen=True)
class EisBuiltDocument:
    trans_class: str
    eis_unique_id: str
    payload_dict: dict
    payload_json: str
    payload_sha256: str
    warnings: list[str]
    tot_net_item_sales: Decimal
    total_discount: Decimal
    other_tax_rev: Decimal
    tot_net_sales_aft_disct: Decimal
    vat_amt: Decimal
    withhold_income: Decimal
    withhold_bus_vat: Decimal
    withhold_bus_pt: Decimal
    other_non_tax_charge: Decimal
    net_amt_pay: Decimal


def _check_str(errors: list[str], label: str, value: str, max_len: int, required: bool = False) -> str:
    text = (value or "").strip()
    if required and not text:
        errors.append(f"{label} is required.")
    if len(text) > max_len:
        errors.append(f"{label} exceeds maximum length of {max_len} characters (got {len(text)}).")
    return text


def _allocate_proportionally(
    total_amount: Decimal,
    weights_by_class: dict[str, Decimal],
    largest_class: str,
) -> dict[str, Decimal]:
    """Allocate a document-level amount proportionally to class weights; rounding diff -> largest_class."""
    total_amount = q2(total_amount)
    classes = list(weights_by_class.keys())
    if len(classes) == 1:
        return {classes[0]: total_amount}
    if total_amount == ZERO:
        return {tc: ZERO for tc in classes}

    abs_weights = {tc: abs(w) for tc, w in weights_by_class.items()}
    total_weight = sum(abs_weights.values(), ZERO)
    if total_weight == ZERO:
        result = {tc: ZERO for tc in classes}
        result[largest_class] = total_amount
        return result

    allocated = {}
    running = ZERO
    for tc in classes:
        if tc == largest_class:
            continue
        share = q2(total_amount * abs_weights[tc] / total_weight)
        allocated[tc] = share
        running += share
    allocated[largest_class] = q2(total_amount - running)
    return allocated


class EisCasJsonBuilder:
    """Builds and validates Annex B CAS_v2.2 e-invoice JSON documents (one per TransClass)."""

    schema_version = SCHEMA_VERSION

    def build(self, data: EisInvoiceInput) -> list[EisBuiltDocument]:
        errors: list[str] = []
        warnings: list[str] = []

        # 1. Header & party validations
        comp_invoice_id = _check_str(errors, "CompInvoiceId", data.comp_invoice_id, 50, required=True)
        issue_dtm = _check_str(errors, "IssueDtm", data.issue_dtm, 8, required=True)
        if issue_dtm and not DATE_YYYYMMDD_RE.match(issue_dtm):
            errors.append(f"IssueDtm must be YYYYMMDD (got {issue_dtm!r}).")

        if data.doc_type == "02":
            errors.append("DocType '02' (Debit Memo) was removed in Annex B v2.1 and must never be sent.")
        elif data.doc_type not in VALID_DOC_TYPES:
            errors.append(f"Invalid DocType {data.doc_type!r}. Allowed: 01 (Invoice), 03 (Credit Memo).")

        if data.corr_yn not in ("Y", "N"):
            errors.append(f"CorrYN must be 'Y' or 'N' (got {data.corr_yn!r}).")

        if data.corr_yn == "Y":
            if data.correction_cd not in VALID_CORRECTION_CODES:
                errors.append(
                    f"CorrectionCd is required and must be one of {sorted(VALID_CORRECTION_CODES)} when CorrYN='Y'."
                )
        else:
            if data.correction_cd:
                errors.append("CorrectionCd must be empty when CorrYN='N'.")
            if data.prev_unique_ids_by_class:
                errors.append("PrevUniqueId must be empty when CorrYN='N'.")

        cert_num = _check_str(errors, "EIS Cert Number", data.eis_cert_number, 8, required=True)
        if cert_num and len(cert_num) != 8:
            errors.append(f"EIS Cert Number must be exactly 8 characters (got {len(cert_num)}).")

        ptu_num = _check_str(errors, "PtuNum", data.ptu_num, 50, required=True)

        # Seller validation
        seller_tin = _check_str(errors, "SellerInfo.Tin", data.seller.tin, 9, required=True)
        if seller_tin and not TIN_RE.match(seller_tin):
            errors.append(f"SellerInfo.Tin must be exactly 9 numeric digits (got {seller_tin!r}).")
        seller_branch = _check_str(errors, "SellerInfo.BranchCd", data.seller.branch_cd or "00000", 5, required=True)
        if seller_branch and not BRANCH_RE.match(seller_branch):
            errors.append(f"SellerInfo.BranchCd must be exactly 5 numeric digits (got {seller_branch!r}).")
        if data.seller.seller_type not in VALID_SELLER_TYPES:
            errors.append(f"SellerInfo.Type must be '0', '1', or '2' (got {data.seller.seller_type!r}).")
        seller_reg_nm = _check_str(errors, "SellerInfo.RegNm", data.seller.reg_nm, 200, required=True)
        seller_bus_nm = _check_str(
            errors,
            "SellerInfo.BusinessNm",
            data.seller.business_nm or seller_reg_nm,
            200,
            required=False,
        )
        seller_email = _check_str(errors, "SellerInfo.Email", data.seller.email, 100, required=False)
        seller_reg_addr = _check_str(errors, "SellerInfo.RegAddr", data.seller.reg_addr, 300, required=True)

        # Buyer validation
        buyer_tin = _check_str(errors, "BuyerInfo.Tin", data.buyer.tin or UNREGISTERED_BUYER_TIN, 9, required=True)
        if buyer_tin and not TIN_RE.match(buyer_tin):
            errors.append(f"BuyerInfo.Tin must be exactly 9 numeric digits (got {buyer_tin!r}).")
        buyer_branch = _check_str(errors, "BuyerInfo.BranchCd", data.buyer.branch_cd or "00000", 5, required=True)
        if buyer_branch and not BRANCH_RE.match(buyer_branch):
            errors.append(f"BuyerInfo.BranchCd must be exactly 5 numeric digits (got {buyer_branch!r}).")
        buyer_reg_nm = _check_str(errors, "BuyerInfo.RegNm", data.buyer.reg_nm, 200, required=True)
        buyer_bus_nm = _check_str(
            errors,
            "BuyerInfo.BusinessNm",
            data.buyer.business_nm or buyer_reg_nm,
            200,
            required=False,
        )
        buyer_email = _check_str(errors, "BuyerInfo.Email", data.buyer.email, 100, required=False)
        buyer_reg_addr = _check_str(errors, "BuyerInfo.RegAddr", data.buyer.reg_addr, 300, required=False)
        buyer_dev_addr = _check_str(errors, "BuyerInfo.DevAddr", data.buyer.dev_addr, 300, required=False)
        buyer_air_num = _check_str(errors, "BuyerInfo.AirNum", data.buyer.air_num, 50, required=False)
        buyer_air_dt = _check_str(errors, "BuyerInfo.AirNumDt", data.buyer.air_num_dt, 8, required=False)
        if buyer_air_dt and not DATE_YYYYMMDD_RE.match(buyer_air_dt):
            errors.append(f"BuyerInfo.AirNumDt must be YYYYMMDD (got {buyer_air_dt!r}).")
        buyer_lad_num = _check_str(errors, "BuyerInfo.LadNum", data.buyer.lad_num, 50, required=False)
        buyer_lad_dt = _check_str(errors, "BuyerInfo.LadNumDt", data.buyer.lad_num_dt, 8, required=False)
        if buyer_lad_dt and not DATE_YYYYMMDD_RE.match(buyer_lad_dt):
            errors.append(f"BuyerInfo.LadNumDt must be YYYYMMDD (got {buyer_lad_dt!r}).")

        # Remarks1 (with extra PrevUniqueIds for multi-original adjustments)
        rmk1_parts = []
        if data.extra_prev_unique_ids:
            rmk1_parts.append(",".join(data.extra_prev_unique_ids))
        if data.rmk1 and data.rmk1.strip():
            rmk1_parts.append(data.rmk1.strip())
        rmk1 = _check_str(errors, "Rmk1", " | ".join(rmk1_parts), 500, required=False)
        rmk2 = _check_str(errors, "Discount.Rmk2", data.rmk2, 500, required=False)

        # Foreign currency validation
        if data.for_cur is not None:
            fc_code = _check_str(errors, "ForCur.Currency", data.for_cur.currency, 3, required=True)
            if fc_code and not CURRENCY_RE.match(fc_code):
                errors.append(f"ForCur.Currency must be a 3-letter ISO code (got {fc_code!r}).")

        if not data.lines:
            errors.append("Invoice must have at least one product line.")

        if errors:
            raise EisValidationError(errors)

        # 2. Group lines by TransClass (preserving order of appearance)
        lines_by_class: dict[str, list[EisLineInput]] = {}
        for idx, line in enumerate(data.lines, start=1):
            if line.trans_class not in VALID_TRANS_CLASSES:
                errors.append(
                    f"Line {idx} ({line.nm!r}) has unmapped or invalid TransClass {line.trans_class!r}."
                )
                continue
            if line.trans_class == "04" and data.seller.seller_type != "2":
                errors.append(
                    f"Line {idx} uses TransClass '04' (Local sales of RBEs), which is only allowed "
                    f"when Seller Type is '2' (Registered Business Enterprise)."
                )
            lines_by_class.setdefault(line.trans_class, []).append(line)

        if errors:
            raise EisValidationError(errors)

        # 3. Build per-class item lists and compute class weights
        class_items: dict[str, list[dict]] = {}
        class_tot_net_item_sales: dict[str, Decimal] = {}
        class_sc_amt: dict[str, Decimal] = {}
        class_pwd_amt: dict[str, Decimal] = {}
        class_vat_amt: dict[str, Decimal] = {}

        for tc, tc_lines in lines_by_class.items():
            if len(tc_lines) > MAX_ITEMS_PER_DOC:
                errors.append(
                    f"Transaction class {tc} has {len(tc_lines)} line items, exceeding the BIR "
                    f"maximum of {MAX_ITEMS_PER_DOC} items per e-invoice."
                )
                continue

            built_items = []
            tot_net = ZERO
            tot_sc = ZERO
            tot_pwd = ZERO
            tot_vat = ZERO

            for idx, line in enumerate(tc_lines, start=1):
                nm = _check_str(errors, f"ItemList[{idx}].Nm", line.nm, 100, required=True)
                desc = _check_str(errors, f"ItemList[{idx}].Desc", line.desc or nm, 100, required=True)
                unit = _check_str(errors, f"ItemList[{idx}].Unit", line.unit, 50, required=False)

                qty = q2(line.qty)
                if qty < ZERO:
                    errors.append(
                        f"ItemList[{idx}].Qty must be non-negative (got {qty}); put negative sign on UnitCost."
                    )
                unit_cost = q2(line.unit_cost)
                sales_amt = q2(line.sales_amt)
                reg_dscnt = q2(line.reg_dscnt_amt)
                spe_dscnt = q2(line.spe_dscnt_amt)
                net_sales = q2(sales_amt - (reg_dscnt + spe_dscnt))

                # Tolerance check: SalesAmt vs Qty * rounded(UnitCost)
                expected_sales = q2(qty * unit_cost)
                diff = abs(sales_amt - expected_sales)
                max_tol = q2(CENTAVO * qty) if qty > ZERO else CENTAVO
                if diff > max_tol:
                    errors.append(
                        f"ItemList[{idx}] ({nm}): SalesAmt ({sales_amt}) differs from Qty*UnitCost "
                        f"({expected_sales}) by {diff}, exceeding tolerance {max_tol}."
                    )
                elif diff > ZERO:
                    warnings.append(
                        f"ItemList[{idx}] ({nm}): SalesAmt ({sales_amt}) differs from Qty*UnitCost "
                        f"({expected_sales}) by {diff} (within allowed 0.01*Qty tolerance)."
                    )

                built_items.append({
                    "Nm": nm,
                    "Desc": desc,
                    "Qty": qty,
                    "Unit": unit,
                    "UnitCost": unit_cost,
                    "SalesAmt": sales_amt,
                    "RegDscntAmt": reg_dscnt,
                    "SpeDscntAmt": spe_dscnt,
                    "NetSales": net_sales,
                })
                tot_net += net_sales
                tot_sc += q2(line.sc_amt)
                tot_pwd += q2(line.pwd_amt)
                tot_vat += q2(line.vat_amt)

            class_items[tc] = built_items
            class_tot_net_item_sales[tc] = q2(tot_net)
            class_sc_amt[tc] = q2(tot_sc)
            class_pwd_amt[tc] = q2(tot_pwd)
            if data.vat_by_class is not None and tc in data.vat_by_class:
                class_vat_amt[tc] = q2(data.vat_by_class[tc])
            else:
                class_vat_amt[tc] = q2(tot_vat)

        if errors:
            raise EisValidationError(errors)

        # 4. Allocate document-level amounts proportionally across split classes
        largest_class = max(
            class_tot_net_item_sales.keys(),
            key=lambda tc: abs(class_tot_net_item_sales[tc]),
        )
        alloc_reg_amt = _allocate_proportionally(data.doc_reg_amt, class_tot_net_item_sales, largest_class)
        alloc_spe_amt = _allocate_proportionally(data.doc_spe_amt, class_tot_net_item_sales, largest_class)
        alloc_other_tax = _allocate_proportionally(data.other_tax_rev, class_tot_net_item_sales, largest_class)
        alloc_other_nontax = _allocate_proportionally(
            data.other_non_tax_charge, class_tot_net_item_sales, largest_class
        )
        alloc_wh_income = _allocate_proportionally(data.withhold_income, class_tot_net_item_sales, largest_class)
        alloc_wh_vat = _allocate_proportionally(data.withhold_bus_vat, class_tot_net_item_sales, largest_class)
        alloc_wh_pt = _allocate_proportionally(data.withhold_bus_pt, class_tot_net_item_sales, largest_class)

        # Allocate foreign currency amount if present
        alloc_forex_amt = None
        if data.for_cur is not None:
            alloc_forex_amt = _allocate_proportionally(
                data.for_cur.forex_amt, class_tot_net_item_sales, largest_class
            )

        # 5. Assemble each TransClass document in exact Annex B CAS_v2.2 field order
        id_gen = data.unique_id_generator or generate_eis_unique_id
        built_docs: list[EisBuiltDocument] = []
        seen_uids: set[str] = set()

        for tc in lines_by_class.keys():
            vat_amt = class_vat_amt[tc]
            if tc in ("02", "03") and vat_amt != ZERO:
                errors.append(
                    f"Transaction class {tc} (Zero-Rated / VAT-Exempt) must have VATAmt = 0.00 (got {vat_amt})."
                )
            if tc == "04" and vat_amt != ZERO and not data.allow_rbe_vat:
                errors.append(
                    "Transaction class 04 (Local sales of RBEs) has non-zero VAT. "
                    "Confirm with BIR and enable 'Allow VAT on RBE Local Sales' in EIS Settings to proceed."
                )

            tot_net_item_sales = class_tot_net_item_sales[tc]
            sc_amt = class_sc_amt[tc]
            pwd_amt = class_pwd_amt[tc]
            reg_amt = alloc_reg_amt[tc]
            spe_amt = alloc_spe_amt[tc]
            other_tax_rev = alloc_other_tax[tc]
            other_non_tax = alloc_other_nontax[tc]
            wh_income = alloc_wh_income[tc]
            wh_vat = alloc_wh_vat[tc]
            wh_pt = alloc_wh_pt[tc]

            total_doc_discount = q2(sc_amt + pwd_amt + reg_amt + spe_amt)
            tot_net_sales_aft_disct = q2(tot_net_item_sales + other_tax_rev - total_doc_discount)

            # Sign consistency check (BIR ERR004)
            if tot_net_sales_aft_disct > ZERO and vat_amt < ZERO:
                errors.append(
                    f"Class {tc}: TotNetSalesAftDisct ({tot_net_sales_aft_disct}) and VATAmt ({vat_amt}) have opposite signs."
                )
            elif tot_net_sales_aft_disct < ZERO and vat_amt > ZERO:
                errors.append(
                    f"Class {tc}: TotNetSalesAftDisct ({tot_net_sales_aft_disct}) and VATAmt ({vat_amt}) have opposite signs."
                )

            net_amt_pay = q2(
                tot_net_sales_aft_disct
                + vat_amt
                + other_non_tax
                - wh_income
                - wh_vat
                - (wh_pt if data.deduct_withhold_bus_pt else ZERO)
            )

            # PrevUniqueId validation when CorrYN == "Y"
            prev_uid = ""
            if data.corr_yn == "Y":
                prev_uid = (data.prev_unique_ids_by_class.get(tc) or "").strip()
                if not prev_uid:
                    errors.append(
                        f"Class {tc}: PrevUniqueId is required when CorrYN='Y'. "
                        f"Link the original EIS document of class {tc} or confirm unmanaged original."
                    )
                elif len(prev_uid) != 24:
                    errors.append(
                        f"Class {tc}: PrevUniqueId must be exactly 24 characters (got {len(prev_uid)})."
                    )

            # Generate unique EisUniqueId (guaranteed non-duplicate within split batch)
            uid = id_gen(issue_dtm, cert_num)
            while uid in seen_uids:
                uid = id_gen(issue_dtm, cert_num)
            seen_uids.add(uid)

            if len(uid) != 24 or not UNIQUE_ID_RE.match(uid):
                errors.append(f"Generated EisUniqueId {uid!r} is invalid (must be 24 uppercase A-Z0-9).")
            elif uid[:8] != issue_dtm:
                errors.append(f"EisUniqueId date prefix {uid[:8]!r} does not match IssueDtm {issue_dtm!r}.")

            payload: dict = {
                "CompInvoiceId": comp_invoice_id,
                "IssueDtm": issue_dtm,
                "EisUniqueId": uid,
                "DocType": data.doc_type,
                "TransClass": tc,
                "CorrYN": data.corr_yn,
                "CorrectionCd": data.correction_cd if data.corr_yn == "Y" else "",
                "PrevUniqueId": prev_uid if data.corr_yn == "Y" else "",
                "Rmk1": rmk1,
                "SellerInfo": {
                    "Tin": seller_tin,
                    "BranchCd": seller_branch,
                    "Type": data.seller.seller_type,
                    "RegNm": seller_reg_nm,
                    "BusinessNm": seller_bus_nm,
                    "Email": seller_email,
                    "RegAddr": seller_reg_addr,
                },
                "BuyerInfo": {
                    "Tin": buyer_tin,
                    "BranchCd": buyer_branch,
                    "RegNm": buyer_reg_nm,
                    "BusinessNm": buyer_bus_nm,
                    "Email": buyer_email,
                    "RegAddr": buyer_reg_addr,
                    "DevAddr": buyer_dev_addr,
                    "AirNum": buyer_air_num,
                    "AirNumDt": buyer_air_dt,
                    "LadNum": buyer_lad_num,
                    "LadNumDt": buyer_lad_dt,
                },
                "ItemList": class_items[tc],
                "TotNetItemSales": tot_net_item_sales,
                "Discount": {
                    "ScAmt": sc_amt,
                    "PwdAmt": pwd_amt,
                    "RegAmt": reg_amt,
                    "SpeAmt": spe_amt,
                    "Rmk2": rmk2,
                },
                "OtherTaxRev": other_tax_rev,
                "TotNetSalesAftDisct": tot_net_sales_aft_disct,
                "VATAmt": vat_amt,
                "WithholdIncome": wh_income,
                "WithholdBusVAT": wh_vat,
                "WithholdBusPT": wh_pt,
                "OtherNonTaxCharge": other_non_tax,
                "NetAmtPay": net_amt_pay,
            }

            if data.for_cur is not None and alloc_forex_amt is not None:
                payload["ForCur"] = {
                    "Currency": data.for_cur.currency.strip().upper(),
                    "ConvRate": q2(data.for_cur.conv_rate),
                    "ForexAmt": alloc_forex_amt[tc],
                }

            payload["PtuNum"] = ptu_num

            payload_json = _render_json_with_exact_decimals(payload)
            payload_sha256 = sha256_hex(payload_json.encode("utf-8"))

            built_docs.append(EisBuiltDocument(
                trans_class=tc,
                eis_unique_id=uid,
                payload_dict=payload,
                payload_json=payload_json,
                payload_sha256=payload_sha256,
                warnings=list(warnings),
                tot_net_item_sales=tot_net_item_sales,
                total_discount=total_doc_discount,
                other_tax_rev=other_tax_rev,
                tot_net_sales_aft_disct=tot_net_sales_aft_disct,
                vat_amt=vat_amt,
                withhold_income=wh_income,
                withhold_bus_vat=wh_vat,
                withhold_bus_pt=wh_pt,
                other_non_tax_charge=other_non_tax,
                net_amt_pay=net_amt_pay,
            ))

        if errors:
            raise EisValidationError(errors)

        # 6. Centavo reconciliation across all split documents
        split_total_net = q2(sum((d.net_amt_pay for d in built_docs), ZERO))
        expected_total = q2(data.expected_total_net_amt_pay)
        if split_total_net != expected_total:
            raise EisValidationError(
                f"Split e-invoice NetAmtPay total ({split_total_net}) does not match posted Odoo "
                f"invoice total ({expected_total}) to the centavo (difference: {split_total_net - expected_total})."
            )

        return built_docs
