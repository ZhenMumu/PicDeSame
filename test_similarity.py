import tempfile
import unittest
import threading
from unittest.mock import patch
from pathlib import Path
from PIL import Image, ImageDraw
from core import Trash, digest, BASE
from similarity import phash, distance, scan_similar, group_candidates
from similarity import image_record


class SimilarityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.trash = Trash(self.root / 'trash')
        self.a, self.b = self.root / 'original.png', self.root / 'compressed.jpg'
        im = Image.new('RGB', (320, 240), '#d4e5fa')
        draw = ImageDraw.Draw(im)
        draw.rectangle((25, 30, 130, 190), fill='#203080')
        draw.ellipse((90, 80, 290, 220), fill='#f0a050')
        draw.line((0, 210, 300, 0), fill='black', width=12)
        im.save(self.a)
        im.resize((160, 120)).save(self.b, quality=75)

    def records(self):
        return scan_similar(self.root, self.trash.root)[1]

    def test_compression_resize_and_different_image(self):
        a, dims = phash(self.a)
        b, _ = phash(self.b)
        self.assertLessEqual(distance(a, b), 6)
        self.assertNotEqual(digest(self.a), digest(self.b))
        self.assertEqual(dims, (320, 240))
        other = self.root / 'other.png'
        im = Image.new('RGB', (320, 240), 'white')
        draw = ImageDraw.Draw(im)
        for y in range(0, 240, 30):
            draw.rectangle((0, y, 320, y + 12), fill='black')
        im.save(other)
        self.assertGreater(distance(a, phash(other)[0]), 6)

    def test_scan_skip_corrupt_and_exclude_trash(self):
        (self.root / 'notes.txt').write_text('not an image')
        (self.root / 'broken.jpg').write_bytes(b'bad image')
        (self.trash.root / 'hidden.png').write_bytes(self.a.read_bytes())
        groups, records, errors, count, skipped, cancelled = scan_similar(self.root, self.trash.root)
        self.assertEqual((len(groups), count, skipped, cancelled), (1, 2, 1, False))
        self.assertEqual(len(errors), 1)

    def test_similar_trash_restore_original_bytes(self):
        records = self.records()
        original = self.b.read_bytes()
        key = self.trash.put_similar(str(self.b), records, [str(self.a)], 6)
        self.assertFalse(self.b.exists())
        self.assertTrue(self.a.exists())
        Trash(self.trash.root).restore(key)
        self.assertEqual(self.b.read_bytes(), original)

    def test_changed_source_and_survivor_blocked(self):
        records = self.records()
        original = self.b.read_bytes()
        self.b.write_bytes(b'changed')
        with self.assertRaises(ValueError):
            self.trash.put_similar(str(self.b), records, [str(self.a)], 6)
        self.b.write_bytes(original)
        self.a.write_bytes(b'changed survivor')
        with self.assertRaises(ValueError):
            self.trash.put_similar(str(self.b), records, [str(self.a)], 6)
        self.assertTrue(self.b.exists())

    def test_no_survivor_blocked(self):
        with self.assertRaises(ValueError):
            self.trash.put_similar(str(self.b), self.records(), [], 6)

    def test_threshold_chain_and_cancel(self):
        records = {'a': {'phash': 0}, 'b': {'phash': 1}, 'c': {'phash': 3}}
        self.assertEqual(len(group_candidates(records, 1)), 1)
        self.assertEqual(group_candidates(records, 0), {})
        self.assertEqual(group_candidates(records, 1, cancel=lambda: True), {})
        self.assertTrue(scan_similar(self.root, self.trash.root, cancel=lambda: True)[-1])
        with self.assertRaises(ValueError):
            scan_similar(self.root, self.trash.root, 65)

    def test_fate_read_only(self):
        before = {str(p): digest(p) for p in (BASE / 'Fate').rglob('*') if p.is_file()}
        groups, records, errors, count, skipped, cancelled = scan_similar(BASE / 'Fate', self.trash.root)
        self.assertFalse(errors)
        self.assertEqual(count, len(before))
        self.assertEqual(before, {p: digest(p) for p in before})

    def test_only_candidates_receive_sha(self):
        unique = self.root / 'unique.png'
        Image.new('RGB', (20, 20)).save(unique)
        def fake_phash(path):
            return ((1 << 64) - 1 if Path(path) == unique else 0), (20, 20)
        with patch('similarity.phash', side_effect=fake_phash), patch('similarity.digest', wraps=digest) as hashed:
            groups, records, errors, count, _, _ = scan_similar(self.root, self.trash.root)
        self.assertEqual(count, 3)
        self.assertEqual(len(groups), 1)
        self.assertFalse(errors)
        self.assertEqual({str(call.args[0]) for call in hashed.call_args_list}, {str(self.a), str(self.b)})
        self.assertNotIn('sha', records[str(unique)])

    def test_parallel_workers_and_deterministic_groups(self):
        barrier = threading.Barrier(2, timeout=5)
        threads = set()
        lock = threading.Lock()
        def concurrent_record(path):
            with lock:
                threads.add(threading.get_ident())
            barrier.wait()
            return image_record(path)
        with patch('similarity.image_record', side_effect=concurrent_record):
            parallel = scan_similar(self.root, self.trash.root, workers=2)
        serial = scan_similar(self.root, self.trash.root, workers=1)
        self.assertEqual(len(threads), 2)
        self.assertFalse(parallel[2])
        self.assertEqual(parallel[:2], serial[:2])

    def test_change_between_phash_and_sha_is_excluded(self):
        def progress(count, message):
            if message.startswith('仅校验'):
                self.a.write_bytes(b'changed between phases')
        groups, records, errors, _, _, cancelled = scan_similar(self.root, self.trash.root, progress=progress)
        self.assertFalse(cancelled)
        self.assertEqual(groups, {})
        self.assertNotIn(str(self.a), records)
        self.assertEqual(len(errors), 1)
        self.assertTrue(self.b.exists())

    def test_cancel_during_parallel_scan_discards_results(self):
        cancelled = threading.Event()
        def operation(path):
            record = image_record(path)
            cancelled.set()
            return record
        with patch('similarity.image_record', side_effect=operation):
            result = scan_similar(self.root, self.trash.root, cancel=cancelled.is_set)
        self.assertTrue(result[-1])
        self.assertEqual(result[:2], ({}, {}))

    def test_cancel_before_candidate_hash_skips_sha(self):
        cancelled = threading.Event()
        def progress(count, message):
            if message.startswith('仅校验'):
                cancelled.set()
        with patch('similarity.digest', wraps=digest) as hashed:
            result = scan_similar(self.root, self.trash.root, progress=progress, cancel=cancelled.is_set)
        self.assertTrue(result[-1])
        hashed.assert_not_called()


if __name__ == '__main__':
    unittest.main()
