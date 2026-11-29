import ast
import inspect
import json
import re
import threading
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest
import studio

ROOT = Path(__file__).resolve().parents[1]
UUID = '11111111-1111-1111-1111-111111111111'


def routes(method):
    """Read the actual dispatcher, resolving its route constants and regexes."""
    tree = ast.parse(textwrap.dedent(inspect.getsource(getattr(studio.StudioHandler, 'do_' + method))))
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    literals = {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value.startswith('/api/')}
    values = [getattr(studio, n) for n in names if hasattr(studio, n)]
    return literals | {v for v in values if isinstance(v, str) and v.startswith('/api/')}, [v for v in values if isinstance(v, re.Pattern)]


def has_route(method, path):
    literals, patterns = routes(method)
    return path in literals or any(p.fullmatch(path) for p in patterns)


def test_literal_fetch_urls_have_backend_routes():
    calls = []
    for file in (ROOT / 'web').glob('*.js'):
        text = file.read_text(encoding='utf-8')
        for match in re.finditer(r'''\bfetch\s*\(\s*([\x27\x22`])(/api/[^\x27\x22`]+)\1''', text):
            path = match.group(2).split('?')[0]
            path = re.sub(r'\$\{[^}]*job_id[^}]*\}', UUID, path)
            path = re.sub(r'\$\{act\}', 'run', path)
            calls.append((file.name, path))
    assert calls, 'No literal API fetch calls found: parser needs updating'
    assert [(f, p) for f, p in calls if not any(has_route(m, p) for m in ('GET', 'POST', 'PUT'))] == []


@pytest.mark.parametrize('method,path', [
    ('GET', '/api/auto-production/jobs'), ('POST', '/api/auto-production/jobs'),
    ('GET', '/api/resources'), ('GET', '/api/plugins'), ('GET', '/api/plugins/index'),
    ('POST', '/api/plugins/action'), ('POST', '/api/plugins/deploy'), ('POST', '/api/plugins/upload'),
    ('GET', '/api/providers/hub'), ('GET', '/api/provider-settings'), ('POST', '/api/provider-settings'),
    ('GET', '/api/onboarding'), ('GET', '/api/onboarding/recommendation'),
    ('POST', '/api/onboarding/confirm'), ('POST', '/api/onboarding/progress'),
    ('GET', '/api/about'), ('GET', '/api/production/first-episode'),
])
def test_indirect_ui_routes(method, path):
    assert has_route(method, path)


def handler(tmp_path):
    replies = []
    obj = SimpleNamespace(server=SimpleNamespace(receipts=SimpleNamespace(data_dir=tmp_path),
        _auto_prod_lock=threading.Lock(), _auto_prod_active=set()),
        send_json=lambda status, payload: replies.append((status, payload)))
    return obj, replies


@pytest.mark.parametrize('verb', ['pause', 'request-pause', 'resume', 'retry', 'run', 'cancel'])
def test_control_verbs_route_and_dispatch(tmp_path, monkeypatch, verb):
    path = f'/api/auto-production/jobs/{UUID}/{verb}'
    assert has_route('POST', path)
    obj, replies = handler(tmp_path)
    called = []
    for name in ('auto_pause_job', 'auto_cancel_job', 'auto_resume_job', 'auto_retry_job'):
        monkeypatch.setattr(studio, name, lambda *args, _name=name, **kwargs: called.append(_name) or {'control': {'pending': True}})
    monkeypatch.setattr(studio, 'auto_get_job', lambda *args: {'job_id': UUID})
    monkeypatch.setattr(studio.threading, 'Thread', lambda **kwargs: SimpleNamespace(start=lambda: called.append('run')))
    studio.StudioHandler.auto_prod_action_request(obj, UUID, verb)
    expected = {'pause': 'auto_pause_job', 'request-pause': 'auto_pause_job', 'resume': 'auto_resume_job', 'retry': 'auto_retry_job', 'cancel': 'auto_cancel_job', 'run': 'run'}
    assert called == [expected[verb]]
    assert replies[0][0] == 202


