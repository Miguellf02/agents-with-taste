from __future__ import annotations

import csv
import io

from taste.contracts import Verdict
from taste.output import verdict_file

EXPECTED_HEADER = (
    b'"id","url","product","vendor","overall","green_flags","yellow_flags","red_flags","reasoning",'
    b'"reviewer_notes_original"\r\n'
)


def _verdict(pos: int, **kw) -> Verdict:
    base = dict(id=str(pos + 1), position=pos, url=f"https://p{pos}.example/", mode="mock", product="P", vendor="V",
                overall="Yellow", reasoning="R.")
    base.update(kw)
    return Verdict(**base)


def test_header_byte_exact():
    data = verdict_file.render_csv([])
    assert data == EXPECTED_HEADER
    assert not data.startswith(b"\xef\xbb\xbf")


def test_header_matches_labelled_file_when_present():
    from pathlib import Path

    labelled = Path("eval/data/hackathon_40_solutions_commented.csv")
    if not labelled.exists():
        import pytest

        pytest.skip("labelled file not present")
    assert labelled.read_bytes().startswith(EXPECTED_HEADER)


def test_quote_all_and_tricky_text():
    v = _verdict(0, product='Acmé, "Pro"\nEdition', flags_red=["Has ; semicolon, comma [https://a.example/x]"],
                 trace=["line 1", "line 2"])
    data = verdict_file.render_csv([v]).decode("utf-8")
    rows = list(csv.reader(io.StringIO(data, newline="")))
    assert rows[1][2] == 'Acmé, "Pro"\nEdition'
    assert rows[1][7] == "Has , semicolon, comma [https://a.example/x]"
    assert rows[1][5] == "None identified." and rows[1][6] == "None identified."
    assert rows[1][9] == "line 1\nline 2"
    assert all(line.startswith('"') for line in data.split("\r\n") if line)


def test_flags_joined_and_order(tmp_path):
    vs = [_verdict(1, flags_green=["a [https://x.example]", "b [https://y.example]"]), _verdict(0)]
    csv_path, json_path = verdict_file.write_outputs(vs, tmp_path / "out" / "v.csv")
    rows = list(csv.reader(io.StringIO(csv_path.read_text(encoding="utf-8"), newline="")))
    assert [r[0] for r in rows[1:]] == ["1", "2"]
    assert rows[2][5] == "a [https://x.example]; b [https://y.example]"
    back = verdict_file.read_json(json_path)
    assert [v.position for v in back] == [0, 1] and back[1].flags_green == vs[0].flags_green


def test_join_flags_preserves_semicolon_inside_url():
    joined = verdict_file.join_flags([
        "Has ; semicolon [https://a.example/path;v=2?x=1;y=2]",
        "Second flag [https://b.example/ok]",
    ])
    assert joined == "Has , semicolon [https://a.example/path;v=2?x=1;y=2]; Second flag [https://b.example/ok]"
