"""Pure notification candidate selection, shared by desktop clients."""
import math
from datetime import datetime
from typing import Any

from .accounts import account_identity
from .i18n import translations
from .models import monthly_base_map

NOTIFICATION_KINDS = ("status", "reset", "burst", "credit", "relogin", "leftover")
DEFAULT_LEFTOVER_MIN_PERCENT = 20.0
LEFTOVER_MIN_WINDOW_SECONDS = 24 * 60 * 60
LEFTOVER_NOTICE_SECONDS = 24 * 60 * 60
RESET_TOLERANCE_SECONDS = 60
# 自動更新がこの時間を超えても成功しないときは、利用者の再ログインが必要とみなす。
AUTO_REFRESH_RELOGIN_SECONDS = 15 * 60
_AUTO_REFRESH_MESSAGE_IDS = ("token_expired_refreshing", "login_expired_refreshing")
_AUTO_REFRESH_MESSAGE_KEYS = tuple("providers." + key for key in _AUTO_REFRESH_MESSAGE_IDS)


def _string(value: Any):
    return value if isinstance(value, str) else None


def _date(value: Any):
    value = _string(value)
    if value is None or 'T' not in value:
        return None
    try:
        result = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return result if result.tzinfo is not None else None
    except ValueError:
        return None


def _number(value: Any):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _cards(status):
    cards = status.get('cards') if isinstance(status, dict) else None
    return cards if isinstance(cards, list) else []


def _windows(status):
    windows = status.get('windows') if isinstance(status, dict) else None
    return windows if isinstance(windows, list) else []


def _additional_account(item: dict) -> bool:
    provider = _string(item.get('provider')) or ''
    window_id = _string(item.get('id')) or ''
    return bool(account_identity(provider) or account_identity(window_id.partition(':')[0]))


def _key(card):
    ident = _string(card.get('id'))
    if ident is not None:
        return ident
    provider, label = _string(card.get("provider")), _string(card.get("label"))
    return f"{provider if provider is not None else '?'}|{label if label is not None else '?'}"


def _same_reset(first, second):
    if first is None or second is None:
        return first is None and second is None
    return abs((first - second).total_seconds()) <= RESET_TOLERANCE_SECONDS


def _enabled(settings: Any, kind: str) -> bool:
    """settings が無い・壊れているときは従来どおり有効。False だけが無効化。"""
    return not (isinstance(settings, dict) and settings.get(kind) is False)


def _leftover_min_percent(settings: Any) -> float:
    value = settings.get('leftover_min_percent') if isinstance(settings, dict) else None
    number = _number(value)
    if number is None or not 0 <= number <= 100:
        return DEFAULT_LEFTOVER_MIN_PERCENT
    return number


def _provider_names(status: Any) -> dict:
    """provider → 表示名。通知本文にエラー文を載せないため名前だけを集める。"""
    names = {}
    if not isinstance(status, dict):
        return names
    for card in _cards(status):
        if not isinstance(card, dict):
            continue
        provider, name = _string(card.get('provider')), _string(card.get('name'))
        if provider is not None and name is not None and provider not in names:
            names[provider] = name
    errors = status.get('errors')
    if isinstance(errors, list):
        for error in errors:
            if not isinstance(error, dict):
                continue
            provider, name = _string(error.get('provider')), _string(error.get('name'))
            if provider is not None and name is not None and provider not in names:
                names[provider] = name
    return names


def _fetch_entries(status: Any) -> dict:
    """provider → 取得状態。doctor が書く provider_fetches を優先し、
    同じ情報が errors / cards に載る形式も読む。値の文言は通知に使わない。"""
    entries = {}
    if not isinstance(status, dict):
        return entries
    fetches = status.get('provider_fetches')
    if isinstance(fetches, dict):
        for provider, entry in fetches.items():
            if (isinstance(provider, str) and isinstance(entry, dict)
                    and not account_identity(provider) and not _additional_account(entry)):
                entries[provider] = entry
    errors = status.get('errors')
    if isinstance(errors, list):
        for error in errors:
            if not isinstance(error, dict) or _additional_account(error):
                continue
            provider = _string(error.get('provider'))
            if provider is not None and provider not in entries:
                entries[provider] = error
    for card in _cards(status):
        if not isinstance(card, dict) or _additional_account(card):
            continue
        provider = _string(card.get('provider'))
        if provider is not None and provider not in entries:
            entries[provider] = card
    return entries


def _timestamp(value: Any):
    """ISO 8601 または Unix 秒を数値へ。不正・非有限・巨大値は None。"""
    if isinstance(value, str):
        parsed = _date(value)
        if parsed is None:
            return None
        try:
            return parsed.timestamp()
        except (OverflowError, OSError, ValueError):
            return None
    return _number(value)


