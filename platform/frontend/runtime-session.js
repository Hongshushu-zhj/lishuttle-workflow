/* runtime-session — plain script; shared application state is composed in app.js. */
"use strict";

async function doRun(rerun = null) {
  if (S.inputTransition || S.launchPending || S.pollTimer || S.runtime?.busy) return toast('平台已有任务，请等待结束或取消', false);
  if (!S.job) { focusStage("assembly"); return toast("请先装配本次任务",false); }
  if (!guardCsvChanges() || S.xmlDirty || S.parameterWrites || S.pendingRequests || S.runtimeExecutionPending) return toast("请先完成当前编辑或保存操作",false);
  if (taskIdentityDirty()) return toast('任务输入已修改，请先重新装配', false);
  S.launchPending = true;
  ++checkSequence;
  const epoch = S.projectEpoch, job=S.job;
  const snapshot=WorkflowState.fingerprint(syncWorkflow());
  refreshWorkflow();
  const request = {schema:job.schema, func:job.func, task_id:job.taskId};
  try {
    const check = await post('preflight', {...request,editor:true});
    if (epoch !== S.projectEpoch || job !== S.job || snapshot !== WorkflowState.fingerprint(syncWorkflow()) || S.csvDirty || S.xmlDirty || S.parameterWrites || S.pendingRequests) return;
    showPreflight(check);
    markWorkflowPreflight(check);
    if (check.error || !check.ok) return toast(check.error || '运行前检查未通过，请查看具体缺项', false);
    const r = await post('run', rerun?.rerun_id ? {...request,...rerun} : request);
    if (epoch !== S.projectEpoch) return;
    if (r.preflight) { showPreflight(r.preflight); markWorkflowPreflight(r.preflight); }
    if (r.error) return toast(r.error, false);
    S.runFingerprint=S.workflow.fingerprint; S.runVerdict=null;
    rememberRunContext(r.sid, r.context);
    if (r.runtime) applyRuntimeState(r.runtime);
    attachConsole(r.sid, `运行 ${request.schema}：`);
    switchTab(document.querySelector?.('[data-tab="run"]') || 'run');
  } catch (error) {
    toast(`运行请求失败：${error.message}`, false);
  } finally {
    S.launchPending = false;
    refreshWorkflow();
  }
}

function buildRunBlocker() {
  if (S.buildRun || S.inputTransition || S.launchPending || S.pollTimer || S.runtime?.busy) return '平台已有任务，请等待结束或取消';
  if (!S.job || taskIdentityDirty()) return '请先装配或加载已保存的运行配置';
  if (S.xmlDirty || S.csvDirty || S.parameterWrites || S.pendingRequests || S.runtimeExecutionPending ||
      S.configTouched?.size || S.projectDraft?.PRESET !== S.projectConfig?.PRESET) return '请先保存任务编辑和项目配置';
  return '';
}

async function doBuildAndRun() {
  const reason = buildRunBlocker();
  if (reason || !guardCsvChanges()) return toast(reason || '请先保存工参编辑',false);
  const epoch = S.projectEpoch, job = S.job;
  const body = {schema:job.schema, func:job.func, task_id:String(job.taskId), preset:S.projectConfig.PRESET, saved:true};
  const signature = JSON.stringify([S.project,S.profileRevision,body]);
  if (S.buildRunRetry?.signature !== signature) S.buildRunRetry={signature,id:crypto.randomUUID()};
  S.launchPending=true; refreshWorkflow();
  try {
    const r=await post('build_and_run',{...body,request_id:S.buildRunRetry.id});
    if (epoch !== S.projectEpoch) return;
    if (!r.ok) return toast(r.error || '未能启动编译',false);
    S.buildRunRetry=null; S.buildRun=r.operation_id;
    attachConsole(r.build_sid,`编译 ${body.preset}：`,()=>followBuildRun(r.operation_id,epoch,job.schema));
  } catch (error) { toast(`请求未确认，可用同一任务重试：${error.message}`,false); }
  finally { S.launchPending=false; refreshWorkflow(); }
}

async function followBuildRun(operationId, epoch, schema) {
  while (epoch === S.projectEpoch && S.buildRun === operationId) {
    try {
      const state=await get('build_and_run_status',`operation_id=${encodeURIComponent(operationId)}`);
      if (epoch !== S.projectEpoch || S.buildRun !== operationId) return;
      if (state.build_status && S.buildWorkflow) {
        Object.assign(S.buildWorkflow,state.build_status);
        renderBuildControls();
      }
      if (state.run_sid) {
        S.buildRun=null;
        attachConsole(state.run_sid,`运行 ${schema}：`);
        return;
      }
      if (!state.ok || ['failed','cancelled','done'].includes(state.phase)) {
        S.buildRun=null;
        if (state.diagnostics?.length) showPreflight({ok:false,issues:state.diagnostics});
        $('run-outcome').textContent=state.error || '操作已结束';
        return;
      }
    } catch (error) { $('run-connection').textContent=`正在重新查询操作状态：${error.message}`; }
    await new Promise(resolve=>setTimeout(resolve,250));
  }
}

function addCompilerDiagnostic(sid,d) {
  const list=$('compiler-diagnostics');
  const position=`${d.file}:${d.line}${d.column == null ? '' : ':'+d.column}`;
  const shortFile=(typeof Workbench !== 'undefined' && typeof Workbench.compactPath === 'function')
    ? Workbench.compactPath(d.file, 44) : d.file;
  const shortPos=`${shortFile}:${d.line}${d.column == null ? '' : ':'+d.column}`;
  const jump=document.createElement('button'), copy=document.createElement('button');
  jump.type=copy.type='button';
  jump.className='diag-jump '+(d.severity==='error'?'is-error':'is-warning');
  jump.title=`日志第 ${d.log_line} 行：${position} ${d.code || ''} ${d.message}`;
  jump.textContent=`第 ${d.log_line} 行 · ${shortPos} ${d.code || ''} ${d.message}`;
  jump.onclick=()=>{if (typeof Workbench !== 'undefined' && Workbench.locate(sid,d.log_line)) return; const line=$(`build-log-${sid}-${d.log_line}`); line?.scrollIntoView({block:'center'}); line?.focus();};
  copy.className='mini diag-copy';
  copy.textContent='复制文件位置';
  copy.onclick=async()=>{try { await navigator.clipboard.writeText(position); } catch { toast(`文件位置：${position}`,false); }};
  list.append(jump,copy);
  if (list.dataset) {
    const errors=Number(list.dataset.errors || 0)+(d.severity==='error'?1:0);
    const warnings=Number(list.dataset.warnings || 0)+(d.severity==='error'?0:1);
    list.dataset.errors=String(errors); list.dataset.warnings=String(warnings);
    const summary=$('diagnostics-summary'), drawer=$('diagnostics-drawer');
    if (summary) summary.textContent=`编译诊断：${errors} 项错误 · ${warnings} 项警告（日志已在下方终端显示，点击展开定位列表）`;
    if (drawer?.classList) drawer.classList.remove('hidden');
  }
}

