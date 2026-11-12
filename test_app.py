import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch
from PIL import Image, ImageDraw
from app import App
from core import Trash


class AppTests(unittest.TestCase):
    def test_similar_scan_preview_move_restore_and_exact_mode(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            a, b = folder / 'a.png', folder / 'b.png'
            im = Image.new('RGB', (120, 100), 'white')
            ImageDraw.Draw(im).ellipse((10, 20, 80, 90), fill='blue')
            im.save(a)
            im.resize((240, 200)).save(b)
            trash = Trash(folder / 'trash')
            root = tk.Tk()
            root.withdraw()
            try:
                with patch('app.Trash', return_value=trash), patch('app.messagebox.askyesno', return_value=True), patch('app.messagebox.showerror') as error, patch('app.messagebox.showwarning') as warning:
                    app = App(root, settings_path=folder / 'settings.json')
                    def finish():
                        deadline = time.monotonic() + 15
                        while app.busy and time.monotonic() < deadline:
                            root.update()
                            time.sleep(.01)
                        self.assertFalse(app.busy)
                        error.assert_not_called()
                        warning.assert_not_called()
                    app.folder.set(str(folder))
                    app.mode.set('similar')
                    app.start()
                    finish()
                    self.assertEqual(len(app.groups), 1)
                    self.assertEqual(app.checked, set())
                    displayed = [Path(p) for p, _, _ in app.rows.values()]
                    self.assertEqual(displayed, sorted([a, b], key=lambda p: -p.stat().st_size))
                    group_row = app.tree.get_children()[0]
                    self.assertTrue(app.tree.set(group_row, 'similarity').endswith('%'))
                    app.select_extras()
                    self.assertEqual(len(app.checked), 1)
                    row = next(iter(app.checked))
                    removed = Path(app.rows[row][0])
                    retained = next(p for p in [a, b] if p != removed)
                    app.tree.selection_set(row)
                    app.preview()
                    self.assertGreater(app.photo.width(), 0)
                    self.assertGreater(app.reference_photo.width(), 0)
                    # Editing controls must not reinterpret existing results.
                    app.mode.set('exact')
                    app.threshold.set('0')
                    app.move()
                    finish()
                    self.assertTrue(retained.exists())
                    self.assertFalse(removed.exists())
                    key = trash.entries()[0][0]
                    app.bin_tree.selection_set(key)
                    app.bin_action(False)
                    finish()
                    self.assertTrue(removed.exists())
                    self.assertEqual(trash.entries(), [])
                    app.start()
                    finish()
                    self.assertEqual(app.result_mode, 'exact')
                    self.assertEqual(app.groups, {})
            finally:
                root.destroy()


if __name__ == '__main__':
    unittest.main()
