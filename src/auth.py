import json
import os
import re
from dataclasses import dataclass
from typing import Any

import google.auth
from google.auth.credentials import Credentials as BaseCredentials
from google.auth.transport.requests import Request
from google.cloud import secretmanager
from google.oauth2.credentials import Credentials as OAuthCredentials
from googleapiclient.discovery import build
from google import genai

SCOPES = [
	"https://www.googleapis.com/auth/gmail.modify",
	"https://www.googleapis.com/auth/drive",
	"https://www.googleapis.com/auth/documents",
	"https://www.googleapis.com/auth/spreadsheets",
]

_UNEXPANDED_VAR_PATTERN = re.compile(
	r"\$(?:\{[A-Za-z_][A-Za-z0-9_]*\}|[A-Za-z_][A-Za-z0-9_]*)"
)


@dataclass
class AuthenticatedClients:
	gmail: Any
	drive: Any
	docs: Any
	genai_client: genai.Client


def _expand_value(raw_value: str) -> str:
	"""環境変数（$HOME, $GCP_PROJECT_ID 等）および ~ を展開する。"""
	return os.path.expanduser(os.path.expandvars(raw_value.strip()))


def _resolve_setting(
	yaml_value: Any,
	env_var_name: str,
	*,
	required: bool = True,
) -> str:
	"""
	環境変数を優先し、未設定の場合は YAML 値内の環境変数表現を展開して返す。
	未展開の $VAR が残った場合、required=True なら ValueError を送出する。
	"""
	env_override = os.environ.get(env_var_name)
	if env_override is not None and env_override.strip():
		resolved = _expand_value(env_override)
	else:
		raw_str = "" if yaml_value is None else str(yaml_value)
		resolved = _expand_value(raw_str)

	if _UNEXPANDED_VAR_PATTERN.search(resolved):
		if required:
			raise ValueError(
				f"設定値に未展開の環境変数が含まれています ({env_var_name}): {resolved}"
			)
		return ""

	if required and not resolved:
		raise ValueError(
			f"必須設定が未設定です。環境変数 {env_var_name} または job_params.yaml を確認してください。"
		)

	return resolved


def _access_secret_text(
	sm_client: secretmanager.SecretManagerServiceClient,
	project_id: str,
	secret_name: str,
) -> str:
	"""Secret Manager の latest バージョンをオンメモリで文字列取得する。"""
	secret_path = f"projects/{project_id}/secrets/{secret_name}/versions/latest"
	response = sm_client.access_secret_version(request={"name": secret_path})
	return response.payload.data.decode("utf-8")


def load_wif_credentials(
	wif_config_path: str,
	default_project_id: str,
) -> tuple[BaseCredentials, str]:
	"""X.509 WIF設定ファイル（読み取り専用）からGCP認証情報を取得する。"""
	resolved_wif_path = _expand_value(wif_config_path)
	if not resolved_wif_path or _UNEXPANDED_VAR_PATTERN.search(resolved_wif_path):
		raise ValueError(f"WIF設定ファイルパスが未解決です: {resolved_wif_path}")

	wif_creds, detected_project_id = google.auth.load_credentials_from_file(
		resolved_wif_path
	)

	resolved_default_project = _expand_value(default_project_id)
	if _UNEXPANDED_VAR_PATTERN.search(resolved_default_project):
		resolved_default_project = ""

	project_id = resolved_default_project or detected_project_id or ""
	if not project_id:
		raise ValueError(
			"GCPプロジェクトIDが解決できません。環境変数 GCP_PROJECT_ID を設定してください。"
		)

	return wif_creds, project_id


def build_workspace_oauth_credentials(
	wif_creds: BaseCredentials,
	project_id: str,
	secret_name: str,
	sm_client: secretmanager.SecretManagerServiceClient | None = None,
) -> OAuthCredentials:
	"""Secret ManagerからOAuth認証情報をオンメモリ展開・リフレッシュし、辞書を即座に破棄する。"""
	client = sm_client or secretmanager.SecretManagerServiceClient(credentials=wif_creds)
	raw_json = _access_secret_text(client, project_id, secret_name)
	oauth_data = json.loads(raw_json)
	del raw_json
	try:
		creds = OAuthCredentials(
			token=oauth_data.get("token"),
			refresh_token=oauth_data["refresh_token"],
			token_uri=oauth_data.get("token_uri", "https://oauth2.googleapis.com/token"),
			client_id=oauth_data["client_id"],
			client_secret=oauth_data["client_secret"],
			scopes=SCOPES,
		)
		creds.refresh(Request())
		return creds
	finally:
		oauth_data.clear()
		del oauth_data


def build_gemini_developer_client(
	sm_client: secretmanager.SecretManagerServiceClient,
	project_id: str,
	secret_name: str,
) -> genai.Client:
	"""Secret ManagerからGemini APIキーをオンメモリ取得し、Developer APIクライアントを返す。"""
	api_key = _access_secret_text(sm_client, project_id, secret_name).strip()
	try:
		if not api_key:
			raise ValueError(f"Secret Manager のシークレットが空です: {secret_name}")
		return genai.Client(api_key=api_key)
	finally:
		del api_key


def initialize_clients(job_params: dict[str, Any]) -> AuthenticatedClients:
	"""各種APIクライアントを初期化して返す。"""
	gcp_cfg = job_params["gcp"]
	gemini_cfg = job_params["gemini"]

	wif_path = _resolve_setting(
		gcp_cfg.get("wif_config_path"),
		"WIF_CONFIG_PATH",
		required=True,
	)
	oauth_secret_name = _resolve_setting(
		gcp_cfg.get("oauth_secret_name"),
		"OAUTH_SECRET_NAME",
		required=True,
	)
	gemini_secret_name = _resolve_setting(
		gemini_cfg.get("api_key_secret_name"),
		"GEMINI_API_KEY_SECRET_NAME",
		required=True,
	)
	default_project_id = _resolve_setting(
		gcp_cfg.get("project_id"),
		"GCP_PROJECT_ID",
		required=False,
	)

	wif_creds, project_id = load_wif_credentials(wif_path, default_project_id)
	sm_client = secretmanager.SecretManagerServiceClient(credentials=wif_creds)

	oauth_creds = build_workspace_oauth_credentials(
		wif_creds,
		project_id,
		oauth_secret_name,
		sm_client=sm_client,
	)
	genai_client = build_gemini_developer_client(
		sm_client,
		project_id,
		gemini_secret_name,
	)

	gmail_service = build("gmail", "v1", credentials=oauth_creds, cache_discovery=False)
	drive_service = build("drive", "v3", credentials=oauth_creds, cache_discovery=False)
	docs_service = build("docs", "v1", credentials=oauth_creds, cache_discovery=False)

	return AuthenticatedClients(
		gmail=gmail_service,
		drive=drive_service,
		docs=docs_service,
		genai_client=genai_client,
	)
