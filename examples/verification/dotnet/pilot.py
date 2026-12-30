"""A reproducible, trusted .NET fixture for CommitVerdict's check adapters.

Only the three fixed Pagination.cs samples are executed. Project files and tests
come from the trusted example, never the candidate. Populate a dedicated NuGet
cache and install Stryker before use. No application code or provider is called.
"""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
GATE = ROOT / 'integrations' / 'dotnet' / 'gate.py'
PREFIX = 'CommitVerdict.Pilot.PagesProperties.'


def source_bytes(offset):
    return (HERE / 'Subject' / 'Pagination.cs.fixture').read_bytes().replace(
        b'items + 3', f'items + {offset}'.encode('ascii'))


def actual_command(argv, cwd):
    # Do not let an ambient GIT_DIR / GIT_WORK_TREE redirect fixture operations.
    environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    environment.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0")
    return subprocess.run([str(x) for x in argv], cwd=cwd, env=environment, check=True, text=True,
                          stdout=subprocess.PIPE, timeout=900).stdout


def configure_runtime(parser):
    parser.add_argument('--dotnet', type=Path, required=True)
    parser.add_argument('--stryker', type=Path, required=True)
    parser.add_argument('--packages', type=Path, required=True)


def check(args):
    source = (args.source or Path.cwd()) / 'Pagination.cs'
    if source.is_symlink() or not source.is_file() or source.stat().st_size > 4096:
        return 2
    data = source.read_bytes()
    # This example uses the explicit host-trust mode. Guard against arbitrary C#.
    if data not in {source_bytes(n) for n in (0, 3, 5)}:
        return 2
    fingerprint = hashlib.sha256(data).hexdigest()
    with tempfile.TemporaryDirectory(prefix='dotnet-pilot-') as directory:
        work = Path(directory)
        (work / 'Subject').mkdir()
        (work / 'Checks').mkdir()
        for file in ('Subject/Subject.csproj', 'Checks/Checks.csproj', 'Checks/PagesProperties.cs'):
            shutil.copyfile(HERE / file, work / file)
        (work / 'Subject' / 'Pagination.cs').write_bytes(data)
        (work / 'NuGet.Config').write_text('<configuration><packageSources><clear /></packageSources></configuration>')
        home = work / 'home'
        home.mkdir()
        environment = dict(os.environ, HOME=str(home), DOTNET_CLI_HOME=str(home),
            DOTNET_ROOT=str(args.dotnet.parent), NUGET_PACKAGES=str(args.packages),
            PATH=str(args.dotnet.parent) + os.pathsep + os.getenv('PATH', os.defpath),
            DOTNET_NOLOGO='1', DOTNET_CLI_TELEMETRY_OPTOUT='1',
            DOTNET_SKIP_FIRST_TIME_EXPERIENCE='1', DOTNET_GENERATE_ASPNET_CERTIFICATE='false',
            DOTNET_ADD_GLOBAL_TOOLS_TO_PATH='false', NUGET_XMLDOC_MODE='skip')

        def command(argv, cwd=work):
            return subprocess.run([str(x) for x in argv], cwd=cwd, env=environment, timeout=240)

        project = work / 'Checks' / 'Checks.csproj'
        if command([args.dotnet, 'restore', project, '--configfile', work / 'NuGet.Config',
                    '-p:NuGetAudit=false', '--packages', args.packages]).returncode:
            return 2
        if args.kind == 'stryker':
            result = command([args.stryker, '--project', 'Subject.csproj', '--reporter', 'Json',
              '--concurrency', '1', '--skip-version-check', '--break-on-initial-test-failure',
              '--output', work / 'mutations'], cwd=project.parent)
            reports = list((work / 'mutations').rglob('mutation-report.json'))
            if len(reports) != 1 or result.returncode not in (0, 1):
                return 2
            report = reports[0]
            suffix = '.json'
        else:
            method = 'CoversItems' if args.kind == 'fscheck' else 'Boundaries'
            report = work / 'result.trx'
            result = command([args.dotnet, 'test', project, '--no-restore', '--filter',
                f'FullyQualifiedName~{PREFIX}{method}', '--logger', 'trx;LogFileName=result.trx',
                '--results-directory', work, '--verbosity', 'minimal'])
            if not report.is_file() or result.returncode not in (0, 1):
                return 2
            suffix = '.trx'
            if args.kind == 'review':
                rows = ET.parse(report).findall('.//{*}UnitTestResult')
                if len(rows) != 7 or len({row.get('testName') for row in rows}) != 7:
                    return 2
                if any(not row.get('testName', '').startswith(PREFIX + 'Boundaries(') for row in rows):
                    return 2
                if any(row.get('outcome') != 'Passed' for row in rows):
                    return 1
        # Evidence stays in this private operator directory and the gate's fresh report path.
        target = args.evidence / f'{args.kind}-{fingerprint}{suffix}'
        with report.open('rb') as incoming, target.open('xb') as outgoing:
            shutil.copyfileobj(incoming, outgoing)
        if args.report:
            shutil.copyfile(report, args.report)
        return result.returncode


