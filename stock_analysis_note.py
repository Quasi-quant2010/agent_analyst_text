import argparse
import logging
import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import yaml

# agent_analyst_text/ 直下から直接実行された場合でも src.* を確実にインポートできるようにする
PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
	sys.path.insert(0, str(PROJECT_ROOT))

from src.auth import initialize_clients
from src.step1_gmail import run_step1_extract_gmail, update_mail_label
from src.step2_gemini import run_step2_gemini_analysis
from src.step3_drive import run_step3_save_google_docs

JST = timezone(timedelta(hours=9))


def resolve_project_path(path_str: str) -> Path:
	"""相対パスが指定された場合は agent_analyst_text/（PROJECT_ROOT）基準で解決する。"""
	path = Path(path_str)
	return path if path.is_absolute() else PROJECT_ROOT / path


def setup_logging(log_dir: Path) -> None:
	log_dir.mkdir(parents=True, exist_ok=True)
	log_file = log_dir / f"agent_{datetime.now(JST).strftime('%Y%m%d')}.log"

	logging.basicConfig(
		level=logging.INFO,
		format="%(asctime)s [%(levelname)s] %(name)s - %(message)s",
		handlers=[
			logging.StreamHandler(sys.stdout),
			logging.FileHandler(log_file, encoding="utf-8"),
		],
	)


def load_job_params(config_path: Path) -> dict[str, Any]:
	if not config_path.exists():
		raise FileNotFoundError(f"設定ファイルが見つかりません: {config_path}")
	with config_path.open("r", encoding="utf-8") as f:
		params = yaml.safe_load(f)

	# paths 配下の相対パスを PROJECT_ROOT 基準の絶対パスへ正規化（step2_gemini.py 等との互換維持）
	paths_cfg = params.setdefault("paths", {})
	if "prompt_path" in paths_cfg:
		paths_cfg["prompt_path"] = str(resolve_project_path(paths_cfg["prompt_path"]))
	if "work_base_dir" in paths_cfg:
		paths_cfg["work_base_dir"] = str(resolve_project_path(paths_cfg["work_base_dir"]))
	if "log_dir" in paths_cfg:
		paths_cfg["log_dir"] = str(resolve_project_path(paths_cfg["log_dir"]))

	return params


def cleanup_old_work_dirs(work_base_dir: Path, retention_days: int) -> None:
	"""WORK/ 配下の実行ディレクトリを走査し、作成日から1ヶ月（retention_days）経過したものを削除する。"""
	if not work_base_dir.exists():
		return

	now = datetime.now(JST)
	threshold = timedelta(days=retention_days)

	for entry in work_base_dir.iterdir():
		if not entry.is_dir():
			continue

		dir_dt: datetime | None = None
		try:
			dir_dt = datetime.strptime(entry.name, "%Y%m%d_%H%M%S").replace(tzinfo=JST)
		except ValueError:
			stat_mtime = entry.stat().st_mtime
			dir_dt = datetime.fromtimestamp(stat_mtime, tz=JST)

		if now - dir_dt >= threshold:
			shutil.rmtree(entry)
			logging.info("WORKクリーンアップ: 期限経過ディレクトリを削除しました -> %s", entry)


def prepare_run_directories(work_base_dir: Path) -> dict[str, Path]:
	"""実行単位のタイムスタンプディレクトリ配下に step1〜step3 の input/output を作成する。"""
	run_id = datetime.now(JST).strftime("%Y%m%d_%H%M%S")
	run_root = work_base_dir / run_id

	dirs = {
		"run_root": run_root,
		"step1_input": run_root / "step1" / "input",
		"step1_output": run_root / "step1" / "output",
		"step2_input": run_root / "step2" / "input",
		"step2_output": run_root / "step2" / "output",
		"step3_input": run_root / "step3" / "input",
		"step3_output": run_root / "step3" / "output",
	}
	for path in dirs.values():
		path.mkdir(parents=True, exist_ok=True)
	return dirs


def parse_args() -> argparse.Namespace:
	parser = argparse.ArgumentParser(description="証券分析バッチエージェント (stock_analysis_note)")
	parser.add_argument(
		"--config",
		default="config/job_params.yaml",
		help="ジョブパラメータYAMLファイルのパス（デフォルト: config/job_params.yaml）",
	)
	parser.add_argument(
		"--dry-run",
		action="store_true",
		help="Google Docsの作成とGmailラベル変更を行わず挙動を確認する",
	)
	return parser.parse_args()


def main() -> int:
	args = parse_args()
	try:
		config_path = resolve_project_path(args.config)
		job_params = load_job_params(config_path)
		paths_cfg = job_params["paths"]
		ops_cfg = job_params.get("operations", {})

		work_base_dir = resolve_project_path(paths_cfg.get("work_base_dir", "WORK"))
		log_dir = resolve_project_path(paths_cfg.get("log_dir", "logs"))
		retention_days = int(ops_cfg.get("work_retention_days", 30))

		setup_logging(log_dir)
		logging.info("=== 証券分析バッチエージェント開始 (dry_run=%s) ===", args.dry_run)

		# 1ヶ月経過した古いWORKディレクトリを削除（アーカイブなし）
		cleanup_old_work_dirs(work_base_dir, retention_days)

		# 今回の実行ディレクトリ作成
		dirs = prepare_run_directories(work_base_dir)

		# GCP / Google Workspace / Gemini クライアント認証
		clients = initialize_clients(job_params)

		# Step 1: Gmail抽出
		json_paths = run_step1_extract_gmail(
			gmail_service=clients.gmail,
			job_params=job_params,
			step1_input_dir=dirs["step1_input"],
			step1_output_dir=dirs["step1_output"],
		)
		if not json_paths:
			logging.info("処理対象メールが0件のため正常終了します。")
			return 0

		# Step 2: Gemini API 分析（ファイル名配列をループし都度read）
		manifest_records = run_step2_gemini_analysis(
			genai_client=clients.genai_client,
			drive_service=clients.drive,
			job_params=job_params,
			json_file_paths=json_paths,
			step2_input_dir=dirs["step2_input"],
			step2_output_dir=dirs["step2_output"],
		)

		# Step 3: Google Docs 保存
		upload_results = run_step3_save_google_docs(
			drive_service=clients.drive,
			job_params=job_params,
			manifest_records=manifest_records,
			step3_input_dir=dirs["step3_input"],
			step3_output_dir=dirs["step3_output"],
			dry_run=args.dry_run,
		)

		# 後処理: Google Docs 保存成功分のみラベル付け替え
		prepare_label = job_params["gmail"]["prepare_label"]
		done_label = job_params["gmail"]["done_label"]

		for res in upload_results:
			if res["status"] in ("success", "dry_run"):
				update_mail_label(
					gmail_service=clients.gmail,
					message_id=res["message_id"],
					prepare_label=prepare_label,
					done_label=done_label,
					dry_run=args.dry_run,
				)

		logging.info("=== 証券分析バッチエージェント正常完了 ===")
		return 0

	except Exception as exc:
		# フェイルファスト: リトライせずエラーログを出して異常終了
		logging.exception("処理中にエラーが発生したため即時停止します: %s", exc)
		return 1


if __name__ == "__main__":
	sys.exit(main())
