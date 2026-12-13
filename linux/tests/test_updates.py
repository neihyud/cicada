from __future__ import annotations

import hashlib
import http.server
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
import urllib.error
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cicada.core import updates  # noqa: E402
from cicada.core.strings import L, LF  # noqa: E402
from cicada.core.support import Paths  # noqa: E402

try:
    from gi.repository import GLib
except ImportError:
    GLib = None

NOW = 1_000_000.0


def release(tag, assets, prerelease=False, base="https://x/"):
    return {"tag_name": tag, "html_url": "https://x/" + tag, "prerelease": prerelease,
            "assets": [{"name": a, "browser_download_url": base + a, "size": 1} for a in assets]}


def newest(rs):
    u = updates.newest_linux(updates.decode(json.dumps(rs).encode()))
    return u.version if u else None


class Versions(unittest.TestCase):
    def test_versions_compare_numerically(self):
        self.assertTrue(updates.is_newer("2.10.0", "2.9.1"))
        self.assertTrue(updates.is_newer("2.0.1", "2.0"))
        self.assertFalse(updates.is_newer("2.0", "2.0.0"))
        self.assertFalse(updates.is_newer("1.9.9", "2.0.0"))
        self.assertFalse(updates.is_newer("2.0.0", "2.0.0"))

    def test_checksum_is_found_by_name(self):
        f = "AAA111  Cicada-2.1.0-Linux.tar.gz\nBBB222 *Cicada-2.1.0-Windows-x64.zip\n"
        self.assertEqual("bbb222", updates.checksum_for(f, "Cicada-2.1.0-Windows-x64.zip"))
        self.assertEqual("aaa111", updates.checksum_for(f, "Cicada-2.1.0-Linux.tar.gz"))
        self.assertIsNone(updates.checksum_for(f, "Cicada-2.0.0-Linux.tar.gz"))

    def test_a_literal_percent(self):
        self.assertEqual("正在下载 1.3.0：42%", LF("正在下载 %@：%lld%%", "1.3.0", 42))


class Releases(unittest.TestCase):
    def test_a_release_without_the_linux_tarball_is_skipped(self):
        linux = release("v1.1.0", ["Cicada-1.1.0-Linux.tar.gz", "checksums.txt"])
        mac = release("v1.2.0", ["Cicada-1.2.0-macOS-AppleSilicon.zip", "checksums.txt"])
        self.assertEqual("1.1.0", newest([mac, linux]))
        self.assertIsNone(newest([mac]))

    def test_prereleases_are_skipped_and_newest_wins(self):
        old = release("v1.0.0", ["Cicada-1.0.0-Linux.tar.gz"])
        new = release("v1.10.0", ["Cicada-1.10.0-Linux.tar.gz"])
        beta = release("v2.0.0", ["Cicada-2.0.0-Linux.tar.gz"], prerelease=True)
        self.assertEqual("1.10.0", newest([beta, old, new]))

    def test_a_single_release_feed_still_works(self):
        one = release("v1.3.0", ["Cicada-1.3.0-Linux.tar.gz"])
        self.assertEqual("1.3.0", updates.newest_linux(updates.decode(json.dumps(one).encode())).version)

    def test_drafts_are_skipped(self):
        d = release("v3.0.0", ["Cicada-3.0.0-Linux.tar.gz"])
        d["draft"] = True
        self.assertIsNone(newest([d]))


class Schedule(unittest.TestCase):
    def test_due_when_never_checked_or_old_enough(self):
        self.assertTrue(updates.due(None, NOW, updates.EVERY))
        self.assertTrue(updates.due(NOW - 4 * 3600, NOW, updates.EVERY))
        self.assertFalse(updates.due(NOW - 3 * 3600, NOW, updates.EVERY))
        self.assertTrue(updates.due(NOW - 3601, NOW, updates.STALE))
        self.assertFalse(updates.due(NOW - 600, NOW, updates.STALE))

    def test_due_when_last_check_is_in_the_future(self):
        self.assertTrue(updates.due(NOW + 86_400, NOW, updates.EVERY))


