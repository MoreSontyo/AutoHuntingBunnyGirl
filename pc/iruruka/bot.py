"""イルルカSP バニーガール周回ボット本体（状態機械）。

ループ:  フィールド確認 → ルーラ（座標タップ列） → 到着 → バニー探索
         ├ 見つからない → ルーラへ戻る
         └ 見つかった   → スティックで追跡 → 接触して戦闘 → 戦闘終了 → ルーラへ戻る
すべての遷移は「画面の目印（アンカー）が出るまで待つ・タイムアウト付き」で判定する。
想定外の画面が続いたら復帰手順を実行し、それでも戻らなければ安全のため停止する。
"""
import logging
import math
import os
import time

import cv2

from .capture import Capture
from .config import resolve
from .hid_client import HidClient
from .vision import Anchor, Confirmer, SpriteDetector, draw_detections

log = logging.getLogger("bot")


class StepTimeout(Exception):
    pass


class StopRequested(Exception):
    pass


class Bot:
    def __init__(self, cfg, dry_run=False, show=False):
        self.cfg = cfg
        self.show = show
        self.dry = dry_run
        R = lambda p: resolve(cfg, p)
        self.cap = Capture(cfg["capture"])
        self.hid = HidClient(cfg["hid"], dry_run=dry_run)
        self.anchors = {k: Anchor(k, v, R) for k, v in cfg["anchors"].items() if not k.startswith("_")}
        self.detector = SpriteDetector(cfg["search"], R)
        self.enemy = None
        ec = cfg.get("battle", {}).get("enemy_check")
        if ec and ec.get("enabled", True):
            self.enemy = SpriteDetector(ec, R)
        self.log_dir = R(cfg.get("log_dir", "logs"))
        os.makedirs(os.path.join(self.log_dir, "detections"), exist_ok=True)
        os.makedirs(os.path.join(self.log_dir, "near_miss"), exist_ok=True)
        os.makedirs(os.path.join(self.log_dir, "errors"), exist_ok=True)
        self.stop_file = R(cfg.get("stop_file", "STOP"))
        self.seq = None
        self.last_near_save = 0.0
        self.stats = dict(rula=0, found=0, battles=0, flee=0, recoveries=0, start=time.time())

    # ---------------- 基本 ----------------
    def frame(self):
        self.seq, f = self.cap.read(after_seq=self.seq)
        if os.path.exists(self.stop_file):
            raise StopRequested("STOP ファイルを検出")
        return f

    def present(self, frame):
        return {k for k, a in self.anchors.items() if a.check(frame)}

    def wait_anchor(self, names, timeout, poll=0.05):
        names = [names] if isinstance(names, str) else list(names)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            f = self.frame()
            for n in names:
                if self.anchors[n].check(f):
                    return n
            self._show(f)
            time.sleep(poll)
        return None

    def _show(self, frame, dets=(), region=None, text=""):
        if not self.show:
            return
        img = draw_detections(frame, dets, region)
        st = self.stats
        line = f"{text}  rula={st['rula']} found={st['found']} battles={st['battles']} flee={st['flee']}"
        cv2.putText(img, line, (20, 40), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 255, 255), 2)
        s = self.cfg.get("display_scale", 0.5)
        cv2.imshow("iruruka-bot", cv2.resize(img, None, fx=s, fy=s))
        if cv2.waitKey(1) & 0xFF == ord("q"):
            raise StopRequested("q キー")

    def save(self, sub, frame, dets=(), tag=""):
        name = time.strftime("%Y%m%d_%H%M%S") + (f"_{tag}" if tag else "") + ".png"
        path = os.path.join(self.log_dir, sub, name)
        cv2.imwrite(path, draw_detections(frame, dets, self.detector.region) if dets else frame)
        return path

    def run_actions(self, actions, label=""):
        for i, a in enumerate(actions):
            if "tap" in a:
                self.hid.tap(*a["tap"])
            if "swipe" in a:
                x0, y0, x1, y1 = a["swipe"]
                self.hid.swipe(x0, y0, x1, y1, a.get("duration", 0.3))
            if "sleep" in a:
                time.sleep(a["sleep"])
            if "wait" in a:
                got = self.wait_anchor(a["wait"], a.get("timeout", 10))
                if got is None:
                    raise StepTimeout(f"{label}[{i}] '{a.get('_note', '')}' で {a['wait']} が出ない")
                if a.get("settle"):
                    time.sleep(a["settle"])

    # ---------------- 各状態 ----------------
    def ensure_field(self):
        if self.wait_anchor("field", self.cfg.get("field_check_timeout", 3)):
            return
        rc = self.cfg.get("recovery", {})
        for n in range(rc.get("max_attempts", 3)):
            self.stats["recoveries"] += 1
            f = self.frame()
            p = self.save("errors", f, tag=f"recover{n}")
            log.warning("フィールドに戻れていません。復帰 %d 回目（画面: %s, 判定: %s）", n + 1, p, self.present(f))
            if "battle_command" in self.present(f):
                self.battle()
            else:
                self.run_actions(rc.get("actions", []), "recovery")
            if self.wait_anchor("field", rc.get("wait", 8)):
                return
        raise StopRequested("復帰できないため安全停止します（logs/errors を確認してください）")

    def rula(self):
        self.run_actions(self.cfg["rula_sequence"], "rula")
        self.stats["rula"] += 1

    def search(self):
        sc = self.cfg["search"]
        conf = Confirmer(sc.get("confirm_frames", 3), sc.get("confirm_window", 5))
        deadline = time.monotonic() + sc.get("duration", 3.0)
        last, best_all = None, 0.0
        while time.monotonic() < deadline:
            f = self.frame()
            dets, best = self.detector.detect(f)
            best_all = max(best_all, best)
            if dets:
                last = (f, dets)
            self._show(f, dets, self.detector.region, "SEARCH")
            if conf.push(bool(dets)):
                self.stats["found"] += 1
                p = self.save("detections", f, dets, f"{dets[0].score:.2f}")
                log.info("バニーガール発見 score=%.3f (%d 個) -> %s", dets[0].score, len(dets), p)
                return dets
        # 閾値には届かないが惜しい画面は保存（閾値調整用）
        near = sc.get("near_miss_margin", 0.08)
        min_thr = min(t.threshold for t in self.detector.templates)
        if best_all >= min_thr - near and time.time() - self.last_near_save > 30:
            self.last_near_save = time.time()
            self.save("near_miss", self.frame(), tag=f"{best_all:.2f}")
        if last:
            log.info("単発検出のみ（未確定） best=%.3f", best_all)
        return None

    def approach(self, dets):
        ac = self.cfg["approach"]
        px, py = ac["player_pos"]
        cx, cy = ac["stick_center"]
        r = ac.get("stick_radius", 120)
        target = dets[0]
        lost, pressed = 0, False
        deadline = time.monotonic() + ac.get("timeout", 20)
        try:
            while time.monotonic() < deadline:
                f = self.frame()
                here = self.present(f)
                if "battle_command" in here:
                    return "battle"
                if "field" not in here:
                    # エンカウント演出中など: スティックを離して戦闘画面かフィールド復帰を待つ
                    if pressed:
                        self.hid.release()
                        pressed = False
                    got = self.wait_anchor(["battle_command", "field"], ac.get("encounter_wait", 12))
                    if got == "battle_command":
                        return "battle"
                    if got is None:
                        return "unknown"
                    continue
                found, _ = self.detector.detect(f)
                self._show(f, found, self.detector.region, "APPROACH")
                if found:
                    lost = 0
                    target = min(found, key=lambda d: (d.x - target.x) ** 2 + (d.y - target.y) ** 2)
                else:
                    lost += 1
                    if lost > ac.get("lost_frames", 10):
                        return "lost"
                vx, vy = target.x - px, target.y - py
                n = math.hypot(vx, vy) or 1.0
                tx, ty = cx + vx / n * r, cy + vy / n * r
                if not pressed:
                    self.hid.press_at(cx, cy)
                    pressed = True
                self.hid.move_held(tx, ty)
                time.sleep(ac.get("steer_interval", 0.08))
            return "timeout"
        finally:
            if pressed:
                self.hid.release()

    def battle(self):
        bc = self.cfg["battle"]
        deadline = time.monotonic() + bc.get("timeout", 240)
        checked = False
        fleeing = False
        while time.monotonic() < deadline:
            f = self.frame()
            here = self.present(f)
            self._show(f, text="BATTLE")
            if "field" in here:
                return True
            if "battle_command" in here:
                if fleeing:  # 逃げ失敗 → もう一度にげる
                    self.run_actions(bc.get("flee_actions", []), "flee")
                    continue
                if self.enemy and not checked:
                    checked = True
                    dets, best = self.enemy.detect(f)
                    if not dets:
                        log.info("戦闘相手がバニーガールではない（best=%.3f）→ にげる", best)
                        self.stats["flee"] += 1
                        fleeing = True
                        self.run_actions(bc.get("flee_actions", []), "flee")
                        continue
                    self.stats["battles"] += 1
                    log.info("バニーガールと戦闘開始 score=%.3f", dets[0].score)
                elif not checked:
                    checked = True
                    self.stats["battles"] += 1
                self.run_actions(bc.get("command_actions", []), "battle")
            else:
                adv = bc.get("advance_tap")
                if adv:  # メッセージ送り
                    self.hid.tap(*adv)
                time.sleep(bc.get("advance_interval", 0.6))
        raise StepTimeout("戦闘が終わらない")

    # ---------------- メインループ ----------------
    def run(self):
        max_battles = self.cfg.get("loop", {}).get("max_battles", 0)
        log.info("開始（dry_run=%s）。停止は Ctrl+C / q キー / STOP ファイル", self.dry)
        try:
            while True:
                try:
                    self.ensure_field()
                    self.rula()
                    dets = self.search()
                    if not dets:
                        continue
                    res = self.approach(dets)
                    log.info("追跡結果: %s", res)
                    if res == "battle":
                        self.battle()
                        if max_battles and self.stats["battles"] >= max_battles:
                            raise StopRequested(f"戦闘回数 {max_battles} に到達")
                except StepTimeout as e:
                    f = self.frame()
                    log.warning("タイムアウト: %s（画面: %s）", e, self.save("errors", f, tag="timeout"))
                if self.stats["rula"] % 20 == 0:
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
        log.info("統計 %.2fh: ルーラ%d 発見%d 戦闘%d 逃走%d 復帰%d",
                 h, s["rula"], s["found"], s["battles"], s["flee"], s["recoveries"])
