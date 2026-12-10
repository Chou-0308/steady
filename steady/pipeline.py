"""판별 → 계획 → (자이로 없으면) 샷 분석까지 한 번에. 명령줄과 앱 화면이 함께 쓴다."""
import copy
import os
import tempfile

from .plan import LEVELS, probe, make_plan


def shot_analysis(plan, level, on_progress=None):
    """자이로 없는 영상: 컷을 나누고 고정 샷은 보정 강도 0 (울렁거림 방지)."""
    try:
        from .shots import analyze, smoothness_keyframes
    except ImportError:
        plan["warnings"].append("영상 분석 도구가 없어 샷 분석을 건너뜀 (고정 샷도 보정됨)")
        return
    try:
        an = analyze(plan["source"], on_progress=on_progress)
    except Exception as e:
        plan["warnings"].append("샷 분석 실패 ({}) → 전체를 같은 강도로 보정".format(e))
        return
    shots = an["shots"]
    static = [s for s in shots if s["static"]]
    plan["analysis"] = an
    plan["preset"]["keyframes"] = smoothness_keyframes(an, LEVELS[level]["smoothness"])
    plan["shots"] = {"total": len(shots), "static": len(static)}
    if len(shots) >= 3:
        plan["warnings"].append("편집된 영상으로 보임 (컷 {}개): 자막·그래픽도 화면과 함께 움직입니다. "
                                "촬영 원본을 먼저 보정한 뒤 편집하는 것을 권장".format(len(shots) - 1))
    if static:
        plan["warnings"].append("고정 샷 {}개는 보정하지 않고 원본 그대로 둠 (사람 움직임 때문에 울렁이는 현상 방지)".format(len(static)))


def prepare(path, level=3, output="fhd", codec="h264", horizon=False, out_dir=None, on_progress=None, info=None):
    info = info or probe(path)
    plan = make_plan(info, level, output, codec, horizon, out_dir)
    if plan["mode"] == "optical":
        shot_analysis(plan, level, on_progress)
    return info, plan


def replan(info, old_plan, level, output, codec, horizon, out_dir=None):
    """옵션만 바뀐 경우: 판별·샷 분석은 다시 하지 않고 계획만 새로 만든다."""
    plan = make_plan(info, level, output, codec, horizon, out_dir)
    an = old_plan.get("analysis") if old_plan else None
    if plan["mode"] == "optical" and an:
        from .shots import smoothness_keyframes
        plan["analysis"] = an
        plan["preset"]["keyframes"] = smoothness_keyframes(an, LEVELS[level]["smoothness"])
        plan["shots"] = old_plan.get("shots")
        plan["warnings"] += [w for w in old_plan["warnings"] if w.startswith(("편집된 영상", "고정 샷", "샷 분석", "영상 분석 도구"))]
    return plan


def preview_plan(plan, start_s, seconds=3.0, width=960):
    """미리보기용: 앞뒤를 잘라 짧게, 작은 해상도로, 임시 폴더에 렌더링하는 계획."""
    p = copy.deepcopy(plan)
    p["preset"]["trim_ranges_ms"] = [[int(start_s * 1000), int((start_s + seconds) * 1000)]]
    w, h = p["out_w"], p["out_h"]
    scale = min(1.0, float(width) / max(w, h))
    p["out_w"] = int(w * scale) // 2 * 2
    p["out_h"] = int(h * scale) // 2 * 2
    p["codec"] = "h264"
    p["preview"] = True
    d = os.path.join(tempfile.gettempdir(), "steady_preview")
    os.makedirs(d, exist_ok=True)
    p["output_path"] = os.path.join(d, "preview_{}_{}.mp4".format(abs(hash(p["source"])) % 100000, int(start_s * 10)))
    return p


def preview_before_plan(plan, start_s, seconds=3.0, width=960):
    """비교용 '보정 전' 영상: 같은 구간을 보정·확대·렌즈 보정 없이 같은 크기로."""
    p = preview_plan(plan, start_s, seconds, width)
    p["preset"] = {"version": 2, "trim_ranges_ms": p["preset"]["trim_ranges_ms"],
                   "stabilization": {"method": "No smoothing", "adaptive_zoom_window": 0,
                                     "lens_correction_amount": 0.0}}
    p["output_path"] = p["output_path"].replace(".mp4", "_before.mp4")
    return p
