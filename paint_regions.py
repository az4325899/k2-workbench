"""CPU-only, local semantic masks. All coordinates outside analysis use source pixels."""
from __future__ import annotations

import io
import math
import threading
from collections import deque
from pathlib import Path

from PIL import Image, ImageFilter

from model_catalog import CATALOG

# Keep batch clicks from running many interpreter instances and RGB buffers at once.
_ANALYSIS = threading.Lock()
STAMP = 256


def _components(binary):
    """Area-sorted face candidates, searched on a small grid; no OpenCV install."""
    import numpy as np
    h, w = binary.shape
    k = min(1., 288 / max(w, h))
    grid = Image.fromarray(binary.astype("uint8") * 255).resize(
        (max(1, round(k*w)), max(1, round(k*h))), Image.Resampling.BILINEAR)
    buf = np.asarray(grid) > 96
    gy, gx = buf.shape
    boxes = []
    for y, x in zip(*np.nonzero(buf)):
        if not buf[y, x]:
            continue
        left = right = int(x)
        top = bottom = int(y)
        count = 0
        q = deque([(left, top)])
        buf[y, x] = False
        while q:
            a, b = q.popleft()
            count += 1
            left, right = min(left, a), max(right, a)
            top, bottom = min(top, b), max(bottom, b)
            for u, v in ((a+1,b), (a-1,b), (a,b+1), (a,b-1)):
                if 0 <= u < gx and 0 <= v < gy and buf[v, u]:
                    buf[v, u] = False
                    q.append((u, v))
        if count >= 22 and right-left >= 3 and bottom-top >= 3:
            boxes.append((count, (left*w/gx, top*h/gy, (right+1)*w/gx, (bottom+1)*h/gy)))
    return [b for _, b in sorted(boxes, reverse=True)[:4]]


def _box(cx, cy, width, height, w, h):
    a = min(w, max(min(24, w), round(width)))
    b = min(h, max(min(24, h), round(height)))
    x, y = max(0, min(w-a, round(cx-a/2))), max(0, min(h-b, round(cy-b/2)))
    return x, y, x+a, y+b


def _scan(rgb, root):
    """Run both models from verified local buffers, never from a URL."""
    import mediapipe as mp
    import numpy as np

    vision = mp.tasks.vision
    seg, mesh = CATALOG["localpaint"]

    def options(asset):
        import hashlib
        data = (Path(root) / asset.path).read_bytes()
        if hashlib.sha256(data).hexdigest() != asset.sha256:
            raise ValueError("精绘识别模型校验失败：" + asset.name)
        return mp.tasks.BaseOptions(model_asset_buffer=data)

    def frame(arr):
        return mp.Image(image_format=mp.ImageFormat.SRGB, data=np.ascontiguousarray(arr))

    h, w = rgb.shape[:2]
    with vision.ImageSegmenter.create_from_options(vision.ImageSegmenterOptions(
            base_options=options(seg), output_confidence_masks=True, output_category_mask=False)) as detector:
        result = detector.segment(frame(rgb))
        if len(result.confidence_masks or ()) != 6:
            raise ValueError("人物分区模型返回的类别不正确")
        fields = [np.asarray(m.numpy_view()).reshape(h, w).copy() for m in result.confidence_masks]
        # Recover narrow collars, belts and hair strands that disappear on a
        # full-length figure. Taper the second view before it meets the first.
        for l, t, r, b in _components(fields[3] >= .38)[:2]:
            span = max(r-l, b-t)
            if span > min(w,h)*.42:
                continue
            x,y,u,v = _box((l+r)/2, (t+b)/2+span*1.02, span*4.1, span*5.35, w,h)
            close = detector.segment(frame(rgb[y:v,x:u]))
            ry,rx = np.ogrid[0:v-y,0:u-x]
            edge = np.minimum(np.minimum(rx,u-x-1-rx),np.minimum(ry,v-y-1-ry))
            weight = .78*np.clip(edge.astype("float32")/max(3,span*.4),0,1)
            for i, layer in enumerate(close.confidence_masks):
                old = fields[i][y:v,x:u]
                new = layer.numpy_view().reshape(v-y,u-x)
                old[:] += weight*(new-old)
    # On an illustration the full-frame face can be very small. A second pass on
    # the semantic face crop gives better landmarks than a single full-frame scan.
    candidates = _components(fields[3] >= .38)
    faces = []
    with vision.FaceLandmarker.create_from_options(vision.FaceLandmarkerOptions(
            base_options=options(mesh), min_face_detection_confidence=.36,
            min_face_presence_confidence=.45, num_faces=3)) as detector:
        for rect in candidates + [None]:
            if rect is None:
                if faces:
                    break
                x, y, r, b = 0, 0, w, h
            else:
                l, t, right, bottom = rect
                side = 2.15 * max(right-l, bottom-t)
                x, y, r, b = _box((l+right)/2, (t+bottom)/2, side, side, w, h)
            for lm in detector.detect(frame(rgb[y:b, x:r])).face_landmarks:
                if len(lm) < 478:
                    continue
                def point(i):
                    return x + lm[i].x * (r-x), y + lm[i].y * (b-y)
                eyes = sorted([point(468), point(473)])
                gap = math.dist(*eyes)
                if gap < 4 or not all(0 < a < w and 0 < v < h for a,v in eyes):
                    continue
                mid = [(p+q)/2 for p,q in zip(*eyes)]
                if any(math.dist(mid, f["mid"]) < gap * .85 for f in faces):
                    continue
                if rect is not None and not (l-gap*.2 < mid[0] < right+gap*.2 and t < mid[1] < bottom):
                    continue
                height = math.dist(point(10), point(152))
                if not 1.1*gap < height < 4.5*gap:
                    continue
                if rect is None:
                    cx, cy, span = mid[0], mid[1]+.22*gap, height
                else:
                    cx, cy = (l+right)/2, (t+bottom)/2
                    span = min(2.7*gap, max(height, right-l, bottom-t))
                # Outer and inner brows, eye corners and lip corners can extend
                # past an iris-centred ellipse, especially on stylised faces.
                margins = (70, 105, 107, 336, 334, 300, 33, 133, 263, 362, 61, 291)
                faces.append(dict(cx=cx, cy=cy, span=span, mid=mid, eyes=eyes, gap=gap,
                                  nose=point(1), mouth=point(13), margins=[point(i) for i in margins]))
                if len(faces) == 3:
                    return fields, faces
    return fields, faces


