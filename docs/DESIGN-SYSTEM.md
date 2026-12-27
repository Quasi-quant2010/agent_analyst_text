# 証券分析バッチエージェント 要件定義書

## 1. システム概要とディレクトリ構成

### 1.1 システム概要・処理フロー
本システムは、自宅プライベートネットワーク上の Raspberry Pi（24時間稼働）において `cron` により定期実行される証券分析バッチエージェントである。
GCP を認証・シークレット管理のハブとして Google Workspace（Gmail / Google Drive / Google Docs）および Gemini Developer API と連携する。
Raspberry Pi のメモリ制約を考慮し、大量のテキストデータをオンメモリに一括展開せず、各ステップの入出力をすべてローカルディスク上の実行単位作業ディレクトリ（`WORK/<YYYYMMDD_HHMMSS>/`）に保存しながらパイプライン処理を行う。

- **Step 1（Gmail抽出：Raspberry Pi → Gmail）**
  - `WORK/step1/input/`: ジョブパラメータファイルから読み込んだメール抽出条件（`gmail.prepare_label`）を保存する。
  - `WORK/step1/output/`: 抽出条件に合致した対象メール（複数件想定）を取得し、**1メールにつき1つのJSONファイル**（`{message_id, received_at, subject, body}` を格納）として個別にディスクへ保存する。
- **Step 2（Gemini API分析：Raspberry Pi → Gemini Developer API）**
  - `WORK/step2/input/`: Step 1 で保存されたJSONファイル群の**ファイル名（パス）一覧**のみを定義・保持し、JSONオブジェクトの中身は一括ロードしない。
  - **メモリ省力化処理（逐次読み込み）**: メモリ上には対象JSONファイルの「ファイル名配列（`Array<json_filename>`）」のみを載せ、`for` ループ内で1件ずつ該当ファイルの実体（`{メール受信日, メール件名, メール本文}`）をディスクから都度 `read` して Gemini API へ送信・分析する。1件の分析・保存が完了するごとにメモリ上のオブジェクトを解放する。
  - `WORK/step2/output/`: 分析結果をプロンプト内の命名規則に従ったタイトル（拡張子 `.md`）で1件ずつディスクに保存する。
- **Step 3（Google Docs保存：Raspberry Pi → Google Drive / Google Docs）**
  - `WORK/step3/input/`: Step 2 で生成された分析結果（`.md` ファイル群）を対象とする。
  - **変換・保存処理**: `.md` ファイルをそのままアップロードするのではなく、Google Drive API の変換機能（`mimeType: application/vnd.google-apps.document` 等）を用いて、ジョブパラメータファイルで指定された Google Drive の保存先ディレクトリ内に **Google ドキュメント（Google Docs）形式** で保存する。
  - `WORK/step3/output/`: Google Drive 上に作成された Google ドキュメントの保存結果（ドキュメントID、タイトル、URL、保存ステータス等）をローカルに保存する。
- **後処理（Gmailラベル更新：Raspberry Pi → Gmail）**
  - Step 3（Google Docs への保存）が正常完了したメールのみを対象とし、Gmail 上のラベルを `gmail.prepare_label` から `gmail.done_label` へ付け替える（`--dry-run` 時はスキップ）。

### 1.2 技術スタック
- **実行基盤**: Raspberry Pi（Linux / `cron` による定期実行）
- **開発言語**: Python 3.x（仮想環境 `venv` を利用）
- **連携クラウド・API**:
  - **GCP（Google Cloud Platform）**: WIF 認証および Secret Manager によるシークレット管理ハブ
  - **Gmail API**: 対象メールの検索・取得および処理完了後のラベル更新（`gmail.modify`）
  - **Gemini API（Gemini Developer API / `google-genai` SDK）**: メール本文の証券分析・Markdownレポート生成
  - **Google Drive API / Google Docs API**: Markdown テキストからの Google ドキュメント変換・指定ディレクトリへの保存（および必要に応じた過去分析の参照）
