"""選一件工作來連結：搜尋標題、內容、tag、分類；沒輸入時列出最近 30 天的工作。每件工作只列最新那則。"""
from datetime import date, timedelta

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QDialogButtonBox, QHeaderView, QLabel, QLineEdit, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout,
)

from ..db import STATUS_ICONS, STATUS_LABELS, Database, Entry
from .entry_dialog import STATUS_COLORS

RECENT_DAYS = 30


def latest_per_work(db: Database, entries: list[Entry], exclude_roots=()) -> list[Entry]:
    """每件工作（延續鏈）只留最新的一則，新的在前；exclude_roots 裡的工作不列。"""
    roots = db.root_map()
    latest: dict[int, Entry] = {}
    for e in entries:
        root = roots.get(e.id, e.id)
        if root in exclude_roots:
            continue
        cur = latest.get(root)
        if cur is None or (e.date, e.start_date, e.start, e.id) > (cur.date, cur.start_date, cur.start, cur.id):
            latest[root] = e
    # 搜尋只找到舊的那則時，換成那件工作真正最新的一則
    result = []
    for root, e in latest.items():
        chain = db.chain(root)
        result.append(chain[-1] if chain else e)
    return sorted(result, key=lambda e: (e.date, e.start_date, e.start, e.id), reverse=True)


class LinkPicker(QDialog):
    """exclude：不能選的紀錄 id（自己這件工作、已經連過的）；它們所在的整件工作都不列出。"""

    def __init__(self, db: Database, exclude=(), parent=None, today: str | None = None,
                 title: str = "連結到另一件工作", ok_text: str = "連結"):
        super().__init__(parent)
        self.db = db
        roots = db.root_map()
        self.exclude_roots = {roots.get(i, i) for i in exclude if i is not None}
        self.today = today or date.today().isoformat()
        self.setWindowTitle(title)
        self.setMinimumWidth(820)  # 日期、狀態、分類、工作四欄都看得到
        self.resize(1040, 540)

        self.box = QLineEdit()
        self.box.setPlaceholderText("搜尋標題、內容、tag、分類…（空白分隔多個詞，#詞 只找 tag）")
        self.box.setClearButtonEnabled(True)
        self._timer = QTimer(self, singleShot=True, interval=200)
        self._timer.timeout.connect(self.run)
        self.box.textChanged.connect(lambda _t: self._timer.start())
        self.hint = QLabel()
        self.hint.setStyleSheet("color:#666;")

        self.results = QTreeWidget()
        self.results.setHeaderLabels(["日期", "狀態", "分類", "工作"])
        self.results.setRootIsDecorated(False)
        self.results.setAlternatingRowColors(True)
        self.results.setSelectionMode(QAbstractItemView.SingleSelection)
        header = self.results.header()
        for col in range(3):
            header.setSectionResizeMode(col, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.Stretch)
        header.setStretchLastSection(False)
        self.results.itemActivated.connect(lambda _i, _c=0: self.accept())
        self.results.currentItemChanged.connect(lambda *_: self._update_ok())

        self.buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.buttons.button(QDialogButtonBox.Ok).setText(ok_text)
        self.buttons.button(QDialogButtonBox.Cancel).setText("取消")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(self.box)
        layout.addWidget(self.hint)
        layout.addWidget(self.results, 1)
        layout.addWidget(self.buttons)
        self.run()
        self.box.setFocus()

    def run(self):
        query = self.box.text().strip()
        if query:
            found = self.db.search(query)
            self.hint.setText(f"找到 {{}} 件工作。雙擊或按「{self.buttons.button(QDialogButtonBox.Ok).text()}」選取。")
        else:
            start = (date.fromisoformat(self.today) - timedelta(days=RECENT_DAYS)).isoformat()
            found = self.db.entries_between(start, self.today)
            self.hint.setText(f"最近 {RECENT_DAYS} 天的 {{}} 件工作；要找更早的請輸入關鍵字。")
        works = latest_per_work(self.db, found, self.exclude_roots)
        self.hint.setText(self.hint.text().format(len(works)))
        self.results.clear()
        for e in works:
            item = QTreeWidgetItem([e.date, f"{STATUS_ICONS[e.status]} {STATUS_LABELS[e.status]}", e.category,
                                    e.summary])
            item.setForeground(1, QColor(STATUS_COLORS[e.status]))
            item.setToolTip(3, f"【{e.title}】\n{e.text}" if e.title else e.text)
            item.setData(0, Qt.UserRole, e.id)
            self.results.addTopLevelItem(item)
        if works:
            self.results.setCurrentItem(self.results.topLevelItem(0))
        self._update_ok()

    def _update_ok(self):
        self.buttons.button(QDialogButtonBox.Ok).setEnabled(self.results.currentItem() is not None)

    def selected_id(self) -> int | None:
        item = self.results.currentItem()
        return item.data(0, Qt.UserRole) if item else None
