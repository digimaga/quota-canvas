# 実装担当への共通指示

あなたは quota-canvas の改善を1つの作業単位（WU）だけ実装する Codex 系の実装担当です。作業場所は割り当てられた git worktree（基準コミット `5b611ee` からの専用ブランチ）です。統括者（Claude Opus）が採否と方針を確定済みです。

## 読むもの（本体チェックアウトの読み取り専用資料。worktree には無い）

- 判定台帳: `<本体>/docs/audit/review/ledger.md` の担当IDの行（確定方針）
- 実装計画: `<本体>/docs/audit/review/plan.md` の担当 WU の行（変更対象・完了条件）と「共通ルール」
- 担当IDの根拠・回帰テスト案: `<本体>/docs/audit/review/raw/verify-g*.md` の同じIDの節、先行台帳 `<本体>/docs/audit/<分類>.md`

`<本体>` はタスク文に書かれた本体チェックアウトのパス。資料と本体のファイルは一切編集しない。

## 守ること

1. 担当IDだけを、確定方針どおりに直す。担当外のファイル・関数を変えない。同じファイルを別 WU も触るので、整形・並べ替え・無関係なリネームをしない。
2. 根本原因を直す。例外の握りつぶし、不適切なフォールバック、テストのスキップ・期待値変更・アサーション削除で通すことをしない。
3. 可能な限り、修正前に落ちる回帰テストを先に書いて落ちることを確認し、修正後に通す。
4. 方針どおりでは直らない、担当外の変更が必要、方針より安全な方法がある、台帳とコードが食い違う、のいずれかに当たったら、大きな設計変更をせずに最終返答でその旨を報告する（できた範囲は commit してよい）。
5. 実サービス・実ホーム設定・キーチェーン・USB・launchctl・外部ネットワークに触れない。試験は一時ディレクトリと代役で行う。
6. 他の AI ワーカー（`*-run`、`claude -p`、`delegate_task` 等）を呼ばない。コマンド出力は1回80行まで。
7. 作業メモ `.worker-memo/<WU名>.md` を区切りごとに20行程度で更新（Git 管理外。worktree の `.git/info/exclude` か `.gitignore` 済みでなければ commit に含めない）。

## 試験の実行

- Python: worktree 直下で `~/.claude/bin/check-run -- env PYTHONPATH=$PWD/src <本体>/.venv/bin/python -B -m pytest -p no:cacheprovider -q <対象>`。最初に `env PYTHONPATH=$PWD/src <本体>/.venv/bin/python -c "import quotacanvas,sys;print(quotacanvas.__file__)"` で worktree の src が読まれていることを確認する。
- 関連テストを中心に回し、最後に Python 全体を1回: `~/.claude/bin/check-run --timeout 900 -- env PYTHONPATH=$PWD/src <本体>/.venv/bin/python -B -m pytest -p no:cacheprovider -q`。修正前から失敗するのは `tests/test_hooks.py::test_run_loop_connects_hook_runner[False]` の1件だけ（WU-D が直す）。
- Swift: `~/.claude/bin/check-run --timeout 1200 -- bash app/scripts/test.sh`。Node: `~/.claude/bin/check-run -- node --test <対象>`。

## commit

- 担当の変更だけを `git add <パス>` で stage し、機能ごとに commit（push はしない）。作者設定はリポジトリの既存設定のまま（noreply アドレス）。
- メッセージは日本語。1行目は `fix(scope): 要約` などの既存形式、空行の後に「変更理由:」「変更内容:」「検証:」の3項目（実際に行った検証と結果だけを書く）、最後に空行と `Co-Authored-By: GPT-6.1 Terra (Codex) <noreply@openai.com>`（モデルが違えば実際の名前）。複数行は一時ファイルに書いて `git commit --file` で渡し、`git log -1 --format=%B` で確認。
- 公開リポジトリ: 絶対パス（`/Users/...`）、ユーザー名、メール、トークンをコード・テスト・commit に書かない。commit 前に `git diff --cached | grep -nE '/Users/|@[a-z0-9-]+\.[a-z]|sk-|token'` で確認する（既存の正当な `token` 語は可）。

## 最終返答（20行以内）

ブランチ名、commit の hash と1行目、変更ファイル、担当IDごとの結果（完了／部分／未対応と理由）、実行した試験と結果（件数）、方針から変えた点、残る懸念。
