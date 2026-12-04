"""工程曲线绘制（落日黑曜石遥测示波卡）；只消费记录值，未定义信号断开连线。"""

import math

from direct.gui.DirectGui import OnscreenText
from panda3d.core import LineSegs, TextNode

from lab_signals import SIGNAL_BY_KEY
from ui.lab_widgets import (
    BORDER,
    LAB_ACCENT_A,
    LAB_ACCENT_B,
    LAB_CARD,
    LAB_GRID,
    LAB_TEXT,
    MUTED,
    rounded_panel,
)

TEXT = LAB_TEXT
COLORS = (LAB_ACCENT_A, LAB_ACCENT_B)


class LabPlot:
    def __init__(self, parent, font, box, key):
        self.root = parent.attachNewNode("lab-plot")
        self.font, self.box, self.keys = font, box, (key,)
        left, right, bottom, top = box
        rounded_panel(self.root, "signal-border", (left-.004, right+.004, bottom-.004, top+.004), BORDER, .024)
        rounded_panel(self.root, "signal-card", box, LAB_CARD, .022)
        self.title = OnscreenText(parent=self.root, font=font, text="", fg=TEXT,
            pos=(left+.055, top-.064), scale=.035, align=TextNode.ALeft, mayChange=True)
        self.readout = OnscreenText(parent=self.root, font=font, text="", fg=MUTED,
            pos=(left+.055, bottom+.032), scale=.030, align=TextNode.ALeft, mayChange=True)
        self.axis_labels = []
        self.lines = self.root.attachNewNode("curves")
        self.cursor = self.root.attachNewNode("cursor")
        self.duration = 1.
        self.series = []

    def update(self, records):
        self.lines.removeNode()
        self.lines = self.root.attachNewNode("curves")
        # 调用方固定传(A,B)槽；缺少A不能把当前B曲线错标成A。
        indexed = [(index, record.samples) for index, record in enumerate(records) if record is not None]
        series = [rows for _, rows in indexed]
        self.labels = ["AB"[index] for index, _ in indexed]
        self.series = series
        values = [
            row[key]
            for rows in series
            for row in rows
            for key in self.keys
            if row[key] is not None and math.isfinite(row[key])
        ]
        low, high = (min(values), max(values)) if values else (0., 1.)
        span = max(high-low, .1)
        power = 10**math.floor(math.log10(span/4))
        step = next(scale*power for scale in (1, 2, 2.5, 5, 10) if scale*power >= span/4)
        low, high = math.floor(low/step)*step, math.ceil(high/step)*step
        if high == low:
            low, high = low-step, high+step
        self.duration = max((rows[-1]["time"] for rows in series if rows), default=1.) or 1.
        left, right, bottom, top = self.box
        x0, x1, z0, z1 = left+.145, right-.060, bottom+.142, top-.118
        for label in self.axis_labels:
            label.destroy()
        self.axis_labels.clear()
        grid = LineSegs()
        grid.setColor(*LAB_GRID)
        for index in range(round((high-low)/step)+1):
            value = low+index*step
            z = z0+(value-low)/(high-low)*(z1-z0)
            grid.moveTo(x0, 0, z)
            grid.drawTo(x1, 0, z)
            label = f"{value:.4g}"
            self.axis_labels.append(OnscreenText(parent=self.root, font=self.font, text=label, fg=MUTED,
                pos=(x0-.022, z-.009), scale=.029, align=TextNode.ARight))
        for index in range(5):
            x = x0+index*(x1-x0)/4
            grid.moveTo(x, 0, z0)
            grid.drawTo(x, 0, z1)
            self.axis_labels.append(OnscreenText(parent=self.root, font=self.font,
                text=f"{self.duration*index/4:.1f}", fg=MUTED,
                pos=(x, z0-.042), scale=.029))
        self.lines.attachNewNode(grid.create())
        for slot, rows in indexed:
            color = COLORS[slot]
            for channel, key in enumerate(self.keys):
                curve = LineSegs()
                curve.setThickness(2.4)
                curve.setColor(*color)
                connected = False
                for index, row in enumerate(rows):
                    value = row[key]
                    if value is None or not math.isfinite(value) or (channel and index//6%2):
                        connected = False
                        continue
                    point = (x0+row["time"]/self.duration*(x1-x0), 0,
                             z0+(value-low)/(high-low)*(z1-z0))
                    curve.drawTo(*point) if connected else curve.moveTo(*point)
                    connected = True
                self.lines.attachNewNode(curve.create())
        signal = SIGNAL_BY_KEY[self.keys[0]]
        label = signal.label
        unit = signal.unit
        if len(self.keys) == 2:
            second = SIGNAL_BY_KEY[self.keys[1]]
            if self.keys[0].endswith("_fl") and self.keys[1].endswith("_fr"):
                label = label.replace(" FL", " · 前轮")
            elif self.keys[0].endswith("_rl") and self.keys[1].endswith("_rr"):
                label = label.replace(" RL", " · 后轮")
            elif self.keys == ("steering_request", "steering"):
                label = "转角请求 / 响应"
            else:
                label = f"{signal.label} / {second.label}"
                if second.unit != signal.unit:
                    unit = f"{signal.unit}, {second.unit}"
        self.title.setText(f"{label}  /  {unit}")

    def seek(self, time):
        self.cursor.removeNode()
        self.cursor = self.root.attachNewNode("cursor")
        left, right, bottom, top = self.box
        clamped = max(0., min(self.duration, time))
        x = left+.145+(clamped/self.duration)*(right-left-.205)
        lines = LineSegs()
        lines.setColor(*LAB_TEXT)
        lines.moveTo(x, 0, bottom+.142)
        lines.drawTo(x, 0, top-.118)
        self.cursor.attachNewNode(lines.create())
        values = []
        sample = round(clamped*120)
        for index, rows in enumerate(self.series):
            label = self.labels[index]
            if 0 <= sample < len(rows):
                row = rows[sample]
                formatted = [
                    f"{row[key]:.4g}" if row[key] is not None and math.isfinite(row[key]) else "—"
                    for key in self.keys
                ]
                values.append(f"{label} {' / '.join(formatted)}")
            else:
                values.append(f"{label} —")
        suffix = "  实线 / 虚线" if len(self.keys) > 1 else ""
        self.readout.setText(f"t {clamped:.3f} s    {'   '.join(values)}{suffix}")
