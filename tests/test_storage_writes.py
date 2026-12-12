from datetime import datetime, timedelta, timezone
import json
import multiprocessing
from pathlib import Path

import pytest

from quotacanvas import cli, history as history_mod, periods as periods_mod
from quotacanvas.history import History, encode_sample
from quotacanvas.lastgood import LastGood
from quotacanvas.models import ProviderUsage, Sample, Window
from quotacanvas.periods import Periods


NOW = datetime(2026, 11, 1, tzinfo=timezone.utc)
HOUR = timedelta(hours=1)


def window(pid="claude", used=10, reset=None):
    return Window(pid, "weekly", "Weekly", used, reset, HOUR)


def usage(pid, at, *, error=None):
    return ProviderUsage(pid, pid, [window(pid)], error=error, fetched_at=at)


@pytest.mark.parametrize("tail, old_values", [
    ("empty", []), ("valid", [1]), ("terminated", [1]), ("partial", []),
])
def test_append_after_interrupted_line(tmp_path, tail, old_values):
    path = tmp_path / "history.jsonl"
    line = encode_sample(Sample("claude:weekly", NOW - HOUR, 1, None))
    path.write_text({"empty": "", "valid": line, "terminated": line + "\n",
                     "partial": line[:20]}[tail], encoding="utf-8")
    History(path).record([window()], NOW)
    assert [s.used_percent for s in History(path).all_samples()] == old_values + [10]


def test_double_failure_keeps_old_sample_for_retry(tmp_path, monkeypatch):
    path = tmp_path / "history.jsonl"
    previous_at = NOW - timedelta(days=2)
    History(path).record([window(used=65, reset=NOW)], previous_at)
    current = window(used=5, reset=NOW + HOUR)

    def fail(*args, **kwargs):
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(periods_mod, "atomic_write", fail)
        patch.setattr(history_mod, "atomic_write", fail)
        assert History(path, retention_days=1).record([current], NOW) == []
    assert [s.used_percent for s in History(path).all_samples()] == [65]
    restarted = History(path, retention_days=1)
    assert len(restarted.record([current], NOW + HOUR)) == 1
    assert [(p.resets_at, p.used) for p in restarted.periods.all_periods()] == [(NOW, 65)]


@pytest.mark.parametrize("store_type", [History, Periods])
def test_stat_error_after_cached_missing_is_reported(tmp_path, monkeypatch, store_type):
    path = tmp_path / "missing.jsonl"
    store = store_type(path)
    read = store.all_samples if isinstance(store, History) else store.all_periods
    assert read() == []
    original_stat = Path.stat

    def fail_stat(self, *args, **kwargs):
        if self == path:
            raise PermissionError("test stat failure")
        return original_stat(self, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "stat", fail_stat)
        assert read() == []
        assert isinstance(store.read_error, PermissionError)
    assert read() == []
    assert store.read_error is None


def test_prune_retries_after_read_error(tmp_path, monkeypatch):
    path = tmp_path / "history.jsonl"
    writer = History(path, retention_days=1)
    History(path).record([window()], NOW - timedelta(days=2))
    original_read = Path.read_bytes

    def fail_read(self):
        if self == path:
            raise PermissionError("test read failure")
        return original_read(self)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_bytes", fail_read)
        assert writer.record([], NOW) == []
        assert isinstance(writer.read_error, PermissionError)
    writer.record([], NOW + timedelta(minutes=1))
    assert History(path).all_samples() == []


def test_poller_reads_history_once_per_cycle(tmp_path, monkeypatch):
    history = History(tmp_path / "history.jsonl")
    history.record([window(reset=NOW), window("codex", reset=NOW)], NOW - HOUR)
    reads = []
    original_read = history._read_file

    def count_read():
        reads.append(True)
        return original_read()

    fetched = [
        ProviderUsage(pid, pid, [window(pid, used=2, reset=NOW + HOUR)], fetched_at=NOW)
        for pid in ("claude", "codex")
    ] + [usage("glm", NOW, error="HTTP 503")]
    monkeypatch.setattr(history, "_read_file", count_read)
    monkeypatch.setattr(cli.providers, "fetch_all", lambda *args, **kwargs: fetched)
    cli.Poller(history, enabled={"claude", "codex", "glm", "zai"}).fetch(NOW)
    assert len(reads) == 1
    assert {p.window_id for p in history.periods.all_periods()} == {
        "claude:weekly", "codex:weekly",
    }
    assert len(History(history.path).all_samples()) == 4


