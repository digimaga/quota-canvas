# 配布・導入・復旧の静的監査

対象: 5b611ee のルート直下の指定ファイル、docs/cross-platform.md、scripts 配下（preview_render.py を除く）。静的確認のみであり、テスト・実機・外部通信は実行していない。優先度は影響に基づく目安。

## 指摘

1. 高: アンインストールが停止失敗を成功扱いにする。
   - 箇所: scripts/install-agent.sh:22-25、scripts/install-auto-update.sh:12-15。README.md:126-127、README.ja.md:126-127 は解除できると案内。
   - 条件: 対象の LaunchAgent が稼働中に `launchctl bootout` が権限等で失敗する。期待は失敗を知らせ、停止対象の定義を残すこと。実際は stderr と終了コードを捨て plist を削除し `removed` を表示する。常駐処理または自動更新が動き続ける可能性があり、復旧に必要な定義も消える。
   - 根因: 未登録とその他の失敗を区別しない `|| true`。修正案: 両インストーラの停止処理で未登録を明示的に判定し、それ以外の失敗なら plist を残して非 0 とする。回帰: launchctl のスタブで停止失敗・未登録・成功をそれぞれ模擬し、終了値と plist 保持・削除を確認。確度: 高（コード上の制御フロー、実機未検証）。

2. 中: 再インストール時に新しい登録が失敗すると旧サービスの復旧情報が失われる。
   - 箇所: scripts/install-agent.sh:65-68、scripts/install-auto-update.sh:49-52。
   - 条件: 既存登録があり bootout が成功した後、bootstrap が失敗する。期待は利用者が旧設定に戻せること。実際は旧 plist を新しい内容で置換した後に終了し、旧サービスは停止したまま。異なるチェックアウトからの再登録では元の実行パスも失われる。
   - 根因: 検証対象は XML 構文のみであり、停止・置換・登録を失敗時に戻さない。修正案: インストーラ入口で旧 plist と登録状態を保持し、bootstrap 失敗時に安全に復旧を試み、復旧失敗も報告する。回帰: bootout 成功後の bootstrap 失敗をスタブで作り、旧 plist と復旧試行を確認。確度: 高（復旧の成否自体は環境依存）。

3. 中: Muse の CLI 設定例が現行実装と矛盾する。
   - 箇所: README.md:122、README.ja.md:122。対照: config.example.toml:275-278、src/quotacanvas/providers/muse.py:682-683、src/quotacanvas/cli.py:1917-1918。
   - 条件: README に従って `quota-canvas set-key muse` を実行。期待は Cookie を保存して Muse を使えること。実際は `needs_key=False` のためキー不要として終了し、取得はアプリ側のログインと取り込みを必要とする。
   - 根因: 認証方式変更後に日英 README のコマンド例が残存。修正案: 双方の例を現行のアプリ内ログイン案内に変更する。回帰: README の Muse 説明と provider 定義を照合する文書確認。確度: 高。

4. 中: 開発用テストの案内だけでは新規環境に pytest がない。
   - 箇所: README.md:435-438、scripts/setup.sh:17-35、pyproject.toml:10-15。README.ja.md:429-431 にはテスト入口自体がない。
   - 条件: 新規 venv で setup のみ実行して英語 README の `.venv/bin/pytest` を実行。期待はテスト起動方法が分かること。実際は直接依存に pytest がなく、実行ファイルが作られる保証がない。日本語利用者には対応する説明がない。
   - 根因: 開発依存の導入方法と日英文書の同期が欠落。修正案: 開発用依存の明示的な入口を設け、両 README に同じ導入・実行手順を書く。回帰: 空の隔離 venv から文書の手順を実行してテスト起動を確認。確度: 高（第三者の偶然の間接依存は除く）。

5. 低: 初期導入の前提と失敗理由が不正確。
   - 箇所: README.md:78-84、README.ja.md:78-84、scripts/setup.sh:6-11,19-21,40-43、pyproject.toml:9。
   - 条件: Homebrew 不在、Python 3.11 未満、ネットワーク障害や pip のインストール失敗。手動導入には Homebrew と Python 3.11 以上が必要だが両 README は明記しない。さらに pip が存在しても取得等で失敗すると「pip がなく uv もない」と一律に表示する。
   - 根因: 手動導入の前提が配布アプリの前提と分離されず、失敗種別を単一メッセージにまとめている。修正案: 手動導入節に前提を追加し、setup の入口で利用可能性と実際の失敗を区別する。回帰: brew 不在、旧 Python、pip 自体は存在するが失敗するスタブで終了値と案内を確認。確度: 高。

## 対象別の確認と限界

- .gitignore: venv、ローカル設定、環境変数ファイル、ログ等を除外。無視規則は既追跡ファイルや別名の秘密情報の検知を保証しない。
- AGENTS.md / CLAUDE.md: 公開リポジトリでの個人情報・秘密・実利用データの禁止、機器境界、機械固有情報の置き場を確認。実際の commit 内容は本監査の対象外。
- LICENSE: MIT の許諾文と著作権表示を確認。法的な権利関係の検証はしていない。
- pyproject.toml: Python 3.11 以上、実行入口 2 件、固定コミットの USB 依存と画像・USB 依存、ロケール同梱指定を確認。依存の実際の解決・取得は未確認。
- README.md / README.ja.md: 手動・配布アプリの導入、常駐、更新、Muse と開発テストを照合。サービス別の全仕様を実サービスで検証していない。
- config.example.toml: 構成説明、既定値、外部フックと Muse 認証案内を確認。全設定値の実装との完全一致は未確認。
- docs/cross-platform.md: Windows が未実装・未検証である旨、設定更新と通知境界の方針を確認。将来計画文書であり OS 実行の証拠ではない。
- scripts/setup.sh: brew・venv・pip/uv の選択とエラー表示を確認。実際の依存導入は未実施。
- scripts/install-agent.sh / install-auto-update.sh: plist のエスケープ、停止、生成、登録、削除の順序を確認。LaunchAgent の実稼働検証は未実施。
- scripts/auto-update.sh: main・既存差分・早送り制約、依存再導入の保留、再起動失敗時の再試行と SHA 保存を確認。実際の remote・launchd・同時実行は未検証。
- scripts/tests/test_scripts.py: 一時ディレクトリと launchctl/git/pip スタブを使うこと、再導入・再起動失敗の試験を確認。削除時の停止失敗と新規登録失敗後の旧状態復旧は未試験。スタブは実際の launchd 動作を保証しない。
- scripts/preview_render.py は別担当のため対象外。監査対象外の実装は指摘の裏付けに必要な箇所のみ参照した。
