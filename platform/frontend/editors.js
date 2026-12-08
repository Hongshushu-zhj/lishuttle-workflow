let parameterRequest = 0;
function invalidateParameterReads() { parameterRequest++; }
async function loadParams() {
  const job = S.job;
  if (!job || S.xmlDirty) return;
  const func = S.func || job.func, request = ++parameterRequest, editRevision = parameterEditRevision;
  if (S.paramsForJob !== job) {
    $('params-area').innerHTML = '';
    $('params-toolbar').classList.add('hidden');
  }
  const r = await get("params", `schema=${encodeURIComponent(job.schema)}&func=${encodeURIComponent(func)}&all=1${S.confirmedAssembly ? "&edit=1" : ""}`);
  if (S.xmlDirty || job !== S.job || func !== (S.func || S.job.func) || request !== parameterRequest || editRevision !== parameterEditRevision) return;
  if (r.error) return toast(r.error, false);
  S.paramsForJob = job;
  renderParams(r);
}

function renderParams(r) {
  if (S.xmlDirty) return;
  if ($('xml-save-conflict')) $('xml-save-conflict').hidden = true;
  S.paramsData = r;
  if (S.job?.mode === 'existing' && r.revision && !r.edit) rememberRuntimeRevision(r.revision);
  if (S.job?.mode === 'existing' && r.inputs) applyRuntimeEngineering(r.inputs);
  if (typeof renderIndoorBuildingExport === 'function') renderIndoorBuildingExport(r);
  const area = $("params-area");
  const job = S.job;
  const profile = r.profile || {};
  const scope = S.paramsScope || (profile.reviewed ? 'current' : 'all'), search = (S.paramsSearch || '').trim().toLowerCase();
  const groups = r.groups.map(group=>({...group, rows:group.rows.filter(p=>
    (scope === 'all' || (p.recommended !== false && (scope !== 'active' ||
      (p.classification !== 'unclassified' && p.usage?.active !== false)))) && (!search ||
      [p.name,p.label,p.desc,p.group,p.display_value ?? r.values[p.name]].some(v=>String(v || '').toLowerCase().includes(search))))})).filter(g=>g.rows.length);
  const shown = groups.reduce((sum,g)=>sum+g.rows.length,0);
  const counts = r.counts || {total:r.groups.reduce((sum,g)=>sum+g.rows.length,0)};
  const info = S.functionInfo?.[r.function] || FUNC_INFO[r.function];
  const label = info?.label || info?.zh || r.function || S.func || '';
  const indoor = r.function === 'predindoor';
  $('params-toolbar').classList.remove('hidden');
  $('params-scope').value = scope;
  $('params-search').value = S.paramsSearch || '';
  $('params-scope').onchange = () => { if (!guardParameterFilter()) return; S.paramsScope = $('params-scope').value; renderParams(S.paramsData); };
  $('params-search').oninput = () => { if (!guardParameterFilter()) return; S.paramsSearch = $('params-search').value; renderParams(S.paramsData); };
  $('params-summary').textContent = `XML 已识别 ${counts.total} 项 · 当前显示 ${shown} 项 · 推荐功能：${label}` +
    (r.counts ? ` · 本功能可配置 ${counts.recommended} 项 · 其他功能/场景 ${counts.other} 项 · 未分类 ${counts.unclassified} 项` : '');
  $('params-source').textContent = `实际读取与编辑文件：${r.file || '当前运行 XML'}${r.schema_name ? ` · name=${r.schema_name}` : ''}。字典中但当前 XML 未定义的字段不作为已配置参数显示。` +
    (indoor ? '下方室内射线与接收参数直接保存到当前 XML，无需重新编译程序。' : '');
  const review = profile.source_review || {};
  const reviewText = review.status === 'missing' ? '缺少部分参考源码文件，参数范围以已调研版本为参考。'
    : '参数范围以已调研版本为参考，当前项目的源码版本未经核对。';
  const required = profile.missing_required || [], optional = profile.missing_optional || [];
  const missingIndoor = indoor ? [...new Set([...required, ...optional])].filter(tag =>
    ['MaxRayNumber','MaxDeepth','MaxReflection','MaxDiffraction','MaxPenetration','IndoorRxPowerSF','IndoorSinrSF','IsForcedCalc'].includes(tag)) : [];
  $('params-profile').innerHTML = profile.reviewed
    ? `<p><strong>${esc(profile.label || label)}</strong>：${esc(profile.description || '')}</p>` +
      `<p class="${review.status === 'matched' ? '' : 'param-warning'}">${esc(reviewText)}</p>` +
      (profile.scene_warning ? `<p class="param-warning">${esc(profile.scene_warning)}</p>` : '') +
      (missingIndoor.length ? `<p class="param-warning">当前 XML 缺少室内参数：${esc(missingIndoor.join('、'))}。如需调整这些参数，请从室内样例重新装配运行单，再核对当前任务设置；平台不会自动添加缺失参数。</p>` : '') +
      (required.length ? `<p class="param-warning">本功能强制读取的元素在当前 XML 中缺失：${esc(required.join('、'))}。请核对所选运行配置；不会自动补写或覆盖参数。</p>` : '') +
      (optional.length ? `<details><summary>本功能另有 ${optional.length} 项可选参数未在 XML 中定义</summary><p>${esc(optional.join('、'))}</p><p>这些是可配置项，不是已配置值；缺失时由引擎默认或条件分支处理。</p></details>` : '') +
      (profile.notes || []).map(note=>`<p>${esc(note)}</p>`).join('')
    : '<p>该功能暂沿用参数字典推荐范围；尚未完成逐项源码调研，可切换到全部已识别参数核对。</p>';
  area.innerHTML = "";
  if (!shown) area.textContent = '当前筛选下没有匹配参数，请更换关键词或选择“全部已识别参数”。';
  for (const g of groups) {
    const div = document.createElement("div");
    div.className = "pgroup";
    div.innerHTML = `<h4>${esc(g.group)} <span class="muted">${g.rows.length} 项</span></h4><table class="ptable"></table>`;
    const tb = div.querySelector("table");
    for (const p of g.rows) {
      const source = (r.param_sources || {})[p.name];
      const csvRadius = source?.kind === 'engineering_csv';
      const d = (r.thirdpart_defaults || {})[p.name];
      const available = !p.read_only && d && d.available && r.values[p.name] !== undefined;
      const reason = r.values[p.name] === undefined ? "当前 XML 没有此字段" : d ? (d.reason || `恢复为：${d.value || "（空）"}；来源：${d.source}`) : "当前项目 ThirdPart 样例没有此参数默认值";
      const defaultButton = csvRadius || p.read_only ? '' : `<button type="button" class="mini param-default" data-default-tag="${attr(p.name)}" ${available ? "" : "disabled"} title="${attr(reason)}">ThirdPart 默认</button>`;
      const v = csvRadius ? (source.values.length === 1 ? source.values[0] : '')
        : p.display_value ?? (r.values[p.name] !== undefined ? r.values[p.name] : (p.default || ""));
      const tr = document.createElement("tr");
      const input = p.read_only ? `<textarea readonly data-readonly-tag="${attr(p.name)}" aria-label="${attr(p.name)} 原始配置">${esc(v)}</textarea>` : p.type === "bool"
        ? `<select data-tag="${attr(p.name)}">${!['true','false'].includes(v) ? `<option value="${attr(v)}" selected>当前值：${esc(v) || '（空）'}</option>` : ''}<option ${v === "true" ? "selected" : ""}>true</option><option ${v === "false" ? "selected" : ""}>false</option></select>`
        : `<input data-tag="${attr(p.name)}" value="${attr(v)}" ${csvRadius ? `${source.editable ? '' : 'disabled'} placeholder="${source.values.length > 1 ? '各小区半径不同；填写后统一修改 CSV' : '请在工参 CSV 中配置'}"` : ''}>`;
      const description = csvRadius ? `优先读取工参 CSV 的 ${esc(source.column || 'CalcRadius')} 列；在此填写将统一修改所有小区，逐小区修改请使用工参编辑。<br>` +
        `当前 CSV：${esc(source.values.join(' / ') || '未配置')} 米；XML 默认值：${esc(source.fallback || '未配置')} 米（仅作默认，不随此处修改）。<br>` +
        esc(source.reason || source.path) : esc(p.desc || '');
      const usage = p.usage;
      const badge = usage?.kind === 'startup' ? '仅启动读取' : p.classification === 'other' ? '其他功能/场景' : p.classification === 'unclassified' ? '未分类'
        : usage?.active === false ? '条件未启用' : usage?.kind === 'dependency' ? '功能依赖' : usage?.required ? '强制读取' : '本功能参数';
      const scopeHint = usage ? [usage.required ? '源码强制读取元素' : '',usage.condition ? `条件：${usage.condition}` : '',usage.note,
        usage.source ? `源码依据：${usage.source}` : ''].filter(Boolean).join('；')
        : p.classification === 'unclassified' ? '适用功能尚未确认' : `功能范围：${p.func || '通用'}；场景：${p.applies || 'both'}`;
      tr.innerHTML = `<td title="${attr(p.desc)}">${esc(p.label || p.name)}<br><span class="muted" style="font-size:11px">${esc(p.name)}</span><br><span class="param-badge">${badge}</span></td>
                      <td><div class="param-control">${input}${defaultButton}</div></td>
                      <td>${description}<br><small class="field-help">${esc(scopeHint)}${p.read_only ? `<br>${esc(p.read_only_reason)}` : ''}</small></td>`;
      tb.appendChild(tr);
    }
    area.appendChild(div);
  }
  area.querySelectorAll("input[data-tag],select[data-tag]").forEach(el => {
    el.addEventListener("input", () => markParamDirty(el));
    el.addEventListener("change", () => {
      if (typeof el.getClientRects === 'function' && !el.getClientRects().length) return;
      if (typeof Workbench === "undefined" || !Workbench.isMoving()) return saveParameter(el, job);
    });
  });
  area.querySelectorAll("button[data-default-tag]").forEach(button => {
    button.onclick = () => restoreParameterDefault(button, job);
  });
}

