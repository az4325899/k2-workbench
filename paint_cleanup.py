"""Finish flat facial skin after tiled ImageSR, before native iris overlays.

The ordinary face redraw mask deliberately includes lashes, hair and ornaments.
Freeze a *separate*, conservative guide from the existing CPU analysis. Never
re-detect an old work, re-run a model or allocate a full-size output canvas.
"""
from __future__ import annotations

import base64
from collections import deque
from itertools import chain

from PIL import Image, ImageChops, ImageFilter

SCHEMA = 1
_GRID = 96
_HALO = 12  # binomial supports 2+4, gradient 1, tensor window 5


def skin_guide(f, rect, fields):
    """Pack a bounded, source-aligned bit mask; no new model or skin-tone thresholds."""
    import numpy as np

    if "nose" not in f or "mouth" not in f:
        return None
    x, y, r, b = rect
    _, hair, hand, face, _, accessory = (layer[y:b, x:r] for layer in fields)
    eligible = (face >= .45) & (hair < .22) & (hand < .22) & (accessory < .22)
    grid = Image.fromarray(eligible.astype("uint8") * 255).resize((_GRID, _GRID), Image.Resampling.BILINEAR)
    keep = np.asarray(grid) >= 170
    if not keep.any():
        return None
    yy, xx = np.ogrid[:_GRID, :_GRID]
    xx, yy = x+(xx+.5)*(r-x)/_GRID, y+(yy+.5)*(b-y)/_GRID
    (ax, ay), (bx, by) = f["eyes"]
    gap = f["gap"]
    cos, sin = (bx-ax)/gap, (by-ay)/gap

    def oval(center, rx, ry, offset=0):
        dx, dy = (xx-center[0])/gap, (yy-center[1])/gap
        return ((cos*dx+sin*dy)/rx)**2 + ((cos*dy-sin*dx-offset)/ry)**2 <= 1

    # The segmentation class includes the entire face. Carve out the brows,
    # eyes, lashes, nose and lips even with eye enhancement switched off.
    span = f["span"]/gap
    keep &= oval((f["cx"], f["cy"]), span*.49, span*.51)
    for eye in f["eyes"]:
        keep &= ~oval(eye, .44, .33, -.10)
    for point in f.get("margins", ()):
        keep &= ~oval(point, .135, .115)
    keep &= ~oval(f["nose"], .21, .18)
    keep &= ~oval(f["mouth"], .39, .21)
    if keep.sum() < 12:
        return None
    return base64.b64encode(np.packbits(keep).tobytes()).decode("ascii")


def _lowpass(a, step):
    """Separable float binomial filter, no intermediate 8-bit gradient banding."""
    import numpy as np

    for axis in (0, 1):
        v = a.swapaxes(0, axis)
        s = step
        padded = np.pad(v, ((2*s, 2*s), (0, 0), (0, 0)), mode="edge")
        a = ((padded[:-4*s] + padded[4*s:] + 4*(padded[s:-3*s] + padded[3*s:-s])
              + 6*v) * (1/16)).swapaxes(0, axis)
    return a


def _mean(a, radius):
    import numpy as np

    for axis in (0, 1):
        v = a.swapaxes(0, axis)
        buf = np.pad(v, ((radius+1, radius), (0, 0), (0, 0)), mode="edge")
        sums = np.cumsum(buf, axis=0, dtype=np.float64)
        n = radius*2 + 1
        a = ((sums[n:] - sums[:-n])/n).astype("float32").swapaxes(0, axis)
    return a


def _reduce_grain(window, box, mask):
    """Suppress low-amplitude isotropic speckle, not coherent strokes or edges."""
    import numpy as np

    def fade(x):
        x = np.clip(x, 0, 1)
        return x*x*(3-2*x)

    raw = np.asarray(window, dtype=np.float32)
    fine = _lowpass(raw, 1)
    base = _lowpass(fine, 2)
    detail = raw - base
    # Local gradient structure tensor: aligned, even very faint strokes have
    # a dominant direction; scattered dots have similar energy in both axes.
    lum = .299*detail[:,:,0] + .587*detail[:,:,1] + .114*detail[:,:,2]
    p = np.pad(lum, 1, mode="edge")
    dx, dy = p[:,2:]-p[:,:-2], p[2:,:]-p[:-2,:]
    gx = dx[:-2] + 2*dx[1:-1] + dx[2:]
    gy = dy[:,:-2] + 2*dy[:,1:-1] + dy[:,2:]
    peak = np.max(np.abs(detail), axis=2)
    xx, yy, xy, energy = _mean(np.stack((gx*gx, gy*gy, gx*gy, peak*peak), axis=2), 5).transpose(2,0,1)
    coherence = np.hypot(xx-yy, 2*xy) / (xx+yy+1e-6)
    # Protect isolated highlights and chromatic edges as well as dark lines.
    gain = fade((.69-coherence)/.43) * fade((11-np.sqrt(energy))/5) * fade((22-peak)/10)
    l, t, r, b = box
    sl = np.s_[t:b, l:r]
    gain = gain[sl] * (np.asarray(mask, dtype=np.float32)/255)
    delta = .68*(fine[sl]-raw[sl]) + .48*(base[sl]-fine[sl])
    out = raw[sl] + gain[:,:,None]*delta
    return Image.fromarray(np.clip(np.rint(out), 0, 255).astype("uint8"))


