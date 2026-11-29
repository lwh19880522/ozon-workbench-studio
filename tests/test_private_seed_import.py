"""Clean installs start empty and a private import remains local."""
import json
from pathlib import Path

import pytest

from ozon_v2.adapters.fs_repo import FsRepo
from ozon_v2.app.context import AppContext, Config, Paths
from scripts.import_private_seeds import load_rows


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

