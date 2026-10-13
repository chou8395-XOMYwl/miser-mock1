"""DMSII file inspection page."""
import html
import json
import struct
from datetime import datetime
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from app.config import OUTPUT_DIR, DATA_DIR
from shared.dmsii.constants import (
    MEMBER_RECORD_SIZE, SHARE_RECORD_SIZE, LOAN_RECORD_SIZE, TRANSACTION_RECORD_SIZE,
    AUDIT_BLOCK_BYTES, AUDIT_BLOCK_HEADER_SIZE, AuditRecordType, DatasetID,
)
from shared.dmsii.encoding import decode_burroughs_real, decode_aa

router = APIRouter()
templates = Jinja2Templates(directory="templates")

def _dollars(cents: int) -> str:
    return f"${cents // 100:,}.{cents % 100:02d}"


def _addr(offset) -> str:
    return f"  addr={offset}" if offset is not None else ""


def _fmt_member(m, offset=None) -> str:
    name = m.last_name + (f", {m.first_name}" if m.first_name else "")
    if m.middle_name:
        name += f" {m.middle_name}"
    lines = [
        f"CFM    #{m.member_nbr:06d}  [{m.status.value}]  {m.cust_type}  Opened: {m.dt_opened}{_addr(offset)}",
        f"  {name}",
    ]
    addr = "  ".join(filter(None, [m.addr_line_1, m.addr_line_2]))
    if addr or m.city:
        lines.append(f"  {addr}  {m.city} {m.state} {m.zip}".rstrip())
    info = []
    if m.tax_id_nbr:
        info.append(f"TaxID: ***-**-{m.tax_id_nbr[-4:]}")
    if m.birth_date:
        info.append(f"DOB: {m.birth_date}")
    if m.phone_home:
        info.append(f"Phone: {m.phone_home}")
    if m.email:
        info.append(f"Email: {m.email}")
    if info:
        lines.append("  " + "  |  ".join(info))
    return "\n".join(lines)


def _fmt_share(s, offset=None) -> str:
    lines = [
        f"SAVINGS {s.member_nbr:06d}-{s.acct_nbr:03d}  [{s.status.value}]  {s.share_type.value}  Opened: {s.opening_dt}{_addr(offset)}",
        f"  Balance: {_dollars(s.balance)}  Avail: {_dollars(s.avail_balance)}  Min: {_dollars(s.minimum_balance)}",
        f"  Rate: {s.interest_rate / 100:.2f}%  YTD Int: {_dollars(s.ytd_int)}"
        + (f"  Last Activity: {s.dt_last_act}" if s.dt_last_act else ""),
    ]
    return "\n".join(lines)


def _fmt_loan(l, offset=None) -> str:
    freq = {"M": "Monthly", "B": "Bi-weekly", "W": "Weekly"}.get(l.pmt_freq.value, l.pmt_freq.value)
    lines = [
        f"LOAN   {l.member_nbr:06d}-{l.acct_nbr:03d}  [{l.status.value}]  {l.loan_type.value}  Opened: {l.opening_dt}{_addr(offset)}",
        f"  Original: {_dollars(l.orig_amt)}  Balance: {_dollars(l.cur_bal)}",
        f"  Rate: {l.interest_rate / 100:.2f}%  Payment: {_dollars(l.pmt_amt)} {freq}",
    ]
    if l.next_due_dt:
        lines.append(f"  Next Due: {l.next_due_dt}  Days Past Due: {l.days_past_due}")
    return "\n".join(lines)


def _fmt_txn(t, offset=None) -> str:
    ts = f"{t.trn_tm:06d}"
    time_str = f"{ts[:2]}:{ts[2:4]}:{ts[4:6]}"
    lines = [
        f"HIST   {t.trans_seq:012d}  Mbr: {t.member_nbr:06d}  {t.account_type.value}-{t.acct_nbr:03d}"
        f"  {t.trn_code.value}  {t.trn_dt} {time_str}{_addr(offset)}",
        f"  Amount: {_dollars(t.amt)}  Balance After: {_dollars(t.bal_after)}  Teller: {t.tel_nbr}",
    ]
    if t.desc:
        lines.append(f"  Desc: {t.desc}")
    return "\n".join(lines)


