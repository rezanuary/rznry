#!/usr/bin/env python3
from __future__ import annotations

import csv
import io
import json
import os
import re
import subprocess
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any


SPREADSHEET_TOKEN = os.environ["PAYMENT_PROCEED_SPREADSHEET_TOKEN"]
SHEET_ID = os.environ["PAYMENT_PROCEED_SHEET_ID"]
BASE_TOKEN = os.environ["PAYMENT_PROCEED_BASE_TOKEN"]
START_NO = 486
VISIBLE_TABLE_SCAN_RANGE = "A1:P5000"
MAX_VISIBLE_TABLE_ROW = 5000
JAKARTA_TZ = timezone(timedelta(hours=7))
CUT_OFF_LOCAL = datetime(2026, 6, 16, 0, 0, 0, tzinfo=JAKARTA_TZ)
APPROVED_STATUS = "approved"

BUDGET_TABLE_ID = "tblIFvElDzISbuL6"
REIMBURSEMENT_TABLE_ID = "tbl9uvxWopwrX3CL"

BUDGET_FIELDS = [
    "fldvEVzk40",  # Status
    "fldBbxItPL",  # Completed at
    "fld75LjMDZ",  # Request No.
    "fld6FsTiI7",  # Request for
    "fldFT50HFX",  # Total Payment
    "fldodmXLaA",  # Attachment
    "fldTeMQQKD",  # Bank Account/VA(Vendor)
    "fld55NjxEk",  # Bank Account Number
]
REIMBURSEMENT_FIELDS = [
    "flduAH16kw",  # Status
    "fldrWmpihQ",  # Completed at
    "fldfzaCWsc",  # Request No.
    "fldBrv7XeW",  # Reason for reimbursement
    "fld1Zsj1hE",  # Details_Amount
    "fldarLcIog",  # Transfer to BANK Account
    "fldjB2B22j",  # BANK Number
    "fldjfy8Wir",  # BANK Number1
    "fldczByVz4",  # Details_Attachment
    "fldlrgIU49",  # Details_Image (Attachment)
    "fldOzRAzU5",  # Image (Attachment)
    "fld4r3Y8JF",  # Status Payment
]

TARGET_COLUMNS = {
    "No": 0,
    "Date": 1,
    "Request No.": 2,
    "Desc": 3,
    "Category": 4,
    "Total Invoice": 5,
    "Payment Method": 6,
    "Total Payment": 7,
    "Invoice": 8,
    "Paid To": 9,
    "Acc No.": 10,
    "Bank": 11,
    "Outstanding": 12,
    "Remarks/Status": 13,
    "percentage": 14,
    "Payment Status": 15,
}


@dataclass(frozen=True)
class CandidateRow:
    row: list[str]
    key: str
    source_label: str


class LarkCliError(RuntimeError):
    pass


def _env() -> dict[str, str]:
    env = os.environ.copy()
    prefix = "/Users/rn/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/bin"
    existing = env.get("PATH", "")
    if prefix not in existing.split(":"):
        env["PATH"] = f"{prefix}:{existing}"
    return env


def _run_lark(args: list[str], *, stdin: str | None = None) -> dict[str, Any]:
    identity = os.environ.get("LARK_CLI_AS", "user").strip() or "user"
    proc = subprocess.run(
        ["lark-cli", *args, "--format", "json", "--as", identity],
        input=stdin,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=_env(),
        check=False,
    )
    payload_raw = proc.stdout or proc.stderr
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise LarkCliError(
            "Lark CLI did not return JSON response.\n"
            f"Return code: {proc.returncode}\n"
            f"Output: {payload_raw[:4000]}"
        ) from exc

    if proc.returncode != 0 or not payload.get("ok"):
        error = payload.get("error", {}) or {}
        hint = error.get("hint")
        detail = error.get("detail", {})
        message = error.get("message") or "Lark API returned an error."
        scope_hint = _extract_scope_hint(message, hint, detail)
        detail_text = f" detail={detail}" if detail else ""
        hint_text = f" hint={hint}" if hint else ""
        raise LarkCliError(f"{message}{detail_text}{hint_text}{scope_hint}")

    return payload


