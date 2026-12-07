"""Manage one build, preflight and simulation request across process sessions."""
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
import re
import threading
import time
import uuid
import xml.etree.ElementTree as ET

import core
from run_guard import RuntimeBusy
from run_files import checked_schema_bytes

MSVC = re.compile(r'^\s*(.+?)\((\d+)(?:,(\d+))?\)\s*:\s*(fatal error|error|warning|note|致命错误|错误|警告|注意)(?:\s+([A-Z]+\d+))?\s*:\s*(.*)$', re.I)
GNU = re.compile(r'^\s*(.+?):(\d+)(?::(\d+))?:\s*(fatal error|error|warning|note):\s*(.*)$', re.I)


def diagnostics(lines, since):
    items = []
    for number, raw in enumerate(lines, since + 1):
        match = MSVC.match(raw)
        if match:
            path, line, column, severity, code, message = match.groups()
        else:
            match = GNU.match(raw)
            if not match:
                continue
            path, line, column, severity, message = match.groups()
            option = re.search(r'\[(-W[^\]]+)\]\s*$', message)
            code = option[1] if option else ''
        severity = {'致命错误':'error','错误':'error','警告':'warning','注意':'note','fatal error':'error'}.get(severity.lower(), severity.lower())
        items.append(dict(file=path, line=int(line), column=int(column) if column else None, severity=severity,
                          code=code or '', message=message, log_line=number))
    return items


