"""A DevTools port for the tests. It plays Grok Bot, Doubao Work or a Chrome with Gemini.

No script is run here. The stub knows each script of the plugins in experimental/
by a piece of its text and answers as the page would; an unknown script is an error.
"""

import base64
import hashlib
import json
import re
import struct
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlparse

GEMINI_START = "https://gemini.google.com/app"
SEND_BUTTON = {"x": 100, "y": 100, "disabled": False}


class Dropped(Exception):
    """The connection is closed without an answer."""


class PageError(Exception):
    """The script throws."""


class FakeSocket(object):
    """The end of a connection on which nothing ever comes."""

    def __init__(self):
        self.sent = bytearray()
        self.closed = False

    def settimeout(self, _timeout):
        pass

    def sendall(self, data):
        self.sent.extend(data)

    def recv(self, _size):
        return b""

    def close(self):
        self.closed = True


class StubDevTools(object):
    """The browser. Set the times and faults of its pages before they are used."""

    def __init__(self, port=0):
        self.log = []  # (what happened, id of the tab or bot, text)
        self.pages = {}  # id -> page, in the order of opening
        self.chats = {}  # address of a Gemini conversation -> its answers
        self.load_sec = 0  # until a new page can be used
        self.close_sec = 0  # from the answer to Target.closeTarget until the tab is gone
        self.http = True  # False: no /json, as in a Chrome set in chrome://inspect
        self.open_sec = 0  # until Grok Bot has loaded a conversation
        self.key_sec = 0  # from the sending to the key that Grok Bot returns for it
        self.history_sec = 0  # from the Gemini editor to the first earlier message
        self.history_polls = 0  # so many polls before one more of them shows up
        self.answer_sec = 0  # None: it answers until it is stopped
        self.busy_after_sec = 0  # until an answer shows that it can be stopped
        self.reply = "answer %d\nRESULT: ok %d"
        # What an answer shows until it is complete. None: no word yet, and Gemini has
        # no answer at all in the conversation if it is stopped then.
        self.half = "half of it"
        self.stops = True  # False: there is no way to stop an answer
        self.sends = True  # False: a prompt gets lost
        self.types = True  # False: the editor takes no text
        self.asks = False  # True: Grok Bot waits for an answer of the user
        # One for each of the next polls, and for each prompt that Grok Bot has
        # just sent: an exception or None.
        self.faults = []
        self.frozen = False  # the pages accept connections and answer nothing
        self.images = []  # URLs attached to Gemini answers
        self.images_loading = False
        self.resources = {}  # url -> bytes (or Exception/None) for Page.getResourceContent
        self.network_resources = {}  # url -> (status, bytes) for Network.loadNetworkResource
        self.streams = {}  # handle -> (bytes, offset)
        self.closed_streams = []
        self.io_chunk_size = 0  # if > 0, cap each IO.read chunk
        self.eval_images = {}  # url -> dict returned by in-page fetch/canvas script
        self.fragment_size = 0  # if > 0, split WS frames into fragments with a ping
        self.ui_download_bytes = None  # bytes written when Download menuitem is clicked
        self.download_path = ""
        self.next_stream = 0
        self.doubao_signed_in = True
        self.doubao_cloud_ok = True
        # Blocks of Doubao Work before its answer. Every poll sees one more of them.
        self.doubao_work = []
        self.doubao_runtime = "cloud"
        self.doubao_mode = "云端运行"
        self.doubao_quota_spent = ""
        self.doubao_end = {}  # how it ends, if not with "succeed"
        self.count = 0
        self.lock = threading.RLock()
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_GET(self):
                if self.headers.get("Upgrade"):
                    if stub.frozen:
                        stub.log.append(("HANGS", "", ""))
                        stub.hang()
                    stub.talk(self)
                elif not stub.http:
                    self.send_error(404)
                elif self.path == "/json/version":
                    self.reply({"Browser": "Stub", "webSocketDebuggerUrl": stub.ws()})
                elif self.path == "/json/list":
                    self.reply([stub.row(page) for page in list(stub.pages.values())])
                else:
                    self.send_error(404)

            def do_PUT(self):
                path, _mark, url = self.path.partition("?")
                if path != "/json/new" or not stub.http:
                    return self.send_error(404)
                return self.reply(stub.row(stub.open_tab(unquote(url))))

            def reply(self, data):
                body = json.dumps(data).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        threading.Thread(
            target=self.httpd.serve_forever, args=(0.05,), daemon=True
        ).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def hang(self):
        """Hold a new connection or a message until the pages are no longer frozen."""
        end = time.monotonic() + 60
        while self.frozen and time.monotonic() < end:
            time.sleep(0.05)

    # What a test asks or does.

    def happened(self, *kinds):
        """The log without the names of tabs, only of these kinds."""
        return [(kind, text) for kind, _where, text in self.log if kind in kinds]

    def add_grok_bot(self):
        page = self.pages["grok"] = GrokBot(self)
        return page

    def add_doubao(self):
        page = self.pages["doubao"] = DoubaoPage(self)
        return page

    def open_tab(self, url):
        self.count += 1
        page = self.pages["tab%d" % self.count] = GeminiTab(self, self.count, url)
        self.log.append(("OPEN", page.id, url))
        return page

    def next_answer(self):
        self.count += 1
        return self.reply.replace("%d", str(self.count))

    # DevTools.

    def ws(self, path="browser/stub"):
        return "ws://127.0.0.1:%d/devtools/%s" % (self.port, path)

    def row(self, page):
        address = self.ws("page/" + page.id)
        return dict(page.row(), id=page.id, webSocketDebuggerUrl=address)

    def talk(self, handler):
        """Serve one WebSocket until it is closed."""
        key = handler.headers["Sec-WebSocket-Key"]
        accept = hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode())
        handler.wfile.write(
            b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
            b"Connection: Upgrade\r\nSec-WebSocket-Accept: "
            + base64.b64encode(accept.digest())
            + b"\r\n\r\n"
        )
        handler.close_connection = True
        page_id = handler.path.rpartition("/")[2]
        lock = threading.Lock()

        def answer(message):
            self.hang()  # A page that hangs reads this later.
            reply = {"id": message["id"]}
            try:
                where = message.get("sessionId") or page_id
                reply["result"] = self.do(where, message["method"], message["params"])
            except PageError as exc:
                reply["result"] = {"exceptionDetails": {"text": str(exc)}}
            except Dropped:
                handler.connection.shutdown(2)
                return
            data = json.dumps(reply).encode("utf-8")
            frames = []
            if self.fragment_size > 0 and len(data) > self.fragment_size:
                parts = [
                    data[i : i + self.fragment_size]
                    for i in range(0, len(data), self.fragment_size)
                ]
                for idx, chunk in enumerate(parts):
                    fin = 0x80 if idx == len(parts) - 1 else 0x00
                    opcode = 0x01 if idx == 0 else 0x00
                    frames.append(ws_frame(fin | opcode, chunk))
                    if idx == 0:
                        frames.append(ws_frame(0x89, b"ping"))
            else:
                frames.append(ws_frame(0x81, data))
            try:
                with lock:
                    for frame in frames:
                        handler.wfile.write(frame)
            except OSError:
                pass  # The plugin has hung up.

        while True:
            try:
                message = read_message(handler.rfile)
            except (OSError, struct.error):
                return
            if message is None:
                return
            # A script that waits does not hold up the ones after it.
            threading.Thread(target=answer, args=(message,), daemon=True).start()

    def do(self, where, method, params):
        if method == "Target.getTargets":
            rows = [dict(p.row(), targetId=p.id) for p in self.pages.values()]
            return {"targetInfos": rows}
        if method == "Target.createTarget":
            return {"targetId": self.open_tab(params["url"]).id}
        if method == "Target.closeTarget":
            tid = params.get("targetId")
            if self.close_sec:
                threading.Timer(self.close_sec, self.pages.pop, (tid, None)).start()
            else:
                self.pages.pop(tid, None)
            self.log.append(("CLOSE", tid or "", ""))
            return {"success": True}
        if method == "Target.attachToTarget":
            return {"sessionId": params["targetId"]}
        if method == "Emulation.setFocusEmulationEnabled":
            return {}
        if method in ("Browser.setDownloadBehavior", "Page.setDownloadBehavior"):
            self.download_path = params.get("downloadPath") or ""
            return {}
        if method == "Page.getResourceTree":
            return {"frameTree": {"frame": {"id": "frame-main"}, "childFrames": []}}
        if method == "Page.getResourceContent":
            url = params.get("url")
            item = self.resources.get(url)
            if isinstance(item, Exception):
                raise PageError(str(item))
            if item is None:
                raise PageError("No resource with given URL found")
            import base64 as _b64

            return {"content": _b64.b64encode(item).decode("ascii"), "base64Encoded": True}
        if method == "Network.enable":
            return {}
        if method == "Network.loadNetworkResource":
            url = params.get("url")
            if url not in self.network_resources:
                return {"resource": {"success": False, "netErrorName": "ERR_FAILED"}}
            status, body = self.network_resources[url]
            if not (200 <= status < 300):
                return {"resource": {"success": True, "httpStatusCode": status}}
            with self.lock:
                self.next_stream += 1
                handle = "stream-%d" % self.next_stream
                self.streams[handle] = [body, 0]
            return {"resource": {"success": True, "httpStatusCode": status, "stream": handle}}
        if method == "IO.read":
            handle = params.get("handle")
            entry = self.streams.get(handle)
            if entry is None:
                raise PageError("Invalid stream handle")
            import base64 as _b64

            body, offset = entry
            req_size = int(params.get("size") or len(body) or 1)
            step = min(req_size, self.io_chunk_size) if self.io_chunk_size > 0 else req_size
            chunk = body[offset : offset + step]
            offset += len(chunk)
            entry[1] = offset
            eof = offset >= len(body)
            return {
                "data": _b64.b64encode(chunk).decode("ascii"),
                "base64Encoded": True,
                "eof": eof,
            }
        if method == "IO.close":
            handle = params.get("handle")
            self.streams.pop(handle, None)
            self.closed_streams.append(handle)
            return {}
        if method == "Browser.close":
            self.log.append(("BROWSER_CLOSE", "", ""))
            return {}
        page = self.pages.get(where)
        if page is None:
            raise Dropped()
        if method == "Runtime.evaluate":
            return {"result": {"value": page.evaluate(params["expression"])}}
        if method.startswith("Input."):
            page.input(method[6:], params)
        return {}

    def fault(self):
        """What goes wrong now, if anything."""
        fault = self.faults.pop(0) if self.faults else None
        if fault is not None:
            raise fault