def _extract_scope_hint(message: str, hint: str | None, detail: Any) -> str:
    text = " ".join(filter(None, [message, hint or "", str(detail)]))
    m = re.search(r"scope\s+([\w_\.-]+)", text, re.IGNORECASE)
    if m:
        return f" [Missing scope hint: {m.group(0)}]"
    for marker in ("permission", "forbidden", "insufficient_privilege", "scope_not_found", "token"):
        if marker in text.lower():
            return f" [Authorization hint: {text[:220]}]"
    return ""


def _coerce_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, dict):
        text = _coerce_text(value.get("text") or value.get("name") or value.get("title"))
        url = _coerce_text(value.get("url") or value.get("link") or value.get("href"))
        if text and url:
            return f"[{text}]({url})"
        if text:
            return text
        if url:
            return url
        return ""
    if isinstance(value, list):
        return _coerce_text(
            value[0] if value else ""
        )
    if isinstance(value, (int, float, Decimal)):
        return str(value)
    return str(value).strip()


def _pick_plain_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, dict):
        for key in ("text", "name", "title", "filename"):
            text = _coerce_text(value.get(key))
            if text:
                return text
        for key in ("url", "link", "href"):
            link = _coerce_text(value.get(key))
            if link:
                return link
        return ""
    if isinstance(value, list):
        return _pick_plain_text(value[0] if value else "")
    return _coerce_text(value)


def _coerce_status_value(value: Any) -> str:
    return _coerce_text(value).strip()


def _coerce_amount(value: Any) -> int:
    if value is None:
        return 0
    if isinstance(value, (int, float, Decimal)):
        return int(value)

    text = str(value).strip()
    if not text:
        return 0
    cleaned = re.sub(r"[^\d,.-]", "", text)
    cleaned = cleaned.replace(",", "")
    try:
        return int(Decimal(cleaned))
    except (InvalidOperation, ValueError):
        try:
            return int(round(float(cleaned)))
        except ValueError:
            return 0


def _to_local_jakarta(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=JAKARTA_TZ)
    return dt.astimezone(JAKARTA_TZ)


def _parse_datetime(value: Any) -> datetime | None:
    text = _coerce_text(value)
    if not text:
        return None
    for fmt in [
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y/%m/%d %H:%M:%S",
        "%Y/%m/%d %H:%M",
        "%d-%b-%y",
        "%d-%b-%Y",
        "%d/%m/%Y",
        "%d/%m/%y",
        "%d-%m-%Y",
        "%d-%m-%y",
        "%Y-%m-%d",
        "%Y/%m/%d",
    ]:
        try:
            parsed = datetime.strptime(text, fmt)
            return _to_local_jakarta(parsed)
        except ValueError:
            pass
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return _to_local_jakarta(parsed)
    except ValueError:
        pass
    return None


def _parse_sheet_date(value: Any) -> datetime | None:
    dt = _parse_datetime(value)
    if dt is None:
        return None
    return datetime(dt.year, dt.month, dt.day, tzinfo=JAKARTA_TZ)


def _sheet_date(dt: datetime | None) -> str:
    if dt is None:
        return ""
    return dt.strftime("%d-%b-%y").lstrip("0")


def _normalize_request_no(value: Any) -> str:
    text = _coerce_text(value)
    if not text:
        return ""
    m = re.match(r"^\[(.*?)\]\(.*\)$", text)
    if m:
        text = m.group(1)
    return re.sub(r"\s+", " ", text.strip())


def _normalize_request_no_numeric(value: Any) -> str:
    text = _coerce_request_no_text(value)
    if not text:
        return ""
    numeric = re.sub(r"\D", "", text)
    if numeric:
        return numeric
    return text.strip()


