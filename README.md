# 証券分析バッチエージェント

Raspberry Pi 上で `cron` により定期実行し、Gmail の対象メール（`note/要約対象`）を Gemini API で分析し、Google ドキュメントとして Google Drive に保存するバッチエージェントです。

## gemini
- `https://gemini.google.com/app/95faed8af2171c67#3d9e641c62ae2c40`

## セットアップ手順

```bash
cd ~/securities-analysis-agent
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt
```

## 単体テスト（外部APIモック）
.venv/bin/pytest -v

## ドライラン（Google Docs作成・Gmailラベル変更を行わずに動作確認）
.venv/bin/python stock_analysis_note.py --dry-run

# 本番実行
.venv/bin/python stock_analysis_note.py

# agent_analyst_text
## test
- gmailのあるラベルAをラベルBに変更する
  - ラベルA＝note/要約対象
  - ラベルB＝note/要約済
- 「note/要約対象」「note/要約済」はサブラベルで、ラベル（親ラベル）はnoteという状況
- `python replace_label.py --dry-run`

# cron

```bash
# cron 定期実行設定例（毎日 07:00 実行）
0 7 * * * /home/tanakai/agent_analyst_text/.venv/bin/python /home/tanakai/agent_analyst_text/stock_analysis_note.py >> /home/tanakai/agent_analyst_text/logs/cron.log 2>&1
```
