/* Both views use the same controls and the same session subscription. */
'use strict';
const Workbench = (() => {
  let movingControls=false, initialized=false, project=null, preference='', mode='wizard', channel='run';
  let logFrame=null, renderedLog=null, renderedThrough=0, liveText=null;
  const homes=new Map(), logs=new Map();
  const slots={project:'desk-project','xml-resources':'desk-xml','history-resources':'desk-history',
    'tab-params':'desk-params','csv-editor':'desk-csv','btn-preflight':'desk-actions','btn-run':'desk-actions',
    'btn-build-run':'desk-actions','btn-stop':'desk-actions','check-action-reason':'desk-check',
    'preflight-report':'desk-check','tab-run':'desk-results','tab-results':'desk-results'};
  const key=()=>`lishuttle.view:${project}`;
  function select(value,remember=false) {
    if (remember) { preference=value; try { sessionStorage.setItem(key(),value); } catch {} }
    if (mode===value) return;
    const active=document.activeElement;
    mode=value;
    movingControls=true;
    try {
      for (const [node,home] of homes) {
        if (mode==='workbench') $(slots[node.id]).append(node); else home.after(node);
      }
    } finally { movingControls=false; }
    document.body.dataset.view=mode;
    $('workbench').hidden=mode!=='workbench';
    for (const view of ['wizard','workbench']) $('view-'+view).setAttribute('aria-pressed',String(view===mode));
    if (active && active!==document.body && active.getClientRects().length) active.focus({preventScroll:true});
    if (mode==='wizard') $('btn-export-log').disabled=!S.sid;
    renderLog();
  }
  function clearLogs() {
    if (!initialized) return;
    logs.clear(); channel='run'; $('log-channel').value=channel;
    $('log-keyword').value=''; $('log-filter').value='all'; renderLog();
  }
  function update() {
    if (!initialized) return;
    if (project!==S.project) {
      project=S.project; clearLogs();
      preference=''; try { preference=sessionStorage.getItem(key()) || ''; } catch {}
    }
    const job=S.job, build=S.buildWorkflow || {};
    select(preference==='wizard' || preference==='workbench' ? preference : job?.schema ? 'workbench':'wizard');
    $('context-project').textContent=(S.project || '').split(/[\\/]/).pop() || '待选择';
    $('context-preset').textContent=S.projectConfig?.PRESET || '待选择';
    $('context-build').textContent=({ready:'已就绪',stale:'需要重编',missing:'缺少程序',unknown:'待确认'})[build.build_state] || '待确认';
    $('context-build').title=[build.exe_path || build.executable,build.reason].filter(Boolean).join(' · ');
    $('context-task').textContent=job ? `${job.func} #${job.taskId}`:'未加载';
    $('desk-current-task').textContent=job ? `${job.name || job.func} · ${job.schema}`:'尚未加载任务，可选择已有 XML 或使用向导新建。';
    $('context-session').textContent=S.runtime?.busy ? `${S.runtime.external?'其他实例':'执行中'}${S.runtime.sid?' #'+S.runtime.sid:''}`:'空闲';
  }
  function init() {
    if (initialized || !$('workbench')?.nodeType) return;
    initialized=true;
    for (const id of Object.keys(slots)) {
      const node=$(id), home=document.createComment(id); node.before(home); homes.set(node,home);
    }
    for (const view of ['wizard','workbench']) {
      const button=$('view-'+view);
      button.onmousedown=e=>{ if (document.activeElement.closest('#params-area,#csv-wrap')) e.preventDefault(); };
      button.onclick=()=>select(view,true);
    }
    const narrow=matchMedia('(max-width:700px)');
    $('desk-resources').open=!narrow.matches;
    narrow.addEventListener('change',e=>{$('desk-resources').open=!e.matches;});
    $('log-channel').onchange=()=>{ channel=$('log-channel').value; renderLog(); };
    $('log-filter').onchange=renderLog; $('log-keyword').oninput=renderLog;
    update();
  }
  function focusStageInDesk(id) {
    if (!initialized || mode!=='workbench') return false;
    const target=({check:'desk-editor',run:'desk-review'})[id];
    if (!target) { select('wizard',true); return false; }
    $(target).scrollIntoView({block:'center'}); return true;
  }
  function receive(sid,type,lines,first,diagnostics,partial) {
    if (!initialized || !type) return;
    let log=logs.get(type);
    const fresh=!log || log.sid!==sid;
    if (fresh) { log={sid,rows:[],partial:''}; logs.set(type,log); channel=type; $('log-channel').value=type; }
    const previous=log.partial;
    if (lines.length || typeof partial==='string') log.partial=partial || '';
    if (lines.length) {
      if (renderedLog===log && first<renderedThrough) renderedLog=null;
      while (log.rows.length && log.rows[log.rows.length-1].number>first) log.rows.pop();
      const levels=new Map((diagnostics || []).map(d=>[d.log_line,d.severity]));
      lines.forEach((text,i)=>log.rows.push({text,number:first+i+1,level:levels.get(first+i+1) ||
        (/\b(error|fatal)\b|错误/i.test(text)?'error':/\bwarn(?:ing)?\b|警告/i.test(text)?'warning':'')}));
      if (log.rows.length>2000) log.rows.splice(0,log.rows.length-2000);
    }
    if (mode==='workbench' && logFrame===null && (fresh || (channel===type && (lines.length || log.partial!==previous)))) {
      logFrame=requestAnimationFrame(() => {
        logFrame=null;
        renderLog(false);
      });
    }
  }
  function renderLog(reset=true) {
    if (!initialized || mode!=='workbench') return;
    const log=logs.get(channel), pre=$('channel-console'), filter=$('log-filter').value, term=$('log-keyword').value;
    const rows=log?.rows || [];
    const atEnd=pre.scrollHeight-pre.scrollTop-pre.clientHeight<8;
    if (reset || log!==renderedLog) {
      liveText=document.createTextNode('');
      pre.replaceChildren(liveText);
      renderedLog=log;
      renderedThrough=0;
    }
    while (pre.firstElementChild && Number(pre.firstElementChild.dataset.logLine)<rows[0]?.number) {
      const oldest=pre.firstElementChild;
      oldest.nextSibling.remove();
      oldest.remove();
    }
    const fragment=document.createDocumentFragment();
    for (const row of rows) {
      if (row.number<=renderedThrough) continue;
      if (filter!=='all' && row.level!==filter) continue;
      const line=document.createElement('span'); line.id=`desk-line-${log.sid}-${row.number}`; line.tabIndex=-1;
      line.dataset.logLine=row.number;
      line.className=row.level==='error'?'err':row.level==='warning'?'warn':'';
      const parts=term ? row.text.split(term):[row.text];
      parts.forEach((part,i)=>{if (i) {const mark=document.createElement('mark');mark.textContent=term;line.append(mark);} line.append(part);});
      fragment.append(line,'\n');
    }
    liveText.before(fragment);
    const partial=log?.partial || '';
    liveText.data=filter==='all' && (!term || partial.includes(term)) ? partial : '';
    renderedThrough=rows.at(-1)?.number || 0;
    if (atEnd) pre.scrollTop=pre.scrollHeight;
    $('log-window-note').textContent=log ? `会话 ${log.sid} · 显示最近 ${log.rows.length} 行，导出包含完整日志`:'尚无此通道日志';
    $('btn-export-log').disabled=!log;
  }
  function locate(sid,number) {
    if (!initialized || mode!=='workbench') return false;
    channel='build'; $('log-channel').value=channel; $('log-filter').value='all'; renderLog();
    const line=$(`desk-line-${sid}-${number}`);
    if (!line) { select('wizard',true); return false; }
    line.scrollIntoView({block:'center'}); line.focus(); return true;
  }
  return {init,update,clearLogs,receive,locate,isMoving:()=>movingControls,focusStage:focusStageInDesk,
    exportSid:()=>initialized && mode==='workbench' ? logs.get(channel)?.sid || 0:S.sid};
})();
