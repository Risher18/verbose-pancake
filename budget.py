# -*- coding: utf-8 -*-
"""主动提醒的「打断预算」——一天最多主动找 N 次，关键变化必达。

为什么要有这一层：
    主动提醒已经有三条来源（proactive 的事件触发 / nudges 的身份与习惯 / notify 的早晚摘要，
    外加每 60 秒一次的定时巡查）。来源多了，问题是「来多少」没有节制 —— 太吵，用户会整体关掉。
    克制才被当真，所以给「主动来找」设一个可感的预算。

三条规矩（都由确定性规则算，不由模型「想不想说」）：
    1. 一天最多 N 次（默认 3，可在 data/prefs.json 的 proactive_budget 改）；
    2. 用完就静默，被压下来的话攒进「今天还压了 N 条」，晚间一次说完；
    3. 只有「真正改变行动」的瞬间必达（完成一件 / 今天那件翻转 / 卡点被解开），不占预算。

落盘：data/proactive_budget.json（关掉页面也留得住）。单文件版不落盘，只做展示。
"""
from __future__ import annotations

import json
from pathlib import Path

FILE = "proactive_budget.json"
DEFAULT_PER_DAY = 3
MAX_PER_DAY = 12          # 配置写歪了也不至于变成无限打扰
KEEP_DEFERRED = 12        # 一天最多攒这么多条，超了丢最旧的

# 「必达」白名单：只有这几类算「真正改变行动」的瞬间。
#   done       —— 完成一件（今天那件事变了，用户正要看到下一步）
#   flip       —— 今天那件翻转（定位/规则改完，判定结论变了）
#   unblock    —— 卡点被解开（原本 unknown/unmet 的条件变成 met）
ESSENTIAL = ("done", "flip", "unblock")


def _read(data_dir):
    path = Path(data_dir) / FILE
    try:
        data = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    record = {
        "date": str(data.get("date") or ""),
        "used": _int(data.get("used"), 0),
        "limit": _int(data.get("limit"), DEFAULT_PER_DAY),
        "deferred": data.get("deferred") if isinstance(data.get("deferred"), list) else [],
    }
    return record


def _write(data_dir, record):
    path = Path(data_dir) / FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", "utf-8")
    return record


def _int(value, default):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def limit_of(data_dir):
    """N 在哪设置：data/prefs.json 的 proactive_budget，缺省 3，范围 0..12。"""
    path = Path(data_dir) / "prefs.json"
    try:
        prefs = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        prefs = {}
    value = prefs.get("proactive_budget") if isinstance(prefs, dict) else None
    limit = _int(value, DEFAULT_PER_DAY)
    return max(0, min(MAX_PER_DAY, limit))


def _fresh(record, clock):
    """跨天重置：预算按自然日算，昨天的计数不该压今天的嘴。"""
    today = str(clock or "")[:10]
    if not today:
        return record
    if record.get("date") != today:
        record["date"] = today
        record["used"] = 0
        record["deferred"] = []
    return record


def is_essential(kind):
    """这条主动要不要「必达」（不占预算）。"""
    return str(kind or "").strip() in ESSENTIAL


def spend(data_dir, kind, text="", clock=""):
    """问一次「这次要不要真的出来」。

    返回 {"allow": bool, "used": n, "limit": n, "essential": bool}。
    allow 为假时，text 被记进 deferred，晚间由 take_deferred() 一次说完。
    """
    record = _fresh(_read(data_dir), clock)
    record["limit"] = limit_of(data_dir)
    essential = is_essential(kind)
    if essential:
        _write(data_dir, record)
        return {"allow": True, "used": record["used"], "limit": record["limit"],
                "essential": True}

    if record["used"] < record["limit"]:
        record["used"] += 1
        _write(data_dir, record)
        return {"allow": True, "used": record["used"], "limit": record["limit"],
                "essential": False}

    # 预算用完：静默，但把这句话攒下来，别丢
    message = str(text or "").strip()
    if message:
        deferred = [item for item in record["deferred"] if isinstance(item, dict)]
        if not any(item.get("text") == message for item in deferred):
            deferred.append({"text": message[:160], "kind": str(kind or "")[:24],
                             "at": str(clock or "")[:16]})
        record["deferred"] = deferred[-KEEP_DEFERRED:]
    _write(data_dir, record)
    return {"allow": False, "used": record["used"], "limit": record["limit"],
            "essential": False}


def peak(data_dir, clock=""):
    """看一眼当前用了多少（只读，不改计数）。"""
    record = _fresh(_read(data_dir), clock)
    return {"used": record["used"], "limit": limit_of(data_dir),
            "deferred": len(record["deferred"])}


def take_deferred(data_dir, clock=""):
    """晚间的「今天还压了 N 条，一并说」——取走并清空，只说一次。"""
    record = _fresh(_read(data_dir), clock)
    items = [item for item in record["deferred"] if isinstance(item, dict)]
    if not items:
        return ""
    record["deferred"] = []
    _write(data_dir, record)
    lines = [str(item.get("text") or "").strip() for item in items[:3] if item.get("text")]
    head = "今天还压了 %d 条没打扰你，一并说：" % len(items)
    return head + "；".join(lines) + ("。" if lines else "")


def reset(data_dir):
    """回到干净状态（/api/reset 与测试用）。"""
    path = Path(data_dir) / FILE
    if path.exists():
        path.unlink()
