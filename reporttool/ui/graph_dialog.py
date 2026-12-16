"""關係圖視窗：以一件工作為中心，畫出它和直接、間接連到的工作。用 QPainter 自己畫，資料見 reporttool/graph.py。"""
from pathlib import Path

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import (
    QDialog, QFileDialog, QHBoxLayout, QLabel, QMessageBox, QPushButton, QScrollArea, QToolTip, QVBoxLayout,
    QWidget,
)

from ..db import STATUS_ICONS, STATUS_LABELS, UNFINISHED, Database
from ..graph import Edge, Graph, Node, build_graph
from .entry_dialog import STATUS_COLORS

NODE_W = 220
NODE_H = 58
COL_GAP = 80  # 欄與欄之間（畫箭頭的地方）
ROW_GAP = 22
MARGIN = 28
ACTIVE = QColor("#d33a3a")  # 還卡著的 block
RESOLVED = QColor("#a8adb3")  # 已解除的 block
LINK = QColor("#3a6fd8")  # 關聯
TEXT = QColor("#333333")
MUTED = QColor("#888888")
CENTER_BG = QColor("#fff6d8")
SELECTED = QColor("#2f6fd6")

LEGEND = (f'<span style="color:{ACTIVE.name()};">━━▶ ⛔ 還卡著</span>　'
          f'<span style="color:{RESOLVED.name()};">━━▶ 已解除</span>　'
          f'<span style="color:{LINK.name()};">╌╌ 🔗 關聯</span>　'
          '<span style="color:#666;">左邊的要先完成；點一下選取，雙擊跳到那件工作</span>')


