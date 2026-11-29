"""Read the current product queue from batch receipts without running workflow actions."""
from __future__ import annotations

from collections import Counter
from datetime import datetime
from functools import lru_cache
from pathlib import Path
import re
from urllib.parse import quote, urlsplit

from ozon_v2.adapters.fs_repo import FsRepo
from ozon_v2.app.result import Result
from ozon_v2.domain.pricing import PricingPolicy
from ozon_v2.domain.supplier_sku import SupplierSkuSelectionReceipt, stable_sha256
from ozon_v2.services.upload_status import upload_action_state
from ozon_v2.services.workbench_service import _is_public_https_url, _pricing_record_validation_errors
from ozon_v2.workbench.media_proof import locked_source_path


_SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
_FAILED = {"failed", "error", "declined", "rejected_by_ozon"}


@lru_cache(maxsize=72)
def _read_version(repo, path: Path, modified_ns: int, size: int):
    # FsRepo atomically replaces its JSON snapshots. The key identifies the version read.
    if path.suffix == ".jsonl":
        return repo._read_jsonl(path)
    return repo._read_json(path)


def _read(repo, directory: Path, name: str, default, suffix=".json"):
    path = directory / (name + suffix)
    try:
        stat = path.stat()
        return _read_version(repo, path, stat.st_mtime_ns, stat.st_size)
    except FileNotFoundError:
        return default


def _by_seed(rows):
    return {str(row["seed_id"]): row for row in rows if isinstance(row, dict) and row.get("seed_id")}


def _matches_candidate(row, slot):
    if not row:
        return False
    for key in ("slot_id", "candidate_revision", "ozon_product_id"):
        if row.get(key) and slot.get(key) and str(row[key]) != str(slot[key]):
            return False
    # Legacy snapshots can identify the revision by Ozon product ID.
    if slot.get("candidate_revision", 1) != 1 and not row.get("candidate_revision"):
        return bool(slot.get("ozon_product_id") and str(row.get("ozon_product_id")) == str(slot["ozon_product_id"]))
    return True


def _verified_selection(row):
    if not row:
        return False
    try:
        return SupplierSkuSelectionReceipt.from_dict(row).verify_hash()
    except (KeyError, TypeError, ValueError):
        return False


def _url(value):
    if isinstance(value, str):
        try:
            parts = urlsplit(value.strip())
            if _is_public_https_url(value) and not (parts.username or parts.password):
                return value.strip()
        except ValueError:
            pass
    return ""


def _photo(directory, seed_id, selection, master, product, candidate, review, seed):
    if locked_source_path(directory, seed_id, selection, master):
        return f"/api/batches/{quote(directory.name, safe='')}/media-proof/{quote(seed_id, safe='')}/source?thumb=1", "已锁定的 1688 主体原图"
    sku = selection.get("supplier_sku") or {}
    media = candidate.get("selected_sku_media") or {}
    sources = [
        ([master.get("source_image_url")], "已锁定的 1688 主体原图"),
        (sku.get("image_urls"), "已锁定的 1688 SKU 图"),
        (product.get("images"), "1688 商品相册参考图"),
        (media.get("selected_sku_images"), "Ozon 参考 SKU 图"),
        (media.get("main_gallery_images"), "Ozon 商品参考图"),
        ([review.get("ozon_main_image")], "Ozon 商品参考图"),
        ([seed.get("image_reference_when_available")], "种子参考图"),
    ]
    for images, label in sources:
        if isinstance(images, list):
            for value in images:
                if url := _url(value):
                    return url, label
    return "", ""


def _time(value):
    if isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value)
            if parsed.tzinfo:
                return parsed.timestamp()
        except (ValueError, OverflowError):
            pass
    return None


def _ready(directory, run, seed_id, preview, submission, selection, master, price, current_evidence):
    if not upload_action_state(True, preview, submission)["can_submit"]:
        return False
    client_id = run.get("seller_client_id")
    item = preview.get("seller_api_item") or {}
    original = preview.get("image_task_context") or {}
    original_master = original.get("subject_master") or {}
    bootstrap = preview.get("bootstrap_image") or {}
    if (not client_id or preview.get("seller_client_id") != client_id
            or preview.get("run_id") != directory.name or preview.get("seed_id") != seed_id
            or not item.get("offer_id") or stable_sha256([client_id, item]) != preview.get("confirmation_token")
            or not master.get("subject_master_sha256")
            or master["subject_master_sha256"] != original_master.get("subject_master_sha256")
            or selection.get("selection_sha256") != original_master.get("selection_sha256")
            or selection.get("supplier_sku_id") != (original.get("locked_supplier_sku") or {}).get("supplier_sku_id")
            or bootstrap.get("source") != "locked_1688_subject_original" or not _url(bootstrap.get("url"))
            or bootstrap.get("url") not in (master.get("source_image_urls") or [master.get("source_image_url")])
            or bootstrap.get("url") not in (item.get("images") or [])
            or price.get("status") != "confirmed" or not price.get("calculation") or _pricing_record_validation_errors(price)
            or price.get("supplier_sku_id") != selection.get("supplier_sku_id")
            or price.get("supplier_offer_id") != selection.get("supplier_offer_id")
            or not locked_source_path(directory, seed_id, selection, master)):
        return False
    prepared = _time(preview.get("prepared_at"))
    latest = max((_time(row.get(key)) or 0 for row, key in (
        (selection, "confirmed_at"), (master, "confirmed_at"), (price, "confirmed_at")
    )), default=0)
    return bool(prepared and prepared >= latest and current_evidence(seed_id, prepared, item, price))


