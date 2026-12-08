import io
import os
import time
import threading
from pathlib import Path

import fitz
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

import jobs
import turbo


def test_worker_count_clamped():
    assert turbo.worker_count('0') == 1
    assert turbo.worker_count('100') == 4
    assert turbo.worker_count('2') == 2
    assert 1 <= turbo.worker_count('auto') <= 3


def test_ink_projection_has_margin_but_not_standard():
    img=Image.new('L',(600,800),'white')
    draw=ImageDraw.Draw(img)
    for y in range(140,710,17):
        draw.rectangle((235,y,440,y+5),fill=10)
        draw.rectangle((485,y,570,y+5),fill=10)
    detected=turbo._scan_gutters(img)
    assert detected['hasyiyah'] and detected['right_gutter'] is not None,detected
    simple=Image.new('L',(600,800),'white')
    d=ImageDraw.Draw(simple)
    for y in range(140,710,17):
        d.rectangle((140,y,450,y+6),fill=10)
    detected=turbo._scan_gutters(simple)
    assert not detected['hasyiyah'],detected


def test_native_pdf_uses_quick_extraction():
    sample=Path(__file__).parent.parent/'demo/contoh_kitab_arab_digital.pdf'
    result=turbo.process_page(sample.read_bytes(),1,profile='smart',genre='auto')
    assert 'كتاب' in result['markdown']
    assert 'Teks PDF' in result['engine']


def test_scanned_pdf_ocr_arabic():
    if not turbo.tesseract_installed():
        pytest.skip('Arabic Tesseract data missing in test environment')
    sample=Path(__file__).parent.parent/'demo/contoh_kitab_arab_scan.pdf'
    result=turbo.process_page(sample.read_bytes(),1,profile='fast',genre='modern')
    assert result['number']==1
    assert 'OCR Arab' in result['engine']
    assert len(result['markdown'])>15,repr(result)
    assert result['arabic_ratio']>0.4,result


def test_parallel_checkpoints_each_page(monkeypatch):
    seen=[]
    lock=threading.Lock()
    def fake_process(data,number,**kw):
        time.sleep(.12)
        with lock: seen.append(threading.get_ident())
        return {'number':number,'markdown':f'باب {number}', 'engine':'fast', 'warnings':[], 'arabic_ratio':1}
    monkeypatch.setattr(turbo,'process_page',fake_process)
    checkpoints=[]
    start=time.monotonic()
    results=turbo.process_pages(b'PDF',[1,2,3,4],workers=2,
        on_result=lambda result,ok: checkpoints.append((result['number'],ok)))
    elapsed=time.monotonic()-start
    assert len(set(seen))==2
    assert elapsed < .45,(elapsed,checkpoints)
    assert len(results)==len(checkpoints)==4
    assert all(ok for _,ok in checkpoints)


def test_error_on_one_page_does_not_drop_other_pages(monkeypatch):
    def fake_process(data,number,**kw):
        if number==2:raise RuntimeError('halaman tidak terbaca')
        return {'number':number,'markdown':'متن', 'engine':'ok','warnings':[], 'arabic_ratio':1}
    monkeypatch.setattr(turbo,'process_page',fake_process)
    checkpoints=[]
    result=turbo.process_pages(b'PDF',[1,2,3],workers=2,on_result=lambda data,ok:checkpoints.append((data['number'],ok)))
    assert len(result)==3
    assert sorted(checkpoints)==[(1,True),(2,False),(3,True)]


def test_batch_auto_uses_parallel_engine_and_checkpoints(tmp_path,monkeypatch):
    import tests.test_batches as old
    def fake_turbo(pdf_bytes,numbers,*,on_result,**kwargs):
        for p in numbers:
            on_result({'number':p,'markdown':'متن تجريبي','engine':'Turbo',
                'warnings':[],'arabic_ratio':1},True)
        return []
    monkeypatch.setattr(jobs,'process_pages',fake_turbo)
    monkeypatch.setenv('DATA_DIR',str(tmp_path))
    from main import app
    with TestClient(app) as client:
        response=client.post('/api/batches',files=[('files',('tes.pdf',old.make_pdf(3),'application/pdf'))],
                             data={'mode':'auto','stages':'2'})
        assert response.status_code==202,response.text
        response=old.wait_finished(client,response.json())
        assert response['status']=='completed' and response['successful_pages']==3


def test_server_requires_password_when_remote(monkeypatch,tmp_path):
    monkeypatch.setenv('REQUIRE_AUTH','1')
    monkeypatch.delenv('APP_PASSWORD',raising=False)
    monkeypatch.setenv('DATA_DIR',str(tmp_path))
    from main import app
    with TestClient(app) as client:
        assert client.get('/api/health').status_code==200
        assert client.get('/api/config').status_code==503
        monkeypatch.setenv('APP_PASSWORD','testing-super-long-password')
        assert client.get('/api/config').status_code==401
        assert client.get('/api/config',auth=('kitabmd','testing-super-long-password')).status_code==200


def test_owner_email_only_and_auto_default(monkeypatch,tmp_path):
    monkeypatch.setenv('NOTIFY_TO_EMAIL','owner@example.com')
    monkeypatch.setenv('SMTP_USER','owner@example.com')
    monkeypatch.setenv('SMTP_APP_PASSWORD','fake-app-password')
    mgr=jobs.BatchManager(tmp_path)
    from starlette.datastructures import UploadFile
    import tests.test_batches as old
    with pytest.raises(ValueError,match='pemilik'):
        mgr.submit([UploadFile(file=io.BytesIO(old.make_pdf(1)),filename='a.pdf')],
                   notify_email='stranger@example.com')
    result=mgr.submit([UploadFile(file=io.BytesIO(old.make_pdf(1)),filename='a.pdf')],mode='native')
    assert mgr._authorized(result['id'],result['token'])['notify_email']=='owner@example.com'


