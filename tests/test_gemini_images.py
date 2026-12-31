"""Unit, CLI, HTTP, MCP, and cleanup tests for gemini_web_images.py and gemini:web images."""

import base64
import contextlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import gemini_web
import gemini_web_images
from tests.harness import ServerCase, load_module
from tests.stub_cdp import GEMINI_START, StubDevTools

# Minimal valid image payloads (magic bytes + minimal headers).
PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00"
    b"\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)
JPEG_BYTES = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
WEBP_BYTES = b"RIFF\x18\x00\x00\x00WEBPVP8 \x0c\x00\x00\x00" + b"\x00" * 12
GIF_BYTES = b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff!\xf9\x04\x00\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;"
BMP_BYTES = b"BM" + b"\x00" * 28
AVIF_BYTES = b"\x00\x00\x00\x1cftypavif\x00\x00\x00\x00avifmif1"

PNG_DATA_URL = "data:image/png;base64," + base64.b64encode(PNG_BYTES).decode("ascii")
SCRIPT_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "gemini_web_images.py"
)


class ImageValidationTest(unittest.TestCase):
    def test_detect_image_type_supported_formats(self):
        cases = (
            (PNG_BYTES, (".png", "image/png")),
            (JPEG_BYTES, (".jpg", "image/jpeg")),
            (WEBP_BYTES, (".webp", "image/webp")),
            (GIF_BYTES, (".gif", "image/gif")),
            (BMP_BYTES, (".bmp", "image/bmp")),
            (AVIF_BYTES, (".avif", "image/avif")),
        )
        for data, expected in cases:
            self.assertEqual(gemini_web_images.detect_image_type(data), expected)

    def test_detect_image_type_rejects_non_images(self):
        bad = (
            b"",
            b"short",
            b"<!DOCTYPE html><html><body>sign in</body></html>",
            b'{"error": "unauthorized"}',
            b"<svg xmlns='http://www.w3.org/2000/svg'></svg>",
            b"\x00" * 32,
            b"BM" + b"\x00" * 10,
        )
        for data in bad:
            with self.assertRaises(ValueError, msg=repr(data)):
                gemini_web_images.detect_image_type(data)

    def test_decode_data_url_valid_and_invalid(self):
        raw, ext, mime = gemini_web_images.decode_data_url(PNG_DATA_URL)
        self.assertEqual((raw, ext, mime), (PNG_BYTES, ".png", "image/png"))

        invalid = (
            "https://example.com/a.png",
            "data:image/png;base64",
            "data:image/svg+xml;base64," + base64.b64encode(b"<svg/>").decode("ascii"),
            "data:text/html;base64," + base64.b64encode(b"<html></html>").decode("ascii"),
            "data:image/png;base64,!!!not-base64!!!",
            "data:image/png;base64," + base64.b64encode(b"not a png file").decode("ascii"),
        )
        for url in invalid:
            with self.assertRaises(ValueError, msg=url):
                gemini_web_images.decode_data_url(url)

        with mock.patch.object(gemini_web_images, "MAX_IMAGE_BYTES", 10):
            with self.assertRaisesRegex(ValueError, "limit"):
                gemini_web_images.decode_data_url(PNG_DATA_URL)

    def test_image_dimensions_and_full_size_candidates(self):
        import struct

        png = b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", 1280, 720) + b"\x08\x02\x00\x00\x00"
        self.assertEqual(gemini_web_images._image_dimensions(png, ".png"), (1280, 720))
        jpg = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xc0\x00\x11\x08" + struct.pack(">HH", 2048, 1536) + b"\x03\x01\x22\x00\x02\x11\x01\x03\x11\x01"
        self.assertEqual(gemini_web_images._image_dimensions(jpg, ".jpg"), (1536, 2048))
        webp = b"RIFF" + struct.pack("<I", 22) + b"WEBPVP8X" + struct.pack("<I", 10) + b"\x00\x00\x00\x00" + (1023).to_bytes(3, "little") + (767).to_bytes(3, "little")
        self.assertEqual(gemini_web_images._image_dimensions(webp, ".webp"), (1024, 768))

        self.assertEqual(
            gemini_web_images._full_size_candidates("https://lh3.googleusercontent.com/gg-dl/xyz"),
            [
                "https://lh3.googleusercontent.com/gg-dl/xyz=s0",
                "https://lh3.googleusercontent.com/gg-dl/xyz=s2048",
                "https://lh3.googleusercontent.com/gg-dl/xyz",
            ],
        )
        self.assertEqual(
            gemini_web_images._full_size_candidates("https://lh3.googleusercontent.com/gg-dl/abc=w512"),
            [
                "https://lh3.googleusercontent.com/gg-dl/abc=s0",
                "https://lh3.googleusercontent.com/gg-dl/abc=s2048",
                "https://lh3.googleusercontent.com/gg-dl/abc=w512",
            ],
        )
        self.assertEqual(
            gemini_web_images._full_size_candidates("https://example.com/a.png"),
            ["https://example.com/a.png"],
        )


