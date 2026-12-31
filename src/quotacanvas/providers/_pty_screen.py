"""PTY に描かれた画面を再現する小さな端末 (claude の /status 操作用)。

対応している制御だけを解釈し、それ以外 (未対応・不明な制御) を見つけたら
`unknown` に理由を残す。呼び出し側は unknown があれば画面を信用しない
(Enter を送らない。fail-closed)。理由には制御の種類と数字の引数だけを入れ、
画面の文字 (アカウント名など) は入れない。

- 対応: 印字 (自動折り返し・行末の保留つき)、CR / LF / BS / TAB、カーソル移動、
  消去 (ED / EL / ECH)、挿入・削除 (ICH / DCH / IL / DL)、スクロール (SU / SD /
  IND / RI / スクロール範囲 DECSTBM)、保存・復元、代替画面 (47 / 1047 / 1049)、
  自動折り返しの切り替え (?7)、RIS。色や見た目だけの制御 (SGR・カーソル形状) と、
  表示を変えない問い合わせ・入力モードは読み捨てる。OSC は番号で選び、表示の桁を
  変えないと分かっているもの (タイトル・作業ディレクトリ・リンク・通知・色・
  クリップボード・シェル統合の印) だけ読み捨てる。Program Status Protocol の
  対応問い合わせ (本文が正確に 7501;?) も無応答のまま読み捨てる。それ以外の OSC は不明。
  カーソル位置の問い合わせ (CSI 6n) には今の位置を答える (feed の戻り値)。
- 読みかけ: 制御列や UTF-8 の 1 文字が途中で止まっているあいだと、同期出力
  (CSI ?2026h から CSI ?2026l まで。アプリが描き終えるまで表示を止めてほしい
  区間) のあいだは pending が真。呼び出し側はそのあいだ画面を信用しない (続きで
  表示が変わりうる)。同期出力が閉じないまま出力が止まったら、確定しないまま。
- 文字幅: East Asian Width の W / F は 2 桁、それ以外は 1 桁。アプリによって幅の
  数え方が変わりうる文字 (結合文字・ゼロ幅・書式文字・私用領域・未割り当て・
  置換文字・行/段落区切り、前の文字と合わさって幅が変わりうる絵文字の肌色修飾・
  国旗の地域指示記号・ハングルの中声/終声字母・スペーシング結合文字、ZWJ の
  直後の文字) はその桁を「不確か」にし、同じ行のその後の桁位置も、
  絶対位置へ移るまで最大 slack 桁ずれうるとして扱う。ずれうる状態でカーソル位置
  から消す・挿入削除したら行ごと不確か、行末に届いたら (折り返す位置がずれて以後の
  行もずれうるので) 画面全体を不確か (doubt) にする。doubt は画面全体の消去・RIS・
  代替画面の新規表示で消える。lines() は、不確かな桁を含む行と、doubt の画面の
  全行を certain=False にする。
"""

from __future__ import annotations

import codecs
import unicodedata
from typing import List, Optional, Tuple

ESC = "\x1b"

_Cell = Tuple[str, int, bool]       # (文字, 幅 (0 = 全角の右半分), 不確か)
_BLANK: _Cell = (" ", 1, False)
_BROKEN: _Cell = (" ", 1, True)     # 全角文字が半分だけ消えた跡など

_UNCERTAIN_CATEGORIES = frozenset(("Mn", "Me", "Mc", "Cf", "Cn", "Co", "Cs", "Zl", "Zp"))
# 前の文字と合わさって 1 つの絵 (幅) になりうる範囲 (分類だけでは拾えないもの)
_COMBINING_RANGES = (
    (0x1F3FB, 0x1F3FF),   # 絵文字の肌色修飾 (👍🏽 は 2 桁にも 4 桁にもなる)
    (0x1F1E6, 0x1F1FF),   # 地域指示記号 (2 つで国旗 1 つ)
    (0x1160, 0x11FF),     # ハングルの中声・終声字母 (初声と合わさる)
    (0xD7B0, 0xD7FF),
)
_ZWJ = "\u200d"           # この直後の文字は前と合わさって幅 0 になりうる
_MAX_PARAMS = 64                    # CSI の引数部の長さの上限 (超えたら不明)
_MAX_STRING = 65536                 # OSC / DCS の長さの上限 (超えたら不明)

