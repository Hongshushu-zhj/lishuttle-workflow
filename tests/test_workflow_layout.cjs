const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const html = fs.readFileSync(path.join(__dirname, '../platform/frontend/index.html'), 'utf8');

// Structural HTML walk: unique IDs, unified 4-stage pipeline panels, and coherent action placement.
const nodes = [], stack = [];
for (const match of html.matchAll(/<\/?([a-z][\w-]*)\b([^>]*)>/gi)) {
  const [tag, name, attrs] = match;
  if (tag.startsWith('</')) { while (stack.length && stack.pop().name !== name) {} continue; }
  const id = attrs.match(/\bid="([^"]+)"/)?.[1];
  const node = { name, id, attrs, parents: stack.slice() }; nodes.push(node);
  if (!/^(?:area|base|br|col|embed|hr|img|input|link|meta|param|source|track|wbr)$/.test(name)) stack.push(node);
}
const ids = nodes.filter(n => n.id).map(n => n.id);
assert.equal(ids.length, new Set(ids).size, 'Every control ID must be unique');

const get = id => { const n = nodes.find(n => n.id === id); assert.ok(n, `Missing ${id}`); return n; };
const inside = (id, parent) => assert.ok(get(id).parents.includes(get(parent)), `${id} belongs in ${parent}`);

const panels = nodes.filter(n => /\bclass="[^"]*\bpipeline-panel\b/.test(n.attrs));
assert.deepEqual(panels.map(n => n.id), ['panel-setup', 'panel-assembly', 'panel-workspace', 'panel-results']);

// Unified workbench has no conflicting wizard/workbench view toggle.
assert.equal(nodes.some(n => n.id === 'view-wizard' || n.id === 'view-workbench'), false, 'Dual-mode toggle removed');

// Global header controls
for (const id of ['project', 'btn-project-add', 'btn-project-config', 'btn-machine-config', 'btn-show-operation', 'runtime-status']) {
  inside(id, 'app-header');
}

// Sticky pipeline navigation and core execution controls
inside('workflow-nav', 'pipeline-bar');
for (const id of ['btn-preflight', 'btn-run', 'btn-build-run', 'btn-stop']) inside(id, 'pipeline-actions');
inside('pipeline-actions', 'pipeline-bar');

// Stage 01: Setup & Build
assert.match(html, /id="build-help"[^>]*>[\s\S]*?增量编译/);
for (const id of ['current-project-path', 'env-note', 'project-config-form', 'build-mode', 'build-preset', 'btn-build', 'btn-doctor', 'btn-use-executable']) {
  inside(id, 'panel-setup');
}

// Stage 02: Task & Assembly
for (const id of ['runtime-config-mode', 'runtime-config-select', 'existing-func-select', 'existing-task-id',
  'city-list', 'task-list', 'map-root', 'gongcan-root', 'job-name', 'task-id', 'func-radios',
  'engineering-path', 'schema-source', 'schema-preview', 'btn-apply-schema', 'assembly-summary', 'schema-apply-status',
  'cleanup-options']) {
  inside(id, 'panel-assembly');
}

// Stage 03: Unified Workbench (Resources + Parameter/CSV Tabs + Preflight)
for (const id of ['desk-resources', 'desk-editor', 'desk-review', 'desk-func-select', 'desk-task-id',
  'desk-xml-quicklist', 'desk-history-quicklist', 'tab-btn-params', 'tab-btn-csv',
  'tab-params', 'params-area', 'csv-editor', 'csv-wrap', 'preflight-report']) {
  inside(id, 'panel-workspace');
}

// Stage 04: Execution Outcomes, Results & History
for (const id of ['tab-run', 'run-outcome', 'tab-results', 'result-files', 'result-card', 'history-resources', 'run-history-list']) {
  inside(id, 'panel-results');
}

// Shared collapsible operation drawer remains outside stage panels
for (const id of ['operation-resizer', 'run-console', 'channel-console', 'log-channel', 'log-filter', 'log-keyword', 'log-wrap', 'btn-export-log', 'diagnostics-drawer', 'compiler-diagnostics']) {
  inside(id, 'operation-panel');
  assert.ok(!get(id).parents.some(n => panels.includes(n)), `${id} remains accessible outside stage panels`);
}

assert.match(get('schema-apply-status').attrs, /role="status"/);
assert.match(html, /<script src="app.js"><\/script>/);
console.log('workflow layout: unified 4-stage pipeline, unique controls, workbench tabs and shared operation drawer passed');
