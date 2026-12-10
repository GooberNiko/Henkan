#!/usr/bin/env python3
"""Henkan Setup: checks everything Henkan needs and installs what is missing, one button.

    python installer.py            the setup window
    python installer.py --check    print what is there and what is missing (exit 1 if something required is)
    python installer.py --yes      install everything missing without asking (no window)

"Install Henkan.bat" starts this (and installs Python first when the PC has none).
"""
import os
import queue
import subprocess
import sys
import threading

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
from u2v import setup_checks as S          # noqa: E402  (stdlib only: works before any pip install)


def cli(fix):
    res = S.run_checks()
    if fix:
        for key, name, _fn, fixer in S.CHECKS:
            st = res[key]
            if not st.ok and fixer and (st.required or key == 'shortcuts'):
                print('== %s: %s' % (name, st.text))
                fixer(print)
        res = S.run_checks()
    bad = False
    for key, name, _fn, _fix in S.CHECKS:
        st = res[key]
        mark = 'ok ' if st.ok else ('-  ' if not st.required else 'NO ')
        bad |= st.required and not st.ok
        print('%s %-18s %s' % (mark, name, st.text))
    print('\nHenkan is ready: double-click "Henkan GUI.bat" (or the Henkan shortcut).' if not bad else
          '\nSomething required is missing (NO above). Run "python installer.py" for the setup window.')
    return 1 if bad else 0


