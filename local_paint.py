"""Original-art detail pass. A single, frozen stock-ComfyUI prompt per artwork.

CPU analysis emits a small mask atlas. Only the local Krea sampler rewrites
material; Kandinsky handles the final spatial upscaling. No cloud fallback.
"""
from __future__ import annotations

import hashlib
import importlib.util
import math
import re
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field
import requests

import image_input
import kandinsky
import paint_regions
from model_catalog import CATALOG
from workflow_builder import build_hires_workflow, build_workflow


class Options(BaseModel):
    model_config = {"extra": "forbid", "strict": True}
    strength: int = Field(default=32, ge=10, le=50)
    color: int = Field(default=90, ge=0, le=100)
    micro: int = Field(default=78, ge=0, le=100)
    face: bool = True
    eyes: bool = True
    hair: bool = True
    fabric: bool = True
    protect: bool = True
    loraMode: Literal["source", "none", "batch"] = "source"
    hint: str = Field(default="", max_length=400)


def ensure_local(url):
    try:
        addr = urlsplit(url)
        valid = (addr.scheme in ("http", "https") and not addr.username and not addr.password
                 and not addr.query and not addr.fragment and (addr.port is None or addr.port > 0)
                 and addr.hostname in ("localhost", "127.0.0.1", "::1"))
    except (ValueError, TypeError):
        valid = False
    if not valid:
        raise ValueError("原画级精绘仅向本机 ComfyUI 派发，请将连接地址设为本机回环地址")


def status(root, url):
    result = dict(ready=False, model="Krea 2", vae="本机分区 · 小波校色", missing=[])
    try:
        ensure_local(url)
    except ValueError as exc:
        return dict(result, missing=["本机连接"], message=str(exc))
    missing = result["missing"]
    for library in ("numpy", "mediapipe"):
        if importlib.util.find_spec(library) is None:
            missing.append(library)
    for asset in CATALOG["localpaint"]:
        path = Path(root) / asset.path
        try:
            if not path.is_file() or path.stat().st_size != asset.size:
                missing.append(asset.name)
            elif hashlib.sha256(path.read_bytes()).hexdigest() != asset.sha256:
                return dict(result, missing=[asset.name], message=f"{asset.name} 内容校验失败，请移走损坏文件后补齐。")
        except OSError:
            missing.append(asset.name)
    if missing:
        msg = ("缺少本机依赖。请在工作台 Python 环境安装 requirements-paint.txt 并重启。"
               if set(missing) & {"mediapipe","numpy"} else "请先补齐本地分区模型，生成时无需联网。")
        return dict(result, message=msg)
    try:
        with requests.Session() as s:
            s.trust_env = False
            for name in ("SeedVR2PostProcessing", "ImageBlend", "CropMask", "ImageCompositeMasked"):
                response = s.get(url.rstrip("/") + "/object_info/" + name, timeout=3, allow_redirects=False)
                if response.status_code == 404:
                    missing.append(name)
                    continue
                response.raise_for_status()
                required = response.json().get(name, {}).get("input", {}).get("required", {})
                if not required or (name == "SeedVR2PostProcessing" and "color_correction_method" not in required):
                    missing.append(name)
    except (ValueError, requests.RequestException, AttributeError):
        return dict(result, missing=["ComfyUI"], message="无法连接本机 ComfyUI")
    return dict(result, ready=not missing,
                message="本地分区与校色可用" if not missing else "请更新 ComfyUI 节点：" + "、".join(missing))


