"""Visualizer console panel — per-entity log snippet + data table columns."""
import html
import json
from datetime import datetime

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from app.config import DATA_DIR

router = APIRouter()


# ── Data helpers ────────────────────────────────────────────────────────────────

def _ts(unix_ts) -> str:
    try:
        return datetime.fromtimestamp(unix_ts).strftime("%H:%M:%S")
    except (OSError, OverflowError, ValueError):
        return "??:??:??"


def _event_label(ev: dict) -> str:
    op  = ev.get("operation", "?")
    ds  = ev.get("dataset", "?")
    ts  = _ts(ev.get("txn_timestamp_unix", 0))
    rec = ev.get("after") or ev.get("before") or {}
    mbr = rec.get("member_nbr")
    ident = f" · #{mbr:06d}" if mbr else ""
    return f"{ts}  {op} {ds}{ident}"



def _load_event(event_id: str) -> dict | None:
    events_file = DATA_DIR / "events.jsonl"
    if not events_file.exists():
        return None
    for line in events_file.read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
            if ev.get("event_id") == event_id:
                return ev
        except Exception:
            pass
    return None


def _load_related_events(anchor: dict) -> list[dict]:
    """Return all CDC events from the same DMSII transaction as anchor, in file order.

    Audit files written before txn_id carried across restarts reuse numbers, so
    match on the writing process (process_id) and transaction timestamp as well.
    """
    key = (int(anchor.get("txn_id", -1)), anchor.get("process_id"), anchor.get("txn_timestamp_unix"))
    events_file = DATA_DIR / "events.jsonl"
    if not events_file.exists():
        return []
    result = []
    for line in events_file.read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
            if (int(ev.get("txn_id", -1)), ev.get("process_id"), ev.get("txn_timestamp_unix")) == key:
                result.append(ev)
        except Exception:
            pass
    return result


# ── CSS constants ───────────────────────────────────────────────────────────────

_CARD = (
    "background:var(--surface);border:1px solid var(--border);border-radius:8px;"
    "padding:12px 14px;flex-shrink:0;display:flex;flex-direction:column;"
)
_CARD_TITLE = (
    "font-size:10px;font-weight:700;text-transform:uppercase;"
    "letter-spacing:0.6px;color:var(--text-muted);margin-bottom:8px;flex-shrink:0;"
)
_MONO       = "font-family:'SF Mono','Fira Code',Menlo,monospace;font-size:11px;"
_OP_COLORS  = {
    "CREATE": ("#15803d", "#dcfce7"),
    "MODIFY": ("#2563eb", "#e8f0fb"),
    "DELETE": ("#b91c1c", "#fee2e2"),
}

_COL_W = "320px"   # consistent card width across all columns

# Human-readable display names for dataset identifiers
_DS_DISPLAY = {
    "CFM":          "Customer Master",
    "SAVINGS":      "Savings",
    "LOAN":         "Loan",
    "SAVINGS_HIST": "Savings History",
    "LOAN_HIST":    "Loan History",
}


def _ds_label(dataset: str) -> str:
    return _DS_DISPLAY.get(dataset, dataset)


def _badge(operation: str) -> str:
    fg, bg = _OP_COLORS.get(operation, ("#6b7280", "#f1f5f9"))
    return (
        f'<span style="background:{bg};color:{fg};padding:2px 8px;'
        f'border-radius:4px;font-size:10px;font-weight:700;">'
        f'{html.escape(operation)}</span>'
    )


# ── Card builders ───────────────────────────────────────────────────────────────


def _dollars_f(v) -> str:
    try:
        return f"${float(v):,.2f}"
    except (TypeError, ValueError):
        return str(v)


