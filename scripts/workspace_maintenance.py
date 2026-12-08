"""Report workspace storage and expire completed, manifest-owned test artifacts."""

from __future__ import annotations

import argparse
from collections import defaultdict
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import time

from app.tests.support.test_storage import (
    MANAGED_ROOT, MIB, RUN_NAME, SQLITE_FILE, WORKSPACE, TestRun, checked_path,
    remove_artifacts, retention_candidates, walk_files,
)


def _inventory(root: Path, skipped: list[str]) -> dict:
    generated = defaultdict(int)
    databases = defaultdict(lambda: {'files': 0, 'bytes': 0})
    flutter = {name: 0 for name in ('build', '.dart_tool')}
    exports = defaultdict(list)
    workspace_bytes = 0
    for path, info in walk_files(root, skipped):
        relative = path.relative_to(root)
        first = relative.parts[0]
        size = info.st_size
        workspace_bytes += size
        test_tree = first.startswith(('.tmp', '.pytest', '.local_test_tmp', 'pytest-of-'))
        if first in flutter:
            flutter[first] += size
        if test_tree or first in flutter or '__pycache__' in relative.parts:
            depth = 2 if first == '.tmp' and len(relative.parts) > 2 else 1
            group = relative.parent if '__pycache__' in relative.parts and not test_tree else Path(*relative.parts[:depth])
            generated[str(root / group)] += size
            if test_tree and SQLITE_FILE.search(path.name):
                count = databases[str(root / group)]
                count['files'] += 1
                count['bytes'] += size
        if path.suffix.lower() not in {'.json', '.csv'}:
            continue
        is_export = relative.parts[:2] == ('data', 'abc_exports') or (
            first == '.tmp' and len(relative.parts) > 2 and relative.parts[1].startswith('review-')
        )
        if is_export:
            try:
                with path.open('rb') as stream:
                    digest = hashlib.file_digest(stream, 'sha256').hexdigest()
                exports[digest].append(str(path))
            except OSError as exc:
                skipped.append(f'{path}: {exc}')
    largest = sorted(generated.items(), key=lambda entry: (-entry[1], entry[0]))[:20]
    return {
        'workspace_bytes': workspace_bytes,
        'largest_generated': dict(largest),
        'test_databases': {'files': sum(v['files'] for v in databases.values()),
                           'bytes': sum(v['bytes'] for v in databases.values()),
                           'locations': dict(sorted(databases.items(), key=lambda entry: -entry[1]['bytes'])[:20])},
        'flutter_bytes': flutter,
        'duplicate_exports': {digest: paths for digest, paths in exports.items() if len(paths) > 1},
    }


def _retention(root: Path, managed: Path, *, cleanup: bool, now: float, skipped: list[str]) -> dict:
    result = {'recoverable_bytes': 0, 'removed_bytes': 0, 'candidates': []}
    try:
        managed = checked_path(managed)
        if not managed.is_relative_to(root) or managed == root:
            raise ValueError('Managed test storage must be inside the workspace')
        if not managed.exists():
            return result
        runs = sorted(managed.iterdir())
        index = subprocess.check_output(
            ['git', '--no-optional-locks', 'ls-files', '-z', '--', managed.relative_to(root).as_posix()],
            cwd=root,
        )
        tracked = {os.path.normcase(os.fsdecode(path).replace('/', os.sep)) for path in index.split(b'\0') if path}
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        skipped.append(f'{managed}: {exc}')
        return result
    for run in runs:
        if not RUN_NAME.fullmatch(run.name):
            continue
        eligible = retention_candidates(run, now=now, skipped=skipped)
        candidates = {}
        for relative, stamp in eligible.items():
            path = checked_path(run / relative)
            if os.path.normcase(str(path.relative_to(root))) in tracked:
                skipped.append(f'{path}: tracked by Git')
                continue
            candidates[relative] = stamp
            result['candidates'].append({'path': str(path), 'bytes': stamp[2]})
            result['recoverable_bytes'] += stamp[2]
        if cleanup and candidates:
            result['removed_bytes'] += remove_artifacts(run, candidates, skipped)
            try:
                TestRun(run).remove_empty_run(skipped)
            except (OSError, ValueError) as exc:
                skipped.append(f'{run}: {exc}')
    return result


def workspace_report(root=WORKSPACE, managed=MANAGED_ROOT, *, cleanup=False, now=None) -> dict:
    root = checked_path(root)
    skipped: list[str] = []
    result = {'workspace': str(root), 'mode': 'cleanup' if cleanup else 'preview',
              'disk': shutil.disk_usage(root)._asdict(), **_inventory(root, skipped)}
    result.update(_retention(root, managed, cleanup=cleanup, now=time.time() if now is None else now,
                             skipped=skipped))
    result['skipped'] = skipped
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cleanup', action='store_true', help='Remove expired, verified backend test artifacts')
    parser.add_argument('--json', action='store_true', help='Print the complete report as JSON')
    args = parser.parse_args()
    report = workspace_report(cleanup=args.cleanup)
    if args.json:
        print(json.dumps(report, indent=2))
        return

    def mib(n):
        return f'{n / MIB:,.2f} MiB'

    print(f"Workspace {report['workspace']} | {report['mode']}")
    print(f"Disk free {mib(report['disk']['free'])} of {mib(report['disk']['total'])}")
    print(f"Readable workspace {mib(report['workspace_bytes'])}")
    print('\nLargest generated locations')
    for path, count in report['largest_generated'].items():
        print(f'  {mib(count):>17}  {path}')
    databases = report['test_databases']
    print(f"\nTest-area SQLite files {databases['files']:,} | {mib(databases['bytes'])}")
    for path, count in databases['locations'].items():
        print(f"  {mib(count['bytes']):>17}  {count['files']:>5}  {path}")
    print('\nFlutter output')
    for path, count in report['flutter_bytes'].items():
        print(f'  {mib(count):>17}  {path}')
    print(f"\nDuplicate research export groups {len(report['duplicate_exports'])}")
    for digest, paths in report['duplicate_exports'].items():
        print(f'  {digest}')
        for path in paths:
            print(f'    {path}')
    print(f"\nEstimated recoverable {mib(report['recoverable_bytes'])}")
    for candidate in report['candidates']:
        print(f"  {mib(candidate['bytes']):>17}  {candidate['path']}")
    if args.cleanup:
        print(f"Removed {mib(report['removed_bytes'])}")
    for path in report['skipped']:
        print(f'Skipped {path}')


if __name__ == '__main__':
    main()
