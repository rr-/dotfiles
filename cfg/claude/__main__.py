import json
import subprocess
import sys
from pathlib import Path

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
# skills only one project needs load only there, not in every session:
# this package's folder -> the project folders that get its skills
PROJECT_SKILLS = {
    PKG_DIR / "trx-skills": [HOME_DIR / "work" / "priv" / "TRX"],
    PKG_DIR / "oc-skills": [
        HOME_DIR / "oc",
        HOME_DIR / "oc" / "website",
        HOME_DIR / "work" / "priv" / "bubblesub2",
    ],
}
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


def hide_from_git(project: Path, paths: list[Path]) -> None:
    """Lists links in the repository's info/exclude unless git ignores them."""
    found = subprocess.run(
        ["git", "-C", str(project), "rev-parse", "--git-path", "info/exclude"],
        capture_output=True,
        text=True,
        check=False,
    )
    if found.returncode:
        return  # not a repository
    exclude = project / found.stdout.strip()
    lines = exclude.read_text().splitlines() if exclude.exists() else []
    for path in paths:
        ignored = subprocess.run(
            ["git", "-C", str(project), "check-ignore", "-q", str(path)],
            check=False,
        )
        entry = "/" + str(path.relative_to(project))
        if ignored.returncode and entry not in lines:
            lines.append(entry)
    exclude.parent.mkdir(parents=True, exist_ok=True)
    exclude.write_text("".join(line + "\n" for line in lines))


def link_project_skills() -> None:
    for source, projects in PROJECT_SKILLS.items():
        for project in projects:
            if not project.is_dir():
                continue
            skills_dir = project / ".claude" / "skills"
            links = [
                (skill, skills_dir / skill.name) for skill in source.iterdir()
            ]
            create_dir(skills_dir)
            create_symlinks(links)
            hide_from_git(project, [target for _, target in links])


def drop_stale_skill_links() -> None:
    """Removes global skill links whose folder left this package."""
    for link in SKILLS_DIR.iterdir():
        if (
            link.is_symlink()
            and not link.exists()
            and link.readlink().is_relative_to(PKG_DIR)
        ):
            link.unlink()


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
drop_stale_skill_links()
link_project_skills()

create_dir(HOOKS_DIR)
create_symlinks(
    [(path, HOOKS_DIR / path.name) for path in OWN_HOOKS_DIR.glob("*.py")]
)
wire_global_hooks()
