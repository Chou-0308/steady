"""실시간 프리뷰: 고른 구간을 작은 해상도로 빠르게 렌더링해 두고, 강도를 바꾸면 바로 바꿔 보여 준다.

실제 보정 엔진(Gyroflow)으로 만들고, 확대율은 클립 전체를 계산한 값으로 고정한다. 그래서 구간만 잘라도
최종 결과와 같은 움직임·같은 크기로 나온다. '보정 전'은 엔진을 거치지 않은 원본 그대로다.
지금 강도를 가장 먼저 만들고, 나머지 강도는 뒤에서 미리 만들어 두어 슬라이더를 움직이면 즉시 바뀐다.
"""
import copy
import hashlib
import os
import shutil
import tempfile
import threading

from . import engine
from .plan import LEVELS, make_plan

PREVIEW_WIDTH = 640


def cache_dir():
    d = os.path.join(tempfile.gettempdir(), "steady_preview")
    os.makedirs(d, exist_ok=True)
    return d


def clear_cache():
    shutil.rmtree(cache_dir(), ignore_errors=True)


def _key(*parts):
    return hashlib.md5("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:16]


def _shrink(plan, start_s, seconds, path):
    p = copy.deepcopy(plan)
    p["preset"]["trim_ranges_ms"] = [[int(start_s * 1000), int((start_s + seconds) * 1000)]]
    w, h = p["out_w"], p["out_h"]
    scale = min(1.0, float(PREVIEW_WIDTH) / max(w, h))
    p["out_w"], p["out_h"] = int(w * scale) // 2 * 2, int(h * scale) // 2 * 2
    p["codec"], p["preview"], p["output_path"] = "h264", True, path
    return p


def before_task(plan, start_s, seconds):
    key = _key("before", plan["source"], start_s, seconds, plan["out_w"], plan["out_h"])
    return key, _shrink(plan, start_s, seconds, os.path.join(cache_dir(), key + ".mp4"))


def write_original(plan, start_s, seconds, holder):
    """원본 구간을 줄이기만 해서 저장. 엔진으로 만들면 카메라 손떨림 보정까지 풀려 원본보다 더 흔들려 보인다."""
    import cv2
    cap = cv2.VideoCapture(plan["source"])
    out, done = None, False
    part = "{}.{}.mp4".format(plan["output_path"], threading.get_ident())  # 다 만든 뒤에만 제 이름으로 바꿈
    try:
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(round(start_s * fps)))
        w, h = plan["out_w"], plan["out_h"]
        n = 0
        for _ in range(int(round(seconds * fps))):
            if holder.get("cancelled"):
                return False
            ok, frame = cap.read()
            if not ok:
                break
            if out is None:
                out = cv2.VideoWriter(part, cv2.VideoWriter_fourcc(*"mp4v"), fps, (w, h))
                if not out.isOpened():
                    return False
            out.write(_fit(cv2, frame, w, h))
            n += 1
        done = n > 0
    finally:
        cap.release()
        if out is not None:
            out.release()
            if done:
                os.replace(part, plan["output_path"])
            elif os.path.exists(part):
                os.remove(part)
    return done


def _fit(cv2, frame, w, h):
    """화면비가 다르면 가운데를 잘라 맞춤."""
    fh, fw = frame.shape[:2]
    if fw * h > fh * w:
        cw = int(round(fh * w / float(h)))
        x = (fw - cw) // 2
        frame = frame[:, x:x + cw]
    elif fw * h < fh * w:
        ch = int(round(fw * h / float(w)))
        y = (fh - ch) // 2
        frame = frame[y:y + ch]
    return cv2.resize(frame, (w, h), interpolation=cv2.INTER_AREA)


def after_task(info, base_plan, level, opts, start_s, seconds):
    plan = make_plan(info, level, opts["output"], "h264", opts["horizon"], None)
    if base_plan.get("analysis"):  # 자이로 없는 영상: 샷 분석 결과(고정 샷 제외) 그대로 사용
        from .shots import smoothness_keyframes
        plan["preset"]["keyframes"] = smoothness_keyframes(base_plan["analysis"], LEVELS[level]["smoothness"])
    key = _key("after", info["path"], start_s, seconds, level, opts["output"], opts["horizon"])
    p = _shrink(plan, start_s, seconds, os.path.join(cache_dir(), key + ".mp4"))
    p["zoom_key"], p["full_plan"] = zoom_key(info["path"], level, opts), plan
    return key, p


def zoom_key(path, level, opts):
    return (path, level, opts["output"], bool(opts["horizon"]))


