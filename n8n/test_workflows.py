"""Offline artifact and simulator checks: pytest n8n/test_workflows.py -q."""
import json
from pathlib import Path
import sys
import hashlib
import hmac

import pytest

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import build_workflows as build
import simulate
import fixtures
import postman


@pytest.fixture
def generated(tmp_path, monkeypatch):
    """Exercise the actual generator without writing into the checkout."""
    for name in ('verify.js', 'sign.js'):
        (tmp_path / name).write_text((ROOT / name).read_text(), encoding='utf-8')
    for module in (build, fixtures, postman, simulate):
        monkeypatch.setattr(module, 'ROOT', tmp_path)
    build.main()
    return tmp_path


def test_exports_are_reproducible_and_inactive(generated):
    for number in range(1, 15):
        actual = json.loads((generated / f'workflows/WF-{number:02d}.json').read_text())
        committed = ROOT / f'workflows/WF-{number:02d}.json'
        if committed.exists():
            assert json.loads(committed.read_text()) == actual
        assert actual == build.build(number)
        assert actual['active'] is False
        nodes = {n['name']: n for n in actual['nodes']}
        assert all(n['retryOnFail'] is False for n in nodes.values())
        assert nodes['Signed webhook']['parameters']['options']['rawBody'] is True
        assert nodes['Signed webhook']['parameters']['responseMode'] == 'responseNode'
        for source, outputs in actual['connections'].items():
            assert source in nodes
            for branch in outputs['main']:
                assert all(edge['node'] in nodes for edge in branch)
        assert 'timingSafeEqual' in nodes['Verify exact bytes']['parameters']['jsCode']
        assert 'Respond with backend status' in nodes
        if number in (9, 11, 13):
            sql = nodes['Read eligible journey IDs']
            assert sql['credentials']['postgres']['id'] == 'journey-readonly'
            assert '$1' in sql['parameters']['query']
            assert sql['parameters']['query'].startswith('SELECT ')
        if number in (5, 8):
            assert nodes['Wait five minutes once']['parameters']['resume'] == 'timeInterval'
            assert "'/automation/WF-09'" in nodes['Sign delayed status request']['parameters']['jsCode']
        if number == 14:
            source = nodes['Sign sanitized failure']['parameters']['jsCode']
            assert 'row.execution' not in source


def test_fixtures_and_offline_signing(monkeypatch, generated):
    for event in fixtures.happy_path() + fixtures.learning_path():
        simulate.validate(event['envelope'])
    body = simulate.body_bytes(fixtures.happy_path()[0]['envelope'])
    # Ephemeral test key, never an exported credential.
    import secrets
    secret = secrets.token_hex(32)
    rid = fixtures.IDS['journey']
    headers = simulate.sign(body, '/automation/WF-01', secret, rid, 123)
    expected = hmac.new(secret.encode(), b'123.' + rid.encode() + b'./automation/WF-01.' + body,
                        hashlib.sha256).hexdigest()
    assert headers['x-webhook-signature'] == 'sha256=' + expected
    monkeypatch.setattr(sys, 'argv', ['simulate.py'])
    def forbidden(*args, **kwargs):
        raise AssertionError('Offline simulator attempted network access')
    monkeypatch.setattr(simulate.urllib.request, 'build_opener', forbidden)
    simulate.main()


def test_collection(generated):
    collection = json.loads((generated / 'journey.postman_collection.json').read_text())
    committed = ROOT / 'journey.postman_collection.json'
    if committed.exists():
        assert json.loads(committed.read_text()) == collection
    assert len(collection['item']) == 14
    assert 'pm.request.body.update(body)' in postman.SCRIPT
    assert "'/automation/' + wf" in postman.SCRIPT
    assert 'WEBHOOK_SECRET' not in {v['key'] for v in collection['variable']}
