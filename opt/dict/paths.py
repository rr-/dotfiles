"""Where dict keeps its downloaded dictionaries."""

import os
from pathlib import Path

CACHE_DIR = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