const parameterDrafts = new Map();
let parameterEditRevision = 0;
const parameterWriteQueue = [];
let parameterQueueRunning = false;
function queueParameterWrite(write) {
  return new Promise(resolve => {
    parameterWriteQueue.push({write, resolve});
    drainParameterWrites();
  });
}
async function drainParameterWrites() {
  if (parameterQueueRunning) return;
  parameterQueueRunning = true;
  try {
    while (parameterWriteQueue.length) {
      const item = parameterWriteQueue.shift();
      try { await item.write(); }
      finally { item.resolve(); }
    }
  } finally { parameterQueueRunning = false; }
}
function editorFailure(result) {
  const reason = result.message || result.error || '保存失败';
  return ['FILE_CONFLICT','REVISION_REQUIRED'].includes(result.code)
    ? `${reason}；草稿已保留，请使用“放弃编辑并重新加载”或“放弃参数编辑”查看最新文件` : reason;
}
function parameterWriteStarted() { parameterRequest++; S.parameterWrites = (S.parameterWrites || 0) + 1; refreshWorkflow(); }
function parameterWriteFinished() { S.parameterWrites = Math.max(0, (S.parameterWrites || 0) - 1); refreshWorkflow(); }
function guardParameterFilter() {
  if (!S.xmlDirty && !S.parameterWrites) return true;
  $('params-scope').value = S.paramsScope || (S.paramsData?.profile?.reviewed ? 'current' : 'all');
  $('params-search').value = S.paramsSearch || '';
  toast('参数有未保存编辑或正在保存，请先点击“保存未保存参数”重试，或“放弃参数编辑”后筛选', false);
  return false;
}
async function savePendingParameters() {
  if (S.parameterWrites || S.runtime?.busy) return;
  const job = S.job;
  for (const el of [...parameterDrafts.keys()]) {
    if (job !== S.job) return;
    await saveParameter(el, job);
  }
}
async function discardParameterChanges() {
  if (!S.job || S.parameterWrites || S.runtime?.busy) return;
  const job = S.job, func = S.func || job.func, epoch = S.projectEpoch;
  const request = ++parameterRequest, revision = parameterEditRevision;
  try {
    const r = await get('params', `schema=${encodeURIComponent(job.schema)}&func=${encodeURIComponent(func)}&all=1${S.confirmedAssembly ? '&edit=1' : ''}`);
    if (job !== S.job || epoch !== S.projectEpoch || func !== (S.func || S.job.func) || request !== parameterRequest || revision !== parameterEditRevision || S.parameterWrites) return;
    if (r.error) return toast(r.error, false);
    parameterDrafts.clear();
    S.xmlDirty = false;
    S.paramsForJob = job;
    renderParams(r);
    refreshWorkflow();
  } catch (error) { toast(error.message, false); }
}
async function restoreParameterDefault(button, job) {
  if (!job || job !== S.job || S.xmlDirty || S.parameterWrites || S.runtime?.busy) return;
  if (button.dataset.defaultTag === 'EngineeringFilePath' && !guardCsvChanges()) return;
  const tag = button.dataset.defaultTag, defaults = S.paramsData?.thirdpart_defaults?.[tag];
  if (!defaults?.available || !confirm(`恢复 ${tag} 的 ThirdPart 默认值？\n当前值：${S.paramsData.values[tag] || '（空）'}\n默认值：${defaults.value || '（空）'}\n来源：${defaults.source}`)) return;
  button.disabled = true;
  const epoch = S.projectEpoch;
  parameterWriteStarted();
  try {
    const preview = {tag, default_preview:{value:defaults.value,source:defaults.source}};
    const res = S.paramsData?.edit ? await post('save_edit',{...S.paramsData.edit,...preview,use_default:true}) :
      await post('param_default', {schema:job.schema,...preview,revision:S.paramsData?.revision});
    if (job !== S.job || epoch !== S.projectEpoch) return;
    if (!res.ok) { if (res.versions) showSaveConflict('xml',res,null); return toast(editorFailure(res), false); }
    if (S.paramsData && res.revision) S.paramsData.revision = res.revision;
    if (job.mode === 'existing' && res.revision) rememberRuntimeRevision(res.revision);
    workflowContentChanged('XML 默认值已保存', true);
    if (button.dataset.defaultTag === 'EngineeringFilePath' && job.mode === 'existing') await reloadRuntimeEngineering(job);
    if (!S.xmlDirty) await loadParams();
    toast(`${button.dataset.defaultTag} 已写入 ThirdPart 默认值（原文件备份 .bak）`);
  } catch (error) { toast(error.message, false); }
  finally {
    parameterWriteFinished();
    button.disabled = !!S.runtime?.busy || !!S.xmlDirty || !!S.parameterWrites;
  }
}
function markParamDirty(el) {
  if (S.inputTransition) return;
  parameterEditRevision++;
  parameterDrafts.set(el, el.value);
  S.xmlDirty = true;
  el.classList.add('dirty');
  refreshWorkflow();
}
function showSaveConflict(kind, result, confirm) {
  const box=$(kind+'-save-conflict'); box.replaceChildren(); box.hidden=false;
  for (const [key,label] of [['opened','打开时'],['current','磁盘当前值'],['draft','编辑草稿']]) {
    const title=document.createElement('strong'), text=document.createElement('pre');
    title.textContent=label; text.textContent=result.versions[key] ?? '无法读取'; box.append(title,text);
  }
  const button=(label,action)=>{const b=document.createElement('button'); b.type='button'; b.textContent=label; b.onclick=action; box.append(b);};
  if (confirm && result.confirmation) button(result.merge ? '保留磁盘其他修改，保存此字段' : '确认覆盖当前字段',confirm);
  button('另存草稿',()=>{
    const url=URL.createObjectURL(new Blob([result.versions.draft],{type:'text/plain;charset=utf-8'}));
    const a=document.createElement('a'); a.href=url; a.download=kind==='csv'?'工参草稿.csv':'参数值草稿.txt'; a.click(); setTimeout(()=>URL.revokeObjectURL(url),1000);
  });
}
async function saveParameter(el, job, confirmation=null) {
  if (S.inputTransition) return;
  if (!job || job !== S.job) return;
  markParamDirty(el);
  if (S.runtime?.busy) return toast('平台正在执行操作，请稍后保存参数', false);
  const tag = el.dataset.tag, value = el.value;
  const source = S.paramsData?.param_sources?.[tag];
  if (tag === 'EngineeringFilePath' && !guardCsvChanges()) return;
  if (source?.kind === 'engineering_csv' && !guardCsvChanges()) return;
  const revision = (el.editorRevision || 0) + 1;
  el.editorRevision = revision;
  const epoch = S.projectEpoch;
  parameterWriteStarted();
  return queueParameterWrite(async () => {
   try {
    if (job !== S.job || epoch !== S.projectEpoch) return;
    const edit = confirmation || (tag !== 'DefaultCalcRadius' && S.paramsData?.edit);
    const res = tag==='DefaultCalcRadius' && source?.edit && S.paramsData?.edit ? await post('save_edit',{...source.edit,column:'CalcRadius',value,owner_id:S.paramsData.edit.edit_id})
      : edit ? await post('save_edit',{...edit,tag,value}) : await post('param_write', {schema:job.schema, tag, value, revision:S.paramsData?.revision,
      ...(source?.kind === 'engineering_csv' ? {source_revision:source.revision, format_revision:source.format_revision} : {})});
    if (job !== S.job || epoch !== S.projectEpoch) return;
    if (!res.ok) {
      if (res.versions) showSaveConflict(tag==='DefaultCalcRadius'?'csv':'xml',res,parameterDrafts.size===1 ? ()=>{
        if (el.value===value && el.editorRevision===revision && job===S.job && parameterDrafts.size===1)
          void saveParameter(el,job,res.confirmation);
      } : null);
      return toast(editorFailure(res),false);
    }
    if (res.edit && res.target==='engineering_csv') source.edit=res.edit;
    else if (res.edit) S.paramsData.edit=res.edit;
    if (S.paramsData && res.revision) S.paramsData.revision = res.revision;
    if (job.mode === 'existing' && res.revision) rememberRuntimeRevision(res.revision);
    workflowContentChanged(res.target === 'engineering_csv' ? 'CSV 参数已保存' : 'XML 参数已保存', true);
    if (el.editorRevision === revision && el.value === value) { parameterDrafts.delete(el); el.classList.remove('dirty'); }
    S.xmlDirty = parameterDrafts.size > 0;
    if (tag === 'EngineeringFilePath' && S.job?.mode === 'existing') {
      await reloadRuntimeEngineering(job);
    }
    if (S.paramsData?.values && res.target !== 'engineering_csv') S.paramsData.values[tag] = value;
    for (const group of S.paramsData?.groups || []) {
      for (const row of group.rows) if (row.name === tag) row.display_value = value;
    }
    if (res.target === 'engineering_csv') {
      csvRequest++;
      if (source) { source.values = [value]; if (res.source_revision) source.revision = res.source_revision; }
      if (!S.csvDirty) { csvData = null; $('csv-wrap').textContent = '计算半径已写入 CSV，请重新加载查看'; }
    }
    refreshWorkflow();
    if (res.edit && !S.xmlDirty) await loadParams();
    toast(res.target === 'engineering_csv' ? res.message : `${tag} 已写入 ${job.schema}（原文件备份 .bak）`);
   } catch (error) { toast(error.message, false); }
   finally { parameterWriteFinished(); }
  });
}

