"""Read-only local batch reconciliation; never a live Seller acceptance verdict."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from urllib.parse import urlparse
from urllib.request import urlopen


def reconcile(payload, runtime, run_id, expected_count, expected_seeds=None):
    if payload.get('ok') is not True:
        raise ValueError('Workbench response is not successful')
    data = payload.get('data') or {}
    if data.get('run_id') != run_id or not isinstance(data.get('items'), list):
        raise ValueError('Wrong run_id or missing upload items')
    items = data['items']
    seeds = [x.get('seed_id') for x in items]
    issues = []
    if len(items) != expected_count:
        issues.append('Batch item count differs from authorized count')
    if any(not s for s in seeds) or len(set(seeds)) != len(seeds):
        issues.append('Missing or duplicate seed identity')
    if expected_seeds is not None and set(seeds) != set(expected_seeds):
        issues.append('Batch seed identities differ from locked manifest')
    packages = {}
    queues = Counter()
    for folder in ('pending', 'grid_ready', 'in_progress', 'awaiting_product', 'failed', 'completed'):
        for path in (Path(runtime) / 'image_tasks' / folder).glob('*.json'):
            pkg = json.loads(path.read_text(encoding='utf-8-sig'))
            if pkg.get('run_id') != run_id:
                continue
            queues[folder] += 1
            key = pkg.get('package_id')
            if not key or key in packages:
                issues.append(f'Missing or duplicate package identity: {path.name}')
            packages[key] = (folder, pkg)
            if pkg.get('seed_id') not in seeds:
                issues.append(f'Package outside batch seed list: {key}')
    rows = []
    for item in items:
        submission = item.get('upload_submission') or {}
        offer = submission.get('offer_id')
        task_items = (submission.get('seller_api_import_status') or submission.get('seller_api_status') or {}).get('items', [])
        matching = [r for r in task_items if r.get('offer_id') == offer and r.get('product_id')]
        product_id = matching[0]['product_id'] if len(matching) == 1 else None
        if item.get('upload_stage') == 'built' and (not product_id or not submission.get('task_id')):
            issues.append(f'Built item lacks one exact import identity: {item["seed_id"]}')
        package_id = submission.get('image_task_package_id')
        folder, pkg = packages.get(package_id, (None, {}))
        if package_id and not pkg:
            issues.append(f'Package missing from local queues: {package_id}')
        identity_ok = bool(pkg) and pkg.get('seed_id') == item['seed_id']
        progress = pkg.get('upload_progress') or pkg.get('result') or {}
        target = pkg.get('store_target') or {}
        if pkg and pkg.get('status') != folder:
            issues.append(f'Package folder/status mismatch: {package_id}')
            identity_ok = False
        if pkg and (not identity_ok or (target.get('offer_id') and target['offer_id'] != offer)
                    or (product_id and progress.get('product_id') and str(product_id) != str(progress['product_id']))):
            issues.append(f'Package/product identity mismatch: {package_id}')
            identity_ok = False
        rows.append({
            'seed_id': item['seed_id'], 'supplier_offer_id': item.get('supplier_offer_id'),
            'supplier_selected_sku': item.get('supplier_selected_sku'),
            'stage': item.get('upload_stage'), 'task_id': submission.get('task_id'),
            'offer_id': offer, 'product_id': product_id, 'package_id': package_id,
            'media_queue': folder, 'local_media_completed': bool(identity_ok and folder == 'completed' and pkg.get('status') == 'completed'),
            'recorded_media_verification': progress.get('media_verification'),
            'pricing_ready': item.get('pricing_ready'),
            'missing_required_fields': item.get('missing_required_fields'),
            'manual_required_fields': item.get('manual_required_fields'),
            'blocking_gates': item.get('blocking_gates'),
        })
    return {
        'generated_at': datetime.now(timezone.utc).isoformat(), 'run_id': run_id,
        'scope': 'Local workbench and task records only; no fresh Seller readback, moderation, stock or playback verification.',
        'expected_count': expected_count, 'observed_count': len(items),
        'identity_manifest_checked': expected_seeds is not None,
        'submitted': sum(bool(x['task_id']) for x in rows),
        'workbench_built': sum(x['stage'] == 'built' for x in rows),
        'local_media_completed': sum(x['local_media_completed'] for x in rows),
        'awaiting_required_facts': sum(bool(x['manual_required_fields']) for x in rows),
        'batch_queues': dict(queues), 'issues': issues, 'items': rows,
        'live_completion_verified': False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-id', required=True)
    parser.add_argument('--runtime-root', type=Path, required=True)
    parser.add_argument('--expected-count', type=int, required=True)
    parser.add_argument('--expected-seeds', type=Path, help='JSON list of locked seed IDs')
    parser.add_argument('--base-url', default='http://127.0.0.1:8765')
    parser.add_argument('--snapshot', type=Path, help='Offline workbench upload JSON instead of local GET')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9_-]+', args.run_id) or args.expected_count < 1:
        parser.error('Invalid run ID or expected count')
    if not args.runtime_root.is_dir():
        parser.error('Runtime root does not exist')
    if args.snapshot:
        payload = json.loads(args.snapshot.read_text(encoding='utf-8-sig'))
    else:
        url = urlparse(args.base_url)
        if url.scheme != 'http' or url.hostname not in ('127.0.0.1', 'localhost', '::1') or url.username or url.password or url.query or url.fragment or url.path not in ('', '/'):
            parser.error('Only the local workbench HTTP origin is supported')
        with urlopen(args.base_url.rstrip('/') + f'/api/batches/{args.run_id}/upload', timeout=30) as response:
            payload = json.load(response)
    locked = json.loads(args.expected_seeds.read_text(encoding='utf-8-sig')) if args.expected_seeds else None
    if locked is not None and (not isinstance(locked, list) or not all(isinstance(s, str) for s in locked) or len(locked) != args.expected_count or len(set(locked)) != len(locked)):
        parser.error('Locked seed file must contain exactly N distinct seed strings')
    report = reconcile(payload, args.runtime_root, args.run_id, args.expected_count, locked)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({k: v for k, v in report.items() if k != 'items'}, ensure_ascii=False, indent=2))
    return 2 if report['issues'] else 0


if __name__ == '__main__':
    raise SystemExit(main())
