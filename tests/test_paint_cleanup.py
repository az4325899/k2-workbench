"""Pure array and streamed-tile checks, no detectors, user files or GPU."""
import base64
import io

import pytest
from PIL import Image, ImageFilter

import hires_tiles
import paint_cleanup as clean
import paint_regions

np = pytest.importorskip("numpy")


def _guide(bits):
    return base64.b64encode(np.packbits(bits).tobytes()).decode("ascii")


def _meta(w, h, bits=None):
    if bits is None:
        bits = np.ones((96, 96), dtype=bool)
    zone = dict(kind="face", box=[0, 0, w, h], skinGuide=_guide(bits))
    return dict(scaleMode="localpaint", fromW=w, fromH=h,
                paint=dict(cleanSchema=1, face=True, regions=[zone]))


def _noise(w, h):
    rng = np.random.default_rng(812)
    return np.rint(rng.normal(0, 3.9, (h, w, 1)) + [167, 157, 142]).astype("uint8")


def test_protect_features_hair_hand_and_ornaments_even_without_iris():
    h, w = 300, 360
    fields = np.zeros((6, h, w), dtype=np.float32)
    fields[3] = 1
    fields[1, 140:177, 90:123] = .38
    fields[2, 142:178, 208:248] = .38
    fields[5, 67:105, 153:198] = .38
    face = dict(cx=180, cy=150, span=200, eyes=[(140,120), (220,120)],
                mid=(180,120), gap=80, nose=(180,174), mouth=(180,198),
                margins=[(103, 95), (258, 94)])
    opts = dict(face=True, eyes=False, fabric=False, hair=False, protect=True, cleanSkin=True)
    rgb = np.full((h, w, 3), 127, dtype=np.uint8)
    regions, atlas, _ = paint_regions.layout(rgb, (2*w, 2*h), fields, [face], opts)
    old, original, _ = paint_regions.layout(rgb, (2*w, 2*h), fields, [face], dict(opts, cleanSkin=False))
    assert len(regions) == 1 and "skinGuide" in regions[0] and "skinGuide" not in old[0]
    assert atlas == original and "eyeGuide" not in regions[0]
    meta = _meta(2*w, 2*h)
    meta["paint"]["regions"] = regions
    finish = clean.processor(dict(width=w, height=h), meta)
    data = _noise(w, h)
    result = np.asarray(next(finish([(0, Image.fromarray(data))]))[1])
    for x,y in face["eyes"] + face["margins"] + [face["mouth"], face["nose"],
                                               (104,159), (227,158), (172,86), (29,130)]:
        assert np.array_equal(data[y-3:y+4,x-3:x+4], result[y-3:y+4,x-3:x+4])
    patch = np.s_[151:170, 130:157, 0]
    assert result[patch].std() < data[patch].std() * .65
    fields[3] = 0
    assert clean.skin_guide(face, (0,0,w,h), fields) is None


def test_dots_suppressed_without_smearing_fine_strokes_or_highlights():
    w, h = 307, 207
    yy, xx = np.mgrid[:h,:w]
    data = _noise(w, h)
    lashes = np.abs(xx+.32*yy-109) < .7
    data[lashes] = (34, 18, 13)
    data[115,119] = (255, 255, 255)
    data[70:120, 217] = (234, 119, 127)  # nearly isoluminant coloured edge
    whole = (0,0,w,h)
    mask = Image.new("L", (w,h), 255)
    after = np.asarray(clean._reduce_grain(Image.fromarray(data), whole, mask))
    assert np.array_equal(after[lashes], data[lashes])
    assert np.array_equal(after[115,119], data[115,119])
    assert np.array_equal(after[70:120,217], data[70:120,217])
    region = np.s_[12:-12, 130:200]
    assert after[region][:,:,0].std() < data[region][:,:,0].std() * .5
    assert np.max(abs(after[region].mean((0,1)) - data[region].mean((0,1)))) < .10
    for tones in (.11*xx+.03*yy, np.sin((xx-yy)*2*np.pi/7)*5, lashes*-8):
        fine = np.uint8(np.rint(tones[:,:,None] + [150, 144, 129]))
        filtered = np.asarray(clean._reduce_grain(Image.fromarray(fine), whole, mask))
        assert np.array_equal(filtered, fine)


@pytest.mark.parametrize("mode", ["RGB", "RGBA"])
def test_per_pixel_strip_equivalence_short_rows_overlaps_and_iris_priority(tmp_path, mode):
    w, h = 1207, 237
    layout = dict(width=w, height=h, tileW=457, tileH=89, overlap=22)
    data = _noise(w, h)
    src = Image.fromarray(data).convert(mode)
    tiles = []
    for box in hires_tiles.boxes(layout):
        stream = io.BytesIO()
        src.crop(box).save(stream, format="PNG")
        tiles.append(stream.getvalue())
    loads = []
    def load(i):
        loads.append(i)
        return tiles[i]

    yy,xx = np.mgrid[:96,:96]
    bits = (xx+yy > 24) & (xx-yy < 80) & (xx+yy < 176)
    meta = _meta(w, h, bits)
    meta["paint"]["regions"] *= 2
    iris = Image.new(mode, (18,35), "yellow")
    patch = (422,58,iris,Image.new("L",iris.size,255))
    dst = tmp_path/"result.png"
    hires_tiles.merge(layout, load, dst, patches=[patch], finish=clean.processor(layout, meta))
    assert loads == list(range(len(tiles)))
    if mode == "RGB":
        guide = Image.fromarray(bits.astype("uint8")*255).filter(ImageFilter.GaussianBlur(.95))
        guide = guide.point(lambda v: max(0,(v-125)*255/130)).resize(src.size, Image.Resampling.BILINEAR)
        expected = clean._reduce_grain(src, (0,0,w,h), guide)
    else:
        expected = src.copy()
    expected.paste(iris, (422,58))
    with Image.open(dst) as result:
        assert np.array_equal(np.asarray(expected), np.asarray(result))


@pytest.mark.parametrize("height", [96, 237, 405, 8192, 16384])
def test_mask_interpolation_uses_global_pixel_centres(height):
    # Compare short strips to a full vertical pass, including an offset face.
    width = 141
    rng = np.random.default_rng(19)
    data = rng.integers(1, 255, size=(96, width), dtype="uint8")
    full = Image.fromarray(data).resize((width, height), Image.Resampling.BILINEAR)
    guides = [((3, 5, 3+width, 5+height), data)]
    for start, length in [(0, 1), (3, 64), (height//2, 3), (height-15, 15)]:
        strip = clean._coverage(guides, start+5, (width+7, length))
        assert np.array_equal(np.asarray(strip)[:,3:3+width], np.asarray(full)[start:start+length])
        assert strip.getbbox() == (3, 0, 3+width, length)


def test_disabled_or_legacy_is_a_no_op_and_invalid_guide_is_rejected():
    layout = dict(width=144, height=144)
    meta = _meta(144, 144)
    assert clean.processor(layout, dict(meta,scaleMode="kandinsky")) is None
    assert clean.processor(layout, dict(meta,paint=dict(meta["paint"],face=False))) is None
    assert clean.processor(layout, dict(meta,paint={"face":True})) is None
    for key, value in (("cleanSchema",98), ("regions", [{}]*17),
                       ("regions",[dict(kind="face",skinGuide="x",box=[0,0,144,144])]),
                       ("regions",meta["paint"]["regions"]*4)):
        with pytest.raises(ValueError):
            clean.processor(layout, dict(meta,paint=dict(meta["paint"], **{key:value})))