def _coverage(guides, y, size):
    """Union the guides, never double-filter where faces overlap."""
    import numpy as np

    alpha = None
    for (l,t,r,b), mask in guides:
        top, bottom = max(t,y), min(b,y+size[1])
        if bottom <= top:
            continue
        # Use global pixel centres, not a fractional resize box per strip.
        # Pillow can change the resize axis order for a short final strip.
        # Match the 8-bit bilinear resampler's 22-bit coefficient precision.
        height = b-t
        rows = np.arange(top-t, bottom-t, dtype=np.int64)
        pos = np.clip((2*rows+1)*_GRID-height, 0, 2*height*(_GRID-1))
        lo, frac = np.divmod(pos, 2*height)
        hi = np.minimum(lo+1, _GRID-1)
        unit = 1 << 22
        weight = ((frac*unit+height)//(2*height)).astype("int32")[:,None]
        values = mask[lo]*(unit-weight) + mask[hi]*weight
        part = Image.fromarray(((values+unit//2)//unit).astype("uint8"))
        if not part.getbbox():
            continue
        if alpha is None:
            alpha = Image.new("L", size)
        else:
            part = ImageChops.lighter(part, alpha.crop((l,top-y,r,bottom-y)))
        alpha.paste(part, (l,top-y))
    return alpha


def _finish(strips, guides, width, height):
    # Delay emission by a small halo. Read *raw* neighbours even where a tile
    # row ends with a strip shorter than the filter support. No tile re-fetch.
    past, pending = deque(), deque()
    for sy, strip in strips:
        pending.append((sy, strip))
        end = sy + strip.height
        while pending and (end == height or pending[0][0]+pending[0][1].height+_HALO <= end):
            y, piece = pending.popleft()
            bottom = y + piece.height
            while past and past[0][0] + past[0][1].height <= y-_HALO:
                past.popleft()
            tail = max(0, piece.height-_HALO)
            original = piece.crop((0, tail, width, piece.height))
            alpha = _coverage(guides, y, piece.size) if piece.mode == "RGB" else None
            if alpha is not None:
                left, _, right, _ = alpha.getbbox()
                # Read neighbouring columns from unmodified pixels too.
                changes = []
                for l in range(left, right, 1024):
                    r = min(right, l+1024)
                    mask = alpha.crop((l,0,r,piece.height))
                    if not mask.getbbox():
                        continue
                    x0, x1 = max(0,l-_HALO), min(width,r+_HALO)
                    y0, y1 = max(0,y-_HALO), min(height,bottom+_HALO)
                    window = Image.new("RGB", (x1-x0,y1-y0))
                    for top, image in chain(past, [(y, piece)], pending):
                        window.paste(image, (-x0,top-y0))
                    crop = (l-x0,y-y0,r-x0,bottom-y0)
                    changes.append((l, _reduce_grain(window, crop, mask)))
                for l, patch in changes:
                    piece.paste(patch, (l,0))
            past.append((y+tail, original))
            yield y, piece


def processor(layout, meta):
    """Decode only the frozen guide for this new job. Missing schema is a no-op."""
    paint = meta.get("paint") or {}
    if meta.get("scaleMode") != "localpaint" or not paint.get("face") or not paint.get("cleanSchema"):
        return None
    regions = paint.get("regions")
    if paint["cleanSchema"] != SCHEMA or not isinstance(regions, list) or len(regions) > 16:
        raise ValueError("不支持的面部净化参数")
    w, h = layout["width"], layout["height"]
    sw, sh = meta["fromW"], meta["fromH"]
    guides = []
    for region in regions:
        if region.get("kind") != "face" or not region.get("skinGuide"):
            continue
        data = region["skinGuide"]
        x, y, rw, rh = region["box"]
        if (len(guides) >= 3 or not isinstance(data, str) or len(data) != _GRID*_GRID//6
                or not all(type(v) is int for v in (x,y,rw,rh,sw,sh))
                or not (0 <= x < x+rw <= sw and 0 <= y < y+rh <= sh)):
            raise ValueError("面部净化区域无效")
        raw = base64.b64decode(data, validate=True)
        if len(raw) != _GRID*_GRID//8:
            raise ValueError("面部净化蒙版无效")
        l, t, r, b = round(x*w/sw), round(y*h/sh), round((x+rw)*w/sw), round((y+rh)*h/sh)
        if min(r-l, b-t) < 96:
            continue
        mask = Image.frombytes("1", (_GRID,_GRID), raw).convert("L")
        # Feather towards the inside; don't expand coverage into protected areas.
        soft = mask.filter(ImageFilter.GaussianBlur(.95))
        soft = soft.point(lambda v: max(0, (v-125)*255/130))
        # Keep only 96 full-width rows, even for a close-up face at 8K.
        import numpy as np
        horizontal = soft.resize((r-l, _GRID), Image.Resampling.BILINEAR)
        guides.append(((l,t,r,b), np.asarray(horizontal)))
    if not guides:
        return None
    return lambda strips: _finish(strips, guides, w, h)