- **シークレット管理**: GCP連携用の認証基盤（X.509 WIF 設定・証明書）は実行ディレクトリ外の隔離フォルダ（`$HOME/.config/gcp-wif/` 等）に配置し、OAuth 2.0 認証情報（`$OAUTH_SECRET_NAME`）および Gemini API キー（`$GEMINI_API_KEY_SECRET_NAME`）の正本は GCP Secret Manager で管理する。

### 1.3 ディレクトリ構成
アプリケーションコード、ジョブ設定・プロンプト、中間データ（`WORK/`）、および認証基盤（`$HOME/.config` / `$HOME/.secrets`）を明確に分離した構成とする。

```text
agent_analyst_text/               # プロジェクトルート（親フォルダ）
├── stock_analysis_note.py        # エントリーポイント
├── verify_gemini_sm.py           # Secret Manager 経由の Gemini Developer API 疎通確認
├── config/
│   └── job_params.yaml           # ジョブパラメータ
├── docs/
│   ├── DESIGN-SYSTEM.md          # 要件定義書（本ファイル）
│   └── DESIGN-AUTH.md            # GCP認証・認可・シークレット管理仕様
├── prompts/
│   └── analysis_prompt.md        # 証券分析用プロンプト
├── src/
│   ├── __init__.py
│   ├── auth.py                   # X.509 WIF + Secret Manager 認証処理
│   ├── step1_gmail.py            # Step 1: Gmail抽出・ラベル付け替え
│   ├── step2_gemini.py           # Step 2: Gemini API 分析（逐次read）
│   └── step3_drive.py            # Step 3: Google Docs 変換・保存
├── tests/
│   └── test_pipeline.py          # 単体テスト（pytest / 外部APIモック化）
├── WORK/                         # 実行単位作業領域（<YYYYMMDD_HHMMSS>/step1〜3/）
├── logs/
├── .gitignore
├── requirements.txt
└── README.md
```

## 2. GCP連携・認証・シークレット管理仕様

本システム（`Raspberry Pi ⇔ GCP ⇔ Gemini Developer API / Google Workspace`）の認証・認可は、GCP（`$GCP_PROJECT_ID`）をハブとした2段階構造（左：認証／右：認可）で設計する。
**アーキテクチャ比較・構築前提・詳細仕様は別紙 [`DESIGN-AUTH.md`](./DESIGN-AUTH.md) を参照すること。**

- **認証（Raspberry Pi → GCP）**: 静的な SA キーやローカルの平文 `token.json` は保持せず、**X.509 クライアント証明書ローテーション ＋ Workload Identity Federation（WIF）** によって短期認証情報（`wif_creds`）を動的発行する。
- **認可（GCP → 各 API）**:
  - **Gemini Developer API**: Google AI Studio 発行の API キーを **GCP Secret Manager（`$GEMINI_API_KEY_SECRET_NAME`、デフォルト: `gemini-api-key`）に正本登録**し、`wif_creds`（`roles/secretmanager.secretAccessor`）でオンメモリ取得して `genai.Client(api_key=...)` で接続する（ローカル平文保持禁止、有料枠前提）。
  - **Google Workspace（Gmail / Drive / Docs）**: 個人アカウントのため、**GCP Secret Manager（`$OAUTH_SECRET_NAME`）を正本**とした OAuth 2.0 ユーザー委任を採用する。実行時にオンメモリでアクセストークンをリフレッシュし、完了後 `finally` ブロックで取得元辞書を即座に破棄する（ディスク・ログ出力禁止）。
- **シークレット配置・権限**: 認証基盤はリポジトリ外（`$HOME/.config/gcp-wif/` 等）に隔離し、実行ユーザー（`$USER`）所有で **フォルダ `chmod 700` ／ ファイル `chmod 600`** を維持する（本エージェントは読み取りのみ）。
- **設定値の外部化**: プロジェクト ID・WIF パス・シークレット名（OAuth 用 / Gemini API キー用）はコードに直書きせず、`config/job_params.yaml` および環境変数（`$GCP_PROJECT_ID`, `$WIF_CONFIG_PATH`, `$OAUTH_SECRET_NAME`, `$GEMINI_API_KEY_SECRET_NAME` 等）から読み込む。
- **適用 OAuth スコープ**: `gmail.modify` / `drive` / `documents` / `spreadsheets`（将来拡張用）