def test_lastgood_merges_services_and_rejects_older_observation(tmp_path):
    path = tmp_path / "last-good.json"
    one, two = LastGood(path), LastGood(path)
    two.set(usage("codex", NOW + HOUR))
    one.set(usage("claude", NOW))
    one.set(usage("codex", NOW))
    assert {pid: u.fetched_at for pid, u in LastGood(path).data.items()} == {
        "claude": NOW, "codex": NOW + HOUR,
    }


def test_older_success_keeps_newer_backoff_and_peer_sees_it(tmp_path, monkeypatch):
    history = History(tmp_path / "history.jsonl")
    one = cli.Poller(history, enabled={"claude"})
    two = cli.Poller(history, enabled={"claude", "codex"})
    readonly = cli.Poller(history, enabled={"claude"}, record=False)
    later = NOW + timedelta(minutes=1)
    calls = []

    def fetch(now, enabled, **kwargs):
        calls.append(enabled)
        if now == NOW:
            two.fetch(later)
            return [usage("claude", now)]
        return [usage(pid, now, error="HTTP 429") for pid in enabled]

    monkeypatch.setattr(cli.providers, "fetch_all", fetch)
    one.fetch(NOW)
    path = tmp_path / "rate-limit.json"
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert set(saved) == {"claude", "codex"}
    assert readonly._backing_off("claude", later)
    assert one._backing_off("claude", later)
    assert not one._backing_off("claude", later + HOUR)
    assert len(calls) == 2


def _run_transaction(kind, path, provider, connection, *, pause=False,
                     periods_path=None):
    """Stop the first replacement at commit and signal when a peer opens its lock."""
    store = Periods(path) if kind == "periods" else History(
        path, periods_path=periods_path, retention_days=1)
    if pause:
        module = periods_mod if kind in {"periods", "custom"} else history_mod
        replace = module.atomic_write

        def paused_write(target, write, **kwargs):
            if target == (periods_path or path):
                connection.send("before-replace")
                assert connection.recv() == "continue"
            return replace(target, write, **kwargs)

        module.atomic_write = paused_write
    else:
        open_path = Path.open

        def observe_lock(self, *args, **kwargs):
            if self.name == ".history-storage.lock":
                connection.send("locking")
            return open_path(self, *args, **kwargs)

        Path.open = observe_lock
        if kind == "history":
            def fail_periods(*args, **kwargs):
                raise OSError("test periods failure")

            periods_mod.atomic_write = fail_periods

    connection.send("ready")
    assert connection.recv() == "start"
    if kind == "periods":
        result = store.record_closed(f"{provider}:weekly", NOW, 10, NOW)
    else:
        result = len(store.record([window(provider, used=20, reset=NOW + HOUR)], NOW))
    connection.send(("done", result))


def _receive(connection):
    assert connection.poll(10), "writer did not reach the expected synchronization point"
    return connection.recv()


def _overlap_writers(first, second, *, first_periods_path=None):
    context = multiprocessing.get_context("spawn")
    processes = []
    try:
        for arguments, pause in ((second, False), (first, True)):
            parent, child = context.Pipe()
            process = context.Process(target=_run_transaction, args=(*arguments, child),
                                      kwargs={"pause": pause,
                                              "periods_path": first_periods_path if pause else None})
            process.start()
            child.close()
            processes.append((process, parent))
            assert _receive(parent) == "ready"

        (_, peer), (_, leader) = processes
        leader.send("start")
        assert _receive(leader) == "before-replace"
        peer.send("start")
        peer_stage = _receive(peer)
        leader.send("continue")
        leader_result = _receive(leader)
        peer_result = _receive(peer) if peer_stage == "locking" else peer_stage

        for process, _ in processes:
            process.join(10)
            assert process.exitcode == 0
        assert peer_stage == "locking"
        return leader_result[1], peer_result[1]
    finally:
        for process, connection in processes:
            connection.close()
            if process.is_alive():
                process.terminate()
                process.join(10)


@pytest.mark.parametrize("second_provider", ["claude", "codex"])
def test_period_writers_keep_distinct_periods_and_deduplicate(tmp_path, second_provider):
    path = tmp_path / "periods.jsonl"
    assert _overlap_writers(("periods", path, "claude"),
                            ("periods", path, second_provider)) == (True, True)
    assert [p.window_id for p in Periods(path).all_periods()] == sorted(
        {f"{pid}:weekly" for pid in ("claude", second_provider)})


