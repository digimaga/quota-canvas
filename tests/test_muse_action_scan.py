"""Muse provider: ページ HTML からの chunk 絞り込みと並列取得 (Action ID 探索)。

ダミーの HTML / JS だけで動かし、実ネットワークには触れない。
"""

from __future__ import annotations

import time
import urllib.error

import pytest

from quotacanvas.providers import muse

ACTION_ID = "a" * 40  # 40 桁 hex の偽物
CHUNKS = "https://muse.ai/_next/static/chunks/"


def _js(action_id):
    return ('var m=(0,t.createServerReference)("%s",t.callServer,void 0,'
            't.findSourceMapURL,"fetchSubscriptionAction");' % action_id)


def _html(*snippets):
    return "".join(snippets)


def _script(path):
    return '<script src="%s"></script>' % path


def _install(monkeypatch, pages):
    """muse._get_text を fake に差し替え、取得の記録を返す。"""
    calls = []

    def fake_get(url, headers, timeout=muse.TIMEOUT, deadline=None):
        calls.append((url, headers, timeout))
        response = pages.get(url)
        if response is None:
            raise urllib.error.HTTPError(url, 404, "Not Found", None, None)
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(muse, "_get_text", fake_get)
    return calls


def _urls(calls):
    return [call[0] for call in calls]


# ------------------------------------------------------- 候補の絞り込み

def test_page_chunk_paths_prioritizes_preload_then_script():
    html = _html(
        '<link rel="modulepreload" href="/_next/static/chunks/m.js">',
        '<link rel="preload" as="script" '
        'href="https://muse.ai/_next/static/chunks/p.js?v=1">',
        '<link rel="preload" as="style" href="/_next/static/chunks/s.css">',
        _script("/_next/static/chunks/a.js"),
        _script("/_next/static/chunks/m.js"),  # 重複は 1 回だけ
        '<script>self.__next_f.push("static/chunks/inline.js")</script>',
    )
    priority, rest = muse._page_chunk_paths(html)
    assert priority == [
        "/_next/static/chunks/m.js",
        "/_next/static/chunks/p.js",
        "/_next/static/chunks/a.js",
    ]
    # インラインの遅延一覧は優先候補の後ろに回る
    assert rest == ["/_next/static/chunks/inline.js"]


def test_page_chunk_paths_without_preload_has_no_priority():
    priority, rest = muse._page_chunk_paths(
        '<script>push("/_next/static/chunks/x.js")</script>')
    assert priority == []
    assert rest == ["/_next/static/chunks/x.js"]


# ------------------------------------------------------------ 並列探索

def test_preload_hit_does_not_fetch_inline_only_chunks(monkeypatch):
    # 優先候補 (script src) が 1 バッチを埋めると、インライン参照だけの
    # chunk は同じバッチに入らず、取得されないまま終わる。
    paths = ["/_next/static/chunks/c%02d.js" % i for i in range(8)]
    pages = {muse.MUSE_PAGE_URL: _html(
        '<script>push("static/chunks/inline.js")</script>',
        *[_script(p) for p in paths])}
    pages[muse.MUSE_ORIGIN + paths[0]] = _js(ACTION_ID)
    calls = _install(monkeypatch, pages)
    assert muse._resolve_action_id() == ACTION_ID
    assert len(calls) == 1 + muse.PARALLEL_JS_FETCHES
    assert not any("inline.js" in url for url in _urls(calls))


def test_hit_in_first_batch_stops_the_scan(monkeypatch):
    paths = ["/_next/static/chunks/c%02d.js" % i for i in range(16)]
    pages = {muse.MUSE_PAGE_URL: _html(*[_script(p) for p in paths])}
    pages[muse.MUSE_ORIGIN + paths[0]] = _js(ACTION_ID)
    calls = _install(monkeypatch, pages)
    assert muse._resolve_action_id() == ACTION_ID
    # ページ + 1 バッチ (8 本) だけで止まり、9 本目以降は取りに行かない
    assert len(calls) == 1 + muse.PARALLEL_JS_FETCHES
    assert not any("c08" in url for url in _urls(calls))


