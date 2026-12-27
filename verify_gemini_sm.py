#!/usr/bin/env python3
"""
Secret Manager から Gemini API キーをオンメモリ取得し、
Gemini Developer API 経由で疎通確認するスクリプト。
（※API キー本体は標準出力・ログに一切出力しない）
"""
import argparse
import os
import sys
from pathlib import Path

import yaml
from google import genai
from google.cloud import secretmanager
from google.genai import types

PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
	sys.path.insert(0, str(PROJECT_ROOT))

from src.auth import _access_secret_text, _resolve_setting, load_wif_credentials


def parse_args() -> argparse.Namespace:
	parser = argparse.ArgumentParser(
		description="Secret Manager 経由の Gemini Developer API 疎通確認"
	)
	parser.add_argument(
		"--config",
		default="config/job_params.yaml",
		help="ジョブパラメータYAMLファイルのパス",
	)
	parser.add_argument(
		"--with-config",
		action="store_true",
		help="job_params.yaml の thinking_level / temperature も適用してテストする",
	)
	return parser.parse_args()


def main() -> int:
	args = parse_args()

	# ローカル環境変数に平文キーが残っていないか警告チェック（値は出力しない）
	for env_key in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
		if os.environ.get(env_key):
			print(f"[WARN] 環境変数 {env_key} が設定されています（本スクリプトでは未使用）。")

	config_path = Path(args.config)
	if not config_path.is_absolute():
		config_path = PROJECT_ROOT / config_path
	if not config_path.exists():
		print(f"[ERROR] 設定ファイルが見つかりません: {config_path}", file=sys.stderr)
		return 1

	with config_path.open("r", encoding="utf-8") as f:
		job_params = yaml.safe_load(f)

	gcp_cfg = job_params["gcp"]
	gemini_cfg = job_params["gemini"]
	model_name = gemini_cfg["model_name"]

	raw_key: str | None = None
	api_key: str | None = None
	try:
		wif_path = _resolve_setting(gcp_cfg.get("wif_config_path"), "WIF_CONFIG_PATH", required=True)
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

		print(f"[1/4] WIF 認証読み込み中: {wif_path}")
		wif_creds, project_id = load_wif_credentials(wif_path, default_project_id)
		print(f"      OK (project_id={project_id})")

		print(f"[2/4] Secret Manager 取得中: {gemini_secret_name}")
		sm_client = secretmanager.SecretManagerServiceClient(credentials=wif_creds)
		raw_key = _access_secret_text(sm_client, project_id, gemini_secret_name)
		if raw_key != raw_key.strip():
			print("[WARN] シークレット末尾または先頭に空白・改行が含まれています（trim して続行）。")
		api_key = raw_key.strip()
		if not api_key:
			raise ValueError("取得した Gemini API キーが空です。")
		print(f"      OK (長さ: {len(api_key)} 文字)")

		print("[3/4] Gemini Developer API クライアント初期化中...")
		client = genai.Client(api_key=api_key)
	finally:
		if raw_key is not None:
			del raw_key
		if api_key is not None:
			del api_key

	gen_config: types.GenerateContentConfig | None = None
	if args.with_config:
		gen_config = types.GenerateContentConfig(
			temperature=float(gemini_cfg.get("temperature", 1.0)),
			thinking_config=types.ThinkingConfig(
				thinking_level=gemini_cfg.get("thinking_level", "HIGH"),
				include_thoughts=bool(gemini_cfg.get("include_thoughts", False)),
			),
		)

	print(f"[4/4] generate_content 実行中 (model={model_name}, with_config={args.with_config})...")
	response = client.models.generate_content(
		model=model_name,
		contents="疎通確認です。「OK」とだけ返答してください。",
		config=gen_config,
	)

	text = (response.text or "").strip()
	print(f"      応答: {text}")

	usage = getattr(response, "usage_metadata", None)
	if usage is not None:
		in_tok = getattr(usage, "prompt_token_count", None)
		out_tok = getattr(usage, "candidates_token_count", None)
		print(f"      トークン数: input={in_tok}, output={out_tok}")

	print("=== 疎通確認 完了 ===")
	return 0


if __name__ == "__main__":
	try:
		sys.exit(main())
	except Exception as exc:
		print(f"[ERROR] 疎通確認失敗: {type(exc).__name__}: {exc}", file=sys.stderr)
		sys.exit(1)
