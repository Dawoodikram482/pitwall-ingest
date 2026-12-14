"""Run the command line: ``python -m pitwall_ingest`` (same as ``pitwall-ingest``)."""

import sys

from pitwall_ingest.cli import main

if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
