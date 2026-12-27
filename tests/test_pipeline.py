import base64
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import yaml

from stock_analysis_note import cleanup_old_work_dirs, main, prepare_run_directories
from src.auth import (
	build_gemini_developer_client,
	build_workspace_oauth_credentials,
	initialize_clients,
)
from src.step1_gmail import run_step1_extract_gmail, update_mail_label
from src.step2_gemini import run_step2_gemini_analysis
from src.step3_drive import run_step3_save_google_docs


@pytest.fixture
def sample_params(tmp_path: Path) -> dict:
	prompt_file = tmp_path / "analysis_prompt.md"
	prompt_file.write_text("分析システムプロンプト", encoding="utf-8")
	return {
		"gcp": {
			"project_id": "$GCP_PROJECT_ID",
			"wif_config_path": "$HOME/.config/gcp-wif/wif-cred-config.json",
			"oauth_secret_name": "workspace-oauth-token",
		},
		"gmail": {
			"prepare_label": "note/要約対象",
			"done_label": "note/要約済",
		},
		"gemini": {
			"api_key_secret_name": "gemini-api-key",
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


def test_initialize_clients_expands_env_vars(
	tmp_path: Path,
	sample_params: dict,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	monkeypatch.setenv("HOME", str(tmp_path))
	monkeypatch.setenv("GCP_PROJECT_ID", "mock-gcp-project-123")
	monkeypatch.delenv("WIF_CONFIG_PATH", raising=False)
	monkeypatch.delenv("OAUTH_SECRET_NAME", raising=False)
	monkeypatch.delenv("GEMINI_API_KEY_SECRET_NAME", raising=False)

	mock_wif_creds = MagicMock()
	mock_sm_client = MagicMock()
	mock_oauth_creds = MagicMock()
	mock_genai_client = MagicMock()
	expected_wif_path = str(tmp_path / ".config" / "gcp-wif" / "wif-cred-config.json")

	with patch("src.auth.google.auth.load_credentials_from_file", return_value=(mock_wif_creds, None)) as mock_load, \
		 patch("src.auth.secretmanager.SecretManagerServiceClient", return_value=mock_sm_client) as mock_sm_cls, \
		 patch("src.auth.build_workspace_oauth_credentials", return_value=mock_oauth_creds) as mock_oauth, \
		 patch("src.auth.build_gemini_developer_client", return_value=mock_genai_client) as mock_gemini, \
		 patch("src.auth.build") as mock_build:
		clients = initialize_clients(sample_params)

		mock_load.assert_called_once_with(expected_wif_path)
		mock_sm_cls.assert_called_once_with(credentials=mock_wif_creds)
		mock_oauth.assert_called_once_with(
			mock_wif_creds,
			"mock-gcp-project-123",
			"workspace-oauth-token",
			sm_client=mock_sm_client,
		)
		mock_gemini.assert_called_once_with(
			mock_sm_client,
			"mock-gcp-project-123",
			"gemini-api-key",
		)
		assert mock_build.call_count == 3
		assert clients.genai_client is mock_genai_client


def test_initialize_clients_raises_on_missing_project_id(
	tmp_path: Path,
	sample_params: dict,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	monkeypatch.setenv("HOME", str(tmp_path))
	monkeypatch.delenv("GCP_PROJECT_ID", raising=False)
	monkeypatch.delenv("WIF_CONFIG_PATH", raising=False)
	monkeypatch.delenv("OAUTH_SECRET_NAME", raising=False)
	monkeypatch.delenv("GEMINI_API_KEY_SECRET_NAME", raising=False)

	with patch("src.auth.google.auth.load_credentials_from_file", return_value=(MagicMock(), None)):
		with pytest.raises(ValueError, match="GCP_PROJECT_ID"):
			initialize_clients(sample_params)


def test_initialize_clients_raises_on_unexpanded_wif_path(
	sample_params: dict,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	sample_params["gcp"]["wif_config_path"] = "$UNSET_WIF_DIR/wif-cred-config.json"
	monkeypatch.delenv("WIF_CONFIG_PATH", raising=False)
	monkeypatch.delenv("UNSET_WIF_DIR", raising=False)

	with pytest.raises(ValueError, match="WIF_CONFIG_PATH"):
		initialize_clients(sample_params)


def test_initialize_clients_raises_on_missing_gemini_secret_name(
	tmp_path: Path,
	sample_params: dict,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	sample_params["gemini"]["api_key_secret_name"] = ""
	monkeypatch.setenv("HOME", str(tmp_path))
	monkeypatch.setenv("GCP_PROJECT_ID", "mock-gcp-project-123")
	monkeypatch.delenv("WIF_CONFIG_PATH", raising=False)
	monkeypatch.delenv("OAUTH_SECRET_NAME", raising=False)
	monkeypatch.delenv("GEMINI_API_KEY_SECRET_NAME", raising=False)

	with pytest.raises(ValueError, match="GEMINI_API_KEY_SECRET_NAME"):
		initialize_clients(sample_params)


def test_build_workspace_oauth_credentials_clears_secret_dict() -> None:
	captured_secret = {
		"token": "mock_token",
		"refresh_token": "mock_refresh",
		"client_id": "mock_client_id",
		"client_secret": "mock_client_secret",
	}
	mock_sm_instance = MagicMock()
	mock_sm_instance.access_secret_version.return_value.payload.data = b"{}"

	with patch("src.auth.secretmanager.SecretManagerServiceClient", return_value=mock_sm_instance), \
		 patch("src.auth.json.loads", return_value=captured_secret), \
		 patch("src.auth.OAuthCredentials") as mock_oauth_cls, \
		 patch("src.auth.Request"):
		build_workspace_oauth_credentials(MagicMock(), "mock-gcp-project-123", "workspace-oauth-token")

		mock_sm_instance.access_secret_version.assert_called_once_with(
			request={"name": "projects/mock-gcp-project-123/secrets/workspace-oauth-token/versions/latest"}
		)
		mock_oauth_cls.return_value.refresh.assert_called_once()
		assert captured_secret == {}


def test_build_gemini_developer_client_reads_secret_and_strips() -> None:
	mock_sm_instance = MagicMock()
	mock_sm_instance.access_secret_version.return_value.payload.data = b"mock-api-key-value\n"

	with patch("src.auth.genai.Client") as mock_genai_cls:
		client = build_gemini_developer_client(
			mock_sm_instance,
			"mock-gcp-project-123",
			"gemini-api-key",
		)

		mock_sm_instance.access_secret_version.assert_called_once_with(
			request={"name": "projects/mock-gcp-project-123/secrets/gemini-api-key/versions/latest"}
		)
		mock_genai_cls.assert_called_once_with(api_key="mock-api-key-value")
		assert client is mock_genai_cls.return_value


def test_build_gemini_developer_client_raises_on_empty_secret() -> None:
	mock_sm_instance = MagicMock()
	mock_sm_instance.access_secret_version.return_value.payload.data = b"   \n"

	with pytest.raises(ValueError, match="gemini-api-key"):
		build_gemini_developer_client(
			mock_sm_instance,
			"mock-gcp-project-123",
			"gemini-api-key",
		)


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
		"internalDate": "1765500000000",  # モック受信日時 (Unix ms)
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
	cfg_path.write_text(yaml.safe_dump(sample_params), encoding="utf-8")

	with patch("stock_analysis_note.initialize_clients", side_effect=RuntimeError("Auth failure")), \
		 patch("sys.argv", ["stock_analysis_note.py", "--config", str(cfg_path)]):
		exit_code = main()
		assert exit_code == 1
