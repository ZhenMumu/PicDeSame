"""64-bit DCT perceptual hashes and connected candidate groups."""
import os
from pathlib import Path
from statistics import median
from math import cos, pi, sqrt
from PIL import Image, ImageOps, UnidentifiedImageError
from core import digest
from scan_workers import parallel_results

# Separable orthonormal DCT, retaining only the lowest 8 frequencies.
COS = [[cos(pi * (2 * x + 1) * u / 64) * (sqrt(1 / 32) if u == 0 else sqrt(2 / 32))
        for x in range(32)] for u in range(8)]


def phash(path):
    with Image.open(path) as source:
        im = ImageOps.exif_transpose(source)
        dimensions = im.size
        # Composite transparency consistently on white before grayscale conversion.
        rgba = im.convert('RGBA')
        background = Image.new('RGBA', rgba.size, 'white')
        background.alpha_composite(rgba)
        pixels = background.convert('L').resize((32, 32), Image.Resampling.LANCZOS).tobytes()
    rows = [[sum(pixels[y * 32 + x] * COS[u][x] for x in range(32))
             for u in range(8)] for y in range(32)]
    values = [round(sum(rows[y][u] * COS[v][y] for y in range(32)), 8)
              for v in range(8) for u in range(8)]
    middle = median(values[1:])
    value = 0
    for coefficient in values:
        value = (value << 1) | int(coefficient > middle)
    return value, dimensions


def distance(a, b):
    return (a ^ b).bit_count()


def similarity_score(a, b):
    """200 marks identical file hashes; other scores describe pHash similarity."""
    if a.get('sha') is not None and a['sha'] == b.get('sha'):
        return 200.0
    return (1 - distance(a['phash'], b['phash']) / 64) * 100


def group_candidates(records, threshold, cancel=lambda: False, progress=lambda n, p: None):
    paths = sorted(records)
    parents = list(range(len(paths)))
    def find(i):
        while parents[i] != i:
            parents[i] = parents[parents[i]]
            i = parents[i]
        return i
    for i, path in enumerate(paths):
        if cancel():
            return {}
        for j in range(i):
            if j % 256 == 0 and cancel():
                return {}
            if distance(records[path]['phash'], records[paths[j]]['phash']) <= threshold:
                parents[find(i)] = find(j)
        if i % 50 == 0:
            progress(i, f'正在比较图片相似度 {i}/{len(paths)}')
    groups = {}
    for i, path in enumerate(paths):
        groups.setdefault(str(find(i)), []).append(path)
    return {key: ps for key, ps in groups.items() if len(ps) > 1}


def file_version(path):
    stat = Path(path).stat()
    return stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino


def image_record(path):
    before = file_version(path)
    perceptual, dimensions = phash(path)
    if file_version(path) != before:
        raise ValueError('扫描期间文件发生变化')
    return dict(phash=perceptual, dimensions=dimensions, size=before[0], version=before)


def candidate_digest(item):
    path, record = item
    if file_version(path) != record['version']:
        raise ValueError('pHash 计算后文件发生变化，请重新扫描')
    sha = digest(path)
    if file_version(path) != record['version']:
        raise ValueError('SHA-256 计算期间文件发生变化')
    return sha


def scan_similar(folder, trash_root, threshold=6, progress=lambda n, p: None, cancel=lambda: False, workers=4):
    if not 0 <= threshold <= 64:
        raise ValueError('pHash 距离必须在 0 到 64 之间')
    root, excluded = Path(folder).resolve(), Path(trash_root).resolve()
    if not root.is_dir() or root == excluded or excluded in root.parents:
        raise ValueError('请选择有效文件夹，不能扫描软件回收站。')
    records, errors, skipped = {}, [], 0
    Image.init()
    extensions = set(Image.registered_extensions())
    def paths():
        for parent, dirs, files in os.walk(root, followlinks=False, onerror=lambda e: errors.append(str(e))):
            if cancel():
                return
            dirs[:] = sorted(d for d in dirs if not (Path(parent) / d).is_symlink()
                             and not (Path(parent) / d).is_junction()
                             and (Path(parent) / d).resolve() != excluded)
            for name in sorted(files):
                if cancel():
                    return
                path = Path(parent) / name
                if not path.is_symlink():
                    yield path
    progress(0, f'正在使用 {workers} 个线程计算 pHash')
    for path, record, error in parallel_results(paths(), image_record, cancel, workers):
        if error is None:
            records[str(path)] = record
        elif isinstance(error, UnidentifiedImageError) and path.suffix.lower() not in extensions:
            skipped += 1
        else:
            errors.append(f'{path}: {error}')
        progress(len(records), f'pHash 已完成 {len(records)} 张 · {path.name}')
    count = len(records)
    if cancel():
        return {}, {}, errors, count, skipped, True
    groups = group_candidates(records, threshold, cancel, progress)
    if cancel():
        return {}, {}, errors, count, skipped, True
    candidates = sorted({path for paths in groups.values() for path in paths})
    progress(0, f'仅校验 {len(candidates)} 张相似候选的 SHA-256（共 {count} 张图片）')
    failed, completed = set(), 0
    items = ((path, records[path]) for path in candidates)
    for (path, record), sha, error in parallel_results(items, candidate_digest, cancel, workers):
        completed += 1
        if error is None:
            record['sha'] = sha
        else:
            failed.add(path)
            errors.append(f'{path}: {error}')
        progress(completed, f'SHA-256 已校验 {completed}/{len(candidates)} 张候选 · {Path(path).name}')
    if failed and not cancel():
        # A failed/changed bridge must not keep otherwise unrelated pictures in one group.
        valid = {p: records[p] for p in candidates if p not in failed}
        groups = group_candidates(valid, threshold, cancel, progress)
        for path in failed:
            records.pop(path, None)
    cancelled = cancel()
    return ({} if cancelled else groups), ({} if cancelled else records), errors, count, skipped, cancelled