def _normalize_request_no_key(value: Any) -> str:
    text = _coerce_request_no_text(value)
    if not text:
        return ""
    return re.sub(r"\D", "", text)


def _coerce_request_no_text(value: Any) -> str:
    text = _coerce_text(value)
    if not text:
        return ""
    m = re.match(r"^\[(.*?)\]\(.*\)$", text)
    if m:
        return m.group(1).strip()
    m = re.search(r"\[([^\]]+)\]\s*$", text)
    if m and "(" in text:
        return m.group(1).strip()
    return text.strip()


def _normalize_text(value: Any) -> str:
    text = _coerce_text(value)
    if not text:
        return ""
    return re.sub(r"\s+", " ", text.strip()).lower()


def _normalize_invoice_for_key(value: Any) -> str:
    text = _coerce_text(value)
    if not text:
        return ""
    match = re.match(r"^\[([^\]]+)\]\(.*\)$", text.strip())
    if match:
        return match.group(1).strip()
    return text.strip()


def _normalize_number(value: int) -> str:
    return str(int(value))


def _build_key(request_no: Any, desc: Any, total_payment: int, paid_to: Any, acc_no: Any, invoice: Any) -> str:
    return "||".join(
        [
            _normalize_request_no_key(request_no),
            _normalize_text(desc),
            _normalize_number(total_payment),
            _normalize_text(paid_to),
            _normalize_text(acc_no),
            _normalize_text(invoice),
        ]
    )


def _parse_annotated_csv_lines(text: str) -> list[list[str]]:
    sanitized = re.sub(r"(?m)^\[row=\d+\]\s*", "", text)
    return list(csv.reader(io.StringIO(sanitized)))


def _sheet_csv_get(range_ref: str, max_chars: int = 3_000_000) -> tuple[dict[str, Any], list[str], list[list[str]]]:
    payload = _run_lark(
        [
            "sheets",
            "+csv-get",
            "--spreadsheet-token",
            SPREADSHEET_TOKEN,
            "--sheet-id",
            SHEET_ID,
            "--range",
            range_ref,
            "--max-chars",
            str(max_chars),
        ]
    )

    data = payload["data"]
    annotated_csv = str(data.get("annotated_csv", ""))
    rows = _parse_annotated_csv_lines(annotated_csv)
    col_indices = list(data.get("col_indices", []))
    return data, col_indices, rows


def _base_record_list(table_id: str, field_ids: list[str], conditions: list[list[Any]]) -> list[tuple[str, Any, list[Any]]]:
    results: list[tuple[str, Any, list[Any]]] = []
    offset = 0
    limit = 200
    filter_json = json.dumps({"logic": "and", "conditions": conditions})

    while True:
        payload = _run_lark(
            [
                "base",
                "+record-list",
                "--base-token",
                BASE_TOKEN,
                "--table-id",
                table_id,
                "--limit",
                str(limit),
                "--offset",
                str(offset),
                "--filter-json",
                filter_json,
                *(sum([["--field-id", field_id] for field_id in field_ids], [])),
            ]
        )

        data = payload["data"]
        for row in data.get("data", []):
            results.append((table_id, data.get("field_id_list") or data.get("fields", []), list(row)))
        if not data.get("has_more"):
            break
        offset += len(data.get("data", []))
        if len(data.get("data", [])) == 0:
            break
    return results


def _pick_indexed_field(row: list[Any], header: list[str], name: str) -> Any:
    try:
        idx = header.index(name)
    except ValueError:
        return ""
    return row[idx] if idx < len(row) else ""


def _parse_bank_fields(raw: str) -> tuple[str, str]:
    text = _pick_plain_text(raw)
    if not text:
        return "", ""
    if " - " in text:
        parts = text.split(" - ", 1)
        if parts[0].strip() and parts[1].strip():
            return parts[0].strip(), parts[1].strip()
    if "-" in text and not text.startswith("-") and not text.endswith("-"):
        parts = text.split("-", 1)
        if parts[0].strip() and parts[1].strip():
            return parts[0].strip(), parts[1].strip()
    return "", text.strip()


