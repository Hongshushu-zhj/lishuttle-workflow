const test=require('node:test'),assert=require('node:assert/strict'),vm=require('node:vm'),fs=require('node:fs');
function fixture(){const els={};const el=id=>els[id]??=( {value:id==='csv-path'?'a.csv':'',textContent:'',innerHTML:'',classList:{add(){},remove(){}},focus(){this.focused=true},querySelector(){return this.table},querySelectorAll(){return []}});let gets=[],posts=[],changes=[];const c=vm.createContext({S:{job:{schema:'a.xml'},runtime:{busy:false},paramsData:{values:{Radius:'4'},thirdpart_defaults:{Radius:{available:true,value:'7',source:'sample.xml'}}}},$:el,get:(...x)=>new Promise(resolve=>gets.push({x,resolve})),post:(...x)=>new Promise(resolve=>posts.push({x,resolve})),confirm:()=>true,toast(){},focusStage(){},refreshWorkflow(){},workflowContentChanged:x=>changes.push(x),esc:String});vm.runInContext(fs.readFileSync('platform/frontend/editors.js','utf8'),c);return {c,el,gets,posts,changes,run:s=>vm.runInContext(s,c)}}
test('dirty CSV blocks load and navigation until explicit discard',async()=>{const f=fixture();f.run('markCsvDirty()');assert.equal(f.run('guardCsvChanges()'),false);await f.run('loadCsv()');assert.equal(f.gets.length,0);const p=f.run('discardCsvChanges()');assert.equal(f.gets.length,1);f.gets[0].resolve({path:'a.csv',header_zh:[],header_en:[],rows:[]});await p;assert.equal(f.c.S.csvDirty,false)});
test('stale load cannot replace a newer file',async()=>{const f=fixture();const a=f.run('loadCsv()');f.el('csv-path').value='b.csv';const b=f.run('loadCsv()');f.gets[1].resolve({path:'b.csv',header_zh:[],header_en:[],rows:[]});await b;f.gets[0].resolve({path:'a.csv',header_zh:[],header_en:[],rows:[]});await a;assert.equal(f.run('csvData.path'),'b.csv')});
function csv(f){f.run("csvData={path:'a.csv',rows:[['original']]};recordCsvEdit(0,0,'draft')")}
test('failed save keeps draft and successful save stales preflight only',async()=>{const f=fixture();csv(f);let p=f.run('saveCsv()');f.posts[0].resolve({ok:false,error:'no'});await p;assert.equal(f.c.S.csvDirty,true);p=f.run('saveCsv()');f.posts[1].resolve({ok:true});await p;assert.equal(f.c.S.csvDirty,false);assert.equal(f.changes.length,1);assert.equal(f.c.S.job.schema,'a.xml')});
test('save response cannot clear newer edits or replace another file',async()=>{const f=fixture();csv(f);const p=f.run('saveCsv()');f.run("recordCsvEdit(0,0,'original')");f.posts[0].resolve({ok:true});await p;assert.equal(f.c.S.csvDirty,true);assert.equal(f.changes.length,1);const q=f.run('saveCsv()');f.el('csv-path').value='b.csv';f.posts[1].resolve({ok:true});await q;assert.equal(f.c.S.csvDirty,true)});
test('parameter failure preserves draft and success keeps other drafts',async()=>{const f=fixture(),a=f.el('a'),b=f.el('b');a.dataset={tag:'Radius'};b.dataset={tag:'Height'};a.value='4';b.value='8';f.c.a=a;f.c.b=b;f.run('markParamDirty(b)');let p=f.run('saveParameter(a,S.job)');assert.equal(f.c.S.xmlDirty,true);f.posts[0].resolve({ok:false,error:'failed'});await p;assert.equal(f.c.S.xmlDirty,true);p=f.run('saveParameter(a,S.job)');f.posts[1].resolve({ok:true});await p;assert.equal(f.c.S.xmlDirty,true);assert.equal(f.changes.length,1);assert.equal(f.c.S.job.schema,'a.xml');assert.equal(b.value,'8')});
test('parameter CSV save blocks while table has unsaved edits',async()=>{const f=fixture(),a=f.el('a');a.dataset={tag:'Radius'};a.value='4';f.c.a=a;f.c.S.paramsData={param_sources:{Radius:{kind:'engineering_csv'}}};f.run('markCsvDirty()');await f.run('saveParameter(a,S.job)');assert.equal(f.posts.length,0);assert.equal(f.c.S.xmlDirty,true)});
test('older load of same path cannot overwrite latest request',async()=>{const f=fixture();const a=f.run('loadCsv()'),b=f.run('loadCsv()');f.gets[1].resolve({path:'a.csv',header_zh:[],header_en:[],rows:[['new']]});await b;f.gets[0].resolve({path:'a.csv',header_zh:[],header_en:[],rows:[['old']]});await a;assert.equal(f.run('csvData.rows[0][0]'),'new')});
test('load button click event never means explicit discard',async()=>{const f=fixture();f.run('markCsvDirty()');const p=f.run('loadCsv({type:"click"})');assert.equal(f.gets.length,0);await p});
function param(f){const a=f.el('a');a.dataset={tag:'Radius'};a.value='4';f.c.a=a;return a}
const emptyParams={groups:[],values:{},function:'pred'};
test('dirty feedback opens CSV details and exposes discard',()=>{const f=fixture();f.el('btn-csv-discard').hidden=true;f.run('markCsvDirty();guardCsvChanges()');assert.equal(f.el('csv-editor').open,true);assert.match(f.el('csv-dirty-status').textContent,/未保存/);assert.equal(f.el('btn-csv-discard').hidden,false)});
test('explicit save retries failed parameter value and pending counter resets',async()=>{const f=fixture();param(f);let p=f.run('saveParameter(a,S.job)');assert.equal(f.c.S.parameterWrites,1);f.posts[0].resolve({ok:false});await p;assert.equal(f.c.S.parameterWrites,0);p=f.run('savePendingParameters()');assert.equal(f.posts[1].x[1].value,'4');f.posts[1].resolve({ok:true});await p;assert.equal(f.c.S.xmlDirty,false)});
test('filter leaves dirty inputs in place and restores control value',()=>{const f=fixture();f.c.FUNC_INFO={};f.run('renderParams('+JSON.stringify(emptyParams)+')');param(f);f.run('markParamDirty(a)');f.el('params-area').innerHTML='draft input';f.el('params-search').value='new';f.el('params-search').oninput();assert.equal(f.el('params-area').innerHTML,'draft input');assert.equal(f.el('params-search').value,'')});
test('discard retains failed draft then reloads actual server state',async()=>{const f=fixture();f.c.FUNC_INFO={};param(f);f.run('markParamDirty(a)');let p=f.run('discardParameterChanges()');f.gets[0].resolve({error:'no'});await p;assert.equal(f.c.S.xmlDirty,true);p=f.run('discardParameterChanges()');f.gets[1].resolve(emptyParams);await p;assert.equal(f.c.S.xmlDirty,false);assert.equal(f.run('parameterDrafts.size'),0)});
test('default holds pending state and preserves draft created while response pending',async()=>{const f=fixture();const button=f.el('default');button.dataset={defaultTag:'Radius'};f.c.button=button;param(f);const p=f.run('restoreParameterDefault(button,S.job)');assert.equal(f.c.S.parameterWrites,1);f.run('markParamDirty(a)');f.posts[0].resolve({ok:true});await p;assert.equal(f.c.S.parameterWrites,0);assert.equal(f.c.S.xmlDirty,true);assert.equal(f.gets.length,0);assert.equal(f.changes.length,1)});
test('discard response cannot erase edit entered while reload is pending',async()=>{const f=fixture();param(f);f.run('markParamDirty(a)');const p=f.run('discardParameterChanges()');f.c.a.value='new draft';f.run('markParamDirty(a)');f.gets[0].resolve(emptyParams);await p;assert.equal(f.c.S.xmlDirty,true);assert.equal(f.c.a.value,'new draft')});
test('runtime busy stays protected when default request completes',async()=>{const f=fixture();const b=f.el('default');b.dataset={defaultTag:'Radius'};f.c.b=b;const p=f.run('restoreParameterDefault(b,S.job)');f.c.S.runtime.busy=true;f.posts[0].resolve({ok:false,error:'busy'});await p;assert.equal(b.disabled,true);assert.equal(f.c.S.parameterWrites,0)});


