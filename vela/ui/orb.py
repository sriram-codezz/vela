"""Ethereal monochrome swirling plasma orb simulation and pure-QPainter widget.

`OrbSimulation`, `OrbFrame`, and `OrbLobe` are pure Python with zero Qt
dependencies so headless tests and CI run without PySide6 installed.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from vela.service.state import AssistantState
from vela.ui.theme import AMBER_RGB, WHITE_RGB


def _clamp(value: float, lo: float, hi: float) -> float:
    return lo if value < lo else (hi if value > hi else value)


def _smoothstep(edge0: float, edge1: float, x: float) -> float:
    if edge1 <= edge0:
        return 1.0 if x >= edge1 else 0.0
    t = _clamp((x - edge0) / (edge1 - edge0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


@dataclass(frozen=True)
class OrbLobe:
    """Geometry and luminosity of a single swirling nebula/crescent lobe.

    All positions and radii are normalized relative to the orb's outer radius `R`.
    """

    dx: float
    dy: float
    rx: float
    ry: float
    angle_deg: float
    opacity: float
    focal_x: float
    focal_y: float
    rim_opacity: float


@dataclass(frozen=True)
class OrbFrame:
    """Complete immutable render state for one animation frame of the Vela orb."""

    state: AssistantState
    follow_up: bool
    presence: float
    phase: float
    audio_level: float
    core_radius: float
    core_dx: float
    core_dy: float
    core_aspect: float
    glow_intensity: float
    halo_radius: float
    lobes: tuple[OrbLobe, OrbLobe, OrbLobe]
    accent_rgb: tuple[int, int, int]
    accent_ring_opacity: float
    shadow_dx: float
    shadow_dy: float


class OrbSimulation:
    """Pure-Python fluid animation state machine for the Vela monochrome orb."""

    def __init__(
        self,
        *,
        state: AssistantState = AssistantState.IDLE,
        follow_up: bool = False,
        presence: float = 0.0,
        target_presence: float = 1.0,
    ) -> None:
        self.state: AssistantState = state
        self.follow_up: bool = follow_up
        self.target_level: float = 0.0
        self.smooth_level: float = 0.0
        self.phase: float = 0.0
        self.presence: float = _clamp(presence, 0.0, 1.0)
        self.target_presence: float = _clamp(target_presence, 0.0, 1.0)
        self._confirm_blend: float = 1.0 if state == AssistantState.CONFIRMING else 0.0
        self._last_frame: OrbFrame = self.compute_frame()

    def set_state(self, state: AssistantState, *, follow_up: bool = False) -> None:
        self.state = state
        self.follow_up = bool(follow_up)

    def set_audio_level(self, level: float) -> None:
        self.target_level = _clamp(float(level), 0.0, 1.0)

    def set_visible(self, visible: bool) -> None:
        self.target_presence = 1.0 if visible else 0.0

    def begin_enter(self, *, start_presence: float | None = None) -> None:
        if start_presence is not None:
            self.presence = _clamp(start_presence, 0.0, 1.0)
        self.target_presence = 1.0

    def begin_exit(self) -> None:
        self.target_presence = 0.0

    def set_presence(self, value: float) -> None:
        clamped = _clamp(value, 0.0, 1.0)
        self.presence = clamped
        self.target_presence = clamped

    def _angular_speed(self) -> float:
        level = self.smooth_level
        if self.state == AssistantState.IDLE:
            return 1.15 if self.follow_up else 0.72
        if self.state == AssistantState.LISTENING:
            base = 1.35 if self.follow_up else 1.55
            return base + 1.15 * level
        if self.state == AssistantState.THINKING:
            return 3.45
        if self.state == AssistantState.CONFIRMING:
            return 1.65 + 0.5 * level
        # SPEAKING
        return 1.85 + 1.55 * level

    def step(self, dt: float) -> OrbFrame:
        """Advance simulation by `dt` seconds and return the resulting `OrbFrame`."""
        dt = max(0.0, float(dt))

        # 1. Presence entrance / exit bloom (0.0 <-> 1.0)
        if self.presence < self.target_presence:
            # Crisp spark bloom on wake (~0.38s full bloom)
            self.presence = min(self.target_presence, self.presence + 2.6 * dt)
        elif self.presence > self.target_presence:
            # Smooth dissolve on hide (~0.30s)
            self.presence = max(self.target_presence, self.presence - 3.3 * dt)
        self.presence = _clamp(self.presence, 0.0, 1.0)

        # 2. Audio level exponential smoothing (snappy attack, silky decay)
        if self.target_level >= self.smooth_level:
            alpha = 1.0 - math.exp(-14.0 * dt) if dt > 0.0 else 0.0
        else:
            alpha = 1.0 - math.exp(-6.5 * dt) if dt > 0.0 else 0.0
        self.smooth_level = _clamp(
            self.smooth_level + (self.target_level - self.smooth_level) * alpha,
            0.0,
            1.0,
        )

        # 3. Confirming amber blend
        target_confirm = 1.0 if self.state == AssistantState.CONFIRMING else 0.0
        confirm_alpha = 1.0 - math.exp(-9.0 * dt) if dt > 0.0 else 0.0
        self._confirm_blend = _clamp(
            self._confirm_blend + (target_confirm - self._confirm_blend) * confirm_alpha,
            0.0,
            1.0,
        )

        # 4. Orbital phase advance
        self.phase += self._angular_speed() * dt

        self._last_frame = self.compute_frame()
        return self._last_frame

    def compute_frame(self) -> OrbFrame:
        """Compute visual geometry and lighting parameters from current state."""
        p = _clamp(self.presence, 0.0, 1.0)
        bloom = _smoothstep(0.0, 1.0, p)
        spark_scale = p**0.68 if p > 0.0 else 0.0
        lobe_scale = _smoothstep(0.08, 1.0, p)

        ph = self.phase
        lvl = self.smooth_level
        breathe = 0.5 + 0.5 * math.sin(ph * 0.9)

        # State-tuned energy, core radius, and lobe spread
        if self.state == AssistantState.IDLE:
            if self.follow_up:
                base_core = 0.25 + 0.028 * breathe
                glow = 0.74 + 0.08 * breathe
                orbit_amp = 0.17
                lobe_base_r = 0.62
                lobe_op = 0.50
                halo_r = 1.00 + 0.03 * breathe
            else:
                base_core = 0.215 + 0.022 * breathe
                glow = 0.62 + 0.07 * breathe
                orbit_amp = 0.14
                lobe_base_r = 0.59
                lobe_op = 0.44
                halo_r = 0.94 + 0.025 * breathe
        elif self.state == AssistantState.LISTENING:
            base_core = 0.25 + 0.14 * lvl + 0.022 * math.sin(ph * 1.4)
            glow = 0.78 + 0.22 * lvl + 0.04 * breathe
            orbit_amp = 0.18 + 0.05 * lvl
            lobe_base_r = 0.64 + 0.065 * lvl
            lobe_op = 0.55 + 0.15 * lvl
            halo_r = 1.02 + 0.07 * lvl
        elif self.state == AssistantState.THINKING:
            base_core = 0.245 + 0.032 * math.sin(ph * 1.8)
            glow = 0.82 + 0.12 * (0.5 + 0.5 * math.sin(ph * 2.1))
            orbit_amp = 0.225
            lobe_base_r = 0.61
            lobe_op = 0.60
            halo_r = 1.01 + 0.03 * math.sin(ph * 1.6)
        elif self.state == AssistantState.CONFIRMING:
            pulse = 0.5 + 0.5 * math.sin(ph * 2.2)
            base_core = 0.26 + 0.095 * lvl + 0.025 * pulse
            glow = 0.80 + 0.14 * pulse + 0.10 * lvl
            orbit_amp = 0.175 + 0.03 * lvl
            lobe_base_r = 0.61 + 0.04 * lvl
            lobe_op = 0.52 + 0.10 * lvl
            halo_r = 0.99 + 0.04 * pulse
        else:  # SPEAKING
            base_core = 0.285 + 0.185 * lvl + 0.028 * math.sin(ph * 1.9)
            glow = 0.86 + 0.24 * lvl + 0.04 * breathe
            orbit_amp = 0.19 + 0.065 * lvl
            lobe_base_r = 0.66 + 0.08 * lvl
            lobe_op = 0.60 + 0.18 * lvl
            halo_r = 1.04 + 0.08 * lvl

        core_radius = base_core * spark_scale
        core_drift = (0.042 + 0.024 * lvl) * bloom
        core_dx = core_drift * math.cos(ph * 0.63 + 0.4)
        core_dy = core_drift * math.sin(ph * 0.81 - 0.3)
        core_aspect = 1.0 + (0.055 + 0.045 * lvl) * math.sin(ph * 1.35)

        # 3 organic swirling crescent/nebula lobes with distinct harmonic orbits
        lobe_configs = (
            # (base_angle, speed_mult, rx_scale, ry_scale, orbit_mult, focal_bias, op_mult)
            (0.35, 1.00, 1.12, 0.90, 1.05, 0.54, 1.00),
            (2.42, -0.74, 1.02, 0.84, 0.92, 0.58, 0.88),
            (4.55, 1.28, 0.96, 0.78, 1.18, 0.62, 0.78),
        )
        lobes_list: list[OrbLobe] = []
        for idx, (a0, spd, rxs, rys, om, fb, opm) in enumerate(lobe_configs):
            theta = a0 + ph * spd + 0.24 * math.sin(ph * (0.47 + 0.19 * idx) + idx * 1.7)
            wobble = 1.0 + 0.14 * math.sin(ph * (0.85 + 0.31 * idx) + idx * 2.1)
            dist = orbit_amp * om * wobble * lobe_scale
            dx = dist * math.cos(theta)
            dy = dist * math.sin(theta)
            rx = lobe_base_r * rxs * (0.94 + 0.08 * math.cos(ph * 0.7 + idx)) * lobe_scale
            ry = lobe_base_r * rys * (0.94 + 0.08 * math.sin(ph * 0.9 + idx)) * lobe_scale
            angle_deg = math.degrees(theta) + 28.0 * math.sin(ph * 0.55 + idx * 1.3)
            opacity = _clamp(lobe_op * opm * lobe_scale, 0.0, 0.92)
            rim_opacity = _clamp((0.36 + 0.22 * lvl) * opm * lobe_scale, 0.0, 0.85)
            lobes_list.append(
                OrbLobe(
                    dx=dx,
                    dy=dy,
                    rx=rx,
                    ry=ry,
                    angle_deg=angle_deg,
                    opacity=opacity,
                    focal_x=fb,
                    focal_y=0.14 * math.sin(ph * 0.9 + idx),
                    rim_opacity=rim_opacity,
                )
            )

        # Confirming accent color and pulsing outer ring
        if self.state == AssistantState.CONFIRMING:
            confirm_pulse = 0.76 + 0.24 * (0.5 + 0.5 * math.sin(ph * 2.6))
            accent_rgb = AMBER_RGB
            accent_ring_opacity = _clamp(confirm_pulse * bloom, 0.0, 1.0)
        else:
            accent_rgb = WHITE_RGB
            accent_ring_opacity = 0.0

        # Subtle opposite shadow offset for 3D chiaroscuro core depth
        shadow_dx = -core_dx * 1.7 + 0.09 * math.cos(ph * 0.7 + 2.4) * lobe_scale
        shadow_dy = -core_dy * 1.7 + 0.09 * math.sin(ph * 0.7 + 2.4) * lobe_scale

        return OrbFrame(
            state=self.state,
            follow_up=self.follow_up,
            presence=p,
            phase=ph,
            audio_level=lvl,
            core_radius=core_radius,
            core_dx=core_dx,
            core_dy=core_dy,
            core_aspect=core_aspect,
            glow_intensity=_clamp(glow * bloom, 0.0, 1.2),
            halo_radius=halo_r * bloom,
            lobes=(lobes_list[0], lobes_list[1], lobes_list[2]),
            accent_rgb=accent_rgb,
            accent_ring_opacity=accent_ring_opacity,
            shadow_dx=shadow_dx,
            shadow_dy=shadow_dy,
        )

    @property
    def frame(self) -> OrbFrame:
        return self._last_frame


# ---------------------------------------------------------------------------
# Optional PySide6 widget (pure QPainter, zero OpenGL/QML)
# ---------------------------------------------------------------------------

try:
    from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer
    from PySide6.QtGui import (
        QColor,
        QImage,
        QPainter,
        QPen,
        QRadialGradient,
    )
    from PySide6.QtWidgets import QWidget

    _HAS_QT = True
except ImportError:  # pragma: no cover - exercised in no-PySide6 CI environments
    _HAS_QT = False


if _HAS_QT:

    class OrbWidget(QWidget):
        """Pure-QPainter animated monochrome swirling plasma orb widget (30 fps)."""

        FPS = 30
        INTERVAL_MS = 33

        def __init__(
            self,
            parent: QWidget | None = None,
            *,
            orb_size: int = 220,
        ) -> None:
            super().__init__(parent)
            self._orb_size = max(96, int(orb_size))
            self.setMinimumSize(QSize(self._orb_size, self._orb_size))
            self.setFixedSize(QSize(self._orb_size, self._orb_size))
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

            # Start at full presence so immediate offscreen grabs render cleanly
            # before any timer tick; show_orb() restarts the entrance bloom.
            self._sim = OrbSimulation(
                state=AssistantState.IDLE,
                presence=1.0,
                target_presence=1.0,
            )
            self._timer = QTimer(self)
            self._timer.setTimerType(Qt.TimerType.PreciseTimer)
            self._timer.setInterval(self.INTERVAL_MS)
            self._timer.timeout.connect(self._on_tick)

        @property
        def simulation(self) -> OrbSimulation:
            return self._sim

        @property
        def is_animating(self) -> bool:
            return self._timer.isActive()

        def set_state(self, state: AssistantState, *, follow_up: bool = False) -> None:
            self._sim.set_state(state, follow_up=follow_up)
            self._sim.compute_frame()
            self._sim._last_frame = self._sim.compute_frame()
            self.update()

        def set_audio_level(self, level: float) -> None:
            self._sim.set_audio_level(level)
            self.update()

        def start_animation(self, *, entrance: bool = False) -> None:
            if entrance:
                # Start from a subtle visible spark (0.18) and bloom to 1.0
                self._sim.begin_enter(start_presence=0.18)
                self._sim._last_frame = self._sim.compute_frame()
            else:
                self._sim.set_visible(True)
            if not self._timer.isActive():
                self._timer.start()
            self.update()

        def stop_animation(self) -> None:
            if self._timer.isActive():
                self._timer.stop()

        def step_simulation(self, dt: float) -> OrbFrame:
            frame = self._sim.step(dt)
            self.update()
            return frame

        def _on_tick(self) -> None:
            self._sim.step(self.INTERVAL_MS / 1000.0)
            self.update()

        def paintEvent(self, event) -> None:  # type: ignore[override]
            del event
            frame = self._sim.compute_frame()
            if frame.presence <= 0.001:
                return

            w = self.width()
            h = self.height()
            if w <= 0 or h <= 0:
                return

            dpr = max(1.0, float(self.devicePixelRatioF()))
            img_w = max(1, int(round(w * dpr)))
            img_h = max(1, int(round(h * dpr)))

            # Render the plasma orb onto an offscreen buffer so additive/screen
            # optical blending and soft spherical feathering stay pixel-clean.
            buf = QImage(img_w, img_h, QImage.Format.Format_ARGB32_Premultiplied)
            buf.setDevicePixelRatio(dpr)
            buf.fill(Qt.GlobalColor.transparent)

            p = QPainter(buf)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

            cx = w * 0.5
            cy = h * 0.5
            radius = min(w, h) * 0.45

            self._paint_orb_layers(p, cx, cy, radius, frame)
            p.end()

            out = QPainter(self)
            out.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            out.drawImage(0, 0, buf)
            out.end()

        def _paint_orb_layers(
            self,
            p: QPainter,
            cx: float,
            cy: float,
            radius: float,
            frame: OrbFrame,
        ) -> None:
            p.setPen(Qt.PenStyle.NoPen)

            # 1. Outer atmospheric twilight halo fading cleanly into pure black
            halo_r = max(1.0, radius * frame.halo_radius * 1.06)
            halo = QRadialGradient(QPointF(cx, cy), halo_r)
            halo_peak = int(_clamp(44 * frame.glow_intensity, 0, 72))
            halo_mid = int(_clamp(20 * frame.glow_intensity, 0, 38))
            halo.setColorAt(0.0, QColor(235, 235, 240, halo_peak))
            halo.setColorAt(0.42, QColor(215, 215, 222, halo_mid))
            halo.setColorAt(0.76, QColor(180, 180, 190, max(2, halo_mid // 3)))
            halo.setColorAt(1.0, QColor(0, 0, 0, 0))
            p.setBrush(halo)
            p.drawEllipse(QPointF(cx, cy), halo_r, halo_r)

            # 2. Soft outer circular mist shell (gives the spherical orb silhouette
            #    visible in ai_.mp4 frames 00:01–00:18)
            shell_r = max(1.0, radius * 0.86 * (0.92 + 0.08 * frame.presence))
            shell_grad = QRadialGradient(
                QPointF(cx, cy),
                shell_r,
                QPointF(
                    cx + frame.core_dx * radius * 0.7,
                    cy + frame.core_dy * radius * 0.7,
                ),
            )
            shell_rim = int(_clamp(42 * frame.glow_intensity, 0, 74))
            shell_inner = int(_clamp(18 * frame.glow_intensity, 0, 34))
            shell_grad.setColorAt(0.0, QColor(220, 220, 226, shell_inner))
            shell_grad.setColorAt(0.58, QColor(200, 200, 208, max(8, shell_inner - 4)))
            shell_grad.setColorAt(0.84, QColor(232, 232, 238, shell_rim))
            shell_grad.setColorAt(0.94, QColor(210, 210, 218, shell_rim // 2))
            shell_grad.setColorAt(1.0, QColor(0, 0, 0, 0))
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Screen)
            p.setBrush(shell_grad)
            p.drawEllipse(QPointF(cx, cy), shell_r, shell_r)

            # 3. Three layered organic swirling crescent / nebula lobes
            for lobe in frame.lobes:
                if lobe.opacity <= 0.005 or lobe.rx <= 0.01 or lobe.ry <= 0.01:
                    continue
                self._paint_lobe(p, cx, cy, radius, lobe, frame.glow_intensity)

            # 4. Subtle dark chiaroscuro trough adjacent to core for 3D depth
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
            sh_cx = cx + frame.shadow_dx * radius
            sh_cy = cy + frame.shadow_dy * radius
            sh_r = max(1.0, radius * 0.42 * frame.presence)
            sh_grad = QRadialGradient(QPointF(sh_cx, sh_cy), sh_r)
            sh_alpha = int(_clamp(92 * frame.presence, 0, 115))
            sh_grad.setColorAt(0.0, QColor(0, 0, 0, sh_alpha))
            sh_grad.setColorAt(0.55, QColor(0, 0, 0, sh_alpha // 2))
            sh_grad.setColorAt(1.0, QColor(0, 0, 0, 0))
            p.setBrush(sh_grad)
            p.drawEllipse(QPointF(sh_cx, sh_cy), sh_r, sh_r)

            # 5. Luminous pure-white central core (multi-stage silky bloom)
            core_cx = cx + frame.core_dx * radius
            core_cy = cy + frame.core_dy * radius
            core_r = max(1.0, radius * frame.core_radius)

            # 5a. Wide ethereal white core bloom
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Screen)
            bloom_r = core_r * 2.25
            bloom_grad = QRadialGradient(QPointF(core_cx, core_cy), bloom_r)
            b_peak = int(_clamp(145 * frame.glow_intensity, 0, 210))
            b_mid = int(_clamp(58 * frame.glow_intensity, 0, 110))
            bloom_grad.setColorAt(0.0, QColor(255, 255, 255, b_peak))
            bloom_grad.setColorAt(0.38, QColor(242, 242, 246, b_mid))
            bloom_grad.setColorAt(0.72, QColor(210, 210, 218, b_mid // 3))
            bloom_grad.setColorAt(1.0, QColor(0, 0, 0, 0))
            p.setBrush(bloom_grad)
            p.drawEllipse(QPointF(core_cx, core_cy), bloom_r, bloom_r)

            # 5b. Dense luminous pearl core (slightly organic ellipse)
            p.save()
            p.translate(core_cx, core_cy)
            p.rotate(math.degrees(frame.phase * 0.45))
            p.scale(frame.core_aspect, 1.0 / frame.core_aspect)
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
            core_grad = QRadialGradient(QPointF(0.0, 0.0), core_r * 1.18)
            core_alpha = int(_clamp(250 * frame.presence, 0, 255))
            core_grad.setColorAt(0.0, QColor(255, 255, 255, core_alpha))
            core_grad.setColorAt(0.42, QColor(252, 252, 255, int(core_alpha * 0.94)))
            core_grad.setColorAt(0.68, QColor(232, 232, 238, int(core_alpha * 0.62)))
            core_grad.setColorAt(0.88, QColor(205, 205, 212, int(core_alpha * 0.18)))
            core_grad.setColorAt(1.0, QColor(0, 0, 0, 0))
            p.setBrush(core_grad)
            p.drawEllipse(QPointF(0.0, 0.0), core_r * 1.18, core_r * 1.18)

            # 5c. Pure-white hot inner heart
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Screen)
            heart_r = core_r * 0.68
            heart_grad = QRadialGradient(QPointF(0.0, 0.0), heart_r)
            heart_a = int(_clamp(235 * frame.glow_intensity, 0, 255))
            heart_grad.setColorAt(0.0, QColor(255, 255, 255, heart_a))
            heart_grad.setColorAt(0.55, QColor(255, 255, 255, int(heart_a * 0.65)))
            heart_grad.setColorAt(1.0, QColor(255, 255, 255, 0))
            p.setBrush(heart_grad)
            p.drawEllipse(QPointF(0.0, 0.0), heart_r, heart_r)
            p.restore()

            # 6. Soft spherical feather mask so lobes never clip sharply at canvas bounds
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
            mask_r = max(1.0, radius * 1.07)
            mask = QRadialGradient(QPointF(cx, cy), mask_r)
            mask.setColorAt(0.0, QColor(255, 255, 255, 255))
            mask.setColorAt(0.74, QColor(255, 255, 255, 255))
            mask.setColorAt(0.90, QColor(255, 255, 255, 170))
            mask.setColorAt(1.0, QColor(255, 255, 255, 0))
            p.setBrush(mask)
            p.drawEllipse(QPointF(cx, cy), mask_r, mask_r)

            # 7. Crisp warm-amber outer accent ring during CONFIRMING
            if frame.accent_ring_opacity > 0.005:
                self._paint_confirm_ring(p, cx, cy, radius, frame)

        def _paint_lobe(
            self,
            p: QPainter,
            cx: float,
            cy: float,
            radius: float,
            lobe: OrbLobe,
            glow_intensity: float,
        ) -> None:
            p.save()
            p.translate(cx + lobe.dx * radius, cy + lobe.dy * radius)
            p.rotate(lobe.angle_deg)
            p.scale(lobe.rx * radius, lobe.ry * radius)

            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Screen)

            # Part A: Broad velvety nebula veil with eccentric focal concentration
            # Creates the thick silky cloud body from ai_.mp4 without sharp outlines.
            nebula = QRadialGradient(
                QPointF(0.0, 0.0),
                1.0,
                QPointF(lobe.focal_x * 0.62, lobe.focal_y),
            )
            a_peak = int(_clamp(118 * lobe.opacity * glow_intensity, 0, 172))
            a_mid = int(_clamp(74 * lobe.opacity * glow_intensity, 0, 122))
            a_edge = int(_clamp(26 * lobe.opacity * glow_intensity, 0, 52))
            nebula.setColorAt(0.0, QColor(246, 246, 250, a_peak))
            nebula.setColorAt(0.38, QColor(224, 224, 232, a_mid))
            nebula.setColorAt(0.68, QColor(192, 192, 202, a_edge))
            nebula.setColorAt(0.88, QColor(150, 150, 162, a_edge // 3))
            nebula.setColorAt(1.0, QColor(0, 0, 0, 0))
            p.setBrush(nebula)
            p.drawEllipse(QPointF(0.0, 0.0), 1.0, 1.0)

            # Part B: Softly feathered luminous crescent sweep (broad silky arc,
            # no crisp bubble wireframe) concentrated on the leading +x side.
            crescent = QRadialGradient(
                QPointF(0.0, 0.0),
                1.0,
                QPointF(lobe.focal_x * 0.85, lobe.focal_y),
            )
            rim_hi = int(_clamp(92 * lobe.rim_opacity * glow_intensity, 0, 138))
            rim_mid = int(_clamp(54 * lobe.rim_opacity * glow_intensity, 0, 88))
            crescent.setColorAt(0.0, QColor(255, 255, 255, 0))
            crescent.setColorAt(0.32, QColor(210, 210, 220, rim_mid // 3))
            crescent.setColorAt(0.62, QColor(238, 238, 244, rim_hi))
            crescent.setColorAt(0.79, QColor(225, 225, 232, rim_mid))
            crescent.setColorAt(0.92, QColor(185, 185, 195, rim_mid // 4))
            crescent.setColorAt(1.0, QColor(0, 0, 0, 0))
            p.setBrush(crescent)
            p.drawEllipse(QPointF(0.0, 0.0), 1.0, 1.0)

            p.restore()

        def _paint_confirm_ring(
            self,
            p: QPainter,
            cx: float,
            cy: float,
            radius: float,
            frame: OrbFrame,
        ) -> None:
            ar, ag, ab = frame.accent_rgb
            op = frame.accent_ring_opacity
            ring_r = radius * 0.91

            # Soft amber atmospheric halo band
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Screen)
            band_r = radius * 1.04
            band = QRadialGradient(QPointF(cx, cy), band_r)
            band.setColorAt(0.0, QColor(ar, ag, ab, 0))
            band.setColorAt(0.74, QColor(ar, ag, ab, 0))
            band.setColorAt(0.86, QColor(ar, ag, ab, int(78 * op)))
            band.setColorAt(0.93, QColor(ar, ag, ab, int(36 * op)))
            band.setColorAt(1.0, QColor(ar, ag, ab, 0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(band)
            p.drawEllipse(QPointF(cx, cy), band_r, band_r)

            # Crisp warm-amber hairline ring
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
            p.setBrush(Qt.BrushStyle.NoBrush)
            ring_pen = QPen(QColor(ar, ag, ab, int(215 * op)), 1.8)
            ring_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(ring_pen)
            ring_rect = QRectF(cx - ring_r, cy - ring_r, ring_r * 2.0, ring_r * 2.0)
            p.drawEllipse(ring_rect)

            # Subtle brighter orbiting sweep arc on the amber ring
            sweep_pen = QPen(QColor(253, 212, 120, int(235 * op)), 2.4)
            sweep_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(sweep_pen)
            start_deg = int((-math.degrees(frame.phase * 1.15)) % 360)
            p.drawArc(ring_rect, start_deg * 16, 64 * 16)
