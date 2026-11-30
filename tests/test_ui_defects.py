import concurrent.futures
import json
import re
import socket
import struct
import threading
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen

import pytest
from receipts import Receipts
from studio import StudioServer
import production_plan


@pytest.fixture
def studio_server(tmp_path, monkeypatch):
    monkeypatch.setattr(production_plan, 'PLAN_PATH', tmp_path / 'missing.json')
    server = StudioServer(0, Receipts(tmp_path / 'receipts.sqlite3'))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    thread.join()
    server.server_close()


def get(server, path):
    return urlopen(f'http://127.0.0.1:{server.server_port}{path}', timeout=10)


def test_first_episode_missing_and_corrupt(studio_server, tmp_path):
    for corrupt in (False, True):
        if corrupt:
            (tmp_path / 'missing.json').write_text('{', encoding='utf-8')
        with get(studio_server, '/api/production/first-episode') as response:
            assert response.status == 200
            assert json.load(response) == {'state': 'unavailable', 'reason': 'no_local_plan'}


def test_about_and_favicon(studio_server):
    with get(studio_server, '/api/about') as response:
        about = json.load(response)
    assert (about['name'], about['version'], about['author'], about['license']) == ('拍板', '2.1.6', '林宏達', 'GPL-3.0')
    with get(studio_server, '/favicon.ico') as response:
        assert response.status == 204


def test_studio_server_parallel_and_aborted(studio_server, capsys):
    address = ('127.0.0.1', studio_server.server_port)
    sockets = [socket.create_connection(address, timeout=10) for _ in range(40)]
    def request(sock):
        with sock:
            sock.sendall(f'GET /favicon.ico HTTP/1.1\r\nHost: 127.0.0.1:{studio_server.server_port}\r\nConnection: close\r\n\r\n'.encode())
            return sock.recv(1024)
    with concurrent.futures.ThreadPoolExecutor(max_workers=40) as pool:
        assert all(b'204 No Content' in result for result in pool.map(request, sockets))
    sock = socket.create_connection(address, timeout=10)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack('ii', 1, 0))
    sock.sendall(b'GET / HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n')
    sock.close()
    with get(studio_server, '/favicon.ico') as response:
        assert response.status == 204
    assert 'Traceback' not in capsys.readouterr().err


def test_plugins_centre_and_about_ui(studio_server):
    from playwright.sync_api import sync_playwright, expect
    plugin = {'id': 'demo', 'name': 'Demo', 'version': '1', 'enabled': True,
              'settings_schema': {'properties': {'quality': {'type': 'string'}}},
              'settings': {'quality': 'good'}, 'locked_settings': [], 'locked': False}
    sent = []
    with sync_playwright() as p, p.chromium.launch(channel='chrome') as browser:
        page = browser.new_page()
        def route(handler):
            req = handler.request
            if req.method == 'POST':
                body = req.post_data_json
                sent.append(body)
                if body.get('action') == 'control' and 'locked_settings' in body:
                    plugin['locked_settings'] = body['locked_settings']
                handler.fulfill(json={})
            else:
                handler.fulfill(json={'plugins': [plugin]})
        page.route('**/api/plugins', route)
        page.route('**/api/plugins/action', route)
        page.goto(f'http://127.0.0.1:{studio_server.server_port}/')
        expect(page.locator('#about-author')).to_have_text('林宏達')
        expect(page.locator('#about-license')).to_have_text('GPL-3.0')
        assert 'null' not in page.locator('#home-view').inner_text().lower()
        page.on('dialog', lambda dialog: (_ for _ in ()).throw(AssertionError('blocking dialog: ' + dialog.message)))
        page.locator('#open-plugin-centre').click()
        centre = page.locator('#plugin-centre')
        # Installed plugins come first; per-card settings are collapsed until opened.
        assert centre.locator('.pane-content > h3').first.inner_text() == '已安裝插件'
        expect(centre.locator('[data-setting-lock="quality"]')).to_be_hidden()
        centre.locator('details[data-plugin-settings="demo"] > summary').click()
        box = centre.locator('[data-setting-lock="quality"]').bounding_box()
        assert box['width'] <= 20 and box['height'] <= 20, box
        page.locator('[data-setting-lock="quality"]').check()
        expect(page.locator('#plugin-setting-demo-quality')).to_have_attribute('readonly', '')
        assert any(x.get('locked_settings') == ['quality'] for x in sent)
        page.locator('.plugin-settings button[type="submit"]').click()
        page.wait_for_timeout(300)
        assert any(x.get('action') == 'configure' and x.get('values') == {'quality': 'good'} for x in sent)
        page.locator('[data-setting-lock="quality"]').uncheck()
        expect(page.locator('#plugin-setting-demo-quality')).not_to_have_attribute('readonly', '')


