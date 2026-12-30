#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""统一终端界面：Windows / macOS / Linux 共用一套配色、徽标与步骤头。"""
import os
import sys

IS_WIN = os.name == "nt"

_VT_OK = True
if IS_WIN:
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        for std_id in (-11, -12):  # stdout / stderr
            handle = kernel32.GetStdHandle(std_id)
            mode = ctypes.c_uint32()
            if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                kernel32.SetConsoleMode(handle, mode.value | 0x0004)
    except Exception:
        _VT_OK = False

_USE_COLOR = bool(sys.stdout is not None and sys.stdout.isatty() and _VT_OK
                  and os.environ.get("NO_COLOR") is None)

# 调色板：天蓝主色 + 绿色成功 + 黄色警告 + 红色错误 + 灰色次要
_CYAN = "96"
_BLUE = "94"
_GREEN = "92"
_YELLOW = "93"
_RED = "91"
_GRAY = "90"
_BOLD = "1"


def _c(text, code):
    if not _USE_COLOR:
        return text
    return f"\033[{code}m{text}\033[0m"


def _icon(unicode_char, ascii_fallback):
    enc = (getattr(sys.stdout, "encoding", "") or "").lower()
    return unicode_char if ("utf" in enc) else ascii_fallback


def banner(title, subtitle=""):
    line = "━" * 58
    if _icon("━", "=") != "━":
        line = "=" * 58
    print()
    print(_c(line, _CYAN))
    print(f"  {_c(_icon('◆', '>'), _CYAN)} {_c(title, _BOLD + ';' + _CYAN)}")
    if subtitle:
        print(f"    {_c(subtitle, _GRAY)}")
    print(_c(line, _CYAN))


def step(current, total, title):
    bar_w = 20
    filled = min(bar_w, max(0, int(bar_w * current / total)))
    if _icon("█", "#") == "█":
        bar = _c("█" * filled, _CYAN) + _c("░" * (bar_w - filled), _GRAY)
    else:
        bar = _c("#" * filled, _CYAN) + _c("-" * (bar_w - filled), _GRAY)
    print()
    print(f"{_c('▌', _CYAN)}{_c(f' 步骤 {current}/{total} ', _BOLD + ';' + _CYAN)}"
          f"{_c(title, _BOLD)}  [{bar}]")


def ok(msg):
    print(f"  {_c(_icon('✔', '[OK]'), _GREEN)} {msg}")


def warn(msg):
    print(f"  {_c(_icon('▲', '[!]'), _YELLOW)} {_c(msg, _YELLOW)}")


def error(msg):
    print(f"  {_c(_icon('✖', '[X]'), _RED)} {_c(msg, _RED)}")


def info(msg):
    print(f"  {_c(_icon('◆', '-'), _CYAN)} {msg}")


def keyval(key, val):
    print(f"  {_c('•', _BLUE)} {_c(str(key), _GRAY)}：{val}")


def finish(msg):
    print()
    print(_c("─" * 58, _GREEN))
    print(f"  {_c(_icon('✔', '[OK]'), _GREEN)} {_c(msg, _BOLD + ';' + _GREEN)}")
    print(_c("─" * 58, _GREEN))
    print()
