"""Optional isolated browser QA: python tests/workflow_browser_check.py.

Requires locally installed Playwright and Chrome/Edge; installs nothing. The
temporary HTTP server serves only frontend assets and in-memory API fixtures.
No application server, project configuration, XML, CSV or engine is touched.
"""
from __future__ import annotations

import json
import hashlib
import os
import re
import sys
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'scripts'), str(ROOT / 'platform/backend')]
from parameter_catalog import parse_document, build_catalog, replace_scalar
PARAM_SPEC = json.loads((ROOT / 'platform/backend/params_spec.json').read_text(encoding='utf-8'))
CONFIG = dict(PRESET="release", BUILD_SUBDIR="build/release", INSTALL_SUBDIR="install",
              EXE_NAME="lishuttle.exe", CONFIG_SRC="C:/fixture/ThirdPart/config",
              DLL_SRC="C:/fixture/ThirdPart/bin", MAP_ROOT="C:/fixture/maps",
              GONGCAN_ROOT="C:/fixture/tasks", OUT_ROOT="C:/fixture/outputs")
BUILD = dict(built=True, directory_exists=True,
             executable="C:/fixture/project/build/release/Bin/lishuttle.exe",
             presets={"release": {"build_type": "Release", "values": CONFIG}})
TASK = dict(name="Outdoor sample", kind="outdoor", dir="C:/fixture/tasks/sample",
            detect="已识别室外工参", engineering_reason="已识别室外工参",
            engineering_file="C:/fixture/tasks/sample/cells.csv",
            engineering_candidates=["C:/fixture/tasks/sample/cells.csv"],
            engineering_kinds={"C:/fixture/tasks/sample/cells.csv": "outdoor"},
            schema_candidates=[dict(path="C:/fixture/tasks/sample/source.xml",
                                    name="source-job", kind="outdoor")],
            txts=[], has_antennas=False)
STATE = dict(project="C:/fixture/project", projects=["C:/fixture/project"],
             profile_id="fixture", profile_revision="1", machine_revision="1",
             project_config=CONFIG, machine_config={}, build_workflow=BUILD,
             functions=["pred", "commsensing", "predindoor", "cali"],
             cities=[dict(name="Example city", kind="outdoor", dir="C:/fixture/maps/city", checks=[])],
             tasks=[TASK], map_root=CONFIG["MAP_ROOT"], gongcan_root=CONFIG["GONGCAN_ROOT"],
             preset="release", out_root=CONFIG["OUT_ROOT"], runtime=dict(busy=False, phase="idle"))
PROJECT_B = 'C:/fixture/project-B'
EXTERNAL_XML = 'C:/fixture/external/original.xml'


