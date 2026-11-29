# -*- coding: utf-8 -*-
"""智能程度：用户可调，从"几乎全靠规则"到"几乎全由模型生成"。

0 规则：模板写死，模型不参与
1 润色：事实由规则算，措辞交给模型
2 主写：模型基于事实写，规则只做校验与兜底
3 自由：模型自己组织内容，只禁止添加事实
"""
from __future__ import annotations

import json
from pathlib import Path

LEVELS = {
    0: "规则",
    1: "润色",
    2: "主写",
    3: "自由",
}


def load(data_dir):
    path = Path(data_dir) / "settings.json"
    try:
        data = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return {"smartness": 2}
    level = data.get("smartness")
    try:
        level = int(level)
    except (TypeError, ValueError):
        level = 2
    return {"smartness": max(0, min(3, level))}


def save(data_dir, level):
    try:
        level = int(level)
    except (TypeError, ValueError):
        raise ValueError("智能程度要选 0–3") from None
    level = max(0, min(3, level))
    (Path(data_dir) / "settings.json").write_text(
        json.dumps({"smartness": level}, ensure_ascii=False, indent=2) + "\n", "utf-8")
    return {"smartness": level, "label": LEVELS[level]}
