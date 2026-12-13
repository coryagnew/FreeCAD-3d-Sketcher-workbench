"""Headless smoke test of the task panel, driven through a fake 3D view.

FreeCAD's console build has no ``FreeCADGui``, so this file installs a minimal
stand-in plus a fake orthographic view before importing the panel.  That is
enough to exercise the real code paths a click goes through: picking, plane
projection, adding geometry, selecting and applying constraints.

    "C:\\Program Files\\FreeCAD 1.2\\bin\\FreeCADCmd.exe" tests/test_panel_headless.py
"""

import math
import os
import sys
import tempfile
import time
import traceback
import types

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_HERE = os.path.dirname(os.path.abspath(__file__))
_ADDON_ROOT = os.path.dirname(_HERE)
sys.path.insert(0, _ADDON_ROOT)

import FreeCAD as App  # noqa: E402
import freecad as _freecad_namespace  # noqa: E402

_freecad_namespace.__path__.append(os.path.join(_ADDON_ROOT, "freecad"))


# -- a stand-in FreeCADGui with one orthographic view -------------------------

class FakeRenderManager:
    """Stands in for Coin's SoRenderManager and counts repaint requests."""

    def __init__(self):
        self.redraws = 0

    def scheduleRedraw(self):
        self.redraws += 1

    def render(self):
        self.redraws += 1


class FakeViewer:
    def __init__(self, manager):
        self.manager = manager

    def getSoRenderManager(self):
        return self.manager


class FakeView:
    """Top view of the XY plane: 1 mm per pixel, (300, 300) is the origin."""

    def __init__(self):
        self.callbacks = []
        self.redraws = 0
        self.render_manager = FakeRenderManager()
        self.viewer = FakeViewer(self.render_manager)

    def redraw(self):
        """Recorded so the fallback repaint path can be asserted."""
        self.redraws += 1

    def getViewer(self):
        return self.viewer

    def getPoint(self, x, y):
        return App.Vector(float(x) - 300.0, 300.0 - float(y), 0.0)

    def getPointOnScreen(self, vector):
        return (float(vector[0]) + 300.0, 300.0 - float(vector[1]))

    def getCameraType(self):
        return "Orthographic"

    def getViewDirection(self):
        return App.Vector(0, 0, -1)

    def getActiveObject(self, kind):
        return None

    # Both callback flavours FreeCAD offers: the Pivy form (preferred) and the
    # string form that hands the callback a dict.
    def addEventCallbackPivy(self, event_type, callback):
        self.callbacks.append((event_type, callback))
        return callback

    def removeEventCallbackPivy(self, event_type, callback):
        self.callbacks = [item for item in self.callbacks if item != (event_type, callback)]

    def addEventCallback(self, name, callback):
        self.callbacks.append((name, callback))
        return callback

    def removeEventCallback(self, name, callback):
        self.callbacks = [item for item in self.callbacks if item != (name, callback)]


class FakeWorkbench:
    def __init__(self):
        self.toolbars = []
        self.menus = []

    def appendToolbar(self, name, commands):
        self.toolbars.append((name, list(commands)))

    def appendMenu(self, name, commands):
        self.menus.append((name, list(commands)))


_VIEW = FakeView()
_GUI = types.ModuleType("FreeCADGui")
_GUI.ActiveDocument = types.SimpleNamespace(ActiveView=_VIEW)
_GUI.Control = types.SimpleNamespace(
    activeDialog=lambda: False, showDialog=lambda panel: None, closeDialog=lambda: None
)
_GUI.Selection = types.SimpleNamespace(getSelection=lambda: [], getSelectionEx=lambda: [])
_GUI.Workbench = FakeWorkbench
_GUI._commands = {}
_GUI.addCommand = lambda name, command: _GUI._commands.__setitem__(name, command)
_GUI.addWorkbench = lambda workbench: setattr(_GUI, "_workbench", workbench)
sys.modules["FreeCADGui"] = _GUI


class FakeViewObject:
    """Stand-in for ``obj.ViewObject`` so the view provider can be exercised."""

    def __init__(self, obj):
        self.Object = obj
        self.Proxy = None
        self.display_modes = {}
        self._properties = {}

    def addProperty(self, kind, name, group, description):
        self._properties[name] = None

    def addDisplayMode(self, node, name):
        # FreeCAD keeps the node as one of the object's display modes: that is
        # what the tree's eye switches, and what makes hiding it work.
        self.display_modes[name] = node

    def listDisplayModes(self):
        return list(self.display_modes)

    def __getattr__(self, name):
        properties = self.__dict__.get("_properties") or {}
        if name in properties:
            return properties[name]
        raise AttributeError(name)

import pivy.coin as coin  # noqa: E402

from freecad.Sketch3D import core, geometry, nodes, taskpanel  # noqa: E402

# The value each dialog starts on lives in FreeCAD's preferences.  Keep the tests
# in their own group, so they neither read nor change the user's own settings.
core.LAST_VALUES_PATH = "User parameter:BaseApp/Preferences/Mod/Sketch3D/TestLastValues"

QtWidgets = taskpanel.QtWidgets
QtCore = taskpanel.QtCore
try:
    from PySide6 import QtGui
except ImportError:  # pragma: no cover - depends on the FreeCAD build
    from PySide2 import QtGui


class FakeZoomView(FakeView):
    """Top view of the XY plane whose zoom is ``scale`` millimetres per pixel."""

    scale = 1.0

    def getPoint(self, x, y):
        return App.Vector(
            (float(x) - 300.0) * self.scale, (300.0 - float(y)) * self.scale, 0.0
        )

    def getPointOnScreen(self, vector):
        return (
            float(vector[0]) / self.scale + 300.0,
            300.0 - float(vector[1]) / self.scale,
        )


class FakeFrontView(FakeView):
    """Front view along +Y: screen x maps to model X, screen y maps to model Z."""

    def getPoint(self, x, y):
        return App.Vector(float(x) - 300.0, 0.0, 300.0 - float(y))

    def getPointOnScreen(self, vector):
        return (float(vector[0]) + 300.0, 300.0 - float(vector[2]))

    def getViewDirection(self):
        return App.Vector(0, 1, 0)


class FakeTiltedView(FakeView):
    """A tilted view along (0, 1, -2): screen X is model X and screen up has Z."""

    #: Screen up, and the direction the camera looks, both in the model.
    up = (0.0, 2.0 / math.sqrt(5.0), 1.0 / math.sqrt(5.0))
    view = (0.0, 1.0 / math.sqrt(5.0), -2.0 / math.sqrt(5.0))

    def getPoint(self, x, y):
        depth = 300.0 - float(y)
        return App.Vector(float(x) - 300.0, self.up[1] * depth, self.up[2] * depth)

    def getPointOnScreen(self, vector):
        return (
            float(vector[0]) + 300.0,
            300.0
            - (float(vector[1]) * self.up[1] + float(vector[2]) * self.up[2]),
        )

    def getViewDirection(self):
        return App.Vector(*self.view)


class FakeEvent:
    def __init__(self, position, ctrl=False, state="DOWN", button=None):
        self._position = position
        self._ctrl = ctrl
        self._state = state
        self._button = button

    def getButton(self):
        if self._button is not None:
            return self._button
        return coin.SoMouseButtonEvent.BUTTON1

    def getState(self):
        if self._state == "UP":
            return coin.SoMouseButtonEvent.UP
        return coin.SoMouseButtonEvent.DOWN

    def getPosition(self):
        return self._position

    def wasCtrlDown(self):
        return self._ctrl


class FakeInfo:
    def __init__(self, position, ctrl=False, state="DOWN", button=None):
        self._event = FakeEvent(position, ctrl, state, button)
        self.handled = False

    def getEvent(self):
        return self._event

    def setHandled(self):
        self.handled = True


class FakeSelection:
    """A selection that keeps whole and sub-element picks apart."""

    def __init__(self):
        self.pairs = []

    def getSelectionEx(self):
        grouped = {}
        for obj, element in self.pairs:
            names = grouped.setdefault(obj, [])
            if element:
                names.append(element)
        return [
            types.SimpleNamespace(Object=obj, SubElementNames=names)
            for obj, names in grouped.items()
        ]

    def addSelection(self, obj, element=""):
        if (obj, element) not in self.pairs:
            self.pairs.append((obj, element))

    def removeSelection(self, obj, element=""):
        self.pairs = [pair for pair in self.pairs if pair != (obj, element)]

    def clearSelection(self):
        self.pairs = []


def screen_of(point):
    """Screen position of a 3D point in whichever view is currently active."""
    return _GUI.ActiveDocument.ActiveView.getPointOnScreen(App.Vector(*point))


def scene_coordinates(root):
    """Every coordinate triple in a coin subgraph."""
    import pivy.coin as _coin

    found = []
    for index in range(root.getNumChildren()):
        child = root.getChild(index)
        if isinstance(child, _coin.SoCoordinate3):
            found.extend(tuple(value) for value in child.point.getValues())
        elif hasattr(child, "getNumChildren"):
            found.extend(scene_coordinates(child))
    return found


def scene_colours(root):
    """Every base colour in a coin subgraph, in drawing order."""
    import pivy.coin as _coin

    found = []
    for index in range(root.getNumChildren()):
        child = root.getChild(index)
        if isinstance(child, _coin.SoBaseColor):
            found.append(tuple(child.rgb.getValues()[0]))
        elif hasattr(child, "getNumChildren"):
            found.extend(scene_colours(child))
    return found


def close_to(colour, expected, tolerance=1e-5):
    """Coin stores colours as 32 bit floats, so compare them loosely."""
    return all(abs(float(a) - float(b)) <= tolerance for a, b in zip(colour, expected))


def press(panel, point, ctrl=False, info=None):
    """Press on *point*, returning the event object so it can be inspected."""
    position = screen_of(point)
    info = info or FakeInfo(position, ctrl)
    panel._on_mouse(info)
    return info


def release(panel, point=(0, 0, 0)):
    panel._on_mouse(FakeInfo(screen_of(point), state="UP"))


def move_to(panel, point):
    panel._on_move(FakeInfo(screen_of(point)))
    # The panel defers the actual move to the event loop (a zero-delay timer),
    # so run pending events the way a real Qt loop would.  A zero timer is only
    # due once the clock has moved on, so keep the loop turning until the move
    # has really been applied: one pass is not enough on a fast machine.
    for _attempt in range(200):
        _app.processEvents()
        if not getattr(panel, "_drag_apply_pending", False):
            return
        time.sleep(0.001)


def drag(panel, start, end):
    """Press on *start*, move to *end* and let go."""
    press(panel, start)
    move_to(panel, start)
    move_to(panel, end)
    release(panel, end)


def set_circle_fix_plane(panel, checked=True):
    """Start the merged Circle tool in fixed-plane mode, or in two-click mode."""
    if panel.tool != "circle":
        panel._set_tool("circle")
    panel.fix_plane_button.setChecked(bool(checked))


def click(panel, point, ctrl=False, form="pivy"):
    """Deliver a left click in either callback flavour FreeCAD can use."""
    position = screen_of(point)
    if form == "dict":
        # What ``view.addEventCallback("SoMouseButtonEvent", cb)`` passes.
        panel._on_mouse(
            {"Button": "BUTTON1", "State": "DOWN", "Position": position, "Ctrl": ctrl}
        )
    else:
        panel._on_mouse(FakeInfo(position, ctrl))


def delete_key(panel, watched=None):
    """Press Delete the way the application's key filter sees it.

    Returns whether the filter swallowed the key, which is what keeps FreeCAD's
    own Delete away from the sketch object.  *watched* is the widget the key was
    delivered to: the panel, or one of its text fields while that has the focus.
    """
    return bool(
        panel._key_filter.eventFilter(
            watched,
            QtGui.QKeyEvent(
                QtCore.QEvent.Type.KeyPress,
                taskpanel._DELETE_KEY,
                QtCore.Qt.KeyboardModifier.NoModifier,
            ),
        )
    )


def dimension_key(panel, watched=None, modifiers=None):
    """Press D the way the application's key filter sees it."""
    return bool(
        panel._key_filter.eventFilter(
            watched,
            QtGui.QKeyEvent(
                QtCore.QEvent.Type.KeyPress,
                taskpanel._D_KEY,
                QtCore.Qt.KeyboardModifier.NoModifier
                if modifiers is None
                else modifiers,
            ),
        )
    )


def hold_axis(panel, axis):
    """Press Shift and a global axis key, as the key filter reports them."""
    panel._track_key(taskpanel.QtCore.Qt.Key.Key_Shift, True)
    panel._track_key(getattr(taskpanel.QtCore.Qt.Key, "Key_" + axis), True)


def let_go(panel, axis):
    panel._track_key(getattr(taskpanel.QtCore.Qt.Key, "Key_" + axis), False)
    panel._track_key(taskpanel.QtCore.Qt.Key.Key_Shift, False)


_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def test_add_points_and_a_segment():
    document = App.newDocument("panel_add")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()

    panel._set_tool("point")
    click(panel, (40, 0, 0))
    assert len(sketch.Points) == 1, len(sketch.Points)
    assert abs(tuple(sketch.Points[0])[0] - 40.0) < 1e-6, tuple(sketch.Points[0])

    # The first line click is far from the point above, so it makes a new one.
    panel._set_tool("line")
    click(panel, (-40, 20, 0))
    click(panel, (10, -20, 0))
    assert len(sketch.Points) == 3, [tuple(p) for p in sketch.Points]
    assert core.segments(sketch) == [(1, 2)], core.segments(sketch)
    assert panel.constraint_list.count() == 0

    panel.reject()
    assert _VIEW.callbacks == [], _VIEW.callbacks
    App.closeDocument(document.Name)


def test_line_tool_reuses_a_nearby_point():
    document = App.newDocument("panel_snap")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()

    core.add_point(sketch, (5, 5, 0))
    panel._set_tool("line")
    click(panel, (5.2, 5.1, 0))  # within the pick tolerance: must not duplicate
    click(panel, (25, 25, 0))
    assert len(sketch.Points) == 2, [tuple(p) for p in sketch.Points]
    assert core.segments(sketch) == [(0, 1)], core.segments(sketch)

    panel.reject()
    App.closeDocument(document.Name)


def test_snapping_is_off_by_default():
    document = App.newDocument("panel_snap_off")
    sketch = core.create(document)
    assert core.snap_mode(sketch) == "None", core.snap_mode(sketch)

    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    panel._set_tool("point")
    click(panel, (40, 20, 0))

    placed = tuple(sketch.Points[0])
    assert abs(placed[0] - 40.0) < 1e-6, placed
    assert abs(placed[1] - 20.0) < 1e-6, placed

    panel.reject()
    App.closeDocument(document.Name)


def test_snap_to_a_global_plane_places_the_point_on_it():
    document = App.newDocument("panel_snap_plane")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._set_tool("point")
        # The sketch plane is the global XY plane, so a click already has z = 0:
        # XZ and YZ each take away one of the other coordinates.
        core.set_snap_mode(sketch, "XZ")
        click(panel, (40, 20, 0))
        on_xz = tuple(sketch.Points[-1])
        assert abs(on_xz[0] - 40.0) < 1e-6 and abs(on_xz[1]) < 1e-6, on_xz

        core.set_snap_mode(sketch, "YZ")
        click(panel, (30, 15, 0))
        on_yz = tuple(sketch.Points[-1])
        assert abs(on_yz[0]) < 1e-6 and abs(on_yz[1] - 15.0) < 1e-6, on_yz

        core.set_snap_mode(sketch, "XY")
        click(panel, (-20, -10, 0))
        on_xy = tuple(sketch.Points[-1])
        assert abs(on_xy[2]) < 1e-6, on_xy
        assert abs(on_xy[0] + 20.0) < 1e-6 and abs(on_xy[1] + 10.0) < 1e-6, on_xy
    finally:
        core.set_snap_mode(sketch, "None")
        panel.reject()
        App.closeDocument(document.Name)


def test_a_polyline_follows_a_tilted_view_off_the_sketch_plane():
    """A chain's later points are placed across the view, not on the sketch."""
    document = App.newDocument("panel_polyline_tilted")
    sketch = core.create(document)
    view = FakeTiltedView()
    original_view = _GUI.ActiveDocument.ActiveView
    _GUI.ActiveDocument.ActiveView = view
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._set_tool("polyline")
        panel._on_mouse(FakeInfo((340, 300)))
        panel._on_mouse(FakeInfo((340, 260)))

        points = [tuple(point) for point in sketch.Points]
        assert len(points) == 2, points
        # The first point is on the sketch plane, the second 40 pixels up the
        # tilted screen: it is on the plane through the first that faces the
        # camera, so it leaves the XY plane.
        assert abs(points[0][0] - 40.0) < 1e-6, points[0]
        assert abs(points[0][2]) < 1e-6, points[0]
        assert abs(points[1][0] - 40.0) < 1e-6, points[1]
        assert abs(points[1][1] - 80.0 / math.sqrt(5.0)) < 1e-6, points[1]
        assert abs(points[1][2] - 40.0 / math.sqrt(5.0)) < 1e-6, points[1]
        assert core.segments(sketch) == [(0, 1)], core.segments(sketch)
    finally:
        _GUI.ActiveDocument.ActiveView = original_view
        panel.reject()
        App.closeDocument(document.Name)


def test_snap_xy_holds_a_tilted_chain_on_the_xy_plane():
    """Snap XY puts the point back on z = 0 when the chain left it."""
    document = App.newDocument("panel_polyline_tilted_xy")
    sketch = core.create(document)
    view = FakeTiltedView()
    original_view = _GUI.ActiveDocument.ActiveView
    _GUI.ActiveDocument.ActiveView = view
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        core.set_snap_mode(sketch, "XY")
        panel._set_tool("polyline")
        panel._on_mouse(FakeInfo((340, 300)))
        panel._on_mouse(FakeInfo((340, 260)))

        points = [tuple(point) for point in sketch.Points]
        assert len(points) == 2, points
        assert abs(points[1][2]) < 1e-6, points[1]
        # The click is still under the cursor on the XY plane, so its Y is
        # further along the view line than the unsnapped point's was.
        assert abs(points[1][1] - 100.0 / math.sqrt(5.0)) < 1e-6, points[1]
    finally:
        core.set_snap_mode(sketch, "None")
        _GUI.ActiveDocument.ActiveView = original_view
        panel.reject()
        App.closeDocument(document.Name)


def test_a_plane_snap_lands_on_its_plane_not_on_an_axis():
    """Snap XZ on an XY sketch gives the XZ plane, even in a tilted view."""
    document = App.newDocument("panel_snap_xz_plane")
    sketch = core.create(document)
    view = FakeTiltedView()
    original_view = _GUI.ActiveDocument.ActiveView
    _GUI.ActiveDocument.ActiveView = view
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        core.set_snap_mode(sketch, "XZ")
        panel._set_tool("point")
        panel._on_mouse(FakeInfo((340, 260)))

        point = tuple(sketch.Points[-1])
        assert abs(point[0] - 40.0) < 1e-6, point
        assert abs(point[1]) < 1e-6, point
        # The view line reaches y = 0 well behind the sketch plane: the point
        # is on the XZ plane there, not flattened onto the X axis at z = 0.
        assert abs(point[2] - 40.0 * math.sqrt(5.0)) < 1e-6, point
    finally:
        core.set_snap_mode(sketch, "None")
        _GUI.ActiveDocument.ActiveView = original_view
        panel.reject()
        App.closeDocument(document.Name)


def test_a_plane_snap_seen_edge_on_lands_on_its_edge():
    """YZ is edge-on in this view, so its visible edge is the only place to go."""
    document = App.newDocument("panel_snap_yz_edge_on")
    sketch = core.create(document)
    view = FakeTiltedView()
    original_view = _GUI.ActiveDocument.ActiveView
    _GUI.ActiveDocument.ActiveView = view
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        core.set_snap_mode(sketch, "YZ")
        panel._set_tool("point")
        panel._on_mouse(FakeInfo((340, 260)))

        point = tuple(sketch.Points[-1])
        assert abs(point[0]) < 1e-6, point
        # The visible edge of YZ sits on the sketch plane, at the click's Y.
        assert abs(point[1] - 100.0 / math.sqrt(5.0)) < 1e-6, point
        assert abs(point[2]) < 1e-6, point
        assert "seen edge-on" in panel.status.text(), panel.status.text()
    finally:
        core.set_snap_mode(sketch, "None")
        _GUI.ActiveDocument.ActiveView = original_view
        panel.reject()
        App.closeDocument(document.Name)


def test_snap_view_places_a_point_on_the_plane_that_faces_the_view():
    document = App.newDocument("panel_snap_view_origin")
    sketch = core.create(document)
    view = FakeTiltedView()
    original_view = _GUI.ActiveDocument.ActiveView
    _GUI.ActiveDocument.ActiveView = view
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        core.set_snap_mode(sketch, "View")
        panel._set_tool("point")
        panel._on_move(FakeInfo((340, 260)))
        # The plane faces the view and passes through the sketch origin: the
        # marker sits where the click will land, at the origin's depth.
        expected = (40.0, 80.0 / math.sqrt(5.0), 40.0 / math.sqrt(5.0))
        assert panel._snap_marker is not None, panel._snap_marker
        assert max(
            abs(a - b) for a, b in zip(panel._snap_marker, expected)
        ) < 1e-6, (panel._snap_marker, expected)

        panel._on_mouse(FakeInfo((340, 260)))
        placed = tuple(sketch.Points[-1])
        assert max(abs(a - b) for a, b in zip(placed, expected)) < 1e-6, placed
        # Its depth along the view direction is the origin's depth.
        assert abs(App.Vector(*placed).dot(App.Vector(*view.view))) < 1e-6, placed
    finally:
        core.set_snap_mode(sketch, "None")
        _GUI.ActiveDocument.ActiveView = original_view
        panel.reject()
        App.closeDocument(document.Name)


def test_snap_view_uses_the_last_point_picked_for_the_depth():
    """A chain's next point lies in the view plane through its last point."""
    document = App.newDocument("panel_snap_view_last")
    sketch = core.create(document)
    core.add_point(sketch, (10.0, 20.0, 30.0))
    view = FakeTiltedView()
    original_view = _GUI.ActiveDocument.ActiveView
    _GUI.ActiveDocument.ActiveView = view
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        core.set_snap_mode(sketch, "View")
        panel._set_tool("line")
        click(panel, (10.0, 20.0, 30.0))
        panel._on_mouse(FakeInfo((340, 260)))

        first = tuple(sketch.Points[0])
        second = tuple(sketch.Points[1])
        offset = App.Vector(
            second[0] - first[0],
            second[1] - first[1],
            second[2] - first[2],
        )
        assert abs(offset.dot(App.Vector(*view.view))) < 1e-6, (first, second)
        assert core.segments(sketch) == [(0, 1)], core.segments(sketch)
    finally:
        core.set_snap_mode(sketch, "None")
        _GUI.ActiveDocument.ActiveView = original_view
        panel.reject()
        App.closeDocument(document.Name)


def test_snap_view_turns_with_an_orbit_mid_chain():
    """Orbiting with the mode on turns the plane to the new view."""
    document = App.newDocument("panel_snap_view_orbit")
    sketch = core.create(document)
    view = FakeTiltedView()
    original_view = _GUI.ActiveDocument.ActiveView
    _GUI.ActiveDocument.ActiveView = view
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        core.set_snap_mode(sketch, "View")
        panel._set_tool("polyline")
        panel._on_mouse(FakeInfo((340, 300)))
        first = tuple(sketch.Points[0])

        # Orbit to a front view, the way the middle button or the cube does.
        front = FakeFrontView()
        _GUI.ActiveDocument.ActiveView = front
        panel.view = front
        panel._on_mouse(FakeInfo((340, 260)))
        second = tuple(sketch.Points[1])

        offset = App.Vector(
            second[0] - first[0],
            second[1] - first[1],
            second[2] - first[2],
        )
        # The new view decides the plane through the last point.
        assert abs(offset.dot(App.Vector(0.0, 1.0, 0.0))) < 1e-6, (first, second)
        # The old view would have put the point somewhere else.
        assert abs(offset.dot(App.Vector(*view.view))) > 1.0, (first, second)
        assert abs(second[2] - 40.0) < 1e-6, second
    finally:
        core.set_snap_mode(sketch, "None")
        _GUI.ActiveDocument.ActiveView = original_view
        panel.reject()
        App.closeDocument(document.Name)


def test_snap_view_draws_an_arc_in_the_plane_that_faces_the_view():
    document = App.newDocument("panel_snap_view_arc")
    sketch = core.create(document)
    view = FakeTiltedView()
    original_view = _GUI.ActiveDocument.ActiveView
    _GUI.ActiveDocument.ActiveView = view
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        core.set_snap_mode(sketch, "View")
        panel._set_tool("arc")
        panel._on_mouse(FakeInfo((300, 300)))
        panel._on_mouse(FakeInfo((340, 300)))
        panel._on_mouse(FakeInfo((320, 280)))

        assert core.arcs(sketch) == [(0, 2, 1)], core.arcs(sketch)
        first = tuple(sketch.Points[0])
        direction = App.Vector(*view.view)
        for point in sketch.Points:
            offset = App.Vector(
                point[0] - first[0],
                point[1] - first[1],
                point[2] - first[2],
            )
            assert abs(offset.dot(direction)) < 1e-6, tuple(point)
    finally:
        core.set_snap_mode(sketch, "None")
        _GUI.ActiveDocument.ActiveView = original_view
        panel.reject()
        App.closeDocument(document.Name)


def test_snap_view_arc_works_when_the_sketch_plane_is_edge_on():
    """A front view must not refuse the arc because the sketch plane is there."""
    document = App.newDocument("panel_snap_view_arc_front")
    sketch = core.create(document)
    front = FakeFrontView()
    original_view = _GUI.ActiveDocument.ActiveView
    _GUI.ActiveDocument.ActiveView = front
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        core.set_snap_mode(sketch, "View")
        panel._set_tool("arc")
        panel._on_mouse(FakeInfo((300, 300)))
        panel._on_mouse(FakeInfo((340, 260)))
        panel._on_mouse(FakeInfo((320, 240)))

        assert core.arcs(sketch) == [(0, 2, 1)], core.arcs(sketch)
        for point in sketch.Points:
            assert abs(point[1]) < 1e-6, tuple(point)
    finally:
        core.set_snap_mode(sketch, "None")
        _GUI.ActiveDocument.ActiveView = original_view
        panel.reject()
        App.closeDocument(document.Name)


def test_snap_view_draws_a_circle_that_faces_the_view():
    document = App.newDocument("panel_snap_view_circle")
    sketch = core.create(document)
    view = FakeTiltedView()
    original_view = _GUI.ActiveDocument.ActiveView
    _GUI.ActiveDocument.ActiveView = view
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        core.set_snap_mode(sketch, "View")
        panel._set_tool("circle")
        panel._on_mouse(FakeInfo((300, 300)))
        panel._on_mouse(FakeInfo((340, 300)))

        assert len(core.circles(sketch)) == 1, core.circles(sketch)
        normal = App.Vector(*sketch.CircleNormals[0])
        assert abs(normal.dot(App.Vector(*view.view))) > 1.0 - 1e-6, normal
    finally:
        core.set_snap_mode(sketch, "None")
        _GUI.ActiveDocument.ActiveView = original_view
        panel.reject()
        App.closeDocument(document.Name)


def test_snap_view_builds_a_three_point_circle_in_the_view_plane():
    document = App.newDocument("panel_snap_view_circle3")
    sketch = core.create(document)
    view = FakeTiltedView()
    original_view = _GUI.ActiveDocument.ActiveView
    _GUI.ActiveDocument.ActiveView = view
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        core.set_snap_mode(sketch, "View")
        panel._set_tool("circle3")
        panel._on_mouse(FakeInfo((300, 300)))
        panel._on_mouse(FakeInfo((340, 300)))
        panel._on_mouse(FakeInfo((320, 280)))

        assert len(core.circles(sketch)) == 1, core.circles(sketch)
        first = tuple(sketch.Points[0])
        direction = App.Vector(*view.view)
        for point in sketch.Points:
            offset = App.Vector(
                point[0] - first[0],
                point[1] - first[1],
                point[2] - first[2],
            )
            assert abs(offset.dot(direction)) < 1e-6, tuple(point)
        normal = App.Vector(*sketch.CircleNormals[0])
        assert abs(normal.dot(direction)) > 1.0 - 1e-6, normal
    finally:
        core.set_snap_mode(sketch, "None")
        _GUI.ActiveDocument.ActiveView = original_view
        panel.reject()
        App.closeDocument(document.Name)


def test_snap_view_builds_a_centre_circle_in_the_view_plane():
    document = App.newDocument("panel_snap_view_centre3")
    sketch = core.create(document)
    view = FakeTiltedView()
    original_view = _GUI.ActiveDocument.ActiveView
    _GUI.ActiveDocument.ActiveView = view
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        core.set_snap_mode(sketch, "View")
        set_circle_fix_plane(panel)
        panel._on_mouse(FakeInfo((300, 300)))
        panel._on_mouse(FakeInfo((340, 300)))
        panel._on_mouse(FakeInfo((320, 280)))

        assert len(core.circles(sketch)) == 1, core.circles(sketch)
        normal = App.Vector(*sketch.CircleNormals[0])
        assert abs(normal.dot(App.Vector(*view.view))) > 1.0 - 1e-6, normal
    finally:
        core.set_snap_mode(sketch, "None")
        _GUI.ActiveDocument.ActiveView = original_view
        panel.reject()
        App.closeDocument(document.Name)


def test_snap_view_keeps_the_point_tool_at_the_last_drawn_depth():
    document = App.newDocument("panel_snap_view_point_depth")
    sketch = core.create(document)
    view = FakeTiltedView()
    original_view = _GUI.ActiveDocument.ActiveView
    _GUI.ActiveDocument.ActiveView = view
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        core.set_snap_mode(sketch, "View")
        panel._set_tool("point")
        panel._on_mouse(FakeInfo((340, 260)))
        first = tuple(sketch.Points[0])

        # Orbit to a front view: the next point keeps the first one's depth.
        front = FakeFrontView()
        _GUI.ActiveDocument.ActiveView = front
        panel.view = front
        panel._on_mouse(FakeInfo((350, 270)))
        second = tuple(sketch.Points[1])

        assert abs(second[1] - first[1]) < 1e-6, (first, second)
        assert abs(second[0] - 50.0) < 1e-6, second
        assert abs(second[2] - 30.0) < 1e-6, second
    finally:
        core.set_snap_mode(sketch, "None")
        _GUI.ActiveDocument.ActiveView = original_view
        panel.reject()
        App.closeDocument(document.Name)


def test_a_top_view_plane_snap_does_not_repeat_the_last_point():
    """A snapped point that lands on the last one adds no zero-length segment."""
    document = App.newDocument("panel_polyline_xz_repeat")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        core.set_snap_mode(sketch, "XZ")
        panel._set_tool("polyline")
        click(panel, (40, 0, 0))
        # Straight up the screen, but the edge-on XZ plane puts both clicks on
        # the same X axis spot: there is no segment to add.
        click(panel, (40, 40, 0))

        assert len(sketch.Points) == 1, [tuple(p) for p in sketch.Points]
        assert core.segments(sketch) == [], core.segments(sketch)
        assert "no segment to add" in panel.status.text(), panel.status.text()
    finally:
        core.set_snap_mode(sketch, "None")
        panel.reject()
        App.closeDocument(document.Name)


def test_the_arc_third_point_can_use_a_visible_snap_plane_from_a_front_view():
    """An edge-on sketch plane must not block a plane snap that is visible."""
    document = App.newDocument("panel_arc_front_snap")
    sketch = core.create(document)
    core.add_point(sketch, (-40, 0, 0))
    core.add_point(sketch, (40, 0, 0))
    front = FakeFrontView()
    original_view = _GUI.ActiveDocument.ActiveView
    _GUI.ActiveDocument.ActiveView = front
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(points=[0, 1])
        panel._set_tool("arc")
        core.set_snap_mode(sketch, "XZ")
        click(panel, (0, 0, 20))  # 20 pixels up the front view

        assert core.arcs(sketch) == [(0, 2, 1)], core.arcs(sketch)
        middle = tuple(sketch.Points[2])
        assert abs(middle[0]) < 1e-6, middle
        assert abs(middle[1]) < 1e-6, middle
        assert abs(middle[2] - 20.0) < 1e-6, middle
    finally:
        core.set_snap_mode(sketch, "None")
        _GUI.ActiveDocument.ActiveView = original_view
        panel.reject()
        App.closeDocument(document.Name)


def test_a_tilted_circle_rim_uses_the_plane_snap_under_the_cursor():
    """The rim meets the XZ plane where the click points, not flattened."""
    document = App.newDocument("panel_circle_tilted_snap")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    view = FakeTiltedView()
    original_view = _GUI.ActiveDocument.ActiveView
    _GUI.ActiveDocument.ActiveView = view
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        core.set_snap_mode(sketch, "XZ")
        panel._set_tool("circle")
        click(panel, (0, 0, 0))
        panel._on_mouse(FakeInfo((340, 260)))

        rim = tuple(sketch.Points[1])
        assert abs(rim[0] - 40.0) < 1e-6, rim
        assert abs(rim[1]) < 1e-6, rim
        assert abs(rim[2] - 40.0 * math.sqrt(5.0)) < 1e-6, rim
        assert len(core.circles(sketch)) == 1, core.circles(sketch)
    finally:
        core.set_snap_mode(sketch, "None")
        _GUI.ActiveDocument.ActiveView = original_view
        panel.reject()
        App.closeDocument(document.Name)


def test_snap_to_points_lands_a_new_point_on_an_existing_one():
    document = App.newDocument("panel_snap_point_target")
    sketch = core.create(document)
    core.add_point(sketch, (10, 10, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        core.set_snap_mode(sketch, "Points")
        panel._set_tool("point")
        click(panel, (10.3, 9.7, 0))  # a fraction of a pixel away, inside the snap

        placed = tuple(sketch.Points[-1])
        assert len(sketch.Points) == 2, [tuple(p) for p in sketch.Points]
        assert abs(placed[0] - 10.0) < 1e-6, placed
        assert abs(placed[1] - 10.0) < 1e-6, placed
    finally:
        core.set_snap_mode(sketch, "None")
        panel.reject()
        App.closeDocument(document.Name)


def test_no_marker_when_the_snap_does_not_move_the_point():
    """A ring under the cursor would say nothing, so it is left out."""
    document = App.newDocument("panel_marker_none")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._set_tool("point")
        move_to(panel, (30, 20, 0))
        assert panel._snap_marker is None, panel._snap_marker

        # The sketch plane is the global XY plane, so Snap XY changes nothing
        # about a click that is already on it.
        core.set_snap_mode(sketch, "XY")
        move_to(panel, (40, 20, 0))
        assert panel._snap_marker is None, panel._snap_marker
    finally:
        core.set_snap_mode(sketch, "None")
        panel.reject()
        App.closeDocument(document.Name)


def test_the_plane_snap_is_marked_before_the_click():
    """The spot the plane snap moves the point to is marked while hovering."""
    document = App.newDocument("panel_marker_plane")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        core.set_snap_mode(sketch, "XZ")
        panel._set_tool("point")
        move_to(panel, (40, 20, 0))
        # Snap XZ takes y away, so the click will land 20 mm away from the
        # cursor: that spot is what the marker has to show.
        assert panel._snap_marker == (40.0, 0.0, 0.0), panel._snap_marker

        click(panel, (40, 20, 0))
        assert panel._snap_marker is None, panel._snap_marker
        placed = tuple(sketch.Points[-1])
        assert abs(placed[1]) < 1e-6, placed
    finally:
        core.set_snap_mode(sketch, "None")
        panel.reject()
        App.closeDocument(document.Name)


def test_the_point_snap_is_marked_before_the_click():
    """Snap Points marks the point it will land on, and only within reach."""
    document = App.newDocument("panel_marker_point")
    sketch = core.create(document)
    core.add_point(sketch, (10, 10, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        core.set_snap_mode(sketch, "Points")
        panel._set_tool("point")
        move_to(panel, (12, 9, 0))  # inside the pick tolerance
        assert panel._snap_marker == (10.0, 10.0, 0.0), panel._snap_marker

        # Out of reach of every point, the marker goes again.
        move_to(panel, (60, 40, 0))
        assert panel._snap_marker is None, panel._snap_marker
    finally:
        core.set_snap_mode(sketch, "None")
        panel.reject()
        App.closeDocument(document.Name)


def test_the_marker_shows_the_point_a_click_will_reuse():
    """Snap XZ says the plane, but the line tool reuses a point within reach."""
    document = App.newDocument("panel_marker_reuse")
    sketch = core.create(document)
    core.add_point(sketch, (40, 20, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        core.set_snap_mode(sketch, "XZ")
        panel._set_tool("line")
        move_to(panel, (40.7, 20.0, 0))  # a fraction of a pixel from the point
        # The click reuses the point, so the marker must be on the point and
        # not on the plane the snap would have picked.
        assert panel._snap_marker == (40.0, 20.0, 0.0), panel._snap_marker

        click(panel, (40.7, 20.0, 0))
        assert len(sketch.Points) == 1, [tuple(p) for p in sketch.Points]
        assert panel.chain_last == 0, panel.chain_last
        assert panel._snap_marker is None, panel._snap_marker
    finally:
        core.set_snap_mode(sketch, "None")
        panel.reject()
        App.closeDocument(document.Name)


def test_the_marker_follows_the_click_into_the_reuse_band():
    """Between the snap and the reuse tolerances the click still reuses."""
    document = App.newDocument("panel_marker_band")
    sketch = core.create(document)
    core.add_point(sketch, (40, 20, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        core.set_snap_mode(sketch, "Points")
        panel._set_tool("polyline")
        # 14 px away: outside the 12 px point snap, inside the 16 px reuse.
        move_to(panel, (54.0, 20.0, 0))
        assert panel._snap_marker == (40.0, 20.0, 0.0), panel._snap_marker

        click(panel, (54.0, 20.0, 0))
        assert len(sketch.Points) == 1, [tuple(p) for p in sketch.Points]
        assert panel.chain_last == 0, panel.chain_last
    finally:
        core.set_snap_mode(sketch, "None")
        panel.reject()
        App.closeDocument(document.Name)


def test_the_marker_goes_when_the_panel_closes():
    """A ring left in the view after editing would point at nothing."""
    document = App.newDocument("panel_marker_close")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    core.set_snap_mode(sketch, "XZ")
    panel._set_tool("point")
    move_to(panel, (40, 20, 0))
    assert panel._snap_marker == (40.0, 0.0, 0.0), panel._snap_marker

    panel.reject()
    assert panel._snap_marker is None, panel._snap_marker
    core.set_snap_mode(sketch, "None")
    App.closeDocument(document.Name)


def test_the_snap_marker_is_shown_while_dragging():
    """A drag shows the snap before the button goes up, not only after."""
    document = App.newDocument("panel_marker_drag")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (40, 0, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        core.set_snap_mode(sketch, "Points")
        press(panel, (0, 0, 0))
        move_to(panel, (39, 1, 0))
        # Halfway through the drag, with the button still down.
        assert panel._snap_marker == (40.0, 0.0, 0.0), panel._snap_marker

        release(panel, (39, 1, 0))
        assert panel._snap_marker is None, panel._snap_marker
        moved = tuple(sketch.Points[0])
        assert abs(moved[0] - 40.0) < 1e-6 and abs(moved[1]) < 1e-6, moved
    finally:
        core.set_snap_mode(sketch, "None")
        panel.reject()
        App.closeDocument(document.Name)


def test_an_axis_key_hides_the_snap_marker():
    """Shift+axis decides the direction, so the snap marker steps aside."""
    document = App.newDocument("panel_marker_axis")
    sketch = core.create(document)
    core.add_point(sketch, (10, 10, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        core.set_snap_mode(sketch, "Points")
        panel._set_tool("polyline")
        click(panel, (10, 10, 0))  # the chain starts on the existing point
        move_to(panel, (12, 9, 0))
        assert panel._snap_marker == (10.0, 10.0, 0.0), panel._snap_marker

        hold_axis(panel, "X")
        move_to(panel, (50, 30, 0))
        assert panel._snap_marker is None, panel._snap_marker
    finally:
        let_go(panel, "X")
        core.set_snap_mode(sketch, "None")
        panel.reject()
        App.closeDocument(document.Name)


def test_dragging_with_a_plane_snap_lands_on_the_plane():
    document = App.newDocument("panel_snap_drag_plane")
    sketch = core.create(document)
    core.add_point(sketch, (10, 0, 5))

    front = FakeFrontView()
    original_view = _GUI.ActiveDocument.ActiveView
    _GUI.ActiveDocument.ActiveView = front
    try:
        panel = taskpanel.SketchTaskPanel(sketch)
        panel.open()
        core.set_snap_mode(sketch, "XY")
        drag(panel, (10, 0, 5), (10, 0, 12))
    finally:
        _GUI.ActiveDocument.ActiveView = original_view
        core.set_snap_mode(sketch, "None")

    point = tuple(sketch.Points[0])
    assert abs(point[2]) < 1e-6, point  # pulled onto the global XY plane
    assert abs(point[0] - 10.0) < 1e-6, point
    assert abs(point[1]) < 1e-6, point

    panel.reject()
    App.closeDocument(document.Name)


def test_dragging_a_point_onto_a_point_snaps_it_exactly():
    document = App.newDocument("panel_snap_drag_point")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (40, 0, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        core.set_snap_mode(sketch, "Points")
        drag(panel, (0, 0, 0), (39, 1, 0))

        moved = tuple(sketch.Points[0])
        assert abs(moved[0] - 40.0) < 1e-6 and abs(moved[1]) < 1e-6, moved
        assert abs(moved[2]) < 1e-6, moved
    finally:
        core.set_snap_mode(sketch, "None")
        panel.reject()
        App.closeDocument(document.Name)


def test_snap_points_picks_the_nearest_candidate():
    document = App.newDocument("panel_snap_nearest")
    sketch = core.create(document)
    core.add_point(sketch, (11.9, 0, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        core.set_snap_mode(sketch, "Points")
        panel._set_tool("point")
        # Both are in range: the point is a fraction of a pixel away, the origin
        # 11.9 of them, so the point is what the click lands on.
        click(panel, (11.9, 0.1, 0))

        placed = tuple(sketch.Points[-1])
        assert abs(placed[0] - 11.9) < 1e-6, placed
        assert abs(placed[1]) < 1e-6, placed
    finally:
        core.set_snap_mode(sketch, "None")
        panel.reject()
        App.closeDocument(document.Name)


def test_snap_points_includes_the_sketch_origin():
    document = App.newDocument("panel_snap_origin")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        core.set_snap_mode(sketch, "Points")
        panel._set_tool("point")
        click(panel, (3, -2, 0))  # a few pixels from the origin

        placed = tuple(sketch.Points[-1])
        assert placed == (0.0, 0.0, 0.0), placed
    finally:
        core.set_snap_mode(sketch, "None")
        panel.reject()
        App.closeDocument(document.Name)


def test_snap_points_drags_a_point_onto_the_origin():
    document = App.newDocument("panel_snap_drag_origin")
    sketch = core.create(document)
    core.add_point(sketch, (25, 25, 0))
    core.add_point(sketch, (-30, 10, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        core.set_snap_mode(sketch, "Points")
        drag(panel, (25, 25, 0), (2, 1, 0))

        moved = tuple(sketch.Points[0])
        assert moved == (0.0, 0.0, 0.0), moved
        assert tuple(sketch.Points[1]) == (-30.0, 10.0, 0.0), tuple(sketch.Points[1])
    finally:
        core.set_snap_mode(sketch, "None")
        panel.reject()
        App.closeDocument(document.Name)


def test_dragging_a_segment_with_a_plane_snap_moves_it_instead_of_flattening():
    document = App.newDocument("panel_snap_drag_segment")
    sketch = core.create(document)
    core.add_point(sketch, (10, 0, 5))
    core.add_point(sketch, (10, 0, 45))
    core.add_segment(sketch, 0, 1)

    front = FakeFrontView()
    original_view = _GUI.ActiveDocument.ActiveView
    _GUI.ActiveDocument.ActiveView = front
    try:
        panel = taskpanel.SketchTaskPanel(sketch)
        panel.open()
        core.set_snap_mode(sketch, "XY")
        # By the middle, which is far enough from both ends to be a segment pick.
        drag(panel, (10, 0, 25), (10, 0, 31))
    finally:
        _GUI.ActiveDocument.ActiveView = original_view
        core.set_snap_mode(sketch, "None")

    first, second = tuple(sketch.Points[0]), tuple(sketch.Points[1])
    # The middle, which is what the press held, ends up on z = 0; the segment
    # keeps its length instead of collapsing onto the plane.
    assert abs(first[2] + 20.0) < 1e-6 and abs(second[2] - 20.0) < 1e-6, (first, second)
    assert abs((second[2] - first[2]) - 40.0) < 1e-6, (first, second)
    assert len(sketch.Shape.Edges) == 1, sketch.Shape.Edges

    panel.reject()
    App.closeDocument(document.Name)


def test_a_segment_parallel_to_the_plane_lands_on_it_whole():
    document = App.newDocument("panel_snap_drag_flat")
    sketch = core.create(document)
    core.add_point(sketch, (10, 0, 5))
    core.add_point(sketch, (40, 0, 5))
    core.add_segment(sketch, 0, 1)

    front = FakeFrontView()
    original_view = _GUI.ActiveDocument.ActiveView
    _GUI.ActiveDocument.ActiveView = front
    try:
        panel = taskpanel.SketchTaskPanel(sketch)
        panel.open()
        core.set_snap_mode(sketch, "XY")
        drag(panel, (25, 0, 5), (25, 0, 9))
    finally:
        _GUI.ActiveDocument.ActiveView = original_view
        core.set_snap_mode(sketch, "None")

    first, second = tuple(sketch.Points[0]), tuple(sketch.Points[1])
    assert abs(first[2]) < 1e-6 and abs(second[2]) < 1e-6, (first, second)
    assert abs(first[0] - 10.0) < 1e-6 and abs(second[0] - 40.0) < 1e-6, (first, second)

    panel.reject()
    App.closeDocument(document.Name)


def test_snap_points_does_not_move_a_whole_segment_onto_a_point():
    document = App.newDocument("panel_snap_segment_points")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (40, 0, 0))
    core.add_segment(sketch, 0, 1)
    core.add_point(sketch, (25, 20, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        core.set_snap_mode(sketch, "Points")
        # The cursor ends within a few pixels of the third point, but a segment
        # only translates, so the offset is the plain cursor movement.
        drag(panel, (20, 0, 0), (24, 10, 0))

        first, second = tuple(sketch.Points[0]), tuple(sketch.Points[1])
        assert abs(first[0] - 4.0) < 1e-6 and abs(first[1] - 10.0) < 1e-6, first
        assert abs(second[0] - 44.0) < 1e-6 and abs(second[1] - 10.0) < 1e-6, second
    finally:
        core.set_snap_mode(sketch, "None")
        panel.reject()
        App.closeDocument(document.Name)


def test_the_rubber_band_follows_the_snap():
    document = App.newDocument("panel_snap_band")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        core.set_snap_mode(sketch, "YZ")
        panel._set_tool("line")
        click(panel, (5, 0, 0))
        move_to(panel, (30, 20, 0))

        assert panel._preview[1] is not None, panel._preview
        target = tuple(panel._preview[1])
        assert abs(target[0]) < 1e-6, target  # x = 0 from Snap YZ
        assert abs(target[1] - 20.0) < 1e-6, target
    finally:
        core.set_snap_mode(sketch, "None")
        panel.reject()
        App.closeDocument(document.Name)


def test_the_snap_mode_is_a_saved_property():
    document = App.newDocument("panel_snap_property")
    sketch = core.create(document)
    assert core.snap_mode(sketch) == "None", core.snap_mode(sketch)

    # A sketch written before snapping existed simply lacks the property; it is
    # added on first use, and new sketches start with the toolbar's choice.
    sketch.removeProperty("SnapMode")
    core.SNAP_MODE = "XZ"
    try:
        assert core.snap_mode(sketch) == "XZ", core.snap_mode(sketch)
        fresh = core.create(document, name="AfterSnap")
        assert core.snap_mode(fresh) == "XZ", core.snap_mode(fresh)
    finally:
        core.SNAP_MODE = "None"

    # The choice is stored in the file, not just in this session.
    core.set_snap_mode(sketch, "YZ")
    name = sketch.Name
    path = os.path.join(tempfile.gettempdir(), "sketch3d_snap.FCStd")
    document.saveAs(path)
    App.closeDocument(document.Name)
    reopened = App.openDocument(path)
    try:
        assert core.snap_mode(reopened.getObject(name)) == "YZ", core.snap_mode(
            reopened.getObject(name)
        )
    finally:
        App.closeDocument(reopened.Name)


def test_a_sketch_saved_before_snap_view_gains_the_mode():
    """The old five-value enumeration is refreshed, keeping its choice."""
    document = App.newDocument("panel_snap_old_enum")
    sketch = core.create(document)
    # What a 0.15.3 file carries in its SnapMode property.
    sketch.SnapMode = ["None", "XY", "XZ", "YZ", "Points"]
    sketch.SnapMode = "XZ"
    name = sketch.Name
    path = os.path.join(tempfile.gettempdir(), "sketch3d_snap_view_old.FCStd")
    if os.path.exists(path):
        os.remove(path)
    document.saveAs(path)
    App.closeDocument(document.Name)

    reopened = App.openDocument(path)
    try:
        restored = reopened.getObject(name)
        assert restored is not None
        assert core.snap_mode(restored) == "XZ", core.snap_mode(restored)
        assert core.set_snap_mode(restored, "View") == "View"
        assert core.snap_mode(restored) == "View"
    finally:
        App.closeDocument(reopened.Name)
        if os.path.exists(path):
            os.remove(path)


def test_select_and_constrain():
    document = App.newDocument("panel_constrain")
    sketch = core.create(document)
    # Points far apart on screen: the fake view is a top view, so two points
    # that differ only in Z would pick the same pixel and the test would be
    # checking ambiguity rather than selection.
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (10, 3, 4))
    third = core.add_point(sketch, (30, 10, 9))
    core.add_segment(sketch, first, second)
    core.add_segment(sketch, second, third)

    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()

    click(panel, (0, 0, 0))
    assert panel.selected_points == [first], panel.selected_points
    click(panel, (10, 3, 4), ctrl=True)
    assert panel.selected_points == [first, second], panel.selected_points

    # Ctrl+click toggles a point out of the selection again.
    click(panel, (10, 3, 4), ctrl=True)
    assert panel.selected_points == [first], panel.selected_points
    click(panel, (10, 3, 4), ctrl=True)

    panel._apply_constraint("Coincident")
    assert core.constraints_of(sketch)[0]["type"] == "Coincident"
    assert sketch.SolvedOK, sketch.SolverMessage
    assert tuple(sketch.Points[0]) == tuple(sketch.Points[1]) or math.dist(
        tuple(sketch.Points[0]), tuple(sketch.Points[1])
    ) < 1e-8, [tuple(p) for p in sketch.Points]

    panel._select()
    click(panel, (30, 10, 9))  # one point
    # The sketch plane distance is asked for in a dialog; answer it without a GUI.
    original = QtWidgets.QInputDialog.getDouble
    QtWidgets.QInputDialog.getDouble = staticmethod(
        lambda *args, **kwargs: (0.0, True)
    )
    try:
        panel._apply_constraint("OnPlane")
    finally:
        QtWidgets.QInputDialog.getDouble = original
    assert core.constraints_of(sketch)[1]["type"] == "OnPlane"
    texts = [
        panel.constraint_list.item(index).text()
        for index in range(panel.constraint_list.count())
    ]
    assert "P3 on the sketch plane" in texts, texts
    assert abs(tuple(sketch.Points[third])[2]) < 1e-8, tuple(sketch.Points[third])

    # A single selected point can be moved with the coordinate fields.
    panel._select(points=[third])
    panel.coordinate_fields[0].setValue(42.0)
    assert abs(tuple(sketch.Points[third])[0] - 42.0) < 1e-9, tuple(sketch.Points[third])

    # Removing the constraint works from the list selection.
    panel.constraint_list.setCurrentRow(1)
    panel._remove_constraint()
    assert len(core.constraints_of(sketch)) == 1, core.constraints_of(sketch)

    panel.reject()
    App.closeDocument(document.Name)


def test_point_tool_refuses_an_edge_on_plane():
    document = App.newDocument("panel_point_edge_on")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))

    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()

    # A plane seen edge-on cannot be clicked; the panel must say so instead of
    # placing a point somewhere arbitrary.
    original = _VIEW.getViewDirection
    _VIEW.getViewDirection = lambda: App.Vector(1, 0, 0)
    try:
        panel._set_tool("point")
        click(panel, (0, 40, 0))
        assert len(sketch.Points) == 1, [tuple(p) for p in sketch.Points]
        assert "edge-on" in panel.status.text(), panel.status.text()
    finally:
        _VIEW.getViewDirection = original

    panel.reject()
    App.closeDocument(document.Name)


def test_the_panel_has_no_delete_button_or_delete_tool():
    """Deleting is the Delete key's job; the tool row is for drawing tools."""
    document = App.newDocument("panel_no_delete_tool")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        assert not hasattr(panel, "delete_button")
        assert "delete" not in [tool for _attribute, _label, tool in taskpanel._TOOLS]
        assert "delete" not in taskpanel._INSTRUCTIONS
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_delete_key_removes_the_selected_elements():
    """Selected points and a segment go on Delete, in one undo step.

    The constraints that still have something to hold stay, with their
    references renumbered onto the points that are left; the ones that lost
    their geometry go with it, and the selection is cleared afterwards.
    """
    document = App.newDocument("panel_delete_key")
    document.UndoMode = 1
    sketch = core.create(document)
    core.add_point(sketch, (-40, 0, 0))  # 0, kept
    core.add_point(sketch, (40, 0, 0))  # 1, kept
    core.add_point(sketch, (0, 30, 0))  # 2, deleted
    core.add_point(sketch, (0, -30, 0))  # 3, deleted
    core.add_segment(sketch, 2, 3)  # the segment between them, deleted
    core.add_segment(sketch, 0, 1)
    core.add_constraint(sketch, {"type": "Distance", "refs": [2, 3], "value": 60.0})
    core.add_constraint(sketch, {"type": "Distance", "refs": [0, 1], "value": 80.0})
    core.solve(sketch)

    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(points=[2, 3], segments=[0])
        assert delete_key(panel), "the key was left for FreeCAD"

        assert len(sketch.Points) == 2, [tuple(p) for p in sketch.Points]
        assert core.segments(sketch) == [(0, 1)], core.segments(sketch)
        constraints = core.constraints_of(sketch)
        assert len(constraints) == 1, constraints
        assert constraints[0]["refs"] == [0, 1], constraints[0]
        assert abs(constraints[0]["value"] - 80.0) < 1e-9, constraints[0]
        # The points left are the ones that were not selected, and the kept
        # dimension still holds them at 80 mm.
        assert tuple(sketch.Points[0]) == (-40.0, 0.0, 0.0), tuple(sketch.Points[0])
        assert tuple(sketch.Points[1]) == (40.0, 0.0, 0.0), tuple(sketch.Points[1])
        assert sketch.SolvedOK, sketch.SolverMessage
        # Nothing is selected any more: the next click starts a new selection.
        assert panel.selected_points == [], panel.selected_points
        assert panel.selected_segments == [], panel.selected_segments
        assert "Deleted 3 elements" in panel.status.text(), panel.status.text()

        # One press, one undo step.
        document.undo()
        assert len(sketch.Points) == 4, [tuple(p) for p in sketch.Points]
        assert len(core.segments(sketch)) == 2, core.segments(sketch)
        assert len(core.constraints_of(sketch)) == 2, core.constraints_of(sketch)
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_delete_key_takes_a_selected_arc_and_its_free_points():
    document = App.newDocument("panel_delete_key_arc")
    document.UndoMode = 1
    sketch = core.create(document)
    for point in ((-30, 0, 0), (30, 0, 0), (0, 20, 0)):
        core.add_point(sketch, point)
    core.add_arc(sketch, 0, 1, 2)

    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(arcs=[0])
        assert delete_key(panel), "the key was left for FreeCAD"
        assert core.arcs(sketch) == [], core.arcs(sketch)
        # Nothing else used the arc's three points, so all of them went too.
        assert len(sketch.Points) == 0, [tuple(p) for p in sketch.Points]
        assert "Deleted 4 elements" in panel.status.text(), panel.status.text()
        document.undo()
        assert len(core.arcs(sketch)) == 1, core.arcs(sketch)
        assert len(sketch.Points) == 3, [tuple(p) for p in sketch.Points]

        # A point of the arc takes the arc with it too, and the note counts
        # what really left the sketch, not just what was selected.
        panel._select(points=[0])
        assert delete_key(panel), "the key was left for FreeCAD"
        assert core.arcs(sketch) == [], core.arcs(sketch)
        assert len(sketch.Points) == 2, [tuple(p) for p in sketch.Points]
        assert "Deleted 2 elements" in panel.status.text(), panel.status.text()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_delete_key_takes_a_segment_and_its_selected_end():
    """A point and a segment that used it can be selected together."""
    document = App.newDocument("panel_delete_key_mixed")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (30, 0, 0))
    core.add_point(sketch, (0, 30, 0))
    core.add_segment(sketch, 0, 1)
    core.add_segment(sketch, 0, 2)

    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(points=[1], segments=[0])
        assert delete_key(panel), "the key was left for FreeCAD"
        assert len(sketch.Points) == 2, [tuple(p) for p in sketch.Points]
        # The segment that did not go is renumbered onto the points that stayed.
        assert core.segments(sketch) == [(0, 1)], core.segments(sketch)
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_delete_key_cannot_remove_the_origin():
    document = App.newDocument("panel_delete_key_origin")
    sketch = core.create(document)
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (20, 0, 0))
    core.add_segment(sketch, 0, 1)

    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(origin=True)
        assert delete_key(panel), "the key was left for FreeCAD"
        assert len(sketch.Points) == 2, [tuple(p) for p in sketch.Points]
        assert "origin cannot be deleted" in panel.status.text(), panel.status.text()

        # The origin can be part of a selection that does lose its elements.
        panel._select(points=[1], segments=[0], origin=True)
        assert delete_key(panel), "the key was left for FreeCAD"
        # The segment and its selected end went, and so did the other end,
        # which no remaining geometry used.
        assert len(sketch.Points) == 0, [tuple(p) for p in sketch.Points]
        assert "Deleted 3 elements" in panel.status.text(), panel.status.text()
        assert panel.selected_origin is False, panel.selected_origin
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_delete_key_points_at_the_button_for_a_constraint_row():
    """A constraint row under the focus is removed with the panel's button."""
    document = App.newDocument("panel_delete_key_constraint")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (20, 0, 0))
    core.add_segment(sketch, 0, 1)
    core.add_constraint(sketch, {"type": "Distance", "refs": [0, 1], "value": 20.0})

    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(points=[0])
        panel.constraint_list.setCurrentRow(0)
        assert delete_key(
            panel, watched=panel.constraint_list
        ), "the key was left for FreeCAD"
        assert len(sketch.Points) == 2, [tuple(p) for p in sketch.Points]
        assert len(core.constraints_of(sketch)) == 1, core.constraints_of(sketch)
        assert "Remove selected constraint" in panel.status.text(), panel.status.text()
        # A list refreshed under the focus has no current row, and is still the
        # list the key belongs to.
        panel.constraint_list.setCurrentRow(-1)
        assert delete_key(
            panel, watched=panel.constraint_list
        ), "the key was left for FreeCAD"
        assert len(sketch.Points) == 2, [tuple(p) for p in sketch.Points]
        # The key is the sketch's again as soon as the focus is back on it.
        assert delete_key(panel, watched=panel.form), "the key was left for FreeCAD"
        assert len(sketch.Points) == 1, [tuple(p) for p in sketch.Points]
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_delete_key_with_nothing_selected_still_belongs_to_the_panel():
    """Swallowed all the same: FreeCAD's Delete would take the whole sketch."""
    document = App.newDocument("panel_delete_key_empty")
    sketch = core.create(document)
    core.add_point(sketch, (10, 0, 0))

    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select()
        assert delete_key(panel), "the key was left for FreeCAD"
        assert len(sketch.Points) == 1, [tuple(p) for p in sketch.Points]
        assert "Select a point" in panel.status.text(), panel.status.text()
        # The view's own key route answers the same way.
        panel._on_key({"Key": "DELETE", "State": "DOWN"})
        assert len(sketch.Points) == 1, [tuple(p) for p in sketch.Points]
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_delete_key_is_left_to_a_text_field():
    document = App.newDocument("panel_delete_key_text")
    sketch = core.create(document)
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (20, 0, 0))

    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(points=[0])
        for field in (
            panel.coordinate_fields[0],
            QtWidgets.QPlainTextEdit(),  # FreeCAD's Python console
            QtWidgets.QTextEdit(),  # its report view
        ):
            assert not delete_key(
                panel, watched=field
            ), "the field lost its own Delete"
            assert len(sketch.Points) == 2, [tuple(p) for p in sketch.Points]
            assert panel.selected_points == [0], panel.selected_points
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_delete_key_arrives_from_the_view_as_well():
    """A view key event deletes too, for a build where the filter misses it."""
    document = App.newDocument("panel_delete_key_view")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_segment(sketch, 0, 1)

    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(segments=[0])
        panel._on_key({"Key": "DELETE", "State": "DOWN"})
        assert core.segments(sketch) == [], core.segments(sketch)
        # Nothing else used the segment's ends, so they went with it.
        assert len(sketch.Points) == 0, [tuple(p) for p in sketch.Points]
        assert "Deleted 3 elements" in panel.status.text(), panel.status.text()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_polyline_tool_chains_segments():
    document = App.newDocument("panel_polyline")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()

    panel._set_tool("polyline")
    for point in ((-40, 0, 0), (-20, 20, 0), (0, 0, 0)):
        click(panel, point)

    assert len(sketch.Points) == 3, [tuple(p) for p in sketch.Points]
    assert core.segments(sketch) == [(0, 1), (1, 2)], core.segments(sketch)
    assert panel.chain_last == 2, panel.chain_last

    panel.reject()
    App.closeDocument(document.Name)


def test_line_tool_places_one_segment_per_pair():
    document = App.newDocument("panel_line")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()

    panel._set_tool("line")
    click(panel, (-40, 0, 0))
    click(panel, (0, 0, 0))
    assert core.segments(sketch) == [(0, 1)], core.segments(sketch)
    assert panel.chain_last is None, panel.chain_last

    # The tool stays active, but the next click starts a new segment rather
    # than extending the one just drawn.
    click(panel, (40, 0, 0))
    assert len(core.segments(sketch)) == 1, core.segments(sketch)
    click(panel, (-40, 0, 0))  # snaps to the first point
    assert core.segments(sketch) == [(0, 1), (2, 0)], core.segments(sketch)

    panel.reject()
    App.closeDocument(document.Name)


def test_both_event_callback_flavours_work():
    document = App.newDocument("panel_events")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    # One callback each for mouse, mouse motion and keyboard.
    assert len(_VIEW.callbacks) == 3, _VIEW.callbacks

    panel._set_tool("point")
    click(panel, (-30, 0, 0), form="dict")
    click(panel, (30, 0, 0))
    assert len(sketch.Points) == 2, [tuple(p) for p in sketch.Points]

    # Escape must end the tool whichever flavour the event arrives in.
    panel._on_key({"Key": "ESCAPE", "State": "DOWN"})
    assert panel.tool is None, panel.tool
    panel._set_tool("point")
    panel._on_key(
        type(
            "KeyInfo",
            (),
            {
                "getEvent": lambda self: type(
                    "KeyEvent",
                    (),
                    {
                        "getKey": lambda self: coin.SoKeyboardEvent.ESCAPE,
                        "getState": lambda self: coin.SoKeyboardEvent.DOWN,
                    },
                )()
            },
        )()
    )
    assert panel.tool is None, panel.tool

    panel.reject()
    assert _VIEW.callbacks == [], _VIEW.callbacks
    App.closeDocument(document.Name)


def test_drawing_previews_the_next_segment():
    """A polyline follows the cursor while it is being drawn, as in 2D."""
    document = App.newDocument("panel_preview")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    redraws = _VIEW.redraws

    panel._set_tool("polyline")
    click(panel, (-40, 0, 0), form="dict")
    assert panel.chain_last == 0, panel.chain_last
    # Placing a point ends the preview: nothing is being drawn until the cursor
    # moves again.
    assert panel._preview == (None, None, None, None), panel._preview

    panel._on_move({"Position": screen_of((20, 10, 0))})
    start, position, middle, circle = panel._preview
    assert middle is None and circle is None, (middle, circle)
    assert start == 0, start
    assert position is not None, position
    assert abs(position[0] - 20.0) < 1.0, position
    assert abs(position[1] - 10.0) < 1.0, position
    assert _VIEW.redraws > redraws, (_VIEW.redraws, redraws)

    # The same move again repaints nothing.
    before = _VIEW.redraws
    panel._on_move({"Position": screen_of((20, 10, 0))})
    assert _VIEW.redraws == before, (_VIEW.redraws, before)

    # Placing the next point clears it again, and so does ending the tool.
    click(panel, (20, 10, 0), form="dict")
    assert panel._preview == (None, None, None, None), panel._preview
    panel._on_move({"Position": screen_of((30, 20, 0))})
    assert panel._preview[0] is not None, panel._preview
    panel._end_tool()
    assert panel._preview == (None, None, None, None), panel._preview

    # With no tool running a move draws no rubber band.
    panel._on_move({"Position": screen_of((30, 20, 0))})
    assert panel._preview == (None, None, None, None), panel._preview

    panel.reject()
    App.closeDocument(document.Name)


def test_right_click_ends_the_tool():
    """A right click ends the tool and drops the point it had placed."""
    document = App.newDocument("panel_right_click")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()

    panel._set_tool("polyline")
    click(panel, (-40, 0, 0), form="dict")
    assert panel.chain_last is not None, panel.chain_last
    assert len(sketch.Points) == 1, [tuple(p) for p in sketch.Points]

    # FreeCAD maps the right button to Coin's BUTTON2 (the middle one is
    # BUTTON3).  Half-placed chain: the right click ends it and takes the
    # point it placed back with it.
    panel._on_mouse(
        {"Button": "BUTTON2", "State": "DOWN", "Position": screen_of((30, 0, 0))}
    )
    assert panel.tool is None, panel.tool
    assert panel.chain_last is None, panel.chain_last
    assert len(sketch.Points) == 0, [tuple(p) for p in sketch.Points]

    # Its release is kept from FreeCAD too: that is the event its context menu
    # would open on, and the click was a way out of the chain, not a menu.
    release = FakeInfo(
        screen_of((30, 0, 0)), state="UP", button=coin.SoMouseButtonEvent.BUTTON2
    )
    panel._on_mouse(release)
    assert release.handled

    # The other event flavour has to end it too.
    panel._set_tool("line")
    panel._on_mouse(
        FakeInfo(
            screen_of((30, 0, 0)),
            button=coin.SoMouseButtonEvent.BUTTON2,
        )
    )
    assert panel.tool is None, panel.tool

    # With no tool running a right click is FreeCAD's, to open its menu.
    menu = FakeInfo(screen_of((30, 0, 0)), button=coin.SoMouseButtonEvent.BUTTON2)
    panel._on_mouse(menu)
    assert not menu.handled
    assert panel.tool is None, panel.tool

    panel.reject()
    App.closeDocument(document.Name)


def test_a_cancelled_tool_drops_the_points_it_placed():
    """Ending a tool before its element is finished leaves no orphan point."""
    document = App.newDocument("panel_cancel_points")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        # Line: the first click places its start at once.  A right click is
        # the way out, and the left click after it must not add a point.
        panel._set_tool("line")
        click(panel, (-40, 0, 0))
        assert len(sketch.Points) == 1, [tuple(p) for p in sketch.Points]
        panel._on_mouse(
            {"Button": "BUTTON2", "State": "DOWN", "Position": screen_of((30, 0, 0))}
        )
        assert panel.tool is None, panel.tool
        press(panel, (40, 0, 0))
        release(panel, (40, 0, 0))
        assert len(sketch.Points) == 0, [tuple(p) for p in sketch.Points]

        # Circle: the centre is the half-drawn element.
        panel._set_tool("circle")
        click(panel, (-20, 0, 0))
        assert len(sketch.Points) == 1, [tuple(p) for p in sketch.Points]
        panel._on_key({"Key": "ESCAPE", "State": "DOWN"})
        assert panel.tool is None, panel.tool
        assert len(sketch.Points) == 0, [tuple(p) for p in sketch.Points]

        # Arc: both ends are placed before the third point makes the arc.
        panel._set_tool("arc")
        click(panel, (-30, 0, 0))
        click(panel, (0, 0, 0))
        assert len(sketch.Points) == 2, [tuple(p) for p in sketch.Points]
        panel._end_tool()
        assert len(sketch.Points) == 0, [tuple(p) for p in sketch.Points]

        # Circle 3P: the first two rim points wait for the third.
        panel._set_tool("circle3")
        click(panel, (0, 0, 0))
        click(panel, (20, 0, 0))
        assert len(sketch.Points) == 2, [tuple(p) for p in sketch.Points]
        panel._end_tool()
        assert len(sketch.Points) == 0, [tuple(p) for p in sketch.Points]

        # Circle with Fix plane on: the centre and rim wait for the plane point.
        set_circle_fix_plane(panel)
        click(panel, (0, 0, 0))
        click(panel, (20, 0, 0))
        assert len(sketch.Points) == 2, [tuple(p) for p in sketch.Points]
        panel._end_tool()
        assert len(sketch.Points) == 0, [tuple(p) for p in sketch.Points]
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_cancelled_tool_keeps_reused_and_used_points():
    """A point the tool reused, and a finished element's points, stay."""
    document = App.newDocument("panel_cancel_reuse")
    sketch = core.create(document)
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (30, 0, 0))
    core.add_segment(sketch, 0, 1)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        # Line: the first click snaps to an existing point, the second places
        # a new one and finishes the segment, so both stay.
        panel._set_tool("line")
        click(panel, (30, 0, 0))
        click(panel, (50, 0, 0))
        assert core.segments(sketch) == [(0, 1), (1, 2)], core.segments(sketch)
        panel._end_tool()
        assert len(sketch.Points) == 3, [tuple(p) for p in sketch.Points]
        assert core.segments(sketch) == [(0, 1), (1, 2)], core.segments(sketch)

        # Polyline: cancel after a first click on an existing point.  The
        # point was not the tool's, so it stays.
        panel._set_tool("polyline")
        click(panel, (50, 0, 0))
        panel._end_tool()
        assert len(sketch.Points) == 3, [tuple(p) for p in sketch.Points]

        # Polyline: cancel after one segment.  Its endpoint is used, so it
        # stays too.
        panel._set_tool("polyline")
        click(panel, (50, 0, 0))
        click(panel, (70, 0, 0))
        panel._end_tool()
        assert len(sketch.Points) == 4, [tuple(p) for p in sketch.Points]
        assert core.segments(sketch) == [
            (0, 1),
            (1, 2),
            (2, 3),
        ], core.segments(sketch)

        # Line and Polyline hand the chain on to each other; switching to
        # another tool drops the half-drawn element.
        panel._set_tool("line")
        click(panel, (90, 0, 0))
        assert len(sketch.Points) == 5, [tuple(p) for p in sketch.Points]
        panel._set_tool("polyline")
        assert len(sketch.Points) == 5, [tuple(p) for p in sketch.Points]
        panel._set_tool("circle")
        assert len(sketch.Points) == 4, [tuple(p) for p in sketch.Points]
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_panel_auto_removes_redundants_and_says_so():
    document = App.newDocument("panel_redundant")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (10, 0, 0))
    core.add_constraint(sketch, {"type": "Lock", "refs": [first], "value": [0, 0, 0]})
    core.add_constraint(sketch, {"type": "Lock", "refs": [second], "value": [10, 0, 0]})
    assert core.solve(sketch)["ok"]
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original = QtWidgets.QInputDialog.getDouble
    try:
        assert not panel.redundant_button.isChecked()
        panel.redundant_button.setChecked(True)
        assert core.auto_remove_redundants(sketch)

        panel._select(points=[first, second])
        QtWidgets.QInputDialog.getDouble = staticmethod(
            lambda *args, **kwargs: (10.0, True)
        )
        panel._apply_constraint("Distance")
        rows = core.constraints_of(sketch)
        assert len(rows) == 2, rows
        assert panel.constraint_list.count() == 2, panel.constraint_list.count()
        assert "redundant constraint was removed" in panel.status.text().lower(), (
            panel.status.text()
        )
        assert panel.redundant_button.isChecked()

        # Off again, the next duplicate is kept.
        panel.redundant_button.setChecked(False)
        assert not core.auto_remove_redundants(sketch)
        panel._apply_constraint("Distance")
        assert len(core.constraints_of(sketch)) == 3, core.constraints_of(sketch)
    finally:
        QtWidgets.QInputDialog.getDouble = original
        panel.reject()
        App.closeDocument(document.Name)


def test_cancelling_keeps_a_point_the_user_constrained():
    """A constraint on the point holds it through a cancel."""
    document = App.newDocument("panel_cancel_locked")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._set_tool("line")
        click(panel, (-20, 0, 0))
        assert len(sketch.Points) == 1, [tuple(p) for p in sketch.Points]
        panel._apply_constraint("Lock")
        assert len(core.constraints_of(sketch)) == 1, core.constraints_of(sketch)

        panel._end_tool()
        assert len(sketch.Points) == 1, [tuple(p) for p in sketch.Points]
        assert len(core.constraints_of(sketch)) == 1, core.constraints_of(sketch)
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_delete_key_drops_a_half_drawn_element_after_an_index_shift():
    """Deleting an earlier point resets the tool, and its draft goes too."""
    document = App.newDocument("panel_delete_draft")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._set_tool("line")
        click(panel, (20, 0, 0))
        assert len(sketch.Points) == 2, [tuple(p) for p in sketch.Points]

        # Select the older point and delete it: the draft point shifts down.
        panel._select(points=[0])
        assert delete_key(panel)
        assert len(sketch.Points) == 0, [tuple(p) for p in sketch.Points]
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_right_click_that_ends_a_tool_closes_its_menu():
    """A real menu is closed after the release, as FreeCAD opens it there."""
    document = App.newDocument("panel_right_click_menu")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    menu = QtWidgets.QMenu()
    try:
        panel._set_tool("polyline")
        click(panel, (0, 0, 0))
        press = FakeInfo(
            screen_of((30, 0, 0)), button=coin.SoMouseButtonEvent.BUTTON2
        )
        panel._on_mouse(press)
        assert panel.tool is None, panel.tool

        # FreeCAD opens its menu on the release; the panel closes it from the
        # event loop, after this release has been handled.
        menu.setWindowFlag(QtCore.Qt.WindowType.Popup, True)
        menu.show()
        _app.processEvents()
        assert menu.isVisible(), "the menu must be up for this test"
        assert _app.activePopupWidget() is menu, "the menu must be the popup"
        release = FakeInfo(
            screen_of((30, 0, 0)),
            state="UP",
            button=coin.SoMouseButtonEvent.BUTTON2,
        )
        panel._on_mouse(release)
        assert release.handled
        _app.processEvents()
        assert not menu.isVisible(), "the menu must not cover the view"
    finally:
        menu.close()
        menu.deleteLater()
        panel.reject()
        App.closeDocument(document.Name)


def test_the_middle_button_leaves_the_polyline_running():
    """The orbit button is FreeCAD's: it never ends the chain."""
    document = App.newDocument("panel_middle_orbit")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._set_tool("polyline")
        click(panel, (0, 0, 0))
        assert panel.tool == "polyline", panel.tool
        assert panel.chain_last == 0, panel.chain_last

        # The middle button is Coin's BUTTON3.  Both its events must reach
        # FreeCAD untouched, so the view can be orbited mid-chain.
        down = FakeInfo(
            screen_of((10, 10, 0)), button=coin.SoMouseButtonEvent.BUTTON3
        )
        panel._on_mouse(down)
        up = FakeInfo(
            screen_of((10, 10, 0)),
            state="UP",
            button=coin.SoMouseButtonEvent.BUTTON3,
        )
        panel._on_mouse(up)
        assert not down.handled, "the orbit press must reach FreeCAD"
        assert not up.handled, "the orbit release must reach FreeCAD"
        assert panel.tool == "polyline", panel.tool
        assert panel.chain_last == 0, panel.chain_last

        # The chain still continues after the orbit.
        click(panel, (30, 0, 0))
        assert len(sketch.Points) == 2, [tuple(p) for p in sketch.Points]
        assert panel.tool == "polyline", panel.tool
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_drag_in_top_view_keeps_z():
    document = App.newDocument("panel_drag_top")
    sketch = core.create(document)
    core.add_point(sketch, (10, 0, 3))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()

    drag(panel, (10, 0, 3), (30, 10, 3))

    point = tuple(sketch.Points[0])
    assert abs(point[0] - 30.0) < 1e-6, point
    assert abs(point[1] - 10.0) < 1e-6, point
    assert abs(point[2] - 3.0) < 1e-6, point  # a top view cannot change Z

    panel.reject()
    App.closeDocument(document.Name)


def test_drag_in_front_view_changes_z():
    document = App.newDocument("panel_drag_front")
    sketch = core.create(document)
    first = core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (10, 0, 5))
    core.add_segment(sketch, first, first + 1)

    front = FakeFrontView()
    original_view = _GUI.ActiveDocument.ActiveView
    _GUI.ActiveDocument.ActiveView = front
    try:
        panel = taskpanel.SketchTaskPanel(sketch)
        panel.open()
        drag(panel, (10, 0, 0), (10, 0, 20))
    finally:
        _GUI.ActiveDocument.ActiveView = original_view

    point = tuple(sketch.Points[0])
    assert abs(point[0] - 10.0) < 1e-6, point
    assert abs(point[1]) < 1e-6, point
    assert abs(point[2] - 20.0) < 1e-6, point  # the drag plane faces the camera
    assert len(sketch.Shape.Edges) == 1

    panel.reject()
    App.closeDocument(document.Name)


def test_drag_previews_live_before_release():
    document = App.newDocument("panel_drag_live")
    sketch = core.create(document)
    first = core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (10, 0, 5))
    core.add_segment(sketch, first, first + 1)

    front = FakeFrontView()
    original_view = _GUI.ActiveDocument.ActiveView
    _GUI.ActiveDocument.ActiveView = front
    try:
        panel = taskpanel.SketchTaskPanel(sketch)
        panel.open()
        press(panel, (10, 0, 0))
        move_to(panel, (10, 0, 0))
        move_to(panel, (10, 0, 20))

        # Everything below happens with the button still held down.
        assert abs(tuple(sketch.Points[0])[2] - 20.0) < 1e-6, tuple(sketch.Points[0])
        # The view itself must be asked to repaint: ``view.redraw()`` is the only
        # call that makes FreeCAD's 3D view paint, while the coin render
        # manager's scheduleRedraw()/render() produce no paint event at all.
        assert front.redraws >= 1, front.redraws
        assert abs(panel.coordinate_fields[2].value() - 20.0) < 1e-6, (
            panel.coordinate_fields[2].value()
        )

        release(panel, (10, 0, 20))
        assert abs(tuple(sketch.Points[0])[2] - 20.0) < 1e-6, tuple(sketch.Points[0])
    finally:
        _GUI.ActiveDocument.ActiveView = original_view

    panel.reject()
    App.closeDocument(document.Name)


def test_redraw_falls_back_when_there_is_no_render_manager():
    class BareView(FakeView):
        def getViewer(self):
            raise RuntimeError("this build exposes no viewer")

    document = App.newDocument("panel_redraw_fallback")
    sketch = core.create(document)
    core.add_point(sketch, (10, 0, 0))

    bare = BareView()
    original_view = _GUI.ActiveDocument.ActiveView
    _GUI.ActiveDocument.ActiveView = bare
    try:
        panel = taskpanel.SketchTaskPanel(sketch)
        panel.open()
        assert panel._render_manager is None
        drag(panel, (10, 0, 0), (30, 10, 0))
    finally:
        _GUI.ActiveDocument.ActiveView = original_view

    assert bare.redraws >= 1, bare.redraws
    assert abs(tuple(sketch.Points[0])[0] - 30.0) < 1e-6, tuple(sketch.Points[0])

    panel.reject()
    App.closeDocument(document.Name)


def test_drag_solves_constraints_live():
    document = App.newDocument("panel_drag_live_solve")
    sketch = core.create(document)
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (30, 0, 0))
    core.add_constraint(sketch, {"type": "AlignZ", "refs": [0, 1]})

    front = FakeFrontView()
    original_view = _GUI.ActiveDocument.ActiveView
    _GUI.ActiveDocument.ActiveView = front
    try:
        panel = taskpanel.SketchTaskPanel(sketch)
        panel.open()
        press(panel, (10, 0, 0))
        move_to(panel, (10, 0, 0))
        move_to(panel, (10, 0, 20))

        z0 = tuple(sketch.Points[0])[2]
        z1 = tuple(sketch.Points[1])[2]
        # AlignZ holds during the drag, so the geometry bends with the cursor
        # instead of only snapping into a valid shape on release.
        assert abs(z0 - z1) < 1e-6, (z0, z1)
        assert abs(z1 - 20.0) > 1.0, z1

        release(panel, (10, 0, 20))
        assert abs(tuple(sketch.Points[0])[2] - tuple(sketch.Points[1])[2]) < 1e-6
    finally:
        _GUI.ActiveDocument.ActiveView = original_view

    panel.reject()
    App.closeDocument(document.Name)


def test_drag_is_pulled_back_by_constraints():
    document = App.newDocument("panel_drag_locked")
    sketch = core.create(document)
    core.add_point(sketch, (10, 0, 0))
    core.add_constraint(sketch, {"type": "Lock", "refs": [0], "value": [10.0, 0.0, 0.0]})
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()

    drag(panel, (10, 0, 0), (40, 25, 0))

    point = tuple(sketch.Points[0])
    assert abs(point[0] - 10.0) < 1e-6, point
    assert abs(point[1]) < 1e-6, point
    assert "constraints" in panel.status.text(), panel.status.text()

    panel.reject()
    App.closeDocument(document.Name)


def test_a_locked_point_does_not_jump_while_it_is_dragged():
    """Nothing is painted that the solver rejects: the point stays still."""
    document = App.newDocument("panel_drag_locked_hold")
    sketch = core.create(document)
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (50, 0, 0))  # free, so the sketch is not fully fixed
    core.add_constraint(sketch, {"type": "Lock", "refs": [0], "value": [10.0, 0.0, 0.0]})
    core.solve(sketch, recompute=True)
    assert not sketch.FullyConstrained
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        press(panel, (10, 0, 0))
        applied = panel._drag["updates"]
        for spot in ((20, 10, 0), (30, 20, 0), (40, 30, 0)):
            # Wait out the live-solve interval, so each of these moves is one
            # that the panel really applies and paints.
            taskpanel.time.sleep(0.06)
            move_to(panel, spot)
            point = tuple(sketch.Points[0])
            assert abs(point[0] - 10.0) < 1e-6, (spot, point)
            assert abs(point[1]) < 1e-6, (spot, point)
            # The move was applied and solved, not skipped: the point was written
            # towards the cursor and the solve put it straight back, all before
            # the view was asked to repaint.
            assert panel._drag["updates"] > applied, (spot, panel._drag["updates"])
            applied = panel._drag["updates"]
        release(panel, (40, 30, 0))
        point = tuple(sketch.Points[0])
        assert abs(point[0] - 10.0) < 1e-6, point
        assert abs(point[1]) < 1e-6, point
        assert "constraints" in panel.status.text(), panel.status.text()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_drag_that_cannot_be_solved_leaves_the_point_where_it_was():
    """A conflicting row must not let a drag leave a shape the solver rejects."""
    document = App.newDocument("panel_drag_conflict_keep")
    sketch = core.create(document)
    first = core.add_point(sketch, (10, 0, 0))
    second = core.add_point(sketch, (50, 0, 0))
    core.add_constraint(
        sketch, {"type": "Lock", "refs": [first], "value": [10.0, 0.0, 0.0]}
    )
    core.add_constraint(
        sketch, {"type": "Lock", "refs": [second], "value": [50.0, 0.0, 0.0]}
    )
    # Two locks hold the points 40 mm apart, so this row cannot hold at all.
    core.add_constraint(
        sketch, {"type": "Distance", "refs": [first, second], "value": 10.0}
    )
    core.solve(sketch, recompute=True)
    assert not sketch.SolvedOK, sketch.SolverMessage
    # The failed solve leaves its best fit; the drag must not move that further.
    before = [tuple(float(c) for c in point) for point in sketch.Points]

    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        start = before[first]
        target = (start[0] + 30.0, start[1] + 25.0, 0.0)
        press(panel, start)
        assert panel._drag is not None, "a press on the point must start its drag"
        move_to(panel, start)
        move_to(panel, target)
        assert panel._drag is not None, panel._drag
        assert panel._drag.get("refused"), panel._drag
        release(panel, target)
        for index in (first, second):
            point = tuple(sketch.Points[index])
            for axis in range(3):
                assert abs(point[axis] - before[index][axis]) < 1e-6, (
                    index,
                    point,
                    before[index],
                )
        # The row at fault is still named, so the user can remove it.
        assert "over-constrained" in sketch.SolverMessage, sketch.SolverMessage
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_fully_constrained_sketch_does_not_move_while_dragged():
    """A fully constrained sketch stays still for the whole drag."""
    document = App.newDocument("panel_drag_fully_constrained")
    sketch = core.create(document)
    core.add_point(sketch, (10, 0, 0))
    core.add_constraint(sketch, {"type": "Lock", "refs": [0], "value": [10.0, 0.0, 0.0]})
    core.solve(sketch, recompute=True)
    assert sketch.FullyConstrained
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        press(panel, (10, 0, 0))
        move_to(panel, (25, 10, 0))
        point = tuple(sketch.Points[0])
        assert abs(point[0] - 10.0) < 1e-6, point
        assert abs(point[1]) < 1e-6, point
        move_to(panel, (40, 30, 0))
        point = tuple(sketch.Points[0])
        assert abs(point[0] - 10.0) < 1e-6, point
        assert abs(point[1]) < 1e-6, point
        release(panel, (40, 30, 0))
        point = tuple(sketch.Points[0])
        assert abs(point[0] - 10.0) < 1e-6, point
        assert abs(point[1]) < 1e-6, point
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_point_pinned_by_a_constraint_does_not_jump_while_dragged():
    """A Coincident holds a point still, though it is no Lock."""
    document = App.newDocument("panel_drag_coincident_hold")
    sketch = core.create(document)
    anchored = core.add_point(sketch, (10, 0, 0))
    held = core.add_point(sketch, (25, 15, 0))
    core.add_point(sketch, (60, 0, 0))  # free, so the sketch is not fully fixed
    core.add_constraint(
        sketch, {"type": "Lock", "refs": [anchored], "value": [10.0, 0.0, 0.0]}
    )
    core.add_constraint(sketch, {"type": "Coincident", "refs": [held, anchored]})
    core.solve(sketch, recompute=True)
    assert not sketch.FullyConstrained
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        press(panel, (10, 0, 0))
        applied = panel._drag["updates"]
        for spot in ((25, 10, 0), (40, 25, 0)):
            taskpanel.time.sleep(0.06)
            move_to(panel, spot)
            for index in (anchored, held):
                point = tuple(sketch.Points[index])
                assert abs(point[0] - 10.0) < 1e-6, (index, spot, point)
                assert abs(point[1]) < 1e-6, (index, spot, point)
            assert panel._drag["updates"] > applied, (spot, panel._drag["updates"])
            applied = panel._drag["updates"]
        release(panel, (40, 25, 0))
        for index in (anchored, held):
            point = tuple(sketch.Points[index])
            assert abs(point[0] - 10.0) < 1e-6, (index, point)
            assert abs(point[1]) < 1e-6, (index, point)
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_locked_circle_does_not_jump_while_dragged():
    """Dragging the curve of a fully locked circle leaves both points in place."""
    document = App.newDocument("panel_drag_locked_circle")
    sketch = core.create(document)
    centre = core.add_point(sketch, (0, 0, 0))
    rim = core.add_point(sketch, (20, 0, 0))
    core.add_circle(sketch, centre, rim, (0, 0, 1))
    core.add_constraint(
        sketch,
        {
            "type": "Lock",
            "refs": [centre, rim],
            "value": [0.0, 0.0, 0.0, 20.0, 0.0, 0.0],
        },
    )
    core.add_point(sketch, (60, 30, 0))  # free, so the sketch is not fully fixed
    core.solve(sketch, recompute=True)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        press(panel, (20.0 * math.cos(math.pi / 4), 20.0 * math.sin(math.pi / 4), 0))
        assert panel._drag is not None, "a press on the circle must start its drag"
        applied = panel._drag["updates"]
        for spot in ((30, 20, 0), (40, 30, 0)):
            taskpanel.time.sleep(0.06)
            move_to(panel, spot)
            for index in (centre, rim):
                point = tuple(sketch.Points[index])
                expected = 0.0 if index == centre else 20.0
                assert abs(point[0] - expected) < 1e-6, (index, spot, point)
                assert abs(point[1]) < 1e-6, (index, spot, point)
            assert panel._drag["updates"] > applied, (spot, panel._drag["updates"])
            applied = panel._drag["updates"]
        release(panel, (40, 30, 0))
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_locked_arc_does_not_jump_while_dragged():
    """Dragging the curve of a fully locked arc leaves its three points in place."""
    document = App.newDocument("panel_drag_locked_arc")
    sketch = core.create(document)
    first = core.add_point(sketch, (-20, 0, 0))
    middle = core.add_point(sketch, (0, 20, 0))
    last = core.add_point(sketch, (20, 0, 0))
    core.add_arc(sketch, first, middle, last)
    core.add_constraint(
        sketch,
        {
            "type": "Lock",
            "refs": [first, middle, last],
            "value": [-20.0, 0.0, 0.0, 0.0, 20.0, 0.0, 20.0, 0.0, 0.0],
        },
    )
    core.add_point(sketch, (60, 30, 0))  # free, so the sketch is not fully fixed
    core.solve(sketch, recompute=True)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        press(panel, (20.0 * math.cos(math.pi / 4), 20.0 * math.sin(math.pi / 4), 0))
        assert panel._drag is not None, "a press on the arc must start its drag"
        applied = panel._drag["updates"]
        for spot in ((30, 20, 0), (40, 30, 0)):
            taskpanel.time.sleep(0.06)
            move_to(panel, spot)
            for index, origin in (
                (first, (-20.0, 0.0, 0.0)),
                (middle, (0.0, 20.0, 0.0)),
                (last, (20.0, 0.0, 0.0)),
            ):
                point = tuple(sketch.Points[index])
                for axis in range(3):
                    assert abs(point[axis] - origin[axis]) < 1e-6, (
                        index,
                        spot,
                        point,
                    )
            assert panel._drag["updates"] > applied, (spot, panel._drag["updates"])
            applied = panel._drag["updates"]
        release(panel, (40, 30, 0))
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_every_repaint_of_a_locked_drag_shows_the_solved_point():
    """The repaint happens after the solve; that order is the whole fix."""
    document = App.newDocument("panel_drag_repaint_order")
    sketch = core.create(document)
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (50, 0, 0))
    core.add_constraint(sketch, {"type": "Lock", "refs": [0], "value": [10.0, 0.0, 0.0]})
    core.solve(sketch, recompute=True)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    seen = []
    original = panel._redraw

    def recorded(*args, **kwargs):
        # What the view is about to paint: the object's points at this moment.
        seen.append(tuple(sketch.Points[0]))
        return original(*args, **kwargs)

    panel._redraw = recorded
    try:
        press(panel, (10, 0, 0))
        for spot in ((25, 10, 0), (40, 30, 0)):
            taskpanel.time.sleep(0.06)
            move_to(panel, spot)
        assert seen, "the drag must ask the view to repaint"
        for position in seen:
            assert abs(position[0] - 10.0) < 1e-6, seen
            assert abs(position[1]) < 1e-6, seen
    finally:
        panel._redraw = original
        release(panel, (40, 30, 0))
        panel.reject()
        App.closeDocument(document.Name)


def test_a_drag_the_constraints_hold_still_leaves_no_undo_step():
    """An undo step that would put back the same positions is not made."""
    document = App.newDocument("panel_drag_still_undo")
    document.UndoMode = 1
    sketch = core.create(document)
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (50, 0, 0))
    core.add_constraint(sketch, {"type": "Lock", "refs": [0], "value": [10.0, 0.0, 0.0]})
    core.solve(sketch, recompute=True)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        before = document.UndoCount
        drag(panel, (10, 0, 0), (40, 30, 0))
        assert document.UndoCount == before, (before, document.UndoCount)
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_origin_can_be_selected_and_constrained():
    """The sketch origin is selectable and usable in constraints, as in 2D."""
    document = App.newDocument("panel_origin")
    sketch = core.create(document)
    index = core.add_point(sketch, (25, 0, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()

    click(panel, (0, 0, 0))
    assert panel.selected_origin, "a click on the origin must select it"
    assert panel.selected_points == [], panel.selected_points
    # The hint names the buttons by the labels they show.
    assert "Distance/Length" in panel.status.text(), panel.status.text()

    click(panel, (25, 0, 0), ctrl=True)
    assert panel.selected_points == [index], panel.selected_points
    assert panel.selected_origin, "ctrl+click keeps the origin selected"

    panel._apply_constraint("Coincident")
    constraint = core.constraints_of(sketch)[-1]
    assert constraint["refs"] == [index, core.ORIGIN], constraint
    assert tuple(sketch.Points[index]) == (0.0, 0.0, 0.0), tuple(sketch.Points[index])
    assert "Origin" in core.constraint_text(constraint, sketch), core.constraint_text(
        constraint, sketch
    )

    panel.reject()
    App.closeDocument(document.Name)


def test_the_origin_cannot_be_dragged():
    document = App.newDocument("panel_origin_drag")
    sketch = core.create(document)
    index = core.add_point(sketch, (25, 0, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()

    press(panel, (0, 0, 0))
    assert panel.selected_origin, panel.selected_origin
    assert panel._drag is None, "the origin is fixed and must not start a drag"

    move_to(panel, (0, 10, 0))
    release(panel, (0, 10, 0))
    assert tuple(sketch.Points[index]) == (25.0, 0.0, 0.0), tuple(sketch.Points[index])

    panel.reject()
    App.closeDocument(document.Name)


def test_drag_on_a_segment_moves_both_ends():
    """Click-dragging a line moves it in place, the way the 2D sketcher does."""
    document = App.newDocument("panel_drag_segment")
    sketch = core.create(document)
    # Away from the origin: the origin is a selectable point and a press on it
    # selects it instead of the segment behind it.
    first = core.add_point(sketch, (-30, 20, 0))
    second = core.add_point(sketch, (30, 20, 0))
    core.add_segment(sketch, first, second)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()

    press(panel, (0, 20, 0))
    assert panel.selected_segments == [0], panel.selected_segments
    assert panel.selected_points == [], panel.selected_points
    assert not panel.selected_origin, "the press was not on the origin"
    move_to(panel, (0, 20, 0))
    move_to(panel, (0, 32, 0))

    # Both ends followed the cursor, so the segment kept its length.
    start = tuple(sketch.Points[first])
    end = tuple(sketch.Points[second])
    assert abs(start[1] - 32.0) < 1e-6, start
    assert abs(end[1] - 32.0) < 1e-6, end
    assert abs(start[0] + 30.0) < 1e-6 and abs(end[0] - 30.0) < 1e-6, (start, end)

    release(panel, (0, 32, 0))
    assert abs(tuple(sketch.Points[second])[1] - 32.0) < 1e-6, tuple(sketch.Points[second])

    panel.reject()
    App.closeDocument(document.Name)


def assert_together(sketch, origins, offset):
    """Every point is at its origin plus *offset*, and so the set moved as one."""
    for index, origin in enumerate(origins):
        point = tuple(sketch.Points[index])
        for axis in range(3):
            assert abs(point[axis] - (origin[axis] + offset[axis])) < 1e-6, (
                index,
                point,
            )


def test_a_multi_selection_drags_as_one():
    """Several selected elements follow the cursor together, rigidly."""
    document = App.newDocument("panel_drag_selection")
    sketch = core.create(document)
    # Sixty units long, so a press on the middle is clear of both ends, and away
    # from the origin, which selects itself instead.
    origins = [(-60, -30, 0), (0, -30, 0), (20, 40, 0), (80, 40, 0)]
    for position in origins:
        core.add_point(sketch, position)
    core.add_segment(sketch, 0, 1)
    core.add_segment(sketch, 2, 3)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        click(panel, (-30, -30, 0), ctrl=True)
        click(panel, (50, 40, 0), ctrl=True)
        assert panel.selected_segments == [0, 1], panel.selected_segments

        press(panel, (-30, -30, 0))
        move_to(panel, (-30, -30, 0))
        move_to(panel, (-18, -18, 0))
        release(panel, (-18, -18, 0))
        assert_together(sketch, origins, (12, 12, 0))

        # The selection survives, and an end point grabs it just as a middle
        # does; both lines keep their own direction and length.
        assert panel.selected_segments == [0, 1], panel.selected_segments
        press(panel, (-48, -18, 0))
        move_to(panel, (-48, -18, 0))
        move_to(panel, (-48, -8, 0))
        release(panel, (-48, -8, 0))
        assert_together(sketch, origins, (12, 22, 0))

        # A press that does not travel is still just a selection.
        press(panel, (-18, -8, 0))
        release(panel, (-18, -8, 0))
        assert panel.selected_segments == [0, 1], panel.selected_segments
        assert_together(sketch, origins, (12, 22, 0))
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_big_selection_drags_in_one_assignment():
    """A large selection moves rigidly, and its points are written at once."""
    document = App.newDocument("panel_drag_selection_big")
    sketch = core.create(document)
    # Forty 40-long segments on a grid, so every middle is 20 from its own ends
    # and 25 from the next column's: clear of the point tolerance.
    origins = []
    for row in range(8):
        for column in range(5):
            x = column * 50 - 100
            y = row * 20 - 60
            origins.append((x, y, 0))
            origins.append((x + 40, y, 0))
    for position in origins:
        core.add_point(sketch, position)
    for index in range(40):
        core.add_segment(sketch, 2 * index, 2 * index + 1)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()

    written = []
    original = taskpanel.core.set_points

    def counted(obj, positions):
        written.append(len(positions))
        return original(obj, positions)

    taskpanel.core.set_points = counted
    try:
        panel._select(segments=list(range(40)))
        drag(panel, (-80, -60, 0), (-70, -55, 0))
        assert_together(sketch, origins, (10, 5, 0))
        # Every mouse movement writes all 80 points in a single assignment.
        assert written, written
        assert all(count == 80 for count in written), written
    finally:
        taskpanel.core.set_points = original
        panel.reject()
        App.closeDocument(document.Name)


def test_escape_puts_a_selection_drag_back():
    """Escape cancels the whole drag, even with undo disabled."""
    document = App.newDocument("panel_drag_selection_escape")
    sketch = core.create(document)
    origins = [(-60, -30, 0), (0, -30, 0), (20, 40, 0), (80, 40, 0)]
    for position in origins:
        core.add_point(sketch, position)
    core.add_segment(sketch, 0, 1)
    core.add_segment(sketch, 2, 3)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(segments=[0, 1])
        press(panel, (-30, -30, 0))
        move_to(panel, (-30, -30, 0))
        move_to(panel, (-18, -18, 0))
        moved = tuple(sketch.Points[0])
        assert abs(moved[0] + 60.0) > 1.0, moved  # the drag is live

        panel._on_key({"Key": "ESCAPE", "State": "DOWN"})
        document.recompute()
        assert_together(sketch, origins, (0, 0, 0))
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_mixed_selection_moves_as_one():
    """A segment and a loose point selected together move together."""
    document = App.newDocument("panel_drag_mixed")
    sketch = core.create(document)
    origins = [(-60, -30, 0), (0, -30, 0), (40, 40, 0)]
    for position in origins:
        core.add_point(sketch, position)
    core.add_segment(sketch, 0, 1)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        click(panel, (-30, -30, 0), ctrl=True)
        click(panel, (40, 40, 0), ctrl=True)
        assert panel.selected_segments == [0], panel.selected_segments
        assert panel.selected_points == [2], panel.selected_points

        drag(panel, (-30, -30, 0), (-20, -30, 0))
        assert_together(sketch, origins, (10, 0, 0))
        assert panel.selected_segments == [0], panel.selected_segments
        assert panel.selected_points == [2], panel.selected_points
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_selection_drag_follows_a_held_axis():
    """Shift+X slides the whole selection along X and leaves Y alone."""
    document = App.newDocument("panel_drag_selection_axis")
    sketch = core.create(document)
    origins = [(-60, -30, 0), (0, -30, 0), (20, 40, 0), (80, 40, 0)]
    for position in origins:
        core.add_point(sketch, position)
    core.add_segment(sketch, 0, 1)
    core.add_segment(sketch, 2, 3)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        click(panel, (-30, -30, 0), ctrl=True)
        click(panel, (50, 40, 0), ctrl=True)
        press(panel, (-30, -30, 0))
        hold_axis(panel, "X")
        move_to(panel, (-30, -30, 0))
        move_to(panel, (0, 10, 0))
        let_go(panel, "X")
        release(panel, (0, 10, 0))
        # The cursor went 30 along X and 40 along Y: only X follows.
        assert_together(sketch, origins, (30, 0, 0))
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_press_outside_the_selection_picks_one_element():
    """A multi-selection does not hijack a press on something else."""
    document = App.newDocument("panel_drag_selection_outside")
    sketch = core.create(document)
    origins = [(-60, -30, 0), (0, -30, 0), (20, 40, 0), (80, 40, 0)]
    for position in origins:
        core.add_point(sketch, position)
    core.add_segment(sketch, 0, 1)
    core.add_segment(sketch, 2, 3)
    loose = core.add_point(sketch, (0, 70, 0))  # part of neither segment
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        click(panel, (-30, -30, 0), ctrl=True)
        click(panel, (50, 40, 0), ctrl=True)
        assert panel.selected_segments == [0, 1], panel.selected_segments
        click(panel, (0, -60, 0))
        assert panel.selected_segments == [], panel.selected_segments
        assert panel.selected_points == [], panel.selected_points

        click(panel, (-30, -30, 0), ctrl=True)
        click(panel, (50, 40, 0), ctrl=True)
        press(panel, (0, 70, 0))  # a point that is not in the selection
        release(panel, (0, 70, 0))
        assert panel.selected_points == [loose], panel.selected_points
        assert panel.selected_segments == [], panel.selected_segments
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_coincident_corner_moves_the_selection_it_belongs_to():
    """Pressing a corner two points share moves the selection, not its twin."""
    document = App.newDocument("panel_drag_selection_corner")
    sketch = core.create(document)
    # Two selected segments; a third, unselected one ends exactly on point 0.
    origins = [(-60, -30, 0), (0, -30, 0), (20, 40, 0), (80, 40, 0), (0, 0, 0), (-60, -30, 0)]
    for position in origins:
        core.add_point(sketch, position)
    core.add_segment(sketch, 0, 1)
    core.add_segment(sketch, 2, 3)
    core.add_segment(sketch, 4, 5)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(points=[0, 5])
        panel._apply_constraint("Coincident")
        core.solve(sketch, recompute=True)

        panel._select(segments=[0, 1])
        # The press is exactly on points 0 and 5, and point 5 comes last in the
        # document: the selection's own corner must still start the drag.
        press(panel, (-60, -30, 0))
        assert panel._drag and panel._drag["label"] == "Move selection", panel._drag
        move_to(panel, (-60, -30, 0))
        move_to(panel, (-50, -20, 0))
        release(panel, (-50, -20, 0))
        # The free points went with the cursor...
        for index in (1, 2, 3):
            point = tuple(sketch.Points[index])
            assert abs(point[0] - (origins[index][0] + 10.0)) < 1e-6, (index, point)
            assert abs(point[1] - (origins[index][1] + 10.0)) < 1e-6, (index, point)
        # ...and the coincident corner is held back by its constraint, with the
        # unselected segment's end still tied to it, its other end left alone.
        point0 = tuple(sketch.Points[0])
        point5 = tuple(sketch.Points[5])
        assert abs(point0[0] - point5[0]) < 1e-6, (point0, point5)
        assert abs(point0[1] - point5[1]) < 1e-6, (point0, point5)
        assert point0[0] > origins[0][0] + 1.0, point0
        point4 = tuple(sketch.Points[4])
        assert abs(point4[0] - origins[4][0]) < 1e-6, point4
        assert abs(point4[1] - origins[4][1]) < 1e-6, point4
        assert panel.selected_segments == [0, 1], panel.selected_segments
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_an_origin_in_the_selection_keeps_it_on_a_press():
    """The origin is part of the selection but never moves with it."""
    document = App.newDocument("panel_drag_selection_origin")
    sketch = core.create(document)
    origins = [(-60, -30, 0), (0, -30, 0), (20, 40, 0), (80, 40, 0)]
    for position in origins:
        core.add_point(sketch, position)
    core.add_segment(sketch, 0, 1)
    core.add_segment(sketch, 2, 3)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        click(panel, (50, 40, 0), ctrl=True)
        click(panel, (0, 0, 0), ctrl=True)  # the origin joins the selection
        assert panel.selected_segments == [1], panel.selected_segments
        assert panel.selected_origin, "the origin should be selected too"

        drag(panel, (50, 40, 0), (60, 50, 0))
        # The selected segment moved as one; the unselected one did not move.
        for index in (2, 3):
            point = tuple(sketch.Points[index])
            assert abs(point[0] - (origins[index][0] + 10.0)) < 1e-6, (index, point)
            assert abs(point[1] - (origins[index][1] + 10.0)) < 1e-6, (index, point)
        for index in (0, 1):
            point = tuple(sketch.Points[index])
            assert abs(point[0] - origins[index][0]) < 1e-6, (index, point)
            assert abs(point[1] - origins[index][1]) < 1e-6, (index, point)
        assert panel.selected_origin, "the origin stays selected"
        assert panel.selected_segments == [1], panel.selected_segments

        # Origin plus a single movable point: pressing the point moves it, and
        # the selection is not narrowed to it.
        panel._select(points=[2], origin=True)
        drag(panel, (30, 50, 0), (30, 60, 0))
        point = tuple(sketch.Points[2])
        assert abs(point[0] - (origins[2][0] + 10.0)) < 1e-6, point
        assert abs(point[1] - (origins[2][1] + 20.0)) < 1e-6, point
        assert panel.selected_origin, panel.selected_origin
        assert panel.selected_points == [2], panel.selected_points
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_locked_element_holds_while_the_selection_moves():
    """The selection moves as one; a Lock still holds its own points back."""
    document = App.newDocument("panel_drag_selection_lock")
    sketch = core.create(document)
    origins = [(-60, -30, 0), (0, -30, 0), (20, 40, 0), (80, 40, 0)]
    for position in origins:
        core.add_point(sketch, position)
    core.add_segment(sketch, 0, 1)
    core.add_segment(sketch, 2, 3)
    core.add_constraint(
        sketch,
        {"type": "Lock", "refs": [2, 3], "value": [20.0, 40.0, 0.0, 80.0, 40.0, 0.0]},
    )
    core.solve(sketch, recompute=True)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        click(panel, (-30, -30, 0), ctrl=True)
        click(panel, (50, 40, 0), ctrl=True)
        drag(panel, (-30, -30, 0), (-18, -18, 0))
        # The free segment went with the cursor...
        assert_together(sketch, origins[:2], (12, 12, 0))
        # ...and the locked one is back where its Lock holds it.
        for index in (2, 3):
            point = tuple(sketch.Points[index])
            assert abs(point[0] - origins[index][0]) < 1e-6, (index, point)
            assert abs(point[1] - origins[index][1]) < 1e-6, (index, point)
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_selection_drag_is_one_undo_step():
    """The whole move of several elements goes back in one undo."""
    document = App.newDocument("panel_drag_selection_undo")
    document.UndoMode = 1
    sketch = core.create(document)
    origins = [(-60, -30, 0), (0, -30, 0), (20, 40, 0), (80, 40, 0)]
    for position in origins:
        core.add_point(sketch, position)
    core.add_segment(sketch, 0, 1)
    core.add_segment(sketch, 2, 3)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        click(panel, (-30, -30, 0), ctrl=True)
        click(panel, (50, 40, 0), ctrl=True)
        drag(panel, (-30, -30, 0), (-18, -18, 0))
        assert_together(sketch, origins, (12, 12, 0))

        document.undo()
        document.recompute()
        assert_together(sketch, origins, (0, 0, 0))
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_shift_x_draws_a_segment_parallel_to_global_x():
    """Shift+X turns the next polyline segment along the global X axis."""
    document = App.newDocument("panel_axis_draw_x")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    panel._set_tool("polyline")

    click(panel, (10, 10, 0))
    assert panel.chain_last == 0, panel.chain_last
    hold_axis(panel, "X")
    assert "global X axis" in panel.status.text(), panel.status.text()
    click(panel, (60, 40, 0))
    let_go(panel, "X")

    assert len(sketch.Points) == 2, len(sketch.Points)
    assert core.segments(sketch) == [(0, 1)], core.segments(sketch)
    start = tuple(sketch.Points[0])
    end = tuple(sketch.Points[1])
    assert abs(start[0] - 10.0) < 1e-6 and abs(start[1] - 10.0) < 1e-6, start
    # The cursor decides how far along the axis, the axis decides the direction.
    assert abs(end[0] - 60.0) < 1e-6, end
    assert abs(end[1] - 10.0) < 1e-6, end
    assert abs(end[2]) < 1e-6, end

    panel.reject()
    App.closeDocument(document.Name)


def test_a_point_on_the_axis_is_still_snapped_to():
    """The point snap loses to the axis, unless the point sits on it."""
    document = App.newDocument("panel_axis_on_point")
    sketch = core.create(document)
    core.add_point(sketch, (10, 10, 0))
    core.add_point(sketch, (60, 10, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    panel._set_tool("polyline")

    # The first click has no direction to keep, so it snaps as usual.
    hold_axis(panel, "X")
    click(panel, (10, 10, 0))
    assert panel.chain_last == 0, panel.chain_last
    click(panel, (60, 10, 0))
    let_go(panel, "X")

    # The click landed on the second point, which is on the axis: no duplicate.
    assert len(sketch.Points) == 2, [tuple(p) for p in sketch.Points]
    assert core.segments(sketch) == [(0, 1)], core.segments(sketch)

    panel.reject()
    App.closeDocument(document.Name)


def test_shift_z_draws_off_the_sketch_plane():
    """Shift+Z can take the next point off an XY sketch, along global Z."""
    document = App.newDocument("panel_axis_draw_z")
    sketch = core.create(document)
    core.add_point(sketch, (10, 0, 0))

    front = FakeFrontView()
    original_view = _GUI.ActiveDocument.ActiveView
    _GUI.ActiveDocument.ActiveView = front
    try:
        panel = taskpanel.SketchTaskPanel(sketch)
        panel.open()
        panel._set_tool("polyline")
        click(panel, (10, 0, 0))
        assert panel.chain_last == 0, panel.chain_last
        hold_axis(panel, "Z")
        click(panel, (10, 0, 30))
        let_go(panel, "Z")
    finally:
        _GUI.ActiveDocument.ActiveView = original_view

    assert len(sketch.Points) == 2, len(sketch.Points)
    end = tuple(sketch.Points[1])
    assert abs(end[0] - 10.0) < 1e-6, end
    assert abs(end[1]) < 1e-6, end
    assert abs(end[2] - 30.0) < 1e-6, end

    panel.reject()
    App.closeDocument(document.Name)


def hold_normal(panel):
    """Press Shift and P, as the key filter reports them."""
    panel._track_key(taskpanel.QtCore.Qt.Key.Key_Shift, True)
    panel._track_key(taskpanel.QtCore.Qt.Key.Key_P, True)


def let_go_normal(panel):
    panel._track_key(taskpanel.QtCore.Qt.Key.Key_P, False)
    panel._track_key(taskpanel.QtCore.Qt.Key.Key_Shift, False)


def test_shift_p_draws_at_right_angles_to_the_working_plane():
    """Shift+P keeps the next point on the normal through the last point."""
    document = App.newDocument("panel_normal_draw")
    sketch = core.create(document)
    core.add_point(sketch, (10, 0, 0))

    front = FakeFrontView()
    original_view = _GUI.ActiveDocument.ActiveView
    _GUI.ActiveDocument.ActiveView = front
    try:
        panel = taskpanel.SketchTaskPanel(sketch)
        panel.open()
        panel._set_tool("polyline")
        click(panel, (10, 0, 0))
        assert panel.chain_last == 0, panel.chain_last
        hold_normal(panel)
        assert "right angles" in panel.status.text(), panel.status.text()
        # The cursor is off the normal line: the point keeps the last point's
        # X and Y, and takes only its height from the cursor.
        click(panel, (40, 0, 30))
        let_go_normal(panel)
    finally:
        _GUI.ActiveDocument.ActiveView = original_view

    assert len(sketch.Points) == 2, [tuple(p) for p in sketch.Points]
    end = tuple(sketch.Points[1])
    assert abs(end[0] - 10.0) < 1e-6, end
    assert abs(end[1]) < 1e-6, end
    assert abs(end[2] - 30.0) < 1e-6, end

    panel.reject()
    App.closeDocument(document.Name)


def test_shift_p_beats_a_plane_snap_without_a_snap_note():
    """A held direction ignores the snap, so no edge-on snap note is made."""
    document = App.newDocument("panel_normal_snap")
    sketch = core.create(document)
    core.add_point(sketch, (10, 0, 0))
    core.set_snap_mode(sketch, "XY")

    front = FakeFrontView()
    original_view = _GUI.ActiveDocument.ActiveView
    _GUI.ActiveDocument.ActiveView = front
    try:
        panel = taskpanel.SketchTaskPanel(sketch)
        panel.open()
        panel._set_tool("polyline")
        click(panel, (10, 0, 0))
        assert panel.chain_last == 0, panel.chain_last
        hold_normal(panel)
        assert "right angles" in panel.status.text(), panel.status.text()
        click(panel, (40, 0, 30))
        # The snap had no say, so the status must not blame a plane seen
        # edge-on for the place the point landed.
        assert "edge-on" not in panel.status.text(), panel.status.text()
        let_go_normal(panel)
    finally:
        _GUI.ActiveDocument.ActiveView = original_view

    assert len(sketch.Points) == 2, [tuple(p) for p in sketch.Points]
    end = tuple(sketch.Points[1])
    assert abs(end[0] - 10.0) < 1e-6, end
    assert abs(end[1]) < 1e-6, end
    assert abs(end[2] - 30.0) < 1e-6, end

    panel.reject()
    App.closeDocument(document.Name)


def test_shift_p_refuses_a_view_down_the_normal():
    """A top view of an XY sketch cannot follow the normal: no point is made."""
    document = App.newDocument("panel_normal_refused")
    sketch = core.create(document)
    core.add_point(sketch, (10, 10, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    panel._set_tool("polyline")
    click(panel, (10, 10, 0))
    assert panel.chain_last == 0, panel.chain_last

    hold_normal(panel)
    click(panel, (40, 20, 0))
    assert "right angles" in panel.status.text(), panel.status.text()
    let_go_normal(panel)

    assert len(sketch.Points) == 1, [tuple(p) for p in sketch.Points]
    panel.reject()
    App.closeDocument(document.Name)


def fake_plane_proxy():
    """A stand-in view provider that holds and records the plane switch."""
    calls = []
    proxy = types.SimpleNamespace(working_plane=True)

    def set_working_plane(value):
        proxy.working_plane = bool(value)
        calls.append(bool(value))

    proxy.set_working_plane = set_working_plane
    return proxy, calls


def test_the_show_plane_command_only_changes_the_view():
    """The toolbar button is the only plane switch, and the view holds its state."""
    from freecad.Sketch3D import commands

    document = App.newDocument("panel_show_plane")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    proxy, calls = fake_plane_proxy()
    panel._view_proxy = lambda: proxy

    # The planes belong to the toolbar, so the panel carries no switch of its
    # own to get out of step with it.
    assert not hasattr(panel, "plane_button"), "the panel has no plane button"

    command = _GUI._commands[commands.SHOW_PLANE_COMMAND]
    previous = taskpanel._open_panel
    taskpanel._open_panel = panel
    try:
        assert command.IsActive(), "an open panel is what the plane belongs to"
        assert panel.working_plane is True, "the plane starts shown"

        command.Activated(False)
        assert calls == [False], calls
        assert panel.working_plane is False
        assert bool(sketch.ShowPlane) is True, "the sketch's own switch is kept"
        assert bool(sketch.ShowGrid) is True, "the sketch's own grid switch is kept"

        command.Activated(True)
        assert calls == [False, True], calls
        assert panel.working_plane is True

        # The menu and script path passes no index: the button flips the state.
        command.Activated()
        assert calls == [False, True, False], calls
        assert panel.working_plane is False
        command.Activated()
        assert calls == [False, True, False, True], calls
        assert panel.working_plane is True
    finally:
        taskpanel._open_panel = previous

    assert command.IsActive() is False, "no panel, no plane to switch"

    panel.reject()
    App.closeDocument(document.Name)


def test_the_view_provider_draws_a_sketch_plane_distance_mark():
    """An off-plane point gets the drop line; 0 takes it away again."""
    from freecad.Sketch3D import viewprovider

    document = App.newDocument("panel_sketch_plane_mark")
    # A tilted plane away from the world origin, with a normal that is not one
    # unit long: the foot has to be the true one, not a world plane's.
    sketch = core.create(
        document, origin=(10.0, 20.0, 30.0), normal=(1.0, 2.0, 3.0)
    )
    point = core.add_point(sketch, (12.0, 24.0, 40.0))
    view_object = FakeViewObject(sketch)
    proxy = viewprovider.ViewProviderSketch(view_object)
    proxy.attach(view_object)
    proxy.set_editing(True)
    assert proxy.nodes.constraints_root.getNumChildren() == 0

    core.add_constraint(sketch, {"type": "OnPlane", "refs": [point], "value": 4.0})
    core.solve(sketch, recompute=True)
    proxy.refresh()
    # The drop line and the two foot ticks, from the row alone.
    assert proxy.nodes.constraints_root.getNumChildren() == 3, (
        proxy.nodes.constraints_root.getNumChildren()
    )
    heights = [
        core.sketch_plane_distance(sketch, spot)
        for spot in scene_coordinates(proxy.nodes.constraints_root)
    ]
    assert any(abs(value - 4.0) < 1e-4 for value in heights), heights
    # The foot and the two ticks sit on the sketch plane.
    assert sum(1 for value in heights if abs(value) < 1e-4) >= 4, heights

    core.set_constraint_value(sketch, 0, 0.0)
    core.solve(sketch, recompute=True)
    proxy.refresh()
    assert proxy.nodes.constraints_root.getNumChildren() == 0, (
        proxy.nodes.constraints_root.getNumChildren()
    )
    App.closeDocument(document.Name)


def test_the_view_provider_hides_the_working_plane():
    """Show plane takes the sketch plane and its stand-in world plane away."""
    from freecad.Sketch3D import viewprovider

    document = App.newDocument("panel_plane_scene")

    # A sketch off the world planes draws its own grid and outline.
    floating = core.create(document)
    floating.PlaneOrigin = App.Vector(0, 0, 50)
    view_object = FakeViewObject(floating)
    proxy = viewprovider.ViewProviderSketch(view_object)
    proxy.attach(view_object)
    proxy.set_editing(True)
    assert proxy.nodes.plane_root.getNumChildren() == 2, (
        proxy.nodes.plane_root.getNumChildren()
    )

    proxy.set_working_plane(False)
    assert proxy.nodes.plane_root.getNumChildren() == 0
    proxy.set_working_plane(True)
    assert proxy.nodes.plane_root.getNumChildren() == 2, (
        proxy.nodes.plane_root.getNumChildren()
    )

    # A sketch on the world XY plane is drawn *as* that plane: the XY grid
    # stands in for its surface, so the switch takes the grid with it.
    flat = core.create(document)
    flat_object = FakeViewObject(flat)
    flat_proxy = viewprovider.ViewProviderSketch(flat_object)
    flat_proxy.attach(flat_object)
    flat_proxy.set_editing(True)
    assert flat_proxy.nodes.plane_root.getNumChildren() == 0
    assert flat_proxy.nodes.global_root.getNumChildren() == 6, (
        flat_proxy.nodes.global_root.getNumChildren()
    )

    flat_proxy.set_working_plane(False)
    assert flat_proxy.nodes.global_root.getNumChildren() == 4, (
        flat_proxy.nodes.global_root.getNumChildren()
    )
    flat_proxy.set_working_plane(True)
    assert flat_proxy.nodes.global_root.getNumChildren() == 6, (
        flat_proxy.nodes.global_root.getNumChildren()
    )

    App.closeDocument(document.Name)


def test_shift_y_drags_a_point_along_global_y():
    """Shift+Y slides a dragged point along the global Y axis."""
    document = App.newDocument("panel_axis_drag_y")
    sketch = core.create(document)
    core.add_point(sketch, (10, 20, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()

    press(panel, (10, 20, 0))
    hold_axis(panel, "Y")
    move_to(panel, (40, 60, 0))
    let_go(panel, "Y")
    release(panel, (40, 60, 0))

    point = tuple(sketch.Points[0])
    assert abs(point[0] - 10.0) < 1e-6, point
    assert abs(point[1] - 60.0) < 1e-6, point
    assert abs(point[2]) < 1e-6, point

    panel.reject()
    App.closeDocument(document.Name)


def test_shift_y_draws_a_line_parallel_to_global_y():
    """The Line tool follows the keys the way the polyline does."""
    document = App.newDocument("panel_axis_line_y")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    panel._set_tool("line")

    click(panel, (10, 10, 0))
    assert panel.chain_last == 0, panel.chain_last
    hold_axis(panel, "Y")
    click(panel, (50, 40, 0))
    let_go(panel, "Y")

    assert len(sketch.Points) == 2, [tuple(p) for p in sketch.Points]
    start = tuple(sketch.Points[0])
    end = tuple(sketch.Points[1])
    assert abs(start[0] - 10.0) < 1e-6 and abs(start[1] - 10.0) < 1e-6, start
    assert abs(end[0] - 10.0) < 1e-6, end
    assert abs(end[1] - 40.0) < 1e-6, end
    assert abs(end[2]) < 1e-6, end
    # The Line tool finishes the segment and starts the next one afresh.
    assert panel.chain_last is None, panel.chain_last

    panel.reject()
    App.closeDocument(document.Name)


def test_a_locked_point_stays_put_under_an_axis_drag():
    """A Lock wins over Shift+X, exactly as it wins over a plain drag."""
    document = App.newDocument("panel_axis_locked")
    sketch = core.create(document)
    core.add_point(sketch, (10, 20, 0))
    # A second, free point keeps the sketch under-constrained, so the drag is
    # allowed to start: this test is about the Lock winning, not about the
    # fully constrained guard.
    core.add_point(sketch, (40, 20, 0))
    core.add_constraint(
        sketch, {"type": "Lock", "refs": [0], "value": [10.0, 20.0, 0.0]}
    )
    core.solve(sketch, recompute=True)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()

    press(panel, (10, 20, 0))
    hold_axis(panel, "X")
    move_to(panel, (40, 60, 0))
    let_go(panel, "X")
    release(panel, (40, 60, 0))

    point = tuple(sketch.Points[0])
    assert abs(point[0] - 10.0) < 1e-6, point
    assert abs(point[1] - 20.0) < 1e-6, point
    assert "moved back" in panel.status.text(), panel.status.text()

    panel.reject()
    App.closeDocument(document.Name)


def test_shift_x_dragging_a_segment_slides_it_along_x():
    """Shift+X slides a dragged segment along global X, keeping its shape."""
    document = App.newDocument("panel_axis_drag_segment")
    sketch = core.create(document)
    first = core.add_point(sketch, (-30, 20, 0))
    second = core.add_point(sketch, (30, 20, 0))
    core.add_segment(sketch, first, second)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()

    press(panel, (0, 20, 0))
    assert panel.selected_segments == [0], panel.selected_segments
    hold_axis(panel, "X")
    move_to(panel, (0, 20, 0))
    move_to(panel, (20, 60, 0))
    let_go(panel, "X")
    release(panel, (20, 60, 0))

    start = tuple(sketch.Points[first])
    end = tuple(sketch.Points[second])
    assert abs(start[0] + 10.0) < 1e-6, start  # -30 moved by 20 along X
    assert abs(end[0] - 50.0) < 1e-6, end  # 30 moved by the same 20
    assert abs(start[1] - 20.0) < 1e-6 and abs(end[1] - 20.0) < 1e-6, (start, end)

    panel.reject()
    App.closeDocument(document.Name)


def test_the_held_axis_beats_a_plane_snap():
    """Shift+Z moves in Z even with a Snap XY plane keeping drags flat."""
    document = App.newDocument("panel_axis_over_snap")
    sketch = core.create(document)
    core.add_point(sketch, (10, 0, 0))
    core.set_snap_mode(sketch, "XY")

    front = FakeFrontView()
    original_view = _GUI.ActiveDocument.ActiveView
    _GUI.ActiveDocument.ActiveView = front
    try:
        panel = taskpanel.SketchTaskPanel(sketch)
        panel.open()
        press(panel, (10, 0, 0))
        hold_axis(panel, "Z")
        move_to(panel, (10, 0, 0))
        move_to(panel, (10, 0, 20))
        let_go(panel, "Z")
        release(panel, (10, 0, 20))
    finally:
        _GUI.ActiveDocument.ActiveView = original_view

    point = tuple(sketch.Points[0])
    assert abs(point[0] - 10.0) < 1e-6, point
    assert abs(point[1]) < 1e-6, point
    assert abs(point[2] - 20.0) < 1e-6, point

    panel.reject()
    App.closeDocument(document.Name)


def test_dragging_an_arc_moves_its_three_points():
    """An arc is grabbed by its curve and moves rigidly, like a segment."""
    document = App.newDocument("panel_drag_arc")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    middle = core.add_point(sketch, (100, 100, 0))
    last = core.add_point(sketch, (200, 0, 0))
    core._set_arcs(sketch, [(first, middle, last)])
    sketch.recompute()
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()

    # A spot on the arc, well away from its three points.
    press(panel, (29.3, 70.7, 0))
    assert panel.selected_arcs == [0], panel.selected_arcs
    assert panel.selected_points == [], panel.selected_points
    move_to(panel, (29.3, 70.7, 0))
    move_to(panel, (49.3, 90.7, 0))

    start = tuple(sketch.Points[first])
    top = tuple(sketch.Points[middle])
    end = tuple(sketch.Points[last])
    assert abs(start[0] - 20.0) < 1e-6 and abs(start[1] - 20.0) < 1e-6, start
    assert abs(top[0] - 120.0) < 1e-6 and abs(top[1] - 120.0) < 1e-6, top
    assert abs(end[0] - 220.0) < 1e-6 and abs(end[1] - 20.0) < 1e-6, end
    release(panel, (49.3, 90.7, 0))

    # Held Shift+X the same gesture slides the arc along global X only.
    hold_axis(panel, "X")
    drag(panel, (49.3, 90.7, 0), (99.3, 60.7, 0))
    let_go(panel, "X")

    start = tuple(sketch.Points[first])
    assert abs(start[0] - 70.0) < 1e-6 and abs(start[1] - 20.0) < 1e-6, start

    panel.reject()
    App.closeDocument(document.Name)


def test_only_shift_and_an_axis_key_together_constrain():
    """The axis needs both keys, and a newer status survives letting go."""
    document = App.newDocument("panel_axis_keys")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()

    panel._set_status("Something worth keeping.")
    panel._track_key(taskpanel.QtCore.Qt.Key.Key_X, True)
    assert panel._axis_held() is None, panel._axis_held()  # X alone is no axis
    panel._track_key(taskpanel.QtCore.Qt.Key.Key_X, False)

    # With nothing to hold to yet the keys are watched but not announced.
    hold_axis(panel, "Y")
    assert panel._axis_held() == "Y", panel._axis_held()
    assert panel.status.text() == "Something worth keeping.", panel.status.text()
    # A message written while the keys are down is the one worth keeping.
    panel._set_status("The point was moved back by its constraints (40 mm).")
    let_go(panel, "Y")
    assert panel._axis_held() is None
    assert "moved back" in panel.status.text(), panel.status.text()

    panel.reject()
    App.closeDocument(document.Name)


def test_an_axis_pointing_at_the_camera_refuses_to_draw():
    """Shift+Z in the default top view has no direction, so no point is made."""
    document = App.newDocument("panel_axis_at_camera")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    panel._set_tool("polyline")

    click(panel, (10, 10, 0))
    assert panel.chain_last == 0, panel.chain_last
    hold_axis(panel, "Z")
    click(panel, (60, 40, 0))

    # The view looks down Z, so the click cannot go along it: no second point.
    assert len(sketch.Points) == 1, [tuple(p) for p in sketch.Points]
    assert panel.chain_last == 0, panel.chain_last
    assert "points at the camera" in panel.status.text(), panel.status.text()
    let_go(panel, "Z")
    # The note goes with the keys, like any other axis note.
    assert "points at the camera" not in panel.status.text(), panel.status.text()

    panel.reject()
    App.closeDocument(document.Name)


def test_letting_go_of_the_keys_does_not_move_the_geometry():
    """The last place the axis put the point stays when the keys go first."""
    document = App.newDocument("panel_axis_release_first")
    sketch = core.create(document)
    core.add_point(sketch, (10, 20, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()

    press(panel, (10, 20, 0))
    hold_axis(panel, "Y")
    move_to(panel, (40, 60, 0))
    assert abs(tuple(sketch.Points[0])[1] - 60.0) < 1e-6, tuple(sketch.Points[0])

    # Keys up, button still down: the point must not jump off the axis.
    let_go(panel, "Y")
    _app.processEvents()
    point = tuple(sketch.Points[0])
    assert abs(point[0] - 10.0) < 1e-6, point
    assert abs(point[1] - 60.0) < 1e-6, point

    release(panel, (40, 60, 0))
    point = tuple(sketch.Points[0])
    assert abs(point[0] - 10.0) < 1e-6, point
    assert abs(point[1] - 60.0) < 1e-6, point

    panel.reject()
    App.closeDocument(document.Name)


def test_the_key_filter_is_the_way_keys_and_escape_arrive():
    """The application filter reports keys, and ends a tool on Escape."""
    seen = []
    escapes = []

    def end_tool():
        escapes.append(True)
        return False  # nothing to end: Escape must reach FreeCAD

    key_filter = taskpanel._KeyFilter(
        end_tool, lambda key, down: seen.append((key, down))
    )

    def key_event(kind, key, repeat=False):
        modifiers = QtCore.Qt.KeyboardModifier.NoModifier
        return QtGui.QKeyEvent(kind, key, modifiers, "", repeat)

    down = key_event(QtCore.QEvent.Type.KeyPress, QtCore.Qt.Key.Key_X)
    up = key_event(QtCore.QEvent.Type.KeyRelease, QtCore.Qt.Key.Key_X)
    repeat = key_event(QtCore.QEvent.Type.KeyPress, QtCore.Qt.Key.Key_X, repeat=True)
    escape = key_event(QtCore.QEvent.Type.KeyPress, QtCore.Qt.Key.Key_Escape)
    leaving = key_event(QtCore.QEvent.Type.WindowDeactivate, QtCore.Qt.Key.Key_X)

    assert key_filter.eventFilter(None, down) is False
    key_filter.eventFilter(None, up)
    key_filter.eventFilter(None, repeat)  # auto-repeat is not a new press
    assert seen == [(QtCore.Qt.Key.Key_X, True), (QtCore.Qt.Key.Key_X, False)], seen

    # Escape is reported like any key, and only swallowed when a tool ends.
    assert key_filter.eventFilter(None, escape) is False
    assert escapes == [True], escapes
    assert seen[-1] == (QtCore.Qt.Key.Key_Escape, True), seen[-1]

    # A window going away forgets everything that was held.
    key_filter.eventFilter(None, leaving)
    assert seen[-1] == (None, False), seen[-1]


def test_the_key_filter_owns_delete_while_the_panel_is_open():
    """Delete deletes through the panel, never through FreeCAD's object delete."""
    calls = []
    key_filter = taskpanel._KeyFilter(
        lambda: False, on_delete=lambda watched: calls.append("delete")
    )

    def key_event(watched=None, repeat=False):
        return key_filter.eventFilter(
            watched,
            QtGui.QKeyEvent(
                QtCore.QEvent.Type.KeyPress,
                taskpanel._DELETE_KEY,
                QtCore.Qt.KeyboardModifier.NoModifier,
                "",
                repeat,
            ),
        )

    # The panel acts on the key, and FreeCAD never sees it.
    assert key_event() is True
    assert calls == ["delete"], calls
    # Holding the key down is one press, not a run of deletes.
    assert key_event(repeat=True) is True
    assert calls == ["delete"], calls
    # A text field keeps its own Delete, which removes a character: the panel's
    # own fields, and FreeCAD's console and report view.
    for field in (
        QtWidgets.QLineEdit(),
        QtWidgets.QDoubleSpinBox(),
        QtWidgets.QPlainTextEdit(),
        QtWidgets.QTextEdit(),
    ):
        assert key_event(field) is False, type(field).__name__
    assert calls == ["delete"], calls
    # Anywhere else it is still the sketch's key.
    assert key_event(QtWidgets.QTreeView()) is True
    assert calls == ["delete", "delete"], calls
    # A filter with no delete handler of its own leaves the key alone.
    plain = taskpanel._KeyFilter(lambda: False)
    untaken = QtGui.QKeyEvent(
        QtCore.QEvent.Type.KeyPress,
        taskpanel._DELETE_KEY,
        QtCore.Qt.KeyboardModifier.NoModifier,
    )
    assert plain.eventFilter(None, untaken) is False


def test_the_key_filter_owns_d_for_dimensioning():
    """D dimensions through the panel, but a text field keeps its own letter."""
    calls = []

    def dimension():
        calls.append("dimension")
        return True

    key_filter = taskpanel._KeyFilter(lambda: False, on_dimension=dimension)

    def key_event(watched=None, modifiers=None, repeat=False):
        return key_filter.eventFilter(
            watched,
            QtGui.QKeyEvent(
                QtCore.QEvent.Type.KeyPress,
                taskpanel._D_KEY,
                QtCore.Qt.KeyboardModifier.NoModifier
                if modifiers is None
                else modifiers,
                "",
                repeat,
            ),
        )

    assert key_event() is True
    assert calls == ["dimension"], calls
    # Holding the key down is one dimension, not a run of dialogs.
    assert key_event(repeat=True) is True
    assert calls == ["dimension"], calls
    # A text field keeps its D: the panel's coordinate box, FreeCAD's console.
    assert key_event(QtWidgets.QLineEdit()) is False
    assert key_event(QtWidgets.QDoubleSpinBox()) is False
    assert calls == ["dimension"], calls
    # Ctrl+D, Alt+D and Meta+D belong to FreeCAD, not to the sketch.
    for modifier in (
        taskpanel._CTRL_MODIFIER,
        taskpanel._ALT_MODIFIER,
        taskpanel._META_MODIFIER,
    ):
        assert key_event(modifiers=modifier) is False
    assert calls == ["dimension"], calls
    # A dialog in front, such as a value prompt, keeps the key as well.
    original = taskpanel._dialog_open
    taskpanel._dialog_open = lambda: True
    try:
        assert key_event() is False
    finally:
        taskpanel._dialog_open = original
    # Anywhere else D is the sketch's key, and a filter without a handler
    # leaves the letter alone.
    assert key_event(QtWidgets.QTreeView()) is True
    plain = taskpanel._KeyFilter(lambda: False)
    assert (
        plain.eventFilter(
            None,
            QtGui.QKeyEvent(
                QtCore.QEvent.Type.KeyPress,
                taskpanel._D_KEY,
                QtCore.Qt.KeyboardModifier.NoModifier,
            ),
        )
        is False
    )
    # A handler that declines the key leaves it to FreeCAD.
    declined = taskpanel._KeyFilter(lambda: False, on_dimension=lambda: False)
    assert (
        declined.eventFilter(
            None,
            QtGui.QKeyEvent(
                QtCore.QEvent.Type.KeyPress,
                taskpanel._D_KEY,
                QtCore.Qt.KeyboardModifier.NoModifier,
            ),
        )
        is False
    )


def test_the_d_key_dimensions_a_segment_or_two_points():
    """Select a line or two points and press D, as in the 2D sketcher."""
    document = App.newDocument("panel_d_key")
    sketch = core.create(document)
    start = core.add_point(sketch, (0, 0, 0))
    end = core.add_point(sketch, (10, 0, 0))
    index = core.add_segment(sketch, start, end)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()

    asked = []
    original = QtWidgets.QInputDialog.getDouble

    def answer(*args, **kwargs):
        asked.append((args[1], args[3]))
        return (17.0, True)

    def settle():
        # The dialog runs from a zero timer: keep turning the loop until it has
        # been answered, the way a real event loop would.
        for _attempt in range(200):
            _app.processEvents()
            if not panel._dimension_pending:
                return
            time.sleep(0.001)

    QtWidgets.QInputDialog.getDouble = staticmethod(answer)
    try:
        # One segment: the dialog asks for its length, as the 2D sketcher does.
        panel.selected_segments = [index]
        assert dimension_key(panel, QtWidgets.QTreeView())
        settle()
        assert asked == [("Length", 10.0)], asked
        constraint = core.constraints_of(sketch)[-1]
        assert constraint["type"] == "Distance", constraint
        assert sorted(constraint["refs"]) == sorted([start, end]), constraint
        assert constraint["value"] == 17.0, constraint

        # Two points: the dialog asks for the distance between them.
        near = core.add_point(sketch, (40, 0, 0))
        far = core.add_point(sketch, (40, 30, 0))
        panel._select(points=[near, far])
        QtWidgets.QInputDialog.getDouble = staticmethod(
            lambda *args, **kwargs: (30.0, True)
        )
        assert dimension_key(panel)
        settle()
        added = core.constraints_of(sketch)[-1]
        assert added["type"] == "Distance", added
        assert sorted(added["refs"]) == sorted([near, far]), added
        assert added["value"] == 30.0, added

        # A running tool keeps D for its next click, and says how to get it.
        panel._set_tool("point")
        before = len(core.constraints_of(sketch))
        assert dimension_key(panel) is True
        settle()
        assert len(core.constraints_of(sketch)) == before
        assert "End the drawing tool" in panel.status.text(), panel.status.text()
        panel._set_tool(None)

        # The view's own key callback is the second road to the same dialog.
        other = core.add_point(sketch, (-40, 0, 0))
        more = core.add_point(sketch, (-40, 10, 0))
        panel._select(points=[other, more])
        panel._on_key({"Key": "D", "State": "DOWN"})
        settle()
        last = core.constraints_of(sketch)[-1]
        assert last["refs"] == sorted([other, more]), last

        # One press can reach both key roads: one dialog, one row.
        before = len(core.constraints_of(sketch))
        left = core.add_point(sketch, (0, 70, 0))
        right = core.add_point(sketch, (20, 70, 0))
        panel._select(points=[left, right])
        assert dimension_key(panel)
        panel._on_key({"Key": "D", "State": "DOWN"})
        settle()
        assert len(core.constraints_of(sketch)) == before + 1

        # The view's Coin-flavoured key event is the second road too.
        before = len(core.constraints_of(sketch))
        top = core.add_point(sketch, (0, 100, 0))
        bottom = core.add_point(sketch, (0, 130, 0))
        panel._select(points=[top, bottom])
        panel._on_key(
            type(
                "KeyInfo",
                (),
                {
                    "getEvent": lambda self: type(
                        "KeyEvent",
                        (),
                        {
                            "getKey": lambda self: coin.SoKeyboardEvent.D,
                            "getState": lambda self: coin.SoKeyboardEvent.DOWN,
                        },
                    )()
                },
            )()
        )
        settle()
        assert len(core.constraints_of(sketch)) == before + 1

        # A text box being edited keeps its own D, and no row is added.
        before = len(core.constraints_of(sketch))
        panel._select(segments=[index])
        assert dimension_key(panel, QtWidgets.QLineEdit()) is False
        settle()
        assert len(core.constraints_of(sketch)) == before

        # Ctrl+D is FreeCAD's, not the sketch's, through either key road.
        assert dimension_key(panel, modifiers=taskpanel._CTRL_MODIFIER) is False
        settle()
        assert len(core.constraints_of(sketch)) == before
        original_modifier = taskpanel._command_modifier_held
        taskpanel._command_modifier_held = lambda: True
        try:
            panel._on_key({"Key": "D", "State": "DOWN"})
            settle()
        finally:
            taskpanel._command_modifier_held = original_modifier
        assert len(core.constraints_of(sketch)) == before
    finally:
        QtWidgets.QInputDialog.getDouble = original
        panel.reject()
        App.closeDocument(document.Name)


def test_press_on_a_segment_without_moving_only_selects():
    document = App.newDocument("panel_segment_select")
    sketch = core.create(document)
    first = core.add_point(sketch, (-30, 20, 0))
    second = core.add_point(sketch, (30, 20, 0))
    core.add_segment(sketch, first, second)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()

    press(panel, (0, 20, 0))
    release(panel, (0, 20, 0))

    assert panel.selected_segments == [0], panel.selected_segments
    assert tuple(sketch.Points[first]) == (-30.0, 20.0, 0.0), tuple(sketch.Points[first])
    assert tuple(sketch.Points[second]) == (30.0, 20.0, 0.0), tuple(sketch.Points[second])

    panel.reject()
    App.closeDocument(document.Name)


def test_segment_drag_respects_a_locked_end():
    """A constraint on one end wins over the drag, as in the 2D sketcher."""
    document = App.newDocument("panel_segment_lock")
    sketch = core.create(document)
    first = core.add_point(sketch, (-30, 20, 0))
    second = core.add_point(sketch, (30, 20, 0))
    core.add_segment(sketch, first, second)
    core.add_constraint(sketch, {"type": "Lock", "refs": [first], "value": [-30, 20, 0]})
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()

    press(panel, (0, 20, 0))
    move_to(panel, (0, 20, 0))
    move_to(panel, (0, 32, 0))
    release(panel, (0, 32, 0))

    locked = tuple(sketch.Points[first])
    moved = tuple(sketch.Points[second])
    assert abs(locked[0] + 30.0) < 1e-6 and abs(locked[1] - 20.0) < 1e-6, locked
    assert abs(moved[1] - 32.0) < 1e-6, moved

    panel.reject()
    App.closeDocument(document.Name)


def test_press_on_a_point_consumes_the_event():
    """FreeCAD must not start its own selection box under a point drag."""
    document = App.newDocument("panel_handled")
    sketch = core.create(document)
    core.add_point(sketch, (10, 0, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()

    info = press(panel, (10, 0, 0))
    assert info.handled, "a press that starts a drag must be marked handled"

    empty = press(panel, (-40, -40, 0))
    assert not empty.handled, "a press on empty space must stay available to FreeCAD"

    release(panel, (10, 0, 0))
    panel.reject()
    App.closeDocument(document.Name)


def test_press_without_moving_only_selects():
    document = App.newDocument("panel_click_only")
    sketch = core.create(document)
    core.add_point(sketch, (10, 0, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()

    press(panel, (10, 0, 0))
    release(panel, (10, 0, 0))

    assert tuple(sketch.Points[0]) == (10.0, 0.0, 0.0), tuple(sketch.Points[0])
    assert panel.selected_points == [0], panel.selected_points

    panel.reject()
    App.closeDocument(document.Name)


def test_drag_does_not_hijack_a_drawing_tool():
    document = App.newDocument("panel_drag_tool")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (20, 0, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()

    panel._set_tool("polyline")
    press(panel, (20, 0, 0))
    move_to(panel, (40, 0, 0))
    release(panel, (40, 0, 0))

    # The tool consumed the press: nothing moved and the chain started.
    assert tuple(sketch.Points[1]) == (20.0, 0.0, 0.0), tuple(sketch.Points[1])
    assert panel.chain_last == 1, panel.chain_last

    panel.reject()
    App.closeDocument(document.Name)


def test_view_provider_draws_the_snap_marker_ring():
    """The marker is a ring around the snap, a fixed number of pixels across."""
    from freecad.Sketch3D import viewprovider

    document = App.newDocument("panel_marker_nodes")
    sketch = core.create(document)
    view_object = FakeViewObject(sketch)
    proxy = viewprovider.ViewProviderSketch(view_object)
    proxy.attach(view_object)

    proxy.set_snap((10.0, 20.0, 0.0))
    assert proxy.snap == (10.0, 20.0, 0.0), proxy.snap
    ring_root = proxy.nodes.snap_root
    assert ring_root.getNumChildren() == 2, ring_root.getNumChildren()
    coordinates = scene_coordinates(ring_root)
    assert len(coordinates) == 25, len(coordinates)  # the ring, then the dot

    distances = [math.hypot(c[0] - 10.0, c[1] - 20.0) for c in coordinates]
    assert sum(1 for distance in distances if distance < 1e-9) == 1, "centre dot"
    ring = [distance for distance in distances if distance >= 1e-9]
    assert len(ring) == 24, len(ring)
    # The fake view is one unit per pixel, so nine pixels is nine units: the
    # ring keeps its size on screen instead of following the sketch.  Coin
    # stores coordinates as 32 bit floats, hence the loose tolerance.
    assert all(abs(distance - 9.0) < 1e-4 for distance in ring), sorted(ring)[:3]
    # The top view sees the ring face on.
    assert all(abs(c[2]) < 1e-6 for c in coordinates), coordinates

    proxy.set_snap(None)
    assert proxy.nodes.snap_root.getNumChildren() == 0

    App.closeDocument(document.Name)


def test_view_provider_builds_scene():
    from freecad.Sketch3D import viewprovider

    document = App.newDocument("panel_viewprovider")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (20, 0, 0))
    core.add_segment(sketch, 0, 1)

    view_object = FakeViewObject(sketch)
    proxy = viewprovider.ViewProviderSketch(view_object)
    assert view_object.Proxy is proxy

    # FreeCAD calls attach() itself once the proxy is assigned; call it here so
    # the test exercises the same path.
    proxy.attach(view_object)
    assert proxy.switch is not None, "the sketch has no scene switch"
    # The sketch is drawn as the object's display mode, which is what gives the
    # tree its eye and lets FreeCAD hide and show the sketch.
    assert proxy._mode_registered, "the sketch registered no display mode"
    assert view_object.display_modes.get("Default") is proxy.switch, (
        "the sketch must be the view provider's Default display mode"
    )
    assert view_object.DisplayMode == "Default"
    # The light, the six sketch layers, the origin-axis layer and the snap one.
    assert proxy.nodes.root.getNumChildren() == 8, proxy.nodes.root.getNumChildren()
    assert proxy.nodes.geometry_root.getNumChildren() == 2
    assert os.path.exists(proxy.getIcon()), proxy.getIcon()

    # A drag moves a point on every mouse event; that has to reach the scene at
    # once, or nothing is visible until the mouse is released.
    core.set_point(sketch, 1, (35, 5, 0))
    proxy.refresh()
    assert (35.0, 5.0, 0.0) in scene_coordinates(proxy.nodes.geometry_root), scene_coordinates(
        proxy.nodes.geometry_root
    )

    proxy.set_selection([0], [0])
    assert proxy.nodes.highlight_root.getNumChildren() == 2

    # Changing the object must refresh the scene without an exception.
    sketch.ShowPlane = False
    sketch.recompute()
    proxy.updateData(sketch, "ShowPlane")
    assert proxy.nodes.plane_root.getNumChildren() == 0

    App.closeDocument(document.Name)


def test_the_view_provider_draws_an_angle_constraint():
    from freecad.Sketch3D import viewprovider

    document = App.newDocument("panel_viewprovider_angle")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (0, 10, 0))
    core.add_segment(sketch, 0, 1)
    core.add_segment(sketch, 0, 2)
    core.add_constraint(sketch, {"type": "Angle", "refs": [0, 1], "value": 90.0})

    view_object = FakeViewObject(sketch)
    proxy = viewprovider.ViewProviderSketch(view_object)
    proxy.attach(view_object)
    proxy.refresh()

    # The arc and the value at the corner.
    assert proxy.nodes.constraints_root.getNumChildren() == 2, (
        proxy.nodes.constraints_root.getNumChildren()
    )
    App.closeDocument(document.Name)


def test_the_angle_constraint_from_the_panel():
    document = App.newDocument("panel_angle")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (20, 0, 0))
    core.add_point(sketch, (20, 20, 0))  # 45 degrees from the first arm
    core.add_segment(sketch, corner, 1)
    core.add_segment(sketch, corner, 2)
    core.add_point(sketch, (40, 0, 0))
    core.add_point(sketch, (50, 10, 0))
    core.add_segment(sketch, 3, 4)  # a segment of its own, for the refusals

    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    asked = {}
    original = QtWidgets.QInputDialog.getDouble

    def stub(*args, **kwargs):
        asked["initial"] = args[3]
        return 60.0, True

    try:
        panel.selected_segments = [0, 1]
        QtWidgets.QInputDialog.getDouble = staticmethod(stub)
        try:
            panel._apply_constraint("Angle")
        finally:
            QtWidgets.QInputDialog.getDouble = original

        # The dialog starts on the angle the corner has now.
        assert abs(asked["initial"] - 45.0) < 1e-6, asked
        constraints = core.constraints_of(sketch)
        assert len(constraints) == 1, constraints
        assert constraints[0]["type"] == "Angle", constraints[0]
        assert constraints[0]["refs"] == [0, 1], constraints[0]
        assert constraints[0]["value"] == 60.0, constraints[0]
        angle = core.segment_angle(sketch, 0, 1)
        assert angle is not None and abs(angle[0] - 60.0) < 1e-6, angle
        assert panel.constraint_list.count() == 1
        assert "60" in panel.constraint_list.item(0).text(), panel.constraint_list.item(0).text()

        # One segment is not an angle...
        panel.selected_segments = [0]
        panel._apply_constraint("Angle")
        assert "two segments" in panel.status.text(), panel.status.text()

        # ...and a pair that does not meet is angled between their directions.
        # The first line is already held by the first angle, so this pair is
        # not free to aim: only the angle is held.
        panel.selected_segments = [0, 2]
        QtWidgets.QInputDialog.getDouble = staticmethod(stub)
        try:
            panel._apply_constraint("Angle")
        finally:
            QtWidgets.QInputDialog.getDouble = original
        constraints = core.constraints_of(sketch)
        assert len(constraints) == 2, constraints
        added = constraints[-1]
        assert added["type"] == "Angle", added
        assert added["refs"] == [0, 2] and added["value"] == 60.0, added
        assert added.get("meet") is None, added
        assert "only their directions" in panel.status.text(), panel.status.text()
        measured = core.segment_direction_angle(sketch, 0, 2)
        assert measured is not None and abs(measured - 60.0) < 1e-6, measured
        assert core.segment_angle(sketch, 0, 2) is None

        # A joint that is already straight can be angled: it opens in the
        # sketch plane. Its own points, since the first solve moved the others.
        core.add_point(sketch, (0, -20, 0))
        core.add_point(sketch, (0, 20, 0))
        core.add_point(sketch, (0, 0, 0))
        core.add_segment(sketch, 5, 7)
        core.add_segment(sketch, 7, 6)
        panel.selected_segments = [3, 4]
        QtWidgets.QInputDialog.getDouble = staticmethod(
            lambda *args, **kwargs: (120.0, True)
        )
        try:
            panel._apply_constraint("Angle")
        finally:
            QtWidgets.QInputDialog.getDouble = original
        added = core.constraints_of(sketch)[-1]
        assert added["type"] == "Angle", added
        assert added["refs"] == [3, 4] and added["value"] == 120.0, added
        angle = core.segment_angle(sketch, 3, 4)
        assert angle is not None and abs(angle[0] - 120.0) < 1e-6, angle
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_perpendicular_button_aims_two_lines_at_one_point():
    document = App.newDocument("panel_perpendicular_aim")
    sketch = core.create(document)
    for position in ((0, 0, 0), (10, 0, 0), (0, 5, 5), (0, 15, 5)):
        core.add_point(sketch, position)
    core.add_segment(sketch, 0, 1)
    core.add_segment(sketch, 2, 3)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(segments=[0, 1])
        panel._apply_constraint("Perpendicular")
        rows = core.constraints_of(sketch)
        assert [row["type"] for row in rows] == ["Perpendicular"], rows
        assert rows[0].get("meet") is True, rows[0]
        assert (
            panel.constraint_list.item(0).text() == "Perpendicular S1, S2"
        ), panel.constraint_list.item(0).text()
        points = [tuple(point) for point in sketch.Points]
        first = geometry.sub(points[1], points[0])
        second = geometry.sub(points[3], points[2])
        assert abs(
            geometry.dot(geometry.unit(first), geometry.unit(second))
        ) < 1e-6, (first, second)
        normal = geometry.unit(
            geometry.cross(geometry.unit(first), geometry.unit(second))
        )
        assert abs(
            geometry.dot(geometry.sub(points[2], points[0]), normal)
        ) < 1e-6, points
        # They meet at one point, but they do not share an endpoint.
        assert core.segment_angle(sketch, 0, 1) is None
        assert "aim at one common point" in panel.status.text(), panel.status.text()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_angle_button_aims_two_free_lines_at_one_point():
    document = App.newDocument("panel_angle_aim")
    sketch = core.create(document)
    for position in ((0, 0, 0), (10, 0, 0), (0, 5, 5), (10, 5, 1)):
        core.add_point(sketch, position)
    core.add_segment(sketch, 0, 1)
    core.add_segment(sketch, 2, 3)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original = QtWidgets.QInputDialog.getDouble
    QtWidgets.QInputDialog.getDouble = staticmethod(
        lambda *args, **kwargs: (60.0, True)
    )
    try:
        panel._select(segments=[0, 1])
        panel._apply_constraint("Angle")
        rows = core.constraints_of(sketch)
        assert [row["type"] for row in rows] == ["Angle"], rows
        assert rows[0].get("meet") is True, rows[0]
        assert (
            panel.constraint_list.item(0).text() == "Angle S1, S2 = 60°"
        ), panel.constraint_list.item(0).text()
        measured = core.segment_direction_angle(sketch, 0, 1)
        assert measured is not None and abs(measured - 60.0) < 1e-6, measured
        points = [tuple(point) for point in sketch.Points]
        first = geometry.sub(points[1], points[0])
        second = geometry.sub(points[3], points[2])
        normal = geometry.unit(
            geometry.cross(geometry.unit(first), geometry.unit(second))
        )
        assert abs(
            geometry.dot(geometry.sub(points[2], points[0]), normal)
        ) < 1e-6, points
        assert core.segment_angle(sketch, 0, 1) is None
        assert "aim at one common point" in panel.status.text(), panel.status.text()
    finally:
        QtWidgets.QInputDialog.getDouble = original
        panel.reject()
        App.closeDocument(document.Name)


def test_the_symmetric_button_uses_the_pick_order():
    """The point picked last is the symmetry point, as in the 2D sketcher."""
    document = App.newDocument("panel_symmetric")
    document.UndoMode = 1
    sketch = core.create(document)
    far = core.add_point(sketch, (-30, 0, 0))
    near = core.add_point(sketch, (30, 0, 0))
    centre = core.add_point(sketch, (12, 8, 4))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        # Picked in reverse index order, so a sorted selection would get it
        # wrong: the point in the middle is the one picked last.
        click(panel, (30, 0, 0))
        click(panel, (-30, 0, 0), ctrl=True)
        click(panel, (12, 8, 4), ctrl=True)
        assert panel.selected_points == [near, far, centre], panel.selected_points

        panel._apply_constraint("Symmetric")
        constraint = core.constraints_of(sketch)[0]
        assert constraint["type"] == "Symmetric", constraint
        assert constraint["refs"] == [near, far, centre], constraint
        assert (
            panel.constraint_list.item(0).text() == "Symmetric P2, P1 about P3"
        ), panel.constraint_list.item(0).text()
        assert "Symmetric P2, P1 about P3 added" in panel.status.text(), panel.status.text()

        assert sketch.SolvedOK, sketch.SolverMessage
        points = [tuple(point) for point in sketch.Points]
        for axis in range(3):
            assert (
                abs(points[near][axis] + points[far][axis] - 2.0 * points[centre][axis])
                < 1e-6
            ), points

        # One undo takes the constraint and the solve with it.
        document.recompute()
        document.undo()
        document.recompute()
        assert core.constraints_of(sketch) == [], core.constraints_of(sketch)
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_symmetric_button_centres_two_points_on_the_origin():
    document = App.newDocument("panel_symmetric_origin")
    sketch = core.create(document)
    first = core.add_point(sketch, (-20, 5, 3))
    second = core.add_point(sketch, (16, -5, -3))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        click(panel, (-20, 5, 3))
        click(panel, (16, -5, -3), ctrl=True)
        click(panel, (0, 0, 0), ctrl=True)  # the origin, selected like a point
        assert panel.selected_origin, panel.selected_origin

        panel._apply_constraint("Symmetric")
        constraint = core.constraints_of(sketch)[0]
        assert constraint["refs"] == [first, second, core.ORIGIN], constraint
        text = core.constraint_text(constraint, sketch)
        assert "Origin" in text, text
        points = [tuple(point) for point in sketch.Points]
        for axis in range(3):
            assert abs(points[first][axis] + points[second][axis]) < 1e-6, points

        # Two points are not enough, and the status says what is missing.
        panel._select(points=[first, second])
        panel._apply_constraint("Symmetric")
        assert "or two points and the origin" in panel.status.text(), panel.status.text()
        assert len(core.constraints_of(sketch)) == 1, core.constraints_of(sketch)

        # Three points and the origin is one too many, and the notes say so.
        panel._select(points=[first, second, 0], origin=True)
        panel._apply_constraint("Symmetric")
        assert "or two points and the origin" in panel.status.text(), panel.status.text()
        assert len(core.constraints_of(sketch)) == 1, core.constraints_of(sketch)
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_symmetric_button_refuses_the_same_three_points_twice():
    document = App.newDocument("panel_symmetric_twice")
    sketch = core.create(document)
    first = core.add_point(sketch, (-30, 0, 0))
    second = core.add_point(sketch, (30, 0, 0))
    middle = core.add_point(sketch, (0, 10, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(points=[first, second, middle])
        panel._apply_constraint("Symmetric")
        assert len(core.constraints_of(sketch)) == 1, core.constraints_of(sketch)
        dof = int(sketch.DoF)

        # The same three points the other way round are the same constraint.
        panel._select(points=[second, first, middle])
        panel._apply_constraint("Symmetric")
        assert len(core.constraints_of(sketch)) == 1, core.constraints_of(sketch)
        assert "already have a Symmetric" in panel.status.text(), panel.status.text()
        assert int(sketch.DoF) == dof, (sketch.DoF, dof)
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_dragging_a_symmetric_point_keeps_the_relation():
    """The live solve holds the symmetry while a point is dragged."""
    document = App.newDocument("panel_symmetric_drag")
    sketch = core.create(document)
    first = core.add_point(sketch, (-30, 0, 0))
    second = core.add_point(sketch, (30, 0, 0))
    middle = core.add_point(sketch, (0, 10, 0))
    core.add_constraint(
        sketch, {"type": "Symmetric", "refs": [first, second, middle]}
    )
    core.solve(sketch)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        drag(panel, tuple(sketch.Points[middle]), (0, 40, 0))
        points = [tuple(point) for point in sketch.Points]
        for axis in range(3):
            assert (
                abs(points[first][axis] + points[second][axis] - 2.0 * points[middle][axis])
                < 1e-6
            ), points
        assert sketch.SolvedOK, sketch.SolverMessage
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_symmetric_button_mirrors_two_points_about_a_segment():
    """Pick two points and a segment: the segment is the mirror line."""
    document = App.newDocument("panel_symmetric_line")
    sketch = core.create(document)
    first = core.add_point(sketch, (-20, -20, 0))
    second = core.add_point(sketch, (-15, -40, 0))
    line_start = core.add_point(sketch, (0, -30, 0))
    line_end = core.add_point(sketch, (40, -30, 0))
    line = core.add_segment(sketch, line_start, line_end)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        click(panel, (-20, -20, 0))
        click(panel, (-15, -40, 0), ctrl=True)
        click(panel, (20, -30, 0), ctrl=True)
        assert panel.selected_points == [first, second], panel.selected_points
        assert panel.selected_segments == [line], panel.selected_segments

        panel._apply_constraint("Symmetric")
        constraint = core.constraints_of(sketch)[0]
        assert constraint["type"] == "SymmetricLine", constraint
        assert constraint["refs"] == [first, second], constraint
        assert constraint["line"] == line, constraint
        assert (
            panel.constraint_list.item(0).text() == "Symmetric P1, P2 about line S1"
        ), panel.constraint_list.item(0).text()
        assert "mirrored about the line" in panel.status.text(), panel.status.text()

        # The middle of the pair is on the mirror line and the chord is square
        # to it, in all three axes.
        points = [tuple(point) for point in sketch.Points]
        middle = [
            (points[first][axis] + points[second][axis]) / 2.0 for axis in range(3)
        ]
        direction = [
            points[line_end][axis] - points[line_start][axis] for axis in range(3)
        ]
        offset = [middle[axis] - points[line_start][axis] for axis in range(3)]
        cross = [
            offset[1] * direction[2] - offset[2] * direction[1],
            offset[2] * direction[0] - offset[0] * direction[2],
            offset[0] * direction[1] - offset[1] * direction[0],
        ]
        assert max(abs(value) for value in cross) < 1e-6, (points, middle, cross)
        chord = [points[first][axis] - points[second][axis] for axis in range(3)]
        assert (
            abs(sum(chord[axis] * direction[axis] for axis in range(3))) < 1e-6
        ), (points, chord, direction)

        # The same pair the other way round, about the same line, is refused.
        panel._select(points=[second, first], segments=[line])
        panel._apply_constraint("Symmetric")
        assert len(core.constraints_of(sketch)) == 1, core.constraints_of(sketch)
        assert "already mirrored" in panel.status.text(), panel.status.text()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_symmetric_button_mirrors_a_line_about_another():
    """Two selected segments: the first line's ends mirror about the second."""
    document = App.newDocument("panel_symmetric_line_pair")
    sketch = core.create(document)
    pair_start = core.add_point(sketch, (-20, 0, 0))
    pair_end = core.add_point(sketch, (-20, -60, 0))
    pair = core.add_segment(sketch, pair_start, pair_end)
    line_start = core.add_point(sketch, (0, -30, 0))
    line_end = core.add_point(sketch, (40, -30, 0))
    line = core.add_segment(sketch, line_start, line_end)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        # The first segment is the pair and the second is the mirror, by click
        # order.  Click the pair away from its ends and from the crossing.
        click(panel, (-20, -15, 0))
        click(panel, (20, -30, 0), ctrl=True)
        assert panel.selected_segments == [pair, line], panel.selected_segments
        panel._apply_constraint("Symmetric")
        constraint = core.constraints_of(sketch)[0]
        assert constraint["type"] == "SymmetricLine", constraint
        assert constraint["refs"] == [pair_start, pair_end], constraint
        assert constraint["line"] == line, constraint
        assert (
            panel.constraint_list.item(0).text() == "Symmetric P1, P2 about line S2"
        ), panel.constraint_list.item(0).text()
        assert "mirrored about the line" in panel.status.text(), panel.status.text()

        points = [tuple(point) for point in sketch.Points]
        middle = [
            (points[pair_start][axis] + points[pair_end][axis]) / 2.0
            for axis in range(3)
        ]
        direction = [
            points[line_end][axis] - points[line_start][axis] for axis in range(3)
        ]
        offset = [middle[axis] - points[line_start][axis] for axis in range(3)]
        cross = [
            offset[1] * direction[2] - offset[2] * direction[1],
            offset[2] * direction[0] - offset[0] * direction[2],
            offset[0] * direction[1] - offset[1] * direction[0],
        ]
        assert max(abs(value) for value in cross) < 1e-6, (points, middle, cross)
        chord = [
            points[pair_start][axis] - points[pair_end][axis] for axis in range(3)
        ]
        assert (
            abs(sum(chord[axis] * direction[axis] for axis in range(3))) < 1e-6
        ), (points, chord, direction)
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_symmetric_button_refuses_degenerate_line_forms():
    document = App.newDocument("panel_symmetric_line_refuse")
    sketch = core.create(document)
    on_line = core.add_point(sketch, (20, -30, 0))
    off_line = core.add_point(sketch, (10, -10, 0))
    line_start = core.add_point(sketch, (0, -30, 0))
    line_end = core.add_point(sketch, (40, -30, 0))
    line = core.add_segment(sketch, line_start, line_end)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        # A point on the line is its own mirror, so the pair cannot be one.
        panel._select(points=[on_line, off_line], segments=[line])
        panel._apply_constraint("Symmetric")
        assert "own mirror" in panel.status.text(), panel.status.text()
        assert core.constraints_of(sketch) == [], core.constraints_of(sketch)

        # A shared end of a two-segment selection is on the mirror line too.
        shared = core.add_segment(sketch, line_start, off_line)
        panel._select(segments=[shared, line])
        panel._apply_constraint("Symmetric")
        assert "own mirror" in panel.status.text(), panel.status.text()
        assert core.constraints_of(sketch) == [], core.constraints_of(sketch)

        # Three points plus a segment is ambiguous.
        panel._select(points=[on_line, off_line, line_start], segments=[line])
        panel._apply_constraint("Symmetric")
        assert "also takes two points" in panel.status.text(), panel.status.text()
        assert core.constraints_of(sketch) == [], core.constraints_of(sketch)

        # A mirror segment with both ends on one spot has no line.
        document2 = App.newDocument("panel_symmetric_flat")
        sketch2 = core.create(document2)
        pair_a = core.add_point(sketch2, (-20, 0, 0))
        pair_b = core.add_point(sketch2, (20, 0, 0))
        flat_a = core.add_point(sketch2, (0, -20, 0))
        flat_b = core.add_point(sketch2, (0, -20, 0))
        flat = core.add_segment(sketch2, flat_a, flat_b)
        other = taskpanel.SketchTaskPanel(sketch2)
        other.open()
        try:
            other._select(points=[pair_a, pair_b], segments=[flat])
            other._apply_constraint("Symmetric")
            assert "no length" in other.status.text(), other.status.text()
            assert core.constraints_of(sketch2) == [], core.constraints_of(sketch2)
        finally:
            other.reject()
            App.closeDocument(document2.Name)
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_constraint_buttons_are_wired_by_label():
    """A button's label reaches the constraint it names, groups and all."""
    document = App.newDocument("panel_button_labels")
    sketch = core.create(document)
    first = core.add_point(sketch, (-20, 0, 0))
    second = core.add_point(sketch, (20, 0, 0))
    third = core.add_point(sketch, (0, 10, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original = QtWidgets.QInputDialog.getDouble
    try:
        def find(caption):
            for button in panel.form.findChildren(QtWidgets.QPushButton):
                if button.text() == caption:
                    return button
            raise AssertionError("no button " + caption)

        panel._select(points=[first, second, third])
        find("Symmetric").click()
        constraint = core.constraints_of(sketch)[0]
        assert constraint["type"] == "Symmetric", constraint
        assert constraint["refs"] == [first, second, third], constraint

        panel._select(points=[first])
        QtWidgets.QInputDialog.getDouble = staticmethod(
            lambda *args, **kwargs: (5.0, True)
        )
        find("Distance XY").click()
        added = core.constraints_of(sketch)[-1]
        assert added["type"] == "PlaneDistanceXY", added
        assert added["value"] == 5.0, added

        # The sketch plane is the fourth plane the panel measures from.
        panel._select(points=[third])
        find("Distance from sketch plane").click()
        added = core.constraints_of(sketch)[-1]
        assert added["type"] == "OnPlane", added
        assert added["value"] == 5.0, added
    finally:
        QtWidgets.QInputDialog.getDouble = original
        panel.reject()
        App.closeDocument(document.Name)


def test_a_two_point_constraint_stores_its_points_in_order():
    """The pick order of a constraint that has no use for it is canonical."""
    document = App.newDocument("panel_canonical_refs")
    sketch = core.create(document)
    first = core.add_point(sketch, (-20, 0, 0))
    second = core.add_point(sketch, (20, 0, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        click(panel, (20, 0, 0))
        click(panel, (-20, 0, 0), ctrl=True)
        assert panel.selected_points == [second, first], panel.selected_points
        panel._apply_constraint("AlignY")
        constraint = core.constraints_of(sketch)[0]
        assert constraint["type"] == "AlignY", constraint
        assert constraint["refs"] == [first, second], constraint
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_angle_refuses_a_segment_without_a_length():
    """A segment with both ends on one spot has no direction to angle."""
    document = App.newDocument("panel_angle_flat")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (20, 0, 0))
    core.add_point(sketch, (30, 0, 0))
    core.add_point(sketch, (30, 0, 0))
    core.add_segment(sketch, 0, 1)
    core.add_segment(sketch, 2, 3)

    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original = QtWidgets.QInputDialog.getDouble
    asked = []
    try:
        panel.selected_segments = [0, 1]
        QtWidgets.QInputDialog.getDouble = staticmethod(
            lambda *args, **kwargs: asked.append(args) or (30.0, True)
        )
        try:
            panel._apply_constraint("Angle")
        finally:
            QtWidgets.QInputDialog.getDouble = original
        assert asked == [], asked
        assert core.constraints_of(sketch) == [], core.constraints_of(sketch)
        assert "need a length" in panel.status.text(), panel.status.text()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_default_colours_are_visible_on_a_white_background():
    """White geometry on a white 3D background is invisible."""
    from freecad.Sketch3D import viewprovider

    document = App.newDocument("panel_colours")
    sketch = core.create(document)
    view_object = FakeViewObject(sketch)
    viewprovider.ViewProviderSketch(view_object)

    for name in ("LineColor", "PointColor"):
        colour = tuple(float(channel) for channel in getattr(view_object, name))[:3]
        brightness = sum(colour) / 3.0
        assert brightness < 0.85, (name, colour)
        # ...but not so dark that it disappears on the dark background either.
        assert brightness > 0.2, (name, colour)
        assert max(colour) - min(colour) > 0.3, (name, colour)

    App.closeDocument(document.Name)


def test_a_new_sketch_starts_with_ten_pixel_points():
    """Ten pixels across, so a point stands out from the two-pixel lines."""
    from freecad.Sketch3D import viewprovider

    document = App.newDocument("panel_point_size")
    sketch = core.create(document)

    fresh = FakeViewObject(sketch)
    viewprovider.ViewProviderSketch(fresh)
    assert float(fresh.PointSize) == 10.0, fresh.PointSize

    # A saved sketch restores its view provider through attach(), and that is
    # where the old six-pixel default is lifted.
    old = FakeViewObject(sketch)
    old.addProperty(
        "App::PropertyFloat", "PointSize", "Sketch", "Size of the sketch points"
    )
    old.PointSize = 6.0
    proxy = viewprovider.ViewProviderSketch(FakeViewObject(sketch))
    proxy.attach(old)
    assert float(old.PointSize) == 10.0, old.PointSize

    # The lift happens once: a size chosen afterwards stays as it is.
    old.PointSize = 6.0
    proxy.attach(old)
    assert float(old.PointSize) == 6.0, old.PointSize

    # A size the sketch already holds is left alone.
    chosen = FakeViewObject(sketch)
    chosen.addProperty(
        "App::PropertyFloat", "PointSize", "Sketch", "Size of the sketch points"
    )
    chosen.PointSize = 7.0
    viewprovider.ViewProviderSketch(chosen)
    assert float(chosen.PointSize) == 7.0, chosen.PointSize

    # The restored provider listens for clicks in the shared view: stop it, so
    # the callback list the other tests check is left as it was found.
    proxy._unwatch()
    App.closeDocument(document.Name)


def test_plane_distance_constraint_from_the_panel():
    document = App.newDocument("panel_plane_distance")
    sketch = core.create(document)
    index = core.add_point(sketch, (2, 3, 4))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()

    click(panel, (2, 3, 4))
    assert panel.selected_points == [index], panel.selected_points

    # The distance is asked for in a dialog; answer it without a GUI.
    original = QtWidgets.QInputDialog.getDouble
    QtWidgets.QInputDialog.getDouble = staticmethod(lambda *args, **kwargs: (12.0, True))
    try:
        panel._apply_constraint("PlaneDistanceYZ")
    finally:
        QtWidgets.QInputDialog.getDouble = original

    constraint = core.constraints_of(sketch)[-1]
    assert constraint["type"] == "PlaneDistanceYZ", constraint
    assert constraint["value"] == 12.0, constraint
    assert constraint["refs"] == [index], constraint
    assert abs(tuple(sketch.Points[index])[0] - 12.0) < 1e-6, tuple(sketch.Points[index])
    assert "YZ" in core.constraint_text(constraint, sketch), core.constraint_text(
        constraint, sketch
    )

    panel.reject()
    App.closeDocument(document.Name)


def test_the_sketch_plane_distance_button():
    """Distance from sketch plane asks for a value, and 0 holds the point on it."""
    document = App.newDocument("panel_sketch_plane_distance")
    normal = (1.0, 2.0, 3.0)
    length = math.sqrt(sum(component * component for component in normal))
    normal = tuple(component / length for component in normal)
    origin = (10.0, 20.0, 30.0)
    sketch = core.create(document, origin=origin, normal=normal)
    index = core.add_point(sketch, (12.0, 24.0, 40.0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        labels = [
            button.text()
            for button in panel.form.findChildren(QtWidgets.QPushButton)
        ]
        assert "Distance from sketch plane" in labels, labels
        assert "On sketch plane" not in labels, labels

        def height():
            point = tuple(sketch.Points[index])
            return sum(
                (point[axis] - origin[axis]) * normal[axis] for axis in range(3)
            )

        panel._select(points=[index])
        asked = []
        original = QtWidgets.QInputDialog.getDouble

        def apply(value):
            def respond(*args, **kwargs):
                asked.append((args[1], args[3]))
                return (value, True)

            QtWidgets.QInputDialog.getDouble = staticmethod(respond)
            try:
                panel._apply_constraint("OnPlane")
            finally:
                QtWidgets.QInputDialog.getDouble = original

        # A new row starts from the point's distance now, so OK keeps it.
        before = height()
        apply(4.0)
        assert [question for question, _value in asked] == [
            "Distance from the sketch plane"
        ], asked
        assert abs(asked[0][1] - before) < 1e-6, asked

        rows = core.constraints_of(sketch)
        assert len(rows) == 1, rows
        assert rows[0]["type"] == "OnPlane", rows[0]
        assert rows[0]["value"] == 4.0, rows[0]
        assert abs(height() - 4.0) < 1e-6, height()
        assert sketch.DoF == 2, sketch.DoF
        assert (
            panel.constraint_list.item(0).text() == "P1 is 4 from the sketch plane"
        ), panel.constraint_list.item(0).text()
        assert panel.status.text().startswith(
            "P1 is 4 from the sketch plane."
        ), panel.status.text()

        # Asking again changes the one row, and 0 puts the point back on it.
        apply(0.0)
        assert [question for question, _value in asked[1:]] == [
            "Change the distance from the sketch plane"
        ], asked
        assert abs(asked[1][1] - 4.0) < 1e-6, asked
        rows = core.constraints_of(sketch)
        assert len(rows) == 1, rows
        assert rows[0]["value"] == 0.0, rows[0]
        assert abs(height()) < 1e-6, height()
        assert (
            panel.constraint_list.item(0).text() == "P1 on the sketch plane"
        ), panel.constraint_list.item(0).text()
        assert panel.status.text().startswith(
            "P1 on the sketch plane."
        ), panel.status.text()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_asking_for_a_plane_distance_again_changes_it():
    """-5 asked for after a 5 crosses the plane instead of landing on it."""
    document = App.newDocument("panel_plane_distance_again")
    sketch = core.create(document)
    index = core.add_point(sketch, (2, 3, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        click(panel, (2, 3, 0))
        asked = []

        def answer(value):
            def respond(*args, **kwargs):
                asked.append((args[1], args[3]))
                return (value, True)

            return staticmethod(respond)

        def apply(value):
            original = QtWidgets.QInputDialog.getDouble
            QtWidgets.QInputDialog.getDouble = answer(value)
            try:
                panel._apply_constraint("PlaneDistanceXY")
            finally:
                QtWidgets.QInputDialog.getDouble = original

        apply(5.0)
        point = tuple(sketch.Points[index])
        assert abs(point[2] - 5.0) < 1e-6, point

        # The same button, the opposite sign: one constraint, the other side.
        apply(-5.0)
        assert asked == [
            ("Distance to the XY plane", 0.0),
            ("Change the distance to the XY plane", 5.0),
        ], asked

        constraints = core.constraints_of(sketch)
        assert len(constraints) == 1, constraints
        assert constraints[0]["type"] == "PlaneDistanceXY", constraints[0]
        assert constraints[0]["value"] == -5.0, constraints[0]
        point = tuple(sketch.Points[index])
        assert abs(point[2] + 5.0) < 1e-6, point
        assert "Cannot satisfy" not in panel.status.text(), panel.status.text()
        assert panel.status.text().startswith(
            "P1 is -5 from the global XY plane."
        ), panel.status.text()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_zero_plane_distance_pins_a_point_to_the_global_plane():
    """Entering 0 on Distance XY is a plane constraint, not a bad dimension."""
    document = App.newDocument("panel_zero_plane_distance")
    normal = (1.0, 2.0, 3.0)
    length = math.sqrt(sum(component * component for component in normal))
    normal = tuple(component / length for component in normal)
    sketch = core.create(document, origin=(10.0, 20.0, 30.0), normal=normal)
    index = core.add_point(sketch, (12.0, 24.0, 40.0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(points=[index])
        original = QtWidgets.QInputDialog.getDouble
        QtWidgets.QInputDialog.getDouble = staticmethod(
            lambda *args, **kwargs: (0.0, True)
        )
        try:
            panel._apply_constraint("PlaneDistanceXY")
        finally:
            QtWidgets.QInputDialog.getDouble = original

        rows = core.constraints_of(sketch)
        assert len(rows) == 1, rows
        assert rows[0]["type"] == "PlaneDistanceXY", rows[0]
        assert rows[0]["value"] == 0.0, rows[0]
        assert abs(tuple(sketch.Points[index])[2]) < 1e-7, tuple(sketch.Points[index])
        assert sketch.DoF == 2, sketch.DoF
        assert (
            panel.constraint_list.item(0).text() == "P1 on the global XY plane"
        ), panel.constraint_list.item(0).text()

        # Asking again keeps the row and says the same thing in the status.
        original = QtWidgets.QInputDialog.getDouble
        QtWidgets.QInputDialog.getDouble = staticmethod(
            lambda *args, **kwargs: (0.0, True)
        )
        try:
            panel._apply_constraint("PlaneDistanceXY")
        finally:
            QtWidgets.QInputDialog.getDouble = original
        assert panel.status.text().startswith(
            "P1 on the global XY plane."
        ), panel.status.text()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_duplicate_plane_distance_is_collapsed_by_the_next_edit():
    """A sketch left with 5 and -5 by the old dialog is cleaned up as it moves."""
    document = App.newDocument("panel_plane_distance_dupes")
    sketch = core.create(document)
    index = core.add_point(sketch, (2, 3, 0))
    core.add_constraint(
        sketch, {"type": "PlaneDistanceXY", "refs": [index], "value": 5.0}
    )
    core.add_constraint(
        sketch, {"type": "PlaneDistanceXY", "refs": [index], "value": -5.0}
    )
    core.solve(sketch, recompute=True)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        click(panel, tuple(sketch.Points[index]))
        original = QtWidgets.QInputDialog.getDouble
        QtWidgets.QInputDialog.getDouble = staticmethod(
            lambda *args, **kwargs: (3.0, True)
        )
        try:
            panel._apply_constraint("PlaneDistanceXY")
        finally:
            QtWidgets.QInputDialog.getDouble = original

        constraints = core.constraints_of(sketch)
        assert len(constraints) == 1, constraints
        assert constraints[0]["value"] == 3.0, constraints[0]
        point = tuple(sketch.Points[index])
        assert abs(point[2] - 3.0) < 1e-6, point
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_editing_a_duplicate_plane_distance_from_the_list_keeps_one():
    """The list's Edit leaves one measurement too, not two that average."""
    document = App.newDocument("panel_plane_distance_edit_dupes")
    sketch = core.create(document)
    index = core.add_point(sketch, (2, 3, 0))
    core.add_constraint(
        sketch, {"type": "PlaneDistanceXY", "refs": [index], "value": 5.0}
    )
    core.add_constraint(
        sketch, {"type": "PlaneDistanceXY", "refs": [index], "value": -5.0}
    )
    core.solve(sketch, recompute=True)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel.constraint_list.setCurrentRow(0)
        original = QtWidgets.QInputDialog.getDouble
        QtWidgets.QInputDialog.getDouble = staticmethod(
            lambda *args, **kwargs: (3.0, True)
        )
        try:
            panel.edit_button.click()
        finally:
            QtWidgets.QInputDialog.getDouble = original

        constraints = core.constraints_of(sketch)
        assert len(constraints) == 1, constraints
        assert constraints[0]["type"] == "PlaneDistanceXY", constraints[0]
        assert constraints[0]["value"] == 3.0, constraints[0]
        point = tuple(sketch.Points[index])
        assert abs(point[2] - 3.0) < 1e-6, point
        assert "Cannot satisfy" not in panel.status.text(), panel.status.text()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_duplicate_plane_distances_around_another_constraint_are_collapsed():
    """Removal has to cope with the duplicates not being next to each other."""
    document = App.newDocument("panel_plane_distance_split_dupes")
    sketch = core.create(document)
    index = core.add_point(sketch, (2, 3, 0))
    core.add_constraint(
        sketch, {"type": "PlaneDistanceXY", "refs": [index], "value": 5.0}
    )
    core.add_constraint(
        sketch, {"type": "PlaneDistanceXZ", "refs": [index], "value": 3.0}
    )
    core.add_constraint(
        sketch, {"type": "PlaneDistanceXY", "refs": [index], "value": -5.0}
    )
    core.solve(sketch, recompute=True)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        click(panel, (2, 3, 0))
        original = QtWidgets.QInputDialog.getDouble
        QtWidgets.QInputDialog.getDouble = staticmethod(
            lambda *args, **kwargs: (4.0, True)
        )
        try:
            panel._apply_constraint("PlaneDistanceXY")
        finally:
            QtWidgets.QInputDialog.getDouble = original

        constraints = core.constraints_of(sketch)
        assert len(constraints) == 2, constraints
        assert constraints[0]["type"] == "PlaneDistanceXY", constraints
        assert constraints[0]["value"] == 4.0, constraints
        assert constraints[1]["type"] == "PlaneDistanceXZ", constraints
        point = tuple(sketch.Points[index])
        assert abs(point[2] - 4.0) < 1e-6, point
        assert abs(point[1] - 3.0) < 1e-6, point
        assert "Cannot satisfy" not in panel.status.text(), panel.status.text()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_plane_distance_dialog_offers_the_constraint_value():
    """The number offered is the constraint's, even when the point drifted."""
    document = App.newDocument("panel_plane_distance_offer")
    sketch = core.create(document)
    index = core.add_point(sketch, (2, 3, 0))
    core.add_constraint(
        sketch, {"type": "PlaneDistanceXY", "refs": [index], "value": 7.0}
    )
    core.add_constraint(
        sketch, {"type": "Lock", "refs": [index], "value": [2.0, 3.0, 3.5]}
    )
    core.solve(sketch, recompute=True)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        click(panel, tuple(sketch.Points[index]))
        asked = []
        original = QtWidgets.QInputDialog.getDouble

        def answer(*args, **kwargs):
            asked.append(args[3])
            return (0.0, False)

        QtWidgets.QInputDialog.getDouble = staticmethod(answer)
        try:
            panel._apply_constraint("PlaneDistanceXY")
        finally:
            QtWidgets.QInputDialog.getDouble = original

        assert asked == [7.0], asked
        constraints = core.constraints_of(sketch)
        assert constraints[0]["value"] == 7.0, constraints[0]
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_panel_toggles_construction_geometry():
    document = App.newDocument("panel_construction")
    document.UndoMode = 1
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (0, 10, 0))
    core.add_segment(sketch, 0, 1)
    core.add_segment(sketch, 0, 2)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        # Nothing selected: the button is the drawing mode, not an edit, and
        # it says so; pressing it again turns the mode off.
        panel.construction_button.click()
        assert panel.construction_mode
        assert "New points, segments, arcs and circles" in panel.status.text(), (
            panel.status.text()
        )
        assert core.construction(sketch, "Segment") == [False, False]
        panel.construction_button.click()
        assert not panel.construction_mode

        # The origin has no construction state: the press says so, and leaves
        # the drawing mode alone.
        panel._select(origin=True)
        panel.construction_button.click()
        assert not panel.construction_mode
        assert not panel.construction_button.isChecked()
        assert "origin" in panel.status.text(), panel.status.text()

        panel._select(segments=[0])
        panel.construction_button.click()
        assert core.construction(sketch, "Segment") == [True, False]
        assert (
            "1 element(s) are now construction geometry." in panel.status.text()
        ), panel.status.text()
        assert "construction" in panel.selection_label.text(), (
            panel.selection_label.text()
        )

        # A mixed selection all becomes construction, then all ordinary again.
        panel._select(segments=[0, 1], points=[2])
        panel.construction_button.click()
        assert core.construction(sketch, "Segment") == [True, True]
        assert core.construction(sketch, "Point") == [False, False, True]
        assert "3 element(s) are now construction" in panel.status.text(), (
            panel.status.text()
        )
        panel.construction_button.click()
        assert core.construction(sketch, "Segment") == [False, False]
        assert core.construction(sketch, "Point") == [False, False, False]
        assert "ordinary geometry" in panel.status.text(), panel.status.text()

        # Each press is a single undo step.
        panel._select(segments=[1])
        panel.construction_button.click()
        assert core.construction(sketch, "Segment") == [False, True]
        document.undo()
        assert core.construction(sketch, "Segment") == [False, False], core.construction(
            sketch, "Segment"
        )
        document.redo()
        assert core.construction(sketch, "Segment") == [False, True], core.construction(
            sketch, "Segment"
        )
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_construction_mode_makes_new_geometry_construction():
    """With nothing selected the button is the drawing mode, as in the sketcher."""
    document = App.newDocument("panel_construction_mode")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel.construction_button.click()
        assert panel.construction_mode
        assert panel.construction_button.isChecked()
        assert "construction geometry" in panel.status.text(), panel.status.text()

        panel._set_tool("point")
        panel._handle_click(screen_of((2, 2, 0)))
        assert core.construction(sketch, "Point") == [True], core.construction(
            sketch, "Point"
        )

        panel._set_tool("polyline")
        panel._handle_click(screen_of((20, 0, 0)))
        panel._handle_click(screen_of((40, 0, 0)))
        assert core.construction(sketch, "Segment") == [True], core.construction(
            sketch, "Segment"
        )
        assert core.construction(sketch, "Point") == [True, True, True]
        document.recompute()
        assert len(sketch.Shape.Edges) == 0, sketch.Shape.Edges

        # What was just drawn is selected, so the button edits that; clear the
        # selection and it is the mode again.
        panel._select()
        panel.construction_button.click()
        assert not panel.construction_mode
        panel._set_tool("point")
        panel._handle_click(screen_of((30, 30, 0)))
        assert core.construction(sketch, "Point") == [True, True, True, False]
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_an_undo_that_takes_the_selection_away_is_survivable():
    """A stale selected index must not be read after the geometry is gone."""
    document = App.newDocument("panel_construction_undo_selection")
    document.UndoMode = 1
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._set_tool("point")
        panel._handle_click(screen_of((5, 5, 0)))
        assert len(sketch.Points) == 1 and panel.selected_points == [0]

        document.undo()
        assert len(sketch.Points) == 0, sketch.Points
        panel._update_ui()
        assert panel.selected_points == [], panel.selected_points
        assert "Selected: nothing" in panel.selection_label.text(), (
            panel.selection_label.text()
        )
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_freecad_selection_names_skip_construction_geometry():
    """Edge1 and Vertex1 are the first ones in the shape, not in the sketch."""
    from freecad.Sketch3D import viewprovider

    document = App.newDocument("panel_construction_names")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (20, 0, 0))
    core.add_segment(sketch, 0, 1)
    core.add_segment(sketch, 1, 2)
    core.toggle_construction(sketch, segments=[0], points=[0])
    document.recompute()
    assert sketch.getSubObjects() == (
        "Edge1",
        "Vertex1",
        "Vertex2",
    ), sketch.getSubObjects()

    view_object = FakeViewObject(sketch)
    proxy = viewprovider.ViewProviderSketch(view_object)
    proxy.attach(view_object)
    original = _GUI.Selection.getSelectionEx
    try:
        _GUI.Selection.getSelectionEx = lambda: [
            types.SimpleNamespace(Object=sketch, SubElementNames=["Edge1"])
        ]
        proxy._read_selection()
        assert proxy.freecad_segments == [1], proxy.freecad_segments

        _GUI.Selection.getSelectionEx = lambda: [
            types.SimpleNamespace(Object=sketch, SubElementNames=["Vertex1"])
        ]
        proxy._read_selection()
        assert proxy.freecad_points == [1], proxy.freecad_points
    finally:
        _GUI.Selection.getSelectionEx = original
        App.closeDocument(document.Name)


def test_a_closed_sketch_click_replaces_unless_ctrl_is_held():
    """Outside the panel, clicks use FreeCAD's select-one and Ctrl-add rule."""
    from freecad.Sketch3D import viewprovider

    document = App.newDocument("panel_closed_selection")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (40, 0, 0))
    core.add_point(sketch, (80, 0, 0))
    core.add_segment(sketch, 0, 1)
    core.add_segment(sketch, 1, 2)
    document.recompute()

    view_object = FakeViewObject(sketch)
    proxy = viewprovider.ViewProviderSketch(view_object)
    proxy.attach(view_object)

    original = _GUI.Selection
    fake = FakeSelection()
    _GUI.Selection = fake

    def mouse(point, ctrl=False, state="DOWN"):
        proxy._on_mouse(FakeInfo(screen_of(point), ctrl=ctrl, state=state))

    def click_at(point, ctrl=False):
        mouse(point, ctrl, "DOWN")
        mouse(point, ctrl, "UP")
        _app.processEvents()

    try:
        click_at((20, 0, 0))
        assert [name for _obj, name in fake.pairs] == ["Edge1"], fake.pairs

        click_at((60, 0, 0))
        assert [name for _obj, name in fake.pairs] == ["Edge2"], fake.pairs

        click_at((20, 0, 0), ctrl=True)
        assert [name for _obj, name in fake.pairs] == ["Edge2", "Edge1"], fake.pairs

        click_at((20, 0, 0), ctrl=True)
        assert [name for _obj, name in fake.pairs] == ["Edge2"], fake.pairs

        click_at((1000, 1000, 0))
        assert fake.pairs == [], fake.pairs
    finally:
        proxy.detach()
        _GUI.Selection = original
        App.closeDocument(document.Name)


def test_a_single_wire_click_takes_the_whole_sketch():
    """With SingleWire on, one click selects the whole path, not one edge."""
    from freecad.Sketch3D import viewprovider

    document = App.newDocument("panel_single_wire_selection")
    sketch = core.create(document)
    for x in (0, 40, 80):
        core.add_point(sketch, (x, 0, 0))
    core.add_segment(sketch, 0, 1)
    core.add_segment(sketch, 1, 2)
    sketch.SingleWire = True
    document.recompute()
    assert sketch.Shape.ShapeType == "Wire", sketch.Shape

    view_object = FakeViewObject(sketch)
    proxy = viewprovider.ViewProviderSketch(view_object)
    proxy.attach(view_object)

    original = _GUI.Selection
    fake = FakeSelection()
    _GUI.Selection = fake

    def click_at(point, ctrl=False):
        proxy._on_mouse(FakeInfo(screen_of(point), ctrl=ctrl, state="DOWN"))
        proxy._on_mouse(FakeInfo(screen_of(point), ctrl=ctrl, state="UP"))
        _app.processEvents()

    try:
        click_at((20, 0, 0))
        target = proxy._select_target()
        assert fake.pairs == [(target, "")], fake.pairs

        # Every visible element lights up when the whole path is selected.
        proxy._read_selection()
        assert proxy.freecad_segments == [0, 1], proxy.freecad_segments
        assert proxy.freecad_points == [0, 1, 2], proxy.freecad_points

        # A Ctrl pick replaces the whole path with the element it picks.
        click_at((20, 0, 0), ctrl=True)
        assert fake.pairs == [(target, "Edge1")], fake.pairs

        # Ctrl keeps the element picks, so a line and its endpoint can still
        # be selected together for a new 2D sketch normal to the edge.
        click_at((1000, 1000, 0))
        click_at((20, 0, 0), ctrl=True)
        click_at((0, 0, 0), ctrl=True)
        assert fake.pairs == [(target, "Edge1"), (target, "Vertex1")], fake.pairs

        # A binder of the sketch has its own view provider: its plain edge pick
        # is changed into a whole-binder pick, which a PartDesign pipe accepts.
        try:
            import PartDesign  # noqa: F401
        except Exception:
            PartDesign = None
        if PartDesign is not None:
            binder = document.addObject("PartDesign::SubShapeBinder", "Binder")
            binder.Support = [(sketch, [])]
            document.recompute()
            assert binder.Shape.ShapeType == "Wire", binder.Shape
            proxy._last_click_ctrl = False
            proxy._last_click_time = viewprovider.time.monotonic()
            fake.pairs = [(binder, "Edge1")]
            proxy.addSelection(document.Name, binder, "Edge1")
            _app.processEvents()
            assert fake.pairs == [(binder, "")], fake.pairs

            # A Ctrl-click on a binder edge stays an element pick.
            proxy._last_click_ctrl = True
            proxy._last_click_time = viewprovider.time.monotonic()
            fake.pairs = [(binder, "Edge1"), (binder, "Vertex1")]
            proxy.addSelection(document.Name, binder, "Edge1")
            _app.processEvents()
            assert fake.pairs == [(binder, "Edge1"), (binder, "Vertex1")], fake.pairs

        # Without SingleWire the same click picks one edge again.
        sketch.SingleWire = False
        document.recompute()
        click_at((20, 0, 0))
        assert fake.pairs == [(target, "Edge1")], fake.pairs
    finally:
        proxy.detach()
        _GUI.Selection = original
        App.closeDocument(document.Name)


def test_a_branch_keeps_element_clicks():
    """A sketch that did not become a wire still picks one element per click."""
    from freecad.Sketch3D import viewprovider

    document = App.newDocument("panel_branch_selection")
    sketch = core.create(document)
    for point in ((0, 0, 0), (40, 0, 0), (80, 0, 0), (40, 20, 0)):
        core.add_point(sketch, point)
    core.add_segment(sketch, 0, 1)
    core.add_segment(sketch, 1, 2)
    core.add_segment(sketch, 1, 3)
    sketch.SingleWire = True
    document.recompute()
    assert sketch.Shape.ShapeType == "Compound", sketch.Shape

    view_object = FakeViewObject(sketch)
    proxy = viewprovider.ViewProviderSketch(view_object)
    proxy.attach(view_object)

    original = _GUI.Selection
    fake = FakeSelection()
    _GUI.Selection = fake
    try:
        proxy._on_mouse(FakeInfo(screen_of((20, 0, 0)), state="DOWN"))
        proxy._on_mouse(FakeInfo(screen_of((20, 0, 0)), state="UP"))
        _app.processEvents()
        assert fake.pairs == [(proxy._select_target(), "Edge1")], fake.pairs
    finally:
        proxy.detach()
        _GUI.Selection = original
        App.closeDocument(document.Name)


def test_the_panel_follows_an_undo_made_outside_it():
    """Undo from the menu or the keyboard is still the panel's business."""
    document = App.newDocument("panel_construction_undo_label")
    document.UndoMode = 1
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (10, 0, 0))
    core.add_segment(sketch, first, second)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(segments=[0])
        panel.construction_button.click()
        document.recompute()
        assert core.construction(sketch, "Segment") == [True]
        assert "construction" in panel.selection_label.text(), (
            panel.selection_label.text()
        )

        # Undo behind the panel's back, the way Ctrl+Z does.
        document.undo()
        document.recompute()
        assert core.construction(sketch, "Segment") == [False], core.construction(
            sketch, "Segment"
        )
        # The document observer has told the panel, so the label tells the
        # truth again - and so does the press that follows it.
        assert "construction" not in panel.selection_label.text(), (
            panel.selection_label.text()
        )
        panel.construction_button.click()
        assert core.construction(sketch, "Segment") == [True], core.construction(
            sketch, "Segment"
        )
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_construction_geometry_is_still_picked_and_constrained_in_the_panel():
    """Scaffolding is picked in the panel, so it can be toggled back and used."""
    document = App.newDocument("panel_construction_pick")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (40, 0, 0))
    core.add_point(sketch, (0, 40, 0))
    core.add_segment(sketch, 0, 1)
    core.add_segment(sketch, 0, 2)
    core.toggle_construction(sketch, segments=[0])
    document.recompute()
    assert len(sketch.Shape.Edges) == 1, sketch.Shape.Edges
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        # Away from the two ends, so the point snap does not win the click.
        screen = screen_of((20, 1, 0))
        assert panel._nearest_segment(screen) == 0, panel._nearest_segment(screen)
        panel._handle_click(screen)
        assert panel.selected_segments == [0], panel.selected_segments

        # A constraint still applies to it: it is solved like the rest.
        original = QtWidgets.QInputDialog.getDouble
        QtWidgets.QInputDialog.getDouble = staticmethod(
            lambda *args, **kwargs: (20.0, True)
        )
        try:
            panel._apply_constraint("Distance")
        finally:
            QtWidgets.QInputDialog.getDouble = original
        length = (
            App.Vector(*sketch.Points[0]) - App.Vector(*sketch.Points[1])
        ).Length
        assert abs(length - 20.0) < 1e-6, length
        assert len(sketch.Shape.Edges) == 1, sketch.Shape.Edges
        assert core.construction(sketch, "Segment") == [True, False]
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_distance_on_a_segment_from_the_panel():
    """The Distance/Length button dimensions a selected line by its length."""
    document = App.newDocument("panel_segment_distance")
    sketch = core.create(document)
    start = core.add_point(sketch, (0, 0, 0))
    end = core.add_point(sketch, (10, 0, 0))
    index = core.add_segment(sketch, start, end)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()

    # The button says it measures a length as well as a distance.
    buttons = {
        button.text(): button
        for button in panel.form.findChildren(QtWidgets.QPushButton)
    }
    assert "Distance/Length" in buttons, sorted(buttons)
    assert "Distance" not in buttons, sorted(buttons)

    # Pressing it with the line selected asks for a length, not a distance
    # between two points, and dimensions the line's length.
    panel.selected_segments = [index]
    asked = []

    def answer(*args, **kwargs):
        asked.append((args[1], args[2]))
        return (17.0, True)

    original = QtWidgets.QInputDialog.getDouble
    QtWidgets.QInputDialog.getDouble = staticmethod(answer)
    try:
        buttons["Distance/Length"].click()
    finally:
        QtWidgets.QInputDialog.getDouble = original
    assert asked == [("Length", "Length of the selected segment:")], asked

    constraint = core.constraints_of(sketch)[-1]
    assert constraint["type"] == "Distance", constraint
    assert sorted(constraint["refs"]) == [start, end], constraint
    assert constraint["value"] == 17.0, constraint
    length = (App.Vector(*sketch.Points[end]) - App.Vector(*sketch.Points[start])).Length
    assert abs(length - 17.0) < 1e-6, length

    # A wrong selection names the button that was pressed, not the stored type.
    panel._select()
    panel._apply_constraint("Distance")
    assert "Distance/Length" in panel.status.text(), panel.status.text()

    panel.reject()
    App.closeDocument(document.Name)


def test_editing_a_constraint_from_the_panel():
    """The Edit button changes a value instead of deleting the constraint."""
    document = App.newDocument("panel_edit_constraint")
    sketch = core.create(document)
    start = core.add_point(sketch, (0, 0, 0))
    end = core.add_point(sketch, (10, 0, 0))
    core.add_segment(sketch, start, end)
    core.add_constraint(
        sketch, {"type": "Lock", "refs": [start], "value": [0.0, 0.0, 0.0]}
    )
    index = core.add_constraint(
        sketch, {"type": "Distance", "refs": [start, end], "value": 10.0}
    )
    core.solve(sketch, recompute=True)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    panel.constraint_list.setCurrentRow(index)

    asked = []

    def answer(*args, **kwargs):
        asked.append((args[1], args[3], args[4], args[5]))
        return (25.0, True)

    original = QtWidgets.QInputDialog.getDouble
    QtWidgets.QInputDialog.getDouble = staticmethod(answer)
    try:
        panel.edit_button.click()
    finally:
        QtWidgets.QInputDialog.getDouble = original

    # The dialog offered the value the constraint has now.
    assert asked == [("Edit Distance/Length", 10.0, 0.0, 1e9)], asked
    constraint = core.constraints_of(sketch)[index]
    assert constraint["value"] == 25.0, constraint
    assert constraint["refs"] == [start, end], constraint
    assert "25" in panel.constraint_list.item(index).text(), (
        panel.constraint_list.item(index).text()
    )
    length = (App.Vector(*sketch.Points[end]) - App.Vector(*sketch.Points[start])).Length
    assert abs(length - 25.0) < 1e-6, length

    # A double click on the row edits it too.
    panel.constraint_list.setCurrentRow(index)
    original = QtWidgets.QInputDialog.getDouble
    QtWidgets.QInputDialog.getDouble = staticmethod(lambda *args, **kwargs: (12.5, True))
    try:
        panel.constraint_list.itemDoubleClicked.emit(panel.constraint_list.item(index))
    finally:
        QtWidgets.QInputDialog.getDouble = original
    assert core.constraints_of(sketch)[index]["value"] == 12.5, core.constraints_of(
        sketch
    )[index]

    # A constraint that is not a measurement says so instead of asking.
    panel.constraint_list.setCurrentRow(0)
    panel._edit_constraint()
    assert "Edit works on a distance, an angle or a radius" in panel.status.text(), (
        panel.status.text()
    )

    # A plane distance is edited as a signed value, the way it is added.
    asked.clear()
    original = QtWidgets.QInputDialog.getDouble
    QtWidgets.QInputDialog.getDouble = staticmethod(answer)
    try:
        panel._ask_value("PlaneDistanceXY", -4.0, "Edit Distance XY")
    finally:
        QtWidgets.QInputDialog.getDouble = original
    assert asked == [("Edit Distance XY", -4.0, -1e9, 1e9)], asked

    panel.reject()
    App.closeDocument(document.Name)


def test_growing_a_distance_from_a_tie():
    """A Distance edited up from zero pulls the touching points apart again."""
    document = App.newDocument("panel_grow_distance")
    sketch = core.create(document)
    start = core.add_point(sketch, (0, 0, 0))
    end = core.add_point(sketch, (0, 0, 0))
    core.add_segment(sketch, start, end)
    core.add_constraint(
        sketch, {"type": "Lock", "refs": [start], "value": [0.0, 0.0, 0.0]}
    )
    index = core.add_constraint(
        sketch, {"type": "Distance", "refs": [start, end], "value": 0.0}
    )
    core.solve(sketch, recompute=True)
    assert sketch.FullyConstrained, sketch.SolverMessage
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    panel.constraint_list.setCurrentRow(index)

    original = QtWidgets.QInputDialog.getDouble
    QtWidgets.QInputDialog.getDouble = staticmethod(lambda *args, **kwargs: (40.0, True))
    try:
        panel.edit_button.click()
    finally:
        QtWidgets.QInputDialog.getDouble = original

    constraint = core.constraints_of(sketch)[index]
    assert constraint["value"] == 40.0, constraint
    length = (App.Vector(*sketch.Points[end]) - App.Vector(*sketch.Points[start])).Length
    assert abs(length - 40.0) < 1e-6, length
    # Back on the circle the length leaves: the tie itself is gone.
    assert sketch.DoF == 2, sketch.DoF
    assert not sketch.FullyConstrained, sketch.SolverMessage

    panel.reject()
    App.closeDocument(document.Name)


def test_editing_an_angle_from_the_panel():
    """An angle is edited in degrees, the way it is added."""
    document = App.newDocument("panel_edit_angle")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    along_x = core.add_point(sketch, (10, 0, 0))
    along_y = core.add_point(sketch, (0, 10, 0))
    first = core.add_segment(sketch, corner, along_x)
    second = core.add_segment(sketch, corner, along_y)
    core.add_constraint(
        sketch, {"type": "Lock", "refs": [corner], "value": [0.0, 0.0, 0.0]}
    )
    index = core.add_constraint(
        sketch, {"type": "Angle", "refs": [first, second], "value": 90.0}
    )
    core.solve(sketch, recompute=True)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    panel.constraint_list.setCurrentRow(index)

    asked = []

    def answer(*args, **kwargs):
        asked.append((args[1], args[2], args[3], args[5]))
        return (60.0, True)

    original = QtWidgets.QInputDialog.getDouble
    QtWidgets.QInputDialog.getDouble = staticmethod(answer)
    try:
        panel.edit_button.click()
    finally:
        QtWidgets.QInputDialog.getDouble = original

    assert asked == [
        ("Edit Angle", "Angle between the two segments, in degrees:", 90.0, 180.0)
    ], asked
    constraint = core.constraints_of(sketch)[index]
    assert constraint["value"] == 60.0, constraint
    assert constraint["refs"] == [first, second], constraint
    angle = core.segment_angle(sketch, first, second)[0]
    assert abs(angle - 60.0) < 1e-6, angle
    # The edited row stays selected, ready for another value.
    assert panel.constraint_list.currentRow() == index, panel.constraint_list.currentRow()

    panel.reject()
    App.closeDocument(document.Name)


def test_undoing_an_edit_takes_the_geometry_back():
    """One edit is one undo: the value and the points it moved come back."""
    document = App.newDocument("panel_undo_edit")
    document.UndoMode = 1
    sketch = core.create(document)
    start = core.add_point(sketch, (0, 0, 0))
    end = core.add_point(sketch, (10, 0, 0))
    core.add_segment(sketch, start, end)
    core.add_constraint(
        sketch, {"type": "Lock", "refs": [start], "value": [0.0, 0.0, 0.0]}
    )
    index = core.add_constraint(
        sketch, {"type": "Distance", "refs": [start, end], "value": 10.0}
    )
    core.solve(sketch, recompute=True)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    panel.constraint_list.setCurrentRow(index)

    original = QtWidgets.QInputDialog.getDouble
    QtWidgets.QInputDialog.getDouble = staticmethod(lambda *args, **kwargs: (30.0, True))
    try:
        panel.edit_button.click()
    finally:
        QtWidgets.QInputDialog.getDouble = original
    length = (App.Vector(*sketch.Points[end]) - App.Vector(*sketch.Points[start])).Length
    assert abs(length - 30.0) < 1e-6, length

    document.undo()
    constraint = core.constraints_of(sketch)[index]
    assert constraint["value"] == 10.0, constraint
    length = (App.Vector(*sketch.Points[end]) - App.Vector(*sketch.Points[start])).Length
    assert abs(length - 10.0) < 1e-6, length

    panel.reject()
    App.closeDocument(document.Name)


def test_the_fully_constrained_sketch_turns_green():
    """The view draws the geometry green once the solve leaves no freedom."""
    from freecad.Sketch3D import nodes as scene_nodes
    from freecad.Sketch3D import viewprovider

    document = App.newDocument("panel_fully_constrained")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (10, 0, 0))
    core.add_segment(sketch, first, second)
    core.add_constraint(
        sketch, {"type": "Lock", "refs": [first], "value": [0.0, 0.0, 0.0]}
    )
    core.add_constraint(
        sketch, {"type": "Lock", "refs": [second], "value": [10.0, 0.0, 0.0]}
    )
    core.solve(sketch, recompute=True)
    assert sketch.FullyConstrained, sketch.SolverMessage

    view_object = FakeViewObject(sketch)
    proxy = viewprovider.ViewProviderSketch(view_object)
    proxy.attach(view_object)
    proxy.refresh()
    colours = scene_colours(proxy.nodes.geometry_root)
    assert colours and close_to(colours[0], scene_nodes.CONSTRAINED_COLOR), colours

    # Freeing a point takes the colour back, refreshed by the watched property.
    core.remove_constraint(sketch, 1)
    core.solve(sketch, recompute=True)
    assert not sketch.FullyConstrained
    proxy.updateData(sketch, "FullyConstrained")
    colours = scene_colours(proxy.nodes.geometry_root)
    assert close_to(colours[0], scene_nodes.COLORS["line"]), colours

    # Leave the shared fake view as this test found it.
    proxy.detach()
    App.closeDocument(document.Name)


def test_undoing_an_added_constraint_takes_the_geometry_back():
    """Adding a constraint is one edit too, so undo takes the length back."""
    document = App.newDocument("panel_undo_add")
    document.UndoMode = 1
    sketch = core.create(document)
    start = core.add_point(sketch, (0, 0, 0))
    end = core.add_point(sketch, (10, 0, 0))
    core.add_segment(sketch, start, end)
    core.add_constraint(
        sketch, {"type": "Lock", "refs": [start], "value": [0.0, 0.0, 0.0]}
    )
    core.solve(sketch, recompute=True)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()

    panel.selected_segments = [0]
    original = QtWidgets.QInputDialog.getDouble
    QtWidgets.QInputDialog.getDouble = staticmethod(lambda *args, **kwargs: (40.0, True))
    try:
        panel._apply_constraint("Distance")
    finally:
        QtWidgets.QInputDialog.getDouble = original
    assert len(core.constraints_of(sketch)) == 2, core.constraints_of(sketch)
    length = (App.Vector(*sketch.Points[end]) - App.Vector(*sketch.Points[start])).Length
    assert abs(length - 40.0) < 1e-6, length

    document.undo()
    assert len(core.constraints_of(sketch)) == 1, core.constraints_of(sketch)
    length = (App.Vector(*sketch.Points[end]) - App.Vector(*sketch.Points[start])).Length
    assert abs(length - 10.0) < 1e-6, length

    panel.reject()
    App.closeDocument(document.Name)


def test_fillet_from_the_panel():
    document = App.newDocument("panel_fillet")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    along_x = core.add_point(sketch, (10, 0, 0))
    along_y = core.add_point(sketch, (0, 10, 0))
    first = core.add_segment(sketch, corner, along_x)
    second = core.add_segment(sketch, corner, along_y)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()

    # Nothing selected: the button says what it needs instead of doing anything.
    panel._apply_fillet()
    assert "two connected segments" in panel.status.text(), panel.status.text()

    panel.selected_segments = [first, second]
    original = QtWidgets.QInputDialog.getDouble
    QtWidgets.QInputDialog.getDouble = staticmethod(lambda *args, **kwargs: (3.0, True))
    try:
        panel._apply_fillet()
    finally:
        QtWidgets.QInputDialog.getDouble = original

    assert len(core.segments(sketch)) == 2, core.segments(sketch)
    assert len(core.arcs(sketch)) == 1, core.arcs(sketch)
    # Three points, minus the corner, plus two tangent points and the middle.
    assert len(sketch.Points) == 5, len(sketch.Points)
    # The fillet adds a Radius row, two Tangent rows that hold the arc at its
    # size against both arms, and an ArcMid row that holds the middle between
    # them.  It is built already satisfied, and the panel does not solve the
    # rest of this under-constrained sketch.
    rows = core.constraints_of(sketch)
    assert [row["type"] for row in rows] == [
        "Radius",
        "Tangent",
        "Tangent",
        "ArcMid",
    ], rows
    start, middle, end = core.arcs(sketch)[0]
    circle = geometry.circle_through(
        tuple(sketch.Points[start]),
        tuple(sketch.Points[middle]),
        tuple(sketch.Points[end]),
    )
    assert circle is not None, core.arcs(sketch)
    centre, radius = circle
    assert abs(radius - 3.0) < 1e-6, radius
    to_middle = geometry.sub(tuple(sketch.Points[middle]), centre)
    to_ends = geometry.add(
        geometry.sub(tuple(sketch.Points[start]), centre),
        geometry.sub(tuple(sketch.Points[end]), centre),
    )
    assert geometry.dot(to_middle, to_ends) > 0.0, to_middle
    assert panel.selected_segments == [], panel.selected_segments
    assert "Filleted" in panel.status.text(), panel.status.text()

    panel.reject()
    App.closeDocument(document.Name)


def test_a_distance_dialog_starts_on_the_value_last_used():
    """The last length or distance typed is the next dialog's starting value."""
    document = App.newDocument("panel_last_distance")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (40, 0, 0))
    core.add_point(sketch, (0, 10, 0))
    first = core.add_segment(sketch, corner, 1)
    second = core.add_segment(sketch, corner, 2)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()

    asked = []
    original = QtWidgets.QInputDialog.getDouble

    def answer(value):
        def stub(*args, **kwargs):
            asked.append(args[3])
            return value, True

        return stub

    try:
        # Nothing is remembered yet: the dialog shows the measured length, 40.
        panel.selected_segments = [first]
        QtWidgets.QInputDialog.getDouble = staticmethod(answer(12.0))
        panel._apply_constraint("Distance")
        assert asked == [40.0], asked

        # The next length starts on 12, the value just typed, not on its own 10.
        panel.selected_segments = [second]
        QtWidgets.QInputDialog.getDouble = staticmethod(answer(8.0))
        panel._apply_constraint("Distance")
        assert asked == [40.0, 12.0], asked

        # Editing a row shows the row's own value, not the one typed last.
        wanted = sorted(core.segment_points(sketch, first))
        row = next(
            index
            for index, constraint in enumerate(core.constraints_of(sketch))
            if constraint["type"] == "Distance"
            and sorted(constraint["refs"]) == wanted
        )
        panel.constraint_list.setCurrentRow(row)
        QtWidgets.QInputDialog.getDouble = staticmethod(answer(11.0))
        panel._edit_constraint()
        assert asked[-1] == 12.0, asked

        # An edit changes the row, not the value a new dialog starts on.
        assert core.last_value("Distance") == 8.0, core.last_value("Distance")
    finally:
        QtWidgets.QInputDialog.getDouble = original
        panel.reject()
        App.closeDocument(document.Name)


def test_a_fillet_dialog_starts_on_the_radius_last_used():
    """A fillet starts on the last radius typed, kept inside the corner's limit."""
    document = App.newDocument("panel_last_fillet")
    sketch = core.create(document)
    corners = []
    for x, y, arm in ((0.0, 0.0, 20.0), (40.0, 0.0, 20.0), (80.0, 0.0, 2.0)):
        corner = core.add_point(sketch, (x, y, 0))
        right = core.add_point(sketch, (x + arm, y, 0))
        up = core.add_point(sketch, (x, y + arm, 0))
        corners.append(
            [core.add_segment(sketch, corner, right), core.add_segment(sketch, corner, up)]
        )
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()

    asked = []
    original = QtWidgets.QInputDialog.getDouble

    def stub(*args, **kwargs):
        asked.append((args[1], args[3]))
        return 1.0, True

    QtWidgets.QInputDialog.getDouble = staticmethod(stub)
    try:
        # Nothing typed yet: a quarter of the 20 mm limit.
        panel.selected_segments = list(corners[0])
        panel._apply_fillet()
        assert asked[0][0] == "Fillet" and abs(asked[0][1] - 5.0) < 1e-9, asked

        # The next fillet starts on the 1 mm just typed.
        panel.selected_segments = list(corners[1])
        panel._apply_fillet()
        assert asked[-1] == ("Fillet", 1.0), asked

        # A corner shorter than the remembered radius starts at its limit.
        core.set_last_value("Fillet", 6.0)
        panel.selected_segments = list(corners[2])
        panel._apply_fillet()
        assert asked[-1][0] == "Fillet" and abs(asked[-1][1] - 2.0) < 1e-9, asked

        assert core.last_value("Fillet") == 1.0, core.last_value("Fillet")
        # The chamfer keeps its own distance, so a fillet radius is not one.
        assert core.last_value("Chamfer") is None
    finally:
        QtWidgets.QInputDialog.getDouble = original
        panel.reject()
        App.closeDocument(document.Name)


def test_the_arc_middle_row_has_no_value_to_edit():
    """The row is a rule, not a dimension: say how to remove it."""
    document = App.newDocument("panel_fillet_arc_middle")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (0, 10, 0))
    core.add_segment(sketch, corner, 1)
    core.add_segment(sketch, corner, 2)
    core.fillet_corner(sketch, 0, 1, 3.0)

    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    rows = core.constraints_of(sketch)
    row = next(
        index for index, constraint in enumerate(rows)
        if constraint.get("type") == "ArcMid"
    )
    panel.constraint_list.setCurrentRow(row)
    panel._edit_constraint()
    assert "no value to edit" in panel.status.text(), panel.status.text()
    assert "Delete it" in panel.status.text(), panel.status.text()

    panel.reject()
    App.closeDocument(document.Name)


def test_the_fillet_does_not_solve_the_rest_of_the_sketch():
    """A fillet edits its corner only; the other rows wait for Solve."""
    document = App.newDocument("panel_fillet_no_solve")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    along_x = core.add_point(sketch, (10, 0, 0))
    along_y = core.add_point(sketch, (0, 10, 0))
    first = core.add_segment(sketch, corner, along_x)
    second = core.add_segment(sketch, corner, along_y)
    spare_a = core.add_point(sketch, (0, 20, 0))
    spare_b = core.add_point(sketch, (10, 20, 0))
    core.add_segment(sketch, spare_a, spare_b)
    # A row the sketch has not solved yet: the line is ten long, the row asks
    # for twenty-five.  A solve at the fillet would move the line to suit it.
    core.add_constraint(
        sketch,
        {"type": "Distance", "refs": [spare_a, spare_b], "value": 25.0},
    )
    before = [tuple(point) for point in sketch.Points]

    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    panel.keep_corner_button.setChecked(True)
    panel.selected_segments = [first, second]
    original = QtWidgets.QInputDialog.getDouble
    QtWidgets.QInputDialog.getDouble = staticmethod(lambda *args, **kwargs: (3.0, True))
    try:
        panel._apply_fillet()
    finally:
        QtWidgets.QInputDialog.getDouble = original

    after = [tuple(point) for point in sketch.Points]
    for index in (along_x, along_y, spare_a, spare_b):
        moved = geometry.length(geometry.sub(before[index], after[index]))
        assert moved < 1e-12, (index, before[index], after[index])
    spare = geometry.length(geometry.sub(after[spare_b], after[spare_a]))
    assert abs(spare - 10.0) < 1e-12, spare

    panel.reject()
    App.closeDocument(document.Name)


def test_the_fillet_keeps_a_fully_constrained_sketch_solved():
    """A fillet on a fully constrained sketch is solved and stays fully held."""
    document = App.newDocument("panel_fillet_full")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    along_x = core.add_point(sketch, (10, 0, 0))
    along_y = core.add_point(sketch, (0, 10, 0))
    first = core.add_segment(sketch, corner, along_x)
    second = core.add_segment(sketch, corner, along_y)
    # The arms keep their directions after the corner goes, so the fillet is
    # not the only thing holding the V in place.
    core.add_constraint(sketch, {"type": "ParallelAxis", "refs": [first], "axis": 0})
    core.add_constraint(sketch, {"type": "ParallelAxis", "refs": [second], "axis": 1})
    for index in range(3):
        core.add_constraint(
            sketch,
            {"type": "Lock", "refs": [index], "value": list(sketch.Points[index])},
        )
    core.solve(sketch)
    assert sketch.FullyConstrained, sketch.SolverMessage

    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    panel.selected_segments = [first, second]
    original = QtWidgets.QInputDialog.getDouble
    QtWidgets.QInputDialog.getDouble = staticmethod(lambda *args, **kwargs: (3.0, True))
    try:
        panel._apply_fillet()
    finally:
        QtWidgets.QInputDialog.getDouble = original

    assert sketch.SolvedOK and sketch.FullyConstrained, sketch.SolverMessage
    assert int(sketch.DoF) == 0, (sketch.DoF, sketch.SolverMessage)
    kinds = [row["type"] for row in core.constraints_of(sketch)]
    assert kinds.count("Tangent") == 2, kinds
    assert kinds.count("Radius") == 1, kinds
    assert kinds.count("ArcMid") == 1, kinds
    assert "fully constrained" in panel.status.text(), panel.status.text()

    panel.reject()
    App.closeDocument(document.Name)


def test_a_fully_constrained_sketch_does_not_start_a_drag():
    """Selection still works, but a fixed sketch never enters the solver loop."""
    document = App.newDocument("panel_full_no_drag")
    sketch = core.create(document)
    # A diagonal corner: its arms do not lie on a global axis, so the press
    # below lands on the segment and not on the X or Y axis behind it.
    corner = core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (20, 20, 0))
    core.add_point(sketch, (-20, 20, 0))
    core.add_segment(sketch, corner, 1)
    core.add_segment(sketch, corner, 2)
    for index in range(3):
        core.add_constraint(
            sketch,
            {"type": "Lock", "refs": [index], "value": list(sketch.Points[index])},
        )
    core.solve(sketch)
    assert sketch.FullyConstrained, sketch.SolverMessage
    document.recompute()
    before = [tuple(float(c) for c in point) for point in sketch.Points]

    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    press(panel, (10, 10, 0))
    assert panel.selected_segments == [0], panel.selected_segments
    assert panel._drag is None, panel._drag
    assert "fully constrained" in panel.status.text(), panel.status.text()
    move_to(panel, (8, 3, 0))
    release(panel)
    after = [tuple(float(c) for c in point) for point in sketch.Points]
    assert before == after, (before, after)

    panel.reject()
    App.closeDocument(document.Name)


def test_keep_corner_from_the_panel():
    document = App.newDocument("panel_fillet_keep")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    along_x = core.add_point(sketch, (10, 0, 0))
    along_y = core.add_point(sketch, (0, 10, 0))
    first = core.add_segment(sketch, corner, along_x)
    second = core.add_segment(sketch, corner, along_y)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()

    assert panel.keep_corner_button.text() == "Fillet: keep corner"
    assert not panel.keep_corner_button.isChecked()
    assert not core.keep_fillet_corner(sketch)
    panel.keep_corner_button.setChecked(True)
    assert core.keep_fillet_corner(sketch)

    panel.selected_segments = [first, second]
    original = QtWidgets.QInputDialog.getDouble
    QtWidgets.QInputDialog.getDouble = staticmethod(lambda *args, **kwargs: (3.0, True))
    try:
        panel._apply_fillet()
    finally:
        QtWidgets.QInputDialog.getDouble = original

    assert core.keep_fillet_corner(sketch)
    assert len(sketch.Points) == 6, len(sketch.Points)
    assert core.is_construction(sketch, "Point", corner)
    rows = core.constraints_of(sketch)
    assert [row["type"] for row in rows] == [
        "OnSegment",
        "OnSegment",
        "Radius",
        "Tangent",
        "Tangent",
        "ArcMid",
    ], rows
    # The arc is built tangent at the radius asked for, so no solve was needed.
    assert len(core.arcs(sketch)) == 1, core.arcs(sketch)
    assert "construction point" in panel.status.text(), panel.status.text()

    panel.reject()
    App.closeDocument(document.Name)


def test_the_arc_can_be_picked_and_deleted_from_the_panel():
    document = App.newDocument("panel_arc_pick")
    sketch = core.create(document)
    corner = core.add_point(sketch, (-100, 0, 0))
    core.add_point(sketch, (100, 0, 0))
    core.add_point(sketch, (-100, 100, 0))
    core.add_segment(sketch, corner, 1)
    core.add_segment(sketch, corner, 2)
    core.fillet_corner(sketch, 0, 1, 40.0)
    start, middle, end = core.arcs(sketch)[0]
    # A quarter of the way along the arc: on it, and well away from its three
    # points and from the two trimmed arms.
    curve = geometry.arc_points(
        tuple(sketch.Points[start]),
        tuple(sketch.Points[middle]),
        tuple(sketch.Points[end]),
    )
    pick = curve[len(curve) // 4]

    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()

    click(panel, pick)
    release(panel, pick)
    assert panel.selected_arcs == [0], panel.selected_arcs
    assert panel.selected_segments == [], panel.selected_segments
    assert panel.selected_points == [], panel.selected_points
    assert "arc" in panel.selection_label.text(), panel.selection_label.text()

    # Ctrl+clicking one of the arms adds it and keeps the arc selected.
    click(panel, (20, 0, 0), ctrl=True)
    assert panel.selected_segments == [0], panel.selected_segments
    assert panel.selected_arcs == [0], panel.selected_arcs

    # Ctrl+click it again to leave only the arc, then press Delete.
    click(panel, (20, 0, 0), ctrl=True)
    assert panel.selected_segments == [], panel.selected_segments
    assert panel.selected_arcs == [0], panel.selected_arcs

    assert delete_key(panel), "the key was left for FreeCAD"
    assert core.arcs(sketch) == [], core.arcs(sketch)
    # The two trimmed arms are what is left of the corner.
    assert len(core.segments(sketch)) == 2, core.segments(sketch)
    assert panel.selected_arcs == [], panel.selected_arcs

    panel.reject()
    App.closeDocument(document.Name)


def test_deleting_an_arc_refreshes_the_scene():
    from freecad.Sketch3D import viewprovider

    document = App.newDocument("panel_arc_refresh")
    sketch = core.create(document)
    corner = core.add_point(sketch, (-20, 0, 0))
    core.add_point(sketch, (20, 0, 0))
    core.add_point(sketch, (-20, 20, 0))
    core.add_segment(sketch, corner, 1)
    core.add_segment(sketch, corner, 2)
    core.fillet_corner(sketch, 0, 1, 5.0)
    view_object = FakeViewObject(sketch)
    proxy = viewprovider.ViewProviderSketch(view_object)
    proxy.attach(view_object)
    with_arc = len(scene_coordinates(proxy.nodes.geometry_root))

    # Changing only Arcs has to reach the scene, or an undone delete would leave
    # the arc invisible in the view.
    assert core.delete_arc(sketch, 0)
    proxy.updateData(sketch, "Arcs")
    without_arc = len(scene_coordinates(proxy.nodes.geometry_root))
    assert without_arc < with_arc, (without_arc, with_arc)

    App.closeDocument(document.Name)


def test_chamfer_from_the_panel():
    document = App.newDocument("panel_chamfer")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    along_x = core.add_point(sketch, (10, 0, 0))
    along_y = core.add_point(sketch, (0, 10, 0))
    first = core.add_segment(sketch, corner, along_x)
    second = core.add_segment(sketch, corner, along_y)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()

    # Nothing selected: the button says what it needs instead of doing anything.
    panel._apply_chamfer()
    assert "two connected segments" in panel.status.text(), panel.status.text()

    panel.selected_segments = [first, second]
    original = QtWidgets.QInputDialog.getDouble
    QtWidgets.QInputDialog.getDouble = staticmethod(lambda *args, **kwargs: (4.0, True))
    try:
        panel._apply_chamfer()
    finally:
        QtWidgets.QInputDialog.getDouble = original

    # Two trimmed arms and one straight edge.
    assert len(core.segments(sketch)) == 3, core.segments(sketch)
    # Three points, minus the corner, plus the two cut points.
    assert len(sketch.Points) == 4, len(sketch.Points)
    assert panel.selected_segments == [], panel.selected_segments
    assert "Chamfered" in panel.status.text(), panel.status.text()

    panel.reject()
    App.closeDocument(document.Name)


def test_distance_and_lock_marks_follow_the_constraints():
    from freecad.Sketch3D import viewprovider

    document = App.newDocument("panel_distance_marks")
    sketch = core.create(document)
    first = core.add_point(sketch, (3, 4, 0))
    second = core.add_point(sketch, (10, 0, 0))
    core.add_constraint(
        sketch, {"type": "Distance", "refs": [first, second], "value": 10.0}
    )
    core.add_constraint(sketch, {"type": "Lock", "refs": [first], "value": [3, 4, 0]})

    view_object = FakeViewObject(sketch)
    proxy = viewprovider.ViewProviderSketch(view_object)
    proxy.attach(view_object)

    # Dimension line, two ticks and the value, plus the box around the lock.
    assert proxy.nodes.constraints_root.getNumChildren() == 5, (
        proxy.nodes.constraints_root.getNumChildren()
    )

    core.remove_constraint(sketch, 1)
    proxy.updateData(sketch, "Constraints")
    assert proxy.nodes.constraints_root.getNumChildren() == 4, (
        proxy.nodes.constraints_root.getNumChildren()
    )

    # A distance from the origin is drawn as well: the origin is a reference.
    core.remove_constraint(sketch, 0)
    core.add_constraint(
        sketch, {"type": "Distance", "refs": [core.ORIGIN, first], "value": 4.0}
    )
    proxy.updateData(sketch, "Constraints")
    assert proxy.nodes.constraints_root.getNumChildren() == 4, (
        proxy.nodes.constraints_root.getNumChildren()
    )

    App.closeDocument(document.Name)


def test_plane_switches_hide_one_grid_at_a_time():
    """Each global plane has its own switch."""
    from freecad.Sketch3D import viewprovider

    document = App.newDocument("panel_plane_switches")
    sketch = core.create(document)
    view_object = FakeViewObject(sketch)
    proxy = viewprovider.ViewProviderSketch(view_object)
    proxy.attach(view_object)  # FreeCAD would call this once the proxy is set
    # The planes are only drawn while the sketch is open in its panel.
    assert proxy.nodes.global_root.getNumChildren() == 0
    proxy.set_editing(True)

    for plane in ("XY", "XZ", "YZ"):
        assert getattr(sketch, "ShowPlane" + plane) is True, plane
    # Three planes, each a grid plus an outline.
    assert proxy.nodes.global_root.getNumChildren() == 6

    sketch.ShowPlaneXZ = False
    proxy.updateData(sketch, "ShowPlaneXZ")
    assert proxy.nodes.global_root.getNumChildren() == 4, (
        proxy.nodes.global_root.getNumChildren()
    )

    # On the XY plane the working plane *is* the world plane, so switching that
    # plane off has to leave the view empty apart from the origin triad: there
    # is no separate working plane to fall back to.
    sketch.ShowPlaneXY = False
    proxy.updateData(sketch, "ShowPlaneXY")
    assert proxy.nodes.global_root.getNumChildren() == 2, (
        proxy.nodes.global_root.getNumChildren()
    )
    assert proxy.nodes.plane_root.getNumChildren() == 0, (
        proxy.nodes.plane_root.getNumChildren()
    )
    assert proxy.nodes.axis_root.getNumChildren() == 1, (
        proxy.nodes.axis_root.getNumChildren()
    )

    App.closeDocument(document.Name)


def test_plane_toolbar_toggle_reaches_every_sketch():
    from freecad.Sketch3D import commands

    document = App.newDocument("panel_plane_toolbar")
    first = core.create(document)
    second = core.create(document)
    try:
        assert core.plane_visible(first, "YZ") is True
        assert commands.set_plane_visible("YZ", False) is True
        assert core.plane_visible(first, "YZ") is False
        assert core.plane_visible(second, "YZ") is False

        # A sketch created afterwards starts with the plane off as well.
        third = core.create(document)
        assert core.plane_visible(third, "YZ") is False

        assert commands.set_plane_visible("YZ", True) is True
        assert core.plane_visible(third, "YZ") is True
        assert commands.set_plane_visible("NOPE", True) is False
    finally:
        core.PLANE_VISIBILITY["YZ"] = True
        App.closeDocument(document.Name)


def test_snap_toolbar_toggle_reaches_every_sketch():
    from freecad.Sketch3D import commands

    document = App.newDocument("panel_snap_toolbar")
    first = core.create(document)
    second = core.create(document)
    try:
        assert core.snap_mode(first) == "None"
        assert commands.set_snap_mode("XZ") is True
        assert core.snap_mode(first) == "XZ"
        assert core.snap_mode(second) == "XZ"

        # A sketch created afterwards starts with the same snap.
        third = core.create(document)
        assert core.snap_mode(third) == "XZ"

        # Snap View is one more mode of the same exclusive choice.
        assert commands.set_snap_mode("View") is True
        assert core.snap_mode(first) == "View"
        assert core.snap_mode(third) == "View"
        assert commands.set_snap_mode("XZ") is True

        # Anything that is not a mode is refused, and changes nothing.
        assert commands.set_snap_mode("NOPE") is False
        assert core.snap_mode(third) == "XZ"

        assert commands.set_snap_mode("None") is True
        assert core.snap_mode(third) == "None"
    finally:
        core.SNAP_MODE = "None"
        App.closeDocument(document.Name)


def test_camera_rotation_looks_down_the_plane_normal():
    from freecad.Sketch3D import commands

    for normal in ((0, 0, 1), (0, 1, 0), (1, 0, 0), (0.6, 0.0, 0.8)):
        direction = App.Vector(*normal)
        direction.normalize()
        rotation = commands.camera_rotation(normal)
        assert rotation is not None, normal
        forward = rotation.multVec(App.Vector(0, 0, -1))
        up = rotation.multVec(App.Vector(0, 1, 0))
        assert (forward + direction).Length < 1e-6, (normal, forward)
        assert abs(up.dot(direction)) < 1e-6, (normal, up)
        assert abs(up.Length - 1.0) < 1e-6, (normal, up)


def test_workbench_and_commands_are_registered():
    from freecad.Sketch3D import init_gui  # noqa: F401 - registers the workbench

    workbench = getattr(_GUI, "_workbench", None)
    assert workbench is not None, "no workbench was registered"

    workbench.Initialize()
    toolbar_commands = [name for _title, names in workbench.toolbars for name in names]
    assert toolbar_commands == [
        "Sketch3D_Create",
        "Sketch3D_Edit",
        "Sketch3D_PlaneXY",
        "Sketch3D_PlaneXZ",
        "Sketch3D_PlaneYZ",
        "Sketch3D_ShowPlane",
        "Sketch3D_SnapXY",
        "Sketch3D_SnapXZ",
        "Sketch3D_SnapYZ",
        "Sketch3D_SnapPoints",
        "Sketch3D_SnapView",
    ], toolbar_commands
    assert workbench.menus, "the workbench has no menu"

    for name in toolbar_commands:
        command = _GUI._commands.get(name)
        assert command is not None, name
        resources = command.GetResources()
        assert resources["MenuText"], name
        assert os.path.exists(resources["Pixmap"]), resources["Pixmap"]
        assert isinstance(command.IsActive(), bool), name

    # The plane buttons are toggles, each in its own plane's colour.
    for plane, name in (("XY", "Sketch3D_PlaneXY"), ("XZ", "Sketch3D_PlaneXZ"),
                        ("YZ", "Sketch3D_PlaneYZ")):
        resources = _GUI._commands[name].GetResources()
        assert resources["Checkable"] is True, name
        assert plane in resources["ToolTip"], resources["ToolTip"]
        assert core.PLANE_HINTS[plane] in resources["ToolTip"], resources["ToolTip"]
        # Without this the button is greyed out while a sketch is being edited,
        # which is exactly when the planes get switched.
        assert resources["CmdType"] == "ForEdit", resources.get("CmdType")

    # The working plane's switch is a toggle for the open panel.
    resources = _GUI._commands["Sketch3D_ShowPlane"].GetResources()
    assert resources["Checkable"] is True
    assert resources["CmdType"] == "ForEdit", resources.get("CmdType")

    # The snap buttons are toggles as well, named after the snap they choose.
    for snap, name in (
        ("XY", "Sketch3D_SnapXY"),
        ("XZ", "Sketch3D_SnapXZ"),
        ("YZ", "Sketch3D_SnapYZ"),
        ("Points", "Sketch3D_SnapPoints"),
        ("View", "Sketch3D_SnapView"),
    ):
        resources = _GUI._commands[name].GetResources()
        assert resources["Checkable"] is True, name
        assert resources["MenuText"] == "Snap {}".format(snap), resources["MenuText"]
        assert resources["CmdType"] == "ForEdit", resources.get("CmdType")


def test_the_arc_tool_draws_an_arc_through_three_points():
    """Two ends, then a third point pulled onto the view's perpendicular."""
    document = App.newDocument("panel_arc")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._set_tool("arc")
        click(panel, (-60, -20, 0))
        assert [index for index, _spot in panel.arc_ends] == [0], panel.arc_ends
        click(panel, (60, -20, 0))
        assert [index for index, _spot in panel.arc_ends] == [0, 1], panel.arc_ends

        # The cursor is 40 above the line between the ends and 30 off its
        # middle: the preview pulls the third point onto the perpendicular.
        move_to(panel, (30, 20, 0))
        assert panel._preview[0] == 0, panel._preview
        preview = tuple(panel._preview[2])
        assert abs(preview[0]) < 1e-6, preview
        assert abs(preview[1] - 20.0) < 1e-6, preview

        click(panel, (30, 20, 0))
        assert core.arcs(sketch) == [(0, 2, 1)], core.arcs(sketch)
        middle = tuple(sketch.Points[2])
        assert abs(middle[0]) < 1e-6, middle
        assert abs(middle[1] - 20.0) < 1e-6, middle
        assert panel.selected_arcs == [0], panel.selected_arcs
        # The tool is ready for the next arc.
        assert panel.tool == "arc", panel.tool
        assert panel.arc_ends == [], panel.arc_ends
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_arc_tool_takes_two_selected_points_as_its_ends():
    """Pressing Arc with two points selected leaves only the bulge click."""
    document = App.newDocument("panel_arc_selection")
    document.UndoMode = 1
    sketch = core.create(document)
    core.add_point(sketch, (-20, 0, 0))
    core.add_point(sketch, (20, 0, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(points=[0, 1])
        panel._set_tool("arc")
        assert core.arcs(sketch) == [], core.arcs(sketch)
        assert [index for index, _spot in panel.arc_ends] == [0, 1], panel.arc_ends
        assert panel.tool == "arc", panel.tool
        assert "two selected points" in panel.status.text(), panel.status.text()

        # The third click aims the bulge, exactly as it does for picked ends.
        click(panel, (0, 20, 0))
        assert core.arcs(sketch) == [(0, 2, 1)], core.arcs(sketch)
        middle = tuple(sketch.Points[2])
        assert abs(middle[0]) < 1e-6, middle
        assert abs(middle[1] - 20.0) < 1e-6, middle
        assert panel.selected_arcs == [0], panel.selected_arcs
        document.recompute()
        assert len(sketch.Shape.Edges) == 1, sketch.Shape.Edges

        # One undo takes the arc and the middle point it was given.
        document.undo()
        document.recompute()
        assert core.arcs(sketch) == [], core.arcs(sketch)
        assert len(sketch.Points) == 2, [tuple(p) for p in sketch.Points]
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_arc_tool_says_what_it_wants_next():
    """The tool's own guidance survives the refresh a click does."""
    document = App.newDocument("panel_arc_notes")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._set_tool("arc")
        click(panel, (-40, 0, 0))
        assert "click the other end point" in panel.status.text(), panel.status.text()
        # The document observer refreshes the panel after the click, which
        # writes the solver message: the hint has to survive that.
        panel._update_ui()
        assert "click the other end point" in panel.status.text(), panel.status.text()
        click(panel, (40, 0, 0))
        assert "move away from the line" in panel.status.text(), panel.status.text()
        panel._update_ui()
        assert "move away from the line" in panel.status.text(), panel.status.text()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_arc_tool_says_when_the_ends_are_one_spot():
    document = App.newDocument("panel_arc_same_spot")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (0, 0, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(points=[0, 1])
        panel._set_tool("arc")
        assert core.arcs(sketch) == [], core.arcs(sketch)
        assert "same spot" in panel.status.text(), panel.status.text()
        assert panel.arc_ends == [], panel.arc_ends
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_an_index_shift_drops_a_half_drawn_arc():
    """A delete before the ends moves them down: the arc starts over."""
    document = App.newDocument("panel_arc_stale")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._set_tool("arc")
        click(panel, (-40, 0, 0))
        click(panel, (40, 0, 0))
        assert [index for index, _spot in panel.arc_ends] == [0, 1], panel.arc_ends

        core.delete_point(sketch, 0)
        # The next click starts a fresh first end: the two recorded spots do not
        # match what now sits at those indices.
        click(panel, (0, 40, 0))
        assert len(panel.arc_ends) == 1, panel.arc_ends
        assert panel.arc_ends[0][0] == 1, panel.arc_ends
        assert core.arcs(sketch) == [], core.arcs(sketch)

        # Ending the tool takes the remaining end and the new one back, so
        # the point the delete shifted is not left behind.
        panel._end_tool()
        assert len(sketch.Points) == 0, [tuple(p) for p in sketch.Points]
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_arc_third_point_snaps_to_an_existing_point():
    """A point snap puts the middle point on the point, not on the perpendicular."""
    document = App.newDocument("panel_arc_point_snap")
    sketch = core.create(document)
    for position in ((-40, -20, 0), (40, -20, 0), (0, 30, 0)):
        core.add_point(sketch, position)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        core.set_snap_mode(sketch, "Points")
        panel._set_tool("arc")
        click(panel, (-40, -20, 0))
        click(panel, (40, -20, 0))
        click(panel, (0.5, 30.5, 0))  # within the point snap of point 2
        assert core.arcs(sketch) == [(0, 2, 1)], core.arcs(sketch)
        assert len(sketch.Points) == 3, [tuple(p) for p in sketch.Points]
        assert abs(tuple(sketch.Points[2])[1] - 30.0) < 1e-6, sketch.Points[2]
    finally:
        core.set_snap_mode(sketch, "None")
        panel.reject()
        App.closeDocument(document.Name)


def test_the_arc_third_point_snaps_to_the_origin():
    """The origin is a snap target, as it is for every other placement."""
    document = App.newDocument("panel_arc_origin_snap")
    sketch = core.create(document)
    core.add_point(sketch, (-40, -20, 0))
    core.add_point(sketch, (40, -20, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        core.set_snap_mode(sketch, "Points")
        panel._set_tool("arc")
        click(panel, (-40, -20, 0))
        click(panel, (40, -20, 0))
        click(panel, (0, 0, 0))
        assert core.arcs(sketch) == [(0, 2, 1)], core.arcs(sketch)
        middle = tuple(sketch.Points[2])
        assert abs(middle[0]) < 1e-6, middle
        assert abs(middle[1]) < 1e-6, middle
    finally:
        core.set_snap_mode(sketch, "None")
        panel.reject()
        App.closeDocument(document.Name)


def test_the_arc_third_point_snaps_to_a_plane():
    """A plane snap wins over the view's perpendicular for the middle point."""
    document = App.newDocument("panel_arc_plane_snap")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._set_tool("arc")
        click(panel, (-40, -20, 0))
        click(panel, (40, -20, 0))
        core.set_snap_mode(sketch, "XZ")  # y = 0
        click(panel, (10, 30, 0))
        assert core.arcs(sketch) == [(0, 2, 1)], core.arcs(sketch)
        middle = tuple(sketch.Points[2])
        assert abs(middle[0] - 10.0) < 1e-6, middle  # the snap, not x = 0
        assert abs(middle[1]) < 1e-6, middle  # y = 0 from Snap XZ
    finally:
        core.set_snap_mode(sketch, "None")
        panel.reject()
        App.closeDocument(document.Name)


def test_the_arc_third_point_cannot_sit_on_the_line():
    """A click straight between the ends is refused, and the tool waits."""
    document = App.newDocument("panel_arc_flat")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._set_tool("arc")
        click(panel, (-40, 0, 0))
        click(panel, (40, 0, 0))
        click(panel, (10, 0, 0))  # on the line between the ends
        assert core.arcs(sketch) == [], core.arcs(sketch)
        assert len(sketch.Points) == 2, [tuple(p) for p in sketch.Points]
        assert "off the straight line" in panel.status.text(), panel.status.text()
        # The ends are still there, so a proper third point finishes the arc.
        assert [index for index, _spot in panel.arc_ends] == [0, 1], panel.arc_ends
        click(panel, (10, 30, 0))
        assert core.arcs(sketch) == [(0, 2, 1)], core.arcs(sketch)
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_arc_third_point_must_clear_the_line_by_pixels():
    """Two pixels off the chord is on it: that arc would look straight."""
    document = App.newDocument("panel_arc_pixel_line")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._set_tool("arc")
        click(panel, (-60, -20, 0))
        click(panel, (60, -20, 0))
        # The view is one millimetre to the pixel, so this is 2 px off the line.
        click(panel, (0, -18, 0))
        assert core.arcs(sketch) == [], core.arcs(sketch)
        assert "click this close" in panel.status.text(), panel.status.text()
        # The refusal has to survive the refresh the document observer does.
        panel._update_ui()
        assert "click this close" in panel.status.text(), panel.status.text()
        assert len(sketch.Points) == 2, [tuple(p) for p in sketch.Points]

        # Well clear of the line, the same click makes the arc.
        click(panel, (0, -5, 0))
        assert core.arcs(sketch) == [(0, 2, 1)], core.arcs(sketch)
        middle = tuple(sketch.Points[2])
        assert abs(middle[0]) < 1e-6, middle
        assert abs(middle[1] + 5.0) < 1e-6, middle
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_arc_line_clearance_is_measured_in_pixels():
    """Four millimetres off the chord is clear only when zoomed in."""
    for scale, expected in ((1.0, []), (0.25, [(0, 2, 1)])):
        document = App.newDocument("panel_arc_clearance")
        sketch = core.create(document)
        view = FakeZoomView()
        view.scale = scale
        original_view = _GUI.ActiveDocument.ActiveView
        _GUI.ActiveDocument.ActiveView = view
        panel = None
        try:
            panel = taskpanel.SketchTaskPanel(sketch)
            panel.open()
            panel._set_tool("arc")
            click(panel, (-60, -20, 0))
            click(panel, (60, -20, 0))
            # Four millimetres: 4 px at 1 mm/px, 16 px at 0.25 mm/px.
            click(panel, (0, -16, 0))
            assert core.arcs(sketch) == expected, (scale, core.arcs(sketch))
        finally:
            if panel is not None:
                panel.reject()
            _GUI.ActiveDocument.ActiveView = original_view
            App.closeDocument(document.Name)


def test_a_plane_snap_still_has_to_clear_the_line():
    """Snap XY puts the third point on the plane, not on the chord."""
    document = App.newDocument("panel_arc_plane_clearance")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        core.set_snap_mode(sketch, "XY")
        panel._set_tool("arc")
        click(panel, (-60, -20, 0))
        click(panel, (60, -20, 0))
        click(panel, (10, -18, 0))  # on the plane already, 2 px off the line
        assert core.arcs(sketch) == [], core.arcs(sketch)
        assert "click this close" in panel.status.text(), panel.status.text()
        click(panel, (10, -2, 0))  # 18 px clear: the snap is honoured
        assert core.arcs(sketch) == [(0, 2, 1)], core.arcs(sketch)
        middle = tuple(sketch.Points[2])
        assert abs(middle[0] - 10.0) < 1e-6, middle
        assert abs(middle[1] + 2.0) < 1e-6, middle
    finally:
        core.set_snap_mode(sketch, "None")
        panel.reject()
        App.closeDocument(document.Name)


def test_an_undo_takes_the_arc_note_with_it():
    document = App.newDocument("panel_arc_undo_note")
    document.UndoMode = 1
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._set_tool("arc")
        click(panel, (-40, 0, 0))
        click(panel, (40, 0, 0))
        click(panel, (0, 20, 0))
        assert "Arc added" in panel.status.text(), panel.status.text()
        document.undo()
        document.recompute()
        panel._follow_document()  # what the undo observer does
        assert "Arc added" not in panel.status.text(), panel.status.text()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_arc_tool_refuses_an_arc_that_is_already_there():
    """The same three points again would be an identical, unpickable edge."""
    document = App.newDocument("panel_arc_duplicate")
    sketch = core.create(document)
    core.add_point(sketch, (-30, 0, 0))
    core.add_point(sketch, (30, 0, 0))
    core.add_point(sketch, (0, 20, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._set_tool("arc")
        for _round in range(2):
            click(panel, (-30, 0, 0))
            click(panel, (30, 0, 0))
            click(panel, (0, 20, 0))
        assert core.arcs(sketch) == [(0, 2, 1)], core.arcs(sketch)
        assert "already there" in panel.status.text(), panel.status.text()
        assert len(sketch.Points) == 3, [tuple(p) for p in sketch.Points]
        # The ends are still waiting, so another third point can finish one.
        assert [index for index, _spot in panel.arc_ends] == [0, 1], panel.arc_ends
        click(panel, (0, -20, 0))
        assert core.arcs(sketch) == [(0, 2, 1), (0, 3, 1)], core.arcs(sketch)
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_arc_tool_is_one_undo_step():
    document = App.newDocument("panel_arc_undo")
    document.UndoMode = 1
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._set_tool("arc")
        click(panel, (-40, 0, 0))
        click(panel, (40, 0, 0))
        before = document.UndoCount
        click(panel, (10, 30, 0))
        assert len(core.arcs(sketch)) == 1, core.arcs(sketch)
        assert document.UndoCount == before + 1, (before, document.UndoCount)
        document.undo()
        document.recompute()
        assert core.arcs(sketch) == [], core.arcs(sketch)
        # The third point went with the arc; the two ends were earlier clicks.
        assert len(sketch.Points) == 2, [tuple(p) for p in sketch.Points]
        panel._update_ui()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_escape_forgets_a_half_drawn_arc():
    document = App.newDocument("panel_arc_escape")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._set_tool("arc")
        click(panel, (-40, 0, 0))
        assert [index for index, _spot in panel.arc_ends] == [0], panel.arc_ends
        panel._on_key({"Key": "ESCAPE", "State": "DOWN"})
        assert panel.tool is None, panel.tool
        assert panel.arc_ends == [], panel.arc_ends
        assert core.arcs(sketch) == [], core.arcs(sketch)
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_arc_tool_draws_construction_arcs():
    document = App.newDocument("panel_arc_construction")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._construction_clicked()  # nothing selected: the drawing mode
        assert panel.construction_mode
        panel._set_tool("arc")
        click(panel, (-40, 0, 0))
        click(panel, (40, 0, 0))
        click(panel, (10, 30, 0))
        assert core.arcs(sketch) == [(0, 2, 1)], core.arcs(sketch)
        assert core.is_construction(sketch, "Arc", 0)
        document.recompute()
        assert len(sketch.Shape.Edges) == 0, sketch.Shape.Edges
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_tool_buttons_are_named_for_their_points():
    labels = {tool: label for _attribute, label, tool in taskpanel._TOOLS}
    assert labels["arc"] == "Arc 3P", labels["arc"]
    assert labels["arc_centre"] == "Centre Arc", labels["arc_centre"]
    assert labels["circle"] == "Circle", labels["circle"]
    assert labels["circle3"] == "Circle 3P", labels["circle3"]
    assert "circle3centre" not in labels, labels
    assert len(taskpanel._TOOLS) == 7, taskpanel._TOOLS


def test_the_centre_arc_tool_draws_an_arc_from_its_centre():
    """The centre, the first rim and the second rim make a three-point arc."""
    document = App.newDocument("panel_arc_centre")
    document.UndoMode = 1
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._set_tool("arc_centre")
        assert panel.instructions.text() == taskpanel._INSTRUCTIONS["arc_centre"]

        click(panel, (0, 0, 0))
        assert panel.arc_centre == (None, (0.0, 0.0, 0.0)), panel.arc_centre
        assert panel.arc_centre_rim is None, panel.arc_centre_rim
        # The centre is a reference click: it is not a point of the sketch.
        assert len(sketch.Points) == 0, [tuple(p) for p in sketch.Points]
        assert "first rim" in panel.status.text(), panel.status.text()

        click(panel, (40, 0, 0))
        assert panel.arc_centre_rim is not None, panel.arc_centre_rim
        assert panel.arc_centre_rim[0] == 0, panel.arc_centre_rim
        assert len(sketch.Points) == 1, [tuple(p) for p in sketch.Points]
        assert "second rim" in panel.status.text(), panel.status.text()

        # The preview end is on the first rim's circle, whatever the cursor's
        # distance from the centre is.
        move_to(panel, (20, 30, 0))
        assert panel._preview[0] == 0, panel._preview
        preview_end = tuple(panel._preview[1])
        assert abs(math.hypot(preview_end[0], preview_end[1]) - 40.0) < 1e-6, preview_end
        assert panel._preview[2] is not None, panel._preview

        before = document.UndoCount
        click(panel, (0, 40, 0))
        assert document.UndoCount == before + 1, (before, document.UndoCount)
        assert core.arcs(sketch) == [(0, 2, 1)], core.arcs(sketch)
        assert len(sketch.Points) == 3, [tuple(p) for p in sketch.Points]
        points = [tuple(float(c) for c in point) for point in sketch.Points]
        for point in points:
            assert abs(math.hypot(point[0], point[1]) - 40.0) < 1e-6, point
        middle = points[2]
        assert abs(middle[0] - 40.0 / math.sqrt(2.0)) < 1e-6, middle
        assert abs(middle[1] - 40.0 / math.sqrt(2.0)) < 1e-6, middle
        centre, radius = geometry.circle_through(points[0], middle, points[1])
        assert max(abs(value) for value in centre) < 1e-6, centre
        assert abs(radius - 40.0) < 1e-6, radius
        assert panel.selected_arcs == [0], panel.selected_arcs
        assert panel.arc_centre is None and panel.arc_centre_rim is None
        assert panel.tool == "arc_centre", panel.tool

        # The end and the middle went in with the arc: one undo step.
        document.undo()
        document.recompute()
        assert core.arcs(sketch) == [], core.arcs(sketch)
        assert len(sketch.Points) == 1, [tuple(p) for p in sketch.Points]
        panel._update_ui()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_centre_arc_pulls_the_second_rim_onto_the_circle():
    """The second click sets the end direction, not a second radius."""
    document = App.newDocument("panel_arc_centre_radius")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._set_tool("arc_centre")
        click(panel, (0, 0, 0))
        click(panel, (40, 0, 0))
        click(panel, (10, 20, 0))  # 22.4 mm from the centre, not 40
        assert core.arcs(sketch) == [(0, 2, 1)], core.arcs(sketch)
        end = tuple(float(c) for c in sketch.Points[1])
        assert abs(math.hypot(end[0], end[1]) - 40.0) < 1e-6, end
        # The end keeps the clicked direction, at the first rim's radius.
        reach = math.hypot(10.0, 20.0)
        assert abs(end[0] - 40.0 * 10.0 / reach) < 1e-6, end
        assert abs(end[1] - 40.0 * 20.0 / reach) < 1e-6, end
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_centre_arc_refuses_a_second_rim_on_the_centre_line():
    """Two arms in a line leave no plane for the arc."""
    document = App.newDocument("panel_arc_centre_line")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._set_tool("arc_centre")
        click(panel, (0, 0, 0))
        click(panel, (40, 0, 0))
        click(panel, (-20, 0, 0))
        assert core.arcs(sketch) == [], core.arcs(sketch)
        assert len(sketch.Points) == 1, [tuple(p) for p in sketch.Points]
        assert "off that line" in panel.status.text(), panel.status.text()
        panel._update_ui()
        assert "off that line" in panel.status.text(), panel.status.text()

        # The same spot as the first rim is refused as well.
        click(panel, (40, 0, 0))
        assert core.arcs(sketch) == [], core.arcs(sketch)
        assert "different spot" in panel.status.text(), panel.status.text()

        # The half-drawn arc is still waiting, so another end finishes it.
        assert panel.arc_centre is not None and panel.arc_centre_rim is not None
        click(panel, (0, 40, 0))
        assert core.arcs(sketch) == [(0, 2, 1)], core.arcs(sketch)
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_centre_arc_uses_existing_points():
    """An existing centre and existing rims are reused, not duplicated."""
    document = App.newDocument("panel_arc_centre_points")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (20, 0, 0))
    core.add_point(sketch, (0, 20, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._set_tool("arc_centre")
        click(panel, (0.3, 0.2, 0))
        assert panel.arc_centre is not None and panel.arc_centre[0] == 0
        click(panel, (20.2, 0.1, 0))
        assert panel.arc_centre_rim[0] == 1, panel.arc_centre_rim
        click(panel, (0.1, 20.2, 0))
        assert core.arcs(sketch) == [(1, 3, 2)], core.arcs(sketch)
        assert len(sketch.Points) == 4, [tuple(p) for p in sketch.Points]
        middle = tuple(float(c) for c in sketch.Points[3])
        assert abs(middle[0] - 20.0 / math.sqrt(2.0)) < 1e-6, middle
        assert abs(middle[1] - 20.0 / math.sqrt(2.0)) < 1e-6, middle
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_escape_drops_a_half_drawn_centre_arc():
    """The first rim the tool placed goes when the arc is abandoned."""
    document = App.newDocument("panel_arc_centre_escape")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._set_tool("arc_centre")
        click(panel, (0, 0, 0))
        click(panel, (40, 0, 0))
        assert len(sketch.Points) == 1, [tuple(p) for p in sketch.Points]
        panel._on_key({"Key": "ESCAPE", "State": "DOWN"})
        assert panel.tool is None, panel.tool
        assert panel.arc_centre is None and panel.arc_centre_rim is None
        assert len(sketch.Points) == 0, [tuple(p) for p in sketch.Points]
        assert core.arcs(sketch) == [], core.arcs(sketch)
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_centre_arc_tool_refuses_an_arc_that_is_already_there():
    document = App.newDocument("panel_arc_centre_duplicate")
    sketch = core.create(document)
    core.add_point(sketch, (40, 0, 0))
    core.add_point(sketch, (0, 40, 0))
    core.add_point(sketch, (40.0 / math.sqrt(2.0), 40.0 / math.sqrt(2.0), 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._set_tool("arc_centre")
        for _round in range(2):
            click(panel, (0, 0, 0))
            click(panel, (40, 0, 0))
            click(panel, (0, 40, 0))
        assert core.arcs(sketch) == [(0, 2, 1)], core.arcs(sketch)
        assert len(sketch.Points) == 3, [tuple(p) for p in sketch.Points]
        assert "already there" in panel.status.text(), panel.status.text()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_centre_arc_tool_draws_construction_arcs():
    document = App.newDocument("panel_arc_centre_construction")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._construction_clicked()  # nothing selected: the drawing mode
        panel._set_tool("arc_centre")
        click(panel, (0, 0, 0))
        click(panel, (40, 0, 0))
        click(panel, (0, 40, 0))
        assert core.arcs(sketch) == [(0, 2, 1)], core.arcs(sketch)
        assert core.is_construction(sketch, "Arc", 0)
        document.recompute()
        assert len(sketch.Shape.Edges) == 0, sketch.Shape.Edges
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_centre_arc_refusal_names_the_arc_not_a_circle():
    """A first rim too close to the centre must not talk about a circle."""
    document = App.newDocument("panel_arc_centre_wording")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._set_tool("arc_centre")
        click(panel, (0, 0, 0))
        click(panel, (3, 0, 0))  # 3 px from the centre: too small to see
        assert core.arcs(sketch) == [], core.arcs(sketch)
        assert len(sketch.Points) == 0, [tuple(p) for p in sketch.Points]
        message = panel.status.text()
        assert "arc is too small" in message, message
        assert "circle" not in message.lower(), message
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_centre_arc_refuses_an_existing_point_off_its_circle():
    """A selected second rim point is used as it is; it cannot be off-circle."""
    document = App.newDocument("panel_arc_centre_off_circle")
    sketch = core.create(document)
    core.add_point(sketch, (40, 0, 0))
    core.add_point(sketch, (0, 20, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._set_tool("arc_centre")
        click(panel, (0, 0, 0))
        click(panel, (40, 0, 0))
        click(panel, (0, 20, 0))
        assert core.arcs(sketch) == [], core.arcs(sketch)
        assert len(sketch.Points) == 2, [tuple(p) for p in sketch.Points]
        assert "not on the first rim's circle" in panel.status.text(), panel.status.text()

        # An empty click in that direction still puts the end on the circle.
        click(panel, (0, 50, 0))
        assert core.arcs(sketch) == [(0, 3, 2)], core.arcs(sketch)
        end = tuple(float(c) for c in sketch.Points[2])
        assert abs(end[0]) < 1e-6, end
        assert abs(end[1] - 40.0) < 1e-6, end
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_centre_arc_can_lie_in_a_tilted_plane():
    """A first rim off the sketch plane makes a genuinely 3D arc."""
    document = App.newDocument("panel_arc_centre_3d")
    sketch = core.create(document)
    core.add_point(sketch, (30, 0, 10))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._set_tool("arc_centre")
        click(panel, (0, 0, 0))
        click(panel, (30, 0, 10))
        click(panel, (0, 30, 0))  # an empty click on the view plane
        assert core.arcs(sketch) == [(0, 2, 1)], core.arcs(sketch)
        points = [tuple(float(c) for c in point) for point in sketch.Points]
        radius = math.hypot(30.0, 10.0)
        for point in points:
            reach = math.sqrt(sum(value * value for value in point))
            assert abs(reach - radius) < 1e-6, point
        centre, arc_radius = geometry.circle_through(
            points[0], points[2], points[1]
        )
        assert max(abs(value) for value in centre) < 1e-6, centre
        assert abs(arc_radius - radius) < 1e-6, arc_radius
        normal = geometry.unit(
            geometry.cross(
                geometry.sub(points[2], points[0]),
                geometry.sub(points[1], points[0]),
            )
        )
        assert abs(normal[0]) > 0.1, normal
        assert abs(normal[2]) < 0.99, normal
        assert abs(geometry.dot(normal, points[0])) < 1e-6, normal
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_arc_preview_is_drawn_as_the_arc():
    """Between the two ends the view previews the arc, not a straight band."""
    from freecad.Sketch3D import viewprovider

    document = App.newDocument("panel_arc_preview")
    sketch = core.create(document)
    for position in ((-20, 0, 0), (20, 0, 0)):
        core.add_point(sketch, position)
    view_object = FakeViewObject(sketch)
    proxy = viewprovider.ViewProviderSketch(view_object)
    proxy.attach(view_object)

    proxy.set_preview(0, (20.0, 0.0, 0.0), (0.0, 20.0, 0.0))
    coordinates = scene_coordinates(proxy.nodes.geometry_root)
    assert len(coordinates) > 20, len(coordinates)
    # The samples sit on the circle through the three points: centre (0, 0).
    on_circle = [
        point
        for point in coordinates
        if abs(math.hypot(point[0], point[1]) - 20.0) < 1e-6
    ]
    assert len(on_circle) > 20, on_circle

    App.closeDocument(document.Name)


def main():
    failures = []
    for name, function in sorted(globals().items()):
        if name.startswith("test_") and callable(function):
            core.forget_last_values()
            try:
                function()
            except AssertionError as error:
                failures.append("{}: {}".format(name, error))
                print("FAIL {}".format(name), flush=True)
                traceback.print_exc()
            except Exception as error:  # noqa: BLE001 - report and continue
                failures.append("{}: {}: {}".format(name, type(error).__name__, error))
                print("FAIL {} (error)".format(name), flush=True)
                traceback.print_exc()
            else:
                print("ok   {}".format(name), flush=True)
    if failures:
        for failure in failures:
            print("  " + failure, flush=True)
        print("\n{} failure(s)".format(len(failures)), flush=True)
        return 1
    print("\nall checks passed", flush=True)
    return 0


def test_a_lock_over_a_line_draws_a_box_at_each_end():
    from freecad.Sketch3D import viewprovider

    document = App.newDocument("panel_lock_marks")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (10, 0, 0))
    core.add_segment(sketch, first, second)
    core.add_constraint(
        sketch,
        {"type": "Lock", "refs": [first, second], "value": [0, 0, 0, 10, 0, 0]},
    )

    view_object = FakeViewObject(sketch)
    proxy = viewprovider.ViewProviderSketch(view_object)
    proxy.attach(view_object)
    try:
        assert proxy.nodes.constraints_root.getNumChildren() == 2, (
            proxy.nodes.constraints_root.getNumChildren()
        )
    finally:
        proxy.detach()
        App.closeDocument(document.Name)


def test_locking_a_line_from_the_panel_pins_both_its_ends():
    document = App.newDocument("panel_lock_line")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_segment(sketch, 0, 1)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(segments=[0])
        panel._apply_constraint("Lock")
        constraints = core.constraints_of(sketch)
        assert len(constraints) == 1, constraints
        assert constraints[0]["type"] == "Lock", constraints[0]
        assert constraints[0]["refs"] == [0, 1], constraints[0]
        assert constraints[0]["value"] == [0.0, 0.0, 0.0, 10.0, 0.0, 0.0], constraints[0]
        assert core.fully_constrained(sketch)
        assert "fully constrained" in panel.status.text(), panel.status.text()
        # The row is named after the element it holds, not just its points.
        assert panel.constraint_list.item(0).text() == "Lock S1", (
            panel.constraint_list.item(0).text()
        )

        # Pressing it again adds nothing, and says why.
        panel._apply_constraint("Lock")
        assert len(core.constraints_of(sketch)) == 1, core.constraints_of(sketch)
        assert "already locked" in panel.status.text(), panel.status.text()

        # A point the line's Lock already holds is not locked a second time.
        panel._select(points=[0], segments=[0])
        panel._apply_constraint("Lock")
        assert len(core.constraints_of(sketch)) == 1, core.constraints_of(sketch)
        assert "already locked" in panel.status.text(), panel.status.text()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_locking_an_arc_from_the_panel_pins_its_three_points():
    document = App.newDocument("panel_lock_arc")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (5, 5, 0))
    core.add_point(sketch, (10, 0, 0))
    core._set_arcs(sketch, [(0, 1, 2)])
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(arcs=[0])
        panel._apply_constraint("Lock")
        constraints = core.constraints_of(sketch)
        assert len(constraints) == 1, constraints
        assert constraints[0]["type"] == "Lock", constraints[0]
        assert constraints[0]["refs"] == [0, 1, 2], constraints[0]
        assert constraints[0]["value"] == [
            0.0,
            0.0,
            0.0,
            5.0,
            5.0,
            0.0,
            10.0,
            0.0,
            0.0,
        ], constraints[0]
        assert core.fully_constrained(sketch)
        assert panel.constraint_list.item(0).text() == "Lock A1", (
            panel.constraint_list.item(0).text()
        )
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_locking_a_selection_locks_only_what_is_still_free():
    document = App.newDocument("panel_lock_partial")
    sketch = core.create(document)
    for position in ((0, 0, 0), (10, 0, 0), (20, 0, 0)):
        core.add_point(sketch, position)
    core.add_segment(sketch, 0, 1)
    core.add_segment(sketch, 1, 2)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(segments=[0])
        panel._apply_constraint("Lock")

        # The first line holds its own two ends, so locking both lines adds one
        # Lock for the second line's still-free end.
        panel._select(segments=[0, 1])
        panel._apply_constraint("Lock")
        constraints = core.constraints_of(sketch)
        assert len(constraints) == 2, constraints
        assert constraints[0]["refs"] == [0, 1], constraints[0]
        assert constraints[1]["type"] == "Lock", constraints[1]
        assert constraints[1]["refs"] == [2], constraints[1]
        assert core.fully_constrained(sketch)
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_circle_tool_draws_a_circle_from_two_clicks():
    """The centre first, then a point across the view: a circle facing you."""
    document = App.newDocument("panel_circle")
    document.UndoMode = 1
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._set_tool("circle")
        assert panel.instructions.text() == taskpanel._INSTRUCTIONS["circle"]
        click(panel, (-20, 0, 0))
        assert panel.circle_centre is not None, panel.circle_centre
        assert panel.circle_centre[0] == 0, panel.circle_centre
        assert panel.selected_points == [0], panel.selected_points
        assert "click the spot that gives the radius" in panel.status.text(), (
            panel.status.text()
        )

        before = document.UndoCount
        click(panel, (-20, 30, 0))
        assert document.UndoCount == before + 1, (before, document.UndoCount)
        assert core.circles(sketch) == [(0, 1)], core.circles(sketch)
        assert abs(core.circle_radius(sketch, 0) - 30.0) < 1e-6
        # A finished circle keeps a third control point, a quarter turn round
        # its rim, so the plane it lies in can be read in space.
        assert len(sketch.Points) == 3, [tuple(p) for p in sketch.Points]
        across = geometry.sub(tuple(sketch.Points[2]), tuple(sketch.Points[0]))
        along = geometry.sub(tuple(sketch.Points[1]), tuple(sketch.Points[0]))
        assert abs(geometry.length(across) - 30.0) < 1e-6, across
        assert abs(geometry.dot(across, along)) < 1e-6, (across, along)
        assert core.circle_points(sketch, 0) == [2], core.circle_points(sketch, 0)
        normal = core.circle_normals(sketch)[0]
        # The view looks down -Z, so a circle facing the camera faces +Z.
        assert abs(normal[2] - 1.0) < 1e-6, normal
        assert panel.selected_circles == [0], panel.selected_circles
        assert "1 circle(s)" in panel.selection_label.text(), (
            panel.selection_label.text()
        )
        assert panel.circle_centre is None
        assert panel.tool == "circle", panel.tool

        # The circle and its rim point are one undo step; the centre was an
        # earlier click, exactly as an arc's ends are.
        document.undo()
        document.recompute()
        assert core.circles(sketch) == [], core.circles(sketch)
        assert len(sketch.Points) == 1, [tuple(p) for p in sketch.Points]
        panel._update_ui()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_circles_third_point_moves_with_the_circle():
    """The third point is held on the rim, so dragging the circle takes it along."""
    document = App.newDocument("panel_circle_third_drag")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._set_tool("circle")
        click(panel, (0, 0, 0))
        click(panel, (20, 0, 0))
        panel._set_tool(None)

        # Press on the curve, away from all three points, so the circle moves
        # as one shape rather than one of its points sliding round the rim.
        drag(panel, (14, 14, 0), (24, 14, 0))
        points = [tuple(point) for point in sketch.Points]
        assert abs(points[0][0] - 10.0) < 1e-6, points
        assert abs(points[1][0] - 30.0) < 1e-6, points
        assert abs(points[2][0] - 10.0) < 1e-6, points
        assert abs(points[2][1] - 20.0) < 1e-6, points
        assert abs(core.circle_radius(sketch, 0) - 20.0) < 1e-6
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_circles_third_point_holds_the_circle_steady():
    """The third point is fixed a quarter turn round the rim and costs no freedom."""
    document = App.newDocument("panel_circle_third_hold")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._set_tool("circle")
        click(panel, (0, 0, 0))
        click(panel, (20, 0, 0))
        panel._set_tool(None)
        core.add_constraint(sketch, {"type": "Lock", "refs": [0], "value": [0, 0, 0]})
        core.add_constraint(
            sketch, {"type": "Radius", "refs": [0], "kinds": ["Circle"], "value": 20.0}
        )
        core.solve(sketch)
        assert sketch.SolvedOK, sketch.SolverMessage
        turn = sketch.DoF

        # A drag of the third point cannot move or reshape the circle.  The
        # circle may turn about its own centre, which is nothing you can see:
        # same centre, same radius, same plane, and the point is still a quarter
        # turn round the rim from the rim point.
        drag(panel, (0, 20, 0), (10, 18, 0))
        points = [tuple(point) for point in sketch.Points]
        assert abs(points[0][0]) < 1e-6 and abs(points[0][1]) < 1e-6, points
        assert abs(core.circle_radius(sketch, 0) - 20.0) < 1e-6
        across = geometry.sub(points[2], points[0])
        along = geometry.sub(points[1], points[0])
        assert abs(geometry.length(across) - 20.0) < 1e-6, across
        assert abs(geometry.dot(across, along)) < 1e-6, (across, along)
        assert abs(geometry.dot(across, core.circle_normals(sketch)[0])) < 1e-6
    finally:
        panel.reject()

    # The same circle with two points has the same freedom: three unknowns and
    # three rows leave the count where it was.
    reference = core.create(document)
    centre = core.add_point(reference, (0, 0, 0))
    rim = core.add_point(reference, (20, 0, 0))
    core.add_circle(reference, centre, rim, (0, 0, 1))
    core.add_constraint(
        reference, {"type": "Lock", "refs": [centre], "value": [0, 0, 0]}
    )
    core.add_constraint(
        reference, {"type": "Radius", "refs": [0], "kinds": ["Circle"], "value": 20.0}
    )
    core.solve(reference)
    assert reference.SolvedOK, reference.SolverMessage
    assert reference.DoF == turn, (reference.DoF, turn)

    App.closeDocument(document.Name)


def test_the_circle_fix_plane_box_switches_between_two_and_three_clicks():
    """The box is off by default, and its on state adds the plane click."""
    document = App.newDocument("panel_circle_fix_plane")
    document.UndoMode = 1
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._set_tool("circle")
        assert panel.fix_plane_button.text() == "Circle: Fix plane"
        assert not panel.fix_plane_button.isChecked()
        assert not panel.circle_fix_plane

        # Off: the two-click circle, unchanged.
        click(panel, (0, 0, 0))
        assert panel.circle_centre is not None, panel.circle_centre
        click(panel, (20, 0, 0))
        assert core.circles(sketch) == [(0, 1)], core.circles(sketch)
        panel._set_tool(None)

        # On: the third click fixes the plane and adds no point.
        panel.fix_plane_button.setChecked(True)
        panel._set_tool("circle")
        assert panel.circle_fix_plane
        click(panel, (50, 0, 0))
        assert panel.circle_plane_centre is not None, panel.circle_plane_centre
        assert panel.circle_centre is None, panel.circle_centre
        click(panel, (80, 0, 0))
        assert panel.circle_plane_rim is not None, panel.circle_plane_rim
        click(panel, (50, 30, 0))
        # Each circle brings its own third control point, so the second one's
        # centre and rim are points 3 and 4.
        assert core.circles(sketch) == [(0, 1), (3, 4)], core.circles(sketch)
        assert len(sketch.Points) == 6, [tuple(p) for p in sketch.Points]
        assert panel.tool == "circle", panel.tool
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_turning_the_fix_plane_box_mid_circle_starts_it_again():
    """The two modes hold different half-drawn state, so a switch drops it."""
    document = App.newDocument("panel_circle_fix_plane_toggle")
    document.UndoMode = 1
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._set_tool("circle")
        click(panel, (0, 0, 0))
        assert panel.circle_centre is not None, panel.circle_centre
        assert len(sketch.Points) == 1, [tuple(p) for p in sketch.Points]

        panel.fix_plane_button.setChecked(True)
        assert panel.circle_fix_plane
        assert panel.circle_centre is None, panel.circle_centre
        assert panel.circle_plane_centre is None, panel.circle_plane_centre
        assert len(sketch.Points) == 0, [tuple(p) for p in sketch.Points]
        assert panel.tool == "circle", panel.tool

        click(panel, (10, 0, 0))
        assert panel.circle_plane_centre is not None, panel.circle_plane_centre
        click(panel, (20, 0, 0))
        assert panel.circle_plane_rim is not None, panel.circle_plane_rim
        assert len(sketch.Points) == 2, [tuple(p) for p in sketch.Points]
        panel.fix_plane_button.setChecked(False)
        assert not panel.circle_fix_plane
        assert panel.circle_plane_centre is None, panel.circle_plane_centre
        assert panel.circle_plane_rim is None, panel.circle_plane_rim
        assert len(sketch.Points) == 0, [tuple(p) for p in sketch.Points]
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_circle_3p_keeps_its_own_three_points_with_fix_plane_on():
    """The box belongs to Circle, so Circle 3P still takes its three points."""
    document = App.newDocument("panel_circle3_fix_plane")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel.fix_plane_button.setChecked(True)
        panel._set_tool("circle3")
        assert panel.tool == "circle3", panel.tool
        click(panel, (0, 0, 0))
        click(panel, (40, 0, 0))
        click(panel, (20, 30, 0))

        assert core.circles(sketch) == [(3, 0)], core.circles(sketch)
        assert panel.circle_rims == [], panel.circle_rims
        assert panel.circle_plane_centre is None, panel.circle_plane_centre
        assert panel.circle_plane_rim is None, panel.circle_plane_rim
        assert panel.tool == "circle3", panel.tool
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_circle_tool_reuses_a_point_and_previews_the_circle():
    """A point picked as the centre is reused, and the next move shows the circle."""
    document = App.newDocument("panel_circle_preview")
    sketch = core.create(document)
    core.add_point(sketch, (10, 0, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._set_tool("circle")
        click(panel, (10, 0, 0))
        assert panel.circle_centre is not None and panel.circle_centre[0] == 0
        assert len(sketch.Points) == 1, [tuple(p) for p in sketch.Points]

        move_to(panel, (10, 25, 0))
        centre, normal, radius = panel._preview[3]
        assert abs(radius - 25.0) < 1e-6, radius
        assert abs(normal[2] - 1.0) < 1e-6, normal
        assert panel._preview[0] == 0, panel._preview
        # The click that follows makes exactly the circle that was shown.
        click(panel, (10, 25, 0))
        assert len(core.circles(sketch)) == 1, core.circles(sketch)
        assert abs(core.circle_radius(sketch, 0) - 25.0) < 1e-6
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_circle_radius_snaps_to_a_point_off_the_view_plane():
    """The snapped point is kept exactly, and the circle's plane tilts to it."""
    document = App.newDocument("panel_circle_snap")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (20, 0, 10))
    front = FakeFrontView()
    original_view = _GUI.ActiveDocument.ActiveView
    _GUI.ActiveDocument.ActiveView = front
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        core.set_snap_mode(sketch, "Points")
        panel._set_tool("circle")
        click(panel, (0, 0, 0))
        # Two pixels off the point: the snap takes it exactly.
        pixels = screen_of((20, 0, 10))
        panel._handle_click((pixels[0] + 2, pixels[1] - 1), False)
        assert core.circles(sketch) == [(0, 1)], core.circles(sketch)
        # The circle keeps a third control point, a quarter turn round its rim.
        assert len(sketch.Points) == 3, [tuple(p) for p in sketch.Points]
        radius = core.circle_radius(sketch, 0)
        assert abs(radius - math.hypot(20.0, 10.0)) < 1e-6, radius
        normal = core.circle_normals(sketch)[0]
        assert abs(geometry.dot(normal, (20.0, 0.0, 10.0))) < 1e-6, normal
        assert normal[1] < -0.9, normal  # facing the camera, which looks along +Y
    finally:
        core.set_snap_mode(sketch, "None")
        _GUI.ActiveDocument.ActiveView = original_view
        panel.reject()
        App.closeDocument(document.Name)


def test_the_circle_radius_snaps_to_a_global_plane():
    """Snap XY pulls the aimed radius onto z = 0, so the circle lies flat."""
    document = App.newDocument("panel_circle_plane_snap")
    sketch = core.create(document)
    front = FakeFrontView()
    original_view = _GUI.ActiveDocument.ActiveView
    _GUI.ActiveDocument.ActiveView = front
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._set_tool("circle")
        click(panel, (0, 0, 0))
        core.set_snap_mode(sketch, "XY")
        # The click ray meets the screen-facing plane at (20, 0, 30); the plane
        # snap takes the z away, so the radius is 20 and the plane is flat.
        pixels = screen_of((20, 0, 30))
        panel._handle_click(pixels, False)
        assert len(core.circles(sketch)) == 1, core.circles(sketch)
        assert abs(core.circle_radius(sketch, 0) - 20.0) < 1e-6
        normal = core.circle_normals(sketch)[0]
        assert abs(normal[1] + 1.0) < 1e-6, normal
    finally:
        core.set_snap_mode(sketch, "None")
        _GUI.ActiveDocument.ActiveView = original_view
        panel.reject()
        App.closeDocument(document.Name)


def test_a_circle_cannot_be_drawn_edge_on():
    """A radius point straight behind the centre has no circle to show."""
    document = App.newDocument("panel_circle_edge_on")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (0, 50, 0))
    front = FakeFrontView()
    original_view = _GUI.ActiveDocument.ActiveView
    _GUI.ActiveDocument.ActiveView = front
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        core.set_snap_mode(sketch, "Points")
        panel._set_tool("circle")
        click(panel, (0, 0, 0))
        # The point behind the centre projects onto the same pixels as the
        # centre: the circle through them would be seen edge-on.
        panel._handle_click(screen_of((0, 50, 0)), False)
        assert core.circles(sketch) == [], core.circles(sketch)
        assert "edge-on" in panel.status.text(), panel.status.text()
    finally:
        core.set_snap_mode(sketch, "None")
        _GUI.ActiveDocument.ActiveView = original_view
        panel.reject()
        App.closeDocument(document.Name)


def test_the_circle_preview_is_drawn_as_the_circle():
    """The view shows the whole circle with its radius, not a straight band."""
    from freecad.Sketch3D import viewprovider

    document = App.newDocument("panel_circle_preview_scene")
    sketch = core.create(document)
    for position in ((0, 0, 0), (10, 0, 0)):
        core.add_point(sketch, position)
    view_object = FakeViewObject(sketch)
    proxy = viewprovider.ViewProviderSketch(view_object)
    proxy.attach(view_object)
    try:
        proxy.set_preview(
            0, (10.0, 0.0, 0.0), circle=((0.0, 0.0, 0.0), (0.0, 0.0, 1.0), 10.0)
        )
        assert proxy.preview_circle is not None, proxy.preview_circle
        coordinates = scene_coordinates(proxy.nodes.geometry_root)
        on_circle = [
            point
            for point in coordinates
            if abs(math.hypot(point[0], point[1]) - 10.0) < 1e-4
        ]
        assert len(on_circle) > 60, len(on_circle)
        # The radius line starts at the centre.
        assert min(math.hypot(point[0], point[1]) for point in coordinates) < 1e-6
        # Clearing the preview clears the circle too, and the next band is not
        # mistaken for one.
        proxy.set_preview(None)
        assert proxy.preview_circle is None, proxy.preview_circle
        proxy.set_preview(0, (10.0, 0.0, 0.0))
        assert proxy.preview_circle is None
        assert proxy.preview is not None
    finally:
        App.closeDocument(document.Name)


def test_the_circle_tool_refuses_a_circle_it_cannot_draw():
    """A circle the size of a dot, and a circle that is already there."""
    document = App.newDocument("panel_circle_refusals")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._set_tool("circle")
        click(panel, (0, 0, 0))
        pixels = screen_of((0, 0, 0))
        panel._handle_click((pixels[0] + 2, pixels[1]), False)
        assert core.circles(sketch) == [], core.circles(sketch)
        assert "too small" in panel.status.text(), panel.status.text()

        # The centre is still waiting, so a click clear of it draws the circle.
        panel._handle_click((pixels[0] + 40, pixels[1]), False)
        assert len(core.circles(sketch)) == 1, core.circles(sketch)
        assert abs(core.circle_radius(sketch, 0) - 40.0) < 1e-6

        # The same centre and rim again is the same edge, so it is refused.
        click(panel, (0, 0, 0))
        click(panel, (40, 0, 0))
        assert len(core.circles(sketch)) == 1, core.circles(sketch)
        assert "already there" in panel.status.text(), panel.status.text()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_circle_is_picked_from_its_curve_and_deleted_by_the_key():
    """The curve is what the click lands on, and the key takes only the circle."""
    document = App.newDocument("panel_circle_delete")
    document.UndoMode = 1
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (20, 0, 0))
    core.add_circle(sketch, 0, 1, (0, 0, 1))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        press(panel, (0, 20, 0))
        release(panel, (0, 20, 0))
        assert panel.selected_circles == [0], panel.selected_circles
        assert "circle(s)" in panel.selection_label.text(), (
            panel.selection_label.text()
        )

        assert delete_key(panel)
        assert core.circles(sketch) == [], core.circles(sketch)
        # The circle's own points were not selected, but nothing else used
        # them, so they went with it.
        assert len(sketch.Points) == 0, [tuple(p) for p in sketch.Points]

        document.undo()
        document.recompute()
        assert core.circles(sketch) == [(0, 1)], core.circles(sketch)
        panel._update_ui()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_panel_toggles_a_circle_as_construction():
    document = App.newDocument("panel_circle_construction")
    document.UndoMode = 1
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (20, 0, 0))
    core.add_circle(sketch, 0, 1, (0, 0, 1))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(circles=[0])
        panel._construction_clicked()
        assert core.construction(sketch, "Circle") == [True], core.construction(
            sketch, "Circle"
        )
        assert "construction" in panel.selection_label.text()
        assert core.circle_edge_name(sketch, 0) is None
        panel._construction_clicked()
        assert core.construction(sketch, "Circle") == [False]
        assert core.circle_edge_name(sketch, 0) == "Edge1"
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_locking_a_circle_holds_its_centre_and_rim():
    document = App.newDocument("panel_circle_lock")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (20, 0, 0))
    core.add_circle(sketch, 0, 1, (0, 0, 1))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(circles=[0])
        panel._apply_constraint("Lock")
        constraints = core.constraints_of(sketch)
        assert len(constraints) == 1, constraints
        assert constraints[0]["type"] == "Lock", constraints[0]
        assert constraints[0]["refs"] == [0, 1], constraints[0]
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_collapsed_circle_is_still_found_at_its_centre():
    """A circle whose rim sits on its centre has no curve: its centre is it."""
    document = App.newDocument("panel_circle_collapsed")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (20, 0, 0))
    core.add_circle(sketch, 0, 1, (0, 0, 1))
    core.add_constraint(sketch, {"type": "Coincident", "refs": [0, 1]})
    core.solve(sketch)
    assert core.circle_radius(sketch, 0) < 1e-9, core.circle_radius(sketch, 0)
    # No radius, no edge, no name: nothing is drawn and nothing is numbered.
    assert core.circle_edge_name(sketch, 0) is None
    assert len(core.profile_shape(sketch).Edges) == 0

    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        centre = panel._to_screen(tuple(sketch.Points[0]))
        assert centre is not None
        assert panel._nearest_circle(centre) == 0
        away = (centre[0] + 60.0, centre[1] + 60.0)
        assert panel._nearest_circle(away) is None
        # The point at that spot is the smaller target, so the point is what a
        # click picks - and deleting it takes the collapsed circle with it.
        core.delete_point(sketch, 0)
        assert core.circles(sketch) == [], core.circles(sketch)
        panel._update_ui()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_panel_sizes_an_arc_and_a_circle():
    document = App.newDocument("panel_size")
    document.UndoMode = 1
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (5, 5, 0))
    core.add_point(sketch, (20, 0, 0))
    core.add_point(sketch, (23, 0, 0))
    core.add_arc(sketch, 0, 1, 2)
    core.add_circle(sketch, 3, 4, (0, 0, 1))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original = QtWidgets.QInputDialog.getDouble
    asked = []
    answer = {"value": 12.0}

    def stub(*args, **kwargs):
        asked.append(args)
        return (answer["value"], True)

    try:
        QtWidgets.QInputDialog.getDouble = staticmethod(stub)

        # The Radius button on an arc, with the dialog offering 5.
        panel._select(arcs=[0])
        panel._apply_constraint("Radius")
        rows = [row for row in core.constraints_of(sketch) if row["type"] == "Radius"]
        assert len(rows) == 1, rows
        assert rows[0]["refs"] == [0] and rows[0]["kinds"] == ["Arc"], rows[0]
        assert core.constraint_text(rows[0], sketch) == "Radius A1 = 12"
        assert "Radius A1 = 12" in panel.constraint_list.item(0).text()
        assert sketch.SolvedOK, sketch.SolverMessage
        assert abs(core.element_radius(sketch, "Arc", 0) - 12.0) < 1e-6
        assert abs(asked[-1][3] - 5.0) < 1e-6, asked[-1]
        assert asked[-1][2] == "Radius of the selected element:", asked[-1]

        # The Diameter button on the circle: its dialog offers 6, twice 3.
        answer["value"] = 4.0
        panel._select(circles=[0])
        panel._apply_constraint("Diameter")
        rows = [row for row in core.constraints_of(sketch) if row["type"] == "Diameter"]
        assert len(rows) == 1, rows
        assert rows[0]["kinds"] == ["Circle"], rows[0]
        assert core.constraint_text(rows[0], sketch) == "Diameter C1 = 4"
        assert sketch.SolvedOK, sketch.SolverMessage
        assert abs(core.element_radius(sketch, "Circle", 0) - 2.0) < 1e-6
        assert abs(asked[-1][3] - 6.0) < 1e-6, asked[-1]

        # Pressing Radius on that circle changes the row, not adds a second.
        answer["value"] = 3.0
        panel._select(circles=[0])
        panel._apply_constraint("Radius")
        sizes = [
            row
            for row in core.constraints_of(sketch)
            if row["type"] in core.SIZE_CONSTRAINTS
        ]
        assert len(sizes) == 2, sizes
        assert sizes[1]["type"] == "Radius" and sizes[1]["value"] == 3.0, sizes[1]
        assert abs(core.element_radius(sketch, "Circle", 0) - 3.0) < 1e-6
        assert "Radius C1 = 3" in panel.constraint_list.item(1).text()
    finally:
        QtWidgets.QInputDialog.getDouble = original
        panel.reject()
        App.closeDocument(document.Name)


def test_a_size_needs_one_arc_or_circle():
    document = App.newDocument("panel_size_refused")
    sketch = core.create(document)
    for point in (
        (0, 0, 0),
        (10, 0, 0),
        (0, 10, 0),
        (5, 15, 0),
        (10, 10, 0),
        (20, 20, 0),
        (25, 20, 0),
        (0, 20, 0),
        (10, 20, 0),
        (20, 20, 0),
    ):
        core.add_point(sketch, point)
    core.add_segment(sketch, 0, 1)
    core.add_arc(sketch, 2, 3, 4)
    core.add_circle(sketch, 5, 6, (0, 0, 1))
    core.add_arc(sketch, 7, 8, 9)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original = QtWidgets.QInputDialog.getDouble
    answer = {"value": 5.0}

    def stub(*args, **kwargs):
        return (answer["value"], True)

    try:
        QtWidgets.QInputDialog.getDouble = staticmethod(stub)

        panel._select()
        panel._apply_constraint("Radius")
        assert "takes one arc or one circle" in panel.status.text(), panel.status.text()

        panel._select(segments=[0])
        panel._apply_constraint("Radius")
        assert "takes one arc or one circle" in panel.status.text(), panel.status.text()

        panel._select(arcs=[0], circles=[0])
        panel._apply_constraint("Diameter")
        assert "takes one arc or one circle" in panel.status.text(), panel.status.text()

        # A size of nothing has no edge to hold.
        answer["value"] = 0.0
        panel._select(arcs=[0])
        panel._apply_constraint("Radius")
        assert "more than zero" in panel.status.text(), panel.status.text()

        # An arc whose points are in a line has no radius to show.
        panel._select(arcs=[1])
        panel._apply_constraint("Radius")
        assert "has no radius yet" in panel.status.text(), panel.status.text()
        assert core.constraints_of(sketch) == [], core.constraints_of(sketch)

        # The element's own points may ride along in the selection - a drag
        # selects them - but a point that is not on it is a different intent.
        answer["value"] = 5.0
        panel._select(points=[3], arcs=[0])
        panel._apply_constraint("Radius")
        assert len(core.constraints_of(sketch)) == 1, core.constraints_of(sketch)
        panel._select(points=[0], arcs=[0])
        panel._apply_constraint("Diameter")
        assert "clear the other points" in panel.status.text(), panel.status.text()
        assert len(core.constraints_of(sketch)) == 1, core.constraints_of(sketch)
    finally:
        QtWidgets.QInputDialog.getDouble = original
        panel.reject()
        App.closeDocument(document.Name)


def test_the_size_dialog_can_hold_the_size_it_offers():
    # Chord ten with a bulge of a millionth: the radius is millions long, and
    # the dialog must not clamp the number it offered.
    document = App.newDocument("panel_size_big")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (5, 1e-6, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_arc(sketch, 0, 1, 2)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original = QtWidgets.QInputDialog.getDouble
    asked = []

    def stub(*args, **kwargs):
        asked.append(args)
        return (args[3], True)

    try:
        radius = core.element_radius(sketch, "Arc", 0)
        assert radius is not None and radius > 1e6, radius
        QtWidgets.QInputDialog.getDouble = staticmethod(stub)
        panel._select(arcs=[0])
        panel._apply_constraint("Radius")
        assert asked, asked
        assert abs(asked[-1][3] - radius) <= 1e-9 * radius, (asked[-1], radius)
        assert asked[-1][5] >= radius, asked[-1]
        assert sketch.SolvedOK, sketch.SolverMessage
        assert abs(core.element_radius(sketch, "Arc", 0) - radius) <= 1e-6 * radius
    finally:
        QtWidgets.QInputDialog.getDouble = original
        panel.reject()
        App.closeDocument(document.Name)


def test_the_panel_edits_a_radius():
    document = App.newDocument("panel_size_edit")
    document.UndoMode = 1
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (5, 5, 0))
    core.add_arc(sketch, 0, 1, 2)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original = QtWidgets.QInputDialog.getDouble
    answer = {"value": 10.0}

    def stub(*args, **kwargs):
        return (answer["value"], True)

    try:
        QtWidgets.QInputDialog.getDouble = staticmethod(stub)
        panel._select(arcs=[0])
        panel._apply_constraint("Radius")
        assert len(core.constraints_of(sketch)) == 1, core.constraints_of(sketch)

        answer["value"] = 7.0
        panel.constraint_list.setCurrentRow(0)
        panel.edit_button.click()
        constraint = core.constraints_of(sketch)[0]
        assert constraint["value"] == 7.0, constraint
        assert abs(core.element_radius(sketch, "Arc", 0) - 7.0) < 1e-6

        # An edit to nothing is refused with the words an add uses, and the row
        # keeps the size it had.
        answer["value"] = 0.0
        panel.constraint_list.setCurrentRow(0)
        panel.edit_button.click()
        assert "more than zero" in panel.status.text(), panel.status.text()
        assert core.constraints_of(sketch)[0]["value"] == 7.0
    finally:
        QtWidgets.QInputDialog.getDouble = original
        panel.reject()
        App.closeDocument(document.Name)


def test_the_panel_adds_a_tangent_from_a_segment_and_an_arc():
    document = App.newDocument("panel_tangent")
    document.UndoMode = 1
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (1, 1, 0))
    core.add_point(sketch, (2, 0, 0))
    core.add_segment(sketch, 0, 1)
    core.add_arc(sketch, 0, 2, 3)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(segments=[0], arcs=[0])
        panel._apply_constraint("Tangent")
        rows = [row for row in core.constraints_of(sketch) if row["type"] == "Tangent"]
        assert len(rows) == 1, rows
        assert rows[0]["refs"] == [0, 0], rows[0]
        assert rows[0]["kinds"] == ["Segment", "Arc"], rows[0]
        assert core.constraint_text(rows[0], sketch) == "Tangent S1, A1"
        assert panel.constraint_list.count() == 1, panel.constraint_list.count()
        assert "Tangent S1, A1" in panel.constraint_list.item(0).text()
        assert sketch.SolvedOK, sketch.SolverMessage

        # The same two elements again are refused, not added twice.
        panel._select(segments=[0], arcs=[0])
        panel._apply_constraint("Tangent")
        assert len(
            [row for row in core.constraints_of(sketch) if row["type"] == "Tangent"]
        ) == 1
        assert "already have a Tangent" in panel.status.text(), panel.status.text()

        # The joint itself in the selection is harmless; a point that is not
        # the joint says the user meant something else.
        panel._select(points=[0], segments=[0], arcs=[0])
        panel._apply_constraint("Tangent")
        assert "already have a Tangent" in panel.status.text(), panel.status.text()
        panel._select(points=[1], segments=[0], arcs=[0])
        panel._apply_constraint("Tangent")
        assert "clear the other points" in panel.status.text(), panel.status.text()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_tangent_button_makes_two_loose_lines_collinear():
    document = App.newDocument("panel_collinear")
    document.UndoMode = 1
    sketch = core.create(document)
    for position in ((0, 0, 0), (10, 0, 0), (2, -5, 0), (2, 5, 0)):
        core.add_point(sketch, position)
    core.add_segment(sketch, 0, 1)
    core.add_segment(sketch, 2, 3)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        # Two lines with no joint get the button's other use: collinearity.
        panel._select(segments=[0, 1])
        panel._apply_constraint("Tangent")
        rows = [
            row for row in core.constraints_of(sketch) if row["type"] == "Collinear"
        ]
        assert len(rows) == 1, core.constraints_of(sketch)
        assert rows[0]["refs"] == [0, 1], rows[0]
        assert core.constraint_text(rows[0], sketch) == "Collinear S1, S2"
        assert panel.constraint_list.item(0).text() == "Collinear S1, S2"
        assert "one endless line" in panel.status.text(), panel.status.text()
        assert sketch.SolvedOK, sketch.SolverMessage
        # The two lines turn and slide onto one line; neither is stretched.
        assert abs(core.segment_length(sketch, 0) - 10.0) < 1e-6
        assert abs(core.segment_length(sketch, 1) - 10.0) < 1e-6

        # The same two lines again are refused, not added twice.
        panel._select(segments=[0, 1])
        panel._apply_constraint("Tangent")
        assert "already have a Collinear" in panel.status.text(), panel.status.text()
        assert len(
            [
                row
                for row in core.constraints_of(sketch)
                if row["type"] == "Collinear"
            ]
        ) == 1

        # A point that is not on either line says the user meant something else.
        core.add_point(sketch, (20, 5, 0))
        panel._select(points=[4], segments=[0, 1])
        panel._apply_constraint("Tangent")
        assert "clear the other points" in panel.status.text(), panel.status.text()
        assert len(
            [
                row
                for row in core.constraints_of(sketch)
                if row["type"] == "Collinear"
            ]
        ) == 1

        # A line with no length has no direction to be collinear with.
        core.add_point(sketch, (30, 0, 0))
        core.add_point(sketch, (30, 0, 0))
        core.add_segment(sketch, 5, 6)
        panel._select(segments=[0, 2])
        panel._apply_constraint("Tangent")
        assert "no length" in panel.status.text(), panel.status.text()

        # Two lines that share a point are still a joint Tangent: the button
        # keeps both uses.
        core.add_segment(sketch, 1, 4)
        panel._select(segments=[0, 3])
        panel._apply_constraint("Tangent")
        tangents = [
            row for row in core.constraints_of(sketch) if row["type"] == "Tangent"
        ]
        assert len(tangents) == 1, core.constraints_of(sketch)
        assert tangents[0]["kinds"] == ["Segment", "Segment"], tangents[0]
        assert core.tangent_corners(sketch, tangents[0]) == (1, 1), tangents[0]

        # Two lines over the same two points are the same line: no row is
        # needed, and a row would hold nothing.
        core.add_segment(sketch, 0, 1)
        panel._select(segments=[0, 4])
        panel._apply_constraint("Tangent")
        assert "same two points" in panel.status.text(), panel.status.text()
        assert len(
            [
                row
                for row in core.constraints_of(sketch)
                if row["type"] == "Collinear"
            ]
        ) == 1
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_panel_adds_a_tangent_from_a_line_and_a_circle():
    document = App.newDocument("panel_tangent_line_circle")
    sketch = core.create(document)
    for position in ((0, 0, 0), (5, 0, 0), (-6, 4, 2), (6, 4, 2)):
        core.add_point(sketch, position)
    core.add_segment(sketch, 2, 3)
    core.add_circle(sketch, 0, 1, (0, 0, 1))
    core.add_constraint(sketch, {"type": "Lock", "refs": [0], "value": [0, 0, 0]})
    core.add_constraint(
        sketch, {"type": "Radius", "refs": [0], "kinds": ["Circle"], "value": 5.0}
    )
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        # The circle's own points may be in the selection too.
        panel._select(points=[0, 1], segments=[0], circles=[0])
        panel._apply_constraint("Tangent")
        rows = [row for row in core.constraints_of(sketch) if row["type"] == "Tangent"]
        assert len(rows) == 1, rows
        assert rows[0]["refs"] == [0, 0], rows[0]
        assert rows[0]["kinds"] == ["Segment", "Circle"], rows[0]
        assert "mode" not in rows[0], rows[0]
        assert core.constraint_text(rows[0], sketch) == "Tangent S1, C1"
        assert sketch.SolvedOK, sketch.SolverMessage

        points = [tuple(point) for point in sketch.Points]
        normal = core.circle_normals(sketch)[0]
        direction = geometry.sub(points[3], points[2])
        unit = geometry.unit(direction)
        distance = geometry.length(
            geometry.cross(geometry.sub(points[2], points[0]), unit)
        )
        offset = geometry.sub(points[1], points[0])
        radius = geometry.length(
            geometry.sub(offset, geometry.scale(normal, geometry.dot(offset, normal)))
        )
        assert abs(distance - radius) < 1e-5, (distance, radius)
        assert abs(geometry.dot(unit, normal)) < 1e-6
        assert abs(geometry.length(direction) - 12.0) < 1e-6
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_panel_adds_a_tangent_from_two_circles():
    document = App.newDocument("panel_tangent_circles")
    sketch = core.create(document)
    for position in ((0, 0, 0), (2, 0, 0), (5, 0, 0), (6, 0, 0)):
        core.add_point(sketch, position)
    core.add_circle(sketch, 0, 1, (0, 0, 1))
    core.add_circle(sketch, 2, 3, (0, 0, 1))
    core.add_constraint(sketch, {"type": "Lock", "refs": [0], "value": [0, 0, 0]})
    core.add_constraint(
        sketch, {"type": "Radius", "refs": [0], "kinds": ["Circle"], "value": 2.0}
    )
    core.add_constraint(
        sketch, {"type": "Radius", "refs": [1], "kinds": ["Circle"], "value": 1.0}
    )
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(circles=[0, 1])
        panel._apply_constraint("Tangent")
        rows = [row for row in core.constraints_of(sketch) if row["type"] == "Tangent"]
        assert len(rows) == 1, rows
        assert rows[0]["refs"] == [0, 1], rows[0]
        assert rows[0]["kinds"] == ["Circle", "Circle"], rows[0]
        assert rows[0]["mode"] == "External", rows[0]
        assert core.constraint_text(rows[0], sketch) == "Tangent C1, C2"
        assert sketch.SolvedOK, sketch.SolverMessage
        points = [tuple(point) for point in sketch.Points]
        assert abs(geometry.length(geometry.sub(points[2], points[0])) - 3.0) < 1e-6
        assert abs(geometry.length(geometry.sub(points[1], points[0])) - 2.0) < 1e-6
        assert abs(geometry.length(geometry.sub(points[3], points[2])) - 1.0) < 1e-6
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def _nearest_on_rim(centre, normal, radius, other):
    """The point of one circle nearest *other*, given its centre and plane."""
    offset = [other[index] - centre[index] for index in range(3)]
    depth = sum(offset[index] * normal[index] for index in range(3))
    flat = [offset[index] - depth * normal[index] for index in range(3)]
    size = math.sqrt(sum(value * value for value in flat))
    return [centre[index] + radius * flat[index] / size for index in range(3)]


def test_two_circles_in_different_planes_are_refused():
    """A tangent pair shares one plane, so two that face apart are refused."""
    document = App.newDocument("panel_tangent_planes")
    sketch = core.create(document)
    for position in ((0, 0, 0), (2, 0, 0), (5, 0, 0), (5, 1, 0)):
        core.add_point(sketch, position)
    core.add_circle(sketch, 0, 1, (0, 0, 1))
    core.add_circle(sketch, 2, 3, (1, 0, 0))
    core.add_constraint(sketch, {"type": "Lock", "refs": [0], "value": [0, 0, 0]})
    core.add_constraint(
        sketch, {"type": "Radius", "refs": [0], "kinds": ["Circle"], "value": 2.0}
    )
    core.add_constraint(
        sketch, {"type": "Radius", "refs": [1], "kinds": ["Circle"], "value": 1.0}
    )
    row = {"type": "Tangent", "refs": [0, 1], "kinds": ["Circle", "Circle"]}
    message = core.tangent_remote_problem(sketch, row)
    assert message is not None, row
    assert "same plane" in message, message
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(circles=[0, 1])
        panel._apply_constraint("Tangent")
        rows = [row for row in core.constraints_of(sketch) if row["type"] == "Tangent"]
        assert rows == [], rows
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_an_angle_that_breaks_the_shared_plane_is_refused():
    """The angle keeps its say, so a tangency that needs one plane fails."""
    document = App.newDocument("panel_tangent_angle_conflict")
    sketch = core.create(document)
    for position in ((0, 0, 0), (2, 0, 0), (5, 0, 0), (6, 0, 0)):
        core.add_point(sketch, position)
    core.add_circle(sketch, 0, 1, (0, 0, 1))
    core.add_circle(sketch, 2, 3, (0, 0, 1))
    core.add_constraint(sketch, {"type": "Lock", "refs": [0], "value": [0, 0, 0]})
    core.add_constraint(
        sketch, {"type": "Radius", "refs": [0], "kinds": ["Circle"], "value": 2.0}
    )
    core.add_constraint(
        sketch, {"type": "Radius", "refs": [1], "kinds": ["Circle"], "value": 1.0}
    )
    core.add_constraint(
        sketch,
        {
            "type": "NormalAngleElement",
            "refs": [0, 1],
            "kinds": ["Circle", "Circle"],
            "value": 30.0,
        },
    )
    core.solve(sketch)
    assert sketch.SolvedOK, sketch.SolverMessage
    core.add_constraint(
        sketch,
        {
            "type": "Tangent",
            "refs": [0, 1],
            "kinds": ["Circle", "Circle"],
            "mode": "External",
        },
    )
    core.solve(sketch)
    normals = [tuple(normal) for normal in sketch.CircleNormals]
    tilt = math.degrees(
        math.acos(
            max(
                -1.0,
                min(
                    1.0,
                    sum(normals[0][index] * normals[1][index] for index in range(3)),
                ),
            )
        )
    )
    # The angle keeps the planes 30 degrees apart, so the pair cannot share the
    # one plane a Tangent needs, and the solve says so.
    assert abs(tilt - 30.0) < 1e-6, (tilt, normals)
    assert not sketch.SolvedOK, sketch.SolverMessage
    App.closeDocument(document.Name)


def test_dragging_a_tangent_circle_pitches_the_pair():
    """The pair stays one plane, and dragging a point turns that plane."""
    document = App.newDocument("panel_tangent_pitch")
    sketch = core.create(document)
    for position in ((0, 0, 0), (2, 0, 0), (5, 0, 0), (6, 0, 0)):
        core.add_point(sketch, position)
    core.add_circle(sketch, 0, 1, (0, 0, 1))
    core.add_circle(sketch, 2, 3, (0, 0, 1))
    core.add_constraint(sketch, {"type": "Lock", "refs": [0], "value": [0, 0, 0]})
    core.add_constraint(
        sketch, {"type": "Radius", "refs": [0], "kinds": ["Circle"], "value": 2.0}
    )
    core.add_constraint(
        sketch, {"type": "Radius", "refs": [1], "kinds": ["Circle"], "value": 1.0}
    )
    core.add_constraint(
        sketch,
        {
            "type": "Tangent",
            "refs": [0, 1],
            "kinds": ["Circle", "Circle"],
            "mode": "External",
        },
    )
    front = FakeFrontView()
    original_view = _GUI.ActiveDocument.ActiveView
    _GUI.ActiveDocument.ActiveView = front
    try:
        panel = taskpanel.SketchTaskPanel(sketch)
        panel.open()
        try:
            # Six drags of the second circle's centre, each a step up out of
            # the plane, as a front view sees it.  A drag only starts once the
            # cursor has travelled past the panel's threshold.
            for _step in range(6):
                points = [tuple(point) for point in sketch.Points]
                drag(
                    panel,
                    points[2],
                    (points[2][0], points[2][1], points[2][2] + 5.0),
                )
            assert sketch.SolvedOK, sketch.SolverMessage
        finally:
            panel.reject()
    finally:
        _GUI.ActiveDocument.ActiveView = original_view

    normals = [tuple(normal) for normal in sketch.CircleNormals]
    for index in range(3):
        assert abs(normals[0][index] - normals[1][index]) < 1e-6, normals
    assert normals[0][2] < 0.99, normals  # the shared plane turned
    points = [tuple(point) for point in sketch.Points]
    offset = [points[2][index] - points[0][index] for index in range(3)]
    distance = math.sqrt(sum(value * value for value in offset))
    assert abs(distance - 3.0) < 1e-6, points
    # Neither circle changed size: each rim stayed in its own plane.
    for centre, rim, size in ((0, 1, 2.0), (2, 3, 1.0)):
        span = [points[rim][index] - points[centre][index] for index in range(3)]
        radius = math.sqrt(sum(value * value for value in span))
        assert abs(radius - size) < 1e-6, (centre, radius, points)
    contact_a = _nearest_on_rim(points[0], normals[0], 2.0, points[2])
    contact_b = _nearest_on_rim(points[2], normals[1], 1.0, points[0])
    for index in range(3):
        assert abs(contact_a[index] - contact_b[index]) < 1e-6, (
            contact_a,
            contact_b,
        )
    App.closeDocument(document.Name)


def test_the_panel_chooses_the_inside_tangent():
    document = App.newDocument("panel_tangent_inside")
    sketch = core.create(document)
    # The inner circle is 4 above the first circle's plane: its in-plane
    # centre distance is 3.2, so the inside branch is the nearer one.
    for position in ((0, 0, 0), (5, 0, 0), (3.2, 0, 4), (5.2, 0, 4)):
        core.add_point(sketch, position)
    core.add_circle(sketch, 0, 1, (0, 0, 1))
    core.add_circle(sketch, 2, 3, (0, 0, 1))
    core.add_constraint(sketch, {"type": "Lock", "refs": [0], "value": [0, 0, 0]})
    core.add_constraint(
        sketch, {"type": "Radius", "refs": [0], "kinds": ["Circle"], "value": 5.0}
    )
    core.add_constraint(
        sketch, {"type": "Radius", "refs": [1], "kinds": ["Circle"], "value": 2.0}
    )
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(circles=[0, 1])
        panel._apply_constraint("Tangent")
        rows = [row for row in core.constraints_of(sketch) if row["type"] == "Tangent"]
        assert len(rows) == 1, rows
        assert rows[0]["mode"] == "Internal", rows[0]
        assert core.constraint_text(rows[0], sketch) == "Tangent C1, C2 (inside)"
        assert sketch.SolvedOK, sketch.SolverMessage
        points = [tuple(point) for point in sketch.Points]
        # The pair shares one plane, and that plane tilted to take both
        # centres in.  The inside touch leaves 3 between the centres.
        normals = [tuple(normal) for normal in sketch.CircleNormals]
        for index in range(3):
            assert abs(normals[0][index] - normals[1][index]) < 1e-6, normals
        offset = geometry.sub(points[2], points[0])
        assert abs(geometry.length(offset) - 3.0) < 1e-6, points
        assert abs(geometry.dot(offset, normals[0])) < 1e-6, (offset, normals)
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_panel_adds_a_tangent_from_a_circle_and_an_arc():
    document = App.newDocument("panel_tangent_circle_arc")
    sketch = core.create(document)
    for position in ((0, 0, 0), (2, 0, 0), (4, 0, 0), (5, 1, 0), (6, 0, 0)):
        core.add_point(sketch, position)
    core.add_arc(sketch, 2, 3, 4)
    core.add_circle(sketch, 0, 1, (0, 0, 1))
    core.add_constraint(sketch, {"type": "Lock", "refs": [0], "value": [0, 0, 0]})
    core.add_constraint(
        sketch, {"type": "Radius", "refs": [0], "kinds": ["Circle"], "value": 2.0}
    )
    core.add_constraint(
        sketch, {"type": "Radius", "refs": [0], "kinds": ["Arc"], "value": 1.0}
    )
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(arcs=[0], circles=[0])
        panel._apply_constraint("Tangent")
        rows = [row for row in core.constraints_of(sketch) if row["type"] == "Tangent"]
        assert len(rows) == 1, rows
        assert rows[0]["refs"] == [0, 0], rows[0]
        assert rows[0]["kinds"] == ["Arc", "Circle"], rows[0]
        assert rows[0]["mode"] == "External", rows[0]
        assert core.constraint_text(rows[0], sketch) == "Tangent A1, C1"
        assert sketch.SolvedOK, sketch.SolverMessage
        points = [tuple(point) for point in sketch.Points]
        drawn = geometry.circle_through(points[2], points[3], points[4])
        assert drawn is not None, points
        assert abs(geometry.length(geometry.sub(drawn[0], points[0])) - 3.0) < 1e-6
        normal = geometry.arc_normal(points[2], points[3], points[4])
        assert normal is not None, points
        assert abs(geometry.dot(normal, (0.0, 0.0, 1.0))) > 1.0 - 1e-6
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_panel_refuses_a_tangent_with_no_direction():
    document = App.newDocument("panel_tangent_flat")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (1, 1, 0))
    core.add_point(sketch, (2, 2, 0))
    core.add_segment(sketch, 0, 1)
    core.add_arc(sketch, 0, 2, 3)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        # The arc's points are in a line: it has no tangent at the joint.
        panel._select(segments=[0], arcs=[0])
        panel._apply_constraint("Tangent")
        assert core.constraints_of(sketch) == [], core.constraints_of(sketch)
        assert "has no direction at the joint" in panel.status.text(), panel.status.text()

        # The same arc, made almost flat.  Whichever way the solver's own check
        # goes, a pair the panel lets in must not come back as "Cannot act":
        # either it is refused here, or the solve holds.
        sketch.Points = [
            App.Vector(0, 0, 0),
            App.Vector(10, 0, 0),
            App.Vector(20, 1e-6, 0),
            App.Vector(40, 0, 0),
        ]
        panel._select(segments=[0], arcs=[0])
        panel._apply_constraint("Tangent")
        rows = [row for row in core.constraints_of(sketch) if row["type"] == "Tangent"]
        if rows:
            assert sketch.SolvedOK, sketch.SolverMessage
        else:
            assert "has no direction at the joint" in panel.status.text(), (
                panel.status.text()
            )
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_tangent_needs_a_joint_at_the_panel_too():
    document = App.newDocument("panel_tangent_refused")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (0, 20, 0))
    core.add_point(sketch, (1, 21, 0))
    core.add_point(sketch, (2, 20, 0))
    core.add_segment(sketch, 0, 1)
    core.add_arc(sketch, 2, 3, 4)
    core.add_circle(sketch, 3, 4, (0, 0, 1))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        # The segment and the arc do not touch: there is no joint to constrain.
        panel._select(segments=[0], arcs=[0])
        panel._apply_constraint("Tangent")
        assert core.constraints_of(sketch) == [], core.constraints_of(sketch)
        assert "share one point" in panel.status.text(), panel.status.text()

        # One element is not a pair.
        panel._select(segments=[0])
        panel._apply_constraint("Tangent")
        assert core.constraints_of(sketch) == [], core.constraints_of(sketch)
        assert "two segments, arcs" in panel.status.text(), panel.status.text()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_half_drawn_circle_is_dropped_with_its_centre():
    """A delete that shifts the indices drops the centre rather than reuse one."""
    document = App.newDocument("panel_circle_half")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._set_tool("circle")
        click(panel, (-20, 0, 0))
        assert panel.circle_centre is not None
        core.delete_point(sketch, 0)
        assert panel._live_circle_centre() is None
        assert panel.circle_centre is None

        # Escape forgets one too, so the tool can be left mid-circle.
        click(panel, (-20, 0, 0))
        assert panel.circle_centre is not None
        panel._on_key({"Key": "ESCAPE", "State": "DOWN"})
        assert panel.tool is None, panel.tool
        assert panel.circle_centre is None
        assert core.circles(sketch) == [], core.circles(sketch)
        # The centre the tool placed goes with the half-drawn circle.
        assert len(sketch.Points) == 0, [tuple(p) for p in sketch.Points]
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_three_point_circle_tool_draws_a_circle_through_them():
    """Three existing rim points make the exact circle through all of them."""
    document = App.newDocument("panel_circle3")
    document.UndoMode = 1
    sketch = core.create(document)
    positions = ((10, 0, 0), (0, 10, 0), (-10, 0, 0))
    for position in positions:
        core.add_point(sketch, position)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._set_tool("circle3")
        assert panel.instructions.text() == taskpanel._INSTRUCTIONS["circle3"]
        click(panel, positions[0])
        assert [index for index, _spot in panel.circle_rims] == [0], panel.circle_rims
        assert "second point" in panel.status.text(), panel.status.text()
        click(panel, positions[1])
        assert [index for index, _spot in panel.circle_rims] == [0, 1], (
            panel.circle_rims
        )
        assert "third point" in panel.status.text(), panel.status.text()

        before = document.UndoCount
        click(panel, positions[2])
        assert document.UndoCount == before + 1, (before, document.UndoCount)
        # The centre is the fourth point; the first rim point is the rim.
        assert core.circles(sketch) == [(3, 0)], core.circles(sketch)
        assert len(sketch.Points) == 4, [tuple(p) for p in sketch.Points]
        centre = tuple(sketch.Points[3])
        assert max(abs(value) for value in centre) < 1e-6, centre
        assert abs(core.circle_radius(sketch, 0) - 10.0) < 1e-6
        normal = core.circle_normals(sketch)[0]
        assert abs(abs(normal[2]) - 1.0) < 1e-6, normal
        assert panel.selected_circles == [0], panel.selected_circles
        assert panel.circle_rims == [], panel.circle_rims
        assert panel.tool == "circle3", panel.tool

        # The circle, its centre and its OnCircle rows are one undo step.
        document.undo()
        document.recompute()
        assert core.circles(sketch) == [], core.circles(sketch)
        assert core.constraints_of(sketch) == [], core.constraints_of(sketch)
        assert len(sketch.Points) == 3, [tuple(p) for p in sketch.Points]
        panel._update_ui()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_centre_first_three_point_circle_uses_centre_rim_and_plane():
    """Centre, rim and a third point make a circle in that plane."""
    document = App.newDocument("panel_circle3centre")
    document.UndoMode = 1
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        set_circle_fix_plane(panel)
        assert panel.instructions.text() == taskpanel._INSTRUCTIONS["circle"]
        click(panel, (0, 0, 0))
        assert panel.circle_plane_centre is not None, panel.circle_plane_centre
        assert panel.circle_plane_centre[0] == 0, panel.circle_plane_centre
        assert "rim" in panel.status.text(), panel.status.text()

        click(panel, (30, 0, 0))
        assert panel.circle_plane_rim is not None, panel.circle_plane_rim
        assert panel.circle_plane_rim[0] == 1, panel.circle_plane_rim
        assert "third point" in panel.status.text(), panel.status.text()

        before = document.UndoCount
        click(panel, (0, 30, 0))
        assert document.UndoCount == before + 1, (before, document.UndoCount)
        assert core.circles(sketch) == [(0, 1)], core.circles(sketch)
        assert abs(core.circle_radius(sketch, 0) - 30.0) < 1e-6
        normal = core.circle_normals(sketch)[0]
        assert abs(abs(normal[2]) - 1.0) < 1e-6, normal
        # The third click set the plane.  The circle keeps a third control
        # point of its own, a quarter turn round its rim from the rim point.
        assert len(sketch.Points) == 3, [tuple(p) for p in sketch.Points]
        across = geometry.sub(tuple(sketch.Points[2]), tuple(sketch.Points[0]))
        along = geometry.sub(tuple(sketch.Points[1]), tuple(sketch.Points[0]))
        assert abs(geometry.length(across) - 30.0) < 1e-6, across
        assert abs(geometry.dot(across, normal)) < 1e-6, across
        assert abs(geometry.dot(across, along)) < 1e-6, (across, along)
        assert panel.selected_circles == [0], panel.selected_circles
        assert panel.circle_plane_centre is None
        assert panel.circle_plane_rim is None
        assert panel.tool == "circle", panel.tool

        # The same centre, rim and plane again is refused.
        click(panel, (0, 0, 0))
        click(panel, (30, 0, 0))
        click(panel, (0, 30, 0))
        assert len(core.circles(sketch)) == 1, core.circles(sketch)
        assert "already there" in panel.status.text(), panel.status.text()

        # Escape drops the half-drawn circle, and the final click is one undo.
        panel._on_key({"Key": "ESCAPE", "State": "DOWN"})
        assert panel.tool is None, panel.tool
        assert panel.circle_plane_centre is None
        assert panel.circle_plane_rim is None
        document.undo()
        document.recompute()
        assert core.circles(sketch) == [], core.circles(sketch)
        assert len(sketch.Points) == 2, [tuple(p) for p in sketch.Points]
        panel._update_ui()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_centre_first_circle_takes_its_tilt_from_the_third_point():
    """A rim snapped off the sketch plane and a third point tilt the circle."""
    document = App.newDocument("panel_circle3centre_plane")
    document.UndoMode = 1
    sketch = core.create(document)
    core.add_point(sketch, (30, 0, 10))  # rim snapped off the sketch plane
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        set_circle_fix_plane(panel)
        click(panel, (0, 0, 0))
        click(panel, (30, 0, 10))
        assert panel.circle_plane_rim is not None and panel.circle_plane_rim[0] == 0

        move_to(panel, (30, 30, 0))
        centre, normal, radius = panel._preview[3]
        expected_radius = math.hypot(30.0, 10.0)
        assert abs(radius - expected_radius) < 1e-6, radius
        assert abs(normal[1]) > 0.2, normal  # not the view plane

        click(panel, (30, 30, 0))
        assert core.circles(sketch) == [(1, 0)], core.circles(sketch)
        normal = core.circle_normals(sketch)[0]
        centre_spot = tuple(sketch.Points[1])
        rim_spot = tuple(sketch.Points[0])
        plane_spot = (30.0, 30.0, 0.0)
        assert abs(geometry.dot(normal, geometry.sub(rim_spot, centre_spot))) < 1e-9
        assert abs(geometry.dot(normal, geometry.sub(plane_spot, centre_spot))) < 1e-9
        assert abs(core.circle_radius(sketch, 0) - expected_radius) < 1e-6
        # The circle keeps a third control point of its own, in that plane and
        # a quarter turn round the rim from the rim point.
        assert len(sketch.Points) == 3, [tuple(p) for p in sketch.Points]
        across = geometry.sub(tuple(sketch.Points[2]), centre_spot)
        assert abs(geometry.length(across) - expected_radius) < 1e-6, across
        assert abs(geometry.dot(across, normal)) < 1e-6, across
        assert abs(geometry.dot(across, geometry.sub(rim_spot, centre_spot))) < 1e-6, (
            across
        )
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_centre_first_circle_refuses_a_third_point_on_its_centre_line():
    document = App.newDocument("panel_circle3centre_refuse")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        set_circle_fix_plane(panel)
        click(panel, (0, 0, 0))
        click(panel, (30, 0, 0))

        click(panel, (60, 0, 0))
        assert core.circles(sketch) == [], core.circles(sketch)
        assert "cannot fix the plane" in panel.status.text(), panel.status.text()

        click(panel, (30, 0, 0))
        assert core.circles(sketch) == [], core.circles(sketch)
        assert "different point" in panel.status.text(), panel.status.text()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_centre_first_circle_accepts_a_rim_in_line_with_the_view_at_a_snap():
    """A rim snapped straight through the view still has a radius and a plane."""
    document = App.newDocument("panel_circle3centre_sight")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 10))  # the rim, hidden behind the centre
    core.add_point(sketch, (0, 0, 0))  # the centre: the later point wins the tie
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        set_circle_fix_plane(panel)
        click(panel, (0, 0, 0))
        assert panel.circle_plane_centre is not None and panel.circle_plane_centre[0] == 1
        click(panel, (0, 0, 0))
        assert panel.circle_plane_rim is not None and panel.circle_plane_rim[0] == 0

        click(panel, (10, 0, 0))
        assert core.circles(sketch) == [(1, 0)], core.circles(sketch)
        assert abs(core.circle_radius(sketch, 0) - 10.0) < 1e-6
        normal = core.circle_normals(sketch)[0]
        assert abs(abs(normal[1]) - 1.0) < 1e-6, normal
        # The rim point is hidden behind the centre, so the third point is the
        # only one off the line of sight.
        assert len(sketch.Points) == 3, [tuple(p) for p in sketch.Points]
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_centre_first_circle_refuses_a_rim_on_its_centre():
    document = App.newDocument("panel_circle3centre_rim")
    document.UndoMode = 1
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        set_circle_fix_plane(panel)
        click(panel, (0, 0, 0))
        centre_index = panel.circle_plane_centre[0]

        click(panel, (0, 0, 0))
        assert panel.circle_plane_rim is None, panel.circle_plane_rim
        assert core.circles(sketch) == [], core.circles(sketch)
        assert "different spot" in panel.status.text(), panel.status.text()

        # Deleting the half-drawn centre drops the state with the point.
        core.delete_point(sketch, centre_index)
        assert panel._live_circle_plane_centre() is None
        assert panel.circle_plane_centre is None
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_deleting_a_centre_first_circle_takes_its_points_and_leaves_nothing():
    """Deleting the circle takes its three control points with it."""
    document = App.newDocument("panel_circle3centre_delete")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        set_circle_fix_plane(panel)
        click(panel, (0, 0, 0))
        click(panel, (30, 0, 0))
        click(panel, (0, 30, 0))
        assert core.circles(sketch) == [(0, 1)], core.circles(sketch)
        assert len(sketch.Points) == 3, [tuple(p) for p in sketch.Points]

        assert core.delete_circle(sketch, 0)
        assert core.circles(sketch) == []
        # The third point belonged to the circle, so it went with it.
        assert len(sketch.Points) == 0, [tuple(p) for p in sketch.Points]
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_three_point_circle_previews_and_builds_its_circle():
    """The preview shows the circle the third click will make."""
    document = App.newDocument("panel_circle3_preview")
    document.UndoMode = 1
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._set_tool("circle3")
        click(panel, (0, 0, 0))
        assert [index for index, _spot in panel.circle_rims] == [0], panel.circle_rims

        # One point picked: the chord to the cursor, not a circle yet.
        move_to(panel, (40, 0, 0))
        assert panel._preview[0] == 0, panel._preview
        assert panel._preview[3] is None, panel._preview

        click(panel, (40, 0, 0))
        assert [index for index, _spot in panel.circle_rims] == [0, 1], (
            panel.circle_rims
        )
        move_to(panel, (20, 30, 0))
        centre, normal, radius = panel._preview[3]
        expected = math.hypot(20.0, 25.0 / 3.0)
        assert abs(radius - expected) < 1e-6, radius
        assert max(abs(centre[0] - 20.0), abs(centre[1] - 25.0 / 3.0)) < 1e-6, centre
        assert abs(normal[2] - 1.0) < 1e-6, normal

        # The click makes exactly the circle that was shown.
        click(panel, (20, 30, 0))
        assert core.circles(sketch) == [(3, 0)], core.circles(sketch)
        assert abs(core.circle_radius(sketch, 0) - expected) < 1e-6
        assert max(abs(value) for value in sketch.Points[3][:2]) > 0.0
        assert panel.selected_circles == [0], panel.selected_circles
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_three_point_circle_holds_its_other_rim_points_on_it():
    """A radius change and a circle drag take the extra rim points along."""
    document = App.newDocument("panel_circle3_on_circle")
    document.UndoMode = 1
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._set_tool("circle3")
        click(panel, (0, 0, 0))
        click(panel, (40, 0, 0))
        click(panel, (20, 30, 0))
        assert len(core.circles(sketch)) == 1, core.circles(sketch)
        centre_index, rim_index = core.circles(sketch)[0]
        assert (centre_index, rim_index) == (3, 0), core.circles(sketch)

        # The first rim point is the circle's rim; the other two named points
        # are held on the circle.
        rows = core.constraints_of(sketch)
        assert [row["type"] for row in rows] == ["OnCircle", "OnCircle"], rows
        assert [row["refs"] for row in rows] == [[1, 0], [2, 0]], rows
        texts = [
            panel.constraint_list.item(index).text()
            for index in range(panel.constraint_list.count())
        ]
        assert texts[:2] == ["P2 on circle C1", "P3 on circle C1"], texts

        # Leave the drawing tool: the next press is meant to grab the circle.
        panel._set_tool(None)

        # A radius change resizes the circle; both extra points follow.
        original = taskpanel.QtWidgets.QInputDialog.getDouble
        taskpanel.QtWidgets.QInputDialog.getDouble = staticmethod(
            lambda *args, **kwargs: (35.0, True)
        )
        try:
            panel._select(circles=[0])
            panel._apply_constraint("Radius")
        finally:
            taskpanel.QtWidgets.QInputDialog.getDouble = original
        assert abs(core.circle_radius(sketch, 0) - 35.0) < 1e-6, core.circle_radius(
            sketch, 0
        )
        centre = tuple(sketch.Points[centre_index])
        normal = core.circle_normals(sketch)[0]

        def gap(index, centre_position):
            offset = geometry.sub(tuple(sketch.Points[index]), centre_position)
            across = geometry.sub(
                offset, geometry.scale(normal, geometry.dot(offset, normal))
            )
            return geometry.length(across)

        for extra in (1, 2):
            assert abs(gap(extra, centre) - 35.0) < 1e-6, (
                extra,
                tuple(sketch.Points[extra]),
            )

        # Dragging the circle curve moves the centre, the rim and both extra
        # rim points together, so all three picked points stay on the circle.
        before = {
            index: tuple(sketch.Points[index])
            for index in (centre_index, rim_index, 1, 2)
        }
        angle = math.radians(45.0)
        start = (
            centre[0] + 35.0 * math.cos(angle),
            centre[1] + 35.0 * math.sin(angle),
            centre[2],
        )
        drag(panel, start, (start[0] + 10.0, start[1] + 10.0, start[2]))
        assert abs(core.circle_radius(sketch, 0) - 35.0) < 1e-6, core.circle_radius(
            sketch, 0
        )
        new_centre = tuple(sketch.Points[centre_index])
        moved = geometry.sub(new_centre, centre)
        assert abs(geometry.length(moved) - math.hypot(10.0, 10.0)) < 1e-4, moved
        for index in (rim_index, 1, 2):
            shift = geometry.sub(tuple(sketch.Points[index]), before[index])
            assert abs(geometry.length(geometry.sub(shift, moved))) < 1e-4, (
                index,
                shift,
                moved,
            )
            assert abs(gap(index, new_centre) - 35.0) < 1e-6, index
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_coincident_button_holds_a_point_on_a_circle():
    """The merged button keeps the old On circle case working."""
    document = App.newDocument("panel_on_circle_button")
    sketch = core.create(document)
    centre = core.add_point(sketch, (0, 0, 0))
    rim = core.add_point(sketch, (10, 0, 0))
    extra = core.add_point(sketch, (0, 10, 0))
    circle = core.add_circle(sketch, centre, rim, (0, 0, 1))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(points=[extra], circles=[circle])
        panel._apply_constraint("Coincident")
        rows = core.constraints_of(sketch)
        assert [row["type"] for row in rows] == ["OnCircle"], rows
        assert core.circle_points(sketch, circle) == [extra], core.circle_points(
            sketch, circle
        )
        texts = [
            panel.constraint_list.item(index).text()
            for index in range(panel.constraint_list.count())
        ]
        assert texts == ["P3 on circle C1"], texts

        # The same pair twice is one relation, not two.
        panel._select(points=[extra], circles=[circle])
        panel._apply_constraint("Coincident")
        assert "already" in panel.status.text(), panel.status.text()
        assert len(core.constraints_of(sketch)) == 1

        # A point that already defines the circle has nothing to gain.
        panel._select(points=[rim], circles=[circle])
        panel._apply_constraint("Coincident")
        assert "already defines" in panel.status.text(), panel.status.text()

        # A lone point gets the choice of the point forms.
        panel._select(points=[extra])
        panel._apply_constraint("Coincident")
        assert "one point and one segment" in panel.status.text(), panel.status.text()

        # The bound point follows a radius change: this is how a circle drawn
        # before the rows existed is made to hold its other rim points.
        original = taskpanel.QtWidgets.QInputDialog.getDouble
        taskpanel.QtWidgets.QInputDialog.getDouble = staticmethod(
            lambda *args, **kwargs: (25.0, True)
        )
        try:
            panel._select(circles=[circle])
            panel._apply_constraint("Radius")
        finally:
            taskpanel.QtWidgets.QInputDialog.getDouble = original
        assert abs(core.circle_radius(sketch, circle) - 25.0) < 1e-6, (
            core.circle_radius(sketch, circle)
        )
        centre_position = tuple(sketch.Points[centre])
        normal = core.circle_normals(sketch)[circle]
        offset = geometry.sub(tuple(sketch.Points[extra]), centre_position)
        across = geometry.sub(
            offset, geometry.scale(normal, geometry.dot(offset, normal))
        )
        assert abs(geometry.length(across) - 25.0) < 1e-6, geometry.length(across)
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_coincident_button_holds_a_point_on_a_segment():
    """One button puts a point on a segment's endless line."""
    document = App.newDocument("panel_coincident_segment")
    sketch = core.create(document)
    start = core.add_point(sketch, (0, 0, 0))
    end = core.add_point(sketch, (10, 0, 0))
    extra = core.add_point(sketch, (5, 5, 3))
    segment = core.add_segment(sketch, start, end)
    # Pin the segment, so the test can see the point move onto its line.
    core.add_constraint(
        sketch,
        {"type": "Lock", "refs": [start, end], "value": [0, 0, 0, 10, 0, 0]},
    )
    centre = core.add_point(sketch, (0, 20, 0))
    rim = core.add_point(sketch, (10, 20, 0))
    circle = core.add_circle(sketch, centre, rim, (0, 0, 1))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(points=[extra], segments=[segment])
        panel._apply_constraint("Coincident")
        rows = core.constraints_of(sketch)
        assert [row["type"] for row in rows] == ["Lock", "OnSegment"], rows
        texts = [
            panel.constraint_list.item(index).text()
            for index in range(panel.constraint_list.count())
        ]
        assert "P3 on line S1" in texts, texts
        pulled = tuple(sketch.Points[extra])
        assert abs(pulled[1]) < 1e-6 and abs(pulled[2]) < 1e-6, pulled

        # The same pair twice is one relation, not two.
        panel._select(points=[extra], segments=[segment])
        panel._apply_constraint("Coincident")
        assert "already" in panel.status.text(), panel.status.text()
        assert len(core.constraints_of(sketch)) == 2

        # A point that already defines the segment has nothing to gain.
        panel._select(points=[start], segments=[segment])
        panel._apply_constraint("Coincident")
        assert "already defines" in panel.status.text(), panel.status.text()

        # A point with two different elements leaves the choice open.
        panel._select(points=[extra], segments=[segment], circles=[circle])
        panel._apply_constraint("Coincident")
        assert "clear the other elements" in panel.status.text(), panel.status.text()

        # Two points plus an element is not silently read as the two points.
        panel._select(points=[start, extra], segments=[segment])
        panel._apply_constraint("Coincident")
        assert "joins them" in panel.status.text(), panel.status.text()
        assert len(core.constraints_of(sketch)) == 2
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_coincident_button_holds_a_point_on_an_arc():
    """The point goes on the arc's circle, not just the drawn span."""
    document = App.newDocument("panel_coincident_arc")
    sketch = core.create(document)
    start = core.add_point(sketch, (10, 0, 0))
    middle = core.add_point(sketch, (0, 10, 0))
    end = core.add_point(sketch, (-10, 0, 0))
    extra = core.add_point(sketch, (20, 0, 5))
    arc = core.add_arc(sketch, start, middle, end)
    # Pin the arc, so the test can see the point move onto its circle.
    core.add_constraint(
        sketch,
        {
            "type": "Lock",
            "refs": [start, middle, end],
            "value": [10, 0, 0, 0, 10, 0, -10, 0, 0],
        },
    )
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(points=[extra], arcs=[arc])
        panel._apply_constraint("Coincident")
        rows = core.constraints_of(sketch)
        assert [row["type"] for row in rows] == ["Lock", "OnArc"], rows
        texts = [
            panel.constraint_list.item(index).text()
            for index in range(panel.constraint_list.count())
        ]
        assert "P4 on arc A1" in texts, texts
        pulled = tuple(sketch.Points[extra])
        assert abs(pulled[2]) < 1e-6, pulled
        assert abs(math.hypot(pulled[0], pulled[1]) - 10.0) < 1e-5, pulled

        # The same pair twice is one relation, not two.
        panel._select(points=[extra], arcs=[arc])
        panel._apply_constraint("Coincident")
        assert "already" in panel.status.text(), panel.status.text()
        assert len(core.constraints_of(sketch)) == 2

        # A point that already defines the arc has nothing to gain.
        panel._select(points=[start], arcs=[arc])
        panel._apply_constraint("Coincident")
        assert "already defines" in panel.status.text(), panel.status.text()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_point_forms_share_one_coincident_button():
    """The panel has one button for the point forms, not a separate one."""
    kinds = [kind for kind, _label, _tip in taskpanel.POINT_CONSTRAINTS]
    assert "Coincident" in kinds, kinds
    assert "OnCircle" not in kinds, kinds
    assert taskpanel._CONSTRAINT_LABELS["OnCircle"] == "On circle"
    assert taskpanel._CONSTRAINT_LABELS["OnSegment"] == "On line"
    assert taskpanel._CONSTRAINT_LABELS["OnArc"] == "On arc"


def test_dragging_a_three_point_circles_rim_takes_the_extra_points_along():
    document = App.newDocument("panel_circle_plane_rim_drag")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._set_tool("circle3")
        click(panel, (0, 0, 0))
        click(panel, (40, 0, 0))
        click(panel, (20, 30, 0))
        panel._set_tool(None)
        centre_index, rim_index = core.circles(sketch)[0]
        old_radius = core.circle_radius(sketch, 0)

        # The rim point sets the radius: moving it resizes the circle, and the
        # two held rim points follow to the new edge.
        drag(panel, (40, 0, 0), (40, 10, 0))
        new_radius = core.circle_radius(sketch, 0)
        assert abs(new_radius - old_radius) > 1e-6, (old_radius, new_radius)
        centre = tuple(sketch.Points[centre_index])
        normal = core.circle_normals(sketch)[0]
        for index in core.circle_points(sketch, 0):
            offset = geometry.sub(tuple(sketch.Points[index]), centre)
            across = geometry.sub(
                offset, geometry.scale(normal, geometry.dot(offset, normal))
            )
            assert abs(geometry.length(across) - new_radius) < 1e-6, (
                index,
                geometry.length(across),
                new_radius,
            )
        assert [row["type"] for row in core.constraints_of(sketch)] == [
            "OnCircle",
            "OnCircle",
        ]
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_three_point_circle_starts_from_a_front_view():
    """With the sketch plane edge-on, the camera-facing plane places the points."""
    document = App.newDocument("panel_circle3_front")
    sketch = core.create(document)
    front = FakeFrontView()
    original_view = _GUI.ActiveDocument.ActiveView
    _GUI.ActiveDocument.ActiveView = front
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._set_tool("circle3")
        click(panel, (0, 0, 0))
        click(panel, (40, 0, 0))
        click(panel, (20, 0, 30))
        assert len(core.circles(sketch)) == 1, core.circles(sketch)
        # The sketch plane is y = 0 seen edge-on; all the points land in it.
        for point in sketch.Points:
            assert abs(point[1]) < 1e-6, tuple(point)
        centre = tuple(sketch.Points[3])
        assert abs(centre[0] - 20.0) < 1e-6, centre
        assert abs(centre[2] - 25.0 / 3.0) < 1e-6, centre
        expected = math.hypot(20.0, 25.0 / 3.0)
        assert abs(core.circle_radius(sketch, 0) - expected) < 1e-6
        normal = core.circle_normals(sketch)[0]
        assert abs(normal[1] + 1.0) < 1e-6, normal  # facing the front view
    finally:
        _GUI.ActiveDocument.ActiveView = original_view
        panel.reject()
        App.closeDocument(document.Name)


def test_the_three_point_circle_refuses_points_in_a_line():
    """Three points on one line have no circle, and no third point is added."""
    document = App.newDocument("panel_circle3_line")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._set_tool("circle3")
        click(panel, (0, 0, 0))
        click(panel, (40, 0, 0))
        click(panel, (20, 0, 0))
        assert core.circles(sketch) == [], core.circles(sketch)
        assert "too close to the line" in panel.status.text(), panel.status.text()
        assert len(sketch.Points) == 2, [tuple(p) for p in sketch.Points]
        assert [index for index, _spot in panel.circle_rims] == [0, 1], (
            panel.circle_rims
        )
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_half_drawn_three_point_circle_is_dropped_with_its_points():
    """A delete that moves the indices drops the rims rather than reuse them."""
    document = App.newDocument("panel_circle3_half")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._set_tool("circle3")
        click(panel, (0, 0, 0))
        click(panel, (30, 0, 0))
        core.delete_point(sketch, 0)
        assert panel._live_circle_rims() == [], panel.circle_rims
        assert panel.circle_rims == [], panel.circle_rims

        # Escape forgets a half-drawn circle too.
        click(panel, (-20, 20, 0))
        assert len(panel.circle_rims) == 1, panel.circle_rims
        panel._on_key({"Key": "ESCAPE", "State": "DOWN"})
        assert panel.tool is None, panel.tool
        assert panel.circle_rims == [], panel.circle_rims
        assert core.circles(sketch) == [], core.circles(sketch)
        assert len(sketch.Points) == 0, [tuple(p) for p in sketch.Points]
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_circle_preview_with_no_start_point_draws_only_the_curve():
    """A three-point circle has no centre point yet, so no radius line."""
    from freecad.Sketch3D import viewprovider

    document = App.newDocument("panel_circle3_preview_scene")
    sketch = core.create(document)
    view_object = FakeViewObject(sketch)
    proxy = viewprovider.ViewProviderSketch(view_object)
    proxy.attach(view_object)
    try:
        proxy.set_preview(
            None, None, None, circle=((0.0, 0.0, 0.0), (0.0, 0.0, 1.0), 10.0)
        )
        assert proxy.preview_circle is not None, proxy.preview_circle
        assert proxy.preview_circle[0] is None, proxy.preview_circle
        coordinates = scene_coordinates(proxy.nodes.geometry_root)
        on_circle = [
            point
            for point in coordinates
            if abs(math.hypot(point[0], point[1]) - 10.0) < 1e-4
        ]
        assert len(on_circle) > 60, len(on_circle)
        assert proxy.set_preview(None) is None
        assert proxy.preview_circle is None, proxy.preview_circle
    finally:
        proxy.detach()
        App.closeDocument(document.Name)


def test_the_origin_axes_are_picked_and_highlighted():
    document = App.newDocument("panel_axis_pick")
    sketch = core.create(document)
    core.add_point(sketch, (40, 0, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        # The X axis line runs across the top view; a click on it picks it.
        click(panel, (80, 0, 0))
        assert panel.selected_axis == 0, panel.selected_axis
        assert "X axis" in panel.selection_label.text(), panel.selection_label.text()

        # The Y axis next; a plain click replaces the selection.
        click(panel, (0, 80, 0))
        assert panel.selected_axis == 1, panel.selected_axis
        assert panel.selected_points == [], panel.selected_points

        # A point is still picked before an axis that runs under it.
        click(panel, (40, 0, 0))
        assert panel.selected_points == [0], panel.selected_points
        assert panel.selected_axis is None, panel.selected_axis

        # Ctrl+click adds the X axis, and Ctrl+click again takes it out.
        click(panel, (80, 0, 0), ctrl=True)
        assert panel.selected_axis == 0, panel.selected_axis
        assert panel.selected_points == [0], panel.selected_points
        click(panel, (80, 0, 0), ctrl=True)
        assert panel.selected_axis is None, panel.selected_axis
        assert panel.selected_points == [0], panel.selected_points

        # Empty space clears it all.
        click(panel, (50, 50, 0))
        assert panel.selected_axis is None, panel.selected_axis
        assert panel.selected_points == [], panel.selected_points
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_point_can_be_tied_to_an_origin_axis():
    document = App.newDocument("panel_axis_point")
    sketch = core.create(document)
    point = core.add_point(sketch, (30, 20, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        click(panel, (30, 20, 0))
        click(panel, (80, 0, 0), ctrl=True)
        assert panel.selected_points == [point], panel.selected_points
        assert panel.selected_axis == 0, panel.selected_axis

        panel._apply_constraint("Coincident")
        assert [row["type"] for row in core.constraints_of(sketch)] == ["OnAxis"]
        position = tuple(sketch.Points[point])
        assert abs(position[1]) < 1e-6, position
        assert abs(position[0] - 30.0) < 1e-6, position

        # Pressing it again says the point is there and adds nothing.
        panel._apply_constraint("Coincident")
        assert len(core.constraints_of(sketch)) == 1
        assert "already on the X axis" in panel.status.text(), panel.status.text()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_point_can_be_dimensioned_from_an_origin_axis():
    document = App.newDocument("panel_axis_distance")
    sketch = core.create(document)
    point = core.add_point(sketch, (30, 20, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    answers = [(25.0, True), (10.0, True)]
    original = QtWidgets.QInputDialog.getDouble
    QtWidgets.QInputDialog.getDouble = staticmethod(
        lambda *args, **kwargs: answers.pop(0)
    )
    try:
        click(panel, (30, 20, 0))
        click(panel, (80, 0, 0), ctrl=True)
        panel._apply_constraint("Distance")
        rows = core.constraints_of(sketch)
        assert [row["type"] for row in rows] == ["AxisDistance"], rows
        assert abs(core.point_axis_distance(sketch, point, 0) - 25.0) < 1e-6

        # Pressing it again changes the one measurement, not adds a second.
        panel._apply_constraint("Distance")
        assert len(core.constraints_of(sketch)) == 1
        assert abs(core.point_axis_distance(sketch, point, 0) - 10.0) < 1e-6
    finally:
        QtWidgets.QInputDialog.getDouble = original
        panel.reject()
        App.closeDocument(document.Name)


def test_a_segment_can_be_held_against_an_origin_axis():
    document = App.newDocument("panel_axis_segment")
    sketch = core.create(document)
    start = core.add_point(sketch, (0, 0, 0))
    end = core.add_point(sketch, (40, 20, 0))
    core.add_segment(sketch, start, end)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        click(panel, (20, 10, 0))  # the segment
        click(panel, (80, 0, 0), ctrl=True)  # the X axis
        assert panel.selected_segments == [0], panel.selected_segments
        assert panel.selected_axis == 0, panel.selected_axis

        panel._apply_constraint("Parallel")
        rows = core.constraints_of(sketch)
        assert [row["type"] for row in rows] == ["ParallelAxis"], rows
        first, second = tuple(sketch.Points[start]), tuple(sketch.Points[end])
        assert abs(second[1] - first[1]) < 1e-6, (first, second)
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_segment_can_be_angled_from_an_origin_axis():
    document = App.newDocument("panel_axis_angle")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (40, 20, 0))
    core.add_segment(sketch, 0, 1)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original = QtWidgets.QInputDialog.getDouble
    QtWidgets.QInputDialog.getDouble = staticmethod(
        lambda *args, **kwargs: (45.0, True)
    )
    try:
        click(panel, (20, 10, 0))
        click(panel, (80, 0, 0), ctrl=True)
        panel._apply_constraint("Angle")
        rows = core.constraints_of(sketch)
        assert [row["type"] for row in rows] == ["AngleAxis"], rows
        angle = core.segment_axis_angle(sketch, 0, 0)
        assert abs(angle - 45.0) < 1e-4, angle
    finally:
        QtWidgets.QInputDialog.getDouble = original
        panel.reject()
        App.closeDocument(document.Name)


def test_a_circle_normal_can_be_angled_from_two_origin_axes():
    document = App.newDocument("panel_circle_normal_angle")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (40, 0, 0))
    core.add_point(sketch, (0, 40, 0))
    circle = core.add_circle(sketch, 0, 1, (0, 0, 1))
    core.add_on_circle(sketch, 2, circle)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    answers = [(60.0, True), (60.0, True)]
    original = QtWidgets.QInputDialog.getDouble
    QtWidgets.QInputDialog.getDouble = staticmethod(
        lambda *args, **kwargs: answers.pop(0)
    )
    try:
        # A spot on the curve, far from every point.
        click(panel, (-28.28, -28.28, 0))
        assert panel.selected_circles == [0], panel.selected_circles
        click(panel, (80, 0, 0), ctrl=True)
        assert panel.selected_axis == 0, panel.selected_axis
        panel._apply_constraint("Angle")

        rows = core.constraints_of(sketch)
        normal_rows = [row for row in rows if row["type"] == "NormalAngleAxis"]
        assert len(normal_rows) == 1, rows
        assert normal_rows[0]["kinds"] == ["Circle"], normal_rows[0]
        assert normal_rows[0]["axis"] == 0, normal_rows[0]
        normal = core.element_normal(sketch, "Circle", circle)
        assert abs(
            math.degrees(geometry.angle_between(normal, (1.0, 0.0, 0.0))) - 60.0
        ) < 1e-6, normal
        rim_offset = geometry.sub(tuple(sketch.Points[1]), tuple(sketch.Points[0]))
        assert abs(geometry.dot(rim_offset, normal)) < 1e-6, (normal, rim_offset)
        assert abs(core.circle_radius(sketch, circle) - 40.0) < 1e-6
        assert max(
            abs(a - b) for a, b in zip(tuple(sketch.Points[0]), (0, 0, 0))
        ) < 1e-6

        # A second angle, on another axis, fixes the whole plane direction.
        click(panel, (0, 80, 0), ctrl=True)
        assert panel.selected_axis == 1, panel.selected_axis
        panel._apply_constraint("Angle")
        rows = core.constraints_of(sketch)
        assert [row["type"] for row in rows].count("NormalAngleAxis") == 2, rows
        texts = [
            panel.constraint_list.item(index).text()
            for index in range(panel.constraint_list.count())
        ]
        assert "Angle C1 normal to the X axis = 60°" in texts, texts
        assert "Angle C1 normal to the Y axis = 60°" in texts, texts
        normal = core.element_normal(sketch, "Circle", circle)
        assert abs(
            math.degrees(geometry.angle_between(normal, (1.0, 0.0, 0.0))) - 60.0
        ) < 1e-6, normal
        assert abs(
            math.degrees(geometry.angle_between(normal, (0.0, 1.0, 0.0))) - 60.0
        ) < 1e-6, normal
        rim_offset = geometry.sub(tuple(sketch.Points[1]), tuple(sketch.Points[0]))
        assert abs(geometry.dot(rim_offset, normal)) < 1e-6, (normal, rim_offset)
        assert abs(core.circle_radius(sketch, circle) - 40.0) < 1e-6
        assert max(
            abs(a - b) for a, b in zip(tuple(sketch.Points[0]), (0, 0, 0))
        ) < 1e-6

        # The row edits like any other angle: 30° and 60° leave the plane
        # pointing along (0.866, 0.5, 0).
        row = [
            number
            for number, constraint in enumerate(rows)
            if constraint["type"] == "NormalAngleAxis"
        ][0]
        QtWidgets.QInputDialog.getDouble = staticmethod(
            lambda *args, **kwargs: (30.0, True)
        )
        panel.constraint_list.setCurrentRow(row)
        panel._edit_constraint()
        assert abs(
            float(core.constraints_of(sketch)[row]["value"]) - 30.0
        ) < 1e-9
        normal = core.element_normal(sketch, "Circle", circle)
        assert abs(
            math.degrees(geometry.angle_between(normal, (1.0, 0.0, 0.0))) - 30.0
        ) < 1e-6, normal
        assert abs(
            math.degrees(geometry.angle_between(normal, (0.0, 1.0, 0.0))) - 60.0
        ) < 1e-6, normal
        assert abs(core.circle_radius(sketch, circle) - 40.0) < 1e-6
        assert max(
            abs(a - b) for a, b in zip(tuple(sketch.Points[0]), (0, 0, 0))
        ) < 1e-6
    finally:
        QtWidgets.QInputDialog.getDouble = original
        panel.reject()
        App.closeDocument(document.Name)


def test_normal_angles_with_no_common_plane_are_refused():
    document = App.newDocument("panel_circle_normal_impossible")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (40, 0, 0))
    core.add_point(sketch, (0, 40, 0))
    circle = core.add_circle(sketch, 0, 1, (0, 0, 1))
    core.add_on_circle(sketch, 2, circle)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    answers = [(60.0, True), (60.0, True), (60.0, True)]
    original = QtWidgets.QInputDialog.getDouble
    QtWidgets.QInputDialog.getDouble = staticmethod(
        lambda *args, **kwargs: answers.pop(0)
    )
    try:
        panel._select(circles=[0])
        for axis in (0, 1, 2):
            panel.selected_axis = axis
            panel._update_ui()
            panel._apply_constraint("Angle")
        rows = core.constraints_of(sketch)
        normal_rows = [row for row in rows if row["type"] == "NormalAngleAxis"]
        # The first two meet; the third cone misses them, so its row is refused.
        assert len(normal_rows) == 2, normal_rows
        assert [row["axis"] for row in normal_rows] == [0, 1], normal_rows
        assert "cannot all hold" in panel.status.text(), panel.status.text()
        normal = core.element_normal(sketch, "Circle", circle)
        for axis in ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0)):
            assert abs(
                math.degrees(geometry.angle_between(normal, axis)) - 60.0
            ) < 1e-6, normal
        assert abs(core.circle_radius(sketch, circle) - 40.0) < 1e-6
        assert max(
            abs(a - b) for a, b in zip(tuple(sketch.Points[0]), (0, 0, 0))
        ) < 1e-6
    finally:
        QtWidgets.QInputDialog.getDouble = original
        panel.reject()
        App.closeDocument(document.Name)


def test_an_arc_normal_can_be_angled_from_an_origin_axis():
    document = App.newDocument("panel_arc_normal_angle")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (40, 40, 0))
    core.add_point(sketch, (80, 0, 0))
    arc = core.add_arc(sketch, 0, 1, 2)
    before = geometry.circle_through(
        *[tuple(sketch.Points[index]) for index in (0, 1, 2)]
    )
    assert before is not None
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original = QtWidgets.QInputDialog.getDouble
    QtWidgets.QInputDialog.getDouble = staticmethod(
        lambda *args, **kwargs: (60.0, True)
    )
    try:
        click(panel, (68.28, 28.28, 0))  # the arc, away from its three points
        assert panel.selected_arcs == [0], panel.selected_arcs
        click(panel, (0, 80, 0), ctrl=True)  # the Y axis
        assert panel.selected_axis == 1, panel.selected_axis
        panel._apply_constraint("Angle")
        rows = core.constraints_of(sketch)
        assert [row["type"] for row in rows] == ["NormalAngleAxis"], rows
        assert rows[0]["kinds"] == ["Arc"], rows[0]
        assert rows[0]["axis"] == 1, rows[0]
        normal = core.element_normal(sketch, "Arc", arc)
        assert normal is not None
        assert abs(
            math.degrees(geometry.angle_between(normal, (0.0, 1.0, 0.0))) - 60.0
        ) < 1e-5, normal
        assert (
            panel.constraint_list.item(0).text()
            == "Angle A1 normal to the Y axis = 60°"
        ), panel.constraint_list.item(0).text()
        after = geometry.circle_through(
            *[tuple(sketch.Points[index]) for index in (0, 1, 2)]
        )
        assert after is not None
        assert (
            geometry.length(geometry.sub(after[0], before[0])) < 1e-6
        ), (after, before)
        assert abs(after[1] - before[1]) < 1e-6, (after, before)
    finally:
        QtWidgets.QInputDialog.getDouble = original
        panel.reject()
        App.closeDocument(document.Name)


def test_a_circle_normal_can_be_held_along_and_square_to_an_axis():
    document = App.newDocument("panel_circle_normal_parallel")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_circle(sketch, 0, 1, (0, 0, 1))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(circles=[0])
        panel.selected_axis = 0  # the X axis
        panel._update_ui()
        panel._apply_constraint("Parallel")
        rows = core.constraints_of(sketch)
        assert [row["type"] for row in rows] == ["NormalAngleAxis"], rows
        assert abs(float(rows[0]["value"]) - 0.0) < 1e-9, rows[0]
        normal = core.element_normal(sketch, "Circle", 0)
        assert abs(
            math.degrees(geometry.angle_between(normal, (1.0, 0.0, 0.0)))
        ) < 1e-6, normal

        core.remove_constraint(sketch, 0)
        panel._update_ui()
        panel._apply_constraint("Perpendicular")
        rows = core.constraints_of(sketch)
        assert [row["type"] for row in rows] == ["NormalAngleAxis"], rows
        assert abs(float(rows[0]["value"]) - 90.0) < 1e-9, rows[0]
        normal = core.element_normal(sketch, "Circle", 0)
        assert abs(
            math.degrees(geometry.angle_between(normal, (1.0, 0.0, 0.0)))
            - 90.0
        ) < 1e-6, normal
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_two_circles_can_be_angled_by_their_plane_normals():
    document = App.newDocument("panel_normal_element_circles")
    sketch = core.create(document)
    for position in ((0, 0, 0), (10, 0, 0), (30, 0, 0), (40, 0, 0)):
        core.add_point(sketch, position)
    core.add_circle(sketch, 0, 1, (0, 0, 1))
    core.add_circle(sketch, 2, 3, (0, 0, 1))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original = QtWidgets.QInputDialog.getDouble
    QtWidgets.QInputDialog.getDouble = staticmethod(
        lambda *args, **kwargs: (60.0, True)
    )
    try:
        panel._select(circles=[0, 1])
        panel._apply_constraint("Angle")
        rows = core.constraints_of(sketch)
        assert [row["type"] for row in rows] == ["NormalAngleElement"], rows
        assert rows[0]["refs"] == [0, 1], rows[0]
        assert rows[0]["kinds"] == ["Circle", "Circle"], rows[0]
        assert abs(float(rows[0]["value"]) - 60.0) < 1e-9, rows[0]
        assert (
            panel.constraint_list.item(0).text()
            == "Angle C1 normal to C2 = 60°"
        ), panel.constraint_list.item(0).text()
        first = core.element_normal(sketch, "Circle", 0)
        second = core.element_normal(sketch, "Circle", 1)
        assert abs(
            math.degrees(geometry.angle_between(first, second)) - 60.0
        ) < 1e-6, (first, second)
        assert abs(abs(second[2]) - 1.0) < 1e-6, second
        assert abs(core.circle_radius(sketch, 0) - 10.0) < 1e-6
        assert abs(core.circle_radius(sketch, 1) - 10.0) < 1e-6

        QtWidgets.QInputDialog.getDouble = staticmethod(
            lambda *args, **kwargs: (30.0, True)
        )
        panel.constraint_list.setCurrentRow(0)
        panel._edit_constraint()
        rows = core.constraints_of(sketch)
        assert abs(float(rows[0]["value"]) - 30.0) < 1e-9, rows[0]
        first = core.element_normal(sketch, "Circle", 0)
        second = core.element_normal(sketch, "Circle", 1)
        assert abs(
            math.degrees(geometry.angle_between(first, second)) - 30.0
        ) < 1e-6, (first, second)
        assert abs(core.circle_radius(sketch, 0) - 10.0) < 1e-6
        assert max(
            abs(a - b) for a, b in zip(tuple(sketch.Points[2]), (30, 0, 0))
        ) < 1e-6
    finally:
        QtWidgets.QInputDialog.getDouble = original
        panel.reject()
        App.closeDocument(document.Name)


def test_a_circle_and_an_arc_turn_the_one_picked_first():
    document = App.newDocument("panel_normal_element_mixed")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (40, 0, 0))
    core.add_circle(sketch, 0, 1, (0, 0, 1))
    core.add_point(sketch, (100, 0, 0))
    core.add_point(sketch, (140, 40, 0))
    core.add_point(sketch, (180, 0, 0))
    core.add_arc(sketch, 2, 3, 4)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original = QtWidgets.QInputDialog.getDouble
    prompts = []

    def answer(parent, title, prompt, *args, **kwargs):
        prompts.append(prompt)
        return 60.0, True

    QtWidgets.QInputDialog.getDouble = staticmethod(answer)
    try:
        # The real click path: the circle first, then the arc with Ctrl held.
        click(panel, (-28.28, -28.28, 0))
        assert panel.selected_circles == [0], panel.selected_circles
        assert panel.selection_order == [("Circle", 0)], panel.selection_order
        click(panel, (111.72, 28.28, 0), ctrl=True)
        assert panel.selected_arcs == [0], panel.selected_arcs
        assert panel.selection_order == [
            ("Circle", 0),
            ("Arc", 0),
        ], panel.selection_order
        assert panel._normal_pair_selection() == [
            ("Circle", 0),
            ("Arc", 0),
        ], panel._normal_pair_selection()

        panel._apply_constraint("Angle")
        assert prompts, "the angle dialog did not open"
        assert "C1 turns" in prompts[0], prompts[0]
        assert "A1 is the reference" in prompts[0], prompts[0]
        rows = core.constraints_of(sketch)
        assert [row["type"] for row in rows] == ["NormalAngleElement"], rows
        assert rows[0]["refs"] == [0, 0], rows[0]
        assert rows[0]["kinds"] == ["Circle", "Arc"], rows[0]
        assert (
            panel.constraint_list.item(0).text()
            == "Angle C1 normal to A1 = 60°"
        ), panel.constraint_list.item(0).text()
        arc_normal = core.element_normal(sketch, "Arc", 0)
        circle_normal = core.element_normal(sketch, "Circle", 0)
        assert abs(
            math.degrees(geometry.angle_between(arc_normal, circle_normal)) - 60.0
        ) < 1e-5, (arc_normal, circle_normal)
        # The arc is the reference and stays in its plane; the circle turns.
        assert abs(abs(arc_normal[2]) - 1.0) < 1e-6, arc_normal
        assert abs(abs(circle_normal[2]) - 1.0) > 0.1, circle_normal
        assert abs(core.circle_radius(sketch, 0) - 40.0) < 1e-6
        assert abs(core.element_radius(sketch, "Arc", 0) - 40.0) < 1e-5
    finally:
        QtWidgets.QInputDialog.getDouble = original
        panel.reject()
        App.closeDocument(document.Name)


def test_two_circles_can_be_held_parallel_and_square():
    document = App.newDocument("panel_normal_element_parallel")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_circle(sketch, 0, 1, (0, 0, 1))
    core.add_point(sketch, (30, 0, 0))
    core.add_point(sketch, (40, 0, 0))
    core.add_circle(sketch, 2, 3, (0, 0, 1))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(circles=[0, 1])
        panel._apply_constraint("Parallel")
        rows = core.constraints_of(sketch)
        assert [row["type"] for row in rows] == ["NormalAngleElement"], rows
        assert abs(float(rows[0]["value"])) < 1e-9, rows[0]
        first = core.element_normal(sketch, "Circle", 0)
        second = core.element_normal(sketch, "Circle", 1)
        assert abs(abs(geometry.dot(first, second)) - 1.0) < 1e-6, (first, second)

        core.remove_constraint(sketch, 0)
        panel._update_ui()
        panel._apply_constraint("Perpendicular")
        rows = core.constraints_of(sketch)
        assert [row["type"] for row in rows] == ["NormalAngleElement"], rows
        assert abs(float(rows[0]["value"]) - 90.0) < 1e-9, rows[0]
        first = core.element_normal(sketch, "Circle", 0)
        second = core.element_normal(sketch, "Circle", 1)
        assert abs(geometry.dot(first, second)) < 1e-6, (first, second)
        assert abs(core.circle_radius(sketch, 0) - 10.0) < 1e-6
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_an_arc_and_a_segment_are_perpendicular_at_their_joint():
    """The shared end chooses where a segment is square to an arc."""
    document = App.newDocument("panel_joint_perpendicular_segment")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (1, 1, 0))
    core.add_point(sketch, (2, 0, 0))
    core.add_point(sketch, (1, 1, 0))
    core.add_arc(sketch, 0, 1, 2)
    core.add_segment(sketch, 0, 3)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(arcs=[0], segments=[0])
        panel._apply_constraint("Perpendicular")
        rows = core.constraints_of(sketch)
        assert [row["type"] for row in rows] == ["PerpendicularJoint"], rows
        assert rows[0]["refs"] == [0, 0], rows[0]
        assert rows[0]["kinds"] == ["Arc", "Segment"], rows[0]
        assert (
            panel.constraint_list.item(0).text()
            == "Perpendicular A1, S1 at their joint"
        ), panel.constraint_list.item(0).text()
        points = [tuple(point) for point in sketch.Points]
        drawn = geometry.circle_through(points[0], points[1], points[2])
        assert drawn is not None, points
        radius = geometry.unit(geometry.sub(points[0], drawn[0]))
        line = geometry.unit(geometry.sub(points[3], points[0]))
        assert abs(geometry.dot(line, radius)) > 0.999, (line, radius)
        # The row names an element, so deleting that element removes it.
        assert core.delete_segment(sketch, 0)
        assert core.constraints_of(sketch) == [], core.constraints_of(sketch)
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_two_arcs_that_meet_are_perpendicular_at_their_joint():
    """Two arcs sharing an end use their tangents there, not their planes."""
    document = App.newDocument("panel_joint_perpendicular_arcs")
    sketch = core.create(document)
    for position in ((0, 0, 0), (1, 1, 0), (2, 0, 0), (3, 1, 0), (4, 0, 0)):
        core.add_point(sketch, position)
    core.add_arc(sketch, 0, 1, 2)
    core.add_arc(sketch, 0, 3, 4)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(arcs=[0, 1])
        panel._apply_constraint("Perpendicular")
        rows = core.constraints_of(sketch)
        assert [row["type"] for row in rows] == ["PerpendicularJoint"], rows
        assert rows[0]["refs"] == [0, 1], rows[0]
        assert rows[0]["kinds"] == ["Arc", "Arc"], rows[0]
        assert (
            panel.constraint_list.item(0).text()
            == "Perpendicular A1, A2 at their joint"
        ), panel.constraint_list.item(0).text()
        points = [tuple(point) for point in sketch.Points]
        first = geometry.circle_through(points[0], points[1], points[2])
        second = geometry.circle_through(points[0], points[3], points[4])
        assert first is not None and second is not None, points
        first_normal = geometry.arc_normal(points[0], points[1], points[2])
        second_normal = geometry.arc_normal(points[0], points[3], points[4])
        first_radius = geometry.unit(geometry.sub(points[0], first[0]))
        second_radius = geometry.unit(geometry.sub(points[0], second[0]))
        first_tangent = geometry.unit(geometry.cross(first_normal, first_radius))
        second_tangent = geometry.unit(geometry.cross(second_normal, second_radius))
        assert abs(geometry.dot(first_tangent, second_tangent)) < 1e-5, (
            first_tangent,
            second_tangent,
        )

        # Pressing again does not add a second row for the same joint.
        panel._select(arcs=[0, 1])
        panel._apply_constraint("Perpendicular")
        rows = [
            row
            for row in core.constraints_of(sketch)
            if row.get("type") == "PerpendicularJoint"
        ]
        assert len(rows) == 1, rows
        assert "already" in panel.status.text(), panel.status.text()

        # A Perpendicular added before the joint rule was a plane-normal row.
        # Pressing again replaces it instead of leaving the old turn in place.
        core.remove_constraint(sketch, 0)
        core.add_constraint(
            sketch,
            {
                "type": "NormalAngleElement",
                "refs": [0, 1],
                "kinds": ["Arc", "Arc"],
                "value": 90.0,
                "label": "Perpendicular",
            },
        )
        panel._update_ui()
        panel._select(arcs=[0, 1])
        panel._apply_constraint("Perpendicular")
        rows = core.constraints_of(sketch)
        assert [row["type"] for row in rows] == ["PerpendicularJoint"], rows
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_joint_constraints_accept_a_coincident_pair():
    document = App.newDocument("panel_joint_coincident")
    sketch = core.create(document)
    for position in ((4, 1, 0), (5, 0, 0), (5, 0, 0), (6, 1, 0), (7, 0, 0)):
        core.add_point(sketch, position)
    core.add_segment(sketch, 0, 1)
    core.add_arc(sketch, 2, 3, 4)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        # With two separate ends and no Coincident, there is no joint yet.
        panel._select(segments=[0], arcs=[0])
        panel._apply_constraint("Tangent")
        assert core.constraints_of(sketch) == [], core.constraints_of(sketch)
        assert "needs a joint" in panel.status.text(), panel.status.text()

        core.add_constraint(sketch, {"type": "Coincident", "refs": [1, 2]})
        panel._update_ui()
        # Either joint point in the selection is part of the joint, so a
        # selection that holds both is still a Tangent on the pair.
        panel._select(points=[1, 2], segments=[0], arcs=[0])
        panel._apply_constraint("Tangent")
        rows = core.constraints_of(sketch)
        assert [row["type"] for row in rows] == ["Coincident", "Tangent"], rows
        assert core.tangent_corners(sketch, rows[1]) == (1, 2), rows[1]
        points = [tuple(point) for point in sketch.Points]
        assert abs(geometry.length(geometry.sub(points[1], points[2]))) < 1e-6, points
        drawn = geometry.circle_through(points[2], points[3], points[4])
        assert drawn is not None, points
        radius = geometry.unit(geometry.sub(points[2], drawn[0]))
        line = geometry.unit(geometry.sub(points[1], points[0]))
        assert abs(geometry.dot(line, radius)) < 1e-6, (line, radius)
        assert abs(
            geometry.length(geometry.sub(points[1], points[0])) - math.sqrt(2.0)
        ) < 1e-6

        # The square joint reads the same two points.
        core.remove_constraint(sketch, 1)
        panel._update_ui()
        panel._select(segments=[0], arcs=[0])
        panel._apply_constraint("Perpendicular")
        rows = core.constraints_of(sketch)
        assert [row["type"] for row in rows] == [
            "Coincident",
            "PerpendicularJoint",
        ], rows
        assert set(core.tangent_corners(sketch, rows[1])) == {1, 2}, rows[1]
        points = [tuple(point) for point in sketch.Points]
        assert abs(geometry.length(geometry.sub(points[1], points[2]))) < 1e-6, points
        drawn = geometry.circle_through(points[2], points[3], points[4])
        assert drawn is not None, points
        radius = geometry.unit(geometry.sub(points[2], drawn[0]))
        line = geometry.unit(geometry.sub(points[1], points[0]))
        assert abs(geometry.dot(line, radius)) > 1.0 - 1e-6, (line, radius)
        assert abs(
            geometry.length(geometry.sub(points[1], points[0])) - math.sqrt(2.0)
        ) < 1e-6
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_tangent_loses_its_joint_with_its_coincident():
    document = App.newDocument("panel_tangent_lost_joint")
    sketch = core.create(document)
    for position in ((4, 1, 0), (5, 0, 0), (5, 0, 0), (6, 1, 0), (7, 0, 0)):
        core.add_point(sketch, position)
    core.add_segment(sketch, 0, 1)
    core.add_arc(sketch, 2, 3, 4)
    core.add_constraint(sketch, {"type": "Coincident", "refs": [1, 2]})
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(segments=[0], arcs=[0])
        panel._apply_constraint("Tangent")
        assert [row["type"] for row in core.constraints_of(sketch)] == [
            "Coincident",
            "Tangent",
        ], core.constraints_of(sketch)

        # Delete the Coincident: the Tangent now has no joint to act at.
        core.remove_constraint(sketch, 0)
        panel._solve_now()
        assert [row["type"] for row in core.constraints_of(sketch)] == [
            "Tangent"
        ], core.constraints_of(sketch)
        assert "Cannot act" in panel.status.text(), panel.status.text()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_segment_is_perpendicular_to_a_circle_plane():
    """A line square to a circle's plane runs along its normal and may slide."""
    document = App.newDocument("panel_plane_perpendicular_circle")
    sketch = core.create(document)
    for position in ((0, 0, 0), (10, 0, 0), (0, 0, 0), (10, 10, 0)):
        core.add_point(sketch, position)
    core.add_circle(sketch, 0, 1, (0, 0, 1))
    core.add_segment(sketch, 2, 3)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(segments=[0], circles=[0])
        panel._apply_constraint("Perpendicular")
        rows = core.constraints_of(sketch)
        assert [row["type"] for row in rows] == ["PerpendicularPlane"], rows
        assert rows[0]["refs"] == [0, 0], rows[0]
        assert rows[0]["kinds"] == ["Segment", "Circle"], rows[0]
        assert (
            panel.constraint_list.item(0).text()
            == "Perpendicular S1 to the plane of C1"
        ), panel.constraint_list.item(0).text()
        points = [tuple(point) for point in sketch.Points]
        offset = geometry.sub(points[3], points[2])
        line = geometry.unit(offset)
        assert abs(geometry.dot(line, (0.0, 0.0, 1.0))) > 0.999, line
        # The line turns square to the plane without growing.
        assert abs(geometry.length(offset) - math.sqrt(200.0)) < 1e-6, offset
        # Only the direction is held: the line can slide in the plane, and the
        # circle's own points are free.
        assert sketch.DoF == 10, sketch.DoF

        # Pressing again does not add a second row for the same pair.
        panel._select(segments=[0], circles=[0])
        panel._apply_constraint("Perpendicular")
        rows = [
            row
            for row in core.constraints_of(sketch)
            if row.get("type") == "PerpendicularPlane"
        ]
        assert len(rows) == 1, rows
        assert "already" in panel.status.text(), panel.status.text()

        # The row names an element, so deleting that element removes it.
        assert core.delete_segment(sketch, 0)
        assert core.constraints_of(sketch) == [], core.constraints_of(sketch)
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_segment_is_parallel_to_a_circle_plane():
    """A line held parallel to a circle's plane keeps both ends level with it."""
    document = App.newDocument("panel_plane_parallel_circle")
    sketch = core.create(document)
    for position in ((0, 0, 0), (10, 0, 0), (-5, 0, -3), (5, 0, 7)):
        core.add_point(sketch, position)
    core.add_circle(sketch, 0, 1, (0, 0, 1))
    core.add_segment(sketch, 2, 3)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(segments=[0], circles=[0])
        panel._apply_constraint("Parallel")
        rows = core.constraints_of(sketch)
        assert [row["type"] for row in rows] == ["ParallelPlane"], rows
        assert rows[0]["refs"] == [0, 0], rows[0]
        assert rows[0]["kinds"] == ["Segment", "Circle"], rows[0]
        assert (
            panel.constraint_list.item(0).text()
            == "Parallel S1 to the plane of C1"
        ), panel.constraint_list.item(0).text()
        points = [tuple(point) for point in sketch.Points]
        offset = geometry.sub(points[3], points[2])
        line = geometry.unit(offset)
        assert abs(geometry.dot(line, (0.0, 0.0, 1.0))) < 1e-6, line
        # Both ends are the same signed distance from the circle's plane.
        assert abs(points[2][2] - points[3][2]) < 1e-6, points
        # The line turned parallel; it did not grow.
        assert abs(geometry.length(offset) - math.sqrt(200.0)) < 1e-6, offset
        assert sketch.DoF == 11, sketch.DoF

        # Pressing again does not add a second row for the same pair.
        panel._select(segments=[0], circles=[0])
        panel._apply_constraint("Parallel")
        rows = [
            row
            for row in core.constraints_of(sketch)
            if row.get("type") == "ParallelPlane"
        ]
        assert len(rows) == 1, rows
        assert "already" in panel.status.text(), panel.status.text()

        # The row names an element, so deleting that element removes it.
        assert core.delete_segment(sketch, 0)
        assert core.constraints_of(sketch) == [], core.constraints_of(sketch)
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_segment_square_to_a_circle_plane_turns_parallel():
    """A line standing on the plane still turns to lie parallel to it."""
    document = App.newDocument("panel_plane_parallel_upright")
    sketch = core.create(document)
    for position in ((0, 0, 0), (10, 0, 0), (0, 0, -5), (0, 0, 5)):
        core.add_point(sketch, position)
    core.add_circle(sketch, 0, 1, (0, 0, 1))
    core.add_segment(sketch, 2, 3)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(segments=[0], circles=[0])
        panel._apply_constraint("Parallel")
        rows = core.constraints_of(sketch)
        assert [row["type"] for row in rows] == ["ParallelPlane"], rows
        points = [tuple(point) for point in sketch.Points]
        offset = geometry.sub(points[3], points[2])
        line = geometry.unit(offset)
        assert abs(geometry.dot(line, (0.0, 0.0, 1.0))) < 1e-6, line
        assert abs(points[2][2] - points[3][2]) < 1e-6, points
        assert abs(geometry.length(offset) - 10.0) < 1e-6, offset
        assert sketch.DoF == 11, sketch.DoF
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_joint_perpendicular_refuses_a_pair_that_does_not_meet():
    document = App.newDocument("panel_joint_perpendicular_far")
    sketch = core.create(document)
    for position in ((0, 0, 0), (1, 1, 0), (2, 0, 0), (30, 0, 0), (40, 0, 0)):
        core.add_point(sketch, position)
    core.add_arc(sketch, 0, 1, 2)
    core.add_segment(sketch, 3, 4)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(arcs=[0], segments=[0])
        panel._apply_constraint("Perpendicular")
        assert core.constraints_of(sketch) == [], core.constraints_of(sketch)
        assert "one point they both use" in panel.status.text(), panel.status.text()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_normal_pair_refuses_other_geometry_in_the_selection():
    document = App.newDocument("panel_normal_element_extra")
    sketch = core.create(document)
    for position in ((0, 0, 0), (10, 0, 0), (30, 0, 0), (40, 0, 0)):
        core.add_point(sketch, position)
    core.add_circle(sketch, 0, 1, (0, 0, 1))
    core.add_circle(sketch, 2, 3, (0, 0, 1))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(points=[0], circles=[0, 1])
        panel._apply_constraint("Angle")
        assert core.constraints_of(sketch) == [], core.constraints_of(sketch)
        assert "exactly two" in panel.status.text(), panel.status.text()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_normal_pair_that_closes_a_loop_is_refused():
    document = App.newDocument("panel_normal_element_loop")
    sketch = core.create(document)
    for position in ((0, 0, 0), (10, 0, 0), (30, 0, 0), (40, 0, 0)):
        core.add_point(sketch, position)
    core.add_circle(sketch, 0, 1, (0, 0, 1))
    core.add_circle(sketch, 2, 3, (0, 0, 1))
    core.add_constraint(
        sketch,
        {
            "type": "NormalAngleElement",
            "refs": [0, 1],
            "kinds": ["Circle", "Circle"],
            "value": 30.0,
            "label": "Angle",
        },
    )
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original = QtWidgets.QInputDialog.getDouble
    QtWidgets.QInputDialog.getDouble = staticmethod(
        lambda *args, **kwargs: (45.0, True)
    )
    try:
        # The second row would make the two references wait on each other,
        # so neither normal has a first one to settle from.
        panel._select(circles=[1, 0])
        panel._apply_constraint("Angle")
        rows = [
            row
            for row in core.constraints_of(sketch)
            if row.get("type") == "NormalAngleElement"
        ]
        assert len(rows) == 1, rows
        assert "cannot all hold" in panel.status.text(), panel.status.text()
    finally:
        QtWidgets.QInputDialog.getDouble = original
        panel.reject()
        App.closeDocument(document.Name)


def test_a_flat_arc_is_refused_as_a_normal_reference():
    document = App.newDocument("panel_normal_element_flat")
    sketch = core.create(document)
    for position in ((0, 0, 0), (10, 10, 0), (20, 0, 0)):
        core.add_point(sketch, position)
    core.add_arc(sketch, 0, 1, 2)
    for position in ((30, 0, 0), (40, 0, 0), (50, 0, 0)):
        core.add_point(sketch, position)
    core.add_arc(sketch, 3, 4, 5)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(arcs=[0, 1])
        panel._apply_constraint("Angle")
        assert core.constraints_of(sketch) == [], core.constraints_of(sketch)
        assert (
            "second arc's points are in a line" in panel.status.text()
        ), panel.status.text()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_axis_references_refuse_what_they_cannot_hold():
    document = App.newDocument("panel_axis_refusals")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        click(panel, (80, 0, 0))
        assert panel.selected_axis == 0, panel.selected_axis

        panel._apply_constraint("Lock")
        assert "fixed already" in panel.status.text(), panel.status.text()
        panel._apply_constraint("Coincident")
        assert "Select one point" in panel.status.text(), panel.status.text()

        panel.construction_button.click()
        assert not panel.construction_mode
        assert "no construction state" in panel.status.text(), panel.status.text()

        assert delete_key(panel)
        assert "cannot be deleted" in panel.status.text(), panel.status.text()
        assert core.constraints_of(sketch) == []
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_panel_gives_two_circles_equal_radii():
    document = App.newDocument("panel_equal_radius_circles")
    sketch = core.create(document)
    for position in ((0, 0, 0), (10, 0, 0), (50, 0, 0), (70, 0, 0)):
        core.add_point(sketch, position)
    core.add_circle(sketch, 0, 1, (0, 0, 1))
    core.add_circle(sketch, 2, 3, (0, 0, 1))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(circles=[0, 1])
        panel._apply_constraint("EqualLength")
        rows = core.constraints_of(sketch)
        assert [row["type"] for row in rows] == ["EqualRadius"], rows
        assert rows[0]["refs"] == [0, 1], rows[0]
        assert rows[0]["kinds"] == ["Circle", "Circle"], rows[0]
        assert (
            panel.constraint_list.item(0).text() == "Equal radius C1, C2"
        ), panel.constraint_list.item(0).text()
        first = core.element_radius(sketch, "Circle", 0)
        second = core.element_radius(sketch, "Circle", 1)
        assert first is not None and second is not None, (first, second)
        assert abs(first - second) < 1e-6, (first, second)
        assert sketch.DoF == 11, sketch.DoF

        # Pressing again does not add a second row for the same pair.
        panel._select(circles=[0, 1])
        panel._apply_constraint("EqualLength")
        rows = [
            row
            for row in core.constraints_of(sketch)
            if row.get("type") == "EqualRadius"
        ]
        assert len(rows) == 1, rows
        assert "already have equal radii" in panel.status.text(), panel.status.text()

        # The row names an element, so deleting that element removes it.
        assert core.delete_circle(sketch, 0)
        assert core.constraints_of(sketch) == [], core.constraints_of(sketch)
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_panel_gives_an_arc_and_a_circle_equal_radii():
    document = App.newDocument("panel_equal_radius_mixed")
    sketch = core.create(document)
    for position in ((0, 0, 0), (1, 1, 0), (2, 0, 0), (10, 0, 0), (20, 0, 0)):
        core.add_point(sketch, position)
    core.add_arc(sketch, 0, 1, 2)
    core.add_circle(sketch, 3, 4, (0, 0, 1))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(arcs=[0], circles=[0])
        panel._apply_constraint("EqualLength")
        rows = core.constraints_of(sketch)
        assert [row["type"] for row in rows] == ["EqualRadius"], rows
        assert rows[0]["refs"] == [0, 0], rows[0]
        assert rows[0]["kinds"] == ["Arc", "Circle"], rows[0]
        assert (
            panel.constraint_list.item(0).text() == "Equal radius A1, C1"
        ), panel.constraint_list.item(0).text()
        arc = core.element_radius(sketch, "Arc", 0)
        circle = core.element_radius(sketch, "Circle", 0)
        assert arc is not None and circle is not None, (arc, circle)
        assert abs(arc - circle) < 1e-6, (arc, circle)
        assert sketch.DoF == 14, sketch.DoF

        # The row follows the arc when the arc goes: it names that element.
        assert core.delete_arc(sketch, 0)
        assert core.constraints_of(sketch) == [], core.constraints_of(sketch)
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_panel_allows_a_three_point_circle_rim_point_in_equal_radius():
    document = App.newDocument("panel_equal_radius_three_point")
    sketch = core.create(document)
    for position in ((0, 0, 0), (10, 0, 0), (0, 10, 0), (50, 0, 0), (70, 0, 0)):
        core.add_point(sketch, position)
    core.add_circle(sketch, 0, 1, (0, 0, 1))
    core.add_on_circle(sketch, 2, 0)
    core.add_circle(sketch, 3, 4, (0, 0, 1))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        # Dragging the three-point circle can select its extra rim point too;
        # that point belongs to the circle, so it must not block the row.
        panel._select(points=[2], circles=[0, 1])
        panel._apply_constraint("EqualLength")
        rows = core.constraints_of(sketch)
        assert [row["type"] for row in rows] == ["OnCircle", "EqualRadius"], rows
        assert rows[1]["refs"] == [0, 1], rows[1]
        assert rows[1]["kinds"] == ["Circle", "Circle"], rows[1]
        first = core.element_radius(sketch, "Circle", 0)
        second = core.element_radius(sketch, "Circle", 1)
        assert first is not None and second is not None, (first, second)
        assert abs(first - second) < 1e-6, (first, second)
        assert 2 in core.circle_points(sketch, 0)
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_panel_refuses_equal_radius_without_a_radius():
    document = App.newDocument("panel_equal_radius_flat")
    sketch = core.create(document)
    for position in ((0, 0, 0), (1, 0, 0), (2, 0, 0), (10, 0, 0), (20, 0, 0)):
        core.add_point(sketch, position)
    core.add_arc(sketch, 0, 1, 2)
    core.add_circle(sketch, 3, 4, (0, 0, 1))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(arcs=[0], circles=[0])
        panel._apply_constraint("EqualLength")
        assert core.constraints_of(sketch) == [], core.constraints_of(sketch)
        assert "no radius" in panel.status.text(), panel.status.text()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


# FreeCADCmd runs a script under its own file name rather than "__main__", with
# the path in sys.argv, so this tells "run" from "import" for both entry points.
if __name__ == "__main__" or (
    sys.argv[1:2] and os.path.abspath(sys.argv[1]) == os.path.abspath(__file__)
):
    sys.exit(main())