def _pick_invoice(*candidates: Any) -> str:
    for item in candidates:
        text = _pick_plain_text(item)
        if text:
            return text
    return ""


def _extract_paid_status(value: Any) -> str:
    text = _coerce_status_value(value)
    if not text:
        return ""
    if re.search(r"\b(?:paid|lunas|dibayar|settled)\b", text, re.IGNORECASE):
        return text.strip()
    return ""


def _is_preview_link(text: str) -> bool:
    return bool(re.search(r"larksuite\.com/.+previewAttachment|previewAttachment|preview\.larksuite\.com", text or "", re.IGNORECASE))


def _should_include_by_incremental(completed_dt: datetime | None, latest_existing_date: datetime | None) -> bool:
    if completed_dt is None or completed_dt < CUT_OFF_LOCAL:
        return False
    if latest_existing_date is None:
        return True
    completed_day = completed_dt.date()
    latest_day = latest_existing_date.date()
    if completed_day > latest_day:
        return True
    if completed_day == latest_day and latest_day >= CUT_OFF_LOCAL.date():
        return True
    return False


def _extract_new_rows():
    existing_data, existing_cols, existing_rows = _sheet_csv_get(VISIBLE_TABLE_SCAN_RANGE, max_chars=6_000_000)
    col_map = {col: idx for idx, col in enumerate(existing_cols)}
    row_indices = list(existing_data.get("row_indices", []))

    get_col = lambda row, col: row[col_map.get(col, -1)] if col_map.get(col, -1) < len(row) else ""

    existing_keys: set[str] = set()
    existing_request_amounts: set[tuple[str, int]] = set()
    max_no = 0
    latest_existing_date: datetime | None = None

    last_nonempty_row = 1
    for idx, row in enumerate(existing_rows[1:], start=1):
        if not any(_coerce_text(cell).strip() for cell in row):
            continue
        actual_row = row_indices[idx] if idx < len(row_indices) else idx + 1
        if int(actual_row) > MAX_VISIBLE_TABLE_ROW:
            continue
        last_nonempty_row = max(last_nonempty_row, int(actual_row))
        request_no = get_col(row, "C")
        desc = get_col(row, "D")
        total_payment = _coerce_amount(get_col(row, "H"))
        paid_to = get_col(row, "J")
        acc_no = get_col(row, "K")
        invoice = get_col(row, "I")
        request_key = _normalize_request_no_key(request_no)
        if request_key and total_payment:
            existing_request_amounts.add((request_key, total_payment))

        existing_keys.add(
            _build_key(
                request_no,
                desc,
                total_payment,
                paid_to,
                acc_no,
                _normalize_invoice_for_key(invoice),
            )
        )

        no_val = get_col(row, "A")
        try:
            max_no = max(max_no, int(float(no_val.replace(",", ""))))
        except ValueError:
            pass

        date_dt = _parse_sheet_date(get_col(row, "B"))
        if date_dt is not None and (latest_existing_date is None or date_dt > latest_existing_date):
            latest_existing_date = date_dt

    last_row = last_nonempty_row
    skipped_duplicates = 0
    skipped_pre_cutoff = 0
    skipped_incremental = 0
    blocked_attachments: set[str] = set()
    to_append: list[CandidateRow] = []
    source_budget_count = 0
    source_reimb_count = 0
    next_no = max(START_NO, max_no + 1)

    # Budget table
    for _, fields, record in _base_record_list(
        BUDGET_TABLE_ID,
        BUDGET_FIELDS,
        [["Status", "==", "Approved"]],
    ):
        source_budget_count += 1
        status = _coerce_status_value(_pick_indexed_field(record, fields, "fldvEVzk40"))
        if status.strip().lower() != APPROVED_STATUS:
            continue

        completed_dt = _parse_datetime(_pick_indexed_field(record, fields, "fldBbxItPL"))
        if completed_dt is None:
            skipped_pre_cutoff += 1
            continue
        if completed_dt < CUT_OFF_LOCAL:
            skipped_pre_cutoff += 1
            continue
        if not _should_include_by_incremental(completed_dt, latest_existing_date):
            skipped_incremental += 1
            continue

        request_no = _pick_indexed_field(record, fields, "fld75LjMDZ")
        desc = _pick_indexed_field(record, fields, "fld6FsTiI7")
        total_payment = _coerce_amount(_pick_indexed_field(record, fields, "fldFT50HFX"))
        attachment = _pick_invoice(_pick_indexed_field(record, fields, "fldodmXLaA"))
        bank_field = _pick_indexed_field(record, fields, "fldTeMQQKD")
        bank_name, paid_to = _parse_bank_fields(bank_field)
        acc_no = _pick_indexed_field(record, fields, "fld55NjxEk")

        key = _build_key(
            request_no,
            desc,
            total_payment,
            paid_to,
            acc_no,
            _normalize_invoice_for_key(attachment),
        )
        request_amount_key = (_normalize_request_no_key(request_no), total_payment)
        if key in existing_keys or request_amount_key in existing_request_amounts:
            skipped_duplicates += 1
            continue

        if _is_preview_link(attachment):
            blocked_attachments.add(
                f"Budget record {_normalize_request_no(request_no) or request_no or 'N/A'}: "
                f"preview link retained as text in Invoice field ({attachment})"
            )

        row_no = next_no
        next_no += 1
        amount_text = str(total_payment) if total_payment else ""
        row = [""] * 16
        row[TARGET_COLUMNS["No"]] = str(row_no)
        row[TARGET_COLUMNS["Date"]] = _sheet_date(completed_dt)
        row[TARGET_COLUMNS["Request No."]] = _normalize_request_no_numeric(request_no)
        row[TARGET_COLUMNS["Desc"]] = desc
        row[TARGET_COLUMNS["Total Invoice"]] = amount_text
        row[TARGET_COLUMNS["Total Payment"]] = amount_text
        row[TARGET_COLUMNS["Invoice"]] = attachment
        row[TARGET_COLUMNS["Paid To"]] = paid_to
        row[TARGET_COLUMNS["Acc No."]] = _coerce_text(acc_no)
        row[TARGET_COLUMNS["Bank"]] = bank_name
        row[TARGET_COLUMNS["Payment Status"]] = ""

        to_append.append(CandidateRow(row=row, key=key, source_label="budget"))
        existing_keys.add(key)
        if request_amount_key[0] and request_amount_key[1]:
            existing_request_amounts.add(request_amount_key)

    # Reimbursement table
    for _, fields, record in _base_record_list(
        REIMBURSEMENT_TABLE_ID,
        REIMBURSEMENT_FIELDS,
        [["Status", "==", "Approved"]],
    ):
        source_reimb_count += 1
        status = _coerce_status_value(_pick_indexed_field(record, fields, "flduAH16kw"))
        if status.strip().lower() != APPROVED_STATUS:
            continue

        completed_dt = _parse_datetime(_pick_indexed_field(record, fields, "fldrWmpihQ"))
        if completed_dt is None:
            skipped_pre_cutoff += 1
            continue
        if completed_dt < CUT_OFF_LOCAL:
            skipped_pre_cutoff += 1
            continue
        if not _should_include_by_incremental(completed_dt, latest_existing_date):
            skipped_incremental += 1
            continue

        request_no = _pick_indexed_field(record, fields, "fldfzaCWsc")
        desc = _pick_indexed_field(record, fields, "fldBrv7XeW")
        total_payment = _coerce_amount(_pick_indexed_field(record, fields, "fld1Zsj1hE"))
        transfer = _pick_indexed_field(record, fields, "fldarLcIog")
        bank_name, paid_to = _parse_bank_fields(transfer)
        acc_no = _coerce_text(
            _pick_indexed_field(record, fields, "fldjB2B22j")
            or _pick_indexed_field(record, fields, "fldjfy8Wir")
        )
        payment_status = _extract_paid_status(_pick_indexed_field(record, fields, "fld4r3Y8JF"))

        attachment = _pick_invoice(
            _pick_indexed_field(record, fields, "fldczByVz4"),
            _pick_indexed_field(record, fields, "fldlrgIU49"),
            _pick_indexed_field(record, fields, "fldOzRAzU5"),
        )
        key = _build_key(
            request_no,
            desc,
            total_payment,
            paid_to,
            acc_no,
            _normalize_invoice_for_key(attachment),
        )
        request_amount_key = (_normalize_request_no_key(request_no), total_payment)
        if key in existing_keys or request_amount_key in existing_request_amounts:
            skipped_duplicates += 1
            continue

        if _is_preview_link(attachment):
            blocked_attachments.add(
                f"Reimbursement record {_normalize_request_no(request_no) or request_no or 'N/A'}: "
                f"preview link retained as text in Invoice field ({attachment})"
            )

        row_no = next_no
        next_no += 1
        amount_text = str(total_payment) if total_payment else ""
        row = [""] * 16
        row[TARGET_COLUMNS["No"]] = str(row_no)
        row[TARGET_COLUMNS["Date"]] = _sheet_date(completed_dt)
        row[TARGET_COLUMNS["Request No."]] = _normalize_request_no_numeric(request_no)
        row[TARGET_COLUMNS["Desc"]] = desc
        row[TARGET_COLUMNS["Total Invoice"]] = amount_text
        row[TARGET_COLUMNS["Total Payment"]] = amount_text
        row[TARGET_COLUMNS["Invoice"]] = attachment
        row[TARGET_COLUMNS["Paid To"]] = paid_to
        row[TARGET_COLUMNS["Acc No."]] = acc_no
        row[TARGET_COLUMNS["Bank"]] = bank_name
        row[TARGET_COLUMNS["Payment Status"]] = payment_status

        to_append.append(CandidateRow(row=row, key=key, source_label="reimbursement"))
        existing_keys.add(key)
        if request_amount_key[0] and request_amount_key[1]:
            existing_request_amounts.add(request_amount_key)

    return (
        existing_data,
        last_row,
        to_append,
        skipped_duplicates,
        skipped_pre_cutoff,
        skipped_incremental,
        source_budget_count,
        source_reimb_count,
        blocked_attachments,
    )


