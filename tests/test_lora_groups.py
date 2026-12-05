# -*- coding: utf-8 -*-
"""分类型随机 LoRA：严格按类型抽样、可复现、排除生效、正确挂进工作流。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import core
import lora_rules  # noqa: E402

STYLE = [f"krea2_{n}.safetensors" for n in
         ("darkbrush", "dotmatrix", "rainywindow", "neondrip")]
ROLE = [f"priestess_{n}.safetensors" for n in ("a", "b", "c", "d")]
LIB = STYLE + ROLE


def base(**kw):
    s = {
        "loraMode": "random", "loraPool": "groups", "loraWMin": 0.4, "loraWMax": 0.6,
        "loraWSumMax": 3.0, "loraSeed": 11,
        "loraGroups": [
            {"category": "画师画风", "members": STYLE, "min": 2, "max": 3},
            {"category": "角色", "members": ROLE, "min": 1, "max": 1},
        ],
    }
    s.update(kw)
    return s


def test_strict_grouping_and_counts(monkeypatch):
    monkeypatch.setattr(lora_rules, "compatible_loras", lambda lib, nt=None, unet=None: (list(lib), []))
    for idx in range(12):
        out = core.resolve_loras(base(), 999, idx, LIB, {})
        names = [x["name"] for x in out]
        styles = [n for n in names if n in STYLE]
        roles = [n for n in names if n in ROLE]
        assert 2 <= len(styles) <= 3, names
        assert len(roles) == 1, names
        assert len(set(names)) == len(names)


def test_same_seed_same_result(monkeypatch):
    monkeypatch.setattr(lora_rules, "compatible_loras", lambda lib, nt=None, unet=None: (list(lib), []))
    a = core.resolve_loras(base(), 4242, 3, LIB, {})
    b = core.resolve_loras(base(), 4242, 3, LIB, {})
    assert a == b


def test_excluded_and_disabled_never_picked(monkeypatch):
    monkeypatch.setattr(lora_rules, "compatible_loras", lambda lib, nt=None, unet=None: (list(lib), []))
    s = base(loraExclude=[STYLE[0]], loraDisabled=[ROLE[3]])
    for idx in range(15):
        names = [x["name"] for x in core.resolve_loras(s, 7, idx, LIB, {})]
        assert STYLE[0] not in names
        assert ROLE[3] not in names


def test_group_without_available_members_is_skipped(monkeypatch):
    monkeypatch.setattr(lora_rules, "compatible_loras",
                        lambda lib, nt=None, unet=None: (list(ROLE), []))
    out = core.resolve_loras(base(), 5, 0, LIB, {})
    names = [x["name"] for x in out]
    assert names and all(n in ROLE for n in names), names
    assert len([n for n in names if n in ROLE]) == 1


def test_build_pool_and_diag_for_groups(monkeypatch):
    monkeypatch.setattr(lora_rules, "compatible_loras", lambda lib, nt=None, unet=None: (list(lib), []))
    s = base()
    assert set(core.build_pool(s, LIB, {})) == set(STYLE + ROLE)
    assert core.lora_pool_diag(s, LIB, {}) == ""

    empty = base(loraGroups=[])
    assert core.lora_pool_diag(empty, LIB, {}) == "分类型随机还没配置分组，本张不会挂 LoRA"


def test_group_loras_are_mounted_into_workflow(monkeypatch):
    monkeypatch.setattr(lora_rules, "compatible_loras", lambda lib, nt=None, unet=None: (list(lib), []))
    eff = dict(core.DEFAULTS)
    eff.update(base())
    snap, _ = core.freeze_plan(
        {"prompt": "a quiet forest", "neg": "", "ratio": "2:3", "idx": 0, "name": "t"},
        eff, LIB, {})
    names = [l["name"] for l in snap["loras"]]
    nodes = [n for n in snap["workflow"].values()
             if n["class_type"] in ("LoraLoader", "LoraLoaderModelOnly")]
    assert {n["inputs"]["lora_name"] for n in nodes} == set(names)
    assert len(nodes) == len(names)
    assert 3 <= len(names) <= 4