def _fmt_entity_data(dataset: str, record_addr: int, data: dict) -> str:
    """Human-readable log line from decoded event data (mirrors export_routes fmt functions)."""
    if dataset in ("SAVINGS_HIST", "LOAN_HIST"):
        ts = str(data.get("trn_tm", 0)).zfill(6)
        time_str = f"{ts[:2]}:{ts[2:4]}:{ts[4:6]}"
        seq      = data.get("trans_seq", 0)
        mbr      = data.get("member_nbr", 0)
        acc_type = data.get("account_type", "?")
        acc_id   = data.get("acct_nbr", 0)
        code     = data.get("trn_code", "?")
        trn_dt   = data.get("trn_dt", "?")
        lines = [
            f"HIST   {seq:012d}  Mbr: {mbr:06d}  {acc_type}-{acc_id:03d}"
            f"  {code}  {trn_dt} {time_str}  addr={record_addr}",
            f"  Amount: {_dollars_f(data.get('amt', 0))}"
            f"  Balance After: {_dollars_f(data.get('bal_after', 0))}"
            f"  Teller: {data.get('tel_nbr', '')}",
        ]
        desc = data.get("desc", "")
        if desc:
            lines.append(f"  Desc: {desc}")
        return "\n".join(lines)

    elif dataset == "SAVINGS":
        mbr      = data.get("member_nbr", 0)
        acct_nbr = data.get("acct_nbr", 0)
        status   = data.get("status", "?")
        stype    = data.get("share_type", "?")
        opened   = data.get("opening_dt", "?")
        rate     = data.get("interest_rate", 0)
        last_act = data.get("dt_last_act", "")
        lines = [
            f"SAVINGS {mbr:06d}-{acct_nbr:03d}  [{status}]  {stype}  Opened: {opened}  addr={record_addr}",
            f"  Balance: {_dollars_f(data.get('balance', 0))}"
            f"  Avail: {_dollars_f(data.get('avail_balance', 0))}"
            f"  Min: {_dollars_f(data.get('minimum_balance', 0))}",
            f"  Rate: {rate / 100:.2f}%  YTD Int: {_dollars_f(data.get('ytd_int', 0))}"
            + (f"  Last Activity: {last_act}" if last_act else ""),
        ]
        return "\n".join(lines)

    elif dataset == "LOAN":
        mbr      = data.get("member_nbr", 0)
        acct_nbr = data.get("acct_nbr", 0)
        status   = data.get("status", "?")
        ltype    = data.get("loan_type", "?")
        opened   = data.get("opening_dt", "?")
        rate     = data.get("interest_rate", 0)
        freq_map = {"M": "Monthly", "B": "Bi-weekly", "W": "Weekly"}
        freq = freq_map.get(str(data.get("pmt_freq", "")), str(data.get("pmt_freq", "")))
        lines = [
            f"LOAN   {mbr:06d}-{acct_nbr:03d}  [{status}]  {ltype}  Opened: {opened}  addr={record_addr}",
            f"  Original: {_dollars_f(data.get('orig_amt', 0))}"
            f"  Balance: {_dollars_f(data.get('cur_bal', 0))}",
            f"  Rate: {rate / 100:.2f}%  Payment: {_dollars_f(data.get('pmt_amt', 0))} {freq}",
        ]
        next_due = data.get("next_due_dt", "")
        if next_due:
            lines.append(f"  Next Due: {next_due}  Days Past Due: {data.get('days_past_due', 0)}")
        return "\n".join(lines)

    elif dataset == "CFM":
        mbr    = data.get("member_nbr", 0)
        status = data.get("status", "?")
        ctype  = data.get("cust_type", "?")
        opened = data.get("dt_opened", "?")
        last   = data.get("last_name", "")
        first  = data.get("first_name", "")
        middle = data.get("middle_name", "")
        name   = last + (f", {first}" if first else "")
        if middle:
            name += f" {middle}"
        lines = [
            f"CFM    #{mbr:06d}  [{status}]  {ctype}  Opened: {opened}  addr={record_addr}",
            f"  {name}",
        ]
        addr = "  ".join(filter(None, [data.get("addr_line_1", ""), data.get("addr_line_2", "")]))
        city  = data.get("city", "")
        if addr or city:
            lines.append(f"  {addr}  {city} {data.get('state','')} {data.get('zip','')}".rstrip())
        return "\n".join(lines)

    else:
        return f"{dataset}  addr={record_addr}"