def ws_frame(first_byte, data):
    size = len(data)
    if size < 126:
        head = struct.pack("!BB", first_byte, size)
    elif size < 65536:
        head = struct.pack("!BBH", first_byte, 126, size)
    else:
        head = struct.pack("!BBQ", first_byte, 127, size)
    return head + data


def read_message(stream):
    """The next text message of the client, or None at the end."""
    while True:
        hdr = stream.read(2)
        if len(hdr) < 2:
            return None
        opcode, size = struct.unpack("!BB", hdr)
        opcode &= 0x0F
        size &= 0x7F
        if size == 126:
            size = struct.unpack("!H", stream.read(2))[0]
        elif size == 127:
            size = struct.unpack("!Q", stream.read(8))[0]
        mask = stream.read(4)
        data = bytes(b ^ mask[i % 4] for i, b in enumerate(stream.read(size)))
        if opcode == 0xA:  # Pong reply to an interleaved ping.
            continue
        if opcode == 0x8:
            return None
        return json.loads(data.decode("utf-8")) if opcode == 0x1 else None


class Page(object):
    """What both have in common: one answer at a time, which can be stopped."""

    def __init__(self, stub, name):
        self.stub = stub
        self.id = name
        self.ready_at = time.monotonic() + stub.load_sec
        self.began = None  # when the running answer began
        self.halves = 0  # how often it was seen before it was complete

    def ready(self, after=0):
        return time.monotonic() >= self.ready_at + after

    def begin(self, where, prompt):
        with self.stub.lock:
            self.stub.log.append(("SEND", where, prompt))
            self.began = time.monotonic()
            self.text = self.stub.next_answer()

    def busy(self):
        """Whether an answer is running and shows it. Ends one that is complete."""
        with self.stub.lock:
            if self.began is None:
                return False
            ran, limit = time.monotonic() - self.began, self.stub.answer_sec
            if limit is not None and ran >= limit:
                self.end(self.text)
                return False
            return ran >= self.stub.busy_after_sec

    def half(self):
        self.halves += 1
        return self.stub.half

    def end(self, text):
        self.began = None
        self.answers().append(text)

    def stop(self, where):
        with self.stub.lock:
            if not self.stub.stops or not self.busy():
                return False
            self.stub.log.append(("STOP", where, ""))
            if self.stub.half is None:
                self.began = None
            else:
                self.end("cut off")
            return True


