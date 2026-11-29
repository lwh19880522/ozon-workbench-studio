from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from PIL import Image

from ozon_v2.images.media_integrity import (
    MediaIntegrityError,
    sha256_file,
    verify_grid_checkpoint,
)
from ozon_v2.images.worker import is_exact_three_by_four_image
from scripts.ozon_image_task_inbox import _is_exact_three_by_two_image, _is_valid_identity_anchor


class IdentityAnchorTests(TestCase):
    def test_square_anchor_is_valid_but_not_a_finished_slot(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'anchor.png'
            Image.new('RGB', (1200, 1200), 'white').save(path)
            self.assertTrue(_is_valid_identity_anchor(path))
            self.assertFalse(is_exact_three_by_four_image(path))
            Image.new('RGB', (30, 40), 'white').save(path)
            self.assertFalse(_is_valid_identity_anchor(path))
            path.write_bytes(b'broken image')
            self.assertFalse(_is_valid_identity_anchor(path))

    def test_grid_and_anchor_frozen_hashes_verified_and_tamper_rejected(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            grid_path = root / 'grid.png'
            anchor_path = root / 'anchor.png'
            Image.new('RGB', (600, 400), (180, 180, 180)).save(grid_path)
            Image.new('RGB', (400, 400), 'white').save(anchor_path)
            self.assertTrue(_is_exact_three_by_two_image(grid_path))
            self.assertTrue(_is_valid_identity_anchor(anchor_path))

            package = {
                'grid_checkpoint': {
                    'raw_grid_path': str(grid_path),
                    'raw_grid_sha256': sha256_file(grid_path),
                    'white_anchor_path': str(anchor_path),
                    'white_anchor_sha256': sha256_file(anchor_path),
                }
            }
            verified = verify_grid_checkpoint(package, required=True)
            self.assertIsNotNone(verified)
            self.assertEqual(verified['raw_grid_sha256'], package['grid_checkpoint']['raw_grid_sha256'])
            self.assertEqual(verified['white_anchor_sha256'], package['grid_checkpoint']['white_anchor_sha256'])

            # Mutating the anchor file breaks frozen hash verification.
            Image.new('RGB', (400, 400), (245, 245, 245)).save(anchor_path)
            with self.assertRaises(MediaIntegrityError):
                verify_grid_checkpoint(package, required=True)

            # Restore anchor and mutate grid instead.
            Image.new('RGB', (400, 400), 'white').save(anchor_path)
            package['grid_checkpoint']['white_anchor_sha256'] = sha256_file(anchor_path)
            Image.new('RGB', (600, 400), (120, 120, 120)).save(grid_path)
            with self.assertRaises(MediaIntegrityError):
                verify_grid_checkpoint(package, required=True)
