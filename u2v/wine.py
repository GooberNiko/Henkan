"""Linux: run the Windows-only steps (the DBTool, DeepVocal ToolBox, a VOCALOID editor's install) in Wine.

Everything else in Henkan is plain Python and runs natively. For the DBTool there is a Wine prefix of
Henkan's own (~/.local/share/henkan/wine) with a Windows Python in it, and the very same automation code
that drives the DBTool on Windows runs there. "Hidden" means a virtual screen (Xvfb) instead of a hidden
Windows desktop. VOCALOID editors stay in whatever prefix they were installed in: the bank is installed
into that one.

    HENKAN_WINE          the wine program to use (default: wine from PATH)
    HENKAN_WINEPREFIX    another prefix for the DBTool
    HENKAN_EDITOR_PREFIX extra prefixes to look for VOCALOID editors in, separated by ":"
"""
import contextlib
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import zipfile

from . import osenv

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PREFIX = os.environ.get('HENKAN_WINEPREFIX') or os.path.join(osenv.data_dir(), 'wine')

# the python.org Windows build as a plain zip (their official NuGet package): nothing to install
WINPY_VERSION = '3.12.10'
WINPY_URL = 'https://api.nuget.org/v3-flatcontainer/python/%s/python.%s.nupkg' % (WINPY_VERSION, WINPY_VERSION)
WINPY_SHA256 = '0eb85c2dfccccf1b17352de4c397f69194035b7d37149eacc16f1147d93de3b8'
WINPY_DIR = os.path.join(osenv.data_dir(), 'winpython-' + WINPY_VERSION)
# pip on Linux skips pywinauto's Windows-only requirements, so they are all named here. Fixed versions: newer
# numpy (2.5) calls C runtime functions (crealf) that Wine 9 does not have, and crashes when imported.
# No comtypes: without it pywinauto leaves out its UI Automation half, which does not load in Wine (nor is it used)
WINPY_PACKAGES = ('numpy==1.26.4', 'pywinauto==0.6.9', 'pywin32==312', 'six==1.17.0')


class WineError(RuntimeError):
    pass


# ------------------------------------------------------------------ paths
def find_wine():
    w = os.environ.get('HENKAN_WINE')
    if w:
        return shutil.which(w)
    return shutil.which('wine') or shutil.which('wine64')


MIN_WINE = 10             # the DBTool crashes in Wine 9 when its folder windows close


def wine_version(exe=None):
    """(major, minor), or None when it does not say."""
    exe = exe or find_wine()
    if exe not in _VERSIONS:
        try:
            out = subprocess.run([exe, '--version'], capture_output=True, text=True, timeout=30).stdout
        except (OSError, subprocess.TimeoutExpired, TypeError):
            return None
        m = re.search(r'wine-(\d+)\.(\d+)', out)
        _VERSIONS[exe] = (int(m.group(1)), int(m.group(2))) if m else None
    return _VERSIONS[exe]


_VERSIONS = {}


def too_old():
    v = wine_version()
    return bool(v) and v[0] < MIN_WINE


def prefix_of(path):
    """The Wine prefix a file is in (the folder with drive_c), or None."""
    p = os.path.abspath(path)
    while p != os.path.dirname(p):
        if os.path.basename(p) == 'drive_c':
            return os.path.dirname(p)
        p = os.path.dirname(p)
    return None


def to_windows(path, prefix=None):
    """A Linux path as a Windows program sees it: C:\\… inside prefix's own drive_c, Z:\\… anywhere else."""
    p = os.path.abspath(path)
    own = prefix_of(p)
    if own and (prefix is None or os.path.realpath(own) == os.path.realpath(prefix)):
        rest = os.path.relpath(p, os.path.join(own, 'drive_c'))
        return 'C:\\' + ('' if rest == '.' else rest.replace('/', '\\'))
    return 'Z:' + p.replace('/', '\\')


def to_linux(path, prefix):
    """The way back: where C:\\… (in prefix) or Z:\\… is for Linux."""
    rest = path[3:].replace('\\', '/')
    return '/' + rest if path[:1].upper() == 'Z' else os.path.join(prefix, 'drive_c', rest)