class GeminiTab(Page):
    def __init__(self, stub, number, url):
        super().__init__(stub, "tab%d" % number)
        bare = urlparse(url).path in ("", "/")
        self.url = GEMINI_START if bare else url  # Gemini goes there itself.
        self.draft = ""
        self.front = False  # whether the user looks at it
        self.polls = 0  # since the first earlier message has shown up
        self.mode = "Neon"
        self.effort = "Low"
        self.locked_models = {"carbon"}
        self.no_thinking_models = {"auto"}
        self.menu_open = False
        self.sub_open = False

    def row(self):
        return {"type": "page", "url": self.url}

    def answers(self):
        return self.stub.chats.setdefault(self.url, [])

    def visit(self, url):
        """The user opens something else here. A running answer ends out of sight."""
        with self.stub.lock:
            if self.began is not None:
                self.end(self.text)
            self.url = url

    def _submit(self):
        if self.stub.sends and self.draft:
            prompt, self.draft = self.draft, ""
            if self.url == GEMINI_START:
                self.url += "/chat-" + self.id
            self.begin(self.id, prompt)

    def input(self, what, params):
        if what == "insertText":
            self.type(params["text"])
        elif what == "dispatchKeyEvent" and params.get("type") == "keyDown":
            key = params.get("key")
            if key == "Enter":
                self._submit()
            elif key == "Escape":
                self.menu_open = False
                self.sub_open = False
        elif what == "dispatchMouseEvent" and params["type"] == "mouseReleased":
            if params["x"] == SEND_BUTTON["x"]:
                self._submit()

    def type(self, text):
        self.stub.log.append(("TYPE", self.id, text))
        if self.stub.types:
            self.draft += text

    def evaluate(self, script):
        url = urlparse(self.url)
        host = re.search(r'location\.host === "([^"]*)" && ', script)
        path = re.search(r'location\.pathname\.endsWith\("([^"]*)"\) && ', script)
        if host and url.netloc != host.group(1):
            return False
        if path and not url.path.endswith(path.group(1)):
            return False
        if 'state: "loading"' in script:
            state = "ready" if self.ready() else "loading"
            return {"state": state, "href": self.url}
        if script == "document.visibilityState":
            return "visible" if self.front else "hidden"
        if "labelRe = /^(Acknowledge|" in script:
            return None
        if script.startswith('!!document.querySelector(\'button[data-test-id="bard-mode-menu-button"]'):
            return True
        if 'bard-mode-menu-button' in script and "btn.click();" in script:
            self.menu_open = True
            self.sub_open = False
            return True
        if "hasThinking:" in script:
            rows = [
                ("Auto", "Auto\nAdapts to your needs", "bard-mode-option-auto"),
                ("Helium", "Everyday help\nHelium", "bard-mode-option-helium"),
                ("Neon", "Deeper analysis\nNeon", "bard-mode-option-neon"),
                ("Carbon", "Code & complex work\nCarbon", "bard-mode-option-upsell_MODE_CATEGORY_ULTRA"),
            ]
            models = [
                {
                    "idx": idx,
                    "text": label,
                    "checked": self.mode.lower() == name.lower(),
                    "disabled": False,
                    "testid": testid,
                    "locked": name.lower() in self.locked_models,
                }
                for idx, (name, label, testid) in enumerate(rows)
            ]
            return {
                "open": self.menu_open,
                "btnText": self.mode,
                "models": models,
                "hasThinking": self.mode.lower() not in self.no_thinking_models,
                "thinkingDisabled": False,
            }
        if "primary.querySelectorAll('[role=\"menuitemradio\"]')" in script and "items[idx].click();" in script:
            m = re.search(r"\)\((\d+)\)$", script)
            idx = int(m.group(1)) if m else -1
            names = ["Auto", "Helium", "Neon", "Carbon"]
            if 0 <= idx < len(names):
                self.mode = names[idx]
                self.menu_open = False
                self.sub_open = False
                return True
            return False
        if "thinking level|思考" in script and "tl.click();" in script:
            if self.mode.lower() in self.no_thinking_models:
                return False
            self.sub_open = True
            return True
        if "sub.querySelectorAll('[role=\"menuitemradio\"]')" in script and "items[idx].click();" in script:
            m = re.search(r"\)\((\d+)\)$", script)
            idx = int(m.group(1)) if m else -1
            efforts = ["Low", "Medium", "High"]
            if 0 <= idx < len(efforts):
                self.effort = efforts[idx]
                self.menu_open = False
                self.sub_open = False
                return True
            return False
        if "sub.querySelectorAll('[role=\"menuitemradio\"]')" in script:
            if not self.sub_open:
                return None
            return [
                {"idx": 0, "text": "Low\nFast and efficient", "checked": self.effort == "Low", "disabled": False},
                {"idx": 1, "text": "Medium\nBalanced depth", "checked": self.effort == "Medium", "disabled": False},
                {"idx": 2, "text": "High\nExtra thorough", "checked": self.effort == "High", "disabled": False},
            ]
        if "directCount:" in script:
            if self.stub.ui_download_bytes is not None:
                return {"mode": "overflow", "found": True}
            return {"mode": "none", "found": False, "directCount": 0, "overflowCount": 0}
        if "download-generated-image" in script and "scrollIntoView" in script:
            return self.stub.ui_download_bytes is not None
        if "download-generated-image" in script and "btns[btnIdx].click()" in script:
            return self.stub.ui_download_bytes is not None
        if "/^(Download|下载)/i.test" in script:
            if self.stub.ui_download_bytes is not None and self.stub.download_path:
                import os as _os
                dest = _os.path.join(self.stub.download_path, "Gemini_Generated_Image_stub.jpg")
                with open(dest, "wb") as _fh:
                    _fh.write(self.stub.ui_download_bytes)
                return True
            return False
        if "blobToDataUrl" in script:
            m = re.search(r'\)\((".*"), \d+\)$', script)
            target_url = json.loads(m.group(1)) if m else ""
            if target_url in self.stub.eval_images:
                return self.stub.eval_images[target_url]
            return {"ok": False, "error": "not configured in stub"}
        if 'querySelectorAll("model-response")' in script:
            self.stub.fault()
            return self.snapshot()
        if 'new ClipboardEvent("paste"' in script:
            m = re.search(r'\)\((".*")\)$', script, re.S)
            if m:
                self.type(json.loads(m.group(1)))
            return None
        if "ed.scrollIntoView" in script:
            if self.draft:
                self.stub.log.append(("DELETE", self.id, self.draft))
                self.draft = ""
            return True
        if 'execCommand("selectAll"' in script:
            if self.draft:
                self.stub.log.append(("DELETE", self.id, self.draft))
            self.draft = ""
            return None
        if 'execCommand("insertText"' in script:
            self.type(json.loads(script[script.rindex('("') + 1 : -1]))
            return None
        if "button.send-button" in script:
            if "b.click()" in script:
                self._submit()
                return None
            return SEND_BUTTON
        if "b.click()" in script:
            return self.stop(self.id)
        if "ed.innerText" in script:
            return self.draft
        raise PageError("unknown script: " + script)

    def snapshot(self):
        busy = self.busy()
        if self.ready(self.stub.history_sec):
            self.polls += 1
        shown = [
            text
            for number, text in enumerate(self.answers())
            if self.polls > number * self.stub.history_polls
        ]
        if busy and self.stub.half is not None:
            shown.append(self.half())
        responses = []
        for idx, text in enumerate(shown):
            is_last = idx == len(shown) - 1
            imgs = list(self.stub.images) if (is_last and not busy) else []
            loading = bool(self.stub.images_loading and is_last and not busy)
            dl_btns = len(imgs) if (imgs and self.stub.ui_download_bytes is not None) else 0
            responses.append(
                {
                    "text": text,
                    "images": imgs,
                    "imagesLoading": loading,
                    "hasImageContainer": bool(imgs or loading),
                    "downloadButtons": dl_btns,
                }
            )
        return {
            "url": self.url,
            "count": len(shown),
            "responses": responses,
            "busy": busy,
            "editorText": self.draft,
        }


