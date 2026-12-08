import io
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import fitz
import pytest
from fastapi.testclient import TestClient
from unittest.mock import Mock

from converter import (TextBlock, _order_blocks, arabic_ratio, convert, extract_blocks,
                       heading_depth, inspect_pdf, native_to_markdown, norm_text,
                       ocr_mistral_pages, ocr_text_to_markdown)
from main import app


def sample_pdf(page_count=2):
    doc=fitz.open()
    for idx in range(page_count):
        page=doc.new_page(width=595,height=842)
        # Text layer has plenty of letters, even when no Arabic font is used.
        for n in range(7):
            page.insert_text((60,100+n*30), f"A readable book, page {idx+1}: This is meaningful text in a paragraph for testing extraction.", fontsize=11)
    pdf=doc.tobytes()
    doc.close()
    return pdf


def test_normalization_and_headings():
    assert norm_text(' ﻻ ـ كِتَاب ', remove_tatweel=True) == 'لا كِتَاب'
    assert heading_depth('باب الصلاة') == 2
    assert heading_depth('فصل بيان ') == 3
    assert heading_depth('هذه مسألة يستدل عليها بكلام طويل ' * 5) is None
    assert arabic_ratio('هذا كتاب عربي') > .95
    assert arabic_ratio('This is Latin') == 0


def test_ocr_markdown_does_not_invent_text():
    sample='باب الصلاة\n\nهذا كلام عربي\nوهذه جملة أخرى\n\n ١٢ \n'
    result=ocr_text_to_markdown(sample)
    assert '## باب الصلاة' in result
    assert 'هذا كلام عربي وهذه جملة أخرى' in result
    assert '١٢' not in result


def test_rtl_columns_order():
    b=[TextBlock('Left text '+('x'*80),30,120,270,160,12),
       TextBlock('Right text '+('y'*80),320,120,560,160,12),
       TextBlock('Left text '+('z'*80),30,180,270,230,12),
       TextBlock('Right text '+('p'*80),320,180,560,230,12)]
    ordered=_order_blocks(b,595,genre='turath')
    assert ordered[0].text.startswith('Right')
    assert ordered[1].text.startswith('Right')
    assert ordered[2].text.startswith('Left')


def test_inspect_and_native_convert():
    pdf=sample_pdf()
    info=inspect_pdf(pdf)
    assert info['pages']==2 and info['sample_text_pages']==2
    result=convert(pdf, start=1,end=2,mode='native')
    assert result['converted']==2
    assert 'A readable book' in result['pages'][0]['markdown']
    assert result['pages'][0]['engine']=='Teks PDF'


def test_limits_and_bad_file():
    with pytest.raises(ValueError,match='valid'):
        inspect_pdf(b'NOT PDF')
    with pytest.raises(ValueError,match='Rentang'):
        convert(sample_pdf(),start=0,end=1)
    with pytest.raises(ValueError,match='Jenis'):
        convert(sample_pdf(),start=1,end=1,genre='wrong')


def test_ai_subsets_and_mappings(monkeypatch):
    doc=fitz.open(stream=sample_pdf(4),filetype='pdf')
    calls=[]
    def fake_post(url,headers,json,timeout):
        calls.append((url,headers,json))
        class R:
            ok=True
            def json(self):
                return {"pages":[{"markdown":"## باب الاختبار"},{"markdown":"هذا نص عربي"}]}
        return R()
    monkeypatch.setattr('converter.requests.post',fake_post)
    result=ocr_mistral_pages(doc,[1,3],'secret123')
    assert [r.number for r in result]==[2,4]
    assert result[0].markdown=='## باب الاختبار'
    assert 'secret123' not in str(result)
    assert calls[0][2]['model']=='mistral-ocr-latest'
    assert calls[0][2]['document']['document_url'].startswith('data:application/pdf;base64,')
    doc.close()


def test_api_and_zip_export():
    client=TestClient(app)
    assert client.get('/api/health').status_code==200
    p=sample_pdf()
    resp=client.post('/api/inspect',files={'file':('test.pdf',p,'application/pdf')})
    assert resp.status_code==200 and resp.json()['pages']==2
    resp=client.post('/api/convert',files={'file':('test.pdf',p,'application/pdf')},
        data={'start':'1','end':'2','genre':'modern','mode':'native'})
    assert resp.status_code==200,resp.text
    assert resp.json()['pages'][0]['markdown']
    z=client.post('/api/export/zip',json={'filename':'Arabic-Kitab.pdf',
        'pages':[{'number':1,'markdown':'## باب الصلاة'},{'number':2,'markdown':'المسألة الثانية'}],
        'metadata':{'mode':'native'}})
    assert z.status_code==200
    import zipfile
    with zipfile.ZipFile(io.BytesIO(z.content)) as archive:
        assert 'halaman_0001.md' in archive.namelist()
        assert 'باب الصلاة' in archive.read('halaman_0001.md').decode()
        assert json.loads(archive.read('manifest.json'))['pages']==[1,2]


def test_mistral_failure_no_credentials(monkeypatch):
    doc=fitz.open(stream=sample_pdf(1),filetype='pdf')
    with pytest.raises(ValueError,match='API'):
        ocr_mistral_pages(doc,[0],'')
    doc.close()


def test_real_arabic_two_column_fixture():
    pdf = (Path(__file__).resolve().parents[1]/'demo/contoh_kitab_arab_digital.pdf').read_bytes()
    result=convert(pdf,start=1,end=1,mode='native',genre='turath')
    markdown=result['pages'][0]['markdown']
    assert markdown.startswith('# كتاب التجربة')
    assert '## باب الطهارة' in markdown
    assert 'هذا مثال تعليمي لا يقتبس من كتاب معروف. المقصود' in markdown
    assert '### الحواشي والتعليقات' in markdown
    assert markdown.index('هذا مثال') < markdown.index('فصل في النصوص')
    assert '### هذا مثال' not in markdown


def test_real_arabic_scan_fixture():
    from converter import tesseract_installed
    if not tesseract_installed():
        pytest.skip('Tesseract Arabic language is not installed in this environment')
    pdf=(Path(__file__).resolve().parents[1]/'demo/contoh_kitab_arab_scan.pdf').read_bytes()
    result=convert(pdf,start=1,end=1,mode='auto',genre='turath')
    assert result['pages'][0]['engine']=='OCR Arab lokal'
    assert result['pages'][0]['arabic_ratio'] > .8
    assert len(result['pages'][0]['markdown']) > 100


def test_render_page_endpoint():
    client=TestClient(app)
    pdf=sample_pdf(2)
    r=client.post('/api/render-page',files={'file':('test.pdf',pdf,'application/pdf')},data={'page':'2'})
    assert r.status_code==200 and r.content.startswith(b'\x89PNG')
    r=client.post('/api/render-page',files={'file':('test.pdf',pdf,'application/pdf')},data={'page':'4'})
    assert r.status_code==400
