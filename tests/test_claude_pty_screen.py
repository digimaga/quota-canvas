"""/status の画面再現 (_pty_screen) と Enter 直前の確認 (_PtySession) のテスト。

実際の claude は使わず、決めた出力を流し込む。PTY の組 (os.openpty) の子側へ
書いた出力を、親側の _PtySession に読ませる。
"""

from __future__ import annotations

import os
import select
import tty
from types import SimpleNamespace

import pytest

from quotacanvas.providers import claude
from quotacanvas.providers._pty_screen import Screen


def feed(screen: Screen, text: str) -> bytes:
    return screen.feed(text.encode("utf-8"))


def texts(screen: Screen):
    return [text for text, _certain in screen.lines()]


# ----------------------------------------------------------- 文字幅と折り返し

def test_wide_characters_take_two_columns_and_wrap():
    screen = Screen(3, 10)
    feed(screen, "あいうえおか")
    assert texts(screen)[:2] == ["あいうえお", "か"]
    assert screen.cursor == (1, 2)
    assert all(certain for _text, certain in screen.lines())


def test_wide_character_at_last_column_moves_to_next_line():
    screen = Screen(2, 5)
    feed(screen, "abcdあ")
    assert texts(screen) == ["abcd", "あ"]


def test_wrap_is_pending_until_next_character():
    screen = Screen(2, 5)
    feed(screen, "abcde")
    assert screen.cursor == (0, 4)
    feed(screen, "\rf")  # CR で保留が消え、行頭へ戻る
    assert texts(screen) == ["fbcde", ""]


def test_overwriting_half_of_wide_character_breaks_it():
    screen = Screen(1, 6)
    feed(screen, "あい\x1b[1;2Hx")
    text, certain = screen.lines()[0]
    assert text == " xい" and certain is False


def test_split_input_is_reassembled():
    screen = Screen(2, 10)
    data = "\x1b[2;3Hあ".encode("utf-8")
    for i in range(len(data)):
        screen.feed(data[i:i + 1])
    assert texts(screen) == ["", "  あ"] and screen.unknown is None


# ----------------------------------------------------------- 不確かな幅

def test_uncertain_width_marks_rest_of_line_until_absolute_move():
    screen = Screen(3, 20)
    feed(screen, "a\u0301bc\r\n\x1b[2;5Hok\x1b[3;1H\u200bx\x1b[3;10Hy")
    lines = screen.lines()
    assert lines[0] == ("a\u0301bc", False)
    assert lines[1] == ("    ok", True)
    assert lines[2][1] is False  # 同じ行に不確かな桁が残る


def test_erase_after_uncertain_width_makes_line_uncertain():
    screen = Screen(2, 20)
    feed(screen, "\x1b[2;1Hlong text\x1b[1;1H\ue000\x1b[1B\x1b[K")
    assert screen.lines()[1] == ("l", False)  # 消した範囲もずれうる


def test_line_end_after_uncertain_width_doubts_whole_screen_until_cleared():
    screen = Screen(3, 10)
    feed(screen, "\u0301" + "x" * 9 + "\x1b[3;1Hclean")
    assert not any(certain for _text, certain in screen.lines())
    feed(screen, "\x1b[2J\x1b[1;1Hclean")
    assert screen.lines()[0] == ("clean", True)


@pytest.mark.parametrize("text", [
    "\U0001f44d\U0001f3fd",          # 肌色修飾 (2 桁にも 4 桁にもなる)
    "\U0001f1ef\U0001f1f5",          # 地域指示記号 2 つで国旗
    "\U0001f468\u200d\U0001f469",   # ZWJ で 1 つの絵になる
    "\u1100\u1161",                  # ハングルの初声 + 中声字母
    "\u0915\u093e",                  # スペーシング結合文字 (Mc)
])
def test_composed_characters_make_width_uncertain(text):
    screen = Screen(2, 20)
    feed(screen, text + "x\x1b[2;1Hok")
    assert screen.lines()[0] == (text + "x", False)
    assert screen.lines()[1] == ("ok", True)  # 絶対位置へ移れば確か


def test_plain_emoji_keeps_two_certain_columns():
    screen = Screen(2, 20)
    feed(screen, "\U0001f44dx")
    assert screen.lines()[0] == ("\U0001f44dx", True) and screen.cursor == (0, 3)


def test_character_after_zwj_widens_possible_drift():
    screen = Screen(2, 20)
    feed(screen, "a\u200d\u3042")
    assert screen.slack == 3  # ZWJ (1 桁と数えた) + 直後の全角 (0 桁になりうる)


def test_emoji_modifier_reaching_line_end_doubts_whole_screen():
    screen = Screen(3, 10)
    feed(screen, "\U0001f44d\U0001f3fd" + "x" * 6 + "\x1b[3;1Hclean")
    assert not any(certain for _text, certain in screen.lines())


