import json

from libdotfiles.util import (
    HOME_DIR,
    REPO_ROOT_DIR,
    create_dir,
    create_symlink,
)

TRACK_DIR = REPO_ROOT_DIR / "opt" / "track"
# every harness gets the skill; it says where their hooks differ
SKILL_DIRS = [
    HOME_DIR / ".claude" / "skills",
    HOME_DIR / ".codex" / "skills",
    HOME_DIR / ".pi" / "agent" / "skills",
]
PI_MCP_PATH = HOME_DIR / ".pi" / "agent" / "mcp.json"


def add_pi_server() -> None:
    """Gives pi the track MCP server, leaving its other servers alone.

    Claude Code and Codex name their agent in the hooks' environment; pi
    has no hooks, so the server's own environment says who writes.
    """
    config = (
        json.loads(PI_MCP_PATH.read_text()) if PI_MCP_PATH.exists() else {}
    )
    server = {
        "command": str(TRACK_DIR / "bin" / "track-mcp"),
        "env": {"TRACK_AGENT": "pi"},
        "description": "The user's tracker: plans, tickets, handoffs",
    }
    servers = config.setdefault("mcpServers", {})
    if servers.get("track") == server:
        return
    servers["track"] = server
    create_dir(PI_MCP_PATH.parent)
    PI_MCP_PATH.write_text(json.dumps(config, indent=2) + "\n")


for skills_dir in SKILL_DIRS:
    create_dir(skills_dir)
    create_symlink(TRACK_DIR / "skill", skills_dir / "track")
create_dir(HOME_DIR / ".claude" / "hooks")
create_symlink(
    TRACK_DIR / "track-guard.py",
    HOME_DIR / ".claude" / "hooks" / "track-guard.py",
)
add_pi_server()
