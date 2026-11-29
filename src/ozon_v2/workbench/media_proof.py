"""Read-only projections of the media bound to a batch's current supplier SKU."""

from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from functools import lru_cache
from hashlib import file_digest, sha256
from io import BytesIO
from pathlib import Path
import re
import sqlite3
from urllib.parse import quote

from PIL import Image, ImageOps

from ozon_v2.adapters.fs_repo import FsRepo
from ozon_v2.images.visual_design import SCENE_SLOTS


_IMAGE_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}
_SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")


def _read_optional(loader, run_id, default):
    try:
        return loader(run_id)
    except FileNotFoundError:
        return default


def _scoped_image(value, directories: tuple[Path, ...], runtime_root: Path) -> Path | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        declared = Path(value)
        if declared.suffix.lower() not in _IMAGE_TYPES:
            return None
        for directory in directories:
            if not declared.is_relative_to(directory):
                continue
            directory = directory.resolve(strict=True)
            file = declared.resolve(strict=True)
            if directory.is_relative_to(runtime_root.resolve()) and file.is_relative_to(directory) and file.is_file():
                return file
    except (OSError, ValueError, RuntimeError):
        pass
    return None


def _same_identity(run_id, selection, master):
    keys = ("product_id", "supplier_sku_id", "selection_sha256")
    return (selection.get("run_id") == master.get("run_id") == run_id
            and all(selection.get(key) and selection[key] == master.get(key) for key in keys))


@lru_cache(maxsize=256)
def _observed_digest(path, modified_ns, size):
    with path.open("rb") as source:
        return file_digest(source, "sha256").hexdigest()


def locked_source_path(run_dir: Path, seed_id: str, selection: dict, master: dict) -> Path | None:
    if not _SAFE_ID.fullmatch(seed_id) or not _same_identity(run_dir.name, selection, master):
        return None
    if not re.fullmatch(r"[0-9a-fA-F]{64}", str(master.get("source_sha256") or "")):
        return None
    directory = run_dir / "image_generation" / "subject_masters" / seed_id
    source = _scoped_image(master.get("source_path"), (directory,), run_dir)
    if source:
        try:
            stat = source.stat()
            if _observed_digest(source, stat.st_mtime_ns, stat.st_size) == master["source_sha256"].lower():
                return source
        except OSError:
            pass
    return None


@dataclass(frozen=True)
class _Asset:
    path: Path
    sha: str = ""

    def load(self, thumbnail: bool):
        try:
            if thumbnail:
                stat = self.path.stat()
                return _thumbnail(self, stat.st_mtime_ns, stat.st_size)
            content = self.path.read_bytes()
            if self.sha and sha256(content).hexdigest() != self.sha.lower():
                return None
            return content, _IMAGE_TYPES[self.path.suffix.lower()]
        except (OSError, ValueError, Image.DecompressionBombError):
            return None


@lru_cache(maxsize=128)
def _thumbnail(asset, modified_ns, size):
    original = asset.load(False)
    if original is None:
        return None
    with Image.open(BytesIO(original[0])) as image:
        image.thumbnail((360, 360))
        thumb = ImageOps.exif_transpose(image).convert("RGB")
        buf = BytesIO()
        thumb.save(buf, "JPEG", quality=79)
    return buf.getvalue(), "image/jpeg"


