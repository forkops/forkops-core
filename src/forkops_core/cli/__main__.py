"""Module runner for `python -m forkops_core.cli`."""

from __future__ import annotations

import sys

from forkops_core.cli.main import main

if __name__ == "__main__":
    sys.exit(main())