def test_first_episode_empty_plan_renders_empty_state_and_500_renders_retry(studio_server):
    from playwright.sync_api import expect, sync_playwright

    with sync_playwright() as playwright, playwright.chromium.launch(channel="chrome") as browser:
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.goto(f"http://127.0.0.1:{studio_server.server_port}/")
        page.keyboard.press("Escape")
        page.locator("#open-episode").click()
        status = page.locator("#episode-status")
        dialog = page.locator("#episode-dialog")
        # F09/F10: a 200 with no plan is the documented empty state, not a read error.
        expect(status).to_contain_text("尚無首集分鏡")
        assert "無法讀取首集分鏡" not in dialog.inner_text()
        page.evaluate("() => document.querySelector('#episode-dialog').close()")
        # Only a real transport/server failure may show the retry error.
        page.route("**/api/production/first-episode",
                   lambda route: route.fulfill(status=500, body="{}", content_type="application/json"))
        page.locator("#open-episode").click()
        expect(status).to_contain_text("無法讀取首集分鏡")


def test_resources_api_lists_a_bounded_library_index(studio_server, tmp_path, monkeypatch):
    model = tmp_path / 'models'
    vision = tmp_path / 'vision'
    model.mkdir()
    for index in range(30):
        (model / f'library-{index:02d}').mkdir()
    (model / 'diffusion_models').mkdir()
    nested = model / 'diffusion_models' / 'nested'
    nested.mkdir()
    for index in range(5):
        (nested / f'model-{index}.safetensors').write_bytes(b'x')
    (vision / 'gemma').mkdir(parents=True)
    monkeypatch.setenv('LS5_MODEL_DIR', str(model))
    monkeypatch.setenv('LS5_VISION_DIR', str(vision))

    with get(studio_server, '/api/resources') as response:
        default_page = json.load(response)
    assert default_page['scope'] == 'library'
    assert default_page['count'] == 32
    assert default_page['truncated'] is False
    assert len(default_page['entries']) == 20
    assert {entry['root'] for entry in default_page['entries']} <= {'model_root', 'vision_root'}
    # Only immediate configured-root entries: never the recursive model files.
    assert all('/' not in entry['name'] for entry in default_page['entries'])
    assert not any(entry['name'].endswith('.safetensors') for entry in default_page['entries'])

    with get(studio_server, '/api/resources?offset=20') as response:
        second_page = json.load(response)
    assert len(second_page['entries']) == 12
    assert second_page['offset'] == 20
    assert {entry['root'] for entry in second_page['entries']} == {'model_root', 'vision_root'}

    with get(studio_server, '/api/resources?limit=9999') as response:
        clamped = json.load(response)
    assert clamped['limit'] == 100
    assert len(clamped['entries']) == 32

    with get(studio_server, '/api/resources?q=library-27') as response:
        filtered = json.load(response)
    assert [entry['name'] for entry in filtered['entries']] == ['library-27']

    with pytest.raises(HTTPError) as invalid:
        get(studio_server, '/api/resources?limit=zero')
    assert invalid.value.code == 422


