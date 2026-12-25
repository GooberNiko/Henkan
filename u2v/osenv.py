"""The few things that differ between Windows and Linux: where settings live, opening a folder, ending a
running step. Standard library only (Henkan Setup uses it before anything is installed)."""
import os
import shutil
import signal
import subprocess
import sys

WINDOWS = sys.platform == 'win32'
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)


def config_dir(app='Henkan'):
    """%APPDATA%\\Henkan on Windows, ~/.config/Henkan elsewhere."""
    if WINDOWS:
        return os.path.join(os.environ.get('APPDATA', os.path.expanduser('~')), app)
    return os.path.join(os.environ.get('XDG_CONFIG_HOME') or os.path.expanduser('~/.config'), app)


def data_dir():
    """Where Henkan keeps its own Wine setup (not used on Windows)."""
    return os.path.join(os.environ.get('XDG_DATA_HOME') or os.path.expanduser('~/.local/share'), 'henkan')


def open_path(path):
    """Open a file or folder in the desktop's own program. False when there is nothing to open it with."""
    if WINDOWS:
        os.startfile(path)
        return True
    opener = shutil.which('xdg-open')
    if not opener:
        return False
    subprocess.Popen([opener, path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    return True


def new_group():
    """Popen arguments that let end_tree() end the step together with everything it started."""
    return {'creationflags': NO_WINDOW} if WINDOWS else {'start_new_session': True}


def end_tree(proc):
    """End a process started with new_group() and its children."""
    if WINDOWS:
        subprocess.run(['taskkill', '/T', '/F', '/PID', str(proc.pid)], capture_output=True,
                       creationflags=NO_WINDOW)
        return
    for sig, wait in ((signal.SIGTERM, 5), (signal.SIGKILL, 5)):
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            return
        try:
            proc.wait(wait)
            return
        except subprocess.TimeoutExpired:
            pass
