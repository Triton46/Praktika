#!/usr/bin/env python3
"""Entry point: python main.py --help / python main.py demo / python main.py api."""

import sys

from hotel_is.cli import main

if __name__ == "__main__":
    # Russian text must print correctly on Windows cp1251 consoles and in redirects.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    raise SystemExit(main())