def recipe(snapshot, settings, opts, external):
    """Use only model identifiers and *actually applied* LoRAs; never run an imported graph."""
    original = bool(not external and snapshot.get("unet") and snapshot.get("clip")
                    and snapshot.get("vae") and "krea" in str(snapshot.get("clipType", "")).lower())
    config = snapshot if original else settings
    for k in ("unet", "clip", "vae"):
        if not isinstance(config.get(k),str) or not config[k].strip():
            raise ValueError("请先在目标批次配置 Krea 2 主模型、CLIP 和 VAE")
    if "krea" not in str(config.get("clipType","krea2")).lower():
        raise ValueError("原画级精绘需要 Krea 2 的模型配置")
    if opts["loraMode"] == "batch":
        raw = settings.get("loraFixed") or []
        if not raw:
            raise ValueError("目标批次没有固定 LoRA，请先挂载或选择不使用 LoRA")
    elif opts["loraMode"] == "source":
        raw = snapshot.get("loras") or [] if original else []
    else:
        raw = []
    if not isinstance(raw,list) or len(raw)>32:
        raise ValueError("LoRA 列表无效或超过 32 个")
    loras = []
    for item in raw:
        if not isinstance(item,dict) or not isinstance(item.get("name"),str) or not item["name"].strip():
            raise ValueError("原图缺少有效的 LoRA 名称")
        try:
            w, cw = float(item.get("weight",1)),float(item.get("clipWeight") or 0)
        except (ValueError,TypeError,OverflowError) as exc:
            raise ValueError("LoRA 权重无效") from exc
        if not all(math.isfinite(v) and abs(v)<=10 for v in (w,cw)):
            raise ValueError("LoRA 权重超出范围")
        loras.append(dict(name=item["name"],weight=w,clipWeight=cw))
    return dict(unet=config["unet"],clip=config["clip"],vae=config["vae"],clipType=config.get("clipType") or "krea2",
                sampler=config.get("sampler") or "er_sde",scheduler=config.get("scheduler") or "simple",
                loras=loras,loraMode="fixed" if loras else "none",loraFixed=loras,steps=8,cfg=1.5,
                modelSource="source" if original else "batch")


NEGATIVE = ("added objects, duplicate features, extra pupils, changed gaze, new face, altered expression, "
             "new embellishments, new patterns, added text, signature, watermark, deformed anatomy, "
             "changed lighting, harsh outlines, posterization, overexposure, rough brushwork, blur, noise")
_SUBJECTS = {
    "face": ("A close-up detail of the same face in the original illustration. A perfectly clean, evenly "
             "luminous complexion with silky, softly graded skin tones. Preserve the original facial features, "
             "intent of the gaze and expression. Finely drawn individual eyebrows and eyelashes, delicate sharp "
             "contours, smooth natural shading around the lips, finely separated strands along the temples, "
             "subtle facets of the original jewelry. Beautiful soft shadows, translucent skin and restrained "
             "reflections. Clean antialiased edges."),
    "eyes": ("An extreme close-up illustration cropped at both eyes, the original gaze, brows and exact eyelid "
             "contour. Remarkable precision in the deeply colored irises, sharp individual radial filaments, subtle "
             "ridges and concentric relief surrounding the dark round pupils, limbal rings and a single pin point "
             "reflection, translucent glossy surface. Tiny sharp dark tapered lashes with separation and natural "
             "curves above and below the eyes. Rich local contrast in the irises. Soft clean skin, preserve exact "
             "color, expression and eye shape."),
    "hair": ("A close cropped detail of flowing hair, filling the frame. Preserve exactly the existing silhouette "
             "and direction of each lock, delicately separate the long silky individual strands, subtle satin "
             "highlights in the shadow, precise metallic glints on existing hair ornaments. Keep their shapes."),
    "fabric": ("A tight crop of the original garment, fabric filling the frame. Fine threads and subtle weave "
               "follow each existing fold and seam. Tactile embroidery, clean stitching, smooth satin highlights, "
               "tiny controlled reflections on existing fastenings. Preserve the exact cut and pattern."),
    "scene": ("A close crop of the existing environment. Faithful material detail on existing surfaces, fine "
              "naturally broken edges, restrained specular reflections, preserve geometry and depth of field."),
}
_CONTEXT = {
    "face": r"\b(?:face|eyes|brows|earrings|cheekbones)\b|面容|脸庞|眼睛|眼眸|耳坠",
    "eyes": r"\b(?:eyes|irises|eyelashes|brows)\b|眼睛|瞳孔|眼眸",
    "hair": r"\b(?:hair|hairpin|ponytail|braid|locks)\b|头发|发丝|马尾|发簪",
    "fabric": r"\b(?:robe|belt|jacket|gown|coat|dress|fabric|silk|armor|clothing|velvet)\b|衣|裙|绣|织|丝绸",
    "scene": r"\b(?:crystal|ice|sparks|stone|wood|fire|glass|water|leaves|trees|snow)\b|冰|水晶|火花|树|雪",
}


