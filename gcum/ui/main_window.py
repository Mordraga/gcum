"""
main_window.py — GCUM's main window. Heart-monitor aesthetic: black
background, green trace, because obviously.

Polls the engine's snapshot() on a QTimer rather than touching engine
internals directly from the UI thread.
"""

from __future__ import annotations

import time

from PySide6.QtCore import Qt, QSettings, QTimer
from PySide6.QtGui import QColor, QKeySequence, QPainter, QPainterPath, QPen, QShortcut
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QProgressBar,
    QPushButton,
    QSlider,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..core.engine import GcumEngine
from ..core.mapping import MappingConfig

BG = "#0f0a0c"
BG_RAISED = "#1a1015"      # inputs/buttons/panels - one step up from BG
BORDER = "#3a2530"         # subtle borders on panels/inputs
FG = "#ff009d"
FG_DIM = "#1e6b34"
WARN = "#ff3b3b"
TEXT = "#c8ffd4"


class PulseGraph(QWidget):
    """Simple heart-monitor-style scrolling line graph."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(160)
        self._history: list[tuple[float, float, int]] = []

    def set_history(self, history) -> None:
        self._history = list(history)
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt override)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.fillRect(self.rect(), QColor(BG))

        w, h = self.width(), self.height()
        if len(self._history) < 2:
            return

        times = [t for t, _, _ in self._history]
        t_min, t_max = times[0], times[-1]
        t_span = max(t_max - t_min, 1e-6)

        # strength trace (0-20 -> full height)
        path = QPainterPath()
        for i, (t, _v, s) in enumerate(self._history):
            x = (t - t_min) / t_span * w
            y = h - (s / 20.0) * h
            if i == 0:
                path.moveTo(x, y)
            else:
                path.lineTo(x, y)

        pen = QPen(QColor(FG))
        pen.setWidth(2)
        painter.setPen(pen)
        painter.drawPath(path)

        # baseline
        painter.setPen(QPen(QColor(FG_DIM), 1, Qt.DashLine))
        painter.drawLine(0, h - 1, w, h - 1)


class MainWindow(QMainWindow):
    ERROR_BANNER_TTL = 8.0  # seconds an error stays shown after it last recurred

    def __init__(self, engine: GcumEngine):
        super().__init__()
        self.engine = engine
        self.setWindowTitle("GCUM")
        self.resize(720, 560)
        self._build_ui()

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(100)  # 10hz UI refresh, independent of data rate

        # Escape is the panic button - works no matter what's focused
        self.kill_shortcut = QShortcut(QKeySequence(Qt.Key_Escape), self)
        self.kill_shortcut.activated.connect(self.engine.emergency_stop)

    # ---- ui construction -------------------------------------------

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)

        self.kill_button = QPushButton("EMERGENCY STOP  (Esc)")
        self.kill_button.setMinimumHeight(48)
        self.kill_button.setStyleSheet(
            f"background-color: {WARN}; color: white; font-weight: bold; font-size: 16px;"
        )
        self.kill_button.clicked.connect(self._toggle_kill)
        root.addWidget(self.kill_button)

        self.status_label = QLabel("connecting...")
        self.status_label.setStyleSheet(f"color: {TEXT}; font-weight: bold;")
        root.addWidget(self.status_label)

        # surfaces the latest connection/lovense problem with an actionable
        # tip - important once this runs packaged with no visible terminal
        self.error_banner = QLabel()
        self.error_banner.setObjectName("errorBanner")
        self.error_banner.setWordWrap(True)
        self.error_banner.setVisible(False)
        root.addWidget(self.error_banner)

        tabs = QTabWidget()
        live_tab = QWidget()
        live_layout = QVBoxLayout(live_tab)
        settings_tab = QWidget()
        settings_layout = QVBoxLayout(settings_tab)

        self.graph = PulseGraph()
        live_layout.addWidget(self.graph)

        # personal preference cap, not a safety feature (that's the kill
        # switch above) - just "how strong do I want this to ever get"
        ceiling_row = QHBoxLayout()
        ceiling_label = QLabel("max intensity")
        ceiling_label.setStyleSheet(f"color: {TEXT};")
        ceiling_label.setToolTip("Hard cap on toy strength, no matter what the printer is doing. Turn down if it's too much, up if you want the full range.")
        self.ceiling_slider = QSlider(Qt.Horizontal)
        self.ceiling_slider.setRange(0, 20)
        self.ceiling_slider.setValue(self.engine.max_output_strength)
        self.ceiling_slider.setToolTip(ceiling_label.toolTip())
        self.ceiling_slider.valueChanged.connect(self._apply_ceiling)
        self.ceiling_value_label = QLabel(str(self.engine.max_output_strength))
        self.ceiling_value_label.setStyleSheet(f"color: {FG}; font-family: monospace;")
        self.ceiling_value_label.setMinimumWidth(24)
        ceiling_row.addWidget(ceiling_label)
        ceiling_row.addWidget(self.ceiling_slider)
        ceiling_row.addWidget(self.ceiling_value_label)
        live_layout.addLayout(ceiling_row)

        # connection panel — lets users point GCUM at their own
        # moonraker/klipper host and Lovense Connect host without editing code
        conn_box = QGroupBox("connection")
        conn_form = QFormLayout(conn_box)

        settings = QSettings("gcum", "gcum")

        self.moonraker_host_edit = QLineEdit()
        self.moonraker_host_edit.setPlaceholderText("e.g. 192.168.1.50")
        self.moonraker_host_edit.setText(
            settings.value("moonraker_host", self.engine._moonraker.host)
        )
        self.moonraker_port_spin = QSpinBox()
        self.moonraker_port_spin.setRange(1, 65535)
        self.moonraker_port_spin.setValue(
            int(settings.value("moonraker_port", self.engine._moonraker.port))
        )

        lovense_host_default = self.engine._lovense.cfg.host
        lovense_port_default = self.engine._lovense.cfg.port
        self.lovense_host_edit = QLineEdit()
        self.lovense_host_edit.setPlaceholderText("e.g. 192.168.1.20")
        self.lovense_host_edit.setText(
            settings.value("lovense_host", lovense_host_default)
        )
        self.lovense_port_spin = QSpinBox()
        self.lovense_port_spin.setRange(1, 65535)
        self.lovense_port_spin.setValue(
            int(settings.value("lovense_port", lovense_port_default))
        )

        # IPs are masked by default - no real reason to show them, but some
        # people don't like their LAN address visible on screen/streams
        self.moonraker_host_edit.setEchoMode(QLineEdit.Password)
        self.lovense_host_edit.setEchoMode(QLineEdit.Password)

        conn_form.addRow("moonraker/klipper IP", self.moonraker_host_edit)
        conn_form.addRow("moonraker/klipper port", self.moonraker_port_spin)
        conn_form.addRow("lovense app IP", self.lovense_host_edit)
        conn_form.addRow("lovense app port", self.lovense_port_spin)

        self.show_ips_box = QCheckBox("show IP addresses")
        self.show_ips_box.setChecked(False)
        self.show_ips_box.stateChanged.connect(self._toggle_ip_visibility)
        conn_form.addRow(self.show_ips_box)

        self.connect_button = QPushButton("connect")
        self.connect_button.clicked.connect(self._apply_connection)
        conn_form.addRow(self.connect_button)

        settings_layout.addWidget(conn_box)

        # apply saved/default connection settings on startup
        self._apply_connection()

        readout_row = QHBoxLayout()
        self.velocity_label = QLabel("velocity: -- mm/s")
        self.cap_label = QLabel("cap: -- mm/s")
        self.strength_label = QLabel("strength: --/20")
        self.state_label = QLabel("print: --")
        for lbl in (self.velocity_label, self.cap_label, self.strength_label, self.state_label):
            lbl.setStyleSheet(f"color: {FG}; font-family: monospace; font-size: 14px;")
            readout_row.addWidget(lbl)
        live_layout.addLayout(readout_row)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setTextVisible(True)
        self.progress_bar.setFormat("%p%% of the way there")
        live_layout.addWidget(self.progress_bar)

        # config panel
        config_box = QGroupBox("mapping config")
        form = QFormLayout(config_box)

        self.profile_combo = QComboBox()
        self.profile_combo.addItem("speed — how fast it's moving", "velocity")
        self.profile_combo.addItem("fluidity — how smooth the path is", "fluidity")
        self.profile_combo.addItem("mix of both", "mix")
        idx = self.profile_combo.findData(self.engine._mapper.cfg.profile)
        self.profile_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.profile_combo.setToolTip(
            "What drives intensity: raw speed, how consistent the toolhead's "
            "direction is (smooth curves score high, jerky zigzag infill scores "
            "low), or a blend of both."
        )
        self.profile_combo.currentIndexChanged.connect(self._apply_config)
        form.addRow("intensity driven by", self.profile_combo)

        mix_widget = QWidget()
        mix_layout = QHBoxLayout(mix_widget)
        mix_layout.setContentsMargins(0, 0, 0, 0)
        mix_tip = "Only used when \"mix of both\" is selected above - how much weight fluidity gets vs. speed."
        speed_lbl = QLabel("speed")
        speed_lbl.setStyleSheet(f"color: {TEXT};")
        fluidity_lbl = QLabel("fluidity")
        fluidity_lbl.setStyleSheet(f"color: {TEXT};")
        self.mix_slider = QSlider(Qt.Horizontal)
        self.mix_slider.setRange(0, 100)
        self.mix_slider.setValue(round(self.engine._mapper.cfg.mix_ratio * 100))
        self.mix_slider.setEnabled(self.engine._mapper.cfg.profile == "mix")
        self.mix_slider.setToolTip(mix_tip)
        self.mix_slider.valueChanged.connect(self._apply_config)
        mix_layout.addWidget(speed_lbl)
        mix_layout.addWidget(self.mix_slider)
        mix_layout.addWidget(fluidity_lbl)
        mix_widget.setToolTip(mix_tip)
        form.addRow("mix balance", mix_widget)

        self.min_v = QDoubleSpinBox()
        self.min_v.setRange(0, 500)
        self.min_v.setValue(self.engine._mapper.cfg.min_velocity)
        self.min_v.setToolTip("The printer has to move at least this fast (mm/s) before the toy turns on at all. Raise this to ignore slow travel moves.")

        self.use_printer_cap_box = QCheckBox("scale off my printer's own top speed")
        self.use_printer_cap_box.setChecked(self.engine._mapper.cfg.use_printer_cap)
        self.use_printer_cap_box.setToolTip("When on, 100% intensity = your printer's configured max speed, read live from Klipper. Turn off to set a fixed speed yourself below.")
        self.use_printer_cap_box.stateChanged.connect(self._apply_config)

        self.max_v = QDoubleSpinBox()
        self.max_v.setRange(1, 500)
        self.max_v.setValue(self.engine._mapper.cfg.max_velocity)
        self.max_v.setEnabled(not self.engine._mapper.cfg.use_printer_cap)
        self.max_v.setToolTip("Speed (mm/s) that counts as 100% intensity. Only used when the box above is off.")
        self.use_printer_cap_box.stateChanged.connect(
            lambda state: self.max_v.setEnabled(not bool(state))
        )

        # "EMA alpha" means nothing to most people - present it as a
        # smooth<->snappy feel instead, alpha = slider% / 100
        smoothing_widget = QWidget()
        smoothing_layout = QHBoxLayout(smoothing_widget)
        smoothing_layout.setContentsMargins(0, 0, 0, 0)
        smoothing_tip = "How quickly intensity reacts to speed changes. Smooth = gentle rolling waves. Snappy = reacts to every move almost instantly."
        smooth_lbl = QLabel("smooth")
        smooth_lbl.setStyleSheet(f"color: {TEXT};")
        snappy_lbl = QLabel("snappy")
        snappy_lbl.setStyleSheet(f"color: {TEXT};")
        self.smoothing_slider = QSlider(Qt.Horizontal)
        self.smoothing_slider.setRange(1, 100)
        self.smoothing_slider.setValue(round(self.engine._mapper.cfg.ema_alpha * 100))
        self.smoothing_slider.setToolTip(smoothing_tip)
        self.smoothing_slider.valueChanged.connect(self._apply_config)
        self.smoothing_desc_label = QLabel(self._smoothing_descriptor(self.engine._mapper.cfg.ema_alpha))
        self.smoothing_desc_label.setStyleSheet(f"color: {FG}; font-family: monospace;")
        self.smoothing_desc_label.setMinimumWidth(90)
        smoothing_layout.addWidget(smooth_lbl)
        smoothing_layout.addWidget(self.smoothing_slider)
        smoothing_layout.addWidget(snappy_lbl)
        smoothing_layout.addWidget(self.smoothing_desc_label)
        smoothing_widget.setToolTip(smoothing_tip)

        for widget in (self.min_v, self.max_v):
            widget.valueChanged.connect(self._apply_config)

        form.addRow("won't buzz below (mm/s)", self.min_v)
        form.addRow(self.use_printer_cap_box)
        form.addRow("fixed top speed (mm/s)", self.max_v)
        form.addRow("response feel", smoothing_widget)

        self.dry_run_box = QCheckBox("dry run (don't actually send to toy)")
        self.dry_run_box.setChecked(self.engine.dry_run)
        self.dry_run_box.setToolTip("When on, GCUM computes everything as normal but never actually sends commands to the toy. Safe for testing your setup.")
        self.dry_run_box.stateChanged.connect(self._toggle_dry_run)
        form.addRow(self.dry_run_box)

        settings_layout.addWidget(config_box)
        settings_layout.addStretch(1)

        # actions
        action_row = QHBoxLayout()
        self.test_button = QPushButton("test pulse")
        self.test_button.clicked.connect(lambda: self.engine.test_pulse())
        action_row.addWidget(self.test_button)
        live_layout.addLayout(action_row)
        live_layout.addStretch(1)

        tabs.addTab(live_tab, "Live")
        tabs.addTab(settings_tab, "Settings")
        root.addWidget(tabs)

        self.setStyleSheet(self._stylesheet())

    @staticmethod
    def _stylesheet() -> str:
        return f"""
            QMainWindow, QWidget {{
                background-color: {BG};
                color: {TEXT};
            }}

            QGroupBox {{
                background-color: {BG_RAISED};
                border: 1px solid {BORDER};
                border-radius: 6px;
                margin-top: 14px;
                padding: 10px 8px 8px 8px;
                font-weight: bold;
            }}
            QGroupBox::title {{
                subcontrol-origin: margin;
                left: 10px;
                padding: 0 4px;
                color: {FG};
            }}

            QPushButton {{
                background-color: {BG_RAISED};
                color: {TEXT};
                border: 1px solid {BORDER};
                border-radius: 5px;
                padding: 6px 14px;
            }}
            QPushButton:hover {{
                border-color: {FG};
            }}
            QPushButton:pressed {{
                background-color: {BORDER};
            }}
            QPushButton:disabled {{
                color: {FG_DIM};
                border-color: {BORDER};
            }}

            QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox {{
                background-color: {BG_RAISED};
                color: {TEXT};
                border: 1px solid {BORDER};
                border-radius: 4px;
                padding: 3px 6px;
            }}
            QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {{
                border-color: {FG};
            }}
            QComboBox QAbstractItemView {{
                background-color: {BG_RAISED};
                color: {TEXT};
                selection-background-color: {FG};
                selection-color: {BG};
            }}

            QSlider::groove:horizontal {{
                height: 4px;
                background: {BORDER};
                border-radius: 2px;
            }}
            QSlider::handle:horizontal {{
                width: 14px;
                height: 14px;
                margin: -6px 0;
                background: {FG};
                border-radius: 7px;
            }}
            QSlider::sub-page:horizontal {{
                background: {FG_DIM};
                border-radius: 2px;
            }}

            QCheckBox::indicator {{
                width: 14px;
                height: 14px;
                border: 1px solid {BORDER};
                border-radius: 3px;
                background-color: {BG_RAISED};
            }}
            QCheckBox::indicator:checked {{
                background-color: {FG};
                border-color: {FG};
            }}

            QTabWidget::pane {{
                border: 1px solid {BORDER};
                border-radius: 6px;
                top: -1px;
            }}
            QTabBar::tab {{
                background: {BG_RAISED};
                color: {TEXT};
                border: 1px solid {BORDER};
                border-bottom: none;
                border-top-left-radius: 5px;
                border-top-right-radius: 5px;
                padding: 6px 16px;
                margin-right: 2px;
            }}
            QTabBar::tab:selected {{
                background: {BG};
                color: {FG};
                border-color: {FG};
            }}
            QTabBar::tab:hover {{
                color: {FG};
            }}

            QProgressBar {{
                background-color: {BG_RAISED};
                color: {TEXT};
                border: 1px solid {FG_DIM};
                border-radius: 3px;
                text-align: center;
            }}
            QProgressBar::chunk {{
                background-color: {FG};
            }}

            QLabel#errorBanner {{
                background-color: #2a1216;
                color: {WARN};
                border: 1px solid {WARN};
                border-radius: 4px;
                padding: 6px 10px;
            }}
        """

    # ---- connection wiring ---------------------------------------------

    def _apply_connection(self) -> None:
        moonraker_host = self.moonraker_host_edit.text().strip()
        moonraker_port = self.moonraker_port_spin.value()
        lovense_host = self.lovense_host_edit.text().strip()
        lovense_port = self.lovense_port_spin.value()

        if moonraker_host:
            self.engine.set_moonraker_target(moonraker_host, moonraker_port)
        if lovense_host:
            self.engine.set_lovense_target(lovense_host, lovense_port)

        settings = QSettings("gcum", "gcum")
        settings.setValue("moonraker_host", moonraker_host)
        settings.setValue("moonraker_port", moonraker_port)
        settings.setValue("lovense_host", lovense_host)
        settings.setValue("lovense_port", lovense_port)

    def _toggle_ip_visibility(self, state: int) -> None:
        mode = QLineEdit.Normal if state else QLineEdit.Password
        self.moonraker_host_edit.setEchoMode(mode)
        self.lovense_host_edit.setEchoMode(mode)

    # ---- config wiring ------------------------------------------------

    @staticmethod
    def _smoothing_descriptor(alpha: float) -> str:
        if alpha <= 0.15:
            return "very smooth"
        if alpha <= 0.35:
            return "smooth"
        if alpha <= 0.55:
            return "balanced"
        if alpha <= 0.8:
            return "snappy"
        return "very snappy"

    @staticmethod
    def _progress_caption(pct: int) -> str:
        if pct >= 100:
            return "done — go clean yourself up"
        if pct >= 90:
            return "%p% of the way there, hang on"
        return "%p% of the way there"

    def _apply_config(self, _value=None) -> None:
        cfg: MappingConfig = self.engine._mapper.cfg
        cfg.min_velocity = self.min_v.value()
        cfg.max_velocity = self.max_v.value()
        cfg.ema_alpha = self.smoothing_slider.value() / 100.0
        cfg.use_printer_cap = self.use_printer_cap_box.isChecked()
        self.smoothing_desc_label.setText(self._smoothing_descriptor(cfg.ema_alpha))

    def _toggle_dry_run(self, state: int) -> None:
        self.engine.dry_run = bool(state)

    # ---- safety wiring --------------------------------------------------

    def _toggle_kill(self) -> None:
        if self.engine.snapshot().killed:
            self.engine.rearm()
        else:
            self.engine.emergency_stop()

    def _apply_ceiling(self, value: int) -> None:
        self.engine.max_output_strength = value
        self.ceiling_value_label.setText(str(value))

    # ---- polling -------------------------------------------------------

    def _tick(self) -> None:
        snap = self.engine.snapshot()

        if snap.connected_moonraker:
            self.status_label.setText("● connected")
            self.status_label.setStyleSheet(f"color: {FG}; font-weight: bold;")
        else:
            self.status_label.setText("○ disconnected — retrying...")
            self.status_label.setStyleSheet(f"color: {WARN}; font-weight: bold;")

        if snap.killed:
            self.kill_button.setText("STOPPED — click to resume")
            self.kill_button.setStyleSheet(
                f"background-color: #222; color: {WARN}; font-weight: bold; "
                f"font-size: 16px; border: 2px solid {WARN};"
            )
        else:
            self.kill_button.setText("EMERGENCY STOP  (Esc)")
            self.kill_button.setStyleSheet(
                f"background-color: {WARN}; color: white; font-weight: bold; font-size: 16px;"
            )
        self.test_button.setEnabled(not snap.killed)

        error_age = time.monotonic() - snap.last_error_time
        if snap.last_error and error_age < self.ERROR_BANNER_TTL:
            self.error_banner.setText(f"⚠ {snap.last_error} — {snap.last_error_hint}")
            self.error_banner.setVisible(True)
        else:
            self.error_banner.setVisible(False)

        self.velocity_label.setText(f"velocity: {snap.velocity:6.1f} mm/s")
        cap_text = f"{snap.velocity_cap:.1f}" if snap.velocity_cap else "--"
        self.cap_label.setText(f"cap: {cap_text} mm/s")
        self.strength_label.setText(f"strength: {snap.strength:2d}/20")
        self.state_label.setText(f"print: {snap.print_state or '--'}")

        pct = round((snap.progress or 0.0) * 100)
        self.progress_bar.setValue(pct)
        self.progress_bar.setFormat("no print loaded" if snap.progress is None else self._progress_caption(pct))

        self.graph.set_history(snap.history)
