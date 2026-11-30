"""3.3.0：分類可以隱藏（子分類跟著），也可以選擇顯示歷史訊息（過去沒帶入到這天的工作）。"""
import json
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import QApplication

from reporttool.config import load_settings
from reporttool.db import Database, Entry
from reporttool.ui.main_window import (
    ALL, CONTENT_COL, HISTORY_ROLE, SIDE_COUNT, SIDE_HOURS, SIDEBAR_KEY, MainWindow, hidden_categories,
    history_categories,
)

DAY = "2026-11-20"


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def db(tmp_path):
    """開發 › 專案A › 登入頁、開發 › 專案B。11-18 有幾件工作，11-20 帶入未完成的。"""
    db = Database(tmp_path / "data")
    dev = db.categories()[0][0]
    a = db.add_category("專案A", dev)
    login = db.add_category("登入頁", a)
    b = db.add_category("專案B", dev)

    def add(date, title, status, cat, start, end, carried=None):
        return db.save_entry(Entry(None, date, end, title + "內容", status, title=title, category_id=cat,
                                   start=start, end=end, carried_from=carried))

    first = add("2026-11-17", "修 bug", "doing", a, "09:00", "10:00")
    add("2026-11-18", "修 bug", "done", a, "10:00", "11:00", carried=first)  # 11-18 完成：這件最後一筆
    add("2026-11-18", "取消的事", "cancelled", login, "11:00", "11:30")
    add("2026-11-18", "忘了帶入", "doing", login, "13:00", "14:00")
    keep = add("2026-11-18", "持續中", "doing", b, "14:00", "15:00")
    add(DAY, "持續中", "doing", b, "09:00", "10:00", carried=keep)  # 已帶入到這天：不算歷史
    add(DAY, "今天的事", "done", login, "10:00", "11:00")
    add("2026-11-25", "之後才做", "done", a, "09:00", "10:00")  # 在這天之後：不算
    db.ids = {"dev": dev, "a": a, "login": login, "b": b}
    return db


@pytest.fixture
def win(qapp, db, tmp_path):
    w = MainWindow(db, load_settings(tmp_path / "config"))
    w.date_edit.setDate(QDate.fromString(DAY, "yyyy-MM-dd"))
    return w


def sidebar_keys(win):
    keys, stack = [], [win.sidebar.topLevelItem(i) for i in range(win.sidebar.topLevelItemCount())]
    while stack:
        item = stack.pop(0)
        keys.append(item.data(0, SIDEBAR_KEY))
        stack += [item.child(i) for i in range(item.childCount())]
    return keys


def sidebar_item(win, key):
    return next(i for i in win.sidebar.findItems("", Qt.MatchContains | Qt.MatchRecursive, 0)
                if i.data(0, SIDEBAR_KEY) == key)


def listed(win, history=False):
    return [i.text(CONTENT_COL).removeprefix("↪ ") for i in win.entry_items()
            if bool(i.data(0, HISTORY_ROLE)) == history]


def test_ended_before_lists_last_entry_of_each_chain(db):
    titles = [(e.date, e.title) for e in db.ended_before(DAY)]
    # 新的在上面；修 bug 只列 11-18 完成那筆；持續中已帶入到 11-20、之後才做在 11-25，都不算
    assert sorted(titles) == [("2026-11-18", "修 bug"), ("2026-11-18", "取消的事"), ("2026-11-18", "忘了帶入")]
    assert db.ended_before("2026-11-17") == []


def test_settings_inherit_from_parent(db):
    nodes = db.category_tree()
    uuid = {n.id: n.uuid for n in nodes}
    ids = db.ids
    assert hidden_categories(nodes, [uuid[ids["a"]]]) == {ids["a"], ids["login"]}  # 子分類跟著隱藏
    assert history_categories(nodes, {}) == set()  # 預設不顯示
    on = history_categories(nodes, {uuid[ids["dev"]]: True, uuid[ids["login"]]: False})
    assert on == {ids["dev"], ids["a"], ids["b"]}  # 沒有自己設定的跟著上層；登入頁自己關掉


