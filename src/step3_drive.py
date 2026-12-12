import io
import json
import logging
import shutil
from pathlib import Path
from typing import Any

from googleapiclient.http import MediaIoBaseUpload

logger = logging.getLogger(__name__)


def run_step3_save_google_docs(
	drive_service: Any,
	job_params: dict[str, Any],
	manifest_records: list[dict[str, str]],
	step3_input_dir: Path,
	step3_output_dir: Path,
	dry_run: bool = False,
) -> list[dict[str, Any]]:
	"""
	Step 3: Step 2 で生成された .md ファイルを1件ずつ読み込み、
	Google Drive の指定フォルダへ Google Docs 形式で新規保存する（既存同名ファイルは上書きしない）。
	"""
	if not manifest_records:
		logger.info("Step 3: 保存対象0件のためスキップします。")
		return []

	output_folder_id = job_params["drive"]["output_folder_id"]
	results: list[dict[str, Any]] = []

	for item in manifest_records:
		message_id = item["message_id"]
		title = item["title"]
		src_md_path = Path(item["md_path"])

		# step3/input へコピー配置
		staged_md_path = step3_input_dir / src_md_path.name
		shutil.copy2(src_md_path, staged_md_path)

		if dry_run:
			logger.info(
				"[DRY-RUN] Google Docs 保存予定: title='%s', folder_id='%s', message_id=%s",
				title,
				output_folder_id,
				message_id,
			)
			results.append(
				{
					"message_id": message_id,
					"title": title,
					"file_id": "DRY_RUN_SKIPPED",
					"web_view_link": "",
					"status": "dry_run",
				}
			)
			continue

		# 1ファイルずつ読み込み、アップロード後にメモリ解放
		md_bytes = staged_md_path.read_bytes()
		media = MediaIoBaseUpload(
			io.BytesIO(md_bytes),
			mimetype="text/markdown",
			resumable=False,
		)
		file_metadata = {
			"name": title,
			"mimeType": "application/vnd.google-apps.document",
			"parents": [output_folder_id],
		}

		created = (
			drive_service.files()
			.create(
				body=file_metadata,
				media_body=media,
				fields="id, name, webViewLink",
			)
			.execute()
		)

		del md_bytes
		del media

		doc_id = created["id"]
		web_link = created.get("webViewLink", "")
		logger.info("Step 3: Google Docs 保存完了 -> title='%s', doc_id=%s", title, doc_id)

		results.append(
			{
				"message_id": message_id,
				"title": title,
				"file_id": doc_id,
				"web_view_link": web_link,
				"status": "success",
			}
		)

	(step3_output_dir / "upload_results.json").write_text(
		json.dumps(results, ensure_ascii=False, indent=2),
		encoding="utf-8",
	)
	return results
