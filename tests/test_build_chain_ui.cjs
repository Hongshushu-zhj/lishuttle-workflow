const test=require('node:test'), assert=require('node:assert/strict'), vm=require('node:vm'), fs=require('node:fs');
function fixture(){
  const calls=[], attached=[], notices=[], nodes=new Map();
  const $=id=>{if(!nodes.has(id))nodes.set(id,{textContent:'',children:[],append(...kids){this.children.push(...kids)},scrollIntoView(){this.scrolled=true},focus(){this.focused=true}});return nodes.get(id)};
  const S={project:'D:/engine',projectEpoch:1,profileRevision:'2',job:{schema:'job.xml',func:'pred',taskId:'1'},projectConfig:{PRESET:'local'},projectDraft:{PRESET:'local'}};
  const c=vm.createContext({S,$,toast:m=>notices.push(m),crypto:{randomUUID:()=> 'request-1'},guardCsvChanges:()=>true,taskIdentityDirty:()=>false,
    refreshWorkflow(){}, document:{createElement(){return {}}}, navigator:{clipboard:{writeText:async t=>calls.push(t)}},setTimeout,clearTimeout,
    post:async(n,b)=>{calls.push([n,b]);return {ok:true,phase:'building',operation_id:'op',build_sid:1}},get:async()=>({ok:true,phase:'done',build_sid:1,run_sid:2})});
  vm.runInContext(fs.readFileSync('platform/frontend/runtime-session.js','utf8'),c); c.attachConsole=(sid,title,done)=>attached.push({sid,done}); return {S,c,calls,attached,notices,$};
}
test('编译并运行仅提交一次，编译结束后通过只读查询切换会话',async()=>{
  const f=fixture(); await f.c.doBuildAndRun(); assert.equal(f.attached[0].sid,1); await f.attached[0].done();
  assert.deepEqual(f.attached.map(x=>x.sid),[1,2]); assert.equal(f.calls.length,1); assert.equal(f.calls[0][1].saved,true);
});
test('未保存的 XML、工参和预设不能提交组合操作',async()=>{
  for(const key of ['xmlDirty','csvDirty','preset']){const f=fixture(); if(key==='preset')f.S.projectDraft.PRESET='other';else f.S[key]=true;
    await f.c.doBuildAndRun(); assert.equal(f.calls.length,0);}
});
test('诊断能定位原始日志并复制文件位置',async()=>{
  const f=fixture(), d={file:'C:/a.cpp',line:5,column:3,log_line:8,severity:'error',message:'<text>'};
  f.c.addCompilerDiagnostic(14,d); const [jump,copy]=f.$('compiler-diagnostics').children; jump.onclick(); await copy.onclick();
  assert.equal(f.$('build-log-14-8').scrolled,true); assert.equal(f.calls[0],'C:/a.cpp:5:3'); assert.match(jump.textContent,/<text>/);
});

test('提交响应丢失时重试使用原请求编号',async()=>{
  const f=fixture(); let sequence=0; f.c.crypto.randomUUID=()=>String(++sequence);
  f.c.post=async(n,b)=>{f.calls.push(b.request_id); if(f.calls.length===1)throw Error('网络中断'); return {ok:true,operation_id:'op',build_sid:1}};
  await f.c.doBuildAndRun(); await f.c.doBuildAndRun(); assert.deepEqual(f.calls,['1','1']);
});
test('检查失败保留字段说明，不切换到仿真会话',async()=>{
  const f=fixture(),issues=[{field:'EngineeringFilePath',message:'工参文件不存在'}]; let shown;
  f.c.get=async()=>({ok:true,phase:'failed',error:'未通过',diagnostics:issues}); f.c.showPreflight=r=>{shown=r.issues};
  await f.c.doBuildAndRun(); await f.attached[0].done(); assert.deepEqual(shown,issues); assert.equal(f.attached.length,1);
});