"""把事实层输出注入单页模板，产出 out/demo.html。

只使用标准库；产物数据全部内联，离线可开。
"""

import base64
import html
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import decision
import engine
import learning
import timegrid
import insight
import timetable
import cloudstore
# 控制台编码：优先听启动脚本的（bat 里 chcp 936 后会 set XIANZUO_CONSOLE=gbk），
# 其次问系统当前代码页，最后退回 UTF-8。
# 之前写死 GBK 或单靠检测都踩过坑 —— 两边一致才不会乱。
def _fix_console() -> None:
    import os
    import sys
    enc = os.environ.get("XIANZUO_CONSOLE") or ""
    if not enc:
        try:
            import ctypes
            cp = ctypes.windll.kernel32.GetConsoleOutputCP()
            enc = {936: "gbk", 950: "big5", 65001: "utf-8", 54936: "gb18030"}.get(cp, "utf-8")
        except Exception:
            enc = "utf-8"
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding=enc, errors="replace")
        except Exception:
            pass


_fix_console()

BASE = Path(__file__).resolve().parent
CLOCK = datetime(2026, 11, 14, 14, 30)
LANE_ORDER = ("今天", "本周", "等待前置", "可延后")
VERDICT_LABELS = {"met": "满足", "unmet": "不满足", "unknown": "未知"}
STATUS_LABELS = {"evidenced": "有证据", "self_reported": "自述", "missing": "缺证据"}



def headline_html(text):
    """判断句里「：」之后的结论段用信号带标出来。

    这是整套设计里唯一的强标注：一句话只标一次，标的是"答案"那一半。
    没有冒号（句子本身已经是一句话）就整句不标，避免为了装饰而装饰。
    """
    safe = esc(text)
    if "：" not in safe:
        return safe
    head, tail = safe.rsplit("：", 1)
    if not tail.strip():
        return safe
    return '%s：<span class="mark">%s</span>' % (head, tail)


# 两个渲染入口（build.py 静态 / server.py 在线）必须拼同一串样式表，
# 顺序固定，ui.css 永远最后（它负责盖住前面几层里的浅色规则）。
BASE_SHEETS = ("style.css", "theme-dark.css")
EXTRA_SHEETS = ("theme-gallery.css", "theme-layout.css", "theme-stack.css",
                "search.css", "orbit.css", "settings.css",
                "celebrate.css", "timetable.css", "suite.css", "ui.css")


def assembled_style(web_dir):
    """把样式表按固定顺序拼成一份。

    以前这段是内联在 main() 里的，而且缩进掉进了 except 分支 ——
    于是静态产物一直没拼上后面 9 张表（页面缺版式、缺设置面板、缺庆祝卡）。
    抽成函数之后，两个入口共用同一份序列，测试也能直接断言。
    """
    from pathlib import Path
    web_dir = Path(web_dir)
    chunks = []
    for name in BASE_SHEETS + EXTRA_SHEETS:
        path = web_dir / name
        if path.exists():
            chunks.append(path.read_text("utf-8"))
    return "\n".join(chunks)


def main(with_local_state=False):
    """生成 out/demo.html。

    with_local_state=False（默认）：只按种子与已入库的数据算，产物可复现。
        静态演示是发给别人看的，不该带上「作者本机点过完成的任务」——
        否则同一份源码在不同机器上会构建出不同的 demo，测试也会跟着漂。
    with_local_state=True：把本机的完成记录与人工更正也印进去，用于自查快照。

    2026-11-28：默认值从「含本机状态」改成「干净构建」。原因是 593 条测试里
    有 5 条假失败的根因就是本机 marks.json 被烤进了静态产物。
    """
    rules = json.loads((BASE / "data" / "rules.json").read_text("utf-8"))
    notices = json.loads((BASE / "data" / "raw" / "notices.json").read_text("utf-8"))
    entries = load_positioning(BASE / "data" / "positioning.json")
    template = (BASE / "web" / "template.html").read_text("utf-8")
    style = assembled_style(BASE / "web")

    overrides = load_overrides() if with_local_state else {}
    facts = engine.run(notices, entries, rules, CLOCK, overrides=overrides)
    facts = apply_action_overrides(facts, overrides)
    if with_local_state:
        facts = apply_marks(facts, load_marks())
    density_key = load_prefs()
    facts = apply_density(facts, density_key)
    prescription_data = load_prescription_data(BASE / "data" / "prescriptions.json")
    page = render(
        facts, notices, template, style,
        prescriptions=prescription_data["prescriptions"],
        rejected=prescription_data["rejected"],
        live=False,
        snapshot_note="顺序是按当前数据算好的；改了定位或课表之后，服务端版刷新即重排，单文件版要重新构建一次",
    )

    # 只有静态产物才是快照；服务端版每次请求都重算，不该印这句话
    page = page.replace("{{SNAPSHOT_NOTE}}",
                        "顺序是按当前数据算好的；改了定位或课表之后，服务端版刷新即重排，单文件版要重新构建一次")
    if "{{SNAPSHOT_NOTE}}" in page:
        page = page.replace("{{SNAPSHOT_NOTE}}", "")

    target = BASE / "out" / "demo.html"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(page, "utf-8")

    # 日历文件与产物同源：页面按钮里的 data URI 与 out/ 里的 .ics 是同一份字节。
    # 这样队友改了数据、重新构建后，日历文件自动跟着更新，不用手动导一次。
    ics_path = target.parent / "先手-本周行动.ics"
    ics_body = ics_text(facts)
    if ics_body:
        ics_path.write_bytes(ics_body.encode("utf-8"))
    elif ics_path.exists():
        ics_path.unlink()

    print("generated demo.html (%d bytes)" % len(page.encode("utf-8")))
    if ics_body:
        print("generated calendar .ics: %d events, %d alarms"
              % (ics_body.count("BEGIN:VEVENT"), ics_body.count("BEGIN:VALARM")))
    return target


def load_positioning(path):
    """定位表既支持顶层数组，也支持 {"entries": [...]}。"""
    data = json.loads(path.read_text("utf-8"))
    if isinstance(data, dict):
        return data.get("entries", [])
    return data


LIVE_RE = re.compile(
    r'<div class="live-only" hidden>\s*/\* LIVE-ONLY-START \*/\s*</div>'
    r'.*?'
    r'<div class="live-only" hidden>\s*/\* LIVE-ONLY-END \*/\s*</div>',
    re.S,
)


def load_prescription_data(path):
    """支持新结构（含 rejected）与旧的裸数组。"""
    if not path.exists():
        return {"prescriptions": [], "rejected": 0}
    data = json.loads(path.read_text("utf-8"))
    if isinstance(data, dict):
        return {
            "prescriptions": data.get("prescriptions", []),
            "rejected": int(data.get("rejected", 0) or 0),
            "generated_at": data.get("generated_at"),
        }
    return {"prescriptions": data, "rejected": 0}


def strip_live(page):
    """静态产物整块剥离服务端专用代码，不留 fetch / API 调用。"""
    return LIVE_RE.sub("", page)


def ics_escape(text):
    return (str(text).replace("\\", "\\\\").replace(";", "\\;")
            .replace(",", "\\,").replace("\n", "\\n"))


# 提醒强度跟泳道走：今天最密，可延后最轻，被卡住的不响。
LANE_REMINDERS = {
    "今天": [("-P1D", "明天截止"), ("-PT2H", "两小时后截止"), ("-PT30M", "半小时后截止，现在开始")],
    "本周": [("-P1D", "明天截止"), ("-PT2H", "两小时后截止")],
    "可延后": [("-P1D", "明天截止")],
    "等待前置": [],
}


def ics_fold(line, limit=73):
    """按 RFC 5545 §3.1 折叠长行：按字节切，续行以单个空格开头。

    Outlook / Windows 日历对不折叠的长行会截断，中文一句描述轻松超过 75 字节，
    所以这一步不是讲究，是能不能导入的前提。
    """
    data = line.encode("utf-8")
    if len(data) <= limit:
        return line
    out, buf = [], b""
    for ch in line:
        b = ch.encode("utf-8")
        if len(buf) + len(b) > limit:
            out.append(buf.decode("utf-8"))
            buf = b""
        buf += b
    if buf:
        out.append(buf.decode("utf-8"))
    return "\r\n ".join(out)





def ics_text(facts):
    """生成 ICS 正文；按钮与落盘共用同一份，保证产物与 out/ 里的文件永远一致。

    把行动导成日历事件：不做推送，把「什么时候该响」算对，交给系统日历。

    对 Windows 日历 / Outlook 友好的几个关键点：
    · 显式声明 VTIMEZONE(Asia/Shanghai)，事件用 TZID 而不是浮动时间——否则导入后时刻会漂
    · 每个事件带 DTEND（+30 分钟），零长度事件在日历格子里不显示
    · DTSTAMP 用「生成时刻」而不是截止时刻（规范要求它描述文件何时创建）
    · 三个 VALARM：提前一天、提前两小时、提前半小时，对应「该安排了 / 该收尾了 / 现在就走」
    · X-WR-CALNAME 让导入后的日历有一个像样的名字，而不是文件名
    """
    now_utc = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//xianzuo//先手 学生行动编排//CN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "X-WR-CALNAME:先手 · 本周行动",
        "X-WR-TIMEZONE:Asia/Shanghai",
        "BEGIN:VTIMEZONE",
        "TZID:Asia/Shanghai",
        "BEGIN:STANDARD",
        "DTSTART:19700101T000000",
        "TZOFFSETFROM:+0800",
        "TZOFFSETTO:+0800",
        "TZNAME:CST",
        "END:STANDARD",
        "END:VTIMEZONE",
    ]

    made = 0
    for action in facts["actions"]:
        due = action.get("due_end")
        if not due:
            continue
        raw = str(due).replace("-", "").replace(":", "")
        if "T" not in raw:
            raw += "T235900"
        raw = (raw + "000000")[:15]
        date_part, time_part = raw[:8], raw[9:15]

        # 结束时间 = 截止 + 30 分钟（跨零点的简单处理）
        hh, mm = int(time_part[:2]), int(time_part[2:4])
        end_hh, end_mm, end_date = hh, mm + 30, date_part
        if end_mm >= 60:
            end_mm -= 60
            end_hh += 1
        if end_hh >= 24:
            end_hh -= 24
            end_date = (datetime.strptime(date_part, "%Y%m%d") + timedelta(days=1)).strftime("%Y%m%d")

        lane = action.get("lane") or ""
        desc_parts = ["截止：%s" % due_text(action), "泳道：%s" % lane]
        if action.get("blocked_by"):
            desc_parts.append("前置未完成 %d 项" % len(action["blocked_by"]))
        if action.get("downstream"):
            desc_parts.append("卡住下游 %d 步" % action["downstream"])
        if lane == "等待前置":
            desc_parts.append("被前置卡住，暂不提醒；解锁后会自己进「今天/本周」")
        desc_parts.append("由「先手」生成，规则编号与原文可在页面回溯")

        made += 1
        lines += [
            "BEGIN:VEVENT",
            "UID:%s@xianzuo" % re.sub(r"[^A-Za-z0-9._@-]", "-", action["id"]),
            "DTSTAMP:%s" % now_utc,
            "DTSTART;TZID=Asia/Shanghai:%sT%s" % (date_part, time_part),
            "DTEND;TZID=Asia/Shanghai:%sT%02d%02d00" % (end_date, end_hh, end_mm),
            "SUMMARY:%s" % ics_escape("[先手] " + action["name"]),
            "DESCRIPTION:%s" % ics_escape("；".join(x for x in desc_parts if x)),
            "CATEGORIES:先手",
            "TRANSP:TRANSPARENT",
            "SEQUENCE:0",
        ]
        # 提醒按泳道分层：越紧急的才值得多响几次。
        # 「等待前置」一条都不设——它现在动不了，提醒只会制造噪音，
        # 前置完成后它会自己进「今天/本周」，那时才开始提醒。
        for trigger, word in LANE_REMINDERS.get(lane, LANE_REMINDERS["可延后"]):
            lines += [
                "BEGIN:VALARM", "ACTION:DISPLAY", "TRIGGER:%s" % trigger,
                "DESCRIPTION:%s" % ics_escape("[先手] " + word + "：" + action["name"]),
                "END:VALARM",
            ]
        lines += [
            "END:VEVENT",
        ]
    lines.append("END:VCALENDAR")
    if not made:
        return ""
    return "\r\n".join(ics_fold(l) for l in lines)


def ics_button(facts):
    body = ics_text(facts)
    if not body:
        return ""
    made = body.count("BEGIN:VEVENT")
    payload = base64.b64encode(body.encode("utf-8")).decode()
    return ('<a class="ics" download="先手-本周行动.ics" href="data:text/calendar;base64,%s" '
            'title="下载后双击导入系统日历；提醒按泳道分层：今天三次、本周两次、可延后一次，被卡住的不提醒">'
            '📅 加进日历（%d 条）</a>' % (payload, made))


def _blank_snapshot(page):
    return page.replace("{{SNAPSHOT_NOTE}}", "")


def render(facts, notices, template, style, prescriptions=None, rejected=0, live=True,
           snapshot_note="", data_dir=None, qr_panel=""):
    global _DATA_DIR
    _previous = _DATA_DIR
    if data_dir:
        _DATA_DIR = Path(data_dir)
    actions = facts["actions"]
    by_id = {action["id"]: action for action in actions}
    today_actions = sorted(
        (action for action in actions if action["lane"] == "今天"),
        key=lambda action: action["lane_rank"],
    )
    today = today_actions[0] if today_actions else None
    sentence = facts["sentence"]

    headline = facts["headline"]

    page = template
    page = page.replace("{{STYLE}}", style)
    page = page.replace("{{QR_PANEL}}", qr_panel or "")
    from datetime import datetime as _dt
    page = page.replace("{{BUILD_STAMP}}", "v32 · %s · 记事本今日任务 · 原子习惯工作台" % _dt.now().strftime("%Y-%m-%d %H:%M"))
    page = page.replace("{{CLOCK}}", facts["clock"].replace("T", " "))
    page = page.replace("{{HEADLINE}}", headline_html(headline))
    page = page.replace("{{SUBTITLE}}", esc(facts["subtitle"]))
    page = page.replace("{{ICS_BUTTON}}", ics_button(facts))
    page = page.replace("{{TODAY_CARD}}", today_card(facts, today, by_id))
    page = page.replace("{{TODAY_EMPTY}}", today_card(facts, None, by_id) if today else "")
    page = page.replace("{{SENTENCE_HTML}}", sentence_html(sentence, by_id))
    page = page.replace(
        "{{COUNTS_LINE}}",
        "本周 %d · 可延后 %d · 等待前置 %d" % (
            facts["lanes"]["本周"], facts["lanes"]["可延后"], facts["lanes"]["等待前置"],
        ),
    )

    # 课表 → 空闲时段（只影响「什么时候做」，不影响「先做哪件」）
    page = page.replace("{{FREETIME_LINE}}", freetime_line(facts))
    # 课表：打开就有内容与结果，不用先导入才能看到这个功能
    page = page.replace("{{DENSITY_PICKER}}", density_picker(load_prefs()))
    page = page.replace("{{POSITIONING_OVERVIEW}}", positioning_overview(facts))
    page = page.replace("{{MATRIX_HTML}}", matrix_html(facts))
    page = page.replace("{{BRIEF_HTML}}", brief_html(facts))
    page = page.replace("{{ATOMIC_HABITS}}", atomic_habits_html(facts, live=live))
    page = page.replace("{{STOPLINE_HTML}}", stopline_html(facts))
    page = page.replace("{{DECISION_HTML}}", decision_html(facts))
    page = page.replace("{{CHANGELOG_HTML}}", changelog_html())
    page = page.replace("{{TIMEGRID_HTML}}", timegrid_html(facts))
    boot = json.dumps({"proactive": proactive(facts)}, ensure_ascii=False).replace("</", "<\\/")
    page = page.replace("</body>", '<script id="xz-boot" type="application/json">%s</script></body>' % boot)
    page = page.replace("{{GAPS_HTML}}", gaps_html())
    page = page.replace("{{NOTES_HTML}}", notes_html())
    page = page.replace("{{TT_WEEK}}", str(tt_now_week(facts) or ""))
    page = page.replace("{{TT_TEXT}}", esc(timetable_plain_text()))
    page = page.replace("{{TT_OUT}}", timetable_panel())
    page = page.replace("{{SEARCH_JS}}", inline_js("search.js"))
    page = page.replace("{{STACK_JS}}", stack_js())
    page = page.replace("{{TT_WEEK_GRID}}", timetable_week_html(facts))
    # 定位完整度 → 首屏引导（定位是排序的前提，不完整就先引导补齐）
    page = page.replace("{{READINESS_CARD}}", readiness_card(facts))
    page = page.replace("{{OTHER_COUNT}}", str(len(actions) - (1 if today else 0)))
    page = page.replace(
        "{{PRESCRIPTIONS_HTML}}",
        prescriptions_html(prescriptions or [], rejected),
    )
    page = page.replace("{{ACTIONS_HTML}}", actions_html(actions, today))
    page = page.replace("{{WHY_HTML}}", why_html(facts, today, by_id))
    page = page.replace("{{EVENTS_HTML}}", events_html(facts))
    page = page.replace("{{RAW_HTML}}", raw_html(facts, notices, live))
    page = page.replace("{{PERCEPTION_HTML}}", understanding_html(facts))
    page = page.replace("{{SCHEDULE_HTML}}", schedule_html())
    doc_path = BASE / "data" / "samples" / "comprehensive_notice.txt"
    doc_text = doc_path.read_text("utf-8") if doc_path.exists() else ""
    page = page.replace("{{SOURCE_DOC}}", json.dumps(doc_text, ensure_ascii=False).replace("<", "\\u003c"))

    page = page.replace("{{POS_SUMMARY}}", pos_summary(facts))
    page = page.replace("{{BOARD_HTML}}", board_html(facts))
    page = page.replace("{{EVIDENCED}}", str(pos_counts(facts)["evidenced"]))
    page = page.replace("{{SELF}}", str(pos_counts(facts)["self"]))
    page = page.replace("{{MISSING}}", str(pos_counts(facts)["missing"]))
    page = page.replace("{{USABLE}}", str(pos_counts(facts)["usable"]))
    stack_cards = [today_card(facts, action, by_id, primary=False) for action in today_actions[1:]]
    page = page.replace("{{CARD_STACK}}", "".join(stack_cards))
    page = page.replace("{{POSITIONING_HTML}}", positioning_html(facts))
    page = page.replace("{{DATA_JSON}}", data_json(facts))

    if not live:
        page = strip_live(page)
    guard(page, live=live)
    page = page.replace("{{SNAPSHOT_NOTE}}", status_digest(facts) or snapshot_note)
    page = page.replace("{{NOTIFY_HTML}}", notify_line_html())
    page = page.replace("{{PROTECT_HTML}}", protect_html(facts))
    page = page.replace("{{AGENT_WIN}}", agent_win_html(facts))
    page = page.replace("{{PROFILE_HTML}}", profile_blocks_html(facts))
    page = page.replace("{{YEAR_HTML}}", year_html(facts))
    page = page.replace("{{MEMORY_HTML}}", memory_panel_html(facts))
    page = page.replace("{{RULES_HTML}}", rules_panel_html())
    # 智能程度（0–3）由队里的 settings.py 提供；页面只读它做初值，改动走 /api/settings/save
    try:
        import settings as _settings_mod
        _level = _settings_mod.load(_data_dir())["smartness"]
    except Exception:
        _level = 2
    page = page.replace("{{SMARTNESS}}", str(_level))
    _DATA_DIR = _previous
    return page