def _image_annotation(ds_id: int, image_bytes: bytes) -> str:
    """Decode embedded record bytes into a compact field summary."""
    try:
        from app.dmsii.record import (
            unpack_member, unpack_share, unpack_loan, unpack_transaction,
        )
        ds = DatasetID(ds_id)
        if ds == DatasetID.CFM:
            m = unpack_member(image_bytes)
            if m:
                return (f"#{m.member_nbr:06d} · {m.last_name}, {m.first_name}"
                        f" · {m.cust_type} · {m.status.value} · opened {m.dt_opened}")
        elif ds == DatasetID.SAVINGS:
            s = unpack_share(image_bytes)
            if s:
                return (f"{s.member_nbr:06d}-{s.acct_nbr:04d} · {s.share_type.value}"
                        f" · {s.status.value} · bal=${s.balance / 100:,.2f}")
        elif ds == DatasetID.LOAN:
            l = unpack_loan(image_bytes)
            if l:
                return (f"{l.member_nbr:06d}-{l.acct_nbr:04d} · {l.loan_type.value}"
                        f" · {l.status.value} · bal=${l.cur_bal / 100:,.2f}")
        elif ds in (DatasetID.SAVINGS_HIST, DatasetID.LOAN_HIST):
            t = unpack_transaction(image_bytes)
            if t:
                return (f"seq={t.trans_seq} · {t.trn_code.value}"
                        f" · amt=${t.amt / 100:,.2f} · bal_after=${t.bal_after / 100:,.2f}")
    except Exception:
        pass
    return ""


def _decode_audit(data: bytes) -> str:
    """Decode a MISER_AUDIT_NNNN binary file into annotated HTML."""
    _DS_NAME = {ds.value: ds.name for ds in DatasetID}
    _ANNOT_STYLE = (
        "color:#6b7280;font-style:italic;"
        "background:rgba(107,114,128,0.08);border-radius:3px;padding:0 4px;"
    )
    parts = []

    def _line(text: str) -> None:
        parts.append(html.escape(text) + "\n")

    def _annot(text: str) -> None:
        parts.append(
            f'         └─ <span style="{_ANNOT_STYLE}">({html.escape(text)})</span>\n'
        )

    for block_start in range(0, len(data), AUDIT_BLOCK_BYTES):
        block = data[block_start:block_start + AUDIT_BLOCK_BYTES]
        if len(block) < AUDIT_BLOCK_HEADER_SIZE:
            break

        absn        = int(decode_burroughs_real(block[0:6]))
        afn         = struct.unpack(">H", block[6:8])[0]
        block_seq   = struct.unpack(">H", block[8:10])[0]
        rec_count   = struct.unpack(">H", block[10:12])[0]
        blk_ts      = decode_burroughs_real(block[12:18])
        data_len    = struct.unpack(">H", block[18:20])[0]

        try:
            blk_ts_str = datetime.fromtimestamp(blk_ts).strftime("%Y-%m-%d %H:%M:%S")
        except (OSError, OverflowError, ValueError):
            blk_ts_str = "unknown"

        _line(f"── BLOCK {block_seq}  ABSN={absn}  AFN={afn}"
              f"  {rec_count} record(s)  {blk_ts_str} ──")

        pos = AUDIT_BLOCK_HEADER_SIZE
        end = AUDIT_BLOCK_HEADER_SIZE + data_len

        while pos < end:
            if pos + 10 > end:
                break

            rtype_byte = block[pos]
            total_len  = struct.unpack(">H", block[pos + 1:pos + 3])[0]
            if total_len == 0:
                break
            rec_ts = decode_burroughs_real(block[pos + 4:pos + 10])

            try:
                ts_str = datetime.fromtimestamp(rec_ts).strftime("%H:%M:%S")
            except (OSError, OverflowError, ValueError):
                ts_str = "??:??:??"

            try:
                rtype_name = AuditRecordType(rtype_byte).name
            except ValueError:
                rtype_name = f"0x{rtype_byte:02x}"

            payload = block[pos + 10:pos + total_len]

            if rtype_name in ("BTR", "ETR") and len(payload) >= 10:
                txn_id = int(decode_burroughs_real(payload[0:6]))
                pid    = struct.unpack(">I", payload[6:10])[0]
                _line(f"  {ts_str}  {rtype_name:<5}  txn={txn_id}  pid={pid}")

            elif rtype_name in ("BIO", "DSM") and len(payload) >= 12:
                ds_id    = decode_aa(payload[0:6])
                rec_addr = decode_aa(payload[6:12])
                nb       = len(payload) - 12
                ds_name  = _DS_NAME.get(ds_id, str(ds_id))
                _line(f"  {ts_str}  {rtype_name:<5}  dataset={ds_name}"
                      f"  addr={rec_addr}  ({nb} data bytes)")
                note = _image_annotation(ds_id, payload[12:])
                if note:
                    _annot(note)

            elif rtype_name == "QP" and len(payload) >= 10:
                qp_absn  = int(decode_burroughs_real(payload[0:6]))
                pending  = struct.unpack(">I", payload[6:10])[0]
                _line(f"  {ts_str}  {rtype_name:<5}  absn={qp_absn}  pending_txns={pending}")

            else:
                _line(f"  {ts_str}  {rtype_name:<5}  ({len(payload)} bytes)")

            pos += total_len

        _line("")

    return "".join(parts).rstrip()


