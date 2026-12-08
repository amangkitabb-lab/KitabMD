from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_dockerfile_includes_all_backend_modules():
    content = (ROOT / 'Dockerfile').read_text(encoding='utf-8')
    assert 'main.py jobs.py' in content
    assert 'converter.py' in content
    assert 'COPY static /app/static' in content


def test_deployment_has_runtime_entrypoints_and_server_health_indicator():
    for relative in ('main.py', 'jobs.py', 'converter.py', 'render.yaml', 'Dockerfile',
                     'static/index.html', 'static/app.js', 'static/style.css'):
        assert (ROOT / relative).is_file()
    assert 'id="serverStatus"' in (ROOT / 'static/index.html').read_text()
    assert 'id="batchModeSelect"' in (ROOT / 'static/index.html').read_text()
