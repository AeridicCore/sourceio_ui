"""Placement of the generated tree's nodes: labelled frames stacked in the main output's socket order.

Each section (models, materials, bodygroups …) holds items (a model, material, bodygroup, helper
or jiggle chain) in list order, left to right, wrapped into rows and right-aligned towards the
output, under a labelled frame. Rows are as wide as makes the whole tree about :data:`ASPECT`
times as wide as tall. The frames are backdrops: nodes are not parented to them, so node
locations stay absolute for the code that rebuilds parts of the tree next to an existing node
(the live sync, the Source Materials tab).

:func:`route` then sends each link into a model output along clear lanes, through reroutes:
from its node down to the gap under its row, along the gap to a lane right of the frames, and
from there into the output.
"""

import math
from contextlib import contextmanager

#: Node heights as Blender 5.2 draws them at UI scale 1 (``node.dimensions`` is 0 in background
#: mode, where Build also runs): the largest measured on fresh and built nodes, rounded up where
#: a node grows with its settings (jiggle sections, phong warp rows, VMT options).
HEIGHTS = {
    'SourceIOPropModelNode': 1140,
    'SourceIOModelEntryNode': 170,
    'SourceIOPropGeometryNode': 280,
    'SourceIOEyeballNode': 305,
    'SourceIOPropBodygroupNode': 105,
    'SourceIOPropBlankNode': 80,
    'SourceIOVertexLitGenericVMTNode': 800,
    'SourceIOUnlitGenericVMTNode': 650,
    'SourceIOEyesVMTNode': 450,
    'SourceIOEyeRefractVMTNode': 500,
    'SourceIOImageSourceNode': 80,
    'SourceIOExternalTextureNode': 80,
    'SourceIOSolidColorNode': 80,
    'SourceIOVTFOutputNode': 250,
    'SourceIONormalOpsNode': 175,
    'SourceIOPBRToPhongNode': 360,
    'SourceIOTextureSplitChannelsNode': 145,
    'SourceIOTextureCombineChannelsNode': 145,
    'SourceIOTextureMathNode': 150,
    'SourceIOTextureResizeNode': 145,
    'SourceIOPhongWarpNode': 300,
    'SourceIOColorRampNode': 215,
    'SourceIOFlexGroupNode': 130,
    'SourceIOBoneRenameNode': 105,
    'SourceIOHelperBoneNode': 300,
    'SourceIOJiggleBoneNode': 700,
    'SourceIOSfmIkRigNode': 400,
    'NodeReroute': 0,
}
#: Height of a node type not measured above.
DEFAULT_HEIGHT = 400
#: Room between items in a row and between rows (the links run along the middle of the latter).
ITEM_GAP = 80
#: The tree's target width over height, and the narrowest a section's rows wrap at.
ASPECT, MIN_WIDTH = 2.0, 5000
#: Room inside a frame around its nodes, and above them for its label.
PAD, LABEL = 40, 110
SECTION_GAP = 160
LABEL_SIZE = 64  # Blender's largest: readable with the whole tree in view
#: From the frames' right edge to the lane the links run up and down in.
LANE_GAP = 100


def height(node) -> float:
    """How tall ``node`` is drawn (:data:`HEIGHTS`)."""
    return HEIGHTS.get(node.bl_idname, DEFAULT_HEIGHT)


def _box(nodes):
    """``(left, right, top, bottom)`` of ``nodes`` as drawn."""
    return (min(node.location.x for node in nodes), max(node.location.x + node.width for node in nodes),
            max(node.location.y for node in nodes), min(node.location.y - height(node) for node in nodes))


