"""gemini:web for paihuo: ties gemini_web.py to the protocol.

The folder that paihuo gives a session has the downloaded pictures and, in
conversation.json, the tab and the address of the conversation.
"""

import json
import os
import re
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
    done = gemini_web.run_turn(
        prompt,
        target_id=known.get("target_id"),
        tab_url=known.get("url"),
        timeout=NO_LIMIT,
        on_started=lambda info: remember(told, dict(known, **info)),
        stop_event=stop,
        image_dir=told["files"],
    )
    found = {key: done[key] for key in ("target_id", "url") if done[key]}
    remember(told, dict(known, **found))
    # Of a picture that was not fetched, the page may have the whole data here.
    text = re.sub(r"!\[generated\]\(data:[^)]*\)", "[image]", done["text"])
    if done["files"] and done["result"] != gemini_web.extract_result(text):
        text += "\nRESULT: " + done["result"]  # For who reads only that.
    return dict(done, text=text)


if __name__ == "__main__":
    serve(begin, turn, resume=lambda _session, told: recall(told))
