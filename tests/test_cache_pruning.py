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
    from quotacanvas.cache_pruning import CachePruner
    pruner = CachePruner()
    pruner.schedule(new)
    assert pruner.run_if_stable(new, last)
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


def test_once_and_custom_run_do_not_prune_caches(tmp_path, monkeypatch):
    import pytest

    class StopStartup(Exception):
        pass

    config = tmp_path / 'other.toml'
    config.write_text('[display]\nbrightness = 50\n')
    last = tmp_path / 'last-good.json'
    cache = tmp_path / 'detect-cache.json'
    LastGood(last).set(ProviderUsage('glm@keep', 'keep', [], None, NOW))
    detect_cache.write_cache([{'provider': 'glm@keep', 'detected': True,
                               'needs_key': True, 'windows': []}], NOW, path=cache)
    before = last.read_bytes(), cache.read_bytes()
    monkeypatch.setattr(detect_cache, 'DETECT_CACHE_PATH', cache)
    monkeypatch.setattr(cli, 'History', lambda *args, **kwargs: type('H', (), {'path': tmp_path / 'history.jsonl'})())
    def stop_poller(*args, **kwargs):
        raise StopStartup()
    monkeypatch.setattr(cli, 'Poller', stop_poller)
    for arguments in (['--config', str(config), 'once'],
                      ['--config', str(config), 'run'],
                      ['--config', str(config), '--history', str(tmp_path / 'other.jsonl'), 'run']):
        with pytest.raises(StopStartup):
            cli.main(arguments)
        assert (last.read_bytes(), cache.read_bytes()) == before


def test_reload_does_not_prune_before_stable_next_cycle(tmp_path, monkeypatch):
    config = tmp_path / 'config.toml'
    config.write_text('[providers.glm.accounts.keep]\n')
    cfg = load_config(config)
    last = tmp_path / 'last-good.json'
    LastGood(last).set(ProviderUsage('glm@removed', 'removed', [], None, NOW))
    monkeypatch.setattr(detect_cache, 'DETECT_CACHE_PATH', tmp_path / 'detect-cache.json')
    config.write_text('[providers.glm.accounts.keep]\n# revised\n')
    before = last.read_bytes()
    _, changed, _ = cli._refresh_config(cfg)
    assert changed
    assert last.read_bytes() == before


def test_pruner_waits_and_rechecks_file_state(tmp_path, monkeypatch):
    from quotacanvas.cache_pruning import CachePruner
    config = tmp_path / 'config.toml'
    config.write_text('[providers.glm.accounts.keep]\n')
    cfg = load_config(config)
    last = tmp_path / 'last-good.json'
    LastGood(last).set(ProviderUsage('glm@removed', 'removed', [], None, NOW))
    monkeypatch.setattr(detect_cache, 'DETECT_CACHE_PATH', tmp_path / 'detect-cache.json')
    pruner = CachePruner()
    pruner.schedule(cfg)
    before = last.read_bytes()
    config.write_text('[providers.glm.accounts.removed]\n')
    assert not pruner.run_if_stable(cfg, last)
    assert last.read_bytes() == before
    cfg = load_config(config)
    pruner.schedule(cfg)
    assert pruner.run_if_stable(cfg, last)
    assert last.read_bytes() == before


def test_empty_config_does_not_prune(tmp_path, monkeypatch, caplog):
    from quotacanvas.cache_pruning import CachePruner
    config = tmp_path / 'config.toml'
    config.write_text('')
    cfg = load_config(config)
    last = tmp_path / 'last-good.json'
    LastGood(last).set(ProviderUsage('glm@removed', 'removed', [], None, NOW))
    monkeypatch.setattr(detect_cache, 'DETECT_CACHE_PATH', tmp_path / 'detect-cache.json')
    before = last.read_bytes()
    pruner = CachePruner()
    pruner.schedule(cfg)
    assert not pruner.run_if_stable(cfg, last)
    assert last.read_bytes() == before
    from quotacanvas.i18n import translations
    assert any(message in caplog.text for message in translations('cli.cache_pruning_empty_config'))


