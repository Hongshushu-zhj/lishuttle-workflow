"""Read-only assembly plans and one-use confirmations for the local workbench."""
import json
import os
from pathlib import Path
import secrets
import tempfile
import threading
import time


LIMIT = 128 * 1024 * 1024
_pending = {}
REQUEST_TTL = 3600
REQUEST_LIMIT = 128
_requests = {}
_request_lock = threading.Lock()


def submit(project, request_id, signature, commit):
    """Share a single commit result across retries without holding the project lock."""
    key = (project, request_id)
    with _request_lock:
        now = time.monotonic()
        for old_key, old in list(_requests.items()):
            if old['expires'] is not None and old['expires'] <= now:
                del _requests[old_key]
        record = _requests.get(key)
        if record is not None and record['signature'] != signature:
            return dict(ok=False, code='REQUEST_CONFLICT', error='该请求编号已用于其他装配参数')
        first = record is None
        if first:
            if len(_requests) >= REQUEST_LIMIT:
                return dict(ok=False, code='OPERATION_LIMIT', error='近期装配请求记录已满，请稍后重试')
            record = _requests[key] = dict(signature=signature, done=threading.Event(), expires=None)
    if not first:
        record['done'].wait()
        return record['result']
    result = dict(ok=False, code='ASSEMBLY_UNCONFIRMED', error='装配结果未确认，请检查目标文件后重新预览')
    try:
        result = commit()
    except Exception as exc:
        result['error'] = f"{result['error']}：{exc}"
    finally:
        with _request_lock:
            if result.get('code') == 'RUNTIME_BUSY':
                del _requests[key]
            record.update(result=result, expires=time.monotonic() + REQUEST_TTL)
            record['done'].set()
    return result


class Stale(ValueError):
    pass


class RecoveryRequired(OSError):
    def __init__(self, files, reason):
        self.files = files
        super().__init__(f'{reason}；请核对文件及恢复副本：{files}')


def content(path, limit=LIMIT):
    if any(p.is_symlink() or getattr(p, 'is_junction', lambda: False)() for p in (path, *path.parents)):
        raise ValueError(f'装配路径不能经过链接：{path}')
    try:
        with path.open('rb') as source:
            size = os.fstat(source.fileno()).st_size
            if size > limit:
                raise ValueError(f'装配预览超过大小限制：{path}')
            data = source.read(size + 1)
            if len(data) != size: raise Stale(f'读取期间文件已变化：{path}')
            if len(data) > limit: raise ValueError(f'装配预览超过大小限制：{path}')
            return data
    except FileNotFoundError:
        return None


def publish(path, old, new):
    if content(path) != old: raise Stale(f'文件已变化：{path}')
    if new is None:
        path.unlink(); return
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.' + path.name + '.', suffix='.tmp')
    try:
        with os.fdopen(fd, 'wb') as out:
            out.write(new); out.flush(); os.fsync(out.fileno())
        if content(path) != old: raise Stale(f'文件已变化：{path}')
        if old is None: os.link(tmp, path)
        else: os.replace(tmp, path)
    finally:
        try: Path(tmp).unlink(missing_ok=True)
        except OSError as exc:
            import warnings
            warnings.warn(f'临时文件未能清理：{tmp}：{exc}', RuntimeWarning)


