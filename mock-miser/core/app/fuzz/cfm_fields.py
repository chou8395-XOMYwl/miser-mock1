"""The real CFM field list from docs/fis_reference/fields.csv, as storable field specs.

Repeating fields (CFM-LINE{1-4}) become one spec per occurrence. Group items that only
rename other fields' bytes are dropped, per the FIS descriptions:
  CFM-LINES (160) = CFM-LINE{1-4} + CFM-CSZ
  CFM-CSZ   (32)  = CFM-CITY-STATE (22) + CFM-ZIP (10)
Their parts are kept together as one contiguous block (ADDRESS_BLOCK).
"""
import csv
import re
from dataclasses import dataclass
from pathlib import Path

CSV = Path(__file__).resolve().parents[3] / "docs" / "fis_reference" / "fields.csv"
GROUP_ITEMS = {"CFM-LINES", "CFM-CSZ"}
ADDRESS_BLOCK = ["CFM-LINE{1}", "CFM-LINE{2}", "CFM-LINE{3}", "CFM-LINE{4}", "CFM-CITY-STATE", "CFM-ZIP"]
_DATE5 = re.compile(r"-DT\b|-DT-|DATE|LST-ACT|LAST-FM|SEA-START|SEA-STOP|-ADDED|EXMT-END|EXMT-STRT")


@dataclass(frozen=True)
class FieldSpec:
    name: str        # e.g. CFM-FIRST-NAME, or CFM-LINE{2} for an occurrence
    number: str      # FIS field number, '' for keys
    type: str        # 'AN' or 'N'
    digits: int      # characters for AN, total digits for N
    scale: int       # implied decimal places for N
    semantic: str    # what kind of value to generate (see _semantic)


def _size(size: str) -> tuple[int, int]:
    whole, _, dec = size.partition(",")
    return int(whole) + int(dec or 0), int(dec or 0)


def _semantic(name: str, typ: str, digits: int, scale: int) -> str:
    if typ == "AN":
        for key, sem in (("FIRST-NAME", "first_name"), ("LAST-NAME", "last_name"), ("MIDDLE-NAME", "middle_name"),
                         ("DISPLAY-NAME", "display_name"), ("CITY-STATE", "city_state"), ("CITY", "city"),
                         ("ZIP", "zip"), ("CFM-STATE", "state"), ("STATE-RES", "state"), ("LINE{", "address_line"),
                         ("ADDR", "street"), ("COUNTRY", "country"), ("CNTRY-ABR", "country_abbr"),
                         ("OCCUPATION", "occupation"), ("PREFIX", "name_prefix"), ("SUFFIX", "name_suffix")):
            if key in name:
                return sem
        return "code_text"
    if digits == 5 and _DATE5.search(name):
        return "date5"
    if digits == 8 and "DATE" in name:
        return "date8"
    if "HHMM" in name:
        return "time4"
    if "PHONE" in name and digits == 10:
        return "phone"
    if name.endswith("LATITUDE") or name.endswith("LONGITUDE"):
        return "coordinate"  # documented as possibly negative
    if scale or "AMT" in name or "PCT" in name:
        return "amount"
    return "flag" if digits <= 2 else "number"


def load_cfm_fields(csv_path: Path = CSV) -> list[FieldSpec]:
    """Storable CFM fields in FIS field-number order (keys without a number go first)."""
    specs = []
    with open(csv_path, encoding="utf-8") as fh:
        rows = [r for r in csv.DictReader(fh) if r["dataset"] == "CFM" and r["name"] not in GROUP_ITEMS]
    rows.sort(key=lambda r: int(r["number"]) if r["number"] else -1)
    for r in rows:
        digits, scale = _size(r["size"])
        occurs = r["occurs"]
        count = int(occurs.split("-")[-1]) if occurs else 1
        names = [f"{r['name']}{{{i}}}" for i in range(1, count + 1)] if occurs else [r["name"]]
        for name in names:
            specs.append(FieldSpec(name, r["number"], r["type"], digits, scale,
                                   _semantic(name, r["type"], digits, scale)))
    return specs
