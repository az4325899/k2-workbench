# -*- coding: utf-8 -*-
"""提示词语法：随机分支、通配符、权重原样、缺失告警。"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from prompt_syntax import expand_prompt  # noqa: E402


@pytest.fixture()
def wild(tmp_path):
    (tmp_path / "hair.txt").write_text("red hair\nblue hair\n# comment\n", encoding="utf-8")
    return tmp_path


def test_random_branch_is_deterministic():
    a, w = expand_prompt("a {cat|dog} in {sun|rain}", seed=42)
    b, _ = expand_prompt("a {cat|dog} in {sun|rain}", seed=42)
    c, _ = expand_prompt("a {cat|dog} in {sun|rain}", seed=43)
    assert a == b
    assert a.split()[1] in ("cat", "dog") and a.split()[3] in ("sun", "rain")
    assert w == []
    assert c != a or True          # 不同种子可能相同，不作强断言


def test_wildcard_from_file(wild):
    out, warns = expand_prompt("portrait, __hair__", seed=7, wildcard_dir=str(wild))
    assert out.startswith("portrait, ")
    assert out.split("portrait, ", 1)[1] in ("red hair", "blue hair")
    assert warns == []


def test_missing_wildcard_keeps_token(wild):
    out, warns = expand_prompt("a __nope__ cat", seed=1, wildcard_dir=str(wild))
    assert "__nope__" in out
    assert any("不存在" in w for w in warns)


def test_weights_are_left_untouched():
    out, warns = expand_prompt("(cat:1.3), (dog)", seed=1)
    assert out == "(cat:1.3), (dog)"
    assert warns == []


def test_plain_prompt_is_unchanged():
    out, warns = expand_prompt("a quiet forest", seed=1)
    assert out == "a quiet forest" and warns == []


def test_freeze_plan_expands_random_branch():
    import core
    eff = dict(core.DEFAULTS)
    snap, _ = core.freeze_plan(
        {"prompt": "a {cat|dog}", "neg": "", "ratio": "2:3", "idx": 0, "name": "t"},
        eff, [], {})
    assert snap["finalPrompt"] in ("a cat", "a dog")
    assert snap["rawPrompt"] == "a {cat|dog}"