def _blocked_detail(preview):
    blocked = preview.get("blocked_item") or {}
    fields = [str(row["label"]) for row in blocked.get("missing_required_fields") or []
              if isinstance(row, dict) and row.get("label")]
    if fields:
        return "上品预检缺少必填字段：" + "、".join(fields[:3])
    return str(preview.get("error") or "上次上品预检未通过。")


def _state(directory, run, seed_id, preview, submission, selection, master, price, current_evidence,
           product, review, candidate, pending, recapture):
    status = submission.get("status")
    if status == "accepted_by_ozon":
        return "submitted", "已建品", "Ozon 已回传建品成功。"
    if status == "submitted":
        return "processing", "已提交", "已取得上品任务回执，等待 Ozon 返回处理结果。"
    if status == "processing":
        return "processing", "平台处理中", "Ozon 正在处理已提交的商品。"
    if submission and status not in _FAILED:
        return "processing", "提交结果待核验", "已有提交记录，尚未取得确定结果。"
    if pending and not candidate:
        return "collecting", "替换后待采集", "原候选已退出，等待采集当前候选。"
    if recapture:
        return "collecting", "待重新采集供应商", "供应商资料需重新采集。"
    if _ready(directory, run, seed_id, preview, submission, selection, master, price, current_evidence):
        return "ready", "待确认提交", "当前锁定规格及定价已通过上品预检。"
    if status in _FAILED:
        return "blocked", "提交失败", "上一次建品提交失败，请核对上品记录。"
    if preview.get("status") == "blocked":
        return "blocked", "上品预检未通过", _blocked_detail(preview)
    if selection:
        return "draft", "待上品预检", "供应商 SKU 已锁定，等待核对当前上品资料。"
    if product or review.get("supplier_url"):
        return "review", "待核供应商 SKU", "请在供应商审核页确认实际可购的规格。"
    if candidate or review:
        return "collecting", "待采集供应商", "Ozon 候选已采集，等待关联供应商商品。"
    return "collecting", "待采集候选", "等待采集 Ozon 商品。"


def _removed(repo, run, directory, active_ids):
    receipts = _by_seed(_read(repo, directory, "rejected_seed_attempts", [], ".jsonl"))
    receipts.update(_by_seed(_read(repo, directory, "supplier_rejections", [], ".jsonl")))
    explicit = [*(run.get("excluded_seed_ids") or []), *(run.get("removed_seed_ids") or []),
                *(run.get("rejected_seed_ids") or [])]
    result = []
    for seed_id in dict.fromkeys([*receipts, *explicit]):
        if seed_id in active_ids:
            continue
        receipt = receipts.get(seed_id, {})
        replacement = str(receipt.get("replacement_seed_id") or "")
        result.append({"seed_id": seed_id, "title": receipt.get("title_or_keyword") or (receipt.get("seed") or {}).get("title_or_keyword") or "",
                       "disposition": "replaced" if replacement else "excluded", "stage": "已替换" if replacement else "已剔除",
                       "replacement_seed_id": replacement, "detail": receipt.get("reason") or ""})
    return result


