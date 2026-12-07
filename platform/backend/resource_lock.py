"""OS-owned resource leases shared by web services and local CLI processes.

Lock files are stable identities, never occupancy markers: only the operating
system byte/file lock decides ownership, including after a process is killed.
"""

import base64
import errno
import json
import os
from pathlib import Path
import tempfile
import time


DEFAULT_LOCK_DIR = Path(tempfile.gettempdir()) / 'lishuttle-resource-locks-v2'
OWNER_FIELDS = ('label', 'project', 'bin_dir', 'out_dir', 'operation', 'phase', 'sid')


class ResourceBusy(RuntimeError):
    code = 'RUNTIME_BUSY'

    def __init__(self, owner=None):
        self.owner = dict(owner or {})
        label = self.owner.get('label') or '另一平台或本地运行'
        super().__init__(f'运行资源正在被 {label} 使用，请等待结束后重试')


def normalize_resource(resource):
    return os.path.normcase(os.path.realpath(os.path.abspath(os.path.expanduser(os.fspath(resource)))))


def _lock_path(directory, resource):
    # Reversible encoding keeps distinct normalized paths distinct even on
    # case-insensitive filesystems. The fixed leaf separates prefix paths.
    encoded = base64.b32encode(os.fsencode(resource)).decode('ascii').rstrip('=').lower()
    if os.name == 'nt':
        absolute = os.path.abspath(directory)
        if not absolute.startswith('\\\\?\\'):
            absolute = ('\\\\?\\UNC\\' + absolute[2:] if absolute.startswith('\\\\')
                        else '\\\\?\\' + absolute)
        directory = Path(absolute)
    return directory.joinpath(*(encoded[i:i + 100] for i in range(0, len(encoded), 100)), 'resource.lock')


def _lock(stream):
    stream.seek(0)
    if os.name == 'nt':
        import msvcrt
        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock(stream):
    stream.seek(0)
    if os.name == 'nt':
        import msvcrt
        msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def _read_owner(path):
    try:
        with open(path, 'rb') as stream:
            # Byte zero is locked on Windows; metadata lives after that byte.
            stream.seek(1)
            owner = json.loads(stream.read(16384).decode('utf-8'))
        if not isinstance(owner, dict):
            return {}
        return {key: value for key, value in owner.items()
                if key in OWNER_FIELDS + ('pid', 'started_at') and
                isinstance(value, (str, int, float))}
    except (OSError, ValueError, UnicodeError):
        return {}


class ResourceLease:
    def __init__(self, resources, lock_dir=None, owner=None):
        self.resources = sorted({normalize_resource(item) for item in resources if item})
        self.lock_dir = Path(lock_dir) if lock_dir is not None else DEFAULT_LOCK_DIR
        self.owner = {key: value for key, value in (owner or {}).items()
                      if key in OWNER_FIELDS and isinstance(value, (str, int, float))}
        self.owner.update(pid=os.getpid(), started_at=time.time())
        self._streams = []

    def acquire(self):
        if self._streams:
            return self
        self.lock_dir.mkdir(parents=True, exist_ok=True)
        try:
            for resource in self.resources:
                path = _lock_path(self.lock_dir, resource)
                path.parent.mkdir(parents=True, exist_ok=True)
                stream = os.fdopen(os.open(path, os.O_RDWR | os.O_CREAT, 0o600), 'r+b', buffering=0)
                try:
                    # Windows supports a byte lock past EOF, so acquire before
                    # initializing; concurrent constructors cannot write byte 0.
                    _lock(stream)
                except OSError as exc:
                    stream.close()
                    if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                        raise ResourceBusy(_read_owner(path)) from exc
                    raise
                self._streams.append(stream)
                stream.seek(1)
                stream.write(json.dumps(self.owner, ensure_ascii=False).encode('utf-8'))
                stream.truncate()
            return self
        except BaseException:
            self.release()
            raise

    def release(self):
        streams, self._streams = self._streams, []
        for stream in reversed(streams):
            try:
                _unlock(stream)
            finally:
                stream.close()

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *_):
        self.release()
