"""Stable, chunked file copies and byte comparisons for run artifacts."""
from contextlib import contextmanager
import codecs
import os
from pathlib import Path
import shutil
import stat

CHUNK = 1024 * 1024


def stamp(info):
    return {key: getattr(info, 'st_' + key) for key in ('size', 'mtime_ns', 'ctime_ns', 'dev', 'ino')}


@contextmanager
def read_stable(path):
    path = Path(path)
    before = path.stat()
    if not stat.S_ISREG(before.st_mode):
        raise OSError('运行文件必须是普通文件')
    with path.open('rb') as stream:
        metadata = stamp(before)
        opened = stamp(os.fstat(stream.fileno()))
        # Windows path and handle queries can report different ctime values.
        identity = ('size', 'mtime_ns', 'dev', 'ino')
        if any(opened[key] != metadata[key] for key in identity
               if key not in ('dev', 'ino') or (opened[key] and metadata[key])):
            raise OSError('文件在打开期间发生变化')
        yield stream, dict(metadata, handle_ctime_ns=opened['ctime_ns'])
        if stamp(os.fstat(stream.fileno())) != opened or stamp(path.stat()) != metadata:
            raise OSError('文件在读取期间发生变化')


def copy_content(source, destination):
    with read_stable(source) as (original, metadata):
        shutil.copyfileobj(original, destination, CHUNK)
    return metadata


def same_content(first, second):
    with read_stable(first) as (left, left_info), read_stable(second) as (right, right_info):
        if left_info['size'] != right_info['size']:
            return False
        while True:
            chunk = left.read(CHUNK)
            if chunk != right.read(CHUNK):
                return False
            if not chunk:
                return True


def checked_schema_bytes(context):
    text = context.get('schema_text')
    if text is None:
        return None
    return (codecs.BOM_UTF8 if context.get('schema_bom') else b'') + text.encode('utf-8')


def matches_bytes(path, expected):
    with read_stable(path) as (stream, metadata):
        if metadata['size'] != len(expected):
            return False
        for start in range(0, len(expected), CHUNK):
            if stream.read(CHUNK) != expected[start:start + CHUNK]:
                return False
        return True
