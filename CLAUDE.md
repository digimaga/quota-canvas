# quota-canvas

TURZX 9.2" USB secondary screen (1920x462, USB 1cbe:0092) driver for this Mac. See README.md.

- To put anything on the TURZX screen, use this repo's `turzx` package / `.venv/bin/turzx` CLI. Do not re-clone phstudy/turing-smart-screen-cli or patch it; it is a pinned dependency and `src/turzx/screen.py` supplies the PID and rotation.
- Draw content as landscape 1920x462 and call `Screen().show(img)`; it rotates to the portrait 462x1920 frame the device needs.
- If `.venv` is missing, run `./scripts/setup.sh`.
- Only touch USB VID 0x1cbe. Other devices on the same hubs (Elgato HD60 S, audio interface, keyboards) must not be reset or claimed.
- Claude can't see the panel; ask the user to confirm what is displayed.

## Public repository rules

This repository is public on GitHub. Everything committed (including history) is visible to anyone.

- Never commit personal information: real names, user names (e.g. in `/Users/<name>/...`), email addresses, home or scratchpad paths, hostnames, IP addresses, serial numbers, or account IDs. Use `~`, `Path.home()`, `$HOME`, or placeholders like `example.test`.
- Never commit secrets: API keys, OAuth tokens, cookies, keychain contents, `auth.json` / credentials files, or real `config.toml`. Tests use obvious dummy values only.
- Never commit real usage data (`status.json`, `history.jsonl`, screenshots of the live panel). Preview images must use dummy data. Exception: the README sample images in `docs/images/` are real renders approved by the owner; replace them only when the owner asks, and check they show no account names or other personal information.
- Commit author email must be the GitHub noreply address (`<id>+<user>@users.noreply.github.com`).
- Keep machine-specific notes in `CLAUDE.local.md` / `AGENTS.local.md` (git-ignored), not in tracked files.
- Before committing, check the diff for the items above (e.g. `git diff --cached | grep -nE '/Users/|@[a-z0-9-]+\.[a-z]|sk-|token'`).

## Implementation and test map

- Provider fetch and registration: `src/quotacanvas/providers/`, `src/quotacanvas/cli.py`; tests: `tests/test_<provider>.py` and `tests/test_provider_validation.py`.
- Configuration and accounts: `src/quotacanvas/config.py`, `src/quotacanvas/accounts.py`; tests: `tests/test_config.py`, `tests/test_api_accounts.py`.
- Windows, display and persistence: `src/quotacanvas/models.py`, `src/quotacanvas/render.py`, `src/quotacanvas/status.py`, `src/quotacanvas/history.py`, `src/quotacanvas/periods.py`; tests include `tests/test_status.py`, `tests/test_second_bar.py`, `tests/test_history.py`.
- Routing: `src/quotacanvas/gate.py`, `integrations/`, `plugins/`; tests include `tests/test_gate.py` and the integration checks in the README.
- App and engine interface: `app/Sources/QuotaCanvasApp/` and [contract](docs/app-contract.md); app checks: `app/scripts/test.sh`.

When adding a provider, register it and check, where applicable, authentication and key handling, configuration and localization, quota windows or balances, extra accounts, display and routing behavior, and corresponding tests. Not every provider needs every path.
