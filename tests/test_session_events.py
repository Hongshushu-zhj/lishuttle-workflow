import json
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'platform/backend'))
import server


def events(response):
    fields = {}
    for raw in response:
        line = raw.decode('utf-8').rstrip('\r\n')
        if line.startswith(':'):
            yield 'heartbeat', None, None
        elif line:
            key, value = line.split(':', 1)
            fields[key] = value.lstrip(' ')
        elif 'data' in fields:
            yield fields['event'], fields.get('id'), json.loads(fields['data'])
            fields.clear()


class SessionEventTests(unittest.TestCase):
    def setUp(self):
        self.http = ThreadingHTTPServer(('127.0.0.1',0),server.Handler)
        thread = threading.Thread(target=self.http.serve_forever,kwargs={'poll_interval':.01}); thread.start()
        self.addCleanup(self.http.server_close); self.addCleanup(thread.join,2); self.addCleanup(self.http.shutdown)
        self.lines = ['重复' if n%3==0 else '' if n%3==1 else f'中文 第{n+1}行' for n in range(1200)]
        self.status = 'done'; self.context = {'operation':'build'}
        self.visible = len(self.lines)
        p = patch.object(server.core.RUNNER,'output',side_effect=self.page); p.start(); self.addCleanup(p.stop)

    def page(self,sid,since,limit):
        if sid!=7: return {'code':'SESSION_NOT_FOUND','error':'会话不存在'}
        lines=self.lines[since:min(self.visible,since+limit)]
        return dict(lines=lines, next_since=min(self.visible,since+len(lines)), total=self.visible,
                    has_more=since+len(lines)<self.visible, status=self.status, exit=0 if self.status=='done' else None,
                    context=self.context,result={},label='fixture')

    def connect(self,query='sid=7&since=0',last=None):
        url=f'http://127.0.0.1:{self.http.server_port}/api/events?'+query
        return urlopen(Request(url,headers={} if last is None else {'Last-Event-ID':last}),timeout=4)

    def test_disconnect_after_500_then_resume_exactly(self):
        with self.connect() as r:
            self.assertEqual(r.headers.get_content_type(),'text/event-stream')
            kind, cursor, data = next(e for e in events(r) if e[0]=='build_log')
            self.assertEqual(cursor,'500'); received=data['lines']
        with self.connect(last=cursor) as r: tail=list(events(r))
        for kind, event_id, data in tail:
            if kind=='build_log': received+=data['lines']; self.assertEqual(int(event_id),len(received))
        self.assertEqual(received,self.lines); self.assertEqual(tail[-1][0:2],('state_change',None))
        self.assertEqual(tail[-1][2]['status'],'done')

    def test_wait_for_final_output_before_terminal_state(self):
        self.visible=1; self.status='finalizing'; self.context={'func':'pred'}
        with self.connect() as r:
            stream=events(r); first=next(e for e in stream if e[0]=='run_log'); self.assertEqual(first[2]['lines'],self.lines[:1])
            self.visible=2; self.status='done'; tail=list(stream)
        self.assertEqual([e[2]['lines'] for e in tail if e[0]=='run_log'],[self.lines[1:2]])
        self.assertEqual(tail[-1][2]['status'],'done')

    def test_live_output_reaches_sse_before_newline_and_resumes_without_duplicates(self):
        from run_guard import RuntimeGuard
        from run_history import RunHistory

        with tempfile.TemporaryDirectory() as folder:
            gate = Path(folder) / 'start'
            finish = Path(folder) / 'finish'
            runner = server.core.Runner(guard=RuntimeGuard(), history=RunHistory(Path(folder) / 'history'))
            source = '''
import os, sys, time
from pathlib import Path

def wait(path):
    while not Path(path).exists():
        time.sleep(.005)

marker, gate, finish = sys.argv[1:]
Path(marker).touch()
wait(gate)
data = '\u8fdb\u5ea6'.encode('gbk')
os.write(1, data[:1])
time.sleep(.02)
os.write(1, data[1:])
wait(finish)
os.write(1, b' 100%\\r')
time.sleep(.02)
os.write(1, b'\\n\\nlast')
'''
            marker = Path(folder) / 'ready'
            sid = runner.start([sys.executable, '-c', source, str(marker), str(gate), str(finish)], folder, 'live')
            try:
                deadline = time.monotonic() + 3
                while not marker.exists() and time.monotonic() < deadline:
                    time.sleep(.005)
                self.assertTrue(marker.exists())
                with patch.object(server.core, 'RUNNER', runner), patch.object(server, 'EVENT_HEARTBEAT', 1):
                    query = f'sid={sid}&since=0'
                    with self.connect(query) as response:
                        stream = events(response)
                        self.assertEqual(next(stream)[0], 'state_change')
                        started = time.monotonic()
                        gate.touch()
                        # The old server next emits a heartbeat, while the child is still waiting.
                        kind, cursor, payload = next(stream)
                        self.assertEqual(kind, 'log_tail')
                        self.assertLess(time.monotonic() - started, .30)
                        self.assertIsNone(cursor)
                        self.assertEqual((payload['since'], payload['partial']), (0, '\u8fdb\u5ea6'))
                    with self.connect(query) as response:
                        stream = events(response)
                        self.assertEqual(next(e for e in stream if e[0] == 'log_tail')[2]['partial'], '\u8fdb\u5ea6')
                        finish.touch()
                        remaining = list(stream)
                self.assertEqual([line for kind, _, payload in remaining if kind == 'run_log'
                                  for line in payload['lines']], ['\u8fdb\u5ea6 100%', '', 'last'])
                self.assertEqual(remaining[-1][2]['status'], 'done')
                self.assertEqual(runner.history.output(sid)['lines'], ['\u8fdb\u5ea6 100%', '', 'last'])
            finally:
                runner.shutdown()

    def test_invalid_cursor_unknown_session_and_archive(self):
        for q,last,code in [('sid=a',None,400),('sid=7&sid=8',None,400),('sid=7','-1',400),('sid=7','9999',409),('sid=8',None,404)]:
            with self.subTest(q=q,last=last),self.assertRaises(HTTPError) as failure: self.connect(q,last)
            with failure.exception as response: self.assertEqual(response.code,code)
        self.status='interrupted'; self.context={'func':'cali'}
        with self.connect('sid=7&since=1199') as r: tail=list(events(r))
        self.assertEqual(tail[0][2]['lines'],self.lines[-1:]); self.assertEqual(tail[-1][2]['status'],'interrupted')

    def test_idle_heartbeat_capacity_and_release_on_disconnect(self):
        self.visible=0; self.status='running'
        slots=threading.BoundedSemaphore(1)
        with patch.object(server,'EVENT_SLOTS',slots),patch.object(server,'EVENT_HEARTBEAT',.03):
            with self.connect() as r:
                stream=events(r); next(e for e in stream if e[0]=='heartbeat')
                with self.assertRaises(HTTPError) as failure: self.connect()
                with failure.exception as error: self.assertEqual(error.code,429)
            self.assertTrue(slots.acquire(timeout=2)); slots.release()

    def test_state_links_build_and_run_without_cursor(self):
        self.context={'operation':'build','operation_id':'op'}; self.visible=0
        with patch.object(server.BUILD_CHAIN,'status',return_value=dict(ok=True,phase='running',build_sid=7,run_sid=8)):
            with self.connect() as r: tail=list(events(r))
        self.assertEqual(tail[-1][1],None); self.assertEqual(tail[-1][2]['operation'],dict(operation_id='op',phase='running',build_sid=7,run_sid=8))

    def test_restart_reads_persisted_logs_and_marks_dead_owner_interrupted(self):
        from run_history import RunHistory
        with tempfile.TemporaryDirectory() as folder:
            archive=Path(folder)/'17'; archive.mkdir()
            record=dict(version=1,sid=17,status='running',context={'func':'pred'},archive={},owner_pid=0)
            (archive/'session.json').write_text(json.dumps(record),encoding='utf-8')
            (archive/'console.log').write_text('恢复日志\n\n最后一行\n',encoding='utf-8')
            restarted=server.core.Runner(history=RunHistory(folder))
            with patch.object(server.core,'RUNNER',restarted):
                with self.connect('sid=17&since=0') as r: tail=list(events(r))
            self.assertEqual(tail[0][2]['lines'],['恢复日志','','最后一行'])
            self.assertEqual(tail[-1][2]['status'],'interrupted')
            self.assertFalse(restarted.sessions)

    def test_runtime_snapshot_recovers_between_build_and_run(self):
        active=dict(operation_id='op',phase='checking',build_sid=7,run_sid=None)
        with patch.object(server.BUILD_CHAIN,'active_sessions',return_value=active), patch.object(server.core,'runtime_state',return_value={'busy':False,'sid':None}):
            state=server.Api.runtime_state({})
        self.assertTrue(state['busy']); self.assertEqual(state['sid'],7); self.assertEqual(state['operation_id'],'op')
        external=dict(busy=True,external=True,sid=9,phase='running')
        with patch.object(server.BUILD_CHAIN,'active_sessions',return_value=active), patch.object(server.core,'runtime_state',return_value=external):
            self.assertEqual(server.Api.runtime_state({}),external)