class Plan:
    def __init__(self):
        self.original = {}; self.writes = {}; self.rows = []; self.size = 0; self.kept = set(); self._original_ids = set()

    def read(self, path):
        path = Path(path).absolute()
        if path not in self.original:
            value = content(path, LIMIT - self.size)
            self.original[path] = value; self._original_ids.add(id(value)); self.size += len(value or b'')
        return self.original[path]

    def write(self, path, data, reason, backup=False):
        path = Path(path).absolute(); old = self.read(path)
        previous = self.writes.get(path, old)
        action = '跳过' if previous == data else '删除' if data is None else '新增' if previous is None else '修改'
        self.rows.append(dict(path=str(path), action=action, reason=reason))
        if previous == data: return
        if backup and previous is not None: self.write(str(path) + '.bak', previous, '保留覆盖前的文件')
        if id(data) not in self._original_ids: self.size += len(data or b'')
        if self.size > LIMIT: raise ValueError('本次装配超过 128 MiB，请缩小装配范围')
        self.writes[path] = data

    def copy(self, source, destination, backup=False):
        data = self.read(source)
        if data is None: raise ValueError(f'找不到装配来源：{source}')
        self.write(destination, data, f'复制 {source}', backup=backup)

    def remove(self, path):
        self.write(path, None, '删除上次任务的临时配置')

    def keep(self, path, reason):
        self.kept.add(Path(path)); self.rows.append(dict(path=str(path), action='跳过', reason=reason))

    def apply(self):
        for path in self.kept:
            if not path.is_file() or path.is_symlink(): raise Stale(f'已有文件已变化：{path}')
        for path, old in self.original.items():
            if content(path) != old: raise Stale(f'预览后文件已变化：{path}')
        published = []; created_dirs = []
        try:
            for path, new in self.writes.items():
                if new is not None:
                    for parent in reversed(path.parents):
                        if not parent.exists():
                            try: parent.mkdir()
                            except FileExistsError: pass
                            else: created_dirs.append(parent)
                publish(path, self.original[path], new); published.append(path)
            for path, original in self.original.items():
                if content(path) != self.writes.get(path,original): raise Stale(f'装配期间文件已变化：{path}')
        except (OSError, ValueError) as failure:
            recovery = {}
            for path in reversed(published):
                old = self.original[path]
                try: publish(path, self.writes[path], old)
                except (OSError, ValueError):
                    if old is None: recovery[str(path)] = '原文件不存在'
                    else:
                        with tempfile.NamedTemporaryFile(prefix='lishuttle-recovery-', suffix='.bak', delete=False) as out:
                            out.write(old); recovery[str(path)] = out.name
            for directory in reversed(created_dirs):
                try: directory.rmdir()
                except OSError: pass  # Another writer may have populated this directory.
            if recovery: raise RecoveryRequired(recovery, failure) from failure
            raise


# The API holds PROJECT_LOCK while issuing and consuming previews.
def issue(key, plan, result):
    now = time.monotonic()
    for token, record in list(_pending.items()):
        if record[0] < now: del _pending[token]
    while _pending and (len(_pending) >= 16 or sum(r[2].size for r in _pending.values()) + plan.size > 2 * LIMIT):
        del _pending[next(iter(_pending))]
    token = secrets.token_urlsafe(24); _pending[token] = (now + 600, key, plan, result)
    return token


def consume(token, key):
    record = _pending.pop(token, None) if isinstance(token, str) else None
    if not record or record[0] < time.monotonic() or record[1] != key:
        raise Stale('装配预览已失效，请重新预览')
    return record[2:]


