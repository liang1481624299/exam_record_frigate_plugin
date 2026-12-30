#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""终端界面小工具：统一启动器与更新脚本的提示样式（Windows / Linux / macOS 通用）。"""
import os
import sys

_IS_WIN = os.name == "nt"
_VT_OK = True
if _IS_WIN and sys.stdout.isatty():
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)
        mode = ctypes.c_uint32()
        if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            kernel32.SetConsoleMode(handle, mode.value | 0x0004)
    except Exception:
        _VT_OK = False

_USE_COLOR = bool(sys.stdout.isatty() and _VT_OK and os.environ.get("NO_COLOR") is None)


def paint(text, code):
    if not _USE_COLOR:
        return text
    return f"\033[{code}m{text}\033[0m"


def banner(title, subtitle=None):
    print()
    print(paint("─" * 56, "90"))
    print("  " + paint(title, "1;96"))
    if subtitle:
        print("  " + paint(subtitle, "90"))
    print(paint("─" * 56, "90"))


def step(idx, total, title):
    print(f"\n  [{idx}/{total}] " + paint(title, "1"))


def ok(msg):
    print("  " + paint("[完成]", "92") + " " + msg)


def warn(msg):
    print("  " + paint("[警告]", "93") + " " + msg)


def error(msg):
    print("  " + paint("[错误]", "91") + " " + msg)


def info(msg):
    print("      " + msg)


def keyval(label, value):
    print(f"      {label}: {value}")


def finish(msg):
    print("\n  " + paint("[就绪]", "92") + " " + msg)