from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json

import pytest
from quotacanvas.notifications import AUTO_REFRESH_RELOGIN_SECONDS, plan
from quotacanvas import cli, providers, status
from quotacanvas.config import load_config
from quotacanvas.models import ProviderUsage
from quotacanvas.i18n import t

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
RESET = '2026-01-02T00:00:00+00:00'
CARD = {'id': 'glm:5h', 'provider': 'glm', 'name': 'GLM', 'label': '5h', 'status': 'over', 'resets_at': RESET}
CREDIT = {'title': 'reset', 'expires_at': '2026-01-02T00:00:00+00:00'}


def test_first_snapshot_only_credit_and_key_matches_swift():
    current = {'cards': [CARD], 'reset_credits': {'glm': [CREDIT]}}
    candidates = plan(None, current, NOW, set())
    assert [(c['kind'], c['key']) for c in candidates] == [('credit', 'credit|glm|reset|' + CREDIT['expires_at'])]
    assert candidates[0]['name'] == 'GLM'
    assert plan(None, current, NOW, {candidates[0]['key']}) == []


def test_transition_keys_tolerance_bucket_and_deduplication():
    previous = {'cards': [{**CARD, 'status': 'go', 'resets_at': '2026-01-01T23:58:59+00:00'}]}
    current = {'cards': [{**CARD, 'burst_exhausts_at': '2026-01-01T10:00:00+00:00'}]}
    candidates = plan(previous, current, NOW, set())
    period = int(datetime.fromisoformat(RESET).timestamp() / 300)
    assert [(c['kind'], c['key']) for c in candidates] == [
        ('status', f'status|glm:5h|{period}|over'),
        ('reset', f'reset|glm:5h|{period}'),
        ('burst', f'burst|glm:5h|{period}')]
    assert plan(previous, current, NOW, {c['key'] for c in candidates}) == []
    previous['cards'][0]['resets_at'] = '2026-01-01T23:59:00+00:00'
    assert [c['kind'] for c in plan(previous, current, NOW, set())] == ['status', 'burst']


def test_same_status_new_period_and_fallback_id():
    current = {'cards': [{'provider': '', 'label': '', 'status': 'exhausted', 'resets_at': RESET}]}
    candidates = plan({'cards': []}, current, NOW, set())
    assert candidates[0]['key'].startswith('status|||')
    assert plan(current, current, NOW, set()) == []
    # 同じ status のまま resets だけ変わった (= 新しい期間) は status 通知を出す。
    # ここを通さないと notifications.py の not _same_reset(...) 条件を削っても緑になる。
    previous = {'cards': [{'provider': '', 'label': '', 'status': 'exhausted',
                           'resets_at': '2026-01-01T00:00:00+00:00'}]}
    assert [c['kind'] for c in plan(previous, current, NOW, set())] == ['status', 'reset']


@pytest.mark.parametrize('expires, count', [
    ('2026-01-01T00:00:00+00:00', 0), ('2026-01-02T00:00:00+00:00', 1),
    ('2026-01-02T00:00:01+00:00', 0), ('bad', 0)])
def test_credit_window(expires, count):
    assert len(plan(None, {'reset_credits': {'glm': [{'expires_at': expires}]}}, NOW, set())) == count


def test_notifications_cli(monkeypatch, capsys, tmp_path):
    import io
    payload = {'previous': None, 'current': {'reset_credits': {'glm': [CREDIT]}},
               'now': NOW.isoformat(), 'notified': []}
    monkeypatch.setattr('sys.stdin', io.StringIO(json.dumps(payload)))
    assert cli.main(['--config', str(tmp_path / 'config.toml'), 'notifications-plan']) == 0
    assert json.loads(capsys.readouterr().out)['candidates'][0]['kind'] == 'credit'


_VALID_PAYLOAD = {'previous': None, 'current': {'reset_credits': {'glm': [CREDIT]}},
                  'now': NOW.isoformat(), 'notified': []}


