"""本地服务：页面、访谈入库、通知入库、重置。

只绑定 127.0.0.1，只做四件事：
  GET  /                 返回页面
  POST /api/interview    {text} → 模型拆条目 → 落定位表 → 返回定位表 + 报告
  POST /api/ingest       {text} → 加一条通知 → 重算 → 返回报告
  POST /api/reset        回到种子
"""

import json
import os
import re
import shutil
import threading
import time
import uuid
import yearplan
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import agent_notes
import assistant
import atomic_habits
import debuglog
import blackout
import budget
import build
import conflict
import decision3
import explore
import followup
import engine
import identity
import identity_routine
import intake
import profileinterview
import proactive
import settings
import journal
import learnrule
import learning
import memory
import slotplan
import sync
import ics
import protect
import notify
import llmconfig
import interview
import positioning
import qr
import prescribe
import understand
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
MAX_BODY = 100_000


class App:
    def __init__(self, base=BASE, clock=None):
        self.base = Path(base)
        self.data = self.base / "data"
        self.web = self.base / "web"
        fixed = os.environ.get("XZ_FIXED_CLOCK")
        self._clock = clock or (lambda: datetime.fromisoformat(fixed) if fixed else datetime.now())
        self._write_lock = threading.RLock()
        self._assistant_drafts = {}
        self._model_lock = threading.Lock()
        self._model_check = None

    def now(self):
        return self._clock()

    def model_status(self):
        if interview.offline():
            return {"model": False, "model_state": "offline", "model_name": ""}
        try:
            base, name, key = llmconfig.load()
        except llmconfig.ConfigError:
            return {"model": False, "model_state": "unconfigured", "model_name": ""}
        if self.settings()["smartness"] == 0:
            return {"model": False, "model_state": "rules", "model_name": name}
        state = "configured"
        if self._model_check and self._model_check["config"] == hash((base, name, key)):
            elapsed = (datetime.now() - self._model_check["at"]).total_seconds()
            if 0 <= elapsed <= 300:
                state = self._model_check["state"]
        return {"model": True, "model_state": state, "model_name": name}

    def check_model(self):
        with self._model_lock:
            status = self.model_status()
            if not status["model"]:
                return status
            token = hash(llmconfig.load())
            if self._model_check and self._model_check["config"] == token:
                if (datetime.now() - self._model_check["at"]).total_seconds() < 8:
                    return status
            state = "connected"
            interview.MODEL_LEVEL = self.settings()["smartness"]
            interview.reset_breaker()
            try:
                reply = interview.chat_json(
                    [{"role": "user", "content": "这是连接检查，请仅回复 OK。"}], max_tokens=512)
                if reply.strip().rstrip(".。").upper() != "OK":
                    state = "unexpected"
            except interview.ModelUnavailable as exc:
                message = str(exc)
                if any(f"HTTP Error {code}" in message for code in (401, 403)):
                    state = "auth"
                elif "HTTP Error 402" in message:
                    state = "quota"
                else:
                    state = "unreachable"
            self._model_check = {"config": token, "state": state, "at": datetime.now()}
            return self.model_status()


    def load_positioning(self):
        return build.load_positioning(self.data / "positioning.json")

    def save_positioning(self, entries):
        (self.data / "positioning.json").write_text(
            json.dumps(entries, ensure_ascii=False, indent=2), "utf-8"
        )

    def load_notices(self):
        return json.loads((self.data / "raw" / "notices.json").read_text("utf-8"))

    def save_notices(self, notices):
        (self.data / "raw" / "notices.json").write_text(
            json.dumps(notices, ensure_ascii=False, indent=2), "utf-8"
        )

    def rules(self):
        return json.loads((self.data / "rules.json").read_text("utf-8"))

    def density(self):
        return build.load_prefs(self.data)

    def overrides(self):
        path = self.data / "overrides.json"
        if not path.exists():
            return {}
        try:
            data = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def save_overrides(self, patch):
        """合并写入人工更正（截止时间 / 排程调整），不覆盖别的东西。"""
        if not isinstance(patch, dict):
            raise ValueError("overrides 必须是对象")
        data = self.overrides()
        if "deadlines" in patch and isinstance(patch["deadlines"], dict):
            data.setdefault("deadlines", {}).update(patch["deadlines"])
        if "plan" in patch and isinstance(patch["plan"], list):
            data.setdefault("plan", []).extend(patch["plan"])
        if "actions" in patch and isinstance(patch["actions"], dict):
            bucket = data.setdefault("actions", {})
            for action_id, fields in patch["actions"].items():
                if isinstance(fields, dict):
                    bucket.setdefault(action_id, {}).update(fields)
        (self.data / "overrides.json").write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf-8")
        return data

    SNAPSHOT_FILES = ("positioning.json", "rules.json", "timetable.json",
                      "prefs.json", "overrides.json", "marks.json", "decisions.json",
                      "timegrid.json", "journal.json", "gaps.json", "preferences.json",
                      "intake.json", "calendar.json")

    def snapshot(self, files):
        """改动前留一份原文，撤销时就靠它。"""
        snap = {}
        for name in files:
            path = self.data / name
            snap[name] = path.read_text("utf-8") if path.exists() else None
        return snap

    def load_changelog(self):
        path = self.data / "changelog.json"
        try:
            history = json.loads(path.read_text("utf-8")) if path.exists() else []
        except (OSError, ValueError):
            history = []
        return history if isinstance(history, list) else []

    def save_changelog(self, history):
        path = self.data / "changelog.json"
        path.write_text(json.dumps(history, ensure_ascii=False, indent=2) + "\n", "utf-8")

    def log_change(self, proposal, summary, changes, snapshot=None):
        """把这次改动记进 data/changelog.json，页面上的「最近改动」读它。"""
        history = self.load_changelog()
        entry = {
            "id": "%d" % int(time.time() * 1000),
            "kind": str((proposal or {}).get("kind") or ""),
            "title": str((proposal or {}).get("title") or summary)[:60],
            "summary": str(summary or "")[:120],
            "changes": changes[:8],
        }
        if snapshot:
            entry["snapshot"] = snapshot
        history.append(entry)
        # 只留最近 10 条能撤销（快照占地方），其余保留记录但不留快照
        history = history[-30:]
        for old_entry in history[:-10]:
            old_entry.pop("snapshot", None)
        self.save_changelog(history)
        return entry

    def undo_change(self, change_id):
        """撤销某次改动：把当时的文件快照写回去，然后重算。"""
        history = self.load_changelog()
        entry = next((item for item in history if item.get("id") == str(change_id)), None)
        if entry is None:
            raise ValueError("找不到这条改动")
        if entry.get("undone"):
            raise ValueError("这条已经撤销过了")
        snap = entry.get("snapshot")
        if not snap:
            raise ValueError("这条改动太久远，已经没有可撤销的快照了")
        for name, content in snap.items():
            if name not in self.SNAPSHOT_FILES:
                continue
            path = self.data / name
            if name == "calendar.json":
                kept = [row for row in yearplan.load(self.data)["events"] if row.get("followup_id")]
                if kept:
                    old = json.loads(content)["events"] if content else []
                    followup.calendar_write(self, [row for row in old if not row.get("followup_id")] + kept)
                    continue
            if content is None:
                if path.exists():
                    path.unlink()
            else:
                path.write_text(content, "utf-8")
        entry["undone"] = True
        self.save_changelog(history)
        return {"summary": "已撤销：%s" % entry.get("summary", ""), "report": self.compute()}

    def save_timegrid(self, cell):
        key = str(cell.get("key") or "")
        try:
            day_text, hour_text = key.split("-")
            day, hour = int(day_text), int(hour_text)
        except (ValueError, TypeError):
            raise ValueError("格子坐标要写成 3-14（周三 14 点）") from None
        if not (1 <= day <= 7 and 6 <= hour <= 23):
            raise ValueError("格子超出表格范围")
        path = self.data / "timegrid.json"
        try:
            data = json.loads(path.read_text("utf-8")) if path.exists() else {}
        except (OSError, ValueError):
            data = {}
        records = data.get("records") if isinstance(data.get("records"), dict) else {}
        kind = str(cell.get("kind") or "")
        if not kind:
            records.pop(key, None)
            summary = "清掉了 %s 的记录" % key
        else:
            if kind not in ("task", "rest", "waste"):
                raise ValueError("类型只能是正事 / 休息 / 浪费")
            mark = cell.get("energy")
            if mark not in ("up", "flat", "down"):
                mark = "flat"
            records[key] = {"kind": kind, "label": str(cell.get("label") or "")[:24], "energy": mark}
            summary = "记下 %s：%s%s" % (key, {"task": "正事", "rest": "休息", "waste": "浪费"}[kind],
                                        ("（%s）" % str(cell.get("label"))[:16]) if cell.get("label") else "")
        data["records"] = records
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf-8")
        return {"summary": summary, "report": self.compute()}

    def save_journal(self, payload, now=None):
        path = self.data / "journal.json"
        entries = journal.load(path)
        key = (now or self.now()).date().isoformat()
        entry = journal.normalize(payload or {})
        if not any(entry.values()):
            raise ValueError("三句都空着就没必要记了")
        entries[key] = entry
        journal.save(path, entries)
        bits = []
        if entry["done"]:
            bits.append("做成了「%s」" % entry["done"])
        if entry["minutes"]:
            bits.append("%d 分钟" % entry["minutes"])
        return {"summary": "收工记好了" + ("：" + "、".join(bits) if bits else ""),
                "report": self.compute()}

    def gaps_path(self):
        return self.data / "gaps.json"

    def add_gap(self, question, event=""):
        return learning.add_gap(self.gaps_path(), question, event)

    def preferences(self):
        path = self.data / "preferences.json"
        if not path.exists():
            return {}
        try:
            data = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def remember_plan_hours(self, keyword):
        """用户把某类排程挪过之后，把它落在的小时记成偏好——排程会靠过去。"""
        keyword = str(keyword or "").strip()
        if not keyword:
            return
        import plan as plan_mod
        data = plan_mod.build(self.data / "positioning.json", self.data / "timetable.json",
                              self.density(), ops=self.overrides().get("plan"))
        hours = {}
        for bucket in ("study", "interest"):
            for item in data.get(bucket) or []:
                if not item.get("adjusted") or keyword not in item.get("title", ""):
                    continue
                try:
                    hour = int(str(item.get("start")).split(":")[0])
                except (ValueError, IndexError):
                    continue
                hours[hour] = hours.get(hour, 0) + 1
        if not hours:
            return
        prefs = self.preferences()
        bucket = prefs.setdefault("hours", {})
        for hour, count in hours.items():
            bucket[str(hour)] = int(bucket.get(str(hour), 0)) + count
        prefs["updated"] = self.now().isoformat(timespec="minutes")
        (self.data / "preferences.json").write_text(
            json.dumps(prefs, ensure_ascii=False, indent=2) + "\n", "utf-8")

    def bump_note_refs(self, ids):
        return learning.bump_refs(self.base / "data" / "kb" / "events", ids)

    def learn_from_user(self, payload):
        event = str(payload.get("event") or "").strip()
        question = str(payload.get("question") or "").strip()
        answer = str(payload.get("answer") or "").strip()
        entry = learning.learn(self.base / "data" / "kb" / "events", event, question, answer)
        return {"summary": "学会了：%s" % entry["title"]}

    def decisions(self):
        path = self.data / "decisions.json"
        if not path.exists():
            return {}
        try:
            data = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def save_decision(self, payload):
        key = str(payload.get("key") or "").strip()
        option = str(payload.get("option") or "").strip()
        allowed = {"minor": ("报", "不报"), "mcm_final": ("冲", "放")}
        if key not in allowed:
            raise ValueError("没有这个决策：%s" % key)
        path = self.data / "decisions.json"
        data = self.decisions()
        chosen = data.get("chosen") if isinstance(data.get("chosen"), dict) else {}
        if not option:
            chosen.pop(key, None)
            summary = "撤销了选择"
        else:
            if option not in allowed[key]:
                raise ValueError("选项只能是：%s" % "、".join(allowed[key]))
            chosen[key] = option
            summary = "已选：%s" % option
        data["chosen"] = chosen
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf-8")
        return {"summary": summary}

    def save_mark(self, action_id, state):
        path = self.data / "marks.json"
        try:
            data = json.loads(path.read_text("utf-8")) if path.exists() else {}
        except (OSError, ValueError):
            data = {}
        marks = data.get("marks") if isinstance(data.get("marks"), dict) else {}
        if not state:
            action_slug = build.slug(action_id) if ":" in action_id else action_id
            if not action_slug.startswith("action-"):
                action_slug = "action-" + action_slug
            for key in list(marks):
                if key in (action_id, action_slug) or build.slug(key) == action_slug:
                    marks.pop(key)
            summary = "撤销了状态"
        else:
            if ":" not in action_id:
                action_slug = action_id if action_id.startswith("action-") else "action-" + action_id
                facts = self.compute(with_marks=False)
                match = next((item for item in facts.get("actions") or []
                              if build.slug(item["id"]) == action_slug), None)
                if match:
                    action_id = match["id"]
            now = self.now().isoformat(timespec="minutes")
            previous = marks.get(action_id)
            entry = {"state": state, "at": now}
            if isinstance(previous, dict) and previous.get("started"):
                entry["started"] = previous["started"]
            if state == "doing":
                entry["started"] = now
            marks[action_id] = entry
            if state in ("done", "skip"):
                try:
                    statement = identity.effective(
                        self.compute(with_marks=False).get("positioning") or [], self.data)
                    todo = next((item.get("name") for item in self.compute().get("actions") or []
                                 if item.get("lane") == "今天"), "")
                    self.push_event("done", proactive.after_event(
                        "done", statement=statement,
                        next_hint=("今天下一件是「%s」。" % todo) if todo else "今天的清单空了。"))
                except Exception:
                    pass
            summary = {"done": "标记完成", "dropped": "标记不做",
                       "skip": "标记跳过", "doing": "开始计时"}[state]
            if state == "done" and entry.get("started"):
                try:
                    from datetime import datetime as _dt
                    started = _dt.fromisoformat(entry["started"])
                    spent = max(1, int((self.now() - started).total_seconds() // 60))
                    summary = "标记完成（用了 %d 分钟）" % spent
                    self.record_time(action_id, entry["started"], spent)
                except Exception:
                    pass
        data["marks"] = marks
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf-8")
        return {"summary": summary}

    def update_action(self, action_id, patch):
        """改任务：改名 / 挪泳道。action_id 可以是 slug。"""
        action_id = str(action_id or "").strip()
        if not action_id:
            raise ValueError("缺少任务 id")
        if ":" not in action_id:
            facts = self.compute()
            raw = action_id[len("action-"):] if action_id.startswith("action-") else action_id
            match = next((item for item in facts.get("actions") or []
                          if build.slug(item.get("id")) in (action_id, "action-" + raw)), None)
            if match is None:
                raise ValueError("没有这个任务：%s" % action_id)
            action_id = match["id"]
        clean = {}
        if "name" in patch:
            name = str(patch.get("name") or "").strip()
            if not name:
                raise ValueError("任务名不能为空")
            clean["name"] = name[:40]
        if "lane" in patch:
            lane = str(patch.get("lane") or "").strip()
            if lane not in build.LANES_ALL:
                raise ValueError("泳道只能是：%s" % "、".join(build.LANES_ALL))
            clean["lane"] = lane
        if not clean:
            raise ValueError("没有要改的字段")
        self.save_overrides({"actions": {action_id: clean}})
        return action_id, clean

    def record_time(self, action_id, started, minutes):
        """完成时把这次投入写进时间表（用户手记过这一格就不覆盖）。"""
        try:
            from datetime import datetime as _dt
            moment = _dt.fromisoformat(str(started)[:19])
        except (TypeError, ValueError):
            return
        if not (6 <= moment.hour <= 23):
            return
        key = "%d-%d" % (moment.isoweekday(), moment.hour)
        path = self.data / "timegrid.json"
        try:
            data = json.loads(path.read_text("utf-8")) if path.exists() else {}
        except (OSError, ValueError):
            data = {}
        records = data.get("records") if isinstance(data.get("records"), dict) else {}
        if key in records:
            return
        name = ""
        try:
            facts = self.compute(with_marks=False)
            for action in facts.get("actions") or []:
                if action.get("id") == action_id:
                    name = action.get("name") or ""
                    break
        except Exception:
            pass
        records[key] = {"kind": "task", "label": (name or "做了这件事")[:20],
                        "energy": "flat", "minutes": int(minutes)}
        data["records"] = records
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf-8")

    def delete_positioning(self, entry_id):
        entries = self.load_positioning()
        kept = [item for item in entries if item.get("id") != entry_id]
        if len(kept) == len(entries):
            raise ValueError("没有这条定位")
        self.save_positioning(kept)
        return entry_id

    def restore_snapshot(self, snap):
        for name, content in (snap or {}).items():
            if name not in self.SNAPSHOT_FILES:
                continue
            path = self.data / name
            if content is None:
                if path.exists():
                    path.unlink()
            else:
                path.write_text(content, "utf-8")

    def preview_plan(self, steps):
        """预演：在临时副本上跑一遍，看会变成什么样；失败就明说。"""
        import shutil
        import tempfile
        try:
            tmp = Path(tempfile.mkdtemp(prefix="xz-prev-"))
            try:
                shutil.copytree(self.data, tmp / "data")
                shutil.copytree(self.base / "web", tmp / "web")
                preview_clock = self.now()
                preview = App(tmp, clock=lambda: preview_clock)
                before = preview.compute()
                for step in steps:
                    assistant.apply(step, preview)
                after = preview.compute()
                return assistant.reflect(steps, before, after)
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
        except Exception as exc:
            return ["预演算不出来：%s" % str(exc)[:60]]

    def assistant_draft(self, plan):
        with self._write_lock:
            now = self.now()
            preview = self.preview_plan(plan["steps"])
            token = uuid.uuid4().hex
            self._assistant_drafts = {
                key: value for key, value in list(self._assistant_drafts.items())[-79:]
                if value["until"] > now
            }
            self._assistant_drafts[token] = {
                "plan": plan, "until": now + timedelta(minutes=10), "result": None,
                "blocked": any(line.startswith("预演算不出来") for line in preview),
                "state": followup.fingerprint(self.snapshot(self.SNAPSHOT_FILES)),
            }
            return token, preview

    def checked_assistant_draft(self, token):
        item = self._assistant_drafts.get(token)
        if item is None or self.now() >= item["until"]:
            raise ValueError("预演已过期，请重新发起请求")
        if item["result"] is not None:
            return item
        if item["blocked"]:
            raise ValueError("当前方案未通过预演")
        if item["state"] != followup.fingerprint(self.snapshot(self.SNAPSHOT_FILES)):
            raise ValueError("计划相关数据已变化，请重新预演")
        return item

    def resolve_conflict(self, item, choice):
        rules = self.rules()
        rules, summary = conflict.resolve(rules, item, choice)
        (self.data / "rules.json").write_text(
            json.dumps(rules, ensure_ascii=False, indent=2) + "\n", "utf-8")
        return {"summary": summary}

    def forget_rule(self, key):
        rules = self.rules()
        events = rules.get("events") or {}
        if key not in events:
            raise ValueError("规则库里没有这一类：%s" % key)
        name = events[key].get("name") or key
        del events[key]
        rules["events"] = events
        rules["condition_templates"] = [item for item in rules.get("condition_templates") or []
                                        if item.get("event") != key]
        (self.data / "rules.json").write_text(
            json.dumps(rules, ensure_ascii=False, indent=2) + "\n", "utf-8")
        return {"summary": "不再认「%s」了；以后同类通知回到需要拆解的状态" % name}

    def learn_propose(self, payload):
        rules = self.rules()
        proposal = learnrule.propose(payload, rules.get("events") or {})
        merged = json.loads(json.dumps(rules))
        merged.setdefault("events", {})[proposal["key"]] = proposal["event"]
        merged.setdefault("condition_templates", []).extend(proposal["templates"])
        proposal["conflicts"] = conflict.detect_rules(merged)
        return proposal

    def learn_commit(self, proposal):
        import re as _re
        rules = self.rules()
        events = rules.get("events") or {}
        key = str((proposal or {}).get("key") or "").strip()
        event = (proposal or {}).get("event") or {}
        templates = (proposal or {}).get("templates") or []
        if not key or not event or not templates:
            raise ValueError("学习方案不完整")
        if key in events:
            raise ValueError("已经有这件事的规则：%s" % key)
        for index, template in enumerate(templates, 1):
            resolver = template.get("resolver")
            if resolver not in learnrule.RESOLVERS:
                raise ValueError("不支持的解析器：%s" % resolver)
            try:
                _re.compile(template.get("pattern") or "")
            except _re.error as exc:
                raise ValueError("正则写错了：%s" % exc) from exc
            params = template.get("params")
            if not isinstance(params, dict):
                raise ValueError("参数必须是对象")
            template["rule"] = "R-COND-%s-%02d" % (key[:10], index)
            template["event"] = key
        events[key] = event
        rules["events"] = events
        rules.setdefault("condition_templates", []).extend(templates)
        (self.data / "rules.json").write_text(
            json.dumps(rules, ensure_ascii=False, indent=2) + "\n", "utf-8")
        return {"name": event.get("name"),
                "summary": "学会了「%s」：%d 条门槛，以后同类通知自动认" % (event.get("name"), len(templates))}

    def intake_path(self):
        return self.data / "intake.json"

    def intake_events(self):
        path = self.intake_path()
        if not path.exists():
            return []
        try:
            data = json.loads(path.read_text("utf-8"))
            events = data.get("events") if isinstance(data, dict) else None
        except (OSError, ValueError):
            return []
        return events if isinstance(events, list) else []

    def intake_extract(self, text):
        return intake.build(text, self, self.now())

    def save_intake(self, text, payload):
        if not isinstance(payload, dict) or not payload.get("struct"):
            raise ValueError("没有拆解结果，先拆一次")
        events = self.intake_events()
        key = str(payload.get("key") or "").strip() or "new"
        if any(item.get("key") == key for item in events):
            key = "%s_%d" % (key, len(events) + 1)
        struct = payload.get("struct") or {}
        event = {
            "key": key,
            "text": str(text or "")[:2000],
            "struct": struct,
            "matches": payload.get("matches") or [],
            "actions": payload.get("actions") or [],
            "at": self.now().isoformat(timespec="minutes"),
        }
        events.append(event)
        self.intake_path().write_text(
            json.dumps({"events": events}, ensure_ascii=False, indent=2) + "\n", "utf-8")
        return {"name": struct.get("event_name") or key, "actions": event["actions"],
                "summary": "加入「%s」：%d 条行动" % (struct.get("event_name") or key,
                                                  len(event["actions"]))}

    def feedback_path(self):
        return self.data / "feedback.json"

    def save_text_feedback(self, text, contact=""):
        """设置页「帮助与反馈」的文本框：追加到 data/feedback_text.json。

        和队友那套 up/down 的 save_feedback 分开存（那个是「建议准不准」的学习信号），
        两条路各自追加，互不覆盖。
        """
        body = str(text or "").strip()
        if len(body) < 4:
            raise ValueError("反馈至少要写 4 个字")
        path = self.data / "feedback_text.json"
        items = []
        if path.exists():
            try:
                loaded = json.loads(path.read_text("utf-8"))
                if isinstance(loaded, list):
                    items = loaded
            except (OSError, ValueError):
                items = []
        entry = {"at": self.now().isoformat(timespec="minutes"), "text": body[:600],
                 "contact": str(contact or "").strip()[:60]}
        items.append(entry)
        path.write_text(json.dumps(items, ensure_ascii=False, indent=2) + "\n", "utf-8")
        return {"count": len(items), "entry": entry}

    def save_feedback(self, verdict, action_id):
        path = self.feedback_path()
        try:
            data = json.loads(path.read_text("utf-8")) if path.exists() else {}
        except (OSError, ValueError):
            data = {}
        entries = data.get("entries") if isinstance(data.get("entries"), list) else []
        entries.append({"at": self.now().isoformat(timespec="minutes"),
                        "verdict": verdict, "action": str(action_id or "")[:60]})
        data["entries"] = entries[-200:]
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf-8")
        up = len([item for item in entries if item.get("verdict") == "up"])
        down = len([item for item in entries if item.get("verdict") == "down"])
        return {"summary": "记住了：%s" % ("准" if verdict == "up" else "不准"),
                "stats": {"up": up, "down": down}}

    def add_blackout(self, start, end, reason=""):
        item = blackout.add(self.data / "blackouts.json", start, end, reason)
        return {"summary": "这几天不排事：%s～%s（%s）" % (item["start"], item["end"], item["reason"] or "没写原因"),
                "item": item}

    def clear_blackout(self, item_id=""):
        removed = blackout.clear(self.data / "blackouts.json", item_id or None)
        return {"summary": "取消成功" if removed else "没有可取消的"}

    def profile_interview_start(self):
        return profileinterview.start(self, self.compute())

    def profile_interview_answer(self, session_id, answers):
        return profileinterview.answer(self, session_id, answers)

    def set_identity(self, statement):
        statement = str(statement or "").strip()
        if len(statement) < 4:
            raise ValueError("用一句话说你想要成为什么样的人")
        item = identity.save(self.data, statement)
        return {"summary": "记下了：你想成为「%s」" % item["statement"]}

    def identity_item(self, op, kind, index=None, text=None, minutes=None):
        statement = self._identity_statement()
        if not statement:
            raise ValueError("还没有身份")
        if kind not in ("daily", "habits"):
            raise ValueError("只能改 daily 或 habits")
        if op == "update":
            return identity_routine.update_item(self, statement, kind, index, text, minutes)
        if op == "remove":
            return identity_routine.remove_item(self, statement, kind, index)
        if op == "add":
            return identity_routine.add_item(self, statement, kind, text, minutes)
        raise ValueError("只能 update / remove / add")

    def adopt_daily(self, indexes):
        statement = self._identity_statement()
        if not statement:
            raise ValueError("还没有身份")
        profile = identity_routine.build(self, statement)
        daily = profile.get("daily") or []
        picked = [daily[i] for i in indexes if 0 <= int(i) < len(daily)]
        if not picked:
            raise ValueError("至少勾一条")
        return identity_routine.save_today(self.data, picked, self.now().isoformat(timespec="minutes"))

    def toggle_daily_today(self, index):
        try:
            index = int(index)
        except (TypeError, ValueError):
            raise ValueError("缺少编号") from None
        return identity_routine.toggle_today(self.data, index, self.now().isoformat(timespec="minutes"))

    def toggle_identity_daily(self, index):
        try:
            index = int(index)
        except (TypeError, ValueError):
            raise ValueError("缺少小动作编号") from None
        return identity_routine.toggle_daily(self, index, None, self.now().isoformat(timespec="minutes"))

    def start_scheduler(self):
        """定时巡查：每 60 秒看一次，按当前时间段说话；同一小时只记一次。

        加了一层「打断预算」（budget.py）：巡查也受一天 N 次约束，
        被压下来的话并进晚间一条「今天还压了 N 条」。判定结论一条都不改。
        """
        def loop():
            while True:
                try:
                    hour = self.now().hour
                    clock = self.now().isoformat(timespec="minutes")
                    if (self.data / "followups.json").exists():
                        debuglog.guard("followups.refresh", lambda: followup.dispatch(self, {}, issue_drafts=False),
                                       data_dir=self.data)
                    facts_now = self.compute()
                    message = proactive.scheduled_message(facts_now, hour)
                    try:
                        text, slot = notify.digest(facts_now, hour, self.data)
                        if text:
                            notify.write(self.data, slot, text, clock)
                    except Exception as exc:
                        debuglog.note("scheduler.digest", exc, self.data)
                    if message:
                        allowed = budget.spend(self.data, "checkin", text=message,
                                               clock=clock)["allow"]
                        if hour >= 19:
                            # 晚间：把今天压下来的话一次说完（不算预算，只说一次）
                            tail = budget.take_deferred(self.data, clock)
                            if tail:
                                message = (message + " " if allowed else "") + tail
                            elif not allowed:
                                message = ""
                        elif not allowed:
                            message = ""
                    if message:
                        path = self.data / "agent_events.json"
                        try:
                            data = json.loads(path.read_text("utf-8")) if path.exists() else {}
                        except (OSError, ValueError):
                            data = {}
                        events = data.get("events") if isinstance(data.get("events"), list) else []
                        key = "checkin-%s-%d" % (clock[:10], hour)
                        if not any(item.get("key") == key for item in events):
                            events.append({"id": key, "kind": "checkin", "key": key,
                                           "text": message, "at": clock,
                                           "seen": False})
                            path.write_text(json.dumps({"events": events[-30:]}, ensure_ascii=False, indent=2) + "\n",
                                            "utf-8")
                except Exception as exc:
                    debuglog.note("scheduler", exc, self.data)
                time.sleep(60)

        thread = threading.Thread(target=loop, name="xz-scheduler", daemon=True)
        thread.start()

    def push_event(self, kind, text):
        """记一条「它来找你」。先过打断预算：关键变化必达，其余按一天 N 次。"""
        if not text:
            return
        decision = budget.spend(self.data, kind, text=text,
                                clock=self.now().isoformat(timespec="minutes"))
        if not decision["allow"]:
            return
        path = self.data / "agent_events.json"
        try:
            data = json.loads(path.read_text("utf-8")) if path.exists() else {}
        except (OSError, ValueError):
            data = {}
        events = data.get("events") if isinstance(data.get("events"), list) else []
        events.append({"id": uuid.uuid4().hex[:8], "kind": kind, "text": str(text)[:160],
                       "at": self.now().isoformat(timespec="minutes"), "seen": False})
        path.write_text(json.dumps({"events": events[-20:]}, ensure_ascii=False, indent=2) + "\n",
                        "utf-8")
        # 事件发生后让模型重写"它写给你的"，不阻塞请求
        try:
            def rewrite():
                try:
                    agent_notes.polish(self, self.compute(), refresh=True)
                except Exception as exc:
                    debuglog.note("push_event.polish", exc, self.data)
            threading.Thread(target=rewrite, daemon=True).start()
        except Exception:
            pass

    def unseen_events(self):
        path = self.data / "agent_events.json"
        try:
            events = json.loads(path.read_text("utf-8")).get("events") or []
        except (OSError, ValueError):
            return []
        return [item for item in events if not item.get("seen")][-4:]

    def ack_events(self, ids):
        path = self.data / "agent_events.json"
        try:
            data = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            return 0
        wanted = set(str(item) for item in (ids or []))
        count = 0
        for item in data.get("events") or []:
            if item.get("id") in wanted:
                item["seen"] = True
                count += 1
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf-8")
        return count

    def sync_calendar(self):
        return sync.sync(self.data)

    def plan_slot(self, day, period, minutes, title):
        day = int(day)
        minutes = int(minutes or 60)
        facts = self.compute()
        date_text = slotplan.next_date(self.now().isoformat(timespec="minutes"), day).isoformat()
        raw = {"events": []}
        try:
            raw = json.loads((self.data / "calendar.json").read_text("utf-8"))
        except (OSError, ValueError):
            pass
        day_events = [item for item in raw.get("events") or [] if item.get("date") == date_text]
        tt = {"slots": []}
        try:
            tt = json.loads((self.data / "timetable.json").read_text("utf-8"))
        except (OSError, ValueError):
            pass
        found = slotplan.find_slot(tt, protect.load(self.data)["blocks"], day_events,
                                   day, period, minutes)
        if not found.get("start"):
            raise ValueError(found.get("reason") or "没找到空档")
        yearplan.add(self.data, date_text, found["start"], found["end"], title, kind="chat")
        return {"summary": "%s %s–%s %s" % (date_text, found["start"], found["end"], title)}

    def import_ics(self, text):
        return ics.import_into(yearplan, self.data, text)

    def protect_add(self, text):
        return protect.add(self.data, text)

    def protect_move(self, event_id, start, end=""):
        if not start:
            raise ValueError("没有可挪的空档")
        try:
            hour, minute = str(start).split(":")
            total = int(hour) * 60 + int(minute) + 60
            end = "%02d:%02d" % divmod(min(total, 23 * 60 + 59), 60)
        except (TypeError, ValueError):
            end = start
        return protect.move(self.data, self.data / "calendar.json", event_id, start, end)

    def protect_remove(self, block_id):
        return protect.remove(self.data, block_id)

    def adopt_output(self, text, dim="思维"):
        text = str(text or "").strip()[:40]
        if len(text) < 4:
            raise ValueError("这句太短，挑一句有内容的")
        entries = self.load_positioning()
        if any(item.get("claim") == text for item in entries):
            raise ValueError("这句已经在定位里了")
        entries.append({"id": "p_" + uuid.uuid4().hex[:6], "dim": dim or "思维",
                        "claim": text, "payload": {"source": "output"},
                        "evidence": [], "missing": [], "status": "self_reported"})
        self.save_positioning(entries)
        return {"summary": "记进定位了：%s" % text}

    def decision_perspectives(self, key):
        import decision as decision_mod
        import insight
        facts = self.compute()
        cards = decision_mod.compare(facts, insight.stoplines(facts))
        card = next((item for item in cards if item.get("key") == key), None)
        if card is None:
            raise ValueError("没找到这张决策卡")
        result = decision3.build(self, card, refresh=True)
        return {"notes": result}

    def delete_memory(self, kind, item_id):
        kind = str(kind or "").strip()
        item_id = str(item_id or "").strip()
        if not item_id:
            raise ValueError("缺少要删的编号")
        if kind == "pos":
            entries = self.load_positioning()
            kept = [entry for entry in entries if entry.get("id") != item_id]
            if len(kept) == len(entries):
                raise ValueError("没找到这条定位")
            self.save_positioning(kept)
            return {"summary": "忘掉了一条定位"}
        if kind == "habit":
            import json as _json
            path = self.data / "habits.json"
            try:
                data = _json.loads(path.read_text("utf-8"))
            except (OSError, ValueError):
                data = {"habits": []}
            habits = data.get("habits") or []
            kept = [habit for habit in habits if habit.get("id") != item_id]
            if len(kept) == len(habits):
                raise ValueError("没找到这个习惯")
            path.write_text(_json.dumps({"habits": kept}, ensure_ascii=False, indent=2) + "\n",
                            "utf-8")
            return {"summary": "删掉了一个习惯"}
        raise ValueError("只能删定位或习惯")

    def year_add(self, date_text, start, end, title):
        return yearplan.add(self.data, date_text, start, end, title)

    def year_remove(self, event_id):
        return yearplan.remove(self.data, event_id)

    def settings(self):
        return settings.load(self.data)

    EXPORT_FILES = ("positioning.json", "rules.json", "habits.json",
                    "calendar.json", "timetable.json", "settings.json",
                    "prefs.json", "schedule.json")

    def export_bundle(self):
        """导出能带走的部分：种子数据 + 用户改出来的设定。

        运行时状态（marks / changelog / agent_events 这类）不导出：换台机器本来就要重新积累。
        """
        files = {}
        for name in self.EXPORT_FILES:
            path = self.data / name
            if not path.exists():
                continue
            try:
                files[name] = json.loads(path.read_text("utf-8"))
            except (OSError, ValueError):
                continue
        stamp = self.now().strftime("%Y%m%d")
        return {"files": files, "count": len(files),
                "filename": "先手备份-%s.json" % stamp,
                "summary": "打包了 %d 个文件：%s" % (len(files), "、".join(sorted(files)))}

    def settings_level(self):
        """智能程度 0–3（0 规则 / 1 润色 / 2 主写 / 3 自由），回显用。"""
        return settings.load(self.data)

    def notify_digest(self, slot=""):
        """slot 空着就按演示时钟的小时数决定早晚；结果落盘并回一条摘要。"""
        import notify as _notify
        hour = self.now().hour
        if slot == "早":
            hour = 9
        elif slot == "晚":
            hour = 20
        facts = self.compute()
        text, kind = _notify.digest(facts, hour, self.data)
        if not text:
            raise ValueError("这个时间点没有该发的提醒")
        _notify.write(self.data, kind, text, self.now().isoformat(timespec="minutes"))
        return {"slot": kind, "text": text}

    def save_settings(self, level):
        return settings.save(self.data, level)

    def agent_notes(self, refresh=False):
        data = agent_notes.polish(self, self.compute(), refresh=bool(refresh))
        return {"headline": data.get("headline") or "", "notes": data.get("notes") or [],
                "source": data.get("source") or "rules"}

    def _identity_statement(self):
        return identity.effective(self.compute(with_marks=False).get("positioning") or [], self.data)

    def identity_edit_daily(self, op, match="", action="", minutes=None, why=""):
        statement = self._identity_statement()
        if not statement:
            raise ValueError("还没有身份：先说一句你想成为什么样的人")
        return identity_routine.edit_daily(self, statement, op, match, action, minutes, why)

    def identity_edit_habit(self, op, match="", days=None, start="", minutes=None, name=""):
        statement = self._identity_statement()
        if not statement:
            raise ValueError("还没有身份")
        return identity_routine.edit_habit(self, statement, op, match, days, start, minutes, name)

    def identity_regenerate(self):
        statement = self._identity_statement()
        if not statement:
            raise ValueError("还没有身份")
        identity_routine.clear_cache(self, statement)
        profile = identity_routine.build(self, statement, refresh=True)
        return {"summary": "重新想了一遍：%s" % profile.get("description", ""),
                "profile": profile}

    def identity_profile(self, refresh=False):
        statement = identity.effective(self.compute(with_marks=False).get("positioning") or [], self.data)
        if not statement:
            raise ValueError("还没有身份：先说一句你想成为什么样的人")
        profile = identity_routine.build(self, statement, refresh=refresh)
        try:
            log = identity_routine.load_log(self.data) or {}
            done_today = list((log.get(self.now().date().isoformat()) or {}).keys())
        except Exception:
            done_today = []
        return {"ok": True, "statement": statement, "profile": profile,
                "done_today": done_today}

    def identity_adopt(self, indexes):
        statement = identity.effective(self.compute(with_marks=False).get("positioning") or [], self.data)
        if not statement:
            raise ValueError("还没有身份")
        return identity_routine.adopt(self, statement, indexes, self.now().isoformat(timespec="minutes"))

    def explore_start(self, goal):
        return explore.start(self, goal, self.compute())

    def explore_answer(self, session_id, answers):
        return explore.answer(self, session_id, answers, self.compute())

    def explore_accept(self, session_id):
        return explore.accept(self, session_id)

    def toggle_habit(self, habit_id, done=None):
        if not habit_id:
            raise ValueError("缺少习惯 id")
        return explore.toggle_habit(self, habit_id, done, self.now().isoformat(timespec="minutes"))

    def marks(self):
        path = self.data / "marks.json"
        if not path.exists():
            return {}
        try:
            data = json.loads(path.read_text("utf-8"))
            marks = data.get("marks") if isinstance(data, dict) else None
        except (OSError, ValueError):
            return {}
        if not isinstance(marks, dict):
            return {}
        # 兼容旧格式（字符串）与新格式（带时间戳）
        clean = {}
        for key, value in marks.items():
            if isinstance(value, dict):
                clean[key] = value
            elif value:
                clean[key] = {"state": str(value), "at": ""}
        return clean

    def compute(self, with_marks=True):
        # 每次算之前把「智能程度」同步给模型层：0（规则）时 chat_json 直接拒绝，
        # 让设置里那个开关真的决定要不要调模型。
        try:
            interview.MODEL_LEVEL = settings.load(self.data)["smartness"]
        except Exception:
            interview.MODEL_LEVEL = 2
        notices = self.load_notices()
        entries = self.load_positioning()
        facts = engine.run(notices, entries, self.rules(), self.now(), overrides=self.overrides())
        facts = build.apply_action_overrides(facts, self.overrides())
        if with_marks:
            facts = build.apply_marks(facts, self.marks())
        return build.apply_density(facts, self.density())

    def load_prescriptions(self):
        return build.load_prescription_data(self.data / "prescriptions.json")

    def page(self):
        notices = self.load_notices()
        entries = self.load_positioning()
        facts = engine.run(notices, entries, self.rules(), self.now(), overrides=self.overrides())
        facts = build.apply_action_overrides(facts, self.overrides())
        facts = build.apply_marks(facts, self.marks())
        facts = build.apply_density(facts, self.density())
        template = (self.web / "template.html").read_text("utf-8")
        style = build.assembled_style(self.web)
        data = self.load_prescriptions()
        return build.render(
            facts, notices, template, style,
            prescriptions=data["prescriptions"], rejected=data["rejected"], live=True,
            data_dir=self.data, qr_panel=self.qr_panel(),
        )

    def phone_url(self):
        """手机要打开的那一页：/m。端口用真正在听的（serve() 里会写回 self.port）。"""
        port = getattr(self, "port", None) or 8765
        return "http://%s:%d/m" % (lan_ip(), int(port))

    def qr_panel(self):
        """页面右下角的「扫码体验」：服务端直接画成 SVG，前端不用发请求。"""
        url = self.phone_url()
        try:
            svg = qr.svg(url, scale=4)
        except Exception:
            return ""
        return (
            '<details class="qr-panel" id="qr-panel">'
            '<summary>扫码体验</summary>'
            '<div class="qr-body">'
            '<div class="qr-code">%s</div>'
            '<p class="qr-url">%s</p>'
            '<p class="qr-tip">评委手机连同一个 Wi-Fi，微信扫这张；<br>'
            '扫不开就手动输这个地址。</p>'
            "</div></details>"
        ) % (svg, url)

    def prescribe(self):
        facts = self.compute()
        data = prescribe.generate(facts, self.rules())
        (self.data / "prescriptions.json").write_text(
            json.dumps(data, ensure_ascii=False, indent=2), "utf-8"
        )
        return {**data, "report": facts}

    def save_density(self, key):
        """日程密度落盘并重算。之前只在前端高亮，刷新就回到默认。"""
        allowed = {"light", "normal", "full"}
        if key not in allowed:
            raise ValueError("密度只能是 light / normal / full")
        path = self.data / "prefs.json"
        try:
            data = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            data = {}
        data["density"] = key
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf-8")
        return {"density": key, "report": self.compute()}

    def add_positioning(self, items, remove=None):
        """把页面上「生成定位」拆出来的条目追加进 data/positioning.json。

        注意：方法名不能叫 save_positioning —— 那是「写整张表」的方法，
        interview 正靠它落盘，同名会把它覆盖掉（payload 会被丢，判定读不到排名）。

        remove：撤销用，claim 列表。只删「完成：…」这类由本功能写进去的条目，
        种子定位（成绩、证书、目标这些）一条都不动 —— 否则一次撤销能把定位表洗掉。

        之前这块只在前端 append 行，不落盘 —— 于是点课表按钮触发刷新后，
        新增的定位就消失了。定位是判定唯一事实来源，必须落盘。
        """
        path = self.data / "positioning.json"
        data = json.loads(path.read_text("utf-8"))
        entries = data if isinstance(data, list) else data.get("entries", [])

        removed = []
        if isinstance(remove, list) and remove:
            wanted = {str(x).strip() for x in remove if str(x).strip()}
            kept = []
            for e in entries:
                claim = str(e.get("claim") or "").strip()
                if claim in wanted and claim.startswith("完成："):
                    removed.append(claim)
                    continue
                kept.append(e)
            entries = kept

        if not isinstance(items, list):
            items = []
        if not items and removed:
            self._write_positioning(path, data, entries)
            return {"added": 0, "removed": len(removed), "total": len(entries),
                    "report": self.compute()}
        if not items:
            raise ValueError("没有可写入的定位条目")

        seq = 0
        for e in entries:
            key = str(e.get("id") or "")
            if key.startswith("p"):
                try:
                    seq = max(seq, int(key[1:]))
                except ValueError:
                    pass

        added = []
        for item in items[:30]:
            if not isinstance(item, dict):
                continue
            claim = str(item.get("claim") or "").strip()[:80]
            if not claim:
                continue
            if any(claim == str(e.get("claim") or "").strip() for e in entries):
                continue
            seq += 1
            status = item.get("status") if item.get("status") in (
                "evidenced", "self_reported", "missing") else "self_reported"
            dim = str(item.get("dim") or "").strip() or "意愿"
            if dim not in ("学业", "资格", "能力", "经历", "意愿",
                           "志向", "性格", "思维", "价值观", "压力"):
                dim = "经历"  # 旧数据把维度写成了「自述」这类字面量，归一成经历
            # evidence / missing 在定位表里是数组，写字符串会让页面渲染崩（500）。
            ev = item.get("evidence")
            if isinstance(ev, list):
                evidence = ev
            elif ev and str(ev).strip() not in ("—", "-", ""):
                evidence = [{"kind": "说明", "ref": str(ev).strip()}]
            else:
                evidence = []
            ms = item.get("missing")
            if isinstance(ms, list):
                missing = ms
            elif ms and str(ms).strip() not in ("—", "-", "待补材料", ""):
                missing = [str(ms).strip()]
            else:
                missing = []
            entries.append({
                "id": "p%02d" % seq,
                "dim": dim,
                "claim": claim,
                "status": status,
                "payload": item.get("payload") if isinstance(item.get("payload"), dict) else {},
                "evidence": evidence,
                "missing": missing,
                "source": "页面补录",
            })
            added.append({"id": "p%02d" % seq, "claim": claim})

        if not added and not removed:
            return {"added": 0, "removed": 0, "total": len(entries), "report": self.compute()}
        self._write_positioning(path, data, entries)
        return {"added": len(added), "removed": len(removed), "total": len(entries),
                "items": added, "report": self.compute()}

    def _write_positioning(self, path, data, entries):
        if isinstance(data, dict):
            data["entries"] = entries
            path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf-8")
        else:
            path.write_text(json.dumps(entries, ensure_ascii=False, indent=2) + "\n", "utf-8")

    def save_rules(self, items):
        """把前端解析出来的规则写进 data/rules.json。

        解析只有一份（在前端 parseRules 里），后端只负责写盘和重算 ——
        避免同一条规则在两处实现里慢慢走偏。
        """
        if not isinstance(items, list) or not items:
            raise ValueError("没有可写入的规则")
        path = self.data / "rules.json"
        data = json.loads(path.read_text("utf-8"))
        bucket = data.setdefault("rules", {})
        # 现有最大编号，往后接着排
        seq = 0
        for key in bucket:
            if key.startswith("R-USER-"):
                try:
                    seq = max(seq, int(key.split("-")[-1]))
                except ValueError:
                    pass
        added = []
        for item in items[:20]:
            if not isinstance(item, dict):
                continue
            kind = str(item.get("kind") or "规则")[:8]
            label = str(item.get("label") or "").strip()[:60]
            if not label:
                continue
            if any(label in str(v) for v in bucket.values()):
                continue
            seq += 1
            key = "R-USER-%03d" % seq
            score = item.get("score")
            text = "%s：%s%s" % (kind, label, ("（%s 分）" % score) if score is not None else "")
            bucket[key] = text
            added.append({"id": key, "text": text})
        if not added:
            return {"added": 0, "total": len(bucket), "report": self.compute()}
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf-8")
        return {"added": len(added), "total": len(bucket), "items": added, "report": self.compute()}

    def save_timetable(self, text):
        """把粘贴/导入的课表写进 data/timetable.json，并重新参与计算。

        课表不改变排序（排序仍由卡点决定），但会影响「建议时段」与「截止时上课」标记，
        所以写盘之后要重算一次，页面刷新才能看到新结果。
        """
        raw = str(text or "").strip()
        if not raw:
            raise ValueError("课表内容不能为空")
        import timetable as tt_mod
        items = tt_mod.parse_table(raw) if "," in raw else tt_mod.parse_text(raw)
        if not items:
            raise ValueError("没认出课程行：每行写成「周一 08:00-09:40 课程名」，或导入 .csv")
        path = self.data / "timetable.json"
        old = json.loads(path.read_text("utf-8")) if path.exists() else {}
        payload = {
            "term": old.get("term", ""),
            "term_start": old.get("term_start"),
            "window": old.get("window", ["08:00", "22:00"]),
            "note": "由页面导入覆盖；共 %d 节" % len(items),
            "slots": [
                {
                    "day": it["day"], "start": it["start"], "end": it["end"],
                    "course": it.get("course", ""),
                    "week_from": it.get("week_from", 1),
                    "week_to": it.get("week_to", 18),
                }
                for it in sorted(items, key=lambda x: (x["day"], x["start"]))
            ],
        }
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", "utf-8")
        # build 模块里的 TT 是导入时读的，重载一次才能用上新课表
        try:
            import importlib
            import build as build_mod
            importlib.reload(build_mod)
        except Exception:
            pass
        return {"slots": len(items), "report": self.compute()}

    def reset(self):
        shutil.copyfile(self.data / "seed" / "positioning.json", self.data / "positioning.json")
        shutil.copyfile(self.data / "seed" / "notices.json", self.data / "raw" / "notices.json")
        tt_seed = self.data / "seed" / "timetable.json"
        if tt_seed.exists():
            shutil.copyfile(tt_seed, self.data / "timetable.json")
        prescription_path = self.data / "prescriptions.json"
        if prescription_path.exists():
            prescription_path.unlink()
        # 人工更正与改动记录也回种子：重置就该回到"没改过"的状态
        for extra in ("overrides.json", "changelog.json", "marks.json", "journal.json",
                      "timegrid.json", "decisions.json", "preferences.json", "gaps.json",
                      "agent_events.json", "prefs.json"):
            path = self.data / extra
            if path.exists():
                path.unlink()
        budget.reset(self.data)
        return {
            "positioning": self.load_positioning(),
            "report": self.compute(),
        }

    def ingest(self, text):
        if not str(text).strip():
            raise ValueError("通知原文不能为空")
        notices = self.load_notices()
        notice = {
            "id": next_notice_id(notices),
            "channel": "manual",
            "source": "粘贴",
            "published": self.now().isoformat(timespec="minutes"),
            "raw": str(text).strip(),
        }
        notices.append(notice)
        self.save_notices(notices)
        return {"notice": notice, "report": self.compute()}

    def interview(self, text, splitter=None):
        if not str(text).strip():
            raise ValueError("访谈内容不能为空")
        entries = self.load_positioning()
        candidates = (splitter or interview.split_entries)(str(text).strip())
        added = merge_entries(entries, candidates)
        self.save_positioning(entries)
        return {
            "added": added,
            "positioning": entries,
            "report": self.compute(),
        }


def parse_evidence_text(value):
    """把「公示截图：学院官网 11-20；成绩单：教务导出」解析成证据数组。"""
    text = str(value or "").strip()
    if not text or text in ("—", "-"):
        return []
    evidence = []
    for part in text.replace("，", "；").split("；"):
        part = part.strip()
        if not part:
            continue
        if "：" in part:
            kind, ref = part.split("：", 1)
        elif ":" in part:
            kind, ref = part.split(":", 1)
        else:
            kind, ref = "说明", part
        evidence.append({"kind": kind.strip()[:12] or "说明", "ref": ref.strip()[:60]})
    return evidence


def merge_entries(entries, candidates):
    """把模型候选并入定位表：补 id、走证据裁定、按 claim 去重。"""
    existing_claims = {str(entry.get("claim", "")).strip() for entry in entries}
    next_number = next_positioning_number(entries)
    added = []

    for candidate in candidates:
        claim = str(candidate.get("claim", "")).strip()
        if not claim or claim in existing_claims:
            continue
        status = candidate.get("status") or "self_reported"
        if status not in positioning.STATUSES:
            status = "self_reported"
        entry = {
            "id": "p%02d" % next_number,
            "dim": candidate.get("dim") or "未分类",
            "claim": claim,
            "status": status,
            "payload": candidate.get("payload") if isinstance(candidate.get("payload"), dict) else {},
            "evidence": candidate.get("evidence") if isinstance(candidate.get("evidence"), list) else [],
            "missing": candidate.get("missing") if isinstance(candidate.get("missing"), list) else [],
        }
        entry = positioning.adjudicate(entry)
        entries.append(entry)
        existing_claims.add(claim)
        added.append(entry)
        next_number += 1

    return added


def next_positioning_number(entries):
    numbers = []
    for entry in entries:
        digits = re.sub(r"\D", "", str(entry.get("id", "")))
        if digits:
            numbers.append(int(digits))
    return max(numbers, default=0) + 1


def next_notice_id(notices):
    numbers = []
    for notice in notices:
        digits = re.sub(r"\D", "", str(notice.get("id", "")))
        if digits:
            numbers.append(int(digits))
    return "n%02d" % (max(numbers, default=0) + 1)


def lan_ip():
    """本机在局域网里的地址（评委手机要连的就是它）。

    用 UDP connect 拿出口地址：不会真的发包，也不会像 gethostbyname 那样
    在多网卡机器上返回 127.0.0.1。
    """
    import socket as _socket
    try:
        with _socket.socket(_socket.AF_INET, _socket.SOCK_DGRAM) as sock:
            sock.settimeout(0.4)
            sock.connect(("223.5.5.5", 80))
            return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"


class Handler(BaseHTTPRequestHandler):
    server_version = "xianzuo/1.0"

    def do_GET(self):
        path, _, query = self.path.partition("?")
        if path == "/api/ping":
            app = self.server.app
            return self.send_json(200, {"ok": True, "app": "xianzuo", **app.model_status()})
        if path in ("/m", "/m/", "/mobile"):
            # 手机扫开的就是同一页：功能一模一样，靠 ui.css 里的 @media 适配窄屏
            try:
                page = self.server.app.page()
            except Exception as exc:
                return self.send_json(500, {"error": "页面生成失败：%s" % exc})
            body = page.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store, max-age=0")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            return self.wfile.write(body)
        if path in ("/qr.svg", "/qr.png"):
            import urllib.parse as _urlparse
            params = _urlparse.parse_qs(query)
            target = (params.get("u") or [""])[0].strip() or self.server.app.phone_url()
            try:
                scale = max(2, min(20, int((params.get("scale") or ["6"])[0])))
            except ValueError:
                scale = 6
            try:
                if path.endswith(".png"):
                    return self.send_bytes(200, "image/png", qr.png(target, scale=scale))
                return self.send_bytes(200, "image/svg+xml; charset=utf-8",
                                       qr.svg(target, scale=scale).encode("utf-8"))
            except ValueError as exc:
                return self.send_json(400, {"error": str(exc)})
        if path not in ("/", "/index.html"):
            return self.send_json(404, {"error": "找不到该路径"})
        try:
            page = self.server.app.page()
        except Exception as exc:
            return self.send_json(500, {"error": "页面生成失败：%s" % exc})

        # 仅用于自动化测试：?__probe=<name> 时注入一段探针，真实点击按钮并抓请求。
        # 目的是在同源环境下验证前端 fetch → 后端接口这条链路。
        probe = ""
        for pair in query.split("&"):
            if pair.startswith("__probe="):
                probe = pair.split("=", 1)[1]
        if probe:
            page = page.replace("</body>", PROBE_JS.replace("__STEP__", probe) + "</body>", 1)

        # 页面禁用缓存：改完模板后刷新就能拿到新 JS
        body = page.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store, max-age=0")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        routes = {
            "/api/interview": self.handle_interview,
            "/api/ingest": self.handle_ingest,
            "/api/intake/extract": self.handle_intake_extract,
            "/api/intake/commit": self.handle_intake_commit,
            "/api/followups": self.handle_followups,
            "/api/atomic-habits": self.handle_atomic_habits,
            "/api/model/check": self.handle_model_check,
            "/api/intake/learn/propose": self.handle_learn_propose,
            "/api/intake/learn/commit": self.handle_learn_commit,
            "/api/rules/forget": self.handle_forget_rule,
            "/api/conflict/resolve": self.handle_resolve_conflict,
            "/api/blackout/clear": self.handle_blackout_clear,
            "/api/explore/start": self.handle_explore_start,
            "/api/profile/interview/start": self.handle_profile_interview_start,
            "/api/profile/interview/answer": self.handle_profile_interview_answer,
            "/api/explore/answer": self.handle_explore_answer,
            "/api/explore/accept": self.handle_explore_accept,
            "/api/habit/toggle": self.handle_habit_toggle,
            "/api/identity/set": self.handle_identity_set,
            "/api/identity/profile": self.handle_identity_profile,
            "/api/identity/adopt": self.handle_identity_adopt,
            "/api/identity/toggle": self.handle_identity_toggle,
            "/api/identity/daily/adopt": self.handle_identity_daily_adopt,
            "/api/identity/daily/toggle": self.handle_identity_daily_toggle,
            "/api/identity/item": self.handle_identity_item,
            "/api/agent/notes": self.handle_agent_notes,
            "/api/events/ack": self.handle_events_ack,
            "/api/settings/save": self.handle_settings_save,
            "/api/year/add": self.handle_year_add,
            "/api/memory/delete": self.handle_memory_delete,
            "/api/decision/perspectives": self.handle_decision_perspectives,
            "/api/output/adopt": self.handle_output_adopt,
            "/api/protect/add": self.handle_protect_add,
            "/api/calendar/import": self.handle_calendar_import,
            "/api/calendar/sync": self.handle_calendar_sync,
            "/api/protect/move": self.handle_protect_move,
            "/api/protect/remove": self.handle_protect_remove,
            "/api/year/remove": self.handle_year_remove,
            "/api/agent/notes/save": self.handle_agent_notes_save,
            "/api/notify/digest": self.handle_notify_digest,
            "/api/export": self.handle_export,
            "/api/reset": self.handle_reset,
            "/api/prescribe": self.handle_prescribe,
            "/api/timetable": self.handle_timetable,
            "/api/rules": self.handle_rules,
            "/api/positioning": self.handle_positioning,
            "/api/density": self.handle_density,
            "/api/understand": self.handle_understand,
            "/api/assistant": self.handle_assistant,
            "/api/assistant/apply": self.handle_assistant_apply,
            "/api/assistant/reject": self.handle_assistant_reject,
            "/api/feedback": self.handle_feedback,
            "/api/positioning/update": self.handle_positioning_update,
            "/api/deadline": self.handle_deadline,
            "/api/plan": self.handle_plan,
            "/api/undo": self.handle_undo,
            "/api/action/update": self.handle_action_update,
            "/api/positioning/delete": self.handle_positioning_delete,
            "/api/timegrid": self.handle_timegrid,
            "/api/journal": self.handle_journal,
            "/api/learn": self.handle_learn,
            "/api/decision": self.handle_decision,
            "/api/mark": self.handle_mark,
        }
        route = self.path.split("?", 1)[0]
        handler = routes.get(route)
        if handler is None:
            return self.send_json(404, {"error": "找不到该路径"})
        try:
            body = self.read_json()
        except ValueError as exc:
            return self.send_json(400, {"error": str(exc)})
        try:
            if route in {
                "/api/assistant/apply", "/api/year/add", "/api/year/remove", "/api/calendar/import",
                "/api/calendar/sync", "/api/protect/add", "/api/protect/remove", "/api/protect/move",
                "/api/blackout/clear", "/api/timetable", "/api/reset", "/api/undo",
                "/api/habit/toggle", "/api/journal", "/api/identity/adopt", "/api/identity/set",
                "/api/explore/accept", "/api/memory/delete",
            }:
                with self.server.app._write_lock:
                    handler(body)
            else:
                handler(body)
        except interview.ModelUnavailable as exc:
            self.send_json(503, {"error": str(exc)})
        except explore.ExploreError as exc:
            # 会话过期、目标太短这些是「用户能改」的错误，回 400 让前端照原话说
            self.send_json(400, {"error": str(exc)})
        except ValueError as exc:
            self.send_json(400, {"error": str(exc)})
        except Exception as exc:  # 兜底：宁可回一个 JSON 错误，也别把连接掐掉
            self.send_json(500, {"error": "%s: %s" % (type(exc).__name__, exc)})

    def handle_interview(self, body):
        result = self.server.app.interview(body.get("text", ""))
        self.send_json(200, {"ok": True, **result})

    def handle_ingest(self, body):
        result = self.server.app.ingest(body.get("text", ""))
        self.send_json(200, {"ok": True, **result})

    def handle_model_check(self, body):
        self.send_json(200, {"ok": True, **self.server.app.check_model()})

    def handle_atomic_habits(self, body):
        app = self.server.app
        with app._write_lock:
            summary = atomic_habits.action(app, body, app.now())
            panel = build.atomic_habits_html(app.compute(), data_dir=app.data)
        self.send_json(200, {"ok": True, "summary": summary, "panel": panel})

    def handle_followups(self, body):
        result = followup.dispatch(self.server.app, body)
        self.send_json(200, {"ok": True, **result})

    def handle_intake_extract(self, body):
        """拆解一条新通知（不落盘）：拆解 + 对照定位 + 生成行动。"""
        result = self.server.app.intake_extract(body.get("text") or "")
        self.send_json(200, {"ok": True, **result})

    def handle_intake_commit(self, body):
        """把拆解结果加入本周：写 data/intake.json，页面按新事实重算。"""
        snap = self.server.app.snapshot(["intake.json"])
        result = self.server.app.save_intake(body.get("text") or "", body.get("payload") or {})
        self.server.app.log_change({"kind": "intake", "title": "新通知：%s" % result["name"]},
                                   "拆出 %d 条行动" % len(result["actions"]), [], snapshot=snap)
        self.server.app.push_event("ingest", proactive.AFTER_INGEST)
        self.send_json(200, {"ok": True, "summary": result["summary"],
                             "report": self.server.app.compute()})

    def handle_learn_propose(self, body):
        """看看这条通知能学成什么规则（不落盘）。"""
        result = self.server.app.learn_propose(body.get("payload") or {})
        self.send_json(200, {"ok": True, **result})

    def handle_learn_commit(self, body):
        """把学到的规则写进 rules.json：以后同类通知自动认。"""
        snap = self.server.app.snapshot(["rules.json"])
        result = self.server.app.learn_commit(body.get("proposal") or {})
        self.server.app.log_change({"kind": "rules.learned", "title": "学会一类通知"},
                                   result["summary"],
                                   [{"title": result.get("name") or "", "after": "已写入规则库"}],
                                   snapshot=snap)
        try:
            self.server.app.push_event("rules", proactive.AFTER_RULES)
        except Exception:
            pass
        self.send_json(200, {"ok": True, "summary": result["summary"],
                             "report": self.server.app.compute()})

    def handle_density(self, body):
        snap = self.server.app.snapshot(["prefs.json"])
        result = self.server.app.save_density(body.get("density"))
        self.server.app.log_change({"kind": "density.set", "title": "日程密度"},
                                   "密度改为 %s" % body.get("density"), [], snapshot=snap)
        self.send_json(200, {"ok": True, **result})

    def handle_positioning(self, body):
        result = self.server.app.add_positioning(body.get("items"), body.get("remove"))
        self.send_json(200, {"ok": True, **result})

    def handle_rules(self, body):
        snap = self.server.app.snapshot(["rules.json"])
        result = self.server.app.save_rules(body.get("rules"))
        self.server.app.log_change({"kind": "rules.add", "title": "规则库"},
                                   "写入 %d 条规则" % result.get("added", 0), [], snapshot=snap)
        self.send_json(200, {"ok": True, **result})

    def handle_timetable(self, body):
        snap = self.server.app.snapshot(["timetable.json"])
        result = self.server.app.save_timetable(body.get("text", ""))
        self.server.app.log_change({"kind": "timetable.set", "title": "课表"},
                                   "课表更新 %d 节" % result.get("slots", 0), [], snapshot=snap)
        self.send_json(200, {"ok": True, **result})

    def handle_notify_digest(self, body):
        """把一条提醒写进 data/notifications.json（页面「提醒」那行就是读它）。"""
        result = self.server.app.notify_digest(body.get("slot") or "")
        self.send_json(200, {"ok": True, **result})

    def handle_export(self, body):
        """把能带走的数据打成一份 JSON（定位/规则/习惯/日历/设置）。"""
        result = self.server.app.export_bundle()
        self.send_json(200, {"ok": True, **result})

    def handle_reset(self, body):
        result = self.server.app.reset()
        self.send_json(200, {"ok": True, **result})

    def handle_prescribe(self, body):
        result = self.server.app.prescribe()
        self.send_json(200, {"ok": True, **result})

    def handle_assistant(self, body):
        """聊天：把一句话变成待确认的修改提案，不落盘。"""
        text = str(body.get("text") or "").strip()
        if not text:
            raise ValueError("说点什么再发")
        if len(text) > 500:
            raise ValueError("一句话说清就行（500 字以内）")
        result = assistant.propose(text, self.server.app)
        if result.get("plan"):
            preview_id, preview = self.server.app.assistant_draft(result["plan"])
            result.update(preview=preview, preview_id=preview_id)
            return self.send_json(200, {"ok": True, "mode": "plan", **result})
        if (result.get("proposal") or {}).get("kind") == "profile.interview":
            data = self.server.app.profile_interview_start()
            return self.send_json(200, {"ok": True, "mode": "profile", **data,
                                        "reply": result.get("reply") or "问三个问题。"})
        if (result.get("proposal") or {}).get("kind") == "habit.explore":
            explore_result = self.server.app.explore_start(
                (result["proposal"].get("payload") or {}).get("goal") or text)
            return self.send_json(200, {"ok": True, "mode": "explore", **explore_result,
                                        "reply": result.get("reply") or "先聊两句。"})
        if (result.get("proposal") or {}).get("kind") == "answer":
            answer = assistant.answer(result["proposal"].get("payload") or {}, self.server.app)
            return self.send_json(200, {
                "ok": True, "mode": "answer", "reply": answer["reply"],
                "sources": answer["sources"], "rounds": answer["rounds"],
                "steps": answer.get("steps") or [],
                "bridges": answer.get("bridges") or [],
            })
        self.send_json(200, {"ok": True, **result})

    def handle_assistant_reject(self, body):
        """用户点了「算了」：记成负面经验，下次规划前会看到。"""
        plan = body.get("plan") if isinstance(body.get("plan"), dict) else {}
        steps = plan.get("steps") or [body.get("proposal") or {}]
        memory.record(self.data / "episodes.json", str(body.get("request") or ""),
                      steps, applied=False, summary="用户拒绝", rejected=True)
        self.send_json(200, {"ok": True})

    def handle_assistant_apply(self, body):
        """确认后才执行：再次校验，然后落盘并重算。"""
        app = self.server.app
        raw_plan = body.get("plan") if isinstance(body.get("plan"), dict) else None
        reference = body.get("preview_id")
        draft = app.checked_assistant_draft(reference) if isinstance(reference, str) and reference else None
        if draft:
            if draft["result"] is not None:
                return self.send_json(200, draft["result"])
            raw_plan = draft["plan"]
        proposal = body.get("proposal")
        if raw_plan:
            steps = raw_plan.get("steps") or []
        elif isinstance(proposal, dict):
            steps = [proposal]
        else:
            raise ValueError("缺少 proposal 或 plan")
        if not steps:
            raise ValueError("计划里没有步骤")

        before = app.compute()
        snap = app.snapshot(list(app.SNAPSHOT_FILES))
        results = []
        for index, step in enumerate(steps, 1):
            try:
                results.append(assistant.apply(step, app))
            except Exception as exc:
                app.restore_snapshot(snap)
                raise ValueError("第 %d 步失败：%s（已回滚）" % (index, exc)) from exc
        after = app.compute()
        snap = {name: content for name, content in snap.items() if app.snapshot([name])[name] != content}
        reflection = assistant.reflect(steps, before, after)
        impact = assistant.impact(before, after, steps)

        changes, summaries = [], []
        for step, result in zip(steps, results):
            changes.extend(result.get("changes") or [])
            if result.get("summary"):
                summaries.append(result["summary"])
        summary = "；".join(summaries)
        title = (raw_plan or {}).get("goal") or (steps[0].get("title") or "改动")
        entry = None
        try:
            entry = app.log_change({"kind": "plan", "title": title}, summary, changes, snapshot=snap)
        except Exception as exc:
            debuglog.note("apply.log_change", exc, app.data)
            entry = None
        try:
            memory.record(app.data / "episodes.json", str(body.get("request") or ""),
                          steps, applied=True, summary=summary)
        except Exception as exc:
            debuglog.note("apply.memory", exc, app.data)
        response = {"ok": True, "mode": "plan", "summary": summary,
                             "results": summaries, "reflection": reflection,
                             "impact": impact,
                             "change_id": (entry or {}).get("id") or "",
                             "counts": after.get("counts"), "lanes": after.get("lanes"),
                             "changes": changes}
        if draft:
            draft["result"] = response
        self.send_json(200, response)

    def handle_positioning_update(self, body):
        """定位表格里直接改一格：不经过聊天，改完照样落盘 + 重算。"""
        entry_id = str(body.get("id") or "").strip()
        if not entry_id:
            raise ValueError("缺少数目 id")
        payload = {"id": entry_id}
        for field in ("claim", "evidence", "missing", "status"):
            if field not in body:
                continue
            value = body.get(field)
            if field == "status":
                status = str(value or "").strip()
                if status not in ("evidenced", "self_reported", "missing"):
                    raise ValueError("状态只能是 有证据 / 自述 / 缺证据")
                payload["status"] = status
            elif field == "claim":
                payload["claim"] = str(value or "").strip()
            elif field == "missing":
                payload["missing"] = [part.strip() for part in str(value or "").replace("，", "、").split("、")
                                      if part.strip()]
            else:
                payload["evidence"] = parse_evidence_text(value)
        if "payload" in body:
            raw = body.get("payload")
            if not isinstance(raw, dict):
                raise ValueError("payload 必须是对象")
            clean = {}
            kind = str(raw.get("kind") or "").strip()
            if kind not in ("course", "rank", "team", "proof", "selection_proof", "cet4", "cet6"):
                raise ValueError("payload.kind 只支持：course / rank / team / proof / selection_proof / cet4 / cet6")
            clean["kind"] = kind
            if raw.get("name") is not None:
                name = str(raw.get("name") or "").strip()
                if not name:
                    raise ValueError("payload.name 不能为空")
                clean["name"] = name[:40]
            for key in ("score", "rank", "total", "min", "level"):
                if raw.get(key) is not None:
                    try:
                        clean[key] = int(raw.get(key))
                    except (TypeError, ValueError):
                        raise ValueError("payload.%s 必须是整数" % key)
            if raw.get("members") is not None:
                members = raw.get("members")
                if not isinstance(members, list):
                    raise ValueError("payload.members 必须是数组")
                clean["members"] = [str(m).strip()[:20] for m in members[:10] if str(m).strip()]
            payload["payload"] = clean
        snap = self.server.app.snapshot(["positioning.json"])
        result = assistant.update_positioning(payload, self.server.app)
        self.server.app.log_change({"kind": "positioning.update", "title": "表格内修改 %s" % entry_id},
                                   result["summary"], result.get("changes") or [], snapshot=snap)
        try:
            self.server.app.push_event("positioning", proactive.AFTER_POSITIONING)
        except Exception as exc:
            debuglog.note("update_positioning.push_event", exc, self.server.app.data)
        self.send_json(200, {"ok": True, "summary": result["summary"],
                             "changes": result.get("changes") or [], "report": result["report"]})

    def handle_deadline(self, body):
        snap = self.server.app.snapshot(["overrides.json"])
        result = assistant.set_deadline({
            "event": str(body.get("event") or "").strip(),
            "deadline": str(body.get("deadline") or "").strip(),
            "reason": "页面上手动更正",
        }, self.server.app)
        self.server.app.log_change({"kind": "deadline.set", "title": "手动改截止"},
                                   result["summary"], result.get("changes") or [], snapshot=snap)
        self.send_json(200, {"ok": True, "summary": result["summary"],
                             "changes": result.get("changes") or [], "report": result["report"]})

    def handle_plan(self, body):
        snap = self.server.app.snapshot(["overrides.json"])
        op = str(body.get("op") or "").strip()
        title = str(body.get("title") or "").strip()
        match = str(body.get("match") or "").strip()
        if not title and not match:
            raise ValueError("没说改哪一条")
        if op == "remove":
            result = assistant.remove_plan({"title": title, "match": match}, self.server.app)
        else:
            result = assistant.shift_plan({
                "title": title, "match": match,
                "days": int(body.get("days") or 0),
            }, self.server.app)
        self.server.app.log_change({"kind": "plan.%s" % op, "title": "手动调整排程"},
                                   result["summary"], result.get("changes") or [], snapshot=snap)
        try:
            self.server.app.remember_plan_hours(title or match)
        except Exception:
            pass
        self.send_json(200, {"ok": True, "summary": result["summary"],
                             "changes": result.get("changes") or [], "report": result["report"]})

    def handle_action_update(self, body):
        """任务改名 / 挪泳道：写进 overrides.actions。"""
        action_id = str(body.get("id") or "").strip()
        if not action_id:
            raise ValueError("缺少任务 id")
        # 页面传的是 slug（内部 id 不上界面），这里换回真实 id
        if ":" not in action_id:
            facts = self.server.app.compute()
            raw = action_id[len("action-"):] if action_id.startswith("action-") else action_id
            match = next((item for item in facts.get("actions") or []
                          if build.slug(item.get("id")) in (action_id, "action-" + raw)), None)
            if match is None:
                raise ValueError("没有这个任务：%s" % action_id)
            action_id = match["id"]
        patch = {}
        if "name" in body:
            name = str(body.get("name") or "").strip()
            if not name:
                raise ValueError("任务名不能为空")
            patch["name"] = name[:40]
        if "lane" in body:
            lane = str(body.get("lane") or "").strip()
            if lane not in build.LANES_ALL:
                raise ValueError("泳道只能是：%s" % "、".join(build.LANES_ALL))
            patch["lane"] = lane
        if not patch:
            raise ValueError("没有要改的字段")
        snap = self.server.app.snapshot(["overrides.json"])
        self.server.app.save_overrides({"actions": {action_id: patch}})
        report = self.server.app.compute()
        current = next((item for item in report.get("actions") or [] if item.get("id") == action_id), {})
        name = current.get("name") or action_id
        if "lane" in patch:
            summary = "把「%s」挪到「%s」" % (name, patch["lane"])
        else:
            summary = "把任务改名为「%s」" % name
        self.server.app.log_change({"kind": "action.update", "title": "任务调整"},
                                   summary, [{"label": "任务", "before": "原样", "after": name}],
                                   snapshot=snap)
        self.send_json(200, {"ok": True, "summary": summary, "report": report})

    def handle_positioning_delete(self, body):
        entry_id = str(body.get("id") or "").strip()
        if not entry_id:
            raise ValueError("缺少定位 id")
        entries = self.server.app.load_positioning()
        kept = [item for item in entries if item.get("id") != entry_id]
        if len(kept) == len(entries):
            raise ValueError("没有这条定位")
        snap = self.server.app.snapshot(["positioning.json"])
        self.server.app.save_positioning(kept)
        self.server.app.log_change({"kind": "positioning.delete", "title": "删除定位"},
                                   "删掉 %s" % entry_id, [], snapshot=snap)
        self.send_json(200, {"ok": True, "summary": "已删除 %s" % entry_id,
                             "report": self.server.app.compute()})

    def handle_timegrid(self, body):
        """记录/清除一格时间-精力。"""
        key = str(body.get("key") or "").strip()
        if not key:
            raise ValueError("缺少格子坐标")
        snap = self.server.app.snapshot(["timegrid.json"])
        result = self.server.app.save_timegrid({
            "key": key,
            "kind": str(body.get("kind") or ""),
            "label": str(body.get("label") or "")[:24],
            "energy": str(body.get("energy") or ""),
        })
        self.server.app.log_change({"kind": "timegrid", "title": "时间-精力记录"},
                                   result["summary"], [], snapshot=snap)
        self.send_json(200, {"ok": True, "summary": result["summary"], "report": result["report"]})

    def handle_journal(self, body):
        """收工复盘：一天一条，第二天首屏会读它。"""
        snap = self.server.app.snapshot(["journal.json"])
        result = self.server.app.save_journal(body)
        self.server.app.log_change({"kind": "journal", "title": "收工复盘"},
                                   result["summary"], [], snapshot=snap)
        self.send_json(200, {"ok": True, "summary": result["summary"], "report": result["report"]})

    def handle_learn(self, body):
        """用户补一句：写成知识库条目，并把缺口标成已学会。"""
        snap = self.server.app.snapshot(["gaps.json"])
        result = self.server.app.learn_from_user(body)
        self.server.app.log_change({"kind": "learn", "title": "补充知识"},
                                   result["summary"], [], snapshot=snap)
        self.send_json(200, {"ok": True, "summary": result["summary"], "report": self.server.app.compute()})

    def handle_decision(self, body):
        """在决策对比里选一个：落盘，页面显示"已选"。"""
        snap = self.server.app.snapshot(["decisions.json"])
        result = self.server.app.save_decision({
            "key": str(body.get("key") or "").strip(),
            "option": str(body.get("option") or "").strip(),
        })
        self.server.app.log_change({"kind": "decision", "title": "决策"},
                                   result["summary"], [], snapshot=snap)
        self.send_json(200, {"ok": True, "summary": result["summary"], "report": self.server.app.compute()})

    def handle_mark(self, body):
        """完成 / 跳过 / 不做：落库，整页按新事实重算。"""
        action_id = str(body.get("id") or "").strip()
        state = str(body.get("state") or "").strip()
        if not action_id:
            raise ValueError("缺少任务 id")
        if state not in ("done", "dropped", "skip", "doing", ""):
            raise ValueError("状态只能是 doing / done / dropped / skip / 空")
        snap = self.server.app.snapshot(["marks.json"])
        result = self.server.app.save_mark(action_id, state)
        self.server.app.log_change({"kind": "mark", "title": "任务状态"},
                                   result["summary"], [], snapshot=snap)
        self.send_json(200, {"ok": True, "summary": result["summary"], "report": self.server.app.compute()})

    def handle_feedback(self, body):
        """两条反馈路：带 text 的走设置页文本框，带 verdict 的走「准不准」学习信号。"""
        text = str(body.get("text") or "").strip()
        if text:
            result = self.server.app.save_text_feedback(body.get("text"), body.get("contact"))
            self.send_json(200, {"ok": True, **result})
            return
        verdict = str(body.get("verdict") or "").strip()
        if verdict not in ("up", "down"):
            raise ValueError("反馈只能是 up / down，或者在 text 里写一段话")
        result = self.server.app.save_feedback(verdict, str(body.get("action") or ""))
        self.send_json(200, {"ok": True, "summary": result["summary"], "stats": result["stats"]})

    def handle_resolve_conflict(self, body):
        """就地解决一条规则冲突：以学校为准 / 以我的为准 / 两条都保留。"""
        item = body.get("item") or {}
        choice = str(body.get("choice") or "").strip()
        if choice not in ("school", "mine", "both"):
            raise ValueError("只能选 school / mine / both")
        snap = self.server.app.snapshot(["rules.json"])
        result = self.server.app.resolve_conflict(item, choice)
        self.server.app.log_change({"kind": "rules.conflict", "title": "解决规则冲突"},
                                   result["summary"], [], snapshot=snap)
        self.send_json(200, {"ok": True, "summary": result["summary"],
                             "report": self.server.app.compute()})

    def handle_forget_rule(self, body):
        """不再认这类通知：删掉事件和它的条件模板，留快照可撤销。"""
        key = str(body.get("key") or "").strip()
        if not key:
            raise ValueError("缺少规则 key")
        snap = self.server.app.snapshot(["rules.json"])
        result = self.server.app.forget_rule(key)
        self.server.app.log_change({"kind": "rules.forget", "title": "不再认一类通知"},
                                   result["summary"], [], snapshot=snap)
        self.send_json(200, {"ok": True, "summary": result["summary"],
                             "report": self.server.app.compute()})

    def handle_blackout_clear(self, body):
        """取消"这几天不排事"。"""
        snap = self.server.app.snapshot(["blackouts.json"])
        result = self.server.app.clear_blackout(str(body.get("id") or ""))
        self.server.app.log_change({"kind": "blackout.clear", "title": "取消不可用时间"},
                                   result["summary"], [], snapshot=snap)
        self.send_json(200, {"ok": True, "summary": result["summary"],
                             "report": self.server.app.compute()})

    def handle_profile_interview_start(self, body):
        result = self.server.app.profile_interview_start()
        self.send_json(200, {"ok": True, **result})

    def handle_profile_interview_answer(self, body):
        snap = self.server.app.snapshot(["positioning.json"])
        result = self.server.app.profile_interview_answer(
            str(body.get("session") or ""), body.get("answers") or {})
        self.server.app.log_change({"kind": "profile.interview", "title": "画像访谈"},
                                   result["summary"], [], snapshot=snap)
        self.send_json(200, {"ok": True, **result, "report": self.server.app.compute()})

    def handle_explore_start(self, body):
        result = self.server.app.explore_start(str(body.get("goal") or ""))
        self.send_json(200, {"ok": True, **result})

    def handle_explore_answer(self, body):
        result = self.server.app.explore_answer(str(body.get("session") or ""),
                                                body.get("answers") or {})
        self.send_json(200, {"ok": True, **result})

    def handle_explore_accept(self, body):
        snap = self.server.app.snapshot(["habits.json"])
        result = self.server.app.explore_accept(str(body.get("session") or ""))
        self.server.app.log_change({"kind": "habit.add", "title": "加入习惯"},
                                   result["summary"], [], snapshot=snap)
        self.send_json(200, {"ok": True, "summary": result["summary"],
                             "report": self.server.app.compute()})

    def handle_calendar_sync(self, body):
        snap = self.server.app.snapshot(["calendar.json"])
        result = self.server.app.sync_calendar()
        self.server.app.log_change({"kind": "calendar.sync", "title": "同步日历"},
                                   result["summary"], [], snapshot=snap)
        self.send_json(200, {"ok": True, **result, "report": self.server.app.compute()})

    def handle_calendar_import(self, body):
        snap = self.server.app.snapshot(["calendar.json"])
        result = self.server.app.import_ics(body.get("text") or "")
        self.server.app.log_change({"kind": "calendar.import", "title": "导入日历"},
                                   "读入 %d 件" % result["added"], [], snapshot=snap)
        self.send_json(200, {"ok": True, "summary": "导入 %d 件（共识别 %d 件）" % (
            result["added"], result["total"]), **result, "report": self.server.app.compute()})

    def handle_protect_add(self, body):
        snap = self.server.app.snapshot(["protect.json"])
        result = self.server.app.protect_add(body.get("text") or "")
        self.server.app.log_change({"kind": "protect.add", "title": "加保护块"},
                                   result["summary"], [], snapshot=snap)
        self.send_json(200, {"ok": True, **result, "report": self.server.app.compute()})

    def handle_protect_move(self, body):
        snap = self.server.app.snapshot(["calendar.json"])
        result = self.server.app.protect_move(body.get("id") or "", body.get("start") or "",
                                              body.get("end") or "")
        self.server.app.log_change({"kind": "protect.move", "title": "挪开撞保护块的事"},
                                   result["summary"], [], snapshot=snap)
        self.send_json(200, {"ok": True, **result, "report": self.server.app.compute()})

    def handle_protect_remove(self, body):
        snap = self.server.app.snapshot(["protect.json"])
        result = self.server.app.protect_remove(body.get("id") or "")
        self.send_json(200, {"ok": True, **result})

    def handle_output_adopt(self, body):
        snap = self.server.app.snapshot(["positioning.json"])
        result = self.server.app.adopt_output(body.get("text") or "", body.get("dim") or "思维")
        self.server.app.log_change({"kind": "output.adopt", "title": "结论记进定位"},
                                   result["summary"], [], snapshot=snap)
        self.send_json(200, {"ok": True, **result, "report": self.server.app.compute()})

    def handle_decision_perspectives(self, body):
        snap = self.server.app.snapshot(["decision_notes.json"])
        try:
            result = self.server.app.decision_perspectives(body.get("key") or "")
        except Exception as exc:
            return self.send_json(400, {"ok": False, "error": str(exc)})
        self.server.app.log_change({"kind": "decision.roles", "title": "决策三角色"},
                                   "三个角色各说了一句", [], snapshot=snap)
        self.send_json(200, {"ok": True, **result})

    def handle_memory_delete(self, body):
        snap = self.server.app.snapshot(["positioning.json", "habits.json"])
        result = self.server.app.delete_memory(body.get("kind") or "", body.get("id") or "")
        self.server.app.log_change({"kind": "memory.delete", "title": "忘掉一条"},
                                   result["summary"], [], snapshot=snap)
        self.send_json(200, {"ok": True, **result, "report": self.server.app.compute()})

    def handle_year_add(self, body):
        snap = self.server.app.snapshot(["calendar.json"])
        result = self.server.app.year_add(body.get("date") or "", body.get("start") or "",
                                          body.get("end") or "", body.get("title") or "")
        self.server.app.log_change({"kind": "year.add", "title": "按日期排事"},
                                   result["summary"], [], snapshot=snap)
        self.send_json(200, {"ok": True, **result, "report": self.server.app.compute()})

    def handle_year_remove(self, body):
        snap = self.server.app.snapshot(["calendar.json"])
        result = self.server.app.year_remove(body.get("id") or "")
        self.send_json(200, {"ok": True, **result, "report": self.server.app.compute()})

    def handle_settings_save(self, body):
        result = self.server.app.save_settings(body.get("smartness"))
        self.send_json(200, {"ok": True, **result})

    def handle_agent_notes_save(self, body):
        result = agent_notes.save_user(self.server.app.data,
                                       body.get("notes") or [],
                                       body.get("headline") or "")
        self.send_json(200, {"ok": True, "summary": "记下你改的版本", "notes": result["notes"]})

    def handle_events_ack(self, body):
        count = self.server.app.ack_events(body.get("ids") or [])
        self.send_json(200, {"ok": True, "acked": count})

    def handle_agent_notes(self, body):
        result = self.server.app.agent_notes(bool(body.get("refresh")))
        self.server.app.log_change({"kind": "agent.notes", "title": "它写给你的"},
                                   "换了一种说法", [], snapshot=None)
        self.send_json(200, {"ok": True, **result})

    def handle_identity_daily_adopt(self, body):
        snap = self.server.app.snapshot(["identity_today.json"])
        result = self.server.app.adopt_daily(body.get("indexes") or [])
        self.server.app.log_change({"kind": "identity.daily.adopt", "title": "今天的小动作"},
                                   result["summary"], [], snapshot=snap)
        self.send_json(200, {"ok": True, **result})

    def handle_identity_item(self, body):
        result = self.server.app.identity_item(
            body.get("op") or "", body.get("kind") or "daily", body.get("index"),
            body.get("text"), body.get("minutes"))
        self.send_json(200, {"ok": True, **result})

    def handle_identity_daily_toggle(self, body):
        result = self.server.app.toggle_daily_today(body.get("index"))
        self.send_json(200, {"ok": True, **result})

    def handle_identity_toggle(self, body):
        result = self.server.app.toggle_identity_daily(body.get("index"))
        self.send_json(200, {"ok": True, **result})

    def handle_identity_profile(self, body):
        result = self.server.app.identity_profile(bool(body.get("refresh")))
        self.send_json(200, {"ok": True, **result})

    def handle_identity_adopt(self, body):
        snap = self.server.app.snapshot(["habits.json"])
        result = self.server.app.identity_adopt(body.get("indexes") or [])
        self.server.app.log_change({"kind": "habit.adopt", "title": "收进日程"},
                                   result["summary"], [], snapshot=snap)
        self.send_json(200, {"ok": True, "summary": result["summary"],
                             "report": self.server.app.compute()})

    def handle_identity_set(self, body):
        snap = self.server.app.snapshot(["identity.json"])
        result = self.server.app.set_identity(str(body.get("statement") or ""))
        self.server.app.log_change({"kind": "identity.set", "title": "身份"},
                                   result["summary"], [], snapshot=snap)
        self.send_json(200, {"ok": True, "summary": result["summary"],
                             "report": self.server.app.compute()})

    def handle_habit_toggle(self, body):
        result = self.server.app.toggle_habit(str(body.get("id") or ""),
                                              body.get("done"))
        self.send_json(200, {"ok": True, **result})

    def handle_undo(self, body):
        """撤销一条改动：把快照写回去，重算。

        不传 id = 撤销最近一次（聊天里说「撤销」就走这条）。
        以前空 id 直接报 400，助手说「撤销」反而失败 —— 这是审查报告里的 B1。
        """
        change_id = str(body.get("id") or "").strip()
        if not change_id:
            change_id = self.latest_undoable_change()
            if not change_id:
                raise ValueError("没有可撤销的改动了（最近的改动都已撤销或太旧）")
        result = self.server.app.undo_change(change_id)
        self.send_json(200, {"ok": True, "id": change_id,
                             "summary": result["summary"], "report": result["report"]})

    def latest_undoable_change(self):
        """反向找最后一条「没撤销过、还留着快照」的改动 id。"""
        for entry in reversed(self.server.app.load_changelog()):
            if entry.get("undone"):
                continue
            if entry.get("snapshot"):
                return str(entry.get("id") or "")
        return ""

    def handle_understand(self, body):
        """现场跑一次深解：模型真的去查知识库，把检索轨迹一起返回。"""
        event = str(body.get("event") or "").strip()
        if not event:
            raise ValueError("缺少 event")
        result = understand.run(event_keys=[event], offline=bool(body.get("offline")),
                                verbose=False)
        card = (result.get("tasks") or {}).get(event)
        if card is None:
            raise ValueError("没有这个事件：%s" % event)
        self.send_json(200, {"ok": True, "driver": result["driver"],
                             "stats": result["stats"], "card": card})

    def read_json(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise ValueError("Content-Length 不合法") from exc
        if length <= 0:
            raise ValueError("请求体为空")
        if length > MAX_BODY:
            raise ValueError("请求体过大")
        raw = self.rfile.read(length)
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("请求体必须是 JSON") from exc
        if not isinstance(body, dict):
            raise ValueError("请求体必须是对象")
        return body

    def send_json(self, status, payload):
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_bytes(status, "application/json; charset=utf-8", data)

    def send_bytes(self, status, content_type, data):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt, *args):
        print("[server] %s" % (fmt % args))


def serve(port=None, app=None, open_browser=True):
    """起服务。

    Windows 上 8765 有时会落进系统保留端口段（Hyper-V / WSL 会占掉几段），
    表现就是 bind 报「拒绝访问」(WinError 10013)，浏览器一片 ERR_CONNECTION_REFUSED。
    所以这里不硬绑一个端口：从首选端口往后试 16 个，能用哪个用哪个，
    并把真正在用的端口写进 out/port.txt、顺手把浏览器打开 ——
    启动脚本就不用再猜端口，也不会把报错重定向到看不见的地方。
    """
    host = os.environ.get("XIANZUO_HOST", "127.0.0.1").strip() or "127.0.0.1"
    prefer = int(port or os.environ.get("XIANZUO_PORT", "8765"))
    httpd, last_err = None, None
    for candidate in range(prefer, prefer + 16):
        try:
            httpd = ThreadingHTTPServer((host, candidate), Handler)
            break
        except OSError as exc:
            last_err = exc
            continue
    if httpd is None:
        print("[FAIL] cannot bind ports %d-%d: %s" % (prefer, prefer + 15, last_err))
        print("       likely a reserved port range (Hyper-V/WSL) on Windows.")
        print("       try another range: set XIANZUO_PORT=9785 and rerun.")
        return 2

    real = httpd.server_address[1]
    httpd.app = app or App()
    httpd.app.port = real          # 二维码要用真正在听的端口
    if httpd.app is not None:
        httpd.app.start_scheduler()
    url = "http://127.0.0.1:%d" % real
    phone = httpd.app.phone_url()

    # 把端口写出去，供启动脚本/人查
    try:
        (Path(__file__).resolve().parent / "out").mkdir(exist_ok=True)
        (Path(__file__).resolve().parent / "out" / "port.txt").write_text(str(real), "utf-8")
    except OSError:
        pass

    print("=" * 60, flush=True)
    print("  Server started: %s" % url, flush=True)
    print("  Keep this window open. Close it to stop the server.", flush=True)
    print("  Phone (same Wi-Fi): %s" % phone, flush=True)
    if host not in ("127.0.0.1", "localhost"):
        print("  [!] LAN mode: this machine is reachable on the local network.", flush=True)
    if real != prefer:
        print("  Port %d was busy, switched to %d" % (prefer, real), flush=True)
    print("=" * 60, flush=True)

    # 中文说明写文件，用记事本看；控制台只保留 ASCII，终端编码不同也不会乱
    try:
        info = Path(__file__).resolve().parent / "out" / "启动信息.txt"
        info.parent.mkdir(exist_ok=True)
        info.write_text(
            "先手 · 服务端版\n"
            "====================\n"
            "地址：%s\n"
            "手机（同一个 Wi-Fi 扫码）：%s\n"
            "这个窗口就是服务本身，关掉窗口即停止。\n"
            "浏览器没自动打开的话，把上面的地址复制到浏览器即可。\n"
            % (url, phone), encoding="utf-8")
    except OSError:
        pass

    if open_browser:
        import threading, webbrowser
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    serve()


# 自动化测试探针：拦截 fetch，按 __probe 的值真实点击对应按钮，把请求/响应塞进页面
PROBE_JS = """
<script>
window.addEventListener("load", function () {
  var step = "__STEP__";
  var out = { step: step, fetchCalls: [], checks: [] };
  // 先挂拦截，记录前端真实发出的请求体
  (function () {
    var orig = window.fetch;
    window.fetch = function (url, opts) {
      out.fetchCalls.push({ url: String(url), method: (opts && opts.method) || "GET",
                            body: (opts && opts.body) || null });
      return orig.apply(this, arguments);
    };
  })();

  function sync(method, url, body) {
    try {
      var x = new XMLHttpRequest();
      x.open(method, url, false);
      x.setRequestHeader("Content-Type", "application/json");
      x.send(body || null);
      return { status: x.status, resp: String(x.responseText).slice(0, 300) };
    } catch (e) { return { error: String(e) }; }
  }

  // 同步打四个接口，用浏览器自己的同源通道
  var cases = [
    ["density",     "/api/density",     JSON.stringify({ density: "light" })],
    ["positioning", "/api/positioning", JSON.stringify({ items: [{ dim: "资格", claim: "API 测试条目", status: "self_reported" }] })],
    ["timetable",   "/api/timetable",   JSON.stringify({ text: "周三 08:00-12:00 实验课" })],
    ["rules",       "/api/rules",       JSON.stringify({ rules: [{ kind: "加分", label: "校级二等奖", score: 2 }] })]
  ];
  cases.forEach(function (c) {
    var r = sync("POST", c[1], c[2]);
    out.checks.push({ name: c[0], url: c[1], sent: c[2], status: r.status, resp: r.resp, error: r.error });
  });

  // 再点一次密度按钮，看前端 fetch 是否真的发出（只记录，不等响应）
  try {
    window.__xianzuoShow("page-position");
    var btn = document.querySelector('[data-density="full"]');
    if (btn) btn.click();
  } catch (e) {}

  var el = document.createElement("pre");
  el.id = "reqdump";
  el.textContent = JSON.stringify(out, null, 1);
  document.body.appendChild(el);
});
</script>
"""
