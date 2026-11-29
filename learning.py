# -*- coding: utf-8 -*-
"""学习闭环：答不上来的问题记成缺口，补一句就进知识库，下次同类问题能答。

这里的"学习"不是调模型，是把用户的补充写成一条带来源的知识库条目：
  · 缺口可查（它现在还不会什么）
  · 补充可审（用户写了什么、什么时候写的）
  · 学习可验证（同一个问题，补之前说不知道，补之后有依据）
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

GAPS_LIMIT = 30


def load_gaps(path):
    path = Path(path)
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return []
    gaps = data.get("gaps") if isinstance(data, dict) else None
    return gaps if isinstance(gaps, list) else []


def save_gaps(path, gaps):
    Path(path).write_text(
        json.dumps({"gaps": gaps[-GAPS_LIMIT:]}, ensure_ascii=False, indent=2) + "\n", "utf-8")


def add_gap(path, question, event=""):
    """记一条"还不会"；同一个问题不重复记。"""
    gaps = load_gaps(path)
    question = str(question or "").strip()[:120]
    if not question:
        return None
    for item in gaps:
        if item.get("question") == question and not item.get("learned"):
            item["times"] = int(item.get("times", 1)) + 1
            save_gaps(path, gaps)
            return item
    gap = {
        "question": question,
        "event": str(event or "")[:20],
        "times": 1,
        "asked_at": datetime.now().isoformat(timespec="minutes"),
        "learned": False,
    }
    gaps.append(gap)
    save_gaps(path, gaps)
    return gap


def resolve_gap(path, question):
    gaps = load_gaps(path)
    for item in gaps:
        if item.get("question") == str(question or "").strip()[:120]:
            item["learned"] = True
    save_gaps(path, gaps)


def next_note_id(entries, event):
    count = 1
    while any(item.get("id") == "kb-%s-note-%02d" % (event, count) for item in entries):
        count += 1
    return "kb-%s-note-%02d" % (event, count)


def learn(kb_dir, event, question, answer):
    """把用户的一句话写成知识库条目（kind=note），返回写入的条目。"""
    kb_dir = Path(kb_dir)
    event = str(event or "").strip()
    answer = str(answer or "").strip()
    question = str(question or "").strip()
    if not event or not answer:
        raise ValueError("要选一个任务，并把答案写一句")
    path = kb_dir / ("%s.json" % event)
    if not path.exists():
        if event != "other":
            raise ValueError("知识库里没有这个任务：%s" % event)
        # 用户补充的是现有任务之外的事：单独建一个"其他"文件，检索也会扫到它
        data = {"event": "other", "name": "其他（用户补充）", "notice_ids": [],
                "provenance": "用户在页面补的，不是学校文件", "entries": []}
    else:
        data = json.loads(path.read_text("utf-8"))
    entries = data.setdefault("entries", [])
    entry = {
        "id": next_note_id(entries, event),
        "kind": "note",
        "covers": ["what", "materials"],
        "title": (question or "用户补充")[:24],
        "text": answer[:300],
        "source": "用户补充 · %s" % datetime.now().strftime("%Y-%m-%d"),
        # 审计：谁教的、什么时候、被引用过几次
        "learned_at": datetime.now().isoformat(timespec="minutes"),
        "taught_by": "user",
        "refs": 0,
    }
    entries.append(entry)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf-8")
    # kb_dir 是 data/kb/events，gaps 与 kb 同级放在 data/ 下
    resolve_gap(Path(kb_dir).parent.parent / "gaps.json", question)
    return entry


def list_notes(kb_dir):
    """它学会的：所有 kind=note 的条目，带来源、时间、被引用次数。"""
    out = []
    for path in sorted(Path(kb_dir).glob("*.json")):
        try:
            data = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            continue
        for entry in data.get("entries") or []:
            if entry.get("kind") != "note":
                continue
            out.append({
                "event": data.get("event") or path.stem,
                "id": entry.get("id"),
                "title": entry.get("title") or "",
                "text": entry.get("text") or "",
                "learned_at": entry.get("learned_at") or "",
                "refs": int(entry.get("refs") or 0),
                "source": entry.get("source") or "",
            })
    out.sort(key=lambda item: item.get("learned_at") or "", reverse=True)
    return out


def bump_refs(kb_dir, ids):
    """回答里真的用到了这些 note，就把引用次数 +1（审计用）。"""
    wanted = set(item for item in (ids or []) if item)
    if not wanted:
        return 0
    touched = 0
    for path in Path(kb_dir).glob("*.json"):
        try:
            data = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            continue
        changed = False
        for entry in data.get("entries") or []:
            if entry.get("kind") == "note" and entry.get("id") in wanted:
                entry["refs"] = int(entry.get("refs") or 0) + 1
                changed = True
                touched += 1
        if changed:
            path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf-8")
    return touched


def describe(gaps):
    """页面用：还不会的（没学会的）挑前几条。"""
    return [item for item in gaps if not item.get("learned")][-5:]
