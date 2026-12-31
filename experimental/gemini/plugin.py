"""gemini:web for paihuo: ties gemini_web.py to the protocol.

The folder that paihuo gives a session has the downloaded pictures and, in
conversation.json, the tab and the address of the conversation, whether the tab is one
that the plugin has opened, and whether there is no answer in the conversation yet.
"""

import json
import os
import re
import sys
import uuid

import gemini_web
from acp_loop import NO_LIMIT, serve


def remember(told, conversation):
    path = os.path.join(told["files"], "conversation.json")
    with open(path + ".new", "w", encoding="utf-8") as fh:
        json.dump(conversation, fh)
    os.replace(path + ".new", path)


def recall(told):
    with open(os.path.join(told["files"], "conversation.json"), encoding="utf-8") as fh:
        return json.load(fh)


def begin(told):
    if gemini_web.missing():
        raise RuntimeError(gemini_web.missing())
    remember(told, {})
    return "gemini-" + str(uuid.uuid4())


def turn(prompt, stop, _session, told):
    known = recall(told)

    def note(info):
        try:
            remember(told, dict(known, **info))
        except OSError as exc:
            if "url" not in info:  # Nothing is sent yet, so the turn can still fail.
                raise
            sys.stderr.write("gemini: %s\n" % exc)  # The answer is worth more.

    def revert():
        try:
            remember(told, known)
        except OSError as exc:
            sys.stderr.write("gemini: %s\n" % exc)

    done = gemini_web.run_turn(
        prompt,
        target_id=known.get("target_id"),
        tab_url=known.get("url"),
        timeout=NO_LIMIT,
        on_started=note,
        on_unsent=revert,
        stop_event=stop,
        image_dir=told["files"],
        model=told.get("model"),
        effort=told.get("effort"),
        effort_named="effort" in told["named"],
        opened=known.get("opened", False),
        empty=known.get("empty", False),
    )
    if done["url"]:
        note({key: done[key] for key in ("target_id", "url", "opened", "empty")})
    # Of a picture that was not fetched, the page may have the whole data here.
    text = re.sub(r"!\[generated\]\(data:[^)]*\)", "[image]", done["text"])
    if done["files"] and done["result"] != gemini_web.extract_result(text):
        text += "\nRESULT: " + done["result"]  # For who reads only that.
    return dict(done, text=text)


def leave(told):
    """The conversation is at its address, so nobody needs the tab until a /send."""
    try:
        known = recall(told)
    except (OSError, ValueError):
        known = None
    if (
        isinstance(known, dict)
        and known.get("opened")
        and isinstance(known.get("target_id"), str)
        and known["target_id"]
        and isinstance(known.get("url"), str)
        and gemini_web._conversation(known["url"])
    ):
        gemini_web.close_tab(known["target_id"], known["url"])
    gemini_web.close_chrome()


if __name__ == "__main__":
    serve(begin, turn, resume=lambda _session, told: recall(told), leave=leave)