def resource_payload(entries, total, offset, limit):
    return {'schema': 'ls5-resource-library/1', 'scope': 'library', 'roots': {},
            'count': total, 'total': total, 'limit': limit, 'offset': offset,
            'truncated': False, 'entries': entries}


def test_plugin_centre_resource_pagination(studio_server, tmp_path, monkeypatch):
    from playwright.sync_api import sync_playwright, expect
    # Real /api/resources against a temporary shared library (not a mock): the dialog
    # must page the bounded, non-recursive listing instead of dumping every file.
    model = tmp_path / 'models'
    model.mkdir()
    for index in range(45):
        (model / f'lib-{index:02d}').mkdir()
    nested = model / 'lib-00' / 'nested'
    nested.mkdir()
    (nested / 'model.safetensors').write_bytes(b'x')
    monkeypatch.setenv('LS5_MODEL_DIR', str(model))
    monkeypatch.setenv('LS5_VISION_DIR', str(tmp_path / 'absent-vision'))
    with sync_playwright() as p, p.chromium.launch(channel='chrome') as browser:
        context = browser.new_context(extra_http_headers={'Accept-Language': 'zh-TW'})
        page = context.new_page()
        page.route('**/api/plugins', lambda handler: handler.fulfill(json={'plugins': []}))
        page.route('**/api/plugins/index', lambda handler: handler.fulfill(json={'entries': []}))
        page.route('**/api/plugins/action', lambda handler: handler.fulfill(json={}))
        page.goto(f'http://127.0.0.1:{studio_server.server_port}/')
        page.locator('#open-plugin-centre').click()
        # Shared resources load lazily when their panel is opened.
        expect(page.locator('#plugin-centre .resource-row')).to_have_count(0)
        page.locator('#plugin-centre .plugin-resources > summary').click()
        expect(page.locator('#plugin-centre .resource-list')).to_contain_text('資源數')
        expect(page.locator('#plugin-centre .resource-row')).to_have_count(20)
        page.locator('.resource-more button').click()
        expect(page.locator('#plugin-centre .resource-row')).to_have_count(40)
        page.locator('.resource-more button').click()
        expect(page.locator('#plugin-centre .resource-row')).to_have_count(45)
        expect(page.locator('.resource-more')).to_have_count(0)


def test_plugin_setting_labels_are_localized_with_key_fallback(studio_server):
    from playwright.sync_api import sync_playwright, expect
    plugin = {'id': 'demo', 'name': 'Demo', 'version': '1', 'enabled': True, 'locked': False,
              'locked_settings': [],
              'settings_schema': {'properties': {
                  'quality': {'type': 'string', 'enum': ['standard', 'high']},
                  'engine_path': {'type': 'string'},
                  'custom_thing': {'type': 'integer'}}},
              'settings': {'quality': 'standard', 'engine_path': '', 'custom_thing': 3}}
    expected = {'zh-TW': ['品質', '引擎路徑', 'custom_thing'],
                'en-US': ['Quality', 'Engine path', 'custom_thing']}
    with sync_playwright() as p, p.chromium.launch(channel='chrome') as browser:
        for language, labels in expected.items():
            context = browser.new_context(extra_http_headers={'Accept-Language': language})
            page = context.new_page()
            page.route('**/api/plugins', lambda handler: handler.fulfill(json={'plugins': [plugin]}))
            page.route('**/api/plugins/index', lambda handler: handler.fulfill(json={'entries': []}))
            page.route('**/api/resources*', lambda handler: handler.fulfill(
                json=resource_payload([], 0, 0, 20)))
            page.route('**/api/plugins/action', lambda handler: handler.fulfill(json={}))
            page.goto(f'http://127.0.0.1:{studio_server.server_port}/')
            page.locator('#open-plugin-centre').click()
            fields = page.locator('#plugin-centre .plugin-field')
            expect(fields).to_have_count(3)
            for index, label in enumerate(labels):
                shown = fields.nth(index).locator('label').first.evaluate(
                    "node => (node.firstChild && node.firstChild.textContent || '').trim()")
                assert shown == label, (language, shown)
            context.close()


