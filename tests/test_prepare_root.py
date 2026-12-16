from pathlib import Path
import re
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
HELPER = re.search(r'^pacman_install\(\) \{\n.*?^\}\n', (ROOT / 'scripts/prepare-root').read_text(),
                   re.M | re.S).group(0)
# A stub chroot replays one scripted pacman outcome per call, and sleep is a no-op.
HARNESS = '''set -euo pipefail
root=/disposable-root
sleep() { :; }
chroot() {
  local call
  call=$(( $(cat "$STATE/calls") + 1 ))
  echo "$call" > "$STATE/calls"
  printf '%s\\n' "$*" >> "$STATE/args"
  case $(sed -n "${call}p" "$STATE/plan") in
    ok) echo 'installed' ;;
    stall) echo "error: failed retrieving file 'x.pkg.tar.xz.sig' from github.com : Operation too slow."
           echo 'warning: failed to retrieve some files'
           echo 'error: failed to commit transaction (failed to retrieve some files)'
           return 1 ;;
    *) echo 'error: target not found: missing-package'; return 1 ;;
  esac
}
''' + HELPER + '''pacman_install --needed foo bar
'''


class PrepareRootPacmanRetry(unittest.TestCase):
    def run_plan(self, *outcomes):
        with tempfile.TemporaryDirectory() as tmp:
            state, scratch = Path(tmp, 'state'), Path(tmp, 'scratch')
            state.mkdir()
            scratch.mkdir()
            (state / 'calls').write_text('0\n')
            (state / 'plan').write_text(''.join(f'{o}\n' for o in outcomes))
            result = subprocess.run(['bash', '-c', HARNESS], capture_output=True, text=True,
                                    env={'PATH': '/usr/bin:/bin', 'STATE': str(state), 'TMPDIR': str(scratch)})
            calls = (state / 'args').read_text().splitlines()
            self.assertEqual(list(scratch.iterdir()), [], 'retry log must be removed')
        self.assertEqual(set(calls), {'/disposable-root pacman -S --noconfirm --needed foo bar'})
        return result, len(calls)

    def test_success_runs_pacman_once(self):
        result, calls = self.run_plan('ok')
        self.assertEqual((result.returncode, calls), (0, 1))
        self.assertNotIn('retrying', result.stderr)

    def test_stalled_downloads_are_retried_until_pacman_succeeds(self):
        result, calls = self.run_plan('stall', 'stall', 'ok')
        self.assertEqual((result.returncode, calls), (0, 3))
        self.assertEqual(result.stderr.count('retrying'), 2)
        self.assertIn('failed to retrieve some files', result.stdout)

    def test_retries_are_bounded(self):
        result, calls = self.run_plan('stall', 'stall', 'stall', 'ok')
        self.assertEqual((result.returncode, calls), (1, 3))

    def test_other_pacman_failures_are_not_retried(self):
        result, calls = self.run_plan('stall', 'missing', 'ok')
        self.assertEqual((result.returncode, calls), (1, 2))
        result, calls = self.run_plan('missing', 'ok')
        self.assertEqual((result.returncode, calls), (1, 1))

    def test_every_package_install_uses_the_bounded_retry(self):
        script = (ROOT / 'scripts/prepare-root').read_text()
        self.assertEqual(script.count('pacman_install '), 3)
        self.assertEqual(script.count('pacman -S'), 1)


if __name__ == '__main__':
    unittest.main()