## 3. 入力データ仕様（Gmail抽出と冪等性の担保）

### 3.1 抽出クエリ（検索条件）
- **単一ラベル条件による抽出**: Gmail からのメール抽出条件は、`config/job_params.yaml` に定義された `gmail.prepare_label`（例: `"note/要約対象"`）のみとする。追加のフィルタ条件は設けない。
- **サブラベルの解決**: 階層ラベル名（`"親ラベル/サブラベル"`）は実行時に `users().labels().list()` で内部ラベル ID へ動的に変換して検索・操作する。
- **パラメータ記録**: 適用した `prepare_label` 等の抽出条件は実行証跡として `WORK/<YYYYMMDD_HHMMSS>/step1/input/` に保存する。

### 3.2 重複処理の防止（冪等性）と停止条件
- **ラベル遷移による状態管理**: 対象メールの処理完了後に Gmail 上のラベルを `gmail.prepare_label` から `gmail.done_label`（例: `"note/要約済"`）へ付け替えることで冪等性を担保する（ローカル DB 等による重複管理は行わない）。
- **実行タイミング**: 途中ステップ失敗時の取りこぼしを防ぐため、**Step 3（Google Docs への保存）が正常完了したメールに対してのみ実行する**（`--dry-run` 時は実行しない）。
- **停止条件（0件時の挙動）**: 該当メールが 0 件の場合、エラーとせず「処理対象なし」のログを出力して正常終了する。

### 3.3 メール本文のパース規則と保存スキーマ
- **対象範囲**: メタデータ（受信日時・件名）およびメール本文のみを対象とする。**添付ファイルは対象外とする。**
- **本文抽出ルール**: `text/plain` パートの Base64URL デコード文字列を優先抽出し、存在しない場合は `text/html` をタグ除去してプレーンテキスト化する。
- **個別メールJSONスキーマ**: `message_id`, `received_at`（受信日）, `subject`（件名）, `body`（本文）を保持し、1通1ファイルとして `WORK/<YYYYMMDD_HHMMSS>/step1/output/` に保存する。

## 4. Gemini API 分析・プロンプト仕様

### 4.1 モデルとパラメータ設定（`job_params.yaml` 外部管理）
Gemini API（Gemini Developer API / `google-genai` SDK、Secret Manager 経由でオンメモリ取得した API キーを使用）の呼び出し設定はコード内にハードコーディングせず、すべて `config/job_params.yaml` の `gemini` セクションから動的に読み込んで `GenerateContentConfig` へ適用する。

- **API キー参照先（`gemini.api_key_secret_name`）**: GCP Secret Manager のシークレット名（デフォルト: `"gemini-api-key"`）を指定する（環境変数 `GEMINI_API_KEY_SECRET_NAME` で上書き可）。
- **使用モデル名（`gemini.model_name`）**: `job_params.yaml` に定義された `"gemini-4-hydrogen"` を使用する。
- **思考機能（`gemini.thinking_level` / `gemini.include_thoughts`）**:
  - `job_params.yaml` の `thinking_level`（デフォルト: `"HIGH"`）を `types.ThinkingConfig` に指定する。
  - `include_thoughts` は `false` を指定し、モデル内部の思考プロセス文が分析レポート出力に混入するのを防ぐ。
- **グラウンディング（`gemini.enable_grounding`）**: `job_params.yaml` の `enable_grounding`（boolean）を参照し、`true` の場合のみ `types.Tool(google_search=types.GoogleSearch())` を有効化する。`false` の場合は Web 検索を行わず、入力メール本文のみを根拠に分析する。
- **温度設定（`gemini.temperature`）**: `job_params.yaml` の `temperature`（デフォルト: `1.0`）を適用する。

### 4.2 プロンプトの管理方法と入力の組み立て
- **外部ファイル管理**: 分析指示プロンプトは Python コード内に直書きせず、`config/job_params.yaml` の `prompt_path`（デフォルト: `prompts/analysis_prompt.md`）に配置された外部 Markdown ファイルを毎回 UTF-8 で読み込む。
- **プロンプト注入構造**:
  - 読み込んだ `analysis_prompt.md` の全文を `system_instruction`（システム指示）として設定する。
  - Step 2 のループ内でディスクから 1 件ずつ読み込んだメール JSON の内容（`received_at`、`subject`、`body`）を整形し、ユーザー入力（`contents`）として渡す。

