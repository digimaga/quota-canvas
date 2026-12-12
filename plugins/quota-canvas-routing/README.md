# quota-canvas-routing

Claude Code / Codex のセッション開始時に、quota-canvas の振り分け判定（AI ワーカーごとの利用枠 1 行と、振り分けのルール）を文脈に自動で入れます。セッションが AI ワーカーへ作業を振り分けるときの優先順の参考になります。

## しくみ

SessionStart フックで `quota-canvas routing hook` を 1 回実行し、その出力（1 行の JSON、`additionalContext`）をセッション開始時の文脈に渡します。判定は status.json を読むだけで、AI サービスへの取得はしません。何かあってもセッション開始を止めません（常に exit 0）。

## 前提

- macOS 専用です。
- quota-canvas をインストールして常駐（`quota-canvas run`）させ、`~/.config/quota-canvas/config.toml` で振り分け判定を有効にします:

  ```toml
  [routing]
  enabled = true
  # ワーカー名 → 窓 ID の対応を変えたいときだけ（省略時は provider ごとに 1 ワーカー）
  # [routing.workers]
  # glm = ["glm:5h"]
  ```

- フックは次の順で `quota-canvas` を探します: 環境変数 `QUOTA_CANVAS_BIN` → PATH 上の `quota-canvas` → `~/dev/quota-canvas/.venv/bin/quota-canvas`。
- status.json が無い・古い・壊れているときは、判定できない旨の 1 行だけを出します。何も出さないのは、`[routing] enabled = false`・判定できるワーカーが 0 件・`quota-canvas` が見つからないときです。

## 入れ方

Claude Code:

```
/plugin marketplace add digimaga/quota-canvas
/plugin install quota-canvas-routing@quota-canvas
```

Codex:

```
codex plugin marketplace add digimaga/quota-canvas
codex plugin add quota-canvas-routing@quota-canvas
```

Codex はフックを信頼（trust）するまで実行しません。信頼していないフックは、`codex exec` などでは確認も出ずに飛ばされるので、入れたあと一度、対話の Codex でこのフックを信頼してください（プラグインを更新してフックの中身が変わったときも同じ）。

## 無効化

`config.toml` の `[routing] enabled = false` にすると、フックは何も出さなくなります（プラグインを外す必要はありません）。

## 自分のワーカーラッパーから判定を使う

セッション開始以外（ワーカーを起動するラッパーなど）では:

```sh
quota-canvas routing check <ワーカー名>
```

`stop` のとき exit 3 になります。停止理由には枯渇のほか監視のみ・モデル無効などもあります。ラッパーでは終了コード 3 のときだけ停止します（`QUOTA_GATE_FORCE=1` で無視）。`set -e` が有効な場合も判定できる書き方です。

| 入口 | 判定と終了値 | 一時許可・強制 | 判定不能・古い状態 |
| --- | --- | --- | --- |
| 起動（`routing check`） | stop は exit 3、reserve・unknown・go・boost は exit 0。不正な名前は exit 2 | `QUOTA_GATE_FORCE=1` は check を通す。Orca の `allow` は適用しない | 原則 unknown で exit 0。監視のみや他の AI に使わせない設定は古い状態でも stop |
| Orca 送信フック | `routing check --json` で再評価。stop は exit 2、その他は通常 exit 0 | Orca の `allow` は stop と unknown・古い状態を通す。`ORCA_GATE_FORCE=1` は Orca 起動時にフックも無効化 | CLI 不在・異常・2秒超過は保存済み判定にフォールバック。unknown は既定で Claude は通し、Command Code・Devin は止める（設定で変更可能） |
| セッション開始フック | 判定を開始時の文脈に入れる。常に exit 0 | Orca の `allow`・`ORCA_GATE_FORCE` は適用しない | 古い・欠損状態は判定不能を文脈に示し、開始を止めない |

```sh
rc=0
quota-canvas routing check <名前> || rc=$?
if [ "$rc" -eq 3 ]; then exit 3; fi
```