def editor_prefixes():
    """Every Wine prefix a VOCALOID editor may be in: Wine's default, winetricks', Bottles', Lutris',
    PlayOnLinux's, and the ones named in WINEPREFIX / HENKAN_EDITOR_PREFIX."""
    home = os.path.expanduser('~')
    cands = [p for v in ('HENKAN_EDITOR_PREFIX', 'WINEPREFIX') for p in os.environ.get(v, '').split(':') if p]
    cands.append(os.path.join(home, '.wine'))
    for pat in ('.local/share/wineprefixes/*', '.local/share/bottles/bottles/*',
                '.var/app/com.usebottles.bottles/data/bottles/bottles/*', 'Games/*', '.PlayOnLinux/wineprefix/*'):
        cands += sorted(glob.glob(os.path.join(home, pat)))
    cands.append(PREFIX)
    out, seen = [], set()
    for p in cands:
        real = os.path.realpath(p)
        if real not in seen and os.path.isdir(os.path.join(p, 'drive_c')):
            seen.add(real)
            out.append(p)
    return out


def program_dirs(*names):
    """Existing folders called names[i] under any prefix's Program Files."""
    out = []
    for p in editor_prefixes():
        for pf in ('Program Files (x86)', 'Program Files'):
            for n in names:
                d = os.path.join(p, 'drive_c', pf, *n.split('\\'))
                if os.path.isdir(d):
                    out.append(d)
    return out


# ------------------------------------------------------------------ the registry, read from system.reg
_REG_CACHE = {}


def _unescape(s):
    s = re.sub(r'\\x([0-9a-fA-F]{1,4})', lambda m: chr(int(m.group(1), 16)), s)
    return re.sub(r'\\(.)', r'\1', s)


def _parse_reg(text, want=('vocaloid', 'pocaloid')):
    """{key path in lower case, without wow6432node: (key path, {VALUE NAME: value})} for matching keys."""
    out, cur = {}, None
    for line in text.splitlines():
        if line.startswith('['):
            m = re.match(r'\[(.*)\]', line)
            key = m.group(1).replace('\\\\', '\\') if m else ''
            key = re.sub(r'(?i)^(software)\\wow6432node\\', r'\1\\', key)
            cur = None
            if any(w in key.lower() for w in want):
                cur = out.setdefault(key.lower(), (key, {}))[1]
        elif cur is not None:
            m = re.match(r'"((?:[^"\\]|\\.)*)"=(?:"((?:[^"\\]|\\.)*)"|dword:([0-9a-fA-F]+))', line)
            if m:
                cur[_unescape(m.group(1)).upper()] = (int(m.group(3), 16) if m.group(3) else
                                                      _unescape(m.group(2)))
    return out


def _reg(prefix):
    path = os.path.join(prefix, 'system.reg')
    try:
        stamp = os.stat(path).st_mtime_ns
        if _REG_CACHE.get(path, (None,))[0] != stamp:
            with open(path, encoding='utf-8', errors='replace') as f:
                _REG_CACHE[path] = (stamp, _parse_reg(f.read()))
    except OSError:
        return {}
    return _REG_CACHE[path][1]


def reg_children(key):
    """[(prefix, sub key name, {VALUE NAME: value})] right below HKLM\\key, over every prefix."""
    base = re.sub(r'(?i)^HKLM\\', '', key).lower() + '\\'
    out = []
    for p in editor_prefixes():
        kids = {}
        for low, (full, vals) in _reg(p).items():
            if low.startswith(base):              # a key without values is only written as part of longer ones
                name, _, deeper = full[len(base):].partition('\\')
                if not deeper or name.lower() not in kids:
                    kids[name.lower()] = (p, name, {} if deeper else vals)
        out += kids.values()
    return out


# ------------------------------------------------------------------ running things in Wine
def _env(prefix):
    env = dict(os.environ, WINEPREFIX=prefix)
    env.setdefault('WINEDEBUG', '-all')
    # no "install Mono / Gecko?" windows: nothing Henkan runs needs them
    env.setdefault('WINEDLLOVERRIDES', 'mscoree,mshtml=')
    for k in ('PYTHONHOME', 'PYTHONPATH', 'VIRTUAL_ENV'):
        env.pop(k, None)
    if prefix == PREFIX:
        env['WINEARCH'] = 'win64'
    return env


def _has_screen():
    return bool(os.environ.get('DISPLAY'))


def _virtual(cmd):
    return [shutil.which('xvfb-run'), '-a', '-s', '-screen 0 1280x1024x24'] + cmd