# 表示を変えないプライベートモード (?h / ?l とも読み捨てる)
_INERT_PRIVATE_MODES = frozenset((
    1, 5, 9, 12, 25, 1000, 1001, 1002, 1003, 1004, 1005, 1006, 1007, 1015, 1016,
    1034, 1035, 1036, 1039, 1042, 2004, 2031,
))
_SYNC_OUTPUT_MODE = 2026  # 同期出力 (?h から ?l までは描きかけ)
# 既定値へ戻すだけなら表示を変えないモード (?l だけ読み捨てる。?h は不明)
_DEFAULT_OFF_PRIVATE_MODES = frozenset((6, 69, 2027))
_ALT_SCREEN_MODES = frozenset((47, 1047, 1049))
# 表示を変えない CSI (接頭辞, 中間文字, 終端) の組
_INERT_CSI = frozenset((
    ("", "", "c"), ("", " ", "q"), ("", "$", "p"), ("?", "$", "p"),
    ("?", "", "n"), ("?", "", "u"), ("?", "", "s"), ("?", "", "m"),
    (">", "", "c"), (">", "", "q"), (">", "", "m"), (">", "", "n"), (">", "", "u"),
    (">", "", "p"), (">", "", "t"), (">", "", "T"), (">", "", "s"),
    ("<", "", "u"), ("=", "", "u"), ("=", "", "c"),
))
_INERT_WINDOW_OPS = frozenset((14, 16, 18, 19, 20, 21, 22, 23))
# 表示の桁を変えない OSC の番号: タイトル (0-2)・色 (4, 10-19, 104, 110-119)・
# 作業ディレクトリ (7)・リンク (8)・通知/進捗 (9, 777)・ポインタ形状 (22)・
# クリップボード (52)・シェル統合の印 (133, 633)。画像を描く 1337 などは含めない。
_INERT_OSC = frozenset((0, 1, 2, 4, 7, 8, 9, 22, 52, 104, 133, 633, 777)
                       + tuple(range(10, 20)) + tuple(range(110, 120)))


def char_width(ch: str) -> Tuple[int, bool]:
    """(桁数, 幅が不確かか)。"""
    code = ord(ch)
    if (ch == "�" or unicodedata.category(ch) in _UNCERTAIN_CATEGORIES
            or any(low <= code <= high for low, high in _COMBINING_RANGES)):
        return 1, True
    return (2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1), False


class _Buffer:
    """主画面か代替画面の 1 枚。doubt は画面全体を信用できない理由 (無ければ None)。"""

    def __init__(self, rows: int, cols: int) -> None:
        self.cells: List[List[_Cell]] = [[_BLANK] * cols for _ in range(rows)]
        self.doubt: Optional[str] = None


