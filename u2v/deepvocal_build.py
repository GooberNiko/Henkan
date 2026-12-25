"""Drive DeepVocal ToolBox: build the models of an exported DeepVocal source, then the singer (needs
pywinauto; on Linux it runs in Wine). It runs on a hidden desktop like the DBTool, so the PC stays usable.

The steps, as a person does them: open the project (.dvtb), Function > Build Voice Bank, "Build Voice Model
Files" (the ToolBox asks where to save its log), then "Build Voice Bank" (asks again). Each step is done
when its log says End.
"""
import os
import re
import shutil
import sys
import time
import warnings

warnings.filterwarnings('ignore')        # pywinauto: a 32-bit target from 64-bit Python is fine here

TOOLBOX = r'C:\Program Files (x86)\DeepVocalToolBox\DeepVocalToolBox.exe'
DEEPVOCAL = r'C:\Program Files (x86)\DeepVocal'
if sys.platform != 'win32':
    from . import wine as _wine
    TOOLBOX = next((os.path.join(d, 'DeepVocalToolBox.exe') for d in _wine.program_dirs('DeepVocalToolBox')), '')
    DEEPVOCAL = next(iter(_wine.program_dirs('DeepVocal')), '')
CMD_BUILD_BANK = 32902                   # Function > Build Voice Bank
BTN_MODELS, BTN_BANK, CHK_OVERWRITE = 1097, 1103, 1118
EDIT_FILENAME = 1001                     # the file name box of the save dialog
IN_WINE = bool(os.environ.get('HENKAN_WINE_JOB'))
END = re.compile(r'-{5,}End ')


class ToolBoxError(RuntimeError):
    pass