class Install(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        Paths.home_override = os.path.join(self.dir, "home")
        self.addCleanup(setattr, Paths, "home_override", None)
        self.addCleanup(os.environ.pop, "CICADA_UPDATE_FEED", None)

    def publish(self, version="9.0.0", tree_version=None, install_ok=True, extra=None, bad_sum=False):
        name = "Cicada-%s-Linux.tar.gz" % version
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as t:
            def add(path, text, mode=0o644):
                data = text.encode()
                info = tarfile.TarInfo(path)
                info.size, info.mode = len(data), mode
                t.addfile(info, io.BytesIO(data))
            add("cicada-linux/VERSION", (tree_version or version) + "\n")
            add("cicada-linux/install.sh", "#!/bin/sh\n[ \"$1\" = --check ] && exit %d\nexit 0\n" % (0 if install_ok else 1)
                if install_ok else "#!/bin/sh\necho 'Cicada needs: libpulse0  (sudo apt install libpulse0)'\nexit 1\n", 0o755)
            if extra:
                extra(t)
        data = buf.getvalue()
        with open(os.path.join(self.dir, name), "wb") as f:
            f.write(data)
        digest = "0" * 64 if bad_sum else hashlib.sha256(data).hexdigest()
        with open(os.path.join(self.dir, "checksums.txt"), "w") as f:
            f.write("%s  %s\n" % (digest, name))
        feed = os.path.join(self.dir, "releases.json")
        with open(feed, "w") as f:
            json.dump([release("v" + version, [name, "checksums.txt"], base="file://" + self.dir + "/")], f)
        os.environ["CICADA_UPDATE_FEED"] = "file://" + feed

    def test_a_newer_release_is_found_and_remembered(self):
        self.publish("9.0.0")
        ok, u = updates.check("1.2.0")
        self.assertTrue(ok)
        self.assertEqual("9.0.0", u.version)
        self.assertIsNotNone(updates.last_checked())
        ok, u = updates.check("9.0.0")
        self.assertTrue(ok)
        self.assertIsNone(u, "the same version isn't offered")

    def test_an_unreachable_feed_fails_quietly(self):
        os.environ["CICADA_UPDATE_FEED"] = "file://" + os.path.join(self.dir, "missing.json")
        self.assertEqual((False, None), updates.check("1.0.0"))

    def test_prepare_unpacks_a_checked_release(self):
        self.publish("9.0.0")
        seen = []
        tree = updates.prepare(updates.check("1.0.0")[1], seen.append)
        self.assertTrue(os.path.isfile(os.path.join(tree, "install.sh")))
        self.assertEqual(1.0, seen[-1])

    def failure(self, **kw):
        self.publish("9.0.0", **kw)
        u = updates.check("1.0.0")[1]
        with self.assertRaises(updates.Failure) as c:
            updates.prepare(u)
        return c.exception

    def test_a_bad_checksum_is_refused(self):
        self.assertEqual("下载的文件校验不通过", self.failure(bad_sum=True).key)

    def test_the_wrong_version_inside_is_refused(self):
        self.assertEqual("下载的不是预期的版本", self.failure(tree_version="8.0.0").key)

    def test_missing_libraries_are_said_before_anything_changes(self):
        e = self.failure(install_ok=False)
        self.assertIn("sudo apt install libpulse0", e.args[0])

    def test_a_tarball_escaping_its_folder_is_refused(self):
        def evil(t):
            info = tarfile.TarInfo("../outside.txt")
            info.size = 1
            t.addfile(info, io.BytesIO(b"x"))
        self.assertEqual("更新包无效", self.failure(extra=evil).key)
        self.assertFalse(os.path.exists(os.path.join(tempfile.gettempdir(), "outside.txt")))

    def test_the_reopened_app_hears_the_result_once(self):
        os.makedirs(Paths.data(), exist_ok=True)
        with open(updates.marker_file(), "w") as f:
            f.write("ok 9.0.0\n")
        self.assertEqual(("ok", "9.0.0"), updates.take_result())
        self.assertIsNone(updates.take_result())

    def test_only_an_installed_copy_updates_in_place(self):
        self.assertIsNone(updates.install_root(), "a checkout is not ~/.local/lib/cicada")

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root writes anywhere")
    def test_a_log_another_account_left_in_the_temp_folder_doesnt_stop_the_install(self):
        home, tmp, data = (os.path.join(self.dir, n) for n in ("user", "tmp", "data"))
        os.makedirs(tmp)
        theirs = os.path.join(tmp, "cicada-update.log")
        open(theirs, "w").close()
        os.chmod(theirs, 0o444)
        tree = os.path.join(self.dir, "work", "cicada-linux")
        os.makedirs(tree)
        with open(os.path.join(tree, "install.sh"), "w") as f:
            f.write('touch "$HOME/installed"\n')
        launcher = os.path.join(home, ".local", "lib", "cicada", "bin", "cicada")
        os.makedirs(os.path.dirname(launcher))
        with open(launcher, "w") as f:
            f.write('#!/bin/sh\ntouch "$HOME/reopened"\n')
        os.chmod(launcher, 0o755)
        code = "import sys; sys.path.insert(0, %r); from cicada.core import updates; updates.hand_over(%r, '9.0.0', [])" % (
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))), tree)
        subprocess.run([sys.executable, "-c", code], check=True,
                       env=dict(os.environ, HOME=home, TMPDIR=tmp, CICADA_HOME=data))
        deadline = time.time() + 10
        while not os.path.exists(os.path.join(home, "reopened")) and time.time() < deadline:
            time.sleep(0.05)
        with open(os.path.join(data, "update-result")) as f:
            self.assertEqual("ok 9.0.0", f.read().strip())
        self.assertTrue(os.path.exists(os.path.join(home, "installed")))


