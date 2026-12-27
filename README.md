# 残タスク
- key rotation for gemini api key
  - [OK] 1. X.509 WIF による GCP 認証成功 (Project: 433090176470)
  - [OK] 2. Secret Manager からの OAuth トークン展開成功
  - ① Secret Manager から Gemini API キーをオンメモリ取得する手順
  - 1. Secret Manager へのキー登録（履歴・改行混入を防ぐ）
  - 2. キーをローテーションするバッチを作って
- pronpt

# 証券分析バッチエージェント (agent_analyst_text)

Raspberry Pi 上で `cron` により定期実行し、Gmail の対象メール（`note/要約対象`）を Gemini Developer API で分析し、Google ドキュメントとして Google Drive に保存するバッチエージェントです。

- システム要件・仕様: [`docs/DESIGN-SYSTEM.md`](./docs/DESIGN-SYSTEM.md)
- GCP 認証・認可・シークレット管理詳細: [`docs/DESIGN-AUTH.md`](./docs/DESIGN-AUTH.md)

## 1. セットアップ手順

```bash
cd "$HOME/agent/agent_analyst_text"
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt
```

## 2. 環境変数・Secret Manager・設定ファイルの準備

1. **Secret Manager の事前準備**
   X.509 WIF に紐づくサービスアカウントへ `roles/secretmanager.secretAccessor` を付与し、以下の2つのシークレットを登録しておきます（平文の `token.json` や `GEMINI_API_KEY` をローカルに保持しない構成です）。
   - `workspace-oauth-token`: OAuth 2.0 認証情報 JSON
   - `gemini-api-key`: Google AI Studio で発行した Gemini API キー（購読レポート・個人メール送信時は **有料枠 / Paid Tier** を利用）

2. **環境変数の設定**
   手動実行時はシェルで以下の環境変数を設定します（実値は Git 管理対象に含めません）。
   ```bash
   export GCP_PROJECT_ID="<your-gcp-project-id>"

   # 必要に応じてデフォルト値を上書き可能
   # export WIF_CONFIG_PATH="$HOME/.config/gcp-wif/wif-cred-config.json"
   # export OAUTH_SECRET_NAME="workspace-oauth-token"
   # export GEMINI_API_KEY_SECRET_NAME="gemini-api-key"
   ```
   ※`config/job_params.yaml` 内の `$HOME` および `$GCP_PROJECT_ID` は実行時に `src/auth.py` が展開します。認証ファイル・ディレクトリは実行ユーザー（`$USER`）所有で **フォルダ `chmod 700` ／ ファイル `chmod 600`** を維持してください。

3. **設定ファイルとプロンプトの編集**
   - `config/job_params.yaml` の `drive.output_folder_id`（および必要に応じて `drive.reference_folder_id`）に実際の Google Drive フォルダ ID を設定します。
   - `prompts/analysis_prompt.md` に証券分析用のプロンプト本文を記載します（出力の 1 行目に `# <タイトル>` を出力する指示を含めてください）。

## 3. テスト・疎通確認・動作確認

```bash
# 単体テスト（外部API・認証ファイルはすべてモック） with pyproject.toml
.venv/bin/pytest -v

# Secret Manager 経由の Gemini Developer API 疎通確認
GCP_PROJECT_ID="<your-gcp-project-id>" .venv/bin/python verify_gemini_sm.py
GCP_PROJECT_ID="<your-gcp-project-id>" .venv/bin/python verify_gemini_sm.py --with-config

# ドライラン（Google Docs作成・Gmailラベル変更を行わずに動作確認）
GCP_PROJECT_ID="<your-gcp-project-id>" .venv/bin/python stock_analysis_note.py --dry-run

# 本番実行
GCP_PROJECT_ID="<your-gcp-project-id>" .venv/bin/python stock_analysis_note.py
```

## 4. cron 定期実行設定例（毎日 07:00 実行）

`crontab -e` で以下を登録します。

```cron
GCP_PROJECT_ID=<your-gcp-project-id>
# 必要に応じて上書き（crontabの変数定義行では $HOME が展開されないため、上書き時は絶対パスで記述）
# OAUTH_SECRET_NAME=workspace-oauth-token
# GEMINI_API_KEY_SECRET_NAME=gemini-api-key
# WIF_CONFIG_PATH=/absolute/path/to/.config/gcp-wif/wif-cred-config.json

# コマンド行内では cron が自動設定する $HOME を利用可能
0 7 * * * "$HOME/agent/agent_analyst_text/.venv/bin/python" "$HOME/agent/agent_analyst_text/stock_analysis_note.py" >> "$HOME/agent/agent_analyst_text/logs/cron.log" 2>&1
```
