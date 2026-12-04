"""Deny git commands that skip the commit hooks with --no-verify.

Covers git commit (also its -n), git merge, git cherry-pick and
git rebase --continue. A commit whose message starts with fixup!,
squash! or amend! may skip them, and so may a command that git rebase
--exec runs, since this hook never sees it.
"""

import json
import os
import shlex
import sys

SEPARATORS = {"|", "||", "&", "&&", ";", ";;", "(", ")", "\n"}
# prefixes that run the next word as the command
WRAPPERS = {"sudo", "env", "nice", "ionice", "timeout", "command", "exec"}
# git options before the subcommand that take the next word as a value
GIT_VALUE_OPTIONS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace"}
# git commit short options that take a value, attached or in the next word
COMMIT_VALUE_SHORT = set("mFCct")
# git commit short options whose value can only be attached, like -uno
COMMIT_OPTIONAL_SHORT = set("uS")
COMMIT_VALUE_LONG = {
    "--message",
    "--file",
    "--reuse-message",
    "--reedit-message",
    "--fixup",
    "--squash",
    "--template",
    "--author",
    "--date",
    "--cleanup",
    "--trailer",
    "--pathspec-from-file",
}
AUTOSQUASH_PREFIXES = ("fixup!", "squash!", "amend!")
REASON = (
    "{command} --no-verify skips the pre-commit and commit-msg hooks. "
    "Run it without the flag and fix what the hooks report instead."
)


def split_commands(command: str) -> list[list[str]]:
    lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|()")
    lexer.whitespace_split = True
    commands: list[list[str]] = [[]]
    try:
        for token in lexer:
            if token in SEPARATORS:
                commands.append([])
            else:
                commands[-1].append(token)
    except ValueError:
        pass  # unbalanced quotes; judge what was read so far
    return [words for words in commands if words]


def strip_wrappers(words: list[str]) -> list[str]:
    while words:
        name = os.path.basename(words[0])
        if name in WRAPPERS:
            words = words[1:]
            while words and (
                words[0].startswith("-")
                or "=" in words[0]
                or words[0].replace(".", "").isdigit()
            ):
                words = words[1:]
        elif "=" in name and not name.startswith("-"):
            words = words[1:]  # VAR=value prefix
        else:
            break
    return words


def git_subcommand(words: list[str]) -> tuple[str, list[str]] | None:
    if not words or os.path.basename(words[0]) != "git":
        return None
    index = 1
    while index < len(words) and words[index].startswith("-"):
        index += 2 if words[index] in GIT_VALUE_OPTIONS else 1
    if index >= len(words):
        return None
    return words[index], words[index + 1 :]


def message_text(value: str) -> str:
    """The message itself, also when it comes from $(cat <<'EOF' ...)."""
    if value.startswith("$(") and "\n" in value:
        value = value.split("\n", 1)[1]
    return value.lstrip()


def commit_skips(args: list[str]) -> tuple[bool, bool]:
    """Whether a commit skips the hooks, and whether it is a fixup."""
    skips = fixup = False
    index = 0
    while index < len(args):
        arg = args[index]
        index += 1
        if arg == "--":
            break
        if arg.startswith("--"):
            name, has_value, value = arg.partition("=")
            if name == "--no-verify":
                skips = True
            if name in COMMIT_VALUE_LONG and not has_value:
                value = args[index] if index < len(args) else ""
                index += 1
            if name in ("--fixup", "--squash"):
                fixup = True
            elif name == "--message" and message_text(value).startswith(
                AUTOSQUASH_PREFIXES
            ):
                fixup = True
            continue
        if not arg.startswith("-") or arg == "-":
            continue
        for position, letter in enumerate(arg[1:], 1):
            if letter == "n":
                skips = True
            if letter in COMMIT_OPTIONAL_SHORT:
                break
            if letter in COMMIT_VALUE_SHORT:
                value = arg[position + 1 :]
                if not value:
                    value = args[index] if index < len(args) else ""
                    index += 1
                if letter == "m" and message_text(value).startswith(
                    AUTOSQUASH_PREFIXES
                ):
                    fixup = True
                break
    return skips, fixup


def check(words: list[str]) -> str | None:
    found = git_subcommand(strip_wrappers(words))
    if not found:
        return None
    subcommand, args = found
    options = args[: args.index("--")] if "--" in args else args
    if subcommand == "commit":
        skips, fixup = commit_skips(args)
        if skips and not fixup:
            return REASON.format(command="git commit")
    elif subcommand in ("merge", "cherry-pick"):
        if "--no-verify" in options:
            return REASON.format(command=f"git {subcommand}")
    elif subcommand == "rebase":
        if "--continue" in options and "--no-verify" in options:
            return REASON.format(command="git rebase --continue")
    return None


def main() -> None:
    payload = json.load(sys.stdin)
    command = payload.get("tool_input", {}).get("command", "")
    for words in split_commands(command):
        reason = check(words)
        if reason:
            json.dump(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "PreToolUse",
                        "permissionDecision": "deny",
                        "permissionDecisionReason": f"no-verify: {reason}",
                    }
                },
                sys.stdout,
            )
            return


if __name__ == "__main__":
    main()
