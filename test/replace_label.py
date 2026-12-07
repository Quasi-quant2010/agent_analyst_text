import argparse
import json
import os
import google.auth
from google.auth.transport.requests import Request
from google.cloud import secretmanager
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

WIF_CONFIG_PATH = "/home/tanakai/.config/gcp-wif/wif-cred-config.json"
SECRET_NAME = os.environ.get("OAUTH_SECRET_NAME", "workspace-oauth-token")

SCOPES = [
	"https://www.googleapis.com/auth/gmail.modify",
	"https://www.googleapis.com/auth/drive",
	"https://www.googleapis.com/auth/documents",
	"https://www.googleapis.com/auth/spreadsheets",
]

LABEL_FROM = "note/要約対象"
LABEL_TO = "note/要約済"


def get_gmail_service():
	wif_creds, project_id = google.auth.load_credentials_from_file(WIF_CONFIG_PATH)
	project_id = project_id or "433090176470"

	sm_client = secretmanager.SecretManagerServiceClient(credentials=wif_creds)
	secret_path = f"projects/{project_id}/secrets/{SECRET_NAME}/versions/latest"
	response = sm_client.access_secret_version(request={"name": secret_path})

	oauth_data = json.loads(response.payload.data.decode("utf-8"))
	try:
		creds = Credentials(
			token=oauth_data.get("token"),
			refresh_token=oauth_data["refresh_token"],
			token_uri=oauth_data.get("token_uri", "https://oauth2.googleapis.com/token"),
			client_id=oauth_data["client_id"],
			client_secret=oauth_data["client_secret"],
			scopes=SCOPES,
		)
		creds.refresh(Request())
	finally:
		oauth_data.clear()
		del oauth_data

	return build("gmail", "v1", credentials=creds, cache_discovery=False)


def get_label_id_map(service) -> dict[str, str]:
	res = service.users().labels().list(userId="me").execute()
	return {label["name"]: label["id"] for label in res.get("labels", [])}


def fetch_message_ids_by_label(service, label_id: str) -> list[str]:
	message_ids = []
	page_token = None

	while True:
		res = (
			service.users()
			.messages()
			.list(userId="me", labelIds=[label_id], pageToken=page_token)
			.execute()
		)
		for msg in res.get("messages", []):
			message_ids.append(msg["id"])

		page_token = res.get("nextPageToken")
		if not page_token:
			break

	return message_ids


def replace_label(
	service, label_from_name: str, label_to_name: str, dry_run: bool = False
) -> None:
	mode_prefix = "[DRY-RUN] " if dry_run else ""
	label_map = get_label_id_map(service)

	if label_from_name not in label_map:
		raise ValueError(f"変更元ラベルが見つかりません: {label_from_name}")
	if label_to_name not in label_map:
		raise ValueError(f"変更先ラベルが見つかりません: {label_to_name}")

	from_id = label_map[label_from_name]
	to_id = label_map[label_to_name]

	if dry_run:
		print(f"{mode_prefix}ラベル解決確認: {label_from_name} ({from_id}) -> {label_to_name} ({to_id})")

	message_ids = fetch_message_ids_by_label(service, from_id)
	if not message_ids:
		print(f"{mode_prefix}[INFO] 対象メール0件: {label_from_name}")
		return

	print(f"{mode_prefix}[INFO] 対象メール件数: {len(message_ids)} 件")

	for msg_id in message_ids:
		meta = (
			service.users()
			.messages()
			.get(userId="me", id=msg_id, format="metadata", metadataHeaders=["Subject"])
			.execute()
		)
		headers = meta.get("payload", {}).get("headers", [])
		subject = next(
			(h["value"] for h in headers if h["name"].lower() == "subject"), "(件名なし)"
		)

		if dry_run:
			print(
				f"{mode_prefix}変更予定 ({label_from_name} -> {label_to_name}): {msg_id} | {subject}"
			)
			continue

		service.users().messages().modify(
			userId="me",
			id=msg_id,
			body={
				"addLabelIds": [to_id],
				"removeLabelIds": [from_id],
			},
		).execute()

		print(
			f"[OK] ラベル変更完了 ({label_from_name} -> {label_to_name}): {msg_id} | {subject}"
		)


def parse_args() -> argparse.Namespace:
	parser = argparse.ArgumentParser(description="Gmail ラベル付け替えスクリプト")
	parser.add_argument(
		"--dry-run",
		action="store_true",
		help="実際のラベル変更を行わず、対象メールと変更予定のみを表示する",
	)
	return parser.parse_args()


if __name__ == "__main__":
	args = parse_args()
	gmail_service = get_gmail_service()
	replace_label(gmail_service, LABEL_FROM, LABEL_TO, dry_run=args.dry_run)