### 4.3 過去分析データの参照ルール（Google Drive Read 連携）
- **条件付き実行の原則**: 過去・現在の分析結果（Google Drive 上の既存 Google Docs）の読み取りは常時実行せず、**外部プロンプト（`analysis_prompt.md`）内に過去データ参照の指示が記述されている場合のみ**実行する。
- **実装方式（Tool / Function Calling 連携）**:
  - Python 側には、指定された Google Drive フォルダ（`job_params.yaml` の `drive.reference_folder_id` 等）から過去ドキュメントを検索・本文抽出する読み取り専用関数（Tool）を実装しておく。
  - プロンプトに過去データ参照の指示が含まれる場合、Gemini API の Function Calling 機能を通じてモデルが自律的に該当ツールを呼び出し、必要な過去レポートのテキストを取得して分析コンテキストに組み込む。プロンプトに参照指示がない場合はツールを呼び出さず、API コストと処理時間を節約する。

### 4.4 出力フォーマットの固定とタイトル抽出契約
- **フォーマット定義の委譲**: 分析結果の構成、見出しレベル、項目、およびファイルタイトルの命名規則はすべて外部プロンプト（`prompts/analysis_prompt.md`）の指示に従う。コード側で出力本文の構造を強制・加工しない。
- **タイトル抽出ルール（Step 3 との連携契約）**:
  - プロンプトには「出力の 1 行目に `# <指定ルールに基づくタイトル>` を出力すること」と定義しておく。
  - `src/step2_gemini.py` は Gemini API から返却された Markdown テキストの 1 行目（`# ` プレフィックスを除去し、ファイル名に使用できない禁則文字をサニタイズした文字列）を**ドキュメントタイトル**として自動抽出する。
  - 抽出したタイトルを用いてローカルの `WORK/step2/output/<タイトル>.md` を保存し、Step 3 で同じタイトルの Google ドキュメントを作成する。

## 5. 出力データ仕様（Google Drive / Google Docs 保存）

### 5.1 保存形式と変換方式
- **Google ドキュメント形式での保存**: Step 2 で生成された分析結果（Markdown テキスト）をそのまま `.md` として保存するのではなく、**ネイティブの Google ドキュメント（Google Docs）形式（`mimeType: "application/vnd.google-apps.document"`）** に変換して保存する。
- **変換・アップロード実装**: Google Drive API の `files().create()` に対し、アップロード元メディアの MIME タイプを `text/markdown`、作成先のメタデータ `mimeType` を `application/vnd.google-apps.document` に指定して送信することで、Markdown の見出し・箇条書き・表構造を保持した Google ドキュメントを生成する。
- **省メモリ逐次処理**: Raspberry Pi のメモリ消費を抑えるため、`WORK/step3/input/`（Step 2 出力の `.md` ファイル群）を 1 ファイルずつ順次読み込んでアップロードし、完了ごとにメモリを解放する。

### 5.2 保存先ディレクトリおよびタイトルの決定（プロンプト準拠）
- **実行プロンプトへの準拠**: 出力ドキュメントのタイトル、およびプロンプト内に保存先フォルダ・階層構造の指定がある場合は、**実行する外部プロンプト（`prompts/analysis_prompt.md`）の指示に従う**。
- **ベース保存先（`job_params.yaml` 定義）**: デフォルトの保存先フォルダ ID は `config/job_params.yaml` の `drive.output_folder_id` で指定する。プロンプト内に保存先フォルダやサブディレクトリ（例: 年別フォルダ等）の指定がある場合は、`output_folder_id`（または指定ルート）を基準に該当フォルダを検索・解決したうえで格納する。
- **ドキュメントタイトル**: Step 2 でプロンプトの命名規則に従って抽出されたタイトルを Google ドキュメントのファイル名（`name`）として設定する。

