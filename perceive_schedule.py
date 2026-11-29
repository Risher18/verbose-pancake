# -*- coding: utf-8 -*-
"""压测：一份繁杂的综合通知 + 定位 → 让模型产出日程与推荐，再用规则验收。"""
import json
import re
import sys
import urllib.request
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

BASE = Path(".")

# 一份"繁杂"的学院综合通知：多条款、有先后依赖、夹着无关内容
NOTICE = """关于开展 2026-2027 学年第一学期学生综合素质测评及评奖评优工作的通知

各学院、全体本科生：
为做好本学期综合素质测评与评奖评优工作，现将有关事项通知如下。

一、综合测评
（一）学生自评：11 月 18 日 17:00 前，登录学工系统完成自评并提交。
（二）班级评议：11 月 19 日至 11 月 21 日，由班级评议小组组织。
（三）学院审核：11 月 22 日至 11 月 25 日。
注意：未在规定时间内完成自评的，本学期综测成绩按 0 分计，且不得参加本学年评奖评优。

二、奖学金评定
（一）国家奖学金：11 月 26 日 12:00 前提交申请材料至辅导员办公室，
      要求上一学年加权成绩专业排名前 10%，且无任何违纪记录。
（二）校级奖学金：11 月 28 日 17:00 前提交，要求综测排名前 30%。
（三）同一学年国家奖学金与校级奖学金不可兼得。

三、学科竞赛奖励申报
（一）2026 年 1 月 1 日至 11 月 30 日期间获奖的学生，可申报竞赛奖励。
（二）申报截止：12 月 3 日 17:00。
（三）需提交：获奖证书原件及复印件、参赛通知或秩序册。
（四）奖励标准见附件，其中国家级一等奖 3000 元，省级一等奖 1500 元。

四、其他事项
（一）本次测评结果将作为推免、评优、入党的主要依据。
（二）咨询电话：029-88166xxx，联系人：李老师。
（三）附件：1. 综测实施细则  2. 竞赛奖励标准

学生工作处
2026 年 11 月 14 日
"""

SYSTEM = """你是学生的行动参谋。你会看到：

1. 这个学生的定位（带状态的事实：有证据 / 自述 / 缺证据）
2. 一份校园文件（可能是多条款的综合通知）

任务：把这份文件拆成**这个学生真正要做的事**，排出先后，指出他缺什么。

输出严格 JSON，不要解释、不要 markdown：

{
  "items": [
    {
      "title": "要做的事，动词开头，一句话",
      "due": "YYYY-MM-DDTHH:MM 或 YYYY-MM-DD 或 null",
      "due_quote": "原文里证明这个时间的逐字片段；没有就空字符串",
      "why": "为什么轮到他做，引用定位里的具体条目",
      "gaps": [{"what": "他还差什么", "because": "定位里哪一条说明他差", "quote": "原文提出该要求的逐字原句"}],
      "order": 1
    }
  ],
  "skip": [{"item": "不用做的事", "reason": "为什么不用做"}],
  "summary": "两句话：这周他最重要的一件事是什么，为什么"
}

铁律：
- 每一条 due_quote / quote 必须是原文逐字子串。
- due 只能填原文出现过的时间，原文没写就填 null，绝不推测。
- 只列出**这个学生需要做的事**，不是复述文件目录。
- 文件里相互冲突的条款（如不可兼得）必须体现在 skip 或 order 里。
- 定位里没有的信息，不要假设他有。"""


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
            {"role": "user", "content": "这个学生的定位：\n%s\n\n这份文件：\n%s" % (positioning, notice)},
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
    with urllib.request.urlopen(req, timeout=180) as resp:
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
    entries = json.loads((BASE / "data" / "positioning.json").read_text("utf-8"))
    pos = condense(entries)
    print("文件字数:", len(NOTICE), "| 定位条数:", len(entries))
    print()

    raw = call(base, model, key, pos, NOTICE)
    obj = json.loads(re.sub(r"^```(json)?|```$", "", raw.strip(), flags=re.M).strip())

    print("摘要:", obj.get("summary", ""))
    print()
    print("=== 事项（按 order） ===")
    items = sorted(obj.get("items") or [], key=lambda x: x.get("order", 99))
    bad = 0
    for it in items:
        dq = (it.get("due_quote") or "").strip()
        okq = (not dq) or (dq in NOTICE)
        if not okq:
            bad += 1
        print("%d. %s" % (it.get("order", 0), it.get("title", "")))
        print("   截止:", it.get("due"), "| 引用:", dq[:28], "✓" if okq else "✗ 编造")
        print("   为什么是他:", (it.get("why") or "")[:80])
        for g in it.get("gaps") or []:
            q = (g.get("quote") or "").strip()
            ok = (not q) or (q in NOTICE)
            if not ok:
                bad += 1
            print("   缺:", g.get("what", "")[:44], "| 依据:", (g.get("because") or "")[:40],
                  "| 引文", "✓" if ok else "✗")
        print()

    if obj.get("skip"):
        print("=== 不用做 ===")
        for s in obj["skip"]:
            print("-", s.get("item", ""), "→", s.get("reason", ""))

    (BASE / "data" / "schedule.json").write_text(
        json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    print()
    print("已写入 data/schedule.json")
    print()
    print("引用验收:", "全部逐字对上" if bad == 0 else "有 %d 处对不上原文" % bad)


if __name__ == "__main__":
    main()
