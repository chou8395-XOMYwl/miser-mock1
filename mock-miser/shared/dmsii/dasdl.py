"""DASDL source parser: data set declarations -> declared items for layout_calc.compute_layout.

General DASDL, from the Unisys DASDL Programming Reference Manual (8600 0213-423), not tied to any
database. Source is read as card images: columns 1-72 only (73-80 are sequence numbers), `$` control
lines skipped, `%` remarks, `COMMENT ...;` and quoted strings ignored.

Inside a data set, anything not recognised raises DasdlError with its line and text: the parser
never guesses at a record layout. Top-level statements other than data sets (sets, options, physical
attributes) are skipped and listed in `skipped`; AUDIT TRAIL BLOCKSIZE and CHECKSUM are captured.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from shared.dmsii.layout import RecordLayout
from shared.dmsii.layout_calc import compute_layout


class DasdlError(ValueError):
    def __init__(self, message: str, line: int, text: str = ""):
        super().__init__(f"line {line}: {message}" + (f": {text.strip()}" if text else ""))
        self.line = line


@dataclass
class Token:
    kind: str          # "word", "int", "num", "str", "sym"
    value: str
    line: int


@dataclass
class DataSet:
    name: str
    line: int
    items: list[dict]
    variants: dict[int, list[dict]] = field(default_factory=dict)
    options: list[str] = field(default_factory=list)       # words after the declaration, e.g. EXTENDED

    @property
    def extended(self) -> bool:
        return "EXTENDED" in self.options


@dataclass
class DasdlDescription:
    datasets: dict[str, DataSet]
    audit_trail: dict = field(default_factory=dict)
    skipped: list[tuple[int, str]] = field(default_factory=list)
    includes: list[tuple[int, str]] = field(default_factory=list)
    errors: dict[str, str] = field(default_factory=dict)    # data set -> why it could not be parsed


# ── Source and tokens ─────────────────────────────────────────────────────────

_TOKEN = re.compile(r"""\s*(?:
    (?P<str>")                                  |
    (?P<num>[+-]?\d+\.\d*|[+-]?\.\d+)           |
    (?P<int>\d+)                                |
    (?P<word>[A-Za-z][A-Za-z0-9_-]*)            |
    (?P<sym>[();,:=/*.^<>+-]))""", re.X)


def _source_lines(text: str) -> list[tuple[int, str]]:
    """(line number, columns 1-72) for every non-control card image."""
    out = []
    for n, raw in enumerate(text.splitlines(), 1):
        card = raw.rstrip("\r\n")
        if card[:1] == "$" or card[:2] == " $":
            out.append((n, "$" + card[card.index("$") + 1:72]))    # kept only to report $INCLUDE
            continue
        out.append((n, card[:72]))
    return out


def tokenize(text: str) -> tuple[list[Token], list[tuple[int, str]]]:
    """Tokens of the source, and any $INCLUDE control lines (their files are not read)."""
    tokens: list[Token] = []
    includes: list[tuple[int, str]] = []
    in_string = False
    for n, card in _source_lines(text):
        if card.startswith("$"):
            if re.match(r"\$\s*(SET\s+|RESET\s+|POP\s+)?INCLUDE\b", card, re.I):
                includes.append((n, card.strip()))
            continue
        pos = 0
        if in_string:                                   # continued string: next card starts with "
            pos = card.find('"') + 1 if card.lstrip().startswith('"') else 0
            in_string = False
            end = _string_end(card, pos)
            if end is None:
                in_string = True
                continue
            pos = end
        while pos < len(card):
            if card[pos:].strip() == "" or card[pos:].lstrip().startswith("%"):
                break                                   # blank rest or remark
            m = _TOKEN.match(card, pos)
            if not m:
                raise DasdlError("unexpected character", n, card[pos:])
            if m.group("str"):
                end = _string_end(card, m.end())
                if end is None:
                    in_string = True                     # runs to column 72: continues on the next card
                    break
                tokens.append(Token("str", card[m.end():end - 1], n))
                pos = end
                continue
            kind = m.lastgroup
            tokens.append(Token(kind, m.group(kind).upper() if kind == "word" else m.group(kind), n))
            pos = m.end()
    return tokens, includes


def _string_end(card: str, start: int) -> Optional[int]:
    """Index just past the closing quote of a string starting at `start` ("" is an escaped quote)."""
    i = start
    while True:
        j = card.find('"', i)
        if j < 0:
            return None
        if card[j + 1:j + 2] == '"':
            i = j + 2
            continue
        return j + 1


# ── Parser ────────────────────────────────────────────────────────────────────

_DATASET_TYPES = {"STANDARD", "UNORDERED", "ORDERED", "COMPACT", "RANDOM", "DIRECT", "VIRTUAL", "RESTART",
                  "DISJOINT", "EMBEDDED"}


class _Parser:
    def __init__(self, tokens: list[Token]):
        self.t = [tok for tok in tokens if tok.kind != "str"]      # strings are comments or option values
        self.i = 0

    def peek(self, k: int = 0) -> Optional[Token]:
        return self.t[self.i + k] if self.i + k < len(self.t) else None

    def next(self) -> Token:
        tok = self.peek()
        if tok is None:
            raise DasdlError("unexpected end of source", self.t[-1].line if self.t else 0)
        self.i += 1
        return tok

    def at(self, *values: str, k: int = 0) -> bool:
        tok = self.peek(k)
        return tok is not None and tok.value in values

    def expect(self, value: str) -> Token:
        tok = self.next()
        if tok.value != value:
            raise DasdlError(f"expected {value!r}, found {tok.value!r}", tok.line)
        return tok

    def integer(self) -> int:
        tok = self.next()
        if tok.kind != "int":
            raise DasdlError(f"expected a number, found {tok.value!r}", tok.line)
        return int(tok.value)

    def skip_comment(self) -> None:
        if self.at("COMMENT"):
            while not self.at(";"):
                self.next()
            self.next()

    def skip_balanced(self) -> None:
        """Skip from the current '(' to its matching ')'."""
        depth = 0
        while True:
            tok = self.next()
            depth += tok.value == "("
            depth -= tok.value == ")"
            if depth == 0:
                return

    def skip_statement(self) -> list[Token]:
        """Skip to the ';' that ends this statement (parentheses balanced); return what was skipped."""
        start, depth = self.i, 0
        while True:
            tok = self.next()
            if tok.value == "(":
                depth += 1
            elif tok.value == ")":
                depth -= 1
            elif tok.value == ";" and depth == 0:
                return self.t[start:self.i]

    def is_dataset_start(self) -> bool:
        """<name> [type...] DATA SET | DATASET followed by '('."""
        k = 1
        while self.at(*_DATASET_TYPES, k=k):
            k += 1
        if self.at("DATASET", k=k):
            return self.at("(", k=k + 1)
        return self.at("DATA", k=k) and self.at("SET", k=k + 1) and self.at("(", k=k + 2)

    def parse(self, desc: DasdlDescription) -> None:
        while self.peek() is not None:
            self.skip_comment()
            if self.peek() is None:
                break
            if self.peek().kind == "word" and self.is_dataset_start():
                start = self.i
                try:
                    ds = self.dataset()
                    desc.datasets[ds.name] = ds
                except DasdlError as exc:            # only this data set is lost; carry on with the rest
                    name = self.t[start].value
                    desc.errors[name] = str(exc)
                    self.i = start
                    self.skip_statement()
            elif self.at("AUDIT") and self.at("TRAIL", k=1):
                desc.audit_trail.update(_audit_options(self.skip_statement()))
            else:
                skipped = self.skip_statement()
                desc.skipped.append((skipped[0].line, " ".join(t.value for t in skipped[:6])))

    def dataset(self) -> DataSet:
        name = self.next()
        while not self.at("("):
            self.next()                                  # types, DATA SET / DATASET
        ds = DataSet(name.value, name.line, self.items())
        while self.at(",") and self.peek(1) and self.peek(1).kind == "int" and self.at(":", k=2):
            self.next()
            record_type = self.integer()
            self.expect(":")
            ds.variants[record_type] = self.items()
        while not self.at(";"):
            tok = self.next()
            if tok.value == "(":
                self.i -= 1
                self.skip_balanced()
            elif tok.kind == "word":
                ds.options.append(tok.value)
        self.next()
        return ds

    def items(self) -> list[dict]:
        self.expect("(")
        out = []
        while True:
            self.skip_comment()
            if self.at(")"):
                self.next()
                return out
            out.append(self.item())
            if self.at(";"):
                self.next()
            elif not self.at(")"):
                tok = self.peek()
                raise DasdlError("expected ';' or ')' after an item", tok.line if tok else 0,
                                 tok.value if tok else "")

    def item(self) -> dict:
        first = self.next()
        if first.value == "FILLER":
            self.expect("SIZE")
            return {"name": "FILLER", "kind": "FILLER", "size": self.integer(), "line": first.line}
        if first.kind != "word":
            raise DasdlError("expected an item name", first.line, first.value)
        item: dict = {"name": first.value, "line": first.line}
        tok = self.next()
        t = tok.value
        if t == "ALPHA":
            self.expect("(")
            item.update(kind="ALPHA", length=self.integer())
            self.expect(")")
        elif t == "NUMBER":
            item.update(kind="NUMBER", **self.number_size())
        elif t == "REAL":
            item["kind"] = "REAL"
            if self.at("("):
                self.skip_balanced()                     # precision/scale: a REAL is one word regardless
        elif t == "BOOLEAN":
            item["kind"] = "BOOLEAN"
        elif t == "FIELD":
            item.update(kind="FIELD", bits=self.field_bits())
        elif t == "GROUP":
            self.options(item, stop=("(",))
            item.update(kind="GROUP", items=self.items())
        elif t == "RECORD" and self.at("TYPE"):
            self.next()
            self.expect("(")
            item.update(kind="RECORD_TYPE", max=self.integer())
            self.expect(")")
        elif t in ("COUNT", "POPULATION"):
            self.expect("(")
            item.update(kind=t, max=self.integer())
            self.expect(")")
        elif t == "IS" and self.at("IN"):
            item["kind"] = "LINK"
        elif t in ("SET", "SUBSET", "ACCESS") or (t in _DATASET_TYPES | {"DATA", "DATASET"}):
            item["kind"] = "SET" if t in ("SET", "SUBSET", "ACCESS") else "DATASET"
            if item["kind"] == "DATASET":                # embedded data set: on disk only
                while not self.at("("):
                    self.next()
                self.skip_balanced()
        else:
            raise DasdlError(f"item {first.value}: unrecognised declaration {t!r}", tok.line,
                             " ".join(x.value for x in self.t[self.i - 2:self.i + 4]))
        self.options(item)
        return item

    def number_size(self) -> dict:
        self.expect("(")
        tok = self.next()
        signed = False
        if tok.value == "S" or re.fullmatch(r"S\d+", tok.value):
            signed = True
            digits = self.integer() if tok.value == "S" else int(tok.value[1:])
        elif tok.kind == "int":
            digits = int(tok.value)
        else:
            raise DasdlError("expected NUMBER([S]digits[,scale])", tok.line, tok.value)
        scale = 0
        if self.at(","):
            self.next()
            scale = self.integer()
        self.expect(")")
        return {"digits": digits, "signed": signed, "scale": scale}

    def field_bits(self) -> int:
        self.expect("(")
        if self.peek() and self.peek().kind == "int":
            bits = self.integer()
            self.expect(")")
            return bits
        bits = 0                                         # named bits: <name> BOOLEAN; ...
        while not self.at(")"):
            name = self.next()
            if not self.at("BOOLEAN"):
                raise DasdlError(f"field bit {name.value}: expected BOOLEAN", name.line)
            self.next()
            bits += 1
            if self.at(";"):
                self.next()
        self.next()
        return bits

    def options(self, item: dict, stop: tuple = (";", ")")) -> None:
        """Item options up to the end of the item. Those that change storage are recorded; the rest
        (INITIALVALUE, NULL, REQUIRED, DATAMASK, ...) do not affect the layout and are ignored."""
        while self.peek() is not None and not self.at(*stop):
            tok = self.next()
            if tok.value == "(":
                self.i -= 1
                self.skip_balanced()
            elif tok.value == "OCCURS":
                item["occurs"] = self.integer()
            elif tok.value == "SIZE" and self.at("VARYING"):
                item["size_varying"] = True
            elif tok.value == "STORED" and self.at("OPTIONALLY"):
                item["stored_optionally"] = True


def _audit_options(tokens: list[Token]) -> dict:
    out = {}
    values = [t.value for t in tokens]
    for i, v in enumerate(values[:-2]):
        if v in ("BLOCKSIZE", "CHECKSUM") and values[i + 1] == "=":
            out[v.lower()] = int(values[i + 2]) if tokens[i + 2].kind == "int" else values[i + 2]
            if v == "BLOCKSIZE" and i + 3 < len(values) and tokens[i + 3].kind == "word":
                out["blocksize_unit"] = values[i + 3]
    return out


def parse_dasdl(text: str) -> DasdlDescription:
    tokens, includes = tokenize(text)
    desc = DasdlDescription(datasets={}, includes=includes)
    _Parser(tokens).parse(desc)
    return desc


def layout_from_dasdl(desc: DasdlDescription, dataset: str) -> RecordLayout:
    """Record-area layout of one data set (layout_calc rules)."""
    if dataset in desc.errors:
        raise ValueError(f"data set {dataset} was not understood: {desc.errors[dataset]}")
    ds = desc.datasets[dataset]
    return compute_layout(ds.name, ds.items, ds.variants, extended=ds.extended,
                          source=f"DASDL data set {ds.name} (line {ds.line}), Appendix C rules")


def main(argv: Optional[list[str]] = None) -> int:
    """python -m shared.dmsii.dasdl DASDL_FILE [--dataset CFM --layout-dir DIR]"""
    import argparse
    import sys
    from pathlib import Path

    from shared.dmsii.layout import save_layout

    ap = argparse.ArgumentParser(description="Parse a DASDL source file; optionally write a data set's layout.")
    ap.add_argument("source")
    ap.add_argument("--dataset", action="append", default=[], help="data set to write a layout for (repeatable)")
    ap.add_argument("--layout-dir", help="folder to write {DATASET}.json layout files into")
    args = ap.parse_args(argv)
    try:
        desc = parse_dasdl(Path(args.source).read_text(encoding="utf-8", errors="replace"))
    except DasdlError as exc:
        print(f"DASDL not understood, {exc}", file=sys.stderr)
        return 2
    print(f"data sets: {', '.join(desc.datasets) or 'none'}")
    for ds in desc.datasets.values():
        kinds = sorted({i['kind'] for i in ds.items + [i for v in ds.variants.values() for i in v]})
        print(f"  {ds.name} (line {ds.line}): {len(ds.items)} items, variants {sorted(ds.variants) or 'none'}, "
              f"options {ds.options or 'none'}, kinds {kinds}")
    for name, why in desc.errors.items():
        print(f"! data set {name} not understood ({why}); the others are unaffected")
    print(f"audit trail: {desc.audit_trail or 'not declared (manual defaults: BLOCKSIZE 9000 WORDS, CHECKSUM TRUE)'}")
    for line, text in desc.includes:
        print(f"! line {line}: {text} -- included files are not read; parse them too")
    print(f"skipped {len(desc.skipped)} statements (sets, options, physical attributes)")
    status = 0
    for name in args.dataset:
        if name not in desc.datasets and name not in desc.errors:
            print(f"! no data set {name}", file=sys.stderr)
            status = 2
            continue
        try:
            lay = layout_from_dasdl(desc, name)
        except ValueError as exc:
            print(f"! {name}: {exc}", file=sys.stderr)
            status = 2
            continue
        if args.layout_dir:
            Path(args.layout_dir).mkdir(parents=True, exist_ok=True)
            save_layout(lay, Path(args.layout_dir) / f"{name}.json")
        print(f"layout {name}: {len(lay.fields)} fields, {lay.record_size // 2} bytes"
              + (f" -> {Path(args.layout_dir) / (name + '.json')}" if args.layout_dir else ""))
    return status


if __name__ == "__main__":
    raise SystemExit(main())
