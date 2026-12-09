"""イルルカSP バニーガール周回ボット本体（巡回ルート方式）。

ルート（config の "route"。既定はさいごのカギの世界から始める）:
    ルーラ → てんくうのカギの世界
    ルーラ → 死者の城   → 左を向く → バニーガール判定
    ルーラ → 風の塔     → 木の下のバニーガール判定
    ルーラ → さいごのカギの世界 → 先頭に戻る
バニーガールを見つけたら:
    スティックで近づく → 話しかけアイコンが出たらスティック中央をタップ
    → 会話（はい）→ 戦う → 結果 → 会話を送る → フィールドに戻ったら home の地点（さいごのカギ）へ

画面は「アンカー（固定UIの部分画像）」で判定する:
    battle_command > yesno > message > rula_list > field の優先順。
    field だけが見えている状態を「フィールド（操作できる）」とみなす。
想定外の画面が続いたら復帰操作をして、それでも戻らなければ安全のため停止する。
"""
import logging
import math
import os
import time

import cv2

from .capture import Capture
from .config import resolve
from .hid_client import HidClient
from .vision import Anchor, Confirmer, SpriteDetector, Tracker, draw_detections

log = logging.getLogger("bot")

# 判定の優先順（上ほど優先）
SCREEN_ORDER = ("battle_command", "yesno", "message", "rula_list", "field")


class StepTimeout(Exception):
    pass


class StopRequested(Exception):
    pass


