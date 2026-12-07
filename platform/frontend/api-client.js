/* api-client — plain script; shared application state is composed in app.js. */
"use strict";

async function api(name, body, method) {
  const writing = method !== "GET" && !['build_status','preflight'].includes(name);
  if (writing) S.pendingRequests = (S.pendingRequests || 0) + 1;
  const opt = method === "GET" ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ...(body || {}), _project: S.project, _revision: S.profileRevision,
      _machine_revision: S.machineRevision }),
  };
  try {
    const suffix = method === 'GET' && S.project && name !== 'output' && name !== 'state'
      ? `${body ? '&' : '?'}_project=${encodeURIComponent(S.project)}&_revision=${encodeURIComponent(S.profileRevision || '')}` : '';
    const res = await fetch(`/api/${name}${method === "GET" ? body + suffix : ""}`, opt);
    const result = await res.json();
    if (result.code === 'RUNTIME_BUSY' && result.runtime) applyRuntimeState(result.runtime, true);
    return result;
  } finally {
    if (writing) S.pendingRequests--;
  }
}

const get = (name, qs) => api(name, qs ? `?${qs}` : "", "GET");
const post = (name, body) => api(name, body, "POST");
const commitAssembly = preview_id => post('commit_assembly', {preview_id, request_id:preview_id});
const assemblyCanRetry = result => ['RUNTIME_BUSY','OPERATION_LIMIT'].includes(result.code);