# ---------------------------------------------------------------- 课表与引导

TT = timetable.load(BASE / "data" / "timetable.json") if "BASE" in globals() else timetable.load("data/timetable.json")


def tt_now_week(facts) -> int | None:
    """现在是教学第几周；没配学期起始日就返回 None。"""
    try:
        return timetable.current_week(TT, str(facts.get("clock", ""))[:10])
    except Exception:
        return None


def _today_weekday(facts):
    return timetable.weekday_of(str(facts.get("clock", ""))[:10])




# ---------------------------------------------------------------- 日程密度
#
# 用户要的「排程宽松 / 紧凑」落到一个可解释的地方：「本周」泳道能装几件。
# 不改判定分数，只在 facts 出来后按密度重新分一次泳道 ——
# 默认值 normal 与原来的结论完全一致，所以 77 项测试不受影响。

DENSITY = {
    "light":  {"label": "宽松", "week_cap": 1, "hint": "只铺前三天，先做得完"},
    "normal": {"label": "踏实", "week_cap": None, "hint": "周一到周五各一段"},
    "full":   {"label": "充实", "week_cap": 4, "hint": "每天两段，排得更紧"},
}


def load_prefs(data_dir=None):
    """读日程密度。data_dir 传 App 实例的数据目录，测试与多实例才不会互相污染。"""
    try:
        base = Path(data_dir) if data_dir else (BASE / "data")
        data = json.loads((base / "prefs.json").read_text("utf-8"))
        key = data.get("density", "normal")
        return key if key in DENSITY else "normal"
    except Exception:
        return "normal"


def apply_density(facts, key):
    cap = DENSITY.get(key, DENSITY["normal"])["week_cap"]
    if cap is None:
        return facts
    week = sorted([a for a in facts["actions"] if a["lane"] == "本周"],
                  key=lambda a: (-a["score"], a["due_end"] or "9999"))
    defer = sorted([a for a in facts["actions"] if a["lane"] == "可延后"],
                   key=lambda a: (-a["score"], a["due_end"] or "9999"))
    if len(week) > cap:
        for action in week[cap:]:
            action["lane"] = "可延后"
    elif len(week) < cap and defer:
        for action in defer[: cap - len(week)]:
            action["lane"] = "本周"
    lanes = {"今天": 0, "本周": 0, "可延后": 0, "等待前置": 0}
    for action in facts["actions"]:
        lanes[action["lane"]] = lanes.get(action["lane"], 0) + 1
    facts["lanes"] = lanes
    return facts



def density_picker(key):
    """日程密度三选一：宽松 / 踏实 / 充实。"""
    parts = ['<div class="density"><div class="talk-q">日程密度</div>'
             '<p class="note">决定节奏：宽松只排前三天、踏实周一到周五各一段、充实每天两段。它影响本周泳道和日程表里的复习段数；课表是你导入的输入，判定顺序也不随这里变。</p>'
             '<div class="density-row">']
    for value, conf in (("light", DENSITY["light"]), ("normal", DENSITY["normal"]), ("full", DENSITY["full"])):
        active = " is-on" if value == key else ""
        parts.append(
            '<button type="button" class="density-btn%s" data-density="%s">'
            '<b>%s</b><span>%s</span></button>' % (active, value, conf["label"], conf["hint"])
        )
    parts.append('</div><p class="note" id="density-msg"></p></div>')
    return "".join(parts)


def positioning_overview(facts):
    """四类定位一眼看全：个人 / 规则 / 学业 / 课程表。"""
    try:
        entries = load_positioning(BASE / "data" / "positioning.json")
    except Exception:
        entries = []
    personal = [e for e in entries if e.get("dim") in ("能力", "经历", "资格", "意愿")]
    study = [e for e in entries if e.get("dim") == "学业"]
    try:
        rules_n = len(json.loads((BASE / "data" / "rules.json").read_text("utf-8")).get("rules", []))
    except Exception:
        rules_n = 0
    courses = len((TT or {}).get("slots") or [])
    missing = sum(1 for e in entries if e.get("status") == "missing")

    cards = [
        ("个人定位", len(personal), "能力·经历·资格·意愿"),
        ("学业定位", len(study), "成绩与自我感知"),
        ("规则定位", rules_n, "考研 / 综测细则"),
        ("课程表定位", courses, "本学期 %d 节" % courses),
    ]
    rows = "".join(
        '<div class="ov-card"><b>%s</b><span class="ov-n">%d</span>'
        '<span class="ov-d">%s</span></div>' % (name, count, desc)
        for name, count, desc in cards
    )
    tip = ('<p class="note">四类定位随时可改 —— 它们是排序仅有的输入。现在还有 %d 条缺证据。</p>' % missing) if missing else \
          '<p class="note">四类定位随时可改 —— 它们是排序仅有的输入。</p>'
    return '<div class="overview"><div class="talk-q">四类定位</div><div class="ov-row">%s</div>%s</div>' % (rows, tip)




def status_digest(facts):
    """记事本顶部那句话：按当前数据现场生成，不是写死的说明文案。

    只用规则和事实算，不调模型 —— 所以"随时变"和"可复现"不冲突：
    数据变了它就变，数据一样它每个字都一样。
    """
    actions = facts.get("actions") or []
    lanes = facts.get("lanes") or {}
    today = next((a for a in actions if a.get("lane") == "今天"), None)
    week = [a for a in actions if a.get("lane") == "本周"]
    waiting = [a for a in actions if a.get("lane") == "等待前置"]

    parts = []

    # ① 今天那件：是什么、还剩多久
    if today:
        days = today.get("days_display") or ""
        parts.append("今天要做的是「%s」，%s" % (
            today["name"], ("距截止还有 %s 天" % days) if days else "没有明确截止"))

    # ② 本周还能推进几件
    if week:
        names = "、".join(a["name"][:14] for a in week[:2])
        more = "等 %d 件" % len(week) if len(week) > 2 else ""
        parts.append("本周还能推进 %d 件（%s%s）" % (len(week), names, (" " + more) if more else ""))

    # ③ 多少件在等前置：它不是"待办"，是动不了
    if waiting:
        soon = min((a.get("days_exact") or 999) for a in waiting)
        parts.append("%d 件在等前置，最快一件 %.1f 天后到期" % (len(waiting), soon))

    # ④ 今天动不了的那件，卡在谁身上
    if today and today.get("blocked_by"):
        parts.append("今天这件被「%s」卡住" % "、".join(today["blocked_by"])[:20])

    if not parts:
        return ""
    return "　·　".join(parts)


def plan_html(density):
    """本周排程建议：期末复习 + 兴趣爱好。建议，不是判定。"""
    try:
        import plan as plan_mod
        data = plan_mod.build(BASE / "data" / "positioning.json",
                              BASE / "data" / "timetable.json", density,
                              ops=load_overrides().get("plan"))
    except Exception as exc:
        return '<div class="lsec"><h3>本周排程</h3><p class="note">排不出来：%s</p></div>' % esc(str(exc))

    study, interest = data.get("study") or [], data.get("interest") or []
    if not study and not interest:
        return ""

    def row(item):
        tag = '<span class="plan-tag">手动调整</span>' if item.get("adjusted") else ""
        controls = (
            '<span class="plan-ops">'
            '<button type="button" class="plan-op" data-op="shift" data-title="%s" data-days="-1">提前</button>'
            '<button type="button" class="plan-op" data-op="shift" data-title="%s" data-days="1">延后</button>'
            '<button type="button" class="plan-op" data-op="remove" data-title="%s">删掉</button>'
            '</span>' % (esc(item["title"]), esc(item["title"]), esc(item["title"]))
        )
        return (
            '<div class="plan-item%s">'
            '<span class="plan-when">%s %s–%s</span>'
            '<span class="plan-what">%s%s</span>'
            '<span class="plan-why">%s</span>%s'
            '</div>' % (
                " is-adjusted" if item.get("adjusted") else "",
                esc(item["day_name"]), esc(item["start"]), esc(item["end"]),
                esc(item["title"]), tag, esc(item["why"]), controls,
            )
        )

    parts = ['<div class="lsec"><h3>本周排程建议</h3>',
             '<p class="note">按课表空档给的<b>建议，不是任务</b>；鼠标移到任一条上可以提前 / 延后 / 删掉。'
             '它只影响「什么时候做」，不改变「先做哪件」。</p>']
    if study:
        parts.append('<div class="plan-group">期末复习</div>')
        parts.extend(row(s) for s in study)
    if interest:
        parts.append('<div class="plan-group">兴趣爱好</div>')
        parts.extend(row(s) for s in interest)
    parts.append('</div>')
    return "".join(parts)


def plan_variants(current):
    """三档密度各渲一份排程，前端即时切换。

    静态页也能看到「切了之后真的变了」——之前只换按钮高亮，排程是构建时写死的，
    这是产品里最容易被当场戳穿的一处假开关。
    """
    parts = []
    for key in ("light", "normal", "full"):
        hidden = "" if key == current else " hidden"
        parts.append('<div class="dvar" data-density-variant="%s"%s>%s</div><!--/dvar-->'
                     % (key, hidden, plan_html(key)))
    return "".join(parts)


def timetable_plain_text():
    """把课表渲成一行一节的文本，直接填进定位页的文本框。"""
    try:
        items = TT.get("slots") or []
        if not items:
            return ""
        rows = []
        for it in sorted(items, key=lambda x: (x["day"], x["start"])):
            name = timetable.DAY_NAMES.get(int(it["day"]), "")
            rows.append("%s %s-%s %s" % (name, it["start"], it["end"], it.get("course", "")))
        return "\n".join(rows)
    except Exception:
        return ""


PENCIL_SVG = (
    '<svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" '
    'stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<path d="M4 20h4l10.5-10.5a2.1 2.1 0 0 0-3-3L5 17v3z"/>'
    '<path d="M13.5 6.5l3 3"/></svg>'
)


def display_course(name):
    """课名太长时在驼峰处补空格：IntroductiontoEngineering → Introduction to Engineering。

    只改显示，不改 data/timetable.json 里的原值 —— 排序、冲突判定都按原文走。
    """
    text = str(name or "")
    if len(text) <= 14 or not text.isascii():
        return text
    import re as _re
    # 先把粘在一起的 to / and / of 拆开（IntroductiontoEngineering），
    # 再按驼峰补空格；两步顺序反了，第二步就再也匹配不上。
    text = _re.sub(r"([a-z])(to|and|of|for|in)([A-Z])", r"\1 \2 \3", text)
    text = _re.sub(r"([a-z])([A-Z])", r"\1 \2", text)
    return text


