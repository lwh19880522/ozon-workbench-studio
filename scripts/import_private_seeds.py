"""Import a private UTF-8 CSV or structured TXT into the local workbench seed pool."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

if __package__:
    from .import_refined_seed_pool import parse_records, validate_records
else:
    from import_refined_seed_pool import parse_records, validate_records


PROJECT = Path(__file__).resolve().parents[1]
REQUIRED = ("seed_id", "title_or_keyword", "product_clue", "query_ru")


def source_rows(source: Path):
    with source.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if set(REQUIRED).issubset(reader.fieldnames or ()):
            for row in reader:
                if None in row:
                    raise ValueError(f"Extra CSV columns on line {reader.line_num}; quote cells containing commas")
                yield "private_csv", row
            return
        if source.suffix.lower() != ".txt":
            raise ValueError("Required columns: " + ", ".join(REQUIRED))

    total, records = parse_records(source.read_text(encoding="utf-8-sig"))
    validate_records(total, records, required_total=None)
    for record in records:
        yield "private_txt", {
            "seed_id": record["source_seed_id"],
            "title_or_keyword": record["title"],
            "product_clue": record["product_clue"],
            "category_hint": record["category_hint"],
            "query_ru": "|".join((record["primary_query"], record["alternative_query"])),
            "required_terms": record["required_terms"],
            "negative_terms": record["negative_terms"],
            "review_status": record["review_status"],
        }


def load_rows(source: Path) -> list[dict]:
    seeds = []
    ids = set()
    for index, (method, row) in enumerate(source_rows(source), 1):
        values = {k: (row.get(k) or "").strip() for k in REQUIRED}
        seed_id = values["seed_id"]
        queries = [q.strip() for q in values["query_ru"].split("|") if q.strip()]
        if not all(values.values()) or not queries or not re.fullmatch(r"[A-Za-z0-9_-]{1,90}", seed_id):
            raise ValueError(f"Invalid or missing fields in seed record {index}")
        if seed_id in ids:
            raise ValueError(f"Duplicate seed_id in seed record {index}")
        ids.add(seed_id)
        seed = {
            "seed_id": seed_id,
            "title_or_keyword": values["title_or_keyword"],
            "product_clue": values["product_clue"],
            "ozon_query_terms_ru": queries,
            "category_hint": (row.get("category_hint") or "").strip() or None,
            "source_language": "zh-CN",
            "ozon_query_language": "ru-RU",
            "query_generation_status": "generated",
            "query_generation_method": method,
        }
        required_terms = (row.get("required_terms") or "").strip()
        negative_terms = (row.get("negative_terms") or "").strip()
        review_status = (row.get("review_status") or "").strip()
        if required_terms or negative_terms or review_status:
            notes = {
                "source_seed_id": seed_id,
                "source_product_clue": values["product_clue"],
                "required_terms": required_terms,
                "negative_terms": [
                    term.strip() for term in re.split(r"[；;]", negative_terms) if term.strip()
                ],
                "review_status": review_status,
            }
            seed["notes"] = json.dumps(notes, ensure_ascii=False, separators=(",", ":"))
        seeds.append(seed)
    if not seeds:
        raise ValueError("No seed records in source file")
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

