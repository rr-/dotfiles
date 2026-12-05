# /// script
# requires-python = ">=3.13"
# dependencies = [
#     "pillow==13.0.0",
# ]
#
# [tool.uv]
# exclude-newer = "2026-11-25T00:00:00Z"
# ///
"""Switch this machine between the light, dark and light-hc themes.

Installed onto PATH as `theme` by cfg/theme/__main__.py.
"""

import argparse
import os
import re
import signal
from pathlib import Path
from subprocess import DEVNULL, Popen, TimeoutExpired, run

from cfg.theme import osc, xfwm
from cfg.theme.render import (
    BASE,
    MARKER_PATH,
    THEMES,
    current_theme,
    generate,
    install_theme,
    load_roles,
    to_rgb,
)
from libdotfiles.util import HOME_DIR, runtime_lock, write_atomically


def quiet(*command: object) -> None:
    """Nothing we poke at is worth failing the switch over."""
    try:
        run(
            [str(word) for word in command],
            stdout=DEVNULL,
            stderr=DEVNULL,
            timeout=5,
            check=False,
        )
    except (OSError, TimeoutExpired):
        pass


def update_wezterm_config(theme: str) -> None:
    """Only ever reaches a wezterm running on this machine.

    Over ssh the terminal is on the other end and reads its own config, which
    is what cfg/theme/osc.py is for; leave this for the local case.
    """
    path = HOME_DIR / ".config" / "wezterm" / "runtime.lua"
    if not path.exists():
        return
    write_atomically(
        path,
        re.sub(
            r"((dash|stardust)[_-])[\w-]+", rf"\1{theme}", path.read_text()
        ),
    )


def update_theme_marker(theme: str) -> None:
    """Record the theme every other program reads back out."""
    MARKER_PATH.parent.mkdir(parents=True, exist_ok=True)
    MARKER_PATH.write_text(theme + "\n")


def update_running_nvim(theme: str) -> None:
    """'background' only knows light and dark, so the theme rides along in
    g:theme, and the ColorScheme a 'background' change fires repaints with it.
    Fired by hand as well, since light to light-hc leaves 'background' be.
    """
    # --headless, or the client spends a second waiting on the terminal
    runtime_dir = Path(
        os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    )
    for socket in sorted(runtime_dir.glob("nvim.*")):
        quiet(
            "nvim",
            "--headless",
            "--server",
            socket,
            "--remote-expr",
            f"execute(['let g:theme = \"{theme}\"', "
            f"'set background={BASE[theme]}', "
            f"'doautocmd ColorScheme'])",
        )


def update_running_tmux(theme: str) -> None:
    # setenv as well: a tmux server hands every pane it makes afterwards the
    # environment it was started with, so panes opened later announce the old
    # theme to everything in them that doesn't read the marker itself
    quiet("tmux", "setenv", "-g", "THEME", theme)
    quiet(
        "tmux",
        "source-file",
        HOME_DIR / ".config" / "theme.d" / f"{theme}.colors.conf",
    )