def test_nonempty_config_can_remove_last_account(tmp_path, monkeypatch):
    from quotacanvas.cache_pruning import CachePruner
    config = tmp_path / 'config.toml'
    config.write_text('[display]\nbrightness = 50\n')
    cfg = load_config(config)
    last = tmp_path / 'last-good.json'
    LastGood(last).set(ProviderUsage('glm@removed', 'removed', [], None, NOW))
    monkeypatch.setattr(detect_cache, 'DETECT_CACHE_PATH', tmp_path / 'detect-cache.json')
    pruner = CachePruner()
    pruner.schedule(cfg)
    assert pruner.run_if_stable(cfg, last)
    assert json.loads(last.read_text()) == {}


def test_run_prunes_only_default_paths_after_next_cycle(tmp_path, monkeypatch):
    import pytest
    from quotacanvas import config as config_module
    from quotacanvas.history import History

    class StopLoop(Exception):
        pass

    config = tmp_path / 'config.toml'
    config.write_text('[display]\nsleep_with_mac = false\n[service_status]\nenabled = false\n')
    last = tmp_path / 'last-good.json'
    cache = tmp_path / 'detect-cache.json'
    monkeypatch.setattr(config_module, 'DEFAULT_PATH', config)
    monkeypatch.setattr(cli, 'DEFAULT_PATH', config)
    monkeypatch.setattr(cli, 'STATUS_PATH', tmp_path / 'status.json')
    monkeypatch.setattr(detect_cache, 'DETECT_CACHE_PATH', cache)
    monkeypatch.setattr(cli, 'History', lambda *args, **kwargs: History(tmp_path / 'history.jsonl'))
    monkeypatch.setattr(cli.Poller, 'fetch', lambda self, now: [])
    monkeypatch.setattr(cli, '_update_detect_cache', lambda *args: None)
    monkeypatch.setattr(cli, '_render_frame', lambda *args, **kwargs: None)
    monkeypatch.setattr(cli, '_output', lambda img, screen, out: screen)
    monkeypatch.setattr(cli, '_write_app_files', lambda *args, **kwargs: None)
    monkeypatch.setattr(cli.app_watchdog, 'check', lambda: None)
    monkeypatch.setattr(cli.macpower, 'start_watch', lambda *args: None)
    monkeypatch.setattr(cli.macpower, 'display_asleep', lambda: False)

    for options, should_remove in (([], True), (['--config', str(config)], False),
                                   (['--history', str(tmp_path / 'other.jsonl')], False)):
        LastGood(last).set(ProviderUsage('glm@removed', 'removed', [], None, NOW))
        detect_cache.write_cache([{'provider': 'glm@removed', 'detected': True,
                                   'needs_key': True, 'windows': []}], NOW, path=cache)
        cycles = []
        def wait(*args):
            cycles.append('glm@removed' in json.loads(last.read_text()))
            if len(cycles) == 2:
                raise StopLoop()
            return ''
        monkeypatch.setattr(cli, 'wait_for_wakeup', wait)
        with pytest.raises(StopLoop):
            cli.main(['--no-screen', *options, 'run'])
        assert cycles == [True, not should_remove]
        assert ('glm@removed' in {e['provider'] for e in detect_cache.read_cache(cache)['services']}) is not should_remove


def test_whitespace_and_comment_only_configs_preserve_caches(tmp_path, monkeypatch, caplog):
    from quotacanvas.cache_pruning import CachePruner
    from quotacanvas.i18n import translations
    config = tmp_path / 'config.toml'
    last = tmp_path / 'last-good.json'
    cache = tmp_path / 'detect-cache.json'
    LastGood(last).set(ProviderUsage('glm@removed', 'removed', [], None, NOW))
    detect_cache.write_cache([{'provider': 'glm@removed', 'detected': True,
                               'needs_key': True, 'windows': []}], NOW, path=cache)
    monkeypatch.setattr(detect_cache, 'DETECT_CACHE_PATH', cache)
    before = last.read_bytes(), cache.read_bytes()
    for content in ('\n', '   \n', '# comment\n', '  # comment\n\n'):
        caplog.clear()
        config.write_text(content)
        cfg = load_config(config)
        pruner = CachePruner()
        pruner.schedule(cfg)
        assert not pruner.run_if_stable(cfg, last)
        assert (last.read_bytes(), cache.read_bytes()) == before
        assert any(message in caplog.text for message in translations('cli.cache_pruning_empty_config'))
