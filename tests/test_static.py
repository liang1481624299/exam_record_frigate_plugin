# -*- coding: utf-8 -*-
"""跨平台静态自检：CI 中运行，不依赖摄像头 / Docker / 网络。"""
import importlib.util
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "bin"


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


log_report = load_module("log_report", BIN / "log_report.py")


class SanitizeTest(unittest.TestCase):
    def test_masks_credentials(self):
        out = log_report.sanitize("password=hunter2 token: abcdef")
        self.assertEqual(out, "password=<已脱敏> token=<已脱敏>")

    def test_masks_github_tokens(self):
        out = log_report.sanitize("token=ghp_abcdefghijklmnopqrstuvwxyz012345")
        self.assertNotIn("ghp_", out)

    def test_masks_public_ip_keeps_private(self):
        out = log_report.sanitize("server 8.8.8.8:443 / 192.168.1.5 / 10.0.0.1")
        self.assertIn("x.x.x.x:443", out)
        self.assertIn("192.168.1.5", out)
        self.assertIn("10.0.0.1", out)

    def test_keeps_version_numbers(self):
        self.assertEqual(log_report.sanitize("wsl: 3.0.5.0"), "wsl: 3.0.5.0")

    def test_masks_windows_username(self):
        out = log_report.sanitize(r"C:\Users\Shiroko\Desktop\x")
        self.assertEqual(out, r"C:\Users\<USER>\Desktop\x")


class EntrypointsTest(unittest.TestCase):
    def test_expected_files_exist(self):
        names = [
            "Windows启动控制台.cmd", "Windows停止控制台.cmd",
            "linux启动控制台.sh", "linux停止控制台.sh",
            "mac启动控制台.command", "mac停止控制台.command",
            "bin/launcher.py", "bin/server/app.py", "bin/log_report.py",
            "bin/run_watchdog.py", "bin/run_frigate_log.py", "bin/log_paths.py",
        ]
        missing = [n for n in names if not (ROOT / n).is_file()]
        self.assertEqual(missing, [])

    def test_unix_scripts_use_lf(self):
        names = ("linux启动控制台.sh", "linux停止控制台.sh", "mac启动控制台.command", "mac停止控制台.command")
        for name in names:
            data = (ROOT / name).read_bytes()
            self.assertNotIn(b"\r\n", data, name + " 含 CRLF，Unix 下会 bad interpreter")

    def test_gitee_fallback_source_configured(self):
        gitee = "https://gitee.com/liangdong_xu/exam_record_frigate_plugin.git"
        self.assertIn(gitee, (BIN / "update.py").read_text(encoding="utf-8"))
        self.assertIn(gitee, (BIN / "bootstrap_update.ps1").read_text(encoding="utf-8"))
        for name in ("linux启动控制台.sh", "mac启动控制台.command"):
            self.assertIn(gitee, (ROOT / name).read_text(encoding="utf-8"), name + " 缺少 Gitee 备用源")

    def test_auto_log_report_wiring(self):
        launcher = (BIN / "launcher.py").read_text(encoding="utf-8")
        self.assertIn("run_watchdog.py", launcher)
        self.assertIn("运行结束自动上报（正常停止）", launcher)
        self.assertIn("launcher.log", launcher)
        watchdog = (BIN / "run_watchdog.py").read_text(encoding="utf-8")
        self.assertIn("控制台服务无响应或已退出", watchdog)
        self.assertIn("考试录制中采集进程未运行", watchdog)
        report = (BIN / "log_report.py").read_text(encoding="utf-8")
        self.assertIn("github_report.txt", report)
        self.assertIn("_discover_log_paths", report)
        self.assertIn("log/ 日志目录清单", report)
        log_paths = load_module("log_paths_test", BIN / "log_paths.py")
        for cat in ("startup", "python", "frigate", "capture", "mediamtx", "docker"):
            self.assertIn(cat, log_paths.CATEGORIES)
        self.assertEqual(log_paths.rel_for("launcher.log"), "startup/launcher.log")
        self.assertEqual(log_paths.rel_for("mediamtx.log"), "mediamtx/mediamtx.log")
        self.assertNotIn("open_browser=True", launcher)
        self.assertIn("自动模式下不会打开浏览器", report)
        for name in ("Windows启动控制台.cmd", "linux启动控制台.sh", "mac启动控制台.command"):
            self.assertNotIn("--auto --open", (ROOT / name).read_text(encoding="utf-8"), name + " 自动上报不应打开浏览器")
        self.assertLessEqual(len(log_report._fit_issue_body("x" * 70000)), log_report.ISSUE_BODY_LIMIT)


if __name__ == "__main__":
    unittest.main()
