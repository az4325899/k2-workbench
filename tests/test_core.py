# -*- coding: utf-8 -*-
"""core 层单元测试：解析器 / 尺寸 / 三层继承 / LoRA 随机 / iTXt。

跑：E:\\ai\\venv\\Scripts\\python.exe -m pytest studio/tests -q
"""
import json
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import core
import lora_rules  # noqa: E402


# ---------------------------------------------------------------- 解析器
def _block(i: int, digits: int = 3) -> str:
    return (f"{i:0{digits}d} · 分类{i % 10} / 角色{i}\n建议比例：4:5\n"
            f"POSITIVE PROMPT\nAn anime illustration of woman {i}.\nNEGATIVE PROMPT\nwatermark.\n")


def test_parse_100():
    rows = core.parse_prompts("\n====\n".join(_block(i) for i in range(1, 101)))
    assert len(rows) == 100
    assert rows[0]["prompt"].startswith("An anime")
    assert rows[0]["neg"].startswith("watermark")
    assert rows[0]["ratio"] == "4:5"


def test_parse_1000_four_digit_index():
    """R1 回归：4 位编号必须能识别，不能丢条目或污染上一条。"""
    rows = core.parse_prompts("\n====\n".join(_block(i, 4) for i in range(1, 1001)))
    assert len(rows) == 1000
    assert "woman 1000" in rows[-1]["prompt"]


def test_parse_markdown_and_labels():
    txt = """**001 · 测试**
**建议比例**：3:4
**正向提示词**
a girl, **soft light**
**反向提示词**：watermark, text"""
    rows = core.parse_prompts(txt)
    assert len(rows) == 1
    assert rows[0]["ratio"] == "3:4"
    assert "soft light" in rows[0]["prompt"]
    assert "watermark" in rows[0]["neg"]


def test_parse_preamble_dropped():
    txt = "下面是 3 条提示词，请直接使用：\n\n001 · A\n建议比例：1:1\nPOSITIVE PROMPT\ngirl a\nNEGATIVE PROMPT\nbad"
    rows = core.parse_prompts(txt)
    assert len(rows) == 1
    assert rows[0]["name"] == "A"


def test_parse_series_markdown_headings():
    text = """# 提示词合集
说明文字
# A. 第一系列
关键词：不要进入正文
## A01｜第一张
Quiet room.
Soft daylight.
## A02 | 第二张
建议比例：4:5
A mountain.
NEGATIVE PROMPT
watermark
# B. 第二系列
分组说明
## B01｜第三张
A lake.
## 统一生成检查标准
- 不要进入正文
"""
    assert core.parse_prompts(text) == [
        {"name": "A01｜第一张", "prompt": "Quiet room. Soft daylight.", "neg": "", "ratio": ""},
        {"name": "A02 | 第二张", "prompt": "A mountain.", "neg": "watermark", "ratio": "4:5"},
        {"name": "B01｜第三张", "prompt": "A lake.", "neg": "", "ratio": ""},
    ]


# ---------------------------------------------------------------- 尺寸
def test_ratio_size_4x5():
    w, h = core.ratio_size("4:5", 1.0)
    assert abs(w / h - 0.8) < 0.02
    assert w % 16 == 0 and h % 16 == 0


def test_final_size_cap():
    fw, fh = core.final_size(1024, 1536, 2, 2816)
    assert fw % 8 == 0 and fh % 8 == 0
    assert max(fw, fh) <= 2816


# ---------------------------------------------------------------- 三层继承
@pytest.fixture()
def tmp_db(tmp_path, monkeypatch):
    db = core.DBH(str(tmp_path / "t.db"))
    monkeypatch.setattr(core, "DB", db)
    return db


def test_effective_settings_inherit(tmp_db):
    db = tmp_db
    db.set_settings({"steps": 10})
    bid = db.x("INSERT INTO batches(project_id,name,created_at,updated_at) VALUES(1,'b',0,0)")
    tid = db.x("INSERT INTO tasks(batch_id,idx,name,prompt,status,created_at) VALUES(?,0,'t','p','pending',0)", (bid,))

    task = db.q("SELECT * FROM tasks WHERE id=?", (tid,), one=True)
    assert core.effective_settings(bid, task)["steps"] == 10

    db.x("UPDATE batches SET overrides=? WHERE id=?", (json.dumps({"steps": 12}), bid))
    task = db.q("SELECT * FROM tasks WHERE id=?", (tid,), one=True)
    assert core.effective_settings(bid, task)["steps"] == 12

    db.x("UPDATE tasks SET overrides=? WHERE id=?", (json.dumps({"steps": 7}), tid))
    task = db.q("SELECT * FROM tasks WHERE id=?", (tid,), one=True)
    assert core.effective_settings(bid, task)["steps"] == 7


# ---------------------------------------------------------------- LoRA 随机
LIB = [f"krea2_{n}.safetensors" for n in
       ("darkbrush", "dotmatrix", "rainywindow", "neondrip", "softwatercolor")]


def test_resolve_fixed():
    s = {"loraMode": "fixed", "loraFixed": [{"name": LIB[0], "weight": 0.6, "clipWeight": 0}]}
    out = core.resolve_loras(s, 1, 0, LIB, {})
    assert out == [{"name": LIB[0], "weight": 0.6, "clipWeight": 0.0}]


def test_resolve_random_reproducible_and_capped(monkeypatch):
    # 随机逻辑本身与兼容性判定解耦：这里只验证抽样/上限，兼容性由 test_rc16 单独验证
    monkeypatch.setattr(lora_rules, "compatible_loras", lambda lib, nt=None, unet=None: (list(lib), []))
    s = {"loraMode": "random", "loraPool": "all", "loraMin": 2, "loraMax": 3,
         "loraWMin": 0.3, "loraWMax": 0.8, "loraWSumMax": 1.0, "loraSeed": 42}
    a = core.resolve_loras(s, 123, 0, LIB, {})
    b = core.resolve_loras(s, 123, 0, LIB, {})
    assert [x["name"] for x in a] == [x["name"] for x in b]
    assert 2 <= len(a) <= 3
    assert sum(x["weight"] for x in a) <= 1.05


def test_resolve_none():
    assert core.resolve_loras({"loraMode": "none"}, 1, 0, LIB, {}) == []


def test_lora_category():
    assert core.lora_category("krea2_darkbrush.safetensors") == "官方风格"
    assert core.lora_category("NIJISIS_krea2_V_2.safetensors") == "画师画风"
    assert core.lora_category("krea2_极光旧梦.safetensors", {"src": "AURORAL"}) == "光影画质"


# ---------------------------------------------------------------- 工作流
def test_build_workflow_lora_chain():
    snap = {"unet": "u.safetensors", "clip": "c.safetensors", "vae": "v.safetensors", "clipType": "krea2",
            "steps": 8, "cfg": 1.0, "sampler": "euler", "scheduler": "simple", "denoise": 1.0,
            "up": 1, "upSteps": 8, "upDen": 0.4}
    loras = [{"name": LIB[0], "weight": 0.7, "clipWeight": 0},
             {"name": LIB[1], "weight": 0.5, "clipWeight": 0.4}]
    wf = core.build_workflow(snap, "p", "n", 1, 512, 512, 512, 512, loras, "studio/x")
    assert wf["7"]["inputs"]["model"] == ["31", 0]        # 两个 LoRA 串到最后
    assert wf["31"]["class_type"] == "LoraLoader"          # 带 CLIP 权重走 LoraLoader
    assert wf["5"]["class_type"] == "ConditioningZeroOut"  # cfg=1 走零化