def _entity_log_card(event: dict) -> str:
    """Snippet card showing the human-readable log format above each entity table."""
    dataset    = event.get("dataset", "?")
    operation  = event.get("operation", "?")
    record_addr = event.get("record_addr", 0)

    if operation in ("CREATE", "DELETE"):
        data = event.get("after") if operation == "CREATE" else event.get("before")
        body_text = _fmt_entity_data(dataset, record_addr, data or {})
    else:  # MODIFY
        before = event.get("before") or {}
        after  = event.get("after")  or {}
        body_text = (
            "BEFORE:\n" + _fmt_entity_data(dataset, record_addr, before)
            + "\n\nAFTER:\n" + _fmt_entity_data(dataset, record_addr, after)
        )

    return (
        f'<div style="{_CARD}width:{_COL_W};">'
        f'<div style="{_CARD_TITLE}">{html.escape(_ds_label(dataset))} Log</div>'
        f'<pre style="{_MONO}font-size:10.5px;line-height:1.55;margin:0;white-space:pre-wrap;'
        f'color:var(--text);">{html.escape(body_text)}</pre>'
        f'</div>'
    )


def _entity_data_card(event: dict) -> str:
    """Decoded before/after field table for one entity."""
    dataset   = event.get("dataset", "?")
    operation = event.get("operation", "?")
    before    = event.get("before") or {}
    after     = event.get("after")  or {}
    changed   = {k for k in after if before.get(k) != after[k]} if (before and after) else set()

    sections = []

    if before:
        rows = "".join(
            f'<tr>'
            f'<td style="padding:2px 8px 2px 0;font-size:11px;color:var(--text-muted);white-space:nowrap;">{html.escape(str(k))}</td>'
            f'<td style="padding:2px 0;{_MONO}font-size:11px;">{html.escape(str(v))}</td>'
            f'</tr>'
            for k, v in before.items()
        )
        sections.append(
            '<div style="margin-bottom:10px;">'
            '<div style="font-size:10px;font-weight:600;color:#c2410c;margin-bottom:4px;">BEFORE</div>'
            f'<table style="border:none;background:none;border-collapse:collapse;">{rows}</table>'
            '</div>'
        )

    if after:
        rows = "".join(
            f'<tr>'
            f'<td style="padding:2px 8px 2px 0;font-size:11px;color:var(--text-muted);white-space:nowrap;">{html.escape(str(k))}</td>'
            f'<td style="padding:2px 0;{_MONO}font-size:11px;{"font-weight:600;color:#2563eb;" if k in changed else ""}">{html.escape(str(v))}</td>'
            f'</tr>'
            for k, v in after.items()
        )
        sections.append(
            '<div>'
            '<div style="font-size:10px;font-weight:600;color:#15803d;margin-bottom:4px;">AFTER</div>'
            f'<table style="border:none;background:none;border-collapse:collapse;">{rows}</table>'
            '</div>'
        )

    body = "".join(sections) or '<span style="color:var(--text-muted);font-size:11px;">no data</span>'

    return (
        f'<div style="{_CARD}width:{_COL_W};">'
        f'<div style="{_CARD_TITLE}">'
        f'{html.escape(_ds_label(dataset))} Data&nbsp;&nbsp;{_badge(operation)}'
        f'</div>'
        + body +
        f'</div>'
    )


def _cdc_json_card(event: dict) -> str:
    """The full CDC event as formatted JSON."""
    return (
        f'<div style="{_CARD}width:{_COL_W};">'
        f'<div style="{_CARD_TITLE}">CDC Event JSON</div>'
        f'<pre style="{_MONO}font-size:10.5px;line-height:1.65;margin:0;white-space:pre-wrap;'
        f'color:var(--text);">{html.escape(json.dumps(event, indent=2))}</pre>'
        f'</div>'
    )


