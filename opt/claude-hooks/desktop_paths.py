"""Keep agents' files on the desktop inside the agents folders.

The desktop (ssh host `desktop`, 192.168.0.252, Windows with an Ubuntu WSL)
runs heavy jobs for agents. Whatever they leave there goes in one of:

    C:/Users/laura/agents-temp   /home/dash/agents-temp   swept after 3 days
    C:/Users/laura/agents-cold   /home/dash/agents-cold   kept (imagegen, models)

This PreToolUse hook reads Bash commands that reach the desktop -- ssh with a
remote command or a script on stdin (a `<` file or a heredoc), scp and rsync
-- and denies the command when it writes anywhere else. A write to
agents-cold (long-term storage) asks the user first; Codex, which has no
ask, is denied and told to ask in chat. Writes are what it can
see in the text: redirections, mkdir/New-Item, copy and move destinations,
download outputs, git clone, archive extraction, Out-File and friends, and the
same inside .ps1/.sh/.bat/.cmd scripts copied over. A relative target counts
from the directory the remote command is in: the Windows home unless it cd's
somewhere first. Targets it cannot resolve (variables it does not know) pass.

Works for Claude Code and Codex: both send {tool_name, tool_input.command, cwd}
and read the same deny answer.
"""

from __future__ import annotations

import json
import ntpath
import os
import posixpath
import re
import shlex
import sys
from pathlib import Path

HOSTS = {"desktop", "192.168.0.252"}

WIN_HOME = "c:\\users\\laura"
WSL_HOME = "/home/dash"
# scratch: written freely, swept after 3 days
WIN_TEMP = [WIN_HOME + "\\agents-temp"]
WSL_TEMP = [WSL_HOME + "/agents-temp"]
# long-term storage: every write asks the user first
WIN_COLD = [
    WIN_HOME + "\\agents-cold",
    # the imagegen install predates the rule; stays until it is moved
    "c:\\imagegen",
]
WSL_COLD = [WSL_HOME + "/agents-cold"]
SINKS = {"nul", "$null", "/dev/null", "/dev/stdout", "/dev/stderr", "con"}

SCRIPT_SUFFIXES = {".ps1", ".sh", ".bat", ".cmd", ".bash"}

REASON = (
    "This command writes to the desktop outside the agents folders: {targets}. "
    "On the desktop, agents keep their scratch under "
    "C:/Users/laura/agents-temp/<job>/ (Windows) or /home/dash/agents-temp/<job>/ "
    "(WSL); a sweep deletes anything there untouched for 3 days. Work that "
    "must outlive the sweep goes under agents-cold/, and only with the user's "
    "approval. Relative paths count from the Windows home, so cd into your job "
    "folder first (cd /d C:\\Users\\laura\\agents-temp\\<job>, or wsl --cd "
    "/home/dash/agents-temp/<job>)."
)
ASK_REASON = (
    "This command writes to the desktop's long-term storage: {targets}. "
    "agents-cold is kept forever, so each write there needs the user's "
    "approval; scratch belongs in agents-temp/<job>/ instead."
)
CODEX_ASK = " Ask the user in chat first and run it only after a clear yes."

# --- paths -----------------------------------------------------------------

DRIVE = re.compile(r"^/?([a-zA-Z]):[\\/]?(.*)$")
WSL_UNC = re.compile(r"^[\\/]{2}wsl(?:\$|\.localhost)[\\/][^\\/]+(.*)$", re.I)
MNT = re.compile(r"^/mnt/([a-z])(?:/(.*))?$", re.I)
WIN_VARS = re.compile(
    r"%userprofile%|\$env:userprofile|\$home|%homepath%|\$env:homepath", re.I
)
SH_VARS = re.compile(r"\$\{?HOME\}?")
UNKNOWN_VAR = re.compile(r"[$%]")


class Where:
    """The side a remote command runs on and its current directory."""

    def __init__(self, wsl: bool = False, cwd: str | None = WIN_HOME) -> None:
        self.wsl = wsl
        self.cwd = cwd  # None: unknown

    def copy(self) -> "Where":
        return Where(self.wsl, self.cwd)


