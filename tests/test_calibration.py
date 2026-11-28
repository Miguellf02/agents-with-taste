"""Pruebas de `taste.judge.calibration` con archivos sintéticos en tmp_path (nunca eval/data/)."""

from __future__ import annotations

import csv

from taste.judge import calibration

HEADER = ["id", "url", "product", "vendor", "overall", "green_flags", "yellow_flags", "red_flags", "reasoning",
          "reviewer_notes_original"]

TABLE = """# Calibration

| id | product | expert call | decisive pattern |
|----|---------|-------------|------------------|
| 1 | Alpha | Green | ugly but alive |
| 6 | Bravo | Red | hollow vendor |
| 7 | Charlie | Yellow | ownership churn |
"""


def write_csv(path, ids):
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, quoting=csv.QUOTE_ALL)
        writer.writerow(HEADER)
        for i in ids:
            writer.writerow([i, f"https://p{i}.example", f"Prod{i}", f"Vendor{i}", "Yellow", f"green{i}\nsecond line",
                             f"yellow{i}", f"red{i}", "long reasoning " + "x" * 900, f"SECRET-NOTE-{i}"])


def test_sin_archivos_ejemplos_sinteticos(settings):
    block = calibration.build_block(settings)
    assert block.startswith("Expert example (their flags have no evidence ids; yours must)")
    for label in ("Green", "Yellow", "Red"):
        assert f"Expert call: {label}" in block
    assert "Calibration table" not in block


def test_tabla_y_fewshots(settings):
    data = settings.eval_data_dir
    data.mkdir(parents=True)
    (data / calibration.TABLE_FILE).write_text(TABLE, encoding="utf-8")
    write_csv(data / calibration.EXAMPLES_FILE, ["6", "7", "40", "11", "23", "5", "99"])
    block = calibration.build_block(settings)
    assert block.startswith("Calibration table: expert calls on earlier products. Learn the PATTERNS;")
    assert "| 6 | Bravo | Red | hollow vendor |" in block
    assert "Expert example (their flags have no evidence ids; yours must)" in block
    assert block.count("\nExample ") == 6
    assert "Prod99" not in block  # solo los ids fijos
    assert "SECRET-NOTE" not in block and "reviewer_notes" not in block
    assert "x" * 700 not in block  # truncado a 600
    assert "green6 second line" in block  # saltos de línea del CSV colapsados


def test_leave_one_out_quita_fila_y_ejemplo(settings):
    data = settings.eval_data_dir
    data.mkdir(parents=True)
    (data / calibration.TABLE_FILE).write_text(TABLE, encoding="utf-8")
    write_csv(data / calibration.EXAMPLES_FILE, ["6", "7", "40"])
    block = calibration.build_block(settings, exclude_id="6")
    assert "Bravo" not in block and "Prod6" not in block
    assert "Charlie" in block and "Prod7" in block
    assert "| id | product | expert call | decisive pattern |" in block


def test_solo_tabla_sin_csv(settings):
    data = settings.eval_data_dir
    data.mkdir(parents=True)
    (data / calibration.TABLE_FILE).write_text(TABLE, encoding="utf-8")
    block = calibration.build_block(settings, exclude_id="1")
    assert "Alpha" not in block and "Bravo" in block
    assert "Expert example" not in block


def test_csv_sin_ids_fijos_cae_a_sintetico(settings):
    data = settings.eval_data_dir
    data.mkdir(parents=True)
    write_csv(data / calibration.EXAMPLES_FILE, ["98", "99"])
    assert calibration.build_block(settings) == calibration.synthetic_block()


def test_batch_exclusion_drops_all_rows_and_mentions(settings):
    from taste.judge import calibration

    d = settings.eval_data_dir
    d.mkdir(parents=True, exist_ok=True)
    (d / "calibration_table.md").write_text(
        "| id | product | expert call | decisive pattern |\n|---|---|---|---|\n"
        "| 1 | Alphatool | Green | a |\n| 2 | Betaware | Red | b |\n| 3 | Gammasoft | Yellow | c |\n", encoding="utf-8")
    block = calibration.build_block(settings, "1,2")
    assert "Alphatool" not in block and "Betaware" not in block and "Gammasoft" in block
