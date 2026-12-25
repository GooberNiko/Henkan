#!/usr/bin/env bash
# Set Henkan up on Linux:  bash install.sh
#
# Installs what is missing with your distribution's package manager (it asks before using sudo): Python with
# tkinter, Wine (the DBTool is a Windows program), Xvfb (the invisible screen it runs on) and a Japanese font.
# Then it makes a Python environment in .venv and opens Henkan Setup, which prepares Wine and finds the devkit.
#
#   bash install.sh --yes       no questions, no window
#   bash install.sh --no-wine   only convert / pack / export: no Wine, so no DBTool builds
#   bash install.sh --check     say what is there and what is missing
#   bash install.sh --system    only the system packages (Henkan Setup uses this)
set -u
cd "$(dirname "$(readlink -f "$0")")" || exit 1

yes=0 wine=1 check=0 system=0
for a in "$@"; do
    case "$a" in
        --yes|-y) yes=1 ;;
        --no-wine) wine=0 ;;
        --check) check=1 ;;
        --system) system=1 ;;
        -h|--help) sed -n '2,12s/^# \{0,1\}//p' "$0"; exit 0 ;;
        *) echo "unknown option: $a (try --help)"; exit 2 ;;
    esac
done

say() { printf '\n== %s\n' "$*"; }
have() { command -v "$1" >/dev/null 2>&1; }

if [ "$(id -u)" = 0 ] && [ "$system" = 0 ] && [ "$check" = 0 ]; then
    echo "Run this as yourself, not with sudo: it asks for your password when it needs it."
    exit 1
fi

py_ok() { have python3 && python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))'; }

# The DBTool crashes in Wine 9 (Ubuntu 24.04's own) and works in Wine 10 and newer.
wine_major() { { wine --version || wine64 --version; } 2>/dev/null | sed -n 's/^wine-\([0-9]*\).*/\1/p' | head -1; }

# the 32-bit half of Wine: a package of its own on Debian and Ubuntu, part of Wine elsewhere
wine_ok() {
    have wine || have wine64 || return 1
    v="$(wine_major)"
    [ "${v:-0}" -ge 10 ] || return 1
    if have dpkg && [ ! -x /opt/wine-stable/bin/wine ]; then
        dpkg -l 'wine*32*' 'wine-*-i386*' 2>/dev/null | grep -q '^ii'
    fi
}

# the distribution's own Wine when it is new enough, else WineHQ's (the Wine project's own packages)
apt_wine_major() { apt-cache policy wine 2>/dev/null | sed -n 's/^ *Candidate: \([0-9]*\)\..*/\1/p'; }
winehq_needed() {
    have apt-get || return 1
    v="$(apt_wine_major)"
    # not known before the first "apt update": decided again after it
    [ -n "$v" ] && [ "$v" -lt 10 ]
}
winehq_note() {
    have apt-get && [ -z "$(apt_wine_major)" ] && echo " (from winehq.org if this system only has an older one)"
    winehq_needed && echo " (this system only has Wine $(apt_wine_major): adds the winehq.org package source)"
}

missing_tools() {
    py_ok || echo "Python 3.10+"
    py_ok && { python3 -c 'import tkinter' 2>/dev/null || echo "tkinter"; }
    py_ok && { python3 -c 'import venv, ensurepip' 2>/dev/null || echo "Python venv"; }
    if [ "$wine" = 1 ]; then
        wine_ok || echo "Wine 10 or newer, with 32-bit support$(winehq_note)"
        have xvfb-run || echo "Xvfb"
    fi
}