let savedCheckTimer, queuedCheck, checkSequence = 0;
const backgroundChecks = new Set();

function checkSelection() {
  const {revision, contentRevision} = syncWorkflow();
  return {job:S.job, epoch:S.projectEpoch, revision, contentRevision, sequence:++checkSequence};
}
function selectionStillCurrent(check) {
  const state = syncWorkflow();
  return check.job === S.job && check.epoch === S.projectEpoch && check.sequence === checkSequence &&
    check.revision === state.revision && check.contentRevision === state.contentRevision;
}
function scheduleSavedPreflight() {
  if (savedCheckTimer != null) clearTimeout(savedCheckTimer);
  queuedCheck = null;
  const check = checkSelection();
  savedCheckTimer = setTimeout(() => {
    savedCheckTimer = null;
    queuedCheck = check;
    runQueuedPreflight();
  }, 400);
}
async function runQueuedPreflight() {
  if (!queuedCheck) return;
  if (!selectionStillCurrent(queuedCheck)) { queuedCheck = null; return; }
  if (S.xmlDirty || S.csvDirty || S.parameterWrites || S.inputTransition || S.runtime?.busy || S.launchPending || S.preflightPending) return;
  const check = queuedCheck, job = check.job;
  if (taskIdentityDirty()) { queuedCheck = null; return; }
  const key = JSON.stringify([S.project,job.schema,job.func,job.taskId]);
  if (backgroundChecks.has(key)) return;
  queuedCheck = null;
  backgroundChecks.add(key);
  try { await inspectSelection(check); }
  finally { backgroundChecks.delete(key); runQueuedPreflight(); }
}
async function inspectSelection(check, explicit = false) {
  const job = check.job;
  let report;
  try { report = await post('preflight',{schema:job.schema,func:job.func,task_id:job.taskId,editor:true}); }
  catch (error) { report = {ok:false,error:'检查失败：'+error.message}; }
  if (!selectionStillCurrent(check) || S.csvDirty || S.xmlDirty || S.parameterWrites) return;
  showPreflight(report); markWorkflowPreflight(report);
  if (explicit) focusStage('check');
}
async function doPreflight() {
  if (!guardCsvChanges() || S.xmlDirty || S.parameterWrites || S.pendingRequests || S.runtimeExecutionPending) return toast('请先完成当前编辑或保存操作',false);
  if (S.inputTransition || S.runtime?.busy || S.preflightPending) return;
  if (!S.job) return toast('请先装配运行配置',false);
  if (taskIdentityDirty()) return toast('任务设置已修改，请先重新装配',false);
  S.preflightPending=true;
  const check=checkSelection();
  refreshWorkflow();
  try { await inspectSelection(check,true); }
  finally { S.preflightPending=false; refreshWorkflow(); }
}

async function locatePreflightIssue(issue, job) {
  if (job !== S.job) return;
  const field = issue.field;
  const controls = {PROJECT_DIR:'project',EXE_NAME:'config-EXE_NAME',schema:'runtime-config-select',
    schema_path:'runtime-config-select','RuntimeSchema@name':'job-name',
    task_id:(typeof Workbench !== 'undefined' && Workbench.currentStage?.() === 'workspace') ? 'desk-task-id' : 'task-id'};
  let control = field === 'func'
    ? ((typeof Workbench !== 'undefined' && Workbench.currentStage?.() === 'workspace') ? $('desk-func-select') : document.querySelector?.('input[name="func"]:checked'))
    : controls[field] && $(controls[field]);
  if (field === 'EXE_NAME') {
    focusSetupIssue({section:'project',target:'config-EXE_NAME',key:field,message:issue.message});
    return;
  }
  if (field === 'schema' || field === 'schema_path') {
    focusStage('assembly');
  } else if (field === 'RuntimeSchema@name') {
    focusStage('assembly');
    if (typeof setRuntimeConfigMode === 'function' && S.job?.mode !== 'existing') setRuntimeConfigMode('new');
  }
  if (!control) {
    focusStage('workspace');
    if (typeof Workbench !== 'undefined') Workbench.selectEditorTab?.('params');
    if (S.paramsForJob !== job) await loadParams();
    if (S.job !== job || S.xmlDirty || S.csvDirty) return;
    const fields = S.paramsData?.groups?.flatMap(group=>group.rows.map(row=>row.name)) || [];
    const tag = fields.includes(field) ? field : /^(Height|Clutter|Building|BulidVector|Projection).*Path$/.test(field) && fields.includes('MapPath') ? 'MapPath' : '';
    if (tag) {
      const find = () => [...$('params-area').querySelectorAll('[data-tag],[data-readonly-tag]')].find(el=>(el.dataset.tag || el.dataset.readonlyTag) === tag);
      control = find();
      if (!control) { S.paramsScope='all'; S.paramsSearch=''; renderParams(S.paramsData); control=find(); }
    }
    if (!control) {
      const pathInput = [...$('local-path-fields').querySelectorAll('[data-local-path-tag]')].find(el=>el.dataset.localPathTag === field);
      if (pathInput && !$('existing-schema-options').classList.contains('hidden')) {
        focusStage('assembly');
        control=pathInput;
      }
    }
    if (!control) {
      focusStage('assembly');
      control = $('runtime-config-select');
      toast(`${field || '输入'} 需在运行 XML 或其引用文件中检查：${issue.path || job?.schema || ''}`,false);
    }
  }
  const panel = control?.closest?.('[data-panel]');
  if (panel?.dataset?.panel) focusStage(panel.dataset.panel);
  const stage = control?.closest?.('.workflow-stage');
  if (stage) focusStage(stage.dataset.stage);
  for (let parent=control?.parentElement; parent; parent=parent.parentElement) if (parent.tagName==='DETAILS') parent.open=true;
  control?.scrollIntoView?.({block:'center'}); control?.focus?.();
}
function showPreflight(report) {
  const mode = report.context?.mode, issues = report.issues || [], box = $('preflight-report');
  const errors = issues.filter(i=>i.severity === 'error').length, warnings = issues.filter(i=>i.severity === 'warning').length;
  box.textContent = (report.error || (report.ok ? '运行前检查通过' : '运行前检查未通过')) +
    (report.issues ? ` · ${errors} 项错误，${warnings} 项警告` : '') +
    (mode ? `\n配置模式：${mode.requested ?? '缺省 ground'}；本功能使用：${mode.effective}` : '');
  const job=S.job;
  for (const issue of issues) {
    const item = document.createElement(issue.field ? 'button' : 'span');
    item.textContent = `${issue.severity === 'error' ? '错误' : '警告'}：${issue.message}` +
      (issue.field ? ` [${issue.field}]` : '') + (issue.path ? `\n${issue.path}` : '');
    if (issue.field) { item.type='button'; item.onclick=()=>locatePreflightIssue(issue,job); }
    box.append('\n',item);
  }
}

