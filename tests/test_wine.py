"""The Linux side: paths, registry and desktop entry (these need no Wine, and run on Windows too)."""
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from u2v import compid, osenv, pack, setup_checks, wine  # noqa: E402

POSIX = os.name == 'posix'
CID = 'BKGHF5N5PSTN4KD6'
REG = r'''WINE REGISTRY Version 2
;; All keys relative to REGISTRY\\Machine

[Software\\Wow6432Node\\VOCALOID4\\DATABASE\\%s] 1700000000
#time=1da0
"BankName"="Teto \"T\" \x5909"
"INSTALLED"=dword:00000001
"PATH"="C:\\Program Files (x86)\\VoiceDB\\Teto"

[Software\\Wow6432Node\\VOCALOID4\\DATABASE\\%s\\KEYS] 1700000000
"default"="1"

[Software\\Microsoft\\Windows] 1700000000
"PATH"="nope"
''' % (CID, CID)


class Registry(unittest.TestCase):
    def test_values_and_escapes(self):
        keys = wine._parse_reg(REG)
        key, vals = keys['software\\vocaloid4\\database\\' + CID.lower()]
        self.assertTrue(key.endswith(CID))
        self.assertEqual(vals['BANKNAME'], 'Teto "T" 変')
        self.assertEqual(vals['INSTALLED'], 1)
        self.assertEqual(vals['PATH'], r'C:\Program Files (x86)\VoiceDB\Teto')

    def test_other_programs_are_left_out(self):
        self.assertFalse([k for k in wine._parse_reg(REG) if 'microsoft' in k])

    def test_children_are_direct_only(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, 'system.reg'), 'w', encoding='utf-8') as f:
                f.write(REG)
            with mock.patch.object(wine, 'editor_prefixes', return_value=[d]):
                got = wine.reg_children('HKLM\\SOFTWARE\\VOCALOID4\\DATABASE')
                self.assertEqual([n for _p, n, _v in got], [CID])
                # DATABASE itself has no values, so system.reg only names it inside longer keys
                self.assertEqual([n for _p, n, _v in wine.reg_children('SOFTWARE\\VOCALOID4')], ['DATABASE'])
                if POSIX:
                    self.assertIn(CID, compid.compids_in_use())
                    self.assertEqual(compid.registered_name(CID), 'Teto "T" 変')


@unittest.skipUnless(POSIX, 'Linux paths')
class Paths(unittest.TestCase):
    def test_to_windows(self):
        self.assertEqual(wine.to_windows('/home/a b/x.txt'), r'Z:\home\a b\x.txt')
        ed = '/home/a/.wine/drive_c/Program Files (x86)/VOCALOID4'
        self.assertEqual(wine.to_windows(ed), r'C:\Program Files (x86)\VOCALOID4')
        # another prefix's C: is not this one's
        self.assertTrue(wine.to_windows(ed, '/home/a/other').startswith('Z:\\'))

    def test_to_linux_and_back(self):
        for p in ('/home/a b/x.txt', '/p/drive_c/Program Files (x86)/VoiceDB'):
            self.assertEqual(wine.to_linux(wine.to_windows(p), '/p'), p)

    def test_prefix_of(self):
        self.assertEqual(wine.prefix_of('/h/.wine/drive_c/x/y'), '/h/.wine')
        self.assertIsNone(wine.prefix_of('/h/x/y'))

    def test_editor_in_a_prefix(self):
        with tempfile.TemporaryDirectory() as d:
            root = os.path.join(d, 'drive_c', 'Program Files (x86)', 'VOCALOID4', 'Editor')
            os.makedirs(root)
            open(os.path.join(root, 'VOCALOID4.exe'), 'w').close()
            with mock.patch.object(wine, 'editor_prefixes', return_value=[d]):
                eds = pack.find_editors()
            self.assertEqual([e['kind'] for e in eds], ['V4'])
            dest = pack.default_bank_dir(eds[0], 'Teto')
            self.assertEqual(pack._seen_by_windows(dest, eds[0]), r'C:\Program Files (x86)\VoiceDB\Teto')

    def test_settings_follow_xdg(self):
        with mock.patch.dict(os.environ, XDG_CONFIG_HOME='/cfg'):
            self.assertEqual(osenv.config_dir(), '/cfg/Henkan')

    def test_desktop_entry_quotes_odd_folders(self):
        with mock.patch.object(setup_checks, 'ROOT', '/a b/50% $x'):
            line = next(x for x in setup_checks.desktop_entry().splitlines() if x.startswith('Exec='))
        self.assertTrue(line.endswith(r'"/a b/50%% \\$x/gui.py"'), line)

    def test_end_tree_ends_the_children(self):
        p = subprocess.Popen(['sh', '-c', 'sleep 60 & echo $!; wait'], stdout=subprocess.PIPE, text=True,
                             **osenv.new_group())
        child = int(p.stdout.readline())
        osenv.end_tree(p)
        p.stdout.close()
        for _ in range(50):
            try:
                with open('/proc/%d/stat' % child) as f:
                    if f.read().rsplit(')', 1)[1].split()[0] == 'Z':
                        return
            except OSError:
                return
            time.sleep(0.05)
        self.fail('the child is still running')


class Words(unittest.TestCase):
    def test_missing_wine_is_explained(self):
        from u2v import explain
        self.assertIn('install.sh', explain.explain('error: ' + wine.NO_WINE)[1])


@unittest.skipUnless(POSIX, 'needs sh')
class Run(unittest.TestCase):
    def test_does_not_wait_for_what_stays_behind(self):
        """Wine's services keep the output pipe open after the program ended."""
        with mock.patch.object(wine, 'find_wine', return_value='/bin/sh'):
            t, lines = time.time(), []
            code, out = wine.run(['-c', 'echo hi; sleep 15 & exit 3'], prefix='/nowhere', log=lines.append)
        self.assertEqual((code, out, lines), (3, 'hi', ['hi']))
        self.assertLess(time.time() - t, 10)


class V3V2(unittest.TestCase):
    def test_imports_everywhere(self):
        from v3v2 import install, sources
        self.assertIsInstance(sources.installed(), list)
        if POSIX:
            with self.assertRaises(install.InstallError):
                install.install('/x', 'X', 0)


if __name__ == '__main__':
    unittest.main()
