const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const nodes = new Map();
const element = id => {
  if (!nodes.has(id)) nodes.set(id, {value:'', textContent:'', innerHTML:'', style:{},
    disabled:false, classList:{add(){}, remove(){}}});
  return nodes.get(id);
};
let download, blob, requested;
const context = vm.createContext({
  document:{getElementById:element, body:{appendChild(){}}, createElement(){
    return {click(){download = this.download;}, remove(){}};
  }},
  Blob, URL:{createObjectURL(value){blob=value;return 'blob:log';}, revokeObjectURL(){}},
  setTimeout(){}, setInterval(){return 1;}, clearInterval(){},
});
vm.runInContext(require('./frontend_source.cjs')().replace(/init\(\);\s*$/, ''), context);
const run = code => vm.runInContext(code, context);

(async () => {
  assert.equal(run('typeof exportRunLog'), 'function', '运行页应提供日志导出');
  run('S.project = "D:/engine"; S.projectEpoch = 1;');
  context.fetch = async () => {throw new Error('不应请求无会话日志');};
  await run('exportRunLog()');
  assert.equal(download, undefined);

  run('attachConsole(12, "运行 cali：")');
  assert.equal(element('btn-export-log').disabled, false);
  element('run-console').textContent = '仅显示部分日志';
  context.fetch = async url => {
    requested = url;
    return {json:async()=>({label:'-f cali -t 1 -c task.xml', status:'running', exit:null,
      total:3, lines:['中文日志', '<ERROR> missing input', '末行']})};
  };
  await run('exportRunLog()');
  assert.equal(requested, '/api/output?sid=12&since=0');
  assert.match(download, /^run-log-.*-session-12\.log$/);
  const bytes = Buffer.from(await blob.arrayBuffer());
  assert.deepEqual([...bytes.subarray(0, 3)], [239, 187, 191]);
  const text = bytes.toString('utf8');
  assert.ok(text.includes('-f cali -t 1 -c task.xml'));
  assert.ok(text.includes('中文日志\r\n<ERROR> missing input\r\n末行'));
  assert.ok(text.includes('运行中'));
  assert.equal(element('run-console').textContent, '仅显示部分日志');
  assert.equal(element('btn-export-log').disabled, false);

  context.fetch = async () => ({json:async()=>({label:'build', status:'done', exit:2,
    total:1, lines:['build failed']})});
  await run('exportRunLog()');
  assert.ok((await blob.text()).includes('退出码：2'));

  download = undefined;
  context.fetch = async () => ({json:async()=>({error:'会话不存在'})});
  await run('exportRunLog()');
  assert.equal(download, undefined);
  assert.ok(element('hint').textContent.includes('会话不存在'));

  context.fetch = async () => ({json:async()=>{
    run('S.projectEpoch++; S.sid = 0;');
    return {label:'old', status:'done', exit:0, total:1, lines:['old project']};
  }});
  await run('exportRunLog()');
  assert.equal(download, undefined);
  assert.equal(element('btn-export-log').disabled, true);
  console.log('PASS: exports full session snapshot as UTF-8 log; handles active/completed runs, errors and stale project responses');
})().catch(error => {console.error(error); process.exitCode=1;});