def test_hide_category_hides_children_and_entries(win, db, tmp_path):
    ids = db.ids
    assert "今天的事" in listed(win) and sidebar_item(win, ALL).text(SIDE_COUNT) == "2"
    win.set_category_hidden(ids["a"], True)
    assert ids["a"] not in sidebar_keys(win) and ids["login"] not in sidebar_keys(win)
    assert ids["b"] in sidebar_keys(win)
    assert listed(win) == ["持續中"]  # 登入頁（專案A 底下）的紀錄也藏起來
    assert sidebar_item(win, ALL).text(SIDE_COUNT) == "1" and sidebar_item(win, ALL).text(SIDE_HOURS) == "1h"
    assert win.statusBar().currentMessage().startswith(f"{DAY}：共 1 筆")
    # 只存在這台電腦的設定檔
    raw = json.loads((tmp_path / "config" / "settings.json").read_text(encoding="utf-8"))
    assert raw["hidden_categories"] == [db.category_tree()[1].uuid]

    win.hidden_box.setChecked(True)  # 顯示隱藏的分類：灰字出現，紀錄也回來
    assert ids["login"] in sidebar_keys(win) and "已隱藏" in sidebar_item(win, ids["login"]).toolTip(0)
    assert sorted(listed(win)) == ["今天的事", "持續中"]
    win.set_category_hidden(ids["a"], False)
    win.hidden_box.setChecked(False)
    assert ids["login"] in sidebar_keys(win)

    again = MainWindow(db, load_settings(tmp_path / "config"))  # 重開還記得
    assert again.settings.hidden_categories == [] and not again.hidden_box.isChecked()


def test_go_to_entry_in_hidden_category_shows_hidden(win, db):
    win.set_category_hidden(db.ids["login"], True)
    (e,) = [x for x in db.entries_for_date(DAY) if x.title == "今天的事"]
    win.go_to_entry(e.id)
    assert win.hidden_box.isChecked() and win._selected_id() == e.id


def test_history_group_under_category(win, db, tmp_path):
    ids = db.ids
    assert listed(win, history=True) == []  # 預設不顯示
    win.set_category_history(ids["a"], True)  # 專案A 和沒有自己設定的登入頁都顯示
    assert sorted(listed(win, history=True)) == ["修 bug", "取消的事", "忘了帶入"]
    assert sorted(listed(win)) == ["今天的事", "持續中"]  # 當天的紀錄不受影響
    # 不算進筆數、時數與狀態列
    assert sidebar_item(win, ids["a"]).text(SIDE_COUNT) == "1"
    assert sidebar_item(win, ALL).text(SIDE_HOURS) == "2h"
    assert win.statusBar().currentMessage().startswith(f"{DAY}：共 2 筆")

    hist = next(i for i in win.entry_items() if i.data(0, HISTORY_ROLE) and "修 bug" in i.text(CONTENT_COL))
    group = hist.parent()
    assert group.text(0) == "歷史（1）" and group.parent().text(0).startswith("專案A（")
    assert hist.text(0).startswith("11-18｜")

    win.set_category_history(ids["login"], False)  # 子分類自己關掉
    assert listed(win, history=True) == ["修 bug"]
    assert json.loads((tmp_path / "config" / "settings.json").read_text(encoding="utf-8"))["category_history"]
    win.set_category_history(ids["login"], True)  # 和上層一樣：不另外記，之後跟著上層
    nodes = {n.id: n.uuid for n in db.category_tree()}
    assert nodes[ids["login"]] not in win.settings.category_history

    win.select_category(ids["login"])  # 選子分類時，歷史放在最上層
    assert sorted(listed(win, history=True)) == ["取消的事", "忘了帶入"]
    win.group_box.setChecked(False)  # 不分組：放在清單最後
    items = win.entry_items()
    assert [bool(i.data(0, HISTORY_ROLE)) for i in items] == [False, True, True]


def test_category_with_only_history_still_listed(win, db):
    win.date_edit.setDate(QDate(2026, 11, 19))  # 這天沒有任何紀錄
    assert win.entry_items() == []
    win.set_category_history(db.ids["dev"], True)
    # 持續中最後一筆在 11-20（這天之後），不算
    assert sorted(listed(win, history=True)) == ["修 bug", "取消的事", "忘了帶入"]
    assert win.statusBar().currentMessage().startswith("2026-11-19：共 0 筆")


def test_double_click_history_jumps_to_that_day(win, db, monkeypatch):
    win.set_category_history(db.ids["a"], True)
    hist = next(i for i in win.entry_items() if i.data(0, HISTORY_ROLE) and "修 bug" in i.text(CONTENT_COL))
    entry_id = win._entry_id(hist)
    monkeypatch.setattr(win, "edit_selected", lambda: pytest.fail("歷史訊息雙擊不是編輯"))
    win._entry_double_clicked(hist)
    assert win.current_date == "2026-11-18" and win._selected_id() == entry_id
    assert not win.tree.currentItem().data(0, HISTORY_ROLE)


def test_preview_shows_chain_for_history_item(win, db):
    win.set_category_history(db.ids["a"], True)
    hist = next(i for i in win.entry_items() if i.data(0, HISTORY_ROLE) and "修 bug" in i.text(CONTENT_COL))
    win.tree.setCurrentItem(hist)
    assert "這件工作的歷程（2 則" in win.preview.header.text()