def update_tmux_client_colors() -> None:
    """Have tmux ask each terminal for its new background.

    osc.repaint writes to the client ttys past tmux, so tmux keeps answering
    a pane's OSC 11 with the color it learned at attach, and codex paints its
    composer for the wrong theme. tmux asks again on a client resize, and a
    WINCH to the client is a resize.

    tmux ignores a resize within 30 seconds of its last ask, though, and a
    login switch lands right after a fresh attach asked the terminal while it
    still had the old theme. So WINCH again once that window has passed.
    """
    try:
        clients = run(
            ["tmux", "list-clients", "-F", "#{client_pid}"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, TimeoutExpired):
        return
    for pid in clients.stdout.split():
        try:
            os.kill(int(pid), signal.SIGWINCH)
        except (OSError, ValueError):
            pass
    try:
        Popen(
            [
                "sh",
                "-c",
                "sleep 31; tmux list-clients -F '#{client_pid}' "
                "| xargs -r kill -WINCH",
            ],
            stdin=DEVNULL,
            stdout=DEVNULL,
            stderr=DEVNULL,
            start_new_session=True,
        )
    except OSError:
        pass


def update_running_zsh() -> None:
    # WINCH rather than USR1: shells that predate this redraw instead of dying
    quiet("pkill", "-WINCH", "-x", "-u", os.getuid(), "zsh")


def gtk_theme(theme: str) -> str:
    return "Adwaita-dark" if BASE[theme] == "dark" else "Adwaita"


def update_wallpaper(theme: str) -> None:
    """Point ~/.wallpaper.EXT at this theme's ~/.wallpaper-THEME.EXT."""
    sources: list[Path] = []
    for source in sorted(HOME_DIR.glob(f".wallpaper-{theme}.*")):
        link = HOME_DIR / f".wallpaper{source.suffix}"
        if link.exists() and not link.is_symlink():
            continue
        pending = link.with_name(link.name + ".new")
        pending.unlink(missing_ok=True)
        pending.symlink_to(source)
        pending.replace(link)
        sources.append(source)
    if sources:
        # the file and not the link: xfdesktop repaints on the property
        # changing, and the link's path is the same either way
        point_xfdesktop_at(sources[0])


def point_xfdesktop_at(image: Path) -> None:
    """Every monitor and workspace, since which one draws the desktop in
    front of you depends on what is plugged in and which workspace is up."""
    try:
        listing = run(
            ["xfconf-query", "-c", "xfce4-desktop", "-l"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        ).stdout
    except (OSError, TimeoutExpired):
        return  # no xfconf here
    for prop in listing.split():
        if prop.endswith("/last-image"):
            quiet(
                "xfconf-query", "-c", "xfce4-desktop", "-p", prop, "-s", image
            )


def update_xfwm_theme(theme: str) -> None:
    """A theme per name, so the switch is a name change and xfwm4 reloads."""
    quiet(
        "xfconf-query",
        "-c",
        "xfwm4",
        "-p",
        "/general/theme",
        "-s",
        xfwm.theme_name(theme),
    )


def update_xfce_theme(theme: str) -> None:
    """xfsettingsd overrides the gtk config files, so it needs telling too."""
    quiet(
        "xfconf-query",
        "-c",
        "xsettings",
        "-p",
        "/Net/ThemeName",
        "-s",
        gtk_theme(theme),
    )
    # the panel pins itself to the dark variant of whatever theme it is
    # given, so on a light theme it is the one thing left dark
    quiet(
        "xfconf-query",
        "-c",
        "xfce4-panel",
        "-p",
        "/panels/dark-mode",
        "-t",
        "bool",
        "-s",
        "true" if BASE[theme] == "dark" else "false",
        "--create",
    )


def update_panel_background(theme: str) -> None:
    """The panel is another pane, so it takes the pane's own film.

    Style 1 is a color of our own; on style 0 the panel follows the gtk
    theme and the rgba below is never looked at. The alpha matches the
    frame-opacity in cfg/xfce/picom.conf, which blurs behind the panel too.
    """
    film = load_roles()["pane.film"].color(theme)
    channels = [f"{value / 255:.6f}" for value in to_rgb(film)]
    quiet(
        "xfconf-query",
        "-c",
        "xfce4-panel",
        "-p",
        "/panels/panel-1/background-style",
        "-t",
        "int",
        "-s",
        "1",
        "--create",
    )
    quiet(
        "xfconf-query",
        "-c",
        "xfce4-panel",
        "-p",
        "/panels/panel-1/background-rgba",
        *[word for _ in range(4) for word in ("-t", "double")],
        *[
            word
            for channel in [*channels, "0.620000"]
            for word in ("-s", channel)
        ],
        "--create",
    )


def update_gtk_config(theme: str) -> None:
    # gtk3's ini parser takes the quotes gtk2 wants for part of the name
    for path, header, name in [
        (HOME_DIR / ".gtkrc-2.0", "", f'"{gtk_theme(theme)}"'),
        (
            HOME_DIR / ".config" / "gtk-3.0" / "settings.ini",
            "[Settings]",
            gtk_theme(theme),
        ),
    ]:
        old = path.read_text() if path.exists() else header
        lines = [
            line
            for line in old.splitlines()
            if not line.startswith("gtk-theme-name")
        ]
        lines.append(f"gtk-theme-name={name}")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(lines) + "\n")
    # what chromium and electron ask the desktop portal for; a gtk theme name
    # means nothing to them
    quiet(
        "gsettings",
        "set",
        "org.gnome.desktop.interface",
        "color-scheme",
        "prefer-dark" if BASE[theme] == "dark" else "default",
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Switch this machine between the light, dark and "
        "light-hc themes, "
        "or print the theme it is on."
    )
    parser.add_argument("theme", choices=THEMES, nargs="?")
    theme = parser.parse_args().theme
    if theme is None:
        print(current_theme("unknown"))
        return
    # two switches fired in quick succession would otherwise interleave their
    # read-modify-writes; the second waits and then wins. toggle-high-dpi
    # rewrites runtime.lua too and takes the same lock
    with runtime_lock("theme"):
        switch(theme)


def switch(theme: str) -> None:
    # rendering here rather than at install time means editing a role shows up
    # on the next switch
    generate()
    osc.generate()
    xfwm.generate()
    install_theme(theme)
    update_wezterm_config(theme)
    osc.repaint(theme)
    update_tmux_client_colors()
    update_theme_marker(theme)
    update_running_nvim(theme)
    update_running_tmux(theme)
    update_running_zsh()
    update_gtk_config(theme)
    update_xfce_theme(theme)
    update_xfwm_theme(theme)
    update_panel_background(theme)
    update_wallpaper(theme)


if __name__ == "__main__":
    main()