def test_hit_in_later_batch_is_found(monkeypatch):
    paths = ["/_next/static/chunks/c%02d.js" % i for i in range(20)]
    pages = {muse.MUSE_PAGE_URL: _html(*[_script(p) for p in paths])}
    pages[muse.MUSE_ORIGIN + paths[8]] = _js(ACTION_ID)
    calls = _install(monkeypatch, pages)
    assert muse._resolve_action_id() == ACTION_ID
    # 2 バッチ目で見つかる: ページ + 16 本、17 本目以降は取らない
    assert len(calls) == 1 + 2 * muse.PARALLEL_JS_FETCHES
    assert not any("c16" in url for url in _urls(calls))


def test_scan_respects_max_fetches(monkeypatch):
    monkeypatch.setattr(muse, "MAX_JS_FETCHES", 10)
    paths = ["/_next/static/chunks/c%02d.js" % i for i in range(30)]
    calls = _install(monkeypatch, {
        muse.MUSE_PAGE_URL: _html(*[_script(p) for p in paths])})
    with pytest.raises(ValueError):
        muse._resolve_action_id()
    assert len(calls) == 1 + 10


def test_page_without_priority_falls_back_to_inline_order(monkeypatch):
    # preload / script src が無いページは、従来どおりインライン参照をたどる
    calls = _install(monkeypatch, {
        muse.MUSE_PAGE_URL: _html(
            '<script>push("/_next/static/chunks/a.js",'
            '"/_next/static/chunks/b.js")</script>'),
        CHUNKS + "a.js": "var x=1;",
        CHUNKS + "b.js": _js(ACTION_ID),
    })
    assert muse._resolve_action_id() == ACTION_ID
    urls = _urls(calls)
    assert urls[0] == muse.MUSE_PAGE_URL
    assert sorted(urls[1:]) == [CHUNKS + "a.js", CHUNKS + "b.js"]


def test_deferred_chain_is_followed_across_batches(monkeypatch):
    calls = _install(monkeypatch, {
        muse.MUSE_PAGE_URL: _script("/_next/static/chunks/app.js"),
        CHUNKS + "app.js": 'e("static/chunks/lazy-1.js")',
        CHUNKS + "lazy-1.js": 'e("static/chunks/lazy-2.js")',
        CHUNKS + "lazy-2.js": _js(ACTION_ID),
    })
    assert muse._resolve_action_id() == ACTION_ID
    assert _urls(calls) == [
        muse.MUSE_PAGE_URL, CHUNKS + "app.js", CHUNKS + "lazy-1.js",
        CHUNKS + "lazy-2.js",
    ]


def test_parallel_fetch_keeps_chunk_order_and_skips_errors(monkeypatch):
    pages = {
        CHUNKS + "a.js": "A",
        CHUNKS + "b.js": urllib.error.HTTPError(CHUNKS + "b.js", 404,
                                                "Not Found", None, None),
        CHUNKS + "c.js": urllib.error.URLError("dummy network error"),
        CHUNKS + "d.js": "D",
    }
    _install(monkeypatch, pages)
    got = muse._fetch_js_batch(
        ["/_next/static/chunks/a.js", "/_next/static/chunks/b.js",
         "/_next/static/chunks/c.js", "/_next/static/chunks/d.js"],
        time.monotonic() + 10.0)
    assert got == [("/_next/static/chunks/a.js", "A"),
                   ("/_next/static/chunks/d.js", "D")]


def test_parallel_chunk_fetch_sends_no_cookie(monkeypatch):
    paths = ["/_next/static/chunks/c%02d.js" % i for i in range(8)]
    pages = {muse.MUSE_PAGE_URL: _html(*[_script(p) for p in paths])}
    pages[muse.MUSE_ORIGIN + paths[-1]] = _js(ACTION_ID)
    calls = _install(monkeypatch, pages)
    assert muse._resolve_action_id() == ACTION_ID
    assert len(calls) == 1 + len(paths)
    assert all("Cookie" not in headers for _u, headers, _t in calls)
    assert all(timeout == muse.JS_TIMEOUT for _u, _h, timeout in calls[1:])


# ------------------------------------------- バッチ途中の致命エラーと打ち切り

def _too_many_requests(path):
    return urllib.error.HTTPError(CHUNKS + path, 429, "Too Many Requests",
                                  None, None)