test('a draft immediately withdraws the saved check',()=>{
  const W=require('../platform/frontend/workflow-state.js');
  const state=W.markPreflight(W.markAssembled(W.create({}),{}),{ok:true});
  for (const pending of [{xmlDirty:true},{csvDirty:true}]) {
    assert.equal(W.getStatus(state,{pending}).preflightCurrent,false);
  }
});

test('cancelling the ThirdPart preview keeps the current value',async()=>{
  const f=fixture(); let preview=''; f.c.confirm=text=>{preview=text;return false};
  f.c.button={dataset:{defaultTag:'Radius'}};
  const saving=f.run('restoreParameterDefault(button,S.job)');
  assert.match(preview,/4/); assert.match(preview,/7/); assert.match(preview,/sample.xml/);
  assert.equal(f.posts.length,0); await saving;
});


test('saved checks debounce edits and accept only the newest task and version',async()=>{
  let now=0, timerId=0;
  const timers=new Map(), requests=[], shown=[];
  const S={project:'A',projectEpoch:1,job:{schema:'a.xml',func:'pred',taskId:'1'},runtime:{}};
  const state={revision:0,contentRevision:0};
  const c=vm.createContext({S, syncWorkflow:()=>state,taskIdentityDirty:()=>false,
    refreshWorkflow(){},markWorkflowPreflight:r=>shown.push(r.version),
    setTimeout(fn,ms){timers.set(++timerId,{fn,at:now+ms});return timerId},clearTimeout:id=>timers.delete(id),
    fetch:()=>new Promise(resolve=>requests.push(version=>resolve({json:async()=>({ok:true,version})}))) });
  for (const file of ['api-client','runtime-session']) vm.runInContext(fs.readFileSync(`platform/frontend/${file}.js`,'utf8'),c);
  c.showPreflight=()=>{};
  function save(){state.contentRevision++;c.scheduleSavedPreflight()}
  function advance(ms){now+=ms;for(const [id,timer] of timers)if(timer.at<=now){timers.delete(id);timer.fn()}}
  const settle=()=>new Promise(resolve=>setImmediate(resolve));
  save();advance(400);assert.equal(requests.length,1);assert.ok(!S.pendingRequests);
  save();advance(200);save();advance(399);assert.equal(requests.length,1);
  advance(1);assert.equal(requests.length,1);requests[0](1);await settle();
  assert.deepEqual(shown,[]);assert.equal(requests.length,2);
  S.project='B';S.projectEpoch++;S.job={...S.job,schema:'b.xml'};
  save();advance(400);requests[2](4);await settle();requests[1](3);await settle();
  assert.deepEqual(shown,[4]);
  save();advance(400);S.xmlDirty=true;requests[3](5);await settle();assert.deepEqual(shown,[4]);
});
