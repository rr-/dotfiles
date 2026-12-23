"""Links one private instructions file into every agent harness.

The file is personal, so it lives outside this public repository; without
it there is nothing to link.
"""

import logging

from libdotfiles.util import HOME_DIR, create_symlinks

SOURCE = HOME_DIR / ".config" / "agents" / "AGENTS.md"
TARGETS = [
    HOME_DIR / ".claude" / "CLAUDE.md",
    HOME_DIR / ".codex" / "AGENTS.md",
    HOME_DIR / ".pi" / "agent" / "AGENTS.md",
]

if SOURCE.exists():
    create_symlinks([(SOURCE, target) for target in TARGETS])
else:
    logging.getLogger(__name__).warning("%s is missing, skipping", SOURCE)
