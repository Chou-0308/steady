"""Steady 맥 앱 화면 (PySide6)."""
import os
import subprocess
import sys
import threading

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtMultimedia import QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QButtonGroup, QCheckBox, QComboBox, QFileDialog,
                               QFrame, QGridLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QMainWindow,
                               QMessageBox, QProgressBar, QPushButton, QRadioButton, QScrollArea, QSlider, QSplitter,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from . import engine
from .pipeline import prepare, replan
from .preview import PreviewManager, clear_cache, zoom_key
from .plan import LEVELS, assign_outputs, find_videos, quality_text

APP_TITLE = "Steady 흔들림 보정"
VERSION = "0.6"
DEFAULT_LEVEL = 3
PREVIEW_LENGTHS = [(20.0, "20초"), (10.0, "10초"), (3.0, "3초")]

LEVEL_DESC = {
    1: "잔떨림만 지움. 핸드헬드 느낌 유지 (인터뷰·다큐)",
    2: "손떨림을 정리하되 움직임은 살림 (브이로그)",
    3: "짐벌로 찍은 느낌 (대부분의 장면, 기본값)",
    4: "걷는 장면도 부드럽게 (워킹샷·따라가기)",
    5: "떠 있는 듯한 움직임 (뛰는 장면·차량)",
}
OUTPUT_CHOICES = [("fhd", "FHD 1920×1080 (권장)"), ("4k", "4K 3840×2160"), ("same", "원본과 같은 해상도")]
CODEC_CHOICES = [("h264", "H.264 10비트 · 고화질 (원본 색·음성 유지)"),
                 ("prores", "ProRes 422 HQ · 편집용 (원본 음성, 용량 큼)"),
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
    prev_ready = Signal(str, int, str, str)     # kind, level, key, path
    prev_state = Signal(str, object, bool)      # text, ready levels, busy
    zoom_ready = Signal(object, float)          # zoom_key, 확대율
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
        self.rendering = False
        self.app_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.pm = PreviewManager(self.ensure_engine,
                                 lambda k, lv, key, p: self.bus.prev_ready.emit(k, lv or 0, key, p),
                                 lambda t, r, b: self.bus.prev_state.emit(t, r, b),
                                 lambda k, z: self.bus.zoom_ready.emit(k, z))
        self.pv = {"path": None, "bkey": None, "akeys": {}, "after_level": None}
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
        self.tree.setHeaderLabels(["파일", "카메라", "보정 방식", "강도", "출력", "상태"])
        self.tree.setRootIsDecorated(False)
        self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tree.setAlternatingRowColors(True)
        h = self.tree.header()
        h.setSectionResizeMode(0, QHeaderView.Stretch)
        for c in range(1, 6):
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

        pv = QGroupBox("실시간 프리뷰")
        pg = QGridLayout(pv)
        self.player_before, self.video_before = self._make_player()
        self.player_after, self.video_after = self._make_player()
        cap1 = QLabel("보정 전")
        self.cap_after = QLabel("보정 후")
        for c in (cap1, self.cap_after):
            c.setObjectName("videoCaption")
        pg.addWidget(cap1, 0, 0)
        pg.addWidget(self.cap_after, 0, 1)
        pg.addWidget(self.video_before, 1, 0)
        pg.addWidget(self.video_after, 1, 1)
        prow = QHBoxLayout()
        prow.addWidget(QLabel("구간"))
        self.preview_len = QComboBox()
        for sec, label in PREVIEW_LENGTHS:
            self.preview_len.addItem(label, sec)
        prow.addWidget(self.preview_len)
        prow.addWidget(QLabel("시작 위치"))
        self.preview_slider = QSlider(Qt.Horizontal)
        self.preview_slider.setRange(0, 0)
        prow.addWidget(self.preview_slider, 1)
        self.preview_time = QLabel("-")
        prow.addWidget(self.preview_time)
        pg.addLayout(prow, 2, 0, 1, 2)
        prow2 = QHBoxLayout()
        self.btn_play = QPushButton("❚❚ 일시정지")
        self.btn_play.setEnabled(False)
        self.auto_preview = QCheckBox("자동 프리뷰")
        self.auto_preview.setChecked(True)
        self.auto_preview.setToolTip("파일·구간·강도를 바꾸면 바로 프리뷰를 만듭니다")
        self.btn_preview = QPushButton("프리뷰 만들기")
        self.level_chips = QLabel("")
        self.level_chips.setTextFormat(Qt.RichText)
        prow2.addWidget(self.btn_play)
        prow2.addWidget(self.auto_preview)
        prow2.addWidget(self.btn_preview)
        prow2.addSpacing(12)
        prow2.addWidget(QLabel("준비된 강도"))
        prow2.addWidget(self.level_chips)
        prow2.addStretch()
        pg.addLayout(prow2, 3, 0, 1, 2)
        self.preview_status = QLabel("파일을 고르면 프리뷰를 만듭니다. 강도 슬라이더를 움직이면 바로 바뀝니다.")
        self.preview_status.setStyleSheet("color:#5b6475;")
        pg.addWidget(self.preview_status, 4, 0, 1, 2)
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
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        settings = QWidget()
        rv = QVBoxLayout(settings)
        rv.setContentsMargins(0, 0, 4, 0)
        scroll.setWidget(settings)
        rbox.addWidget(scroll, 1)

        g1 = QGroupBox("보정 강도 (파일마다 따로)")
        g1v = QVBoxLayout(g1)
        self.level_target = QLabel()
        self.level_target.setWordWrap(True)
        g1v.addWidget(self.level_target)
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
        self.btn_level_all = QPushButton("모든 파일에 이 강도 적용")
        g1v.addWidget(self.btn_level_all)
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
        for box in (self.output, self.codec):
            box.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            box.setMinimumContentsLength(18)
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
        p.setLoops(QMediaPlayer.Infinite)
        return p, w

    def _connect(self):
        self.btn_add_files.clicked.connect(self.pick_files)
        self.btn_add_folder.clicked.connect(self.pick_folder)
        self.btn_remove.clicked.connect(self.remove_selected)
        self.btn_clear.clicked.connect(self.clear_all)
        self.tree.itemSelectionChanged.connect(self.on_select)
        self.level.valueChanged.connect(self.on_level_changed)
        self.btn_level_all.clicked.connect(self.apply_level_to_all)
        self.output.currentIndexChanged.connect(self.on_options_changed)
        self.codec.currentIndexChanged.connect(self.on_options_changed)
        self.horizon.toggled.connect(self.on_options_changed)
        self.dest_custom.toggled.connect(self.on_dest_toggled)
        self.preview_slider.valueChanged.connect(self._on_preview_slider)
        self.preview_len.currentIndexChanged.connect(self._on_preview_len)
        self.btn_preview.clicked.connect(lambda: self.request_preview(force=True))
        self.btn_play.clicked.connect(self.toggle_play)
        self.player_after.mediaStatusChanged.connect(self._on_after_status)
        self.preview_debounce = QTimer(self)
        self.preview_debounce.setSingleShot(True)
        self.preview_debounce.setInterval(700)
        self.preview_debounce.timeout.connect(self.request_preview)
        self.sync_timer = QTimer(self)
        self.sync_timer.setInterval(400)
        self.sync_timer.timeout.connect(self._sync_players)
        self.sync_timer.start()
        self.btn_start.clicked.connect(self.start_batch)
        self.btn_stop.clicked.connect(self.stop_batch)
        self.btn_open.clicked.connect(self.open_results)
        b = self.bus
        b.probed.connect(self.on_probed)
        b.probe_progress.connect(lambda p, v: self._set_status(p, "분석 중 {}%".format(v)))
        b.render_progress.connect(self.on_render_progress)
        b.render_done.connect(self.on_render_done)
        b.batch_done.connect(self.on_batch_done)
        b.prev_ready.connect(self.on_prev_ready, Qt.QueuedConnection)
        b.prev_state.connect(self.on_prev_state, Qt.QueuedConnection)
        b.zoom_ready.connect(self.on_zoom_ready, Qt.QueuedConnection)
        b.message.connect(self.status.setText)

    # ---------- 옵션 ----------
    def opts(self, path=None):
        """출력 설정은 모든 파일 공통, 강도는 파일마다."""
        d = self.items.get(path) if path else None
        return dict(level=d["level"] if d else self.level.value(), output=self.output.currentData(),
                    codec=self.codec.currentData(), horizon=self.horizon.isChecked(),
                    out_dir=self.custom_dir if self.dest_custom.isChecked() else None)

    def selected_paths(self):
        return [it.data(0, Qt.UserRole) for it in self.tree.selectedItems()]

    def on_level_changed(self, value):
        self._apply_level(self.selected_paths(), value)

    def apply_level_to_all(self):
        self._apply_level(list(self.items), self.level.value())
        self.status.setText("모든 파일의 강도를 {}단계로 맞췄습니다.".format(self.level.value()))

    def _apply_level(self, paths, value):
        for p in paths:
            self.items[p]["level"] = value
        self._replan(paths)

    def _show_level(self):
        """선택한 파일의 강도를 슬라이더에 보여 준다."""
        sel = self.selected_paths()
        cur = self.items.get(self.current_path() or "")
        if cur:
            self.level.blockSignals(True)
            self.level.setValue(cur["level"])
            self.level.blockSignals(False)
        if not self.items:
            text = "파일을 넣으면 파일마다 강도를 정할 수 있습니다."
        elif not sel:
            text = "강도를 바꿀 파일을 목록에서 고르세요."
        elif len(sel) == 1:
            text = "선택한 파일에 적용: <b>{}</b>".format(os.path.basename(sel[0]))
        else:
            mixed = len({self.items[p]["level"] for p in sel}) > 1
            text = "선택한 파일 <b>{}개</b>에 함께 적용{}".format(len(sel), " (지금은 강도가 서로 다름)" if mixed else "")
        self.level_target.setText(text)
        self.level.setEnabled(bool(sel) and not self.rendering)
        self.btn_level_all.setEnabled(len(self.items) > 1 and not self.rendering)
        self._update_level_text()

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
        self._replan(list(self.items))

    def _replan(self, paths):
        for p in paths:
            d = self.items[p]
            if d.get("info") and d.get("plan"):
                o = self.opts(p)
                d["plan"] = replan(d["info"], d["plan"], o["level"], o["output"], o["codec"], o["horizon"], o["out_dir"])
                if d["plan"]["mode"] != "unsupported":
                    d["status"], d["reason"] = "준비됨", None
        self._assign_outputs()
        for p in paths:
            self._refresh_row(p)
        self.on_select()
        if self.pv["path"] and self.pv["path"] == self.current_path() and self.auto_preview.isChecked():
            self.request_preview()

    def _assign_outputs(self):
        assign_outputs([d["plan"] for d in self.items.values() if d.get("plan")])
        names = [os.path.basename(p) for p in self.items]
        for p, d in self.items.items():  # 이름이 같은 파일은 폴더 이름으로 구분
            name = os.path.basename(p)
            d["item"].setText(0, "{}  ({})".format(name, os.path.basename(os.path.dirname(p))) if names.count(name) > 1 else name)

    def on_zoom_ready(self, key, zoom):
        d = self.items.get(key[0])
        if d:
            d.setdefault("zooms", {})[key] = zoom
            if self.current_path() == key[0]:
                self._show_info(d)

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
            it = QTreeWidgetItem([os.path.basename(p), "", "", "", "", "판별 대기"])
            it.setData(0, Qt.UserRole, p)
            it.setToolTip(0, p)
            self.tree.addTopLevelItem(it)
            self.items[p] = {"item": it, "info": None, "plan": None, "status": "판별 대기",
                             "level": DEFAULT_LEVEL, "reason": None}
        if not self.tree.selectedItems():
            self.tree.setCurrentItem(self.items[new[0]]["item"])
        threading.Thread(target=self._probe_worker, args=(new, self.opts()), daemon=True).start()
        self._show_level()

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
        if plan["mode"] != "unsupported":  # 판별하는 동안 바뀐 설정까지 반영
            o = self.opts(path)
            plan = replan(info, plan, o["level"], o["output"], o["codec"], o["horizon"], o["out_dir"])
        d["info"], d["plan"] = info, plan
        d["status"] = "처리 불가" if plan["mode"] == "unsupported" else "준비됨"
        self._assign_outputs()
        self._refresh_row(path)
        self._update_start_enabled()
        if self.current_path() == path:
            self.on_select()

    def _refresh_row(self, path):
        d = self.items[path]
        it, plan = d["item"], d.get("plan") or {}
        it.setText(1, plan.get("camera", ""))
        it.setText(2, MODE_LABEL.get(plan.get("mode"), ""))
        if plan.get("mode") != "unsupported":
            it.setText(3, "{} {}".format(d["level"], LEVELS[d["level"]]["name"]))
        if plan.get("out_w"):
            it.setText(4, "{}×{}".format(plan["out_w"], plan["out_h"]))
        self._show_status(d)

    def _show_status(self, d):
        it, reason = d["item"], d.get("reason")
        it.setText(5, d["status"])
        it.setToolTip(5, reason or "")
        it.setForeground(5, QBrush(QColor("#d23b3b")) if reason else QBrush())

    def _set_status(self, path, text, reason=None):
        d = self.items.get(path)
        if d:
            d["status"], d["reason"] = text, reason
            self._show_status(d)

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
        self._show_level()
        self._show_info(d)
        if not d or not d.get("plan") or d["plan"]["mode"] == "unsupported":
            self.preview_slider.setRange(0, 0)
            self._update_preview_time()
            return
        self._setup_preview_slider(d)
        if self.pv["path"] != p and self.auto_preview.isChecked() and not self.rendering:
            self.request_preview()

    def _show_info(self, d):
        self.warn_label.hide()
        if not d or not d.get("plan"):
            self.info_label.setText("파일을 선택하면 판별 결과가 여기에 나옵니다." if not d else "판별 중입니다…")
            return
        info, plan = d["info"], d["plan"]
        if plan["mode"] == "unsupported":
            self.info_label.setText("<b>{}</b><br>처리할 수 없는 파일입니다.<br>{}".format(info.get("name"), plan.get("reason", "")))
            return
        lines = ["<b>{}</b>".format(info["name"]),
                 "카메라: {} · {}".format(plan["camera"], MODE_LABEL[plan["mode"]]),
                 "{}×{} → {}×{}".format(info["width"], info["height"], plan["out_w"], plan["out_h"])]
        warnings = list(plan["warnings"])
        zoom = d.get("zooms", {}).get(zoom_key(info["path"], d["level"], self.opts()))
        if zoom:
            text, lossy = quality_text(plan, zoom)
            lines.append(text)
            if lossy and info["width"] >= 3840 and plan["out_w"] >= 3840:
                warnings.append("이 클립은 FHD로 출력하면 더 선명합니다.")
        elif plan["mode"] == "gyro":
            lines.append("실제 확대: 프리뷰를 만들면 계산됩니다")
        else:
            warnings.append("영상 분석 보정은 프리뷰와 최종본의 확대가 조금 다를 수 있음")
        if info.get("shutter_angle"):
            lines.append("셔터 각도: {:.0f}°".format(info["shutter_angle"]))
        if plan.get("shots"):
            lines.append("샷 {}개 중 고정 샷 {}개".format(plan["shots"]["total"], plan["shots"]["static"]))
        lines.append("저장 이름: {}".format(os.path.basename(plan["output_path"])))
        self.info_label.setText("<br>".join(lines))
        if d.get("reason"):
            warnings.insert(0, "보정 실패: " + d["reason"])
        if warnings:
            self.warn_label.setText("\n".join("※ " + w for w in warnings))
            self.warn_label.show()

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

    # ---------- 실시간 프리뷰 ----------
    def preview_seconds(self):
        return float(self.preview_len.currentData())

    def _setup_preview_slider(self, d):
        dur = d["info"].get("duration_s") or 0
        sec = self.preview_seconds()
        if "preview_start" not in d:
            d["preview_start"] = int(max(0, dur / 3 - sec / 2) * 10) if dur > sec * 1.5 else 0
        self.preview_slider.blockSignals(True)
        self.preview_slider.setRange(0, max(0, int((dur - sec) * 10)))
        self.preview_slider.setValue(min(d["preview_start"], self.preview_slider.maximum()))
        self.preview_slider.blockSignals(False)
        self._update_preview_time()

    def _update_preview_time(self):
        s = self.preview_slider.value() / 10.0
        dur = 0
        d = self.items.get(self.current_path() or "")
        if d and d.get("info"):
            dur = d["info"].get("duration_s") or 0
        self.preview_time.setText("{} ~ {}".format(_fmt(s), _fmt(min(dur, s + self.preview_seconds()) if dur else s + self.preview_seconds())))

    def _on_preview_slider(self, *_):
        d = self.items.get(self.current_path() or "")
        if d is not None and d.get("plan"):
            d["preview_start"] = self.preview_slider.value()
        self._update_preview_time()
        if self.auto_preview.isChecked():
            self.preview_debounce.start()

    def _on_preview_len(self, *_):
        d = self.items.get(self.current_path() or "")
        if d and d.get("info"):
            self._setup_preview_slider(d)
        if self.auto_preview.isChecked():
            self.preview_debounce.start()

    def request_preview(self, force=False):
        if self.rendering:
            return
        p = self.current_path()
        d = self.items.get(p) if p else None
        if not d or not d.get("plan") or d["plan"]["mode"] == "unsupported":
            return
        o = self.opts(p)
        start = self.preview_slider.value() / 10.0
        akeys, bkey = self.pm.request(d["info"], d["plan"], o, start, self.preview_seconds(), o["level"])
        changed = (bkey != self.pv["bkey"])
        self.pv.update(path=p, bkey=bkey, akeys=akeys)
        if changed:
            for pl in (self.player_before, self.player_after):
                pl.stop()
                pl.setSource(QUrl())
            self.pv["after_level"] = None
            self.cap_after.setText("보정 후")

    def on_prev_ready(self, kind, level, key, path):
        if kind == "before" and key == self.pv["bkey"]:
            self._set_player(self.player_before, path)
        elif kind == "after" and self.pv["akeys"].get(level) == key and level == self.level.value():
            if self.pv["after_level"] != (level, key):
                self.pv["after_level"] = (level, key)
                self.cap_after.setText("보정 후 · {}단계 {}".format(level, LEVELS[level]["name"]))
                self._set_player(self.player_after, path)

    def _set_player(self, player, path):
        pos = self.player_before.position() if player is self.player_after else 0
        player.setSource(QUrl.fromLocalFile(path))
        player.setProperty("seek_to", pos)
        if player is self.player_before:
            player.play()
            if self.player_after.source().isValid():
                self.player_after.setPosition(0)
                self.player_after.play()
        self.btn_play.setEnabled(True)
        self.btn_play.setText("❚❚ 일시정지")

    def _on_after_status(self, status):
        if status == QMediaPlayer.LoadedMedia:
            self.player_after.setPosition(self.player_before.position() if self.player_before.source().isValid() else 0)
            if self.player_before.playbackState() != QMediaPlayer.PausedState:
                self.player_after.play()

    def _sync_players(self):
        a, b = self.player_before, self.player_after
        if a.playbackState() == QMediaPlayer.PlayingState and b.playbackState() == QMediaPlayer.PlayingState:
            if abs(a.position() - b.position()) > 120:
                b.setPosition(a.position())

    def on_prev_state(self, text, ready, busy):
        self.preview_status.setText(text)
        cur = self.level.value()
        chips = []
        for n in sorted(LEVELS):
            color = "#2f6fed" if n in ready else "#c3c8d2"
            weight = "700" if n == cur else "400"
            chips.append('<span style="color:{};font-weight:{};">{}</span>'.format(color, weight, n))
        self.level_chips.setText(" ".join(chips))

    def toggle_play(self):
        playing = self.player_before.playbackState() == QMediaPlayer.PlayingState
        for p in (self.player_before, self.player_after):
            if p.source().isValid():
                p.pause() if playing else p.play()
        self.btn_play.setText("▶ 재생" if playing else "❚❚ 일시정지")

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
        self.pm.stop()
        self.preview_status.setText("보정하는 동안 프리뷰는 멈춥니다.")
        self.rendering = True
        self.batch = todo
        self.batch_ok = 0
        self.failed = []
        self.last_output_dir = None
        self.render_holder = {}
        self.btn_start.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self._lock_controls(True)
        self.progress.setValue(0)
        threading.Thread(target=self._batch_worker, args=(list(todo), self.render_holder), daemon=True).start()

    def _lock_controls(self, on):
        for w in (self.output, self.codec, self.horizon, self.dest_beside, self.dest_custom, self.btn_remove, self.btn_clear):
            w.setEnabled(not on)
        self._show_level()

    def _batch_worker(self, todo, holder):
        exe = self.ensure_engine()
        if exe:
            for i, p in enumerate(todo):
                if holder.get("cancelled"):
                    break
                plan = self.items[p]["plan"]
                self.bus.render_progress.emit(i, 0, 1)
                r = engine.render(exe, plan, holder=holder, log=lambda m: None, duration_s=self.items[p]["info"].get("duration_s"),
                                  on_progress=lambda dn, tt, i=i: self.bus.render_progress.emit(i, dn, tt))
                self.bus.render_done.emit(i, r)
        else:
            for i in range(len(todo)):
                self.bus.render_done.emit(i, {"ok": False, "reason": "보정 엔진(Gyroflow)을 찾지 못함 → 앱을 다시 설치해 주세요"})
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
            self.failed.append(p)
            self._set_status(p, "실패: " + r["reason"].split(" (")[0].split(" →")[0], r["reason"])
            if self.current_path() == p:
                self._show_info(self.items[p])

    def on_batch_done(self):
        self.rendering = False
        self.btn_stop.setEnabled(False)
        self._lock_controls(False)
        self.preview_status.setText("프리뷰를 다시 보려면 [프리뷰 만들기]를 누르세요.")
        self._update_start_enabled()
        cancelled = self.render_holder.get("cancelled")
        self.progress.setValue(1000 if not cancelled else self.progress.value())
        text = "{}: 성공 {} / 전체 {}".format("중지됨" if cancelled else "끝", self.batch_ok, len(self.batch))
        if self.failed:
            text += "\n실패 {}개 · {}: {}".format(len(self.failed), os.path.basename(self.failed[0]), self.items[self.failed[0]]["reason"])
        self.status.setText(text)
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
        self.pm.stop()
        if self.render_holder:
            engine.cancel(self.render_holder)
        clear_cache()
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
