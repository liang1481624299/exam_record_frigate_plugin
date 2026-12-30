#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""统一终端界面：Windows / macOS / Linux 共用配色、徽标、自动换行与窗口宽度适配。"""
import os
import re
import shutil
import sys
import unicodedata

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

_ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_TOKEN_RE = re.compile(r"\s+|[A-Za-z0-9_.:/\\\-+@%#?&=~()\[\]{}<>|,;!'\"]+|.", re.UNICODE)


def _c(text, code):
    if not _USE_COLOR:
        return text
    return f"\033[{code}m{text}\033[0m"


def _icon(unicode_char, ascii_fallback):
    enc = (getattr(sys.stdout, "encoding", "") or "").lower()
    if "utf" in enc or IS_WIN:
        return unicode_char
    return ascii_fallback


def terminal_width(default=80):
    """当前终端列数（实时读取，窗口缩放后下一次输出自动适配）。"""
    cols = default
    try:
        env_cols = os.environ.get("COLUMNS")
        if env_cols:
            cols = int(env_cols)
        else:
            cols = shutil.get_terminal_size((default, 24)).columns
    except Exception:
        cols = default
    return max(24, int(cols or default))


def content_width():
    """正文最大显示宽度：跟随窗口，窄窗口留 2 列边距，超宽窗口限制在 96 列内。"""
    return max(24, min(terminal_width() - 2, 96))


def strip_ansi(text):
    return _ANSI_RE.sub("", str(text or ""))


def display_width(text):
    """按终端实际列宽计算显示宽度（中文/全角算 2 列，忽略 ANSI 控制符）。"""
    s = strip_ansi(text)
    width = 0
    for ch in s:
        if unicodedata.combining(ch):
            continue
        width += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return width


def truncate(text, width, ellipsis="…"):
    """按显示宽度截断，保留完整 ANSI？这里只处理纯文本。"""
    text = str(text or "")
    if width <= 0:
        return ""
    if display_width(text) <= width:
        return text
    ell = ellipsis if display_width(ellipsis) <= width else ""
    limit = width - display_width(ell)
    out = []
    used = 0
    for ch in text:
        w = 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
        if unicodedata.combining(ch):
            w = 0
        if used + w > limit:
            break
        out.append(ch)
        used += w
    return "".join(out).rstrip() + ell


def wrap(text, width=None):
    """将纯文本按显示宽度折行；英文优先按词断开，中文/超长 URL 自动按字符断开。"""
    width = max(8, int(width or content_width()))
    text = str(text or "")
    if not text:
        return [""]
    lines = []
    for para in text.splitlines() or [""]:
        if para == "":
            lines.append("")
            continue
        tokens = _TOKEN_RE.findall(para)
        cur = ""
        cur_w = 0
        for tok in tokens:
            tok_w = display_width(tok)
            if tok.isspace():
                if not cur:
                    continue
                if cur_w + 1 > width:
                    lines.append(cur.rstrip())
                    cur, cur_w = "", 0
                else:
                    cur += " "
                    cur_w += 1
                continue
            if cur and cur_w + tok_w > width:
                lines.append(cur.rstrip())
                cur, cur_w = "", 0
            if tok_w <= width:
                cur += tok
                cur_w += tok_w
            else:
                for ch in tok:
                    w = 0 if unicodedata.combining(ch) else (
                        2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1)
                    if cur and cur_w + w > width:
                        lines.append(cur.rstrip())
                        cur, cur_w = "", 0
                    cur += ch
                    cur_w += w
        if cur or not lines:
            lines.append(cur.rstrip())
        elif para == "":
            lines.append("")
    return lines or [""]


def _emit(prefix_plain, msg, prefix_color="", msg_color="", hanging=None):
    """输出一行带图标前缀的消息，超宽自动换行并保持悬挂缩进。"""
    msg = str(msg if msg is not None else "").strip()
    width = content_width()
    p_w = display_width(prefix_plain)
    if hanging is None:
        hanging = " " * p_w
    else:
        hanging = " " * max(0, int(hanging))
    avail = max(8, width - p_w)
    lines = wrap(msg, avail)
    for i, line in enumerate(lines):
        if i == 0:
            prefix = _c(prefix_plain, prefix_color) if prefix_color else prefix_plain
            body = _c(line, msg_color) if msg_color else line
            print(prefix + body)
        else:
            body = _c(line, msg_color) if msg_color else line
            print(hanging + body)


