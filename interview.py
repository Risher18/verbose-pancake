"""访谈层：调用模型把一段自述拆成定位条目。

只使用标准库（urllib），不引入第三方 SDK。
模型只产出候选条目，状态最终仍由 positioning.adjudicate 裁定。
"""

import json
import os
import re
import time
import urllib.request

import llmconfig

PROMPT = """你是学生履历访谈助手。把用户的一段自述拆成定位条目，只输出 JSON，不要解释。
输出格式：{"entries": [{"dim": "学业|资格|能力|经历|意愿", "claim": "一句话", "payload": {}, "evidence": [], "missing": [], "status": "evidenced|self_reported|missing"}]}
规则：
1. 只有用户明确给出可核验材料（成绩单、证书、链接、公示截图）时才填 evidenced，并把材料写进 evidence。
2. 用户说过但没有材料，填 self_reported。
3. 完全不知道或没有记录，填 missing，并在 missing 里写清缺什么。
4. 不许编造分数、名次、证书或链接；payload 只放用户明确说过的结构化数据。
5. 一门课一个条目，payload 用 {"kind":"course","name":"...","score":61,"term":"..."}。
"""


class ModelUnavailable(RuntimeError):
    """没有配置模型，或模型调用失败。"""


# 由 server 在每次算之前写入：0 规则 / 1 润色 / 2 主写 / 3 自由。
# 0 的时候直接拒绝调模型，页面上会看到「智能程度是规则档」这句。
MODEL_LEVEL = None

# 网络层的两个闸门（都是审查报告里「单测跑 100 秒」「偶发超时」的根因）：
#   1. XZ_OFFLINE=1 → 一个请求都不发，立刻按「没模型」降级（断网演示与单测都用它）；
#   2. 失败一次就冷却一段时间 → 模型挂掉时不要每一步都重等 90 秒。
TIMEOUT = float(os.environ.get("XIANZUO_LLM_TIMEOUT") or 45)
COOLDOWN = float(os.environ.get("XIANZUO_LLM_COOLDOWN") or 180)
_dead_until = 0.0


def offline():
    return str(os.environ.get("XZ_OFFLINE") or "").strip().lower() in ("1", "true", "yes", "on")


def reset_breaker():
    """测试用：清掉「刚失败过」的冷却标记。"""
    global _dead_until
    _dead_until = 0.0


def resolve_config():
    """统一从 llmconfig 拿配置：环境变量 → config.local.json → config.json。

    之前这里只读环境变量，于是「按文档建了 config.local.json」的人永远看不到模型：
    进程是双击 bat 起的，环境变量根本没设。
    """
    if offline():
        raise ModelUnavailable("XZ_OFFLINE=1：离线模式不调模型（断网演示 / 单测都走这条）。")
    try:
        return llmconfig.load()
    except llmconfig.ConfigError as exc:
        raise ModelUnavailable(
            "未配置模型：双击「配置模型.bat」填一次 key（会写 config.local.json），"
            "或设置 XIANZUO_LLM_ENDPOINT / XIANZUO_LLM_KEY / XIANZUO_LLM_MODEL 后重启服务。"
        ) from exc


def build_payload(messages, max_tokens=4000, model=None):
    """DeepSeek 推理模型的思考也占 token，默认给到 4000。"""
    return {
        "model": model or os.environ.get("XIANZUO_LLM_MODEL", "deepseek-flash"),
        "temperature": 0,
        "max_tokens": max_tokens,
        "messages": messages,
    }


def chat_json(messages, max_tokens=4000):
    global _dead_until
    if MODEL_LEVEL == 0:
        raise ModelUnavailable("智能程度是「规则」档：这一步不调模型（想用就去设置里调高）")
    if _dead_until and time.monotonic() < _dead_until:
        raise ModelUnavailable("上一步模型调用失败了，先不重试（冷却中）；配好 key 或断网演示时设 XZ_OFFLINE=1。")
    endpoint, model, api_key = resolve_config()

    url = endpoint.rstrip("/")
    if not url.endswith("/chat/completions"):
        url += "/chat/completions"
    budgets = [max_tokens, max(max_tokens * 2, 2000)]
    last_error = None
    for attempt, budget in enumerate(budgets):
        payload = build_payload(messages, max_tokens=budget, model=model)
        request = urllib.request.Request(
            url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer %s" % api_key,
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                data = json.loads(response.read().decode("utf-8"))
        except Exception as exc:  # 网络、鉴权、超时都统一成可读错误
            # 连不上 / 超时：进冷却，别让后面每一步都再等一个超时
            _dead_until = time.monotonic() + COOLDOWN
            raise ModelUnavailable("模型调用失败：%s" % exc) from exc

        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ModelUnavailable("模型返回格式不符合预期") from exc
        if str(content).strip():
            return content
        # 推理模型把预算花在思考上了：加预算再来一次
        last_error = "模型没有返回正文（已用 max_tokens=%d 重试）" % budget
    raise ModelUnavailable(last_error or "模型没有返回正文")


def split_entries(text):
    content = chat_json([
        {"role": "system", "content": PROMPT},
        {"role": "user", "content": text},
    ], max_tokens=4000)
    return parse_entries(content)


def parse_entries(content):
    """解析模型输出，兼容数组与 {"entries": [...]}，拒绝代码围栏。"""
    text = str(content).strip()
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ModelUnavailable("模型输出不是合法 JSON") from exc

    if isinstance(data, dict):
        data = data.get("entries", [])
    if not isinstance(data, list):
        raise ModelUnavailable("模型输出缺少 entries 数组")
    return [item for item in data if isinstance(item, dict)]