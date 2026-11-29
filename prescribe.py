"""处方层：调模型，把事实与缺口翻译成"现在该动哪一手"，必须带引用。"""

import json
from datetime import datetime
from pathlib import Path

import engine
import interview

PROMPT = """你是学生行动规划助手。根据给定的事实产物，输出 1–8 条处方。
只输出 JSON：{"prescriptions":[{"project":"...","action":"...","target":"apply:xxx","refs":["R-COND-006"],"reason":"..."}]}
规则：
1. target 必须来自给定 actions 的 id，不许新造。
2. refs 必须来自给定 rules 的规则编号或 conditions 的 rule_id，不许编造。
3. 只做取舍与措辞，不许新增事实、依赖或状态。
4. 动作要具体、能在今天或本周勾掉，不写空话。
"""


def generate(facts, rules):
    context = {
        "today": facts.get("sentence"),
        "actions": [
            {
                "id": action["id"],
                "name": action["name"],
                "lane": action["lane"],
                "due": action["due"],
                "blocked_by": action["blocked_by"],
            }
            for action in facts["actions"]
        ],
        "conditions": [
            {
                "subject": condition["subject"],
                "verdict": condition["verdict"],
                "rule_id": condition["rule_id"],
                "missing_field": condition["missing_field"],
            }
            for condition in facts["conditions"]
        ],
        "events": [
            {
                "key": event["key"],
                "name": event["name"],
                "deadline": event["deadline"],
                "feasible": event["feasible"],
            }
            for event in facts["events"]
        ],
    }
    content = interview.chat_json(
        [
            {"role": "system", "content": PROMPT},
            {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
        ],
        max_tokens=4000,
    )
    parsed = parse(content)
    items = validate(parsed, facts, rules)
    return {
        "prescriptions": items,
        "rejected": max(0, len(parsed) - len(items)),
        "generated_at": facts.get("clock"),
    }


def parse(content):
    text = str(content).strip()
    text = text.removeprefix("```json").removeprefix("```").strip()
    if text.endswith("```"):
        text = text[:-3].strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise interview.ModelUnavailable("处方输出不是合法 JSON") from exc
    if isinstance(data, dict):
        data = data.get("prescriptions", [])
    if not isinstance(data, list):
        raise interview.ModelUnavailable("处方输出缺少 prescriptions 数组")
    return [item for item in data if isinstance(item, dict)]


def validate(items, facts, rules):
    """引用校验：目标动作和规则编号都必须在事实产物里真实存在。"""
    action_ids = {action["id"] for action in facts["actions"]}
    rule_ids = set((rules.get("rules") or {}).keys())
    result = []
    for item in items:
        target = item.get("target") or item.get("target_action")
        if target not in action_ids:
            continue
        refs = [
            ref for ref in (item.get("refs") or item.get("references") or [])
            if isinstance(ref, str) and ref in rule_ids
        ]
        if not refs:
            continue
        result.append({
            "project": str(item.get("project") or ""),
            "action": str(item.get("action") or item.get("name") or "").strip(),
            "target": target,
            "refs": refs,
            "reason": str(item.get("reason") or "").strip(),
        })
        if len(result) >= 8:
            break
    return result

def main():
    """构建时生成：python3 prescribe.py，然后 python3 build.py。"""
    base = Path(__file__).resolve().parent
    rules = json.loads((base / "data" / "rules.json").read_text("utf-8"))
    notices = json.loads((base / "data" / "raw" / "notices.json").read_text("utf-8"))
    entries = json.loads((base / "data" / "positioning.json").read_text("utf-8"))
    clock = datetime(2026, 11, 14, 14, 30)
    facts = engine.run(notices, entries, rules, clock)
    try:
        data = generate(facts, rules)
    except interview.ModelUnavailable as exc:
        print("处方未生成：%s" % exc)
        raise SystemExit(1)
    target = base / "data" / "prescriptions.json"
    target.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
    print("已生成 %s（%d 条，拒收 %d 条）" % (
        target, len(data["prescriptions"]), data["rejected"],
    ))


if __name__ == "__main__":
    main()