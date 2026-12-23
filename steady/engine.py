"""Gyroflow 찾기·설치, 렌더링 실행, 저장 방식 자동 전환."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile

APP_NAME = "Steady"
WIN_ZIP_URL = "https://github.com/gyroflow/gyroflow/releases/latest/download/Gyroflow-windows64.zip"
MAC_DMG_URL = "https://github.com/gyroflow/gyroflow/releases/latest/download/Gyroflow-mac-universal.dmg"

# 저장 방식: 그래픽카드 → CPU 저장 → CPU 저장 + CPU 영상 읽기
ENCODE_MODES = [
    {"label": "그래픽카드 저장", "use_gpu": True, "extra": []},
    {"label": "CPU 저장", "use_gpu": False, "extra": []},
    {"label": "CPU 저장 + CPU 영상 읽기", "use_gpu": False, "extra": ["--no-gpu-decoding"]},
]

PROGRESS_RE = re.compile(r"Rendering progress:\s*(\d+)\s*/\s*(\d+)")


# ---------- 설정 파일 (PC마다 저장) ----------
def config_dir():
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
    elif sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Application Support")
    else:
        base = os.path.expanduser("~/.config")
    d = os.path.join(base, APP_NAME)
    os.makedirs(d, exist_ok=True)
    return d


def load_settings():
    try:
        with open(os.path.join(config_dir(), "settings.json"), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_settings(s):
    with open(os.path.join(config_dir(), "settings.json"), "w", encoding="utf-8") as f:
        json.dump(s, f, ensure_ascii=False, indent=2)


# ---------- Gyroflow 찾기·설치 ----------
def _candidates(app_dir):
    exe = "Gyroflow.exe" if sys.platform == "win32" else "gyroflow"
    c = [os.path.join(app_dir, "_gyroflow", exe), os.path.join(os.path.dirname(app_dir), "_gyroflow", exe),
         os.path.join(config_dir(), "gyroflow", exe)]
    if sys.platform == "darwin":
        c += ["/Applications/Gyroflow.app/Contents/MacOS/gyroflow",
              os.path.join(config_dir(), "gyroflow", "Gyroflow.app", "Contents", "MacOS", "gyroflow")]
    elif sys.platform == "win32":
        la = os.environ.get("LOCALAPPDATA", "")
        c += [os.path.join(la, "Programs", "Gyroflow", "Gyroflow.exe")]
    else:
        c += [os.path.join(app_dir, "_gyroflow", "Gyroflow", "gyroflow")]
    return c


def bundled_gyroflow():
    """맥 앱(.app) 안에 함께 넣은 Gyroflow."""
    if getattr(sys, "frozen", False):
        res = os.path.normpath(os.path.join(os.path.dirname(sys.executable), "..", "Resources"))
        for p in (os.path.join(res, "Gyroflow.app", "Contents", "MacOS", "gyroflow"),
                  os.path.join(getattr(sys, "_MEIPASS", res), "Gyroflow.app", "Contents", "MacOS", "gyroflow")):
            if os.path.isfile(p):
                return p
    return None


def find_gyroflow(app_dir):
    b = bundled_gyroflow()
    if b:
        return b
    for p in _candidates(app_dir):
        if os.path.isfile(p):
            return p
    # 압축을 푼 위치가 한 단계 아래일 수 있음
    for root in (os.path.join(app_dir, "_gyroflow"), os.path.join(config_dir(), "gyroflow")):
        if os.path.isdir(root):
            for r, _, files in os.walk(root):
                for n in files:
                    if n in ("Gyroflow.exe", "gyroflow") and os.access(os.path.join(r, n), os.X_OK | os.R_OK):
                        return os.path.join(r, n)
    return shutil.which("gyroflow")


def install_gyroflow(log=print):
    """공식 GitHub에서 Gyroflow를 받아 사용자 설정 폴더에 설치."""
    dest = os.path.join(config_dir(), "gyroflow")
    os.makedirs(dest, exist_ok=True)
    if sys.platform == "win32":
        log("Gyroflow 내려받는 중 (공식 GitHub, 약 84MB)...")
        zpath = os.path.join(dest, "gyroflow.zip")
        urllib.request.urlretrieve(WIN_ZIP_URL, zpath)
        log("압축 푸는 중...")
        with zipfile.ZipFile(zpath) as z:
            z.extractall(dest)
        os.remove(zpath)
    elif sys.platform == "darwin":
        log("Gyroflow 내려받는 중 (공식 GitHub, 약 155MB)...")
        dmg = os.path.join(dest, "gyroflow.dmg")
        urllib.request.urlretrieve(MAC_DMG_URL, dmg)
        log("설치 중...")
        mnt = tempfile.mkdtemp()
        # 사용권 동의 창이 있는 디스크 이미지도 멈추지 않도록 'Y'를 넣어 줌
        subprocess.run(["hdiutil", "attach", dmg, "-nobrowse", "-noautoopen", "-quiet", "-mountpoint", mnt],
                       input=b"Y\n", check=True)
        try:
            app = None
            for root, dirs, _ in os.walk(mnt):
                hit = [d for d in dirs if d.endswith(".app")]
                if hit:
                    app = os.path.join(root, hit[0])
                    break
                if root.count(os.sep) - mnt.count(os.sep) >= 2:
                    dirs[:] = []
            if not app:
                raise RuntimeError("디스크 이미지 안에서 Gyroflow.app을 찾지 못했습니다.")
            target = os.path.join(dest, "Gyroflow.app")
            if os.path.exists(target):
                shutil.rmtree(target)
            subprocess.run(["ditto", app, target], check=True)
        finally:
            subprocess.run(["hdiutil", "detach", mnt, "-quiet", "-force"])
            os.remove(dmg)
    else:
        raise RuntimeError("이 운영체제는 자동 설치를 지원하지 않습니다. Gyroflow를 직접 설치해 주세요.")


def ensure_gyroflow(app_dir, log=print):
    exe = find_gyroflow(app_dir)
    if not exe:
        install_gyroflow(log)
        exe = find_gyroflow(app_dir)
    if not exe:
        raise RuntimeError("Gyroflow를 찾지 못했습니다.")
    return exe


# ---------- 렌더링 ----------
def _json5(obj):
    """Gyroflow 명령줄용 JSON. 엔진이 작은따옴표를 모두 큰따옴표로 바꿔 읽으므로, 이름에 든 것은 \\u0027로 적는다."""
    return json.dumps(obj, ensure_ascii=False).replace("'", "\\u0027")


def _out_params(plan, mode):
    w, h = plan["out_w"], plan["out_h"]
    p = {"output_width": w, "output_height": h, "interpolation": "Lanczos4", "audio": True,
         "use_gpu": mode["use_gpu"], "output_path": plan["output_path"].replace("\\", "/")}
    if plan.get("preview"):
        p["audio"] = False
    elif plan["codec"] != "h264_share":
        p["audio_codec"] = "Copy"   # 편집용: 원본 음성을 다시 압축하지 않고 그대로 복사
    if plan["codec"] == "prores":
        p.update({"codec": "ProRes", "codec_options": "ProRes 422 HQ"})
    else:
        p.update({"codec": "H.264/AVC", "bitrate": 12 if plan.get("preview") else (60 if w * h <= 1920 * 1080 else 150)})
        if plan["codec"] == "h264_share" or plan.get("preview"):
            p["pixel_format"] = "yuv420p"   # 8비트 4:2:0 = 어느 기기에서나 재생
    return p


def _run_once(exe, plan, mode, on_progress, work_dir, holder=None):
    args = [exe, plan["source"], "-f", "--stdout-progress",
            "--preset", _json5(plan["preset"]), "-p", _json5(_out_params(plan, mode))] + mode["extra"]
    if plan["mode"] == "optical":
        args += ["--optical-correction", "100"]
    return _spawn(exe, args, on_progress, work_dir, holder)


def measure_zoom(exe, plan, holder=None):
    """렌더링 없이 보정만 계산해 클립 전체의 실제 확대율(1.70 = 1.7배)을 구한다. 실패하면 None."""
    if plan["mode"] != "gyro":
        return None
    work = tempfile.mkdtemp(prefix="steady_zoom_")
    path = os.path.join(work, "zoom.json")
    fields = {"original": {}, "stabilized": {}, "zooming": {"fovs": True}}
    try:
        code, _ = _spawn(exe, [exe, plan["source"], "-f", "--preset", _json5(plan["preset"]),
                               "--export-metadata", "3:" + path, "--export-metadata-fields", _json5(fields)],
                         None, work, holder)
        if code != 0 or not os.path.isfile(path):
            return None
        with open(path, encoding="utf-8") as f:
            fovs = [x["fov_scale"] for x in json.load(f) if x.get("fov_scale")]
        return 1.0 / min(fovs) if fovs else None
    except (OSError, ValueError, KeyError, TypeError):
        return None
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _spawn(exe, args, on_progress, work_dir, holder=None):
    env = dict(os.environ)
    if sys.platform.startswith("linux"):
        env.setdefault("QT_QPA_PLATFORM", "offscreen")
        env["LD_LIBRARY_PATH"] = os.path.join(os.path.dirname(exe), "lib")
    creation = 0x08000000 if sys.platform == "win32" else 0  # 검은 창 띄우지 않기
    proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd=work_dir,
                            env=env, creationflags=creation, text=True, encoding="utf-8", errors="replace")
    if holder is not None:
        holder["proc"] = proc
    tail = []
    for line in proc.stdout:
        m = PROGRESS_RE.search(line)
        if m and on_progress:
            on_progress(int(m.group(1)), int(m.group(2)))
        if line.strip():
            tail = (tail + [line.rstrip()])[-60:]
    proc.wait()
    return proc.returncode, tail


def cancel(holder):
    """진행 중인 렌더링 중단."""
    holder["cancelled"] = True
    p = holder.get("proc")
    if p and p.poll() is None:
        p.kill()


def _estimate_mbps(plan):
    fhd = plan["out_w"] * plan["out_h"] / (1920.0 * 1080.0)
    if plan["codec"] == "prores":
        return 220 * fhd        # ProRes 422 HQ, 30fps 기준
    return 60 if fhd <= 1 else 150


def preflight(plan, duration_s=None):
    """시작하기 전에 알 수 있는 실패 이유. 문제가 없으면 None."""
    folder = os.path.dirname(plan["output_path"])
    if not os.path.isfile(plan["source"]):
        return "원본 파일을 찾을 수 없음 (외장 디스크나 카드가 연결돼 있는지 확인)"
    try:
        os.makedirs(folder, exist_ok=True)
        with tempfile.TemporaryFile(dir=folder):
            pass
    except OSError:
        return "저장 폴더에 쓸 수 없음 (읽기 전용 디스크이거나 권한 없음) → 저장 위치를 바꿔 주세요: " + folder
    if duration_s:
        need = _estimate_mbps(plan) * 1e6 / 8 * duration_s * 1.1
        free = shutil.disk_usage(folder).free
        if free < need:
            return "저장 공간 부족 (약 {:.1f}GB 필요, {:.1f}GB 남음)".format(need / 1e9, free / 1e9)
    return None


# 엔진 출력에 나오는 글자 → 사람이 읽을 이유 (위에서부터 먼저 맞는 것)
_REASONS = [
    (("no space left", "disk full", "enospc"), "저장 공간 부족"),
    (("permission denied", "read-only file system", "operation not permitted"), "저장 폴더에 쓸 권한 없음 → 저장 위치를 바꿔 주세요"),
    (("no such file or directory", "doesn't exist"), "파일을 찾을 수 없음 (디스크 연결이 끊겼을 수 있음)"),
    (("moov atom not found", "invalid data found"), "원본 파일이 손상되었거나 복사가 덜 됨"),
    (("out of memory", "cannot allocate memory"), "메모리 부족 → 다른 프로그램을 닫고 다시 시도"),
    (("decoder not found", "unsupported codec", "no decoder"), "지원하지 않는 영상 코덱"),
    (("encoder not found", "no working encoder", "encoder converter"), "이 컴퓨터에서 고른 저장 형식을 쓸 수 없음 → 다른 저장 형식으로 시도"),
]


def explain_failure(tail, code):
    text = "\n".join(tail).lower()
    for keys, why in _REASONS:
        if any(k in text for k in keys):
            return why
    if code is not None and (code < 0 or code > 255):
        return "보정 엔진이 갑자기 종료됨 (종료 코드 {})".format(code)
    return "보정 엔진 오류 (종료 코드 {})".format(code)


def log_dir():
    d = os.path.join(config_dir(), "logs")
    os.makedirs(d, exist_ok=True)
    return d


def _write_log(plan, attempts):
    """실패했을 때 엔진 출력을 남긴다 (문의·원인 확인용)."""
    path = os.path.join(log_dir(), time.strftime("%Y%m%d_%H%M%S_") + os.path.basename(plan["source"]) + ".txt")
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write("원본: {}\n결과: {}\n".format(plan["source"], plan["output_path"]))
            for a in attempts:
                f.write("\n=== {} (종료 코드 {})\n{}\n".format(a["mode"], a["exit_code"], "\n".join(a["output"])))
        return path
    except OSError:
        return None


def _remove_partial(plan):
    try:
        os.remove(plan["output_path"] + ".tmp")
    except OSError:
        pass


def render(exe, plan, on_progress=None, log=print, holder=None, duration_s=None):
    """저장 방식을 자동으로 바꿔 가며 렌더링. 성공한 방식은 이 PC에 기억. 실패하면 result['reason']에 이유."""
    problem = preflight(plan, duration_s)
    if problem:
        return {"ok": False, "attempts": [], "seconds": 0.0, "reason": problem}
    settings = load_settings()
    good = settings.get("encode_mode")
    order = list(range(len(ENCODE_MODES)))
    if isinstance(good, int) and 0 <= good < len(order):
        order.remove(good)
        order.insert(0, good)
    crash_dir = os.path.join(config_dir(), "crash")
    os.makedirs(crash_dir, exist_ok=True)
    result = {"ok": False, "attempts": []}
    start = time.time()
    for i in order:
        mode = ENCODE_MODES[i]
        if holder is not None and holder.get("cancelled"):
            result["cancelled"] = True
            break
        code, tail = _run_once(exe, plan, mode, on_progress, crash_dir, holder)
        if holder is not None and holder.get("cancelled"):
            result["cancelled"] = True
            break
        ok = code == 0 and os.path.isfile(plan["output_path"]) and os.path.getsize(plan["output_path"]) > 0
        result["attempts"].append({"mode": mode["label"], "exit_code": code, "output": tail})
        if ok:
            result.update(ok=True, mode=mode["label"])
            if good != i:
                settings["encode_mode"] = i
                save_settings(settings)
            break
        log("  [{}] 실패 (종료 코드 {}) → 다음 방식으로 자동 전환".format(mode["label"], code))
    if not result["ok"]:
        _remove_partial(plan)
        if not result.get("cancelled"):
            last = result["attempts"][-1]
            result["reason"] = explain_failure(last["output"], last["exit_code"])
            result["log"] = _write_log(plan, result["attempts"])
    result["seconds"] = round(time.time() - start, 1)
    return result
