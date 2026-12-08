"""Regression coverage for Gmail, per-book actions, and consent-based local folder access."""
import io
import json
import os
import smtplib
import threading
import time
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.datastructures import UploadFile

import jobs
import main
from jobs import BatchManager
from tests.test_batches import make_pdf, stub_converter, wait_finished


def upload(contents, name='s.pdf'):
    return UploadFile(file=io.BytesIO(contents),filename=name)


def test_gmail_smtp_tls_password_with_spaces(monkeypatch):
    monkeypatch.setenv('NOTIFY_TO_EMAIL','owner@gmail.com')
    monkeypatch.setenv('SMTP_USER','owner@gmail.com')
    monkeypatch.setenv('SMTP_APP_PASSWORD','abcd efgh ijkl mnop')
    monkeypatch.setenv('EMAIL_PROVIDER','smtp')
    monkeypatch.setenv('SMTP_PORT','587')
    seen=[]
    class FakeSMTP:
        def __init__(self,host,port,timeout):seen.append(('connect',host,port,timeout))
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def ehlo(self):pass
        def starttls(self,**kwargs):assert kwargs['context']
        def login(self,user,pw):seen.append(('login',user,pw))
        def send_message(self,msg):seen.append(('send',msg['To']))
    monkeypatch.setattr(jobs.smtplib,'SMTP',FakeSMTP)
    jobs._send_email('owner@gmail.com','Uji','tes')
    assert ('login','owner@gmail.com','abcdefghijklmnop') in seen
    assert ('send','owner@gmail.com') in seen


def test_gmail_smtp_465_ssl(monkeypatch):
    monkeypatch.setenv('NOTIFY_TO_EMAIL','owner@gmail.com')
    monkeypatch.setenv('SMTP_USER','owner@gmail.com')
    monkeypatch.setenv('SMTP_APP_PASSWORD','abcdefghijklmnop')
    monkeypatch.setenv('EMAIL_PROVIDER','smtp')
    monkeypatch.setenv('SMTP_PORT','465')
    seen=[]
    class FakeSSL:
        def __init__(self,host,port,timeout,context):
            assert context
            seen.append((host,port))
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def login(self,*args):pass
        def send_message(self,msg):seen.append(msg['To'])
    monkeypatch.setattr(jobs.smtplib,'SMTP_SSL',FakeSSL)
    jobs._send_email('owner@gmail.com','Uji','tes')
    assert ('smtp.gmail.com',465) in seen and 'owner@gmail.com' in seen


def test_gmail_diagnostic_safe_no_secrets(monkeypatch):
    exc=smtplib.SMTPAuthenticationError(535,b'bad password SECRET-APP-PASSWORD')
    text=jobs.safe_email_error(exc)
    assert 'App Password' in text and 'SECRET' not in text
    monkeypatch.setenv('NOTIFY_TO_EMAIL','owner@gmail.com')
    monkeypatch.setenv('SMTP_USER','owner@gmail.com')
    monkeypatch.setenv('SMTP_APP_PASSWORD','secret-app-password')
    monkeypatch.setenv('EMAIL_PROVIDER','smtp')
    with TestClient(main.app) as client:
        response=client.get('/api/notifications/status')
        assert response.status_code==200
        assert response.json()['recipient']=='ow***@gmail.com'
        assert 'secret-app-password' not in response.text


def test_gmail_retry_does_not_reprocess(tmp_path,monkeypatch):
    monkeypatch.setenv('NOTIFY_TO_EMAIL','owner@gmail.com')
    monkeypatch.setenv('SMTP_USER','owner@gmail.com')
    monkeypatch.setenv('SMTP_APP_PASSWORD','abcdefghijklmnop')
    monkeypatch.setenv('EMAIL_PROVIDER','smtp')
    monkeypatch.setattr(jobs,'convert',stub_converter)
    monkeypatch.setenv('DATA_DIR',str(tmp_path))
    monkeypatch.setenv('DESKTOP_NOTIFY','0')
    attempts=[]
    monkeypatch.setattr(jobs,'_send_email',lambda to,subject,body:attempts.append((to,subject,body)))
    with TestClient(main.app) as client:
        created=client.post('/api/batches',files=[('files',('s.pdf',make_pdf(1),'application/pdf'))],data={'mode':'native'})
        assert created.status_code==202
        result=wait_finished(client,created.json())
        original=client.get('/api/batches/'+created.json()['id'],headers={'X-Batch-Token':created.json()['token']}).json()
        assert original['processed_pages']==1
        resp=client.post(f"/api/batches/{created.json()['id']}/notifications/retry",headers={'X-Batch-Token':created.json()['token']})
        assert resp.status_code==200
        assert len(attempts)>=2 and all(a[0]=='owner@gmail.com' for a in attempts)
        after=client.get('/api/batches/'+created.json()['id'],headers={'X-Batch-Token':created.json()['token']}).json()
        assert after['processed_pages']==1 and after['successful_pages']==1


