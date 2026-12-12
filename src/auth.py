import json
import os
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


@dataclass
class AuthenticatedClients:
	gmail: Any
	drive: Any
	docs: Any
	genai_client: genai.Client


def load_wif_credentials(wif_config_path: str, default_project_id: str) -> tuple[BaseCredentials, str]:
	"""X.509 WIF設定ファイル（読み取り専用）からGCP認証情報を取得する。"""
	wif_creds, detected_project_id = google.auth.load_credentials_from_file(wif_config_path)
	project_id = detected_project_id or default_project_id
	return wif_creds, project_id


def build_workspace_oauth_credentials(
	wif_creds: BaseCredentials,
	project_id: str,
	secret_name: str,
) -> OAuthCredentials:
	"""Secret ManagerからOAuth認証情報をオンメモリ展開・リフレッシュし、辞書を即座に破棄する。"""
	sm_client = secretmanager.SecretManagerServiceClient(credentials=wif_creds)
	secret_path = f"projects/{project_id}/secrets/{secret_name}/versions/latest"
	response = sm_client.access_secret_version(request={"name": secret_path})

	oauth_data = json.loads(response.payload.data.decode("utf-8"))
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


def initialize_clients(job_params: dict[str, Any]) -> AuthenticatedClients:
	"""各種APIクライアントを初期化して返す。"""
	gcp_cfg = job_params["gcp"]
	gemini_cfg = job_params["gemini"]

	wif_path = os.environ.get("WIF_CONFIG_PATH", gcp_cfg["wif_config_path"])
	secret_name = os.environ.get("OAUTH_SECRET_NAME", gcp_cfg["oauth_secret_name"])
	default_project_id = str(gcp_cfg["project_id"])

	wif_creds, project_id = load_wif_credentials(wif_path, default_project_id)
	oauth_creds = build_workspace_oauth_credentials(wif_creds, project_id, secret_name)

	gmail_service = build("gmail", "v1", credentials=oauth_creds, cache_discovery=False)
	drive_service = build("drive", "v3", credentials=oauth_creds, cache_discovery=False)
	docs_service = build("docs", "v1", credentials=oauth_creds, cache_discovery=False)

	genai_client = genai.Client(
		vertexai=True,
		credentials=wif_creds,
		project=project_id,
		location=gemini_cfg.get("location", "global"),
	)

	return AuthenticatedClients(
		gmail=gmail_service,
		drive=drive_service,
		docs=docs_service,
		genai_client=genai_client,
	)