class Rejected(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def task_inputs(schema):
    path = Path(core.schema_path(schema))
    with path.open('rb') as f:
        raw = f.read(8 * 1024 * 1024 + 1)
    if len(raw) > 8 * 1024 * 1024:
        raise ValueError('运行 XML 超过 8 MiB，无法保存本次任务输入')
    root = ET.fromstring(raw)
    field = root.find('EngineeringFilePath')
    csv = None
    if field is not None and (field.text or '').strip():
        eng = (path.parent.parent / field.text.strip()).resolve()
        try:
            stat = eng.stat(); csv = (str(eng), stat.st_size, stat.st_mtime_ns)
        except FileNotFoundError:
            csv = (str(eng), None, None)
    return path, raw, csv


def fail(code, message):
    return dict(ok=False, code=code, error=message)


class BuildChain:
    def __init__(self):
        self.lock = threading.RLock()
        self.records = {}
        self.active = None
        self.closed = False

    def active_sessions(self):
        with self.lock:
            if not self.active:
                return None
            view = self.records[self.active]['view']
            return {key:view[key] for key in ('operation_id','phase','build_sid','run_sid')}

    def status(self, oid):
        with self.lock:
            record = self.records.get(oid)
            return deepcopy(record['view']) if record else fail('OPERATION_NOT_FOUND','没有此编译运行操作')

    def submit(self, body):
        keys = ('_project','_revision','preset','request_id','schema','func','task_id')
        if not isinstance(body,dict) or body.get('saved') is not True or not all(isinstance(body.get(k),str) and body[k] for k in keys):
            return fail('INVALID_BUILD_REQUEST','请保存任务并指定项目、配置版本、预设和请求编号')
        project, revision, preset, rid, schema, func, task_id = signature = tuple(body[k] for k in keys)
        if not re.fullmatch(r'[\w.-]{1,80}',rid) or not re.fullmatch(r'[0-9]{1,10}',task_id) or int(task_id)>2147483647:
            return fail('INVALID_BUILD_REQUEST','请求编号或任务 ID 无效')
        with self.lock:
            if self.closed:
                return fail('SERVICE_STOPPING','服务正在停止')
            now = time.monotonic()
            for oid, r in list(self.records.items()):
                if r['end'] and now-r['end']>3600:
                    del self.records[oid]; continue
                if (project,rid)==(r['signature'][0],r['signature'][3]):
                    return self.status(oid) if signature == r['signature'] else fail('REQUEST_CONFLICT','该请求编号已用于其他参数')
            if self.active:
                return fail('RUNTIME_BUSY','已有编译运行操作正在执行')
            if len(self.records) >= 128:
                return fail('OPERATION_LIMIT','一小时内的操作记录已满，请稍后重试')
            oid = uuid.uuid4().hex
            try:
                with core.RUNTIME.operation('增量编译并运行') as token:
                    env = core.load_env()
                    if (project,revision,preset)!=(env.get('PROJECT_DIR','').replace('\\','/'),env.get('PROJECT_PROFILE_REVISION'),env.get('PRESET')):
                        raise Rejected('INPUT_CHANGED','当前项目、配置版本或构建预设已变化')
                    core.RUNTIME.acquire_resources(token,core.runtime_resources(env,source=True))
                    if func not in {f['name'] for f in core.ordered_functions()}:
                        raise ValueError('项目不支持所选运行功能')
                    inputs = task_inputs(schema)
                    sid, msg = core.start_toolkit('build', operation_id=oid)
                    if sid is None:
                        raise ValueError(msg)
                view = dict(ok=True,operation_id=oid,phase='building',build_sid=sid,run_sid=None,code='',diagnostics=[])
                r = self.records[oid] = dict(signature=signature,view=view,cancel=False,end=0,done=threading.Event())
                self.active = oid
                try:
                    threading.Thread(target=self._follow,args=(r,env,inputs),daemon=True).start()
                except RuntimeError:
                    core.RUNNER.stop(sid); self.active=None; del self.records[oid]; raise
                return deepcopy(view)
            except RuntimeBusy as exc:
                return exc.response()
            except (ValueError,OSError,ET.ParseError) as exc:
                return fail(getattr(exc,'code','INVALID_BUILD_REQUEST'),str(exc))

    def _follow(self,r,env,inputs):
        v = r['view']; schema,func,task_id = r['signature'][-3:]

        def verify():
            if r['cancel']:
                raise Rejected('CANCELLED','操作已取消')
            try:
                unchanged = core.load_env()==env and task_inputs(schema)==inputs
            except (OSError, ValueError, ET.ParseError):
                unchanged = False
            if not unchanged:
                raise Rejected('INPUT_CHANGED','项目配置、运行 XML 或工参文件已变化')
            model = core.cmake_model.inspect_build(env)
            v['build_status'] = model
            if model['build_state']!='ready':
                raise Rejected('BUILD_NOT_READY',model.get('reason') or '目标程序与成功构建记录不一致')
            return Path(model['exe_path'])

        @contextmanager
        def launch_guard(context):
            with self.lock:
                if verify()!=Path(context['exe']):
                    raise Rejected('BUILD_NOT_READY','运行前检查选定的程序与构建目标不一致')
                checked = checked_schema_bytes(context)
                if checked is not None and checked != inputs[1]:
                    raise Rejected('INPUT_CHANGED','运行前检查读取的 XML 已变化')
                yield

        try:
            build = core.RUNNER.wait_result(v['build_sid'])
            if r['cancel'] or build.get('cancelled'):
                raise Rejected('CANCELLED','编译运行操作已取消')
            if build.get('exit') != 0 or build.get('internal_error') or (build.get('result') or {}).get('verdict') != 'success':
                with self.lock:
                    if core.load_env() == env:
                        v['build_status'] = core.cmake_model.inspect_build(env)
                raise Rejected('BUILD_FAILED',build.get('internal_error') or '编译未成功，请查看编译会话日志')
            with core.RUNTIME.operation('编译后的运行前检查') as token:
                core.RUNTIME.acquire_resources(token,core.runtime_resources(env,source=True))
                with self.lock:
                    verify(); v['phase']='checking'
                sid, message = core.start_lishuttle(schema,func,task_id,launch_guard=launch_guard)
                if sid is None:
                    raise Rejected('PREFLIGHT_FAILED',message)
                with self.lock:
                    v.update(phase='running',run_sid=sid)
                    if r['cancel']:
                        core.RUNNER.stop(sid)
            result = core.RUNNER.wait_result(sid)
            if r['cancel'] or result.get('cancelled'):
                raise Rejected('CANCELLED','仿真已取消')
            if result.get('exit')!=0 or result.get('internal_error') or result.get('result',{}).get('verdict')=='failed':
                raise Rejected('RUN_FAILED',result.get('internal_error') or '仿真失败，请查看运行会话')
            final = dict(phase='done')
        except Exception as exc:
            code = getattr(exc,'code','OPERATION_FAILED')
            issues = []
            if isinstance(exc,core.PreflightRejected):
                code,issues='PREFLIGHT_FAILED',exc.report['issues']
            final = dict(failed_stage=v['phase'],phase='cancelled' if code=='CANCELLED' else 'failed',code=code,error=str(exc),diagnostics=issues)
        finally:
            with self.lock:
                v.update(final); self.active=None; r['end']=time.monotonic(); r['done'].set()

    def cancel(self,oid):
        with self.lock:
            if oid != self.active or not oid:
                return self.status(oid)
            r = self.records[oid]; r['cancel']=True
            v = r['view']; core.RUNNER.stop(v['run_sid'] or v['build_sid'])
            return self.status(oid)

    def stop_session(self,sid):
        with self.lock:
            if self.active:
                v = self.records[self.active]['view']
                if sid in (v['build_sid'],v['run_sid']):
                    self.cancel(self.active); return True
            return core.RUNNER.stop(sid)

    def wait(self,oid,timeout=None):
        with self.lock:
            event=self.records[oid]['done']
        return event.wait(timeout)

    def shutdown(self):
        with self.lock:
            self.closed=True
            if self.active:
                self.cancel(self.active)
