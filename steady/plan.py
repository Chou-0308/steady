"""파일 판별과 보정 계획 — 어떤 방식으로, 어떤 설정으로 보정할지 정한다."""
import os

from .mp4info import read_info

VIDEO_EXT = {".mp4", ".mov", ".mxf", ".m4v"}

# 보정 강도 5단계 (2026-12-10 FX2 70-200mm 클립으로 1차 확정)
#  smoothness: 기본 흔들림 다듬기 / max_smoothness: 느린 움직임 최대 다듬기 시간(초)
LEVELS = {
    1: {"name": "미세", "smoothness": 0.10, "max_smoothness": 0.5},
    2: {"name": "약", "smoothness": 0.25, "max_smoothness": 0.75},
    3: {"name": "보통", "smoothness": 0.50, "max_smoothness": 1.0},
    4: {"name": "강", "smoothness": 0.75, "max_smoothness": 2.0},
    5: {"name": "최대", "smoothness": 1.00, "max_smoothness": 3.0},
}

OUTPUTS = {
    "fhd": (1920, 1080),
    "4k": (3840, 2160),
    "same": None,  # 원본과 같은 해상도
}

# 화질 규칙
MAX_ZOOM_CAP = 200          # 어떤 경우에도 2배 이상 확대하지 않음
NO_HEADROOM_ZOOM = 120      # 해상도 여유가 없을 때(4K→4K) 허용하는 확대 한계
SHUTTER_WARN_ANGLE = 150    # 이 각도 이상(대략 180° 셔터)이면 번짐 안내
SHUTTER_CHECK_MAX_S = 60     # 이보다 긴 클립은 셔터 확인 생략 (메모리 절약)

CAMERA_NAMES = {
    "ILME-FX6V": "FX6", "ILME-FX6": "FX6", "ILME-FX2": "FX2", "ILME-FX3": "FX3", "ILME-FX30": "FX30",
    "ILCE-7M4": "α7 IV", "ILCE-7M5": "α7 V", "ILCE-7RM4": "α7R IV", "ILCE-7RM4A": "α7R IVA",
    "ILCE-6600": "A6600", "ILCE-7SM3": "α7S III", "ILCE-7RM5": "α7R V",
}


def find_videos(paths):
    """파일·폴더 목록에서 보정할 영상 파일만 골라냄 (맥이 만드는 '._' 파일과 이전 결과물 제외)."""
    found = []
    for p in paths:
        if os.path.isdir(p):
            for root, dirs, files in os.walk(p):
                dirs[:] = [d for d in dirs if d != "_stab" and not d.startswith(".")]
                for name in sorted(files):
                    if _is_video(name):
                        found.append(os.path.join(root, name))
        elif os.path.isfile(p) and _is_video(os.path.basename(p)):
            found.append(p)
    return found


def _is_video(name):
    return not name.startswith("._") and os.path.splitext(name)[1].lower() in VIDEO_EXT


def probe(path):
    """영상 한 개를 열어 카메라·자이로·셔터 정보를 읽는다."""
    info = {"path": path, "name": os.path.basename(path), "camera": None, "model": None,
            "has_gyro": False, "shutter_angle": None, "error": None}
    try:
        info.update(read_info(path))
    except Exception as e:  # 손상되었거나 지원하지 않는 형식
        info["error"] = "영상 정보를 읽지 못함 ({})".format(e)
        return info
    try:
        import telemetry_parser
    except ImportError as e:  # 설치 문제 — 자이로 없음으로 착각하지 않도록 명확히 실패 처리
        info["error"] = "자이로 판별 모듈을 불러오지 못함 ({})".format(e)
        return info
    try:
        p = telemetry_parser.Parser(path)
        info["camera"], info["model"] = p.camera, p.model
        imu = p.normalized_imu()
        info["has_gyro"] = sum(1 for s in imu if s.get("gyro")) > 100
        del imu
        # 셔터 정보는 전체 메타데이터를 읽어야 해서 메모리를 많이 씀 → 짧은 클립만 확인
        if info["has_gyro"] and (info.get("duration_s") or 0) <= SHUTTER_CHECK_MAX_S:
            for sample in p.telemetry()[:5]:
                angle = _find_key(sample, "ShutterAngle")
                if angle is not None:
                    info["shutter_angle"] = float(angle)
                    break
    except Exception:
        pass  # 자이로 데이터가 없는 파일(휴대폰, 구형 카메라 등)
    return info


