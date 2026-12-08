from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

import pytest

from app.tests.support.test_storage import DAY, MIB, WORKSPACE, TestRun, preflight, remove_artifacts
from scripts.workspace_maintenance import workspace_report


def database(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as connection:
        connection.execute('CREATE TABLE probe(id INTEGER)')
    return path


def test_two_pytest_processes_isolate_storage_and_retain_only_failed_run(tmp_path):
    base = tmp_path / 'shared-parent'
    base.mkdir()
    sentinel = base / 'keep.txt'
    sentinel.write_text('existing')
    probe = tmp_path / 'test_child_probe.py'
    probe.write_text('''
import json, os, sqlite3
from contextlib import closing
from pathlib import Path

def test_probe(tmp_path):
    database = tmp_path / 'replay.db'
    with closing(sqlite3.connect(database)) as connection:
        connection.execute('CREATE TABLE probe(id INTEGER)')
    Path(os.environ['TEST_STORAGE_PROBE_RESULT']).write_text(json.dumps({
        'database': os.environ['DATABASE_URL'][len('sqlite:///'):],
        'history': os.environ['KIS_GPT_SHADOW_HISTORY_PATH'],
        'scratch_db': str(database),
    }))
    assert os.environ['TEST_STORAGE_PROBE_FAIL'] == '0'

def test_next_case_can_still_create_scratch(tmp_path):
    assert tmp_path.is_dir()
''', encoding='utf-8')

    def run_child(failing):
        result = tmp_path / f'child-{failing}.json'
        env = {**os.environ, 'TEST_STORAGE_PROBE_RESULT': str(result), 'TEST_STORAGE_PROBE_FAIL': str(failing)}
        process = subprocess.run(
            [sys.executable, '-B', '-m', 'pytest', '-q', '-p', 'app.tests.conftest',
             '-p', 'app.tests.no_external_transport', '-p', 'no:cacheprovider',
             '--confcutdir', str(tmp_path), '--basetemp', str(base), str(probe)],
            cwd=WORKSPACE, env=env, capture_output=True, text=True, timeout=90,
        )
        assert process.returncode == failing, process.stdout + process.stderr
        return {key: Path(value) for key, value in json.loads(result.read_text()).items()}

    with ThreadPoolExecutor(max_workers=2) as executor:
        passed, failed = executor.map(run_child, (0, 1))

    for paths in (passed, failed):
        run = paths['database'].parent
        assert run.parent == base
        assert paths['history'].parent == run
        assert paths['scratch_db'].is_relative_to(run / 'pytest')
    assert passed['database'].parent != failed['database'].parent
    assert not passed['database'].parent.exists()
    assert failed['database'].is_file()
    assert failed['scratch_db'].is_file()
    marker = failed['database'].parent / 'run.json'
    assert json.loads(marker.read_text())['state'] == 'failed'
    assert sentinel.read_text() == 'existing'


def test_retention_is_explicit_and_preserves_unowned_files(tmp_path):
    root = tmp_path / 'checkout'
    root.mkdir()
    subprocess.run(['git', 'init', '-q', str(root)], check=True)
    managed = root / '.tmp_pytest_auto_invest/managed-v1'
    production = database(root / 'auto_invest.db')
    seed = database(root / '.tmp/historical.sqlite3')
    export = root / 'data/abc_exports/one.csv'
    export.parent.mkdir(parents=True)
    export.write_text('unique historical evidence')
    export.with_name('two.csv').write_bytes(export.read_bytes())
    active = TestRun.create(managed)
    active_copy = database(active.path / 'test_auto_invest.db')
    finished = TestRun.create(managed)
    finished_copy = database(finished.path / 'pytest/case/replay.db')
    tracked_copy = database(finished.path / 'pytest/tracked/replay.db')
    blob = subprocess.check_output(['git', 'hash-object', str(tracked_copy)], cwd=root, text=True).strip()
    index_entry = f'100644,{blob},{tracked_copy.relative_to(root).as_posix()}'
    subprocess.run(['git', 'update-index', '--add', '--cacheinfo', index_entry], cwd=root, check=True)
    unknown = database(finished.path / 'pytest/case/unknown.sqlite3')
    unexpected_production = database(finished.path / 'pytest/case/auto_invest.db')
    debug_log = finished.path / 'debug/auto-invest-server.log'
    debug_log.parent.mkdir()
    debug_log.write_text('test diagnostics')
    assert finished.complete(passed=False, skipped=[])
    late_file = database(finished.path / 'pytest/late/replay.db')
    now = time.time()

    assert workspace_report(root, managed, now=now + DAY)['candidates'] == []
    before = {p: p.read_bytes() for p in (
        production, seed, export, active_copy, unknown, unexpected_production, late_file, tracked_copy,
    )}
    preview = workspace_report(root, managed, now=now + 8 * DAY)
    assert [item['path'] for item in preview['candidates']] == [str(finished_copy)]
    assert len(preview['duplicate_exports']) == 1
    assert finished_copy.exists()
    assert workspace_report(root, managed, cleanup=True, now=now + 8 * DAY)['removed_bytes'] == preview['recoverable_bytes']
    assert not finished_copy.exists()
    assert debug_log.exists()
    workspace_report(root, managed, cleanup=True, now=now + 15 * DAY)
    assert not debug_log.exists()
    assert {p: p.read_bytes() for p in before} == before
    for synthetic in (production, seed, unknown, unexpected_production):
        synthetic.unlink()


@pytest.mark.skipif(os.name != 'nt', reason='Windows file sharing semantics')
def test_locked_sqlite_is_skipped_then_cleaned(tmp_path):
    run = TestRun.create(tmp_path)
    path = database(run.path / 'test_auto_invest.db')
    skipped = []
    artifacts = run.inventory(run.path, skipped)
    with path.open('rb'):
        assert remove_artifacts(run.path, artifacts, skipped) == 0
        assert path.exists()
        assert any(str(path) in message for message in skipped)
    assert remove_artifacts(run.path, artifacts, []) > 0
    assert not path.exists()


def test_sidecar_and_main_database_stay_together(tmp_path):
    run = TestRun.create(tmp_path)
    path = database(run.path / 'test_auto_invest.db')
    journal = path.with_name(path.name + '-journal')
    journal.write_bytes(b'test journal')
    skipped = []
    assert remove_artifacts(run.path, run.inventory(run.path, skipped), skipped) == 0
    assert path.exists() and journal.exists()
    assert len(skipped) == 2
    journal.unlink()


def test_preflight_checks_actual_volume_without_creating_run(tmp_path, monkeypatch):
    from app.tests.support import test_storage

    seed = tmp_path / 'seed.bin'
    seed.write_bytes(b'\0' * MIB)
    target = tmp_path / 'future' / 'run-parent'
    volume_paths = []

    def disk_usage(path):
        volume_paths.append(path)
        return type('Disk', (), {'free': 6 * MIB})()

    monkeypatch.setattr(test_storage.shutil, 'disk_usage', disk_usage)
    monkeypatch.setenv('AUTO_INVEST_TEST_MIN_FREE_MIB', '7')
    with pytest.raises(ValueError, match='required 7 MiB'):
        preflight(target)
    monkeypatch.setenv('AUTO_INVEST_TEST_MIN_FREE_MIB', '0')
    with pytest.raises(ValueError, match='replay estimate 8 MiB'):
        preflight(target, replay_seed=seed, workers=2)
    preflight(target, replay_seed=seed)
    assert volume_paths == [tmp_path] * 3
    assert not target.exists()
