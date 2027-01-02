#!/usr/bin/env python3
"""Unit tests for native Windows helpers (mock os.name; CI runs the rest on windows-latest)."""

from __future__ import annotations

import errno
import importlib.util
import os
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import paihuo_platform as pos

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_paihuo():
    spec = importlib.util.spec_from_file_location(
        "paihuo_windows_test", os.path.join(ROOT, "paihuo.py")
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


class WindowsUriTest(unittest.TestCase):
    def test_drive_letter_file_uri(self):
        with mock.patch.object(pos, "IS_WINDOWS", True):
            uri = "file:///C:/Users/me/cat%2020.png"
            self.assertEqual(
                pos.file_uri_to_path(uri),
                os.path.normpath(r"C:\Users\me\cat 20.png"),
            )

class ShutdownSignalsTest(unittest.TestCase):
    def test_shutdown_lists_term_and_int(self):
        nums = pos.shutdown_signal_numbers()
        self.assertIn(signal.SIGTERM, nums)
        self.assertIn(signal.SIGINT, nums)

    def test_sighup_is_optional(self):
        import types

        fake = types.SimpleNamespace(
            SIGTERM=pos.signal.SIGTERM,
            SIGINT=pos.signal.SIGINT,
            SIG_IGN=pos.signal.SIG_IGN,
            getsignal=pos.signal.getsignal,
        )
        with mock.patch.object(pos, "signal", fake):
            self.assertEqual(pos.shutdown_signal_numbers(), [fake.SIGTERM, fake.SIGINT])


class FlockWindowsTest(unittest.TestCase):
    @staticmethod
    def _fake_msvcrt():
        fake = mock.Mock()
        fake.LK_LOCK = 0
        fake.LK_RLCK = 1
        fake.LK_NBLCK = 2
        fake.LK_NBRLCK = 3
        fake.LK_UNLCK = 4
        return fake

    def test_shared_uses_read_lock_mode(self):
        msvcrt = self._fake_msvcrt()
        calls = []
        msvcrt.locking = lambda fd, mode, count: calls.append((fd, mode, count))

        with mock.patch.object(pos, "IS_WINDOWS", True), mock.patch.object(pos, "msvcrt", msvcrt):
            pos.flock(7, pos.LOCK_SH | pos.LOCK_NB)
        self.assertEqual(calls, [(7, msvcrt.LK_NBRLCK, 1)])

    def test_exclusive_uses_write_lock_mode(self):
        msvcrt = self._fake_msvcrt()
        calls = []
        msvcrt.locking = lambda fd, mode, count: calls.append((fd, mode, count))

        with mock.patch.object(pos, "IS_WINDOWS", True), mock.patch.object(pos, "msvcrt", msvcrt):
            pos.flock(7, pos.LOCK_EX)
        self.assertEqual(calls, [(7, msvcrt.LK_LOCK, 1)])


class WhichCmdTest(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "needs native PATHEXT resolution")
    def test_finds_cmd_shim(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = os.path.join(tmp, "hello.cmd")
            with open(script, "w", encoding="utf-8") as fh:
                fh.write("@echo off\n")
            found = pos.executable_in_path("hello", tmp)
            self.assertEqual(found, script)

    def test_mock_windows_suffix_probe(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = os.path.join(tmp, "hello.cmd")
            with open(script, "w", encoding="utf-8") as fh:
                fh.write("@echo off\n")
            with mock.patch.object(pos, "IS_WINDOWS", True), mock.patch.object(
                pos.shutil, "which", side_effect=lambda name, path=None: script if name == "hello.cmd" else None
            ):
                found = pos.executable_in_path("hello", tmp)
            self.assertEqual(found, script)


class KillProcessGroupTest(unittest.TestCase):
    def test_terminates_on_windows_branch(self):
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            with mock.patch.object(pos, "IS_WINDOWS", True):
                pos.kill_process_group(proc)
            self.assertIsNotNone(proc.poll())
        finally:
            if proc.poll() is None:
                proc.kill()

    def test_signals_group_when_leader_already_exited(self):
        """Do not skip SIGTERM/SIGKILL just because proc.poll() is set."""
        sent = []

        def fake_killpg(pid, signum):
            sent.append(signum)
            if signum == signal.SIGKILL:
                raise OSError(errno.ECHILD, "no children")

        proc = mock.Mock()
        proc.poll.return_value = 0
        proc.pid = 4242
        proc.wait = mock.Mock()
        with mock.patch.object(pos, "IS_WINDOWS", False), mock.patch.object(
            pos.os, "killpg", side_effect=fake_killpg
        ):
            pos.kill_process_group(proc)
        self.assertEqual(sent[0], signal.SIGTERM)
        self.assertIn(signal.SIGKILL, sent)


class HandedFileWindowsTest(unittest.TestCase):
    def test_drive_letter_uri_is_accepted(self):
        mod = load_paihuo()
        folder = r"C:\logs\files\acp-1"
        path = r"C:\logs\files\acp-1\my cat.png"
        uri = "file:///C:/logs/files/acp-1/my%20cat.png"
        with tempfile.TemporaryDirectory() as tmp:
            folder = os.path.join(tmp, "logs", "files", "acp-1")
            os.makedirs(folder)
            path = os.path.join(folder, "my cat.png")
            with open(path, "w"):
                pass
            uri = "file:///C:/host/logs/files/acp-1/my%20cat.png"

            def fake_to_path(_uri):
                return path

            with mock.patch.object(mod.pos, "IS_WINDOWS", True), mock.patch.object(
                mod.pos, "file_uri_to_path", fake_to_path
            ):
                got = mod.handed_file({"uri": uri}, folder)
                self.assertEqual(os.path.realpath(got), os.path.realpath(path))


if __name__ == "__main__":
    unittest.main()