@pytest.mark.parametrize('payload', [
    {'previous': None, 'now': NOW.isoformat(), 'notified': []},   # current 欠落
    {**_VALID_PAYLOAD, 'current': 'bad'},                         # current が非 object
    {**_VALID_PAYLOAD, 'previous': 'bad'},                        # previous が非 object
    {**_VALID_PAYLOAD, 'now': 'bad'},                             # now が ISO でも数値でもない
    {**_VALID_PAYLOAD, 'now': True},                              # now が bool (数値扱いしない)
    {**_VALID_PAYLOAD, 'now': float('nan')},                      # now が非有限
    {**_VALID_PAYLOAD, 'notified': 'not-a-list'},                 # notified が配列でない
    {**_VALID_PAYLOAD, 'notified': ['k', 1]},                     # notified に非文字列
    {**_VALID_PAYLOAD, 'settings': 'bad'},                         # settings が非 object
])
def test_notifications_cli_rejects_bad_input(monkeypatch, capsys, tmp_path, payload):
    import io
    monkeypatch.setattr('sys.stdin', io.StringIO(json.dumps(payload)))
    rc = cli.main(['--config', str(tmp_path / 'config.toml'), 'notifications-plan'])
    assert rc != 0
    error = json.loads(capsys.readouterr().out)['error']
    # 入力検証そのもので弾かれたことを文言で確認する (検証が抜けても plan 内の
    # TypeError が error JSON になるため、非0終了だけでは区別できない)
    assert any(word in error for word in ('current', 'previous', 'now', 'notified', 'settings'))


def test_legacy_swift_planner_fixture():
    # Keys captured from the original Swift NotificationPlanner for these snapshots.
    previous = {'cards': [{**CARD, 'status': 'go', 'resets_at': '2026-01-01T23:58:59+00:00'}]}
    current = {'cards': [{**CARD, 'burst_exhausts_at': '2026-01-01T10:00:00+00:00'}],
               'reset_credits': {'glm': [CREDIT]}}
    credit = 'credit|glm|reset|2026-01-02T00:00:00+00:00'
    assert [c['key'] for c in plan(None, current, NOW, set())] == [credit]
    assert [c['key'] for c in plan(previous, current, NOW, set())] == [
        'status|glm:5h|5891040|over', 'reset|glm:5h|5891040',
        'burst|glm:5h|5891040', credit]


def test_malformed_credits_field_matches_swift_optional_decode():
    current = {'reset_credits': {'glm': [CREDIT], 'codex': 'invalid'}}
    assert plan(None, current, NOW, set()) == []


def test_submillisecond_credit_boundary():
    expires = NOW.isoformat()
    status = {'reset_credits': {'glm': [{'expires_at': expires}]}}
    assert len(plan(None, status, NOW.timestamp() - 0.0001, set())) == 1
    assert plan(None, status, NOW.timestamp(), set()) == []


def test_estimated_reset_replaced_by_api_time_is_not_notified_again():
    # リセット済みとみなした周回 (推定時刻) → API の実際の時刻: リセット通知は 1 回だけ
    old = {**CARD, 'status': 'go', 'resets_at': '2026-01-01T00:00:00+00:00'}
    estimated = {**CARD, 'status': 'fresh', 'resets_at': '2026-01-08T00:00:00+00:00',
                 'reset_estimated': True}
    actual = {**CARD, 'status': 'fresh', 'resets_at': '2026-01-08T00:20:00+00:00'}
    first = plan({'cards': [old]}, {'cards': [estimated]}, NOW, set())
    assert [c['kind'] for c in first] == ['reset']
    assert plan({'cards': [estimated]}, {'cards': [actual]}, NOW, set()) == []


def test_estimated_reset_already_passed_still_notifies_next_period():
    # 推定した次回時刻も過ぎた (長いスリープ後など) なら、次の期間へのリセットは通知する
    estimated = {**CARD, 'status': 'fresh', 'resets_at': '2025-12-31T00:00:00+00:00',
                 'reset_estimated': True}
    actual = {**CARD, 'status': 'fresh', 'resets_at': '2026-01-07T00:00:00+00:00'}
    assert [c['kind'] for c in plan({'cards': [estimated]}, {'cards': [actual]}, NOW, set())] == ['reset']


# --- relogin / leftover notifications -----------------------------------------


def _fetch_status(error=None, kind=None, failed_at='2026-01-01T00:00:00+00:00', **extra):
    entry = {'error': error, 'stale_error': None, 'error_kind': kind,
             'retry_after': None, 'failed_at': failed_at}
    entry.update(extra)
    return {'provider_fetches': {'glm': entry},
            'errors': ([{'provider': 'glm', 'name': 'GLM', 'error': error}] if error else [])}