### 5.3 既存ファイル競合時の挙動（上書き禁止・新規出力）
- **新規作成の原則**: 保存先フォルダ内に**同名のファイルが既に存在する場合でも、既存ファイルへの上書き更新（`files().update()`）、削除、またはスキップは一切行わない**。
- **同名並存の許容**: 常に Google Drive API の `files().create()` を呼び出し、**独立した新規ファイル（新しい `file_id`）として出力する**（Google Drive 上で同一タイトルのドキュメントが複数並存する仕様とする）。

### 5.4 Step 3 実行結果ログと後続ラベル更新との連携
- Google ドキュメントの作成が完了するごとに、紐づく元メールの `message_id`、作成された Google Doc の `file_id`・タイトル・閲覧URL（`webViewLink`）、および処理ステータス（`success` / `failed`）を `WORK/step3/output/` に記録する。
- **ラベル遷移のトリガー**: `status == "success"` となったメールのみを対象とし、第3章の仕様に従って Gmail のラベルを `prepare_label` から `done_label` へ付け替える（`--dry-run` モード時は Drive への実ファイル作成およびラベル変更を行わず、予定内容のみログ出力する）。

## 6. ラズパイ実行環境・運用・エラーハンドリング

### 6.1 実行スケジュールと起動方式
- **定期実行（`cron`）**: Raspberry Pi（実行ユーザー: `$USER`）の `crontab` に登録し、プロジェクト仮想環境の Python（`.venv/bin/python stock_analysis_note.py`）を用いて定期バッチ実行する。具体的なスケジュール（曜日・時刻）は環境構築手順（`README.md`）にて定義する。
- **CLI オプション（手動確認・テスト用）**:
  - `--dry-run`: Gmail からの抽出条件確認・対象メール取得・プロンプト組み立て・（必要に応じた）分析確認までを行い、**Google Docs の新規作成および Gmail ラベルの付け替え（`prepare_label` → `done_label`）は一切実行しない**確認モードを提供する。

### 6.2 ワークディレクトリ（`WORK/`）のライフサイクル管理
- **実行単位のディレクトリ分離**: 複数回の実行データが混在するのを防ぎ、かつ経過日数判定を正確に行うため、バッチ実行ごとに起動日時ベースのディレクトリ（例: `WORK/<YYYYMMDD_HHMMSS>/`）を作成し、その配下に `step1/{input,output}`、`step2/{input,output}`、`step3/{input,output}` を展開する。
- **クリーンアップ規則（1ヶ月経過後の削除）**:
  - バッチ起動時（または終了時）に `WORK/` 配下の各実行ディレクトリを走査し、**ディレクトリ作成日（タイムスタンプ）から 1 ヶ月（30日、または `job_params.yaml` の `work_retention_days` 指定日数）を経過したディレクトリおよび配下の全ファイルを再帰的に削除する。**
  - 当日および 1 ヶ月未満のディレクトリは削除せず保持する。
- **アーカイブ方針**: **アーカイブは行わない。** 1 ヶ月を経過した作業ディレクトリ・ファイルは圧縮や別ストレージへの退避をせず、そのまま削除する。

### 6.3 エラーハンドリング・リトライ方針（フェイルファスト）
- **単一メール失敗時の即時停止・リトライなし**:
  - 複数メールをループ処理している途中で、単一メールの取得・Gemini API 分析・Google Docs 保存のいずれかが失敗した場合、**そのメールをスキップして次へ進むことはせず、また自動リトライも行わずに処理を即時終了（異常終了：終了コード `1`）する。**
  - 異常終了時、失敗したメールの Gmail ラベルは `prepare_label` のまま維持されるため、原因解消後の次回実行時に再処理される（※異常終了前に Step 3 まで正常完了したメールについてはラベル付け替え済みのため重複処理されない）。
- **API 呼び出し制御**: ネットワーク断や API エラー（429 / 5xx / 認証エラー等）が発生した場合は例外を捕捉してエラー詳細をログへ出力し、リトライループに入らず即時停止する。

### 6.4 ログ出力仕様
- **出力先**: 標準出力（`stdout` / `stderr`）およびローカルログファイル（例: `logs/agent_<YYYYMMDD>.log`、※`.gitignore` 対象）に処理開始・抽出件数・各メールの処理結果・エラー内容を出力する。
- **セキュリティ配慮**: ログにはメール本文の全量や認証トークン・シークレット情報を出力しない。

