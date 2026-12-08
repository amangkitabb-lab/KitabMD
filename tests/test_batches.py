import base64
import io
import json
import time
import zipfile
from pathlib import Path

import fitz
import pytest
from fastapi.testclient import TestClient

from jobs import BatchManager, stage_ranges, auto_stages, send_remote_notification


def make_pdf(pages=3):
    doc = fitz.open()
    for i in range(pages):
        page = doc.new_page(width=400,height=550)
        page.insert_text((30,50), 'Sample %s' % (i+1))
    data = doc.tobytes()
    doc.close()
    return data


def stub_converter(pdf_bytes, *, start, end, **kw):
    return {'pages':[{'number':p,'markdown': f'# باب {p}\n\nمتن تجريبي {p}',
            'engine':'Teks PDF','warnings':[],'arabic_ratio':1.0} for p in range(start,end+1)]}


def wait_finished(client, batch, timeout=12):
    limit=time.monotonic()+timeout
    while time.monotonic()<limit:
        r=client.get('/api/batches/'+batch['id'],headers={'X-Batch-Token':batch['token']})
        assert r.status_code==200, r.text
        payload=r.json()
        if payload['status'] in ('completed','partial','failed','cancelled'):
            return payload
        time.sleep(.06)
    pytest.fail('Worker did not finish the batch in time')


def test_stages_two_through_four():
    assert auto_stages(45)==2
    assert auto_stages(210)==3
    assert auto_stages(500)==4
    for stage in ['auto','2','3','4']:
        parts=stage_ranges(500,stage)
        assert 2<=len(parts)<=4
        assert parts[0][0]==1 and parts[-1][-1]==500
        assert sum(end-start+1 for start,end in parts)==500
        assert all(parts[i][1]+1==parts[i+1][0] for i in range(len(parts)-1))
    assert stage_ranges(1,'4')==[(1,1)]


def test_max_500_pages_is_accepted_and_501_rejected(tmp_path):
    from starlette.datastructures import UploadFile
    manager=BatchManager(tmp_path)
    data500=make_pdf(500)
    submitted=manager.submit([UploadFile(file=io.BytesIO(data500),filename='500.pdf')],mode='native')
    assert submitted['total_pages']==500
    status=manager.status(submitted['id'],submitted['token'])
    assert status['documents'][0]['total_stages']==4
    assert status['total_pages']==500
    with pytest.raises(ValueError,match='501 halaman'):
        manager.submit([UploadFile(file=io.BytesIO(make_pdf(501)),filename='501.pdf')])
    assert manager.status(submitted['id'],submitted['token'])['status']=='queued'


def test_21_files_auto_three_waves_and_download(tmp_path,monkeypatch):
    monkeypatch.setenv('DATA_DIR',str(tmp_path))
    import jobs
    monkeypatch.setattr(jobs,'convert',stub_converter)
    from main import app
    with TestClient(app) as client:
        uploads=[('files',(f'kitab_{i:02d}.pdf',make_pdf(3),'application/pdf')) for i in range(21)]
        response=client.post('/api/batches',files=uploads,data={'mode':'native','stages':'auto'})
        assert response.status_code==202, response.text
        batch=response.json()
        assert batch['waves']==3 and batch['total_pages']==63
        assert client.get('/api/batches/'+batch['id']).status_code==404
        assert client.get('/api/batches/'+batch['id'],headers={'X-Batch-Token':'salah'}).status_code==404
        result=wait_finished(client,batch)
        assert result['status']=='completed', result
        assert result['total_waves']==3 and result['processed_pages']==63
        assert result['successful_pages']==63 and result['failed_pages']==0
        assert len(result['documents'])==21
        assert all(d['status']=='completed' and d['total_stages']==2 for d in result['documents'])
        resp=client.get(f"/api/batches/{batch['id']}/download",headers={'X-Batch-Token':batch['token']})
        assert resp.status_code==200, resp.text
        with zipfile.ZipFile(io.BytesIO(resp.content)) as z:
            manifest=json.loads(z.read('manifest.json'))
            assert len(manifest['books'])==21
            content=z.read(manifest['books'][0]['markdown_file']).decode('utf-8')
            assert 'باب 1' in content and 'باب 3' in content and 'Halaman PDF 3' in content
        d=result['documents'][0]
        pg=client.get(f"/api/batches/{batch['id']}/files/{d['id']}/pages/2",headers={'X-Batch-Token':batch['token']})
        assert pg.status_code==200 and 'باب 2' in pg.json()['markdown']
        single=client.get(f"/api/batches/{batch['id']}/files/{d['id']}/download",headers={'X-Batch-Token':batch['token']})
        assert single.status_code==200 and 'باب 3' in single.text
        deleted=client.delete('/api/batches/'+batch['id'],headers={'X-Batch-Token':batch['token']})
        assert deleted.status_code==204
        assert client.get('/api/batches/'+batch['id'],headers={'X-Batch-Token':batch['token']}).status_code==404


