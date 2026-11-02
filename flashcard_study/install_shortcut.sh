#!/usr/bin/env bash
# Creates an application-menu entry and a desktop icon for Flashcard Study.
# Usage: ./install_shortcut.sh            (install)
#        ./install_shortcut.sh --remove   (uninstall)
set -eu
umask 077

# Least privilege: this only writes inside your own home folder.
if [ "$(id -u)" -eq 0 ]; then
    echo "Please run this as your normal user, not with sudo/root." >&2
    exit 1
fi
if [ -z "${HOME:-}" ] || [ ! -d "$HOME" ]; then
    echo "HOME is not set to a valid folder." >&2
    exit 1
fi

APP_DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
# Always use the real home folder. Snap-packaged editors (e.g. VSCodium) redirect
# XDG_DATA_HOME / XDG_CONFIG_HOME to private folders the desktop never reads.
APPS_DIR="$HOME/.local/share/applications"

# Find the Desktop folder the desktop environment actually shows.
find_desktop_dir() {
    local d=""
    d="$(env -u XDG_CONFIG_HOME xdg-user-dir DESKTOP 2>/dev/null || true)"
    d="${d%/}"
    # xdg-user-dir returns $HOME when no Desktop folder is configured: not usable.
    if [ -n "$d" ] && [ "$d" != "$HOME" ] && [ -d "$d" ]; then
        echo "$d"; return 0
    fi
    # Fall back to the user-dirs config, then common folder names.
    local conf="$HOME/.config/user-dirs.dirs"
    if [ -f "$conf" ]; then
        d="$(sed -n 's/^XDG_DESKTOP_DIR="\(.*\)"$/\1/p' "$conf" | head -n1)"
        d="${d/#\$HOME/$HOME}"
        if [ -n "$d" ] && [ "$d" != "$HOME" ] && [ -d "$d" ]; then
            echo "$d"; return 0
        fi
    fi
    for d in "$HOME/Desktop" "$HOME/Escritorio" "$HOME/Bureau" "$HOME/Schreibtisch" "$HOME/Área de Trabalho" "$HOME/Рабочий стол"; do
        if [ -d "$d" ]; then echo "$d"; return 0; fi
    done
    return 1
}
DESKTOP_DIR="$(find_desktop_dir || true)"
ENTRY="flashcard-study.desktop"

if [ "${1:-}" = "--remove" ]; then
    rm -f "$APPS_DIR/$ENTRY"
    [ -n "$DESKTOP_DIR" ] && rm -f "$DESKTOP_DIR/$ENTRY"
    echo "Shortcuts removed."
    exit 0
fi

# Remove stray copies left in wrong places by earlier versions of this script.
for stray in "$HOME/$ENTRY" "${XDG_DATA_HOME:-}/applications/$ENTRY"; do
    case "$stray" in "/applications/$ENTRY") continue ;; esac
    if [ "$stray" != "$APPS_DIR/$ENTRY" ] && [ -f "$stray" ] && grep -q '^Name=Flashcard Study$' "$stray" 2>/dev/null; then
        rm -f "$stray" && echo "Removed stray old shortcut: $stray"
    fi
done

# Desktop entries can't contain control characters or newlines in paths.
case "$APP_DIR" in
    *$'\n'*|*$'\r'*|*'"'*|*'\'*|*'$'*|*'`'*|*'%'*)
        echo "This folder path contains characters not allowed in a launcher: $APP_DIR" >&2
        echo "Move the project to a simpler path and run this again." >&2
        exit 1 ;;
esac

if [ ! -d "$APP_DIR/.venv" ]; then
    echo "Note: no .venv found. The launcher will use the system python3 (needs python3-tk and openpyxl)."
fi

if [ ! -f "$APP_DIR/run.sh" ]; then
    echo "run.sh was not found next to this script." >&2
    exit 1
fi
chmod u+x "$APP_DIR/run.sh"
mkdir -p "$APPS_DIR"

rm -f "$APPS_DIR/$ENTRY"
cat > "$APPS_DIR/$ENTRY" <<DESKTOP
[Desktop Entry]
Type=Application
Version=1.0
Name=Flashcard Study
Comment=Study flashcards imported from spreadsheets
Exec="$APP_DIR/run.sh"
Path=$APP_DIR
Icon=$APP_DIR/icon.svg
Terminal=false
Categories=Education;
StartupNotify=true
DESKTOP
chmod 700 "$APPS_DIR/$ENTRY"

command -v update-desktop-database >/dev/null && update-desktop-database "$APPS_DIR" 2>/dev/null || true

echo "Installed."
echo "  Menu entry:   $APPS_DIR/$ENTRY"
echo "  (Press the Super key and type 'Flashcard' to launch it from the menu.)"

if [ -z "$DESKTOP_DIR" ]; then
    echo "  Desktop icon: NOT created - no Desktop folder was found in your home directory."
    echo "  Use the menu entry instead, or right-click the app in the menu and choose 'Add to Favorites'."
    exit 0
fi

rm -f "$DESKTOP_DIR/$ENTRY"
cp "$APPS_DIR/$ENTRY" "$DESKTOP_DIR/$ENTRY"
chmod 700 "$DESKTOP_DIR/$ENTRY"
echo "  Desktop icon: $DESKTOP_DIR/$ENTRY"

# Ubuntu (GNOME) requires desktop icons to be marked trusted before they launch.
if command -v gio >/dev/null; then
    if gio set "$DESKTOP_DIR/$ENTRY" metadata::trusted true; then
        echo "  Marked as trusted."
    else
        echo "  Could not mark it trusted automatically. Right-click the icon and choose 'Allow Launching'."
    fi
else
    echo "  'gio' not found. Right-click the icon and choose 'Allow Launching' if prompted."
fi
echo "If the icon does not appear within a few seconds, right-click the desktop and choose 'Refresh' (if offered), or log out and back in."
