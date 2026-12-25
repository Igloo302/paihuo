"""python3 tests/conformance/lifecycle ... runs command.py."""

import os
import signal
import sys

sys.path[0] = os.path.abspath(os.path.join(__file__, "..", "..", ".."))

from conformance.lifecycle.command import main  # noqa: E402
from conformance.lifecycle.router import leave  # noqa: E402

SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


def end(signum, _frame):
    """The servers do not hear Ctrl-C or the end of the terminal. So the first signal
    ends them, and the folders are removed; more of them must not break that off."""
    for each in SIGNALS:
        signal.signal(each, signal.SIG_IGN)
    leave()
    try:
        os.write(2, b"\nending the servers and removing their folders\n")
    except OSError:
        pass  # The terminal is gone.
    sys.exit(128 + signum)


for name in SIGNALS:
    if signal.getsignal(name) != signal.SIG_IGN:  # As nohup does with SIGHUP.
        signal.signal(name, end)
sys.exit(main())
