# quota-canvas

[English](README.md) | 日本語

Claude / Codex / GLM / Grok / Gemini / OpenRouter / DeepSeek / Kimi / Kimi Code / OpenCode Go / Devin / Muse / OpenDesign / Command Code / Vercel Token Pass / Fireworks Nexus の利用枠の残量とペースを、Mac のデスクトップやメニューバー、または任意の TURZX 9.2" USB 画面に表示する macOS アプリ。

![macOS のデスクトップに埋め込んだ QuotaCanvas のパネル](docs/images/desktop-ja.png)

壁紙のようにデスクトップに埋め込まれ、アイコンはその上に、ウィンドウはいつも通り手前に出る。

## できること

- パネルをデスクトップに埋め込み、表示するディスプレイ・8 か所の位置・幅・不透明度・アイコンの手前 / 奥を選べる。
- メニューバーで推薦、利用枠のカード、リセット権（Codex と GLM の Reset Card）を確認できる。
- 利用枠の状態、設定済み認証情報の認証切れ、リセット前に余る見込みの長い窓を通知する。
- 利用ペース、枯渇予測、履歴を表示する。
- 公式 status ページ（Claude / OpenAI(Codex) / Gemini）の障害を、サービス名の横の小さな印で知らせる。情報提供だけで、振り分けや推薦の判定は変えない。
- 手動配置にカレンダーパネル（≥ 1 日の窓のリセット日に印、週の始まりは日曜 / 月曜から選択）を置ける。
- 2 段の小パネルに 2 本目の細いバーを出せる。レイアウト設定でパネルごとに表示の有無と窓を選べる（自動はメインより短い窓を選び、メインが 1 日未満なら最短の 1 日以上の窓＝週間など）。既定では OpenCode Go・OpenDesign Go・Gemini・Devin・Kimi Code・Vercel Token Pass・Fireworks Nexus で表示。2 本目に長い窓を出していてその方が状態が悪いときは、カードのバッジもそちらに合わせる。
- Claude Code / Codex プラグインで、残量とペースに基づく AI ワーカーの振り分けを支援する（上級者向け）。

## 対応サービス

| サービス | 表示する内容 | 必要な認証 |
| --- | --- | --- |
| Claude | 5 時間・週間・モデル別週間の利用枠 | ログイン済み Claude Code のキーチェーン認証情報 |
| Codex | 利用枠とリセット権 | ログイン済み Codex CLI の認証情報 |
| GLM | トークン・クレジットの利用枠、MCP の時間枠、残りクレジット、リセット権（Reset Card） | キーチェーンの API キーまたは `ZAI_API_KEY` |
| Grok | 利用枠と製品別内訳 | ログイン済み Grok CLI の認証情報 |
| Gemini | Antigravity の週間・5 時間枠（プランが返すモデル別の週間枠（例: Argon）と、Antigravity 経由の Claude / GPT を含む） | Antigravity CLI（`agy`）のログイン |
| OpenRouter | API キーの利用枠または利用額 / 上限残額、取得できる場合はアカウントのクレジット残高 | キーチェーンの API キーまたは `OPENROUTER_API_KEY` |
| DeepSeek | アカウント残高 | キーチェーンの API キーまたは `DEEPSEEK_API_KEY` |
| Kimi | グローバル版 USD アカウント残高 | キーチェーンの Moonshot API キーまたは `MOONSHOT_API_KEY` |
| Kimi Code | 5 時間枠と、会員全体で共有する月間枠。週間枠は API が値を返すときだけ（初期状態はオフ） | キーチェーンの Kimi Code API キーまたは `KIMI_CODE_API_KEY` |
| OpenCode Go | 5 時間・週間・30 日の利用枠 | キーチェーンの API キー、`OPENCODE_API_KEY`、または opencode CLI のログイン（`~/.local/share/opencode/auth.json`） |
| Devin | 日次・週間の利用枠と、取得できる場合は追加利用残高 | キーチェーンの API キー、Devin CLI のログイン（`~/.local/share/devin/credentials.toml`）、または Devin デスクトップアプリのログイン（`state.vscdb`） |
| Muse | 週間の利用枠と追加トークン残量 | メニューバーアプリ内の muse.ai ログイン（WebKit セッション。アプリが 5 分ごとに取得） |
| OpenDesign | 5 時間・7 日の利用枠と、取得できる場合は残高（USD） | OpenDesign CLI のログイン（`vela login`、`~/.amr/config.json`）または `VELA_CONTROL_KEY` |
| Command Code | 5 時間・週間・月間（課金期間のクレジットのプール）の利用枠と、ある場合は追加購入・無料クレジットの残り | キーチェーン、環境変数 `COMMANDCODE_API_KEY`、または `cmd login` のログイン（`~/.commandcode/auth.json`） |
| Vercel Token Pass | 課金期間ごとの月間枠と、対象プランの 5 時間枠 | キーチェーンの API キー、または `AI_GATEWAY_API_KEY` |
| Fireworks Nexus | 契約に含まれる月間枠と 5 時間枠 | キーチェーンの Nexus API キー、または `FIREWORKS_API_KEY` |

