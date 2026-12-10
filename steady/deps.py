"""영상 분석용 라이브러리(OpenCV, NumPy)를 이 PC 환경에 맞게 준비한다.

wheels 폴더에 윈도우·맥용 설치 파일이 함께 들어 있고, 처음 실행할 때
지금 운영체제에 맞는 것만 _deps 폴더에 풀어 쓴다 (인터넷 불필요).
"""
import os
import platform
import sys
import zipfile

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def platform_key():
    if sys.platform == "win32":
        return "win_amd64"
    if sys.platform == "darwin":
        return "macosx_arm64" if platform.machine() == "arm64" else "macosx_x86_64"
    return "linux"


def _matches(name, key):
    if key == "win_amd64":
        return name.endswith("win_amd64.whl")
    if key == "macosx_arm64":
        return "macosx" in name and name.endswith("arm64.whl")
    if key == "macosx_x86_64":
        return "macosx" in name and name.endswith("x86_64.whl")
    return False


def deps_dir():
    return os.path.join(APP_DIR, "_deps", platform_key())


def activate():
    """풀어 둔 라이브러리를 불러올 수 있게 경로에 추가. 없으면 wheels에서 풀어 준비."""
    d = deps_dir()
    marker = os.path.join(d, ".ready")
    if not os.path.isfile(marker):
        wheels = os.path.join(APP_DIR, "wheels")
        files = [f for f in os.listdir(wheels) if _matches(f, platform_key())] if os.path.isdir(wheels) else []
        if files:
            print("처음 실행: 영상 분석 도구를 준비하는 중입니다...", flush=True)
            os.makedirs(d, exist_ok=True)
            for f in files:
                with zipfile.ZipFile(os.path.join(wheels, f)) as z:
                    z.extractall(d)
            open(marker, "w").close()
    if os.path.isdir(d) and d not in sys.path:
        sys.path.insert(0, d)
