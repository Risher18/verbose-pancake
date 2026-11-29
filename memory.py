# -*- coding: utf-8 -*-
"""经验记忆池：把每次"用户说了什么 → 我们怎么规划 → 结果如何"记下来。

下次规划前，按关键词找最像的几条塞进上下文——这就是"长期自适应"里
最实在的一半：不重复踩同一个坑，也不重复问已经问过的事。

只存结构化的东西（请求、步骤、结果、有没有被拒），不存聊天原文。
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

LIMIT = 60


def load(path):
    path = Path(path)
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return []
    episodes = data.get("episodes") if isinstance(data, dict) else None
    return episodes if isinstance(episodes, list) else []


def save(path, episodes):
    Path(path).write_text(
        json.dumps({"episodes": episodes[-LIMIT:]}, ensure_ascii=False, indent=2) + "\n", "utf-8")


def record(path, request, steps, applied, summary, rejected=False):
    """记一条经验；steps 只要 kind/title，不存 payload（里面有用户隐私）。"""
    episodes = load(path)
    episodes.append({
        "at": datetime.now().isoformat(timespec="minutes"),
        "request": str(request or "")[:80],
        "steps": [{"kind": str(item.get("kind") or ""), "title": str(item.get("title") or "")[:40]}
                  for item in (steps or [])][:6],
        "applied": bool(applied),
        "rejected": bool(rejected),
        "summary": str(summary or "")[:120],
    })
    save(path, episodes)
    return episodes[-1]


def _tokens(text):
    text = str(text or "")
    out = set()
    for chunk in text.replace("，", " ").replace("。", " ").split():
        if chunk:
            out.add(chunk)
    for size in (2, 3):
        for index in range(len(text) - size + 1):
            out.add(text[index:index + size])
    return out


def recall(path, request, limit=2):
    """按字面重合找最像的旧经验；找不到就空。"""
    wanted = _tokens(request)
    if not wanted:
        return []
    scored = []
    for episode in load(path):
        tokens = _tokens(episode.get("request"))
        if not tokens:
            continue
        overlap = len(wanted & tokens)
        if overlap:
            scored.append((overlap, episode))
    scored.sort(key=lambda pair: -pair[0])
    return [episode for _score, episode in scored[:limit]]


def describe(episodes):
    """给模型/页面看的一行一句话。"""
    lines = []
    for episode in episodes:
        steps = "、".join(item.get("title") or item.get("kind") for item in episode.get("steps") or [])
        state = "已执行" if episode.get("applied") else ("你拒绝过" if episode.get("rejected") else "没执行")
        lines.append("「%s」→ %s（%s）" % (episode.get("request"), steps or "无步骤", state))
    return lines
