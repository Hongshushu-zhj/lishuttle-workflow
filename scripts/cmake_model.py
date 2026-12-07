"""Inspect CMake targets and record the inputs of platform-managed builds."""
import json
import os
from pathlib import Path
import tempfile

from project_detection import read_presets

SOURCE = 'Propagation/Frame/src/PathLossofIndoorEngine.cpp'
RECORD = '.lishuttle-build-state.json'


def _inside(root, name):
    path = (root / name).resolve()
    if not path.is_relative_to(root) or path == root:
        raise ValueError('路径不在指定目录内：' + str(name))
    return path


def _json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def _stat(path):
    try:
        s = path.stat()
    except FileNotFoundError:
        return None
    return [s.st_mtime_ns, s.st_size]


def _layout(env, preset):
    project = Path(env['PROJECT_DIR']).resolve()
    build = _inside(project, env['BUILD_SUBDIR'])
    if preset and build != _inside(project, preset['values']['BUILD_SUBDIR']):
        raise ValueError('已保存的构建目录与所选预设不一致')
    return project, build


def _target(project, build, preset, expected):
    reply = _inside(build, '.cmake/api/v1/reply')
    indexes = sorted((*reply.glob('index-*.json'), *reply.glob('error-*.json')),
                     key=lambda p: (p.name.split('-', 1)[1], p.name.startswith('error-')))
    if not indexes:
        return None
    if not preset:
        raise ValueError('无法确定当前构建预设')
    if indexes[-1].name.startswith('error-'):
        raise ValueError('最近一次 CMake 配置失败')
    index = _json(_inside(reply, indexes[-1]))
    model = _json(_inside(reply, index['reply']['codemodel-v2']['jsonFile']))
    if (model['kind'] != 'codemodel' or model['version']['major'] != 2 or
            Path(model['paths']['build']).resolve() != build or Path(model['paths']['source']).resolve() != project):
        raise ValueError('CMake 目标记录与项目或构建目录不一致')
    configs = [c for c in model['configurations'] if c['name'].casefold() == preset['build_type'].casefold()]
    if len(configs) != 1:
        raise ValueError('CMake 记录中无法唯一确定当前构建配置')
    candidates = []
    for ref in configs[0]['targets']:
        item = _json(_inside(reply, ref['jsonFile']))
        if item['type'] != 'EXECUTABLE':
            continue
        for artifact in item['artifacts']:
            if Path(artifact['path']).suffix.lower() == '.exe':
                path = _inside(build, artifact['path'])
                defines = sorted({d['define'] for g in item.get('compileGroups', []) for d in g.get('defines', [])})
                candidates.append((item['name'], path, defines))
    matches = [c for c in candidates if expected.casefold() == c[1].name.casefold()]
    choices = matches or candidates
    if len(choices) != 1:
        raise ValueError('请在项目配置中选择唯一的可执行程序：' + '、'.join(c[1].name for c in candidates))
    return choices[0]


def _inputs(project, preset):
    files = [SOURCE, 'CMakePresets.json']
    if preset:
        files.append(_inside(project, preset['source']).relative_to(project).as_posix())
    return {name: _stat(_inside(project, name)) for name in dict.fromkeys(files)}


def inspect_build(env, preset=None):
    s = dict(build_state='unknown', is_build_stale=None, reason='', exe_path='', preset=env.get('PRESET', ''),
             target='', defines=[], tracked_inputs=[], quick_run_supported=False, model_available=False,
             executable='', built=False)

    def state(value, reason):
        s.update(build_state=value, reason=reason, is_build_stale={'ready': False, 'stale': True}.get(value),
                 quick_run_supported=value == 'ready')
        return s

    if not env.get('PROJECT_DIR') or not env.get('BUILD_SUBDIR'):
        return state('missing', '尚未选择项目和构建目录')
    try:
        if preset is None:
            preset = read_presets(Path(env['PROJECT_DIR']), []).get(s['preset'])
        project, build = _layout(env, preset)
        binary = _inside(build, 'Bin')
        expected = env.get('EXE_NAME', '')
        found = _target(project, build, preset, expected)
        if found is None:
            candidates = [p for p in binary.glob('*.exe') if p.is_file() and p.resolve().parent == binary]
            by_name = {p.name.casefold(): p for p in candidates}
            path = by_name.get(expected.casefold()) or by_name.get('lishuttle.exe')
            if path is None and len(candidates) == 1:
                path = candidates[0]
            if path:
                s.update(executable=path.name, exe_path=str(path), built=True)
            return state('unknown' if candidates else 'missing', '无 CMake 目标记录；可按原流程检查 Bin' if candidates else '尚未找到程序文件')
        target, path, defines = found
        s.update(model_available=True, target=target, exe_path=str(path), defines=defines)
        if path.parent != binary:
            return state('unknown', '当前运行和装配仅支持构建目录下的 Bin：' + str(path))
        if not path.is_file():
            return state('missing', 'CMake 目标程序尚未生成')
        s.update(built=True, executable=path.name)
        inputs = _inputs(project, preset)
        s['tracked_inputs'] = list(inputs)
        record = _inside(build, RECORD)
        if not record.is_file():
            return state('unknown', '没有平台成功构建记录')
        data = _json(record)
        if data['project'] != str(project) or data['preset'] != s['preset']:
            return state('unknown', '构建记录属于其他项目或预设')
        if data['status'] != 'success':
            return state('stale', '最近一次构建未成功完成，或构建期间输入发生变化')
        if data['target'] != target or data['exe_path'] != str(path) or data['artifact'] != _stat(path):
            return state('unknown', '程序文件与平台成功构建记录不一致')
        if data['after'] != inputs:
            return state('stale', '跟踪的源码或预设已修改，需要重新编译')
        return state('ready', '程序与最近一次成功构建的跟踪文件一致')
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError) as exc:
        # A malformed reply must not silently select a different program from Bin.
        s['model_available'] = True
        return state('unknown', '无法确认构建记录：' + str(exc))


def _save(build, data):
    record = _inside(build, RECORD)
    if record != build / RECORD:
        raise ValueError('构建状态文件不能是链接')
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=build, mode='w', encoding='utf-8', delete=False) as f:
            temp = Path(f.name)
            json.dump(data, f, ensure_ascii=False)
        os.replace(temp, record)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def _managed_layout(env):
    preset = read_presets(Path(env['PROJECT_DIR']), []).get(env['PRESET'])
    if not preset:
        raise ValueError('未找到受支持的构建预设')
    return (*_layout(env, preset), preset)


def begin_build(env):
    project, build, preset = _managed_layout(env)
    inputs = _inputs(project, preset)
    query = _inside(build, '.cmake/api/v1/query/codemodel-v2')
    query.parent.mkdir(parents=True, exist_ok=True)
    if not query.is_file():
        query.touch(exist_ok=False)
    data = dict(project=str(project), preset=env['PRESET'], before=inputs, status='incomplete')
    _save(build, data)
    return data


def finish_build(env, before, code, cancelled):
    if code or cancelled:
        return
    project, build, preset = _managed_layout(env)
    after = _inputs(project, preset)
    target = _target(project, build, preset, env.get('EXE_NAME', ''))
    if before['before'] == after and target and target[1].is_file():
        name, path, _ = target
        _save(build, dict(before, status='success', after=after, target=name, exe_path=str(path), artifact=_stat(path)))