def test_partial_result_keeps_other_pages(tmp_path,monkeypatch):
    monkeypatch.setenv('DATA_DIR',str(tmp_path))
    import jobs
    def fail_page(pdf_bytes,*,start,end,**kw):
        if start<=2<=end:
            raise RuntimeError('Halaman gagal dibaca')
        return stub_converter(pdf_bytes,start=start,end=end,**kw)
    monkeypatch.setattr(jobs,'convert',fail_page)
    monkeypatch.setenv('BATCH_CHUNK_PAGES','1')
    from main import app
    with TestClient(app) as client:
        resp=client.post('/api/batches',files=[('files',('simple.pdf',make_pdf(3),'application/pdf'))],data={'mode':'native','stages':'2'})
        assert resp.status_code==202,resp.text
        batch=resp.json()
        result=wait_finished(client,batch)
        assert result['status']=='partial'
        assert result['successful_pages']==2 and result['failed_pages']==1
        resp=client.get(f"/api/batches/{batch['id']}/download",headers={'X-Batch-Token':batch['token']})
        with zipfile.ZipFile(io.BytesIO(resp.content)) as archive:
            manifest=json.loads(archive.read('manifest.json'))
            assert manifest['books'][0]['missing_or_failed_pages']==[2]
            content=archive.read(manifest['books'][0]['markdown_file']).decode('utf-8')
            assert 'belum berhasil dikonversi' in content and 'باب 3' in content


def test_invalid_input_and_cancellation(tmp_path,monkeypatch):
    monkeypatch.setenv('DATA_DIR',str(tmp_path))
    import jobs
    monkeypatch.setattr(jobs,'convert',stub_converter)
    from main import app
    with TestClient(app) as client:
        assert client.post('/api/batches',files=[('files',('x.txt',b'not pdf','text/plain'))]).status_code==400
        assert client.post('/api/batches',files=[('files',('x.pdf',make_pdf(1),'application/pdf'))],data={'stages':'5'}).status_code==400
        assert client.post('/api/batches',files=[('files',('x.pdf',make_pdf(1),'application/pdf'))],data={'notify_email':'x@example.com'}).status_code==400
        resp=client.post('/api/batches',files=[('files',('x.pdf',make_pdf(12),'application/pdf'))],data={'mode':'native'})
        batch=resp.json()
        cancelled=client.post(f"/api/batches/{batch['id']}/cancel",headers={'X-Batch-Token':batch['token']})
        assert cancelled.status_code==200
        assert cancelled.json()['status'] in ('cancelled','cancel_requested','completed')


def test_notifications_over_https(monkeypatch):
    import jobs
    from requests import Response
    calls=[]
    def stub_post(url,**kwargs):
        calls.append((url,kwargs))
        response=Response();response.status_code=200
        response._content=b'{"ok":true}'
        return response
    monkeypatch.setattr(jobs.requests,'post',stub_post)
    monkeypatch.setenv('RESEND_API_KEY','resend-key')
    monkeypatch.setenv('NOTIFY_FROM_EMAIL','noreply@example.com')
    monkeypatch.setenv('NOTIFY_TO_EMAIL','user@example.com')
    monkeypatch.setenv('TELEGRAM_BOT_TOKEN','telegram-secret')
    status,error=send_remote_notification({'id':'abc123','notify_email':'user@example.com','notify_telegram':'12345678'},'completed',10,42,0)
    assert status=='sent' and not error
    assert len(calls)==2
    assert calls[0][0]=='https://api.resend.com/emails'
    assert calls[1][0].startswith('https://api.telegram.org/bot')


def test_worker_restart_resumes_saved_pages(tmp_path,monkeypatch):
    import jobs
    monkeypatch.setattr(jobs,'convert',stub_converter)
    from starlette.datastructures import UploadFile
    mgr=BatchManager(tmp_path)
    batch=mgr.submit([UploadFile(file=io.BytesIO(make_pdf(4)),filename='resume.pdf')],mode='native')
    d=mgr.status(batch['id'],batch['token'])['documents'][0]
    mgr._store_pages(d['id'],[{'number':1,'markdown':'AWAL ASLI','engine':'Teks PDF','warnings':[],'arabic_ratio':1}])
    mgr._update("UPDATE batches SET status='processing' WHERE id=?",(batch['id'],))
    mgr2=BatchManager(tmp_path)
    mgr2.start()
    try:
        deadline=time.monotonic()+5
        while time.monotonic()<deadline:
            s=mgr2.status(batch['id'],batch['token'])
            if s['status']=='completed':break
            time.sleep(.05)
        assert s['status']=='completed'
        assert s['processed_pages']==4
        assert mgr2.page(batch['id'],batch['token'],d['id'],1)['markdown']=='AWAL ASLI'
    finally:
        mgr2.stop()
