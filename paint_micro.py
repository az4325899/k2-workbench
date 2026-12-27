"""Optional native-resolution iris detail pass for tiled local paint.

The learned restoration supplies the eye, its colours, silhouette and gaze.
Re-estimate the visible limbus on that result, not on the tiny source image.
Only synthesize fine material between pupil and limbus. No image leaves the
workstation. Old snapshots lacking these guides retain the original pixels.
"""
from __future__ import annotations

import math
from PIL import Image, ImageFilter

SCHEMA = 1


def _smooth(a):
    import numpy as np
    a = np.clip(a, 0, 1)
    return a * a * (3 - 2 * a)


def _lum(a):
    return a[..., 0]*.24 + a[..., 1]*.67 + a[..., 2]*.09


def _blur(y, radius):
    import numpy as np
    with Image.fromarray(y.clip(0, 255).astype('uint8')) as img:
        return np.asarray(img.filter(ImageFilter.GaussianBlur(radius)), dtype='float32')


def _fit(lum, cx, cy, gap):
    """Robust lower arc fit: glints/eyelashes must not dominate the score."""
    import numpy as np
    h, w = lum.shape
    if gap < 168 or min(cx, cy, w-cx, h-cy) < gap*.19:
        return None
    y = _blur(lum, max(.72, gap*.0025))
    a = np.linspace(.04, math.pi-.04, 47, dtype='float32')
    ux, uy = np.cos(a), np.sin(a)

    def grid(X, Y, R):
        x, v, r = [z.reshape(-1, 1).astype('float32') for z in np.meshgrid(X, Y, R)]
        def arc(ratio):
            u = np.rint(x + ux * r * ratio).astype('int32').clip(0, w-1)
            t = np.rint(v + uy * r * ratio).astype('int32').clip(0, h-1)
            return y[t, u]
        inner, edge, outer = arc(.78), arc(.94), arc(1.055)
        rim = np.clip(outer-edge, -28, 44) + .52*np.clip(inner-edge, -18, 32)
        # Lower half should be darker at its centre than at the iris.
        pupil = np.median(arc(.21), axis=1)
        stroma = np.median(arc(.61), axis=1)
        light = stroma-pupil
        l = np.mean(rim[:, :18], axis=1)
        b = np.mean(rim[:, 18:-18], axis=1)
        q = np.mean(rim[:, -18:], axis=1)
        score = .36*(l+q) + .28*b - .09*abs(l-q) + .14*np.clip(light, -40, 55)
        score -= 5*((x[:, 0]-cx)**2+(v[:, 0]-cy)**2)/(.047*gap)**2
        score -= 1.8*((r[:, 0]-.129*gap)/(.051*gap))**2
        i = np.argmax(score)
        return tuple(float(z) for z in (x[i,0], v[i,0], r[i,0], score[i], light[i], pupil[i]))

    x,y0,r,*_ = grid(np.linspace(cx-gap*.057, cx+gap*.057, 13),
                     np.linspace(cy-gap*.063, cy+gap*.063, 15),
                     np.linspace(gap*.082, gap*.182, 16))
    offsets = np.linspace(-gap*.009, gap*.009, 7)
    x,y0,r,score,light,dark = grid(x+offsets, y0+offsets, r+offsets)
    if score < 12 or light < 13 or r < 22:
        return None
    return x, y0, r, dark, light