def test_custom_periods_path_uses_same_lock_as_direct_writer(tmp_path):
    periods_path = tmp_path / "other" / "custom.jsonl"
    history_path = tmp_path / "history.jsonl"
    History(history_path, periods_path=periods_path).record(
        [window(reset=NOW)], NOW - HOUR)
    assert _overlap_writers(("custom", history_path, "claude"),
                            ("periods", periods_path, "codex"),
                            first_periods_path=periods_path) == (1, True)
    assert {p.window_id for p in Periods(periods_path).all_periods()} == {
        "claude:weekly", "codex:weekly",
    }


def test_prune_append_and_pending_retry_keep_every_update(tmp_path, monkeypatch):
    path = tmp_path / "history.jsonl"
    seed = History(path)
    seed.record([window(used=1)], NOW - timedelta(days=2))
    seed.record([window("codex", used=30, reset=NOW),
                 window("glm", used=40, reset=NOW)], NOW - HOUR)

    def fail_periods(*args, **kwargs):
        raise OSError("test periods failure")

    with monkeypatch.context() as patch:
        patch.setattr(periods_mod, "atomic_write", fail_periods)
        seed.record([window("glm", used=50, reset=NOW + HOUR)], NOW - HOUR // 2)

    assert _overlap_writers(("history", path, "claude"), ("history", path, "codex")) == (1, 1)
    restarted = History(path)
    assert [sample.used_percent for sample in restarted.samples("claude:weekly")] == [20]
    assert [sample.used_percent for sample in restarted.samples("codex:weekly")] == [30, 20]
    assert [p.window_id for p in restarted.periods.all_periods()] == ["glm:weekly"]
    restarted.record([], NOW + HOUR)
    assert [(p.window_id, p.used) for p in restarted.periods.all_periods()] == [
        ("glm:weekly", 40), ("codex:weekly", 30),
    ]
    assert not (tmp_path / "periods-pending.json").exists()


def _store_last_good(path, provider, at, connection):
    store = LastGood(path)
    connection.send("ready")
    assert connection.recv() == "write"
    store.set(usage(provider, at))
    connection.send("done")


def test_two_processes_merge_last_good_from_stale_instances(tmp_path):
    path = tmp_path / "last-good.json"
    context = multiprocessing.get_context("spawn")
    processes = []
    try:
        for pid, at in (("claude", NOW), ("codex", NOW + HOUR)):
            parent, child = context.Pipe()
            process = context.Process(target=_store_last_good, args=(path, pid, at, child))
            process.start()
            child.close()
            processes.append((process, parent))
            assert _receive(parent) == "ready"
        for process, connection in reversed(processes):
            connection.send("write")
            assert _receive(connection) == "done"
            process.join(10)
            assert process.exitcode == 0
    finally:
        for process, connection in processes:
            connection.close()
            if process.is_alive():
                process.terminate()
                process.join(10)
    assert {pid: u.fetched_at for pid, u in LastGood(path).data.items()} == {
        "claude": NOW, "codex": NOW + HOUR,
    }


def test_backoff_updates_keep_other_providers_and_local_wait_on_read_error(tmp_path, monkeypatch):
    history = History(tmp_path / "history.jsonl")
    one, two = cli.Poller(history), cli.Poller(history)
    one._start_backoff(usage("claude", NOW, error="HTTP 429"), NOW)
    two._start_backoff(usage("codex", NOW, error="HTTP 429"), NOW)
    path = tmp_path / "rate-limit.json"
    before = path.read_bytes()
    assert set(json.loads(before)) == {"claude", "codex"}

    def fail_read():
        raise PermissionError("test backoff read failure")

    with monkeypatch.context() as patch:
        patch.setattr(one, "_read_backoff_file", fail_read)
        assert one._backing_off("claude", NOW)
        one._start_backoff(usage("glm", NOW, error="HTTP 429"), NOW)
    assert path.read_bytes() == before
    assert one._backing_off("glm", NOW)


def test_legacy_backoff_cap_does_not_slide_at_each_poll(tmp_path):
    history = History(tmp_path / "history.jsonl")
    path = tmp_path / "rate-limit.json"
    path.write_text(json.dumps({
        "claude": {"until": (NOW + 10 * HOUR).isoformat(), "count": 2},
    }), encoding="utf-8")
    poller = cli.Poller(history)
    assert poller._backing_off("claude", NOW)
    assert poller._backing_off("claude", NOW + HOUR / 2)
    assert not poller._backing_off("claude", NOW + HOUR)


def test_out_of_order_history_sample_does_not_close_the_newer_period(tmp_path):
    writer = History(tmp_path / "history.jsonl")
    writer.record([window(reset=NOW + 2 * HOUR)], NOW + HOUR)
    writer.record([window(reset=NOW + HOUR)], NOW)
    assert len(writer.all_samples()) == 2
    assert writer.periods.all_periods() == []