def test_relogin_start_continue_recovery_and_refailure():
    failing = _fetch_status('HTTP 401 secret-token', 'relogin')
    ok = _fetch_status(None, None, None)
    first = plan(ok, failing, NOW, set())
    assert [(c['kind'], c['provider'], c['name']) for c in first] == [('relogin', 'glm', 'GLM')]
    assert first[0]['key'] == 'relogin|glm|2026-01-01T00:00:00+00:00'
    assert 'secret-token' not in json.dumps(first, ensure_ascii=False)
    assert 'HTTP 401' not in json.dumps(first, ensure_ascii=False)
    # 同じ失敗の継続中は繰り返さない。成功へ戻ったあとの別の失敗では再度出る。
    assert plan(failing, failing, NOW, set()) == []
    # 成功へ戻ったあと、失敗開始時刻が更新された失敗では再度通知できる。
    later = _fetch_status('HTTP 401', 'relogin', failed_at='2026-01-01T01:00:00+00:00')
    second = plan(ok, later, NOW, {first[0]['key']})
    assert [c['key'] for c in second] == ['relogin|glm|2026-01-01T01:00:00+00:00']
    assert plan(failing, later, NOW, {first[0]['key']}) == second  # 復旧時の画面更新を見逃した場合
    # transient を挟んでも成功へは戻っていない。同じ失敗開始時刻の relogin を再通知しない。
    transient = _fetch_status('HTTP 503', 'transient', failed_at='2026-01-01T00:00:00+00:00')
    assert plan(transient, failing, NOW, {first[0]['key']}) == []
    # 初回観測（アプリ再起動など）では、配信済み key を再通知しない。
    assert plan(None, failing, NOW, {first[0]['key']}) == []


def test_relogin_initial_snapshot_and_transient_is_silent():
    failing = _fetch_status('HTTP 401', 'relogin')
    assert [c['kind'] for c in plan(None, failing, NOW, set())] == ['relogin']
    legacy = _fetch_status('HTTP 401', 'relogin', failed_at=None)
    initial = plan(None, legacy, NOW, set())
    assert [c['kind'] for c in initial] == ['relogin']
    assert plan(None, legacy, NOW, {initial[0]['key']}) == []
    classified = _fetch_status(None, 'relogin')
    assert [c['kind'] for c in plan(None, classified, NOW, set())] == ['relogin']
    transient = _fetch_status('HTTP 503', 'transient')
    assert plan(None, transient, NOW, set()) == []
    assert plan(_fetch_status(None, None, None), transient, NOW, set()) == []


@pytest.mark.parametrize('field, error', [
    ('error', 'Token expired (auto-refreshing)'),
    ('stale_error', 'ログインの期限切れ（自動更新中）'),
    ('error', 'token_expired_refreshing'),
])
def test_auto_refresh_failure_becomes_relogin_after_fifteen_minutes(field, error):
    assert AUTO_REFRESH_RELOGIN_SECONDS == 15 * 60
    started_at = NOW - timedelta(minutes=30)
    started = started_at.isoformat()

    def auto_status(observed_at):
        return _fetch_status(
            error if field == 'error' else None, 'transient', failed_at=started,
            last_attempt_at=observed_at.isoformat(),
            stale_error=error if field == 'stale_error' else None)

    just_before = started_at + timedelta(seconds=AUTO_REFRESH_RELOGIN_SECONDS - 1)
    early = auto_status(just_before)
    assert plan(None, early, just_before, set()) == []

    due_at = started_at + timedelta(seconds=AUTO_REFRESH_RELOGIN_SECONDS)
    due = auto_status(due_at)
    initial = plan(None, due, due_at, set())
    assert [c['kind'] for c in initial] == ['relogin']
    first = plan(early, due, due_at, set())
    assert [c['key'] for c in first] == [initial[0]['key']]
    assert first[0]['key'] == 'relogin|glm|' + started
    assert error not in json.dumps(first, ensure_ascii=False)

    # 15分を越えた同じ failed_at の継続では繰り返さない。配信済み key でも重複しない。
    continuing_at = due_at + timedelta(minutes=5)
    continuing = auto_status(continuing_at)
    assert plan(due, continuing, continuing_at, set()) == []
    assert plan(None, continuing, continuing_at, {first[0]['key']}) == []

    # 成功を挟んだあとの再発は別の failed_at なので、15分経過後に再通知できる。
    ok = _fetch_status(None, None, None)
    later_start_at = continuing_at + timedelta(minutes=1)
    later_due_at = later_start_at + timedelta(seconds=AUTO_REFRESH_RELOGIN_SECONDS)
    later = _fetch_status(
        error if field == 'error' else None, 'transient', failed_at=later_start_at.isoformat(),
        last_attempt_at=later_due_at.isoformat(),
        stale_error=error if field == 'stale_error' else None)
    second = plan(ok, later, later_due_at, {first[0]['key']})
    assert [c['key'] for c in second] == ['relogin|glm|' + later_start_at.isoformat()]


