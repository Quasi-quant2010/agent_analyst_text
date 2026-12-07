# 証券分析バッチエージェント 要件定義書

## 1. システム概要とディレクトリ構成

### 1.1 システム概要・処理フロー
本システムは、自宅プライベートネットワーク上の Raspberry Pi（24時間稼働）において `cron` により定期実行される証券分析バッチエージェントである。
GCP を認証・API利用のハブとして Google Workspace（Gmail / Google Drive / Google Docs）および Gemini API と連携する。
Raspberry Pi のメモリ制約を考慮し、大量のテキストデータをオンメモリに一括展開せず、各ステップの入出力をすべてローカルディスク上の作業ディレクトリ（`WORK/`）に保存しながらパイプライン処理を行う。

- **Step 1（Gmail抽出：Raspberry Pi → Gmail）**
  - `WORK/step1/input/`: ジョブパラメータファイルから読み込んだメール抽出条件を保存する。
  - `WORK/step1/output/`: 抽出条件に合致した対象メール（複数件想定）を取得し、**1メールにつき1つのJSONファイル**（`{メール受信日, メール件名, メール本文}` を格納）として個別にディスクへ保存する。
  - ※本バージョンでは Gmail 側への「処理済みマーク付与（ラベル更新等）」はスキップする。
- **Step 2（Gemini API分析：Raspberry Pi → Gemini API）**
  - `WORK/step2/input/`: Step 1 で保存されたJSONファイル群の**ファイル名（パス）一覧**のみを定義・保持し、JSONオブジェクトの中身は一括ロードしない。
  - **メモリ省力化処理（逐次読み込み）**: メモリ上には対象JSONファイルの「ファイル名配列（`Array<json_filename>`）」のみを載せ、`for` ループ内で1件ずつ該当ファイルの実体（`{メール受信日, メール件名, メール本文}`）をディスクから都度 `read` して Gemini API へ送信・分析する。1件の分析・保存が完了するごとにメモリ上のオブジェクトを解放する。
  - `WORK/step2/output/`: 分析結果をプロンプト内の命名規則に従ったタイトル（拡張子 `.md`）で1件ずつディスクに保存する。
- **Step 3（Google Docs保存：Raspberry Pi → Google Drive / Google Docs）**
  - `WORK/step3/input/`: Step 2 で生成された分析結果（`.md` ファイル群）を対象とする。
  - **変換・保存処理**: `.md` ファイルをそのままアップロードするのではなく、Google Drive API の変換機能（`mimeType: application/vnd.google-apps.document` 等）を用いて、ジョブパラメータファイルで指定された Google Drive の保存先ディレクトリ内に **Google ドキュメント（Google Docs）形式** で保存する。
  - `WORK/step3/output/`: Google Drive 上に作成された Google ドキュメントの保存結果（ドキュメントID、タイトル、URL、保存ステータス等）をローカルに保存する。

### 1.2 技術スタック
- **実行基盤**: Raspberry Pi（Linux / `cron` による定期実行）
- **開発言語**: Python 3.x（仮想環境 `venv` を利用）
- **連携クラウド・API**:
  - **GCP（Google Cloud Platform）**: Google Workspace 連携の認証・権限管理ハブ、および Gemini API 利用基盤
  - **Gmail API**: 対象メールの検索・取得（読み取り専用）
  - **Gemini API（`google-genai` SDK）**: メール本文の証券分析・Markdownレポート生成
  - **Google Drive API / Google Docs API**: Markdown テキストからの Google ドキュメント変換・指定ディレクトリへの保存（および必要に応じた過去分析の参照）
- **シークレット管理**: GCP連携用のシークレットキーは実行ディレクトリとは別の外部フォルダに隔離保存し、実行時にそのフォルダから読み込んで認証処理を行う。

### 1.3 ディレクトリ構成
アプリケーションコード、ジョブ設定・プロンプト、中間データ（`WORK/`）、およびシークレット情報を明確に分離した構成とする。