def resolve(word: str, where: Where) -> tuple[str, str] | None:
    """('win' | 'wsl', normalized absolute path), or None if unknowable."""
    word = word.strip().strip("\"'")
    if not word:
        return None
    if word.lower() in SINKS:
        return ("sink", word)
    if where.wsl:
        word = SH_VARS.sub(WSL_HOME, word)
        if word == "~" or word.startswith("~/"):
            word = WSL_HOME + word[1:]
    else:
        word = WIN_VARS.sub(lambda _: WIN_HOME, word)
        if word == "~" or word[:2] in ("~/", "~\\"):
            word = WIN_HOME + word[1:]
    if UNKNOWN_VAR.search(word):
        return None
    unc = WSL_UNC.match(word)
    if unc:
        return ("wsl", posixpath.normpath("/" + unc[1].replace("\\", "/")))
    drive = DRIVE.match(word)
    if drive:
        rest = drive[2].replace("/", "\\")
        return ("win", ntpath.normpath(f"{drive[1]}:\\{rest}").lower())
    if word.startswith("/") and where.wsl:
        return wsl_path(posixpath.normpath(word))
    if word.startswith(("/", "\\")):
        # a rooted path on Windows: the current drive
        return ("win", ntpath.normpath("c:" + word.replace("/", "\\")).lower())
    if where.cwd is None:
        return None
    if where.wsl:
        return wsl_path(posixpath.normpath(posixpath.join(where.cwd, word)))
    return (
        "win",
        ntpath.normpath(
            ntpath.join(where.cwd, word.replace("/", "\\"))
        ).lower(),
    )


def wsl_path(path: str) -> tuple[str, str]:
    mnt = MNT.match(path)
    if mnt:
        rest = (mnt[2] or "").replace("/", "\\")
        return ("win", ntpath.normpath(f"{mnt[1]}:\\{rest}").lower())
    return ("wsl", path)


def under(path: str, roots: list[str], sep: str) -> bool:
    return any(path == r or path.startswith(r + sep) for r in roots)


def verdict(resolved: tuple[str, str]) -> str:
    """'ok', 'ask' (long-term storage) or 'deny' for one write target."""
    side, path = resolved
    if side == "sink" or path in SINKS:
        return "ok"
    if side == "win":
        temp, cold, sep = WIN_TEMP, WIN_COLD, "\\"
    else:
        temp, cold, sep = WSL_TEMP, WSL_COLD, "/"
    if under(path, temp, sep):
        return "ok"
    return "ask" if under(path, cold, sep) else "deny"


# --- remote command text ---------------------------------------------------

TOKEN = re.compile(
    r'"(?:[^"\\`]|[\\`].)*"?'  # double quoted; \ and ` escape inside
    r"|'[^']*'?"
    r"|&&|\|\||>>|[;&|<>()\n]"
    r"|(?:[^\s;&|<>()\"']|\"(?:[^\"\\`]|[\\`].)*\"|'[^']*')+",
    re.S,
)


def unquote(token: str) -> str:
    if len(token) >= 2 and token[0] == token[-1] and token[0] in "\"'":
        return token[1:-1].replace('\\"', '"')
    return token.replace('"', "").replace("'", "")


def tokenize(text: str) -> list[str]:
    """Shell-ish words that keep backslashes (Windows paths) and quoting;
    `;`, `&&`, `|`, `&`, newlines, redirections and parens come out alone."""
    return [t for t in TOKEN.findall(text) if t.strip(" \t\r") or t == "\n"]


def name(token: str) -> str:
    base = re.split(r"[\\/]", token)[-1].lower()
    return base[:-4] if base.endswith(".exe") else base


WRAPPERS = {
    "sh",
    "bash",
    "zsh",
    "dash",
    "powershell",
    "pwsh",
    "cmd",
    "sudo",
    "env",
    "nohup",
    "nice",
    "timeout",
    "time",
    "call",
    "exec",
    "start",
    "start-process",
    "-",
}
WRAPPER_ARG_OPTS = {
    "-executionpolicy",
    "-ep",
    "-windowstyle",
    "-n",
    "-u",
    "-workingdirectory",
    "/d",
}
WSL_ARG_OPTS = {"-d", "--distribution", "-u", "--user", "--cd", "--shell-type"}

