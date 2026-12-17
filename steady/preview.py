"""실시간 프리뷰: 고른 구간을 작은 해상도로 빠르게 렌더링해 두고, 강도를 바꾸면 바로 바꿔 보여 준다.

실제 보정 엔진(Gyroflow)으로 만들기 때문에 최종 결과와 똑같은 움직임이 나온다.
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
    p = _shrink(plan, start_s, seconds, os.path.join(cache_dir(), key + ".mp4"))
    p["preset"] = {"version": 2, "trim_ranges_ms": p["preset"]["trim_ranges_ms"],
                   "stabilization": {"method": "No smoothing", "adaptive_zoom_window": 0,
                                     "lens_correction_amount": 0.0}}
    return key, p


def after_task(info, base_plan, level, opts, start_s, seconds):
    plan = make_plan(info, level, opts["output"], "h264", opts["horizon"], None)
    if base_plan.get("analysis"):  # 자이로 없는 영상: 샷 분석 결과(고정 샷 제외) 그대로 사용
        from .shots import smoothness_keyframes
        plan["preset"]["keyframes"] = smoothness_keyframes(base_plan["analysis"], LEVELS[level]["smoothness"])
    key = _key("after", info["path"], start_s, seconds, level, opts["output"], opts["horizon"], plan["max_zoom"])
    return key, _shrink(plan, start_s, seconds, os.path.join(cache_dir(), key + ".mp4"))


class PreviewManager:
    """프리뷰 렌더링 대기열. 새 요청이 오면 이전 작업은 취소하고, 이미 만든 결과는 다시 쓰지 않는다."""

    def __init__(self, get_exe, on_ready, on_state):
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
        with self.lock:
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
            self.thread = threading.Thread(target=self._run, args=(gen, holder, todo, akeys), daemon=True)
            self.thread.start()
        return {lv: k for lv, (k, _) in akeys.items()}, bkey

    def _report(self, akeys, busy, text=None):
        ready = {lv for lv, (k, _) in akeys.items() if self.ready_path(k)}
        if text is None:
            text = "프리뷰 준비 완료" if not busy else "프리뷰 만드는 중…"
        self.on_state(text, ready, busy)

    def _run(self, gen, holder, todo, akeys):
        exe = self.get_exe()
        if not exe:
            self._report(akeys, False, "보정 엔진을 찾지 못했습니다.")
            return
        for i, (kind, lv, key, plan) in enumerate(todo):
            if gen != self.gen or holder.get("cancelled"):
                return
            label = "보정 전" if kind == "before" else "{}단계".format(lv)
            self._report(akeys, True, "프리뷰 만드는 중… {} ({}/{})".format(label, i + 1, len(todo)))
            if os.path.exists(plan["output_path"]):
                os.remove(plan["output_path"])
            r = engine.render(exe, plan, holder=holder, log=lambda m: None)
            if gen != self.gen or holder.get("cancelled"):
                return
            if r["ok"]:
                self.cache[key] = plan["output_path"]
                self.on_ready(kind, lv, key, plan["output_path"])
            else:
                self._report(akeys, True, "{} 프리뷰를 만들지 못했습니다.".format(label))
        if gen == self.gen:
            self._report(akeys, False)

    def stop(self):
        with self.lock:
            self.gen += 1
            if self.holder:
                engine.cancel(self.holder)
