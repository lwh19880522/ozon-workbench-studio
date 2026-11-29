from __future__ import annotations

import contextlib
import contextvars
import hashlib
import http.client
import json
import re
import ssl
import urllib.error
import urllib.request
from collections.abc import Iterator
from typing import Any

from ozon_v2.adapters.fs_repo import FsRepo
from ozon_v2.domain.models import ExistingStoreProduct
from ozon_v2.domain.policies import normalize_identity_text


_PINNED_SELLER_CLIENT_ID: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "ozon_v2_pinned_seller_client_id",
    default=None,
)

_SENSITIVE_KV_RE = re.compile(
    r"(?i)\b(api[-_]?key|client[-_]?id|authorization|x-api-key|access[-_]?token|secret)\b"
    r"(\s*[:=]\s*)"
    r"(\"[^\"]*\"|'[^']*'|[^\s,;}\]]+)"
)
_BEARER_RE = re.compile(r"(?i)\b(Bearer\s+)[A-Za-z0-9._~+/=-]+")


def _fingerprint_secret(value: str | None) -> str:
    normalized = str(value or "").strip()
    if not normalized:
        return "<empty>"
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:8]
    return f"sha256:{digest}"


def _redact_text(text: str, secrets: tuple[str, ...] = (), *, max_length: int = 300) -> str:
    redacted = str(text or "")
    for secret in sorted({s for s in secrets if s}, key=len, reverse=True):
        redacted = redacted.replace(secret, "[REDACTED]")
    redacted = _SENSITIVE_KV_RE.sub(r"\1\2[REDACTED]", redacted)
    redacted = _BEARER_RE.sub(r"\1[REDACTED]", redacted)
    return redacted[:max_length]


class SellerApiError(RuntimeError):
    pass


def validate_video_template_fields(fields: list[dict[str, Any]]) -> None:
    """Reject unusable category mappings before any gallery or video write."""
    has_video = False
    for field in fields:
        if not isinstance(field, dict):
            continue
        kind = field.get("kind")
        key = str(field.get("attribute_id") or "").strip()
        if not key or kind not in ("video_url", "video_cover_url", "video_cover_image_url", "video_title"):
            continue
        if not key.isascii() or not key.isdecimal() or int(key) <= 0:
            raise SellerApiError("This Seller API category template contains an invalid video attribute ID.")
        if kind in ("video_url", "video_cover_url"):
            has_video = True
    if not has_video:
        raise SellerApiError("This Seller API category template exposes no video URL attribute.")


class SellerCredentialMismatchError(SellerApiError):
    """Raised before HTTP when loaded credentials do not match the pinned seller client."""


class SellerImportOutcomeUnknown(SellerApiError):
    """Raised when a mutating Seller API request may have succeeded on the server."""

    def __init__(
        self,
        message: str,
        *,
        path: str | None = None,
        status_code: int | None = None,
        reason: str | None = None,
    ) -> None:
        super().__init__(message)
        self.path = path
        self.status_code = status_code
        self.reason = reason


class SellerDictionaryResolutionError(SellerApiError):
    """Keep distinct exact matches available for an evidence-based decision."""

    def __init__(self, message: str, candidates: list[dict[str, Any]]) -> None:
        super().__init__(message)
        self.candidates = candidates


@contextlib.contextmanager
def pin_seller_client_id(expected_client_id: str) -> Iterator[str]:
    """Freeze the expected seller client_id for the duration of a service operation."""
    expected = str(expected_client_id or "").strip()
    if not expected:
        raise SellerApiError("Expected seller client_id is required to pin seller context.")
    current = _PINNED_SELLER_CLIENT_ID.get()
    if current is not None and current != expected:
        raise SellerCredentialMismatchError(
            "Seller context is already pinned to a different client_id "
            f"(active={_fingerprint_secret(current)}, requested={_fingerprint_secret(expected)})."
        )
    token = _PINNED_SELLER_CLIENT_ID.set(expected)
    try:
        yield expected
    finally:
        _PINNED_SELLER_CLIENT_ID.reset(token)


