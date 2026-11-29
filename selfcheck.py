# -*- coding: utf-8 -*-
"""启动前自检：能不能导入代码、端口能不能绑、静态产物能不能构建。

服务端版起不来时，八成是这三件事之一。把检查单独做成一个脚本，
启动脚本里就不用写嵌套引号，也不会有「窗口一闪就关、看不到报错」的问题。
"""
import socket
import sys
from pathlib import Path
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
PORT = 8765


def check_import():
    sys.path.insert(0, str(BASE))
    import engine  # noqa: F401
    import build     # noqa: F401
    import server    # noqa: F401
    import timetable  # noqa: F401
    import understand  # noqa: F401
    import link  # noqa: F401
    return "engine/build/server/timetable/understand imported"


def check_files():
    need = ["engine.py", "build.py", "server.py", "timetable.py",
            "understand.py", "link.py",
            "web/template.html", "web/style.css", "web/theme-dark.css",
            "data/rules.json", "data/raw/notices.json",
            "data/kb/events/scholarship.json"]
    missing = [p for p in need if not (BASE / p).exists()]
    if missing:
        raise RuntimeError("missing files: " + ", ".join(missing))
    return "%d files present" % len(need)


def check_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        s.bind(("127.0.0.1", PORT))
    except OSError as exc:
        raise RuntimeError("port %d busy (%s); close the old python window" % (PORT, exc))
    finally:
        s.close()
    return "port %d free" % PORT


def main():
    """控制台只输出 ASCII 安全文本：这样无论终端是什么编码，结论都读得懂。
    中文细节同时写进 out/selfcheck.log（UTF-8），用记事本打开看。"""
    details = []
    stamp = ""
    try:
        import os as _os, time as _time
        stamp = _time.strftime("%Y-%m-%d %H:%M", _time.localtime(_os.path.getmtime(__file__)))
    except Exception:
        stamp = "unknown"

    print("[selfcheck] xianzuo  file=%s" % stamp, flush=True)
    print("  [..] python: %d.%d.%d" % sys.version_info[:3], flush=True)
    try:
        import llmconfig
        print("  [..] model config: %s" % llmconfig.describe(), flush=True)
    except Exception:
        print("  [..] model config: unknown", flush=True)
    ok = True
    for name, fn in (("code import", check_import), ("files", check_files), ("port bind", check_port)):
        try:
            msg = fn()
            print("  [OK] %s - %s" % (name, msg), flush=True)
            details.append("OK   %s: %s" % (name, msg))
        except Exception as exc:
            ok = False
            print("  [FAIL] %s - %s" % (name, exc), flush=True)
            details.append("FAIL %s: %s" % (name, exc))

    if ok:
        print("[result] PASS  -> ready to start", flush=True)
    else:
        print("[result] FAIL  -> see FAIL line above", flush=True)

    try:
        log = BASE / "out" / "selfcheck.log"
        log.parent.mkdir(exist_ok=True)
        log.write_text("文件时间: %s\n\n" % stamp + "\n".join(details) + "\n",
                       encoding="utf-8")
        print("  [i] details written to out/selfcheck.log", flush=True)
    except Exception:
        pass
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
