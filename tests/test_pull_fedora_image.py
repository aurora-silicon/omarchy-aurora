import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/pull-fedora-image'
DIGEST = 'sha256:' + 'a' * 64
IMAGE = f'registry.fedoraproject.org/fedora:45@{DIGEST}'
MIRROR = f'quay.io/fedora/fedora:45@{DIGEST}'


class PullFedoraImage(unittest.TestCase):
    def pull(self, image, answers):
        """Run the script with a docker that succeeds only for the calls listed in answers."""
        with tempfile.TemporaryDirectory() as directory:
            docker = Path(directory) / 'docker'
            docker.write_text('#!/bin/bash\n'
                              f'echo "${{@: -1}}" >> {directory}/calls\n'
                              f'case " {answers} " in *" $(wc -l < {directory}/calls) "*) exit 0;; esac; exit 1\n')
            docker.chmod(0o755)
            run = subprocess.run([SCRIPT, image], capture_output=True, text=True,
                                 env=os.environ | {'PATH': f'{directory}:{os.environ["PATH"]}',
                                                   'PULL_DELAY': '0', 'PULL_ATTEMPTS': '3'})
            calls = Path(directory) / 'calls'
            return run.returncode, run.stdout.strip(), calls.read_text().split() if calls.exists() else []

    def test_registry_first(self):
        self.assertEqual(self.pull(IMAGE, '1'), (0, IMAGE, [IMAGE]))

    def test_mirror_when_the_registry_does_not_answer(self):
        self.assertEqual(self.pull(IMAGE, '2'), (0, MIRROR, [IMAGE, MIRROR]))

    def test_tries_again_and_then_fails(self):
        self.assertEqual(self.pull(IMAGE, '5'), (0, IMAGE, [IMAGE, MIRROR] * 2 + [IMAGE]))
        self.assertEqual(self.pull(IMAGE, ''), (1, '', [IMAGE, MIRROR] * 3))

    def test_refuses_an_image_without_a_digest(self):
        self.assertEqual(self.pull('registry.fedoraproject.org/fedora:45', '1'), (2, '', []))

    def test_every_job_fetches_before_use(self):
        users = 0
        for name in ('images', 'packages'):
            workflow = (ROOT / f'.github/workflows/{name}.yml').read_text()
            for job in re.split(r'^  (?=[a-z-]+:$)', workflow.split('\njobs:\n')[1], flags=re.M):
                fetch, use = job.find('scripts/pull-fedora-image'), re.search(r'^(?!.*pull-fedora-image).*\$FEDORA_IMAGE', job, re.M)
                if use:
                    users += 1
                    self.assertTrue(0 <= fetch < use.start(), name)
        self.assertEqual(users, 3)


if __name__ == '__main__':
    unittest.main()