class Fixture:
    def __init__(self):
        self.requests = []
        self.runtime = dict(busy=False, phase="idle")
        self.render_count = 0
        self.radius = "1000"
        self.fail_parameter_once = False
        self.xml_revision = 1
        self.csv_revision = 1
        self.csv_headers = [["编号"], ["Cell ID"]]
        self.csv_rows = [["1"], ["2"]]
        self.csv_editable = True
        self.unknown = []
        self.current_files = 'changed'
        self.building_enabled = False
        self.building_revision = 1
        self.indoor_values = dict(MapFormat='indoor', MapPath='C:/fixture/maps/indoor',
            EngineeringFilePath='C:/fixture/ap.csv', PathlossDirectory='C:/fixture/outputs',
            MaxRayNumber='8', MaxDeepth='6', MaxReflection='4', MaxDiffraction='2', MaxPenetration='2',
            MinimumWallLength='0.2', DefaultCalcResolution='1', DefaultUEHeight='1',
            IndoorRxPowerSF='10', IndoorSinrSF='2', IsForcedCalc='true')
        self.project = STATE['project']
        self.runtime_xml = {}
        self.runtime_selected = {}
        for project, name, depth in ((STATE['project'], 'actual-A', '3'), (PROJECT_B, 'actual-B', '8')):
            raw = ('\ufeff<RuntimeSchema name="' + name + '">\r\n<!-- preserve existing -->\r\n'
                '<MapFormat>indoor</MapFormat><EngineeringFilePath>C:/fixture/external-' + name + '/ap.csv</EngineeringFilePath>'
                '<PathlossDirectory>C:/fixture/custom-output</PathlossDirectory><MaxDeepth>' + depth + '</MaxDeepth>'
                '<Unknown>keep exact bytes</Unknown>\r\n</RuntimeSchema>\r\n').encode('utf-8')
            self.runtime_xml[project] = {'saved.xml': raw}
            self.runtime_selected[project] = None
        self.external_xml = self.runtime_xml[STATE['project']]['saved.xml'].replace(b'actual-A', b'external-root')

    def state(self):
        return dict(STATE, project=self.project, projects=[STATE['project'], PROJECT_B],
                    profile_id='fixture-A' if self.project == STATE['project'] else 'fixture-B', runtime=self.runtime)

    def runtime_description(self, schema, raw=None):
        raw = self.runtime_xml[self.project][schema] if raw is None else raw
        document = parse_document(raw)
        values = document['values']
        return dict(schema=schema, runtime_name=document['name'], scene='indoor', loadable=True,
            revision=hashlib.sha256(raw).hexdigest(), modified='2026-11-10T01:00:00+00:00',
            file=self.project + '/build/release/Bin/runtimelibrary/' + schema,
            engineering_file=values['EngineeringFilePath'],
            out_dir=values['PathlossDirectory'] + '/' + document['name'])

    def runtime_scope(self):
        return 'scope-A' if self.project == STATE['project'] else 'scope-B'

    def activate_runtime(self, body):
        description = self.runtime_description(body['schema'])
        if body.get('scope') != self.runtime_scope() or body.get('revision') != description['revision']:
            return dict(ok=False, code='FILE_CONFLICT', error='Fixture current XML changed; refresh the list')
        self.runtime_selected[self.project] = dict(schema=body['schema'], revision=description['revision'],
            func=body['func'], task_id=str(body['task_id']))
        return dict(ok=True, job=dict(schema=body['schema'], name=description['runtime_name'],
            func=body['func'], taskId=str(body['task_id']), outDir=description['out_dir'], mode='existing'),
            revision=description['revision'], inputs=dict(engineering_file=description['engineering_file'], reason=''),
            validation_required=True)

    def import_preview(self, body):
        assert body['source'] == EXTERNAL_XML, body
        description = self.runtime_description(body['destination_schema'], self.external_xml)
        conflict = body['destination_schema'] in self.runtime_xml[self.project]
        token = hashlib.sha256((self.project + body['source'] + body['destination_schema'] +
                               description['revision'] + str(conflict)).encode()).hexdigest()
        return dict(source=body['source'], destination=description['file'], description=description,
            runtime_name=description['runtime_name'], out_dir=description['out_dir'], scope=self.runtime_scope(),
            conflict=conflict, same_file=False, token=token, warnings=[])

    def building_status(self):
        return dict(supported=True, enabled=self.building_enabled, revision=f'source-{self.building_revision}',
                    requires_rebuild=True, path='C:/fixture/project/Propagation/Frame/src/PathLossofIndoorEngine.cpp')

    def historical_result(self, sid=701):
        return dict(sid=sid, historical=True, associated=True, historical_verdict='success' if sid == 701 else 'unconfirmed',
                    verdict='success' if sid == 701 else 'unconfirmed', status='done' if sid == 701 else 'interrupted',
                    exit=0 if sid == 701 else None, label='Fixture historical run',
                    context=dict(project=STATE['project'], task_name='archived-task', func='pred'),
                    dir='C:/fixture/outputs/archived-task', exists=self.current_files != 'missing',
                    current_files=dict(status=self.current_files, files=[]),
                    archive=dict(status='complete' if sid == 701 else 'incomplete', dir='C:/fixture/archives/' + str(sid)),
                    process=dict(status='exited' if sid == 701 else 'interrupted', exit=0 if sid == 701 else None),
                    artifacts=dict(status='valid' if sid == 701 else 'unconfirmed'), business=dict(status='usable'),
                    files=[dict(rel='RSRP.dem', size=8)], log_tail=['historical evidence'], issues=[], errors=[])

    def csv_grid(self):
        return dict(path=TASK["engineering_file"], encoding="utf-8", revision=f"csv-{self.csv_revision}",
                    format_revision="format-1", header_lines=len(self.csv_headers),
                    header_rows=self.csv_headers, header_zh=self.csv_headers[0] if self.csv_headers else [],
                    header_en=self.csv_headers[1] if len(self.csv_headers) > 1 else [],
                    rows=self.csv_rows, columns={"CellId": 0}, editable=self.csv_editable,
                    read_only_reason="Fixture unknown format" if not self.csv_editable else "")

    def reply(self, endpoint, body):
        self.requests.append((endpoint, body))
        if endpoint == "state":
            return self.state()
        if endpoint == 'select_project':
            assert body['path'] in self.runtime_xml, body
            self.project = body['path']
            return self.state()
        if endpoint == 'runtime_configs':
            return dict(directory=self.project + '/build/release/Bin/runtimelibrary', scope=self.runtime_scope(),
                configs=[self.runtime_description(schema) for schema in self.runtime_xml[self.project]],
                selected=self.runtime_selected[self.project])
        if endpoint == 'activate_runtime_config':
            return self.activate_runtime(body)
        if endpoint == 'preview_runtime_import':
            return self.import_preview(body)
        if endpoint == 'import_runtime_config':
            preview = self.import_preview(body)
            if preview['token'] != body['token'] or preview['conflict']:
                return dict(ok=False, code='FILE_CONFLICT', error='Fixture import preview changed; preview again')
            self.runtime_xml[self.project][body['destination_schema']] = self.external_xml
            return dict(self.activate_runtime(dict(body, schema=body['destination_schema'],
                revision=preview['description']['revision'])), imported=True)
        if endpoint == "runtime_state":
            return self.runtime
        if endpoint == 'history':
            runs = [dict(self.historical_result(sid), created_at='2026-11-09T01:00:00+00:00',
                         result=dict(verdict='success' if sid == 701 else 'unconfirmed')) for sid in (701, 702)]
            return dict(runs=runs, total=2, limit=10, offset=0)
        if endpoint == 'results':
            if body.get('schema'):
                description = self.runtime_description(body['schema'][0])
                return dict(dir=description['out_dir'], exists=True, associated=False, verdict='unconfirmed',
                            files=[dict(rel='fixture.dem', size=8)], log_tail=[], errors=[])
            return self.historical_result(int(body.get('sid', ['701'])[0]))
        if endpoint == 'output':
            sid = int(body.get('sid', ['701'])[0])
            if sid == 703:
                self.runtime = dict(busy=False, phase='idle')
                return dict(lines=['Fixture build complete'], total=1, next_since=1, has_more=False,
                            status='done', exit=0, label='build', result=dict(verdict='success'),
                            context=dict(project=STATE['project'], operation='build'))
            since, limit = int(body.get('since', ['0'])[0]), int(body.get('limit', ['500'])[0])
            lines = [f'history line {index}' for index in range(503 if sid == 701 else 1)]
            report = self.historical_result(sid)
            return dict(lines=lines[since:since + limit], total=len(lines), next_since=min(len(lines), since + limit),
                        has_more=since + limit < len(lines), status=report['status'], exit=report['exit'],
                        result=dict(verdict=report['verdict']), context=report['context'], archive=report['archive'], label=report['label'])
        if endpoint in ('open_folder', 'open_result_directory'):
            return dict(ok=True)
        if endpoint == 'indoor_building_export':
            return self.building_status()
        if endpoint == 'enable_indoor_building_export':
            assert body['revision'] == f'source-{self.building_revision}'
            self.building_enabled = True
            self.building_revision += 1
            return dict(self.building_status(), ok=True, changed=True)
        if endpoint == 'toolkit':
            assert body['step'] == 'build'
            self.runtime = dict(busy=True, phase='running', sid=703, label='build', operation='build')
            return dict(sid=703, runtime=self.runtime, build_values=CONFIG, profile_revision='1')
        if endpoint == "detect_project_config":
            return dict(values={}, fields={}, presets=BUILD["presets"], warnings=[])
        if endpoint == "build_status":
            return dict(build_values={k: CONFIG[k] for k in ("PRESET", "BUILD_SUBDIR", "INSTALL_SUBDIR", "EXE_NAME")},
                        build_workflow=BUILD)
        if endpoint == "local_paths":
            return dict(values={}, unresolved={}, warnings=[])
        if endpoint == "task_binding":
            return dict(binding=None)
        if endpoint == "validate_setup":
            return dict(ok=True, issues=[])
        if endpoint == "preview_render":
            return dict(source=TASK["schema_candidates"][0]["path"],
                        destination="C:/fixture/project/build/release/Bin/source-job.xml",
                        runtime_name="source-job", out_dir="C:/fixture/outputs/source-job",
                        token="isolated-preview-token", warnings=[],
                        changes=[dict(tag="MapPath", old="X:/original/map", new="C:/fixture/maps/city")])
        if endpoint == "render":
            self.render_count += 1
            if self.render_count == 1:
                return dict(error="Fixture recoverable assembly error")
            return dict(schema_ok=True, generated=True, render_status="ready", render_exit=0, schema_name="source-job.xml",
                        runtime_name="source-job", func=body["func"], task_id=body["task_id"],
                        out_dir="C:/fixture/outputs/source-job", render_output="Fixture assembly complete", copied=[])
        if endpoint == "params":
            function = body.get('func', ['pred'])[0]
            schema = body.get('schema', [''])[0]
            if schema in self.runtime_xml[self.project]:
                description = self.runtime_description(schema)
                document = parse_document(self.runtime_xml[self.project][schema])
                return dict(build_catalog(document, PARAM_SPEC, function), values=document['values'],
                    file=description['file'], schema_name=description['runtime_name'], revision=description['revision'],
                    inputs=dict(engineering_file=description['engineering_file'], reason=''))
            if function == 'predindoor':
                raw = ('<RuntimeSchema name="source-job">' + ''.join(
                    f'<{tag}>{value}</{tag}>' for tag, value in self.indoor_values.items()) + '</RuntimeSchema>').encode()
                document = parse_document(raw)
                return dict(build_catalog(document, PARAM_SPEC, function), values=document['values'],
                    file='C:/fixture/project/Bin/source-job.xml', revision=f'xml-{self.xml_revision}',
                    indoor_building_export=self.building_status(), thirdpart_defaults={
                        tag: dict(available=True, value=value,
                                  source='C:/fixture/ThirdPart/config/runtimelibrary/indoorruntimeschema.xml')
                        for tag, value in self.indoor_values.items()})
            return dict(function=function, indoor_building_export=self.building_status() if function == 'predindoor' else None,
                        file="C:/fixture/project/Bin/source-job.xml", revision=f"xml-{self.xml_revision}", values={"CalcRadius": self.radius},
                        groups=[dict(group="Prediction", rows=[dict(name="CalcRadius", label="计算半径", type="float",
                            desc="Fixture editable parameter", recommended=True, classification="current")])])
        if endpoint == "preflight":
            return dict(ok=True, issues=[], context=dict(mode=dict(requested="ground", effective="ground")))
        if endpoint == 'param_default':
            assert body['tag'] == 'MaxDeepth'
            assert body['revision'] == f'xml-{self.xml_revision}'
            self.indoor_values['MaxDeepth'] = '6'
            self.xml_revision += 1
            return dict(ok=True, revision=f'xml-{self.xml_revision}', value='6')
        if endpoint == "param_write":
            schema = body.get('schema', '')
            if schema in self.runtime_xml[self.project]:
                description = self.runtime_description(schema)
                if body.get('revision') != description['revision']:
                    return dict(ok=False, code='FILE_CONFLICT', error='Fixture XML conflict: 文件已变化，草稿已保留')
                self.runtime_xml[self.project][schema] = replace_scalar(self.runtime_xml[self.project][schema], body['tag'], body['value'])
                return dict(ok=True, target='schema', revision=self.runtime_description(schema)['revision'])
            if self.fail_parameter_once:
                return dict(ok=False, error="Fixture parameter save failed")
            if body.get("revision") != f"xml-{self.xml_revision}":
                return dict(ok=False, code="FILE_CONFLICT", error="Fixture XML conflict: 文件已变化，请重新加载，草稿已保留")
            if body['tag'] in self.indoor_values:
                self.indoor_values[body['tag']] = body['value']
            else:
                self.radius = body["value"]
            self.xml_revision += 1
            return dict(ok=True, target="schema", revision=f"xml-{self.xml_revision}")
        if endpoint == "csv":
            return dict(self.csv_grid(), path=body.get('path', [TASK['engineering_file']])[0])
        if endpoint == "csv_save":
            if body.get("revision") != f"csv-{self.csv_revision}":
                return dict(ok=False, code="FILE_CONFLICT", error="Fixture CSV conflict: 文件已变化，请重新加载，草稿已保留")
            assert body["header_rows"] == self.csv_headers, body
            assert len(body["rows"]) == 2, body
            self.csv_rows = body["rows"]
            self.csv_revision += 1
            return dict(ok=True, message="Fixture CSV saved", revision=f"csv-{self.csv_revision}")
        self.unknown.append(endpoint)
        return dict(error="Unexpected fixture endpoint: " + endpoint)


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, fixture, **kwargs):
        self.fixture = fixture
        super().__init__(*args, directory=str(ROOT / "platform/frontend"), **kwargs)

    def log_message(self, *_):
        pass

    def api(self):
        endpoint = urlparse(self.path).path.removeprefix("/api/")
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length)) if length else {}
        if self.command == 'GET':
            body = parse_qs(urlparse(self.path).query)
        payload = json.dumps(self.fixture.reply(endpoint, body)).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        try: self.wfile.write(payload)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError): pass

    def do_GET(self):
        if self.path.startswith("/api/events"):
            self.send_error(404)
        elif self.path.startswith("/api/"):
            self.api()
        else:
            super().do_GET()

    def do_POST(self):
        if not self.path.startswith("/api/"):
            self.send_error(405)
            return
        self.api()


