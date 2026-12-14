import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest

from aitestlib import browser
from aitestlib.cli import same_page_url


GPU_FATAL = (
    "sandbox initialization failed: Operation not permitted\n"
    "ERROR:content/browser/gpu/gpu_process_host.cc:1042] GPU process exited unexpectedly: exit_code=6\n"
    "FATAL:content/browser/gpu/gpu_data_manager_impl_private.cc:385] GPU process isn't usable. Goodbye."
)
LOCK_DENIED = (
    "ERROR:chrome/browser/process_singleton_posix.cc:334] Failed to unlink "
    "/Users/example/.aitest/chrome-profile/SingletonLock: Operation not permitted (1)\n"
    "ERROR:chrome/browser/process_singleton_posix.cc:349] Failed to create "
    "/Users/example/.aitest/chrome-profile/SingletonLock: Operation not permitted (1)"
)


class DiagnoseTest(unittest.TestCase):
    def test_gpu_sandbox_failure_suggests_no_sandbox(self):
        hints = browser.diagnose(GPU_FATAL)
        self.assertTrue(any("--no-sandbox" in hint for hint in hints))
        self.assertTrue(browser.needs_no_sandbox(GPU_FATAL))

    def test_profile_write_denial_points_at_permissions(self):
        hints = browser.diagnose(LOCK_DENIED)
        self.assertTrue(any("不可写" in hint for hint in hints))
        self.assertFalse(browser.needs_no_sandbox(LOCK_DENIED))

    def test_port_in_use_is_named(self):
        hints = browser.diagnose("ERROR:devtools_http_handler.cc: bind() failed: Address already in use")
        self.assertTrue(any("端口被占用" in hint for hint in hints))

    def test_missing_devtools_port_is_named(self):
        hints = browser.diagnose("未等到 Chrome 写入 DevToolsActivePort")
        self.assertTrue(any("DevToolsActivePort" in hint for hint in hints))


class ProfileTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="aitest profile ")
        self.addCleanup(self.tmp.cleanup)
        self.profile = os.path.join(self.tmp.name, "profile")

    def test_fresh_profile_is_writable_and_left_clean(self):
        notes = browser.prepare_profile(self.profile)
        self.assertEqual(notes, [])
        self.assertTrue(os.path.isdir(self.profile))
        self.assertFalse(os.path.exists(os.path.join(self.profile, ".aitest-write-probe")))

    @unittest.skipUnless(os.name == "posix", "SingletonLock 是 POSIX 符号链接")
    def test_dead_singleton_lock_is_removed(self):
        os.makedirs(self.profile)
        process = subprocess.Popen([sys.executable, "-c", ""])
        process.wait()
        for name in ("SingletonLock", "SingletonSocket", "SingletonCookie"):
            os.symlink(f"{socket.gethostname()}-{process.pid}", os.path.join(self.profile, name))

        notes = browser.prepare_profile(self.profile)

        self.assertFalse(os.path.lexists(os.path.join(self.profile, "SingletonLock")))
        self.assertTrue(any("已清理" in note for note in notes))

    @unittest.skipUnless(os.name == "posix", "SingletonLock 是 POSIX 符号链接")
    def test_live_singleton_lock_is_not_removed(self):
        os.makedirs(self.profile)
        lock = os.path.join(self.profile, "SingletonLock")
        os.symlink(f"{socket.gethostname()}-{os.getpid()}", lock)

        with self.assertRaisesRegex(browser.ProfileError, "已有浏览器在运行"):
            browser.prepare_profile(self.profile)
        self.assertTrue(os.path.lexists(lock))


class LaunchTest(unittest.TestCase):
    def test_build_command_appends_extra_args_before_url(self):
        cmd = browser.build_command(
            "/bin/chrome", 9222, "/tmp/profile", "https://example.test",
            ("--no-sandbox", "--disable-gpu"))
        self.assertEqual(cmd[:2], ["/bin/chrome", "--remote-debugging-port=9222"])
        self.assertIn("--user-data-dir=/tmp/profile", cmd)
        self.assertEqual(cmd[-3:], ["--no-sandbox", "--disable-gpu", "https://example.test"])

    def test_test_profile_disables_password_leak_bubble(self):
        cmd = browser.build_command("/bin/chrome", 9222, "/tmp/profile")
        self.assertIn("--disable-features=PasswordLeakDetection,AutofillServerCommunication", cmd)
        self.assertIn("--password-store=basic", cmd)

    def test_new_log_path_stays_under_home_when_writable(self):
        with tempfile.TemporaryDirectory() as home:
            path = browser.new_log_path(home, 2)
            self.assertEqual(Path(path).parent, Path(home) / "logs")
            self.assertTrue(path.endswith("-2.log"))

    def test_exited_process_fails_fast_with_log_and_hint(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = os.path.join(tmp, "chrome.log")
            Path(log_path).write_text(GPU_FATAL, encoding="utf-8")
            process = subprocess.Popen([sys.executable, "-c", ""])
            process.wait()

            started = time.monotonic()
            with self.assertRaises(browser.BrowserLaunchError) as ctx:
                browser.wait_ready("http://127.0.0.1:1", timeout=10,
                                   process=process, log_path=log_path)
            elapsed = time.monotonic() - started

        self.assertIn("立即退出", str(ctx.exception))
        self.assertIn("--no-sandbox", str(ctx.exception))
        self.assertEqual(ctx.exception.log_path, log_path)
        self.assertLess(elapsed, 3.0)

    def test_confirm_alive_rejects_process_that_exits(self):
        process = subprocess.Popen([sys.executable, "-c", ""])
        process.wait()
        with self.assertRaises(browser.BrowserLaunchError):
            browser.confirm_alive(process, "http://127.0.0.1:1", hold=1.0)


if __name__ == "__main__":
    unittest.main()


class OpenReuseTest(unittest.TestCase):
    def test_same_page_url_ignores_hash_and_trailing_slash(self):
        base = "https://demo.test/orders"
        self.assertTrue(same_page_url(base, base))
        self.assertTrue(same_page_url(base + "/", base))
        self.assertTrue(same_page_url(base + "#/detail", base))
        self.assertFalse(same_page_url(base, "https://demo.test/orders-archive"))
        self.assertFalse(same_page_url(base, "https://demo.test/orders?page=2"))