def _fibres(theta, rho, r, seed):
    """Deterministic, periodic polar field: branching bundles and short crypts."""
    import numpy as np
    rng = np.random.default_rng(seed)
    def field(q, n):
        vals = rng.standard_normal(n).astype('float32')
        z = q*n
        j = np.floor(z).astype('int32')
        f = _smooth(z-j)
        return vals[j % n]*(1-f) + vals[(j+1) % n]*f
    def weave(freq, scale, shift, k):
        a = field(shift + scale, freq)
        b = field(shift - scale*.65, freq)
        c = field(shift, freq)
        return (a*_smooth((rho-k)*4) + b*_smooth((k-rho)*4)
                + c*_smooth(1-abs(k-rho)*4))
    # Adjacent fibres travel together, with finer filaments diverging in the
    # outer stroma. A shared angular domain avoids a seam at the polar origin.
    t = theta/(2*math.pi)
    curl = (field(t,21)*.014 + field(t,61)*.004)*(rho-.57)
    bend = .0028*field(t,16)*np.sin(rho*9+field(t,33))
    q = t + 1.35*curl + bend
    wisp = .00127*field(t,70)*np.sin(rho*14+field(t,19))
    coarse = weave(83, .0012, q, .64)
    mid = weave(min(269, round(r*2)), wisp, q, .57)
    fine = weave(min(617, round(r*3.8)), wisp*.8, q+wisp, .66)
    out = weave(min(947, round(r*5)), wisp, q-wisp, .76)
    # A broken, irregular collarette and a handful of darker contraction furrows.
    ring = rho - .51 - .047*field(t,31) - .026*field(t,88)
    crown = np.exp(-(ring/.022)**2) - .69*np.exp(-((ring+.033)/.036)**2)
    pits = _smooth((-mid-.18)*1.18)*np.exp(-((ring-.05)/.115)**2)
    # A thin, interrupted layer crosses the deeper strands on an oblique
    # axis. Surface parallax and the irregular collar keep fibres from looking
    # like perfectly straight spokes on a painted contact lens.
    filaments = field(q+.026*ring + .003*np.sin(29*ring), min(510, round(r*3.7)))
    veins = _smooth(field(q+.006*np.sin(22*rho),53)+.52)
    striae = .44*coarse + .71*mid + .86*fine + .4*out
    striae *= .71 + .39*veins
    striae += .78*filaments*veins + 1.23*crown - 1.38*pits
    furrow = rho + .013*field(t,29) + .004*field(t,81)
    detail = _smooth((rho-.63)*5)*_smooth((.955-rho)*9)
    striae += detail*.72*np.sin(100*furrow + field(t,17))*_smooth(field(t,24)*.8+.55)
    return striae


def develop(image, cx, cy, gap, seed, amount):
    """Return a small RGB patch, or None when an iris could not be confirmed."""
    import numpy as np
    base = np.asarray(image.convert("RGB"), dtype='float32')
    lum = _lum(base)
    fit = _fit(lum, cx, cy, gap)
    if fit is None:
        return None
    x,y,r,dark,light = fit
    v,u = np.ogrid[:lum.shape[0], :lum.shape[1]]
    dx, dy = (u.astype('float32')-x)/r, (v.astype('float32')-y)/r
    rho = np.hypot(dx, dy)
    theta = np.arctan2(dy, dx)
    soft = _blur(lum, max(.8, r*.032))
    # Respect the upper lid, speculars and occluded regions. New texture never
    # crosses the limbus. The pupil and the source glints stay intact.
    visible = _smooth((soft-dark-max(3,.065*light))/max(12, .38*light))
    visible *= _smooth((202-lum)/63)*_smooth((dy+.47)/.4)
    iris = visible*_smooth((rho-.305)/.105)*_smooth((.97-rho)/.075)
    if float(iris.sum()) < .24*r*r:
        return None
    grain = _fibres(theta,rho,r,seed)
    contrast = np.clip(soft*.19, 6, 21)
    detail = grain*contrast + np.clip((lum-_blur(lum, max(.85,r*.052)))*.9,-13,13)
    # The base colours, not a fixed blue/brown texture, control the luminance
    # and warm highlights of the individual fibres.
    values = np.clip(detail, -36, 42) * iris
    edge = np.exp(-((rho-.935)/.054)**2)*visible
    values -= edge * np.minimum(soft*.29, 19)
    # Gentle local contrast on the actual pupil edge and scleral boundary.
    # Do not change clipping whites, flat skin or hairs crossing the cornea.
    mask = _smooth((1.15-rho)/.155) * _smooth((rho-.25)/.15) * _smooth((dy+.47)/.4)
    mask *= _smooth((205-lum)/58)*_smooth((lum-dark-1)/17)
    values += np.clip((lum-soft)*.58+(lum-_blur(lum,max(2,r*.11)))*.24,-13,14)*mask
    strength = min(1,max(0,amount/100))
    change = values[...,None]*strength
    ratio = np.clip((base+24)/(lum[...,None]+24),.75,1.38)
    rgb = np.rint(base + change*(.45+.55*ratio)).clip(0,255).astype('uint8')
    return Image.fromarray(rgb)