class ToolBox:
    def __init__(self, exe, project, log=print, desktop=None):
        from pywinauto import Application
        warnings.simplefilter('ignore')              # pywinauto turns its 32-bit warning back on at import
        import win32con
        import win32gui
        self._gui, self._con, self.log = win32gui, win32con, log
        if not os.path.exists(exe):
            raise ToolBoxError('DeepVocal ToolBox not found at %s (--toolbox "...\\DeepVocalToolBox.exe")' % exe)
        cmd = '"%s" "%s"' % (exe, os.path.abspath(project))
        if desktop is None or desktop.path is None:
            self.app = Application(backend='win32').start(cmd, work_dir=os.path.dirname(exe))
        else:
            import win32process
            si = win32process.STARTUPINFO()
            si.lpDesktop = desktop.path
            _hp, _ht, pid, _tid = win32process.CreateProcess(None, cmd, None, None, False, 0, None,
                                                             os.path.dirname(exe), si)
            self.app = Application(backend='win32').connect(process=pid)
        self.main = self._wait(lambda: [w for w in self.app.windows() if w.class_name().startswith('Afx')
                                        and w.window_text().startswith('DeepVocal ToolBox')], 30,
                               'the ToolBox window')[0]

    def _wait(self, cond, timeout, what, poll=0.5):
        t = time.time()
        while time.time() - t < timeout:
            if not self.app.is_process_running():
                raise ToolBoxError('DeepVocal ToolBox closed while waiting for %s' % what)
            r = cond()
            if r:
                return r
            time.sleep(poll)
        raise ToolBoxError('timed out waiting for %s' % what)

    def _window(self, title, timeout=30):
        return self._wait(lambda: [w for w in self.app.windows() if w.window_text() == title
                                   and w.class_name() == '#32770'], timeout, '"%s"' % title)[0]

    def _press(self, dlg, ctrl_id):
        h = self._gui.GetDlgItem(dlg.handle, ctrl_id)
        self._gui.PostMessage(dlg.handle, self._con.WM_COMMAND, (self._con.BN_CLICKED << 16) | ctrl_id, h)

    def _save_log(self, path):
        """Answer the ToolBox's "Choose log file" save dialog with path."""
        dlg = self._window('Choose log file')

        def name_box():                          # Wine's save dialog numbers its boxes differently
            edits = [c for c in dlg.descendants() if c.class_name() == 'Edit' and c.is_visible()]
            return [c for c in edits if c.control_id() == EDIT_FILENAME] or (edits if IN_WINE else None)
        self._wait(name_box, 10, 'the log name box')[0].set_edit_text(os.path.normpath(path))
        self._gui.PostMessage(dlg.handle, self._con.WM_COMMAND, 1, 0)       # IDOK = Save
        self._wait(lambda: not self._gui.IsWindow(dlg.handle) or not dlg.is_visible(), 15, 'the log dialog to close')

    def _run_step(self, button, log_path, what, timeout, progress):
        if os.path.exists(log_path):
            os.remove(log_path)
        self._press(self.bank_dlg, button)
        self._save_log(log_path)
        t, last = time.time(), ''
        while time.time() - t < timeout:
            if not self.app.is_process_running():
                raise ToolBoxError('DeepVocal ToolBox closed during %s' % what)
            txt = _read(log_path)
            if END.search(txt[-300:]):
                break
            m = re.findall(r'\[(\d+)/(\d+)\]', txt[-400:])
            if m and m[-1] != last and progress:
                last = m[-1]
                if int(last[0]) % 25 == 0:
                    self.log('  %s/%s %s' % (last[0], last[1], what))
            time.sleep(2)
        else:
            raise ToolBoxError('%s did not finish in %d minutes' % (what, timeout // 60))
        for w in self.app.windows():         # the finished progress window
            if w.class_name() == '#32770' and w.window_text() in ('Build models', 'Build voice bank'):
                self._gui.PostMessage(w.handle, self._con.WM_CLOSE, 0, 0)
        time.sleep(1)
        return _read(log_path)

    def build(self, model_dir, singer_dir, log_dir, timeout=4 * 3600):
        self._gui.PostMessage(self.main.handle, self._con.WM_COMMAND, CMD_BUILD_BANK, 0)
        self.bank_dlg = self._window('Build Voice Bank')
        os.makedirs(singer_dir, exist_ok=True)       # the ToolBox can't create it ("File create failed")
        self.log('building the DeepVocal models (a few seconds each)...')
        models = self._run_step(BTN_MODELS, os.path.join(log_dir, 'build_models.txt'), 'models', timeout, True)
        self.log('building the singer...')
        bank = self._run_step(BTN_BANK, os.path.join(log_dir, 'build_bank.txt'), 'the singer', 1800, False)
        return models, bank

    def quit(self):
        try:
            self.app.kill()
        except Exception:                       # noqa: BLE001 - already gone
            pass


def _read(path):
    try:
        with open(path, encoding='utf-8', errors='replace') as f:
            return f.read()
    except OSError:
        return ''


def summarize(models_log, bank_log):
    ok = len(re.findall(r'>>\s*\.*OK', models_log))
    failed = re.findall(r'symbol=\s*(\S+)\s*>>\s*\.*Error\s*>\s*(.*)', models_log)
    missing = re.findall(r'symbol=\s*(\S+)\s+Model file not exists', bank_log)
    other = [ln.strip() for ln in bank_log.splitlines()
             if re.match(r'\s*\d+\s*\|', ln) and 'Model file not exists' not in ln]
    return ok, failed, missing, other


def build(exe, out, name, log=print, hidden=True, install=None):
    """Build the singer for an exported DeepVocal source folder out (deepvocal.export). With install (the
    DeepVocal folder), copy the finished singer into its singers folder. Returns the singer folder."""
    if sys.platform != 'win32':
        from . import wine
        if not os.path.isfile(exe or ''):
            raise ToolBoxError('DeepVocal ToolBox not found (--toolbox ".../DeepVocalToolBox.exe")')
        wine.call('deepvocal_build', 'build', {'exe': wine.to_windows(exe), 'out': wine.to_windows(out),
                                               'name': name, 'hidden': hidden},
                  log, hidden, {'': ToolBoxError, 'ToolBoxError': ToolBoxError})
        singer = os.path.join(out, name)
        if install:
            install_singer(singer, install, name, log)
        return singer
    project = os.path.join(out, name + '.dvtb')
    model_dir, singer = os.path.join(out, 'Voicedata'), os.path.join(out, name)

    def run(desktop):
        t = ToolBox(exe, project, log, desktop)
        try:
            return t.build(model_dir, singer, out)
        finally:
            t.quit()

    if hidden:
        from .dbtool_build import _on_hidden_desktop, NoHiddenDesktop
        try:
            models, bank = _on_hidden_desktop(run)
        except NoHiddenDesktop as ex:
            log('no hidden desktop for the ToolBox (%s): it runs where you can see it' % ex)
            models, bank = run(None)
    else:
        models, bank = run(None)
    ok, failed, missing, other = summarize(models, bank)
    log('DeepVocal models: %d built%s' % (ok, ', %d failed' % len(failed) if failed else ''))
    for sym, why in failed:
        log('  %s: %s' % (sym, why.strip()))
    if other or not os.path.exists(os.path.join(singer, 'voice.sksd')):
        raise ToolBoxError('the singer was not built: %s' % ('; '.join(other) or 'no voice.sksd'))
    heads = [m for m in missing if m.startswith('-')]
    rest = [m for m in missing if not m.startswith('-')]
    if rest:
        log('  samples DeepVocal knows that the bank has none for: %s' % ' '.join(rest))
    if heads:
        log('  (no phrase-start "-ka" samples: DeepVocal uses the plain ones there)')
    log('singer: %s' % singer)
    if install:
        install_singer(singer, install, name, log)
    return singer


def install_singer(singer, deepvocal, name, log=print):
    """Copy the singer folder into deepvocal/singers/name; under Program Files, Windows asks (UAC)."""
    dst = os.path.join(deepvocal, 'singers', name)
    try:
        if os.path.isdir(dst):
            shutil.rmtree(dst)
        shutil.copytree(singer, dst)
    except PermissionError:
        if sys.platform != 'win32':
            raise ToolBoxError('no permission to write %s' % dst) from None
        import ctypes
        import subprocess
        log('the DeepVocal folder needs administrator rights: Windows will ask')
        args = '"%s" "%s" /MIR /NJH /NJS /NP /R:1 /W:1' % (os.path.normpath(singer), os.path.normpath(dst))
        rc = ctypes.windll.shell32.ShellExecuteW(None, 'runas', 'robocopy', args, None, 0)
        if rc <= 32:
            raise ToolBoxError('could not copy the singer into %s (permission refused)' % dst)
        t = time.time()
        while time.time() - t < 120 and not os.path.exists(os.path.join(dst, 'voice.sksd')):
            time.sleep(1)
        if not os.path.exists(os.path.join(dst, 'voice.sksd')):
            raise ToolBoxError('the singer did not arrive in %s' % dst)
        while time.time() - t < 300 and subprocess.run(
                ['tasklist', '/FI', 'IMAGENAME eq robocopy.exe'], capture_output=True, text=True,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)).stdout.count('robocopy'):
            time.sleep(1)                                        # SKC is large: let the copy finish
    log('installed: %s (restart DeepVocal)' % dst)