## 7. Gemini CLIへのコーディング指示・制約事項

### 7.1 作業ディレクトリ境界と操作権限（サンドボックス制約）
Gemini CLI によるコーディング・ファイル操作・テスト実行においては、**Gemini CLI を起動したプロジェクトルートディレクトリ（`agent_analyst_text/`）を「親フォルダ」**とし、以下のアクセス権限ルールを厳守すること。

- **親フォルダ配下の権限（フルアクセス許可）**:
  - 親フォルダおよびそのサブディレクトリ配下（`src/`, `config/`, `docs/`, `prompts/`, `tests/`, `WORK/`, `logs/` 等）においては、ファイル・ディレクトリの作成、読み取り、編集、削除、移動（`mv`）、権限変更、スクリプト実行のすべて（`chmod 777` に相当する操作権限）を許可する。
- **親フォルダより上の階層・外部ディレクトリへの制約**:
  - 原則として、相対パス（`../`）または絶対パスを用いた**親フォルダより上の階層へのファイル操作（作成・編集・削除・`mv` による移動・権限変更）を一切禁止する**。
  - **【例外：認証基盤ディレクトリの読み取り専用許可】**:
    - 対象ディレクトリ: `$HOME/.config`（配下の `gcp-wif/` を含む）および `$HOME/.secrets`
    - パーミッション要件: 実行ユーザー（`$USER`）所有のもと、**対象フォルダ（サブフォルダ含む）は `chmod 700`、格納ファイルは `chmod 600`** として保護される前提とする。
    - 許可される操作: **アプリケーション実行時（`src/auth.py` 等）における、上記ディレクトリ・ファイルに対する「読み取り（Read）のみ」を許可**する。同ディレクトリ配下への新規作成・書き込み・上書き・`chmod` 変更・`mv` による移動・削除はいかなる場合も厳禁とする。
  - **開発・テスト時の隔離**: Gemini CLI 自身の開発作業および単体テスト（`pytest`）実行中は、上記外部ディレクトリ（`$HOME/.config`、`$HOME/.secrets`）を直接参照・閲覧せず、すべてモックで代替すること。

### 7.2 実装・コーディング規約
- **ハードコーディングの禁止**: GCP プロジェクト ID、WIF パス、Secret Manager 名（OAuth 用 / Gemini API キー用）、Gmail ラベル名（`prepare_label`, `done_label`）、Google Drive フォルダ ID、Gemini モデル名・パラメータはすべて `config/job_params.yaml` または環境変数から読み込み、ソースコード内への直書きを禁止する。
- **省メモリ設計の徹底**: Raspberry Pi のメモリ制約を考慮し、複数メール処理時は全メール本文を一括でメモリに展開せず、JSON ファイル名（パス）配列のみを保持してループ内で 1 件ずつディスクから読み込み・解放する構造を厳守する。
- **ドライランモード（`--dry-run`）の実装必須**: `stock_analysis_note.py` に `--dry-run` オプションを実装し、指定時は実際の Google Docs 作成および Gmail ラベル付け替え（`prepare_label` → `done_label`）をスキップして予定内容のみをログ出力すること。
- **モジュール分割と可読性**: 認証（`auth.py`）、Gmail 抽出・ラベル更新（`step1_gmail.py`）、Gemini 分析（`step2_gemini.py`）、Google Docs 保存（`step3_drive.py`）を疎結合に分離し、Python の型ヒントを付与すること。

### 7.3 テスト要件（`pytest`）
- **外部依存の完全モック化**: 7.1 のディレクトリ境界制約および本番環境保護のため、`tests/` 配下に実装する単体テストでは、Gmail API、Google Drive API、Google Docs API、Gemini Developer API、GCP Secret Manager、および外部 WIF 認証ファイル読み込みをすべてモック化すること。
- **テスト領域の完結**: テスト実行時に生成するダミーの `WORK/` ディレクトリや一時ファイルはすべて親フォルダ配下（`pytest` の `tmp_path` フィクスチャ等）で完結させ、親フォルダ外に痕跡を残さないこと。
