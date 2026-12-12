import json
import sys

from cfg.theme.render import CLAUDE_THEME
from libdotfiles.util import (
    HOME_DIR,
    PKG_DIR,
    REPO_ROOT_DIR,
    create_dir,
    create_symlinks,
    run,
)

CLAUDE_DIR = HOME_DIR / ".claude"
THEMES_DIR = CLAUDE_DIR / "themes"
SETTINGS_PATH = CLAUDE_DIR / "settings.json"
MODS_DIR = PKG_DIR / "mods"
OWN_SKILLS_DIR = PKG_DIR / "skills"
# plugins in skills/<name> load in every session
SKILLS_DIR = CLAUDE_DIR / "skills"
# hooks a project's settings wire in by path
HOOKS_DIR = CLAUDE_DIR / "hooks"
OWN_HOOKS_DIR = REPO_ROOT_DIR / "opt" / "claude-hooks"


def point_at_our_theme() -> None:
    """Name our theme once; theme(1) rewrites what the name refers to."""
    for stale in THEMES_DIR.glob("dash-*.json"):
        stale.unlink()
    if not SETTINGS_PATH.exists():
        return
    settings = json.loads(SETTINGS_PATH.read_text())
    if settings.get("theme") == CLAUDE_THEME:
        return
    settings["theme"] = CLAUDE_THEME
    SETTINGS_PATH.write_text(json.dumps(settings, indent=2) + "\n")


# PreToolUse hooks every session gets, wherever it runs
GLOBAL_HOOKS = {
    "Bash": [
        f"python3 {HOOKS_DIR / 'no_claude_attribution.py'}",
        # agents' files on the desktop stay in agents-temp/agents-cold
        f"python3 {HOOKS_DIR / 'desktop_paths.py'}",
    ],
}
# no Co-Authored-By trailer, "Generated with Claude Code" or session link
NO_ATTRIBUTION = {"commit": "", "pr": "", "sessionUrl": False}


def wire_global_hooks() -> None:
    """Register our global hooks and turn Claude Code's own attribution off,
    leaving whatever else settings.json holds alone."""
    settings = (
        json.loads(SETTINGS_PATH.read_text()) if SETTINGS_PATH.exists() else {}
    )
    before = json.dumps(settings)
    settings["attribution"] = NO_ATTRIBUTION
    pre = settings.setdefault("hooks", {}).setdefault("PreToolUse", [])
    present = {
        hook.get("command") for entry in pre for hook in entry.get("hooks", [])
    }
    for matcher, commands in GLOBAL_HOOKS.items():
        missing = [c for c in commands if c not in present]
        if missing:
            pre.append(
                {
                    "matcher": matcher,
                    "hooks": [
                        {"type": "command", "command": c} for c in missing
                    ],
                }
            )
    if json.dumps(settings) != before:
        SETTINGS_PATH.write_text(json.dumps(settings, indent=2) + "\n")


# the directory has to exist before theme(1) runs, or it skips us
create_dir(THEMES_DIR)
point_at_our_theme()
run([sys.executable, "-m", "cfg.theme"], check=True)

create_symlinks(
    [
        (src_dir, SKILLS_DIR / src_dir.name)
        for parent in (MODS_DIR, OWN_SKILLS_DIR)
        if parent.exists()
        for src_dir in parent.iterdir()
    ]
)

create_dir(HOOKS_DIR)
create_symlinks(
    [(path, HOOKS_DIR / path.name) for path in OWN_HOOKS_DIR.glob("*.py")]
)
wire_global_hooks()