class GrokBot(Page):
    """One window. Its bots share the running answer."""

    def __init__(self, stub):
        super().__init__(stub, "grok")
        self.entries = {"b1": [], "b2": []}  # keys of prompts, texts of answers
        self.sending = {}

    def row(self):
        return {"type": "page", "url": "file:///app.asar/renderer/index.html"}

    def answers(self):
        return self.entries[self.bot]

    def evaluate(self, script):
        names = dict(re.findall(r'(?:const|let) (\w+) = ("(?:[^"\\]|\\.)*")', script))
        names = {name: json.loads(value) for name, value in names.items()}
        if script.startswith("JSON.stringify({s:"):
            return json.dumps({"s": 2 if self.ready() else 0, "b": 1})
        if script.endswith("!== null"):
            return self.ready()
        if "s.off = true" in script:
            token = re.search(r's\.token !== "(\w+)"', script).group(1)
            send = self.sending.get(token, {"sent": False})
            send["off"] = True
            return send["sent"]
        if not self.ready():
            raise PageError("Couldn't reach Grok Bot stores. Is the app signed in?")
        if "journal.sendPrompt(" in script:
            return self.send(names["id"], names["prompt"], script)
        if "roster.interruptAgentRun(" in script:
            return self.stop(names["id"])
        if ".findIndex(" in script:
            self.stub.fault()
            return self.poll(names["id"], names["key"])
        if "rows().map(" in script:
            return [{"id": "b1", "name": "Grok Bot"}, {"id": "b2", "name": "Foo"}]
        raise PageError("unknown script: " + script)

    def send(self, bot, prompt, script):
        found = re.search(r'token: "(\w+)"', script)
        send = {"off": False, "sent": False}
        self.sending[found.group(1) if found else ""] = send
        time.sleep(self.stub.open_sec)
        if send["off"] and "if (send.off) return" in script:
            return ""
        send["sent"] = True
        key = "key-%d" % len(self.stub.log)
        self.bot = bot
        if self.stub.sends:
            self.entries[bot].append(key)
            self.begin(bot, prompt)
        time.sleep(self.stub.key_sec)
        self.stub.fault()
        return key

    def poll(self, bot, key):
        busy = self.busy()
        entries = self.entries[bot]
        found = key in entries
        replies = entries[entries.index(key) + 1 :] if found else []
        replies = [{"key": t, "streaming": False, "text": t} for t in replies]
        if busy and found:
            replies.append({"key": "half", "streaming": True, "text": self.half()})
        return {
            "busy": busy,
            "needsInput": self.stub.asks,
            "found": found,
            "replies": replies,
        }


