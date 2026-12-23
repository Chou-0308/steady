"""빌드 점검: 완성된 앱이 실제로 영상을 보정하는지 확인한다.  Steady --selftest <테스트 영상>"""
import os
import sys
import tempfile
import time


def run(video):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from . import engine
    from .pipeline import prepare
    from .plan import probe
    from .preview import before_task, write_original
    failed = []

    def check(name, ok, detail=""):
        print("[{}] {} {}".format("통과" if ok else "실패", name, detail), flush=True)
        if not ok:
            failed.append(name)

    exe = engine.find_gyroflow(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    check("보정 엔진 찾기", bool(exe), exe)
    if getattr(sys, "frozen", False):
        check("앱에 포함된 엔진", bool(engine.bundled_gyroflow()))
    out = tempfile.mkdtemp(prefix="steady's test ")   # 작은따옴표가 든 경로도 함께 점검
    for codec in ("h264", "h264_share", "prores"):
        info, plan = prepare(video, 3, "same", codec, out_dir=out)
        t = time.time()
        r = engine.render(exe, plan, duration_s=info["duration_s"])
        detail = "{:.1f}초, {}".format(time.time() - t, r.get("mode") or r.get("reason"))
        check("보정 " + codec, r["ok"], detail)
        if not r["ok"]:
            print("\n".join(r["attempts"][-1]["output"][-25:]) if r["attempts"] else "")
            continue
        res = probe(plan["output_path"])
        same = res["width"] == info["width"] and abs(res["duration_s"] - info["duration_s"]) < 0.2
        check("  결과 크기·길이", same, "{}x{} {:.2f}초".format(res["width"], res["height"], res["duration_s"]))
        if codec != "h264_share":
            check("  원본 음성 유지", _pcm(plan["output_path"]) == _pcm(video) is not None)
    key, before = before_task(prepare(video)[1], 0.5, 1.0)
    check("보정 전 프리뷰", write_original(before, 0.5, 1.0, {}), before["output_path"])

    bad = dict(plan, source=os.path.join(out, "없는파일.mp4"))
    r = engine.render(exe, bad)
    check("실패 이유 안내", not r["ok"] and "원본" in r["reason"], r.get("reason"))

    from PySide6.QtWidgets import QApplication
    from . import gui
    app = QApplication.instance() or QApplication([])
    w = gui.MainWindow()
    w.auto_preview.setChecked(False)
    w.add_paths([video])
    end = time.time() + 60
    while time.time() < end and not all(d["plan"] for d in w.items.values()):
        app.processEvents()
        time.sleep(0.02)
    check("화면 열기·판별", all(d["plan"] for d in w.items.values()))
    w.close()
    print("===== 점검 {} =====".format("실패: " + ", ".join(failed) if failed else "모두 통과"), flush=True)
    return 1 if failed else 0


def _pcm(path):
    """파일에 든 무압축 음성(PCM)의 형식 이름. 없으면 None."""
    with open(path, "rb") as f:
        data = f.read()
    for tag in (b"twos", b"sowt", b"in24", b"lpcm"):
        i = data.rfind(b"stsd")
        while i >= 0:
            if data[i + 16:i + 20] == tag:
                return tag.decode()
            i = data.rfind(b"stsd", 0, i)
    return None