DEST_LAST = {
    "cp",
    "copy",
    "xcopy",
    "mv",
    "move",
    "copy-item",
    "cpi",
    "move-item",
    "mi",
    "install",
    "rsync",
    "ren",
    "rename",
    "mklink",
    "ln",
}
ALL_ARGS = {"mkdir", "md", "new-item", "ni", "touch", "tee", "tee-object"}
PATH_OPTS = {
    "-destination",
    "-destinationpath",
    "-path",
    "-filepath",
    "-literalpath",
    "-outfile",
    "-o",
    "--output",
    "-od",
    "--output-dir",
    "--directory-prefix",
    "-p",
    "-d",
    "-c",
    "--directory",
    "-outputdirectory",
    "--target-directory",
    "-t",
}
FIRST_ARG = {
    "out-file",
    "set-content",
    "sc",
    "add-content",
    "ac",
    "export-csv",
    "export-clixml",
}
DOWNLOADERS = {
    "curl",
    "wget",
    "invoke-webrequest",
    "iwr",
    "invoke-restmethod",
    "irm",
    "start-bitstransfer",
}
EXTRACTORS = {"tar", "unzip", "expand-archive", "7z", "7za", "bsdtar"}


def segment_targets(
    raw: list[str], where: Where, nested: list[str]
) -> list[str]:
    """Words a single command writes to; updates `where` for cd and wsl.
    Command strings handed to sh -c, powershell -Command and the like go
    into `nested` to be read as commands of their own."""
    tokens = [unquote(t) for t in raw]
    while tokens:
        if len(tokens) == 1 and re.search(r"\s", tokens[0]):
            # a whole command in one quoted word: sh -c "cd x && touch y"
            nested.append(tokens[0])
            return []
        head = name(tokens[0])
        if head == "wsl":
            where.wsl = True
            if where.cwd is not None and not where.cwd.startswith("/"):
                drive = where.cwd[0]
                rest = where.cwd[3:].replace("\\", "/")
                where.cwd = f"/mnt/{drive}/{rest}".rstrip("/")
            tokens = tokens[1:]
            while tokens and tokens[0].startswith("-") or tokens[:1] == ["~"]:
                opt = tokens[0].lower()
                if opt == "~":
                    where.cwd = WSL_HOME
                elif opt in WSL_ARG_OPTS and len(tokens) > 1:
                    if opt == "--cd":
                        cwd = resolve(tokens[1], Where(True, where.cwd))
                        where.cwd = (
                            cwd[1]
                            if cwd and cwd[0] == "wsl"
                            else (
                                None
                                if cwd is None
                                else "/mnt/"
                                + cwd[1][0]
                                + "/"
                                + cwd[1][3:].replace("\\", "/")
                            )
                        )
                    tokens = tokens[1:]
                tokens = tokens[1:]
            continue
        if head in WRAPPERS:
            tokens = tokens[1:]
            while (
                tokens
                and (
                    tokens[0].startswith("-")
                    or tokens[0].lower() in ("/c", "/k", "/d", "/b")
                )
                or (tokens and re.fullmatch(r"\d+[smhd]?", tokens[0]))
            ):
                opt = tokens[0].lower()
                if opt in ("-file", "-f") and head in ("powershell", "pwsh"):
                    return []
                if opt in WRAPPER_ARG_OPTS and len(tokens) > 1:
                    tokens = tokens[1:]
                tokens = tokens[1:]
            if head in ("powershell", "pwsh", "cmd") and len(tokens) > 1:
                # the rest is one command line, quoted or not
                nested.append(" ".join(raw[len(raw) - len(tokens) :]))
                return []
            continue
        break
    if not tokens:
        return []
    head = name(tokens[0])
    args = tokens[1:]
    if head in ("cd", "chdir", "set-location", "sl", "pushd"):
        rest = [
            a for a in args if a.lower() not in ("/d", "-path", "-literalpath")
        ]
        if not rest:
            where.cwd = WSL_HOME if where.wsl else WIN_HOME
        else:
            cwd = resolve(rest[0], where)
            if cwd is None or cwd[0] == "sink":
                where.cwd = None
            elif where.wsl and cwd[0] == "win":
                where.cwd = (
                    "/mnt/" + cwd[1][0] + "/" + cwd[1][3:].replace("\\", "/")
                )
            else:
                where.cwd = cwd[1]
        return []

    targets: list[str] = []
    positional = []
    i = 0
    while i < len(args):
        arg = args[i]
        low = arg.lower()
        if "=" in arg and low.split("=", 1)[0] in PATH_OPTS:
            targets.append(arg.split("=", 1)[1])
        elif (
            low in PATH_OPTS and i + 1 < len(args) and _opt_applies(head, low)
        ):
            targets.append(args[i + 1])
            i += 1
        elif head == "7z" and low.startswith("-o") and len(arg) > 2:
            targets.append(arg[2:])
        elif takes_value(head, low) and i + 1 < len(args):
            i += 1
        elif not arg.startswith("-") and not (
            head in ("xcopy", "robocopy", "copy", "move")
            and arg.startswith("/")
        ):
            positional.append(arg)
        i += 1

    if head in ALL_ARGS:
        targets += positional
    elif head in DEST_LAST and len(positional) >= 2 and not targets:
        targets.append(positional[-1])
    elif head == "robocopy" and len(positional) >= 2:
        targets.append(positional[1])
    elif head in FIRST_ARG and positional and not targets:
        targets.append(positional[0])
    elif head == "git" and positional[:1] == ["clone"]:
        rest = positional[1:]
        targets.append(
            rest[1]
            if len(rest) >= 2
            else (
                re.sub(
                    r"\.git$", "", re.split(r"[/:]", rest[0].rstrip("/"))[-1]
                )
                if rest
                else "."
            )
        )
    elif head in DOWNLOADERS and not targets:
        lows = [a.lower() for a in args]
        if (
            head in ("wget",)
            or "-o" in args
            or "--remote-name" in lows
            or "-O" in args
        ):
            targets.append(".")
    elif head in EXTRACTORS and not targets:
        if head != "tar" or any(
            "x" in a for a in args if a.startswith("-") or a.isalpha()
        ):
            targets.append(".")
    return targets