def test_auto_refresh_failure_without_failed_at_does_not_escalate():
    error = 'Token expired (auto-refreshing)'
    due_at = NOW + timedelta(minutes=15)
    status = _fetch_status(error, 'transient', failed_at=None,
                           last_attempt_at=due_at.isoformat())
    assert plan(None, status, due_at, set()) == []


def test_legacy_doctor_classification_does_not_notify_for_missing_credentials():
    legacy = _fetch_status(t('providers.no_credentials'), 'relogin', failed_at=None)
    assert plan(None, legacy, NOW, set()) == []


@pytest.mark.parametrize('source', ['provider_fetches', 'errors', 'cards'])
def test_additional_account_relogin_is_excluded(source):
    account = {'provider': 'glm@work', 'error': 'HTTP 401', 'error_kind': 'relogin'}
    payload = {'glm@work': account} if source == 'provider_fetches' else [account]
    assert plan(None, {source: payload}, NOW, set()) == []


def test_relogin_can_read_card_side_classification_without_error_text():
    previous = {'cards': [{'id': 'glm:weekly', 'provider': 'glm', 'name': 'GLM'}]}
    current = {'updated_at': '2026-01-01T00:00:00+00:00',
               'cards': [{'id': 'glm:weekly', 'provider': 'glm', 'name': 'GLM',
                          'stale_error': 'HTTP 401 secret-token', 'error_kind': 'relogin'}]}
    candidates = plan(previous, current, NOW, set())
    assert [c['kind'] for c in candidates] == ['relogin']
    assert candidates[0]['key'] == 'relogin|glm|2026-01-01T00:00:00+00:00'
    assert 'secret-token' not in json.dumps(candidates, ensure_ascii=False)


def _leftover_status(reset_hours=12, leftover=25.0, length=7 * 86400, **window_extra):
    reset = (NOW + timedelta(hours=reset_hours)).isoformat()
    window = {'id': 'codex:weekly', 'provider': 'codex', 'key': 'weekly',
              'used': 50.0, 'remaining': 50.0, 'status': 'spare', 'resets_at': reset,
              'length': length, 'projected_leftover': leftover, 'leftover_tolerance': 3.0}
    window.update(window_extra)
    card = {'id': 'codex:weekly', 'provider': 'codex', 'name': 'Codex', 'label': '週間'}
    return {'cards': [card], 'windows': [window]}


def test_leftover_candidate_threshold_window_and_key():
    candidates = plan(None, _leftover_status(), NOW, set())
    assert len(candidates) == 1
    candidate = candidates[0]
    assert candidate['kind'] == 'leftover'
    assert candidate['name'] == 'Codex' and candidate['window_label'] == '週間'
    assert candidate['projected_leftover'] == 25.0
    reset_epoch = int((NOW + timedelta(hours=12)).timestamp())
    assert candidate['key'] == f'leftover|codex:weekly|{reset_epoch}'
    assert plan(None, _leftover_status(leftover=19.9), NOW, set()) == []
    assert len(plan(None, _leftover_status(leftover=20.0), NOW, set())) == 1
    assert plan(None, _leftover_status(), NOW, {candidate['key']}) == []
    assert plan(None, _leftover_status(reset_hours=12 + 1 / 3600), NOW, {candidate['key']}) == []


def test_leftover_reset_change_is_another_period_and_short_windows_are_excluded():
    first = plan(None, _leftover_status(), NOW, set())[0]
    changed = plan(None, _leftover_status(reset_hours=13), NOW, {first['key']})
    assert len(changed) == 1 and changed[0]['key'] != first['key']
    assert plan(None, _leftover_status(length=5 * 3600), NOW, set()) == []
    assert plan(None, _leftover_status(part_of='codex:monthly'), NOW, set()) == []


def test_leftover_short_window_of_monthly_provider_is_not_notified():
    """30 日リセットの枠を持つ provider の週間枠は余りを 30 日枠で見るので通知しない
    (30 日枠自身の通知は出す)。"""
    data = _leftover_status()
    for window in data['windows'] + data['cards']:
        window.update(id='opencode:weekly', provider='opencode')
    monthly = dict(data['windows'][0], id='opencode:30d', key='30d', length=30 * 86400)
    data['windows'].append(monthly)
    data['cards'].append(dict(data['cards'][0], id='opencode:30d', label='30日'))
    candidates = plan(None, data, NOW, set())
    assert [c['window_id'] for c in candidates] == ['opencode:30d']


