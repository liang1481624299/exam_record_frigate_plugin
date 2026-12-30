#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""按需提权：仅在安装系统级运行时（Kiri/Docker、系统包）时弹授权，不整体以 root 运行。

- Windows：通过 PowerShell Start-Process -Verb RunAs 弹 UAC（启动器 bootstrap_env.ps1 已覆盖主流程）。
- macOS：osascript with administrator privileges 弹系统授权框。
- Linux：sudo（终端交互输入密码）；已是 root 时直接执行。
"""
import os
import shlex
import subprocess
import sys

IS_WIN = os.name == "nt"
IS_MAC = sys.platform == "darwin"


def is_admin():
    try:
        if IS_WIN:
            import ctypes
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        return os.geteuid() == 0
    except Exception:
        return False


def _mac_quote(s):
    return "'" + str(s).replace("'", "'\\''") + "'"


def run_admin(cmd, timeout=None, cwd=None):
    """以管理员权限执行命令（cmd 为列表或字符串）。返回 returncode；用户取消授权返回 126。"""
    if isinstance(cmd, str):
        cmd_list = [cmd]
    else:
        cmd_list = [str(x) for x in cmd]
    if is_admin():
        return subprocess.run(cmd_list, timeout=timeout, cwd=cwd).returncode

    if IS_MAC:
        script = " ".join(_mac_quote(x) for x in cmd_list)
        osa = f"do shell script {_mac_quote(script)} with administrator privileges"
        try:
            r = subprocess.run(["osascript", "-e", osa], timeout=timeout)
            return r.returncode
        except FileNotFoundError:
            print("  [错误] 未找到 osascript，无法请求管理员授权。")
            return 127
        except subprocess.TimeoutExpired:
            return 124
    if IS_WIN:
        # 用 PowerShell 提权启动同一个程序；参数用单引号转义
        exe = cmd_list[0]
        args = cmd_list[1:]
        arg_str = " ".join("'" + a.replace("'", "''") + "'" for a in args)
        ps = f"Start-Process -FilePath '{exe}' -ArgumentList {arg_str} -Verb RunAs -Wait"
        try:
            r = subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
                timeout=timeout)
            return r.returncode
        except FileNotFoundError:
            return 127
    # Linux / 其它 Unix
    sudo = shutil_which("sudo")
    if not sudo:
        print("  [错误] 当前不是 root 且系统没有 sudo，无法提权执行：" + " ".join(cmd_list))
        return 127
    try:
        return subprocess.run([sudo] + cmd_list, timeout=timeout, cwd=cwd).returncode
    except subprocess.TimeoutExpired:
        return 124


def shutil_which(name):
    import shutil
    return shutil.which(name)