def onboarding_recommendation(plan):
    return {'schema': 'ls5-onboarding-recommendation-v1', 'engine': 'adaptive_deploy',
            'mode': 'local', 'quality_need': 'standard', 'plan': plan,
            'catalog_summary': {'available': False},
            'downloads_required': list(plan.get('downloads_required') or []),
            'download_total_gib': plan.get('download_total_gib', 0),
            'downloads_started': False, 'requires_confirmation': True,
            'notice_keys': ['onboarding.notice.no_download_before_confirm']}


def test_onboarding_recommendation_never_contradicts_its_hardware_facts(studio_server):
    from playwright.sync_api import sync_playwright, expect
    hardware = {'source': 'probe', 'cpu_count': 16, 'ram_gib': 63.2,
                'gpu_name': 'NVIDIA GeForce RTX 5070', 'vram_gib': 11.9,
                'disk_free_gib': 1072.5, 'backends': {}, 'degraded': False, 'errors': []}
    blocked_plan = {
        'schema': 'ls5-adaptive-recommendation-v1', 'mode': 'local', 'quality_need': 'standard',
        'status': 'hardware_insufficient', 'satisfied': False,
        'decision': {'status': 'hardware_insufficient', 'satisfied': False, 'hardware_known': True,
                     'blocked_by': ['hardware'],
                     'blocking_reasons': ['本機生影需要至少 12.0 GiB 顯示記憶體；偵測到 11.9 GiB。']},
        'hardware': hardware,
        'minimal_effective_config': [{'stage': 'pipeline', 'capability_id': 'core.deterministic_pipeline',
                                      'provider': 'local', 'reuse': True}],
        'downloads_required': [], 'download_total_gib': 0, 'setup_steps': [], 'warnings': [],
    }
    ready_plan = {
        'schema': 'ls5-adaptive-recommendation-v1', 'mode': 'local', 'quality_need': 'standard',
        'status': 'ready', 'satisfied': True,
        'decision': {'status': 'ready', 'satisfied': True, 'hardware_known': True,
                     'blocked_by': [], 'blocking_reasons': []},
        'hardware': hardware,
        'minimal_effective_config': [{'stage': 'pipeline', 'capability_id': 'core.deterministic_pipeline',
                                      'provider': 'local', 'reuse': True}],
        'downloads_required': [], 'download_total_gib': 0, 'setup_steps': [], 'warnings': [],
    }
    current = {'plan': blocked_plan}
    with sync_playwright() as p, p.chromium.launch(channel='chrome') as browser:
        context = browser.new_context(extra_http_headers={'Accept-Language': 'zh-TW'})
        page = context.new_page()
        page.route('**/api/onboarding/recommendation*',
                   lambda handler: handler.fulfill(json=onboarding_recommendation(current['plan'])))
        page.goto(f'http://127.0.0.1:{studio_server.server_port}/')
        expect(page.locator('#onboarding-panel')).to_be_visible()
        page.locator('#onboarding-panel .onboarding-actions button.primary').click()
        page.locator('#onboarding-mode-local').check()
        page.locator('#onboarding-panel .onboarding-actions button.primary').click()
        panel = page.locator('#onboarding-panel')
        expect(panel).to_contain_text('硬體不足')
        expect(panel).to_contain_text('11.9 GiB')
        assert '不需要下載模型' not in panel.inner_text()

        page.locator('#onboarding-panel .onboarding-actions button.quiet').first.click()
        current['plan'] = ready_plan
        page.locator('#onboarding-panel .onboarding-actions button.primary').click()
        expect(panel).to_contain_text('可直接開始')
        expect(panel).to_contain_text('不需要下載模型。')
        assert '硬體不足' not in panel.inner_text()
        # Round 2: stage ids are localized, the lead is not repeated as a banner, ready is not a warning.
        expect(panel.locator('.onboarding-plan strong').first).to_have_text('流程')
        expect(panel.locator('.onboarding-notice')).to_have_count(0)
        chip = panel.locator('.onboarding-status-chip')
        assert chip.evaluate('e => getComputedStyle(e).backgroundColor') == 'rgb(231, 244, 235)'
        context.close()


