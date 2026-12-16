"""4.0.0：紀錄可以連結到另一件工作（整條延續鏈），兩邊都看得到；跟著備份同步（第 5 版）。"""
import json
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QDate, QUrl
from PySide6.QtWidgets import QApplication, QDialog

from reporttool.config import DEFAULT_INSTRUCTIONS, LINK_LINE, TIME_LINE, upgrade_instructions, load_settings
from reporttool.db import Database, Entry
from reporttool.report import generate_range_report, generate_report
from reporttool.sync import BundleError, merge, snapshot

DAY1, DAY2 = "2026-11-02", "2026-11-03"
TESTS = Path(__file__).parent


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def db(tmp_path):
    """登入 timeout（11-02 進行中，帶入 11-03）、改設定檔（11-02 完成）、寫文件（11-03 待辦）。"""
    db = Database(tmp_path / "data")

    def add(date, title, status, start, carried=None):
        return db.save_entry(Entry(None, date, start, title + "內容", status, title=title, start=start, end=start,
                                   carried_from=carried))

    db.ids = {"bug": add(DAY1, "登入 timeout", "doing", "09:00"),
              "config": add(DAY1, "改設定檔", "done", "10:00"),
              "doc": add(DAY2, "寫文件", "todo", "11:00")}
    (db.ids["bug2"],) = db.carry_over(DAY1, DAY2, "09:00")
    return db


def others(db, entry_id):
    return [(l.other.title, l.outgoing) for l in db.links_for(entry_id)]


def test_link_is_per_work_and_both_ways(db):
    ids = db.ids
    db.add_link(ids["bug"], ids["config"])
    # 連到的是整件工作：帶入後的那則也看得到；對方那邊也看得到（方向相反）
    assert others(db, ids["bug"]) == others(db, ids["bug2"]) == [("改設定檔", True)]
    assert others(db, ids["config"]) == [("登入 timeout", False)]
    (link,) = db.links_for(ids["config"])
    assert link.other.id == ids["bug2"]  # 對方顯示成那件工作最新的一則
    db.carry_over(DAY2, "2026-11-04", "09:00")  # 再帶入：還連著，不用複製
    (copied,) = [e.id for e in db.entries_for_date("2026-11-04") if e.title == "登入 timeout"]
    assert others(db, copied) == [("改設定檔", True)]
    assert db.links_for(ids["config"])[0].other.id == copied


def test_cannot_link_same_work_or_twice(db):
    ids = db.ids
    with pytest.raises(ValueError, match="同一件工作"):
        db.add_link(ids["bug"], ids["bug2"])
    db.add_link(ids["bug2"], ids["doc"])
    with pytest.raises(ValueError, match="已經連到"):
        db.add_link(ids["bug"], ids["doc"])
    with pytest.raises(ValueError, match="已經連到"):
        db.add_link(ids["doc"], ids["bug"])  # 反方向也算連過


def test_remove_link_removes_both_sides(db):
    ids = db.ids
    link_uuid = db.add_link(ids["bug"], ids["config"])
    db.remove_link(link_uuid)
    assert db.links_for(ids["bug"]) == [] and db.links_for(ids["config"]) == []
    db.add_link(ids["config"], ids["bug"])  # 移除後可以再連
    assert others(db, ids["bug"]) == [("改設定檔", False)]


def test_deleted_work_not_listed(db):
    ids = db.ids
    db.add_link(ids["doc"], ids["config"])
    db.delete_entry(ids["config"])
    assert db.links_for(ids["doc"]) == []
    db.add_link(ids["doc"], ids["bug"])
    db.delete_entry(ids["bug"])  # 只刪掉這件工作的其中一則：還連著，顯示剩下最新的那則
    assert [l.other.id for l in db.links_for(ids["doc"])] == [ids["bug2"]]


def test_sync_links_and_removal(db, tmp_path):
    ids = db.ids
    link_uuid = db.add_link(ids["bug"], ids["config"])
    data = snapshot(db)
    assert data["version"] == 6 and [l["uuid"] for l in data["links"]] == [link_uuid]
    other = Database(tmp_path / "other")
    stats = merge(other, json.loads(json.dumps(data)), lambda rel: None)
    assert stats["links"] == 1
    bug = next(e for e in other.entries_for_date(DAY2) if e.title == "登入 timeout")
    assert others(other, bug.id) == [("改設定檔", True)]
    assert merge(other, data, lambda rel: None)["links"] == 0  # 重複匯入沒影響

    other.remove_link(link_uuid)  # 對方移除後同步回來：這邊也移除（較新的勝出）
    assert merge(db, snapshot(other), lambda rel: None)["links"] == 1
    assert db.links_for(ids["bug"]) == []


def test_bundle_validation_and_v4(tmp_path):
    db = Database(tmp_path / "a")
    data = snapshot(db)
    data["links"] = [{"uuid": "x", "from": "a", "to": "b", "kind": "blocks?", "created_at": data["exported_at"],
                      "updated_at": data["exported_at"], "deleted_at": None}]
    with pytest.raises(BundleError, match="種類"):
        merge(db, data, lambda rel: None)
    # 還在用 3.1~3.3 的電腦匯出的第 4 版照樣可以匯入（沒有連結）
    v4 = json.loads((TESTS / "legacy" / "bundle_v4.json").read_text(encoding="utf-8"))
    assert v4["version"] == 4 and "links" not in v4
    assert merge(Database(tmp_path / "b"), v4, lambda rel: None)["added"] > 0


def test_migration_creates_links_table(tmp_path):
    db = Database(tmp_path)
    db.conn.execute("DROP TABLE links")
    db.conn.execute("PRAGMA user_version = 10")
    db.conn.commit()
    db.close()
    db = Database(tmp_path)
    assert db.conn.execute("PRAGMA user_version").fetchone()[0] == 11
    assert db.conn.execute("SELECT COUNT(*) FROM links").fetchone()[0] == 0