def browser_path():
    candidates = [os.environ.get("WORKFLOW_BROWSER", ""),
                  r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                  r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    raise RuntimeError("Set WORKFLOW_BROWSER to an installed Chromium browser; no download is performed")


def check_existing_runtime(page, fixture, passed):
    def settled():
        page.wait_for_function('!S.inputTransition && !S.runtimeActivationPending && !S.runtimeExecutionPending && !S.pendingRequests && !S.parameterWrites')

    existing_before = dict(fixture.runtime_xml[STATE['project']])
    other_before = dict(fixture.runtime_xml[PROJECT_B])
    renders = fixture.render_count
    page.locator('[data-pipeline-stage="assembly"]').click()
    expect(page.locator('#runtime-config-mode')).to_have_value('existing')
    expect(page.locator('#runtime-config-select option')).to_have_count(2)
    page.locator('#existing-func-select').select_option('predindoor')
    page.locator('#existing-task-id').fill('7')
    page.locator('#existing-task-id').press('Tab')
    page.locator('#runtime-config-select').select_option('saved.xml')
    page.locator('#btn-runtime-config-use').click()
    expect(page.locator('#panel-workspace')).to_be_visible()
    depth = page.locator('#params-area input[data-tag="MaxDeepth"]')
    expect(depth).to_have_value('3')
    settled()
    expect(page.locator('#job-name')).to_have_value('actual-A')
    expect(page.locator('#job-name')).to_have_attribute('readonly', '')
    expect(page.locator('#csv-path')).to_have_value('C:/fixture/external-actual-A/ap.csv')
    expect(page.locator('#desk-func-select')).to_have_value('predindoor')
    expect(page.locator('#desk-task-id')).to_have_value('7')
    expect(page.locator('#btn-preflight')).to_be_enabled()
    expect(page.locator('#btn-render')).to_be_disabled()
    expect(page.locator('#btn-run')).to_be_disabled()
    assert fixture.runtime_xml[STATE['project']] == existing_before
    assert page.evaluate('S.job.schema') == 'saved.xml'
    passed.append('existing XML loads byte-preserving parameters and actual CSV into the workspace')

    page.locator('#tab-btn-csv').click()
    page.locator('#btn-csv-load').click()
    expect(page.locator('#csv-wrap td[contenteditable]')).to_have_count(2)
    csv_request = [body for endpoint, body in fixture.requests if endpoint == 'csv'][-1]
    assert csv_request['path'] == ['C:/fixture/external-actual-A/ap.csv'], csv_request
    page.locator('#csv-wrap td[contenteditable]').first.fill('existing-draft')
    page.locator('#project').select_option(PROJECT_B)
    expect(page.locator('#project')).to_have_value(STATE['project'])
    expect(page.locator('#csv-wrap td[contenteditable]').first).to_have_text('existing-draft')
    page.locator('#btn-csv-discard').click()
    expect(page.locator('#csv-wrap td[contenteditable]').first).to_have_text('1')
    passed.append('existing XML CSV comes from its actual path and an unsaved CSV blocks project switching')

    page.locator('#tab-btn-params').click()
    depth.fill('4')
    depth.press('Tab')
    expect(page.locator('#hint')).to_contain_text('MaxDeepth 已写入')
    settled()
    saved_a = fixture.runtime_xml[STATE['project']]['saved.xml']
    assert parse_document(saved_a)['values']['MaxDeepth'] == '4'
    assert b'<!-- preserve existing -->' in saved_a and b'<Unknown>keep exact bytes</Unknown>' in saved_a
    page.locator('#btn-preflight').click()
    expect(page.locator('#btn-run')).to_be_enabled()
    page.locator('#project').select_option(PROJECT_B)
    page.locator('[data-pipeline-stage="setup"]').click()
    expect(page.locator('#current-project-path')).to_have_text(PROJECT_B)
    settled()
    assert page.evaluate('S.job === null && S.sid === 0 && S.runVerdict === null')
    page.locator('[data-pipeline-stage="assembly"]').click()
    page.locator('#runtime-config-select').select_option('saved.xml')
    page.locator('#btn-runtime-config-use').click()
    expect(page.locator('#job-name')).to_have_value('actual-B')
    expect(page.locator('#csv-path')).to_have_value('C:/fixture/external-actual-B/ap.csv')
    settled()
    page.locator('#project').select_option(STATE['project'])
    expect(page.locator('#job-name')).to_have_value('actual-A')
    expect(page.locator('#params-area input[data-tag="MaxDeepth"]')).to_have_value('4')
    settled()
    expect(page.locator('#btn-run')).to_be_disabled()
    assert page.evaluate('S.sid === 0 && S.runVerdict === null && !S.workflow.preflight')
    assert fixture.runtime_xml[STATE['project']]['saved.xml'] == saved_a
    assert fixture.runtime_xml[PROJECT_B] == other_before
    page.reload(wait_until='networkidle')
    expect(page.locator('#panel-workspace')).to_be_visible()
    expect(page.locator('#params-area input[data-tag="MaxDeepth"]')).to_have_value('4')
    expect(page.locator('#desk-task-id')).to_have_value('7')
    settled()
    expect(page.locator('#btn-run')).to_be_disabled()
    assert page.evaluate('S.job.schema === "saved.xml" && S.job.name === "actual-A" && S.sid === 0 && !S.workflow.preflight')
    page.screenshot(path=str(ROOT / 'docs/superpowers/screenshots/workflow-runtime-config.png'), full_page=True)
    passed.append('A to B to A and page reload restore the saved parameter with project isolation and fresh preflight required')

    page.locator('#btn-preflight').click()
    expect(page.locator('#btn-run')).to_be_enabled()
    page.locator('#desk-func-select').select_option('pred')
    settled()
    page.locator('#desk-task-id').fill('8')
    page.locator('#desk-task-id').press('Tab')
    settled()
    expect(page.locator('#assembly-summary')).to_contain_text('已加载')
    expect(page.locator('#btn-preflight')).to_be_enabled()
    expect(page.locator('#btn-run')).to_be_disabled()
    assert page.evaluate('S.job.func === "pred" && S.job.taskId === "8" && S.job.name === "actual-A"')
    assert fixture.runtime_selected[STATE['project']]['task_id'] == '8'
    page.locator('#btn-preflight').click()
    expect(page.locator('#btn-run')).to_be_enabled()
    assert fixture.render_count == renders
    passed.append('function and task ID changes directly in workspace persist, retain loaded XML and need only preflight')

    page.locator('[data-pipeline-stage="results"]').click()
    page.locator('#btn-results').click()
    expect(page.locator('#result-files')).to_contain_text('fixture.dem')
    directory_request = [body for endpoint, body in fixture.requests if endpoint == 'results'][-1]
    assert directory_request.get('schema') == ['saved.xml'] and 'job' not in directory_request, directory_request
    assert page.evaluate('lastResultsDir') == 'C:/fixture/custom-output/actual-A'
    expect(page.locator('#result-status')).not_to_have_class('badge ok')
    passed.append('directory browsing uses the real schema filename and XML output/name without restoring a success verdict')

    page.locator('[data-pipeline-stage="assembly"]').click()
    page.locator('.mode-tab[data-config-mode="import"]').click()
    page.locator('#runtime-import-source').fill(EXTERNAL_XML)
    page.locator('#runtime-import-name').fill('saved.xml')
    page.locator('#btn-runtime-import-preview').click()
    expect(page.locator('#runtime-import-preview-text')).to_contain_text('已存在')
    expect(page.locator('#btn-runtime-import-apply')).to_be_disabled()
    expect(page.locator('#btn-runtime-import-existing')).to_be_enabled()
    page.locator('#runtime-import-name').fill('imported.xml')
    expect(page.locator('#runtime-import-preview')).to_be_hidden()
    expect(page.locator('#btn-runtime-import-apply')).to_be_disabled()
    page.locator('#btn-runtime-import-preview').click()
    expect(page.locator('#btn-runtime-import-apply')).to_be_enabled()
    fixture.external_xml = fixture.external_xml.replace(b'keep exact bytes', b'externally changed bytes')
    source_before = fixture.external_xml
    page.locator('#btn-runtime-import-apply').click()
    expect(page.locator('#hint')).to_contain_text('Fixture import preview changed')
    assert 'imported.xml' not in fixture.runtime_xml[STATE['project']]
    expect(page.locator('#runtime-import-source')).to_have_value(EXTERNAL_XML)
    expect(page.locator('#runtime-import-name')).to_have_value('imported.xml')
    settled()
    page.locator('#btn-runtime-import-preview').click()
    expect(page.locator('#btn-runtime-import-apply')).to_be_enabled()
    page.locator('#btn-runtime-import-apply').click()
    expect(page.locator('#panel-workspace')).to_be_visible()
    expect(page.locator('#runtime-config-mode')).to_have_value('existing')
    expect(page.locator('#runtime-config-select')).to_have_value('imported.xml')
    expect(page.locator('#job-name')).to_have_value('external-root')
    settled()
    assert fixture.external_xml == source_before
    assert fixture.runtime_xml[STATE['project']]['imported.xml'] == source_before
    assert fixture.runtime_xml[STATE['project']]['saved.xml'] == saved_a
    assert fixture.render_count == renders
    assert not any(endpoint == 'run' for endpoint, _ in fixture.requests)
    passed.append('import refuses same-name files, invalidates edited previews, rejects changed sources and copies bytes without changing the source')


def check():
    fixture = Fixture()
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, fixture=fixture))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    screenshots = ROOT / "docs/superpowers/screenshots"
    screenshots.mkdir(parents=True, exist_ok=True)
    errors = []
    passed = []
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=browser_path(), headless=True)
            context = browser.new_context(viewport=dict(width=1440, height=1000), reduced_motion="reduce")
            page = context.new_page()
            page.on("pageerror", lambda error: errors.append(error.stack))
            page.goto(f"http://127.0.0.1:{server.server_port}/", wait_until="networkidle")
            expect(page.locator("#workflow-nav button")).to_have_count(4)
            assert not errors, errors
            passed.append("bootstrap, 4-stage unified pipeline navigation, no pageerrors")

            page.locator('[data-pipeline-stage="setup"]').click()
            expect(page.locator('#panel-setup')).to_be_visible()
            expect(page.locator('#app-header #project')).to_have_value(STATE['project'])
            expect(page.locator('#panel-setup #current-project-path')).to_have_text(STATE['project'])
            expect(page.locator('#current-project-name')).to_have_text('当前项目：project')
            passed.append("project selection in header, path and build configuration in setup stage")

            expect(page.locator("#btn-build")).to_be_disabled()
            expect(page.locator("#btn-use-executable")).to_be_enabled()
            page.locator("#btn-use-executable").click()
            expect(page.locator("#hint")).to_contain_text("已使用匹配程序")
            expect(page.locator('#panel-assembly')).to_be_visible()
            assert not any(name == "toolkit" for name, _ in fixture.requests)
            passed.append("existing executable reuse advances to assembly stage without compiler settings")

            check_existing_runtime(page, fixture, passed)

            page.locator('[data-pipeline-stage="assembly"]').click()
            page.locator('.mode-tab[data-config-mode="new"]').click()
            page.locator('input[name="func"][value="pred"]').check()
            page.locator("#task-list .task").click()
            page.locator("#city-list .city").click()
            page.locator("#job-name").fill("Browser fixture")
            page.locator("#job-name").dispatch_event("change")
            page.locator("#use-existing-schema").check()
            page.locator("#btn-render").click()
            apply = page.locator("#btn-apply-schema")
            expect(apply).to_be_enabled()
            expect(page.locator("#schema-preview-text")).to_contain_text("MapPath")
            passed.append("task/city selection and existing XML path difference preview")
            fixture.runtime = dict(busy=True, phase="preparing", label="Fixture operation", sid=None)
            page.evaluate("refreshRuntimeState()")
            expect(apply).to_be_disabled()
            fixture.runtime = dict(busy=False, phase="idle")
            page.evaluate("refreshRuntimeState()")
            expect(apply).to_be_enabled()
            passed.append("busy then idle preserves a valid preview")
            apply.click()
            expect(page.locator("#hint")).to_contain_text("Fixture recoverable assembly error")
            expect(apply).to_be_enabled()
            apply.click()
            expect(page.locator('#panel-workspace')).to_be_visible()
            expect(page.locator('#params-area [data-tag="CalcRadius"]')).to_be_visible()
            assert fixture.render_count == 2
            passed.append("ordinary apply error allows manual retry, successful assembly opens workspace parameters")

            page.locator("#btn-preflight").click()
            expect(page.locator("#btn-run")).to_be_enabled()
            parameter = page.locator('#params-area [data-tag="CalcRadius"]')
            parameter.fill("1250")
            parameter.press("Tab")
            expect(page.locator("#hint")).to_contain_text("已写入")
            expect(page.locator("#btn-run")).to_be_disabled()
            expect(page.locator("#preflight-report")).to_contain_text("已过期")
            expect(page.locator("#assembly-summary")).to_contain_text("已装配")
            passed.append("successful XML parameter save invalidates preflight and preserves assembly")

            fixture.fail_parameter_once = True
            parameter.fill("1300")
            parameter.press("Tab")
            expect(page.locator("#hint")).to_contain_text("Fixture parameter save failed")
            expect(page.locator("#btn-params-save")).to_be_visible()
            expect(page.locator("#btn-params-discard")).to_be_visible()
            page.locator("#params-search").fill("different filter")
            expect(parameter).to_have_value("1300")
            fixture.fail_parameter_once = False
            page.locator("#btn-params-save").click()
            expect(page.locator("#btn-params-save")).to_be_hidden()
            expect(parameter).to_have_value("1300")
            fixture.fail_parameter_once = True
            parameter.fill("1400")
            parameter.press("Tab")
            expect(page.locator("#btn-params-discard")).to_be_visible()
            page.locator("#btn-params-discard").click()
            expect(page.locator('#params-area [data-tag="CalcRadius"]')).to_have_value("1300")
            fixture.fail_parameter_once = False
            passed.append("failed XML autosave retains draft across filtering, exposes retry and explicit discard")

            fixture.radius = "external-value"
            fixture.xml_revision += 1
            parameter = page.locator('#params-area [data-tag="CalcRadius"]')
            parameter.fill("local-draft")
            parameter.press("Tab")
            expect(page.locator("#hint")).to_contain_text("Fixture XML conflict")
            expect(parameter).to_have_value("local-draft")
            page.locator("#btn-params-save").click()
            expect(page.locator("#hint")).to_contain_text("Fixture XML conflict")
            assert fixture.radius == "external-value"
            page.locator("#btn-params-discard").click()
            expect(page.locator('#params-area [data-tag="CalcRadius"]')).to_have_value("external-value")
            passed.append("external XML edit conflicts on save and retry, keeps local draft until explicit reload")

            page.locator("#tab-btn-csv").click()
            page.locator("#btn-csv-load").click()
            cell = page.locator("#csv-wrap td[contenteditable]").first
            cell.fill("2")
            expect(page.locator("#btn-csv-discard")).to_be_visible()
            expect(page.locator("#badge-csv-dirty")).to_be_visible()
            page.locator('#desk-func-select').select_option('cali')
            expect(page.locator('#desk-func-select')).to_have_value('pred')
            expect(cell).to_have_text("2")
            page.locator("#btn-csv-discard").click()
            expect(page.locator("#csv-wrap td[contenteditable]").first).to_have_text("1")
            expect(page.locator("#btn-csv-discard")).to_be_hidden()
            passed.append("unsaved CSV blocks input change and explicit discard reloads saved content")

            fixture.csv_rows = [["external"], ["2"]]
            fixture.csv_revision += 1
            cell = page.locator("#csv-wrap td[contenteditable]").first
            cell.fill("csv-draft")
            page.once('dialog', lambda dialog: dialog.accept())
            page.locator("#btn-csv-save").click()
            expect(page.locator("#hint")).to_contain_text("Fixture CSV conflict")
            expect(cell).to_have_text("csv-draft")
            expect(page.locator("#btn-csv-discard")).to_be_visible()
            assert fixture.csv_rows[0] == ["external"]
            page.locator("#btn-csv-discard").click()
            expect(page.locator("#csv-wrap td[contenteditable]").first).to_have_text("external")
            passed.append("external CSV edit conflicts and keeps full table draft until explicit reload")

            for count in (2, 1, 0):
                fixture.csv_headers = [["编号"], ["Cell ID"]][:count]
                fixture.csv_revision += 1
                page.locator("#btn-csv-load").click()
                cells = page.locator("#csv-wrap td[contenteditable]")
                expect(cells).to_have_count(2)
                cells.first.fill(f"first-{count}")
                page.once('dialog', lambda dialog: dialog.accept())
                page.locator("#btn-csv-save").click()
                expect(page.locator("#btn-csv-discard")).to_be_hidden()
                assert fixture.csv_rows == [[f"first-{count}"], ["2"]]
                cells.last.fill(f"second-{count}")
                page.once('dialog', lambda dialog: dialog.accept())
                page.locator("#btn-csv-save").click()
                expect(page.locator("#btn-csv-discard")).to_be_hidden()
                assert fixture.csv_rows == [[f"first-{count}"], [f"second-{count}"]]
                fixture.csv_rows = [["external"], ["2"]]
            passed.append("two, one and zero header rows preserve both records and advance revision after each save")

            fixture.csv_editable = False
            page.locator("#btn-csv-load").click()
            expect(page.locator("#csv-wrap td[contenteditable]")).to_have_count(0)
            expect(page.locator("#csv-msg")).to_contain_text("Fixture unknown format")
            saves = sum(name == 'csv_save' for name, _ in fixture.requests)
            page.evaluate("saveCsv()")
            assert sum(name == 'csv_save' for name, _ in fixture.requests) == saves
            passed.append("unknown engineering format is read only in the browser")

            page.locator('#desk-func-select').select_option('commsensing')
            expect(page.locator("#assembly-summary")).to_contain_text("请重新装配")
            expect(page.locator("#btn-run")).to_be_disabled()
            passed.append("function change marks prior assembly stale and blocks run")

            page.locator('#desk-func-select').select_option('predindoor')
            page.locator('#tab-btn-params').click()
            page.evaluate('loadParams()')
            page.locator('#params-search').fill('')
            for tag in ('MaxDeepth', 'MaxReflection', 'MaxDiffraction', 'MaxPenetration',
                        'MaxRayNumber', 'IndoorRxPowerSF', 'IndoorSinrSF'):
                expect(page.locator(f'input[data-tag="{tag}"]')).to_have_value(fixture.indoor_values[tag])
            expect(page.locator('#params-source')).to_contain_text('无需重新编译')
            depth = page.locator('input[data-tag="MaxDeepth"]')
            depth.fill('3')
            depth.press('Tab')
            expect(page.locator('#hint')).to_contain_text('MaxDeepth 已写入')
            assert fixture.indoor_values['MaxDeepth'] == '3'
            assert fixture.indoor_values['IsForcedCalc'] == 'true'
            default = page.locator('button[data-default-tag="MaxDeepth"]')
            expect(default).to_have_attribute('title', re.compile('indoorruntimeschema.xml'))
            page.once('dialog', lambda dialog: dialog.accept())
            default.click()
            expect(page.locator('input[data-tag="MaxDeepth"]')).to_have_value('6')
            passed.append('indoor ray and scaling parameters display, save to XML and restore the indoor sample default')

            expect(page.locator('#indoor-building-panel')).to_be_visible()
            expect(page.locator('#indoor-building-status')).to_contain_text('未开启')
            page.locator('#btn-enable-indoor-building').click()
            expect(page.locator('#indoor-building-status')).to_contain_text('重新编译')
            expect(page.locator('#btn-enable-indoor-building')).to_be_disabled()
            page.locator('#params-search').fill('CalcRadius')
            expect(page.locator('#indoor-building-status')).to_contain_text('已开启')
            page.locator('#btn-indoor-building-build').click()
            expect(page.locator('#panel-setup')).to_be_visible()
            passed.append('indoor export changes source only on click, preserves enabled status across filters and routes to setup for rebuild')

            page.evaluate("toolkit('build')")
            expect(page.locator('#operation-panel')).to_have_attribute('open', '')
            expect(page.locator('#run-connection')).to_have_text('日志已读取完整')
            expect(page.locator('#runtime-status')).to_have_text('平台空闲')
            assert page.evaluate('S.pollTimer === null && !S.runtime.busy && !S.inputTransition')
            page.locator('#build-mode').select_option('release')
            passed.append('finished build drains logs, opens operation drawer, refreshes program state and releases locks')

            job_before_history = page.evaluate('JSON.stringify(S.job)')
            page.locator('[data-pipeline-stage="results"]').click()
            page.locator('[data-history-sid="701"]').click()
            expect(page.locator('#result-status')).to_contain_text('当时：成功')
            expect(page.locator('#result-status')).to_contain_text('当前文件：已变化')
            expect(page.locator('#result-status')).to_have_class('badge unknown')
            expect(page.locator('#btn-open-archive')).to_be_enabled()
            expect(page.locator('#run-connection')).to_have_text('历史日志已读取完整')
            expect(page.locator('#channel-console')).to_contain_text('history line 502')
            assert page.evaluate('JSON.stringify(S.job)') == job_before_history
            passed.append('recent run preserves assembly, separates historical success from overwritten current files, drains all log pages')

            with page.expect_download() as download:
                page.locator('#btn-export-log').click()
            exported = Path(download.value.path()).read_text(encoding='utf-8-sig')
            assert 'history line 0' in exported and 'history line 502' in exported
            assert '日志行数：503' in exported
            page.locator('#btn-open-archive').click()
            expect(page.locator('#hint')).not_to_contain_text('打开失败')
            passed.append('historical export includes all 503 lines and archive folder is available')

            fixture.current_files = 'missing'
            page.locator('#btn-results').click()
            expect(page.locator('#result-status')).to_contain_text('有文件缺失')
            expect(page.locator('#result-files')).to_contain_text('当前输出目录不存在')
            expect(page.locator('#btn-open-archive')).to_be_enabled()
            passed.append('missing current output keeps historical evidence and archive accessible')

            page.locator('[data-history-sid="702"]').click()
            expect(page.locator('#run-connection')).to_have_text('历史日志已读取完整')
            expect(page.locator('#run-status')).to_contain_text('未确认')
            fixture.runtime = dict(busy=True, external=True, phase='running', label='Another instance', sid=999)
            page.evaluate('refreshRuntimeState(true)')
            expect(page.locator('#btn-stop')).to_be_disabled()
            assert page.evaluate('S.sid') == 702
            fixture.runtime = dict(busy=False, phase='idle')
            page.evaluate('refreshRuntimeState()')
            passed.append('interrupted history finishes reading; another instance cannot be cancelled or replace its console')

            page.locator('[data-pipeline-stage="workspace"]').click()
            page.evaluate("document.getElementById('operation-panel').open = false")
            for width, filename in [(1440, "workflow-desktop.png"), (390, "workflow-mobile.png"), (320, "workflow-narrow.png")]:
                page.set_viewport_size(dict(width=width, height=1000))
                page.evaluate("scrollTo(0,0)")
                page.screenshot(path=str(screenshots / filename), full_page=True)
                dimensions = page.evaluate("({width:innerWidth, scroll:document.documentElement.scrollWidth})")
                assert dimensions["scroll"] <= dimensions["width"], dimensions
                passed.append(f"{width}px full page screenshot; no horizontal document overflow")

            page.locator('[data-pipeline-stage="setup"]').click()
            long_project = "C:/fixture/" + "LongProjectName" * 16
            page.evaluate("state => applyProjectState(state)", {**STATE, "project": long_project, "projects": [long_project]})
            for width in (900, 1440):
                page.set_viewport_size(dict(width=width, height=1000))
                label = page.locator('#current-project-name')
                expect(label).to_contain_text('LongProjectName')
                dimensions = label.evaluate("node => ({width:node.clientWidth, scroll:node.scrollWidth})")
                assert dimensions['scroll'] <= dimensions['width'], dimensions
            passed.append("long project names wrap cleanly at tablet and desktop widths")
            assert not errors, errors
            assert not fixture.unknown, fixture.unknown
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
    print(json.dumps(dict(passed=passed, pageerrors=errors,
                          api_endpoints=sorted(set(name for name, _ in fixture.requests))), indent=2))