def test_services_zero_cap_is_explained_and_dialog_header_sticks(studio_server):
    from playwright.sync_api import sync_playwright, expect
    settings = {'revision': 1, 'providers': {'openai': {
        'enabled': True, 'max_cost': 0, 'unit': 'USD_CENTS', 'key_configured': True, 'execution_available': True}}}
    with sync_playwright() as p, p.chromium.launch(channel='chrome') as browser:
        page = browser.new_page(viewport={'width': 390, 'height': 844})
        page.route('**/api/provider-settings', lambda handler: handler.fulfill(json=settings))
        page.goto(f'http://127.0.0.1:{studio_server.server_port}/')
        page.locator('#open-services').evaluate('e => e.click()')
        card = page.locator('#services-dialog [data-provider="openai"]')
        note = card.locator('[data-service-cost-note]')
        expect(note).to_have_text('上限 0 表示不允許付費：此路線的付費請求都會被擋下。')
        expect(card.locator('[data-service-status]')).to_have_attribute('data-state', 'ready')
        card.locator('[data-service-cost]').fill('1')
        expect(note).to_be_hidden()
        card.locator('[data-service-cost]').fill('0')
        card.locator('[data-service-enabled]').uncheck()
        expect(note).to_be_hidden()
        page.keyboard.press('Escape')
        page.locator('#open-workflow').evaluate('e => e.click()')
        dialog = page.locator('#workflow-dialog')
        dialog.evaluate('d => { d.scrollTop = 1500; }')
        title, box = dialog.locator('.pane-title').bounding_box(), dialog.bounding_box()
        assert abs(title['y'] - box['y']) <= 2, (title, box)
        assert page.evaluate('document.documentElement.scrollWidth - window.innerWidth') <= 0


DRAFT_KEY = 'ls4-studio-shot-draft'
DRAFT_FIELDS = {'story', 'shot', 'prompt', 'language', 'aspect'}


def dismiss_onboarding(page):
    panel = page.locator('#onboarding-panel')
    if panel.count() and panel.first.is_visible():
        close = panel.get_by_role('button', name='關閉')
        if close.count():
            close.first.click()
            page.wait_for_timeout(300)


def open_single_shot(page, origin):
    page.goto(origin + "/", wait_until="domcontentloaded")
    page.wait_for_timeout(900)
    dismiss_onboarding(page)
    page.locator("#desktop-open-workspace").click()
    page.wait_for_timeout(500)


