"""DASDL parser (shared/dmsii/dasdl.py) on declarations from the DASDL manual (8600 0213-423)."""
import pytest

from shared.dmsii.dasdl import DasdlError, layout_from_dasdl, parse_dasdl

EXAMPLE_3 = """
D DATA SET
(
N NUMBER(3) REQUIRED;
F FIELD(1);
RT RECORD TYPE(17);
L IS IN E COUNTED;
),
1: (
L1 IS IN E COUNTED;
N1 NUMBER(8);
B1 BOOLEAN;
);
E DATA SET
(
N NUMBER(4);
C COUNT(2);
);
"""

EXAMPLE_1 = """
D DATA SET
(
N NUMBER(3)
REQUIRED;
F FIELD(1);
RT RECORD TYPE(17);
LC IS IN E COUNTED;
M NUMBER(7);
R REAL;
),
1: (
LC1 IS IN E COUNTED;
N1 NUMBER(8);
B1 BOOLEAN;
A1 ALPHA(2);
),
7: (
A7 ALPHA(3);
LV7 IS IN E VERIFY ON N;
LN7 IS IN E WITH NO PROTECTION;
);
"""


def _pos(lay):
    return {f.name: (f.offset, f.size) for f in lay.fields}


def test_example_3_text_to_layout_matches_the_store_printout():
    desc = parse_dasdl(EXAMPLE_3)
    assert set(desc.datasets) == {"D", "E"}
    assert [i["kind"] for i in desc.datasets["E"].items] == ["NUMBER", "COUNT"]
    assert _pos(layout_from_dasdl(desc, "D")) == {"RT": (0, 2), "N": (2, 3), "F": (5, 1), "N1": (6, 8),
                                                   "B1": (14, 1)}


def test_example_1_text_to_layout_matches_figure_c3():
    p = _pos(layout_from_dasdl(parse_dasdl(EXAMPLE_1), "D"))
    assert (p["M"], p["R"], p["N1"], p["B1"], p["A1"], p["A7"]) == (
        (6, 7), (14, 12), (26, 8), (34, 1), (36, 4), (26, 6))


def test_filler_example_goes_after_the_data_items():
    """Manual, Filler Data Items: the filler sits after all data items wherever it is declared."""
    desc = parse_dasdl("""
D DATA SET
(
A ALPHA(30) REQUIRED;
B BOOLEAN;
FILLER SIZE 50;
RT RECORD TYPE(5);
),
1:
(
A1 ALPHA(10);
N1 NUMBER(5);
FILLER SIZE 15;
),
3:
(
A3 ALPHA(25);
);
""")
    p = _pos(layout_from_dasdl(desc, "D"))
    assert p["RT"] == (0, 1) and p["A"] == (2, 60) and p["B"] == (62, 1)
    assert p["FILLER"] == (64, 100)                       # byte-aligned after B
    assert p["A1"] == (164, 20) and p["N1"] == (184, 5) and p["FILLER-1"] == (190, 30)


def test_comments_remarks_card_images_and_strings():
    src = ("$ SET LIST                                                              00000100\n"
           "% THIS DATA SET CONTAINS                                                00000200\n"
           'D DATA SET "data set D contains 2 items"                                00000300\n'
           "(                                                                       00000400\n"
           "A ALPHA(10); COMMENT Item A takes alpha values;                         00000500\n"
           "R REAL(S5,2) INITIALVALUE -1.5; % Item R takes real values              00000600\n"
           + ('N "' + "A COMMENT STRING THAT RUNS TO COLUMN SEVENTY-TWO " * 2)[:72] + "00000700\n"
           + '" AND CONTINUES HERE" NUMBER(S7,2) NULL IS HIGH-VALUE;\n'
           "G GROUP ( G1 NUMBER(3); G2 ALPHA(1); ) OCCURS 1 TIMES;                  00000800\n"
           ") EXTENDED;                                                             00000900\n")
    desc = parse_dasdl(src)
    ds = desc.datasets["D"]
    assert [i["name"] for i in ds.items] == ["A", "R", "N", "G"] and ds.extended
    assert ds.items[2] == {"name": "N", "line": 7, "kind": "NUMBER", "digits": 7, "signed": True, "scale": 2}
    assert [i["name"] for i in ds.items[3]["items"]] == ["G1", "G2"]


def test_audit_trail_options_and_skipped_statements():
    desc = parse_dasdl("""
OPTIONS (AUDIT);
AUDIT TRAIL (BLOCKSIZE = 9000 WORDS, CHECKSUM = TRUE, AREAS = 100);
D DATA SET ( A ALPHA(2); );
S SET OF D KEY A;
D (AREAS = 50, AREASIZE = 100 RECORDS);
""")
    assert desc.audit_trail == {"blocksize": 9000, "blocksize_unit": "WORDS", "checksum": "TRUE"}
    assert [s[1].split()[0] for s in desc.skipped] == ["OPTIONS", "S", "D"]
    assert list(desc.datasets) == ["D"]


def test_sets_links_and_embedded_data_sets_take_no_record_area_space():
    desc = parse_dasdl("""
D DATA SET (
N1 NUMBER(3) REQUIRED;
L1 IS IN F VERIFY ON F1;
S1 SET OF E KEY EA;
E UNORDERED DATA SET ( EA ALPHA(2); );
N3 NUMBER(8);
);
""")
    assert [i["kind"] for i in desc.datasets["D"].items] == ["NUMBER", "LINK", "SET", "DATASET", "NUMBER"]
    assert _pos(layout_from_dasdl(desc, "D")) == {"N1": (0, 3), "N3": (3, 8)}


def test_unknown_declaration_fails_only_its_own_data_set():
    desc = parse_dasdl("D DATA SET\n(\nX PACKED(4);\nY ALPHA(2);\n);\nE DATA SET ( A ALPHA(3); );\n")
    assert "line 3: item X: unrecognised declaration 'PACKED'" in desc.errors["D"]
    assert list(desc.datasets) == ["E"]                               # the next data set still parses
    with pytest.raises(ValueError, match="data set D was not understood"):
        layout_from_dasdl(desc, "D")
    assert _pos(layout_from_dasdl(desc, "E")) == {"A": (0, 6)}


def test_command_line_writes_a_layout_file(tmp_path, capsys):
    from shared.dmsii.dasdl import main
    from shared.dmsii.layout import load_layout

    src = tmp_path / "DB.DASDL"
    src.write_text(EXAMPLE_3)
    assert main([str(src), "--dataset", "D", "--layout-dir", str(tmp_path / "layouts")]) == 0
    assert _pos(load_layout(tmp_path / "layouts" / "D.json"))["N1"] == (6, 8)
    assert main([str(src), "--dataset", "E"]) == 2                 # COUNT size not confirmed: refused
    assert "COUNT is not supported yet" in capsys.readouterr().err


def test_include_lines_are_reported():
    desc = parse_dasdl("$ INCLUDE \"MORE/DASDL\"\nD DATA SET ( A ALPHA(1); );\n")
    assert desc.includes and desc.includes[0][0] == 1