const runtimeDisabled = new WeakMap();
async function withInputTransition(action) {
  if (S.inputTransition) return;
  S.inputTransition = true;
  applyRuntimeState(S.runtime || {busy:false});
  try { return await action(); }
  finally {
    S.inputTransition = false;
    applyRuntimeState(S.runtime || {busy:false});
  }
}
function applyRuntimeState(state, restore = false) {
  if (!state || state.error) return;
  S.runtime = state;
  S.runtimeSerial = (S.runtimeSerial || 0) + 1;
  const effectiveBusy = !!state.busy || !!S.inputTransition;
  const phases = {building:'编译中',checking:'运行前检查中',preparing:'准备中',running:'运行中',cancelling:'取消中',finalizing:'验证结果中'};
  const statusEl = $('runtime-status');
  if (statusEl) {
    statusEl.textContent = state.busy
      ? `${state.external ? '其他平台实例正在操作；' : ''}${state.func || state.label || '任务'}：${phases[state.phase] || state.phase}；相关输入已锁定` : '平台空闲';
    statusEl.classList?.toggle?.('is-busy', !!state.busy);
  }
  const controls = [...document.querySelectorAll('[data-runtime-write]'),
    ...document.querySelectorAll('#params-area textarea, #panel-setup select, #panel-assembly textarea, #panel-assembly input, #panel-assembly select, #panel-workspace textarea, #panel-workspace input, #panel-workspace select, #params-area input, #params-area select, #params-area button, #stage-inputs textarea, #stage-assembly textarea, #stage-inputs input, #stage-inputs select, #stage-assembly input, #stage-build select, #btn-use-executable, #project-config-form input, #project-config-form select, #machine-config-form input')];
  controls.forEach(node => {
    if (node === $('btn-apply-schema') || node === $('btn-cleanup-apply') || (S.workflow && ['btn-run','btn-build','btn-render','btn-preflight','btn-use-executable'].some(id=>node === $(id)))) { runtimeDisabled.delete(node); return; }
    if (node.dataset?.defaultTag) {
      const d=S.paramsData?.thirdpart_defaults?.[node.dataset.defaultTag];
      node.disabled=effectiveBusy || !!S.xmlDirty || !d?.available; return;
    }
    if (effectiveBusy) {
      if (!runtimeDisabled.has(node)) runtimeDisabled.set(node, !!node.disabled);
      node.disabled = true;
    } else if (runtimeDisabled.has(node)) {
      node.disabled = runtimeDisabled.get(node);
      runtimeDisabled.delete(node);
    }
  });
  refreshSchemaApplyState();
  refreshCleanupState();
  if (S.workflow) refreshWorkflow();
  if (S.workflow) refreshCsvDirtyState();
  $("csv-wrap").querySelectorAll?.("[contenteditable]").forEach(node=>node.contentEditable=effectiveBusy ? "false" : "true");
  if (restore && !S.buildRun && state.busy && !state.external && state.sid && (S.sid !== state.sid || S.consoleHistorical)) {
    if (state.operation_id && state.sid === state.build_sid) S.buildRun = state.operation_id;
    attachConsole(state.sid, `恢复会话 ${state.sid}：`);
  }
  if (!effectiveBusy && S.runtimeRestoreDeferred && !S.pollTimer && !S.launchPending) {
    S.runtimeRestoreDeferred = false;
    S.runtimeRestorePromise = refreshRuntimeConfigs({restore:true});
  }
}

async function refreshRuntimeState(restore = false) {
  if (S.runtimeRefreshPending) return;
  S.runtimeRefreshPending = true;
  const serial = S.runtimeSerial || 0;
  const epoch = S.projectEpoch;
  try {
    const state = await get('runtime_state');
    if (epoch === S.projectEpoch && serial === (S.runtimeSerial || 0)) applyRuntimeState(state, restore);
  } catch (error) {
    if (epoch === S.projectEpoch) $('runtime-status').textContent = `运行状态暂不可用：${error.message}`;
  } finally {
    S.runtimeRefreshPending = false;
  }
}

async function stopCurrentOperation() {
  if (S.buildRun) {
    try { const r = await post('cancel_build_and_run',{operation_id:S.buildRun}); if (r.error) toast(r.error,false); }
    catch (error) { toast(`停止请求失败：${error.message}`,false); }
    return;
  }
  if (!S.runtime?.busy || S.runtime.external || !S.runtime.sid) return toast('当前没有可由本页面停止的操作', false);
  try {
    const result = await post('stop', {sid:S.runtime.sid});
    if (result.error) toast(result.error, false);
    if (result.runtime) applyRuntimeState(result.runtime);
  } catch (error) { toast(`停止请求失败：${error.message}`, false); }
}

function rememberRunContext(sid, context) {
  if (!context?.func) return;
  if (S.resultSid === sid) { S.resultContext = context; return; }
  S.resultSid = sid;
  S.resultContext = context;
  clearHistoryComparison();
  S.resultRequest = (S.resultRequest || 0) + 1;
  $('btn-open-dir').disabled = true;
  if ($('btn-open-archive')) $('btn-open-archive').disabled = true;
  $('result-directory-only').checked = false;
  $('result-job').value = context.task_name || '';
}

const VERDICTS = {success:'成功',partial:'部分成功',no_update:'无模型更新',unconfirmed:'未确认',failed:'失败',cancelled:'已取消',pending:'处理中'};
function verdictClass(verdict) {
  return verdict === 'success' ? 'ok' : ['failed','cancelled'].includes(verdict) ? 'fail' : verdict === 'pending' ? 'running' : 'unknown';
}