def test_single_shot_draft_survives_reload_and_clears_after_save(studio_server, tmp_path):
    from playwright.sync_api import expect, sync_playwright

    origin = f"http://127.0.0.1:{studio_server.server_port}"
    with sync_playwright() as playwright, playwright.chromium.launch(channel="chrome") as browser:
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        open_single_shot(page, origin)

        # H10: fill the three single-shot fields and let the debounced autosave run.
        page.locator("#story").fill("草稿保存測試故事")
        page.locator("#shot").fill("草稿保存測試鏡頭")
        page.locator("#prompt").fill("草稿保存測試提示詞")
        page.wait_for_timeout(500)
        stored = page.evaluate("(key) => JSON.parse(localStorage.getItem(key))", DRAFT_KEY)
        assert stored and stored["version"] == 1
        assert set(stored["fields"]) == DRAFT_FIELDS
        # The draft is bounded text only: no image, receipt or credential payload.
        assert stored["fields"]["story"] == "草稿保存測試故事"
        assert "reference" not in json.dumps(stored, ensure_ascii=False)

        # Reload exactly like a lost tab; the draft is restored when the form reopens.
        page.reload(wait_until="domcontentloaded")
        page.wait_for_timeout(900)
        dismiss_onboarding(page)
        page.locator("#desktop-open-workspace").click()
        page.wait_for_timeout(500)
        expect(page.locator("#story")).to_have_value("草稿保存測試故事")
        expect(page.locator("#shot")).to_have_value("草稿保存測試鏡頭")
        expect(page.locator("#prompt")).to_have_value("草稿保存測試提示詞")
        page.screenshot(path=str(tmp_path / "draft-restored-after-reload.png"), full_page=True)

        # A successful save clears the draft, and leaving the page must not re-save it.
        # The save button is a native submit, so fill the required version fields first.
        page.locator("#language").fill("繁體中文")
        page.locator("#aspect").select_option("16:9")
        page.wait_for_timeout(500)
        page.get_by_role("button", name="保存單鏡快照").click()
        expect(page.locator("#save-feedback")).to_contain_text("已保存")
        assert page.evaluate("(key) => localStorage.getItem(key)", DRAFT_KEY) is None
        page.screenshot(path=str(tmp_path / "draft-cleared-after-save.png"), full_page=True)
        page.reload(wait_until="domcontentloaded")
        page.wait_for_timeout(900)
        dismiss_onboarding(page)
        page.locator("#desktop-open-workspace").click()
        page.wait_for_timeout(500)
        expect(page.locator("#story")).to_have_value("")
        expect(page.locator("#shot")).to_have_value("")
        expect(page.locator("#prompt")).to_have_value("")

        # A form reset also drops the draft instead of restoring it later.
        page.locator("#story").fill("重設前草稿")
        page.wait_for_timeout(500)
        assert page.evaluate("(key) => localStorage.getItem(key)", DRAFT_KEY) is not None
        page.evaluate("""() => {
            const button = document.createElement('button');
            button.type = 'reset';
            button.setAttribute('form', 'shot-form');
            button.hidden = true;
            document.body.append(button);
            button.click();
            button.remove();
        }""")
        page.wait_for_timeout(200)
        assert page.evaluate("(key) => localStorage.getItem(key)", DRAFT_KEY) is None
        expect(page.locator("#story")).to_have_value("")

        # Receipt deep links never get overwritten by a local draft.
        page.evaluate("""(key) => localStorage.setItem(key, JSON.stringify({
            version: 1, saved_at: Date.now(),
            fields: {story: '不應覆寫收據的草稿', shot: '', prompt: '', language: '', aspect: ''},
        }))""", DRAFT_KEY)
        page.goto(origin + "/?operation=11111111-2222-4333-8444-555555555555",
                  wait_until="domcontentloaded")
        page.wait_for_timeout(900)
        dismiss_onboarding(page)
        page.locator("#desktop-open-workspace").click()
        page.wait_for_timeout(500)
        expect(page.locator("#story")).to_have_value("")


def test_shipped_stylesheets_stay_within_duplicate_rule_budget():
    """J02: the shipped web/*.css must stay within the acceptance duplicate budget."""
    css_dir = Path(__file__).resolve().parents[1] / "web"
    bodies = {}
    for path in sorted(css_dir.glob("*.css")):
        text = path.read_text(encoding="utf-8", errors="replace")
        for match in re.finditer(r"([^{}]+)\{([^{}]*)\}", text):
            body = " ".join(match.group(2).split())
            if body:
                bodies.setdefault(body, []).append(" ".join(match.group(1).split()))
    duplicates = sum(len(selectors) - 1 for selectors in bodies.values() if len(selectors) > 1)
    # Candidate g J02 uses a budget of 40 duplicate rule bodies; the dedupe leaves 28.
    assert duplicates <= 40, duplicates


