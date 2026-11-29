import json
import pytest
from ozon_v2.images.task_inbox import ImageTaskInbox, ImageTaskInboxError
from tests.test_image_task_inbox import write_package, grid_checkpoint, generated_media

@pytest.mark.parametrize('phase', ['grid_generation', 'grid_crop', 'upload_only'])
def test_explicit_restart_preserves_phase_checkpoints_and_failure(tmp_path, phase):
    write_package(tmp_path, 'ozon-image-retry')
    inbox = ImageTaskInbox(tmp_path)
    inbox.claim_next()
    if phase != 'grid_generation':
        inbox.stage_grid('ozon-image-retry', grid_checkpoint('ozon-image-retry'))
        inbox.claim_next()
    if phase == 'upload_only':
        inbox.stage_media('ozon-image-retry', generated_media('ozon-image-retry'))
        inbox.claim_next()
        inbox.record_upload_progress('ozon-image-retry', {'video_task_id': 123})
    inbox.fail('ozon-image-retry', 'specific prior error')
    with pytest.raises(ImageTaskInboxError, match='authorization'):
        inbox.resume_failed('ozon-image-retry', '')
    restored = inbox.resume_failed('ozon-image-retry', 'User explicitly requested the batch to continue to completion')
    assert restored['restart_history'][0]['failure']['reason'] == 'specific prior error'
    claimed = inbox.claim_next()
    assert claimed['assignment']['phase'] == phase
    if phase == 'upload_only':
        assert claimed['upload_progress']['video_task_id'] == 123
        assert claimed['generated_media'] == generated_media('ozon-image-retry')

def test_restart_never_reopens_completed_or_duplicates_package(tmp_path):
    path = write_package(tmp_path, 'ozon-image-retry')
    inbox = ImageTaskInbox(tmp_path)
    inbox.claim_next()
    failed = inbox.fail('ozon-image-retry', 'failed')
    completed = inbox.directory('completed') / path.name
    completed.write_text(json.dumps(failed), encoding='utf-8')
    with pytest.raises(ImageTaskInboxError, match='completed'):
        inbox.resume_failed('ozon-image-retry', 'explicit retry')
    assert (inbox.directory('failed') / path.name).exists()
    assert not path.exists()


def test_resume_failed_repair_preserves_metadata_manifest_and_clears_batch_barrier(tmp_path):
    slots = [
        'main_01', 'main_02', 'detail_01', 'detail_02',
        'detail_03', 'detail_04', 'detail_05', 'detail_06',
    ]
    digests = {slot: f'{idx + 1:x}' * 64 for idx, slot in enumerate(slots)}
    frozen = {slot: digest for slot, digest in digests.items() if slot != 'detail_04'}

    write_package(tmp_path, 'ozon-image-ready', run_id='wb-resume', created_at='2026-08-01T01:00:00+00:00')
    repair_pending = write_package(tmp_path, 'ozon-image-repair', run_id='wb-resume', created_at='2026-08-01T01:01:00+00:00')
    repair_payload = json.loads(repair_pending.read_text(encoding='utf-8'))
    repair_pending.unlink()
    repair_payload['status'] = 'grid_ready'
    repair_payload['media_revision'] = 2
    repair_payload['grid_checkpoint'] = grid_checkpoint('ozon-image-repair')
    repair_payload['repair_request'] = {
        'repair_id': 'rep-resume-99',
        'slot_ids': ['detail_04'],
        'frozen_sha256': frozen,
        'require_explicit_approval': True,
    }
    grid_ready = tmp_path / 'image_tasks' / 'grid_ready' / 'ozon-image-repair.json'
    grid_ready.parent.mkdir(parents=True, exist_ok=True)
    grid_ready.write_text(json.dumps(repair_payload), encoding='utf-8')

    inbox = ImageTaskInbox(tmp_path)
    # Repair package is claimed first (grid_crop), then fails locally
    claimed_repair = inbox.claim_next(run_id='wb-resume')
    assert claimed_repair['package_id'] == 'ozon-image-repair'
    assert claimed_repair['assignment']['phase'] == 'grid_crop'
    inbox.fail('ozon-image-repair', 'transient_repair_error')

    # Sibling completes generation and crop, reaching upload_only
    sibling = inbox.claim_next(run_id='wb-resume')
    assert sibling['package_id'] == 'ozon-image-ready'
    inbox.stage_grid('ozon-image-ready', grid_checkpoint('ozon-image-ready'))
    inbox.claim_next(run_id='wb-resume')
    inbox.stage_media('ozon-image-ready', generated_media('ozon-image-ready'))

    # Batch upload barrier holds sibling while repair is failed
    assert inbox.claim_next(run_id='wb-resume') is None

    # Resume failed repair back to grid_ready with all IDs and repair_request intact
    restored = inbox.resume_failed('ozon-image-repair', 'operator authorized repair retry')
    assert restored['status'] == 'grid_ready'
    assert restored['repair_request']['repair_id'] == 'rep-resume-99'
    assert restored['repair_request']['slot_ids'] == ['detail_04']

    reclaimed = inbox.claim_next(run_id='wb-resume')
    assert reclaimed['package_id'] == 'ozon-image-repair'
    assert reclaimed['assignment']['phase'] == 'grid_crop'

    repaired_digests = {**digests, 'detail_04': 'c' * 64}
    manifest = {
        'schema_version': 1,
        'media_revision_sha256': '8' * 64,
        'slot_order': slots,
        'images': [
            {
                'slot_id': slot,
                'path': f'C:/generated/ozon-image-repair/{slot}.jpg',
                'sha256': repaired_digests[slot],
                'decoded_sha256': repaired_digests[slot],
            }
            for slot in slots
        ],
        'video': {'path': 'C:/generated/ozon-image-repair/slideshow.mp4', 'sha256': 'd' * 64},
        'video_cover': {'path': 'C:/generated/ozon-image-repair/video_cover.jpg', 'sha256': 'e' * 64},
    }
    inbox.stage_media(
        'ozon-image-repair',
        {
            'images': [
                {'slot_id': slot, 'path': f'C:/generated/ozon-image-repair/{slot}.jpg', 'sha256': repaired_digests[slot]}
                for slot in slots
            ],
            'video': 'C:/generated/ozon-image-repair/slideshow.mp4',
            'video_cover': 'C:/generated/ozon-image-repair/video_cover.jpg',
            'manifest': manifest,
        },
    )

    # Barrier cleared: sibling can upload while repair waits for explicit approval
    sibling_upload = inbox.claim_next(run_id='wb-resume')
    assert sibling_upload['package_id'] == 'ozon-image-ready'
    assert sibling_upload['assignment']['phase'] == 'upload_only'
    inbox.complete('ozon-image-ready', {'ozon_picture_import': 'accepted'})

    # Repaired package still requires explicit approval before upload_only
    assert inbox.claim_next(run_id='wb-resume') is None
    inbox.approve_repaired_media('ozon-image-repair', approved_by='operator')

    repair_upload = inbox.claim_next(run_id='wb-resume')
    assert repair_upload['package_id'] == 'ozon-image-repair'
    assert repair_upload['assignment']['phase'] == 'upload_only'
    assert repair_upload['generated_media']['manifest'] == manifest
    assert repair_upload['repair_request']['repair_id'] == 'rep-resume-99'
