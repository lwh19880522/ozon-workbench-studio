"""Import a private UTF-8 CSV into the local workbench seed pool."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

PROJECT = Path(__file__).resolve().parents[1]
REQUIRED = ("seed_id", "title_or_keyword", "product_clue", "query_ru")


def load_rows(source: Path) -> list[dict]:
    seeds = []
    ids = set()
    with source.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not set(REQUIRED).issubset(reader.fieldnames or ()):
            raise ValueError("Required columns: " + ", ".join(REQUIRED))
        for line, row in enumerate(reader, 2):
            values = {k: (row.get(k) or "").strip() for k in REQUIRED}
            seed_id = values["seed_id"]
            queries = [q.strip() for q in values["query_ru"].split("|") if q.strip()]
            if not all(values.values()) or not queries or not re.fullmatch(r"[A-Za-z0-9_-]{1,90}", seed_id):
                raise ValueError(f"Invalid or missing fields on CSV row {line}")
            if seed_id in ids:
                raise ValueError(f"Duplicate seed_id on CSV row {line}")
            ids.add(seed_id)
            seeds.append({"seed_id": seed_id, "title_or_keyword": values["title_or_keyword"],
                          "product_clue": values["product_clue"], "ozon_query_terms_ru": queries,
                          "category_hint": (row.get("category_hint") or "").strip() or None,
                          "source_language": "zh-CN", "ozon_query_language": "ru-RU",
                          "query_generation_status": "generated", "query_generation_method": "private_csv"})
    if not seeds:
        raise ValueError("No seed records in CSV")
    return seeds


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    args = parser.parse_args()
    seeds = load_rows(args.source)
    data = json.dumps(seeds, ensure_ascii=False, separators=(",", ":")).encode()
    version = "private." + hashlib.sha256(data).hexdigest()
    package = {"schema_version": 1, "package_version": version, "seed_count": len(seeds), "seeds": seeds}
    destination = PROJECT / "assets" / "seed_pool" / "seed_pool.initial.json"
    destination.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("w", encoding="utf-8", dir=destination.parent, delete=False) as temp:
        json.dump(package, temp, ensure_ascii=False, indent=2)
    Path(temp.name).replace(destination)
    print(f"Imported {len(seeds)} private seeds. Restart the workbench to apply.")


if __name__ == "__main__":
    main()

