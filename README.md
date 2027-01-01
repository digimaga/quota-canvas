# quota-canvas

English | [日本語](README.ja.md)

A macOS menu bar app that shows remaining quota and usage pace for Claude, Codex, GLM, Grok, Gemini, OpenRouter, DeepSeek, Kimi, Kimi Code, OpenCode Go, Devin, Muse, OpenDesign, Command Code, Vercel Token Pass, and Fireworks Nexus on your desktop, in the menu bar, or on an optional TURZX 9.2" USB screen.

![QuotaCanvas panel embedded in the macOS desktop](docs/images/desktop-ja.png)

Embedded in the desktop like wallpaper — your icons stay on top, and windows cover it as usual.

## Features

- Embed the panel on the desktop: choose a display, one of eight positions, width, opacity, and whether it appears in front of or behind desktop icons.
- View recommendations, quota cards, and reset credits (Codex, and GLM Reset Cards) in the menu bar.
- Receive notifications about quota status, expired sign-in for configured credentials, and long windows projected to leave quota unused before reset.
- See usage pace, projected exhaustion, and history.
- Show an incident from the official status page (Claude, OpenAI/Codex, Gemini) as a small mark beside the service name — informational only, so routing and recommendations never change because of it.
- Place a calendar panel in the manual layout (markers on reset days of windows ≥ 1 day; week starts Sunday or Monday).
- Show a second thin bar in small two-row panels; the layout settings choose per panel whether it appears and which window it shows (auto picks a shorter window, or the shortest window of a day or more — such as weekly — when the main window is under a day). On by default for OpenCode Go, OpenDesign Go, Gemini, Devin, Kimi Code, Vercel Token Pass, and Fireworks Nexus; when it shows a longer window in a worse state, the card badge follows that window.
- Route AI workers using quota and pace information with Claude Code / Codex plugins (advanced).

## Supported services

| Service | Display | Authentication |
| --- | --- | --- |
| Claude | 5-hour, weekly, and model-specific weekly quota windows | Logged-in Claude Code credentials in Keychain |
| Codex | Quota windows and reset credits | Logged-in Codex CLI credentials |
| GLM | Token and credit quota windows, the MCP time limit, remaining credits, and Reset Cards | API key in Keychain or `ZAI_API_KEY` |
| Grok | Quota window and product breakdown | Logged-in Grok CLI credentials |
| Gemini | Antigravity weekly and 5-hour windows, any per-model weekly window the plan returns (e.g. Argon), and Claude / GPT through Antigravity | Antigravity CLI (`agy`) login |
| OpenRouter | API key quota window or usage / remaining limit, and account credits when available | API key in Keychain or `OPENROUTER_API_KEY` |
| DeepSeek | Account balance | API key in Keychain or `DEEPSEEK_API_KEY` |
| Kimi | Global USD account balance | Moonshot API key in Keychain or `MOONSHOT_API_KEY` |
| Kimi Code | 5-hour window and a monthly pool shared across the membership; weekly only when the API returns it (off by default) | Kimi Code API key in Keychain or `KIMI_CODE_API_KEY` |
| OpenCode Go | 5-hour, weekly, and 30-day usage windows | API key in Keychain, `OPENCODE_API_KEY`, or the opencode CLI login (`~/.local/share/opencode/auth.json`) |
| Devin | Daily and weekly usage windows, plus the extra usage balance when reported | API key in Keychain, the Devin CLI login (`~/.local/share/devin/credentials.toml`), or the Devin desktop app login (`state.vscdb`) |
| Muse | Weekly usage window and top-up token balance | muse.ai login inside the menu bar app (WebKit session; the app polls every 5 min) |
| OpenDesign | 5-hour and 7-day usage windows, plus the USD wallet balance when reported | OpenDesign CLI login (`vela login`, `~/.amr/config.json`) or `VELA_CONTROL_KEY` |
| Command Code | 5-hour, weekly, and monthly (billing-period credit pool) usage windows, plus purchased / free credits when present | API key in Keychain, `COMMANDCODE_API_KEY`, or the `cmd login` credentials (`~/.commandcode/auth.json`) |
| Vercel Token Pass | Monthly billing-period allowance and a 5-hour window on eligible plans | API key in Keychain or `AI_GATEWAY_API_KEY` |
| Fireworks Nexus | Monthly and 5-hour included usage | Nexus API key in Keychain or `FIREWORKS_API_KEY` |