def window():
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    INK, ACCENT, GOOD, BAD, HINT = '#1d2230', '#ff4081', '#15803d', '#c2410c', '#6b7280'

    class Setup(tk.Tk):
        def __init__(self):
            super().__init__()
            self.title('Henkan Setup')
            self.geometry('820x640')
            self.minsize(700, 520)
            try:
                if sys.platform == 'win32':
                    self.iconbitmap(default=os.path.join(ROOT, 'assets', 'henkan.ico'))
            except tk.TclError:
                pass
            self.q = queue.Queue()
            self.busy = False
            style = ttk.Style(self)
            if 'vista' in style.theme_names():
                style.theme_use('vista')
            style.configure('Name.TLabel', font=('Segoe UI Semibold', 10))
            style.configure('Good.TLabel', foreground=GOOD, font=('Segoe UI', 10))
            style.configure('Bad.TLabel', foreground=BAD, font=('Segoe UI', 10))
            style.configure('Opt.TLabel', foreground=HINT, font=('Segoe UI', 10))
            style.configure('Go.TButton', font=('Segoe UI Semibold', 11), padding=(20, 8))

            head = tk.Frame(self, background=INK)
            head.pack(fill='x')
            try:
                self.logo = tk.PhotoImage(file=os.path.join(ROOT, 'assets', 'henkan_48.png'))
                tk.Label(head, image=self.logo, background=INK).pack(side='left', padx=(14, 10), pady=8)
            except tk.TclError:
                pass
            t = tk.Frame(head, background=INK)
            t.pack(side='left')
            tk.Label(t, text='Henkan Setup', background=INK, foreground='white',
                     font=('Segoe UI Semibold', 15)).pack(anchor='w')
            tk.Label(t, text='Everything Henkan needs, checked and installed for you.', background=INK,
                     foreground='#a7adbd', font=('Segoe UI', 9)).pack(anchor='w')

            body = ttk.Frame(self, padding=(18, 14, 18, 6))
            body.pack(fill='x')
            body.columnconfigure(1, weight=1)
            self.rows = {}
            for r, (key, name, _fn, fixer) in enumerate(S.CHECKS):
                ttk.Label(body, text=name, style='Name.TLabel', width=18).grid(row=r, column=0, sticky='nw',
                                                                               pady=4)
                lb = ttk.Label(body, text='checking…', style='Opt.TLabel', wraplength=520, justify='left')
                lb.grid(row=r, column=1, sticky='w', pady=4)
                btn = ttk.Button(body, text='Install' if fixer else 'Find it…',
                                 command=lambda k=key: self.fix_one(k))
                btn.grid(row=r, column=2, sticky='e', padx=(10, 0))
                btn.grid_remove()
                self.rows[key] = (lb, btn)

            bar = ttk.Frame(self, padding=(18, 4, 18, 8))
            bar.pack(fill='x')
            self.go = ttk.Button(bar, text='Install everything that is missing', style='Go.TButton',
                                 command=self.fix_all)
            self.go.pack(side='left')
            self.launch = ttk.Button(bar, text='Open Henkan', command=self.open_henkan)
            self.launch.pack(side='left', padx=10)
            ttk.Button(bar, text='Check again', command=self.refresh).pack(side='right')
            self.summary = ttk.Label(self, text='', padding=(18, 0, 18, 6), font=('Segoe UI', 10))
            self.summary.pack(fill='x')

            lf = ttk.Frame(self, padding=(18, 0, 18, 14))
            lf.pack(fill='both', expand=True)
            self.text = tk.Text(lf, height=10, wrap='word', font=('Consolas', 9), background='#1e1e1e',
                                foreground='#d4d4d4', relief='flat', padx=8, pady=6)
            sb = ttk.Scrollbar(lf, command=self.text.yview)
            self.text.configure(yscrollcommand=sb.set)
            sb.pack(side='right', fill='y')
            self.text.pack(fill='both', expand=True)
            self.after(100, self._pump)
            self.after(150, self.refresh)

        # thread-safe log: workers put lines, the Tk loop writes them
        def log(self, s):
            self.q.put(('log', s))

        def _pump(self):
            try:
                while True:
                    kind, val = self.q.get_nowait()
                    if kind == 'log':
                        self.text.insert('end', val + '\n')
                        self.text.see('end')
                    elif kind == 'done':
                        self.busy = False
                        self.go.configure(state='normal')
                        self.refresh()
                    elif kind == 'checks':
                        self._show(val)
            except queue.Empty:
                pass
            self.after(100, self._pump)

        def refresh(self):
            for lb, _btn in self.rows.values():
                lb.configure(text='checking…', style='Opt.TLabel')
            threading.Thread(target=lambda: self.q.put(('checks', S.run_checks())), daemon=True).start()

        def _show(self, res):
            self.res = res
            for key, _name, _fn, fixer in S.CHECKS:
                st, (lb, btn) = res[key], self.rows[key]
                glyph = '✔  ' if st.ok else ('○  ' if not st.required else '✘  ')
                lb.configure(text=glyph + st.text,
                             style='Good.TLabel' if st.ok else ('Opt.TLabel' if not st.required else 'Bad.TLabel'))
                if not st.ok and (fixer or key == 'devkit') and not self.busy:
                    btn.grid()
                else:
                    btn.grid_remove()
            missing = [n for k, n, _f, _x in S.CHECKS if res[k].required and not res[k].ok]
            if missing:
                self.summary.configure(text='Missing: %s.' % ', '.join(missing), foreground=BAD)
                self.launch.configure(state='disabled')
            else:
                self.summary.configure(text='Henkan is ready to go.', foreground=GOOD)
                self.launch.configure(state='normal')
            self.go.configure(state='disabled' if (self.busy or not [
                k for k, _n, _f, x in S.CHECKS if x and not res[k].ok]) else 'normal')

        def _work(self, keys):
            if self.busy:
                return
            self.busy = True
            self.go.configure(state='disabled')
            for _lb, btn in self.rows.values():
                btn.grid_remove()

            def job():
                try:
                    for key in keys:
                        name, fixer = next((n, x) for k, n, _f, x in S.CHECKS if k == key)
                        self.log('== %s' % name)
                        try:
                            ok = fixer(self.log)
                        except Exception as ex:          # noqa: BLE001 - say it, don't die
                            ok = False
                            self.log('failed: %s' % ex)
                        self.log('%s: %s' % (name, 'done' if ok else 'NOT done'))
                finally:
                    self.q.put(('done', None))
            threading.Thread(target=job, daemon=True).start()

        def fix_one(self, key):
            if key == 'devkit':
                self.pick_devkit()
                return
            self._work([key])

        def fix_all(self):
            res = getattr(self, 'res', None) or S.run_checks()
            keys = [k for k, _n, _f, x in S.CHECKS if x and not res[k].ok]
            if not res['devkit'].ok:
                messagebox.showinfo('Henkan Setup', 'One thing Setup cannot download: the VOCALOID3 developer '
                                    'kit (VocaloidDBTool3.exe). Press "Find it…" next to it and pick the file.',
                                    parent=self)
            self._work(keys)

        def pick_devkit(self):
            f = filedialog.askopenfilename(title='Where is VocaloidDBTool3.exe?', parent=self,
                                           filetypes=[('VocaloidDBTool3.exe', 'VocaloidDBTool3.exe'),
                                                      ('Programs', '*.exe')])
            if f:
                if os.path.basename(f).lower() != S.DBTOOL.lower():
                    messagebox.showwarning('Henkan Setup', 'That is not VocaloidDBTool3.exe.', parent=self)
                    return
                S.remember_dbtool(f)
                self.log('devkit: %s (Henkan will use this one)' % f)
                self.refresh()

        def open_henkan(self):
            subprocess.Popen([S.pythonw(), os.path.join(ROOT, 'gui.py')], cwd=ROOT,
                             creationflags=getattr(subprocess, 'DETACHED_PROCESS', 0))
            self.destroy()

    Setup().mainloop()
    return 0


def main(argv):
    if '--check' in argv:
        return cli(False)
    if '--yes' in argv:
        return cli(True)
    try:
        import tkinter  # noqa: F401
    except ImportError:
        print('This Python has no tkinter (the window toolkit). Reinstall Python from python.org with '
              '"tcl/tk and IDLE" ticked, or run:  python installer.py --yes')
        return cli(False)
    return window()


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
