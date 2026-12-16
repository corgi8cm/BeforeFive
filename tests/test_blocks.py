"""5.0.0：工作可以標記被另一件工作卡住（block），要等它完成或取消才能繼續；備份第 6 版。"""
import json
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QDate
from PySide6.QtWidgets import QApplication, QMessageBox

from reporttool.config import LINK_LINE, RANGE_LINE, upgrade_instructions, load_settings
from reporttool.db import Database, Entry
from reporttool.report import generate_report
from reporttool.sync import BundleError, merge, snapshot

DAY1, DAY2 = "2026-12-15", "2026-12-16"


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def db(tmp_path):
    """部署（待辦）被「調整設定」（進行中）和「申請權限」（等待中）卡住；寫文件和這些都沒關係。"""
    db = Database(tmp_path / "data")

    def add(title, status, start, date=DAY2):
        return db.save_entry(Entry(None, date, start, title + "內容", status, title=title, start=start, end=start))

    db.ids = {"deploy": add("部署", "todo", "09:00"), "config": add("調整設定", "doing", "10:00"),
              "perm": add("申請權限", "waiting", "11:00"), "doc": add("寫文件", "doing", "12:00")}
    db.add_link(db.ids["deploy"], db.ids["config"], "block")
    db.add_link(db.ids["deploy"], db.ids["perm"], "block")
    return db


def titles(entries):
    return sorted(e.title for e in entries)


def test_blockers_and_resolution(db):
    ids = db.ids
    assert titles(db.blockers(ids["deploy"])) == ["申請權限", "調整設定"]
    assert db.blockers(ids["config"]) == []  # 方向：調整設定沒有被卡住，它卡住了部署
    (held,) = [l for l in db.links_for(ids["config"]) if l.kind == "block"]
    assert not held.outgoing and not held.waiting and held.other.title == "部署"

    db.set_status(ids["config"], "done")  # 完成：這個 block 自動解除，但還在等申請權限
    assert titles(db.blockers(ids["deploy"])) == ["申請權限"]
    assert db.unblocked_by(ids["config"]) == []
    resolved = [l for l in db.links_for(ids["deploy"]) if l.resolved]
    assert [l.other.title for l in resolved] == ["調整設定"]  # 連結還留著，標成已解除

    db.set_status(ids["perm"], "cancelled")  # 取消也算解除
    assert db.blockers(ids["deploy"]) == []
    assert titles(db.unblocked_by(ids["perm"])) == ["部署"]
    db.set_status(ids["perm"], "doing")  # 又打開了：又卡住
    assert titles(db.blockers(ids["deploy"])) == ["申請權限"]
    assert db.unblocked_by(ids["perm"]) == []


def test_block_follows_the_work(db):
    ids = db.ids
    new_ids = db.carry_over(DAY2, "2026-12-17", "09:00")  # 帶入：被卡住的、卡住別人的都還在
    deploy = next(i for i in new_ids if db.get_entry(i).title == "部署")
    assert titles(db.blockers(deploy)) == ["申請權限", "調整設定"]
    blocked, roots = db.blocked_map()
    assert titles(blocked[roots[deploy]]) == ["申請權限", "調整設定"]
    assert all(b.date == "2026-12-17" for b in blocked[roots[deploy]])  # 對方是最新那則


def test_block_rules(db):
    ids = db.ids
    with pytest.raises(ValueError, match="已經標記被"):
        db.add_link(ids["deploy"], ids["config"], "block")
    with pytest.raises(ValueError, match="互相卡住"):
        db.add_link(ids["config"], ids["deploy"], "block")
    with pytest.raises(ValueError, match="同一件工作"):
        db.add_link(ids["doc"], ids["doc"], "block")
    db.add_link(ids["deploy"], ids["config"])  # 關聯和 block 是不同種類，可以並存
    kinds = sorted(l.kind for l in db.links_for(ids["deploy"]) if l.other.title == "調整設定")
    assert kinds == ["block", "link"]


def test_sync_blocks_v6(db, tmp_path):
    data = snapshot(db)
    assert data["version"] == 6 and sorted(l["kind"] for l in data["links"]) == ["block", "block"]
    other = Database(tmp_path / "other")
    merge(other, json.loads(json.dumps(data)), lambda rel: None)
    deploy = next(e for e in other.entries_for_date(DAY2) if e.title == "部署")
    assert titles(other.blockers(deploy.id)) == ["申請權限", "調整設定"]
    data["version"] = 5  # 第 5 版（4.0）還沒有 block：這種資料包不合法
    with pytest.raises(BundleError, match="種類"):
        merge(Database(tmp_path / "third"), data, lambda rel: None)