as_root() {
    if [ "$(id -u)" = 0 ]; then "$@"
    elif have sudo && { [ -t 0 ] || sudo -n true 2>/dev/null; }; then sudo "$@"
    elif have pkexec && [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; then pkexec "$@"
    else echo "This needs administrator rights, and neither sudo nor pkexec can ask here."; return 1
    fi
}

system_packages() {
    if have apt-get; then
        pk="python3 python3-venv python3-tk fonts-noto-cjk"
        [ "$wine" = 1 ] && pk="$pk xvfb xauth"
        # one administrator prompt for all of it
        # shellcheck disable=SC2016
        as_root sh -c 'wine=$1; shift
            if [ "$wine" = 1 ] && ! dpkg --print-foreign-architectures | grep -qx i386; then
                dpkg --add-architecture i386
            fi
            apt-get update || exit 1
            export DEBIAN_FRONTEND=noninteractive
            apt-get install -y "$@" || exit 1
            [ "$wine" = 1 ] || exit 0
            v="$(apt-cache policy wine | sed -n "s/^ *Candidate: \([0-9]*\)\..*/\1/p")"
            if [ "${v:-0}" -ge 10 ]; then
                apt-get install -y wine wine64 wine32:i386
                exit
            fi
            # Wine here is too old for the DBTool: the Wine project has its own packages
            . /etc/os-release
            case "$ID ${ID_LIKE:-}" in
                *ubuntu*) os=ubuntu; code="${UBUNTU_CODENAME:-$VERSION_CODENAME}" ;;
                *) os=debian; code="${DEBIAN_CODENAME:-$VERSION_CODENAME}" ;;
            esac
            url=https://dl.winehq.org/wine-builds
            echo "adding the WineHQ package source ($url, $os $code)"
            apt-get install -y ca-certificates wget || exit 1
            mkdir -p /etc/apt/keyrings
            wget -qO /etc/apt/keyrings/winehq-archive.key "$url/winehq.key" &&
                wget -qO "/etc/apt/sources.list.d/winehq-$code.sources" "$url/$os/dists/$code/winehq-$code.sources" || {
                rm -f "/etc/apt/sources.list.d/winehq-$code.sources"
                echo "WineHQ has no packages for $os $code: install Wine 10 or newer yourself"; exit 1; }
            apt-get update && apt-get install -y --install-recommends winehq-stable' sh "$wine" $pk
    elif have dnf; then
        pk="python3 python3-tkinter google-noto-sans-cjk-fonts"
        [ "$wine" = 1 ] && pk="$pk wine xorg-x11-server-Xvfb"
        as_root dnf install -y $pk
    elif have pacman; then
        pk="python tk noto-fonts-cjk"
        [ "$wine" = 1 ] && pk="$pk wine xorg-server-xvfb"
        as_root pacman -S --needed --noconfirm $pk
    elif have zypper; then
        pk="python3 python3-tk google-noto-sans-cjk-fonts"
        [ "$wine" = 1 ] && pk="$pk wine xorg-x11-server-Xvfb xvfb-run"
        as_root zypper --non-interactive install $pk
    else
        echo "No apt, dnf, pacman or zypper here. Install these yourself, then run this again:"
        echo "  Python 3.10+ with tkinter and venv, Wine with 32-bit support, Xvfb (with xvfb-run)"
        return 1
    fi
}

if [ "$system" = 1 ]; then
    system_packages
    exit
fi

lack="$(missing_tools)"
if [ "$check" = 1 ]; then
    [ -n "$lack" ] && { echo "missing system packages:"; echo "$lack" | sed 's/^/  /'; }
    py_ok || exit 1
    py=python3
    [ -x .venv/bin/python ] && py=.venv/bin/python
    "$py" installer.py --check
    exit
fi

if [ -n "$lack" ]; then
    say "Henkan needs these system packages:"
    echo "$lack" | sed 's/^/  /'
    if [ "$yes" = 0 ]; then
        printf 'Install them now with your package manager? [Y/n] '
        read -r answer || answer=n
        case "$answer" in [nN]*) echo "Nothing was installed."; exit 1 ;; esac
    fi
    system_packages || { echo; echo "The packages did not install (see above)."; exit 1; }
    lack="$(missing_tools)"
    if [ -n "$lack" ]; then
        echo; echo "Still missing after that:"; echo "$lack" | sed 's/^/  /'
        py_ok || exit 1
        case "$lack" in *venv*) exit 1 ;; esac
        echo "Going on: converting works without Wine and Xvfb, building does not."
    fi
fi

say "Python environment (.venv)"
if ! .venv/bin/python -c 'import pip' 2>/dev/null; then
    python3 -m venv --clear .venv || exit 1
fi
.venv/bin/python -m pip install --disable-pip-version-check -q -r requirements.txt || {
    echo "Installing the Python packages failed (see above)."; exit 1; }
chmod +x henkan.sh 2>/dev/null

[ "$wine" = 0 ] && export HENKAN_NO_WINE=1
if [ "$yes" = 1 ] || [ -z "${DISPLAY:-}" ] || ! .venv/bin/python -c 'import tkinter' 2>/dev/null; then
    say "Henkan Setup"
    exec .venv/bin/python installer.py --yes
fi
say "Opening Henkan Setup..."
exec .venv/bin/python installer.py
