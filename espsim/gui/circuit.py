"""The circuit canvas: the dev board with its headers, the parts, the wires between them.

It is the builder (drag parts from the palette, drag a part's pin onto a header pin to wire it,
move parts, delete) and, while a simulation runs, the live view (displays, LEDs, NeoPixels, LCD
text, servo arms) and the input surface (click buttons, toggle switches, drag pot sliders).
"""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (QColor, QFontMetricsF, QLinearGradient, QFont, QImage, QPainter, QPainterPath, QPen,
                           QTransform)
from PySide6.QtWidgets import (QGraphicsItem, QGraphicsObject, QGraphicsPathItem, QGraphicsProxyWidget,
                               QGraphicsScene, QGraphicsView, QMenu, QSlider, QToolTip)

from .. import catalog
from .common import MONO, ROLE_COLORS

MIME_PART = "application/x-espsim-part"
PIN_PITCH = 20
TERM = 6


# 7-segment: bits a..g, dp as TM1637 sends them (bit 0 = a); MAX7219 raw is DP,A..G from bit 7 down
CODE_B = {0: 0x3f, 1: 0x06, 2: 0x5b, 3: 0x4f, 4: 0x66, 5: 0x6d, 6: 0x7d, 7: 0x07, 8: 0x7f, 9: 0x6f, 10: 0x40, 11: 0x79, 12: 0x76,
          13: 0x38, 14: 0x73, 15: 0x00}


def max_to_tm(v: int) -> int:
    """MAX7219 no-decode bits (DP A B C D E F G, bit 7 first) to a..g,dp (bit 0 = a)."""
    out = 0
    for i, bit in enumerate((6, 5, 4, 3, 2, 1, 0)):      # a..g
        if v >> bit & 1:
            out |= 1 << i
    return out | (0x80 if v & 0x80 else 0)


def paint_seven(p: QPainter, x: float, y: float, w: float, h: float, segs: int, on: QColor, off: QColor) -> None:
    t = max(2.0, w * 0.16)
    hh = (h - t) / 2
    rects = [QRectF(x + t, y, w - 2 * t, t), QRectF(x + w - t, y + t / 2, t, hh), QRectF(x + w - t, y + hh + t / 2, t, hh),
             QRectF(x + t, y + h - t, w - 2 * t, t), QRectF(x, y + hh + t / 2, t, hh), QRectF(x, y + t / 2, t, hh),
             QRectF(x + t, y + hh, w - 2 * t, t)]
    for i, r in enumerate(rects):
        p.fillRect(r, on if segs >> i & 1 else off)
    p.setPen(Qt.NoPen)
    p.setBrush(on if segs & 0x80 else off)
    p.drawEllipse(QRectF(x + w + 1, y + h - t, t, t))


def keypad_labels(part: dict) -> list[str]:
    k = part.get("keys", "123A456B789C*0#D")
    if isinstance(k, list):
        return [str(x) for x in k]
    k = str(k)
    return k.split() if " " in k else list(k)


SHORT = {"ENTER": "ENT", "SHIFT": "SHF", "SPACE": "SPC", "RIGHT": "->", "LEFT": "<-", "UP": "^", "DOWN": "v", "BKSP": "<X"}


def _qcolor(hexstr: str, fallback="#ff2020") -> QColor:
    c = QColor(hexstr or fallback)
    return c if c.isValid() else QColor(fallback)


# ------------------------------------------------------------------------------ the board
class BoardItem(QGraphicsObject):
    def __init__(self, spec: catalog.BoardSpec):
        super().__init__()
        self.spec = spec
        left, right = spec.header
        if not left:
            g = [str(x) for x in spec.gpios]
            half = (len(g) + 1) // 2
            left, right = tuple(["3V3"] + g[:half] + ["GND"]), tuple(["GND"] + g[half:] + ["5V"])
        self.left, self.right = left, right
        self.rows = max(len(left), len(right))
        self.w, self.h = 190, self.rows * PIN_PITCH + 70 + (40 if spec.look else 0)     # (a band for its name and buttons)
        self.used: dict[int, QColor] = {}
        self.hover_gpio: int | None = None
        self.setZValue(-1)
        self.setAcceptHoverEvents(True)
        self.setFlag(QGraphicsItem.ItemIsSelectable, True)
        self.setToolTip("The board: click to see its properties")

    def boundingRect(self) -> QRectF:
        return QRectF(-40, -10, self.w + 80, self.h + 20)

    def shape(self):
        from PySide6.QtGui import QPainterPath
        path = QPainterPath()
        path.addRect(QRectF(-6, -6, self.w + 12, self.h + 12))     # the board itself, not the label margins
        return path

    def mousePressEvent(self, e) -> None:
        if e.button() == Qt.LeftButton and self.gpio_at(e.scenePos()) is None:
            views = self.scene().views() if self.scene() else []
            if views and hasattr(views[0], "boardSelected"):
                views[0].boardSelected.emit()
        super().mousePressEvent(e)

    def pin_pos(self, gpio: int) -> QPointF | None:
        s = str(gpio)
        if s in self.left:
            return self.mapToScene(QPointF(0, 50 + self.left.index(s) * PIN_PITCH))
        if s in self.right:
            return self.mapToScene(QPointF(self.w, 50 + self.right.index(s) * PIN_PITCH))
        return None

    def gpio_at(self, scene_pos: QPointF) -> int | None:
        p = self.mapFromScene(scene_pos)
        for side, x in ((self.left, 0), (self.right, self.w)):
            for i, lab in enumerate(side):
                if lab.isdigit() and abs(p.x() - x) < 14 and abs(p.y() - (50 + i * PIN_PITCH)) < PIN_PITCH / 2:
                    return int(lab)
        return None

    def paint(self, p: QPainter, opt, widget=None) -> None:
        p.setRenderHint(QPainter.Antialiasing)
        if self.isSelected():                                    # the selection: a halo around the board
            p.setPen(QPen(QColor("#2f7de1"), 3, Qt.DashLine))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(QRectF(-5, -5, self.w + 10, self.h + 10), 9, 9)
        self._paint_body(p)
        f = QFont(MONO, 8)
        p.setFont(f)
        for side, x, align in ((self.left, 0, Qt.AlignLeft), (self.right, self.w, Qt.AlignRight)):
            for i, lab in enumerate(side):
                y = 50 + i * PIN_PITCH
                is_gpio = lab.isdigit()
                g = int(lab) if is_gpio else None
                col = self.used.get(g) if g is not None else None
                p.setPen(QPen(QColor("#111"), 1))
                p.setBrush(col if col else (QColor("#d8b45a") if is_gpio else QColor("#8c8c8c")))
                r = 5 if g == self.hover_gpio else 4
                p.drawEllipse(QPointF(x, y), r, r)
                p.setPen(QColor("#ffffff") if not (g in self.spec.reserved) else QColor("#ffd27a"))
                text = (f"GPIO{lab}" if is_gpio else lab)
                rect = QRectF(x + 8, y - 8, 70, 16) if align == Qt.AlignLeft else QRectF(x - 78, y - 8, 70, 16)
                p.drawText(rect, align | Qt.AlignVCenter, text)

    def _paint_body(self, p: QPainter) -> None:
        """The board as it looks (its spec's `look`): the PCB, the module, the USB connectors, buttons, LEDs, its name."""
        look = self.spec.look or {}
        w, h = self.w, self.h
        pcb = QColor(look.get("pcb", "#2f6b3a"))
        p.setPen(QPen(pcb.darker(160), 1.5))
        p.setBrush(pcb)
        p.drawRoundedRect(QRectF(0, 0, w, h), 6, 6)
        p.setPen(QPen(QColor(255, 255, 255, 60), 1))            # the silkscreen outline inside the edge
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(QRectF(16, 6, w - 32, h - 12), 4, 4)
        usb_side, usb_n = look.get("usb", ("bottom", 1))
        top_usb = usb_side == "top"
        module = look.get("module", "wroom")
        my = 34 if top_usb else 12                              # below a top connector
        if module == "wroom":                                   # a metal can with its PCB antenna above it
            p.setPen(QPen(QColor("#3a3a3a"), 1)); p.setBrush(QColor("#151515"))
            p.drawRect(QRectF(w / 2 - 46, my, 92, 18))
            p.setPen(QPen(QColor("#d4af37"), 1.2))
            for i in range(5):
                x = w / 2 - 38 + i * 16
                p.drawLine(QPointF(x, my + 4), QPointF(x, my + 14)); p.drawLine(QPointF(x, my + 14), QPointF(x + 8, my + 14))
            box = QRectF(w / 2 - 46, my + 18, 92, 62)
        elif module == "stamp":
            box = QRectF(w / 2 - 42, my, 84, 70)
        else:                                                   # a small shielded module
            box = QRectF(w / 2 - 34, my + 4, 68, 54)
        grad = QLinearGradient(box.topLeft(), box.bottomRight())
        grad.setColorAt(0, QColor("#e2e2e2")); grad.setColorAt(1, QColor("#a9a9a9"))
        p.setPen(QPen(QColor("#6d6d6d"), 1)); p.setBrush(grad)
        p.drawRoundedRect(box, 2, 2)
        if look.get("accent"):                                  # a maker's coloured label (M5's orange)
            p.setPen(Qt.NoPen); p.setBrush(QColor(look["accent"]))
            p.drawRect(QRectF(box.left(), box.bottom() - 12, box.width(), 12))
        p.setPen(QColor("#303030"))
        p.setFont(QFont(MONO, 7))
        p.drawText(box.adjusted(2, 2, -2, -12), Qt.AlignCenter, ("ESP32" if self.spec.chip == "esp32" else f"ESP32-{self.spec.chip.upper()}") + f"\n{self.spec.flash_mb} MB flash"
                   + (f"\n{self.spec.psram_mb} MB PSRAM" if self.spec.psram_mb else ""))
        # USB connectors on their edge
        kind = look.get("usb_kind", "c")
        cw, chh = (30, 12) if kind == "c" else (24, 10)
        xs = [w / 2] if usb_n == 1 else [w / 2 - 34, w / 2 + 34]
        for cx in xs:
            r = QRectF(cx - cw / 2, -4 if top_usb else h - chh + 4, cw, chh)
            p.setPen(QPen(QColor("#5c5c5c"), 1)); p.setBrush(QColor("#c8c8c8"))
            p.drawRoundedRect(r, 4 if kind == "c" else 2, 4 if kind == "c" else 2)
            p.setBrush(QColor("#3a3a3a")); p.setPen(Qt.NoPen)
            p.drawRoundedRect(r.adjusted(5, 4, -5, -4), 2, 2)
        # the name, then buttons and LEDs, in the band under the last pins
        by = h - 30 if top_usb else h - 38
        btns = look.get("buttons", ())
        for i, name in enumerate(btns):
            bx = w / 2 - (len(btns) - 1) * 22 + i * 44
            p.setPen(QPen(QColor("#777"), 1)); p.setBrush(QColor("#d9d9d9"))
            p.drawRect(QRectF(bx - 7, by - 7, 14, 14))
            p.setBrush(QColor("#555")); p.drawEllipse(QPointF(bx, by), 3.5, 3.5)
            p.setPen(QColor("#e8e8e8")); p.setFont(QFont(MONO, 6))
            p.drawText(QRectF(bx - 20, by + 7, 40, 10), Qt.AlignCenter, name)
        leds = ([("#ffffff", "RGB")] if look.get("rgb") else []) + ([(look["led"], "LED")] if look.get("led") else [])
        for i, (col, name) in enumerate(leds):
            lx, ly = w - 36 - i * 14, by - 3
            p.setPen(QPen(QColor("#888"), 1)); p.setBrush(QColor(col))
            p.drawRect(QRectF(lx, ly, 8, 6))
        p.setPen(QColor("#f0f0f0"))
        p.setFont(QFont(MONO, 8, QFont.Bold))
        mark = look.get("mark") or self.spec.label.split(" [")[0][:28]
        p.drawText(QRectF(0, by - 32, w, 18), Qt.AlignCenter, mark[:28])

    def hoverMoveEvent(self, e) -> None:
        g = self.gpio_at(e.scenePos())
        if g != self.hover_gpio:
            self.hover_gpio = g
            self.update()
        if g is not None:
            tip = f"GPIO{g}"
            if g in self.spec.adc:
                tip += " (ADC)"
            if g in self.spec.reserved:
                tip += f"\n{self.spec.reserved[g]}"
            QToolTip.showText(e.screenPos(), tip)

    def hoverLeaveEvent(self, e) -> None:
        self.hover_gpio = None
        self.update()