# ----------------------------------------------------------- 読みかけ

@pytest.mark.parametrize("head, rest", [
    (b"\x1b[1;", b"1H"),                 # CSI の途中
    (b"\x1b", b"7"),                     # ESC の直後
    (b"\x1b]0;tit", b"le\x07"),          # OSC の途中
    (b"\x1b]0;t\x1b", b"\\"),            # 文字列の終端 (ESC \\) の途中
    ("\u3042".encode()[:2], "\u3042".encode()[2:]),  # UTF-8 の 1 文字の途中
])
def test_pending_while_control_or_utf8_is_incomplete(head, rest):
    screen = Screen(2, 10)
    screen.feed(head)
    assert screen.pending is True
    screen.feed(rest)
    assert screen.pending is False and screen.unknown is None


def test_synchronized_output_is_pending_until_closed():
    # CSI ?2026h から ?2026l までは描きかけ: 読み捨てずに pending にする
    screen = Screen(2, 20)
    feed(screen, "\x1b[?2026h> /status")
    assert screen.pending is True and screen.unknown is None
    assert texts(screen)[0] == "> /status"  # 画面には反映するが、確定はしない
    feed(screen, "\x1b[?2026l")
    assert screen.pending is False
    feed(screen, "\x1b[?2026h\x1b[?25;2026l")  # 同じ列の中で閉じても確定する
    assert screen.pending is False and screen.unknown is None
    feed(screen, "\x1b[?2026h\x1bc")  # RIS もモードを既定 (同期出力なし) に戻す
    assert screen.pending is False


# ----------------------------------------------------------- 制御

def test_cursor_position_query_is_answered_from_screen():
    screen = Screen(5, 20)
    assert feed(screen, "\x1b[3;7Hab\x1b[6n") == b"\x1b[3;9R"
    assert feed(screen, "\x1b[5n") == b"\x1b[0n"


def test_scroll_region_and_line_delete():
    screen = Screen(4, 5)
    feed(screen, "1\r\n2\r\n3\r\n4\x1b[2;3r\x1b[2;1H\x1b[M")
    assert texts(screen) == ["1", "3", "", "4"]
    feed(screen, "\x1b[3;1H\n\nz")  # 範囲の下端で改行するとその範囲だけ流れる
    assert texts(screen) == ["1", "", "z", "4"]


def test_alternate_screen_restores_main_screen_and_cursor():
    screen = Screen(3, 10)
    feed(screen, "main\x1b[?1049h\x1b[2;2Halt")
    assert texts(screen) == ["", " alt", ""]
    feed(screen, "\x1b[?1049l!")
    assert texts(screen) == ["main!", "", ""]


@pytest.mark.parametrize("data", [
    "\x1b[?25l\x1b[?2004h\x1b[?1004h\x1b[?2027l",   # 表示を変えないモード
    "\x1b[38;2;1;2;3m\x1b[48:5:1m\x1b[0m",                       # 色
    "\x1b]0;title\x07\x1b]8;;https://example.test\x1b\\",        # タイトル・リンク
    "\x1b]9;4;1;50\x07\x1b]11;?\x07\x1b]133;A\x07\x1b]7;file://h/\x07",  # 進捗・色・印
    "\x1b[>1u\x1b[>4;2m\x1b[c\x1b[>c\x1b[?u\x1b[ q",             # 端末の問い合わせ・入力方式
    "\x1b(B\x1b=\x1b>\x1b7\x1b8",                                 # 文字集合 ASCII・保存/復元
])
def test_inert_controls_are_accepted(data):
    screen = Screen(3, 10)
    feed(screen, data)
    assert screen.unknown is None


@pytest.mark.parametrize("data", [
    "\x1b[?2027h",            # 幅の数え方を変えるモード
    "\x1b[?3h",               # 132 桁
    "\x1bP1;1q#0\x1b\\",      # sixel 画像
    "\x1b_Gf=24;AAAA\x1b\\",  # kitty 画像 (APC)
    "\x1b[5i",                # 印刷
    "\x1b(0",                 # 罫線の文字集合
    "\x0e",                   # SO
    "\u009b2J",               # C1 の CSI
    "\x1b[1;2\x07",           # 途中で切れた制御列
    "\x1b[>1;2H",             # 接頭辞つきの未知の CSI
    "\x1b[1 2H",              # 引数の途中に中間文字
    "\x1b#8",                 # 画面を E で埋める
    "\x1b]1337;File=inline=1:AAAA\x07",  # 画像を描く OSC
    "\x1b]50;font\x07",       # フォントの変更
    "\x1b]title\x07",         # 番号の無い OSC
])
def test_unknown_controls_are_recorded(data):
    screen = Screen(3, 10)
    feed(screen, data)
    assert screen.unknown is not None


