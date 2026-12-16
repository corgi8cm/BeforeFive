"""關係圖的資料：以一件工作為中心，找出所有直接、間接連到的工作，排成由左到右的圖。

- 一件工作一個節點，顯示它最新的一則。
- 被卡住（block）：卡住別人的在左邊，被卡住的在右邊（箭頭由左指到右），像流程圖一樣看出先做哪個。
- 關聯（link）：沒有方向，沒被 block 排到位置的工作放在它關聯的工作旁邊（同一欄）。
畫法見 reporttool/ui/graph_dialog.py。
"""
from dataclasses import dataclass, field

from .db import UNFINISHED, Database, Entry


@dataclass
class Node:
    root: int  # 這件工作的 root id
    entry: Entry  # 最新的一則
    layer: int = 0  # 第幾欄（0 在最左邊）
    row: int = 0  # 欄裡的第幾個


@dataclass
class Edge:
    src: int  # root id。block：卡住別人的那件（左）；link：建立連結的那一邊
    dst: int  # root id。block：被卡住的那件（右）
    kind: str  # "link"／"block"

    def active(self, nodes: dict[int, Node]) -> bool:
        """block 還卡著：卡住別人的那件還沒完成或取消。"""
        return self.kind == "block" and nodes[self.src].entry.status in UNFINISHED


@dataclass
class Graph:
    center: int  # 中心那件工作的 root id
    nodes: dict[int, Node] = field(default_factory=dict)
    edges: list[Edge] = field(default_factory=list)

    @property
    def layers(self) -> list[list[Node]]:
        count = max((n.layer for n in self.nodes.values()), default=-1) + 1
        result = [[] for _ in range(count)]
        for node in sorted(self.nodes.values(), key=lambda n: (n.layer, n.row)):
            result[node.layer].append(node)
        return result

    def waiting_count(self) -> int:
        return sum(e.active(self.nodes) for e in self.edges)


def build_graph(db: Database, entry_id: int) -> Graph | None:
    """以 entry_id 那件工作為中心的關係圖；紀錄不存在時 None。沒有連結時只有它自己一個節點。"""
    chain = db.chain(entry_id)
    if not chain:
        return None
    roots = db.root_map()
    center = roots.get(entry_id, entry_id)
    pairs = db.link_pairs()
    neighbors: dict[int, list[int]] = {}
    for a, b, _kind in pairs:
        neighbors.setdefault(a, []).append(b)
        neighbors.setdefault(b, []).append(a)

    order = [center]  # 由中心往外找，整串相連的都算
    seen = {center}
    for root in order:
        for other in neighbors.get(root, []):
            if other not in seen:
                seen.add(other)
                order.append(other)

    graph = Graph(center)
    for root in order:
        works = db.chain(root)
        if works:
            graph.nodes[root] = Node(root, works[-1])
    for a, b, kind in pairs:
        if a in graph.nodes and b in graph.nodes:
            # block 存的是 from 被 to 卡住；畫的時候卡住別人的（to）在左邊
            graph.edges.append(Edge(b, a, kind) if kind == "block" else Edge(a, b, kind))
    _assign_layers(graph, order)
    _assign_rows(graph, order)
    return graph


def _assign_layers(graph: Graph, order: list[int]):
    """block：被卡住的至少在卡住它的右邊一欄（最長路徑）。只有關聯的放在它關聯的工作同一欄。"""
    blocks = [e for e in graph.edges if e.kind == "block"]
    placed = {r for e in blocks for r in (e.src, e.dst)}
    layer = {r: 0 for r in placed}
    for _ in range(len(placed)):  # 最多跑節點數那麼多次；繞成一圈（理論上不該有）時就停在這裡
        changed = False
        for e in blocks:
            if layer[e.dst] < layer[e.src] + 1:
                layer[e.dst] = layer[e.src] + 1
                changed = True
        if not changed:
            break
    # 只卡住別人、自己沒被卡住的工作，往右靠到它卡住的工作前一欄，箭頭比較短、不會穿過別的方塊
    for root in placed:
        if not any(e.dst == root for e in blocks):
            layer[root] = min(layer[e.dst] for e in blocks if e.src == root) - 1
    if not placed:  # 完全沒有 block：中心一欄，其他依距離往右
        layer[order[0]] = 0
        placed = {order[0]}
    links = [e for e in graph.edges if e.kind == "link"]
    rank = {r: i for i, r in enumerate(order)}
    pending = [r for r in order if r not in placed]
    while pending:
        progress = False
        for root in list(pending):
            near = [o for e in links for (x, o) in ((e.src, e.dst), (e.dst, e.src)) if x == root and o in layer]
            if near:
                # 跟著離中心最近的那件關聯工作。完全沒有 block 時往右排一欄，看得出是誰連到誰；
                # 有 block 時放在同一欄，不會誤會成被卡住
                layer[root] = layer[min(near, key=rank.get)] + (1 if not blocks else 0)
                pending.remove(root)
                progress = True
        if not progress:  # 不會發生（都是由中心找出來的）；保險起見放在最左邊
            for root in pending:
                layer[root] = 0
            break
    low = min(layer.values())
    for root, node in graph.nodes.items():
        node.layer = layer[root] - low


def _assign_rows(graph: Graph, order: list[int]):
    """同一欄由上到下：依和前面幾欄相連工作的平均位置排（交叉比較少），一樣時照由中心找到的順序。"""
    rank = {r: i for i, r in enumerate(order)}
    neighbors: dict[int, list[int]] = {}
    for e in graph.edges:
        neighbors.setdefault(e.src, []).append(e.dst)
        neighbors.setdefault(e.dst, []).append(e.src)
    for column in graph.layers:
        def key(node: Node):
            before = [graph.nodes[o] for o in neighbors.get(node.root, []) if graph.nodes[o].layer < node.layer]
            middle = sum(n.row for n in before) / len(before) if before else rank[node.root]
            return middle, rank[node.root]
        for i, node in enumerate(sorted(column, key=key)):
            node.row = i
