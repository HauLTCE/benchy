"""Allow running benchy via `python -m benchy`."""

from __future__ import annotations

import sys

from benchy.cli import main

if __name__ == "__main__":
    sys.exit(main())