const CURRENT_FILE_STATES = {matched:'仍匹配',changed:'已变化',missing:'有文件缺失',unconfirmed:'未确认'};
function currentFilesLabel(report) {
  return CURRENT_FILE_STATES[report.current_files?.status] || '未确认';
}
function resultBadgeClass(report) {
  const verdict = report.historical_verdict || report.verdict;
  if (report.historical && verdict === 'success' && report.current_files?.status !== 'matched') return 'unknown';
  return verdictClass(verdict);
}

function showOutcome(id, report) {
  const labels = {valid:'通过',invalid:'不完整或损坏',failed:'失败',unconfirmed:'未确认',pending:'待验证',
    usable:'可用',unusable:'不可用',success:'成功',partial:'部分成功',no_update:'无模型更新',skipped:'已跳过',
    not_applicable:'不适用',unassociated:'未关联',done:'已结束',exited:'已退出',running:'运行中',
    cancelling:'取消中',finalizing:'结果验证中',cancelled:'已取消',interrupted:'已中断'};
  const process = report.process || {}, artifacts = report.artifacts || {}, business = report.business || {};
  const exit = process.exit ?? process.exit_code ?? report.exit;
  const processLabel = process.status === 'exited' && exit === 0 ? '正常退出' : labels[process.status] || process.status || '未确认';
  const text = [`进程：${processLabel}；退出码 ${exit ?? (report.status === 'interrupted' ? '未记录' : '尚未退出')}`,
    `产物验证：${labels[artifacts.status] || artifacts.status || '未确认'}`,
    `业务可用性：${labels[business.status] || business.status || '未确认'}`];
  if (report.historical) text.push(`当时验证结果：${VERDICTS[report.historical_verdict || report.verdict] || '未确认'}`,
    `当前文件匹配状态：${currentFilesLabel(report)}；当时结论不代表当前文件状态`);
  if (report.archive) text.push(`运行归档：${({complete:'已保存',pending:'准备中',incomplete:'不完整'})[report.archive.status] || '未确认'}` +
    (report.archive.dir || report.archive_dir ? `\n  ${report.archive.dir || report.archive_dir}` : ''));
  if (report.context?.rerun_of != null) text.push(`重跑来源：会话 ${report.context.rerun_of}`);
  const mode = report.context?.mode;
  if (mode) text.push(`配置模式：${mode.requested ?? '缺省 ground'}；实际计算：${mode.effective}`);
  if (id !== 'result-validation') text.push(...calibrationLines(business,labels));
  (artifacts.checked || []).forEach(item => {
    if (item.valid != null && (id !== 'result-validation' || !business.metrics)) text.push(`${item.path || item.file || ''}：有效栅格 ${item.valid}` +
      (item.total != null ? ` / ${item.total}` : '') + (item.changed === false ? '；本次归属未确认' : ''));
  });
  (report.issues || []).forEach(issue => text.push(`${issue.severity === 'error' ? '问题' : '提示'}：${issue.message}` + (issue.path ? `\n  ${issue.path}` : '')));
  if (report.internal_error) text.push(report.internal_error);
  $(id).textContent = text.join('\n');
  if (id === 'run-outcome' && typeof Workbench !== 'undefined') Workbench.setLastOutcome?.(report);
}

function calibrationLines(business, labels) {
  const text = [];
  if (business.total != null) text.push(`校正站点：${business.total}；成功：${business.succeeded ?? 0}；更新：${business.updated ?? 0}；失败：${business.failed ?? 0}；未更新：${business.no_update ?? 0}`);
  (business.sites || []).forEach(site => text.push(`${site.site}：${site.success ? '校正成功' : '校正失败'}，${site.update ? '有更新' : '未更新'}，网格 ${site.grids}，原因码 0x${Number(site.code).toString(16)}`));
  const countText = counts => ['processed','total','succeeded','success','updated','skipped','failed','unconfirmed']
    .filter(key => counts[key] != null).map(key =>
      `${({processed:'处理',total:'总数',succeeded:'成功',success:'成功',updated:'更新',skipped:'跳过',failed:'失败',unconfirmed:'未确认'})[key]} ${counts[key]}`).join('，');
  if (business.counts) text.push('模型类别汇总：' + countText(business.counts));
  Object.entries(business.model_kinds || {}).forEach(([kind, outcome]) => {
    text.push(`${({cells:'站点模型',general:'通用模型',scenes:'场景模型'})[kind] || kind}：${labels[outcome.status] || outcome.status || '未确认'}` +
      (countText(outcome) ? `；${countText(outcome)}` : '') +
      (outcome.unit ? `；单位：${({site_groups:'站点组',models:'模型',scenes:'场景'})[outcome.unit] || outcome.unit}` : '') +
      (outcome.reason ? `；${outcome.reason}` : ''));
    if (outcome.expected_objects != null) text.push(`  已核实更新的小区：${outcome.verified_objects?.length ?? 0} / ${outcome.expected_objects}`);
    for (const item of outcome.verified_objects || []) text.push(`  小区 ${item.cell_id}：已核实模型更新（站点 ${item.site}）`);
    (outcome.items || []).forEach((item, index) => text.push(
      `  ${item.label || item.name || item.id || item.site || index + 1}：${labels[item.status] || item.status || '未确认'}` +
      (item.reason ? `；${item.reason}` : '')));
  });
  return text;
}

const CARD_NAMES = {pred:'室外覆盖预测',predindoor:'室内覆盖预测',commsensing:'通感一体化预测',cali:'传播模型校正'};
const PRODUCT_STATES = {current:'本次产物',old:'原有文件，未确认本次生成',missing:'缺失',invalid:'无效或无法读取',
  empty:'空文件',all_invalid:'无有效栅格',unconfirmed:'未确认'};
