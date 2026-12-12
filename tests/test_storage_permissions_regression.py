import os
import stat
from datetime import datetime, timedelta, timezone

from quotacanvas.history import History
from quotacanvas.lastgood import LastGood
from quotacanvas.models import ProviderUsage, Window
from quotacanvas.periods import ClosedPeriod
from quotacanvas.status import write_status

def test_private_status_mode_does_not_relax_existing(tmp_path):
    path = tmp_path / 'status.json'
    old = os.umask(0)
    try:
        write_status({}, path)
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        path.chmod(0o644)
        write_status({}, path)
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        path.chmod(0o400)
        write_status({}, path)
        assert stat.S_IMODE(path.stat().st_mode) == 0o400
    finally:
        os.umask(old)


def test_private_storage_and_shared_export(tmp_path):
    from quotacanvas.history_export import write_text
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    old = os.umask(0)
    try:
        history = History(tmp_path / "history.jsonl")
        window = Window("p", "k", "label", 1, now + timedelta(hours=1), timedelta(hours=1))
        history.record([window], now=now)
        history.periods.record_closed("p:k", now, 1, now)
        history._pending_periods = [ClosedPeriod("p:k", now, 1, now)]
        assert history._persist_pending()
        LastGood(tmp_path / "last.json").set(ProviderUsage("p", "P", [window], None, now))
        for path in (history.path, history.periods.path, history._pending_path, tmp_path / "last.json"):
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
        export = tmp_path / "export.json"
        write_text(export, "data")
        assert stat.S_IMODE(export.stat().st_mode) == 0o666
    finally:
        os.umask(old)


def test_routing_state_files_are_private_on_create_and_replace(tmp_path):
    from quotacanvas import gate
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    burn, off = tmp_path / 'burn.json', tmp_path / 'off.json'
    old = os.umask(0)
    try:
        gate.store_burn(burn, 'grok', now + timedelta(hours=1), now)
        gate.store_off(off, 'grok')
        for path in (burn, off):
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
            path.chmod(0o644)
        gate.store_burn(burn, 'glm', now + timedelta(hours=1), now)
        gate.store_off(off, 'glm')
        for path in (burn, off):
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
            path.chmod(0o400)
        gate.clear_burn(burn, 'glm', now)
        gate.clear_off(off, 'glm')
        assert all(stat.S_IMODE(path.stat().st_mode) == 0o400 for path in (burn, off))
    finally:
        os.umask(old)