OpenRouter, DeepSeek, Kimi, and Kimi Code follow public API specifications and have not been verified with real accounts. See [Credentials](#credentials) for details.

## Install from DMG

Requires Apple Silicon and macOS 14 or later. No Homebrew or Python installation is needed.

1. Download `QuotaCanvas-<version>.dmg` from the [latest release](https://github.com/digimaga/quota-canvas/releases/latest).
2. Open the DMG and drag QuotaCanvas.app onto the Applications folder next to it.
3. Open QuotaCanvas from Applications. The app is not notarized by Apple, so the first launch is blocked with a message such as "cannot verify the developer". Allow it as follows:
   - macOS 15 or later: open System Settings > Privacy & Security, scroll down, and click "Open Anyway" for QuotaCanvas.
   - macOS 14: right-click QuotaCanvas in Finder and choose Open.
4. A gauge icon appears in the menu bar. In Settings… > Services, choose the services to show and enter an API key for services that need one.
5. In Settings > Desktop, turn on "Show on desktop". If you do not use a TURZX screen, turn off "Use the TURZX screen" in Settings > Display. To use the optional screen, see [TURZX screen](#turzx-screen-optional).

To update, drag the QuotaCanvas.app from the new DMG to Applications and replace the old one.

In Display settings, control the bundled background engine and TURZX screen. If a repository LaunchAgent exists, the bundled engine will not start automatically.

To build the DMG, install Swift Command Line Tools, then run `cd app && ./scripts/build.sh && ./scripts/make-dmg.sh`. The output is in `app/build/`. For a development build without the engine, use `./scripts/build.sh --no-engine`.

To uninstall, turn off “Run the engine in the background” in settings before deleting the app. If the app was deleted first, use `launchctl bootout` on each label in `~/Library/LaunchAgents/com.digimaga.quota-canvas.app*.plist`, then delete those plists.

### What's new in v0.5.2

- Added Vercel Token Pass (monthly billing-period allowance and 5-hour window) and Fireworks Nexus (monthly and 5-hour included usage) quota tracking and routing support.
- Added Kimi Code quota: a 5-hour window and a monthly pool shared across the membership, plus a weekly window when the API returns one (ignoring legacy combined monthly figures). It is off by default: turn it on in Settings > Services, choose the region, and enter a dedicated Kimi Code key (separate from the Moonshot key).
- Redesigned desktop layout and settings: five desktop-focused settings tabs, drag-and-drop card placement from a palette with three card sizes (including slim cards), variable row heights, transparent empty cells, and color-badged calendar reset markers.
- Antigravity CLI 1.5.22 or later is read with `agy usage --json`; older supported versions keep using `/usage`.
- Improved quota reliability and accuracy: invalid GLM reset times are hidden, sudden mid-week drops in Codex weekly usage are re-checked before updating, missing usage rates are not treated as 0%, last good data is not carried over across accounts, and Claude plans without a 5-hour window are evaluated using their weekly window alone.
- When a response cannot be used, Grok can try `grok usage --json` (supported CLI versions only), and Claude can try the CLI's `/usage` (including multiplier displays) if the API response is inconsistent. Values passed from your [status line](#claude-status-line-optional) are for reference only.
- Unified monthly window lengths to calendar-month / measured periods, reduced overly early surplus verdicts on 7-day+ windows, and fixed sleep-window wall-clock / DST pacing edge cases.
- Added `routing pick` for selecting a worker by task type and fixed `libusb` bundling compatibility on the minimum supported macOS version.

See the [v0.5.2 release notes](https://github.com/digimaga/quota-canvas/releases/tag/v0.5.2) for more details.

### What's new in v0.5.1

- The refresh button distinguishes an accepted request from a completed usage update.
- Fixed a bug that could drop history updates when automatic and manual fetches overlapped. Empty Claude or Codex responses now preserve the last valid readings.
- The app warns before a settings save would discard unknown keys or comments. If you proceed, it keeps a timestamped backup of the original file.
- For services such as OpenCode Go and Command Code Go, quota cards, routing, and alerts about unused quota now follow the same 30-day quota rule.
- Gemini workers now follow the usual quota and pacing rules. Burn mode now defaults to the next reset of the selected quota window.
- You can opt in to keeping Codex eligible for routing after reaching the quota limit if paid credits remain. This option is off by default.

See the [v0.5.1 release notes](https://github.com/digimaga/quota-canvas/releases/tag/v0.5.1) for more details.

## TURZX screen (optional)

![QuotaCanvas panel on the TURZX screen](docs/images/sample-en.png)

TURZX 9.2-inch USB secondary screen, 1920×462 IPS. A single USB Type-C cable supplies power and data. macOS sees it as a USB device named `TURZX1.0` (VID `0x1cbe` / PID `0x0092`), not as a display. No dedicated driver is required; communication uses `libusb`.

[Buy on AliExpress](https://s.click.aliexpress.com/e/_c3EptWGn) (tested by the author)

**Affiliate link (advertisement):** the author receives a commission based on purchases, at no extra cost to you.

Screens that look identical can have different internal specifications, including the PID. Other listings are not guaranteed to work.

To use the screen, connect it by USB and turn on "Use the TURZX screen" in Settings > Display. Quotas appear within about a minute.

## Advanced

### Manual setup

Prerequisites: macOS, Homebrew, and Python 3.11 or newer (`python3`). An existing `.venv` must also use Python 3.11 or newer.

```bash
./scripts/setup.sh
```

For Muse, log in through Settings → Services → Muse in the menu bar app.

This installs Homebrew's `libusb` and the package in `.venv`. No sudo is required.

### turzx: Displaying images

```bash
.venv/bin/turzx test                 # test pattern for checking orientation
.venv/bin/turzx show picture.png     # scale and crop a landscape image to 1920×462
.venv/bin/turzx brightness 80        # brightness from 0 to 100
.venv/bin/turzx sync                 # connection check; prints the reply in hex ("turzx_0001_0015" in ASCII)
```

From Python:

```python
from turzx import Screen
Screen().show(pil_image)   # 1920×462 landscape image
```

Images are sent as PNG. The device expects a **portrait 462×1920** frame; `show` rotates a landscape 1920×462 image by `--rotation` (90 degrees by default). Sending 1920×462 or 480×1920 directly distorts the display. Use `show-raw` to send a portrait image without rotation.

### QuotaCanvas: Displaying quotas

QuotaCanvas fetches usage and shows whether the current pace will exhaust a quota before its reset.

```bash
.venv/bin/quota-canvas once                     # fetch and display once
.venv/bin/quota-canvas run                      # fetch every 15 minutes, redraw every minute
.venv/bin/quota-canvas --no-screen --out a.png once   # save a PNG without sending it to the screen
.venv/bin/quota-canvas --only claude:weekly codex:weekly once   # select windows to display
.venv/bin/quota-canvas config                   # show effective settings and window IDs
.venv/bin/quota-canvas config --init            # create a config file from the template
.venv/bin/quota-canvas detect --json            # show available services, plans and windows
.venv/bin/quota-canvas set-key glm              # save a GLM API key in Keychain
.venv/bin/quota-canvas set-key openrouter       # OpenRouter API key
.venv/bin/quota-canvas set-key deepseek         # DeepSeek API key
.venv/bin/quota-canvas set-key kimi             # Moonshot API key
.venv/bin/quota-canvas set-key kimicode         # Kimi Code key
.venv/bin/quota-canvas set-key opencode         # OpenCode Go API key
.venv/bin/quota-canvas set-key devin            # Devin (Windsurf) API key
.venv/bin/quota-canvas set-key vercel           # Vercel AI Gateway API key
.venv/bin/quota-canvas set-key fireworks        # Fireworks Nexus API key
.venv/bin/quota-canvas pick                     # show a recommendation (--json is also available)
.venv/bin/quota-canvas export --output history.csv   # export saved history as CSV (--format json|csv)
.venv/bin/quota-canvas summary                   # last 7 days per window (--days N, --json too)
./scripts/install-agent.sh                      # start at login; --uninstall removes it
./scripts/install-auto-update.sh                # pull new main commits every 10 minutes and restart; --uninstall removes it
```

#### Configuration and app integration

The config file is `~/.config/quota-canvas/config.toml`; see [config.example.toml](config.example.toml) for the template. Defaults apply if the file is absent, and `run` reloads changes automatically. Key settings:

- `display.windows` selects and orders windows; `display.brightness` / `display.night` control brightness and night dimming; `display.paused` pauses the screen. `display.sleep_with_mac` (default true) turns the screen off and restores it with the Mac; usage is not fetched while asleep. `display.gauge` is `"remaining"` or `"used"`.
- `poll` controls fetch and redraw intervals; `pacing` controls pace thresholds. `pacing.sleep` can judge pace using waking hours, and `pacing.sleep.advice = "bedtime"` shows time until bedtime in the advice.
- `history.retention_days` is how many days of usage history (`history.jsonl`) to keep (1–366, default 35). A longer period shows weekly and monthly trends; a shorter one drops old rows at the next prune. Raising it never rewrites the existing history.

- `service_status` (default `enabled = true`) adds incidents from the official status pages (Claude, OpenAI/Codex, Gemini) to the panel as a small mark beside the service name, and to `status.json` as `service_status`. It is informational only — routing, recommendations and `gate` never change because of it. Sources are read without credentials at most every 30 minutes (5 minutes after a failure); a value that cannot be refreshed for 2 hours becomes `unknown` and the mark disappears.
- `providers.*.enabled` / `providers.*.windows` enable services and select their windows; an empty `[]` means all windows. `--only` / `--interval` / `--redraw` override the config, and `--config PATH` selects another config file.

When saving settings would discard unknown keys or comments, the app asks for confirmation. If you proceed, the original file is backed up alongside the config with a timestamp, as in `config.toml.bak-YYYYmmdd-HHMMSS`. QuotaCanvas keeps the five newest backups.

See [docs/app-contract.md](docs/app-contract.md) for menu bar app integration. On every redraw, `run` atomically writes `status.json` and `frame.png` under `~/Library/Application Support/quota-canvas/`. While `display.paused = true`, it sends nothing to the screen and updates only `status.json`. The app controls the engine via `detect --json` / `config --json` / `config --set-json` / `set-key` / `refresh`.

`quota-canvas refresh` creates `refresh-request` in that directory. `run` detects it within one second and redraws; it also fetches usage again if at least 30 seconds have elapsed since the last fetch; otherwise it defers the fetch until 30 seconds after the last one. Saving the config also updates the screen within 1–2 seconds. Just after a window reset, `run` also fetches once 30 seconds past that reset time without waiting for the regular poll; the 429 backoff and sleeping state still apply. A request that fails with HTTP 502/503/504 or a temporary connection error is retried once briefly; 429 and a body that could not be read are not retried.

#### Diagnosing fetch failures

`quota-canvas doctor` checks saved fetch results and looks for local credential sources. It runs offline by default and reads engine state without changing it, requesting usage, or refreshing credentials. `status.json` has an optional `provider_fetches` field with the most recent result and failure kind per provider.

Use `--json` for a machine-readable report or `--output PATH` to create a new JSON file. The report omits credentials, private URLs, local paths, custom server names, and raw error details. Exit code `0` means the report was produced, including when it shows provider failures. Exit code `1` means the output file could not be created or written, and `2` means the configuration is invalid.

#### Menu bar app

[app/](app/) contains QuotaCanvas.app, which displays engine status, recommendations and a screen preview, and provides settings, pause and notifications. With Swift 6.2 or later and macOS 14 or later, run `cd app && ./scripts/build.sh` to build `app/build/QuotaCanvas.app`. See [app/README.md](app/README.md).

If the app quits unexpectedly — disappears during sleep, crashes, or is killed — the engine detects it from `app-state.json` and relaunches it with `open -g` (at most once every 5 minutes). When you quit the app yourself (menu or ⌘Q) it sets `user_quit`, and the engine leaves it off. After a logout or restart the engine also brings the app back. See [docs/app-contract.md](docs/app-contract.md).

The Routing settings tab enables routing, sets the remaining quota floor and data freshness, shows current verdicts, toggles burn mode, and edits and reorders workers and their windows. It also provides copy buttons for the Claude Code / Codex plugin installation commands.

To track Vercel Token Pass or Fireworks Nexus, enable it in Services settings.
For a headless engine, set `enabled = true` under `[providers.vercel]` or `[providers.fireworks]`.
For Vercel and Fireworks routing, map the `vercel` and `fireworks` workers to
`["vercel:*"]` and `["fireworks:*"]` respectively. In the routing model catalog,
use the same names and enable editing to make them candidates for implementation.
The purpose picker offers both for investigation and implementation. Both use T3 Code connections for DeepSeek V4.1 Flash 1214. A Devin T3 connection can serve the same model too (the `devinds` routing model).

#### Credentials

- Claude reads Keychain `Claude Code-credentials`, Codex reads `~/.codex/auth.json`, and Grok reads `~/.grok/auth.json`. GLM reads Keychain `quota-canvas/glm` (saved with `set-key glm` or in the app's settings) or the `ZAI_API_KEY` environment variable; the Keychain key takes priority.
- Set `QUOTA_CANVAS_DISABLE_KEYCHAIN=1` to disable Keychain reads, writes, and deletes. A timeout or an access failure pauses reads for the affected item for 6 hours in the running process. If the `security` command cannot start, the cooldown applies to all items. A missing item does not trigger a cooldown.
- Token refresh is delegated to each CLI. With the default `providers.claude.token_refresh = "cli"`, Claude opens the CLI's `/status` in a PTY when the token is near expiry or on HTTP 401/403, so no model is called and no quota is used (normally at most once per 30 minutes, with a short retry if the CLI exits without advancing the expiry). If the PTY is unavailable or the CLI asks for confirmation, the refresh fails instead of falling back to `claude -p` (unless `/status` was already sent and the expiry advanced). `"exec"` opts in to that old `claude -p` refresh, which uses a little quota; `"off"` disables this and prompts the user to launch Claude on 401/403. With the default `providers.codex.token_refresh = "cli"`, when `auth.json` is missing or OAuth returns 401/403, Codex falls back to `codex app-server` account/rate-limit reads without calling a model; `"exec"` keeps the old `codex exec … ok` refresh (a little quota), and `off` starts nothing. `providers.grok.token_refresh` runs `grok models` on expiry or HTTP 401/403 without consuming quota. If a Grok response omits the overall `creditUsagePercent` while the product breakdown already reports usage, the window is treated as unreadable and the fetch fails instead of showing 0%.
- Claude may open the CLI's `/usage` in a PTY only when the usage API responds with inconsistent data, and only with `token_refresh = "cli"` or `"exec"`. Network failures, HTTP 429, and 5xx do not start `/usage`. Status line values are for reference only and are not used for automatic routing. When the Grok billing response cannot be used, explicitly setting `providers.grok.token_refresh = "cli"` allows one `grok usage --json` attempt with Grok CLI 2.x.
- Claude OAuth usage can also report model-specific weekly windows such as Opus, Sonnet, or scoped model limits; these remain routing and recommendation inputs because exhausting them can stop Claude use. The Routines weekly window is shown on the card but ignored by default workers, wildcard routing, and recommendations because it is not a Claude Code coding quota (naming `claude:weekly_routines` explicitly in `[routing.workers]` still uses it). `seven_day_oauth_apps` is only a fallback for the normal weekly window when `seven_day` itself is absent, not a separate OAuth Apps window. Extra usage and available Cloud credits are shown as balances when the OAuth response includes them.
- OpenRouter, DeepSeek, and Kimi read Keychain `quota-canvas/openrouter`, `quota-canvas/deepseek`, and `quota-canvas/kimi` first, then `OPENROUTER_API_KEY`, `DEEPSEEK_API_KEY`, and `MOONSHOT_API_KEY` respectively. These integrations follow public API specifications and have not been verified with real accounts. Kimi uses the global USD API.
- Kimi Code is separate from Kimi (Moonshot). Enable it with `[providers.kimicode]` `enabled = true` and pick `region = "international"` (`api.kimi.ai`, default) or `"china"` (`api.kimi.com`). It reads Keychain `quota-canvas/kimicode`, then `KIMI_CODE_API_KEY`.
- OpenCode Go reads Keychain `quota-canvas/opencode` (saved with `set-key opencode`), then `OPENCODE_API_KEY`, then the `opencode-go` entry's `key` in the opencode CLI login at `~/.local/share/opencode/auth.json`. The usage endpoint reports `opencode:5h` (5-hour rolling), `opencode:weekly` (7 days), and `opencode:30d` (30 days). A 401/403 means the key is invalid or the account has no OpenCode Go subscription; check that the key is correct and that the account subscribes to OpenCode Go. The routing-only `opencode:free` window reads `~/.claude/run/opencode-free-exhausted` (override `QUOTA_CANVAS_OPENCODE_FREE_EXHAUSTED_FILE`): 100% until that epoch while the free tier is limited, otherwise 0% with no reset, so a worker bound only to it is still judged normally.
- Vercel Token Pass reads Keychain `quota-canvas/vercel` or `AI_GATEWAY_API_KEY`. The AI Gateway credits endpoint supplies the monthly Token Pass allowance and, on plans with a short limit, the 5-hour allowance. The chart uses the reset times returned for each window. Use a Token Pass-scoped key to stop inference when included usage runs out.
- Fireworks Nexus reads Keychain `quota-canvas/fireworks` or `FIREWORKS_API_KEY`. It finds the single account and user visible to the key and reads their monthly and 5-hour plan usage from the read-only Nexus dashboard API. This endpoint is undocumented and may change. Use a Nexus key for the seat whose allowance you want to track.
- Devin reads Keychain `quota-canvas/devin` (saved with `set-key devin`), then `windsurf_api_key` in the Devin CLI login at `~/.local/share/devin/credentials.toml` (using the host of its `api_server_url` only when it is `https://` on codeium.com, windsurf.com, or devin.ai or their subdomains), then the `windsurfAuthStatus` entry's `apiKey` in the Devin desktop app's `state.vscdb`. The windows are `devin:1d` (daily) and `devin:weekly` (7 days); `hideDailyQuota` / `hideWeeklyQuota` hides the corresponding window, and an optional `overageBalanceMicros` is shown as the extra usage balance (USD). A 401/403 means the key is invalid; check that the key belongs to a Devin account. The routing-only `devin:free` window reads `~/.claude/run/devin-ratelimit` (override `QUOTA_CANVAS_DEVIN_FREE_LIMIT_FILE`): 100% until that epoch while the free model limit is active, otherwise 0% with no reset.
- Muse needs the menu bar app: the engine's POST to muse.ai's `fetchSubscriptionAction` Server Action is blocked (403 bot protection), so the app logs in to muse.ai inside its dedicated in-app WebKit session (Settings → Services → Muse → "Log in to muse.ai") and runs the same `fetch` every 5 minutes, piping the response to `quota-canvas muse-ingest`, which writes `muse-usage.json` (never the raw body or cookies). `fetch` reads that file only; missing file / `logged_out` / older than 20 minutes means a failed fetch. The Action ID comes from `quota-canvas muse-action-id`, which tries the chunks the page preloads or loads as scripts first and reads them 8 at a time, stopping at the first hit (cached; re-resolved once with `--refresh` when the POST returns a 4xx other than 401/403/429, such as 404 or 409). A 429 still fails the resolution, but IDs already fetched in the same batch are kept. The window is `muse:weekly` (7 days); top-up tokens show as a balance line (`Top-up tokens NN% left`, `currency: "TOKENS"` — not a money amount or a window).
- OpenDesign reads the official CLI login: `VELA_CONTROL_KEY` first (with `VELA_API_URL` or the default `https://amr-api.open-design.ai`), then `controlKey` in `{AMR_HOME or ~/.amr}/config.json` (the profile is `AMR_PROFILE`, else `"prod"`, else the only entry). Install the CLI with `npm install -g @powerformer/vela-cli`, then run `vela login`. Only `https` apiUrl values are accepted. The windows are `opendesign:5h` (5 hours) and `opendesign:weekly` (7 days); an optional `wallet.balanceUsd` shows as the balance (USD). A 401/403 means the login expired; run `vela login` again.
- Command Code reads Keychain `quota-canvas/commandcode` (saved with `set-key commandcode`), then `COMMANDCODE_API_KEY`, then `apiKey` in the `cmd login` credentials at `~/.commandcode/auth.json`. It uses the same unofficial `alpha` endpoints as the CLI's `/usage` (`/alpha/billing/credits` and `/alpha/billing/subscriptions`, which may change). The windows are `commandcode:5h` and `commandcode:weekly` (dollar-credit caps that open on the first request, so the reset is empty until then) and `commandcode:30d` (the plan's monthly credits as a pool over the billing period). When the subscriptions request fails temporarily, the last subscription already read for the same key and org is reused so the monthly window survives within the same billing period; it is not reused after a 401/403 or a cancelled plan. Purchased and free credits show as a USD balance. A 401/403 means the login expired (`cmd login` again).
- Gemini uses Antigravity CLI: `agy usage --json` on 1.5.22 or later, otherwise `agy -p "/usage" --output-format json --print-timeout 90s`. It checks `agy --version` first and requests no usage when the version is below 1.1.11 or cannot be read (older versions can turn the slash command into a model prompt). It runs with a temporary stub for `open` / `xdg-open` so a logged-out CLI cannot open a browser. This does not invoke a model or consume quota, and agy refreshes its own token. `providers.gemini.token_refresh` is accepted for compatibility but is no longer used. The windows are `gemini:weekly`, `gemini:5h` and `gemini:claude` / `gemini:claude_5h` for Claude / GPT through Antigravity, plus any per-model weekly window the plan returns (any `gemini-<model>-wtu-weekly` bucket becomes `gemini:<model>`, e.g. `gemini:argon`; a window appears only when `agy` returns it). On the current Google AI Ultra response no per-model bucket is returned (checked 2026-12-10), but when a plan returns one it is picked up dynamically. A panel shows its main window plus at most 3 sub-windows, so when a plan returns many windows pick which ones to show in the layout settings. The plan name is shown if it can be obtained with the Keychain token for service `gemini` / account `antigravity`; otherwise it is shown as “Gemini”.

#### Claude status line (optional)

If you already have a Claude Code status line script, it can also pass the JSON it receives to Quota Canvas. Quota Canvas does not change your Claude Code settings. For a bash script, add these lines at the top; the rest of the script can stay as it is, because it still reads the same JSON from stdin:

```bash
input=$(cat)
printf '%s' "$input" | /Applications/QuotaCanvas.app/Contents/Resources/engine/bin/quota-canvas claude-statusline >/dev/null 2>&1 || true
exec <<<"$input"
# Your existing status line script continues here.
```

For a manual setup, use `.venv/bin/quota-canvas` with its full path instead. The added lines print nothing; do not print `$input` to the terminal or a log. Only the 5-hour and weekly `rate_limits`, the time received, and a fingerprint of the current login are kept. The input carries no observation time or account name, so these values are shown for reference for a short time only and are not used for automatic routing.

#### Additional API key accounts

Configure an extra account for `glm`, `opendesign`, `commandcode`, `opencode`,
`devin`, `openrouter`, `deepseek`, `kimi`, `vercel`, or `fireworks` under
`[providers.<provider>.accounts.<name>]`. Its ID is `<provider>@<name>`. For
example, add `[providers.glm.accounts.work]` with `enabled = true` and save its
Keychain key with `quota-canvas set-key glm@work`. Each account has its own
`enabled` flag, so setting `enabled = false` in `[providers.glm]` still fetches
an enabled `glm@work`.

Extra accounts are available in the CLI. Add an account to `layout.panels` to
show it on TURZX. The menu bar hides extra accounts. Routing includes an account
only when its ID is named in `[routing.workers]`, for example
`glm-work = ["glm@work:*"]`. QuotaCanvas reports each account separately. It
does not combine quotas, select keys automatically, or inject keys into workers.

#### History, pace and recommendations

- `history.retention_days` days of history are stored in `~/Library/Application Support/quota-canvas/history.jsonl` (35 by default, 1–366 via `[history] retention_days`), for daily bar charts and the last 24 hours' rate. Days before history began show “?”.
- Saved history can be exported with `quota-canvas export` (JSON or CSV) and read per window with `quota-canvas summary [--days N] [--json]` (latest usage, change in range, average pace, previous period). Both only read the saved files and never fetch from the services. When history exists but cannot be read they exit 1; when there is no history yet they succeed with an empty result.
- Pace prediction blends the whole-window average and recent rate equally. Reaching 100% before reset means over pace. Otherwise let E = 100 minus projected use and q be the remaining fraction of the window (using waking time when sleep is configured, clamped to 0–1). The tolerance is `end_tolerance + (early_tolerance - end_tolerance) * q` (defaults 2 and 10 percentage points). E above the tolerance is spare, E at or below half the tolerance is tight, and the rest is on track. On windows of 7 days or longer, until one seventh of the window has elapsed by active time (the same ratio as the long-window recent lookback: one day of a week, about 4.3 days of a 30-day window), E above the tolerance stays on track rather than spare and `projected_leftover` / `leftover_tolerance` are omitted; over, tight and exhausted are unchanged. The legacy `pacing.tight` and `pacing.on_track` keys are accepted but ignored. Less than 3% elapsed and less than 5% used is fresh. If usage rose by at least 1% in the last two hours, the rate is at least 1.5 times the blended rate, and it would exhaust the quota before reset, yellow advice shows the projected exhaustion time. Advice also mentions another window of the same service, such as a five-hour window, if it runs out first. Wording is determined by `advice_text()` in `src/quotacanvas/render.py`.
- The English display labels the spare state `Spare` and the tight state `Maxing out`.
- On each reset, the final usage is saved in `periods.jsonl` (the latest 20 per window) and the next period's card shows the previous remaining amount.
- Once a window's reset time has passed, it is treated as reset — 0% used, with the next reset estimated from the window length — for both display and routing verdicts, even while the service API still returns pre-reset values.
- The header and `pick` recommend a service to use now. The score is the amount projected to expire unused × window length ÷ time until reset. Services that are over pace, below 5% remaining, failing to fetch, or waiting for reset are excluded, and Muse (a chat service, not for coding) is never recommended; the score is halved when a window shorter than a day has less than 20% remaining and multiplied by 1.5 for a reset credit (Codex or GLM) expiring within 24 hours. If `status.json` is absent or more than 20 minutes old, `pick` fetches usage once without sending anything to the screen.

### External event hooks (advanced)

`run` can start one user-configured command when selected changes appear in
`status.json`. Hooks are OFF by default. Configure them with an absolute executable
path and fixed arguments only; no shell is used:

```toml
[hooks]
enabled = true
events = ["status", "reset", "burst", "credit"]
argv = ["/absolute/path/to/hook", "--fixed-argument"]
```

Hooks are evaluated only by `run` after a successful `status.json` write. `once`,
`routing`, and notification planning never run them. The command is executed directly
with only a fixed minimal `PATH` in its environment; the rest of the parent
environment is not inherited. Standard output and error are discarded, and the
command is stopped after 5 seconds.

Standard input is one JSON line, checked to fit in 4 KiB before the process starts.
It contains only small event fields, for example:

```json
{"version":1,"kind":"status","key":"<sha256-digest>","provider":"codex","window":"codex:weekly","status":"over"}
```

Depending on the event kind it may also contain `resets_at`, `burst_exhausts_at`, or
`expires_at`. `key` is always a SHA-256 digest. The full card object, display name,
error text, and reset-credit title are not sent.

Delivery is best-effort, and hook commands must be idempotent. The first snapshot
after engine start, re-enabling hooks, or any configuration reload is recorded as a
baseline and is not sent. A configuration reload immediately invalidates commands
from the old configuration generation that have not started yet. In one normally
running engine, hook commands run one at a time. However, events can be dropped when
the bounded queue is full, the best-effort inter-process execution lock is already
held, the ledger cannot be used, or the engine is closing; a dropped key is not
re-evaluated later in the same run. After a restart, the current state becomes the
new baseline, so missed events are not backfilled. There is no strict guarantee against overlapping execution after a crashed
engine, with overlapping `run` processes, with processes using different data
directories, or when another program ignores the lock.

`hooks-ledger.json` (owner-only `0600`) stores digest keys and expiry times for
deduplication. `.hooks-ledger.json.lock` serializes ledger updates, and
`hooks-execution.lock` (also owner-only) is the non-blocking best-effort execution
lock. An unreadable, malformed, or unknown-version ledger is left untouched and
hook execution is skipped until the file is fixed or removed.

### AI worker routing

To make better use of multiple AI subscriptions, routing gives coding agents quota and pace information for choosing which worker or model to use. The verdict is informational: the engine does not start or stop workers itself. Routing is OFF by default.

#### Enabling and defining workers

Add settings like these to `config.toml`. Use `config` to find window IDs.

```toml
[routing]
enabled = true
floor_percent = 5
floor_hours = 24
stale_minutes = 20
# use_credits = ["codex"]          # keep using Codex credits after the quota is exhausted (paid; default empty)
# short_over_margin_minutes = 30   # defaults to 10% of the window length
# long_over_margin_minutes = 120  # long-window over grace before reset

[routing.workers]
claude = ["claude:*"]
gemini = ["gemini:weekly", "gemini:5h"]
# agclaude = ["gemini:claude", "gemini:claude_5h"]  # Claude / GPT through Antigravity
# argon = ["gemini:argon"]                         # per-model window; only when the plan returns one
```

Each worker is a list of window IDs; a trailing `*` matches a prefix. Configuration order determines `routing line` order. Breakdown windows (`part_of`) are excluded. If `[routing.workers]` is absent or empty, each fetched provider becomes one worker containing all its independent windows. The default `gemini` worker also includes the Claude / GPT windows through Antigravity and any per-model window the plan returns; define workers explicitly to split them. The worst verdict among a worker's matched windows wins; ties use the window with less remaining quota.

Worker names use 1–40 ASCII letters, digits, `.`, `_`, or `-`. `config --json` also returns the display order in `routing.worker_order`. `config --set-json` accepts `routing.workers` as an array of `{"name": ..., "windows": [...]}` objects, whose order takes priority; for an object, `worker_order` can specify the order.

A worker can be kept for monitoring only — still fetched and displayed, but excluded from routing — with `routing mode NAME off` or the "Monitor only" section of the app's Routing tab. Its verdict is `stop` (shown as `monitor only`), so `routing check` exits 3 as for an exhausted worker. When every worker using a provider is monitor only, that provider's cards show a neutral "Monitor only" badge instead of the pace status, and the service is dropped from the "use now" recommendation (while routing is enabled). Balance-only providers (OpenRouter, DeepSeek, Kimi) cannot be set. Muse workers are monitor-only automatically regardless of settings, and the app shows a fixed note instead of a mode picker for them. Gemini workers follow the usual quota and routing rules. To keep a worker visible without routing tasks to it, select “Monitor only”.

Optionally list models in configuration order to show their shared quota, capabilities and invocation at session start:

```toml
[routing.models.terra]
workers = ["codex"]
roles = ["impl"]
edit = true
invoke = "codex-run --model example"
note = "Review changes before committing"

[routing.models.reviewer]
workers = ["codex"]
roles = ["review"]
```

List both `"impl"` and `"review"` in `roles` to use a model for both implementation and review (the menu bar app's Routing settings tab, "Models" section, has a use/don't-use switch and Implement / Review checkboxes per model; the last role cannot be unchecked — turn the model off instead). Set `enabled = false` on a model to leave it out of the ledger and the review candidates; while routing is enabled, `routing check` then exits 3 without judging it (default `true`).

`routing line` keeps its existing first line, followed by the model ledger, for example:

```text
quota: codex=boost(70%) (as of 12:00)
models: (roles impl=implementation review=review consult=consultation; verdict is the worst used quota)
- terra: boost[codex=boost] editable impl | codex-run --model example | Review changes before committing
- reviewer: boost[codex=boost] read-only review
review: 1 available (reviewer). No reviewer is available for changes implemented by this model
```

Configure equivalent model groups with `[routing.prefer]`, for example `group = ["model-a", "model-b"]`. The `routing line` output adds a `prefer:` line after the review candidates. Models that are disabled, stopped, unknown or absent from the ledger are excluded. Remaining models are ordered by verdict, minimum worker slack, earliest worker reset, then configuration order. `quota-canvas routing pick group` prints the ordered model names, exits 3 when none are available, and exits 2 for an unknown group. Stale status is treated as unavailable.

`quota-canvas routing pick <purpose> [--parent <family>] [--impl <family,...>] [--skip <name,...>] [--json]`
selects one model and prints its selection reason, CLI command, T3 target and prompt constraints.
The parent supplies all implementation families for independent reviews, for example
`routing pick レビュー中 --parent claude --impl ccds,codex`. Use `human` for human-only changes.
Use `--skip` to exclude candidates whose launch failed. Exit 3 includes the reason
when no candidate qualifies. The purpose rules live in `src/quotacanvas/purpose_picker.py`.
Run `quota-canvas routing pick --list` to discover the purposes. An unknown purpose
prints the same list and exits 2.
When the calling agent has something to do itself, a line starting with `親へ` comes before
the prompt constraints (`parent_note` in `--json`). It is for the calling agent only; do not
paste it into the worker prompt. `consult` requires `--parent` and never returns a model
from the parent's own company.

| Purpose | English alias |
| --- | --- |
| 調査 | `investigate` |
| 軽実装 | `impl_light` |
| 中実装・仕様固定 | `impl_fixed` |
| 中実装・設計あり | `impl_design` |
| 難実装 | `impl_hard` |
| レビュー文書 | `review_doc` |
| レビュー軽 | `review_light` |
| レビュー中 | `review_medium` |
| レビュー本番 | `review_prod` |
| 相談 | `consult` |

The purpose alone cannot establish input size, background availability, or specialised
eligibility such as a cross-module design review. Use the source orchestration rules
for those cases. A status-only `quota-gate` wrapper can use the same policy by installing
`purpose_picker.py` in its adjacent `lib/` directory. The current engine publishes
`routing.purpose_pick` with the model verdicts and preference order in `status.json`.

Each model uses its worst worker verdict; an unavailable worker is `?` and counts as available for review. A known `stop` takes precedence over unknown workers. `routing check` accepts model names as well as worker names, with workers taking precedence on a name collision. The daemon stores the extra lines in `routing.model_lines`, leaving `routing.line` unchanged.

#### Verdicts

| Verdict | Meaning and conditions |
| --- | --- |
| `stop` | Exhausted, or remaining quota is below `floor_percent` (default 5%). The low-remaining `stop` applies only to windows whose reset is at least `floor_hours` (default 24 hours) away, or whose reset time is unknown (`floor_hours = 0` applies it always). |
| `reserve` | Over pace and projected to run out before reset; prefer another worker if possible. Windows near reset have exceptions (below). |
| `go` | On track (windows of 24 hours or longer) or nearly fully used by reset. Also used when the window's pace status itself is unknown. |
| `boost` | Quota is projected to remain unused, the window has just reset, a window shorter than 24 hours is on track, or burn mode is active; a candidate for active use. |
| `unknown` | No matching window, provider fetch error, stale data, or another reason prevents a judgment. Fail-open: do not block startup. |

For windows of 24 hours or longer (with a known `length`), a window whose `burst_exhausts_at` (exhaustion at the last-2-hour pace) is after now and more than `long_over_margin_minutes` before its reset is `reserve` (reason `burst`), even when its pace status is over (it takes priority over `over_near_reset`); `fresh` windows are excluded. The verdict is kept for up to 30 minutes for the same reset (`routing.burst_holds`).

**Windows shorter than 24 hours** (such as 5-hour windows) do not carry over, so ideally they are used up exactly at reset. With a margin of `short_over_margin_minutes` (default: 10% of the window length, i.e. 30 minutes for a 5-hour window), an over-pace window is `go` when it is projected to run out less than the margin before reset, and `reserve` when it would run out earlier. Once a window becomes `reserve`, it stays `reserve` for the same reset until the gap drops below two thirds of the margin (recorded in `routing.holds` in `status.json` to avoid flapping). The low-remaining `stop` applies only while the reset is at least the margin away; after that the window is used down to 0%.

For windows of 24 hours or longer, over pace is `go` when exhaustion is within `long_over_margin_minutes` (default 120 minutes) before reset; floor rules still take priority. A spare window remains `boost` for the same window ID and reset until E falls to 75% of its tolerance or below; stop and reserve take priority. This state is recorded in `routing.spare_holds`.

A `boost` from a spare or short-window on-track projection is downgraded to `go` (reason `ahead_of_pace`) when the window's used percentage is already above its pace line — `ideal_used` in `status.json` is the even-pace usage. `fresh` windows and burn-mode `boost` are unaffected, and older status.json files without `ideal_used` behave as before.

**Base quota exception (providers with a 30-day window, such as OpenCode Go and Command Code Go)**: when a provider has an independent window of 28 days or longer (for example `opencode:30d` / `commandcode:30d`), that window is the base quota and its shorter windows (5-hour, weekly) are short-term rate limits. The rule is decided by window length, not by provider name, and the panel cards and leftover notifications follow it too: the 5-hour and weekly cards show the 30-day window's status and advice (prefixed with the 30-day window label, e.g. “30日枠: ” in Japanese), and only the 30-day window sends a leftover notification. For each account of these providers, including extra accounts such as `opencode@work` or `commandcode@work`, when the matched windows include both that account's 30-day window and a short-term window, short-term windows whose own judgment is not `stop` are left out of the worst-of comparison. The 30-day window therefore sets the normal representative judgment, while a `stop` short-term window (exhausted or below the floor) still competes and normally wins. Pace over, burst or rounding alone does not override the 30-day window. Other matched windows — for example an explicitly named `opencode:free` or another provider in a mixed worker — stay in the comparison. Without a 30-day window and a short-term window for the same account, the usual worst-of applies. When this exception applies, the slack in the text line is the smallest slack among the windows left in the comparison (the short-term windows that were left out, and routing-only windows such as `opencode:free`, do not count).

The default freshness limit is 20 minutes (`stale_minutes`). An old `fetched_at` or `stale_error` on a window of a relevant provider also makes the worker `unknown`. Reset credit counts are displayed but do not change verdicts.

#### Local LLM servers

`[providers.local.<name>]` watches the parallel-slot availability of a local OpenAI-compatible server through its Prometheus `/metrics` endpoint (tensorfold / vLLM / SGLang / llama.cpp, or custom metric names). There is no remaining-% or reset time; instead each poll records `running` / `waiting` against the configured `capacity` and shows a card with n/capacity left · queue n (n = free slots, counting down like the other cards) (free = green, full = yellow, queued = red). Bind a server to a worker with the id `local:<name>`:

```toml
[providers.local.myserver]
base_url = "http://localhost:8000"   # required
capacity = 4                          # parallel slots (required; not reported by /metrics)
# label = "My Server"                 # display name
# engine = "tensorfold"               # metric-name defaults: tensorfold / vllm / sglang / llamacpp / custom
# metrics_path = "/metrics"
# running_metric / waiting_metric = "..."   # override the engine default; required for engine = "custom"
# api_key_env = "MY_SERVER_API_KEY"   # or: quota-canvas set-key local:myserver  (no key = anonymous)
# timeout = 3                         # seconds
# color = "#22D3EE"                   # name-dot color (default cyan)

[routing.workers]
deepseek = ["local:myserver"]         # free = boost, queued = stop, full = reserve
```

When a configured API key is sent to a non-loopback HTTP endpoint, the process logs a warning once per destination because HTTP does not encrypt the key. Use HTTPS when possible. Loopback addresses and unauthenticated requests do not trigger this warning.

`quota-canvas routing local-check myserver` fetches `/metrics` directly (no cache) for wrapper pre-launch checks: exit 0 for free / full, exit 3 for queued / unreachable, with a one-line reason on stderr.

#### Commands

```bash
.venv/bin/quota-canvas routing line                  # one-line verdict summary
.venv/bin/quota-canvas routing line --json           # JSON output
.venv/bin/quota-canvas routing check gemini          # check one worker
.venv/bin/quota-canvas routing check gemini --json   # JSON output
.venv/bin/quota-canvas routing burn                  # list active burn modes
.venv/bin/quota-canvas routing burn --json           # list as JSON
.venv/bin/quota-canvas routing burn gemini on        # enable until the next reset
.venv/bin/quota-canvas routing burn gemini on --until 18:00  # HH:MM or ISO 8601
.venv/bin/quota-canvas routing burn gemini off       # disable
.venv/bin/quota-canvas routing mode                  # list worker modes
.venv/bin/quota-canvas routing mode gemini off       # monitor only
.venv/bin/quota-canvas routing mode gemini standard  # clear burn and monitor-only
.venv/bin/quota-canvas routing hook                  # JSON for SessionStart
```

`line` and `check` read `~/Library/Application Support/quota-canvas/status.json`; they do not fetch usage from services. When enabled, `run` writes `routing`, including its `line`, to `status.json`. `line` always exits 0 and is silent when disabled. `check` exits 3 for `stop` and 0 otherwise. Normally, `stop` / `reserve` / `unknown` print a note to stderr, while `go` / `boost` are silent. With `--json`, the verdict is printed to stdout with the same exit codes. It is also silent and exits 0 when disabled. An invalid name exits 2; valid names are known provider names, configured worker names or model names (a model with `enabled = false` exits 3). `QUOTA_GATE_FORCE=1` bypasses `check`. Use `--status PATH` / `QUOTA_STATUS_PATH` for the primary file and `--fallback-status PATH` / `QUOTA_STATUS_FALLBACK` for a backup when the primary cannot be used.

While active, burn mode turns `reserve` / `go` / `boost` into `boost`, but leaves `stop` and `unknown` unchanged. Its state is saved in `routing-burn.json` in the same directory. Without `--until`, the next reset of the worker's representative quota window sets the deadline. If that time is unknown, the mode stays active until a deadline becomes known or you turn it off. When workers are explicitly configured, `on` accepts only their names. An active entry can still be cleared with `off` after its name has been removed from the configuration. A past `--until` time in HH:MM form means that time tomorrow; a past ISO 8601 time is an error (exit code 2). `burn --json` returns the active entries as JSON for both listing and after a change.

`routing mode` lists each worker's mode — `standard`, `burn` (with its deadline), or `off` (monitor only, described above) — and sets it the same way; `--json` returns `{"modes": [...]}`. `standard` clears both burn and monitor-only, and `burn` clears monitor-only. Monitor-only names are kept in `routing-off.json` next to `routing-burn.json`. Workers whose data comes only from Muse are listed with `"auto": true` and cannot be changed (exit 2).

`hook` reads the same data as `line` and prints one JSON line containing `additionalContext` with the verdict and short routing rules. If the data is missing, stale, or broken, it reports only that the verdict is unavailable. It prints nothing when disabled, when there are no workers, or when configuration or evaluation fails, and always exits 0. `--event NAME` changes the event name in the JSON; the default is `SessionStart`.

#### Using routing with an agent

The bundled [quota-canvas-routing plugin](plugins/quota-canvas-routing/README.md) adds the verdict and routing rules to Claude Code / Codex context at SessionStart. On macOS, install and run the engine and enable routing as above, then install the plugin.

In Claude Code:

```text
/plugin marketplace add digimaga/quota-canvas
/plugin install quota-canvas-routing@quota-canvas
```

For Codex:

```bash
codex plugin marketplace add digimaga/quota-canvas
codex plugin add quota-canvas-routing@quota-canvas
```

Codex does not run the hook until it is trusted. Commands such as `codex exec` silently skip untrusted hooks, so trust it in an interactive Codex session after installation and again if a plugin update changes the hook. The hook looks for the executable in `QUOTA_CANVAS_BIN`, then PATH, then `~/dev/quota-canvas/.venv/bin/quota-canvas`. If it cannot find it or routing is disabled, it prints nothing and does not block session startup.

Alternatively, add the following to Claude Code's `settings.json` to include only the one-line verdict in the model's context without the plugin. Replace `/path/to/quota-canvas` with the actual absolute path to this repository and merge with existing hooks if necessary. See the [Claude Code hooks reference](https://code.claude.com/docs/en/hooks).

```json
{
  "hooks": {
    "SessionStart": [
      { "hooks": [
        { "type": "command", "command": "\"/path/to/quota-canvas/.venv/bin/quota-canvas\" routing line" }
      ] }
    ]
  }
}
```

Before starting a worker, check the exit code in the launcher. Replace `worker-command` with your worker's launch command:

```bash
if .venv/bin/quota-canvas routing check gemini; then
  worker-command
else
  echo "routing check failed; worker was not started" >&2
fi
```

This example also prevents startup on other nonzero exits, such as an invalid name. `unknown` exits 0, so it continues. Putting `check` in SessionStart alone does not make exit code 3 block Claude Code startup.

In an agent instruction file such as `CLAUDE.md` or `AGENTS.md`, you can write: “Prefer `boost` workers, do not use `stop` workers, and prefer another worker over `reserve` when possible.” This is an instruction to the agent; use `check` in the launcher to block a `stop` worker.

Optional integrations for other launchers live in `integrations/` (their READMEs are in Japanese):

- [Orca agent gate](integrations/orca/README.md): checks the verdict and an optional concurrency limit before Orca starts an agent CLI.
- [OpenCode quota guard](integrations/opencode/README.md): re-checks the selected provider's worker on every request in OpenCode, including OpenDesign Go key injection.
- [Pi DeepSeek lease gate](integrations/pi/README.md): takes a ds-gate lease before Pi sends a request to a local DeepSeek server.

## Development

This project is developed with AI coding agents: Claude Code (Claude), Codex, and GLM. Commits they helped write carry `Co-Authored-By` trailers.

Install the development dependency and run each independent check from the repository root. Use Node.js 22.18 or newer to run TypeScript directly.

```bash
.venv/bin/python -m pip install pytest
.venv/bin/python -m pytest
node --test integrations/pi/*.test.ts
node --test integrations/opencode/*.test.js
bash app/scripts/test.sh
```

If `.venv` has no pip module, install pytest with `uv pip install --python .venv/bin/python pytest` instead.

Once the prerequisites are installed, run `./scripts/test.sh` from the repository root to run all checks in parallel.

The Swift checks require macOS and Swift Command Line Tools; they do not build the full app. See [app/README.md](app/README.md) for release build prerequisites and commands.

## License

MIT ([LICENSE](LICENSE)). TURZX communication uses [phstudy/turing-smart-screen-cli](https://github.com/phstudy/turing-smart-screen-cli) (MIT), pinned to a commit. The quota display was inspired by [nuitsjp/token-dashboard](https://github.com/nuitsjp/token-dashboard) for Windows.
