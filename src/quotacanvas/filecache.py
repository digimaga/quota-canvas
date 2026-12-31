"""ファイルの解析結果を使い回すための小さな stat キー。

history.jsonl は保持期間を延ばすほど大きくなる。run ループは 1 周ごとに
build_cards / all_window_paces / recommend が同じファイルを読み、カード 1 枚
ごとに窓ぶんの行を走査するので、素朴に実装すると同じ解析を何度も繰り返す。
ここでは「ファイルが変わったか」を stat だけで判定できるようにし、変わって
いなければ前回の解析結果 (History._samples / Periods._cache) を使う。

判定のキーに inode も入れるのは、同じパスへ別ファイルを置き換えたとき
(atomic write の os.replace) に、更新時刻とサイズが偶然一致しても古い解析を
使わないため。内容を同じサイズで書き換えて更新時刻を戻した場合も、
状態変更時刻が変われば読み直す。時刻は ns まで見る。
"""

from __future__ import annotations

from os import stat_result
from pathlib import Path
from typing import Optional, Tuple

FileState = Tuple[int, int, int, int, int]

# まだ一度も読んでいないことを表す番兵 (ファイル無しの None と区別する)。
UNREAD: object = object()


def state_from_stat(info: stat_result) -> FileState:
    """開いたファイルとパスのどちらからでも同じ基準で変更を検出する。"""
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def file_state(path: Path) -> Optional[FileState]:
    """ファイルの現在の状態。未作成なら None、ほかの I/O エラーは呼出元へ返す。"""
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    return state_from_stat(info)


def unchanged(cached_state: object, current: Optional[FileState]) -> bool:
    """前回の解析結果をそのまま使ってよいか。

    一度も読んでいない (UNREAD) ときは必ず False。ファイルが無い状態を
    読んだあと (cached_state が None) も、無いままなら True で空を使い回す。
    """
    if cached_state is UNREAD:
        return False
    return cached_state == current
