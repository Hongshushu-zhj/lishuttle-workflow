import json
import os
import subprocess
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'platform/backend'))
import core
from build_chain import BuildChain, diagnostics
from server import Api, Handler, BUILD_CHAIN


class DiagnosticTests(unittest.TestCase):
    def test_msvc_gcc_clang_keep_raw_lines_and_log_positions(self):
        lines = [r'C:\space dir\x.cpp(23,9): error C2039: no member', 'normal output',
                 '../a.cpp:8: warning: unused [-Wunused]', r'D:\src\f.cc:5:3: fatal error: missing',
                 'file.cpp(4): note: see previous declaration']
        with patch.object(core.RUNNER, 'output', return_value={'context':{'operation':'build'}, 'lines':lines}):
            page = Api.output({'sid':['7'], 'since':['500']})
        self.assertEqual(page['lines'], lines)
        ds = page['diagnostics']
        self.assertEqual([d['log_line'] for d in ds], [501,503,504,505])
        self.assertEqual((ds[0]['line'],ds[0]['column'],ds[0]['code']), (23,9,'C2039'))
        self.assertEqual(ds[1]['code'], '-Wunused')
        self.assertIsNone(ds[1]['column'])
        self.assertEqual((ds[2]['file'],ds[2]['severity']), (r'D:\src\f.cc','error'))
        self.assertEqual(ds[3]['severity'], 'note')


class ChainTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name); self.xml = self.root/'job.xml'; self.xml.write_text('<RuntimeSchema/>')
        self.exe = self.root/'engine.exe'; self.exe.touch()
        self.env = dict(PROJECT_DIR=self.root.as_posix(), PROJECT_PROFILE_REVISION='1', PRESET='debug', BUILD_SUBDIR='build')
        self.body = dict(_project=self.root.as_posix(), _revision='1', preset='debug', request_id='123-test', schema='job.xml',
                         func='predindoor', task_id='1', saved=True)
        self.manager = BuildChain(); self.done = threading.Event(); self.checked = threading.Event(); self.resume = threading.Event()
        def mock(obj, name, **kw):
            p = patch.object(obj,name,**kw); value=p.start(); self.addCleanup(p.stop); return value
        mock(core,'load_env',side_effect=lambda:dict(self.env)); mock(core.RUNTIME,'acquire_resources'); mock(core,'schema_path',return_value=str(self.xml))
        mock(core,'ordered_functions',return_value=[dict(name='predindoor')]); self.build=mock(core,'start_toolkit',return_value=(1,'build'))
        self.report=dict(status='done',exit=0,result={'verdict':'success'},cancelled=False,internal_error='')
        mock(core.RUNNER,'wait_result',side_effect=lambda sid: (self.done.wait(3) and self.report) if sid==1 else dict(self.report))
        self.stop=mock(core.RUNNER,'stop',return_value=True)
        self.ready=mock(core.cmake_model,'inspect_build',return_value=dict(build_state='ready',exe_path=str(self.exe)))
        def launch(schema,func,task_id,launch_guard):
            self.checked.set(); self.resume.wait(3)
            with launch_guard({'exe':str(self.exe)}): self.launch_count += 1
            return 2,str(self.exe)
        self.launch_count=0; self.run=mock(core,'start_lishuttle',side_effect=launch)
        self.addCleanup(self.cleanup)

    def cleanup(self):
        self.done.set(); self.resume.set(); self.manager.shutdown()

    def finish(self, first):
        self.done.set(); self.resume.set(); self.manager.wait(first['operation_id'],3)
        return self.manager.status(first['operation_id'])

    def test_success_retry_and_different_request_busy(self):
        first=self.manager.submit(self.body)
        self.assertEqual(first['build_sid'],1); self.assertEqual(self.manager.submit(dict(self.body))['operation_id'],first['operation_id'])
        self.assertEqual(self.manager.submit(dict(self.body,task_id='2'))['code'],'REQUEST_CONFLICT')
        self.assertEqual(self.manager.submit(dict(self.body,request_id='second'))['code'],'RUNTIME_BUSY')
        final=self.finish(first); self.assertEqual((final['phase'],final['run_sid'],self.launch_count),('done',2,1))
        self.assertEqual(self.manager.submit(self.body)['operation_id'],first['operation_id']); self.build.assert_called_once()

    def test_failed_build_never_runs(self):
        self.report.update(exit=1,result={'verdict':'failed'})
        final=self.finish(self.manager.submit(self.body)); self.assertEqual(final['code'],'BUILD_FAILED'); self.run.assert_not_called()

    def test_invalid_or_unsaved_requests(self):
        for changes in [dict(saved=False),dict(_revision='old'),dict(preset='release'),dict(task_id='abc'),dict(request_id='')]:
            self.assertFalse(self.manager.submit(dict(self.body,**changes))['ok'])
        self.build.assert_not_called()

    def test_engineering_file_changes_and_preset_changes(self):
        eng = self.root/'Bin/data.csv'
        eng.parent.mkdir(); runtime=eng.parent/'runtimelibrary'; runtime.mkdir()
        self.xml = runtime/'job.xml'; self.xml.write_text('<RuntimeSchema><EngineeringFilePath>data.csv</EngineeringFilePath></RuntimeSchema>')
        eng.write_text('old')
        with patch.object(core,'schema_path',return_value=str(self.xml)):
            first=self.manager.submit(self.body); eng.write_text('updated'); self.assertEqual(self.finish(first)['code'],'INPUT_CHANGED')
        self.run.assert_not_called()
        first=self.manager.submit(dict(self.body,request_id='preset')); self.env['PRESET']='release'
        self.assertEqual(self.finish(first)['code'],'INPUT_CHANGED'); self.run.assert_not_called()

    def test_changed_xml_project_and_preset(self):
        first=self.manager.submit(self.body); self.xml.write_text('<RuntimeSchema name="new"/>'); self.assertEqual(self.finish(first)['code'],'INPUT_CHANGED'); self.run.assert_not_called()

    def test_active_project_switch(self):
        first=self.manager.submit(self.body); self.env['PROJECT_DIR']='different'; self.assertEqual(self.finish(first)['code'],'INPUT_CHANGED'); self.run.assert_not_called()

    def test_unconfirmed_program(self):
        first=self.manager.submit(self.body); self.ready.return_value['build_state']='unknown'; self.assertEqual(self.finish(first)['code'],'BUILD_NOT_READY'); self.run.assert_not_called()

    def test_cancel_between_check_and_launch(self):
        first=self.manager.submit(self.body); self.done.set(); self.assertTrue(self.checked.wait(2)); self.manager.cancel(first['operation_id']); final=self.finish(first)
        self.assertEqual((final['phase'],self.launch_count),('cancelled',0))

    def test_other_owner_at_handoff_prevents_run(self):
        first=self.manager.submit(self.body)
        with core.RUNTIME.operation('另一个任务'):
            self.assertEqual(self.finish(first)['code'],'RUNTIME_BUSY')
        self.run.assert_not_called()

    def test_cancel_using_legacy_stop_during_build(self):
        first=self.manager.submit(self.body)
        self.assertTrue(self.manager.stop_session(first['build_sid']))
        final=self.finish(first)
        self.assertEqual((final['phase'],final['failed_stage']),('cancelled','building')); self.run.assert_not_called()

    def test_changed_xml_during_check(self):
        first=self.manager.submit(self.body); self.done.set(); self.assertTrue(self.checked.wait(2)); self.xml.write_text('<RuntimeSchema updated="true"/>')
        self.assertEqual(self.finish(first)['code'],'INPUT_CHANGED'); self.assertEqual(self.launch_count,0)

    def test_preflight_failure_keeps_issues(self):
        issues=[dict(severity='error',message='缺少工参',field='EngineeringFilePath')]
        self.run.side_effect=core.PreflightRejected({'issues':issues}); final=self.finish(self.manager.submit(self.body)); self.assertEqual((final['code'],final['diagnostics']),('PREFLIGHT_FAILED',issues))


