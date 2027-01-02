#!/usr/bin/env python3
"""Experimental Grok Bot desktop bridge over local CDP. No login-state access."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import time
import uuid


def _load_cdp_base():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cdp_base.py")
    spec = importlib.util.spec_from_file_location("_paihuo_cdp_base_grokbot", path)
    if spec is None or spec.loader is None:
        raise ImportError("cannot load cdp_base.py from %s" % path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


cdp_base = _load_cdp_base()

socket = cdp_base.socket
_port = cdp_base.parse_port


CDP_PORT = _port("GROKBOT_CDP_PORT", "9333")
APP_PATH = os.environ.get("GROKBOT_APP") or "/Applications/Grok Bot.app"
PROCESS_MATCH = "Grok Bot.app/Contents/MacOS/Grok Bot"
SETTLE_SEC = 8
TURN_HARD_SEC = 600
CONNECT_SEC = 20
POLL_SEC = 1
POLL_TRIES = 5  # so many failed polls in a row end the turn
SEND_CHECK_SEC = 15
STOP_TRY_SEC = 4  # less than the 5 seconds until paihuo kills the plugin
STOP_AGAIN_SEC = 0.3
OPENER = cdp_base.OPENER


class GrokbotError(cdp_base.CdpError):
    pass


class Stopped(cdp_base.CdpStopped, GrokbotError):
    """The stop_event of the turn is set."""


def _pause(stop_event, seconds=0):
    """Sleep, but raise Stopped as soon as the turn is to end."""
    cdp_base.pause_until(stop_event, seconds, stopped_cls=Stopped)


def _http_json(url, timeout=2):
    return cdp_base.http_json(url, timeout=timeout, error_cls=GrokbotError)


def list_targets(port=None):
    return cdp_base.list_targets(CDP_PORT if port is None else port, timeout=2)


def cdp_open(port=None):
    return list_targets(port) is not None


def _pgrep_running():
    try:
        proc = subprocess.run(
            ["pgrep", "-f", PROCESS_MATCH],
            capture_output=True,
            text=True,
            timeout=5,
        )
        return proc.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _start_app():
    args = [
        "open",
        "-a",
        APP_PATH,
        "--args",
        "--remote-debugging-port=%s" % CDP_PORT,
        "--remote-debugging-address=127.0.0.1",
    ]
    subprocess.Popen(
        args,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,  # It stays open when the session ends.
    )


def missing():
    """Why this bridge cannot be used on this computer, or an empty string."""
    return "" if os.path.exists(APP_PATH) else "Grok Bot app not found: %s" % APP_PATH


def launch(timeout=30, stop_event=None):
    if cdp_open():
        wait_ready(timeout=timeout, stop_event=stop_event)
        return {"port": CDP_PORT, "restarted": False}
    if missing():
        raise GrokbotError(missing())
    # Never quit it here: the user may be in the middle of something.
    if _pgrep_running():
        raise GrokbotError(
            "Grok Bot is open without debug port %s. Quit it and try again; "
            "paihuo then starts it with the port" % CDP_PORT
        )
    _start_app()
    deadline = time.time() + timeout
    while time.time() < deadline:
        if cdp_open():
            wait_ready(max(1, deadline - time.time()), stop_event)
            return {"port": CDP_PORT, "restarted": True}
        _pause(stop_event, 0.25)
    raise GrokbotError("Grok Bot started but debug port %s never opened" % CDP_PORT)


def _validate_loopback_ws(url):
    return cdp_base.validate_loopback_ws(url, error_cls=GrokbotError)


class _WS(cdp_base._WS):
    error_cls = GrokbotError
    stopped_cls = Stopped


class CDP(cdp_base.CDP):
    """Every call raises Stopped as soon as the stop_event is set."""

    error_cls = GrokbotError
    stopped_cls = Stopped
    ws_cls = _WS

    def __init__(self, ws, stop_event=None, session_id=None):
        super().__init__(ws, session_id=session_id, stop_event=stop_event)


PAGE_CTX = r"""
  const start = document.querySelector(".sand-agent-item[data-agent-id]");
  const fiberKey = start && Object.keys(start).find((k) => k.startsWith("__reactFiber"));
  let ctx = null;
  for (let f = fiberKey ? start[fiberKey] : null; f; f = f.return) {
    const v = f.memoizedProps && f.memoizedProps.value;
    if (v && v.transcript && v.sendJournal && v.roster) { ctx = v; break; }
  }
  if (!ctx) throw new Error("Couldn't reach Grok Bot stores. Is the app signed in?");
  const roster = ctx.roster, transcript = ctx.transcript, journal = ctx.sendJournal;
  const rows = () => roster.snapshots.get().agents.rows.filter((r) => !r.isGroup);
  const rowOf = (id) => roster.snapshots.get().agentsById.get(id);
  const busy = (r) => !!(r && (r.isRunning || r.isRunningTurn || r.isComposingMessage));
  const snap = (id) => transcript.snapshotsFor(id).get();
  const isUser = (e) => (e.kind === "message" && e.role === "user") || e.kind === "user-attachment";
  const textOf = (e) => {
    const m = e.message;
    if (e.kind === "message") return e.content || "";
    if (e.kind === "send-message" && m && m.type === "text") return m.content || "";
    if (e.kind === "send-message" && m && m.type === "widget" && m.widget) return m.widget.prompt || "";
    return "";
  };
  const open = async (id) => {
    const release = transcript.observeEntries(id, () => {});
    try {
      if (snap(id).loadState !== "ready") transcript.load(id);
      for (const t0 = Date.now(); snap(id).loadState !== "ready"; await new Promise((r) => setTimeout(r, 150))) {
        if (snap(id).failure) throw new Error("Couldn't load conversation");
        if (Date.now() - t0 > 20000) throw new Error("Timed out loading conversation");
      }
    } catch (e) { release(); throw e; }
    return release;
  };