def is_auto_refresh_message(value: Any) -> bool:
    """固定の公開文言だけを見る。エラー詳細や秘密情報は使わない。"""
    return isinstance(value, str) and (
        value in _AUTO_REFRESH_MESSAGE_IDS or value in _AUTO_REFRESH_MESSAGE_KEYS
        or any(value in translations(key) for key in _AUTO_REFRESH_MESSAGE_KEYS))


def _is_auto_refresh_failure(entry: dict) -> bool:
    return any(is_auto_refresh_message(entry.get(field))
               for field in ('error', 'stale_error'))


def _is_relogin_failure(entry: dict, at_seconds=None) -> bool:
    kind = _string(entry.get('error_kind')) or _string(entry.get('fetch_error_kind'))
    # 旧エンジンは未設定や自動更新中にも relogin を付けていた。
    if kind == 'relogin' and 'auto_refresh_started_at' not in entry:
        from .providers._base import public_error
        _, diagnosed = public_error(entry.get('error') or entry.get('stale_error'), kind)
        kind = diagnosed or kind
    if kind == 'relogin':
        return True
    # 自動更新中は最初 transient。同じ失敗開始時刻から一定時間続いたときだけ、
    # 利用者による再ログインが必要な失敗として扱う。
    if kind not in (None, 'transient') or at_seconds is None or not _is_auto_refresh_failure(entry):
        return False
    started = _timestamp(entry.get('auto_refresh_started_at', entry.get('failed_at')))
    return (started is not None
            and at_seconds - started >= AUTO_REFRESH_RELOGIN_SECONDS)


def _entry_observed_seconds(entry: dict, status: Any):
    """その status を観測した時刻の近似。last-good 表示では fetched_at が古い
    成功時刻なので、失敗した最新の試行 last_attempt_at を優先する。"""
    for field in ('last_attempt_at', 'fetched_at'):
        value = _timestamp(entry.get(field))
        if value is not None:
            return value
    if isinstance(status, dict):
        return _timestamp(status.get('updated_at'))
    return None


def _failure_episode(entry: dict, status: dict, now_seconds: float, initial: bool):
    """失敗 1 回ぶんを区別する値。failed_at があれば初回観測でも安定し、
    無ければ成功→失敗の遷移を見た時刻で区別する。"""
    fields = ('failed_at',)
    if not initial:
        fields += ('last_attempt_at',)
    for field in fields:
        raw = entry.get(field)
        if isinstance(raw, str) and raw:
            return raw
        number = _number(raw)
        if number is not None:
            return str(number)
    if initial:
        return 'initial'
    updated = _string(status.get('updated_at'))
    return updated if updated is not None else str(int(now_seconds))


def _window_id(window: dict) -> str:
    ident = _string(window.get('id'))
    if ident is not None:
        return ident
    provider = _string(window.get('provider')) or '?'
    key = _string(window.get('key')) or '?'
    return f'{provider}:{key}'


def _leftover_notified(prefix: str, reset_seconds: int, notified: set[str]) -> bool:
    for key in notified:
        if key.startswith(prefix):
            saved = key[len(prefix):]
            if len(saved) <= 13 and saved.removeprefix('-').isdecimal():
                # status/reset と同じ許容幅で、同一期間の API 時刻のずれを吸収する。
                if abs(int(saved) - reset_seconds) <= RESET_TOLERANCE_SECONDS:
                    return True
    return False


def _leftover_candidate(window: dict, cards: list, now_seconds: float,
                        threshold: float, notified: set[str]):
    length = _number(window.get('length'))
    if length is None or length < LEFTOVER_MIN_WINDOW_SECONDS or window.get('part_of'):
        return None
    reset = _date(window.get('resets_at'))
    if reset is None:
        return None
    remaining_seconds = reset.timestamp() - now_seconds
    if not 0 < remaining_seconds <= LEFTOVER_NOTICE_SECONDS:
        return None
    leftover = _number(window.get('projected_leftover'))
    if leftover is None or leftover <= 0 or leftover > 100 or leftover < threshold:
        return None
    ident = _window_id(window)
    reset_seconds = int(reset.timestamp())
    prefix = f'leftover|{ident}|'
    if _leftover_notified(prefix, reset_seconds, notified):
        return None
    card = next((c for c in cards if isinstance(c, dict) and _string(c.get('id')) == ident), None)
    if card is None or window.get('stale_error') or card.get('stale_error'):
        return None
    provider = _string(window.get('provider')) or _string(card.get('provider'))
    label = (_string(card.get('label')) or _string(window.get('label'))
             or _string(window.get('key')) or ident)
    name = _string(card.get('name')) or _string(window.get('name')) or provider
    return {'key': f'{prefix}{reset_seconds}', 'kind': 'leftover', 'provider': provider, 'name': name,
            'window_id': ident, 'window_label': label,
            'projected_leftover': leftover, 'resets_at': _string(window.get('resets_at'))}


