"""Forge repositories: host/owner/repo out of URLs and git remotes.

A change request's URL and a folder's git remotes both name a forge
repository; these helpers bring them to one form and compare them, so that
an item can be matched to the folders and projects that hold its code.
"""

from __future__ import annotations

import re
import subprocess
from urllib.parse import urlparse


def forge_repo(url: str) -> str:
    """host/owner/repo of a forge URL or git remote, lowercased; or ""."""
    url = url.strip()
    if not url:
        return ""
    scp = re.fullmatch(r"(?:[^@/]+@)?([^:/]+):(?!//)(.+)", url)
    if scp and "://" not in url:
        host, path = scp.group(1), scp.group(2)
    else:
        parsed = urlparse(url)
        host, path = parsed.hostname or "", parsed.path
    path = path.split("/-/", 1)[0]  # GitLab: group/repo/-/merge_requests/12
    parts = [p for p in path.strip("/").split("/") if p]
    if host.endswith("github.com") and len(parts) > 2:
        parts = parts[:2]  # owner/repo/pull/2
    path = "/".join(parts).removesuffix(".git")
    return f"{host.lower()}/{path.lower()}" if host and path else ""


def same_repo(a: str, b: str) -> bool:
    if not a or not b:
        return False
    if a == b:
        return True
    host_a, _, path_a = a.partition("/")
    host_b, _, path_b = b.partition("/")
    alias = "." not in host_a or "." not in host_b
    return alias and path_a == path_b


def git_remotes(cwd: str) -> set[str]:
    """The forge repositories the cwd's git remotes point at."""
    try:
        out = subprocess.run(
            ["git", "config", "--get-regexp", r"^remote\..*\.url$"],
            cwd=cwd,
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        return set()
    found = {
        forge_repo(line.split(None, 1)[1]) for line in out.splitlines() if " " in line
    }
    return found - {""}