class Stack:
    """Framed sections from ``top`` down, their rows ending at x ``right``. Collect with
    ``with stack.section(label):`` around a section's items and ``with stack.item():`` around the
    nodes each item creates (built anywhere), then :meth:`finish` places them all. ``width``: the
    rows' width, worked out from the items when ``None``; 0 puts one item in each row."""

    def __init__(self, tree, top: float, right: float, width: float | None = None):
        self.tree, self.top, self.right, self.width = tree, top, right, width
        self.sections, self._items = [], None
        #: Node name → y of the gap under its row, where its links to the outputs leave.
        self.gap = {}
        self.bottom = top

    @contextmanager
    def section(self, label: str):
        self._items = []
        yield
        if self._items:  # an empty section gets no frame
            self.sections.append((label, self._items))
        self._items = None

    @contextmanager
    def item(self):
        before = {node.name for node in self.tree.nodes}
        yield
        new = [node for node in self.tree.nodes if node.name not in before]
        if new:
            self._items.append(new)

    def _row_width(self, boxes) -> float:
        if self.width is not None:
            return self.width
        widest = max(right - left for left, right, _, _ in boxes)
        area = sum((right - left + ITEM_GAP) * (top - bottom + ITEM_GAP) for left, right, top, bottom in boxes)
        return max(MIN_WIDTH, widest, math.sqrt(area * ASPECT))

    def finish(self):
        """Place every item and frame; returns ``(top, bottom)`` of the frames."""
        boxes = {id(nodes): _box(nodes) for _, items in self.sections for nodes in items}
        width = self._row_width(list(boxes.values())) if boxes else 0
        y = self.top
        for label, items in self.sections:
            y = self._place(label, items, boxes, width, y) - SECTION_GAP
        self.bottom = y + SECTION_GAP
        return self.top, self.bottom

    def _place(self, label, items, boxes, width, top):
        rows, row_width = [[]], 0.0
        for nodes in items:
            left, right, _, _ = box = boxes[id(nodes)]
            if rows[-1] and row_width + ITEM_GAP + right - left > width:
                rows.append([])
            row_width = row_width + ITEM_GAP + right - left if rows[-1] else right - left
            rows[-1].append((nodes, box))
        y = top - LABEL
        for row in rows:
            x = self.right - sum(right - left for _, (left, right, _, _) in row) - ITEM_GAP * (len(row) - 1)
            for nodes, (left, right, item_top, _) in row:
                for node in nodes:
                    node.location.x += x - left
                    node.location.y += y - item_top
                x += right - left + ITEM_GAP
            y -= max(item_top - bottom for _, (_, _, item_top, bottom) in row)
            for nodes, _ in row:
                for node in nodes:
                    self.gap[node.name] = y - ITEM_GAP / 2
            y -= ITEM_GAP
        nodes = [node for item in items for node in item]
        left, right, _, bottom = _box(nodes)
        right += PAD
        # Grown leftward (items end at the right, by the output) to fit the label: ~0.6 em a letter.
        left = min(left - PAD, right - 0.6 * LABEL_SIZE * len(label) - 2 * PAD)
        bottom -= PAD
        frame = self.tree.nodes.new('NodeFrame')
        frame.label, frame.label_size, frame.shrink = label, LABEL_SIZE, False
        frame.location, frame.width, frame.height = (left, top), right - left, top - bottom
        return bottom

    @property
    def lane(self) -> float:
        """x of the lane right of the frames that the links to the outputs run along."""
        return self.right + PAD + LANE_GAP


def _reroute(tree, location):
    node = tree.nodes.new('NodeReroute')
    node.location = location
    return node


def route(tree, stack, outputs):
    """Send each link into ``outputs`` (model output nodes) that comes from a node ``stack``
    placed through reroutes: down to the gap under its row, along it to ``stack.lane``, and into
    the output; for an output right of the lane that isn't level with the gap, down the lane to
    the output's height first. Keeps each multi-input's link order."""
    lane = stack.lane
    to_lane = {}  # from socket → its reroute in the lane, shared by every output it feeds

    def lane_socket(socket):
        if socket not in to_lane:
            node, y = socket.node, stack.gap[socket.node.name]
            near = _reroute(tree, (node.location.x + node.width + ITEM_GAP / 2, y))
            far = _reroute(tree, (lane, y))
            tree.links.new(socket, near.inputs[0])
            tree.links.new(near.outputs[0], far.inputs[0])
            to_lane[socket] = far.outputs[0]
        return to_lane[socket]

    for output in outputs:
        level = output.location.y - height(output) * 0.6  # about where its inputs are drawn
        for target in output.inputs:
            sources = [link.from_socket for link in target.links]
            if not any(socket.node.name in stack.gap for socket in sources):
                continue
            for link in list(target.links):
                tree.links.remove(link)
            routed = []
            for socket in sources:
                if socket.node.name in stack.gap:
                    socket = lane_socket(socket)
                    if output.location.x > lane + LANE_GAP * 3:  # a piece: down the lane, then across
                        down = _reroute(tree, (lane, level))
                        tree.links.new(socket, down.inputs[0])
                        socket = down.outputs[0]
                routed.append(socket)
            for socket in reversed(routed):  # SourceIO reads a multi-input newest link first
                tree.links.new(socket, target)
