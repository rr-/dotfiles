import importlib.util
import io
import json
from importlib.machinery import SourceFileLoader
from pathlib import Path
from unittest import mock

SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "opt"
    / "claude-hooks"
    / "desktop_paths.py"
)
LOADER = SourceFileLoader("desktop_paths", str(SCRIPT))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
assert SPEC is not None
desktop_paths = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(desktop_paths)


def run(command: str, cwd: str = "/tmp") -> str:
    payload = {
        "tool_name": "Bash",
        "tool_input": {"command": command},
        "cwd": cwd,
    }
    stdout = io.StringIO()
    with (
        mock.patch("sys.stdin", io.StringIO(json.dumps(payload))),
        mock.patch("sys.stdout", stdout),
    ):
        desktop_paths.main()
    if not stdout.getvalue():
        return ""
    output = json.loads(stdout.getvalue())["hookSpecificOutput"]
    assert output["permissionDecision"] == "deny"
    return output["permissionDecisionReason"]


DENIED = [
    "ssh desktop 'echo hi > C:\\Users\\laura\\out.txt'",
    "ssh desktop 'mkdir C:\\work\\job'",
    'ssh desktop "echo x > out.log"',
    "scp run.ps1 desktop:C:/Users/laura/run.ps1",
    "scp run.ps1 desktop:",
    "scp run.ps1 laura@192.168.0.252:/C:/tmp/",
    "rsync -a dir/ desktop:somewhere/",
    "ssh desktop 'powershell -NoProfile -Command \"New-Item -ItemType Directory -Force C:\\junk | Out-Null\"'",
    'ssh desktop \'wsl -d Ubuntu -u dash -- sh -c "touch -d \\"10 days ago\\" ~/x"\'',
    "ssh desktop 'cmd /c \"echo hi > C:\\junk.txt\"'",
    "scp -q a.ps1 desktop:C:/junk/ 2>/dev/null",
    "ssh -p 22 laura@desktop 'echo > C:/junk.txt' 2>&1 | cat",
    "ssh desktop 'wsl -e sh -c \"cd ~ && touch a.txt\"'",
    "ssh desktop 'wsl -e sh -c \"echo > /tmp/x\"'",
    "ssh desktop 'wsl --cd ~ -e git clone https://x/y.git'",
    "ssh desktop 'powershell -Command \"Invoke-WebRequest u -OutFile C:\\dl\\m.bin\"'",
    "ssh desktop 'copy a.txt C:\\Users\\laura\\Desktop\\'",
    "ssh desktop powershell -Command - <<'EOF'\nSet-Content C:\\x.txt hi\nEOF",
    "ssh desktop 'cd /d C:\\Users\\laura\\agents-temp\\j & cd .. & cd .. & echo > x'",
]


def test_denies_writes_outside():
    for command in DENIED:
        assert "agents-temp" in run(command), command


ALLOWED = [
    "ssh desktop 'echo hi > C:\\Users\\laura\\agents-temp\\job\\out.txt'",
    "ssh desktop 'mkdir C:/Users/laura/agents-cold/imagegen'",
    "ssh desktop 'cd /d C:\\Users\\laura\\agents-temp\\job && echo x > out.log'",
    "scp run.ps1 desktop:C:/Users/laura/agents-temp/job/run.ps1",
    "scp run.ps1 desktop:agents-temp/job/",
    "scp desktop:C:/anything/out.png ./",
    "rsync -a dir/ desktop:/C:/Users/laura/agents-cold/models/",
    "ssh desktop 'wsl --cd /home/dash/agents-temp/j -e sh -c \"touch a; git clone https://x/y.git\"'",
    "ssh desktop 'wsl -e sh -c \"echo > ~/agents-cold/keep.txt\"'",
    "ssh desktop 'wsl -e sh -c \"echo > /mnt/c/Users/laura/agents-temp/x\"'",
    "ssh desktop 'type C:\\imagegen\\comfyui.log'",
    "ssh desktop 'dir C:\\Users\\laura & nvidia-smi > nul 2>&1'",
    "ssh desktop 'schtasks /query /fo csv' | grep foo > local.txt",
    "ssh desktop whoami > /tmp/who.txt",
    "ssh desktop 'mkdir C:\\Users\\laura\\agents-cold\\sweep' 2>/dev/null; echo",
    "ssh desktop 'wsl -l' 2>&1 | grep x",
    "scp -q a.ps1 b.ps1 desktop:C:/Users/laura/agents-cold/sweep/ 2>/dev/null",
    "ssh nebula 'echo > /etc/x'",
    "echo > C:/x",
    "ssh desktop 'wsl -l -v'",
    "ssh desktop 'powershell -NoProfile -Command \"New-Item -ItemType Directory -Force C:\\Users\\laura\\agents-temp\\s\\old | Out-Null; $f=New-Item -Force C:\\Users\\laura\\agents-temp\\s\\a.txt\"'",
    'ssh desktop \'wsl -d Ubuntu -u dash -- sh -c "touch -d \\"10 days ago\\" ~/agents-temp/x"\'',
    "ssh desktop 'wsl --cd ~/agents-temp -e git clone --depth 1 https://x/y.git'",
    "ssh desktop 'schtasks /run /tn \"agents-temp sweep\"'",
]


def test_allows():
    for command in ALLOWED:
        assert run(command) == "", command


def test_reads_stdin_script(tmp_path):
    script = tmp_path / "job.sh"
    script.write_text("cd ~\nmkdir out\n")
    assert run("ssh desktop 'wsl -e bash -s' < job.sh", str(tmp_path))
    script.write_text("cd ~/agents-temp/j\nmkdir out\n")
    assert run("ssh desktop 'wsl -e bash -s' < job.sh", str(tmp_path)) == ""


def test_reads_copied_scripts(tmp_path):
    script = tmp_path / "go.ps1"
    script.write_text(
        "Set-Content -Path C:\\Users\\laura\\stuff.txt -Value 1\n"
    )
    dest = "desktop:C:/Users/laura/agents-temp/j/go.ps1"
    assert "stuff.txt" in run(f"scp go.ps1 {dest}", str(tmp_path))
    script.write_text(
        "Set-Content -Path C:\\Users\\laura\\agents-temp\\j\\s.txt 1\n"
    )
    assert run(f"scp go.ps1 {dest}", str(tmp_path)) == ""


def test_codex_list_command():
    payload = {
        "tool_name": "shell",
        "tool_input": {"command": ["ssh", "desktop", "mkdir C:\\junk"]},
    }
    stdout = io.StringIO()
    with (
        mock.patch("sys.stdin", io.StringIO(json.dumps(payload))),
        mock.patch("sys.stdout", stdout),
    ):
        desktop_paths.main()
    assert "deny" in stdout.getvalue()