def _fields_table_card(event: dict) -> str:
    """Before / after field comparison table for the selected event."""
    dataset    = event.get("dataset", "?")
    before     = event.get("before") or {}
    after      = event.get("after")  or {}
    all_fields = sorted(set(list(before.keys()) + list(after.keys())))
    has_before = bool(before)
    has_after  = bool(after)

    th = (
        "padding:3px 10px;text-align:left;font-size:10px;font-weight:600;"
        "color:var(--text-muted);text-transform:uppercase;"
        "border-bottom:1px solid var(--border);white-space:nowrap;"
    )
    thead = f'<th style="{th}">Field</th>'
    if has_before:
        thead += f'<th style="{th}color:#c2410c;">Before</th>'
    if has_after:
        thead += f'<th style="{th}color:#15803d;">After</th>'

    body_rows = []
    for field in all_fields:
        bv = before.get(field, "")
        av = after.get(field, "")
        changed = has_before and has_after and bv != av
        bg  = "background:rgba(37,99,235,0.04);" if changed else ""
        tdb = f"padding:3px 10px;font-size:11px;{bg}"
        cells = f'<td style="{tdb}color:var(--text-muted);white-space:nowrap;">{html.escape(field)}</td>'
        if has_before:
            bv_s = html.escape(str(bv)) if bv != "" else '<span style="color:var(--border)">—</span>'
            cells += f'<td style="{tdb}{_MONO}{"text-decoration:line-through;" if changed else ""}">{bv_s}</td>'
        if has_after:
            av_s = html.escape(str(av)) if av != "" else '<span style="color:var(--border)">—</span>'
            cells += f'<td style="{tdb}{_MONO}{"font-weight:700;color:#2563eb;" if changed else ""}">{av_s}</td>'
        body_rows.append(f'<tr>{cells}</tr>')

    table_html = (
        f'<table style="width:100%;border:none;background:none;border-collapse:collapse;">'
        f'<thead><tr>{thead}</tr></thead>'
        f'<tbody>{"".join(body_rows)}</tbody>'
        f'</table>'
    ) if all_fields else '<span style="color:var(--text-muted);font-size:11px;">no fields</span>'

    return (
        f'<div style="{_CARD}width:{_COL_W};">'
        f'<div style="{_CARD_TITLE}">Fields — {html.escape(_ds_label(dataset))}</div>'
        + table_html +
        f'</div>'
    )


def _down_arrow_row(n: int) -> str:
    cell = (
        f'<div style="width:{_COL_W};flex-shrink:0;text-align:center;'
        f'color:var(--text-muted);font-size:18px;line-height:1;padding:5px 0;">&#x2193;</div>'
    )
    return (
        '<div style="display:flex;flex-direction:row;gap:16px;min-width:max-content;">'
        + cell * n +
        '</div>'
    )


def _h_arrow() -> str:
    return (
        '<div style="display:flex;align-items:center;align-self:center;flex-shrink:0;padding:0 16px;">'
        '<svg width="48" height="20" viewBox="0 0 48 20" xmlns="http://www.w3.org/2000/svg">'
        '<line x1="0" y1="10" x2="36" y2="10" stroke="#2563eb" stroke-width="3"/>'
        '<polygon points="36,4 48,10 36,16" fill="#2563eb"/>'
        '</svg>'
        '</div>'
    )


# ── Routes ──────────────────────────────────────────────────────────────────────

