"""Clean installs start empty and a private import remains local."""
import json
from pathlib import Path

import pytest

from ozon_v2.adapters.fs_repo import FsRepo
from ozon_v2.app.context import AppContext, Config, Paths
from scripts.import_private_seeds import load_rows
from scripts.import_refined_seed_pool import parse_records, validate_records


def test_empty_install_then_import_then_reopen_without_source(tmp_path):
    project = tmp_path / "workbench"
    assets = project / "assets" / "seed_pool"
    ctx = AppContext(Paths(project, tmp_path / "data", assets), Config())
    repo = FsRepo(ctx)
    repo.initialize_runtime()
    assert json.loads(repo.active_seed_path.read_text(encoding="utf-8"))["seeds"] == []
    csv_file = tmp_path / "input.csv"
    csv_file.write_text("seed_id,title_or_keyword,product_clue,query_ru\nx1,示例,示例名称,пример\n", encoding="utf-8")
    seeds = load_rows(csv_file)
    assets.mkdir(parents=True)
    ctx.paths.initial_seed_json.write_text(json.dumps({"package_version":"test.local","seeds":seeds}), encoding="utf-8")
    repo.initialize_runtime()
    ctx.paths.initial_seed_json.unlink()
    repo.initialize_runtime()
    assert [s["seed_id"] for s in json.loads(repo.active_seed_path.read_text(encoding="utf-8"))["seeds"]] == ["x1"]


def test_duplicate_csv_ids_are_rejected(tmp_path: Path):
    csv_file = tmp_path / "duplicates.csv"
    csv_file.write_text("seed_id,title_or_keyword,product_clue,query_ru\nx1,a,b,пример\nx1,c,d,тест\n",encoding="utf-8")
    with pytest.raises(ValueError, match="Duplicate seed_id"):
        load_rows(csv_file)


EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "seed-pack"


def test_starter_formats_preserve_the_same_ten_complete_products():
    csv_rows = load_rows(EXAMPLES / "starter.csv")
    txt_rows = load_rows(EXAMPLES / "starter.txt")
    assert len(csv_rows) == len(txt_rows) == 10
    assert len({row["seed_id"] for row in csv_rows}) == 10
    for table, text in zip(csv_rows, txt_rows, strict=True):
        assert table == {**text, "query_generation_method": "private_csv"}
        assert text["query_generation_method"] == "private_txt"
        assert len(text["ozon_query_terms_ru"]) == 2
        notes = json.loads(text["notes"])
        assert notes["source_seed_id"] == text["seed_id"]
        assert notes["source_product_clue"] == text["product_clue"]
        assert notes["required_terms"]
        assert len(notes["negative_terms"]) == 2
        assert notes["review_status"] == "example"


def test_txt_count_matches_content_and_original_importer_remains_strict(tmp_path):
    example = (EXAMPLES / "starter.txt").read_text(encoding="utf-8")
    count, records = parse_records(example)
    with pytest.raises(ValueError, match="5000"):
        validate_records(count, records)
    truncated = tmp_path / "seeds.txt"
    truncated.write_text(example.split("【第 10 条")[0], encoding="utf-8")
    with pytest.raises(ValueError, match="found 9"):
        load_rows(truncated)