def _build_csv(rows: list[list[str]]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    for row in rows:
        writer.writerow(row)
    return buf.getvalue()


def _run_sync() -> dict[str, Any]:
    (
        existing_data,
        last_row,
        candidates,
        skipped_duplicates,
        skipped_pre_cutoff,
        skipped_incremental,
        source_budget_count,
        source_reimb_count,
        blocked_attachments,
    ) = _extract_new_rows()

    budget_added = 0
    reimbursement_added = 0
    budget_rows: list[list[str]] = []
    reimbursement_rows: list[list[str]] = []

    for candidate in candidates:
        if candidate.source_label == "budget":
            budget_rows.append(candidate.row)
            budget_added += 1
        else:
            reimbursement_rows.append(candidate.row)
            reimbursement_added += 1

    if not candidates:
        return {
            "budget_appended": 0,
            "reimbursement_appended": 0,
            "skipped_duplicates": skipped_duplicates,
            "skipped_pre_cutoff": skipped_pre_cutoff,
            "skipped_incremental": skipped_incremental,
            "source_budget_rows": source_budget_count,
            "source_reimbursement_rows": source_reimb_count,
            "start_row": last_row + 1,
            "append_count": 0,
            "readback_rows": [],
            "blocked_attachments": sorted(blocked_attachments),
        }

    start_row = last_row + 1
    all_rows = budget_rows + reimbursement_rows
    csv_payload = _build_csv(all_rows)
    _run_lark(
        [
            "sheets",
            "+csv-put",
            "--spreadsheet-token",
            SPREADSHEET_TOKEN,
            "--sheet-id",
            SHEET_ID,
            "--start-cell",
            f"A{start_row}",
            "--csv",
            "-",
        ],
        stdin=csv_payload,
    )
    end_row = start_row + len(all_rows) - 1
    _run_lark(
        [
            "sheets",
            "+cells-set-style",
            "--spreadsheet-token",
            SPREADSHEET_TOKEN,
            "--sheet-id",
            SHEET_ID,
            "--range",
            f"C{start_row}:C{end_row}",
            "--number-format",
            "@",
        ]
    )

    _, _, appended_rows_raw = _sheet_csv_get(f"A{start_row}:P{end_row}")

    verification_keys: list[str] = []
    for row in appended_rows_raw:
        request_no = row[TARGET_COLUMNS["Request No."]] if len(row) > TARGET_COLUMNS["Request No."] else ""
        desc = row[TARGET_COLUMNS["Desc"]] if len(row) > TARGET_COLUMNS["Desc"] else ""
        total_payment = _coerce_amount(row[TARGET_COLUMNS["Total Payment"]] if len(row) > TARGET_COLUMNS["Total Payment"] else "")
        paid_to = row[TARGET_COLUMNS["Paid To"]] if len(row) > TARGET_COLUMNS["Paid To"] else ""
        acc_no = row[TARGET_COLUMNS["Acc No."]] if len(row) > TARGET_COLUMNS["Acc No."] else ""
        invoice = row[TARGET_COLUMNS["Invoice"]] if len(row) > TARGET_COLUMNS["Invoice"] else ""
        verification_keys.append(
            _build_key(
                request_no,
                desc,
                total_payment,
                paid_to,
                acc_no,
                _normalize_invoice_for_key(invoice),
            )
        )

    return {
        "budget_appended": budget_added,
        "reimbursement_appended": reimbursement_added,
        "skipped_duplicates": skipped_duplicates,
        "skipped_pre_cutoff": skipped_pre_cutoff,
        "skipped_incremental": skipped_incremental,
        "source_budget_rows": source_budget_count,
        "source_reimbursement_rows": source_reimb_count,
        "start_row": start_row,
        "append_count": len(all_rows),
        "readback_rows": appended_rows_raw,
        "readback_count": len(appended_rows_raw),
        "verification_keys": verification_keys,
        "blocked_attachments": sorted(blocked_attachments),
    }


def main() -> None:
    try:
        result = _run_sync()
    except LarkCliError as exc:
        print("Permission/authorization issue detected")
        print(exc)
        return

    if result["append_count"] == 0:
        print("No new approved rows found to append.")
        print(
            "Budget rows appended: 0, "
            f"Reimbursement rows appended: 0, "
            f"skipped duplicates: {result['skipped_duplicates']}, "
            f"skipped pre-cutoff: {result['skipped_pre_cutoff']}"
        )
        if result["blocked_attachments"]:
            print("Blocked invoice-attachment detail: preview links retained as text and not downloaded.")
            for detail in result["blocked_attachments"][:5]:
                print(f"- {detail}")
            if len(result["blocked_attachments"]) > 5:
                print(f"- ...and {len(result['blocked_attachments']) - 5} more")
        return

    print(
        f"Budget rows appended: {result['budget_appended']}, "
        f"Reimbursement rows appended: {result['reimbursement_appended']}, "
        f"skipped duplicates: {result['skipped_duplicates']}, "
        f"skipped pre-cutoff: {result['skipped_pre_cutoff']}"
    )
    print(f"Readback row count: {result.get('readback_count', 0)}")
    print(f"Appended range: A{result['start_row']}:P{result['start_row'] + result['append_count'] - 1}")

    if result["blocked_attachments"]:
        print("Blocked invoice-attachment detail:")
        for detail in result["blocked_attachments"][:5]:
            print(f"- {detail}")
        if len(result["blocked_attachments"]) > 5:
            print(f"- ...and {len(result['blocked_attachments']) - 5} more")


if __name__ == "__main__":
    main()
