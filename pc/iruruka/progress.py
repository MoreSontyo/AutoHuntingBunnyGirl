"""ターミナルの表示: 細かいログは logs/bot.log だけに書き、ターミナルには進み具合（統計）だけを出す。

画面を消して同じ場所に書き直すので、流れていかない。表示する内容:
    状態（動作中・一時停止中と、いまの地点）、今回と累計の周回・発見・戦闘、目標の証の所持数とペース、
    証ごとの数、学者で見送った回数、最近の出来事（証の入手や警告）
WARNING 以上のログは「最近の出来事」に 1 行で出す（詳しくは bot.log）。
"""
import logging
import os
import sys
import time
from collections import deque


def _enable_ansi():
    """Windows のコンソールで画面消去・色（ANSI エスケープ）を使えるようにする。"""
    if os.name == "nt":
        try:
            import ctypes
            k = ctypes.windll.kernel32
            h = k.GetStdHandle(-11)
            mode = ctypes.c_uint32()
            if k.GetConsoleMode(h, ctypes.byref(mode)):
                k.SetConsoleMode(h, mode.value | 0x0004)
        except Exception:
            pass


class Dashboard(logging.Handler):
    def __init__(self, log_path="logs/bot.log", events=8):
        super().__init__(level=logging.WARNING)
        self.log_path = log_path
        self.recent = deque(maxlen=events)
        self.state = "開始"
        self.bot = None
        self.out = sys.stdout
        self.tty = self.out.isatty()
        self._last = 0.0
        _enable_ansi()

    # WARNING 以上のログ → 最近の出来事
    def emit(self, record):
        try:
            msg = record.getMessage().splitlines()[0]
            self.event(("警告: " if record.levelno < logging.ERROR else "エラー: ") + msg[:110])
        except Exception:
            pass

    def event(self, text, color=None):
        self.recent.append((time.strftime("%H:%M:%S"), text, color))
        if not self.tty:
            print(f"{time.strftime('%H:%M:%S')} {text}", file=self.out, flush=True)
        self.render(force=True)

    def set_state(self, state):
        self.state = state
        self.render()

    def render(self, force=False):
        if not self.tty or self.bot is None:
            return
        now = time.monotonic()
        if not force and now - self._last < 0.5:
            return
        self._last = now
        try:
            text = "\n".join(self.lines())
        except Exception as e:  # 表示のせいでボットが止まらないように
            text = f"（表示エラー: {e}）"
        self.out.write("\033[H\033[2J" + text + "\n")
        self.out.flush()

    def lines(self):
        b = self.bot
        s = b.stats
        t = b.totals()
        L = [f"イルルカSP バニーガール周回ボット   {time.strftime('%m/%d %H:%M:%S')}   状態: {self.state}",
             "",
             f"今回  {t['session_hours']:.2f} 時間   周回 {s['loops']}   ルーラ {s['rula']}",
             f"      バニー発見 {s['found']}（バニー以外の人で見送り {s['other_npc']}）  会話 {s['talks']}  戦闘 {s['battles']}"
             f"  近づけなかった {s['approach_fail']}（やり直し {s['retries']}）  復帰 {s['recoveries']}",
             f"累計  {t['hours']:.1f} 時間   周回 {t['loops']}   発見 {t['found']}   戦闘 {t['battles']}"]
        # 地点ごとに、そこにいた人（今回の回数。かっこ内は累計）
        seen = getattr(b, "seen", {})
        if seen or t.get("seen"):
            L += ["", "いた人（今回／かっこ内は累計）"]
            for spot in list(dict.fromkeys(list(seen) + list(t.get("seen", {})))):
                now, tot = seen.get(spot, {}), t.get("seen", {}).get(spot, {})
                L.append(f"  {spot}: " + "  ".join(f"{k} {now.get(k, 0)}({tot.get(k, 0)})"
                                                    for k in ("バニー", "学者", "男戦士", "女戦士", "誰もいない")
                                                    if k in now or k in tot))
        it = b.items
        if it:
            left = max(0, it.goal - it.owned)
            L += ["",
                  f"目標  {it.target}: 所持 {it.owned}/{it.goal}（残り {left}）   今回 +{it.target_gained} / 累計 +{t['target_gained']}"]
            g = t["target_gained"]
            if g and t["hours"] > 0:
                rate = g / t["hours"]
                eta = left / rate
                L.append(f"      {rate:.2f} 個/時（戦闘 {t['battles'] / g:.1f} 回に 1 個） → あと約 {eta:.0f} 時間（{eta / 24:.1f} 日）")
            L.append("")
            L.append("証（ボットで入手）")
            items = sorted(it.counts.items(), key=lambda kv: -kv[1])
            for i in range(0, len(items), 4):
                L.append("  " + "   ".join(f"{k.replace('の証', '')} {v}"
                                            + (f"(+{it.session[k]})" if it.session.get(k) else "") for k, v in items[i:i + 4]))
            if it.others:
                L.append("  証以外（学者に話しかけた）: " + "  ".join(f"{k} {v}" for k, v in it.others.items()))
        L += ["", "最近の出来事"]
        if self.recent:
            for ts, text, color in self.recent:
                L.append(f"  {ts} " + (f"{color}{text}\033[0m" if color else text))
        else:
            L.append("  （まだありません）")
        L += ["", f"詳しいログ: {self.log_path}    p = 一時停止／再開、 q = 終了"]
        return L