class GraphView(QWidget):
    entry_activated = Signal(int)  # 雙擊：跳到那件工作最新的一則
    selection_changed = Signal()

    def __init__(self, graph: Graph, parent=None):
        super().__init__(parent)
        self.graph = graph
        self.selected: int | None = None  # 選取的節點 root id
        self.setMouseTracking(True)
        self.setAutoFillBackground(True)
        pal = self.palette()
        pal.setColor(self.backgroundRole(), Qt.white)
        self.setPalette(pal)
        layers = graph.layers
        self.tallest = max((len(c) for c in layers), default=1)
        width = MARGIN * 2 + len(layers) * NODE_W + max(len(layers) - 1, 0) * COL_GAP + 60  # 60：同一欄關聯的弧線
        height = MARGIN * 2 + self.tallest * NODE_H + (self.tallest - 1) * ROW_GAP
        self.column_sizes = [len(c) for c in layers]
        self.setFixedSize(int(width), int(height))
        self.waiting = {e.dst for e in graph.edges if e.active(graph.nodes)
                        and graph.nodes[e.dst].entry.status in UNFINISHED}

    # ---- 座標 ----

    def node_rect(self, node: Node) -> QRectF:
        x = MARGIN + node.layer * (NODE_W + COL_GAP)
        offset = (self.tallest - self.column_sizes[node.layer]) * (NODE_H + ROW_GAP) / 2  # 每欄上下置中
        y = MARGIN + offset + node.row * (NODE_H + ROW_GAP)
        return QRectF(x, y, NODE_W, NODE_H)

    def hit(self, pos) -> Node | None:
        for node in self.graph.nodes.values():
            if self.node_rect(node).contains(QPointF(pos)):
                return node
        return None

    # ---- 畫 ----

    def edge_path(self, edge: Edge) -> tuple[QPainterPath, QPointF, QPointF]:
        """（線, 終點, 終點的方向參考點）。不同欄：左邊方塊的右側接到右邊方塊的左側；同一欄：從右側繞一個弧。"""
        a, b = self.graph.nodes[edge.src], self.graph.nodes[edge.dst]
        ra, rb = self.node_rect(a), self.node_rect(b)
        path = QPainterPath()
        if a.layer == b.layer:
            start = QPointF(ra.right(), ra.center().y())
            end = QPointF(rb.right(), rb.center().y())
            bulge = 34 + 10 * abs(a.row - b.row)
            c1, c2 = start + QPointF(bulge, 0), end + QPointF(bulge, 0)
        else:
            if a.layer < b.layer:
                start, end = QPointF(ra.right(), ra.center().y()), QPointF(rb.left(), rb.center().y())
            else:  # 理論上不會發生（被卡住的在右邊）；照樣畫，從左側接回去
                start, end = QPointF(ra.left(), ra.center().y()), QPointF(rb.right(), rb.center().y())
            dx = (end.x() - start.x()) / 2
            c1, c2 = QPointF(start.x() + dx, start.y()), QPointF(end.x() - dx, end.y())
        path.moveTo(start)
        path.cubicTo(c1, c2, end)
        return path, end, c2

    def paint_edge(self, p: QPainter, edge: Edge):
        path, end, toward = self.edge_path(edge)
        if edge.kind == "block":
            color = ACTIVE if edge.active(self.graph.nodes) else RESOLVED
            p.setPen(QPen(color, 2.2 if color == ACTIVE else 1.6))
        else:
            color = LINK
            p.setPen(QPen(color, 1.6, Qt.DashLine))
        p.setBrush(Qt.NoBrush)
        p.drawPath(path)
        if edge.kind != "block":
            return
        direction = end - toward  # 箭頭：沿著曲線最後一段的方向
        length = max((direction.x() ** 2 + direction.y() ** 2) ** 0.5, 1e-6)
        ux, uy = direction.x() / length, direction.y() / length
        back = QPointF(end.x() - ux * 10, end.y() - uy * 10)
        side = QPointF(-uy * 5, ux * 5)
        p.setPen(Qt.NoPen)
        p.setBrush(color)
        p.drawPolygon(QPolygonF([end, back + side, back - side]))

    def paint_node(self, p: QPainter, node: Node):
        rect = self.node_rect(node)
        e = node.entry
        color = QColor(STATUS_COLORS[e.status])
        center = node.root == self.graph.center
        p.setPen(QPen(color, 3 if center else 1.5))
        p.setBrush(CENTER_BG if center else QColor("white"))
        p.drawRoundedRect(rect, 6, 6)
        p.setPen(Qt.NoPen)
        p.setBrush(color)
        p.drawRoundedRect(QRectF(rect.left() + 1.5, rect.top() + 1.5, 6, rect.height() - 3), 3, 3)  # 左邊的狀態色條
        if node.root == self.selected:
            p.setPen(QPen(SELECTED, 1.5, Qt.DashLine))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(rect.adjusted(-4, -4, 4, 4), 8, 8)

        finished = e.status not in UNFINISHED
        text_rect = rect.adjusted(14, 6, -8, -6)
        bold = QFont(self.font())
        bold.setBold(True)
        title = ("⛔ " if node.root in self.waiting else "") + e.summary
        p.setFont(bold)
        p.setPen(MUTED if finished else TEXT)
        p.drawText(QRectF(text_rect.left(), text_rect.top(), text_rect.width(), 22), Qt.AlignLeft | Qt.AlignVCenter,
                   QFontMetrics(bold).elidedText(title, Qt.ElideRight, int(text_rect.width())))
        p.setFont(self.font())
        line = f"{STATUS_ICONS[e.status]} {STATUS_LABELS[e.status]}　{e.date[5:]}　{e.category or '未分類'}"
        p.setPen(MUTED)
        p.drawText(QRectF(text_rect.left(), text_rect.top() + 24, text_rect.width(), 20),
                   Qt.AlignLeft | Qt.AlignVCenter,
                   QFontMetrics(self.font()).elidedText(line, Qt.ElideRight, int(text_rect.width())))

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        # 先畫已解除、關聯，再畫還卡著的，紅色的在最上面
        for edge in sorted(self.graph.edges, key=lambda e: e.active(self.graph.nodes)):
            self.paint_edge(p, edge)
        for node in self.graph.nodes.values():
            self.paint_node(p, node)
        p.end()

    # ---- 互動 ----

    def tooltip(self, node: Node) -> str:
        e = node.entry
        lines = [f"【{e.summary}】", f"{STATUS_LABELS[e.status]}　{e.date}　{e.category or '未分類'}"]
        waits = [self.graph.nodes[x.src].entry.summary for x in self.graph.edges
                 if x.dst == node.root and x.active(self.graph.nodes)]
        holds = [self.graph.nodes[x.dst].entry.summary for x in self.graph.edges
                 if x.src == node.root and x.active(self.graph.nodes)]
        if waits:
            lines.append("⛔ 等待：" + "、".join(f"【{w}】" for w in waits))
        if holds:
            lines.append("⛔ 卡住：" + "、".join(f"【{h}】" for h in holds))
        body = e.text.strip().splitlines()[:4]
        if body:
            lines += [""] + body
        return "\n".join(lines)

    def event(self, event):
        if event.type() == QEvent.ToolTip:
            node = self.hit(event.pos())
            if node:
                QToolTip.showText(event.globalPos(), self.tooltip(node), self)
            else:
                QToolTip.hideText()
                event.ignore()
            return True
        return super().event(event)

    def select(self, root: int | None):
        self.selected = root
        self.update()
        self.selection_changed.emit()

    def mousePressEvent(self, event):
        node = self.hit(event.position().toPoint())
        self.select(node.root if node else None)

    def mouseDoubleClickEvent(self, event):
        node = self.hit(event.position().toPoint())
        if node:
            self.entry_activated.emit(node.entry.id)


