from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'scripts'), str(ROOT / 'platform/backend')]
import confirmed_assembly as assembly


class ConfirmedWrites(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.xml = self.root / 'job.xml'
        self.xml.write_bytes(b'old')
        self.plan = assembly.Plan()
        self.plan.write(self.xml, b'new', '任务 XML', backup=True)
        self.launch = self.root / '.vs' / 'launch.vs.json'
        self.plan.write(self.launch, b'{}', '启动项')

    def test_preview_is_read_only_and_number_is_single_use(self):
        key = ('project', 'preset')
        ticket = assembly.issue(key, self.plan, {})
        self.assertFalse(self.launch.parent.exists())
        self.assertEqual(self.xml.read_bytes(), b'old')
        assembly.consume(ticket, key)[0].apply()
        self.assertEqual(self.xml.read_bytes(), b'new')
        self.assertEqual(Path(str(self.xml) + '.bak').read_bytes(), b'old')
        with self.assertRaises(ValueError): assembly.consume(ticket, key)

    def test_same_size_and_timestamp_is_still_a_conflict(self):
        before = self.xml.stat()
        self.xml.write_bytes(b'out')
        os.utime(self.xml, ns=(before.st_atime_ns, before.st_mtime_ns))
        with self.assertRaises(ValueError): self.plan.apply()
        self.assertEqual(self.xml.read_bytes(), b'out')
        self.assertFalse(self.launch.exists())

    def test_launch_failure_restores_first_write_and_backup(self):
        publish = assembly.publish
        def fail(path, old, new):
            if path == self.launch: raise PermissionError('launch locked')
            publish(path, old, new)
        with patch.object(assembly, 'publish', side_effect=fail), self.assertRaises(OSError):
            self.plan.apply()
        self.assertEqual(self.xml.read_bytes(), b'old')
        self.assertFalse(Path(str(self.xml) + '.bak').exists())

    def test_external_edit_during_rollback_is_retained_with_original_copy(self):
        publish = assembly.publish
        def fail(path, old, new):
            if path == self.launch:
                self.xml.write_bytes(b'outside'); raise PermissionError('launch locked')
            publish(path, old, new)
        with patch.object(assembly, 'publish', side_effect=fail), self.assertRaises(assembly.RecoveryRequired) as raised:
            self.plan.apply()
        self.assertEqual(self.xml.read_bytes(), b'outside')
        self.assertEqual(Path(raised.exception.files[str(self.xml)]).read_bytes(), b'old')


class ConfirmedRoutes(unittest.TestCase):
    def setUp(self):
        import core
        from server import Api
        self.api = Api
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.env = dict(PROJECT_DIR=str(self.root), BUILD_SUBDIR='out', CONFIG_SRC='config', DLL_SRC='dll',
                        MAP_ROOT=str(self.root), OUT_ROOT=str(self.root / 'output'), EXE_NAME='test.exe', DT_ROOT='')
        sample = self.root / 'config/runtimelibrary/runtimeschema.xml'; sample.parent.mkdir(parents=True)
        self.raw = b'<RuntimeSchema name="sample"><PathlossDirectory>outputs</PathlossDirectory><EngineeringFilePath>cells.csv</EngineeringFilePath></RuntimeSchema>'
        sample.write_bytes(self.raw)
        self.external = self.root / 'external.xml'; self.external.write_bytes(self.raw)
        dll = self.root / 'dll'; dll.mkdir()
        for f in ('a.dll','b.dll'): (dll / f).write_bytes(f.encode())
        task = dict(name='task',dir=str(self.root),engineering_file='cells.csv',txts=[],schema_candidates=[])
        self.body = dict(job_name='demo',task=task,func='pred',task_id='1',city='city')
        for key, value in dict(load_env=self.env,scan_tasks=([task],''),scan_cities=([dict(name='city',kind='outdoor')],''),
                               validate_engineering='cells.csv',ordered_functions=[dict(name='pred')],scan_functions=['pred']).items():
            obj=patch.object(core,key,return_value=value); obj.start(); self.addCleanup(obj.stop)
        obj=patch.object(core,'JOBS_DIR',str(self.root/'jobs')); obj.start(); self.addCleanup(obj.stop)
        self.dest = self.root / 'out/Bin/runtimelibrary/demo.xml'

    def preview(self, mode='sample'):
        body=dict(self.body,source_mode=mode,schema='demo.xml',source=str(self.external),destination_schema='demo.xml')
        r=self.api.preview_assembly(body); self.assertIn('preview_id',r,r); return r

    def commit(self, r):
        # The shared process lease is covered separately; exercise the project-bound handler here.
        return self.api._commit_assembly.__wrapped__({'preview_id':r['preview_id']})

    def test_sample_commit_and_replay(self):
        r=self.preview(); self.assertFalse(self.dest.parent.exists()); self.assertFalse((self.root/'.vs').exists())
        result=self.commit(r); self.assertTrue(result.get('ok'),result); self.assertTrue(self.dest.is_file())
        self.assertTrue(Path(result['job_file']).is_file()); self.assertTrue(Path(result['vs_launch']['path']).is_file())
        self.assertFalse(self.commit(r)['ok'])

    def request_server(self):
        import core
        from run_guard import RuntimeGuard
        from server import Handler
        for name, replacement in [('RUNTIME', RuntimeGuard()), ('runtime_resources', lambda env, source=False: {})]:
            override = patch.object(core, name, replacement)
            override.start(); self.addCleanup(override.stop)
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        worker = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .01})
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.endpoint = f'http://127.0.0.1:{server.server_port}/api/commit_assembly'

    def send_commit(self, body):
        request = Request(self.endpoint, data=json.dumps(body).encode('utf-8'),
                          headers={'Content-Type': 'application/json'})
        try:
            response = urlopen(request, timeout=4)
        except HTTPError as error:
            response = error
        with response:
            return response.status, json.load(response)

    def test_request_replays_exact_response_without_writing_again(self):
        self.request_server()
        body = dict(preview_id=self.preview()['preview_id'], request_id='assembly-retry')
        with patch.object(assembly, 'publish', wraps=assembly.publish) as publish:
            status, result = self.send_commit(body)
            self.assertEqual(status, 200); self.assertTrue(result['ok'], result)
            writes = publish.call_count
            self.assertGreater(writes, 0)
            self.assertEqual(self.send_commit(body), (status, result))
            self.assertEqual(publish.call_count, writes)
            status, conflict = self.send_commit(dict(body, preview_id='different-preview'))
            self.assertEqual((status, conflict['code']), (409, 'REQUEST_CONFLICT'))
            self.assertEqual(publish.call_count, writes)

    def test_inflight_retry_shares_result_and_other_request_remains_busy(self):
        self.request_server()
        import core
        body = dict(preview_id=self.preview()['preview_id'], request_id='assembly-concurrent')
        other = dict(preview_id=self.preview()['preview_id'], request_id='other-assembly')
        entered = threading.Event(); release = threading.Event()
        real = assembly.Plan.apply

        def slow_apply(plan):
            entered.set()
            if not release.wait(3): raise TimeoutError('未收到结束装配的信号')
            return real(plan)

        with patch.object(assembly.Plan, 'apply', autospec=True, side_effect=slow_apply) as apply:
            with ThreadPoolExecutor(max_workers=2) as pool:
                first = pool.submit(self.send_commit, body)
                try:
                    self.assertTrue(entered.wait(2))
                    retry = pool.submit(self.send_commit, body)
                    status, conflict = self.send_commit(dict(body, preview_id=other['preview_id']))
                    self.assertEqual((status, conflict['code']), (409, 'REQUEST_CONFLICT'))
                    status, busy = self.send_commit(other)
                    self.assertEqual((status, busy['code']), (409, 'RUNTIME_BUSY'))
                finally:
                    release.set()
                response = first.result(); self.assertTrue(response[1]['ok'], response)
                self.assertEqual(retry.result(), response)
                self.assertEqual(apply.call_count, 1)
                with core.RUNTIME.operation('后续测试运行'):
                    self.assertEqual(self.send_commit(body), response)
        status, result = self.send_commit(dict(other, preview_id=self.preview()['preview_id']))
        self.assertEqual(status, 200); self.assertTrue(result['ok'], result)

    def test_expired_request_cannot_repeat_a_consumed_preview(self):
        self.request_server()
        body = dict(preview_id=self.preview()['preview_id'], request_id='assembly-expired')
        with patch.object(assembly, 'REQUEST_TTL', 0):
            self.assertTrue(self.send_commit(body)[1]['ok'])
        status, result = self.send_commit(body)
        self.assertEqual((status, result['code']), (409, 'PREVIEW_STALE'))

    def test_invalid_request_id_preserves_the_preview(self):
        self.request_server()
        body = dict(preview_id=self.preview()['preview_id'], request_id='invalid/number')
        status, result = self.send_commit(body)
        self.assertEqual((status, result['code']), (400, 'INVALID_ASSEMBLY_REQUEST'))
        self.assertTrue(self.send_commit(dict(body, request_id='valid-number'))[1]['ok'])

    def test_same_request_number_is_independent_between_projects(self):
        self.request_server()
        body = dict(preview_id=self.preview()['preview_id'], request_id='assembly-scope')
        status, result = self.send_commit(body)
        self.assertTrue(result['ok'], result)
        project = self.env['PROJECT_DIR']
        self.env['PROJECT_DIR'] = str(self.root / 'another-project')
        status, result = self.send_commit(dict(body, preview_id='another-preview'))
        self.assertEqual((status, result['code']), (409, 'PREVIEW_STALE'))
        self.env['PROJECT_DIR'] = project
        self.assertTrue(self.send_commit(body)[1]['ok'])

    def test_failed_commit_replays_first_response(self):
        self.request_server()
        body = dict(preview_id=self.preview()['preview_id'], request_id='assembly-failure')
        with patch.object(assembly.Plan, 'apply', side_effect=PermissionError('无法写入测试文件')) as apply:
            response = self.send_commit(body)
            self.assertEqual(response[0], 409)
            self.assertIn('无法写入测试文件', response[1]['error'])
            self.assertEqual(self.send_commit(body), response)
            self.assertEqual(apply.call_count, 1)
        self.assertFalse(self.dest.exists())

    def test_existing_and_external(self):
        r=self.preview('import'); result=self.commit(r); self.assertTrue(result.get('ok'),result)
        self.assertEqual(self.dest.read_bytes(),self.raw); self.assertEqual(self.external.read_bytes(),self.raw)
        before=self.dest.stat().st_mtime_ns
        r=self.preview('existing'); self.assertTrue(self.commit(r)['ok']); self.assertEqual(self.dest.stat().st_mtime_ns,before)

    def test_failed_second_dll_or_vs_restores_assembly(self):
        for end in ('b.dll','launch.vs.json'):
            with self.subTest(end=end):
                r=self.preview(); before={p:p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
                real=assembly.publish
                def fail(path,old,new):
                    if path.name==end and new is not None: raise PermissionError(end)
                    return real(path,old,new)
                with patch.object(assembly,'publish',side_effect=fail): result=self.commit(r)
                self.assertFalse(result['ok']); self.assertIn(end,result['error'])
                self.assertEqual(before,{p:p.read_bytes() for p in self.root.rglob('*') if p.is_file()})

    def test_new_source_after_preview_is_not_silently_applied(self):
        r=self.preview('import'); (self.root/'dll'/'c.dll').write_bytes(b'c')
        self.assertFalse(self.commit(r)['ok']); self.assertFalse(self.dest.exists())

    def test_legacy_render_keeps_generated_xml_on_launch_failure(self):
        import core
        def render(*args,**kwargs):
            self.dest.parent.mkdir(parents=True,exist_ok=True); self.dest.write_bytes(self.raw)
            return dict(exit_code=0,output='ready',generated=True,status='ready',attempt_id='fixture')
        with patch.object(core,'ensure_runtime_resources',return_value={}), patch.object(core,'build_job_env',return_value='job.env'), \
                patch.object(core,'run_render',side_effect=render), patch('runtime_configs.describe_runtime_config',return_value={}), \
                patch.object(self.api,'_remember_runtime'), patch.object(core,'sync_vs_launch',side_effect=PermissionError('VS locked')):
            result=self.api.render.__wrapped__(self.body)
        self.assertTrue(result['schema_ok']); self.assertIn('VS locked',result['vs_launch_warning']); self.assertEqual(self.dest.read_bytes(),self.raw)