class Bot:
    def __init__(self, cfg, dry_run=False, show=False, start=0, max_steps=0, shots=False):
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
        self.searches = {k: SpriteDetector(v, R) for k, v in cfg["searches"].items() if not k.startswith("_")}
        self.route = [s for s in cfg["route"] if isinstance(s, dict) and "rula" in s]
        self.home_index = next((i for i, s in enumerate(self.route) if s.get("home")), len(self.route) - 1)
        self.pos = start % len(self.route)
        self.log_dir = R(cfg.get("log_dir", "logs"))
        for sub in ("detections", "near_miss", "errors", "views"):
            os.makedirs(os.path.join(self.log_dir, sub), exist_ok=True)
        self.stop_file = R(cfg.get("stop_file", "STOP"))
        self.seq = None
        self.last_near_save = 0.0
        self.stats = dict(loops=0, rula=0, found=0, talks=0, battles=0, recoveries=0, start=time.time())

    # ---------------- 基本 ----------------
    def frame(self):
        self.seq, f = self.cap.read(after_seq=self.seq)
        if os.path.exists(self.stop_file):
            raise StopRequested("STOP ファイルを検出")
        return f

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
        if cv2.waitKey(1) & 0xFF == ord("q"):
            raise StopRequested("q キー")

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

    def turn_camera(self, t):
        """カメラボタンを中心から dx だけドラッグして少しずつ回し、景色 view が一致したら止める。
        このゲームはカメラ操作が反転: 左を向くには右（dx > 0）へドラッグする。"""
        cx, cy = self.ui["camera_button"]
        v = self.views[t["view"]]
        dx = t.get("dx", 60)
        best, prev = -1.0, -1.0
        hist = []
        for i in range(t.get("max_steps", 12)):
            f = self.frame()
            s = v.score(f)
            hist.append(round(s, 2))
            self._show(f, text=f"TURN {t['view']} {s:.2f}")
            if s >= v.tpl.threshold:
                log.info("カメラ回転 OK（%d 回, %s=%.2f）推移=%s", i, t["view"], s, hist)
                return True
            if best >= 0.35 and s < prev - 0.1:
                # 一致する向きを通り過ぎた → 1 回分戻す
                self._drag_camera(cx, cy, -dx, t.get("hold", 0.12) * 0.5)
                time.sleep(t.get("pause", 0.5))
                s = v.score(self.frame())
                log.info("カメラ回転: 通り過ぎたので 1 回戻した（%s=%.2f）推移=%s", t["view"], s, hist)
                return s >= v.tpl.threshold
            best, prev = max(best, s), s
            # 目標に近づいたら（しきい値の 7 割以上）半分の長さで細かく回す
            hold = t.get("hold", 0.12) * (0.5 if s >= v.tpl.threshold * 0.7 else 1.0)
            self._drag_camera(cx, cy, dx, hold)
            time.sleep(t.get("pause", 0.5))
        log.warning("カメラ回転: %s に合わない（best=%.2f）推移=%s", t["view"], best, hist)
        return False

    def _drag_camera(self, cx, cy, dx, hold):
        self.hid.press_at(cx, cy)
        for k in range(1, 6):
            self.hid.move_held(cx + dx * k / 5, cy)
            time.sleep(0.02)
        time.sleep(hold)
        self.hid.release()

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
            self.hid.tap(*ui["rula_button"])
            got, _ = self.wait_screen("rula_list", 4, text="RULA")
            if not got:
                log.warning("ルーラの一覧が開かない（%d 回目）", attempt + 1)
                continue
            time.sleep(0.3)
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
        best_all, best_frame = 0.0, None
        while time.monotonic() < deadline:
            f = self.frame()
            if self.screen(f) != "field":
                continue
            dets, best = det.detect(f)
            if best > best_all:
                best_all, best_frame = best, f
            self._show(f, dets, det.region, f"SEARCH {key} {best:.2f}")
            if conf.push(bool(dets)):
                self.stats["found"] += 1
                p = self.save("detections", f, dets, det.region, f"{key}_{dets[0].score:.2f}")
                log.info("バニーガール発見 @%s score=%.3f pos=(%.0f,%.0f) -> %s",
                         step["name"], dets[0].score, dets[0].x, dets[0].y, p)
                return dets[0]
        # 閾値には届かないが惜しい画面は保存（テンプレート追加・閾値調整用）
        near = sc.get("near_miss_margin", 0.15)
        if best_frame is not None and best_all >= det.min_threshold - near and time.time() - self.last_near_save > 10:
            self.last_near_save = time.time()
            self.save("near_miss", best_frame, region=det.region, tag=f"{key}_{best_all:.2f}")
        log.info("%s: いない（best=%.2f）", step["name"], best_all)
        return None

    def approach_and_talk(self, target, key):
        """スティックを短く倒して近づく → 離して確認、を繰り返す。話しかけアイコンが出たら中央タップ。"""
        ac = self.cfg["approach"]
        ui = self.ui
        px, py = ac["player_pos"]
        cx, cy = ui["stick_center"]
        r = ui.get("stick_radius", 100)
        tracker = Tracker(ac.get("track_margin", 90), ac.get("track_min", 0.45))
        f = self.frame()
        tracker.init(f, target)
        det = self.searches[key]
        lost = 0
        for n in range(ac.get("max_pulses", 30)):
            f = self.frame()
            s = self.screen(f)
            if self.anchors["talk"].check(f):
                log.info("話しかけアイコン → タップ（%d 歩目）", n)
                self.hid.tap(cx, cy)
                self.stats["talks"] += 1
                return "talk"
            if s != "field":
                log.info("接近中に画面が変化: %s", s)
                return "interrupted"
            box = tracker.update(f)
            if box is None:
                dets, _ = det.detect(f)
                if dets:
                    box = min(dets, key=lambda d: (d.x - tracker.x) ** 2 + (d.y - tracker.y) ** 2)
                    tracker.init(f, box)
                    box = (box.x, box.y)
            if box is None:
                lost += 1
                if lost > ac.get("lost_pulses", 4):
                    self.save("errors", f, tag="lost")
                    return "lost"
                tx, ty = tracker.x, tracker.y  # 最後に見えた方向へ進み続ける
            else:
                lost = 0
                tx, ty = box
            self._show(f, text=f"APPROACH -> ({tx:.0f},{ty:.0f})")
            vx, vy = tx - px, ty - py
            d = math.hypot(vx, vy) or 1.0
            pulse = ac.get("pulse", 0.35) if d > ac.get("near_dist", 90) else ac.get("pulse_near", 0.15)
            self.hid.press_at(cx, cy)
            self.hid.move_held(cx + vx / d * r, cy + vy / d * r)
            time.sleep(pulse)
            self.hid.release()
            time.sleep(ac.get("pause", 0.3))
        return "timeout"

    # ---------------- メインループ ----------------
    def run_step(self, step):
        f = self.rula(step)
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
        res = self.approach_and_talk(target, step["search"])
        log.info("接近結果: %s", res)
        if res in ("talk", "interrupted"):
            fought = self.resolve_to_field(text="TALK/BATTLE", expect_battle=True)
            log.info("会話・戦闘終了（戦闘あり=%s）", fought)
            return fought or res == "talk"
        return False

    def run(self):
        max_battles = self.cfg.get("loop", {}).get("max_battles", 0)
        log.info("開始（dry_run=%s）。最初の行き先: %s。停止は Ctrl+C / q キー / STOP ファイル",
                 self.dry, self.route[self.pos]["name"])
        steps = 0
        try:
            while True:
                if self.max_steps and steps >= self.max_steps:
                    raise StopRequested(f"{self.max_steps} 回ルーラしたので終了")
                steps += 1
                step = self.route[self.pos]
                try:
                    went_battle = self.run_step(step)
                except StepTimeout as e:
                    f = self.frame()
                    log.warning("タイムアウト: %s（画面: %s）", e, self.save("errors", f, tag="timeout"))
                    went_battle = False
                if went_battle:
                    if max_battles and self.stats["battles"] >= max_battles:
                        raise StopRequested(f"戦闘回数 {max_battles} に到達")
                    self.pos = self.home_index  # 次は home（さいごのカギの世界）へ
                else:
                    self.pos += 1
                self.pos %= len(self.route)
                if self.pos == 0:
                    self.stats["loops"] += 1
                    if self.stats["loops"] % 10 == 0:
                        self.log_stats()
        except (StopRequested, KeyboardInterrupt) as e:
            log.info("停止: %s", e or "Ctrl+C")
        finally:
            self.hid.release_all()
            self.log_stats()
            self.cap.close()
            if self.show:
                cv2.destroyAllWindows()

    def log_stats(self):
        s = self.stats
        h = (time.time() - s["start"]) / 3600
        log.info("統計 %.2fh: 周回%d ルーラ%d 発見%d 会話%d 戦闘%d 復帰%d",
                 h, s["loops"], s["rula"], s["found"], s["talks"], s["battles"], s["recoveries"])
