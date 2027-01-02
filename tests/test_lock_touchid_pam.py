"""Verify Touch ID password re-arm wiring for Omarchy's lock screen PAM stack."""
import importlib.util
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
OVERLAY = ROOT / 'overlay'
HELPER = OVERLAY / 'usr/lib/omarchy-aurora/lock-touchid-pam'
HOOK = OVERLAY / 'usr/share/libalpm/hooks/91-omarchy-aurora-lock-touchid-pam.hook'

UPSTREAM_LOCK_PAM = (
    '#%PAM-1.0\n'
    'auth       required                    pam_faillock.so preauth silent deny=10 unlock_time=120\n'
    '-auth      [success=2 default=ignore]  pam_systemd_home.so\n'
    'auth       [success=1 default=bad]     pam_unix.so try_first_pass nullok\n'
    'auth       [default=die]               pam_faillock.so authfail deny=10 unlock_time=120\n'
    'auth       optional                    pam_permit.so\n'
    'auth       required                    pam_env.so\n'
    'auth       required                    pam_faillock.so authsucc\n'
    'account    include                     system-local-login\n'
)

EXPECTED_LOCK_PAM = (
    '#%PAM-1.0\n'
    'auth       required                    pam_faillock.so preauth silent deny=10 unlock_time=120\n'
    '-auth      [success=2 default=ignore]  pam_systemd_home.so\n'
    'auth       [success=1 default=bad]     pam_unix.so try_first_pass nullok\n'
    'auth       [default=die]               pam_faillock.so authfail deny=10 unlock_time=120\n'
    'auth       optional                    pam_permit.so\n'
    'auth       required                    pam_env.so\n'
    'auth       required                    pam_faillock.so authsucc\n'
    '# Touch ID (omarchy-aurora): an accepted password re-arms Touch ID.\n'
    '-auth      optional                    pam_aurora_touchid.so\n'
    'account    include                     system-local-login\n'
)

UPSTREAM_APPLY_LOCK = (
    '#!/bin/bash\n'
    'set -e\n'
    'as_root() { "$@"; }\n'
    'as_root tee /etc/pam.d/omarchy-lock-password >/dev/null <<\'EOF\'\n'
    + UPSTREAM_LOCK_PAM
    + 'EOF\n'
    'if [[ ${ENROLLED:-0} == 1 ]]; then\n'
    '  as_root tee /etc/pam.d/omarchy-lock-fingerprint >/dev/null <<\'EOF\'\n'
    '#%PAM-1.0\n'
    'auth       required                    pam_fprintd.so\n'
    'account    include                     system-local-login\n'
    'EOF\n'
    'fi\n'
)


