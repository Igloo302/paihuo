"""`paihuo server ts <archive or folder>`: what is wrong with it is found while the old server still runs.

As in test_server_switch.py, launchd and the servers are a model in this process.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import tarfile
import unittest
from unittest import mock

import paihuo_switch
from tests import test_service_file as service_file
from tests.test_server_switch import HERE, SAYS, TRACE, SwitchCase, everything, new_server, packed, read, write

OTHER = "linux-x64" if HERE != "linux-x64" else "linux-arm64"


class ArchiveTest(SwitchCase):
    def setUp(self):
        super().setUp()
        self.kind = service_file.Launchd
        self.first_start(self.kind)
        self.name = "paihuo-%s.tar.gz" % HERE
        self.archive = os.path.join(self.home, "downloads", self.name)
        os.makedirs(os.path.dirname(self.archive))

    def refused(self, source, *words):
        self.calls, before = [], everything(self.install_dir)
        answer = self.server(self.kind, "ts", source, code=1)
        self.assertEqual(answer["code"], "bad_archive", answer)
        said = answer["message"] + answer["detail"]
        for word in words:
            self.assertIn(word, said)
        self.assertEqual((self.calls, self.up), ([], "python"))
        self.assertEqual((everything(self.install_dir), self.left()), (before, []))
        return answer

    def test_the_kinds_of_archives_and_a_folder(self):
        for end in ("tar.gz", "tar.xz"):
            path = packed(self.source, os.path.join(self.home, "paihuo-%s.%s" % (HERE, end)))
            self.assertEqual(self.server(self.kind, "ts", path)["status"], "switched")
        # The folder that is in the archive, or the one that somebody has unpacked it in.
        around = os.path.join(self.home, "around")
        shutil.copytree(self.source, os.path.join(around, "paihuo"))
        for path in (around, os.path.join(around, "paihuo"), os.path.join(self.install_dir, "app")):
            self.assertEqual(self.server(self.kind, "ts", path)["status"], "switched")
            found = everything(os.path.join(self.install_dir, "app"))
            self.assertEqual(sorted(found), ["RUNTIME", "docs/plugins.md", "paihuo", "paihuo.mjs"])

    def test_what_is_no_archive(self):
        self.refused(os.path.join(self.home, "none.tar.gz"), "找不到")
        self.refused(write(self.archive, "no archive"), "没能解压")
        whole = read(packed(self.source, self.archive))
        self.refused(write(self.archive, whole[: len(whole) // 2]), "没能解压")
        self.refused(write(self.archive, whole[:-8] + b"another "), "没能解压")  # All is there, but for the right sum.
        self.refused(self.home, "paihuo.mjs")
        pipe = os.path.join(self.home, "pipe")
        os.mkfifo(pipe)
        self.refused(pipe, "找不到")
        for name in ("node", "paihuo.mjs", "RUNTIME"):
            broken = new_server(os.path.join(self.home, "without-" + name))
            os.unlink(os.path.join(broken, name))
            for source in (broken, packed(broken, self.archive)):
                self.refused(source, "缺少 " + name)
        # The folder in which ts/pack leaves its archives has some of the files too.
        self.refused(os.path.dirname(self.archive), "缺少 node")
        shutil.copy(os.path.join(self.source, "paihuo.mjs"), os.path.dirname(self.archive))
        self.assertIn(self.archive, self.refused(os.path.dirname(self.archive), "缺少 node")["hints"][0])
        if os.geteuid():
            closed = os.path.join(self.source, "docs")
            os.chmod(closed, 0)
            self.addCleanup(os.chmod, closed, 0o755)
            self.refused(self.source, "没能解压", "Permission denied")

    def test_the_rights_of_the_files(self):
        self.addCleanup(os.umask, os.umask(0o022))
        for name, mode in (("node", 0o600), ("docs/plugins.md", 0o666), ("paihuo.mjs", 0o777)):
            os.chmod(os.path.join(self.source, name), mode)
        self.server(self.kind, "ts", self.source)
        found = everything(os.path.join(self.install_dir, "app"))
        modes = {name: mode for name, (_bytes, mode) in found.items()}
        self.assertEqual((modes["paihuo"], modes["docs/plugins.md"], modes["paihuo.mjs"]), (0o755, 0o644, 0o755))

    def test_one_that_fills_the_disk(self):
        size = sum(len(content) for content, _mode in everything(self.source).values())
        for source in (self.source, packed(self.source, self.archive)):
            with mock.patch("paihuo_switch.MOST_BYTES", size - 1):
                self.refused(source, "超过")
        with mock.patch("paihuo_switch.MOST_BYTES", size):
            self.assertEqual(self.server(self.kind, "ts", self.archive)["status"], "switched")

    def test_another_platform(self):
        for system in ("darwin", "linux"):
            for cpu in ("arm64", "x64"):
                path = packed(self.source, os.path.join(self.home, "paihuo-%s-%s.tar.gz" % (system, cpu)))
                if (system, cpu) != tuple(HERE.split("-")):
                    self.refused(path, "%s-%s" % (system, cpu), HERE)
        # A file can have any name, and an Intel program runs on Apple silicon too.
        self.says = subprocess.CompletedProcess([], 0, SAYS % OTHER, "")
        self.refused(self.source, OTHER, HERE)

    def test_a_program_that_does_not_start_here(self):
        usage = "usage: node paihuo.mjs [folder]"  # So says one from before --version.
        for says, words in (
            (subprocess.CompletedProcess([], 2, "", usage), ("太旧",)),
            (subprocess.CompletedProcess([], -9, "", ""), ("-9",)),
            (subprocess.CompletedProcess([], 1, "", TRACE), ("（TypeError: the real reason）",)),
            (subprocess.CompletedProcess([], 1, SAYS % HERE, ""), ("启动不了",)),
            (subprocess.CompletedProcess([], 0, "v24.0.0", ""), ("v24.0.0",)),
            (OSError(8, "Exec format error"), ("Exec format error",)),
            (subprocess.TimeoutExpired("x", 1), ("没有回答",)),
        ):
            self.says = says
            self.refused(self.source, *words)

    def test_nothing_gets_out_of_its_folder(self):
        def entry(name, **fields):
            info = tarfile.TarInfo(name)
            for field, value in fields.items():
                setattr(info, field, value)
            return [(info, b"x")]

        away = os.path.join(self.home, "away")
        for more in (
            entry("paihuo/../../away"),
            entry("../away"),
            entry(away),
            entry("away"),
            entry("paihuo"),
            entry("paihuo/docs/./x"),
            entry("paihuo//x"),
            entry("paihuo/link", type=tarfile.SYMTYPE, linkname="/etc/hosts"),
            entry("paihuo/link", type=tarfile.LNKTYPE, linkname="paihuo/node"),
            entry("paihuo/pipe", type=tarfile.FIFOTYPE),
            entry("paihuo/../x", type=tarfile.DIRTYPE),
            entry("paihuo/paihuo.mjs"),  # A second one.
        ):
            self.refused(packed(self.source, self.archive, more=more), os.path.basename(more[0][0].name))
            self.assertFalse(os.path.lexists(away))
        self.refused(packed(self.source, self.archive, name="other"), "other")
        for path in (os.path.join(self.source, "link"), os.path.join(self.source, "docs", "link")):
            os.symlink("/etc", path)
            self.refused(self.source, "link")
            os.unlink(path)

    def test_the_sums_next_to_it(self):
        packed(self.source, self.archive)
        sums = os.path.join(os.path.dirname(self.archive), "SHA256SUMS")
        right = hashlib.sha256(read(self.archive)).hexdigest()
        self.assertEqual(self.server(self.kind, "ts", self.archive)["sum_checked"], False)
        write(sums, "%s  RUNTIME\n%s  %s\n" % ("0" * 64, right, self.name))
        self.assertEqual(self.server(self.kind, "ts", self.archive)["sum_checked"], True)
        self.server(self.kind, "python")
        shutil.rmtree(os.path.join(self.install_dir, "app"))
        forms = ("%s  ", "%s *", "%s  ./", "%s  dist/", "%s  /x/")
        others = ["%s *" + self.name + "\r", "%s  paihuo.mjs", "SHA256 (x/paihuo-1) = %s"]
        for line in [form + self.name for form in forms] + others:
            for wrong in ("0" * 64, "A" * 64):
                write(sums, line % wrong + "\n")
                self.refused(self.archive, "SHA256SUMS")
        # A browser may have changed the name, and the list may be that of another program.
        renamed = os.path.join(os.path.dirname(self.archive), "paihuo-%s (1).tar.gz" % HERE)
        os.rename(self.archive, renamed)
        for line in ("%s  " + self.name, "SHA256 (" + self.name + ") = %s"):
            for found in (right, right.upper()):
                write(sums, line % found + "\n")
                self.assertEqual(self.server(self.kind, "ts", renamed)["sum_checked"], True)
        write(sums, "%s  other.zip\n" % ("0" * 64))
        self.assertEqual(self.server(self.kind, "ts", renamed)["sum_checked"], False)
        self.assertIn("SHA256SUMS 里没有它", self.server(self.kind, "ts", renamed, as_json=False))
        os.unlink(sums)
        self.assertIn("旁边没有它的 SHA256SUMS", self.server(self.kind, "ts", renamed, as_json=False))

    def test_what_is_not_ours_stays(self):
        mine = write(os.path.join(self.install_dir, "app", "notes.txt"), "mine")
        answer = self.server(self.kind, "ts", self.source, code=1)
        self.assertEqual((answer["code"], read(mine), self.up, self.left()), ("app_not_ours", b"mine", "python", ["app"]))
        shutil.rmtree(os.path.dirname(mine))
        mine = write(os.path.dirname(mine), "mine")
        answer = self.server(self.kind, "ts", self.source, code=1)
        self.assertEqual((answer["code"], read(mine), self.up), ("app_not_ours", b"mine", "python"))

    def test_what_a_broken_switch_has_left_as_the_source(self):
        whole = everything(self.source)
        old, fresh = [os.path.join(self.install_dir, name) for name in ("app.old", "app.new")]
        for folder in (old, fresh):
            shutil.copytree(self.source, folder)
        answer = self.server(self.kind, "ts", fresh, code=1)
        self.assertEqual((answer["code"], everything(fresh), everything(old)), ("bad_archive", whole, whole))
        self.assertEqual(self.server(self.kind, "ts", old)["status"], "switched")
        self.assertEqual(self.left(), ["app"])

    def test_without_one(self):
        answer = self.server(self.kind, "ts", code=2)
        self.assertIn("安装目录里没有新版服务", answer["message"])
        self.assertIn("README", answer["hints"][0])

    def test_the_name_of_this_computer(self):
        for system, machine, translated, name in (
            ("Darwin", "arm64", "", "darwin-arm64"),
            ("Darwin", "x86_64", "0\n", "darwin-x64"),
            ("Darwin", "x86_64", "1\n", "darwin-arm64"),  # A Python for Intel on Apple silicon.
            ("Linux", "aarch64", "", "linux-arm64"),
            ("Linux", "x86_64", "", "linux-x64"),
            ("Linux", "riscv64", "", "linux-riscv64"),
        ):
            done = subprocess.CompletedProcess([], 0, translated, "")
            with mock.patch("platform.system", return_value=system), mock.patch("platform.machine", return_value=machine):
                with mock.patch("paihuo_cli.subprocess.run", return_value=done):
                    self.assertEqual(paihuo_switch.this_platform(), name)


if __name__ == "__main__":
    unittest.main()