def _find_key(obj, key):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == key:
                return v[0] if isinstance(v, list) and v else v
            r = _find_key(v, key)
            if r is not None:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = _find_key(v, key)
            if r is not None:
                return r
    return None


def camera_label(info):
    if info.get("model"):
        return CAMERA_NAMES.get(info["model"], info["model"])
    return "알 수 없는 카메라"


def make_plan(info, level=3, output="fhd", codec="h264", horizon_lock=False, out_dir=None):
    """판별 결과로 보정 계획을 만든다. 처리 불가면 plan['mode']='unsupported'."""
    plan = {"source": info["path"], "camera": camera_label(info), "level": level,
            "warnings": [], "mode": None}
    if info.get("error") or not info.get("width"):
        plan["mode"] = "unsupported"
        plan["reason"] = info.get("error") or "영상 해상도를 읽지 못함"
        return plan

    # 1) 보정 방식
    plan["mode"] = "gyro" if info["has_gyro"] else "optical"
    if plan["mode"] == "optical":
        plan["warnings"].append("자이로 데이터 없음 → 영상 분석으로 보정 (자이로보다 정확도가 낮을 수 있음)")

    # 2) 출력 해상도와 확대 한계 (화질 보호 규칙)
    src_w, src_h = info["width"], info["height"]
    if OUTPUTS.get(output):
        out_w, out_h = OUTPUTS[output]
        if src_h > src_w:  # 세로 영상
            out_w, out_h = out_h, out_w
    else:
        out_w, out_h = src_w, src_h
    if out_w > src_w:  # 원본보다 크게 출력하지 않음
        out_w, out_h = src_w, src_h
        plan["warnings"].append("원본보다 큰 해상도는 만들 수 없어 원본 해상도로 출력")
    lossless = 100.0 * src_w / out_w
    if lossless >= 130:
        plan["max_zoom"] = round(min(lossless, MAX_ZOOM_CAP))
        plan["quality"] = "무손실"
    else:
        plan["max_zoom"] = NO_HEADROOM_ZOOM
        plan["quality"] = "약간 무를 수 있음"
        if src_w >= 3840:
            plan["warnings"].append("원본과 같은 해상도로 출력해 확대한 만큼 디테일이 약간 무를 수 있음 (FHD 출력 권장)")
        else:
            plan["warnings"].append("원본 해상도에 여유가 없어 확대한 만큼 디테일이 약간 무를 수 있음")
    plan["out_w"], plan["out_h"] = out_w, out_h

    # 3) 셔터 각도 안내
    angle = info.get("shutter_angle")
    if angle and angle >= SHUTTER_WARN_ANGLE and level >= 3:
        plan["warnings"].append(
            "셔터 각도 {:.0f}°: 보정 후 움직임 번짐이 어색하게 보일 수 있음 (보정할 촬영은 90° 이하 권장)".format(angle))

    # 4) Gyroflow 설정
    lv = LEVELS[level]
    stab = {
        "method": "Default",
        "smoothing_params": [
            {"name": "smoothness", "value": lv["smoothness"]},
            {"name": "max_smoothness", "value": lv["max_smoothness"]},
        ],
        "max_zoom": plan["max_zoom"],
        # 고정 확대: 클립 전체를 같은 배율로 확대 (프레임마다 배율이 바뀌며 화면이 숨 쉬듯 울렁이는 현상 방지)
        "adaptive_zoom_window": -1,
    }
    if horizon_lock:
        stab["horizon_lock_amount"] = 100.0
    plan["preset"] = {"version": 2, "stabilization": stab}

    # 5) 출력 파일
    base = os.path.splitext(info["name"])[0]
    tag = "FHD" if (out_w, out_h) in ((1920, 1080), (1080, 1920)) else ("4K" if out_w >= 3840 or out_h >= 3840 else "{}p".format(min(out_w, out_h)))
    ext = ".mov" if codec == "prores" else ".mp4"
    # codec: "h264" = H.264 10비트(원본 색 정보 유지), "h264_share" = H.264 8비트(어디서나 재생), "prores" = ProRes 422 HQ
    folder = out_dir or os.path.join(os.path.dirname(info["path"]), "_stab")
    plan["output_path"] = os.path.join(folder, "{}_stab_L{}_{}{}".format(base, level, tag, ext))
    plan["codec"] = codec
    return plan
