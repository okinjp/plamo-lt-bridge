# plamo-lt-bridge

LibreTranslate 互換 API を提供し、翻訳処理に PLaMo 3 Translate を用いる翻訳サーバーです。

構成は、LibreTranslate API を受け付けるブリッジ（このリポジトリ）と、推論を担う llama.cpp（PLaMo 3 Translate の GGUF モデル）の2要素です。

## 特徴

- PLaMo 3 Translate の全53言語に対応します。単一モデルで全言語を処理するため、言語数によってメモリ使用量は変わりません
- CPU 推論のみで動作します。0.8B モデル（Q4\_K\_M）の常駐メモリは約1.0GBです
- x86\_64 / ARM64 の両アーキテクチャに対応します
- API キーによるアクセス制御と、キーなし／キーごとの文字数・リクエスト数制限を持ちます。制限の仕様は LibreTranslate に準拠しています

## 動作方法

### Docker

```bash
docker compose -f examples/docker-compose.yml up -d
```

モデルはイメージに含まれていません。初回起動時に公式配布元（Hugging Face の pfnet リポジトリ）から取得し、ボリュームに保存します。2回目以降の起動では再取得しません。

ビルド済みのイメージは `ghcr.io/okinjp/plamo-lt-bridge` が利用可能です。イメージは2種類あります。

| 種類 | タグ | 内容 |
|---|---|---|
| 標準 | `latest`、`<バージョン>`、`edge` | fastText と言語判定モデル（lid.176.ftz）を同梱 |
| 軽量 | `latest-small`、`<バージョン>-small`、`edge-small` | 言語判定は文字種とストップワードによる判定のみ |

イメージのサイズは、標準・軽量とも約280MBです。

`latest` は最新のリリースを指します。週に1回再ビルドされ、土台イメージの修正を取り込みます。`edge` は main ブランチの最新を追うタグで、依存関係の更新が入るたびに再発行されます。

イメージを手元でビルドする場合は次のとおりです。標準イメージは軽量イメージを土台にするため、先に軽量イメージをビルドします。

```bash
docker build -t plamo-lt-bridge-small .
docker build -f Dockerfile.fasttext --build-arg BASE=plamo-lt-bridge-small -t plamo-lt-bridge .
docker run -d -p 8080:8080 -v plamo-models:/models plamo-lt-bridge
```

### systemd

`examples/systemd/` に、llama-server 用とブリッジ用のユニットファイルの例があります。設定は `bridge.env` に記述します。

### 手動起動

```bash
# llama-server（llama.cpp b12898 以降）
llama-server -m plamo-3-translate-0.8b-Q4_K_M.gguf -c 8192 \
  --port 18080 --host 127.0.0.1 --alias plamo-3-translate \
  --jinja --no-prefill-assistant --parallel 1 -t 2

# ブリッジ
pip install .
PLAMO_LT_LLAMA_URL=http://127.0.0.1:18080 plamo-lt-bridge
```

## API 互換性

リクエスト／レスポンスの形式は LibreTranslate と互換です。

```bash
curl -X POST http://localhost:8080/translate \
  -H 'Content-Type: application/json' \
  -d '{"q": "会議は来週の月曜日に変更されました。", "source": "ja", "target": "en"}'
# {"translatedText": "The meeting has been rescheduled to next Monday."}
```

| エンドポイント | 説明 |
| --- | --- |
| `/translate` | 翻訳 |
| `/languages` | 対応言語の一覧 |
| `/detect` | 言語判定 |
| `/frontend/settings` | クライアント向けの設定値 |
| `/health` | ブリッジと llama-server の状態。llama-server に接続できない場合は unavailable を返します |

LibreTranslate との相違点は次のとおりです。

- ファイル翻訳には対応していません
- `alternatives`を指定しても、空のリストを返します
- `source=auto` の言語判定には PLaMo を使いません。fastText または文字種とストップワードによる判定を使います

エラーの形式も LibreTranslate に準拠しています。文字数制限超過時は `{"error": "Invalid request: request (28) exceeds text limit (10)"}`、無効な API キーは 403 で `Invalid API key`、リクエスト数超過時は 429 を返します。

## 設定

設定は環境変数で指定します。

注意: 既定では API キーは不要で、文字数・リクエスト数の制限もありません。インターネットに公開する場合は、`PLAMO_LT_REQUIRE_API_KEY` を有効にし、制限を設定してください。