def test_delete_one_completed_book_other_stays_in_zip(tmp_path,monkeypatch):
    monkeypatch.setattr(jobs,'convert',stub_converter)
    monkeypatch.setenv('DATA_DIR',str(tmp_path))
    with TestClient(main.app) as client:
        c=client.post('/api/batches',files=[('files',('hapus.pdf',make_pdf(2),'application/pdf')),
                                          ('files',('tetap.pdf',make_pdf(3),'application/pdf'))],data={'mode':'native'})
        assert c.status_code==202,c.text
        b=c.json();result=wait_finished(client,b)
        assert result['status']=='completed' and result['files']==2
        first=result['documents'][0]
        deleted=client.delete(f"/api/batches/{b['id']}/files/{first['id']}",headers={'X-Batch-Token':b['token']})
        assert deleted.status_code==200,deleted.text
        body=deleted.json()
        assert body['files']==1 and body['total_pages']==3
        assert [x['filename'] for x in body['documents']]==['tetap.pdf']
        assert client.get(f"/api/batches/{b['id']}/files/{first['id']}/download",headers={'X-Batch-Token':b['token']}).status_code==404
        output=client.get(f"/api/batches/{b['id']}/download",headers={'X-Batch-Token':b['token']})
        with zipfile.ZipFile(io.BytesIO(output.content)) as z:
            m=json.loads(z.read('manifest.json'))
            assert [x['source'] for x in m['books']]==['tetap.pdf']
        assert not Path(tmp_path/'batches'/b['id']/'01.pdf').exists()


def test_retry_single_book_preserves_other_document_and_changes_mode(tmp_path,monkeypatch):
    mgr=BatchManager(tmp_path)
    b=mgr.submit([upload(make_pdf(2),'a.pdf'), upload(make_pdf(2),'b.pdf')],mode='native')
    d=mgr.status(b['id'],b['token'])['documents']
    mgr._store_pages(d[0]['id'],[{'number':1,'markdown':'TETAP ASLI','engine':'Native','warnings':[],'arabic_ratio':1}])
    mgr._store_pages(d[1]['id'],[{'number':1,'markdown':'GAGAL LAMA','engine':'Native','warnings':[],'arabic_ratio':1}])
    mgr._update("UPDATE batches SET status='partial' WHERE id=?",(b['id'],))
    result=mgr.retry_document(b['id'],b['token'],d[1]['id'],mode='precision',all_pages=True)
    assert result['status']=='queued'
    assert mgr.page(b['id'],b['token'],d[0]['id'],1)['markdown']=='TETAP ASLI'
    with pytest.raises(LookupError):mgr.page(b['id'],b['token'],d[1]['id'],1)
    with mgr.db() as conn:
        assert conn.execute('SELECT mode_override FROM documents WHERE id=?',(d[1]['id'],)).fetchone()[0]=='precision'


def test_delete_queued_book_remains_removed_after_worker(tmp_path,monkeypatch):
    monkeypatch.setattr(jobs,'convert',stub_converter)
    mgr=BatchManager(tmp_path)
    b=mgr.submit([upload(make_pdf(2),'skip.pdf'),upload(make_pdf(2),'keep.pdf')],mode='native')
    doomed=mgr.status(b['id'],b['token'])['documents'][0]
    mgr.remove_document(b['id'],b['token'],doomed['id'])
    mgr.start()
    try:
        deadline=time.monotonic()+8
        while time.monotonic()<deadline:
            result=mgr.status(b['id'],b['token'])
            if result['status'] in jobs.FINAL:break
            time.sleep(.05)
        assert result['status']=='completed',result
        assert [d['filename'] for d in result['documents']]==['keep.pdf']
        assert result['total_pages']==2 and result['successful_pages']==2
    finally:mgr.stop()


def test_local_folder_import_permissions_and_dedup(tmp_path,monkeypatch):
    folder=tmp_path/'kitab yang diizinkan';folder.mkdir()
    (folder/'satu.pdf').write_bytes(make_pdf(1))
    (folder/'dua.PDF').write_bytes(make_pdf(1))
    (folder/'bukan.txt').write_text('ignored')
    outside=tmp_path/'outside.pdf';outside.write_bytes(make_pdf(1))
    (folder/'symlink.pdf').symlink_to(outside)
    monkeypatch.setenv('LOCAL_FOLDER_ENABLED','1')
    monkeypatch.setenv('LOCAL_PDF_FOLDER',str(folder))
    monkeypatch.setenv('LOCAL_FOLDER_AUTO_IMPORT','0')
    monkeypatch.setenv('LOCAL_FOLDER_MIN_AGE_SECONDS','0')
    monkeypatch.setenv('DATA_DIR',str(tmp_path/'data'))
    monkeypatch.setattr(jobs,'convert',stub_converter)
    with TestClient(main.app) as client:
        status=client.get('/api/local-folder/status')
        assert status.status_code==200,status.text
        assert status.json()['available']==2,status.text
        assert client.post('/api/local-folder/import').status_code==403  # required local header
        imported=client.post('/api/local-folder/import',headers={'X-KitabMD-Local':'1'})
        assert imported.status_code==202,imported.text
        assert imported.json()['files']==2
        completed=wait_finished(client,imported.json())
        assert completed['status']=='completed' and completed['files']==2
        ids=client.get('/api/local-folder/jobs',headers={'X-KitabMD-Local':'1'})
        assert ids.status_code==200
        assert ids.json()['jobs'][0]['id']==imported.json()['id']
        second=client.post('/api/local-folder/import',headers={'X-KitabMD-Local':'1'})
        assert second.status_code==202 and second.json()['files']==0
        remote=TestClient(main.app,base_url='http://other.example')
        assert remote.get('/api/local-folder/status').status_code==403


