#!/usr/bin/env python3
"""CLI entrypoint for searching available KINTO Share cars across multiple locations."""

import sys

from kinto_share.cli import main

if __name__ == "__main__":
    sys.exit(main())
