# -*- coding: utf-8 -*-
"""交互式配置模型：原来由 配置模型.bat 用 echo 拼 JSON，会把 key 写成空。

用法：
    python -X utf8 configure_model.py              交互填（推荐，双击 配置模型.bat 走这条）
    python -X utf8 configure_model.py --check      只验证现有配置能不能通（不写文件）
    python -X utf8 configure_model.py --base URL --model M --key K   非交互（脚本/答辩现场用）

写完会回读校验，最后顺手 ping 一次；ping 不通也不回滚 —— 配置本身是对的，
不通这件事会写清楚（DNS / 端口 / 401），交给 python ping.py 再看细节。
"""
from __future__ import annotations

import sys
from pathlib import Path

import modelconfig

ROOT = Path(__file__).resolve().parent
DEFAULT_BASE = "https://api.deepseek.com/v1"
DEFAULT_MODEL = "deepseek-flash"


def ask(prompt, default=""):
    tip = "%s（回车用 %s）: " % (prompt, default) if default else "%s: " % prompt
    try:
        value = input(tip).strip()
    except (EOFError, KeyboardInterrupt):
        print("\n已取消，什么都没写。")
        raise SystemExit(1)
    return value or default


def check_only():
    """只验证：读配置 → ping。返回进程码。"""
    import ping
    try:
        base, model, key = modelconfig.load_current() if hasattr(modelconfig, "load_current") else _load()
    except Exception as exc:
        print("[失败] %s" % exc)
        return 1
    print("当前配置：%s / %s / %s" % (base, model, modelconfig.mask(key)))
    return ping.probe(base, model, key)


def _load():
    import llmconfig
    return llmconfig.load()


def interactive():
    print("=" * 52)
    print("  先手 · 配置模型")
    print("  写进本目录的 %s（不要发给别人，也不要打进公开包）" % modelconfig.CONFIG_NAME)
    print("=" * 52)
    path = ROOT / modelconfig.CONFIG_NAME
    if path.exists():
        print("[提示] 已经有 %s 了，继续会覆盖它（写失败会自动回滚）。" % modelconfig.CONFIG_NAME)
        if ask("继续吗？输入 y 继续", "n").lower() not in ("y", "yes", "是"):
            print("已取消，原文件没动。")
            return 0
    base = ask("地址", DEFAULT_BASE)
    model = ask("模型", DEFAULT_MODEL)
    print("把 API key 粘进来（粘贴后回车；必须是完整的一串）")
    key = ask("key")
    return write_and_verify(base, model, key)


def write_and_verify(base, model, key):
    try:
        written = modelconfig.write_config(base, model, key, ROOT)
    except modelconfig.ConfigWriteError as exc:
        print("[失败] %s" % exc)
        return 1
    print("[完成] 已写入 %s：%s / %s / %s"
          % (modelconfig.CONFIG_NAME, written["base"], written["model"],
             modelconfig.mask(written["key"])))
    print("回读校验通过（key 与输入一致，不是空的）。")
    print()
    print("正在 ping 一次，确认这条链路真的通…")
    import ping
    code = ping.probe(written["base"], written["model"], written["key"])
    print()
    if code == 0:
        print("下一步：关掉正在跑的服务窗口，重新双击「一键启动服务.bat」。")
    else:
        print("配置本身已经写好（不走网络也能用「单文件版」）；上面是连通性诊断。")
        print("再试一次：python ping.py")
    return code


def main(argv):
    if "--check" in argv:
        return check_only()
    if "--key" in argv:
        def arg(name, default=""):
            if name in argv:
                index = argv.index(name)
                if index + 1 < len(argv):
                    return argv[index + 1]
            return default
        return write_and_verify(arg("--base", DEFAULT_BASE), arg("--model", DEFAULT_MODEL),
                                arg("--key"))
    return interactive()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
