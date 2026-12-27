"""No GPU, image files, ComfyUI or model downloads required."""
import io

import pytest
from PIL import Image

import hires_tiles
import paint_micro as optics


def encoded(im):
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def test_native_window_matches_both_ramps_even_on_shifted_last_tiles(tmp_path):
    layout = dict(width=351, height=295, tileW=152, tileH=142, overlap=37)
    tiles = [encoded(Image.new("RGB", (r-l,b-t), (26*i, 254-i*17, 32+i*20)))
             for i,(l,t,r,b) in enumerate(hires_tiles.boxes(layout))]
    base = tmp_path / "full.png"
    hires_tiles.merge(layout, tiles.__getitem__, base)
    with Image.open(base) as img:
        for box in ((111, 68, 300, 225), (0, 0, 351, 295), (198, 140, 211, 222), (37, 45, 279, 110)):
            patch = optics._window(layout, tiles.__getitem__, box)
            assert patch.tobytes() == img.crop(box).tobytes()


def test_native_overlay_after_seams_has_exact_boundaries(tmp_path):
    layout = dict(width=488, height=232, tileW=232, tileH=145, overlap=60)
    tiles = [encoded(Image.new("RGB", (r-l, b-t), (31*i, 45, 44)))
             for i,(l,t,r,b) in enumerate(hires_tiles.boxes(layout))]
    base, enhanced = tmp_path/"base.png", tmp_path/"proof.png"
    patch = Image.new("RGB", (140, 147), (127, 60, 201))
    mask = Image.new("L", patch.size, 255)
    mask.paste(0, (7, 3, 71, 58))
    hires_tiles.merge(layout, tiles.__getitem__, base)
    hires_tiles.merge(layout, tiles.__getitem__, enhanced, patches=[(157, 45, patch, mask)])
    with Image.open(base) as org, Image.open(enhanced) as proof:
        org.paste(patch, (157, 45), mask)
        assert org.tobytes() == proof.tobytes()


def test_not_applied_when_eyes_are_ambiguous_or_disabled():
    pytest.importorskip("numpy")
    img = Image.new("RGB", (294, 294), (80, 78, 74))
    assert optics.develop(img, 147, 147, 484, 0, 100) is None
    assert optics.develop(img, 147, 147, 92, 0, 100) is None
    assert optics.develop(img, 17, 17, 415, 0, 100) is None
    assert not optics.prepare({}, None, {"eyes": False, "micro": 82}, 2)[0]
    assert not optics.prepare({}, None, {"eyes": True, "micro": 0}, 2)[0]
    with pytest.raises(ValueError):
        optics.prepare({}, None, {"microSchema": 98, "eyes": True, "micro": 50}, 1)


def test_iris_only_preserves_background_and_highlights(tmp_path):
    np = pytest.importorskip("numpy")
    w,h=900, 420
    y,x = np.ogrid[:h,:w]
    radius = np.minimum(np.hypot(y-200, x-230), np.hypot(y-222, x-670))
    colour = np.select([radius < 18, radius < 55, radius < 62], [19,105,41], default=154)
    colour[203:208,263:268] = 254
    img = Image.fromarray(np.repeat(colour[...,None],3,-1).astype('uint8'))
    layout = dict(width=w, height=h, tileW=330, tileH=224, overlap=36)
    tiles = [encoded(img.crop(b)) for b in hires_tiles.boxes(layout)]
    params = dict(eyes=True, micro=86, microSchema=1, regions=[dict(kind="eyes",
                  eyeGuide=[[230/w,200/h],[670/w,222/h]])])
    seen = []
    def load(i):
        seen.append(i)
        return tiles[i]
    patches, loader = optics.prepare(layout,load,params,171)
    assert len(patches) == 2
    assert patches[0][2].tobytes() == optics.prepare(layout,tiles.__getitem__,params,171)[0][0][2].tobytes()
    native = tmp_path/"detail.png"
    hires_tiles.merge(layout,loader,native,patches=patches)
    assert sorted(seen) == list(range(len(tiles)))
    with Image.open(native) as rendered:
        a = np.asarray(rendered)
        diff = np.abs(a.astype(int) - np.asarray(img))
        assert diff[radius>78].max()==0 and diff[radius<11].max()==0
        assert diff[203:208,263:268].max()==0 and diff[(radius>26)&(radius<45)].mean()>3
        assert a.shape == (h,w,3)
