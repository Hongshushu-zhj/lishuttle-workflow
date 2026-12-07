"""Independent regression checks for editor dependency revisions."""
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'platform/backend'))
import core
from server import Api


class EditorIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.csv = self.root / 'cells.csv'
        self.csv.write_bytes(b'Cell ID,CalcRadius\r\na,100\r\nb,200\r\n')
        self.schema = self.root / 'build/Bin/runtimelibrary/job.xml'
        self.schema.parent.mkdir(parents=True)
        self.schema.write_text('<RuntimeSchema><EngineeringFilePath>' + self.csv.as_posix() +
            '</EngineeringFilePath><DefaultCalcRadius>800</DefaultCalcRadius><Actual>12</Actual></RuntimeSchema>',
            encoding='utf-8')
        self.format = self.schema.parent.parent / 'cellformat.xml'
        self.format.write_text('<TableFormat><HeaderLines>1</HeaderLines>'
            '<CellId>A</CellId><CalcRadius>B</CalcRadius></TableFormat>', encoding='utf-8')
        env = dict(PROJECT_DIR=self.root.as_posix(), BUILD_SUBDIR='build', CONFIG_SRC='config')
        patcher = patch.object(core, 'load_env', return_value=env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_radius_source_switch_during_csv_preparation_does_not_write_old_csv(self):
        source = core.radius_source('job.xml')
        before = self.csv.read_bytes()
        read_grid = core.read_csv_grid
        reads = 0

        def switch_source(*args, **kwargs):
            nonlocal reads
            grid = read_grid(*args, **kwargs)
            reads += 1
            if reads == 2:
                self.schema.write_text(self.schema.read_text(encoding='utf-8').replace('cells.csv', 'other.csv'),
                                       encoding='utf-8')
            return grid

        with patch.object(core, 'read_csv_grid', side_effect=switch_source):
            result = Api.param_write(dict(schema='job.xml', tag='DefaultCalcRadius', value='300',
                revision=source['schema_revision'], source_revision=source['revision'],
                format_revision=source['format_revision']))
        self.assertEqual(result.get('code'), 'FILE_CONFLICT', result)
        self.assertEqual(self.csv.read_bytes(), before)
        self.assertFalse(Path(str(self.csv) + '.bak').exists())

    def test_format_switch_during_csv_preparation_does_not_save_using_old_layout(self):
        grid = Api.csv_get(dict(path=[str(self.csv)], schema=['job.xml']))
        before = self.csv.read_bytes()
        read_grid = core.read_csv_grid

        def switch_layout(*args, **kwargs):
            result = read_grid(*args, **kwargs)
            self.format.write_text('<TableFormat><HeaderLines>0</HeaderLines>'
                '<CellId>A</CellId><CalcRadius>C</CalcRadius></TableFormat>', encoding='utf-8')
            return result

        with patch.object(core, 'read_csv_grid', side_effect=switch_layout):
            result = Api.csv_column(dict(path=str(self.csv), schema='job.xml', column='CalcRadius', value='300',
                revision=grid['revision'], format_revision=grid['format_revision']))
        self.assertEqual(result.get('code'), 'FILE_CONFLICT', result)
        self.assertEqual(self.csv.read_bytes(), before)
        self.assertFalse(Path(str(self.csv) + '.bak').exists())

    def test_param_write_retains_values_in_success_response(self):
        revision = core.read_schema_document('job.xml')[1]['revision']
        result = Api.param_write(dict(schema='job.xml', tag='Actual', value='13', revision=revision))
        self.assertTrue(result['ok'], result)
        self.assertEqual(result.get('values', {}).get('Actual'), '13')

    def test_xml_success_revision_describes_committed_bytes_even_if_file_changes_after_save(self):
        original = self.schema.read_bytes()
        expected = original.replace(b'<Actual>12</Actual>', b'<Actual>13</Actual>')
        atomic_write = core.atomic_write

        def external_edit_after_save(*args, **kwargs):
            revision = atomic_write(*args, **kwargs)
            self.schema.write_bytes(expected.replace(b'<Actual>13</Actual>', b'<Actual>99</Actual>'))
            return revision

        with patch.object(core, 'atomic_write', side_effect=external_edit_after_save):
            result = Api.param_write(dict(schema='job.xml', tag='Actual', value='13',
                revision=hashlib.sha256(original).hexdigest()))
        self.assertTrue(result['ok'], result)
        self.assertEqual(result['revision'], hashlib.sha256(expected).hexdigest())
        self.assertNotEqual(result['revision'], core.file_revision(self.schema))

    def test_csv_success_revision_describes_committed_bytes_even_if_file_changes_after_save(self):
        grid = Api.csv_get(dict(path=[str(self.csv)], schema=['job.xml']))
        expected = b'Cell ID,CalcRadius\r\na,300\r\nb,300\r\n'
        atomic_write = core.atomic_write

        def external_edit_after_save(*args, **kwargs):
            revision = atomic_write(*args, **kwargs)
            self.csv.write_bytes(b'Cell ID,CalcRadius\r\na,999\r\n')
            return revision

        with patch.object(core, 'atomic_write', side_effect=external_edit_after_save):
            result = Api.csv_column(dict(path=str(self.csv), schema='job.xml', column='CalcRadius', value='300',
                revision=grid['revision'], format_revision=grid['format_revision']))
        self.assertTrue(result['ok'], result)
        self.assertEqual(result['revision'], hashlib.sha256(expected).hexdigest())
        self.assertNotEqual(result['revision'], core.file_revision(self.csv))


class CsvEditTests(unittest.TestCase):
    def test_validate_preserve_records_and_timestamp_backups(self):
        from edit_versions import save
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'cells.csv'
            original = '"小区ID",经度\r\n"Cell ID",Longitude\r\n"甲\r\n站",119\n乙,120'.encode('gb18030')
            path.write_bytes(original)
            grid = core.read_csv_grid(path, edit_project='A')
            with self.assertRaisesRegex(ValueError, '经度'):
                save('A', dict(grid['edit'], column='Longitude', value='181'))
            self.assertEqual(path.read_bytes(), original)
            rows = [grid['rows'][0], ['乙','121']]
            first = save('A', dict(grid['edit'],rows=rows))
            after = path.read_bytes()
            self.assertEqual(after, original[:-3]+b'121')
            save('A', dict(first['edit'],column='Longitude',value='180'))
            backups = list((path.parent/'.lishuttle-history').glob('cells.csv.*.bak'))
            self.assertCountEqual([p.read_bytes() for p in backups],[original,after])
            self.assertFalse(path.read_bytes().endswith(b'\n'))

    def test_legacy_grid_and_column_preserve_records_and_validate(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'cells.csv'
            raw = b'Cell ID,Latitude\r\n"a",-90\nb,0'; path.write_bytes(raw)
            grid = core.read_csv_grid(path,edit_project='A'); grid['original'] = raw
            with patch.object(core,'read_csv_grid',return_value=grid), patch.object(core,'atomic_write') as publish:
                with self.assertRaisesRegex(ValueError,'纬度'):
                    core.set_csv_column(path,'Latitude','91')
                publish.assert_not_called()
                self.assertFalse(core.save_csv_grid(path,['Cell ID','x'],[],grid['rows'],header_rows=[['Cell ID','x']])[0])
                self.assertTrue(core.save_csv_grid(path,grid['header_zh'],[],[['a','-90'],['b','45']],header_rows=grid['header_rows'])[0])
                self.assertEqual(publish.call_args.args[1],raw[:-1]+b'45')
                self.assertTrue(core.set_csv_column(path,'Latitude','-90')[0])
                self.assertEqual(publish.call_args.args[1],raw[:-1]+b'-90')

    def test_disk_readonly_and_bom(self):
        from edit_versions import save
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'cells.csv'
            original = 'Cell ID,Latitude\r\n\r\n"中",20'.encode('utf-8-sig'); path.write_bytes(original)
            grid = core.read_csv_grid(path,edit_project='A')
            request = dict(grid['edit'], changes=[dict(row=1,column=1,value='-90')])
            path.chmod(0o444)
            try:
                self.assertFalse(core.read_csv_grid(path,edit_project='A')['editable'])
                with self.assertRaisesRegex(ValueError,'只读'): save('A',request)
                self.assertEqual(path.read_bytes(),original)
            finally: path.chmod(0o666)
            self.assertTrue(save('A',request)['ok'])
            self.assertEqual(path.read_bytes(),'Cell ID,Latitude\r\n\r\n中,-90'.encode('utf-8-sig'))

    def test_backup_failure_leaves_original_and_draft_reusable(self):
        from edit_versions import save
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'cells.csv'; original=b'Cell ID,Latitude\na,20\n'; path.write_bytes(original)
            grid = core.read_csv_grid(path,edit_project='A'); request=dict(grid['edit'],column='Latitude',value='90')
            blocked = path.parent/'.lishuttle-history'; blocked.write_text('occupied')
            with self.assertRaises(OSError): save('A',request)
            self.assertEqual(path.read_bytes(),original)
            blocked.unlink(); self.assertTrue(save('A',request)['ok'])

if __name__ == '__main__':
    unittest.main()
