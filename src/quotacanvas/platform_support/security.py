"""Invocation of macOS security; interpretation belongs to each caller.

`QUOTA_CANVAS_DISABLE_KEYCHAIN` が立っているあいだは security を 1 回も起動しない
(読み出し・書き込み・削除のすべて)。timeout・起動失敗・アクセス拒否で失敗した
あとも、FAILURE_COOLDOWN のあいだは起動しない (macOS の確認ダイアログや拒否を
取得のたびに繰り返さないため)。停止スイッチの判定はこの 1 か所で行い、呼び出し
側は SecurityDisabled / SecurityBlocked を自分の文言のエラーへ変換する。

冷却は「項目」単位に分ける。項目は generic password の (service, account) で、
account が無いものは service だけで表す。args から読める操作は自動で項目を
決め、`security -i` のように args に項目が出ない操作は呼び出し側が item を渡す。
こうしておくと、たとえば Claude のログイン項目を 1 回読めなかっただけで、GLM や
OpenRouter など別の項目まで 6 時間止まることはない。

例外は security バイナリ自体を起動できない OSError で、これはどの項目にも
届かないので全体 (項目なし) の冷却にする。timeout と 0 以外の終了コードは、
項目が分かるならその項目だけ、分からなければ全体の冷却にする。

覚えておくのは失敗の種類 (と冷却が終わる壁時計の時刻) だけで、読み出した値や
security の出力は持たない。macOS のスリープ中も進むよう、冷却は time.time()
(壁時計) で数える。
"""

from __future__ import annotations

import logging
import os
import subprocess
import threading
import time
from typing import Dict, List, Optional, Tuple

log = logging.getLogger("quotacanvas.security")

DISABLE_ENV = "QUOTA_CANVAS_DISABLE_KEYCHAIN"  # "1" などで security を起動しない
FAILURE_COOLDOWN = 6 * 60 * 60.0               # 失敗後に再試行しない時間 (秒)
ITEM_NOT_FOUND = 44                            # errSecItemNotFound (項目が無いだけ)
FAILURE_KINDS = ("timeout", "unavailable", "failed")
_TRUTHY = ("1", "true", "yes", "on")           # 停止スイッチとみなす値

# (service, account)。account が無い項目は account=None。None は「全項目」。
Item = Tuple[str, Optional[str]]
CooldownKey = Optional[Item]

# 冷却の状態: キーは項目 (None は全体)、値は (冷却が終わる壁時計, 失敗の種類)。
# 取得ループと Claude の更新スレッドが並ぶので、読み書きは _lock の中で行う
# (期限切れの削除と、別スレッドが入れた失敗をぶつけないため)。
_cooldowns: Dict[CooldownKey, Tuple[float, str]] = {}
_lock = threading.RLock()


class SecurityDisabled(Exception):
    """停止スイッチが立っているため security を起動しなかった。"""


class SecurityBlocked(Exception):
    """直前の失敗の冷却中なので security を起動しなかった。

    kind は失敗の種類 ("timeout" / "unavailable" / "failed")。
    """

    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


def disabled() -> bool:
    """停止スイッチ (環境変数) が立っているか。値そのものは読まない。"""
    return os.environ.get(DISABLE_ENV, "").strip().lower() in _TRUTHY


def _live(key: CooldownKey) -> Optional[str]:
    """その範囲が冷却中なら失敗の種類、明けていれば None (期限切れは消す)。"""
    with _lock:
        entry = _cooldowns.get(key)
        if entry is None:
            return None
        if time.time() < entry[0]:
            return entry[1]
        _cooldowns.pop(key, None)
        return None


def blocked_kind(item: Optional[Item] = None) -> Optional[str]:
    """冷却中なら失敗の種類、明けていれば None (期限切れの状態は消す)。

    item を渡すと、全体の冷却かその項目の冷却を見る。省略すると全体だけを見る
    (項目ごとの冷却は、その項目を読む呼び出し側が item を渡して判定する)。
    """
    with _lock:
        global_kind = _live(None)
        if item is None or global_kind is not None:
            return global_kind
        return _live(item)


def item_from_args(args: List[str]) -> Optional[Item]:
    """security の args から項目 (service, account) を読む。読めなければ None。

    find-generic-password / delete-generic-password の `-s` / `-a` だけを見る。
    `security -i` は項目が標準入力の中にあるため、ここでは決められない
    (呼び出し側が item を渡す)。
    """
    if not args or args[0] not in ("find-generic-password", "delete-generic-password"):
        return None
    service = _option(args, "-s")
    if not service:
        return None
    return (service, _option(args, "-a"))


def _option(args: List[str], name: str) -> Optional[str]:
    """`name value` の value。無ければ None (次の引数が別の option なら None)。"""
    try:
        index = args.index(name)
    except ValueError:
        return None
    if index + 1 >= len(args):
        return None
    value = args[index + 1]
    return value or None


def note_failure(kind: str, item: Optional[Item] = None) -> None:
    """失敗を記録して冷却に入る (ログに出すのは種類と範囲だけ。出力・値は出さない)。

    item を省くと全項目を止める (security バイナリを起動できない等、どの項目にも
    届かない失敗)。
    """
    if kind not in FAILURE_KINDS:
        raise ValueError("unknown security failure kind: %s" % (kind,))
    with _lock:
        _cooldowns[item] = (time.time() + FAILURE_COOLDOWN, kind)
    log.warning("security によるキーチェーンの操作に失敗した (%s, %s)。%d 時間は"
                "その範囲を再試行しない", kind,
                "全項目" if item is None else "対象の項目のみ",
                int(FAILURE_COOLDOWN // 3600))


def note_success(item: Optional[Item] = None) -> None:
    """操作が通ったので冷却を解除する。

    item を省くと全部 (全体と項目ごとの冷却の両方) を消す。item を渡すと、その
    項目と全体の冷却を消す (security が動いた証拠になるため)。別の項目の冷却は
    残す (1 つの項目が通っただけで、まだ失敗している項目まで再試行しない)。
    """
    with _lock:
        if item is None:
            _cooldowns.clear()
            return
        _cooldowns.pop(None, None)
        _cooldowns.pop(item, None)


def run(args: List[str], *, timeout: float, input: Optional[str] = None,
        item: Optional[Item] = None, respect_cooldown: bool = True):
    """security を 1 回起動する。停止スイッチ中・冷却中は起動しない。

    item は冷却の範囲。省略すると args から読む (読めなければ全体)。
    respect_cooldown=False は、利用者が明示的に頼んだ書き込み・削除のように、
    読み出しの冷却に引きずらせたくない操作のためのもの (停止スイッチは効く)。

    timeout は subprocess.TimeoutExpired のまま、起動できなければ OSError の
    まま呼び出し側へ伝える (どちらも冷却に入ってから投げる)。0 以外の終了コード
    の扱い (項目が無いだけの 44) は呼び出し側が決める。
    """
    if disabled():
        raise SecurityDisabled(DISABLE_ENV)
    if item is None:
        item = item_from_args(args)
    if respect_cooldown:
        kind = blocked_kind(item)
        if kind is not None:
            raise SecurityBlocked(kind)
    try:
        proc = subprocess.run(["security", *args], input=input, capture_output=True,
                              text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        note_failure("timeout", item)
        raise
    except OSError:
        # バイナリ自体を起動できない: どの項目にも届かないので全体を冷やす
        note_failure("unavailable")
        raise
    if proc.returncode in (0, ITEM_NOT_FOUND):
        note_success(item)  # キーチェーンには届いた (項目が無いだけなら失敗ではない)
    else:
        note_failure("failed", item)
    return proc
