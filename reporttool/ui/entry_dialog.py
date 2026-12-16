"""新增／編輯紀錄的視窗（全域快捷鍵叫出的也是這個）。"""
import os
import re
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QDate, QModelIndex, Qt, Signal
from PySide6.QtGui import QImage, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QButtonGroup, QCheckBox, QComboBox, QCompleter, QDateEdit, QDialog, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QToolButton, QVBoxLayout, QWidget,
)

from ..db import (
    DEFAULT_PRIORITY, PRIORITIES, STATUS_LABELS, STATUSES, UNFINISHED, Database, Entry, Image, parse_clock, parse_tags, resolve_span,
    snap_clock, span_text,
)
from .category_picker import CategoryPicker

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp"}
STATUS_COLORS = {"todo": "#6b7580", "doing": "#2f6fd6", "waiting": "#e08a00", "review": "#8a4fd1",
                 "done": "#2e9d5b", "cancelled": "#a0a0a0"}


BLOCK_WARN_STATUSES = ("doing", "done")  # 還被卡住時，改成這些狀態要先確認


def confirm_blocked(parent, blockers: list[Entry], status: str) -> bool:
    """還被別的工作卡住時要改成進行中／完成：先提醒，使用者確定才繼續。沒被卡住直接 True。"""
    if status not in BLOCK_WARN_STATUSES or not blockers:
        return True
    names = "\n".join(f"・【{b.summary}】（{STATUS_LABELS[b.status]}）" for b in blockers)
    answer = QMessageBox.question(
        parent, "還在等其他工作",
        f"這件工作還被下面的工作卡住：\n{names}\n\n仍然要改成「{STATUS_LABELS[status]}」嗎？",
        QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
    return answer == QMessageBox.Yes


def notify_unblocked(parent, db: Database, entry_id: int, before: str | None):
    """這件工作剛完成或取消（before 是改之前的狀態，新紀錄是 None）：列出因此可以繼續的工作。"""
    entry = db.get_entry(entry_id)
    if entry is None or entry.status in UNFINISHED or (before is not None and before not in UNFINISHED):
        return
    ready = db.unblocked_by(entry_id)
    if ready:
        names = "\n".join(f"・【{w.summary}】（{STATUS_LABELS[w.status]}）" for w in ready)
        QMessageBox.information(parent, "可以繼續了", f"【{entry.summary}】{STATUS_LABELS[entry.status]}了，"
                                                     f"下面的工作不用再等它：\n{names}")


def now_parts() -> tuple[str, str]:
    """（今天 YYYY-MM-DD, 現在 HH:MM）；測試時可以替換。"""
    now = datetime.now()
    return now.strftime("%Y-%m-%d"), now.strftime("%H:%M")


def time_field(placeholder: str, tip: str) -> QLineEdit:
    edit = QLineEdit()
    edit.setPlaceholderText(placeholder)
    edit.setToolTip(tip)
    edit.setMaxLength(5)
    edit.setFixedWidth(64)
    edit.setAlignment(Qt.AlignCenter)

    def snap():  # 打完就顯示取整到 15 分鐘的結果；看不懂的留著，存檔時再提醒
        try:
            value = snap_clock(parse_clock(edit.text()))
        except ValueError:
            return
        if value != edit.text():
            edit.setText(value)

    edit.editingFinished.connect(snap)
    return edit


def date_field(tip: str, ref: str) -> QDateEdit:
    """時段的日期：按右邊的箭頭從日曆選，也可以直接打。預設是紀錄那天（ref）。"""
    edit = QDateEdit(QDate.fromString(ref, "yyyy-MM-dd"))
    edit.setCalendarPopup(True)
    edit.setDisplayFormat("yyyy-MM-dd")
    edit.setToolTip(f"{tip}：按右邊的箭頭從日曆選。預設是紀錄這一天；\n跨午夜、跨好幾天的工作把結束日期設成後來那天。")
    edit.setFixedWidth(116)
    edit.calendarWidget().setGridVisible(True)
    return edit


def date_value(edit: QDateEdit) -> str:
    return edit.date().toString("yyyy-MM-dd")


TIME_TIP = ("這件事的起訖時間（HH:MM，也可以打 0930），以 15 分鐘為一格，會四捨五入（09:07→09:00）。\n"
            "今天的新紀錄兩個都不填：起始＝今天前一筆的結束，結束＝存檔當下。\n"
            "補記別天的事、編輯舊紀錄時兩個都要填；結束時間最晚到現在。")


def extract_images(mime) -> list:
    """從剪貼簿／拖曳資料取出圖片：檔案回傳 Path，截圖回傳 QImage。"""
    if mime.hasUrls():
        files = [Path(u.toLocalFile()) for u in mime.urls() if u.isLocalFile()]
        files = [f for f in files if f.suffix.lower() in IMAGE_EXTS and f.is_file()]
        if files:
            return files
    if mime.hasImage():
        img = mime.imageData()
        if isinstance(img, QPixmap):
            img = img.toImage()
        if isinstance(img, QImage) and not img.isNull():
            return [img]
    return []


class PasteTextEdit(QPlainTextEdit):
    images_received = Signal(list)
    submit = Signal()

    def canInsertFromMimeData(self, source):
        return bool(extract_images(source)) or super().canInsertFromMimeData(source)

    def insertFromMimeData(self, source):
        images = extract_images(source)
        if images:
            self.images_received.emit(images)
        else:
            super().insertFromMimeData(source)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter) and event.modifiers() & Qt.ControlModifier:
            self.submit.emit()
            return
        super().keyPressEvent(event)


