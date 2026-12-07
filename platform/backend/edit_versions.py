"""Bounded editing sessions with byte comparisons, scoped to the selected project."""
from engineering_format import csv_writable, rewrite_records
from file_safety import _history_path
from pathlib import Path
import secrets
import time

from confirmed_assembly import Plan, content, Stale
from parameter_catalog import parse_document, replace_scalar

MAX_FILE = 16 * 1024 * 1024
_sessions = {}


def opened(project, path, raw, mtime, kind, options, *, intent=None, initial=None):
    if len(raw) > MAX_FILE: raise ValueError('编辑文件超过 16 MiB，请缩小文件后重新加载')
    now = time.monotonic()
    for key, s in list(_sessions.items()):
        if s['until'] < now: del _sessions[key]
    cost = len(raw) + len(initial or b'') + len(options.get('format_bytes') or b'')
    while _sessions and (len(_sessions) >= 64 or sum(s['cost'] for s in _sessions.values()) + cost > 64*1024*1024):
        del _sessions[next(iter(_sessions))]
    token = secrets.token_urlsafe(24)
    _sessions[token] = dict(project=project,path=Path(path).absolute(),raw=raw,mtime=mtime,kind=kind,options=options,
                            intent=intent,initial=raw if initial is None else initial,until=now+1800,cost=cost)
    return dict(edit_id=token,expected_mtime_ns=str(mtime),size=len(raw),format_version=options.get('format_version',kind))


def current_xml(project, token, path):
    session = _sessions.get(token) if isinstance(token,str) else None
    if not session or session['kind'] != 'xml' or session['project'] != project or session['until'] < time.monotonic() or session['path'] != Path(path).absolute():
        raise ValueError('运行配置选择已变化，请重新加载')
    if content(session['path'], MAX_FILE) != session['raw']: raise ValueError('运行 XML 已变化，请重新加载')
    return parse_document(session['raw'])


def save(project, body):
    token = body.get('edit_id'); s = _sessions.get(token) if isinstance(token,str) else None
    if not s or s['project'] != project or s['until'] < time.monotonic(): raise ValueError('编辑编号已失效，请保留草稿并重新加载')
    if body.get('expected_mtime_ns') != str(s['mtime']): raise ValueError('编辑时间版本无效，请重新加载')
    path = s['path']; opts = s['options']; plan = Plan()
    if path.is_file() and path.stat().st_size > MAX_FILE: raise ValueError('磁盘文件超过编辑大小限制，请另存草稿后重新加载')
    now = plan.read(path)
    if now is None: raise ValueError('文件已移除，请保留草稿并重新选择')
    mtime = path.stat().st_mtime_ns
    changed = now != s['raw'] or mtime != s['mtime']
    if s['kind'] == 'xml':
        tag, value = body.get('tag'), body.get('value')
        if body.get('use_default'):
            import core
            default = core.thirdpart_defaults(parse_document(now)['values']).get(tag)
            if not default or not default['available']: raise ValueError('当前项目样例没有可用默认值')
            core.check_default_preview(body, default)
            value = default['value']
        if not isinstance(tag,str) or not isinstance(value,str) or tag == 'DefaultCalcRadius': raise ValueError('此参数不能通过 XML 编辑编号保存')
        if s['intent'] is not None and (tag,value) != s['intent']: raise ValueError('草稿已变化，请重新核对冲突')
        if changed:
            old = parse_document(s['initial'])['values'].get(tag)
            try: current = parse_document(now)['values'].get(tag); replace_scalar(now,tag,value)
            except ValueError: current = None
            result = dict(ok=False,code='FILE_CONFLICT',error='运行 XML 已变化',merge=current is not None and old==current,
                          versions=dict(opened=old,current=current,draft=value))
            if current is not None:
                result['confirmation']=opened(project,path,now,mtime,'xml',opts,intent=(tag,value),initial=s['initial'])
            return result
        new=replace_scalar(now,tag,value); parse_document(new)
    else:
        if not csv_writable(path): raise ValueError('工参文件在磁盘上为只读')
        column_edit = None
        if 'column' in body:
            from engineering_format import normalized
            column, value = body['column'], body.get('value')
            if not isinstance(column,str) or not isinstance(value,str): raise ValueError('工参列名或值无效')
            index = opts.get('columns',{}).get(column)
            if index is None or index < 0:
                found={i for header in opts['headers'] for i,label in enumerate(header) if normalized(label)==normalized(column)}
                if len(found)!=1: raise ValueError('未找到唯一的工参列')
                index=found.pop()
            if body.get('owner_id'):
                owner=_sessions.get(body['owner_id'])
                if not owner or owner['kind']!='xml' or owner['project']!=project or owner['until'] < time.monotonic(): raise ValueError('请重新加载参数')
                if plan.read(owner['path'])!=owner['raw']: return dict(ok=False,code='FILE_CONFLICT',error='运行 XML 已变化，请重新加载工参来源')
                import math
                if column!='CalcRadius' or not math.isfinite(float(value)) or float(value)<=0: raise ValueError('计算半径必须为有效正数')
            column_edit = (index, value)
        new = rewrite_records(s['raw'], opts['encoding'], opts['headers'], opts.get('rules', {}),
                              rows=body.get('rows'), changes=body.get('changes'), column=column_edit)
        if opts.get('format_path') and plan.read(opts['format_path']) != opts.get('format_bytes'): changed=True
        if changed:
            return dict(ok=False,code='FILE_CONFLICT',error='工参文件或格式已变化，请另存草稿或重新加载',
                        versions=dict(opened=s['raw'].decode(opts['encoding']),current=now.decode(opts['encoding'],errors='replace'),draft=new.decode(opts['encoding'])))
    if len(new)>MAX_FILE: raise ValueError('草稿超过编辑大小限制，请另存文件')
    if s['kind'] == 'csv' and now != new:
        history = _history_path(path)
        if plan.read(history) is not None: raise ValueError('工参备份重名，请重新保存')
        plan.write(history, now, '保留工参历史版本')
    plan.write(path,new,'保存编辑内容',backup=True)
    try: plan.apply()
    except Stale: return dict(ok=False,code='FILE_CONFLICT',error='保存期间文件已变化，请重新核对后保存')
    _sessions.pop(token,None)
    return dict(ok=True,message='已保存并备份原文件',target='schema' if s['kind']=='xml' else 'engineering_csv',
                edit=opened(project,path,new,path.stat().st_mtime_ns,s['kind'],opts))