class PreviewManager:
    """프리뷰 렌더링 대기열. 새 요청이 오면 이전 작업은 취소하고, 이미 만든 결과는 다시 쓰지 않는다."""

    def __init__(self, get_exe, on_ready, on_state, on_zoom=lambda key, zoom: None):
        self.on_zoom = on_zoom          # (zoom_key, 확대율)
        self.zooms = {}                 # zoom_key -> 확대율 (클립 전체)
        self.current = None             # 진행 중인 요청 (같은 요청이 또 오면 다시 시작하지 않음)
        self.get_exe = get_exe          # () -> Gyroflow 경로 또는 None
        self.on_ready = on_ready        # (kind, level, key, path) : kind = 'before' | 'after'
        self.on_state = on_state        # (text, ready_levels set, busy bool)
        self.cache = {}                 # key -> path
        self.lock = threading.Lock()
        self.gen = 0
        self.holder = None
        self.thread = None

    def ready_path(self, key):
        p = self.cache.get(key)
        return p if p and os.path.isfile(p) else None

    def request(self, info, base_plan, opts, start_s, seconds, current_level):
        """현재 강도 → 보정 전 → 나머지 강도 순서로 만든다."""
        tasks = []
        bkey, bplan = before_task(base_plan, start_s, seconds)
        akeys = {}
        order = [current_level] + [l for l in sorted(LEVELS, key=lambda l: abs(l - current_level)) if l != current_level]
        for lv in order:
            akeys[lv] = after_task(info, base_plan, lv, opts, start_s, seconds)
        tasks.append(("after", current_level) + akeys[current_level])
        tasks.append(("before", None, bkey, bplan))
        tasks += [("after", lv) + akeys[lv] for lv in order[1:]]
        keys = {lv: k for lv, (k, _) in akeys.items()}
        same = (bkey, current_level, tuple(sorted(keys.items())))
        with self.lock:
            if same == self.current and self.thread is not None and self.thread.is_alive():
                return keys, bkey
            self.current = same
            self.gen += 1
            gen = self.gen
            if self.holder:
                engine.cancel(self.holder)
            self.holder = {}
            holder = self.holder
        # 이미 만들어 둔 것은 바로 알림
        for kind, lv, key, _ in tasks:
            if self.ready_path(key):
                self.on_ready(kind, lv, key, self.cache[key])
        todo = [t for t in tasks if not self.ready_path(t[2])]
        self._report(akeys, busy=bool(todo))
        if todo:
            self.thread = threading.Thread(target=self._run, args=(gen, holder, todo, akeys, start_s, seconds), daemon=True)
            self.thread.start()
        return keys, bkey

    def _report(self, akeys, busy, text=None):
        ready = {lv for lv, (k, _) in akeys.items() if self.ready_path(k)}
        if text is None:
            text = "프리뷰 준비 완료" if not busy else "프리뷰 만드는 중…"
        self.on_state(text, ready, busy)

    def _lock_zoom(self, exe, plan, holder):
        """클립 전체를 먼저 계산해 프리뷰의 확대율을 최종본과 같게 고정한다."""
        if plan["mode"] != "gyro":
            return
        zk = plan["zoom_key"]
        if zk not in self.zooms:
            z = engine.measure_zoom(exe, plan["full_plan"], holder)
            if not z:
                return
            self.zooms[zk] = z
        self.on_zoom(zk, self.zooms[zk])
        plan["preset"]["stabilization"].update(fixed_zoom=True, max_zoom=100.0 * self.zooms[zk], max_zoom_iterations=0)

    def _run(self, gen, holder, todo, akeys, start_s, seconds):
        exe = self.get_exe()
        if not exe:
            self._report(akeys, False, "보정 엔진을 찾지 못했습니다.")
            return
        failed = None
        for i, (kind, lv, key, plan) in enumerate(todo):
            if gen != self.gen or holder.get("cancelled"):
                return
            label = "보정 전" if kind == "before" else "{}단계".format(lv)
            self._report(akeys, True, "프리뷰 만드는 중… {} ({}/{})".format(label, i + 1, len(todo)))
            if os.path.exists(plan["output_path"]):
                os.remove(plan["output_path"])
            if kind == "before":
                r = {"ok": write_original(plan, start_s, seconds, holder)}
            else:
                self._lock_zoom(exe, plan, holder)
                r = {"ok": False} if holder.get("cancelled") else engine.render(exe, plan, holder=holder, log=lambda m: None)
            if gen != self.gen or holder.get("cancelled"):
                return
            if r["ok"]:
                self.cache[key] = plan["output_path"]
                self.on_ready(kind, lv, key, plan["output_path"])
            else:
                failed = "{} 프리뷰를 만들지 못했습니다. {}".format(label, r.get("reason", "")).strip()
                self._report(akeys, True, failed)
        if gen == self.gen:
            self._report(akeys, False, failed)

    def stop(self):
        with self.lock:
            self.gen += 1
            self.current = None
            if self.holder:
                engine.cancel(self.holder)