def load_script(name):
    spec = importlib.util.spec_from_file_location(name.replace('-', '_'), ROOT / 'scripts' / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class LockTouchIdPamTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.pamd = self.base / 'pam.d'
        self.pamd.mkdir()
        self.state = self.base / 'state'
        self.lock_pam = self.pamd / 'omarchy-lock-password'
        self.marker = self.state / 'pam-lock-password-rearm'

    def run_helper(self, *args):
        env = dict(
            os.environ,
            OMARCHY_AURORA_PAM_DIR=str(self.pamd),
            OMARCHY_AURORA_STATE_DIR=str(self.state),
        )
        return subprocess.run(
            [str(HELPER), *args],
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )

    def test_helper_hook_and_image_contracts(self):
        self.assertTrue(os.access(HELPER, os.X_OK))
        hook = HOOK.read_text()
        self.assertIn('When = PostTransaction\n', hook)
        self.assertIn('Exec = /usr/lib/omarchy-aurora/lock-touchid-pam\n', hook)
        for target in (
            'Target = usr/bin/omarchy-apply-lock\n',
            'Target = usr/lib/security/pam_aurora_touchid.so\n',
            'Target = usr/lib/omarchy-aurora/lock-touchid-pam\n',
        ):
            self.assertIn(target, hook)
        hook_code = '\n'.join(
            line for line in hook.splitlines() if not line.lstrip().startswith('#')
        )
        helper_code = '\n'.join(
            line for line in HELPER.read_text().splitlines() if not line.lstrip().startswith('#')
        )
        self.assertNotIn('touchid-on', hook_code)
        self.assertNotIn('touchid-on', helper_code)
        self.assertIn('/usr/lib/omarchy-aurora/lock-touchid-pam', (ROOT / 'scripts/configure-root').read_text())
        self.assertIn('pam_aurora_touchid.so', (ROOT / 'scripts/check-image.py').read_text())
        self.assertIn('patch_lock_touchid_rearm(runtime)', (ROOT / 'scripts/prepare-runtime.py').read_text())

    def test_prepare_runtime_patches_omarchy_apply_lock_and_survives_reruns(self):
        prepare_runtime = load_script('prepare-runtime')
        runtime = self.base / 'runtime'
        apply_lock = runtime / 'bin/omarchy-apply-lock'
        apply_lock.parent.mkdir(parents=True)
        apply_lock.write_text(UPSTREAM_APPLY_LOCK)

        prepare_runtime.patch_lock_touchid_rearm(runtime)
        subprocess.run(['bash', '-n', str(apply_lock)], check=True)

        # Execute the patched script against a temp pam.d twice (fresh apply
        # and fingerprint enrollment re-run).
        runnable = self.base / 'omarchy-apply-lock'
        runnable.write_text(apply_lock.read_text().replace('/etc/pam.d', str(self.pamd)))
        runnable.chmod(0o755)

        for enrolled in ('0', '1'):
            subprocess.run(['bash', str(runnable)], env=dict(os.environ, ENROLLED=enrolled), check=True)
            self.assertEqual(self.lock_pam.read_text(), EXPECTED_LOCK_PAM)
            self.assertEqual(self.lock_pam.read_text().count('pam_aurora_touchid.so'), 1)

        fingerprint_pam = (self.pamd / 'omarchy-lock-fingerprint').read_text()
        self.assertNotIn('pam_aurora_touchid.so', fingerprint_pam)

        # Upstream drift in bin/omarchy-apply-lock fails packaging loudly.
        apply_lock.write_text('#!/bin/bash\nexit 0\n')
        with self.assertRaisesRegex(ValueError, 'upstream contract changed'):
            prepare_runtime.patch_lock_touchid_rearm(runtime)

    def test_existing_install_upgrade_matches_fresh_apply_and_preserves_mode(self):
        if sys.platform != 'linux':
            self.skipTest('lock-touchid-pam uses GNU coreutils --reference and -T')
        self.lock_pam.write_text(UPSTREAM_LOCK_PAM)
        os.chmod(self.lock_pam, 0o640)

        res = self.run_helper()
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stderr, '')
        self.assertEqual(self.lock_pam.read_text(), EXPECTED_LOCK_PAM)
        self.assertEqual(stat.S_IMODE(self.lock_pam.stat().st_mode), 0o640)
        self.assertTrue(self.marker.is_file())
        self.assertEqual([p.name for p in self.pamd.iterdir()], ['omarchy-lock-password'])

    def test_idempotent_on_repeated_runs_and_preexisting_manual_entry(self):
        if sys.platform != 'linux':
            self.skipTest('lock-touchid-pam uses GNU coreutils --reference and -T')
        self.lock_pam.write_text(UPSTREAM_LOCK_PAM)
        res1 = self.run_helper()
        self.assertEqual(res1.returncode, 0, res1.stderr)
        inode_after_first = self.lock_pam.stat().st_ino

        res2 = self.run_helper()
        self.assertEqual(res2.returncode, 0, res2.stderr)
        self.assertEqual(res2.stderr, '')
        self.assertEqual(self.lock_pam.read_text(), EXPECTED_LOCK_PAM)
        self.assertEqual(self.lock_pam.stat().st_ino, inode_after_first)

        # Existing manual entry (without marker) is kept without duplication.
        self.marker.unlink()
        manual = UPSTREAM_LOCK_PAM.replace(
            'account    include                     system-local-login\n',
            '-auth optional pam_aurora_touchid.so\n'
            'account    include                     system-local-login\n',
        )
        self.lock_pam.write_text(manual)
        res3 = self.run_helper()
        self.assertEqual(res3.returncode, 0, res3.stderr)
        self.assertEqual(self.lock_pam.read_text(), manual)
        self.assertEqual(self.lock_pam.read_text().count('pam_aurora_touchid.so'), 1)
        self.assertTrue(self.marker.is_file())

    def test_preserves_owner_removal_and_comment_out(self):
        if sys.platform != 'linux':
            self.skipTest('lock-touchid-pam uses GNU coreutils --reference and -T')
        self.lock_pam.write_text(UPSTREAM_LOCK_PAM)
        self.assertEqual(self.run_helper().returncode, 0)
        self.assertTrue(self.marker.is_file())

        # Owner removes the line after upgrade: later runs leave it removed.
        self.lock_pam.write_text(UPSTREAM_LOCK_PAM)
        res = self.run_helper()
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stderr, '')
        self.assertEqual(self.lock_pam.read_text(), UPSTREAM_LOCK_PAM)

        # Even before any marker exists, a commented-out line is respected.
        self.marker.unlink()
        commented = UPSTREAM_LOCK_PAM.replace(
            'account    include                     system-local-login\n',
            '# -auth optional pam_aurora_touchid.so\n'
            'account    include                     system-local-login\n',
        )
        self.lock_pam.write_text(commented)
        res2 = self.run_helper()
        self.assertEqual(res2.returncode, 0, res2.stderr)
        self.assertEqual(self.lock_pam.read_text(), commented)
        self.assertTrue(self.marker.is_file())

    def test_missing_file_is_noop_without_creating_marker(self):
        if sys.platform != 'linux':
            self.skipTest('lock-touchid-pam uses GNU coreutils --reference and -T')
        self.assertFalse(self.lock_pam.exists())
        res = self.run_helper()
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stderr, '')
        self.assertFalse(self.marker.exists())

        # Once omarchy-apply-lock later creates an unpatched file, upgrading works.
        self.lock_pam.write_text(UPSTREAM_LOCK_PAM)
        res2 = self.run_helper()
        self.assertEqual(res2.returncode, 0, res2.stderr)
        self.assertEqual(self.lock_pam.read_text(), EXPECTED_LOCK_PAM)
        self.assertTrue(self.marker.is_file())

    def test_tuned_faillock_and_no_trailing_newline_upgrade_cleanly(self):
        if sys.platform != 'linux':
            self.skipTest('lock-touchid-pam uses GNU coreutils --reference and -T')
        tuned = (
            '#%PAM-1.0\n'
            'auth       required   pam_faillock.so preauth silent deny=5 unlock_time=300\n'
            'auth       [success=1 default=bad]  pam_unix.so try_first_pass nullok\n'
            'auth       [default=die]            pam_faillock.so authfail deny=5 unlock_time=300\n'
            'auth       optional                 pam_permit.so\n'
            'auth       required                 /usr/lib/security/pam_faillock.so silent authsucc deny=5\n'
            'account    include                  system-local-login'
        )
        self.lock_pam.write_text(tuned)
        res = self.run_helper()
        self.assertEqual(res.returncode, 0, res.stderr)
        lines = self.lock_pam.read_text().splitlines()
        succ_idx = lines.index('auth       required                 /usr/lib/security/pam_faillock.so silent authsucc deny=5')
        self.assertEqual(lines[succ_idx + 1], '# Touch ID (omarchy-aurora): an accepted password re-arms Touch ID.')
        self.assertEqual(lines[succ_idx + 2], '-auth      optional                    pam_aurora_touchid.so')
        self.assertEqual(lines[succ_idx + 3], 'account    include                  system-local-login')

    def test_customized_or_unsafe_stacks_are_left_untouched(self):
        if sys.platform != 'linux':
            self.skipTest('lock-touchid-pam uses GNU coreutils --reference and -T')
        cases = {
            'extra_factor_after_authsucc': UPSTREAM_LOCK_PAM.replace(
                'account    include                     system-local-login\n',
                'auth       required                    pam_u2f.so\n'
                'account    include                     system-local-login\n',
            ),
            'includes_system_auth': (
                '#%PAM-1.0\n'
                'auth       include                     system-auth\n'
                'account    include                     system-local-login\n'
            ),
            'substacks_system_local_login': (
                '#%PAM-1.0\n'
                'auth       substack                    system-local-login\n'
                'account    include                     system-local-login\n'
            ),
            'includes_system_auth_and_authsucc': (
                '#%PAM-1.0\n'
                'auth       include                     system-auth\n'
                'auth       required                    pam_faillock.so authsucc\n'
                'account    include                     system-local-login\n'
            ),
            'sufficient_authsucc': UPSTREAM_LOCK_PAM.replace(
                'auth       required                    pam_faillock.so authsucc\n',
                'auth       sufficient                  pam_faillock.so authsucc\n',
            ),
            'ambiguous_authsucc_authfail': UPSTREAM_LOCK_PAM.replace(
                'auth       required                    pam_faillock.so authsucc\n',
                'auth       required                    pam_faillock.so authsucc authfail\n',
            ),
            'line_continuation': UPSTREAM_LOCK_PAM.replace(
                'auth       required                    pam_faillock.so authsucc\n',
                'auth       required                    \\\n'
                '           pam_faillock.so authsucc\n',
            ),
            'empty_file': '',
            'commented_authsucc_only': (
                '#%PAM-1.0\n'
                '# auth required pam_faillock.so authsucc\n'
                'auth       required                    pam_unix.so\n'
            ),
        }
        for name, content in cases.items():
            with self.subTest(case=name):
                if self.marker.exists():
                    self.marker.unlink()
                if self.lock_pam.exists() or self.lock_pam.is_symlink():
                    self.lock_pam.unlink()
                self.lock_pam.write_text(content)
                res = self.run_helper()
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertIn('leaving', res.stderr)
                self.assertEqual(self.lock_pam.read_text(), content)
                self.assertFalse(self.marker.exists())
                self.assertEqual([p.name for p in self.pamd.iterdir()], ['omarchy-lock-password'])

        # Symlink target must never be replaced or modified.
        if self.marker.exists():
            self.marker.unlink()
        self.lock_pam.unlink()
        target = self.base / 'external-lock-pam'
        target.write_text(UPSTREAM_LOCK_PAM)
        self.lock_pam.symlink_to(target)
        res = self.run_helper()
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn('symlink', res.stderr)
        self.assertTrue(self.lock_pam.is_symlink())
        self.assertEqual(target.read_text(), UPSTREAM_LOCK_PAM)
        self.assertFalse(self.marker.exists())

    def test_non_touchid_safety_uses_leading_dash_and_optional(self):
        rearm_lines = [line for line in EXPECTED_LOCK_PAM.splitlines() if 'pam_aurora_touchid.so' in line]
        self.assertEqual(len(rearm_lines), 1)
        fields = rearm_lines[0].split()
        # Leading '-' silently skips when module is absent; 'optional' never
        # alters authentication outcome on Macs without Touch ID.
        self.assertEqual(fields, ['-auth', 'optional', 'pam_aurora_touchid.so'])

    def test_check_image_verifies_lock_pam_touchid_rearm(self):
        check_image = load_script('check-image')
        root = self.base / 'image-root'
        pam = root / 'etc/pam.d/omarchy-lock-password'
        with self.assertRaisesRegex(ValueError, 'incomplete Omarchy image'):
            check_image.check_lock_pam(root)

        pam.parent.mkdir(parents=True)
        pam.write_text(UPSTREAM_LOCK_PAM)
        with self.assertRaisesRegex(ValueError, 'Touch ID re-arm'):
            check_image.check_lock_pam(root)

        # Placed before pam_faillock.so authsucc must fail.
        pam.write_text(UPSTREAM_LOCK_PAM.replace(
            'auth       required                    pam_faillock.so authsucc\n',
            '-auth      optional                    pam_aurora_touchid.so\n'
            'auth       required                    pam_faillock.so authsucc\n',
        ))
        with self.assertRaisesRegex(ValueError, 'Touch ID re-arm'):
            check_image.check_lock_pam(root)

        # Non-optional or missing leading '-' must fail.
        pam.write_text(EXPECTED_LOCK_PAM.replace('-auth      optional', 'auth       required'))
        with self.assertRaisesRegex(ValueError, 'Touch ID re-arm'):
            check_image.check_lock_pam(root)

        # Extra auth rule after pam_aurora_touchid.so must fail.
        pam.write_text(EXPECTED_LOCK_PAM.replace(
            'account    include                     system-local-login\n',
            'auth       required                    pam_u2f.so\n'
            'account    include                     system-local-login\n',
        ))
        with self.assertRaisesRegex(ValueError, 'Touch ID re-arm'):
            check_image.check_lock_pam(root)

        pam.write_text(EXPECTED_LOCK_PAM)
        check_image.check_lock_pam(root)

    def test_rejects_unexpected_arguments(self):
        res = self.run_helper('--unexpected')
        self.assertEqual(res.returncode, 2)
        self.assertIn('usage:', res.stderr)


if __name__ == '__main__':
    unittest.main()