def describe(kind, source, hint):
    # Never ask a small hair/fabric tile to re-compose the original full figure.
    phrases = [p.strip() for p in re.split(r"[,.;!，。；！\n]", str(source)[:12000])]
    refs = [s[:150] for s in phrases if re.search(_CONTEXT[kind],s,re.I)]
    ref = " Visible reference: " + ", ".join(refs[:3]) + "." if refs else ""
    extra = " " + hint.strip() if hint.strip() else ""
    if kind == "eyes":
        return _SUBJECTS[kind] + ref + extra
    return (_SUBJECTS[kind] + ref + extra + " Immaculate fine rendering in the original artwork's style. "
            "Preserve color, lighting, design, scale and pose. No new elements or lettering.")


def _scale(add, image, w, h):
    return add("ImageScale",dict(image=image,width=w,height=h,upscale_method="lanczos",crop="disabled"))


def _base(add, src, width, height, w, h):
    if (width,height)==(w,h):
        return src
    # First enhance detail on the original, not on an already upsampled file.
    if min(w/width,h/height) >= 1.78:
        factor = 4 if min(w/width,h/height)>=3.65 else 2
        tile = 1664//factor
        overlap = min(128//factor, min(width, height)//2)
        if max(width,height)>tile and min(width,height)>=64:
            split = add("SplitImageToTileList",dict(image=src,tile_width=min(width,tile),
                        tile_height=min(height,tile),overlap=overlap))
            hi = kandinsky.append_stage(add,split,min(width,tile)*factor,min(height,tile)*factor,None,
                    src_width=min(width,tile),src_height=min(height,tile))
            src = add("ImageMergeTileList",dict(image_list=hi,final_width=width*factor,
                      final_height=height*factor,overlap=overlap*factor))
        else:
            src = kandinsky.append_stage(add,src,width*factor,height*factor,None,
                                         src_width=width,src_height=height)
        if (width*factor,height*factor)==(w,h):
            return src
    return _scale(add,src,w,h)


def _canvas(width,height,limit):
    k=min(1,limit/max(width,height))
    return max(1,round(width*k)), max(1,round(height*k))


def _work_size(kind, w, h):
    edge={"face":1248,"eyes":1152,"hair":1104,"fabric":1152,"scene":1024}[kind]
    return tuple(max(256,round(edge*n/max(w,h)/16)*16) for n in (w,h))


def build(config, src_name, mask_name, plan, regions, opts, source, seed, prefix):
    """Reconstruct safe loader chains and composite before a tiled native 2x tail."""
    from workflow_builder import _attach_loras

    w,h = plan["width"],plan["height"]
    W,H = plan["outW"]//2,plan["outH"]//2
    # For a smaller, non-tiled enlargement let ImageSR see every input pixel.
    if not plan.get("tileLayout") and max(W,H) < max(w,h):
        W,H = w,h
    # Bound large intermediate clones. High-priority facial details stay at
    # half the final dimensions, so the last pass needs only a native 2x.
    bw,bh = _canvas(W,H,4096)
    loader = build_workflow({**config,"upMode":"direct","up":1},"","",seed,512,512,512,512,[],"studio/k2")
    graph = {k:loader[k] for k in ("1","2","3")}
    model,clip = _attach_loras(graph,["1",0],["2",0],config["loras"])
    node = 100
    def add(kind,args):
        nonlocal node
        node += 1
        graph[str(node)]={"class_type":kind,"inputs":args}
        return [str(node),0]

    src = add("LoadImage",{"image":src_name})
    atlas = add("LoadImageMask",{"image":mask_name,"channel":"red"})
    negatives = {}
    texts = {}
    layers = []
    for region in regions:
        kind = region["kind"]
        x,y,rw,rh = region["box"]
        tw,th = _work_size(kind,rw,rh)
        if kind not in texts:
            texts[kind]=add("CLIPTextEncode",dict(clip=clip,text=describe(kind,source,opts["hint"])))
        negative = NEGATIVE
        if kind == "face":
            negative += ", invented skin markings, dirt, blemishes, paint splashes, extra spots"
        if negative not in negatives:
            negatives[negative] = add("CLIPTextEncode", dict(clip=clip, text=negative))
        cropped=add("ImageCrop",dict(image=src,x=x,y=y,width=rw,height=rh))
        # Keep both eyes in a single crop for a consistent gaze. Restore the
        # tiny reference before sampling rather than feeding enlarged blur.
        if kind == "eyes" and min(rw, rh) >= 64 and max(rw, rh) <= 400 and tw >= 2.5 * rw:
            ref = kandinsky.append_stage(add, cropped, tw, th, None, src_width=rw, src_height=rh)
            region["referenceScale"] = 4
        else:
            ref=_scale(add,cropped,tw,th)
        latent=add("VAEEncode",dict(vae=["3",0],pixels=ref))
        amount=round(opts["strength"]/100 * {"scene":.68,"fabric":.86,"hair":.88}.get(kind,1),3)
        samples=add("KSampler",dict(model=model,positive=texts[kind],negative=negatives[negative],latent_image=latent,
                    seed=seed,steps=config["steps"],cfg=config["cfg"],sampler_name=config["sampler"],
                    scheduler=config["scheduler"],denoise=amount))
        region.update(sample=[tw,th],samplerNode=samples[0],denoise=amount)
        layer=add("VAEDecode",dict(vae=["3",0],samples=samples))
        if opts["color"]:
            calibrated=add("SeedVR2PostProcessing",dict(images=layer,original_resized_images=ref,
                                                         color_correction_method="wavelet"))
            layer=(calibrated if opts["color"]==100 else add("ImageBlend",dict(
                image1=layer,image2=calibrated,blend_factor=opts["color"]/100,blend_mode="normal")))
        u=paint_regions.STAMP
        i=region["slot"]
        mask=add("CropMask",dict(mask=atlas,x=u*(i%4),y=u*(i//4),width=u,height=u))
        layers.append((region,layer,mask))

    master=_base(add,src,w,h,bw,bh)
    for region,layer,mask in layers:
        if region["kind"] in ("face","eyes") and (bw,bh)!=(W,H):
            master=_scale(add,master,W,H)
            bw,bh=W,H
        x,y,rw,rh=region["box"]
        left,top=round(x*bw/w),round(y*bh/h)
        right,bottom=round((x+rw)*bw/w),round((y+rh)*bh/h)
        scaled=_scale(add,layer,max(1,right-left),max(1,bottom-top))
        master=add("ImageCompositeMasked",dict(destination=master,source=scaled,mask=mask,
                                                x=left,y=top,resize_source=False))
    if (bw,bh)!=(W,H):
        master=_scale(add,master,W,H)
    tail={**plan,"mode":"kandinsky","width":W,"height":H,"scale":2}
    return build_hires_workflow({},src_name,tail,seed,None,None,None,None,prefix,prepared=(graph,master))


def prepare(config, pixels, external, plan, opts, source, seed, root, prefix):
    try:
        recognition = dict(opts, cleanSkin=bool(opts.get("face") and plan.get("tileLayout")))
        regions,atlas,faces=paint_regions.detect(pixels,root,recognition)
    except (ImportError,OSError,RuntimeError,AttributeError) as exc:
        raise ValueError(f"本地区域识别失败，请检查分区模型和 MediaPipe：{exc}") from exc
    digest=hashlib.sha256(atlas).hexdigest()
    name=image_input.input_name(digest,hires=True)
    graph=build(config,external["input"],name,plan,regions,opts,source,seed,prefix)
    data=dict(maskSha256=digest,maskInput=name,paint={**opts,"faces":faces,"regions":regions,
              "modelSource":config["modelSource"],"schema":1},nativeScale=2)
    if recognition["cleanSkin"] and any(r.get("skinGuide") for r in regions):
        from paint_cleanup import SCHEMA
        data["paint"]["cleanSchema"] = SCHEMA
    if (opts.get("eyes") and opts.get("micro") and plan.get("tileLayout")
            and max(plan["outW"], plan["outH"]) >= 4096 and any(r.get("eyeGuide") for r in regions)):
        from paint_micro import SCHEMA
        data["paint"]["microSchema"] = SCHEMA
    return graph,atlas,data