VALUE_OPTS = {
    "touch": {"-d", "-t", "-r", "--date", "--reference"},
    "mkdir": {"-m", "--mode"},
    "install": {"-m", "--mode", "-g"},
    "git": {
        "-b",
        "--branch",
        "--depth",
        "--config",
        "--origin",
        "-c",
        "--filter",
        "--reference",
        "-j",
        "--jobs",
    },
    "tar": {"-f", "--file", "--exclude"},
    "unzip": {"-x"},
    "curl": {
        "-h",
        "-x",
        "-u",
        "-a",
        "-d",
        "--data",
        "--header",
        "-e",
        "--max-time",
        "-m",
        "-w",
        "--retry",
    },
    "wget": {"--header", "--tries", "-u", "--user-agent"},
}
# PowerShell flags that take no value; any other -Name eats the next word
PS_SWITCHES = {
    "-force",
    "-recurse",
    "-append",
    "-nonewline",
    "-passthru",
    "-whatif",
    "-confirm",
    "-container",
    "-usebasicparsing",
    "-noclobber",
    "-wait",
    "-nonewwindow",
    "-asjob",
}


def takes_value(head: str, opt: str) -> bool:
    if not opt.startswith("-") or len(opt) < 2:
        return False
    if "-" in head.strip("-"):  # a Verb-Noun cmdlet
        return opt not in PS_SWITCHES
    return opt in VALUE_OPTS.get(head, ())


def _opt_applies(head: str, opt: str) -> bool:
    """Short options mean different things per tool; only take them where
    they name an output."""
    if opt == "-o":
        return (
            head in DOWNLOADERS
            or head in ("gcc", "cc", "g++", "clang", "ffmpeg")
            or head not in ("tar",)
        )
    if opt == "-p":
        return head == "wget"
    if opt == "-d":
        return head == "unzip"
    if opt == "-c":
        return head in ("tar", "bsdtar")
    if opt == "-t":
        return head in ("cp", "mv", "install")
    if opt == "-path":
        return head in ALL_ARGS or head in FIRST_ARG
    return True


