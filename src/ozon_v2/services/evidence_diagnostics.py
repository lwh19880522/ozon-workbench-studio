"""Explain missing values without mistaking collection failures for absent facts."""
import hashlib
import json
import re

from ozon_v2.services.supplier_packaging import packaging_identity_matches

PACKAGE_FIELDS = {
    "package_weight_g": "包装后重量",
    "package_length_cm": "包装长度",
    "package_width_cm": "包装宽度",
    "package_height_cm": "包装高度",
}
PRICING_FIELDS = {"purchase_price_cny": "采购价", "domestic_shipping_cny": "国内运费", **PACKAGE_FIELDS}
REVIEW_SECTIONS = {"sku", "attributes", "packaging", "detail"}


def evidence_fingerprint(product, sku):
    payload = {key: product.get(key) for key in (
        "offer_id", "attributes", "packaging_evidence", "detail_evidence", "domestic_shipping_evidence")}
    payload["sku"] = sku
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def pricing_diagnostics(product, sku, packaging, prefill, confirmed_inputs=None):
    """Conservative triage: a missing column is not proof of an absent page fact."""
    values = prefill.get("values") or {}
    fields = prefill.get("fields") or {}
    reviews = product.get("source_reviews") or []
    fingerprint = evidence_fingerprint(product, sku)
    rows = packaging.get("rows") or []
    detail_text = "\n".join(str(e.get("visible_text") or "") for e in product.get("detail_evidence", []))
    result = []
    for key, label in PRICING_FIELDS.items():
        state, message, action = "not_collected", "尚未采集到这一项的来源证据。", "打开当前供应商页补采"
        manual = False
        refs = []
        if confirmed_inputs and key in confirmed_inputs:
            state, message, action = "confirmed", "已写入本件确认记录。", ""
        elif key in values:
            source = fields.get(key) or {}
            refs = [source.get("source")]
            if source.get("confidence") == "page_quote":
                state, message, action = "quoted_estimate", f"已按本商品页面运费 {values[key]} 元起预填，用于成本估算；原始报价和配送条件已保留。", ""
            elif source.get("confidence") == "product_reference" or str(source.get("source", "")).startswith("ozon."):
                state, message, action = "reference_only", "已有参考值，尚未证明适用于当前 SKU。", "核对规格和包装范围"
            else:
                state, message, action = "prefilled", "已从证据预填，等待本件价格确认。", "核对后计算价格"
        elif key in PACKAGE_FIELDS:
            raw = product.get("packaging_evidence") or {}
            has_raw = bool(raw.get("tables") or raw.get("visible_text"))
            field_rows = [row for row in rows if key in row["values"]]
            has_field = bool(field_rows)
            options = {str(v).strip() for v in (sku.get("selected_options") or {}).values()}
            matching_rows = [row for row in field_rows if not row["identity"] or packaging_identity_matches(row["identity"], options)]
            dimension_word = {"package_length_cm":"长", "package_width_cm":"宽", "package_height_cm":"高", "package_weight_g":"重"}[key]
            detail_has_field = bool(re.search(r"包装[^\n。]{0,50}" + dimension_word + r"[^\n。\d]{0,10}\d", detail_text))
            if key != "package_weight_g":
                detail_has_field = detail_has_field or bool(re.search(r"包装尺寸[^\n。]{0,20}\d[^\n。]{0,15}[×xX*][^\n。]{0,15}[×xX*]", detail_text))
            if has_field and not matching_rows:
                state, message, action = "sku_unmatched", "包装表有数据，但没有匹配当前完整规格。", "核对包装表与锁定 SKU"
            elif len({row["values"][key] for row in matching_rows}) > 1 and packaging.get("status") == "conflict":
                state, message, action = "evidence_conflict", "匹配行的包装数据互相冲突。", "核查冲突行，不能自动选取"
            elif has_field or (has_raw and not rows) or detail_has_field:
                state, message, action = "collected_unmapped", "已保存包装原文，但尚未转换成此字段。", "检查表头、单位和映射规则"
            elif has_raw:
                state, message, action = "needs_page_review", "已采集的包装表未提供此项；还不能断定整个页面没有。", "检查当前 SKU、属性及详情正文"
            elif raw.get("status") == "not_found_in_loaded_dom":
                state, message, action = "needs_page_review", "采集器在已加载区域未找到包装表。", "展开或滚动页面后补采"
        elif key == "domestic_shipping_cny":
            shipping = product.get("domestic_shipping_evidence") or {}
            if shipping.get("fee_lower_bound") is not None or "起" in str(shipping.get("visible_text") or ""):
                state, message, action = "quote_incomplete", "已采集起步运费，实际费用还取决于目的地或数量。", "在供应商页核对目的地和数量"
            elif shipping.get("visible_text"):
                state, message, action = "collected_unmapped", "已保存运费原文，尚未提取准确金额。", "检查运费原文和解析结果"
        elif key == "purchase_price_cny" and sku.get("price"):
            state, message, action = "collected_unmapped", "已保存当前 SKU 价格，金额或币种尚未映射。", "核对价格格式和币种"
        if state in {"not_collected", "needs_page_review"}:
            reviewed = any(r.get("field_key") == key and r.get("result") == "source_missing"
                           and r.get("evidence_fingerprint") == fingerprint
                           and r.get("supplier_sku_id") == sku.get("supplier_sku_id") for r in reviews)
            if reviewed:
                state, message, action = "source_missing", "已核对页面并记录检查结果，来源未给出此项。", "获取供应商或实测数据后补录"
                manual = True
        result.append({"field_key":key, "label":label, "status":state, "message":message,
                       "next_action":action, "manual_entry_allowed":manual,
                       "evidence_refs":[r for r in refs if r]})
    return result
