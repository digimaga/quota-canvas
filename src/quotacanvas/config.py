"""設定ファイル (~/.config/quota-canvas/config.toml) の読み込み。

標準ライブラリの tomllib で読み、Config dataclass に変換する。

- ファイルが無くても動く（全部既定値。今までと同じ挙動）
- 未知のキーは警告ログを出して無視
- 型や値の範囲が違えば ConfigError（そのままユーザーに表示できるメッセージ）
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import tempfile
import threading
import tomllib
import unicodedata
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple, Union

# 列の組み立ては render と共通の規則 (1 列 = large 1 枚 or small 2 枚)。
from .render import MAX_COLUMNS as MAX_PANEL_COLUMNS, DESKTOP_MAX_COLUMNS, DESKTOP_MAX_CELLS, group_columns
from .accounts import API_KEY_PROVIDERS, ApiAccount, account_identity
from .i18n import LANGUAGE_CHOICES, t as _translate
from .notifications import NOTIFICATION_KINDS
from .platform_support.paths import config_path
from .platform_support.config_lock import config_lock
from .atomic import atomic_write, private_mode
from .config_loss import detect_config_loss, removed_paths
from .providers import kimicode as kimi_code

log = logging.getLogger("quotacanvas")

DEFAULT_PATH = config_path()

PROVIDERS = ("claude", "codex", "glm", "grok", "gemini", "openrouter", "deepseek", "kimi", "opencode", "devin", "muse", "opendesign", "commandcode", kimi_code.ID, "vercel", "fireworks")

INTERVAL_MIN = 60  # poll.interval の最小値 (秒)
REDRAW_MIN = 10    # poll.redraw の最小値 (秒)
STALE_MINUTES_MAX = 7 * 24 * 60  # routing.stale_minutes の上限 (1 週間)

PathLike = Union[str, Path]


def _syntax_location(exc: tomllib.TOMLDecodeError, text: str) -> str:
    """構文エラーから入力文字列を含まない位置情報だけを得る。"""
    line, column = getattr(exc, "lineno", None), getattr(exc, "colno", None)
    if not isinstance(line, int) or not isinstance(column, int):
        match = re.search(r"\(at line (\d+), column (\d+)\)$", str(exc))
        if match:
            line, column = map(int, match.groups())
        elif str(exc).endswith("(at end of document)"):
            line = text.count("\n") + 1
            column = len(text.rsplit("\n", 1)[-1]) + 1
    if isinstance(line, int) and isinstance(column, int):
        return "line %d, column %d" % (line, column)
    return "location unavailable"


def _display_config_path(path: PathLike) -> str:
    path = Path(path)
    try:
        return str(Path("~") / path.relative_to(Path.home()))
    except ValueError:
        return str(path)


def t(key: str, **kwargs: Any) -> str:
    """設定の診断では入力値を公開しない。"""
    if key.startswith("config."):
        if "path" in kwargs:
            kwargs["path"] = (_display_config_path(kwargs["path"]) if key == "config.syntax_error"
                              else "config --set-json" if str(kwargs["path"]) == "config --set-json"
                              else "config.toml")
        if key in {"config.account_name", "config.local_name", "config.models_name",
                   "config.workers_bad_name"}:
            kwargs["name"] = "[redacted]"
        if "source" in kwargs and kwargs["source"] != "config --set-json":
            kwargs["source"] = "config"
        if "value" in kwargs:
            kwargs["value"] = "[redacted]"
        if "detail" in kwargs and key != "config.syntax_error":
            kwargs["detail"] = "[redacted]"
    return _translate(key, **kwargs)


class ConfigError(Exception):
    """設定ファイルが不正。メッセージはそのままユーザーに表示される。

    読み込みに失敗したときは、load_config が失敗の原因になったファイル
    (path) と、その読み込みを試みた時点の状態 (state = (mtime_ns, size, st_dev, st_ino)) を
    入れる。呼び出し側はこれを mark_checked() に渡すことで、失敗の後に
    置き換わった未適用の内容を確認済みにせずに済む。
    """

    def __init__(self, *args: Any, path: Optional[Path] = None,
                 state: Optional[Tuple[int, int, int, int]] = None) -> None:
        super().__init__(*args)
        self.path = path
        self.state = state


class ConfigLossError(ConfigError):
    def __init__(self, lost: dict, source_hash: str) -> None:
        self.lost = lost
        self.source_hash = source_hash
        super().__init__(t("config.loss", keys=", ".join(lost["unknown_keys"]),
                                    count=lost["comment_lines"]))


# --------------------------------------------------------------- dataclasses

@dataclass
class Night:
    """夜間減光。start > end なら日付をまたぐ（例: 23:00 → 07:00）。"""

    start: time = time(23, 0)
    end: time = time(7, 0)
    brightness: int = 20

    def is_night(self, at: datetime) -> bool:
        cur = at.time()
        if self.start == self.end:
            return False  # 長さ 0 は無効扱い
        if self.start < self.end:
            return self.start <= cur < self.end
        return cur >= self.start or cur < self.end  # start > end: 日付またぎ


GAUGES = ("remaining", "used")  # display.gauge の値

WEEK_STARTS = ("sunday", "monday")  # display.week_start の値 (カレンダーパネル)

SEPARATOR_MAX = 5  # display.separator の最大文字数

SLEEP_PROVIDERS = PROVIDERS  # pacing.sleep.skip に入れられる provider id
SLEEP_ADVICES = ("reset", "bedtime")  # pacing.sleep.advice の値


@dataclass
class Sleep:
    """睡眠帯 (pacing.sleep)。start > end なら日付をまたぐ（例: 00:00 → 08:00）。

    ペース判定を「起きている時間」で行うための設定。skip に入れた provider
    には睡眠時間を適用しない（壁時計のまま判定する）。

    advice = "reset"（既定）は従来どおりアドバイス行もリセット基準。
    "bedtime" は、寝る時刻（start）がリセットより先に来るとき、アドバイス行の
    残り時間を「リセットまで」の代わりに「寝るまで」で出す。
    """

    start: time = time(0, 0)
    end: time = time(8, 0)
    skip: List[str] = field(default_factory=list)
    advice: str = "reset"


SIZES = ("large", "small")  # layout.panels[].size の値

TOKEN_REFRESH_MODES = ("cli", "off")  # providers.<p>.token_refresh の値
EXEC_TOKEN_REFRESH_PROVIDERS = ("claude", "codex")  # 明示指定時だけモデル呼び出し型の "exec" を残す provider
TOKEN_REFRESH_PROVIDERS = ("claude", "codex", "grok", "gemini")  # token_refresh キーを持てる provider


@dataclass
class Panel:
    """[[layout.panels]] の 1 要素: 画面のパネル 1 枚ぶんの配置。

    main はメインの窓 ID ("claude:weekly") かサービス ID ("gemini")。
    サービス ID ならそのサービスの代表窓が自動で選ばれる。main = "" は
    size = "small" のときだけ可: その段は空き枠になり、位置は詰められない。
    main = "calendar" は今日の属する月のカレンダーパネル (サブを持たない
    1 枚。subs を書いても無視 = ローカル LLM サーバーと同じ扱い)。
    subs は下に並べるサブの窓 ID (large パネルのみ)。None (省略) なら自動:
    同じサービスの残りの窓のうち、ほかのパネルの main になっていないもの。
    """

    main: str
    subs: Optional[List[str]] = None
    size: str = "large"
    # size = "small" のときだけ意味がある: 小パネルの下に 2 本目のバー (5 時間・
    # 日次など短い窓) を出すか。None (省略) = 自動 (render.SECOND_BAR_AUTO の
    # サービスだけ出す)、True = 出す、False = 出さない。large では無視。
    second_bar: Optional[bool] = None
    # 2 本目のバーに出す窓 ID (同じサービスの窓)。None = 自動 (メインが短い窓なら
    # 1 日以上の最短の窓、そうでなければ 5 時間枠など短い窓)。size = "small" のみ。
    second_window: Optional[str] = None


@dataclass
class Layout:
    """画面の配置。panels が空（既定）なら描画側の自動配置に任せる。"""

    panels: List[Panel] = field(default_factory=list)


@dataclass
class Desktop:
    columns: int = 3
    panels: tuple[Panel, ...] = ()


@dataclass
class Display:
    windows: List[str] = field(default_factory=list)  # 窓 ID の順番つき一覧。空なら全部
    brightness: int = 100                             # 0-100
    night: Optional[Night] = None                     # 省略可
    paused: bool = False                              # true の間は画面に送らない
    sleep_with_mac: bool = True                       # Mac スリープで画面も消灯し、復帰で戻す
    gauge: str = "remaining"                          # "remaining" (残り) | "used" (使用量)
    percent_colors: bool = True                       # % の数字を利用状況の色にする (false で全部白)
    separator: str = ""                               # 文の区切り。"" なら言語の既定 (日本語「／」)
    language: str = "auto"                            # "auto" (macOS の言語設定) | "ja" | "en"
    week_start: str = "sunday"                        # カレンダーパネルの週の始まり "sunday" | "monday"


@dataclass
class Poll:
    interval: int = 900  # 秒、最小 INTERVAL_MIN
    redraw: int = 60     # 秒、最小 REDRAW_MIN


@dataclass
class Pacing:
    tight: float = 92.0     # 旧設定 (互換用、判定には使わない)
    on_track: float = 70.0  # 旧設定 (互換用、判定には使わない)
    early_tolerance: float = 10.0
    end_tolerance: float = 2.0
    sleep: Optional[Sleep] = None  # 睡眠帯。省略 = ペース判定は壁時計のまま（従来どおり）


RETENTION_DAYS_DEFAULT = 35.0
RETENTION_DAYS_MAX = 366.0


@dataclass
class HistorySettings:
    """[history]: 保存する履歴 (history.jsonl) の保持期間。

    retention_days は使用率のサンプルを残す日数。既定は 35 日 (旧版は 8 日
    固定)。長くすると週次・月次の傾向を見られる。短くすると次の整理で
    古い行が消える。延ばしても既存のファイルは書き換えない。
    """

    retention_days: float = RETENTION_DAYS_DEFAULT


ROUTING_WORKER_PREFIX = "*"  # routing.workers の値の末尾に付けると前方一致になる


@dataclass
class LocalProvider:
    """[providers.local.<名前>] 1 台ぶん: ローカル LLM サーバーの並列枠。

    OpenAI 互換のローカルサーバーは Prometheus 形式の /metrics を出すので、
    running / waiting の指標を読む。並列数の上限 (capacity) はサーバーが
    返さないので設定で持つ。name は "local:<名前>" の窓 id になる
    (routing.workers でワーカーに結べる)。
    """

    name: str
    base_url: str
    capacity: int
    label: str = ""                    # 表示名。空なら name
    engine: str = "tensorfold"         # tensorfold / vllm / sglang / llamacpp / custom
    enabled: bool = True
    metrics_path: str = "/metrics"
    running_metric: Optional[str] = None   # None ならエンジンの既定 (custom は必須)
    waiting_metric: Optional[str] = None
    api_key_env: Optional[str] = None      # キーチェーン local:<名前> の次に見る環境変数
    timeout: float = 3.0
    color: str = ""                    # テーマ色 ("#RRGGBB"。空 = 既定のシアン)

    def shown_name(self) -> str:
        return self.label or self.name


@dataclass
class RoutingModel:
    workers: List[str]
    roles: List[str]
    invoke: str = ""
    edit: bool = False
    note: str = ""
    # false なら台帳・review 候補・routing check の判定から外す (設定としては残る)
    enabled: bool = True


@dataclass
class Routing:
    """[routing]: 残量に応じた AI ワーカー振り分け判定 (既定オフ)。

    enabled = true のときだけ `quota-canvas routing line|check` が判定を出す
    (status.json への "windows" の書き出しは enabled に関係なく行う)。
    workers はワーカー名 → 判定に使う窓 id の配列 (順番が line の表示順)。
    末尾に "*" を付けると前方一致 (例 "grok:*")。空・未指定なら取得できている
    provider ごとに、その provider 名で独立窓 (part_of なし) すべて。
    """

    enabled: bool = False
    floor_percent: float = 5.0   # floor の適用中に残りがこれ未満なら stop
    stale_minutes: int = 20      # fetched_at がこれより古い窓を含むワーカーは stale
    workers: Dict[str, List[str]] = field(default_factory=dict)
    models: Dict[str, RoutingModel] = field(default_factory=dict)
    prefer: Dict[str, List[str]] = field(default_factory=dict)
    short_over_margin_minutes: Optional[float] = None
    floor_hours: float = 24.0   # 長い窓でリセットまでこれ以上なら floor を適用
    long_over_margin_minutes: float = 120.0
    # 上限到達 (stop) でもクレジット残高があれば使い続ける provider 名 (有料。既定は空)
    use_credits: List[str] = field(default_factory=list)


HOOK_EVENTS = ("status", "reset", "burst", "credit")  # 外部フックに出せるイベント種別


@dataclass
class Hooks:
    """[hooks]: status.json のイベントを外部コマンドへ渡す仕組み (既定オフ)。

    argv[0] は絶対パスの実行ファイル。shell は挟まず、引数は固定文字列だけ。
    enabled = true のとき argv は必須。events は通知 planner が出す 4 種類
    (status / reset / burst / credit) だけに限定する。
    """

    enabled: bool = False
    events: List[str] = field(default_factory=lambda: list(HOOK_EVENTS))
    argv: List[str] = field(default_factory=list)


@dataclass
class Notifications:
    """[notifications]: macOS 通知の種別ごとの有効/無効と余り通知の閾値。

    既定は全部有効 (従来の 4 種類の挙動を変えない)。leftover_min_percent は
    リセット前余り通知を出す予測残り (% ポイント) の下限。
    """

    status: bool = True
    reset: bool = True
    burst: bool = True
    credit: bool = True
    relogin: bool = True
    leftover: bool = True
    leftover_min_percent: float = 20.0

    def planner_settings(self) -> Dict[str, Any]:
        """notifications.plan に渡す設定。pure planner 自体は設定ファイルを読まない。"""
        values: Dict[str, Any] = {kind: getattr(self, kind) for kind in NOTIFICATION_KINDS}
        values["leftover_min_percent"] = self.leftover_min_percent
        return values


@dataclass
class Providers:
    claude: bool = True
    codex: bool = True
    glm: bool = True
    grok: bool = True
    gemini: bool = True
    openrouter: bool = True
    deepseek: bool = True
    kimi: bool = True
    opencode: bool = True
    devin: bool = True
    muse: bool = True
    opendesign: bool = True
    commandcode: bool = True
    kimicode: bool = False
    vercel: bool = False
    fireworks: bool = False
    kimicode_region: str = kimi_code.DEFAULT_REGION
    claude_token_refresh: str = "cli"  # "cli" = 期限切れ時に CLI の /status で更新 / "exec" = `claude -p` / "off" = しない
    codex_token_refresh: str = "cli"   # "cli" = 401/403 時に app-server で更新 / "exec" = `codex exec` / "off" = しない
    grok_token_refresh: str = "cli"    # "cli" = 期限切れ時に `grok models` で更新 / "off" = しない
    # token_refresh が書かれているか。`grok usage --json` は明示した "cli" だけで使う
    grok_token_refresh_explicit: bool = False
    gemini_token_refresh: str = "cli"  # (互換) 受け付けるが使わない。トークンの更新は agy 自身が行う
    windows: Dict[str, List[str]] = field(default_factory=dict)  # provider → 窓 key 一覧。空 = 全部
    colors: Dict[str, str] = field(default_factory=dict)  # provider → テーマ色 ("#RRGGBB")。省略可
    local: Dict[str, LocalProvider] = field(default_factory=dict)  # [providers.local.<名前>] (台数分)
    accounts: Dict[str, ApiAccount] = field(default_factory=dict)  # ID → 追加アカウント

    def enabled(self) -> Set[str]:
        """取得する provider 名の集合。"""
        return {name for name in PROVIDERS if getattr(self, name)} | {
            entry.id for entry in self.accounts.values() if entry.enabled
        }

    @property
    def active_kimicode_region(self) -> Optional[str]:
        return self.kimicode_region if self.kimicode else None

    def windows_for(self, provider: str) -> Set[str]:
        """その provider で表示する窓 key の集合。空集合 = 制限なし（全部）。"""
        return set(self.windows.get(provider) or ())


@dataclass
class ServiceStatus:
    """[service_status]: 公式 status 源 (Claude / Codex / Gemini) の障害情報。

    情報提供だけで、routing / gate の判定には使わない。enabled = false で
    取得も表示もしない (status.json に "service_status" を書かない)。
    """

    enabled: bool = True


@dataclass
class Config:
    display: Display = field(default_factory=Display)
    layout: Layout = field(default_factory=Layout)
    desktop: Desktop = field(default_factory=Desktop)
    poll: Poll = field(default_factory=Poll)
    pacing: Pacing = field(default_factory=Pacing)
    history: HistorySettings = field(default_factory=HistorySettings)
    providers: Providers = field(default_factory=Providers)
    routing: Routing = field(default_factory=Routing)
    service_status: ServiceStatus = field(default_factory=ServiceStatus)
    hooks: Hooks = field(default_factory=Hooks)
    notifications: Notifications = field(default_factory=Notifications)
    path: Optional[Path] = None  # 読み込んだ（読もうとした）設定ファイル
    _state: Optional[Tuple[int, int, int, int]] = field(default=None, repr=False, compare=False)
    _empty: bool = field(default=False, repr=False, compare=False)

    def is_stale(self) -> bool:
        """設定ファイルが読み込み時から変わっていれば True（run の再読み込み用）。"""
        return _file_state(self.path) != self._state

    def mark_checked(self, failure: Optional[ConfigError] = None) -> None:
        """現在の状態を「確認済み」にする（読み込み失敗時に警告の再表示を防ぐ）。

        失敗した読み込みの後にファイルが置き換わっていた場合、新しい内容はまだ
        適用していないので、ここでその状態を確認済みにしてはいけない。失敗を
        表す ConfigError (failure) を渡すと、その失敗を読んだときの状態を使う。
        引数なしのときは、このスレッドで直近に失敗した読み込みの状態を使う
        (別スレッドの失敗や、別スレッドでの読み込み成功に左右されない)。
        """
        if self.path is None:
            self._state = None
            return
        key = _state_key(self.path)
        if failure is not None and failure.path is not None \
                and _state_key(failure.path) == key:
            self._state = failure.state
            return
        failed = _failed_states()
        if key in failed:
            self._state = failed[key]
        else:
            self._state = _file_state(self.path)


# ------------------------------------------------------------------ loading

# スレッドごとの「直近の load_config 失敗時の状態」。mark_checked() を引数
# なしで呼ぶ既存の呼び出し側でも、別スレッドの読み込み成功に失敗の記録が
# 消されないようにする。パス単位の共有状態にすると、スレッド A の失敗の後に
# 別スレッドが修正版の読み込みに成功した時点で記録が消え、A が mark_checked()
# したときに未適用の修正版を確認済みにしてしまう。
_FAILED_STATES = threading.local()


def _failed_states() -> Dict[str, Optional[Tuple[int, int, int, int]]]:
    states = getattr(_FAILED_STATES, "states", None)
    if states is None:
        states = {}
        _FAILED_STATES.states = states
    return states


def _state_key(path: Path) -> str:
    return os.fspath(path)


def _fd_state(fh) -> Tuple[int, int, int, int]:
    """開いているファイル記述子から (mtime_ns, size, st_dev, st_ino) を取る。"""
    st = os.fstat(fh.fileno())
    return (st.st_mtime_ns, st.st_size, st.st_dev, st.st_ino)


def _file_state(path: Optional[Path]) -> Optional[Tuple[int, int, int, int]]:
    """(mtime_ns, size, st_dev, st_ino)。ファイルが読めなければ None。"""
    if path is None:
        return None
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size, st.st_dev, st.st_ino)


def load_config(path: Optional[PathLike] = None) -> Config:
    """設定ファイルを読み込む。無ければ全部既定値。不正なら ConfigError。"""
    cfg_path = Path(path).expanduser() if path is not None else DEFAULT_PATH
    key = _state_key(cfg_path)
    data: Dict[str, Any] = {}
    raw: Optional[bytes] = None
    # open に失敗しても (PermissionError など) 失敗の記録に使えるよう、試行前に
    # 状態を取っておく。open できたときは fstat の値で上書きする。
    state = _file_state(cfg_path)
    try:
        with cfg_path.open("rb") as fh:
            # 内容と状態を同じファイル記述子から取る。パスを置き換えられても
            # 読んだ内容と状態が食い違わない (fstat は開いた inode を見る)。
            state = _fd_state(fh)
            raw = fh.read()
    except FileNotFoundError:
        state = None  # ファイルが無いのは正常系: 全部既定値
    except OSError as exc:
        _failed_states()[key] = state
        raise ConfigError(t("config.read_failed", path=cfg_path,
                            detail=exc.strerror or exc),
                          path=cfg_path, state=state)
    if raw is not None:
        try:
            data = tomllib.loads(raw.decode("utf-8"))
        except UnicodeDecodeError:
            _failed_states()[key] = state
            raise ConfigError(t("config.not_utf8", path=cfg_path),
                              path=cfg_path, state=state) from None
        except tomllib.TOMLDecodeError as exc:
            _failed_states()[key] = state
            raise ConfigError(t("config.syntax_error", path=cfg_path,
                                detail=_syntax_location(exc, raw.decode("utf-8"))),
                              path=cfg_path, state=state) from None
    try:
        cfg = _build(data, cfg_path, state)
    except ConfigError as exc:
        exc.path = cfg_path
        exc.state = state
        _failed_states()[key] = state
        raise
    except Exception:
        _failed_states()[key] = state
        raise
    _failed_states().pop(key, None)
    return cfg


def _build(data: Dict[str, Any], path: Path,
           state: Optional[Tuple[int, int, int, int]] = None) -> Config:
    cfg = Config(path=path, _state=state, _empty=not data)
    for key in data:
        if key not in ("display", "layout", "desktop", "poll", "pacing", "history", "providers", "routing",
                       "service_status", "hooks", "notifications"):
            _unknown(path, key)

    display = data.get("display")
    if display is not None:
        _need_table(display, "display", path)
        for key, value in display.items():
            if key == "windows":
                cfg.display.windows = _windows_list(value, "display.windows", path)
            elif key == "brightness":
                cfg.display.brightness = _int_in(value, "display.brightness", path, 0, 100)
            elif key == "paused":
                cfg.display.paused = _bool(value, "display.paused", path)
            elif key == "sleep_with_mac":
                cfg.display.sleep_with_mac = _bool(value, "display.sleep_with_mac", path)
            elif key == "gauge":
                cfg.display.gauge = _gauge(value, "display.gauge", path)
            elif key == "percent_colors":
                cfg.display.percent_colors = _bool(value, "display.percent_colors", path)
            elif key == "separator":
                cfg.display.separator = _separator(value, "display.separator", path)
            elif key == "language":
                cfg.display.language = _language(value, "display.language", path)
            elif key == "week_start":
                cfg.display.week_start = _week_start(value, "display.week_start", path)
            elif key == "night":
                _need_table(value, "display.night", path)
                cfg.display.night = _build_night(value, path)
            else:
                _unknown(path, "display." + key)

    layout = data.get("layout")
    if layout is not None:
        _need_table(layout, "layout", path)
        for key, value in layout.items():
            if key == "panels":
                cfg.layout.panels = _panels(value, "layout.panels", path)
            else:
                _unknown(path, "layout." + key)

    desktop = data.get("desktop")
    if desktop is not None:
        _need_table(desktop, "desktop", path)
        for key, value in desktop.items():
            if key == "columns":
                cfg.desktop.columns = _int_in(value, "desktop.columns", path, 1, DESKTOP_MAX_COLUMNS)
            elif key == "panels":
                cfg.desktop.panels = tuple(_panels(value, "desktop.panels", path, DESKTOP_MAX_CELLS))
            else:
                _unknown(path, "desktop." + key)

    poll = data.get("poll")
    if poll is not None:
        _need_table(poll, "poll", path)
        for key, value in poll.items():
            if key == "interval":
                cfg.poll.interval = _int_in(value, "poll.interval", path, INTERVAL_MIN)
            elif key == "redraw":
                cfg.poll.redraw = _int_in(value, "poll.redraw", path, REDRAW_MIN)
            else:
                _unknown(path, "poll." + key)

    pacing = data.get("pacing")
    if pacing is not None:
        _need_table(pacing, "pacing", path)
        for key, value in pacing.items():
            if key == "tight":
                cfg.pacing.tight = _float_in(value, "pacing.tight", path, 0, 100)
            elif key == "on_track":
                cfg.pacing.on_track = _float_in(value, "pacing.on_track", path, 0, 100)
            elif key in ("early_tolerance", "end_tolerance"):
                setattr(cfg.pacing, key, _float_in(value, "pacing." + key, path, 0, 100))
            elif key == "sleep":
                _need_table(value, "pacing.sleep", path)
                cfg.pacing.sleep = _build_sleep(value, path)
            else:
                _unknown(path, "pacing." + key)

    if cfg.pacing.end_tolerance > cfg.pacing.early_tolerance:
        raise ConfigError(t("config.tolerance_order", path=path))

    history = data.get("history")
    if history is not None:
        _need_table(history, "history", path)
        for key, value in history.items():
            if key == "retention_days":
                cfg.history.retention_days = _float_in(
                    value, "history.retention_days", path, 1, RETENTION_DAYS_MAX)
            else:
                _unknown(path, "history." + key)

    service_status = data.get("service_status")
    if service_status is not None:
        _need_table(service_status, "service_status", path)
        for key, value in service_status.items():
            if key == "enabled":
                cfg.service_status.enabled = _bool(
                    value, "service_status.enabled", path)
            else:
                _unknown(path, "service_status." + key)

    providers = data.get("providers")
    if providers is not None:
        _need_table(providers, "providers", path)
        for key, value in providers.items():
            if key == "local":
                # [providers.local.<名前>]: ローカル LLM サーバー (台数分)
                cfg.providers.local = _local_providers(value, path)
                continue
            if key not in PROVIDERS:
                _unknown(path, "providers." + key)
                continue
            sub_key = "providers." + key
            _need_table(value, sub_key, path)
            for sub, sub_value in value.items():
                if sub == "enabled":
                    setattr(cfg.providers, key, _bool(sub_value, sub_key + ".enabled", path))
                elif key == kimi_code.ID and sub == "region":
                    cfg.providers.kimicode_region = _choice(
                        sub_value, sub_key + ".region", path, tuple(kimi_code.USAGE_URLS))
                elif sub == "token_refresh":
                    if key in TOKEN_REFRESH_PROVIDERS:
                        setattr(cfg.providers, key + "_token_refresh", _token_refresh(
                            sub_value, sub_key + ".token_refresh", path, key))
                        if key == "grok":
                            cfg.providers.grok_token_refresh_explicit = True
                    else:
                        _unknown(path, "%s.%s" % (sub_key, sub))
                elif sub == "windows":
                    items = _windows_list(sub_value, sub_key + ".windows", path)
                    if items:  # 空リスト (= 全部) は「未指定」と同じ扱いにする
                        cfg.providers.windows[key] = items
                elif sub == "color":
                    cfg.providers.colors[key] = _color(sub_value, sub_key + ".color", path)
                elif sub == "accounts":
                    _build_accounts(cfg.providers, key, sub_value, path)
                else:
                    _unknown(path, "%s.%s" % (sub_key, sub))

    routing = data.get("routing")
    if routing is not None:
        _need_table(routing, "routing", path)
        workers_value: Any = None
        order_value: Any = None
        models_value: Any = None
        model_order_value: Any = None
        for key, value in routing.items():
            if key == "enabled":
                cfg.routing.enabled = _bool(value, "routing.enabled", path)
            elif key == "floor_percent":
                cfg.routing.floor_percent = _float_in(value, "routing.floor_percent", path, 0, 100)
            elif key == "floor_hours":
                hours = _float_in(value, "routing.floor_hours", path, 0)
                if not math.isfinite(hours):
                    raise ConfigError(t("config.float_required", path=path,
                                        name="routing.floor_hours", range=_range_txt(0, None), value=value))
                cfg.routing.floor_hours = hours
            elif key == "stale_minutes":
                cfg.routing.stale_minutes = _int_in(
                    value, "routing.stale_minutes", path, 1, STALE_MINUTES_MAX)
            elif key == "long_over_margin_minutes":
                cfg.routing.long_over_margin_minutes = _float_in(
                    value, "routing.long_over_margin_minutes", path, 0)
            elif key == "short_over_margin_minutes":
                if value is None:  # config --json の既定値
                    cfg.routing.short_over_margin_minutes = None
                    continue
                margin = _float_in(value, "routing.short_over_margin_minutes", path, 0)
                if not math.isfinite(margin) or margin <= 0:
                    raise ConfigError(t("config.float_required", path=path,
                                        name="routing.short_over_margin_minutes",
                                        range="> 0", value=value))
                cfg.routing.short_over_margin_minutes = margin
            elif key == "use_credits":
                cfg.routing.use_credits = _credit_providers(
                    value, "routing.use_credits", path)
            elif key == "workers":
                workers_value = value
            elif key == "worker_order":
                # config --json が併せて返す表示順 (JSON のオブジェクトはキー順を
                # 保てないため、アプリ向けに順番だけ別キーで運ぶ)
                order_value = value
            elif key == "prefer":
                cfg.routing.prefer = _prefer_map(value, path)
            elif key == "models":
                models_value = value
            elif key == "model_order":
                model_order_value = value
            else:
                _unknown(path, "routing." + key)
        if workers_value is not None:
            cfg.routing.workers = _worker_map(workers_value, path,
                                              order=_worker_order_list(order_value, path))
        if "models" in routing:
            cfg.routing.models = _model_map(models_value, path, model_order_value)

    hooks = data.get("hooks")
    if hooks is not None:
        _need_table(hooks, "hooks", path)
        for key, value in hooks.items():
            if key == "enabled":
                cfg.hooks.enabled = _bool(value, "hooks.enabled", path)
            elif key == "events":
                items = _windows_list(value, "hooks.events", path,
                                      example='events = ["status", "reset", "burst", "credit"]')
                cfg.hooks.events = [_choice(item, "hooks.events", path, HOOK_EVENTS)
                                    for item in items]
            elif key == "argv":
                cfg.hooks.argv = _string_array(value, "hooks.argv", path,
                                               example='argv = ["/absolute/path", "--fixed-arg"]')
            else:
                _unknown(path, "hooks." + key)
        if cfg.hooks.enabled and not cfg.hooks.argv:
            raise ConfigError(t("config.hooks_argv_required", path=path))
        if cfg.hooks.argv and not os.path.isabs(cfg.hooks.argv[0]):
            raise ConfigError(t("config.hooks_absolute", path=path, value=cfg.hooks.argv[0]))
    notifications = data.get("notifications")
    if notifications is not None:
        _need_table(notifications, "notifications", path)
        for key, value in notifications.items():
            if key in NOTIFICATION_KINDS:
                setattr(cfg.notifications, key, _bool(value, "notifications." + key, path))
            elif key == "leftover_min_percent":
                cfg.notifications.leftover_min_percent = _float_in(
                    value, "notifications.leftover_min_percent", path, 0, 100)
            else:
                _unknown(path, "notifications." + key)
    return cfg


def _string_array(value: Any, key: str, path: Path, example: str) -> List[str]:
    """文字列の配列。引数は意味のある空白もあるので strip しない。"""
    if not isinstance(value, list) or any(not isinstance(v, str) for v in value):
        raise ConfigError(t("config.list_required", path=path, name=key, example=example))
    return list(value)


def _build_accounts(providers: Providers, provider: str, value: Any, path: Path) -> None:
    prefix = f"providers.{provider}.accounts"
    if provider not in API_KEY_PROVIDERS:
        raise ConfigError(t("config.accounts_unsupported", path=path, name=prefix))
    _need_table(value, prefix, path)
    for name, table in value.items():
        identity = account_identity(provider, name) if isinstance(name, str) else None
        if identity is None:
            raise ConfigError(t("config.account_name", path=path, name=name))
        _, _, pid = identity
        key = f"{prefix}.{name}"
        _need_table(table, key, path)
        for field in table.keys() - {"enabled", "windows"}:
            _unknown(path, f"{key}.{field}")
        enabled = _bool(table.get("enabled", True), key + ".enabled", path)
        windows = _windows_list(table.get("windows", []), key + ".windows", path)
        if windows:
            providers.windows[pid] = windows
        providers.accounts[pid] = ApiAccount(provider, name, pid, enabled)


def _worker_order_list(order: Any, path: Path) -> Optional[List[str]]:
    """routing.worker_order: 表示順 (文字列の配列)。形式だけここで検査する。

    配列形式の workers と一緒に来たときも検査する (正しければ配列の順を優先し、
    worker_order は無視。dict 形式のときはこの順に並べ直す)。
    """
    if order is None:
        return None
    if not isinstance(order, list) or any(not isinstance(n, str) for n in order):
        raise ConfigError(t("config.list_required", path=path,
                            name="routing.worker_order", example='["glm", "codex"]'))
    return order


def _panels(value: Any, key: str, path: Path, limit: int = MAX_PANEL_COLUMNS) -> List[Panel]:
    """[[layout.panels]] の配列を検証して Panel のリストにする。

    外部画面は large 1 枚か small 2 枚で 1 列、空き枠は small のみ。
    デスクトップは 1 要素が 1 セルで、全サイズで空き枠を許可する。
    """
    if not isinstance(value, list) or any(not isinstance(v, dict) for v in value):
        raise ConfigError(t("config.panels_not_array", path=path, name=key))
    panels = [_panel(item, "%s[%d]" % (key, i), path, allow_empty_large=(key == "desktop.panels"))
              for i, item in enumerate(value)]
    ncols = len(panels) if key == "desktop.panels" else len(group_columns(panels))
    if ncols > limit:
        raise ConfigError(t("config.too_many_columns", path=path, name=key,
                            max=limit, actual=ncols))
    return panels


def _panel(table: Any, key: str, path: Path, allow_empty_large: bool = False) -> Panel:
    """[[layout.panels]] の 1 要素を検証して Panel にする。main は必須
    (size = "small" の空き枠 main = "" を除く。size を読んでから判定する)。"""
    panel = Panel(main="", subs=None)
    for sub, value in table.items():
        if sub == "main":
            if not isinstance(value, str):
                raise ConfigError(t("config.panel_main_not_string", path=path,
                                    name=key + ".main", value=value))
            panel.main = value.strip()
        elif sub == "subs":
            if value is None:
                continue  # JSON null = automatic, same as leaving it out
            panel.subs = _windows_list(value, key + ".subs", path,
                                       example='subs = ["claude:5h"]')
        elif sub == "size":
            panel.size = (_choice(value, key + ".size", path, ("large", "small", "slim"))
                          if allow_empty_large else _size(value, key + ".size", path))
        elif sub == "second_bar":
            if value is None:
                continue  # JSON null = automatic, same as leaving it out
            panel.second_bar = _bool(value, key + ".second_bar", path)
        elif sub == "second_window":
            if value is None:
                continue
            if not isinstance(value, str):
                raise ConfigError(t("config.panel_main_not_string", path=path,
                                    name=key + ".second_window", value=value))
            panel.second_window = value.strip() or None
        else:
            _unknown(path, key + "." + sub)
    if allow_empty_large:
        if panel.size != "large" and panel.subs is not None:
            raise ConfigError("%s: subs is only valid for large panels" % key)
        if panel.size != "small" and (panel.second_bar is not None or panel.second_window is not None):
            raise ConfigError("%s: second_bar and second_window are only valid for small panels" % key)
    if not panel.main:
        if panel.size == "small" or (allow_empty_large and "main" in table):
            return panel  # main = "" の small は空き枠: その段は空のまま位置を保つ
        raise ConfigError(t("config.panel_main_required", path=path, name=key))
    return panel


def _build_night(table: Dict[str, Any], path: Path) -> Night:
    night = Night()
    for key, value in table.items():
        if key == "start":
            night.start = _time(value, "display.night.start", path)
        elif key == "end":
            night.end = _time(value, "display.night.end", path)
        elif key == "brightness":
            night.brightness = _int_in(value, "display.night.brightness", path, 0, 100)
        else:
            _unknown(path, "display.night." + key)
    return night


def _build_sleep(table: Dict[str, Any], path: Path) -> Sleep:
    """[pacing.sleep]: 睡眠帯。start と end は必須、start == end は長さ 0
    なのでエラーにする。"""
    sleep = Sleep()
    seen: Set[str] = set()
    for key, value in table.items():
        if key == "start":
            sleep.start = _time(value, "pacing.sleep.start", path)
            seen.add(key)
        elif key == "end":
            sleep.end = _time(value, "pacing.sleep.end", path)
            seen.add(key)
        elif key == "skip":
            sleep.skip = _skip_list(value, path)
        elif key == "advice":
            if not isinstance(value, str) or value not in SLEEP_ADVICES:
                raise ConfigError(t("config.choice_required", path=path,
                                    name="pacing.sleep.advice",
                                    choices=" / ".join('"%s"' % a for a in SLEEP_ADVICES),
                                    value=value))
            sleep.advice = value
        else:
            _unknown(path, "pacing.sleep." + key)
    for required in ("start", "end"):
        if required not in seen:
            raise ConfigError(t("config.sleep_time_required", path=path,
                                name="pacing.sleep." + required))
    if sleep.start == sleep.end:
        raise ConfigError(t("config.sleep_same_time", path=path))
    return sleep


def _skip_list(value: Any, path: Path) -> List[str]:
    """pacing.sleep.skip: 睡眠を適用しない provider id の配列。"""
    if not isinstance(value, list) or any(not isinstance(v, str) for v in value):
        raise ConfigError(t("config.list_required", path=path, name="pacing.sleep.skip",
                            example='skip = ["glm"]'))
    items = [v.strip() for v in value]
    for item in items:
        if item not in SLEEP_PROVIDERS:
            raise ConfigError(t("config.choice_required", path=path,
                                name="pacing.sleep.skip",
                                choices=" / ".join('"%s"' % p for p in SLEEP_PROVIDERS),
                                value=item))
    return items


def _worker_map(value: Any, path: Path,
                order: Optional[List[str]] = None) -> Dict[str, List[str]]:
    """routing.workers: ワーカー名 → 判定に使う窓 id の配列 (末尾 * は前方一致)。

    TOML / dict 形式のほかに、app の config --set-json 用に
    [{"name": ..., "windows": [...]}] の配列形式も受け付ける (JSON の
    オブジェクトはキー順を保てないため、アプリは順番のある配列で送る)。
    order (routing.worker_order、_worker_order_list で検査済みの文字列の配列) は
    dict 形式のときその順に並べ直す (order 外の名前は名前順で後ろに回る)。
    配列形式の順が優先なので、order が併せて来ても無視する。
    値に part_of 付きの内訳窓を書いても判定に入らない (gate 側で除外)。
    空リストは「どの窓も使わない」になってしまうのでエラーにする。
    名前は gate.WORKER_NAME_RE (1 行の安全な短い名前) に限定する。判定の 1 行は
    SessionStart フックで AI の文脈に入るため (strip 前後で重複する名前も
    workers_duplicate で落とす)。
    """
    from .gate import WORKER_NAME_RE  # 遅 import: gate は TYPE_CHECKING で config を参照

    def _entry(name: Any, ids: Any) -> Tuple[str, List[str]]:
        if not isinstance(name, str) or not WORKER_NAME_RE.fullmatch(name.strip(" ")):
            raise ConfigError(t("config.workers_bad_name", path=path,
                                name=name if isinstance(name, str) else name))
        items = _windows_list(ids, "routing.workers.%s" % name.strip(" "), path,
                              example='["glm:5h", "glm:weekly"] または ["grok:*"]')
        if not items:
            raise ConfigError(t("config.workers_empty", path=path, name=name.strip(" ")))
        return name.strip(" "), items

    out: Dict[str, List[str]] = {}
    if isinstance(value, list):
        # アプリ (config --set-json) 用の配列形式。順番が line の表示順になる。
        for i, item in enumerate(value):
            if not isinstance(item, dict) or "name" not in item or "windows" not in item:
                raise ConfigError(t("config.workers_entry_required", path=path,
                                    index=i, value=item))
            name, items = _entry(item["name"], item["windows"])
            if name in out:
                raise ConfigError(t("config.workers_duplicate", path=path, name=name))
            out[name] = items
        return out
    if not isinstance(value, dict) or any(not isinstance(k, str) or not k.strip()
                                          for k in value):
        raise ConfigError(t("config.workers_required", path=path, value=value))
    for name, ids in value.items():
        stripped, items = _entry(name, ids)
        if stripped in out:  # strip 後に重複するキー ("a" と " a " など)
            raise ConfigError(t("config.workers_duplicate", path=path, name=stripped))
        out[stripped] = items
    if order is not None:
        ranked = {n: i for i, n in enumerate(order)}
        out = dict(sorted(out.items(),
                          key=lambda kv: (ranked.get(kv[0], len(ranked)), kv[0])))
    return out


# -------------------------------------------------------- value validators


def _local_providers(value: Any, path: Path) -> Dict[str, LocalProvider]:
    """[providers.local.<名前>] のテーブルを検証して LocalProvider の並びにする。

    名前は "local:<名前>" の窓 id・キーチェーン account に使うので、
    routing.workers のワーカー名 (gate.WORKER_NAME_RE) と同じ条件に限定する。
    engine = "custom" のときは指標名の既定が無いので running_metric /
    waiting_metric が必須。ほかのエンジンでも上書きできる。
    """
    from .providers.local import LOCAL_ENGINES, LOCAL_TIMEOUT_MAX
    from .gate import WORKER_NAME_RE

    if not isinstance(value, dict) or any(not isinstance(k, str) for k in value):
        raise ConfigError(t("config.local_table", path=path, value=value))
    out: Dict[str, LocalProvider] = {}
    for raw_name, table in value.items():
        # 前後に空白のある名前は、strip すると黙って上書し合うので拒否する。
        name = raw_name
        if not name or name != name.strip() or not WORKER_NAME_RE.fullmatch(name):
            raise ConfigError(t("config.local_name", path=path, name=raw_name))
        sub = "providers.local." + name
        _need_table(table, sub, path)
        entry = LocalProvider(name=name, base_url="", capacity=1)
        seen: Set[str] = set()
        for key, item in table.items():
            if key == "enabled":
                entry.enabled = _bool(item, sub + ".enabled", path)
            elif key == "label":
                if not isinstance(item, str) or not item.strip() or len(item) > 40:
                    raise ConfigError(t("config.local_label", path=path,
                                        name=sub + ".label", value=item))
                entry.label = item.strip()
            elif key == "base_url":
                if not isinstance(item, str) or not _http_url(item.strip()):
                    raise ConfigError(t("config.local_url", path=path, name=name,
                                        value=item))
                entry.base_url = item.strip()
                seen.add("base_url")
            elif key == "engine":
                entry.engine = _choice(item, sub + ".engine", path, LOCAL_ENGINES)
            elif key == "capacity":
                entry.capacity = _int_in(item, sub + ".capacity", path, 1)
                seen.add("capacity")
            elif key == "metrics_path":
                if not isinstance(item, str) or not item.startswith("/") or len(item) > 200:
                    raise ConfigError(t("config.local_metrics_path", path=path,
                                        name=name, value=item))
                entry.metrics_path = item
            elif key in ("running_metric", "waiting_metric"):
                if not isinstance(item, str) or not item.strip() or len(item) > 200:
                    raise ConfigError(t("config.local_metric_name", path=path,
                                        name=sub + "." + key, value=item))
                setattr(entry, key, item.strip())
            elif key == "api_key_env":
                if not isinstance(item, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", item):
                    raise ConfigError(t("config.local_env_name", path=path,
                                        name=name, value=item))
                entry.api_key_env = item
            elif key == "timeout":
                seconds = _float_in(item, sub + ".timeout", path, 0, LOCAL_TIMEOUT_MAX)
                if seconds <= 0:
                    raise ConfigError(t("config.local_timeout", path=path, name=name,
                                        value=item))
                entry.timeout = seconds
            elif key == "color":
                # providers.<p>.color と同じ検証。status.json の colors は
                # "local:<名前>" をキーにして render に渡される。
                entry.color = _color(item, sub + ".color", path)
            else:
                _unknown(path, sub + "." + key)
        for required in ("base_url", "capacity"):
            if required not in seen:
                raise ConfigError(t("config.local_required", path=path,
                                    name="%s.%s" % (sub, required)))
        if entry.engine == "custom" and (not entry.running_metric or not entry.waiting_metric):
            raise ConfigError(t("config.local_custom_metrics", path=path, name=name))
        out[name] = entry
    return out


def _http_url(value: str) -> bool:
    """http(s) の URL として最低限の形を持つか (ホスト名は必須)。
    userinfo (user:pass@)・query・fragment は認証情報の漏れ経路になり得るので拒否。
    ポート番号として不正 (範囲外・非数値) なものも urlsplit と同じ判定で拒否。"""
    try:
        parts = urllib.parse.urlsplit(value)
        parts.port  # 不正なポートはここで ValueError
    except ValueError:
        return False
    return (parts.scheme in ("http", "https") and bool(parts.hostname)
            and not parts.username and not parts.password
            and not parts.query and not parts.fragment)

def _prefer_map(value: Any, path: Path) -> Dict[str, List[str]]:
    from .gate import safe_worker_name
    if not isinstance(value, dict):
        raise ConfigError(f"{path}: routing.prefer must be a table")
    out = {}
    for name, models in value.items():
        if (not safe_worker_name(name) or not isinstance(models, list)
                or any(not safe_worker_name(model) for model in models)
                or len(set(models)) != len(models)):
            raise ConfigError(f"{path}: invalid routing.prefer group or model list")
        out[name] = list(models)
    return out


def _model_map(value: Any, path: Path, order: Any = None) -> Dict[str, RoutingModel]:
    from .gate import safe_worker_name
    if not isinstance(value, dict):
        raise ConfigError(t("config.models_table", path=path, name="routing.models"))
    out: Dict[str, RoutingModel] = {}
    for name, entry in value.items():
        if not safe_worker_name(name):
            raise ConfigError(t("config.models_name", path=path, name=name))
        key = "routing.models." + name
        if not isinstance(entry, dict):
            raise ConfigError(t("config.models_table", path=path, name=key))
        for sub in entry:
            if sub not in ("workers", "roles", "invoke", "edit", "note", "enabled"):
                raise ConfigError(t("config.models_unknown", path=path, name=key + "." + str(sub)))
        workers = entry.get("workers")
        if not isinstance(workers, list) or not workers or any(not safe_worker_name(w) for w in workers):
            raise ConfigError(t("config.models_workers", path=path, name=key + ".workers"))
        roles = entry.get("roles")
        if not isinstance(roles, list) or not roles or any(r not in ("impl", "review", "consult") for r in roles):
            raise ConfigError(t("config.models_roles", path=path, name=key + ".roles"))
        strings = {}
        for sub, limit in (("invoke", 160), ("note", 120)):
            v = entry.get(sub, "")
            if (not isinstance(v, str) or len(v) > limit or
                    any(unicodedata.category(c).startswith("C") or
                        unicodedata.category(c) in ("Zl", "Zp") for c in v)):
                raise ConfigError(t("config.models_text", path=path, name=key + "." + sub, max=limit))
            strings[sub] = v
        edit = _bool(entry.get("edit", False), key + ".edit", path)
        enabled = _bool(entry.get("enabled", True), key + ".enabled", path)
        out[name] = RoutingModel(list(workers), list(roles), strings["invoke"], edit,
                                 strings["note"], enabled)
    if order is not None:
        if not isinstance(order, list) or any(not safe_worker_name(n) for n in order):
            raise ConfigError(t("config.models_order", path=path))
        ranked = {n: i for i, n in enumerate(order)}
        out = dict(sorted(out.items(), key=lambda kv: (ranked.get(kv[0], len(ranked)), kv[0])))
    return out

def _unknown(path: Path, key: str) -> None:
    log.warning("config: %s: 未知のキー '%s' を無視します", path, key)


def _need_table(value: Any, key: str, path: Path) -> None:
    if not isinstance(value, dict):
        raise ConfigError(t("config.need_table", path=path, name=key, value=value))


def _range_txt(lo: float, hi: Optional[float]) -> str:
    if hi is None:
        return t("config.range_min", lo=lo)
    return t("config.range_between", lo=lo, hi=hi)


def _int_in(value: Any, key: str, path: Path, lo: int, hi: Optional[int] = None) -> int:
    bad = isinstance(value, bool) or not isinstance(value, int) or value < lo \
        or (hi is not None and value > hi)
    if bad:
        raise ConfigError(t("config.int_required", path=path, name=key,
                            range=_range_txt(lo, hi), value=value))
    return value


def _float_in(value: Any, key: str, path: Path, lo: float, hi: Optional[float] = None) -> float:
    try:
        bad = isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < lo \
            or (hi is not None and value > hi)
    except OverflowError:
        bad = True
    if bad:
        raise ConfigError(t("config.float_required", path=path, name=key,
                            range=_range_txt(lo, hi), value=value))
    return float(value)


def _bool(value: Any, key: str, path: Path) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(t("config.bool_required", path=path, name=key, value=value))
    return value


def _windows_list(value: Any, key: str, path: Path,
                  example: str = 'windows = ["claude:weekly"]') -> List[str]:
    if not isinstance(value, list) or any(not isinstance(v, str) for v in value):
        raise ConfigError(t("config.list_required", path=path, name=key, example=example))
    items = [v.strip() for v in value]
    if any(not v for v in items):
        raise ConfigError(t("config.empty_string", path=path, name=key))
    return items


def _credit_providers(value: Any, key: str, path: Path) -> List[str]:
    """クレジット利用を許す provider 名の配列。重複は除く (順序は保つ)。"""
    if not isinstance(value, list) or any(not isinstance(v, str) for v in value):
        raise ConfigError(t("config.list_required", path=path, name=key,
                            example='use_credits = ["codex"]'))
    out: List[str] = []
    for item in value:
        provider = _choice(item.strip(), key, path, PROVIDERS)
        if provider not in out:
            out.append(provider)
    return out


def _choice(value: Any, key: str, path: Path, choices) -> str:
    if value not in choices:
        raise ConfigError(t("config.choice_required", path=path, name=key,
                            choices=" / ".join('"%s"' % c for c in choices), value=value))
    return value


def _size(value: Any, key: str, path: Path) -> str:
    return _choice(value, key, path, SIZES)


def _color(value: Any, key: str, path: Path) -> str:
    if (not isinstance(value, str) or len(value) != 7 or value[0] != "#"
            or any(c not in "0123456789abcdefABCDEF" for c in value[1:])):
        raise ConfigError(t("config.color_required", path=path, name=key, value=value))
    return value


def _gauge(value: Any, key: str, path: Path) -> str:
    return _choice(value, key, path, GAUGES)


def _token_refresh(value: Any, key: str, path: Path, provider: str) -> str:
    modes = TOKEN_REFRESH_MODES + (("exec",) if provider in EXEC_TOKEN_REFRESH_PROVIDERS else ())
    return _choice(value, key, path, modes)


def _separator(value: Any, key: str, path: Path) -> str:
    if not isinstance(value, str) or len(value) > SEPARATOR_MAX:
        raise ConfigError(t("config.separator_required", path=path, name=key,
                            value=value, max=SEPARATOR_MAX))
    return value


def _language(value: Any, key: str, path: Path) -> str:
    return _choice(value, key, path, LANGUAGE_CHOICES)


def _week_start(value: Any, key: str, path: Path) -> str:
    return _choice(value, key, path, WEEK_STARTS)


def _fmt_float(value: float) -> str:
    """整数なら "35"、端数があれば "1.5" (TOML の float として読める形)。"""
    return str(int(value)) if float(value).is_integer() else repr(float(value))


def _format_time(value: time) -> str:
    return value.isoformat(timespec="seconds" if value.second else "minutes")


_TOML_BARE_KEY_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def _toml_key(key: str) -> str:
    """TOML のキーとして書ける形にする。ドットなど bare key に使えない文字を
    含む名前は quoted key にする (ドットを階層区切りと誤読させない)。"""
    if _TOML_BARE_KEY_RE.fullmatch(key):
        return key
    return json.dumps(key, ensure_ascii=False)


def _time(value: Any, key: str, path: Path) -> time:
    if not isinstance(value, str) or not re.fullmatch(r"\d{2}:\d{2}(?::\d{2})?", value.strip()):
        raise ConfigError(t("config.time_required", path=path, name=key, value=value))
    try:
        return time.fromisoformat(value.strip())
    except ValueError:
        raise ConfigError(t("config.time_required", path=path, name=key, value=value)) from None


# ------------------------------------------------------------------ helpers

def brightness_for(cfg: Config, now: Optional[datetime] = None) -> int:
    """その時刻に適用すべき明るさ（夜間帯なら night.brightness、それ以外は display.brightness）。"""
    if now is None:
        now = datetime.now().astimezone()
    night = cfg.display.night
    if night is not None and night.is_night(now):
        return night.brightness
    return cfg.display.brightness


def sleep_for(sleep: Optional[Sleep], provider: str) -> Optional[Tuple[time, time]]:
    """provider のペース判定に使う睡眠帯 (start, end)。

    `sleep` は cfg.pacing.sleep（None = 未設定）。provider が skip に入って
    いれば None（壁時計のままの判定 = 従来どおり）。
    """
    if sleep is None or provider in sleep.skip:
        return None
    return (sleep.start, sleep.end)


def wants_bedtime(sleep: Optional[Sleep], provider: str) -> bool:
    """provider の表示に advice = "bedtime" を効かせるか。

    `sleep` は cfg.pacing.sleep（None = 未設定）。advice が "bedtime" で、
    provider が skip に入っていないときだけ True（compute_pace の bedtime 引数）。
    """
    return sleep is not None and sleep.advice == "bedtime" \
        and provider not in sleep.skip


def format_toml(cfg: Config) -> str:
    """実際に使われる設定（既定値込み）を TOML 風の文字列にする。

    出力は load_config で読み戻せる（config --set-json の保存形式）。
    """
    d = cfg.display
    lines = [
        "# quota-canvas: 実際に使用中の設定（既定値込み）",
        "# この内容をそのまま保存して使えます: %s" % DEFAULT_PATH,
        "",
        "[display]",
        '# 表示する窓 ID を順番に書く。空 [] なら全部を既定の並びで表示。',
        'windows = %s' % json.dumps(d.windows, ensure_ascii=False),
        "brightness = %d" % d.brightness,
        '# ゲージの向き: "remaining" = 残りで表示 / "used" = 使用量で表示',
        'gauge = "%s"' % d.gauge,
        "# true なら % の数字を利用状況の色にする（超過・枯渇は赤、余裕ありは緑）。",
        "# false なら全部白",
        "percent_colors = %s" % ("true" if d.percent_colors else "false"),
        '# 文の区切り (例 "／", " · ")。"" なら表示言語の既定（日本語「／」、英語「 · 」）',
        'separator = %s' % json.dumps(d.separator, ensure_ascii=False),
        '# 表示言語: "auto" = macOS の言語設定に従う / "ja" = 日本語 / "en" = 英語',
        'language = "%s"' % d.language,
        '# カレンダーパネル（layout で main = "calendar" を置いたとき）の週の始まり:',
        '# "sunday"（日曜始まり） / "monday"（月曜始まり）',
        'week_start = "%s"' % d.week_start,
        "# true の間は画面への描画を止める（メニューバーアプリの「一時停止」）",
        "paused = %s" % ("true" if d.paused else "false"),
        "# true なら Mac のスリープ（ディスプレイ/システム）に合わせて画面を黒 1 枚と",
        "# 明るさ 0 で消灯し、復帰したら明るさと表示を戻す",
        "sleep_with_mac = %s" % ("true" if d.sleep_with_mac else "false"),
    ]
    if d.night is not None:
        lines += [
            "",
            "[display.night]",
            'start = "%s"' % _format_time(d.night.start),
            'end = "%s"' % _format_time(d.night.end),
            "brightness = %d" % d.night.brightness,
        ]
    else:
        lines += [
            "",
            "# [display.night] は未設定（夜間減光は無効）。使うなら次の 4 行の # を外す:",
            '# [display.night]',
            '# start = "23:00"',
            '# end = "07:00"',
            '# brightness = 20',
        ]
    lines += [
        "",
        "# 画面の配置 ([[layout.panels]])。未指定なら取得できたサービスを自動配置します。",
        '# main = メインの窓 ID ("claude:weekly") かサービス ID ("gemini")。'
        'main = "" は size = "small" のときだけ可（その段は空き枠になる）',
        '#   "calendar" を書くと今日の属する月のカレンダーパネルになる（サブなし、',
        '#   週の始まりは display.week_start）',
        '# subs = 大きいパネルの下に並べるサブの窓 ID (large のみ)',
        '# size = "large" (大きいパネル、1 枚で 1 列) | "small" (小さいパネル、'
        '連続する 2 枚で 1 列の上下 2 段)',
        '# second_bar = small パネルの下に 2 本目のバー（5 時間・日次などの短い窓）を出すか。'
        'true | false。省略で自動（OpenCode Go・OpenDesign Go・Gemini・Devin だけ出す）。large では無視',
        '# second_window = 2 本目のバーに出す窓 ID（同じサービスの窓。省略で自動）',
        '# 上限: 列は最大 5 つ（全部 small なら最大 10 枚）。',
    ]
    if cfg.layout.panels:
        for p in cfg.layout.panels:
            lines += [
                "[[layout.panels]]",
                'main = %s' % json.dumps(p.main, ensure_ascii=False),
            ]
            if p.subs is None:
                lines.append("# subs を省略: 同じサービスの残りの窓を自動でサブに並べる")
            else:
                lines += [
                    "# サブに並べる窓 ID。空 [] ならサブなし",
                    "subs = %s" % json.dumps(p.subs, ensure_ascii=False),
                ]
            lines.append('size = "%s"' % p.size)
            if p.second_bar is not None:
                lines.append("second_bar = %s" % ("true" if p.second_bar else "false"))
            if p.second_window is not None:
                lines.append("second_window = %s"
                             % json.dumps(p.second_window, ensure_ascii=False))
    else:
        lines += [
            "# [[layout.panels]]",
            '# main = "claude:weekly"',
            '# subs = ["claude:5h"]',
            '# size = "large"',
        ]
    lines += ["", "# デスクトップの配置。未指定ならサービスを自動配置します。",
              "[desktop]", "columns = %d" % cfg.desktop.columns]
    for p in cfg.desktop.panels:
        lines += ["", "[[desktop.panels]]", "main = %s" % json.dumps(p.main, ensure_ascii=False),
                  'size = "%s"' % p.size]
        if p.subs is not None:
            lines.append("subs = %s" % json.dumps(p.subs, ensure_ascii=False))
        if p.second_bar is not None:
            lines.append("second_bar = %s" % ("true" if p.second_bar else "false"))
        if p.second_window is not None:
            lines.append("second_window = %s" % json.dumps(p.second_window, ensure_ascii=False))
    lines += [
        "",
        "[poll]",
        "interval = %d" % cfg.poll.interval,
        "redraw = %d" % cfg.poll.redraw,
        "",
        "[history]",
        "# 使用率のサンプル (history.jsonl) を残す日数。長くすると週次・月次の",
        "# 傾向を見られます。短くすると次の整理で古い行が消えます。",
        "retention_days = %s" % _fmt_float(cfg.history.retention_days),

        "[service_status]",
        "# 公式 status 源（Claude / Codex / Gemini）の障害情報を画面と status.json に",
        "# 添えます。情報提供だけで、routing / gate の判定には使いません。",
        "# false にすると取得も表示もしません（status.json に service_status を書きません）。",
        "enabled = %s" % ("true" if cfg.service_status.enabled else "false"),
        "",
        "[pacing]",
        "early_tolerance = %r" % cfg.pacing.early_tolerance,
        "end_tolerance = %r" % cfg.pacing.end_tolerance,
    ]
    if cfg.pacing.sleep is not None:
        s = cfg.pacing.sleep
        lines += [
            "# 睡眠帯: ペース判定（over / tight / on_track / spare）を「起きている時間」で",
            "# 判定する。寝る前（start）までに枠を使い切れるかの目安になる。",
            "# start > end なら日付をまたぐ。skip に入れた provider には適用しない。",
            '# advice = "bedtime" なら、寝る時刻がリセットより先のときアドバイス行の',
            "# 残り時間を「寝るまで」で出す（既定の \"reset\" はリセット基準のまま）。",
            "[pacing.sleep]",
            'start = "%s"' % _format_time(s.start),
            'end = "%s"' % _format_time(s.end),
            "skip = %s" % json.dumps(s.skip, ensure_ascii=False),
            'advice = "%s"' % s.advice,
        ]
    else:
        lines += [
            "",
            "# [pacing.sleep] は未設定（ペース判定は壁時計どおり）。使うなら次の 5 行の # を外す:",
            '# [pacing.sleep]',
            '# start = "00:00"',
            '# end = "08:00"',
            '# skip = ["glm"]',
            '# advice = "bedtime"',
        ]
    lines += [
        "",
        "[hooks]",
        "# status.json の変化を外部コマンドへ渡すフック (既定オフ)。",
        "# argv[0] は絶対パス。shell は挟まず、引数は固定文字列だけ。enabled = true なら argv は必須。",
        "# stdin は最小限の 1 行 JSON。配送は best-effort なので冪等なコマンドにしてください。",
        "enabled = %s" % ("true" if cfg.hooks.enabled else "false"),
        "# 出すイベント: status / reset / burst / credit",
        "events = %s" % json.dumps(cfg.hooks.events, ensure_ascii=False),
        "argv = %s" % json.dumps(cfg.hooks.argv, ensure_ascii=False),
        "",
        "[notifications]",
        "# macOS 通知を種別ごとに止められます (既定は全部 true)。",
        "status = %s" % ("true" if cfg.notifications.status else "false"),
        "reset = %s" % ("true" if cfg.notifications.reset else "false"),
        "burst = %s" % ("true" if cfg.notifications.burst else "false"),
        "credit = %s" % ("true" if cfg.notifications.credit else "false"),
        "relogin = %s" % ("true" if cfg.notifications.relogin else "false"),
        "leftover = %s" % ("true" if cfg.notifications.leftover else "false"),
        "# 長い窓でリセットまで 24 時間を切り、この % ポイント以上余る見込みのとき通知",
        "leftover_min_percent = %r" % cfg.notifications.leftover_min_percent,
        "",
        "[routing]",
        "# 残量に応じた AI ワーカー振り分け判定 (`quota-canvas routing line|check`)。",
        "# true にしない限り何も出しません (既定オフ)。status.json への全窓 (windows) の",
        "# 書き出しはこの設定に関係なく行われます。",
        "enabled = %s" % ("true" if cfg.routing.enabled else "false"),
        "# floor の適用中に残りがこの % 未満なら stop",
        "floor_percent = %r" % cfg.routing.floor_percent,
        "# 上限到達でもクレジット残高があれば使い続ける provider（有料。既定は空 = 使わない）",
        "use_credits = %s" % json.dumps(cfg.routing.use_credits, ensure_ascii=False),
        "# 24 時間以上または長さ不明の窓でリセットまでこの時間以上なら floor を適用",
        "# 0 なら全窓で常に適用。リセット時刻不明も適用",
        "floor_hours = %r" % cfg.routing.floor_hours,
        "# fetched_at がこの分数より古い窓を含むワーカーは stale (判定できない扱い)",
        "stale_minutes = %d" % cfg.routing.stale_minutes,
        "# 24 時間以上の窓で over を go とするリセット直前の猶予 (分)",
        "long_over_margin_minutes = %r" % cfg.routing.long_over_margin_minutes,
        "# 24 時間未満の窓の over 猶予と floor を外す終盤の長さ (分)。未指定なら窓長の 10%",
        ("short_over_margin_minutes = %r" % cfg.routing.short_over_margin_minutes
         if cfg.routing.short_over_margin_minutes is not None else "# short_over_margin_minutes = 30"),
    ]
    if cfg.routing.workers:
        lines += [
            "",
            "# ワーカー名 → 判定に使う窓 id の配列。順番が routing line の表示順。",
            '# 末尾に "*" を付けると前方一致 (例 "grok:*")。内訳窓 (part_of 付き) は',
            "# どの指定でも判定に入らない。未指定なら取得できている provider ごとに",
            "# その provider 名で独立窓 (part_of なし) すべて。",
            "[routing.workers]",
        ]
        for name, ids in cfg.routing.workers.items():
            lines.append("%s = %s" % (json.dumps(name, ensure_ascii=False), json.dumps(ids, ensure_ascii=False)))
    else:
        lines += [
            "",
            "# ワーカーごとに使う窓を決めるなら例のように書く (未指定なら provider 名で自動):",
            '# [routing.workers]',
            '# glm = ["glm:5h", "glm:weekly"]',
            '# argon = ["gemini:argon"]',
        ]
    if cfg.routing.prefer:
        lines += ["", "[routing.prefer]"]
        for name, models in cfg.routing.prefer.items():
            lines.append("%s = %s" % (json.dumps(name), json.dumps(models)))
    for name, model in cfg.routing.models.items():
        lines += ["", "[routing.models.%s]" % json.dumps(name),
                  "workers = %s" % json.dumps(model.workers, ensure_ascii=False),
                  "roles = %s" % json.dumps(model.roles, ensure_ascii=False),
                  "edit = %s" % ("true" if model.edit else "false")]
        if not model.enabled:
            lines.append("enabled = false")
        if model.invoke:
            lines.append("invoke = %s" % json.dumps(model.invoke, ensure_ascii=False))
        if model.note:
            lines.append("note = %s" % json.dumps(model.note, ensure_ascii=False))
    for name in PROVIDERS:
        color = cfg.providers.colors.get(name)
        lines += [
            "",
            "[providers.%s]" % name,
            "enabled = %s" % ("true" if getattr(cfg.providers, name) else "false"),
        ]
        if name == kimi_code.ID:
            lines.append('region = "%s"' % cfg.providers.kimicode_region)
        elif name == "claude":
            lines += [
                "# OAuth トークンが期限切れのときの更新方法:",
                '#   "cli" = Claude Code CLI の /status を開いて更新させる（モデルは呼ばない）',
                '#   "exec" = `claude -p` を軽く 1 回実行する（利用枠をわずかに使う）',
                '#   "off" = 自動更新しない（401/403 は「claude を一度起動してください」のエラーに）',
                'token_refresh = "%s"' % cfg.providers.claude_token_refresh,
            ]
        elif name == "codex":
            lines += [
                "# OAuth トークンが期限切れのときの更新方法:",
                '#   "cli" = Codex app-server のアカウント読み取りで更新させる（モデルは呼ばない）',
                '#   "exec" = `codex exec` を最小のプロンプトで 1 回実行する（利用枠をわずかに使う）',
                '#   "off" = 自動更新しない（401/403 は従来どおり HTTP エラーのまま）',
                'token_refresh = "%s"' % cfg.providers.codex_token_refresh,
            ]
        elif name == "grok":
            lines += [
                "# ログイン トークンが期限切れのときの更新方法:",
                '#   "cli" = `grok models`（モデルを呼ばない）を 1 回実行して Grok CLI 自身に'
                "更新させる（30 分に 1 回まで）",
                '#   "off" = 自動更新しない（期限切れは従来どおりのエラー、401 は HTTP エラーのまま）',
                'token_refresh = "%s"' % cfg.providers.grok_token_refresh,
            ]
        elif name == "gemini":
            lines += [
                "# 利用枠の取得は Antigravity CLI の `agy -p \"/usage\"`（モデルを呼ばない）で、",
                "# トークンの更新は agy 自身が行います。",
                '# "off" の適用時は実行中の取得用子プロセスの停止を試みます。',
                '# 過去の設定ファイルとの互換で "cli" / "off" を受け付けます。',
                'token_refresh = "%s"' % cfg.providers.gemini_token_refresh,
            ]
        lines += [
            "# このサービスで表示する窓 key（detect --json の windows[].key）。空 [] なら全部",
            "windows = %s" % json.dumps(cfg.providers.windows.get(name) or [], ensure_ascii=False),
        ]
        if color:
            lines += [
                "# このサービスのテーマ色（バーとドットの色）",
                'color = "%s"' % color,
            ]
        else:
            lines += ["# テーマ色を既定から変えるなら例のように書く: color = \"#D97757\""]
        for account_name, account in _account_entries(cfg, name).items():
            lines += [
                "",
                f"[providers.{name}.accounts.{_toml_key(account_name)}]",
                "enabled = " + ("true" if account["enabled"] else "false"),
                "windows = " + json.dumps(account["windows"], ensure_ascii=False),
            ]
    for entry in cfg.providers.local.values():
        lines += [
            "",
            "# ローカル LLM サーバー (OpenAI 互換) の並列枠。/metrics を読んで",
            '# "local:%s" の窓 id で routing.workers に結べる。' % entry.name,
            "[providers.local.%s]" % _toml_key(entry.name),
            "enabled = %s" % ("true" if entry.enabled else "false"),
        ]
        if entry.label:
            lines.append('label = %s' % json.dumps(entry.label, ensure_ascii=False))
        lines += [
            'base_url = %s' % json.dumps(entry.base_url),
            '# engine = "tensorfold" | "vllm" | "sglang" | "llamacpp" | "custom"',
            'engine = "%s"' % entry.engine,
            "# 並列数の上限 (サーバーは /metrics で返さないので設定で持つ)",
            "capacity = %d" % entry.capacity,
        ]
        if entry.color:
            lines.append('color = "%s"' % entry.color)
        if entry.metrics_path != "/metrics":
            lines.append('metrics_path = %s' % json.dumps(entry.metrics_path))
        if entry.running_metric or entry.waiting_metric:
            lines.append("# 指標名の既定を上書きする (custom エンジンでは必須)")
            if entry.running_metric:
                lines.append('running_metric = %s' % json.dumps(entry.running_metric))
            if entry.waiting_metric:
                lines.append('waiting_metric = %s' % json.dumps(entry.waiting_metric))
        if entry.api_key_env:
            lines.append("# API キー: キーチェーン local:%s → この環境変数 (無ければヘッダーを送らない)"
                         % entry.name)
            lines.append('api_key_env = "%s"' % entry.api_key_env)
        if entry.timeout != 3.0:
            lines.append("timeout = %r" % entry.timeout)
    return "\n".join(lines) + "\n"


# ----------------------------------------------------- dict ⇄ Config / 保存

JSON_SOURCE = "config --set-json"  # JSON 検証エラーのメッセージに使うラベル


def config_to_dict(cfg: Config) -> Dict[str, Any]:
    """実際に使う設定を、TOML と同じ形の dict にする (config --json 用)。

    night と pacing.sleep は未設定なら absent。
    """
    display: Dict[str, Any] = {
        "paused": cfg.display.paused,
        "sleep_with_mac": cfg.display.sleep_with_mac,
        "gauge": cfg.display.gauge,
        "percent_colors": cfg.display.percent_colors,
        "separator": cfg.display.separator,
        "language": cfg.display.language,
        "week_start": cfg.display.week_start,
        "windows": list(cfg.display.windows),
        "brightness": cfg.display.brightness,
    }
    if cfg.display.night is not None:
        display["night"] = {
            "start": _format_time(cfg.display.night.start),
            "end": _format_time(cfg.display.night.end),
            "brightness": cfg.display.night.brightness,
        }
    pacing: Dict[str, Any] = {"early_tolerance": cfg.pacing.early_tolerance,
                              "end_tolerance": cfg.pacing.end_tolerance}
    if cfg.pacing.sleep is not None:
        pacing["sleep"] = {  # 未設定なら absent (night と同じ流儀)
            "start": _format_time(cfg.pacing.sleep.start),
            "end": _format_time(cfg.pacing.sleep.end),
            "skip": list(cfg.pacing.sleep.skip),
            "advice": cfg.pacing.sleep.advice,
        }
    return {
        "display": display,
        "layout": {
            "panels": [
                {"main": p.main,
                 "subs": None if p.subs is None else list(p.subs),
                 "size": p.size,
                 # 自動 (None) はキーごと省略 (subs の null と違い、旧 UI の
                 # 往復で増えないようにする)
                 **({} if p.second_bar is None
                    else {"second_bar": p.second_bar}),
                 **({} if p.second_window is None
                    else {"second_window": p.second_window})}
                for p in cfg.layout.panels
            ],
        },
        "desktop": {
            "columns": cfg.desktop.columns,
            "panels": [
                {"main": p.main, "subs": None if p.subs is None else list(p.subs),
                 "size": p.size,
                 **({} if p.second_bar is None else {"second_bar": p.second_bar}),
                 **({} if p.second_window is None else {"second_window": p.second_window})}
                for p in cfg.desktop.panels
            ],
        },
        "poll": {"interval": cfg.poll.interval, "redraw": cfg.poll.redraw},
        "history": {"retention_days": cfg.history.retention_days},

        "service_status": {"enabled": cfg.service_status.enabled},
        "pacing": pacing,
        "hooks": {
            "enabled": cfg.hooks.enabled,
            "events": list(cfg.hooks.events),
            "argv": list(cfg.hooks.argv),
        },
        "notifications": cfg.notifications.planner_settings(),
        "providers": {
            name: _provider_entry(cfg, name) for name in PROVIDERS
        } | ({"local": _local_entries(cfg)} if cfg.providers.local else {}),
        "routing": {
            "enabled": cfg.routing.enabled,
            "floor_percent": cfg.routing.floor_percent,
            "floor_hours": cfg.routing.floor_hours,
            "stale_minutes": cfg.routing.stale_minutes,
            "short_over_margin_minutes": cfg.routing.short_over_margin_minutes,
            "long_over_margin_minutes": cfg.routing.long_over_margin_minutes,
            "use_credits": list(cfg.routing.use_credits),
            # JSON のオブジェクトはキー順を保てない (アプリの JSONSerialization が
            # 並べ替える) ため、line の表示順は worker_order でも運ぶ
            "workers": {name: list(ids) for name, ids in cfg.routing.workers.items()},
            "worker_order": list(cfg.routing.workers),
            **({"prefer": {name: list(models) for name, models in cfg.routing.prefer.items()}}
               if cfg.routing.prefer else {}),
            **({"models": {name: {"workers": list(model.workers), "roles": list(model.roles),
                              "invoke": model.invoke, "edit": model.edit, "note": model.note,
                              "enabled": model.enabled}
                       for name, model in cfg.routing.models.items()},
                "model_order": list(cfg.routing.models)} if cfg.routing.models else {}),
        },
    }


def _provider_entry(cfg: Config, name: str) -> Dict[str, Any]:
    """providers.<p> 1 件ぶんの dict。token_refresh は claude / codex / grok /
    gemini、color は未指定なら absent。"""
    entry: Dict[str, Any] = {
        "enabled": getattr(cfg.providers, name),
        "windows": list(cfg.providers.windows.get(name) or []),
    }
    if name in TOKEN_REFRESH_PROVIDERS:
        entry["token_refresh"] = getattr(cfg.providers, name + "_token_refresh")
    if name == kimi_code.ID:
        entry["region"] = cfg.providers.kimicode_region
    color = cfg.providers.colors.get(name)
    if color:
        entry["color"] = color
    accounts = _account_entries(cfg, name)
    if accounts:
        entry["accounts"] = accounts
    return entry


def _account_entries(cfg: Config, provider: str) -> Dict[str, Any]:
    return {
        entry.name: {"enabled": entry.enabled,
                     "windows": list(cfg.providers.windows.get(entry.id) or ())}
        for entry in cfg.providers.accounts.values() if entry.provider == provider
    }


def _local_entries(cfg: Config) -> Dict[str, Any]:
    """providers.local 1 件ぶんの dict (config_to_dict 用。TOML と同じ形)。"""
    out: Dict[str, Any] = {}
    for name, e in cfg.providers.local.items():
        entry: Dict[str, Any] = {
            "enabled": e.enabled,
            "base_url": e.base_url,
            "engine": e.engine,
            "capacity": e.capacity,
            "metrics_path": e.metrics_path,
            "timeout": e.timeout,
        }
        if e.label:
            entry["label"] = e.label
        if e.color:
            entry["color"] = e.color
        for key in ("running_metric", "waiting_metric", "api_key_env"):
            value = getattr(e, key)
            if value:
                entry[key] = value
        out[name] = entry
    return out


def config_from_dict(data: Any, source: str = JSON_SOURCE) -> Config:
    """app から送られた設定 JSON (TOML と同じ形) を検証して Config にする。

    不正なら ConfigError（メッセージはそのまま app に返せる）。未知のキーは
    TOML と同じく警告して無視する。
    """
    if not isinstance(data, dict):
        raise ConfigError(t("config.not_object", source=source, value=data))
    return _build(data, Path(source))


def _sync_config_directory(directory: Path) -> None:
    """Persist config renames when directory fsync is supported."""
    try:
        fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError as exc:
        log.warning("Config directory sync unavailable (errno=%s)", exc.errno)


def _backup_config(target: Path, original: bytes) -> Path:
    """Keep the five newest timestamped backups, leaving other files untouched."""
    prefix = target.name + ".bak-"
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    existing = re.compile(re.escape(prefix + stamp) + r"(?:-(\d+))?\Z")
    sequences = [int(match.group(1) or 0) for path in target.parent.iterdir()
                 if (match := existing.fullmatch(path.name))]
    sequence = max(sequences) + 1 if sequences else 0
    while True:
        suffix = f"-{sequence}" if sequence else ""
        backup = target.with_name(prefix + stamp + suffix)
        try:
            fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, private_mode(target))
            os.close(fd)
            break
        except FileExistsError:
            sequence += 1
    try:
        atomic_write(backup, lambda handle: handle.write(original), mode=private_mode(target))
    except BaseException:
        backup.unlink(missing_ok=True)
        raise
    pattern = re.compile(re.escape(prefix) + r"(\d{8}-\d{6})(?:-(\d+))?\Z")
    backups = []
    for path in target.parent.iterdir():
        match = pattern.fullmatch(path.name)
        if match and path.is_file() and not path.is_symlink():
            backups.append((match.group(1), int(match.group(2) or 0), path))
    for _, _, path in sorted(backups, reverse=True)[5:]:
        path.unlink()
    _sync_config_directory(target.parent)
    return backup


# [providers.grok] 節にある既定の token_refresh の行
_GROK_DEFAULT_REFRESH = re.compile(
    r'^(\[providers\.grok\]\n(?:(?!\[).*\n)*?)(token_refresh = "cli")$', re.MULTILINE)


def _toml_to_save(cfg: Config, file_declares: bool) -> str:
    """保存する TOML。`grok usage --json` は token_refresh を書いた利用者だけに許すので、
    元のファイルに無い既定の "cli" はコメントにする (画面から届く JSON は省略した値も含む)。
    """
    text = format_toml(cfg)
    providers = cfg.providers
    if providers.grok_token_refresh != "cli" or (
            file_declares and providers.grok_token_refresh_explicit):
        return text
    return _GROK_DEFAULT_REFRESH.sub(r"\1# \2", text, count=1)


def _save_config_unlocked(cfg: Config, path: Optional[PathLike] = None, *, accept_loss: Union[bool, str] = False, removed: Optional[List[str]] = None) -> Path:
    """format_toml の内容を設定ファイルに原子的に書き込む（一時ファイル → rename）。

    書き込んだパスを返す。
    """
    target = Path(path).expanduser() if path is not None else DEFAULT_PATH
    try:
        original = target.read_bytes()
    except FileNotFoundError:
        original = None
    file_declares = False
    if original is not None:
        try:
            text = original.decode("utf-8")
            data = tomllib.loads(text)
        except UnicodeDecodeError:
            raise ConfigError(t("config.not_utf8", path=target), path=target) from None
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(t("config.syntax_error", path=target,
                                detail=_syntax_location(exc, text)), path=target) from None
        baseline = _build(data, target)
        file_declares = baseline.providers.grok_token_refresh_explicit
        lost = detect_config_loss(text, _toml_to_save(baseline, file_declares))
        lost["unknown_keys"] = [key for key in lost["unknown_keys"]
                                if not any(key == item or key.startswith(item + ".") or
                                           key.startswith(item + "[") for item in (removed or []))]
        if lost["unknown_keys"] or lost["comment_lines"]:
            source_hash = hashlib.sha256(original).hexdigest()
            if accept_loss is not True and accept_loss != source_hash:
                raise ConfigLossError(lost, source_hash)
            backup = _backup_config(target, original)
            cfg._backup_path = backup
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=target.parent,
                                         prefix="." + target.name + ".", suffix=".tmp",
                                         delete=False) as file:
            tmp = Path(file.name)
            file.write(_toml_to_save(cfg, file_declares))
            file.flush()
            os.fsync(file.fileno())
        load_config(tmp)  # 書式・値の両方を読み戻してから元ファイルを置換する
        os.replace(tmp, target)
        _sync_config_directory(target.parent)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
    return target


def save_config(cfg: Config, path: Optional[PathLike] = None, *, accept_loss: Union[bool, str] = False) -> Path:
    """Serialize complete replacements with other cooperating config writers."""
    target = Path(path).expanduser() if path is not None else DEFAULT_PATH
    with config_lock(target):
        return _save_config_unlocked(cfg, target, accept_loss=accept_loss)


def merge_config_changes(original: dict, edited: dict, latest: dict) -> dict:
    """Apply only edits, recursively for objects; lists remain a single value."""
    if not all(isinstance(item, dict) for item in (original, edited, latest)):
        raise ConfigError("original, edited, latest must be JSON objects")
    result = latest.copy()
    missing = object()
    for key, new in edited.items():
        old = original.get(key, missing)
        if old is not missing and old == new and type(old) is type(new):
            continue
        if isinstance(new, dict) and (old is missing or isinstance(old, dict)):
            current = result.get(key)
            result[key] = merge_config_changes(old if old is not missing else {}, new,
                                               current if isinstance(current, dict) else {})
        else:
            result[key] = new
    for key in original:
        if key not in edited:
            result.pop(key, None)
    return result


def apply_config_changes(original: dict, edited: dict, path: Optional[PathLike] = None, *, accept_loss: Union[bool, str] = False) -> Config:
    target = Path(path).expanduser() if path is not None else DEFAULT_PATH
    with config_lock(target):
        latest = config_to_dict(load_config(target))
        merged = merge_config_changes(original, edited, latest)
        cfg = config_from_dict(merged)
        _save_config_unlocked(cfg, target, accept_loss=accept_loss, removed=removed_paths(original, edited))
        return cfg