@unittest.skipUnless(os.environ.get('LISHUTTLE_TEST_CMAKE'), '需要配置 CMake 和 C 编译器')
class HttpProcessTests(unittest.TestCase):
    def test_http_build_and_launch_exactly_once(self):
        from contextlib import ExitStack
        from run_guard import RuntimeGuard
        import result_validation
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            root=Path(tmp); build=root/'build'; runtime=build/'Bin/runtimelibrary'; runtime.mkdir(parents=True)
            xml=runtime/'job.xml'; xml.write_text('<RuntimeSchema/>')
            (root/'CMakePresets.json').write_text(json.dumps({'version':3,'configurePresets':[dict(name='local',generator='Ninja',
                binaryDir='${sourceDir}/build',cacheVariables={'CMAKE_BUILD_TYPE':'Debug'})]}))
            (root/'CMakeLists.txt').write_text('cmake_minimum_required(VERSION 3.20)\nproject(sample C)\n'
                'set(CMAKE_RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/Bin")\nadd_executable(engine main.c)\n')
            (root/'main.c').write_text('#include <stdio.h>\nint main(int argc,char **argv){FILE *f=fopen("started.txt","a");'
                'if(!f)return 2; fprintf(f,"%s %s %s\\n",argv[2],argv[4],argv[6]);fclose(f);return 0;}')
            env=dict(PROJECT_DIR=root.as_posix(),PROJECT_PROFILE_REVISION='1',PRESET='local',BUILD_SUBDIR='build',EXE_NAME='engine.exe')
            guard=RuntimeGuard(); runner=core.Runner(guard=guard); cmake=os.environ['LISHUTTLE_TEST_CMAKE']
            def patcher(obj, name, **kw): return stack.enter_context(patch.object(obj,name,**kw))
            patcher(core,'RUNTIME',new=guard); patcher(guard,'acquire_resources'); patcher(core,'RUNNER',new=runner)
            patcher(core,'load_env',side_effect=lambda:dict(env)); patcher(core,'ordered_functions',return_value=[dict(name='pred')])
            def build_process(step,operation_id):
                before=core.cmake_model.begin_build(env)
                result=subprocess.run([cmake,'--preset','local'],cwd=root,capture_output=True)
                self.assertEqual(result.returncode,0,result.stderr)
                def finish(ctx,baseline,lines,code,cancelled):
                    core.cmake_model.finish_build(env,before,code,cancelled)
                    return dict(verdict='success' if code==0 else 'failed')
                return runner.start([cmake,'--build',str(build)],str(root),'build',context=dict(operation='build',operation_id=operation_id),finalize=finish),'cmake'
            tool=patcher(core,'start_toolkit',side_effect=build_process)
            patcher(core,'check_run',return_value={'ok':True,'issues':[],'context':dict(exe=str(build/'Bin/engine.exe'),bin_dir=str(build/'Bin'),schema_text=xml.read_text())})
            patcher(result_validation,'snapshot',return_value={}); patcher(result_validation,'validate',return_value={'verdict':'success'})
            http=ThreadingHTTPServer(('127.0.0.1',0),Handler); t=threading.Thread(target=http.serve_forever,kwargs={'poll_interval':.01}); t.start()
            stack.callback(http.server_close); stack.callback(t.join,2); stack.callback(http.shutdown); stack.callback(runner.shutdown)
            base=f'http://127.0.0.1:{http.server_port}/api/'
            body=dict(_project=root.as_posix(),_revision='1',preset='local',schema='job.xml',func='pred',task_id='3',saved=True,request_id='real-build')
            def submit():
                with urlopen(Request(base+'build_and_run',data=json.dumps(body).encode()),timeout=30) as r:return json.load(r)
            first=submit(); self.assertTrue(first['ok'],first); self.assertEqual(submit()['operation_id'],first['operation_id'])
            with self.assertRaises(HTTPError) as conflict:
                with urlopen(Request(base+'build_and_run',data=json.dumps(dict(body,task_id='8')).encode()),timeout=5): pass
            with conflict.exception as response:
                self.assertEqual(response.code,409); self.assertEqual(json.load(response)['code'],'REQUEST_CONFLICT')
            self.assertTrue(BUILD_CHAIN.wait(first['operation_id'],45))
            with urlopen(base+'build_and_run_status?operation_id='+first['operation_id'],timeout=5) as r: final=json.load(r)
            self.assertEqual(final['phase'],'done',final); self.assertNotEqual(final['build_sid'],final['run_sid'])
            self.assertEqual((build/'Bin/started.txt').read_text().splitlines(),['pred 3 job.xml']); tool.assert_called_once()