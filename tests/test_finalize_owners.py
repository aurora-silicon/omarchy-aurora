import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
FINALIZE = ROOT / 'overlay/usr/lib/omarchy-aurora/finalize-owners'


class FinalizeOwnersTests(unittest.TestCase):
    def run_finalize(self, base, home, skel):
        passwd = base / 'passwd'
        passwd.write_text(
            f'root:x:0:0:root:/root:/bin/bash\n'
            f'owner:x:1000:1000:Owner:{home}:/bin/bash\n'
            f'svc:x:1001:1001:Service:/var/empty:/usr/bin/nologin\n'
        )
        calls = base / 'calls.log'
        fake_bin = base / 'bin'
        fake_bin.mkdir(exist_ok=True)

        fake_id = fake_bin / 'id'
        fake_id.write_text('#!/bin/sh\necho 0\n')
        fake_id.chmod(0o755)

        runuser = fake_bin / 'runuser'
        runuser.write_text(
            '#!/bin/bash\n'
            'set -euo pipefail\n'
            'printf "runuser %s\\n" "$*" >> "$CALLS_LOG"\n'
            'shift 3\n'
            'exec "$@"\n'
        )
        runuser.chmod(0o755)

        provision = fake_bin / 'omarchy-provision-user'
        provision.write_text(
            '#!/bin/bash\n'
            'set -euo pipefail\n'
            'printf "provision %s %s\\n" "$USER" "$*" >> "$CALLS_LOG"\n'
        )
        provision.chmod(0o755)

        env = dict(
            os.environ,
            PATH=f'{fake_bin}{os.pathsep}{os.environ["PATH"]}',
            CALLS_LOG=str(calls),
            OMARCHY_AURORA_PASSWD=str(passwd),
            OMARCHY_AURORA_GROUPS=str(base / 'no-groups'),
            OMARCHY_AURORA_SKEL=str(skel),
            OMARCHY_AURORA_PROVISION_USER=str(provision),
        )
        result = subprocess.run(['bash', str(FINALIZE)], capture_output=True, text=True, env=env)
        return result, calls.read_text().splitlines() if calls.exists() else []

    def test_preexisting_owner_receives_missing_skel_without_clobbering_dotfiles(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            home = base / 'home/owner'
            home.mkdir(parents=True)
            (home / '.bashrc').write_text('# custom user bashrc\n')
            skel = base / 'etc/skel'
            (skel / '.config/hypr').mkdir(parents=True)
            (skel / '.config/hypr/hyprland.lua').write_text('-- omarchy hyprland\n')
            (skel / '.bashrc').write_text('# default skel bashrc\n')

            result, log = self.run_finalize(base, home, skel)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((home / '.config/hypr/hyprland.lua').read_text(), '-- omarchy hyprland\n')
            self.assertEqual((home / '.bashrc').read_text(), '# custom user bashrc\n')
            self.assertIn('provision owner --first-install', log)

    def test_only_missing_skel_entries_start_a_copy(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            home = base / 'home/owner'
            skel = base / 'etc/skel'
            markers = skel / '.local/state/omarchy/migrations'
            markers.mkdir(parents=True)
            for number in range(10):
                (markers / f'{number}.sh').touch()
            shutil.copytree(skel, home)

            # Count actual invocations, including any no-op cp --update=none.
            wrapper = base / 'bin/cp'
            wrapper.parent.mkdir()
            wrapper.write_text(
                '#!/bin/bash\n'
                'printf "copy %s\\n" "${!#}" >> "$CALLS_LOG"\n'
                f'exec "{shutil.which("cp")}" "$@"\n'
            )
            wrapper.chmod(0o755)
            result, log = self.run_finalize(base, home, skel)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(any(line.startswith('copy ') for line in log))
            self.assertIn('provision owner --first-install', log)

            missing = home / '.local/state/omarchy/migrations/5.sh'
            missing.unlink()
            result, log = self.run_finalize(base, home, skel)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual([line for line in log if line.startswith('copy ')], [f'copy {missing}'])
            self.assertTrue(missing.is_file())

    def test_nested_skel_dir_under_colliding_file_does_not_abort_or_block_greetd(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            home = base / 'home/owner'
            (home / '.config').mkdir(parents=True)
            # Pre-existing regular file where /etc/skel has a multi-level directory tree
            (home / '.config/waybar').write_text('user file\n')
            skel = base / 'etc/skel'
            (skel / '.config/waybar/nested').mkdir(parents=True)
            (skel / '.config/waybar/nested/config').write_text('{}\n')
            (skel / '.config/hypr').mkdir(parents=True)
            (skel / '.config/hypr/hyprland.lua').write_text('-- omarchy hyprland\n')

            result, log = self.run_finalize(base, home, skel)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((home / '.config/waybar').read_text(), 'user file\n')
            self.assertEqual((home / '.config/hypr/hyprland.lua').read_text(), '-- omarchy hyprland\n')
            self.assertIn('provision owner --first-install', log)

    def test_symlinked_dir_and_readonly_dir_do_not_traverse_or_abort(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            home = base / 'home/owner'
            external = base / 'external-dotfiles/waybar'
            external.mkdir(parents=True)
            (home / '.config').mkdir(parents=True)
            # Symlinked directory must not receive skel writes through the link
            (home / '.config/waybar').symlink_to(external)
            # Non-writable directory must not abort finalize-owners (blocks greetd)
            ro_dir = home / '.config/ro'
            ro_dir.mkdir(mode=0o555)
            # Dangling symlink must be preserved
            (home / '.dangling').symlink_to(base / 'nonexistent-target')

            skel = base / 'etc/skel'
            (skel / '.config/waybar/nested').mkdir(parents=True)
            (skel / '.config/waybar/nested/config').write_text('{}\n')
            (skel / '.config/ro').mkdir(parents=True)
            (skel / '.config/ro/file').write_text('x\n')
            (skel / '.dangling').write_text('skel\n')
            (skel / '.link').symlink_to('.config/hypr/hyprland.lua')
            (skel / '.config/hypr').mkdir(parents=True)
            (skel / '.config/hypr/hyprland.lua').write_text('-- ok\n')
            try:
                result, log = self.run_finalize(base, home, skel)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse((external / 'nested').exists())
                self.assertTrue((home / '.dangling').is_symlink())
                self.assertTrue((home / '.link').is_symlink())
                self.assertEqual(os.readlink(home / '.link'), '.config/hypr/hyprland.lua')
                self.assertEqual((home / '.config/hypr/hyprland.lua').read_text(), '-- ok\n')
                self.assertIn('provision owner --first-install', log)
            finally:
                ro_dir.chmod(0o755)

    def test_readonly_skel_dir_is_populated_before_applying_final_mode(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            home = base / 'home/owner'
            home.mkdir(parents=True)
            skel = base / 'etc/skel'
            ro_skel = skel / 'read-only-defaults'
            ro_skel.mkdir(parents=True)
            (ro_skel / 'settings').write_text('immutable=1\n')
            ro_skel.chmod(0o555)
            try:
                result, log = self.run_finalize(base, home, skel)
                self.assertEqual(result.returncode, 0, result.stderr)
                dst_dir = home / 'read-only-defaults'
                self.assertTrue(dst_dir.is_dir())
                self.assertEqual((dst_dir / 'settings').read_text(), 'immutable=1\n')
                self.assertEqual(stat.S_IMODE(dst_dir.stat().st_mode), 0o555)
                self.assertIn('provision owner --first-install', log)
            finally:
                ro_skel.chmod(0o755)
                if (home / 'read-only-defaults').exists():
                    (home / 'read-only-defaults').chmod(0o755)

    def test_concurrent_user_file_is_not_clobbered_at_write_time(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            home = base / 'home/owner'
            home.mkdir(parents=True)
            skel = base / 'etc/skel'
            skel.mkdir(parents=True)
            (skel / '.raced').write_text('from skel\n')

            # Simulate the owner creating .raced right as cp is invoked.
            real_cp = shutil.which('cp')
            fake_bin = base / 'bin'
            fake_bin.mkdir(exist_ok=True)
            cp_wrapper = fake_bin / 'cp'
            cp_wrapper.write_text(
                f'#!/bin/sh\n'
                f'printf "user created late\\n" > "{home / ".raced"}"\n'
                f'exec "{real_cp}" "$@"\n'
            )
            cp_wrapper.chmod(0o755)

            result, log = self.run_finalize(base, home, skel)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((home / '.raced').read_text(), 'user created late\n')
            self.assertIn('provision owner --first-install', log)


class SeveralAccountsTests(unittest.TestCase):
    """What one account's failure means for the others and for the login screen."""

    def run_finalize(self, base, names, wheel='', failing=(), done=(), hanging=(), reads_input=False):
        fake_bin = base / 'bin'
        fake_bin.mkdir()
        homes = {name: base / 'home' / name for name in names}
        for name, home in homes.items():
            home.mkdir(parents=True)
            if name in done:
                (home / '.local/state/omarchy/done').mkdir(parents=True)
                (home / '.local/state/omarchy/done/finalize-user').touch()
            if name in failing:
                (home / '.local/state').mkdir(parents=True)
                (home / '.local/state/omarchy').write_text('a file\n')
        (base / 'passwd').write_text('root:x:0:0:root:/root:/bin/bash\n' + ''.join(
            f'{name}:x:{uid}:{uid}::{homes[name]}:/bin/bash\n' for uid, name in enumerate(names, 1000)))
        for tool, text in {
            'id': 'echo 0',
            'getent': f'[[ "$1 $2" == "group wheel" ]] && echo "wheel:x:998:{wheel}"',
            'runuser': 'shift 3\nexec "$@"',
            # The step reports the account ready only after it wrote its marker.
            'provision': ''.join(f'[[ $USER != {name} ]] || sleep 30\n' for name in hanging) +
                         ('cat > /dev/null\n' if reads_input else '') +
                         'mkdir -p "$HOME/.local/state/omarchy/done"\n'
                         'touch "$HOME/.local/state/omarchy/done/finalize-user"',
        }.items():
            (fake_bin / tool).write_text(f'#!/bin/bash\nset -euo pipefail\n{text}\n')
            (fake_bin / tool).chmod(0o755)
        env = dict(os.environ, PATH=f'{fake_bin}{os.pathsep}{os.environ["PATH"]}',
                   OMARCHY_AURORA_PASSWD=str(base / 'passwd'), OMARCHY_AURORA_GROUPS=str(base / 'no-groups'),
                   OMARCHY_AURORA_SKEL=str(base / 'no-skel'), OMARCHY_AURORA_ACCOUNT_LIMIT='1',
                   OMARCHY_AURORA_PROVISION_USER=str(fake_bin / 'provision'))
        result = subprocess.run(['bash', str(FINALIZE)], capture_output=True, text=True, env=env,
                                stdin=subprocess.DEVNULL, timeout=20)
        ready = [name for name, home in homes.items()
                 if (home / '.local/state/omarchy/done/finalize-user').exists()]
        return result, ready

    def check(self, names, status, ready, message=None, **options):
        with tempfile.TemporaryDirectory() as directory:
            result, found = self.run_finalize(Path(directory), names, **options)
            self.assertEqual((result.returncode, found), (status, ready), result.stderr)
            self.assertEqual('Could not prepare Omarchy' in result.stderr, message is not None)
            if message:
                self.assertIn(message, result.stderr)

    def test_another_accounts_failure_is_logged_and_the_rest_continue(self):
        self.check(['alice', 'bob', 'carol'], 0, ['alice', 'carol'], 'UID 1001', failing=['bob'])
        self.check(['bob', 'alice', 'carol'], 0, ['alice', 'carol'], 'UID 1000', failing=['bob'], wheel='alice')

    def test_another_accounts_hanging_step_is_stopped(self):
        self.check(['alice', 'bob', 'carol'], 0, ['alice', 'carol'], 'UID 1001', hanging=['bob'])

    def test_the_owners_failure_still_fails_the_service(self):
        self.check(['alice', 'bob'], 1, ['bob'], 'UID 1000', failing=['alice'])
        self.check(['bob', 'alice'], 1, ['bob'], 'UID 1001', failing=['alice'], wheel='carol,alice')

    def test_a_prepared_owner_stays_ready_when_another_account_fails(self):
        self.check(['alice', 'bob'], 0, ['alice'], 'UID 1001', failing=['bob'], done=['alice'])

    def test_a_step_that_reads_its_input_does_not_hide_later_accounts(self):
        self.check(['alice', 'bob'], 0, ['alice', 'bob'], reads_input=True)

    def test_no_login_account_is_not_a_failure(self):
        self.check([], 0, [])


if __name__ == '__main__':
    unittest.main()
