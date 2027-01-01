"""python3 tests/conformance ... runs command.py."""

import os
import sys

sys.path[0] = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

from conformance.command import main  # noqa: E402

sys.exit(main())
