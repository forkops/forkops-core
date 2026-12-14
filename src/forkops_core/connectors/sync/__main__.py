"""Module entrypoint for `python -m forkops_core.connectors.sync` / `forkops-worker`."""

from __future__ import annotations

import sys

from forkops_core.connectors.sync.schedule import cli_main

if __name__ == "__main__":
    sys.exit(cli_main())
