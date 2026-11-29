"""Keep supplier page freight quotes usable without calling them settled fees."""
import re
from decimal import Decimal, InvalidOperation


def _amount(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value).strip())
    except InvalidOperation:
        return None
    if not number.is_finite() or number < 0:
        return None
    return format(number.normalize(), "f")


def shipping_quote(evidence):
    evidence = evidence if isinstance(evidence, dict) else {}
    text = str(evidence.get("visible_text") or "").strip()
    match = re.search(r"(?:运费|快递费|配送费)\s*[:：]?\s*[¥￥]?\s*(\d+(?:\.\d+)?)\s*元?\s*(起)?", text)
    lower = _amount(evidence.get("fee_lower_bound"))
    amount = lower or (_amount(match.group(1)) if match else _amount(evidence.get("fee")))
    starting = lower is not None or bool(match and match.group(2)) or evidence.get("quote_type") == "starting"
    # A return-shipping service or conditional free-shipping offer is not a zero fee.
    conditional = bool(re.search(r"满\s*\d[^，,；;\n]{0,20}包邮", text))
    if conditional and not match and amount == "0":
        amount = None
    free = not conditional and bool(evidence.get("free_shipping_visible") is True
        or evidence.get("free_shipping") is True
        or re.search(r"(?:^|[\s，,；;])包邮(?:$|[\s，,；;])", text))
    if amount is None and free:
        amount = "0"
    kind = "starting" if starting else "free" if amount == "0" else "displayed" if amount else "unavailable"
    if amount is None:
        kind = "unavailable"
    quantity = evidence.get("quantity_condition") or ""
    if not quantity:
        found = re.search(r"\d+\s*(?:件|套|个)(?:以内|以下|以上|起)", text)
        quantity = found.group(0) if found else ""
    return {"amount_cny":amount, "quote_type":kind, "is_estimate":kind == "starting",
            "visible_text":text, "origin":str(evidence.get("origin") or ""),
            "destination":str(evidence.get("destination") or ""),
            "quantity_condition":str(quantity)}


def shipping_pricing_basis(evidence, used_amount):
    quote = shipping_quote(evidence)
    matches = quote["amount_cny"] is not None and _amount(used_amount) == quote["amount_cny"]
    return {"source":"supplier_page_quote" if matches else "pricing_input",
            "used_amount_cny":str(used_amount), "matches_page_quote":matches,
            "is_estimate":matches and quote["is_estimate"], "page_quote":quote}
