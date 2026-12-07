"""Bounded, process-local revisions backed by original file bytes."""
from collections import OrderedDict
import os
import secrets
import threading

MAX_FILE = 16 * 1024 * 1024
_MAX_BYTES = 64 * 1024 * 1024
_versions = OrderedDict()
_lock = threading.Lock()
_retained = 0


def observe(path, raw):
    global _retained
    if len(raw) > MAX_FILE:
        raise ValueError('文件超过 16 MiB，请缩小后重新加载')
    path = os.path.normcase(os.path.realpath(path))
    with _lock:
        for revision, (saved_path, saved_raw) in reversed(_versions.items()):
            if saved_path == path and saved_raw == raw:
                _versions.move_to_end(revision)
                return revision
        while _versions and (len(_versions) >= 512 or _retained + len(raw) > _MAX_BYTES):
            _, (_, evicted) = _versions.popitem(last=False)
            _retained -= len(evicted)
        revision = 'observed-' + secrets.token_urlsafe(24)
        _versions[revision] = (path, raw)
        _retained += len(raw)
        return revision


def observed_bytes(path, revision):
    path = os.path.normcase(os.path.realpath(path))
    with _lock:
        saved = _versions.get(revision)
        if saved is None or saved[0] != path:
            return None
        _versions.move_to_end(revision)
        return saved[1]