function showBusinessCard(report) {
  const card = $('result-card');
  if (!card) return;
  const func = report?.context?.func, name = CARD_NAMES[func];
  card.hidden = !report?.associated || !name;
  if (card.hidden) return;
  $('result-card-title').textContent = name;
  const business = report.business || {}, text = [];
  if (func === 'cali') {
    text.push(...calibrationLines(business,{...VERDICTS,skipped:'已跳过'}));
    for (const item of business.model_changes || []) text.push(`模型 ${item.name}（ID ${item.id}）${item.field}：${item.old} → ${item.current}\n  ${item.path}`);
  } else {
    const metrics = business.metrics || [];
    for (const family of func === 'commsensing' ? ['communication','sensing'] : [null]) {
      const items = family ? metrics.filter(item=>item.family===family) : metrics;
      if (family) text.push(family==='communication'?'通信指标：':'感知指标：');
      if (!items.length) text.push(family==='communication' ? '  本次记录没有独立的通信指标文件。' : '  暂无可核对的指标文件。');
      for (const item of items) {
        const layer = func === 'predindoor' ? '楼层' : '图层';
        const ratio = func === 'predindoor' ? `；有效占比 ${item.ratio == null ? '无法计算' : (item.ratio*100).toLocaleString('zh-CN',{maximumFractionDigits:2})+'%'}` : '';
        const counts = item.valid == null ? '' : `；有效栅格 ${item.valid}` + (item.invalid == null ? '' : ` / ${item.valid+item.invalid}`);
        text.push(`区域 ${item.region ?? '未记录'} · ${layer} ${item.layer ?? '未记录'} · ${item.metric}：${PRODUCT_STATES[item.status] || '未确认'}${counts}${ratio}\n  ${item.path || ''}`);
      }
    }
    if (func === 'predindoor') {
      const item = business.building || {};
      text.push(`building.txt：${PRODUCT_STATES[item.status] || '未确认'}${item.path ? `；${item.path}` : ''}`);
    }
  }
  $('result-card-body').textContent = text.join('\n') || '暂无可核对的业务结果。';
}

function attachConsole(sid, title, onDone = null, {historical = false} = {}) {
  const epoch = S.projectEpoch, project = S.project, sentDraft = {...S.projectDraft};
  const attachment = S.consoleAttachment = (S.consoleAttachment || 0) + 1;
  const current = () => attachment === S.consoleAttachment && sid === S.sid && epoch === S.projectEpoch;
  S.sid = sid; S.since = 0; S.consoleHistorical = historical;
  showOperation(title);
  $("btn-export-log").disabled = false;
  const con = $("run-console");
  con.textContent = title + "\n";
  const diagnosticList=$('compiler-diagnostics');
  if (diagnosticList) {
    diagnosticList.textContent='';
    if (diagnosticList.dataset) { diagnosticList.dataset.errors='0'; diagnosticList.dataset.warnings='0'; }
  }
  const diagDrawer=$('diagnostics-drawer');
  if (diagDrawer) { diagDrawer.open=false; diagDrawer.classList?.add('hidden'); }
  $('run-outcome').textContent = '';
  $("run-status").className = "badge running hidden";
  S.closeConsoleTransport?.();
  let polling = false, stopped = false, timer = null, source = null;
  let liveLine = null;
  const timerKey = historical ? 'historyPollTimer' : 'pollTimer';
  function closeTransport() {
    stopped = true;
    source?.close();
    if (timer !== null) clearInterval(timer);
    if (S.closeConsoleTransport === closeTransport) {
      S.closeConsoleTransport = null;
      S[timerKey] = null;
    }
  }
  S.closeConsoleTransport = closeTransport;
  const connection = $('run-connection');
  if (connection) connection.textContent = historical ? '正在读取历史日志…' : '日志连接中…';
  async function display(r, cursor) {
    if (stopped || !current()) return;
    if (r.code === 'SESSION_NOT_FOUND') {
      closeTransport();
      S.sid = 0; S.consoleHistorical = false;
      if (S.resultSid === sid) { S.resultSid = 0; S.resultContext = null; }
      $('btn-export-log').disabled = true;
      $('run-status').className = 'badge unknown';
      $('run-status').textContent = '会话已失效；结果未确认';
      $('run-outcome').textContent = `${r.error}；目录浏览不作为本次成功证据。`;
      if (connection) connection.textContent = '会话不可用';
      await refreshRuntimeState(true);
      return;
    }
    if (r.error) throw new Error(r.error);
    if (connection) connection.textContent = r.has_more ? '日志已连接；正在补读后续日志…' : '日志已连接';
    if (connection && r.cleanup_error && !['done','interrupted'].includes(r.status))
      connection.textContent = `正在等待编译进程收尾：${r.cleanup_error}`;
    rememberRunContext(sid, r.context);
    const outputLines = r.lines || [];
    const next = Number.isFinite(r.next_since) ? r.next_since : cursor + outputLines.length;
    if (next < cursor || (r.has_more && next <= cursor)) throw new Error('日志分页游标无效');
    const partial = r.has_more ? '' : r.partial;
    if (outputLines.length) {
      liveLine?.remove();
      const positions=new Map((r.diagnostics || []).map(d=>[d.log_line,d]));
      const frag = outputLines.map((l,i) => {
        const number=cursor+i+1, d=positions.get(number);
        if (d && diagnosticList) {
          addCompilerDiagnostic(sid,d);
          return `<span id="build-log-${sid}-${number}" tabindex="-1" class="${d.severity==='error'?'err':'warn'}">${esc(l)}</span>`;
        }
        const cls = /FATAL|ERROR/.test(l) ? "err" : /WARN/.test(l) ? "warn" : "";
        return cls ? `<span class="${cls}">${esc(l)}</span>` : esc(l);
      }).join("\n");
      con.insertAdjacentHTML("beforeend", frag + "\n");
    }
    if (partial || liveLine && (outputLines.length || typeof partial === 'string')) {
      liveLine ||= document.createElement('span');
      liveLine.textContent = partial || '';
      if (partial) con.append(liveLine);
    }
    if (outputLines.length || partial) con.scrollTop = con.scrollHeight;
    if (typeof Workbench !== 'undefined')
      Workbench.receive(sid,r.logChannel || (r.context?.operation === 'build' ? 'build':'run'),outputLines,cursor,r.diagnostics,partial);
    S.since = next;
    if (['done','interrupted'].includes(r.status) && !r.has_more) {
      closeTransport();
      // A terminal response is backend evidence that this session released its
      // lease. Do not make local unlock depend on a separate refresh request.
      if (!historical && !S.runtime?.external && S.runtime?.sid === sid) applyRuntimeState({busy:false,phase:'idle'});
      else if (S.workflow) refreshWorkflow();
      const b = $("run-status");
      b.classList.remove("hidden");
      const result = r.result || {verdict:r.exit === 0 ? 'unconfirmed' : 'failed',process:{status:'done',exit:r.exit}};
      const report = {...result, status:r.status, historical:historical || r.historical, context:r.context, internal_error:r.internal_error,
        current_files:r.current_files || result.current_files, archive:r.archive || result.archive};
      b.className = 'badge ' + resultBadgeClass(report);
      b.textContent = `${historical ? '历史会话 ' + sid + '；当时：' : ''}${VERDICTS[result.verdict] || '未确认'} · 退出码 ${r.exit ?? '未记录'}`;
      if (!historical && r.context?.func) S.runVerdict=result.verdict;
      showOutcome('run-outcome', report);
      if (connection) connection.textContent = historical ? '历史日志已读取完整' : '日志已读取完整';
      if (!historical) toast(`${r.label}：${VERDICTS[result.verdict] || '未确认'}，退出码 ${r.exit}`, result.verdict === 'success');
      try {
        if (onDone) await onDone(r);
        else if (!historical && r.context?.operation_id && !r.historical && r.status !== 'interrupted') {
          S.buildRun = r.context.operation_id;
          await followBuildRun(S.buildRun, epoch, r.context.schema_name || '已保存任务');
        }
        else if (!historical && r.context?.operation === 'build' && !r.context.operation_id && epoch === S.projectEpoch &&
                 r.context.project?.replace(/\\/g, '/') === project) {
          const status = await post('build_status', {});
          if (!current()) return;
          if (status.error) return setupError(status);
          applyBuildStatus(status, sentDraft);
        }
      } catch (error) {
        if (attachment === S.consoleAttachment && sid === S.sid && project === S.project && connection)
          connection.textContent = `日志已读取完整；后续状态刷新失败：${error.message}。可重新检测程序状态。`;
      } finally {
        // Runtime and history discovery are independent of the completion
        // callback; a slow request must not hold the completed task's controls.
        void refreshRuntimeState();
        if (S.historyInitialized) void loadRunHistory();
        if (S.workflow) refreshWorkflow();
      }
    }
  }
  function startPolling() {
    if (stopped || timer !== null) return;
    source?.close();
    source = null;
    if (connection) connection.textContent = '正在按游标读取日志…';
    timer = setInterval(async () => {
      if (polling || stopped || !current()) return;
      polling = true;
      const cursor = S.since;
      try { await display(await get('output',`sid=${sid}&since=${cursor}&limit=500`),cursor); }
      catch (error) { if (current() && connection) connection.textContent = `读取日志失败，正在重试：${error.message}`; }
      finally { polling = false; }
    },700);
    S[timerKey] = timer;
  }
  if (typeof EventSource === 'function') {
    try {
      source = new EventSource(`/api/events?sid=${sid}&since=0`);
      S[timerKey] = source;
      let failures = 0;
      const receive = async event => {
        if (!source || stopped || !current()) return;
        try {
          const r = JSON.parse(event.data), cursor = S.since;
          if (event.type === 'build_log' || event.type === 'run_log') r.logChannel = event.type === 'build_log' ? 'build':'run';
          if (!r.error && r.sid !== sid) throw Error('会话编号不一致');
          if (event.type === 'log_tail') {
            if (r.since !== cursor || typeof r.partial !== 'string') throw Error('日志进度不连续');
            await display(r,cursor);
            return;
          }
          if (Array.isArray(r.lines)) {
            if (r.next_since <= cursor) return;
            if (r.since !== cursor || r.next_since !== cursor+r.lines.length || String(r.next_since) !== event.lastEventId)
              throw Error('日志批次不连续');
          } else if (!r.error && r.next_since !== cursor) throw Error('日志尚未读取完整');
          if (r.lines?.length) failures = 0;
          await display(r,cursor);
        } catch { startPolling(); }
      };
      for (const type of ['build_log','run_log','log_tail','state_change']) source.addEventListener(type,receive);
      source.onerror = () => {
        if (!source || stopped || !current()) return;
        if (++failures >= 3 || source.readyState === 2) startPolling();
        else if (connection) connection.textContent = '推送连接中断，正在续读日志…';
      };
    } catch { startPolling(); }
  } else startPolling();
  if(S.workflow) refreshWorkflow();
  return attachment;
}

