"""doubao:desktop for paihuo: ties doubao_desktop.py to the protocol."""

import doubao_desktop
from acp_loop import NO_LIMIT, serve

ALLOW = 'To let it use this computer, set "permission": "work" for doubao in plugins.json'


def begin(_told):
    if doubao_desktop.missing():
        raise RuntimeError(doubao_desktop.missing())
    return "doubao"


def turn(prompt, stop, _session, told):
    """Tools in the cloud are always fine. This computer is only for "work"."""
    local_ok = told.get("permission") == "work"
    try:
        return doubao_desktop.run_turn(
            prompt, timeout=NO_LIMIT, stop_event=stop, local_ok=local_ok
        )
    except doubao_desktop.NotInCloud as exc:
        raise RuntimeError("%s. %s" % (exc, ALLOW)) from exc


if __name__ == "__main__":
    serve(begin, turn)
