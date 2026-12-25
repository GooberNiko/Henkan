"""Runs one Henkan function inside Wine (u2v/wine.py starts it with the Windows Python there).

    python.exe winjob.py job.json      {"module", "func", "kwargs", "result"}

What it prints goes to the log; what it returns (or the error it raised) goes to the result file.
"""
import importlib
import json
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def without_mfc():
    """pywinauto imports win32ui, only to take screenshots (never used here), and win32ui needs an MFC runtime
    that Wine does not have: an empty stand-in does."""
    try:
        import win32ui  # noqa: F401
    except ImportError:
        sys.modules['win32ui'] = types.ModuleType('win32ui')


def main(path):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace', line_buffering=True)
    with open(path, encoding='utf-8') as f:
        job = json.load(f)
    out, code = {}, 0
    try:
        without_mfc()
        fn = getattr(importlib.import_module(job['module']), job['func'])
        out['ok'] = fn(**job['kwargs'])
    except Exception as ex:                       # noqa: BLE001 - told to the Linux side
        import traceback
        out = {'error': str(ex), 'type': type(ex).__name__, 'trace': traceback.format_exc()}
        code = 1
    with open(job['result'], 'w', encoding='utf-8') as f:
        json.dump(out, f)
    sys.stdout.flush()
    os._exit(code)                                # pywinauto's threads can outlive the job


if __name__ == '__main__':
    main(sys.argv[1])