def banner(title, subtitle=""):
    width = content_width()
    line_char = "━" if _icon("━", "=") == "━" else "="
    line = line_char * width
    print()
    print(_c(line, _CYAN))
    head = f"  {_icon('◆', '>')} {title}"
    if display_width(head) > width:
        head = truncate(head, width)
    print(_c(head, _BOLD + ";" + _CYAN))
    if subtitle:
        for ln in wrap(str(subtitle), max(8, width - 4)):
            print("    " + _c(ln, _GRAY))
    print(_c(line, _CYAN))


def step(current, total, title):
    """步骤头：按窗口宽度自适应；窄窗口自动省略进度条或换行，绝不折成两半。"""
    width = content_width()
    left = f"▌ 步骤 {current}/{total} "
    title = str(title or "")
    bar_best = 16
    bar_min = 8
    fixed_w = display_width(left) + display_width(title)
    remain = width - fixed_w - 2  # 两个空格
    if remain >= bar_min + 2:
        bar_w = min(bar_best, remain - 2)
        filled = min(bar_w, max(0, int(round(bar_w * current / total))))
        if _icon("█", "#") == "█":
            bar = _c("█" * filled, _CYAN) + _c("░" * (bar_w - filled), _GRAY)
        else:
            bar = _c("#" * filled, _CYAN) + _c("-" * (bar_w - filled), _GRAY)
        print()
        print(_c(left, _BOLD + ";" + _CYAN) + _c(title, _BOLD) + "  [" + bar + "]")
        return
    if fixed_w <= width:
        print()
        print(_c(left, _BOLD + ";" + _CYAN) + _c(title, _BOLD))
        return
    print()
    print(_c(left.rstrip(), _BOLD + ";" + _CYAN))
    for ln in wrap(title, max(8, width - 4)):
        print("    " + _c(ln, _BOLD))


def ok(msg):
    _emit(f"  {_icon('✔', '[OK]')} ", msg, _GREEN, _GREEN)


def warn(msg):
    _emit(f"  {_icon('▲', '[!]')} ", msg, _YELLOW, _YELLOW)


def error(msg):
    _emit(f"  {_icon('✖', '[X]')} ", msg, _RED, _RED)


def info(msg):
    _emit(f"  {_icon('◆', '-')} ", msg, _CYAN)


def keyval(key, val):
    msg = str(val if val is not None else "")
    prefix = f"  • {key}："
    _emit(prefix, msg, _BLUE, "", hanging=display_width(prefix))


def pack(prefix, items, sep="  ·  ", prefix_color="", item_color="", indent=2):
    """将一组短条目按窗口宽度紧凑排布，避免一整行超长折行。"""
    width = content_width()
    prefix = str(prefix or "")
    indent_str = " " * max(indent, display_width(prefix))
    if not items:
        return
    lines = []
    cur = prefix
    cur_has = False
    cur_w = display_width(prefix)
    sep_w = display_width(sep)
    max_item_w = max(8, width - display_width(indent_str))
    for raw in items:
        item = str(raw)
        chunks = wrap(item, max_item_w) if display_width(item) > max_item_w else [item]
        for chunk in chunks:
            chunk_w = display_width(chunk)
            need = (sep_w if cur_has else 0) + chunk_w
            if cur_has and cur_w + need > width:
                lines.append(cur)
                cur = indent_str + chunk
                cur_w = display_width(cur)
                cur_has = True
            else:
                cur += (sep if cur_has else "") + chunk
                cur_w += need
                cur_has = True
    if cur_has:
        lines.append(cur)
    for i, line in enumerate(lines):
        if i == 0 and prefix_color:
            p_w = len(prefix)
            print(_c(line[:p_w], prefix_color) + (_c(line[p_w:], item_color) if item_color else line[p_w:]))
        else:
            print(_c(line, item_color) if item_color else line)


def note(msg, color=""):
    """普通说明行（无图标），用于更新日志等；自动换行并保持一级缩进。"""
    msg = str(msg if msg is not None else "").strip()
    for ln in wrap(msg, max(8, content_width() - 2)):
        print("  " + (_c(ln, color) if color else ln))


def finish(msg):
    width = content_width()
    print()
    print(_c("─" * width, _GREEN))
    _emit(f"  {_icon('✔', '[OK]')} ", msg, _GREEN, _BOLD + ";" + _GREEN)
    print(_c("─" * width, _GREEN))
    print()
