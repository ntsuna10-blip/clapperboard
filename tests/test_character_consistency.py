import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


class CharacterConsistencyTests(unittest.TestCase):
    def test_test_anchor_cannot_enter_normal_adoption(self):
        from clapperboard import visual

        with TemporaryDirectory() as directory:
            run = Path(directory)
            image = run / 'image.png'
            image.write_bytes(b'example')
            receipt = run / 'receipt.json'
            visual.save(receipt, {'usage': 'TEST_ONLY', 'decision': {'state': 'PENDING'},
                                  'purpose': visual.FORMAL_VISUAL,
                                  'outputs': [{'path': image.name, 'sha256': visual.digest(image.read_bytes())}]})
            with self.assertRaisesRegex(ValueError, 'TEST_ONLY'):
                visual.adopted_reference(receipt)
            self.assertEqual(visual.adopted_reference(receipt, test_only=True)['outputs'][0]['path'], str(image))

    def test_unavailable_model_is_unreviewed_and_remote_host_is_denied(self):
        from clapperboard import character_consistency
        from clapperboard.produce import ProduceError

        with TemporaryDirectory() as directory:
            path = Path(directory)/'image.png'
            path.write_bytes(b'\x89PNG\r\n\x1a\nexample')
            with patch('clapperboard.ai_review.post_chat', side_effect=ProduceError('offline')) as post:
                with self.assertRaises(ProduceError):
                    character_consistency.compare(path, path, 'https://example.com', 1)
                self.assertEqual(character_consistency.compare(path, path, 'http://127.0.0.1:8089', 1)['status'], 'UNREVIEWED')
                self.assertEqual(post.call_count, 1)
