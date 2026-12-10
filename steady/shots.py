"""자이로 없는 영상용 샷 분석: 장면 전환(컷)을 찾고, 카메라가 가만히 있는 샷을 골라낸다.

가만히 있는 샷에서 사람만 움직이면, 영상 분석 보정이 사람의 움직임을 카메라 흔들림으로
착각해 오히려 화면이 울렁거린다. 그래서 그런 샷은 보정 강도를 0으로 둬서 원본 그대로 둔다.
"""
import numpy as np

ANALYSIS_WIDTH = 480      # 분석용 축소 너비 (속도와 정확도의 균형)
CUT_THRESHOLD = 0.35      # 밝기 분포 차이가 이 이상이면 컷으로 판단
MIN_SHOT_FRAMES = 12      # 이보다 짧은 간격의 컷은 디졸브 등으로 보고 합침
STATIC_MOTION_PX = 0.5    # 분석 해상도 기준, 프레임당 평균 이동이 이보다 작으면 '고정 샷'
STATIC_ROT_DEG = 0.05     # 프레임당 평균 회전이 이보다 작아야 '고정 샷'


def analyze(path, on_progress=None):
    """{'fps', 'frames', 'shots': [{'start','end','motion','rot','static'}]} 를 돌려줌."""
    import cv2
    cap = cv2.VideoCapture(path)
    if not cap.isOpened():
        raise RuntimeError("영상을 열지 못함")
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    prev = prev_hist = None
    cut_score, move, rot = [], [], []
    i = 0
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        h, w = frame.shape[:2]
        small = cv2.resize(frame, (ANALYSIS_WIDTH, max(2, int(h * ANALYSIS_WIDTH / w))), interpolation=cv2.INTER_AREA)
        g = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        hist = cv2.calcHist([g], [0], None, [32], [0, 256])
        hist = cv2.normalize(hist, hist).flatten()
        c, m, r = 0.0, np.nan, np.nan
        if prev is not None:
            c = float(cv2.compareHist(prev_hist, hist, cv2.HISTCMP_BHATTACHARYYA))
            p0 = cv2.goodFeaturesToTrack(prev, 300, 0.01, 8)
            if p0 is not None and len(p0) > 20:
                p1, st, _ = cv2.calcOpticalFlowPyrLK(prev, g, p0, None)
                a, b = p0[st == 1], p1[st == 1]
                if len(a) > 15:
                    # RANSAC: 움직이는 사람 쪽 점들은 버리고 배경(다수) 기준으로 카메라 움직임 추정
                    M, _ = cv2.estimateAffinePartial2D(a, b, ransacReprojThreshold=1.0)
                    if M is not None:
                        m = float(np.hypot(M[0, 2], M[1, 2]))
                        r = float(abs(np.degrees(np.arctan2(M[1, 0], M[0, 0]))))
        cut_score.append(c)
        move.append(m)
        rot.append(r)
        prev, prev_hist = g, hist
        i += 1
        if on_progress and i % 30 == 0:
            on_progress(i, total)
    cap.release()
    n = len(move)
    cuts = [0]
    for k in range(1, n):
        if cut_score[k] > CUT_THRESHOLD and k - cuts[-1] >= MIN_SHOT_FRAMES:
            cuts.append(k)
    cuts.append(n)
    move, rot = np.array(move), np.array(rot)
    shots = []
    for a, b in zip(cuts[:-1], cuts[1:]):
        seg_m, seg_r = move[a + 1:b], rot[a + 1:b]
        seg_m, seg_r = seg_m[~np.isnan(seg_m)], seg_r[~np.isnan(seg_r)]
        mm = float(seg_m.mean()) if len(seg_m) else 0.0
        rr = float(seg_r.mean()) if len(seg_r) else 0.0
        shots.append({"start": a, "end": b, "motion": round(mm, 3), "rot": round(rr, 4),
                      "static": bool(mm < STATIC_MOTION_PX and rr < STATIC_ROT_DEG)})
    return {"fps": fps, "frames": n, "shots": shots}


def smoothness_keyframes(analysis, level_smoothness):
    """샷마다 보정 강도를 정하는 Gyroflow 키프레임 (고정 샷은 0 = 원본 그대로)."""
    fps = analysis["fps"]
    kf = {}
    for s in analysis["shots"]:
        v = 0.0 if s["static"] else level_smoothness
        t0 = int(round(s["start"] / fps * 1e6))
        t1 = max(t0, int(round(s["end"] / fps * 1e6)) - 1)
        kf[str(t0)] = {"value": v, "easing": "NoEasing"}
        kf[str(t1)] = {"value": v, "easing": "NoEasing"}
    return {"SmoothingParamSmoothness": kf}
