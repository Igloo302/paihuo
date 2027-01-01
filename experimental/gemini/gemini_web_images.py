#!/usr/bin/env python3
"""Fetch and download generated images from Gemini Web via local Chrome CDP.

Reuses gemini_web.py for loopback CDP connections and tab handling.
Does not read Chrome login-state files or call cookie-export APIs.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import importlib.util
import json
import os
import re
import shutil
import struct
import sys
import time
import urllib.parse
from datetime import datetime, timezone

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

MAX_IMAGE_BYTES = 50 * 1024 * 1024
MAX_IMAGES_PER_TURN = 20
IO_CHUNK_SIZE = 1024 * 1024
FETCH_TIMEOUT_SEC = 30
IMAGE_WAIT_SEC = 15
IMAGE_DOWNLOAD_RETRIES = 2
IMAGE_RETRY_DELAY_SEC = 1.0
UI_DOWNLOAD_WAIT_SEC = 20
UI_DOWNLOAD_MIN_DIM = 1024
ALLOWED_SCHEMES = ("http", "https", "data", "blob")
_PREFIX_RE = re.compile(r"[^A-Za-z0-9_-]+")
_LH3_SIZE_RE = re.compile(r"=[sw]\d+[^/?#]*$")
_LH3_ANY_EQ_RE = re.compile(r"=[^/?#]+$")
_NON_RETRYABLE_ERR_RE = re.compile(
    r"unsupported URL scheme|exceeds .* byte limit|not a data URL|SVG data URLs|malformed data URL|invalid base64",
    re.IGNORECASE,
)

_GW_MODULE = None


def _get_gemini_web():
    """Load sibling gemini_web.py without assuming sys.modules registration."""
    global _GW_MODULE
    if _GW_MODULE is not None:
        return _GW_MODULE
    path = os.path.join(BASE_DIR, "gemini_web.py")
    if not os.path.exists(path):
        raise RuntimeError("gemini_web.py not found alongside gemini_web_images.py")
    existing = sys.modules.get("gemini_web")
    if existing is not None and os.path.abspath(
        getattr(existing, "__file__", "") or ""
    ) == os.path.abspath(path):
        _GW_MODULE = existing
        return existing
    spec = importlib.util.spec_from_file_location("gemini_web", path)
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot load gemini_web.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["gemini_web"] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop("gemini_web", None)
        raise
    _GW_MODULE = module
    return module


def detect_image_type(data):
    """Identify image format from magic bytes. Return (ext, mime) or raise ValueError."""
    if not isinstance(data, (bytes, bytearray)) or len(data) < 8:
        raise ValueError("response is too short to be an image")
    head = bytes(data[:32])
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png", "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return ".jpg", "image/jpeg"
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ".webp", "image/webp"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return ".gif", "image/gif"
    if head.startswith(b"BM") and len(data) >= 26:
        return ".bmp", "image/bmp"
    if len(head) >= 12 and head[4:8] == b"ftyp" and head[8:12] in (b"avif", b"avis"):
        return ".avif", "image/avif"
    raise ValueError("unsupported or non-image content")


def _check_size(data, label="image"):
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError("%s exceeds %d byte limit" % (label, MAX_IMAGE_BYTES))


def decode_data_url(url):
    """Decode an image data: URL into (bytes, ext, mime)."""
    if not isinstance(url, str) or not url.lower().startswith("data:"):
        raise ValueError("not a data URL")
    comma = url.find(",")
    if comma < 0:
        raise ValueError("malformed data URL")
    meta = url[5:comma].strip().lower()
    body = url[comma + 1 :]
    if "svg" in meta:
        raise ValueError("SVG data URLs are not supported")
    if meta and not meta.startswith("image/") and not meta.startswith(";"):
        raise ValueError("data URL is not an image")
    is_base64 = meta.endswith(";base64")
    # Reject oversized payloads before decoding to bound memory use.
    max_encoded = ((MAX_IMAGE_BYTES + 2) // 3) * 4 + 1024 if is_base64 else MAX_IMAGE_BYTES * 3
    if len(body) > max_encoded:
        raise ValueError("image data URL exceeds size limit")
    if is_base64:
        try:
            raw = base64.b64decode(body, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("invalid base64 image data: %s" % exc)
    else:
        raw = urllib.parse.unquote_to_bytes(body)
    _check_size(raw)
    ext, mime = detect_image_type(raw)
    return raw, ext, mime


def _sanitize_prefix(prefix):
    cleaned = _PREFIX_RE.sub("-", str(prefix or "img")).strip("-_")
    return (cleaned[:40] or "img")


def save_image_bytes(data, ext, out_dir, seq, prefix="img"):
    """Atomically write validated image bytes to out_dir with mode 0o600."""
    _check_size(data)
    target_dir = os.path.abspath(os.path.expanduser(out_dir))
    created = not os.path.exists(target_dir)
    os.makedirs(target_dir, mode=0o700, exist_ok=True)
    if created and not os.path.islink(target_dir):
        try:
            os.chmod(target_dir, 0o700)
        except OSError:
            pass
    safe_prefix = _sanitize_prefix(prefix)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    digest = hashlib.sha256(data).hexdigest()[:8]
    stem = "%s-%s-%02d-%s" % (safe_prefix, stamp, seq, digest)
    final_path = os.path.join(target_dir, stem + ext)
    attempt = 2
    while os.path.exists(final_path):
        final_path = os.path.join(target_dir, "%s-%d%s" % (stem, attempt, ext))
        attempt += 1

    tmp_path = "%s.%d.%d.tmp" % (final_path, os.getpid(), time.time_ns())
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    fh = None
    try:
        fh = os.fdopen(fd, "wb")
        fd = -1
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
        fh.close()
        fh = None
        os.replace(tmp_path, final_path)
    except Exception:
        if fh is not None:
            fh.close()
        elif fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
    return os.path.abspath(final_path)


def _check_stop(stop_event, stopped_cls):
    if stop_event is not None and stop_event.is_set():
        raise (stopped_cls or RuntimeError)("stopped")


def _image_dimensions(data, ext=""):
    """Parse (width, height) from PNG, JPEG, or WEBP bytes using stdlib only."""
    if not isinstance(data, (bytes, bytearray)):
        return None, None
    buf = bytes(data)
    ext = (ext or "").lower()
    try:
        if ext == ".png" or buf.startswith(b"\x89PNG\r\n\x1a\n"):
            if len(buf) >= 24 and buf[12:16] == b"IHDR":
                w, h = struct.unpack(">II", buf[16:24])
                return int(w), int(h)
        if ext in (".jpg", ".jpeg") or buf.startswith(b"\xff\xd8\xff"):
            i = 2
            n = len(buf)
            while i < n:
                if buf[i] != 0xFF:
                    i += 1
                    continue
                while i < n and buf[i] == 0xFF:
                    i += 1
                if i >= n:
                    break
                marker = buf[i]
                i += 1
                if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
                    continue
                if i + 2 > n:
                    break
                seg_len = struct.unpack(">H", buf[i : i + 2])[0]
                if seg_len < 2 or i + seg_len > n:
                    break
                if marker in (
                    0xC0, 0xC1, 0xC2, 0xC3,
                    0xC5, 0xC6, 0xC7,
                    0xC9, 0xCA, 0xCB,
                    0xCD, 0xCE, 0xCF,
                ) and seg_len >= 7:
                    h, w = struct.unpack(">HH", buf[i + 3 : i + 7])
                    return int(w), int(h)
                i += seg_len
        if ext == ".webp" or (len(buf) >= 12 and buf[:4] == b"RIFF" and buf[8:12] == b"WEBP"):
            if len(buf) >= 30 and buf[12:16] == b"VP8X":
                w = 1 + int.from_bytes(buf[24:27], "little")
                h = 1 + int.from_bytes(buf[27:30], "little")
                return w, h
            if len(buf) >= 30 and buf[12:16] == b"VP8 " and buf[23:26] == b"\x9d\x01\x2a":
                w, h = struct.unpack("<HH", buf[26:30])
                return int(w & 0x3FFF), int(h & 0x3FFF)
            if len(buf) >= 25 and buf[12:16] == b"VP8L" and buf[20] == 0x2F:
                b0, b1, b2, b3 = buf[21], buf[22], buf[23], buf[24]
                w = 1 + (((b1 & 0x3F) << 8) | b0)
                h = 1 + (((b3 & 0x0F) << 10) | (b2 << 2) | ((b1 & 0xC0) >> 6))
                return int(w), int(h)
    except (struct.error, ValueError, IndexError):
        return None, None
    return None, None


def _full_size_candidates(url):
    """Return full-size candidates [=s0, =s2048, original] for googleusercontent.com URLs."""
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    is_google = host == "googleusercontent.com" or host.endswith(".googleusercontent.com")
    if not is_google:
        return [url]
    candidates = []
    if _LH3_SIZE_RE.search(parsed.path):
        for suffix in ("=s0", "=s2048"):
            new_path = _LH3_SIZE_RE.sub(suffix, parsed.path)
            upgraded = urllib.parse.urlunparse(parsed._replace(path=new_path))
            if upgraded not in candidates:
                candidates.append(upgraded)
    elif not _LH3_ANY_EQ_RE.search(parsed.path):
        for suffix in ("=s0", "=s2048"):
            upgraded = urllib.parse.urlunparse(parsed._replace(path=parsed.path + suffix))
            if upgraded not in candidates:
                candidates.append(upgraded)
    if url not in candidates:
        candidates.append(url)
    return candidates


def _collect_frame_ids(tree):
    frames = []
    if not isinstance(tree, dict):
        return frames
    frame = tree.get("frame")
    if isinstance(frame, dict) and frame.get("id"):
        frames.append(frame["id"])
    for child in tree.get("childFrames") or []:
        frames.extend(_collect_frame_ids(child))
    return frames


def _call_timeout(deadline):
    if deadline is None:
        return FETCH_TIMEOUT_SEC
    remaining = deadline - time.time()
    if remaining <= 0:
        raise ValueError("image download timed out")
    return min(FETCH_TIMEOUT_SEC, remaining)


def _get_resource_tree(cdp, stopped_cls=None, deadline=None):
    try:
        res = cdp.send("Page.getResourceTree", timeout=_call_timeout(deadline))
    except Exception as exc:
        if stopped_cls is not None and isinstance(exc, stopped_cls):
            raise
        sys.stderr.write("Page.getResourceTree warning: %s\n" % exc)
        return None
    return (res or {}).get("frameTree") if isinstance(res, dict) else None


def _fetch_via_resource(cdp, url, frame_ids, stopped_cls=None, deadline=None):
    last_err = None
    for frame_id in frame_ids:
        try:
            res = cdp.send(
                "Page.getResourceContent",
                {"frameId": frame_id, "url": url},
                timeout=_call_timeout(deadline),
            )
        except Exception as exc:
            if stopped_cls is not None and isinstance(exc, stopped_cls):
                raise
            last_err = exc
            continue
        if not isinstance(res, dict):
            continue
        content = res.get("content")
        if not isinstance(content, str) or not content:
            continue
        if res.get("base64Encoded"):
            raw = base64.b64decode(content)
        else:
            raw = content.encode("latin-1", "replace")
        _check_size(raw)
        ext, mime = detect_image_type(raw)
        return raw, ext, mime
    if last_err is not None:
        raise ValueError("resource lookup failed: %s" % last_err)
    raise ValueError("resource not found in page cache")


def _fetch_via_network(cdp, url, main_frame_id, stop_event, stopped_cls, deadline=None):
    if not main_frame_id:
        raise ValueError("main frame id unavailable")
    res = cdp.send(
        "Network.loadNetworkResource",
        {
            "frameId": main_frame_id,
            "url": url,
            "options": {"disableCache": False, "includeCredentials": True},
        },
        timeout=_call_timeout(deadline),
    )
    resource = (res or {}).get("resource") if isinstance(res, dict) else None
    if not isinstance(resource, dict):
        raise ValueError("Network.loadNetworkResource returned no resource")
    status = resource.get("httpStatusCode")
    if not resource.get("success"):
        msg = resource.get("netErrorName") or "status=%s" % status
        raise ValueError("network load failed: %s" % msg)
    if status is not None and status != 0 and not (200 <= int(status) < 300):
        raise ValueError("HTTP %s" % status)
    stream = resource.get("stream")
    if not stream:
        raise ValueError("network resource has no stream handle")
    chunks = []
    total = 0
    try:
        while True:
            _check_stop(stop_event, stopped_cls)
            part = cdp.send(
                "IO.read",
                {"handle": stream, "size": IO_CHUNK_SIZE},
                timeout=_call_timeout(deadline),
            )
            if not isinstance(part, dict):
                raise ValueError("IO.read returned invalid response")
            data = part.get("data") or ""
            chunk = base64.b64decode(data) if part.get("base64Encoded") else data.encode("latin-1", "replace")
            if not chunk and not part.get("eof"):
                raise ValueError("IO.read stalled with empty chunk")
            total += len(chunk)
            if total > MAX_IMAGE_BYTES:
                raise ValueError("image exceeds %d byte limit" % MAX_IMAGE_BYTES)
            chunks.append(chunk)
            if part.get("eof"):
                break
    finally:
        # Temporarily clear stop_event so IO.close is sent even after cancellation.
        saved_stop = getattr(cdp, "stop_event", None)
        try:
            cdp.stop_event = None
            cdp.send("IO.close", {"handle": stream}, timeout=5)
        except Exception as exc:
            sys.stderr.write("IO.close warning: %s\n" % exc)
        finally:
            cdp.stop_event = saved_stop
    raw = b"".join(chunks)
    ext, mime = detect_image_type(raw)
    return raw, ext, mime


def _fetch_via_page_eval(cdp, url, deadline=None):
    js = r"""(async (targetUrl, maxBytes) => {
  const blobToDataUrl = (blob) => new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onloadend = () => resolve(String(reader.result || ""));
    reader.onerror = () => reject(new Error("FileReader failed"));
    reader.readAsDataURL(blob);
  });
  let fetchError = "";
  try {
    const opts = targetUrl.toLowerCase().startsWith("blob:") ? {} : { credentials: "include" };
    const resp = await fetch(targetUrl, opts);
    if (!resp.ok) {
      fetchError = "HTTP " + resp.status;
    } else {
      const blob = await resp.blob();
      if (blob.size > maxBytes) {
        return { ok: false, error: "image exceeds size limit" };
      }
      const dataUrl = await blobToDataUrl(blob);
      return { ok: true, method: "fetch", dataUrl };
    }
  } catch (err) {
    fetchError = err && err.message ? String(err.message) : String(err);
  }
  const imgs = [...document.querySelectorAll("img")];
  const img = imgs.find((el) => (el.currentSrc || el.getAttribute("src") || el.src || "") === targetUrl);
  if (!img || !img.complete || !(img.naturalWidth > 0 && img.naturalHeight > 0)) {
    return { ok: false, error: fetchError || "image element not ready for canvas fallback" };
  }
  try {
    const canvas = document.createElement("canvas");
    canvas.width = img.naturalWidth;
    canvas.height = img.naturalHeight;
    const ctx = canvas.getContext("2d");
    if (!ctx) return { ok: false, error: fetchError || "canvas context unavailable" };
    ctx.drawImage(img, 0, 0);
    const dataUrl = canvas.toDataURL("image/png");
    return { ok: true, method: "canvas", dataUrl };
  } catch (canvasErr) {
    const cMsg = canvasErr && canvasErr.message ? String(canvasErr.message) : String(canvasErr);
    return { ok: false, error: (fetchError ? fetchError + "; " : "") + "canvas: " + cMsg };
  }
})(%s, %d)""" % (json.dumps(url), MAX_IMAGE_BYTES)
    res = cdp.eval(js, timeout=_call_timeout(deadline))
    if not isinstance(res, dict):
        raise ValueError("page fetch returned unexpected value")
    if not res.get("ok"):
        raise ValueError(res.get("error") or "page fetch failed")
    data_url = res.get("dataUrl") or ""
    raw, ext, mime = decode_data_url(data_url)
    method = res.get("method") or "fetch"
    return raw, ext, mime, method


def _pause_with_stop(stop_event, seconds, stopped_cls=None):
    if stop_event is None:
        time.sleep(seconds)
    elif stop_event.wait(seconds):
        raise (stopped_cls or RuntimeError)("stopped")


def _download_via_ui_button(
    cdp,
    out_dir,
    button_index=0,
    port=None,
    stop_event=None,
    stopped_cls=None,
    deadline=None,
    response_start_index=None,
):
    """Click Gemini's full-size download button or overflow menu Download item.

    First probes DOM read-only so no temp directory or browser WS is created
    when no download trigger is present.
    """
    start_idx_js = "null" if response_start_index is None else str(int(response_start_index))
    probe = cdp.eval(
        r"""((startIdx, btnIdx) => {
          const allMrs = [...document.querySelectorAll("model-response")];
          const scope = (startIdx === null) ? [document] : allMrs.slice(Math.max(0, startIdx));
          const directSel = [
            'button[aria-label*="Download full size"]',
            'button[aria-label*="下载完整尺寸"]',
            'button[aria-label*="下载原图"]',
            'button[data-test-id*="download-generated-image"]'
          ].join(", ");
          const overflowSel = [
            'generated-image-overflow-menu button',
            'generated-image button[aria-label*="More options"]',
            'generated-image button[aria-label*="更多"]'
          ].join(", ");
          const isVisible = (el) => el && el.offsetParent !== null;
          const direct = [];
          const overflow = [];
          for (const root of scope) {
            for (const b of root.querySelectorAll(directSel)) {
              if (isVisible(b) && !direct.includes(b)) direct.push(b);
            }
            for (const b of root.querySelectorAll(overflowSel)) {
              if (isVisible(b) && !overflow.includes(b)) overflow.push(b);
            }
          }
          if (btnIdx < direct.length) {
            return { mode: "direct", found: true };
          }
          if (btnIdx < overflow.length) {
            return { mode: "overflow", found: true };
          }
          return { mode: "none", found: false, directCount: direct.length, overflowCount: overflow.length };
        })(%s, %d)"""
        % (start_idx_js, int(button_index)),
        timeout=_call_timeout(deadline),
    )
    if not isinstance(probe, dict) or not probe.get("found"):
        raise ValueError("no full-size download button found for image index %d" % int(button_index))

    gw = _get_gemini_web()
    target_port = gw.CDP_PORT if port is None else port
    st = gw.cdp_status(target_port)
    if st.get("mode") != "http":
        # The folder counts for every download in that browser, and is removed again.
        raise ValueError("the download button is only used in a Chrome of its own")
    abs_out_dir = os.path.abspath(os.path.expanduser(out_dir))
    os.makedirs(abs_out_dir, mode=0o700, exist_ok=True)
    tmp_dir = os.path.join(abs_out_dir, ".cdp-dl-%d-%d" % (os.getpid(), time.time_ns()))
    os.makedirs(tmp_dir, mode=0o700, exist_ok=True)
    bcdp = None
    menu_opened = False
    try:
        browser_ws = (st.get("ws_url") or "").strip()
        if browser_ws:
            try:
                bcdp = gw.CDP(gw._WS(browser_ws, stop_event=stop_event), stop_event=stop_event)
                bcdp.send(
                    "Browser.setDownloadBehavior",
                    {"behavior": "allow", "downloadPath": tmp_dir, "eventsEnabled": True},
                    timeout=_call_timeout(deadline),
                )
            except Exception as exc:
                if stopped_cls is not None and isinstance(exc, stopped_cls):
                    raise
                sys.stderr.write("Browser.setDownloadBehavior warning: %s\n" % exc)
        cdp.send(
            "Page.setDownloadBehavior",
            {"behavior": "allow", "downloadPath": tmp_dir},
            timeout=_call_timeout(deadline),
        )
        _pause_with_stop(stop_event, 0.5, stopped_cls)

        mode = probe.get("mode")
        scrolled = cdp.eval(
            r"""((startIdx, btnIdx, mode) => {
              const allMrs = [...document.querySelectorAll("model-response")];
              const scope = (startIdx === null) ? [document] : allMrs.slice(Math.max(0, startIdx));
              const sel = mode === "direct"
                ? 'button[aria-label*="Download full size"], button[aria-label*="下载完整尺寸"], button[aria-label*="下载原图"], button[data-test-id*="download-generated-image"]'
                : 'generated-image-overflow-menu button, generated-image button[aria-label*="More options"], generated-image button[aria-label*="更多"]';
              const isVisible = (el) => el && el.offsetParent !== null;
              const btns = [];
              for (const root of scope) {
                for (const b of root.querySelectorAll(sel)) {
                  if (isVisible(b) && !btns.includes(b)) btns.push(b);
                }
              }
              if (btnIdx >= btns.length) return false;
              btns[btnIdx].scrollIntoView({ block: "center" });
              return true;
            })(%s, %d, %s)"""
            % (start_idx_js, int(button_index), json.dumps(mode)),
            timeout=_call_timeout(deadline),
        )
        if not scrolled:
            raise ValueError("download trigger disappeared for image index %d" % int(button_index))

        _pause_with_stop(stop_event, 0.5, stopped_cls)
        clicked = cdp.eval(
            r"""((startIdx, btnIdx, mode) => {
              const allMrs = [...document.querySelectorAll("model-response")];
              const scope = (startIdx === null) ? [document] : allMrs.slice(Math.max(0, startIdx));
              const sel = mode === "direct"
                ? 'button[aria-label*="Download full size"], button[aria-label*="下载完整尺寸"], button[aria-label*="下载原图"], button[data-test-id*="download-generated-image"]'
                : 'generated-image-overflow-menu button, generated-image button[aria-label*="More options"], generated-image button[aria-label*="更多"]';
              const isVisible = (el) => el && el.offsetParent !== null;
              const btns = [];
              for (const root of scope) {
                for (const b of root.querySelectorAll(sel)) {
                  if (isVisible(b) && !btns.includes(b)) btns.push(b);
                }
              }
              if (btnIdx >= btns.length) return false;
              btns[btnIdx].click();
              return true;
            })(%s, %d, %s)"""
            % (start_idx_js, int(button_index), json.dumps(mode)),
            timeout=_call_timeout(deadline),
        )
        if not clicked:
            raise ValueError("failed to click %s download trigger" % mode)

        if mode == "overflow":
            menu_opened = True
            _pause_with_stop(stop_event, 0.5, stopped_cls)
            item_clicked = cdp.eval(
                r"""(() => {
                  const items = [...document.querySelectorAll('.cdk-overlay-pane [role="menuitem"], .cdk-overlay-pane .mat-mdc-menu-item')];
                  const hit = items.find((el) => /^(Download|下载)/i.test((el.innerText || "").trim()));
                  if (!hit) return false;
                  hit.click();
                  return true;
                })()""",
                timeout=_call_timeout(deadline),
            )
            if not item_clicked:
                raise ValueError("Download menu item not found inside overflow menu")
            menu_opened = False

        wait_end = time.time() + UI_DOWNLOAD_WAIT_SEC
        if deadline is not None:
            wait_end = min(wait_end, deadline)
        while time.time() < wait_end:
            _check_stop(stop_event, stopped_cls)
            try:
                entries = [
                    f for f in os.listdir(tmp_dir)
                    if not f.startswith(".") and not f.endswith(".crdownload")
                ]
            except OSError:
                entries = []
            if entries:
                entries.sort(
                    key=lambda fn: os.path.getmtime(os.path.join(tmp_dir, fn)),
                    reverse=True,
                )
                src = os.path.join(tmp_dir, entries[0])
                last_sz = -1
                for _ in range(10):
                    _check_stop(stop_event, stopped_cls)
                    try:
                        sz = os.path.getsize(src)
                    except OSError:
                        sz = -1
                    if sz > 0 and sz == last_sz:
                        break
                    last_sz = sz
                    _pause_with_stop(stop_event, 0.3, stopped_cls)
                if last_sz > 0:
                    with open(src, "rb") as fh:
                        raw = fh.read()
                    _check_size(raw)
                    ext, mime = detect_image_type(raw)
                    return raw, ext, mime, "ui_download"
            _pause_with_stop(stop_event, 0.5, stopped_cls)
        raise ValueError("UI download timed out waiting for file")
    finally:
        if menu_opened:
            try:
                saved_stop = getattr(cdp, "stop_event", None)
                cdp.stop_event = None
                cdp.send("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Escape", "code": "Escape", "windowsVirtualKeyCode": 27, "nativeVirtualKeyCode": 27}, timeout=3)
                cdp.send("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Escape", "code": "Escape", "windowsVirtualKeyCode": 27, "nativeVirtualKeyCode": 27}, timeout=3)
                cdp.stop_event = saved_stop
            except Exception:
                pass
        if bcdp is not None:
            bcdp.close()
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _download_one_attempt(
    cdp,
    url,
    frame_ids,
    main_frame_id,
    network_ready,
    stop_event,
    stopped_cls,
    full_size,
    deadline=None,
):
    """Single fetch attempt for one image URL. Return (raw, ext, mime, method)."""
    parsed = urllib.parse.urlparse(url)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ALLOWED_SCHEMES:
        raise ValueError("unsupported URL scheme: %s" % (scheme or "(none)"))

    if scheme == "data":
        raw, ext, mime = decode_data_url(url)
        return raw, ext, mime, "data"

    if scheme == "blob":
        return _fetch_via_page_eval(cdp, url, deadline=deadline)

    errors = []
    if full_size:
        for candidate in _full_size_candidates(url):
            if candidate == url:
                continue
            try:
                if network_ready and main_frame_id:
                    raw, ext, mime = _fetch_via_network(
                        cdp, candidate, main_frame_id, stop_event, stopped_cls, deadline=deadline
                    )
                    return raw, ext, mime, "network"
            except Exception as exc:
                if stopped_cls is not None and isinstance(exc, stopped_cls):
                    raise
                errors.append("full-size network: %s" % exc)

    if frame_ids:
        try:
            raw, ext, mime = _fetch_via_resource(
                cdp, url, frame_ids, stopped_cls=stopped_cls, deadline=deadline
            )
            return raw, ext, mime, "resource"
        except Exception as exc:
            if stopped_cls is not None and isinstance(exc, stopped_cls):
                raise
            errors.append("resource: %s" % exc)

    if main_frame_id and network_ready:
        try:
            raw, ext, mime = _fetch_via_network(
                cdp, url, main_frame_id, stop_event, stopped_cls, deadline=deadline
            )
            return raw, ext, mime, "network"
        except Exception as exc:
            if stopped_cls is not None and isinstance(exc, stopped_cls):
                raise
            errors.append("network: %s" % exc)

    try:
        return _fetch_via_page_eval(cdp, url, deadline=deadline)
    except Exception as exc:
        if stopped_cls is not None and isinstance(exc, stopped_cls):
            raise
        errors.append("page: %s" % exc)

    raise ValueError("; ".join(errors) or "no download strategy succeeded")


def _download_one(
    cdp,
    url,
    frame_ids,
    main_frame_id,
    network_ready,
    stop_event,
    stopped_cls,
    full_size,
    deadline=None,
):
    """Fetch one image URL with bounded retries. Return (raw, ext, mime, method)."""
    last_exc = None
    attempts = 1 + IMAGE_DOWNLOAD_RETRIES
    for attempt in range(attempts):
        _check_stop(stop_event, stopped_cls)
        if deadline is not None and time.time() >= deadline:
            break
        try:
            return _download_one_attempt(
                cdp,
                url,
                frame_ids,
                main_frame_id,
                network_ready,
                stop_event,
                stopped_cls,
                full_size,
                deadline=deadline,
            )
        except Exception as exc:
            if stopped_cls is not None and isinstance(exc, stopped_cls):
                raise
            last_exc = exc
            if _NON_RETRYABLE_ERR_RE.search(str(exc)):
                raise
            if attempt + 1 < attempts and (deadline is None or (deadline - time.time()) > IMAGE_RETRY_DELAY_SEC):
                _pause_with_stop(stop_event, IMAGE_RETRY_DELAY_SEC, stopped_cls)
    if last_exc is not None:
        raise last_exc
    raise ValueError("image download timed out")


def download_images(
    cdp,
    urls,
    out_dir=None,
    stop_event=None,
    stopped_cls=None,
    prefix="img",
    full_size=False,
    deadline=None,
    port=None,
    response_start_index=None,
):
    """Download image URLs over an active CDP session into out_dir."""
    gw = None
    if out_dir is None:
        gw = _get_gemini_web()
        out_dir = gw.default_image_dir()
    abs_out_dir = os.path.abspath(os.path.expanduser(out_dir))

    seen = set()
    unique_urls = []
    for raw_url in urls or []:
        if isinstance(raw_url, str) and raw_url and raw_url not in seen:
            seen.add(raw_url)
            unique_urls.append(raw_url)

    files = []
    downloaded = []
    errors = []

    if not unique_urls:
        return {
            "out_dir": abs_out_dir,
            "files": files,
            "downloaded": downloaded,
            "errors": errors,
        }

    needs_page = any(
        (urllib.parse.urlparse(u).scheme or "").lower() in ("http", "https")
        for u in unique_urls
    )
    frame_ids = []
    main_frame_id = ""
    network_ready = False
    if needs_page:
        _check_stop(stop_event, stopped_cls)
        if deadline is None or time.time() < deadline:
            tree = _get_resource_tree(cdp, stopped_cls=stopped_cls, deadline=deadline)
            frame_ids = _collect_frame_ids(tree)
            main_frame_id = frame_ids[0] if frame_ids else ""
            if main_frame_id and (deadline is None or time.time() < deadline):
                try:
                    enable_timeout = 5 if deadline is None else min(5, max(0.1, deadline - time.time()))
                    cdp.send("Network.enable", timeout=enable_timeout)
                    network_ready = True
                except Exception as exc:
                    if stopped_cls is not None and isinstance(exc, stopped_cls):
                        raise
                    sys.stderr.write("Network.enable warning: %s\n" % exc)
                    network_ready = False

    if len(unique_urls) > MAX_IMAGES_PER_TURN:
        skipped = len(unique_urls) - MAX_IMAGES_PER_TURN
        unique_urls = unique_urls[:MAX_IMAGES_PER_TURN]
        errors.append(
            {
                "url": "",
                "error": "truncated %d image(s) past per-turn limit %d"
                % (skipped, MAX_IMAGES_PER_TURN),
            }
        )

    seq = 0
    for url in unique_urls:
        _check_stop(stop_event, stopped_cls)
        seq += 1
        btn_idx = seq - 1
        if deadline is not None and time.time() >= deadline:
            errors.append({"url": url, "error": "image download timed out"})
            continue
        best = None
        fetch_err = None
        try:
            raw, ext, mime, method = _download_one(
                cdp,
                url,
                frame_ids,
                main_frame_id,
                network_ready,
                stop_event,
                stopped_cls,
                full_size,
                deadline=deadline,
            )
            w, h = _image_dimensions(raw, ext)
            best = (raw, ext, mime, method, w, h)
        except Exception as exc:
            if stopped_cls is not None and isinstance(exc, stopped_cls):
                raise
            if stop_event is not None and stop_event.is_set():
                raise (stopped_cls or RuntimeError)("stopped")
            fetch_err = exc

        if full_size and (deadline is None or time.time() < deadline):
            scheme = (urllib.parse.urlparse(url).scheme or "").lower()
            small = (
                best is not None
                and (best[4] or 0) < UI_DOWNLOAD_MIN_DIM
                and (best[5] or 0) < UI_DOWNLOAD_MIN_DIM
            )
            if best is None or small or scheme == "blob":
                try:
                    u_raw, u_ext, u_mime, u_method = _download_via_ui_button(
                        cdp,
                        abs_out_dir,
                        button_index=btn_idx,
                        port=port,
                        stop_event=stop_event,
                        stopped_cls=stopped_cls,
                        deadline=deadline,
                        response_start_index=response_start_index,
                    )
                    u_w, u_h = _image_dimensions(u_raw, u_ext)
                    if best is None:
                        best = (u_raw, u_ext, u_mime, u_method, u_w, u_h)
                    else:
                        old_area = (best[4] or 0) * (best[5] or 0)
                        new_area = (u_w or 0) * (u_h or 0)
                        if new_area > old_area or (new_area == old_area and len(u_raw) > len(best[0])):
                            best = (u_raw, u_ext, u_mime, u_method, u_w, u_h)
                except Exception as ui_exc:
                    if stopped_cls is not None and isinstance(ui_exc, stopped_cls):
                        raise
                    if stop_event is not None and stop_event.is_set():
                        raise (stopped_cls or RuntimeError)("stopped")
                    if best is None:
                        fetch_err = ValueError(
                            "%s; ui_download: %s" % (fetch_err or "download failed", ui_exc)
                        )

        if best is None:
            errors.append({"url": url, "error": str(fetch_err or "download failed")})
            continue

        raw, ext, mime, method, w, h = best
        try:
            path = save_image_bytes(raw, ext, abs_out_dir, seq, prefix=prefix)
            files.append(path)
            entry = {
                "url": url,
                "path": path,
                "bytes": len(raw),
                "mime": mime,
                "method": method,
            }
            if w is not None and h is not None:
                entry["width"] = w
                entry["height"] = h
            downloaded.append(entry)
        except Exception as exc:
            if stopped_cls is not None and isinstance(exc, stopped_cls):
                raise
            errors.append({"url": url, "error": str(exc)})

    return {
        "out_dir": abs_out_dir,
        "files": files,
        "downloaded": downloaded,
        "errors": errors,
    }


def list_gemini_tabs(port=None):
    """List open Gemini tabs via loopback CDP without altering them."""
    gw = _get_gemini_web()
    target_port = gw.CDP_PORT if port is None else port
    st = gw.cdp_status(target_port)
    if not st.get("ok"):
        raise gw.GeminiWebError(
            "Chrome debug port %s not reachable. Enable chrome://inspect/#remote-debugging "
            "or run: python3 %s launch" % (target_port, os.path.abspath(gw.__file__))
        )
    if st.get("mode") == "http":
        targets = gw.list_targets(st["port"]) or []
        pages = [t for t in targets if isinstance(t, dict) and t.get("type") == "page"]
        id_key = "id"
    else:
        browser_ws = st.get("ws_url")
        if not browser_ws:
            raise gw.GeminiWebError("Chrome debug port reachable, but no WebSocket URL available")
        cdp = gw.CDP(gw._WS(browser_ws))
        try:
            infos = (
                cdp.send("Target.getTargets", timeout=10, session_id="") or {}
            ).get("targetInfos") or []
        finally:
            cdp.close()
        pages = [t for t in infos if isinstance(t, dict) and t.get("type") == "page"]
        id_key = "targetId"
    out = []
    for page in pages:
        url = page.get("url") or ""
        if gw._on_gemini(url):
            out.append(
                {
                    "target_id": page.get(id_key) or "",
                    "url": url,
                    "conversation": bool(gw._conversation(url)),
                }
            )
    return out


def _select_gemini_tab(target_id, tab_url, port):
    gw = _get_gemini_web()
    if tab_url and not gw._on_gemini(tab_url):
        raise gw.GeminiWebError(
            "tab URL must be on %s" % urllib.parse.urlparse(gw.GEMINI_URL).netloc
        )
    if target_id or tab_url:
        return target_id, tab_url
    tabs = list_gemini_tabs(port=port)
    conv_tabs = [t for t in tabs if t.get("conversation")]
    chosen_pool = conv_tabs if conv_tabs else tabs
    if not chosen_pool:
        raise gw.GeminiWebError("no open Gemini Web tab found")
    if len(chosen_pool) > 1:
        desc = ", ".join(
            "%s (%s)" % (t.get("target_id") or "?", t.get("url") or "")
            for t in chosen_pool
        )
        raise gw.GeminiWebError(
            "multiple Gemini Web tabs found; pass --target-id or --tab-url: %s" % desc
        )
    return chosen_pool[0]["target_id"], chosen_pool[0]["url"]


def fetch_images(
    target_id=None,
    tab_url=None,
    out_dir=None,
    all_responses=False,
    port=None,
    stop_event=None,
    full_size=False,
):
    """Attach to an existing Gemini tab (or reopen tab_url) and download its images."""
    gw = _get_gemini_web()
    chosen_id, chosen_url = _select_gemini_tab(target_id, tab_url, port)
    out_dir = out_dir or gw.default_image_dir()
    cdp = None
    real_target_id = chosen_id or ""
    current_url = chosen_url or ""
    try:
        cdp, real_target_id = gw.connect_tab(
            target_id=chosen_id,
            tab_url=chosen_url,
            create_new=False,
            port=port,
            stop_event=stop_event,
        )
        current_url = gw._still(gw._wait_ready(cdp), chosen_url)
        snap = gw._history(
            cdp,
            conversation=bool(gw._conversation(current_url)),
            reopened=bool(real_target_id != chosen_id),
        )
        current_url = gw._still(snap.get("url"), current_url)
        deadline = time.time() + IMAGE_WAIT_SEC
        while True:
            responses = snap.get("responses") or []
            picked = responses if all_responses else (responses[-1:] if responses else [])
            loading = any(r.get("imagesLoading") for r in picked)
            if not loading or time.time() >= deadline:
                break
            gw._pause(stop_event, 0.5)
            snap = gw._snapshot_responses(cdp) or {}
            current_url = gw._still(snap.get("url"), current_url)

        urls = []
        for resp in picked:
            for u in resp.get("images") or []:
                if isinstance(u, str) and u and u not in urls:
                    urls.append(u)

        dl = download_images(
            cdp,
            urls,
            out_dir=out_dir,
            stop_event=stop_event,
            stopped_cls=gw.Stopped,
            full_size=full_size,
        )
        files = dl["files"]
        errors = dl["errors"]
        status = "error" if (urls and not files and errors) else "done"
        return {
            "status": status,
            "target_id": real_target_id,
            "url": current_url,
            "out_dir": dl["out_dir"],
            "images": urls,
            "files": files,
            "downloaded": dl["downloaded"],
            "errors": errors,
        }
    finally:
        if cdp is not None:
            cdp.close()


def run_and_fetch(
    prompt,
    target_id=None,
    tab_url=None,
    create_new=True,
    out_dir=None,
    timeout=None,
    settle=None,
    port=None,
    stop_event=None,
):
    """Send a prompt via gemini_web.run_turn and download generated images locally."""
    gw = _get_gemini_web()
    return gw.run_turn(
        prompt,
        target_id=target_id,
        tab_url=tab_url,
        create_new=create_new,
        timeout=timeout,
        settle=settle,
        port=port,
        stop_event=stop_event,
        download_images=True,
        image_dir=out_dir,
    )


def _build_parser():
    parser = argparse.ArgumentParser(
        description="Fetch generated images from Gemini Web via local Chrome CDP."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_tabs = sub.add_parser("tabs", help="List open Gemini Web tabs.")
    p_tabs.add_argument("--port", type=int, default=None, help="CDP debug port.")

    p_fetch = sub.add_parser("fetch", help="Download images from an existing Gemini tab.")
    p_fetch.add_argument("--target-id", default=None, help="Chrome target id.")
    p_fetch.add_argument("--tab-url", default=None, help="Gemini conversation URL.")
    p_fetch.add_argument("--out-dir", default=None, help="Local output directory.")
    p_fetch.add_argument("--all", action="store_true", help="Fetch images from all responses.")
    p_fetch.add_argument("--full-size", action="store_true", help="Try =s0 full-size variant first.")
    p_fetch.add_argument("--port", type=int, default=None, help="CDP debug port.")

    p_run = sub.add_parser("run", help="Send a prompt and download generated images.")
    p_run.add_argument("--target-id", default=None, help="Chrome target id.")
    p_run.add_argument("--tab-url", default=None, help="Gemini conversation URL.")
    p_run.add_argument("--out-dir", default=None, help="Local output directory.")
    p_run.add_argument("--timeout", type=int, default=None, help="Turn timeout in seconds.")
    p_run.add_argument("--settle", type=float, default=None, help="Settle wait in seconds.")
    p_run.add_argument("--port", type=int, default=None, help="CDP debug port.")
    p_run.add_argument("prompt", nargs="+", help="Prompt text to send to Gemini Web.")
    return parser


def main(argv=None):
    parser = _build_parser()
    args = parser.parse_args(argv)
    gw = _get_gemini_web()
    try:
        if args.command == "tabs":
            res = {"tabs": list_gemini_tabs(port=args.port)}
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        if args.command == "fetch":
            res = fetch_images(
                target_id=args.target_id,
                tab_url=args.tab_url,
                out_dir=args.out_dir,
                all_responses=args.all,
                port=args.port,
                full_size=args.full_size,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0 if res.get("status") == "done" else 1
        if args.command == "run":
            prompt = " ".join(args.prompt)
            create_new = not args.target_id and not args.tab_url
            res = run_and_fetch(
                prompt,
                target_id=args.target_id,
                tab_url=args.tab_url,
                create_new=create_new,
                out_dir=args.out_dir,
                timeout=args.timeout,
                settle=args.settle,
                port=args.port,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0 if res.get("status") == "done" else 1
    except gw.GeminiWebError as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    sys.exit(main())