def stop_prefix(prefix=None):
    """End every program in a prefix (default: Henkan's own)."""
    prefix = prefix or PREFIX
    wine = find_wine()
    beside = os.path.join(os.path.dirname(os.path.realpath(wine)), 'wineserver') if wine else ''
    server = beside if os.path.isfile(beside) else shutil.which('wineserver')     # the one of the Wine in use
    if not server:                                # Debian keeps it out of PATH
        hits = glob.glob('/usr/lib/wine/wineserver*') + glob.glob('/usr/lib/*/wine/wineserver*')
        server = sorted(hits)[0] if hits else None
    if server and os.path.isdir(prefix):
        for arg in ('-k', '-w'):
            try:
                subprocess.run([server, arg], env=_env(prefix), capture_output=True, timeout=30)
            except (OSError, subprocess.TimeoutExpired):
                return


def run(cmd, prefix=None, log=None, virtual=False, extra_env=None):
    """Run a Windows program in a prefix and wait. Returns (exit code, output); log gets it line by line."""
    wine = find_wine()
    if not wine:
        raise WineError(NO_WINE)
    prefix = prefix or PREFIX
    full = [wine] + list(cmd)
    if virtual and shutil.which('xvfb-run'):
        full = _virtual(full)
    env = _env(prefix)
    env.update(extra_env or {})
    p = subprocess.Popen(full, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace')
    out = []

    def read():
        try:
            for line in p.stdout:
                line = line.rstrip('\r\n')
                out.append(line)
                if log and line.strip():
                    log(line)
        except ValueError:                        # closed below
            pass
    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    try:
        code = p.wait()
        # not "until the end of the output": Wine's services inherit the pipe and keep it open for good
        reader.join(2)
        return code, '\n'.join(out)
    finally:
        if p.poll() is None:
            p.kill()


NO_WINE = ('Wine is not installed: the DBTool is a Windows program and needs it. Run  bash install.sh  in the '
           'Henkan folder.')


# ------------------------------------------------------------------ setting it up
def winpy_exe():
    return os.path.join(WINPY_DIR, 'python.exe')


def winpy_missing():
    """What the Windows Python in Wine still lacks (empty: ready)."""
    if not os.path.isfile(winpy_exe()):
        return ['Python for Windows']
    site = os.path.join(WINPY_DIR, 'Lib', 'site-packages')
    return [m for m, probe in (('numpy', 'numpy/__init__.py'), ('pywinauto', 'pywinauto/__init__.py'),
                               ('pywin32', 'win32/win32gui.pyd'))
            if not os.path.exists(os.path.join(site, probe))]


def prefix_ready():
    return os.path.isfile(os.path.join(PREFIX, 'system.reg')) and \
        os.path.isdir(os.path.join(PREFIX, 'drive_c', 'windows', 'syswow64'))


def vcredist_ready():
    return bool(glob.glob(os.path.join(glob.escape(PREFIX), 'drive_c', 'windows', 'winsxs', 'manifests',
                                       'x86_microsoft.vc90.mfc_*')))


def make_prefix(log=print):
    if prefix_ready():
        return True
    if not find_wine():
        log(NO_WINE)
        return False
    os.makedirs(PREFIX, exist_ok=True)
    log('making a Wine setup for the DBTool in %s (a minute)' % PREFIX)
    code, out = run(['wineboot', '-i'], virtual=True)
    stop_prefix()
    if not prefix_ready():
        log(out[-1500:])
        log('Wine could not make it (exit %s). The DBTool is a 32-bit program: on Debian and Ubuntu Wine needs '
            'the wine32 package for it (install.sh installs it).' % code)
        return False
    return True


def install_winpy(log=print):
    """The Windows Python and its packages. The packages are unpacked by the pip of the Linux Python, which
    is quicker than running pip inside Wine."""
    from . import setup_checks
    if not os.path.isfile(winpy_exe()):
        os.makedirs(os.path.dirname(WINPY_DIR), exist_ok=True)
        with tempfile.TemporaryDirectory(dir=os.path.dirname(WINPY_DIR)) as tmp:
            pkg = os.path.join(tmp, 'python.nupkg')
            setup_checks.download(WINPY_URL, pkg, log)
            with open(pkg, 'rb') as f:
                got = hashlib.sha256(f.read()).hexdigest()
            if got != WINPY_SHA256:
                log('the Windows Python download is damaged (checksum %s): try again' % got)
                return False
            with zipfile.ZipFile(pkg) as z:
                z.extractall(tmp, [n for n in z.namelist() if n.startswith('tools/')])
            shutil.rmtree(WINPY_DIR, ignore_errors=True)
            os.rename(os.path.join(tmp, 'tools'), WINPY_DIR)
    if winpy_missing():
        code, _ = setup_checks._run(
            [sys.executable, '-m', 'pip', 'install', '--disable-pip-version-check', '--upgrade', '--no-deps',
             '--only-binary', ':all:', '--platform', 'win_amd64', '--implementation', 'cp', '--python-version',
             '.'.join(WINPY_VERSION.split('.')[:2]), '--target', os.path.join(WINPY_DIR, 'Lib', 'site-packages')]
            + list(WINPY_PACKAGES), log)
        if code != 0:
            return False
    return not winpy_missing()


def install_vcredist(log=print):
    """The VC++ 2008 runtime the DBTool needs, into Henkan's prefix."""
    from . import setup_checks
    if not make_prefix(log):
        return False
    with tempfile.TemporaryDirectory() as tmp:
        exe = os.path.join(tmp, 'vcredist_2008_x86.exe')
        setup_checks.download(setup_checks.VCREDIST_URL, exe, log)
        code, out = run([to_windows(exe), '/q'], virtual=True)
    stop_prefix()
    if not vcredist_ready():
        log(out[-1500:])
        log('the VC++ 2008 runtime did not install (exit %s)' % code)
    return vcredist_ready()


def missing():
    """What still stands between this PC and a DBTool build, in words (empty: ready)."""
    if not find_wine():
        return ['Wine']
    if too_old():
        return ['Wine %d or newer (this is %d.%d)' % ((MIN_WINE,) + wine_version())]
    out = [] if prefix_ready() else ["Henkan's Wine setup"]
    return out + winpy_missing() + ([] if vcredist_ready() else ['VC++ 2008 runtime'])


# ------------------------------------------------------------------ Henkan's own functions, inside Wine
@contextlib.contextmanager
def _only_one():
    """One Wine job at a time: a second one would close the first one's programs."""
    import fcntl
    os.makedirs(osenv.data_dir(), exist_ok=True)
    with open(os.path.join(osenv.data_dir(), 'lock'), 'w') as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise WineError('another Henkan build is running in Wine: wait for it to finish') from None
        yield


def call(module, func, kwargs, log=print, hidden=True, errors=None):
    """u2v.<module>.<func>(**kwargs) run by the Windows Python in Wine. errors: {exception name: class} to
    raise here for what was raised there. hidden: on a virtual screen."""
    errors = errors or {}
    base = errors.get('', WineError)
    lack = missing()
    if lack:
        raise base('%s missing. Run  bash install.sh  in the Henkan folder: it sets up what the DBTool needs '
                   'on Linux.' % ', '.join(lack))
    if hidden and not shutil.which('xvfb-run'):
        log('no Xvfb (virtual screen) here: the program runs where you can see it')
        hidden = False
    if not hidden and not _has_screen():
        raise base('there is no screen to show the program on (DISPLAY is not set) and no Xvfb to hide it on')
    with _only_one(), tempfile.TemporaryDirectory(prefix='henkan_') as tmp:
        job, res = os.path.join(tmp, 'job.json'), os.path.join(tmp, 'result.json')
        with open(job, 'w', encoding='utf-8') as f:
            json.dump({'module': 'u2v.' + module, 'func': func, 'kwargs': kwargs, 'result': to_windows(res)}, f)
        stop_prefix()                             # a leftover program would keep the old screen
        try:
            code, out = run([winpy_exe(), '-I', '-u', to_windows(os.path.join(ROOT, 'u2v', 'winjob.py')),
                             to_windows(job)], log=log, virtual=hidden,
                            extra_env={'HENKAN_WINE_JOB': '1', 'HENKAN_VIRTUAL_SCREEN': '1' if hidden else ''})
        finally:
            stop_prefix()
        try:
            with open(res, encoding='utf-8') as f:
                got = json.load(f)
        except (OSError, ValueError):
            raise base('the Windows part ended without an answer (exit %s). %s' % (code, out[-400:].strip())) \
                from None
    if 'error' in got:
        if got['type'] not in errors:
            log(got['trace'])
        raise errors.get(got['type'], base)(got['error'])
    return got['ok']


def run_bat(bat, prefix, log=print):
    """Run one of the generated install scripts in the prefix the editor lives in (Wine asks for no
    administrator rights)."""
    code, out = run(['cmd', '/q', '/c', to_windows(bat, prefix)], prefix=prefix, log=log)
    return code == 0
