"""Exercise the production CSV editor against a temporary 50,000-row file."""
from functools import partial
from http.server import ThreadingHTTPServer
from pathlib import Path
import tempfile
import threading

from workflow_browser_check import ROOT, Handler, browser_path, sync_playwright, expect
import core
import edit_versions


def check(folder):
    path = folder / 'cells.csv'
    headers = '小区ID,经度\r\nCell ID,Longitude\r\n'
    original = (headers + ''.join(f'站{i},0\r\n' for i in range(50000))).encode('gb18030')
    path.write_bytes(original)

    class GridApi:
        def reply(self, endpoint, body):
            if endpoint == 'csv': return core.read_csv_grid(path, edit_project='A')
            if endpoint == 'save_edit':
                try: return edit_versions.save('A', body)
                except (ValueError, OSError) as exc: return dict(ok=False, error=str(exc))
            raise AssertionError(endpoint)

    source = (ROOT/'platform/frontend/index.html').read_text(encoding='utf-8')
    editor = source[source.index('<details id="csv-editor"'):].split('</details>', 1)[0] + '</details>'
    html = '<meta charset="utf-8"><link rel="stylesheet" href="/style.css">' + editor + '''
    <script>const $=id=>document.getElementById(id), S={confirmedAssembly:true};
    const esc=v=>v.replaceAll('&','&amp;').replaceAll('<','&lt;');
    function refreshWorkflow(){} function workflowContentChanged(){} function toast(msg){$('csv-msg').textContent=msg;}</script>
    <script src="/api-client.js"></script><script src="/editors.js"></script>
    <script>$('csv-editor').open=true;$('tab-csv').style.display='block';
    $('csv-path').add(new Option('cells.csv','cells.csv'));$('btn-csv-load').onclick=loadCsv;
    $('btn-csv-save').onclick=saveCsv;$('btn-csv-col').onclick=setColumn;</script>'''
    server = ThreadingHTTPServer(('127.0.0.1', 0), partial(Handler, fixture=GridApi()))
    thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=browser_path(), headless=True)
            page = browser.new_page(viewport={'width': 1080,'height': 720}); errors = []
            page.on('pageerror', lambda exc: errors.append(str(exc)))
            page.route('**/grid-check', lambda route: route.fulfill(content_type='text/html; charset=utf-8',body=html))
            page.goto(f'http://127.0.0.1:{server.server_port}/grid-check'); page.click('#btn-csv-load')
            wrap = page.locator('#csv-wrap'); expect(wrap.locator('tr[data-i="0"]')).to_be_visible()
            counts = []
            def cell(row):
                wrap.evaluate('(el,r)=>{el.scrollTop=r*28}',row)
                td = wrap.locator(f'tr[data-i="{row}"] td[data-col="1"]'); expect(td).to_be_visible()
                count = wrap.locator('tr[data-i]').count(); counts.append(count)
                assert count <= wrap.evaluate('e=>3*Math.ceil(e.clientHeight/28)'), count
                return td
            for i, value in ((0,'180'),(25000,'-180'),(49999,'25')): cell(i).fill(value)
            middle = cell(25000); middle.focus(); wrap.evaluate('e=>{e.scrollTop+=28}')
            page.evaluate('new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))')
            expect(middle).to_be_focused()
            for i, value in ((0,'180'),(25000,'-180'),(49999,'25')): expect(cell(i)).to_have_text(value)
            cell(0).fill('181'); expect(cell(0)).to_have_attribute('aria-invalid','true')
            page.click('#btn-csv-save'); assert path.read_bytes() == original
            cell(0).fill('180')
            dialogs = []
            def preview(button, accept):
                def answer(dialog):
                    dialogs.append(dialog.message)
                    dialog.accept() if accept else dialog.dismiss()
                page.once('dialog',answer); page.click(button)
            preview('#btn-csv-save',False); assert '3 行' in dialogs[-1] and '经度' in dialogs[-1]
            assert path.read_bytes() == original
            history = folder/'.lishuttle-history'; history.write_text('occupied')
            preview('#btn-csv-save',True); page.wait_for_function('!csvWriting'); expect(cell(25000)).to_have_text('-180')
            assert path.read_bytes() == original; history.unlink()
            preview('#btn-csv-save',True); expect(page.locator('#btn-csv-discard')).to_be_hidden()
            sparse = (headers + ''.join(f'站{i},{ {0:180,25000:-180,49999:25}.get(i,0)}\r\n' for i in range(50000))).encode('gb18030')
            assert path.read_bytes() == sparse
            page.fill('#csv-col','Longitude'); page.fill('#csv-val','99'); preview('#btn-csv-col',True)
            page.wait_for_function('!csvWriting'); assert '50000 行' in dialogs[-1] and '180 → 99' in dialogs[-1]
            assert path.read_bytes() == (headers + ''.join(f'站{i},99\r\n' for i in range(50000))).encode('gb18030')
            assert sorted(p.read_bytes() for p in history.glob('cells.csv.*.bak')) == sorted([original,sparse])
            assert not errors, errors
            print(f'PASS: 50000 CSV rows, maximum {max(counts)} rendered rows, sparse and whole-column writes, two backups')
            browser.close()
    finally:
        server.shutdown(); server.server_close(); thread.join()


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as directory: check(Path(directory))
