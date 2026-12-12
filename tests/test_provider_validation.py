from datetime import datetime, timedelta, timezone

import pytest

from quotacanvas import providers
from quotacanvas.cli import Poller
from quotacanvas.history import History
from quotacanvas.providers import claude, codex

NOW = datetime(2026, 10, 25, tzinfo=timezone.utc)


@pytest.mark.parametrize('provider,payload,valid', [
    ('claude', {}, False),
    ('claude', {'plan': 'max'}, False),
    ('claude', {'five_hour': {'utilization': 0}}, True),
    ('claude', {'extra_usage': {'is_enabled': True, 'used_credits': 0}}, True),
    ('codex', {}, False),
    ('codex', {'plan_type': 'pro'}, False),
    ('codex', {'credits': {'unlimited': 'true'}}, False),
    ('codex', {'rate_limit': {'primary_window': {'used_percent': 0, 'limit_window_seconds': 18000}}}, True),
    ('codex', {'credits': {'balance': 0}}, True),
    ('codex', {'credits': {'unlimited': True}}, True),
])
def test_primary_response_validation(monkeypatch, provider, payload, valid):
    module = claude if provider == 'claude' else codex
    monkeypatch.setattr(module, 'http_get_json', lambda *args: payload)
    if provider == 'claude':
        usage = claude._get_usage('dummy', 'max', NOW)
    else:
        monkeypatch.setattr(codex, 'fetch_reset_credits', lambda *args: [object()])
        usage = codex._fetch_oauth(NOW, 'dummy', 'dummy')
    assert (usage.error is None) is valid


@pytest.mark.parametrize('provider', ['claude', 'codex'])
def test_empty_response_preserves_last_good_until_recovery(tmp_path, monkeypatch, provider):
    payloads = {
        'claude': [{'five_hour': {'utilization': 0}}, {}, {'five_hour': {'utilization': 20}}],
        'codex': [{'credits': {'balance': 0}}, {}, {'credits': {'balance': 20}}],
    }
    payload = {'value': payloads[provider][0]}
    module = claude if provider == 'claude' else codex
    monkeypatch.setattr(module, 'http_get_json', lambda *args: payload['value'])
    monkeypatch.setattr(codex, 'fetch_reset_credits', lambda *args: [])
    def fetch(now=None, enabled=None):
        if provider == 'claude':
            return [claude._get_usage('dummy', 'max', now)]
        return [codex._fetch_oauth(now, 'dummy', 'dummy')]
    monkeypatch.setattr(providers, 'fetch_all', fetch)
    poller = Poller(History(tmp_path / 'history.jsonl'), last_good_path=tmp_path / 'last-good.json', enabled={provider})
    first = poller.fetch(NOW)[0]
    saved = (tmp_path / 'last-good.json').read_bytes()
    payload['value'] = payloads[provider][1]
    stale = poller.fetch(NOW + timedelta(minutes=1))[0]
    assert stale.stale_error
    assert stale.windows == first.windows and stale.balances == first.balances
    assert (tmp_path / 'last-good.json').read_bytes() == saved
    payload['value'] = payloads[provider][2]
    restored = poller.fetch(NOW + timedelta(minutes=2))[0]
    assert restored.stale_error is None
    assert restored.windows != first.windows or restored.balances != first.balances


def test_app_server_unlimited_and_reset_only():
    usage = codex._parse_app_server({}, {'rateLimits': {'credits': {'unlimited': True}}}, NOW)
    assert usage.error is None
    with pytest.raises(ValueError):
        codex._parse_app_server({}, {'rateLimits': {}, 'rateLimitResetCredits': {'credits': [{'status': 'available'}]}}, NOW)