def test_ui_control_verbs_are_handled():
    source = (ROOT / 'web' / 'auto-production.js').read_text(encoding='utf-8')
    match = re.search(r'for\s*\(const\s+act\s+of\s+\[([^\]]+)\]', source)
    assert match, 'Update parser when the UI action list changes'
    verbs = re.findall(r'["\x27]([^"\x27]+)["\x27]', match.group(1))
    assert verbs
    assert all(has_route('POST', f'/api/auto-production/jobs/{UUID}/{verb}') for verb in verbs)


@pytest.mark.parametrize('action', ['lock', 'unlock', 'adopt', 'reject', 'select'])
def test_artifact_actions(tmp_path, monkeypatch, action):
    assert has_route('GET', f'/api/auto-production/jobs/{UUID}/artifacts')
    assert has_route('POST', f'/api/auto-production/jobs/{UUID}/artifacts')
    obj, replies = handler(tmp_path)
    calls = []
    monkeypatch.setattr(studio, 'auto_artifact_action', lambda *a, **kw: calls.append(kw) or {'artifact_id': kw['artifact_id'], 'revision': 2})
    body = json.dumps({'action': action, 'artifact_id': 'a', 'expected_revision': 1}).encode()
    studio.StudioHandler.auto_prod_artifact_action_request(obj, UUID, body)
    assert replies[0][0] == 200
    assert calls[0] == {'action': action, 'artifact_id': 'a', 'expected_revision': 1}


def test_resources_response_keys(tmp_path, monkeypatch):
    obj, replies = handler(tmp_path)
    monkeypatch.setattr(studio.resource_library, 'cached_library', lambda: {'schema': 'test', 'scope': 'local', 'roots': [], 'truncated': False})
    monkeypatch.setattr(studio.resource_library, 'library_page', lambda *a, **kw: {'total': 1, 'limit': kw['limit'], 'offset': kw['offset'], 'entries': []})
    studio.StudioHandler.resources_request(obj, 'limit=20&offset=0')
    status, data = replies[0]
    assert status == 200
    assert {'entries', 'total', 'limit', 'offset', 'truncated'} <= data.keys()


def test_plugin_ui_actions_are_dispatched():
    ui = (ROOT / 'web' / 'plugins.js').read_text(encoding='utf-8')
    emitted = set(re.findall(r"action\s*:\s*['\"]([\w-]+)['\"]", ui))
    emitted |= set(re.findall(r"plugin\.enabled\s*\?\s*['\"]([^'\"]+)['\"]\s*:\s*['\"]([^'\"]+)['\"]", ui)[0])
    tree = ast.parse(textwrap.dedent(inspect.getsource(studio.StudioHandler.plugins_action_request)))
    handled = {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)}
    assert emitted
    assert emitted <= handled

def test_jobs_list_response_keys(tmp_path, monkeypatch):
    obj, replies = handler(tmp_path)
    obj.path = '/api/auto-production/jobs'
    obj.server.api_only = False
    obj.check_local = obj.check_data_root = lambda: True
    monkeypatch.setattr(studio, 'auto_list_jobs', lambda data_dir: [{'job_id': UUID, 'status': 'QUEUED'}])
    studio.StudioHandler.do_GET(obj)
    assert replies[0][0] == 200
    assert {'jobs'} <= replies[0][1].keys()
    assert {'job_id', 'status'} <= replies[0][1]['jobs'][0].keys()


def test_artifact_revision_required(tmp_path):
    obj, replies = handler(tmp_path)
    body = json.dumps({'action': 'adopt', 'artifact_id': 'a'}).encode()
    studio.StudioHandler.auto_prod_artifact_action_request(obj, UUID, body)
    assert replies[0][0] == 422
    assert 'message' in replies[0][1]