class Screen:
    """rows x cols の画面。feed で PTY の出力を流し込む。"""

    def __init__(self, rows: int, cols: int) -> None:
        self.rows, self.cols = rows, cols
        self.unknown: Optional[str] = None
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self._main = _Buffer(rows, cols)
        self._alt = _Buffer(rows, cols)
        self._buf = self._main
        self._state = "ground"
        self._seq = ""                # 制御列の途中 (中間文字・引数・文字列)
        self._string_kind = ""
        self._replies: List[str] = []
        self._after_zwj = False       # 直前に印字したのが ZWJ
        self._synchronized = False    # 同期出力 (?2026h) の途中
        self._reset_cursor()

    # ------------------------------------------------------------ 公開

    def feed(self, data: bytes) -> bytes:
        """出力を流し込む。端末として返すべき応答 (カーソル位置など) を返す。"""
        for ch in self._decoder.decode(data):
            self._step(ch)
        replies, self._replies = self._replies, []
        return "".join(replies).encode("ascii")

    def lines(self) -> List[Tuple[str, bool]]:
        """いまの画面の行ごとの (文字列 (右端の空白を除く), 桁位置が確かか)。"""
        doubt = self._buf.doubt is not None
        return [("".join(cell[0] for cell in row).rstrip(),
                 not doubt and not any(cell[2] for cell in row))
                for row in self._buf.cells]

    @property
    def cursor(self) -> Tuple[int, int]:
        return self.y, self.x

    @property
    def pending(self) -> bool:
        """制御列か UTF-8 の 1 文字を読みかけているか、同期出力の途中 (続きで表示が
        変わりうる)。"""
        return (self._synchronized or self._state != "ground"
                or bool(self._decoder.getstate()[0]))

    # ------------------------------------------------------------ 内部: 状態

    def _rows(self) -> List[List[_Cell]]:
        return self._buf.cells

    def _reset_cursor(self) -> None:
        self.y = self.x = 0
        self.top, self.bottom = 0, self.rows - 1
        self.autowrap = True
        self.wrap_pending = False
        self.slack = 0   # 不確かな幅の文字のあと、x が実際とずれうる最大の桁数 (絶対位置で 0)
        self._saved = (0, 0, False, 0)

    def _unknown(self, what: str) -> None:
        if self.unknown is None:
            self.unknown = what

    def _move(self, y: Optional[int] = None, x: Optional[int] = None,
              absolute: bool = False) -> None:
        """カーソルを動かす (画面内に収める)。absolute なら桁のずれも無くなる。"""
        if y is not None:
            self.y = min(max(y, 0), self.rows - 1)
        if x is not None:
            self.x = min(max(x, 0), self.cols - 1)
        if absolute:
            self.slack = 0
        self.wrap_pending = False

    def _save(self) -> None:
        self._saved = (self.y, self.x, self.wrap_pending, self.slack)

    def _restore(self) -> None:
        self.y, self.x, self.wrap_pending, self.slack = self._saved

    # ------------------------------------------------------------ 内部: 解析

    def _step(self, ch: str) -> None:
        code = ord(ch)
        state = self._state
        if state == "ground":
            if ch == ESC:
                self._state, self._seq = "esc", ""
            elif code < 0x20 or code == 0x7f:
                self._control(ch)
            elif 0x80 <= code <= 0x9f:
                self._unknown("C1 制御 U+%04X" % code)
            else:
                self._print(ch)
        elif state == "esc":
            if 0x20 <= code <= 0x2f:
                self._seq += ch
            elif 0x30 <= code <= 0x7e:
                self._state = "ground"
                self._esc(self._seq, ch)
            else:
                self._abort(ch)
        elif state == "csi":
            if 0x20 <= code <= 0x3f:
                self._seq += ch
                if len(self._seq) > _MAX_PARAMS:
                    self._unknown("長すぎる CSI")
                    self._state = "ground"
            elif 0x40 <= code <= 0x7e:
                self._state = "ground"
                self._csi(self._seq, ch)
            else:
                self._abort(ch)
        else:  # "string" / "string_esc" (OSC / DCS / APC / PM / SOS)
            self._string_step(ch)

    def _abort(self, ch: str) -> None:
        """制御列の途中に別の制御文字が来た。端末ごとに扱いが違うので不明にする。"""
        self._unknown("途中で切れた制御列")
        self._state = "ground"
        if ch == ESC:
            self._state, self._seq = "esc", ""

    def _string_step(self, ch: str) -> None:
        if self._state == "string_esc":
            if ch == "\\":
                self._state = "ground"
                self._string_done()
            else:
                self._abort(ch)
            return
        if ch == ESC:
            self._state = "string_esc"
        elif ch == "\x07" and self._string_kind == "OSC":
            self._state = "ground"
            self._string_done()
        elif ord(ch) < 0x20 or 0x80 <= ord(ch) <= 0x9f:
            self._unknown("%s の途中の制御文字" % self._string_kind)
            self._state = "ground"
        else:
            self._seq += ch
            if len(self._seq) > _MAX_STRING:
                self._unknown("長すぎる %s" % self._string_kind)
                self._state = "ground"

    def _string_done(self) -> None:
        kind, body = self._string_kind, self._seq
        if kind == "OSC":
            if body == "7501;?":
                return  # Program Status Protocol の対応問い合わせ (表示を変えず、応答しない)
            number = body.split(";", 1)[0]
            if not (number.isascii() and number.isdigit() and len(number) <= 5):
                number = "?"  # 番号の無い OSC (理由に本文は入れない)
            elif int(number) in _INERT_OSC:
                return  # タイトル・リンク・色など。表示の桁は変わらない
            self._unknown("OSC %s" % number)
            return
        if kind == "DCS" and body[:2] in ("+q", "$q"):
            return  # 端末情報の問い合わせ (答えない)
        self._unknown(kind)  # 画像 (sixel / kitty) などは表示を変えうる

    # ------------------------------------------------------------ 内部: 制御文字

    def _control(self, ch: str) -> None:
        if ch == "\r":
            self._move(x=0, absolute=True)
        elif ch in "\n\x0b\x0c":
            self._linefeed()
        elif ch == "\b":
            self._move(x=self.x - 1)
        elif ch == "\t":
            if self.slack:
                self.slack += 7   # 次のタブ位置も最大 7 桁ずれうる
            self._move(x=(self.x // 8 + 1) * 8)
        elif ch == "\x0e":
            self._unknown("SO (文字集合の切り替え)")
        # BEL / NUL / DEL / SI などは表示を変えない

    def _linefeed(self) -> None:
        self.wrap_pending = False
        if self.y == self.bottom:
            self._scroll_up(1)
        elif self.y < self.rows - 1:
            self.y += 1

    def _reverse_index(self) -> None:
        self.wrap_pending = False
        if self.y == self.top:
            self._scroll_down(1)
        elif self.y > 0:
            self.y -= 1

    def _scroll_up(self, n: int, top: Optional[int] = None) -> None:
        rows, top = self._rows(), self.top if top is None else top
        n = min(n, self.bottom - top + 1)
        region = rows[top + n:self.bottom + 1]
        rows[top:self.bottom + 1] = region + [[_BLANK] * self.cols for _ in range(n)]

    def _scroll_down(self, n: int, top: Optional[int] = None) -> None:
        rows, top = self._rows(), self.top if top is None else top
        n = min(n, self.bottom - top + 1)
        region = rows[top:self.bottom + 1 - n]
        rows[top:self.bottom + 1] = [[_BLANK] * self.cols for _ in range(n)] + region

    # ------------------------------------------------------------ 内部: 印字

    def _print(self, ch: str) -> None:
        width, uncertain = char_width(ch)
        if uncertain:
            self.slack += 1   # 実際の幅は 0〜2 桁。こちらは 1 桁と数える
        elif self._after_zwj:
            uncertain = True  # ZWJ で前の絵と合わさると幅 0 になりうる
            self.slack += width
        self._after_zwj = ch == _ZWJ
        if self.slack and self.x + width + self.slack >= self.cols:
            # 書き手の数えた位置では行末で折り返しているかもしれない。以後の行も信用しない
            self._buf.doubt = self._buf.doubt or "幅の不確かな文字のあとの行末"
        if self.wrap_pending:
            self.x = 0
            self._linefeed()
        if width == 2 and self.x == self.cols - 1:
            if not self.autowrap:
                self._set_row_uncertain(self.y)
                return
            self.x = 0
            self._linefeed()
        uncertain = uncertain or self.slack > 0
        row = self._rows()[self.y]
        row[self.x] = (ch, width, uncertain)
        if width == 2:
            row[self.x + 1] = ("", 0, uncertain)
        self._fix(row, self.x, self.x + width)
        if self.x + width >= self.cols:
            self.x = self.cols - 1
            self.wrap_pending = self.autowrap
        else:
            self.x += width

    def _set_row_uncertain(self, y: int) -> None:
        rows = self._rows()
        rows[y] = [(c, w, True) for c, w, _u in rows[y]]

    def _clear_all(self) -> None:
        """画面全体を消す (前の表示が残らないので doubt も消える)。"""
        self._buf.cells = [[_BLANK] * self.cols for _ in range(self.rows)]
        self._buf.doubt = None

    def _fix(self, row: List[_Cell], start: int, end: int) -> None:
        """start..end の前後で、片側だけ残った全角文字を「壊れた空白」にする。"""
        for i in range(max(0, start - 1), min(self.cols, end + 1)):
            _ch, width, _u = row[i]
            if width == 2 and (i + 1 >= self.cols or row[i + 1][1] != 0):
                row[i] = _BROKEN
            elif width == 0 and (i == 0 or row[i - 1][1] != 2):
                row[i] = _BROKEN

    def _erase(self, y: int, start: int, end: int, *, from_cursor: bool = True) -> None:
        """y 行の start..end を消す。from_cursor なら範囲がカーソル位置で決まる
        (桁がずれうるときは消した範囲もずれうるので、その行を不確かにする)。"""
        row = self._rows()[y]
        start, end = max(0, start), min(self.cols, end)
        if start < end:
            row[start:end] = [_BLANK] * (end - start)
            self._fix(row, start, end)
        if from_cursor and self.slack:
            self._set_row_uncertain(y)

    # ------------------------------------------------------------ 内部: ESC

    def _esc(self, inter: str, final: str) -> None:
        if not inter:
            if final == "[":
                self._state, self._seq = "csi", ""
            elif final in "]P_^X":
                self._state, self._seq = "string", ""
                self._string_kind = {"]": "OSC", "P": "DCS", "_": "APC",
                                     "^": "PM", "X": "SOS"}[final]
            elif final == "7":
                self._save()
            elif final == "8":
                self._restore()
            elif final == "D":
                self._linefeed()
            elif final == "E":
                self._move(x=0, absolute=True)
                self._linefeed()
            elif final == "M":
                self._reverse_index()
            elif final == "c":
                self._main = _Buffer(self.rows, self.cols)
                self._alt = _Buffer(self.rows, self.cols)
                self._buf = self._main
                self._synchronized = False  # RIS はモードも既定 (同期出力なし) に戻す
                self._reset_cursor()
            elif final not in "=>\\":
                self._unknown("ESC %s" % final)
            return
        if inter in ("(", ")", "*", "+") and final == "B":
            return  # 文字集合を ASCII に (既定のまま)
        if (inter, final) in (("%", "G"), (" ", "F")):
            return  # UTF-8 の選択・7 ビット応答
        self._unknown("ESC %s%s" % (inter, final))

    # ------------------------------------------------------------ 内部: CSI

    def _csi(self, seq: str, final: str) -> None:
        prefix = seq[0] if seq[:1] in ("<", "=", ">", "?") else ""
        body = seq[len(prefix):]
        params_text = body.rstrip(" !\"#$%&'()*+,-./")
        inter = body[len(params_text):]
        name = "CSI %s%s%s" % (prefix, inter, final)
        if any(c not in "0123456789;:" for c in params_text):
            self._unknown(name)
            return
        if ":" in params_text:
            if (prefix, inter, final) != ("", "", "m"):
                self._unknown(name)
            return  # SGR の色指定 (38:2:… など)
        params: List[Optional[int]] = []
        for part in params_text.split(";") if params_text else []:
            if len(part) > 9:
                self._unknown(name)
                return
            params.append(int(part) if part else None)
        if (prefix, inter, final) in _INERT_CSI:
            return
        if prefix == "?":
            self._private(params, final, name)
        elif prefix or inter:
            self._unknown(name)
        else:
            self._ansi(params, final, name)

    def _private(self, params: List[Optional[int]], final: str, name: str) -> None:
        if final in "JK":
            self._ansi(params, final, name)  # DECSED / DECSEL (保護属性は使わない)
            return
        if final not in "hl" or not params:
            self._unknown(name)
            return
        on = final == "h"
        for mode in params:
            if mode in _INERT_PRIVATE_MODES or (not on and mode in _DEFAULT_OFF_PRIVATE_MODES):
                continue
            if mode == _SYNC_OUTPUT_MODE:
                self._synchronized = on
            elif mode == 7:
                self.autowrap = on
                self.wrap_pending = self.wrap_pending and on
            elif mode in _ALT_SCREEN_MODES:
                self._switch_screen(on, mode)
            else:
                self._unknown("CSI ?%s%s" % (mode, final))

    def _switch_screen(self, alt: bool, mode: int) -> None:
        if alt == (self._buf is self._alt):
            return
        if alt:
            if mode == 1049:
                self._save()
                self._alt = _Buffer(self.rows, self.cols)
            self._buf = self._alt
            return
        if mode == 1047:
            self._alt = _Buffer(self.rows, self.cols)
        self._buf = self._main
        if mode == 1049:
            self._restore()

    def _ansi(self, params: List[Optional[int]], final: str, name: str) -> None:
        first = params[0] if params else None
        n = max(1, first or 1)
        if final == "m":
            return  # SGR (色・太字など)
        if final in "ABEF":  # 上下 (スクロール範囲の中なら範囲で止まる)
            if final in "AF":
                limit = self.top if self.y >= self.top else 0
                y = max(limit, self.y - n)
            else:
                limit = self.bottom if self.y <= self.bottom else self.rows - 1
                y = min(limit, self.y + n)
            if final in "EF":
                self._move(y=y, x=0, absolute=True)
            else:
                self._move(y=y)
        elif final in "Ca":
            self._move(x=self.x + n)
        elif final == "D":
            self._move(x=self.x - n)
        elif final in "G`":
            self._move(x=n - 1, absolute=True)
        elif final in "Hf":
            col = params[1] if len(params) > 1 else None
            self._move(y=n - 1, x=max(1, col or 1) - 1, absolute=True)
        elif final == "d":
            self._move(y=n - 1)
        elif final == "e":
            self._move(y=self.y + n)
        elif final in "IZ":
            if self.slack:
                self.slack += 7   # タブ位置も最大 7 桁ずれうる
            if final == "I":
                self._move(x=(self.x // 8 + n) * 8)
            else:
                self._move(x=((self.x - 1) // 8 - (n - 1)) * 8)
        elif final in "JK":
            self._erase_display(first or 0, final, name)
        elif final == "X":
            self._erase(self.y, self.x, self.x + n)
            self.wrap_pending = False
        elif final in "@P":
            row = self._rows()[self.y]
            n = min(n, self.cols - self.x)
            if final == "@":
                row[self.x:self.x] = [_BLANK] * n
                del row[self.cols:]
            else:
                del row[self.x:self.x + n]
                row.extend([_BLANK] * n)
            self._fix(row, 0, self.cols)
            if self.slack:
                self._set_row_uncertain(self.y)
            self.wrap_pending = False
        elif final in "LM":
            if self.top <= self.y <= self.bottom:
                if final == "L":
                    self._scroll_down(n, top=self.y)
                else:
                    self._scroll_up(n, top=self.y)
                self._move(x=0, absolute=True)
        elif final in "ST" and len(params) <= 1:
            if final == "S":
                self._scroll_up(n)
            else:
                self._scroll_down(n)
        elif final == "r":
            top = max(1, first or 1) - 1
            second = params[1] if len(params) > 1 else None
            bottom = min(self.rows, second or self.rows) - 1
            if top < bottom:
                self.top, self.bottom = top, bottom
                self._move(y=0, x=0, absolute=True)
        elif final == "n":
            if first == 6:
                self._replies.append("\x1b[%d;%dR" % (self.y + 1, self.x + 1))
            elif first == 5:
                self._replies.append("\x1b[0n")
        elif final in "su" and not params:
            if final == "s":
                self._save()
            else:
                self._restore()
        elif final == "t" and first in _INERT_WINDOW_OPS:
            return  # 画面サイズの問い合わせ・タイトルの退避
        elif final == "l" and all(p in (4, 20, 12) for p in params):
            return  # 挿入モード・改行モードを既定 (off) に戻すだけ
        elif final == "h" and params and all(p == 12 for p in params):
            return  # ローカルエコーの切り替え (表示は変えない)
        else:
            self._unknown(name)

    def _erase_display(self, mode: int, final: str, name: str) -> None:
        self.wrap_pending = False
        if final == "J" and (mode == 2 or (mode == 0 and self.cursor == (0, 0)
                                           and not self.slack)):
            self._clear_all()
            return
        if mode == 0:
            self._erase(self.y, self.x, self.cols)
        elif mode == 1:
            self._erase(self.y, 0, self.x + 1)
        elif mode == 2:
            self._erase(self.y, 0, self.cols, from_cursor=False)
        elif not (final == "J" and mode == 3):
            self._unknown("%s %d" % (name, mode))
            return
        if final == "K" or mode == 3:
            return
        rows = self._rows()
        for y in range(self.y + 1, self.rows) if mode == 0 else range(self.y):
            rows[y] = [_BLANK] * self.cols
