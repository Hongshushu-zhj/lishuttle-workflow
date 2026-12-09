/* Unified Pipeline Workbench controller: single DOM, zero node-moving. */
'use strict';
const Workbench = (() => {
  const STAGES = ['setup', 'assembly', 'workspace', 'results'];
  const STAGE_MAP = {
    project: 'setup', build: 'setup', setup: 'setup',
    inputs: 'assembly', assembly: 'assembly',
    check: 'workspace', workspace: 'workspace',
    run: 'results', results: 'results',
  };
  let initialized = false, project = null, stagePreference = '', currentStage = 'setup', switchingStage = false;
  let editorTab = 'params', channel = 'run';
  let logFrame = null, renderedLog = null, renderedThrough = 0, liveText = null;
  let lastOutcome = null;
  const logs = new Map();

  const key = () => `lishuttle.stage:${project}`;

  function selectStage(id, remember = false) {
    const target = STAGE_MAP[id] || 'setup';
    if (remember) {
      stagePreference = target;
      try { sessionStorage.setItem(key(), target); } catch {}
    }
    currentStage = target;
    if (document.body?.dataset) document.body.dataset.stage = target;
    switchingStage = true;
    try {
      for (const stage of STAGES) {
        const panel = $('panel-' + stage);
        if (panel?.classList) panel.classList.toggle('hidden', stage !== target);
      }
    } finally {
      switchingStage = false;
    }
    document.querySelectorAll?.('[data-pipeline-stage]')?.forEach(btn => {
      const active = btn.dataset.pipelineStage === target;
      btn.classList?.toggle('is-current', active);
      if (active) btn.setAttribute?.('aria-current', 'step');
      else btn.removeAttribute?.('aria-current');
    });
    if (target === 'workspace') renderEditorFilePill();
  }

  function selectEditorTab(tab) {
    editorTab = tab === 'csv' ? 'csv' : 'params';
    const isCsv = editorTab === 'csv';
    switchingStage = true;
    try {
      $('tab-params')?.classList?.toggle('hidden', isCsv);
      $('csv-editor')?.classList?.toggle('hidden', !isCsv);
    } finally {
      switchingStage = false;
    }
    const btnParams = $('tab-btn-params'), btnCsv = $('tab-btn-csv');
    if (btnParams) {
      btnParams.classList?.toggle('is-active', !isCsv);
      btnParams.setAttribute?.('aria-selected', String(!isCsv));
    }
    if (btnCsv) {
      btnCsv.classList?.toggle('is-active', isCsv);
      btnCsv.setAttribute?.('aria-selected', String(isCsv));
    }
    renderEditorFilePill();
  }

  function compactPath(text, max = 48) {
    const s = String(text || '');
    if (s.length <= max || max < 14) return s;
    const sep = s.includes('\\') && !s.includes('/') ? '\\' : '/';
    const head = Math.max(8, Math.floor((max - 1) * 0.38));
    const tail = Math.max(10, max - head - 1);
    const rawHead = s.slice(0, head);
    const rawTail = s.slice(-tail);
    const hSep = rawHead.lastIndexOf(sep);
    const tSep = rawTail.indexOf(sep);
    const cleanHead = hSep > 4 ? rawHead.slice(0, hSep + 1) : rawHead;
    const cleanTail = tSep >= 0 && rawTail.length - tSep > 8 ? rawTail.slice(tSep) : rawTail;
    return `${cleanHead}…${cleanTail}`;
  }

  function renderEditorFilePill() {
    const pill = $('desk-editor-file');
    if (!pill) return;
    if (editorTab === 'csv') {
      const csvPath = $('csv-path')?.value || '';
      pill.textContent = csvPath ? `CSV：${compactPath(csvPath, 48)}` : '未选择工参 CSV';
      pill.title = csvPath;
    } else {
      const file = S.paramsData?.file || (S.job?.schema ? `当前 XML：${S.job.schema}` : '尚未加载运行 XML');
      pill.textContent = compactPath(file, 48);
      pill.title = file;
    }
  }

  function syncExecutionControls() {
    const funcs = [...(S.functions || [])].sort((a, b) => {
      const main = ['pred', 'commsensing', 'predindoor', 'cali'];
      return (main.includes(a) ? main.indexOf(a) : 99) - (main.includes(b) ? main.indexOf(b) : 99);
    });
    const optionMarkup = funcs.map(f => {
      const srv = (S.functionInfo || {})[f];
      const loc = typeof FUNC_INFO !== 'undefined' ? FUNC_INFO[f] : null;
      const zh = srv ? srv.label : (loc ? loc.zh : '');
      return `<option value="${esc(f).replace(/"/g, '&quot;')}">${esc(f)}${zh ? ` · ${esc(zh)}` : ''}</option>`;
    }).join('');
    for (const id of ['desk-func-select', 'existing-func-select']) {
      const sel = $(id);
      if (!sel) continue;
      if (sel.innerHTML !== optionMarkup) sel.innerHTML = optionMarkup;
      if (S.func) sel.value = S.func;
    }
    const taskVal = $('task-id')?.value || '1';
    for (const id of ['desk-task-id', 'existing-task-id']) {
      const input = $(id);
      if (input && input.value !== taskVal) input.value = taskVal;
    }
  }

  function applyExecutionFunction(nextFunc, sourceSelect) {
    if (!nextFunc || nextFunc === S.func) return;
    if (S.inputTransition || !guardCsvChanges() || S.xmlDirty || S.runtime?.busy) {
      if (sourceSelect) sourceSelect.value = S.func;
      return;
    }
    S.func = nextFunc;
    document.querySelectorAll?.('#func-radios input[name="func"]')?.forEach(r => { r.checked = r.value === nextFunc; });
    if (typeof showFuncHint === 'function') showFuncHint(nextFunc);
    syncExecutionControls();
    if (S.job?.mode === 'existing') runtimeExecutionSelectionChanged();
    else if (typeof updateNote === 'function') updateNote();
  }

  function applyTaskId(rawValue, persist = true) {
    const main = $('task-id');
    if (main) main.value = rawValue;
    for (const id of ['desk-task-id', 'existing-task-id']) {
      const input = $(id);
      if (input && input.value !== rawValue) input.value = rawValue;
    }
    if (S.job?.mode === 'existing') runtimeExecutionSelectionChanged({ persist });
    else if (typeof taskIdentityChanged === 'function') taskIdentityChanged();
  }

  function renderQuickLists() {
    if (typeof document?.createElement !== 'function') return;
    const xmlList = $('desk-xml-quicklist');
    if (xmlList) {
      const configs = S.runtimeCatalog?.configs || [];
      if (!configs.length) {
        xmlList.innerHTML = '<span class="field-help">当前构建暂无已有运行 XML</span>';
      } else {
        xmlList.innerHTML = '';
        for (const item of configs) {
          const btn = document.createElement('button');
          btn.type = 'button';
          const selected = S.job?.mode === 'existing' && S.job?.schema === item.schema;
          btn.className = 'quick-item' + (selected ? ' is-selected' : '');
          btn.disabled = item.loadable === false || !!S.runtime?.busy || !!S.inputTransition;
          btn.title = item.reason || item.file || item.schema;
          const name = document.createElement('span');
          name.textContent = item.schema;
          const tag = document.createElement('small');
          tag.textContent = item.loadable === false ? '不可用' : (item.runtime_name || item.name || '');
          btn.append(name, tag);
          btn.onclick = async () => {
            if (S.job?.mode === 'existing' && S.job?.schema === item.schema) return;
            if ($('runtime-config-select')) $('runtime-config-select').value = item.schema;
            if (typeof showRuntimeConfigDetails === 'function') showRuntimeConfigDetails();
            await activateRuntimeConfig(item.schema);
            if (S.confirmedAssembly && S.existingPreview && S.job?.schema !== item.schema) {
              if (S.runtimeConfigMode !== 'existing') {
                S.runtimeConfigMode = 'existing';
                if (typeof renderRuntimeConfigMode === 'function') renderRuntimeConfigMode();
              }
              selectStage('assembly', true);
            }
          };
          xmlList.append(btn);
        }
      }
    }

    const histList = $('desk-history-quicklist');
    if (histList) {
      const runs = S.historyState?.runs?.slice(0, 5) || [];
      if (!runs.length) {
        histList.innerHTML = '<span class="field-help">暂无运行记录</span>';
      } else {
        histList.innerHTML = '';
        for (const run of runs) {
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.className = 'quick-item' + (String(run.sid) === String(S.resultSid) ? ' is-selected' : '');
          const name = document.createElement('span');
          name.textContent = run.context?.task_name || run.label || `会话 ${run.sid}`;
          const meta = document.createElement('small');
          const verdicts = typeof VERDICTS !== 'undefined' ? VERDICTS : {};
          meta.textContent = verdicts[run.result?.verdict] || (run.status === 'running' ? '运行中' : `#${run.sid}`);
          btn.append(name, meta);
          btn.onclick = () => {
            selectStage('results', true);
            selectHistoryRun(run.sid);
          };
          histList.append(btn);
        }
      }
    }
  }

  function renderDeskOutcome() {
    const slot = $('desk-outcome-slot');
    if (!slot) return;
    if (!lastOutcome) {
      slot.innerHTML = '';
      return;
    }
    const { verdict, exit, text } = lastOutcome;
    const badgeClass = typeof verdictClass === 'function' ? verdictClass(verdict) : 'unknown';
    const label = (typeof VERDICTS !== 'undefined' ? VERDICTS[verdict] : '') || '已结束';
    slot.innerHTML = `<div class="validation-report"><span class="badge ${badgeClass}">${esc(label)}</span>${exit != null ? ` 退出码 ${esc(exit)}` : ''}\n${esc(text || '')}</div>`;
  }

  function setLastOutcome(report) {
    if (!report) { lastOutcome = null; renderDeskOutcome(); return; }
    const process = report.process || {}, artifacts = report.artifacts || {}, business = report.business || {};
    const exit = process.exit ?? process.exit_code ?? report.exit;
    const labels = { valid: '通过', invalid: '不完整', failed: '失败', unconfirmed: '未确认', usable: '可用', unusable: '不可用', partial: '部分成功', no_update: '无更新' };
    lastOutcome = {
      verdict: report.verdict,
      exit,
      text: `产物：${labels[artifacts.status] || artifacts.status || '未确认'} · 业务：${labels[business.status] || business.status || '未确认'}`
    };
    renderDeskOutcome();
  }

  function clearLogs() {
    if (!initialized) return;
    logs.clear(); channel = 'run';
    if ($('log-channel')) $('log-channel').value = channel;
    if ($('log-keyword')) $('log-keyword').value = '';
    if ($('log-filter')) $('log-filter').value = 'all';
    setLastOutcome(null);
    renderLog();
  }

  function update() {
    if (!initialized) return;
    if (project !== S.project) {
      project = S.project; clearLogs();
      stagePreference = '';
      try { stagePreference = sessionStorage.getItem(key()) || ''; } catch {}
    }
    const job = S.job, build = S.buildWorkflow || {};
    const autoStage = !S.project || !build.built ? 'setup' : (job?.schema ? 'workspace' : 'assembly');
    selectStage(STAGES.includes(stagePreference) ? stagePreference : autoStage);

    const projectName = (S.project || '').replace(/[\\/]+$/, '').split(/[\\/]/).pop() || '待选择';
    if ($('context-project')) $('context-project').textContent = projectName;
    if ($('context-preset')) $('context-preset').textContent = S.projectConfig?.PRESET || '待选择';
    const buildNode = $('context-build');
    if (buildNode) {
      buildNode.textContent = ({ ready: '已就绪', stale: '需要重编', missing: '缺少程序', unknown: '待确认' })[build.build_state] || '待确认';
      buildNode.title = [build.exe_path || build.executable, build.reason].filter(Boolean).join(' · ');
    }
    const buildRunBtn = $('btn-build-run');
    if (buildRunBtn?.classList) {
      buildRunBtn.classList.toggle('is-highlighted', build.build_state === 'stale' && !buildRunBtn.disabled);
    }
    if ($('context-task')) $('context-task').textContent = job ? `${job.func} #${job.taskId}` : '未加载';
    if ($('desk-current-task')) {
      const fullTask = job
        ? `${job.name || job.func} · ${job.schema}${job.outDir ? `\n输出：${job.outDir}` : ''}`
        : '尚未加载任务，请在「任务与装配」中选择或新建。';
      $('desk-current-task').textContent = job
        ? `${job.name || job.func} · ${job.schema}${job.outDir ? `\n输出：${compactPath(job.outDir, 38)}` : ''}`
        : fullTask;
      $('desk-current-task').title = fullTask;
    }
    if ($('context-session')) {
      $('context-session').textContent = S.runtime?.busy
        ? `${S.runtime.external ? '其他实例' : '执行中'}${S.runtime.sid ? ' #' + S.runtime.sid : ''}`
        : '空闲';
    }
    $('badge-xml-dirty')?.classList?.toggle('hidden', !S.xmlDirty);
    $('badge-csv-dirty')?.classList?.toggle('hidden', !S.csvDirty);
    renderEditorFilePill();
    syncExecutionControls();
    renderQuickLists();
  }

  function init() {
    if (initialized || !$('panel-workspace')?.nodeType) return;
    initialized = true;
    document.querySelectorAll?.('[data-jump-stage]')?.forEach(btn => {
      btn.onmousedown = e => { if (document.activeElement?.closest?.('#params-area,#csv-wrap')) e.preventDefault(); };
      btn.onclick = () => selectStage(btn.dataset.jumpStage, true);
    });
    document.querySelectorAll?.('[data-editor-tab]')?.forEach(btn => {
      btn.onmousedown = e => { if (document.activeElement?.closest?.('#params-area,#csv-wrap')) e.preventDefault(); };
      btn.onclick = () => selectEditorTab(btn.dataset.editorTab);
    });
    document.querySelectorAll?.('.mode-tab[data-config-mode]')?.forEach(btn => {
      btn.onclick = () => { if (typeof setRuntimeConfigMode === 'function') setRuntimeConfigMode(btn.dataset.configMode); };
    });
    for (const id of ['desk-func-select', 'existing-func-select']) {
      const sel = $(id);
      if (sel) sel.onchange = () => applyExecutionFunction(sel.value, sel);
    }
    for (const id of ['desk-task-id', 'existing-task-id']) {
      const input = $(id);
      if (input) {
        input.oninput = () => applyTaskId(input.value, false);
        input.onchange = () => applyTaskId(input.value, true);
      }
    }
    $('btn-project-add-close')?.addEventListener('click', () => {
      $('project-add-form')?.classList?.add('hidden');
      $('btn-project-add')?.setAttribute('aria-expanded', 'false');
    });
    $('btn-machine-close')?.addEventListener('click', () => {
      $('machine-config-form')?.classList?.add('hidden');
      $('btn-machine-config')?.setAttribute('aria-expanded', 'false');
    });
    const opPanel = $('operation-panel');
    const setTerminalHeight = (px, persist = true) => {
      const maxH = Math.max(220, Math.floor((globalThis.innerHeight || 900) * 0.72));
      const clamped = Math.max(150, Math.min(maxH, Math.round(Number(px) || 300)));
      if (opPanel?.style) opPanel.style.setProperty('--op-height', `${clamped}px`);
      document.querySelectorAll?.('.op-size-btn[data-op-height]')?.forEach(btn => {
        btn.classList?.toggle?.('is-active', Math.abs(Number(btn.dataset.opHeight) - clamped) <= 24);
      });
      if (persist) { try { localStorage.setItem('lishuttle.terminalHeight', String(clamped)); } catch {} }
    };
    try {
      const savedHeight = localStorage.getItem('lishuttle.terminalHeight');
      if (savedHeight) setTerminalHeight(savedHeight, false);
      else setTerminalHeight(300, false);
    } catch { setTerminalHeight(300, false); }
    document.querySelectorAll?.('.op-size-btn[data-op-height]')?.forEach(btn => {
      btn.onclick = e => {
        e.preventDefault();
        e.stopPropagation();
        if (opPanel && !opPanel.open) opPanel.open = true;
        setTerminalHeight(btn.dataset.opHeight, true);
      };
    });
    const resizer = $('operation-resizer');
    if (resizer) {
      resizer.addEventListener?.('pointerdown', startEvent => {
        if (!opPanel?.open) return;
        startEvent.preventDefault();
        const body = opPanel.querySelector?.('.operation-body');
        const startHeight = body ? body.getBoundingClientRect().height : 300;
        const startY = startEvent.clientY;
        const onMove = moveEvent => setTerminalHeight(startHeight + (startY - moveEvent.clientY), false);
        const onUp = upEvent => {
          globalThis.removeEventListener?.('pointermove', onMove);
          globalThis.removeEventListener?.('pointerup', onUp);
          setTerminalHeight(startHeight + (startY - upEvent.clientY), true);
        };
        globalThis.addEventListener?.('pointermove', onMove);
        globalThis.addEventListener?.('pointerup', onUp);
      });
    }
    if (opPanel) {
      opPanel.addEventListener('toggle', () => {
        $('btn-show-operation')?.classList?.toggle('is-open', !!opPanel.open);
      });
    }
    if ($('log-wrap')) {
      $('log-wrap').onchange = () => {
        $('channel-console')?.classList?.toggle('no-wrap', !$('log-wrap').checked);
      };
    }
    if ($('log-channel')) $('log-channel').onchange = () => { channel = $('log-channel').value; renderLog(); };
    if ($('log-filter')) $('log-filter').onchange = renderLog;
    if ($('log-keyword')) $('log-keyword').oninput = renderLog;
    update();
  }

  function focusStage(id) {
    if (!initialized) return false;
    selectStage(id, true);
    return true;
  }

  function receive(sid, type, lines, first, diagnostics, partial) {
    if (!initialized || !type) return;
    let log = logs.get(type);
    const fresh = !log || log.sid !== sid;
    if (fresh) {
      log = { sid, rows: [], partial: '' };
      logs.set(type, log);
      channel = type;
      if ($('log-channel')) $('log-channel').value = type;
    }
    const previous = log.partial;
    if (lines.length || typeof partial === 'string') log.partial = partial || '';
    if (lines.length) {
      if (renderedLog === log && first < renderedThrough) renderedLog = null;
      while (log.rows.length && log.rows[log.rows.length - 1].number > first) log.rows.pop();
      const levels = new Map((diagnostics || []).map(d => [d.log_line, d.severity]));
      lines.forEach((text, i) => log.rows.push({
        text, number: first + i + 1,
        level: levels.get(first + i + 1) ||
          (/\b(error|fatal)\b|错误/i.test(text) ? 'error' : /\bwarn(?:ing)?\b|警告/i.test(text) ? 'warning' : '')
      }));
      if (log.rows.length > 2000) log.rows.splice(0, log.rows.length - 2000);
    }
    if (logFrame === null && (fresh || (channel === type && (lines.length || log.partial !== previous)))) {
      logFrame = requestAnimationFrame(() => {
        logFrame = null;
        renderLog(false);
      });
    }
  }

  function renderLog(reset = true) {
    if (!initialized) return;
    const pre = $('channel-console');
    if (!pre) return;
    const log = logs.get(channel), filter = $('log-filter')?.value || 'all', term = $('log-keyword')?.value || '';
    const rows = log?.rows || [];
    const atEnd = pre.scrollHeight - pre.scrollTop - pre.clientHeight < 8;
    if (reset || log !== renderedLog) {
      liveText = document.createTextNode('');
      pre.replaceChildren(liveText);
      renderedLog = log;
      renderedThrough = 0;
    }
    while (pre.firstElementChild && Number(pre.firstElementChild.dataset.logLine) < rows[0]?.number) {
      const oldest = pre.firstElementChild;
      oldest.nextSibling?.remove();
      oldest.remove();
    }
    const fragment = document.createDocumentFragment();
    for (const row of rows) {
      if (row.number <= renderedThrough) continue;
      if (filter !== 'all' && row.level !== filter) continue;
      const line = document.createElement('span');
      line.id = `desk-line-${log.sid}-${row.number}`;
      line.tabIndex = -1;
      line.dataset.logLine = row.number;
      line.className = row.level === 'error' ? 'err' : row.level === 'warning' ? 'warn' : '';
      const parts = term ? row.text.split(term) : [row.text];
      parts.forEach((part, i) => {
        if (i) { const mark = document.createElement('mark'); mark.textContent = term; line.append(mark); }
        line.append(part);
      });
      fragment.append(line, '\n');
    }
    liveText.before(fragment);
    const partial = log?.partial || '';
    liveText.data = filter === 'all' && (!term || partial.includes(term)) ? partial : '';
    renderedThrough = rows.at(-1)?.number || 0;
    if (atEnd) pre.scrollTop = pre.scrollHeight;
    if ($('log-window-note')) {
      $('log-window-note').textContent = log
        ? `会话 ${log.sid} · 显示最近 ${log.rows.length} 行，导出包含完整日志`
        : '尚无此通道日志';
    }
    if ($('btn-export-log')) $('btn-export-log').disabled = !log;
  }

  function locate(sid, number) {
    if (!initialized) return false;
    channel = 'build';
    if ($('log-channel')) $('log-channel').value = channel;
    if ($('log-filter')) $('log-filter').value = 'all';
    if ($('operation-panel')) $('operation-panel').open = true;
    renderLog();
    const line = $(`desk-line-${sid}-${number}`);
    if (!line) return false;
    line.scrollIntoView({ block: 'center' });
    line.focus();
    return true;
  }

  return {
    init, update, clearLogs, receive, locate, compactPath,
    selectStage, selectEditorTab, setLastOutcome,
    syncExecutionControls, renderQuickLists,
    currentStage: () => currentStage,
    currentEditorTab: () => editorTab,
    hasStagePreference: () => STAGES.includes(stagePreference),
    isMoving: () => switchingStage,
    focusStage,
    exportSid: () => initialized ? (logs.get(channel)?.sid || 0) : S.sid,
  };
})();
