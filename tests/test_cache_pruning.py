import json
from datetime import datetime, timezone

from quotacanvas import cli, detect_cache
from quotacanvas.config import load_config
from quotacanvas.lastgood import LastGood
from quotacanvas.models import ProviderUsage

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def test_reload_prunes_removed_accounts_and_keeps_disabled(tmp_path, monkeypatch):
    config = tmp_path / 'config.toml'
    config.write_text('[providers.glm.accounts.keep]\nenabled = false\n')
    cfg = load_config(config)
    last = tmp_path / 'last-good.json'
    store = LastGood(last)
    for key in ('glm@keep', 'glm@removed', 'claude', 'local:removed'):
        store.set(ProviderUsage(key, key, [], None, NOW))
    cache = tmp_path / 'detect-cache.json'
    entries = [{'provider': key, 'detected': True, 'needs_key': True, 'windows': []}
               for key in ('glm@keep', 'glm@removed', 'claude', 'local:removed')]
    detect_cache.write_cache(entries, NOW, path=cache)
    monkeypatch.setattr(detect_cache, 'DETECT_CACHE_PATH', cache)
    monkeypatch.setattr(cli, 'LAST_GOOD_PATH', last, raising=False)
    config.write_text('[providers.glm.accounts.keep]\nenabled = false\n# changed\n')
    new, changed, _ = cli._refresh_config(cfg)
    assert changed and new is not cfg
    assert set(json.loads(last.read_text())) == {'glm@keep', 'claude'}
    assert {e['provider'] for e in detect_cache.read_cache(cache)['services']} == {'glm@keep', 'claude'}
    assert last.stat().st_mode & 0o777 == 0o600
    assert cache.stat().st_mode & 0o777 == 0o600


def test_invalid_config_does_not_prune(tmp_path, monkeypatch):
    config = tmp_path / 'config.toml'
    config.write_text('[providers.glm.accounts.keep]\n')
    cfg = load_config(config)
    last = tmp_path / 'last-good.json'
    LastGood(last).set(ProviderUsage('glm@keep', 'keep', [], None, NOW))
    cache = tmp_path / 'detect-cache.json'
    detect_cache.write_cache([{'provider': 'glm@keep', 'detected': True,
                               'needs_key': True, 'windows': []}], NOW, path=cache)
    monkeypatch.setattr(detect_cache, 'DETECT_CACHE_PATH', cache)
    monkeypatch.setattr(cli, 'LAST_GOOD_PATH', last, raising=False)
    before = (last.read_bytes(), cache.read_bytes())
    config.write_text('[broken\n')
    _, changed, _ = cli._refresh_config(cfg)
    assert not changed
    assert (last.read_bytes(), cache.read_bytes()) == before


def test_missing_config_does_not_prune(tmp_path):
    from quotacanvas.cache_pruning import prune_caches
    cfg = load_config(tmp_path / 'missing.toml')
    path = tmp_path / 'last-good.json'
    LastGood(path).set(ProviderUsage('glm@keep', 'keep', [], None, NOW))
    before = path.read_bytes()
    prune_caches(cfg, path)
    assert path.read_bytes() == before


def test_removed_keys_preserves_unknown_and_configured_identities():
    from quotacanvas.cache_pruning import removed_keys
    keys = {'glm@keep', 'glm@removed', 'local:keep', 'local:removed', 'future'}
    assert removed_keys(keys, {'glm@keep', 'local:keep'}) == {'glm@removed', 'local:removed'}
