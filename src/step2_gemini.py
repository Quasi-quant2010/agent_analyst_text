import json
import logging
import re
from pathlib import Path
from typing import Any

from google.genai import types

logger = logging.getLogger(__name__)


def _sanitize_filename(title: str) -> str:
	"""タイトル文字列からファイル名に使用できない文字を除去する。"""
	cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", title).strip()
	return cleaned or "untitled_report"


def _extract_title_from_markdown(md_text: str) -> str:
	"""生成されたMarkdownの1行目（# タイトル）からタイトルを抽出する。"""
	for line in md_text.splitlines():
		stripped = line.strip()
		if stripped:
			if stripped.startswith("#"):
				raw_title = re.sub(r"^#+\s*", "", stripped)
				return _sanitize_filename(raw_title)
			return _sanitize_filename(stripped)
	return "untitled_report"


def _build_drive_reference_tools(drive_service: Any, reference_folder_id: str) -> list[Any]:
	"""
	プロンプトで過去分析参照が指示された際にGeminiが自律呼び出しする
	Google Drive読み取り専用ツール群を構築する。
	"""

	def list_past_analysis_docs(query_keyword: str = "", limit: int = 10) -> str:
		"""指定されたGoogle Drive参照フォルダ内の過去分析Googleドキュメント一覧を検索して返す。"""
		q_parts = [
			f"'{reference_folder_id}' in parents",
			"mimeType = 'application/vnd.google-apps.document'",
			"trashed = false",
		]
		if query_keyword:
			escaped = query_keyword.replace("'", "\\'")
			q_parts.append(f"name contains '{escaped}'")

		res = (
			drive_service.files()
			.list(
				q=" and ".join(q_parts),
				pageSize=min(max(limit, 1), 30),
				orderBy="createdTime desc",
				fields="files(id, name, createdTime)",
			)
			.execute()
		)
		files = res.get("files", [])
		return json.dumps(files, ensure_ascii=False)

	def read_past_analysis_doc(file_id: str) -> str:
		"""指定されたfile_idの過去分析Googleドキュメントの本文テキストを取得する。"""
		content_bytes = (
			drive_service.files()
			.export(fileId=file_id, mimeType="text/plain")
			.execute()
		)
		if isinstance(content_bytes, bytes):
			return content_bytes.decode("utf-8", errors="replace")
		return str(content_bytes)

	return [list_past_analysis_docs, read_past_analysis_doc]


def run_step2_gemini_analysis(
	genai_client: Any,
	drive_service: Any,
	job_params: dict[str, Any],
	json_file_paths: list[str],
	step2_input_dir: Path,
	step2_output_dir: Path,
) -> list[dict[str, str]]:
	"""
	Step 2: ファイル名配列のみを受け取り、forループ内で1件ずつJSONを都度readしてGeminiで分析する。
	戻り値は Step 3 に渡す軽量メタデータ一覧（本文は保持しない）。
	"""
	# step2/input/ にはファイルパス一覧のみ記録（実体は持たない）
	(step2_input_dir / "file_list.json").write_text(
		json.dumps(json_file_paths, ensure_ascii=False, indent=2),
		encoding="utf-8",
	)

	if not json_file_paths:
		logger.info("Step 2: 分析対象ファイル0件のためスキップします。")
		return []

	prompt_path = Path(job_params["paths"]["prompt_path"])
	if not prompt_path.exists():
		raise FileNotFoundError(f"プロンプトファイルが見つかりません: {prompt_path}")
	system_prompt = prompt_path.read_text(encoding="utf-8")

	gemini_cfg = job_params["gemini"]
	model_name = gemini_cfg["model_name"]
	thinking_level = gemini_cfg.get("thinking_level", "HIGH")
	include_thoughts = bool(gemini_cfg.get("include_thoughts", False))
	temperature = float(gemini_cfg.get("temperature", 1.0))
	enable_grounding = bool(gemini_cfg.get("enable_grounding", False))

	reference_folder_id = job_params.get("drive", {}).get("reference_folder_id", "")

	if enable_grounding:
		tools: list[Any] | None = [types.Tool(google_search=types.GoogleSearch())]
	elif reference_folder_id and reference_folder_id != "YOUR_REFERENCE_FOLDER_ID":
		tools = _build_drive_reference_tools(drive_service, reference_folder_id)
	else:
		tools = None

	gen_config = types.GenerateContentConfig(
		system_instruction=system_prompt,
		temperature=temperature,
		thinking_config=types.ThinkingConfig(
			thinking_level=thinking_level,
			include_thoughts=include_thoughts,
		),
		tools=tools,
	)

	manifest_records: list[dict[str, str]] = []

	for json_path_str in json_file_paths:
		json_path = Path(json_path_str)
		# ループ内で1件ずつ実体を都度read
		email_data = json.loads(json_path.read_text(encoding="utf-8"))

		message_id = email_data["message_id"]
		received_at = email_data["received_at"]
		subject = email_data["subject"]
		body = email_data["body"]

		user_content = (
			f"【メール受信日時】\n{received_at}\n\n"
			f"【メール件名】\n{subject}\n\n"
			f"【メール本文】\n{body}"
		)

		# APIリクエスト前に大きなメールオブジェクトを解放
		del email_data
		del body

		logger.info("Step 2: Gemini API 分析開始 -> message_id=%s (件名: %s)", message_id, subject)
		response = genai_client.models.generate_content(
			model=model_name,
			contents=user_content,
			config=gen_config,
		)
		del user_content

		result_md = response.text or ""
		if not result_md.strip():
			raise RuntimeError(f"Gemini API から空のレスポンスが返却されました: message_id={message_id}")

		title = _extract_title_from_markdown(result_md)
		# ローカルstep2/output内で万が一同名になった場合のみ識別子を付与
		md_file = step2_output_dir / f"{title}.md"
		if md_file.exists():
			md_file = step2_output_dir / f"{title}_{message_id}.md"

		md_file.write_text(result_md, encoding="utf-8")
		logger.info("Step 2: 分析結果保存完了 -> %s", md_file.name)

		manifest_records.append(
			{
				"message_id": message_id,
				"title": title,
				"md_path": str(md_file),
			}
		)

		del response
		del result_md

	(step2_output_dir / "_manifest.json").write_text(
		json.dumps(manifest_records, ensure_ascii=False, indent=2),
		encoding="utf-8",
	)
	return manifest_records