@router.get("/console/visualizer", response_class=HTMLResponse)
async def console_visualizer():
    events_file = DATA_DIR / "events.jsonl"
    events = []
    if events_file.exists():
        lines = [l.strip() for l in events_file.read_text().splitlines() if l.strip()]
        for line in reversed(lines[-200:]):
            try:
                events.append(json.loads(line))
            except Exception:
                pass

    if not events:
        return HTMLResponse(
            '<p style="color:var(--text-muted);font-size:12px;padding:8px 0;">'
            'No events yet — is the datastream running?</p>'
        )

    opts = ['<option value="">— choose an event —</option>']
    for ev in events:
        eid   = html.escape(ev.get("event_id", ""))
        label = html.escape(_event_label(ev))
        opts.append(f'<option value="{eid}">{label}</option>')

    return HTMLResponse(
        '<div style="flex-shrink:0;padding:8px 0 10px;">'
        '<label style="font-size:11px;font-weight:600;color:var(--text-muted);'
        'text-transform:uppercase;letter-spacing:0.4px;display:block;margin-bottom:6px;">'
        'CDC Event</label>'
        '<select name="event_id"'
        ' style="font-size:12px;padding:6px 10px;border:1px solid var(--border);'
        'border-radius:6px;background:var(--surface);color:var(--text);min-width:460px;"'
        ' hx-get="/console/visualizer/detail"'
        ' hx-trigger="change"'
        ' hx-target="#viz-detail"'
        ' hx-include="this">'
        + "\n".join(opts) +
        '</select>'
        '</div>'
        '<div id="viz-detail" style="flex:1;overflow-y:auto;overflow-x:auto;padding-bottom:8px;"></div>'
    )


@router.get("/console/visualizer/detail", response_class=HTMLResponse)
async def console_visualizer_detail(event_id: str = ""):
    if not event_id:
        return HTMLResponse("")

    anchor = _load_event(event_id)
    if not anchor:
        return HTMLResponse('<p style="color:var(--red);font-size:12px;">Event not found.</p>')

    # All events that belong to this DMSII transaction
    related = _load_related_events(anchor) or [anchor]

    snippets  = []
    raw_cards = []
    for ev in related:
        snippets.append(_entity_log_card(ev))
        raw_cards.append(_entity_data_card(ev))

    n = len(related)

    def _row(cells):
        return (
            '<div style="display:flex;flex-direction:row;gap:16px;min-width:max-content;">'
            + "".join(cells) + '</div>'
        )

    # Left section: audit row → ↓ → data row, wrapped in "Core Transactions" group
    left_inner = (
        '<div style="display:flex;flex-direction:column;gap:0;">'
        + _row(snippets)
        + _down_arrow_row(n)
        + _row(raw_cards)
        + '</div>'
    )
    left = (
        '<div style="flex-shrink:0;align-self:flex-start;border:2px solid var(--accent);'
        'border-radius:10px;padding:12px 14px;position:relative;">'
        '<div style="position:absolute;top:-10px;left:12px;'
        'background:var(--surface);padding:0 6px;'
        'font-size:10px;font-weight:700;text-transform:uppercase;letter-spacing:0.6px;'
        'color:var(--accent);">Core Transactions</div>'
        + left_inner +
        '</div>'
    )

    # Right section: CDC JSON on top, fields table below
    right_inner = (
        '<div style="display:flex;flex-direction:column;gap:16px;">'
        + _cdc_json_card(anchor)
        + _fields_table_card(anchor)
        + '</div>'
    )
    right = (
        '<div style="flex-shrink:0;align-self:flex-start;border:2px solid var(--accent);'
        'border-radius:10px;padding:12px 14px;position:relative;">'
        '<div style="position:absolute;top:-10px;left:12px;'
        'background:var(--surface);padding:0 6px;'
        'font-size:10px;font-weight:700;text-transform:uppercase;letter-spacing:0.6px;'
        'color:var(--accent);">Datastream Output</div>'
        + right_inner +
        '</div>'
    )

    return HTMLResponse(
        '<div style="display:flex;flex-direction:row;align-items:flex-start;'
        'gap:0;min-width:max-content;padding:12px 0 8px;">'
        + left
        + _h_arrow()
        + right
        + '</div>'
    )
