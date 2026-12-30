"""Run the published pagination example with real, preinstalled Z3 and Lean 4.

This checks only the trusted fixture and the stated formula, not arbitrary code.
The candidate repository is created locally from data-only decimal offsets.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent


def run(argv, *, cwd=ROOT, timeout=180):
    # Do not let an ambient GIT_DIR / GIT_WORK_TREE redirect fixture operations.
    environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    environment.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0")
    return subprocess.run([str(x) for x in argv], cwd=cwd, env=environment, check=True, text=True,
                          stdout=subprocess.PIPE, timeout=timeout).stdout


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--z3', type=Path, required=True)
    parser.add_argument('--lean', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True, help='new directory for private evidence')
    args = parser.parse_args()
    if any(not b.is_absolute() or not b.is_file() for b in (args.z3, args.lean)):
        parser.error('use absolute paths to the installed executables')
    out = args.output.resolve()
    out.mkdir(mode=0o700)
    repo = out / 'source'
    repo.mkdir()

    def git(*argv):
        return run(['git', *argv], cwd=repo).strip()

    git('init', '-q')
    for key, value in [('core.hooksPath', '/dev/null'), ('commit.gpgsign', 'false'),
                       ('user.name', 'CommitVerdict fixture'), ('user.email', 'fixture@example.invalid')]:
        git('config', key, value)
    shas = {}
    for name, offset in [('base', 5), ('defect', 0), ('reference', 3)]:
        (repo / 'offset.txt').write_text(str(offset) + '\n')
        git('add', 'offset.txt')
        git('commit', '-qm', name)
        shas[name] = git('rev-parse', 'HEAD')

    summary = {'scope': 'synthetic pagination formula, no general code proof', 'commits': shas, 'solvers': {}}
    for name, executable in [('z3', args.z3), ('lean', args.lean)]:
        work = out / name
        work.mkdir()
        profile = json.loads((HERE / 'pages.json').read_text())
        prefix = [sys.executable, '-I', str(HERE / 'pages.py')]
        profile['gates'][0]['argv'] = [*prefix, name, str(executable)]
        profile['reviewer']['argv'] = [*prefix, 'mutation']
        profile_file = work / 'profile.json'
        profile_file.write_text(json.dumps(profile))
        cli = [sys.executable, '-m', 'commitverdict']
        shared = ['--profile', profile_file, '--base', shas['base']]
        # Host mode intentionally restricted to this script's generated fixture.
        preflight = json.loads(run([*cli, 'preflight', '--profile', profile_file]))
        calibration = json.loads(run([*cli, 'calibrate', *shared, '--repo', repo,
            '--bad', shas['defect'], '--good', shas['reference'], '--expect-failure', 'minimal',
            '--output', work / 'calibrate', '--trust-host']))
        audit = json.loads(run([*cli, 'audit', *shared, '--candidate', shas['reference'],
            '--receipt', work / 'calibrate' / 'positive' / 'receipt.json']))
        if (calibration.get('passed') is not True or calibration.get('negative') != 'exit_1'
                or calibration.get('positive') != 'pass' or audit.get('decision') != 'consistent'
                or audit.get('accepted_sha') != shas['reference']):
            raise RuntimeError(f'unexpected {name} evidence; inspect {work}')
        version = run([executable, '-version' if name == 'z3' else '--version']).strip()
        summary['solvers'][name] = {'version': version, 'preflight': preflight,
                                    'calibration': calibration, 'audit': audit}
    (out / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n')
    print(json.dumps(summary, indent=2))


if __name__ == '__main__':
    main()
