"""イルルカSP バニーガール周回ボット本体（巡回ルート方式）。

ルート（config の "route"。既定はさいごのカギの世界から始める）:
    ルーラ → てんくうのカギの世界
    ルーラ → 死者の城   → 左を向く → バニーガール判定
    ルーラ → 風の塔     → 木の下のバニーガール判定
    ルーラ → さいごのカギの世界 → 先頭に戻る
バニーガールを見つけたら:
    スティックで近づく → 話しかけアイコンが出たらスティック中央をタップ
    → 会話（はい）→ 戦う → 結果 → 会話を送る → フィールドに戻ったら home の地点（さいごのカギ）へ
    （他国マスターと戦うと、その世界にいるほかの他国マスターも消える。だから死者の城で戦ったら風の塔には寄らない）

画面は「アンカー（固定UIの部分画像）」で判定する:
    battle_command > yesno > message > rula_list > field の優先順。
    field だけが見えている状態を「フィールド（操作できる）」とみなす。
想定外の画面が続いたら復帰操作をして、それでも戻らなければ安全のため停止する。

操作（コンソールか --show のウィンドウで）:  p = 一時停止／再開、 q = 終了
    ファイルでも可: pc/PAUSE があるあいだ一時停止、pc/STOP を作ると終了
開始・再開時は、画面の地名ラベルと景色から現在地を判定して、次の行き先を決める。
"""
import json
import logging
import math
import os
import time
import traceback
from collections import deque

import cv2
import numpy as np

try:
    import msvcrt  # Windows のコンソールでキー入力を拾う
except ImportError:  # pragma: no cover
    msvcrt = None

from .capture import Capture
from .config import resolve
from .hid_client import HidClient
from .items import ItemWatcher
from .vision import Anchor, Confirmer, SpriteDetector, Tracker, bunny_color_ratio, crop, draw_detections, red_ratio

log = logging.getLogger("bot")

# 判定の優先順（上ほど優先）
SCREEN_ORDER = ("battle_command", "yesno", "message", "rula_list", "field")


class StepTimeout(Exception):
    pass


class StopRequested(Exception):
    pass


class PauseRequested(Exception):
    pass


def keep_pc_awake(on=True):
    """動いているあいだ Windows がスリープしないようにする（画面は消えてもよい）。"""
    try:
        import ctypes
        ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
        ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if on else 0))
    except Exception:
        pass


