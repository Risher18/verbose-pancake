# -*- coding: utf-8 -*-
"""测模型连接：任何机器上一键验证"这个 API 到底通不通"。

用法：
    python ping.py            用当前配置发一个最小请求
    python ping.py <base> <key>   临时指定地址与 key，不写任何文件

为什么单独做这个：
    「队友那边一直没收到请求」这类问题，卡的是"到底有没有发出去"。
    把连通性做成一条命令，就不用靠猜 —— 通了是通的，不通会直接告诉你
    是 DNS 解析失败、连不上端口、还是 key 无效。
"""
from __future__ import annotations

import json
import socket
import sys
import urllib.error
import urllib.parse
import urllib.request

import llmconfig


def probe(base, model, key):
    print("地址   : %s" % base)
    print("模型   : %s" % model)
    print("密钥   : %s" % ("已提供（%d 字符，末尾 %s）" % (len(key), key[-4:]) if key else "未提供"))

    # 1) DNS / 网络可达性：先把"连不上"和"key 不对"分开
    try:
        host = urllib.parse.urlparse(base).hostname
        port = urllib.parse.urlparse(base).port or (443 if base.startswith("https") else 80)
        print("主机   : %s:%s" % (host, port))
        with socket.create_connection((host, port), timeout=8):
            print("[ OK ] 端口可达")
    except Exception as exc:
        print("[失败] 连不上 %s：%s" % (base, exc))
        print("       如果是 127.0.0.1，说明这个服务只在对方本机；换台机器要换成可访问的地址。")
        return 2

    # 2) 发一个最小请求，看 HTTP 层
    url = base.rstrip("/") + "/chat/completions"
    payload = {"model": model, "messages": [{"role": "user", "content": "ping"}], "max_tokens": 4}
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + key},
    )
    print("请求   : POST %s" % url)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = resp.read().decode("utf-8", "replace")
        print("[ OK ] HTTP %d，收到响应 %d 字节" % (resp.status, len(body.encode())))
        try:
            data = json.loads(body)
            content = data.get("choices", [{}])[0].get("message", {}).get("content", "")
            print("       模型回话：%s" % (content or "（空）")[:60])
        except ValueError:
            print("       响应不是标准 JSON，前 120 字：%s" % body[:120])
        print("\n[结论] 这条链路是通的。对方服务端应该能看到这次请求。")
        return 0
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:200]
        print("[失败] HTTP %d：%s" % (exc.code, detail))
        if exc.code in (401, 403):
            print("       密钥不对或权限不足 —— 找提供方要一个可用的 key。")
        elif exc.code == 404:
            print("       路径不对 —— base 应该到 /v1 这一层，不要带 /chat/completions。")
        return 3
    except Exception as exc:
        print("[失败] 请求出错：%s" % exc)
        return 3


def main(argv):
    if len(argv) >= 3:
        base, key = argv[1], argv[2]
        model = argv[3] if len(argv) > 3 else llmconfig.DEFAULT_MODEL
        print("（使用命令行参数，不读配置文件）\n")
        return probe(base, model, key)

    print("（使用项目配置：%s）\n" % llmconfig.describe())
    try:
        base, model, key = llmconfig.load()
    except llmconfig.ConfigError as exc:
        print(exc)
        print("\n也可以直接把地址和 key 写在命令行：")
        print("    python ping.py https://你的地址/v1 你的key")
        return 1
    return probe(base, model, key)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
