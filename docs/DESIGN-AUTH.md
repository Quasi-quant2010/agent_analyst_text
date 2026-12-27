## GCP連携・認証・シークレット管理仕様

本システム（`ラズパイ ⇔ GCP ⇔ Google Workspace / Gemini Developer API`）の認証・認可は、既存の `AWS (ECS) ⇔ GCP ⇔ BQ/GCS` と同様に **2段階の関門** に分解して設計する。

* **左側の関門（実行基盤 → GCP）：認証（Authentication）**
アクセス元が正規の Raspberry Pi であることを暗号学的に検証し、GCP の入り口を通過する。
* **右側の関門（GCP → ターゲット）：認可（Authorization）**
接続先リソースの所有者（GCP プロジェクト自身か、個人の Google アカウントか）に応じて、操作権限を制御する。

---

### 1. 全体比較：AWS連携とラズパイ確定仕様の対応表

| 比較項目 | 既存の理解：AWS (ECS) ⇔ GCP ⇔ BQ/GCS | 旧案（修正前） | 確定仕様：ラズパイ ⇔ GCP ⇔ Workspace / Gemini Developer API |
| :--- | :--- | :--- | :--- |
| **実行環境（左側）** | AWS ECS（マネージドクラウド） | 自宅ネットワーク上の Raspberry Pi | 自宅ネットワーク上の Raspberry Pi（実行ユーザー: `$USER`） |
| **左側の認証方式（GCPへの入り方）** | WIF（AWS STS 署名トークンを検証し短期トークンを発行） | 静的 JSON ファイル保持（SAキー / `credentials.json` / `token.json`） | **X.509 証明書 ＋ WIF**（自己署名 CA の証明書チェーンを STS で検証し、短期 `wif_creds` を動的発行） |
| **対象データ（右側）** | BQ / GCS（GCP プロジェクト所属） | Gmail / Drive / Docs（個人アカウント所属） | **2系統**：Gemini Developer API（Google AI Studio 発行）＋ Gmail / Drive / Docs（個人アカウント所属） |
| **右側の認可方式（データへの触れ方）** | GCP SA に IAM ロールを付与 | ローカル `token.json` による OAuth 2.0 委任（または SA + DWD） | **Gemini API**：Secret Manager 正本の **API キー**<br>**Workspace**：Secret Manager 正本の **OAuth 2.0 ユーザー委任**（SA + DWD は有料組織向け参考案） |
| **シークレット管理** | AWS Secrets Manager ＋ IAM ロールによる自動注入 | リポジトリ外の平文 `credentials.json` / `token.json`（Secret Manager は補助） | **GCP Secret Manager 正本**＋オンメモリ展開・`finally` 即破棄（ローカルは隔離領域の X.509 関連ファイルのみ） |

---

### 2. 左側の仕様：Raspberry Pi → GCP（X.509 WIF による動的認証）

自宅ネットワーク上の Raspberry Pi には AWS IAM / STS のような親クラウドのマネージド IdP が存在せず、プライベート IP も認証根拠にはならない。しかし、**X.509 クライアント証明書と GCP Workload Identity Federation（WIF）を組み合わせることで、無期限の静的 SA キーやローカルの `token.json` を持たない動的認証を実現できる**。

1. **トラストストアの登録（GCP 側）**
   GCP プロジェクト（Project ID: `$GCP_PROJECT_ID`）の WIF プール・プロバイダにルート CA 証明書を登録し、発行元 CA が署名したクライアント証明書のみを信頼するよう構成する。
2. **短期トークンの動的発行（実行時）**
   Raspberry Pi 側では、隔離ディレクトリに配置した WIF 設定（`$HOME/.config/gcp-wif/wif-cred-config.json`）、証明書設定（`$HOME/.config/gcp-wif/certificate_config.json`）、および定期ローテーション対象の X.509 証明書・秘密鍵（`$HOME/.config/gcp-wif/certs/` 配下）を読み込む。
3. **静的キーとの本質的な違い**
   クライアント証明書の秘密鍵自体はローカルに存在するが、「GCP 上で無期限かつ広範囲な権限を持ち回る静的 SA キー」や「個人メールを直接操作できる平文 `token.json`」をディスクに保持する必要がない。証明書は定期ローテーションと CA 側での失効・差し替えによってライフサイクルを管理できる。

---

### 3. 右側の仕様：GCP → Gemini Developer API / Google Workspace（2系統の認可）

#### 3.1 Gemini Developer API（Google AI Studio 発行キー）への認可【Secret Manager 正本】
Vertex AI 経由（IAM 認可）ではなく、Google AI Studio で発行した Gemini API キーで **Gemini Developer API**（`generativelanguage.googleapis.com`）へ接続する。
API キーは Raspberry Pi のローカルファイル・環境変数・`crontab` には保持せず、**GCP Secret Manager（シークレット名: `$GEMINI_API_KEY_SECRET_NAME`、デフォルト: `gemini-api-key`）を正本として登録**する。バッチ実行時は `wif_creds`（`roles/secretmanager.secretAccessor`）でオンメモリ取得し、`google-genai` SDK の `genai.Client(api_key=...)`（`vertexai=True` は使用しない）へ渡す。
※購読レポートや個人メール等の保護対象テキストを送信するため、Google AI Studio 側では **有料枠（Paid Tier）** を前提とする。