class Bot:
    def __init__(self, cfg, dry_run=False, show=False, start=None, max_steps=0, shots=False, dash=None):
        self.cfg = cfg
        self.max_steps = max_steps
        self.shots = shots
        self.show = show
        self.dry = dry_run
        R = lambda p: resolve(cfg, p)
        self.ui = cfg["ui"]
        self.cap = Capture(cfg["capture"])
        self.hid = HidClient(cfg["hid"], dry_run=dry_run)
        self.anchors = {k: Anchor(k, v, R) for k, v in cfg["anchors"].items() if not k.startswith("_")}
        self.views = {k: Anchor(k, v, R) for k, v in cfg.get("views", {}).items() if not k.startswith("_")}
        self.areas = {k: Anchor(k, v, R) for k, v in cfg.get("areas", {}).items() if not k.startswith("_")}
        self.searches = {k: SpriteDetector(v, R) for k, v in cfg["searches"].items() if not k.startswith("_")}
        # バニーがいないときに、そこに立っている別の人（学者・男戦士・女戦士）を見分けて数える（話しかけはしない）
        self.others = {}
        for k, v in cfg["searches"].items():
            if k.startswith("_") or not isinstance(v, dict):
                continue
            thr = v.get("others_threshold", 0.7)
            self.others[k] = [(o["name"], o.get("id", o["name"]), SpriteDetector(
                {"region": v.get("region"), "scale": v.get("scale", 0.5),
                 "templates": [{"path": o["path"], "threshold": o.get("threshold", thr)}]}, R))
                for o in v.get("others", []) if isinstance(o, dict)]
        ic = cfg.get("items", {})
        self.items = ItemWatcher(ic, R) if ic.get("enabled", True) else None
        self.route = [s for s in cfg["route"] if isinstance(s, dict) and "rula" in s]
        self.home_index = next((i for i, s in enumerate(self.route) if s.get("home")), len(self.route) - 1)
        self.start = start  # None = 現在地を自動判定
        self.pos = (start or 0) % len(self.route)
        self.log_dir = R(cfg.get("log_dir", "logs"))
        for sub in ("detections", "near_miss", "errors", "views", "other_npc", "misses"):
            os.makedirs(os.path.join(self.log_dir, sub), exist_ok=True)
        self.stop_file = R(cfg.get("stop_file", "STOP"))
        self.pause_file = R(cfg.get("pause_file", "PAUSE"))
        self.paused = False  # p キーで切り替え
        self.seq = None
        self.last_near_save = {}  # 探索地点ごと（続けて別の地点を探しても、それぞれ残す）
        self.stats = dict(loops=0, rula=0, found=0, other_npc=0, talks=0, battles=0, approach_fail=0, recoveries=0,
                          retries=0, start=time.time(), paused=0.0)
        # 近づけなかった地点へルーラし直してやり直した回数（地点を進めたら 0 に戻す）と、次も同じ地点へ行くかどうか
        self.spot_retry = 0
        self.retry_spot = False
        # 地点ごとに、探したときそこに誰がいたか: {"死者の城": {"バニー": 3, "学者": 5, "誰もいない": 10, ...}}
        self.seen = {}
        # 目標達成までの計測用に、これまでの実行の合計を logs/progress.json に残す（止めても続きから足す）
        self.progress_path = os.path.join(self.log_dir, "progress.json")
        self.progress_base = {}
        if os.path.exists(self.progress_path):
            with open(self.progress_path, encoding="utf-8") as f:
                self.progress_base = json.load(f)
        # ターミナルの表示（run.py から渡す。検証用スクリプトなどでは None）
        self.dash = dash
        if dash:
            dash.bot = self
            if self.items:
                self.items.on_event = dash.event

    def _state(self, text):
        if self.dash:
            self.dash.set_state(text)

    def _event(self, text, color=None):
        if self.dash:
            self.dash.event(text, color)

    # ---------------- 基本 ----------------
    def frame(self):
        self.seq, f = self.cap.read(after_seq=self.seq)
        self.poll_controls()
        if self.paused or os.path.exists(self.pause_file):
            raise PauseRequested()
        return f

    def poll_controls(self, key=None):
        """STOP ファイル、コンソールのキー（p/q）を確認する。key は cv2 ウィンドウで押されたキー。"""
        if os.path.exists(self.stop_file):
            raise StopRequested("STOP ファイルを検出")
        keys = [key] if key else []
        while msvcrt and msvcrt.kbhit():
            keys.append(msvcrt.getwch().lower())
        for k in keys:
            if k == "q":
                raise StopRequested("q キー")
            if k == "p":
                self.paused = not self.paused
                log.info("p キー: %s", "一時停止します" if self.paused else "再開します")

    def screen(self, frame):
        """いま見えている画面の種類。どのアンカーも無ければ None（演出中・暗転・結果画面など）。"""
        for k in SCREEN_ORDER:
            a = self.anchors.get(k)
            if a and a.check(frame):
                return k
        return None

    def wait_screen(self, names, timeout, poll=0.03, text=""):
        names = {names} if isinstance(names, str) else set(names)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            f = self.frame()
            s = self.screen(f)
            self._show(f, text=f"{text} [{s}]")
            if s in names:
                return s, f
            time.sleep(poll)
        return None, None

    def wait_not_screen(self, names, timeout, poll=0.03, text=""):
        names = {names} if isinstance(names, str) else set(names)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            f = self.frame()
            s = self.screen(f)
            self._show(f, text=f"{text} [{s}]")
            if s not in names:
                return True
            time.sleep(poll)
        return False

    def wait_field_stable(self, timeout, stable=None, text=""):
        """field だけが stable 秒続くまで待つ（到着直後のカメラの回り込みや、会話の出始めを避ける）。"""
        stable = self.cfg.get("field_stable", 0.8) if stable is None else stable
        deadline = time.monotonic() + timeout
        since = None
        while time.monotonic() < deadline:
            f = self.frame()
            s = self.screen(f)
            self._show(f, text=f"{text} [{s}]")
            if s == "field":
                since = since or time.monotonic()
                if time.monotonic() - since >= stable:
                    return f
            else:
                since = None
            time.sleep(0.03)
        return None

    def _show(self, frame, dets=(), region=None, text=""):
        if not self.show:
            return
        img = draw_detections(frame, dets, region)
        st = self.stats
        step = self.route[self.pos]["name"]
        line = f"{step} {text}  loop={st['loops']} found={st['found']} battles={st['battles']}"
        cv2.putText(img, line, (20, 40), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 255, 255), 2)
        s = self.cfg.get("display_scale", 0.5)
        cv2.imshow("iruruka-bot", cv2.resize(img, None, fx=s, fy=s))
        k = cv2.waitKey(1) & 0xFF
        if k != 255:
            self.poll_controls(chr(k).lower())

    def save(self, sub, frame, dets=(), region=None, tag=""):
        name = time.strftime("%Y%m%d_%H%M%S") + (f"_{tag}" if tag else "") + ".png"
        path = os.path.join(self.log_dir, sub, name)
        cv2.imwrite(path, draw_detections(frame, dets, region) if (dets or region) else frame)
        return path

    def run_actions(self, actions, label=""):
        for i, a in enumerate(actions):
            if "tap" in a:
                self.hid.tap(*a["tap"], hold=a.get("hold"))
            if "swipe" in a:
                x0, y0, x1, y1 = a["swipe"]
                self.hid.swipe(x0, y0, x1, y1, a.get("duration", 0.3))
            if "turn" in a:
                self.turn_camera(a["turn"])
            if "sleep" in a:
                time.sleep(a["sleep"])
            if "wait" in a:
                got, _ = self.wait_screen(a["wait"], a.get("timeout", 10), text=label)
                if got is None:
                    raise StepTimeout(f"{label}[{i}] '{a.get('_note', '')}' で {a['wait']} が出ない")

    # ---------------- カメラ ----------------
    # カメラボタンはスティックと同じで、押したまま横へずらしているあいだ回り続ける。
    # 速さはずらす量で決まり（3px で 1 フレーム約 3px、12〜15px 以上は全速の約 25px で頭打ち）、
    # 指を動かしてから実際に回り始める・止まるまで約 0.2 秒遅れる（全速で離すとさらに約 190px 回る）。
    # 以前のように短いドラッグを何度も繰り返すと、1 回ごとの回転量がばらつき（同じ長さでも 70〜140px）、
    # 惰性も読めないので、回りすぎてバニーを見失っていた。
    # そこで 1 回だけ押して離さずに回し、画面の横ずれ（odo）を毎フレーム測って、惰性込みで目標に届くところで離す。
    # 大きく回すときは全速（惰性は大きいが毎回ほぼ同じ）、小さく回すときはゆっくり（惰性がほとんどない）。
    # このゲームはカメラ操作が反転: 右へドラッグ（direction=+1）すると景色が右へ流れる（= 左を向く）。
    def _cam_gray(self, f):
        x, y, w, h = self.ui.get("camera_odometry_region", [710, 70, 500, 240])
        return cv2.cvtColor(f[y:y + h, x:x + w], cv2.COLOR_BGR2GRAY).astype("float32")

    def _cam_coming(self, rate, slow):
        """いま離したら、このあと何 px 回るか（測った値に合わせた見積もり）。"""
        c = self.ui.get("camera_control", {})
        if slow:
            return c.get("slow_coast", 8) * rate + 2
        c0, c1, full = c.get("fast_coast", [100, 190, 26])  # [回り始める前に離したとき, 全速で離したとき, 全速の速さ]
        return c0 + (c1 - c0) * min(1.0, rate / full)

    def rotate_camera(self, direction, control, slow=False, max_time=None, settle_max=1.2):
        """カメラボタンを 1 回押し、離さずに回す。毎フレーム control(frame, odo, held) を呼ぶ。
        押している間の戻り値は「回す向きにあと何 px 回したいか」で、惰性で回る分を見込んで届くところで離す。
        slow=True はゆっくり（細かい直し用）。離したあとの惰性の間も held=False で呼ぶ（戻り値は無視）。
        止まるまで待ってから (止まった画面, odo) を返す。odo は景色が右へ流れた量（px, 左へは負）。"""
        c = self.ui.get("camera_control", {})
        cx, cy = self.ui["camera_button"]
        sgn = 1 if direction > 0 else -1
        off = c.get("slow_offset", 4) if slow else c.get("fast_offset", 20)
        max_time = max_time or (4.0 if slow else 2.5)
        f = self.frame()
        g = self._cam_gray(f)
        win = cv2.createHanningWindow((g.shape[1], g.shape[0]), cv2.CV_32F)
        odo, rate, held = 0.0, 0.0, True
        # 1 フレームでこれ以上は動かない（全速でも 26px 前後、ゆっくりなら数 px）。超えた値は測り違いとして扱う
        vmax = c.get("slow_max_rate", 12) if slow else c.get("max_rate", 32)
        # ゆっくり回すときは押してすぐ離さない（押した直後の 1 フレームの測り違いで離してしまわないように）。
        # 全速は到着時の向き合わせ（175px）のように 0.2 秒ほどで離すのが正しいので制限しない
        min_hold = c.get("min_hold", 0.25) if slow else 0.0
        # 測れなかったフレームは「少なくともこの速さで回っている」とみなす（押してから latency 秒後から）。
        # 直前の速さだけで埋めると、回り始める前（速さ 0）に空と草だけの景色になったとき、回っていないことになって
        # 上限の時間まで回り続けてしまう
        latency = c.get("latency", 0.2)
        nominal = c.get("slow_rate", 4) if slow else c.get("fast_rate", 15)
        # ゆっくり回すとき、続けて測れないフレームがこれだけ続いたら、見当がつかないので離す（全速のときは速さが安定しているので続ける）
        bad_run, bad_stop = 0, c.get("bad_stop", 10) if slow else 10 ** 9
        self.cam_bad = 0
        if control(f, odo, True) <= self._cam_coming(0.0, slow):
            return f, 0.0  # 押すだけで行き過ぎる
        self.hid.press_at(cx, cy)
        try:
            # 押した位置から少しずつずらす（いきなり飛ぶとドラッグとして受け取られないことがある）
            for k in range(1, 4):
                self.hid.move_held(cx + sgn * off * k / 3, cy)
                time.sleep(0.01)
            t0 = time.monotonic()
            trace = []  # 調べる用: 押してからの秒 H(押している)/c(惰性) 測った横ずれ/確からしさ *=測れない
            while True:
                seq0 = self.seq
                f = self.frame()
                n = max(1, self.seq - seq0)  # 処理が遅れて飛ばしたフレームの数も数える
                g2 = self._cam_gray(f)
                (sx, _), resp = cv2.phaseCorrelate(g, g2, win)
                g = g2
                raw = sx
                # 夜空のように模様の少ない景色では測り違えることがある。回している向きと逆には流れないし、
                # 1 フレームで全速以上は動かないので、ありえない値や当てにならない値は直前の速さで置き換える
                sx *= sgn
                if resp < 0.04 or sx < -3 or sx > vmax * n:
                    self.cam_bad += 1
                    bad_run += 1
                    r = rate
                    if held and time.monotonic() - t0 > latency:
                        r = max(r, nominal)
                    sx = min(r * n * (1.0 if held else 0.8), vmax * n)
                else:
                    bad_run = 0
                sx = max(0.0, sx)
                odo += sx * sgn
                rate = sx / n
                trace.append(f"{time.monotonic() - t0:.2f}{'H' if held else 'c'}{raw:+.0f}/{resp:.2f}{'*' if bad_run else ''}")
                if held:
                    el = time.monotonic() - t0
                    if el >= min_hold and (control(f, odo, True) <= self._cam_coming(rate, slow) or el > max_time
                                           or bad_run >= bad_stop):
                        self.hid.move_held(cx, cy)  # 中央へ戻してから離す
                        self.hid.release()
                        held, t1, still = False, time.monotonic(), 0
                else:
                    control(f, odo, False)
                    still = still + 1 if sx < 0.5 else 0
                    if still >= 3 or time.monotonic() - t1 > settle_max:
                        log.debug("カメラ %s%s odo=%+.0f 離した %.2fs: %s", "ゆっくり" if slow else "全速",
                                  "右" if sgn > 0 else "左", odo, t1 - t0, " ".join(trace))
                        return f, odo
        finally:
            if held:
                self.hid.release()

    def rotate_camera_by(self, amount, watch=None, slow=None):
        """景色を amount px だけ横へ流す（正 = 右へ流れる = 左を向く）。
        slow を省くと、fast_min px より小さいときはゆっくり回す。"""
        if slow is None:
            slow = abs(amount) < self.ui.get("camera_control", {}).get("fast_min", 200)

        def control(f, odo, held):
            if watch:
                watch(f, odo, held)
            return abs(amount) - abs(odo)
        return self.rotate_camera(1 if amount > 0 else -1, control, slow=slow)

    def turn_camera(self, t):
        """景色 view が一致する向きまでカメラを回す。dx の符号が回す向き（右へドラッグ = 左を向く）。
        amount（到着したときの向きから一致する向きまでの景色の横ずれ px）があれば、1 回の押しっぱなしでそこまで回す。
        回しながら一致度の山（最も合った位置）を覚えておき、合わなければ山の位置へ戻す（最大 fix_tries 回）。"""
        v = self.views[t["view"]]
        thr = v.tpl.threshold
        sign = 1 if t.get("dx", 60) > 0 else -1
        f = self.frame()
        s = v.score(f)
        if s >= thr:
            log.info("カメラ回転 不要（%s=%.2f）", t["view"], s)
            return True
        base = 0.0  # 到着時からの累計の横ずれ
        best = [s, 0.0]  # [最高の一致度, そのときの累計]
        hist = [(0, round(s, 2))]

        def watch(f, odo, held):
            sc = v.score(f)
            if sc > best[0]:
                best[0], best[1] = sc, base + odo
            hist.append((round(base + odo), round(sc, 2)))
            self._show(f, text=f"TURN {t['view']} {sc:.2f}")

        def first_move(f, odo, held):
            watch(f, odo, held)
            if t.get("amount"):
                return t["amount"] - abs(odo)
            # amount が無いときは全速で回し、一致度の山を越えたら離す（あとで山へ戻す）
            passed = best[0] >= thr * 0.7 and hist[-1][1] < best[0] - 0.1
            return 0.0 if passed else 10000.0

        f, odo = self.rotate_camera(sign, first_move, max_time=t.get("max_time", 3.0))
        base += odo
        s = v.score(f)
        tries = 0
        while s < thr and tries < t.get("fix_tries", 3):
            tries += 1
            if best[0] < thr * 0.7:
                # 山がまだ見えていない → 同じ向きに少し回す
                need = sign * t.get("step", 120)
            else:
                need = best[1] - base
            if abs(need) < t.get("min_fix", 25):
                break
            f, odo = self.rotate_camera_by(need, watch=watch)
            base += odo
            s = v.score(f)
        pts = hist[:: max(1, len(hist) // 12)]
        if s >= thr:
            log.info("カメラ回転 OK（%s=%.2f, 回転 %+.0fpx, 直し %d 回, 山 %.2f@%+.0f）推移=%s",
                     t["view"], s, base, tries, best[0], best[1], pts)
            return True
        log.warning("カメラ回転: %s に合わない（%.2f, 山 %.2f@%+.0f, 回転 %+.0fpx）推移=%s",
                    t["view"], s, best[0], best[1], base, pts)
        return False

    # ---------------- 画面の後始末（会話・戦闘・結果を最後まで進める） ----------------
    def resolve_to_field(self, timeout=None, text="RESOLVE", expect_battle=False):
        """フィールドに戻るまで、戦闘は「戦う」、はい/いいえは「はい」、メッセージや結果画面はタップで送る。
        expect_battle=True のときは、戦闘が始まるまでフィールドが長め（battle_wait 秒）に続かない限り戻らない
        （会話の最後〜戦闘開始の間に一瞬フィールドが見えるため）。戻り値: 途中で戦闘があったか。"""
        ui = self.ui
        timeout = timeout or self.cfg.get("resolve_timeout", 240)
        deadline = time.monotonic() + timeout
        fought = False
        last_tap = 0.0
        unknown_since = None
        field_since = None
        stable = self.cfg.get("field_stable", 0.8) + 0.7  # 戦闘後の会話は少し遅れて出るので長めに見る
        while time.monotonic() < deadline:
            f = self.frame()
            s = self.screen(f)
            self._show(f, text=f"{text} [{s}]")
            now = time.monotonic()
            if s == "field":
                unknown_since = None
                field_since = field_since or now
                need = stable if (fought or not expect_battle) else self.cfg.get("battle_wait", 6.0)
                if now - field_since >= need:
                    return fought
                continue
            field_since = None
            if s is None:
                unknown_since = unknown_since or now
                # 演出・結果画面: しばらく変わらなければタップで送る
                if now - unknown_since >= ui.get("unknown_tap_after", 1.0) and now - last_tap > ui.get("advance_interval", 0.8):
                    self.hid.tap(*ui["advance_tap"])
                    last_tap = now
                continue
            unknown_since = None
            if now - last_tap < ui.get("advance_interval", 0.8):
                continue
            if s == "battle_command":
                if not fought:
                    self.stats["battles"] += 1
                    log.info("戦闘 → 戦う")
                fought = True
                self.hid.tap(*ui["battle_fight"])
            elif s == "yesno":
                log.info("はい/いいえ → はい")
                self.hid.tap(*ui["yes"])
            elif s == "message":
                if self.items and self.items.is_new(f):
                    # 文字が 1 文字ずつ出る途中を読まないよう、メッセージ欄の変化が止まってから読む
                    f2 = self.items.settled(self.frame)
                    if self.screen(f2) == "message" and self.items.is_new(f2):
                        self.items.read(f2)
                self.hid.tap(*ui["advance_tap"])
            elif s == "rula_list":
                self.hid.tap(*ui["rula_close"])
            last_tap = now
        raise StepTimeout("フィールドに戻らない")

    def ensure_field(self):
        if self.wait_field_stable(self.cfg.get("field_check_timeout", 3), text="CHECK") is not None:
            return
        x, y, w, h = self.cfg["hid"]["screen_rect"]
        if self.frame()[y:y + h, x:x + w].mean() < 15:
            raise StopRequested("iPad の画面が消えています（自動ロック）。設定 > 画面表示と明るさ > 自動ロック を「なし」に")
        rc = self.cfg.get("recovery", {})
        for n in range(rc.get("max_attempts", 3)):
            self.stats["recoveries"] += 1
            f = self.frame()
            p = self.save("errors", f, tag=f"recover{n}")
            log.warning("フィールドに戻れていません。復帰 %d 回目（画面: %s, 判定: %s）", n + 1, p, self.screen(f))
            try:
                self.resolve_to_field(timeout=rc.get("wait", 20), text="RECOVER")
                return
            except StepTimeout:
                self.run_actions(rc.get("actions", []), "recovery")
        raise StopRequested("復帰できないため安全停止します（logs/errors を確認してください）")

    # ---------------- ルーラ ----------------
    def rula(self, step):
        ui = self.ui
        tab, row_y = step["rula"]
        for attempt in range(3):
            self.ensure_field()
            # 戦闘のあとはバニーが去るまで操作を受け付けない時間があり、その間のタップは無視される。
            # 一覧が開くまで、少し待っては押し直す（警告は出さない）
            got, taps = None, 0
            deadline = time.monotonic() + ui.get("rula_open_timeout", 6)
            while got is None and time.monotonic() < deadline:
                self.hid.tap(*ui["rula_button"])
                taps += 1
                got, _ = self.wait_screen("rula_list", ui.get("rula_retap", 1.2), text="RULA")
            if got and taps > 1:
                log.info("ルーラの一覧が %d 回目のタップで開いた", taps)
            if not got:
                log.warning("ルーラの一覧が開かない（%d 回目）", attempt + 1)
                continue
            time.sleep(0.3)
            # 一覧は開いた時点で行き先の行が押せることがある（天空の世界では「この世界で移動」、
            # さいごのカギの世界では「異世界に移動」が最初から選ばれている）。そのときはタブを押さない
            if not step.get("skip_tab", tab == "this"):
                self.hid.tap(*ui["rula_tabs"][tab])
                time.sleep(ui.get("rula_tab_wait", 0.5))
            self.hid.tap(ui["rula_row_x"], row_y)
            time.sleep(ui.get("rula_row_wait", 0.5))
            self.hid.tap(ui["rula_decide_x"], row_y)
            # 決定後: 一覧が閉じる → 旧フィールドが数秒残る → 白くなる（field が消える）→ 新フィールド
            if not self.wait_not_screen(("rula_list",), 3, text="RULA"):
                log.warning("決定しても一覧が閉じない → 閉じてやり直し")
                self.hid.tap(*ui["rula_close"])
                time.sleep(1.0)
                continue
            if not self.wait_not_screen(("field",), ui.get("rula_fade_timeout", 8), text="RULA"):
                log.warning("ルーラの暗転（白）を検出できず。到着待ちを続けます")
            f = self.wait_field_stable(ui.get("rula_arrive_timeout", 15), text="ARRIVE")
            if f is None:
                raise StepTimeout(f"{step['name']} に到着しない")
            self.stats["rula"] += 1
            return f
        raise StepTimeout("ルーラに失敗")

    def check_view(self, step, frame, key):
        name = step.get(key)
        if not name or name not in self.views:
            return True
        v = self.views[name]
        s = v.score(frame)
        if s < v.tpl.threshold:
            p = self.save("views", frame, tag=f"{name}_{s:.2f}")
            log.warning("%s の景色が想定と違う（%s=%.2f < %.2f）→ %s", step["name"], name, s, v.tpl.threshold, p)
            return False
        return True

    # ---------------- 探索・接近・会話 ----------------
    def search(self, step):
        key = step["search"]
        det = self.searches[key]
        sc = self.cfg["searches"][key]
        conf = Confirmer(sc.get("confirm_frames", 2), sc.get("confirm_window", 4))
        deadline = time.monotonic() + sc.get("duration", 1.5)
        best_all, best_frame, last_f = 0.0, None, None
        # red_min: 同じ場所に立つ別の人（風の塔の夜の学者）を、枠の内側の赤い服の割合で除く
        red_min, rejected = sc.get("red_min"), []
        while time.monotonic() < deadline:
            f = self.frame()
            if self.screen(f) != "field":
                continue
            last_f = f
            dets, best = det.detect(f)
            if red_min is not None and dets:
                keep = []
                for d in dets:
                    x0, y0 = int(d.x - d.w / 2) + 3, int(d.y - d.h / 2) + 3
                    x1, y1 = int(d.x + d.w / 2) - 2, int(d.y + d.h / 2) - 2
                    r = red_ratio(f[y0:y1, x0:x1])
                    if r >= red_min:
                        keep.append(d)
                    else:
                        rejected.append((d, r))
                dets = keep
            if best > best_all:
                best_all, best_frame = best, f
            self._show(f, dets, det.region, f"SEARCH {key} {best:.2f}")
            if conf.push(bool(dets)):
                if not self.spot_retry:  # やり直しで同じバニーをもう一度見つけた分は数えない
                    self.stats["found"] += 1
                self._seen(step["name"], "バニー")
                p = self.save("detections", f, dets, det.region, f"{key}_{dets[0].score:.2f}")
                log.info("バニーガール発見 @%s score=%.3f pos=(%.0f,%.0f) -> %s",
                         step["name"], dets[0].score, dets[0].x, dets[0].y, p)
                self._event(f"バニー発見 @{step['name']}")
                return dets[0]
        # 閾値には届かないが惜しい画面は保存（テンプレート追加・閾値調整用）
        near = sc.get("near_miss_margin", 0.15)
        if rejected:
            d, r = max(rejected, key=lambda t: t[0].score)
            log.info("%s: バニーと同じ形の別の人がいる（赤い服 %.2f < %.2f, (%.0f,%.0f) score=%.2f, %d フレーム）→ 話しかけない",
                     step["name"], r, red_min, d.x, d.y, d.score, len(rejected))
            self._other_npc(key, step["name"], "学者", "scholar", f, d)
            return None
        # バニーがいなければ、別の人（学者・男戦士・女戦士）が立っていないかを見て数える
        who = self.identify(key, last_f) if last_f is not None else None
        if who:
            name, nid, d = who
            log.info("%s: %s がいる（score=%.2f, (%.0f,%.0f)）→ 話しかけない", step["name"], name, d.score, d.x, d.y)
            self._other_npc(key, step["name"], name, nid, last_f, d)
            return None
        if best_frame is not None and best_all >= det.min_threshold - near and time.time() - self.last_near_save.get(key, 0) > 10:
            self.last_near_save[key] = time.time()
            self.save("near_miss", best_frame, region=det.region, tag=f"{key}_{best_all:.2f}")
        elif best_frame is not None and sc.get("save_misses"):
            # 見落とし調べ用: 「いない」と判定した画面を軽い JPEG で logs/misses に残す（スコアが低くても）
            name = time.strftime("%Y%m%d_%H%M%S") + f"_{key}_{best_all:.2f}.jpg"
            cv2.imwrite(os.path.join(self.log_dir, "misses", name), best_frame, [cv2.IMWRITE_JPEG_QUALITY, 90])
        log.info("%s: いない（best=%.2f）", step["name"], best_all)
        self._seen(step["name"], "誰もいない")
        return None

    def identify(self, key, frame):
        """バニー以外で、その地点に立つことのある人のうち、いちばん合う人を返す: (名前, id, Detection) か None。"""
        best = None
        for name, nid, det in self.others.get(key, []):
            dets, _ = det.detect(frame)
            if dets and (best is None or dets[0].score > best[2].score):
                best = (name, nid, dets[0])
        return best

    def _seen(self, spot, who):
        if self.spot_retry:
            return  # やり直しで同じ地点を見直した分は、誰がいたかに数えない（1 つの世界で 1 回）
        c = self.seen.setdefault(spot, {})
        c[who] = c.get(who, 0) + 1

    def _other_npc(self, key, spot, name, nid, frame, d):
        """バニーではない人がいた: 数えて、ときどき探索範囲の切り抜きを logs/other_npc に残す（JPEG）。"""
        self.stats["other_npc"] += 1
        self._seen(spot, name)
        if time.time() - self.last_near_save.get(key, 0) > 10:
            self.last_near_save[key] = time.time()
            x, y, w, h = self.searches[key].region
            img = draw_detections(frame, [d], None)[max(0, y - 20):y + h + 20, max(0, x - 20):x + w + 20]
            name_ = time.strftime("%Y%m%d_%H%M%S") + f"_{key}_{nid}_{d.score:.2f}.jpg"
            cv2.imwrite(os.path.join(self.log_dir, "other_npc", name_), img, [cv2.IMWRITE_JPEG_QUALITY, 90])

    def _motion(self, a, b, ac):
        """2 枚のフレームで、3D 画面（プレイヤーの周りを除く）がどれだけ変わったか。歩けていればカメラごと動くので大きい。"""
        x, y, w, h = ac.get("motion_region", [700, 64, 520, 430])
        ga = cv2.cvtColor(cv2.resize(a[y:y + h, x:x + w], None, fx=0.25, fy=0.25), cv2.COLOR_BGR2GRAY)
        gb = cv2.cvtColor(cv2.resize(b[y:y + h, x:x + w], None, fx=0.25, fy=0.25), cv2.COLOR_BGR2GRAY)
        diff = cv2.absdiff(ga, gb)
        px, py = ac["player_pos"]
        m = 70  # プレイヤー自身の足踏みは数えない
        x0, y0 = max(0, (px - m - x) // 4), max(0, (py - m - y) // 4)
        diff[y0:max(0, (py + m - y) // 4), x0:max(0, (px + m - x) // 4)] = 0
        return float(cv2.mean(diff)[0])

    def _stick_press(self, dx, dy):
        """スティックの中央を押し、(dx, dy) の向きへ倒す（押したまま返す）。
        押してすぐ端まで飛ばすと、ドラッグとして受け取られず歩かないことがある（カメラ操作の直後に多い）ので、
        カメラボタンと同じく少しずつずらす。"""
        cx, cy = self.ui["stick_center"]
        r = self.ui.get("stick_radius", 100)
        d = math.hypot(dx, dy) or 1.0
        self.hid.press_at(cx, cy)
        steps = self.ui.get("stick_steps", 3)
        for k in range(1, steps + 1):
            self.hid.move_held(cx + dx / d * r * k / steps, cy + dy / d * r * k / steps)
            if k < steps:
                time.sleep(0.01)

    def _stick(self, dx, dy, pulse):
        self._stick_press(dx, dy)
        time.sleep(pulse)
        self.hid.release()

    def approach_and_talk(self, target, key):
        """スティックを短く倒して近づく → 離して確認、を繰り返す。話しかけアイコンが出たら中央タップ。

        - 地点ごとの設定（searches.<key>.approach）が共通の approach を上書きする。
        - via: [dx, dy] があると、まず「バニーの位置 + via」を目指し、そこに着いてからバニーへ向かう（障害物をよける寄り道）。
        - 歩いても画面がほとんど動かない（引っかかった）ときは、detour の向き（left / right）へ斜めによけてから進み直す。
        - run: true の地点では、まっすぐバニーへ向かう間はスティックを倒したまま走り、向きだけ直し続ける。
          近づいた・引っかかった・見失った・話しかけアイコンが出た・画面が変わったら離して、小刻みな歩きに戻る。
        """
        ac = {**self.cfg["approach"], **self.cfg["searches"][key].get("approach", {})}
        px, py = ac["player_pos"]
        cx, cy = self.ui["stick_center"]
        r = self.ui.get("stick_radius", 100)
        tracker = Tracker(ac.get("track_margin", 90), ac.get("track_min", 0.45))
        f = self.frame()
        tracker.init(f, target)
        det = self.searches[key]
        # 追っているものが背景（階段や草）やプレイヤー自身にすり替わっていないかの確認用
        def around(img):
            # 追跡の枠は見つけたときの大きさのままなので、近づいて大きくなった姿も入るよう少し広めに見る
            x, y, w, h = tracker._box()
            return crop(img, (int(x - w * 0.3), int(y - h * 0.3), int(w * 1.6), int(h * 1.6)))[0]

        ref_color = bunny_color_ratio(around(f))
        color_min = max(ac.get("color_min", 0.06), ref_color * ac.get("color_keep", 0.3))
        bad_color = 0

        def looks_like_bunny(x, y):
            if abs(x - px) < 40 and -60 < y - py < 70:
                return False  # プレイヤー自身（赤いスカーフ）の上
            return bunny_color_ratio(around(f)) >= color_min

        # 近づけなかったときに原因を画像で確かめられるよう、接近中の画面を縮小して直近の分だけ覚えておく
        trail, trail_t = deque(maxlen=ac.get("trail_frames", 36)), [0.0]

        def snap(img, label, pos=None, force=False):
            now = time.monotonic()
            if not force and now - trail_t[0] < ac.get("trail_every", 0.25):
                return
            trail_t[0] = now
            x0, y0, w0, h0 = ac.get("trail_region", [620, 54, 680, 446])
            t = img[y0:y0 + h0, x0:x0 + w0].copy()
            cv2.circle(t, (px - x0, py - y0), 6, (255, 255, 0), 2)  # プレイヤーの位置
            if pos is not None:  # 追っているもの（追跡の枠の大きさ）
                bw, bh = max(tracker.w, 20), max(tracker.h, 30)
                cv2.rectangle(t, (int(pos[0] - x0 - bw / 2), int(pos[1] - y0 - bh / 2)),
                              (int(pos[0] - x0 + bw / 2), int(pos[1] - y0 + bh / 2)), (0, 0, 255), 3)
            t = cv2.resize(t, None, fx=0.4, fy=0.4, interpolation=cv2.INTER_AREA)
            label = f"{time.strftime('%H:%M:%S')} {label}"
            cv2.putText(t, label, (4, 16), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 0, 0), 3)
            cv2.putText(t, label, (4, 16), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (255, 255, 255), 1)
            trail.append(t)
        via = ac.get("via")
        via_left = ac.get("via_pulses", 8) if via else 0
        stuck, prev, moves, last_goal, detours = 0, None, [], "bunny", 0
        lost = 0
        # premove: バニーを追い始める前に、決まった向き・時間だけ歩いて障害物（風の塔の階段）の横へ出る。
        # 横へ歩くとカメラが後ろへ回り込み、バニーが画面の右へ流れて消えてしまうので、
        # 小刻みに歩いては探し直し、右端へ寄ったり見えなくなったりしたらカメラを右へ回して画面に戻す
        wide = ac.get("redetect_region", [700, 64, 520, 430])

        def find_bunny():
            nonlocal f
            f = self.frame()
            dets, best = det.detect(f, region=wide)
            dets = [d for d in dets if not (abs(d.x - px) < 40 and -60 < d.y - py < 70)]
            if dets:
                d0 = max(dets, key=lambda d: d.score)
                tracker.init(f, d0)
                snap(f, f"pre tpl {d0.score:.2f}", (d0.x, d0.y))
                return d0.x, d0.y, d0.score
            hit, _ = tracker.search(f, wide, ac.get("retrack_min", 0.55))
            if hit and looks_like_bunny(hit[0], hit[1]):
                snap(f, f"pre trk {hit[2]:.2f}", hit[:2])
                return hit
            tracker.revert()
            snap(f, "pre none")
            return None

        def recenter(pos, last_x, want=None, lo=None, hi=None):
            """右へ流れた（見えなくなった）バニーを、カメラを 1 回の押しっぱなしで回して recenter_to へ戻す（大きく戻すときは全速、少しだけのときはゆっくり）。
            見えないときは右の端の外（offscreen_x）にいるとみなす。回ったあとに見つからなければ、
            回った量からいまの位置を見積もって（回りすぎなら左の外）、最大 recenter_tries 回まで回し直す。
            want / lo / hi を渡すと、その位置・範囲に合わせる（走り出す前の向き合わせ用）。"""
            x = pos[0] if pos else max(last_x, ac.get("offscreen_x", 1240))
            want = ac.get("recenter_to", 960) if want is None else want
            lo = ac.get("recenter_min", 760) if lo is None else lo
            hi = ac.get("recenter_x", 1080) if hi is None else hi
            # バニーは景色（空や塔）とほぼ同じだけ横へ流れる（測ると 1.0〜1.1 倍）
            gain = ac.get("recenter_gain", 1.0)
            hist = []
            for k in range(ac.get("recenter_tries", 3)):
                direction = 1 if want > x else -1

                def control(fr, odo, held):
                    # 回している最中に探すと 1 フレームの処理が遅れて離すのが遅れる（回りすぎる）ので、回った量だけで見積もる
                    return (want - (x + odo * gain)) * direction / gain  # あと何 px 回せば want に来るか

                slow = abs(want - x) / gain < self.ui.get("camera_control", {}).get("fast_min", 200)
                _, odo = self.rotate_camera(direction, control, slow=slow)
                p = find_bunny()
                x_guess = x + odo * gain
                hist.append(f"{odo:+.0f}px(測り違い {self.cam_bad})→"
                            + (f"{p[0]:.0f}" if p else f"見えない(予想 {x_guess:.0f})"))
                if p and lo <= p[0] <= hi:
                    log.info("カメラを回してバニーを画面に戻した → (%.0f,%.0f) %s", p[0], p[1], " ".join(hist))
                    return p
                x = p[0] if p else x_guess
            log.info("カメラを回してもバニーが %s %s", "見つからない" if p is None else f"中央に来ない ({p[0]:.0f})",
                     " ".join(hist))
            return p

        pos, last_x = (target.x, target.y, target.score), target.x
        for i, pm in enumerate(ac.get("premove", [])):
            total, step = pm["time"], pm.get("step", 0.2)
            log.info("先に%sへ %g 秒歩いて障害物を避ける（%d/%d）", pm.get("_name", "決めた向き"),
                     total, i + 1, len(ac["premove"]))
            done = 0.0
            while done < total - 1e-6:
                t = min(step, total - done)
                self._stick(pm["dir"][0], pm["dir"][1], t)
                done += t
                time.sleep(pm.get("settle", 0.2))
                pos = find_bunny()
                if pos is None or pos[0] > ac.get("recenter_x", 1080):
                    pos = recenter(pos, last_x)
                if pos is None:
                    break
                last_x = pos[0]
            moves.append(f"p{done:g}s")  # p=先に歩いた秒数
            if pos is None:
                log.info("避けたあとバニーが見つからない → 止まって探す")
                break
            log.info("避けたあとのバニー → (%.0f,%.0f) score=%.2f", *pos)
        # aim: 避け終わったら、バニーが画面のまん中（プレイヤーの真上）に来るようにカメラを回してから走り出す。
        # 斜めに見えるバニーへ走ると、走るにつれてカメラが回り込み、向きを直し続けてジグザグになるため
        aim = ac.get("aim")
        if aim and pos is not None and abs(pos[0] - aim.get("x", px)) > aim.get("tol", 25):
            ax, tol = aim.get("x", px), aim.get("tol", 25)
            log.info("走る前にバニーを正面へ: x=%.0f → %d±%d", pos[0], ax, tol)
            p2 = recenter(pos, pos[0], want=ax, lo=ax - tol, hi=ax + tol)
            if p2 is not None:
                pos = p2
            moves.append("a")  # a=向き合わせ
        # 止まっているときの画面の揺れ（溶岩や木の揺れ）を先に測り、それより十分大きく動いたら「歩けた」とみなす
        f2 = self.frame(); time.sleep(ac.get("pulse", 0.35) + ac.get("pause", 0.3))
        idle = self._motion(f2, self.frame(), ac)
        moved_min = max(idle * ac.get("stuck_ratio", 1.5), idle + ac.get("stuck_motion", 2.0))
        last_t = None
        # 走っている間の状態: t0=走り始めた時刻, still=(時刻, x, y) バニーの位置が最後に変わった時
        running, run_t0, run_still = False, 0.0, None

        def stop_run():
            nonlocal running
            if running:
                self.hid.release()
                running = False
                moves.append(f"r{time.monotonic() - run_t0:.1f}s")  # r=スティックを倒したまま走った秒数
                time.sleep(0.1)

        # 走ると 1 回のループが短いので、歩数ではなく時間で打ち切る
        deadline = time.monotonic() + ac.get("max_time", ac.get("max_pulses", 30) * 0.7)
        n = 0
        try:
            while time.monotonic() < deadline:
                f = self.frame()
                s = self.screen(f)
                if self.anchors["talk"].check(f):
                    stop_run()  # 倒したままだと中央をタップできない
                    log.info("話しかけアイコン → タップ（%d 歩目）画面の動き=%s（静止 %.1f）", n, moves, idle)
                    self.hid.tap(cx, cy)
                    self.stats["talks"] += 1
                    return "talk"
                if s != "field":
                    stop_run()
                    log.info("接近中に画面が変化: %s", s)
                    return "interrupted"
                box = tracker.update(f)
                if box is not None and not looks_like_bunny(*box):
                    bad_color += 1
                    if bad_color >= 2:
                        log.info("追っているものがバニーに見えない（色 %.2f < %.2f）→ 探し直す（%d 歩目）",
                                 bunny_color_ratio(around(f)), color_min, n)
                        # すり替わった見た目のまま追い続けないよう、最後に本物だった見た目に戻して手放す
                        tracker.revert()
                        box, bad_color = None, 0
                    else:
                        box = None  # 1 回目は様子見（その場で止まって次の画面を待つ）
                elif box is not None:
                    bad_color = 0
                    tracker.mark_good()
                if box is None:
                    stop_run()
                    # 見失ったら、カメラが回っていても見つかるように 3D 画面全体から探し直す
                    wide = ac.get("redetect_region", [700, 64, 520, 430])
                    dets, best = det.detect(f, region=wide)
                    if dets:
                        d0 = max(dets, key=lambda d: d.score)
                        log.info("見失ったので探し直した → (%.0f,%.0f) score=%.2f（%d 歩目）", d0.x, d0.y, d0.score, n)
                        tracker.init(f, d0)
                        box = (d0.x, d0.y)
                    else:
                        # 近づいて大きく見えているとテンプレート（遠くの姿）では見つからないので、最後に追っていた姿で探す
                        hit, best2 = tracker.search(f, wide, ac.get("retrack_min", 0.55))
                        best = max(best, best2)
                        if hit and not looks_like_bunny(hit[0], hit[1]):
                            hit = None  # 見た目は似ていても色が違う（背景）ものは採らない
                            tracker.revert()
                        if hit:
                            log.info("見失ったので追っていた姿で探し直した → (%.0f,%.0f) score=%.2f（%d 歩目）", *hit, n)
                            box = hit[:2]
                if box is None:
                    # 見えないまま歩くと、回ったカメラの上で見当違いの方向へ進んでしまうので、止まって待つ
                    lost += 1
                    log.info("バニーを見失った（%d 回目, best=%.2f）止まって探す", lost, best)
                    snap(f, f"n{n} LOST {lost} best {best:.2f}", force=True)
                    if lost > ac.get("lost_pulses", 4):
                        self.save("errors", f, tag=f"lost_{key}")
                        self._save_trail(trail, f"lost_{key}")
                        log.warning("接近をあきらめた（見失った）画面の動き=%s（静止 %.1f）", moves, idle)
                        return "lost"
                    prev, last_t = None, None
                    time.sleep(ac.get("pause", 0.3))
                    continue
                lost = 0
                tx, ty = box
                d = math.hypot(tx - px, ty - py)
                far = d > ac.get("near_dist", 90)  # 近くは歩幅が小さいので引っかかり判定をしない
                # 引っかかり判定（小刻みに歩いたとき）: 前回の一歩で、画面もバニーの位置もほとんど動かなかった
                if prev is not None:
                    mv = self._motion(prev, f, ac)
                    moves.append(f"{last_goal[0]}{mv:.0f}")  # b=バニーへ v=寄り道 d=よける ＋画面の動き
                    still = last_t is not None and math.hypot(tx - last_t[0], ty - last_t[1]) < ac.get("stuck_px", 4)
                    stuck = stuck + 1 if far and still and mv < moved_min else 0
                last_t = (tx, ty)
                vx, vy = tx - px, ty - py
                goal = "bunny"
                if via_left > 0:
                    gx, gy = tx + via[0] - px, ty + via[1] - py
                    if math.hypot(gx, gy) <= ac.get("via_radius", 40):
                        log.info("寄り道の目印に着いた（%d 歩目）→ バニーへ", n)
                        via_left = 0
                    elif "via_until_dx" in ac and tx - px >= ac["via_until_dx"]:
                        # バニーがプレイヤーより右に見えたら、障害物の左側に回り込めている
                        log.info("回り込めた（バニーが右に見えた, %d 歩目）→ バニーへ", n)
                        via_left = 0
                    else:
                        vx, vy, goal = gx, gy, "via"
                        via_left -= 1
                if stuck >= ac.get("stuck_pulses", 2):
                    side = 1 if ac.get("detour", "left") == "left" else -1
                    if ac.get("detour_alternate", True) and detours % 2 == 1:
                        side = -side  # 同じ側へよけ続けても抜けられないことがあるので、左右交互に試す
                    detours += 1
                    log.info("引っかかったので%sへよける（%d 歩目）", "左" if side > 0 else "右", n)
                    # 進む向きを detour_angle 度だけ横へずらす（90 度だと後ろに下がりがちなので、前へ進みつつ回り込む）
                    a = math.radians(ac.get("detour_angle", 60)) * side
                    vx, vy, goal = vx * math.cos(a) + vy * math.sin(a), -vx * math.sin(a) + vy * math.cos(a), "detour"
                    stuck = 0
                self._show(f, text=f"APPROACH[{'run' if running else goal}] -> ({tx:.0f},{ty:.0f})")
                snap(f, f"n{n} {'run' if running else goal} d{d:.0f}", (tx, ty))

                # --- 走る: まっすぐバニーへ向かい、まだ遠いあいだはスティックを離さない ---
                # 近くで横にいるバニーへ走ると、曲がりきれずに周りを回り続けたり通り過ぎたりするので、
                # ほぼ正面（run_max_angle 度以内）にいるときだけ走る。run_turn_dist より遠いときは run_far_angle 度まで。
                # 後ろ（画面でプレイヤーより下）にいるときは走らない
                ang = math.degrees(math.atan2(abs(vx), -vy)) if vy < 0 else 180.0
                straight = ang <= ac.get("run_max_angle", 35) or (
                    d > ac.get("run_turn_dist", 220) and ang <= ac.get("run_far_angle", 75))
                if running and not straight:
                    log.info("近くで横にずれたので走るのをやめる（(%.0f,%.0f) 角度 %.0f 度）", tx, ty, ang)
                if ac.get("run") and goal == "bunny" and straight and d > ac.get("run_min_dist", ac.get("near_dist", 90)):
                    now = time.monotonic()
                    vd = math.hypot(vx, vy) or 1.0
                    if not running:
                        self._stick_press(vx, vy)
                        running, run_t0, run_still = True, now, (now, tx, ty)
                    self.hid.move_held(cx + vx / vd * r, cy + vy / vd * r)  # 向きだけ直す
                    if math.hypot(tx - run_still[1], ty - run_still[2]) >= ac.get("stuck_px", 4):
                        run_still = (now, tx, ty)
                    elif now - run_still[0] > ac.get("run_stuck_time", 0.8):
                        # 倒したままなのにバニーの位置が変わらない → 引っかかった。離して横へよける
                        stop_run()
                        log.info("走っていて引っかかった（%d 歩目）", n)
                        stuck = ac.get("stuck_pulses", 2)
                    prev, last_goal = None, "bunny"  # 走っている間は小刻み用の判定をしない（歩数にも数えない）
                    time.sleep(ac.get("run_step", 0.1))
                    continue

                # --- 歩く: 小刻みに倒しては離す（寄り道・よける・近く） ---
                stop_run()
                n += 1
                pulse = ac.get("pulse", 0.35) if far else ac.get("pulse_near", 0.15)
                if goal != "bunny":  # 横向きに歩くとカメラが回り込むので、小刻みにして見失わないようにする
                    pulse = min(pulse, ac.get("side_pulse", 0.2))
                prev, last_goal = f, goal
                self._stick(vx, vy, pulse)
                time.sleep(ac.get("pause", 0.3))
        finally:
            stop_run()
        log.warning("接近できなかった（%d 歩）画面の動き=%s（静止 %.1f）", n, moves, idle)
        self.save("errors", self.frame(), tag=f"approach_timeout_{key}")
        self._save_trail(trail, f"approach_timeout_{key}")
        return "timeout"

    def _save_trail(self, trail, tag, cols=6):
        """接近中に覚えておいた画面を 1 枚に並べて logs/errors に残す（JPEG）。左上から時間順。"""
        if not trail:
            return None
        tiles = list(trail)
        h, w = tiles[0].shape[:2]
        rows = (len(tiles) + cols - 1) // cols
        sheet = np.zeros((rows * h, cols * w, 3), np.uint8)
        for i, t in enumerate(tiles):
            r, c = divmod(i, cols)
            sheet[r * h:r * h + t.shape[0], c * w:c * w + t.shape[1]] = t
        path = os.path.join(self.log_dir, "errors", time.strftime("%Y%m%d_%H%M%S") + f"_{tag}_trail.jpg")
        cv2.imwrite(path, sheet, [cv2.IMWRITE_JPEG_QUALITY, 85])
        log.info("接近中の画面を残した: %s", path)
        return path

    # ---------------- 一時停止・現在地 ----------------
    def pause_loop(self):
        """一時停止中: 操作は一切せず、映像だけ見ながら再開（p / PAUSE 削除）か終了（q / STOP）を待つ。"""
        self.hid.release_all()
        log.info("一時停止中（iPad を触って大丈夫です）。再開: p キー or PAUSE ファイルを消す / 終了: q キー")
        self._state("一時停止中（iPad を触って大丈夫です。p で再開）")
        t0 = time.time()
        try:
            while self.paused or os.path.exists(self.pause_file):
                self.seq, f = self.cap.read(after_seq=self.seq)
                if self.show:
                    img = f.copy()
                    cv2.putText(img, "PAUSED  (p: resume / q: quit)", (20, 60), cv2.FONT_HERSHEY_SIMPLEX, 1.6, (0, 0, 255), 4)
                    s = self.cfg.get("display_scale", 0.5)
                    cv2.imshow("iruruka-bot", cv2.resize(img, None, fx=s, fy=s))
                    k = cv2.waitKey(100) & 0xFF
                    self.poll_controls(chr(k).lower() if k != 255 else None)
                else:
                    self.poll_controls()
                    time.sleep(0.1)
        finally:
            self.stats["paused"] += time.time() - t0  # 計測（周回時間）から除く
        log.info("再開します")
        self._state("再開")

    def locate(self):
        """今いる場所から次の行き先（route の番号）を決める。
        地名ラベル（areas）で世界を判定 → その世界の地点の景色が合えば「その次」、合わなければ areas の next。"""
        self.ensure_field()
        f = self.wait_field_stable(3, text="LOCATE")
        if f is None:
            f = self.frame()
        scores = {k: a.score(f) for k, a in self.areas.items()}
        area = max(scores, key=scores.get) if scores else None
        if area is None or scores[area] < self.areas[area].tpl.threshold:
            self.save("errors", f, tag="locate")
            raise StopRequested("現在地が分かりません（地名ラベルが読めない）。さいごのカギの世界か天空の世界のフィールドで開始してください")
        for i, st in enumerate(self.route):
            if st.get("area") != area:
                continue
            for key in ("view", "view_after"):
                v = self.views.get(st.get(key) or "")
                if v and v.check(f):
                    log.info("現在地: %s（%s の景色）", st["name"], v.name)
                    return (i + 1) % len(self.route)
        nxt = self.cfg["areas"][area].get("next", 0) % len(self.route)
        log.info("現在地: %s のどこか → 次は %s", area, self.route[nxt]["name"])
        return nxt

    # ---------------- メインループ ----------------
    def run_step(self, step):
        self._state(f"動作中（{step['name']} へ）")
        # やり直しのときは、一覧が前と同じタブで開くとは限らないのでタブも押す（今いる地点も一覧に残っている）
        f = self.rula(dict(step, skip_tab=False) if self.spot_retry else step)
        if self.shots:
            self.save("views", f, tag=f"arrive{self.pos}")
        self.check_view(step, f, "view")
        if step.get("actions"):
            self.run_actions(step["actions"], step["name"])
            f = self.wait_field_stable(5, text=step["name"])
            if f is not None:
                if self.shots:
                    self.save("views", f, tag=f"after{self.pos}")
                self.check_view(step, f, "view_after")
        if not step.get("search"):
            return False
        if step.get("settle"):
            time.sleep(step["settle"])  # 到着直後のカメラの回り込みが終わるのを待つ
        target = self.search(step)
        if target is None:
            return False
        self._state(f"動作中（{step['name']} でバニーへ接近）")
        res = self.approach_and_talk(target, step["search"])
        log.info("接近結果: %s", res)
        if res in ("lost", "timeout"):
            self.stats["approach_fail"] += 1
            if self.spot_retry < step.get("retry", 0):
                # 戦っていなければ、バニーはこの世界に残っている。同じ地点へルーラし直すと
                # 着いたときの場所と向きに戻るので、探すところからやり直せる
                self.spot_retry += 1
                self.stats["retries"] += 1
                self.retry_spot = True
                log.info("%s へもう一度ルーラして、探すところからやり直す（%d 回目）", step["name"], self.spot_retry)
                self._event(f"近づけなかったので {step['name']} をやり直し")
        if res in ("talk", "interrupted"):
            fought = self.resolve_to_field(text="TALK/BATTLE", expect_battle=True)
            log.info("会話・戦闘終了（戦闘あり=%s）", fought)
            return fought or res == "talk"
        return False

    def run(self):
        max_battles = self.cfg.get("loop", {}).get("max_battles", 0)
        for p in (self.stop_file, self.pause_file):  # 前回の残りは消しておく
            if os.path.exists(p):
                os.remove(p)
        keep_pc_awake(True)
        log.info("開始（dry_run=%s）。p = 一時停止／再開、q = 終了（コンソールかウィンドウで）", self.dry)
        steps = 0
        errors = 0
        need_locate = self.start is None
        try:
            while True:
                if self.max_steps and steps >= self.max_steps:
                    raise StopRequested(f"{self.max_steps} 回ルーラしたので終了")
                try:
                    if need_locate:
                        self.pos = self.locate()
                        need_locate = False
                        self.spot_retry, self.retry_spot = 0, False
                    steps += 1
                    step = self.route[self.pos]
                    gained_before = self.items.target_gained if self.items else 0
                    went_battle = self.run_step(step)
                    errors = 0
                    if self.dash:
                        self.dash.render(force=True)
                except PauseRequested:
                    self.pause_loop()
                    need_locate = True  # 止めている間に動かしたかもしれないので現在地を判定し直す
                    continue
                except StepTimeout as e:
                    f = self.frame()
                    log.warning("タイムアウト: %s（画面: %s）", e, self.save("errors", f, tag="timeout"))
                    need_locate = True
                    continue
                except (StopRequested, KeyboardInterrupt):
                    raise
                except Exception:
                    # 通信切れなど想定外のエラー: 記録して少し待ち、現在地からやり直す（連続 5 回で停止）
                    errors += 1
                    log.error("想定外のエラー（%d 回連続）:\n%s", errors, traceback.format_exc())
                    if errors >= 5:
                        raise StopRequested("エラーが続くので停止します（logs/bot.log を確認してください）")
                    try:
                        self.hid.release_all()
                    except Exception:
                        pass
                    time.sleep(10)
                    need_locate = True
                    continue
                if self.retry_spot:
                    self.retry_spot = False
                    continue  # 近づけなかった地点へもう一度（pos はそのまま）
                self.spot_retry = 0
                if self.items and self.items.target_gained != gained_before:
                    self.log_stats()  # 目標アイテムが増えたらペースを更新して表示
                    if self.items.goal_reached:
                        raise StopRequested(f"{self.items.target} が目標の {self.items.goal} 個に到達しました！")
                if went_battle:
                    if max_battles and self.stats["battles"] >= max_battles:
                        raise StopRequested(f"戦闘回数 {max_battles} に到達")
                    # 戦うとこの世界のほかの他国マスターも消えるので、次は home（さいごのカギの世界）へ
                    self.pos = self.home_index
                else:
                    self.pos += 1
                self.pos %= len(self.route)
                if self.pos == 0:
                    self.stats["loops"] += 1
                    if self.stats["loops"] % 10 == 0:
                        self.log_stats()
        except (StopRequested, KeyboardInterrupt) as e:
            log.info("停止: %s", e or "Ctrl+C")
            self._state(f"停止（{e or 'Ctrl+C'}）")
        finally:
            keep_pc_awake(False)
            self.hid.release_all()
            self.log_stats()
            self.cap.close()
            if self.show:
                cv2.destroyAllWindows()

    def totals(self):
        """今回の時間と、これまでの合計（progress.json ＋ 今回）。"""
        s = self.stats
        h = (time.time() - s["start"] - s["paused"]) / 3600  # 一時停止中の時間は除く
        b = self.progress_base
        tot = {k: b.get(k, 0) + s[k] for k in ("loops", "rula", "found", "talks", "battles")}
        tot["hours"] = b.get("hours", 0.0) + h
        tot["target_gained"] = b.get("target_gained", 0) + (self.items.target_gained if self.items else 0)
        seen = {sp: dict(c) for sp, c in b.get("seen", {}).items()}
        for sp, c in self.seen.items():
            for k, v in c.items():
                seen.setdefault(sp, {})[k] = seen.get(sp, {}).get(k, 0) + v
        tot["seen"] = seen
        tot["session_hours"] = h
        return tot

    def log_stats(self):
        s = self.stats
        tot = self.totals()
        h = tot.pop("session_hours")
        log.info("統計 今回 %.2fh: 周回%d ルーラ%d 発見%d（バニー以外の人で見送り%d）会話%d 戦闘%d 近づけなかった%d（やり直し%d）復帰%d",
                 h, s["loops"], s["rula"], s["found"], s["other_npc"], s["talks"], s["battles"], s["approach_fail"],
                 s["retries"], s["recoveries"])
        for spot, c in self.seen.items():
            log.info("統計 %s にいた人（今回）: %s", spot, "  ".join(f"{k}:{v}" for k, v in c.items()))
        if self.items and self.items.others:
            log.info("統計 証以外（学者に話しかけた）: %s", "  ".join(f"{k}:{v}" for k, v in self.items.others.items()))
        try:
            with open(self.progress_path, "w", encoding="utf-8") as f:
                json.dump(tot, f, ensure_ascii=False, indent=2)
        except OSError as e:
            log.warning("progress.json を保存できません: %s", e)
        log.info("統計 累計 %.2fh: 周回%d 発見%d 戦闘%d",
                 tot["hours"], tot["loops"], tot["found"], tot["battles"])
        if self.items:
            it = self.items
            left = max(0, it.goal - it.owned)
            g = tot["target_gained"]
            if g and tot["hours"] > 0:
                rate = g / tot["hours"]
                eta = left / rate
                pace = (f"{rate:.2f}個/時（戦闘 {tot['battles'] / g:.1f} 回に 1 個）"
                        f" → あと約 {eta:.0f} 時間（{eta / 24:.1f} 日）")
            else:
                pace = "ペースは 1 個目が取れたら計算します"
            log.info("統計 %s: 所持 %d/%d（残り %d）今回 +%d / 累計 +%d  %s",
                     it.target, it.owned, it.goal, left, it.target_gained, g, pace)
            log.info("証（ボットで入手した分）: %s", it.summary())
