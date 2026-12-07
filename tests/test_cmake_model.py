import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'scripts'), str(ROOT/'platform/backend')]
import cmake_model as model
from project_workflow import describe_build
import preflight
import core


class BuildModelTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name)
        self.build = self.project/'build'
        self.reply = self.build/'.cmake/api/v1/reply'
        self.exe = self.build/'Bin/engine.exe'
        self.env = dict(PROJECT_DIR=str(self.project), BUILD_SUBDIR='build', PRESET='local', EXE_NAME='old.exe')
        self.json(self.project/'CMakePresets.json', {'version': 3, 'configurePresets': [dict(name='local',
            generator='Ninja', binaryDir='${sourceDir}/build', cacheVariables={'CMAKE_BUILD_TYPE': 'Debug'})]})

    def json(self, path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value), encoding='utf-8')

    def fixture(self, paths=('Bin/engine.exe',), multi=False):
        self.exe.parent.mkdir(parents=True, exist_ok=True)
        self.exe.write_bytes(b'program')
        targets = []
        for i, path in enumerate(paths):
            name = f'target{i}'
            ref = dict(name=name, jsonFile=f'{name}.json')
            self.json(self.reply/ref['jsonFile'], dict(name=name, type='EXECUTABLE', artifacts=[dict(path=path)],
                      compileGroups=[dict(defines=[dict(define='INDOOR=1')])]))
            targets.append(ref)
        configs = [dict(name='Debug', targets=targets)]
        if multi:
            configs.insert(0, dict(name='Release', targets=[]))
        self.json(self.reply/'model.json', dict(kind='codemodel', version={'major': 2}, configurations=configs,
                  paths=dict(build=str(self.build), source=str(self.project))))
        self.json(self.reply/'index-1.json', dict(reply={'codemodel-v2': dict(jsonFile='model.json')}))

    def status(self):
        return describe_build(self.env)

    def test_read_only_and_legacy_bin(self):
        self.assertEqual(self.status()['build_state'], 'missing')
        self.assertFalse(self.build.exists())
        self.exe.parent.mkdir(parents=True)
        self.exe.touch()
        s = self.status()
        self.assertEqual((s['built'], s['build_state'], s['is_build_stale']), (True, 'unknown', None))
        self.assertFalse((self.build/'.cmake').exists())

    def test_multi_configuration_target_and_preflight(self):
        self.fixture(multi=True)
        (self.exe.parent/'old.exe').touch()
        s = self.status()
        self.assertEqual((s['target'], Path(s['exe_path']), s['defines']), ('target0', self.exe, ['INDOOR=1']))
        report = preflight.check_run(self.env, 'missing.xml', 'pred', '1')
        self.assertEqual(Path(report['context']['exe']), self.exe)
        self.assertFalse(any(i['field'] == 'EXE_NAME' for i in report['issues']))

    def test_ambiguous_unsafe_and_nonstandard_artifacts(self):
        for paths in [('Bin/a.exe','Bin/b.exe'), ('../outside.exe',), ('other/engine.exe',)]:
            with self.subTest(paths=paths):
                self.fixture(paths)
                s = self.status()
                self.assertFalse(s['built'])
                self.assertFalse(s['quick_run_supported'])
                self.assertTrue(any(i['field'] == 'EXE_NAME' for i in preflight.check_run(self.env, 'missing.xml', 'pred', '1')['issues']))

    def test_release_uses_its_own_configuration(self):
        self.fixture(multi=True)
        presets = self.project/'CMakePresets.json'
        data = json.loads(presets.read_text())
        data['configurePresets'][0]['cacheVariables']['CMAKE_BUILD_TYPE'] = 'Release'
        self.json(presets, data)
        file = self.reply/'model.json'
        data = json.loads(file.read_text())
        data['configurations'][0]['targets'] = [dict(name='release', jsonFile='release.json')]
        self.json(file, data)
        self.json(self.reply/'release.json', dict(name='release', type='EXECUTABLE', artifacts=[dict(path='Bin/release.exe')]))
        exe = self.exe.parent/'release.exe'
        exe.touch()
        s = self.status()
        self.assertEqual((s['selected_mode'], s['target'], Path(s['exe_path'])), ('release', 'release', exe))

    def test_invalid_newer_index_never_uses_old_reply(self):
        self.fixture()
        self.json(self.reply/'index-2.json', dict(reply={'codemodel-v2': dict(jsonFile='../bad.json')}))
        self.assertEqual(self.status()['build_state'], 'unknown')
        self.assertFalse(self.status()['built'])

    def test_completed_build_tracks_input_and_artifact_changes(self):
        self.fixture()
        before = model.begin_build(self.env)
        self.assertTrue((self.build/'.cmake/api/v1/query/codemodel-v2').is_file())
        model.finish_build(self.env, before, 0, False)
        self.assertEqual(self.status()['build_state'], 'ready')
        self.exe.write_bytes(b'replaced program')
        self.assertEqual(self.status()['build_state'], 'unknown')
        before = model.begin_build(self.env)
        src = self.project/'Propagation/Frame/src/PathLossofIndoorEngine.cpp'
        src.parent.mkdir(parents=True)
        src.write_text('enabled')
        model.finish_build(self.env, before, 0, False)
        self.assertEqual(self.status()['build_state'], 'stale')
        for rc, cancelled in [(1, False), (0, True)]:
            before = model.begin_build(self.env)
            model.finish_build(self.env, before, rc, cancelled)
            self.assertEqual(self.status()['build_state'], 'stale')

    def test_managed_runner_marks_attempt_before_start_and_records_completion(self):
        self.fixture()
        self.env.update(CMAKE='cmake', NINJA='ninja', VCVARS='vcvars')
        with patch.object(core, 'load_env', return_value=self.env), patch.object(core.RUNTIME, 'acquire_resources'), \
                patch.object(core, 'write_snapshot', return_value='snapshot'), patch.object(core.RUNNER, 'start', return_value=13) as start:
            sid, _ = core.start_toolkit('build')
            self.assertEqual(sid, 13)
            self.assertEqual(self.status()['build_state'], 'stale')
            finish = start.call_args.kwargs['finalize']
            self.assertEqual(finish({}, None, [], 0)['verdict'], 'success')
            self.assertEqual(self.status()['build_state'], 'ready')
            src = self.project/model.SOURCE
            src.parent.mkdir(parents=True)
            src.write_text('enabled')
            self.assertEqual(self.status()['build_state'], 'stale')

    def test_explicit_selection_survives_rebuild(self):
        from project_workflow import prepare_build
        self.fixture(('Bin/helper.exe', 'Bin/engine.exe'))
        (self.exe.parent/'helper.exe').touch()
        self.env['EXE_NAME'] = 'helper.exe'
        self.assertEqual(self.status()['target'], 'target0')
        self.assertEqual(prepare_build(self.env, 'local')['EXE_NAME'], 'helper.exe')

    def test_error_index_invalidates_older_successful_reply(self):
        self.fixture()
        self.json(self.reply/'error-2.json', {})
        self.assertFalse(self.status()['built'])

    def test_preset_switch_and_directory_mismatch(self):
        self.fixture()
        before = model.begin_build(self.env)
        model.finish_build(self.env, before, 0, False)
        self.env['PRESET'] = 'different'
        self.assertNotEqual(self.status()['build_state'], 'ready')
        self.env.update(PRESET='local', BUILD_SUBDIR='../outside')
        with self.assertRaises(ValueError):
            model.begin_build(self.env)

    @unittest.skipUnless(os.environ.get('LISHUTTLE_TEST_CMAKE') or shutil.which('cmake'), '需要 CMake')
    def test_real_cmake_executable(self):
        cmake = os.environ.get('LISHUTTLE_TEST_CMAKE') or shutil.which('cmake')
        (self.project/'main.c').write_text('#include <stdio.h>\nint main(void){puts("model OK"); return 0;}')
        (self.project/'CMakeLists.txt').write_text('cmake_minimum_required(VERSION 3.20)\nproject(sample C)\n'
            'set(CMAKE_RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/Bin")\nadd_executable(engine main.c)\n')
        before = model.begin_build(self.env)
        for args in [('--preset','local'), ('--build',str(self.build))]:
            run = subprocess.run([cmake, *args], cwd=self.project, capture_output=True, text=True, errors='replace')
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        model.finish_build(self.env, before, 0, False)
        status = self.status()
        self.assertEqual(status['build_state'], 'ready')
        report = preflight.check_run(self.env, 'missing.xml', 'pred', '1')
        self.assertEqual(Path(report['context']['exe']), Path(status['exe_path']))
        self.assertEqual(subprocess.check_output([report['context']['exe']], cwd=report['context']['bin_dir']).strip(), b'model OK')
