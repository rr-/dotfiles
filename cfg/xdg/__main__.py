from libdotfiles.util import HOME_DIR, PKG_DIR, create_symlink

for name in ["dl", "pix"]:
    (HOME_DIR / name).mkdir(exist_ok=True)
create_symlink(
    PKG_DIR / "user-dirs.dirs", HOME_DIR / ".config" / "user-dirs.dirs"
)
