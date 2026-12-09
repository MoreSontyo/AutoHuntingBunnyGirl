"""ボット起動。

  python run.py --config config.json --show            # 本番（画面表示つき）
  python run.py --config config.json --dry-run --show  # タップせず判定だけ確認
"""
import argparse
import logging
import os

from iruruka.bot import Bot
from iruruka.config import load_config, resolve


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="config.json")
    ap.add_argument("--dry-run", action="store_true", help="Pi に送らず、操作をログ表示だけ")
    ap.add_argument("--show", action="store_true", help="判定結果をウィンドウ表示（q で停止）")
    a = ap.parse_args()
    cfg = load_config(a.config)
    log_dir = resolve(cfg, cfg.get("log_dir", "logs"))
    os.makedirs(log_dir, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.StreamHandler(), logging.FileHandler(os.path.join(log_dir, "bot.log"), encoding="utf-8")],
    )
    Bot(cfg, dry_run=a.dry_run, show=a.show).run()


if __name__ == "__main__":
    main()
