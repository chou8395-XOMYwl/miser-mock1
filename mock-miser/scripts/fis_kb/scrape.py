"""Build a CSV knowledge base from the public FIS Miser help (RCIF section).

Outputs (docs/fis_reference/):
  datasets.csv            one row per RCIF dataset
  fields.csv              one row per dataset field (size, type, flags, BI column, ...)
  transactions.csv        one row per RCIF transaction (keys, type, modes, ...)
  transaction_fields.csv  one row per transaction index (input field -> database field)

Raw pages are cached outside the repo (FISKB_CACHE, default %TEMP%/fiskb/raw) because they
are FIS content. Requests are sequential with a delay. Re-runs use the cache.

    python scripts/fis_kb/scrape.py [--datasets CFM,CFMHS] [--no-transactions]
"""
import argparse
import csv
import html
import os
import re
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

BASE = "https://secure.fidelityifs.com/miserhelp/MISERhelp_Hub/"
DATABASE_PAGE = "24025.htm"       # RCIF > Database
TRANSACTIONS_PAGE = "24092.htm"   # RCIF > Transactions > RCIF Transactions
DELAY_S = 0.7
ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs" / "fis_reference"
CACHE = Path(os.environ.get("FISKB_CACHE", Path(tempfile.gettempdir()) / "fiskb" / "raw"))