def plan(previous: dict | None, current: dict, now: datetime | float, notified: set[str],
         settings: dict | None = None) -> list[dict]:
    """Return candidates without I/O, persistence, or OS notification delivery."""
    result = []
    now_seconds = now.timestamp() if isinstance(now, datetime) else now
    # The app receives raw status for planning, before its display filter.
    cards = [card for card in _cards(current) if isinstance(card, dict)
             and not _additional_account(card)]
    if previous is not None:
        previous_cards = {_key(c): c for c in _cards(previous) if isinstance(c, dict)}
        for card in cards:
            ident = _key(card)
            old = previous_cards.get(ident, {})
            reset = _date(card.get('resets_at'))
            old_reset = _date(old.get('resets_at'))
            period = str(int(reset.timestamp() / 300)) if reset else '-'
            status = _string(card.get('status'))
            if status in ('over', 'exhausted') and _enabled(settings, 'status'):
                key = f'status|{ident}|{period}|{status}'
                if (status != _string(old.get('status')) or not _same_reset(old_reset, reset)) and key not in notified:
                    result.append({'key': key, 'kind': 'status', 'card': card})
            # 推定のリセット時刻 (reset_estimated) がまだ来ないうちに API の実際の時刻へ
            # 変わっただけなら、同じ期間のリセットは前の周回で通知済みなので出さない
            estimate_pending = (old.get('reset_estimated') is True and old_reset is not None
                                and old_reset.timestamp() > now_seconds)
            if (reset is not None and old_reset is not None and not _same_reset(reset, old_reset)
                    and not estimate_pending and _enabled(settings, 'reset')):
                key = f'reset|{ident}|{period}'
                if key not in notified:
                    result.append({'key': key, 'kind': 'reset', 'card': card})
            if (_string(card.get('burst_exhausts_at')) is not None and _string(old.get('burst_exhausts_at')) is None
                    and _date(card.get('burst_exhausts_at')) is not None and _enabled(settings, 'burst')):
                key = f'burst|{ident}|{period}'
                if key not in notified:
                    result.append({'key': key, 'kind': 'burst', 'card': card})
    credits = current.get('reset_credits')
    # Swift decodes the whole reset_credits field as one optional dictionary.
    if (isinstance(credits, dict) and _enabled(settings, 'credit') and all(isinstance(items, list) and
                                         all(isinstance(item, dict) for item in items)
                                         for items in credits.values())):
        for provider, items in sorted(credits.items()):
            if account_identity(provider):
                continue
            for credit in items:
                raw = _string(credit.get('expires_at'))
                expires = _date(raw)
                if expires is None or not 0 < expires.timestamp() - now_seconds <= 86400:
                    continue
                key = f"credit|{provider}|{_string(credit.get('title')) or ''}|{raw}"
                if key not in notified:
                    name = next((_string(c.get('name')) for c in cards if _string(c.get('provider')) == provider), None)
                    result.append({'key': key, 'kind': 'credit', 'provider': provider,
                                   'name': name if name is not None else provider, 'expires_at': raw})

    if _enabled(settings, 'relogin'):
        previous_entries = _fetch_entries(previous) if isinstance(previous, dict) else {}
        current_entries = _fetch_entries(current)
        names = _provider_names(current)
        initial = not isinstance(previous, dict)
        for provider in sorted(current_entries):
            entry = current_entries[provider]
            if not _is_relogin_failure(entry, now_seconds):
                continue
            old = previous_entries.get(provider)
            if old is not None and _is_relogin_failure(old, _entry_observed_seconds(old, previous)):
                old_start = _timestamp(old.get('failed_at'))
                new_start = _timestamp(entry.get('failed_at'))
                if old_start is None or new_start is None or old_start == new_start:
                    continue
            episode = _failure_episode(entry, current, now_seconds, initial)
            key = f'relogin|{provider}|{episode}'
            if key not in notified:
                result.append({'key': key, 'kind': 'relogin', 'provider': provider,
                               'name': _string(entry.get('name')) or names.get(provider) or provider})

    if _enabled(settings, 'leftover'):
        threshold = _leftover_min_percent(settings)
        windows = [w for w in _windows(current) if isinstance(w, dict)]
        # 30 日リセットの枠を持つ provider の 5 時間・週間枠は、余りを 30 日枠で
        # 判断するので通知しない (30 日枠自身の通知だけ出す。models.monthly_base_map)
        rebased = monthly_base_map((_window_id(w), w.get('provider'), w.get('part_of'),
                                    w.get('length')) for w in windows)
        for window in windows:
            if _additional_account(window) or _window_id(window) in rebased:
                continue
            candidate = _leftover_candidate(window, cards, now_seconds, threshold, notified)
            if candidate is not None:
                result.append(candidate)
    return result
