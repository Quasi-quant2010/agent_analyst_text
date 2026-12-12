import base64
import json
import os
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from stock_analysis_note import cleanup_old_work_dirs, main, prepare_run_directories
from src.step1_gmail import run_step1_extract_gmail, update_mail_label
from src.step2_gemini import run_step2_gemini_analysis
from src.step3_drive import run_step3_save_google_docs


@pytest.fixture
def sample_params(tmp_path: Path) -> dict:
	prompt_file = tmp_path / "analysis_prompt.md"
	prompt_file.write_text("分析システムプロンプト", encoding="utf-8")
	return {
		"gcp": {
			"project_id": "433090176470",
			"wif_config_path": "/mock/path/wif.json",
			"oauth_secret_name": "workspace-oauth-token",
		},
		"gmail": {
			"prepare_label": "note/要約対象",
			"done_label": "note/要約済",
		},
		"gemini": {
			"location": "global",
			"model_name": "gemini-4-hydrogen",
			"thinking_level": "HIGH",
			"include_thoughts": False,
			"temperature": 1.0,
			"enable_grounding": False,
		},
		"drive": {
			"output_folder_id": "folder_out_123",
			"reference_folder_id": "",
		},
		"paths": {
			"prompt_path": str(prompt_file),
			"work_base_dir": str(tmp_path / "WORK"),
			"log_dir": str(tmp_path / "logs"),
		},
		"operations": {
			"work_retention_days": 30,
		},
	}


def test_step1_extract_and_zero_stop(tmp_path: Path, sample_params: dict) -> None:
	dirs = prepare_run_directories(tmp_path / "WORK")
	mock_gmail = MagicMock()
	mock_gmail.users().labels().list().execute.return_value = {
		"labels": [
			{"name": "note/要約対象", "id": "Label_1"},
			{"name": "note/要約済", "id": "Label_2"},
		]
	}
	mock_gmail.users().messages().list().execute.return_value = {"messages": []}

	paths = run_step1_extract_gmail(mock_gmail, sample_params, dirs["step1_input"], dirs["step1_output"])
	assert paths == []


def test_full_pipeline_mocked(tmp_path: Path, sample_params: dict) -> None:
	dirs = prepare_run_directories(tmp_path / "WORK")

	# 1. Step 1 モック
	mock_gmail = MagicMock()
	mock_gmail.users().labels().list().execute.return_value = {
		"labels": [
			{"name": "note/要約対象", "id": "Label_1"},
			{"name": "note/要約済", "id": "Label_2"},
		]
	}
	mock_gmail.users().messages().list().execute.return_value = {
		"messages": [{"id": "msg_001"}]
	}
	encoded_body = base64.urlsafe_b64encode("米国金利と半導体サイクルの分析".encode("utf-8")).decode("utf-8")
	mock_gmail.users().messages().get().execute.return_value = {
		"internalDate": "1765500000000",
		"payload": {
			"headers": [
				{"name": "Subject", "value": "テスト市況レポート"},
				{"name": "Date", "value": "Sat, 12 Dec 2026 08:00:00 +0900"},
			],
			"mimeType": "text/plain",
			"body": {"data": encoded_body},
		},
	}

	json_paths = run_step1_extract_gmail(mock_gmail, sample_params, dirs["step1_input"], dirs["step1_output"])
	assert len(json_paths) == 1
	saved_data = json.loads(Path(json_paths[0]).read_text(encoding="utf-8"))
	assert saved_data["subject"] == "テスト市況レポート"
	assert "米国金利" in saved_data["body"]

	# 2. Step 2 モック
	mock_genai = MagicMock()
	mock_response = MagicMock()
	mock_response.text = "# 2026-12-12_市況分析結果\n\n## サマリー\nテスト本文"
	mock_genai.models.generate_content.return_value = mock_response

	mock_drive = MagicMock()
	manifest = run_step2_gemini_analysis(
		mock_genai, mock_drive, sample_params, json_paths, dirs["step2_input"], dirs["step2_output"]
	)
	assert len(manifest) == 1
	assert manifest[0]["title"] == "2026-12-12_市況分析結果"

	# 3. Step 3 モック
	mock_drive.files().create().execute.return_value = {
		"id": "doc_999",
		"name": "2026-12-12_市況分析結果",
		"webViewLink": "https://docs.google.com/document/d/doc_999/edit",
	}
	results = run_step3_save_google_docs(
		mock_drive, sample_params, manifest, dirs["step3_input"], dirs["step3_output"], dry_run=False
	)
	assert results[0]["status"] == "success"
	assert results[0]["file_id"] == "doc_999"

	# 4. ラベル更新確認
	update_mail_label(mock_gmail, "msg_001", "note/要約対象", "note/要約済", dry_run=False)
	mock_gmail.users().messages().modify.assert_called_once_with(
		userId="me",
		id="msg_001",
		body={"addLabelIds": ["Label_2"], "removeLabelIds": ["Label_1"]},
	)


def test_cleanup_old_work_dirs(tmp_path: Path) -> None:
	work_dir = tmp_path / "WORK"
	old_dir = work_dir / "20260101_000000"
	recent_dir = work_dir / "20991231_000000"
	old_dir.mkdir(parents=True)
	recent_dir.mkdir(parents=True)

	cleanup_old_work_dirs(work_dir, retention_days=30)
	assert not old_dir.exists()
	assert recent_dir.exists()


def test_fail_fast_returns_exit_code_1(tmp_path: Path, sample_params: dict) -> None:
	cfg_path = tmp_path / "job_params.yaml"
	import yaml
	cfg_path.write_text(yaml.safe_dump(sample_params), encoding="utf-8")

	with patch("stock_analysis_note.initialize_clients", side_effect=RuntimeError("Auth failure")), \
		 patch("sys.argv", ["stock_analysis_note.py", "--config", str(cfg_path)]):
		exit_code = main()
		assert exit_code == 1
