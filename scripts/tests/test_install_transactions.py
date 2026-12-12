import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]


class InstallTransactions(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.home = self.base / 'home'
        self.home.mkdir()
        self.bin = self.base / 'bin'
        self.bin.mkdir()
        self.env = dict(os.environ, HOME=str(self.home), TEST_DIR=str(self.base),
                        PATH=f'{self.bin}:/usr/bin:/bin:/usr/sbin:/sbin')
        self.stub('plutil', 'exit 0')
        self.stub('launchctl', '''
case "$1" in
 print) [ ! -f "$TEST_DIR/unloaded" ] || exit 113 ;;
 bootout) [ ! -f "$TEST_DIR/bootout-fail" ] || exit 77 ;;
 bootstrap)
   echo bootstrap >> "$TEST_DIR/calls"
   [ ! -f "$TEST_DIR/bootstrap-fail" ] || {
     [ ! -f "$TEST_DIR/recovery-fail" ] && [ "$(wc -l < "$TEST_DIR/calls")" -gt 1 ] && exit 0
     exit 78
   } ;;
esac
''')

    def stub(self, name, body):
        path = self.bin / name
        path.write_text('#!/bin/sh\n' + body + '\n')
        path.chmod(0o755)

    def run_installer(self, script, *args):
        return subprocess.run(['sh' if '/integrations/' in str(script) else 'bash', str(script), *args],
                              env=self.env, capture_output=True, text=True)

    def test_launchd_transactions(self):
        for script, label in [('install-agent.sh', 'com.digimaga.quota-canvas'),
                              ('install-auto-update.sh', 'com.digimaga.quota-canvas-autoupdate')]:
            for scenario in ('unloaded', 'bootout-fail', 'bootstrap-fail', 'recovery-fail', 'uninstall'):
                with self.subTest(script=script, scenario=scenario):
                    for name in ('unloaded', 'bootout-fail', 'bootstrap-fail', 'recovery-fail', 'calls'):
                        (self.base / name).unlink(missing_ok=True)
                    directory = self.home / 'Library/LaunchAgents'
                    directory.mkdir(parents=True, exist_ok=True)
                    plist = directory / (label + '.plist')
                    plist.write_text('old definition')
                    if scenario != 'uninstall':
                        (self.base / scenario).touch()
                    if scenario == 'recovery-fail':
                        (self.base / 'bootstrap-fail').touch()
                    args = ('--uninstall',) if scenario in ('unloaded', 'bootout-fail', 'uninstall') else ()
                    result = self.run_installer(ROOT / 'scripts' / script, *args)
                    if scenario in ('unloaded', 'uninstall'):
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertFalse(plist.exists())
                    else:
                        self.assertNotEqual(result.returncode, 0)
                        self.assertEqual(plist.read_text(), 'old definition')
                    if scenario in ('bootstrap-fail', 'recovery-fail'):
                        self.assertEqual((self.base / 'calls').read_text().count('bootstrap'), 2)
                    if scenario == 'recovery-fail':
                        self.assertIn('recovery', result.stderr.lower())

    def test_reinstall_stop_and_query_failures_preserve_definition(self):
        for script, label in [('install-agent.sh', 'com.digimaga.quota-canvas'),
                              ('install-auto-update.sh', 'com.digimaga.quota-canvas-autoupdate')]:
            for failure in ('stop', 'query'):
                with self.subTest(script=script, failure=failure):
                    directory = self.home / 'Library/LaunchAgents'
                    directory.mkdir(parents=True, exist_ok=True)
                    plist = directory / (label + '.plist')
                    plist.write_text('old definition')
                    self.stub('launchctl', ('[ "$1" != bootout ] || exit 77' if failure == 'stop'
                                            else '[ "$1" != print ] || exit 1'))
                    result = self.run_installer(ROOT / 'scripts' / script)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(plist.read_text(), 'old definition')

    def test_integrations_copy_failure_preserves_old_files(self):
        for integration, names, dest in [
            ('pi', ['ds-gate-lease.ts', 'quota-guard.ts'], '.pi/agent/extensions'),
            ('opencode', ['quota-guard.js'], '.config/opencode/plugins'),
        ]:
            with self.subTest(integration=integration):
                directory = self.home / dest
                directory.mkdir(parents=True, exist_ok=True)
                for name in names:
                    (directory / name).write_text('old ' + name)
                self.stub('cp', '''
case "$*" in *quota-guard*) exit 76 ;; esac
exec /bin/cp "$@"
''')
                result = self.run_installer(ROOT / 'integrations' / integration / 'install.sh')
                self.assertNotEqual(result.returncode, 0)
                for name in names:
                    self.assertEqual((directory / name).read_text(), 'old ' + name)
                self.assertEqual(list(directory.glob('*.bak*')), [])

    def test_pi_second_switch_failure_restores_both_and_keeps_backups(self):
        directory = self.home / '.pi/agent/extensions'
        directory.mkdir(parents=True)
        names = ['ds-gate-lease.ts', 'quota-guard.ts']
        for name in names:
            (directory / name).write_text('old ' + name)
            (directory / (name + '.bak')).write_text('previous backup')
        self.stub('mv', """
case "$*" in *'.quota-install.'*'/quota-guard.ts '*) exit 75 ;; esac
exec /bin/mv "$@"
""")
        result = self.run_installer(ROOT / 'integrations/pi/install.sh')
        self.assertNotEqual(result.returncode, 0)
        for name in names:
            self.assertEqual((directory / name).read_text(), 'old ' + name)
            self.assertEqual((directory / (name + '.bak')).read_text(), 'previous backup')

    def test_integrations_success(self):
        for integration, names, dest in [
            ('pi', ['ds-gate-lease.ts', 'quota-guard.ts'], '.pi/agent/extensions'),
            ('opencode', ['quota-guard.js'], '.config/opencode/plugins'),
        ]:
            with self.subTest(integration=integration):
                directory = self.home / dest
                directory.mkdir(parents=True, exist_ok=True)
                for name in names:
                    (directory / name).write_text('old')
                result = self.run_installer(ROOT / 'integrations' / integration / 'install.sh')
                self.assertEqual(result.returncode, 0, result.stderr)
                for name in names:
                    self.assertEqual((directory / name).read_bytes(),
                                     (ROOT / 'integrations' / integration / name).read_bytes())
                    self.assertEqual((directory / (name + '.bak')).read_text(), 'old')


if __name__ == '__main__':
    unittest.main()