class MediaProof:
    def __init__(self, repo: FsRepo):
        self.repo = repo

    def has_run(self, run_id):
        if not _SAFE_ID.fullmatch(run_id):
            return False
        path = (self.repo.run_dir(run_id) / "run.json").resolve()
        return path.is_relative_to(self.repo.runs_dir.resolve()) and path.is_file()

    def _bindings(self, run_id):
        def rows(loader, key):
            return _read_optional(loader, run_id, {}).get(key) or {}
        return (
            rows(self.repo.load_supplier_sku_selections, "selections"),
            rows(self.repo.load_subject_masters, "items"),
            rows(self.repo.load_upload_submissions, "items"),
        )

    def _package(self, run_id, seed_id, submission, master):
        package_id = submission.get("image_task_package_id") or ""
        if (not _SAFE_ID.fullmatch(str(package_id)) or submission.get("run_id") != run_id
                or submission.get("seed_id") != seed_id):
            return {}
        found = self.repo.find_image_task_package(package_id)
        if not found:
            return {}
        package = found[1]
        evidence = package.get("evidence") or {}
        subject = evidence.get("subject_master") or {}
        if (package.get("package_id") == package_id and package.get("run_id") == run_id
                and package.get("seed_id") == seed_id and _same_identity(run_id, master, subject)
                and master.get("subject_master_sha256") and master["subject_master_sha256"] == subject.get("subject_master_sha256")
                and (evidence.get("locked_supplier_sku") or {}).get("supplier_sku_id") == master.get("supplier_sku_id")):
            return package
        return {}

    def _legacy(self, run_id, job_id, master):
        # The legacy queue constructor migrates its DB. Opening it read-only keeps this view side-effect free.
        db = self.repo.runtime_root / "image_generation" / "ozon_image_jobs.sqlite3"
        if not job_id or not db.is_file():
            return "", []
        try:
            with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
                conn.row_factory = sqlite3.Row
                job = conn.execute("SELECT * FROM image_jobs WHERE job_id=? AND run_id=?", (job_id, run_id)).fetchone()
                if not job or not _same_identity(run_id, master, dict(job)) or job["subject_master_sha256"] != master.get("subject_master_sha256"):
                    return "", []
                slots = conn.execute("SELECT slot_id,accepted_path AS path,status FROM image_slots WHERE job_id=?", (job_id,))
                return job["status"], [dict(row) for row in slots]
        except sqlite3.Error:
            return "", []

    def _product(self, run_id, seed_id, bindings):
        selections, subjects, submissions = bindings
        selection = selections.get(seed_id) or {}
        entry = subjects.get(seed_id) or {}
        master = entry.get("subject_master") or {}
        run_dir = self.repo.run_dir(run_id)
        source = locked_source_path(run_dir, seed_id, selection, master)
        assets = {"source": _Asset(source, master["source_sha256"])} if source else {}
        base_url = f"/api/batches/{quote(run_id)}/media-proof/{quote(seed_id)}"
        package, records, job_status = {}, [], ""
        file_roots = (run_dir / "image_generation" / "media" / seed_id,)
        if _same_identity(run_id, selection, master):
            package = self._package(run_id, seed_id, submissions.get(seed_id) or {}, master)
            if package:
                # Older packages use a package-specific output tree outside the batch's run directory.
                file_roots += (self.repo.runtime_root / "media_output" / package["package_id"],)
                records = (package.get("generated_media") or {}).get("images") or []
                grid = package.get("grid_checkpoint") or {}
                anchor = _scoped_image(grid.get("white_anchor_path"), file_roots, self.repo.runtime_root)
                if anchor and grid.get("white_anchor_sha256"):
                    assets["anchor"] = _Asset(anchor, grid["white_anchor_sha256"])
            elif not (submissions.get(seed_id) or {}).get("image_task_package_id"):
                job_status, records = self._legacy(run_id, entry.get("image_job_id"), master)
                file_roots = (self.repo.runtime_root,)
        by_slot = {}
        for index, record in enumerate(records):
            record = {"path": record} if isinstance(record, str) else record
            if not isinstance(record, dict):
                continue
            slot_id = record.get("slot_id") or (SCENE_SLOTS[index] if index < len(SCENE_SLOTS) else None)
            if slot_id in SCENE_SLOTS:
                by_slot[slot_id] = record
        frames = []
        for slot, slot_id in enumerate(SCENE_SLOTS, 1):
            row = by_slot.get(slot_id) or {}
            file = _scoped_image(row.get("path"), file_roots, self.repo.runtime_root)
            key = f"frame/{slot}"
            if file:
                assets[key] = _Asset(file, str(row.get("sha256") or ""))
            label = ("封面主图" if slot == 1 else "第二主图") if slot <= 2 else f"详情图 {slot - 2:02d}"
            frames.append({"slot": slot, "slot_id": slot_id, "label": label, "url": f"{base_url}/{key}" if file else None,
                           "recorded_status": row.get("status") if job_status else None})
        verification = (package.get("result") or {}).get("media_verification") or {}
        repair_request = package.get("repair_request") if isinstance(package.get("repair_request"), dict) else {}
        active_repair_slots = (
            set(repair_request.get("slot_ids") or [])
            if package.get("status") in {"grid_ready", "in_progress"}
            else set()
        )
        sku = selection.get("supplier_sku") or {}
        options = sku.get("selected_options") or {}
        option_label = " · ".join(f"{name} {value}" for name, value in options.items()) if isinstance(options, dict) else ""
        return ({
            "seed_id": seed_id, "spec": sku.get("raw_label") or option_label or selection.get("supplier_sku_id") or "",
            "supplier_sku_id": selection.get("supplier_sku_id"), "selection_sha256": selection.get("selection_sha256"),
            "source_url": f"{base_url}/source" if "source" in assets else None,
            "anchor_url": f"{base_url}/anchor" if "anchor" in assets else None,
            "package_id": package.get("package_id"),
            "package_status": package.get("status"), "job_status": job_status or None, "frames": frames,
            "gallery_confirmed": package.get("status") == "completed" and verification.get("gallery_confirmed") is True,
            "repair_slot_ids": sorted(active_repair_slots),
        }, assets)

    def catalog(self, run_id, seed_id=None):
        if not self.has_run(run_id):
            return None
        seeds = _read_optional(self.repo.load_sampled_seeds, run_id, [])
        names = {seed.seed_id: seed.title_or_keyword for seed in seeds}
        for loader, key in ((self.repo.load_ozon_collection_result, "ozon_candidates"),
                            (self.repo.load_supplier_collection_result, "supplier_products")):
            for row in _read_optional(loader, run_id, {}).get(key) or []:
                candidate_id = row.get("seed_id")
                if candidate_id:
                    names[candidate_id] = row.get("title") or names.get(candidate_id, candidate_id)
        bindings = self._bindings(run_id)
        for binding in bindings:
            for candidate_id in binding:
                names.setdefault(candidate_id, candidate_id)
        products = []
        for candidate_id, name in names.items():
            if not _SAFE_ID.fullmatch(candidate_id) or (seed_id is not None and seed_id != candidate_id):
                continue
            product, _ = self._product(run_id, candidate_id, bindings)
            products.append({**product, "name": name})
        return {"run_id": run_id, "products": products}

    def asset(self, run_id, seed_id, key, thumbnail=False):
        if not self.has_run(run_id) or not _SAFE_ID.fullmatch(seed_id):
            return None
        _, assets = self._product(run_id, seed_id, self._bindings(run_id))
        selected = assets.get(key)
        return selected.load(thumbnail) if selected else None
