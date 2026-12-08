import base64
from fastapi.testclient import TestClient

from main import app, CONVERT_LOCK


def test_public_web_login_optional(monkeypatch):
    client = TestClient(app)
    monkeypatch.setenv('APP_PASSWORD', 'test-password-123')
    assert client.get('/api/health').status_code == 200
    assert client.get('/').status_code == 401
    auth = base64.b64encode(b'kitabmd:test-password-123').decode('ascii')
    assert client.get('/', headers={'Authorization': f'Basic {auth}'}).status_code == 200
    assert client.get('/api/config', headers={'Authorization': f'Basic {auth}'}).status_code == 200
    monkeypatch.delenv('APP_PASSWORD', raising=False)
    assert client.get('/').status_code == 200


def test_conversion_limits_and_lock():
    client = TestClient(app)
    assert client.get('/api/config').status_code == 200
    from test_converter import sample_pdf
    assert CONVERT_LOCK.acquire(blocking=False)
    try:
        r = client.post('/api/convert', files={'file': ('x.pdf', sample_pdf(1), 'application/pdf')},
                        data={'start':'1','end':'1','mode':'native'})
        assert r.status_code == 429
    finally:
        CONVERT_LOCK.release()