class ImageDownloadStubTest(unittest.TestCase):
    def setUp(self):
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="paihuo-img-test-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.stub = StubDevTools()
        self.addCleanup(self.stub.close)
        self.old_port = gemini_web.CDP_PORT
        self.old_settle = gemini_web.SETTLE_SEC
        self.old_poll = gemini_web.POLL_SEC
        self.old_history = gemini_web.HISTORY_SETTLE_SEC
        self.old_paths = gemini_web.DEVTOOLS_ACTIVE_PORT_PATHS
        gemini_web.CDP_PORT = self.stub.port
        gemini_web.SETTLE_SEC = 0.1
        gemini_web.POLL_SEC = 0.05
        gemini_web.HISTORY_SETTLE_SEC = 0.1
        gemini_web.DEVTOOLS_ACTIVE_PORT_PATHS = ()
        self.old_retry_delay = gemini_web_images.IMAGE_RETRY_DELAY_SEC
        gemini_web_images.IMAGE_RETRY_DELAY_SEC = 0.0
        self.addCleanup(self._restore)
        # The stub needs no moment to get ready, and has no button that comes later.
        moments = dict.fromkeys(("READY_SETTLE_SEC", "PASTE_SETTLE_SEC", "IMG_DL_BTN_GRACE_SEC"), 0)
        patch = mock.patch.multiple(gemini_web, **moments)
        patch.start()
        self.addCleanup(patch.stop)

    def _restore(self):
        gemini_web.CDP_PORT = self.old_port
        gemini_web.SETTLE_SEC = self.old_settle
        gemini_web.POLL_SEC = self.old_poll
        gemini_web.HISTORY_SETTLE_SEC = self.old_history
        gemini_web.DEVTOOLS_ACTIVE_PORT_PATHS = self.old_paths
        gemini_web_images.IMAGE_RETRY_DELAY_SEC = self.old_retry_delay

    def _open_gemini(self, url=GEMINI_START + "/chat-1"):
        tab = self.stub.open_tab(url)
        cdp, tid = gemini_web.connect_tab(
            target_id=tab.id, tab_url=url, create_new=False, port=self.stub.port
        )
        self.addCleanup(cdp.close)
        return tab, cdp, tid

    def test_ws_fragmented_frames_and_interleaved_ping(self):
        self.stub.fragment_size = 17
        tab, cdp, _tid = self._open_gemini()
        res = cdp.eval(
            '(() => { return { state: "loading", href: location.href }; })()'
        )
        self.assertEqual(res, {"state": "ready", "href": tab.url})
        # Follow-up command confirms the stub stayed connected after receiving pong.
        res2 = cdp.eval(
            '(() => { return { state: "loading", href: location.href }; })()'
        )
        self.assertEqual(res2, {"state": "ready", "href": tab.url})

    def test_scheme_rejection_and_strategies(self):
        _tab, cdp, _tid = self._open_gemini()
        res_url = "https://lh3.googleusercontent.com/cached-img"
        net_url = "https://lh3.googleusercontent.com/net-img"
        fetch_url = "https://lh3.googleusercontent.com/fetch-img"
        canvas_url = "https://lh3.googleusercontent.com/canvas-img"
        blob_url = "blob:https://gemini.google.com/abc-123"

        self.stub.resources[res_url] = PNG_BYTES
        self.stub.network_resources[net_url] = (200, JPEG_BYTES)
        self.stub.io_chunk_size = 5
        self.stub.eval_images[fetch_url] = {
            "ok": True,
            "method": "fetch",
            "dataUrl": "data:image/webp;base64," + base64.b64encode(WEBP_BYTES).decode("ascii"),
        }
        self.stub.eval_images[canvas_url] = {
            "ok": True,
            "method": "canvas",
            "dataUrl": PNG_DATA_URL,
        }
        self.stub.eval_images[blob_url] = {
            "ok": True,
            "method": "fetch",
            "dataUrl": "data:image/gif;base64," + base64.b64encode(GIF_BYTES).decode("ascii"),
        }

        out_dir = os.path.join(self.dir, "out")
        dl = gemini_web_images.download_images(
            cdp,
            [
                "file:///etc/passwd",
                "javascript:alert(1)",
                PNG_DATA_URL,
                res_url,
                net_url,
                fetch_url,
                canvas_url,
                blob_url,
            ],
            out_dir=out_dir,
        )
        self.assertEqual(len(dl["files"]), 6)
        self.assertEqual(len(dl["errors"]), 2)
        self.assertTrue(all("unsupported URL scheme" in e["error"] for e in dl["errors"]))

        by_url = {d["url"]: d for d in dl["downloaded"]}
        self.assertEqual(by_url[PNG_DATA_URL]["method"], "data")
        self.assertEqual(by_url[res_url]["method"], "resource")
        self.assertEqual(by_url[net_url]["method"], "network")
        self.assertEqual(by_url[fetch_url]["method"], "fetch")
        self.assertEqual(by_url[canvas_url]["method"], "canvas")
        self.assertEqual(by_url[blob_url]["method"], "fetch")
        self.assertTrue(by_url[net_url]["path"].endswith(".jpg"))
        self.assertIn("stream-1", self.stub.closed_streams)

        for path in dl["files"]:
            self.assertTrue(os.path.isfile(path))
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)

    def test_io_close_called_when_network_stream_exceeds_limit(self):
        _tab, cdp, _tid = self._open_gemini()
        big_url = "https://lh3.googleusercontent.com/big"
        self.stub.network_resources[big_url] = (200, PNG_BYTES + b"\x00" * 100)
        self.stub.io_chunk_size = 16
        with mock.patch.object(gemini_web_images, "MAX_IMAGE_BYTES", 32):
            dl = gemini_web_images.download_images(cdp, [big_url], out_dir=self.dir)
        self.assertEqual(dl["files"], [])
        self.assertIn("limit", dl["errors"][0]["error"])
        self.assertIn("stream-1", self.stub.closed_streams)

    def test_io_close_called_on_stop_event_and_truncation_cap(self):
        _tab, cdp, _tid = self._open_gemini()
        big_url = "https://lh3.googleusercontent.com/stop-mid-stream"
        self.stub.network_resources[big_url] = (200, PNG_BYTES + b"\x00" * 64)
        self.stub.io_chunk_size = 16
        stop_ev = threading.Event()
        orig_send = cdp.send

        def send_and_stop(method, params=None, timeout=30, session_id=None):
            res = orig_send(method, params=params, timeout=timeout, session_id=session_id)
            if method == "IO.read":
                stop_ev.set()
            return res

        cdp.stop_event = stop_ev
        with mock.patch.object(cdp, "send", side_effect=send_and_stop):
            with self.assertRaises(gemini_web.Stopped):
                gemini_web_images.download_images(
                    cdp,
                    [big_url],
                    out_dir=self.dir,
                    stop_event=stop_ev,
                    stopped_cls=gemini_web.Stopped,
                )
        self.assertIn("stream-1", self.stub.closed_streams)

        # Truncation past MAX_IMAGES_PER_TURN
        cdp.stop_event = None
        many_urls = ["https://lh3.googleusercontent.com/m-%d" % i for i in range(23)]
        for u in many_urls:
            self.stub.resources[u] = PNG_BYTES
        dl = gemini_web_images.download_images(cdp, many_urls, out_dir=self.dir)
        self.assertEqual(len(dl["files"]), 20)
        self.assertTrue(any("truncated 3 image(s)" in e["error"] for e in dl["errors"]))

    def test_full_size_upgrade_and_fallback(self):
        _tab, cdp, _tid = self._open_gemini()
        sized_ok = "https://lh3.googleusercontent.com/imgA=s512"
        upgraded_ok = "https://lh3.googleusercontent.com/imgA=s0"
        sized_403 = "https://lh3.googleusercontent.com/imgB=s512"
        upgraded_403 = "https://lh3.googleusercontent.com/imgB=s0"

        self.stub.network_resources[upgraded_ok] = (200, PNG_BYTES)
        self.stub.network_resources[upgraded_403] = (403, b"forbidden")
        self.stub.network_resources[sized_403] = (200, JPEG_BYTES)

        dl = gemini_web_images.download_images(
            cdp, [sized_ok, sized_403], out_dir=self.dir, full_size=True
        )
        self.assertEqual(len(dl["files"]), 2)
        self.assertEqual(dl["errors"], [])
        by_url = {d["url"]: d for d in dl["downloaded"]}
        self.assertEqual(by_url[sized_ok]["bytes"], len(PNG_BYTES))
        self.assertEqual(by_url[sized_403]["bytes"], len(JPEG_BYTES))

    def test_ui_download_fallback_prefers_higher_resolution(self):
        import struct

        _tab, cdp, _tid = self._open_gemini()
        blob_url = "blob:https://gemini.google.com/preview-1"
        small_png = (
            b"\x89PNG\r\n\x1a\n"
            + struct.pack(">I", 13)
            + b"IHDR"
            + struct.pack(">II", 512, 512)
            + b"\x08\x06\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00IEND\xaeB`\x82"
        )
        hd_jpg = (
            b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
            b"\xff\xc0\x00\x11\x08"
            + struct.pack(">HH", 2048, 2048)
            + b"\x03\x01\x22\x00\x02\x11\x01\x03\x11\x01\xff\xd9"
        )
        self.stub.eval_images[blob_url] = {
            "ok": True,
            "method": "fetch",
            "dataUrl": "data:image/png;base64," + base64.b64encode(small_png).decode("ascii"),
        }
        self.stub.ui_download_bytes = hd_jpg

        dl = gemini_web_images.download_images(
            cdp, [blob_url], out_dir=self.dir, full_size=True, port=self.stub.port
        )
        self.assertEqual(len(dl["files"]), 1)
        entry = dl["downloaded"][0]
        self.assertEqual(entry["method"], "ui_download")
        self.assertEqual((entry["width"], entry["height"]), (2048, 2048))
        self.assertTrue(entry["path"].endswith(".jpg"))

    def test_partial_failure_and_stop_event(self):
        _tab, cdp, _tid = self._open_gemini()
        bad_url = "https://lh3.googleusercontent.com/missing"
        dl = gemini_web_images.download_images(
            cdp, [PNG_DATA_URL, bad_url], out_dir=self.dir
        )
        self.assertEqual(len(dl["files"]), 1)
        self.assertEqual(len(dl["errors"]), 1)
        self.assertEqual(dl["errors"][0]["url"], bad_url)

        stop_ev = threading.Event()
        stop_ev.set()
        with self.assertRaises(gemini_web.Stopped):
            gemini_web_images.download_images(
                cdp,
                [PNG_DATA_URL],
                out_dir=self.dir,
                stop_event=stop_ev,
                stopped_cls=gemini_web.Stopped,
            )

    def test_fetch_images_tab_selection_reopen_all_and_foreign_refusal(self):
        with self.assertRaisesRegex(gemini_web.GeminiWebError, "no open Gemini Web tab"):
            gemini_web_images.fetch_images(out_dir=self.dir, port=self.stub.port)

        with self.assertRaisesRegex(gemini_web.GeminiWebError, "must be on"):
            gemini_web_images.fetch_images(
                tab_url="https://mail.example/inbox", out_dir=self.dir, port=self.stub.port
            )

        with self.assertRaisesRegex(gemini_web.GeminiWebError, "must be on"):
            gemini_web.connect_tab(
                tab_url="https://mail.example/inbox", port=self.stub.port
            )

        tab1 = self.stub.open_tab(GEMINI_START + "/chat-a")
        tab2 = self.stub.open_tab(GEMINI_START + "/chat-b")
        with self.assertRaisesRegex(gemini_web.GeminiWebError, "multiple Gemini Web tabs"):
            gemini_web_images.fetch_images(out_dir=self.dir, port=self.stub.port)

        url_a = "https://lh3.googleusercontent.com/from-a"
        self.stub.images = [url_a]
        self.stub.resources[url_a] = PNG_BYTES
        tab1.answers().append("here is an image")

        res = gemini_web_images.fetch_images(
            target_id=tab1.id, tab_url=tab1.url, out_dir=self.dir, port=self.stub.port
        )
        self.assertEqual(res["status"], "done")
        self.assertEqual(len(res["files"]), 1)
        self.assertEqual(res["downloaded"][0]["url"], url_a)

        # Foreign tab URL is refused and tab2 is not mutated.
        tab1.visit("https://mail.example/inbox")
        reopened = gemini_web_images.fetch_images(
            target_id=tab1.id,
            tab_url=GEMINI_START + "/chat-a",
            out_dir=self.dir,
            port=self.stub.port,
        )
        self.assertEqual(reopened["status"], "done")
        self.assertNotEqual(reopened["target_id"], tab1.id)
        self.assertEqual(tab1.url, "https://mail.example/inbox")
        self.assertNotEqual(reopened["target_id"], tab2.id)

        # --all vs latest response only
        old_url = "https://lh3.googleusercontent.com/old"
        new_url = "https://lh3.googleusercontent.com/new"
        self.stub.resources[old_url] = GIF_BYTES
        self.stub.resources[new_url] = PNG_BYTES
        fake_snap = {
            "url": tab2.url,
            "count": 2,
            "responses": [
                {"text": "first", "images": [old_url], "imagesLoading": False},
                {"text": "second", "images": [new_url], "imagesLoading": False},
            ],
            "busy": False,
        }
        with mock.patch.object(gemini_web, "_snapshot_responses", return_value=fake_snap):
            latest_only = gemini_web_images.fetch_images(
                target_id=tab2.id,
                tab_url=tab2.url,
                out_dir=self.dir,
                all_responses=False,
                port=self.stub.port,
            )
            all_res = gemini_web_images.fetch_images(
                target_id=tab2.id,
                tab_url=tab2.url,
                out_dir=self.dir,
                all_responses=True,
                port=self.stub.port,
            )
        self.assertEqual(latest_only["images"], [new_url])
        self.assertEqual(all_res["images"], [old_url, new_url])

    def test_cli_tabs_fetch_and_run(self):
        img_url = "https://lh3.googleusercontent.com/cli-img"
        self.stub.images = [img_url]
        self.stub.resources[img_url] = PNG_BYTES
        tab = self.stub.open_tab(GEMINI_START + "/cli-chat")
        tab.answers().append("done")
        out_dir = os.path.join(self.dir, "cli-out")
        env = dict(os.environ, GEMINI_CDP_PORT=str(self.stub.port))
        env.pop("GEMINI_CDP_WS_URL", None)

        p_tabs = subprocess.run(
            [sys.executable, SCRIPT_PATH, "tabs", "--port", str(self.stub.port)],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        tabs_data = json.loads(p_tabs.stdout)
        self.assertEqual(len(tabs_data["tabs"]), 1)
        self.assertEqual(tabs_data["tabs"][0]["target_id"], tab.id)

        p_fetch = subprocess.run(
            [
                sys.executable,
                SCRIPT_PATH,
                "fetch",
                "--out-dir",
                out_dir,
                "--port",
                str(self.stub.port),
            ],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        fetch_data = json.loads(p_fetch.stdout)
        self.assertEqual(fetch_data["status"], "done")
        self.assertEqual(len(fetch_data["files"]), 1)
        self.assertTrue(os.path.isfile(fetch_data["files"][0]))

        # All downloads failing -> exit 1
        self.stub.resources.clear()
        self.stub.images = ["https://lh3.googleusercontent.com/fail-only"]
        p_fail = subprocess.run(
            [
                sys.executable,
                SCRIPT_PATH,
                "fetch",
                "--target-id",
                tab.id,
                "--tab-url",
                tab.url,
                "--out-dir",
                out_dir,
                "--port",
                str(self.stub.port),
            ],
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(p_fail.returncode, 1)
        self.assertEqual(json.loads(p_fail.stdout)["status"], "error")

        # run subcommand downloads generated image
        run_img = "https://lh3.googleusercontent.com/run-img"
        self.stub.images = [run_img]
        self.stub.resources[run_img] = PNG_BYTES
        # In this process the pauses for a real page are short.
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            words = ["run", "--out-dir", out_dir, "--settle", "0.1", "--port", str(self.stub.port), "draw a cat"]
            self.assertEqual(gemini_web_images.main(words), 0)
        run_data = json.loads(out.getvalue())
        self.assertEqual(run_data["status"], "done")
        self.assertEqual(len(run_data["files"]), 1)
        self.assertIn(run_data["files"][0], run_data["text"])
        self.assertIn(run_data["files"][0], run_data["result"])


class PaihuoGeminiImagesTest(ServerCase):
    def setUp(self):
        super().setUp()
        self.gemini = self.mod.gemini_web
        self.gemini.SETTLE_SEC = 0.1
        self.gemini.POLL_SEC = 0.05
        self.gemini.HISTORY_SETTLE_SEC = 0.1
        self.hurry(self.gemini)
        self.stub = StubDevTools()
        self.addCleanup(self.stub.close)
        self.gemini.CDP_PORT = self.stub.port

    @staticmethod
    def hurry(gemini):
        """The stub needs no moment to get ready, and has no button that comes later."""
        gemini.READY_SETTLE_SEC = gemini.PASTE_SETTLE_SEC = 0
        gemini.IMG_DL_BTN_GRACE_SEC = gemini.TRANSIENT_RETRY_DELAY_SEC = 0

    def mcp_tool(self, name, arguments):
        status, payload = self.call(
            "POST",
            "/mcp",
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            },
        )
        self.assertEqual(status, 200, payload)
        res = payload["result"]
        return res["isError"], json.loads(res["content"][0]["text"])

    def test_http_mcp_followup_and_cleanup(self):
        img_url = "https://lh3.googleusercontent.com/gen-1"
        self.stub.images = [img_url]
        self.stub.resources[img_url] = PNG_BYTES
        self.stub.reply = "generated an image\nRESULT: done"

        sid = self.start("gemini:web", text="draw a bird")
        self.assertEqual(self.wait(sid, 20), "done")

        shown = self.show(sid)
        self.assertIn("files", shown)
        self.assertEqual(len(shown["files"]), 1)
        img_path = shown["files"][0]
        self.assertTrue(os.path.isfile(img_path))
        self.assertTrue(img_path.startswith(os.path.join(self.mod.LOGS_DIR, "images", sid)))
        self.assertEqual(stat.S_IMODE(os.stat(img_path).st_mode), 0o600)
        with open(img_path, "rb") as fh:
            self.assertEqual(fh.read(), PNG_BYTES)
        self.assertIn(img_path, shown["markdown"])
        self.assertTrue(any(img_path in item["text"] for item in shown["items"]))

        extracted = self.result(sid)
        self.assertTrue(extracted["found"])
        self.assertEqual(extracted["files"], [img_path])
        self.assertEqual(extracted["result"], "done | %s" % img_path)

        # MCP show (default and extract=result)
        is_err, mcp_shown = self.mcp_tool("show", {"sid": sid})
        self.assertFalse(is_err)
        self.assertEqual(mcp_shown["files"], [img_path])
        self.assertIn(img_path, mcp_shown["markdown"])

        is_err, mcp_res = self.mcp_tool("show", {"sid": sid, "extract": "result"})
        self.assertFalse(is_err)
        self.assertEqual(mcp_res["files"], [img_path])
        self.assertIn(img_path, mcp_res["result"])

        # Follow-up text-only turn clears files from /show, keeps previous file on disk.
        self.stub.images = []
        self.stub.reply = "just text\nRESULT: ok"
        status, payload = self.call("POST", "/send", {"sid": sid, "text": "describe it"})
        self.assertEqual(status, 200, payload)
        self.assertEqual(self.wait(sid, 20), "done")
        shown2 = self.show(sid)
        self.assertNotIn("files", shown2)
        self.assertEqual(sorted(shown2), ["items", "markdown", "sid"])
        self.assertNotIn("files", self.result(sid))
        self.assertTrue(os.path.isfile(img_path))

        # Cleanup removes logs/images/<sid>/ for expired sessions.
        old_ts = time.time() - 10 * 86400
        old_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(old_ts))
        self.mod.update_registry_session(sid, {"at": old_at})
        os.utime(self.mod.acp_log_path(sid), (old_ts, old_ts))
        self.mod.remove_old_sessions(3)
        self.assertNotIn(sid, self.mod.load_registry()["sessions"])
        self.assertFalse(os.path.exists(os.path.join(self.mod.LOGS_DIR, "images", sid)))

    def test_custom_images_dir_not_deleted_by_cleanup(self):
        custom_dir = os.path.realpath(tempfile.mkdtemp(prefix="paihuo-custom-img-"))
        self.addCleanup(shutil.rmtree, custom_dir, True)
        img_url = "https://lh3.googleusercontent.com/custom-1"
        self.stub.images = [img_url]
        self.stub.resources[img_url] = PNG_BYTES
        self.stub.reply = "here"

        with mock.patch.dict(os.environ, GEMINI_IMAGES_DIR=custom_dir):
            sid = self.start("gemini:web", text="draw a tree")
            self.assertEqual(self.wait(sid, 20), "done")

        shown = self.show(sid)
        img_path = shown["files"][0]
        self.assertTrue(img_path.startswith(custom_dir))
        self.assertTrue(os.path.isfile(img_path))

        # No RESULT: line -> result itself is the local file path.
        extracted = self.result(sid)
        self.assertTrue(extracted["found"])
        self.assertEqual(extracted["result"], img_path)

        old_ts = time.time() - 10 * 86400
        old_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(old_ts))
        self.mod.update_registry_session(sid, {"at": old_at})
        os.utime(self.mod.acp_log_path(sid), (old_ts, old_ts))
        self.mod.remove_old_sessions(3)
        self.assertTrue(os.path.isfile(img_path))

    def test_graceful_degradation_without_helper_script(self):
        os.unlink(os.path.join(self.dir, "gemini_web_images.py"))
        fresh_mod = load_module(self.dir)
        fresh_mod.WAIT_POLL_SEC = 0.05
        fresh_mod.ISLAND = os.path.join(self.dir, "no-island")
        fresh_mod.ensure_logs_dir()
        fresh_mod.gemini_web.CDP_PORT = self.stub.port
        fresh_mod.gemini_web.SETTLE_SEC = 0.1
        fresh_mod.gemini_web.POLL_SEC = 0.05
        fresh_mod.gemini_web.HISTORY_SETTLE_SEC = 0.1
        self.hurry(fresh_mod.gemini_web)
        old_mod, old_httpd, old_port = self.mod, self.httpd, self.port
        try:
            self.mod = fresh_mod
            self.httpd = fresh_mod.Server(("127.0.0.1", 0), fresh_mod.Handler)
            self.port = self.httpd.server_address[1]
            t = threading.Thread(target=self.httpd.serve_forever, args=(0.01,), daemon=True)
            t.start()
            img_url = "https://lh3.googleusercontent.com/no-helper"
            self.stub.images = [img_url]
            self.stub.reply = "ok"
            sid = self.start("gemini:web", text="draw")
            self.assertEqual(self.wait(sid, 20), "done")
            shown = self.show(sid)
            self.assertNotIn("files", shown)
            self.assertIn(img_url, shown["markdown"])
        finally:
            self.httpd.shutdown()
            self.httpd.server_close()
            fresh_mod.stop_all("test over")
            self.mod, self.httpd, self.port = old_mod, old_httpd, old_port


if __name__ == "__main__":
    unittest.main()