def test_unknown_reason_does_not_include_screen_text():
    screen = Screen(3, 40)
    feed(screen, "dummy-account-name\x1b[?2027h")
    assert screen.unknown == "CSI ?2027h"
    screen = Screen(3, 40)
    feed(screen, "\x1bP" + "dummy-account-name" + "\x1b\\")
    assert screen.unknown == "DCS"
    screen = Screen(3, 40)
    feed(screen, "\x1b]1337;dummy-account-name\x07")
    assert screen.unknown == "OSC 1337"
    screen = Screen(3, 40)
    feed(screen, "\x1b]dummy-account-name\x07")
    assert screen.unknown == "OSC ?"


# ----------------------------------------------------------- Enter 直前の確認

@pytest.fixture
def session():
    master, slave = os.openpty()
    tty.setraw(slave)
    os.set_blocking(master, False)
    # 自分の子ではない pid: exit_code は「まだ動いている」(None) を返す
    proc = SimpleNamespace(pid=os.getpid(), returncode=None)
    pty_session = claude._PtySession(master, proc)
    pty_session.child_fd = slave
    yield pty_session
    os.close(master)
    os.close(slave)


def child_says(session, text: str) -> None:
    """子側から書き、親側で読める状態になるまで待つ (読みはしない)。"""
    os.write(session.child_fd, text.encode("utf-8"))
    assert select.select([session.fd], [], [], 2.0)[0]


STATUS = claude._input_line("/status")


def settled(session) -> None:
    assert session.settle(0.05, ready=lambda: session.shows(STATUS, only=True)) is None


def test_confirm_enter_reads_pending_output_before_judging(session):
    child_says(session, "> ready\r\n> /status")
    settled(session)
    assert session.confirm_enter(STATUS) is True
    child_says(session, "\x1b[2K\r> /st")      # 静止を確かめたあとで届いた描き直し
    assert session.confirm_enter(STATUS) is None  # 読み切ったら新しい出力: 待ち直す
    assert session.confirm_enter(STATUS) is False  # 描き直した画面には入力欄が無い
    child_says(session, "atus")
    assert session.confirm_enter(STATUS) is None
    assert session.confirm_enter(STATUS) is True


@pytest.mark.parametrize("later", [
    "\x1b[?2027h",                            # 未対応の制御
    "\r\nDo you trust the files in this folder?",  # 確認画面
    "\r\n> /status",                          # 入力欄が 2 行
    "\x1b[2;1H\u0301\b>",                    # 幅の不確かな文字で桁位置が確かでない
    "\r\n\u276f 1. Yes\r\n  2. No",            # 入力欄は残ったまま選択肢が重なった
])
def test_confirm_enter_refuses_after_late_output(session, later):
    child_says(session, "> ready\r\n> /status")
    settled(session)
    child_says(session, later)
    assert session.confirm_enter(STATUS) is None
    assert session.confirm_enter(STATUS) is False


@pytest.mark.parametrize("partial, rest", [
    (b"\x1b[", b"K"),               # 制御列の途中
    (b"\xe3\x81", b"\x82"),          # UTF-8 の 1 文字の途中
])
def test_confirm_enter_holds_while_output_is_incomplete(session, partial, rest):
    child_says(session, "> ready\r\n> /status")
    settled(session)
    os.write(session.child_fd, partial)
    assert select.select([session.fd], [], [], 2.0)[0]
    assert session.confirm_enter(STATUS) is None   # 新しい出力
    assert session.confirm_enter(STATUS) is None   # 読みかけのあいだは保留
    os.write(session.child_fd, rest)
    assert select.select([session.fd], [], [], 2.0)[0]
    assert session.confirm_enter(STATUS) is None
    assert session.confirm_enter(STATUS) is (rest == b"K")  # あ が入力欄に付けば一致しない


def test_confirm_enter_holds_while_synchronized_output_is_open(session):
    child_says(session, "> ready\r\n\x1b[?2026h\x1b[2K\r> /status")
    assert session.confirm_enter(STATUS) is None   # 新しい出力
    assert session.confirm_enter(STATUS) is None   # 同期出力の途中: 入力欄が見えても確定しない
    assert session.confirm_enter(STATUS) is None
    child_says(session, "\x1b[?2026l")
    assert session.confirm_enter(STATUS) is None
    assert session.confirm_enter(STATUS) is True   # 閉じたら確定


def test_cursor_query_is_answered_through_pty(session):
    child_says(session, "> ab\x1b[6n")
    assert session.settle(0.05) is None
    assert os.read(session.child_fd, 64) == b"\x1b[1;5R"


def test_closed_pty_refuses_enter(session):
    child_says(session, "> /status")
    settled(session)
    os.close(session.child_fd)
    session.child_fd = os.open(os.devnull, os.O_RDONLY)  # teardown の close 用
    assert session.confirm_enter(STATUS) is False
