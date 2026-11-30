#!/usr/bin/env bash
# Dragons Den installer
#
# Symlinks the Klipper modules and the Moonraker component from this
# repository into Klipper and Moonraker, creates <config>/dragons-den/ and
# copies the dragonsnest.cfg template into it (only if none exists yet; an
# older <config>/dragonsnest.cfg is moved there and the printer.cfg include
# updated), adds [dragons_den] and [update_manager dragons_den] (restarting
# klipper and moonraker on updates) to moonraker.conf when missing, adds the
# "Dragons Den" entry to Mainsail's sidebar
# (<config>/.theme/navi.json + custom.css, merged with any existing content;
# dragons-den-bg.png, the panel background, copied there),
# and restarts the services.
#
# Usage: ./install.sh [-k klipper_dir] [-m moonraker_dir] [-c config_dir]
#                     [-n] [-s] [-u] [-v]
#   -n  do not restart services
#   -s  skip the Mainsail sidebar entry
#   -u  uninstall (remove symlinks and sidebar entry; dragons-den/ is kept)
#   -v  only check the deployment (why the sidebar entry is missing)
set -euo pipefail

SRCDIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
KLIPPER_PATH="${KLIPPER_PATH:-$HOME/klipper}"
MOONRAKER_PATH="${MOONRAKER_PATH:-$HOME/moonraker}"
CONFIG_PATH="${CONFIG_PATH:-$HOME/printer_data/config}"
RESTART=1
UNINSTALL=0
THEME=1
VERIFY=0

usage() {
    sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'
    exit 1
}

while getopts "k:m:c:nsuvh" opt; do
    case "$opt" in
        k) KLIPPER_PATH="$OPTARG" ;;
        m) MOONRAKER_PATH="$OPTARG" ;;
        c) CONFIG_PATH="$OPTARG" ;;
        n) RESTART=0 ;;
        s) THEME=0 ;;
        u) UNINSTALL=1 ;;
        v) VERIFY=1 ;;
        *) usage ;;
    esac
done

if [ "$(id -u)" -eq 0 ]; then
    echo "Do not run this script as root." >&2
    exit 1
fi

check_deploy() {
    python3 "$SRCDIR/scripts/check_deploy.py" -c "$CONFIG_PATH" \
        -k "$KLIPPER_PATH" -m "$MOONRAKER_PATH" "$@"
}

if [ "$VERIFY" -eq 1 ]; then
    check_deploy
    exit $?
fi

KLIPPER_LINK="$KLIPPER_PATH/klippy/extras/dragons_den.py"
KLIPPER_TOOL_LINK="$KLIPPER_PATH/klippy/extras/dd_tool.py"
NEST_DIR="$CONFIG_PATH/dragons-den"
NEST_FILE="$NEST_DIR/dragonsnest.cfg"
NEST_INCLUDE="[include dragons-den/dragonsnest.cfg]"
MOONRAKER_LINK="$MOONRAKER_PATH/moonraker/components/dragons_den.py"

# Keep Klipper/Moonraker git trees clean so update_manager does not flag them
# as dirty because of our untracked symlinks.
git_exclude() {
    local repo="$1" relpath="$2" exclude="$1/.git/info/exclude"
    [ -d "$repo/.git" ] || return 0
    mkdir -p "$repo/.git/info"
    grep -qxF "$relpath" "$exclude" 2>/dev/null || echo "$relpath" >> "$exclude"
}

link_file() {
    local src="$1" dst="$2"
    ln -sfn "$src" "$dst"
    echo "Linked $dst -> $src"
}

THEME_DIR="$CONFIG_PATH/.theme"

# Mainsail sidebar entry: merged into existing navi.json / custom.css.
theme() {
    local action="$1"
    [ "$THEME" -eq 1 ] || return 0
    if [ "$action" = install ] && [ ! -d "$CONFIG_PATH" ]; then
        echo "Config folder $CONFIG_PATH not found; skipping the Mainsail sidebar entry."
        return 0
    fi
    # navi.json + custom.css (merged) and the panel background image
    # dragons-den-bg.png (copied), all in <config>/.theme
    if python3 "$SRCDIR/scripts/theme_install.py" "$action" "$THEME_DIR" "$SRCDIR/mainsail" "$SRCDIR/theme"; then
        echo "Mainsail sidebar entry and panel background: ${action}ed in $THEME_DIR (reload Mainsail to see it)"
    else
        echo "Mainsail sidebar entry not ${action}ed; see the message above." >&2
    fi
}

restart_services() {
    [ "$RESTART" -eq 1 ] || return 0
    if command -v systemctl >/dev/null 2>&1; then
        echo "Restarting klipper and moonraker..."
        sudo systemctl restart klipper || echo "Could not restart klipper" >&2
        sudo systemctl restart moonraker || echo "Could not restart moonraker" >&2
    fi
}

if [ "$UNINSTALL" -eq 1 ]; then
    rm -f "$KLIPPER_LINK" "$KLIPPER_TOOL_LINK" "$MOONRAKER_LINK"
    theme uninstall
    echo "Removed Dragons Den symlinks. $NEST_DIR was kept."
    restart_services
    exit 0
