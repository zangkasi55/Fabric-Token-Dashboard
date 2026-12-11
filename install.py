#!/usr/bin/env python3
"""Fabric AI token usage dashboard installer. Run: python install.py --help"""

import os
import sys

if sys.version_info < (3, 10):
    sys.stderr.write("Python 3.10 or later is required.\n")
    sys.exit(2)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from token_dashboard.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