def test_leftover_skips_stale_hidden_and_huge_values():
    assert plan(None, _leftover_status(stale_error='HTTP 503'), NOW, set()) == []
    hidden = _leftover_status()
    hidden['cards'] = []
    assert plan(None, hidden, NOW, set()) == []
    assert plan(None, _leftover_status(leftover=10**10000), NOW, set()) == []
    assert plan(None, _leftover_status(leftover=100.1), NOW, set()) == []
    assert len(plan(None, _leftover_status(leftover=100.0), NOW, set())) == 1


@pytest.mark.parametrize('source', ['windows', 'cards', 'both'])
def test_additional_account_leftover_is_excluded(source):
    current = _leftover_status()
    for field in ('windows', 'cards') if source == 'both' else (source,):
        current[field][0]['provider'] = 'glm@work'
    assert plan(None, current, NOW, set()) == []


def test_leftover_notice_window_and_settings():
    assert len(plan(None, _leftover_status(reset_hours=24), NOW, set())) == 1
    assert plan(None, _leftover_status(reset_hours=25, leftover=25.0), NOW, set()) == []
    assert plan(None, _leftover_status(reset_hours=0), NOW, set()) == []
    settings = {'leftover_min_percent': 30.0}
    assert plan(None, _leftover_status(leftover=25.0), NOW, set(), settings) == []
    assert len(plan(None, _leftover_status(leftover=30.0), NOW, set(), settings)) == 1
    assert plan(None, _leftover_status(), NOW, set(), {'leftover': False}) == []


def test_notification_settings_disable_each_kind_without_changing_defaults():
    previous = {'cards': [{**CARD, 'status': 'go', 'resets_at': '2026-01-01T23:58:59+00:00'}]}
    current = {'cards': [{**CARD, 'burst_exhausts_at': '2026-01-01T10:00:00+00:00'}],
               'reset_credits': {'glm': [CREDIT]}}
    default_kinds = [c['kind'] for c in plan(previous, current, NOW, set())]
    assert default_kinds == ['status', 'reset', 'burst', 'credit']
    disabled = {'status': False, 'reset': False, 'burst': False, 'credit': False}
    assert plan(previous, current, NOW, set(), disabled) == []
    only_status = {**disabled, 'status': True}
    assert [c['kind'] for c in plan(previous, current, NOW, set(), only_status)] == ['status']


def test_notifications_cli_uses_config_toggles(monkeypatch, capsys, tmp_path):
    import io
    config = tmp_path / 'config.toml'
    config.write_text('[notifications]\ncredit = false\n', encoding='utf-8')
    payload = {'previous': None, 'current': {'reset_credits': {'glm': [CREDIT]}},
               'now': NOW.isoformat(), 'notified': []}
    monkeypatch.setattr('sys.stdin', io.StringIO(json.dumps(payload)))
    assert cli.main(['--config', str(config), 'notifications-plan']) == 0
    assert json.loads(capsys.readouterr().out)['candidates'] == []


def test_relogin_uses_real_build_status_provider_fetches(tmp_path):
    cfg = load_config(tmp_path / 'missing.toml')
    started = NOW - timedelta(minutes=5)
    failing_usage = ProviderUsage('glm', 'GLM', [], 'HTTP 401', NOW,
                                  error_kind='relogin', failed_at=started)
    failing = status.build_status(cfg, [], [failing_usage], NOW)
    entry = failing['provider_fetches']['glm']
    assert {'fetched_at', 'last_attempt_at', 'error', 'stale_error', 'error_kind',
            'retry_after', 'failed_at'} <= set(entry)
    assert entry['error_kind'] == 'relogin'
    assert datetime.fromisoformat(entry['failed_at']) == started.astimezone(datetime.fromisoformat(entry['failed_at']).tzinfo)
    first = plan(None, failing, NOW, set())
    assert [c['kind'] for c in first] == ['relogin']
    assert first[0]['key'] == 'relogin|glm|' + entry['failed_at']
    assert plan(failing, failing, NOW + timedelta(minutes=1), {first[0]['key']}) == []
    ok_usage = ProviderUsage('glm', 'GLM', [], None, NOW + timedelta(minutes=2))
    ok = status.build_status(cfg, [], [ok_usage], NOW + timedelta(minutes=2))
    assert plan(failing, ok, NOW + timedelta(minutes=2), {first[0]['key']}) == []
    later_start = NOW + timedelta(minutes=3)
    again = status.build_status(cfg, [], [ProviderUsage(
        'glm', 'GLM', [], 'HTTP 401', NOW + timedelta(minutes=3),
        error_kind='relogin', failed_at=later_start)], NOW + timedelta(minutes=3))
    second = plan(ok, again, NOW + timedelta(minutes=3), {first[0]['key']})
    assert [c['key'] for c in second] == ['relogin|glm|' + again['provider_fetches']['glm']['failed_at']]


