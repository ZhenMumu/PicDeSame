import tempfile
import unittest
from pathlib import Path
from core import Trash, digest, scan, BASE


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.trash = Trash(self.root / 'trash')
        self.a = self.root / 'a.jpg'
        self.b = self.root / 'b.jpg'
        self.a.write_bytes(b'same content')
        self.b.write_bytes(self.a.read_bytes())
        self.sha = digest(self.a)

    def test_recursive_scan_and_exclusion(self):
        sub = self.root / 'sub'
        sub.mkdir()
        (sub / 'c.bin').write_bytes(self.a.read_bytes())
        (self.trash.root / 'ignored.jpg').write_bytes(self.a.read_bytes())
        groups, errors, count, cancelled = scan(self.root, self.trash.root)
        self.assertEqual(count, 3)
        self.assertEqual(len(groups[self.sha]), 3)
        self.assertEqual(errors, [])
        self.assertFalse(cancelled)

    def test_move_restart_restore(self):
        key = self.trash.put(self.a, self.sha, [str(self.b)])
        self.assertFalse(self.a.exists())
        self.assertTrue(self.b.exists())
        reopened = Trash(self.trash.root)
        self.assertEqual(len(reopened.entries()), 1)
        reopened.restore(key)
        self.assertEqual(digest(self.a), self.sha)
        self.assertEqual(reopened.entries(), [])

    def test_changed_source_blocked(self):
        self.a.write_bytes(b'changed')
        with self.assertRaises(ValueError):
            self.trash.put(self.a, self.sha, [str(self.b)])
        self.assertTrue(self.a.exists())

    def test_last_copy_blocked(self):
        self.b.unlink()
        with self.assertRaises(ValueError):
            self.trash.put(self.a, self.sha, [str(self.b)])
        self.assertTrue(self.a.exists())

    def test_restore_collision(self):
        key = self.trash.put(self.a, self.sha, [str(self.b)])
        self.a.write_bytes(b'new file')
        with self.assertRaises(ValueError):
            self.trash.restore(key)
        self.assertEqual(self.a.read_bytes(), b'new file')
        self.assertEqual(len(self.trash.entries()), 1)

    def test_permanent_delete(self):
        key = self.trash.put(self.a, self.sha, [str(self.b)])
        stored = Path(self.trash.get(key)[2])
        self.trash.delete(key)
        self.assertFalse(stored.exists())
        self.assertTrue(self.b.exists())
        self.assertEqual(self.trash.entries(), [])

    def test_cancel(self):
        self.assertEqual(scan(self.root, self.trash.root, cancel=lambda: True), ({}, [], 0, True))

    def test_fate_read_only(self):
        fate = BASE / 'Fate'
        before = {str(p): (p.stat().st_size, p.stat().st_mtime_ns) for p in fate.rglob('*') if p.is_file()}
        groups, errors, count, cancelled = scan(fate, self.trash.root)
        after = {str(p): (p.stat().st_size, p.stat().st_mtime_ns) for p in fate.rglob('*') if p.is_file()}
        self.assertEqual(before, after)
        self.assertEqual(count, len(before))
        self.assertFalse(errors)
        for sha, paths in groups.items():
            self.assertGreater(len(paths), 1)
            self.assertTrue(all(digest(p) == sha for p in paths))


if __name__ == '__main__':
    unittest.main()
