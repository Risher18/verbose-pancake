# -*- coding: utf-8 -*-
"""多人演示 · 一群评委同时扫码，各玩各的，互不影响。

做法：给每个浏览器分一套独立的 data/，各自起一个完整的 server 进程，
前面用一个 8765 的转发口按 cookie 分流。每个评委看到的都是**活服务**，
但「完成 / 不做 / 撤销」只写进他自己那一套。

用法：
    python -X utf8 多人演示.py                 # 6 套实例，转发口 8765
    python -X utf8 多人演示.py --n 8 --port 8765
    python -X utf8 多人演示.py --n 3 --port 8801   # 本地试，不占现场端口

关掉窗口 = 转发口和所有实例一起停。
"""
from __future__ import annotations

import argparse
import http.client
import http.server
import random
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent
SESS = BASE / "_demo_sessions"
COOKIE = "xz_demo"
WORKER_BASE = 8770


def free_port(start: int) -> int:
    for port in range(start, start + 200):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise RuntimeError("找不到空闲端口")


def prepare(n: int) -> list[Path]:
    if SESS.exists():
        shutil.rmtree(SESS, ignore_errors=True)
    seed = BASE / "_demo_seed" / "data"
    src_data = seed if seed.is_dir() else BASE / "data"
    src_web = BASE / "_demo_seed" / "web"
    src_web = src_web if src_web.is_dir() else BASE / "web"
    bases = []
    for i in range(1, n + 1):
        d = SESS / ("s%d" % i)
        d.mkdir(parents=True)
        shutil.copytree(src_data, d / "data")
        shutil.copytree(src_web, d / "web")
        bases.append(d)
    return bases


def wait_port(port: int, timeout: float = 40.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.5)
            if sock.connect_ex(("127.0.0.1", port)) == 0:
                return True
        time.sleep(0.3)
    return False


class Hub(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # noqa: A003
        pass

    # ---- 路由表（类属性，由 main 填） ----
    routes: dict[str, int] = {}
    lock = threading.Lock()
    order: list[str] = []
    next_index = 0
    workers: list = []

    def do_GET(self):
        self._forward("GET")

    def do_HEAD(self):
        self._forward("HEAD")

    def do_POST(self):
        self._forward("POST")

    def do_PUT(self):
        self._forward("PUT")

    # ---- 分流 ----
    def _sid(self):
        raw = self.headers.get("Cookie") or ""
        for part in raw.split(";"):
            key, _, val = part.strip().partition("=")
            if key == COOKIE and val:
                return val
        return ""

    def _assign(self):
        with Hub.lock:
            if not Hub.order:
                return ""
            sid = Hub.order[Hub.next_index % len(Hub.order)]
            Hub.next_index += 1
            if sid not in Hub.routes:
                return ""
            return sid

    def _forward(self, method: str):
        sid = self._sid()
        fresh = False
        if sid not in Hub.routes:
            sid = self._assign()
            fresh = True
        if not sid:
            self._plain(503, "演示实例还没起来，稍等几秒再刷新。")
            return

        port = Hub.routes[sid]
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else None

        drop = {"host", "connection", "keep-alive", "proxy-connection",
                "accept-encoding", "cookie", "content-length"}
        headers = {k: v for k, v in self.headers.items() if k.lower() not in drop}
        headers["Host"] = "127.0.0.1:%d" % port
        if body is not None:
            headers["Content-Length"] = str(len(body))

        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
            conn.request(method, self.path, body=body, headers=headers)
            resp = conn.getresponse()
            data = resp.read()
            status, resp_headers = resp.status, resp.getheaders()
            conn.close()
        except Exception as exc:  # noqa: BLE001
            self._plain(502, "实例 %s 没响应：%s" % (sid, exc))
            return

        self.send_response(status)
        for key, value in resp_headers:
            if key.lower() in ("transfer-encoding", "connection", "content-length",
                               "date", "server", "keep-alive"):
                continue
            self.send_header(key, value)
        self.send_header("X-Xianshou-Demo", "multi")
        self.send_header("Content-Length", str(len(data)))
        if fresh:
            self.send_header("Set-Cookie", "%s=%s; Path=/; Max-Age=14400" % (COOKIE, sid))
        self.end_headers()
        if method != "HEAD":
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _plain(self, code: int, text: str):
        payload = ("<!doctype html><meta charset=utf-8>"
                   "<body style='font:16px/1.7 system-ui;padding:40px'>%s</body>" % text).encode("utf-8")
        self.send_response(code)
        self.send_header("X-Xianshou-Demo", "multi")
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def main() -> int:
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except Exception:
        pass
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--n", type=int, default=6)
    parser.add_argument("--worker-base", type=int, default=WORKER_BASE)
    args = parser.parse_args()

    print("")
    print("  先手 · 多人演示（每个评委一套独立实例）")
    print("  ----------------------------------------------")
    print("[1/3] 准备 %d 套独立数据……" % args.n)
    bases = prepare(args.n)

    print("[2/3] 启动 %d 个实例进程……" % args.n)
    workers = []
    routes = {}
    next_port = args.worker_base
    for idx, base in enumerate(bases, start=1):
        port = free_port(next_port)
        next_port = port + 1
        proc = subprocess.Popen(
            [sys.executable, "-X", "utf8", "_demo_worker.py", str(base), str(port)],
            cwd=str(BASE),
        )
        workers.append(proc)
        routes["s%d" % idx] = port
        print("      s%d -> 127.0.0.1:%d" % (idx, port))

    ready = [wait_port(p, 45) for p in routes.values()]
    if not all(ready):
        print("[2/3] [!] 有实例没起来：%s" % ready)
        for proc in workers:
            proc.terminate()

    Hub.routes = routes
    Hub.order = list(routes.keys())
    Hub.workers = workers
    random.shuffle(Hub.order)

    print("[3/3] 转发口：http://127.0.0.1:%d" % args.port)
    httpd = http.server.ThreadingHTTPServer(("0.0.0.0", args.port), Hub)
    httpd.daemon_threads = True
    print("")
    print("  每个浏览器第一次打开会分到一套独立实例，各自 4 小时；")
    print("  同一浏览器刷新还是那一套，互不干扰。")
    print("  按 Ctrl+C 结束（会停掉全部实例）。")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        print("\n  正在关闭 %d 个实例……" % len(workers))
        for proc in workers:
            try:
                proc.terminate()
            except Exception:
                pass
        time.sleep(0.5)
        for proc in workers:
            try:
                proc.kill()
            except Exception:
                pass
    return 0


if __name__ == "__main__":
    sys.exit(main())

