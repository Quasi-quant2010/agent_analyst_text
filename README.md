# 証券分析バッチエージェント

Raspberry Pi 上で `cron` により定期実行し、Gmail の対象メール（`note/要約対象`）を Gemini API で分析し、Google ドキュメントとして Google Drive に保存するバッチエージェントです。

## セットアップ手順

```bash
cd ~/securities-analysis-agent
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt
```

# agent_analyst_text
## test
- gmailのあるラベルAをラベルBに変更する
  - ラベルA＝note/要約対象
  - ラベルB＝note/要約済
- 「note/要約対象」「note/要約済」はサブラベルで、ラベル（親ラベル）はnoteという状況
- `python replace_label.py --dry-run`