# ------------------------------------------------------------------------------ parts
class PartItem(QGraphicsObject):
    moved = Signal(str, float, float)
    selected_part = Signal(str)

    def __init__(self, part: dict, view: "CircuitView"):
        super().__init__()
        self.part = part
        self.view = view
        self.spec = catalog.PARTS.get(part.get("type"))
        self.state: dict = {}
        self.image: QImage | None = None
        self.running = False
        self.pressed = False
        self._key_down: str | None = None
        self.setFlags(QGraphicsItem.ItemIsMovable | QGraphicsItem.ItemIsSelectable | QGraphicsItem.ItemSendsGeometryChanges)
        self.setAcceptHoverEvents(True)
        self.setPos(part.get("x", 300), part.get("y", 40))
        if part.get("type") == "rotary_encoder":
            self.setToolTip("While running: mouse wheel or the < > halves turn it, click the knob to press")
        elif self.spec and self.spec.desc:
            self.setToolTip(self.spec.desc)
        self.slider: QGraphicsProxyWidget | None = None
        self._size = self._natural_size()
        if self.spec and self.spec.interactive == "analog":
            s = QSlider(Qt.Horizontal)
            s.setRange(0, 330)
            s.setValue(int(float(part.get("value", 1.65)) * 100))
            s.setFixedWidth(int(self._size[0] - 16))
            s.setToolTip("drag to set the voltage")
            s.valueChanged.connect(lambda v: self.view.analogChanged.emit(self.pid, v / 100.0))
            self.slider = QGraphicsProxyWidget(self)
            self.slider.setWidget(s)
            self.slider.setPos(8, self._size[1] - 26)

    @property
    def pid(self) -> str:
        return self.part.get("id", "?")

    @property
    def scale_factor(self) -> int:
        return int(self.part.get("scale", 0) or (2 if self.part.get("type") in ("ssd1306", "sh1106") else 1))

    def _natural_size(self) -> tuple[float, float]:
        ty = self.part.get("type")
        if self.spec and self.spec.display:
            k = self.scale_factor
            if self.image is not None:
                return self.image.width() * k + 24, self.image.height() * k + 42
            # before the first frame: the panel's own size; with rotation "auto" the firmware picks portrait or
            # landscape, so room for either (the box never grows into a neighbour once the picture arrives)
            dflt = self.spec.prop_defaults()
            w = int(self.part.get("width") or dflt.get("width") or 128); h = int(self.part.get("height") or dflt.get("height") or 64)
            rot = str(self.part.get("rotation", dflt.get("rotation", "0")))
            if rot == "auto":
                w = h = max(w, h)
            elif rot in ("90", "270"):
                w, h = h, w
            return w * k + 24, h * k + 42
        if ty in ("lcd1602", "lcd2004"):
            cols, rows = (20, 4) if ty == "lcd2004" else (16, 2)
            return cols * 13 + 28, rows * 22 + 48
        if ty == "ws2812":
            w, h = int(self.part.get("width") or 0), int(self.part.get("height") or 0)
            if not (w and h):
                w, h = int(self.part.get("count", 8)), 1
            s = 18 if w * h <= 64 else 11
            return max(110, w * s + 20), h * s + 44
        if ty == "led_matrix":
            rows, cols = _matrix_shape(self.part)
            return max(110, cols * 22 + 24), rows * 22 + 44
        if self.spec and self.spec.interactive == "analog":
            return 150, 84
        if ty == "max7219":
            n = int(self.part.get("chain", 1) or 1)
            return (n * 8 * 12 + 24, 8 * 12 + 40) if self.part.get("shape", "matrix") == "matrix" else (n * 8 * 26 + 24, 74)
        if ty == "tm1637":
            return int(self.part.get("digits", 4)) * 34 + 30, 76
        if ty == "rotary_encoder":
            return 120, 96
        if ty == "keypad":
            return 4 * 40 + 24, 4 * 40 + 36
        if ty == "sd_card":
            return 120, 80
        if ty in ("battery", "lipo"):
            return 170, 104
        if ty == "tp4056":
            return 130, 92
        if ty == "max17048":
            return 130, 64
        if ty in ("a4988", "uln2003"):
            return 120, 110
        if self.spec and self.spec.controls:
            return 220, 34 + 12 * len(self.spec.controls) + 14
        sw, sh = self.spec.size if self.spec else (80, 50)
        return max(96, sw + 30), max(70, sh + 30)

    def terminals(self) -> list[tuple[str, str, QPointF]]:
        """(pin name, role, scene position) of every pin, on the item's left edge."""
        out = []
        if not self.spec:
            return out
        pins = [ps for ps in self.spec.pins if ps.required or ps.name in self.part.get("pins", {}) or ps.name in ("rst", "bl", "miso", "sda", "scl")
                or (self.part.get("type") in ("battery", "lipo", "tp4056"))]
        if self.part.get("type") == "keypad" and self.part.get("ctrl"):
            return out                                      # wired to a controller, not to GPIOs
        if self.part.get("type") in ("ssd1306", "sh1106"):
            spi = "dc" in self.part.get("pins", {})
            pins = [ps for ps in self.spec.pins if (ps.name in ("sclk", "mosi", "cs", "dc", "rst")) == spi]
        for i, ps in enumerate(pins):
            out.append((ps.name, ps.role, self.mapToScene(QPointF(0, 24 + i * 14))))
        return out

    def boundingRect(self) -> QRectF:
        w, h = self._size
        n = len(self.terminals())
        return QRectF(-44, -4, w + 48, max(h, 24 + n * 14) + 8)

    def set_state(self, st: dict | None) -> None:
        if st != self.state:
            self.state = st or {}
            self.update()

    def set_image(self, img: QImage | None) -> None:
        old = (self.image.width(), self.image.height()) if self.image is not None else None
        self.image = img
        new = (img.width(), img.height()) if img is not None else None
        if old != new:
            self.prepareGeometryChange()
            self._size = self._natural_size()
            self.view.reroute()
        self.update()

    def paint(self, p: QPainter, opt, widget=None) -> None:
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self._size
        sel = self.isSelected()
        p.setPen(QPen(QColor("#2f6db5") if sel else QColor("#6a6a6a"), 2 if sel else 1))
        p.setBrush(QColor("#fbfbf8"))
        p.drawRect(QRectF(0, 0, w, h))
        p.setPen(QColor("#202020"))
        p.setFont(QFont(MONO, 8, QFont.Bold))
        title = f"{self.pid}"
        used = QFontMetricsF(p.font()).horizontalAdvance(title)
        p.drawText(QRectF(6, 2, w - 12, 16), Qt.AlignLeft | Qt.AlignVCenter, title)
        p.setFont(QFont(MONO, 7))
        p.setPen(QColor("#707070"))
        room = w - 12 - used - 8                          # the type at the right, only where the name leaves room
        kind = QFontMetricsF(p.font()).elidedText(self.part.get("type", ""), Qt.ElideRight, room) if room > 24 else ""
        if kind and kind != "\u2026":
            p.drawText(QRectF(6, 2, w - 12, 16), Qt.AlignRight | Qt.AlignVCenter, kind)
        # terminals
        wired = self.part.get("pins", {})
        p.setFont(QFont(MONO, 7))
        for name, role, sp in self.terminals():
            lp = self.mapFromScene(sp)
            col = ROLE_COLORS.get(role, QColor("#555"))
            p.setPen(QPen(QColor("#222"), 1))
            p.setBrush(col if name in wired else QColor("#ffffff"))
            p.drawRect(QRectF(lp.x() - TERM / 2, lp.y() - TERM / 2, TERM, TERM))
            p.setPen(QColor("#333"))
            lab = name + (f" {wired[name]}" if name in wired else "")
            p.drawText(QRectF(lp.x() - 60, lp.y() - 7, 56, 14), Qt.AlignRight | Qt.AlignVCenter, lab)
        body = QRectF(8, 22, w - 16, h - 30)
        self._paint_body(p, body)
        if getattr(self, "highlighted", False):              # pointed at in a wiring menu or dialog
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor("#e07b00"), 4))
            p.drawRect(QRectF(-3, -3, w + 6, h + 6))

    def _draw_pixel_exact(self, p: QPainter, target: QRectF) -> QRectF:
        """Draw the display image with every display pixel the same whole number of screen pixels (2x2, 3x3...), on
        the screen's pixel grid: at a fractional zoom or desktop scale, plain nearest-neighbour scaling makes some
        pixels one screen pixel wide and others two, and small text looks uneven. Centred in `target`; leaves the
        painter in viewport coordinates and returns the rectangle drawn there (the old path when zoomed out below
        one screen pixel per display pixel, or when the view is rotated)."""
        img = self.image
        t = p.transform()
        dev = p.device()
        dpr = dev.devicePixelRatioF() if dev is not None else 1.0
        per = abs(t.m11()) * (target.width() / img.width()) * dpr       # screen pixels per display pixel
        if t.m12() or t.m21() or per < 1 or abs(t.m11() - t.m22()) > 1e-6:
            # smaller than the panel: averaged, so text stays readable (nearest-neighbour would drop whole rows)
            p.setRenderHint(QPainter.SmoothPixmapTransform, per < 1)
            p.drawImage(target, img)
            return target
        n = max(1, int(per + 0.01))
        vt = t.mapRect(target)                                             # the bezel's window, in viewport units
        w, h = img.width() * n / dpr, img.height() * n / dpr
        x = round((vt.x() + (vt.width() - w) / 2) * dpr) / dpr
        y = round((vt.y() + (vt.height() - h) / 2) * dpr) / dpr
        big = img.scaled(img.width() * n, img.height() * n, Qt.IgnoreAspectRatio, Qt.FastTransformation)
        big.setDevicePixelRatio(dpr)
        p.resetTransform()
        p.fillRect(vt, QColor("#000000"))
        p.drawImage(QPointF(x, y), big)
        return QRectF(x, y, w, h)

    def _paint_body(self, p: QPainter, r: QRectF) -> None:
        ty = self.part.get("type")
        st = self.state
        if self.spec and self.spec.display:
            k = self.scale_factor
            p.fillRect(r, QColor("#1b1b1b"))          # the module's bezel
            if self.image is not None:
                target = QRectF(r.x() + 4, r.y() + 4, self.image.width() * k, self.image.height() * k)
                p.setRenderHint(QPainter.SmoothPixmapTransform, False)
                p.save()
                target = self._draw_pixel_exact(p, target)
                if st and st.get("backlight") is False:
                    p.fillRect(target, QColor(0, 0, 0, 170))
                elif st and st.get("brightness") is not None and st["brightness"] < 0.99:
                    # a dimmed backlight (PWM): darker in proportion
                    p.fillRect(target, QColor(0, 0, 0, int(200 * (1 - max(0.0, min(1.0, float(st["brightness"])))))))
                p.restore()
            else:
                p.fillRect(r, QColor("#101010"))
                p.setPen(QColor("#777"))
                p.setFont(QFont(MONO, 8))
                p.drawText(r, Qt.AlignCenter, "display\n(start the simulation)")
            return
        if ty in ("lcd1602", "lcd2004"):
            self._paint_lcd(p, r)
            return
        if ty == "led":
            on, br = st.get("on", False), float(st.get("brightness", 0))
            c = _qcolor(self.part.get("color"))
            cx, cy = r.center().x(), r.center().y()
            if on and br > 0:
                glow = QColor(c); glow.setAlpha(int(60 + 120 * br))
                p.setPen(Qt.NoPen); p.setBrush(glow); p.drawEllipse(QPointF(cx, cy), 20, 20)
                body = QColor(c).lighter(100 + int(40 * br))
            else:
                body = QColor(c).darker(260)
            p.setPen(QPen(QColor("#222"), 1)); p.setBrush(body); p.drawEllipse(QPointF(cx, cy), 12, 12)
            return
        if ty == "led_matrix":
            rows, cols = _matrix_shape(self.part)
            leds = [float(x) for x in (st.get("leds") or [])]
            top = max(leds) if leds else 0.0              # shown relative to the brightest LED: evenness stays visible
            c = _qcolor(self.part.get("color"))
            p.fillRect(QRectF(r.x(), r.y(), cols * 22 + 4, rows * 22 + 4), QColor("#161616"))
            for i in range(rows * cols):
                cx, cy = r.x() + 13 + (i % cols) * 22, r.y() + 13 + (i // cols) * 22
                v = (leds[i] / top) if top > 0 and i < len(leds) else 0.0
                if v > 0.02:
                    glow = QColor(c); glow.setAlpha(int(40 + 110 * v))
                    p.setPen(Qt.NoPen); p.setBrush(glow); p.drawEllipse(QPointF(cx, cy), 10, 10)
                    body = QColor(int(c.red() * (0.35 + 0.65 * v)), int(c.green() * (0.35 + 0.65 * v)), int(c.blue() * (0.35 + 0.65 * v)))
                else:
                    body = QColor(c).darker(300)
                p.setPen(QPen(QColor("#222"), 1)); p.setBrush(body); p.drawEllipse(QPointF(cx, cy), 7, 7)
            return
        if ty == "rgb_led":
            rgb = st.get("rgb", [0, 0, 0])
            c = QColor(int(255 * float(rgb[0])), int(255 * float(rgb[1])), int(255 * float(rgb[2])))
            p.setPen(QPen(QColor("#222"), 1)); p.setBrush(c); p.drawEllipse(r.center(), 14, 14)
            return
        if ty == "ws2812":
            leds = st.get("leds") or []
            w, h = int(self.part.get("width") or 0), int(self.part.get("height") or 0)
            if not (w and h):
                w, h = int(self.part.get("count", 8)), 1
            s = 18 if w * h <= 64 else 11
            p.fillRect(QRectF(r.x(), r.y(), w * s + 4, h * s + 4), QColor("#1a1a1a"))
            for i in range(w * h):
                row, col = divmod(i, w)
                if self.part.get("serpentine") and row % 2:
                    col = w - 1 - col
                c = leds[i] if i < len(leds) else [0, 0, 0]
                p.setPen(QPen(QColor("#555"), 1)); p.setBrush(QColor(*c))
                p.drawEllipse(QRectF(r.x() + 2 + col * s + 2, r.y() + 2 + row * s + 2, s - 4, s - 4))
            return
        if ty in ("button", "switch"):
            down = st.get("pressed", False) or self.pressed
            cx, cy = r.center().x(), r.center().y() - 2
            p.setPen(QPen(QColor("#333"), 1)); p.setBrush(QColor("#5a5a5a")); p.drawRect(QRectF(cx - 18, cy - 14, 36, 28))
            if ty == "button":
                p.setBrush(QColor("#c03030") if down else QColor("#e05050"))
                p.drawEllipse(QPointF(cx, cy + (2 if down else 0)), 10 if down else 11, 10 if down else 11)
            else:
                p.setBrush(QColor("#e0e0e0"))
                p.drawRect(QRectF(cx - 16 + (16 if down else 0), cy - 10, 16, 20))
            p.setPen(QColor("#444")); p.setFont(QFont(MONO, 7))
            hint = ("ON" if down else "OFF") if ty == "switch" else ("pressed" if down else "click to press")
            if self.part.get("key"):
                hint += f" [{self.part['key']}]"
            p.drawText(QRectF(r.x(), r.bottom() - 12, r.width(), 12), Qt.AlignCenter, hint)
            return
        if ty == "servo":
            cx, cy = r.center().x(), r.bottom() - 8
            p.setPen(QPen(QColor("#999"), 1)); p.setBrush(Qt.NoBrush)
            p.drawArc(QRectF(cx - 30, cy - 30, 60, 60), 0, 180 * 16)
            ang = st.get("angle")
            p.setBrush(QColor("#2a6fb0")); p.setPen(QPen(QColor("#222"), 1)); p.drawEllipse(QPointF(cx, cy), 5, 5)
            if ang is not None:
                a = math.radians(180 - float(ang))
                p.setPen(QPen(QColor("#d05a1a"), 4, Qt.SolidLine, Qt.RoundCap))
                p.drawLine(QPointF(cx, cy), QPointF(cx + 28 * math.cos(a), cy - 28 * math.sin(a)))
            p.setPen(QColor("#333")); p.setFont(QFont(MONO, 7))
            p.drawText(QRectF(r.x(), r.y(), r.width(), 12), Qt.AlignRight, f"{float(ang):.0f} deg" if ang is not None else "no pulse")
            return
        if ty == "buzzer":
            hz = st.get("tone_hz")
            p.setPen(QPen(QColor("#222"), 1)); p.setBrush(QColor("#222")); p.drawEllipse(r.center(), 14, 14)
            if hz:
                p.setPen(QPen(QColor("#d05a1a"), 2)); p.setBrush(Qt.NoBrush)
                for k in (18, 23):
                    p.drawArc(QRectF(r.center().x() - k, r.center().y() - k, 2 * k, 2 * k), -40 * 16, 80 * 16)
            p.setPen(QColor("#333")); p.setFont(QFont(MONO, 7))
            p.drawText(QRectF(r.x(), r.bottom() - 12, r.width(), 12), Qt.AlignCenter, f"{hz:.0f} Hz" if hz else "silent")
            return
        if ty in ("relay", "logic_probe"):
            lvl = st.get("level")
            on = lvl == 1
            p.setPen(QPen(QColor("#222"), 1)); p.setBrush(QColor("#3070c0") if ty == "relay" else QColor("#eee"))
            p.drawRect(QRectF(r.x() + 6, r.y() + 4, r.width() - 12, r.height() - 20))
            p.setPen(QColor("#fff") if ty == "relay" else QColor("#222")); p.setFont(QFont(MONO, 9, QFont.Bold))
            p.drawText(QRectF(r.x() + 6, r.y() + 4, r.width() - 12, r.height() - 20), Qt.AlignCenter,
                       ("ON" if on else "OFF") if ty == "relay" else ("1" if on else ("0" if lvl == 0 else "-")))
            return
        if ty == "max7219":
            col = _qcolor(self.part.get("color"), "#ff2a2a")
            off = QColor("#3a1010")
            devs = st.get("devices") or []
            n = int(self.part.get("chain", 1) or 1)
            p.fillRect(r, QColor("#151515"))
            for k in range(n):
                d = devs[k] if k < len(devs) else {}
                lit = d.get("on", False) or d.get("test", False)
                digits = d.get("digits", [0] * 8)
                if self.part.get("shape", "matrix") == "matrix":
                    for row in range(8):
                        v = 0xff if d.get("test") else digits[row]
                        for c in range(8):
                            on = lit and (v >> (7 - c)) & 1
                            br = 0.45 + 0.55 * (d.get("intensity", 15) / 15)
                            cc = QColor(col); cc.setAlphaF(br) if on else None
                            p.setPen(Qt.NoPen); p.setBrush(cc if on else off)
                            p.drawEllipse(QRectF(r.x() + 4 + k * 96 + c * 12, r.y() + 4 + row * 12, 9, 9))
                else:
                    for i in range(8):
                        v = digits[7 - i]          # digit 0 is the rightmost on the usual modules
                        segs = (CODE_B.get(v & 0x0f, 0) | (v & 0x80)) if d.get("decode", 0) >> (7 - i) & 1 else max_to_tm(v)
                        paint_seven(p, r.x() + 6 + k * 208 + i * 26, r.y() + 6, 16, 30, segs if lit else 0, col, off)
            return
        if ty == "tm1637":
            col = _qcolor(self.part.get("color"), "#ff2a2a")
            p.fillRect(r, QColor("#151515"))
            segs = st.get("segments") or [0] * 6
            for i in range(int(self.part.get("digits", 4))):
                on = st.get("on", False)
                c = QColor(col)
                if on:
                    c.setAlphaF(0.4 + 0.6 * st.get("brightness", 7) / 7)
                paint_seven(p, r.x() + 8 + i * 34, r.y() + 6, 22, 32, segs[i] if on else 0, c, QColor("#3a1010"))
            return
        if ty == "keypad":
            labels = keypad_labels(self.part)
            shift, fn = self.part.get("shift") or [], self.part.get("fn") or []
            down = set(st.get("pressed", [])) if st else set()
            p.fillRect(r, QColor("#202020"))
            for i, lab in enumerate(labels[:16]):
                rr, cc = divmod(i, 4)
                kr = QRectF(r.x() + 4 + cc * 40, r.y() + 4 + rr * 40, 34, 34)
                pressed = lab in down or self._key_down == lab
                p.setPen(QPen(QColor("#111"), 1))
                p.setBrush(QColor("#d8d8d8") if not pressed else QColor("#8fb3e0"))
                p.drawRoundedRect(kr, 4, 4)
                p.setPen(QColor("#222"))
                text = SHORT.get(lab, lab)
                p.setFont(QFont(MONO, 11 if len(text) == 1 else 7, QFont.Bold))
                p.drawText(kr.adjusted(0, 4, 0, 0), Qt.AlignCenter, text)
                p.setFont(QFont(MONO, 6))
                if i < len(shift) and shift[i] and len(str(shift[i])) <= 2 and str(shift[i]).upper() != lab.upper():
                    p.setPen(QColor("#1f4f8f")); p.drawText(kr.adjusted(3, 1, -2, 0), Qt.AlignLeft | Qt.AlignTop, str(shift[i]))
                if i < len(fn) and fn[i] and len(str(fn[i])) <= 2:
                    p.setPen(QColor("#9a3a00")); p.drawText(kr.adjusted(2, 1, -3, 0), Qt.AlignRight | Qt.AlignTop, str(fn[i]))
            return
        if ty == "tp4056":
            # the module: USB socket on the left, the chip, CHRG (red) and STDBY (blue) LEDs
            st = self.state or {}
            usb = bool(st.get("usb", float(self.part.get("usb", 0)) >= 0.5))
            p.setPen(QPen(QColor("#222"), 1)); p.setBrush(QColor("#1f4e8c"))
            p.drawRoundedRect(QRectF(r.x() + 2, r.y() + 2, r.width() - 4, 34), 3, 3)
            p.setBrush(QColor("#c8c8c8")); p.drawRect(QRectF(r.x() + 6, r.y() + 10, 16, 18))           # USB socket
            p.setBrush(QColor("#111")); p.drawRect(QRectF(r.x() + 36, r.y() + 10, 22, 18))            # TP4056
            p.setPen(QColor("#ddd")); p.setFont(QFont(MONO, 5)); p.drawText(QRectF(r.x() + 36, r.y() + 10, 22, 18), Qt.AlignCenter, "4056")
            for i, (on, colr) in enumerate(((st.get("charging"), "#ff3030"), (st.get("full"), "#3a7bff"))):
                p.setPen(QPen(QColor("#222"), 1)); p.setBrush(QColor(colr) if on else QColor("#555"))
                p.drawEllipse(QRectF(r.x() + 70 + i * 14, r.y() + 14, 9, 9))
            p.setFont(QFont(MONO, 7)); p.setPen(QColor("#333"))
            state = "charged" if st.get("full") else "charging" if st.get("charging") else ("USB in" if usb else "")
            p.drawText(QRectF(r.x() + 2, r.y() + 38, r.width() - 4, 12), Qt.AlignLeft, f"{state}  {self.part.get('charge_ma', 500):g} mA" if state else f"{self.part.get('charge_ma', 500):g} mA")
            p.setPen(QColor("#2f6db5") if usb else QColor("#999"))
            p.drawText(QRectF(r.x() + 2, r.bottom() - 12, r.width() - 4, 12), Qt.AlignLeft,
                       ("USB in" if usb else "USB out") + ("  (click)" if self.running else ""))
            return
        if ty == "max17048":
            st = self.state or {}
            p.setPen(QPen(QColor("#222"), 1)); p.setBrush(QColor("#1d1d6e"))
            p.drawRoundedRect(QRectF(r.x() + 2, r.y() + 2, r.width() - 4, 26), 3, 3)
            p.setBrush(QColor("#111")); p.drawRect(QRectF(r.x() + 40, r.y() + 8, 16, 14))
            p.setPen(QColor("#ddd")); p.setFont(QFont(MONO, 6)); p.drawText(QRectF(r.x() + 4, r.y() + 2, 34, 26), Qt.AlignCenter, "0x%02X" % int(self.part.get("addr", 0x36)))
            p.setFont(QFont(MONO, 7)); p.setPen(QColor("#333"))
            txt = f"{st['soc']:.1f}%  {st['voltage']:.3f} V" if "soc" in st else ("cell: " + (self.part.get("cell") or "-"))
            p.drawText(QRectF(r.x() + 2, r.y() + 30, r.width() - 4, 12), Qt.AlignLeft, txt)
            return
        if ty in ("battery", "lipo"):
            # the cell: outline, terminal nub, fill by charge (green / amber / red), the numbers below
            st = self.state or {}
            soc = float(st.get("soc", self.part.get("soc", 80.0)))
            usb = bool(st.get("usb", float(self.part.get("usb", 0)) >= 0.5))
            cell = QRectF(r.x() + 4, r.y() + 4, r.width() - 22, 34)
            p.setPen(QPen(QColor("#333"), 2)); p.setBrush(QColor("#f4f4f0"))
            p.drawRoundedRect(cell, 4, 4)
            p.setBrush(QColor("#333")); p.drawRect(QRectF(cell.right(), cell.y() + 10, 6, 14))
            col = QColor("#3aa655") if soc > 40 else QColor("#d9a400") if soc > 15 else QColor("#d23c3c")
            p.setPen(Qt.NoPen); p.setBrush(col)
            p.drawRect(QRectF(cell.x() + 3, cell.y() + 3, (cell.width() - 6) * max(0.0, min(100.0, soc)) / 100, cell.height() - 6))
            p.setPen(QColor("#111")); p.setFont(QFont(MONO, 9, QFont.Bold))
            p.drawText(cell, Qt.AlignCenter, f"{soc:.0f}%")
            p.setFont(QFont(MONO, 7)); p.setPen(QColor("#333"))
            if st:
                v, ma = st.get("voltage", 0.0), st.get("current_ma", 0.0)
                state = "full" if st.get("full") else "charging" if st.get("charging") else "on battery"
                p.drawText(QRectF(r.x() + 4, r.y() + 42, r.width() - 8, 12), Qt.AlignLeft, f"{v:.2f} V  {ma:+.0f} mA")
                p.drawText(QRectF(r.x() + 4, r.y() + 54, r.width() - 8, 12), Qt.AlignLeft, f"{state}  x{st.get('speed', 0):g}")
            else:
                p.drawText(QRectF(r.x() + 4, r.y() + 42, r.width() - 8, 24), Qt.AlignLeft,
                           f"{self.part.get('capacity_mah', 2000)} mAh\nload {self.part.get('load_ma', 120)} mA")
            if ty == "lipo":                                   # USB comes through a tp4056
                return
            p.setPen(QColor("#2f6db5") if usb else QColor("#999"))
            p.drawText(QRectF(r.x() + 4, r.bottom() - 12, r.width() - 8, 12), Qt.AlignLeft,
                       ("USB in" if usb else "USB out") + ("  (click: unplug)" if usb and self.running else "  (click: plug in)" if self.running else ""))
            return
        if ty == "sd_card":
            p.setPen(QPen(QColor("#222"), 1)); p.setBrush(QColor("#2c4a7a"))
            card = QRectF(r.center().x() - 22, r.y() + 2, 44, 34)
            p.drawRect(card)
            p.setPen(QColor("#fff")); p.setFont(QFont(MONO, 7, QFont.Bold)); p.drawText(card, Qt.AlignCenter, "microSD")
            p.setPen(QColor("#333")); p.setFont(QFont(MONO, 7))
            info = (f"r {st.get('reads', 0)}  w {st.get('writes', 0)}" if st.get("present") else (st.get("error") or "no image")) if st else self.part.get("image", "")
            p.drawText(QRectF(r.x(), r.bottom() - 14, r.width(), 14), Qt.AlignCenter, str(info)[:24])
            return
        if ty == "rotary_encoder":
            cx, cy = r.center().x(), r.center().y() - 6
            p.setPen(QPen(QColor("#333"), 1)); p.setBrush(QColor("#9a9a9a")); p.drawEllipse(QPointF(cx, cy), 22, 22)
            pos = st.get("position", 0) if st else 0
            a = math.radians(90 - pos * 18)
            p.setPen(QPen(QColor("#222"), 3)); p.drawLine(QPointF(cx, cy), QPointF(cx + 18 * math.cos(a), cy - 18 * math.sin(a)))
            p.setPen(QColor("#444")); p.setFont(QFont(MONO, 9, QFont.Bold))
            p.drawText(QRectF(r.x(), cy - 10, 26, 20), Qt.AlignCenter, "<")
            p.drawText(QRectF(r.right() - 26, cy - 10, 26, 20), Qt.AlignCenter, ">")
            p.setFont(QFont(MONO, 7))
            p.drawText(QRectF(r.x(), r.bottom() - 12, r.width(), 12), Qt.AlignCenter,
                       f"pos {pos}" + ("  PRESSED" if st and st.get("pressed") else ""))
            return
        if ty in ("a4988", "uln2003"):
            cx, cy = r.center().x(), r.center().y() - 6
            p.setPen(QPen(QColor("#222"), 1)); p.setBrush(QColor("#3c3c3c")); p.drawRect(QRectF(cx - 28, cy - 28, 56, 56))
            p.setBrush(QColor("#bdbdbd")); p.drawEllipse(QPointF(cx, cy), 18, 18)
            ang = float(st.get("angle", 0.0)) if st else 0.0
            a = math.radians(90 - ang)
            p.setPen(QPen(QColor("#d05a1a"), 4, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(QPointF(cx, cy), QPointF(cx + 16 * math.cos(a), cy - 16 * math.sin(a)))
            p.setPen(QColor("#333")); p.setFont(QFont(MONO, 7))
            p.drawText(QRectF(r.x(), r.bottom() - 12, r.width(), 12), Qt.AlignCenter,
                       f"{ang:6.1f} deg  pos {st.get('position', 0) if st else 0}")
            return
        if ty == "max98357a":
            # the speaker: a cone that lights with the sound's level
            peak = 0
            if self.view and getattr(self.view, "audio_peak", None) is not None:
                peak = self.view.audio_peak
            cx, cy = r.x() + 30, r.center().y() - 6
            p.setPen(QPen(QColor("#222"), 1)); p.setBrush(QColor("#333")); p.drawEllipse(QPointF(cx, cy), 20, 20)
            p.setBrush(QColor("#555")); p.drawEllipse(QPointF(cx, cy), 9, 9)
            lvl = min(1.0, peak / 20000)
            if lvl > 0.02:
                p.setPen(QPen(QColor("#d05a1a"), 2)); p.setBrush(Qt.NoBrush)
                for k in range(1, 1 + int(lvl * 3 + 0.5)):
                    rr = 22 + k * 6
                    p.drawArc(QRectF(cx - rr, cy - rr, 2 * rr, 2 * rr), -40 * 16, 80 * 16)
            p.setPen(QColor("#333")); p.setFont(QFont(MONO, 7))
            p.drawText(QRectF(r.x(), r.bottom() - 12, r.width(), 12), Qt.AlignCenter,
                       "playing" if lvl > 0.02 else "MAX98357A")
            return
        if ty == "meshtastic":
            # the Heltec board: blue PCB, the little OLED, the antenna lead; link state and traffic below
            st = self.state or {}
            p.setPen(QPen(QColor("#222"), 1)); p.setBrush(QColor("#1f3f7a"))
            board = QRectF(r.x() + 2, r.y() + 2, r.width() - 30, 40)
            p.drawRoundedRect(board, 3, 3)
            p.setBrush(QColor("#0a0a0a")); p.drawRect(QRectF(board.x() + 8, board.y() + 8, 44, 24))
            p.setPen(QColor("#7fd3ff")); p.setFont(QFont(MONO, 6))
            p.drawText(QRectF(board.x() + 8, board.y() + 8, 44, 24), Qt.AlignCenter, "LoRa\n868")
            p.setPen(QPen(QColor("#c9a227"), 2))
            p.drawLine(QPointF(board.right(), board.y() + 10), QPointF(r.right() - 4, r.y() + 2))
            p.setPen(QColor("#333")); p.setFont(QFont(MONO, 7))
            if st:
                link = "linked" if st.get("connected") else "waiting for the client"
                p.drawText(QRectF(r.x() + 2, r.y() + 44, r.width() - 4, 12), Qt.AlignLeft, f"{link}  {len(st.get('nodes', []))} nodes")
                p.drawText(QRectF(r.x() + 2, r.y() + 56, r.width() - 4, 12), Qt.AlignLeft, f"sent {st.get('sent', 0)}  heard {st.get('received', 0)}")
            else:
                p.drawText(QRectF(r.x() + 2, r.y() + 44, r.width() - 4, 24), Qt.AlignLeft, f"Meshtastic\n{self.part.get('channel', 'LongFast')}")
            return
        if self.spec and self.spec.controls:
            lines = []
            for c in self.spec.controls:
                v = st.get(c.name, self.part.get(c.name, c.default)) if st else self.part.get(c.name, c.default)
                lines.append(f"{c.label[:11]:<11} {float(v):8.2f} {c.unit}")
            reads = st.get("reads", st.get("conversions", st.get("pings"))) if st else None
            p.setPen(QColor("#2a2a2a")); p.setFont(QFont(MONO, 7))
            p.drawText(QRectF(r.x(), r.y(), r.width(), r.height()), Qt.AlignLeft | Qt.AlignTop, "\n".join(lines))
            if reads is not None:
                p.setPen(QColor("#2f6db5"))
                p.drawText(QRectF(r.x(), r.y(), r.width(), r.height()), Qt.AlignRight | Qt.AlignBottom, f"read {reads}x")
            return
        if self.spec and self.spec.touch:
            p.setPen(QColor("#333")); p.setFont(QFont(MONO, 7))
            disp = self.part.get("display") or "(no display)"
            down = st.get("down") if st else False
            p.drawText(r, Qt.AlignCenter, f"covers {disp}\n{'TOUCHED' if down else 'click the display'}")
            return
        if self.spec and self.spec.interactive == "analog":
            pin = self.part.get("pins", {}).get("sig")
            v = self.view.analog_values.get(pin, float(self.part.get("value", 1.65)))
            p.setPen(QColor("#333")); p.setFont(QFont(MONO, 9))
            p.drawText(QRectF(r.x(), r.y(), r.width(), 20), Qt.AlignCenter, f"{v:.2f} V")
            return

    def _paint_lcd(self, p: QPainter, r: QRectF) -> None:
        ty = self.part.get("type")
        cols, rows = (20, 4) if ty == "lcd2004" else (16, 2)
        st = self.state
        bl = st.get("backlight", True) if st else True
        p.fillRect(r, QColor("#7fb03a") if bl else QColor("#4b6224"))
        if not st or not st.get("display", False):
            return
        lines = st.get("lines") or []
        cg = st.get("cgram") or [0] * 64
        cw, chh = (r.width() - 8) / cols, (r.height() - 8) / rows
        px = min(cw / 6, chh / 9)
        ink = QColor("#1c2a0c")
        p.setFont(QFont(MONO, max(6, int(chh * 0.6)), QFont.Bold))
        for ri, line in enumerate(lines[:rows]):
            for ci, code in enumerate(line[:cols]):
                x0, y0 = r.x() + 4 + ci * cw, r.y() + 4 + ri * chh
                p.fillRect(QRectF(x0 + 0.5, y0 + 0.5, cw - 1, chh - 1), QColor(0, 0, 0, 18))
                if code < 8:      # custom glyph from CGRAM
                    for yy in range(8):
                        bits = cg[(code & 7) * 8 + yy]
                        for xx in range(5):
                            if bits & (0x10 >> xx):
                                p.fillRect(QRectF(x0 + 1 + xx * px, y0 + 1 + yy * px, px - 0.4, px - 0.4), ink)
                elif code != 32:
                    p.setPen(ink)
                    ch = chr(code) if 32 <= code < 127 else ("°" if code == 0xdf else "?")
                    p.drawText(QRectF(x0, y0, cw, chh), Qt.AlignCenter, ch)
        if st.get("cursor") or st.get("blink"):
            a = st.get("addr", 0)
            for ri in range(rows):
                base = [0, 0x40, cols, 0x40 + cols][ri]
                if base <= a < base + cols:
                    x0, y0 = r.x() + 4 + (a - base) * cw, r.y() + 4 + ri * chh
                    p.fillRect(QRectF(x0 + 1, y0 + chh - 3, cw - 2, 2), ink)

    # ---- interaction
    def term_at(self, scene_pos: QPointF) -> tuple[str, str] | None:
        for name, role, sp in self.terminals():
            if abs(sp.x() - scene_pos.x()) <= 7 and abs(sp.y() - scene_pos.y()) <= 7:
                return name, role
        return None

    def mousePressEvent(self, e) -> None:
        if e.button() == Qt.LeftButton:
            t = self.term_at(e.scenePos())
            if t:
                self.view.begin_wire(self, t[0], e.scenePos())
                e.accept()
                return
            ty = self.part.get("type")
            if self.running and ty == "keypad" and self._body_hit(e.pos()):
                k = self._key_at(e.pos())
                if k:
                    self._key_down = k
                    self.view.keyChanged.emit(self.pid, k, True)
                    self.update()
                e.accept()
                return
            if self.running and ty == "rotary_encoder" and self._body_hit(e.pos()):
                w, _h = self._size
                if e.pos().x() < 8 + 28:
                    self.view.encoderTurned.emit(self.pid, -1)
                elif e.pos().x() > w - 8 - 28:
                    self.view.encoderTurned.emit(self.pid, 1)
                else:
                    self.pressed = True
                    self.view.buttonChanged.emit(self.pid, True)
                e.accept()
                return
            if self.running and ty in ("battery", "tp4056") and self._body_hit(e.pos()):
                usb = bool((self.state or {}).get("usb", False))
                self.view.sensorSet.emit(self.pid, "usb", 0.0 if usb else 1.0)    # plug / unplug USB
                e.accept()
                return
            if self.running and ty in ("button", "switch") and self._body_hit(e.pos()):
                if ty == "button":
                    self.pressed = True
                    self.view.buttonChanged.emit(self.pid, True)
                else:
                    self.view.switchToggled.emit(self.pid)
                self.update()
                e.accept()
                return
            if self.running and self.spec and self.spec.display and self._body_hit(e.pos()) and self.image is not None:
                x, y = self._display_xy(e.pos())
                self.view.touched.emit(self.pid, x, y, True)
        super().mousePressEvent(e)
        self.selected_part.emit(self.pid)

    def _key_at(self, pos: QPointF) -> str | None:
        labels = keypad_labels(self.part)
        c, r = int((pos.x() - 12) // 40), int((pos.y() - 26) // 40)
        i = r * 4 + c
        return labels[i] if 0 <= c < 4 and 0 <= r < 4 and i < len(labels) else None

    def mouseReleaseEvent(self, e) -> None:
        if self._key_down:
            self.view.keyChanged.emit(self.pid, self._key_down, False)
            self._key_down = None
            self.update()
            e.accept()
            return
        if self.pressed:
            self.pressed = False
            self.view.buttonChanged.emit(self.pid, False)
            self.update()
            e.accept()
            return
        if self.running and self.spec and self.spec.display and self.image is not None and self._body_hit(e.pos()):
            x, y = self._display_xy(e.pos())
            self.view.touched.emit(self.pid, x, y, False)
        super().mouseReleaseEvent(e)
        if self.pos() != QPointF(self.part.get("x", 0), self.part.get("y", 0)):
            self.moved.emit(self.pid, self.pos().x(), self.pos().y())

    def wheelEvent(self, e) -> None:
        if self.running and self.part.get("type") == "rotary_encoder":
            self.view.encoderTurned.emit(self.pid, 1 if e.delta() > 0 else -1)
            e.accept()
            return
        super().wheelEvent(e)

    def _body_hit(self, pos: QPointF) -> bool:
        w, h = self._size
        return QRectF(8, 22, w - 16, h - 30).contains(pos)

    def _display_xy(self, pos: QPointF) -> tuple[int, int]:
        """The display pixel under `pos`; a click on the part's frame goes to the nearest edge pixel."""
        k = self.scale_factor
        x, y = int((pos.x() - 12) / k), int((pos.y() - 26) / k)
        if self.image is not None:
            x = max(0, min(self.image.width() - 1, x))
            y = max(0, min(self.image.height() - 1, y))
        return x, y

    def itemChange(self, change, value):
        if change == QGraphicsItem.ItemPositionHasChanged:
            self.view.reroute()
        return super().itemChange(change, value)

    def contextMenuEvent(self, e) -> None:
        t = self.term_at(e.scenePos())
        m = QMenu()
        if t and t[0] in self.part.get("pins", {}):
            a = m.addAction(f"Disconnect {t[0]}")
            a.triggered.connect(lambda: self.view.wireRequested.emit(self.pid, t[0], -1))
            m.addSeparator()
        m.addAction("Properties").triggered.connect(lambda: self.selected_part.emit(self.pid))
        m.addAction("Duplicate").triggered.connect(lambda: self.view.duplicateRequested.emit(self.pid))
        m.addAction("Delete").triggered.connect(lambda: self.view.deleteRequested.emit(self.pid))
        m.exec(e.screenPos())


def _matrix_shape(part: dict) -> tuple[int, int]:
    """An LED matrix's rows and columns: the r/c pins wired (5 x 8 before any are)."""
    pins = part.get("pins") or {}
    rows = sum(1 for i in range(1, 9) if f"r{i}" in pins) or 5
    cols = sum(1 for i in range(1, 17) if f"c{i}" in pins) or 8
    return rows, cols


class CircuitView(QGraphicsView):
    partSelected = Signal(str)
    boardSelected = Signal()                     # the board (or the empty canvas) was clicked
    partMoved = Signal(str, float, float)
    wireRequested = Signal(str, str, int)        # part, pin name, gpio (-1 = disconnect)
    addRequested = Signal(str, float, float)
    deleteRequested = Signal(str)
    duplicateRequested = Signal(str)
    buttonChanged = Signal(str, bool)
    switchToggled = Signal(str)
    analogChanged = Signal(str, float)
    touched = Signal(str, int, int, bool)
    encoderTurned = Signal(str, int)
    sensorSet = Signal(str, str, float)        # part, value name, value (the battery's USB plug)
    keyChanged = Signal(str, str, bool)
    pcTyped = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setScene(QGraphicsScene(self))
        self.scene().setBackgroundBrush(QColor("#ecece6"))
        self.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        self.setDragMode(QGraphicsView.RubberBandDrag)
        self.setAcceptDrops(True)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.board: BoardItem | None = None
        self.items_by_id: dict[str, PartItem] = {}
        self.wires: list[QGraphicsPathItem] = []
        self.analog_values: dict[int, float] = {}
        self.audio_peak = 0
        self.running = False
        self._wire_from: tuple[PartItem, str] | None = None
        self._rubber: QGraphicsPathItem | None = None
        self._display_versions: dict[str, int] = {}
        self._zoom = 1.0
        self.key_buttons: dict[str, str] = {}
        self.has_keyboard = False

    # ---- model
    def load(self, project) -> None:
        sel = [i.pid for i in self.items_by_id.values() if i.isSelected()]
        images = {pid: it.image for pid, it in self.items_by_id.items()}
        states = {pid: it.state for pid, it in self.items_by_id.items()}
        self.scene().clear()
        self.items_by_id.clear()
        self.wires.clear()
        self._rubber = None
        self.board = BoardItem(project.board)
        self.board.setPos(20, 20)
        self.scene().addItem(self.board)
        self.key_buttons = {}
        self.has_keyboard = sum(1 for q in project.parts if q.get("type") == "keypad") >= 2
        for part in project.parts:
            it = PartItem(part, self)
            it.moved.connect(self.partMoved)
            it.selected_part.connect(self.partSelected)
            it.running = self.running
            self.scene().addItem(it)
            self.items_by_id[part["id"]] = it
            if part["id"] in images and images[part["id"]] is not None:
                it.set_image(images[part["id"]])
            if part["id"] in states:
                it.state = states[part["id"]]
            if part["id"] in sel:
                it.setSelected(True)
            if part.get("key"):
                self.key_buttons[str(part["key"]).lower()] = part["id"]
        self.reroute()
        r = self.scene().itemsBoundingRect().adjusted(-200, -200, 600, 400)
        self.setSceneRect(r)

    def reroute(self) -> None:
        """Orthogonal wires in separate lanes: right-header pins run out to the right; left-header
        pins run up and over the board, so no wire crosses the board itself."""
        if not self.board:
            return
        for w in self.wires:
            self.scene().removeItem(w)
        self.wires.clear()
        self.board.used = {}
        b = self.board
        top = b.mapToScene(QPointF(0, 0)).y()
        left_x = b.mapToScene(QPointF(0, 0)).x()
        right_x = b.mapToScene(QPointF(b.w, 0)).x()
        lane_r = lane_l = 0
        conns = []
        for it in self.items_by_id.values():
            wired = it.part.get("pins", {})
            for name, role, sp in it.terminals():
                g = wired.get(name)
                if g is None:
                    continue
                col = ROLE_COLORS.get(role, QColor("#555"))
                b.used[g] = col
                bp = b.pin_pos(g)
                if bp is not None:
                    conns.append((bp, sp, col, f"{it.pid}.{name} -> GPIO{g}", g))
        # lanes ordered by pin height keep the verticals from crossing each other; left-header
        # wires come down in the lanes after the right-header ones, in the gap next to the board
        n_right = sum(1 for c in conns if c[0].x() > (left_x + right_x) / 2)
        pitch = 5 if len(conns) <= 18 else 4
        for bp, sp, col, tip, g in sorted(conns, key=lambda c: (c[0].x(), c[0].y())):
            path = QPainterPath(bp)
            if bp.x() > (left_x + right_x) / 2:
                x_lane = right_x + 14 + lane_r * pitch
                lane_r += 1
                if sp.x() < x_lane + 6:          # a part left of the lane: come back in from its left side
                    path.lineTo(x_lane, bp.y())
                    path.lineTo(x_lane, sp.y())
                else:
                    path.lineTo(x_lane, bp.y())
                    path.lineTo(x_lane, sp.y())
                path.lineTo(sp)
            else:
                x_out = left_x - 14 - lane_l * pitch
                y_top = top - 14 - lane_l * pitch
                x_in = right_x + 14 + (n_right + lane_l) * pitch
                lane_l += 1
                path.lineTo(x_out, bp.y())
                path.lineTo(x_out, y_top)
                path.lineTo(x_in, y_top)
                path.lineTo(x_in, sp.y())
                path.lineTo(sp)
            w = QGraphicsPathItem(path)
            w.setPen(QPen(col, 1.5))
            w.setZValue(-0.5)
            w.setToolTip(tip)
            self.scene().addItem(w)
            self.wires.append(w)
        for it in self.items_by_id.values():                # keypads wired to a controller
            ctrl = self.items_by_id.get(it.part.get("ctrl") or "")
            if it.part.get("type") == "keypad" and ctrl:
                a = it.mapToScene(QPointF(it._size[0] / 2, 0))
                c = ctrl.mapToScene(QPointF(ctrl._size[0] / 2, ctrl._size[1]))
                path = QPainterPath(a)
                path.lineTo(a.x(), (a.y() + c.y()) / 2)
                path.lineTo(c.x(), (a.y() + c.y()) / 2)
                path.lineTo(c)
                w = QGraphicsPathItem(path)
                w.setPen(QPen(QColor("#8a3fb5"), 1.2, Qt.DashLine))
                w.setZValue(-0.6)
                w.setToolTip(f"{it.pid}: controller {ctrl.pid} rows {it.part.get('row0', 0)}.. cols {it.part.get('col0', 0)}..")
                self.scene().addItem(w)
                self.wires.append(w)
            cell = self.items_by_id.get(it.part.get("cell") or "")
            if it.part.get("type") in ("tp4056", "max17048") and cell:
                # power link to the LiPo cell: a red dashed line, top centre to the cell's bottom centre
                a = it.mapToScene(QPointF(it._size[0] / 2, 0))
                c = cell.mapToScene(QPointF(cell._size[0] / 2, cell._size[1]))
                if a.y() < c.y():
                    a = it.mapToScene(QPointF(it._size[0] / 2, it._size[1])); c = cell.mapToScene(QPointF(cell._size[0] / 2, 0))
                path = QPainterPath(a)
                path.lineTo(a.x(), (a.y() + c.y()) / 2)
                path.lineTo(c.x(), (a.y() + c.y()) / 2)
                path.lineTo(c)
                w = QGraphicsPathItem(path)
                w.setPen(QPen(QColor("#c0392b"), 1.6, Qt.DashLine))
                w.setZValue(-0.6)
                w.setToolTip(f"{it.pid} {'charges' if it.part.get('type') == 'tp4056' else 'measures'} {cell.pid}")
                self.scene().addItem(w)
                self.wires.append(w)
        b.update()

    def set_running(self, running: bool) -> None:
        self.running = running
        for it in self.items_by_id.values():
            it.running = running
            it.update()

    def update_live(self, session) -> None:
        """Called by a timer while a simulation runs."""
        if not session:
            return
        parts = session.parts
        for pid, it in self.items_by_id.items():
            it.set_state(parts.get(pid))
            if it.spec and it.spec.display:
                idx = session.display_index(pid)
                if idx is None:
                    continue
                d = session.displays.get(idx)
                if not d:
                    continue
                w, h, raw, ver = d
                if self._display_versions.get(pid) == ver:
                    continue
                self._display_versions[pid] = ver
                img = QImage(raw, w, h, w * 2, QImage.Format_RGB16).copy()
                it.set_image(img)
        self.analog_values = dict(session.analog_in)
        peak = session.audio_peak if session.audio_total != getattr(self, "_audio_seen", -1) else 0
        self._audio_seen = session.audio_total
        if peak != getattr(self, "audio_peak", 0):
            self.audio_peak = peak
            for it in self.items_by_id.values():
                if it.part.get("type") == "max98357a":
                    it.update()

    def clear_live(self) -> None:
        self._display_versions.clear()
        for it in self.items_by_id.values():
            it.state = {}
            it.update()

    def selected_ids(self) -> list[str]:
        """Every selected part (a rubber band selects several)."""
        return [pid for pid, it in self.items_by_id.items() if it.isSelected()]

    def select(self, pid: str | None) -> None:
        for k, it in self.items_by_id.items():
            it.setSelected(k == pid)
        if self.board is not None:
            self.board.setSelected(not pid)

    def highlight(self, pid: str | None) -> None:
        """Mark a part (e.g. the one under the mouse in a wiring menu) and bring it into view."""
        for k, it in self.items_by_id.items():
            on = k == pid
            if getattr(it, "highlighted", False) != on:
                it.highlighted = on
                it.update()
                if on:
                    self.ensureVisible(it, 40, 40)

    # ---- wiring by drag
    def begin_wire(self, item: PartItem, pin: str, pos: QPointF) -> None:
        self._wire_from = (item, pin)
        self._rubber = QGraphicsPathItem()
        self._rubber.setPen(QPen(QColor("#2f6db5"), 1.5, Qt.DashLine))
        self.scene().addItem(self._rubber)

    def mouseMoveEvent(self, e) -> None:
        if self._wire_from and self._rubber:
            item, pin = self._wire_from
            start = next((sp for n, r, sp in item.terminals() if n == pin), None)
            if start is not None:
                path = QPainterPath(start)
                path.lineTo(self.mapToScene(e.position().toPoint()))
                self._rubber.setPath(path)
            g = self.board.gpio_at(self.mapToScene(e.position().toPoint())) if self.board else None
            if self.board and g != self.board.hover_gpio:
                self.board.hover_gpio = g
                self.board.update()
            return
        super().mouseMoveEvent(e)

    def mousePressEvent(self, e) -> None:
        if e.button() == Qt.LeftButton and self.itemAt(e.position().toPoint()) is None:
            self.boardSelected.emit()                  # a click on the empty canvas: back to the board
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e) -> None:
        if self._wire_from:
            item, pin = self._wire_from
            g = self.board.gpio_at(self.mapToScene(e.position().toPoint())) if self.board else None
            if self._rubber:
                self.scene().removeItem(self._rubber)
            self._rubber = None
            self._wire_from = None
            if g is not None:
                self.wireRequested.emit(item.pid, pin, g)
            return
        super().mouseReleaseEvent(e)

    # ---- palette drops, zoom, keys
    def dragEnterEvent(self, e) -> None:
        if e.mimeData().hasFormat(MIME_PART):
            e.acceptProposedAction()

    def dragMoveEvent(self, e) -> None:
        if e.mimeData().hasFormat(MIME_PART):
            e.acceptProposedAction()

    def dropEvent(self, e) -> None:
        if e.mimeData().hasFormat(MIME_PART):
            t = bytes(e.mimeData().data(MIME_PART)).decode()
            p = self.mapToScene(e.position().toPoint())
            self.addRequested.emit(t, p.x(), p.y())
            e.acceptProposedAction()

    def wheelEvent(self, e) -> None:
        if e.modifiers() & Qt.ControlModifier:
            self.zoom(1.15 if e.angleDelta().y() > 0 else 1 / 1.15)
        else:
            super().wheelEvent(e)

    def _pixel_snap(self, z: float, mode: str) -> float:
        """A zoom near `z` at which the circuit's displays get a whole number of screen pixels per display pixel
        (drawn pixel-exact, without a black margin). mode "down": the largest such zoom not above z (fit: everything
        still fits); "near": the closest one if within 8 %, else z unchanged (Ctrl+wheel stays free)."""
        ks = [it.scale_factor for it in self.scene().items() if isinstance(it, PartItem) and it.spec and it.spec.display]
        if not ks:
            return z
        unit = max(ks) * self.devicePixelRatioF()                 # screen pixels per display pixel at zoom 1
        per = z * unit
        if per < 1:
            return z
        if mode == "down":
            return int(per + 1e-6) / unit
        n = max(1, round(per))
        return n / unit if abs(n - per) / per <= 0.08 else z

    def _set_zoom(self, z: float) -> None:
        self._zoom = z
        self.setTransform(QTransform.fromScale(z, z))

    def zoom(self, k: float) -> None:
        self._set_zoom(self._pixel_snap(max(0.25, min(5.0, self._zoom * k)), "near"))

    def zoom_reset(self) -> None:
        self._set_zoom(self._pixel_snap(1.0, "near"))

    def fit(self) -> None:
        r = self.scene().itemsBoundingRect().adjusted(-20, -20, 20, 20)
        self.fitInView(r, Qt.KeepAspectRatio)
        z = self._pixel_snap(self.transform().m11(), "down")
        self._set_zoom(z)
        self.centerOn(r.center())

    PC_KEYS = {Qt.Key_Return: "{ENTER}", Qt.Key_Enter: "{ENTER}", Qt.Key_Backspace: "{BKSP}", Qt.Key_Escape: "{ESC}",
               Qt.Key_Tab: "{TAB}", Qt.Key_Up: "{UP}", Qt.Key_Down: "{DOWN}", Qt.Key_Left: "{LEFT}", Qt.Key_Right: "{RIGHT}",
               Qt.Key_Home: "{HOME}", Qt.Key_End: "{END}", Qt.Key_Delete: "{DEL}", Qt.Key_PageUp: "{PGUP}", Qt.Key_PageDown: "{PGDN}"}

    def keyPressEvent(self, e) -> None:
        # while a simulation with a keyboard runs, the PC keyboard types on it (no part key shortcut taken)
        if self.running and self.has_keyboard and not (self.key_buttons.get(e.text().lower())):
            t = self.PC_KEYS.get(e.key()) or (e.text() if e.text() and e.text().isprintable() else None)
            if t:
                self.pcTyped.emit(t)
                return
        if e.key() in (Qt.Key_Delete, Qt.Key_Backspace):
            for it in list(self.items_by_id.values()):
                if it.isSelected():
                    self.deleteRequested.emit(it.pid)
            return
        if self.running and not e.isAutoRepeat():
            pid = self.key_buttons.get(e.text().lower())
            if pid:
                self.buttonChanged.emit(pid, True)
                return
        super().keyPressEvent(e)

    def keyReleaseEvent(self, e) -> None:
        if self.running and not e.isAutoRepeat():
            pid = self.key_buttons.get(e.text().lower())
            if pid:
                self.buttonChanged.emit(pid, False)
                return
        super().keyReleaseEvent(e)
