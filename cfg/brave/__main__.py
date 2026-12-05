import json
import tempfile

from libdotfiles.packages import try_install
from libdotfiles.util import HOME_DIR, create_file, get_distro_name, run

if get_distro_name() == "arch":
    try_install("brave-bin")

create_file(
    HOME_DIR / ".local" / "bin" / "browser",
    "#!/bin/sh\nbrave ${@}",
    overwrite=True,
)
(HOME_DIR / ".local" / "bin" / "browser").chmod(0o777)

# the theme switcher renders into here; brave loads it as an unpacked
# extension, which needs the directory to exist before the first switch
(HOME_DIR / ".config" / "theme.d" / "brave-theme").mkdir(
    parents=True, exist_ok=True
)

# Brave writes ~/Downloads into its prefs and recreates the folder; a
# managed policy pins downloads to ~/dl for good (the UI can't change it)
with tempfile.NamedTemporaryFile("w", suffix=".json") as handle:
    json.dump({"DownloadDirectory": str(HOME_DIR / "dl")}, handle)
    handle.flush()
    run(
        [
            "sudo",
            "install",
            "-D",
            "-m644",
            handle.name,
            "/etc/brave/policies/managed/downloads.json",
        ]
    )
