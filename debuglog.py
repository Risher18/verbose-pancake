# -*- coding: utf-8 -*-
"""把被吞掉的异常落到 data/debug.log —— 「静默失败」至少可查。

审查报告 B3 的原话：120 处 `except Exception` 静默吞异常，页面少一块 / 功能没生效时
无法定位。全量替换风险太大，所以先给一条统一出口：

    note("标签", exc)                记一行
    guard("标签", lambda: 可能失败的调用(), 默认值)   失败就记一行并给默认值

日志格式（一行一条，好 grep）：
    2026-11-26 00:40:11  [scheduler]  TimeoutError: timed out  (server.py:723)

只写本地文件，不发任何请求；超过 MAX_BYTES 自动轮转成 debug.log.1。
"""
from __future__ import annotations

import traceback
from datetime import datetime
from pathlib import Path

LOG_NAME = "debug.log"
MAX_BYTES = 200 * 1024
DEFAULT_DIR = Path(__file__).resolve().parent / "data"


def _target(data_dir=None):
    root = Path(data_dir) if data_dir else DEFAULT_DIR
    return root / LOG_NAME


def _rotate(path):
    try:
        if path.exists() and path.stat().st_size > MAX_BYTES:
            backup = path.with_suffix(path.suffix + ".1")
            if backup.exists():
                backup.unlink()
            path.rename(backup)
    except OSError:
        pass


def note(label, exc=None, data_dir=None, extra=""):
    """记一行诊断。永不抛异常 —— 诊断代码自己不能把业务搞挂。"""
    try:
        path = _target(data_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        _rotate(path)
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if exc is None:
            detail = str(extra or "").strip() or "（没有异常对象）"
        else:
            detail = "%s: %s" % (exc.__class__.__name__, str(exc).strip().splitlines()[0]
                                 if str(exc).strip() else "")
            frame = traceback.extract_tb(exc.__traceback__)[-1] if exc.__traceback__ else None
            if frame is not None:
                detail += "  (%s:%d)" % (Path(frame.filename).name, frame.lineno)
            if extra:
                detail += "  " + str(extra)
        with path.open("a", encoding="utf-8") as handle:
            handle.write("%s  [%s]  %s\n" % (stamp, str(label)[:40], detail[:400]))
        return detail
    except Exception:
        return ""


def guard(label, func, default=None, data_dir=None):
    """跑一个可能失败的调用：失败记一行，返回默认值。"""
    try:
        return func()
    except Exception as exc:
        note(label, exc, data_dir)
        return default


def tail(data_dir=None, lines=40):
    """给诊断脚本用：读最后几行。"""
    path = _target(data_dir)
    if not path.exists():
        return []
    try:
        return path.read_text("utf-8").splitlines()[-lines:]
    except OSError:
        return []