"""


def connect(stop_event=None, timeout=None):
    deadline = time.time() + (CONNECT_SEC if timeout is None else timeout)
    targets = list_targets()
    if targets is None:
        raise GrokbotError("Grok Bot isn't reachable on debug port %s" % CDP_PORT)
    pages = cdp_base.select_targets(
        targets,
        predicate=lambda t: isinstance(t.get("url"), str)
        and ("app.asar" in t.get("url") or "/renderer/index.html" in t.get("url")),
        require_ws=False,
    )
    ranked = [
        t
        for t in pages
        if "/renderer/index.html" in t.get("url", "") and "element-pick-overlay" not in t.get("url", "")
    ] + [t for t in pages if "/renderer/index.html" not in t.get("url", "")]
    best_score = -1
    best_cdp = None
    for cand in ranked[:6]:
        ws_url = cand.get("webSocketDebuggerUrl")
        left = deadline - time.time()
        if not isinstance(ws_url, str) or left <= 0:
            continue
        cdp = None
        try:
            cdp = CDP(_WS(ws_url, timeout=min(8, left), stop_event=stop_event), stop_event)
            score_raw = cdp.eval(
                'JSON.stringify({s:document.querySelectorAll(".sand-agent-item[data-agent-id]").length,b:document.querySelectorAll("button").length})',
                timeout=4,
            )
            sig = json.loads(score_raw or "{}")
            score = int(sig.get("s") or 0) * 1000 + int(sig.get("b") or 0)
            if score > best_score:
                if best_cdp is not None:
                    best_cdp.close()
                best_score = score
                best_cdp = cdp
                cdp = None
                if score >= 1000:
                    break
        except Stopped:
            if best_cdp is not None:
                best_cdp.close()
            raise
        except Exception:
            pass
        finally:
            if cdp is not None:
                cdp.close()
    if best_cdp is None:
        raise GrokbotError("Debug port is open, but no Grok Bot window was found")
    return best_cdp


def wait_ready(timeout=30, stop_event=None):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        cdp = None
        try:
            cdp = connect(stop_event)
            ready = cdp.eval('document.querySelector(".sand-agent-item[data-agent-id]") !== null', timeout=4)
            if ready:
                return True
        except Stopped:
            raise
        except Exception as exc:
            last = exc
        finally:
            if cdp is not None:
                cdp.close()
        _pause(stop_event, 0.25)
    if last:
        raise GrokbotError(str(last))
    raise GrokbotError("Grok Bot main window not ready")


def list_bots(stop_event=None):
    launch(stop_event=stop_event)
    cdp = connect(stop_event)
    try:
        bots = cdp.eval(
            "(() => { %s; return rows().map((r) => ({id:r.id,name:r.name,running:busy(r),needsInput:r.awaitingUserResponse!=null})); })()"
            % PAGE_CTX
        )
        if not isinstance(bots, list) or not bots:
            raise GrokbotError("No Bots found")
        return bots
    finally:
        cdp.close()


def pick_bot(bots, query=None):
    if not bots:
        raise GrokbotError("No Bots found")
    if not query:
        for bot in bots:
            if bot.get("name") == "Grok Bot":
                return bot
        return bots[0]
    q = str(query).strip()
    exact = [b for b in bots if b.get("id") == q or str(b.get("name") or "").lower() == q.lower()]
    if len(exact) == 1:
        return exact[0]
    partial = [b for b in bots if str(b.get("name") or "").lower().startswith(q.lower())]
    if len(exact) == 0 and len(partial) == 1:
        return partial[0]
    names = ", ".join(str(b.get("name") or "") for b in bots)
    raise GrokbotError("No unique Bot named %s. Bots: %s" % (q, names))


def send_prompt(bot_id, prompt, stop_event=None):
    """Returns the key of the prompt. After an error or a stop nothing is sent."""
    cdp = connect(stop_event)
    token = uuid.uuid4().hex
    try:
        expr = """(async () => {
          %s
          const id = %s;
          const prompt = %s;
          const send = (window.__paihuoSend = { token: %s, off: false, sent: false });
          const release = await open(id);
          try {
            await Promise.resolve(window.desktop?.main?.signalBoxIntent?.({ agentId: id, intent: "composer_focus" })).catch(() => {});
            if (send.off) return "";
            send.sent = true;
            let nonce = null;
            await journal.sendPrompt({ agentId: id, prompt, attachments: [], onNonceAssigned: (n) => { nonce = n.nonce; } });
            for (let n = 0; n < 50; n++) {
              const entry = snap(id).entries.find((e) => e.clientNonce === nonce);
              if (entry) return entry.clientNonce || entry.id;
              await new Promise((r) => setTimeout(r, 100));
            }
            return nonce;
          } finally { release(); }
        })()""" % (
            PAGE_CTX,
            json.dumps(bot_id),
            json.dumps(prompt),
            json.dumps(token),
        )
        try:
            key = cdp.eval(expr, timeout=30)
            if not key:
                raise GrokbotError("sendPrompt returned no key")
            return key
        except Exception:
            cdp.stop_event = None
            if _call_off(cdp, token):
                _stop_bot(bot_id)
            raise
    finally:
        cdp.close()


def _call_off(cdp, token):
    """Keep a script that still loads from sending. True if it may have sent."""
    try:
        return cdp.eval(
            "(() => { const s = window.__paihuoSend; if (!s || s.token !== %s) return false; "
            "s.off = true; return s.sent; })()" % json.dumps(token),
            timeout=STOP_TRY_SEC,
        )
    except Exception:
        return True


def poll_turn(bot_id, key, stop_event=None):
    cdp = connect(stop_event)
    try:
        expr = """(async () => {
          %s
          const id = %s;
          const key = %s;
          const release = await open(id);
          try {
            const row = rowOf(id);
            const all = snap(id).entries;
            const i = all.findIndex((e) => e.id === key || (e.clientNonce != null && e.clientNonce === key));
            const after = (i >= 0 ? all.slice(i + 1) : []).filter((e) => !isUser(e) && e.kind !== "tool-call");
            return {
              busy: busy(row),
              needsInput: !!(row && row.awaitingUserResponse != null),
              found: i >= 0,
              replies: after.map((e) => ({ key: e.id, streaming: !!e.isStreaming, text: textOf(e).trim() })),
            };
          } finally { release(); }
        })()""" % (
            PAGE_CTX,
            json.dumps(bot_id),
            json.dumps(key),
        )
        state = cdp.eval(expr, timeout=20)
        if not isinstance(state, dict):
            raise GrokbotError("poll returned unexpected payload")
        return state
    finally:
        cdp.close()


def _poll(bot_id, key, stop_event):
    """poll_turn(), but the window may reload: only errors in a row are the end."""
    return cdp_base.poll_with_retry(
        lambda: poll_turn(bot_id, key, stop_event),
        tries=POLL_TRIES,
        delay=POLL_SEC,
        stop_event=stop_event,
        stopped_cls=Stopped,
    )


def interrupt(bot_id, timeout=15):
    """Ask the bot to stop. False if it is not busy."""
    cdp = connect(timeout=timeout)
    try:
        expr = """(async () => {
          %s
          const id = %s;
          const row = rowOf(id);
          if (!busy(row)) return false;
          const sessions = (row && row.runningSessionIds) || [];
          if (!sessions.length) await roster.interruptAgentRun({ agentId: id });
          else await Promise.allSettled(sessions.map((s) => roster.interruptAgentRun({ agentId: id, sessionId: s })));
          return true;
        })()""" % (
            PAGE_CTX,
            json.dumps(bot_id),
        )
        return bool(cdp.eval(expr, timeout=timeout))
    finally:
        cdp.close()


def _stop_bot(bot_id):
    """Interrupt the bot until it is quiet, for a few seconds at most.

    It takes a moment until a bot that has just got a prompt shows as busy.
    """
    deadline = time.time() + STOP_TRY_SEC
    asked, quiet = False, 0
    while quiet < (2 if asked else 7) and time.time() < deadline:
        try:
            busy = interrupt(bot_id, timeout=max(0.1, deadline - time.time()))
        except Exception:
            busy = False
        asked = asked or busy
        quiet = 0 if busy else quiet + 1
        time.sleep(STOP_AGAIN_SEC)


extract_result = cdp_base.extract_result


def run_turn(
    prompt,
    bot_query=None,
    timeout=None,
    settle=None,
    on_started=None,
    stop_event=None,
):
    timeout = TURN_HARD_SEC if timeout is None else timeout
    settle = SETTLE_SEC if settle is None else settle
    bot = {}
    key = ""
    last_texts = []

    def outcome(status):
        text = "\n\n".join(last_texts)
        return {
            "status": status,
            "bot": bot.get("name") or "",
            "bot_id": bot.get("id") or "",
            "key": key,
            "text": text,
            "result": extract_result(text),
        }

    try:
        _pause(stop_event)
        bot = pick_bot(list_bots(stop_event), bot_query)
        if on_started is not None:
            on_started({"bot": bot.get("name") or "", "bot_id": bot.get("id") or ""})
        key = send_prompt(bot["id"], prompt, stop_event)
        t0 = last_found = time.time()
        last_busy = 0.0
        while True:
            state = _poll(bot["id"], key, stop_event)
            replies = [
                m
                for m in (state.get("replies") or [])
                if isinstance(m, dict) and (m.get("text") or "").strip()
            ]
            last_texts = [m.get("text") or "" for m in replies]
            if state.get("needsInput"):
                return outcome("needs_input")
            streaming = any(m.get("streaming") for m in replies)
            if state.get("busy") or streaming:
                last_busy = time.time()
            elif last_texts:
                if last_busy == 0:
                    last_busy = time.time()
                elif (time.time() - last_busy) >= settle:
                    return outcome("done")
            if state.get("found") or state.get("busy"):
                last_found = time.time()
            elif time.time() - last_found >= SEND_CHECK_SEC:
                raise GrokbotError(
                    "the prompt did not show up in the chat with %s" % bot.get("name")
                )
            if time.time() - t0 >= timeout:
                _stop_bot(bot["id"])
                return outcome("timeout")
            _pause(stop_event, POLL_SEC)
    except Stopped:
        if key:
            _stop_bot(bot["id"])
        return outcome("stopped")
    except Exception:
        if key:
            _stop_bot(bot["id"])
        raise
