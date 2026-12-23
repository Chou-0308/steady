"""명령줄 실행: python -m steady <파일 또는 폴더...> [옵션]

예) python -m steady E:\\촬영본 --level 3 --output fhd
    python -m steady clip.mp4 --check        (판별만 하고 렌더링은 안 함)
"""
import argparse
import json
import os
import sys

from . import deps
deps.activate()

from .plan import LEVELS, assign_outputs, find_videos, make_plan, probe, quality_text
from . import engine
from .pipeline import shot_analysis


def add_shot_analysis(plan, level, say, quiet=False):
    last = [-1]

    def prog(done, total):
        pct = int(100.0 * done / total) // 5 * 5 if total else 0
        if not quiet and pct != last[0]:
            last[0] = pct
            sys.stdout.write("\r   샷 분석 중: {}%   ".format(pct))
            sys.stdout.flush()
    shot_analysis(plan, level, prog)
    if not quiet:
        sys.stdout.write("\r" + " " * 30 + "\r")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="steady", description="흔들림 보정 (Gyroflow 엔진)")
    ap.add_argument("inputs", nargs="+", help="영상 파일 또는 폴더")
    ap.add_argument("--level", type=int, default=3, choices=sorted(LEVELS), help="보정 강도 1~5 (기본 3)")
    ap.add_argument("--output", default="fhd", choices=["fhd", "4k", "same"], help="출력 해상도 (기본 fhd)")
    ap.add_argument("--codec", default="h264", choices=["h264", "h264_share", "prores"], help="h264=10비트 고화질, h264_share=어디서나 재생, prores=편집용")
    ap.add_argument("--horizon", action="store_true", help="수평 고정")
    ap.add_argument("--out-dir", help="결과 폴더 (기본: 원본 옆 _stab 폴더)")
    ap.add_argument("--check", action="store_true", help="판별 결과만 보여 주고 렌더링하지 않음")
    ap.add_argument("--json", action="store_true", help="결과를 JSON으로 출력 (화면 프로그램 연동용)")
    ap.add_argument("--skip-existing", action="store_true", help="이미 결과 파일이 있으면 건너뜀")
    ap.add_argument("--ask", action="store_true", help="강도와 출력 해상도를 물어보고 시작")
    a = ap.parse_args(argv)

    if a.ask:
        print("보정 강도를 고르세요: 1 미세 / 2 약 / 3 보통 / 4 강 / 5 최대")
        v = input("  번호 입력 (그냥 Enter = 3): ").strip()
        a.level = int(v) if v in ("1", "2", "3", "4", "5") else 3
        print("출력 해상도를 고르세요: 1 FHD (권장, 화질 손실 없음) / 2 4K / 3 원본과 같게")
        v = input("  번호 입력 (그냥 Enter = 1): ").strip()
        a.output = {"2": "4k", "3": "same"}.get(v, "fhd")

    say = (lambda *x: None) if a.json else (lambda *x: print(*x, flush=True))
    files = find_videos(a.inputs)
    if not files:
        say("보정할 영상 파일을 찾지 못했습니다.")
        return 2

    say("영상 {}개를 확인합니다. (강도 {}단계 '{}', 출력 {})".format(
        len(files), a.level, LEVELS[a.level]["name"], a.output.upper()))
    plans = []
    for f in files:
        info = probe(f)
        plan = make_plan(info, a.level, a.output, a.codec, a.horizon, a.out_dir)
        plans.append(plan)
        label = {"gyro": "자이로 보정", "optical": "영상 분석 보정", "unsupported": "처리 불가"}[plan["mode"]]
        say("\n■ {}  [{} · {}]".format(info["name"], plan["camera"], label))
        if plan["mode"] == "unsupported":
            say("   이유: " + plan["reason"])
            continue
        if plan["mode"] == "optical":
            add_shot_analysis(plan, a.level, say, quiet=a.json)
        plan["duration_s"] = info.get("duration_s")
        say("   {}x{} → {}x{}".format(info["width"], info["height"], plan["out_w"], plan["out_h"]))
        for w in plan["warnings"]:
            say("   ※ " + w)

    assign_outputs(plans)
    if a.check:
        if a.json:
            print(json.dumps(plans, ensure_ascii=False, indent=1))
        return 0

    todo = [p for p in plans if p["mode"] != "unsupported"]
    if a.skip_existing:
        todo = [p for p in todo if not os.path.isfile(p["output_path"])]
    if not todo:
        say("\n처리할 파일이 없습니다.")
        return 0

    app_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    exe = engine.ensure_gyroflow(app_dir, log=say)
    say("\n보정을 시작합니다. (총 {}개)".format(len(todo)))
    ok = 0
    for n, p in enumerate(todo, 1):
        say("\n[{}/{}] {}".format(n, len(todo), os.path.basename(p["source"])))

        def prog(done, total):
            if not a.json:
                sys.stdout.write("\r   진행: {}/{} 프레임 ({:.0f}%)   ".format(done, total, 100.0 * done / total))
                sys.stdout.flush()

        zoom = engine.measure_zoom(exe, p)
        if zoom:
            p["zoom"] = round(zoom, 3)
            say("   " + quality_text(p, zoom)[0])
        r = engine.render(exe, p, on_progress=prog, log=say, duration_s=p["duration_s"])
        p["result"] = r
        if not a.json:
            sys.stdout.write("\n")
        if r["ok"]:
            ok += 1
            say("   완료 ({}초, {}) → {}".format(r["seconds"], r["mode"], p["output_path"]))
        else:
            say("   실패: " + r["reason"])
            if r.get("log"):
                say("   자세한 기록: " + r["log"])
    say("\n===== 끝: 성공 {} / 전체 {} =====".format(ok, len(todo)))
    if a.json:
        print(json.dumps(plans, ensure_ascii=False, indent=1))
    return 0 if ok == len(todo) else 1


if __name__ == "__main__":
    sys.exit(main())
