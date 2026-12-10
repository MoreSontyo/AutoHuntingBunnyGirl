"""ボット起動。

  python run.py --config config.json --show            # 本番（画面表示つき）
  python run.py --config config.json --dry-run --show  # タップせず判定だけ確認
  python run.py --start 1 --show                       # route の 2 番目（死者の城）へ向かうところから始める
既定は画面から現在地を判定して、続きから始める。
実行中は p = 一時停止／再開、q = 終了（コンソールか --show のウィンドウで）。
ターミナルには進み具合（周回・発見・戦闘・証の数など）だけを表示し、細かいログは logs/bot.log に書く。
--verbose を付けると、以前のようにログもターミナルに流す。
"""
import argparse
import logging
import os

from iruruka.bot import Bot
from iruruka.config import load_config, resolve
from iruruka.progress import Dashboard


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="config.json")
    ap.add_argument("--dry-run", action="store_true", help="Pi に送らず、操作をログ表示だけ")
    ap.add_argument("--show", action="store_true", help="判定結果をウィンドウ表示（q で停止）")
    ap.add_argument("--start", type=int, default=None, help="最初に向かう route の番号（0 始まり）。省略時は現在地から自動判定")
    ap.add_argument("--max-steps", type=int, default=0, help="この回数ルーラしたら終了（動作確認用。0 = 無制限）")
    ap.add_argument("--shots", action="store_true", help="到着・向き変更のたびに画面を logs/views に保存（動作確認用）")
    ap.add_argument("--verbose", action="store_true", help="進み具合の表示の代わりに、ログをターミナルに流す")
    a = ap.parse_args()
    cfg = load_config(a.config)
    log_dir = resolve(cfg, cfg.get("log_dir", "logs"))
    os.makedirs(log_dir, exist_ok=True)
    # bot.log には読み取ったメッセージなどの DEBUG まで全部残す。
    # ターミナルは進み具合の表示（Dashboard。WARNING 以上は「最近の出来事」に 1 行で出る）。--verbose なら INFO 以上のログを流す
    log_path = os.path.join(log_dir, "bot.log")
    dash = None
    if a.verbose:
        console = logging.StreamHandler()
        console.setLevel(logging.INFO)
    else:
        console = dash = Dashboard(os.path.relpath(log_path))
    logging.basicConfig(
        level=logging.DEBUG,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[console, logging.FileHandler(log_path, encoding="utf-8")],
    )
    Bot(cfg, dry_run=a.dry_run, show=a.show, start=a.start,
        max_steps=a.max_steps, shots=a.shots, dash=dash).run()
    if dash:
        print(f"終了しました（{dash.state}）。詳しいログ: {log_path}")


if __name__ == "__main__":
    main()