fi

if [ ! -d "$KLIPPER_PATH/klippy/extras" ]; then
    echo "Klipper not found at $KLIPPER_PATH (use -k)." >&2
    exit 1
fi

link_file "$SRCDIR/klippy/extras/dragons_den.py" "$KLIPPER_LINK"
git_exclude "$KLIPPER_PATH" "klippy/extras/dragons_den.py"
# [dd_tool T<n>] sections are loaded from klippy/extras/dd_tool.py
link_file "$SRCDIR/klippy/extras/dd_tool.py" "$KLIPPER_TOOL_LINK"
git_exclude "$KLIPPER_PATH" "klippy/extras/dd_tool.py"

if [ -d "$MOONRAKER_PATH/moonraker/components" ]; then
    link_file "$SRCDIR/moonraker/dragons_den.py" "$MOONRAKER_LINK"
    git_exclude "$MOONRAKER_PATH" "moonraker/components/dragons_den.py"
else
    echo "Moonraker not found at $MOONRAKER_PATH; skipping the camera page component (use -m)."
fi

# Point printer.cfg's include at dragons-den/ (backup kept)
fix_include() {
    local cfg="$CONFIG_PATH/printer.cfg"
    [ -f "$cfg" ] || return 0
    grep -q '^\[include dragonsnest\.cfg\]' "$cfg" || return 0
    cp "$cfg" "$cfg.dd-backup"
    sed 's|^\[include dragonsnest\.cfg\]|[include dragons-den/dragonsnest.cfg]|' \
        "$cfg.dd-backup" > "$cfg"
    echo "Updated the include in $cfg (backup: printer.cfg.dd-backup)"
}

# moonraker.conf: the panel component and update_manager entry. Updates
# restart klipper and moonraker (managed_services); dragons_den then runs
# FIRMWARE_RESTART once when it sees the new version.
moonraker_conf() {
    local conf="$CONFIG_PATH/moonraker.conf" changed=0
    if [ ! -f "$conf" ]; then
        echo "No $conf; add [dragons_den] and [update_manager dragons_den] yourself."
        return 0
    fi
    cp "$conf" "$conf.dd-backup.tmp"
    if ! grep -q '^\[dragons_den\]' "$conf"; then
        printf '\n# Dragons Den control panel (/server/dragons_den/panel)\n[dragons_den]\n' >> "$conf"
        changed=1
    fi
    if ! grep -q '^\[update_manager dragons_den\]' "$conf"; then
        {
            echo
            echo "# Dragons Den updates: restart klipper and moonraker after an update"
            echo "[update_manager dragons_den]"
            echo "type: git_repo"
            echo "path: $SRCDIR"
            echo "origin: https://github.com/ABG3D/dd-plugin.git"
            echo "primary_branch: main"
            echo "managed_services: klipper moonraker"
        } >> "$conf"
        changed=1
    elif ! awk '/^\[update_manager dragons_den\]/{s=1;next} /^\[/{s=0} s && /^managed_services:/ && /klipper/ && /moonraker/ {f=1} END{exit !f}' "$conf"; then
        echo "WARNING: set 'managed_services: klipper moonraker' in [update_manager dragons_den] of $conf"
    fi
    if [ "$changed" -eq 1 ]; then
        mv "$conf.dd-backup.tmp" "$conf.dd-backup"
        echo "Added Dragons Den sections to $conf (backup: moonraker.conf.dd-backup)"
    else
        rm -f "$conf.dd-backup.tmp"
    fi
}

if [ -d "$CONFIG_PATH" ]; then
    moonraker_conf
    mkdir -p "$NEST_DIR"
    OLD_NEST="$CONFIG_PATH/dragonsnest.cfg"
    if [ -e "$NEST_FILE" ]; then
        echo "Keeping existing $NEST_FILE"
        if [ -e "$OLD_NEST" ]; then
            mv "$OLD_NEST" "$OLD_NEST.old"
            echo "Renamed the old $OLD_NEST to dragonsnest.cfg.old"
        fi
    elif [ -e "$OLD_NEST" ]; then
        mv "$OLD_NEST" "$NEST_FILE"
        echo "Moved $OLD_NEST to $NEST_FILE"
    else
        # Copied, not linked: dragons_den writes to this file, and writes into
        # the repository would block Moonraker updates.
        cp "$SRCDIR/dragons-den/dragonsnest.cfg" "$NEST_FILE"
        echo "Copied dragonsnest.cfg to $NEST_DIR"
    fi
    fix_include
else
    echo "Config folder $CONFIG_PATH not found; copy dragons-den/dragonsnest.cfg yourself (use -c)."
fi

theme install

restart_services
echo
echo "Deployment check (files):"
check_deploy --offline || true
echo "After the restart, run '$0 -v' to check what Mainsail sees through Moonraker."
echo

if [ -f "$CONFIG_PATH/printer.cfg" ] && grep -qF "$NEST_INCLUDE" "$CONFIG_PATH/printer.cfg"; then
    echo "Dragons Den installed."
else
    echo "Dragons Den installed. Add $NEST_INCLUDE to printer.cfg."
fi