class GraphDialog(QDialog):
    """「🕸 關係圖」：以一件工作為中心，不會擋住主視窗；可以換成以別的工作為中心、存成 PNG。"""
    entry_activated = Signal(int)

    def __init__(self, db: Database, entry_id: int, output_dir: Path, parent=None):
        super().__init__(parent)
        self.db = db
        self.output_dir = Path(output_dir)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.resize(1200, 620)

        self.title = QLabel()
        title_font = QFont(self.title.font())
        title_font.setBold(True)
        title_font.setPointSizeF(title_font.pointSizeF() + 1)
        self.title.setFont(title_font)
        legend = QLabel(LEGEND)
        self.center_btn = QPushButton("以它為中心")
        self.center_btn.setToolTip("改成以選取的工作為中心重畫")
        self.center_btn.setAutoDefault(False)
        self.center_btn.clicked.connect(lambda: self.view.selected and self.show_work(self.view.graph.nodes[self.view.selected].entry.id))
        self.jump_btn = QPushButton("跳到這件工作")
        self.jump_btn.setAutoDefault(False)
        self.jump_btn.clicked.connect(lambda: self.view.selected and self.entry_activated.emit(self.view.graph.nodes[self.view.selected].entry.id))
        refresh = QPushButton("重新整理")
        refresh.setAutoDefault(False)
        refresh.clicked.connect(lambda: self.show_work(self.entry_id))
        save = QPushButton("存成 PNG…")
        save.setAutoDefault(False)
        save.clicked.connect(self.ask_save)
        top = QHBoxLayout()
        top.addWidget(self.title, 1)
        top.addWidget(self.center_btn)
        top.addWidget(self.jump_btn)
        top.addWidget(refresh)
        top.addWidget(save)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(False)
        self.scroll.setAlignment(Qt.AlignCenter)
        self.scroll.setStyleSheet("QScrollArea { background: white; }")
        self.empty = QLabel()
        self.empty.setStyleSheet("color:#888;")

        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(legend)
        layout.addWidget(self.scroll, 1)
        layout.addWidget(self.empty)
        self.view: GraphView | None = None
        self.show_work(entry_id)

    def show_work(self, entry_id: int):
        graph = build_graph(self.db, entry_id)
        if graph is None:
            return
        self.entry_id = entry_id
        center = graph.nodes[graph.center].entry
        self.title.setText(f"【{center.summary}】的關係圖：{len(graph.nodes)} 件工作")
        self.setWindowTitle(f"關係圖：【{center.summary}】")
        self.view = GraphView(graph)
        self.view.entry_activated.connect(self.entry_activated)
        self.view.selection_changed.connect(self._update_buttons)
        self.scroll.setWidget(self.view)  # 舊的 view 由 QScrollArea 刪除
        self._scroll_to_center()
        waiting = graph.waiting_count()
        if len(graph.nodes) == 1:
            self.empty.setText("這件工作還沒有連結：在記錄視窗的「🔗 連結」可以加入關聯或標記被卡住。")
        elif waiting:
            self.empty.setText(f"還有 {waiting} 個卡住的關係沒解除。")
        else:
            self.empty.setText("沒有還卡著的關係。")
        self._update_buttons()

    def _scroll_to_center(self):
        rect = self.view.node_rect(self.view.graph.nodes[self.view.graph.center])
        self.scroll.ensureVisible(int(rect.center().x()), int(rect.center().y()),
                                  int(NODE_W / 2 + COL_GAP + 20), int(NODE_H))

    def showEvent(self, event):
        super().showEvent(event)
        if self.view:
            self._scroll_to_center()

    def _update_buttons(self):
        selected = self.view.selected if self.view else None
        self.jump_btn.setEnabled(selected is not None)
        self.center_btn.setEnabled(selected is not None and selected != self.view.graph.center)

    def default_png_path(self) -> Path:
        center = self.view.graph.nodes[self.view.graph.center].entry
        return self.output_dir / f"relations_{center.date}_{center.id}.png"

    def save_png(self, path) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        if not self.view.grab().save(str(path), "PNG"):
            raise OSError(f"無法寫入 {path}")
        return path

    def ask_save(self):
        if self.view is None:
            return
        path, _ = QFileDialog.getSaveFileName(self, "存成 PNG", str(self.default_png_path()), "PNG 圖片 (*.png)")
        if not path:
            return
        try:
            self.save_png(path)
        except OSError as e:
            QMessageBox.warning(self, "存檔失敗", str(e))