def test_auto_folder_import_opt_in(tmp_path,monkeypatch):
    folder=tmp_path/'mybooks';folder.mkdir()
    (folder/'intro.pdf').write_bytes(make_pdf(1))
    monkeypatch.setenv('LOCAL_FOLDER_ENABLED','1')
    monkeypatch.setenv('LOCAL_PDF_FOLDER',str(folder))
    monkeypatch.setenv('LOCAL_FOLDER_AUTO_IMPORT','1')
    monkeypatch.setenv('LOCAL_FOLDER_MIN_AGE_SECONDS','0')
    monkeypatch.setenv('DATA_DIR',str(tmp_path/'db'))
    def fake_process(data,pages,*,on_result,**kw):
        for num in pages:
            on_result({'number':num,'markdown':'متن','engine':'fake','warnings':[],'arabic_ratio':1},True)
    monkeypatch.setattr(jobs,'process_pages',fake_process)
    mgr=BatchManager(tmp_path/'db')
    mgr.start()
    try:
        deadline=time.monotonic()+10
        while time.monotonic()<deadline:
            found=mgr.local_folder.jobs()['jobs']
            if found:
                status=mgr.status(found[0]['id'],found[0]['token'])
                if status['status']=='completed':break
            time.sleep(.1)
        assert found and status['status']=='completed'
        assert status['successful_pages']==1
    finally:mgr.stop()


def test_automatic_email_retry_until_sent_without_processing_pages(tmp_path,monkeypatch):
    monkeypatch.setenv('NOTIFY_TO_EMAIL','owner@gmail.com')
    monkeypatch.setenv('SMTP_USER','owner@gmail.com')
    monkeypatch.setenv('SMTP_APP_PASSWORD','1234567890abcdef')
    monkeypatch.setenv('EMAIL_PROVIDER','smtp')
    mgr=BatchManager(tmp_path)
    b=mgr.submit([upload(make_pdf(2),'book.pdf')],mode='native')
    doc=mgr.status(b['id'],b['token'])['documents'][0]
    mgr._store_pages(doc['id'],[{'number':1,'markdown':'TERSIM PAN','engine':'Teks','warnings':[], 'arabic_ratio':1}])
    mgr._update("""UPDATE batches SET status='partial',notification_status='failed',
        notification_error='email: unavailable',email_attempts=1,next_email_retry_at='2000-01-01T00:00:00+00:00'
        WHERE id=?""",(b['id'],))
    deliveries=[]
    def fake_send(to,subject,content):deliveries.append((to,subject,content))
    monkeypatch.setattr(jobs,'_send_email',fake_send)
    mgr._retry_due_email()
    with mgr.db() as conn:
        row=conn.execute('SELECT notification_status,email_attempts,next_email_retry_at FROM batches WHERE id=?',(b['id'],)).fetchone()
        assert row['notification_status']=='sent' and row['email_attempts']==2
        assert row['next_email_retry_at'] is None
    assert len(deliveries)==1
    assert mgr.page(b['id'],b['token'],doc['id'],1)['markdown']=='TERSIM PAN'
    mgr._retry_due_email()
    assert len(deliveries)==1  # No duplicate after success.


def test_delete_document_while_ocr_in_flight(tmp_path,monkeypatch):
    started=threading.Event()
    release=threading.Event()
    first=[True]
    def slow_pages(data,pages,*,on_result,**kw):
        if first[0]:
            first[0]=False
            started.set()
            assert release.wait(timeout=8)
        for number in pages:
            on_result({'number':number,'markdown':'متن','engine':'test','warnings':[], 'arabic_ratio':1},True)
    monkeypatch.setattr(jobs,'process_pages',slow_pages)
    mgr=BatchManager(tmp_path)
    b=mgr.submit([upload(make_pdf(2),'drop.pdf'),upload(make_pdf(2),'keep.pdf')],mode='auto')
    target=mgr.status(b['id'],b['token'])['documents'][0]
    mgr.start()
    try:
        assert started.wait(timeout=8)
        changed=mgr.remove_document(b['id'],b['token'],target['id'])
        assert changed['files']==1
        release.set()
        deadline=time.monotonic()+10
        while time.monotonic()<deadline:
            current=mgr.status(b['id'],b['token'])
            if current['status'] in jobs.FINAL:break
            time.sleep(.05)
        assert current['status']=='completed',current
        assert current['total_pages']==2 and current['successful_pages']==2
        assert [d['filename'] for d in current['documents']]==['keep.pdf']
        with pytest.raises(LookupError):mgr.page(b['id'],b['token'],target['id'],1)
    finally:
        release.set();mgr.stop()