class InstallScript(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.home = os.path.join(self.dir, "home")
        self.lib = os.path.join(self.home, ".local", "lib", "cicada")
        stubs = os.path.join(self.dir, "stubs")
        os.makedirs(stubs)
        with open(os.path.join(stubs, "python3"), "w") as f:
            f.write("#!/bin/sh\nexit 0\n")
        os.chmod(os.path.join(stubs, "python3"), 0o755)
        self.env = dict(os.environ, HOME=self.home, PATH=stubs + os.pathsep + os.environ.get("PATH", ""))

    def tree(self, version: str) -> str:
        src = os.path.join(self.dir, "cicada-linux-" + version)
        for path, text in {"VERSION": version + "\n", "bin/cicada": "#!/bin/sh\n", "cicada/__init__.py": "",
                           "lproj/en.lproj/Localizable.strings": "", "models/voiceprint.bin": version,
                           "cicada.svg": "<svg/>", "com.wquguru.cicada.desktop": "Exec=@BIN@\n"}.items():
            os.makedirs(os.path.dirname(os.path.join(src, path)), exist_ok=True)
            with open(os.path.join(src, path), "w") as f:
                f.write(text)
        shutil.copy(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "packaging", "install.sh"), src)
        return src

    def install(self, src: str) -> int:
        return subprocess.run(["sh", os.path.join(src, "install.sh")], env=self.env, capture_output=True).returncode

    def installed(self) -> str | None:
        try:
            with open(os.path.join(self.lib, "VERSION")) as f:
                return f.read().strip()
        except OSError:
            return None

    def test_a_new_version_replaces_the_installed_one(self):
        self.assertEqual(0, self.install(self.tree("1.0.0")))
        self.assertEqual(0, self.install(self.tree("1.1.0")))
        self.assertEqual("1.1.0", self.installed())
        with open(os.path.join(self.lib, "models", "voiceprint.bin")) as f:
            self.assertEqual("1.1.0", f.read())
        self.assertEqual(["cicada"], os.listdir(os.path.dirname(self.lib)))

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root reads anything")
    def test_a_copy_that_fails_partway_keeps_the_installed_version(self):
        self.assertEqual(0, self.install(self.tree("1.0.0")))
        src = self.tree("1.1.0")
        os.chmod(os.path.join(src, "models", "voiceprint.bin"), 0)
        self.assertNotEqual(0, self.install(src))
        self.assertEqual("1.0.0", self.installed())
        self.assertTrue(os.access(os.path.join(self.lib, "bin", "cicada"), os.R_OK))
        self.assertEqual(["cicada"], os.listdir(os.path.dirname(self.lib)))