def _partition(mask, limit, min_span):
    """Split dense subject areas, not a whole empty landscape, with context on both sides."""
    import numpy as np
    h, w = mask.shape
    def tight(rect):
        x, y, r, b = rect
        ys, xs = np.where(mask[y:b,x:r] > .22)
        if len(xs) < max(24, w*h*.0018):
            return None
        return x+int(xs.min()), y+int(ys.min()), x+int(xs.max())+1, y+int(ys.max())+1
    first = tight((0,0,w,h))
    if not first:
        return []
    rects = [first]
    while len(rects) < limit:
        x, y, r, b = max(rects, key=lambda z: max(z[2]-z[0], z[3]-z[1]))
        if max(r-x, b-y) <= min_span:
            break
        if r-x >= b-y:
            half = (x+r)//2
            halves = [(x,y,half,b), (half,y,r,b)]
        else:
            half = (y+b)//2
            halves = [(x,y,r,half), (x,half,r,b)]
        parts = [p for p in map(tight, halves) if p]
        if len(parts) < 2:
            break
        rects.remove((x,y,r,b))
        rects.extend(parts)
    for x, y, r, b in rects:
        long = max(r-x,b-y)
        margin = max(.12 * long, .028*max(h,w))
        yield _box((x+r)/2,(y+b)/2,max(r-x,long*.60)+margin*2,
                   max(b-y,long*.60)+margin*2,w,h)


