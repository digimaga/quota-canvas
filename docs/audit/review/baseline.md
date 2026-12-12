# 修正前の基準状態

- 実行日時: 2026-12-12 12:10 JST
- HEAD: `5b611ee40add42472b16af40c478eeec39f7f44b`
- 開始時の作業ツリー: `.commandcode/` と `docs/audit/` が未追跡。基準記録の作成前から存在。
- ブランチ: `main`、`origin/main` と追跡。先頭コミットは `5b611ee`。

## 検査結果

1. Git 基準確認
   - コマンド: `git rev-parse HEAD`; `git status --short`; `git branch -vv | head -3`
   - 結果: HEAD は上記のとおり。終了コード 0。開始時の作業ツリーに上記2つの未追跡パスがあった。

2. Python 全テスト
   - コマンド: `.venv/bin/python -B -m pytest -p no:cacheprovider -q -rs --tb=line`
   - 結果: 終了コード 1。3,300 passed、1 failed、2 skipped、233 subtests passed、1 warning。
   - 失敗: `tests/test_hooks.py::test_run_loop_connects_hook_runner` — `TypeError: test_run_loop_connects_hook_runner.<locals>.<lambda>() got an unexpected keyword argument 'burn_mode'` (`src/quotacanvas/cli.py:2479`)
   - スキップ: `tests/test_grok_codex_refresh.py:442`（grok 専用）、`:457`（codex 専用）。
   - 警告: `tests/test_render_small_panel.py::test_monitor_only_card_uses_monitor_badge_and_color` — Pillow の `Image.Image.getdata` が deprecated（Pillow 14 で削除予定）。

3. Node テスト
   - コマンド: `node --test integrations/opencode/*.test.js integrations/pi/*.test.ts`
   - 結果: 終了コード 0。60 tests、60 pass、0 fail、0 skipped。失敗がなかったため逐次実行の再試行は未実施。

4. アプリ回帰テスト
   - コマンド: `bash app/scripts/test.sh`
   - 結果: 初回は検査自体が完了した後、`check-run` がログを読む段階でログファイルが見つからず結果取得に失敗。専用ログ保存先で再実行し、終了コード 0。ローカライズキー 292 件/言語一致、View wiring 10 件、Regression checks 391 件成功。Swift コンパイラ警告 10 件。

5. Python 依存関係
   - コマンド: `.venv/bin/python -m pip check`
   - 結果: 終了コード 0。`No broken requirements found.`

6. Python lint/type-check 設定
   - `pyproject.toml` に ruff/mypy 等の設定は未設定。該当検査は実行なし。