async function exportRunLog() {
  const selectedSid = () => typeof Workbench === 'undefined' ? S.sid : Workbench.exportSid();
  const sid = selectedSid(), epoch = S.projectEpoch, project = S.project;
  if (!sid) return toast("尚无运行日志，请先运行程序或工具", false);
  const button = $("btn-export-log");
  button.disabled = true;
  let url;
  try {
    // Fetch from the beginning, including output not yet delivered by UI polling.
    const r = await get("output", `sid=${sid}&since=0`);
    if (sid !== selectedSid() || epoch !== S.projectEpoch) return;
    if (r.error) return toast(`日志导出失败：${r.error}`, false);
    const snapshotTotal = r.total;
    const outputLines = [...(r.lines || [])].slice(0, snapshotTotal);
    let cursor = Number.isFinite(r.next_since) ? r.next_since : outputLines.length;
    let more = r.has_more;
    while (more && cursor < snapshotTotal) {
      const page = await get('output', `sid=${sid}&since=${cursor}&limit=500`);
      if (sid !== selectedSid() || epoch !== S.projectEpoch) return;
      if (page.error) throw new Error(page.error);
      const lines = page.lines || [];
      const next = Number.isFinite(page.next_since) ? page.next_since : cursor + lines.length;
      if (next <= cursor) throw new Error('日志分页游标无效，请重试');
      outputLines.push(...lines.slice(0, snapshotTotal - outputLines.length));
      cursor = next; more = page.has_more;
    }
    if (outputLines.length < snapshotTotal) throw new Error('日志读取不完整，请重试');
    const now = new Date();
    const lines = [
      "LiShuttle 运行日志", `项目：${project || ""}`, `会话：${sid}`,
      `运行指令/工具：${r.label}`, `导出时间：${now.toISOString()}`,
      `状态：${r.status === 'interrupted' ? '已中断' : r.status === "done" ? "已结束" : "运行中（截至导出时）"}`,
      `退出码：${r.exit == null ? (r.status === 'interrupted' ? '未记录' : '尚未退出') : r.exit}`, `日志行数：${snapshotTotal + (r.partial ? 1 : 0)}`,
      "", ...outputLines, r.partial || "",
    ];
    const blob = new Blob(["\uFEFF", lines.join("\r\n")], {type:"text/plain;charset=utf-8"});
    url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `run-log-${now.toISOString().replace(/[:.]/g, "-")}-session-${sid}.log`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    toast("日志已导出；运行中的日志包含截至导出时已收集的输出");
  } catch (error) {
    if (sid === selectedSid() && epoch === S.projectEpoch) toast(`日志导出失败：${error.message}`, false);
  } finally {
    if (url) setTimeout(() => URL.revokeObjectURL(url), 1000);
    button.disabled = !selectedSid();
  }
}