class SellerApiAdapter:
    def __init__(self, repo: FsRepo | None = None, base_url: str = "https://api-seller.ozon.ru",
                 *, expected_client_id: str | None = None) -> None:
        self.repo = repo or FsRepo()
        self.expected_client_id = None if expected_client_id is None else str(expected_client_id).strip()
        if expected_client_id is not None and not self.expected_client_id:
            raise SellerApiError("expected_client_id must be a non-empty Ozon Seller client ID.")
        self.base_url = base_url.rstrip("/")

    def fetch_existing_products(self, page_limit: int | None = None) -> list[ExistingStoreProduct]:
        credentials = self.repo.load_credentials()
        if not credentials:
            raise SellerApiError("Seller credentials are missing.")

        product_refs = self._fetch_product_refs(page_limit=page_limit)
        if not product_refs:
            return []

        info_by_id = self._fetch_product_info([int(item["product_id"]) for item in product_refs])
        products: list[ExistingStoreProduct] = []
        for ref in product_refs:
            product_id = str(ref["product_id"])
            info = info_by_id.get(product_id, {})
            title = str(info.get("name") or ref.get("offer_id") or product_id)
            category_id = info.get("description_category_id") or info.get("category_id")
            primary_image = _first_string(info.get("primary_image")) or _first_string(info.get("images"))
            products.append(
                ExistingStoreProduct(
                    store_product_id=product_id,
                    offer_id_when_available=str(ref.get("offer_id") or info.get("offer_id") or ""),
                    title=title,
                    brand=None,
                    category_path=f"description_category_id:{category_id}" if category_id else None,
                    main_image_reference=primary_image,
                    selected_sku_or_options_when_available={"sku": ref.get("sku")} if ref.get("sku") else {},
                    product_url_when_available=f"https://www.ozon.ru/product/{product_id}/",
                    normalized_identity_key=normalize_identity_text(title),
                    notes="refreshed from Ozon Seller API",
                )
            )
        return products

    def resolve_attribute_template(self, category_candidate: dict[str, Any]) -> dict[str, Any]:
        match = self._match_description_category(category_candidate)
        return self._attribute_template_for_match(match)

    def search_description_categories(self, query: str) -> list[dict[str, Any]]:
        tokens = _context_tokens(_normalize_category_text(query))
        if not tokens:
            return []
        return [node for node in _iter_description_category_nodes(self._fetch_description_category_tree())
                if all(token in _normalize_category_text(node["matched_category_path"])
                       for token in tokens)][:50]

    def resolve_exact_attribute_template(self, category_id: int, type_id: int) -> dict[str, Any]:
        node = next((node for node in _iter_description_category_nodes(self._fetch_description_category_tree())
                     if node["description_category_id"] == category_id and node["type_id"] == type_id), None)
        if node is None:
            raise SellerApiError("Selected Seller category/type is unavailable or disabled.")
        return self._attribute_template_for_match({**node, "match_confidence": "operator_reviewed", "match_score": 100})

    def _attribute_template_for_match(self, match: dict[str, Any]) -> dict[str, Any]:
        attributes = self._fetch_description_category_attributes(
            int(match["description_category_id"]),
            int(match["type_id"]),
        )
        schema = [_normalize_upload_attribute(item) for item in attributes]
        schema = [item for item in schema if item["attribute_id"]]
        if not schema:
            raise SellerApiError("Seller category attribute template did not return upload attributes.")
        return {
            "source": "ozon_seller_api_description_category_attribute",
            "description_category_id": match["description_category_id"],
            "type_id": match["type_id"],
            "matched_category_path": match["matched_category_path"],
            "match_confidence": match["match_confidence"],
            "match_score": match["match_score"],
            "upload_attribute_schema": schema,
        }

    def _match_description_category(self, category_candidate: dict[str, Any]) -> dict[str, Any]:
        target_path = str(category_candidate.get("category_path") or "")
        target_leaf = str(category_candidate.get("leaf_category") or "")
        target_url = str(category_candidate.get("category_url") or category_candidate.get("category_id") or "")
        target_title = str(category_candidate.get("product_title") or "")
        target_product_type = str(category_candidate.get("product_type") or "")
        target_key = _normalize_category_text(" ".join([target_path, target_leaf, target_url]))
        if not target_key:
            raise SellerApiError("Public Ozon category evidence is missing.")

        tree = self._fetch_description_category_tree()
        matches: list[dict[str, Any]] = []
        for node in _iter_description_category_nodes(tree):
            if not node.get("description_category_id") or node.get("type_id") is None:
                continue
            assessment = assess_category_template_match(
                category_path=target_path,
                leaf_category=target_leaf,
                matched_category_path=str(node["matched_category_path"]),
                product_title=target_title,
                product_type=target_product_type,
                category_url=target_url,
            )
            score = assessment["match_score"]
            if assessment["credible"] and score >= 35:
                item = dict(node)
                item["match_score"] = score
                item["match_confidence"] = "high" if score >= 80 else "medium" if score >= 35 else "low"
                item["match_evidence"] = assessment
                matches.append(item)
        if not matches:
            raise SellerApiError("Could not match public Ozon category to Seller description category template.")
        matches.sort(key=lambda item: item["match_score"], reverse=True)
        return matches[0]

    def _fetch_description_category_tree(self) -> list[dict[str, Any]]:
        payload = self._post_json("/v1/description-category/tree", {"language": "DEFAULT"})
        result = payload.get("result", [])
        if not isinstance(result, list):
            raise SellerApiError("Seller category tree response has invalid shape.")
        return result

    def _fetch_description_category_attributes(
        self,
        description_category_id: int,
        type_id: int,
    ) -> list[dict[str, Any]]:
        payload = self._post_json(
            "/v1/description-category/attribute",
            {
                "description_category_id": description_category_id,
                "type_id": type_id,
                "language": "DEFAULT",
            },
        )
        result = payload.get("result", [])
        if isinstance(result, dict):
            result = result.get("attributes", [])
        if not isinstance(result, list):
            raise SellerApiError("Seller attribute template response has invalid shape.")
        return result

    def attribute_dictionary_options(
        self, *, description_category_id: int, type_id: int,
        attribute_id: int, query: str = "",
    ) -> dict[str, Any]:
        """Read platform choices without selecting or changing a product fact."""
        query = str(query or "").strip()
        request = {
            "description_category_id": description_category_id,
            "type_id": type_id, "attribute_id": attribute_id,
        }
        if query:
            path = "/v1/description-category/attribute/values/search"
            request.update(value=query, limit=100)
        else:
            path = "/v1/description-category/attribute/values"
            request.update(language="DEFAULT", last_value_id=0, limit=1000)
        payload = self._post_json(path, request)
        rows = payload.get("result")
        if not isinstance(rows, list):
            raise SellerApiError("Seller attribute options response has invalid shape.")
        choices = []
        for row in rows:
            if not isinstance(row, dict) or not row.get("id") or not isinstance(row.get("value"), str):
                raise SellerApiError("Seller attribute option is missing its id or value.")
            choices.append({"dictionary_value_id": row["id"], "value": row["value"],
                            "info": str(row.get("info") or "")})
        # Search is always a subset. A paginated first page must never become
        # an exhaustive whitelist that rejects otherwise valid brand values.
        return {"options": choices, "query": query,
                "complete": not query and payload.get("has_next") is False,
                "has_next": payload.get("has_next"), "source": path}

    def resolve_attribute_dictionary_value(
        self,
        *,
        description_category_id: int,
        type_id: int,
        attribute_id: int,
        value: str,
    ) -> dict[str, Any]:
        words = str(value or "").strip().split()
        candidates = [
            " ".join(words[:length])
            for length in range(len(words), 0, -1)
        ]
        seen: set[str] = set()
        for candidate in candidates:
            target = _normalize_category_text(candidate)
            if not target or target in seen:
                continue
            seen.add(target)
            payload = self._post_json(
                "/v1/description-category/attribute/values/search",
                {
                    "attribute_id": attribute_id,
                    "description_category_id": description_category_id,
                    "type_id": type_id,
                    "value": candidate,
                    "limit": 100,
                },
            )
            result = payload.get("result", [])
            if isinstance(result, dict):
                result = result.get("values") or result.get("items") or []
            if not isinstance(result, list):
                raise SellerApiError(
                    "Seller attribute dictionary response has invalid shape."
                )
            exact_matches = []
            exact_candidate_details = []
            for item in result:
                if not isinstance(item, dict):
                    continue
                visible_value = str(
                    item.get("value") or item.get("name") or ""
                ).strip()
                value_id = (
                    item.get("id")
                    or item.get("value_id")
                    or item.get("dictionary_value_id")
                )
                if (
                    value_id is None
                    or _normalize_category_text(visible_value) != target
                ):
                    continue
                exact_matches.append(
                    {
                        "dictionary_value_id": value_id,
                        "value": visible_value,
                    }
                )
                exact_candidate_details.append({
                    "dictionary_value_id": value_id,
                    "value": visible_value,
                    "info": str(item.get("info") or ""),
                    "picture": str(item.get("picture") or ""),
                })
            unique_matches = {
                str(match["dictionary_value_id"]): match
                for match in exact_matches
            }
            if len(unique_matches) == 1:
                return next(iter(unique_matches.values()))
            if len(unique_matches) > 1:
                details = {str(item["dictionary_value_id"]): item for item in exact_candidate_details}
                candidates = list(details.values())
                labels = "; ".join(
                    f"{item['value']} (ID {item['dictionary_value_id']}, {item['info'] or '未提供说明'})"
                    for item in candidates
                )
                raise SellerDictionaryResolutionError(
                    f"字段 {attribute_id} 的 {value} 匹配到多个同名词典项，需要核对身份：{labels}",
                    candidates,
                )
        raise SellerApiError(
            f"Could not resolve one exact dictionary value for attribute {attribute_id}: {value}"
        )

    def import_products(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        if not items:
            raise SellerApiError("At least one product is required for Seller API import.")
        if len(items) > 100:
            raise SellerApiError("Seller API product import accepts at most 100 products.")
        payload = self._post_json("/v3/product/import", {"items": items})
        if not isinstance(payload, dict):
            raise SellerImportOutcomeUnknown(
                "Seller API product import returned an invalid response shape.",
                path="/v3/product/import",
                reason="invalid_response_shape",
            )
        raw_result = payload.get("result")
        if raw_result is not None and not isinstance(raw_result, dict):
            raise SellerImportOutcomeUnknown(
                "Seller API product import returned an invalid result shape.",
                path="/v3/product/import",
                reason="invalid_result_shape",
            )
        result = raw_result if isinstance(raw_result, dict) else {}
        if "task_id" in result and result["task_id"] is not None:
            raw_task_id = result["task_id"]
        else:
            raw_task_id = payload.get("task_id")
        if raw_task_id is None:
            raise SellerImportOutcomeUnknown(
                "Seller API product import did not return a task_id.",
                path="/v3/product/import",
                reason="missing_task_id",
            )
        task_id = self._parse_valid_task_id(raw_task_id)
        if task_id is None:
            raise SellerImportOutcomeUnknown(
                "Seller API product import returned an invalid task_id.",
                path="/v3/product/import",
                reason="invalid_task_id",
            )
        return {"task_id": task_id}

    @staticmethod
    def _parse_valid_task_id(raw_task_id: Any) -> int | None:
        if isinstance(raw_task_id, bool):
            return None
        if isinstance(raw_task_id, int):
            return raw_task_id if raw_task_id > 0 else None
        if isinstance(raw_task_id, str):
            stripped = raw_task_id.strip()
            if stripped.isascii() and stripped.isdigit():
                parsed = int(stripped)
                return parsed if parsed > 0 else None
        return None

    def get_product_import_info(self, task_id: int) -> dict[str, Any]:
        payload = self._post_json("/v1/product/import/info", {"task_id": task_id})
        result = payload.get("result", payload)
        if not isinstance(result, dict):
            raise SellerApiError("Seller API product import status has invalid shape.")
        return result

    def get_product_state_by_offer_id(self, offer_id: str) -> dict[str, Any]:
        normalized_offer_id = str(offer_id or "").strip()
        if not normalized_offer_id:
            raise SellerApiError("Seller product state lookup requires an offer_id.")
        payload = self._post_json(
            "/v3/product/list",
            {
                "filter": {
                    "offer_id": [normalized_offer_id],
                    "visibility": "ALL",
                },
                "last_id": "",
                "limit": 1000,
            },
        )
        result = payload.get("result") if isinstance(payload, dict) else None
        refs = result.get("items") if isinstance(result, dict) else None
        if not isinstance(refs, list):
            raise SellerApiError("Ozon returned an incomplete product list during offer lookup.")
        if not refs:
            if result.get("total") not in (None, 0, "0") or result.get("last_id"):
                raise SellerApiError("Ozon returned an inconclusive empty product list during offer lookup.")
            return {}
        exact_ref = next(
            (
                item
                for item in refs
                if isinstance(item, dict)
                and str(item.get("offer_id") or "").strip()
                == normalized_offer_id
            ),
            None,
        )
        if not isinstance(exact_ref, dict):
            raise SellerApiError("Ozon returned products without the exact requested offer ID.")
        product_id = exact_ref.get("product_id") or exact_ref.get("id")
        try:
            product_id = int(product_id)
        except (TypeError, ValueError) as exc:
            raise SellerApiError("The requested offer has no valid Ozon product ID.") from exc
        if product_id <= 0:
            raise SellerApiError("The requested offer has no valid Ozon product ID.")
        info_by_id = self._fetch_product_info([product_id])
        info = info_by_id.get(str(product_id), {})
        statuses = info.get("statuses") if isinstance(info.get("statuses"), dict) else {}
        errors = info.get("errors") if isinstance(info.get("errors"), list) else []
        is_created = info.get("is_created")
        if is_created is None:
            is_created = statuses.get("is_created", exact_ref.get("is_created"))
        return {
            "offer_id": normalized_offer_id,
            "product_id": int(product_id),
            "sku": info.get("sku", exact_ref.get("sku")),
            "is_created": is_created,
            "validation_status": statuses.get("validation_status"),
            "statuses": statuses,
            "errors": errors,
        }

    def replace_product_pictures(
        self,
        *,
        product_id: int,
        images: list[str],
    ) -> dict[str, Any]:
        if int(product_id) <= 0:
            raise SellerApiError("A positive Ozon product_id is required.")
        normalized_images = [str(url or "").strip() for url in images]
        if not normalized_images:
            raise SellerApiError("At least one product picture is required.")
        if any(not url.startswith("https://") for url in normalized_images):
            raise SellerApiError("Every product picture must use a public HTTPS URL.")
        payload = self._post_json(
            "/v1/product/pictures/import",
            {
                "product_id": int(product_id),
                "images": normalized_images,
                "images360": [],
            },
        )
        result = payload.get("result", payload)
        if not isinstance(result, dict):
            raise SellerApiError("Seller API picture import returned an invalid result.")
        return result

    def get_product_media_readback(self, product_id: int) -> dict[str, Any]:
        """Read exact-product media and attributes; a submitted task is not completion."""
        if int(product_id) <= 0:
            raise SellerApiError("A positive Ozon product_id is required.")
        pictures_payload = self._post_json(
            "/v2/product/pictures/info", {"product_id": [str(product_id)]}
        )
        attributes_payload = self._post_json(
            "/v4/product/info/attributes",
            {"filter": {"product_id": [int(product_id)], "visibility": "ALL"},
             "limit": 100, "sort_dir": "ASC"},
        )
        def exact(rows: Any) -> dict[str, Any]:
            return next((row for row in rows if isinstance(row, dict)
                         and str(row.get("product_id") or row.get("id")) == str(product_id)), {})
        return {
            "product_id": int(product_id),
            "pictures": exact(pictures_payload.get("items") or []),
            "attributes": exact(attributes_payload.get("result") or []),
        }

    def attach_product_video_assets(
        self,
        *,
        seller_api_item: dict[str, Any],
        video_url: str,
        video_cover_url: str,
        video_template_fields: list[dict[str, Any]],
        image_urls: list[str],
    ) -> dict[str, Any]:
        normalized_video = str(video_url or "").strip()
        normalized_cover = str(video_cover_url or "").strip()
        if not normalized_video.startswith("https://"):
            raise SellerApiError("Product video must use a public HTTPS URL.")
        if not normalized_cover.startswith("https://"):
            raise SellerApiError("Product video cover must use a public HTTPS URL.")
        if not isinstance(seller_api_item, dict) or not seller_api_item.get("offer_id"):
            raise SellerApiError("The original Seller API item is required for video update.")
        if not image_urls or any(
            not str(url or "").strip().startswith("https://") for url in image_urls
        ):
            raise SellerApiError("The reviewed public product gallery is required.")

        validate_video_template_fields(video_template_fields)
        values_by_kind = {
            "video_url": normalized_video,
            "video_cover_url": normalized_video,
            "video_cover_image_url": normalized_cover,
            "video_title": "Видео о товаре",
        }
        video_attributes: list[dict[str, Any]] = []
        for field in video_template_fields:
            if not isinstance(field, dict):
                continue
            field_id = str(field.get("attribute_id") or "").strip()
            value = values_by_kind.get(str(field.get("kind") or ""))
            if not field_id or not value:
                continue
            video_attributes.append(
                {
                    "complex_id": 0,
                    "id": int(field_id),
                    "values": [{"value": value}],
                }
            )
        item = json.loads(json.dumps(seller_api_item))
        retained = {
            int(attribute.get("id")): attribute
            for attribute in item.get("attributes") or []
            if isinstance(attribute, dict) and attribute.get("id") is not None
        }
        for attribute in video_attributes:
            retained[int(attribute["id"])] = attribute
        item["attributes"] = list(retained.values())
        item["images"] = [str(url).strip() for url in image_urls]
        item["primary_image"] = item["images"][0]
        result = self.import_products([item])
        return {
            **result,
            "offer_id": str(item["offer_id"]),
            "video_url": normalized_video,
            "video_cover_url": normalized_cover,
            "video_attribute_ids": [
                attribute["id"] for attribute in video_attributes
            ],
        }

    def get_seller_currency_code(self) -> str:
        payload = self._post_json("/v1/seller/info", {})
        result = payload.get("result", payload)
        company = result.get("company") if isinstance(result, dict) else None
        currency = (
            str(company.get("currency") or "").strip().upper()
            if isinstance(company, dict)
            else ""
        )
        if currency not in {"CNY", "RUB", "USD", "EUR"}:
            raise SellerApiError(
                "Seller API profile did not return a supported contract currency."
            )
        return currency

    def _fetch_product_refs(self, page_limit: int | None = None) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        last_id = ""
        page = 0
        while True:
            page += 1
            payload = self._post_json(
                "/v3/product/list",
                {"filter": {"visibility": "ALL"}, "last_id": last_id, "limit": 1000},
            )
            result = payload.get("result", {})
            page_items = result.get("items", [])
            items.extend(page_items)
            last_id = result.get("last_id") or ""
            if not last_id:
                break
            if page_limit is not None and page >= page_limit:
                break
        return items

    def _fetch_product_info(self, product_ids: list[int]) -> dict[str, dict[str, Any]]:
        info_by_id: dict[str, dict[str, Any]] = {}
        for chunk in _chunks(product_ids, 100):
            payload = self._post_json("/v3/product/info/list", {"product_id": chunk})
            for item in payload.get("items", []):
                product_id = str(item.get("id") or item.get("product_id") or "")
                if product_id:
                    info_by_id[product_id] = item
        return info_by_id

    def _load_and_verify_credentials(self) -> Any:
        credentials = self.repo.load_credentials()
        if not credentials:
            raise SellerApiError("Seller credentials are missing.")
        actual_client_id = str(getattr(credentials, "client_id", "") or "").strip()
        pinned_client_id = _PINNED_SELLER_CLIENT_ID.get()
        if self.expected_client_id is not None and actual_client_id != self.expected_client_id:
            raise SellerCredentialMismatchError("Media package belongs to another store.")
        if pinned_client_id is not None and actual_client_id != pinned_client_id:
            raise SellerCredentialMismatchError(
                "Seller credential mismatch before HTTP request: "
                f"pinned client_id ({_fingerprint_secret(pinned_client_id)}) does not match "
                f"loaded client_id ({_fingerprint_secret(actual_client_id)})."
            )
        actual_api_key = str(getattr(credentials, "api_key", "") or "").strip()
        if not actual_client_id or not actual_api_key:
            raise SellerApiError("Seller credentials are incomplete.")
        return credentials

    @staticmethod
    def _read_http_error_body(exc: urllib.error.HTTPError) -> str:
        try:
            raw = exc.read()
        except Exception:
            return ""
        if isinstance(raw, bytes):
            return raw.decode("utf-8", errors="replace")
        return str(raw or "")

    def _post_json(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        credentials = self._load_and_verify_credentials()
        secrets = (
            str(credentials.api_key),
            str(credentials.client_id),
            str(_PINNED_SELLER_CLIENT_ID.get() or ""),
        )
        is_mutating = path in {
            "/v3/product/import",
            "/v1/product/pictures/import",
            "/v1/product/attributes/update",
            "/v2/products/stocks",
        }
        max_attempts = 1 if is_mutating else 2

        request = urllib.request.Request(
            self.base_url + path,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Client-Id": credentials.client_id,
                "Api-Key": credentials.api_key,
                "Content-Type": "application/json",
            },
            method="POST",
        )

        for attempt in range(max_attempts):
            try:
                with urllib.request.urlopen(request, timeout=45) as response:
                    raw_body = response.read()
                parsed = json.loads(raw_body.decode("utf-8"))
                if not isinstance(parsed, dict):
                    raise ValueError("Response payload is not a JSON object.")
                return parsed
            except urllib.error.HTTPError as exc:
                safe_body = _redact_text(self._read_http_error_body(exc), secrets)
                is_definitive_4xx = 400 <= exc.code < 500 and exc.code != 408
                if is_definitive_4xx:
                    raise SellerApiError(
                        f"Ozon Seller API returned HTTP {exc.code}: {safe_body}"
                    ) from exc

                # Classify HTTP 408, 5xx, and any other non-4xx error as ambiguous.
                if is_mutating:
                    raise SellerImportOutcomeUnknown(
                        f"Ozon Seller API returned ambiguous HTTP {exc.code} for {path}: {safe_body}",
                        path=path,
                        status_code=exc.code,
                        reason=f"http_{exc.code}",
                    ) from exc
                if attempt < max_attempts - 1:
                    continue
                raise SellerApiError(
                    f"Ozon Seller API returned HTTP {exc.code}: {safe_body}"
                ) from exc
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
                if is_mutating:
                    raise SellerImportOutcomeUnknown(
                        f"Ozon Seller API returned an invalid JSON response for {path}.",
                        path=path,
                        reason="invalid_json",
                    ) from exc
                if attempt < max_attempts - 1:
                    continue
                raise SellerApiError(
                    f"Ozon Seller API returned an invalid JSON response for {path}."
                ) from exc
            except (
                urllib.error.URLError,
                TimeoutError,
                ssl.SSLError,
                ConnectionError,
                http.client.HTTPException,
                OSError,
            ) as exc:
                raw_reason = exc.reason if isinstance(exc, urllib.error.URLError) else str(exc)
                safe_reason = _redact_text(str(raw_reason), secrets)
                if is_mutating:
                    raise SellerImportOutcomeUnknown(
                        f"Ozon Seller API mutating request outcome is unknown for {path}: {safe_reason}",
                        path=path,
                        reason="transport_error",
                    ) from exc
                if attempt < max_attempts - 1:
                    continue
                raise SellerApiError(f"Ozon Seller API request failed: {safe_reason}") from exc

        if is_mutating:
            raise SellerImportOutcomeUnknown(
                f"Ozon Seller API mutating request outcome is unknown for {path}.",
                path=path,
                reason="unknown",
            )
        raise SellerApiError("Ozon Seller API request failed after retry.")


def _chunks(values: list[int], size: int) -> list[list[int]]:
    return [values[index : index + size] for index in range(0, len(values), size)]


def _first_string(value: Any) -> str | None:
    if isinstance(value, str):
        return value
    if isinstance(value, list) and value:
        first = value[0]
        return first if isinstance(first, str) else None
    return None


def _iter_description_category_nodes(
    items: list[dict[str, Any]],
    path: tuple[str, ...] = (),
    description_category_id: int | None = None,
):
    for item in items:
        if not isinstance(item, dict):
            continue
        if item.get("disabled"):
            continue
        name = str(
            item.get("type_name")
            or item.get("category_name")
            or item.get("name")
            or item.get("title")
            or ""
        ).strip()
        current_path = path + ((name,) if name else ())
        current_description_category_id = item.get("description_category_id")
        if current_description_category_id is None:
            current_description_category_id = description_category_id
        type_id = item.get("type_id")
        if current_description_category_id is not None and type_id is not None:
            yield {
                "description_category_id": current_description_category_id,
                "type_id": type_id,
                "matched_category_path": " / ".join(current_path),
            }
        children = item.get("children") or item.get("categories") or item.get("items") or []
        if isinstance(children, list) and children:
            yield from _iter_description_category_nodes(
                children,
                current_path,
                current_description_category_id,
            )


def _category_match_score(target_key: str, target_leaf_key: str, node_key: str) -> int:
    score = 0
    if target_leaf_key and target_leaf_key in node_key:
        score += 70
    if node_key and node_key in target_key:
        score += 50
    target_tokens = _token_keys(target_key)
    target_leaf_tokens = _token_keys(target_leaf_key)
    node_tokens = _token_keys(node_key)
    if target_leaf_tokens and node_tokens:
        matched_leaf_tokens = sum(
            1 for token in target_leaf_tokens if any(_category_tokens_match(token, node) for node in node_tokens)
        )
        score += int(70 * matched_leaf_tokens / len(target_leaf_tokens))
    if target_tokens and node_tokens:
        matched_node_tokens = sum(
            1 for token in node_tokens if any(_category_tokens_match(token, target) for target in target_tokens)
        )
        score += int(30 * matched_node_tokens / len(node_tokens))
    return score


def _token_keys(value: str) -> set[str]:
    return {token for token in value.split() if len(token) >= 3}


_CATEGORY_COMPOUND_PREFIXES = (
    "авто",
    "вело",
    "макси",
    "мини",
    "мото",
    "термо",
    "фото",
    "электро",
)


def _category_token_variants(value: str) -> set[str]:
    variants = {value}
    for prefix in _CATEGORY_COMPOUND_PREFIXES:
        if value.startswith(prefix) and len(value) - len(prefix) >= 4:
            variants.add(value[len(prefix) :])
    return variants


def _category_tokens_match(left: str, right: str) -> bool:
    for left_variant in _category_token_variants(left):
        for right_variant in _category_token_variants(right):
            if left_variant == right_variant:
                return True
            shorter = min(len(left_variant), len(right_variant))
            if shorter < 5:
                continue
            common_prefix = 0
            for left_char, right_char in zip(left_variant, right_variant):
                if left_char != right_char:
                    break
                common_prefix += 1
            if common_prefix >= shorter - 1:
                return True
    return False


def _category_title_match_score(title_key: str, node_leaf_key: str) -> int:
    title_key = _canonical_category_subject(title_key)
    node_leaf_key = _canonical_category_subject(node_leaf_key)
    if not title_key or not node_leaf_key:
        return 0
    if f" {node_leaf_key} " in f" {title_key} ":
        return 100
    # Function words such as 'для' do not establish a product-type match.
    title_tokens = _context_tokens(title_key)
    leaf_tokens = _context_tokens(node_leaf_key)
    if not title_tokens or not leaf_tokens:
        return 0
    matched = sum(
        1 for leaf_token in leaf_tokens if any(_category_tokens_match(leaf_token, title) for title in title_tokens)
    )
    return int(80 * matched / len(leaf_tokens))


def _canonical_category_subject(value: str) -> str:
    # Keep synonyms phrase-scoped: a generic tank or bucket is not a waste bin.
    return re.sub(
        r"\b(?:мусорн(?:ый|ые|ого|ому|ым|ых|ыми)\s+бак(?:и|а|ов|ом|ами)?|бак(?:и|а|ов|ом|ами)?\s+для\s+мусора)\b",
        "мусорное ведро",
        value,
    )


_CATEGORY_CONTEXT_STOPWORDS = {
    "для",
    "товар",
    "товары",
    "изделия",
    "аксессуары",
    "принадлежности",
}


def assess_category_template_match(
    *,
    category_path: str,
    matched_category_path: str,
    leaf_category: str = "",
    product_title: str = "",
    product_type: str = "",
    category_url: str = "",
) -> dict[str, Any]:
    target_key = _normalize_category_text(" ".join([category_path, leaf_category, category_url]))
    target_leaf_key = _normalize_category_text(leaf_category)
    node_key = _normalize_category_text(matched_category_path)
    node_leaf = str(matched_category_path).rsplit("/", 1)[-1]
    node_leaf_key = _normalize_category_text(node_leaf)
    category_score = _category_match_score(target_key, target_leaf_key, node_key)
    title_score = _category_title_match_score(_normalize_category_text(product_title), node_leaf_key)
    type_score = _category_title_match_score(_normalize_category_text(product_type), node_leaf_key)
    # Matching only 'ведро' inside the explicit type 'мусорное ведро' must
    # rank below the complete type, even if its parent category scores higher.
    exact_type = (
        bool(product_type)
        and _canonical_category_subject(_normalize_category_text(product_type))
        == _canonical_category_subject(node_leaf_key)
    )
    if not exact_type:
        type_score = min(type_score, 80)

    target_parts = [part.strip() for part in re.split(r"\s*[/>]\s*", category_path) if part.strip()]
    node_parts = [part.strip() for part in re.split(r"\s*[/>]\s*", matched_category_path) if part.strip()]
    root_compatible = _category_roots_match(
        target_parts[0] if target_parts else "",
        node_parts[0] if node_parts else "",
    )
    context_overlap = _category_context_overlap(
        " ".join(target_parts[:-1] or target_parts),
        " ".join(node_parts[:-1]),
    )
    has_hierarchy = len(target_parts) > 1 and len(node_parts) > 1
    cross_domain = has_hierarchy and not root_compatible
    # A fuzzy type prefix must not override an unrelated parent category:
    # "карточка" and "картон" share letters but identify different products.
    credible = not cross_domain or type_score == 100 or (title_score > 0 and context_overlap > 0)
    reason = "category_evidence_aligned" if credible else "cross_domain_category_mismatch"
    if (
        credible and (product_title or product_type)
        and not title_score and not type_score and target_leaf_key != node_leaf_key
    ):
        credible = False
        reason = "parent_category_only_without_product_type_support"
    return {
        "credible": credible,
        "reason": reason,
        "match_score": category_score + max(title_score, type_score) + (30 if exact_type else 0),
        "category_score": category_score,
        "title_score": title_score,
        "product_type_score": type_score,
        "root_compatible": root_compatible,
        "context_overlap": context_overlap,
    }


def _category_roots_match(left: str, right: str) -> bool:
    left_tokens = _context_tokens(_normalize_category_text(left))
    right_tokens = _context_tokens(_normalize_category_text(right))
    return bool(
        left_tokens
        and right_tokens
        and any(_category_tokens_match(a, b) for a in left_tokens for b in right_tokens)
    )


def _category_context_overlap(left: str, right: str) -> int:
    left_tokens = _context_tokens(_normalize_category_text(left))
    right_tokens = _context_tokens(_normalize_category_text(right))
    return sum(
        1
        for token in right_tokens
        if any(_category_tokens_match(token, target) for target in left_tokens)
    )


def _context_tokens(value: str) -> set[str]:
    return {
        token
        for token in _token_keys(value)
        if token not in _CATEGORY_CONTEXT_STOPWORDS
    }


def _normalize_category_text(value: str | None) -> str:
    if not value:
        return ""
    return " ".join(part for part in re.split(r"[^\w]+", value.casefold()) if part)


def _normalize_upload_attribute(item: dict[str, Any]) -> dict[str, Any]:
    dictionary_id = item.get("dictionary_id") or item.get("value_dictionary_id")
    return {
        "attribute_id": str(item.get("id") or item.get("attribute_id") or "").strip(),
        "attribute_label": str(item.get("name") or item.get("attribute_name") or "").strip(),
        "attribute_type": str(item.get("type") or ("dictionary" if dictionary_id else "string")).strip(),
        "is_required": bool(item.get("is_required")),
        "allowed_values": [],
        "dictionary_id": dictionary_id,
        "unit": item.get("unit"),
        "group": item.get("group_name") or item.get("group_id"),
        "max_value_count": item.get("max_value_count"),
        "is_collection": bool(item.get("is_collection")),
        "schema_source": "ozon_seller_api_description_category_attribute",
        "example_value_when_visible": None,
    }
