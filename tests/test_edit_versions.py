from pathlib import Path
import os
import sys
import tempfile
import unittest
sys.path[:0]=[str(Path(__file__).resolve().parents[1]/'platform/backend'),str(Path(__file__).resolve().parents[1]/'scripts')]
import edit_versions as edits

class EditVersions(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/'job.xml'; self.old=b'<RuntimeSchema><A>1</A><B>2</B></RuntimeSchema>'; self.path.write_bytes(self.old)
    def opened(self,mode='xml',**opts):
        return edits.opened('project',self.path,self.path.read_bytes(),self.path.stat().st_mtime_ns,mode,opts)
    def test_three_versions_recheck_confirmation_and_preserve_other_xml_edits(self):
        ticket=self.opened(); req=dict(ticket,tag='A',value='8'); st=self.path.stat()
        self.path.write_bytes(self.old.replace(b'>2<',b'>3<')); os.utime(self.path,ns=(st.st_atime_ns,st.st_mtime_ns))
        r=edits.save('project',req); self.assertEqual(r['code'],'FILE_CONFLICT'); self.assertTrue(r['merge']); self.assertEqual(r['versions']['draft'],'8')
        self.path.write_bytes(self.old.replace(b'>1<',b'>4<')); req.update(r['confirmation']); r=edits.save('project',req)
        self.assertEqual(r['code'],'FILE_CONFLICT'); self.assertFalse(r['merge']); req.update(r['confirmation']); result=edits.save('project',req)
        self.assertTrue(result['ok']); self.assertIn(b'>8<',self.path.read_bytes()); self.assertIn(b'>4<',Path(str(self.path)+'.bak').read_bytes())
    def test_confirmed_default_must_still_match_sample(self):
        from unittest.mock import patch
        ticket = self.opened()
        request = dict(ticket, tag='A', use_default=True, default_preview=dict(source='sample.xml', value='3'))
        with patch('core.thirdpart_defaults', return_value={'A':dict(source='sample.xml', value='4', available=True)}):
            with self.assertRaisesRegex(ValueError, '默认值已变化'):
                edits.save('project', request)
            self.assertEqual(self.path.read_bytes(), self.old)
            request['default_preview']['value'] = '4'
            self.assertTrue(edits.save('project', request)['ok'])
            self.assertIn(b'<A>4</A>', self.path.read_bytes())

    def test_csv_conflict_never_overwrites_changed_rows(self):
        self.path=self.path.with_suffix('.csv'); self.path.write_bytes(b'id,val\r\na,1\r\n'); ticket=self.opened('csv',headers=[['id','val']],encoding='utf-8',newline='\r\n')
        self.path.write_bytes(b'id,val\r\nb,2\r\n'); r=edits.save('project',dict(ticket,rows=[['a','7']]))
        self.assertEqual(r['code'],'FILE_CONFLICT'); self.assertNotIn('confirmation',r); self.assertIn('a,7',r['versions']['draft']); self.assertIn(b'b,2',self.path.read_bytes())
    def test_expired_edit_cannot_write(self):
        with self.assertRaises(ValueError): edits.save('project',dict(edit_id='expired',tag='A',value='3'))
        self.assertEqual(self.path.read_bytes(),self.old)
    def test_csv_bulk_keeps_encoding_and_header_and_checks_format(self):
        self.path=self.path.with_suffix('.csv'); raw='编号,值\r\n甲,1\r\n'.encode('gb18030'); self.path.write_bytes(raw)
        fmt=Path(self.tmp.name)/'cellformat.xml'; fmt.write_bytes(b'format-A')
        ticket=self.opened('csv',headers=[['编号','值']],encoding='gb18030',newline='\r\n',format_path=fmt,format_bytes=b'format-A',columns={'Power':1})
        result=edits.save('project',dict(ticket,column='Power',value='9'))
        self.assertTrue(result['ok']); self.assertEqual(self.path.read_bytes(),'编号,值\r\n甲,9\r\n'.encode('gb18030'))
        self.assertEqual(Path(str(self.path)+'.bak').read_bytes(),raw)
        fmt.write_bytes(b'format-B'); result=edits.save('project',dict(result['edit'],rows=[['甲','3']]))
        self.assertEqual(result['code'],'FILE_CONFLICT'); self.assertNotIn('confirmation',result)

    def test_xml_merge_keeps_independent_disk_edit(self):
        ticket=self.opened(); self.path.write_bytes(self.old.replace(b'>2<',b'>3<'))
        draft=dict(tag='A',value='9'); r=edits.save('project',dict(ticket,**draft))
        self.assertTrue(r['merge']); result=edits.save('project',dict(r['confirmation'],**draft)); self.assertTrue(result['ok'])
        self.assertEqual(self.path.read_bytes(),b'<RuntimeSchema><A>9</A><B>3</B></RuntimeSchema>')

    def test_edit_cannot_be_used_for_another_project_or_confirmation_value(self):
        ticket=self.opened(); draft=dict(tag='A',value='8')
        with self.assertRaises(ValueError): edits.save('other',dict(ticket,**draft))
        self.path.write_bytes(self.old.replace(b'>1<',b'>3<')); r=edits.save('project',dict(ticket,**draft))
        with self.assertRaises(ValueError): edits.save('project',dict(r['confirmation'],tag='B',value='9'))
    def test_real_editor_reads_issue_numbers_for_xml_and_csv(self):
        import core
        from unittest.mock import patch
        from server import Api
        env={'PROJECT_DIR':str(self.path.parent),'BUILD_SUBDIR':'out','GONGCAN_ROOT':str(self.path.parent)}
        project=Api._assembly_key(env)
        with patch.object(core,'load_env',return_value=env), patch.object(core,'schema_path',return_value=str(self.path)):
            path,doc=core.read_schema_document('job.xml',project)
            self.assertEqual(doc['revision'],doc['edit']['edit_id']); self.assertEqual(edits.current_xml(project,doc['edit']['edit_id'],path)['values']['A'],'1')
            r=Api.save_edit.__wrapped__(dict(doc['edit'],tag='A',value='7')); self.assertTrue(r.get('ok'),r)
            p=self.path.with_suffix('.csv'); p.write_bytes(b'CellId,Antenna\r\n1,a\r\n')
            grid=Api.csv_get({'path':[str(p)],'edit':['1']}); self.assertIn('edit',grid,grid)
            result=Api.save_edit.__wrapped__(dict(grid['edit'],rows=[['2','b']]))
            self.assertTrue(result.get('ok'),result); self.assertEqual(p.read_bytes(),b'CellId,Antenna\r\n2,b\r\n')
