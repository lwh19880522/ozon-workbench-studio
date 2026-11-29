"""Preserve packaging tables and resolve only the selected supplier variant."""
from decimal import Decimal, InvalidOperation
import re


def packaging_rows(evidence):
    if not isinstance(evidence, dict):
        return []
    tables = evidence.get('tables') or []
    # Compatibility with the in-app browser receipts saved before table support.
    if not tables and evidence.get('visible_text'):
        lines = [s.strip() for s in evidence['visible_text'].splitlines() if s.strip()]
        if len(lines) == 2 and re.fullmatch(r'重量\s*[(（]g[)）]', lines[0], re.I):
            tables = [{'headers': [lines[0]], 'rows': [[lines[1]]]}]
    result = []
    for ti, table in enumerate(tables):
        headers = table.get('headers') or []
        for ri, cells in enumerate(table.get('rows') or []):
            if not isinstance(cells, list) or len(cells) != len(headers):
                continue
            values, identity = {}, []
            for header, cell in zip(headers, cells):
                label = re.sub(r'\s+', '', str(header)).replace('（', '(').replace('）', ')')
                match = re.fullmatch(r'(长|长度|宽|宽度|高|高度|重量)\((cm|mm|g|kg)\)', label, re.I)
                if match:
                    try:
                        number = Decimal(str(cell).strip())
                    except InvalidOperation:
                        continue
                    if not number.is_finite() or number <= 0:
                        continue
                    name, unit = match.groups()
                    key = {'长':'length','长度':'length','宽':'width','宽度':'width','高':'height','高度':'height','重量':'weight'}[name]
                    if (key == 'weight') != (unit.lower() in ('g','kg')):
                        continue
                    number *= Decimal('1000') if unit.lower() == 'kg' else Decimal('0.1') if unit.lower() == 'mm' else 1
                    values['package_'+key+('_g' if key == 'weight' else '_cm')] = format(number.normalize(), 'f')
                elif re.search(r'颜色|规格|型号|尺寸|款式|SKU', label, re.I) and str(cell).strip():
                    identity.append(str(cell).strip())
            if values:
                result.append({'values':values, 'identity':identity, 'table_index':ti, 'row_index':ri, 'headers':headers, 'cells':cells})
    return result


def _locked_image_packaging(evidence, sku, details):
    """Use transcribed labels only when their image is bound to this exact SKU."""
    evidence = evidence if isinstance(evidence, dict) else {}
    source_offer = re.search(r'/offer/(\d+)\.html', str(evidence.get('source_url') or ''))
    bound_images = set(sku.get('image_urls') or [])
    result = []
    for index, detail in enumerate(details or []):
        if not isinstance(detail, dict) or detail.get('scope') != 'locked_sku_packaging':
            continue
        if detail.get('source') != 'codex_in_app_browser_visual_transcription':
            continue
        offer = re.search(r'/offer/(\d+)\.html', str(detail.get('source_url') or ''))
        if not source_offer or not offer or offer.group(1) != source_offer.group(1):
            continue
        if detail.get('image_url') not in bound_images:
            continue
        text = str(detail.get('visible_text') or '')
        values = {}
        dimensions = re.findall(
            r'(?<!外箱)(?<!装箱)(?<!大箱)包装(?:尺寸|大小)\s*[:：]?\s*(\d+(?:\.\d+)?)\s*[×xX*]\s*'
            r'(\d+(?:\.\d+)?)\s*[×xX*]\s*(\d+(?:\.\d+)?)\s*(厘米|毫米|cm|mm)(?![a-z])',
            text, flags=re.I,
        )
        # Multiple labels or missing units remain a review question.
        if len(set(dimensions)) == 1:
            length, width, height, unit = dimensions[0]
            factor = Decimal('0.1') if unit.lower() in ('mm', '毫米') else Decimal(1)
            for key, value in zip(('length', 'width', 'height'), (length, width, height)):
                value = Decimal(value) * factor
                if value > 0:
                    values['package_' + key + '_cm'] = format(value.normalize(), 'f')
        weights = re.findall(r'包装重量\s*[:：]?\s*(\d+(?:\.\d+)?)\s*(千克|公斤|kg|克|g)', text, flags=re.I)
        if len(set(weights)) == 1:
            value, unit = weights[0]
            value = Decimal(value) * (1000 if unit.lower() in ('kg', '千克', '公斤') else 1)
            if value > 0:
                values['package_weight_g'] = format(value.normalize(), 'f')
        if values:
            result.append({'values': values, 'detail_index': index, 'image_url': detail['image_url']})
    return result


def packaging_identity_matches(identity, options):
    """Match exact option values, including semicolon-joined table cells."""
    if not identity:
        return False
    for cell in identity:
        if cell in options:
            continue
        # 1688 may combine color and specification in one cell. Keep composition
        # punctuation (+, /) intact and never use substring or fuzzy matching.
        parts = [part.strip() for part in re.split(r'[;；]', cell)]
        if len(parts) < 2 or any(not part or part not in options for part in parts):
            return False
    return True


def resolve_packaging(evidence, sku, detail_evidence=None):
    rows = packaging_rows(evidence)
    options = {str(v).strip() for v in (sku.get('selected_options') or {}).values()}
    matching = [r for r in rows if packaging_identity_matches(r['identity'], options)]
    generic = [r for r in rows if not r['identity']]
    selected = matching or generic
    scope = 'selected_sku' if matching else 'product_reference'
    # Multiple differing rows must remain visible rather than choosing the first.
    fingerprints = {tuple(sorted(r['values'].items())) for r in selected}
    values = selected[0]['values'] if len(fingerprints) == 1 else {}
    result = {'rows':rows, 'values':dict(values), 'scope':scope if values else 'unresolved',
            'status':'available' if values else 'conflict' if selected else 'sku_unmatched' if rows else 'not_collected',
            'matched_rows':[{'table_index':r['table_index'],'row_index':r['row_index']} for r in selected]}
    image_labels = _locked_image_packaging(evidence, sku, detail_evidence)
    if image_labels:
        result['image_label_evidence'] = image_labels
        merged = dict(result['values'])
        conflicts = []
        for label in image_labels:
            for key, value in label['values'].items():
                if key in merged and merged[key] != value:
                    conflicts.append(key)
                else:
                    merged[key] = value
        for key in set(conflicts):
            merged.pop(key, None)
        result['values'] = merged
        result['conflicting_fields'] = sorted(set(conflicts))
        result['status'] = 'conflict' if conflicts else 'available'
        # Generic table-only fields retain generic scope; only the label's facts
        # and agreeing table facts can be described as selected-SKU evidence.
        label_keys = {key for label in image_labels for key in label['values']}
        result['scope'] = 'selected_sku' if merged and set(merged) <= label_keys else result['scope']
    return result