OpenRouter / DeepSeek / Kimi / Kimi Code は公開 API 仕様に基づく実装で、実アカウントでは未検証。詳しくは[認証情報](#認証情報)を参照。

## DMG からインストール

Apple Silicon、macOS 14 以上に対応。Homebrew や Python のインストールは不要。

1. [最新リリース](https://github.com/digimaga/quota-canvas/releases/latest)から `QuotaCanvas-<バージョン>.dmg` をダウンロードする。
2. DMG を開き、QuotaCanvas.app を隣の「Applications」フォルダにドラッグする。
3. 「アプリケーション」フォルダから QuotaCanvas を開く。Apple の公証を受けていないため、初回は「開発元を確認できません」などと出て開けない。次の手順で許可する。
   - macOS 15 以降: 「システム設定 > プライバシーとセキュリティ」を開き、下の方にある QuotaCanvas の「このまま開く」を押す。
   - macOS 14: Finder で QuotaCanvas を右クリックして「開く」を選ぶ。
4. メニューバーにゲージのアイコンが出る。「設定… > サービス」で表示するサービスを選び、API キーが要るサービスはキーを入れる。
5. 「設定 > デスクトップ」で「デスクトップに表示」をオンにする。TURZX 画面を使わない場合は「設定 > 表示」で「TURZX 画面を使う」をオフにする。任意の TURZX 画面を使う場合は [TURZX 画面](#turzx-画面任意) を参照。

更新するときは、新しい DMG の QuotaCanvas.app を同じように Applications へドラッグして置き換える。

設定の「表示」で同梱エンジンの常駐と TURZX 画面の使用を切り替えられる。リポジトリ版 LaunchAgent が残っている場合、同梱エンジンは自動起動しない。

DMG をビルドするには Swift Command Line Tools を用意し、`cd app && ./scripts/build.sh && ./scripts/make-dmg.sh` を実行する。成果物は `app/build/` に作られる。エンジンを同梱しない開発用ビルドは `./scripts/build.sh --no-engine`。

アンインストールは、設定で「エンジンを常駐させる」をオフにしてからアプリを削除する。オフにせず削除した場合は `~/Library/LaunchAgents/com.digimaga.quota-canvas.app*.plist` の各ラベルを `launchctl bootout` で停止してから plist を削除する。

### v0.5.2 の主な変更

- Vercel Token Pass（課金期間ごとの月間枠と対象プランの 5 時間枠）と Fireworks Nexus（月間枠・5 時間枠）の利用枠表示および振り分けに対応した。
- Kimi Code の利用枠に対応した。5 時間枠と会員全体で共有する月間枠を表示し、週間枠は API が値を返すときだけ表示する（月間枠と併記された旧形式の値は除く）。初期状態はオフ。設定の「サービス」でオンにして接続先の地域を選び、Kimi Code 専用のキー（Moonshot のキーとは別）を入れる。
- デスクトップ配置と設定画面を刷新した。デスクトップ中心の 5 タブ構成になり、パレットからのドラッグ＆ドロップ配置・3 サイズ切替（スリムカード対応）・可変行高・空きマスの透過・カラーバッジ付きカレンダー表示に対応した。
- Antigravity CLI 1.5.22 以上は `agy usage --json` で読み、それより古い対応版は従来の `/usage` を使う。
- 取得の信頼性と精度を改善した。GLM の不正なリセット時刻は表示せず、Codex の週間使用率がリセット前に急に 0% 近くまで下がった場合は測り直してから反映する。使用率が欠けた枠を 0% とみなさず別アカウントへ直前値を引き継がないほか、5 時間枠のない Claude 契約を週間枠だけで判定できるようにした。
- 応答を使えないとき、Grok は対応版の CLI に限り `grok usage --json` を予備に使える。Claude は API の応答が不整合な場合に限り、CLI の `/usage`（倍率表示を含む）を予備に使える。[ステータスライン](#claude-のステータスライン任意)から渡した値は参考表示に使う。
- 月間窓の長さを暦月・実測基準に統一し、7 日以上の枠の序盤での早すぎる余剰判定を抑え、睡眠帯の壁時計切替と DST 計算の不具合を修正した。
- 用途別に担当を 1 つ選ぶ `routing pick` を追加し、同梱 `libusb` での最低対応 macOS 非互換を修正した。

詳しくは [v0.5.2 のリリースノート](https://github.com/digimaga/quota-canvas/releases/tag/v0.5.2)を参照。

### v0.5.1 の主な変更

- 「今すぐ画面に反映」で、更新依頼の受付と利用量の反映完了を区別して表示する。
- 自動取得と手動取得が重なると履歴の更新が失われる不具合を修正した。Claude や Codex から利用量が空で返った場合は、直前の正常な値を保持する。
- 設定の保存で未対応の項目やコメントが消える場合は、保存前に確認を求め、元の設定をバックアップする。
- OpenCode Go や Command Code Go などで、利用ペースの表示、振り分け、余り通知の判定を同じ 30 日枠の基準にそろえた。
- Gemini も残量や利用ペースに応じて振り分け先になる。「使い切り」モードで期限を省略した場合は、対象枠の次回リセットまで有効になる。
- Codex の利用枠を使い切った後も、有料クレジットの残高があれば振り分け先に含める設定を追加した。既定ではオフ。

詳しくは [v0.5.1 のリリースノート](https://github.com/digimaga/quota-canvas/releases/tag/v0.5.1)を参照。

## TURZX 画面（任意）

![TURZX 画面に表示した QuotaCanvas のパネル](docs/images/sample-ja.png)

TURZX 9.2 インチ USB セカンダリースクリーン（1920×462 IPS）。USB Type-C ケーブル 1 本で給電と通信を行う。macOS のディスプレイとしては認識されず、USB 機器「TURZX1.0」（VID `0x1cbe` / PID `0x0092`）として扱う。専用ドライバーは不要で、通信には `libusb` を使う。

[AliExpress で購入する](https://s.click.aliexpress.com/e/_c3EptWGn)（作者の手元で動作確認済み）

※ アフィリエイトリンク（広告）。購入額に応じて作者に紹介料が入り、購入価格は変わらない。

同じ見た目でも PID など内部仕様が異なる個体があり得るため、別の出品の動作は保証しない。

画面を使うには USB で接続し、「設定 > 表示」で「TURZX 画面を使う」をオンにする。1 分ほどで残量が表示される。

## 上級者向け

### 手動セットアップ

前提: macOS、Homebrew、Python 3.11 以上（`python3`）。既存の `.venv` を使う場合も Python 3.11 以上が必要。

```bash
./scripts/setup.sh
```

Muse はメニューバーアプリの「設定 → サービス → Muse」からログインする。

Homebrew の `libusb` を入れ、`.venv` にこのパッケージをインストールする。sudo は不要。

### turzx：画像を表示する

```bash
.venv/bin/turzx test                 # 向き確認用のテストパターン
.venv/bin/turzx show picture.png     # 横長画像を表示（1920×462 に合わせて拡大・切り抜き）
.venv/bin/turzx brightness 80        # 明るさ 0〜100
.venv/bin/turzx sync                 # 接続確認（応答を 16 進で表示。ASCII では "turzx_0001_0015" を含む）
```

Python から使う場合:

```python
from turzx import Screen
Screen().show(pil_image)   # 1920×462 の横長画像
```

画像は PNG で送る。デバイスが受け取るのは **縦向き 462×1920** のフレームで、`show` は横長 1920×462 の画像を `--rotation`（既定 90 度）だけ回転させる。1920×462 や 480×1920 をそのまま送ると表示が崩れる。縦向きの画像を回転なしで送るときは `show-raw` を使う。

### QuotaCanvas：利用枠の表示

利用枠を取得し、今のペースで使い続けるとリセット前に尽きるかを表示する。

```bash
.venv/bin/quota-canvas once                     # 1 回取得して表示
.venv/bin/quota-canvas run                      # 15 分ごとに取得・1 分ごとに再描画
.venv/bin/quota-canvas --no-screen --out a.png once   # 画面に送らず PNG だけ
.venv/bin/quota-canvas --only claude:weekly codex:weekly once   # 表示する枠を絞る
.venv/bin/quota-canvas config                   # 実際に使われる設定と窓 ID の一覧
.venv/bin/quota-canvas config --init            # 設定ファイルをひな形から作成
.venv/bin/quota-canvas detect --json            # 使えるサービスとプラン/窓を表示
.venv/bin/quota-canvas set-key glm              # GLM の API キーをキーチェーンに保存
.venv/bin/quota-canvas set-key openrouter       # OpenRouter の API キー
.venv/bin/quota-canvas set-key deepseek         # DeepSeek の API キー
.venv/bin/quota-canvas set-key kimi             # Moonshot の API キー
.venv/bin/quota-canvas set-key kimicode         # Kimi Code のキー
.venv/bin/quota-canvas set-key opencode         # OpenCode Go の API キー
.venv/bin/quota-canvas set-key devin            # Devin（Windsurf）の API キー
.venv/bin/quota-canvas set-key vercel           # Vercel AI Gateway の API キー
.venv/bin/quota-canvas set-key fireworks        # Fireworks Nexus の API キー
.venv/bin/quota-canvas pick                     # 今使う先を 1 行で表示（--json も可）
.venv/bin/quota-canvas export --output history.csv   # 保存済みの履歴を CSV で書き出す（--format json|csv）
.venv/bin/quota-canvas summary                   # 直近 7 日の窓ごとの履歴サマリ（--days N、--json も可）
./scripts/install-agent.sh                      # ログイン時に自動起動（--uninstall で解除）
./scripts/install-auto-update.sh                # 10 分ごとに main の新しい commit を取り込み、常駐を再起動（--uninstall で解除）
```

#### 設定とアプリ連携

設定ファイルは `~/.config/quota-canvas/config.toml`、ひな形は [config.example.toml](config.example.toml)。ファイルがなければ既定値を使い、`run` 中の変更は自動で読み直す。主な設定は次のとおり。

- `display.windows` は表示する窓の選択・順序、`display.brightness` / `display.night` は明るさと夜間減光、`display.paused` は一時停止。`display.sleep_with_mac`（既定 true）は Mac のスリープに合わせて画面を消灯・復帰し、スリープ中は取得しない。`display.gauge` は `"remaining"`（残量）または `"used"`（使用量）。
- `poll` は取得・再描画間隔、`pacing` はペース判定の閾値。`pacing.sleep` で睡眠帯を除いた起きている時間を基準にでき、`pacing.sleep.advice = "bedtime"` ならアドバイスの残り時間を寝るまでで表示する。
- `history.retention_days` は使用率の履歴（`history.jsonl`）を残す日数（1〜366、既定 35）。長くすると週次・月次の傾向を見られ、短くすると次の整理で古い行が消える。延ばしても既存の履歴は書き換えない。

- `service_status`（既定 `enabled = true`）は公式 status ページ（Claude / OpenAI(Codex) / Gemini）の障害情報を、画面のサービス名の横の小さな印と `status.json` の `service_status` に添える。情報提供だけで、振り分け・推奨・`gate` の判定は変えない。認証なしで 30 分に 1 回まで読む（失敗したときは 5 分後に再試行）。2 時間更新できない値は `unknown` にして印を消す。
- `providers.*.enabled` / `providers.*.windows` でプロバイダの有効・無効と表示する窓を指定する。窓が空の `[]` なら全部。`--only` / `--interval` / `--redraw` は設定ファイルより優先し、`--config PATH` で設定の場所を変えられる。

設定を保存すると未対応の項目やコメントが消える場合、アプリが確認を求める。保存を続けると、設定ファイルと同じ場所に元のファイルを `config.toml.bak-YYYYmmdd-HHMMSS` のような日時付きの名前で保存し、新しい順に 5 件を残す。

メニューバーアプリとの連携は [docs/app-contract.md](docs/app-contract.md) を参照。`run` は再描画のたびに `~/Library/Application Support/quota-canvas/` へ `status.json` と `frame.png` を原子的に書く。`display.paused = true` の間は画面に送らず、`status.json` だけを更新する。アプリは `detect --json` / `config --json` / `config --set-json` / `set-key` / `refresh` でエンジンを操作する。

`quota-canvas refresh` は同ディレクトリに `refresh-request` を作る。`run` が 1 秒以内に検知して再描画し、前回の取得から 30 秒以上経過していれば利用量も取り直し、30 秒未満なら前回取得の 30 秒後に延期する。設定の保存も 1〜2 秒で画面に反映される。窓がリセットした直後は、その resets_at の 30 秒後に通常の取得間隔を待たずに 1 回取り直す（429 のバックオフ中とスリープ中は除く）。取得が HTTP 502/503/504 や接続の一時的な失敗で終わったときは 1 回だけ短く再試行する。429 と本文を読み切れなかった失敗は再試行しない。

#### 取得失敗の診断

`quota-canvas doctor` は保存済みの取得結果と、ローカルで確認できる認証情報の有無を表示する。既定でオフライン・読み取り専用で動作し、利用枠の取得、認証情報の更新、エンジン状態の変更は行わない。`status.json` には診断用の任意フィールド `provider_fetches` が加わり、プロバイダごとの直近の取得結果と失敗種別が入る。

`--json` はレポートを JSON で標準出力に返し、`--output PATH` は新規ファイルに JSON を保存する。レポートには認証情報の値、非公開 URL、ローカルパス、任意のサーバー名、エラーの生データを含めない。終了コードは、取得失敗の報告を含めてレポートを出力できれば `0`、出力ファイルの作成・書き込みに失敗すると `1`、設定が不正なら `2`。

#### メニューバーアプリ

[app/](app/) の QuotaCanvas.app はエンジンの状態、推奨、画面プレビューを表示し、設定や一時停止、通知を操作できる。Swift 6.2 以上と macOS 14 以上で、`cd app && ./scripts/build.sh` により `app/build/QuotaCanvas.app` をビルドする。詳しくは [app/README.md](app/README.md)。

アプリが予期せず終了したとき（スリープ中に消えた・クラッシュ・kill）は、エンジンが `app-state.json` から検知して `open -g` で起動し直す（5 分に 1 回まで）。アプリ内で自分で終了したとき（メニュー・⌘Q）は `user_quit` が立つため起動し直さない。ログアウトや再起動のあとも、エンジンがアプリを起動し直す。

設定の「振り分け」タブでは、判定の有効化、残量の下限とデータの鮮度の設定、現在の判定の確認、使い切りモードの切り替え、ワーカーと窓の編集・並べ替えができる。Claude Code / Codex 用プラグインのインストールコマンドもコピーできる。

Vercel Token Pass と Fireworks Nexus の利用量を表示するには、サービス設定で有効にします。常駐エンジンだけを使う場合は、`[providers.vercel]` または `[providers.fireworks]` に `enabled = true` を指定します。

振り分けでは、ワーカー `vercel` に `["vercel:*"]`、`fireworks` に `["fireworks:*"]` を割り当てます。モデル台帳も同じ名前で登録し、実装に使うモデルは編集可にします。用途別の候補では、どちらも調査と実装に使います。いずれも T3 Code の DeepSeek V4.1 Flash 1214 接続を使います。Devin の T3 接続でも同じモデルを使えます（振り分け台帳のモデル名は `devinds`）。

#### 認証情報

- Claude はキーチェーン `Claude Code-credentials`、Codex は `~/.codex/auth.json`、Grok は `~/.grok/auth.json` を読む。GLM はキーチェーン `quota-canvas/glm`（`set-key glm` またはアプリの設定で保存）か環境変数 `ZAI_API_KEY` を読む。キーチェーンのキーが最優先。
- `QUOTA_CANVAS_DISABLE_KEYCHAIN=1` を設定すると、キーチェーンの読み出し・書き込み・削除を停止する。タイムアウトやアクセス失敗の後は、実行中のプロセスで該当項目の読み出しを 6 時間休止する。`security` コマンドを起動できない場合は全項目が対象。項目が見つからないだけなら休止しない。
- トークンの更新は各 CLI に任せる。Claude は既定の `providers.claude.token_refresh = "cli"` で、期限切れ間近または HTTP 401/403 のとき CLI の `/status` を PTY で開く。モデルへは質問せず利用枠を使わない（通常は 30 分に 1 回まで。更新されずに終わったときだけ短い再試行あり）。PTY を使えない、または確認のダイアログが出たときは `claude -p` に切り替えず失敗する（ただし `/status` 送信後に expiresAt が進んでいれば成功）。`"exec"` を明示したときだけ従来の `claude -p` で更新する（利用枠をわずかに使う）。`"off"` なら自動更新せず、401/403 では Claude の起動を促す。Codex は既定の `providers.codex.token_refresh = "cli"` で、auth.json が無いときまたは OAuth が 401/403 のとき `codex app-server` の account/read と rateLimits/read へ退避し、モデルを呼ばない。`"exec"` を明示したときだけ従来の `codex exec … ok`（枠を少し使う）で、`"off"` なら CLI を起動しない。Grok の `providers.grok.token_refresh` は期限切れまたは HTTP 401/403 のとき枠を使わない `grok models` を実行する。Grok の応答で内訳が使用量を報告しているのに本体の `creditUsagePercent` が欠けているときは、0% と偽らず取得失敗として扱う。
- Claude が CLI の `/usage` を PTY で開くことがあるのは、利用量 API の応答が不整合で、`token_refresh` が `"cli"` か `"exec"` の場合だけ。通信断、HTTP 429、5xx では `/usage` を起動しない。ステータスラインの値は参考表示で、自動の振り分けには使わない。Grok の billing の応答を使えないときは、`providers.grok.token_refresh = "cli"` と明記した場合に限り、Grok CLI 2.x の `grok usage --json` を 1 回試す。
- Claude の OAuth 利用量には、Opus・Sonnet・scoped model などモデル別の週間窓も含まれることがあります。これらは使い切ると Claude の利用を止めるため、振り分けと「今使う先」の判定材料に残します。Routines の週間窓はカードに表示しますが、Claude Code のコーディング枠ではないため、既定ワーカー・`claude:*`・「今使う先」では使いません（`[routing.workers]` で `claude:weekly_routines` を明示したときだけ判定に使います）。`seven_day_oauth_apps` は `seven_day` 自体が無い応答のときだけ通常の週間窓の fallback で、独立した OAuth Apps 窓ではありません。追加利用分と利用可能な Cloud credits は、応答にあるとき残高として表示します。
- OpenRouter / DeepSeek / Kimi はそれぞれキーチェーン `quota-canvas/openrouter` / `quota-canvas/deepseek` / `quota-canvas/kimi` を優先し、次に環境変数 `OPENROUTER_API_KEY` / `DEEPSEEK_API_KEY` / `MOONSHOT_API_KEY` を読む。公開仕様に基づく実装で、実アカウントでは未検証。Kimi はグローバル版 USD API を使う。
- Kimi Code は Kimi（Moonshot）とは別のサービス。`[providers.kimicode]` の `enabled = true` で有効にし、`region` を `"international"`（`api.kimi.ai`、既定）か `"china"`（`api.kimi.com`）から選ぶ。キーはキーチェーン `quota-canvas/kimicode`、次に `KIMI_CODE_API_KEY` を読む。
- OpenCode Go はキーチェーン `quota-canvas/opencode`（`set-key opencode` で保存）を優先し、次に環境変数 `OPENCODE_API_KEY`、次に opencode CLI のログイン `~/.local/share/opencode/auth.json` の `opencode-go` エントリの `key` を読む。取得できる窓は `opencode:5h`（5 時間）、`opencode:weekly`（7 日）、`opencode:30d`（30 日）。401/403 はキーが無効か、アカウントに OpenCode Go の契約が無いことを示す。キーが正しいことと、アカウントが OpenCode Go を契約していることを確認する。判定専用の `opencode:free` は `~/.claude/run/opencode-free-exhausted`（環境変数 `QUOTA_CANVAS_OPENCODE_FREE_EXHAUSTED_FILE` で差し替え）を読み、無料枠の制限中は戻る時刻まで使用 100%、制限が無いときは使用 0%・リセットなしの窓になる（この窓だけに結んだワーカーも通常どおり判定される）。
- Vercel Token Pass はキーチェーン `quota-canvas/vercel`、または `AI_GATEWAY_API_KEY` を使います。月間枠と、対象プランの 5 時間枠は、AI Gateway が返す使用量とリセット時刻で表示します。契約枠を使い切った時点で止める場合は Token Pass 専用キーで接続します。
- Fireworks Nexus はキーチェーン `quota-canvas/fireworks`、または `FIREWORKS_API_KEY` を使います。そのキーから見えるアカウントとユーザーをそれぞれ 1 件に特定し、月間枠と 5 時間枠を読み取ります。Nexus の利用量画面と同じ読み取り専用 API を使い、提供元の仕様変更で取得できなくなる場合があります。
- Devin はキーチェーン `quota-canvas/devin`（`set-key devin` で保存）を優先し、次に Devin CLI のログイン `~/.local/share/devin/credentials.toml` の `windsurf_api_key`（`api_server_url` が codeium.com・windsurf.com・devin.ai とそのサブドメインの `https://` のときだけ、そのホストを使う）、次に Devin デスクトップアプリの `state.vscdb` の `windsurfAuthStatus` エントリの `apiKey` を読む。取得できる窓は `devin:1d`（日次）と `devin:weekly`（7 日）。`hideDailyQuota` / `hideWeeklyQuota` が true なら対応する窓を出さず、`overageBalanceMicros` があれば追加利用残高（USD）として表示する。401/403 はキーが無効であることを示す。キーが Devin のアカウントのものか確認する。判定専用の `devin:free` は `~/.claude/run/devin-ratelimit`（環境変数 `QUOTA_CANVAS_DEVIN_FREE_LIMIT_FILE` で差し替え）を読み、無料モデルの制限中は戻る時刻まで使用 100%、制限が無いときは使用 0%・リセットなしの窓になる。
- Muse はメニューバーアプリが必須。エンジンから muse.ai の `fetchSubscriptionAction` への POST は 403 で拒否されるため、アプリが専用 WebKit セッション（設定 → サービス → Muse の「muse.ai にログイン」）で同じ fetch を 5 分ごとに実行し、応答を `quota-canvas muse-ingest` に渡して `muse-usage.json` に書く（本文・Cookie は残さない）。fetch はそのファイルを読むだけ。ファイル無し・`logged_out`・20 分超で取得失敗。Action ID は `quota-canvas muse-action-id` がページの preload / script src の chunk を優先し、8 本ずつ並列に読んで探す（キャッシュ。POST が 401・403・429 以外の 4xx（404・409 など）なら `--refresh` で 1 回取り直す）。429 は従来どおり失敗だが、同じバッチで先に取得済みの ID は捨てない。窓は `muse:weekly`（7 日）。追加トークンは残高行（`追加のトークン 残り NN%`、`currency` は `TOKENS`）。
- OpenDesign は公式 CLI のログインを読む。環境変数 `VELA_CONTROL_KEY` が最優先（apiUrl は `VELA_API_URL` か既定の `https://amr-api.open-design.ai`）、次に `{AMR_HOME または ~/.amr}/config.json` の `controlKey`（プロファイルは `AMR_PROFILE`、無ければ `"prod"`、それも無ければ唯一のエントリ）。CLI は `npm install -g @powerformer/vela-cli` で入れて `vela login` する。apiUrl は https のみ受け付ける。取得できる窓は `opendesign:5h`（5 時間）と `opendesign:weekly`（7 日）。`wallet.balanceUsd` があれば残高（USD）として表示する。401/403 はログイン切れなので `vela login` でログインし直す。
- Command Code はキーチェーン `quota-canvas/commandcode`（`set-key commandcode` で保存）を優先し、次に環境変数 `COMMANDCODE_API_KEY`、次に `cmd login` のログイン `~/.commandcode/auth.json` の `apiKey` を読む。公式 CLI の `/usage` と同じ非公式の `alpha` エンドポイント（`/alpha/billing/credits` と `/alpha/billing/subscriptions`。変わる可能性がある）を使う。取得できる窓は `commandcode:5h`・`commandcode:weekly`（ドル建てクレジットの上限。最初のリクエストで開くので、それまでリセット時刻は空）と `commandcode:30d`（プランの月間クレジットを課金期間で使い切るプールとして）。subscriptions が一時的に失敗したときは、同じ API キー・org ですでに読んだ購読が同じ請求期間の途中ならそれだけを使って月間の窓を保つ。401/403 や解約では前回の購読を使わない。追加購入・無料クレジットは USD の残高として出す。401/403 はログイン切れ（`cmd login` し直し）。
- Gemini は Antigravity CLI から取得する。1.5.22 以上は `agy usage --json`、それ未満は `agy -p "/usage" --output-format json --print-timeout 90s` を使う。実行前に `agy --version` を確かめ、1.1.11 未満や版を読めないときは利用量を取りに行かない（古い版はスラッシュコマンドをモデルへのプロンプトに変えてしまうことがある）。実行時は `open` / `xdg-open` の一時的な失敗スタブを PATH の先頭に置き、ログイン切れでブラウザが開かないようにする。モデルを呼ばず枠を消費せず、トークンも agy が更新する。`providers.gemini.token_refresh` は旧設定との互換用で現在は使われない。窓は `gemini:weekly`、`gemini:5h`、Antigravity 経由の Claude / GPT の `gemini:claude` と `gemini:claude_5h`、およびプランが返すモデル別の週間枠（`gemini-<モデル名>-wtu-weekly` の形のバケットは `gemini:<モデル名>` になり、`agy` が返したものだけ窓になる。たとえば Argon なら `gemini:argon`）。現在の Google AI Ultra の応答ではモデル別のバケットは返らず（2026-12-10 に確認）、上の窓だけが現れる。プランがモデル別のバケットを返せば、動的に窓として拾う。パネルに出るのは主枠＋サブ窓 3 行までなので、窓が多いときはレイアウト設定で表示する窓を選ぶ。プラン名はキーチェーン service `gemini` / account `antigravity` のトークンで取得できれば表示し、取れなければ「Gemini」とする。

#### Claude のステータスライン（任意）

Claude Code のステータスラインのスクリプトを使っている場合は、受け取った JSON を Quota Canvas にも渡せる。Quota Canvas は Claude Code の設定を変更しない。bash のスクリプトなら、先頭に次の行を足す。後ろの処理は同じ JSON を stdin から読めるので、書き換えなくてよい。

```bash
input=$(cat)
printf '%s' "$input" | /Applications/QuotaCanvas.app/Contents/Resources/engine/bin/quota-canvas claude-statusline >/dev/null 2>&1 || true
exec <<<"$input"
# この下は今のステータスラインの処理のまま。
```

手動セットアップの場合は、代わりに `.venv/bin/quota-canvas` をフルパスで指定する。追加した行は何も表示しない。`$input` は端末やログに出さない。保存するのは 5 時間と週間の `rate_limits`、受け取った時刻、現在のログインの指紋だけ。入力には観測時刻もアカウント名も無いので、この値は短時間の参考表示にとどめ、自動の振り分けには使わない。

#### API キーを使う追加アカウント

`glm`、`opendesign`、`commandcode`、`opencode`、`devin`、`openrouter`、
`deepseek`、`kimi`、`vercel`、`fireworks` は `[providers.<provider>.accounts.<name>]` で追加アカウントを
設定できます。ID は `<provider>@<name>` です。たとえば
`[providers.glm.accounts.work]` に `enabled = true` を設定し、
`quota-canvas set-key glm@work` で専用キーをキーチェーンに保存します。
有効・無効はアカウントごとに設定するため、`[providers.glm]` の
`enabled = false` で親の GLM を無効にしても、有効な `glm@work` の利用枠は取得します。

追加アカウントは CLI で確認できます。`layout.panels` に明示すると TURZX 画面に
表示されます。メニューバーには表示されません。
振り分けには `[routing.workers]` に `glm-work = ["glm@work:*"]` のように
アカウント ID を明示したときだけ使われます。利用枠はアカウントごとに表示し、
合算や API キーの自動選択・ワーカーへの注入は行いません。

#### 履歴・ペース・推薦

- 履歴は `~/Library/Application Support/quota-canvas/history.jsonl` に既定 35 日分（`[history] retention_days` で 1〜366 日）保存し、日別棒グラフと直近 24 時間の速度に使う。履歴が始まる前の日は「?」。
- 保存した履歴は `quota-canvas export`（JSON / CSV）で書き出し、`quota-canvas summary [--days N] [--json]` で窓ごとの傾向（最新の使用率・期間内の変化・平均ペース・前回の期間）を読める。どちらも保存済みファイルを読むだけで、サービスへの取得はしない。履歴が「存在するのに」読めないときは終了コード 1、まだ無いときは空の結果で成功する。
- 判定は窓全体の平均速度と直近速度を半々に混ぜて予測する。リセット前に 100% に届くとペース超過。届かないときは、予測の使い残し E（100 − リセット時の予測使用率）を、残り時間の割合 q（睡眠帯を設定していれば起きている時間で数え、0〜1 に収める）に応じた許容幅 `end_tolerance + (early_tolerance - end_tolerance) * q`（既定は 2 と 10 ポイント）と比べる。E が許容幅より大きければ余裕あり、許容幅の半分以下なら適正ペース、その間は順調。旧設定の `pacing.tight` / `pacing.on_track` は読み込むが判定には使わない。経過 3% 未満かつ使用 5% 未満はリセット直後。直近 2 時間の使用増加が 1% 以上、かつ速度が混合速度の 1.5 倍以上で、そのままではリセット前に尽きるときは黄色のアドバイスに枯渇時刻を表示する。同じサービスの 5 時間枠などが先に尽きるときもアドバイスで触れる。文言は `src/quotacanvas/render.py` の `advice_text()` で決まる。
- 英語表示では「余裕あり」を `Spare`、「適正ペース」を `Maxing out` と表示する。
- リセットのたびに最終使用率を `periods.jsonl` に窓ごとに最新 20 件保存し、次の期間のカードに前回の残量を表示する。
- 窓のリセット時刻を過ぎると、API がリセット前の値を返し続けていてもリセット済み（使用 0%、次のリセットは窓の長さから推定）として表示と判定を行う。
- ヘッダと `pick` は今使う先を表示する。点数はリセット時に使われず消える見込み量 × 窓の長さ ÷ リセットまでの時間。ペース超過・残り 5% 未満・取得失敗中・リセット待ちのサービスと、コーディングに使えない Muse（チャット用）は選ばず、同じサービスの 1 日未満の窓が残り 20% 未満なら点数を半分にし、期限 24 時間以内のリセット権（Codex・GLM）があれば点数を 1.5 倍にする。`pick` は `status.json` がないか 20 分より古い場合、画面に送らず利用量を一度取得する。

### 外部イベントフック（上級者向け）

`run` は `status.json` に選んだ変化が現れたとき、ユーザーが設定したコマンドを
起動できる。既定は OFF。実行ファイルは絶対パスで指定し、引数は固定文字列だけ
使える。shell は挟まない。

```toml
[hooks]
enabled = true
events = ["status", "reset", "burst", "credit"]
argv = ["/absolute/path/to/hook", "--fixed-argument"]
```

フックは `run` が `status.json` の保存に成功したあとだけ評価する。`once`、
`routing`、通知計画では起動しない。コマンドは shell を使わず直接実行され、
環境変数は固定の最小限の `PATH` だけで親の環境は引き継がない。標準出力と
標準エラーは捨て、5 秒で止める。

標準入力には 1 行の JSON を渡す。起動前に 4 KiB に収まることを確認する。
例:

```json
{"version":1,"kind":"status","key":"<sha256-digest>","provider":"codex","window":"codex:weekly","status":"over"}
```

イベント種別に応じて `resets_at`、`burst_exhausts_at`、`expires_at` も入る。
`key` は常に SHA-256 digest。カード全体、表示名、エラー文、リセット権のタイトルは
送らない。

配送は best-effort なので、hook コマンドは、同じイベントを複数回受けても結果が
変わらない冪等なものにし、イベントが届かない場合も許容できるように作る。
エンジン起動後、フックを再有効化したあと、
設定を再読込したあとの最初のスナップショットは基準値として記録するだけで送らない。
設定再読込を検知した時点で、まだ起動していない旧設定世代のコマンドはすぐ無効にする。
通常動作中の 1 つのエンジンでは hook は同時に 1 本だけ実行する。ただし、限られた
待ち行列が満杯、best-effort のプロセス間実行ロックの競合、台帳が使えない、終了処理中
などではイベントを捨てる。捨てたキーは同じ run の中で後から再評価しない。再起動後は
その時点の状態を新しい基準値にするので、取りこぼしたイベントをさかのぼって送らない。
親プロセスのクラッシュ、複数の `run` プロセスの重なり、別データディレクトリ、ロックを
無視するプログラムまでは厳密には保証しない。

`hooks-ledger.json`（所有者のみ `0600`）は二重実行を防ぐ digest キーと期限を保存する。
`.hooks-ledger.json.lock` が台帳更新を直列化し、`hooks-execution.lock`（同じく所有者のみ）
が非ブロッキングの best-effort 実行ロックになる。読めない・壊れた・未知 version / 形式の
台帳は内容を残したまま上書きせず、ファイルを直すか消すまで hook の実行を見送る。

### AI ワーカー振り分け（routing）

複数の AI サブスクの枠を無駄なく使うため、コーディングエージェントが残量とペースから作業を回すワーカーやモデルを選べるようにする。判定は情報であり、エンジン自体はワーカーを起動・停止しない。既定は OFF。

#### 有効化とワーカーの定義

`config.toml` に次のように設定する。窓 ID は `config` で確認できる。

```toml
[routing]
enabled = true
floor_percent = 5
floor_hours = 24
stale_minutes = 20
# use_credits = ["codex"]          # 上限到達後もクレジット残高で使い続ける（有料。既定は空）
# short_over_margin_minutes = 30   # 省略時は窓長の 10%
# long_over_margin_minutes = 120  # 24 時間以上の窓でリセット前に許す超過の猶予

[routing.workers]
claude = ["claude:*"]
gemini = ["gemini:weekly", "gemini:5h"]
# agclaude = ["gemini:claude", "gemini:claude_5h"]  # Antigravity 経由の Claude / GPT
# argon = ["gemini:argon"]                         # モデル別の窓。プランが返すときだけ
```

各ワーカーは窓 ID のリストで定義し、末尾の `*` は前方一致。並び順は `routing line` の表示順。内訳窓（`part_of`）は判定しない。`[routing.workers]` を省略または空にすると、取得したプロバイダごとに独立窓をまとめて 1 ワーカーにする。既定の `gemini` には Antigravity 経由の Claude / GPT の窓と、プランが返すモデル別の窓（Argon など。返るときだけ現れる）も含まれるため、分けたい場合は明示する。各ワーカーは対象窓のうち最も厳しい判定を採用し、同順位なら残量の少ない窓を代表にする。

ワーカー名は 1〜40 文字の英数字、`.`、`_`、`-` を使う。`config --json` は表示順を `routing.worker_order` にも出力する。`config --set-json` では `routing.workers` に `{"name": ..., "windows": [...]}` の配列も使え、配列の順序が優先される。オブジェクト形式では `worker_order` で順序を指定できる。

ワーカーは監視のみにもできる（`routing mode NAME off`、またはアプリの「振り分け」タブの「監視のみ」）。監視のみのワーカーも取得と表示は続くが、判定は `stop`（`routing line` では `monitor only` と出る）になり、`routing check` は使い切りと同じく exit 3。その provider を使うワーカーがすべて監視のみなら、カードはペースの状態語の代わりに中立色の「監視のみ」バッジを出し、「今使う先」の候補からも外れる（routing が有効なとき）。残高専用の OpenRouter・DeepSeek・Kimi は設定できない。Muse のワーカーは設定に関係なく自動で監視のみになり、変更はできない（アプリにはモード選択ではなく固定の説明が出る）。Gemini は利用枠と設定に応じて振り分けを判定する。表示だけに使う場合は、対象ワーカーを「監視のみ」にする。

任意で、モデル台帳を設定の順に書くと、モデルごとに使う枠・編集の可否・役割・呼び方をセッション開始時に出せる。

```toml
[routing.models.terra]
workers = ["codex"]          # 消費するワーカー（複数なら全部見る）
roles = ["impl"]             # impl（実装）/ review（レビュー）/ consult（相談）
edit = true                  # 編集できるか（既定 false）
invoke = "codex-run --model example"   # 呼び方（任意、160 文字まで）
note = "差分は commit 前にレビューする"   # 特徴（任意、120 文字まで）

[routing.models.reviewer]
workers = ["codex"]
roles = ["review"]
```

`roles` に `"impl"` と `"review"` の両方を書けば、そのモデルを実装にもレビューにも使えます（メニューバーアプリの「振り分け」タブの「モデル（使う / 使わない）」で、モデルごとのスイッチと実装・レビューのチェックを切り替えられます。最後の 1 つの役割は外せず、使わないときはスイッチをオフにします）。`enabled = false` にしたモデルは台帳にも review 候補にも出さず、routing が有効なときは `routing check` も判定せずに exit 3 にします（既定 true）。

`routing line` は 1 行目を今までどおりに出し、続けて台帳を出す。

```text
quota: codex=boost(70%) (12:00時点)
models: (役割 impl=実装 review=レビュー consult=相談。判定は使う枠の悪い方)
- terra: boost[codex=boost] 編集可 impl | codex-run --model example | 差分は commit 前にレビューする
- reviewer: boost[codex=boost] 読み取り review
review: 使える 1（reviewer）。このモデルが実装した差分はレビュー役がいない
```

モデルの判定は使うワーカーの悪い方。判定できないワーカーは `?` で、レビュー役の数には入れる。review の役割を持つモデルが全員 stop になると、`review:` の行が警告になる。`routing check` はモデル名も受け付ける（ワーカー名と重なったらワーカーを優先）。常駐は台帳の行を status.json の `routing.model_lines` に書き、`routing.line` は 1 行のまま変えない。

#### 判定

| 判定 | 意味と条件 |
| --- | --- |
| `stop` | 枠を使い切った、または残量が `floor_percent`（既定 5%）未満。残量による `stop` は、リセットまで `floor_hours`（既定 24 時間）以上ある窓とリセット時刻が不明な窓だけに適用する（`floor_hours = 0` なら常に適用）。 |
| `reserve` | ペース超過でリセット前に尽きる見込み。可能なら別のワーカーを優先する。短い窓は下記の例外あり。 |
| `go` | 順調（24 時間以上の窓）またはほぼ使い切るペース。窓のペース判定自体が不明な場合も `go`。 |
| `boost` | 使い残しが見込まれる、リセット直後、24 時間未満の窓で順調、または使い切りモードが有効。積極的に使う候補。 |
| `unknown` | 対象窓なし、プロバイダの取得エラー、古いデータなどで判定できない。fail-open のため起動は止めない。 |

24 時間以上の窓（`length` が分かるもの）では、`burst_exhausts_at`（直近 2 時間の勢いでの枯渇見込み）が now より後かつリセットまで `long_over_margin_minutes` を超えて前なら、ペース判定が over でも（`over_near_reset` より優先して）`reserve`（理由 `burst`）にする。`fresh` は対象外。同じリセットの間は最大 30 分その判定を保つ（`routing.burst_holds`）。

**24 時間未満の窓（5 時間枠など）** は繰り越しがなく、リセットでちょうど使い切るのが理想なので扱いを変える。猶予 margin を `short_over_margin_minutes`（省略時は窓長の 10%。5 時間なら 30 分）とし、ペース超過でも枯渇見込みがリセットの margin 未満前なら `go`、それより早ければ `reserve`。一度 `reserve` になった窓は、同じリセットまでの間は margin の 2/3 を切るまで `reserve` を保つ（判定が行き来しないように `status.json` の `routing.holds` に記録する）。残量による `stop` は、リセットまで margin 以上ある間だけ適用し、それより後は 0% まで使う。

24 時間以上の窓では、ペース超過でも枯渇見込みがリセットの `long_over_margin_minutes`（省略時 120 分）以内前なら `go`。残量の下限による判定はこれより優先する。使い残しで `boost` になった窓は、同じ窓 ID・同じリセットの間は E が許容幅の 75% 以下に下がるまで `boost` を保つ（`stop` と `reserve` が優先）。この状態は `routing.spare_holds` に記録する。

使い残し・短い窓の順調による `boost` でも、使用率がペース線（`status.json` の `ideal_used`。経過時間どおりに使ったときの使用率）より上なら `go`（理由 `ahead_of_pace`）にする。`fresh` と使い切りモードの `boost` は従来どおりで、`ideal_used` の無い古い status.json でも従来どおりに判定する。

**base quota の例外（OpenCode Go と Command Code Go）**: どちらも 5 時間・週間・30 日月の 3 つの制限窓があり、30 日枠（`opencode:30d` / `commandcode:30d`）を実質の月間上限（base quota）、5 時間と週間を短期のレート制限として扱う。追加アカウント（`opencode@work` / `commandcode@work` など）も含めてアカウントごとに、そのアカウントの 30 日枠と短期窓の両方が対象窓に含まれるときは、自身の判定が `stop` ではない短期窓を worst-of の比較から外す。このため通常の代表判定は 30 日枠に従い、短期窓は `stop`（使い切り・下限割れ）のときだけ比較に残って普通は勝つ。pace over・burst・端数だけでは 30 日枠を上書きしない。名指しした `opencode:free` や、混合ワーカー内のほかの provider など、短期レート制限以外の窓は比較に残る。同じアカウントに 30 日枠と短期窓が揃っていないときは従来どおり worst-of。この例外が適用されたとき、テキスト行の余り（slack）は代表窓のものを使い、代表窓で計算できないときは出さない（窓ごとの最小値にはしない）。

データの鮮度は既定 20 分（`stale_minutes`）。対象プロバイダの窓に古い `fetched_at` や `stale_error` がある場合も `unknown` になる。リセット権の数は表示されるが判定は変えない。

#### ローカル LLM サーバー

`[providers.local.<名前>]` は、ローカルの OpenAI 互換サーバーの並列枠の空きを Prometheus 形式の `/metrics` から取得する（tensorfold / vLLM / SGLang / llama.cpp の既定指標、または指標名の明示指定）。残量 % やリセット時刻の概念はなく、毎回 `running` / `waiting` と設定した `capacity` を比べ、「残り n/capacity・待ち n」のカードを表示する（n は空き本数で、ほかのカードと同じく減っていく向き）（空き = 緑、満杯 = 黄、待ちあり = 赤）。ワーカーには `local:<名前>` で束ねる:

```toml
[providers.local.myserver]
base_url = "http://localhost:8000"   # 必須
capacity = 4                          # 並列実行数（必須。/metrics では分からないため設定で指定）
# label = "My Server"                 # 表示名
# engine = "tensorfold"               # 指標名の既定: tensorfold / vllm / sglang / llamacpp / custom
# metrics_path = "/metrics"
# running_metric / waiting_metric = "..."   # 既定の上書き。engine = "custom" では必須
# api_key_env = "MY_SERVER_API_KEY"   # または quota-canvas set-key local:myserver（未設定ならキー無しで取得）
# timeout = 3                         # 秒
# color = "#22D3EE"                   # 名前ドットの色（既定はシアン）

[routing.workers]
deepseek = ["local:myserver"]         # 空き = boost、待ちあり = stop、満杯 = reserve
```

`quota-canvas routing local-check myserver` は `/metrics` を直接読み直す（キャッシュなし）ラッパー起動前チェック: 空き / 満杯は exit 0、待ちあり・届かないは exit 3 で、理由が stderr に 1 行出る。

#### コマンド

```bash
.venv/bin/quota-canvas routing line                  # 判定を 1 行で表示
.venv/bin/quota-canvas routing line --json           # JSON で表示
.venv/bin/quota-canvas routing check gemini          # 1 ワーカーを判定
.venv/bin/quota-canvas routing check gemini --json   # JSON で表示
.venv/bin/quota-canvas routing burn                  # 有効な使い切りモードを一覧
.venv/bin/quota-canvas routing burn --json           # 一覧を JSON で表示
.venv/bin/quota-canvas routing burn gemini on        # 次回リセットまで有効
.venv/bin/quota-canvas routing burn gemini on --until 18:00  # HH:MM または ISO 8601
.venv/bin/quota-canvas routing burn gemini off       # 解除
.venv/bin/quota-canvas routing mode                  # ワーカーのモードを一覧
.venv/bin/quota-canvas routing mode gemini off       # 監視のみ
.venv/bin/quota-canvas routing mode gemini standard  # 使い切り・監視のみを解除
.venv/bin/quota-canvas routing hook                  # SessionStart 用の JSON
```

`line` / `check` は `~/Library/Application Support/quota-canvas/status.json` を読み、サービスから取得しない。`run` が更新する `status.json` には有効時に `routing` とその `line` が書かれる。`line` は常に終了コード 0、無効時は無出力。`check` は `stop` で 3、それ以外は 0。通常は `stop` / `reserve` / `unknown` の注意を標準エラーに出し、`go` / `boost` は無出力。`--json` では判定を標準出力に出し、終了コードは同じ。無効時も無出力で 0。無効な名前は 2（有効な名前は既知のプロバイダ名・設定したワーカー名・モデル名。`enabled = false` のモデルは 3）。`QUOTA_GATE_FORCE=1` は `check` を無条件で通す。`--status PATH` / `QUOTA_STATUS_PATH` で主ファイル、`--fallback-status PATH` / `QUOTA_STATUS_FALLBACK` で主が使えないときの予備を指定できる。

使い切りモードは期限内の `reserve` / `go` / `boost` を `boost` にするが、`stop` / `unknown` は変えない。状態は同ディレクトリの `routing-burn.json` に保存する。`--until` を省略すると、ワーカーの判定に使う代表枠の次回リセットが期限になる。リセット時刻が分からない間は、時刻が分かって期限が決まるか、手動で解除するまで有効。ワーカーを明示した場合、`on` で指定できるのはその名前のみ。設定から削除した名前でも、有効な使い切りモードが残っていれば `off` で解除できる。`--until` に HH:MM で過去の時刻を指定すると翌日のその時刻、ISO 8601 で過去を指定するとエラー（終了コード 2）。`burn --json` は一覧または変更後の有効な設定を JSON で返す。

`routing mode` はワーカーごとのモード（`standard`・`burn`（期限つき）・`off`＝監視のみ。上記）を一覧し、同じ形で設定もできる。`--json` は `{"modes": [...]}` を返す。`standard` は使い切りと監視のみの両方を解除し、`burn` は監視のみを解除して期限を設定する。監視のみの名前は `routing-burn.json` と同じ場所の `routing-off.json` に保存する。Muse だけのワーカーは `"auto": true` 付きで一覧に出て、変更しようとすると exit 2。

`hook` は `line` と同じデータを読み、判定と短い振り分けルールを `additionalContext` を含む 1 行の JSON で出す。データがない・古い・壊れている場合は判定できない旨だけを出す。無効時、ワーカーが 0 件のとき、設定や判定に問題があるときは無出力で、常に終了コード 0。`--event NAME` で JSON のイベント名を変更でき、既定は `SessionStart`。

#### エージェントでの利用例

同梱の [quota-canvas-routing プラグイン](plugins/quota-canvas-routing/README.md) は、Claude Code / Codex の SessionStart で判定と振り分けルールを文脈に渡す。macOS でエンジンをインストール・常駐させ、上記のように routing を有効にしてからインストールする。

Claude Code 内で:

```text
/plugin marketplace add digimaga/quota-canvas
/plugin install quota-canvas-routing@quota-canvas
```

Codex では:

```bash
codex plugin marketplace add digimaga/quota-canvas
codex plugin add quota-canvas-routing@quota-canvas
```

Codex はフックを信頼するまで実行しない。`codex exec` などでは確認も出ずに飛ばされるため、インストール後に対話の Codex で信頼する。更新でフックの中身が変わった場合も同様。フックは `QUOTA_CANVAS_BIN`、PATH、`~/dev/quota-canvas/.venv/bin/quota-canvas` の順に実行ファイルを探す。見つからない場合や routing が無効な場合は無出力で、セッション開始を止めない。

補足として、Claude Code の `settings.json` に次を追加すれば、プラグインを使わず判定の 1 行だけを文脈に入れられる。`/path/to/quota-canvas` はこのリポジトリの実際の絶対パスに置き換え、既存の hooks があれば統合する。詳細は [Claude Code の hooks リファレンス](https://code.claude.com/docs/en/hooks)を参照。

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

ワーカー起動前には、利用するランチャー側で終了コードを確認する。次の例の `worker-command` は使用するワーカーの起動コマンドに置き換える。

```bash
if .venv/bin/quota-canvas routing check gemini; then
  worker-command
else
  echo "routing check failed; worker was not started" >&2
fi
```

この例は `stop` の 3 のほか、名前の誤りなどの非 0 でも起動しない。`unknown` は 0 なので続行する。SessionStart に `check` を置くだけで終了コード 3 が Claude Code の起動を阻止するわけではない。

エージェントの指示ファイル（`CLAUDE.md` / `AGENTS.md` など）には、例えば「routing の `boost` ワーカーを優先し、`stop` は使わない。`reserve` は可能なら別のワーカーを選ぶ」と書ける。これはエージェントへの指示であり、`stop` の起動を止めるには起動側で `check` を使う。

ほかの起動元向けの連携は `integrations/` にある。

- [Orca Agent Gate](integrations/orca/README.md): Orca がエージェントの CLI を起動する前に、判定と任意の同時起動数を確認する。
- [OpenCode 残量ガード](integrations/opencode/README.md): OpenCode で要求のたびに選択中のプロバイダの残量を確認する。OpenDesign Go の鍵注入にも対応する。
- [Pi の DeepSeek 予約ゲート](integrations/pi/README.md): Pi がローカルの DeepSeek に要求を送る前に ds-gate のリースを取る。

## 開発について

このプロジェクトは AI コーディングエージェントの Claude Code（Claude）・Codex・GLM を使って開発している。これらが書いた commit には `Co-Authored-By` 行を付けている。

開発用の依存を追加し、リポジトリ直下から各検査を実行する（互いに独立）。Node.js は TypeScript を直接実行できる 22.18 以上を使う。

```bash
.venv/bin/python -m pip install pytest
.venv/bin/python -m pytest
node --test integrations/pi/*.test.ts
node --test integrations/opencode/*.test.js
bash app/scripts/test.sh
```

.venv に pip モジュールがない場合は、代わりに `uv pip install --python .venv/bin/python pytest` を使う。

必要なツールを用意したら、リポジトリ直下から `./scripts/test.sh` を実行すると、すべての検査を並列で実行できる。

Swift の検査には macOS と Swift Command Line Tools が必要で、アプリ全体のビルドではない。配布ビルドの前提と手順は [app/README.md](app/README.md) を参照。

## ライセンス

MIT（[LICENSE](LICENSE)）。TURZX 通信には [phstudy/turing-smart-screen-cli](https://github.com/phstudy/turing-smart-screen-cli)（MIT）を固定コミットの依存として使用する。利用枠表示は [nuitsjp/token-dashboard](https://github.com/nuitsjp/token-dashboard)（Windows 版）を参考にした。