def timetable_week_html(facts):
    """一周课表：列=周一到周日，行=大节，色块按真实时段落格。

    为什么不按「第 1 节 08:00」这种固定节次表：各校节次不一样，
    写死一套就会和真实课表错位。这里直接从 data/timetable.json 里
    把出现过的开始时间聚成「大节」，行标签用 1-2 / 3-4 表示两节课连上，
    所以换成任何学校的课表都能对得上。
    """
    slots = (TT or {}).get("slots") or []
    clock = str(facts.get("clock") or "")[:10]
    try:
        base = datetime.fromisoformat(clock)
    except Exception:
        base = datetime(2026, 11, 14)
    today = timetable.weekday_of(clock)
    week = timetable.current_week(TT, clock)

    if not slots:
        return ('<div class="tw"><div class="tw-head"><div class="tw-title">'
                '<b class="tw-week">还没导入课表</b>'
                '<span class="tw-date">点右上角铅笔，把教务系统导出的课表粘进来</span></div>'
                '<button type="button" class="tw-edit" id="tt-edit" aria-expanded="false" '
                'aria-controls="tt-editor" title="编辑课表">%s</button></div>'
                '<p class="tw-empty">导入后这里会变成一周的实景课表：按节次分格，'
                '连上的两节合成一块，当天的列会亮起来。</p></div>' % PENCIL_SVG)

    def mins(hhmm):
        h, m = (int(x) for x in str(hhmm).split(":"))
        return h * 60 + m

    # 行：按「开始时间」聚合，结束时间取该开始时间下最晚的一个
    row_end = {}
    for s in slots:
        k = mins(s["start"])
        row_end[k] = max(row_end.get(k, 0), mins(s["end"]))
    starts = sorted(row_end)
    row_index = {t: i for i, t in enumerate(starts)}

    # 表格画到 window 结束（默认 22:00）：最后一节课之后补一条空的"放学"行，
    # 不然表格会在最后一节课戛然而止，看起来像被截断。
    win = (TT or {}).get("window") or ["08:00", "22:00"]
    day_end = mins(win[1])
    tail = None
    if starts and row_end[starts[-1]] < day_end - 29:
        tail = (row_end[starts[-1]], day_end)
    row_count = len(starts) + (1 if tail else 0)
    row_of = {}
    for s in slots:
        st, en = mins(s["start"]), mins(s["end"])
        # 跨行：这节课覆盖到几个「大节」的起点
        span = 0
        for t in starts:
            if st <= t < max(en, st + 1):
                span += 1
        row_of[(s["start"], s["end"])] = max(1, span)

    this_week = timetable.slots_in_week(TT, week)
    # 当前这一周里，(周几, 行) 相同的课合成一个格子里的小条
    cells = {}
    for s in this_week:
        key = (int(s["day"]), row_index[mins(s["start"])])
        cells.setdefault(key, []).append(s)

    def course_color(name):
        h = 0
        for ch in str(name):
            h = (h * 131 + ord(ch)) % 360
        return h

    # 表头：周一..周日 + 日期数字，今天单独标出来
    month = base.month
    heads = []
    for day in range(1, 8):
        d = base - timedelta(days=today - day)
        cls = "tw-day" + (" is-today" if day == today else "")
        heads.append(
            '<div class="%s" style="grid-column:%d;grid-row:1">'
            '<span class="tw-dn">%s</span><span class="tw-dd">%d</span></div>'
            % (cls, day + 1, timetable.DAY_NAMES[day][1:], d.day)
        )

    # 左轨：大节编号 + 起止时间
    # 节次号：数据里给了 periods（各校铃表）就按真实节次算，没给就只报"第几大节"。
    # 之前按行号硬推 1-2 / 3-4 / 5-6，碰上下午第一节是 13:30 的学校就会整体错位。
    periods = (TT or {}).get("periods") or []

    def period_of(mm):
        for p in periods:
            try:
                if mins(p["start"]) <= mm < mins(p["end"]):
                    return int(p["index"])
            except (KeyError, ValueError, TypeError):
                continue
        return None

    def row_label(i, t):
        if not periods:
            return str(i + 1)
        a, b = period_of(t), period_of(max(t, row_end[t] - 1))
        if a and b and b != a:
            return "%d-%d" % (a, b)
        return str(a) if a else ""

    rails = []
    for i, t in enumerate(starts):
        label = row_label(i, t)
        rails.append(
            '<div class="tw-rail" style="grid-column:1;grid-row:%d">'
            '<span class="tw-n">%s</span>'
            '<span class="tw-t">%02d:%02d–%02d:%02d</span></div>'
            % (i + 2, label, t // 60, t % 60, row_end[t] // 60, row_end[t] % 60)
        )
    if tail:
        rails.append(
            '<div class="tw-rail" style="grid-column:1;grid-row:%d">'
            '<span class="tw-n"></span>'
            '<span class="tw-t">%02d:%02d–%02d:%02d</span></div>'
            % (row_count + 1, tail[0] // 60, tail[0] % 60, tail[1] // 60, tail[1] % 60)
        )

    # 空档层：每格一个按钮，覆盖在课块下面（课块 z-index 更高），点了就开「记这一小时」。
    # data-key 用「天-小时」，和 #tg-mask 里的 key 格式一致，所以弹层与保存逻辑不用改。
    empty_cells = []
    for day in range(1, 8):
        for row in range(row_count):
            if row < len(starts):
                row_start, row_finish = starts[row], row_end[starts[row]]
            else:
                row_start, row_finish = (tail if tail else (0, 0))
            hour = max(0, min(23, row_start // 60))
            span_hours = max(1, min(4, -(-(row_finish - row_start) // 60)))
            when = "%s %02d:%02d–%02d:%02d" % (
                timetable.DAY_NAMES[day], row_start // 60, row_start % 60,
                row_finish // 60, row_finish % 60)
            empty_cells.append(
                '<button type="button" class="tw-cell" data-key="%d-%d" data-kind="" '
                'data-label="" data-energy="" data-plan="" data-action="" '
                'data-hours="%d" data-when="%s" '
                'style="grid-column:%d;grid-row:%d" title="%s" '
                'data-hint="点一下记这一段"></button>'
                % (day, hour, span_hours, esc(when), day + 1, row + 2, esc(when))
            )

    # 色块
    blocks = []
    for (day, row), items in sorted(cells.items()):
        span = 1
        for it in items:
            span = max(span, row_of.get((it["start"], it["end"]), 1))
        col = day + 1                     # 第 1 列是时间轨 → 周一落在第 2 列（和表头同一列）
        rowline = row + 2                 # 第 1 行是表头
        chips = []
        for it in items:
            hue = course_color(it.get("course") or "")
            phase = ""
            step = it.get("week_step") or it.get("step")
            if str(step) == "2" and week:
                phase = "单周" if week % 2 else "双周"
            room = it.get("room") or it.get("place") or ""
            chips.append(
                '<span class="tw-course" style="--h:%d">'
                '<b>%s</b>%s%s</span>'
                % (hue, esc(display_course(it.get("course") or "课程")),
                   ('<i>@%s</i>' % esc(room)) if room else "",
                   ('<em>%s</em>' % phase) if phase else "")
            )
        kind = " is-multi" if len(chips) > 1 else ""
        first_hue = course_color(items[0].get("course") or "")
        # 悬停看全名：格子只有一行高，长课名一定会截断
        tip = " / ".join(
            "%s %s–%s" % (display_course(it.get("course") or ""), it["start"], it["end"]) for it in items
        )
        first = items[0]
        block_hour = max(0, min(23, mins(first["start"]) // 60))
        block_start = min(mins(it["start"]) for it in items)
        block_end = max(mins(it["end"]) for it in items)
        span_hours = max(1, min(4, -(-(block_end - block_start) // 60)))
        block_when = "%s %02d:%02d–%02d:%02d" % (
            timetable.DAY_NAMES[int(first.get("day") or 1)],
            block_start // 60, block_start % 60, block_end // 60, block_end % 60)
        blocks.append(
            '<div class="tw-block tw-pick%s" title="%s" '
            'data-key="%d-%d" data-kind="class" data-label="%s" '
            'data-energy="" data-plan="" data-action="" '
            'data-hours="%d" data-when="%s" '
            'style="--h:%d;grid-column:%d;grid-row:%d/span %d">%s</div>'
            % (kind, esc(tip), int(first.get("day") or 0), block_hour,
               esc(display_course(first.get("course") or "")), span_hours, esc(block_when),
               first_hue, col, rowline, span, "".join(chips))
        )

    week_text = ("第 %d 周" % week) if week else "课表"
    date_text = "%d/%d" % (base.month, base.day)
    weekday_text = timetable.DAY_NAMES.get(today, "")

    # 手机：7 列横排在窄屏要左右滑，改成「一天一条」的竖排长条（桌面仍用上面的网格）
    day_names = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
    mlist = []
    for day in range(1, 8):
        items = sorted([s for s in this_week if int(s["day"]) == day],
                       key=lambda s: mins(s["start"]))
        if not items:
            continue
        bars = []
        for s in items:
            room = s.get("room") or ""
            bars.append(
                '<li class="twm-bar" style="--h:%d"><span class="twm-t">%s–%s</span>'
                '<b>%s</b>%s</li>' % (
                    course_color(s.get("course")),
                    s["start"], s["end"], esc(display_course(s.get("course") or "课程")),
                    ('<span class="twm-r">%s</span>' % esc(room)) if room else ""))
        mlist.append('<div class="twm-day%s"><span class="twm-dn">%s</span><ul>%s</ul></div>'
                     % (" is-today" if day == today else "", day_names[day - 1], "".join(bars)))
    mlist_html = '<div class="tw-mlist">%s</div>' % "".join(mlist)

    today_col = ('<div class="tw-today-col" style="grid-column:%d;grid-row:2/span %d"></div>'
                 % (today + 1, row_count))

    return (
        '<div class="tw">'
        '<div class="tw-head">'
        '<div class="tw-title"><b class="tw-week">%s · %s</b>'
        '<span class="tw-date">%s · 本学期共 %d 节</span></div>'
        '<button type="button" class="tw-edit" id="tt-edit" aria-expanded="false" '
        'aria-controls="tt-editor" title="编辑课表：粘贴 / 导入 / 看空档">%s</button>'
        '</div>'
        '<div class="tw-scroll"><div class="tw-grid">'
        '<div class="tw-corner" style="grid-column:1;grid-row:1"><span>%d月</span></div>%s%s%s%s%s'
        '</div></div>%s'
        '<p class="tw-note">%s 本周 %d 节 · 两节连上的课合成一块 · 点右上角铅笔改课表</p>'
        '</div>'
    ) % (
        week_text, weekday_text, date_text, len(slots),
        PENCIL_SVG,
        month,
        "".join(heads), today_col, "".join(rails), "".join(empty_cells), "".join(blocks),
        mlist_html,
        weekday_text, len(this_week),
    )


def inline_js(name):
    """把 web/ 下的脚本内联进产物：单文件版必须自包含，不能引外部文件。"""
    path = BASE / "web" / name
    if not path.exists():
        return ""
    return path.read_text("utf-8").replace("</script>", "<\\/script>")


def stack_js():
    """stack.js 里有两段：3D 卡片堆 + 旧的课表折叠条。
    合并版只用第一段（课表已经换成抽屉式，折叠条会和它打架）。"""
    path = BASE / "web" / "stack.js"
    if not path.exists():
        return ""
    raw = path.read_text("utf-8")
    first = raw.split("</script>")[0]
    return first.replace("<script>", "", 1)


def _dur_text(minutes):
    """把分钟数写成「3.5 小时」「50 分钟」这种读得出来的说法。"""
    m = int(minutes)
    if m < 60:
        return "%d 分钟" % m
    h, rest = divmod(m, 60)
    if rest == 0:
        return "%d 小时" % h
    return "%d 小时 %d 分" % (h, rest)


def timetable_panel():
    """页面上的空档面板：打开就有内容，不用先导入才能看到结果。"""
    try:
        if not (TT.get("slots")):
            return ""
        wk = timetable.week_summary(TT)
        blocks = sum(len(wk["per_day"][d]["blocks"]) for d in range(1, 6))

        # 时间尺的零点与总长（默认 08:00–22:00）
        def mins(hhmm):
            h, m = (int(x) for x in str(hhmm).split(":"))
            return h * 60 + m

        win = TT.get("window") or ["08:00", "22:00"]
        w0, w1 = mins(win[0]), mins(win[1])
        span = max(1, w1 - w0)

        rows = ['<div class="tt-sum">工作日能推进一件事的空档 <b>%d</b> 段</div>' % blocks,
                '<div class="tt-axis"><span></span>'
                '<span class="tt-axis-marks"><span>%s</span><span>%s</span>'
                '<span>%s</span><span>%s</span></span>'
                '<span></span><span></span></div>' % (
                    win[0][:2], "13", "18", win[1][:2])]
        for day in range(1, 8):
            slots = wk["per_day"][day]["slots"]
            blk = len(wk["per_day"][day]["blocks"])
            if not slots:
                rows.append(
                    '<div class="tt-row is-full"><span class="tt-day">%s</span>'
                    '<span class="tt-track"><i class="is-none"></i></span>'
                    '<span class="tt-when">满课</span><span class="tt-dur"></span></div>'
                    % timetable.DAY_NAMES[day]
                )
                continue

            # 每一段都是一个亮块，位置与宽度按真实时间落在尺上；
            # title 让鼠标停上去能读到这一段的准确时段与时长
            day_name = timetable.DAY_NAMES[day]
            segs = []
            for s in slots:
                left = (mins(s["start"]) - w0) / span * 100.0
                width = s["minutes"] / span * 100.0
                kind = "is-block" if s["minutes"] >= 90 else "is-bit"
                segs.append(
                    '<i class="%s" style="left:%.2f%%;width:%.2f%%" '
                    'title="%s %s–%s · %s"></i>' % (
                        kind, max(0.0, left), max(0.6, width),
                        day_name, s["start"], s["end"], _dur_text(s["minutes"]),
                    )
                )

            best = max(slots, key=lambda s: s["minutes"])
            total = sum(s["minutes"] for s in slots)
            # 整行也带一条：3px 的条不好瞄准，停在这一行任何位置都能看到
            day_title = "%s：%s" % (day_name, " ・ ".join(
                "%s–%s（%s）" % (s["start"], s["end"], _dur_text(s["minutes"]))
                for s in slots))
            rows.append(
                '<div class="tt-row" title="%s"><span class="tt-day">%s</span>'
                '<span class="tt-track">%s</span>'
                '<span class="tt-when">%s–%s</span>'
                '<span class="tt-dur">%.1fh · %d 段</span></div>' % (
                    day_title,
                    day_name,
                    "".join(segs),
                    best["start"], best["end"],
                    total / 60.0, len(slots),
                )
            )
        return "".join(rows)
    except Exception:
        return ""


def freetime_line(facts):
    """首屏一行：这周有几次「能坐下推进一件事」的时间，最长的一段在哪。

    不报总小时数。一天里连续 10 小时没课不等于 10 小时可支配——中间要吃饭、走路、发呆。
    报一个「51 小时」既不可信也没用；用户真正关心的是「哪几段能干活」。
    """
    try:
        tt = TT
        if not tt.get("slots"):
            return "还没有课表，导入后就能看到每周的空档"
        week = tt_now_week(facts)
        if week is not None:
            tt = dict(tt, slots=timetable.slots_in_week(tt, week))
        wk = timetable.week_summary(tt)
        wd_blocks = [(d, s) for d in range(1, 6) for s in wk["per_day"][d]["blocks"]]
        day = _today_weekday(facts)
        today_blocks = [(day, s) for s in wk["per_day"][day]["blocks"]]
        target = today_blocks or [(d, s) for d, s in wd_blocks]
        best = max((s for _, s in target), key=lambda s: s["minutes"], default=None)
        lead = "现在是第 %d 周 · " % week if week is not None else ""
        parts = [lead + "工作日有 %d 段能推进一件事的空档（≥90 分钟）" % len(wd_blocks)]
        if best:
            when = "今天" if today_blocks else "本周最长"
            if best["minutes"] > 240:
                parts.append("%s没课，%s 之后整段都空" % (when, best["start"]))
            else:
                parts.append("%s的一段 %s" % (when, timetable.describe(best)))
        parts.append("未扣除吃饭与通勤")
        return " · ".join(parts)
    except Exception:
        return ""


def readiness_card(facts):
    """定位不完整时，首屏顶上给一条引导；补齐后自动消失。

    引导语不说「请完善资料」，而是说清「补这一条能改变什么」——
    缺的那条正是今天这件动作卡住的原因，所以这句话是算出来的，不是写死的。
    """
    try:
        entries = load_positioning(BASE / "data" / "positioning.json")
    except Exception:
        entries = []
    missing = [e for e in entries if e.get("status") == "missing"]
    self_only = [e for e in entries if e.get("status") == "self_reported"]
    if not missing and not self_only:
        return ""

    today = next((a for a in facts["actions"] if a["lane"] == "今天"), None)
    today_name = (today or {}).get("name") or ""

    # 缺的条目里，优先挑与「今天这条动作」直接相关的那条
    top, unlock = None, ""
    for e in missing:
        claim = e.get("claim") or ""
        if claim and claim in today_name:
            top = e
            unlock = ("补齐「%s」，今天这条就能从「去确认」变成「往下做」" % claim)
            break
    if top is None and missing:
        top = missing[0]
        need = (top.get("missing") or ["证明材料"])[0]
        unlock = "先补「%s」的%s，排序才不会拿「不知道」去猜" % (top.get("claim") or "", need)

    if not unlock:
        unlock = "还有 %d 条只有自述，补成证据后排序会更准" % len(self_only)

    detail = "缺 %d 条证据" % len(missing) if missing else "有 %d 条只有自述" % len(self_only)
    return (
        '<div class="ready-card" role="note">'
        '<span class="ready-tag">先补齐定位</span>'
        '<span class="ready-text">%s。%s。</span>'
        '<button type="button" class="ready-go" data-goto="page-position">去补定位</button>'
        '<button type="button" class="ready-skip" data-dismiss-ready="1" title="本次会话不再提示，下次打开会再提醒">稍后</button>'
        '</div>' % (esc(detail), esc(unlock))
    )


def proactive(facts):
    """助手打开时先说的一句话：不等你问，先把今天摆出来。"""
    actions = facts.get("actions") or []
    today = next((item for item in actions if item.get("lane") == "今天"), None)
    if today is None:
        nxt = [item for item in actions if item.get("lane") == "本周"]
        if not nxt:
            return {"text": "这周清单是空的。可以先把定位补一补，我再看能推什么。", "action": ""}
        today = nxt[0]
    parts = ["今天先做这件：%s。" % today.get("name")]
    slot = suggest_slot(today)
    if slot:
        parts.append("日程上建议 %s。" % slot)
    try:
        line = next((item for item in insight.stoplines(facts)
                     if item.get("key") == today.get("event_key")), None)
        if line and line.get("stop_display") not in (None, "—"):
            parts.append("最晚 %s 要决定（%s）。" % (line["stop_display"], line["state"]))
    except Exception:
        pass
    parts.append("要现在做，还是先让我把它排进日程？")
    return {"text": "".join(parts), "action": slug(today["id"])}


def today_card(facts, today, by_id, primary=True):
    if today is None:
        return ('<section class="today-card is-cleared">'
                '<p class="empty">今天没有待办任务。</p></section>')

    gaps = task_gap_text(today, facts)
    dependency = (
        "无前置"
        if not today["blocked_by"]
        else "、".join(by_id[item]["name"] for item in today["blocked_by"] if item in by_id)
    )
    when_parts = []
    slot = suggest_slot(today)
    if slot:
        when_parts.append("建议 %s 做" % slot)
    try:
        line = next((item for item in insight.stoplines(facts)
                     if item.get("key") == today.get("event_key")), None)
        if line and line.get("stop_display") not in (None, "—"):
            when_parts.append("最晚 %s 决定（%s）" % (line["stop_display"], line["state"]))
    except Exception:
        pass
    when_html = ('<p class="card-when">%s</p>' % " · ".join(when_parts)) if when_parts else ""

    note = ""
    if today.get("event_feasible") in ("待核", "不可行"):
        badge = "bad" if today["event_feasible"] == "不可行" else "warn"
        note = '<p class="card-note"><span class="badge %s">%s</span>%s</p>' % (
            badge,
            esc(today["event_feasible"]),
            esc(today.get("event_feasibility_reason") or ""),
        )

    return (
        '<section class="today-card"%s data-act="%s">'
        '<div class="card-head"><span class="today-mark">今天</span><h2>%s</h2></div>'
        '<ul class="tags">'
        '<li><b>截止</b>%s</li>'
        '<li><b>依赖</b>%s</li>'
        '<li><b>缺口</b>%s</li>'
        '</ul>%s%s'
        '<div class="racts">'
        '<button type="button" class="done" data-name="%s">✓ 完成</button>'
        '<button type="button" class="quick">完成但跳过</button>'
        '<button type="button" class="drop">✕ 不做</button>'
        '</div>'
        '</section>'
    ) % (
        ' id="%s"' % slug(today["id"]) if primary else "",
        slug(today["id"]),
        esc(today["name"]),
        esc(due_text(today)),
        esc(dependency),
        esc(gaps),
        note,
        when_html,
        esc(today["name"]),
    )


def sentence_html(sentence, by_id):
    if not sentence:
        return '<p class="why-late">当前没有“截止更早却在等待”的步骤。</p>'
    text = esc(sentence["text"])
    for action_id in (sentence["blocker_action"], sentence["week_action"], sentence["waiting_action"]):
        action = by_id.get(action_id)
        if action is None:
            continue
        name = esc(action["name"])
        link = '<a href="#%s">%s</a>' % (slug(action_id), name)
        text = text.replace(name, link, 1)
    return '<p class="why-late">%s</p>' % text


def actions_html(actions, today):
    """四个泳道（今天 / 本周 / 等待前置 / 可延后）收进一个大目录「记事安排」。

    首屏那张今天卡是「现在做这件」，泳道里的今天行是「今天还有哪几件」，
    两者不冲突：卡用来做，行用来扫。
    """
    blocks = []
    for lane in LANE_ORDER:
        items = [action for action in actions if action["lane"] == lane]
        if not items:
            continue
        items.sort(key=lambda item: item["lane_rank"])
        names = {item["id"]: item["name"] for item in actions}
        rows = "".join(action_row(action, names) for action in items)
        folded = " hidden" if lane in ("等待前置", "可延后") else ""
        blocks.append('<div class="lane-pack"><div class="lsec">'
                       '<h3 class="lane-head" data-lane-head="%s">%s<span class="lane-n">（%d）</span>'
                       '<span class="lane-toggle">▾</span></h3>'
                       '<div class="lane-body"%s>%s</div>'
                       '</div></div>'
                       % (esc(lane), esc(lane), len(items), folded, rows))
    if not blocks:
        return '<p class="empty">没有行动。</p>'
    today_n = sum(1 for action in actions if action["lane"] == "今天")
    total = len(actions)
    return ('<section class="nb-group" id="notebook-group">'
            '<button type="button" class="nb-group-head" id="nb-group-toggle" aria-expanded="true">'
            '<span class="nb-group-title">记事安排</span>'
            '<span class="nb-group-n">共 %d 条 · 今天 %d 件</span>'
            '<span class="nb-group-arrow">▾</span></button>'
            '<div class="nb-group-body" id="nb-group-body">%s</div>'
            '</section>' % (total, today_n, "".join(blocks)))




def time_flag(action):
    """用课表判「这件事在你的时间表上做不做得成」。

    不是装饰：两条都是硬冲突。
      conflict  截止时刻正好落在上课时间里 —— 那一刻你人在教室
      tight     截止当天没有任何 ≥90 分钟的空档 —— 只能靠碎片时间硬挤
    不改变排序分数（排序仍由卡点决定），但会把「排得对」和「做得到」分开讲。
    """
    try:
        if not TT.get("slots"):
            return ""
        due = str(action.get("due_end") or "")
        if len(due) < 16:
            return ""
        day = timetable.weekday_of(due)
        hhmm = due[11:16]
        week = timetable.current_week(TT, due)
        slots = timetable.slots_in_week(TT, week) if week else TT["slots"]
        for s in slots:
            if int(s["day"]) != day:
                continue
            if s["start"] <= hhmm <= s["end"]:
                return "conflict"
        if not timetable.free_slots(dict(TT, slots=slots), day, min_minutes=90):
            return "tight"
        return ""
    except Exception:
        return ""


def suggest_slot(action):
    """给一条动作挑一个"适合动手"的时段。

    只在「有课表」且「有截止日」时给建议；排不出来就留空，不硬凑。
    这一步不参与判定——它决定的是「什么时候做」，不是「先做哪件」。
    """
    try:
        if not TT.get("slots"):
            return ""
        tt = TT
        week = timetable.current_week(tt, str(action.get("due_end") or "")[:10])
        if week is not None:
            tt = dict(tt, slots=timetable.slots_in_week(tt, week))
        due = str(action.get("due_end") or "")[:10]
        if not due:
            return ""
        day = timetable.weekday_of(due)
        slots = timetable.free_slots(tt, day)
        if not slots:
            return ""
        pick = timetable.suggest(tt, day, 90) or slots[0]
        name = timetable.DAY_NAMES.get(day, "")
        return "%s %s–%s" % (name, pick["start"], pick["end"])
    except Exception:
        return ""


def lane_select(action):
    """泳道下拉：人工挪道（改的是展示与归属，分数和依赖不动）。"""
    options = "".join(
        '<option value="%s"%s>%s</option>' % (esc(lane), " selected" if lane == action.get("lane") else "", esc(lane))
        for lane in LANES_ALL
    )
    return '<select class="lane-sel" data-act="%s" title="挪到别的泳道">%s</select>' % (
        esc(slug(action["id"])), options)


def action_row(action, names=None):
    names = names or {}
    badge = ""
    if action.get("event_feasible") == "不可行":
        badge = '<span class="badge bad">不可行</span>'
    elif action.get("event_feasible") == "待核":
        badge = '<span class="badge warn">待核</span>'
    _tf = time_flag(action)
    if _tf == "conflict":
        badge += '<span class="badge bad">截止时上课</span>'
    elif _tf == "tight":
        badge += '<span class="badge warn">当天无整块空档</span>'

    # 依赖说人话：内部 id 不出现在界面上
    if action["blocked_by"]:
        readable = [names.get(item, item) for item in action["blocked_by"]]
        dep = "依赖：" + ("、".join(readable[:2]) + ("等 %d 项" % len(readable) if len(readable) > 2 else ""))
        dep_html = '<div class="row-sub">%s</div>' % esc(dep)
    else:
        dep_html = ""

    meta = "剩余 %s 天" % esc(action["days_display"])
    if action["downstream"]:
        meta += " · 卡住下游 %d 步" % action["downstream"]
    slot = suggest_slot(action)
    if slot:
        meta += " · 建议 %s" % esc(slot)

    return (
        '<div class="row" id="%s" data-act="%s" data-done-row="1" data-lane="%s"%s>'
        '<div class="row-main"><span class="row-name cell-name" contenteditable="true" '
        'data-act="%s">%s</span>%s'
        '<span class="row-meta">%s · %s</span></div>'
        '<div class="row-sub">%s</div>'
        '%s'
        '<div class="racts">'
        '<button type="button" class="done" data-name="%s">✓ 完成</button>'
        '<button type="button" class="quick">完成但跳过</button>'
        '<button type="button" class="drop">✕ 不做</button>'
        '</div>'
        '</div>'
    ) % (
        slug(action["id"]),
        slug(action["id"]),
        esc(action.get("lane") or ""),
        ' data-blocked="1"' if action["blocked_by"] else "",
        esc(slug(action["id"])),
        esc(action["name"]),
        badge,
        lane_select(action),
        esc(due_text(action)),
        esc(meta),
        dep_html,
        esc(action["name"]),
    )


def why_html(facts, today, by_id):
    parts = []

    # 先说人话：为什么排第一
    actions = facts.get("actions") or []
    ranked = sorted(actions, key=lambda a: -a.get("score", 0))
    if today is not None:
        reasons = []
        if today.get("days_exact") is not None:
            reasons.append("距截止还有 %s 天（越近分越高）" % esc(today.get("days_display", "")))
        if today.get("downstream"):
            reasons.append("卡住 %d 条下游（不先做，后面的都动不了）" % today["downstream"])
        if today.get("gap_bonus"):
            reasons.append("补 1 处缺口就能整体解锁")
        parts.append(
            '<p class="why-lead">先做<b>%s</b>，因为%s。'
            "这张表不是感觉排的：每一项都是「截止紧迫度 + 卡住几条下游 + 缺口加分」算出来的，"
            "分数最高的一件就是今天这张卡。</p>" % (
                esc(today.get("name", "")),
                "、".join(reasons) if reasons else "它在当前排序里排第一",
            )
        )

    if ranked:
        rows = []
        for idx, action in enumerate(ranked[:3], 1):
            rows.append(
                '<tr%s><td>%d</td><td>%s</td><td class="why-score">%.2f</td>'
                "<td>%s</td><td>%d</td></tr>" % (
                    ' class="is-top"' if idx == 1 else "",
                    idx,
                    esc(action.get("name", "")),
                    action.get("score", 0),
                    esc(action.get("days_display", "")),
                    action.get("downstream", 0),
                )
            )
        parts.append(
            '<h3>排在最前的三件</h3>'
            '<table class="why-table"><thead><tr><th>#</th><th>事件</th><th>分数</th>'
            "<th>距截止</th><th>卡住下游</th></tr></thead><tbody>%s</tbody></table>" % "".join(rows)
        )

    if today is not None:
        urgency = max(0, 12 - today["days_exact"] * 1.6)
        parts.append(
            '<h3>今天这件怎么算出来的</h3><p class="why-formula">'
            "max(0, 12 − %s × 1.6) = %.2f　+　9 × %d 下游　+　%d 缺口　=　<b>%.2f</b></p>" % (
                esc(today["days_display"]), urgency, today["downstream"],
                today["gap_bonus"], today["score"],
            )
        )

    parts.append("<h3>依赖边</h3>")
    if facts["edges"]:
        rows = []
        events = {event["key"]: event for event in facts["events"]}
        for edge in facts["edges"]:
            rows.append(
                "<tr><td>%s</td><td>%s</td><td>%s</td></tr>" % (
                    esc(events.get(edge["source"], {}).get("name", edge["source"])),
                    esc(events.get(edge["target"], {}).get("name", edge["target"])),
                    esc(edge["rule_id"]),
                )
            )
        parts.append(
            '<table class="why-table"><thead><tr><th>前置</th><th>被卡住</th><th>规则</th>'
            "</tr></thead><tbody>%s</tbody></table>" % "".join(rows)
        )
    else:
        parts.append('<p class="empty">没有已确认的依赖边。</p>')

    parts.append(
        '<p class="note">分数只用来排序，不改变判定：够不够格、缺什么材料，还是规则说了算。</p>'
    )
    return "".join(parts)


def events_html(facts):
    rows = []
    for event in facts["events"]:
        badge_class = {
            "不可行": "bad",
            "待核": "warn",
        }.get(event["feasible"], "ok")
        reason = event.get("feasibility_reason") or ""
        rows.append(
            "<tr data-event-key=\"%s\"><td>%s</td>"
            "<td><span class=\"deadline-view\">%s</span>"
            "<button type=\"button\" class=\"deadline-edit\" data-event=\"%s\">改</button>%s</td>"
            "<td>%s</td><td><span class=\"badge %s\">%s</span> %s</td><td>%s</td></tr>" % (
                esc(event["key"]),
                esc(event["name"]),
                esc(event["deadline_display"]),
                esc(event["key"]),
                ' <span class="override-tag">人工更正</span>' if event.get("deadline_override") else "",
                esc(event["precision"] or "无"),
                badge_class,
                esc(event["feasible"]),
                esc(reason),
                esc("、".join(notice["id"] for notice in event["notices"])),
            )
        )
    parts = [
        '<table><thead><tr><th>事件</th><th>截止</th><th>精度</th><th>可行性</th>'
        '<th>来源通知</th></tr></thead><tbody>%s</tbody></table>' % "".join(rows)
    ]

    parts.append("<h3>冲突裁决</h3>")
    if facts["conflicts"]:
        lines = []
        for conflict in facts["conflicts"]:
            adopted = conflict["adopted"]
            rejected = "；".join(
                "%s %s（%s）：%s" % (
                    item["notice_id"], item["deadline"], item["precision"], item["reason"],
                )
                for item in conflict["rejected"]
            )
            lines.append(
                '<div class="row"><div class="row-main"><span class="row-name">%s</span>'
                '<span class="row-meta">采用 %s</span></div>'
                '<div class="row-sub">未采纳：%s</div></div>' % (
                    esc(conflict["event_name"]),
                    esc("%s %s" % (adopted["notice_id"], adopted["deadline"])),
                    esc(rejected),
                )
            )
        parts.append("".join(lines))
    else:
        parts.append('<p class="empty">没有需要裁决的截止冲突。</p>')

    parts.append(
        '<p class="note">过滤 %d 条，未归并 %d 条。</p>'
        % (len(facts["filtered"]), len(facts["unmatched"]))
    )
    return "".join(parts)


def _plain(text, limit=600):
    """通知原文里常带 <table><tr><td>…… 直接显示就是一屏标签。
    这里只留字：去标签、压空白、截断。"""
    body = re.sub(r"<[^>]+>", " ", str(text or ""))
    body = re.sub(r"&nbsp;", " ", body)
    body = re.sub(r"\s+", " ", body).strip()
    if len(body) > limit:
        body = body[:limit].rstrip() + "…"
    return body


def raw_html(facts, notices, live=False):
    filtered = {item["notice_id"]: item for item in facts["filtered"]}
    unmatched = {item["notice_id"]: item for item in facts["unmatched"]}
    merged = {}
    for event in facts["events"]:
        for notice in event["notices"]:
            merged[notice["id"]] = event["name"]

    rows = []
    for notice in notices:
        notice_id = notice["id"]
        if notice_id in filtered:
            tag, tag_cls = "已过滤：%s" % filtered[notice_id]["reason"], "is-off"
        elif notice_id in unmatched:
            tag, tag_cls = "未归并：%s" % unmatched[notice_id]["reason"], "is-off"
        else:
            tag, tag_cls = "归并到：%s" % merged.get(notice_id, "未知"), "is-in"
        rows.append(
            '<div class="raw-item">'
            '<div class="raw-id">%s</div>'
            '<div class="raw-src"><b>%s</b><span>%s · %s</span></div>'
            '<div class="raw-tag %s">%s</div>'
            '<p class="raw-text">%s</p>'
            "</div>" % (
                esc(notice_id),
                esc(notice.get("source", "")),
                esc(notice.get("published", "")),
                esc(notice.get("channel", "")),
                tag_cls,
                esc(tag),
                esc(_plain(notice.get("raw", ""))),
            )
        )
    if not rows:
        return '<p class="empty">没有原文。</p>'
    return '<div class="raw-list">%s</div>' % "".join(rows)


SCORE_TARGET = 5.0

SCORE_RULES = [
    ("国家级", 10, 8, 6, 3),
    ("省级", 6, 4, 3, 1.5),
    ("校级", 3, 2, 1, 0.5),
    ("院级", 1.5, 1, 0.5, 0.5),
]

SCORE_HAVE = [("校级", 1)]          # 已拿到：校级三等奖（索引 2 = 三等）

SCORE_OTHERS = [
    ("志愿服务（每小时，上限 2）", 0.2),
    ("学生干部（一学年）", 1.0),
    ("论文 / 专利", 4.0),
]

BOARD_COLUMNS = ["科技", "学业", "实践", "证书"]

DIM_TO_COLUMN = {"能力": "科技", "学业": "学业", "经历": "实践", "资格": "证书", "意愿": "实践"}


def board_html(facts):
    """素材库：把有证据的条目做成可拖拽的分类板。

    只做前端内存态（刷新即复位）——静态单文件没有写盘能力，
    与其假装保存，不如明说"拖完刷新就还原，正式版会落库"。
    """
    entries = [e for e in (facts.get("positioning") or []) if e.get("status") == "evidenced"]
    cards = {name: [] for name in BOARD_COLUMNS}
    for entry in entries:
        if (entry.get("payload") or {}).get("kind") == "course":
            target = "学业"
        else:
            target = DIM_TO_COLUMN.get(entry.get("dim", ""), "实践")
        cards[target].append(entry)

    cols = []
    for name in BOARD_COLUMNS:
        items = "".join(
            '<div class="mcard" draggable="true" data-id="%s" data-col="%s">'
            '<div class="mt">%s</div><div class="ms">%s</div></div>'
            % (esc(e.get("id", "")), name, esc(e.get("claim") or e.get("field") or ""),
               esc("；".join(i.get("ref", "") for i in (e.get("evidence") or [])[:1]) or "—"))
            for e in cards[name]
        )
        cols.append(
            '<div class="mcol" data-col="%s"><div class="mhd">%s <span class="mc">%d</span></div>'
            '<div class="mdrop">%s</div></div>' % (name, name, len(cards[name]), items)
        )

    return """
<div class="board">
  <p class="board-tip">拖到别的分类试试 —— 演示版只在内存里改，刷新会还原。</p>
  <div class="board-row">%s</div>
</div>
<script>
(function(){
  var dragging = null;
  document.addEventListener('dragstart', function(e){
    var card = e.target.closest ? e.target.closest('.mcard') : null;
    if(!card) return;
    dragging = card; card.classList.add('drag');
  });
  document.addEventListener('dragend', function(e){
    var card = e.target.closest ? e.target.closest('.mcard') : null;
    if(card) card.classList.remove('drag');
    dragging = null;
    document.querySelectorAll('.mcol').forEach(function(c){ c.classList.remove('over'); });
  });
  document.querySelectorAll('.mcol').forEach(function(col){
    col.addEventListener('dragover', function(e){ e.preventDefault(); col.classList.add('over'); });
    col.addEventListener('dragleave', function(e){
      if(!col.contains(e.relatedTarget)) col.classList.remove('over');
    });
    col.addEventListener('drop', function(e){
      e.preventDefault();
      col.classList.remove('over');
      if(!dragging) return;
      var zone = col.querySelector('.mdrop');
      if(zone){ zone.appendChild(dragging); recount(); }
    });
  });
  function recount(){
    document.querySelectorAll('.mcol').forEach(function(col){
      var n = col.querySelectorAll('.mcard').length;
      col.querySelector('.mc').textContent = n;
    });
  }
})();
</script>
""" % "".join(cols)


def score_html():
    """综测加分：预设一套通用规则，只做"加分项累加 + 目标差距"。

    不碰加权成绩——那需要真实成绩单和学院权重，两天做不完也容易算错。
    但"还差 2.5 分该去拿什么"这个问题，这里能回答。
    """
    rows = []
    for i, (level, a, b, c, d) in enumerate(SCORE_RULES):
        for j, (label, value) in enumerate(zip(("一等", "二等", "三等", "参与"), (a, b, c, d))):
            bases = any(level == lv and j == idx for lv, idx in SCORE_HAVE)
            rows.append(
                '<div class="srow" data-v="%s" data-base="%s">'
                '<span class="sl">%s</span><span class="sv">0</span>'
                '<button type="button" class="sbtn sm">−</button>'
                '<button type="button" class="sbtn sp">＋</button></div>'
                % (value, 1 if bases else 0, esc(level + label))
            )
    others = "".join(
        '<div class="srow" data-v="%s" data-base="0">'
        '<span class="sl">%s</span><span class="sv">0</span>'
        '<button type="button" class="sbtn sm">−</button>'
        '<button type="button" class="sbtn sp">＋</button></div>' % (value, esc(name))
        for name, value in SCORE_OTHERS
    )
    return """
<div class="score">
  <div class="score-head">
    <div>当前加分 <b id="sc-have">0</b> 分
      <span class="score-dim">· 目标 <input id="sc-target" type="number" min="0" step="0.5" value="%s"> 分</span>
    </div>
    <div id="sc-gap" class="score-gap"></div>
  </div>
  <div class="slist">%s%s</div>
  <p class="score-note" id="sc-advice"></p>
</div>
<script>
(function(){
  var have = document.getElementById('sc-have');
  var gapEl = document.getElementById('sc-gap');
  var adv = document.getElementById('sc-advice');
  var targetEl = document.getElementById('sc-target');
  var list = document.querySelector('.slist');

  function allRows(){
    return Array.prototype.slice.call(document.querySelectorAll('.srow'));
  }
  function paint(row){
    var v = parseFloat(row.dataset.v);
    var n = parseInt(row.dataset.count || '0', 10);
    var got = Math.round(v * n * 100) / 100;
    var sv = row.querySelector('.sv');
    if(sv) sv.textContent = got > 0 ? '+' + got : '—';
  }
  function compute(){
    var total = 0;
    allRows().forEach(function(row){
      total += parseFloat(row.dataset.v) * parseInt(row.dataset.count || '0', 10);
    });
    total = Math.round(total * 100) / 100;
    have.textContent = total;

    var target = Math.max(0, parseFloat(targetEl.value || '0') || 0);
    var gap = Math.round((target - total) * 100) / 100;
    if(gap <= 0){
      gapEl.textContent = '已达标，超出 ' + (Math.round((-gap) * 100) / 100) + ' 分';
      adv.textContent = '加分够了。接下来别再加项目，把已有材料的证明补齐更划算。';
      return;
    }
    gapEl.textContent = '还差 ' + gap + ' 分';
    var options = [];
    allRows().forEach(function(row){
      var v = parseFloat(row.dataset.v);
      var n = parseInt(row.dataset.count || '0', 10);
      if(n === 0 && v >= gap) options.push(v);
    });
    options.sort(function(x, y){ return x - y; });
    adv.textContent = options.length
      ? '反推：再拿一个 +' + options[0] + ' 分的奖项就够了，不用等更高的级别。'
      : '反推：单个奖项补不上这个缺口，至少要两项叠加。';
  }
  function initRow(row){
    row.dataset.count = row.dataset.base === '1' ? '1' : '0';
    paint(row);
  }
  function walk(){
    allRows().forEach(function(row){
      if(row.dataset.ready) return;
      row.dataset.ready = '1';
      initRow(row);
    });
    compute();
  }

  // 规则库里解析出来的加分项，直接长进这张表
  window.addScoreRule = function(label, value){
    if(!list) return;
    var row = document.createElement('div');
    row.className = 'srow custom';
    row.setAttribute('data-v', value);
    row.setAttribute('data-base', '0');
    row.innerHTML = '<span class="sl"></span><span class="sv">0</span>' +
      '<button type="button" class="sbtn sm">\u2212</button>' +
      '<button type="button" class="sbtn sp">\uff0b</button>';
    row.querySelector('.sl').textContent = '自定义 \u00b7 ' + label;
    list.appendChild(row);
    initRow(row);
    compute();
  };

  if(list){
    list.addEventListener('click', function(e){
      var btn = e.target.closest ? e.target.closest('.sbtn') : null;
      if(!btn) return;
      var row = btn.closest('.srow');
      var n = parseInt(row.dataset.count || '0', 10);
      if(btn.classList.contains('sp')) row.dataset.count = String(n + 1);
      else if(n > 0) row.dataset.count = String(n - 1);
      paint(row); compute();
    });
  }
  if(targetEl) targetEl.addEventListener('input', compute);
  try { walk(); } catch (err) { /* 页面没打开综测页时不报错 */ }
})();
</script>
""" % (SCORE_TARGET, "".join(rows), others)


def perception_html(facts):
    """模型结合定位给出的判断：为什么相关、还差什么。构建期固化，页面不联网。"""
    path = BASE / "data" / "perception.json"
    if not path.exists():
        return ""
    data = json.loads(path.read_text("utf-8"))
    if not data:
        return ""

    names = {event["key"]: event["name"] for event in facts["events"]}
    cards = []
    for key, item in data.items():
        gaps = "".join(
            '<li><span class="pg-what">%s</span><span class="pg-because">因为 %s</span></li>'
            % (esc(gap.get("what", "")), esc(gap.get("because", "")))
            for gap in item.get("gaps") or []
        )
        gap_block = ('<ul class="pg-gaps">%s</ul>' % gaps) if gaps else '<p class="pg-none">这件事他不缺东西。</p>'
        cards.append(
            '<div class="pcard">'
            '<div class="pcard-head"><span class="pcard-name">%s</span>'
            '<span class="pcard-tag %s">%s</span></div>'
            '<p class="pcard-why">%s</p>%s</div>'
            % (esc(names.get(key, key)),
               "ok" if item.get("relevant") else "no",
               "与他相关" if item.get("relevant") else "与他无关",
               esc(item.get("why", "")),
               gap_block)
        )
    return (
        '<div class="perception">'
        '<div class="perception-h">模型怎么看这件事</div>'
        '<p class="perception-note">每一条判断都由模型结合你的定位生成，引用必须是原文逐字片段，'
        '对不上就整条丢弃。生成于构建期，页面不联网。</p>'
        '%s</div>' % "".join(cards)
    )


UND_STATUS = {
    "met": ("ok", "达标"),
    "unmet": ("no", "不达标"),
    "unknown": ("warn", "未知"),
    "absent": ("no", "定位表缺这类"),
}

# 卡片展开 / 检索轨迹展开：用按钮 + class，不用 <details>（页面结构约定）
UND_SCRIPT = """<script>(function(){
  var box = document.querySelector(".und");
  if (!box || box.dataset.wired) return;
  box.dataset.wired = "1";
  var cards = box.querySelectorAll(".ucard");
  if (cards.length) cards[0].classList.add("is-open");
  box.addEventListener("click", function(e){
    if (!e.target.closest) return;
    var sum = e.target.closest(".uc-sum");
    if (sum) {
      var card = sum.parentNode;
      var open = card.classList.toggle("is-open");
      sum.setAttribute("aria-expanded", open ? "true" : "false");
      return;
    }
    var toggle = e.target.closest(".utr-toggle");
    if (toggle) toggle.parentNode.classList.toggle("is-open");
  });
})();</script>"""


LANES_ALL = ("今天", "本周", "可延后", "等待前置")


def apply_action_overrides(facts, overrides):
    """人工改名 / 挪泳道：只改展示与泳道归属，不碰分数与依赖。"""
    edits = (overrides or {}).get("actions") or {}
    if not edits:
        return facts
    for action in facts.get("actions") or []:
        patch = edits.get(action.get("id"))
        if not patch:
            continue
        if isinstance(patch.get("name"), str) and patch["name"].strip():
            action["name"] = patch["name"].strip()[:40]
        lane = patch.get("lane")
        if lane in LANES_ALL and lane != action.get("lane"):
            action["lane"] = lane
        action["adjusted"] = True
    lanes = {lane: 0 for lane in LANES_ALL}
    for action in facts.get("actions") or []:
        lanes[action["lane"]] = lanes.get(action["lane"], 0) + 1
    facts["lanes"] = lanes
    return facts


def load_marks():
    path = BASE / "data" / "marks.json"
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text("utf-8"))
        marks = data.get("marks") if isinstance(data, dict) else None
    except (OSError, ValueError):
        return {}
    return marks if isinstance(marks, dict) else {}


def apply_marks(facts, marks):
    """已完成/已放弃的动作从事实里摘掉——首屏、泳道、计数、巡检一起变。"""
    if not marks:
        return facts
    keep = []
    for action in facts.get("actions") or []:
        state = marks.get(action["id"], marks.get(slug(action["id"])))
        if isinstance(state, dict):
            state = state.get("state")
        if state in ("done", "dropped", "skip"):
            continue
        keep.append(action)
    if len(keep) == len(facts.get("actions") or []):
        return facts
    facts["actions"] = keep
    lanes = {"今天": 0, "本周": 0, "可延后": 0, "等待前置": 0}
    for action in keep:
        lanes[action["lane"]] = lanes.get(action["lane"], 0) + 1
    facts["lanes"] = lanes
    facts["counts"]["动作"] = len(keep)
    return facts


def load_overrides():
    """人工更正：截止时间与排程调整。文件不存在就是空。"""
    path = BASE / "data" / "overrides.json"
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def load_understanding():
    # 云端优先：配了 OBS 就取 understanding.json，取不到回退本地；默认离线走原逻辑
    data = cloudstore.fetch_json("understanding.json", local_root=BASE / "data")
    if data is not None:
        return data
    path = BASE / "data" / "understanding.json"
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text("utf-8"))
    except ValueError:
        return None


def understanding_html(facts):
    """理解层产物：每个任务一张深解卡 + 检索轨迹。没有产物时退回旧的感知块。"""
    data = load_understanding()
    tasks = list(((data or {}).get("tasks") or {}).values())
    if not tasks:
        return perception_html(facts)

    stats = data.get("stats") or {}
    driver = data.get("driver") or {}
    mode = "码道 · 在线，运行时自己决定查什么、什么时候停" if driver.get("kind") == "llm" \
        else "规则 · 离线，按固定角度顺序检索"
    cards = "".join(understanding_card(task) for task in tasks)
    # 第一张默认展开：不依赖 JS 也能看到一张完整的卡
    cards = cards.replace('<div class="ucard"><button type="button" class="uc-sum" aria-expanded="false">',
                          '<div class="ucard is-open"><button type="button" class="uc-sum" aria-expanded="true">', 1)
    return (
        '<div class="perception und">'
        '<div class="perception-h">模型怎么理解这件事'
        '<span class="und-driver">%s</span></div>'
        '<p class="perception-note">理解不是一次总结：先查规则解析，再查成功案例，再查经验行动流；'
        '三类都没有才找同类任务类比。每张卡下面留着它的检索轨迹，引用对不上知识库的整条丢弃。</p>'
        '<div class="und-stats">'
        '<span>%d 个任务</span><span>%d 轮检索</span><span>%d 条引用</span>'
        '<span>拒收 %d 条</span><span>证据充分 %d · 部分 %d</span>'
        '</div>'
        '<p class="und-mode">每轮只补六个问句里的一个（是什么／谁能做／要交什么／什么顺序／什么时候／最容易死在哪），'
        '六个都答上才收工；答不上的不猜，写成"还缺什么证据、从哪拿"。</p>%s%s</div>'
        % (
            esc(mode),
            stats.get("tasks", len(tasks)), stats.get("rounds", 0), stats.get("citations", 0),
            stats.get("rejected", 0), stats.get("sufficient", 0), stats.get("partial", 0),
            cards, UND_SCRIPT,
        )
    )


def understanding_card(task):
    status = task.get("status") or "partial"
    badge, cls = ("证据充分", "ok") if status == "sufficient" else ("部分证据", "warn")
    body = ['<p class="uc-what">%s</p>' % esc(task.get("what") or "")]

    if task.get("rules"):
        rows = []
        for rule in task["rules"]:
            extra = ""
            if rule.get("check"):
                extra += '<p class="uc-sub"><b>怎么核</b>%s</p>' % esc(rule.get("check"))
            if rule.get("edge"):
                extra += '<p class="uc-sub"><b>边界</b>%s</p>' % esc(rule.get("edge"))
            rows.append('<div class="uc-rule"><q>%s</q><p>%s</p>%s</div>'
                        % (esc(rule.get("quote")), esc(rule.get("text")), extra))
        body.append('<div class="uc-sec"><h4>硬规则（逐字引自通知）</h4>%s</div>' % "".join(rows))

    if task.get("cases"):
        rows = []
        for case in task["cases"]:
            rows.append('<div class="uc-case"><p>%s</p><span class="uc-src">%s</span></div>'
                        % (esc(case.get("text")), esc(case.get("evidence_level") or "")))
        body.append('<div class="uc-sec"><h4>做成过的人怎么做</h4>%s</div>' % "".join(rows))

    flow = task.get("flow")
    if flow and flow.get("steps"):
        steps = "".join(
            '<li><span class="uf-when">%s</span><span class="uf-do">%s</span>'
            '<em class="uf-art">%s</em></li>'
            % (esc(step.get("when")), esc(step.get("do")), esc(step.get("artifact")))
            for step in flow["steps"]
        )
        body.append('<div class="uc-sec"><h4>行动流 · %s</h4><ol class="uc-flow">%s</ol></div>'
                    % (esc(flow.get("title")), steps))

    if task.get("pitfalls"):
        rows = []
        for pitfall in task["pitfalls"]:
            extra = ""
            if pitfall.get("signal"):
                extra += '<p class="uc-sub"><b>信号</b>%s</p>' % esc(pitfall.get("signal"))
            if pitfall.get("avoid"):
                extra += '<p class="uc-sub"><b>绕开</b>%s</p>' % esc(pitfall.get("avoid"))
            rows.append('<div class="uc-pit"><b>%s</b><p>%s</p>%s</div>'
                        % (esc(pitfall.get("title")), esc(pitfall.get("text")), extra))
        body.append('<div class="uc-sec"><h4>最容易死在哪</h4>%s</div>' % "".join(rows))

    analog = task.get("analog")
    if analog:
        def items(values):
            return "".join("<li>%s</li>" % esc(value) for value in values or [])

        body.append(
            '<div class="uc-sec uc-analog"><h4>没有直接案例，用同类任务类比</h4>'
            '<p class="uc-bridge">借自「%s」：%s</p>'
            '<div class="uc-tri"><div><b>共性行为</b><ul>%s</ul></div>'
            '<div><b>共性规则</b><ul>%s</ul></div>'
            '<div><b>共性挑战</b><ul>%s</ul></div></div></div>'
            % (esc(analog.get("bridge_from")), esc(analog.get("why")),
               items(analog.get("behavior")), items(analog.get("rule")), items(analog.get("challenge")))
        )

    link = task.get("link") or {}
    fields = link.get("fields") or []
    if fields:
        chips = []
        for item in fields:
            tone, text = UND_STATUS.get(item.get("status"), ("warn", item.get("status")))
            chips.append(
                '<div class="uf uf-%s"><div class="uf-top"><b>%s</b><span class="uf-badge">%s</span></div>'
                '<p class="uf-now">%s</p><p class="uf-need">门槛 %s</p>%s</div>'
                % (tone, esc(item.get("label")), esc(text), esc(item.get("now")), esc(item.get("need")),
                   ('<p class="uf-advice">%s</p>' % esc(item.get("advice"))) if item.get("advice") else "")
            )
        body.append('<div class="uc-sec"><h4>对你的定位：这件事卡在哪一步</h4>'
                    '<div class="uc-fields">%s</div></div>' % "".join(chips))

    buckets = []
    for label, key, tone in (("已有能用", "have", "ok"), ("自述没材料", "partial", "warn"), ("缺证据", "missing", "no")):
        values = link.get(key) or []
        if values:
            buckets.append('<div class="uc-bucket uc-bucket-%s"><b>%s</b><ul>%s</ul></div>'
                           % (tone, label, "".join("<li><code>%s</code> %s</li>"
                                                   % (esc(item.get("id")), esc(item.get("claim")))
                                                   for item in values)))
    if buckets:
        body.append('<div class="uc-sec"><h4>定位表里与这件事有关的条目</h4>'
                    '<div class="uc-buckets">%s</div></div>' % "".join(buckets))
    if link.get("leverage"):
        body.append('<p class="uc-leverage">%s</p>' % esc(link.get("leverage")))
    if link.get("suggested"):
        body.append(
            '<div class="uc-sec uc-suggest"><h4>建议补进定位表</h4><ul>%s</ul></div>'
            % "".join('<li><b>%s</b>：%s</li>' % (esc(item.get("claim")), esc(item.get("why")))
                      for item in link["suggested"])
        )

    rounds = task.get("rounds") or []
    if rounds:
        trace = []
        for item in rounds:
            if item.get("final"):
                trace.append('<li class="utr-final"><b>第 %s 轮 · 收工</b>%s<span class="utr-cov">覆盖 %d/6</span></li>'
                             % (esc(item.get("n")), esc(item.get("thought") or ""),
                                sum((item.get("coverage") or {}).values())))
                continue
            label = "自动补搜 %s" % esc((item.get("kinds") or ["?"])[0]) if item.get("auto") \
                else "补 %s" % esc(item.get("question") or "-")
            trace.append('<li><b>第 %s 轮 · %s</b><span class="utr-q">查「%s」</span>'
                         '<span class="utr-hit">命中 %d 条</span><span class="utr-cov">覆盖 %d/6</span>'
                         '<p class="utr-thought">%s</p></li>'
                         % (esc(item.get("n")), label, esc(item.get("query")),
                            len(item.get("hits") or []), sum((item.get("coverage") or {}).values()),
                            esc(item.get("thought") or "")))
        body.append('<div class="utrace"><button type="button" class="utr-toggle">'
                    '看它怎么查的 · %d 轮检索</button><ol>%s</ol></div>'
                    % (len(rounds), "".join(trace)))

    return ('<div class="ucard"><button type="button" class="uc-sum" aria-expanded="false">'
            '<span class="uc-name">%s</span><span class="uc-badge %s">%s</span>'
            '<span class="uc-due">%s</span></button>'
            '<div class="uc-body">%s</div></div>'
            % (esc(task.get("name")), cls, badge, esc(task.get("deadline")), "".join(body)))


BRIEF_TAG_CLASS = {"止损": "stop", "到期": "due", "可翻转": "flip", "被卡住": "blocked"}


def brief_html(facts):
    """今天值得你看一眼的几件事：止损 / 到期 / 可翻转。"""
    try:
        items = insight.brief(facts)
    except Exception as exc:
        return '<div class="brief brief-in-agent"><div class="brief-h">今天值得你看一眼</div>' \
               '<p class="note">算不出来：%s</p></div>' % esc(str(exc))
    if not items:
        return ""
    rows = "".join(
        '<li%s><span class="brief-tag %s">%s</span>'
        '<span class="brief-t"><b>%s</b>%s</span>%s</li>'
        % ((' data-brief="%s"' % esc(slug(item["action"]))) if item.get("action") else "",
           BRIEF_TAG_CLASS.get(item["tag"], ""), esc(item["tag"]),
           esc(item["text"]),
           ('<span class="brief-d">%s</span>' % esc(item["detail"])) if item.get("detail") else "",
           ('<button type="button" class="brief-go" data-go="%s">去做</button>'
            % esc(slug(item["action"]))) if item.get("action") else "")
        for item in items
    )
    return ('<div class="brief brief-in-agent"><div class="brief-h">今天值得你看一眼</div>'
            '<ul class="brief-list">%s</ul></div>' % rows)


def stopline_html(facts):
    """止损线：最晚什么时候必须转向。判定之外的一层提醒。"""
    try:
        lines = insight.stoplines(facts)
    except Exception as exc:
        return ""
    if not lines:
        return ""
    tone = {"止损": "bad", "今天止损": "bad", "已过止损": "bad", "无硬截止": "muted"}
    rows = []
    for line in lines:
        klass = tone.get(line["state"], "ok")
        rows.append(
            '<tr><td>%s</td><td><span class="stop-date %s">%s</span></td>'
            '<td>%s</td><td>%s</td></tr>'
            % (esc(line["name"]), klass, esc(line["stop_display"]),
               esc(line["state"]), esc(line["note"]))
        )
    return ('<div class="lsec stopline"><h3>止损线</h3>'
            '<p class="note">不是判定，是提醒：到了这天还没解开缺口，就别再等。</p>'
            '<table class="stop-table"><thead><tr><th>事件</th><th>最晚决定</th>'
            '<th>状态</th><th>依据</th></tr></thead><tbody>%s</tbody></table></div>'
            % "".join(rows))


# 渲染时用的数据目录：默认项目自带 data/，服务端会传自己那份（测试/搬家都不怕）
_DATA_DIR = None


def _data_dir():
    return Path(_DATA_DIR) if _DATA_DIR else (BASE / "data")


def identity_strip_html(facts, data_dir=None, live=True):
    """Identity and its existing vote count for the habit dashboard."""
    import identity

    data_dir = data_dir or _data_dir()
    clock = facts["clock"]
    statement = identity.effective(facts.get("positioning") or [], data_dir)
    votes = identity.votes(data_dir, clock, days=7)["total"]
    editor = ""
    if live:
        editor = (
            '<details class="ah-identity"><summary>%s</summary>'
            '<form class="ah-form" data-ah-form="identity">'
            '<label>我想成为<input name="statement" required minlength="4" maxlength="100" value="%s" '
            'placeholder="例如 能按时交付的人"></label><button type="submit">保存身份</button></form></details>'
        ) % ("编辑身份" if statement else "设定身份", esc(statement or ""))
    head = ('<span class="idbar-k">我想成为</span> <strong>%s</strong>' % esc(statement)
            if statement else '<span class="note">从一句想成为的人开始。</span>')
    return '<div class="idbar">%s<span class="idbar-v">最近 7 天 <b>%d</b> 票</span></div>%s' % (head, votes, editor)


def notify_line_html():
    """提醒回看：最近三条，一行说完（队友 notify.py 落盘的 data/notifications.json）。"""
    try:
        import notify as _notify
        items = (_notify.load(_data_dir()) or {}).get("items") or []
    except Exception:
        return ""
    items = items[-3:]
    if not items:
        return ""
    parts = []
    for item in reversed(items):
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        parts.append('<span class="ntline-i"><b>%s</b>%s</span>'
                     % (esc(item.get("slot") or "提醒"), esc(text)))
    if not parts:
        return ""
    return '<p class="ntline"><span class="ntline-k">提醒</span>%s</p>' % "".join(parts)


class _DataApp:
    """explore / habits 这些模块要一个「有 .data 的对象」，构建期给个最小壳子。"""

    def __init__(self, data_dir):
        self.data = Path(data_dir)


def habit_cue(habit):
    anchor = habit.get("anchor") or ""
    if anchor:
        return anchor if anchor.endswith("后") else f"在{anchor}之后"
    return f'{habit["start"]} 开始' if habit.get("start") else ""


def habit_button(habit, caption, mode, done=True, live=True):
    label = f'{caption} · {habit["name"]}'
    return ('<button type="button" data-ah-toggle="%s" aria-label="%s" aria-pressed="%s" '
            'data-ah-mode="%s" data-ah-done="%s"%s>%s</button>') % (
                esc(habit["id"]), esc(label), "true" if habit["done"] else "false",
                mode, "true" if done else "false", "" if live else " disabled", esc(caption))


def habit_reference(habit, refs):
    linked = habit.get("positioning_id")
    if not linked:
        return ""
    ref = refs.get(linked)
    if not ref:
        return '<p class="note">关联的定位条目已移除，可以重新选择。</p>'
    return '<p class="ah-source">关联定位 · %s <span>%s</span></p>' % (esc(ref["claim"]), esc(ref["status"]))


def habit_minutes(habit):
    try:
        return max(1, min(60, int(habit.get("minutes") or 2)))
    except (ValueError, TypeError):
        return 2


def habit_focus(habit, refs, live, total):
    if not habit:
        if total:
            return '<div class="ah-focus"><h3>今天的习惯已记录</h3><p>收工时，记下一件值得明天重复的做法。</p></div>'
        return '<div class="ah-focus"><h3>先选一个想养成的习惯</h3><p>从一件已经在做的事接起，把第一步缩到两分钟。</p></div>'
    starter = habit.get("starter") or (habit["name"] if habit_minutes(habit) <= 2 else "把这件事先做两分钟")
    full_minutes = habit_minutes(habit)
    cue = habit_cue(habit)
    prepare = habit.get("prepare")
    reward = habit.get("reward")
    buttons = (habit_button(habit, "完成起步版", "starter", live=live)
               + habit_button(habit, "完成完整版", "full", live=live))
    return (
        '<div class="ah-focus"><div class="ah-focus-label">今天先做一小步</div>'
        '<h3>%s</h3><p class="ah-cue">%s</p><p class="ah-starter">%s</p>'
        '<p class="note">完整版 · %s 分钟</p>%s%s%s<div class="ah-controls">%s</div></div>'
        % (esc(habit["name"]), esc(cue), esc(starter), esc(str(full_minutes)),
           '<p class="note">先准备 · %s</p>' % esc(prepare) if prepare else "",
           '<p class="note">完成后 · %s</p>' % esc(reward) if reward else "",
           habit_reference(habit, refs), buttons)
    )


def atomic_habits_html(facts, data_dir=None, live=True):
    """A focused habits workspace backed by canonical positioning and execution data."""
    import atomic_habits

    data_dir = data_dir or _data_dir()
    view = atomic_habits.dashboard(_DataApp(data_dir), facts["clock"])
    shared = atomic_habits.perception(data_dir, facts, view)
    refs = shared["references"]
    habits, focus, reviewed = view["habits"], view["focus"], view["review"]
    done = sum(item["done"] for item in habits)
    carry = view["yesterday"].get("tomorrow")
    draft = esc(json.dumps(reviewed, ensure_ascii=False))
    rows = []
    for item in habits:
        if focus and item["id"] == focus["id"]:
            continue
        label = {"starter": "已做起步版", "full": "已完成"}.get(item["checkin"], "待完成")
        if item["done"]:
            buttons = habit_button(item, "撤销打卡", "full", done=False, live=live)
            if item["checkin"] == "starter":
                buttons += habit_button(item, "完成完整版", "full", live=live)
        else:
            buttons = (habit_button(item, "完成起步版", "starter", live=live)
                       + habit_button(item, "完成完整版", "full", live=live))
        rows.append('<li class="ah-habit"><div><strong>%s</strong><small>%s</small>%s</div>'
                    '<div class="ah-controls">%s</div></li>' % (
                        esc(item["name"]), esc(" · ".join(filter(None, (label, habit_cue(item))))),
                        habit_reference(item, refs), buttons))
    checklist = ('<details class="ah-other"><summary>其他习惯与已完成记录</summary><ul class="ah-list">%s</ul></details>'
                 % "".join(rows)) if rows else ""
    days = "".join('<li><time datetime="%s">%s</time><span>%d 次打卡%s</span></li>' %
                   (x["date"], x["date"][5:].replace("-", "/"), x["checks"], " · 已复盘" if x["reviewed"] else "")
                   for x in view["week"])
    manage = ""
    if live:
        entries = []
        for item in view["all_habits"]:
            paused = item.get("paused")
            entries.append(
                '<details class="ah-manage-item"><summary>%s%s</summary>%s'
                '<button type="button" data-ah-state="%s" data-ah-id="%s">%s</button></details>' % (
                    esc(item["name"]), "（已暂停）" if paused else "",
                    atomic_habit_form(refs, item), "resume" if paused else "pause", esc(item["id"]),
                    "恢复习惯" if paused else "暂停习惯"))
        manage = ('<details id="ah-manage" class="ah-manage"%s><summary>设定或调整习惯</summary>%s%s%s</details>' %
                  (" open" if not view["all_habits"] else "", atomic_habit_form(refs),
                   "".join(entries), explore_cta_html()))
    shared_items = []
    if shared["last_class"]:
        shared_items.append(f'<li>课表 · 今天最后一节课到 {esc(shared["last_class"])}</li>')
    if shared["today_task"]:
        shared_items.append(f'<li>记事本 · {esc(shared["today_task"])}</li>')
    shared_list = '<ul>%s</ul>' % "".join(shared_items) if shared_items else ""
    context_html = (
        '<details class="ah-context"><summary>先手参考了什么</summary>%s'
        '<p class="note">身份、习惯和复盘都在同一份个人记录里。'
        '习惯关联的定位条目可回到定位页核对，助手也会读取执行记录。</p>'
        '<button type="button" data-ah-view="page-position">查看我的定位</button></details>'
    ) % shared_list
    return (
        '<section class="layer atomic-habits" id="atomic-habits" aria-labelledby="ah-title" data-review="%s" '
        'data-habit-count="%d" data-done-count="%d" data-live="%s">'
        '<h2 id="ah-title">原子习惯</h2>%s%s'
        '<div class="ah-today" id="id-routine"><p class="ah-progress">今天的小习惯 · %d / %d</p>%s%s</div>%s'
        '<div class="ah-review"><div><h4>今日收工</h4><p class="note ah-review-note">%s</p></div>'
        '<button type="button" id="review-open" class="review-btn" aria-haspopup="dialog" aria-controls="review-mask">%s</button></div>'
        '<details class="ah-week"><summary>最近 7 天 · %d 次打卡 · %d 天复盘</summary><ul>%s</ul>%s</details>%s</section>'
        % (draft, len(habits), done, "true" if live else "false", identity_strip_html(facts, data_dir, live=live),
           '<p class="ah-carry"><strong>昨天为今天留的一步</strong> %s</p>' % esc(carry) if carry else "",
           done, len(habits), habit_focus(focus, refs, live, len(habits)), checklist, manage,
           esc("明天试试 " + reviewed["tomorrow"] if reviewed.get("tomorrow") else
               "记一件做成的事，再给明天留一个小调整。"),
           "编辑今日复盘" if reviewed else "收工复盘", shared["checked"], shared["reviewed"], days,
           atomic_habit_time_html(data_dir), context_html)
    )


def atomic_habit_time_html(data_dir):
    records = load_timegrid(data_dir)
    slots = timetable.load(data_dir / "timetable.json").get("slots") or []
    totals = timegrid.summary(timegrid.build_grid(slots, [], records))["minutes"]
    return ('<div class="wk-row" aria-label="已记录时间">'
            '<span>正事 <b>%d</b>h</span><span>休息 <b>%d</b>h</span><span>浪费 <b>%d</b>h</span></div>'
            % tuple(totals.get(kind, 0) // 60 for kind in ("task", "rest", "waste")))


def atomic_habit_form(refs, item=None):
    data = item or {}
    form_id = data.get("id") or ""
    selected = data.get("positioning_id") or ""
    options = "".join('<option value="%s"%s>%s · %s</option>' % (
        esc(key), " selected" if key == selected else "", esc(ref["claim"]), esc(ref["status"]))
        for key, ref in refs.items())
    if selected and selected not in refs:
        options += '<option value="%s" selected>原定位条目已移除</option>' % esc(selected)
    optional = (
        '<details class="ah-options"><summary>设置环境、奖励或关联定位</summary>'
        '<label>先准备什么<input name="prepare" maxlength="60" value="%s" placeholder="把错题本放在桌上"></label>'
        '<label>做完以后<input name="reward" maxlength="60" value="%s" placeholder="喝一口喜欢的茶"></label>'
        '<label>关联定位<select name="positioning_id"><option value="">暂不关联</option>%s</select></label>'
        '</details>'
    ) % (esc(data.get("prepare") or ""), esc(data.get("reward") or ""), options)
    return (
        '<form class="ah-form" data-ah-form="%s" data-ah-id="%s">'
        '<label>完整动作<input name="name" required maxlength="60" value="%s" placeholder="例如 复习一页错题"></label>'
        '<label>接在什么之后<input name="anchor" required maxlength="60" value="%s" placeholder="例如 晚饭收好餐具"></label>'
        '<label>两分钟起步<input name="starter" required maxlength="60" value="%s" placeholder="例如 打开错题本"></label>'
        '<label>完整版分钟<input name="minutes" type="number" required min="1" max="60" value="%s"></label>%s'
        '<button type="submit">%s</button></form>' %
        ("edit" if form_id else "add", esc(form_id), esc(data.get("name") or ""), esc(data.get("anchor") or ""),
         esc(data.get("starter") or (data.get("name") or "" if habit_minutes(data) <= 2 else "")),
         esc(str(habit_minutes(data))), optional, "保存修改" if form_id else "添加习惯")
    )


def protect_html(facts):
    """保护块：这段时间不排事。加一条用自然语言，撞了日程会标出来。"""
    try:
        import protect as _protect
        blocks = (_protect.load(_data_dir()) or {}).get("blocks") or []
    except Exception:
        return ""

    rows = []
    for block in blocks:
        try:
            day = int(block.get("day") or 1)
        except (TypeError, ValueError):
            day = 1
        rows.append(
            '<li class="prot-b" data-protect-id="%s">'
            '<span class="prot-when">周%s %s–%s</span>'
            '<span class="prot-label">%s</span>'
            '<button type="button" class="prot-del" title="去掉这一块">去掉</button></li>'
            % (esc(block.get("id") or ""), "一二三四五六日"[max(0, min(6, day - 1))],
               esc(block.get("start") or ""), esc(block.get("end") or ""),
               esc(block.get("label") or "专注"))
        )
    if not rows:
        rows.append('<li class="prot-empty">还没有保护块。写一条，比如「周三 19:00-21:00 专注」。</li>')

    return (
        '<div class="protect-box">'
        '<div class="protect-h"><b>保护块</b>'
        '<span class="note">这段时间不排事；写一句话就能加</span></div>'
        '<ul class="prot-list">%s</ul>'
        '<div class="prot-add">'
        '<input type="text" id="prot-text" placeholder="周三 19:00-21:00 专注" '
        'maxlength="40" autocomplete="off">'
        '<button type="button" id="pr-add">加一块</button>'
        '<span class="note" id="prot-msg"></span>'
        '</div></div>'
    ) % "".join(rows)


def agent_win_html(facts):
    """输出窗：它想让你先知道的 3–4 条（全部从事实里数出来，不调模型）。"""
    try:
        import agent_notes as _notes
        notes = _notes.deterministic(facts, _data_dir()) or []
    except Exception:
        return ""
    if not notes:
        return ""
    items = "".join("<li>%s</li>" % esc(str(n)) for n in notes[:4])
    return ('<div class="agentwin"><h3>它想让你先知道</h3>'
            '<p class="note">从通知和定位里数出来的，不是模型编的；只换说法时才用模型。</p>'
            '<ol class="aw-list">%s</ol></div>' % items)


def profile_blocks_html(facts):
    """画像六块：想去哪 / 是什么样的人 / 时间与精力 / 执行模式 / 压力与状态 / 资源与证据。"""
    try:
        import profile as _profile
        prof = _profile.build(facts.get("positioning") or [], facts, _data_dir())
    except Exception:
        return ""
    sections = prof.get("sections") or []
    if not sections:
        return ""
    cards = "".join(
        '<div class="pf-b"><div class="pf-t">%s</div><p class="pf-x">%s</p></div>'
        % (esc(sec.get("title") or ""), esc(sec.get("text") or ""))
        for sec in sections[:6]
    )
    foot = "生成于 %s" % esc(prof.get("generated_at") or "")
    return ('<div class="lsec prof"><h3>它眼里的你</h3>'
            '<p class="note">六块只摊事实：算得出来的写数字，没聊过的就写「还没聊过」。</p>'
            '<div class="pf-grid">%s</div><p class="pf-foot">%s</p></div>' % (cards, foot))


def year_html(facts):
    """年历：12 个月的密度 + 最近几件按日期排的事 + 和日历文件同步。"""
    try:
        import yearplan as _year
        from datetime import date as _date
        data_dir = _data_dir()
        clock = str(facts.get("clock") or "2026-11-14T14:30")
        year = int(clock[:4])
        month_now = int(clock[5:7])
        counts = _year.month_counts(data_dir, year) or {}
        upcoming = _year.upcoming(data_dir, clock, 120) or []
        all_events = (_year.load(data_dir) or {}).get("events") or []
        this_year = len([e for e in all_events if str(e.get("date") or "").startswith(str(year))])
    except Exception:
        return ""

    total = sum(int(v or 0) for v in counts.values())
    later = len(all_events) - this_year
    peak = max([int(v or 0) for v in counts.values()] + [1])
    chips = []
    for month in range(1, 13):
        n = int(counts.get(month) or 0)
        h = 3 + round(21 * (n / peak)) if n else 2
        zero = "" if n else ' data-zero="1"'
        chips.append(
            '<span class="yr-m%s" title="%d 月 · %d 件">'
            '<i style="height:%dpx"%s></i><b>%d</b></span>'
            % (" on" if month == month_now else "", month, n, h, zero, month)
        )

    rows = []
    names = "一二三四五六日"
    for item in upcoming[:4]:
        day = str(item.get("date") or "")
        try:
            wd = names[_date.fromisoformat(day).weekday()]
        except Exception:
            wd = ""
        when = day[5:] if day else ""
        if wd:
            when += " 周" + wd
        span = ""
        if item.get("start") or item.get("end"):
            span = " %s–%s" % (item.get("start") or "", item.get("end") or "")
        rows.append(
            '<li class="yr-row" data-year-id="%s">'
            '<span class="yr-when">%s%s</span><span class="yr-title">%s</span>'
            '<button type="button" class="yr-del" title="去掉这一件">去掉</button></li>'
            % (esc(item.get("id") or ""), esc(when), esc(span), esc(item.get("title") or ""))
        )
    if not rows:
        rows.append('<li class="yr-empty">还没有按日期排的事。写一条，比如「2026-11-20 19:00-20:00 建模报名」。</li>')

    later_text = ("，后面还有 %d 件" % later) if later else ""
    return (
        '<div class="lsec year"><h3>年历</h3>'
        '<p class="note">%d 年 %d 件%s；柱子是每个月的密度，亮的是本月。</p>'
        '<div class="yr-chips">%s</div>'
        '<ul class="yr-list">%s</ul>'
        '<div class="yr-add">'
        '<input type="text" id="yr-text" maxlength="60" autocomplete="off" '
        'placeholder="2026-11-20 19:00-20:00 建模报名">'
        '<button type="button" id="yp-add">排进去</button>'
        '<span class="note" id="yr-msg"></span></div>'
        '<div class="yr-sync">'
        '<button type="button" id="ics-sync">和日历文件同步</button>'
        '<label class="yr-import">导入 .ics'
        '<input type="file" id="ics-import" accept=".ics,text/calendar" hidden></label>'
        '<span class="note">导出 <code>data/先手日历.ics</code>，拖进手机日历就能看；'
        '外部改了再点一次会拉回来</span>'
        '<span class="note" id="yr-sync-msg"></span></div></div>'
    ) % (year, total, later_text, "".join(chips), "".join(rows))


def memory_panel_html(facts):
    """它记得的你：定位条目 / 习惯，每条都能忘掉；末尾给「导出备份」。

    只列「能删且删了不致命」的两类；种子规则（events 里非 learn_ 的）单独只读展示。
    """
    try:
        import json as _json
        data_dir = _data_dir()
        entries = facts.get("positioning") or []
        habits = []
        try:
            habits = (_json.loads((data_dir / "habits.json").read_text("utf-8")).get("habits") or [])
        except (OSError, ValueError):
            habits = []
    except Exception:
        return ""

    dims = {}
    rows = []
    for entry in entries:
        dim = str(entry.get("dim") or "其他")
        dims[dim] = dims.get(dim, 0) + 1
        status = {"evidenced": "有证据", "self_reported": "自述"}.get(
            str(entry.get("status") or ""), "缺证据")
        rows.append(
            '<li class="mem-row" data-mem="pos:%s">'
            '<span class="mem-k">%s</span><span class="mem-v">%s</span>'
            '<span class="mem-note">%s</span>'
            '<button type="button" class="mem-del" data-forget="pos:%s">忘掉</button></li>'
            % (esc(entry.get("id") or ""), esc(dim), esc(entry.get("claim") or ""),
               esc(status), esc(entry.get("id") or ""))
        )
    for habit in habits[:12]:
        days = habit.get("days") or []
        names = "一二三四五六日"
        when = "".join(names[d - 1] for d in days if isinstance(d, int) and 1 <= d <= 7)
        rows.append(
            '<li class="mem-row" data-mem="habit:%s">'
            '<span class="mem-k">习惯</span><span class="mem-v">%s</span>'
            '<span class="mem-note">%s %s</span>'
            '<button type="button" class="mem-del" data-forget="habit:%s">忘掉</button></li>'
            % (esc(habit.get("id") or ""), esc(habit.get("name") or ""),
               esc(when), esc(habit.get("start") or ""), esc(habit.get("id") or ""))
        )
    if not rows:
        rows.append('<li class="mem-empty">还没有可忘的东西。</li>')

    summary = "、".join("%s %d 条" % (k, v) for k, v in dims.items()) or "定位 0 条"

    # 只读的三组：身份 / 目标 / 经验（队友记忆页里也有；这两类不提供删除）
    extra = []
    try:
        import json as _j
        import identity as _identity
        data_dir = _data_dir()
        ident = _j.loads((data_dir / "identity.json").read_text("utf-8")) if (data_dir / "identity.json").exists() else {}
        statement = str(ident.get("statement") or "").strip()
        if statement:
            try:
                votes = _identity.votes(data_dir, str(facts.get("clock")), days=7)["total"]
            except Exception:
                votes = 0
            extra.append('<li class="mem-row"><span class="mem-k">身份</span>'
                         '<span class="mem-v">%s</span>'
                         '<span class="mem-note">本周 %d 票</span></li>'
                         % (esc(statement), int(votes or 0)))
    except Exception:
        pass
    try:
        import json as _j
        data_dir = _data_dir()
        goals = []
        if (data_dir / "goals.json").exists():
            goals = (_j.loads((data_dir / "goals.json").read_text("utf-8")) or {}).get("goals") or []
        for goal in goals[:4]:
            extra.append('<li class="mem-row"><span class="mem-k">目标</span>'
                         '<span class="mem-v">%s</span>'
                         '<span class="mem-note">%s</span></li>'
                         % (esc(goal.get("statement") or ""),
                            esc((goal.get("created") or "").replace("T", " ")[:16])))
    except Exception:
        pass
    try:
        import json as _j
        data_dir = _data_dir()
        episodes = []
        if (data_dir / "episodes.json").exists():
            loaded = _j.loads((data_dir / "episodes.json").read_text("utf-8"))
            episodes = loaded if isinstance(loaded, list) else (loaded.get("episodes") or [])
        for item in episodes[-3:]:
            if not isinstance(item, dict):
                continue
            extra.append('<li class="mem-row"><span class="mem-k">经验</span>'
                         '<span class="mem-v">%s</span>'
                         '<span class="mem-note">%s</span></li>'
                         % (esc(item.get("request") or ""),
                            esc(str(item.get("at") or "").replace("T", " ")[:16])))
    except Exception:
        pass
    extra_html = ""
    if extra:
        extra_html = ('<ul class="mem-list mem-extra">%s</ul>' % "".join(extra))

    return (
        '<div class="mem-box"><div class="mem-h"><b>它记得的你</b>'
        '<span class="note">%s · 习惯 %d 个；删掉的不会再用在判定里</span></div>'
        '<ul class="mem-list">%s</ul>%s'
        '<div class="data-box">'
        '<button type="button" id="data-export">导出备份</button>'
        '<span class="note">把定位、规则、习惯、日历、设置打包成一个 JSON 下载下来</span>'
        '<span class="note" id="data-msg"></span></div></div>'
    ) % (esc(summary), len(habits), "".join(rows), extra_html)


def rules_panel_html():
    """规则库：学过的通知模板（能看见、能删），加一个「贴一条看看能学成什么」。"""
    try:
        import json as _json
        rules = _json.loads((_data_dir() / "rules.json").read_text("utf-8"))
    except Exception:
        return ""

    events = rules.get("events") or {}
    templates = rules.get("condition_templates") or []
    learned_keys = [key for key in events if str(key).startswith("learn_")]
    builtin = [key for key in events if not str(key).startswith("learn_")]

    rows = []
    for key in learned_keys:
        event = events.get(key) or {}
        mine = [t for t in templates if t.get("event") == key]
        labels = "、".join(str(t.get("label") or "") for t in mine[:3])
        rows.append(
            '<li class="rl-row" data-rule="%s">'
            '<span class="rl-name">%s</span>'
            '<span class="rl-meta">%d 条门槛%s</span>'
            '<button type="button" class="rl-del" data-forget-rule="%s">不再认这类</button></li>'
            % (esc(key), esc(event.get("name") or key), len(mine),
               ("：" + esc(labels)) if labels else "", esc(key))
        )
    if not rows:
        rows.append('<li class="rl-empty">还没学过新的一类通知。贴一条试试。</li>')

    return (
        '<div class="rl-box"><div class="rl-h"><b>学过的通知</b>'
        '<span class="note">学过 %d 类，另外内置 %d 类不可删</span></div>'
        '<ul class="rl-list">%s</ul>'
        '<div class="rl-add">'
        '<textarea id="learn-text" rows="2" maxlength="400" '
        'placeholder="贴一条通知，比如：2027 年暑期海外交流项目选拔，面向 2024 级，英语六级 500 分以上"></textarea>'
        '<div class="rl-acts">'
        '<button type="button" id="learn-go">看看能学成什么</button>'
        '<span class="note" id="learn-msg"></span></div>'
        '<div class="rl-out" id="learn-out" hidden></div>'
        '</div></div>'
    ) % (len(learned_keys), len(builtin), "".join(rows))


def explore_cta_html():
    """Optional guided setup inside habit management."""
    return ('<div class="ex-cta"><button type="button" id="ex-open">'
            '不知道该练什么？请先手帮我设计</button></div>')


def decision_html(facts):
    """决策对比卡：二选一的收益 / 代价 / 门槛 / 最晚决定。"""
    try:
        cards = decision.compare(facts, insight.stoplines(facts))
        decisions = load_decisions()
    except Exception:
        return ""
    if not cards:
        return ""
    blocks = []
    for card in cards:
        # 三个角色各一句：默认用确定性兜底（没模型也能看），有模型时前端可以再问一次
        try:
            import decision3 as _decision3
            _roles = _decision3.fallback(card)
            _byst = str(_roles.get("bystander") or "")
            _worst = str(_roles.get("worst") or "")
            if str(_roles.get("source") or "") == "rules":
                # 兜底（没模型）时两句共用同一个理由：最坏情况改成说「拖下去的代价」
                _worst = "最坏是拖到「%s」还没定：代价照样兑现，而且没得选。" % (card.get("stop") or "截止")
            roles_html = (
                '<div class="dc-roles" data-roles data-roles-key="%s">'
                '<span class="dc-roles-k">三个角色</span>'
                '<p class="dc-role"><b>执行者</b>%s</p>'
                '<p class="dc-role"><b>旁观者</b>%s</p>'
                '<p class="dc-role"><b>最坏情况</b>%s</p>'
                '</div>'
            ) % (esc(card["key"]), esc(_roles.get("executor") or ""),
                 esc(_byst), esc(_worst))
        except Exception:
            roles_html = ""
        options = "".join(
            '<div class="dc-opt"><div class="dc-name">%s</div>'
            '<p class="dc-good">+ %s</p><p class="dc-bad">− %s</p>'
            '<p class="dc-gate">门槛：%s</p></div>'
            % (esc(opt["name"]), esc(opt["good"]), esc(opt["bad"]), esc(opt["gate"]))
            for opt in card["options"]
        )
        chosen = (decisions or {}).get(card["key"])
        if chosen:
            actions = ('<span class="dc-chosen">已选：%s</span>'
                       '<button type="button" class="dc-pick ghost" data-decide="%s" data-option="">改主意</button>'
                       % (esc(chosen), esc(card["key"])))
        else:
            actions = ('<button type="button" class="dc-pick" data-decide="%s" data-option="%s">选这个</button>'
                       '<button type="button" class="dc-pick ghost" data-decide="%s" data-option="%s">选这个</button>'
                       % (esc(card["key"]), esc(card["options"][0]["name"]),
                          esc(card["key"]), esc(card["options"][1]["name"])))
        blocks.append(
            '<div class="dc%s"><div class="dc-head"><span class="dc-title">%s</span>'
            '<span class="dc-stop">最晚 %s</span></div>'
            '<div class="dc-opts">%s</div>'
            '<p class="dc-verdict">%s</p>'
            '<p class="dc-basis">依据：%s</p>'
            '%s'
            '<div class="dc-actions">%s</div></div>'
            % (" is-chosen" if chosen else "", esc(card["title"]), esc(card["stop"]), options,
               esc(card["verdict"]), esc(card["basis"]), roles_html, actions)
        )
    return ('<div class="lsec decisions"><h3>决策对比</h3>'
            '<p class="note">按你现在的定位和条件摆出来，不是推荐算法；倾向那句话能追到具体条件。</p>'
            '%s</div>' % "".join(blocks))


DAY_NAMES = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def preference_hours():
    """用户反复挪排程后落下的偏好小时（操作偏好）。"""
    path = BASE / "data" / "preferences.json"
    if not path.exists():
        return set()
    try:
        data = json.loads(path.read_text("utf-8"))
        hours = data.get("hours") if isinstance(data, dict) else {}
        ranked = [(int(hour), int(count)) for hour, count in (hours or {}).items()]
    except (OSError, ValueError, TypeError):
        return set()
    ranked.sort(key=lambda pair: -pair[1])
    return {hour for hour, _count in ranked[:2]}


def golden_hours():
    """黄金时段 = 时间表里标 ↑ 最多的两小时 ∪ 用户挪排程落下的偏好小时。"""
    hours = set()
    try:
        records = load_timegrid()
        slots = (TT or {}).get("slots") or []
        grid = timegrid.build_grid(slots, [], records)
        hours |= set(timegrid.summary(grid)["golden"])
    except Exception:
        pass
    try:
        hours |= preference_hours()
    except Exception:
        pass
    return hours


def load_timegrid(data_dir=None):
    path = (data_dir or _data_dir()) / "timegrid.json"
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    return data.get("records") if isinstance(data, dict) else {}


DAY_INDEX = {"周一": 1, "周二": 2, "周三": 3, "周四": 4, "周五": 5, "周六": 6, "周日": 7}


def tg_audit_html(grid, items=None):
    """把表读成四条结论：黄金时段、被谁占、低能量、时间黑洞。"""
    try:
        info = timegrid.audit(grid)
    except Exception:
        return ""
    rows = []
    if not info["recorded"]:
        return ('<div class="tg-audit"><p class="tg-a-t">先记两天，这里会自动读出：'
                '你的黄金时段、它被谁占了、低能量时段、时间黑洞。</p></div>')
    golden = "、".join("%02d:00" % hour for hour in info["golden"]) or "还没识别"
    rows.append('<li><b>黄金时段</b>%s；记录里平均每天 <b>%.1f</b> 小时（原子习惯说每天只有 2–6 小时真正高质量）</li>'
                % (esc(golden), info["avg_gold"]))
    occ = info["occupied"]
    parts = []
    for key, label in (("class", "课"), ("plan", "已排"), ("action", "任务"),
                       ("waste", "浪费"), ("task", "正事"), ("rest", "休息")):
        if occ.get(key):
            parts.append("%s %d" % (label, occ[key]))
    if parts:
        rows.append('<li><b>黄金时段被谁占着</b>%s；空着 %d 格</li>'
                    % (esc("、".join(parts)), info["empty_in_golden"]))
    if info["low"]:
        rows.append('<li><b>低能量时段</b>%s——排整理、回消息这类事，别排新内容</li>'
                    % esc("、".join("%02d:00" % hour for hour in info["low"])))
    if info["top_waste"]:
        rows.append('<li><b>时间黑洞</b>%s</li>'
                    % esc("；".join("%s %d 小时" % (label, count) for label, count in info["top_waste"])))
    try:
        moved = [item for item in (items or []) if item.get("preferred")]
    except Exception:
        moved = []
    if moved:
        rows.append('<li><b>排程已经用上了</b>本周 %d 段复习排在黄金时段（%s）</li>'
                    % (len(moved), esc("、".join(sorted({item["day_name"] + " " + item["start"] for item in moved})))))
    if not info["low"] and not info["top_waste"]:
        rows.append('<li><b>还没看到明显黑洞</b>记满一周再看会更准。</li>')
    return '<div class="tg-audit"><div class="tg-a-h">这张表读出来的</div><ul>%s</ul></div>' % "".join(rows)


def action_blocks(facts):
    """今天/本周要做的事，按建议时段摆进日程表——这样任务层的变化能直接看见。"""
    blocks = []
    for action in facts.get("actions") or []:
        if action.get("lane") not in ("今天", "本周"):
            continue
        # 「今天」的事直接摆今天（按今天的空档），别按截止日那天的星期放
        if action.get("lane") == "今天":
            try:
                from datetime import datetime as _dt
                today_index = _dt.fromisoformat(str(facts.get("clock"))).isoweekday()
                slot = timetable.suggest(TT, today_index, 90)
            except Exception:
                slot = None
            if slot:
                start = int(str(slot["start"]).split(":")[0])
                end_hour, end_min = (int(x) for x in str(slot["end"]).split(":"))
                end = end_hour if end_min > 0 else end_hour - 1
                blocks.append({"day": today_index, "start": "%02d:00" % start,
                               "end": "%02d:00" % max(start, end),
                               "title": action.get("name") or "任务"})
                continue
        text = suggest_slot(action)
        if not text:
            continue
        parts = text.split()
        if len(parts) != 2:
            continue
        day = DAY_INDEX.get(parts[0])
        rng = parts[1].split("–")
        if not day or len(rng) != 2:
            continue
        try:
            start = int(rng[0].split(":")[0])
            end_hour, end_min = (int(x) for x in rng[1].split(":"))
        except (ValueError, IndexError):
            continue
        end = end_hour if end_min > 0 else end_hour - 1
        blocks.append({"day": day, "start": "%02d:00" % start, "end": "%02d:00" % max(start, end),
                       "title": action.get("name") or "任务"})
    return blocks


def timegrid_html(facts):
    """时间-精力表：自动叠课表与排程，空白格手动记正事/休息/浪费 + 能量。"""
    try:
        import plan as plan_mod
        plan_data = plan_mod.build(BASE / "data" / "positioning.json",
                                   BASE / "data" / "timetable.json",
                                   load_prefs(), ops=load_overrides().get("plan"),
                                   preferred=golden_hours())
        items = (plan_data.get("study") or []) + (plan_data.get("interest") or [])
        grid = timegrid.build_grid((TT or {}).get("slots") or [], items, load_timegrid(),
                                   actions=action_blocks(facts))
        info = timegrid.summary(grid)
    except Exception as exc:
        return '<div class="lsec"><h3>时间-精力表</h3><p class="note">算不出来：%s</p></div>' % esc(str(exc))

    try:
        from datetime import datetime as _dt
        today_index = _dt.fromisoformat(str(facts.get("clock"))).isoweekday()
    except Exception:
        today_index = None
    action_ids = {item.get("name"): slug(item.get("id")) for item in (facts.get("actions") or [])}

    rows = []
    for hour in timegrid.HOURS:
        cells = []
        for day in range(1, 8):
            cell = grid[(day, hour)]
            view = timegrid.cell_view(cell)
            manual = cell.get("manual") or {}
            classes = "tg-cell"
            if view["kind"]:
                classes += " tg-" + view["kind"]
            mark = timegrid.ENERGY_LABEL.get(view.get("energy") or "", "")
            label = view["label"] or ""
            short = label if len(label) <= 7 else label[:6] + "…"
            plan_title = cell.get("plan") or ""
            action_id = action_ids.get(view["label"], "") if view["kind"] == "action" else ""
            cells.append(
                '<td%s><button type="button" class="%s" data-key="%d-%d" '
                'data-kind="%s" data-label="%s" data-energy="%s" data-plan="%s" data-action="%s" title="%s">'
                '<span class="tg-t">%s</span><span class="tg-e">%s</span></button></td>'
                % (' class="tg-today"' if day == today_index else "",
                   classes, day, hour, esc(view["kind"]), esc(manual.get("label") or ""),
                   esc(manual.get("energy") or ""), esc(plan_title), esc(action_id),
                   esc("%s %02d:00 %s" % (DAY_NAMES[day - 1], hour, label)),
                   esc(short), esc(mark))
            )
        rows.append('<tr><th class="tg-hour">%02d:00</th>%s</tr>' % (hour, "".join(cells)))

    minutes = info["minutes"]
    advice = "".join("<li>%s</li>" % esc(line) for line in info["advice"])
    golden = "、".join("%02d:00" % hour for hour in info["golden"]) or "还没识别出来"
    return (
        '<div class="lsec tg"><h3>本周日程</h3>'
        '<p class="note">一张表放三样：<b>灰=课</b>、<b>琥珀=已排</b>（点它可以提前/延后/删）、'
        '<b>青=任务</b>（今天/本周要做的）、<b>绿/蓝/红=你的记录</b>（正事/休息/浪费）。'
        '第一次用别急着补全：只记今天这一列，早/中/晚各点一格，标个 ↑/→/↓ 就行。</p>'
        '<div class="tg-switch"><button type="button" class="tg-view is-on" data-tg-view="day">今天</button>'
        '<button type="button" class="tg-view" data-tg-view="week">整周</button></div>'
        '<div class="tg-sum"><span>已记 %d 小时</span><span>正事 %d</span><span>休息 %d</span>'
        '<span>浪费 %d</span><span>黄金时段 %s</span></div>'
        '<table class="tg-table tg-day" data-today="%d"><thead><tr><th class="tg-hour"></th>%s</tr></thead><tbody>%s</tbody></table>'
        '%s<ul class="tg-advice">%s</ul></div>'
        % (info["recorded"], minutes["task"] // 60, minutes["rest"] // 60, minutes["waste"] // 60,
           esc(golden),
           today_index or 1,
           "".join('<th%s>%s%s</th>' % (" class=\"tg-today\"" if index + 1 == today_index else "",
                                        name, "（今天）" if index + 1 == today_index else "")
                   for index, name in enumerate(DAY_NAMES)),
           "".join(rows), tg_audit_html(grid, items), advice)
    )


def load_decisions():
    path = BASE / "data" / "decisions.json"
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text("utf-8"))
        return data.get("chosen") if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def notes_html():
    """学习审计：它学会了什么、谁教的、被引用过几次。"""
    try:
        notes = learning.list_notes(BASE / "data" / "kb" / "events")
    except Exception:
        return ""
    if not notes:
        return ""
    rows = "".join(
        '<li><span class="note-t">%s</span>'
        '<span class="note-meta">%s · 引用 %d 次 · %s</span></li>'
        % (esc(item["title"]), esc((item["learned_at"][5:16] if item["learned_at"] else "").replace("T", " ")),
           item["refs"], esc((item["source"] or "").split("·")[0].strip()))
        for item in notes[:8]
    )
    return ('<div class="lsec notes"><h3>它学会的（%d）</h3>'
            '<p class="note">这些是你在页面补的，不是学校文件；每条都记了时间，被回答引用过几次也在数。</p>'
            '<ul class="note-list">%s</ul></div>' % (len(notes), rows))


def gaps_html():
    """它还没学会的：查不到的问题攒在这里，用户补一句就成了知识库条目。"""
    try:
        gaps = learning.describe(learning.load_gaps(BASE / "data" / "gaps.json"))
    except Exception:
        return ""
    if not gaps:
        return ""
    items = "".join(
        '<li><span class="gap-q">%s</span>'
        '<button type="button" class="gap-fill" data-gap="%s" data-gap-event="%s">补一句</button></li>'
        % (esc(item.get("question")), esc(item.get("question")), esc(item.get("event") or ""))
        for item in gaps
    )
    return ('<div class="lsec gaps"><h3>它还没学会的（%d）</h3>'
            '<p class="note">这些问题它查了资料库也没找到，所以直接说了不知道。'
            '你补一句，它写进知识库——下次同类问题就能答了。</p>'
            '<ul class="gap-list">%s</ul></div>' % (len(gaps), items))


KIND_LABEL = {
    "mark": "任务状态",
    "positioning.add": "新增定位",
    "positioning.delete": "删除定位",
    "rules.add": "规则库",
    "timetable.set": "课表",
    "density": "日程密度",
    "decision": "决策",
    "timegrid": "时间记录",
    "learn": "知识库",
    "journal": "收工复盘",
    "assistant": "助手代办",
}


def changelog_html():
    """最近改动：助手或表格改过什么，一条一条摊开，能撤回。

    每条给三件事：改了什么（人话）、从什么变成什么、能不能撤回。
    没写时间的老记录就标出类型，不硬编一个假时间。
    """
    path = BASE / "data" / "changelog.json"
    if not path.exists():
        return ""
    try:
        history = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return ""
    if not history:
        return ""

    items = []
    for entry in list(reversed(history))[:5]:
        kind = KIND_LABEL.get(str(entry.get("kind") or ""), "改动")
        when = str(entry.get("at") or "").strip()
        summary = str(entry.get("summary") or entry.get("title") or kind).strip()

        rows = []
        for change in (entry.get("changes") or [])[:6]:
            label = esc(change.get("label") or kind)
            before = esc(change.get("before") or "—")
            after = esc(change.get("after") or "—")
            rows.append(
                '<li><span class="chg-l">%s</span>'
                '<span class="chg-b">%s</span>'
                '<span class="chg-arrow">→</span>'
                '<span class="chg-a">%s</span></li>' % (label, before, after)
            )
        detail = '<ul class="chg-list">%s</ul>' % "".join(rows) if rows else ""

        if entry.get("undone"):
            undo = '<span class="chg-undone">已撤销</span>'
        elif entry.get("id") and entry.get("snapshot"):
            undo = ('<button type="button" class="chg-undo" data-undo="%s" '
                    'title="把这一次改动对应的文件还原">撤销这次</button>' % esc(entry.get("id")))
        else:
            undo = '<span class="chg-noop" title="这次改动没有文件快照">不可撤销</span>'

        items.append(
            '<div class="chg%s">'
            '<div class="chg-head"><span class="chg-kind">%s</span>'
            '<b class="chg-t">%s</b>%s%s</div>%s</div>' % (
                " is-undone" if entry.get("undone") else "",
                esc(kind),
                esc(summary),
                '<span class="chg-when">%s</span>' % esc(when) if when else "",
                undo,
                detail,
            )
        )

    if not items:
        return ""
    return ('<div class="lsec chlog"><h3>最近改动</h3>'
            '<p class="note">助手替你改的、或在表格里直接改的，都记在这里；'
            "点「撤销这次」会把对应文件还原成改动前，然后整页重算。</p>"
            "%s</div>" % "".join(items))


def matrix_html(facts):
    """定位 × 任务：哪一条定位牵动的任务最多，缺的字段该补什么。"""
    data = load_understanding()
    if not data:
        return ""
    matrix = data.get("matrix") or {}
    entries = {entry.get("id"): entry for entry in facts.get("positioning") or []}
    rows = []
    courses = matrix.get("courses") or {}
    course_entries = [entries[entry_id] for entry_id in courses.get("entries") or [] if entry_id in entries]
    if course_entries:
        lowest = min(course_entries, key=lambda entry: (entry.get("payload") or {}).get("score", 999))
        tags = "".join(
            '<span class="mx-tag">%s · %s</span>'
            % (esc((data["tasks"].get(event) or {}).get("name", event)), esc(cell.get("label") or ""))
            for event, cell in (courses.get("events") or {}).items()
        )
        rows.append(
            '<li><code class="mx-id">成绩单</code><span class="mx-claim">%d 门课程成绩</span>'
            '<span class="mx-status mx-ok">有证据</span><div class="mx-tags">%s</div>'
            '<p class="mx-note-in">最低：%s %s 分</p></li>'
            % (len(course_entries), tags, esc(lowest.get("payload", {}).get("name")),
               esc(lowest.get("payload", {}).get("score")))
        )
    for entry_id in matrix.get("entries") or []:
        entry = entries.get(entry_id)
        if not entry:
            continue
        cells = (matrix.get("cells") or {}).get(entry_id) or {}
        tags = "".join(
            '<span class="mx-tag">%s · %s</span>' % (esc((data["tasks"].get(event) or {}).get("name", event)),
                                                     esc(cell.get("label") or ""))
            for event, cell in cells.items()
        )
        tone = {"evidenced": "ok", "self_reported": "warn", "missing": "no"}.get(entry.get("status"), "warn")
        rows.append(
            '<li><code class="mx-id">%s</code><span class="mx-claim">%s</span>'
            '<span class="mx-status mx-%s">%s</span><div class="mx-tags">%s</div></li>'
            % (esc(entry_id), esc(entry.get("claim")),
               tone, esc({"evidenced": "有证据", "self_reported": "自述", "missing": "缺证据"}.get(entry.get("status"), "")),
               tags)
        )
    # ---- 自定义定位：不在预计算矩阵里的条目，也要进考虑体系 ----
    try:
        import json as _json
        rules = _json.loads((_data_dir() / "rules.json").read_text("utf-8"))
        events = rules.get("events") or {}
        templates = rules.get("condition_templates") or []
    except Exception:
        events, templates = {}, []

    def _hits(claim, label, event_name, aliases):
        """claim 里出现了事件名/别名，或门槛标题里某个片段 → 算对上。"""
        text = str(claim or "").lower()
        if not text:
            return False
        for name in [event_name] + list(aliases or []):
            name = str(name or "").strip().lower()
            if len(name) >= 2 and name in text:
                return True
        for frag in re.findall(r"[a-z0-9][a-z0-9\-\.]{1,}|[\u4e00-\u9fff]{2,6}", str(label or "").lower()):
            if len(frag) >= 2 and frag in text:
                return True
        return False

    known_ids = set(matrix.get("entries") or []) | set((matrix.get("courses") or {}).get("entries") or [])
    extras_matched, extras_unknown = [], []
    for entry in facts.get("positioning") or []:
        entry_id = entry.get("id")
        if entry_id in known_ids:
            continue
        claim = str(entry.get("claim") or "")
        hits, seen = [], set()
        for tpl in templates:
            label = str(tpl.get("label") or tpl.get("action_label") or "")
            event_key = str(tpl.get("event") or "")
            event_name = str((events.get(event_key) or {}).get("name") or event_key)
            aliases = [str(a) for a in ((events.get(event_key) or {}).get("aliases") or [])]
            if _hits(claim, label, event_name, aliases):
                key = (event_name, label or event_name)
                if key not in seen:
                    seen.add(key)
                    hits.append(key)
        if hits:
            tags = "".join('<span class="mx-tag">%s · %s</span>' % (esc(n), esc(l)) for n, l in hits[:4])
            extras_matched.append(
                '<li><code class="mx-id">%s</code><span class="mx-claim">%s</span>'
                '<span class="mx-status mx-warn">自定义</span><div class="mx-tags">%s</div></li>'
                % (esc(entry_id), esc(claim), tags))
        else:
            extras_unknown.append(
                '<li><b>%s</b>：知识库里没有能和它对上的门槛字段（榜单比的是课程 / 竞赛 / 证书这类硬条件）</li>'
                % esc(claim))
    if extras_matched:
        rows.extend(extras_matched)
    unknown_block = ""
    if extras_unknown:
        unknown_block = ('<div class="mx-suggest"><b>这几条自定义定位，暂时没进「牵动最多」榜</b><ul>%s</ul>'
                         '<p class="note">进榜标准：条目的关键词要能和知识库里某个任务的门槛字段对上'
                         '（比如「六级 500」「综合测评排名」「带队经历」）。对不上不等于没用 —— '
                         '它照样参与判定与画像，只是没有能解锁的任务。</p></div>'
                         % "".join(extras_unknown))

    suggested = matrix.get("suggested") or []
    suggest_block = ""
    if suggested:
        suggest_block = (
            '<div class="mx-suggest"><b>这几个字段，定位表里还没有</b><ul>%s</ul></div>'
            % "".join('<li><b>%s</b>（%s）%s</li>'
                      % (esc(item.get("claim")), esc(item.get("dim")), esc(item.get("why")))
                      for item in suggested)
        )
    if not rows and not suggest_block and not unknown_block:
        return ""
    return (
        '<div class="lsec mx"><h3>哪条定位，牵动最多任务</h3>'
        '<p class="mx-note">同一份定位表，反过来看：补哪一条，能一次性解锁几个任务。'
        '这一列不是模型写的，是按知识库登记的门槛字段算出来的 —— 所以榜上只会有'
        '「能对上某个任务硬条件」的条目；你自己补的定位只要关键词能对上，同样会进榜。</p>'
        '<ul class="mx-list">%s</ul>%s%s</div>' % ("".join(rows), unknown_block, suggest_block)
    )


def schedule_html():
    """模型整份解读的结果：要做的事 + 建议不做的事，用户可逐条推翻。"""
    path = BASE / "data" / "schedule.json"
    if not path.exists():
        return ""
    data = json.loads(path.read_text("utf-8"))
    items = sorted(data.get("items") or [], key=lambda x: x.get("order", 99))
    if not items and not data.get("skip"):
        return ""

    cards = []
    for index, item in enumerate(items):
        gaps = "".join(
            '<li><span class="pg-what">%s</span><span class="pg-because">因为 %s</span></li>'
            % (esc(gap.get("what", "")), esc(gap.get("because", "")))
            for gap in item.get("gaps") or []
        )
        gap_html = ('<ul class="pg-gaps">%s</ul>' % gaps) if gaps else ""
        cards.append(
            '<div class="sitem" data-idx="%d" data-quotes="%s">'
            '<div class="sitem-top"><span class="snum">%d</span>'
            '<span class="stitle">%s</span><span class="sdue">%s</span></div>'
            '<div class="swhy">%s</div>%s'
            '<div class="sacts">'
            '<button type="button" class="take">排进日程</button>'
            '<button type="button" class="skipit">不用</button>'
            '</div></div>'
            % (index, esc("||".join(
                [item.get("due_quote") or ""] + [g.get("quote") or "" for g in item.get("gaps") or []]).strip("|")),
               item.get("order", index + 1),
               esc(item.get("title", "")),
               esc((item.get("due") or "无具体时间").replace("T", " ")),
               esc(item.get("why", "")),
               gap_html)
        )

    skips = []
    for index, skip in enumerate(data.get("skip") or []):
        skips.append(
            '<div class="sskip" data-idx="%d">'
            '<div class="sskip-top"><span class="sskip-t">%s</span>'
            '<button type="button" class="undo">我要做</button></div>'
            '<div class="sskip-r">%s</div></div>'
            % (index, esc(skip.get("item", "")), esc(skip.get("reason", "")))
        )

    return (
        '<div class="sched">'
        '<div class="sched-h">本周排程</div>'
        '<p class="sched-note">模型读完整份文件，结合你的定位，判断哪些该做、哪些不做。'
        '判断是建议，拍板的是你——不认同就推翻它。</p>'
        "<p class=\"sched-sum\">%s</p>"
        '<div class="sched-group">要做的事 <span class="scnt">%d</span></div>'
        '%s'
        '<div class="sched-group skip">建议不做 <span class="scnt">%d</span></div>'
        '%s'
        '</div>'
    ) % (esc(data.get("summary", "")), len(items), "".join(cards), len(skips), "".join(skips))


def pos_counts(facts):
    """定位页顶部的四个数字。"""
    entries = facts.get("positioning") or []
    evidenced = sum(1 for e in entries if e.get("status") == "evidenced")
    self_reported = sum(1 for e in entries if e.get("status") == "self_reported")
    missing = sum(1 for e in entries if e.get("status") == "missing")
    usable = 0
    for entry in entries:
        if entry.get("status") != "evidenced":
            continue
        if entry.get("dim") in ("学业", "意愿"):
            continue
        if (entry.get("payload") or {}).get("kind") == "course":
            continue
        usable += 1
    return {"evidenced": evidenced, "self": self_reported, "missing": missing, "usable": usable}


def pos_summary(facts):
    """折叠标题上的条数：让人一眼看见"定位表在这儿"，而不是一个没信息量的标题。"""
    entries = facts.get("positioning") or []
    usable = 0
    for entry in entries:
        if entry.get("status") != "evidenced":
            continue
        if entry.get("dim") in ("学业", "意愿"):
            continue
        if (entry.get("payload") or {}).get("kind") == "course":
            continue
        usable += 1
    return " %d 条 · 能写 %d 条" % (len(entries), usable)


def positioning_html(facts):
    entries = facts.get("positioning") or []
    evidenced = [entry for entry in entries if entry["status"] == "evidenced"]
    self_reported = [entry for entry in entries if entry["status"] == "self_reported"]
    missing_entries = [entry for entry in entries if entry["status"] == "missing"]

    parts = ["<h3>定位表（%d 条）</h3>" % len(entries)]
    if not entries:
        parts.append('<p class="empty">尚无定位表数据，条件全部 unknown。</p>')
    else:
        rows = []
        for entry in entries:
            claim = entry.get("claim") or entry.get("field") or ""
            evidence = entry.get("evidence") or []
            evidence_text = "；".join(
                "%s：%s" % (item.get("kind", ""), item.get("ref", ""))
                for item in evidence[:2]
            )
            if len(evidence) > 2:
                evidence_text += "…"
            missing = "、".join(entry.get("missing") or [])
            rows.append(
                '<tr data-pos-id="%s">'
                '<td>%s</td><td>%s</td>'
                '<td><span class="editable cell-edit" contenteditable="true" data-field="claim">%s</span></td>'
                '<td>%s</td>'
                '<td><span class="editable cell-edit has-tip" contenteditable="true" data-field="evidence" data-tip="%s">%s</span></td>'
                '<td><span class="editable cell-edit" contenteditable="true" data-field="missing">%s</span></td>'
                '<td><button type="button" class="pos-del" data-pos-del="%s" title="删掉这条">×</button></td>'
                '</tr>' % (
                    esc(entry.get("id", "")),
                    esc(entry.get("id", "")),
                    esc(entry.get("dim", "")),
                    esc(claim),
                    '<select class="stsel" title="改这里就能改状态：有证据 / 自述 / 缺证据">%s</select>' % "".join(
                        '<option value="%s"%s>%s</option>' % (
                            esc(key), " selected" if key == entry["status"] else "", esc(label))
                        for key, label in STATUS_LABELS.items()
                    ),
                    esc(evidence_text or "还没有证据：点一下就能补充，例如 成绩单截图 / 证书编号"),
                    esc(evidence_text or "—"),
                    esc(missing),
                    esc(entry.get("id", "")),
                )
            )
        parts.append(
            '<table id="pos-table"><thead><tr><th>编号</th><th>维度</th><th>条目</th><th>状态</th>'
            '<th>证据</th><th>缺什么</th><th></th></tr></thead><tbody>%s</tbody></table>' % "".join(rows)
        )

    return "".join(parts)


def task_gap_text(action, facts):
    if action["kind"] == "gap":
        for condition in facts["conditions"]:
            if condition["subject"] == action["condition_subject"]:
                return condition["missing_field"]
        return "条件数据"
    missing = [
        condition["missing_field"]
        for condition in facts["conditions"]
        if condition["event_key"] == action["event_key"]
        and condition["verdict"] != "met"
        and condition["missing_field"]
    ]
    return "、".join(missing) if missing else "无"


def due_text(action):
    if not action["due"]:
        return "无硬截止（soft）"
    value = datetime.fromisoformat(action["due"])
    if action["due_precision"] == "day":
        return "%s（日精度，按当日结束处理）" % value.strftime("%m-%d")
    return value.strftime("%m-%d %H:%M")


def slug(action_id):
    return "action-" + re.sub(r"[^0-9A-Za-z]+", "-", action_id).strip("-")


def data_json(facts):
    raw = json.dumps(facts, ensure_ascii=False, indent=2)
    return raw.replace("</", "<\\/")


def guard(page, live=True):
    for token in ('src="http', "src='http", 'href="http', "href='http", "@import"):
        if token in page:
            raise ValueError("产物出现外部依赖：%s" % token)
    if not live:
        for token in ("fetch(", "/api/", "XMLHttpRequest"):
            if token in page:
                raise ValueError("静态产物出现服务端调用：%s" % token)


def prescriptions_html(items, rejected=0):
    if not items:
        return ""
    rows = []
    for item in items:
        action = item.get("action") or item.get("name") or ""
        target = item.get("target") or item.get("target_action") or ""
        refs = item.get("refs") or item.get("references") or []
        project = item.get("project") or ""
        rows.append(
            '<li><b>%s</b> %s <span class="note">%s引用 %s · 目标 %s</span></li>' % (
                esc(project),
                esc(action),
                "理由：" + esc(item.get("reason")) + "；" if item.get("reason") else "",
                esc("、".join(refs)),
                esc(target),
            )
        )
    return (
        '<section id="prescriptions" class="prescription">'
        "<h3>处方（模型生成，带引用）</h3>"
        '<p class="note">生成时固化，离线可看；引用校验未通过的拒收 %d 条。</p>'
        "<ul>%s</ul></section>" % (rejected, "".join(rows))
    )


def esc(value):
    return html.escape(str(value), quote=True)


if __name__ == "__main__":
    main("--with-local-state" in sys.argv[1:])

