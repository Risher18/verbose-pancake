# -*- coding: utf-8 -*-
"""写 config.local.json 的唯一入口（配置模型.bat 调它）。

为什么不再用 bat 的 `echo {"key": "%KEY%"}`：
    变量没捕获到时会把 `{"base":"","model":"","key":""}` 覆盖到好配置上，
    上一轮实测就发生过一次 key 被清空。echo 拼接还怕 `"` `&` `^` 这些字符。

所以这里做三件事：
    1. 写前校验：地址像 URL、模型非空、key 长度合理（不许空）；
    2. 写后回读：json.load 出来逐字段比对，跟输入不一致就不算成功；
    3. 失败回滚：先备份旧文件，校验不过就把备份放回去，绝不留下半份空配置。
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

CONFIG_NAME = "config.local.json"
MIN_KEY_LEN = 8


class ConfigWriteError(RuntimeError):
    """写入失败（校验不过 / 回读不一致），消息里写清原因。"""


def validate(base, model, key):
    base = str(base or "").strip()
    model = str(model or "").strip()
    key = str(key or "").strip()
    if not base:
        raise ConfigWriteError("地址不能为空（例：https://api.deepseek.com/v1）")
    if not (base.startswith("http://") or base.startswith("https://")):
        raise ConfigWriteError("地址要以 http:// 或 https:// 开头")
    if not model:
        raise ConfigWriteError("模型名不能为空（例：deepseek-flash）")
    if not key:
        raise ConfigWriteError("key 是空的：什么都没写，原配置没动")
    if len(key) < MIN_KEY_LEN:
        raise ConfigWriteError("key 只有 %d 个字符，看起来粘贴不全：什么都没写" % len(key))
    if any(ch.isspace() for ch in key):
        raise ConfigWriteError("key 里有空格/换行，粘贴时多带了字符：什么都没写")
    return base, model, key


def write_config(base, model, key, root=None):
    """校验 → 备份 → 写 → 回读比对。返回写好的 dict。"""
    root = Path(root) if root else Path(__file__).resolve().parent
    base, model, key = validate(base, model, key)
    path = root / CONFIG_NAME
    backup = root / (CONFIG_NAME + ".bak")

    if path.exists():
        shutil.copyfile(path, backup)

    payload = {"base": base, "model": model, "key": key}
    try:
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", "utf-8")
        written = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError) as exc:
        _restore(path, backup)
        raise ConfigWriteError("写入失败：%s" % exc) from exc

    if written.get("key") != key or written.get("base") != base or written.get("model") != model:
        _restore(path, backup)
        raise ConfigWriteError("写进去的内容和输入对不上（已回滚）")
    return written


def _restore(path, backup):
    try:
        if backup.exists():
            shutil.copyfile(backup, path)
        elif path.exists():
            path.unlink()
    except OSError:
        pass


def mask(key):
    key = str(key or "")
    if len(key) <= 6:
        return "（已填，%d 字符）" % len(key)
    return "%s…%s（%d 字符）" % (key[:4], key[-4:], len(key))
