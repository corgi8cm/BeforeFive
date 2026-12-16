"""5.1.0：關係圖：以一件工作為中心，畫出它和直接、間接連到的工作；卡住別人的在左邊。"""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QDate, QPoint, QPointF, QUrl
from PySide6.QtWidgets import QApplication

from reporttool.config import load_settings
from reporttool.db import Database, Entry
from reporttool.graph import build_graph

DAY = "2026-12-16"


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def db(tmp_path):
    """測試 → 設定 → 部署 → 通知（左邊的卡住右邊的）；權限（已完成）也卡住部署；文件和部署、審查互相關聯；
    另外一件「無關」沒有任何連結。"""
    db = Database(tmp_path / "data")

    def add(title, status, start):
        return db.save_entry(Entry(None, DAY, start, title + "內容", status, title=title, start=start, end=start))

    ids = {k: add(t, s, f"{9 + i:02d}:00") for i, (k, t, s) in enumerate([
        ("deploy", "部署", "todo"), ("config", "設定", "doing"), ("perm", "權限", "done"), ("doc", "文件", "doing"),
        ("test", "測試", "todo"), ("notify", "通知", "todo"), ("review", "審查", "review"), ("alone", "無關", "todo")])}
    db.add_link(ids["deploy"], ids["config"], "block")
    db.add_link(ids["deploy"], ids["perm"], "block")
    db.add_link(ids["config"], ids["test"], "block")
    db.add_link(ids["notify"], ids["deploy"], "block")
    db.add_link(ids["deploy"], ids["doc"])
    db.add_link(ids["review"], ids["doc"])
    db.ids = ids
    return db


def layout(graph):
    return {n.entry.title: n.layer for n in graph.nodes.values()}


def test_layers_left_to_right(db):
    graph = build_graph(db, db.ids["deploy"])
    layers = layout(graph)
    assert set(layers) == {"部署", "設定", "權限", "文件", "測試", "通知", "審查"}  # 無關的不畫
    assert layers["測試"] < layers["設定"] < layers["部署"] < layers["通知"]
    assert layers["權限"] == layers["部署"] - 1  # 只卡住別人的，靠到它卡住的前一欄
    assert layers["文件"] == layers["部署"] and layers["審查"] == layers["文件"]  # 關聯跟著離中心近的
    assert min(layers.values()) == 0
    assert graph.nodes[graph.center].entry.title == "部署"
    blocks = {(graph.nodes[e.src].entry.title, graph.nodes[e.dst].entry.title): e.active(graph.nodes)
              for e in graph.edges if e.kind == "block"}
    assert blocks == {("設定", "部署"): True, ("權限", "部署"): False, ("測試", "設定"): True, ("部署", "通知"): True}
    assert graph.waiting_count() == 3
    # 同一欄沒有重複的位置
    for column in graph.layers:
        assert [n.row for n in column] == list(range(len(column)))


def test_same_graph_from_any_work_and_after_carry_over(db):
    from_far = build_graph(db, db.ids["review"])  # 從最邊邊的工作開始也找得到整串
    assert set(layout(from_far)) == set(layout(build_graph(db, db.ids["deploy"])))
    new_ids = db.carry_over(DAY, "2026-12-17", "09:00")
    deploy = next(i for i in new_ids if db.get_entry(i).title == "部署")
    graph = build_graph(db, deploy)
    assert graph.nodes[graph.center].entry.id == deploy  # 顯示最新那則
    assert len(graph.nodes) == 7


def test_links_only_and_alone(db):
    graph = build_graph(db, db.ids["alone"])
    assert list(layout(graph)) == ["無關"] and graph.edges == []
    a = db.save_entry(Entry(None, DAY, "18:00", "甲", "todo", title="甲"))
    b = db.save_entry(Entry(None, DAY, "19:00", "乙", "todo", title="乙"))
    db.add_link(a, db.ids["alone"])
    db.add_link(b, a)
    assert layout(build_graph(db, db.ids["alone"])) == {"無關": 0, "甲": 1, "乙": 2}  # 沒有 block：依距離往右
    assert build_graph(db, 99999) is None


def test_deleted_work_not_drawn(db):
    db.delete_entry(db.ids["notify"])
    assert "通知" not in layout(build_graph(db, db.ids["deploy"]))


# ---- 畫面 ----

def test_dialog_select_recenter_jump_and_png(qapp, db, tmp_path):
    from reporttool.ui.graph_dialog import GraphDialog

    dlg = GraphDialog(db, db.ids["deploy"], tmp_path / "out")
    dlg.show()
    qapp.processEvents()
    assert "【部署】的關係圖：7 件工作" in dlg.title.text() and "還有 3 個卡住" in dlg.empty.text()
    assert not dlg.jump_btn.isEnabled() and not dlg.center_btn.isEnabled()
    view = dlg.view
    test_node = next(n for n in view.graph.nodes.values() if n.entry.title == "測試")
    center = view.node_rect(test_node).center()
    assert view.hit(QPoint(int(center.x()), int(center.y()))) is test_node
    assert view.hit(QPoint(1, 1)) is None
    assert "⛔ 卡住：【設定】" in view.tooltip(test_node)
    deploy_node = view.graph.nodes[view.graph.center]
    assert "⛔ 等待：【設定】" in view.tooltip(deploy_node) and "權限" not in view.tooltip(deploy_node).split("等待")[1]

    jumped = []
    dlg.entry_activated.connect(jumped.append)
    view.select(test_node.root)
    assert dlg.jump_btn.isEnabled() and dlg.center_btn.isEnabled()
    dlg.jump_btn.click()
    assert jumped == [db.ids["test"]]
    dlg.center_btn.click()
    assert "【測試】的關係圖" in dlg.title.text() and dlg.view.graph.nodes[dlg.view.graph.center].entry.title == "測試"

    path = dlg.save_png(dlg.default_png_path())
    assert path.exists() and path.name == f"relations_{DAY}_{db.ids['test']}.png"

    dlg.show_work(db.ids["alone"])
    assert "還沒有連結" in dlg.empty.text()
    dlg.close()


def test_main_window_entry_points(qapp, db, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from reporttool.ui.main_window import MainWindow

    told = []
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: told.append(a[2]))
    win = MainWindow(db, load_settings(tmp_path / "config"))
    win.date_edit.setDate(QDate.fromString(DAY, "yyyy-MM-dd"))
    win.tree.clearSelection()
    win.tree.setCurrentItem(None)
    assert win.open_graph() is None and told  # 沒選紀錄：提示先選一筆

    win.select_entries([db.ids["config"]])
    dlg = win.open_graph()  # 工具列按鈕：以選取的為中心
    assert dlg.view.graph.nodes[dlg.view.graph.center].entry.title == "設定"
    dlg.entry_activated.emit(db.ids["notify"])  # 雙擊方塊：主視窗跳到那件工作
    assert win._selected_id() == db.ids["notify"]
    dlg.close()

    opened = []
    win.preview.open_graph.connect(opened.append)
    win.preview.show_entry(db.ids["deploy"])
    assert "🕸 看關係圖" in win.preview.view.toPlainText()
    win.preview._anchor_clicked(QUrl(f"graph:{db.ids['deploy']}"))
    assert opened == [db.ids["deploy"]]