def test_report_lines(db, tmp_path):
    md = (generate_report(db, DAY2, tmp_path / "out", "x") / "report.md").read_text(encoding="utf-8")
    assert "【部署】部署內容\n  ⛔ 等待：【調整設定】（進行中）、【申請權限】（等待中）" in md or \
        "【部署】部署內容\n  ⛔ 等待：【申請權限】（等待中）、【調整設定】（進行中）" in md
    assert "【調整設定】調整設定內容\n  ⛔ 卡住：【部署】（待辦）" in md
    db.set_status(db.ids["config"], "done")  # 解除的不寫；它完成了也不再算卡住別人
    md = (generate_report(db, DAY2, tmp_path / "out", "x") / "report.md").read_text(encoding="utf-8")
    assert "⛔ 等待：【申請權限】（等待中）\n" in md and "【調整設定】調整設定內容\n" in md
    assert "⛔ 卡住：【部署】" not in md.split("【調整設定】")[1].split("\n- ")[0]


def test_instructions_upgrade_from_4_0():
    old_line = "- 標有 🔗 關聯 的是和這件工作相關的其他工作，需要時可以在描述中帶出兩者的關係"
    assert "⛔ 等待" in LINK_LINE
    assert upgrade_instructions(f"a\n{old_line}\n{RANGE_LINE}\n").splitlines() == ["a", LINK_LINE, RANGE_LINE]


# ---- 畫面 ----

def test_dialog_marks_blocker_and_warns(qapp, db, monkeypatch):
    from reporttool.ui import entry_dialog
    from reporttool.ui.entry_dialog import EntryDialog
    from reporttool.ui.link_picker import LinkPicker

    ids = db.ids
    monkeypatch.setattr(entry_dialog, "now_parts", lambda: (DAY2, "13:00"))
    asked, told = [], []
    answer = [QMessageBox.No]
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: asked.append(a[2]) or answer[0])
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: told.append(a[2]))

    dlg = EntryDialog(db, DAY2, db.get_entry(ids["doc"]))

    def pick(self):
        self.box.setText("部署")
        self.run()
        return LinkPicker.Accepted

    monkeypatch.setattr(LinkPicker, "exec", pick)
    assert dlg.pick_blocker()
    assert dlg.link_list.item(0).text().startswith("⛔ 等待 【部署】")
    dlg.save()  # 狀態沒變（本來就進行中）：不提醒
    assert asked == [] and titles(db.blockers(ids["doc"])) == ["部署"]

    edit = EntryDialog(db, DAY2, db.get_entry(ids["deploy"]))
    texts = [edit.link_list.item(i).text() for i in range(edit.link_list.count())]
    assert sum(t.startswith("⛔ 等待") for t in texts) == 2 and any(t.startswith("⛔ 卡住 【寫文件】") for t in texts)
    for btn in edit.status_group.buttons():
        btn.setChecked(btn.property("status") == "doing")
    edit.save()  # 改成進行中：提醒，選「否」就不存
    assert "【調整設定】" in asked[0] and "仍然要改成「進行中」嗎" in asked[0]
    assert db.get_entry(ids["deploy"]).status == "todo" and edit.result() == 0
    answer[0] = QMessageBox.Yes
    edit.save()
    assert db.get_entry(ids["deploy"]).status == "doing"

    # 卡住別人的那件完成：列出因此可以繼續的工作（還被別的卡住的不列）
    for blocker in ("config", "perm"):
        d = EntryDialog(db, DAY2, db.get_entry(ids[blocker]))
        for btn in d.status_group.buttons():
            btn.setChecked(btn.property("status") == "done")
        d.save()
    assert len(told) == 1 and "【申請權限】完成了" in told[0] and "【部署】" in told[0]


def test_main_window_marks_and_right_click(qapp, db, tmp_path, monkeypatch):
    from reporttool.ui.main_window import CONTENT_COL, MainWindow

    ids = db.ids
    asked, told = [], []
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: asked.append(a[2]) or QMessageBox.No)
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: told.append(a[2]))
    win = MainWindow(db, load_settings(tmp_path / "config"))
    win.date_edit.setDate(QDate.fromString(DAY2, "yyyy-MM-dd"))
    items = {i.text(CONTENT_COL): i for i in win.entry_items()}
    assert "⛔ 部署" in items and "調整設定" in items
    assert items["⛔ 部署"].toolTip(CONTENT_COL).startswith("⛔ 等待：")

    win.set_status(ids["deploy"], "done")  # 還被卡住：提醒，選否就不改
    assert asked and db.get_entry(ids["deploy"]).status == "todo"
    win.set_status(ids["deploy"], "waiting")  # 等待中不用提醒
    assert len(asked) == 1 and db.get_entry(ids["deploy"]).status == "waiting"

    win.set_status(ids["config"], "done")
    win.set_status(ids["perm"], "cancelled")
    assert len(told) == 1 and "【部署】" in told[0]
    items = {i.text(CONTENT_COL): i for i in win.entry_items()}
    assert "部署" in items and "⛔ 部署" not in items  # 解除了：不再標 ⛔

    win.preview.show_entry(ids["deploy"])
    text = win.preview.view.toPlainText()
    assert "🔗 連結（共 2 個連結）" in text and "✅ 已解除：等待過 【調整設定】" in text


def test_preview_waiting_header(qapp, db, tmp_path):
    from reporttool.ui.history_view import links_html

    html = links_html(db, db.ids["deploy"])
    assert "⛔ 還在等 2 件工作" in html and "#fdeaea" in html
    assert "⛔ 卡住" in links_html(db, db.ids["config"])