| 環境変数 | 既定値 | 説明 |
| --- | --- | --- |
| `PLAMO_LT_HOST` / `PLAMO_LT_PORT` | `0.0.0.0` / `8080` | ブリッジの待ち受けアドレスとポート |
| `PLAMO_LT_LLAMA_URL` | `http://127.0.0.1:8080` | llama-server の接続先 |
| `PLAMO_LT_MODEL_SIZE` | `0.8b` | Docker 利用時: `0.8b` / `2b` / `8b` |
| `PLAMO_LT_MODEL_QUANT` | `Q4_K_M` | Docker 利用時: 量子化形式 |
| `PLAMO_LT_THREADS` | コア数 | Docker 利用時: llama-server のスレッド数 |
| `PLAMO_LT_CONTEXT_TOKENS` | `8192` | llama-server の `-c` と合わせます |
| `PLAMO_LT_API_KEYS` | なし | APIキー（カンマ区切り） |
| `PLAMO_LT_API_KEYS_FILE` | なし | キーごとの制限を記述した JSON ファイル |
| `PLAMO_LT_REQUIRE_API_KEY` | 無効 | `1` でキーなしリクエストを拒否します |
| `PLAMO_LT_CHAR_LIMIT` | `-1`（無制限） | キーなしの場合の文字数制限 |
| `PLAMO_LT_REQ_LIMIT` | `-1`（無制限） | キーなしの場合の1分あたりリクエスト数 |
| `PLAMO_LT_QUEUE_MAX` | `8` | 待ち行列の上限。超過時は 503 を返します |
| `PLAMO_LT_TIMEOUT` | `180` | 1リクエストの制限時間（秒） |
| `PLAMO_LT_KEEPALIVE_INTERVAL` | `4` | 翻訳に時間がかかるとき、応答の前に空白を送り始めるまでの秒数。`0` で無効 |
| `PLAMO_LT_CACHE_TTL` | `0`（無効） | 同じ文章への翻訳結果を保持する秒数。メモリ内のみ |
| `PLAMO_LT_CACHE_MAX` | `1024` | 保持する翻訳結果の上限件数 |
| `PLAMO_LT_DEDUP` | 有効 | 同時に来た同じ文章の翻訳を1回にまとめます。`0` で無効 |
| `PLAMO_LT_FASTTEXT_MODEL` | なし（標準イメージでは同梱モデルを指定済み） | lid.176.ftz のパス（任意） |

### API キーの発行と制限の変更

キーごとの制限は JSON ファイルに記述します。キーに記述のない項目には全体の設定が適用されます（LibreTranslate と同じ仕様です）。

```json
{"your-api-key": {"char_limit": 10000, "req_limit": 60}}
```

| 操作 | 方法 | 再起動 |
| --- | --- | --- |
| キーの発行 | `plamo-lt-bridge keygen --keys-file <ファイル>` | 不要 |
| 既存の LibreTranslate からのキーの移行 | `plamo-lt-bridge keyimport --from-libretranslate <api_keys.db> --keys-file <ファイル>` | 不要 |
| 制限の変更（キーごと） | `plamo-lt-bridge keyset --keys-file <ファイル> --key <キー>`、または JSON ファイルの直接編集 | 不要 |
| キーの削除 | `plamo-lt-bridge keydel --keys-file <ファイル> --key <キー>`、または JSON ファイルの直接編集 | 不要 |
| 制限の変更（全体） | 環境変数の変更 | 必要 |
| キーファイルの強制リロード | SIGHUP | ― |

`keyimport` は、LibreTranslate のキーデータベース（api_keys.db）からキーと制限を取り込みます。同じキーが移行先にある場合は移行元の値で上書きし、それ以外のキーはそのまま残ります。データベースで char_limit が NULL のキーと、req_limit が 0 以下のキーは、キーごとの制限なしとして取り込みます。`--dry-run` を付けると、書き込まずに取り込み内容を表示します。

Docker では、api_keys.db のあるディレクトリで次のコマンドを実行すると、compose のマウント先（keys ディレクトリ）に移行できます。

```bash
mkdir -p keys
docker run --rm --user "$(id -u):$(id -g)" --entrypoint plamo-lt-bridge \
  -v "$PWD:/work" ghcr.io/okinjp/plamo-lt-bridge:latest \
  keyimport --from-libretranslate /work/api_keys.db \
            --keys-file /work/keys/api-keys.json
```

キーファイルの変更は、ファイルの更新時刻で検知して自動で読み直します。
反映されない場合、以下のコマンドで即時反映できます。

```bash
# systemd
systemctl reload plamo-lt-bridge
# docker
docker kill --signal=HUP <コンテナ名>
```

`keyset` と `keygen` のオプションは以下の通りです。