def batch_queue(service, run_id: str) -> Result:
    """Project each current seed exactly once, in the order persisted by the run."""
    repo = service.repo
    if not isinstance(run_id, str) or not _SAFE_ID.fullmatch(run_id):
        return Result.failure("workbench.batch_not_found", "未找到该批次。")
    directory = repo.run_dir(run_id)
    if not directory.resolve().is_relative_to(repo.runs_dir.resolve()):
        return Result.failure("workbench.batch_not_found", "未找到该批次。")
    run = _read(repo, directory, "run", {})
    if not run:
        return Result.failure("workbench.batch_not_found", "未找到该批次。")

    def data(name, key):
        doc = _read(repo, directory, name, {})
        return doc.get(key) if doc.get("run_id", run_id) == run_id else None

    def mapped(name, key="items"):
        return data(name, key) or {}

    def rows(name, key):
        return _by_seed(data(name, key) or [])

    seeds = _by_seed(_read(repo, directory, "sampled_seeds", []))
    ids = list(dict.fromkeys(run.get("sampled_seed_ids", list(seeds))))
    slots = _by_seed(run.get("candidate_slots") or [])
    draft = rows("ozon_collection_draft", "ozon_candidates")
    final = rows("ozon_collection_result", "ozon_candidates")
    reviews = rows("supplier_review", "items")
    products = rows("supplier_collection_result", "supplier_products")
    supplier_draft = rows("supplier_selection_draft", "supplier_products")
    locks = mapped("supplier_sku_selections", "selections")
    masters = mapped("subject_masters")
    prices = mapped("pricing_evidence")
    previews = mapped("upload_previews")
    submissions = mapped("upload_submissions")
    pending = set(run.get("replacement_pending_seed_ids") or [])
    recapture = set(run.get("supplier_recapture_seed_ids") or [])

    def current_evidence(seed_id, prepared, item, price):
        candidate = final.get(seed_id)
        template = rows("attribute_template_result", "seed_templates").get(seed_id, {})
        schema = template.get("seller_attribute_template") or {}
        if (not _matches_candidate(candidate, slots.get(seed_id, {})) or not template.get("upload_attribute_schema")
                or str(template.get("source_ozon_product_id")) != str(candidate.get("ozon_product_id"))
                or not all(schema.get(k) and str(schema[k]) == str(item.get(k)) for k in ("type_id", "description_category_id"))
                or price.get("parameter_snapshot") != PricingPolicy.from_mapping(repo.load_pricing_settings()).to_dict()):
            return False
        # These snapshots have no per-product modification time. A newer file
        # conservatively calls for a fresh preview, even when another item changed.
        related = (directory / name for name in ("attribute_template_result.json", "supplier_collection_result.json",
                                                "ozon_collection_result.json"))
        return all(file.is_file() and file.stat().st_mtime <= prepared for file in related) and prepared >= max(
            _time(mapped("required_attribute_evidence").get(seed_id, {}).get("updated_at")) or 0,
            _time(mapped("generated_content_result").get(seed_id, {}).get("completed_at")) or 0)

    items = []
    for seed_id in ids:
        seed, slot = seeds.get(seed_id, {}), slots.get(seed_id, {})
        candidate = next((row for row in (final.get(seed_id), draft.get(seed_id))
                          if _matches_candidate(row, slot)), {})
        review = reviews.get(seed_id, {})
        stale_review = bool(review and (not _matches_candidate(review, slot) or (candidate and review.get("ozon_product_id")
                            and str(review["ozon_product_id"]) != str(candidate.get("ozon_product_id")))))
        if stale_review:
            review = {}
        reviewed_offer = FsRepo._supplier_offer_id_from_product(review)
        options = (products.get(seed_id), supplier_draft.get(seed_id))
        product = next((row for row in options if row and (not reviewed_offer or
                        FsRepo._supplier_offer_id_from_product(row) == reviewed_offer)), {})
        offer = FsRepo._supplier_offer_id_from_product(product)
        if stale_review or (seed_id in pending and not candidate) or seed_id in recapture or (offer and reviewed_offer and offer != reviewed_offer):
            product, offer = {}, ""
        selection = locks.get(seed_id, {})
        product_id = str(slot.get("ozon_product_id") or candidate.get("ozon_product_id") or review.get("ozon_product_id") or seed_id)
        if (not _verified_selection(selection) or not selection.get("supplier_sku_id")
                or selection.get("run_id") != run_id or str(selection.get("product_id") or "") != product_id
                or (offer or reviewed_offer) != selection.get("supplier_offer_id")
                or seed_id in recapture or (seed_id in pending and not candidate)):
            selection = {}
        master = masters.get(seed_id, {}).get("subject_master") or {}
        if not selection or any(master.get(k) != selection.get(k) for k in ("product_id", "run_id", "selection_sha256", "supplier_sku_id")):
            master = {}
        preview, submission = previews.get(seed_id, {}), submissions.get(seed_id, {})
        if any(submission.get(k, v) != v for k, v in (("run_id", run_id), ("seed_id", seed_id))):
            submission = {}
        sku = selection.get("supplier_sku") or {}
        spec = sku.get("raw_label") or " · ".join(str(v) for v in (sku.get("selected_options") or {}).values() if v)
        status, stage, detail = _state(directory, run, seed_id, preview, submission, selection, master, prices.get(seed_id, {}),
                                       current_evidence, product, review, candidate, seed_id in pending, seed_id in recapture)
        image, image_label = _photo(directory, seed_id, selection, master, product, candidate, review, seed)
        category = candidate.get("leaf_category") or candidate.get("category_path") or seed.get("category_hint") or ""
        items.append({"seed_id": seed_id, "title": product.get("title") or candidate.get("title") or review.get("ozon_title") or seed.get("title_or_keyword") or "",
                      "spec": spec, "sku_id": selection.get("supplier_sku_id") or "",
                      "offer_id": str(offer or reviewed_offer or ""), "seller_offer_id": str(submission.get("offer_id") or (preview.get("seller_api_item") or {}).get("offer_id") or ""),
                      "image_url": image, "image_label": image_label, "status": status, "stage": stage,
                      "category": category, "category_source": "Ozon 参考类目" if candidate.get("leaf_category") or candidate.get("category_path") else ("种子类目提示" if category else ""),
                      "detail": detail})
    return Result.success("workbench.batch_queue", "已读取批次商品队列。", {
        "run_id": run_id, "items": items, "counts": dict(Counter(item["status"] for item in items)),
        "removed_items": _removed(repo, run, directory, set(ids)),
    })
