"""Steady 맥 앱 화면 (PySide6)."""
import os
import subprocess
import sys
import threading

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QFont
from PySide6.QtMultimedia import QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QButtonGroup, QCheckBox, QComboBox, QFileDialog,
                               QFrame, QGridLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QMainWindow,
                               QMessageBox, QProgressBar, QPushButton, QRadioButton, QScrollArea, QSlider, QSplitter,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from . import engine
from .pipeline import prepare, replan, preview_plan, preview_before_plan
from .plan import LEVELS, find_videos

APP_TITLE = "Steady 흔들림 보정"
VERSION = "0.4"
PREVIEW_SECONDS = 3.0

LEVEL_DESC = {
    1: "잔떨림만 지움. 핸드헬드 느낌 유지 (인터뷰·다큐)",
    2: "손떨림을 정리하되 움직임은 살림 (브이로그)",
    3: "짐벌로 찍은 느낌 (대부분의 장면, 기본값)",
    4: "걷는 장면도 부드럽게 (워킹샷·따라가기)",
    5: "떠 있는 듯한 움직임 (뛰는 장면·차량)",
}
OUTPUT_CHOICES = [("fhd", "FHD 1920×1080 (권장 · 화질 손실 없음)"), ("4k", "4K 3840×2160"), ("same", "원본과 같은 해상도")]
CODEC_CHOICES = [("h264", "H.264 10비트 · 고화질 (원본 색 정보 유지)"),
                 ("prores", "ProRes 422 HQ · 편집용 (용량 큼)"),
                 ("h264_share", "H.264 · 공유용 (어디서나 재생)")]
MODE_LABEL = {"gyro": "자이로 보정", "optical": "영상 분석 보정", "unsupported": "처리 불가"}

STYLE = """
QMainWindow, QWidget { font-size: 13px; }
QGroupBox { font-weight: 600; border: 1px solid #d0d0d5; border-radius: 8px; margin-top: 10px; padding: 10px 8px 8px 8px; }
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; }
#drop { border: 2px dashed #9aa3b2; border-radius: 10px; color: #5b6475; padding: 14px; background: #f6f7fa; }
#drop[hover="true"] { border-color: #2f6fed; background: #eaf1ff; color: #2f6fed; }
#start { background: #2f6fed; color: white; font-size: 15px; font-weight: 600; border-radius: 8px; padding: 10px; }
#start:disabled { background: #a9b9dd; }
#warn { color: #8a5a00; background: #fff7e6; border-radius: 6px; padding: 8px; }
#levelName { font-size: 15px; font-weight: 700; color: #2f6fed; }
QLabel#videoCaption { color: #5b6475; font-weight: 600; }
"""


class Bus(QObject):
    """작업 스레드 → 화면으로 소식을 전하는 통로."""
    probed = Signal(str, object, object)        # path, info, plan
    probe_progress = Signal(str, int)           # path, percent
    render_progress = Signal(int, int, int)     # index, done, total
    render_done = Signal(int, object)           # index, result
    batch_done = Signal()
    preview_ready = Signal(str, str)            # before_path, after_path
    preview_failed = Signal(str)
    message = Signal(str)