class TagEdit(QLineEdit):
    """可輸入多個 tag，輸入時針對目前這個 tag 自動補完。"""

    def __init__(self, tags: list[str], parent=None):
        super().__init__(parent)
        self.setPlaceholderText("#專案A #bug（空白分隔）")
        self._completer = QCompleter(tags, self)
        self._completer.setWidget(self)
        self._completer.setCaseSensitivity(Qt.CaseInsensitive)
        self._completer.setFilterMode(Qt.MatchContains)
        self._completer.activated.connect(self._insert_completion)
        self.textEdited.connect(self._update_completer)

    def _token_start(self) -> int:
        before = self.text()[: self.cursorPosition()]
        m = re.search(r"[^\s,，、]*$", before)
        return m.start()

    def _update_completer(self, _text):
        token = self.text()[self._token_start(): self.cursorPosition()].lstrip("#")
        popup = self._completer.popup()
        if not token:
            popup.hide()
            return
        self._completer.setCompletionPrefix(token)
        if self._completer.completionCount() == 0:
            popup.hide()
            return
        rect = self.cursorRect()
        rect.setWidth(max(200, popup.sizeHintForColumn(0) + 30))
        self._completer.complete(rect)

    def _insert_completion(self, value):
        tag = value.data() if isinstance(value, QModelIndex) else value
        start, cursor = self._token_start(), self.cursorPosition()
        before = self.text()[:start] + f"#{tag} "
        self.setText(before + self.text()[cursor:].lstrip())
        self.setCursorPosition(len(before))

    def keyPressEvent(self, event):
        if self._completer.popup().isVisible() and event.key() in (
                Qt.Key_Return, Qt.Key_Enter, Qt.Key_Escape, Qt.Key_Tab, Qt.Key_Backtab):
            event.ignore()
            return
        super().keyPressEvent(event)

    def tags(self) -> list[str]:
        return parse_tags(self.text())

    def set_tags(self, tags: list[str]):
        self.setText("".join(f"#{t} " for t in tags))

    def toggle_tag(self, tag: str):
        tags = self.tags()
        if tag in tags:
            tags.remove(tag)
        else:
            tags.append(tag)
        self.set_tags(tags)


