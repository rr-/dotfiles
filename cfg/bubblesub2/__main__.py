from libdotfiles.util import HOME_DIR, PKG_DIR, create_symlink

for name in ("remote.ini", "translate.ini"):
    create_symlink(PKG_DIR / name, HOME_DIR / ".config" / "bubblesub2" / name)
