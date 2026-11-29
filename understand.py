# -*- coding: utf-8 -*-
"""理解层：深解 Agent。

它回答的不是"这条通知说了什么"，而是"这件事在现实里怎么做成、以我现在的定位卡在哪"。

三条边界，和四条铁律一一对上：
1. 判定不许用模型：这里不产出 met/unmet/unknown，判条件仍归 engine.py。
2. 产物离线可开：模型只在构建期跑，产物落 data/understanding.json，页面内联。
3. 每条结论可回溯：卡片里的规则/案例/行动流/坑只能引用知识库条目 id 或通知原文，
   定位连系只能引用定位条目 id；引用校验不过的整条丢弃并计数。
4. 认不出就 unknown：检索不到就写"缺什么证据、从哪拿"，不拿常识补。

检索纪律照图1：先规则解析，再成功案例，再经验行动流；三类都没有才找类比
（共性行为 / 共性规则 / 共性挑战）。终止条件照图2：由模型每轮自己判断证据够不够，
不够就换角度，够了就停；最多 MAX_ROUNDS 轮，每轮留痕。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

import engine
import interview
import link
import llmconfig

BASE = Path(__file__).resolve().parent
KB_DIR = BASE / "data" / "kb" / "events"
OUT = BASE / "data" / "understanding.json"

MAX_ROUNDS = 8
KINDS = ("rule", "case", "flow", "challenge", "analog", "note")

# 六个问句：证据够不够，就是数这个覆盖度
SLOTS = [
    ("what", "这件事到底是什么、最后要交出去的是什么"),
    ("eligibility", "谁能做：硬门槛、资格、成绩要求"),
    ("materials", "要交哪些材料、每样从哪来"),
    ("sequence", "先做什么后做什么、谁等谁"),
    ("timing", "什么时候动手、哪个时间点最容易死人"),
    ("pitfalls", "最常见的失败长什么样、看到什么信号要警觉"),
]
SLOT_TEXT = dict(SLOTS)


# --------------------------------------------------------------------------
# 知识库
# --------------------------------------------------------------------------

def load_kb(strict=True):
    """读 data/kb/events/*.json；strict 时做结构校验，读不了直接報错。"""
    kb = {}
    for path in sorted(KB_DIR.glob("*.json")):
        data = json.loads(path.read_text("utf-8"))
        event = data.get("event") or path.stem
        data["_path"] = str(path)
        data["_entries"] = {entry["id"]: entry for entry in data.get("entries") or []}
        kb[event] = data
    if strict:
        check_kb(kb)
    return kb


def check_kb(kb, notices=None):
    """知识库自检：quote 逐字、covers 合法、id 唯一、requires 字段已登记。"""
    notices = notices or {}
    seen = set()
    errors = []
    for event, data in kb.items():
        for entry in data.get("entries") or []:
            entry_id = entry.get("id") or ""
            if not entry_id.startswith("kb-"):
                errors.append("%s：条目 id 必须以 kb- 开头（%r）" % (event, entry_id))
            if entry_id in seen:
                errors.append("%s：条目 id 重复 %s" % (event, entry_id))
            seen.add(entry_id)
            if entry.get("kind") not in KINDS:
                errors.append("%s/%s：kind 非法 %r" % (event, entry_id, entry.get("kind")))
            covers = entry.get("covers") or []
            bad = [slot for slot in covers if slot not in SLOT_TEXT]
            if bad:
                errors.append("%s/%s：covers 非法 %s" % (event, entry_id, bad))
            if entry.get("kind") == "rule":
                quote = entry.get("quote") or ""
                sources = [notices[notice_id]["raw"] for notice_id in data.get("notice_ids") or []
                           if notice_id in notices]
                if quote and sources and not any(quote in raw for raw in sources):
                    errors.append("%s/%s：quote 不是通知原文子串：%r" % (event, entry_id, quote))
            if entry.get("kind") == "flow" and not entry.get("steps"):
                errors.append("%s/%s：flow 缺 steps" % (event, entry_id))
    if errors:
        raise ValueError("知识库校验失败：\n  " + "\n  ".join(errors))
    return True


def kb_entries(kb, event):
    return (kb.get(event) or {}).get("entries") or []


def kb_index(kb):
    """id → 条目（跨事件，类比条目会从别的任务借过来）。"""
    index = {}
    for data in kb.values():
        for entry in data.get("entries") or []:
            index[entry.get("id")] = entry
    return index


# --------------------------------------------------------------------------
# 检索工具：本地确定性检索，模型只决定"查什么"
# --------------------------------------------------------------------------

def _tokens(text):
    text = re.sub(r"\s+", "", str(text))
    grams = {text[i:i + 2] for i in range(len(text) - 1)}
    grams.update(re.findall(r"[A-Za-z0-9]+", str(text)))
    return grams


def _entry_text(entry):
    parts = [entry.get("title", ""), entry.get("text", ""), entry.get("quote", "")]
    parts.extend(str(step.get("do", "")) for step in entry.get("steps") or [])
    parts.append(entry.get("signal", ""))
    parts.append(entry.get("avoid", ""))
    return "".join(parts)


def search(kb, event, query, kinds=None, limit=4):
    """在事件自己的条目里按字面重合度打分；只有显式查 analog 时才跨事件借。"""
    pool = list(kb_entries(kb, event))
    if kinds and "analog" in kinds:
        for other_event, data in kb.items():
            if other_event == event:
                continue
            pool.extend(entry for entry in data.get("entries") or [] if entry.get("kind") == "analog")
    query_tokens = _tokens(query)
    scored = []
    for entry in pool:
        if kinds and entry.get("kind") not in kinds:
            continue
        tokens = _tokens(_entry_text(entry))
        hit = len(query_tokens & tokens)
        if not hit:
            continue
        # 事件自己的条目优先，规则类优先
        weight = hit + (2 if entry.get("kind") == "rule" else 0)
        scored.append((weight, entry.get("id"), entry))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [entry for _, _, entry in scored[:limit]]


def coverage_of(selected_entries):
    covered = {}
    for slot, _ in SLOTS:
        covered[slot] = any(slot in (entry.get("covers") or []) for entry in selected_entries)
    return covered


# --------------------------------------------------------------------------
# 模型调用
# --------------------------------------------------------------------------

def call_model(messages, max_tokens=1600, timeout=120):
    base, model, key = llmconfig.load()
    url = base.rstrip("/")
    if not url.endswith("/chat/completions"):
        url += "/chat/completions"
    payload = {
        "model": model,
        "messages": messages,
        "temperature": 0,
        "max_tokens": max_tokens,
        "response_format": {"type": "json_object"},
    }
    request = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + key},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8"))
    except Exception as exc:
        raise interview.ModelUnavailable("模型调用失败：%s" % exc) from exc
    message = (data.get("choices") or [{}])[0].get("message") or {}
    content = message.get("content") or ""
    if not str(content).strip():
        content = message.get("reasoning_content") or ""
    if not str(content).strip():
        raise interview.ModelUnavailable("模型没有返回正文")
    return str(content), model


def _model_name():
    try:
        return llmconfig.load()[1]
    except Exception:
        return ""


def parse_step(content):
    text = str(content).strip()
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise interview.ModelUnavailable("检索步骤不是合法 JSON：%s" % str(content)[:200]) from exc
    if not isinstance(data, dict):
        raise interview.ModelUnavailable("检索步骤必须是 JSON 对象")
    return data


# --------------------------------------------------------------------------
# Prompt：这就是"内在 Agent 的设置"
# --------------------------------------------------------------------------

SYSTEM = """你是「先手」的深解 Agent，负责理解层。
你的活儿不是总结通知，是把一件校园事务搞到"今天就能动手"的深度：
它到底是什么、谁能做、要交什么、先做什么、什么时候做、最容易死在哪，
以及——以这个学生现有的定位，他此刻卡在哪一步。

【检索纪律】（必须遵守）
1. 顺序：先查详细规则解析（rule），再查成功案例（case），再查经验行动流（flow）。
   这三类一条都没有，才查类比（analog）：找同类任务的共性行为 / 共性规则 / 共性挑战，并说明为什么可类比。
2. 每轮只查一个角度，并在 question 里写明这一轮在补六个问句里的哪一个。
3. 每轮看完结果都要判断证据够不够：六个问句还有没答上的，就换角度继续查；六个都有答案了，立刻停。
4. 最多 %d 轮。别为了凑轮数硬查，也别一个角度重复查。
5. 查不到就写 unknown：说清"缺什么证据、从哪拿"。不要用常识补事实，不要编案例、数字、人名。
6. 如果他在这一类经历上明显是空白（定位里相关条目全是缺证据或只有自述），而你查不到他的直接案例，
   就用 analog 补一条同类任务：共性行为 / 共性规则 / 共性挑战，并写清为什么可以类比；
   即使有案例，这种时候也值得补——他要的不是"别人怎么做"，是"我没做过，能照着做什么"。
   analog 只在 rule / case / flow 都给不出他要的答案时才查；用它时在 thought 里说明为什么这类任务可类比。

【边界】
- 够不够格由规则层算，不归你管。你的 link 只说明"以他现在的定位，这一步能走到哪"。
- 卡片里的规则、案例、行动流、坑，只能引用检索返回过的条目 id。
- 说"他有 / 他缺"，只能引用定位条目 id。

【工具】kb_search(query, kinds)  kinds 取 rule / case / flow / challenge / analog
"""


def system_prompt():
    """每轮重新取一次上限，--max-rounds 才不会和 prompt 里写的轮数打架。"""
    return SYSTEM % MAX_ROUNDS

CARD_HINT = """【每轮只输出一个 JSON】
继续查：
{"thought":"为什么查这个角度","question":"what|eligibility|materials|sequence|timing|pitfalls","action":{"tool":"kb_search","query":"检索词","kinds":["rule"]}}
收工出卡：
{"thought":"证据为什么够了","final":{
  "what":"一句话（≤40字）说清这件事是什么、最后交出去的是什么",
  "rules":["kb-rule-id-1","kb-rule-id-2"],
  "cases":["kb-case-id"],
  "flow":"kb-flow-id",
  "pitfalls":["kb-chal-id"],
  "analog":null,
  "link":{"have":["p01"],"partial":["p08"],"missing":["p12"],
          "leverage":"这件事对目标值不值得做，一句话（≤40字）"},
  "judge":{"sufficient":true,"missing":[]}
}}
没有对应内容就用空数组 / null，不要编。
link 只列与这件事直接相关的定位条目，每类最多 4 条；跟这件事无关的成绩别往里塞。
通知里没写的时间点不要写进 what；自己定的时间线只放在 flow 里，并注明是自设的。
"""


def build_context(event, facts, entries):
    notice_texts = []
    for notice in event.get("notices") or []:
        notice_texts.append("【%s｜%s】\n%s" % (notice.get("id"), notice.get("source", ""), notice.get("text") or notice.get("raw")))
    conditions = [condition for condition in facts.get("conditions") or []
                  if condition.get("subject", "").startswith(event.get("key", ""))]
    cond_lines = []
    for condition in conditions:
        cond_lines.append("- %s：%s（判定：%s，%s）" % (
            condition.get("rule_id"), condition.get("text") or condition.get("subject"),
            condition.get("verdict"), condition.get("reason") or condition.get("missing_field") or ""))
    pos_lines = []
    for entry in entries:
        pos_lines.append("- %s [%s|%s] %s" % (
            entry.get("id"), entry.get("dim"), entry.get("status"), entry.get("claim")))
    return (
        "【任务】%s（事件 %s）\n截止：%s（%s）\n\n【通知原文】\n%s\n\n【规则层已抽出的条件】\n%s\n\n【这个学生的定位】\n%s\n\n%s"
        % (
            event.get("name"), event.get("key"),
            event.get("deadline_display") or "无硬截止",
            event.get("precision"),
            "\n".join(notice_texts) or "（无原文）",
            "\n".join(cond_lines) or "（无登记条件）",
            "\n".join(pos_lines),
            CARD_HINT,
        )
    )


def observation_text(round_index, query, hits, covered, used):
    lines = ["【第 %d 轮结果】query=%r，命中 %d 条" % (round_index, query, len(hits))]
    for entry in hits:
        body = entry.get("text") or entry.get("quote") or ""
        if entry.get("kind") == "flow":
            body = "；".join("%s%s" % (step.get("when", ""), step.get("do", "")) for step in entry.get("steps") or [])
        lines.append("- [%s] %s｜%s\n  %s\n  covers=%s" % (
            entry.get("kind"), entry.get("id"), entry.get("title", ""),
            body[:220], ",".join(entry.get("covers") or [])))
    if not hits:
        lines.append("- 没有命中。换个词，或者按 rule → case → flow → analog 的顺序降级。")
    missing = [slot for slot, _ in SLOTS if not covered.get(slot)]
    lines.append("\n【覆盖度】%d/6；还缺：%s" % (
        6 - len(missing), "、".join("%s（%s）" % (slot, SLOT_TEXT[slot]) for slot in missing) or "无"))
    lines.append("【已用轮次】%d/%d" % (used, MAX_ROUNDS))
    lines.append("【现在】还缺就继续查；都答上了就出卡。只输出一个 JSON。")
    return "\n".join(lines)


# --------------------------------------------------------------------------
# 组装与校验
# --------------------------------------------------------------------------

def _ids(value):
    out = []
    for item in value or []:
        if isinstance(item, str):
            out.append(item)
        elif isinstance(item, dict):
            out.append(item.get("kb") or item.get("id"))
    return [item for item in out if item]


def _safe_text(text, limit=160):
    text = str(text or "").strip()
    text = re.sub(r"\s+", " ", text)
    return text[:limit]


def _no_new_dates(text, sources):
    compact = re.sub(r"\s+", "", str(text))
    src = re.sub(r"\s+", "", str(sources))
    for token in re.findall(r"\d{4}-\d{1,2}-\d{1,2}|\d{1,2}月\d{1,2}[日号]", compact):
        if token not in src:
            return False
    return True


def assemble(event, kb, decision, entries, rejected):
    """把模型的选择落成卡片：正文一律来自知识库，模型只做选择与短评。"""
    data = kb.get(event["key"]) or {}
    by_id = kb_index(kb)
    notices_text = "".join(notice.get("text") or notice.get("raw") or "" for notice in event.get("notices") or [])

    # 模型偶尔把规则 id 塞进 pitfalls 数组：按条目真实类型归位，只有查不到的 id 才算拒收。
    # 这样"拒收"只表示"引用了不存在的东西"，不表示"格式没对齐"。
    wanted = (_ids(decision.get("rules")) + _ids(decision.get("cases"))
              + _ids([decision.get("flow")]) + _ids(decision.get("pitfalls"))
              + _ids([decision.get("analog")]))
    buckets = {kind: [] for kind in KINDS}
    for entry_id in wanted:
        entry = by_id.get(entry_id)
        if entry is None:
            rejected.append(("kb", entry_id))
            continue
        kind = entry.get("kind")
        if kind in buckets and entry not in buckets[kind]:
            buckets[kind].append(entry)
    rules = buckets["rule"][:3]
    cases = buckets["case"][:1]
    flows = buckets["flow"][:1]
    pitfalls = buckets["challenge"][:2]
    analogs = buckets["analog"][:1]

    what = _safe_text(decision.get("what"), 90)
    if not what:
        what = (cases[0].get("title") if cases else (rules[0].get("title") if rules else event.get("name", "")))
    if not _no_new_dates(what, notices_text):
        rejected.append(("what", what))
        what = event.get("name", "")

    link_input = decision.get("link") or {}
    fields, suggested = link.assess_event(data.get("requires") or [], entries)
    field_ids = {brief["id"] for item in fields for brief in item.get("entries") or []}
    have, partial, missing = [], [], []
    for bucket, key in ((have, "have"), (partial, "partial"), (missing, "missing")):
        picked = []
        for entry_id in link_input.get(key) or []:
            entry = next((item for item in entries if item.get("id") == entry_id), None)
            if entry is None:
                rejected.append(("pos", entry_id))
                continue
            picked.append({"id": entry.get("id"), "claim": entry.get("claim", ""),
                           "status": entry.get("status"), "dim": entry.get("dim")})
        picked.sort(key=lambda item: item["id"] not in field_ids)
        bucket.extend(picked[:4])
    leverage = _safe_text(link_input.get("leverage"), 70)
    if leverage and not _no_new_dates(leverage, notices_text):
        rejected.append(("leverage", leverage))
        leverage = ""

    selected = rules + cases + flows + pitfalls + analogs
    covered = coverage_of(selected)
    judge = decision.get("judge") or {}
    missing_slots = [slot for slot, _ in SLOTS if not covered.get(slot)]

    sources = []
    for entry in selected:
        sources.append({"kind": "kb", "id": entry.get("id"), "title": entry.get("title", "")})
    for notice in event.get("notices") or []:
        sources.append({"kind": "notice", "id": notice.get("id"), "title": notice.get("source", "")})
    for item in have + partial + missing:
        sources.append({"kind": "pos", "id": item["id"], "title": item["claim"]})

    return {
        "key": event.get("key"),
        "name": event.get("name"),
        "deadline": event.get("deadline_display") or "无硬截止",
        "what": what,
        "rules": [_rule_view(entry) for entry in rules],
        "cases": [_case_view(entry) for entry in cases],
        "flow": _flow_view(flows[0]) if flows else None,
        "pitfalls": [_pitfall_view(entry) for entry in pitfalls],
        "analog": _analog_view(analogs[0]) if analogs else None,
        "link": {
            "fields": fields,
            "suggested": suggested,
            "have": have,
            "partial": partial,
            "missing": missing,
            "leverage": leverage,
        },
        "coverage": covered,
        "missing_slots": missing_slots,
        "status": "sufficient" if not missing_slots else "partial",
        "judge": {"sufficient": bool(judge.get("sufficient")), "missing": judge.get("missing") or []},
        "sources": sources,
    }


def _rule_view(entry):
    return {"id": entry.get("id"), "title": entry.get("title", ""), "quote": entry.get("quote", ""),
            "text": entry.get("text", ""), "check": entry.get("check", ""), "edge": entry.get("edge", "")}


def _case_view(entry):
    return {"id": entry.get("id"), "title": entry.get("title", ""), "text": entry.get("text", ""),
            "evidence_level": entry.get("evidence_level", "")}


def _flow_view(entry):
    return {"id": entry.get("id"), "title": entry.get("title", ""),
            "steps": [{"when": step.get("when", ""), "do": step.get("do", ""),
                       "artifact": step.get("artifact", "")} for step in entry.get("steps") or []]}


def _pitfall_view(entry):
    return {"id": entry.get("id"), "title": entry.get("title", ""), "text": entry.get("text", ""),
            "signal": entry.get("signal", ""), "avoid": entry.get("avoid", "")}


def _analog_view(entry):
    return {"id": entry.get("id"), "title": entry.get("title", ""), "bridge_from": entry.get("bridge_from", ""),
            "why": entry.get("why", ""), "behavior": entry.get("behavior") or [],
            "rule": entry.get("rule") or [], "challenge": entry.get("challenge") or []}


# --------------------------------------------------------------------------
# 两种驱动：模型 / 离线
# --------------------------------------------------------------------------

def run_llm(event, facts, entries, kb, verbose=True):
    context = build_context(event, facts, entries)
    by_id = kb_index(kb)
    messages = [{"role": "system", "content": system_prompt()},
                {"role": "user", "content": context}]
    seen = set()
    rounds = []
    rejected = []
    decision = None
    nudges = 0
    model_name = ""

    for index in range(1, MAX_ROUNDS + 1):
        step = None
        last_error = None
        for _attempt in range(2):
            content, model_name = call_model(messages, max_tokens=1600)
            try:
                step = parse_step(content)
                break
            except interview.ModelUnavailable as exc:
                last_error = exc
                messages.append({"role": "user", "content": "上一轮输出不是合法 JSON，重来一次：只输出一个 JSON 对象。"})
        if step is None:
            raise last_error or interview.ModelUnavailable("检索步骤解析失败")

        if "final" in step:
            covered = coverage_of([entry for entry_id in _all_ids(step["final"])
                                   for entry in [by_id.get(entry_id)] if entry])
            answerable = sum(covered.values())
            thin = _missing_kinds(step["final"], kb, event)
            if (answerable >= 5 and not thin) or index >= MAX_ROUNDS or nudges >= 3:
                decision = step["final"]
                rounds.append({"n": index, "thought": _safe_text(step.get("thought"), 120),
                               "final": True, "coverage": covered})
                break
            nudges += 1
            missing = [slot for slot, _ in SLOTS if not covered.get(slot)]
            reason = []
            if missing:
                reason.append("六个问句里 %s 还没有答案" % "、".join(missing))
            if thin:
                reason.append("这张卡还没查 %s 这一类" % "、".join(thin))
            messages.append({"role": "user", "content":
                             "现在还不能收工：%s，先继续查（查不到也要说清缺什么）。只输出一个 JSON。"
                             % "；".join(reason)})
            continue

        action = step.get("action") or {}
        query = str(action.get("query") or "").strip()
        kinds = [kind for kind in (action.get("kinds") or []) if kind in KINDS] or None
        if not query:
            messages.append({"role": "user", "content": "action.query 不能为空。只输出一个 JSON。"})
            continue
        hits = search(kb, event["key"], query, kinds=kinds)
        hits = [entry for entry in hits if entry.get("id") not in seen]
        for entry in hits:
            seen.add(entry.get("id"))
        covered = coverage_of([by_id[entry_id] for entry_id in seen if entry_id in by_id])
        rounds.append({"n": index, "thought": _safe_text(step.get("thought"), 120),
                       "question": step.get("question"), "query": query,
                       "kinds": kinds or [], "hits": [entry.get("id") for entry in hits],
                       "coverage": covered})
        if verbose:
            print("    r%d %-9s %-28s hits=%d %d/6" % (
                index, step.get("question") or "-", query[:26], len(hits), sum(covered.values())))
        messages.append({"role": "assistant", "content": json.dumps(step, ensure_ascii=False)})
        messages.append({"role": "user", "content": observation_text(index, query, hits, covered, index)})

    if decision is None:
        decision = offline_decision(event, kb, entries)
        rounds.append({"n": len(rounds) + 1, "final": True, "fallback": "offline"})

    # 收工了但某几类还没选：用同一套检索补一次，并如实记进轨迹（不假装是模型查的）
    for kind in _missing_kinds(decision, kb, event):
        terms = {"case": "成功案例 怎么做成", "flow": "流程 步骤 先后顺序",
                 "challenge": "常见错误 踩坑 失败"}.get(kind, kind)
        hits = search(kb, event["key"], "%s %s" % (event.get("name"), terms), kinds=[kind])
        for entry in hits:
            seen.add(entry.get("id"))
        rounds.append({"n": len(rounds) + 1, "auto": True, "question": None,
                       "kinds": [kind], "query": terms, "hits": [entry.get("id") for entry in hits],
                       "coverage": coverage_of([by_id[i] for i in seen if i in by_id])})
        if verbose and hits:
            print("    auto  %-9s 补搜 %-24s hits=%d" % (kind, terms, len(hits)))

    decision = _backfill(decision, seen, by_id)
    card = assemble(event, kb, decision, entries, rejected)
    card["driver"] = {"kind": "llm", "model": model_name, "rounds": len(rounds)}
    card["rounds"] = rounds
    card["rejected"] = len(rejected)
    card["rejected_items"] = [{"kind": kind, "id": item_id} for kind, item_id in rejected]
    return card


def _missing_kinds(decision, kb, event):
    """知识库里有的类别，卡片却没选：说明这个角度还没查，不能算收工。

    按条目的真实类型算，不信模型把 id 塞进哪个数组（它经常放错）。
    """
    data = kb.get(event.get("key")) or {}
    available = {entry.get("kind") for entry in data.get("entries") or []}
    by_id = {entry.get("id"): entry for entry in data.get("entries") or []}
    chosen = {by_id[entry_id].get("kind") for entry_id in _all_ids(decision) if entry_id in by_id}
    return [kind for kind in ("case", "flow", "challenge")
            if kind in available and kind not in chosen]


def _backfill(decision, seen, by_id):
    """模型漏选的类别，用它本轮真的检索到过的条目补上——只补检索过的，不凭空加。"""
    for key, kind in (("cases", "case"), ("pitfalls", "challenge")):
        if decision.get(key):
            continue
        found = [by_id[entry_id] for entry_id in seen
                 if entry_id in by_id and by_id[entry_id].get("kind") == kind]
        if found:
            decision[key] = [found[0].get("id")]
    if not decision.get("flow"):
        found = [by_id[entry_id] for entry_id in seen
                 if entry_id in by_id and by_id[entry_id].get("kind") == "flow"]
        if found:
            decision["flow"] = found[0].get("id")
    return decision


def _all_ids(decision):
    ids = _ids(decision.get("rules")) + _ids(decision.get("cases")) + _ids(decision.get("pitfalls"))
    if decision.get("flow"):
        ids.append(decision["flow"] if isinstance(decision["flow"], str) else decision["flow"].get("kb"))
    if decision.get("analog"):
        ids.append(decision["analog"] if isinstance(decision["analog"], str) else decision["analog"].get("kb"))
    return [item for item in ids if item]


def offline_decision(event, kb, entries):
    """离线检索驱动：同样的角度顺序，确定性执行；不调模型。"""
    data = kb.get(event["key"]) or {}
    by_kind = {}
    for entry in data.get("entries") or []:
        by_kind.setdefault(entry.get("kind"), []).append(entry)
    rules = by_kind.get("rule", [])[:2]
    cases = by_kind.get("case", [])[:1]
    flows = by_kind.get("flow", [])[:1]
    pitfalls = by_kind.get("challenge", [])[:1]
    analogs = by_kind.get("analog", [])[:1]
    if not (cases or flows):
        analogs = analogs or _borrow_analog(kb, event["key"])
    used = len(rules) + len(cases) + len(flows) + len(pitfalls)
    return {
        "what": cases[0].get("title") if cases else (rules[0].get("title") if rules else event.get("name")),
        "rules": [entry.get("id") for entry in rules],
        "cases": [entry.get("id") for entry in cases],
        "flow": flows[0].get("id") if flows else None,
        "pitfalls": [entry.get("id") for entry in pitfalls],
        "analog": analogs[0].get("id") if analogs else None,
        "link": {"have": [], "partial": [], "missing": [],
                 "leverage": "离线模式不出取舍结论，接上模型再生成"},
        "judge": {"sufficient": used > 0, "missing": []},
    }


def _borrow_analog(kb, event_key):
    for other_event, data in kb.items():
        if other_event == event_key:
            continue
        for entry in data.get("entries") or []:
            if entry.get("kind") == "analog":
                return [entry]
    return []


def offline_rounds(event, kb):
    """给离线卡片补一条可展示的检索轨迹：按 rule → case → flow → challenge 走一遍。"""
    data = kb.get(event["key"]) or {}
    rounds = []
    for index, kind in enumerate(("rule", "case", "flow", "challenge"), start=1):
        entries = [entry for entry in data.get("entries") or [] if entry.get("kind") == kind]
        if not entries:
            continue
        rounds.append({"n": index, "question": None, "query": "%s（%s）" % (event.get("name"), kind),
                       "kinds": [kind], "hits": [entry.get("id") for entry in entries[:2]],
                       "coverage": coverage_of(entries[:2])})
    return rounds


# --------------------------------------------------------------------------
# 矩阵：哪条定位撬动最多任务
# --------------------------------------------------------------------------

def build_matrix(tasks, entries, kb):
    events = [task["key"] for task in tasks]
    cells = {}
    suggested = []
    course_events = {}
    for task in tasks:
        data = kb.get(task["key"]) or {}
        for spec in data.get("requires") or []:
            item = link.assess(spec, entries)
            briefs = item.get("entries") or []
            # 六门课共同支撑"无挂科"这一条，摊成六行只会把矩阵淹没，聚合成一行
            if spec.get("field") == "no_fail" and briefs:
                course_events[task["key"]] = {
                    "label": item["label"], "status": item["status"], "now": item["now"],
                    "entries": [brief["id"] for brief in briefs],
                }
                briefs = []
            for brief in briefs:
                cells.setdefault(brief["id"], {})[task["key"]] = {
                    "role": "门槛", "label": item["label"], "status": item["status"], "now": item["now"]}
            if item["status"] == "absent" and item.get("field"):
                suggestion = link.suggest_for(spec)
                if suggestion:
                    suggested.append(dict(suggestion, field=spec.get("field"), event=task["key"]))
    touched = {}
    for entry_id, mapping in cells.items():
        touched[entry_id] = len(mapping)
    ordered = sorted(cells, key=lambda entry_id: (-touched[entry_id], entry_id))
    seen_claims = {str(entry.get("claim", "")) for entry in entries}
    unique_suggested = []
    for item in suggested:
        if item["claim"] in seen_claims:
            continue
        seen_claims.add(item["claim"])
        unique_suggested.append(item)
    return {
        "entries": ordered,
        "events": events,
        "cells": cells,
        "leverage": [{"id": entry_id, "events": touched[entry_id]} for entry_id in ordered],
        "suggested": unique_suggested,
        "courses": {
            "entries": sorted({entry_id for item in course_events.values() for entry_id in item["entries"]}),
            "events": course_events,
        },
    }


# --------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------

def run(event_keys=None, offline=False, max_rounds=None, verbose=True):
    global MAX_ROUNDS
    if max_rounds:
        MAX_ROUNDS = max_rounds
    notices = json.loads((BASE / "data" / "raw" / "notices.json").read_text("utf-8"))
    entries = json.loads((BASE / "data" / "positioning.json").read_text("utf-8"))
    rules = json.loads((BASE / "data" / "rules.json").read_text("utf-8"))
    kb = load_kb(strict=False)
    notice_by_id = {notice["id"]: notice for notice in notices}
    check_kb(kb, notice_by_id)

    clock = datetime(2026, 11, 14, 14, 30)
    facts = engine.run(notices, entries, rules, clock)

    targets = [event for event in facts["events"] if not event_keys or event["key"] in event_keys]
    if not targets:
        raise SystemExit("没有匹配的事件：%s" % event_keys)

    use_llm = (not offline) and llmconfig.available()
    tasks = []
    started = time.time()
    for event in targets:
        if verbose:
            print("  · %s（%s）" % (event["name"], event["key"]))
        if use_llm:
            try:
                card = run_llm(event, facts, entries, kb, verbose=verbose)
            except interview.ModelUnavailable as exc:
                if verbose:
                    print("    ! 模型不可用（%s），退回离线检索" % exc)
                card = _offline_card(event, facts, entries, kb)
        else:
            card = _offline_card(event, facts, entries, kb)
        tasks.append(card)

    stats = {
        "tasks": len(tasks),
        "rounds": sum(len(task.get("rounds") or []) for task in tasks),
        "citations": sum(len(task.get("sources") or []) for task in tasks),
        "rejected": sum(task.get("rejected", 0) for task in tasks),
        "sufficient": sum(1 for task in tasks if task.get("status") == "sufficient"),
        "partial": sum(1 for task in tasks if task.get("status") == "partial"),
        "elapsed_s": round(time.time() - started, 1),
    }
    result = {
        "generated_at": clock.strftime("%Y-%m-%dT%H:%M"),
        "driver": {"kind": "llm" if use_llm else "offline",
                   "model": _model_name() if use_llm else "",
                   "mode": "online" if use_llm else "offline"},
        "max_rounds": MAX_ROUNDS,
        "stats": stats,
        "tasks": {task["key"]: task for task in tasks},
        "matrix": build_matrix(tasks, entries, kb),
    }
    return result


def _offline_card(event, facts, entries, kb):
    decision = offline_decision(event, kb, entries)
    rejected = []
    card = assemble(event, kb, decision, entries, rejected)
    card["driver"] = {"kind": "offline", "model": "", "rounds": len(offline_rounds(event, kb))}
    card["rounds"] = offline_rounds(event, kb)
    card["rejected"] = 0
    return card


def main(argv=None):
    parser = argparse.ArgumentParser(description="深解 Agent：搜信息 → 理解任务 → 连定位")
    parser.add_argument("--event", action="append", help="只跑指定事件，可重复")
    parser.add_argument("--offline", action="store_true", help="强制离线检索驱动，不调模型")
    parser.add_argument("--max-rounds", type=int, default=None)
    parser.add_argument("--check-kb", action="store_true", help="只校验知识库")
    parser.add_argument("--out", default=str(OUT))
    args = parser.parse_args(argv)

    if args.check_kb:
        notices = json.loads((BASE / "data" / "raw" / "notices.json").read_text("utf-8"))
        check_kb(load_kb(strict=False), {notice["id"]: notice for notice in notices})
        print("知识库校验通过")
        return 0

    data = run(event_keys=args.event, offline=args.offline, max_rounds=args.max_rounds)
    target = Path(args.out)
    target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    stats = data["stats"]
    print("\n写入 %s" % target)
    print("驱动 %s｜任务 %d｜检索 %d 轮｜引用 %d 条｜拒收 %d｜证据充分 %d / 部分 %d｜%.1fs" % (
        data["driver"]["kind"], stats["tasks"], stats["rounds"], stats["citations"],
        stats["rejected"], stats["sufficient"], stats["partial"], stats["elapsed_s"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
