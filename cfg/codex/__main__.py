import json
import re
import sys
from pathlib import Path

from cfg.theme.render import CODEX_THEME
from libdotfiles.util import HOME_DIR, create_dir, run

CODEX_DIR = HOME_DIR / ".codex"
THEMES_DIR = CODEX_DIR / "themes"
CONFIG_PATH = CODEX_DIR / "config.toml"


def point_at_our_theme() -> None:
    """Name our theme once; theme(1) rewrites what the name refers to.

    codex writes config.toml itself, so edit the one line rather than own the
    file.
    """
    line = f'theme = "{CODEX_THEME}"'
    text = CONFIG_PATH.read_text() if CONFIG_PATH.exists() else ""
    section = re.search(r"^\[tui\][ \t]*\n((?:(?!\[).*\n?)*)", text, re.M)
    if section is None:
        text = (
            text.rstrip("\n") + ("\n\n" if text else "") + f"[tui]\n{line}\n"
        )
    else:
        body = section[1]
        if re.search(r"^theme\s*=", body, re.M):
            body = re.sub(r"^theme\s*=.*$", line, body, count=1, flags=re.M)
        else:
            body = f"{line}\n{body}"
        text = text[: section.start(1)] + body + text[section.end(1) :]
    CONFIG_PATH.write_text(text)


# PreToolUse hooks every codex home gets; the scripts live in ~/.claude/hooks
GLOBAL_HOOKS = {
    "Bash": [
        # agents' files on the desktop stay in agents-temp/agents-cold
        f"python3 {HOME_DIR / '.claude' / 'hooks' / 'desktop_paths.py'}",
    ],
}


def wire_global_hooks(path: Path) -> None:
    """Add our hooks to one hooks.json, leaving whatever else it holds alone."""
    settings = json.loads(path.read_text()) if path.exists() else {}
    before = json.dumps(settings)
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
                        {"type": "command", "command": c, "timeout": 10}
                        for c in missing
                    ],
                }
            )
    if json.dumps(settings) != before:
        path.write_text(json.dumps(settings, indent=2) + "\n")


# the directory has to exist before theme(1) runs, or it skips us
create_dir(THEMES_DIR)
point_at_our_theme()
# the main home and each account's own CODEX_HOME
for hooks_path in [CODEX_DIR / "hooks.json"] + sorted(
    (CODEX_DIR / "accounts").glob("*/hooks.json")
):
    wire_global_hooks(hooks_path)
run([sys.executable, "-m", "cfg.theme"], check=True)