def _window(layout, load, box):
    """Read just the native window, including both axes of a feather seam."""
    import hires_tiles as tile
    x0,y0,x1,y1 = box
    xs, ys = tile._grid(layout)
    size = x1-x0, y1-y0
    result = Image.new("RGB", size)
    for row,(top,bottom) in enumerate(ys):
        a,b = max(y0,top), min(y1,bottom)
        if b <= a:
            continue
        band = Image.new("RGB", (size[0], b-a))
        for col,(left,right) in enumerate(xs):
            l,r = max(x0,left), min(x1,right)
            if r <= l:
                continue
            idx = row*len(xs)+col
            with tile._tile(load(idx), (right-left, bottom-top), idx) as img:
                if img.mode != "RGB":
                    return None
                part = img.crop((l-left,a-top,r-left,b-top))
            overlap = xs[col-1][1]-left if col else 0
            if overlap and l-left < overlap:
                weights = (tile._ramp(overlap) + b"\xff"*(right-left-overlap))[l-left:r-left]
                mask = Image.frombytes("L", (r-l,1), weights)
                band.paste(part, (l-x0,0), mask.resize(part.size, Image.Resampling.NEAREST))
            else:
                band.paste(part, (l-x0,0))
        overlap = ys[row-1][1]-top if row else 0
        if overlap and a-top < overlap:
            alpha = bytes(255-n for n in reversed(tile._ramp(overlap)))
            weights = (alpha + b"\xff"*(bottom-top-overlap))[a-top:b-top]
            mask = Image.frombytes("L", (1,b-a), weights)
            result.paste(band, (0,a-y0), mask.resize(band.size, Image.Resampling.NEAREST))
        else:
            result.paste(band, (0,a-y0))
    return result


def prepare(layout, load, paint, seed):
    """Build sparse, native patches from *this* job's verified tiles, not a prior work."""
    from PIL import ImageChops
    level = paint.get("micro", 0)
    if not paint.get("eyes") or not level:
        return (), load
    if (paint.get("microSchema") != SCHEMA or type(level) is not int or not 1 <= level <= 100
            or not isinstance(paint.get("regions"), list) or len(paint["regions"]) > 16):
        raise ValueError("不支持的虹膜微距参数")
    w, h = layout["width"], layout["height"]
    cache = {}
    available = 96 * 1024 * 1024
    def cached(index):
        nonlocal available
        if index not in cache:
            data = load(index)
            if len(data) <= available:
                cache[index] = data
                available -= len(data)
            return data
        return cache[index]

    patches = []
    regions = [r for r in paint["regions"] if r.get("kind") == "eyes" and r.get("eyeGuide")]
    if len(regions) > 3:
        raise ValueError("虹膜微距区域超过上限")
    for face_id, region in enumerate(regions):
        guide = region["eyeGuide"]
        if len(guide) != 2 or not all(len(p) == 2 and all(type(v) in (int,float) and 0<v<1
                                                        for v in p) for p in guide):
            raise ValueError("双眼坐标无效")
        centres = [(p[0]*w,p[1]*h) for p in guide]
        gap = math.dist(*centres)
        if gap < 168 or gap > 4400:
            continue
        pad = math.ceil(gap*.265)
        for i,(cx,cy) in enumerate(centres):
            x,y = round(cx), round(cy)
            l,t,r,b = max(0,x-pad),max(0,y-pad),min(w,x+pad),min(h,y+pad)
            img = _window(layout,cached,(l,t,r,b))
            if img is None:
                continue
            local_seed = (int(seed or 0) + 2*face_id + i) % (1 << 64)
            updated = develop(img, cx-l, cy-t, gap, local_seed, level)
            if updated is None:
                continue
            diff = ImageChops.difference(img, updated)
            red, green, blue = diff.split()
            mask = ImageChops.lighter(red, ImageChops.lighter(green,blue)).point(lambda v: 255 if v else 0)
            if mask.getbbox():
                patches.append((l,t,updated,mask))

    def consume(index):
        return cache.pop(index) if index in cache else load(index)
    return patches, consume