def _hexdump(data: bytes, width: int = 16) -> str:
    if not data:
        return "(empty)"
    lines = []
    for i in range(0, len(data), width):
        chunk = data[i:i + width]
        hex_part = " ".join(f"{b:02x}" for b in chunk)
        asc_part = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        lines.append(f"{i:08x}  {hex_part:<{width * 3}}  |{asc_part}|")
    return "\n".join(lines)

_DATASETS = [
    ("MISER_CFM_DATA",      MEMBER_RECORD_SIZE,      "Customer Master (CFM-)"),
    ("MISER_SAVINGS_DATA",  SHARE_RECORD_SIZE,        "Savings (S-)"),
    ("MISER_LOAN_DATA",     LOAN_RECORD_SIZE,         "Loan (L-)"),
    ("MISER_SAVINGS_HIST",  TRANSACTION_RECORD_SIZE,  "Savings History (SH-)"),
    ("MISER_LOAN_HIST",     TRANSACTION_RECORD_SIZE,  "Loan History (LH-)"),
]


_PRE = '<pre style="font-size:11px;font-family:\'SF Mono\',\'Fira Code\',Menlo,monospace;color:var(--text);line-height:1.6;margin:0;">'
_EMPTY = '<p style="color:var(--text-muted);font-size:12px;padding:8px 0;">(no records yet)</p>'