#### 3.2 Google Workspace（Gmail / Drive / Docs）への認可【個人アカウント】
Gmail のメールやマイドライブのドキュメントは GCP プロジェクトではなく **個人の Google アカウント（`@gmail.com`）** に紐づいている。GCP の SA はメールボックスや十分なドライブ容量を持たない別人格のロボットアカウントであるため、利用環境に応じた 2 パターンに分かれる。

* **パターンA：個人 Google アカウント（`@gmail.com`）を使う場合【本システム採用】**
  1. GCP プロジェクト（`$GCP_PROJECT_ID`）を API ハブ兼 OAuth アプリとして設定し、Gmail API / Drive API / Docs API / Sheets API（将来拡張用）を有効化する。
  2. 初回セットアップ時のみ（SSH ポートフォワーディング等による `auth_init.py` 実行で）ブラウザから利用同意を行い、リフレッシュトークンを含む OAuth 2.0 認証情報を取得する。
  3. 取得した OAuth 2.0 認証情報 JSON は、**GCP Secret Manager（シークレット名: `$OAUTH_SECRET_NAME`、デフォルト: `workspace-oauth-token`）へ正本として登録し、ローカル上の一時ファイル（`token.json` / `credentials.json`）は即座に削除する。**
  4. バッチ実行時は `wif_creds` で Secret Manager の `latest` バージョンを取得し、メモリ上で `creds.refresh(Request())` を実行して有効期限 1 時間のアクセストークンを発行したうえで、ユーザー本人として各 API を操作する。
* **パターンB：有料の Google Workspace（独自ドメイン組織）を使う場合【参考・非採用】**
  特権管理者権限がある場合は、WIF に紐づけた SA と **DWD（Domain-Wide Delegation）** を用いて、管理コンソール側で SA のクライアント ID に特定ユーザーの代理操作スコープを委任できる（AWS 構成の `Role ARN ↔ SA` に近い方式）。本システムは個人アカウントのためパターン A を採用する。

---

### 4. シークレット管理・セキュリティ境界仕様

プロジェクト（`agent_analyst_text/`）と認証基盤を以下の 4 層で分離・保護する。

1. **リポジトリとの物理分離と読み取り専用境界**
   * 認証基盤ディレクトリは実行ディレクトリ外に隔離し、対象を **`$HOME/.config`（配下の `gcp-wif/` を含む）** および **`$HOME/.secrets`** に限定する。
   * アプリケーション実行時（`src/auth.py`）は **読み取り（Read）のみ許可** し、新規作成・書き込み・上書き・`chmod` 変更・`mv` 移動・削除を厳禁とする。
   * 開発作業および単体テスト（`pytest`）では上記外部ディレクトリへ一切アクセスせず、すべてモックで代替する。
2. **OS レベルのパーミッション制限**
   * 実行ユーザー（`$USER`）所有のもと、対象ディレクトリ（サブフォルダ含む）は **`chmod 700`**、格納ファイルは **`chmod 600`** に固定する。
3. **オンメモリ展開・即時破棄と Secret Manager 正本化**
   * ローカルに置くのは WIF 設定・証明書設定・ローテーション対象の X.509 証明書／クライアント秘密鍵のみとする。静的 SA キー、`token.json`、`credentials.json`、および Gemini API キーはローカルに保存しない（※証明書発行・ローテーションに用いるルート CA 秘密鍵 `ca.key` は、運用上可能であれば Raspberry Pi 外のオフライン環境へ退避しておくと、万一の SD カード流出時の影響範囲をさらに限定できる）。
   * Secret Manager から取得した OAuth 辞書オブジェクト（`oauth_data`）はトークンリフレッシュ直後、**`finally` ブロックで `oauth_data.clear()` および `del oauth_data` を実行してメモリから即座に破棄**する。
   * Gemini API キー文字列は `genai.Client(api_key=...)` 初期化直後に **`finally` ブロックで `del api_key` を実行してローカル参照を破棄**し、ディスク・ログへは絶対に出力しない（※Python の `str` はイミュータブルであり、クライアント内部では送信のためキーをメモリ保持する）。ローテーション時は旧シークレットバージョンを無効化・破棄する。
4. **設定値の外部化と構築責任の境界**
   * WIF 設定パス・GCP プロジェクト ID・シークレット名（OAuth 用 / Gemini API キー用）はコード内に直書きせず、`config/job_params.yaml` および環境変数（`$GCP_PROJECT_ID`, `$WIF_CONFIG_PATH`, `$OAUTH_SECRET_NAME`, `$GEMINI_API_KEY_SECRET_NAME` 等）から読み込む。
   * WIF プール／プロバイダ・IAM ロール（`roles/secretmanager.secretAccessor` のみ。Vertex AI 未使用のため `roles/aiplatform.user` は不要）・Secret Manager 登録・証明書ローテーション機構は別紙「GCP連携・認証・シークレット: 手順書」に基づき構築済みとし、本エージェント（`agent_analyst_text/src/auth.py`）はこれらを消費するコードのみを実装する。

---

### 5. 利用 OAuth スコープ（パターンA 適用）

| 用途 | スコープ |
| :--- | :--- |
| Gmail 読み取り・ラベル遷移（`note/要約対象` → `note/要約済`） | `https://www.googleapis.com/auth/gmail.modify` |
| Google Drive 操作・過去分析参照・Docs 新規変換保存 | `https://www.googleapis.com/auth/drive` |
| Google Docs 作成・編集 | `https://www.googleapis.com/auth/documents` |
| Google Sheets 操作（将来拡張用） | `https://www.googleapis.com/auth/spreadsheets` |
