import base64
import html
import json
import logging
import re
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)
JST = timezone(timedelta(hours=9))


def get_label_id_map(gmail_service: Any) -> dict[str, str]:
	"""Gmailのラベル表示名（階層スラッシュ含む）から内部IDへのマップを取得する。"""
	res = gmail_service.users().labels().list(userId="me").execute()
	return {label["name"]: label["id"] for label in res.get("labels", [])}


def _decode_base64url(data: str) -> str:
	padded = data + "=" * (-len(data) % 4)
	return base64.urlsafe_b64decode(padded.encode("utf-8")).decode("utf-8", errors="replace")


def _strip_html_tags(raw_html: str) -> str:
	text = re.sub(r"<(script|style)[^>]*>.*?</\1>", "", raw_html, flags=re.DOTALL | re.IGNORECASE)
	text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
	text = re.sub(r"</p\s*>", "\n\n", text, flags=re.IGNORECASE)
	text = re.sub(r"<[^>]+>", "", text)
	return html.unescape(text).strip()


def _extract_body_from_payload(payload: dict[str, Any]) -> str:
	"""MIMEパートを再帰走査し、text/plain（なければtext/html変換）を抽出する。添付ファイルは無視する。"""
	plain_parts: list[str] = []
	html_parts: list[str] = []

	def _walk(part: dict[str, Any]) -> None:
		filename = part.get("filename", "")
		if filename:
			return

		mime_type = part.get("mimeType", "")
		body_data = part.get("body", {}).get("data")

		if mime_type == "text/plain" and body_data:
			plain_parts.append(_decode_base64url(body_data))
		elif mime_type == "text/html" and body_data:
			html_parts.append(_decode_base64url(body_data))

		for sub_part in part.get("parts", []):
			_walk(sub_part)

	_walk(payload)

	if plain_parts:
		return "\n".join(plain_parts).strip()
	if html_parts:
		return _strip_html_tags("\n".join(html_parts))
	return ""


def _parse_received_at(headers: list[dict[str, str]], internal_date_ms: str | None) -> str:
	date_header = next((h["value"] for h in headers if h["name"].lower() == "date"), None)
	if date_header:
		try:
			dt = parsedate_to_datetime(date_header)
			if dt.tzinfo is None:
				dt = dt.replace(tzinfo=JST)
			return dt.astimezone(JST).isoformat()
		except Exception:
			pass

	if internal_date_ms:
		dt = datetime.fromtimestamp(int(internal_date_ms) / 1000.0, tz=JST)
		return dt.isoformat()

	return datetime.now(JST).isoformat()


def run_step1_extract_gmail(
	gmail_service: Any,
	job_params: dict[str, Any],
	step1_input_dir: Path,
	step1_output_dir: Path,
) -> list[str]:
	"""
	Step 1: prepare_label に一致するメールを抽出し、1メール1JSONでディスク保存する。
	戻り値は保存されたJSONファイルパスの配列（メモリ節約のため実体は返さない）。
	"""
	prepare_label = job_params["gmail"]["prepare_label"]

	# 適用条件スナップショットを保存
	snapshot = {
		"prepare_label": prepare_label,
		"executed_at": datetime.now(JST).isoformat(),
	}
	(step1_input_dir / "extract_params.json").write_text(
		json.dumps(snapshot, ensure_ascii=False, indent=2),
		encoding="utf-8",
	)

	label_map = get_label_id_map(gmail_service)
	if prepare_label not in label_map:
		raise ValueError(f"抽出対象ラベルが見つかりません: {prepare_label}")

	prepare_label_id = label_map[prepare_label]

	message_ids: list[str] = []
	page_token: str | None = None
	while True:
		res = (
			gmail_service.users()
			.messages()
			.list(userId="me", labelIds=[prepare_label_id], pageToken=page_token)
			.execute()
		)
		for msg in res.get("messages", []):
			message_ids.append(msg["id"])
		page_token = res.get("nextPageToken")
		if not page_token:
			break

	logger.info("Step 1: ラベル '%s' の該当メール件数 = %d 件", prepare_label, len(message_ids))
	if not message_ids:
		return []

	saved_json_paths: list[str] = []

	for msg_id in message_ids:
		full_msg = (
			gmail_service.users()
			.messages()
			.get(userId="me", id=msg_id, format="full")
			.execute()
		)
		payload = full_msg.get("payload", {})
		headers = payload.get("headers", [])
		subject = next(
			(h["value"] for h in headers if h["name"].lower() == "subject"),
			"(件名なし)",
		)
		received_at = _parse_received_at(headers, full_msg.get("internalDate"))
		body_text = _extract_body_from_payload(payload)

		try:
			dt_prefix = datetime.fromisoformat(received_at).strftime("%Y%m%d_%H%M%S")
		except ValueError:
			dt_prefix = datetime.now(JST).strftime("%Y%m%d_%H%M%S")

		out_file = step1_output_dir / f"{dt_prefix}_{msg_id}.json"
		mail_record = {
			"message_id": msg_id,
			"received_at": received_at,
			"subject": subject,
			"body": body_text,
		}
		out_file.write_text(
			json.dumps(mail_record, ensure_ascii=False, indent=2),
			encoding="utf-8",
		)
		saved_json_paths.append(str(out_file))
		logger.info("Step 1: 保存完了 -> %s (件名: %s)", out_file.name, subject)

		# メモリ解放
		del full_msg
		del mail_record

	saved_json_paths.sort()
	return saved_json_paths


def update_mail_label(
	gmail_service: Any,
	message_id: str,
	prepare_label: str,
	done_label: str,
	dry_run: bool = False,
) -> None:
	"""Step 3 保存成功後に、該当メールのラベルを prepare_label から done_label へ付け替える。"""
	if dry_run:
		logger.info("[DRY-RUN] ラベル付け替えスキップ: %s (%s -> %s)", message_id, prepare_label, done_label)
		return

	label_map = get_label_id_map(gmail_service)
	if prepare_label not in label_map:
		raise ValueError(f"変更元ラベルが見つかりません: {prepare_label}")
	if done_label not in label_map:
		raise ValueError(f"変更先ラベルが見つかりません: {done_label}")

	gmail_service.users().messages().modify(
		userId="me",
		id=message_id,
		body={
			"addLabelIds": [label_map[done_label]],
			"removeLabelIds": [label_map[prepare_label]],
		},
	).execute()
	logger.info("ラベル更新完了: %s (%s -> %s)", message_id, prepare_label, done_label)
