# -*- coding: utf-8 -*-
"""大模型配置：一个地方读，四个脚本共用。

之前 perceive.py / perceive_schedule.py / ai_test.py 各自写死了一个绝对路径，
形如 C:\\Users\\<某个人的用户名>\\...\\config.local.json ——
那是某台机器上的位置。换台机器就读不到，脚本必挂，模型那边自然也收不到任何请求。

现在按这个顺序找：
  1. 环境变量 XIANZUO_LLM_ENDPOINT / _MODEL / _KEY
  2. 项目根的 config.local.json  {"base": "...", "model": "...", "key": "..."}
  3. 项目根的 config.json（同上格式）
都找不到就抛 ConfigError，把三种配法写清楚。

注意：config.local.json 含密钥，**不要打进提交包**。包里只放 config.local.json.example。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

BASE = Path(__file__).resolve().parent
# 队友选的 deepseek-flash 是推理模型：reasoning 也占 max_tokens，
# 所以 interview.build_payload 默认给到 4000（队友的设计，保留）。
# 注意 max_tokens 太小（比如 50）会被 reasoning 吃光，content 返回空 —— 这不是模型不可用。
DEFAULT_MODEL = "deepseek-flash"


class ConfigError(RuntimeError):
    """没有可用的模型配置。"""


def _from_env():
    base = os.environ.get("XIANZUO_LLM_ENDPOINT")
    key = os.environ.get("XIANZUO_LLM_KEY")
    if base and key:
        return base, os.environ.get("XIANZUO_LLM_MODEL", DEFAULT_MODEL), key
    return None


def _from_file():
    for name in ("config.local.json", "config.json"):
        path = BASE / name
        if not path.exists():
            continue
        try:
            data = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError) as exc:
            raise ConfigError("%s 读取失败：%s" % (name, exc)) from exc
        base = data.get("base") or data.get("endpoint")
        key = data.get("key") or data.get("api_key")
        if base and key:
            return base, data.get("model", DEFAULT_MODEL), key
    return None


def load():
    """返回 (base, model, key)。没有配置就抛 ConfigError，信息要能照着做。"""
    found = _from_env() or _from_file()
    if found:
        return found
    raise ConfigError(
        "没有找到模型配置。三选一：\n"
        "  1. 设环境变量（推荐，评审机器上不留文件）：\n"
        "       set XIANZUO_LLM_ENDPOINT=https://api.deepseek.com/v1\n"
        "       set XIANZUO_LLM_MODEL=deepseek-flash\n"
        "       set XIANZUO_LLM_KEY=你的key\n"
        "  2. 在项目根建 config.local.json：\n"
        '       {"base": "https://api.deepseek.com/v1", "model": "deepseek-flash", "key": "你的key"}\n'
        "  3. 把 config.local.json.example 复制成 config.local.json 再填 key。\n"
        "说明：只有「感知 / 处方 / 访谈 / 码道稳定性测试」需要模型，\n"
        "      判定、构建、单文件版、服务端四个接口都不需要。"
    )


def available():
    """有没有可用配置（给"离线降级"判断用，不抛异常）。"""
    try:
        load()
        return True
    except ConfigError:
        return False


def describe():
    """一句话描述当前用的是哪个来源（日志/自检里打出来）。"""
    if _from_env():
        return "环境变量 XIANZUO_LLM_*"
    for name in ("config.local.json", "config.json"):
        if (BASE / name).exists():
            return "配置文件 %s" % name
    return "未配置（只能用离线模式）"