const test = require('node:test');
function streamingPage() {
  const sources=[], calls=[], timers=new Map(), elements=new Map(); let sequence=0;
  function $(id) {
    if (!elements.has(id)) elements.set(id,{textContent:'',html:'',dataset:{},classList:{add(){},remove(){}},querySelectorAll(){return []},
      insertAdjacentHTML(_,html){this.html+=html;}});
    return elements.get(id);
  }
  class Source {
    constructor(url){this.url=url;this.listeners={};this.readyState=1;sources.push(this);}
    addEventListener(name,listener){this.listeners[name]=listener;}
    close(){this.closed=true;this.readyState=2;}
    emit(name,data,id=''){return this.listeners[name]({type:name,data:JSON.stringify(data),lastEventId:id});}
  }
  const state={project:'example',projectEpoch:1,projectDraft:{},runtime:{busy:false}};
  const c=vm.createContext({S:state,$,EventSource:Source,esc:s=>s,showOperation(){},toast(){},refreshWorkflow(){},
    setInterval(fn){timers.set(++sequence,fn);return sequence},clearInterval(id){timers.delete(id)},
    get:async(name,query)=>{calls.push([name,query]);return {lines:['补读'],next_since:3,status:'running'}},
    setTimeout,clearTimeout,VERDICTS:{},runtimeDisabled:new Map(),
    document:{querySelectorAll(){return []},createElement(){return {textContent:'',remove(){}}}},
    refreshSchemaApplyState(){},refreshCleanupState(){}});
  $('run-console').append = node => { $('run-console').tail=node; };
  vm.runInContext(fs.readFileSync('platform/frontend/runtime-session.js','utf8'),c);
  c.showOutcome=()=>{}; c.refreshRuntimeState=async()=>{};
  return {c,state,$,sources,timers,calls};
}
test('推送按游标追加，重复批次只显示一次，结束后关闭连接',async()=>{
  const f=streamingPage(); f.c.attachConsole(7,'运行'); const s=f.sources[0]; assert.equal(f.timers.size,0);
  const batch={sid:7,since:0,next_since:2,lines:['中文','']}; await s.emit('run_log',batch,'2'); await s.emit('run_log',batch,'2');
  await s.emit('state_change',{sid:7,status:'done',total:2,next_since:2,result:{verdict:'success'},exit:0});
  assert.equal(f.$('run-console').html,'中文\n\n'); assert.equal(f.state.since,2); assert.equal(s.closed,true); assert.equal(f.state.pollTimer,null);
});
test('未换行输出立即更新，换行后只保留一条完整日志',async()=>{
  const f=streamingPage(); f.c.attachConsole(7,'运行'); const s=f.sources[0], con=f.$('run-console');
  await s.emit('log_tail',{sid:7,since:0,partial:'进度',logChannel:'run'});
  assert.equal(con.tail.textContent,'进度'); assert.equal(f.state.since,0);
  await s.emit('log_tail',{sid:7,since:0,partial:'进度 100%',logChannel:'run'});
  assert.equal(con.tail.textContent,'进度 100%');
  await s.emit('run_log',{sid:7,since:0,next_since:1,lines:['进度 100%']},'1');
  assert.equal(con.html,'进度 100%\n'); assert.equal(con.tail.textContent,''); assert.equal(f.state.since,1);
});
test('连续断线后轮询从已显示的游标继续',async()=>{
  const f=streamingPage(); f.c.attachConsole(7,'运行'); const s=f.sources[0];
  await s.emit('build_log',{sid:7,since:0,next_since:2,lines:['第一行','第二行']},'2');
  s.readyState=0; s.onerror(); s.onerror(); s.onerror(); assert.equal(s.closed,true);
  assert.equal(f.timers.size,1); await [...f.timers.values()][0]();
  assert.match(f.calls[0][1],/since=2/); assert.equal(f.$('run-console').html,'第一行\n第二行\n补读\n');
});
test('刷新根据活动会话从头重放，切换会话后丢弃旧事件',async()=>{
  const f=streamingPage(); f.c.applyRuntimeState({busy:true,phase:'running',sid:7},true);
  const old=f.sources[0]; assert.match(old.url,/sid=7&since=0/); f.c.attachConsole(8,'仿真');
  await old.emit('run_log',{sid:7,since:0,next_since:1,lines:['旧日志']},'1'); assert.equal(old.closed,true); assert.equal(f.state.since,0);
  assert.match(f.sources[1].url,/sid=8&since=0/);
});
test('终止事件游标超前时先补读日志',async()=>{
  const f=streamingPage(); f.c.attachConsole(7,'运行'); const s=f.sources[0];
  await s.emit('state_change',{sid:7,status:'done',next_since:2,total:2});
  assert.equal(s.closed,true); assert.equal(f.timers.size,1); assert.equal(f.state.since,0);
});
test('在编译与仿真交接时刷新，读完编译日志再进入运行会话',async()=>{
  const f=streamingPage(); f.c.get=async(name)=>{assert.equal(name,'build_and_run_status');return {ok:true,run_sid:8}};
  f.c.applyRuntimeState({busy:true,phase:'checking',sid:7,operation_id:'op',build_sid:7,run_sid:null},true);
  assert.equal(f.state.buildRun,'op'); const old=f.sources[0];
  f.c.applyRuntimeState({busy:true,sid:8,phase:'running',operation_id:'op',build_sid:7,run_sid:8},true); assert.equal(f.sources.length,1);
  await old.emit('state_change',{sid:7,next_since:0,status:'done',exit:0,context:{operation:'build',operation_id:'op'},result:{verdict:'success'}});
  assert.equal(f.sources.length,2); assert.match(f.sources[1].url,/sid=8&since=0/); assert.equal(f.state.buildRun,null);
});
