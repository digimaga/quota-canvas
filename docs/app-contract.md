# Menu-bar app ⇄ engine contract

The Python engine (`quota-canvas`, runs as a LaunchAgent) fetches usage and draws the
TURZX screen. The SwiftUI menu-bar app (`app/`, "QuotaCanvas.app") controls it through
the CLI and shared files below; the app does not communicate with the USB screen.
Muse is an exception to service access: the app uses its dedicated WebKit session to
log in and fetch Muse usage, then passes the response to `muse-ingest`. All JSON is
UTF-8; times are ISO 8601 with offset.

The app uses the CLI path saved in its settings. Without an override it prefers the
bundled engine, falling back to `~/dev/quota-canvas/.venv/bin/quota-canvas` if absent.

## Files (in `~/Library/Application Support/quota-canvas/`)

- `app-state.json` — written atomically by the menu bar app (only when it runs from a `.app` bundle):
  `{"bundle_path": "/Applications/QuotaCanvas.app", "pid": 12345, "launched_at": 1794411716.0, "user_quit": false}`.
  The app writes `user_quit: false` at launch and `true` only when the user quits it from inside the app (menu or ⌘Q).
  A quit Apple Event (logout, restart, another process) leaves it `false`. Each `quota-canvas run` pass reads it and,
  when `user_quit` is `false` but `pid` is gone (or now belongs to a process not named `QuotaCanvasApp`), runs
  `open -g <bundle_path>` — at most once every 5 minutes (`app-relaunch-at` holds the last attempt as its mtime).
  So after a logout or restart the engine also brings the app back on its first pass.

- `status.json` — written atomically by `quota-canvas run` after every redraw:

```json
{
  "updated_at": "2026-10-24T21:30:00+09:00",
  "refresh_handled_at": "2026-10-24T21:29:59.123456+09:00",
  "paused": false,
  "gauge": "remaining",
  "layout": [
    { "main": "claude:weekly", "subs": ["claude:5h"], "size": "large" },
    { "main": "codex:weekly", "subs": [], "size": "small" }
  ],
  "desktop_columns": 3,
  "desktop_layout": [{ "main": "claude:weekly", "subs": ["claude:5h"], "size": "large" }],
  "colors": { "claude": "#D97757", "codex": "#10A37F", "glm": "#3B82F6" },
  "cards": [
    {
      "id": "codex:weekly", "provider": "codex", "name": "Codex Pro", "label": "週間",
      "used": 80.0, "remaining": 20.0,
      "status": "over",                 // over|tight|on_track|spare|exhausted|fresh|unknown
      "status_label": "ペース超過",
      "advice": "今は1日約102%使用 · 残り6日は1日3%まで",
      "resets_at": "2026-10-31T02:40:44+09:00",
      "fetched_at": "2026-10-24T21:29:12+09:00",    // optional; when this data was fetched
      "exhausts_at": "2026-10-25T15:40:44+09:00",   // optional; OVER のとき
      "burst_exhausts_at": "2026-10-24T23:10:00+09:00",  // optional; 直近2時間の加速のとき
      "previous_used": 64.0,            // optional; 前回の期間の最終使用率
      "stale_error": "HTTP 429"         // optional; only while showing last good data
    }
  ],
  "errors": [ { "provider": "glm", "name": "GLM", "error": "HTTP 401" },
              { "provider": "local:myserver", "name": "My Server", "error": "network error" } ],
  "service_status": [
    { "provider": "claude", "state": "degraded",
      "summary": "公式statusで障害を報告中", "updated_at": "2026-10-24T21:30:00+09:00",
      "source": "https://status.claude.com/api/v2/status.json" },
    { "provider": "codex", "state": "operational",
      "summary": "公式statusで正常稼働", "updated_at": "2026-10-24T21:30:00+09:00",
      "source": "https://status.openai.com/proxy/status.openai.com" }
  ],
  "windows": [
    { "id": "codex:weekly", "provider": "codex", "key": "weekly", "part_of": null,
      "used": 80.0, "remaining": 20.0, "status": "over", "length": 604800.0,
      "resets_at": "2026-10-31T02:40:44+09:00",
      "exhausts_at": "2026-10-25T15:40:44+09:00",
      "projected_leftover": -15.0, "leftover_tolerance": 8.5,
      "fetched_at": "2026-10-24T21:29:12+09:00" },
    { "id": "local:myserver", "provider": "local:myserver", "key": "myserver", "part_of": null,
      "kind": "local", "running": 2, "waiting": 1, "capacity": 4,
      "fetched_at": "2026-10-24T21:29:12+09:00" }
  ],
  "routing": {
    "at": "2026-10-24T21:30:00+09:00",
    "reset_credits": { "codex": 1 },
    "holds": { "codex:weekly": "2026-10-31T02:40:44+09:00" },
    "spare_holds": {},
    "burst_holds": {},
    "burst_resets": {},
    "workers": [
      { "name": "codex", "verdict": "boost", "reason": "burn", "windows": ["codex:weekly"],
        "remaining": 20.0, "status": "over",
        "resets_at": "2026-10-31T02:40:44+09:00",
        "exhausts_at": "2026-10-25T15:40:44+09:00",
        "burn_until": "2026-10-24T23:59:00+09:00", "stale": false, "provider": "codex" },
      { "name": "deepseek", "verdict": "stop", "reason": "queued", "windows": ["local:myserver"],
        "remaining": null, "status": null, "resets_at": null, "exhausts_at": null,
        "local": { "running": 2, "waiting": 1, "capacity": 4 },
        "stale": false, "provider": "local:myserver" }
    ],
    "line": "quota: codex=boost(20%,ペース超過·~10/25 15:40枯渇見込み,リセット権1,使い切り~23:59,~10/31 02:40) (21:30時点)"
  },
  "reset_credits": {
    "codex": [
      { "title": "Full reset", "granted_at": "2026-09-30T03:45:33+09:00",
        "expires_at": "2026-10-30T03:45:33+09:00" }
    ]
  },
  "recommendation": {
    "provider": "codex", "name": "Codex", "window_id": "codex:weekly",
    "text": "Codex を使う · 週の残り 62% · リセットまで 1日3時間",
    "ranking": [
      { "provider": "codex", "name": "Codex", "window_id": "codex:weekly",
        "usable": true, "score": 1.23, "remaining": 62.0,
        "resets_at": "2026-10-26T02:40:44+09:00", "reason": "週の残り 62% · リセットまで 1日3時間" }
    ]
  }
}
```

- `stale_error` on a card — optional; present only while the engine keeps showing that
  provider's last successful data because current fetches fail (HTTP 429, network errors,
  …) — regardless of age. The value is the current failure reason; it disappears on the
  next successful fetch.

- HTTP failures — the shared request helper retries once briefly only for HTTP 502/503/504
  and connection setup failures (connect timeout, refused or dropped connection,
  DNS failure). It does not retry 429 (the provider backoff owns that) or a body read that was
  cut off mid-way. Existing `error` and `stale_error` fields keep their short display reasons
  (`HTTP 429`, `network error`, …).

- `provider_fetches` — optional, additive diagnostic object in `status.json`, keyed by
  provider ID. Each entry has `fetched_at`, `last_attempt_at`, redacted `error` and
  `stale_error`, `error_kind` (`relogin`, `unconfigured`, `transient`, `parse`,
  `permanent`, or null), `failed_at`, `auto_refresh_started_at`, and `retry_after`
  (seconds or null).
  `relogin` means configured credentials were rejected, expired, or explicitly require
  signing in again; `unconfigured` means no credential is configured or the user is not
  signed in yet, and is not an expired-sign-in notification. When showing last-good
  data, `fetched_at` records the successful fetch and `last_attempt_at` records the
  latest failed attempt when known. `failed_at` is the start of the current continuous
  failure episode: retries do not advance it, a successful fetch clears it, and the
  engine carries it forward across restarts by reading the saved `provider_fetches`.
  `auto_refresh_started_at` tracks only consecutive failures reporting automatic refresh.
  The failure classification is saved only in `status.json`, not in `last-good.json`.
  Routing continues to use `windows`, except for the two optional Claude fields
  `missing_windows` (keys of windows returned without a usage rate) and
  `exhausted_window_resets` (window key → reset time of a window that is not visible
  now but was last seen exhausted). Such a base window (`5h` / `weekly`) is not treated
  as 0%: the worker is `unknown`, or `stop` while exhaustion is known. A `5h` window
  returned empty (`null`, or an object with only `null` values), or absent from the
  `/usage` screen read as a fallback, is left out of
  `missing_windows` when the same reading measured `weekly` and neither the last good
  values nor the readable history show a `5h` window in the last 7 days (an unreadable
  but non-empty `5h` counts as shown): the plan has no such window, so routing uses
  the weekly window alone. A known exhaustion still stops the worker until its reset.

- `refresh_handled_at` — the time a fetch responding to a refresh request completed,
  in ISO 8601 with microseconds and a timezone. It is `null` until such a fetch has
  completed since engine startup, stays unchanged during deferred requests and redraws,
  and advances even when the fetch reports an error. Older engines omit this field;
  clients may fall back to `updated_at` only when the field is absent.