def test_gmail_smtp_notification(monkeypatch):
    monkeypatch.setenv('NOTIFY_TO_EMAIL','owner@example.com')
    monkeypatch.setenv('SMTP_USER','owner@example.com')
    monkeypatch.setenv('SMTP_APP_PASSWORD','app-password')
    monkeypatch.delenv('RESEND_API_KEY',raising=False)
    records=[]
    class FakeSMTP:
        def __init__(self,host,port,timeout):records.append((host,port,timeout))
        def __enter__(self):return self
        def __exit__(self,*a):pass
        def ehlo(self):pass
        def starttls(self,**kwargs):assert kwargs.get('context') is not None
        def login(self,user,pw): records.append(('login',user,pw))
        def send_message(self,msg): records.append(('send',msg['To'],msg['Subject']))
    monkeypatch.setattr(jobs.smtplib,'SMTP',FakeSMTP)
    status,error=jobs.send_remote_notification({'id':'abcdef','notify_email':'owner@example.com',
         'notify_telegram':''},'completed',2,100,0)
    assert status=='sent' and not error
    assert ('send','owner@example.com','KitabMD: semua konversi selesai') in records


def test_retry_only_failed_pages_and_keeps_good(tmp_path,monkeypatch):
    import tests.test_batches as old
    from starlette.datastructures import UploadFile
    mgr=jobs.BatchManager(tmp_path)
    batch=mgr.submit([UploadFile(file=io.BytesIO(old.make_pdf(3)),filename='s.pdf')],mode='native')
    did=mgr.status(batch['id'],batch['token'])['documents'][0]['id']
    mgr._store_pages(did,[{'number':1,'markdown':'ASLI TETAP','engine':'Teks','arabic_ratio':1,'warnings':[]}])
    mgr._store_pages(did,[{'number':2,'markdown':'','engine':'Gagal','arabic_ratio':0,'warnings':[]}],success=0)
    mgr._store_pages(did,[{'number':3,'markdown':'baik','engine':'Teks','arabic_ratio':1,'warnings':[]}])
    mgr._update("UPDATE batches SET status='partial' WHERE id=?",(batch['id'],))
    renewed=mgr.retry_failed(batch['id'],batch['token'])
    assert renewed['status']=='queued' and renewed['processed_pages']==2
    assert mgr.page(batch['id'],batch['token'],did,1)['markdown']=='ASLI TETAP'
    with pytest.raises(LookupError): mgr.page(batch['id'],batch['token'],did,2)


def test_notification_test_endpoint(monkeypatch,tmp_path):
    monkeypatch.setenv('DATA_DIR',str(tmp_path))
    monkeypatch.setenv('NOTIFY_TO_EMAIL','owner@example.com')
    monkeypatch.setenv('SMTP_USER','owner@example.com')
    monkeypatch.setenv('SMTP_APP_PASSWORD','pass')
    sent=[]
    monkeypatch.setattr(jobs,'_send_email',lambda recipient,title,content:sent.append((recipient,title)))
    import main
    monkeypatch.setattr(main,'NOTIFY_TEST_AT',0.)
    with TestClient(main.app) as client:
        first=client.post('/api/notifications/test')
        assert first.status_code==200,first.text
        assert first.json()['sent']==['email']
        assert sent[0][0]=='owner@example.com'
        assert client.post('/api/notifications/test').status_code==429


def test_real_http_batch_arabic_digital_and_scan(tmp_path,monkeypatch):
    """Actual FastAPI -> SQLite worker -> PyMuPDF/Tesseract -> ZIP, no stubs."""
    if not turbo.tesseract_installed():
        pytest.skip('Arabic OCR language is required')
    import zipfile,json
    from tests.test_batches import wait_finished
    monkeypatch.setenv('DATA_DIR',str(tmp_path))
    from main import app
    demo=Path(__file__).parent.parent/'demo'
    uploads=[('files',('digital.pdf',(demo/'contoh_kitab_arab_digital.pdf').read_bytes(),'application/pdf')),
             ('files',('scan.pdf',(demo/'contoh_kitab_arab_scan.pdf').read_bytes(),'application/pdf'))]
    with TestClient(app) as client:
        started=client.post('/api/batches',files=uploads,data={'mode':'auto','stages':'2'})
        assert started.status_code==202,started.text
        job=wait_finished(client,started.json(),timeout=35)
        assert job['status']=='completed',job
        assert job['processed_pages']==2 and job['successful_pages']==2
        response=client.get('/api/batches/'+started.json()['id']+'/download',
                       headers={'X-Batch-Token':started.json()['token']})
        assert response.status_code==200
        with zipfile.ZipFile(io.BytesIO(response.content)) as z:
            manifest=json.loads(z.read('manifest.json'))
            assert len(manifest['books'])==2
            for item in manifest['books']:
                content=z.read(item['markdown_file']).decode('utf-8')
                assert 'Halaman PDF 1' in content and len(content)>100
                assert any('\u0600'<=c<='\u06ff' for c in content)
