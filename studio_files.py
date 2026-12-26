"""Non-destructive operations on local gallery assets."""
from __future__ import annotations

import io
import os
import json
import shutil
import tempfile
import time
from functools import lru_cache
from pathlib import Path
from PIL import Image, ImageOps
from png_privacy import strip_png


def as_private(path):
    clean = strip_png(Path(path).read_bytes())
    with Image.open(io.BytesIO(clean)) as image:
        image.load()
    return clean


def export_one(source, dest, iid, private):
    # Write a complete temporary file, then install without ever replacing an existing file.
    path = Path(source)
    stem, ext = ('Krea', '.png') if private else (path.stem, path.suffix)
    if private:
        stem += '-' + os.urandom(5).hex()
    with tempfile.NamedTemporaryFile(dir=dest, suffix='.part', delete=False) as part:
        tmp = Path(part.name)
    try:
        if private:
            tmp.write_bytes(as_private(path))
        else:
            shutil.copy2(path, tmp)
        for n in range(10000):
            suffix = '' if not n else f'_{iid}_{n}' if not private else f'_{n}'
            dst = Path(dest) / (stem + suffix + ext)
            try:
                if os.name == 'nt':
                    os.rename(tmp, dst)  # Windows fails if the destination exists
                else:
                    os.link(tmp, dst)
                return dst.name
            except FileExistsError:
                continue
        raise FileExistsError('目标目录重名过多')
    finally:
        tmp.unlink(missing_ok=True)


def make_thumb(source):
    folder = Path(source).parent / '_thumbs'
    if folder.is_symlink() or (hasattr(folder, "is_junction") and folder.is_junction()):
        raise ValueError('缩略图目录是链接')
    folder.mkdir(exist_ok=True)
    with Image.open(source) as im:
        im.thumbnail((960,960), Image.Resampling.LANCZOS)
        data = io.BytesIO()
        im.convert('RGB').save(data,'JPEG',quality=88)
    with tempfile.NamedTemporaryFile(dir=folder,prefix='recovered_',suffix='.jpg',delete=False) as f:
        f.write(data.getvalue())
        return f.name


def variant(row):
    try:
        original = Path(row['path'])
        fn = json.loads(row['snapshot'] or '{}').get('sharpenVariant')
        if fn and fn == original.stem + '_sharp.png':
            return str(original.with_name(fn))
    except (ValueError, TypeError, KeyError, AttributeError):
        pass
    return ''


@lru_cache(maxsize=30000)
def _appearance(path, mtime, size):
    with Image.open(path) as im:
        w,h = im.size
        im.draft("RGB",(80,80))
        frame = im.convert('RGB').resize((9,8),Image.Resampling.LANCZOS)
        gray = ImageOps.grayscale(frame).tobytes()
        tone = tuple(frame.resize((1,1),Image.Resampling.BOX).tobytes())
        bits = sum((gray[9*y+x] > gray[9*y+x+1]) << (8*y+x) for y in range(8) for x in range(8))
        return bits,w/h,tone


def similar(rows, safe, roots, threshold=5):
    # Splitting into d+1 disjoint bands guarantees one matching band at distance <=d.
    buckets, pairs, skipped, examined = {}, [], 0, 0
    bands = threshold+1
    for row in rows:
        path = row['thumb'] if row['thumb'] and os.path.isfile(row['thumb']) else row['path']
        try:
            path = safe(path, roots=roots)
            s = os.stat(path)
            bits,aspect,tone = _appearance(path,s.st_mtime_ns,s.st_size)
        except Exception:
            skipped += 1
            continue
        examined += 1
        seen=set()
        for band in range(bands):
            lo,hi=64*band//bands,64*(band+1)//bands
            key=(band,(bits>>lo)&((1<<(hi-lo))-1))
            group=buckets.setdefault(key,[])
            for prev,b,a,t in group:
                if prev in seen or abs(aspect-a) > a*0.06:
                    continue
                seen.add(prev)
                d=(b^bits).bit_count()
                if d<=threshold and max(abs(u-v) for u,v in zip(tone,t))<=38:
                    pairs.append(dict(ids=[prev,row['id']],distance=d))
                    if len(pairs)>=120:
                        return dict(pairs=sorted(pairs,key=lambda p:p['distance']),truncated=True,examined=examined,skipped=skipped)
            group.append((row['id'],bits,aspect,tone))
    return dict(pairs=sorted(pairs,key=lambda p:p['distance']),truncated=False,examined=examined,skipped=skipped)