- `fetched_at` on a card — optional; when the card's data was actually fetched from the
  service. Unlike the top-level `updated_at` (bumped on every redraw), it does not move
  while the engine redraws without fetching: while the Mac sleeps (`sleep_with_mac`),
  during HTTP 429 backoff, and while showing last good data (then it is the time of the
  last successful fetch). Use it, not `updated_at`, to judge how old the numbers are.
  Omitted when unknown.

- `exhausts_at` on a card — optional; present only for status `over`: when the projected
  consumption reaches 100% (before the reset). `burst_exhausts_at` — optional; present
  only while the last-2-hour speed is clearly faster than the whole-window speed (≥1.5×
  and ≥1% moved in 2 hours): when 100% would be reached if that burst continued. Both are
  omitted when unknown.

- `previous_used` on a card — optional; the final used % of the window's previous period
  (recorded when the window resets). Omitted when the previous period is unknown.

- `burn_mode` on a card — optional (omitted = false); true for active burn mode when the card is neither monitor-only nor exhausted. The underlying `status` is unchanged.
- `routing.workers[].window` — representative window ID used for the worker’s displayed quota and verdict, or null if no window was selected.
- `monitor_only` on a card — optional (omitted = false); `true` when the provider is
  set to 監視のみ (routing mode `off`, every worker that uses it is off; Muse is always
  monitor-only, regardless of the routing settings). The card keeps
  its real `status` but `status_label` is "監視のみ" instead of the pace wording, and the
  app/panel draw it in a neutral steel blue (`#6B88A8`) rather than the status color.
  Such providers are also left out of `recommendation` (not even in `ranking`), because
  the user decided not to use them.

- `credit_in_use` on a card — optional (omitted = false); `true` when the provider is
  listed in `[routing] use_credits` and has a usable credit balance, so an exhausted
  window keeps working on credits. `status` stays `exhausted`, but `status_label` is
  「クレジット使用」 and the app/panel draw it in the `tight`/`on_track` purple.

- `status: "fresh"` — right after a reset with barely any usage yet (the old engine
  reported `unknown` here). Meaning: the window is open; the color matches `spare`.