COMMENT = re.compile(r"^\s*(#|rem\s|::).*$", re.I | re.M)
SEPARATORS = {";", "&&", "||", "|", "&", "\n", "(", ")"}


def remote_targets(
    text: str, where: Where, depth: int = 0
) -> list[tuple[str, tuple[str, str] | None]]:
    """(word, resolved) for every write target in a remote command or script."""
    if depth > 4:
        return []
    text = COMMENT.sub("", text)
    found: list[tuple[str, tuple[str, str] | None]] = []
    segment: list[str] = []
    redirects: list[str] = []

    def flush() -> None:
        before = where.copy()
        words = list(redirects)
        nested: list[str] = []
        words += segment_targets(segment, where, nested)
        for word in words:
            # a write in a wsl-launching segment lands on the side it names
            found.append((word, resolve(word, where if where.wsl else before)))
        for body in nested:
            found.extend(remote_targets(body, where, depth + 1))
        segment.clear()
        redirects.clear()

    tokens = tokenize(text)
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in SEPARATORS:
            flush()
        elif tok in (">", ">>"):
            if segment and segment[-1] in ("1", "2", "*"):
                segment.pop()
            nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
            if nxt == "&":  # 2>&1
                i += 2
            elif nxt and nxt not in SEPARATORS:
                redirects.append(unquote(nxt))
                i += 1
        elif tok == "<":
            i += 1  # input file
        else:
            segment.append(tok)
        i += 1
    flush()
    return found


# --- the local command -----------------------------------------------------

HEREDOC = re.compile(
    r"<<-?\s*(['\"]?)([A-Za-z_][\w-]*)\1[^\n]*\n(.*?)\n[ \t]*\2[ \t]*(?=\n|$)",
    re.S,
)
CONTROL = {";", "&&", "||", "|", "&", "\n", ";;", "(", ")"}
SSH_ARG_OPTS = set("bcDEeFIiJLlmOoPpQRSWw")
HOSTSPEC = re.compile(r"^(?:[^@/:\s]+@)?([^@/:\s]+):(.*)$", re.S)


def is_desktop(host: str) -> bool:
    return host.split("@")[-1].lower() in HOSTS


def local_file(word: str, cwd: Path) -> Path:
    path = Path(os.path.expanduser(word))
    return path if path.is_absolute() else cwd / path


def read_script(path: Path) -> str | None:
    try:
        if path.stat().st_size > 1 << 20:
            return None
        return path.read_text(errors="replace")
    except OSError:
        return None


def check(command: str, cwd: str) -> list[tuple[str, str]]:
    """(target, 'ask' | 'deny') for desktop writes of `command` outside
    agents-temp."""
    if not any(h in command.lower() for h in HOSTS):
        return []
    base = Path(cwd or os.getcwd())
    bodies: list[str] = []

    def stash(match: re.Match) -> str:
        bodies.append(match.group(3))
        return f"<< __heredoc_{len(bodies) - 1}__"

    text = HEREDOC.sub(stash, command)
    try:
        lex = shlex.shlex(text, posix=True, punctuation_chars=";&|()<>")
        lex.whitespace = " \t\r"
        lex.whitespace_split = True
        tokens = list(lex)
    except ValueError:
        # unbalanced quoting: read the whole thing as remote text
        return bad(remote_targets(command, Where()))

    bad_words: list[tuple[str, str]] = []
    i = 0
    while i < len(tokens):
        head = name(tokens[i])
        if head == "ssh":
            i, found = _ssh(tokens, i + 1, bodies, base)
            bad_words += found
            continue
        if head in ("scp", "rsync"):
            i, found = _copy(tokens, i + 1, base)
            bad_words += found
            continue
        i += 1
    return bad_words