def test_hit_survives_later_429_in_the_same_batch(monkeypatch):
    # a.js の ID を読んだ後に b.js が 429 になっても、読んだ分は捨てない
    # (並列化前は a.js を読んだ時点で成功していた)。
    calls = _install(monkeypatch, {
        muse.MUSE_PAGE_URL: _html(_script("/_next/static/chunks/a.js"),
                                  _script("/_next/static/chunks/b.js")),
        CHUNKS + "a.js": _js(ACTION_ID),
        CHUNKS + "b.js": _too_many_requests("b.js"),
    })
    assert muse._resolve_action_id() == ACTION_ID
    # ページ + その 1 バッチだけを取りに行く (並列なので取得順は問わない)
    assert sorted(_urls(calls)) == sorted(
        [muse.MUSE_PAGE_URL, CHUNKS + "a.js", CHUNKS + "b.js"])


def test_earlier_429_is_not_masked_by_later_hit_in_the_same_batch(
        monkeypatch):
    # 429 が先に返ったバッチは、後ろの chunk で ID が見つかっても失敗する
    # (429 は探索を止める合図なので、成功で覆い隠さない)。
    _install(monkeypatch, {
        muse.MUSE_PAGE_URL: _html(_script("/_next/static/chunks/a.js"),
                                  _script("/_next/static/chunks/b.js")),
        CHUNKS + "a.js": _too_many_requests("a.js"),
        CHUNKS + "b.js": _js(ACTION_ID),
    })
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        muse._resolve_action_id()
    assert excinfo.value.code == 429


def test_hit_survives_unexpected_error_in_the_same_batch(monkeypatch):
    # OSError 以外の想定外の例外でも、読み終えた chunk の ID は捨てない。
    _install(monkeypatch, {
        muse.MUSE_PAGE_URL: _html(_script("/_next/static/chunks/a.js"),
                                  _script("/_next/static/chunks/b.js")),
        CHUNKS + "a.js": _js(ACTION_ID),
        CHUNKS + "b.js": ValueError("muse response too large"),
    })
    assert muse._resolve_action_id() == ACTION_ID


def test_unexpected_error_without_hit_is_raised(monkeypatch):
    # 取得済みに ID が無ければ、想定外の例外はそのまま伝える
    _install(monkeypatch, {CHUNKS + "a.js": ValueError("too large")})
    with pytest.raises(ValueError):
        muse._fetch_js_batch(["/_next/static/chunks/a.js"],
                             time.monotonic() + 10.0)


def test_empty_batch_fetches_nothing(monkeypatch):
    calls = _install(monkeypatch, {})
    assert muse._fetch_js_batch([], time.monotonic() + 10.0) == []
    assert calls == []


# ------------------------------------------- Turbopack immutable chunks 対応

def test_immutable_chunk_paths_and_lazy_refs(monkeypatch):
    imm = "/_next/static/immutable/chunks/"
    pages = {
        muse.MUSE_PAGE_URL: _html(
            _script(imm + "05ws2__fde1lv.js"),
        ),
        muse.MUSE_ORIGIN + imm + "05ws2__fde1lv.js":
            'Promise.all(["static/immutable/chunks/2u55_dur6thrh.js"].map(t=>e.l(t)))',
        muse.MUSE_ORIGIN + imm + "2u55_dur6thrh.js": _js(ACTION_ID),
    }
    calls = _install(monkeypatch, pages)
    assert muse._resolve_action_id() == ACTION_ID
    assert muse.MUSE_ORIGIN + imm + "2u55_dur6thrh.js" in _urls(calls)


def test_resolve_chunks_accepts_immutable_and_rejects_traversal(monkeypatch):
    imm_path = "/_next/static/immutable/chunks/2u55_dur6thrh.js"
    pages = {muse.MUSE_ORIGIN + imm_path: _js(ACTION_ID)}
    calls = _install(monkeypatch, pages)
    got = muse._resolve_chunks([
        "/_next/static/immutable/chunks/../../evil.js",
        "/_next/static/chunks/../evil.js",
        "/_next/static/immutable/chunks/%2e%2e/%2e%2e/evil.js",
        "/_next/static/immutable/chunks/%252e%252e/evil.js",
        "/_next/static/immutable/chunks/a%5c..%5cevil.js",
        "https://example.test/_next/static/immutable/chunks/a.js",
        imm_path,
    ])
    assert got == ACTION_ID
    assert _urls(calls) == [muse.MUSE_ORIGIN + imm_path]