def pilot(args):
    out = args.output.resolve()
    out.mkdir(mode=0o700)
    evidence = out / 'evidence'
    evidence.mkdir(mode=0o700)
    repo = out / 'source'
    repo.mkdir()

    def git(*argv):
        return actual_command(['git', *argv], repo).strip()

    git('init', '-q')
    for key, value in [('core.hooksPath', '/dev/null'), ('commit.gpgsign', 'false'),
                       ('user.name', 'CommitVerdict fixture'), ('user.email', 'fixture@example.invalid')]:
        git('config', key, value)
    shas = {}
    for name, offset in [('base', 5), ('defect', 0), ('reference', 3)]:
        (repo / 'Pagination.cs').write_bytes(source_bytes(offset))
        git('add', 'Pagination.cs')
        git('commit', '-qm', name)
        shas[name] = git('rev-parse', 'HEAD')

    prefix = [sys.executable, '-I', str(Path(__file__).resolve()), 'check',
        '--dotnet', str(args.dotnet), '--stryker', str(args.stryker), '--packages', str(args.packages),
        '--evidence', str(evidence)]
    wrappers = {}
    for kind in ('fscheck', 'stryker'):
        path = out / f'run-{kind}'
        path.write_text('#!/bin/sh\nexec ' + shlex.join([*prefix, '--kind', kind]) + ' "$@"\n')
        path.chmod(0o700)
        wrappers[kind] = str(path)
    profile = {
        'allowed_paths': ['Pagination.cs'], 'step_seconds': 240, 'total_seconds': 600,
        'gates': [
            {'name': 'properties', 'argv': [sys.executable, '-I', str(GATE), 'fscheck',
                wrappers['fscheck'], '--prefix', PREFIX + 'CoversItems']},
            {'name': 'mutation', 'argv': [sys.executable, '-I', str(GATE), 'stryker',
                wrappers['stryker'], '--minimum', '100']},
        ],
        'reviewer': {'name': 'boundaries', 'argv': [*prefix, '--kind', 'review']},
        'verification': {
            'spec': {'goal': 'Paginate nonnegative Int32 item counts in groups of four',
                     'criteria': ['Pages are sufficient and minimal']},
            'invariants': [{'id': 'PAGES1', 'criterion': 1, 'check': 'properties',
                            'paths': ['Pagination.cs'], 'example': {'input': 5, 'expected': 2}}],
            'suite_id': 'dotnet-pages-pilot', 'risk': 'standard',
        },
    }
    profile_file = out / 'profile.json'
    profile_file.write_text(json.dumps(profile, indent=2))
    cli = [sys.executable, '-m', 'commitverdict']
    shared = ['--profile', profile_file, '--base', shas['base']]
    preflight = json.loads(actual_command([*cli, 'preflight', '--profile', profile_file], ROOT))
    calibration = json.loads(actual_command([*cli, 'calibrate', *shared, '--repo', repo,
        '--bad', shas['defect'], '--good', shas['reference'], '--expect-failure', 'properties',
        '--output', out / 'calibrate', '--trust-host'], ROOT))
    audit = json.loads(actual_command([*cli, 'audit', *shared, '--candidate', shas['reference'],
        '--receipt', out / 'calibrate' / 'positive' / 'receipt.json'], ROOT))
    if (calibration.get('passed') is not True or calibration.get('negative') != 'exit_1'
            or calibration.get('positive') != 'pass' or audit.get('decision') != 'consistent'
            or audit.get('accepted_sha') != shas['reference']):
        raise RuntimeError('unexpected .NET evidence; inspect receipts')
    mutant_report = evidence / f'stryker-{hashlib.sha256(source_bytes(3)).hexdigest()}.json'
    states = Counter(m['status'] for f in json.loads(mutant_report.read_text())['files'].values()
                     for m in f['mutants'])
    summary = {'scope': 'trusted synthetic C# pagination only; no proof about arbitrary code',
        'commits': shas, 'preflight': preflight, 'calibration': calibration, 'audit': audit,
        'mutation_states': dict(states), 'packages': {'FsCheck.Xunit': '2.16.6',
        'xunit': '2.9.2', 'Microsoft.NET.Test.Sdk': '17.11.1'}}
    (out / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n')
    print(json.dumps(summary, indent=2))
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='mode', required=True)
    driver = sub.add_parser('run', help='create the fixture and verify both Git candidates')
    configure_runtime(driver)
    driver.add_argument('--output', type=Path, required=True)
    gate = sub.add_parser('check', help='internal trusted fixture runner')
    configure_runtime(gate)
    gate.add_argument('--kind', choices=('fscheck', 'stryker', 'review'), required=True)
    gate.add_argument('--evidence', type=Path, required=True)
    gate.add_argument('source', type=Path, nargs='?')
    gate.add_argument('report', type=Path, nargs='?')
    args = parser.parse_args()
    if (any(not p.is_absolute() or not p.is_file() for p in (args.dotnet, args.stryker))
            or not args.packages.is_absolute() or not args.packages.is_dir()):
        parser.error('absolute installed dotnet/Stryker executables and prepared package directory required')
    args.dotnet = args.dotnet.resolve()
    args.packages = args.packages.resolve()
    return pilot(args) if args.mode == 'run' else check(args)


if __name__ == '__main__':
    raise SystemExit(main())
