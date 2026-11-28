"""Tests del harness de evaluación. Sin red ni claves; CSV y veredictos sintéticos con productos inventados."""

from __future__ import annotations

import csv
import sys
import types

import pytest

from eval.run_eval import LabelRow, format_report, read_labels, run_eval, score
from taste.contracts import Evidence, ProductInput, Verdict

HEADER = ["id", "url", "product", "vendor", "overall", "green_flags", "yellow_flags", "red_flags", "reasoning"]


def _write_csv(path, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as out:
        writer = csv.writer(out)
        writer.writerow(HEADER)
        for id_, url, product, overall in rows:
            writer.writerow([id_, url, product, "Vendor Ficticio", overall, "ok", "", "", "Línea 1\nlínea 2, con coma"])


ROWS = [
    ("1", "https://alpha.example/", "Alpha", "Green"),
    ("2", "https://beta.example/", "Beta", "Green"),
    ("3", "https://gamma.example/", "Gamma", "Yellow"),
    ("4", "https://delta.example/", "Delta", "Red"),
    ("5", "https://dup.example/", "Dup uno", "Green"),
    ("6", "https://dup.example/", "Dup dos", "Red"),
]


def _evidence(url: str, verified: bool = True) -> Evidence:
    return Evidence(
        id="site-1", collector="site", category="trust", subject="product", signal="s", polarity="+",
        severity_hint="info", url=url, quote="q", retrieved_at="2026-11-27T00:00:00Z",
        method="deterministic", verified=verified,
    )


def _v(id_: str, overall: str, *, position: int | None = None, runtime: float = 10.0, failed: bool = False,
       green=(), yellow=(), red=(), evidence=()) -> Verdict:
    return Verdict(
        id=id_, position=position if position is not None else int(id_), url=f"https://x{id_}.example/", mode="mock",
        product="P", vendor="V", overall=overall, flags_green=list(green), flags_yellow=list(yellow),
        flags_red=list(red), evidence=list(evidence), runtime_s=runtime, failed=failed,
    )


def test_read_labels_handles_bom_and_multiline(tmp_path):
    path = tmp_path / "labels.csv"
    _write_csv(path, ROWS)
    labels = read_labels(path)
    assert len(labels) == 6
    assert labels[0] == LabelRow(id="1", url="https://alpha.example/", product="Alpha", overall="Green")
    assert labels[5].overall == "Red"


def test_read_labels_rejects_unknown_label_and_missing_columns(tmp_path):
    bad = tmp_path / "bad.csv"
    _write_csv(bad, [("1", "https://a.example/", "A", "Purple")])
    with pytest.raises(ValueError, match="etiqueta"):
        read_labels(bad)
    cols = tmp_path / "cols.csv"
    cols.write_text("id,url\n1,https://a.example/\n", encoding="utf-8")
    with pytest.raises(ValueError, match="columnas"):
        read_labels(cols)


def test_matrix_accuracy_recall_and_swaps(tmp_path):
    path = tmp_path / "labels.csv"
    _write_csv(path, ROWS)
    labels = read_labels(path)
    verdicts = [
        _v("1", "Green"),                       # acierto
        _v("2", "Red", red=["Mala razón sintética [https://beta.example/x]"]),   # Green->Red
        _v("3", "Yellow", runtime=20.0),        # acierto
        _v("4", "Green"),                       # Red->Green
        _v("5", "Green"),                       # acierto
        _v("6", "Yellow", yellow=["Duda sintética [https://dup.example/y]"]),     # Red->Yellow
    ]
    report = score(labels, verdicts)
    assert report.total == 6
    assert report.matrix["Green"] == {"Green": 2, "Yellow": 0, "Red": 1, "failed/missing": 0}
    assert report.matrix["Yellow"]["Yellow"] == 1
    assert report.matrix["Red"] == {"Green": 1, "Yellow": 1, "Red": 0, "failed/missing": 0}
    assert report.correct == 3
    assert report.accuracy == pytest.approx(0.5)
    assert report.recall["Green"] == pytest.approx(2 / 3)
    assert report.recall["Yellow"] == pytest.approx(1.0)
    assert report.recall["Red"] == pytest.approx(0.0)
    assert (report.green_to_red, report.red_to_green) == (1, 1)
    by_id = {m.id: m for m in report.mismatches}
    assert set(by_id) == {"2", "4", "6"}
    assert (by_id["2"].label, by_id["2"].ours) == ("Green", "Red")
    assert by_id["2"].top_flag.startswith("Mala razón")
    assert by_id["6"].top_flag.startswith("Duda")
    assert report.runtime_median_s == pytest.approx(10.0)
    assert report.runtime_p95_s == pytest.approx(20.0)
    text = format_report(report)
    assert "50.0%" in text and "Green->Red: 1" in text and "Red->Green: 1" in text


def test_matching_by_id_with_duplicate_urls_ignores_order():
    labels = [
        LabelRow("5", "https://dup.example/", "Dup uno", "Green"),
        LabelRow("6", "https://dup.example/", "Dup dos", "Red"),
    ]
    # Veredictos en orden inverso, misma URL: solo el id puede emparejarlos bien.
    verdicts = [
        _v("6", "Red", position=2).model_copy(update={"url": "https://dup.example/"}),
        _v("5", "Green", position=1).model_copy(update={"url": "https://dup.example/"}),
    ]
    report = score(labels, verdicts)
    assert report.accuracy == 1.0
    assert report.matrix["Green"]["Green"] == 1 and report.matrix["Red"]["Red"] == 1


def test_matching_falls_back_to_position_when_id_is_absent():
    labels = [LabelRow("a", "https://a.example/", "A", "Green"), LabelRow("b", "https://b.example/", "B", "Red")]
    verdicts = [_v("zz1", "Green", position=1), _v("zz2", "Red", position=2)]
    assert score(labels, verdicts).accuracy == 1.0


def test_matching_falls_back_to_zero_based_position_from_cli():
    labels = [LabelRow("a", "https://a.example/", "A", "Green"), LabelRow("b", "https://b.example/", "B", "Red")]
    verdicts = [_v("zz1", "Green", position=0), _v("zz2", "Red", position=1)]
    assert score(labels, verdicts).accuracy == 1.0


def test_partial_checkpoint_matches_second_product_by_url_and_leaves_first_pending():
    labels = [LabelRow("a", "https://a.example/", "A", "Green"), LabelRow("b", "https://b.example/", "B", "Red")]
    verdict_b = _v("zz2", "Red", position=1).model_copy(update={"url": "https://b.example/"})
    report = score(labels, [verdict_b])
    assert report.total == 2 and report.correct == 1 and report.failed_or_missing == 1
    assert report.matrix["Green"]["failed/missing"] == 1
    assert report.matrix["Red"]["Red"] == 1
    assert [m.id for m in report.mismatches] == ["a"] and report.mismatches[0].ours == "missing"

    # Sin coincidencia de ID ni de URL, una posición 1 ambigua no debe asignarse a la primera fila.
    ambiguous = _v("zz2", "Red", position=1).model_copy(update={"url": "https://other.example/"})
    report_amb = score(labels, [ambiguous])
    assert report_amb.failed_or_missing == 2 and report_amb.correct == 0


def test_missing_and_failed_rows_go_to_failed_column(tmp_path):
    path = tmp_path / "labels.csv"
    _write_csv(path, ROWS[:4])
    labels = read_labels(path)
    verdicts = [_v("1", "Green"), _v("2", "Green", failed=True), _v("3", "Yellow")]  # falta el 4
    report = score(labels, verdicts)
    assert report.total == 4
    assert report.correct == 2
    assert report.accuracy == pytest.approx(0.5)
    assert report.failed_or_missing == 2
    assert report.matrix["Green"]["failed/missing"] == 1
    assert report.matrix["Red"]["failed/missing"] == 1
    assert {m.id: m.ours for m in report.mismatches} == {"2": "failed", "4": "missing"}
    assert (report.green_to_red, report.red_to_green) == (0, 0)


def test_ids_filter_restricts_rows(tmp_path):
    path = tmp_path / "labels.csv"
    _write_csv(path, ROWS)
    labels = read_labels(path)
    report = score(labels, [_v("1", "Green"), _v("3", "Red")], ids=["1", "3"])
    assert report.total == 2 and report.correct == 1 and report.failed_or_missing == 0


def test_verified_flag_share():
    good, unverified = "https://ok.example/p", "https://no.example/p"
    labels = [LabelRow("1", "https://a.example/", "A", "Green")]
    verdict = _v(
        "1", "Green",
        green=[f"Con URL verificada [{good}]", f"URL sin verificar [{unverified}]"],
        yellow=["Sin URL al final", f"URL ajena a las evidencias [https://other.example/z]"],
        evidence=[_evidence(good), _evidence(unverified, verified=False)],
    )
    report = score(labels, [verdict])
    assert (report.flags_verified, report.flags_total) == (1, 4)
    assert report.flags_verified_pct == pytest.approx(25.0)


def test_empty_report_is_safe():
    report = score([], [])
    assert report.total == 0 and report.accuracy == 0.0
    assert report.runtime_median_s is None and report.flags_verified_pct is None
    assert "n/a" in format_report(report)


async def test_run_eval_from_json_and_pipeline_inputs(tmp_path, settings, monkeypatch):
    path = tmp_path / "labels.csv"
    _write_csv(path, ROWS[:3])
    produced = [_v("1", "Green"), _v("2", "Green"), _v("3", "Red")]

    # Módulos que escribe la sesión principal: se sustituyen por falsos (import dentro de la función).
    seen: dict = {}

    async def fake_run_products(inputs, cfg, *, out_csv=None, progress=None):
        seen.update(inputs=inputs, cfg=cfg, out_csv=out_csv)
        return produced

    fake_pipeline = types.ModuleType("taste.pipeline")
    fake_pipeline.run_products = fake_run_products
    fake_file = types.ModuleType("taste.output.verdict_file")
    fake_file.read_json = lambda p: produced
    monkeypatch.setitem(sys.modules, "taste.pipeline", fake_pipeline)
    monkeypatch.setitem(sys.modules, "taste.output.verdict_file", fake_file)

    out = tmp_path / "v.csv"
    text = await run_eval(path, settings, ids=["1", "3"], concurrency=3, out_csv=out)
    assert [i.id for i in seen["inputs"]] == ["1", "3"]
    assert [i.position for i in seen["inputs"]] == [1, 3]
    assert all(isinstance(i, ProductInput) and i.hint_product is None and i.hint_vendor is None
               for i in seen["inputs"])
    assert seen["cfg"].max_concurrency == 3 and seen["cfg"].leave_one_out is True and seen["out_csv"] == out
    assert "Eval: 2 filas" in text

    seen.clear()
    text = await run_eval(path, settings, from_json=tmp_path / "x.json")
    assert not seen  # from_json no ejecuta el pipeline
    assert "Eval: 3 filas" in text and "66.7%" in text
