"""Disk-backed local run records and immutable copies of their evidence.

Only explicitly selected files are copied. Original products are never moved,
and shared engine logs are labelled as changed during a run, not as exclusive
evidence of that run. Validation conclusions remain frozen even if the current
products change or an archive copy fails.
"""

from datetime import datetime, timezone
import copy
import json
import os
from pathlib import Path
import re
import tempfile
import threading
import warnings
import xml.etree.ElementTree as ET

from run_files import CHUNK as _CHUNK, checked_schema_bytes, copy_content, matches_bytes, read_stable, same_content


_SESSION_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,79}\Z')


def _now():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds')


def _project_path(value):
    if not isinstance(value, (str, Path)) or not value or '\0' in str(value):
        return None
    try:
        return Path(value).resolve()
    except (OSError, ValueError, RuntimeError):
        return None


def _pid_alive(pid):
    """Check liveness without sending a signal (especially on Windows)."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel.GetExitCodeProcess.restype = wintypes.BOOL
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ctypes.get_last_error() == 5  # access denied is not evidence of death
        try:
            code = wintypes.DWORD()
            return not kernel.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value == 259
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _archive_stamp(path):
    with read_stable(path) as (_, metadata):
        return metadata


def _json_bytes(value):
    return json.dumps(value, ensure_ascii=False, indent=2, default=str).encode('utf-8')


def _json_copy(value):
    return json.loads(_json_bytes(value))


def _cleanup_temporary(path):
    try:
        path.unlink(missing_ok=True)
    except OSError as error:
        # Cleanup cannot undo a committed replace or mask an earlier I/O error.
        try:
            warnings.warn(f'运行历史临时文件待清理：{path}；{error}', RuntimeWarning, stacklevel=2)
        except RuntimeWarning:
            pass


def _atomic_json(path, value):
    """Replace metadata on the same filesystem without a partially written JSON."""
    descriptor, name = tempfile.mkstemp(prefix='.session-', suffix='.tmp', dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, 'wb') as destination:
            destination.write(_json_bytes(value))
            destination.flush()
            os.fsync(destination.fileno())
        os.replace(temporary, path)
    finally:
        _cleanup_temporary(temporary)


def compare_xml(before, after):
    def fields(raw):
        try:
            root = ET.fromstring(raw)
        except ET.ParseError as exc:
            raise ValueError(f'运行配置 XML 无法解析：{exc}') from exc
        if root.tag != 'RuntimeSchema':
            raise ValueError('运行配置缺少 RuntimeSchema 根节点')
        values = {}

        def visit(node, path, depth):
            if depth > 100:
                raise ValueError('运行配置的 XML 嵌套超过比较上限')
            text = node.text or ''
            if node is not root or text.strip():
                values[path] = text if not len(node) or text.strip() else ''
            for attr, value in node.attrib.items():
                values[path + '/@' + attr] = value
            counts = {}
            for child in node:
                counts[child.tag] = counts.get(child.tag,0) + 1
                child_path = f'{path}/{child.tag}[{counts[child.tag]}]'
                visit(child,child_path,depth+1)
                if (child.tail or '').strip():
                    values[child_path + '/following-text()'] = child.tail

        visit(root,'/RuntimeSchema',0)
        return values

    old, new = fields(before), fields(after)
    return [dict(path=path, action='added' if path not in old else 'removed' if path not in new else 'changed',
                 old=old.get(path), current=new.get(path))
            for path in dict.fromkeys([*old,*new]) if old.get(path) != new.get(path)]


class RunHistory:
    """A lazily created store; constructing or reading an absent store is read-only."""

    def __init__(self, root):
        self.root = Path(root).resolve()
        self._lock = threading.RLock()

    def _directory(self, sid):
        key = str(sid)
        if not _SESSION_ID.fullmatch(key) or isinstance(sid, bool):
            raise ValueError('无效的运行会话编号')
        directory = self.root / key
        if not directory.resolve().is_relative_to(self.root):
            raise ValueError('运行会话路径超出历史目录')
        return directory

    def _read(self, sid):
        path = self._directory(sid) / 'session.json'
        try:
            with path.open(encoding='utf-8') as source:
                record = json.load(source)
            if (not isinstance(record, dict) or record.get('version') != 1 or
                    str(record.get('sid')) != str(sid) or
                    not isinstance(record.get('context'), dict) or
                    not isinstance(record.get('archive'), dict)):
                return None
            return record
        except (FileNotFoundError, json.JSONDecodeError, UnicodeError):
            return None

    def _write(self, record):
        _atomic_json(self._directory(record['sid']) / 'session.json', record)

    def _copy_file(self, source, destination, expected=None, previous=None):
        """Publish a stable copy after checking its bytes against any reference."""
        destination = Path(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        descriptor, name = tempfile.mkstemp(prefix='.archive-', suffix='.tmp', dir=destination.parent)
        temporary = Path(name)
        try:
            with os.fdopen(descriptor, 'wb') as archived:
                metadata = copy_content(source, archived)
                archived.flush()
                os.fsync(archived.fileno())
            if expected is not None:
                equal = matches_bytes(temporary, expected) if isinstance(expected, bytes) else same_content(temporary, expected)
                if not equal:
                    raise OSError('文件内容与本次检查时的副本不一致')
            if previous is not None and same_content(temporary, previous):
                return None
            os.replace(temporary, destination)
            return {'size': metadata['size'], 'mtime_ns': metadata['mtime_ns']}
        finally:
            _cleanup_temporary(temporary)

    def _previous_log(self, sid, index):
        return self._directory(sid) / 'inputs' / f'.previous-log-{index}'

    @staticmethod
    def _source_path(value, cwd):
        path = Path(value)
        return (path if path.is_absolute() else Path(cwd) / path).resolve()

    @staticmethod
    def _log_paths(context, cwd):
        paths = []
        for directory in (context.get('bin_dir') or cwd, context.get('out_dir')):
            if directory:
                path = str(Path(directory).resolve() / 'uplan.log')
                if path not in paths:
                    paths.append(path)
        return paths

    def create(self, sid, label, context, command, cwd, baseline=None):
        with self._lock:
            directory = self._directory(sid)
            directory.mkdir(parents=True, exist_ok=False)
            context = _json_copy(context or {})
            record = {'version': 1, 'sid': sid, 'label': str(label), 'status': 'running',
                      'exit': None, 'created_at': _now(), 'finished_at': None,
                      'owner_pid': os.getpid(), 'command': _json_copy(command), 'cwd': str(cwd),
                      'context': context, 'baseline': _json_copy(baseline), 'result': None,
                      'cancelled': False, 'internal_error': '', 'snapshots': [],
                      'snapshot_issues': [], 'log_baseline': {},
                      'archive': {'status': 'pending', 'dir': str(directory), 'files': [], 'issues': []}}
            for name, value in (('context', context), ('command', command), ('baseline', baseline)):
                path = directory / (name + '.json')
                _atomic_json(path, value)
            schema_value = context.get('schema_path')
            if not schema_value and context.get('bin_dir') and context.get('schema_name'):
                schema_value = str(Path(context['bin_dir']) / 'runtimelibrary' / context['schema_name'])
            if schema_value:
                schema = self._source_path(schema_value, cwd)
                for kind, source in (('schema', schema), ('manifest', Path(str(schema) + '.manifest.json'))):
                    if kind == 'manifest' and not source.exists():
                        continue
                    target = directory / 'inputs' / (kind + ('.xml' if kind == 'schema' else '.json'))
                    try:
                        info = self._copy_file(source, target,
                            checked_schema_bytes(context) if kind == 'schema' else None)
                        record['snapshots'].append(dict(kind=kind, source=str(source), archive_path=str(target), **info))
                    except OSError as error:
                        record['snapshot_issues'].append({'path': str(source), 'message': str(error)})
            try:
                for index, path in enumerate(self._log_paths(context, cwd)):
                    try:
                        self._copy_file(path, self._previous_log(sid, index))
                        record['log_baseline'][path] = 'copied'
                    except FileNotFoundError:
                        record['log_baseline'][path] = 'missing' if not Path(path).exists() else 'unreadable'
                    except OSError:
                        record['log_baseline'][path] = 'unreadable'
                (directory / 'console.log').touch(exist_ok=False)
                self._write(record)
            except BaseException:
                self._discard_previous_logs(record)
                raise
            return copy.deepcopy(record)

    def append(self, sid, line):
        self.append_lines(sid, (line,))

    def append_lines(self, sid, lines):
        with self._lock:
            if not (self._directory(sid) / 'session.json').is_file():
                raise KeyError('会话不存在')
            with (self._directory(sid) / 'console.log').open('a', encoding='utf-8', newline='\n') as log:
                log.writelines(str(line).rstrip('\r\n') + '\n' for line in lines)

    def _discard_previous_logs(self, record):
        for index, state in enumerate(record.get('log_baseline', {}).values()):
            if state == 'copied':
                _cleanup_temporary(self._previous_log(record['sid'], index))

    def _archive_entry(self, record, source, kind, expected=None, previous=None, **extra):
        source = Path(source)
        files = record['archive']['files']
        suffix = source.suffix.lower()
        if not re.fullmatch(r'\.[a-z0-9]{1,19}', suffix):
            suffix = ''
        destination = self._directory(record['sid']) / 'artifacts' / f'{len(files) + 1}{suffix}'
        entry = dict(kind=kind, source=str(source), path=str(source), status='archived', **extra)
        try:
            if kind == 'artifact' and source.resolve() != source:
                raise OSError('产物路径已变化或经过链接')
            info = self._copy_file(source, destination, expected=expected, previous=previous)
            if info is None:
                return
            entry.update(info, archive_path=str(destination))
            if expected is not None:
                entry['verified_copy'] = _archive_stamp(destination)
        except OSError as error:
            if kind == 'engine_log' and isinstance(error, FileNotFoundError) and not source.exists():
                return
            entry.update(status='unavailable', error=str(error))
            record['archive']['issues'].append({'path': str(source), 'message': str(error)})
        files.append(entry)

    def finish(self, sid, status, exit_code, result, cancelled=False, internal_error='', validated=None):
        with self._lock:
            record = self._read(sid)
            if record is None:
                raise KeyError('会话不存在')
            if record.get('finished_at'):
                return copy.deepcopy(record)
            record.update(status=status, exit=exit_code, result=_json_copy(result),
                          cancelled=bool(cancelled), internal_error=str(internal_error or ''), finished_at=_now())
            record['archive'] = {'status': 'complete', 'dir': str(self._directory(sid)), 'files': [], 'issues': []}
            report = record['result'] if isinstance(record['result'], dict) else {}
            candidates = {}
            base = report.get('dir') or record['cwd']
            for item in list(report.get('files') or []) + list((report.get('artifacts') or {}).get('checked') or []):
                if not isinstance(item, dict):
                    continue
                value = item.get('path') or item.get('rel')
                if not value:
                    continue
                path = Path(value)
                source = Path(os.path.abspath(path if path.is_absolute() else Path(base) / path))
                key = os.path.normcase(str(source))
                candidates.setdefault(key, source)
            references = {os.path.normcase(str(path)): copy for path, copy in (validated or {}).items()}
            for key, source in candidates.items():
                self._archive_entry(record, source, 'artifact', expected=references.get(key))
            for index, (value, earlier) in enumerate(record.get('log_baseline', {}).items()):
                if earlier in ('missing', 'copied'):
                    previous = self._previous_log(sid, index) if earlier == 'copied' else None
                    self._archive_entry(record, value, 'engine_log', previous=previous,
                                        attribution='changed_during_run' if previous else 'new_during_run')
                elif Path(value).is_file():
                    record['archive']['issues'].append({'path': value, 'message': '缺少运行前日志副本，无法确认本次来源'})
            if record['archive']['issues'] or record['snapshot_issues']:
                record['archive']['status'] = 'incomplete'
            try:
                self._write(record)
            finally:
                self._discard_previous_logs(record)
            return copy.deepcopy(record)

    def get(self, sid):
        with self._lock:
            try:
                record = self._read(sid)
            except ValueError:
                return None
            if record and record.get('status') in ('running', 'finalizing') and not _pid_alive(record.get('owner_pid')):
                record.update(status='interrupted', finished_at=_now(), exit=None,
                              internal_error='平台进程已结束，本次运行未完成收尾')
                record['result'] = {'verdict': 'unconfirmed', 'issues': [
                    {'severity': 'warning', 'code': 'RUN_INTERRUPTED', 'message': record['internal_error']}]}
                record['archive']['status'] = 'incomplete'
                record['recovery_persisted'] = True
                try:
                    self._write(record)
                    self._discard_previous_logs(record)
                except OSError as error:
                    record['recovery_persisted'] = False
                    record['internal_error'] += f'；中断状态保存失败：{error}'
                    record['result']['issues'].append({'severity': 'warning',
                        'code': 'HISTORY_RECOVERY_SAVE_FAILED', 'message': str(error)})
            return copy.deepcopy(record)

    def project_record(self, sid, project):
        with self._lock:
            directory = self._directory(sid)
            if any(p.is_symlink() or getattr(p, 'is_junction', lambda: False)() for p in (directory,directory/'session.json')):
                raise ValueError('运行历史不能经过链接')
            record = self._read(sid)
        recorded = (record or {}).get('context', {}).get('project')
        requested = _project_path(project)
        if requested is None or _project_path(recorded) != requested:
            raise ValueError('当前项目没有该运行会话')
        return record

    def archived_schema(self, sid, project):
        from confirmed_assembly import content
        record = self.project_record(sid, project)
        expected = self._directory(sid) / 'inputs' / 'schema.xml'
        if not any(item.get('kind') == 'schema' and item.get('archive_path') == str(expected)
                   for item in record.get('snapshots', [])):
            return None
        return content(expected, 2 * _CHUNK)

    def list(self, project='', limit=20, offset=0):
        requested = _project_path(project)
        if (project and requested is None) or not self.root.exists():
            return []
        records = []
        for directory in self.root.iterdir():
            if not directory.is_dir():
                continue
            try:
                record = self.get(directory.name)
            except (OSError, ValueError):
                continue
            if record and (requested is None or _project_path(record['context'].get('project')) == requested):
                records.append(record)
        records.sort(key=lambda item: (item.get('created_at', ''), str(item.get('sid', ''))), reverse=True)
        offset, limit = max(0, int(offset)), max(0, int(limit))
        return records[offset:offset + limit]

    def output(self, sid, since=0, limit=None):
        record = self.get(sid)
        if record is None:
            return {'error': '会话不存在', 'code': 'SESSION_NOT_FOUND'}
        since = max(0, int(since))
        limit = None if limit is None else max(0, int(limit))
        lines, total = [], 0
        try:
            with (self._directory(sid) / 'console.log').open(encoding='utf-8', errors='replace') as log:
                for total, line in enumerate(log, start=1):
                    if total > since and (limit is None or len(lines) < limit):
                        lines.append(line.rstrip('\r\n'))
        except FileNotFoundError:
            pass
        return dict(lines=lines, total=total, next=min(since, total) + len(lines),
                    next_since=min(since, total) + len(lines),
                    has_more=since + len(lines) < total,
                    **{key: copy.deepcopy(record.get(key)) for key in
                       ('status', 'exit', 'label', 'context', 'result', 'cancelled', 'internal_error', 'archive')})

    def current(self, sid):
        record = self.get(sid)
        files = []
        if record:
            for archived in record.get('archive', {}).get('files', []):
                if archived.get('kind') != 'artifact':
                    continue
                item = {'path': archived['source'], 'status': 'unconfirmed'}
                try:
                    item['size'] = Path(archived['source']).stat().st_size
                except FileNotFoundError:
                    item['status'] = 'missing'
                except OSError as error:
                    item['error'] = str(error)
                else:
                    if archived.get('verified_copy') and archived.get('archive_path'):
                        try:
                            archive = Path(archived['archive_path'])
                            directory = self._directory(sid).resolve()
                            if archive.resolve() != archive or not archive.is_relative_to(directory / 'artifacts'):
                                raise OSError('归档文件位于会话产物目录之外')
                            if _archive_stamp(archive) != archived['verified_copy']:
                                raise OSError('归档文件自保存后已变化')
                            equal = same_content(archived['source'], archive)
                            if _archive_stamp(archive) != archived['verified_copy']:
                                raise OSError('归档文件在比较期间发生变化')
                            item['status'] = 'matched' if equal else 'changed'
                        except OSError as error:
                            item['error'] = str(error)
                files.append(item)
        states = {item['status'] for item in files}
        status = ('missing' if 'missing' in states else 'changed' if 'changed' in states else
                  'unconfirmed' if not states or 'unconfirmed' in states else 'matched')
        return {'status': status, 'files': files}