def layout(rgb, size, fields, faces, opts):
    """Return soft mask atlas + explicit region list. User toggles apply independently."""
    import numpy as np
    h, w = rgb.shape[:2]
    W,H = size
    bg, hair, skin, face, clothes, accessory = fields
    yy, xx = np.ogrid[:h,:w]
    records, stamps = [], []

    def fade(t):
        u = np.clip(t,0,1).astype('float32')
        return u*u*(3-2*u)

    def oval(cx,cy,rx,ry,soft=.36):
        d = ((xx-cx)/rx)**2 + ((yy-cy)/ry)**2
        return fade((1-d)/soft)

    def blurred(a,radius):
        im = Image.fromarray(np.clip(a*255,0,255).astype('uint8'))
        return np.asarray(im.filter(ImageFilter.GaussianBlur(max(.65,radius))),dtype='float32') / 255

    def add(kind, rect, mask, opacity=1.):
        x,y,r,b = rect
        l,t,R,B = round(x*W/w), round(y*H/h), round(r*W/w), round(b*H/h)
        width, height = R-l, B-t
        if min(width,height) < 12:
            return
        alpha = mask[y:b,x:r].copy()
        for pos, dist, horizontal in ((x,xx[:,x:r]-x,True),(w-r,r-1-xx[:,x:r],True),
                                      (y,yy[y:b,:]-y,False),(h-b,b-1-yy[y:b,:],False)):
            if pos:
                alpha *= fade(dist / max(2, .115*((r-x) if horizontal else (b-y))))
        if alpha.max() < .15:
            return
        stamp = Image.fromarray(np.clip(alpha*(255*opacity)+.5,0,255).astype('uint8'))
        stamps.append(stamp.resize((STAMP,STAMP),Image.Resampling.BILINEAR))
        records.append(dict(kind=kind,box=[l,t,width,height],slot=len(stamps)-1))

    soft = max(1, max(h,w)*.004)
    head = np.zeros((h,w),np.float32)
    eye_mask = np.zeros_like(head)
    faces = sorted(faces,key=lambda rec: rec['span'], reverse=True)[:3]
    for f in faces:
        cx, cy, span, gap = f['cx'], f['cy'], f['span'], f['gap']
        head = np.maximum(head, oval(cx,cy,span*.54,span*.57,.44))
        if opts['eyes']:
            for a,b in f['eyes']:
                eye_mask = np.maximum(eye_mask,oval(a,b,gap*.53,gap*.355,.73))

    keep = 1-fade((skin-.20)/.56)  # a foreground hand should not acquire fabric weave
    person_face = np.maximum(head,fade((face-.24)/.47))
    near_hair = fade(blurred(hair,soft*6)/.11)
    hair_map = fade((hair+accessory*.94*near_hair-.21)/.48)*keep*(1-person_face)
    # High-contrast costumes (dark armour against bright fabric) can have
    # lower confidence than a blurred sleeve. Recover uncertain fabric near a
    # detected torso only when the segmenter also sees clothing there.
    gray = Image.fromarray(rgb).convert("L")
    lum = np.asarray(gray,dtype='float32')
    high = np.abs(lum-np.asarray(gray.filter(ImageFilter.GaussianBlur(.85))))
    acuity = fade((blurred(np.minimum(high/15,1),max(2,soft*3.3))-.023)/.09)
    support = fade((clothes-.18)/.43)
    for f in faces:
        cx,cy,span=f['cx'],f['cy'],f['span']
        torso = oval(cx,cy+span*1.97,span*1.24,span*1.96,.57)
        if float((torso*clothes).sum()) > .094*max(1,float(torso.sum())):
            support=np.maximum(support,torso*fade((clothes-.048)/.14))
    cloth_map = support*keep*(1-person_face)*(1-hair_map)
    if opts['protect']:
        cloth_map *= acuity
    # Do not infer an absent face. For non-portrait art, allow a texture-only
    # pass on in-focus details; do not inject character descriptions in scenery.
    has_body = bool(faces) or float((hair_map+cloth_map).mean()) > .018
    scene = not opts['protect'] or not has_body
    if scene:
        diff = np.abs(lum-np.asarray(gray.filter(ImageFilter.GaussianBlur(2))))
        focus = blurred(np.minimum(diff/30,1),max(2,soft*3))
        mask = fade((focus-.016)/.12) if opts['protect'] else np.ones_like(head)
        mask *= fade((bg-.12)/.5)*keep*(1-person_face)*(1-hair_map)*(1-cloth_map)
        for rect in _partition(mask,4,max(h,w)*.64):
            add("scene",rect,blurred(mask,soft),.86)
    for kind, alpha, limit in (('hair',hair_map,3),('fabric',cloth_map,4)):
        if not opts[kind]:
            continue
        alpha = blurred(alpha,soft)
        def coverage(rect):
            x,y,r,b = rect
            return float(alpha[y:b,x:r].sum())
        boxes = sorted(_partition(alpha,limit,max(h,w)*.36), key=coverage, reverse=True)
        for rect in boxes[:3]:
            if coverage(rect) < .075*coverage(boxes[0]):
                continue
            add(kind,rect,alpha)
    for f in faces:
        cx,cy,span,gap=f['cx'],f['cy'],f['span'],f['gap']
        if opts['face']:
            support=oval(cx,cy,span*.80,span*.81,.56)
            weights=fade((person_face+hair_map-.05)/.75) if opts['hair'] else person_face
            weights=np.maximum(weights, fade((accessory-.15)/.46)*.94)
            rect = _box(cx,cy,span*1.65,span*1.65,w,h)
            previous = len(records)
            add('face',rect,blurred(support*weights*keep,soft*.6))
            if len(records) > previous and opts.get("cleanSkin"):
                # The redraw mask also includes hair and jewellery. Only the
                # segmenter's confident facial skin is eligible for cleanup.
                from paint_cleanup import skin_guide
                guide = skin_guide(f, rect, fields)
                if guide:
                    records[-1]["skinGuide"] = guide
        if opts['eyes']:
            mx,my=f['mid']
            eye_box=_box(mx,my,gap*2.60,gap*1.39,w,h)
            previous = len(records)
            add('eyes',eye_box,blurred(eye_mask,soft*.54))
            if len(records) > previous and opts.get("micro"):
                records[-1]["eyeGuide"] = [[round(px/w, 7), round(py/h, 7)] for px,py in f["eyes"]]
    if not records:
        raise ValueError("没有识别到所选区域。请启用其他区域或关闭背景保护后重试。")
    atlas=Image.new('L',(STAMP*4,STAMP*math.ceil(len(records)/4)))
    for i,im in enumerate(stamps):
        atlas.paste(im,(STAMP*(i%4),STAMP*(i//4)))
    buffer=io.BytesIO()
    atlas.save(buffer,format='PNG',compress_level=3)
    return records,buffer.getvalue(),len(faces)


def detect(pixels, root, opts):
    import numpy as np
    from hires_tiles import open_large

    with _ANALYSIS:
        with open_large(io.BytesIO(pixels)) as im:
            size = im.size
            im.thumbnail((1024,1024), Image.Resampling.LANCZOS)
            rgb = np.asarray(im.convert('RGB'))
        fields, faces = _scan(rgb,root)
        return layout(rgb,size,fields,faces,opts)