/* ---------------- 工参 CSV ---------------- */

let csvData = null;
let csvRequest = 0, csvEditRevision = 0, csvWriting = false;
function refreshCsvDirtyState() {
  const status = $('csv-dirty-status'), discard = $('btn-csv-discard');
  if (status) status.textContent = S.csvDirty ? 'CSV 有未保存编辑；请保存或明确放弃后继续。' : '';
  if (discard) { discard.hidden = !S.csvDirty; discard.classList[S.csvDirty ? 'remove' : 'add']('hidden'); }
  const msg = $('csv-msg');
  if (S.csvDirty && msg) msg.textContent = 'CSV 有未保存编辑；请保存或明确放弃后继续。';
  refreshWorkflow();
}
function markCsvDirty(dirty = true) {
  if (S.inputTransition) return;
  S.csvDirty = dirty;
  csvEditRevision++;
  refreshCsvDirtyState();
}
function guardCsvChanges() {
  if (!S.csvDirty) return true;
  focusStage('workspace');
  if (typeof Workbench !== 'undefined') Workbench.selectEditorTab?.('csv');
  const editor = $('csv-editor') || $('csv-wrap');
  if (editor) editor.open = true;
  if (editor?.focus) editor.focus();
  refreshCsvDirtyState();
  toast('请先保存 CSV，或点击“放弃编辑并重新加载”后继续', false);
  return false;
}
async function discardCsvChanges() { return loadCsv(true); }
async function loadCsv(discard = false, afterWrite = false) {
  if (csvWriting && !afterWrite) return toast('CSV 正在保存，请稍候', false);
  if (discard !== true && !guardCsvChanges()) return;
  const path = $('csv-path').value, epoch = S.projectEpoch, job = S.job;
  if (!path) return toast('没有 CSV 路径，先在左侧选任务', false);
  const request = ++csvRequest, revision = csvEditRevision;
  try {
    const data = await get('csv', `path=${encodeURIComponent(path)}${S.confirmedAssembly ? '&edit=1' : ''}${job ? `&schema=${encodeURIComponent(job.schema)}` : ''}`);
    if (request !== csvRequest || epoch !== S.projectEpoch || job !== S.job || path !== $('csv-path').value || revision !== csvEditRevision) return;
    if (data.error) return toast(data.error, false);
    if ($('csv-save-conflict')) $('csv-save-conflict').hidden=true;
    csvData = data;
    S.csvDirty = false;
    renderCsv();
    refreshCsvDirtyState();
    return true;
  } catch (error) { toast(error.message, false); }
}
const CSV_ROW_HEIGHT = 28;
let csvDrafts = new Map(), csvResize;
function recordCsvEdit(row, column, value) {
  const key = `${row}:${column}`;
  if (!csvWriting && csvData.rows[row][column] === value) csvDrafts.delete(key);
  else csvDrafts.set(key, {row,column,value});
  markCsvDirty(csvDrafts.size > 0);
}
function csvValueError(rule, value) {
  if (!rule) return '';
  const n = Number(value);
  if (!/^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?$/.test(value.trim()) || !Number.isFinite(n))
    return `${rule.label}必须为有限数值`;
  if (rule.low != null && (n < rule.low || n > rule.high)) return `${rule.label}应在 ${rule.low} 至 ${rule.high} 之间`;
  return '';
}
function csvRange(count, scroll, height) {
  const screen = Math.max(1, Math.ceil(height / CSV_ROW_HEIGHT));
  const first = Math.floor(scroll / CSV_ROW_HEIGHT);
  return [Math.max(0, first - screen), Math.min(count, first + screen * 2)];
}
function renderCsv() {
  const data = csvData, wrap = $('csv-wrap'), headers = data.header_rows || [data.header_zh || [], data.header_en || []];
  csvDrafts = new Map();
  csvResize?.disconnect();
  const width = data.rows.reduce((n,r)=>Math.max(n,r.length), Math.max(1,...headers.map(r=>r.length)));
  const head = headers.map(row=>`<tr>${row.map(c=>`<th>${esc(c)}</th>`).join('')}</tr>`).join('');
  wrap.innerHTML = `<table style="width:${width * 128}px"><thead>${head}</thead><tbody></tbody></table>`;
  wrap.scrollTop = 0;
  let previous = '';
  const paint = () => {
    if (csvData !== data) return;
    const [start,end] = csvRange(data.rows.length,wrap.scrollTop,wrap.clientHeight || 280);
    if (`${start}:${end}` === previous) return;
    previous = `${start}:${end}`;
    const spacer = n=>`<tr aria-hidden="true" class="csv-space"><td colspan="${width}" style="height:${n * CSV_ROW_HEIGHT}px"></td></tr>`;
    const body = wrap.querySelector('tbody');
    if (!body) return;
    if (!body.firstElementChild) body.innerHTML = spacer(0) + spacer(0);
    for (const tr of body.querySelectorAll('tr[data-i]')) {
      const r = Number(tr.dataset.i);
      if (r < start || r >= end) tr.remove();
    }
    body.firstElementChild.firstElementChild.style.height = `${start * CSV_ROW_HEIGHT}px`;
    body.lastElementChild.firstElementChild.style.height = `${(data.rows.length-end) * CSV_ROW_HEIGHT}px`;
    let next = body.firstElementChild.nextElementSibling;
    for (let r=start; r<end; r++) {
      if (next.dataset.i === String(r)) { next = next.nextElementSibling; continue; }
      const row = data.rows[r];
      const cells = row.map((value,c)=>{
        const draft = csvDrafts.get(`${r}:${c}`), rule = data.rules?.[c];
        const error = draft && csvValueError(rule,draft.value);
        const title = error || (rule?.tilt ? '请核对设备允许的下倾角范围' : '');
        const editable = data.editable !== false ? ` contenteditable="${!(S.runtime?.busy || S.inputTransition)}"` : '';
        return `<td data-col="${c}"${editable}${error ? ' aria-invalid="true"' : ''} title="${title}">${esc(draft?.value ?? value)}</td>`;
      });
      next.insertAdjacentHTML('beforebegin',`<tr data-i="${r}">${cells.join('')}</tr>`);
    }
  };
  wrap.onscroll = paint;
  if (typeof ResizeObserver !== 'undefined') { csvResize = new ResizeObserver(paint); csvResize.observe(wrap); }
  paint();
  wrap.onpaste = e=>{
    if (!e.target.isContentEditable) return;
    e.preventDefault();
    document.execCommand('insertText',false,e.clipboardData.getData('text/plain'));
  };
  wrap.onkeydown = e=>{ if (e.key === 'Enter' && !e.isComposing && e.target.matches('td[data-col]')) e.preventDefault(); };
  wrap.oninput = e=>{
    const cell = e.target.closest('td[data-col]');
    if (!cell || data !== csvData || data.editable === false || S.inputTransition || S.runtime?.busy) return;
    const row = Number(cell.parentElement.dataset.i), col = Number(cell.dataset.col);
    recordCsvEdit(row,col,cell.innerText);
    const rule = data.rules?.[col], error = csvValueError(rule,cell.innerText);
    cell.setAttribute('aria-invalid',String(!!error));
    cell.title = error || (rule?.tilt ? '请核对设备允许的下倾角范围' : '');
    if (cell.title) $('csv-msg').textContent = `第 ${row+1} 行，${cell.title}`;
  };
  $('csv-msg').textContent = `编码 ${data.encoding} · ${headers.length} 行表头 · ${data.rows.length} 行数据` +
    (data.editable === false ? ` · 只读：${data.read_only_reason || '工参格式未确认'}` : '');
}
function confirmCsvChanges(data, changes) {
  const rows = new Set(), columns = new Set(), examples = [];
  for (const {row,column,value} of changes) {
    const old = data.rows[row][column] ?? '';
    if (old === value && column < data.rows[row].length) continue;
    const rule = data.rules?.[column], error = csvValueError(rule,value);
    if (error) { toast(`第 ${row+1} 行，${error}`,false); return false; }
    rows.add(row);
    const label = data.header_rows?.find(r=>r[column])?.[column] || rule?.label || `第 ${column+1} 列`;
    columns.add(label);
    if (examples.length < 3) examples.push(`第 ${row+1} 行 ${label}：${old.slice(0,80)} → ${value.slice(0,80)}`);
  }
  if (!rows.size) { toast('没有待保存的修改',false); return false; }
  return confirm(`将修改 ${rows.size} 行。列：${[...columns].join('、')}\n${examples.join('\n')}\n确认备份并保存？`);
}
async function saveCsv() {
  if (!csvData || csvData.editable === false || csvWriting || S.runtime?.busy || S.parameterWrites) return;
  const data = csvData, path = $('csv-path').value, epoch = S.projectEpoch;
  const changes = [...csvDrafts.values()];
  if (!confirmCsvChanges(data,changes)) return;
  const headers = data.header_rows || [data.header_zh || [],data.header_en || []];
  const rows = data.rows.slice();
  for (const {row,column,value} of changes) {
    if (rows[row] === data.rows[row]) rows[row] = rows[row].slice();
    rows[row][column] = value;
  }
  const body = {path:data.path, schema:S.job?.schema || '', revision:data.revision, format_revision:data.format_revision,
    header_rows:headers, header_lines:headers.length, header_zh:headers[0] || [], header_en:headers[1] || [], rows};
  csvWriting = true;
  csvRequest++;
  try {
    const r = data.edit ? await post('save_edit',{...data.edit,changes}) : await post('csv_save', body);
    if (data !== csvData || path !== $('csv-path').value || epoch !== S.projectEpoch) return;
    if (r.ok) {
      if (r.edit) data.edit=r.edit;
      if (r.revision) data.revision = r.revision;
      workflowContentChanged('CSV 已保存', true);
      data.rows = rows;
      data.revision = r.edit?.edit_id || data.revision;
      for (const [key,edit] of csvDrafts) if (rows[edit.row][edit.column] === edit.value) csvDrafts.delete(key);
      S.csvDirty = csvDrafts.size > 0;
      updateRadiusVersion(data,data.revision);
    } else if (r.versions) showSaveConflict('csv',r,null);
    $('csv-msg').textContent = r.ok ? r.message || 'CSV 已保存' : editorFailure(r);
    refreshCsvDirtyState();
    toast(r.ok ? 'CSV 已保存（原文件备份 .bak）' : editorFailure(r), r.ok);
  } catch (error) { toast(error.message, false); }
  finally { csvWriting = false; }
}
function updateRadiusVersion(data, revision) {
  parameterRequest++;
  const source = S.paramsData?.param_sources?.DefaultCalcRadius;
  const radiusDraft = [...parameterDrafts.keys()].some(el => el.dataset.tag === 'DefaultCalcRadius');
  if (source?.path === data.path && revision && !radiusDraft) {
    source.revision = revision;
    if (data.edit) source.edit=data.edit;
    const index = source.column_index;
    if (Number.isInteger(index)) {
      source.values = [...new Set(data.rows.filter(row=>row.some(Boolean)).map(row=>row[index] || ''))];
      $('params-area').querySelectorAll('input[data-tag="DefaultCalcRadius"]').forEach(el => {
        el.value = source.values.length === 1 ? source.values[0] : '';
        el.placeholder = source.values.length > 1 ? '各小区半径不同；填写后统一修改 CSV' : '请在工参 CSV 中配置';
      });
    }
  }
}
async function setColumn() {
  if (!csvData || csvData.editable === false || csvWriting || !guardCsvChanges() || S.runtime?.busy || S.parameterWrites) return;
  const data = csvData, path = $('csv-path').value, epoch = S.projectEpoch;
  const col = $('csv-col').value.trim(), val = $('csv-val').value;
  if (!col) return toast('填列名', false);
  const normalize = v=>v.toLowerCase().replace(/[\s_()（）°-]/g,'');
  let column = data.columns?.[col];
  if (column == null || column < 0) {
    const matches = new Set();
    for (const header of data.header_rows || []) header.forEach((label,i)=>{ if (normalize(label)===normalize(col)) matches.add(i); });
    if (matches.size !== 1) return toast('未找到唯一的工参列',false);
    column = [...matches][0];
  }
  function* edits() {
    for (let row=0;row<data.rows.length;row++) if (data.rows[row].some(Boolean)) yield {row,column,value:val};
  }
  if (!confirmCsvChanges(data,edits())) return;
  const revision = csvEditRevision;
  csvWriting = true;
  csvRequest++;
  try {
    const r = data.edit ? await post('save_edit',{...data.edit,column:col,value:val}) : await post('csv_column', {path:data.path, schema:S.job?.schema || '', column:col,value:val,
      revision:data.revision,format_revision:data.format_revision});
    if (data !== csvData || path !== $('csv-path').value || epoch !== S.projectEpoch) return;
    $('csv-msg').textContent = r.ok ? r.message || '' : editorFailure(r);
    if (r.ok) {
      data.revision = null;
      workflowContentChanged('CSV 整列已保存', true);
      // A draft typed while the column request was pending stays based on the
      // earlier grid and must be reloaded explicitly before overwriting it.
      if (revision !== csvEditRevision) {
        data.revision = null;
        toast('整列已写入；期间输入的草稿已保留，请重新加载后核对', false);
        return;
      }
      const loaded = await loadCsv(false, true);
      if (loaded && csvData !== data) {
        updateRadiusVersion(csvData, csvData.revision);
        toast('整列已设置并保存');
      } else toast('整列已写入；表格尚未刷新，草稿已保留，请重新加载后核对', false);
    } else { if (r.versions) showSaveConflict('csv',r,null); toast(editorFailure(r), false); }
  } catch (error) { toast(error.message, false); }
  finally { csvWriting = false; }
}

function renderHistoryComparison(report) {
  const value = v => v == null ? '（未记录）' : v === '' ? '（空）' : v;
  const lines = [`历史会话 ${report.sid} → 当前已保存配置`];
  for (const {field,old,current} of report.changes || []) lines.push(`${field}：${value(old)} → ${value(current)}`);
  if (!report.archive_available) lines.push('未找到历史 XML 归档，无法比较参数。');
  else if (!report.parameters?.length) lines.push('XML 参数没有差异。');
  else for (const {path,action,old,current} of report.parameters) {
    const label = {added:'新增',removed:'删除',changed:'修改'}[action];
    lines.push(`${label} ${path}：${value(old)} → ${value(current)}`);
  }
  lines.push('比较范围：任务选择与已保存的 XML；不会比较所引用文件的内容。');
  $('history-comparison-text').textContent = lines.join('\n');
}