def prepare(env, body, func, task_id):
    import core
    import render_schema
    from parameter_catalog import parse_document
    from project_config import validate_runtime_schema_name
    from runtime_configs import resolve_runtime_config, _source_path
    from task_schema import project_sample_path, path_overrides, runtime_scene
    from vs_launch import sync_launch

    plan = Plan()
    project = Path(env['PROJECT_DIR']).resolve()
    build = (project / env['BUILD_SUBDIR']).resolve()
    if not build.is_relative_to(project) or build == project: raise ValueError('构建目录必须位于当前项目内')
    mode = body.get('source_mode', 'sample')
    if mode not in ('sample', 'existing', 'import'): raise ValueError('请选择有效的 XML 来源')
    name = body.get('job_name', '')
    schema = name + '.xml' if mode == 'sample' else body.get('destination_schema') or body.get('schema', '')
    validate_runtime_schema_name(schema)
    dest = resolve_runtime_config(env, schema)
    if not dest.is_relative_to(build): raise ValueError('运行目录不在所选构建目录内')
    if mode != 'sample':
        source = dest if mode == 'existing' else _source_path(body.get('source', ''))
        raw = plan.read(source)
        if raw is None: raise ValueError(f'找不到运行 XML：{source}')
        doc = parse_document(raw)
        same = dest.is_file() and os.path.samefile(source, dest)
        if not same and (plan.read(dest) is not None or plan.read(str(dest) + '.manifest.json') is not None):
            raise ValueError('目标 XML 或同名装配记录已存在，请选择其他目标名称')
        plan.write(dest, raw, '保留当前运行 XML' if same else '保存外部 XML 的本地副本')
        output = doc['values'].get('PathlossDirectory', '')
        out_dir = (build / 'Bin' / output / doc['name']).resolve().as_posix() if output and doc['name'] else ''
        city_kind = runtime_scene(doc['values'])
        report = dict(source=str(source), destination=str(dest), runtime_name=doc['name'], out_dir=out_dir, changes=[], warnings=[])
        inputs = core.schema_inputs(schema, doc)
        result = dict(ok=True, imported=not same, job=dict(schema=schema, name=doc['name'], func=func, taskId=task_id,
                      outDir=out_dir, mode='existing'), inputs=inputs, validation_required=True)
    else:
        if not name or not name.replace('-', '').replace('_', '').isalnum(): raise ValueError('任务名只能包含字母、数字、-、_')
        requested = body.get('task') or {}
        task = next((dict(t) for t in core.scan_tasks()[0] if t['name'] == requested.get('name') and
                     Path(t['dir']).resolve() == Path(requested.get('dir', '')).resolve()), None)
        if task is None: raise ValueError('请重新选择当前项目的工参任务')
        city = body.get('city', '')
        city_item = next((c for c in core.scan_cities()[0] if c['name'] == city), None)
        if city_item is None: raise ValueError('请重新选择当前项目的地图')
        city_kind = 'indoor' if func in ('predindoor','plindoor','indoorrays') else city_item['kind']
        if city_kind == 'indoor': func = {'pl':'plindoor','pred':'predindoor'}.get(func,func)
        reuse = bool(body.get('use_existing_schema')); chosen = body.get('engineering_file')
        task['engineering_file'] = core.validate_engineering(task, chosen) if not reuse or chosen or body.get('sync_engineering') else ''
        if reuse:
            source = next((e['path'] for e in task['schema_candidates'] if e['path'] == body.get('schema_source')), None)
            polygon = body.get('polygon_file') or ''
            if not source or (polygon and polygon not in task.get('txts', [])): raise ValueError('配置来源或区域文件已变化，请重新选择')
            overrides = path_overrides(body.get('path_overrides', {}))
            if set(overrides) & {'EngineeringFilePath','PolygonFilePath'}: raise ValueError('请通过工参和区域选择器修改路径')
            task.update(schema_source=source, sync_engineering=body.get('sync_engineering'), polygon_file=polygon, path_overrides=overrides)
        else: source = project_sample_path(env, city_kind == 'indoor')
        if plan.read(source) is None: raise ValueError(f'找不到 XML 来源：{source}')
        profile = env.get('PROJECT_PROFILE_ID') or project.name
        if Path(profile).name != profile or profile in ('.','..'): raise ValueError('项目编号无效')
        job_path = Path(core.JOBS_DIR) / profile / 'build-v2' / build.relative_to(project) / ('web-' + name + '.env')
        data = core.build_job_env(name,func,task_id,task,city,city_kind,prepare=True).replace(b'PLATFORM_JOB_SCOPE="build-v1"', b'PLATFORM_JOB_SCOPE="build-v2"')
        plan.write(job_path,data,'保存任务配置',backup=True)
        job = {}
        for line in data.decode().splitlines():
            if line.startswith('#') or not line: continue
            key, value = line.split('=', 1)
            job[key] = value[1:-1] if value.startswith('"') and value.endswith('"') else value
        try: report = render_schema.do_render(env,job,'local-win',str(job_path),core.ENV_FILE,plan=plan)
        except SystemExit as exc: raise ValueError(str(exc)) from exc
        status = 'missing_inputs' if report['missing_inputs'] else 'ready'
        result = dict(ok=True, schema_ok=True, generated=True, render_status=status, render_exit=int(status!='ready'),
                      render_output='\n'.join(report['warnings']), assembly_status='applied', job_file=str(job_path),
                      schema_name=schema, task_id=task_id, func=func, runtime_name=report['runtime_name'], out_dir=report['out_dir'])
    result['base_resources'] = core.ensure_runtime_resources(env, transaction=plan)
    if mode == 'sample':
        groups = [g for g, enabled in [('antenna', task.get('has_antennas') and body.get('copy_antennas')), ('model', not reuse and body.get('copy_files'))] if enabled]
        result['copied'] = core.assemble_files(task,env,groups=groups,transaction=plan)
    previous = body.get('previous_schema', '')
    if previous: validate_runtime_schema_name(previous)
    result['vs_launch'] = sync_launch(env,schema,func,task_id,city_kind,core.scan_functions(str(project)),previous_schema=previous,plan=plan)
    if Path(source).absolute() in plan.writes: raise ValueError('装配不能修改源 XML')
    allowed = [build / 'Bin', project / '.vs', Path(core.JOBS_DIR).resolve()]
    if any(not any(p.resolve().is_relative_to(root) for root in allowed) for p in plan.writes): raise ValueError('装配目标超出项目范围')
    return plan, report, result
