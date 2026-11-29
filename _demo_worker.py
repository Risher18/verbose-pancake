# -*- coding: utf-8 -*-
"""多人演示 · 单个实例进程。

给一个独立的 base（里面有自己的 data/ web/）起一个完整的先手服务，
互不共享任何状态。由 多人演示.py 拉起来，不要直接双击。
"""
from __future__ import annotations

import sys
from http.server import ThreadingHTTPServer
from pathlib import Path

import server


def main() -> int:
    base = Path(sys.argv[1]).resolve()
    port = int(sys.argv[2])
    app = server.App(base=base)
    httpd = ThreadingHTTPServer(("127.0.0.1", port), server.Handler)
    httpd.app = app
    app.port = port
    app.start_scheduler()
    print("worker ready %d %s" % (port, base.name), flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