class Notify(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        Paths.home_override = os.path.join(self.dir, "home")

    def tearDown(self):
        Paths.home_override = None

    def test_once_per_version_and_not_while_busy(self):
        self.assertTrue(updates.should_notify("1.1.0", None, False))
        self.assertTrue(updates.should_notify("1.2.0", "1.1.0", False))
        self.assertFalse(updates.should_notify("1.1.0", "1.1.0", False))
        self.assertFalse(updates.should_notify("1.1.0", None, True))

    def test_notified_is_kept_beside_last_checked(self):
        updates._remember(NOW)
        updates.remember_notified("1.1.0")
        updates._remember(NOW + 1)
        self.assertEqual(updates.notified(), "1.1.0")
        self.assertEqual(updates.last_checked(), NOW + 1)


@unittest.skipIf(GLib is None, "needs PyGObject")
class Checking(unittest.TestCase):
    def setUp(self):
        from cicada.app import updater
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        Paths.home_override = os.path.join(self.dir, "home")
        self.addCleanup(setattr, Paths, "home_override", None)
        self.answers, self.gate, self.timers = [], threading.Event(), []
        self.gate.set()

        def check(_current):
            self.gate.wait(5)
            ok, u = self.answers.pop(0)
            if ok:
                updates._remember(time.time())
            return ok, u
        self.addCleanup(setattr, updates, "check", updates.check)
        updates.check = check
        self.addCleanup(setattr, GLib, "timeout_add_seconds", GLib.timeout_add_seconds)
        GLib.timeout_add_seconds = lambda seconds, fn: self.timers.append(fn)
        nothing = lambda *_: None  # noqa: E731
        self.u = updater.Updates(SimpleNamespace(
            changed=nothing, listen=SimpleNamespace(listening=False), speak=SimpleNamespace(active=False),
            application=SimpleNamespace(withdraw_notification=nothing, send_notification=nothing)))
        self.addCleanup(self.settle)
        self.addCleanup(self.gate.set)

    def settle(self):
        deadline = time.time() + 5
        while self.u._inflight and time.time() < deadline:
            GLib.MainContext.default().iteration(False)
            time.sleep(0.005)
        while GLib.MainContext.default().iteration(False):
            pass

    def test_a_failed_click_goes_back_to_the_last_check_time(self):
        self.answers = [(False, None), (True, None)]
        self.u.check_now()
        self.settle()
        self.assertEqual(L("连不上 GitHub，请稍后再试"), self.u.detail())
        self.u._run_check(manual=False)
        self.settle()
        for fn in self.timers:
            fn()
        when = time.strftime("%H:%M", time.localtime(updates.last_checked()))
        self.assertEqual(LF("上次检查 %@", when), self.u.detail())

    def test_a_click_while_an_automatic_check_runs_gets_its_answer(self):
        self.gate.clear()
        self.answers = [(True, None)]
        self.u.started = True
        self.u.menu_opened()
        self.u.check_now()
        self.assertEqual(L("正在检查…"), self.u.detail())
        self.gate.set()
        self.settle()
        self.assertEqual(L("已是最新版本"), self.u.detail())


class _Flaky(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    requests: list = []
    stall = False

    def do_GET(self):
        _Flaky.requests.append(self.headers.get("Range"))
        start = int(self.headers["Range"][6:-1]) if self.headers.get("Range") else 0
        part = BODY[start:]
        self.send_response(206 if start else 200)
        self.send_header("Content-Length", str(len(part)))
        self.end_headers()
        if len(_Flaky.requests) == 1:
            self.wfile.write(part[:len(part) // 2])
            self.wfile.flush()
            if _Flaky.stall:
                time.sleep(1.5)
            self.close_connection = True
            return
        self.wfile.write(part)

    def log_message(self, *a):
        pass


BODY = bytes(range(256)) * 4000


class Download(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        Paths.home_override = os.path.join(self.dir, "home")
        os.makedirs(Paths.data(), exist_ok=True)
        self.addCleanup(setattr, Paths, "home_override", None)
        for k in ("http_proxy", "https_proxy", "all_proxy", "no_proxy"):
            for name in (k, k.upper()):
                if name in os.environ:
                    self.addCleanup(os.environ.__setitem__, name, os.environ.pop(name))
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Flaky)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = "http://127.0.0.1:%d/Cicada.tar.gz" % server.server_address[1]
        _Flaky.requests, _Flaky.stall = [], False

    def log(self) -> str:
        with open(Paths.log(), encoding="utf-8") as f:
            return f.read()

    def test_a_cut_off_download_picks_up_where_it_stopped(self):
        to = os.path.join(self.dir, "t")
        updates._download(self.url, to, None)
        with open(to, "rb") as f:
            self.assertEqual(BODY, f.read())
        self.assertEqual([None, "bytes=%d-" % (len(BODY) // 2)], _Flaky.requests)
        self.assertIn("stopped at %d of %d bytes, try 1 of 3 (IncompleteRead" % (len(BODY) // 2, len(BODY)), self.log())
        self.assertNotIn("http://", self.log())

    def test_a_stall_is_a_timeout_per_read_not_for_the_whole_file(self):
        _Flaky.stall = True
        old = updates.STALL
        updates.STALL = 0.5
        self.addCleanup(setattr, updates, "STALL", old)
        to = os.path.join(self.dir, "t")
        updates._download(self.url, to, None)
        with open(to, "rb") as f:
            self.assertEqual(BODY, f.read())
        self.assertRegex(self.log(), r"try 1 of 3 \((timeout|TimeoutError): timed out\)")

    def test_giving_up_says_why(self):
        with self.assertRaises(OSError):
            updates._download("http://127.0.0.1:9/x", os.path.join(self.dir, "t"), None, attempts=2)
        self.assertIn("try 2 of 2 (ConnectionRefusedError", self.log())

    def test_why_leaves_urls_out(self):
        e = urllib.error.URLError(OSError("bad https://x.example/a?token=s3cret"))
        self.assertEqual("OSError: bad <url>", updates.why(e))
        self.assertEqual("HTTP 404", updates.why(urllib.error.HTTPError("https://x/?k=1", 404, "nf", {}, None)))


if __name__ == "__main__":
    unittest.main()