```text
/path/to/secrets/                 # 【実行ディレクトリ外】GCP認証キー・トークン格納フォルダ
└── （GCP連携用シークレットキー群）   # 実行時に外部参照（Git管理・プロジェクト配下から隔離）

securities-analysis-agent/        # プロジェクトルート（実行ディレクトリ）
├── config/
│   └── job_params.yaml           # ジョブパラメータ（Gmail抽出条件、Drive保存先、シークレットパス等）
├── prompts/
│   └── analysis_prompt.md        # 証券分析用プロンプト（出力タイトル命名規則を含む）
├── src/
│   ├── main.py                   # Step 1 〜 Step 3 を順次実行するエントリーポイント
│   ├── auth.py                   # 外部フォルダからのシークレット読み込み・GCP認証処理
│   ├── step1_gmail.py            # Step 1: Gmail抽出 → 1メール1JSONで WORK/step1/output/ へ保存
│   ├── step2_gemini.py           # Step 2: ファイル名配列をループし、1件ずつJSONを都度readして分析
│   └── step3_drive.py            # Step 3: 生成された .md を Google Docs 形式で Drive 指定フォルダへ保存
├── tests/                        # 単体テストコード（pytest）
├── WORK/                         # ステップ間データ受け渡し用ワーキングディレクトリ
│   ├── step1/
│   │   ├── input/                # 実行時に適用した抽出条件パラメータ
│   │   └── output/               # 抽出した個別メールJSON群（1通1ファイル）
│   ├── step2/
│   │   ├── input/                # 処理対象となるJSONファイル名の一覧リスト（実体は持たない）
│   │   └── output/               # Gemini API が生成した分析結果（<指定タイトル>.md）
│   └── step3/
│       ├── input/                # Step 2 output の分析結果（.md）
│       └── output/               # 作成された Google Docs のメタデータ・保存結果ログ
├── requirements.txt              # Python依存ライブラリ一覧
└── README.md                     # 環境構築・cron設定手順書
```

---

## 2. GCP連携・認証・シークレット管理仕様（※詳細確定予定）

- **シークレット配置**: 実行ディレクトリとは分離された外部フォルダに格納し、パスは `config/job_params.yaml` または環境変数から取得する。
- **認証方式・スコープ**:
  - Gmail API / Google Drive API: OAuth 2.0 ユーザー認証（リフレッシュトークン自動更新対応）またはサービスアカウント認証（※要確定）
  - Gemini API: Google AI Studio APIキー または Vertex AI 認証（※要確定）

## 3. 入力データ仕様（Gmail抽出・データ構造）（※詳細確定予定）

- **抽出条件**: `config/job_params.yaml` に定義（検索クエリ、対象期間、最大取得件数等）。
- **個別メールJSONスキーマ**: `message_id`, `received_at`（受信日）, `subject`（件名）, `body`（本文）を保持し、1通1ファイルとして `WORK/step1/output/` に保存。
- **重複処理の扱い**: Gmail 側のラベル更新・既読変更等の処理済みマーク付与は行わない。

## 4. Gemini API 分析・プロンプト仕様（※詳細確定予定）

- **逐次実行**: `WORK/step2/input/` のファイル名一覧を `for` ループで1件ずつ読み込み、外部プロンプト（`prompts/analysis_prompt.md`）を適用して分析を実行。
- **過去データ参照**: Google Drive からの過去分析データ取得ルールは別途定義。
- **出力命名規則**: プロンプト内のルールに基づきファイル名（`.md`）を決定し `WORK/step2/output/` へ保存。

## 5. 出力データ仕様（Google Docs 保存）（※詳細確定予定）

- **保存形式**: `WORK/step2/output/` の Markdown テキストを Google ドキュメント形式（`application/vnd.google-apps.document`）へ変換して Google Drive の指定ディレクトリへ保存。
- **メタデータ記録**: 作成された Google Docs のドキュメントID・タイトル・URLを `WORK/step3/output/` に記録。

## 6. ラズパイ実行環境・運用・エラーハンドリング（※詳細確定予定）

- **実行スケジュール**: `cron` による定期実行。
- **ワークディレクトリ管理**: 再実行時の `WORK/` 内ファイルのクリーンアップ／アーカイブ方針、および単一メール分析失敗時のスキップ・リトライ挙動を定義。

## 7. Gemini CLIへのコーディング指示・制約事項（※詳細確定予定）

- **実装制約**: 認証情報・フォルダID・抽出条件のハードコーディング禁止。メモリ効率を意識した逐次I/O実装。
- **テスト要件**: `pytest` による外部APIモック単体テストの実装必須。
