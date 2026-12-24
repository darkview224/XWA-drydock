"""Refits X-Wing Alliance with mods, and gets it flying on Linux."""

import sys

__version__ = "0.1.0"

if not sys.platform.startswith("linux"):    # before the modules that other systems can't even load
    sys.exit("xwa-drydock is for Linux only. On Windows, use the installers of the mods themselves.")
