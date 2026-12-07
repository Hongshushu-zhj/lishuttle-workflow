import json
import sys
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'platform/backend'))
import core
from server import Handler


class SkillRouteTests(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        worker = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': .01})
        worker.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(worker.join, 2)
        self.addCleanup(self.server.shutdown)
        self.base = f'http://127.0.0.1:{self.server.server_port}/api/'
        env = {'PROJECT_DIR': '', 'PROJECT_PROFILE_REVISION': '1'}
        env_patch = patch.object(core, 'load_env', return_value=env)
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def request(self, route, body=None, raw=None):
        data = raw if raw is not None else json.dumps(body).encode() if body is not None else None
        request = Request(self.base + route, data=data, headers={'Content-Type': 'application/json'})
        try:
            reply = urlopen(request, timeout=3)
        except HTTPError as exc:
            reply = exc
        with reply:
            return reply.status, json.load(reply)

    def test_runtime_query_and_legacy_writer_while_busy(self):
        with core.RUNTIME.operation('test build') as token:
            status, reply = self.request('skills/runtime_state')
            self.assertEqual(status, 200)
            self.assertTrue(reply['ok'])
            self.assertTrue(reply['data']['busy'])
            self.assertNotIn('token', reply['data'])
            self.assertEqual(self.request('runtime_state')[1], reply['data'])
            status, error = self.request('param_write', {})
            self.assertEqual((status, error['code']), (409, 'RUNTIME_BUSY'))

    def test_inspection_never_syncs_or_builds(self):
        with patch.object(core, 'sync_executable', side_effect=AssertionError('unexpected write')):
            status, reply = self.request('skills/build_inspect', {})
        self.assertEqual(status, 200)
        self.assertEqual(set(reply), {'ok', 'skill', 'data', 'diagnostics', 'code'})
        self.assertEqual(reply['skill'], 'build_inspect')
        self.assertFalse(reply['data']['build_workflow']['built'])
        self.assertEqual(reply['data']['profile_revision'], '1')
        self.assertEqual(reply['diagnostics'], [])

    def test_session_page_is_compatible(self):
        page = {'lines': ['开始', ''], 'next_since': 2, 'has_more': False}
        with patch.object(core.RUNNER, 'output', return_value=page) as read:
            status, reply = self.request('skills/session_output?sid=12&since=0&limit=2')
            self.assertEqual((status, reply.get('data')), (200, page))
            read.assert_called_once_with(12, 0, limit=2)
            self.assertEqual(self.request('output?sid=12&limit=2')[1], page)

    def test_check_failure_preserves_field_diagnostics(self):
        issue = {'severity': 'error', 'field': 'schema', 'message': '未找到运行配置'}
        report = {'ok': False, 'issues': [issue], 'context': {}}
        with patch.object(core, 'check_run', return_value=report) as check:
            status, reply = self.request('skills/preflight', {'schema': 'a.xml', 'func': 'pred', 'task_id': '8'})
            check.assert_called_once_with('a.xml', 'pred', '8')
            self.assertEqual((status, reply['ok'], reply['diagnostics']), (200, False, [issue]))
            self.assertEqual(reply['data'], report)

    def test_invalid_requests_are_structured(self):
        for name, body, raw, status in [('missing', None, None, 404), ('preflight', None, None, 405),
                    ('preflight', [], None, 400), ('preflight', None, b'{', 400),
                    ('session_output?sid=abc', None, None, 400)]:
            with self.subTest(name=name, status=status):
                actual, reply = self.request('skills/' + name, body, raw)
                self.assertEqual(actual, status)
                self.assertFalse(reply['ok'])
                self.assertTrue(reply['code'])
                self.assertTrue(reply['diagnostics'][0]['message'])

    def test_legacy_file_conflict_stays_http409(self):
        with patch.object(core, 'write_schema_param', side_effect=core.FileConflict('XML 已由外部编辑器修改')):
            status, reply = self.request('param_write', {'schema': 'a.xml', 'tag': 'Tx', 'value': '2', 'revision': 'opened'})
        self.assertEqual((status, reply['code']), (409, 'FILE_CONFLICT'))
        self.assertIn('外部编辑器', reply['message'])