@router.get("/console/file/{dataset}", response_class=HTMLResponse)
async def console_file(request: Request, dataset: str):
    store = request.app.state.store

    if dataset == "member":
        records = sorted(store.members.values(), key=lambda m: m.member_nbr)
        text = "\n\n".join(
            _fmt_member(m, store._member_offsets.get(m.member_nbr)) for m in records
        ) if records else None

    elif dataset == "share":
        records = sorted(store.shares.values(), key=lambda s: (s.member_nbr, s.acct_nbr))
        text = "\n\n".join(
            _fmt_share(s, store._share_offsets.get((s.member_nbr, s.acct_nbr))) for s in records
        ) if records else None

    elif dataset == "loan":
        records = sorted(store.loans.values(), key=lambda l: (l.member_nbr, l.acct_nbr))
        text = "\n\n".join(
            _fmt_loan(l, store._loan_offsets.get((l.member_nbr, l.acct_nbr))) for l in records
        ) if records else None

    elif dataset == "transaction":
        records = sorted(store.transactions, key=lambda t: t.trans_seq)
        text = "\n\n".join(
            _fmt_txn(t, store._hist_offsets.get(t.trans_seq)) for t in records
        ) if records else None

    elif dataset == "audit":
        audit_files = sorted(OUTPUT_DIR.glob("MISER_AUDIT_[0-9][0-9][0-9][0-9]"))
        path = audit_files[-1] if audit_files else None
        if not path or path.stat().st_size == 0:
            return HTMLResponse(_EMPTY)
        return HTMLResponse(f"{_PRE}{_decode_audit(path.read_bytes())}</pre>")

    elif dataset == "events":
        events_file = DATA_DIR / "events.jsonl"
        if not events_file.exists():
            return HTMLResponse(
                '<p style="color:var(--text-muted);font-size:12px;padding:8px 0;">'
                "No events yet — is the datastream running?</p>"
            )
        raw_lines = [l for l in events_file.read_text().splitlines() if l.strip()]
        if not raw_lines:
            return HTMLResponse(_EMPTY)
        recent = list(reversed(raw_lines[-100:]))  # newest first, cap at 100
        parts = []
        for line in recent:
            try:
                parts.append(html.escape(json.dumps(json.loads(line), indent=2)))
            except Exception:
                continue
        if not parts:
            return HTMLResponse(_EMPTY)
        sep = "\n" + html.escape("─" * 55) + "\n"
        return HTMLResponse(f"{_PRE}{sep.join(parts)}</pre>")

    else:
        return HTMLResponse(_EMPTY)

    if text is None:
        return HTMLResponse(_EMPTY)
    return HTMLResponse(f"{_PRE}{html.escape(text)}</pre>")


@router.get("/console/dmsii", response_class=HTMLResponse)
async def console_dmsii(request: Request):
    store = request.app.state.store
    dataset_info = []
    for filename, rec_size, label in _DATASETS:
        path = OUTPUT_DIR / filename
        if path.exists():
            size = path.stat().st_size
            count = size // rec_size
        else:
            size, count = 0, 0
        dataset_info.append({"filename": filename, "label": label, "size": size, "count": count})

    audit_files = sorted(OUTPUT_DIR.glob("MISER_AUDIT_[0-9][0-9][0-9][0-9]"))
    audit_info = [{"filename": p.name, "size": p.stat().st_size} for p in audit_files]

    return templates.TemplateResponse(
        request, "console_dmsii.html",
        {"datasets": dataset_info, "audit_files": audit_info,
         "output_dir": str(OUTPUT_DIR), "counts": store.counts()},
    )


@router.get("/export", response_class=HTMLResponse)
async def export_status(request: Request):
    store = request.app.state.store

    dataset_info = []
    for filename, rec_size, label in _DATASETS:
        path = OUTPUT_DIR / filename
        if path.exists():
            size = path.stat().st_size
            count = size // rec_size
        else:
            size, count = 0, 0
        dataset_info.append({
            "filename": filename,
            "label":    label,
            "size":     size,
            "count":    count,
        })

    audit_files = sorted(OUTPUT_DIR.glob("MISER_AUDIT_[0-9][0-9][0-9][0-9]"))
    audit_info = [
        {"filename": p.name, "size": p.stat().st_size}
        for p in audit_files
    ]

    return templates.TemplateResponse(
        request, "export.html",
        {
            "datasets":    dataset_info,
            "audit_files": audit_info,
            "output_dir":  str(OUTPUT_DIR),
            "counts":      store.counts(),
        },
    )