class DropArea(QLabel):
    def __init__(self, on_paths):
        super().__init__("영상 파일이나 폴더를 여기에 끌어다 놓으세요\n(소니 원본 MP4 권장 · 휴대폰 영상도 가능)")
        self.setObjectName("drop")
        self.setAlignment(Qt.AlignCenter)
        self.setAcceptDrops(True)
        self.on_paths = on_paths

    def _hover(self, on):
        self.setProperty("hover", "true" if on else "false")
        self.style().unpolish(self)
        self.style().polish(self)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
            self._hover(True)

    def dragLeaveEvent(self, e):
        self._hover(False)

    def dropEvent(self, e):
        self._hover(False)
        self.on_paths([u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()])


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_TITLE)
        self.resize(1240, 800)
        self.bus = Bus()
        self.items = {}        # path -> {'info','plan','item','status'}
        self.exe = None
        self.render_holder = None
        self.preview_holder = None
        self.rendering = False
        self.app_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self._build()
        self._connect()

    # ---------- 화면 구성 ----------
    def _build(self):
        root = QWidget()
        self.setCentralWidget(root)
        outer = QHBoxLayout(root)
        split = QSplitter(Qt.Horizontal)
        outer.addWidget(split)

        # 왼쪽: 파일 목록 + 미리보기
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 6, 0)
        self.drop = DropArea(self.add_paths)
        self.drop.setMinimumHeight(70)
        lv.addWidget(self.drop)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["파일", "카메라", "보정 방식", "출력", "상태"])
        self.tree.setRootIsDecorated(False)
        self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tree.setAlternatingRowColors(True)
        h = self.tree.header()
        h.setSectionResizeMode(0, QHeaderView.Stretch)
        for c in range(1, 5):
            h.setSectionResizeMode(c, QHeaderView.ResizeToContents)
        lv.addWidget(self.tree, 2)

        row = QHBoxLayout()
        self.btn_add_files = QPushButton("파일 추가")
        self.btn_add_folder = QPushButton("폴더 추가")
        self.btn_remove = QPushButton("선택 빼기")
        self.btn_clear = QPushButton("목록 비우기")
        for b in (self.btn_add_files, self.btn_add_folder, self.btn_remove, self.btn_clear):
            row.addWidget(b)
        row.addStretch()
        lv.addLayout(row)

        pv = QGroupBox("미리보기 (선택한 파일의 3초 구간)")
        pg = QGridLayout(pv)
        self.player_before, self.video_before = self._make_player()
        self.player_after, self.video_after = self._make_player()
        cap1, cap2 = QLabel("보정 전"), QLabel("보정 후")
        cap1.setObjectName("videoCaption")
        cap2.setObjectName("videoCaption")
        pg.addWidget(cap1, 0, 0)
        pg.addWidget(cap2, 0, 1)
        pg.addWidget(self.video_before, 1, 0)
        pg.addWidget(self.video_after, 1, 1)
        self.preview_slider = QSlider(Qt.Horizontal)
        self.preview_slider.setRange(0, 0)
        self.preview_time = QLabel("구간: -")
        self.btn_preview = QPushButton("미리보기 만들기")
        self.btn_play = QPushButton("▶ 다시 재생")
        self.btn_play.setEnabled(False)
        prow = QHBoxLayout()
        prow.addWidget(QLabel("시작 위치"))
        prow.addWidget(self.preview_slider, 1)
        prow.addWidget(self.preview_time)
        prow.addWidget(self.btn_preview)
        prow.addWidget(self.btn_play)
        pg.addLayout(prow, 2, 0, 1, 2)
        self.preview_status = QLabel("")
        pg.addWidget(self.preview_status, 3, 0, 1, 2)
        lv.addWidget(pv, 3)
        split.addWidget(left)

        # 오른쪽: 설정 + 시작
        right = QWidget()
        right.setMinimumWidth(340)
        right.setMaximumWidth(420)
        rbox = QVBoxLayout(right)
        rbox.setContentsMargins(6, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        settings = QWidget()
        rv = QVBoxLayout(settings)
        rv.setContentsMargins(0, 0, 4, 0)
        scroll.setWidget(settings)
        rbox.addWidget(scroll, 1)

        g1 = QGroupBox("보정 강도")
        g1v = QVBoxLayout(g1)
        self.level = QSlider(Qt.Horizontal)
        self.level.setRange(1, 5)
        self.level.setValue(3)
        self.level.setTickPosition(QSlider.TicksBelow)
        self.level.setTickInterval(1)
        g1v.addWidget(self.level)
        ticks = QHBoxLayout()
        for n in range(1, 6):
            t = QLabel(LEVELS[n]["name"])
            t.setAlignment(Qt.AlignCenter)
            ticks.addWidget(t)
        g1v.addLayout(ticks)
        self.level_name = QLabel()
        self.level_name.setObjectName("levelName")
        self.level_desc = QLabel()
        self.level_desc.setWordWrap(True)
        g1v.addWidget(self.level_name)
        g1v.addWidget(self.level_desc)
        rv.addWidget(g1)

        g2 = QGroupBox("출력")
        g2v = QVBoxLayout(g2)
        g2v.addWidget(QLabel("해상도"))
        self.output = QComboBox()
        for k, t in OUTPUT_CHOICES:
            self.output.addItem(t, k)
        g2v.addWidget(self.output)
        g2v.addWidget(QLabel("저장 형식"))
        self.codec = QComboBox()
        for k, t in CODEC_CHOICES:
            self.codec.addItem(t, k)
        g2v.addWidget(self.codec)
        self.horizon = QCheckBox("수평 고정 (화면 기울어짐 잡기)")
        g2v.addWidget(self.horizon)
        g2v.addWidget(QLabel("저장 위치"))
        self.dest_group = QButtonGroup(self)
        self.dest_beside = QRadioButton("원본 옆 '_stab' 폴더")
        self.dest_custom = QRadioButton("직접 고르기…")
        self.dest_beside.setChecked(True)
        self.dest_group.addButton(self.dest_beside)
        self.dest_group.addButton(self.dest_custom)
        g2v.addWidget(self.dest_beside)
        g2v.addWidget(self.dest_custom)
        self.dest_label = QLabel("")
        self.dest_label.setWordWrap(True)
        self.dest_label.setStyleSheet("color:#5b6475;")
        g2v.addWidget(self.dest_label)
        self.custom_dir = None
        rv.addWidget(g2)

        g3 = QGroupBox("선택한 파일 안내")
        g3v = QVBoxLayout(g3)
        self.info_label = QLabel("파일을 선택하면 판별 결과가 여기에 나옵니다.")
        self.info_label.setWordWrap(True)
        self.warn_label = QLabel("")
        self.warn_label.setObjectName("warn")
        self.warn_label.setWordWrap(True)
        self.warn_label.hide()
        g3v.addWidget(self.info_label)
        g3v.addWidget(self.warn_label)
        rv.addWidget(g3)
        rv.addStretch()
        rv = rbox

        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setValue(0)
        self.progress.setTextVisible(False)
        self.status = QLabel("준비됨")
        self.status.setWordWrap(True)
        rv.addWidget(self.status)
        rv.addWidget(self.progress)
        self.btn_start = QPushButton("보정 시작")
        self.btn_start.setObjectName("start")
        self.btn_start.setEnabled(False)
        self.btn_stop = QPushButton("중지")
        self.btn_stop.setEnabled(False)
        self.btn_open = QPushButton("결과 폴더 열기")
        self.btn_open.setEnabled(False)
        rv.addWidget(self.btn_start)
        r2 = QHBoxLayout()
        r2.addWidget(self.btn_stop)
        r2.addWidget(self.btn_open)
        rv.addLayout(r2)
        ver = QLabel("v{} · 보정 엔진 Gyroflow (GPL-3.0)".format(VERSION))
        ver.setStyleSheet("color:#9aa3b2; font-size:11px;")
        rv.addWidget(ver)
        split.addWidget(right)
        split.setStretchFactor(0, 1)
        self._update_level_text()

    def _make_player(self):
        w = QVideoWidget()
        w.setMinimumSize(320, 180)
        w.setStyleSheet("background:#111;")
        p = QMediaPlayer(self)
        p.setVideoOutput(w)
        return p, w

    def _connect(self):
        self.btn_add_files.clicked.connect(self.pick_files)
        self.btn_add_folder.clicked.connect(self.pick_folder)
        self.btn_remove.clicked.connect(self.remove_selected)
        self.btn_clear.clicked.connect(self.clear_all)
        self.tree.itemSelectionChanged.connect(self.on_select)
        self.level.valueChanged.connect(self.on_options_changed)
        self.output.currentIndexChanged.connect(self.on_options_changed)
        self.codec.currentIndexChanged.connect(self.on_options_changed)
        self.horizon.toggled.connect(self.on_options_changed)
        self.dest_custom.toggled.connect(self.on_dest_toggled)
        self.preview_slider.valueChanged.connect(self._update_preview_time)
        self.btn_preview.clicked.connect(self.make_preview)
        self.btn_play.clicked.connect(self.play_preview)
        self.btn_start.clicked.connect(self.start_batch)
        self.btn_stop.clicked.connect(self.stop_batch)
        self.btn_open.clicked.connect(self.open_results)
        b = self.bus
        b.probed.connect(self.on_probed)
        b.probe_progress.connect(lambda p, v: self._set_status(p, "분석 중 {}%".format(v)))
        b.render_progress.connect(self.on_render_progress)
        b.render_done.connect(self.on_render_done)
        b.batch_done.connect(self.on_batch_done)
        b.preview_ready.connect(self.on_preview_ready)
        b.preview_failed.connect(self.on_preview_failed)
        b.message.connect(self.status.setText)

    # ---------- 옵션 ----------
    def opts(self):
        return dict(level=self.level.value(), output=self.output.currentData(), codec=self.codec.currentData(),
                    horizon=self.horizon.isChecked(), out_dir=self.custom_dir if self.dest_custom.isChecked() else None)

    def _update_level_text(self):
        n = self.level.value()
        self.level_name.setText("{}단계 · {}".format(n, LEVELS[n]["name"]))
        self.level_desc.setText(LEVEL_DESC[n])

    def on_dest_toggled(self, on):
        if on:
            d = QFileDialog.getExistingDirectory(self, "결과를 저장할 폴더")
            if d:
                self.custom_dir = d
                self.dest_label.setText(d)
            else:
                self.dest_beside.setChecked(True)
                return
        else:
            self.dest_label.setText("")
        self.on_options_changed()

    def on_options_changed(self, *_):
        self._update_level_text()
        o = self.opts()
        for path, d in self.items.items():
            if d.get("info") and d.get("plan"):
                d["plan"] = replan(d["info"], d["plan"], o["level"], o["output"], o["codec"], o["horizon"], o["out_dir"])
                self._refresh_row(path)
        self.on_select()

    # ---------- 파일 목록 ----------
    def pick_files(self):
        files, _ = QFileDialog.getOpenFileNames(self, "보정할 영상", "", "영상 (*.mp4 *.MP4 *.mov *.MOV *.mxf *.MXF *.m4v)")
        self.add_paths(files)

    def pick_folder(self):
        d = QFileDialog.getExistingDirectory(self, "영상이 들어 있는 폴더")
        if d:
            self.add_paths([d])

    def add_paths(self, paths):
        new = [p for p in find_videos(paths) if p not in self.items]
        if not new:
            if paths:
                self.status.setText("추가할 새 영상이 없습니다.")
            return
        for p in new:
            it = QTreeWidgetItem([os.path.basename(p), "", "", "", "판별 대기"])
            it.setData(0, Qt.UserRole, p)
            it.setToolTip(0, p)
            self.tree.addTopLevelItem(it)
            self.items[p] = {"item": it, "info": None, "plan": None, "status": "판별 대기"}
        if not self.tree.selectedItems():
            self.tree.setCurrentItem(self.items[new[0]]["item"])
        threading.Thread(target=self._probe_worker, args=(new, self.opts()), daemon=True).start()

    def _probe_worker(self, paths, o):
        for p in paths:
            if p not in self.items:
                continue
            self.bus.probe_progress.emit(p, 0)
            try:
                info, plan = prepare(p, o["level"], o["output"], o["codec"], o["horizon"], o["out_dir"],
                                     on_progress=lambda d, t, p=p: self.bus.probe_progress.emit(p, int(100 * d / max(1, t))))
            except Exception as e:
                info, plan = {"path": p, "name": os.path.basename(p), "error": str(e)}, {"mode": "unsupported", "reason": str(e), "warnings": [], "source": p}
            self.bus.probed.emit(p, info, plan)

    def on_probed(self, path, info, plan):
        d = self.items.get(path)
        if not d:
            return
        o = self.opts()
        if plan.get("mode") != "unsupported" and (plan.get("level") != o["level"] or plan.get("codec") != o["codec"]):
            plan = replan(info, plan, o["level"], o["output"], o["codec"], o["horizon"], o["out_dir"])
        d["info"], d["plan"] = info, plan
        d["status"] = "처리 불가" if plan["mode"] == "unsupported" else "준비됨"
        self._refresh_row(path)
        self._update_start_enabled()
        if self.current_path() == path:
            self.on_select()

    def _refresh_row(self, path):
        d = self.items[path]
        it, plan = d["item"], d.get("plan") or {}
        it.setText(1, plan.get("camera", ""))
        it.setText(2, MODE_LABEL.get(plan.get("mode"), ""))
        if plan.get("out_w"):
            it.setText(3, "{}×{}".format(plan["out_w"], plan["out_h"]))
        it.setText(4, d["status"])

    def _set_status(self, path, text):
        d = self.items.get(path)
        if d:
            d["status"] = text
            d["item"].setText(4, text)

    def remove_selected(self):
        if self.rendering:
            return
        for it in self.tree.selectedItems():
            p = it.data(0, Qt.UserRole)
            self.items.pop(p, None)
            self.tree.takeTopLevelItem(self.tree.indexOfTopLevelItem(it))
        self._update_start_enabled()
        self.on_select()

    def clear_all(self):
        if self.rendering:
            return
        self.items.clear()
        self.tree.clear()
        self._update_start_enabled()
        self.on_select()

    def current_path(self):
        it = self.tree.currentItem()
        return it.data(0, Qt.UserRole) if it else None

    def on_select(self):
        p = self.current_path()
        d = self.items.get(p) if p else None
        if not d or not d.get("plan"):
            self.info_label.setText("파일을 선택하면 판별 결과가 여기에 나옵니다." if not d else "판별 중입니다…")
            self.warn_label.hide()
            self.preview_slider.setRange(0, 0)
            self._update_preview_time()
            return
        info, plan = d["info"], d["plan"]
        if plan["mode"] == "unsupported":
            self.info_label.setText("<b>{}</b><br>처리할 수 없는 파일입니다.<br>{}".format(info.get("name"), plan.get("reason", "")))
            self.warn_label.hide()
            return
        lines = ["<b>{}</b>".format(info["name"]),
                 "카메라: {} · {}".format(plan["camera"], MODE_LABEL[plan["mode"]]),
                 "{}×{} → {}×{} · 확대 한계 {}% ({})".format(info["width"], info["height"], plan["out_w"], plan["out_h"],
                                                       plan["max_zoom"], plan["quality"])]
        if info.get("shutter_angle"):
            lines.append("셔터 각도: {:.0f}°".format(info["shutter_angle"]))
        if plan.get("shots"):
            lines.append("샷 {}개 중 고정 샷 {}개".format(plan["shots"]["total"], plan["shots"]["static"]))
        self.info_label.setText("<br>".join(lines))
        if plan["warnings"]:
            self.warn_label.setText("\n".join("※ " + w for w in plan["warnings"]))
            self.warn_label.show()
        else:
            self.warn_label.hide()
        dur = info.get("duration_s") or 0
        if "preview_start" not in d:
            d["preview_start"] = int(dur * 10 / 3) if dur > PREVIEW_SECONDS * 2 else 0
        self.preview_slider.blockSignals(True)
        self.preview_slider.setRange(0, max(0, int((dur - PREVIEW_SECONDS) * 10)))
        self.preview_slider.setValue(d["preview_start"])
        self.preview_slider.blockSignals(False)
        self._update_preview_time()

    def _update_preview_time(self, *_):
        d = self.items.get(self.current_path() or "")
        if d is not None and d.get("plan"):
            d["preview_start"] = self.preview_slider.value()
        s = self.preview_slider.value() / 10.0
        if self.preview_slider.maximum() <= 0 and not self.current_path():
            self.preview_time.setText("구간: -")
        else:
            self.preview_time.setText("{} ~ {}".format(_fmt(s), _fmt(s + PREVIEW_SECONDS)))

    def _update_start_enabled(self):
        ready = any(d.get("plan") and d["plan"]["mode"] != "unsupported" for d in self.items.values())
        self.btn_start.setEnabled(ready and not self.rendering)

    # ---------- 엔진 ----------
    def ensure_engine(self):
        if self.exe:
            return self.exe
        try:
            self.exe = engine.ensure_gyroflow(self.app_dir, log=lambda m: self.bus.message.emit(m))
        except Exception as e:
            self.bus.message.emit("보정 엔진을 찾지 못했습니다: {}".format(e))
            return None
        return self.exe

    # ---------- 미리보기 ----------
    def make_preview(self):
        p = self.current_path()
        d = self.items.get(p) if p else None
        if not d or not d.get("plan") or d["plan"]["mode"] == "unsupported":
            self.preview_status.setText("먼저 판별이 끝난 파일을 선택하세요.")
            return
        if self.preview_holder:
            engine.cancel(self.preview_holder)
        start = self.preview_slider.value() / 10.0
        before = preview_before_plan(d["plan"], start, PREVIEW_SECONDS)
        after = preview_plan(d["plan"], start, PREVIEW_SECONDS)
        self.preview_holder = holder = {}
        self.btn_preview.setEnabled(False)
        self.btn_play.setEnabled(False)
        self.preview_status.setText("미리보기를 만드는 중… (보정 전 → 보정 후)")
        threading.Thread(target=self._preview_worker, args=(before, after, holder), daemon=True).start()

    def _preview_worker(self, before, after, holder):
        exe = self.ensure_engine()
        if not exe:
            self.bus.preview_failed.emit("보정 엔진을 찾지 못했습니다.")
            return
        for plan in (before, after):
            if os.path.exists(plan["output_path"]):
                os.remove(plan["output_path"])
            r = engine.render(exe, plan, holder=holder, log=lambda m: None)
            if holder.get("cancelled"):
                return
            if not r["ok"]:
                self.bus.preview_failed.emit("미리보기를 만들지 못했습니다.")
                return
        self.bus.preview_ready.emit(before["output_path"], after["output_path"])

    def on_preview_ready(self, before, after):
        self.btn_preview.setEnabled(True)
        self.player_before.setSource(QUrl.fromLocalFile(before))
        self.player_after.setSource(QUrl.fromLocalFile(after))
        self.btn_play.setEnabled(True)
        self.preview_status.setText("미리보기 완료 · 같은 3초를 나란히 재생합니다.")
        QTimer.singleShot(300, self.play_preview)

    def on_preview_failed(self, msg):
        self.btn_preview.setEnabled(True)
        self.preview_status.setText(msg)

    def play_preview(self):
        for p in (self.player_before, self.player_after):
            p.setPosition(0)
            p.play()

    # ---------- 일괄 보정 ----------
    def start_batch(self):
        todo = [p for p, d in self.items.items() if d.get("plan") and d["plan"]["mode"] != "unsupported"]
        if not todo:
            return
        existing = [p for p in todo if os.path.exists(self.items[p]["plan"]["output_path"])]
        if existing:
            r = QMessageBox.question(self, APP_TITLE, "이미 결과 파일이 있는 영상이 {}개 있습니다.\n덮어쓸까요? (아니요 = 건너뛰기)".format(len(existing)),
                                     QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel, QMessageBox.No)
            if r == QMessageBox.Cancel:
                return
            if r == QMessageBox.No:
                for p in existing:
                    self._set_status(p, "건너뜀 (결과 있음)")
                todo = [p for p in todo if p not in existing]
        if not todo:
            return
        self.rendering = True
        self.batch = todo
        self.batch_ok = 0
        self.last_output_dir = None
        self.render_holder = {}
        self.btn_start.setEnabled(False)
        self.btn_stop.setEnabled(True)
        for w in (self.level, self.output, self.codec, self.horizon, self.btn_remove, self.btn_clear):
            w.setEnabled(False)
        self.progress.setValue(0)
        threading.Thread(target=self._batch_worker, args=(list(todo), self.render_holder), daemon=True).start()

    def _batch_worker(self, todo, holder):
        exe = self.ensure_engine()
        if exe:
            for i, p in enumerate(todo):
                if holder.get("cancelled"):
                    break
                plan = self.items[p]["plan"]
                self.bus.render_progress.emit(i, 0, 1)
                r = engine.render(exe, plan, holder=holder, log=lambda m: None,
                                  on_progress=lambda dn, tt, i=i: self.bus.render_progress.emit(i, dn, tt))
                self.bus.render_done.emit(i, r)
        self.bus.batch_done.emit()

    def on_render_progress(self, i, done, total):
        n = len(self.batch)
        frac = done / float(total) if total else 0
        self.progress.setValue(int(1000 * (i + frac) / n))
        p = self.batch[i]
        self._set_status(p, "보정 중 {:.0f}%".format(100 * frac))
        self.status.setText("[{}/{}] {} 보정 중…".format(i + 1, n, os.path.basename(p)))

    def on_render_done(self, i, r):
        p = self.batch[i]
        if r.get("cancelled"):
            self._set_status(p, "중지됨")
        elif r["ok"]:
            self.batch_ok += 1
            self._set_status(p, "완료 ({:.0f}초)".format(r["seconds"]))
            self.last_output_dir = os.path.dirname(self.items[p]["plan"]["output_path"])
        else:
            self._set_status(p, "실패")

    def on_batch_done(self):
        self.rendering = False
        self.btn_stop.setEnabled(False)
        for w in (self.level, self.output, self.codec, self.horizon, self.btn_remove, self.btn_clear):
            w.setEnabled(True)
        self._update_start_enabled()
        cancelled = self.render_holder.get("cancelled")
        self.progress.setValue(1000 if not cancelled else self.progress.value())
        self.status.setText("{}: 성공 {} / 전체 {}".format("중지됨" if cancelled else "끝", self.batch_ok, len(self.batch)))
        self.btn_open.setEnabled(bool(self.last_output_dir))

    def stop_batch(self):
        if self.render_holder:
            engine.cancel(self.render_holder)
            self.status.setText("중지하는 중…")

    def open_results(self):
        if self.last_output_dir and os.path.isdir(self.last_output_dir):
            if sys.platform == "darwin":
                subprocess.Popen(["open", self.last_output_dir])
            elif sys.platform == "win32":
                os.startfile(self.last_output_dir)
            else:
                subprocess.Popen(["xdg-open", self.last_output_dir])

    def closeEvent(self, e):
        for h in (self.render_holder, self.preview_holder):
            if h:
                engine.cancel(h)
        super().closeEvent(e)


def _fmt(s):
    s = max(0, s)
    return "{:02d}:{:04.1f}".format(int(s // 60), s % 60)


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("Steady")
    app.setStyleSheet(STYLE)
    w = MainWindow()
    w.show()
    for p in sys.argv[1:]:
        if os.path.exists(p):
            w.add_paths([p])
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