def bad(
    found: list[tuple[str, tuple[str, str] | None]],
) -> list[tuple[str, str]]:
    """(word, 'ask' | 'deny') for each target outside agents-temp."""
    out = []
    for word, res in found:
        if res is None:
            continue
        v = verdict(res)
        if v != "ok":
            out.append((word, v))
    return out


def _ssh(
    tokens: list[str], i: int, bodies: list[str], base: Path
) -> tuple[int, list[tuple[str, str]]]:
    host = None
    while i < len(tokens) and tokens[i] not in CONTROL:
        tok = tokens[i]
        if tok.startswith("-") and host is None:
            letters = tok[1:]
            if letters and letters[-1] in SSH_ARG_OPTS and len(letters) == 1:
                i += 1
            i += 1
            continue
        host = tok
        i += 1
        break
    remote: list[str] = []
    stdin: str | None = None
    while i < len(tokens) and tokens[i] not in CONTROL:
        tok = tokens[i]
        if tok in ("<", "<<") and i + 1 < len(tokens):
            nxt = tokens[i + 1]
            heredoc = re.fullmatch(r"__heredoc_(\d+)__", nxt)
            if heredoc:
                stdin = bodies[int(heredoc[1])]
            elif tok == "<":
                stdin = read_script(local_file(nxt, base))
            i += 2
            continue
        if tok in (">", ">>") and i + 1 < len(tokens):
            # a local redirect: 2>/dev/null, >out, 2>&1
            if remote and remote[-1].isdigit():
                remote.pop()
            i += 3 if tokens[i + 1] == "&" else 2
            continue
        remote.append(tok)
        i += 1
    if host is None or not is_desktop(host):
        return i, []
    where = Where()
    found = remote_targets(" ".join(remote), where)
    if stdin is not None:
        found += remote_targets(stdin, where)
    return i, bad(found)


def _copy(
    tokens: list[str], i: int, base: Path
) -> tuple[int, list[tuple[str, str]]]:
    args = []
    while i < len(tokens) and tokens[i] not in CONTROL:
        tok = tokens[i]
        if tok in (">", ">>", "<") and i + 1 < len(tokens):
            if args and args[-1].isdigit():
                args.pop()
            i += 3 if tokens[i + 1] == "&" else 2
            continue
        if tok in (
            "-e",
            "-P",
            "-i",
            "-o",
            "-F",
            "-J",
            "-l",
            "-S",
            "-c",
        ) and i + 1 < len(tokens):
            i += 2
            continue
        if not tok.startswith("-"):
            args.append(tok)
        i += 1
    if len(args) < 2:
        return i, []
    dest = HOSTSPEC.match(args[-1])
    if not dest or len(dest[1]) == 1 or not is_desktop(dest[1]):
        return i, []
    path = dest[2] or "."
    found = [(args[-1], resolve(path, Where()))]
    # scripts copied over run there later: read them too
    for src in args[:-1]:
        local = local_file(src, base)
        if local.suffix.lower() in SCRIPT_SUFFIXES:
            body = read_script(local)
            if body is not None:
                wsl = local.suffix.lower() in (".sh", ".bash")
                found += remote_targets(body, Where(wsl, None))
    return i, bad(found)


def main() -> None:
    payload = json.load(sys.stdin)
    tool = payload.get("tool_name", "Bash")
    if tool not in ("Bash", "shell", "exec_command"):
        return
    command = payload.get("tool_input", {}).get("command", "")
    if isinstance(command, list):
        command = shlex.join(command)
    targets = check(command, payload.get("cwd", ""))
    if not targets:
        return
    denied = [w for w, v in targets if v == "deny"]
    if denied:
        decision = "deny"
        reason = REASON.format(targets=", ".join(dict.fromkeys(denied)))
    else:
        cold = ", ".join(dict.fromkeys(w for w, _ in targets))
        reason = ASK_REASON.format(targets=cold)
        if tool == "Bash":
            decision = "ask"
        else:  # Codex has no ask
            decision = "deny"
            reason += CODEX_ASK
    json.dump(
        {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": decision,
                "permissionDecisionReason": reason,
            }
        },
        sys.stdout,
    )


if __name__ == "__main__":
    main()