| オプション | 指定した場合 | 省略した場合 |
| --- | --- | --- |
| `--char-limit N` | 文字数制限を N に変更 | 現在の値を保持（keygen では全体の設定） |
| `--req-limit N` | 1分あたりのリクエスト数を N に変更 | 現在の値を保持（keygen では全体の設定） |
| `--char-limit -1` / `--req-limit -1` | その項目を全体の設定に戻す | ― |

サブコマンドとオプションの一覧は `plamo-lt-bridge --help` と、各サブコマンドの `--help` で確認ください。

## ベンチマークと推奨値

推論速度は実行環境によって大きく異なります。開発環境での実測では、同一モデルでも生成速度に約3.5倍の差がありました。同梱のベンチマークで実行環境を測定し、推奨値を得る方法を用意しています。

```bash
python3 bench/bench.py \
  --llama-server /path/to/llama-server \
  --models plamo-3-translate-0.8b-Q4_K_M.gguf
```

スレッド数を変えながら標準ケースを翻訳し、所要時間とメモリ使用量を測定したうえで、「専用配置」「相乗り配置」「低メモリ配置」の推奨値を出力します。ARM 環境では Q4\_0 が Q4\_K\_M より高速な場合があるため、`--models` に複数のファイルを指定すると量子化形式の比較も行います。ベンチマークは llama-server に直接リクエストして測定します。

Docker イメージにもベンチマークが同梱されています。compose で運用している場合は、サービスを止めてから次のコマンドで実行できます。結果は画面に表示されるだけで、ファイルには保存されません。

```bash
docker compose run --rm --entrypoint python3 plamo-lt-bridge /app/bench.py \
  --llama-server /opt/llama/llama-server \
  --models /models/plamo-3-translate-0.8b-Q4_K_M.gguf \
  --no-save
```

推論は1件ずつ直列に処理します。同時リクエストは待ち行列（既定8件）に入り、上限を超えると 503 を返します。1リクエストの制限時間は既定で180秒です。待ち行列の上限と制限時間は `PLAMO_LT_QUEUE_MAX` と `PLAMO_LT_TIMEOUT` で変更できます。

翻訳に時間がかかる場合、応答が始まるまでクライアント側のタイムアウト（Mastodon 系は無通信が約10秒続くと切断します）に当たることがあります。翻訳処理が PLAMO_LT_KEEPALIVE_INTERVAL （既定4秒）を超えたら、空白を少しずつ送って接続を保ちます。JSON の前の空白は文法上有効で、殆どのパーサーは問題なく処理できます。

同じ文章への翻訳が同時に複数来た場合、既定では1回の翻訳にまとめて結果を共有します（`PLAMO_LT_DEDUP=0` で無効）。翻訳が終われば何も保持しません。

`PLAMO_LT_CACHE_TTL` に秒数を設定すると、翻訳結果をその間だけメモリに保持し、同じ文章への問い合わせに再利用します。既定は無効です。同じ文章への問い合わせが繰り返し来る場合に有効です。保持中は、応答の速さから「同じ文章が最近翻訳された」ことが推測できる場合があります。

注意: 0.8B モデルは、プロセスが常駐できるメモリが約400MBを下回ると生成速度が5〜7倍に低下します。zram は超過分の受け皿としては有効ですが、常駐メモリの代替にはなりません。

### 参考実測値（0.8B Q4\_K\_M）

| 環境 | 短文（48字） | ノート文（85字／363字） | 長文（437字） | 生成速度 |
| --- | --- | --- | --- | --- |
| 共有VM（実質1.5コア相当） | 1.4秒 | 2.5〜3.2秒 | 12.1秒 | 13〜18 tok/s |
| 4 vCPU の VM | 0.39秒 | 0.88〜1.32秒 | 4.42秒 | 21〜45 tok/s |

常駐メモリは、モデルファイルの約0.5GBを含めて1.0GB程度です。相乗り配置の目安は、ピーク時の空きメモリに +1.5GB です（zram がある環境では +1GB 程度でも動作します）。

## ライセンス

このリポジトリのコードは MIT ライセンスです。

モデル（PLaMo 3 Translate）は PLaMo Community License で提供されており、コードとはライセンスが異なります。要点は次のとおりです。

- 個人利用および非商用利用（学習、趣味、学術を含む）は無償で、事前登録は不要です
- 商用利用で、直近年度の収益・売上が10億円以下の場合は無償ですが、PFN への登録が必要です
- 収益・売上が10億円を超える場合は、別途 PFN とのライセンス契約が必要です

モデルはこのリポジトリおよび Docker イメージには含まれていません。利用者が公式配布元から取得する形式です。詳細は PFN のライセンス本文を確認してください。

llama.cpp は MIT ライセンスで、別途配布されているバイナリを使用します。