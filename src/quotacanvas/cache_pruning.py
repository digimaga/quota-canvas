"""Remove persisted identities that no longer exist in a valid configuration."""

import json
import logging
from pathlib import Path

from . import detect_cache
from .accounts import account_identity
from .atomic import atomic_write, private_mode
from .i18n import t
from .platform_support.config_lock import file_lock

log = logging.getLogger('quotacanvas')


def removed_keys(keys, configured):
    """Only named accounts and local services have removable identities.

    Built-in providers are implicit in configuration and may be disabled, while
    unknown IDs are retained for compatibility with other writers or versions.
    """
    return {key for key in keys if (account_identity(key) is not None or key.startswith('local:'))
            and key not in configured}


def configured_keys(cfg):
    return set(cfg.providers.accounts) | {'local:' + name for name in cfg.providers.local}


def prune_lastgood(path, configured):
    path = Path(path)
    if not path.exists():
        return
    with file_lock(path):
        with path.open(encoding='utf-8') as handle:
            data = json.load(handle)
        if not isinstance(data, dict):
            raise ValueError('invalid last-good format')
        removed = removed_keys(data, configured)
        if removed:
            for key in removed:
                del data[key]
            raw = json.dumps(data, ensure_ascii=False, indent=1).encode('utf-8')
            atomic_write(path, lambda handle: handle.write(raw), mode=private_mode(path))


def prune_detect(path, configured):
    path = Path(path)
    if not path.exists():
        return
    # Match detect_cache.write_cache's lock, which differs from file_lock's.
    with path.with_name(path.name + '.lock').open('a+b') as lock:
        if detect_cache.fcntl is not None:
            detect_cache.fcntl.flock(lock.fileno(), detect_cache.fcntl.LOCK_EX)
        try:
            data = detect_cache.read_cache(path)
            if data is None:
                raise ValueError('invalid detect-cache format')
            removed = removed_keys((e['provider'] for e in data['services']), configured)
            if removed:
                data['services'] = [e for e in data['services'] if e['provider'] not in removed]
                raw = (json.dumps(data, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
                atomic_write(path, lambda handle: handle.write(raw), mode=private_mode(path))
        finally:
            if detect_cache.fcntl is not None:
                detect_cache.fcntl.flock(lock.fileno(), detect_cache.fcntl.LOCK_UN)


def prune_caches(cfg, lastgood_path):
    # A missing config is loaded as defaults, but does not prove removal.
    if cfg._state is None:
        return
    configured = configured_keys(cfg)
    for prune, path in ((prune_lastgood, lastgood_path),
                        (prune_detect, detect_cache.DETECT_CACHE_PATH)):
        try:
            prune(path, configured)
        except (OSError, ValueError) as exc:
            log.warning('Cache pruning failed for %s: %s', path.name, exc)


class CachePruner:
    """Prune only after the same successfully loaded file survives another cycle."""

    def __init__(self):
        self.pending = None

    def schedule(self, cfg):
        self.pending = cfg._state

    def run_if_stable(self, cfg, lastgood_path):
        state = self.pending
        self.pending = None
        if state is None or state != cfg._state or cfg.is_stale():
            return False
        if state[1] == 0:
            log.warning('%s', t('cli.cache_pruning_empty_config'))
            return False
        prune_caches(cfg, lastgood_path)
        return True
