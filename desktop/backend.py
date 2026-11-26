"""Frozen executable entry point for the local preview server and its ZIP worker."""

import sys
from pathlib import Path

from psd_shelf.render import prepare_zip
from psd_shelf.server import main

if __name__ == "__main__":
    if sys.argv[1:2] == ["--prepare-zip"]:
        source, output, status = map(Path, sys.argv[2:5])
        prepare_zip(source, output, status, tuple(map(int, sys.argv[5:])))
    else:
        main()
