"""Duplicate discovery and recoverable, journaled local trash."""
from pathlib import Path
import hashlib
import os
import sqlite3
import uuid
import shutil
from contextlib import contextmanager
from datetime import datetime

BASE = Path(__file__).resolve().parent


def digest(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def scan(folder, trash_root, progress=lambda count, path: None, cancel=lambda: False):
    groups, errors, count = {}, [], 0
    root = Path(folder).resolve()
    excluded = Path(trash_root).resolve()
    if not root.is_dir() or root == excluded or excluded in root.parents:
        raise ValueError('请选择有效文件夹，不能扫描软件回收站。')
    def walk_error(error):
        errors.append(str(error))
    for parent, dirs, files in os.walk(root, followlinks=False, onerror=walk_error):
        dirs[:] = [d for d in dirs if not (Path(parent) / d).is_symlink()
                   and not (Path(parent) / d).is_junction()
                   and (Path(parent) / d).resolve() != excluded]
        for name in sorted(files):
            if cancel():
                return {}, errors, count, True
            path = Path(parent) / name
            if path.is_symlink():
                continue
            try:
                before = path.stat()
                value = digest(path)
                after = path.stat()
                if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                    raise ValueError('扫描期间文件发生变化')
                groups.setdefault(value, []).append(str(path))
                count += 1
                progress(count, str(path))
            except (OSError, ValueError) as e:
                errors.append(f'{path}: {e}')
    return {h: sorted(paths) for h, paths in groups.items() if len(paths) > 1}, errors, count, False


class Trash:
    def __init__(self, root=BASE / '.picdesame_trash'):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / 'files').mkdir(exist_ok=True)
        with self.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS items (id TEXT PRIMARY KEY, original TEXT, stored TEXT, hash TEXT, time TEXT)')

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.root / 'index.sqlite3')
        try:
            with db:
                yield db
        finally:
            db.close()

    def entries(self):
        with self.connect() as db:
            rows = db.execute('SELECT id, original, stored, hash, time FROM items ORDER BY time DESC').fetchall()
        return [r for r in rows if Path(r[2]).exists()]

    def put(self, path, expected, peers):
        path = Path(path)
        if path.is_symlink() or digest(path) != expected:
            raise ValueError('文件已变化，请重新扫描。')
        survivor = False
        for peer in peers:
            p = Path(peer)
            if p != path and p.is_file() and not p.is_symlink():
                try:
                    if digest(p) == expected:
                        survivor = True
                        break
                except OSError:
                    pass
        if not survivor:
            raise ValueError('未找到内容相同的保留文件，已阻止移动。')
        return self._store(path, expected)

    def put_similar(self, path, records, peers, threshold):
        from similarity import phash, distance
        if not 0 <= threshold <= 64:
            raise ValueError('pHash 距离必须在 0 到 64 之间')
        path = Path(path)
        expected = records[str(path)]['sha']
        if path.is_symlink() or digest(path) != expected:
            raise ValueError('文件已变化，请重新扫描。')
        current, _ = phash(path)
        for peer in peers:
            p = Path(peer)
            if p == path or p.is_symlink() or not p.is_file():
                continue
            try:
                if digest(p) != records[str(p)]['sha']:
                    continue
                other, _ = phash(p)
            except (OSError, ValueError):
                continue
            if distance(current, other) <= threshold:
                return self._store(path, expected)
        raise ValueError('没有未改变且达到相似阈值的保留图片，已阻止移动。')

    def _store(self, path, expected):
        key = uuid.uuid4().hex
        stored = self.root / 'files' / (key + path.suffix)
        # Commit intent before moving: interruption cannot orphan an unindexed file.
        with self.connect() as db:
            db.execute('INSERT INTO items VALUES (?, ?, ?, ?, ?)',
                       (key, str(path.resolve()), str(stored.resolve()), expected, datetime.now().isoformat(timespec='seconds')))
        shutil.move(str(path), str(stored))
        return key

    def get(self, key):
        with self.connect() as db:
            row = db.execute('SELECT id, original, stored, hash, time FROM items WHERE id=?', (key,)).fetchone()
        if row is None:
            raise ValueError('回收站记录不存在')
        return row

    def restore(self, key):
        _, original, stored, expected, _ = self.get(key)
        target = Path(original)
        if target.exists():
            raise ValueError('原位置已有同名文件，未覆盖：' + original)
        if digest(stored) != expected:
            raise ValueError('回收站文件校验失败，已保留以便人工处理。')
        target.parent.mkdir(parents=True, exist_ok=True)
        # Exclusive creation prevents overwriting an existing file, including across disks.
        try:
            with open(stored, 'rb') as source, open(target, 'xb') as dest:
                shutil.copyfileobj(source, dest)
                dest.flush()
                os.fsync(dest.fileno())
        except FileExistsError:
            raise ValueError('原位置已有同名文件，未覆盖：' + original)
        if digest(target) != expected:
            raise ValueError('恢复校验失败，回收站副本仍保留。')
        Path(stored).unlink()
        with self.connect() as db:
            db.execute('DELETE FROM items WHERE id=?', (key,))

    def delete(self, key):
        row = self.get(key)
        Path(row[2]).unlink(missing_ok=True)
        with self.connect() as db:
            db.execute('DELETE FROM items WHERE id=?', (key,))