class ImageItem(QFrame):
    removed = Signal(object)

    def __init__(self, pixmap: QPixmap, *, image: Image | None = None, src_path: Path | None = None,
                 qimage: QImage | None = None, include: bool = True, open_path: Path | None = None):
        super().__init__()
        self.image, self.src_path, self.qimage, self.open_path = image, src_path, qimage, open_path
        self.setFrameShape(QFrame.StyledPanel)

        thumb = QLabel()
        thumb.setFixedSize(120, 80)
        thumb.setAlignment(Qt.AlignCenter)
        thumb.setPixmap(pixmap.scaled(120, 80, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        if open_path:
            thumb.setToolTip("雙擊開啟原圖")
            thumb.mouseDoubleClickEvent = lambda _e: os.startfile(open_path)

        self.include_box = QCheckBox("給 AI")
        self.include_box.setChecked(include)
        self.include_box.setToolTip("取消勾選：不放進回報資料夾，只在 md 留附圖標記")
        remove = QToolButton()
        remove.setText("✕")
        remove.setToolTip("移除這張圖")
        remove.clicked.connect(lambda: self.removed.emit(self))

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.include_box)
        row.addStretch()
        row.addWidget(remove)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.addWidget(thumb)
        layout.addLayout(row)

    @property
    def include(self) -> bool:
        return self.include_box.isChecked()


class ImageStrip(QScrollArea):
    def __init__(self):
        super().__init__()
        self.setWidgetResizable(True)
        self.setFixedHeight(140)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        inner = QWidget()
        self._layout = QHBoxLayout(inner)
        self._layout.setContentsMargins(2, 2, 2, 2)
        self._layout.addStretch()
        self.setWidget(inner)
        self.items: list[ImageItem] = []
        self.hide()

    def add(self, item: ImageItem):
        item.removed.connect(self._remove)
        self._layout.insertWidget(len(self.items), item)
        self.items.append(item)
        self.show()

    def _remove(self, item: ImageItem):
        self.items.remove(item)
        item.deleteLater()
        self.setVisible(bool(self.items))


class EntryDialog(QDialog):
    saved = Signal(int)

    def __init__(self, db: Database, entry_date: str, entry: Entry | None = None, parent=None,
                 follow_up_of: Entry | None = None, category_id: int | None = None):
        """entry：編輯既有紀錄；follow_up_of：替這筆工作追加一筆新進度（會串成同一件工作的歷程）；
        category_id：新紀錄直接放在這個分類（從左邊分類樹的右鍵選單新增）。"""
        super().__init__(parent)
        self.db = db
        self.entry = entry
        self.follow_up_of = follow_up_of
        self.preset_category = category_id
        self.entry_date = entry.date if entry else entry_date
        if entry:
            title = "編輯紀錄"
        elif follow_up_of:
            title = "追加進度"
        else:
            title = "快速記錄"
        self.setWindowTitle(f"{title}（{self.entry_date}）")
        self.setAcceptDrops(True)
        self.resize(600, 580)

        self.title_edit = QLineEdit()
        self.title_edit.setPlaceholderText("標題（可省略）")
        self.text = PasteTextEdit()
        self.title_edit.returnPressed.connect(self.text.setFocus)  # Enter 跳到內容
        self.text.setPlaceholderText("做了什麼？\nCtrl+V 可貼上截圖，也可以把圖片檔拖進來")
        self.text.images_received.connect(self.add_images)
        self.text.submit.connect(self.save)

        # 狀態 + 時間
        self.status_group = QButtonGroup(self)
        status_row = QHBoxLayout()
        for i, key in enumerate(STATUSES, start=1):
            btn = QPushButton(STATUS_LABELS[key])
            btn.setToolTip(f"Alt+{i}")
            btn.setCheckable(True)
            btn.setAutoDefault(False)
            btn.setStyleSheet(
                f"QPushButton:checked {{ background:{STATUS_COLORS[key]}; color:white; font-weight:bold; }}")
            btn.setProperty("status", key)
            self.status_group.addButton(btn)
            status_row.addWidget(btn)
            QShortcut(QKeySequence(f"Alt+{i}"), self, activated=btn.click)
        status_row.addStretch()
        status_row.addWidget(QLabel("優先"))
        self.priority_box = QComboBox()
        for p in PRIORITIES:
            self.priority_box.addItem({1: "1 最優先", 5: "5 最不急"}.get(p, str(p)), p)
        self.priority_box.setFixedWidth(100)
        self.priority_box.setToolTip("執行優先順序，主視窗同一組內優先的排前面")
        status_row.addWidget(self.priority_box)

        # 時段：日期預設是紀錄這一天，可以從下拉日曆選
        self.start_date_edit = date_field("起始日期", self.entry_date)
        self.start_edit = time_field("起始", TIME_TIP)
        self.end_date_edit = date_field("結束日期", self.entry_date)
        self.end_edit = time_field("結束", TIME_TIP)
        span_row = QHBoxLayout()
        span_row.addWidget(QLabel("時段"))
        span_row.addWidget(self.start_date_edit)
        span_row.addWidget(self.start_edit)
        span_row.addWidget(QLabel("–"))
        span_row.addWidget(self.end_date_edit)
        span_row.addWidget(self.end_edit)
        span_row.addStretch()

        # 分類 + tags
        self.category_picker = CategoryPicker(db)
        self.tag_edit = TagEdit(db.all_tags())
        self.tag_edit.setToolTip("tag 只是標籤，不影響分組與排序")
        tag_row = QHBoxLayout()
        tag_row.addWidget(self.category_picker, 3)
        tag_row.addWidget(self.tag_edit, 2)
        chips = QHBoxLayout()
        chips.setSpacing(4)
        for tag in db.recent_tags(8):
            chip = QToolButton()
            chip.setText(f"#{tag}")
            chip.setAutoRaise(True)
            chip.setToolTip("點一下加入／移除")
            chip.clicked.connect(lambda _=False, t=tag: self.tag_edit.toggle_tag(t))
            chips.addWidget(chip)
        chips.addStretch()

        self.strip = ImageStrip()

        # 連結：連到別的工作（整件工作，之後帶入、追加進度都還連著）；存檔時才寫入
        # {"uuid": 既有連結的 uuid 或 None（新加的）, "kind": "link"／"block", "other": Entry, "outgoing": bool}
        self.links: list[dict] = []
        self.removed_links: list[str] = []
        self.link_list = QListWidget()
        self.link_list.setMaximumHeight(72)
        self.link_list.setToolTip("→ 這件工作連到的、← 連到這件工作的；⛔ 等待：被它卡住，它完成或取消就解除；"
                                  "⛔ 卡住：它在等這件工作。兩邊都看得到，在任一邊移除就兩邊都沒了")
        add_link = QPushButton("加入連結…")
        add_link.setAutoDefault(False)
        add_link.clicked.connect(self.pick_link)
        add_block = QPushButton("被卡住…")
        add_block.setAutoDefault(False)
        add_block.setToolTip("標記這件工作要等另一件工作完成（或取消）才能繼續")
        add_block.clicked.connect(self.pick_blocker)
        self.remove_link_btn = QPushButton("移除")
        self.remove_link_btn.setAutoDefault(False)
        self.remove_link_btn.clicked.connect(self.remove_selected_link)
        link_buttons = QVBoxLayout()
        link_buttons.addWidget(add_link)
        link_buttons.addWidget(add_block)
        link_buttons.addWidget(self.remove_link_btn)
        link_buttons.addStretch()
        link_row = QHBoxLayout()
        link_row.addWidget(QLabel("🔗 連結"), 0, Qt.AlignTop)
        link_row.addWidget(self.link_list, 1)
        link_row.addLayout(link_buttons)

        attach = QPushButton("附加圖片…")
        attach.setAutoDefault(False)
        attach.clicked.connect(self._pick_files)
        save = QPushButton("儲存 (Ctrl+Enter)")
        save.setAutoDefault(False)
        save.clicked.connect(self.save)
        cancel = QPushButton("取消 (Esc)")
        cancel.setAutoDefault(False)
        cancel.clicked.connect(self.reject)
        bottom = QHBoxLayout()
        bottom.addWidget(attach)
        bottom.addStretch()
        bottom.addWidget(cancel)
        bottom.addWidget(save)

        layout = QVBoxLayout(self)
        history = self._history_label()
        if history:
            layout.addWidget(history)
        layout.addWidget(self.title_edit)
        self.text.setMinimumHeight(120)
        layout.addWidget(self.text, 1)
        layout.addLayout(status_row)
        layout.addLayout(span_row)
        layout.addLayout(tag_row)
        layout.addLayout(chips)
        layout.addLayout(link_row)
        layout.addWidget(self.strip)
        layout.addLayout(bottom)

        for seq in ("Ctrl+Return", "Ctrl+Enter"):
            QShortcut(QKeySequence(seq), self, activated=self.save)

        self._load(entry)
        source = entry or follow_up_of  # 追加進度是同一件工作，沿用它的連結
        for link in (db.links_for(source.id) if source else []):
            self.links.append({"uuid": link.uuid, "kind": link.kind, "other": link.other, "outgoing": link.outgoing})
        self._show_links()
        self.text.setFocus()

    # ---- 連結 ----

    def _show_links(self):
        self.link_list.clear()
        for link in self.links:
            other = link["other"]
            if link["kind"] == "link":
                arrow = "→" if link["outgoing"] else "←"
            elif link["outgoing"]:
                arrow = "⛔ 等待" if other.status in UNFINISHED else "✅ 已解除：等待"
            else:
                arrow = "⛔ 卡住"
            item = QListWidgetItem(f"{arrow} 【{other.summary}】　{STATUS_LABELS[other.status]}　{other.date}")
            item.setToolTip(other.category or "未分類")
            self.link_list.addItem(item)
        if not self.links:
            self.link_list.addItem("（還沒有連結）")
        self.remove_link_btn.setEnabled(bool(self.links))

    def pick_link(self, kind: str = "link") -> bool:
        from .link_picker import LinkPicker  # 避免循環匯入

        source = self.entry or self.follow_up_of
        exclude = [source.id] if source else []
        exclude += [link["other"].id for link in self.links if link["kind"] == kind]
        if kind == "block":
            picker = LinkPicker(self.db, exclude, self, title="被哪件工作卡住？", ok_text="被它卡住")
        else:
            picker = LinkPicker(self.db, exclude, self)
        if picker.exec() != QDialog.Accepted or picker.selected_id() is None:
            return False
        self.add_link(picker.selected_id(), kind)
        return True

    def pick_blocker(self) -> bool:
        return self.pick_link("block")

    def add_link(self, entry_id: int, kind: str = "link"):
        other = self.db.get_entry(entry_id)
        if other is not None:
            self.links.append({"uuid": None, "kind": kind, "other": other, "outgoing": True})
            self._show_links()

    def pending_blockers(self) -> list[Entry]:
        """畫面上（含還沒存檔的）卡住這件工作、還沒完成的工作。"""
        return [l["other"] for l in self.links if l["kind"] == "block" and l["outgoing"]
                and l["other"].status in UNFINISHED]

    def remove_selected_link(self):
        row = self.link_list.currentRow()
        if not self.links:
            return
        link = self.links.pop(row if 0 <= row < len(self.links) else 0)
        if link["uuid"]:
            self.removed_links.append(link["uuid"])
        self._show_links()

    def _save_links(self, entry_id: int):
        for link_uuid in self.removed_links:
            self.db.remove_link(link_uuid)
        for link in self.links:
            if link["uuid"] is None:
                try:
                    self.db.add_link(entry_id, link["other"].id, link["kind"])
                except ValueError:  # 同一件工作或已經連過：不重複建立
                    pass

    def _history_label(self) -> QLabel | None:
        """延續的工作在上方列出先前進度（最近 5 筆）。"""
        if self.entry:
            chain = self.db.history(self.entry.id)
        elif self.follow_up_of:
            chain = self.db.history(self.follow_up_of.id) + [self.follow_up_of]
        else:
            return None
        if not chain:
            return None
        lines = [f"{e.date[5:]} {span_text(e, False)}　[{STATUS_LABELS[e.status]}]　{e.summary}"
                 for e in chain[-5:]]
        label = QLabel("先前進度：\n" + "\n".join(lines))
        label.setWordWrap(True)
        label.setStyleSheet("background:#f3f4f6; color:#444; padding:6px; border-radius:4px;")
        return label

    def _set_priority(self, priority: int):
        self.priority_box.setCurrentIndex(max(self.priority_box.findData(priority), 0))

    def _set_category(self, category_id):
        self.category_picker.set_category(category_id)

    def _load(self, entry: Entry | None):
        if entry is None:
            # 新紀錄：追加進度時沿用該工作的設定，否則沿用上一筆的分類與 tag
            source = self.follow_up_of or self.db.last_entry()
            status = self.follow_up_of.status if self.follow_up_of else "doing"
            for btn in self.status_group.buttons():
                btn.setChecked(btn.property("status") == status)
            self._set_priority(self.follow_up_of.priority if self.follow_up_of else DEFAULT_PRIORITY)
            if self.preset_category is not None:  # 指定了分類：不沿用上一筆（其他分類）的 tag
                self._set_category(self.preset_category)
            elif source:
                self._set_category(source.category_id)
                self.tag_edit.set_tags(source.tags)
            if self.follow_up_of:  # 同一件工作沿用標題
                self.title_edit.setText(self.follow_up_of.title)
            return
        for btn in self.status_group.buttons():
            btn.setChecked(btn.property("status") == entry.status)
        self._set_category(entry.category_id)
        start_date, start, end_date, end = entry.span_key
        self.start_date_edit.setDate(QDate.fromString(start_date, "yyyy-MM-dd"))
        self.start_edit.setText(start)
        self.end_date_edit.setDate(QDate.fromString(end_date, "yyyy-MM-dd"))
        self.end_edit.setText(end)
        self.title_edit.setText(entry.title)
        self._set_priority(entry.priority)
        self.text.setPlainText(entry.text)
        self.text.moveCursor(self.text.textCursor().MoveOperation.End)
        self.tag_edit.set_tags(entry.tags)
        for img in entry.images:
            path = self.db.abs_path(img.path)
            self.strip.add(ImageItem(QPixmap(str(path)), image=img, include=img.include, open_path=path))

    # ---- 圖片 ----

    def add_images(self, images: list):
        for img in images:
            if isinstance(img, QImage):
                self.strip.add(ImageItem(QPixmap.fromImage(img), qimage=img))
            else:
                self.strip.add(ImageItem(QPixmap(str(img)), src_path=Path(img), open_path=Path(img)))

    def _pick_files(self):
        files, _ = QFileDialog.getOpenFileNames(
            self, "選擇圖片", "", "圖片 (" + " ".join(f"*{e}" for e in sorted(IMAGE_EXTS)) + ")")
        self.add_images([Path(f) for f in files])

    def dragEnterEvent(self, event):
        if extract_images(event.mimeData()):
            event.acceptProposedAction()

    def dropEvent(self, event):
        self.add_images(extract_images(event.mimeData()))
        event.acceptProposedAction()

    # ---- 儲存 ----

    def _span_date(self, edit: QDateEdit) -> str:
        """選的日期；還是紀錄那天時回傳 ""（等於沒改，起訖都空白時照樣自動補）。"""
        value = date_value(edit)
        return "" if value == self.entry_date else value

    def save(self):
        title = self.title_edit.text().strip()
        text = self.text.toPlainText().strip()
        if not text and not title:
            QMessageBox.warning(self, "還沒寫內容", "請輸入這筆紀錄的標題或內容。")
            self.text.setFocus()
            return
        today, now = now_parts()
        try:
            span = resolve_span(self.start_edit.text(), self.end_edit.text(), date=self.entry_date,
                                today=today, now=now, editing=self.entry is not None,
                                follow_up=self.follow_up_of is not None,
                                start_date_text=self._span_date(self.start_date_edit),
                                end_date_text=self._span_date(self.end_date_edit))
        except ValueError as e:
            QMessageBox.warning(self, "時段不正確", str(e))
            self.start_edit.setFocus()
            return
        status = self.status_group.checkedButton().property("status")
        before = self.entry.status if self.entry else None
        if status != before and not confirm_blocked(self, self.pending_blockers(), status):
            return
        images = []
        for item in self.strip.items:
            if item.image is not None:
                img = item.image
            elif item.src_path is not None:
                img = self.db.import_image_file(item.src_path, self.entry_date)
            else:
                rel = self.db.new_image_path(self.entry_date, ".png")
                item.qimage.save(str(self.db.abs_path(rel)), "PNG")
                img = Image(None, rel, "截圖")
            img.include = item.include
            images.append(img)

        entry = self.entry or Entry(None, self.entry_date, "", "", "",
                                    carried_from=self.follow_up_of.id if self.follow_up_of else None)
        entry.category_id = self.category_picker.category_id()
        if self.entry is None:
            entry.time = now  # 建立時間，只用來排序；起訖都空白時由 save_entry 依「前一則」自動補
        entry.start_date, entry.start, entry.end_date, entry.end = span
        entry.title = title
        entry.text = text
        entry.status = status
        entry.priority = self.priority_box.currentData()
        entry.tags = self.tag_edit.tags()
        entry.images = images
        entry_id = self.db.save_entry(entry)
        self._save_links(entry_id)
        notify_unblocked(self, self.db, entry_id, before)
        self.saved.emit(entry_id)
        self.accept()