/* ---------------- 结果 ---------------- */

let lastResultsDir = "";
let lastArchiveDir = "";
let directorySelection = null;

function historyDate(value) {
  if (value == null || value === '') return '时间未记录';
  const date = new Date(typeof value === 'number' && value < 1e12 ? value * 1000 : value);
  return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString('zh-CN', {hour12:false});
}

async function initRunHistory() {
  if (!$('run-history-list')) return;
  S.historyInitialized = true;
  $('btn-history-refresh').onclick = () => loadRunHistory();
  $('btn-history-prev').onclick = () => loadRunHistory(Math.max(0, S.historyState.offset - S.historyState.limit));
  $('btn-history-next').onclick = () => loadRunHistory(S.historyState.offset + S.historyState.limit);
  const archive = $('btn-open-archive');
  if (archive) archive.onclick = openRunArchive;
  if ($('btn-history-compare')) $('btn-history-compare').onclick = () => compareHistoryRun(S.historySelection);
  if ($('btn-history-rerun')) $('btn-history-rerun').onclick = rerunHistory;
  return resetRunHistory();
}

function resetRunHistory() {
  if (S.historyPollTimer) {
    clearInterval(S.historyPollTimer); S.historyPollTimer = null;
    S.consoleAttachment = (S.consoleAttachment || 0) + 1;
  }
  S.historyState = {offset:0,limit:10,total:0,runs:[],request:0};
  clearHistoryComparison();
  showBusinessCard(null);
  directorySelection = null;
  S.consoleHistorical = false;
  lastArchiveDir = '';
  const archive = $('btn-open-archive');
  if (archive) archive.disabled = true;
  const connection = $('run-connection');
  if (connection) connection.textContent = '';
  $('btn-open-dir').disabled = true;
  $('run-outcome').textContent = '';
  $('result-validation').textContent = '';
  if (!S.historyInitialized) return;
  $('run-history-list').innerHTML = '';
  $('run-history-page').textContent = '';
  return loadRunHistory(0);
}

