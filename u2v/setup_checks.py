"""What Henkan needs on this PC, how to tell whether it is there, and how to get it.

Used by installer.py (the setup window / `python installer.py --check`) and by the GUI's Easy tab.
Every check returns a Status; a check with a fix can install what is missing.
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEVKIT_GUESS = os.path.dirname(ROOT)            # Henkan is meant to live inside the devkit folder
_APPDATA = os.environ.get('APPDATA', os.path.expanduser('~'))
SETTINGS = os.path.join(_APPDATA, 'Henkan', 'gui.json')

DBTOOL = 'VocaloidDBTool3.exe'
VCREDIST_URL = ('https://download.microsoft.com/download/5/D/8/5D8C65CB-C849-4025-8E95-C3966CAFD8AE/'
                'vcredist_x86.exe')          # VC++ 2008 SP1 x86 (MFC security update, 9.0.30729.6161)
PYTHON_URL = 'https://www.python.org/ftp/python/3.13.11/python-3.13.11-amd64.exe'

# import name -> pip name; win32gui comes with pywin32
PACKAGES = (('numpy', 'numpy'), ('pywinauto', 'pywinauto'), ('win32gui', 'pywin32'))
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)


class Status:
    def __init__(self, ok, text, fixable=False, required=True):
        self.ok, self.text, self.fixable, self.required = ok, text, fixable, required

    def __repr__(self):
        return '%s %s' % ('OK ' if self.ok else ('-- ' if not self.required else 'NO '), self.text)


# ------------------------------------------------------------------ settings (shared with the GUI)
def load_settings():
    try:
        with open(SETTINGS, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_setting(**kw):
    data = load_settings()
    data.update(kw)
    os.makedirs(os.path.dirname(SETTINGS), exist_ok=True)
    with open(SETTINGS, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=1)


# ------------------------------------------------------------------ python + packages
def check_python():
    v = sys.version_info
    if v < (3, 10):
        return Status(False, 'Python %d.%d is too old: Henkan needs 3.10 or newer (python.org)' % v[:2])
    bits = '64-bit' if sys.maxsize > 2 ** 32 else '32-bit'
    return Status(True, 'Python %d.%d.%d (%s)' % (v[0], v[1], v[2], bits))


def missing_packages():
    need = PACKAGES if sys.platform == 'win32' else PACKAGES[:1]
    return [pip for mod, pip in need if importlib.util.find_spec(mod) is None]


def check_packages():
    miss = missing_packages()
    if miss:
        return Status(False, 'missing: %s' % ', '.join(miss), fixable=True)
    return Status(True, 'numpy, pywinauto, pywin32 installed')


def _run(cmd, log):
    log('$ %s' % ' '.join(cmd))
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding='utf-8',
                         errors='replace', creationflags=NO_WINDOW)
    out = []
    for line in p.stdout:
        line = line.rstrip()
        if line:
            out.append(line)
            log(line)
    return p.wait(), '\n'.join(out)


def fix_packages(log=print):
    """pip install the requirements; for this user only when the Python folder is not writable."""
    py = sys.executable
    if importlib.util.find_spec('pip') is None:
        _run([py, '-m', 'ensurepip', '--upgrade'], log)
    req = os.path.join(ROOT, 'requirements.txt')
    code, out = _run([py, '-m', 'pip', 'install', '--disable-pip-version-check', '-r', req], log)
    if code != 0 and ('Permission' in out or 'Access is denied' in out or 'WinError 5' in out):
        code, out = _run([py, '-m', 'pip', 'install', '--disable-pip-version-check', '--user', '-r', req], log)
    importlib.invalidate_caches()
    return code == 0 and not missing_packages()


# ------------------------------------------------------------------ VC++ 2008 runtime (the DBTool's)
def vcredist_installed():
    """The DBTool is a 32-bit MFC 9.0 program: it needs the VC++ 2008 x86 runtime (CRT + MFC)."""
    if sys.platform != 'win32':
        return True
    import winreg
    for root in (r'SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall',
                 r'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall'):
        try:
            k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, root)
        except OSError:
            continue
        with k:
            for i in range(winreg.QueryInfoKey(k)[0]):
                try:
                    with winreg.OpenKey(k, winreg.EnumKey(k, i)) as sub:
                        name = str(winreg.QueryValueEx(sub, 'DisplayName')[0])
                except OSError:
                    continue
                if 'Visual C++ 2008' in name and 'x86' in name:
                    return True
    sxs = os.path.join(os.environ.get('WINDIR', r'C:\Windows'), 'WinSxS', 'Manifests')
    try:
        names = os.listdir(sxs)
    except OSError:
        return False
    return any(n.startswith('x86_microsoft.vc90.mfc_') for n in names)


def check_vcredist():
    if vcredist_installed():
        return Status(True, 'Microsoft Visual C++ 2008 runtime (x86) installed')
    return Status(False, 'Microsoft Visual C++ 2008 runtime (x86) missing: the DBTool cannot start without it',
                  fixable=True)


def download(url, dest, log=print):
    log('downloading %s' % url)
    req = urllib.request.Request(url, headers={'User-Agent': 'Henkan-installer'})
    with urllib.request.urlopen(req, timeout=60) as r, open(dest, 'wb') as f:
        total = int(r.headers.get('Content-Length') or 0)
        got, step = 0, 0
        while True:
            chunk = r.read(1 << 16)
            if not chunk:
                break
            f.write(chunk)
            got += len(chunk)
            if total and got * 10 // total > step:
                step = got * 10 // total
                log('  %d%%' % (step * 10))
    return dest


def run_elevated(exe, args, log=print):
    """Run exe with admin rights (Windows asks first) and wait. True when it finished with 0 (or 3010:
    done, restart wanted)."""
    ps = ("$p = Start-Process -FilePath '%s' -ArgumentList '%s' -Verb RunAs -Wait -PassThru; exit $p.ExitCode"
          % (exe.replace("'", "''"), args.replace("'", "''")))
    log('asking Windows for permission to run %s %s' % (os.path.basename(exe), args))
    r = subprocess.run(['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', ps],
                       capture_output=True, text=True, creationflags=NO_WINDOW)
    if r.returncode not in (0, 3010):
        log('it did not finish (exit %s)%s' % (r.returncode, ': ' + r.stderr.strip()[:300] if r.stderr.strip() else
                                               ' - was the Windows prompt answered No?'))
        return False
    return True


def fix_vcredist(log=print):
    dest = os.path.join(tempfile.gettempdir(), 'vcredist_2008_x86.exe')
    try:
        download(VCREDIST_URL, dest, log)
    except OSError as ex:
        log('download failed: %s. Get "Microsoft Visual C++ 2008 Redistributable (x86)" from microsoft.com '
            'by hand.' % ex)
        return False
    ok = run_elevated(dest, '/q', log) and vcredist_installed()
    log('VC++ 2008 runtime installed' if ok else 'VC++ 2008 runtime is still missing')
    return ok


# ------------------------------------------------------------------ the devkit
def _walk_find(top, name, depth):
    top = os.path.abspath(top)
    base = top.count(os.sep)
    for dp, dirs, files in os.walk(top):
        if name in files:
            return os.path.join(dp, name)
        if dp.count(os.sep) - base >= depth:
            dirs[:] = []
        else:
            dirs[:] = [d for d in dirs if not d.startswith(('.', '$')) and d not in ('node_modules', 'AppData')]
    return None


def find_dbtool(search=True):
    """VocaloidDBTool3.exe: the saved one, the folder Henkan sits in, then a look through the usual places."""
    cands = [load_settings().get('dbtool'), os.path.join(DEVKIT_GUESS, DBTOOL), os.path.join(ROOT, DBTOOL)]
    for c in cands:
        if c and os.path.isfile(c):
            return os.path.abspath(c)
    if not search:
        return None
    home = os.path.expanduser('~')
    for top, depth in ((os.path.join(home, 'Downloads'), 4), (os.path.join(home, 'Desktop'), 5),
                       (os.path.join(home, 'Documents'), 4), (r'C:\Program Files (x86)', 2),
                       (r'C:\Program Files', 2)):
        if os.path.isdir(top):
            hit = _walk_find(top, DBTOOL, depth)
            if hit:
                return hit
    return None


def check_devkit(search=True):
    exe = find_dbtool(search)
    if not exe:
        return Status(False, '%s not found. It comes with the VOCALOID3 developer kit (not included, not '
                             'downloadable here): press Find it… and pick it.' % DBTOOL)
    dicts = [d for d in ('Japanese Dictionary', 'English Dictionary')
             if os.path.isdir(os.path.join(os.path.dirname(exe), d))]
    return Status(True, '%s (%s)' % (exe, ', '.join(dicts) if dicts else 'no dictionary folders next to it!'))


def remember_dbtool(exe):
    save_setting(dbtool=os.path.abspath(exe))


# ------------------------------------------------------------------ editors (optional)
def check_editor():
    try:
        sys.path.insert(0, ROOT)
        from u2v import pack
        eds = pack.find_editors()
    except Exception:                                     # noqa: BLE001 - registry quirks: only a hint
        eds = []
    if eds:
        return Status(True, '%d VOCALOID editor(s): %s' % (len(eds), ', '.join(sorted({e['label'] for e in eds}))),
                      required=False)
    return Status(False, 'no VOCALOID editor found (you can still make banks; install them later)', required=False)


# ------------------------------------------------------------------ shortcuts
def _desktop():
    try:
        import ctypes
        from ctypes import wintypes
        buf = ctypes.create_unicode_buffer(wintypes.MAX_PATH)
        ctypes.windll.shell32.SHGetFolderPathW(None, 0x10, None, 0, buf)    # CSIDL_DESKTOPDIRECTORY
        if buf.value:
            return buf.value
    except (AttributeError, OSError):
        pass
    return os.path.join(os.path.expanduser('~'), 'Desktop')


def shortcut_paths():
    start = os.path.join(_APPDATA, 'Microsoft', 'Windows', 'Start Menu', 'Programs')
    return [os.path.join(_desktop(), 'Henkan.lnk'), os.path.join(start, 'Henkan.lnk')]


def check_shortcuts():
    if sys.platform != 'win32':
        return Status(True, 'not on Windows', required=False)
    have = [p for p in shortcut_paths() if os.path.exists(p)]
    if len(have) == 2:
        return Status(True, 'Desktop and Start menu shortcuts', required=False)
    return Status(False, 'no Desktop / Start menu shortcut yet', fixable=True, required=False)


def pythonw():
    w = os.path.join(os.path.dirname(sys.executable), 'pythonw.exe')
    return w if os.path.isfile(w) else sys.executable


def fix_shortcuts(log=print):
    ok = True
    for lnk in shortcut_paths():
        os.makedirs(os.path.dirname(lnk), exist_ok=True)
        ps = ("$s = (New-Object -ComObject WScript.Shell).CreateShortcut('{lnk}'); $s.TargetPath = '{exe}'; "
              "$s.Arguments = '\"{gui}\"'; $s.WorkingDirectory = '{root}'; $s.IconLocation = '{ico},0'; "
              "$s.Description = 'Henkan: UTAU voicebank to VOCALOID'; $s.Save()").format(
            lnk=lnk.replace("'", "''"), exe=pythonw().replace("'", "''"),
            gui=os.path.join(ROOT, 'gui.py').replace("'", "''"), root=ROOT.replace("'", "''"),
            ico=os.path.join(ROOT, 'assets', 'henkan.ico').replace("'", "''"))
        r = subprocess.run(['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', ps],
                           capture_output=True, text=True, creationflags=NO_WINDOW)
        if r.returncode == 0 and os.path.exists(lnk):
            log('shortcut: %s' % lnk)
        else:
            ok = False
            log('could not make %s: %s' % (lnk, r.stderr.strip()[:300]))
    return ok


# ------------------------------------------------------------------ all of it
CHECKS = (
    ('python', 'Python', check_python, None),
    ('packages', 'Python packages', check_packages, fix_packages),
    ('vcredist', 'VC++ 2008 runtime', check_vcredist, fix_vcredist),
    ('devkit', 'VOCALOID3 devkit', check_devkit, None),
    ('editor', 'VOCALOID editor', check_editor, None),
    ('shortcuts', 'Shortcuts', check_shortcuts, fix_shortcuts),
)


def run_checks(search=True):
    out = {}
    for key, _name, fn, _fix in CHECKS:
        try:
            out[key] = fn(search) if key == 'devkit' else fn()
        except Exception as ex:                           # noqa: BLE001 - a broken check must not stop setup
            out[key] = Status(False, 'could not check: %s' % ex)
    return out
