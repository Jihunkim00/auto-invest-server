"""Private backend pytest storage and conservative retention helpers."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import time


WORKSPACE = Path(__file__).resolve().parents[3]
MANAGED_ROOT = WORKSPACE / '.tmp_pytest_auto_invest' / 'managed-v1'
MIB = 1024**2
DAY = 86400
RUN_NAME = re.compile(r'run_[a-z0-9_]{8}')
SQLITE_FILE = re.compile(r'\.(?:db|sqlite3?)(?:-(?:wal|shm|journal))?$', re.I)
SQLITE_OUTPUTS = frozenset({
    'abc.db', 'agent_chat_order_actions_migration.db', 'as-of-replay.db',
    'concurrent_orders.db', 'empty.db', 'entry_slot_race.db', 'gap.sqlite3',
    'h.db', 'harness.db', 'inspection.db', 'isolated.db', 'isolated.sqlite',
    'isolated-replay.db', 'later-source.db', 'legacy.sqlite3', 'market-history.sqlite3',
    'operational_copy.db', 'pr144.db', 'pr145b.db', 'preview_service.db',
    'production-backup.db', 'promotion_migration.db', 'replay.db',
    'review-token-concurrency.db', 'slots.db', 'test_auto_invest.db',
    'test_kis_history.sqlite3', 'usage.db',
})


def is_link(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def checked_path(path: Path) -> Path:
    """Do not resolve through symlinks or junctions, including ancestors."""
    path = Path(os.path.abspath(path))
    for entry in (*reversed(path.parents), path):
        try:
            info = entry.lstat()
        except FileNotFoundError:
            continue
        if is_link(info):
            raise ValueError(f'Link or junction in test storage path: {entry}')
    return path


def preflight(parent: Path, *, replay_seed: Path | None = None, workers: int = 1) -> None:
    """Check free space on the volume the run will actually use."""
    parent = checked_path(parent)
    volume_path = next(path for path in (parent, *parent.parents) if path.exists())
    try:
        floor_mib = int(os.environ.get('AUTO_INVEST_TEST_MIN_FREE_MIB', '512'))
        if floor_mib < 0:
            raise ValueError
    except ValueError as exc:
        raise ValueError('AUTO_INVEST_TEST_MIN_FREE_MIB must be a nonnegative integer') from exc
    estimate = 0
    if replay_seed is not None:
        try:
            # One per-module seed, one case copy, and space for SQLite journals
            # or a scenario that makes two concurrent copies.
            estimate = 4 * replay_seed.stat().st_size * workers
        except FileNotFoundError:
            pass  # The replay already reports a missing input as a skip.
    required = max(floor_mib * MIB, estimate)
    free = shutil.disk_usage(volume_path).free
    if free < required:
        raise ValueError(
            f'Insufficient test storage at {parent}. Available {free / MIB:,.0f} MiB, '
            f'required {required / MIB:,.0f} MiB (floor {floor_mib:,} MiB, '
            f'replay estimate {estimate / MIB:,.0f} MiB). Free space or choose another '
            'test volume with --basetemp. Preflight did not delete any files.'
        )


def walk_files(directory: Path, skipped: list[str], directories: list[Path] | None = None):
    """Yield regular files without entering reparse points or inaccessible paths."""
    def record(error):
        skipped.append(f'{error.filename}: {error.strerror}')

    if is_link(directory.lstat()):
        skipped.append(f'{directory}: link or junction')
        return
    for parent, dirs, files in os.walk(directory, onerror=record, followlinks=False):
        if directories is not None:
            directories.append(Path(parent))
        for name in dirs[:]:
            path = Path(parent, name)
            try:
                if not is_link(path.lstat()):
                    continue
                skipped.append(f'{path}: link or junction')
            except OSError as exc:
                record(exc)
            dirs.remove(name)
        for name in files:
            path = Path(parent, name)
            try:
                info = path.lstat()
                if not is_link(info) and stat.S_ISREG(info.st_mode):
                    yield path, info
                else:
                    skipped.append(f'{path}: link or special file')
            except OSError as exc:
                record(exc)


def disposable(run: Path, path: Path, info: os.stat_result) -> bool:
    relative = path.relative_to(run)
    name = path.name.lower()
    if info.st_nlink != 1:
        return False
    if relative.parts[0] == 'debug':
        return relative.as_posix() == 'debug/auto-invest-server.log'
    if SQLITE_FILE.search(name):
        database = re.sub(r'-(?:wal|shm|journal)$', '', name)
        if len(relative.parts) == 1:
            return database in {'test_auto_invest.db', 'test_kis_history.sqlite3'}
        if database == 'production-backup.db':
            return (relative.parts[0] == 'pytest' and len(relative.parts) >= 3
                    and re.fullmatch(r'pr140-production-backup\d+', path.parent.name) is not None)
        return relative.parts[0] == 'pytest' and database in SQLITE_OUTPUTS
    if relative.parts[0] != 'pytest':
        return False
    # Even if a DB was given a nonstandard suffix, do not treat it as scratch.
    with path.open('rb') as stream:
        return stream.read(16) != b'SQLite format 3\x00'


def file_stamp(info: os.stat_result) -> list[int]:
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]


def remove_file(run: Path, path: Path, stamp: list[int]) -> int:
    """Delete one verified file, leaving files with an active Windows handle."""
    path = checked_path(path)
    if path == run or not path.is_relative_to(run):
        raise ValueError(f'Outside managed test run: {path}')
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or not disposable(run, path, info) or file_stamp(info) != stamp:
        raise ValueError('artifact identity changed or file is protected')
    if SQLITE_FILE.search(path.name):
        main = path.with_name(re.sub(r'-(?:wal|shm|journal)$', '', path.name, flags=re.I))
        if path != main or any(os.path.lexists(str(main) + suffix) for suffix in ('-wal', '-shm', '-journal')):
            raise ValueError('SQLite sidecar present. Database and sidecars were left together.')
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        open_file = kernel.CreateFileW
        open_file.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                              ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        open_file.restype = wintypes.HANDLE
        # DELETE access, exclusive sharing, OPEN_EXISTING, OPEN_REPARSE_POINT.
        handle = open_file(str(path), 0x10000, 0, None, 3, 0x00200000, None)
        if handle == ctypes.c_void_p(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            mark_delete = kernel.SetFileInformationByHandle
            mark_delete.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
            mark_delete.restype = wintypes.BOOL
            delete_file = ctypes.c_ubyte(1)
            if not mark_delete(handle, 4, ctypes.byref(delete_file), ctypes.sizeof(delete_file)):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            kernel.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel.CloseHandle(handle)
    else:
        path.unlink()
    # pytest still owns its scratch directory and its numbered child paths.
    # Directory pruning is only safe once the session has finished.
    return info.st_size


def remove_artifacts(run: Path, artifacts: dict, skipped: list[str]) -> int:
    removed = 0
    for relative, stamp in artifacts.items():
        path = run / relative
        try:
            removed += remove_file(run, path, stamp)
        except FileNotFoundError:
            continue
        except (OSError, ValueError) as exc:
            skipped.append(f'{path}: {exc}')
    return removed


@dataclass(frozen=True)
class TestRun:
    __test__ = False
    path: Path

    @classmethod
    def create(cls, parent: Path) -> TestRun:
        parent = checked_path(parent)
        parent.mkdir(parents=True, exist_ok=True)
        run = cls(Path(tempfile.mkdtemp(prefix='run_', dir=parent)))
        run._write({'state': 'running'})
        return run

    def _write(self, data: dict) -> None:
        temp = self.path / 'run.json.tmp'
        with temp.open('x', encoding='utf-8') as stream:
            json.dump({'version': 1, 'run': self.path.name, **data}, stream)
        temp.replace(self.path / 'run.json')

    def inventory(self, directory: Path, skipped: list[str], *, databases_only=False) -> dict:
        artifacts = {}
        try:
            if not checked_path(directory).is_relative_to(self.path):
                raise ValueError('Outside managed test run')
            for path, info in walk_files(directory, skipped):
                if databases_only and not SQLITE_FILE.search(path.name):
                    continue
                try:
                    if disposable(self.path, path, info):
                        artifacts[path.relative_to(self.path).as_posix()] = file_stamp(info)
                except OSError as exc:
                    skipped.append(f'{path}: {exc}')
        except (OSError, ValueError) as exc:
            skipped.append(f'{directory}: {exc}')
        return artifacts

    def complete(self, *, passed: bool, skipped: list[str]) -> bool:
        artifacts = self.inventory(self.path, skipped)
        if passed:
            remove_artifacts(self.path, {k: v for k, v in artifacts.items() if not k.startswith('debug/')}, skipped)
            artifacts = self.inventory(self.path, skipped)
        if passed and self.remove_empty_run(skipped):
            return False
        self._write({'state': 'passed' if passed else 'failed', 'finished': time.time(), 'artifacts': artifacts})
        return True

    def remove_empty_run(self, skipped: list[str]) -> bool:
        checked_path(self.path)
        directories = []
        for name in ('pytest', 'debug'):
            path = checked_path(self.path / name)
            if path.is_dir():
                for _ in walk_files(path, skipped, directories):
                    pass
        for path in reversed(directories):
            try:
                checked_path(path).rmdir()
            except (OSError, ValueError):
                pass
        marker = self.path / 'run.json'
        if set(self.path.iterdir()) != {marker}:
            return False
        marker.unlink()
        self.path.rmdir()
        return True


def retention_candidates(run: Path, *, now: float, skipped: list[str]) -> dict:
    """Authorize only unchanged entries recorded by a completed test run."""
    try:
        checked_path(run)
        marker = checked_path(run / 'run.json')
        if not stat.S_ISREG(marker.lstat().st_mode):
            return {}
        data = json.loads(marker.read_text(encoding='utf-8'))
        if data['version'] != 1 or data['run'] != run.name or data['state'] not in {'passed', 'failed'}:
            return {}
        age = now - data['finished']
        candidates = {}
        for relative, stamp in data['artifacts'].items():
            if age < (14 if relative.startswith('debug/') else 7 if data['state'] == 'failed' else 0) * DAY:
                continue
            path = checked_path(run / relative)
            if not path.is_relative_to(run) or path == run:
                continue
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISREG(info.st_mode) and disposable(run, path, info) and file_stamp(info) == stamp:
                candidates[relative] = stamp
        return candidates
    except (OSError, ValueError, KeyError, TypeError) as exc:
        skipped.append(f'{run}: {exc}')
        return {}