def test_auto_refresh_escalation_uses_real_build_status_provider_fetches(tmp_path):
    cfg = load_config(tmp_path / 'missing.toml')
    started = NOW - timedelta(minutes=30)

    def build(observed_at):
        usage = ProviderUsage(
            'claude', 'Claude', [], t('providers.token_expired_refreshing'), observed_at,
            error_kind='transient', failed_at=started, last_attempt_at=observed_at,
            auto_refresh_started_at=started)
        return status.build_status(cfg, [], [usage], observed_at)

    before_at = started + timedelta(seconds=AUTO_REFRESH_RELOGIN_SECONDS - 1)
    before = build(before_at)
    assert before['provider_fetches']['claude']['error_kind'] == 'transient'
    assert plan(None, before, before_at, set()) == []

    due_at = started + timedelta(seconds=AUTO_REFRESH_RELOGIN_SECONDS)
    due = build(due_at)
    first = plan(before, due, due_at, set())
    assert [c['kind'] for c in first] == ['relogin']
    assert first[0]['key'] == 'relogin|claude|' + due['provider_fetches']['claude']['failed_at']


def test_unconfigured_providers_do_not_notify_on_first_build_status(tmp_path, monkeypatch):
    monkeypatch.setattr(providers.muse, '_usage_file', lambda: tmp_path / 'muse-usage.json')
    cfg = load_config(tmp_path / 'missing.toml')
    enabled = {'openrouter', 'deepseek', 'kimi', 'muse'}
    usages = providers.fetch_all(NOW, enabled=enabled)
    assert {u.provider for u in usages} == enabled
    assert all(u.error for u in usages)
    assert {u.error_kind for u in usages} == {'unconfigured'}

    payload = status.build_status(cfg, [], usages, NOW)
    assert {u['error_kind'] for u in payload['provider_fetches'].values()} == {'unconfigured'}
    assert plan(None, payload, NOW, set()) == []


def test_muse_logged_out_notifies_relogin_once(tmp_path, monkeypatch):
    monkeypatch.setattr(providers.muse, '_usage_file',
                        lambda: tmp_path / 'muse-usage.json')
    assert providers.muse.ingest_usage(401, '{}', now=NOW) == 'logged_out'
    cfg = load_config(tmp_path / 'missing.toml')
    usages = providers.fetch_all(NOW, enabled={'muse'})
    assert len(usages) == 1
    assert usages[0].error_kind == 'relogin'
    # Poller が付ける失敗開始時刻 (直接 build_status するのでここで添える)
    usages = [replace(usages[0], failed_at=NOW)]
    payload = status.build_status(cfg, [], usages, NOW)
    entry = payload['provider_fetches']['muse']
    assert entry['error'] == t('providers.muse.logged_out')
    assert entry['error_kind'] == 'relogin'
    first = plan(None, payload, NOW, set())
    assert [(c['kind'], c['provider']) for c in first] == [('relogin', 'muse')]
    assert first[0]['key'] == 'relogin|muse|' + entry['failed_at']
    assert plan(payload, payload, NOW + timedelta(minutes=5), set()) == []


def test_notifications_cli_invalid_config_falls_back_to_defaults(monkeypatch, capsys, tmp_path):
    import io
    config = tmp_path / 'config.toml'
    config.write_text('[notifications]\ncredit = "bad"\n', encoding='utf-8')
    payload = {'previous': None, 'current': {'reset_credits': {'glm': [CREDIT]}},
               'now': NOW.isoformat(), 'notified': []}
    monkeypatch.setattr('sys.stdin', io.StringIO(json.dumps(payload)))
    assert cli.main(['--config', str(config), 'notifications-plan']) == 0
    captured = capsys.readouterr()
    assert len(json.loads(captured.out)['candidates']) == 1
    assert 'using defaults' in captured.err
