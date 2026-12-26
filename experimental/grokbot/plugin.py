"""grokbot:desktop for paihuo: ties grokbot_desktop.py to the protocol."""

import grokbot_desktop
from acp_loop import NO_LIMIT, serve


def begin(told):
    """The id of the bot is the id of the session: its chat is the conversation."""
    grokbot_desktop.launch(timeout=25)  # paihuo waits 30 seconds for the answer.
    bots = grokbot_desktop.list_bots()
    return grokbot_desktop.pick_bot(bots, told.get("model"))["id"]


def turn(prompt, stop, bot_id, _told):
    done = grokbot_desktop.run_turn(prompt, bot_id, timeout=NO_LIMIT, stop_event=stop)
    if done["status"] == "needs_input" and done["result"] is None:
        done["text"] += "\nRESULT: FAIL needs_input"
    return done


if __name__ == "__main__":
    serve(begin, turn, resume=lambda _bot_id, _told: None)