- `recommendation` — optional top-level; present when at least one service is usable
  ("which service to use now", F1). `text` is the one-line advice shown in the header;
  `ranking` lists every non-error service except those whose provider sets
  `recommendable = False` (Muse, which is not for coding), best first (`usable: false` entries are kept
  for context but are never recommended; their `reason` then says why — e.g. 「リセット待ち」
  when the representative window is past its reset time, 「取得失敗中」 while the engine is showing the
  provider's last good data). A service is not usable when any of its independent windows
  is over/exhausted or below 5% remaining, when the representative window (the one with
  the latest reset) is past its reset time, or when the provider is in stale-error state.
  In burn mode, an over window does not by itself make the service unusable; exhausted,
  below-5%, waiting-for-reset and stale-error states still do. A shorter window that is
  only past its reset time (waiting for the next fetch) does not make the service
  unusable: it has already reset. `score` = the share of the representative window (the one with the
  latest reset) predicted to expire unused, times the representative window's length in
  hours, divided by the hours until that reset (i.e. the speed at which "window-hours of
  value" would be lost — longer windows outrank short ones) — halved when a short window
  of the same service is below 20%. The window length and the time denominators in the
  score calculation are clamped to at least 1 hour (`MIN_HOURS = 1.0`). For unusable
  entries, the dedicated fetch-failure reason takes precedence; otherwise a representative
  window waiting for reset takes the dedicated waiting-for-reset reason, rather than the
  normal remaining/reset wording. When a reset credit expires within 7 days, the score
  is the larger of the current score ×1.5 and the pace needed to use the representative window's
  current remaining percentage before the credit expires. In burn mode, the larger of the
  resulting score and the pace needed to use the remaining percentage before the window
  resets is doubled, and the localized burn-mode label is appended to `reason`.

- `balances` — top-level array of `{provider, name, currency, amount, label, text, fetched_at, stale_error}`. Amounts are display-only and do not affect pacing; they affect routing only through `routing.use_credits` (an unlabeled `currency: "credits"` entry with a positive amount lifts an exhausted worker to `go` / `credits`). `label` is the optional display prefix (for example, usage or remaining limit); when absent, display the localized "Balance" prefix; `text` (optional, may be absent in old files) is a free-form display string shown after the label instead of a currency amount (e.g. `追加のトークン 残り 70%` — use it when `currency` is not a real currency); `stale_error` marks last-good data after a fetch failure, and `fetched_at` is the original successful fetch time. Empty when no balances are available.

- `service_status` — optional top-level; present while `[service_status] enabled = true`
  (the default) and at least one official status page has been read. One entry per
  provider, in a fixed order: `{provider, state, summary, updated_at, source}` —
  `state` is `operational` / `degraded` / `outage` / `unknown`, `summary` is a fixed
  short text in the display language (never the status page's own wording), `source`
  is the URL actually read, `updated_at` is when the engine fetched it (`null` when
  unknown). `stale: true` plus `error` (a short reason such as `HTTP 429`, `timeout`,
  `network error`) appear while the engine keeps showing the last good value after a
  failed fetch; after 2 hours without a successful fetch the entry becomes
  `state: "unknown"`, `updated_at: null`, `error: "stale"`. This is information only:
  it never changes `errors`, routing verdicts, recommendations or `quota-canvas gate`.
  On the panel a `degraded` / `outage` provider gets a small triangle and short label
  next to the service name (dimmed while stale); nothing is drawn for `unknown` /
  `operational`. OpenAI's incident.io feed is narrowed to the Codex / APIs groups (and
  components named Codex), so an outage of e.g. Ads Platform or FedRAMP does not mark
  the Codex card; when the feed no longer has those groups the engine falls back to the
  page-level `api/v2/status.json` indicator. The engine reads each source at most every
  30 minutes (5 minutes after a failure), without credentials or cookies.

- `reset_credits` — optional; present only when at least one service reports unused
  "rate-limit reset credits" (the right to instantly reset the weekly window, Codex).
  Map of provider → list of `{title, granted_at, expires_at}` (ISO 8601 with offset,
  `null` when unknown), earliest expiry first. Read-only: the engine never redeems a credit.

- `windows` — every window of every fetched provider, BEFORE the display filter
  (`display.windows` / `providers.<p>.windows` do not affect it; breakdown windows have a
  non-null `part_of`, the parent window's `key`, not its `id`). Written on every redraw so the
  routing CLI can judge all windows. GLM's MCP window (`mcp_*`) is written with `part_of`
  set to the longest Coding Plan window only so it can be shown as an information line; it
  is not a breakdown of that window's usage, so readers must not paint it as a segment of
  the parent bar. Fields mirror the cards (`id`, `provider`, `key`,
  `part_of`, `used`, `remaining`, `status`, `resets_at`, `length` in seconds, plus the optional `projected_leftover`, `leftover_tolerance` (absent for fresh/unknown, and for the first seventh of a window of 7 days or longer), `exhausts_at`,
  `fetched_at`, `stale_error`). Written always, also while `routing.enabled = false` and
  while paused. Routing-only windows (`devin:free` / `opencode:free`) are included while
  the provider has data: they are at 100% with a reset time while the free tier is
  rate-limited, and at 0% with `resets_at: null` otherwise. They never appear in
  recommendations or history, and appear as cards only when named explicitly
  (`display.windows` or `--only`). A `<provider>:*` wildcard does not match them, and they
  are not part of the default workers when `[routing.workers]` is omitted; name the window
  ID explicitly in `[routing.workers]` to use it.
  Local LLM servers (`[providers.local.<name>]`) add entries with `kind: "local"` and
  `provider`/`id` `"local:<name>"` (one per server): they carry `running` / `waiting` /
  `capacity` (parallel slots) instead of `used` / `remaining` / `status` / `resets_at`
  (no remaining-% or reset concept), `error` instead of the numbers while unreachable, and
  the optional `fetched_at`. `errors` likewise reports `local:<name>` with the short reason.
  Readers must not assume `remaining` on every window entry.

- `routing` — optional top-level; present only while `[routing] enabled = true` in the
  config. The routing verdict per worker (a named group of windows, `[routing.workers]`),
  computed by the same pure logic as `quota-canvas routing line`. `at` is the `updated_at`
  the judgment is based on, `reset_credits` maps provider → number of valid reset credits
  (display only, it never changes a verdict), `holds` maps window IDs to reset times for
  reserve/over windows and preserves the short-window hysteresis across redraws. `spare_holds` maps window IDs to reset times for spare boosts, retaining boost until projected leftover is at most 75% of its tolerance for the same reset; stop and reserve take priority. `burst_holds` maps window IDs to an expiry time and `burst_resets` to the reset time seen when a 24-hour-or-longer window became reserve with reason `burst` (its `burst_exhausts_at` at the last-2-hour pace falls more than `long_over_margin_minutes` before the reset); the reserve is kept until the expiry (30 minutes after the burst was last seen) for the same reset. `projected_leftover` is 100 minus projected use, and `leftover_tolerance` interpolates between end and early tolerances by the remaining active fraction of the window. A leftover above tolerance is spare, at or below half tolerance is tight, and otherwise on_track. On windows of 7 days or longer, the first seventh of elapsed active time is never spare: leftover above tolerance is reported as on_track, and `projected_leftover` / `leftover_tolerance` are omitted, so routing does not boost on that early forecast; tight, over and exhausted are unchanged.
  `line` is the same one-line summary
  `routing line` prints (for Macs without quota-canvas that only read a copied
  status.json). When `[routing.models.*]` is configured, `model_lines` (array of strings)
  holds the model-ledger lines `routing line` prints after its first line; `line` itself
  stays one line. Per worker: `verdict` is one of
  - `stop` — do not use: exhausted (`reason: "exhausted"`) or below the floor
    (`routing.floor_percent`, `reason: "below_floor"`), or monitor-only mode (`reason: "disabled"`), even when data is missing, stale or in error;
    `reason: "no_agent"` is reserved for workers backed solely by providers in
    `gate.NO_AGENT_PROVIDERS`. The set is currently empty.
  - `reserve` — usable but pace is over (`reason: "over"`); prefer another worker;
  - `go` — normal use (`reason: "tight"` / `"on_track"` / `"over_near_reset"`), or an
    exhausted worker whose providers are all listed in `routing.use_credits` and still
    have a positive paid credit balance (`reason: "credits"`, the quota line shows「クレジット使用」);
    `over_near_reset` means a window is projected to exhaust within its configured reset margin;
  - `boost` — plenty of headroom (`reason: "spare"` / `"fresh"`, or `"on_track"` for
    windows shorter than 24 hours), or lifted there by an
    active burn window (`reason: "burn"`);
  - `unknown` — cannot judge (`reason: "missing"` no matching window / `"error"` provider
    fetch error / `"stale"` stale `fetched_at` or `stale_error`), decided by the worst
    window of the worker. `stale: true` marks stale workers.
  Workers bound to local servers (`[routing.workers]` entries whose ids are
  `"local:<name>"`) instead judge parallel slots: `boost` (`reason: "free"`, slots left),
  `reserve` (`"full"`, running = capacity), `stop` (`"queued"`, waiting > 0) or `stop`
  (`"unreachable"`, fetch error). They carry `local: {running, waiting, capacity}` while
  the quota keys `remaining` / `status` / `resets_at` / `exhausts_at` stay present but
  `null` (the `local` key itself is absent for cloud workers), and workers whose ids are
  all local are never lifted to boost by an active burn window (`burn_until` then stays
  `null` too; the CLI also refuses to set burn on them).
  OpenRouter, DeepSeek and Kimi are excluded from routing verdicts even when their windows are specified explicitly. With no `[routing.workers]` in the config, each other fetched provider becomes a single worker
  judged by its worst independent window — Gemini's worker then also includes the per-model
  weekly windows (`gemini:argon`, plus any other `gemini-<model>-wtu-weekly` bucket) and Antigravity-Claude (`gemini:claude`, `gemini:claude_5h`) windows;
  split it with an explicit `[routing.workers]` (e.g.
  `gemini = ["gemini:weekly", "gemini:5h"]` / `argon = ["gemini:argon"]`).
  Providers with an independent window of 28 days or longer (OpenCode Go and Command Code
  Go today) are the exceptions: that 30-day window (`opencode:30d` / `commandcode:30d`) is
  the base quota and the provider's shorter windows (5-hour / weekly) are short-term rate
  limits. The rule is decided by window length, not by provider name. For each account of these providers, including extra
  accounts such as `opencode@work` or `commandcode@work`, when the matched windows include
  both that account's 30-day window and a short-term window, short-term windows whose own
  judgment is not `stop` are left out of the worst-of comparison. The representative window
  (`remaining` / `status` / `resets_at` / `exhausts_at`) is then normally the 30-day window,
  while a `stop` short-term window still competes and normally wins; pace over, burst or
  rounding alone does not override the base window. Other matched windows, such as an
  explicitly named `opencode:free` or another provider in a mixed worker, stay in the
  comparison. Without a 30-day window and a short-term window for the same account, the
  worst-of applies unchanged. In the text `line`, the slack shown for the worker is then
  the smallest slack among the windows left in the comparison; the short-term windows that
  were left out do not count.
  Never blocks anything by itself — an `unknown` verdict must not stop the app or the
  session from starting (fail-open). The engine itself never acts on `routing`; it is
  information only. Mode state is stored in the platform data directory.

- `layout` — an array of `{main, subs, size}`, the panel placement actually used for the
  last frame, in panel order
  (`main` = window id or provider id, `subs` = sub window ids, `size` = `"large"|"small"`).
  Columns are assembled by reading the panels in order (`render.group_columns`): a `large`
  panel fills one column; a `small` panel joins the bottom row of the previous column when
  that column is a small column holding only a top row, otherwise it starts a new column
  (max 5 columns). A small entry with `main: ""` is an empty slot: it stays empty and keeps
  its position, so it is always reported when a small column has an empty top row and a
  filled bottom row (a trailing empty bottom slot may be reported too). An unresolvable
  `main` in a small slot renders empty the same way. A balance-only service can use its
  provider id as `main`: it renders a balance panel, with each amount prefixed by its
  `label` or the localized default "Balance" when `label` is null. A local LLM server
  uses `"local:<name>"` as `main` (small or large; it is one card with no sub windows,
  so its `subs` is always empty). `main: "calendar"` renders the calendar panel: the
  month of the engine's local "now" with reset-day dots for every window of ≥ 1 day
  (per service color, legend on large panels only). It has no windows either, so its
  `subs` is always empty (the engine drops a configured `subs`). With no `[[layout.panels]]` in the
  config this is the engine's auto layout (`auto_layout`),
  so the app can prefill its placement screen with what is on screen right now.
- `colors` — the effective theme color per provider (`#RRGGBB`): the engine defaults
  (claude `#D97757`, codex `#10A37F`, glm `#3B82F6`, local `#22D3EE`, …) overridden by
  `providers.<p>.color`. Local LLM servers appear under their full id `local:<name>`
  (from `[providers.local.<name>].color`).

- `frame.png` — the last 1920×462 frame sent to the screen. While paused nothing is sent
  and the file is left as is.

- `detect-cache.json` — the cached result of `quota-canvas detect`, written atomically
  as `{"cached_at": "2026-11-09T21:30:00+09:00", "fetched_from": "2026-11-09T21:29:55+09:00",
  "services": [ ...same entries as detect --json... ]}`. `cached_at` (ISO 8601 with
  offset) is when the cache was written; `fetched_from` is when the underlying fetch
  started (the engine's last full `poller.fetch` round or the last `detect` run). `quota-canvas
  detect` rewrites it on every run; the resident `run` loop also rewrites it after
  each full fetch round from that round's usages only (no extra network
  requests — providers absent from the round, e.g. disabled ones, keep their
  previous `plan`/`windows`/`error`; a last-good usage shown while fetches fail
  keeps its plan/windows but reports its `stale_error` as `error`). Each
  `services` entry may carry its own `fetched_from` — when set, the per-provider
  merge keeps whichever entry (old or new) has the newer value, so a late write
  cannot roll back another fetch's newer entries and a resident round only
  refreshes the providers it actually fetched (an unfetched provider keeps the
  stored entry with its stored time; with no stored entry its time is
  `"1970-01-01T00:00:00+00:00"`, i.e. "never fetched"). Entries without
  `fetched_from` in old caches inherit the envelope's `fetched_from`/`cached_at`.
  The read-compare-replace is serialized by a `detect-cache.json.lock` flock where
  available. Readers must tolerate missing keys but the engine validates the
  envelope and required service fields before serving it to `--cached`.
  Read by `detect --json --cached`, which the
  app's service and layout tabs use to show the service list instantly.

- `history.jsonl` — usage samples, one line =
  `{"w", "t", "u", "r"}` (window id, ISO time, used %, resets_at or null), appended by the
  engine at most every 10 minutes per window. `[history] retention_days` (1–366, default 35)
  controls how many days are kept; rows older than that are dropped when the engine records
  (at most one rewrite per hour). Raising the value never rewrites existing rows. Read by
  `quota-canvas export` / `summary` and the engine's pace calculation; the app does not
  read it directly. External writers must hold the same `history_lock` as the engine
  (the sibling `.history-storage.lock`) throughout the read, update and replacement.
  The engine checks for changes just before replacing a pruned file and retries on
  the next recording if it detects a conflict. An unlocked write can still race
  between that check and the replacement. An in-place edit that leaves the size,
  modification time and status change time unchanged also escapes detection.

- `periods.jsonl` — engine-internal log of closed window periods (one line =
  `{"window_id", "resets_at", "used", "closed_at"}`), the source of the cards'
  `previous_used`. Written by the engine when a window's `resets_at` changes; the app
  never reads or writes it.

- `refresh-request` — empty marker file the app creates to ask for an immediate refresh
  (usually via `quota-canvas refresh`). The engine checks for it once a second, deletes it
  (a failed delete is only logged) and starts its next loop immediately, so a saved config
  or a refresh request shows up on screen within 1–2 seconds. Content is ignored. On a
  refresh request the engine fetches usage again — unless the last fetch was less than
  30 seconds ago (HTTP 429 protection), in which case it redraws and defers the fetch until
  30 seconds after the last one; a fetch moves the
  next periodic fetch to `poll.interval` after it. A config change alone never refetches.
  Independently of `refresh-request`, `run` schedules one extra fetch 30 seconds after the
  earliest `resets_at` of the fetched windows it has not tried yet, instead of waiting for
  the regular poll (`RESET_FETCH_DELAY`). Each (provider, reset time) is remembered, so the
  same reset is not fetched again. A provider that failed (429 backoff, skipped, or last
  good data with `stale_error`) stays "tried but incomplete" and is completed by its next
  successful fetch; providers that succeeded are not artificially delayed by another
  provider's failure. Backoff and sleeping still apply: a backoff provider is skipped by
  the poller and nothing is fetched while the Mac sleeps with `sleep_with_mac` on.
  While the Mac (system or display) is asleep and `display.sleep_with_mac` is on, the
  engine never fetches usage, neither periodically nor on a refresh request nor on the
  reset schedule; an overdue fetch happens right after wake.
  While paused the engine still consumes the request and rewrites `status.json`, but sends
  nothing to the screen.

- `hooks-ledger.json` — optional engine-internal external-hook deduplication ledger
  (owner-only `0600`). JSON object `{"version": 1, "primed": "<digest>",
  "entries": {"<sha256-event-key>": <expiry-epoch-seconds>}}`. Event keys and the
  primed fingerprint are digests; raw window IDs and credit titles must not be stored.
  Entries expire after 45 days. If the file is missing it is created on the first
  baseline. If it is unreadable, malformed, not a regular file, or has an unknown
  version/format, the engine leaves it untouched and skips hook execution until it is
  fixed or removed.

- `.hooks-ledger.json.lock` — sibling flock used only while reading/updating the hook
  ledger. `hooks-execution.lock` — owner-only non-blocking best-effort execution lock;
  a cooperating engine that cannot take it drops that hook event instead of waiting.
  These lock files are internal, not a stable machine-readable API.

## External event hooks (optional)

`[hooks]` is an engine-only feature, OFF by default. When enabled, `quota-canvas run`
evaluates selected status transitions after each successful `status.json` write and
may start the configured command. `once`, `routing`, `notifications-plan`, and the
menu-bar app never start these hooks.

Configuration:

```toml
[hooks]
enabled = true
events = ["status", "reset", "burst", "credit"]  # subset of these four
argv = ["/absolute/path/to/hook", "--fixed-argument"]
```

`argv` is required when `enabled = true`; `argv[0]` must be an absolute executable
path. The command is started directly with no shell and with fixed arguments only.
Its environment is the fixed minimal `PATH` used by the engine, not the parent
environment. stdout and stderr are discarded. The normal per-process timeout is 5
seconds; shutdown also tries to stop an already-started process within a small bounded
wait, but failure to stop it is only logged.

The process receives one UTF-8 JSON line on stdin. The payload is encoded and checked
to be at most 4096 bytes before the process is started. Keys are limited to:

- `version` — currently `1`
- `kind` — `status`, `reset`, `burst`, or `credit`
- `key` — SHA-256 digest of the internal event key (never the raw key)
- optional `provider`, `window`, `status`, `resets_at`, `burst_exhausts_at`,
  `expires_at`

No whole card object, display name, error text, or reset-credit title is sent.
Example:

```json
{"version":1,"kind":"status","key":"<sha256-digest>","provider":"codex","window":"codex:weekly","status":"over"}
```

Delivery and concurrency are best-effort; hook commands must be idempotent and must
tolerate missing events. In one normally running engine the dispatcher executes hook
commands serially, so they do not overlap in normal operation. This is not a strict
distributed guarantee: overlapping `run` processes, a crashed parent, separate data
directories, or programs ignoring `hooks-execution.lock` can still overlap. The
inter-process lock is non-blocking; contention drops the event for that run rather
than queueing behind another process.

The first snapshot after engine start, after re-enabling hooks, or after any
configuration reload is a baseline: matching events present in it are recorded but
not executed. Detecting a configuration reload immediately invalidates old-generation
commands that have not started yet; already-running commands are left to their normal
timeout/shutdown boundary. Events may be dropped when the bounded queue is full, the
execution lock is contended, the ledger is unavailable, or the engine is closing. A
key evaluated or dropped in one run is not re-evaluated later in that run. After a
restart the current state becomes the new baseline, so missed events are not
backfilled. The engine records keys in the ledger before execution and does not retry
failed, timed-out, oversized, or dropped hooks.


## CLI

Unless specified otherwise, commands print JSON on stdout with `--json`, exit 0 on
success, and on failure exit non-zero with `{"error": "<日本語の短い説明>"}` on stdout.

- `quota-canvas doctor [--json] [--output PATH]` — reports locally available credential
  sources, saved fetch results, last-good data age, and active 429 backoff. It runs offline
  by default and reads engine state without changing it, fetching usage, or refreshing
  credentials. Older status files may lack `provider_fetches` and provide less detail.
  The report omits credential values, private URLs, local paths, raw error details, and
  configured local server names. Credential presence is null when unverified, including
  for local servers with no configured or stored key. `--json` prints the report to stdout.
  `--output PATH` creates a new JSON file and refuses to overwrite an existing file.
  Exit codes are 0 for a produced report even when providers failed, 1 for an output
  file error, and 2 for invalid configuration.

- `quota-canvas claude-statusline` — reads Claude Code status line JSON on stdin and
  keeps only the 5-hour and weekly `rate_limits`, the time received and a login
  fingerprint. The values are for reference display only (the input has no observation
  time or account name) and are not used for automatic routing. Prints nothing on stdout; a short result goes to stderr. Exit 0 for
  `saved` / `unchanged` / `stale` / `no-data`, otherwise 1 (including `other-login`).

- `quota-canvas detect --json` — which services are usable on this Mac (makes the usage
  request once per detected service to learn the plan and windows; no AI tokens used):

```json
[
  { "provider": "claude", "name": "Claude", "detected": true,
    "source": "Claude Code のログイン（キーチェーン）", "needs_key": false,
    "plan": "Max", "windows": [ {"key": "5h", "label": "5時間"}, {"key": "weekly", "label": "週間"} ],
    "error": null },
  { "provider": "glm", "name": "GLM (Z.ai)", "detected": false,
    "source": null, "needs_key": true, "plan": null, "windows": [], "error": "API キーが未設定" }
]
```

Full `detect` runs rewrite `detect-cache.json`. `quota-canvas detect --json --service
muse` detects only Muse, returns the same array format with one entry, and does not
rewrite the full detection cache. `--service` and `--cached` are mutually exclusive.
Muse detection reads its saved usage file and makes no network request. `quota-canvas detect --json
--cached` answers from that cache when it exists and is valid (only then does it
fall back to the same full detection, which writes the cache). The `--cached`
output is the envelope so callers can judge freshness:

```json
{ "cached_at": "2026-11-09T21:30:00+09:00",
  "fetched_from": "2026-11-09T21:29:55+09:00",
  "services": [ ...same entries as above... ] }
```

- `quota-canvas config --json` — effective config (defaults filled in), same shape as the
  TOML: `{"display": {...}, "layout": {"panels": [...]}, "desktop": {"columns": 3, "panels": [...]}, "poll": {...}, "history": {"retention_days": 35}, "pacing": {...}, "providers": {"claude": {"enabled": true, "windows": []}, ...}}`.
  `pacing` is always `{"early_tolerance", "end_tolerance"}` plus an optional `sleep` object
  (`{"start", "end", "skip", "advice"}`, absent when unset) — like `display.night`, unset
  sections are absent, so the app's copy-and-send-back round trip preserves keys it does
  not edit. `routing` additionally carries `worker_order` (array of worker names): JSON
  objects have no key order (the app's JSONSerialization reshuffles them), so the
  `[routing.workers]` order — which is the `routing line` display order — travels there too.
  With `[routing.models.*]`, `routing.models.<name>` always carries `enabled` (bool) beside
  `workers` / `roles` / `invoke` / `edit` / `note`, and `routing.model_order` carries the
  display order; `config --set-json` / `--apply-json` read `enabled` back the same way. The app's
  model rows edit `roles` (implement / review checkboxes; `consult` is kept; the last role cannot be
  removed — turn the model off with `enabled` instead) and `enabled`, and keep every other key.
- `quota-canvas config --set-json` — reads a full config object (same shape) on stdin,
  validates it, writes `~/.config/quota-canvas/config.toml`. The running engine watches the
  file's mtime once a second and picks it up within 1–2 seconds (redraw only, no refetch).
  Prints the effective config back. `routing.workers` may also arrive as an array of
  `{"name": …, "windows": […]}` objects (the app's form: an array keeps the order that
  JSON objects cannot), and dict-form `workers` are reordered by `worker_order` when
  present; the TOML is written in that order.
- `quota-canvas config --apply-json` — reads `{"original": {...}, "edited": {...}}` on
  stdin. Under the same inter-process lock used by config writers, it reads the latest
  effective config, recursively applies only differences, validates and atomically saves
  it, and returns the effective JSON. Missing keys represent deletions; `null` remains a
  value; arrays are replaced as a unit. Concurrent edits of the same value are resolved
  by the later save. `--set-json` remains a whole-config replacement. Manual writers that
  do not use this lock are not serialized. Unknown TOML keys retain their existing
  warning/ignore behavior. If a save would discard unknown keys or comments, it returns
  `{"error": "...", "code": "config_loss", "lost": {"unknown_keys": [...], "comment_lines": N}, "source_hash": "..."}`
  without writing. The response also contains `source_hash`, the SHA-256 of the original
  file bytes. Retry with `--accept-loss=<source_hash>` to accept only that exact version;
  a changed file returns a new `config_loss` response. The legacy `--accept-loss` without
  a value still accepts the current file. An accepted save atomically saves the original
  as `config.toml.bak-YYYYmmdd-HHMMSS`, adding a sequence number on collisions.
  The five newest matching backups are retained; existing `config.toml.bak` files are untouched.
  The successful JSON includes `_backup_path` with `~` for home.
- `quota-canvas notifications-plan` — reads `{previous, current, now, notified}` JSON on
  stdin; `previous` is null or the prior status object, `current` is the current status,
  `now` is a Unix timestamp in seconds (or an ISO 8601 timestamp), and `notified` is an
  array of acknowledged keys. Optional `settings` may override notification settings;
  otherwise the config file is read, and an invalid config only produces a stderr warning
  while defaults are used. Returns
  `{"candidates": [...]}` with stable `key` and `kind`: `status`, `reset`, and `burst`
  carry `card`; `credit` carries `provider`, `name`, and `expires_at`; `relogin` carries
  provider identity only (never the error text); `leftover` carries `provider`, `name`,
  `window_id`, `window_label`, `projected_leftover`, and `resets_at`. Automatic token/login
  refresh failures stay `transient` in the fetch diagnostics. After 15 minutes from
  `auto_refresh_started_at`, the planner can emit one relogin candidate per `failed_at`
  episode. Leftover candidates require a visible, non-stale window of at least one day,
  a reset within 24 hours, and a projected leftover at or above the configured threshold
  (20% by default). Short-term windows of a provider that has a 30-day window (the base
  quota above) are not leftover candidates; only the 30-day window is. The planner excludes
  extra API-key accounts from all six kinds.
  External hooks support `status`, `reset`, `burst`, and `credit`.
  This command has
  no notification or state side effects. The app processes snapshots in order, formats and
  delivers candidates through the OS, and records keys according to delivery acceptance;
  when notifications are disabled it records candidates without delivery. When notification
  permission is missing (not yet granted or denied), it likewise records candidates without
  delivery and drops pending undelivered candidates, so granting permission later does not
  replay old transitions. Initial card
  transitions are not notified. Expiring reset credits, relogin, and leftover candidates
  can be notified on the first read.
  If planning or candidate decoding fails, the app retains that snapshot and later snapshots
  in order and stops the drain; the next normal status read starts a retry. Planning errors
  clear on successful planning, while a delivery error remains until that key is accepted.
- `quota-canvas refresh [--json]` — creates `refresh-request` (above) and exits; it does
  not check whether the engine is running. With `--json` it prints `{"requested": true}`.
- `quota-canvas pick [--json]` — which service to use right now, as one line (the same
  text as status.json's `recommendation.text`). Reads status.json; when it is missing or
  older than 20 minutes, the CLI fetches usage once and computes the recommendation
  itself (it never sends to the screen and never writes status.json). With `--json` it
  prints the recommendation object as-is, or `{"recommendation": null}` when nothing is
  usable.
- `quota-canvas export [--format json|csv] [--output PATH]` — writes the saved
  `history.jsonl` / `periods.jsonl` content as JSON (default) or one CSV (a `kind` column
  separates `sample` and `period` rows; commas, quotes and newlines inside a value are
  escaped per RFC 4180, so one record stays one row). The format defaults from `--output`'s `.csv` suffix. Without
  `--output` it prints to stdout. It only reads the saved files — it never fetches — and
  never rewrites them: `--output` pointing at `history.jsonl` or `periods.jsonl` itself is
  refused with exit 1. A history file that exists but cannot be read exits 1 with a
  message on stderr instead of succeeding with empty output; a missing file is an empty
  export with exit 0.
- `quota-canvas summary [--days N] [--json] [--output PATH]` — per window summary of the
  saved history for the last N days (1–366, default 7; anything else exits 2): latest
  used %, change inside the range, average pace per day of the current period, previous
  period's final used %, reset time and time left, sample counts. Arithmetic on stored
  samples only; no prediction and no fetch. `--json` returns
  `{"generated_at", "days", "retention_days", "windows": [...]}`. Read failures behave as
  for `export`.
- `quota-canvas set-key <provider>` — reads an API key from stdin (no echo, no argv, so it
  never shows in `ps`) and stores it in the login Keychain, service `quota-canvas`, account
  `<provider>`. `quota-canvas set-key <provider> --delete` removes it. Only for services
  with `needs_key: true`. With `--json` it prints `{"provider": "<p>", "stored": true}`
  (or `"deleted": true`).
- `quota-canvas muse-action-id [--refresh]` — prints the resolved Muse Action ID on one
  line (from the `muse-action.json` cache, or re-resolved from the static JS bundles when
  there is none or `--refresh` is given). Exits 1 with a short `{"error": ...}` on failure.
- `quota-canvas muse-ingest --status N` — reads the Server Action response body from stdin
  (max 1 MB) and writes `{fetched_at, status, result}` to `muse-usage.json` in the data
  directory (atomically; the raw body and cookies are never stored). `result` is a parsed
  secret-free object on a 200 with a success line, `"logged_out"` on 401/403, and
  `"error"` otherwise. `quota-canvas muse-ingest --clear` deletes the file.

- `quota-canvas routing line [--json]` — the routing verdict as one line, e.g.
  `quota: glm=go(89%,~23:07) … (21:30時点)` (same format as `~/.claude/bin/quota-gate
  line`). Reads status.json only — it never fetches from the services — and always exits
  0, even when status.json is stale (prints a `quota: stale（…）` line) or the judgment
  fails (one stderr line). With `--json`, a successful judgment is
  `{"at": ..., "reset_credits": {...}, "holds": {...}, "workers": [...]}` (no `line`);
  stale status returns `{"state": "stale", "detail": "missing|old|broken|unreadable"}`;
  if monitor-only workers exist, `workers` also contains their `stop` / `disabled` results.
  With `[routing.models.*]`, the text output adds the model ledger after the first line
  (`models:` header, one `- name: verdict[worker=verdict…] …` line per model, and a
  `review:` line that warns when no model with the `review` role is usable); nothing is
  added when the first line would be empty. `--json` is unchanged.
  Silent and exits 0 when `routing.enabled = false`.
- `quota-canvas routing check <name> [--json]` — for a SessionStart hook (10 s budget):
  `stop` → one stderr line, exit 3; `reserve` → one stderr note, exit 0; `unknown` → one
  stderr line (「判定できないためそのまま続行」), exit 0; `go`/`boost` → silent, exit 0.
  A name is valid when it is one of `KNOWN_PROVIDERS` (claude / codex / glm / grok /
  gemini / opencode / devin / muse / opendesign / commandcode / vercel / fireworks),
  a `[routing.workers]` key or a `[routing.models]` key (the model's verdict is
  the worst of its workers; a worker name wins on collision) — anything else exits 2, regardless of what
  status.json contains. A `[routing.models]` key with `enabled = false` (and no colliding worker / provider name)
  exits 3 without reading status.json — one stderr line, or with `--json` a `stop` / `model_disabled` verdict;
  `QUOTA_GATE_FORCE=1` still bypasses it. A valid name whose windows are absent from status.json (or when
  status.json is missing / too old / unreadable) is `unknown` with exit 0; with `--json`
  the reason distinguishes `missing` (no windows) from `missing_status` / `stale` /
  `broken` (the status.json itself). Monitor-only workers return `stop` / `disabled`
  even if status is missing or stale. Silent exit 0 when `routing.enabled = false`, and
  `QUOTA_GATE_FORCE=1` forces silent exit 0 (skips the gate). `--status PATH` /
  `QUOTA_STATUS_PATH` and `--fallback-status PATH` / `QUOTA_STATUS_FALLBACK` choose the
  status.json (the fallback is used when the primary is missing or older than
  `routing.stale_minutes`).
- `quota-canvas routing burn [name on|off [--until HH:MM|ISO]]` — burn mode: while active
  (until the specified time, or by default the next observed reset), that worker's `reserve`/`go`/`boost` counts as
  `boost` (display and judgment; `stop`/`unknown` stay). `stop`/`unknown` are never
  lifted. State lives in `~/Library/Application Support/quota-canvas/routing-burn.json`;
  If the reset time is unknown, `until` is `"until_reset"`, retained until manually cleared
  or a reset is observed. A measured reset moving over 30 minutes past the stored
  deadline also clears the mode automatically. Expired entries are purged on write. `quota-canvas routing burn` lists active entries.
  `burn NAME on` also clears monitor-only mode for that worker.
  With `--json`, both the list and `on|off` print the active entries after the operation
  as `{"burn": [{"name": "codex", "until": "2026-10-24T23:59:00+09:00"}, …]}` (name
  order); on failure it exits 2 with `{"error": …}` on stdout. Without `--json` the
  output is unchanged.
- `quota-canvas routing mode [NAME [standard|burn|off] [--until HH:MM|ISO]] [--json]`
  lists configured (or default) workers plus names in the mode stores. Setting `standard`
  clears both states, `burn` clears monitor-only and sets the burn deadline (default next reset, or `"until_reset"` if unknown), and `off` clears burn and keeps monitoring without routing until cleared.
  Monitor-only names are stored as a JSON list in `routing-off.json` alongside
  `routing-burn.json` in the platform data directory, with atomic writes. `--until` is
  valid only for burn. `--json` returns `{"modes": [{"name": "codex", "mode": "burn",
  "until": "2026-10-24T23:59:00+09:00"}, {"name": "grok", "mode": "off", "until": null}]}`;
  standard entries also appear. After a setting change the response is the new list.
  Without `--json`, each worker is printed on a separate line in name order as
  `name: standard`, `name: off`, or `name: burn (~ISO)` after the operation. Balance-only
  providers (OpenRouter, DeepSeek and Kimi) are excluded from the list and cannot be set
  to `burn` or `off` through this command. Workers whose data comes only from providers
  that cannot be used for coding (`gate.AUTO_MONITOR_PROVIDERS`, currently Muse) are
  monitor-only automatically: they are listed as `"mode": "off"` with `"auto": true`
  (the key is omitted for other entries), their `evaluate` verdict is `stop` / `disabled`,
  and changing them through this command exits 2 with an error (the app shows a fixed
  note instead of the mode picker). Gemini workers follow the usual quota and
  pacing rules and support all three modes.
- `quota-canvas routing hook [--event NAME]` — one line of JSON for the SessionStart hook
  of the bundled plugin (`plugins/quota-canvas-routing/`):
  `{"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "…"}}`
  (`--event` renames `hookEventName`, default `SessionStart`). `additionalContext` is the
  same one-line verdict `routing line` prints plus short routing rules in the display
  language; when status.json is missing/too old/unreadable it is only the same
  `quota: stale（…）` line, with monitor-only stop entries appended when present. Same read path and options as `routing line` (`--status`,
  `--fallback-status`, `QUOTA_STATUS_PATH`, `QUOTA_STATUS_FALLBACK`); never fetches from
  the services. It always exits 0 and prints nothing on stdout when
  `routing.enabled = false`, when there is no worker to judge, when the config cannot be
  read, and when the judgment throws (fail-open, so a broken engine never blocks the
  session from starting). Worker names shown in the line are restricted to
  `^[A-Za-z0-9._-]{1,40}$` (default workers take their names from status.json's
  `windows[].provider`, so anything else is dropped there and in the hook).


Notes on `detect --json`: `detected: true` means the credentials exist. It then makes the
usage request once; if that request fails, `plan`/`windows` stay empty and `error` carries
the short reason (e.g. `"HTTP 429"`). The `key` values in `windows[]` are exactly what the
app may put into `providers.<p>.windows` (empty list = show every window).

OpenCode Go (`opencode`) reads Keychain `quota-canvas/opencode` (saved with
`set-key opencode`), then `OPENCODE_API_KEY`, then the `opencode-go` entry's `key` in
`~/.local/share/opencode/auth.json`. Its windows are `opencode:5h` (5-hour rolling),
`opencode:weekly` (7 days), and `opencode:30d` (30 days); a 401/403 means the key is
invalid or the account has no OpenCode Go subscription (check the key and the account's
OpenCode Go subscription). The routing-only window `opencode:free` reads
`~/.claude/run/opencode-free-exhausted` (override
`QUOTA_CANVAS_OPENCODE_FREE_EXHAUSTED_FILE`): 100% with that reset time while the epoch
is in the future, otherwise 0% with no reset, so a worker bound only to it is still
judged normally.

Devin (`devin`, the same quota as Windsurf) reads Keychain `quota-canvas/devin` (saved
with `set-key devin`), then `windsurf_api_key` in the Devin CLI login at
`~/.local/share/devin/credentials.toml` (using the host of its `api_server_url` only when it is
`https://` on codeium.com, windsurf.com, or devin.ai or their subdomains), then the `windsurfAuthStatus` entry's `apiKey` in the Devin desktop app's
`state.vscdb`. Its windows are `devin:1d` (daily) and `devin:weekly` (7 days);
`hideDailyQuota` / `hideWeeklyQuota` hides the corresponding window, and an optional
`overageBalanceMicros` is shown as the extra usage balance (USD). A 401/403 means the key
is invalid (check that the key belongs to a Devin account). The routing-only window
`devin:free` reads `~/.claude/run/devin-ratelimit` (override
`QUOTA_CANVAS_DEVIN_FREE_LIMIT_FILE`): 100% with that reset time while the epoch is in
the future (stop), otherwise 0% with no reset (normal judgment).

Claude (`claude`) reads the OAuth usage response's normal `5h` and `weekly` windows. When the `seven_day` key itself is absent, `seven_day_oauth_apps` is used only as the fallback value for the same `weekly` window; it is not exposed as a separate OAuth Apps window. Model-specific weekly windows (`weekly_opus`, `weekly_sonnet`, and scoped `weekly_<model>` entries) are independent windows and remain routing/recommendation inputs because exhausting them can stop Claude use. `weekly_routines` is still shown on the card and in status/history, but it is display-only for automatic decisions: default workers, wildcard worker patterns, and `recommend` ignore it because Routines quota is not Claude Code coding quota; an exact `claude:weekly_routines` entry in `[routing.workers]` still uses it. `extra_usage` is shown as the monthly extra-use balance and usable Cloud credits as a USD balance when present; reset credits come from unexpired, unpaused grants.

Codex (`codex`) reads `auth.json` in `$CODEX_HOME` (default `~/.codex`) via the
same OAuth API as before. While the engine runs with `token_refresh = "cli"`, a
missing credential still counts as detected when the `codex` CLI is found,
because the usage can come from `codex app-server` instead (see the config
table).

GLM (`glm`) reads the `TOKENS_LIMIT` and `CREDIT_LIMIT` entries of the Z.ai
monitor response as Coding Plan windows, and the `TIME_LIMIT` entry as the MCP
time limit. MCP is a separate limit, not a breakdown of the Coding Plan usage,
so its window (`mcp_*`) is attached as a sub-window of the longest Coding Plan
window (`part_of`) for the information line only: it is never used to paint a
segment of the parent bar, and the window picker, routing, history and main-window
choice stay as before. When no Coding Plan window exists, the MCP window stands
alone. The remaining `CREDIT_LIMIT` count is shown as a balance
(`currency: "CREDITS"`, `text` like `120 / 500`), not as a window or money. A 200
response with no readable window, balance or reset credit counts as a failed
fetch, while a response with only a balance or only reset credits is a success.

Grok (`grok`) treats a missing `creditUsagePercent` as 0% only when the product
breakdown reports no usage (a reset just happened). If the breakdown already
reports usage while the overall percentage is missing, the main window is
unreadable: no 0% window is invented and the fetch counts as failed (last good
data is kept).

Gemini (`gemini`) runs `agy --version` first and skips the usage request when the
version is below 1.1.11 or cannot be parsed (older versions may turn the
slash-command argument into a model prompt). It runs `agy usage --json` on 1.5.22
or later, otherwise `agy -p "/usage" --output-format json --print-timeout 90s`,
with a temporary directory holding failing `open` / `xdg-open` stubs first on
`PATH` (and as `BROWSER`), so a logged-out CLI cannot open a browser; the child
process group is stopped before the stubs are removed.

Kimi Code (`kimicode`) is disabled by default and separate from Kimi (Moonshot
balance). It uses its own key (Keychain `quota-canvas/kimicode`, then
`KIMI_CODE_API_KEY`). The current plan has `kimicode:5h` and `kimicode:monthly`, a
pool shared across the membership whose length follows the calendar month;
`kimicode:weekly` appears only when the API returns it (for example in the older
response format). `monthly_code` is a breakdown of the monthly window when reported.
Kimi Code is not part of the “use now” recommendation.

Reading safeguards: invalid GLM reset times, and 5-hour resets too far in the
future, are omitted. A sudden drop of the Codex weekly usage to near zero before
its reset is reported as a transient error until a second measurement confirms it.
Last good data is not carried over to a different account.

Fallbacks: Grok may run `grok usage --json` once when its billing response cannot
be used (explicit `token_refresh = "cli"`, Grok CLI 2.x only). Claude may open the CLI's
`/usage` in a PTY only when the usage API responds with inconsistent data and
`token_refresh` is `"cli"` or `"exec"`; network failures, HTTP 429 and 5xx never
start it, and `"off"` starts nothing. Claude status line values are for reference
display only and are not used for automatic routing.

Muse (`muse`, Meta's chatbot at https://muse.ai) needs the menu bar app: the
engine's urllib POST to the `fetchSubscriptionAction` Next.js Server Action is
blocked (HTTP 403 bot protection), so the app runs the same `fetch` inside its
dedicated in-app WebKit session (a persistent `WKWebsiteDataStore` where the user
logs in via Settings → サービス →「muse.ai にログイン」) every 5 minutes and pipes
`{status, body}` to `muse-ingest`, which stores `muse-usage.json` (see above).
`fetch` only reads that file (no network); a missing file asks to log in,
`logged_out` asks to log in again, and data older than 20 minutes counts as a
failed fetch (last-good/stale display). The Action ID for the POST comes from
`muse-action-id` (cached in `muse-action.json` with `verified`/`resolved_at`;
it collects the chunks the page loads first (link `rel=preload` /
`modulepreload`, `script src`) ahead of the other references and fetches them
8 at a time, stopping as soon as the ID is found; a 429 still fails the
resolution as before, but IDs already fetched in the same batch are not
discarded. `--refresh` re-resolves once when the POST returns
a 4xx other than 401/403/429, e.g. 404 or 409, since a stale ID after a muse.ai
deploy is not always 404; after a refresh that did not help, the app waits an
hour before refreshing again and stores the last reply it got). Its window
is `muse:weekly` (7 days);
top-up tokens are reported as a `balances` entry (`currency: "TOKENS"`,
`amount`: remaining percent, `text`: the display string like `残り 70%`)
rather than a window or a money amount — the raw token count is not reported
because it does not match the service's own labels. `needs_key` is false; there
is no `set-key muse`/`MUSE_COOKIE` path anymore (a stale Keychain entry is
simply ignored, and `set-key muse --delete` still removes it).

OpenDesign (`opendesign`) reads the official vela CLI login: `VELA_CONTROL_KEY`
first (using `VELA_API_URL` or the default `https://amr-api.open-design.ai`),
then `controlKey` in `{AMR_HOME or ~/.amr}/config.json` — the profile is
`AMR_PROFILE`, else `"prod"`, else the only entry; `apiUrl` must be `https`.
It GETs `{apiUrl}/api/v1/workspaces/current` for the `workspaceId`, then
`{apiUrl}/api/v1/workspaces/{id}/billing/snapshot`, whose `designPlanWindows`
kinds `5h` / `7d` map to `opendesign:5h` (5 hours) and `opendesign:weekly`
(7 days) with `used = (limitCredits - remainingCredits) / limitCredits`;
`plan.tier` names the plan and an optional `wallet.balanceUsd` shows as the
balance (USD). A 401/403 means the login expired (`vela login` again).

Command Code (`commandcode`, `needs_key = true`) reads Keychain
`quota-canvas/commandcode`, then `COMMANDCODE_API_KEY`, then `apiKey` in the
`cmd login` credentials (`~/.commandcode/auth.json`). It GETs
`https://api.commandcode.ai/alpha/whoami?limits=1` (for `org.id`; individuals have
none), `/alpha/billing/credits` and `/alpha/billing/subscriptions` (both with
`?orgId=` for an organization) — the unofficial endpoints behind the CLI's
`/usage`. `credits.windowLimits.fiveHour` / `weekly` (`{used, cap, resetAt}`, in
dollar credits; skipped when `limited` is false) map to `commandcode:5h` and
`commandcode:weekly`; `resetAt` is 0 until the window opens, which gives no reset
time. `commandcode:30d` is the monthly credit pool, only when the subscription
is `active` and its `planId` is known: `used = (pool - remaining) / pool` with
`pool = max(plan credits, monthlyCredits) + purchasedCredits + freeCredits` and
the reset at `currentPeriodEnd`. Purchased + free credits show as a USD
balance; `planId` names the plan (e.g. "Command Code GOAT"). whoami and
subscriptions are optional (their failure drops only the org id / the monthly
window). When `subscriptions` fails temporarily (no response, malformed, or
`success: false`), the engine reuses the last subscription it read in this
process only for the same API key and org, and only while that billing period
has already started and has not ended, so the monthly window survives; it does
not reuse it for an empty answer (a cancelled plan) or after a 401/403 (the
cached subscription is cleared and the login error is reported). A 401/403 means
the login expired (`cmd login` again).

### Additional API key accounts

The engine accepts `[providers.<provider>.accounts.<name>]` for `glm`,
`opendesign`, `commandcode`, `opencode`, `devin`, `openrouter`, `deepseek`,
and `kimi`. Account names use 1–40 lowercase ASCII letters, digits, underscores,
or hyphens, start with a letter or digit, and reserve `default`. Each entry has
its own `enabled` flag (default `true`) and `windows` display list (empty =
all). An enabled extra account still fetches when its base provider is disabled,
for example with `enabled = false` in `[providers.glm]`.

The provider ID is `<provider>@<name>` and the window ID is
`<provider>@<name>:<window>`. Use `quota-canvas set-key glm@work` to store a key
for `[providers.glm.accounts.work]`. The engine reads that exact Keychain item,
reports quotas separately, and does not select or inject credentials into
workers. The CLI exposes the extra-account data. On TURZX, add the ID to
`layout.panels` to display it. The menu bar does not display it. Routing
requires an explicit account ID in `[routing.workers]`,
such as `glm-work = ["glm@work:*"]`.

## Config keys the app edits

| key | type | UI |
|---|---|---|
| `display.paused` | bool | menu: 一時停止 / 再開 (engine stops sending frames, frees the screen) |
| `display.gauge` | `"remaining"` \| `"used"` | 表示: 残量で表示（Codex 方式）/ 使用量で表示（Claude 方式） |
| `display.percent_colors` | bool（既定 `true`） | 表示: 利用状況に合わせて % の文字色を変える（オフで全部白） |
| `display.separator` | string（5 文字まで、既定 `""`） | 表示: 区切り文字 picker。`""` = 表示言語の既定（日本語「／」、英語「 · 」）。TURZX 画面の文言の ` · ` を置き換える（status.json の文言は ` · ` のまま） |
| `display.language` | `"auto"` \| `"ja"` \| `"en"`, default `"auto"` | 表示: language picker. `"auto"` follows the macOS language setting |
| `display.week_start` | `"sunday"` \| `"monday"`, default `"sunday"` | 表示: 週の始まり picker（日曜 / 月曜）。カレンダーパネル (`layout.panels` の `main = "calendar"`) の週の先頭列 |
| `display.brightness` | 0–100 | 表示: slider |
| `display.night` | `{start, end, brightness}` or absent | 表示: 夜間は暗くする toggle + times + slider |
| `display.sleep_with_mac` | bool, default `true` | 表示: Mac のスリープに合わせる toggle。Mac がスリープしたら黒 1 枚 + 明るさ 0 で画面を消灯し、復帰したら明るさと表示を戻す |
| `service_status.enabled` | bool（既定 `true`） | — (engine only; UI なし。`config.toml` に直接書く)。公式 status 源（Claude / OpenAI(Codex) / Gemini）の障害情報を画面のサービス名の横の小さな印と status.json の `service_status` に添える（情報提供だけ。routing / gate の判定は変えない）。`false` で取得も表示もしない。30 分ごと、失敗時は 5 分後に取り直す |
| `layout.panels` | array of `{main, subs, size}`, `[]` = auto placement | 表示: 配置エディタ (placement). `main` = window id (`"claude:weekly"`) or provider id (`"gemini"`, engine picks the service's best window / shows a balance-only or error slot) or `"calendar"`（今日の属する月のカレンダーパネル。small/large とも可・サブなし（`subs` は無視）、印は ≥ 1 日の窓のリセット日、週の始まりは `display.week_start`）or `"local:<name>"`（ローカル LLM サーバー 1 枚、small/large とも可・サブなし）or `""` (small のみ可: その段は空き枠になり位置を保つ); `subs` = sub window ids (large panels only, ≤ 3). キー省略または `null` = 自動（主枠と同じサービスの残りの窓、最大 3、ほかのパネルで使った窓は除く。small パネルとローカル・カレンダーはサブなし）、`[]` = 明示的にサブなし。status.json の `layout[].subs` は解決後の配列; `size` = `"large"` \| `"small"`; optional `second_bar` (bool, small only; key absent or `null` = auto: shown for OpenCode Go / OpenDesign Go / Gemini / Devin / Kimi Code / Vercel Token Pass / Fireworks Nexus, `true` = show, `false` = hide) draws a second thin bar under the small panel. Optional `second_window` selects a window of the same service; absent, null or empty selects automatically. status.json `layout[]` carries `second_bar` only when it is set explicitly. Columns are assembled in panel order — 1 `large` or 2 consecutive `small`s per column, at most 5 columns (all-small = up to 10 panels); the engine rejects more with `config --set-json`. status.json の `layout[]` は同じ順序なので、同じ規則 (`render.group_columns`) で列構成を復元できる |
| `providers.<p>.enabled` | bool | サービス: toggle per detected service |
| `providers.kimicode.region` | `"international"` \| `"china"`, default `"international"` | サービス: Kimi Code の接続先（`api.kimi.ai` / `api.kimi.com`） |
| `providers.claude.token_refresh` | `"cli"` \| `"exec"` \| `"off"`, default `"cli"` | Claude の OAuth トークンの自動更新（`run` のあいだだけ動作し、通常は 30 分に 1 回まで。更新されずに終わったときだけ短い再試行をし、成功したら反映要求を出して 1 秒以内に取り直す）。`"cli"` = 期限切れ間近 / HTTP 401/403 で `claude` の対話画面を PTY で短く開き `/status` を送る（終了時には Escape と `/exit` も送る）。モデルへは質問せず利用枠を使わない。PTY を使えない・画面が信頼などの確認を求める・入力欄を確認できないときは、Enter で許可せず閉じて更新失敗にする（`claude -p` には切り替えない。ただし `/status` 送信後に `expiresAt` が進んでいれば成功）。`"exec"` = 明示したときだけ従来の `claude -p` を軽く 1 回実行し、利用枠をわずかに使う。`"off"` = 自動更新しない（401/403 は「トークン期限切れ（claude を一度起動してください）」のエラー表示） |
| `providers.codex.token_refresh` | `"cli"` \| `"exec"` \| `"off"`, default `"cli"` | — (engine only; UI なし。`config.toml` に直接書く)。Codex の認証更新（`run` のあいだだけ動作）。`"cli"` = 認証情報が無いとき / HTTP 401/403 で `codex app-server` を起動し、`account/read`（必要ならトークン更新を要求。要求は 30 分に 1 回まで）と `account/rateLimits/read` だけを使う。モデルを呼ばず、その応答から利用枠も組み立てる。`"exec"` = 明示したときだけ従来の `codex exec … ok`（利用枠をわずかに使い、30 分に 1 回まで）。`"off"` = 起動しない（401/403 は HTTP エラーのまま。キー省略時は既定の `"cli"`） |
| `providers.grok.token_refresh` | `"cli"` \| `"off"`, default `"cli"` | — (engine only; UI なし)。Grok のログイン更新。`"cli"` = 期限切れ / HTTP 401/403 で `grok models`（モデルを呼ばない）を 1 回実行する。`"off"` = 起動しない |
| `providers.gemini.token_refresh` | 受け付けるが使わない | — (engine only; UI なし)。旧設定との互換用。トークンは `agy` 自身が更新する |
| `providers.<p>.windows` | list of window keys, `[]` = all | サービス: checkbox per window the service reports. A service with 2+ windows keeps its last checked window (unchecking it would save `[]` = all); the UI tells the user to turn the service off to hide every window |
| `providers.<p>.color` | `"#RRGGBB"` or absent | サービス: theme color picker (bar fill + name dot). Absent = engine default brand color |
| `hooks.enabled` | bool（既定 `false`） | — (engine only; UI なし)。外部イベントフック。true なら `hooks.argv` が必須 |
| `hooks.events` | `status` / `reset` / `burst` / `credit` の配列（既定 4 種すべて） | — (engine only; UI なし)。外部フックへ出すイベント種別 |
| `hooks.argv` | 文字列配列。`argv[0]` は実行ファイルの絶対パス | — (engine only; UI なし)。shell なし固定引数で起動する外部フック |
| `routing.enabled` | bool（既定 `false`） | 振り分け: 「AI ワーカーの振り分け判定を使う」トグル。true で `routing line|check|hook` が判定を出し、status.json に `"routing"` が現れる |
| `routing.floor_percent` | 0–100（既定 5） | 振り分け: 「止める下限（残り %）」Stepper。floor 適用中に残りがこれ未満のワーカーは stop |
| `routing.use_credits` | provider 名の配列（既定 `[]`） | 振り分け: 「Codex の上限到達後もクレジットを使う（有料）」トグル（`"codex"` の有無）。上限到達でもクレジット残高があれば stop ではなく go（`reason: "credits"`） |
| `routing.floor_hours` | number ≥ 0（既定 24） | 長い窓の floor を適用する残り時間の下限（時間）。0 なら常に適用 |
| `pacing.early_tolerance` / `pacing.end_tolerance` | 0–100（既定 10 / 2、end ≤ early） | 予測使い残しの許容幅。旧 `tight` / `on_track` は読み込むが判定には使わない |
| `history.retention_days` | 1–366（既定 35） | 使用率の履歴 (`history.jsonl`) を残す日数。長くすると週次・月次の傾向が見られる。短くすると次の整理で古い行が消え、延ばしても既存の履歴は書き換えない。`run` 中の変更は自動で読み直され、次の整理から新しい日数になる |
| `routing.long_over_margin_minutes` | number ≥ 0（既定 120） | 24 時間以上の窓でリセット前に尽きる予測を go とする猶予（分）。floor は優先 |
| `routing.short_over_margin_minutes` | number > 0 or `null`（既定 `null`） | 短い窓の終盤の猶予（分）。`null` は窓の長さの 10% |
| `routing.stale_minutes` | 1 以上（既定 20） | 振り分け: 「古いとみなす（分）」Stepper。fetched_at がこれより古い窓を含むワーカーは stale |
| `routing.workers` | ワーカー名 → 窓 id 配列（`config --set-json` は `[{"name", "windows"}]` の配列も可、`worker_order` でも順指定可）、空 = サービスごとの既定 | 振り分け: ワーカーエディタ（名前 + 窓 id のカンマ区切り、上下ボタンで並べ替え、「既定に戻す（サービスごと）」で空にする）。名前は `^[A-Za-z0-9._-]{1,40}$` |
| `routing.models` | モデル名 → `{workers, roles, invoke?, edit?, note?, enabled?}`（TOML と同じ形。`config --json` は `model_order` も返す） | 振り分け: モデル台帳（`routing line` の `models:` 行と review 候補）。`enabled = false`（既定 `true`）のモデルは台帳・review 候補から除外し、`routing check` は判定を見ずに exit 3。`config --set-json` の往復でも保持される |
| `providers.local` | `{<名前>: {enabled, base_url, capacity, label?, engine, metrics_path?, running_metric?, waiting_metric?, api_key_env?, timeout?, color?}}`（TOML と同じ形。config JSON に載る） | 配置: 主枠の候補に `local:<名前>`（表示名は `label`、無ければ名前）が出る。サブ窓の候補には出ない（窓を持たないカード 1 枚のため）。編集 UI は持たない。ローカル LLM サーバー（OpenAI 互換、Prometheus `/metrics`）の並列枠。`local:<名前>` の窓 id で routing.workers に結べる。未知のキーが保存時に消える場合は `config_loss` で警告し、了承時は元ファイルを控えに残す |

Strings the engine returns or draws — `advice`, `status_label`, `label`, `error`
(in status.json and CLI `{"error"}`), panel text — are in the language chosen by
`display.language` (`"auto"` = follow the Mac's language, Japanese or English).

## Desktop overlay frames

The `[layout]` panels and `frame.png` remain dedicated to the 1920×462
external display. `[desktop]` has `columns` (1–6, default 3) and optional
`[[desktop.panels]]` supports `size` values `large` (default), `small`, and
`slim`. Each panel occupies one cell, including empty panels (`main = ""`),
with at most 30 cells. `subs` is only valid on large panels; `second_bar` and
`second_window` are only valid on small panels. The external display still accepts
only large and small panels, and only small panels may be empty there.
Rows fit their tallest card: large is 402 px, small is 193 px, and slim is
104 px. A slim calendar uses the small calendar's 193 px height. Empty-only
rows are 193 px high. Automatic placement puts services with additional windows,
reset credits, or balances first as large cards, followed by single-window
services as small cards, preserving the relative order within each group.
`status.json` exposes the resolved `desktop_layout` and `desktop_columns` separately
from the external display's `layout`.

The app writes `desktop-request.json` atomically beside `frame.png` with
`{"pixel_width": N}` for the overlay's actual width in display pixels. The engine
always writes `desktop.png` atomically on a normal frame update. A valid request
sets its target width, bounded so that neither image dimension exceeds 3840 pixels;
missing, invalid, or expired requests use the default grid size. Requests expire
after 24 hours. Paused or sleeping frames remain unchanged until the next normal redraw.