def test_report_lists_links(db, tmp_path):
    ids = db.ids
    db.add_link(ids["bug2"], ids["config"])
    md = (generate_report(db, DAY2, tmp_path / "out", "x") / "report.md").read_text(encoding="utf-8")
    assert "【登入 timeout】登入 timeout內容（延續自 11-02）\n  ⇄ 與 11-02 相比：沒有變更\n  🔗 關聯：【改設定檔】（完成）" in md
    assert "寫文件內容\n" in md and md.count("🔗") == 1
    md = (generate_range_report(db, DAY1, DAY2, tmp_path / "out", "x") / "report.md").read_text(encoding="utf-8")
    assert "（範圍內 2 筆）\n  🔗 關聯：【改設定檔】（完成）" in md  # 好幾筆的工作寫在工作那一行底下
    assert "【改設定檔】改設定檔內容\n  🔗 關聯：【登入 timeout】（進行中）" in md


def test_instructions_mention_links():
    assert LINK_LINE in DEFAULT_INSTRUCTIONS.splitlines()
    old = DEFAULT_INSTRUCTIONS.replace(LINK_LINE + "\n", "")
    upgraded = upgrade_instructions(old).splitlines()
    assert upgraded.index(LINK_LINE) == upgraded.index(TIME_LINE) + 1


# ---- 畫面 ----

def test_entry_dialog_adds_and_removes_links(qapp, db, monkeypatch):
    from reporttool.ui import entry_dialog
    from reporttool.ui.entry_dialog import EntryDialog
    from reporttool.ui.link_picker import LinkPicker

    ids = db.ids
    monkeypatch.setattr(entry_dialog, "now_parts", lambda: (DAY2, "12:00"))
    dlg = EntryDialog(db, DAY2, db.get_entry(ids["doc"]))
    assert dlg.link_list.item(0).text() == "（還沒有連結）" and not dlg.remove_link_btn.isEnabled()
    seen = []

    def fake_exec(self):
        titles = [self.results.topLevelItem(i).text(3) for i in range(self.results.topLevelItemCount())]
        seen.append(titles)
        self.box.setText("設定")
        self.run()
        return QDialog.Accepted

    monkeypatch.setattr(LinkPicker, "exec", fake_exec)
    monkeypatch.setattr("reporttool.ui.link_picker.date", type("D", (), {
        "today": staticmethod(lambda: QDate(2026, 11, 3).toPython()),
        "fromisoformat": staticmethod(lambda s: QDate.fromString(s, "yyyy-MM-dd").toPython())}))
    assert dlg.pick_link()
    # 最近的工作每件只列一次、不列自己；搜尋後選到「改設定檔」
    assert sorted(seen[0]) == ["改設定檔", "登入 timeout"]
    assert dlg.link_list.item(0).text().startswith("→ 【改設定檔】")
    assert db.links_for(ids["doc"]) == []  # 存檔才寫入
    dlg.save()
    assert others(db, ids["doc"]) == [("改設定檔", True)]

    # 追加進度：同一件工作，沿用連結、不會重複建立
    follow = EntryDialog(db, DAY2, follow_up_of=db.get_entry(ids["doc"]))
    assert follow.link_list.item(0).text().startswith("→ 【改設定檔】")
    follow.text.setPlainText("繼續寫")
    follow.save()
    assert len(db.links_for(ids["doc"])) == 1

    edit = EntryDialog(db, DAY1, db.get_entry(ids["config"]))  # 從對方那邊移除
    assert edit.link_list.item(0).text().startswith("← 【寫文件】")
    edit.link_list.setCurrentRow(0)
    edit.remove_selected_link()
    assert db.links_for(ids["config"])  # 存檔才生效
    edit.save()
    assert db.links_for(ids["config"]) == [] and db.links_for(ids["doc"]) == []


def test_picker_excludes_linked_and_dedupes(qapp, db):
    from reporttool.ui.link_picker import LinkPicker, latest_per_work

    ids = db.ids
    works = latest_per_work(db, db.entries_between(DAY1, DAY2))
    assert [e.id for e in works].count(ids["bug2"]) == 1 and ids["bug"] not in [e.id for e in works]
    picker = LinkPicker(db, [ids["doc"], ids["bug"]], today=DAY2)
    titles = [picker.results.topLevelItem(i).text(3) for i in range(picker.results.topLevelItemCount())]
    assert titles == ["改設定檔"] and picker.selected_id() == ids["config"]
    picker.box.setText("沒有這個字")
    picker.run()
    assert picker.selected_id() is None and "找到 0 件工作" in picker.hint.text()


def test_preview_shows_links_and_jumps(qapp, db, tmp_path):
    from reporttool.ui.main_window import MainWindow

    ids = db.ids
    db.add_link(ids["doc"], ids["config"])
    win = MainWindow(db, load_settings(tmp_path / "config"))
    win.preview.show_entry(ids["doc"])
    text = win.preview.view.toPlainText()
    assert "🔗 連結（共 1 個連結）" in text and "→ 連到 【改設定檔】 ✅ 完成 11-02 未分類" in text
    win.preview.show_entry(ids["config"])
    assert "← 被連結 【寫文件】" in win.preview.view.toPlainText()
    win.preview._anchor_clicked(QUrl(f"entry:{ids['doc']}"))  # 點連結：跳到那筆紀錄
    assert win.current_date == DAY2 and win._selected_id() == ids["doc"]
    win.preview.show_entry(ids["bug"])
    assert "🔗" not in win.preview.view.toPlainText()