class DoubaoPage(Page):
    """One Doubao Work chat page for doubao:desktop tests."""

    def __init__(self, stub):
        super().__init__(stub, "doubao")
        self.url = "doubaowork://doubaowork-chat/chat"
        self.sends = 0
        self.draft = ""
        self.stored = []
        self.polls = 0  # since the last task was sent

    def busy(self):
        """Its answer does not begin while there is work to show."""
        work = self.stub.doubao_work
        if self.began is not None and work and self.polls <= len(work):
            return True
        return super().busy()

    def blocks(self, busy):
        """The content of its message, as the app keeps it."""
        work = self.stub.doubao_work
        if busy and work:
            return work[: self.polls]
        text = self.half() if busy else self.stub.doubao_quota_spent or self.stored[-1]
        return work + [{"id": "answer", "type": 10000, "text": text}]

    def row(self):
        return {"type": "page", "url": self.url}

    def answers(self):
        return self.stored

    def evaluate(self, script):
        if "hasSidebar:" in script:
            signed_in = self.ready() and self.stub.doubao_signed_in
            return {
                "url": self.url,
                "hasSidebar": True,
                "loggedOut": not self.stub.doubao_signed_in,
                "signedIn": signed_in,
                "input": self.ready(),
                "hasNewTask": self.ready(),
                "sends": self.sends,
            }
        if "create_office_task_button" in script:
            self.sends = 0
            self.draft = ""
            self.began = None
            self.stored = []
            return ""
        if "no cloud option in the mode menu" in script:
            if self.stub.doubao_cloud_ok:
                return ""
            return "no cloud option in the mode menu"
        if "ed.chain().clearContent(true).insertContent(" in script:
            match = re.search(r"const lines = (\[.*?\]);", script, re.S)
            lines = json.loads(match.group(1)) if match else []
            if self.stub.types:
                self.draft = "\n".join(lines)
                return len(self.draft)
            self.draft = ""
            return 0
        if "chat_input_send_button" in script:
            if self.stub.sends and self.draft:
                prompt, self.draft = self.draft, ""
                self.sends += 1
                self.polls = 0
                self.begin("doubao", prompt)
            return True
        if "content_blocks_v2 ||" in script:
            self.stub.fault()
            self.polls += 1
            busy = self.busy()
            blocks = self.blocks(busy) if busy or self.stored else []
            finished = bool(not busy and self.stored)
            snap = {
                "sends": self.sends,
                "reply": bool(blocks),
                "mode": self.stub.doubao_mode,
                "runtime": self.stub.doubao_runtime,
                "blocks": blocks,
                "finished": finished,
                "status": "",
                "reason": "succeed" if self.stored else "",
                "error": "",
                "url": self.url,
            }
            return dict(snap, **self.stub.doubao_end) if finished else snap
        if "chat_input_local_break_button" in script:
            return self.stop(self.id)
        raise PageError("unknown script: " + script)