def check_workbench(confirmed=False, results=False):
    class DeskFixture(Fixture):
        def reply(self, endpoint, body):
            if confirmed and endpoint=='preflight' and getattr(self,'missing_input',False):
                self.requests.append((endpoint,body))
                return dict(ok=False,issues=[dict(severity='error',field='MaxDeepth',path='saved.xml',message='请核对参数')])
            if confirmed and endpoint=='state': return dict(super().reply(endpoint,body),assembly_preview_version=2)
            if confirmed and endpoint=='preview_assembly':
                self.requests.append((endpoint,body)); self.preview=body
                skipped = [dict(path=f'D:\\workspace\\LAB\\Lab1407\\out\\build\\x64-release\\Bin\\file_{i}.dll', action='跳过', reason='保留已有基础文件') for i in range(30)]
                return dict(preview_id='preview-1',files=[*skipped, dict(path='launch.vs.json',action='修改',reason='同步启动项')])
            if confirmed and endpoint=='commit_assembly':
                self.requests.append((endpoint,body))
                assert body['preview_id']=='preview-1' and body.get('request_id')
                if not hasattr(self, 'assembly_reply'):
                    self.assembly_reply = self.activate_runtime(self.preview)
                return self.assembly_reply
            if confirmed and endpoint=='params':
                return dict(super().reply(endpoint,body),edit=dict(edit_id='open',expected_mtime_ns='1'))
            if confirmed and endpoint=='save_edit':
                self.requests.append((endpoint,body))
                if body['edit_id']=='open':
                    return dict(ok=False,code='FILE_CONFLICT',merge=True,versions=dict(opened='6',current='6',draft=body['value']),
                                confirmation=dict(edit_id='confirmed',expected_mtime_ns='2'))
                assert body['edit_id']=='confirmed'
                return super().reply('param_write',dict(schema='saved.xml',tag=body['tag'],value=body['value'],revision='revision-1'))
            if results and endpoint == 'history':
                ids = (705, 704) if getattr(self,'rerun',False) else (704,)
                return dict(runs=[dict(self.run_result(sid), result=dict(verdict='success')) for sid in ids],total=len(ids))
            if results and endpoint == 'results' and body.get('sid'):
                return self.run_result(int(body['sid'][0]))
            if results and endpoint == 'history_compare':
                self.requests.append((endpoint,body))
                assert body['sid']==704 and body['schema']=='saved.xml'
                return dict(ok=True,sid=704,rerun_id='confirmed-review',archive_available=True,
                            changes=[dict(field='PRESET',old='debug',current='release')],
                            parameters=[dict(path='/RuntimeSchema/MaxDeepth[1]',action='changed',old='6',current='9')])
            if results and endpoint == 'open_result_directory':
                self.requests.append((endpoint,body)); assert 'path' not in body
                return dict(ok=True)
            if results and endpoint == 'run' and body.get('history_sid'):
                self.requests.append((endpoint, body))
                assert body['history_sid']==704 and body['rerun_id']=='confirmed-review' and body['schema']=='saved.xml'
                self.rerun=True
                return dict(sid=705,context=self.run_result(705)['context'],runtime=dict(busy=True,phase='running',sid=705))
            if results and endpoint == 'output' and (body.get('sid')==['705'] or (body.get('sid')==['704'] and not self.runtime['busy'])):
                sid=int(body['sid'][0]); report=self.run_result(sid)
                return dict(report, lines=[f'Completed {sid}'],total=1,next_since=1,has_more=False,result=report)
            if endpoint == 'run':
                self.requests.append((endpoint, body))
                self.runtime = dict(busy=True, phase='running', operation='run', sid=704)
                return dict(sid=704, runtime=self.runtime)
            if endpoint == 'output' and body.get('sid') == ['704']:
                since = int(body.get('since', ['0'])[0])
                return dict(lines=[] if since else ['Workbench run started'], total=1, next_since=1,
                            has_more=False, status='running', context=dict(operation='run'))
            return super().reply(endpoint, body)

        def run_result(self,sid):
            metric = dict(region=0,layer=1,metric='RSRP',status='current',valid=sid-700,invalid=1,ratio=(sid-700)/(sid-699),path='RSRP_1.dem')
            return dict(sid=sid,status='done',exit=0,label='Indoor',associated=True,historical=True,verdict='success',
                        context=dict(project=self.project,func='predindoor',schema_name='saved.xml',task_name='actual-A'),
                        dir=f'C:/fixture/outputs/{sid}',exists=True,archive=dict(dir=f'C:/fixture/archive/{sid}'),
                        process=dict(status='exited',exit=0),business=dict(status='usable',metrics=[metric],building=dict(status='old',path='building.txt')))

        def runtime_description(self, schema, raw=None):
            return dict(schema=schema, runtime_name='actual-A', scene='indoor', loadable=True,
                        revision='revision-1', file=f'{self.project}/build/release/Bin/runtimelibrary/{schema}',
                        engineering_file='C:/fixture/external-actual-A/ap.csv', out_dir='C:/fixture/outputs/actual-A')

    fixture = DeskFixture()
    server = ThreadingHTTPServer(('127.0.0.1', 0), partial(Handler, fixture=fixture))
    thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=browser_path(), headless=True)
            page = browser.new_page(viewport={'width': 1440, 'height': 900})
            errors = []; page.on('pageerror', lambda err: errors.append(str(err)))
            page.goto(f'http://127.0.0.1:{server.server_port}')
            expect(page.locator('#panel-assembly')).to_be_visible()
            expect(page.locator('#app-header #project')).to_be_visible()
            page.select_option('#existing-func-select','predindoor')
            page.select_option('#runtime-config-select','saved.xml'); page.click('#btn-runtime-config-use')
            if confirmed:
                details = page.locator('#runtime-config-details')
                expect(details).to_contain_text('launch.vs.json')
                expect(details).to_contain_text('跳过保留（30 项）')
                details_text = details.text_content()
                assert details_text.index('launch.vs.json') < details_text.index('── 跳过保留')
                assert '…' in details_text
                assert details.bounding_box()['height'] <= 270
                assert not [n for n,_ in fixture.requests if n=='commit_assembly']
                def lose_first_reply(route):
                    assert route.fetch().ok
                    route.abort()
                page.route('**/api/commit_assembly', lose_first_reply, times=1)
                page.click('#btn-runtime-config-use')
                expect(page.locator('#runtime-config-status')).to_contain_text('可再次点击确认')
                page.click('#btn-runtime-config-use')
            expect(page.locator('#panel-workspace')).to_be_visible(); expect(page.locator('#app-header #project')).to_be_visible()
            expect(page.locator('#context-task')).to_contain_text('#1')
            expect(page.locator('#desk-resources #desk-history-quicklist')).to_be_visible()
            assert page.locator('#workbench').evaluate('n=>getComputedStyle(n).gridTemplateColumns.split(" ").length') == 3
            page.evaluate('window.originalProject = document.querySelector("#project")')
            editor=page.locator('#params-area input[data-tag="MaxDeepth"]'); expect(editor).to_be_visible()
            if confirmed:
                commits = [body for name, body in fixture.requests if name == 'commit_assembly']
                assert len(commits) == 2 and commits[0] == commits[1]
                assert len([name for name, _ in fixture.requests if name == 'preview_assembly']) == 1
                page.click('#btn-preflight'); expect(page.locator('#btn-run')).to_be_enabled()
                fixture.missing_input=True
            editor.fill('9'); boundary=len(fixture.requests)
            if confirmed:
                expect(page.locator('#preflight-report')).to_have_text('尚未检查当前修改')
                expect(page.locator('#btn-run')).to_be_disabled()
            page.click('[data-pipeline-stage="setup"]'); expect(page.locator('#panel-setup')).to_be_visible()
            page.click('[data-pipeline-stage="workspace"]'); expect(editor).to_have_value('9'); assert page.evaluate('S.xmlDirty')
            assert page.evaluate('originalProject === document.querySelector("#project")')
            assert not [n for n,_ in fixture.requests[boundary:] if n in ('param_write','csv_save','run','toolkit','build_and_run')]
            page.select_option('#project',PROJECT_B); expect(page.locator('#project')).to_have_value(STATE['project'])
            page.click('#btn-params-save')
            if confirmed:
                expect(page.locator('#xml-save-conflict')).to_contain_text('磁盘当前值')
                page.get_by_role('button',name='保留磁盘其他修改，保存此字段').click()
            page.wait_for_function('!S.xmlDirty && !S.parameterWrites')
            if confirmed:
                problem=page.locator('#preflight-report button')
                expect(problem).to_contain_text('MaxDeepth')
                expect(page.locator('#preflight-report')).to_contain_text('1 项错误，0 项警告')
                page.fill('#params-search','找不到的参数'); expect(editor).to_have_count(0)
                problem.click(); expect(editor).to_be_focused()
                fixture.missing_input=False
            page.click('#btn-preflight'); expect(page.locator('#btn-run')).to_be_enabled()
            expect(page.locator('#pipeline-actions #btn-run')).to_be_visible()
            page.click('#btn-run'); expect(page.locator('#context-session')).to_contain_text('#704')
            expect(page.locator('#operation-panel')).to_have_attribute('open','')
            expect(page.locator('#channel-console')).to_contain_text('Workbench run started')
            attachment = page.evaluate('S.consoleAttachment')
            page.click('[data-pipeline-stage="setup"]'); page.click('[data-pipeline-stage="workspace"]')
            assert page.evaluate('[S.sid, S.consoleAttachment]') == [704, attachment]
            assert [body['schema'] for name, body in fixture.requests if name == 'run'] == ['saved.xml']
            batch = "Workbench.receive(703,'build',['OK','warning: 中文','error: <script>'],0,[])"
            page.evaluate(batch); page.evaluate(batch)
            assert page.locator('#desk-line-703-3').count() == 1
            page.select_option('#log-filter','warning'); expect(page.locator('#channel-console')).to_have_text('warning: 中文')
            assert page.evaluate('Workbench.locate(703,3) && document.activeElement.id === "desk-line-703-3"')
            page.select_option('#log-channel','build'); page.select_option('#log-filter','error'); page.fill('#log-keyword','<script>')
            expect(page.locator('#channel-console mark')).to_have_text('<script>'); expect(page.locator('#channel-console')).not_to_contain_text('warning')
            with page.expect_download() as downloaded: page.click('#btn-export-log')
            assert downloaded.value.suggested_filename.endswith('session-703.log')
            assert 'Fixture build complete' in downloaded.value.path().read_text(encoding='utf-8-sig')
            page.select_option('#log-channel','run'); page.select_option('#log-filter','all'); expect(page.locator('#channel-console')).to_contain_text('Workbench run started')
            # Long MSVC compiler warnings stay in console by default; diagnostics fold with middle-ellipsized paths; terminal height is adjustable
            page.evaluate("""() => {
              const diags = Array.from({length: 25}, (_, i) => ({
                file: `D:\\\\workspace\\\\LAB\\\\Lab1407\\\\ThirdPart\\\\include\\\\uplangraphic\\\\GeoXYRect${i}.h`,
                line: 290 + i, log_line: i + 1, severity: 'warning', code: 'C4244',
                message: '“=”: 从“double”转换到“s64”，可能丢失数据'
              }));
              const lines = diags.map(d => `${d.file}(${d.line}): warning ${d.code}: ${d.message}`);
              Workbench.receive(703, 'build', lines, 0, diags);
              diags.forEach(d => addCompilerDiagnostic(703, d));
              document.getElementById('operation-panel').open = true;
            }""")
            expect(page.locator('#diagnostics-drawer')).to_be_visible()
            expect(page.locator('#diagnostics-drawer')).not_to_have_attribute('open', '')
            expect(page.locator('#diagnostics-summary')).to_contain_text('25 项警告')
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            pipe_box = page.locator('#pipeline-bar').bounding_box()
            op_box = page.locator('#operation-panel > summary').bounding_box()
            assert op_box['y'] >= pipe_box['y'] + pipe_box['height'], (pipe_box, op_box)
            page.click('.op-size-btn[data-op-height="180"]')
            compact_h = page.locator('#operation-panel .operation-body').bounding_box()['height']
            page.click('.op-size-btn[data-op-height="520"]')
            large_h = page.locator('#operation-panel .operation-body').bounding_box()['height']
            assert large_h > compact_h + 150, (compact_h, large_h)
            page.click('#diagnostics-summary')
            expect(page.locator('#compiler-diagnostics .diag-jump').first).to_contain_text('…')
            expect(page.locator('#compiler-diagnostics .diag-jump').first).to_contain_text('GeoXYRect0.h:290')
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            page.click('.op-size-btn[data-op-height="300"]')
            page.screenshot(path=str(ROOT / 'docs/superpowers/screenshots/workflow-terminal.png'), full_page=False)
            page.click('#log-wrap'); expect(page.locator('#channel-console')).to_have_class(re.compile('no-wrap'))
            page.click('#log-wrap'); expect(page.locator('#channel-console')).not_to_have_class(re.compile('no-wrap'))
            page.evaluate('clearRuntimeEvidence()'); expect(page.locator('#channel-console')).to_be_empty()
            expect(page.locator('#btn-export-log')).to_be_disabled()
            fixture.runtime = dict(busy=False, phase='idle')
            page.evaluate('sessionStorage.clear()')
            page.reload(); expect(page.locator('#panel-workspace')).to_be_visible(); expect(editor).to_be_visible()
            page.set_viewport_size({'width':390,'height':844})
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            for control in ('#btn-run','#btn-stop','#btn-build-run'): expect(page.locator('#pipeline-actions '+control)).to_be_visible()
            page.locator('[data-pipeline-stage="setup"]').focus(); page.keyboard.press('Enter'); expect(page.locator('#panel-setup')).to_be_visible()
            assert page.evaluate('new Set([...document.querySelectorAll("[id]")].map(n=>n.id)).size === document.querySelectorAll("[id]").length')
            page.reload(); expect(page.locator('#panel-setup')).to_be_visible()
            if results:
                page.set_viewport_size({'width':1440,'height':900}); page.click('[data-pipeline-stage="results"]')
                page.locator('#run-history-list [data-history-sid="704"]').click()
                expect(page.locator('#result-card-title')).to_have_text('室内覆盖预测')
                expect(page.locator('#result-card-body')).to_contain_text('80%')
                page.click('#btn-history-compare'); expect(page.locator('#history-comparison-text')).to_contain_text('MaxDeepth[1]')
                page.once('dialog', lambda dialog: dialog.dismiss()); page.click('#btn-history-rerun')
                assert len([1 for name,_ in fixture.requests if name=='run']) == 1
                page.once('dialog', lambda dialog: dialog.accept()); page.click('#btn-history-rerun')
                expect(page.locator('#channel-console')).to_contain_text('Completed 705')
                page.locator('#run-history-list [data-history-sid="705"]').click()
                expect(page.locator('#result-card-body')).to_contain_text('83.33%')
                with page.expect_response(lambda r: r.url.endswith('/api/open_result_directory')):
                    page.click('#btn-open-archive')
                assert [body['sid'] for name,body in fixture.requests if name=='open_result_directory'] == [705]
                page.locator('#run-history-list [data-history-sid="704"]').click()
                expect(page.locator('#result-card-body')).to_contain_text('80%')
                assert [body.get('history_sid') for name,body in fixture.requests if name=='run'] == [None,704]
            assert not errors, errors
            browser.close()
    finally:
        server.shutdown(); server.server_close(); thread.join()
    print('PASS: historical comparison, cancelled confirmation, rerun and independent result cards' if results else
          'PASS: desktop and mobile unified workbench, shared controls, draft preservation, session logs and export')


if __name__ == "__main__":
    if '--results' in sys.argv: check_workbench(confirmed=True,results=True)
    elif '--workbench' in sys.argv or '--confirmed' in sys.argv: check_workbench(confirmed='--confirmed' in sys.argv)
    else: check()