"""Generic local board/CI integration; no provider or live third-party service."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
WRAPPER = ROOT / 'integrations/ci/verify-current.sh'


class BoardIntegrationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root / 'source'
        self.repo.mkdir()
        self.private = self.root / 'evidence'
        self.private.mkdir(mode=0o700)
        self.git('init', '-q')
        self.base = self.commit('0')
        self.good = self.commit('42')
        self.new = self.commit('41')
        self.git('update-ref', 'refs/heads/board-base', self.base)
        self.git('update-ref', 'refs/heads/board-proposal', self.good)
        self.started, self.release = self.root / 'check-started', self.root / 'release-check'
        # Only the trusted, synthetic test runner can write these synchronization
        # markers; the candidate is data, not executable code.
        gate = ("from pathlib import Path\nimport time\n"
                f"Path({str(self.started)!r}).touch()\n"
                "deadline = time.monotonic() + 15\n"
                f"while not Path({str(self.release)!r}).exists():\n"
                "    if time.monotonic() >= deadline: raise SystemExit(9)\n"
                "    time.sleep(.025)\n"
                "raise SystemExit(0 if Path('value').read_text() == '42' else 1)\n")
        self.profile = self.root / 'profile.json'
        self.profile.write_text(json.dumps({
            'allowed_paths': ['value'], 'step_seconds': 25, 'total_seconds': 60,
            'gates': [{'name': 'acceptance', 'argv': [sys.executable, '-I', '-c', gate]}],
            'reviewer': {'name': 'review', 'argv': [sys.executable, '-I', '-c',
                         "from pathlib import Path; assert Path('value').read_text() == '42'"]},
            'verification': {'spec': {'goal': 'Set value', 'criteria': ['Must be 42']},
                'invariants': [{'id': 'VALUE', 'check': 'acceptance', 'criterion': 1}]},
        }))
        # Fixture-specific --trust-host is explicit and attached only to this
        # disposable synthetic input. The production wrapper never adds it.
        self.launcher = self.executable('fixture-launcher', '''#!/bin/sh
if [ "$1" = verify ]; then shift; exec "$COMMITVERDICT_PYTHON" -m commitverdict verify --trust-host "$@"; fi
exec "$COMMITVERDICT_PYTHON" -m commitverdict "$@"
''')
        self.untrusted_launcher = self.executable('plain-launcher', '''#!/bin/sh
exec "$COMMITVERDICT_PYTHON" -m commitverdict "$@"
''')
        self.resolver = self.executable('mock-board', '''#!/bin/sh
set -eu
base=$(git -C "$CHECKOUT" rev-parse --verify refs/heads/board-base)
head=$(git -C "$CHECKOUT" rev-parse --verify refs/heads/board-proposal)
printf '%s %s\\n' "$base" "$head"
''')
        self.env = dict(os.environ, COMMITVERDICT_PYTHON=sys.executable,
                        COMMITVERDICT_BIN=str(self.launcher), BASE_SHA=self.base,
                        HEAD_SHA=self.good, PRIVATE_DIR=str(self.private),
                        CHECKOUT=str(self.repo), OPERATOR_PROFILE=str(self.profile),
                        CURRENT_REVISIONS_BIN=str(self.resolver))

    def git(self, *args):
        return subprocess.run(['git', '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
                               '-c', 'core.hooksPath=/dev/null', '-c', 'commit.gpgSign=false', *args],
                              cwd=self.repo, check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, value):
        (self.repo / 'value').write_text(value)
        self.git('add', 'value')
        self.git('commit', '-qm', value)
        return self.git('rev-parse', 'HEAD')

    def executable(self, name, script):
        path = self.root / name
        path.write_text(script)
        path.chmod(0o700)
        return path

    def invoke(self, **overrides):
        return subprocess.run(['sh', str(WRAPPER)], cwd=ROOT, env={**self.env, **overrides},
                              capture_output=True, text=True, timeout=70)

    def test_current_pair_returns_exact_audited_candidate(self):
        self.release.touch()
        result = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        evidence = json.loads(result.stdout)
        self.assertEqual(evidence['decision'], 'consistent')
        self.assertEqual(evidence['accepted_sha'], self.good)
        receipt, = self.private.glob('*/result/receipt.json')
        self.assertEqual(json.loads(receipt.read_text())['decision'], 'accepted')
        self.assertEqual(self.git('rev-parse', 'refs/heads/board-proposal'), self.good)

    def test_board_updates_head_during_real_verification(self):
        # Wait for the trusted acceptance gate to start, then change only the
        # board's proposal reference. Candidate execution still sees pinned SHA.
        with subprocess.Popen(['sh', str(WRAPPER)], cwd=ROOT, env=self.env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as process:
            try:
                deadline = time.monotonic() + 12
                while not self.started.exists():
                    if process.poll() is not None or time.monotonic() >= deadline:
                        self.fail('verification did not reach the acceptance gate')
                    time.sleep(.025)
                self.git('update-ref', 'refs/heads/board-proposal', self.new, self.good)
                self.release.touch()
                stdout, stderr = process.communicate(timeout=60)
            finally:
                self.release.touch()
                if process.poll() is None:
                    process.kill()
                    process.communicate(timeout=10)
        self.assertEqual(process.returncode, 3, stderr)
        self.assertEqual(stdout, '')
        self.assertIn('Current revisions differ', stderr)
        receipt, = self.private.glob('*/result/receipt.json')
        previous = json.loads(receipt.read_text())
        self.assertEqual(previous['decision'], 'accepted')
        self.assertEqual(previous['accepted_sha'], self.good)
        # Call the real audit with the actual replacement. Even valid original
        # evidence cannot be reused once the external identity changes.
        current = subprocess.run([sys.executable, '-m', 'commitverdict', 'audit', '--profile', str(self.profile),
                                  '--receipt', str(receipt), '--base', self.base, '--candidate', self.new],
                                 cwd=ROOT, capture_output=True, text=True, timeout=10)
        self.assertEqual(current.returncode, 1, current.stderr)
        self.assertEqual(json.loads(current.stdout), {'decision': 'inconsistent', 'reason': 'stale_candidate'})
        self.assertEqual(self.git('rev-parse', 'refs/heads/board-proposal'), self.new)
        # Fresh run of the now-current but bad candidate fails the independent gate.
        fresh = self.invoke(HEAD_SHA=self.new)
        self.assertEqual(fresh.returncode, 1, fresh.stderr)
        self.assertEqual(fresh.stdout, '')

    def test_base_mismatch_or_unavailable_resolver_stops_before_gate(self):
        self.git('update-ref', 'refs/heads/board-base', self.good, self.base)
        stale = self.invoke()
        self.assertEqual(stale.returncode, 3, stale.stderr)
        self.assertEqual(stale.stdout, '')
        unavailable = self.invoke(CURRENT_REVISIONS_BIN=str(self.executable('unavailable', '#!/bin/sh\nexit 1\n')))
        self.assertEqual(unavailable.returncode, 3, unavailable.stderr)
        self.assertEqual(unavailable.stdout, '')
        self.assertFalse(self.started.exists())
        self.assertEqual(list(self.private.iterdir()), [])

    def test_resolver_unavailable_after_verification_discards_success(self):
        self.release.touch()
        # Simulate board unavailability only after the actual gate has run.
        resolver = self.executable('board-goes-away', '''#!/bin/sh
set -eu
if [ -f "$BOARD_STARTED" ]; then exit 5; fi
exec "$BOARD_RESOLVER"
''')
        result = self.invoke(CURRENT_REVISIONS_BIN=str(resolver), BOARD_STARTED=str(self.started),
                             BOARD_RESOLVER=str(self.resolver))
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertEqual(result.stdout, '')
        self.assertIn('Current revisions unavailable', result.stderr)
        receipt, = self.private.glob('*/result/receipt.json')
        self.assertEqual(json.loads(receipt.read_text())['accepted_sha'], self.good)

    def test_default_ci_does_not_grant_host_execution(self):
        result = self.invoke(COMMITVERDICT_BIN=str(self.untrusted_launcher))
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(result.stdout, '')
        self.assertIn('explicit_host_trust_required', result.stderr)
        self.assertFalse(self.started.exists())


if __name__ == '__main__':
    unittest.main()