async function loadRunHistory(offset = S.historyState?.offset || 0) {
  if (!S.historyInitialized) return;
  if (!S.project) {
    $('run-history-status').textContent = '请先选择项目，再查看最近运行。';
    $('run-history-list').textContent = '尚未选择项目。';
    return;
  }
  const state = S.historyState, epoch = S.projectEpoch;
  const request = ++state.request;
  const current = () => state === S.historyState && epoch === S.projectEpoch && request === state.request;
  $('run-history-status').textContent = '正在读取最近运行…';
  $('btn-history-prev').disabled = true;
  $('btn-history-next').disabled = true;
  try {
    const report = await get('history', `limit=${state.limit}&offset=${offset}`);
    if (!current()) return;
    if (report.error) throw new Error(report.error);
    state.offset = offset; state.total = report.total || 0; state.runs = report.runs || [];
    const list = $('run-history-list');
    if (!state.runs.length) { list.innerHTML = ''; list.textContent = '当前项目暂无运行记录。'; }
    else {
      list.innerHTML = state.runs.map(run => {
        const sid = esc(String(run.sid)).replace(/"/g, '&quot;');
        return `<button type="button" class="history-run${String(run.sid) === String(S.resultSid) ? ' selected' : ''}" data-history-sid="${sid}">` +
          `<span class="history-name">${esc(run.context?.task_name || run.label || '本地任务')} <small>会话 ${esc(run.sid)}</small></span>` +
          `<span class="history-meta">${esc(historyDate(run.created_at))} · 当时：${esc(VERDICTS[run.result?.verdict] || (run.status === 'running' ? '运行中' : '未确认'))}</span></button>`;
      }).join('');
      list.querySelectorAll('[data-history-sid]').forEach(button => { button.onclick = () => selectHistoryRun(button.dataset.historySid); });
    }
    $('run-history-status').textContent = '历史结论仅描述运行当时；选择记录后检查当前文件是否匹配。';
    $('run-history-page').textContent = state.total ? `${offset + 1}–${Math.min(offset + state.limit, state.total)} / ${state.total} 条` : '0 条';
    $('btn-history-prev').disabled = offset === 0;
    $('btn-history-next').disabled = offset + state.limit >= state.total;
    if (typeof Workbench !== 'undefined') Workbench.renderQuickLists?.();
  } catch (error) {
    if (!current()) return;
    $('run-history-status').textContent = `最近运行读取失败：${error.message}；可点击刷新重试。`;
    $('btn-history-prev').disabled = state.offset === 0;
    $('btn-history-next').disabled = state.offset + state.limit >= state.total;
  }
}

async function selectHistoryRun(sid) {
  const run = S.historyState?.runs.find(item => String(item.sid) === String(sid));
  if (!run) return;
  if (S.buildRun || S.runtime?.busy || S.pollTimer || S.launchPending || S.inputTransition) {
    return toast(S.runtime?.external
      ? '其他平台实例正在操作，请等待结束后再查看历史日志与结果。'
      : '当前运行或编译尚未结束，请等待结束后再查看历史日志与结果。', false);
  }
  clearHistoryComparison();
  if (run.context?.func) {
    S.historySelection = run.sid;
    const panel = $('history-comparison');
    if (panel) panel.hidden = false;
    $('history-comparison-text').textContent = `会话 ${run.sid}：可与当前已保存的运行 XML 比较。`;
  }
  S.resultSid = run.sid; S.resultContext = run.context || {};
  $('result-job').value = run.context?.task_name || '';
  $('result-directory-only').checked = false;
  attachConsole(run.sid, `历史会话 ${run.sid}：${run.label || run.context?.task_name || ''}`, null, {historical:true});
  return loadResults();
}

function clearHistoryComparison() {
  S.historySelection = null; S.rerunReview = null;
  S.historyComparisonRequest = (S.historyComparisonRequest || 0) + 1;
  const panel = $('history-comparison');
  if (panel) panel.hidden = true;
  if ($('btn-history-rerun')) $('btn-history-rerun').disabled = true;
}

function historyComparisonKey() {
  return JSON.stringify([S.projectEpoch,S.historySelection,S.profileRevision,S.workflow?.contentRevision,
    S.job?.schema,S.job?.func,S.job?.taskId]);
}

async function compareHistoryRun(sid) {
  if (!sid || S.historySelection !== sid) return;
  const panel = $('history-comparison'), text = $('history-comparison-text'), button = $('btn-history-rerun');
  if (panel) panel.hidden = false;
  button.disabled = true; S.rerunReview = null;
  const request = S.historyComparisonRequest = (S.historyComparisonRequest || 0) + 1;
  const key = historyComparisonKey(), job = S.job;
  const current = () => S.historyComparisonRequest === request && key === historyComparisonKey() && job === S.job;
  if (!job?.schema || !job?.func || job.taskId == null) {
    text.textContent = '请先加载或装配当前运行 XML。'; return;
  }
  text.textContent = '正在比较历史和当前已保存的参数…';
  try {
    const r = await post('history_compare',{sid,schema:job.schema,func:job.func,task_id:String(job.taskId)});
    if (!current()) return;
    if (!r.ok) { text.textContent = r.error || '无法比较历史参数。'; return; }
    renderHistoryComparison(r);
    S.rerunReview = {key,sid,job,report:r}; button.disabled = !r.rerun_id;
  } catch (error) { if (current()) text.textContent = `无法比较历史参数：${error.message}`; }
}

async function rerunHistory() {
  const review = S.rerunReview;
  if (!review || !S.historySelection) return;
  const reason = buildRunBlocker();
  if (reason || !guardCsvChanges()) return toast(reason || '请先保存工参编辑',false);
  if (review.key !== historyComparisonKey() || review.job !== S.job) return compareHistoryRun(S.historySelection);
  const r = review.report, job = S.job;
  const note = r.archive_available ? `XML 参数差异 ${r.parameters?.length || 0} 项。` : '缺少历史 XML，无法比较参数。';
  if (!confirm(`用当前已保存配置创建新会话？\n${S.project || ''} · ${S.projectConfig?.PRESET || '当前预设'}\n${job.schema} · ${job.func} · 任务 ${job.taskId}\n选择差异 ${r.changes?.length || 0} 项，${note} 原会话 ${review.sid} 将保留。`)) return;
  S.rerunReview = null; $('btn-history-rerun').disabled = true;
  await doRun({history_sid:review.sid,rerun_id:r.rerun_id});
}

async function openResultDirectory(kind) {
  const selection = directorySelection;
  if (!selection || selection.epoch !== S.projectEpoch || selection.request !== S.resultRequest ||
      (kind === 'archive' ? !lastArchiveDir : !lastResultsDir)) return toast('没有可用的会话目录',false);
  try {
    const result = await post('open_result_directory', {kind,...selection.target});
    if (result.error) toast(result.error,false);
  } catch (error) { toast(`无法打开目录：${error.message}`,false); }
}

function openRunArchive() { return openResultDirectory('archive'); }

async function loadResults() {
  const epoch = S.projectEpoch;
  const request = S.resultRequest = (S.resultRequest || 0) + 1;
  const enteredJob = $('result-job').value.trim();
  const job = enteredJob || (S.job && S.job.name);
  const sid = !$("result-directory-only").checked && S.resultSid && (!enteredJob || enteredJob === S.resultContext?.task_name) ? S.resultSid : 0;
  if (!job && !sid) return toast("填任务名或先运行任务", false);
  lastArchiveDir = ''; lastResultsDir = ''; directorySelection = null;
  showBusinessCard(null);
  const archiveButton = $('btn-open-archive');
  if (archiveButton) archiveButton.disabled = true;
  $('btn-open-dir').disabled = true;
  $('result-status').className = 'badge running';
  $('result-status').textContent = sid ? `正在读取会话 ${sid}…` : '正在读取任务目录…';
  $('result-validation').textContent = '';
  $('result-files').innerHTML = ''; $('result-log').textContent = '';
  try {
  const schema = S.job?.mode === 'existing' && (!enteredJob || enteredJob === S.job.name) ? S.job.schema : '';
  const r = await get("results", sid ? `sid=${sid}` : schema ? `schema=${encodeURIComponent(schema)}` : `job=${encodeURIComponent(job)}`);
  if (epoch !== S.projectEpoch || request !== S.resultRequest) return;
  if (r.error) throw new Error(r.error);
  lastResultsDir = r.dir || "";
  directorySelection = {epoch,request,target:sid ? {sid} : schema ? {schema} : {job}};
  $('btn-open-dir').disabled = !lastResultsDir || !r.exists;
  lastArchiveDir = r.archive?.dir || r.archive_dir || '';
  const archive = $('btn-open-archive');
  if (archive) archive.disabled = !lastArchiveDir;
  const b = $("result-status");
  showOutcome('result-validation', r);
  showBusinessCard(r);
  if (!r.exists && !r.historical) {
    b.className = "badge fail"; b.textContent = "输出目录不存在";
    $("result-files").innerHTML = ""; $("result-log").textContent = "";
    return;
  }
  b.classList.remove("hidden");
  b.className = 'badge ' + (r.associated ? resultBadgeClass(r) : 'unknown');
  b.textContent = r.historical
    ? `历史会话 ${sid}；当时：${VERDICTS[r.historical_verdict || r.verdict] || '未确认'}；当前文件：${currentFilesLabel(r)}`
    : r.associated ? `会话 ${sid}：${VERDICTS[r.verdict] || '未确认'}` : '目录浏览：未关联本次运行';
  $("result-files").innerHTML = (r.files || []).map(f =>
    `<div><span>${esc(f.rel)}</span><span class="muted">${f.size}</span></div>`).join("");
  if (!r.exists && r.historical) $('result-files').textContent = '当前输出目录不存在；可查看本次运行归档。';
  const src = r.log_file
    ? `\n（历史目录日志：${esc(r.log_file)}；不作为本次成功证据）` : "";
  $("result-log").innerHTML =
    (r.log_tail || []).map(l => {
      const cls = /FATAL|ERROR/.test(l) ? "err" : /WARN/.test(l) ? "warn" : "";
      return cls ? `<span class="${cls}">${esc(l)}</span>` : esc(l);
    }).join("\n") + src || "（无日志）";
  } catch (error) {
    if (epoch === S.projectEpoch && request === S.resultRequest) {
      $('result-status').className = 'badge unknown';
      $('result-status').textContent = '读取失败；结果未确认';
      $('result-validation').textContent = `结果读取失败：${error.message}`;
      toast(`结果读取失败：${error.message}`, false);
    }
  }
}
