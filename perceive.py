# -*- coding: utf-8 -*-
"""构建期感知：模型结合定位，判断每条通知对这个学生意味着什么。

产物写进 data/perception.json，构建时内联进页面。
静态页不联网，但里面每一句判断都是模型结合定位算出来的。
"""
import json
import re
import sys
import urllib.request
from pathlib import Path

import engine

sys.stdout.reconfigure(encoding="utf-8")

BASE = Path(".")
OUT = BASE / "data" / "perception.json"

SYSTEM = """你是学生的行动参谋。你会看到两样东西：

1. 这个学生的定位（一组带状态的事实：有证据 / 自述 / 缺证据）
2. 一条校园通知原文

判断这条通知**对这个人**意味着什么。输出严格 JSON，不要解释、不要 markdown：

{
  "relevant": true/false,
  "why": "一句话，必须引用定位里的具体条目说明为什么相关/不相关",
  "gaps": [{"what": "差什么，一句话", "because": "定位里哪一条说明他差这个", "quote": "通知原文里提出该要求的逐字原句"}],
  "confidence": 0.0-1.0
}

铁律：
- quote 必须是通知原文的逐字子串。
- because 必须引用定位里的真实条目内容。
- 只说他差什么，不替他决定该不该做。
- 拿不准就写空数组，不猜。"""


def load_config():
    """统一走 llmconfig：环境变量 → config.local.json，找不到会给出配法。"""
    import llmconfig
    return llmconfig.load()


def condense(entries):
    lines = []
    for e in entries:
        claim = e.get("claim") or e.get("field") or ""
        status = {"evidenced": "有证据", "self_reported": "自述", "missing": "缺证据"}.get(e["status"], e["status"])
        lines.append("- [%s] %s（%s）" % (e.get("dim", ""), claim, status))
    return "\n".join(lines)


def call(base, model, key, positioning, notice):
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": "这个学生的定位：\n%s\n\n这条通知：\n%s" % (positioning, notice)},
        ],
        "temperature": 0,
        "max_tokens": 4000,
        "response_format": {"type": "json_object"},
    }
    req = urllib.request.Request(
        base.rstrip("/") + "/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + key},
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    msg = data["choices"][0]["message"]
    content = msg.get("content") or ""
    if not content.strip():
        # 推理模型会把 max_tokens 全花在 reasoning 上，content 就是空的。
        # 这里退回 reasoning_content 并把原因说出来，而不是静默返回空串。
        content = msg.get("reasoning_content") or ""
        if content.strip():
            sys.stderr.write(
                "[提示] 该模型只返回了 reasoning_content，content 为空。"
                "换 deepseek-chat 更稳。\n")
    return content


def main():
    base, model, key = load_config()
    notices = json.loads((BASE / "data" / "raw" / "notices.json").read_text("utf-8"))
    entries = json.loads((BASE / "data" / "positioning.json").read_text("utf-8"))
    rules = json.loads((BASE / "data" / "rules.json").read_text("utf-8"))
    from datetime import datetime
    facts = engine.run(notices, entries, rules, datetime(2026, 11, 14, 14, 30))

    pos = condense(entries)
    raw_by_id = {n["id"]: n for n in notices}
    result = {}
    rejected = 0

    for event in facts["events"]:
        notice = event["notices"][0]
        text = notice.get("raw", "")
        try:
            raw = call(base, model, key, pos, text)
            obj = json.loads(re.sub(r"^```(json)?|```$", "", raw.strip(), flags=re.M).strip())
        except Exception as exc:
            print("  跳过", event["key"], type(exc).__name__)
            continue

        # 验收：引用必须是原文子串，否则整条丢掉
        clean = []
        for gap in obj.get("gaps") or []:
            quote = (gap.get("quote") or "").strip()
            if quote and quote not in text:
                rejected += 1
                continue
            clean.append(gap)
        if obj.get("confidence", 1) < 0.3:
            rejected += 1
            continue

        result[event["key"]] = {
            "relevant": bool(obj.get("relevant")),
            "why": obj.get("why") or "",
            "gaps": clean,
            "confidence": obj.get("confidence", 0),
            "notice_id": notice["id"],
        }
        print("  ok  %-14s relevant=%-5s gaps=%d" % (event["key"], obj.get("relevant"), len(clean)))

    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n写入", OUT, "| 事件", len(result), "| 拒收", rejected)


if __name__ == "__main__":
    main()
