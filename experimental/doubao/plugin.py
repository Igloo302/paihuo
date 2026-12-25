"""doubao:desktop for paihuo: ties doubao_desktop.py to the protocol."""

import doubao_desktop
from acp_loop import NO_LIMIT, serve


def begin(_told):
    if doubao_desktop.missing():
        raise RuntimeError(doubao_desktop.missing())
    return "doubao"


def turn(prompt, stop, _session, _told):
    return doubao_desktop.run_turn(prompt, timeout=NO_LIMIT, stop_event=stop)


if __name__ == "__main__":
    serve(begin, turn)
