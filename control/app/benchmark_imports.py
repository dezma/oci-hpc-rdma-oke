"""Browse one operator-approved results directory and import immutable CSV snapshots."""
from contextlib import contextmanager, ExitStack
import csv
import hashlib
import os
from pathlib import Path
import stat

from . import benchmarks as bench, db

LIMIT = 1_000_000
_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def shared_root():
    path = Path(os.environ.get('HPC_CONTROL_BENCHMARK_IMPORT_DIR', str(db.DB_PATH.parent/'benchmark-imports')))
    if not path.is_absolute() or path == Path('/') or '..' in path.parts:
        raise ValueError('Configure a dedicated absolute benchmark results directory on the operator.')
    return path


def _parts(relative):
    parts = relative.split('/') if relative else []
    if (len(parts) > 12 or len(relative) > 1024 or
        any(not p or p.startswith('.') or len(p.encode())>255 or '\\' in p or
            any(ord(c)<32 or ord(c)==127 for c in p) for p in parts)):
        raise ValueError('Choose a folder inside the shared results directory.')
    return parts


@contextmanager
def _directory(relative):
    parts = _parts(relative)
    with ExitStack() as stack:
        try:
            fd = os.open(shared_root(), _DIR)
        except OSError as e:
            raise ValueError(f'The shared results directory is unavailable: {shared_root()}. Check its location and read permissions on the operator.') from e
        stack.callback(os.close, fd)
        try:
            for part in parts:
                fd = os.open(part, _DIR, dir_fd=fd)
                stack.callback(os.close, fd)
            yield fd
        except OSError as e:
            raise ValueError('The selected folder or CSV is unavailable. Refresh the folder and check its read permissions.') from e


def _csv_stat(s):
    return stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and 0 < s.st_size <= LIMIT


def browse(relative):
    folders, file, note = [], None, ''
    with _directory(relative) as directory:
        # Bound work even for a misconfigured mount. Never recurse or open a file to list a folder.
        with os.scandir(directory) as entries:
            for count, e in enumerate(entries):
                if count >= 2048:
                    note = 'Only the first 2,048 directory entries were inspected. Use a smaller results directory.'
                    break
                if e.name.startswith('.'): continue
                if e.name=='runs.csv': continue
                try:
                    _parts((relative+'/' if relative else '')+e.name)
                    if e.is_dir(follow_symlinks=False): folders.append(e.name)
                except (ValueError,OSError,UnicodeError):
                    continue
        try:
            s = os.stat('runs.csv',dir_fd=directory,follow_symlinks=False)
            if _csv_stat(s):
                file={'bytes':s.st_size,'modified':s.st_mtime}
            else:
                note='runs.csv must be a regular file with no links between 1 byte and 1 MB.'
        except FileNotFoundError:
            pass
    return {'root':str(shared_root()),'directory':relative,'folders':sorted(folders),'file':file,'note':note}


def _snapshot(relative):
    with _directory(relative) as directory:
        s = os.stat('runs.csv',dir_fd=directory,follow_symlinks=False)
        if not _csv_stat(s): raise ValueError('Choose a regular runs.csv file up to 1 MB. Links are not accepted.')
        f = os.open('runs.csv',os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC,dir_fd=directory)
        with os.fdopen(f,'rb') as src:
            now=os.fstat(f)
            if not _csv_stat(now) or (now.st_dev,now.st_ino)!=(s.st_dev,s.st_ino):
                raise ValueError('The CSV changed. Refresh the folder and preview it again.')
            data=src.read(LIMIT+1)
            if len(data)!=now.st_size or os.fstat(f).st_mtime_ns!=now.st_mtime_ns:
                raise ValueError('The CSV changed. Preview it again after the write finishes.')
    try:
        return data.decode('utf-8-sig'),hashlib.sha256(data).hexdigest()
    except UnicodeError as e:
        raise ValueError('Choose a UTF-8 benchmark runs.csv.') from e


def preview(relative):
    body,digest=_snapshot(relative)
    try: rows=bench.parse_rows(body)
    except csv.Error as e: raise ValueError('Invalid benchmark CSV.') from e
    passed=sum(r['status']=='passed' for r in rows)
    return {'sha256':digest,'trials':len(rows),'passed':passed,'failed':len(rows)-passed,
            'apps':sorted({r['app'] for r in rows})}


def import_reviewed(relative, reviewed):
    body,digest=_snapshot(relative)
    if digest!=reviewed: raise ValueError('The CSV changed after preview. Preview the current file before importing.')
    source={'type':'operator','directory':relative,'sha256':digest}
    return bench.import_csv(body,source=source)