def fetch(page: str) -> str:
    path = CACHE / page
    if path.exists():
        return path.read_text(encoding="utf-8")
    req = urllib.request.Request(BASE + page, headers={"User-Agent": "captech-miser-poc-kb/1.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        text = resp.read().decode(resp.headers.get_content_charset() or "utf-8", errors="replace")
    CACHE.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    time.sleep(DELAY_S)
    return text


def clean(fragment: str) -> str:
    fragment = re.sub(r"(?i)<br\s*/?>", " / ", fragment)
    fragment = re.sub(r"<[^>]+>", "", fragment)
    return re.sub(r"\s+", " ", html.unescape(fragment)).strip()


def body(page_html: str) -> str:
    start = page_html.find("<body")
    text = page_html[start:] if start >= 0 else page_html
    return re.sub(r"(?is)<(script|style)\b.*?</\1>", "", text)


def links(fragment: str) -> list[tuple[str, str]]:
    return [(m.group(1), clean(m.group(2)))
            for m in re.finditer(r'<a[^>]+href="(\d+\.htm)[^"]*"[^>]*>(.*?)</a>', fragment, re.S)]


def tables(fragment: str) -> list[list[list[str]]]:
    """Every <table> as rows of raw cell HTML."""
    out = []
    for t in re.finditer(r"(?is)<table\b.*?</table>", fragment):
        rows = [re.findall(r"(?is)<td\b[^>]*>(.*?)</td>", r) for r in re.findall(r"(?is)<tr\b.*?</tr>", t.group(0))]
        out.append([r for r in rows if r])
    return out


def heading(page_html: str) -> str:
    m = re.search(r"(?is)<h\d[^>]*>(.*?)</h\d>", body(page_html))
    return clean(m.group(1)) if m else ""


NAME_RE = re.compile(r"^(?P<name>[A-Z0-9][A-Z0-9-]*?)\s*(?:\{(?P<occurs>[^}]*)\})?\s*(?:\((?P<num>\d+)\))?$")
SIZE_RE = re.compile(r"^(?P<size>\d+(?:[.,]\d+)?)\s+(?P<type>[A-Z]{1,3})\b")


def split_name(text: str) -> dict:
    m = NAME_RE.match(text.strip())
    if not m:
        return {"name": text.strip(), "occurs": "", "number": ""}
    return {"name": m["name"], "occurs": m["occurs"] or "", "number": m["num"] or ""}


def parse_field(page: str, page_html: str) -> dict:
    """A field page: heading, a size/flags table, description paragraphs, a BI table."""
    b = body(page_html)
    row = {**split_name(heading(page_html)), "size": "", "type": "", "changeable": "",
           "history": "", "description": "", "bi_table": "", "bi_field": "", "page": page}
    head = re.search(r"(?is)</h\d>", b)
    rest = b[head.end():] if head else b
    first = tables(rest)[:1]
    if first:
        cells = [clean(c) for r in first[0] for c in r]
        for c in cells:
            m = SIZE_RE.match(c)
            if m and not row["size"]:
                row["size"], row["type"] = m["size"], m["type"]
            elif re.search(r"(?i)changeable", c):
                row["changeable"] = c
            elif re.search(r"(?i)history", c):
                row["history"] = c
    bi_at = rest.find("Business Intelligence Reference")
    desc_part = rest[:bi_at] if bi_at >= 0 else rest
    desc_part = re.sub(r"(?is)<table\b.*?</table>", "", desc_part, count=1)
    paras = [clean(m.group(2)) for m in re.finditer(
        r'(?is)<(p|li) class="(?:bodytext|tablebodytext|indent|note|bullet\w*|listbullet\w*|p)"[^>]*>(.*?)</\1>', desc_part)]
    row["description"] = " ".join(p for p in paras if p)
    if bi_at >= 0:
        bi = rest[bi_at:]
        for label, key in (("Table Name:", "bi_table"), ("Field Name:", "bi_field")):
            m = re.search(re.escape(label) + r".*?</td>\s*<td[^>]*>(.*?)</td>", bi, re.S)
            if m:
                row[key] = clean(m.group(1))
    return row


def parse_datasets() -> list[dict]:
    rows = []
    for href, text in links(body(fetch(DATABASE_PAGE))):
        m = re.match(r"^(?P<title>.+?)\s*\((?P<prefix>[A-Z0-9]+-)\)\s*dataset$", text)
        if m:
            rows.append({"prefix": m["prefix"], "title": m["title"], "page": href})
    return rows


def parse_dataset_fields(ds: dict) -> list[dict]:
    seen, out = set(), []
    for href, text in links(body(fetch(ds["page"]))):
        if not text.startswith(ds["prefix"]) or href in seen:
            continue
        seen.add(href)
        out.append({"dataset": ds["prefix"].rstrip("-"), "toc_text": text, **parse_field(href, fetch(href))})
    return out


TXN_ATTRS = {"Application codes": "app_codes", "Supv override": "supv_override",
             "Transaction keys": "keys", "Funds types": "funds_types", "Stmt desc codes": "stmt_desc_codes",
             "Reason codes": "reason_codes", "Modes": "modes", "Transaction type": "txn_type"}


INDEX_RE = re.compile(r"\(?\bIndex(?:es)?\s+([\w.]+(?:\s*[–-]\s*[\w.]+)?)\)?")
REQ_RE = re.compile(r"(?i)^(required|optional|system[- ]filled|dependent|display\w*|conditional\w*|protected)\b")


def _index_row(cells: list[str]) -> dict | None:
    """One screen-field row, or None. Layouts seen: "Index 8 | <db><br><input> | Required | 40 AN",
    "ACTION<br>Index 1 | ...", "ACTION (Index 1) | ...", "SET FLAG (Indexes 3–6) | ...",
    and label-only rows such as "LINE CD | CFM-LINE-CD{1-5} (79) | Required | 1 AN"."""
    texts = [clean(c) for c in cells]
    mi = INDEX_RE.search(texts[0]) if texts else None
    req_i = next((i for i, t in enumerate(texts[1:], 1) if REQ_RE.match(t)), None)
    size_i = next((i for i, t in enumerate(texts[1:], 1) if SIZE_RE.match(t)), None)
    if not mi and not (len(texts) >= 3 and (req_i or size_i)):
        return None
    # The field cell sits between the label and the requirement: "<database field(s)><br><screen input>".
    field_i = 1 if (req_i or size_i or 99) > 1 else None
    parts = [p.strip() for p in texts[field_i].split(" / ") if p.strip()] if field_i else []
    db, inputs = parts[:-1], parts[-1:]
    if len(parts) == 1 and not parts[0].startswith("ICF-"):  # screen inputs are ICF-*; a lone name is a db field
        db, inputs = parts, []
    size = SIZE_RE.match(texts[size_i]) if size_i else None
    return {
        "index": mi.group(1) if mi else "",
        "screen_label": (texts[0][:mi.start()] if mi else texts[0]).strip(" /"),
        "db_fields": "; ".join(db), "input_field": "; ".join(inputs),
        "requirement": texts[req_i] if req_i else "",
        "size": size["size"] if size else "", "type": size["type"] if size else "",
    }


def parse_transaction(page: str, page_html: str) -> tuple[dict, list[dict]]:
    """A transaction page: an attribute table, then one small table per screen index."""
    title = heading(page_html)
    m = re.match(r"^(?P<name>.+?)\s*\((?P<code>[A-Z0-9()x]+)\)$", title)
    txn = {"code": m["code"] if m else "", "name": m["name"] if m else title, "page": page,
           **{v: "" for v in TXN_ATTRS.values()}, "description": ""}
    b = body(page_html)
    head = re.search(r"(?is)</h\d>", b)
    b = b[head.end():] if head else b
    spans = [(t.start(), t.end(), t.group(0)) for t in re.finditer(r"(?is)<table\b.*?</table>", b)]
    first_table = spans[0][0] if spans else len(b)
    intro = [clean(p) for p in re.findall(r'(?is)<p class="bodytext"[^>]*>(.*?)</p>', b[:first_table])]
    txn["description"] = " ".join(p for p in intro if p)
    indexes = []
    for n, (start, end, tbl) in enumerate(spans):
        for cells in [re.findall(r"(?is)<td\b[^>]*>(.*?)</td>", r) for r in re.findall(r"(?is)<tr\b.*?</tr>", tbl)]:
            if len(cells) == 2 and clean(cells[0]) in TXN_ATTRS:
                txn[TXN_ATTRS[clean(cells[0])]] = clean(cells[1])
            elif row := _index_row(cells):
                next_start = spans[n + 1][0] if n + 1 < len(spans) else len(b)
                after = [clean(m.group(2)) for m in re.finditer(r"(?is)<(p|li)\b[^>]*>(.*?)</\1>", b[end:next_start])]
                indexes.append({"code": txn["code"], **row,
                                "description": " ".join(a for a in after if a), "page": page})
    return txn, indexes


def write_csv(name: str, rows: list[dict]) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    if not rows:
        return
    keys = list(dict.fromkeys(k for r in rows for k in r))
    with open(OUT / name, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=keys)
        w.writeheader()
        w.writerows(rows)
    print(f"wrote {OUT / name} ({len(rows)} rows)", file=sys.stderr)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--datasets", help="comma-separated prefixes, e.g. CFM,CFMHS (default: all RCIF)")
    ap.add_argument("--no-transactions", action="store_true")
    args = ap.parse_args()

    datasets = parse_datasets()
    write_csv("datasets.csv", datasets)
    wanted = {p.strip().upper().rstrip("-") for p in args.datasets.split(",")} if args.datasets else None
    fields = []
    for ds in datasets:
        if wanted and ds["prefix"].rstrip("-") not in wanted:
            continue
        print(f"dataset {ds['prefix']} ...", file=sys.stderr)
        fields.extend(parse_dataset_fields(ds))
    write_csv("fields.csv", fields)

    if args.no_transactions:
        return
    txns, idx = [], []
    for href, text in links(body(fetch(TRANSACTIONS_PAGE))):
        if not re.search(r"\([A-Z0-9()x]+\)$", text) or any(t["page"] == href for t in txns):
            continue
        print(f"transaction {text} ...", file=sys.stderr)
        t, rows = parse_transaction(href, fetch(href))
        txns.append(t)
        idx.extend(rows)
    write_csv("transactions.csv", txns)
    write_csv("transaction_fields.csv", idx)


if __name__ == "__main__":
    main()
