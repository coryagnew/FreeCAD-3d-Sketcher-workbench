"""Headless smoke test of the task panel, driven through a fake 3D view.

FreeCAD's console build has no ``FreeCADGui``, so this file installs a minimal
stand-in plus a fake orthographic view before importing the panel.  That is
enough to exercise the real code paths a click goes through: picking, plane
projection, adding geometry, selecting and applying constraints.

    "<FreeCAD install>/bin/FreeCADCmd.exe" tests/test_panel_headless.py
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

# FreeCAD 26.3's portable console does not tell Qt where its platform plugins
# are, and QApplication then waits forever under the offscreen platform.  Point
# Qt at the plugins shipped next to this FreeCAD when the environment has none.
if not os.environ.get("QT_QPA_PLATFORM_PLUGIN_PATH") and hasattr(App, "getHomePath"):
    for _relative in (
        ("lib", "qt6", "plugins", "platforms"),
        ("lib", "qt5", "plugins", "platforms"),
        ("plugins", "platforms"),
    ):
        _platforms = os.path.join(App.getHomePath(), *_relative)
        if os.path.isdir(_platforms):
            os.environ.setdefault("QT_QPA_PLATFORM_PLUGIN_PATH", _platforms)
            os.environ.setdefault("QT_PLUGIN_PATH", os.path.dirname(_platforms))
            break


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

from freecad.Sketch3D import core, geometry, nodes, quantity, taskpanel  # noqa: E402

# The value each dialog starts on lives in FreeCAD's preferences.  Keep the tests
# in their own group, so they neither read nor change the user's own settings.
core.LAST_VALUES_PATH = "User parameter:BaseApp/Preferences/Mod/Sketch3D/TestLastValues"
core.INSTRUCTIONS_OPEN_PATH = (
    "User parameter:BaseApp/Preferences/Mod/Sketch3D/TestTaskPanel"
)

QtWidgets = taskpanel.QtWidgets
QtCore = taskpanel.QtCore
try:
    from PySide6 import QtGui, QtTest
except ImportError:  # pragma: no cover - depends on the FreeCAD build
    from PySide2 import QtGui, QtTest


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


def settle_corner(panel):
    """Turn the event loop until the active corner tool's dialog has run."""
    for _attempt in range(200):
        _app.processEvents()
        if panel._corner_pending_tool is None:
            return
        time.sleep(0.001)
    raise AssertionError("the corner tool did not run")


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


def copy_key(panel, watched=None, modifiers=None):
    """Press Ctrl+C the way the application's key filter sees it."""
    return bool(
        panel._key_filter.eventFilter(
            watched,
            QtGui.QKeyEvent(
                QtCore.QEvent.Type.KeyPress,
                taskpanel._COPY_KEY,
                taskpanel._CTRL_MODIFIER if modifiers is None else modifiers,
            ),
        )
    )


def paste_key(panel, watched=None, modifiers=None):
    """Press Ctrl+V the way the application's key filter sees it."""
    return bool(
        panel._key_filter.eventFilter(
            watched,
            QtGui.QKeyEvent(
                QtCore.QEvent.Type.KeyPress,
                taskpanel._PASTE_KEY,
                taskpanel._CTRL_MODIFIER if modifiers is None else modifiers,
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
    original = taskpanel._prompt_quantity
    taskpanel._prompt_quantity = staticmethod(
        lambda *args, **kwargs: (0.0, True)
    )
    try:
        panel._apply_constraint("OnPlane")
    finally:
        taskpanel._prompt_quantity = original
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
    """Deleting is the Delete key's job; the toolbar row is for drawing tools."""
    from freecad.Sketch3D import commands

    document = App.newDocument("panel_no_delete_tool")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        assert not hasattr(panel, "delete_button")
        assert "delete" not in [
            tool for tool, _label, _suffix in commands.TOOLS
        ]
        assert "delete" not in taskpanel._INSTRUCTIONS
        # The element creation buttons and the Construction toggle moved to
        # the geometry toolbar.
        for name in (
            "polyline_button",
            "line_button",
            "arc_button",
            "arc_centre_button",
            "circle_button",
            "circle3_button",
            "point_button",
            "construction_button",
        ):
            assert not hasattr(panel, name), name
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
    original = taskpanel._prompt_quantity
    try:
        assert panel.redundant_button.isChecked()
        assert core.auto_remove_redundants(sketch)

        panel._select(points=[first, second])
        taskpanel._prompt_quantity = staticmethod(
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
        taskpanel._prompt_quantity = original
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


def test_a_skipped_drag_movement_catches_up_when_the_cursor_stops():
    """The last movement is solved after the wait, even with no release yet."""
    document = App.newDocument("panel_drag_live_catchup")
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
        # Pretend the previous solve was just now and costly.  The next mouse
        # movement is inside the wait, so it is skipped and must be retried.
        panel._drag["last_solve"] = time.monotonic()
        panel._drag["solve_wait"] = 0.05
        panel._on_move(FakeInfo(screen_of((10, 0, 20))))
        for _attempt in range(100):
            _app.processEvents()
            if abs(tuple(sketch.Points[0])[2]) > 1.0:
                break
            time.sleep(0.005)
        z0 = tuple(sketch.Points[0])[2]
        z1 = tuple(sketch.Points[1])[2]
        assert abs(z0) > 1.0, z0
        assert abs(z0 - z1) < 1e-6, (z0, z1)
        release(panel, (10, 0, 20))
    finally:
        _GUI.ActiveDocument.ActiveView = original_view
        panel.reject()
        App.closeDocument(document.Name)


def test_drag_is_pulled_back_by_constraints():
    """A drag that starts on a mobile point still says what a row held back."""
    document = App.newDocument("panel_drag_pulled_back")
    sketch = core.create(document)
    anchor = core.add_point(sketch, (10, 0, 0))
    moving = core.add_point(sketch, (30, 0, 0))
    core.add_constraint(
        sketch, {"type": "Lock", "refs": [anchor], "value": [10.0, 0.0, 0.0]}
    )
    core.add_constraint(sketch, {"type": "AlignY", "refs": [anchor, moving]})
    core.solve(sketch, recompute=True)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        drag(panel, (30, 0, 0), (40, 25, 0))

        point = tuple(sketch.Points[moving])
        assert abs(point[0] - 40.0) < 1e-6, point
        assert abs(point[1]) < 1e-6, point
        anchor_point = tuple(sketch.Points[anchor])
        assert abs(anchor_point[0] - 10.0) < 1e-6, anchor_point
        assert abs(anchor_point[1]) < 1e-6, anchor_point
        assert "moved back" in panel.status.text(), panel.status.text()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_press_on_a_locked_point_does_not_start_a_drag():
    """A fixed point still selects, but the drag never starts."""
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
        assert panel.selected_points == [0], panel.selected_points
        assert panel._drag is None, "a fixed point must not start a drag"
        assert "fixed" in panel.status.text(), panel.status.text()
        assert "constraint" in panel.status.text(), panel.status.text()
        for spot in ((20, 10, 0), (30, 20, 0), (40, 30, 0)):
            move_to(panel, spot)
            point = tuple(sketch.Points[0])
            assert abs(point[0] - 10.0) < 1e-6, (spot, point)
            assert abs(point[1]) < 1e-6, (spot, point)
        release(panel, (40, 30, 0))
        assert "fixed" in panel.status.text(), panel.status.text()
        point = tuple(sketch.Points[0])
        assert abs(point[0] - 10.0) < 1e-6, point
        assert abs(point[1]) < 1e-6, point
        free_point = tuple(sketch.Points[1])
        assert abs(free_point[0] - 50.0) < 1e-6, free_point
        assert abs(free_point[1]) < 1e-6, free_point
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_drag_that_cannot_be_solved_leaves_the_point_where_it_was():
    """A conflicting row must not let a drag leave a shape the solver rejects."""
    document = App.newDocument("panel_drag_conflict_keep")
    sketch = core.create(document)
    core.set_auto_remove_redundants(sketch, False)
    first = core.add_point(sketch, (10, 0, 0))
    second = core.add_point(sketch, (50, 0, 0))
    loose = core.add_point(sketch, (80, 20, 0))  # free, so its drag can start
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
        start = before[loose]
        target = (start[0] + 30.0, start[1] + 25.0, 0.0)
        press(panel, start)
        assert panel._drag is not None, "a free point must start its drag"
        move_to(panel, start)
        move_to(panel, target)
        assert panel._drag is not None, panel._drag
        assert panel._drag.get("refused"), panel._drag
        release(panel, target)
        for index in (first, second, loose):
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


def test_a_point_pinned_to_the_origin_does_not_start_a_drag():
    """A Coincident to the origin fixes a point, though it is no Lock."""
    document = App.newDocument("panel_drag_origin_pinned")
    sketch = core.create(document)
    held = core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (60, 0, 0))  # free, so the sketch is not fully fixed
    core.add_constraint(sketch, {"type": "Coincident", "refs": [held, core.ORIGIN]})
    core.solve(sketch, recompute=True)
    assert not sketch.FullyConstrained
    assert core.fixed_points(sketch) == {held}
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        press(panel, (0, 0, 0))
        assert panel.selected_points == [held], panel.selected_points
        assert panel._drag is None, "a point fixed by a Coincident must not drag"
        assert "fixed" in panel.status.text(), panel.status.text()
        for spot in ((25, 10, 0), (40, 25, 0)):
            move_to(panel, spot)
            point = tuple(sketch.Points[held])
            assert abs(point[0]) < 1e-6, (spot, point)
            assert abs(point[1]) < 1e-6, (spot, point)
        release(panel, (40, 25, 0))
        assert "fixed" in panel.status.text(), panel.status.text()
        point = tuple(sketch.Points[held])
        assert abs(point[0]) < 1e-6, point
        assert abs(point[1]) < 1e-6, point
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_fixed_point_drags_after_its_constraint_is_removed():
    """The fixed-point cache clears when the sketch's constraints change."""
    document = App.newDocument("panel_drag_fixed_cache")
    sketch = core.create(document)
    held = core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (60, 0, 0))  # free, so the sketch is not fully fixed
    core.add_constraint(sketch, {"type": "Coincident", "refs": [held, core.ORIGIN]})
    core.solve(sketch, recompute=True)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        press(panel, (0, 0, 0))
        assert panel._drag is None, "the origin-pinned point must not drag"
        release(panel, (0, 0, 0))
        assert "fixed" in panel.status.text(), panel.status.text()

        core.remove_constraint(sketch, 0)
        core.solve(sketch, recompute=True)
        panel._update_ui()
        press(panel, (0, 0, 0))
        assert panel._drag is not None, "the freed point must drag"
        move_to(panel, (0, 0, 0))
        move_to(panel, (30, 10, 0))
        release(panel, (30, 10, 0))
        point = tuple(sketch.Points[held])
        assert abs(point[0] - 30.0) < 1e-6, point
        assert abs(point[1] - 10.0) < 1e-6, point
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_press_on_a_locked_circle_does_not_start_a_drag():
    """The curve selects, but a fixed circle never starts a drag.

    The extra rim point can still slide round the rim; that does not make the
    circle movable, because its centre and rim point are both locked.
    """
    document = App.newDocument("panel_drag_locked_circle")
    sketch = core.create(document)
    centre = core.add_point(sketch, (0, 0, 0))
    rim = core.add_point(sketch, (20, 0, 0))
    extra = core.add_point(sketch, (0, 20, 0))
    core.add_circle(sketch, centre, rim, (0, 0, 1))
    core.add_on_circle(sketch, extra, 0)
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
    assert not sketch.FullyConstrained
    assert core.fixed_points(sketch) == {centre, rim}
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        press(panel, (20.0 * math.cos(-math.pi / 4), 20.0 * math.sin(-math.pi / 4), 0))
        assert panel.selected_circles == [0], panel.selected_circles
        assert panel._drag is None, "a fixed circle must not start a drag"
        assert "circle is fixed" in panel.status.text(), panel.status.text()
        for spot in ((30, 20, 0), (40, 30, 0)):
            move_to(panel, spot)
            for index, expected in ((centre, (0.0, 0.0, 0.0)), (rim, (20.0, 0.0, 0.0))):
                point = tuple(sketch.Points[index])
                for axis in range(3):
                    assert abs(point[axis] - expected[axis]) < 1e-6, (
                        index,
                        spot,
                        point,
                    )
        release(panel, (40, 30, 0))
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_press_on_a_locked_arc_does_not_start_a_drag():
    """The curve selects, but a fixed arc never starts a drag."""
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
        assert panel.selected_arcs == [0], panel.selected_arcs
        assert panel._drag is None, "a fixed arc must not start a drag"
        assert "arc is fixed" in panel.status.text(), panel.status.text()
        for spot in ((30, 20, 0), (40, 30, 0)):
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
        release(panel, (40, 30, 0))
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_dragging_a_tangent_arc_does_not_chase_its_locked_endpoint():
    """A locked endpoint stays out of the guide targets of an arc drag."""
    from freecad.Sketch3D import solver

    document = App.newDocument("panel_drag_locked_arc_target")
    sketch = core.create(document)
    for position in ((-2, 0, 0), (0, 2, 0), (2, 0, 0), (22, 20, 0), (42, 0, 0)):
        core.add_point(sketch, position)
    core.add_arc(sketch, 0, 1, 2)
    core.add_arc(sketch, 2, 3, 4)
    base = [tuple(float(c) for c in point) for point in sketch.Points]
    arcs = core.arcs(sketch)
    tangent = {"type": "Tangent", "refs": [0, 1], "kinds": ["Arc", "Arc"]}
    sense = solver.tangent_sense(base, [], arcs, [tangent], tangent)
    assert sense in (-1, 1), sense
    core.add_constraint(sketch, dict(tangent, sense=sense))
    core.add_constraint(
        sketch,
        {
            "type": "Lock",
            "refs": [0, 1, 2],
            "value": [c for index in (0, 1, 2) for c in base[index]],
        },
    )
    core.solve(sketch, recompute=True)
    assert sketch.SolvedOK, sketch.SolverMessage
    fixed = tuple(tuple(float(c) for c in sketch.Points[index]) for index in (0, 1, 2))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        # Press the curve at 45 degrees, away from its three control points.
        start = (22.0 + 10.0 * math.sqrt(2.0), 10.0 * math.sqrt(2.0), 0.0)
        press(panel, start)
        assert panel._drag is not None, "the arc drag did not start"
        assert panel._drag["guide"] is True, panel._drag
        move_to(panel, (start[0] + 5.0, start[1] + 5.0, 0.0))
        assert panel._drag is not None, panel._drag
        assert panel._drag.get("wanted"), panel._drag
        assert set(panel._drag["wanted"]) == {3, 4}, panel._drag["wanted"]
        release(panel, (start[0] + 5.0, start[1] + 5.0, 0.0))
        for index in range(3):
            point = tuple(float(c) for c in sketch.Points[index])
            assert all(abs(point[axis] - fixed[index][axis]) < 1e-6 for axis in range(3)), (
                index,
                point,
                fixed[index],
            )
        moved = max(
            geometry.length(
                geometry.sub(
                    tuple(sketch.Points[index]),
                    base[index],
                )
            )
            for index in (3, 4)
        )
        assert moved > 0.1, moved
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_press_on_a_fixed_segment_does_not_start_a_drag():
    """The line selects, but a segment whose ends are fixed never drags."""
    document = App.newDocument("panel_drag_locked_segment")
    sketch = core.create(document)
    first = core.add_point(sketch, (-20, 20, 0))
    second = core.add_point(sketch, (20, 20, 0))
    core.add_segment(sketch, first, second)
    core.add_point(sketch, (0, -40, 0))  # free, so the sketch is not fully fixed
    for index in (first, second):
        core.add_constraint(
            sketch,
            {
                "type": "Lock",
                "refs": [index],
                "value": [float(c) for c in sketch.Points[index]],
            },
        )
    core.solve(sketch, recompute=True)
    assert not sketch.FullyConstrained
    before = [tuple(float(c) for c in sketch.Points[index]) for index in (first, second)]
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        press(panel, (0, 20, 0))
        assert panel.selected_segments == [0], panel.selected_segments
        assert panel._drag is None, "a fixed segment must not start a drag"
        assert "segment is fixed" in panel.status.text(), panel.status.text()
        for spot in ((5, 30, 0), (10, 35, 0)):
            move_to(panel, spot)
            for number, index in enumerate((first, second)):
                point = tuple(sketch.Points[index])
                for axis in range(3):
                    assert abs(point[axis] - before[number][axis]) < 1e-6, (
                        index,
                        spot,
                        point,
                    )
        release(panel, (10, 35, 0))
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_segment_with_one_fixed_end_still_drags():
    """Only an element held all over is refused; a free end can still move."""
    document = App.newDocument("panel_drag_segment_one_fixed")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (40, 0, 0))
    core.add_segment(sketch, first, second)
    core.add_constraint(
        sketch, {"type": "Lock", "refs": [first], "value": [0.0, 0.0, 0.0]}
    )
    core.solve(sketch, recompute=True)
    assert not sketch.FullyConstrained
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        press(panel, (20, 0, 0))
        assert panel.selected_segments == [0], panel.selected_segments
        assert panel._drag is not None, "a segment with a free end must drag"
        move_to(panel, (20, 0, 0))
        move_to(panel, (20, 20, 0))
        release(panel, (20, 20, 0))
        fixed = tuple(sketch.Points[first])
        assert abs(fixed[0]) < 1e-6 and abs(fixed[1]) < 1e-6, fixed
        moved = tuple(sketch.Points[second])
        assert abs(moved[0] - 40.0) < 1e-6, moved
        assert abs(moved[1] - 20.0) < 1e-6, moved
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_selection_of_fixed_geometry_does_not_start_a_drag():
    """Moving several fixed elements together is refused before it starts."""
    document = App.newDocument("panel_drag_selection_fixed")
    sketch = core.create(document)
    origins = [(-60, 30, 0), (-20, 30, 0), (20, -30, 0), (60, -30, 0)]
    for position in origins:
        core.add_point(sketch, position)
    core.add_segment(sketch, 0, 1)
    core.add_segment(sketch, 2, 3)
    core.add_point(sketch, (0, 80, 0))  # free, so the sketch is not fully fixed
    for index in range(4):
        core.add_constraint(
            sketch,
            {
                "type": "Lock",
                "refs": [index],
                "value": list(origins[index]),
            },
        )
    core.solve(sketch, recompute=True)
    assert not sketch.FullyConstrained
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(segments=[0, 1])
        press(panel, (-40, 30, 0))  # on the first selected segment
        assert panel._drag is None, "a fixed selection must not start a drag"
        assert "selection is fixed" in panel.status.text(), panel.status.text()
        assert panel.selected_segments == [0, 1], panel.selected_segments
        for spot in ((-30, 35, 0), (-20, 40, 0)):
            move_to(panel, spot)
            for index in range(4):
                point = tuple(sketch.Points[index])
                for axis in range(3):
                    assert abs(point[axis] - float(origins[index][axis])) < 1e-6, (
                        index,
                        spot,
                        point,
                    )
        release(panel, (-20, 40, 0))
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_selection_with_a_mobile_element_still_drags():
    """One mobile element is enough: the fixed one stays, the other moves."""
    document = App.newDocument("panel_drag_selection_mixed")
    sketch = core.create(document)
    fixed = [(0, 30, 0), (40, 30, 0)]
    moving = [(0, -30, 0), (40, -30, 0)]
    for position in fixed + moving:
        core.add_point(sketch, position)
    core.add_segment(sketch, 0, 1)
    core.add_segment(sketch, 2, 3)
    for index in (0, 1):
        core.add_constraint(
            sketch,
            {
                "type": "Lock",
                "refs": [index],
                "value": list(fixed[index]),
            },
        )
    core.solve(sketch, recompute=True)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(segments=[0, 1])
        press(panel, (20, -30, 0))  # on the selected mobile segment
        assert panel._drag is not None, panel._drag
        assert panel._drag["label"] == "Move selection", panel._drag
        move_to(panel, (20, -30, 0))
        move_to(panel, (20, -10, 0))
        release(panel, (20, -10, 0))
        for index in (0, 1):
            point = tuple(sketch.Points[index])
            assert abs(point[0] - fixed[index][0]) < 1e-6, (index, point)
            assert abs(point[1] - fixed[index][1]) < 1e-6, (index, point)
        for index, origin in zip((2, 3), moving):
            point = tuple(sketch.Points[index])
            assert abs(point[0] - origin[0]) < 1e-6, (index, point)
            assert abs(point[1] - (origin[1] + 20.0)) < 1e-6, (index, point)
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_every_repaint_of_a_dragged_point_shows_the_solved_position():
    """The repaint happens after the solve; that order is the whole fix."""
    document = App.newDocument("panel_drag_repaint_order")
    sketch = core.create(document)
    core.add_point(sketch, (10, 0, 0))
    moving = core.add_point(sketch, (50, 0, 0))
    core.add_constraint(sketch, {"type": "Lock", "refs": [0], "value": [10.0, 0.0, 0.0]})
    core.add_constraint(sketch, {"type": "AlignY", "refs": [0, moving]})
    core.solve(sketch, recompute=True)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    seen = []
    original = panel._redraw

    def recorded(*args, **kwargs):
        # What the view is about to paint: the object's points at this moment.
        seen.append(tuple(sketch.Points[moving]))
        return original(*args, **kwargs)

    panel._redraw = recorded
    try:
        press(panel, (50, 0, 0))
        move_to(panel, (50, 0, 0))
        for spot in ((60, 20, 0), (70, 30, 0)):
            taskpanel.time.sleep(0.06)
            move_to(panel, spot)
        assert seen, "the drag must ask the view to repaint"
        for position in seen:
            assert abs(position[1]) < 1e-6, seen
        final = tuple(sketch.Points[moving])
        assert abs(final[1]) < 1e-6, final
    finally:
        panel._redraw = original
        release(panel, (70, 30, 0))
        panel.reject()
        App.closeDocument(document.Name)


def test_a_drag_that_returns_to_its_start_leaves_no_undo_step():
    """A drag that ends where it started changes nothing and leaves no step."""
    document = App.newDocument("panel_drag_still_undo")
    document.UndoMode = 1
    sketch = core.create(document)
    core.add_point(sketch, (10, 0, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        before = document.UndoCount
        press(panel, (10, 0, 0))
        move_to(panel, (10, 0, 0))
        move_to(panel, (40, 30, 0))
        move_to(panel, (10, 0, 0))
        release(panel, (10, 0, 0))
        assert document.UndoCount == before, (before, document.UndoCount)
        point = tuple(sketch.Points[0])
        assert abs(point[0] - 10.0) < 1e-6, point
        assert abs(point[1]) < 1e-6, point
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

        # A plane held off by the older ShowPlane property reads off, and the
        # button turns that property back on so the plane really shows.
        sketch.ShowPlane = False
        assert panel.working_plane is False
        command.Activated()
        assert bool(sketch.ShowPlane) is True
        assert panel.working_plane is True
        assert calls == [False, True, False, True, True], calls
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
    """Show plane takes the sketch plane away, and never a world plane."""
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

    # A sketch on the world XY plane has its own working plane as well.  The
    # two switches are independent: Show plane hides only the sketch plane,
    # and the XY button hides only the coloured world plane.
    flat = core.create(document)
    flat_object = FakeViewObject(flat)
    flat_proxy = viewprovider.ViewProviderSketch(flat_object)
    flat_proxy.attach(flat_object)
    flat_proxy.set_editing(True)
    assert flat_proxy.nodes.plane_root.getNumChildren() == 2, (
        flat_proxy.nodes.plane_root.getNumChildren()
    )
    assert flat_proxy.nodes.global_root.getNumChildren() == 6, (
        flat_proxy.nodes.global_root.getNumChildren()
    )

    flat_proxy.set_working_plane(False)
    assert flat_proxy.nodes.plane_root.getNumChildren() == 0
    assert flat_proxy.nodes.global_root.getNumChildren() == 6, (
        flat_proxy.nodes.global_root.getNumChildren()
    )
    flat_proxy.set_working_plane(True)
    assert flat_proxy.nodes.plane_root.getNumChildren() == 2, (
        flat_proxy.nodes.plane_root.getNumChildren()
    )

    flat.ShowPlaneXY = False
    flat_proxy.updateData(flat, "ShowPlaneXY")
    assert flat_proxy.nodes.global_root.getNumChildren() == 4, (
        flat_proxy.nodes.global_root.getNumChildren()
    )
    assert flat_proxy.nodes.plane_root.getNumChildren() == 2, (
        flat_proxy.nodes.plane_root.getNumChildren()
    )
    flat.ShowPlaneXY = True
    flat_proxy.updateData(flat, "ShowPlaneXY")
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


def test_a_locked_point_does_not_start_an_axis_drag():
    """A Lock wins over Shift+X before the drag starts."""
    document = App.newDocument("panel_axis_locked")
    sketch = core.create(document)
    core.add_point(sketch, (10, 20, 0))
    core.add_point(sketch, (40, 20, 0))  # free, so the sketch is not fully fixed
    core.add_constraint(
        sketch, {"type": "Lock", "refs": [0], "value": [10.0, 20.0, 0.0]}
    )
    core.solve(sketch, recompute=True)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        press(panel, (10, 20, 0))
        assert panel.selected_points == [0], panel.selected_points
        assert panel._drag is None, "a fixed point must not start an axis drag"
        assert "fixed" in panel.status.text(), panel.status.text()
        hold_axis(panel, "X")
        move_to(panel, (40, 60, 0))
        let_go(panel, "X")
        release(panel, (40, 60, 0))

        point = tuple(sketch.Points[0])
        assert abs(point[0] - 10.0) < 1e-6, point
        assert abs(point[1] - 20.0) < 1e-6, point
    finally:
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


def test_the_key_filter_blocks_the_delete_shortcut_while_the_panel_is_open():
    """The Delete shortcut is claimed before FreeCAD's own action can run."""
    calls = []
    key_filter = taskpanel._KeyFilter(
        lambda: False, on_delete=lambda watched: calls.append("delete")
    )

    def shortcut_event(watched=None, key=None):
        event = QtGui.QKeyEvent(
            QtCore.QEvent.Type.ShortcutOverride,
            taskpanel._DELETE_KEY if key is None else key,
            QtCore.Qt.KeyboardModifier.NoModifier,
        )
        taken = bool(key_filter.eventFilter(watched, event))
        return taken, event.isAccepted()

    for target in (
        QtWidgets.QTreeView(),
        QtWidgets.QLineEdit(),
        QtWidgets.QPlainTextEdit(),
    ):
        taken, accepted = shortcut_event(target)
        assert taken is True, type(target).__name__
        assert accepted is True, type(target).__name__
    assert calls == [], calls  # the shortcut is only claimed, not acted on

    # Other shortcuts are FreeCAD's, and a filter with no Delete handler does
    # not claim anything.
    taken, _accepted = shortcut_event(None, QtCore.Qt.Key.Key_A)
    assert taken is False
    plain = taskpanel._KeyFilter(lambda: False)
    other = QtGui.QKeyEvent(
        QtCore.QEvent.Type.ShortcutOverride,
        taskpanel._DELETE_KEY,
        QtCore.Qt.KeyboardModifier.NoModifier,
    )
    assert plain.eventFilter(None, other) is False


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
    original = taskpanel._prompt_quantity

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

    taskpanel._prompt_quantity = staticmethod(answer)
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
        taskpanel._prompt_quantity = staticmethod(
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
        taskpanel._prompt_quantity = original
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
    """FreeCAD must not start its own selection box under the sketch's."""
    document = App.newDocument("panel_handled")
    sketch = core.create(document)
    core.add_point(sketch, (10, 0, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()

    info = press(panel, (10, 0, 0))
    assert info.handled, "a press that starts a drag must be marked handled"

    # An empty press starts a possible selection box drag, so it is the
    # panel's event too; FreeCAD's own box must not run at the same time.
    empty = press(panel, (-40, -40, 0))
    assert empty.handled, "a press on empty space starts the selection box"

    release(panel, (10, 0, 0))
    panel.reject()
    App.closeDocument(document.Name)


def _box_selection_sketch(document):
    """A sketch with elements inside, crossing and outside one 80-unit box."""
    sketch = core.create(document)
    inside_point = core.add_point(sketch, (20, 20, 0))
    core.add_point(sketch, (60, 20, 0))  # outside point
    core.add_point(sketch, (-30, 20, 0))
    core.add_point(sketch, (-10, 20, 0))
    core.add_segment(sketch, 2, 3)  # 0: fully inside
    core.add_point(sketch, (-70, -5, 0))
    core.add_point(sketch, (70, -5, 0))
    core.add_segment(sketch, 4, 5)  # 1: crosses the box
    core.add_point(sketch, (50, 30, 0))
    core.add_point(sketch, (60, 0, 0))
    core.add_segment(sketch, 6, 7)  # 2: outside
    core.add_point(sketch, (-25, -20, 0))
    core.add_point(sketch, (-20, -10, 0))
    core.add_point(sketch, (-15, -20, 0))
    core.add_arc(sketch, 8, 9, 10)  # 0: fully inside
    core.add_point(sketch, (15, -25, 0))
    core.add_point(sketch, (15, -17, 0))
    core.add_circle(sketch, 11, 12, (0, 0, 1))  # 0: fully inside
    core.add_point(sketch, (30, 45, 0))
    core.add_point(sketch, (30, 65, 0))
    core.add_circle(sketch, 13, 14, (0, 0, 1))  # 1: crosses the box
    core.add_point(sketch, (20, -60, 0))
    core.add_point(sketch, (28, -60, 0))
    core.add_circle(sketch, 15, 16, (0, 0, 1))  # 2: outside
    return sketch, inside_point


def test_a_dragged_box_selects_contained_elements_and_touching_ones():
    """Left-to-right keeps what is inside; right-to-left adds what touches."""
    document = App.newDocument("panel_box_select")
    sketch, inside_point = _box_selection_sketch(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        # Top left to bottom right on screen: model (-40, 40) to (40, -40).
        press(panel, (-40, 40, 0))
        move_to(panel, (-40, 40, 0))
        move_to(panel, (40, -40, 0))
        assert panel._box_select is not None and panel._box_select["active"]
        assert panel._selection_box == (260.0, 260.0, 340.0, 340.0, False), (
            panel._selection_box
        )
        release(panel, (40, -40, 0))
        assert panel._box_select is None
        assert panel._selection_box is None
        assert panel.selected_points == [inside_point], panel.selected_points
        assert panel.selected_segments == [0], panel.selected_segments
        assert panel.selected_arcs == [0], panel.selected_arcs
        assert panel.selected_circles == [0], panel.selected_circles
        # The box crosses the axes and the origin, which are not elements.
        assert not panel.selected_origin, panel.selected_origin
        assert panel.selected_axis is None, panel.selected_axis

        # Bottom right to top left: also selects what crosses or touches.
        press(panel, (40, -40, 0))
        move_to(panel, (40, -40, 0))
        move_to(panel, (-40, 40, 0))
        assert panel._selection_box == (260.0, 260.0, 340.0, 340.0, True), (
            panel._selection_box
        )
        release(panel, (-40, 40, 0))
        assert panel._box_select is None
        assert panel._selection_box is None
        assert panel.selected_points == [inside_point], panel.selected_points
        assert panel.selected_segments == [0, 1], panel.selected_segments
        assert panel.selected_arcs == [0], panel.selected_arcs
        assert panel.selected_circles == [0, 1], panel.selected_circles
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_box_selects_on_release_even_without_a_move_event():
    """The release is the end of the drag when no motion event arrived."""
    document = App.newDocument("panel_box_release")
    sketch, inside_point = _box_selection_sketch(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        press(panel, (-40, 40, 0))
        release(panel, (40, -40, 0))
        assert panel._box_select is None
        assert panel.selected_points == [inside_point], panel.selected_points
        assert panel.selected_segments == [0], panel.selected_segments
        assert panel.selected_arcs == [0], panel.selected_arcs
        assert panel.selected_circles == [0], panel.selected_circles

        press(panel, (40, -40, 0))
        release(panel, (-40, 40, 0))
        assert panel.selected_points == [inside_point], panel.selected_points
        assert panel.selected_segments == [0, 1], panel.selected_segments
        assert panel.selected_circles == [0, 1], panel.selected_circles
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_box_ignores_curve_points_and_a_stale_press():
    """Curve endpoints stay with their curve; a press-only click leaves no box."""
    document = App.newDocument("panel_box_points")
    sketch = core.create(document)
    core.add_point(sketch, (-30, -10, 0))
    core.add_point(sketch, (-30, -80, 0))
    core.add_segment(sketch, 0, 1)
    loose = core.add_point(sketch, (20, 20, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        # A window box over the inside end only does not select the segment or
        # its endpoint; the loose point in the box still selects.
        drag(panel, (-40, 40, 0), (40, -40, 0))
        assert panel.selected_segments == [], panel.selected_segments
        assert panel.selected_points == [loose], panel.selected_points

        # A crossing box selects the segment; its endpoint still stays out of
        # the pointed selection.
        drag(panel, (40, -40, 0), (-40, 40, 0))
        assert panel.selected_segments == [0], panel.selected_segments
        assert panel.selected_points == [loose], panel.selected_points

        # ``click`` sends only the press.  The next press on geometry starts a
        # move, not a stale box.
        click(panel, (-40, 40, 0))
        assert panel._box_select is not None, panel._box_select
        press(panel, (20, 20, 0))
        move_to(panel, (20, 20, 0))
        move_to(panel, (30, 20, 0))
        release(panel, (30, 20, 0))
        moved = tuple(sketch.Points[loose])
        assert abs(moved[0] - 30.0) < 1e-6, moved
        assert abs(moved[1] - 20.0) < 1e-6, moved
        assert panel._box_select is None, panel._box_select
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_selection_box_can_add_and_be_cancelled():
    """Ctrl+drag adds; Escape cancels; a plain empty click still clears."""
    document = App.newDocument("panel_box_cancel")
    sketch = core.create(document)
    inside = core.add_point(sketch, (20, 20, 0))
    existing = core.add_point(sketch, (60, 20, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(points=[existing])
        info = press(panel, (-40, 40, 0), ctrl=True)
        assert info.handled
        move_to(panel, (-40, 40, 0))
        move_to(panel, (40, -40, 0))
        assert panel._selection_box is not None
        release(panel, (40, -40, 0))
        assert panel.selected_points == sorted([existing, inside]), panel.selected_points

        # Escape during an additive box keeps the selection as it was.
        panel._select(points=[existing])
        press(panel, (-40, 40, 0), ctrl=True)
        move_to(panel, (40, -40, 0))
        assert panel._selection_box is not None
        panel._on_key({"Key": "ESCAPE", "State": "DOWN"})
        assert panel._box_select is None, panel._box_select
        assert panel._selection_box is None, panel._selection_box
        assert panel.selected_points == [existing], panel.selected_points

        # A plain press and release on empty space clears, and selects nothing.
        panel._select(points=[existing])
        press(panel, (-40, 40, 0))
        assert panel.selected_points == [], panel.selected_points
        release(panel, (-40, 40, 0))
        assert panel._box_select is None
        assert panel.selected_points == [], panel.selected_points
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_view_draws_the_selection_box_in_both_modes():
    """The box is drawn blue for contained and green dashed for crossing."""
    from freecad.Sketch3D import viewprovider

    document = App.newDocument("panel_selection_box_nodes")
    sketch = core.create(document)
    view_object = FakeViewObject(sketch)
    proxy = viewprovider.ViewProviderSketch(view_object)
    proxy.attach(view_object)
    try:
        proxy.set_selection_box((260, 260, 340, 340, False))
        assert proxy.nodes.selection_box_root.getNumChildren() == 1
        colours = scene_colours(proxy.nodes.selection_box_root)
        assert any(
            close_to(colour, nodes.COLORS["selection_window"]) for colour in colours
        ), colours
        corners = scene_coordinates(proxy.nodes.selection_box_root)
        assert any(
            abs(point[0] + 40.0) < 1e-6 and abs(point[1] - 40.0) < 1e-6
            for point in corners
        ), corners
        assert any(
            abs(point[0] - 40.0) < 1e-6 and abs(point[1] + 40.0) < 1e-6
            for point in corners
        ), corners

        proxy.set_selection_box((260, 260, 340, 340, True))
        colours = scene_colours(proxy.nodes.selection_box_root)
        assert any(
            close_to(colour, nodes.COLORS["selection_crossing"]) for colour in colours
        ), colours
        assert not any(
            close_to(colour, nodes.COLORS["selection_window"]) for colour in colours
        ), colours

        proxy.set_selection_box(None)
        assert proxy.nodes.selection_box_root.getNumChildren() == 0
    finally:
        proxy.detach()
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
    # The light, the two depth states and the seven sketch layers.
    assert proxy.nodes.root.getNumChildren() == 10, proxy.nodes.root.getNumChildren()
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
    original = taskpanel._prompt_quantity

    def stub(*args, **kwargs):
        asked["initial"] = args[3]
        return 60.0, True

    try:
        panel.selected_segments = [0, 1]
        taskpanel._prompt_quantity = staticmethod(stub)
        try:
            panel._apply_constraint("Angle")
        finally:
            taskpanel._prompt_quantity = original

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
        taskpanel._prompt_quantity = staticmethod(stub)
        try:
            panel._apply_constraint("Angle")
        finally:
            taskpanel._prompt_quantity = original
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
        taskpanel._prompt_quantity = staticmethod(
            lambda *args, **kwargs: (120.0, True)
        )
        try:
            panel._apply_constraint("Angle")
        finally:
            taskpanel._prompt_quantity = original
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
    original = taskpanel._prompt_quantity
    taskpanel._prompt_quantity = staticmethod(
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
        taskpanel._prompt_quantity = original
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


def test_the_symmetric_button_mirrors_two_points_about_an_origin_axis():
    """Pick two points and an axis: the points mirror across that axis."""
    document = App.newDocument("panel_symmetric_axis")
    sketch = core.create(document)
    x_first = core.add_point(sketch, (-20, -20, 0))
    x_second = core.add_point(sketch, (-15, -40, 0))
    y_first = core.add_point(sketch, (20, 25, 0))
    y_second = core.add_point(sketch, (35, 15, 0))
    z_first = core.add_point(sketch, (25, -25, 0))
    z_second = core.add_point(sketch, (40, -15, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        click(panel, (-20, -20, 0))
        click(panel, (-15, -40, 0), ctrl=True)
        click(panel, (80, 0, 0), ctrl=True)  # the X axis
        assert panel.selected_points == [x_first, x_second], panel.selected_points
        assert panel.selected_axis == 0, panel.selected_axis

        panel._apply_constraint("Symmetric")
        constraint = core.constraints_of(sketch)[0]
        assert constraint["type"] == "SymmetricAxis", constraint
        assert constraint["refs"] == [x_first, x_second], constraint
        assert constraint["axis"] == 0, constraint
        assert (
            panel.constraint_list.item(0).text()
            == "Symmetric P1, P2 about the X axis"
        ), panel.constraint_list.item(0).text()
        assert "mirrored about the axis" in panel.status.text(), panel.status.text()
        assert sketch.SolvedOK, sketch.SolverMessage
        assert int(sketch.DoF) == 15, sketch.DoF

        # The Y and Z axes work the same way.
        panel._select(points=[y_first, y_second], axis=1)
        panel._apply_constraint("Symmetric")
        panel._select(points=[z_first, z_second], axis=2)
        panel._apply_constraint("Symmetric")
        rows = core.constraints_of(sketch)
        assert [row["type"] for row in rows] == ["SymmetricAxis"] * 3, rows
        assert [row["axis"] for row in rows] == [0, 1, 2], rows
        texts = [
            panel.constraint_list.item(index).text()
            for index in range(panel.constraint_list.count())
        ]
        assert "Symmetric P3, P4 about the Y axis" in texts, texts
        assert "Symmetric P5, P6 about the Z axis" in texts, texts
        assert sketch.SolvedOK, sketch.SolverMessage
        assert int(sketch.DoF) == 9, sketch.DoF

        # The midpoint of each pair is on its axis and the chord is square to
        # it, in all three axes.
        points = [tuple(point) for point in sketch.Points]
        origin = tuple(sketch.PlaneOrigin)
        pairs = (
            (x_first, x_second),
            (y_first, y_second),
            (z_first, z_second),
        )
        for axis, (first, second) in enumerate(pairs):
            for index in range(3):
                if index == axis:
                    assert abs(points[first][index] - points[second][index]) < 1e-6, (
                        axis,
                        points,
                    )
                else:
                    assert abs(
                        (points[first][index] + points[second][index]) / 2.0
                        - origin[index]
                    ) < 1e-6, (axis, points)

        # The same pair the other way round, about the same axis, is refused.
        panel._select(points=[x_second, x_first], axis=0)
        panel._apply_constraint("Symmetric")
        assert len(core.constraints_of(sketch)) == 3, core.constraints_of(sketch)
        assert "already mirrored" in panel.status.text(), panel.status.text()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_symmetric_button_refuses_bad_axis_selections():
    document = App.newDocument("panel_symmetric_axis_refuse")
    sketch = core.create(document)
    on_axis = core.add_point(sketch, (20, 0, 0))
    off_axis = core.add_point(sketch, (10, 10, 0))
    other = core.add_point(sketch, (-10, 20, 0))
    seg_start = core.add_point(sketch, (0, 30, 0))
    seg_end = core.add_point(sketch, (20, 30, 0))
    segment = core.add_segment(sketch, seg_start, seg_end)
    circle_centre = core.add_point(sketch, (0, 60, 0))
    circle_rim = core.add_point(sketch, (10, 60, 0))
    core.add_circle(sketch, circle_centre, circle_rim, (0, 0, 1))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        # A point on the axis is its own mirror, so the pair cannot be one.
        panel._select(points=[on_axis, off_axis], axis=0)
        panel._apply_constraint("Symmetric")
        assert "own mirror" in panel.status.text(), panel.status.text()
        assert core.constraints_of(sketch) == [], core.constraints_of(sketch)

        # The origin lies on every axis, so it cannot be one of the pair.
        panel._select(points=[off_axis], origin=True, axis=0)
        panel._apply_constraint("Symmetric")
        assert "own mirror" in panel.status.text(), panel.status.text()
        assert core.constraints_of(sketch) == [], core.constraints_of(sketch)

        # Three points plus an axis is ambiguous and must not fall back to
        # the three-point form.
        panel._select(points=[off_axis, other, on_axis], axis=0)
        panel._apply_constraint("Symmetric")
        assert "takes exactly two points" in panel.status.text(), panel.status.text()
        assert core.constraints_of(sketch) == [], core.constraints_of(sketch)

        # One point plus an axis is not enough.
        panel._select(points=[off_axis], axis=0)
        panel._apply_constraint("Symmetric")
        assert "takes exactly two points" in panel.status.text(), panel.status.text()
        assert core.constraints_of(sketch) == [], core.constraints_of(sketch)

        # A segment or a circle with an axis is refused with a clear message.
        panel._select(segments=[segment], axis=0)
        panel._apply_constraint("Symmetric")
        assert "Clear the segments" in panel.status.text(), panel.status.text()
        assert core.constraints_of(sketch) == [], core.constraints_of(sketch)

        panel._select(circles=[0], axis=0)
        panel._apply_constraint("Symmetric")
        assert "Clear the arcs and circles" in panel.status.text(), panel.status.text()
        assert core.constraints_of(sketch) == [], core.constraints_of(sketch)
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_constraint_commands_are_wired_by_label():
    """A toolbar command's label reaches the constraint it names."""
    from freecad.Sketch3D import commands

    document = App.newDocument("panel_button_labels")
    sketch = core.create(document)
    first = core.add_point(sketch, (-20, 0, 0))
    second = core.add_point(sketch, (20, 0, 0))
    third = core.add_point(sketch, (0, 10, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original_panel = taskpanel._open_panel
    taskpanel._open_panel = panel
    original = taskpanel._prompt_quantity
    try:
        by_label = {
            _GUI._commands[name].GetResources()["MenuText"]: _GUI._commands[name]
            for name in commands.CONSTRAINT_COMMANDS.values()
        }
        assert by_label["Distance/Length"].kind == "Distance"
        assert by_label["Distance XY"].kind == "PlaneDistanceXY"
        assert by_label["Distance from sketch plane"].kind == "OnPlane"

        panel._select(points=[first, second, third])
        by_label["Symmetric"].Activated()
        constraint = core.constraints_of(sketch)[0]
        assert constraint["type"] == "Symmetric", constraint
        assert constraint["refs"] == [first, second, third], constraint

        panel._select(points=[first])
        taskpanel._prompt_quantity = staticmethod(
            lambda *args, **kwargs: (5.0, True)
        )
        by_label["Distance XY"].Activated()
        added = core.constraints_of(sketch)[-1]
        assert added["type"] == "PlaneDistanceXY", added
        assert added["value"] == 5.0, added

        # The sketch plane is the fourth plane the panel measures from.
        panel._select(points=[third])
        by_label["Distance from sketch plane"].Activated()
        added = core.constraints_of(sketch)[-1]
        assert added["type"] == "OnPlane", added
        assert added["value"] == 5.0, added
    finally:
        taskpanel._prompt_quantity = original
        panel.reject()
        taskpanel._open_panel = original_panel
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
    original = taskpanel._prompt_quantity
    asked = []
    try:
        panel.selected_segments = [0, 1]
        taskpanel._prompt_quantity = staticmethod(
            lambda *args, **kwargs: asked.append(args) or (30.0, True)
        )
        try:
            panel._apply_constraint("Angle")
        finally:
            taskpanel._prompt_quantity = original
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
    original = taskpanel._prompt_quantity
    taskpanel._prompt_quantity = staticmethod(lambda *args, **kwargs: (12.0, True))
    try:
        panel._apply_constraint("PlaneDistanceYZ")
    finally:
        taskpanel._prompt_quantity = original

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
    from freecad.Sketch3D import commands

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
            _GUI._commands[name].GetResources()["MenuText"]
            for name in commands.POINT_CONSTRAINT_COMMANDS.values()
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
        original = taskpanel._prompt_quantity

        def apply(value):
            def respond(*args, **kwargs):
                asked.append((args[1], args[3]))
                return (value, True)

            taskpanel._prompt_quantity = staticmethod(respond)
            try:
                panel._apply_constraint("OnPlane")
            finally:
                taskpanel._prompt_quantity = original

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
            original = taskpanel._prompt_quantity
            taskpanel._prompt_quantity = answer(value)
            try:
                panel._apply_constraint("PlaneDistanceXY")
            finally:
                taskpanel._prompt_quantity = original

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
        original = taskpanel._prompt_quantity
        taskpanel._prompt_quantity = staticmethod(
            lambda *args, **kwargs: (0.0, True)
        )
        try:
            panel._apply_constraint("PlaneDistanceXY")
        finally:
            taskpanel._prompt_quantity = original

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
        original = taskpanel._prompt_quantity
        taskpanel._prompt_quantity = staticmethod(
            lambda *args, **kwargs: (0.0, True)
        )
        try:
            panel._apply_constraint("PlaneDistanceXY")
        finally:
            taskpanel._prompt_quantity = original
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
        original = taskpanel._prompt_quantity
        taskpanel._prompt_quantity = staticmethod(
            lambda *args, **kwargs: (3.0, True)
        )
        try:
            panel._apply_constraint("PlaneDistanceXY")
        finally:
            taskpanel._prompt_quantity = original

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
        original = taskpanel._prompt_quantity
        taskpanel._prompt_quantity = staticmethod(
            lambda *args, **kwargs: (3.0, True)
        )
        try:
            panel.edit_button.click()
        finally:
            taskpanel._prompt_quantity = original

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
        original = taskpanel._prompt_quantity
        taskpanel._prompt_quantity = staticmethod(
            lambda *args, **kwargs: (4.0, True)
        )
        try:
            panel._apply_constraint("PlaneDistanceXY")
        finally:
            taskpanel._prompt_quantity = original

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
        original = taskpanel._prompt_quantity

        def answer(*args, **kwargs):
            asked.append(args[3])
            return (0.0, False)

        taskpanel._prompt_quantity = staticmethod(answer)
        try:
            panel._apply_constraint("PlaneDistanceXY")
        finally:
            taskpanel._prompt_quantity = original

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
        panel._construction_clicked()
        assert panel.construction_mode
        assert "New points, segments, arcs and circles" in panel.status.text(), (
            panel.status.text()
        )
        assert core.construction(sketch, "Segment") == [False, False]
        panel._construction_clicked()
        assert not panel.construction_mode

        # The origin has no construction state: the press says so, and leaves
        # the drawing mode alone.
        panel._select(origin=True)
        panel._construction_clicked()
        assert not panel.construction_mode
        assert "origin" in panel.status.text(), panel.status.text()

        panel._select(segments=[0])
        panel._construction_clicked()
        assert core.construction(sketch, "Segment") == [True, False]
        assert (
            "1 element(s) are now construction geometry." in panel.status.text()
        ), panel.status.text()
        assert "construction" in panel.selection_label.text(), (
            panel.selection_label.text()
        )

        # A mixed selection all becomes construction, then all ordinary again.
        panel._select(segments=[0, 1], points=[2])
        panel._construction_clicked()
        assert core.construction(sketch, "Segment") == [True, True]
        assert core.construction(sketch, "Point") == [False, False, True]
        assert "3 element(s) are now construction" in panel.status.text(), (
            panel.status.text()
        )
        panel._construction_clicked()
        assert core.construction(sketch, "Segment") == [False, False]
        assert core.construction(sketch, "Point") == [False, False, False]
        assert "ordinary geometry" in panel.status.text(), panel.status.text()

        # Each press is a single undo step.
        panel._select(segments=[1])
        panel._construction_clicked()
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
        panel._construction_clicked()
        assert panel.construction_mode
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
        panel._construction_clicked()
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
        panel._construction_clicked()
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
        panel._construction_clicked()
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
        original = taskpanel._prompt_quantity
        taskpanel._prompt_quantity = staticmethod(
            lambda *args, **kwargs: (20.0, True)
        )
        try:
            panel._apply_constraint("Distance")
        finally:
            taskpanel._prompt_quantity = original
        length = (
            App.Vector(*sketch.Points[0]) - App.Vector(*sketch.Points[1])
        ).Length
        assert abs(length - 20.0) < 1e-6, length
        assert len(sketch.Shape.Edges) == 1, sketch.Shape.Edges
        assert core.construction(sketch, "Segment") == [True, False]
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_distance_length_command_measures_a_segment():
    """The Distance/Length button dimensions a selected line by its length."""
    from freecad.Sketch3D import commands

    document = App.newDocument("panel_segment_distance")
    sketch = core.create(document)
    start = core.add_point(sketch, (0, 0, 0))
    end = core.add_point(sketch, (10, 0, 0))
    index = core.add_segment(sketch, start, end)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original_panel = taskpanel._open_panel
    original = taskpanel._prompt_quantity
    taskpanel._open_panel = panel
    try:
        # The button says it measures a length as well as a distance.
        buttons = {
            _GUI._commands[name].GetResources()["MenuText"]: _GUI._commands[name]
            for name in commands.POINT_CONSTRAINT_COMMANDS.values()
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

        taskpanel._prompt_quantity = staticmethod(answer)
        buttons["Distance/Length"].Activated()
        assert asked == [("Length", "Length of the selected segment:")], asked

        constraint = core.constraints_of(sketch)[-1]
        assert constraint["type"] == "Distance", constraint
        assert sorted(constraint["refs"]) == [start, end], constraint
        assert constraint["value"] == 17.0, constraint
        length = (
            App.Vector(*sketch.Points[end]) - App.Vector(*sketch.Points[start])
        ).Length
        assert abs(length - 17.0) < 1e-6, length

        # A wrong selection names the button that was pressed, not the stored type.
        panel._select()
        panel._apply_constraint("Distance")
        assert "Distance/Length" in panel.status.text(), panel.status.text()
    finally:
        taskpanel._prompt_quantity = original
        panel.reject()
        taskpanel._open_panel = original_panel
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

    original = taskpanel._prompt_quantity
    taskpanel._prompt_quantity = staticmethod(answer)
    try:
        panel.edit_button.click()
    finally:
        taskpanel._prompt_quantity = original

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
    original = taskpanel._prompt_quantity
    taskpanel._prompt_quantity = staticmethod(lambda *args, **kwargs: (12.5, True))
    try:
        panel.constraint_list.itemDoubleClicked.emit(panel.constraint_list.item(index))
    finally:
        taskpanel._prompt_quantity = original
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
    original = taskpanel._prompt_quantity
    taskpanel._prompt_quantity = staticmethod(answer)
    try:
        panel._ask_value("PlaneDistanceXY", -4.0, "Edit Distance XY")
    finally:
        taskpanel._prompt_quantity = original
    assert asked == [("Edit Distance XY", -4.0, -1e9, 1e9)], asked

    panel.reject()
    App.closeDocument(document.Name)


def _click_constraint_row(view, row, modifier=None):
    """Click a constraint row in the list with the given keyboard modifier."""
    view.scrollToItem(view.item(row))
    _app.processEvents()
    rect = view.visualItemRect(view.item(row))
    if modifier is None:
        modifier = QtCore.Qt.KeyboardModifier.NoModifier
    QtTest.QTest.mouseClick(
        view.viewport(),
        QtCore.Qt.MouseButton.LeftButton,
        modifier,
        rect.center(),
    )
    # A synthetic click with a modifier leaves Qt's keyboard state holding
    # that key; release it so later tests see no held Shift or Ctrl.
    if modifier & QtCore.Qt.KeyboardModifier.ControlModifier:
        QtTest.QTest.keyRelease(
            view.viewport(),
            QtCore.Qt.Key.Key_Control,
            QtCore.Qt.KeyboardModifier.NoModifier,
        )
    if modifier & QtCore.Qt.KeyboardModifier.ShiftModifier:
        QtTest.QTest.keyRelease(
            view.viewport(),
            QtCore.Qt.Key.Key_Shift,
            QtCore.Qt.KeyboardModifier.NoModifier,
        )
    _app.processEvents()


def test_constraint_list_allows_ctrl_and_shift_multi_selection():
    """Ctrl+click and Shift+click pick several constraints; Remove takes all."""
    document = App.newDocument("panel_constraint_multi_select")
    document.UndoMode = 1
    sketch = core.create(document)
    points = []
    for index in range(4):
        point = core.add_point(sketch, (10.0 * index, 0.0, 0.0))
        points.append(point)
        core.add_constraint(
            sketch,
            {
                "type": "Lock",
                "refs": [point],
                "value": list(sketch.Points[point]),
            },
        )
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        view = panel.constraint_list
        assert view.selectionMode() == (
            QtWidgets.QAbstractItemView.SelectionMode.ExtendedSelection
        )
        assert view.count() == 4, view.count()

        def selected_rows():
            return sorted(view.row(item) for item in view.selectedItems())

        _click_constraint_row(view, 1)
        assert selected_rows() == [1], selected_rows()
        _click_constraint_row(view, 3, QtCore.Qt.KeyboardModifier.ControlModifier)
        assert selected_rows() == [1, 3], selected_rows()
        # Ctrl+click on a selected row takes it out again.
        _click_constraint_row(view, 3, QtCore.Qt.KeyboardModifier.ControlModifier)
        assert selected_rows() == [1], selected_rows()
        # A plain click sets the starting row, then Shift+click selects the
        # whole range from that row to the clicked row.
        _click_constraint_row(view, 1)
        _click_constraint_row(view, 3, QtCore.Qt.KeyboardModifier.ShiftModifier)
        assert selected_rows() == [1, 2, 3], selected_rows()

        # A panel refresh, such as Solve, keeps the multi-row selection.
        panel.solve_button.click()
        assert selected_rows() == [1, 2, 3], selected_rows()

        # Edit and Rename work on one row, so they refuse a multi-row pick.
        panel._edit_constraint()
        assert "one constraint" in panel.status.text().lower(), panel.status.text()
        panel._rename_constraint()
        assert "one constraint" in panel.status.text().lower(), panel.status.text()
        assert len(core.constraints_of(sketch)) == 4

        # Ctrl+click turns the selected rows off one by one.  With no row
        # visibly selected, Remove, Edit and Rename must leave the constraints
        # alone even though the current row still points at the last one.
        for row in (1, 2, 3):
            _click_constraint_row(
                view, row, QtCore.Qt.KeyboardModifier.ControlModifier
            )
        assert selected_rows() == [], selected_rows()
        assert view.currentRow() == 3, view.currentRow()
        undo_before = document.UndoCount
        panel.remove_button.click()
        assert len(core.constraints_of(sketch)) == 4, core.constraints_of(sketch)
        assert document.UndoCount == undo_before, (document.UndoCount, undo_before)
        assert "Select a constraint" in panel.status.text(), panel.status.text()
        panel._edit_constraint()
        assert "Select a constraint" in panel.status.text(), panel.status.text()
        panel._rename_constraint()
        assert "Select a constraint" in panel.status.text(), panel.status.text()
        assert len(core.constraints_of(sketch)) == 4, core.constraints_of(sketch)

        # Select rows 1 to 3 again, then remove them all in one undo.
        _click_constraint_row(view, 1)
        _click_constraint_row(view, 3, QtCore.Qt.KeyboardModifier.ShiftModifier)
        assert selected_rows() == [1, 2, 3], selected_rows()
        undo_before = document.UndoCount
        panel.remove_button.click()
        constraints = core.constraints_of(sketch)
        assert len(constraints) == 1, constraints
        assert constraints[0]["refs"] == [points[0]], constraints[0]
        assert panel.constraint_list.count() == 1
        assert "Removed 3 constraints" in panel.status.text(), panel.status.text()
        assert document.UndoCount == undo_before + 1, (
            document.UndoCount,
            undo_before,
        )
        document.undo()
        assert len(core.constraints_of(sketch)) == 4, core.constraints_of(sketch)
        panel._follow_document()
        assert panel.constraint_list.count() == 4, panel.constraint_list.count()
    finally:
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

    original = taskpanel._prompt_quantity
    taskpanel._prompt_quantity = staticmethod(lambda *args, **kwargs: (40.0, True))
    try:
        panel.edit_button.click()
    finally:
        taskpanel._prompt_quantity = original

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

    original = taskpanel._prompt_quantity
    taskpanel._prompt_quantity = staticmethod(answer)
    try:
        panel.edit_button.click()
    finally:
        taskpanel._prompt_quantity = original

    assert asked == [
        ("Edit Angle", "Angle between the two segments:", 90.0, 180.0)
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

    original = taskpanel._prompt_quantity
    taskpanel._prompt_quantity = staticmethod(lambda *args, **kwargs: (30.0, True))
    try:
        panel.edit_button.click()
    finally:
        taskpanel._prompt_quantity = original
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
    """Fixed geometry is green point by point, and all of it when nothing is free."""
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

    # Freeing one point takes its green back, and the line too; the point that
    # is still locked stays green.
    core.remove_constraint(sketch, 1)
    core.solve(sketch, recompute=True)
    assert not sketch.FullyConstrained
    proxy.updateData(sketch, "Constraints")
    colours = scene_colours(proxy.nodes.geometry_root)
    assert len(colours) == 3, colours
    assert close_to(colours[0], scene_nodes.COLORS["line"]), colours
    assert close_to(colours[1], scene_nodes.COLORS["point"]), colours
    assert close_to(colours[2], scene_nodes.CONSTRAINED_COLOR), colours

    # Leave the shared fake view as this test found it.
    proxy.detach()
    App.closeDocument(document.Name)


def test_the_view_marks_fixed_construction_geometry():
    """Fixed construction edges stay blue and dashed; their points get green rings."""
    from freecad.Sketch3D import nodes as scene_nodes
    from freecad.Sketch3D import viewprovider

    document = App.newDocument("panel_fixed_construction_view")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (40, 0, 0))
    third = core.add_point(sketch, (0, 40, 0))
    core.add_point(sketch, (60, 40, 0))  # free, so the sketch is not fully fixed
    core.add_segment(sketch, first, second)
    core.add_segment(sketch, first, third)
    core.toggle_construction(sketch, segments=[1], points=[third])
    for index in (first, second, third):
        core.add_constraint(
            sketch,
            {
                "type": "Lock",
                "refs": [index],
                "value": [float(c) for c in sketch.Points[index]],
            },
        )
    core.solve(sketch, recompute=True)
    assert not sketch.FullyConstrained

    view_object = FakeViewObject(sketch)
    proxy = viewprovider.ViewProviderSketch(view_object)
    proxy.attach(view_object)
    proxy.set_editing(True)  # the panel is open, so construction is drawn
    proxy.refresh()
    colours = scene_colours(proxy.nodes.geometry_root)
    # Fixed profile line, blue dashed construction line with no green line
    # along it, mobile profile point, fixed profile points, green ring behind
    # the fixed construction point, and the blue construction point on top.
    assert len(colours) == 6, colours
    assert close_to(colours[0], scene_nodes.CONSTRAINED_COLOR), colours
    assert close_to(colours[1], scene_nodes.CONSTRUCTION_COLOR), colours
    assert close_to(colours[2], scene_nodes.COLORS["point"]), colours
    assert close_to(colours[3], scene_nodes.CONSTRAINED_COLOR), colours
    assert close_to(colours[4], scene_nodes.CONSTRAINED_COLOR), colours
    assert close_to(colours[5], scene_nodes.CONSTRUCTION_COLOR), colours

    # Freeing the construction point takes the green ring off that point; the
    # construction line and the point keep their blue, and no green line is
    # left behind.
    core.remove_constraint(sketch, 2)
    core.solve(sketch, recompute=True)
    assert not sketch.FullyConstrained
    proxy.updateData(sketch, "Constraints")
    colours = scene_colours(proxy.nodes.geometry_root)
    assert len(colours) == 5, colours
    assert close_to(colours[0], scene_nodes.CONSTRAINED_COLOR), colours
    assert close_to(colours[1], scene_nodes.CONSTRUCTION_COLOR), colours
    assert close_to(colours[2], scene_nodes.COLORS["point"]), colours
    assert close_to(colours[3], scene_nodes.CONSTRAINED_COLOR), colours
    assert close_to(colours[4], scene_nodes.CONSTRUCTION_COLOR), colours

    proxy.detach()
    App.closeDocument(document.Name)


def test_the_view_keeps_its_fixed_colours_between_point_moves():
    """A drag repaint reuses the fixed marks; outside a drag they follow the points."""
    from freecad.Sketch3D import viewprovider

    document = App.newDocument("panel_fixed_view_cache")
    sketch = core.create(document)
    held = core.add_point(sketch, (0, 0, 0))
    loose = core.add_point(sketch, (20, 0, 0))
    core.add_constraint(
        sketch, {"type": "Lock", "refs": [held], "value": [0.0, 0.0, 0.0]}
    )
    core.solve(sketch, recompute=True)

    original = core.fixed_elements
    calls = []

    def counted(obj):
        calls.append(obj.Name)
        return original(obj)

    core.fixed_elements = counted
    proxy = None
    try:
        view_object = FakeViewObject(sketch)
        proxy = viewprovider.ViewProviderSketch(view_object)
        proxy.attach(view_object)
        assert len(calls) == 1, calls
        proxy.refresh()
        assert len(calls) == 1, calls

        # Inside a drag the constraints do not change, so the fixed answer
        # measured at the press is reused for every repaint.
        proxy.set_moving(True)
        core.set_point(sketch, loose, (30, 10, 0))
        proxy.refresh()
        assert len(calls) == 1, calls

        # At the end of the drag the marks are measured at the final positions.
        proxy.set_moving(False)
        assert len(calls) == 2, calls

        # A new constraint changes who is fixed, so the answer is measured again.
        core.add_constraint(
            sketch, {"type": "Distance", "refs": [held, loose], "value": 25.0}
        )
        core.solve(sketch, recompute=True)
        proxy.refresh()
        assert len(calls) == 3, calls
    finally:
        core.fixed_elements = original
        if proxy is not None:
            proxy.detach()
        App.closeDocument(document.Name)


def test_a_moving_refresh_reuses_the_drag_structure():
    """A drag repaint keeps topology and fixed marks, and still draws highlights."""
    from freecad.Sketch3D import viewprovider

    document = App.newDocument("panel_moving_structure")
    sketch = core.create(document)
    held = core.add_point(sketch, (0, 0, 0))
    loose = core.add_point(sketch, (20, 0, 0))
    pinned = core.add_point(sketch, (0, 20, 0))
    core.add_segment(sketch, held, loose)
    core.group_elements(sketch, points=[held, loose])
    core.add_constraint(
        sketch, {"type": "Lock", "refs": [pinned], "value": [0.0, 20.0, 0.0]}
    )
    core.solve(sketch, recompute=True)

    original_key = core.mobility_key
    original_group = core.group_membership
    key_calls = []
    group_calls = []

    def counted_key(obj):
        key_calls.append(obj.Name)
        return original_key(obj)

    def counted_group(*args, **kwargs):
        group_calls.append(args[1] if len(args) > 1 else kwargs.get("kind"))
        return original_group(*args, **kwargs)

    proxy = None
    try:
        view_object = FakeViewObject(sketch)
        proxy = viewprovider.ViewProviderSketch(view_object)
        proxy.attach(view_object)
        proxy.set_selection([loose], [0])
        proxy.set_moving(True)
        core.mobility_key = counted_key
        core.group_membership = counted_group
        proxy.refresh_moving()
        assert key_calls == [], key_calls
        assert len(group_calls) > 0, group_calls

        # A property change during the drag must not cause an extra refresh.
        refresh_calls = []
        original_refresh = proxy.refresh

        def counted_refresh():
            refresh_calls.append(1)
            return original_refresh()

        proxy.refresh = counted_refresh
        try:
            proxy.updateData(sketch, "Points")
            proxy.updateData(sketch, "Constraints")
            assert refresh_calls == [], refresh_calls
        finally:
            proxy.refresh = original_refresh

        # Moving the point may read its group to translate it as one; the
        # refreshes after that must not read topology or fixed marks again.
        core.set_point(sketch, loose, (25, 5, 0))
        first_keys = len(key_calls)
        first_groups = len(group_calls)
        proxy.set_selection_moving([loose], [0])
        proxy.refresh_moving()
        assert len(key_calls) == first_keys, key_calls
        assert len(group_calls) == first_groups, group_calls
        highlights = scene_coordinates(proxy.nodes.highlight_root)
        assert any(
            abs(point[0] - 25.0) < 1e-6 and abs(point[1] - 5.0) < 1e-6
            for point in highlights
        ), highlights

        core.mobility_key = original_key
        core.group_membership = original_group
        proxy.set_moving(False)
    finally:
        core.mobility_key = original_key
        core.group_membership = original_group
        if proxy is not None:
            proxy.detach()
        App.closeDocument(document.Name)


def test_a_panel_drag_repaints_through_the_moving_path():
    """A live panel drag uses one moving refresh and ends with a full view."""
    from freecad.Sketch3D import viewprovider

    document = App.newDocument("panel_moving_path")
    sketch = core.create(document)
    points = []
    for step in range(4):
        angle = 2.0 * math.pi * step / 4.0
        points.append(
            core.add_point(sketch, (10.0 * math.cos(angle), 10.0 * math.sin(angle), 0.0))
        )
    for step in range(4):
        core.add_segment(sketch, points[step], points[(step + 1) % 4])
    core.group_elements(sketch, points=points)
    locked = sketch.Points[points[0]]
    core.add_constraint(
        sketch,
        {"type": "Lock", "refs": [points[0]], "value": [locked.x, locked.y, locked.z]},
    )
    core.solve(sketch, recompute=True)

    original_view = _GUI.ActiveDocument.ActiveView
    _GUI.ActiveDocument.ActiveView = _VIEW
    view_object = FakeViewObject(sketch)
    proxy = viewprovider.ViewProviderSketch(view_object)
    proxy.attach(view_object)
    moving_calls = []
    original_moving = proxy.set_selection_moving

    def counted_moving(*args, **kwargs):
        moving_calls.append(1)
        return original_moving(*args, **kwargs)

    proxy.set_selection_moving = counted_moving
    panel = taskpanel.SketchTaskPanel(sketch)
    panel._view_proxy = lambda: proxy
    panel.open()
    try:
        start = tuple(float(c) for c in sketch.Points[points[2]])
        end = (start[0] + 15.0, start[1] + 10.0, 0.0)
        press(panel, start)
        assert panel._drag is not None, "the group drag did not start"
        panel._drag["solve_wait"] = 0.0
        move_to(panel, end)
        assert moving_calls, "the live move did not use the moving refresh"
        assert proxy._moving is True, "the view must stay in moving mode during the drag"
        release(panel, end)
        assert panel._drag is None
        assert proxy._moving is False, "the release must leave moving mode"
        assert proxy._moving_cache is None, "the drag structure cache must be cleared"
    finally:
        panel.reject()
        proxy.detach()
        _GUI.ActiveDocument.ActiveView = original_view
        App.closeDocument(document.Name)


def test_the_view_rechecks_fixed_marks_when_a_point_moves_outside_a_drag():
    """A move into a pose where the rows lose rank takes the green mark back."""
    from freecad.Sketch3D import nodes as scene_nodes
    from freecad.Sketch3D import viewprovider

    document = App.newDocument("panel_fixed_view_move")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (10, 0, 0))
    held = core.add_point(sketch, (5, 5, 0))
    core.add_constraint(
        sketch, {"type": "Lock", "refs": [first], "value": [0.0, 0.0, 0.0]}
    )
    core.add_constraint(
        sketch, {"type": "Lock", "refs": [second], "value": [10.0, 0.0, 0.0]}
    )
    reach = math.sqrt(50.0)
    core.add_constraint(
        sketch, {"type": "Distance", "refs": [first, held], "value": reach}
    )
    core.add_constraint(
        sketch, {"type": "Distance", "refs": [second, held], "value": reach}
    )
    core.add_constraint(
        sketch, {"type": "PlaneDistanceXY", "refs": [held], "value": 0.0}
    )
    core.solve(sketch, recompute=True)
    assert core.fixed_points(sketch) == {first, second, held}, core.fixed_points(sketch)

    view_object = FakeViewObject(sketch)
    proxy = viewprovider.ViewProviderSketch(view_object)
    proxy.attach(view_object)
    proxy.refresh()
    colours = scene_colours(proxy.nodes.geometry_root)
    assert len(colours) == 1, colours
    assert close_to(colours[0], scene_nodes.CONSTRAINED_COLOR), colours

    # Move the point onto the line of the two locked points, as the coordinate
    # fields do: the two distance rows now pull along the same line, so the
    # point is no longer held in every direction.  The view must not keep it
    # green until some later edit.
    core.set_point(sketch, held, (5, 0, 0))
    assert core.fixed_points(sketch) == {first, second}, core.fixed_points(sketch)
    proxy.refresh()
    colours = scene_colours(proxy.nodes.geometry_root)
    assert len(colours) == 2, colours
    assert close_to(colours[0], scene_nodes.COLORS["point"]), colours
    assert close_to(colours[1], scene_nodes.CONSTRAINED_COLOR), colours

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
    original = taskpanel._prompt_quantity
    taskpanel._prompt_quantity = staticmethod(lambda *args, **kwargs: (40.0, True))
    try:
        panel._apply_constraint("Distance")
    finally:
        taskpanel._prompt_quantity = original
    assert len(core.constraints_of(sketch)) == 2, core.constraints_of(sketch)
    length = (App.Vector(*sketch.Points[end]) - App.Vector(*sketch.Points[start])).Length
    assert abs(length - 40.0) < 1e-6, length

    document.undo()
    assert len(core.constraints_of(sketch)) == 1, core.constraints_of(sketch)
    length = (App.Vector(*sketch.Points[end]) - App.Vector(*sketch.Points[start])).Length
    assert abs(length - 10.0) < 1e-6, length

    panel.reject()
    App.closeDocument(document.Name)


def _corner_tool_result(tool, selection_first, value):
    """Run Fillet or Chamfer one way and return its geometry and status."""
    from freecad.Sketch3D import commands

    label = taskpanel.CORNER_LABELS[tool]
    document = App.newDocument(
        "panel_{}_{}".format(tool, "selected" if selection_first else "active")
    )
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    along_x = core.add_point(sketch, (60, 0, 0))
    along_y = core.add_point(sketch, (0, 60, 0))
    first = core.add_segment(sketch, corner, along_x)
    second = core.add_segment(sketch, corner, along_y)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original_panel = taskpanel._open_panel
    taskpanel._open_panel = panel
    original_prompt = taskpanel._prompt_quantity
    asked = []

    def answer(*args, **kwargs):
        asked.append((args[1], args[3]))
        return value, True

    taskpanel._prompt_quantity = staticmethod(answer)
    command = _GUI._commands[commands.CORNER_COMMANDS[tool]]
    try:
        if selection_first:
            panel._select(segments=[first, second])
            command.Activated(True)
            assert panel.tool is None, panel.tool
        else:
            command.Activated(True)
            assert panel.tool == tool, panel.tool
            assert panel.instructions.text() == taskpanel._INSTRUCTIONS[tool]
            assert "first segment" in panel.status.text(), panel.status.text()
            assert asked == [], asked
            click(panel, (30, 0, 0))
            assert panel.selected_segments == [first], panel.selected_segments
            assert "second connected segment" in panel.status.text(), panel.status.text()
            click(panel, (0, 30, 0))
            assert panel.selected_segments == [first, second], panel.selected_segments
            settle_corner(panel)
            assert panel.tool is None, panel.tool
        assert len(asked) == 1, asked
        assert asked[0][0] == label, asked
        assert asked[0][1] > 0.0, asked
        assert panel.selected_segments == [], panel.selected_segments
        snapshot = (
            tuple(tuple(round(float(c), 9) for c in p) for p in sketch.Points),
            tuple(core.segments(sketch)),
            tuple(core.arcs(sketch)),
            tuple(row["type"] for row in core.constraints_of(sketch)),
            panel.status.text(),
        )
        return snapshot
    finally:
        taskpanel._prompt_quantity = original_prompt
        panel.reject()
        taskpanel._open_panel = original_panel
        App.closeDocument(document.Name)


def test_fillet_active_tool_works_tool_first_or_selection_first():
    """Pressing Fillet first and clicking the segments gives the same result."""
    selected = _corner_tool_result("fillet", True, 5.0)
    active = _corner_tool_result("fillet", False, 5.0)
    assert selected == active, (selected, active)
    points, segments, arcs, rows, status = selected
    assert len(arcs) == 1, arcs
    assert len(segments) == 2, segments
    # The default keep-corner option leaves the corner as a construction point.
    assert len(points) == 6, points
    assert rows == (
        "OnSegment",
        "OnSegment",
        "Radius",
        "Tangent",
        "Tangent",
        "ArcMid",
    ), rows
    assert "Filleted" in status, status


def test_chamfer_active_tool_works_tool_first_or_selection_first():
    """Pressing Chamfer first and clicking the segments gives the same result."""
    selected = _corner_tool_result("chamfer", True, 4.0)
    active = _corner_tool_result("chamfer", False, 4.0)
    assert selected == active, (selected, active)
    points, segments, arcs, rows, status = selected
    assert arcs == ()
    assert len(segments) == 3, segments
    # The default keep-corner option leaves the corner as a construction point.
    assert len(points) == 5, points
    assert rows == ("OnSegment", "OnSegment", "Distance", "Distance"), rows
    assert "Chamfered" in status, status


def test_the_active_corner_tool_ends_without_shaping_when_cancelled():
    """Escape, a second press or a cancelled dialog leaves the corner as is."""
    from freecad.Sketch3D import commands

    document = App.newDocument("panel_corner_cancel")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (60, 0, 0))
    core.add_point(sketch, (0, 60, 0))
    core.add_segment(sketch, corner, 1)
    core.add_segment(sketch, corner, 2)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original_panel = taskpanel._open_panel
    taskpanel._open_panel = panel
    original_prompt = taskpanel._prompt_quantity
    taskpanel._prompt_quantity = staticmethod(lambda *args, **kwargs: (0.0, False))
    fillet = _GUI._commands[commands.CORNER_COMMANDS["fillet"]]
    chamfer = _GUI._commands[commands.CORNER_COMMANDS["chamfer"]]
    try:
        fillet.Activated(True)
        click(panel, (30, 0, 0))
        panel._on_key({"Key": "ESCAPE", "State": "DOWN"})
        assert panel.tool is None, panel.tool
        assert panel.selected_segments == [0], panel.selected_segments
        assert len(core.arcs(sketch)) == 0, core.arcs(sketch)

        chamfer.Activated(True)
        assert panel.tool == "chamfer", panel.tool
        chamfer.Activated(False)
        assert panel.tool is None, panel.tool

        # The dialog is cancelled after the second click: the tool ends too
        # and the sketch keeps the corner.
        panel._select()
        fillet.Activated(True)
        click(panel, (30, 0, 0))
        click(panel, (0, 30, 0))
        settle_corner(panel)
        assert panel.tool is None, panel.tool
        assert len(core.arcs(sketch)) == 0, core.arcs(sketch)
        assert len(core.segments(sketch)) == 2, core.segments(sketch)
    finally:
        taskpanel._prompt_quantity = original_prompt
        panel.reject()
        taskpanel._open_panel = original_panel
        App.closeDocument(document.Name)


def test_the_active_corner_tool_picks_segments_near_their_endpoints():
    """Clicking near a corner picks its segment, not the corner point."""
    from freecad.Sketch3D import commands

    document = App.newDocument("panel_corner_endpoints")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (60, 0, 0))
    core.add_point(sketch, (0, 60, 0))
    core.add_segment(sketch, corner, 1)
    core.add_segment(sketch, corner, 2)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original_panel = taskpanel._open_panel
    taskpanel._open_panel = panel
    original_prompt = taskpanel._prompt_quantity
    asked = []

    def answer(*args, **kwargs):
        asked.append((args[1], args[3]))
        return 5.0, True

    taskpanel._prompt_quantity = staticmethod(answer)
    fillet = _GUI._commands[commands.CORNER_COMMANDS["fillet"]]
    try:
        fillet.Activated(True)
        click(panel, (0.5, 0, 0))  # inside the point pick radius, on segment 0
        assert panel.selected_points == [], panel.selected_points
        assert panel.selected_segments == [0], panel.selected_segments
        # The shared corner ties both segments; the unpicked one wins.
        click(panel, (0, 0, 0))
        assert panel.selected_segments == [0, 1], panel.selected_segments
        settle_corner(panel)
        assert panel.tool is None, panel.tool
        assert len(asked) == 1, asked
        assert len(core.arcs(sketch)) == 1, core.arcs(sketch)
    finally:
        taskpanel._prompt_quantity = original_prompt
        panel.reject()
        taskpanel._open_panel = original_panel
        App.closeDocument(document.Name)


def test_the_active_corner_tool_selects_with_a_box():
    """A box dragged while Fillet waits picks both segments and applies."""
    from freecad.Sketch3D import commands

    document = App.newDocument("panel_corner_box")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (40, 0, 0))
    core.add_point(sketch, (0, 40, 0))
    core.add_segment(sketch, corner, 1)
    core.add_segment(sketch, corner, 2)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original_panel = taskpanel._open_panel
    taskpanel._open_panel = panel
    original_prompt = taskpanel._prompt_quantity
    taskpanel._prompt_quantity = staticmethod(lambda *args, **kwargs: (5.0, True))
    fillet = _GUI._commands[commands.CORNER_COMMANDS["fillet"]]
    try:
        fillet.Activated(True)
        drag(panel, (45, 45, 0), (-5, -5, 0))
        assert panel.selected_segments == [0, 1], panel.selected_segments
        settle_corner(panel)
        assert panel.tool is None, panel.tool
        assert len(core.arcs(sketch)) == 1, core.arcs(sketch)
    finally:
        taskpanel._prompt_quantity = original_prompt
        panel.reject()
        taskpanel._open_panel = original_panel
        App.closeDocument(document.Name)


def test_a_segment_selected_before_the_corner_tool_counts_as_first():
    """Pressing Fillet with one segment selected keeps it for the pair."""
    from freecad.Sketch3D import commands

    document = App.newDocument("panel_corner_one_picked")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (60, 0, 0))
    core.add_point(sketch, (0, 60, 0))
    core.add_segment(sketch, corner, 1)
    core.add_segment(sketch, corner, 2)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original_panel = taskpanel._open_panel
    taskpanel._open_panel = panel
    original_prompt = taskpanel._prompt_quantity
    asked = []

    def answer(*args, **kwargs):
        asked.append(True)
        return 4.0, True

    taskpanel._prompt_quantity = staticmethod(answer)
    fillet = _GUI._commands[commands.CORNER_COMMANDS["fillet"]]
    try:
        panel._select(segments=[0])
        fillet.Activated(True)
        assert panel.tool == "fillet", panel.tool
        assert asked == [], asked
        assert "second connected segment" in panel.status.text(), panel.status.text()
        click(panel, (0, 30, 0))
        assert panel.selected_segments == [0, 1], panel.selected_segments
        settle_corner(panel)
        assert panel.tool is None, panel.tool
        assert asked == [True], asked
        assert len(core.arcs(sketch)) == 1, core.arcs(sketch)
    finally:
        taskpanel._prompt_quantity = original_prompt
        panel.reject()
        taskpanel._open_panel = original_panel
        App.closeDocument(document.Name)


def test_fillet_from_a_segment_selection():
    document = App.newDocument("panel_fillet")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    along_x = core.add_point(sketch, (10, 0, 0))
    along_y = core.add_point(sketch, (0, 10, 0))
    first = core.add_segment(sketch, corner, along_x)
    second = core.add_segment(sketch, corner, along_y)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    # Check the box off to test the corner-deleting fillet.
    panel.keep_corner_button.setChecked(False)

    # Nothing selected: the tool says what it needs instead of doing anything.
    panel._apply_fillet()
    assert "two connected segments" in panel.status.text(), panel.status.text()

    panel.selected_segments = [first, second]
    original = taskpanel._prompt_quantity
    taskpanel._prompt_quantity = staticmethod(lambda *args, **kwargs: (3.0, True))
    try:
        panel._apply_fillet()
    finally:
        taskpanel._prompt_quantity = original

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


def test_distance_dialogs_start_on_the_current_measurement():
    """Distance/Length starts on the dimension the selection has now."""
    document = App.newDocument("panel_current_distance")
    sketch = core.create(document)
    first_start = core.add_point(sketch, (0, 0, 0))
    first_end = core.add_point(sketch, (40, 0, 0))
    first = core.add_segment(sketch, first_start, first_end)
    second_start = core.add_point(sketch, (0, 20, 0))
    second_end = core.add_point(sketch, (10, 20, 0))
    second = core.add_segment(sketch, second_start, second_end)
    side_a = core.add_point(sketch, (100, 0, 0))
    side_b = core.add_point(sketch, (100, 30, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()

    asked = []
    original = taskpanel._prompt_quantity

    def answer(value):
        def stub(*args, **kwargs):
            asked.append(args[3])
            return value, True

        return stub

    try:
        # The first length starts on the measured 40.
        panel.selected_segments = [first]
        taskpanel._prompt_quantity = staticmethod(answer(12.0))
        panel._apply_constraint("Distance")
        assert asked == [40.0], asked

        # The next length starts on its own 10, not on the 12 just typed.
        panel.selected_segments = [second]
        taskpanel._prompt_quantity = staticmethod(answer(8.0))
        panel._apply_constraint("Distance")
        assert asked == [40.0, 10.0], asked

        # Two points start on their current distance too.
        panel.selected_segments = []
        panel.selected_origin = False
        panel.selected_points = [side_a, side_b]
        taskpanel._prompt_quantity = staticmethod(answer(18.0))
        panel._apply_constraint("Distance")
        assert asked == [40.0, 10.0, 30.0], asked

        # Editing a row shows the row's own value, not the current measurement.
        wanted = sorted(core.segment_points(sketch, first))
        row = next(
            index
            for index, constraint in enumerate(core.constraints_of(sketch))
            if constraint["type"] == "Distance"
            and sorted(constraint["refs"]) == wanted
        )
        panel.constraint_list.setCurrentRow(row)
        taskpanel._prompt_quantity = staticmethod(answer(11.0))
        panel._edit_constraint()
        assert asked[-1] == 12.0, asked

        # A distance is never remembered as a starting value.
        assert core.last_value("Distance") is None, core.last_value("Distance")
    finally:
        taskpanel._prompt_quantity = original
        panel.reject()
        App.closeDocument(document.Name)


def test_radius_and_diameter_dialogs_start_on_the_current_measurement():
    """Radius and Diameter start on the measured size, not a last-used one."""
    document = App.newDocument("panel_current_size")
    sketch = core.create(document)
    for x, radius in ((0.0, 5.0), (20.0, 7.0)):
        centre = core.add_point(sketch, (x, 0, 0))
        rim = core.add_point(sketch, (x + radius, 0, 0))
        core.add_circle(sketch, centre, rim, (0, 0, 1))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    asked = []
    original = taskpanel._prompt_quantity
    answers = [12.0, 8.0, 30.0, 12.0]

    def stub(*args, **kwargs):
        asked.append((args[1], args[3]))
        return answers.pop(0), True

    taskpanel._prompt_quantity = staticmethod(stub)
    try:
        panel._select(circles=[0])
        panel._apply_constraint("Radius")
        assert asked[-1][0] == "Radius" and abs(asked[-1][1] - 5.0) < 1e-9, asked

        # The next radius starts on its own 7, not on the 12 just typed.
        panel._select(circles=[1])
        panel._apply_constraint("Radius")
        assert asked[-1][0] == "Radius" and abs(asked[-1][1] - 7.0) < 1e-9, asked

        # A diameter starts on twice the measured radius, not a last value.
        panel._select(circles=[0])
        panel._apply_constraint("Diameter")
        assert asked[-1][0] == "Diameter" and abs(asked[-1][1] - 24.0) < 1e-9, asked
        panel._select(circles=[1])
        panel._apply_constraint("Diameter")
        assert asked[-1][0] == "Diameter" and abs(asked[-1][1] - 16.0) < 1e-9, asked
        assert core.last_value("Radius") is None, core.last_value("Radius")
        assert core.last_value("Diameter") is None, core.last_value("Diameter")
    finally:
        taskpanel._prompt_quantity = original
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
    original = taskpanel._prompt_quantity

    def stub(*args, **kwargs):
        asked.append((args[1], args[3]))
        return 1.0, True

    taskpanel._prompt_quantity = staticmethod(stub)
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
        taskpanel._prompt_quantity = original
        panel.reject()
        App.closeDocument(document.Name)


def test_a_chamfer_dialog_starts_on_the_distance_last_used():
    """A chamfer starts on the last distance typed, kept inside its limit."""
    document = App.newDocument("panel_last_chamfer")
    sketch = core.create(document)
    corners = []
    for x in (0.0, 40.0):
        corner = core.add_point(sketch, (x, 0, 0))
        right = core.add_point(sketch, (x + 20, 0, 0))
        up = core.add_point(sketch, (x, 20, 0))
        corners.append(
            [core.add_segment(sketch, corner, right), core.add_segment(sketch, corner, up)]
        )
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()

    asked = []
    original = taskpanel._prompt_quantity

    def stub(*args, **kwargs):
        asked.append((args[1], args[3]))
        return 1.5, True

    taskpanel._prompt_quantity = staticmethod(stub)
    try:
        core.set_last_value("Chamfer", 3.0)
        panel.selected_segments = list(corners[0])
        panel._apply_chamfer()
        assert asked[0][0] == "Chamfer" and abs(asked[0][1] - 3.0) < 1e-9, asked

        # The next chamfer starts on the distance just applied.
        panel.selected_segments = list(corners[1])
        panel._apply_chamfer()
        assert asked[-1][0] == "Chamfer" and abs(asked[-1][1] - 1.5) < 1e-9, asked
        assert abs(core.last_value("Chamfer") - 1.5) < 1e-9, core.last_value(
            "Chamfer"
        )
        assert core.last_value("Distance") is None, core.last_value("Distance")
    finally:
        taskpanel._prompt_quantity = original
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
    original = taskpanel._prompt_quantity
    taskpanel._prompt_quantity = staticmethod(lambda *args, **kwargs: (3.0, True))
    try:
        panel._apply_fillet()
    finally:
        taskpanel._prompt_quantity = original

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
    original = taskpanel._prompt_quantity
    taskpanel._prompt_quantity = staticmethod(lambda *args, **kwargs: (3.0, True))
    try:
        panel._apply_fillet()
    finally:
        taskpanel._prompt_quantity = original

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

    assert panel.keep_corner_button.text() == "Fillet/Chamfer: keep corner"
    assert panel.keep_corner_button.isChecked()
    assert core.keep_fillet_corner(sketch)
    panel.keep_corner_button.setChecked(False)
    assert not core.keep_fillet_corner(sketch)
    panel.keep_corner_button.setChecked(True)
    assert core.keep_fillet_corner(sketch)

    panel.selected_segments = [first, second]
    original = taskpanel._prompt_quantity
    taskpanel._prompt_quantity = staticmethod(lambda *args, **kwargs: (3.0, True))
    try:
        panel._apply_fillet()
    finally:
        taskpanel._prompt_quantity = original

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


def test_chamfer_from_a_segment_selection():
    document = App.newDocument("panel_chamfer")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    along_x = core.add_point(sketch, (10, 0, 0))
    along_y = core.add_point(sketch, (0, 10, 0))
    first = core.add_segment(sketch, corner, along_x)
    second = core.add_segment(sketch, corner, along_y)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    # Check the box off to test the corner-deleting chamfer.
    panel.keep_corner_button.setChecked(False)

    # Nothing selected: the tool says what it needs instead of doing anything.
    panel._apply_chamfer()
    assert "two connected segments" in panel.status.text(), panel.status.text()

    panel.selected_segments = [first, second]
    original = taskpanel._prompt_quantity
    taskpanel._prompt_quantity = staticmethod(lambda *args, **kwargs: (4.0, True))
    try:
        panel._apply_chamfer()
    finally:
        taskpanel._prompt_quantity = original

    # Two trimmed arms and one straight edge.
    assert len(core.segments(sketch)) == 3, core.segments(sketch)
    # Three points, minus the corner, plus the two cut points.
    assert len(sketch.Points) == 4, len(sketch.Points)
    assert panel.selected_segments == [], panel.selected_segments
    assert "Chamfered" in panel.status.text(), panel.status.text()

    panel.reject()
    App.closeDocument(document.Name)


def test_a_chamfer_from_the_panel_keeps_the_corner_when_asked():
    document = App.newDocument("panel_chamfer_keep")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    along_x = core.add_point(sketch, (10, 0, 0))
    along_y = core.add_point(sketch, (0, 10, 0))
    first = core.add_segment(sketch, corner, along_x)
    second = core.add_segment(sketch, corner, along_y)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    panel.keep_corner_button.setChecked(True)
    panel.selected_segments = [first, second]
    original = taskpanel._prompt_quantity
    taskpanel._prompt_quantity = staticmethod(lambda *args, **kwargs: (4.0, True))
    try:
        panel._apply_chamfer()
    finally:
        taskpanel._prompt_quantity = original

    # Two trimmed arms, one straight cut, and the corner kept construction.
    assert len(core.segments(sketch)) == 3, core.segments(sketch)
    assert len(sketch.Points) == 5, len(sketch.Points)
    assert core.is_construction(sketch, "Point", corner)
    rows = core.constraints_of(sketch)
    assert [row["type"] for row in rows] == [
        "OnSegment",
        "OnSegment",
        "Distance",
        "Distance",
    ], rows
    assert panel.selected_segments == [], panel.selected_segments
    assert "Chamfered" in panel.status.text(), panel.status.text()
    assert "construction point" in panel.status.text(), panel.status.text()

    panel.reject()
    App.closeDocument(document.Name)


def test_a_multi_selected_chain_is_filleted_and_ignores_arcs():
    """Selecting a closed chain with an arc rounds its four straight corners."""
    document = App.newDocument("panel_chain_fillet")
    sketch = core.create(document)
    corners = [
        core.add_point(sketch, position)
        for position in ((0, 0, 0), (10, 0, 0), (10, 10, 0), (0, 10, 0))
    ]
    segments = [
        core.add_segment(sketch, corners[index], corners[(index + 1) % 4])
        for index in range(4)
    ]
    arc_points = [
        core.add_point(sketch, position)
        for position in ((30, 0, 0), (35, 5, 0), (40, 0, 0))
    ]
    core.add_arc(sketch, arc_points[0], arc_points[1], arc_points[2])
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original = taskpanel._prompt_quantity
    asked = []

    def answer(*args, **kwargs):
        asked.append(args[1])
        return 2.0, True

    taskpanel._prompt_quantity = staticmethod(answer)
    try:
        panel._select(segments=segments, arcs=[0])
        panel.start_corner_tool("fillet")
        assert asked == ["Fillet"], asked
        assert len(core.arcs(sketch)) == 5, core.arcs(sketch)
        assert len(core.segments(sketch)) == 4, core.segments(sketch)
        assert "Filleted 4 corners" in panel.status.text(), panel.status.text()
        assert panel.selected_segments == [], panel.selected_segments
        assert panel.selected_arcs == [], panel.selected_arcs
    finally:
        taskpanel._prompt_quantity = original
        panel.reject()
        App.closeDocument(document.Name)


def test_a_multi_selected_open_chain_is_chamfered():
    """An open chain cuts both of its joined corners in one action."""
    document = App.newDocument("panel_chain_chamfer")
    sketch = core.create(document)
    corners = [
        core.add_point(sketch, position)
        for position in ((0, 0, 0), (10, 0, 0), (10, 10, 0), (20, 10, 0))
    ]
    segments = [
        core.add_segment(sketch, corners[index], corners[index + 1])
        for index in range(3)
    ]
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original = taskpanel._prompt_quantity
    asked = []

    def answer(*args, **kwargs):
        asked.append(args[1])
        return 2.0, True

    taskpanel._prompt_quantity = staticmethod(answer)
    try:
        panel._select(segments=segments)
        panel.start_corner_tool("chamfer")
        assert asked == ["Chamfer"], asked
        assert len(core.segments(sketch)) == 5, core.segments(sketch)
        assert len(core.arcs(sketch)) == 0, core.arcs(sketch)
        assert "Chamfered 2 corners" in panel.status.text(), panel.status.text()
        assert panel.selected_segments == [], panel.selected_segments
    finally:
        taskpanel._prompt_quantity = original
        panel.reject()
        App.closeDocument(document.Name)


def test_a_coincident_joined_pair_is_filleted_from_the_panel():
    """Two segments joined only by a Coincident row round at that joint."""
    document = App.newDocument("panel_coincident_fillet")
    sketch = core.create(document)
    points = [
        core.add_point(sketch, p)
        for p in ((0, 0, 0), (10, 0, 0), (10, 0, 0), (10, 10, 0))
    ]
    first = core.add_segment(sketch, points[0], points[1])
    second = core.add_segment(sketch, points[2], points[3])
    core.add_constraint(
        sketch, {"type": "Coincident", "refs": [points[1], points[2]]}
    )
    core.solve(sketch, recompute=True)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original = taskpanel._prompt_quantity
    taskpanel._prompt_quantity = staticmethod(lambda *args, **kwargs: (2.0, True))
    try:
        panel._select(segments=[first, second])
        panel.start_corner_tool("fillet")
        assert len(core.arcs(sketch)) == 1, core.arcs(sketch)
        assert "Filleted" in panel.status.text(), panel.status.text()
    finally:
        taskpanel._prompt_quantity = original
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

    # On the XY plane the working plane is still its own object: switching the
    # world XY plane off leaves the working plane drawn, and switching the
    # working plane off leaves the world planes as they are.
    sketch.ShowPlaneXY = False
    proxy.updateData(sketch, "ShowPlaneXY")
    assert proxy.nodes.global_root.getNumChildren() == 2, (
        proxy.nodes.global_root.getNumChildren()
    )
    assert proxy.nodes.plane_root.getNumChildren() == 2, (
        proxy.nodes.plane_root.getNumChildren()
    )
    assert proxy.nodes.axis_root.getNumChildren() == 1, (
        proxy.nodes.axis_root.getNumChildren()
    )

    proxy.set_working_plane(False)
    assert proxy.nodes.plane_root.getNumChildren() == 0, (
        proxy.nodes.plane_root.getNumChildren()
    )
    assert proxy.nodes.global_root.getNumChildren() == 2, (
        proxy.nodes.global_root.getNumChildren()
    )
    assert bool(sketch.ShowPlaneXY) is False
    proxy.set_working_plane(True)
    assert proxy.nodes.plane_root.getNumChildren() == 2
    assert proxy.nodes.global_root.getNumChildren() == 2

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

        # The master ShowGlobalPlanes switch also reads through the buttons,
        # and pressing one of them turns the master switch back on.
        first.ShowGlobalPlanes = False
        assert core.plane_visible(first, "YZ") is False
        assert core.set_plane_visible(first, "YZ", True) is None
        assert bool(first.ShowGlobalPlanes) is True
        assert core.plane_visible(first, "YZ") is True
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
    from freecad.Sketch3D import commands
    from freecad.Sketch3D import init_gui  # noqa: F401 - registers the workbench

    workbench = getattr(_GUI, "_workbench", None)
    assert workbench is not None, "no workbench was registered"

    tool_commands = [
        "Sketch3D_CreatePolyline",
        "Sketch3D_CreateLine",
        "Sketch3D_CreateArc3P",
        "Sketch3D_CreateArcCentre",
        "Sketch3D_CreateCircle",
        "Sketch3D_CreateCircle3P",
        "Sketch3D_CreatePoint",
    ]
    corner_commands = [
        commands.CORNER_COMMANDS["fillet"],
        commands.CORNER_COMMANDS["chamfer"],
    ]
    geometry_commands = (
        tool_commands
        + [
            "Sketch3D_Construction",
            "Sketch3D_Group",
            "Sketch3D_Ungroup",
            "Sketch3D_Scale",
            "Sketch3D_Trimex",
            "Sketch3D_Knot",
            "Sketch3D_Helix",
            "Sketch3D_ImportExternal",
            "Sketch3D_CreateSilhouette",
        ]
        + corner_commands
    )
    point_constraint_commands = [
        commands.POINT_CONSTRAINT_COMMANDS[kind]
        for kind, _label, _tip in taskpanel.POINT_CONSTRAINTS
    ]
    line_constraint_commands = [
        commands.LINE_CONSTRAINT_COMMANDS[kind]
        for kind, _label, _tip in taskpanel.SEGMENT_CONSTRAINTS
    ]
    constraint_commands = point_constraint_commands + line_constraint_commands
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
    ] + geometry_commands + constraint_commands, toolbar_commands
    assert workbench.menus, "the workbench has no menu"
    assert (
        "3D Sketch geometry",
        geometry_commands,
    ) in workbench.toolbars, workbench.toolbars
    assert (
        "3D Sketch point constraints",
        point_constraint_commands,
    ) in workbench.toolbars, workbench.toolbars
    assert (
        "3D Sketch line constraints",
        line_constraint_commands,
    ) in workbench.toolbars, workbench.toolbars
    for name in geometry_commands + constraint_commands:
        assert name in workbench.menus[0][1], workbench.menus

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

    # The helix command belongs to the open sketch panel too.
    resources = _GUI._commands["Sketch3D_Helix"].GetResources()
    assert resources["MenuText"] == "Helix/Spiral", resources["MenuText"]
    assert resources["CmdType"] == "ForEdit", resources.get("CmdType")
    assert os.path.exists(resources["Pixmap"]), resources["Pixmap"]

    # 3D Trimex opens its floating dialog from the geometry toolbar.
    resources = _GUI._commands[commands.TRIMEX_COMMAND].GetResources()
    assert resources["MenuText"] == "3D Trimex", resources["MenuText"]
    assert resources["ToolTip"] == commands.TRIMEX_TIP
    assert resources["CmdType"] == "ForEdit", resources.get("CmdType")
    assert os.path.exists(resources["Pixmap"]), resources["Pixmap"]
    assert _GUI._commands[commands.TRIMEX_COMMAND].IsActive() is False

    # 3D Knot opens its floating dialog from the geometry toolbar too.
    resources = _GUI._commands[commands.KNOT_COMMAND].GetResources()
    assert resources["MenuText"] == "3D Knot", resources["MenuText"]
    assert resources["ToolTip"] == commands.KNOT_TIP
    assert resources["CmdType"] == "ForEdit", resources.get("CmdType")
    assert os.path.exists(resources["Pixmap"]), resources["Pixmap"]
    assert _GUI._commands[commands.KNOT_COMMAND].IsActive() is False

    # Fillet and Chamfer moved from the task panel to the geometry toolbar:
    # checkable tools that wait for two segments when nothing is selected.
    assert corner_commands == ["Sketch3D_Fillet", "Sketch3D_Chamfer"]
    for tool, name in commands.CORNER_COMMANDS.items():
        resources = _GUI._commands[name].GetResources()
        assert resources["MenuText"] == taskpanel.CORNER_LABELS[tool], name
        assert resources["ToolTip"] == taskpanel.tool_tip(tool), name
        assert resources["Checkable"] is True, name
        assert resources["CmdType"] == "ForEdit", resources.get("CmdType")
        assert os.path.exists(resources["Pixmap"]), resources["Pixmap"]
        assert _GUI._commands[name].IsActive() is False, name

    # The Construction toggle shares the geometry toolbar with the tools: it
    # is checkable, active only while a panel is open, and named for its mode.
    resources = _GUI._commands[commands.CONSTRUCTION_COMMAND].GetResources()
    assert resources["MenuText"] == "Construction", resources["MenuText"]
    assert resources["ToolTip"] == commands.CONSTRUCTION_TIP
    assert resources["Checkable"] is True
    assert resources["CmdType"] == "ForEdit", resources.get("CmdType")
    assert os.path.exists(resources["Pixmap"]), resources["Pixmap"]
    assert _GUI._commands[commands.CONSTRUCTION_COMMAND].IsActive() is False

    # The element creation buttons moved from the task panel to the geometry
    # toolbar: one toggle per tool, active only while a panel is open.
    assert [
        commands.TOOL_COMMANDS[tool] for tool, _label, _suffix in commands.TOOLS
    ] == tool_commands, commands.TOOLS
    for tool, name in commands.TOOL_COMMANDS.items():
        resources = _GUI._commands[name].GetResources()
        assert resources["MenuText"] == commands.TOOL_LABELS[tool], resources["MenuText"]
        assert resources["ToolTip"] == taskpanel.tool_tip(tool)
        assert resources["Checkable"] is True, name
        assert resources["CmdType"] == "ForEdit", resources.get("CmdType")
        assert os.path.exists(resources["Pixmap"]), resources["Pixmap"]
        assert _GUI._commands[name].IsActive() is False, name

    # The constraint buttons moved from the task panel to two toolbars: one for
    # point constraints and one for line (element) constraints.  They act once
    # on the selection, are active only while a panel is open, and each carries
    # the label and tool tip of its old button.
    assert (
        [
            commands.POINT_CONSTRAINT_COMMANDS[kind]
            for kind, _label, _tip in taskpanel.POINT_CONSTRAINTS
        ]
        == point_constraint_commands
    )
    assert (
        [
            commands.LINE_CONSTRAINT_COMMANDS[kind]
            for kind, _label, _tip in taskpanel.SEGMENT_CONSTRAINTS
        ]
        == line_constraint_commands
    )
    for kind, name in commands.CONSTRAINT_COMMANDS.items():
        label, tip = commands.CONSTRAINT_SPECS[kind]
        resources = _GUI._commands[name].GetResources()
        assert resources["MenuText"] == label, name
        assert resources["ToolTip"] == tip, name
        assert not resources.get("Checkable"), name
        assert resources["CmdType"] == "ForEdit", resources.get("CmdType")
        assert os.path.exists(resources["Pixmap"]), resources["Pixmap"]
        assert _GUI._commands[name].IsActive() is False, name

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


def test_the_constraint_toolbar_icons_are_distinct_and_carry_the_3d_badge():
    """Every constraint icon has the 3D badge, green points and its group colour."""
    from freecad.Sketch3D import commands

    icons_dir = os.path.join(_ADDON_ROOT, "Resources", "Icons")
    marker = "<!-- 3D Sketch: 3D triad badge overlay -->"
    geometry_glyphs = set()
    for name in list(commands.TOOL_ICONS.values()) + list(
        commands.CORNER_ICONS.values()
    ) + ["Sketch3DHelix.svg"]:
        with open(os.path.join(icons_dir, name), encoding="utf-8") as handle:
            geometry_glyphs.add(handle.read().split(marker)[0])
    seen = set(geometry_glyphs)

    groups = (
        (commands.POINT_CONSTRAINT_COMMANDS, "#d63c2f", "#2d6db5"),
        (commands.LINE_CONSTRAINT_COMMANDS, "#2d6db5", "#d63c2f"),
    )
    for group, accent, other_accent in groups:
        for kind in group:
            path = os.path.join(icons_dir, commands.CONSTRAINT_ICONS[kind])
            with open(path, encoding="utf-8") as handle:
                svg = handle.read()
            assert 'id="sk3d-triad"' in svg, kind
            assert "#42b657" in svg, (kind, "green points")
            assert accent in svg, (kind, accent)
            assert other_accent not in svg, (kind, other_accent)
            assert marker in svg, kind
            glyph = svg.split(marker)[0]
            assert glyph not in seen, (kind, "icon is not distinct")
            seen.add(glyph)


def test_the_helix_and_corner_icons_carry_the_3d_badge_and_red_points():
    """Helix/Spiral, Fillet and Chamfer show red points and the 3D badge."""
    from freecad.Sketch3D import commands

    icons_dir = os.path.join(_ADDON_ROOT, "Resources", "Icons")
    marker = "<!-- 3D Sketch: 3D triad badge overlay -->"
    glyphs = {}
    for name in (
        ["Sketch3DHelix.svg", "Sketch3DExternal.svg", "Sketch3DSilhouette.svg"]
        + ["Sketch3DTrimex.svg", "Sketch3DKnot.svg"]
        + list(commands.CORNER_ICONS.values())
    ):
        with open(os.path.join(icons_dir, name), encoding="utf-8") as handle:
            svg = handle.read()
        assert 'id="sk3d-triad"' in svg, name
        assert marker in svg, name
        assert "#ef2929" in svg, (name, "red accent points")
        glyphs[name] = svg.split(marker)[0]
    assert len(set(glyphs.values())) == len(glyphs), "icons share a glyph"
    helix = glyphs["Sketch3DHelix.svg"]
    assert helix.count('fill="#ef2929"') >= 3, "the helix points are not red"
    assert "#ffc44d" not in helix, "old amber helix points remain"
    external = glyphs["Sketch3DExternal.svg"]
    assert external.count('fill="#ef2929"') >= 2, "external points are not red"
    silhouette = glyphs["Sketch3DSilhouette.svg"]
    assert silhouette.count('fill="#ef2929"') >= 2, "silhouette points are not red"
    trimex = glyphs["Sketch3DTrimex.svg"]
    assert trimex.count('fill="#ef2929"') >= 2, "trimex points are not red"
    knot = glyphs["Sketch3DKnot.svg"]
    assert knot.count('fill="#ef2929"') >= 2, "knot points are not red"


def test_the_instructions_fold_and_remember_their_state():
    """The header info starts open, folds on click, and stays as left."""
    core.forget_instructions_open()
    document = App.newDocument("panel_instructions_fold")
    sketch = core.create(document)
    original_panel = taskpanel._open_panel
    try:
        first = taskpanel.SketchTaskPanel(sketch)
        first.open()
        toggle = first.instructions_toggle
        assert toggle.text() == "Instructions"
        assert toggle.isCheckable()
        assert toggle.isChecked() is True
        assert toggle.arrowType() == taskpanel._ARROW_DOWN
        assert not first.instructions.isHidden()
        assert first.instructions.text() == taskpanel._INSTRUCTIONS[None]

        # Folding hides the text but keeps the running tool's text ready.
        first._set_tool("line")
        toggle.click()
        assert toggle.isChecked() is False
        assert toggle.arrowType() == taskpanel._ARROW_RIGHT
        assert first.instructions.isHidden()
        assert first.instructions.text() == taskpanel._INSTRUCTIONS["line"]
        assert core.instructions_open() is False
        first.reject()

        # The next panel opens folded; opening it shows the current tool text.
        second = taskpanel.SketchTaskPanel(sketch)
        second.open()
        assert second.instructions_toggle.isChecked() is False
        assert second.instructions_toggle.arrowType() == taskpanel._ARROW_RIGHT
        assert second.instructions.isHidden()
        second._set_tool("circle")
        second.instructions_toggle.click()
        assert second.instructions_toggle.isChecked() is True
        assert second.instructions_toggle.arrowType() == taskpanel._ARROW_DOWN
        assert not second.instructions.isHidden()
        assert second.instructions.text() == taskpanel._INSTRUCTIONS["circle"]
        assert core.instructions_open() is True
        second.reject()

        # Opening it again is remembered for the next panel too.
        third = taskpanel.SketchTaskPanel(sketch)
        third.open()
        try:
            assert third.instructions_toggle.isChecked() is True
            assert not third.instructions.isHidden()
        finally:
            third.reject()
    finally:
        taskpanel._open_panel = original_panel
        App.closeDocument(document.Name)


def test_the_element_list_shows_all_sketch_elements():
    """The Elements box names every point, line, arc, circle and helix."""
    document = App.newDocument("panel_element_list")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        assert isinstance(panel.element_list.parent(), QtWidgets.QGroupBox)
        assert panel.element_list.parent().title() == "Elements"
        assert panel.element_list.count() == 0, panel.element_list.count()

        first = core.add_point(sketch, (0, 0, 0))
        second = core.add_point(sketch, (40, 0, 0))
        third = core.add_point(sketch, (40, 20, 0))
        fourth = core.add_point(sketch, (20, 30, 0))
        rim = core.add_point(sketch, (60, 10, 0))
        line = core.add_segment(sketch, first, second)
        core.add_arc(sketch, second, third, fourth)
        core.add_circle(sketch, first, rim, (0, 0, 1))
        helix_index, _warning = core.add_helix(
            sketch,
            {
                "kind": "path",
                "path": [["Segment", line, False]],
                "hand": "Right",
                "pitch": 20.0,
                "start_radius": 5.0,
                "end_radius": 5.0,
            },
        )
        assert helix_index == 0, helix_index
        spiral_index, _warning = core.add_helix(
            sketch,
            {
                "kind": "spiral",
                "hand": "Right",
                "pitch": 4.0,
                "start_radius": 3.0,
                "end_radius": 12.0,
            },
        )
        assert spiral_index == 1, spiral_index
        core.set_construction(sketch, "Segment", line, True)
        panel._update_ui()

        rows = [
            panel.element_list.item(row).text()
            for row in range(panel.element_list.count())
        ]
        total = (
            len(sketch.Points)
            + len(core.segments(sketch))
            + len(core.arcs(sketch))
            + len(core.circles(sketch))
            + len(core.helices(sketch))
        )
        assert panel.element_list.count() == total, rows
        assert "Point P1" in rows, rows
        assert "Line S1 (P1, P2) (construction)" in rows, rows
        assert "Arc A1 (P2, P3, P4)" in rows, rows
        assert "Circle C1 (P1, P5)" in rows, rows
        assert "Helix H1" in rows, rows
        assert "Spiral H2" in rows, rows
        expected = set()
        for kind, count in (
            ("Point", len(sketch.Points)),
            ("Segment", len(core.segments(sketch))),
            ("Arc", len(core.arcs(sketch))),
            ("Circle", len(core.circles(sketch))),
            ("Helix", len(core.helices(sketch))),
        ):
            expected.update((kind, index) for index in range(count))
        tagged = {
            panel.element_list.item(row).data(taskpanel._ELEMENT_ROLE)
            for row in range(panel.element_list.count())
        }
        assert tagged == expected, (tagged, expected)
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_element_list_selects_elements_and_follows_the_view():
    """Rows select in the sketch, and picks in the view mark their rows."""
    document = App.newDocument("panel_element_select")
    sketch = core.create(document)
    first = core.add_point(sketch, (-40, 0, 0))
    second = core.add_point(sketch, (40, 0, 0))
    third = core.add_point(sketch, (0, 40, 0))
    core.add_segment(sketch, first, second)
    core.add_segment(sketch, first, third)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        def row_for(prefix):
            for row in range(panel.element_list.count()):
                if panel.element_list.item(row).text().startswith(prefix):
                    return row
            raise AssertionError("no row starts with " + prefix)

        line_row = row_for("Line S1")
        other_line_row = row_for("Line S2")
        other_point_row = row_for("Point P3")
        assert panel.selection_label.text() == "Selected: nothing"

        # Clicking a row selects that element in the sketch.
        panel.element_list.setCurrentRow(line_row)
        assert panel.selected_segments == [0], panel.selected_segments
        assert panel.selected_points == [], panel.selected_points
        assert "1 segment(s)" in panel.selection_label.text()

        # Extended selection lets the panel pick a pair for a constraint.
        panel.element_list.item(other_line_row).setSelected(True)
        assert panel.selected_segments == [0, 1], panel.selected_segments
        assert "2 segment(s)" in panel.selection_label.text()
        panel._apply_constraint("Perpendicular")
        assert core.constraints_of(sketch)[0]["type"] == "Perpendicular"
        assert panel.selected_segments == [0, 1], panel.selected_segments

        # Clearing the list selection clears the sketch selection.
        panel.element_list.clearSelection()
        assert panel.selected_segments == [], panel.selected_segments
        assert panel.selected_points == [], panel.selected_points
        assert panel.selection_label.text() == "Selected: nothing"

        # A pick in the 3D view marks its row and leaves the other rows off.
        panel._click_select(screen_of(tuple(sketch.Points[2])))
        assert panel.selected_points == [2], panel.selected_points
        assert panel.element_list.item(other_point_row).isSelected()
        assert not panel.element_list.item(line_row).isSelected()
        assert not panel.element_list.item(other_line_row).isSelected()

        start, end = core.segment_points(sketch, 0)
        midpoint = tuple(
            (float(sketch.Points[start][axis]) + float(sketch.Points[end][axis])) / 2.0
            for axis in range(3)
        )
        panel._click_select(screen_of(midpoint))
        assert panel.selected_segments == [0], panel.selected_segments
        assert panel.selected_points == [], panel.selected_points
        assert panel.element_list.item(line_row).isSelected()
        assert not panel.element_list.item(other_point_row).isSelected()

        # Selecting an element in the list marks it for the view provider.
        calls = []
        proxy = types.SimpleNamespace(
            set_selection=lambda points, segments, arcs, origin, circles, **kw: calls.append(
                (list(points), list(segments), list(arcs), list(circles), list(kw.get("helices", ())))
            )
        )
        previous_view_proxy = panel._view_proxy
        panel._view_proxy = lambda: proxy
        try:
            panel.element_list.clearSelection()
            panel.element_list.setCurrentRow(other_line_row)
        finally:
            panel._view_proxy = previous_view_proxy
        assert panel.selected_segments == [1], panel.selected_segments
        assert calls[-1] == ([], [1], [], [], []), calls
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_element_list_scrolls_a_view_pick_into_sight():
    """A pick in a long list from the view gets a current, visible row."""
    document = App.newDocument("panel_element_scroll")
    sketch = core.create(document)
    for index in range(20):
        core.add_point(sketch, (0.0, float(index) * 5.0, 0.0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    scrolled = []
    original_scroll = panel.element_list.scrollToItem

    def record_scroll(item, *args, **kwargs):
        scrolled.append(panel.element_list.row(item))
        return original_scroll(item, *args, **kwargs)

    try:
        assert panel.element_list.currentRow() == -1
        panel.element_list.scrollToItem = record_scroll
        panel._click_select(screen_of(tuple(sketch.Points[19])))
        assert panel.selected_points == [19], panel.selected_points
        assert panel.element_list.item(19).isSelected()
        assert panel.element_list.currentRow() == 19, panel.element_list.currentRow()
        assert scrolled and scrolled[-1] == 19, scrolled

        # A pick empty of geometry clears the rows and the current row.
        panel._click_select(screen_of((80.0, 80.0, 0.0)))
        assert panel.selected_points == [], panel.selected_points
        assert panel.element_list.currentRow() == -1, panel.element_list.currentRow()
    finally:
        panel.element_list.scrollToItem = original_scroll
        panel.reject()
        App.closeDocument(document.Name)


def test_the_element_list_feeds_fillet_and_delete_and_follows_edits():
    """Rows work with tools, Delete, undo and construction label changes."""
    from freecad.Sketch3D import commands

    document = App.newDocument("panel_element_edit")
    document.UndoMode = 1
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (60, 0, 0))
    core.add_point(sketch, (0, 60, 0))
    core.add_segment(sketch, corner, 1)
    core.add_segment(sketch, corner, 2)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original_panel = taskpanel._open_panel
    taskpanel._open_panel = panel
    original_prompt = taskpanel._prompt_quantity
    taskpanel._prompt_quantity = staticmethod(lambda *args, **kwargs: (5.0, True))
    fillet = _GUI._commands[commands.CORNER_COMMANDS["fillet"]]
    try:
        def row_for(prefix):
            for row in range(panel.element_list.count()):
                if panel.element_list.item(row).text().startswith(prefix):
                    return row
            raise AssertionError("no row starts with " + prefix)

        # Picking the two segments from the list completes the active tool.
        fillet.Activated(True)
        panel.element_list.setCurrentRow(row_for("Line S1"))
        assert panel.selected_segments == [0], panel.selected_segments
        assert panel.tool == "fillet", panel.tool
        panel.element_list.item(row_for("Line S2")).setSelected(True)
        assert panel.selected_segments == [0, 1], panel.selected_segments
        settle_corner(panel)
        assert panel.tool is None, panel.tool
        assert len(core.arcs(sketch)) == 1, core.arcs(sketch)

        # Construction labels update in place and keep the row selected.
        panel.element_list.clearSelection()
        line_row = row_for("Line S1")
        panel.element_list.setCurrentRow(line_row)
        panel._construction_clicked()
        line_text = panel.element_list.item(row_for("Line S1")).text()
        assert "(construction)" in line_text, line_text
        assert panel.element_list.item(row_for("Line S1")).isSelected()
        panel._construction_clicked()
        line_text = panel.element_list.item(row_for("Line S1")).text()
        assert "(construction)" not in line_text, line_text

        # Delete acts on the element selected in the list, and undo brings
        # the row back.
        panel.element_list.clearSelection()
        panel.element_list.setCurrentRow(row_for("Line S1"))
        panel._delete_key(panel.element_list)
        assert len(core.segments(sketch)) == 1, core.segments(sketch)
        assert not any(
            panel.element_list.item(row).text().startswith("Line S2")
            for row in range(panel.element_list.count())
        )
        document.undo()
        _app.processEvents()
        assert len(core.segments(sketch)) == 2, core.segments(sketch)
        assert any(
            panel.element_list.item(row).text().startswith("Line S2")
            for row in range(panel.element_list.count())
        )
    finally:
        taskpanel._prompt_quantity = original_prompt
        panel.reject()
        taskpanel._open_panel = original_panel
        App.closeDocument(document.Name)


def test_the_constraint_buttons_left_the_task_panel():
    """No constraint or corner buttons stay; the two options share one row."""
    document = App.newDocument("panel_constraint_space")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        labels = [
            button.text()
            for button in panel.form.findChildren(QtWidgets.QPushButton)
        ]
        for kind, label, _tip in (
            taskpanel.POINT_CONSTRAINTS + taskpanel.SEGMENT_CONSTRAINTS
        ):
            assert label not in labels, (kind, label, labels)
        assert "Fillet" not in labels, labels
        assert "Chamfer" not in labels, labels
        assert not hasattr(panel, "fillet_button")
        assert not hasattr(panel, "chamfer_button")
        assert panel.fix_plane_button.text() == "Circle: Fix plane"
        assert panel.keep_corner_button.text() == "Fillet/Chamfer: keep corner"

        def layouts(layout):
            yield layout
            for index in range(layout.count()):
                child = layout.itemAt(index).layout()
                if child is not None:
                    yield from layouts(child)

        rows = [
            layout
            for layout in layouts(panel.form.layout())
            if layout.indexOf(panel.fix_plane_button) >= 0
        ]
        assert len(rows) == 1, rows
        assert isinstance(rows[0], QtWidgets.QHBoxLayout)
        assert rows[0].indexOf(panel.keep_corner_button) >= 0
        titles = [
            box.title() for box in panel.form.findChildren(QtWidgets.QGroupBox)
        ]
        assert "Point constraints" not in titles, titles
        assert "Element constraints" not in titles, titles
        assert "Fillet and chamfer" not in titles, titles
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_constraint_commands_apply_to_the_open_panel_selection():
    """Every constraint toolbar command runs its constraint on the open panel."""
    from freecad.Sketch3D import commands

    document = App.newDocument("panel_constraint_commands")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original_panel = taskpanel._open_panel
    taskpanel._open_panel = panel
    closed = False
    try:
        for name in commands.CONSTRAINT_COMMANDS.values():
            assert _GUI._commands[name].IsActive() is True, name

        calls = []
        original = panel._apply_constraint
        panel._apply_constraint = lambda kind: calls.append(kind)
        try:
            for kind, name in commands.CONSTRAINT_COMMANDS.items():
                _GUI._commands[name].Activated()
                assert calls[-1] == kind, (kind, calls)
            assert calls == list(commands.CONSTRAINT_COMMANDS), calls
        finally:
            panel._apply_constraint = original

        panel.reject()
        closed = True
        for name in commands.CONSTRAINT_COMMANDS.values():
            assert _GUI._commands[name].IsActive() is False, name
    finally:
        if not closed:
            panel.reject()
        taskpanel._open_panel = original_panel
        App.closeDocument(document.Name)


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
    from freecad.Sketch3D import commands

    labels = commands.TOOL_LABELS
    assert labels["arc"] == "Arc 3P", labels["arc"]
    assert labels["arc_centre"] == "Centre Arc", labels["arc_centre"]
    assert labels["circle"] == "Circle", labels["circle"]
    assert labels["circle3"] == "Circle 3P", labels["circle3"]
    assert "circle3centre" not in labels, labels
    assert len(commands.TOOLS) == 7, commands.TOOLS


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


def test_scale_dialog_floats_previews_and_applies_in_one_undo_step():
    """The Scale dialog floats, previews live and applies the group in one step."""
    document = App.newDocument("panel_scale_dialog")
    document.UndoMode = 1
    sketch = core.create(document)
    try:
        for x, y in ((0, 0), (10, 0), (10, 5), (0, 5)):
            core.add_point(sketch, (x, y, 0))
        for start, end in ((0, 1), (1, 2), (2, 3), (3, 0)):
            core.add_segment(sketch, start, end)
        centre = core.add_point(sketch, (2.5, 2.5, 0))
        rim = core.add_point(sketch, (4.5, 2.5, 0))
        circle = core.add_circle(sketch, centre, rim, (0, 0, 1))
        group_id = core.group_elements(
            sketch, segments=[0, 1, 2, 3], circles=[circle]
        )
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage

        class RecordingProxy:
            def __init__(self):
                self.working_plane = True
                self.preview_silhouette = None

            def set_preview_silhouette(self, entries):
                self.preview_silhouette = entries

        proxy = RecordingProxy()
        panel = taskpanel.SketchTaskPanel(sketch)
        panel._view_proxy = lambda: proxy
        panel.open()
        try:
            panel._select(segments=[0])
            assert panel.scale_selection() is True
            dialog = panel.scale_dialog
            assert dialog.parent() is panel.form
            assert dialog.isWindow() and not dialog.isModal()
            assert not dialog.isHidden()
            for spin, value in zip(
                (dialog.anchor_x, dialog.anchor_y, dialog.anchor_z),
                (5.0, 2.5, 0.0),
            ):
                assert abs(spin.value() - value) < 1e-6, spin.value()
            assert dialog.factor_spin.isVisibleTo(dialog)
            assert not dialog.x_spin.isVisibleTo(dialog)
            assert panel._scale_preview is not None
            assert proxy.preview_silhouette, proxy.preview_silhouette
            assert any(
                len(entry[0]) == 1 and entry[2] == "scale"
                for entry in proxy.preview_silhouette
            ), proxy.preview_silhouette[:4]

            before = [tuple(float(c) for c in point) for point in sketch.Points]
            dialog.factor_spin.setValue(2.0)
            seen = [
                entry[0][0]
                for entry in proxy.preview_silhouette
                if len(entry[0]) == 1
            ]
            wanted = (-5.0, -2.5, 0.0)
            assert any(
                all(abs(a - b) < 1e-6 for a, b in zip(point, wanted))
                for point in seen
            ), seen[:6]
            assert [tuple(float(c) for c in point) for point in sketch.Points] == before

            dialog.nonuniform_button.setChecked(True)
            assert not dialog.factor_spin.isVisibleTo(dialog)
            assert dialog.x_spin.isVisibleTo(dialog)
            dialog.x_spin.setValue(2.0)
            dialog.y_spin.setValue(1.0)
            dialog.z_spin.setValue(1.0)
            assert dialog.axes_combo.currentIndex() == 0
            assert dialog.apply_button.isEnabled() is True
            assert core.ellipses(sketch) == []

            undo_before = document.UndoCount
            dialog.apply_button.click()
            assert document.UndoCount == undo_before + 1, (
                undo_before,
                document.UndoCount,
            )
            assert dialog.isHidden()
            assert proxy.preview_silhouette is None
            assert panel._scale_group_id is None
            assert core.circles(sketch) == []
            entries = core.ellipses(sketch)
            assert len(entries) == 1 and entries[0]["closed"] is True, entries
            assert core.group_of_element(sketch, "Ellipse", 0) == group_id
            points = [tuple(float(c) for c in point) for point in sketch.Points]
            for actual, expected in zip(
                points[:4], ((-5, 0, 0), (15, 0, 0), (15, 5, 0), (-5, 5, 0))
            ):
                assert all(
                    abs(a - b) < 1e-6 for a, b in zip(actual, expected)
                ), (actual, expected)
            edge_types = [edge.Curve.TypeId for edge in sketch.Shape.Edges]
            assert "Part::GeomEllipse" in edge_types, edge_types
            assert "Part::GeomCircle" not in edge_types, edge_types
            assert "Scaled Group {}".format(group_id) in panel.status.text(), panel.status.text()

            document.undo()
            document.recompute()
            restored = [tuple(float(c) for c in point) for point in sketch.Points]
            assert len(restored) == len(before), (restored, before)
            for actual, expected in zip(restored, before):
                assert all(
                    abs(a - b) < 1e-6 for a, b in zip(actual, expected)
                ), (actual, expected)
            assert len(core.circles(sketch)) == 1
            assert core.ellipses(sketch) == []
            panel._update_ui()
        finally:
            panel.reject()
    finally:
        App.closeDocument(document.Name)


def test_scale_dialog_cancel_and_refusals():
    """Cancel leaves the sketch unchanged; constrained and ungrouped picks refuse."""
    document = App.newDocument("panel_scale_cancel")
    document.UndoMode = 1
    sketch = core.create(document)
    try:
        first = core.add_point(sketch, (0, 0, 0))
        second = core.add_point(sketch, (10, 0, 0))
        core.add_segment(sketch, first, second)
        other_a = core.add_point(sketch, (0, 10, 0))
        other_b = core.add_point(sketch, (6, 10, 0))
        core.add_segment(sketch, other_a, other_b)
        group_id = core.group_elements(sketch, segments=[0])
        core.solve(sketch, recompute=True)

        class EmptyProxy:
            working_plane = True

            def __init__(self):
                self.preview_silhouette = "not called"

            def set_preview_silhouette(self, entries):
                self.preview_silhouette = entries

        proxy = EmptyProxy()
        panel = taskpanel.SketchTaskPanel(sketch)
        panel._view_proxy = lambda: proxy
        panel.open()
        try:
            before = [tuple(float(c) for c in point) for point in sketch.Points]
            undo_before = document.UndoCount
            panel._select(segments=[0])
            assert panel.scale_selection() is True
            dialog = panel.scale_dialog
            assert dialog.anchor_x.value() == 5.0
            dialog.factor_spin.setValue(3.0)
            assert dialog.apply_button.isEnabled() is True
            assert proxy.preview_silhouette
            dialog.cancel_button.click()
            assert dialog.isHidden()
            assert proxy.preview_silhouette is None
            assert panel._scale_group_id is None
            assert "Scale cancelled" in panel.status.text(), panel.status.text()
            assert [tuple(float(c) for c in point) for point in sketch.Points] == before
            assert document.UndoCount == undo_before

            # Reject (Escape) does the same thing as Cancel.
            assert panel.scale_selection() is True
            dialog.factor_spin.setValue(2.0)
            dialog.reject()
            assert dialog.isHidden()
            assert proxy.preview_silhouette is None
            assert [tuple(float(c) for c in point) for point in sketch.Points] == before
            assert document.UndoCount == undo_before

            # Starting a tool closes the dialog and clears its preview.
            assert panel.scale_selection() is True
            dialog.factor_spin.setValue(2.0)
            panel._set_tool("line")
            assert dialog.isHidden()
            assert proxy.preview_silhouette is None
            assert panel._scale_group_id is None
            panel._set_tool(None)

            # A new selection closes the dialog and clears its preview.
            assert panel.scale_selection() is True
            dialog.factor_spin.setValue(2.0)
            assert proxy.preview_silhouette
            panel._select(segments=[1])
            assert dialog.isHidden()
            assert proxy.preview_silhouette is None
            assert panel._scale_group_id is None

            # An outside undo or redo also closes a stale dialog.
            panel._select(segments=[0])
            assert panel.scale_selection() is True
            dialog.factor_spin.setValue(2.0)
            assert proxy.preview_silhouette
            panel._follow_document()
            assert dialog.isHidden()
            assert proxy.preview_silhouette is None
            assert panel._scale_group_id is None

            # An ungrouped segment opens the dialog too, without group words.
            panel._select(segments=[1])
            assert panel.scale_selection() is True
            assert panel._scale_group_id == 0
            assert "the selection" in dialog.message_label.text(), dialog.message_label.text()
            dialog.cancel_button.click()
            assert dialog.isHidden()
            assert panel._scale_group_id is None
            assert [tuple(float(c) for c in point) for point in sketch.Points] == before

            # An empty selection cannot open the Scale dialog.
            panel._select()
            assert panel.scale_selection() is False
            assert "Select geometry to scale" in panel.status.text(), panel.status.text()
            assert dialog.isHidden()

            # A constraint that mentions a group member refuses the scale.
            core.add_constraint(
                sketch, {"type": "Distance", "refs": [first, -1], "value": 10.0}
            )
            core.solve(sketch, recompute=True)
            panel._select(segments=[0])
            assert panel.scale_selection() is False
            assert "constraints" in panel.status.text().lower(), panel.status.text()
            assert dialog.isHidden()
            assert proxy.preview_silhouette is None
            assert [tuple(float(c) for c in point) for point in sketch.Points] == before
        finally:
            panel.reject()
    finally:
        App.closeDocument(document.Name)


def test_trimex_dialog_floats_previews_live_and_applies():
    """The 3D Trimex dialog floats, repaints a live preview and applies in one step."""
    document = App.newDocument("panel_trimex_dialog")
    document.UndoMode = 1
    sketch = core.create(document)
    try:
        first = core.add_point(sketch, (0, 0, 0))
        second = core.add_point(sketch, (10, 0, 0))
        extra = core.add_point(sketch, (5, 5, 0))
        core.add_segment(sketch, first, second)
        core.solve(sketch, recompute=True)

        class RecordingProxy:
            working_plane = True

            def __init__(self):
                self.preview_silhouette = None

            def set_preview_silhouette(self, entries):
                self.preview_silhouette = entries

        proxy = RecordingProxy()
        panel = taskpanel.SketchTaskPanel(sketch)
        panel._view_proxy = lambda: proxy
        panel.open()
        try:
            redraws = []
            original_redraw = panel._redraw

            def counting_redraw(*args, **kwargs):
                redraws.append(True)
                return original_redraw(*args, **kwargs)

            panel._redraw = counting_redraw

            # Invalid selections refuse before a dialog opens.
            panel._select()
            assert panel.trimex_selection() is False
            assert "Select one" in panel.status.text(), panel.status.text()
            panel._select(segments=[0])
            assert panel.trimex_selection() is False
            panel._select(points=[extra], segments=[0])
            assert panel.trimex_selection() is False
            assert "not an end point" in panel.status.text(), panel.status.text()

            # The end point alone opens the dialog for its one open line.
            panel._select(points=[second])
            assert panel.trimex_selection() is True
            assert panel._trimex_info["kind"] == "Segment"
            assert panel._trimex_info["endpoint"] == "end"
            dialog = panel.trimex_dialog
            assert not dialog.isHidden()
            dialog.cancel_button.click()
            assert dialog.isHidden()
            assert panel._trimex_info is None

            # A line and its end point open the dialog with a live preview.
            panel._select(points=[second], segments=[0])
            assert panel.trimex_selection() is True
            dialog = panel.trimex_dialog
            assert dialog.parent() is panel.form
            assert dialog.isWindow() and not dialog.isModal()
            assert not dialog.isHidden()
            assert abs(dialog.amount_spin.value() - 1.0) < 1e-9
            assert panel._trimex_info is not None
            assert panel._trimex_preview is not None
            assert proxy.preview_silhouette, proxy.preview_silhouette
            entry = proxy.preview_silhouette[0]
            assert entry[1] is True and entry[2] == "trimex", entry
            assert abs(entry[0][-1][0] - 11.0) < 1e-6, entry
            before = [tuple(float(c) for c in point) for point in sketch.Points]
            count = len(redraws)
            dialog.amount_spin.setValue(4.0)
            assert len(redraws) > count, "the live preview did not repaint"
            entry = proxy.preview_silhouette[0]
            assert abs(entry[0][-1][0] - 14.0) < 1e-6, entry
            assert [tuple(float(c) for c in point) for point in sketch.Points] == before
            assert dialog.apply_button.isEnabled() is True

            undo_before = document.UndoCount
            dialog.apply_button.click()
            assert document.UndoCount == undo_before + 1, (
                undo_before,
                document.UndoCount,
            )
            assert dialog.isHidden()
            assert proxy.preview_silhouette is None
            assert panel._trimex_info is None
            assert panel._trimex_preview is None
            assert all(
                abs(a - b) < 1e-6
                for a, b in zip(tuple(sketch.Points[second]), (14.0, 0.0, 0.0))
            )
            assert "Extended the selected line by 4" in panel.status.text(), (
                panel.status.text()
            )
            assert panel.selected_points == [second], panel.selected_points
            assert panel.selected_segments == [0], panel.selected_segments

            document.undo()
            document.recompute()
            panel._update_ui()
            assert all(
                abs(a - b) < 1e-6
                for a, b in zip(tuple(sketch.Points[second]), (10.0, 0.0, 0.0))
            )
            idle_undo = document.UndoCount

            # Negative trims, zero, too-large trims and cancel.
            panel._select(points=[second], segments=[0])
            assert panel.trimex_selection() is True
            dialog.amount_spin.setValue(-3.0)
            assert panel._trimex_preview is not None
            assert abs(proxy.preview_silhouette[0][0][-1][0] - 7.0) < 1e-6
            dialog.amount_spin.setValue(0.0)
            assert dialog.apply_button.isEnabled() is False
            assert "positive amount" in dialog.message_label.text().lower()
            assert proxy.preview_silhouette is None
            dialog.amount_spin.setValue(-25.0)
            assert dialog.apply_button.isEnabled() is False
            assert "too large" in dialog.message_label.text().lower()
            assert proxy.preview_silhouette is None
            dialog.amount_spin.setValue(2.0)
            assert dialog.apply_button.isEnabled() is True
            assert proxy.preview_silhouette
            assert document.UndoCount == idle_undo
            dialog.cancel_button.click()
            assert dialog.isHidden()
            assert proxy.preview_silhouette is None
            assert panel._trimex_info is None
            assert "cancelled" in panel.status.text().lower(), panel.status.text()
            assert [tuple(float(c) for c in point) for point in sketch.Points] == before
            assert document.UndoCount == idle_undo

            # Escape (reject) cancels too.
            assert panel.trimex_selection() is True
            dialog.reject()
            assert dialog.isHidden()
            assert proxy.preview_silhouette is None
            assert panel._trimex_info is None

            # A new selection or a new tool closes the dialog and clears preview.
            assert panel.trimex_selection() is True
            assert proxy.preview_silhouette
            panel._select(segments=[0])
            assert dialog.isHidden()
            assert proxy.preview_silhouette is None
            assert panel._trimex_info is None

            panel._select(points=[second], segments=[0])
            assert panel.trimex_selection() is True
            assert proxy.preview_silhouette
            panel._set_tool("line")
            assert dialog.isHidden()
            assert proxy.preview_silhouette is None
            assert panel._trimex_info is None
            panel._set_tool(None)
        finally:
            panel.reject()
    finally:
        App.closeDocument(document.Name)


def test_trimex_opens_from_short_line_click_arc_and_open_bspline_end():
    """Trimex opens from an endpoint alone for lines, arcs and B-splines."""
    document = App.newDocument("panel_trimex_open_types")
    document.UndoMode = 1
    sketch = core.create(document)
    try:
        first = core.add_point(sketch, (0, 0, 0))
        second = core.add_point(sketch, (10, 0, 0))
        core.add_segment(sketch, first, second)
        arc_start = core.add_point(sketch, (0, 20, 0))
        arc_middle = core.add_point(sketch, (10, 30, 0))
        arc_end = core.add_point(sketch, (20, 20, 0))
        core.add_arc(sketch, arc_start, arc_middle, arc_end)
        poles = [(0, 40, 0), (1, 42, 0), (3, 43, 0), (6, 41, 0), (9, 42, 0)]
        pole_indices = [core.add_point(sketch, pole) for pole in poles]
        core.add_bspline(
            sketch,
            {
                "poles": pole_indices,
                "degree": 3,
                "knots": [0.0, 0.5, 1.0],
                "multiplicities": [4, 1, 4],
                "weights": [1.0] * 5,
                "periodic": False,
            },
        )
        core.solve(sketch, recompute=True)
        panel = taskpanel.SketchTaskPanel(sketch)
        panel.open()
        try:
            dialog = panel.trimex_dialog

            # On a short line a click on its middle selects the line, not
            # one of its end points.  Ctrl+click on the endpoint then selects
            # the line and that endpoint together, and Trimex opens.
            panel._select()
            position = screen_of((5, 0, 0))
            panel._on_mouse(FakeInfo(position))
            panel._on_mouse(FakeInfo(position, state="UP"))
            assert panel.selected_segments == [0], (
                panel.selected_points,
                panel.selected_segments,
            )
            end_position = screen_of((10, 0, 0))
            panel._on_mouse(FakeInfo(end_position, ctrl=True))
            panel._on_mouse(FakeInfo(end_position, ctrl=True, state="UP"))
            assert panel.selected_points == [second], panel.selected_points
            assert panel.selected_segments == [0], panel.selected_segments
            assert panel.trimex_selection() is True
            assert not dialog.isHidden()
            assert panel._trimex_info["kind"] == "Segment"
            assert panel._trimex_info["index"] == 0
            dialog.cancel_button.click()
            assert dialog.isHidden()

            # The endpoint alone also still opens the dialog for the line.
            panel._select(points=[second])
            assert panel.trimex_selection() is True
            assert panel._trimex_info["kind"] == "Segment"
            dialog.cancel_button.click()
            assert dialog.isHidden()

            # The explicit line and end point pair still opens.
            panel._select(points=[second], segments=[0])
            assert panel.trimex_selection() is True
            dialog.cancel_button.click()

            # A just-drawn line can still be trimmed: pressing Trimex ends
            # the running Line tool and opens the dialog.
            panel._set_tool("line")
            panel._select(points=[second], segments=[0])
            assert panel.trimex_selection() is True
            assert panel.tool is None
            assert not dialog.isHidden()
            dialog.cancel_button.click()
            assert dialog.isHidden()

            # An arc end point alone and with its arc opens.
            panel._select(points=[arc_end])
            assert panel.trimex_selection() is True
            assert panel._trimex_info["kind"] == "Arc"
            assert panel._trimex_preview is not None
            dialog.cancel_button.click()
            panel._select(points=[arc_end], arcs=[0])
            assert panel.trimex_selection() is True
            assert panel._trimex_info["kind"] == "Arc"
            dialog.cancel_button.click()

            # An open B-spline end pole alone opens too.
            panel._select(points=[pole_indices[-1]])
            assert panel.trimex_selection() is True
            assert panel._trimex_info["kind"] == "BSpline"
            assert panel._trimex_info["endpoint"] == "end"
            assert panel._trimex_preview is not None
            dialog.cancel_button.click()
            assert dialog.isHidden()

            # A click on a dense curve can select a pole first; the pole plus
            # the end pole still names the end of the same open B-spline.
            panel._select(points=[pole_indices[2], pole_indices[-1]])
            assert panel.trimex_selection() is True
            assert panel._trimex_info["kind"] == "BSpline"
            assert panel._trimex_info["endpoint"] == "end"
            dialog.cancel_button.click()
            assert dialog.isHidden()

            # An explicit B-spline with a control point and its end point
            # opens, just like the same points without the element row.
            panel._select(points=[pole_indices[2], pole_indices[-1]], bsplines=[0])
            assert panel.trimex_selection() is True
            assert panel._trimex_info["kind"] == "BSpline"
            assert panel._trimex_info["endpoint"] == "end"
            dialog.cancel_button.click()
            assert dialog.isHidden()

            # An explicit B-spline and end point opens and applies.
            panel._select(points=[pole_indices[-1]], bsplines=[0])
            assert panel.trimex_selection() is True
            undo_before = document.UndoCount
            dialog.amount_spin.setValue(2.0)
            dialog.apply_button.click()
            assert document.UndoCount == undo_before + 1
            assert dialog.isHidden()
            assert panel._trimex_info is None
            assert "Extended the selected B-spline by 2" in panel.status.text(), (
                panel.status.text()
            )
        finally:
            panel.reject()
    finally:
        App.closeDocument(document.Name)


def test_knot_dialog_creates_closed_bspline_in_one_undo_step():
    """The 3D Knot dialog floats, asks for type/tightness/size and creates on OK."""
    document = App.newDocument("panel_knot_dialog")
    document.UndoMode = 1
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        assert panel.start_knot_tool() is True
        dialog = panel.knot_dialog
        assert dialog.parent() is panel.form
        assert dialog.isWindow() and not dialog.isModal()
        assert not dialog.isHidden()
        assert dialog.type_combo.count() == 2, dialog.type_combo.count()
        assert dialog.type_combo.itemText(0) == "Simple overhand knot"
        assert dialog.type_combo.itemData(0) == "overhand"
        assert dialog.type_combo.itemText(1) == "Monkey's Fist knot"
        assert dialog.type_combo.itemData(1) == "monkeys_fist"
        assert abs(dialog.tightness_spin.value() - 1.0) < 1e-9
        assert abs(dialog.size_spin.value() - 20.0) < 1e-9
        assert set(dialog.values()) == {
            "kind",
            "tightness",
            "size",
            "open_ends",
        }
        assert dialog.open_check.isChecked() is False

        undo_before = document.UndoCount
        dialog.ok_button.click()
        assert dialog.isHidden()
        assert panel._knot_open is False
        assert document.UndoCount == undo_before + 1, (
            undo_before,
            document.UndoCount,
        )
        assert len(core.bsplines(sketch)) == 1
        entry = core.bsplines(sketch)[0]
        assert entry["periodic"] is True, entry
        assert entry["degree"] == 3, entry
        shape = core.bspline_shape(sketch, 0)
        assert shape is not None and shape.isClosed() and shape.isValid()
        box = shape.BoundBox
        assert abs(max(box.XLength, box.YLength, box.ZLength) - 20.0) < 1e-3
        assert box.ZLength > 3.0, box.ZLength
        assert panel.selected_bsplines == [0], panel.selected_bsplines
        assert "Created a simple overhand knot B-spline" in panel.status.text(), (
            panel.status.text()
        )

        document.undo()
        document.recompute()
        panel._update_ui()
        assert core.bsplines(sketch) == []
        assert len(sketch.Points) == 0
        idle_undo = document.UndoCount

        # Cancel leaves the sketch unchanged and closes the dialog.
        assert panel.start_knot_tool() is True
        dialog.tightness_spin.setValue(2.5)
        dialog.size_spin.setValue(5.0)
        dialog.cancel_button.click()
        assert dialog.isHidden()
        assert panel._knot_open is False
        assert "cancelled" in panel.status.text().lower(), panel.status.text()
        assert core.bsplines(sketch) == []
        assert document.UndoCount == idle_undo

        # Escape (reject) cancels as well.
        assert panel.start_knot_tool() is True
        dialog.reject()
        assert dialog.isHidden()
        assert panel._knot_open is False
        assert core.bsplines(sketch) == []
        assert document.UndoCount == idle_undo

        # Custom tightness and size are used and the dialog closes on OK.
        assert panel.start_knot_tool() is True
        dialog.tightness_spin.setValue(2.5)
        dialog.size_spin.setValue(5.0)
        dialog.ok_button.click()
        assert dialog.isHidden()
        assert panel._knot_open is False
        assert len(core.bsplines(sketch)) == 1
        shape = core.bspline_shape(sketch, 0)
        box = shape.BoundBox
        assert abs(max(box.XLength, box.YLength, box.ZLength) - 5.0) < 1e-3
        assert dialog.result() == QtWidgets.QDialog.DialogCode.Accepted
        status = panel.status.text()
        assert "size 5" in status and "tightness factor 2.5" in status, status
        document.undo()
        document.recompute()
        panel._update_ui()
        assert len(core.bsplines(sketch)) == 0

        # Starting a tool, selecting, or an outside undo closes the dialog.
        assert panel.start_knot_tool() is True
        panel._set_tool("line")
        assert dialog.isHidden() and panel._knot_open is False
        panel._set_tool(None)
        assert panel.start_knot_tool() is True
        panel._select()
        assert dialog.isHidden() and panel._knot_open is False
        assert panel.start_knot_tool() is True
        panel._follow_document()
        assert dialog.isHidden() and panel._knot_open is False

        # Opening the dialog again brings the same floating window back.
        assert panel.start_knot_tool() is True
        assert not dialog.isHidden()
        assert panel.start_knot_tool() is True
        assert not dialog.isHidden()
        panel._select()
        assert dialog.isHidden()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_knot_edit_from_toolbar_list_and_view_is_one_undo_step():
    """A created knot reopens prefilled, updates in place and cancels safely."""
    document = App.newDocument("panel_knot_edit")
    document.UndoMode = 1
    sketch = core.create(document)
    summary = core.add_knot(sketch, tightness=1.0, size=20.0)
    assert summary["index"] == 0
    pole_indices = core.bspline_poles(sketch, 0)
    point_count = len(sketch.Points)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        dialog = panel.knot_dialog

        # Toolbar with the knot selected opens the dialog in edit mode.
        panel._select(bsplines=[0])
        assert panel.start_knot_tool() is True
        assert not dialog.isHidden()
        assert dialog.windowTitle() == "Edit 3D Knot"
        assert panel._knot_edit_index == 0
        values = dialog.values()
        assert values["kind"] == "overhand"
        assert abs(values["tightness"] - 1.0) < 1e-9
        assert abs(values["size"] - 20.0) < 1e-9
        assert values["open_ends"] is False
        assert dialog.open_check.isChecked() is False

        # Cancel leaves the knot, its values and the undo count unchanged.
        undo_before = document.UndoCount
        dialog.tightness_spin.setValue(2.5)
        dialog.size_spin.setValue(8.0)
        dialog.open_check.setChecked(True)
        dialog.cancel_button.click()
        assert dialog.isHidden()
        assert panel._knot_open is False
        assert panel._knot_edit_index is None
        assert "cancelled" in panel.status.text().lower(), panel.status.text()
        entry = core.bsplines(sketch)[0]
        assert entry["periodic"] is True
        info = core.knot_info(sketch, 0)
        assert info["open_ends"] is False
        assert abs(info["size"] - 20.0) < 1e-9
        assert document.UndoCount == undo_before

        # OK updates the same B-spline and pole points in one undo step.
        panel._select(bsplines=[0])
        assert panel.start_knot_tool() is True
        dialog.tightness_spin.setValue(2.5)
        dialog.size_spin.setValue(8.0)
        dialog.open_check.setChecked(True)
        dialog.ok_button.click()
        assert dialog.isHidden()
        assert panel._knot_open is False
        assert panel._knot_edit_index is None
        assert document.UndoCount == undo_before + 1, (
            undo_before,
            document.UndoCount,
        )
        assert len(core.bsplines(sketch)) == 1
        entry = core.bsplines(sketch)[0]
        assert entry["periodic"] is False, entry
        assert core.bspline_poles(sketch, 0) == pole_indices
        assert len(sketch.Points) == point_count
        shape = core.bspline_shape(sketch, 0)
        assert shape is not None and not shape.isClosed() and shape.isValid()
        box = shape.BoundBox
        assert abs(max(box.XLength, box.YLength, box.ZLength) - 8.0) < 1e-3
        info = core.knot_info(sketch, 0)
        assert info["open_ends"] is True
        assert abs(info["tightness"] - 2.5) < 1e-9
        assert abs(info["size"] - 8.0) < 1e-9
        assert panel.selected_bsplines == [0], panel.selected_bsplines
        status = panel.status.text()
        assert "Updated a simple overhand knot B-spline" in status, status
        assert "open ends" in status and "size 8" in status, status

        # Undo restores the closed knot and its old stored values.
        document.undo()
        document.recompute()
        panel._update_ui()
        entry = core.bsplines(sketch)[0]
        assert entry["periodic"] is True, entry
        info = core.knot_info(sketch, 0)
        assert info["open_ends"] is False
        assert abs(info["size"] - 20.0) < 1e-9
        shape = core.bspline_shape(sketch, 0)
        assert shape is not None and shape.isClosed() and shape.isValid()

        # Double-clicking the element-list row opens the same edit dialog.
        panel._select(bsplines=[0])
        row_item = None
        for row in range(panel.element_list.count()):
            item = panel.element_list.item(row)
            if item.data(taskpanel._ELEMENT_ROLE) == ("BSpline", 0):
                row_item = item
                break
        assert row_item is not None
        panel.element_list.itemDoubleClicked.emit(row_item)
        for _attempt in range(200):
            _app.processEvents()
            if panel._knot_open:
                break
            time.sleep(0.001)
        assert panel._knot_open is True
        assert dialog.windowTitle() == "Edit 3D Knot"
        assert dialog.open_check.isChecked() is False
        assert abs(dialog.size_spin.value() - 20.0) < 1e-9
        undo_before = document.UndoCount
        dialog.size_spin.setValue(15.0)
        dialog.ok_button.click()
        assert dialog.isHidden()
        assert document.UndoCount == undo_before + 1
        shape = core.bspline_shape(sketch, 0)
        assert shape is not None and shape.isClosed() and shape.isValid()
        box = shape.BoundBox
        assert abs(max(box.XLength, box.YLength, box.ZLength) - 15.0) < 1e-3

        # Double-clicking the knot curve in the view also opens the edit dialog.
        panel._select()
        target = None
        for point in core.bspline_curve_points(sketch, 0):
            screen = screen_of(point)
            hit = panel._hit_at(screen)
            if hit is not None and (
                hit == ("bspline", 0)
                or (
                    hit[0] == "point"
                    and hit[1] in core.bspline_poles(sketch, 0)
                )
            ):
                target = (float(screen[0]), float(screen[1]))
                break
        assert target is not None
        panel._on_mouse(FakeInfo(target))
        panel._on_mouse(FakeInfo(target, state="UP"))
        panel._on_mouse(FakeInfo(target))
        panel._on_mouse(FakeInfo(target, state="UP"))
        for _attempt in range(200):
            _app.processEvents()
            if panel._knot_open:
                break
            time.sleep(0.001)
        assert panel._knot_open is True, panel.status.text()
        assert dialog.windowTitle() == "Edit 3D Knot"
        assert abs(dialog.size_spin.value() - 15.0) < 1e-9
        undo_before = document.UndoCount
        dialog.size_spin.setValue(10.0)
        dialog.open_check.setChecked(True)
        dialog.ok_button.click()
        assert dialog.isHidden()
        assert document.UndoCount == undo_before + 1
        entry = core.bsplines(sketch)[0]
        assert entry["periodic"] is False, entry
        shape = core.bspline_shape(sketch, 0)
        assert shape is not None and not shape.isClosed() and shape.isValid()
        box = shape.BoundBox
        assert abs(max(box.XLength, box.YLength, box.ZLength) - 10.0) < 1e-3
        assert len(core.bsplines(sketch)) == 1
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_monkey_fist_knot_from_dialog_supports_closed_and_open_ends():
    """The dialog creates, opens and edits a Monkey's Fist in place."""
    document = App.newDocument("panel_knot_monkey")
    document.UndoMode = 1
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        dialog = panel.knot_dialog
        assert panel.start_knot_tool() is True
        combo = dialog.type_combo
        assert combo.count() == 2
        index = combo.findData("monkeys_fist")
        assert index >= 0
        assert combo.itemText(index) == "Monkey's Fist knot"
        combo.setCurrentIndex(index)
        dialog.tightness_spin.setValue(2.0)
        dialog.size_spin.setValue(12.0)
        assert dialog.values() == {
            "kind": "monkeys_fist",
            "tightness": 2.0,
            "size": 12.0,
            "open_ends": False,
        }, dialog.values()

        undo_before = document.UndoCount
        dialog.ok_button.click()
        assert dialog.isHidden()
        assert document.UndoCount == undo_before + 1
        assert len(core.bsplines(sketch)) == 1
        entry = core.bsplines(sketch)[0]
        assert entry["periodic"] is True, entry
        assert entry["degree"] == 3
        shape = core.bspline_shape(sketch, 0)
        assert shape is not None and shape.isClosed() and shape.isValid()
        box = shape.BoundBox
        assert abs(max(box.XLength, box.YLength, box.ZLength) - 12.0) < 1e-3
        assert min(box.XLength, box.YLength, box.ZLength) > 9.0, box
        info = core.knot_info(sketch, 0)
        assert info["kind"] == "monkeys_fist"
        assert info["label"] == "Monkey's Fist knot"
        assert info["open_ends"] is False
        assert abs(info["tightness"] - 2.0) < 1e-9
        assert abs(info["size"] - 12.0) < 1e-9
        status = panel.status.text().lower()
        assert "created a monkey's fist" in status, status
        assert "closed ends" in status and "tightness factor 2" in status, status
        poles = core.bspline_poles(sketch, 0)
        point_count = len(sketch.Points)

        # The same dialog edits the Monkey's Fist in place as an open curve.
        panel._select(bsplines=[0])
        assert panel.start_knot_tool() is True
        assert dialog.windowTitle() == "Edit 3D Knot"
        assert panel._knot_edit_index == 0
        values = dialog.values()
        assert values["kind"] == "monkeys_fist"
        assert abs(values["tightness"] - 2.0) < 1e-9
        assert abs(values["size"] - 12.0) < 1e-9
        assert values["open_ends"] is False
        dialog.tightness_spin.setValue(0.5)
        dialog.size_spin.setValue(18.0)
        dialog.open_check.setChecked(True)
        undo_before = document.UndoCount
        dialog.ok_button.click()
        assert dialog.isHidden()
        assert document.UndoCount == undo_before + 1
        assert core.bspline_poles(sketch, 0) == poles
        assert len(sketch.Points) == point_count
        entry = core.bsplines(sketch)[0]
        assert entry["periodic"] is False, entry
        shape = core.bspline_shape(sketch, 0)
        assert shape is not None and not shape.isClosed() and shape.isValid()
        box = shape.BoundBox
        assert abs(max(box.XLength, box.YLength, box.ZLength) - 18.0) < 1e-3
        info = core.knot_info(sketch, 0)
        assert info["kind"] == "monkeys_fist" and info["open_ends"] is True
        assert abs(info["tightness"] - 0.5) < 1e-9
        assert abs(info["size"] - 18.0) < 1e-9
        status = panel.status.text().lower()
        assert "updated a monkey's fist" in status, status
        assert "open ends" in status and "size 18" in status, status

        # Switching the edited knot back to a closed overhand knot keeps
        # the same pole points.
        panel._select(bsplines=[0])
        assert panel.start_knot_tool() is True
        combo.setCurrentIndex(combo.findData("overhand"))
        dialog.open_check.setChecked(False)
        dialog.tightness_spin.setValue(1.0)
        dialog.size_spin.setValue(20.0)
        undo_before = document.UndoCount
        dialog.ok_button.click()
        assert dialog.isHidden()
        assert document.UndoCount == undo_before + 1
        assert core.bspline_poles(sketch, 0) == poles
        entry = core.bsplines(sketch)[0]
        assert entry["periodic"] is True, entry
        shape = core.bspline_shape(sketch, 0)
        assert shape is not None and shape.isClosed() and shape.isValid()
        box = shape.BoundBox
        assert abs(max(box.XLength, box.YLength, box.ZLength) - 20.0) < 1e-3
        info = core.knot_info(sketch, 0)
        assert info["kind"] == "overhand" and info["open_ends"] is False
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_toolbar_knot_edit_accepts_control_point_paste_and_scaled_knot():
    """Selecting a knot by its control points or scaling it still edits it."""
    document = App.newDocument("panel_knot_selection_edit")
    document.UndoMode = 1
    sketch = core.create(document)
    core.add_knot(sketch, tightness=1.0, size=20.0)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        dialog = panel.knot_dialog

        # A plain view click selects one of the knot's control points.
        target = None
        for point in core.bspline_curve_points(sketch, 0):
            screen = screen_of(point)
            hit = panel._hit_at(screen)
            if hit is not None and hit[0] == "point":
                if hit[1] in core.bspline_poles(sketch, 0):
                    target = (float(screen[0]), float(screen[1]))
                    break
        assert target is not None
        panel._on_mouse(FakeInfo(target))
        panel._on_mouse(FakeInfo(target, state="UP"))
        assert panel.selected_points and panel.selected_bsplines == []
        assert panel.start_knot_tool() is True
        assert not dialog.isHidden()
        assert dialog.windowTitle() == "Edit 3D Knot"
        assert panel._knot_edit_index == 0
        dialog.cancel_button.click()
        assert dialog.isHidden()

        # A paste-like selection holds the knot B-spline and its pole points.
        pole_indices = core.bspline_poles(sketch, 0)
        panel._select(points=pole_indices, bsplines=[0])
        assert panel.start_knot_tool() is True
        assert dialog.windowTitle() == "Edit 3D Knot"
        assert panel._knot_edit_index == 0
        dialog.cancel_button.click()

        # Unrelated geometry is refused instead of opening a blank dialog.
        other = core.add_point(sketch, (40.0, 0.0, 0.0))
        panel._select(points=[other])
        assert panel.start_knot_tool() is False
        assert dialog.isHidden()
        assert "select one knot" in panel.status.text().lower(), panel.status.text()

        # After a scale the edit dialog shows the current scaled size.
        core.scale_selection(
            sketch,
            bsplines=[0],
            anchor=(0.0, 0.0, 0.0),
            factors=2.0,
            axes="world",
        )
        panel._select(bsplines=[0])
        assert panel.start_knot_tool() is True
        assert dialog.windowTitle() == "Edit 3D Knot"
        assert abs(dialog.size_spin.value() - 40.0) < 1e-3, dialog.size_spin.value()
        dialog.cancel_button.click()
        assert dialog.isHidden()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_scale_selection_scales_multi_selected_ungrouped_geometry():
    """Multi-selected ungrouped elements scale together in one undo step."""
    document = App.newDocument("panel_scale_multi")
    document.UndoMode = 1
    sketch = core.create(document)
    try:
        def same_point(actual, expected):
            return all(
                abs(float(a) - float(b)) < 1e-6
                for a, b in zip(actual, expected)
            )
        for x, y in ((0, 0), (10, 0), (0, 5), (10, 5)):
            core.add_point(sketch, (x, y, 0))
        core.add_segment(sketch, 0, 1)
        core.add_segment(sketch, 2, 3)
        core.add_point(sketch, (50, 0, 0))
        core.add_point(sketch, (60, 0, 0))
        core.add_segment(sketch, 4, 5)
        core.solve(sketch, recompute=True)

        class RecordingProxy:
            working_plane = True

            def __init__(self):
                self.preview_silhouette = None

            def set_preview_silhouette(self, entries):
                self.preview_silhouette = entries

        proxy = RecordingProxy()
        panel = taskpanel.SketchTaskPanel(sketch)
        panel._view_proxy = lambda: proxy
        panel.open()
        try:
            panel._select(segments=[0, 1])
            assert panel.scale_selection() is True
            dialog = panel.scale_dialog
            for spin, value in zip(
                (dialog.anchor_x, dialog.anchor_y, dialog.anchor_z),
                (5.0, 2.5, 0.0),
            ):
                assert abs(spin.value() - value) < 1e-6, spin.value()
            assert proxy.preview_silhouette
            dialog.factor_spin.setValue(2.0)
            undo_before = document.UndoCount
            dialog.apply_button.click()
            assert document.UndoCount == undo_before + 1
            assert dialog.isHidden()
            assert panel._scale_group_id is None
            assert "Scaled selection" in panel.status.text(), panel.status.text()
            for actual, wanted in zip(
                [tuple(float(c) for c in point) for point in sketch.Points[:4]],
                ((-5, -2.5, 0), (15, -2.5, 0), (-5, 7.5, 0), (15, 7.5, 0)),
            ):
                assert all(abs(a - b) < 1e-6 for a, b in zip(actual, wanted)), (
                    actual,
                    wanted,
                )
            assert same_point(sketch.Points[4], (50, 0, 0))
            assert same_point(sketch.Points[5], (60, 0, 0))
            document.undo()
            document.recompute()
            panel._update_ui()
            assert same_point(sketch.Points[0], (0, 0, 0))
            assert same_point(sketch.Points[3], (10, 5, 0))
        finally:
            panel.reject()
    finally:
        App.closeDocument(document.Name)


def test_scale_selection_uses_box_selected_geometry():
    """A box selection of ungrouped geometry opens and applies the Scale tool."""
    document = App.newDocument("panel_scale_box")
    sketch = core.create(document)

    def same_point(actual, expected):
        return all(
            abs(float(a) - float(b)) < 1e-6
            for a, b in zip(actual, expected)
        )
    for x, y in ((0, 0), (10, 0), (10, 5), (0, 5)):
        core.add_point(sketch, (x, y, 0))
    for start, end in ((0, 1), (1, 2), (2, 3), (3, 0)):
        core.add_segment(sketch, start, end)
    core.add_point(sketch, (50, 50, 0))
    core.add_point(sketch, (60, 50, 0))
    core.add_segment(sketch, 4, 5)
    core.solve(sketch, recompute=True)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        drag(panel, (-30, 30, 0), (30, -30, 0))
        assert panel.selected_segments == [0, 1, 2, 3], panel.selected_segments
        assert panel.selected_points == [], panel.selected_points
        assert panel.scale_selection() is True
        dialog = panel.scale_dialog
        assert abs(dialog.anchor_x.value() - 5.0) < 1e-6
        assert abs(dialog.anchor_y.value() - 2.5) < 1e-6
        dialog.factor_spin.setValue(2.0)
        dialog.apply_button.click()
        assert dialog.isHidden()
        assert "Scaled selection" in panel.status.text(), panel.status.text()
        for actual, wanted in zip(
            [tuple(float(c) for c in point) for point in sketch.Points[:4]],
            ((-5, -2.5, 0), (15, -2.5, 0), (15, 7.5, 0), (-5, 7.5, 0)),
        ):
            assert all(abs(a - b) < 1e-6 for a, b in zip(actual, wanted)), (
                actual,
                wanted,
            )
        assert same_point(sketch.Points[4], (50, 50, 0))
        assert same_point(sketch.Points[5], (60, 50, 0))
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_scale_selection_scales_a_box_selected_helix_in_the_panel():
    """A box selection containing a helix previews, applies and undoes the scale."""
    document = App.newDocument("panel_scale_helix_box")
    document.UndoMode = 1
    sketch = core.create(document)
    try:
        def same_point(actual, expected):
            return all(
                abs(float(a) - float(b)) < 1e-5
                for a, b in zip(actual, expected)
            )

        first = core.add_point(sketch, (0, 0, 0))
        second = core.add_point(sketch, (100, 0, 0))
        segment = core.add_segment(sketch, first, second)
        index, message = core.add_helix(
            sketch,
            {
                "kind": "path",
                "path": [["Segment", segment, False]],
                "hand": "Right",
                "pitch": 20.0,
                "start_radius": 10.0,
                "end_radius": 10.0,
            },
        )
        assert index == 0 and message == "", (index, message)
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage
        before_points = [tuple(float(c) for c in point) for point in sketch.Points]
        before_curve = [
            tuple(float(c) for c in point)
            for point in core.helix_curve_points(sketch, 0)
        ]

        class RecordingProxy:
            working_plane = True

            def __init__(self):
                self.preview_silhouette = None

            def set_preview_silhouette(self, entries):
                self.preview_silhouette = entries

        proxy = RecordingProxy()
        panel = taskpanel.SketchTaskPanel(sketch)
        panel._view_proxy = lambda: proxy
        panel.open()
        try:
            drag(panel, (-20, 20, 0), (120, -20, 0))
            assert panel.selected_helices == [0], panel.selection_label.text()
            assert panel.scale_selection() is True
            dialog = panel.scale_dialog
            assert panel._scale_group_id == 0
            assert abs(dialog.anchor_x.value() - 50.0) < 1e-6
            assert abs(dialog.anchor_y.value()) < 1e-6
            assert abs(dialog.anchor_z.value()) < 1e-6
            assert proxy.preview_silhouette, proxy.preview_silhouette
            assert any(
                len(entry[0]) == len(before_curve) for entry in proxy.preview_silhouette
            ), [len(entry[0]) for entry in proxy.preview_silhouette[:8]]

            dialog.factor_spin.setValue(2.0)
            assert [tuple(float(c) for c in point) for point in sketch.Points] == before_points
            undo_before = document.UndoCount
            dialog.apply_button.click()
            assert dialog.isHidden()
            assert panel._scale_group_id is None
            assert proxy.preview_silhouette is None
            assert document.UndoCount == undo_before + 1
            assert "Scaled selection" in panel.status.text(), panel.status.text()
            anchor = (50.0, 0.0, 0.0)
            after_points = [tuple(float(c) for c in point) for point in sketch.Points]
            for actual, old in zip(after_points, before_points):
                wanted = tuple(
                    anchor[axis] + 2.0 * (old[axis] - anchor[axis])
                    for axis in range(3)
                )
                assert same_point(actual, wanted), (actual, wanted)
            after_curve = [
                tuple(float(c) for c in point)
                for point in core.helix_curve_points(sketch, 0)
            ]
            assert len(after_curve) == len(before_curve)
            for actual, old in zip(after_curve, before_curve):
                wanted = tuple(
                    anchor[axis] + 2.0 * (old[axis] - anchor[axis])
                    for axis in range(3)
                )
                assert same_point(actual, wanted), (actual, wanted)
            assert abs(core.helix_parameters(sketch, 0)["pitch"] - 40.0) < 1e-4

            document.undo()
            document.recompute()
            panel._update_ui()
            restored = [tuple(float(c) for c in point) for point in sketch.Points]
            for actual, old in zip(restored, before_points):
                assert same_point(actual, old), (actual, old)
            restored_curve = [
                tuple(float(c) for c in point)
                for point in core.helix_curve_points(sketch, 0)
            ]
            assert len(restored_curve) == len(before_curve)
            for actual, old in zip(restored_curve, before_curve):
                assert same_point(actual, old), (actual, old)
            assert abs(core.helix_parameters(sketch, 0)["pitch"] - 20.0) < 1e-4
        finally:
            panel.reject()
    finally:
        App.closeDocument(document.Name)


def test_scale_selection_refuses_a_constrained_helix_in_the_panel():
    """A constraint on the helix mother line refuses the scale in the panel."""
    document = App.newDocument("panel_scale_helix_constraint")
    sketch = core.create(document)
    try:
        first = core.add_point(sketch, (0, 0, 0))
        second = core.add_point(sketch, (100, 0, 0))
        segment = core.add_segment(sketch, first, second)
        index, message = core.add_helix(
            sketch,
            {
                "kind": "path",
                "path": [["Segment", segment, False]],
                "hand": "Right",
                "pitch": 20.0,
                "start_radius": 10.0,
                "end_radius": 10.0,
            },
        )
        assert index == 0 and message == "", (index, message)
        core.add_constraint(
            sketch, {"type": "Distance", "refs": [segment], "value": 100.0}
        )
        core.solve(sketch, recompute=True)
        panel = taskpanel.SketchTaskPanel(sketch)
        panel.open()
        try:
            panel._select(helices=[0])
            assert panel.scale_selection() is False
            assert "constraint" in panel.status.text().lower(), panel.status.text()
            assert panel.scale_dialog.isHidden()
        finally:
            panel.reject()
    finally:
        App.closeDocument(document.Name)


def test_scale_selection_refuses_ungrouped_constrained_geometry_in_the_panel():
    """A user constraint on selected ungrouped geometry refuses the scale."""
    document = App.newDocument("panel_scale_constrained")
    sketch = core.create(document)
    try:
        first = core.add_point(sketch, (0, 0, 0))
        second = core.add_point(sketch, (10, 0, 0))
        core.add_segment(sketch, first, second)
        core.add_constraint(
            sketch, {"type": "Lock", "refs": [first], "value": [0.0, 0.0, 0.0]}
        )
        core.solve(sketch, recompute=True)
        panel = taskpanel.SketchTaskPanel(sketch)
        panel.open()
        try:
            panel._select(segments=[0])
            assert panel.scale_selection() is False
            assert "constraints" in panel.status.text().lower(), panel.status.text()
            assert panel.scale_dialog.isHidden()
        finally:
            panel.reject()
    finally:
        App.closeDocument(document.Name)


def test_ellipse_elements_show_select_copy_and_delete_in_the_panel():
    """Ellipses have rows, selection labels, copy/paste and delete in the panel."""
    document = App.newDocument("panel_ellipse_elements")
    try:
        sketch = core.create(document)
        centre = core.add_point(sketch, (0, 0, 0))
        major = core.add_point(sketch, (5, 0, 0))
        minor = core.add_point(sketch, (0, 2, 0))
        core.add_ellipse(
            sketch,
            {
                "center": centre,
                "major": major,
                "minor": minor,
                "start": 0.0,
                "end": 2.0 * math.pi,
                "closed": True,
            },
        )
        core.solve(sketch, recompute=True)
        edges = sketch.Shape.Edges
        assert len(edges) == 1 and "Ellipse" in edges[0].Curve.TypeId, edges
        panel = taskpanel.SketchTaskPanel(sketch)
        panel.open()
        try:
            rows = [
                panel.element_list.item(row).text()
                for row in range(panel.element_list.count())
            ]
            assert any("Ellipse E1" in row for row in rows), rows
            panel._select(ellipses=[0])
            assert "ellipse" in panel._selection_summary().lower()

            panel._toggle_construction()
            assert core.construction(sketch, "Ellipse") == [True]
            panel._select(ellipses=[0])
            panel._toggle_construction()
            assert core.construction(sketch, "Ellipse") == [False]

            snapshot = core.copy_elements(sketch, ellipses=[0])
            assert snapshot is not None and len(snapshot["ellipses"]) == 1
            pasted = core.paste_elements(sketch, snapshot)
            assert pasted["ellipses"] == [1], pasted
            panel._select(ellipses=[1])
            panel._delete_key()
            assert len(core.ellipses(sketch)) == 1, core.ellipses(sketch)
            assert len(sketch.Points) == 3, [tuple(p) for p in sketch.Points]
            panel._select(ellipses=[0])
            panel._delete_key()
            assert core.ellipses(sketch) == []
            assert len(sketch.Points) == 0, [tuple(p) for p in sketch.Points]
        finally:
            panel.reject()
    finally:
        App.closeDocument(document.Name)


def test_group_center_construction_point_selects_and_drags_group():
    """The group centre is a selectable construction point that moves the group."""
    document = App.newDocument("panel_group_center")
    try:
        sketch = core.create(document)
        for x, y in ((0, 0), (10, 0), (10, 5), (0, 5)):
            core.add_point(sketch, (x, y, 0))
        for start, end in ((0, 1), (1, 2), (2, 3), (3, 0)):
            core.add_segment(sketch, start, end)
        core.solve(sketch, recompute=True)
        panel = taskpanel.SketchTaskPanel(sketch)
        panel.open()
        try:
            panel._select(segments=[0, 1, 2, 3])
            assert panel.group_selection() is True
            assert len(sketch.Points) == 5
            centre = 4
            assert all(
                abs(float(c) - wanted) < 1e-6
                for c, wanted in zip(sketch.Points[centre], (5, 2.5, 0))
            )
            assert core.construction(sketch, "Point")[centre] is True
            assert core.point_group(sketch, centre) == 1
            rows = [
                panel.element_list.item(row).text()
                for row in range(panel.element_list.count())
            ]
            assert "Point P5 (construction) (Group 1)" in rows, rows

            # The centre can be picked in the view for constraints or dragging.
            panel._click_select(screen_of((5, 2.5, 0)))
            assert panel.selected_points == [centre], panel.selection_label.text()
            assert "1 point(s)" in panel.selection_label.text(), panel.selection_label.text()

            before = [tuple(float(c) for c in point) for point in sketch.Points]
            drag(panel, (5, 2.5, 0), (15, 12.5, 0))
            after = [tuple(float(c) for c in point) for point in sketch.Points]
            assert sketch.SolvedOK, sketch.SolverMessage
            shift = tuple(after[centre][axis] - before[centre][axis] for axis in range(3))
            assert abs(shift[0] - 10.0) < 0.5 and abs(shift[1] - 10.0) < 0.5, shift
            for index in range(5):
                assert all(
                    abs(after[index][axis] - before[index][axis] - shift[axis]) < 1e-4
                    for axis in range(3)
                ), (index, before[index], after[index])
            assert abs(after[centre][0] - 15.0) < 0.5
            assert abs(after[centre][1] - 12.5) < 0.5
            assert sketch.DoF == 6, (sketch.DoF, sketch.SolverMessage)
        finally:
            panel.reject()
    finally:
        App.closeDocument(document.Name)


def test_panel_groups_helix_and_selects_the_group_on_the_curve():
    """Grouping a helix includes helpers/mother and double-click selects it."""
    from freecad.Sketch3D import nodes as scene_nodes
    from freecad.Sketch3D import viewprovider

    document = App.newDocument("panel_group_helix")
    try:
        sketch = core.create(document)
        first = core.add_point(sketch, (0, 0, 0))
        second = core.add_point(sketch, (100, 0, 0))
        mother = core.add_segment(sketch, first, second)
        core.add_helix(
            sketch,
            {
                "kind": "path",
                "path": [["Segment", mother, False]],
                "hand": "Right",
                "pitch": 20.0,
                "start_radius": 10.0,
                "end_radius": 10.0,
            },
        )
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage
        entry = core.helices(sketch)[0]
        panel = taskpanel.SketchTaskPanel(sketch)
        panel.open()
        original_prompt = taskpanel._prompt_helix
        calls = []

        def fake_prompt(parent, title, params, options=None, validate=None):
            calls.append(title)
            return None

        taskpanel._prompt_helix = fake_prompt
        try:
            panel._select(helices=[0])
            assert panel.group_selection() is True
            group = core.group_members(sketch, 1)
            assert group["helices"] == [0], group
            assert mother in group["segments"], group
            assert entry["start_line"] in group["segments"], group
            assert entry["end_line"] in group["segments"], group
            assert entry["start_point"] in group["points"], group
            assert entry["end_point"] in group["points"], group
            assert first in group["points"] and second in group["points"], group
            rows = [
                panel.element_list.item(row).text()
                for row in range(panel.element_list.count())
            ]
            assert "Helix H1 (Group 1)" in rows, rows
            assert "Line S1 (P1, P2) (Group 1)" in rows, rows
            assert all("(Group 1)" in row for row in rows if "H1" in row), rows

            view_object = FakeViewObject(sketch)
            proxy = viewprovider.ViewProviderSketch(view_object)
            proxy.attach(view_object)
            try:
                proxy.set_editing(True)
                proxy.refresh()
                colours = scene_colours(proxy.nodes.geometry_root)
                assert any(
                    close_to(colour, scene_nodes.GROUP_COLOR) for colour in colours
                ), colours
            finally:
                proxy.detach()

            # A double click on the grouped curve selects the whole group,
            # not the helix edit dialog.
            target = None
            for point in core.helix_curve_points(sketch, 0):
                screen = screen_of(point)
                if abs(screen[1] - 300.0) > 8.0 and 320.0 < screen[0] < 380.0:
                    target = screen
                    break
            assert target is not None
            assert panel._hit_at(target) == ("helix", 0), panel._hit_at(target)
            panel._select()
            panel._click_select(target)
            assert panel.selected_helices == [0], panel.selected_helices
            panel._click_select(target)
            _app.processEvents()
            assert calls == [], calls
            assert panel.selected_helices == group["helices"], panel.selected_helices
            assert panel.selected_segments == group["segments"], panel.selected_segments
            assert panel.selected_points == group["points"], panel.selected_points
            assert "Selected all of Group 1." in panel.status.text(), panel.status.text()

            assert panel.ungroup_selection() is True
            assert core.groups(sketch) == []
            assert core.group_membership(sketch, "Helix") == [0]
            rows = [
                panel.element_list.item(row).text()
                for row in range(panel.element_list.count())
            ]
            assert not any("(Group 1)" in row for row in rows), rows
        finally:
            taskpanel._prompt_helix = original_prompt
            panel.reject()
    finally:
        App.closeDocument(document.Name)


def test_dragging_a_grouped_helix_or_spiral_curve_moves_its_group():
    """A drag on a grouped helix or spiral curve moves its whole group."""
    document = App.newDocument("panel_drag_group_helix")
    try:
        sketch = core.create(document)
        first = core.add_point(sketch, (0, 0, 0))
        second = core.add_point(sketch, (100, 0, 0))
        mother = core.add_segment(sketch, first, second)
        free = core.add_point(sketch, (170, 60, 0))
        core.add_helix(
            sketch,
            {
                "kind": "path",
                "path": [["Segment", mother, False]],
                "hand": "Right",
                "pitch": 20.0,
                "start_radius": 10.0,
                "end_radius": 10.0,
            },
        )
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage
        group_id = core.group_elements(sketch, helices=[0])
        group = core.group_members(sketch, group_id)
        assert core.point_group(sketch, free) == 0
        panel = taskpanel.SketchTaskPanel(sketch)
        panel.open()
        try:
            target_world = None
            for point in core.helix_curve_points(sketch, 0):
                screen = screen_of(point)
                if (
                    abs(screen[1] - 300.0) > 8.0
                    and 320.0 < screen[0] < 380.0
                    and panel._hit_at(screen) == ("helix", 0)
                ):
                    target_world = tuple(float(c) for c in point)
                    break
            assert target_world is not None
            before = [tuple(float(c) for c in point) for point in sketch.Points]
            curve_before = [
                tuple(float(c) for c in point)
                for point in core.helix_curve_points(sketch, 0)
            ]
            drag(
                panel,
                target_world,
                (
                    target_world[0] + 20.0,
                    target_world[1] + 15.0,
                    target_world[2],
                ),
            )
            assert sketch.SolvedOK, sketch.SolverMessage
            after = [tuple(float(c) for c in point) for point in sketch.Points]
            shift = tuple(
                after[first][axis] - before[first][axis] for axis in range(3)
            )
            assert abs(shift[0] - 20.0) < 0.5 and abs(shift[1] - 15.0) < 0.5, shift
            for index in group["points"]:
                assert all(
                    abs(
                        after[index][axis]
                        - before[index][axis]
                        - shift[axis]
                    ) < 1e-4
                    for axis in range(3)
                ), (index, before[index], after[index], shift)
            curve_after = [
                tuple(float(c) for c in point)
                for point in core.helix_curve_points(sketch, 0)
            ]
            assert len(curve_after) == len(curve_before)
            for old, new in zip(curve_before, curve_after):
                assert all(
                    abs(new[axis] - old[axis] - shift[axis]) < 1e-3
                    for axis in range(3)
                ), (old, new, shift)
            assert all(
                abs(after[free][axis] - before[free][axis]) < 1e-5
                for axis in range(3)
            ), (before[free], after[free])
            assert sketch.DoF == 9, (sketch.DoF, sketch.SolverMessage)

            # An ungrouped helix curve still only selects, and does not drag.
            assert panel.ungroup_selection() is True
            ungrouped_before = [
                tuple(float(c) for c in point) for point in sketch.Points
            ]
            sample = curve_after[len(curve_after) // 3]
            drag(
                panel,
                sample,
                (sample[0] + 20.0, sample[1] + 15.0, sample[2]),
            )
            ungrouped_after = [
                tuple(float(c) for c in point) for point in sketch.Points
            ]
            assert all(
                abs(ungrouped_after[index][axis] - ungrouped_before[index][axis])
                < 1e-9
                for index in range(len(ungrouped_after))
                for axis in range(3)
            ), "the ungrouped helix moved"
        finally:
            panel.reject()

        # A free flat spiral translates with the cursor when its curve is dragged.
        spiral_sketch = core.create(document, name="SpiralDrag")
        centre = core.add_point(spiral_sketch, (10, 20, 0))
        core.add_helix(
            spiral_sketch,
            {
                "kind": "spiral",
                "centre": centre,
                "normal": [0.0, 0.0, 1.0],
                "reference": [0.0, 1.0, 0.0],
                "hand": "Right",
                "pitch": 5.0,
                "start_radius": 5.0,
                "end_radius": 25.0,
            },
        )
        core.solve(spiral_sketch, recompute=True)
        assert spiral_sketch.SolvedOK, spiral_sketch.SolverMessage
        spiral_group = core.group_elements(spiral_sketch, helices=[0])
        members = core.group_members(spiral_sketch, spiral_group)
        spiral_panel = taskpanel.SketchTaskPanel(spiral_sketch)
        spiral_panel.open()
        try:
            target_world = None
            for point in core.helix_curve_points(spiral_sketch, 0):
                screen = screen_of(point)
                if spiral_panel._hit_at(screen) == ("helix", 0):
                    target_world = tuple(float(c) for c in point)
                    break
            assert target_world is not None
            before = [
                tuple(float(c) for c in point) for point in spiral_sketch.Points
            ]
            curve_before = [
                tuple(float(c) for c in point)
                for point in core.helix_curve_points(spiral_sketch, 0)
            ]
            entry_before = core.helices(spiral_sketch)[0]
            drag(
                spiral_panel,
                target_world,
                (
                    target_world[0] - 25.0,
                    target_world[1] + 20.0,
                    target_world[2],
                ),
            )
            assert spiral_sketch.SolvedOK, spiral_sketch.SolverMessage
            after = [
                tuple(float(c) for c in point) for point in spiral_sketch.Points
            ]
            shift = tuple(
                after[centre][axis] - before[centre][axis] for axis in range(3)
            )
            assert abs(shift[0] + 25.0) < 0.5 and abs(shift[1] - 20.0) < 0.5, shift
            for index in members["points"]:
                assert all(
                    abs(
                        after[index][axis]
                        - before[index][axis]
                        - shift[axis]
                    ) < 1e-4
                    for axis in range(3)
                ), (index, before[index], after[index], shift)
            curve_after = [
                tuple(float(c) for c in point)
                for point in core.helix_curve_points(spiral_sketch, 0)
            ]
            assert len(curve_after) == len(curve_before)
            for old, new in zip(curve_before, curve_after):
                assert all(
                    abs(new[axis] - old[axis] - shift[axis]) < 1e-3
                    for axis in range(3)
                ), (old, new, shift)
            entry_after = core.helices(spiral_sketch)[0]
            for key in ("normal", "reference"):
                assert all(
                    abs(float(a) - float(b)) < 1e-6
                    for a, b in zip(entry_before[key], entry_after[key])
                ), (key, entry_before[key], entry_after[key])
            assert spiral_sketch.DoF == 6, (
                spiral_sketch.DoF,
                spiral_sketch.SolverMessage,
            )
        finally:
            spiral_panel.reject()

        # With its centre locked, dragging the spiral curve turns the group.
        locked_sketch = core.create(document, name="SpiralLockedDrag")
        locked_centre = core.add_point(locked_sketch, (0, 0, 0))
        core.add_helix(
            locked_sketch,
            {
                "kind": "spiral",
                "centre": locked_centre,
                "normal": [0.0, 0.0, 1.0],
                "reference": [0.0, 1.0, 0.0],
                "hand": "Right",
                "pitch": 5.0,
                "start_radius": 5.0,
                "end_radius": 25.0,
            },
        )
        core.solve(locked_sketch, recompute=True)
        locked_group = core.group_elements(locked_sketch, helices=[0])
        locked_members = core.group_members(locked_sketch, locked_group)
        assert core.add_constraint(
            locked_sketch,
            {
                "type": "Lock",
                "refs": [locked_centre],
                "value": [0.0, 0.0, 0.0],
            },
        ) is not None
        core.solve(locked_sketch, recompute=True)
        assert locked_sketch.SolvedOK, locked_sketch.SolverMessage
        locked_panel = taskpanel.SketchTaskPanel(locked_sketch)
        locked_panel.open()
        try:
            target_world = None
            for point in core.helix_curve_points(locked_sketch, 0):
                screen = screen_of(point)
                if (
                    locked_panel._hit_at(screen) == ("helix", 0)
                    and math.hypot(point[0], point[1]) > 15.0
                ):
                    target_world = tuple(float(c) for c in point)
                    break
            assert target_world is not None
            before = [
                tuple(float(c) for c in point) for point in locked_sketch.Points
            ]
            curve_before = [
                tuple(float(c) for c in point)
                for point in core.helix_curve_points(locked_sketch, 0)
            ]
            drag(
                locked_panel,
                target_world,
                (
                    target_world[0] + 10.0,
                    target_world[1] + 8.0,
                    target_world[2],
                ),
            )
            assert locked_sketch.SolvedOK, locked_sketch.SolverMessage
            after = [
                tuple(float(c) for c in point) for point in locked_sketch.Points
            ]
            assert math.dist(
                before[locked_centre], after[locked_centre]
            ) < 1e-5, (before[locked_centre], after[locked_centre])
            for first_index in locked_members["points"]:
                for second_index in locked_members["points"]:
                    assert abs(
                        math.dist(before[first_index], before[second_index])
                        - math.dist(after[first_index], after[second_index])
                    ) < 1e-4, (first_index, second_index)
            moved = max(
                math.dist(before[index], after[index])
                for index in locked_members["points"]
            )
            assert moved > 1.0, moved
            curve_after = [
                tuple(float(c) for c in point)
                for point in core.helix_curve_points(locked_sketch, 0)
            ]
            for first_index, second_index in (
                (0, len(curve_before) // 2),
                (0, len(curve_before) - 1),
                (len(curve_before) // 2, len(curve_before) - 1),
            ):
                assert abs(
                    math.dist(curve_before[first_index], curve_before[second_index])
                    - math.dist(curve_after[first_index], curve_after[second_index])
                ) < 1e-3, (first_index, second_index)
            entry = core.helices(locked_sketch)[0]
            normal = tuple(float(c) for c in entry["normal"])
            reference = tuple(float(c) for c in entry["reference"])
            assert abs(abs(normal[2]) - 1.0) < 1e-4, normal
            assert abs(reference[1]) < 0.99, reference
            for row in core.constraints_of(locked_sketch):
                if row.get("type") == "ClockAngle":
                    assert all(
                        abs(float(a) - b) < 1e-5
                        for a, b in zip(row["normal"], normal)
                    ), row
                    assert all(
                        abs(float(a) - b) < 1e-5
                        for a, b in zip(row["reference"], reference)
                    ), row
            assert math.dist(
                curve_after[0], after[entry["start_point"]]
            ) < 1e-3
            assert math.dist(
                curve_after[-1], after[entry["end_point"]]
            ) < 1e-3
            assert locked_sketch.DoF == 3, (
                locked_sketch.DoF,
                locked_sketch.SolverMessage,
            )
        finally:
            locked_panel.reject()
    finally:
        App.closeDocument(document.Name)


def main():
    failures = []
    for name, function in sorted(globals().items()):
        if name.startswith("test_") and callable(function):
            core.forget_last_values()
            core.forget_instructions_open()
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

        # Pressing it again on the locked line unlocks both its ends.
        panel._apply_constraint("Lock")
        assert core.constraints_of(sketch) == [], core.constraints_of(sketch)
        assert panel.constraint_list.count() == 0, panel.constraint_list.count()
        assert not core.fully_constrained(sketch)
        assert core.locked_points(sketch) == set(), core.locked_points(sketch)
        assert "unlocked" in panel.status.text(), panel.status.text()

        # One end alone unlocks just that end; the other stays held.
        panel._select(segments=[0])
        panel._apply_constraint("Lock")
        assert core.locked_points(sketch) == {0, 1}, core.locked_points(sketch)
        panel._select(points=[0])
        panel._apply_constraint("Lock")
        constraints = core.constraints_of(sketch)
        assert len(constraints) == 1, constraints
        assert constraints[0]["refs"] == [1], constraints[0]
        assert constraints[0]["value"] == [10.0, 0.0, 0.0], constraints[0]
        assert core.locked_points(sketch) == {1}, core.locked_points(sketch)
        assert panel.constraint_list.item(0).text() == "Lock P2", (
            panel.constraint_list.item(0).text()
        )
        assert "1 point unlocked" in panel.status.text(), panel.status.text()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_lock_toggles_a_mixed_selection_and_undoes():
    document = App.newDocument("panel_lock_toggle")
    document.UndoMode = 1
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(points=[0])
        panel._apply_constraint("Lock")
        panel._select(points=[0, 1])
        panel._apply_constraint("Lock")
        rows = core.constraints_of(sketch)
        assert [row["refs"] for row in rows] == [[0], [1]], rows
        assert core.fully_constrained(sketch)

        # Every selected point is locked now: the same press frees both.
        panel._apply_constraint("Lock")
        assert core.constraints_of(sketch) == [], core.constraints_of(sketch)
        assert not core.fully_constrained(sketch)
        assert "2 points unlocked" in panel.status.text(), panel.status.text()

        # The unlock is one undo step, with the geometry still in place.
        document.undo()
        assert [row["refs"] for row in core.constraints_of(sketch)] == [
            [0],
            [1],
        ], core.constraints_of(sketch)
        assert core.locked_points(sketch) == {0, 1}
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_lock_tool_unlocks_imported_geometry_for_editing():
    import Part

    document = App.newDocument("panel_lock_imported")
    try:
        sketch = core.create(document)
        line = Part.makeLine(App.Vector(0, 0, 0), App.Vector(10, 0, 0))
        core.import_external_geometry(sketch, [line])
        core.solve(sketch, recompute=True)
        rows = core.constraints_of(sketch)
        assert len(rows) == 1 and rows[0]["type"] == "Lock", rows
        assert rows[0]["refs"] == [0, 1], rows
        assert core.locked_points(sketch) == {0, 1}
        panel = taskpanel.SketchTaskPanel(sketch)
        panel.open()
        try:
            panel._select(segments=[0])
            panel._apply_constraint("Lock")
            assert core.constraints_of(sketch) == [], core.constraints_of(sketch)
            assert core.locked_points(sketch) == set()
            assert "unlocked" in panel.status.text(), panel.status.text()

            # The unlocked imported point can be dragged like drawn geometry.
            panel._select(points=[0])
            drag(panel, (0, 0, 0), (10, 10, 0))
            moved = tuple(sketch.Points[0])
            assert abs(moved[0] - 10.0) < 1e-6, moved
            assert abs(moved[1] - 10.0) < 1e-6, moved
        finally:
            panel.reject()
    finally:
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
    original = taskpanel._prompt_quantity
    asked = []
    answer = {"value": 12.0}

    def stub(*args, **kwargs):
        asked.append(args)
        return (answer["value"], True)

    try:
        taskpanel._prompt_quantity = staticmethod(stub)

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
        assert abs(asked[-1][3] - 2.0) < 1e-9, asked[-1]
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
        taskpanel._prompt_quantity = original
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
    original = taskpanel._prompt_quantity
    answer = {"value": 5.0}

    def stub(*args, **kwargs):
        return (answer["value"], True)

    try:
        taskpanel._prompt_quantity = staticmethod(stub)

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
        taskpanel._prompt_quantity = original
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
    original = taskpanel._prompt_quantity
    asked = []

    def stub(*args, **kwargs):
        asked.append(args)
        return (args[3], True)

    try:
        radius = core.element_radius(sketch, "Arc", 0)
        assert radius is not None and radius > 1e6, radius
        taskpanel._prompt_quantity = staticmethod(stub)
        panel._select(arcs=[0])
        panel._apply_constraint("Radius")
        assert asked, asked
        assert abs(asked[-1][3] - radius) <= 1e-9 * radius, (asked[-1], radius)
        assert asked[-1][5] >= radius, asked[-1]
        assert sketch.SolvedOK, sketch.SolverMessage
        assert abs(core.element_radius(sketch, "Arc", 0) - radius) <= 1e-6 * radius
    finally:
        taskpanel._prompt_quantity = original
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
    original = taskpanel._prompt_quantity
    answer = {"value": 10.0}

    def stub(*args, **kwargs):
        return (answer["value"], True)

    try:
        taskpanel._prompt_quantity = staticmethod(stub)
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
        taskpanel._prompt_quantity = original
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


def test_the_panel_adds_tangent_at_every_joint_of_a_contiguous_chain():
    document = App.newDocument("panel_tangent_chain")
    document.UndoMode = 1
    sketch = core.create(document)
    for position in ((0, 0, 0), (10, 0, 0), (20, 2, 0), (30, 0, 0)):
        core.add_point(sketch, position)
    for start, end in ((0, 1), (1, 2), (2, 3)):
        core.add_segment(sketch, start, end)
    before = [core.segment_length(sketch, index) for index in range(3)]
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        # The selection order does not matter: the chain is read from the ends.
        panel._select(segments=[2, 0, 1])
        panel._apply_constraint("Tangent")
        rows = [
            row for row in core.constraints_of(sketch) if row["type"] == "Tangent"
        ]
        assert len(rows) == 2, rows
        assert sorted(
            (tuple(row["refs"]), tuple(row["kinds"])) for row in rows
        ) == [
            ((0, 1), ("Segment", "Segment")),
            ((1, 2), ("Segment", "Segment")),
        ], rows
        assert sketch.SolvedOK, sketch.SolverMessage
        for first, second in ((0, 1), (1, 2)):
            angle = core.segment_angle(sketch, first, second)
            assert angle is not None, (first, second)
            assert abs(angle[0] - 180.0) < 1e-5, (first, second, angle)
        after = [core.segment_length(sketch, index) for index in range(3)]
        assert all(
            abs(old - new) < 1e-5 for old, new in zip(before, after)
        ), (before, after)
        # The chain turns in its own plane, so it does not tip out of the view.
        assert all(abs(tuple(point)[2]) < 1e-9 for point in sketch.Points)

        # The same chain again adds nothing.
        panel._select(segments=[0, 1, 2])
        panel._apply_constraint("Tangent")
        assert len(
            [row for row in core.constraints_of(sketch) if row["type"] == "Tangent"]
        ) == 2
        assert "already have a Tangent" in panel.status.text(), panel.status.text()

        # One missing joint is filled in without repeating the other row.
        core.remove_constraint(sketch, 1)
        panel._select(segments=[0, 1, 2])
        panel._apply_constraint("Tangent")
        rows = [
            row for row in core.constraints_of(sketch) if row["type"] == "Tangent"
        ]
        assert len(rows) == 2, rows
        assert sketch.SolvedOK, sketch.SolverMessage
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_panel_adds_tangent_at_every_joint_of_a_longer_chain():
    document = App.newDocument("panel_tangent_chain_long")
    document.UndoMode = 1
    sketch = core.create(document)
    for position in (
        (0, 0, 0),
        (10, 0, 0),
        (20, 2, 0),
        (30, 0, 0),
        (40, 2, 0),
    ):
        core.add_point(sketch, position)
    for start, end in ((0, 1), (1, 2), (2, 3), (3, 4)):
        core.add_segment(sketch, start, end)
    before = [core.segment_length(sketch, index) for index in range(4)]
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(segments=[0, 1, 2, 3])
        panel._apply_constraint("Tangent")
        rows = [
            row for row in core.constraints_of(sketch) if row["type"] == "Tangent"
        ]
        assert len(rows) == 3, rows
        assert sketch.SolvedOK, sketch.SolverMessage
        for first, second in ((0, 1), (1, 2), (2, 3)):
            angle = core.segment_angle(sketch, first, second)
            assert angle is not None, (first, second)
            assert abs(angle[0] - 180.0) < 1e-5, (first, second, angle)
        after = [core.segment_length(sketch, index) for index in range(4)]
        assert all(
            abs(old - new) < 1e-5 for old, new in zip(before, after)
        ), (before, after)
        assert all(abs(tuple(point)[2]) < 1e-9 for point in sketch.Points)
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_tangent_chain_can_mix_segments_and_an_arc():
    document = App.newDocument("panel_tangent_chain_arc")
    document.UndoMode = 1
    sketch = core.create(document)
    for position in (
        (0, 0, 0),
        (10, 0, 0),
        (15, 5, 0),
        (10, 10, 0),
        (0, 10, 0),
    ):
        core.add_point(sketch, position)
    core.add_segment(sketch, 0, 1)
    core.add_arc(sketch, 1, 2, 3)
    core.add_segment(sketch, 3, 4)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(segments=[0, 1], arcs=[0])
        panel._apply_constraint("Tangent")
        rows = [
            row for row in core.constraints_of(sketch) if row["type"] == "Tangent"
        ]
        assert len(rows) == 2, rows
        assert sorted(
            (tuple(row["refs"]), tuple(row["kinds"])) for row in rows
        ) == [
            ((0, 0), ("Segment", "Arc")),
            ((0, 1), ("Arc", "Segment")),
        ], rows
        assert all(core.tangent_corners(sketch, row) is not None for row in rows)
        assert sketch.SolvedOK, sketch.SolverMessage
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_tangent_chain_follows_coincident_ends():
    document = App.newDocument("panel_tangent_chain_coincident")
    document.UndoMode = 1
    sketch = core.create(document)
    for position in (
        (0, 0, 0),
        (10, 0, 0),
        (10, 0, 0),
        (20, 2, 0),
        (20, 2, 0),
        (30, 0, 0),
    ):
        core.add_point(sketch, position)
    for start, end in ((0, 1), (2, 3), (4, 5)):
        core.add_segment(sketch, start, end)
    core.add_constraint(sketch, {"type": "Coincident", "refs": [1, 2]})
    core.add_constraint(sketch, {"type": "Coincident", "refs": [3, 4]})
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(segments=[0, 1, 2])
        panel._apply_constraint("Tangent")
        rows = [
            row for row in core.constraints_of(sketch) if row["type"] == "Tangent"
        ]
        assert len(rows) == 2, rows
        assert all(core.tangent_corners(sketch, row) is not None for row in rows)
        assert sketch.SolvedOK, sketch.SolverMessage
        assert len(
            [
                row
                for row in core.constraints_of(sketch)
                if row["type"] == "Coincident"
            ]
        ) == 2
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_tangent_chain_must_be_contiguous():
    document = App.newDocument("panel_tangent_chain_refused")
    document.UndoMode = 1
    sketch = core.create(document)
    for position in (
        (0, 0, 0),
        (10, 0, 0),
        (20, 2, 0),
        (30, 0, 0),
        (40, 10, 0),
        (50, 10, 0),
        (60, 0, 0),
        (62, 0, 0),
    ):
        core.add_point(sketch, position)
    for start, end in ((0, 1), (1, 2), (2, 3), (4, 5), (1, 4)):
        core.add_segment(sketch, start, end)
    core.add_circle(sketch, 6, 7, (0, 0, 1))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        # A gap between the first two lines and the third.
        panel._select(segments=[0, 1, 3])
        panel._apply_constraint("Tangent")
        assert core.constraints_of(sketch) == [], core.constraints_of(sketch)
        assert "contiguous chain" in panel.status.text(), panel.status.text()

        # Three lines at one point are a branch, not a chain.
        panel._select(segments=[0, 1, 4])
        panel._apply_constraint("Tangent")
        assert core.constraints_of(sketch) == [], core.constraints_of(sketch)
        assert "contiguous chain" in panel.status.text(), panel.status.text()

        # A circle has no ends, so it cannot join an endpoint chain.
        panel._select(segments=[0, 1], circles=[0])
        panel._apply_constraint("Tangent")
        assert core.constraints_of(sketch) == [], core.constraints_of(sketch)
        assert "clear the circles" in panel.status.text(), panel.status.text()

        # The origin and a point off the chain are not part of it either.
        panel._select(segments=[0, 1, 2], origin=True)
        panel._apply_constraint("Tangent")
        assert core.constraints_of(sketch) == [], core.constraints_of(sketch)
        assert "clear the origin" in panel.status.text(), panel.status.text()
        panel._select(points=[6], segments=[0, 1, 2])
        panel._apply_constraint("Tangent")
        assert core.constraints_of(sketch) == [], core.constraints_of(sketch)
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
        original = taskpanel._prompt_quantity
        taskpanel._prompt_quantity = staticmethod(
            lambda *args, **kwargs: (35.0, True)
        )
        try:
            panel._select(circles=[0])
            panel._apply_constraint("Radius")
        finally:
            taskpanel._prompt_quantity = original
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
        original = taskpanel._prompt_quantity
        taskpanel._prompt_quantity = staticmethod(
            lambda *args, **kwargs: (25.0, True)
        )
        try:
            panel._select(circles=[circle])
            panel._apply_constraint("Radius")
        finally:
            taskpanel._prompt_quantity = original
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
    asked = []
    original = taskpanel._prompt_quantity

    def stub(*args, **kwargs):
        asked.append(args[3])
        return answers.pop(0)

    taskpanel._prompt_quantity = staticmethod(stub)
    try:
        click(panel, (30, 20, 0))
        click(panel, (80, 0, 0), ctrl=True)
        panel._apply_constraint("Distance")
        rows = core.constraints_of(sketch)
        assert [row["type"] for row in rows] == ["AxisDistance"], rows
        assert abs(asked[0] - 20.0) < 1e-9, asked
        assert abs(core.point_axis_distance(sketch, point, 0) - 25.0) < 1e-6

        # Pressing it again changes the one measurement, not adds a second.
        panel._apply_constraint("Distance")
        assert abs(asked[1] - 25.0) < 1e-9, asked
        assert len(core.constraints_of(sketch)) == 1
        assert abs(core.point_axis_distance(sketch, point, 0) - 10.0) < 1e-6
    finally:
        taskpanel._prompt_quantity = original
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
    original = taskpanel._prompt_quantity
    taskpanel._prompt_quantity = staticmethod(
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
        taskpanel._prompt_quantity = original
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
    original = taskpanel._prompt_quantity
    taskpanel._prompt_quantity = staticmethod(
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
        taskpanel._prompt_quantity = staticmethod(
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
        taskpanel._prompt_quantity = original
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
    original = taskpanel._prompt_quantity
    taskpanel._prompt_quantity = staticmethod(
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
        taskpanel._prompt_quantity = original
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
    original = taskpanel._prompt_quantity
    taskpanel._prompt_quantity = staticmethod(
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
        taskpanel._prompt_quantity = original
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
    original = taskpanel._prompt_quantity
    taskpanel._prompt_quantity = staticmethod(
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

        taskpanel._prompt_quantity = staticmethod(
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
        taskpanel._prompt_quantity = original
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
    original = taskpanel._prompt_quantity
    prompts = []

    def answer(parent, title, prompt, *args, **kwargs):
        prompts.append(prompt)
        return 60.0, True

    taskpanel._prompt_quantity = staticmethod(answer)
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
        taskpanel._prompt_quantity = original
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
    original = taskpanel._prompt_quantity
    taskpanel._prompt_quantity = staticmethod(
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
        taskpanel._prompt_quantity = original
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

        panel._construction_clicked()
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


def test_the_panel_gives_three_segments_equal_lengths():
    document = App.newDocument("panel_equal_length_three")
    sketch = core.create(document)
    for position in (
        (0, 0, 0),
        (10, 0, 0),
        (0, 5, 0),
        (4, 5, 0),
        (0, 10, 0),
        (7, 10, 0),
    ):
        core.add_point(sketch, position)
    for first, second in ((0, 1), (2, 3), (4, 5)):
        core.add_segment(sketch, first, second)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(segments=[0, 1, 2])
        panel._apply_constraint("EqualLength")
        rows = core.constraints_of(sketch)
        assert [row["type"] for row in rows] == ["EqualLength"], rows
        assert rows[0]["refs"] == [0, 1, 2], rows[0]
        assert (
            panel.constraint_list.item(0).text() == "Equal length S1, S2, S3"
        ), panel.constraint_list.item(0).text()
        lengths = [core.segment_length(sketch, index) for index in range(3)]
        assert all(length is not None for length in lengths), lengths
        assert abs(lengths[0] - lengths[1]) < 1e-6, lengths
        assert abs(lengths[0] - lengths[2]) < 1e-6, lengths
        assert sketch.DoF == 16, sketch.DoF

        # The same large selection again adds no second row.
        panel._select(segments=[0, 1, 2])
        panel._apply_constraint("EqualLength")
        rows = core.constraints_of(sketch)
        assert len(rows) == 1, rows
        assert "already have equal lengths" in panel.status.text(), panel.status.text()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_panel_refuses_equal_length_with_a_zero_length_segment():
    document = App.newDocument("panel_equal_length_zero")
    sketch = core.create(document)
    for position in (
        (0, 0, 0),
        (10, 0, 0),
        (0, 5, 0),
        (0, 5, 0),
        (0, 10, 0),
        (7, 10, 0),
    ):
        core.add_point(sketch, position)
    for first, second in ((0, 1), (2, 3), (4, 5)):
        core.add_segment(sketch, first, second)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(segments=[0, 1, 2])
        panel._apply_constraint("EqualLength")
        assert core.constraints_of(sketch) == [], core.constraints_of(sketch)
        assert "no length" in panel.status.text(), panel.status.text()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_panel_gives_three_circles_equal_radii():
    document = App.newDocument("panel_equal_radius_three")
    sketch = core.create(document)
    for position in (
        (0, 0, 0),
        (10, 0, 0),
        (50, 0, 0),
        (70, 0, 0),
        (100, 0, 0),
        (104, 0, 0),
    ):
        core.add_point(sketch, position)
    for centre, rim in ((0, 1), (2, 3), (4, 5)):
        core.add_circle(sketch, centre, rim, (0, 0, 1))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(circles=[0, 1, 2])
        panel._apply_constraint("EqualLength")
        rows = core.constraints_of(sketch)
        assert [row["type"] for row in rows] == ["EqualRadius"], rows
        assert rows[0]["refs"] == [0, 1, 2], rows[0]
        assert rows[0]["kinds"] == ["Circle", "Circle", "Circle"], rows[0]
        assert (
            panel.constraint_list.item(0).text() == "Equal radius C1, C2, C3"
        ), panel.constraint_list.item(0).text()
        radii = [core.element_radius(sketch, "Circle", index) for index in range(3)]
        assert all(radius is not None for radius in radii), radii
        assert abs(radii[0] - radii[1]) < 1e-6, radii
        assert abs(radii[0] - radii[2]) < 1e-6, radii
        assert sketch.DoF == 16, sketch.DoF

        panel._select(circles=[0, 1, 2])
        panel._apply_constraint("EqualLength")
        rows = core.constraints_of(sketch)
        assert len(rows) == 1, rows
        assert "already have equal radii" in panel.status.text(), panel.status.text()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_panel_joins_a_large_selection_by_groups():
    """An old equal pair counts as one group; the new row joins it to the rest."""
    document = App.newDocument("panel_equal_radius_groups")
    sketch = core.create(document)
    for position in ((0, 0, 0), (1, 1, 0), (2, 0, 0), (10, 0, 0), (20, 0, 0)):
        core.add_point(sketch, position)
    core.add_arc(sketch, 0, 1, 2)
    core.add_circle(sketch, 3, 4, (0, 0, 1))
    for position in ((30, 0, 0), (40, 0, 0)):
        core.add_point(sketch, position)
    core.add_circle(sketch, 5, 6, (0, 0, 1))
    core.add_constraint(
        sketch,
        {
            "type": "EqualRadius",
            "refs": [0, 1],
            "kinds": ["Circle", "Circle"],
        },
    )
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(arcs=[0], circles=[0, 1])
        panel._apply_constraint("EqualLength")
        rows = core.constraints_of(sketch)
        assert [row["type"] for row in rows] == ["EqualRadius", "EqualRadius"], rows
        assert rows[1]["refs"] == [0, 0], rows[1]
        assert rows[1]["kinds"] == ["Arc", "Circle"], rows[1]
        assert [
            panel.constraint_list.item(index).text() for index in range(2)
        ] == ["Equal radius C1, C2", "Equal radius A1, C1"]
        radii = [
            core.element_radius(sketch, "Arc", 0),
            core.element_radius(sketch, "Circle", 0),
            core.element_radius(sketch, "Circle", 1),
        ]
        assert all(radius is not None for radius in radii), radii
        assert max(radii) - min(radii) < 1e-6, radii
        assert sketch.DoF == 19, sketch.DoF

        # Now the whole selection is one group, so pressing again adds nothing.
        panel._select(arcs=[0], circles=[0, 1])
        panel._apply_constraint("EqualLength")
        rows = core.constraints_of(sketch)
        assert len(rows) == 2, rows
        assert "already have equal radii" in panel.status.text(), panel.status.text()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_panel_gives_a_line_an_arc_and_a_circle_equal_lengths():
    document = App.newDocument("panel_equal_length_mixed")
    sketch = core.create(document)
    for position in (
        (0, 0, 0),
        (10, 0, 0),
        (0, 5, 0),
        (1, 6, 0),
        (2, 5, 0),
        (20, 0, 0),
        (21, 0, 0),
    ):
        core.add_point(sketch, position)
    core.add_segment(sketch, 0, 1)
    core.add_arc(sketch, 2, 3, 4)
    core.add_circle(sketch, 5, 6, (0, 0, 1))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(segments=[0], arcs=[0], circles=[0])
        panel._apply_constraint("EqualLength")
        rows = core.constraints_of(sketch)
        assert [row["type"] for row in rows] == ["EqualLength"], rows
        assert rows[0]["refs"] == [0, 0, 0], rows[0]
        assert rows[0]["kinds"] == ["Segment", "Arc", "Circle"], rows[0]
        assert (
            panel.constraint_list.item(0).text() == "Equal length S1, A1, C1"
        ), panel.constraint_list.item(0).text()
        lengths = [
            core.element_length(sketch, "Segment", 0),
            core.element_length(sketch, "Arc", 0),
            core.element_length(sketch, "Circle", 0),
        ]
        assert all(length is not None and length > 0.1 for length in lengths), lengths
        assert max(lengths) - min(lengths) < 1e-6, lengths
        assert sketch.DoF == 19, sketch.DoF

        # Pressing again does not add a second row for the same selection.
        panel._select(segments=[0], arcs=[0], circles=[0])
        panel._apply_constraint("EqualLength")
        rows = core.constraints_of(sketch)
        assert len(rows) == 1, rows
        assert "already have equal lengths" in panel.status.text(), panel.status.text()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_panel_refuses_equal_length_with_a_flat_arc_in_a_mixed_selection():
    document = App.newDocument("panel_equal_length_mixed_flat")
    sketch = core.create(document)
    for position in ((0, 0, 0), (10, 0, 0), (0, 5, 0), (1, 5, 0), (2, 5, 0)):
        core.add_point(sketch, position)
    core.add_segment(sketch, 0, 1)
    core.add_arc(sketch, 2, 3, 4)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(segments=[0], arcs=[0])
        panel._apply_constraint("EqualLength")
        assert core.constraints_of(sketch) == [], core.constraints_of(sketch)
        assert "no length" in panel.status.text(), panel.status.text()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_panel_refuses_equal_length_when_line_and_arc_share_ends():
    document = App.newDocument("panel_equal_length_shared_ends")
    sketch = core.create(document)
    for position in ((0, 0, 0), (2, 0, 0), (1, 1, 0)):
        core.add_point(sketch, position)
    core.add_segment(sketch, 0, 1)
    core.add_arc(sketch, 0, 2, 1)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(segments=[0], arcs=[0])
        panel._apply_constraint("EqualLength")
        assert core.constraints_of(sketch) == [], core.constraints_of(sketch)
        assert "cannot have equal length" in panel.status.text(), panel.status.text()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_panel_joins_a_mixed_selection_to_an_old_equal_row():
    """An old EqualLength pair counts as one group; an arc joins it."""
    document = App.newDocument("panel_equal_length_mixed_groups")
    sketch = core.create(document)
    for position in (
        (0, 0, 0),
        (10, 0, 0),
        (0, 2, 0),
        (4, 2, 0),
        (0, 10, 0),
        (1, 11, 0),
        (2, 10, 0),
    ):
        core.add_point(sketch, position)
    core.add_segment(sketch, 0, 1)
    core.add_segment(sketch, 2, 3)
    core.add_arc(sketch, 4, 5, 6)
    core.add_constraint(sketch, {"type": "EqualLength", "refs": [0, 1]})
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel._select(segments=[0], arcs=[0])
        panel._apply_constraint("EqualLength")
        rows = core.constraints_of(sketch)
        assert [row["type"] for row in rows] == ["EqualLength", "EqualLength"], rows
        assert rows[1]["refs"] == [0, 0], rows[1]
        assert rows[1]["kinds"] == ["Segment", "Arc"], rows[1]
        assert [
            panel.constraint_list.item(index).text() for index in range(2)
        ] == ["Equal length S1, S2", "Equal length S1, A1"]
        lengths = [
            core.element_length(sketch, "Segment", 0),
            core.element_length(sketch, "Segment", 1),
            core.element_length(sketch, "Arc", 0),
        ]
        assert all(length is not None and length > 0.1 for length in lengths), lengths
        assert max(lengths) - min(lengths) < 1e-6, lengths
        assert sketch.DoF == 19, sketch.DoF

        panel._select(segments=[0], arcs=[0])
        panel._apply_constraint("EqualLength")
        rows = core.constraints_of(sketch)
        assert len(rows) == 2, rows
        assert "already have equal lengths" in panel.status.text(), panel.status.text()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_plane_distance_buttons_hold_every_point_of_a_multi_selection():
    kinds = (
        ("OnPlane", 2, "Distance from the sketch plane"),
        ("PlaneDistanceXY", 2, "Distance to the XY plane"),
        ("PlaneDistanceXZ", 1, "Distance to the XZ plane"),
        ("PlaneDistanceYZ", 0, "Distance to the YZ plane"),
    )
    for kind, axis, title in kinds:
        document = App.newDocument("panel_plane_multi_" + kind)
        sketch = core.create(document)
        for position in (
            (0, 0, 0),
            (10, 0, 0),
            (0, 5, 0),
            (1, 6, 0),
            (2, 5, 0),
            (20, 0, 0),
            (21, 0, 0),
        ):
            core.add_point(sketch, position)
        core.add_segment(sketch, 0, 1)
        core.add_arc(sketch, 2, 3, 4)
        core.add_circle(sketch, 5, 6, (0, 0, 1))
        before_arc = core.element_length(sketch, "Arc", 0)
        before_circle = core.element_length(sketch, "Circle", 0)
        panel = taskpanel.SketchTaskPanel(sketch)
        panel.open()
        asked = []
        original = taskpanel._prompt_quantity
        try:
            def respond(*args, **kwargs):
                asked.append((args[1], args[3]))
                return (3.0, True)

            panel._select(segments=[0], arcs=[0], circles=[0])
            taskpanel._prompt_quantity = staticmethod(respond)
            try:
                panel._apply_constraint(kind)
            finally:
                taskpanel._prompt_quantity = original
            assert len(asked) == 1, (kind, asked)
            assert asked[0][0] == title, (kind, asked)
            assert abs(asked[0][1]) < 1e-6, (kind, asked)
            rows = core.constraints_of(sketch)
            assert [row["type"] for row in rows] == [kind] * 7, (kind, rows)
            assert [row["refs"] for row in rows] == [
                [index] for index in range(7)
            ], (kind, rows)
            assert all(
                abs(float(row["value"]) - 3.0) < 1e-9 for row in rows
            ), (kind, rows)
            for index in range(7):
                point = tuple(sketch.Points[index])
                assert abs(float(point[axis]) - 3.0) < 1e-6, (
                    kind,
                    index,
                    point,
                )
            assert before_arc is not None and before_circle is not None
            after_arc = core.element_length(sketch, "Arc", 0)
            after_circle = core.element_length(sketch, "Circle", 0)
            assert after_arc is not None and abs(after_arc - before_arc) < 1e-6, (
                kind,
                before_arc,
                after_arc,
            )
            assert after_circle is not None and abs(after_circle - before_circle) < 1e-6, (
                kind,
                before_circle,
                after_circle,
            )
            assert "7 points held at this distance" in panel.status.text(), (
                kind,
                panel.status.text(),
            )
        finally:
            taskpanel._prompt_quantity = original
            panel.reject()
            App.closeDocument(document.Name)


def test_a_multi_plane_distance_holds_a_shared_point_once_and_changes_rows():
    document = App.newDocument("panel_plane_multi_change")
    sketch = core.create(document)
    for position in ((0, 0, 0), (10, 0, 0), (0, 10, 0)):
        core.add_point(sketch, position)
    core.add_segment(sketch, 0, 1)
    core.add_segment(sketch, 1, 2)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original = taskpanel._prompt_quantity
    try:
        asked = []

        def first(*args, **kwargs):
            asked.append((args[1], args[3]))
            return (4.0, True)

        panel._select(segments=[0, 1])
        taskpanel._prompt_quantity = staticmethod(first)
        try:
            panel._apply_constraint("PlaneDistanceXY")
        finally:
            taskpanel._prompt_quantity = original
        assert asked == [("Distance to the XY plane", 0.0)], asked
        rows = core.constraints_of(sketch)
        assert [row["type"] for row in rows] == ["PlaneDistanceXY"] * 3, rows
        assert [row["refs"] for row in rows] == [[0], [1], [2]], rows
        assert all(abs(float(row["value"]) - 4.0) < 1e-9 for row in rows), rows
        for index in range(3):
            assert abs(float(tuple(sketch.Points[index])[2]) - 4.0) < 1e-6, tuple(
                sketch.Points[index]
            )

        # Pressing again changes those three rows instead of adding new ones.
        asked = []

        def second(*args, **kwargs):
            asked.append((args[1], args[3]))
            return (-2.0, True)

        panel._select(segments=[0, 1])
        taskpanel._prompt_quantity = staticmethod(second)
        try:
            panel._apply_constraint("PlaneDistanceXY")
        finally:
            taskpanel._prompt_quantity = original
        assert asked == [("Change the distance to the XY plane", 4.0)], asked
        rows = core.constraints_of(sketch)
        assert len(rows) == 3, rows
        assert all(abs(float(row["value"]) + 2.0) < 1e-9 for row in rows), rows
        for index in range(3):
            assert abs(float(tuple(sketch.Points[index])[2]) + 2.0) < 1e-6, tuple(
                sketch.Points[index]
            )
    finally:
        taskpanel._prompt_quantity = original
        panel.reject()
        App.closeDocument(document.Name)


def test_a_plane_distance_holds_a_circles_third_control_point():
    for kind, axis in (("OnPlane", 2), ("PlaneDistanceXZ", 1)):
        document = App.newDocument("panel_plane_circle_third_" + kind)
        sketch = core.create(document)
        core.set_auto_remove_redundants(sketch, False)
        for position in ((0, 0, 0), (10, 0, 0), (0, 10, 0)):
            core.add_point(sketch, position)
        core.add_circle(sketch, 0, 1, (0, 0, 1))
        core.add_on_circle(sketch, 2, 0, quarter=True)
        panel = taskpanel.SketchTaskPanel(sketch)
        panel.open()
        original = taskpanel._prompt_quantity
        try:
            panel._select(circles=[0])
            taskpanel._prompt_quantity = staticmethod(
                lambda *args, **kwargs: (3.0, True)
            )
            try:
                panel._apply_constraint(kind)
            finally:
                taskpanel._prompt_quantity = original
            rows = [
                row
                for row in core.constraints_of(sketch)
                if row.get("type") == kind
            ]
            assert [row["refs"] for row in rows] == [[0], [1], [2]], (kind, rows)
            assert all(
                abs(float(row["value"]) - 3.0) < 1e-9 for row in rows
            ), (kind, rows)
            for index in range(3):
                point = tuple(sketch.Points[index])
                assert abs(float(point[axis]) - 3.0) < 1e-6, (
                    kind,
                    index,
                    point,
                )
            radius = core.circle_radius(sketch, 0)
            assert radius is not None and abs(radius - 10.0) < 1e-6, (
                kind,
                radius,
            )
        finally:
            taskpanel._prompt_quantity = original
            panel.reject()
            App.closeDocument(document.Name)


def test_a_plane_distance_ignores_the_fixed_origin_and_keeps_the_elements():
    document = App.newDocument("panel_plane_origin_and_segment")
    sketch = core.create(document)
    for position in ((0, 0, 0), (10, 5, 0)):
        core.add_point(sketch, position)
    core.add_segment(sketch, 0, 1)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original = taskpanel._prompt_quantity
    try:
        panel._select(origin=True, segments=[0])
        taskpanel._prompt_quantity = staticmethod(
            lambda *args, **kwargs: (4.0, True)
        )
        try:
            panel._apply_constraint("PlaneDistanceXY")
        finally:
            taskpanel._prompt_quantity = original
        rows = core.constraints_of(sketch)
        assert [row["refs"] for row in rows] == [[0], [1]], rows
        assert all(abs(float(row["value"]) - 4.0) < 1e-9 for row in rows), rows
        for index in range(2):
            assert abs(float(tuple(sketch.Points[index])[2]) - 4.0) < 1e-6, tuple(
                sketch.Points[index]
            )
    finally:
        taskpanel._prompt_quantity = original
        panel.reject()
        App.closeDocument(document.Name)


def test_a_failed_plane_distance_does_not_claim_the_points_are_held():
    document = App.newDocument("panel_plane_failed")
    sketch = core.create(document)
    core.set_auto_remove_redundants(sketch, False)
    for position in ((0, 0, 0), (10, 0, 0)):
        core.add_point(sketch, position)
    core.add_segment(sketch, 0, 1)
    for index in range(2):
        core.add_constraint(
            sketch,
            {
                "type": "Lock",
                "refs": [index],
                "value": list(sketch.Points[index]),
            },
        )
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original = taskpanel._prompt_quantity
    try:
        panel._select(segments=[0])
        taskpanel._prompt_quantity = staticmethod(
            lambda *args, **kwargs: (4.0, True)
        )
        try:
            panel._apply_constraint("PlaneDistanceXY")
        finally:
            taskpanel._prompt_quantity = original
        assert not sketch.SolvedOK
        assert "Cannot satisfy" in panel.status.text(), panel.status.text()
        assert "points held at this distance" not in panel.status.text(), (
            panel.status.text()
        )
        for index in range(2):
            assert abs(float(tuple(sketch.Points[index])[2])) < 1e-9, tuple(
                sketch.Points[index]
            )
    finally:
        taskpanel._prompt_quantity = original
        panel.reject()
        App.closeDocument(document.Name)


def drive_value_dialog(action, delay=30, timeout=3000):
    """Answer the next modal value dialog from the event loop.

    Private to the tests: waits a short moment for the panel's dialog to be
    shown, then runs *action(dialog, combo, field, outcome)* with the unit
    list and value field.  A watchdog closes a dialog that never appears, so a
    broken test fails instead of hanging.
    """
    outcome = {"ran": False}

    def run():
        outcome["ran"] = True
        dialog = None
        try:
            dialog = QtWidgets.QApplication.activeModalWidget()
            combo = dialog.findChild(QtWidgets.QComboBox, "dimensionUnit")
            field = dialog.findChild(QtWidgets.QLineEdit, "dimensionValue")
            outcome["dialog"] = type(dialog).__name__
            outcome["combo"] = combo is not None
            outcome["field"] = field is not None
            action(dialog, combo, field, outcome)
        except Exception as error:  # noqa: BLE001 - report through the caller
            outcome["error"] = error
            if dialog is not None:
                try:
                    dialog.reject()
                except Exception:
                    pass

    def watchdog():
        if outcome["ran"]:
            return
        outcome["timeout"] = True
        try:
            dialog = QtWidgets.QApplication.activeModalWidget()
            if dialog is not None:
                dialog.reject()
        except Exception:
            pass

    QtCore.QTimer.singleShot(delay, run)
    QtCore.QTimer.singleShot(timeout, watchdog)
    return outcome


def test_every_dimension_unit_matches_freecad_conversion():
    """Each offered suffix reads a number as the 2D sketcher's units do."""
    for family_name, units in quantity.UNITS.items():
        for suffix, _name in units:
            parsed = App.Units.Quantity("1 " + suffix)
            expected = float(parsed.Value)
            actual = quantity.factor(family_name, suffix)
            assert abs(actual - expected) <= 1e-9 * max(1.0, abs(expected)), (
                family_name,
                suffix,
                actual,
                expected,
            )


def test_typed_unit_suffixes_read_like_the_2d_sketcher():
    """A suffix typed after the number wins, including a fraction and a quote."""
    value, used = quantity.parse_value('2"', "Length")
    assert abs(value - 50.8) < 1e-9 and used == '"', (value, used)
    value, used = quantity.parse_value("1/2 in", "Length")
    assert abs(value - 12.7) < 1e-9 and used == "in", (value, used)
    value, used = quantity.parse_value("1 ft", "Length")
    assert abs(value - 304.8) < 1e-9 and used == "ft", (value, used)
    value, used = quantity.parse_value("1.5 rad", "Angle")
    assert abs(value - math.degrees(1.5)) < 1e-9 and used == "rad", (value, used)
    value, used = quantity.parse_value("90°", "Angle")
    assert abs(value - 90.0) < 1e-9 and used == "°", (value, used)
    value, used = quantity.parse_value("2", "Length", "in")
    assert abs(value - 50.8) < 1e-9 and used == "in", (value, used)
    for bad, family_name in (
        ("1 kg", "Length"),
        ("1 mm", "Angle"),
        ("1 rad", "Length"),
        ("", "Length"),
        ("[1 in]", "Length"),
        ("not a number", "Length"),
    ):
        try:
            quantity.parse_value(bad, family_name)
        except ValueError:
            continue
        raise AssertionError("accepted bad value {!r}".format(bad))


def test_a_dimension_dialog_offers_unit_suffixes_and_converts_them():
    """Pick a suffix in the dialog: 2 inches makes a 50.8 mm length."""
    document = App.newDocument("panel_units_distance")
    sketch = core.create(document)
    start = core.add_point(sketch, (0, 0, 0))
    end = core.add_point(sketch, (10, 0, 0))
    index = core.add_segment(sketch, start, end)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()

    record = {}

    def choose_inches(dialog, combo, field, outcome):
        record["units"] = [combo.itemData(i) for i in range(combo.count())]
        record["start_unit"] = combo.currentData()
        record["start_value"] = float(field.text())
        combo.setCurrentIndex(combo.findData('"'))
        record["converted_value"] = float(field.text())
        field.setText("2")
        outcome["unit"] = combo.currentData()
        dialog._try_accept()

    try:
        driven = drive_value_dialog(choose_inches)
        panel.selected_segments = [index]
        panel._apply_constraint("Distance")
        assert "error" not in driven, driven.get("error")
        assert not driven.get("timeout"), driven
        assert driven.get("combo") and driven.get("field"), driven
        assert driven["unit"] == '"', driven
        assert record["start_unit"] == "mm", record
        assert abs(record["start_value"] - 10.0) < 1e-9, record
        # Changing the suffix converts the number shown: 10 mm is 0.3937 in.
        assert abs(record["converted_value"] - 10.0 / 25.4) < 1e-3, record
        for suffix in ("mm", '"', "in", "cm", "m", "ft", "'", "rad"):
            assert (suffix in record["units"]) == (suffix != "rad"), (
                suffix,
                record["units"],
            )

        constraint = core.constraints_of(sketch)[-1]
        assert constraint["type"] == "Distance", constraint
        assert abs(float(constraint["value"]) - 50.8) < 1e-9, constraint
        length = (
            App.Vector(*sketch.Points[end]) - App.Vector(*sketch.Points[start])
        ).Length
        assert abs(length - 50.8) < 1e-6, length
        assert panel._value_units["Length"] == '"', panel._value_units

        # The next dialog keeps the chosen suffix and shows 50.8 mm as 2 in.
        checked = {}

        def inspect_and_cancel(dialog, combo, field, outcome):
            checked["unit"] = combo.currentData()
            checked["value"] = float(field.text())
            dialog.reject()

        driven = drive_value_dialog(inspect_and_cancel)
        value, accepted = panel._ask_value(
            "Distance", 50.8, "Length", "Length of the selected segment:"
        )
        assert "error" not in driven, driven.get("error")
        assert accepted is False, (value, accepted)
        assert checked["unit"] == '"', checked
        assert abs(checked["value"] - 2.0) < 1e-3, checked

        # Switching back to millimetres converts the untouched value exactly.
        checked.clear()

        def choose_mm(dialog, combo, field, outcome):
            combo.setCurrentIndex(combo.findData("mm"))
            checked["unit"] = combo.currentData()
            checked["value"] = float(field.text())
            dialog._try_accept()

        driven = drive_value_dialog(choose_mm)
        value, accepted = panel._ask_value(
            "Distance", 25.4, "Length", "Length of the selected segment:"
        )
        assert "error" not in driven, driven.get("error")
        assert accepted is True, (value, accepted)
        assert checked["unit"] == "mm", checked
        assert abs(checked["value"] - 25.4) < 1e-3, checked
        assert abs(value - 25.4) < 1e-9, value
        assert panel._value_units["Length"] == "mm", panel._value_units

        # A number typed before picking another suffix is the one converted.
        checked.clear()

        def edit_then_inches(dialog, combo, field, outcome):
            field.setText("20")
            combo.setCurrentIndex(combo.findData('"'))
            checked["value"] = float(field.text())
            dialog._try_accept()

        driven = drive_value_dialog(edit_then_inches)
        value, accepted = panel._ask_value(
            "Distance", 10.0, "Length", "Length of the selected segment:"
        )
        assert "error" not in driven, driven.get("error")
        assert accepted is True, (value, accepted)
        assert abs(checked["value"] - 20.0 / 25.4) < 1e-3, checked
        assert abs(value - 20.0) < 1e-9, value
        assert panel._value_units["Length"] == '"', panel._value_units
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_an_angle_dialog_accepts_radians_and_gradians():
    """Angle dimensions use the same suffix list, converted to degrees."""
    document = App.newDocument("panel_units_angle")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        checked = {}

        def choose_radians(dialog, combo, field, outcome):
            checked["units"] = [combo.itemData(i) for i in range(combo.count())]
            checked["start_unit"] = combo.currentData()
            checked["start_value"] = float(field.text())
            combo.setCurrentIndex(combo.findData("rad"))
            checked["converted_value"] = float(field.text())
            field.setText("0.5")
            outcome["unit"] = combo.currentData()
            dialog._try_accept()

        driven = drive_value_dialog(choose_radians)
        value, accepted = panel._ask_value(
            "Angle", 90.0, "Angle", "Angle between the two segments:"
        )
        assert "error" not in driven, driven.get("error")
        assert accepted is True and abs(value - math.degrees(0.5)) < 1e-6, value
        assert checked["units"] == ["deg", "°", "rad", "gon"], checked
        assert checked["start_unit"] == "deg", checked
        assert abs(checked["start_value"] - 90.0) < 1e-9, checked
        assert abs(checked["converted_value"] - math.pi / 2.0) < 1e-3, checked
        assert panel._value_units["Angle"] == "rad", panel._value_units

        # A supplied angle in gradians converts to degrees too.
        def choose_gradians(dialog, combo, field, outcome):
            combo.setCurrentIndex(combo.findData("gon"))
            field.setText("50")
            dialog._try_accept()

        driven = drive_value_dialog(choose_gradians)
        value, accepted = panel._ask_value(
            "Angle", 90.0, "Angle", "Angle between the two segments:"
        )
        assert "error" not in driven, driven.get("error")
        assert accepted is True and abs(value - 45.0) < 1e-6, value
        assert panel._value_units["Angle"] == "gon", panel._value_units
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_fillet_size_can_be_given_in_inches():
    document = App.newDocument("panel_units_fillet")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    along_x = core.add_point(sketch, (20, 0, 0))
    along_y = core.add_point(sketch, (0, 20, 0))
    first = core.add_segment(sketch, corner, along_x)
    second = core.add_segment(sketch, corner, along_y)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()

    def choose_inches(dialog, combo, field, outcome):
        combo.setCurrentIndex(combo.findData('"'))
        field.setText("0.1")
        dialog._try_accept()

    try:
        driven = drive_value_dialog(choose_inches)
        panel.selected_segments = [first, second]
        panel._apply_fillet()
        assert "error" not in driven, driven.get("error")
        assert len(core.arcs(sketch)) == 1, core.arcs(sketch)
        circle = geometry.circle_through(
            *[tuple(sketch.Points[p]) for p in core.arcs(sketch)[0]]
        )
        assert circle is not None, core.arcs(sketch)
        assert abs(circle[1] - 2.54) < 1e-6, circle
        assert abs(core.last_value("Fillet") - 2.54) < 1e-9, core.last_value("Fillet")
        assert panel._value_units["Length"] == '"', panel._value_units
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_signed_plane_distance_accepts_unit_suffixes():
    """A negative offset in inches is converted with its sign kept."""
    document = App.newDocument("panel_units_signed")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()

    def choose_inches(dialog, combo, field, outcome):
        combo.setCurrentIndex(combo.findData('"'))
        field.setText("-1")
        dialog._try_accept()

    try:
        driven = drive_value_dialog(choose_inches)
        value, accepted = panel._ask_value(
            "PlaneDistanceXY", 2.0, "Distance to the XY plane", "Signed distance:"
        )
        assert "error" not in driven, driven.get("error")
        assert accepted is True, (value, accepted)
        assert abs(value + 25.4) < 1e-9, value
        assert panel._value_units["Length"] == '"', panel._value_units
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_typed_suffix_in_the_value_field_selects_and_converts():
    """Typing 2\" or 1/2 in works like the 2D sketcher's quantity field."""
    document = App.newDocument("panel_units_typed")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        typed = {}

        def type_inches(dialog, combo, field, outcome):
            field.setText('2"')
            typed["combo"] = combo.currentData()
            dialog._try_accept()

        driven = drive_value_dialog(type_inches)
        value, accepted = panel._ask_value(
            "Distance", 10.0, "Length", "Length of the selected segment:"
        )
        assert "error" not in driven, driven.get("error")
        assert accepted is True, (value, accepted)
        assert abs(value - 50.8) < 1e-9, value
        assert typed["combo"] == '"', typed
        assert panel._value_units["Length"] == '"', panel._value_units

        def type_fraction(dialog, combo, field, outcome):
            field.setText("1/2 in")
            typed["combo"] = combo.currentData()
            dialog._try_accept()

        driven = drive_value_dialog(type_fraction)
        value, accepted = panel._ask_value(
            "Distance", 10.0, "Length", "Length of the selected segment:"
        )
        assert "error" not in driven, driven.get("error")
        assert accepted is True, (value, accepted)
        assert abs(value - 12.7) < 1e-9, value
        assert typed["combo"] == "in", typed
        assert panel._value_units["Length"] == "in", panel._value_units
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_bad_unit_value_keeps_the_dialog_open_and_explains():
    document = App.newDocument("panel_units_bad")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        wrong = {}

        def type_wrong_unit(dialog, combo, field, outcome):
            error = dialog.findChild(QtWidgets.QLabel, "dimensionError")
            field.setText("1 kg")
            dialog._try_accept()
            wrong["message"] = error.text()
            wrong["still_open"] = dialog.isVisible()
            field.setText("2 in")
            dialog._try_accept()

        driven = drive_value_dialog(type_wrong_unit)
        value, accepted = panel._ask_value(
            "Distance", 10.0, "Length", "Length of the selected segment:"
        )
        assert "error" not in driven, driven.get("error")
        assert wrong["message"], wrong
        assert wrong["still_open"] is True, wrong
        assert accepted is True, (value, accepted)
        assert abs(value - 50.8) < 1e-9, value
        assert panel._value_units["Length"] == "in", panel._value_units
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_editing_a_constraint_can_use_a_unit_suffix():
    document = App.newDocument("panel_units_edit")
    sketch = core.create(document)
    start = core.add_point(sketch, (0, 0, 0))
    end = core.add_point(sketch, (10, 0, 0))
    core.add_segment(sketch, start, end)
    core.add_constraint(
        sketch, {"type": "Distance", "refs": [start, end], "value": 10.0}
    )
    core.solve(sketch, recompute=True)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    panel.constraint_list.setCurrentRow(0)
    try:
        def type_inches(dialog, combo, field, outcome):
            field.setText('2"')
            dialog._try_accept()

        driven = drive_value_dialog(type_inches)
        panel.edit_button.click()
        assert "error" not in driven, driven.get("error")
        constraint = core.constraints_of(sketch)[0]
        assert abs(float(constraint["value"]) - 50.8) < 1e-9, constraint
        length = (
            App.Vector(*sketch.Points[end]) - App.Vector(*sketch.Points[start])
        ).Length
        assert abs(length - 50.8) < 1e-6, length
        assert panel._value_units["Length"] == '"', panel._value_units
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_cancelling_a_unit_dialog_keeps_the_last_unit():
    document = App.newDocument("panel_units_cancel")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()

    def choose_cm_then_cancel(dialog, combo, field, outcome):
        combo.setCurrentIndex(combo.findData("cm"))
        field.setText("4")
        dialog.reject()

    try:
        driven = drive_value_dialog(choose_cm_then_cancel)
        value, accepted = panel._ask_value(
            "PlaneDistanceXY", 2.0, "Distance to the XY plane", "Signed distance:"
        )
        assert "error" not in driven, driven.get("error")
        assert accepted is False, (value, accepted)
        assert panel._value_units["Length"] == "mm", panel._value_units
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_a_dimension_dialog_names_and_edits_an_expression():
    """The dimension dialog has a Name field and an fx expression editor."""
    document = App.newDocument("panel_expression_dialog")
    sketch = core.create(document)
    start = core.add_point(sketch, (0, 0, 0))
    end = core.add_point(sketch, (10, 0, 0))
    core.add_segment(sketch, start, end)
    core.add_constraint(
        sketch, {"type": "Lock", "refs": [start], "value": [0.0, 0.0, 0.0]}
    )
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        record = {}

        def create_with_expression(dialog, combo, field, outcome):
            name_edit = dialog.findChild(QtWidgets.QLineEdit, "constraintName")
            record["name_field"] = name_edit is not None
            name_edit.setText("Width")

            def drive_expression():
                expression_dialog = QtWidgets.QApplication.activeModalWidget()
                record["expression_dialog"] = type(expression_dialog).__name__
                edit = expression_dialog.findChild(
                    QtWidgets.QLineEdit, "expressionValue"
                )
                preview = expression_dialog.findChild(
                    QtWidgets.QLabel, "expressionPreview"
                )
                error = expression_dialog.findChild(
                    QtWidgets.QLabel, "expressionError"
                )
                record["initial_expression"] = edit.text()
                edit.setText("2 * 10 mm")
                record["preview"] = preview.text()
                record["error_visible"] = error.isVisible()
                expression_dialog._try_accept()

            QtCore.QTimer.singleShot(30, drive_expression)
            dialog.expression_button.click()
            record["expression"] = dialog.expression()
            record["label"] = dialog.findChild(
                QtWidgets.QLabel, "dimensionExpression"
            ).text()
            record["value_enabled"] = field.isEnabled()
            dialog._try_accept()

        driven = drive_value_dialog(create_with_expression)
        panel.selected_segments = [0]
        panel._apply_constraint("Distance")
        assert "error" not in driven, driven.get("error")
        assert not driven.get("timeout"), driven
        assert record["name_field"] is True, record
        assert record["expression_dialog"] == "ExpressionDialog", record
        assert record["initial_expression"] == "10 mm", record
        assert record["preview"] == "= 20 mm", record
        assert record["error_visible"] is False, record
        assert record["expression"] == "2 * 10 mm", record
        assert "2 * 10 mm" in record["label"] and "20 mm" in record["label"], record
        assert record["value_enabled"] is False, record

        constraint = core.constraints_of(sketch)[-1]
        assert constraint["name"] == "Width", constraint
        assert constraint["expression"] == "2 * 10 mm", constraint
        assert abs(constraint["value"] - 20.0) < 1e-9, constraint
        assert constraint["expression_property"] in sketch.PropertiesList
        assert panel.constraint_list.item(1).text() == (
            "Width: Distance P1, P2 = 20 (fx)"
        ), panel.constraint_list.item(1).text()
        length = (
            App.Vector(*sketch.Points[end]) - App.Vector(*sketch.Points[start])
        ).Length
        assert abs(length - 20.0) < 1e-6, length

        # Editing opens the same name and expression, and the fx button changes it.
        panel.constraint_list.setCurrentRow(1)
        edited = {}

        def edit_expression(dialog, combo, field, outcome):
            name_edit = dialog.findChild(QtWidgets.QLineEdit, "constraintName")
            edited["name"] = name_edit.text()
            edited["expression"] = dialog.expression()

            def drive_expression():
                expression_dialog = QtWidgets.QApplication.activeModalWidget()
                edit = expression_dialog.findChild(
                    QtWidgets.QLineEdit, "expressionValue"
                )
                edit.setText("3 * 10 mm")
                expression_dialog._try_accept()

            QtCore.QTimer.singleShot(30, drive_expression)
            dialog.expression_button.click()
            edited["expression2"] = dialog.expression()
            dialog._try_accept()

        driven = drive_value_dialog(edit_expression)
        panel.edit_button.click()
        assert "error" not in driven, driven.get("error")
        assert edited["name"] == "Width", edited
        assert edited["expression"] == "2 * 10 mm", edited
        assert edited["expression2"] == "3 * 10 mm", edited
        constraint = core.constraints_of(sketch)[1]
        assert constraint["expression"] == "3 * 10 mm", constraint
        assert abs(constraint["value"] - 30.0) < 1e-9, constraint
        length = (
            App.Vector(*sketch.Points[end]) - App.Vector(*sketch.Points[start])
        ).Length
        assert abs(length - 30.0) < 1e-6, length

        # Clearing the expression returns to a plain value and removes the property.
        panel.constraint_list.setCurrentRow(1)
        cleared = {}

        def clear_expression(dialog, combo, field, outcome):
            cleared["expression"] = dialog.expression()
            clear_button = dialog.findChild(
                QtWidgets.QPushButton, "dimensionClearExpression"
            )
            clear_button.click()
            cleared["expression_after"] = dialog.expression()
            cleared["enabled"] = field.isEnabled()
            field.setText("25")
            dialog._try_accept()

        driven = drive_value_dialog(clear_expression)
        panel.edit_button.click()
        assert "error" not in driven, driven.get("error")
        assert cleared["expression"] == "3 * 10 mm", cleared
        assert cleared["expression_after"] == "", cleared
        assert cleared["enabled"] is True, cleared
        constraint = core.constraints_of(sketch)[1]
        assert "expression" not in constraint, constraint
        assert abs(constraint["value"] - 25.0) < 1e-9, constraint
        assert not any(
            name.startswith("ConstraintValue") for name in sketch.PropertiesList
        ), sketch.PropertiesList
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_typing_equals_opens_the_expression_editor():
    """Typing = in the value field opens the expression editor, as in 2D."""
    document = App.newDocument("panel_expression_equals")
    sketch = core.create(document)
    start = core.add_point(sketch, (0, 0, 0))
    end = core.add_point(sketch, (10, 0, 0))
    core.add_segment(sketch, start, end)
    core.add_constraint(
        sketch, {"type": "Lock", "refs": [start], "value": [0.0, 0.0, 0.0]}
    )
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        record = {}

        def type_equals(dialog, combo, field, outcome):
            def drive_expression():
                expression_dialog = QtWidgets.QApplication.activeModalWidget()
                record["dialog"] = type(expression_dialog).__name__
                edit = expression_dialog.findChild(
                    QtWidgets.QLineEdit, "expressionValue"
                )
                record["initial"] = edit.text()
                edit.setText("4 * 5 mm")
                expression_dialog._try_accept()
                QtCore.QTimer.singleShot(20, lambda: dialog._try_accept())

            QtCore.QTimer.singleShot(40, drive_expression)
            field.setText("=")

        driven = drive_value_dialog(type_equals)
        panel.selected_segments = [0]
        panel._apply_constraint("Distance")
        assert "error" not in driven, driven.get("error")
        assert not driven.get("timeout"), driven
        assert record["dialog"] == "ExpressionDialog", record
        assert record["initial"] == "10 mm", record
        constraint = core.constraints_of(sketch)[-1]
        assert constraint["expression"] == "4 * 5 mm", constraint
        assert abs(constraint["value"] - 20.0) < 1e-9, constraint
        length = (
            App.Vector(*sketch.Points[end]) - App.Vector(*sketch.Points[start])
        ).Length
        assert abs(length - 20.0) < 1e-6, length
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_expression_editor_reports_errors_and_names_must_be_unique():
    """Bad expressions and duplicate names keep the dialog open and explain."""
    document = App.newDocument("panel_expression_errors")
    sketch = core.create(document)
    a = core.add_point(sketch, (0, 0, 0))
    b = core.add_point(sketch, (10, 0, 0))
    c = core.add_point(sketch, (20, 0, 0))
    core.add_segment(sketch, a, b)
    core.add_segment(sketch, b, c)
    core.add_constraint(
        sketch, {"type": "Lock", "refs": [a], "value": [0.0, 0.0, 0.0]}
    )
    core.add_constraint(
        sketch,
        {"type": "Distance", "refs": [a, b], "value": 10.0, "name": "Width"},
    )
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        record = {}

        def bad_then_good(dialog, combo, field, outcome):
            name_edit = dialog.findChild(QtWidgets.QLineEdit, "constraintName")
            name_edit.setText("Width")

            def drive_expression():
                expression_dialog = QtWidgets.QApplication.activeModalWidget()
                edit = expression_dialog.findChild(
                    QtWidgets.QLineEdit, "expressionValue"
                )
                error = expression_dialog.findChild(
                    QtWidgets.QLabel, "expressionError"
                )
                preview = expression_dialog.findChild(
                    QtWidgets.QLabel, "expressionPreview"
                )
                edit.setText("2 * * 3")
                record["syntax_error"] = error.text()
                record["syntax_open"] = expression_dialog.isVisible()
                edit.setText("-5 mm")
                record["range_error"] = error.text()
                record["range_open"] = expression_dialog.isVisible()
                edit.setText("2 * 10 mm")
                record["preview"] = preview.text()
                expression_dialog._try_accept()

            QtCore.QTimer.singleShot(30, drive_expression)
            dialog.expression_button.click()
            dialog._try_accept()
            main_error = dialog.findChild(QtWidgets.QLabel, "dimensionError")
            record["duplicate_error"] = main_error.text()
            record["duplicate_open"] = dialog.isVisible()
            name_edit.setText("Height")
            dialog._try_accept()

        driven = drive_value_dialog(bad_then_good)
        panel.selected_segments = [1]
        panel._apply_constraint("Distance")
        assert "error" not in driven, driven.get("error")
        assert not driven.get("timeout"), driven
        assert record["syntax_error"], record
        assert record["syntax_open"] is True, record
        assert record["range_error"], record
        assert record["range_open"] is True, record
        assert record["preview"] == "= 20 mm", record
        assert "already exists" in record["duplicate_error"], record
        assert record["duplicate_open"] is True, record
        constraint = core.constraints_of(sketch)[-1]
        assert constraint["name"] == "Height", constraint
        assert constraint["expression"] == "2 * 10 mm", constraint
        assert abs(constraint["value"] - 20.0) < 1e-9, constraint
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_named_constraints_handshake_from_the_panel():
    """Named dimensions drive each other, rename together, and name any row."""
    document = App.newDocument("panel_named_handshake")
    sketch = core.create(document)
    a = core.add_point(sketch, (0, 0, 0))
    b = core.add_point(sketch, (10, 0, 0))
    c = core.add_point(sketch, (20, 0, 0))
    core.add_segment(sketch, a, b)
    core.add_segment(sketch, b, c)
    core.add_constraint(
        sketch, {"type": "Lock", "refs": [a], "value": [0.0, 0.0, 0.0]}
    )
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        def name_only(dialog, combo, field, outcome):
            name_edit = dialog.findChild(QtWidgets.QLineEdit, "constraintName")
            name_edit.setText("Width")
            field.setText("10")
            dialog._try_accept()

        driven = drive_value_dialog(name_only)
        panel.selected_segments = [0]
        panel._apply_constraint("Distance")
        assert "error" not in driven, driven.get("error")

        def expression_only(dialog, combo, field, outcome):
            name_edit = dialog.findChild(QtWidgets.QLineEdit, "constraintName")
            name_edit.setText("Double")

            def drive_expression():
                expression_dialog = QtWidgets.QApplication.activeModalWidget()
                edit = expression_dialog.findChild(
                    QtWidgets.QLineEdit, "expressionValue"
                )
                edit.setText("Constraints.Width * 2")
                expression_dialog._try_accept()

            QtCore.QTimer.singleShot(30, drive_expression)
            dialog.expression_button.click()
            dialog._try_accept()

        driven = drive_value_dialog(expression_only)
        panel.selected_segments = [1]
        panel._apply_constraint("Distance")
        assert "error" not in driven, driven.get("error")
        rows = core.constraints_of(sketch)
        assert rows[1]["name"] == "Width", rows[1]
        assert rows[2]["name"] == "Double", rows[2]
        assert rows[2]["expression"] == "Constraints.Width * 2", rows[2]
        assert abs(rows[2]["value"] - 20.0) < 1e-9, rows[2]
        length = (App.Vector(*sketch.Points[c]) - App.Vector(*sketch.Points[b])).Length
        assert abs(length - 20.0) < 1e-6, length

        # Editing the source updates the expression-driven row.
        panel.constraint_list.setCurrentRow(1)

        def change_width(dialog, combo, field, outcome):
            field.setText("15")
            dialog._try_accept()

        driven = drive_value_dialog(change_width)
        panel.edit_button.click()
        assert "error" not in driven, driven.get("error")
        rows = core.constraints_of(sketch)
        assert abs(rows[1]["value"] - 15.0) < 1e-9, rows[1]
        assert abs(rows[2]["value"] - 30.0) < 1e-9, rows[2]
        length = (App.Vector(*sketch.Points[c]) - App.Vector(*sketch.Points[b])).Length
        assert abs(length - 30.0) < 1e-6, length

        # Renaming the source rewrites the expression that uses it.
        panel.constraint_list.setCurrentRow(1)

        def rename_to_base():
            dialog = QtWidgets.QApplication.activeModalWidget()
            edit = dialog.findChild(QtWidgets.QLineEdit, "constraintName")
            edit.setText("Base")
            dialog._try_accept()

        QtCore.QTimer.singleShot(30, rename_to_base)
        panel.rename_button.click()
        rows = core.constraints_of(sketch)
        assert rows[1]["name"] == "Base", rows[1]
        assert rows[2]["expression"] == "Constraints.Base * 2", rows[2]
        assert panel.constraint_list.item(1).text().startswith("Base: "), (
            panel.constraint_list.item(1).text()
        )

        # Any constraint can be named, including a geometric Lock row.
        panel.constraint_list.setCurrentRow(0)

        def rename_lock():
            dialog = QtWidgets.QApplication.activeModalWidget()
            edit = dialog.findChild(QtWidgets.QLineEdit, "constraintName")
            edit.setText("Anchor")
            dialog._try_accept()

        QtCore.QTimer.singleShot(30, rename_lock)
        panel.rename_button.click()
        rows = core.constraints_of(sketch)
        assert rows[0]["name"] == "Anchor", rows[0]
        assert panel.constraint_list.item(0).text().startswith("Anchor: Lock"), (
            panel.constraint_list.item(0).text()
        )
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_plane_distance_and_fillet_can_be_named_and_expression_driven():
    """Plane distances and fillet radii take names and spreadsheet expressions."""
    document = App.newDocument("panel_expression_plane_fillet")
    sheet = document.addObject("Spreadsheet::Sheet", "Sheet")
    sheet.set("A1", "5 mm")
    sheet.setAlias("A1", "offset")
    sheet.set("A2", "5 mm")
    sheet.setAlias("A2", "radius")
    document.recompute()
    sketch = core.create(document)
    point = core.add_point(sketch, (2, 3, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        record = {}

        def plane_distance(dialog, combo, field, outcome):
            name_edit = dialog.findChild(QtWidgets.QLineEdit, "constraintName")
            name_edit.setText("Offset")

            def drive_expression():
                expression_dialog = QtWidgets.QApplication.activeModalWidget()
                edit = expression_dialog.findChild(
                    QtWidgets.QLineEdit, "expressionValue"
                )
                edit.setText("Sheet.offset")
                expression_dialog._try_accept()

            QtCore.QTimer.singleShot(30, drive_expression)
            dialog.expression_button.click()
            dialog._try_accept()

        driven = drive_value_dialog(plane_distance)
        panel._select(points=[point])
        panel._apply_constraint("PlaneDistanceXY")
        assert "error" not in driven, driven.get("error")
        rows = core.constraints_of(sketch)
        assert rows[0]["type"] == "PlaneDistanceXY", rows[0]
        assert rows[0]["name"] == "Offset", rows[0]
        assert rows[0]["expression"] == "Sheet.offset", rows[0]
        assert abs(rows[0]["value"] - 5.0) < 1e-9, rows[0]
        assert abs(tuple(sketch.Points[point])[2] - 5.0) < 1e-6, tuple(sketch.Points[point])
        sheet.set("A1", "8 mm")
        document.recompute()
        assert abs(core.constraints_of(sketch)[0]["value"] - 8.0) < 1e-9
        assert abs(tuple(sketch.Points[point])[2] - 8.0) < 1e-6, tuple(sketch.Points[point])
    finally:
        panel.reject()
        App.closeDocument(document.Name)

    document = App.newDocument("panel_expression_fillet")
    sheet = document.addObject("Spreadsheet::Sheet", "Sheet")
    sheet.set("A1", "5 mm")
    sheet.setAlias("A1", "radius")
    document.recompute()
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    along_x = core.add_point(sketch, (20, 0, 0))
    along_y = core.add_point(sketch, (0, 20, 0))
    first = core.add_segment(sketch, corner, along_x)
    second = core.add_segment(sketch, corner, along_y)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        def fillet_expression(dialog, combo, field, outcome):
            name_edit = dialog.findChild(QtWidgets.QLineEdit, "constraintName")
            name_edit.setText("CornerRadius")

            def drive_expression():
                expression_dialog = QtWidgets.QApplication.activeModalWidget()
                edit = expression_dialog.findChild(
                    QtWidgets.QLineEdit, "expressionValue"
                )
                edit.setText("Sheet.radius")
                expression_dialog._try_accept()

            QtCore.QTimer.singleShot(30, drive_expression)
            dialog.expression_button.click()
            dialog._try_accept()

        driven = drive_value_dialog(fillet_expression)
        panel.selected_segments = [first, second]
        panel._apply_fillet()
        assert "error" not in driven, driven.get("error")
        rows = core.constraints_of(sketch)
        radius_rows = [row for row in rows if row.get("type") == "Radius"]
        assert len(radius_rows) == 1, rows
        radius_row = radius_rows[0]
        assert radius_row["name"] == "CornerRadius", radius_row
        assert radius_row["expression"] == "Sheet.radius", radius_row
        assert abs(radius_row["value"] - 5.0) < 1e-9, radius_row
        radius = core.element_radius(sketch, "Arc", 0)
        assert radius is not None and abs(radius - 5.0) < 1e-6, radius
        sheet.set("A1", "8 mm")
        document.recompute()
        rows = core.constraints_of(sketch)
        radius_row = [row for row in rows if row.get("type") == "Radius"][0]
        assert abs(radius_row["value"] - 8.0) < 1e-9, radius_row
        radius = core.element_radius(sketch, "Arc", 0)
        assert radius is not None and abs(radius - 8.0) < 1e-6, radius
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_angle_and_size_constraints_can_be_named_and_expression_driven():
    """Angle and radius/diameter dialogs carry names and expressions too."""
    document = App.newDocument("panel_expression_angle_size")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    along_x = core.add_point(sketch, (10, 0, 0))
    along_y = core.add_point(sketch, (0, 10, 0))
    first = core.add_segment(sketch, corner, along_x)
    second = core.add_segment(sketch, corner, along_y)
    core.add_constraint(
        sketch, {"type": "Lock", "refs": [corner], "value": [0.0, 0.0, 0.0]}
    )
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        def angle_expression(dialog, combo, field, outcome):
            name_edit = dialog.findChild(QtWidgets.QLineEdit, "constraintName")
            name_edit.setText("CornerAngle")

            def drive_expression():
                expression_dialog = QtWidgets.QApplication.activeModalWidget()
                edit = expression_dialog.findChild(
                    QtWidgets.QLineEdit, "expressionValue"
                )
                edit.setText("45 deg")
                expression_dialog._try_accept()

            QtCore.QTimer.singleShot(30, drive_expression)
            dialog.expression_button.click()
            dialog._try_accept()

        driven = drive_value_dialog(angle_expression)
        panel.selected_segments = [first, second]
        panel._apply_constraint("Angle")
        assert "error" not in driven, driven.get("error")
        rows = core.constraints_of(sketch)
        angle_row = [row for row in rows if row.get("type") == "Angle"][0]
        assert angle_row["name"] == "CornerAngle", angle_row
        assert angle_row["expression"] == "45 deg", angle_row
        assert abs(angle_row["value"] - 45.0) < 1e-9, angle_row
        measured = core.segment_angle(sketch, first, second)
        assert measured is not None and abs(measured[0] - 45.0) < 1e-6, measured
    finally:
        panel.reject()
        App.closeDocument(document.Name)

    document = App.newDocument("panel_expression_size")
    sketch = core.create(document)
    centre = core.add_point(sketch, (0, 0, 0))
    rim = core.add_point(sketch, (10, 0, 0))
    core.add_circle(sketch, centre, rim, (0, 0, 1))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        def radius_expression(dialog, combo, field, outcome):
            name_edit = dialog.findChild(QtWidgets.QLineEdit, "constraintName")
            name_edit.setText("R")

            def drive_expression():
                expression_dialog = QtWidgets.QApplication.activeModalWidget()
                edit = expression_dialog.findChild(
                    QtWidgets.QLineEdit, "expressionValue"
                )
                edit.setText("12 mm")
                expression_dialog._try_accept()

            QtCore.QTimer.singleShot(30, drive_expression)
            dialog.expression_button.click()
            dialog._try_accept()

        driven = drive_value_dialog(radius_expression)
        panel._select(circles=[0])
        panel._apply_constraint("Radius")
        assert "error" not in driven, driven.get("error")
        rows = core.constraints_of(sketch)
        size_row = [row for row in rows if row.get("type") == "Radius"][0]
        assert size_row["name"] == "R", size_row
        assert size_row["expression"] == "12 mm", size_row
        assert abs(size_row["value"] - 12.0) < 1e-9, size_row
        radius = core.element_radius(sketch, "Circle", 0)
        assert radius is not None and abs(radius - 12.0) < 1e-6, radius

        # Pressing Diameter on the same circle edits the row and keeps its name.
        def diameter_expression(dialog, combo, field, outcome):
            name_edit = dialog.findChild(QtWidgets.QLineEdit, "constraintName")
            assert name_edit.text() == "R", name_edit.text()
            assert dialog.expression() == "12 mm", dialog.expression()

            def drive_expression():
                expression_dialog = QtWidgets.QApplication.activeModalWidget()
                edit = expression_dialog.findChild(
                    QtWidgets.QLineEdit, "expressionValue"
                )
                edit.setText("20 mm")
                expression_dialog._try_accept()

            QtCore.QTimer.singleShot(30, drive_expression)
            dialog.expression_button.click()
            dialog._try_accept()

        driven = drive_value_dialog(diameter_expression)
        panel._select(circles=[0])
        panel._apply_constraint("Diameter")
        assert "error" not in driven, driven.get("error")
        rows = core.constraints_of(sketch)
        size_row = [row for row in rows if row.get("type") == "Diameter"][0]
        assert size_row["name"] == "R", size_row
        assert size_row["expression"] == "20 mm", size_row
        assert abs(size_row["value"] - 20.0) < 1e-9, size_row
        radius = core.element_radius(sketch, "Circle", 0)
        assert radius is not None and abs(radius - 10.0) < 1e-6, radius
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_chamfer_can_be_named_and_expression_driven():
    """A named chamfer keeps its corner and holds its size with expressions."""
    document = App.newDocument("panel_expression_chamfer")
    sheet = document.addObject("Spreadsheet::Sheet", "Sheet")
    sheet.set("A1", "4 mm")
    sheet.setAlias("A1", "cut")
    document.recompute()
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    along_x = core.add_point(sketch, (20, 0, 0))
    along_y = core.add_point(sketch, (0, 20, 0))
    first = core.add_segment(sketch, corner, along_x)
    second = core.add_segment(sketch, corner, along_y)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        def chamfer_expression(dialog, combo, field, outcome):
            name_edit = dialog.findChild(QtWidgets.QLineEdit, "constraintName")
            name_edit.setText("Cut")

            def drive_expression():
                expression_dialog = QtWidgets.QApplication.activeModalWidget()
                edit = expression_dialog.findChild(
                    QtWidgets.QLineEdit, "expressionValue"
                )
                edit.setText("Sheet.cut")
                expression_dialog._try_accept()

            QtCore.QTimer.singleShot(30, drive_expression)
            dialog.expression_button.click()
            dialog._try_accept()

        driven = drive_value_dialog(chamfer_expression)
        panel.selected_segments = [first, second]
        panel._apply_chamfer()
        assert "error" not in driven, driven.get("error")
        rows = core.constraints_of(sketch)
        distance_rows = [row for row in rows if row.get("type") == "Distance"]
        assert len(distance_rows) == 2, rows
        assert distance_rows[0]["name"] == "Cut", distance_rows[0]
        assert all(row["expression"] == "Sheet.cut" for row in distance_rows), rows
        assert all(abs(row["value"] - 4.0) < 1e-9 for row in distance_rows), rows
        cut_a = distance_rows[0]["refs"][1]
        cut_b = distance_rows[1]["refs"][1]
        for cut in (cut_a, cut_b):
            distance = (
                App.Vector(*sketch.Points[cut]) - App.Vector(*sketch.Points[corner])
            ).Length
            assert abs(distance - 4.0) < 1e-6, distance
        sheet.set("A1", "6 mm")
        document.recompute()
        rows = core.constraints_of(sketch)
        distance_rows = [row for row in rows if row.get("type") == "Distance"]
        assert all(abs(row["value"] - 6.0) < 1e-9 for row in distance_rows), rows
        for cut in (cut_a, cut_b):
            distance = (
                App.Vector(*sketch.Points[cut]) - App.Vector(*sketch.Points[corner])
            ).Length
            assert abs(distance - 6.0) < 1e-6, distance
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_expression_and_rename_edits_can_be_undone():
    """Undo restores the expression, its hidden property and the old name."""
    document = App.newDocument("panel_expression_undo")
    document.UndoMode = 1
    sketch = core.create(document)
    a = core.add_point(sketch, (0, 0, 0))
    b = core.add_point(sketch, (10, 0, 0))
    c = core.add_point(sketch, (20, 0, 0))
    core.add_segment(sketch, a, b)
    core.add_segment(sketch, b, c)
    core.add_constraint(
        sketch, {"type": "Lock", "refs": [a], "value": [0.0, 0.0, 0.0]}
    )
    width = core.add_constraint(
        sketch, {"type": "Distance", "refs": [a, b], "value": 10.0}
    )
    double = core.add_constraint(
        sketch, {"type": "Distance", "refs": [b, c], "value": 20.0}
    )
    assert core.set_constraint_name(sketch, width, "Width")
    assert core.set_constraint_name(sketch, double, "Double")
    assert core.set_constraint_expression(sketch, double, "Constraints.Width * 2")
    core.solve(sketch, recompute=True)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        panel.constraint_list.setCurrentRow(double)

        def change_expression(dialog, combo, field, outcome):
            def drive_expression():
                expression_dialog = QtWidgets.QApplication.activeModalWidget()
                edit = expression_dialog.findChild(
                    QtWidgets.QLineEdit, "expressionValue"
                )
                edit.setText("Constraints.Width * 3")
                expression_dialog._try_accept()

            QtCore.QTimer.singleShot(30, drive_expression)
            dialog.expression_button.click()
            dialog._try_accept()

        driven = drive_value_dialog(change_expression)
        panel.edit_button.click()
        assert "error" not in driven, driven.get("error")
        rows = core.constraints_of(sketch)
        assert rows[double]["expression"] == "Constraints.Width * 3", rows[double]
        assert abs(rows[double]["value"] - 30.0) < 1e-9, rows[double]
        document.undo()
        rows = core.constraints_of(sketch)
        assert rows[double]["expression"] == "Constraints.Width * 2", rows[double]
        assert abs(rows[double]["value"] - 20.0) < 1e-9, rows[double]
        prop = rows[double]["expression_property"]
        assert any(
            path.lstrip(".") == prop and "Width * 2" in expression
            for path, expression in sketch.ExpressionEngine
        ), sketch.ExpressionEngine

        panel.constraint_list.setCurrentRow(width)

        def rename_to_base():
            dialog = QtWidgets.QApplication.activeModalWidget()
            edit = dialog.findChild(QtWidgets.QLineEdit, "constraintName")
            edit.setText("Base")
            dialog._try_accept()

        QtCore.QTimer.singleShot(30, rename_to_base)
        panel.rename_button.click()
        rows = core.constraints_of(sketch)
        assert rows[width]["name"] == "Base", rows[width]
        assert rows[double]["expression"] == "Constraints.Base * 2", rows[double]
        document.undo()
        rows = core.constraints_of(sketch)
        assert rows[width]["name"] == "Width", rows[width]
        assert rows[double]["expression"] == "Constraints.Width * 2", rows[double]
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_axis_and_normal_constraints_take_names_and_expressions():
    """Axis distances, axis angles, normal angles and multi-point planes."""
    document = App.newDocument("panel_expression_axis_normal")
    sheet = document.addObject("Spreadsheet::Sheet", "Sheet")
    sheet.set("A1", "5 mm")
    sheet.setAlias("A1", "dist")
    sheet.set("A2", "30 deg")
    sheet.setAlias("A2", "ang")
    document.recompute()

    def named_expression(name, expression):
        def action(dialog, combo, field, outcome):
            name_edit = dialog.findChild(QtWidgets.QLineEdit, "constraintName")
            name_edit.setText(name)

            def drive_expression():
                expression_dialog = QtWidgets.QApplication.activeModalWidget()
                edit = expression_dialog.findChild(
                    QtWidgets.QLineEdit, "expressionValue"
                )
                edit.setText(expression)
                expression_dialog._try_accept()

            QtCore.QTimer.singleShot(30, drive_expression)
            dialog.expression_button.click()
            dialog._try_accept()

        return action

    sketch = core.create(document, name="AxisPoint")
    point = core.add_point(sketch, (3, 4, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        driven = drive_value_dialog(named_expression("AxisDist", "Sheet.dist"))
        panel._apply_axis_point("Distance", point, 0)
        assert "error" not in driven, driven.get("error")
        row = core.constraints_of(sketch)[0]
        assert row["type"] == "AxisDistance", row
        assert row["name"] == "AxisDist", row
        assert row["expression"] == "Sheet.dist", row
        assert abs(row["value"] - 5.0) < 1e-9, row

        # Editing the existing axis distance keeps its name and expression.
        driven = drive_value_dialog(
            named_expression("AxisDist", "Sheet.dist * 2")
        )
        panel._apply_axis_point("Distance", point, 0)
        assert "error" not in driven, driven.get("error")
        row = core.constraints_of(sketch)[0]
        assert row["name"] == "AxisDist", row
        assert row["expression"] == "Sheet.dist * 2", row
        assert abs(row["value"] - 10.0) < 1e-9, row
    finally:
        panel.reject()

    sketch = core.create(document, name="AxisAngle")
    start = core.add_point(sketch, (0, 0, 0))
    end = core.add_point(sketch, (10, 0, 0))
    segment = core.add_segment(sketch, start, end)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        driven = drive_value_dialog(named_expression("AxisAngle", "Sheet.ang"))
        panel._apply_axis_segment("Angle", segment, 1)
        assert "error" not in driven, driven.get("error")
        row = core.constraints_of(sketch)[0]
        assert row["type"] == "AngleAxis", row
        assert row["name"] == "AxisAngle", row
        assert row["expression"] == "Sheet.ang", row
        assert abs(row["value"] - 30.0) < 1e-9, row
    finally:
        panel.reject()

    sketch = core.create(document, name="NormalAxis")
    centre = core.add_point(sketch, (0, 0, 0))
    rim = core.add_point(sketch, (10, 0, 0))
    core.add_circle(sketch, centre, rim, (0, 0, 1))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        driven = drive_value_dialog(named_expression("NormalAxis", "Sheet.ang"))
        panel._apply_axis_normal("Angle", ("Circle", 0), 0)
        assert "error" not in driven, driven.get("error")
        row = core.constraints_of(sketch)[0]
        assert row["type"] == "NormalAngleAxis", row
        assert row["name"] == "NormalAxis", row
        assert row["expression"] == "Sheet.ang", row
        assert abs(row["value"] - 30.0) < 1e-9, row
    finally:
        panel.reject()

    sketch = core.create(document, name="NormalPair")
    first_centre = core.add_point(sketch, (0, 0, 0))
    first_rim = core.add_point(sketch, (10, 0, 0))
    core.add_circle(sketch, first_centre, first_rim, (0, 0, 1))
    second_centre = core.add_point(sketch, (0, 0, 0))
    second_rim = core.add_point(sketch, (10, 0, 0))
    core.add_circle(sketch, second_centre, second_rim, (0, 1, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        driven = drive_value_dialog(named_expression("NormalPair", "Sheet.ang"))
        panel._apply_element_normal(
            "Angle", [("Circle", 0), ("Circle", 1)]
        )
        assert "error" not in driven, driven.get("error")
        row = core.constraints_of(sketch)[0]
        assert row["type"] == "NormalAngleElement", row
        assert row["name"] == "NormalPair", row
        assert row["expression"] == "Sheet.ang", row
        assert abs(row["value"] - 30.0) < 1e-9, row
    finally:
        panel.reject()

    sketch = core.create(document, name="PlaneMulti")
    first = core.add_point(sketch, (1, 2, 3))
    second = core.add_point(sketch, (4, 5, 6))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        driven = drive_value_dialog(named_expression("Offset", "Sheet.dist"))
        panel._select(points=[first, second])
        panel._apply_constraint("PlaneDistanceXY")
        assert "error" not in driven, driven.get("error")
        rows = core.constraints_of(sketch)
        assert len(rows) == 2, rows
        assert all(row["type"] == "PlaneDistanceXY" for row in rows), rows
        assert rows[0]["name"] == "Offset", rows[0]
        assert "name" not in rows[1], rows[1]
        assert all(row["expression"] == "Sheet.dist" for row in rows), rows
        assert all(abs(row["value"] - 5.0) < 1e-9 for row in rows), rows
        for point in (first, second):
            assert abs(tuple(sketch.Points[point])[2] - 5.0) < 1e-6, tuple(
                sketch.Points[point]
            )
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_panel_creates_edits_and_repicks_a_path_helix():
    document = App.newDocument("panel_helix_path")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (100, 0, 0))
    first_segment = core.add_segment(sketch, first, second)
    third = core.add_point(sketch, (0, 50, 0))
    fourth = core.add_point(sketch, (0, 150, 0))
    second_segment = core.add_segment(sketch, third, fourth)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original = taskpanel._prompt_helix
    calls = []
    responses = []

    def fake_prompt(parent, title, params, options=None, validate=None):
        calls.append(
            {
                "title": title,
                "params": dict(params),
                "options": dict(options or {}),
            }
        )
        assert panel._helix_preview is not None
        if len(calls) == 1:
            changed = dict(params)
            changed["pitch"] = 25.0
            options["on_change"](changed)
            assert panel._helix_preview is not None
            ok, message = validate(changed)
            assert ok, message
            bad = dict(changed)
            bad["pitch"] = 0.0
            ok, message = validate(bad)
            assert not ok and "pitch" in message.lower(), message
            return changed
        return responses.pop(0)

    taskpanel._prompt_helix = fake_prompt
    try:
        panel._select(segments=[first_segment])
        panel.start_helix_tool()
        assert len(calls) == 1 and calls[0]["title"] == "Helix/Spiral"
        assert calls[0]["options"]["kind"] == "path"
        assert "Mother path" in calls[0]["options"]["source_text"]
        assert calls[0]["options"]["can_repick"] is False
        entries = core.helices(sketch)
        assert len(entries) == 1, entries
        entry = entries[0]
        assert entry["path"] == [["Segment", first_segment, False]], entry
        assert abs(entry["pitch"] - 25.0) < 1e-9, entry
        assert entry["start_line"] is not None and entry["end_line"] is not None
        assert panel.selected_helices == [0]
        assert panel._helix_preview is None
        assert sketch.SolvedOK, sketch.SolverMessage
        types = [edge.Curve.TypeId for edge in sketch.Shape.Edges]
        assert types == [
            "Part::GeomLine",
            "Part::GeomLine",
            "Part::GeomBSplineCurve",
        ], types

        responses.append(
            {
                **calls[0]["params"],
                "pitch": 30.0,
                "start_radius": 4.0,
                "end_radius": 6.0,
            }
        )
        panel.start_helix_tool()
        assert len(calls) == 2 and calls[1]["title"] == "Edit Helix/Spiral"
        assert calls[1]["options"]["can_repick"] is True
        assert calls[1]["options"]["repick_label"] == "Re-pick path"
        params = core.helix_parameters(sketch, 0)
        assert abs(params["pitch"] - 30.0) < 1e-6, params
        assert abs(params["start_radius"] - 4.0) < 1e-6, params
        assert abs(params["end_radius"] - 6.0) < 1e-6, params

        responses.append(None)
        panel.start_helix_tool()
        assert abs(core.helix_parameters(sketch, 0)["pitch"] - 30.0) < 1e-6

        responses.append((dict(calls[1]["params"]), "repick"))
        panel.start_helix_tool()
        assert panel._helix_repick == 0
        assert "mother path" in panel.status.text().lower()
        panel._select(segments=[second_segment])
        responses.append(dict(calls[1]["params"]))
        panel.start_helix_tool()
        assert panel._helix_repick is None
        entry = core.helices(sketch)[0]
        assert entry["path"] == [["Segment", second_segment, False]], entry
        assert sketch.SolvedOK, sketch.SolverMessage

        panel._select(helices=[0])
        assert delete_key(panel) is True
        assert core.helices(sketch) == []
        assert len(sketch.Points) == 4, [tuple(p) for p in sketch.Points]
        assert core.segments(sketch) == [(0, 1), (2, 3)], core.segments(sketch)
        assert core.constraints_of(sketch) == []
    finally:
        taskpanel._prompt_helix = original
        panel.reject()
        App.closeDocument(document.Name)


def test_the_panel_creates_a_flat_spiral_and_repicks_its_centre():
    document = App.newDocument("panel_helix_spiral")
    sketch = core.create(document)
    centre = core.add_point(sketch, (20, 30, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original = taskpanel._prompt_helix
    calls = []
    responses = []

    def fake_prompt(parent, title, params, options=None, validate=None):
        calls.append(
            {
                "title": title,
                "params": dict(params),
                "options": dict(options or {}),
            }
        )
        if len(calls) == 1:
            assert options["kind"] == "spiral"
            assert "origin" in options["source_text"].lower()
            changed = dict(params)
            changed["pitch"] = 4.0
            changed["start_radius"] = 3.0
            changed["end_radius"] = 12.0
            ok, message = validate(changed)
            assert ok, message
            return changed
        return responses.pop(0)

    taskpanel._prompt_helix = fake_prompt
    try:
        panel.start_helix_tool()
        assert len(calls) == 1 and calls[0]["options"]["kind"] == "spiral"
        assert calls[0]["options"]["can_repick"] is False
        entry = core.helices(sketch)[0]
        assert entry["kind"] == "spiral", entry
        assert entry["centre"] is not None and entry["centre_owned"] is True
        assert abs(entry["pitch"] - 4.0) < 1e-9, entry
        assert entry["start_line"] is not None and entry["end_line"] is not None
        assert panel.selected_helices == [0]
        assert sketch.SolvedOK, sketch.SolverMessage

        responses.append((dict(calls[0]["params"]), "repick"))
        panel.start_helix_tool()
        assert len(calls) == 2 and calls[1]["title"] == "Edit Helix/Spiral"
        assert calls[1]["options"]["repick_label"] == "Re-pick centre"
        assert panel._helix_repick == 0
        assert "centre point" in panel.status.text().lower()

        panel._select(points=[centre])
        responses.append(dict(calls[0]["params"]))
        panel.start_helix_tool()
        assert panel._helix_repick is None
        entry = core.helices(sketch)[0]
        assert entry["centre"] == centre and entry["centre_owned"] is False
        assert len(sketch.Points) == 3, [tuple(p) for p in sketch.Points]
        assert sketch.SolvedOK, sketch.SolverMessage

        panel._select(helices=[0])
        assert delete_key(panel) is True
        assert core.helices(sketch) == [] and len(sketch.Points) == 1
        assert tuple(sketch.Points[0]) == (20.0, 30.0, 0.0)
        assert core.segments(sketch) == [] and core.constraints_of(sketch) == []
    finally:
        taskpanel._prompt_helix = original
        panel.reject()
        App.closeDocument(document.Name)


def test_the_panel_refuses_invalid_helix_selections():
    document = App.newDocument("panel_helix_invalid")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (10, 0, 0))
    third = core.add_point(sketch, (20, 0, 0))
    fourth = core.add_point(sketch, (20, 10, 0))
    first_segment = core.add_segment(sketch, first, second)
    second_segment = core.add_segment(sketch, third, fourth)
    centre = core.add_point(sketch, (0, 20, 0))
    rim = core.add_point(sketch, (5, 20, 0))
    circle = core.add_circle(sketch, centre, rim, (0, 0, 1))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original = taskpanel._prompt_helix
    calls = []

    def fake_prompt(*args, **kwargs):
        calls.append((args, kwargs))
        return None

    taskpanel._prompt_helix = fake_prompt
    try:
        panel._select(circles=[circle], segments=[first_segment])
        panel.start_helix_tool()
        assert "circle alone" in panel.status.text().lower()

        panel._select(segments=[first_segment, second_segment])
        panel.start_helix_tool()
        assert "disconnected" in panel.status.text().lower()

        panel._select(points=[first, second])
        panel.start_helix_tool()
        assert "one point" in panel.status.text().lower()

        panel._select(origin=True, points=[first])
        panel.start_helix_tool()
        assert "one point" in panel.status.text().lower()
        assert calls == []
        assert core.helices(sketch) == []

        core.add_helix(
            sketch,
            {
                "kind": "path",
                "path": [["Segment", first_segment, False]],
                "hand": "Right",
                "pitch": 2.0,
                "start_radius": 1.0,
                "end_radius": 1.0,
            },
        )
        panel._select(helices=[0], points=[first])
        panel.start_helix_tool()
        assert "one helix" in panel.status.text().lower()
        assert calls == []
    finally:
        taskpanel._prompt_helix = original
        panel.reject()
        App.closeDocument(document.Name)


def test_the_view_up_direction_guides_a_flat_spiral_reference():
    document = App.newDocument("panel_helix_view_up")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original_direction = panel._view_direction
    original_up = panel._view_up_direction
    panel._view_direction = lambda: (0.0, 0.0, -1.0)
    panel._view_up_direction = lambda: (1.0, 0.0, 0.0)
    try:
        base, _defaults, _text = panel._helix_source_from_selection()
        assert base["normal"] == [0.0, 0.0, -1.0], base
        assert base["reference"] == [1.0, 0.0, 0.0], base
    finally:
        panel._view_direction = original_direction
        panel._view_up_direction = original_up
        panel.reject()
        App.closeDocument(document.Name)

    # A view that reports an up direction is read directly.
    original = getattr(_VIEW, "getUpDirection", None)
    _VIEW.getUpDirection = lambda: App.Vector(1, 0, 0)
    second_document = App.newDocument("panel_helix_view_up_read")
    sketch = core.create(second_document, name="ViewUpRead")
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        assert panel._view_up_direction() == (1.0, 0.0, 0.0)
    finally:
        if original is None:
            del _VIEW.getUpDirection
        else:
            _VIEW.getUpDirection = original
        panel.reject()
        App.closeDocument(second_document.Name)


def test_the_panel_sets_a_clock_angle_on_a_radial_line():
    document = App.newDocument("panel_helix_clock")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (100, 0, 0))
    segment = core.add_segment(sketch, first, second)
    core.add_helix(
        sketch,
        {
            "kind": "path",
            "path": [["Segment", segment, False]],
            "hand": "Right",
            "pitch": 20.0,
            "start_radius": 10.0,
            "end_radius": 10.0,
        },
    )
    core.solve(sketch, recompute=True)
    entry = core.helices(sketch)[0]
    line = entry["start_line"]
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()

    def type_angle(text):
        def action(dialog, combo, field, outcome):
            field.setText(text)
            dialog._try_accept()

        return action

    try:
        panel._select(segments=[line])
        driven = drive_value_dialog(type_angle("90"))
        panel._apply_constraint("Angle")
        assert "error" not in driven, driven.get("error")
        rows = core.constraints_of(sketch)
        clock_rows = [row for row in rows if row["type"] == "ClockAngle"]
        assert len(clock_rows) == 2, rows
        start_row = core.find_clock_constraint(sketch, line)
        assert abs(rows[start_row]["value"] - 90.0) < 1e-6, rows[start_row]
        params = core.helix_parameters(sketch, 0)
        assert abs(params["start_clock"] - 90.0) < 1e-6, params
        assert abs(params["start_radius"] - 10.0) < 1e-6, params
        assert abs(params["pitch"] - 100.0 / 5.75) < 1e-3, params

        panel._select(segments=[line])
        driven = drive_value_dialog(type_angle("180"))
        panel._apply_constraint("Angle")
        assert "error" not in driven, driven.get("error")
        rows = core.constraints_of(sketch)
        clock_rows = [row for row in rows if row["type"] == "ClockAngle"]
        assert len(clock_rows) == 2, rows
        start_row = core.find_clock_constraint(sketch, line)
        assert abs(rows[start_row]["value"] - 180.0) < 1e-6, rows[start_row]
        params = core.helix_parameters(sketch, 0)
        assert abs(params["start_clock"] - 180.0) < 1e-6, params
        assert abs(params["start_radius"] - 10.0) < 1e-6, params
        assert abs(params["pitch"] - 100.0 / 5.5) < 1e-3, params

        panel._select(segments=[line], points=[second])
        panel._apply_constraint("Angle")
        assert "radial construction line" in panel.status.text().lower()
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_the_helix_dialog_shows_and_validates_its_fields():
    from freecad.Sketch3D import helixdialog

    def validate(values):
        if values["pitch"] <= 0:
            return False, "Pitch must be greater than zero."
        if values["start_radius"] == 0 and values["end_radius"] == 0:
            return False, "Start and end radius cannot both be zero."
        if (
            values.get("kind") == "spiral"
            and values["start_radius"] == values["end_radius"]
        ):
            return False, "A flat spiral needs different start and end radii."
        return True, ""

    def pitch_info(values):
        pitch = float(values["pitch"])
        mode = values["pitch_mode"]
        if mode == "Minimum":
            pitches = {"Minimum": pitch, "Average": pitch + 2.0, "Maximum": pitch + 4.0}
        elif mode == "Maximum":
            pitches = {"Maximum": pitch, "Average": pitch - 2.0, "Minimum": pitch - 4.0}
        else:
            pitches = {"Average": pitch, "Minimum": pitch - 2.0, "Maximum": pitch + 2.0}
        return {
            "pitch_values": pitches,
            "base_turns": 5,
            "end_clock": (float(values.get("start_clock", 0.0)) + 90.0) % 360.0,
            "closed": False,
        }

    params = {
        "kind": "path",
        "hand": "Right",
        "pitch": 20.0,
        "pitch_mode": "Average",
        "start_radius": 10.0,
        "end_radius": 10.0,
        "start_condition": "Free",
        "end_condition": "Free",
    }
    dialog = helixdialog.HelixDialog(
        None,
        "Helix/Spiral",
        params,
        options={
            "kind": "path",
            "source_text": "Mother path: 1 segment(s), length 100 mm",
            "pitch_info": pitch_info,
        },
        validate=validate,
    )
    try:
        assert dialog.notice_label.text() == ""
        assert dialog.notice_label.isHidden()
        assert not hasattr(dialog, "closed_checkbox")
        assert not hasattr(dialog, "pitch_mode_group")
        assert not hasattr(dialog, "minimum_radio")
        assert not hasattr(dialog, "maximum_radio")
        assert not hasattr(dialog, "average_radio")
        assert dialog.average_pitch_spin.value() == 20.0
        assert dialog.minimum_pitch_spin.value() == 18.0
        assert dialog.maximum_pitch_spin.value() == 22.0
        assert dialog.lock_clocks_checkbox.isChecked()
        assert dialog.start_clock_spin.value() == 0.0
        assert dialog.end_clock_spin.value() == 90.0
        assert not dialog.start_condition_combo.isHidden()
        assert dialog.ok_button.isEnabled()

        # Editing any pitch field makes it the active mode and fills the others.
        dialog.minimum_pitch_spin.setValue(12.0)
        assert dialog.values()["pitch_mode"] == "Minimum"
        assert dialog.values()["pitch"] == 12.0
        assert dialog.average_pitch_spin.value() == 14.0
        assert dialog.maximum_pitch_spin.value() == 16.0
        dialog.maximum_pitch_spin.setValue(20.0)
        assert dialog.values()["pitch_mode"] == "Maximum"
        assert dialog.minimum_pitch_spin.value() == 16.0
        assert dialog.average_pitch_spin.value() == 18.0
        dialog.average_pitch_spin.setValue(20.0)
        assert dialog.values()["pitch_mode"] == "Average"
        assert dialog.minimum_pitch_spin.value() == 18.0
        assert dialog.maximum_pitch_spin.value() == 22.0

        # Locked clocks roll together around the mother line and keep the pitch.
        dialog.start_clock_spin.setValue(30.0)
        assert dialog.values()["start_clock"] == 30.0
        assert dialog.end_clock_spin.value() == 120.0
        assert dialog.values()["end_clock"] == 120.0
        dialog.end_clock_spin.setValue(150.0)
        assert dialog.start_clock_spin.value() == 60.0
        assert dialog.values()["start_clock"] == 60.0
        assert dialog.values()["end_clock"] == 150.0
        assert dialog.values()["pitch"] == 20.0

        # Unlocked clocks are independent and let the pitch follow.
        dialog.lock_clocks_checkbox.setChecked(False)
        assert dialog.start_clock_spin.value() == 60.0
        assert dialog.end_clock_spin.value() == 150.0
        assert dialog.values()["clock_drive"] is True
        dialog.end_clock_spin.setValue(200.0)
        values = dialog.values()
        assert values["start_clock"] == 60.0 and values["end_clock"] == 200.0
        assert values["clock_drive"] is True
        dialog.average_pitch_spin.setValue(15.0)
        values = dialog.values()
        assert values["clock_drive"] is False
        assert values["pitch"] == 15.0
        assert dialog.end_clock_spin.value() == 150.0
        dialog.lock_clocks_checkbox.setChecked(True)

        # Start and end conditions still change their radius fields.
        dialog.start_condition_combo.setCurrentText("Continuous")
        assert dialog.start_radius_spin.value() == 0.0
        assert not dialog.start_radius_spin.isEnabled()
        assert dialog.values()["start_radius"] == 0.0
        dialog.end_radius_spin.setValue(0.0)
        dialog.start_condition_combo.setCurrentText("Free")
        assert dialog.start_radius_spin.isEnabled()
        assert not dialog.ok_button.isEnabled()
        assert "both be zero" in dialog.error_label.text().lower()
        dialog.start_radius_spin.setValue(10.0)
        assert dialog.ok_button.isEnabled()
        dialog.average_pitch_spin.setValue(0.0)
        assert dialog.average_pitch_spin.value() >= 1e-6
        dialog.average_pitch_spin.setValue(5.0)
        assert dialog.ok_button.isEnabled()
        dialog.end_radius_spin.setValue(10.0)
        dialog.end_condition_combo.setCurrentText("Continuous")
        assert dialog.end_radius_spin.value() == 0.0
        assert not dialog.end_radius_spin.isEnabled()
        dialog.end_condition_combo.setCurrentText("Free")
        dialog.end_radius_spin.setValue(10.0)
        dialog.hand_combo.setCurrentText("Left")
        assert dialog.values()["hand"] == "Left"
        dialog._accept()
        assert dialog.action() == "ok"
    finally:
        dialog.deleteLater()

    spiral = helixdialog.HelixDialog(
        None,
        "Helix/Spiral",
        {
            "kind": "spiral",
            "hand": "Right",
            "pitch": 5.0,
            "start_radius": 5.0,
            "end_radius": 25.0,
        },
        options={
            "kind": "spiral",
            "source_text": "Flat spiral at the sketch origin",
            "can_repick": True,
            "repick_label": "Re-pick centre",
        },
        validate=validate,
    )
    try:
        assert "point spiral" in spiral.notice_label.text().lower()
        assert not hasattr(spiral, "pitch_mode_group")
        assert not hasattr(spiral, "closed_checkbox")
        assert not hasattr(spiral, "lock_clocks_checkbox")
        assert not hasattr(spiral, "start_condition_combo")
        assert not hasattr(spiral, "end_condition_combo")
        assert not hasattr(spiral, "start_clock_spin")
        assert not hasattr(spiral, "pitch_mode")
        assert spiral.start_radius_spin.isEnabled()
        assert spiral.end_radius_spin.isEnabled()
        assert spiral.repick_button is not None
        assert spiral.repick_button.text() == "Re-pick centre"
        spiral.end_radius_spin.setValue(5.0)
        assert not spiral.ok_button.isEnabled()
        assert "different" in spiral.error_label.text().lower()
        spiral.end_radius_spin.setValue(10.0)
        assert spiral.ok_button.isEnabled()
        values = spiral.values()
        assert values["pitch_mode"] == "Average", values
        assert values["start_condition"] == "Free", values
        assert values["end_condition"] == "Free", values
        spiral._repick()
        assert spiral.action() == "repick"
    finally:
        spiral.deleteLater()


def test_the_helix_dialog_edits_expressions():
    """Pitch and radii get the same fx editor and Clear expression controls."""
    from freecad.Sketch3D import helixdialog

    def validate(values):
        if values["pitch"] <= 0:
            return False, "Pitch must be greater than zero."
        if values.get("kind") == "spiral" and (
            values["start_radius"] == values["end_radius"]
        ):
            return False, "A flat spiral needs different start and end radii."
        return True, ""

    values_by_expression = {
        "Sheet.pitch": 25.0,
        "Sheet.r0": 6.0,
        "Sheet.r1": 10.0,
        "Sheet.turns": 6.0,
    }

    def evaluator(field, text):
        text = str(text).strip()
        if text in values_by_expression:
            return values_by_expression[text]
        if text == "30 deg":
            raise ValueError(
                "This expression is not a length. Use mm, in or another length unit."
            )
        if text == "5 mm":
            raise ValueError(
                "This expression must be a plain number, without a unit."
            )
        raise ValueError("Unknown expression.")

    params = {
        "kind": "path",
        "hand": "Right",
        "pitch": 20.0,
        "pitch_mode": "Average",
        "start_radius": 10.0,
        "end_radius": 10.0,
        "start_condition": "Free",
        "end_condition": "Free",
        "expressions": {},
    }
    dialog = helixdialog.HelixDialog(
        None,
        "Helix/Spiral",
        params,
        options={
            "kind": "path",
            "source_text": "Mother path: 1 segment(s), length 100 mm",
            "expression_evaluator": evaluator,
            "expression_suggestions": ["Constraints.Width"],
        },
        validate=validate,
    )
    try:
        assert dialog.pitch_expression_button.objectName() == (
            "helixExpressionButton_pitch"
        )
        assert dialog.start_radius_expression_button.objectName() == (
            "helixExpressionButton_start_radius"
        )
        assert dialog.end_radius_clear_button.objectName() == (
            "helixClearExpression_end_radius"
        )
        assert dialog.turns_expression_button.objectName() == (
            "helixExpressionButton_turns"
        )
        assert dialog.turns_clear_button.objectName() == (
            "helixClearExpression_turns"
        )
        assert dialog.pitch_spin.isEnabled()
        assert dialog.turns_expression_button.isEnabled()
        record = {}

        def drive_pitch():
            expression_dialog = QtWidgets.QApplication.activeModalWidget()
            record["expression_dialog"] = type(expression_dialog).__name__
            edit = expression_dialog.findChild(
                QtWidgets.QLineEdit, "expressionValue"
            )
            preview = expression_dialog.findChild(
                QtWidgets.QLabel, "expressionPreview"
            )
            error = expression_dialog.findChild(
                QtWidgets.QLabel, "expressionError"
            )
            record["initial_expression"] = edit.text()
            edit.setText("Sheet.pitch")
            record["preview"] = preview.text()
            record["error_visible"] = error.isVisible()
            expression_dialog._try_accept()

        QtCore.QTimer.singleShot(30, drive_pitch)
        dialog.pitch_expression_button.click()
        assert record["expression_dialog"] == "ExpressionDialog", record
        assert record["initial_expression"] == "20 mm", record
        assert record["preview"] == "= 25 mm", record
        assert record["error_visible"] is False, record
        assert dialog.values()["pitch"] == 25.0, dialog.values()
        assert dialog.values()["expressions"] == {"pitch": "Sheet.pitch"}
        assert not dialog.pitch_spin.isEnabled()
        assert not dialog.turns_spin.isEnabled()
        assert not dialog.turns_expression_button.isEnabled()
        assert "expression" in dialog.turns_spin.toolTip().lower()
        assert not dialog._expression_widgets["pitch"].isHidden()
        label = dialog.pitch_expression_label.text()
        assert "Sheet.pitch" in label and "25 mm" in label, label
        assert dialog.ok_button.isEnabled()

        # Clearing the expression keeps the last value and unlocks the spin box.
        dialog.pitch_clear_button.click()
        assert dialog.values()["expressions"] == {}
        assert dialog.pitch_spin.isEnabled()
        assert dialog.turns_spin.isEnabled()
        assert dialog.turns_expression_button.isEnabled()
        assert dialog.pitch_spin.value() == 25.0
        assert dialog._expression_widgets["pitch"].isHidden()

        turns_record = {}

        def drive_turns():
            expression_dialog = QtWidgets.QApplication.activeModalWidget()
            turns_record["family"] = getattr(
                expression_dialog, "_family", None
            )
            edit = expression_dialog.findChild(
                QtWidgets.QLineEdit, "expressionValue"
            )
            preview = expression_dialog.findChild(
                QtWidgets.QLabel, "expressionPreview"
            )
            error = expression_dialog.findChild(
                QtWidgets.QLabel, "expressionError"
            )
            turns_record["initial"] = edit.text()
            edit.setText("Sheet.turns")
            turns_record["preview"] = preview.text()
            turns_record["error_visible"] = error.isVisible()
            expression_dialog._try_accept()

        QtCore.QTimer.singleShot(30, drive_turns)
        dialog.turns_expression_button.click()
        assert turns_record["family"] == "Number", turns_record
        assert "mm" not in turns_record["initial"].lower(), turns_record
        assert "deg" not in turns_record["initial"].lower(), turns_record
        assert turns_record["preview"] == "= 6", turns_record
        assert turns_record["error_visible"] is False, turns_record
        values = dialog.values()
        assert values["expressions"] == {"turns": "Sheet.turns"}, values
        assert values["turns"] == 6.0 and values["turn_drive"] is True, values
        assert not dialog.turns_spin.isEnabled()
        assert not dialog.pitch_spin.isEnabled()
        assert not dialog.pitch_expression_button.isEnabled()
        assert dialog.turns_expression_button.isEnabled()
        turns_label = dialog.turns_expression_label.text()
        assert "Sheet.turns" in turns_label and "6" in turns_label, turns_label
        assert "mm" not in turns_label.lower(), turns_label
        assert dialog.ok_button.isEnabled()

        # Clearing a turns expression keeps the last number as plain turns.
        dialog.turns_clear_button.click()
        values = dialog.values()
        assert values["expressions"] == {}, values
        assert values["turns"] == 6.0 and values["turn_drive"] is True, values
        assert dialog.turns_spin.isEnabled()
        assert dialog.pitch_spin.isEnabled()
        assert dialog.pitch_expression_button.isEnabled()
        assert dialog.turns_spin.value() == 6.0

        started = {}

        def drive_start_radius():
            expression_dialog = QtWidgets.QApplication.activeModalWidget()
            edit = expression_dialog.findChild(
                QtWidgets.QLineEdit, "expressionValue"
            )
            started["initial_expression"] = edit.text()
            edit.setText("Sheet.r0")
            expression_dialog._try_accept()

        QtCore.QTimer.singleShot(30, drive_start_radius)
        dialog.start_radius_expression_button.click()
        assert started["initial_expression"] == "10 mm", started
        assert dialog.values()["start_radius"] == 6.0
        assert dialog.values()["expressions"] == {"start_radius": "Sheet.r0"}
        assert not dialog.start_radius_spin.isEnabled()

        # A Continuous end keeps the expression stored but the radius at zero.
        dialog.start_condition_combo.setCurrentText("Continuous")
        assert dialog.values()["start_radius"] == 0.0
        assert dialog.values()["expressions"] == {"start_radius": "Sheet.r0"}
        assert not dialog.start_radius_spin.isEnabled()
        dialog.start_condition_combo.setCurrentText("Free")
        assert dialog.values()["start_radius"] == 6.0
        dialog._accept()
        assert dialog.action() == "ok"
    finally:
        dialog.deleteLater()

    # Bad stored expressions keep OK disabled and show the evaluator message.
    bad = helixdialog.HelixDialog(
        None,
        "Helix/Spiral",
        {**params, "expressions": {"end_radius": "30 deg"}},
        options={
            "kind": "path",
            "expression_evaluator": evaluator,
        },
        validate=validate,
    )
    try:
        assert not bad.ok_button.isEnabled()
        assert "not a length" in bad.error_label.text().lower(), bad.error_label.text()
        assert bad.values()["expressions"] == {"end_radius": "30 deg"}
        assert not bad.end_radius_spin.isEnabled()
    finally:
        bad.deleteLater()

    bad_turns = helixdialog.HelixDialog(
        None,
        "Helix/Spiral",
        {**params, "expressions": {"turns": "5 mm"}},
        options={
            "kind": "path",
            "expression_evaluator": evaluator,
        },
        validate=validate,
    )
    try:
        assert not bad_turns.ok_button.isEnabled()
        assert "plain number" in bad_turns.error_label.text().lower(), (
            bad_turns.error_label.text()
        )
        assert bad_turns.values()["expressions"] == {"turns": "5 mm"}
        assert not bad_turns.turns_spin.isEnabled()
        assert not bad_turns.pitch_spin.isEnabled()
        assert not bad_turns.pitch_expression_button.isEnabled()
    finally:
        bad_turns.deleteLater()

    open_small = helixdialog.HelixDialog(
        None,
        "Helix/Spiral",
        {**params, "expressions": {"turns": "0.5"}},
        options={"kind": "path"},
        validate=validate,
    )
    try:
        assert not open_small.ok_button.isEnabled()
        assert "at least one turn" in open_small.error_label.text().lower(), (
            open_small.error_label.text()
        )
    finally:
        open_small.deleteLater()

    closed_small = helixdialog.HelixDialog(
        None,
        "Helix/Spiral",
        {
            "kind": "path",
            "hand": "Right",
            "pitch": 20.0,
            "pitch_mode": "Average",
            "start_radius": 8.0,
            "end_radius": 8.0,
            "start_condition": "Free",
            "end_condition": "Free",
            "closed": True,
            "expressions": {"turns": "1"},
        },
        options={"kind": "path", "scenario": "closed_path"},
        validate=validate,
    )
    try:
        assert not closed_small.ok_button.isEnabled()
        assert "more than one turn" in closed_small.error_label.text().lower(), (
            closed_small.error_label.text()
        )
    finally:
        closed_small.deleteLater()

    # The flat spiral dialog uses the same expression controls.
    spiral = helixdialog.HelixDialog(
        None,
        "Helix/Spiral",
        {
            "kind": "spiral",
            "hand": "Right",
            "pitch": 20.0,
            "start_radius": 3.0,
            "end_radius": 10.0,
            "expressions": {
                "pitch": "Sheet.pitch",
                "end_radius": "Sheet.r1",
            },
        },
        options={
            "kind": "spiral",
            "source_text": "Flat spiral at the sketch origin",
            "expression_evaluator": evaluator,
        },
        validate=validate,
    )
    try:
        assert spiral.values()["pitch"] == 25.0, spiral.values()
        assert spiral.values()["end_radius"] == 10.0, spiral.values()
        assert spiral.values()["expressions"] == {
            "pitch": "Sheet.pitch",
            "end_radius": "Sheet.r1",
        }
        assert not spiral.pitch_spin.isEnabled()
        assert not spiral.turns_spin.isEnabled()
        assert "expression" in spiral.turns_spin.toolTip().lower()
        assert not spiral.end_radius_spin.isEnabled()
        assert spiral.start_radius_spin.isEnabled()
        assert not spiral.turns_expression_button.isEnabled()
        assert spiral.ok_button.isEnabled()
    finally:
        spiral.deleteLater()

    spiral_turns = helixdialog.HelixDialog(
        None,
        "Helix/Spiral",
        {
            "kind": "spiral",
            "hand": "Right",
            "pitch": 20.0,
            "start_radius": 3.0,
            "end_radius": 10.0,
            "expressions": {"turns": "Sheet.turns"},
        },
        options={
            "kind": "spiral",
            "source_text": "Flat spiral at the sketch origin",
            "expression_evaluator": evaluator,
        },
        validate=validate,
    )
    try:
        values = spiral_turns.values()
        assert values["turns"] == 6.0 and values["turn_drive"] is True, values
        assert values["expressions"] == {"turns": "Sheet.turns"}, values
        assert not spiral_turns.turns_spin.isEnabled()
        assert not spiral_turns.pitch_spin.isEnabled()
        assert not spiral_turns.pitch_expression_button.isEnabled()
        assert spiral_turns.turns_expression_button.isEnabled()
        label = spiral_turns.turns_expression_label.text()
        assert "Sheet.turns" in label and "6" in label, label
        assert "mm" not in label.lower(), label
        assert spiral_turns.ok_button.isEnabled()
    finally:
        spiral_turns.deleteLater()

    # Clearing Turns while a pitch expression remains leaves Pitch in control.
    both = helixdialog.HelixDialog(
        None,
        "Helix/Spiral",
        {
            **params,
            "expressions": {
                "pitch": "Sheet.pitch",
                "turns": "Sheet.turns",
            },
        },
        options={
            "kind": "path",
            "expression_evaluator": evaluator,
        },
        validate=validate,
    )
    try:
        assert both.values()["expressions"] == {
            "pitch": "Sheet.pitch",
            "turns": "Sheet.turns",
        }
        both.turns_clear_button.click()
        values = both.values()
        assert values["expressions"] == {"pitch": "Sheet.pitch"}, values
        assert values["turn_drive"] is False, values
        assert values["pitch"] == 25.0, values
    finally:
        both.deleteLater()


def test_the_panel_creates_edits_and_repicks_a_helix_with_expressions():
    document = App.newDocument("panel_helix_expressions")
    sheet = document.addObject("Spreadsheet::Sheet", "Sheet")
    sheet.set("A1", "20 mm")
    sheet.setAlias("A1", "pitch")
    sheet.set("A2", "8 mm")
    sheet.setAlias("A2", "r0")
    sheet.set("A3", "8 mm")
    sheet.setAlias("A3", "r1")
    document.recompute()
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (100, 0, 0))
    first_segment = core.add_segment(sketch, first, second)
    third = core.add_point(sketch, (0, 50, 0))
    fourth = core.add_point(sketch, (0, 150, 0))
    second_segment = core.add_segment(sketch, third, fourth)
    width = core.add_constraint(
        sketch, {"type": "Distance", "refs": [first, second], "value": 100.0}
    )
    assert core.set_constraint_name(sketch, width, "Width")
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original = taskpanel._prompt_helix
    calls = []

    def fake_prompt(parent, title, params, options=None, validate=None):
        calls.append(
            {
                "title": title,
                "params": dict(params),
                "options": dict(options or {}),
            }
        )
        assert panel._helix_preview is not None
        if len(calls) == 1:
            evaluator = options.get("expression_evaluator")
            assert callable(evaluator), options
            assert evaluator("pitch", "Sheet.pitch") == 20.0
            assert "Constraints.Width" in options.get(
                "expression_suggestions", ()
            ), options
            return {
                **params,
                "pitch": 20.0,
                "start_radius": 8.0,
                "end_radius": 8.0,
                "expressions": {
                    "pitch": "Sheet.pitch",
                    "start_radius": "Sheet.r0",
                    "end_radius": "Sheet.r1",
                },
            }
        if len(calls) == 2:
            return {
                **params,
                "pitch": 25.0,
                "start_radius": 6.0,
                "end_radius": 10.0,
                "expressions": {"start_radius": "Sheet.r0"},
            }
        if len(calls) == 3:
            return dict(params), "repick"
        return dict(params)

    taskpanel._prompt_helix = fake_prompt
    try:
        panel._select(segments=[first_segment])
        panel.start_helix_tool()
        assert len(calls) == 1 and calls[0]["title"] == "Helix/Spiral"
        entry = core.helices(sketch)[0]
        assert entry["expressions"] == {
            "pitch": "Sheet.pitch",
            "start_radius": "Sheet.r0",
            "end_radius": "Sheet.r1",
        }, entry
        assert sketch.SolvedOK, sketch.SolverMessage
        assert abs(core.helix_parameters(sketch, 0)["pitch"] - 20.0) < 1e-6

        sheet.set("A1", "25 mm")
        document.recompute()
        params = core.helix_parameters(sketch, 0)
        assert abs(params["pitch"] - 25.0) < 1e-4, params

        # Editing keeps only the start radius expression and prunes the others.
        panel._select(helices=[0])
        panel.start_helix_tool()
        assert len(calls) == 2 and calls[1]["title"] == "Edit Helix/Spiral"
        assert calls[1]["params"]["expressions"] == {
            "pitch": "Sheet.pitch",
            "start_radius": "Sheet.r0",
            "end_radius": "Sheet.r1",
        }, calls[1]["params"]
        entry = core.helices(sketch)[0]
        assert entry["expressions"] == {"start_radius": "Sheet.r0"}, entry
        assert set(entry["expression_properties"]) == {"start_radius"}, entry
        remaining = set(entry["expression_properties"].values())
        assert not any(
            name.startswith("HelixValue") and name not in remaining
            for name in sketch.PropertiesList
        ), sketch.PropertiesList
        assert abs(core.helix_parameters(sketch, 0)["pitch"] - 25.0) < 1e-4

        sheet.set("A2", "9 mm")
        document.recompute()
        params = core.helix_parameters(sketch, 0)
        assert abs(params["start_radius"] - 9.0) < 1e-4, params

        # Re-picking the mother path keeps the expression and its property.
        panel.start_helix_tool()
        assert len(calls) == 3
        assert calls[2]["params"]["expressions"] == {
            "start_radius": "Sheet.r0"
        }, calls[2]["params"]
        assert panel._helix_repick == 0
        panel._select(segments=[second_segment])
        panel.start_helix_tool()
        assert len(calls) == 4
        entry = core.helices(sketch)[0]
        assert entry["path"] == [["Segment", second_segment, False]], entry
        assert entry["expressions"] == {"start_radius": "Sheet.r0"}, entry
        assert entry["expression_properties"]["start_radius"] in sketch.PropertiesList
        assert abs(core.helix_parameters(sketch, 0)["start_radius"] - 9.0) < 1e-4
        assert sketch.SolvedOK, sketch.SolverMessage
        start_offset = App.Vector(*sketch.Points[entry["start_point"]]) - App.Vector(
            *sketch.Points[third]
        )
        assert abs(start_offset.Length - 9.0) < 1e-4, start_offset
    finally:
        taskpanel._prompt_helix = original
        panel.reject()
        App.closeDocument(document.Name)


def test_a_double_click_on_a_helix_opens_the_edit_dialog():
    document = App.newDocument("panel_helix_double")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (100, 0, 0))
    segment = core.add_segment(sketch, first, second)
    core.add_helix(
        sketch,
        {
            "kind": "path",
            "path": [["Segment", segment, False]],
            "hand": "Right",
            "pitch": 20.0,
            "start_radius": 10.0,
            "end_radius": 10.0,
        },
    )
    core.solve(sketch, recompute=True)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original = taskpanel._prompt_helix
    calls = []

    def fake_prompt(parent, title, params, options=None, validate=None):
        calls.append((title, dict(params), dict(options or {})))
        return None

    taskpanel._prompt_helix = fake_prompt
    try:
        target = None
        for point in core.helix_curve_points(sketch, 0):
            screen = screen_of(point)
            if abs(screen[1] - 300.0) > 8.0 and 320.0 < screen[0] < 380.0:
                target = screen
                break
        assert target is not None
        panel._click_select(target)
        assert panel.selected_helices == [0], panel.selected_helices
        panel._click_select(target)
        for _attempt in range(200):
            _app.processEvents()
            if calls:
                break
            time.sleep(0.001)
        assert calls and calls[0][0] == "Edit Helix/Spiral", calls
        assert calls[0][2]["can_repick"] is True
    finally:
        taskpanel._prompt_helix = original
        panel.reject()
        App.closeDocument(document.Name)


def test_the_view_provider_draws_selects_and_previews_a_helix():
    from freecad.Sketch3D import viewprovider

    document = App.newDocument("panel_helix_view")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (100, 0, 0))
    segment = core.add_segment(sketch, first, second)
    core.add_helix(
        sketch,
        {
            "kind": "path",
            "path": [["Segment", segment, False]],
            "hand": "Right",
            "pitch": 20.0,
            "start_radius": 10.0,
            "end_radius": 10.0,
        },
    )
    core.solve(sketch, recompute=True)
    view_object = FakeViewObject(sketch)
    proxy = viewprovider.ViewProviderSketch(view_object)
    proxy.attach(view_object)
    proxy.refresh()
    target = None
    for point in core.helix_curve_points(sketch, 0):
        screen = screen_of(point)
        if abs(screen[1] - 300.0) > 8.0 and 320.0 < screen[0] < 380.0:
            target = screen
            break
    assert target is not None
    assert proxy.helix_at(target) == 0
    assert proxy.sub_element_at(target) == "Edge2"
    proxy.set_selection(helices=[0])
    assert proxy.nodes.highlight_root.getNumChildren() >= 1
    preview = [(0, 0, 0), (10, 10, 10), (20, 0, 0)]
    proxy.set_preview_helix(preview)
    assert proxy.preview_helix == [tuple(float(c) for c in p) for p in preview]
    assert (10.0, 10.0, 10.0) in scene_coordinates(proxy.nodes.geometry_root)
    proxy.set_preview_helix(None)
    assert proxy.preview_helix is None
    assert (10.0, 10.0, 10.0) not in scene_coordinates(proxy.nodes.geometry_root)
    proxy.set_preview_helix(preview)
    proxy.set_preview(None, None)
    assert proxy.preview_helix is None
    assert (10.0, 10.0, 10.0) not in scene_coordinates(proxy.nodes.geometry_root)
    core.set_construction(sketch, "Helix", 0, True)
    proxy.refresh()
    assert proxy.helix_at(target) == 0
    App.closeDocument(document.Name)


def test_the_helix_command_is_active_only_with_an_open_panel():
    from freecad.Sketch3D import commands

    document = App.newDocument("panel_helix_command")
    sketch = core.create(document)
    command = commands.HelixCommand()
    assert command.IsActive() is False
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original_panel = taskpanel._open_panel
    taskpanel._open_panel = panel
    try:
        assert taskpanel.current_panel() is panel
        assert command.IsActive() is True
        called = []
        original = panel.start_helix_tool
        panel.start_helix_tool = lambda: called.append(True)
        try:
            command.Activated()
        finally:
            panel.start_helix_tool = original
        assert called == [True]
    finally:
        taskpanel._open_panel = original_panel
        panel.reject()
        App.closeDocument(document.Name)
    assert command.IsActive() is False


def test_the_geometry_commands_run_the_panel_tools():
    """Each toolbar button starts its tool and pressing it again ends it."""
    from freecad.Sketch3D import commands

    document = App.newDocument("panel_tool_commands")
    sketch = core.create(document)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original_panel = taskpanel._open_panel
    taskpanel._open_panel = panel
    try:
        for tool, name in commands.TOOL_COMMANDS.items():
            command = _GUI._commands[name]
            assert command.IsActive() is True, name
            command.Activated()
            assert panel.tool == tool, (tool, panel.tool)
            assert panel.instructions.text() == taskpanel._INSTRUCTIONS[tool]
            # A second press puts the tool away, as the old panel button did.
            command.Activated()
            assert panel.tool is None, (tool, panel.tool)

        # Switching from one tool to another leaves only the new one running.
        _GUI._commands[commands.TOOL_COMMANDS["line"]].Activated()
        _GUI._commands[commands.TOOL_COMMANDS["circle"]].Activated()
        assert panel.tool == "circle", panel.tool
    finally:
        taskpanel._open_panel = original_panel
        panel.reject()
        App.closeDocument(document.Name)
    assert _GUI._commands[commands.TOOL_COMMANDS["line"]].IsActive() is False


def test_the_geometry_buttons_follow_the_running_tool():
    """Toolbar check marks follow the panel tool and construction mode."""
    from freecad.Sketch3D import commands

    class FakeAction:
        def __init__(self, name):
            self._name = name
            self.checked = False
            self.blocked = None

        def objectName(self):
            return self._name

        def isChecked(self):
            return self.checked

        def setChecked(self, checked):
            self.checked = bool(checked)

        def blockSignals(self, blocked):
            previous, self.blocked = self.blocked, blocked
            return previous

    tool_commands = {
        **commands.TOOL_COMMANDS,
        **commands.CORNER_COMMANDS,
        commands.EXTERNAL_TOOL: commands.EXTERNAL_COMMAND,
    }
    actions = {name: FakeAction(name) for name in tool_commands.values()}
    actions[commands.CONSTRUCTION_COMMAND] = FakeAction(commands.CONSTRUCTION_COMMAND)
    main = types.SimpleNamespace(
        findChildren=lambda _kind: list(actions.values())
    )
    had_window = hasattr(_GUI, "getMainWindow")
    previous_window = getattr(_GUI, "getMainWindow", None)
    _GUI.getMainWindow = lambda: main

    document = App.newDocument("panel_tool_sync")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_segment(sketch, 0, 1)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original_panel = taskpanel._open_panel
    taskpanel._open_panel = panel
    closed = False
    try:
        def checked_tools():
            return {
                tool
                for tool, name in tool_commands.items()
                if actions[name].isChecked()
            }

        assert checked_tools() == set(), checked_tools()
        line = _GUI._commands[commands.TOOL_COMMANDS["line"]]
        line.Activated(True)
        assert panel.tool == "line", panel.tool
        assert checked_tools() == {"line"}, checked_tools()
        # A second checked press leaves the tool running; unchecking ends it.
        line.Activated(True)
        assert panel.tool == "line", panel.tool
        line.Activated(False)
        assert panel.tool is None, panel.tool
        assert checked_tools() == set(), checked_tools()

        circle = _GUI._commands[commands.TOOL_COMMANDS["circle"]]
        circle.Activated(True)
        assert checked_tools() == {"circle"}, checked_tools()
        panel._on_key({"Key": "ESCAPE", "State": "DOWN"})
        assert panel.tool is None, panel.tool
        assert checked_tools() == set(), checked_tools()

        panel._set_tool("arc")
        assert checked_tools() == {"arc"}, checked_tools()
        panel._set_tool("point")
        assert checked_tools() == {"point"}, checked_tools()

        # Fillet and Chamfer are active tools as well: their button stays
        # pressed while they wait, and Escape or a second press ends them.
        fillet = _GUI._commands[commands.CORNER_COMMANDS["fillet"]]
        fillet.Activated(True)
        assert panel.tool == "fillet", panel.tool
        assert checked_tools() == {"fillet"}, checked_tools()
        panel._on_key({"Key": "ESCAPE", "State": "DOWN"})
        assert panel.tool is None, panel.tool
        assert checked_tools() == set(), checked_tools()
        fillet.Activated(True)
        assert checked_tools() == {"fillet"}, checked_tools()
        fillet.Activated(False)
        assert panel.tool is None, panel.tool
        assert checked_tools() == set(), checked_tools()

        # Import external geometry is an active tool as well: with nothing to
        # import its button stays pressed while it waits for a view pick.
        external = _GUI._commands[commands.EXTERNAL_COMMAND]
        assert external.IsActive() is True
        original_selection = _GUI.Selection.getSelectionEx
        _GUI.Selection.getSelectionEx = lambda: []
        try:
            external.Activated(True)
            assert panel.tool == "external", panel.tool
            assert checked_tools() == {"external"}, checked_tools()
            panel._on_key({"Key": "ESCAPE", "State": "DOWN"})
            assert panel.tool is None, panel.tool
            assert checked_tools() == set(), checked_tools()
            external.Activated(True)
            assert checked_tools() == {"external"}, checked_tools()
            external.Activated(False)
            assert panel.tool is None, panel.tool
            assert checked_tools() == set(), checked_tools()
        finally:
            _GUI.Selection.getSelectionEx = original_selection

        # With two segments selected the tool acts at once; FreeCAD has
        # already checked the button, and the command must clear it again.
        core.add_point(sketch, (0, 20, 0))
        core.add_segment(sketch, 0, 2)
        panel._select(segments=[0, 1])
        actions[commands.CORNER_COMMANDS["fillet"]].checked = True
        original_prompt = taskpanel._prompt_quantity
        taskpanel._prompt_quantity = staticmethod(
            lambda *args, **kwargs: (0.0, False)
        )
        try:
            fillet.Activated(True)
        finally:
            taskpanel._prompt_quantity = original_prompt
        assert panel.tool is None, panel.tool
        assert checked_tools() == set(), checked_tools()
        panel._select()

        # The Construction button shows the drawing mode, not the selection:
        # with nothing selected it flips the mode, and a selection toggler
        # leaves the mode alone and keeps its check mark.
        construction = _GUI._commands[commands.CONSTRUCTION_COMMAND]
        assert construction.IsActive() is True

        def construction_checked():
            return actions[commands.CONSTRUCTION_COMMAND].isChecked()

        def press_construction():
            # FreeCAD flips a checkable action before calling Activated(index).
            action = actions[commands.CONSTRUCTION_COMMAND]
            action.checked = not action.checked
            construction.Activated(action.checked)

        assert not construction_checked()
        press_construction()  # unchecked -> checked: drawing mode on
        assert panel.construction_mode is True
        assert construction_checked(), "drawing mode shows on the button"

        # With a selection, pressing the checked button toggles the selection;
        # FreeCAD unchecks the action first, and the command restores the check
        # to the drawing mode.
        panel._select(segments=[0])
        press_construction()
        assert core.construction(sketch, "Segment") == [True, False]
        assert panel.construction_mode is True
        assert construction_checked(), "selection edit leaves the mode check alone"
        panel._select()

        press_construction()  # checked -> unchecked: drawing mode off
        assert panel.construction_mode is False
        assert not construction_checked()

        # With a selection and the mode off, pressing the unchecked button
        # edits the selection and clears the check again.
        panel._select(segments=[0])
        press_construction()
        assert core.construction(sketch, "Segment") == [False, False]
        assert panel.construction_mode is False
        assert not construction_checked(), "a selection edit does not turn the mode on"
        panel._select()

        # The no-argument call still toggles, and closing with the mode on
        # clears the toolbar button.
        construction.Activated()
        assert panel.construction_mode is True
        assert construction_checked()
        panel.reject()
        closed = True
        assert checked_tools() == set(), checked_tools()
        assert not construction_checked(), "closed panel clears the Construction button"
    finally:
        taskpanel._open_panel = original_panel
        if had_window:
            _GUI.getMainWindow = previous_window
        else:
            delattr(_GUI, "getMainWindow")
        if not closed:
            panel.reject()
        App.closeDocument(document.Name)
    assert _GUI._commands[commands.TOOL_COMMANDS["point"]].IsActive() is False
    assert _GUI._commands[commands.CONSTRUCTION_COMMAND].IsActive() is False
    assert _GUI._commands[commands.EXTERNAL_COMMAND].IsActive() is False


def test_external_geometry_import_converts_vertices_edges_faces_and_curves():
    """Edges, arcs, circles, face outlines, vertices and curves import really."""
    import Part

    document = App.newDocument("panel_external_core")
    try:
        sketch = core.create(document)
        line = Part.makeLine(App.Vector(0, 0, 0), App.Vector(10, 0, 0))
        arc = Part.Arc(
            App.Vector(0, 10, 0), App.Vector(10, 20, 0), App.Vector(20, 10, 0)
        ).toShape()
        circle = Part.makeCircle(4.0, App.Vector(30, 0, 0), App.Vector(0, 0, 1))
        vertex = Part.Vertex(App.Vector(0, 30, 5))
        summary = core.import_external_geometry(
            sketch, [line, arc, circle, vertex]
        )
        assert summary == {
            "points": 8,
            "segments": 1,
            "arcs": 1,
            "circles": 1,
            "bsplines": 0,
            "total": 11,
        }, summary
        points = [tuple(float(c) for c in point) for point in sketch.Points]
        assert len(points) == 8, points
        assert (0.0, 30.0, 5.0) in points, points
        assert core.segments(sketch) == [(0, 1)], core.segments(sketch)
        assert core.arcs(sketch) == [(2, 3, 4)], core.arcs(sketch)
        assert core.circles(sketch) == [(5, 6)], core.circles(sketch)
        assert core.construction(sketch, "Segment") == [False]
        core.solve(sketch, recompute=True)

        # A face imports every boundary edge as a closed chain of shared points.
        face_sketch = core.create(document)
        box = Part.makeBox(10, 6, 4)
        box.translate(App.Vector(100, 0, 0))
        summary = core.import_external_geometry(face_sketch, [box.Faces[0]])
        assert summary == {
            "points": 4,
            "segments": 4,
            "arcs": 0,
            "circles": 0,
            "bsplines": 0,
            "total": 8,
        }, summary
        face_points = [
            tuple(float(c) for c in point) for point in face_sketch.Points
        ]
        assert all(point[0] >= 100.0 - 1e-6 for point in face_points), face_points
        used = sorted(
            index for pair in core.segments(face_sketch) for index in pair
        )
        assert used == [0, 0, 1, 1, 2, 2, 3, 3], used

        # A B-spline edge and a helix shape (also a B-spline edge) arrive as
        # real B-spline curves with their poles locked; the ellipse still
        # becomes a closed chain of sampled straight segments.
        curve_sketch = core.create(document)
        spline = Part.BSplineCurve()
        spline.interpolate(
            [App.Vector(0, 0, 0), App.Vector(5, 3, 0), App.Vector(10, 0, 0)]
        )
        helix_edge = Part.makeHelix(5, 20, 8).Edges[0]
        ellipse_edge = Part.Ellipse(App.Vector(5, 3, 0), 8, 4).toShape()
        summary = core.import_external_geometry(
            curve_sketch, [spline.toShape(), helix_edge, ellipse_edge]
        )
        assert summary["arcs"] == 0 and summary["circles"] == 0, summary
        assert summary["bsplines"] == 2, summary
        assert summary["segments"] > 0, summary
        assert summary["total"] == (
            summary["points"] + summary["segments"] + summary["bsplines"]
        ), summary
        assert len(core.locked_points(curve_sketch)) == summary["points"]
        core.solve(curve_sketch, recompute=True)
        profile = core.profile_shape(curve_sketch)
        types = [edge.Curve.TypeId for edge in profile.Edges]
        assert types.count("Part::GeomBSplineCurve") == 2, types
        assert types.count("Part::GeomLine") == summary["segments"], types
        assert len(core.bsplines(curve_sketch)) == 2
    finally:
        App.closeDocument(document.Name)


def test_external_geometry_import_can_start_as_construction_and_toggle():
    """Imported geometry becomes construction on request and toggles back."""
    import Part

    document = App.newDocument("panel_external_construction")
    try:
        sketch = core.create(document)
        line = Part.makeLine(App.Vector(0, 0, 0), App.Vector(10, 0, 0))
        summary = core.import_external_geometry(sketch, [line], construction=True)
        assert summary["total"] == 3, summary
        assert core.construction(sketch, "Point") == [True, True]
        assert core.construction(sketch, "Segment") == [True]
        count, state = core.toggle_construction(
            sketch, points=[0, 1], segments=[0]
        )
        assert (count, state) == (3, False), (count, state)
        assert core.construction(sketch, "Point") == [False, False]
        assert core.construction(sketch, "Segment") == [False]
        count, state = core.toggle_construction(
            sketch, points=[0, 1], segments=[0]
        )
        assert (count, state) == (3, True), (count, state)
        assert core.construction(sketch, "Point") == [True, True]
        assert core.construction(sketch, "Segment") == [True]
    finally:
        App.closeDocument(document.Name)


def test_external_geometry_refuses_solids_and_shells():
    """A whole solid or shell is refused; no silhouette or section is made."""
    import Part

    document = App.newDocument("panel_external_refuse")
    try:
        sketch = core.create(document)
        box = Part.makeBox(10, 10, 10)
        edge = Part.makeLine(App.Vector(0, 0, 0), App.Vector(10, 0, 0))
        refused = [box, box.Shells[0], Part.makeCompound([box])]
        for shape in refused:
            try:
                core.import_external_geometry(sketch, [shape])
            except ValueError as error:
                message = str(error).lower()
                assert "solid" in message or "shell" in message, message
                assert (
                    "silhouette" in message or "intersection" in message
                ), message
            else:
                raise AssertionError("a whole solid or shell was imported")
            assert len(sketch.Points) == 0, len(sketch.Points)
            assert core.segments(sketch) == [], core.segments(sketch)
        # A mixed selection is refused whole, so no partial import is left over.
        try:
            core.import_external_geometry(sketch, [edge, box])
        except ValueError:
            pass
        else:
            raise AssertionError("a mixed selection with a solid was imported")
        assert len(sketch.Points) == 0, len(sketch.Points)
        assert core.segments(sketch) == [], core.segments(sketch)
    finally:
        App.closeDocument(document.Name)


def test_external_geometry_import_reads_selected_edges_faces_and_vertices():
    """The import command reads selected sub-elements and can be toggled."""
    from freecad.Sketch3D import commands

    document = App.newDocument("panel_external_select")
    sketch = core.create(document)
    box = document.addObject("Part::Box", "Box")
    box.Length, box.Width, box.Height = 10, 6, 4
    box.Placement.Base = App.Vector(100, 0, 0)
    document.recompute()
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original_panel = taskpanel._open_panel
    taskpanel._open_panel = panel
    selection = _GUI.Selection
    old_selection_ex = selection.getSelectionEx
    had_clear = hasattr(selection, "clearSelection")
    old_clear = getattr(selection, "clearSelection", None)
    cleared = []
    closed = False
    try:
        selection.clearSelection = lambda: cleared.append(True)
        import_command = _GUI._commands[commands.EXTERNAL_COMMAND]
        assert import_command.IsActive() is True

        def pick(*names):
            shape = box.Shape
            selection.getSelectionEx = lambda: [
                types.SimpleNamespace(
                    Object=box,
                    SubElementNames=list(names),
                    SubObjects=[
                        shape.getElement(name) for name in names
                    ]
                    if names
                    else [],
                )
            ]

        pick("Edge1")
        import_command.Activated()
        assert core.segments(sketch) == [(0, 1)], core.segments(sketch)
        assert len(sketch.Points) == 2, len(sketch.Points)
        points = [tuple(float(c) for c in point) for point in sketch.Points]
        assert all(point[0] >= 100.0 - 1e-6 for point in points), points
        assert core.construction(sketch, "Segment") == [False]
        assert cleared, "the picked external geometry is cleared after import"
        assert "Imported 3 external geometry elements" in panel.status.text(), panel.status.text()

        # A face imports its whole outline: four edges and four shared points.
        pick("Face1")
        import_command.Activated()
        assert len(core.segments(sketch)) == 5, core.segments(sketch)
        assert len(sketch.Points) == 6, len(sketch.Points)
        face_used = sorted(
            index for pair in core.segments(sketch)[1:] for index in pair
        )
        assert face_used == [2, 2, 3, 3, 4, 4, 5, 5], face_used

        # A vertex becomes one imported point.
        pick("Vertex1")
        import_command.Activated()
        assert len(sketch.Points) == 7, len(sketch.Points)
        assert len(core.segments(sketch)) == 5, core.segments(sketch)
        vertex = box.Shape.getElement("Vertex1").Point
        imported_vertex = sketch.Points[6]
        assert all(
            abs(float(imported_vertex[axis]) - float(vertex[axis])) < 1e-7
            for axis in range(3)
        ), (imported_vertex, vertex)

        # Imported geometry selects and toggles between construction and real.
        panel._select(points=[0, 1], segments=[0])
        panel._construction_clicked()
        assert core.construction(sketch, "Point")[:2] == [True, True]
        assert core.construction(sketch, "Segment")[0] is True
        panel._construction_clicked()
        assert core.construction(sketch, "Point")[:2] == [False, False]
        assert core.construction(sketch, "Segment")[0] is False
        panel._select()

        # The sketch itself is never imported as external geometry.
        selection.getSelectionEx = lambda: [
            types.SimpleNamespace(
                Object=sketch, SubElementNames=[], SubObjects=[]
            )
        ]
        before = len(sketch.Points)
        import_command.Activated()
        assert len(sketch.Points) == before
        assert panel.tool is None, panel.tool
        assert "sketch itself" in panel.status.text(), panel.status.text()

        # A whole solid selected as one object is refused with a clear message.
        pick()
        before = len(sketch.Points)
        import_command.Activated()
        assert len(sketch.Points) == before
        assert len(core.segments(sketch)) == 5, core.segments(sketch)
        assert panel.tool is None, panel.tool
        message = panel.status.text().lower()
        assert "solid" in message or "shell" in message, message

        # A refused pick leaves the panel ready for the next valid import.
        pick("Vertex1")
        import_command.Activated()
        assert len(sketch.Points) == before + 1, len(sketch.Points)
        assert "Imported 1 external geometry element" in panel.status.text(), panel.status.text()
        assert "Select it and press Construction to toggle" in panel.status.text(), panel.status.text()
    finally:
        selection.getSelectionEx = old_selection_ex
        if had_clear:
            selection.clearSelection = old_clear
        else:
            delattr(selection, "clearSelection")
        taskpanel._open_panel = original_panel
        if not closed:
            panel.reject()
        App.closeDocument(document.Name)


def test_external_geometry_clicks_are_never_box_selections():
    """Ctrl+click on another 3D object stays with FreeCAD for selection."""
    from freecad.Sketch3D import commands

    document = App.newDocument("panel_external_pick_click")
    sketch = core.create(document)
    box = document.addObject("Part::Box", "Box")
    box.Placement.Base = App.Vector(100, 0, 0)
    document.recompute()
    point = core.add_point(sketch, (80, 80, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original_panel = taskpanel._open_panel
    taskpanel._open_panel = panel
    selection = _GUI.Selection
    old_selection_ex = selection.getSelectionEx
    had_clear = hasattr(selection, "clearSelection")
    old_clear = getattr(selection, "clearSelection", None)
    had_info = hasattr(_VIEW, "getObjectInfo")
    old_info = getattr(_VIEW, "getObjectInfo", None)
    closed = False
    external_screen = screen_of((100, 50, 0))
    axis_screen = screen_of((100, 0, 0))
    empty_screen = screen_of((-40, 40, 0))
    try:
        def near(position, target):
            return (
                abs(position[0] - target[0]) < 1.0
                and abs(position[1] - target[1]) < 1.0
            )

        def object_info(position):
            if near(position, external_screen):
                return {
                    "Object": box.Name,
                    "ParentObject": box,
                    "Document": document.Name,
                    "SubName": "Edge1",
                    "Component": "Edge1",
                }
            if near(position, axis_screen):
                # A string-only Object result resolves to the box; this point
                # lies on the sketch X axis, so Ctrl+click must still favor
                # the external object over the sketch axis hit.
                return {
                    "Object": box.Name,
                    "Document": document.Name,
                    "SubName": "Edge1",
                }
            if near(position, empty_screen):
                # The sketch itself is never an external pick.
                return {
                    "Object": sketch.Name,
                    "ParentObject": sketch,
                    "Document": document.Name,
                }
            return None

        _VIEW.getObjectInfo = object_info
        panel._select(points=[point])

        # Ctrl+click on external geometry is left to FreeCAD.  The panel must
        # not start an additive box or drop the sketch selection.
        info = press(panel, (100, 50, 0), ctrl=True)
        assert info.handled is False, "the panel swallowed Ctrl+click on external geometry"
        assert panel._box_select is None, panel._box_select
        assert panel._selection_box is None, panel._selection_box
        assert panel.selected_points == [point], panel.selected_points
        release(panel, (100, 50, 0))
        assert panel._box_select is None, panel._box_select
        assert panel.selected_points == [point], panel.selected_points

        # Ctrl+click still selects external geometry where it overlaps the
        # sketch X axis; the string-only Object hit resolves to the box.
        info = press(panel, (100, 0, 0), ctrl=True)
        assert info.handled is False, "sketch axis hit swallowed Ctrl+click on external geometry"
        assert panel._box_select is None, panel._box_select
        assert panel.selected_points == [point], panel.selected_points
        release(panel, (100, 0, 0))

        # A plain click on external geometry clears the sketch selection, as
        # an empty click does, and belongs to FreeCAD.
        info = press(panel, (100, 50, 0))
        assert info.handled is False, "the panel swallowed external geometry click"
        assert panel._box_select is None, panel._box_select
        assert panel.selected_points == [], panel.selected_points
        release(panel, (100, 50, 0))

        # Empty space still starts the sketch's additive box on Ctrl+drag, and
        # a sketch hit reported by the view is not mistaken for external.
        info = press(panel, (-40, 40, 0), ctrl=True)
        assert info.handled is True
        assert panel._box_select is not None, panel._box_select
        move_to(panel, (-40, 40, 0))
        move_to(panel, (40, -40, 0))
        assert panel._selection_box is not None, panel._selection_box
        release(panel, (40, -40, 0))
        assert panel._box_select is None, panel._box_select

        # A selection-first external pick still imports with the command.
        selection.getSelectionEx = lambda: [
            types.SimpleNamespace(
                Object=box,
                SubElementNames=["Edge1"],
                SubObjects=[box.Shape.getElement("Edge1")],
            )
        ]
        selection.clearSelection = lambda: None
        import_command = _GUI._commands[commands.EXTERNAL_COMMAND]
        import_command.Activated()
        assert panel.tool is None, panel.tool
        assert len(core.segments(sketch)) == 1, core.segments(sketch)
        assert len(sketch.Points) == 3, len(sketch.Points)
    finally:
        if had_info:
            _VIEW.getObjectInfo = old_info
        else:
            try:
                delattr(_VIEW, "getObjectInfo")
            except AttributeError:
                pass
        selection.getSelectionEx = old_selection_ex
        if had_clear:
            selection.clearSelection = old_clear
        else:
            try:
                delattr(selection, "clearSelection")
            except AttributeError:
                pass
        taskpanel._open_panel = original_panel
        if not closed:
            panel.reject()
        App.closeDocument(document.Name)


def test_external_geometry_tool_takes_view_picks_and_can_cancel():
    """The waiting tool lets FreeCAD pick and imports through its observer."""
    from freecad.Sketch3D import commands

    document = App.newDocument("panel_external_tool")
    sketch = core.create(document)
    box = document.addObject("Part::Box", "Box")
    box.Length, box.Width, box.Height = 10, 6, 4
    document.recompute()
    selection = _GUI.Selection
    old_selection_ex = selection.getSelectionEx
    had_add = hasattr(selection, "addObserver")
    old_add = getattr(selection, "addObserver", None)
    had_remove = hasattr(selection, "removeObserver")
    old_remove = getattr(selection, "removeObserver", None)
    had_clear = hasattr(selection, "clearSelection")
    old_clear = getattr(selection, "clearSelection", None)
    added, removed, cleared = [], [], []
    selection.addObserver = lambda observer: added.append(observer)
    selection.removeObserver = lambda observer: removed.append(observer)
    selection.clearSelection = lambda: cleared.append(True)
    selection.getSelectionEx = lambda: []
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original_panel = taskpanel._open_panel
    taskpanel._open_panel = panel
    closed = False
    try:
        assert panel._selection_watcher is not None
        assert added == [panel._selection_watcher], added
        watcher = panel._selection_watcher
        import_command = _GUI._commands[commands.EXTERNAL_COMMAND]
        import_command.Activated(True)
        assert panel.tool == "external", panel.tool
        assert panel.instructions.text() == taskpanel._INSTRUCTIONS["external"]

        # A view click belongs to FreeCAD while the import tool waits.
        info = press(panel, (5, 5, 0))
        assert info.handled is False, "the panel took the external pick click"
        release(panel, (5, 5, 0))
        info = press(panel, (5, 5, 0), ctrl=True)
        assert info.handled is False, "the panel took the Ctrl+click for the external pick"
        release(panel, (5, 5, 0))

        # FreeCAD selects an external edge; the selection observer imports it.
        selection.getSelectionEx = lambda: [
            types.SimpleNamespace(
                Object=box,
                SubElementNames=["Edge1"],
                SubObjects=[box.Shape.getElement("Edge1")],
            )
        ]
        watcher.addSelection(document.Name, box, "Edge1")
        for _attempt in range(200):
            _app.processEvents()
            if len(core.segments(sketch)) == 1:
                break
            time.sleep(0.001)
        assert core.segments(sketch) == [(0, 1)], core.segments(sketch)
        assert len(sketch.Points) == 2, len(sketch.Points)
        assert panel.tool == "external", "the tool keeps waiting for more picks"
        assert cleared, "the external pick is cleared for the next one"

        # Escape ends the tool; closing the panel unregisters the observer.
        panel._on_key({"Key": "ESCAPE", "State": "DOWN"})
        assert panel.tool is None, panel.tool
        panel.reject()
        closed = True
        assert watcher in removed, removed
    finally:
        selection.getSelectionEx = old_selection_ex
        if had_add:
            selection.addObserver = old_add
        else:
            delattr(selection, "addObserver")
        if had_remove:
            selection.removeObserver = old_remove
        else:
            delattr(selection, "removeObserver")
        if had_clear:
            selection.clearSelection = old_clear
        else:
            delattr(selection, "clearSelection")
        taskpanel._open_panel = original_panel
        if not closed:
            panel.reject()
        App.closeDocument(document.Name)
    assert _GUI._commands[commands.EXTERNAL_COMMAND].IsActive() is False


def test_external_geometry_import_is_locked_with_unlockable_lock_constraints():
    """Imported geometry starts with visible Lock rows that can be removed."""
    import Part

    document = App.newDocument("panel_external_lock")
    try:
        sketch = core.create(document)
        line = Part.makeLine(App.Vector(0, 0, 0), App.Vector(10, 0, 0))
        core.import_external_geometry(sketch, [line])
        core.solve(sketch, recompute=True)
        original = [tuple(point) for point in sketch.Points]
        constraints = core.constraints_of(sketch)
        assert len(constraints) == 1, constraints
        lock = constraints[0]
        assert lock["type"] == "Lock", lock
        assert lock["refs"] == [0, 1], lock
        assert lock["value"] == [0.0, 0.0, 0.0, 10.0, 0.0, 0.0], lock
        assert core.locked_points(sketch) == {0, 1}
        assert core.fixed_points(sketch) == {0, 1}
        (
            fixed_points,
            fixed_segments,
            _fixed_arcs,
            _fixed_circles,
            _fixed_bsplines,
            _fixed_ellipses,
        ) = core.fixed_elements(sketch)
        assert fixed_points == {0, 1}, fixed_points
        assert fixed_segments == {0}, fixed_segments
        assert "All 1 constraint(s) satisfied" in sketch.SolverMessage, sketch.SolverMessage

        # Direct point edits cannot move the locked geometry.
        core.set_point(sketch, 0, (99, 99, 99))
        core.set_points(sketch, {0: (50, 0, 0), 1: (60, 0, 0)})
        assert [tuple(point) for point in sketch.Points] == original

        # A constraint pulls a free point while the locked point stays put.
        free = core.add_point(sketch, (20, 10, 0))
        core.add_constraint(
            sketch, {"type": "Distance", "refs": [0, free], "value": 5.0}
        )
        report = core.solve(sketch, recompute=True)
        assert report["ok"] is True, report
        assert [tuple(point) for point in sketch.Points[:2]] == original
        assert "All 2 constraint(s)" in sketch.SolverMessage, sketch.SolverMessage
        moved = tuple(sketch.Points[free])
        distance = sum(component * component for component in moved) ** 0.5
        assert abs(distance - 5.0) < 1e-6, (moved, distance)

        # A constraint that fights the lock fails and still moves nothing.
        constraints = core.constraints_of(sketch)
        distance_row = next(
            index
            for index, row in enumerate(constraints)
            if row["type"] == "Distance"
        )
        core.remove_constraint(sketch, distance_row)
        core.set_auto_remove_redundants(sketch, False)
        core.add_constraint(
            sketch, {"type": "Distance", "refs": [0, 1], "value": 99.0}
        )
        report = core.solve(sketch, recompute=False)
        assert report["ok"] is False, report
        assert [tuple(point) for point in sketch.Points[:2]] == original
        assert "?" not in sketch.SolverMessage, sketch.SolverMessage
        core.set_auto_remove_redundants(sketch, True)

        # Remove the fighting row and unlock the Lock row with the Lock tool.
        # The geometry keeps its position and can be edited afterwards.
        constraints = core.constraints_of(sketch)
        distance_row = next(
            index
            for index, row in enumerate(constraints)
            if row["type"] == "Distance"
        )
        core.remove_constraint(sketch, distance_row)
        report = core.solve(sketch, recompute=True)
        assert report["ok"] is True, report
        assert [tuple(point) for point in sketch.Points[:2]] == original
        assert core.locked_points(sketch) == {0, 1}
        count, locked = core.toggle_lock(sketch, segment_indices=[0])
        assert (count, locked) == (2, False), (count, locked)
        assert core.constraints_of(sketch) == [], core.constraints_of(sketch)
        assert core.locked_points(sketch) == set()
        core.set_point(sketch, 0, (50, 5, 0))
        assert tuple(sketch.Points[0])[:2] == (50.0, 5.0), tuple(sketch.Points[0])
    finally:
        App.closeDocument(document.Name)


def test_copy_paste_duplicates_arcs_circles_and_keeps_construction_flags():
    """Pasted geometry is free and carries no copied constraints."""
    document = App.newDocument("panel_copy_paste_types")
    try:
        sketch = core.create(document)
        first = core.add_point(sketch, (0, 0, 0))
        middle = core.add_point(sketch, (5, 5, 0))
        last = core.add_point(sketch, (10, 0, 0))
        arc = core.add_arc(sketch, first, middle, last)
        centre = core.add_point(sketch, (20, 0, 0))
        rim = core.add_point(sketch, (23, 0, 0))
        circle = core.add_circle(sketch, centre, rim, (0, 0, 1))
        core.set_construction(sketch, "Arc", arc, True)
        core.add_constraint(
            sketch, {"type": "Distance", "refs": [first, last], "value": 10.0}
        )
        constraints_before = core.constraints_of(sketch)
        snapshot = core.copy_elements(sketch, arcs=[arc], circles=[circle])
        assert snapshot is not None
        assert len(snapshot["points"]) == 5, snapshot
        assert snapshot["arcs"] == [(0, 1, 2)], snapshot
        assert snapshot["circles"] == [(3, 4)], snapshot
        assert snapshot["arc_construction"] == [True], snapshot
        assert snapshot["circle_construction"] == [False], snapshot
        pasted = core.paste_elements(sketch, snapshot)
        assert pasted == {
            "points": [5, 6, 7, 8, 9],
            "segments": [],
            "arcs": [1],
            "circles": [1],
            "ellipses": [],
            "bsplines": [],
        }, pasted
        assert core.constraints_of(sketch) == constraints_before
        assert core.locked_points(sketch) == set()
        assert core.construction(sketch, "Arc") == [True, True]
        assert core.construction(sketch, "Circle") == [False, False]
        core.set_point(sketch, 5, (99, 0, 0))
        assert abs(tuple(sketch.Points[5])[0] - 99.0) < 1e-9
    finally:
        App.closeDocument(document.Name)


def test_imported_circle_normal_stays_locked_until_unlocked():
    """A locked imported circle keeps its normal; unlocking lets it turn."""
    import Part

    document = App.newDocument("panel_external_lock_circle")
    try:
        sketch = core.create(document)
        circle = Part.makeCircle(5.0, App.Vector(0, 0, 0), App.Vector(0, 0, 1))
        core.import_external_geometry(sketch, [circle])
        core.solve(sketch, recompute=True)
        assert len(core.circles(sketch)) == 1, core.circles(sketch)
        assert core.locked_points(sketch), core.constraints_of(sketch)
        assert all(
            row["type"] == "Lock" for row in core.constraints_of(sketch)
        ), core.constraints_of(sketch)
        original_points = [tuple(point) for point in sketch.Points]
        original_normal = tuple(float(c) for c in core.circle_normals(sketch)[0])
        core.align_curves_for_plane(sketch, "PlaneDistanceYZ", circle_indices=[0])
        assert tuple(float(c) for c in core.circle_normals(sketch)[0]) == original_normal
        assert [tuple(point) for point in sketch.Points] == original_points
        core.set_circle_normals(sketch, [(1.0, 0.0, 0.0)])
        assert tuple(float(c) for c in core.circle_normals(sketch)[0]) == original_normal
        assert [tuple(point) for point in sketch.Points] == original_points

        # Removing the Lock row through the Lock tool frees the normal.
        count, locked = core.toggle_lock(sketch, circle_indices=[0])
        assert (count, locked) == (2, False), (count, locked)
        assert core.locked_points(sketch) == set()
        turned = core.align_curves_for_plane(
            sketch, "PlaneDistanceYZ", circle_indices=[0]
        )
        assert turned == 1, turned
        assert tuple(float(c) for c in core.circle_normals(sketch)[0]) != original_normal
    finally:
        App.closeDocument(document.Name)


def test_panel_locks_imported_geometry_and_pastes_an_unconstrained_copy():
    """Imported geometry cannot move; copy and paste makes a free copy."""
    import Part

    document = App.newDocument("panel_external_lock_copy")
    sketch = core.create(document)
    line = Part.makeLine(App.Vector(-20, 0, 0), App.Vector(20, 0, 0))
    core.import_external_geometry(sketch, [line])
    core.solve(sketch, recompute=True)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original_panel = taskpanel._open_panel
    taskpanel._open_panel = panel
    try:
        original = [tuple(point) for point in sketch.Points]

        # The coordinate boxes are off for an imported locked point.
        panel._select(points=[0])
        assert panel.coordinate_group.isEnabled() is False
        for field, value in zip(panel.coordinate_fields, (50.0, 10.0, 0.0)):
            field.setValue(value)
        panel._on_coordinates_edited()
        assert tuple(sketch.Points[0]) == original[0]
        assert "locked" in panel.status.text().lower(), panel.status.text()
        assert "lock constraint" in panel.status.text().lower(), panel.status.text()

        # Dragging a fully locked imported point or segment does not move it.
        panel._select(points=[0])
        drag(panel, (-20, 0, 0), (10, 20, 0))
        assert [tuple(point) for point in sketch.Points] == original
        assert panel._drag is None
        assert "fully constrained" in panel.status.text().lower(), panel.status.text()
        panel._select(segments=[0])
        drag(panel, (10, 0, 0), (30, 10, 0))
        assert [tuple(point) for point in sketch.Points] == original
        assert "fully constrained" in panel.status.text().lower(), panel.status.text()

        # A fillet still needs two different segments.
        corner_ok, corner_message = core.fillet_corner(sketch, 0, 0, 1.0)
        assert corner_ok is False
        assert "different segments" in corner_message.lower(), corner_message

        # Ctrl+C then Ctrl+V copies the segment in place and selects the copy.
        panel._select(segments=[0])
        assert copy_key(panel) is True
        assert panel._clipboard is not None
        assert paste_key(panel) is True
        assert len(core.segments(sketch)) == 2, core.segments(sketch)
        assert len(sketch.Points) == 4, len(sketch.Points)
        assert panel.selected_segments == [1], panel.selected_segments
        assert sorted(panel.selected_points) == [2, 3], panel.selected_points
        rows = core.constraints_of(sketch)
        assert len(rows) == 1 and rows[0]["type"] == "Lock", rows
        assert rows[0]["refs"] == [0, 1], rows
        assert core.locked_points(sketch) == {0, 1}
        assert core.fixed_points(sketch) == {0, 1}
        assert tuple(sketch.Points[2]) == original[0]
        assert tuple(sketch.Points[3]) == original[1]
        assert "unconstrained" in panel.status.text().lower(), panel.status.text()

        # The pasted copy drags freely; the imported original stays locked.
        drag(panel, (10, 0, 0), (30, 10, 0))
        moved = [tuple(point) for point in sketch.Points]
        assert moved[:2] == original, moved
        assert moved[2] != original[0] or moved[3] != original[1], moved
        assert abs((moved[3][0] - moved[2][0]) - 40.0) < 0.5, moved
        assert core.locked_points(sketch) == {0, 1}

        # A mixed selection drags its free point and leaves the locked one.
        locked_position = moved[0]
        free_before = moved[2]
        panel._select(points=[0, 2])
        drag(
            panel,
            free_before,
            (free_before[0] + 15.0, free_before[1] + 5.0, free_before[2]),
        )
        after_mixed = [tuple(point) for point in sketch.Points]
        assert after_mixed[0] == locked_position, after_mixed
        assert after_mixed[2] != free_before, after_mixed

        # Pasting while a drawing tool is active drops its stale drawing state.
        panel._select(segments=[1])
        assert copy_key(panel) is True
        panel._set_tool("line")
        panel.chain_last = 3
        assert paste_key(panel) is True
        assert panel.chain_last is None
        assert "unconstrained" in panel.status.text().lower(), panel.status.text()

        # A text field keeps its own Ctrl+C and Ctrl+V.
        assert copy_key(panel, watched=QtWidgets.QLineEdit()) is False
        assert paste_key(panel, watched=QtWidgets.QLineEdit()) is False
        # Without Ctrl, C and V are left to FreeCAD.
        assert copy_key(panel, modifiers=taskpanel._SHIFT_MODIFIER) is False
        assert paste_key(panel, modifiers=taskpanel._SHIFT_MODIFIER) is False
    finally:
        taskpanel._open_panel = original_panel
        panel.reject()
        App.closeDocument(document.Name)


def test_rigid_group_keeps_shape_mobile_in_3d_and_constrains_collectively():
    """A group stays rigid, moves in 3D, constrains as a body and pastes free."""
    document = App.newDocument("panel_group_core")
    try:
        sketch = core.create(document)
        first = core.add_point(sketch, (0, 0, 0))
        second = core.add_point(sketch, (10, 0, 0))
        third = core.add_point(sketch, (0, 6, 0))
        centre = core.add_point(sketch, (2, 2, 0))
        rim = core.add_point(sketch, (4, 2, 0))
        core.add_segment(sketch, first, second)
        core.add_segment(sketch, second, third)
        circle = core.add_circle(sketch, centre, rim, (0, 0, 1))
        core.solve(sketch, recompute=True)
        group_id = core.group_elements(sketch, segments=[0, 1], circles=[circle])
        assert group_id == 1
        assert sketch.DoF == 6, (sketch.DoF, sketch.SolverMessage)
        entry = core.group_members(sketch, 1)
        assert set(entry["points"][:5]) == {0, 1, 2, 3, 4}, entry
        assert len(entry["points"]) >= 5, entry
        assert entry["segments"] == [0, 1] and entry["circles"] == [0], entry
        assert entry["arcs"] == [] and entry["helices"] == [], entry
        assert core.point_group(sketch, first) == 1
        assert core.is_grouped(sketch, "Circle", 0) is True

        def points():
            return [tuple(float(c) for c in point) for point in sketch.Points]

        def distance(a, b):
            return math.dist(a, b)

        def pair_distances(positions):
            return [
                distance(positions[i], positions[j])
                for i in range(len(positions))
                for j in range(i + 1, len(positions))
            ]

        original = points()
        original_distances = pair_distances(original)
        normal_before = tuple(float(c) for c in core.circle_normals(sketch)[0])
        core.set_point(sketch, first, (100, 200, 300))
        translated = points()
        shift = tuple(
            translated[first][axis] - original[first][axis] for axis in range(3)
        )
        assert all(abs(shift[axis] - (100, 200, 300)[axis]) < 1e-9 for axis in range(3))
        for before, after in zip(original, translated):
            assert all(
                abs(after[axis] - before[axis] - shift[axis]) < 1e-6
                for axis in range(3)
            ), (before, after)
        assert all(
            abs(after - before) < 1e-5
            for before, after in zip(
                original_distances, pair_distances(translated)
            )
        )
        assert tuple(float(c) for c in core.circle_normals(sketch)[0]) == normal_before

        # A locked member stays fixed while a normal-angle row turns the rest
        # of the rigid group into 3D, leaving two degrees of freedom.
        core.add_constraint(
            sketch,
            {"type": "Lock", "refs": [first], "value": list(translated[first])},
        )
        core.solve(sketch, recompute=False)
        assert sketch.SolvedOK, sketch.SolverMessage
        assert sketch.DoF == 3, (sketch.DoF, sketch.SolverMessage)
        core.add_constraint(
            sketch,
            {
                "type": "NormalAngleAxis",
                "refs": [circle],
                "kinds": ["Circle"],
                "axis": 2,
                "value": 90.0,
            },
        )
        core.solve(sketch, recompute=False)
        assert sketch.SolvedOK, sketch.SolverMessage
        assert sketch.DoF == 2, (sketch.DoF, sketch.SolverMessage)
        tilting = points()
        assert math.dist(tilting[first], translated[first]) < 1e-6, tilting[first]
        normal = tuple(float(c) for c in core.circle_normals(sketch)[0])
        assert abs(normal[2]) < 1e-4, normal
        arm_one = tuple(tilting[second][i] - tilting[first][i] for i in range(3))
        arm_two = tuple(tilting[third][i] - tilting[first][i] for i in range(3))
        plane_normal = (
            arm_one[1] * arm_two[2] - arm_one[2] * arm_two[1],
            arm_one[2] * arm_two[0] - arm_one[0] * arm_two[2],
            arm_one[0] * arm_two[1] - arm_one[1] * arm_two[0],
        )
        assert abs(plane_normal[2]) < 1e-4 * math.sqrt(
            sum(component * component for component in plane_normal)
        ), plane_normal
        tilted = points()
        assert all(
            abs(after - before) < 1e-4
            for before, after in zip(original_distances, pair_distances(tilted))
        )
        assert len(core.constraints_of(sketch)) == 2
        assert "degree(s) of freedom" in sketch.SolverMessage, sketch.SolverMessage

        # Copy and paste keeps a whole group as a new free group; the original
        # stays grouped and the copy is free of its user constraints.
        snapshot = core.copy_elements(
            sketch,
            points=entry["points"],
            segments=entry["segments"],
            circles=entry["circles"],
        )
        assert core.snapshot_group_ids(snapshot) == [1]
        pasted = core.paste_elements(sketch, snapshot)
        assert len(pasted["groups"]) == 1, pasted
        pasted_group = pasted["groups"][0]
        assert pasted_group != 1
        for index in pasted["points"]:
            assert core.point_group(sketch, index) == pasted_group
        for kind, key in (("Segment", "segments"), ("Circle", "circles")):
            for index in pasted[key]:
                assert core.group_of_element(sketch, kind, index) == pasted_group
        assert core.point_group(sketch, first) == 1

        # The pasted group moves alone; the original group keeps its place.
        before_paste_move = points()
        copy_point = pasted["points"][0]
        copy_target = sketch.Points[copy_point]
        shift = (5.0, 2.0, -1.0)
        core.set_point(
            sketch,
            copy_point,
            (
                float(copy_target[0]) + shift[0],
                float(copy_target[1]) + shift[1],
                float(copy_target[2]) + shift[2],
            ),
        )
        after_paste_move = points()
        for index in entry["points"]:
            assert math.dist(after_paste_move[index], before_paste_move[index]) < 1e-6
        for index in pasted["points"]:
            for axis in range(3):
                assert abs(
                    after_paste_move[index][axis]
                    - before_paste_move[index][axis]
                    - shift[axis]
                ) < 1e-6, (index, after_paste_move[index], before_paste_move[index])
        assert core.ungroup_group(sketch, pasted_group) == 1

        # Ungrouping one member dissolves the whole boundary and leaves the
        # user's constraints in place; the freed point moves on its own.
        assert core.ungroup_elements(sketch, points=[third]) == 1
        assert core.groups(sketch) == []
        assert len(core.constraints_of(sketch)) == 2
        held = points()[first]
        neighbour = points()[second]
        core.set_point(sketch, third, (tilted[third][0] + 5.0, tilted[third][1], tilted[third][2]))
        freed = points()
        assert math.dist(freed[first], held) < 1e-6
        assert math.dist(freed[second], neighbour) < 1e-5
        assert math.dist(freed[third], tilted[third]) > 1.0
    finally:
        App.closeDocument(document.Name)


def test_copy_paste_preserves_whole_groups_and_keeps_partial_groups_free():
    """Whole copied groups paste as fresh groups; partial copies stay free."""
    document = App.newDocument("panel_copy_paste_groups")
    try:
        sketch = core.create(document)
        for point in ((0, 0, 0), (10, 0, 0), (10, 10, 0)):
            core.add_point(sketch, point)
        core.add_segment(sketch, 0, 1)
        core.add_segment(sketch, 1, 2)
        group_a = core.group_elements(sketch, segments=[0, 1])
        centre = core.add_point(sketch, (30, 0, 0))
        rim = core.add_point(sketch, (33, 0, 0))
        core.add_circle(sketch, centre, rim, (0, 0, 1))
        group_b = core.group_elements(sketch, circles=[0])
        free_start = core.add_point(sketch, (50, 0, 0))
        free_end = core.add_point(sketch, (60, 0, 0))
        core.add_segment(sketch, free_start, free_end)
        core.solve(sketch, recompute=True)

        members_a = core.group_members(sketch, group_a)
        members_b = core.group_members(sketch, group_b)
        assert core.point_group(sketch, free_start) == 0

        # A whole group plus ungrouped geometry: only the group is kept, and
        # its copied centre point is reused instead of adding a second centre.
        snapshot = core.copy_elements(
            sketch,
            points=members_a["points"],
            segments=members_a["segments"] + [2],
            circles=members_a["circles"],
        )
        assert core.snapshot_group_ids(snapshot) == [group_a]
        before_points = len(sketch.Points)
        pasted = core.paste_elements(sketch, snapshot)
        assert len(pasted["groups"]) == 1, pasted
        new_a = pasted["groups"][0]
        assert new_a not in (group_a, group_b)
        assert len(sketch.Points) == before_points + len(snapshot["points"])
        for offset, index in enumerate(pasted["points"]):
            expected = new_a if snapshot["point_groups"][offset] else 0
            assert core.point_group(sketch, index) == expected, (offset, index)
        for offset, index in enumerate(pasted["segments"]):
            expected = new_a if snapshot["segment_groups"][offset] else 0
            assert core.group_of_element(sketch, "Segment", index) == expected
        new_members = core.group_members(sketch, new_a)
        assert new_members["segments"] == pasted["segments"][:2], new_members
        assert len(new_members["points"]) == len(members_a["points"])
        assert new_members["circles"] == []
        assert all(
            core.point_group(sketch, index) == group_a
            for index in members_a["points"]
        )
        assert all(
            core.group_of_element(sketch, "Segment", index) == group_a
            for index in members_a["segments"]
        )

        # The new group moves as one without disturbing the original group.
        before_move = [tuple(float(c) for c in p) for p in sketch.Points]
        target = sketch.Points[new_members["points"][0]]
        shift = (4.0, -3.0, 2.0)
        core.set_point(
            sketch,
            new_members["points"][0],
            (
                float(target[0]) + shift[0],
                float(target[1]) + shift[1],
                float(target[2]) + shift[2],
            ),
        )
        after_move = [tuple(float(c) for c in p) for p in sketch.Points]
        for index in new_members["points"]:
            for axis in range(3):
                assert abs(
                    after_move[index][axis] - before_move[index][axis] - shift[axis]
                ) < 1e-6, (index, after_move[index], before_move[index])
        for index in members_a["points"]:
            assert math.dist(after_move[index], before_move[index]) < 1e-6

        # Leaving the centre point out of a whole group copy still preserves
        # the group; paste adds a new construction centre and selects it.
        visible_a = [
            index
            for index in members_a["points"]
            if not core.is_construction(sketch, "Point", index)
        ]
        centre_snapshot = core.copy_elements(
            sketch,
            points=visible_a,
            segments=members_a["segments"],
            circles=members_a["circles"],
        )
        assert core.snapshot_group_ids(centre_snapshot) == [group_a]
        before_points = len(sketch.Points)
        centred = core.paste_elements(sketch, centre_snapshot)
        assert len(centred["groups"]) == 1, centred
        new_centre_group = centred["groups"][0]
        assert len(sketch.Points) == before_points + len(centre_snapshot["points"]) + 1
        assert len(centred["points"]) == len(centre_snapshot["points"]) + 1
        added_centre = centred["points"][-1]
        assert core.is_construction(sketch, "Point", added_centre)
        assert core.point_group(sketch, added_centre) == new_centre_group

        # Two whole groups in one copy make two separate new groups.
        combined = core.copy_elements(
            sketch,
            points=members_a["points"] + members_b["points"],
            segments=members_a["segments"],
            circles=members_b["circles"],
        )
        assert core.snapshot_group_ids(combined) == [group_a, group_b]
        both = core.paste_elements(sketch, combined)
        assert len(both["groups"]) == 2, both
        copied_a, copied_b = both["groups"]
        assert copied_a != copied_b
        assert copied_a not in (group_a, group_b)
        assert copied_b not in (group_a, group_b)
        assert core.group_members(sketch, copied_a)["segments"] == both["segments"]
        assert core.group_members(sketch, copied_b)["circles"] == both["circles"]

        # A group with mixed geometry (segment and circle) copies whole too.
        mix_centre = core.add_point(sketch, (70, 0, 0))
        mix_rim = core.add_point(sketch, (73, 0, 0))
        mix_circle = core.add_circle(sketch, mix_centre, mix_rim, (0, 0, 1))
        mix_start = core.add_point(sketch, (80, 0, 0))
        mix_end = core.add_point(sketch, (86, 0, 0))
        mix_segment = core.add_segment(sketch, mix_start, mix_end)
        group_mix = core.group_elements(
            sketch, segments=[mix_segment], circles=[mix_circle]
        )
        core.solve(sketch, recompute=True)
        members_mix = core.group_members(sketch, group_mix)
        mixed_snapshot = core.copy_elements(
            sketch,
            points=members_mix["points"],
            segments=members_mix["segments"],
            circles=members_mix["circles"],
        )
        assert core.snapshot_group_ids(mixed_snapshot) == [group_mix]
        mixed_copy = core.paste_elements(sketch, mixed_snapshot)
        assert len(mixed_copy["groups"]) == 1, mixed_copy
        mixed_new = mixed_copy["groups"][0]
        mixed_members = core.group_members(sketch, mixed_new)
        assert mixed_members["segments"] == mixed_copy["segments"]
        assert mixed_members["circles"] == mixed_copy["circles"]

        # A partial group selection keeps the old free-copy behavior.
        partial = core.copy_elements(sketch, segments=[members_a["segments"][0]])
        assert core.snapshot_group_ids(partial) == []
        assert partial["segment_groups"] == [0]
        free_copy = core.paste_elements(sketch, partial)
        assert "groups" not in free_copy, free_copy
        for index in free_copy["points"]:
            assert core.point_group(sketch, index) == 0
        for index in free_copy["segments"]:
            assert core.is_grouped(sketch, "Segment", index) is False
    finally:
        App.closeDocument(document.Name)


def test_copy_paste_group_centre_edge_cases():
    """Paste does not steal a free centre point and handles a stale centre."""
    document = App.newDocument("panel_copy_paste_centre_edges")
    try:
        sketch = core.create(document)
        for point in ((0, 0, 0), (10, 0, 0), (10, 10, 0)):
            core.add_point(sketch, point)
        core.add_segment(sketch, 0, 1)
        core.add_segment(sketch, 1, 2)
        group_id = core.group_elements(sketch, segments=[0, 1])
        core.solve(sketch, recompute=True)
        members = core.group_members(sketch, group_id)

        # An unrelated free construction point at the centre must stay free
        # when a group copy without its centre gets a fresh centre on paste.
        free_centre = core.add_point(sketch, (5, 5, 0))
        core.set_construction(sketch, "Point", free_centre, True)
        snapshot = core.copy_elements(sketch, segments=[0, 1])
        assert core.snapshot_group_ids(snapshot) == [group_id]
        before_points = len(sketch.Points)
        pasted = core.paste_elements(sketch, snapshot)
        assert len(pasted["groups"]) == 1, pasted
        new_group = pasted["groups"][0]
        assert len(sketch.Points) == before_points + len(snapshot["points"]) + 1
        assert core.point_group(sketch, free_centre) == 0
        assert free_centre not in pasted["points"]
        new_centre = pasted["points"][-1]
        assert new_centre != free_centre
        assert core.is_construction(sketch, "Point", new_centre)
        assert core.point_group(sketch, new_centre) == new_group
        centre_target = sketch.Points[new_centre]
        core.set_point(
            sketch,
            new_centre,
            (
                float(centre_target[0]) + 3.0,
                float(centre_target[1]) - 2.0,
                float(centre_target[2]),
            ),
        )
        assert math.dist(tuple(sketch.Points[free_centre]), (5, 5, 0)) < 1e-6

        # Delete one segment so the original group's old centre at (5, 5) is
        # stale; the remaining geometry has its bounding-box centre at (5, 0).
        assert core.delete_elements(sketch, segment_indices=[1]) >= 1
        members_after = core.group_members(sketch, group_id)
        assert members_after is not None
        assert len(members_after["segments"]) == 1
        stale_candidates = [
            index
            for index in members_after["points"]
            if core.is_construction(sketch, "Point", index)
            and not core._element_uses_point(sketch, index)
        ]
        assert len(stale_candidates) == 1
        stale_centre = stale_candidates[0]
        assert math.dist(tuple(sketch.Points[stale_centre]), (5, 5, 0)) < 1e-6

        # Copying the remaining visible geometry without the stale centre keeps
        # the group and adds a fresh centre at the real bounding-box centre.
        omitted = core.copy_elements(sketch, segments=members_after["segments"])
        assert core.snapshot_group_ids(omitted) == [group_id]
        before_points = len(sketch.Points)
        pasted_omitted = core.paste_elements(sketch, omitted)
        assert len(pasted_omitted["groups"]) == 1, pasted_omitted
        omitted_group = pasted_omitted["groups"][0]
        assert len(sketch.Points) == before_points + len(omitted["points"]) + 1
        added_centre = pasted_omitted["points"][-1]
        assert math.dist(tuple(sketch.Points[added_centre]), (5, 0, 0)) < 1e-6
        assert core.is_construction(sketch, "Point", added_centre)
        assert core.point_group(sketch, added_centre) == omitted_group

        # Copying the whole group includes its stale centre; paste reuses that
        # one centre point instead of adding a second centre at (5, 0).
        whole = core.copy_elements(
            sketch,
            points=members_after["points"],
            segments=members_after["segments"],
            circles=members_after["circles"],
        )
        assert core.snapshot_group_ids(whole) == [group_id]
        before_points = len(sketch.Points)
        pasted_stale = core.paste_elements(sketch, whole)
        assert len(pasted_stale["groups"]) == 1, pasted_stale
        stale_group = pasted_stale["groups"][0]
        assert len(sketch.Points) == before_points + len(whole["points"])
        paste_members = core.group_members(sketch, stale_group)
        paste_unused = [
            index
            for index in paste_members["points"]
            if core.is_construction(sketch, "Point", index)
            and not core._element_uses_point(sketch, index)
        ]
        assert len(paste_unused) == 1
        assert math.dist(tuple(sketch.Points[paste_unused[0]]), (5, 5, 0)) < 1e-6
    finally:
        App.closeDocument(document.Name)


def test_panel_copy_paste_of_whole_group_selects_new_group():
    """Ctrl+C and Ctrl+V on a selected group keep the copy as a new group."""
    document = App.newDocument("panel_group_copy_paste")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (0, 6, 0))
    core.add_segment(sketch, 0, 1)
    core.add_segment(sketch, 1, 2)
    core.solve(sketch, recompute=True)
    group_id = core.group_elements(sketch, segments=[0, 1])
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original_panel = taskpanel._open_panel
    taskpanel._open_panel = panel
    try:
        panel._select_whole_group(group_id)
        assert panel._copy_selection() is True
        assert "whole group" in panel.status.text().lower(), panel.status.text()
        assert core.snapshot_group_ids(panel._clipboard) == [group_id]
        assert panel._paste_selection() is True
        groups = [entry["id"] for entry in core.groups(sketch)]
        assert len(groups) == 2, groups
        new_group = next(gid for gid in groups if gid != group_id)
        assert "new group" in panel.status.text().lower(), panel.status.text()
        assert "unconstrained" in panel.status.text().lower(), panel.status.text()
        selected = (
            list(panel.selected_points)
            + list(panel.selected_segments)
            + list(panel.selected_arcs)
            + list(panel.selected_circles)
            + list(panel.selected_ellipses)
            + list(panel.selected_bsplines)
        )
        assert selected, panel.selected_points
        selected_group = {
            core.group_of_element(sketch, kind, index)
            for kind, indices in (
                ("Point", panel.selected_points),
                ("Segment", panel.selected_segments),
                ("Circle", panel.selected_circles),
            )
            for index in indices
        }
        assert selected_group == {new_group}, (selected_group, panel.selected_points)
        assert core.group_of_element(sketch, "Segment", 0) == group_id
        assert core.group_of_element(sketch, "Segment", 1) == group_id
    finally:
        taskpanel._open_panel = original_panel
        panel.reject()
        App.closeDocument(document.Name)


def test_copy_paste_copies_a_path_helix_with_its_source_geometry():
    """A copied path helix is free, in place and refers to its copied source."""
    document = App.newDocument("panel_copy_paste_path_helix")
    try:
        sketch = core.create(document)
        first = core.add_point(sketch, (0, 0, 0))
        second = core.add_point(sketch, (60, 0, 0))
        line = core.add_segment(sketch, first, second)
        middle = core.add_point(sketch, (70, 10, 0))
        last = core.add_point(sketch, (80, 0, 0))
        arc = core.add_arc(sketch, second, middle, last)
        index, message = core.add_helix(
            sketch,
            {
                "kind": "path",
                "path": [["Segment", line, False], ["Arc", arc, False]],
                "hand": "Right",
                "pitch": 20.0,
                "start_radius": 8.0,
                "end_radius": 8.0,
            },
        )
        assert index == 0 and message == "", (index, message)
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage

        before_points = len(sketch.Points)
        constraints_before = core.constraints_of(sketch)
        curve_before = [
            tuple(float(c) for c in point)
            for point in core.helix_curve_points(sketch, 0)
        ]
        params_before = core.helix_parameters(sketch, 0)
        snapshot = core.copy_elements(sketch, helices=[0])
        assert snapshot is not None
        assert len(snapshot["helices"]) == 1, snapshot["helices"]
        assert len(snapshot["arcs"]) == 1, snapshot["arcs"]
        assert len(snapshot["segments"]) == 3, snapshot["segments"]
        copied_helix = snapshot["helices"][0]
        assert [item[0] for item in copied_helix["path"]] == [
            "Segment",
            "Arc",
        ], copied_helix["path"]
        assert copied_helix["path"][0][1] in range(len(snapshot["segments"]))
        assert copied_helix["path"][1][1] in range(len(snapshot["arcs"]))
        assert core.snapshot_group_ids(snapshot) == []

        pasted = core.paste_elements(sketch, snapshot)
        assert "groups" not in pasted, pasted
        assert pasted["helices"] == [1], pasted
        assert all(point >= before_points for point in pasted["points"])
        assert core.constraints_of(sketch) == constraints_before
        new_entry = core.helices(sketch)[1]
        old_entry = core.helices(sketch)[0]
        assert new_entry["start_point"] != old_entry["start_point"]
        assert new_entry["end_point"] != old_entry["end_point"]
        assert new_entry["start_point"] in pasted["points"]
        assert new_entry["end_point"] in pasted["points"]
        for kind, ref, _reverse in new_entry["path"]:
            if kind == "Segment":
                assert ref in pasted["segments"], (ref, pasted["segments"])
            else:
                assert ref in pasted["arcs"], (ref, pasted["arcs"])
        curve_after = [
            tuple(float(c) for c in point)
            for point in core.helix_curve_points(sketch, 1)
        ]
        assert len(curve_after) == len(curve_before)
        for old, new in zip(curve_before, curve_after):
            assert math.dist(old, new) < 1e-5, (old, new)
        params_after = core.helix_parameters(sketch, 1)
        for key in ("pitch", "start_radius", "end_radius"):
            assert abs(params_after[key] - params_before[key]) < 1e-5, (
                key,
                params_after,
                params_before,
            )

        # The pasted helix is free: moving its helper moves no original point.
        original_points = [
            tuple(float(c) for c in point) for point in sketch.Points
        ]
        helper = new_entry["start_point"]
        target = sketch.Points[helper]
        core.set_point(
            sketch,
            helper,
            (float(target[0]) + 2.0, float(target[1]) - 1.0, float(target[2])),
        )
        core.solve(sketch, recompute=False)
        for point_index in range(before_points):
            assert math.dist(
                tuple(float(c) for c in sketch.Points[point_index]),
                original_points[point_index],
            ) < 1e-6, point_index
    finally:
        App.closeDocument(document.Name)


def test_copy_paste_preserves_a_group_with_a_spiral_as_a_new_group():
    """A whole group with a spiral pastes as a new rigid group and helix."""
    document = App.newDocument("panel_copy_paste_spiral_group")
    try:
        sketch = core.create(document)
        centre = core.add_point(sketch, (10, 20, 0))
        index, message = core.add_helix(
            sketch,
            {
                "kind": "spiral",
                "centre": centre,
                "normal": [0.0, 0.0, 1.0],
                "reference": [0.0, 1.0, 0.0],
                "hand": "Right",
                "pitch": 5.0,
                "start_radius": 5.0,
                "end_radius": 25.0,
            },
        )
        assert index == 0 and message == "", (index, message)
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage
        group_id = core.group_elements(sketch, helices=[0])
        assert group_id == 1
        members = core.group_members(sketch, group_id)
        assert members["helices"] == [0], members
        curve_before = [
            tuple(float(c) for c in point)
            for point in core.helix_curve_points(sketch, 0)
        ]

        snapshot = core.copy_elements(
            sketch,
            points=members["points"],
            segments=members["segments"],
            arcs=members["arcs"],
            helices=members["helices"],
        )
        assert core.snapshot_group_ids(snapshot) == [group_id]
        assert len(snapshot["helices"]) == 1, snapshot["helices"]
        assert snapshot["helix_groups"] == [group_id], snapshot["helix_groups"]
        before_points = len(sketch.Points)
        pasted = core.paste_elements(sketch, snapshot)
        assert len(pasted["groups"]) == 1, pasted
        new_group = pasted["groups"][0]
        assert new_group != group_id
        assert pasted["helices"] == [1], pasted
        assert len(sketch.Points) == before_points + len(snapshot["points"])
        new_members = core.group_members(sketch, new_group)
        assert new_members["helices"] == [1], new_members
        assert new_members["segments"] == pasted["segments"], new_members
        assert len(new_members["arcs"]) == len(pasted["arcs"]), new_members
        assert new_members["points"] == sorted(pasted["points"]), new_members
        assert core.group_of_element(sketch, "Helix", 1) == new_group
        assert core.group_of_element(sketch, "Helix", 0) == group_id
        new_curve = [
            tuple(float(c) for c in point)
            for point in core.helix_curve_points(sketch, 1)
        ]
        assert len(new_curve) == len(curve_before)
        for old, new in zip(curve_before, new_curve):
            assert math.dist(old, new) < 1e-5, (old, new)
        params = core.helix_parameters(sketch, 1)
        assert abs(params["pitch"] - 5.0) < 1e-4, params
        assert abs(params["start_radius"] - 5.0) < 1e-4, params
        assert abs(params["end_radius"] - 25.0) < 1e-4, params

        # The pasted spiral group moves alone and stays rigid.
        points_before_move = [
            tuple(float(c) for c in point) for point in sketch.Points
        ]
        shift = (4.0, -3.0, 2.0)
        mover = new_members["points"][0]
        target = points_before_move[mover]
        core.set_point(
            sketch,
            mover,
            tuple(target[axis] + shift[axis] for axis in range(3)),
        )
        core.solve(sketch, recompute=False)
        assert sketch.SolvedOK, sketch.SolverMessage
        moved_curve = [
            tuple(float(c) for c in point)
            for point in core.helix_curve_points(sketch, 1)
        ]
        for old, new in zip(new_curve, moved_curve):
            assert all(
                abs(new[axis] - old[axis] - shift[axis]) < 1e-3
                for axis in range(3)
            ), (old, new, shift)
        for point_index in members["points"]:
            assert math.dist(
                tuple(float(c) for c in sketch.Points[point_index]),
                points_before_move[point_index],
            ) < 1e-5, point_index

        # Selecting only the original spiral curve copies the whole group too;
        # paste adds the group centre the selection left out.
        helix_only = core.copy_elements(sketch, helices=[0])
        assert core.snapshot_group_ids(helix_only) == [group_id]
        before_points = len(sketch.Points)
        spiral_only = core.paste_elements(sketch, helix_only)
        assert len(spiral_only["groups"]) == 1, spiral_only
        only_group = spiral_only["groups"][0]
        assert spiral_only["helices"] == [2], spiral_only
        assert core.group_of_element(sketch, "Helix", 2) == only_group
        assert core.point_group(sketch, centre) == group_id
        assert len(sketch.Points) == before_points + len(helix_only["points"]) + 1
        added_centre = spiral_only["points"][-1]
        assert core.is_construction(sketch, "Point", added_centre)
        assert core.point_group(sketch, added_centre) == only_group
        assert math.dist(
            tuple(sketch.Points[added_centre]),
            core._group_scale_anchor(sketch, only_group),
        ) < 1e-5
    finally:
        App.closeDocument(document.Name)


def test_copy_paste_zero_radius_helper_stays_out_of_group_centre():
    """A zero-radius helper point never becomes the pasted group centre."""
    document = App.newDocument("panel_copy_paste_helix_zero_radius")
    try:
        sketch = core.create(document)
        first = core.add_point(sketch, (0, 0, 0))
        second = core.add_point(sketch, (100, 0, 0))
        line = core.add_segment(sketch, first, second)
        index, message = core.add_helix(
            sketch,
            {
                "kind": "path",
                "path": [["Segment", line, False]],
                "hand": "Right",
                "pitch": 20.0,
                "start_radius": 0.0,
                "end_radius": 10.0,
                "start_condition": "Continuous",
                "end_condition": "Free",
            },
        )
        assert index == 0 and message == "", (index, message)
        core.solve(sketch, recompute=True)
        entry = core.helices(sketch)[0]
        assert entry["start_line"] is None, entry
        group_id = core.group_elements(sketch, helices=[0])
        snapshot = core.copy_elements(sketch, helices=[0])
        assert core.snapshot_group_ids(snapshot) == [group_id]
        before_points = len(sketch.Points)
        pasted = core.paste_elements(sketch, snapshot)
        assert len(pasted["groups"]) == 1, pasted
        new_group = pasted["groups"][0]
        assert len(sketch.Points) == before_points + len(snapshot["points"]) + 1
        new_entry = core.helices(sketch)[1]
        added = pasted["points"][-1]
        assert added not in (new_entry["start_point"], new_entry["end_point"])
        assert core.is_construction(sketch, "Point", added)
        assert core.point_group(sketch, added) == new_group
        assert core.point_group(sketch, new_entry["start_point"]) == new_group
        assert math.dist(
            tuple(sketch.Points[added]),
            core._group_scale_anchor(sketch, new_group),
        ) < 1e-5

        # The same holds for a flat spiral that starts on its centre.
        spiral = core.create(document, name="ZeroStartSpiral")
        centre = core.add_point(spiral, (5, 5, 0))
        index, message = core.add_helix(
            spiral,
            {
                "kind": "spiral",
                "centre": centre,
                "normal": [0.0, 0.0, 1.0],
                "reference": [0.0, 1.0, 0.0],
                "hand": "Right",
                "pitch": 5.0,
                "start_radius": 0.0,
                "end_radius": 15.0,
            },
        )
        assert index == 0 and message == "", (index, message)
        core.solve(spiral, recompute=True)
        spiral_entry = core.helices(spiral)[0]
        assert spiral_entry["start_line"] is None, spiral_entry
        spiral_group = core.group_elements(spiral, helices=[0])
        spiral_snapshot = core.copy_elements(spiral, helices=[0])
        assert core.snapshot_group_ids(spiral_snapshot) == [spiral_group]
        before_points = len(spiral.Points)
        spiral_pasted = core.paste_elements(spiral, spiral_snapshot)
        assert len(spiral_pasted["groups"]) == 1, spiral_pasted
        new_spiral_group = spiral_pasted["groups"][0]
        assert (
            len(spiral.Points)
            == before_points + len(spiral_snapshot["points"]) + 1
        )
        new_spiral = core.helices(spiral)[1]
        added = spiral_pasted["points"][-1]
        assert added not in (
            new_spiral["start_point"],
            new_spiral["end_point"],
            new_spiral["centre"],
        )
        assert core.is_construction(spiral, "Point", added)
        assert core.point_group(spiral, added) == new_spiral_group
        assert math.dist(
            tuple(spiral.Points[added]),
            core._group_scale_anchor(spiral, new_spiral_group),
        ) < 1e-5
    finally:
        App.closeDocument(document.Name)


def test_copy_paste_strips_helix_expressions_and_copies_owned_centre():
    """A copied helix drops expressions and keeps its own owned spiral centre."""
    document = App.newDocument("panel_copy_paste_helix_expression")
    try:
        sheet = document.addObject("Spreadsheet::Sheet", "Sheet")
        sheet.set("A1", "20 mm")
        sheet.setAlias("A1", "pitch")
        document.recompute()
        sketch = core.create(document)
        first = core.add_point(sketch, (0, 0, 0))
        second = core.add_point(sketch, (100, 0, 0))
        line = core.add_segment(sketch, first, second)
        index, message = core.add_helix(
            sketch,
            {
                "kind": "path",
                "path": [["Segment", line, False]],
                "hand": "Right",
                "pitch": 20.0,
                "start_radius": 8.0,
                "end_radius": 8.0,
                "expressions": {"pitch": "Sheet.pitch"},
            },
        )
        assert index == 0 and message == "", (index, message)
        core.solve(sketch, recompute=True)
        assert core.helix_parameters(sketch, 0)["expressions"] == {
            "pitch": "Sheet.pitch"
        }
        snapshot = core.copy_elements(sketch, helices=[0])
        assert "expressions" not in snapshot["helices"][0]
        assert "expression_properties" not in snapshot["helices"][0]
        pasted = core.paste_elements(sketch, snapshot)
        assert pasted["helices"] == [1], pasted
        new_entry = core.helices(sketch)[1]
        assert "expressions" not in new_entry
        assert "expression_properties" not in new_entry
        assert core.helix_parameters(sketch, 1)["expressions"] == {}
        sheet.set("A1", "30 mm")
        document.recompute()
        assert abs(core.helix_parameters(sketch, 0)["pitch"] - 30.0) < 1e-5
        assert abs(core.helix_parameters(sketch, 1)["pitch"] - 20.0) < 1e-5

        # A spiral centred on the origin owns its centre point; a whole group
        # copy brings a new owned centre and leaves the original alone.
        spiral = core.create(document, name="OwnedCentreSpiral")
        index, message = core.add_helix(
            spiral,
            {
                "kind": "spiral",
                "normal": [0.0, 0.0, 1.0],
                "reference": [0.0, 1.0, 0.0],
                "hand": "Right",
                "pitch": 5.0,
                "start_radius": 5.0,
                "end_radius": 20.0,
            },
        )
        assert index == 0 and message == "", (index, message)
        core.solve(spiral, recompute=True)
        spiral_entry = core.helices(spiral)[0]
        assert spiral_entry["centre_owned"] is True
        original_centre = spiral_entry["centre"]
        spiral_group = core.group_elements(spiral, helices=[0])
        members = core.group_members(spiral, spiral_group)
        assert original_centre in members["points"], members
        curve_before = [
            tuple(float(c) for c in point)
            for point in core.helix_curve_points(spiral, 0)
        ]
        spiral_snapshot = core.copy_elements(
            spiral,
            points=members["points"],
            segments=members["segments"],
            arcs=members["arcs"],
            helices=members["helices"],
        )
        assert core.snapshot_group_ids(spiral_snapshot) == [spiral_group]
        spiral_pasted = core.paste_elements(spiral, spiral_snapshot)
        assert len(spiral_pasted["groups"]) == 1, spiral_pasted
        new_group = spiral_pasted["groups"][0]
        new_entry = core.helices(spiral)[1]
        assert new_entry["centre_owned"] is True
        assert new_entry["centre"] != original_centre
        assert new_entry["centre"] in spiral_pasted["points"]
        assert core.point_group(spiral, new_entry["centre"]) == new_group
        assert core.point_group(spiral, original_centre) == spiral_group
        curve_after = [
            tuple(float(c) for c in point)
            for point in core.helix_curve_points(spiral, 1)
        ]
        assert len(curve_after) == len(curve_before)
        for old, new in zip(curve_before, curve_after):
            assert math.dist(old, new) < 1e-5, (old, new)
    finally:
        App.closeDocument(document.Name)


def test_panel_copy_paste_of_helix_selects_the_new_helix_and_group():
    """Ctrl+C and Ctrl+V copy a helix alone or its whole group as a new group."""
    document = App.newDocument("panel_helix_copy_paste")
    try:
        sketch = core.create(document)
        first = core.add_point(sketch, (0, 0, 0))
        second = core.add_point(sketch, (100, 0, 0))
        mother = core.add_segment(sketch, first, second)
        core.add_helix(
            sketch,
            {
                "kind": "path",
                "path": [["Segment", mother, False]],
                "hand": "Right",
                "pitch": 20.0,
                "start_radius": 10.0,
                "end_radius": 10.0,
            },
        )
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage
        group_id = core.group_elements(sketch, helices=[0])

        panel = taskpanel.SketchTaskPanel(sketch)
        panel.open()
        original_panel = taskpanel._open_panel
        taskpanel._open_panel = panel
        try:
            panel._select_whole_group(group_id)
            assert panel.selected_helices == [0], panel.selected_helices
            assert panel._copy_selection() is True
            status = panel.status.text().lower()
            assert "whole group" in status, panel.status.text()
            assert "not copied" not in status, panel.status.text()
            assert core.snapshot_group_ids(panel._clipboard) == [group_id]
            assert len(panel._clipboard["helices"]) == 1
            assert panel._paste_selection() is True
            groups = [entry["id"] for entry in core.groups(sketch)]
            assert len(groups) == 2, groups
            new_group = next(gid for gid in groups if gid != group_id)
            assert panel.selected_helices == [1], panel.selected_helices
            assert core.group_of_element(sketch, "Helix", 1) == new_group
            status = panel.status.text().lower()
            assert "new group" in status, panel.status.text()
            assert "unconstrained" in status, panel.status.text()
            assert "not copied" not in status, panel.status.text()
        finally:
            taskpanel._open_panel = original_panel
            panel.reject()

        # A plain ungrouped helix copies too, without creating a group.
        plain = core.create(document, name="PlainHelixCopy")
        start = core.add_point(plain, (0, 0, 0))
        end = core.add_point(plain, (50, 0, 0))
        line = core.add_segment(plain, start, end)
        core.add_helix(
            plain,
            {
                "kind": "path",
                "path": [["Segment", line, False]],
                "hand": "Left",
                "pitch": 15.0,
                "start_radius": 6.0,
                "end_radius": 6.0,
            },
        )
        core.solve(plain, recompute=True)
        assert plain.SolvedOK, plain.SolverMessage
        plain_panel = taskpanel.SketchTaskPanel(plain)
        plain_panel.open()
        original_panel = taskpanel._open_panel
        taskpanel._open_panel = plain_panel
        try:
            plain_panel._select(helices=[0])
            assert plain_panel._copy_selection() is True
            assert len(plain_panel._clipboard["helices"]) == 1
            assert "not copied" not in plain_panel.status.text().lower()
            assert plain_panel._paste_selection() is True
            assert plain_panel.selected_helices == [1], plain_panel.selected_helices
            assert len(core.helices(plain)) == 2
            assert core.groups(plain) == []
            assert "unconstrained" in plain_panel.status.text().lower()
        finally:
            taskpanel._open_panel = original_panel
            plain_panel.reject()
    finally:
        App.closeDocument(document.Name)


def test_rigid_group_topology_and_helix_grouping():
    """Fillet geometry joins the group, deletion reindexes, helices group."""
    document = App.newDocument("panel_group_topology")
    try:
        sketch = core.create(document)
        first = core.add_point(sketch, (0, 0, 0))
        corner = core.add_point(sketch, (10, 0, 0))
        last = core.add_point(sketch, (10, 10, 0))
        core.add_segment(sketch, first, corner)
        core.add_segment(sketch, corner, last)
        core.group_elements(sketch, segments=[0, 1])
        ok, _message = core.fillet_corner(sketch, 0, 1, 2.0)
        assert ok is True
        entry = core.group_members(sketch, 1)
        assert entry["arcs"] == [0], entry
        assert entry["segments"] == [0, 1], entry
        assert set(entry["points"]) == set(range(len(sketch.Points))), entry
        for kind in ("Point", "Segment", "Arc"):
            assert set(core.group_membership(sketch, kind)) == {1}, kind
        try:
            core.group_elements(sketch)
        except ValueError as error:
            assert "select geometry" in str(error).lower(), error
        else:
            raise AssertionError("an empty selection was grouped")
        assert core.ungroup_elements(sketch, points=[]) == 0

        # Deleting one group shifts the members of the other groups with it.
        other = core.create(document)
        anchors = [core.add_point(other, (float(10 * i), 0, 0)) for i in range(6)]
        for index in range(3):
            core.add_segment(other, anchors[2 * index], anchors[2 * index + 1])
        for index in range(3):
            core.group_elements(other, segments=[index])
        assert [item["id"] for item in core.groups(other)] == [1, 2, 3]
        core.delete_segment(other, 0)
        remaining = core.groups(other)
        assert [(item["id"], item["points"], item["segments"]) for item in remaining] == [
            (2, [0, 1, 4], [0]),
            (3, [2, 3, 5], [1]),
        ], remaining
        assert core.point_group(other, 0) == 2
        assert core.is_grouped(other, "Segment", 1) is True
        assert core.ungroup_group(other, 99) == 0
        assert core.ungroup_group(other, 3) == 1
        assert [item["id"] for item in core.groups(other)] == [2]

        helixed = core.create(document)
        start = core.add_point(helixed, (0, 0, 0))
        end = core.add_point(helixed, (100, 0, 0))
        path = core.add_segment(helixed, start, end)
        core.add_helix(
            helixed,
            {
                "kind": "path",
                "path": [["Segment", path, False]],
                "hand": "Right",
                "pitch": 20.0,
                "start_radius": 10.0,
                "end_radius": 10.0,
            },
        )
        core.solve(helixed, recompute=True)
        entry = core.helices(helixed)[0]
        group_id = core.group_elements(helixed, helices=[0])
        assert group_id == 1
        members = core.group_members(helixed, group_id)
        assert members["helices"] == [0], members
        assert path in members["segments"], members
        assert entry["start_line"] in members["segments"], members
        assert entry["end_line"] in members["segments"], members
        assert start in members["points"] and end in members["points"], members
        assert entry["start_point"] in members["points"], members
        assert entry["end_point"] in members["points"], members
        assert core.group_membership(helixed, "Helix") == [1]
        assert helixed.SolvedOK and helixed.DoF == 6, (
            helixed.DoF,
            helixed.SolverMessage,
        )
        core.delete_helix(helixed, 0)
        assert core.group_membership(helixed, "Helix") == []
    finally:
        App.closeDocument(document.Name)


def test_panel_group_and_ungroup_commands_drag_and_view():
    """The Group/Ungroup commands, purple view, row labels and rigid drag."""
    from freecad.Sketch3D import commands
    from freecad.Sketch3D import nodes as scene_nodes
    from freecad.Sketch3D import viewprovider

    document = App.newDocument("panel_group_ui")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (10, 0, 0))
    third = core.add_point(sketch, (0, 6, 0))
    centre = core.add_point(sketch, (2, 2, 0))
    rim = core.add_point(sketch, (4, 2, 0))
    core.add_segment(sketch, first, second)
    core.add_segment(sketch, second, third)
    circle = core.add_circle(sketch, centre, rim, (0, 0, 1))
    free_point = core.add_point(sketch, (30, 10, 0))
    core.solve(sketch, recompute=True)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original_panel = taskpanel._open_panel
    taskpanel._open_panel = panel
    try:
        group_command = commands.GroupCommand()
        ungroup_command = commands.UngroupCommand()
        assert group_command.IsActive() is True
        assert ungroup_command.IsActive() is True
        panel._select(segments=[0, 1], circles=[circle])
        group_command.Activated()
        assert core.groups(sketch) and len(core.groups(sketch)) == 1
        assert core.point_group(sketch, first) == 1
        assert core.point_group(sketch, free_point) == 0
        assert sketch.DoF == 9, (sketch.DoF, sketch.SolverMessage)
        assert "Group 1" in panel.status.text(), panel.status.text()
        assert panel.selection_label.text().endswith("Group 1"), (
            panel.selection_label.text()
        )
        rows = [
            panel.element_list.item(row).text()
            for row in range(panel.element_list.count())
        ]
        assert "Line S1 (P1, P2) (Group 1)" in rows, rows
        assert "Point P{} (Group 1)".format(first + 1) in rows, rows
        assert "Point P{}".format(free_point + 1) in rows, rows
        assert sum("(Group 1)" in row for row in rows) >= 6, rows

        # Selecting already grouped geometry again is refused.
        group_command.Activated()
        assert len(core.groups(sketch)) == 1
        assert "already in Group 1" in panel.status.text(), panel.status.text()

        # The purple boundaries and labels show grouped geometry apart from
        # the ungrouped amber point, and vanish on ungroup.
        view_object = FakeViewObject(sketch)
        proxy = viewprovider.ViewProviderSketch(view_object)
        proxy.attach(view_object)
        try:
            proxy.set_editing(True)
            proxy.refresh()
            colours = scene_colours(proxy.nodes.geometry_root)
            assert any(close_to(colour, scene_nodes.GROUP_COLOR) for colour in colours), colours
            assert any(close_to(colour, scene_nodes.COLORS["point"]) for colour in colours), colours

            import pivy.coin as _coin

            def labels(node):
                found = []
                for index in range(node.getNumChildren()):
                    child = node.getChild(index)
                    if isinstance(child, _coin.SoText2):
                        value = child.string
                        if hasattr(value, "getValues"):
                            found.extend(str(item) for item in value.getValues())
                        else:
                            found.append(str(value))
                    elif hasattr(child, "getNumChildren"):
                        found.extend(labels(child))
                return found

            assert "Group 1" in labels(proxy.nodes.geometry_root), labels(
                proxy.nodes.geometry_root
            )
        finally:
            proxy.detach()

        ungroup_command.Activated()
        assert core.groups(sketch) == []
        assert "Removed Group 1" in panel.status.text(), panel.status.text()
        rows = [
            panel.element_list.item(row).text()
            for row in range(panel.element_list.count())
        ]
        assert not any("(Group 1)" in row for row in rows), rows
        assert "Group" not in panel.selection_label.text(), panel.selection_label.text()
        view_object = FakeViewObject(sketch)
        proxy = viewprovider.ViewProviderSketch(view_object)
        proxy.attach(view_object)
        try:
            proxy.set_editing(True)
            proxy.refresh()
            colours = scene_colours(proxy.nodes.geometry_root)
            assert not any(close_to(colour, scene_nodes.GROUP_COLOR) for colour in colours), colours
            assert "Group 1" not in labels(proxy.nodes.geometry_root)
        finally:
            proxy.detach()

        # Dragging any grouped member translates the whole group rigidly and
        # leaves ungrouped geometry alone.
        panel._select(segments=[0, 1], circles=[circle])
        group_command.Activated()
        assert core.point_group(sketch, first) == 1
        before = [tuple(float(c) for c in point) for point in sketch.Points]
        free_before = before[free_point]
        drag(panel, (10, 0, 0), (30, 10, 0))
        after = [tuple(float(c) for c in point) for point in sketch.Points]
        assert sketch.SolvedOK, sketch.SolverMessage
        shift = tuple(after[first][axis] - before[first][axis] for axis in range(3))
        assert abs(shift[0] - 20.0) < 0.5 and abs(shift[1] - 10.0) < 0.5, shift
        for index in core.group_points_of(sketch, 1):
            assert all(
                abs(after[index][axis] - before[index][axis] - shift[axis]) < 1e-4
                for axis in range(3)
            ), (index, before[index], after[index])
        assert after[free_point] == free_before
        assert sketch.DoF == 9, (sketch.DoF, sketch.SolverMessage)
    finally:
        taskpanel._open_panel = original_panel
        panel.reject()
        App.closeDocument(document.Name)


def test_double_clicking_group_element_selects_whole_group():
    """A double click on a group member selects every member of that group."""
    document = App.newDocument("panel_group_double_click")
    try:
        sketch = core.create(document)
        for x, y in ((0, 0), (100, 0), (100, 60), (0, 60)):
            core.add_point(sketch, (x, y, 0))
        for start, end in ((0, 1), (1, 2), (2, 3), (3, 0)):
            core.add_segment(sketch, start, end)
        circle_centre = core.add_point(sketch, (50, 30, 0))
        circle_rim = core.add_point(sketch, (70, 30, 0))
        core.add_circle(sketch, circle_centre, circle_rim, (0, 0, 1))
        free_point = core.add_point(sketch, (180, 120, 0))
        core.solve(sketch, recompute=True)
        group_id = core.group_elements(sketch, segments=[0, 1, 2, 3], circles=[0])
        core.solve(sketch, recompute=True)
        assert group_id == 1, group_id
        group = core.group_members(sketch, group_id)
        assert group["segments"] == [0, 1, 2, 3], group
        assert group["circles"] == [0], group
        assert free_point not in group["points"], group
        panel = taskpanel.SketchTaskPanel(sketch)
        panel.open()
        empty = screen_of((200, 180, 0))
        try:
            assert panel._hit_at(empty) is None

            def click_at(point):
                position = screen_of(point)
                panel._on_mouse(FakeInfo(position, state="DOWN"))
                panel._on_mouse(FakeInfo(position, state="UP"))
                _app.processEvents()

            def assert_whole_group_selected():
                assert panel.selected_points == group["points"], panel.selected_points
                assert panel.selected_segments == group["segments"], panel.selected_segments
                assert panel.selected_arcs == group["arcs"], panel.selected_arcs
                assert panel.selected_circles == group["circles"], panel.selected_circles
                assert panel.selected_ellipses == group["ellipses"], panel.selected_ellipses
                assert panel.selected_bsplines == group["bsplines"], panel.selected_bsplines
                assert panel.selected_helices == group["helices"], panel.selected_helices
                assert panel.selected_origin is False
                assert panel.selected_axis is None
                assert free_point not in panel.selected_points
                assert "Group 1" in panel.selection_label.text(), (
                    panel.selection_label.text()
                )

            # A single click still selects just the element under the cursor.
            click_at((200, 180, 0))
            assert panel._hit_at(screen_of((50, 0, 0))) == ("segment", 0)
            click_at((50, 0, 0))
            assert panel.selected_segments == [0], panel.selected_segments
            assert panel.selected_points == [], panel.selected_points
            assert panel.selected_circles == [], panel.selected_circles

            # Two quick clicks on the segment select the whole group.
            click_at((200, 180, 0))
            before = [tuple(float(c) for c in point) for point in sketch.Points]
            click_at((50, 0, 0))
            click_at((50, 0, 0))
            assert_whole_group_selected()
            assert "Selected all of Group 1." in panel.status.text(), panel.status.text()
            after = [tuple(float(c) for c in point) for point in sketch.Points]
            assert after == before, (before, after)
            selected_rows = [
                panel.element_list.item(row).text()
                for row in range(panel.element_list.count())
                if panel.element_list.item(row).isSelected()
            ]
            expected_rows = (
                len(group["points"])
                + len(group["segments"])
                + len(group["circles"])
            )
            assert len(selected_rows) == expected_rows, selected_rows
            assert all("(Group 1)" in row for row in selected_rows), selected_rows

            # A double click on the circle curve selects the group too.
            click_at((200, 180, 0))
            circle_spot = (
                50 + 20 / math.sqrt(2),
                30 + 20 / math.sqrt(2),
                0,
            )
            assert panel._hit_at(screen_of(circle_spot)) == ("circle", 0)
            click_at(circle_spot)
            click_at(circle_spot)
            assert_whole_group_selected()

            # So does a double click on the group centre construction point.
            click_at((200, 180, 0))
            centre_hit = panel._hit_at(screen_of((50, 30, 0)))
            assert centre_hit is not None and centre_hit[0] == "point", centre_hit
            click_at((50, 30, 0))
            click_at((50, 30, 0))
            assert_whole_group_selected()

            # Double-clicking a group member's row in the element list selects
            # the whole group as well, and closes an open Scale dialog.
            click_at((200, 180, 0))
            assert not panel.selected_points and not panel.selected_segments
            row_item = None
            for row in range(panel.element_list.count()):
                item = panel.element_list.item(row)
                if item.data(taskpanel._ELEMENT_ROLE) == ("Segment", 0):
                    row_item = item
                    break
            assert row_item is not None
            panel._select(segments=[0])
            assert panel.scale_selection() is True
            assert not panel.scale_dialog.isHidden()
            panel.element_list.itemDoubleClicked.emit(row_item)
            _app.processEvents()
            assert panel._scale_group_id is None
            assert panel.scale_dialog.isHidden()
            assert_whole_group_selected()

            # An ungrouped element keeps the normal single-element behaviour.
            click_at((200, 180, 0))
            click_at((180, 120, 0))
            click_at((180, 120, 0))
            assert panel.selected_points == [free_point], panel.selected_points
            assert panel.selected_segments == [], panel.selected_segments
            assert panel.selected_circles == [], panel.selected_circles
            assert "Selected all of Group" not in panel.status.text()

            # A double click on an ungrouped row changes nothing.
            click_at((200, 180, 0))
            free_item = None
            for row in range(panel.element_list.count()):
                item = panel.element_list.item(row)
                if item.data(taskpanel._ELEMENT_ROLE) == ("Point", free_point):
                    free_item = item
                    break
            assert free_item is not None
            panel.element_list.itemDoubleClicked.emit(free_item)
            _app.processEvents()
            assert not panel.selected_points and not panel.selected_segments
        finally:
            panel.reject()
    finally:
        App.closeDocument(document.Name)


def test_double_clicking_an_element_selects_its_contiguous_chain():
    """A double click selects a chain and stops at a fork."""
    document = App.newDocument("panel_element_chain")
    try:
        sketch = core.create(document)
        for point in (
            (0, 0, 0),
            (80, 0, 0),
            (100, 20, 0),
            (120, 0, 0),
            (200, 0, 0),
            (0, 80, 0),
            (80, 80, 0),
            (40, 120, 0),
            (40, 40, 0),
        ):
            core.add_point(sketch, point)
        core.add_segment(sketch, 0, 1)
        core.add_arc(sketch, 1, 2, 3)
        core.add_segment(sketch, 3, 4)
        core.add_segment(sketch, 5, 6)
        core.add_segment(sketch, 6, 7)
        core.add_segment(sketch, 6, 8)
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage
        panel = taskpanel.SketchTaskPanel(sketch)
        panel.open()
        empty = (250, 250, 0)
        try:
            def click_at(point):
                position = screen_of(point)
                panel._on_mouse(FakeInfo(position, state="DOWN"))
                panel._on_mouse(FakeInfo(position, state="UP"))
                _app.processEvents()

            # A single click still selects only the element under the cursor.
            click_at(empty)
            click_at((40, 0, 0))
            assert panel.selected_segments == [0], panel.selected_segments
            assert panel.selected_arcs == [], panel.selected_arcs

            # Two quick clicks on the segment select the whole chain.
            click_at(empty)
            before = [tuple(float(c) for c in point) for point in sketch.Points]
            click_at((40, 0, 0))
            click_at((40, 0, 0))
            assert panel.selected_segments == [0, 1], panel.selected_segments
            assert panel.selected_arcs == [0], panel.selected_arcs
            assert panel.selected_points == [], panel.selected_points
            assert panel.selected_circles == [], panel.selected_circles
            assert panel.selected_origin is False
            assert panel.selected_axis is None
            assert panel._last_chain_click is None
            assert "Selected the chain of 3 element(s)." in panel.status.text(), (
                panel.status.text()
            )
            after = [tuple(float(c) for c in point) for point in sketch.Points]
            assert after == before, (before, after)
            selected_rows = [
                panel.element_list.item(row).text()
                for row in range(panel.element_list.count())
                if panel.element_list.item(row).isSelected()
            ]
            assert len(selected_rows) == 3, selected_rows

            # A double click on the arc selects the same chain.
            click_at(empty)
            arc_spot = (100.0 - 20.0 / math.sqrt(2.0), 20.0 / math.sqrt(2.0), 0)
            click_at(arc_spot)
            click_at(arc_spot)
            assert panel.selected_segments == [0, 1], panel.selected_segments
            assert panel.selected_arcs == [0], panel.selected_arcs

            # A fork stops the chain.  This spoke has no other joint, so the
            # clicked segment is the whole chain.
            click_at(empty)
            click_at((40, 80, 0))
            click_at((40, 80, 0))
            assert panel.selected_segments == [2], panel.selected_segments
            assert panel.selected_arcs == [], panel.selected_arcs
            assert "Selected the chain of 1 element(s)." in panel.status.text(), (
                panel.status.text()
            )
            assert panel._last_chain_click is None

            # Double-clicking a row in the element list does the same.
            click_at(empty)
            row_item = None
            for row in range(panel.element_list.count()):
                item = panel.element_list.item(row)
                if item.data(taskpanel._ELEMENT_ROLE) == ("Arc", 0):
                    row_item = item
                    break
            assert row_item is not None
            panel.element_list.itemDoubleClicked.emit(row_item)
            _app.processEvents()
            assert panel.selected_segments == [0, 1], panel.selected_segments
            assert panel.selected_arcs == [0], panel.selected_arcs
            assert "Selected the chain of 3 element(s)." in panel.status.text(), (
                panel.status.text()
            )

            # A forked row stops at its fork too and keeps just its branch.
            click_at(empty)
            row_item = None
            for row in range(panel.element_list.count()):
                item = panel.element_list.item(row)
                if item.data(taskpanel._ELEMENT_ROLE) == ("Segment", 3):
                    row_item = item
                    break
            assert row_item is not None
            panel.element_list.itemDoubleClicked.emit(row_item)
            _app.processEvents()
            assert panel.selected_segments == [3], panel.selected_segments
            assert panel.selected_arcs == [], panel.selected_arcs
            assert "Selected the chain of 1 element(s)." in panel.status.text(), (
                panel.status.text()
            )
        finally:
            panel.reject()
    finally:
        App.closeDocument(document.Name)


def test_a_drag_does_not_count_as_the_first_click_of_a_chain_double_click():
    """A real drag clears the click that a chain double click would use."""
    document = App.newDocument("panel_chain_drag_reset")
    try:
        sketch = core.create(document)
        for point in ((0, 0, 0), (80, 0, 0), (160, 0, 0)):
            core.add_point(sketch, point)
        core.add_segment(sketch, 0, 1)
        core.add_segment(sketch, 1, 2)
        core.solve(sketch, recompute=True)
        panel = taskpanel.SketchTaskPanel(sketch)
        panel.open()
        try:
            click(panel, (250, 250, 0))
            # A small drag: its 4 px travel is inside the double-click slop.
            drag(panel, (40, 0, 0), (40, 4, 0))
            assert panel._last_chain_click is None
            start, end = core.segment_points(sketch, 0)
            midpoint = tuple(
                (float(sketch.Points[start][axis]) + float(sketch.Points[end][axis]))
                / 2.0
                for axis in range(3)
            )
            click(panel, (250, 250, 0))
            click(panel, midpoint)
            assert panel.selected_segments == [0], panel.selected_segments
            assert panel.selected_arcs == [], panel.selected_arcs
            assert panel._last_chain_click is not None
        finally:
            panel.reject()
    finally:
        App.closeDocument(document.Name)


def test_double_clicking_group_selects_arcs_ellipses_and_bsplines():
    """A double click selects every grouped kind, including curves."""
    import Part

    document = App.newDocument("panel_group_double_click_curves")
    try:
        sketch = core.create(document)
        for point in ((0, 0, 0), (10, 10, 0), (20, 0, 0)):
            core.add_point(sketch, point)
        arc = core.add_arc(sketch, 0, 1, 2)
        for point in ((50, 0, 0), (60, 0, 0), (50, 5, 0)):
            core.add_point(sketch, point)
        ellipse = core.add_ellipse(
            sketch,
            {
                "center": 3,
                "major": 4,
                "minor": 5,
                "start": 0.0,
                "end": 2.0 * math.pi,
                "closed": True,
            },
        )
        spline = Part.BSplineCurve()
        spline.interpolate(
            [
                App.Vector(0, 60, 0),
                App.Vector(15, 70, 0),
                App.Vector(35, 60, 0),
                App.Vector(50, 70, 0),
            ]
        )
        summary = core.import_external_geometry(sketch, [spline.toShape()])
        assert summary["bsplines"] == 1, summary
        core.solve(sketch, recompute=True)
        group_id = core.group_elements(
            sketch, arcs=[arc], ellipses=[ellipse], bsplines=[0]
        )
        core.solve(sketch, recompute=True)
        group = core.group_members(sketch, group_id)
        assert group["arcs"] == [arc], group
        assert group["ellipses"] == [ellipse], group
        assert group["bsplines"] == [0], group
        assert group["segments"] == [] and group["circles"] == [], group
        panel = taskpanel.SketchTaskPanel(sketch)
        panel.open()
        try:
            row_item = None
            for row in range(panel.element_list.count()):
                item = panel.element_list.item(row)
                if item.data(taskpanel._ELEMENT_ROLE) == ("BSpline", 0):
                    row_item = item
                    break
            assert row_item is not None
            panel.element_list.itemDoubleClicked.emit(row_item)
            _app.processEvents()
            assert panel.selected_points == group["points"], panel.selected_points
            assert panel.selected_arcs == group["arcs"], panel.selected_arcs
            assert panel.selected_ellipses == group["ellipses"], panel.selected_ellipses
            assert panel.selected_bsplines == group["bsplines"], panel.selected_bsplines
            assert panel.selected_segments == [] and panel.selected_circles == []
            assert "Selected all of Group 1." in panel.status.text(), panel.status.text()
        finally:
            panel.reject()
    finally:
        App.closeDocument(document.Name)


def test_double_clicking_a_fixed_group_keeps_the_selected_status():
    """A fixed group still reports the whole-group selection, not a refusal."""
    import Part

    document = App.newDocument("panel_group_double_click_fixed")
    try:
        sketch = core.create(document)
        core.import_external_geometry(
            sketch,
            [Part.makeLine(App.Vector(0, 0, 0), App.Vector(100, 0, 0))],
        )
        core.solve(sketch, recompute=True)
        assert len(core.segments(sketch)) == 1, core.segments(sketch)
        group_id = core.group_elements(sketch, segments=[0])
        core.solve(sketch, recompute=True)
        group = core.group_members(sketch, group_id)
        panel = taskpanel.SketchTaskPanel(sketch)
        panel.open()
        try:
            before = [tuple(float(c) for c in point) for point in sketch.Points]
            position = screen_of((20, 0, 0))

            def click_once():
                panel._on_mouse(FakeInfo(position, state="DOWN"))
                panel._on_mouse(FakeInfo(position, state="UP"))
                _app.processEvents()

            click_once()
            assert panel.selected_segments == [0], panel.selected_segments
            click_once()
            assert panel.selected_points == group["points"], panel.selected_points
            assert panel.selected_segments == group["segments"], panel.selected_segments
            assert "Selected all of Group 1." in panel.status.text(), panel.status.text()
            after = [tuple(float(c) for c in point) for point in sketch.Points]
            assert after == before, (before, after)
        finally:
            panel.reject()
    finally:
        App.closeDocument(document.Name)


def test_rigid_group_box_wraps_circle_and_hides_construction_only_group():
    """The purple boundary covers the whole circle and hides with scaffolding."""
    from freecad.Sketch3D import nodes as scene_nodes
    from freecad.Sketch3D import viewprovider
    import pivy.coin as _coin

    def label_marks(root):
        found = []

        def visit(node):
            strings = []
            position = None
            if isinstance(node, _coin.SoSeparator):
                for index in range(node.getNumChildren()):
                    child = node.getChild(index)
                    if isinstance(child, _coin.SoTranslation):
                        position = tuple(
                            float(component)
                            for component in child.translation.getValue()
                        )
                    elif isinstance(child, _coin.SoText2):
                        value = child.string
                        if hasattr(value, "getValues"):
                            strings.extend(str(item) for item in value.getValues())
                        else:
                            strings.append(str(value))
                if strings and position is not None:
                    found.append((strings, position))
            for index in range(node.getNumChildren()):
                child = node.getChild(index)
                if hasattr(child, "getNumChildren"):
                    visit(child)

        visit(root)
        return found

    document = App.newDocument("panel_group_box")
    try:
        sketch = core.create(document)
        centre = core.add_point(sketch, (0, 0, 0))
        rim = core.add_point(sketch, (1, 0, 0))
        circle = core.add_circle(sketch, centre, rim, (0, 0, 1))
        core.group_elements(sketch, circles=[circle])
        core.solve(sketch, recompute=True)

        view_object = FakeViewObject(sketch)
        proxy = viewprovider.ViewProviderSketch(view_object)
        proxy.attach(view_object)
        try:
            proxy.set_editing(True)
            proxy.refresh()
            marks = label_marks(proxy.nodes.geometry_root)
            positions = [
                position
                for strings, position in marks
                if any("Group 1" in text for text in strings)
            ]
            assert positions, marks
            # The label sits at the high corner of the boundary; the circle
            # reaches y = 1 (its left/right points are at y = 0).
            assert positions[0][1] > 1.5, positions
            assert positions[0][0] > 1.5, positions
            assert any(
                close_to(colour, scene_nodes.GROUP_COLOR)
                for colour in scene_colours(proxy.nodes.geometry_root)
            )

            core.toggle_construction(
                sketch, points=[centre, rim], circles=[circle]
            )
            proxy.refresh()
            assert any(
                close_to(colour, scene_nodes.GROUP_COLOR)
                for colour in scene_colours(proxy.nodes.geometry_root)
            ), "grouped construction geometry shows purple while editing"
            assert any(
                "Group 1" in text
                for strings, _position in label_marks(proxy.nodes.geometry_root)
                for text in strings
            )

            # With the panel closed, construction-only geometry and its group
            # boundary are both hidden.
            proxy.set_editing(False)
            proxy.refresh()
            colours = scene_colours(proxy.nodes.geometry_root)
            assert not any(
                close_to(colour, scene_nodes.GROUP_COLOR) for colour in colours
            ), colours
            assert not any(
                "Group 1" in text
                for strings, _position in label_marks(proxy.nodes.geometry_root)
                for text in strings
            )
        finally:
            proxy.detach()
    finally:
        App.closeDocument(document.Name)


def test_imported_bspline_is_a_real_curve_and_copies_group_and_deletes():
    """An imported B-spline is a real curve, stays locked and copies free."""
    import Part

    document = App.newDocument("panel_bspline_core")
    try:
        sketch = core.create(document)
        spline = Part.BSplineCurve()
        spline.interpolate(
            [
                App.Vector(0, 0, 0),
                App.Vector(5, 4, 0),
                App.Vector(10, -2, 0),
                App.Vector(16, 3, 0),
            ]
        )
        source = spline.toShape()
        summary = core.import_external_geometry(sketch, [source])
        assert summary["bsplines"] == 1, summary
        assert summary["segments"] == 0, summary
        assert summary["arcs"] == 0 and summary["circles"] == 0, summary
        entry = core.bsplines(sketch)[0]
        poles = list(entry["poles"])
        assert summary["points"] == len(poles), summary
        assert all(point in core.locked_points(sketch) for point in poles)
        assert all(
            row["type"] == "Lock" for row in core.constraints_of(sketch)
        ), core.constraints_of(sketch)
        assert entry["degree"] == spline.Degree, entry

        # The sketch shape carries one real B-spline edge, not a chain of lines.
        core.solve(sketch, recompute=True)
        shape = core.profile_shape(sketch)
        assert len(shape.Edges) == 1, [edge.Curve.TypeId for edge in shape.Edges]
        edge = shape.Edges[0]
        assert edge.Curve.TypeId == "Part::GeomBSplineCurve", edge.Curve.TypeId
        assert abs(edge.Length - source.Length) < 1e-6, (edge.Length, source.Length)
        assert core.bspline_edge_name(sketch, 0) == "Edge1"
        assert core.bspline_of_edge(sketch, 0) == 0
        assert sketch.getSubObjects() == (
            "Edge1",
            "Vertex1",
            "Vertex2",
            "Vertex3",
            "Vertex4",
            "Vertex5",
            "Vertex6",
        ), sketch.getSubObjects()

        # The imported curve is locked and a group around it stays fixed.
        original = [tuple(float(c) for c in point) for point in sketch.Points]
        core.set_point(sketch, poles[0], (50, 50, 50))
        assert [tuple(float(c) for c in point) for point in sketch.Points] == original
        group_id = core.group_elements(sketch, bsplines=[0])
        assert core.group_members(sketch, group_id)["bsplines"] == [0]
        centre_index = len(sketch.Points) - 1
        assert core.group_members(sketch, group_id)["points"] == sorted(poles) + [
            centre_index
        ]
        assert core.construction(sketch, "Point")[centre_index] is True
        assert sketch.SolvedOK and sketch.DoF == 0, (sketch.DoF, sketch.SolverMessage)
        assert core.ungroup_elements(sketch, bsplines=[0]) == 1
        assert core.groups(sketch) == []

        # Copy and paste gives a free B-spline that groups as one rigid body.
        snapshot = core.copy_elements(sketch, points=poles, bsplines=[0])
        pasted = core.paste_elements(sketch, snapshot)
        assert pasted["segments"] == [], pasted
        assert pasted["arcs"] == [] and pasted["circles"] == [], pasted
        assert len(pasted["bsplines"]) == 1, pasted
        pasted_index = pasted["bsplines"][0]
        pasted_poles = core.bspline_poles(sketch, pasted_index)
        assert set(pasted_poles) == set(pasted["points"]), (pasted_poles, pasted)
        assert all(
            point not in core.locked_points(sketch)
            for point in pasted_poles
        )
        group_id = core.group_elements(sketch, bsplines=[pasted_index])
        entry = core.group_members(sketch, group_id)
        assert entry["bsplines"] == [pasted_index], entry
        assert sketch.SolvedOK and sketch.DoF == 6, (sketch.DoF, sketch.SolverMessage)
        before = [tuple(float(c) for c in sketch.Points[index]) for index in pasted_poles]
        target = sketch.Points[pasted_poles[0]]
        shift_wanted = (12.0, 3.0, -4.0)
        core.set_point(
            sketch,
            pasted_poles[0],
            (
                float(target[0]) + shift_wanted[0],
                float(target[1]) + shift_wanted[1],
                float(target[2]) + shift_wanted[2],
            ),
        )
        after = [tuple(float(c) for c in sketch.Points[index]) for index in pasted_poles]
        shift = tuple(after[0][axis] - before[0][axis] for axis in range(3))
        assert all(
            abs(shift[axis] - shift_wanted[axis]) < 1e-6 for axis in range(3)
        ), shift
        assert all(
            abs(after[position][axis] - before[position][axis] - shift[axis])
            < 1e-6
            for position in range(len(pasted_poles))
            for axis in range(3)
        )
        shape = core.profile_shape(sketch)
        curve_types = [edge.Curve.TypeId for edge in shape.Edges]
        assert curve_types.count("Part::GeomBSplineCurve") == 2, curve_types

        # A construction B-spline leaves the shape; the other stays.
        count, state = core.toggle_construction(sketch, bsplines=[pasted_index])
        assert (count, state) == (1, True), (count, state)
        shape = core.profile_shape(sketch)
        assert [edge.Curve.TypeId for edge in shape.Edges].count(
            "Part::GeomBSplineCurve"
        ) == 1

        # Deleting the pasted curve removes its free poles too.
        before_points = len(sketch.Points)
        assert core.delete_elements(sketch, bspline_indices=[pasted_index]) == 2 + len(
            pasted_poles
        )  # the B-spline, its free poles and the group centre point
        assert len(core.bsplines(sketch)) == 1
        assert len(core.locked_points(sketch)) == len(poles)
        assert core.groups(sketch) == []
        assert len(sketch.Points) == before_points - len(pasted_poles) - 1

        # Deleting the imported curve cleans up its locked poles as well.
        assert core.delete_bspline(sketch, 0) is True
        assert core.bsplines(sketch) == []
        assert len(sketch.Points) == 0, len(sketch.Points)
        assert core.profile_shape(sketch).Edges == []
    finally:
        App.closeDocument(document.Name)


def test_panel_bspline_selects_copies_groups_toggles_and_deletes():
    """The panel picks, copies, groups, draws and deletes a real B-spline."""
    from freecad.Sketch3D import nodes as scene_nodes
    from freecad.Sketch3D import viewprovider
    import Part

    document = App.newDocument("panel_bspline_ui")
    sketch = core.create(document)
    spline = Part.BSplineCurve()
    spline.interpolate(
        [
            App.Vector(0, 0, 0),
            App.Vector(50, 40, 0),
            App.Vector(100, -20, 0),
            App.Vector(160, 30, 0),
        ]
    )
    core.import_external_geometry(sketch, [spline.toShape()])
    core.solve(sketch, recompute=True)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original_panel = taskpanel._open_panel
    taskpanel._open_panel = panel
    try:
        rows = [
            panel.element_list.item(row).text()
            for row in range(panel.element_list.count())
        ]
        assert "B-spline B1" in rows, rows
        panel._select(bsplines=[0])
        assert panel.selected_bsplines == [0]
        assert "1 B-spline(s)" in panel.selection_label.text(), panel.selection_label.text()
        label_rows = [
            panel.element_list.item(row).text()
            for row in range(panel.element_list.count())
            if panel.element_list.item(row).isSelected()
        ]
        assert label_rows == ["B-spline B1"], label_rows

        # Clicking the true curve away from a pole selects the B-spline.
        curve = core.bspline_curve_points(sketch, 0)
        pole_screens = [
            panel._to_screen(sketch.Points[index])
            for index in core.bspline_poles(sketch, 0)
        ]

        def clear_of_poles(screen):
            return min(
                math.hypot(screen[0] - pole[0], screen[1] - pole[1])
                for pole in pole_screens
                if pole is not None
            )

        candidates = [
            panel._to_screen(point)
            for point in curve
            if panel._to_screen(point) is not None
        ]
        screen = max(candidates, key=clear_of_poles)
        assert clear_of_poles(screen) > 2.0, clear_of_poles(screen)
        panel._click_select(screen)
        assert panel.selected_bsplines == [0], panel.selection_label.text()

        # The scene draws the curve and the highlight along its true shape.
        view_object = FakeViewObject(sketch)
        proxy = viewprovider.ViewProviderSketch(view_object)
        proxy.attach(view_object)
        try:
            proxy.set_editing(True)
            proxy.set_selection(bsplines=[0])
            proxy.refresh()
            colours = scene_colours(proxy.nodes.geometry_root)
            assert any(
                close_to(colour, scene_nodes.CONSTRAINED_COLOR)
                for colour in colours
            ), colours
            assert any(
                close_to(colour, scene_nodes.COLORS["highlight"])
                for colour in scene_colours(proxy.nodes.highlight_root)
            )
        finally:
            proxy.detach()

        # Ctrl+C then Ctrl+V makes a free B-spline; grouping it shows purple.
        panel._select(bsplines=[0])
        assert copy_key(panel) is True
        assert paste_key(panel) is True
        assert len(panel.selected_bsplines) == 1, panel.selected_bsplines
        pasted_index = panel.selected_bsplines[0]
        assert pasted_index == 1, pasted_index
        assert panel.selected_points, "the pasted poles are selected too"
        pasted_poles = core.bspline_poles(sketch, pasted_index)
        assert panel.group_selection() is True
        assert core.group_members(sketch, 1)["bsplines"] == [pasted_index]
        group_points = core.group_members(sketch, 1)["points"]
        extra = [point for point in group_points if point not in pasted_poles]
        assert len(extra) == 1, group_points
        assert set(group_points) == set(pasted_poles) | set(extra)
        assert core.construction(sketch, "Point")[extra[0]] is True
        assert sketch.SolvedOK and sketch.DoF == 6, (sketch.DoF, sketch.SolverMessage)
        rows = [
            panel.element_list.item(row).text()
            for row in range(panel.element_list.count())
        ]
        assert "B-spline B2 (Group 1)" in rows, rows
        view_object = FakeViewObject(sketch)
        proxy = viewprovider.ViewProviderSketch(view_object)
        proxy.attach(view_object)
        try:
            proxy.set_editing(True)
            proxy.refresh()
            colours = scene_colours(proxy.nodes.geometry_root)
            assert any(
                close_to(colour, scene_nodes.GROUP_COLOR) for colour in colours
            ), colours
        finally:
            proxy.detach()
        assert panel.ungroup_selection() is True
        assert core.groups(sketch) == []

        # Construction hides the pasted B-spline from the shape and the view.
        panel._select(bsplines=[pasted_index])
        panel._construction_clicked()
        assert core.construction(sketch, "BSpline") == [False, True]
        assert len(core.profile_shape(sketch).Edges) == 1
        panel._construction_clicked()
        assert core.construction(sketch, "BSpline") == [False, False]
        assert len(core.profile_shape(sketch).Edges) == 2

        # Delete removes the selected pasted curve; the imported stays.
        panel._select(bsplines=[pasted_index])
        panel._delete_key()
        assert len(core.bsplines(sketch)) == 1
        assert len(core.locked_points(sketch)) == 6
        rows = [
            panel.element_list.item(row).text()
            for row in range(panel.element_list.count())
        ]
        assert "B-spline B1" in rows and "B-spline B2" not in rows, rows
    finally:
        taskpanel._open_panel = original_panel
        panel.reject()
        App.closeDocument(document.Name)


def test_imported_bezier_is_a_real_bspline_and_locking_fixes_a_pasted_spline():
    """A Bezier becomes a B-spline; locking a pasted curve fixes all its poles."""
    import Part

    document = App.newDocument("panel_bezier_bspline_lock")
    try:
        sketch = core.create(document)
        bezier = Part.BezierCurve()
        bezier.setPoles(
            [
                App.Vector(0, 0, 0),
                App.Vector(5, 8, 0),
                App.Vector(10, -4, 0),
                App.Vector(15, 3, 0),
            ]
        )
        trimmed = Part.Edge(bezier, 0.2, 0.8)
        summary = core.import_external_geometry(sketch, [trimmed])
        assert summary["bsplines"] == 1 and summary["segments"] == 0, summary
        shape = core.profile_shape(sketch)
        assert len(shape.Edges) == 1, shape.Edges
        edge = shape.Edges[0]
        assert edge.Curve.TypeId == "Part::GeomBSplineCurve", edge.Curve.TypeId
        assert abs(edge.Length - trimmed.Length) < 1e-5, (edge.Length, trimmed.Length)
        poles = core.bspline_poles(sketch, 0)
        assert len(poles) == len(sketch.Points), (poles, len(sketch.Points))
        assert len(core.locked_points(sketch)) == len(poles)
        assert core.fixed_elements(sketch)[4] == {0}

        # Copy and paste gives free poles and changes the fixed-state key.
        before_key = core.mobility_key(sketch)
        snapshot = core.copy_elements(sketch, bsplines=[0])
        assert snapshot is not None
        pasted = core.paste_elements(sketch, snapshot)
        pasted_index = pasted["bsplines"][0]
        pasted_poles = core.bspline_poles(sketch, pasted_index)
        assert pasted_poles, pasted
        assert not (set(pasted_poles) & core.locked_points(sketch))
        assert core.mobility_key(sketch) != before_key
        assert core.fixed_elements(sketch)[4] == {0}

        rows = core.lock_rows(sketch, bspline_indices=[pasted_index])
        assert len(rows) == 1, rows
        assert rows[0]["type"] == "Lock", rows[0]
        assert rows[0]["refs"] == pasted_poles, rows[0]
        assert len(rows[0]["value"]) == 3 * len(pasted_poles), rows[0]
        for row in rows:
            core.add_constraint(sketch, row)
        report = core.solve(sketch, recompute=True)
        assert report["ok"] is True, report
        assert core.fixed_elements(sketch)[4] == {0, pasted_index}
        assert core.lock_rows(sketch, bspline_indices=[pasted_index]) == []
    finally:
        App.closeDocument(document.Name)


def test_panel_bspline_locks_all_poles_and_draws_green():
    """The Lock button fixes a free B-spline and the scene paints it green."""
    from freecad.Sketch3D import nodes as scene_nodes
    from freecad.Sketch3D import viewprovider
    import Part

    document = App.newDocument("panel_bspline_lock_ui")
    sketch = core.create(document)
    spline = Part.BSplineCurve()
    spline.interpolate(
        [
            App.Vector(0, 0, 0),
            App.Vector(50, 40, 0),
            App.Vector(100, -20, 0),
            App.Vector(160, 30, 0),
        ]
    )
    core.import_external_geometry(sketch, [spline.toShape()])
    core.solve(sketch, recompute=True)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original_panel = taskpanel._open_panel
    taskpanel._open_panel = panel
    try:
        panel._select(bsplines=[0])
        assert panel._copy_selection() is True
        assert panel._paste_selection() is True
        pasted_index = panel.selected_bsplines[0]
        pasted_poles = core.bspline_poles(sketch, pasted_index)
        panel._select(bsplines=[pasted_index])
        panel._apply_constraint("Lock")
        rows = core.constraints_of(sketch)
        assert len(rows) == 2 and all(row["type"] == "Lock" for row in rows), rows
        assert rows[0]["refs"] == core.bspline_poles(sketch, 0), rows[0]
        assert rows[1]["refs"] == pasted_poles, (rows[1], pasted_poles)
        assert sketch.SolvedOK and sketch.DoF == 0, (
            sketch.DoF,
            sketch.SolverMessage,
        )
        assert core.fixed_elements(sketch)[4] == {0, pasted_index}

        view_object = FakeViewObject(sketch)
        proxy = viewprovider.ViewProviderSketch(view_object)
        proxy.attach(view_object)
        try:
            proxy.set_editing(True)
            proxy.refresh()
            colours = scene_colours(proxy.nodes.geometry_root)
            assert any(
                close_to(colour, scene_nodes.CONSTRAINED_COLOR) for colour in colours
            ), colours
        finally:
            proxy.detach()

        # Pressing Lock again unlocks the pasted B-spline's poles; the imported
        # B-spline keeps its own Lock row.
        panel._select(bsplines=[pasted_index])
        panel._apply_constraint("Lock")
        rows = core.constraints_of(sketch)
        assert len(rows) == 1 and rows[0]["type"] == "Lock", rows
        assert rows[0]["refs"] == core.bspline_poles(sketch, 0), rows
        assert not (set(pasted_poles) & core.locked_points(sketch)), (
            core.locked_points(sketch)
        )
        assert "unlocked" in panel.status.text(), panel.status.text()
        assert core.fixed_elements(sketch)[4] == {0}
    finally:
        taskpanel._open_panel = original_panel
        panel.reject()
        App.closeDocument(document.Name)


def test_copied_imported_bsplines_group_together_and_move_as_one():
    """Several copied imported B-splines join one group and move together."""
    import Part

    document = App.newDocument("panel_copied_bspline_group")
    try:
        sketch = core.create(document)
        spline = Part.BSplineCurve()
        spline.interpolate(
            [
                App.Vector(0, 0, 0),
                App.Vector(5, 4, 0),
                App.Vector(10, -2, 0),
                App.Vector(16, 3, 0),
            ]
        )
        core.import_external_geometry(sketch, [spline.toShape()])
        core.solve(sketch, recompute=True)
        snapshot = core.copy_elements(sketch, bsplines=[0])
        assert snapshot is not None
        first = core.paste_elements(sketch, snapshot)
        second = core.paste_elements(sketch, snapshot)
        first_index = first["bsplines"][0]
        second_index = second["bsplines"][0]
        assert (first_index, second_index) == (1, 2), (first_index, second_index)
        copied_points = first["points"] + second["points"]
        assert not (set(copied_points) & core.locked_points(sketch))

        group_id = core.group_elements(
            sketch, bsplines=[first_index, second_index]
        )
        members = core.group_members(sketch, group_id)
        assert members["bsplines"] == [first_index, second_index], members
        centres = [point for point in members["points"] if point not in copied_points]
        assert len(centres) == 1, members
        assert set(members["points"]) == set(copied_points) | set(centres)
        assert core.construction(sketch, "Point")[centres[0]] is True
        assert sketch.SolvedOK and sketch.DoF == 6, (
            sketch.DoF,
            sketch.SolverMessage,
        )

        all_poles = core.bspline_poles(sketch, first_index) + core.bspline_poles(
            sketch, second_index
        )
        before = {
            index: tuple(float(c) for c in sketch.Points[index])
            for index in all_poles
        }
        target = sketch.Points[all_poles[0]]
        shift = (12.0, 3.0, -4.0)
        core.set_point(
            sketch,
            all_poles[0],
            (
                float(target[0]) + shift[0],
                float(target[1]) + shift[1],
                float(target[2]) + shift[2],
            ),
        )
        for index in all_poles:
            after = tuple(float(c) for c in sketch.Points[index])
            for axis in range(3):
                assert abs(after[axis] - before[index][axis] - shift[axis]) < 1e-6, (
                    index,
                    after,
                    before[index],
                )
        shape = core.profile_shape(sketch)
        types = [edge.Curve.TypeId for edge in shape.Edges]
        assert types.count("Part::GeomBSplineCurve") == 3, types
    finally:
        App.closeDocument(document.Name)


def test_create_silhouette_projects_overlaps_holes_and_separate_features():
    """Overlaps merge; separate features stay as separate silhouettes."""
    import Part

    view = App.Vector(0, 0, -1)
    first = Part.makeBox(10, 10, 10)
    second = Part.makeBox(10, 10, 10, App.Vector(5, 0, 0))
    result = core.compute_silhouette([first, second], view)
    assert len(result["loops"]) == 1, result["loops"]
    loop = result["loops"][0]
    assert loop["kind"] == "outer", loop
    assert loop["label"] == "Outline 1", loop
    assert loop["silhouette"] == 1, loop
    assert abs(result["area"] - 150.0) < 1e-4, result["area"]
    assert loop["edges"] == 4 and len(loop["pieces"]) == 4, loop
    points = loop["polyline"]
    assert len(points) >= 4, points
    assert max(abs(float(point[2]) - 5.0) for point in points) < 1e-6, points
    assert math.dist(points[0], points[-1]) < 1e-6, points
    assert tuple(round(float(c), 6) for c in result["normal"]) == (0.0, 0.0, -1.0)

    far = Part.makeBox(10, 10, 10, App.Vector(30, 0, 0))
    separate = core.compute_silhouette([first, far], view)
    assert len(separate["loops"]) == 2, separate["loops"]
    assert [item["kind"] for item in separate["loops"]] == ["outer", "outer"]
    assert sorted(item["label"] for item in separate["loops"]) == [
        "Outline 1",
        "Outline 2",
    ]
    assert sorted(item["silhouette"] for item in separate["loops"]) == [1, 2]
    assert abs(separate["area"] - 200.0) < 1e-4, separate["area"]
    for item in separate["loops"]:
        assert item["edges"] == 4 and len(item["pieces"]) == 4, item
        assert all(
            abs(float(point[2]) - 5.0) < 1e-6 for point in item["polyline"]
        ), item["polyline"]

    ring = Part.Face(Part.Wire([Part.makeCircle(10)])).cut(
        Part.Face(Part.Wire([Part.makeCircle(4)]))
    )
    ring_result = core.compute_silhouette([ring], view)
    assert [item["kind"] for item in ring_result["loops"]] == [
        "outer",
        "hole",
    ], ring_result["loops"]
    assert [item["label"] for item in ring_result["loops"]] == [
        "Outline 1",
        "Hole 1",
    ], ring_result["loops"]
    assert [item["silhouette"] for item in ring_result["loops"]] == [1, 1]
    expected = math.pi * 100.0 - math.pi * 16.0
    assert abs(ring_result["area"] - expected) < 1e-2, ring_result["area"]

    box = Part.makeBox(4, 4, 4, App.Vector(30, 0, 0))
    mixed = core.compute_silhouette([ring, box], view)
    kinds = [item["kind"] for item in mixed["loops"]]
    assert kinds.count("outer") == 2 and kinds.count("hole") == 1, mixed["loops"]
    outlines = [item for item in mixed["loops"] if item["kind"] == "outer"]
    holes = [item for item in mixed["loops"] if item["kind"] == "hole"]
    assert {item["silhouette"] for item in outlines} == {1, 2}, outlines
    assert holes[0]["silhouette"] in {item["silhouette"] for item in outlines}, holes
    assert abs(
        mixed["area"] - (math.pi * 100.0 - math.pi * 16.0 + 16.0)
    ) < 1e-2, mixed["area"]

    torus = Part.makeTorus(10, 3)
    side = core.compute_silhouette([torus], App.Vector(0, 1, 0))
    assert len(side["loops"]) == 1 and side["loops"][0]["kind"] == "outer"
    assert abs(side["area"] - (120.0 + 9.0 * math.pi)) < 0.1, side["area"]


def test_create_silhouette_projects_flat_far_and_assembly_parts():
    """Flat faces stay their true size; far parts and assemblies project."""
    import Part

    view = App.Vector(0, 0, -1)
    flat = Part.makeBox(10, 10, 4, App.Vector(-25, 5, 0))
    flat_result = core.compute_silhouette([flat], view)
    assert len(flat_result["loops"]) == 1, flat_result["loops"]
    assert flat_result["loops"][0]["edges"] == 4, flat_result["loops"]
    assert abs(flat_result["area"] - 100.0) < 1e-4, flat_result["area"]

    for position in ((0, 130, 0), (500, 300, 1000), (-800, -600, 250)):
        far = Part.makeBox(5, 5, 5, App.Vector(*position))
        far_result = core.compute_silhouette([far], view)
        assert len(far_result["loops"]) == 1, far_result["loops"]
        assert far_result["loops"][0]["edges"] == 4, far_result["loops"]
        assert abs(far_result["area"] - 25.0) < 1e-4, far_result["area"]
        points = far_result["loops"][0]["polyline"]
        xs = [float(point[0]) for point in points]
        ys = [float(point[1]) for point in points]
        zs = [float(point[2]) for point in points]
        assert abs(min(xs) - position[0]) < 1e-4, (position, xs)
        assert abs(max(xs) - position[0] - 5.0) < 1e-4, (position, xs)
        assert abs(min(ys) - position[1]) < 1e-4, (position, ys)
        assert abs(max(ys) - position[1] - 5.0) < 1e-4, (position, ys)
        assert all(abs(z - position[2] - 2.5) < 1e-4 for z in zs), (position, zs)

    edge_on = Part.makePlane(10, 10, App.Vector(0, 0, 0), App.Vector(0, 1, 0))
    try:
        core.compute_silhouette([edge_on], view)
        raise AssertionError("an edge-on face must have no visible area")
    except ValueError as error:
        assert "no visible area" in str(error), error

    document = App.newDocument("silhouette_planar_assembly")
    try:
        body = document.addObject("PartDesign::Body", "Body")
        profile = body.newObject("Sketcher::SketchObject", "Profile")
        profile.AttachmentSupport = [(document.getObject("XY_Plane"), "")]
        profile.MapMode = "FlatFace"
        corners = ((-5, -5), (5, -5), (5, 5), (-5, 5))
        for index, corner in enumerate(corners):
            start = corner
            end = corners[(index + 1) % len(corners)]
            profile.addGeometry(
                Part.LineSegment(
                    App.Vector(start[0], start[1], 0),
                    App.Vector(end[0], end[1], 0),
                )
            )
        pad = body.newObject("PartDesign::Pad", "Pad")
        pad.Profile = profile
        pad.Length = 4

        source = document.addObject("Part::Box", "SourceBox")
        source.Length = 10
        source.Width = 10
        source.Height = 10
        source.Placement.Base = App.Vector(-100, -100, 0)

        assembly = document.addObject("Assembly::AssemblyObject", "Assembly")
        body_link = assembly.newObject("App::Link", "BodyLink")
        body_link.LinkedObject = body
        body_link.Placement.Base = App.Vector(-20, 10, 0)
        box_link = assembly.newObject("App::Link", "BoxLink")
        box_link.LinkedObject = source
        box_link.Placement.Base = App.Vector(20, 0, 0)
        loose = assembly.newObject("Part::Box", "Box")
        loose.Length = 5
        loose.Width = 5
        loose.Height = 5
        loose.Placement.Base = App.Vector(0, 30, 0)
        document.recompute()

        result = core.compute_silhouette([assembly.Shape], view)
        assert len(result["loops"]) == 3, result["loops"]
        assert abs(result["area"] - 225.0) < 1e-3, result["area"]

        for path, expected_area in (
            ("BodyLink.", 100.0),
            ("BodyLink.Face6", 100.0),
            ("BoxLink.", 100.0),
            ("Box.", 25.0),
        ):
            sub_shape = assembly.getSubObject(path)
            assert sub_shape is not None, path
            sub_result = core.compute_silhouette([sub_shape], view)
            assert len(sub_result["loops"]) == 1, (path, sub_result["loops"])
            assert abs(sub_result["area"] - expected_area) < 1e-3, (
                path,
                sub_result["area"],
            )

        assembly.Placement.Base = App.Vector(500, 300, 100)
        document.recompute()
        far_result = core.compute_silhouette([assembly.Shape], view)
        assert len(far_result["loops"]) == 3, far_result["loops"]
        assert abs(far_result["area"] - 225.0) < 1e-3, far_result["area"]
        for axis, delta in enumerate((500.0, 300.0, 100.0)):
            assert abs(
                far_result["center"][axis] - result["center"][axis] - delta
            ) < 1e-3, (axis, far_result["center"], result["center"])

        sketch = core.create(document)
        panel = taskpanel.SketchTaskPanel(sketch)
        paths = ["BodyLink.", "BoxLink.", "Box."]
        entries = [
            types.SimpleNamespace(
                Object=assembly, SubElementNames=[], SubObjects=[]
            ),
        ]
        original_gui = taskpanel.FreeCADGui
        try:
            taskpanel.FreeCADGui = types.SimpleNamespace(
                Selection=types.SimpleNamespace(
                    getSelectionEx=lambda: entries
                )
            )
            shapes, skipped, invalid = panel._silhouette_shapes_from_selection()
            assert skipped == 0 and invalid == 0, (skipped, invalid)
            assert len(shapes) == 1 and shapes[0].ShapeType == "Compound"
            selected_result = core.compute_silhouette(shapes, view)
            assert len(selected_result["loops"]) == 3, selected_result["loops"]
            assert abs(selected_result["area"] - 225.0) < 1e-3

            entries = [
                types.SimpleNamespace(
                    Object=assembly,
                    SubElementNames=paths,
                    SubObjects=[
                        assembly.getSubObject(path) for path in paths
                    ],
                )
            ]
            shapes, skipped, invalid = panel._silhouette_shapes_from_selection()
            assert skipped == 0 and invalid == 0, (skipped, invalid)
            assert len(shapes) == 3, shapes
            selected_result = core.compute_silhouette(shapes, view)
            assert len(selected_result["loops"]) == 3, selected_result["loops"]
            assert abs(selected_result["area"] - 225.0) < 1e-3

            entries = [
                types.SimpleNamespace(
                    Object=assembly,
                    SubElementNames=["BodyLink.Face6"],
                    SubObjects=[assembly.getSubObject("BodyLink.Face6")],
                )
            ]
            shapes, skipped, invalid = panel._silhouette_shapes_from_selection()
            assert skipped == 0 and invalid == 0, (skipped, invalid)
            face_result = core.compute_silhouette(shapes, view)
            assert len(face_result["loops"]) == 1, face_result["loops"]
            assert abs(face_result["area"] - 100.0) < 1e-3
        finally:
            taskpanel.FreeCADGui = original_gui
    finally:
        App.closeDocument(document.Name)


def test_create_silhouette_projects_far_curved_parts_and_components():
    """Curved solids, faces and assembly parts project when far from the origin."""
    import Part

    view_z = App.Vector(0, 0, -1)
    view_y = App.Vector(0, 1, 0)
    view_x = App.Vector(1, 0, 0)
    offset = App.Vector(500, 300, 1000)

    cylinder = Part.makeCylinder(10, 20).translated(offset)
    top_result = core.compute_silhouette([cylinder], view_z)
    assert len(top_result["loops"]) == 1, top_result["loops"]
    assert top_result["loops"][0]["kind"] == "outer"
    assert abs(top_result["area"] - math.pi * 100.0) < 0.1, top_result["area"]
    assert all(
        abs(actual - wanted) < 1e-4
        for actual, wanted in zip(top_result["center"], (500, 300, 1010))
    ), top_result["center"]

    torus = Part.makeTorus(10, 3).translated(offset)
    side_result = core.compute_silhouette([torus], view_y)
    assert len(side_result["loops"]) == 1, side_result["loops"]
    assert side_result["loops"][0]["kind"] == "outer"
    assert abs(side_result["area"] - (120.0 + 9.0 * math.pi)) < 0.1, side_result["area"]
    assert all(
        abs(actual - wanted) < 1e-4
        for actual, wanted in zip(side_result["center"], (500, 300, 1000))
    ), side_result["center"]
    for point in side_result["loops"][0]["polyline"]:
        assert abs(float(point[1]) - 300.0) < 1e-4, point
        assert abs(float(point[0]) - 500.0) <= 13.1, point
        assert abs(float(point[2]) - 1000.0) <= 3.1, point

    side_face = next(
        face
        for face in cylinder.Faces
        if str(face.Surface.TypeId) == "Part::GeomCylinder"
    )
    face_result = core.compute_silhouette([side_face], view_x)
    assert len(face_result["loops"]) == 1, face_result["loops"]
    assert abs(face_result["area"] - 400.0) < 0.5, face_result["area"]
    assert all(
        abs(actual - wanted) < 1e-4
        for actual, wanted in zip(face_result["center"], (500, 300, 1010))
    ), face_result["center"]

    document = App.newDocument("silhouette_curved_far_assembly")
    try:
        source_cylinder = document.addObject("Part::Cylinder", "SourceCylinder")
        source_cylinder.Radius = 10
        source_cylinder.Height = 20
        source_torus = document.addObject("Part::Torus", "SourceTorus")
        source_torus.Radius1 = 10
        source_torus.Radius2 = 3
        document.recompute()

        assembly = document.addObject("Assembly::AssemblyObject", "Assembly")
        cylinder_link = assembly.newObject("App::Link", "CylinderLink")
        cylinder_link.LinkedObject = source_cylinder
        cylinder_link.Placement.Base = App.Vector(0, 0, 0)
        torus_link = assembly.newObject("App::Link", "TorusLink")
        torus_link.LinkedObject = source_torus
        torus_link.Placement.Base = App.Vector(40, 0, 0)
        document.recompute()

        expected_area = math.pi * 100.0 + math.pi * (169.0 - 49.0)
        near_result = core.compute_silhouette([assembly.Shape], view_z)
        assert len(near_result["loops"]) == 3, near_result["loops"]
        kinds = [loop["kind"] for loop in near_result["loops"]]
        assert kinds.count("outer") == 2 and kinds.count("hole") == 1, kinds
        assert abs(near_result["area"] - expected_area) < 1.5, near_result["area"]

        assembly.Placement.Base = offset
        document.recompute()
        whole_result = core.compute_silhouette([assembly.Shape], view_z)
        assert len(whole_result["loops"]) == 3, whole_result["loops"]
        kinds = [loop["kind"] for loop in whole_result["loops"]]
        assert kinds.count("outer") == 2 and kinds.count("hole") == 1, kinds
        assert abs(whole_result["area"] - expected_area) < 1.5, whole_result["area"]
        for axis, delta in enumerate(offset):
            assert abs(
                whole_result["center"][axis]
                - near_result["center"][axis]
                - delta
            ) < 1e-3, (axis, whole_result["center"], near_result["center"])

        cylinder_shape = assembly.getSubObject("CylinderLink.")
        cylinder_result = core.compute_silhouette([cylinder_shape], view_z)
        assert len(cylinder_result["loops"]) == 1, cylinder_result["loops"]
        assert abs(cylinder_result["area"] - math.pi * 100.0) < 0.1
        assert all(
            abs(actual - wanted) < 1e-4
            for actual, wanted in zip(cylinder_result["center"], (500, 300, 1010))
        ), cylinder_result["center"]

        torus_shape = assembly.getSubObject("TorusLink.")
        torus_result = core.compute_silhouette([torus_shape], view_y)
        assert len(torus_result["loops"]) == 1, torus_result["loops"]
        assert abs(torus_result["area"] - (120.0 + 9.0 * math.pi)) < 0.1, torus_result["area"]
        assert all(
            abs(actual - wanted) < 1e-4
            for actual, wanted in zip(torus_result["center"], (540, 300, 1000))
        ), torus_result["center"]

        side_index = next(
            index
            for index, face in enumerate(source_cylinder.Shape.Faces, start=1)
            if str(face.Surface.TypeId) == "Part::GeomCylinder"
        )
        curved_face = assembly.getSubObject(
            "CylinderLink.Face{}".format(side_index)
        )
        curved_result = core.compute_silhouette([curved_face], view_x)
        assert len(curved_result["loops"]) == 1, curved_result["loops"]
        assert abs(curved_result["area"] - 400.0) < 0.5, curved_result["area"]

        sketch = core.create(document)
        panel = taskpanel.SketchTaskPanel(sketch)
        paths = ["CylinderLink.", "TorusLink."]
        entries = [
            types.SimpleNamespace(
                Object=assembly,
                SubElementNames=paths,
                SubObjects=[assembly.getSubObject(path) for path in paths],
            )
        ]
        original_gui = taskpanel.FreeCADGui
        try:
            taskpanel.FreeCADGui = types.SimpleNamespace(
                Selection=types.SimpleNamespace(
                    getSelectionEx=lambda: entries
                )
            )
            shapes, skipped, invalid = panel._silhouette_shapes_from_selection()
            assert skipped == 0 and invalid == 0, (skipped, invalid)
            assert len(shapes) == 2, shapes
            selected_result = core.compute_silhouette(shapes, view_z)
            assert len(selected_result["loops"]) == 3, selected_result["loops"]
            assert abs(selected_result["area"] - expected_area) < 1.5, (
                selected_result["area"]
            )
        finally:
            taskpanel.FreeCADGui = original_gui
    finally:
        App.closeDocument(document.Name)


def test_add_silhouette_loops_adds_free_geometry_at_center_depth():
    """Accepted loops join one free, editable rigid group on the view plane."""
    import Part

    document = App.newDocument("silhouette_add")
    try:
        sketch = core.create(document)
        block = core.compute_silhouette(
            [Part.makeBox(10, 6, 4)], App.Vector(0, 0, -1)
        )
        summary = core.add_silhouette_loops(sketch, block["loops"])
        assert summary["points"] == 4 and summary["segments"] == 4, summary
        assert summary["group"] == 1, summary
        assert len(core.segments(sketch)) == 4, core.segments(sketch)
        assert all(
            abs(float(point[2]) - 2.0) < 1e-6 for point in sketch.Points
        ), [tuple(point) for point in sketch.Points]
        assert not core.locked_points(sketch)
        group = core.group_members(sketch, 1)
        assert group is not None, core.groups(sketch)
        assert set(group["points"]) == {0, 1, 2, 3, 4}, group
        assert group["segments"] == [0, 1, 2, 3], group
        assert core.construction(sketch, "Point")[4] is True
        assert all(abs(float(c) - wanted) < 1e-6 for c, wanted in zip(sketch.Points[4], (5, 3, 2)))
        assert core.point_group(sketch, 4) == 1

        torus = Part.makeTorus(10, 3)
        torus.translate(App.Vector(0, 0, 5))
        data = core.compute_silhouette([torus], App.Vector(0, 0, -1))
        outer = [loop for loop in data["loops"] if loop["kind"] == "outer"]
        hole = [loop for loop in data["loops"] if loop["kind"] == "hole"]
        assert len(outer) == 1 and len(hole) == 1, data["loops"]
        after_block = len(sketch.Points)
        summary = core.add_silhouette_loops(sketch, outer + hole)
        assert summary["circles"] == 1 and summary["bsplines"] == 1, summary
        assert summary["group"] == 2, summary
        assert all(
            abs(float(point[2]) - 5.0) < 1e-6
            for point in sketch.Points[after_block:]
        ), [tuple(point) for point in sketch.Points[after_block:]]
        assert not core.locked_points(sketch)
        group = core.group_members(sketch, 2)
        assert group is not None, core.groups(sketch)
        assert group["circles"] == [0] and group["bsplines"] == [0], group
        assert set(group["points"]) == set(
            range(after_block, len(sketch.Points))
        ), group
        core.solve(sketch, recompute=True)
        assert sketch.Shape.Edges
    finally:
        App.closeDocument(document.Name)


def test_create_silhouette_panel_keeps_or_rejects_each_hole():
    """Selecting a torus and pressing the command previews and finalizes a hole."""
    import Part
    from freecad.Sketch3D import commands

    document = App.newDocument("silhouette_panel_hole")
    sketch = core.create(document)
    torus = document.addObject("Part::Feature", "Torus")
    shape = Part.makeTorus(10, 3)
    shape.translate(App.Vector(0, 0, 5))
    torus.Shape = shape
    document.recompute()

    panel = taskpanel.SketchTaskPanel(sketch)
    previews = []
    proxy = types.SimpleNamespace(
        set_selection=lambda *args, **kwargs: None,
        set_preview_silhouette=lambda loops=None: previews.append(loops),
        refresh=lambda: None,
    )
    panel._view_proxy = lambda: proxy
    original_panel = taskpanel._open_panel
    panel.open()
    taskpanel._open_panel = panel
    selection = _GUI.Selection
    old_selection_ex = selection.getSelectionEx
    had_clear = hasattr(selection, "clearSelection")
    old_clear = getattr(selection, "clearSelection", None)
    cleared = []
    try:
        selection.clearSelection = lambda: cleared.append(True)
        selection.getSelectionEx = lambda: [
            types.SimpleNamespace(
                Object=torus, SubElementNames=[], SubObjects=[]
            )
        ]
        command = _GUI._commands[commands.SILHOUETTE_COMMAND]
        assert command.IsActive() is True
        command.Activated(True)
        assert panel.tool == "silhouette", panel.tool
        assert panel._silhouette_data is not None
        dialog = panel.silhouette_dialog
        assert isinstance(dialog, QtWidgets.QDialog)
        assert dialog.isWindow(), "the review must float, not sit in the panel"
        assert not dialog.isModal(), "the 3D view stays usable during review"
        assert dialog.parentWidget() is panel.form
        assert panel.form.layout().indexOf(dialog) == -1
        assert not dialog.isHidden(), "the review dialog must appear"
        loops = panel._silhouette_data["loops"]
        assert [loop["kind"] for loop in loops] == ["outer", "hole"], loops
        assert [loop["silhouette"] for loop in loops] == [1, 1], loops
        assert panel.silhouette_dialog.loop_list.count() == 2, panel.silhouette_dialog.loop_list.count()
        assert not panel.silhouette_dialog.isHidden()
        assert panel.silhouette_dialog.finalize_button.isEnabled()
        assert previews and previews[-1] and len(previews[-1]) == 2
        assert all(entry[1] for entry in previews[-1])

        outline_row = next(
            row
            for row in range(panel.silhouette_dialog.loop_list.count())
            if "Outline" in panel.silhouette_dialog.loop_list.item(row).text()
        )
        panel.silhouette_dialog.loop_list.item(outline_row).setCheckState(
            taskpanel._UNCHECKED_STATE
        )
        assert panel._silhouette_accepted == [False, False], panel._silhouette_accepted
        assert not panel.silhouette_dialog.finalize_button.isEnabled()
        assert not previews[-1][0][1] and not previews[-1][1][1], previews[-1]
        panel.silhouette_dialog.loop_list.item(outline_row).setCheckState(
            taskpanel._CHECKED_STATE
        )
        assert panel._silhouette_accepted == [True, True], panel._silhouette_accepted
        assert panel.silhouette_dialog.finalize_button.isEnabled()

        hole_row = next(
            row
            for row in range(panel.silhouette_dialog.loop_list.count())
            if "Hole" in panel.silhouette_dialog.loop_list.item(row).text()
        )
        panel.silhouette_dialog.loop_list.item(hole_row).setCheckState(
            taskpanel._UNCHECKED_STATE
        )
        assert panel._silhouette_accepted == [True, False], panel._silhouette_accepted
        assert previews[-1][1][1] is False, previews[-1]
        assert previews[-1][0][1] is True, previews[-1]
        assert panel.silhouette_dialog.finalize_button.isEnabled()

        panel.silhouette_dialog.finalize_button.click()
        assert panel.tool is None, panel.tool
        assert panel._silhouette_data is None
        assert panel.silhouette_dialog.isHidden()
        assert previews[-1] is None, previews
        assert len(core.circles(sketch)) == 1, core.circles(sketch)
        assert len(core.bsplines(sketch)) == 0, core.bsplines(sketch)
        assert sketch.Points
        assert all(
            abs(float(point[2]) - 5.0) < 1e-5 for point in sketch.Points
        ), [tuple(point) for point in sketch.Points]
        assert not core.locked_points(sketch)
        group = core.group_members(sketch, 1)
        assert group is not None, core.groups(sketch)
        assert group["circles"] == [0], group
        assert set(group["points"]) == set(range(len(sketch.Points))), group
        assert "Silhouette finalized" in panel.status.text(), panel.status.text()
        assert "Group 1" in panel.status.text(), panel.status.text()
        assert cleared, "the source selection is cleared after finalization"

        # Closing the floating dialog cancels a new preview.
        selection.getSelectionEx = lambda: [
            types.SimpleNamespace(Object=torus, SubElementNames=[], SubObjects=[])
        ]
        command.Activated(True)
        assert panel.tool == "silhouette", panel.tool
        assert panel._silhouette_data is not None
        assert not dialog.isHidden()
        dialog.reject()
        assert panel.tool is None, panel.tool
        assert panel._silhouette_data is None
        assert dialog.isHidden()
        assert "cancelled" in panel.status.text().lower(), panel.status.text()
    finally:
        selection.getSelectionEx = old_selection_ex
        if had_clear:
            selection.clearSelection = old_clear
        else:
            try:
                delattr(selection, "clearSelection")
            except AttributeError:
                pass
        taskpanel._open_panel = original_panel
        panel.reject()
        App.closeDocument(document.Name)


def test_create_silhouette_tool_first_tracks_separate_silhouettes_and_clicks():
    """Tool-first mode removes each separate silhouette by click and groups all."""
    import Part
    from freecad.Sketch3D import commands

    document = App.newDocument("silhouette_panel_wait")
    sketch = core.create(document)
    first = Part.makeBox(10, 10, 10)
    second = Part.makeBox(10, 10, 10, App.Vector(5, 0, 0))
    far = Part.makeBox(10, 10, 10, App.Vector(30, 0, 0))
    objects = []
    for name, shape in (("First", first), ("Second", second), ("Far", far)):
        feature = document.addObject("Part::Feature", name)
        feature.Shape = shape
        objects.append(feature)
    document.recompute()
    first_obj, second_obj, far_obj = objects

    panel = taskpanel.SketchTaskPanel(sketch)
    previews = []
    proxy = types.SimpleNamespace(
        set_selection=lambda *args, **kwargs: None,
        set_preview_silhouette=lambda loops=None: previews.append(loops),
        refresh=lambda: None,
    )
    panel._view_proxy = lambda: proxy
    original_panel = taskpanel._open_panel
    panel.open()
    taskpanel._open_panel = panel
    selection = _GUI.Selection
    old_selection_ex = selection.getSelectionEx
    had_clear = hasattr(selection, "clearSelection")
    old_clear = getattr(selection, "clearSelection", None)
    cleared = []
    try:
        selection.clearSelection = lambda: cleared.append(True)
        selection.getSelectionEx = lambda: []
        command = _GUI._commands[commands.SILHOUETTE_COMMAND]
        command.Activated(True)
        assert panel.tool == "silhouette", panel.tool
        assert panel._silhouette_data is None
        assert panel.silhouette_dialog.isHidden()
        assert panel.silhouette_dialog.isWindow()

        selection.getSelectionEx = lambda: [
            types.SimpleNamespace(Object=first_obj, SubElementNames=[], SubObjects=[]),
            types.SimpleNamespace(Object=far_obj, SubElementNames=[], SubObjects=[]),
        ]
        panel._silhouette_selection_changed()
        assert panel.tool == "silhouette", panel.tool
        assert panel._silhouette_data is not None
        loops = panel._silhouette_data["loops"]
        assert len(loops) == 2, loops
        assert [loop["kind"] for loop in loops] == ["outer", "outer"], loops
        assert all(
            abs(float(point[2]) - 5.0) < 1e-6
            for loop in loops
            for point in loop["polyline"]
        ), loops
        assert panel.silhouette_dialog.loop_list.count() == 2, panel.silhouette_dialog.loop_list.count()
        assert previews[-1] and len(previews[-1]) == 2

        corner = loops[0]["polyline"][0]
        hit = panel._silhouette_loop_at(screen_of(corner))
        assert hit == 0, (hit, corner)
        panel._on_mouse(FakeInfo(screen_of(corner), state="DOWN"))
        panel._on_mouse(FakeInfo(screen_of(corner), state="UP"))
        assert panel._silhouette_accepted == [False, True], panel._silhouette_accepted
        assert not previews[-1][0][1] and previews[-1][1][1], previews[-1]
        assert panel.silhouette_dialog.finalize_button.isEnabled()

        corner = loops[1]["polyline"][0]
        hit = panel._silhouette_loop_at(screen_of(corner))
        assert hit == 1, (hit, corner)
        panel._on_mouse(FakeInfo(screen_of(corner), state="DOWN"))
        panel._on_mouse(FakeInfo(screen_of(corner), state="UP"))
        assert panel._silhouette_accepted == [False, False], panel._silhouette_accepted
        assert not previews[-1][0][1] and not previews[-1][1][1], previews[-1]
        assert not panel.silhouette_dialog.finalize_button.isEnabled()
        panel._set_silhouette_accepted(0, True)
        panel._set_silhouette_accepted(1, True)
        assert panel._silhouette_accepted == [True, True], panel._silhouette_accepted
        assert panel.silhouette_dialog.finalize_button.isEnabled()

        panel._finalize_silhouette()
        assert panel.tool is None, panel.tool
        assert panel.silhouette_dialog.isHidden()
        assert previews[-1] is None, previews
        assert len(core.segments(sketch)) == 8, core.segments(sketch)
        assert len(sketch.Points) == 9, len(sketch.Points)
        assert all(
            abs(float(point[2]) - 5.0) < 1e-6 for point in sketch.Points
        ), [tuple(point) for point in sketch.Points]
        assert len(core.groups(sketch)) == 1, core.groups(sketch)
        group = core.group_members(sketch, 1)
        assert group is not None, core.groups(sketch)
        assert group["segments"] == list(range(8)), group
        assert set(group["points"]) == set(range(9)), group
        assert core.construction(sketch, "Point")[8] is True
        assert "Silhouette finalized" in panel.status.text(), panel.status.text()
        assert "2 loops" in panel.status.text(), panel.status.text()
        assert "Group 1" in panel.status.text(), panel.status.text()
    finally:
        selection.getSelectionEx = old_selection_ex
        if had_clear:
            selection.clearSelection = old_clear
        else:
            try:
                delattr(selection, "clearSelection")
            except AttributeError:
                pass
        taskpanel._open_panel = original_panel
        panel.reject()
        App.closeDocument(document.Name)


def test_a_group_drag_follows_the_cursor_along_its_constraints():
    """One drag turns a partly constrained group to the closest allowed pose."""
    # A ring group with one point locked: a drag on another point must turn
    # the whole ring about the lock, not move it only a fraction of the way.
    document = App.newDocument("panel_group_drag_lock")
    sketch = core.create(document)
    points = []
    for index in range(8):
        angle = 2.0 * math.pi * index / 8
        points.append(core.add_point(sketch, (20 * math.cos(angle), 20 * math.sin(angle), 0)))
    for index in range(8):
        core.add_segment(sketch, points[index], points[(index + 1) % 8])
    core.group_elements(sketch, points=points)
    start = tuple(float(value) for value in sketch.Points[points[0]])
    core.add_constraint(
        sketch, {"type": "Lock", "refs": [points[0]], "value": list(start)}
    )
    core.solve(sketch, recompute=True)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        before = [tuple(float(value) for value in point) for point in sketch.Points]
        drag(panel, (0, 20, 0), (15, 30, 0))
        after = [tuple(float(value) for value in point) for point in sketch.Points]
        assert sketch.SolvedOK, sketch.SolverMessage
        assert math.dist(before[points[0]], after[points[0]]) < 1e-6
        assert math.dist(before[points[2]], after[points[2]]) > 16.0, after[points[2]]
        for first in points:
            for second in points:
                assert abs(
                    math.dist(before[first], before[second])
                    - math.dist(after[first], after[second])
                ) < 1e-5
    finally:
        panel.reject()
        App.closeDocument(document.Name)

    # A Distance constraint on one point of a group still lets a dragged
    # member reach the cursor.
    document = App.newDocument("panel_group_drag_distance")
    sketch = core.create(document)
    points = []
    for index in range(8):
        angle = 2.0 * math.pi * index / 8
        points.append(core.add_point(sketch, (20 * math.cos(angle), 20 * math.sin(angle), 0)))
    for index in range(8):
        core.add_segment(sketch, points[index], points[(index + 1) % 8])
    core.group_elements(sketch, points=points)
    core.add_constraint(
        sketch, {"type": "Distance", "refs": [points[0], -1], "value": 20.0}
    )
    core.solve(sketch, recompute=True)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        drag(panel, (0, 20, 0), (15, 30, 0))
        final = tuple(float(value) for value in sketch.Points[points[2]])
        assert sketch.SolvedOK, sketch.SolverMessage
        assert math.dist(final, (15, 30, 0)) < 1e-4, final
        first = tuple(float(value) for value in sketch.Points[points[0]])
        assert abs(math.dist(first, (0, 0, 0)) - 20.0) < 1e-6, first
    finally:
        panel.reject()
        App.closeDocument(document.Name)

    # A two-point line group has no member points to reduce away; its drag
    # must still turn about the locked end and keep its length.
    document = App.newDocument("panel_group_drag_line")
    sketch = core.create(document)
    first_point = core.add_point(sketch, (-5, 0, 0))
    second_point = core.add_point(sketch, (5, 0, 0))
    core.add_segment(sketch, first_point, second_point)
    core.group_elements(sketch, points=[first_point, second_point])
    core.add_constraint(
        sketch,
        {"type": "Lock", "refs": [first_point], "value": [-5.0, 0.0, 0.0]},
    )
    core.solve(sketch, recompute=True)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    try:
        before = [tuple(float(value) for value in point) for point in sketch.Points]
        drag(panel, (5, 0, 0), (2, 7, 0))
        after = [tuple(float(value) for value in point) for point in sketch.Points]
        assert sketch.SolvedOK, sketch.SolverMessage
        assert math.dist(before[second_point], after[second_point]) > 6.5
        assert abs(
            math.dist(after[first_point], after[second_point]) - 10.0
        ) < 1e-5
        assert math.dist(before[first_point], after[first_point]) < 1e-6
    finally:
        panel.reject()
        App.closeDocument(document.Name)


def test_an_open_sketch_and_its_shape_cannot_be_deleted():
    """The tree cannot delete an open sketch, its mirror or its sub-elements."""
    from freecad.Sketch3D import viewprovider

    document = App.newDocument("panel_delete_open_sketch")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_segment(sketch, 0, 1)
    document.recompute()
    carrier = core.shape_carrier(sketch)
    assert carrier is not None

    view_object = FakeViewObject(sketch)
    proxy = viewprovider.ViewProviderSketch(view_object)
    proxy.attach(view_object)
    panel = taskpanel.SketchTaskPanel(sketch)
    previous = taskpanel._open_panel
    panel.open()
    taskpanel._open_panel = panel
    try:
        assert proxy.onDelete(view_object, []) is False
        assert "Close the sketch" in panel.status.text(), panel.status.text()
        assert proxy.onDelete(view_object, ["Edge1"]) is False
        assert proxy.canDelete(carrier) is False
        assert proxy.canDelete(sketch) is False
        assert sketch in document.Objects
        assert carrier in document.Objects
        assert core.shape_carrier(sketch) is carrier

        # A click that selects a sub-element still cannot delete the sketch.
        assert proxy.onDelete(view_object, ["Vertex1"]) is False
        assert len(sketch.Points) == 2, [tuple(point) for point in sketch.Points]
    finally:
        taskpanel._open_panel = previous
        panel.reject()

    # Once closed, the sketch and its mirror can be deleted again.
    assert proxy._is_open() is False
    assert proxy.canDelete(carrier) is True
    assert proxy.onDelete(view_object, []) is True
    assert core.shape_carrier(sketch) is None

    # The same veto applies through the editing flag alone, for a provider
    # whose panel is not the registered open one.
    another = core.create(document)
    another_carrier = core.shape_carrier(another)
    another_view = FakeViewObject(another)
    another_proxy = viewprovider.ViewProviderSketch(another_view)
    another_proxy.attach(another_view)
    try:
        another_proxy.set_editing(True)
        assert another_proxy.onDelete(another_view, []) is False
        assert another_proxy.canDelete(another_carrier) is False
        another_proxy.set_editing(False)
        assert another_proxy.canDelete(another_carrier) is True
    finally:
        another_proxy.detach()
        App.closeDocument(document.Name)


def test_the_shape_carrier_vetoes_its_own_deletion_while_the_sketch_is_open():
    """The carrier's Python view provider refuses deletion hard while open."""
    from freecad.Sketch3D import viewprovider

    document = App.newDocument("panel_delete_carrier_guard")
    sketch = core.create(document)
    carrier = core.shape_carrier(sketch)
    assert carrier is not None
    carrier_view = FakeViewObject(carrier)
    guard = viewprovider.ShapeCarrierGuard(carrier_view)
    assert carrier_view.Proxy is guard
    guard.attach(carrier_view)

    panel = taskpanel.SketchTaskPanel(sketch)
    previous = taskpanel._open_panel
    panel.open()
    taskpanel._open_panel = panel
    try:
        assert guard.onDelete(carrier_view, []) is False
        assert "Close the sketch" in panel.status.text(), panel.status.text()
        assert carrier in document.Objects
        assert core.shape_carrier(sketch) is carrier
    finally:
        taskpanel._open_panel = previous
        panel.reject()

    # Closed: the same carrier can be deleted again.
    assert guard.onDelete(carrier_view, []) is True
    App.closeDocument(document.Name)


def test_an_unrelated_object_can_still_be_deleted_while_a_sketch_is_open():
    """The veto belongs to the open sketch, not to every delete in the document."""
    from freecad.Sketch3D import viewprovider
    import Part

    document = App.newDocument("panel_delete_other_object")
    sketch = core.create(document)
    other = document.addObject("Part::Feature", "Other")
    other.Shape = Part.makeLine((0, 0, 0), (5, 0, 0))
    document.recompute()
    view_object = FakeViewObject(sketch)
    proxy = viewprovider.ViewProviderSketch(view_object)
    proxy.attach(view_object)
    panel = taskpanel.SketchTaskPanel(sketch)
    previous = taskpanel._open_panel
    panel.open()
    taskpanel._open_panel = panel
    try:
        assert proxy.canDelete(other) is True
    finally:
        taskpanel._open_panel = previous
        panel.reject()
        proxy.detach()
        App.closeDocument(document.Name)


def test_downgrade_children_are_claimed_and_removed_with_the_sketch():
    """The tree claims downgrade children, and unchecking or deleting removes them."""
    from freecad.Sketch3D import viewprovider

    document = App.newDocument("panel_downgrade_children")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_segment(sketch, 0, 1)
    document.recompute()
    view_object = FakeViewObject(sketch)
    proxy = viewprovider.ViewProviderSketch(view_object)
    proxy.attach(view_object)
    try:
        sketch.DowngradeToContiguous = True
        children = core.downgrade_objects(sketch)
        assert len(children) == 1, children
        assert [obj.Name for obj in proxy.claimChildren()] == [
            child.Name for child in children
        ]

        # While the sketch is open, its generated children are still free to
        # be removed so an option can be unchecked.
        proxy.set_editing(True)
        assert proxy.canDelete(children[0]) is True
        assert proxy.onDelete(view_object, []) is False
        assert children[0] in document.Objects
        proxy.set_editing(False)
        sketch.DowngradeToContiguous = False
        assert core.downgrade_objects(sketch) == []
        assert children[0] not in document.Objects
        assert proxy.claimChildren() == []

        sketch.DowngradeToGroups = True
        more = core.downgrade_objects(sketch)
        assert len(more) == 3, more
        assert [obj.Name for obj in proxy.claimChildren()] == [
            child.Name for child in more
        ]
        assert proxy.onDelete(view_object, []) is True
        assert all(child not in document.Objects for child in more)
        assert core.downgrade_objects(sketch) == []
    finally:
        proxy.detach()
        App.closeDocument(document.Name)


def test_the_panel_creates_a_closed_helix_with_locked_pitch():
    document = App.newDocument("panel_closed_helix")
    sketch = core.create(document)
    for point in ((0, 0, 0), (100, 0, 0), (100, 100, 0), (0, 100, 0)):
        core.add_point(sketch, point)
    for first, second in ((0, 1), (1, 2), (2, 3), (3, 0)):
        core.add_segment(sketch, first, second)
    core.solve(sketch, recompute=True)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original = taskpanel._prompt_helix
    calls = []

    def fake_prompt(parent, title, params, options=None, validate=None):
        calls.append(
            {
                "title": title,
                "params": dict(params),
                "options": dict(options or {}),
            }
        )
        if len(calls) == 1:
            assert options["scenario"] == "closed_path"
            assert options["can_close"] is True
            assert params["closed"] is True
            assert "closed circuit" in options["source_text"].lower()
            assert "closed_pitch_snap" not in options
            info = options["pitch_info"](dict(params, pitch=200.0))
            assert info and info["turns"] >= 2.0, info
            for name in ("Average", "Minimum", "Maximum"):
                assert info["pitch_values"][name] > 0.0, info
            changed = dict(params)
            changed["pitch_mode"] = "Average"
            changed["pitch"] = info["pitch_values"]["Average"]
            ok, message = validate(changed)
            assert ok, message
            assert panel._helix_preview is not None
            jogged = options["jog_closed_pitch"](
                dict(changed, pitch_mode="Average"), "Average", -1
            )
            assert jogged and jogged["turns"] > info["turns"], (jogged, info)
            return changed
        if len(calls) == 2:
            assert options["scenario"] == "closed_path"
            assert options["can_close"] is True
            assert params["closed"] is True
            return dict(params)
        assert options["scenario"] == "open_path"
        assert options["can_close"] is False
        assert params["closed"] is False
        return None

    taskpanel._prompt_helix = fake_prompt
    try:
        panel._select(segments=[0, 1, 2, 3])
        panel.start_helix_tool()
        assert len(calls) == 1 and calls[0]["title"] == "Helix/Spiral"
        entry = core.helices(sketch)[0]
        assert entry["closed"] is True, entry
        assert core.helix_parameters(sketch, 0)["closed"] is True
        assert panel.selected_helices == [0]
        assert sketch.SolvedOK, sketch.SolverMessage
        curve = core.helix_curve_points(sketch, 0)
        assert max(abs(curve[0][i] - curve[-1][i]) for i in range(3)) < 1e-6

        panel._select(helices=[0])
        panel.start_helix_tool()
        assert len(calls) == 2 and calls[1]["title"] == "Edit Helix/Spiral"
        assert calls[1]["options"]["can_close"] is True
        assert calls[1]["params"]["closed"] is True
        assert core.helices(sketch)[0]["closed"] is True

        panel._select(segments=[0])
        panel.start_helix_tool()
        assert len(calls) == 3
    finally:
        taskpanel._prompt_helix = original
        panel.reject()
        App.closeDocument(document.Name)


def test_the_panel_creates_a_closed_helix_on_a_circle():
    document = App.newDocument("panel_closed_circle_helix")
    sketch = core.create(document)
    centre = core.add_point(sketch, (0, 0, 0))
    rim = core.add_point(sketch, (50, 0, 0))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original = taskpanel._prompt_helix
    calls = []

    def fake_prompt(parent, title, params, options=None, validate=None):
        calls.append(
            {
                "title": title,
                "params": dict(params),
                "options": dict(options or {}),
            }
        )
        if title == "Helix/Spiral":
            assert options["kind"] == "path"
            assert options["scenario"] == "closed_path"
            assert options["can_close"] is True
            assert params["closed"] is True
            assert "1 circle" in options["source_text"].lower()
            assert "closed circuit" in options["source_text"].lower()
            info = options["pitch_info"](dict(params, pitch=20.0))
            assert info and info["turns"] >= 2.0, info
            changed = dict(params, pitch_mode="Average", pitch=info["pitch_values"]["Average"])
            ok, message = validate(changed)
            assert ok, message
            return changed
        assert title == "Edit Helix/Spiral"
        assert options["scenario"] == "closed_path"
        assert options["can_close"] is True
        assert params["closed"] is True
        assert "1 circle" in options["source_text"].lower()
        assert "closed circuit" in options["source_text"].lower()
        changed = dict(params)
        changed["start_radius"] = float(params["start_radius"]) + 2.0
        changed["end_radius"] = changed["start_radius"]
        changed["start_clock"] = 45.0
        changed["pitch_mode"] = "Average"
        ok, message = validate(changed)
        assert ok, message
        return changed

    taskpanel._prompt_helix = fake_prompt
    try:
        circle = panel._add_circle(centre, rim, (0, 0, 1))
        core.solve(sketch, recompute=True)
        third = core.circle_points(sketch, circle)
        assert len(third) == 1 and third[0] not in (centre, rim), third
        panel._select(
            circles=[circle], points=[centre, rim] + third
        )
        base, _defaults, source = panel._helix_source_from_selection()
        assert base["path"] == [["Circle", circle, False]], base
        assert base["closed"] is True and "1 circle" in source.lower(), base
        panel.start_helix_tool()
        assert len(calls) == 1 and calls[0]["title"] == "Helix/Spiral"
        entries = core.helices(sketch)
        assert len(entries) == 1, entries
        entry = entries[0]
        assert entry["path"] == [["Circle", circle, False]], entry
        assert entry["closed"] is True, entry
        assert panel.selected_helices == [0]
        assert sketch.SolvedOK, sketch.SolverMessage
        curve = core.helix_curve_points(sketch, 0)
        assert curve is not None
        assert max(abs(curve[0][i] - curve[-1][i]) for i in range(3)) < 1e-6

        info = core.selection_scale_info(sketch, helices=[0])
        assert info["ok"] is True, info
        assert circle in info["members"]["circles"], info["members"]
        for control in [centre, rim] + third:
            assert control in info["members"]["points"], info["members"]
        summary = core.scale_selection(sketch, helices=[0], factors=1.5)
        assert summary["helices"] == 1 and summary["ellipses"] == 0, summary
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage
        params = core.helix_parameters(sketch, 0)
        assert params["closed"] is True, params
        assert abs(params["start_radius"] - 15.0) < 1e-5, params
        curve = core.helix_curve_points(sketch, 0)
        assert max(abs(curve[0][i] - curve[-1][i]) for i in range(3)) < 1e-6

        panel._select(helices=[0])
        panel.start_helix_tool()
        assert len(calls) == 2 and calls[1]["title"] == "Edit Helix/Spiral"
        assert calls[1]["options"]["scenario"] == "closed_path"
        assert calls[1]["params"]["closed"] is True
        assert core.helices(sketch)[0]["closed"] is True
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage
        params = core.helix_parameters(sketch, 0)
        assert params["closed"] is True, params
        assert abs(params["start_radius"] - 17.0) < 1e-4, params
        assert abs(params["start_clock"] - 45.0) < 1e-4, params
        curve = core.helix_curve_points(sketch, 0)
        assert max(abs(curve[0][i] - curve[-1][i]) for i in range(3)) < 1e-6

        group = core.group_elements(sketch, helices=[0])
        ginfo = core.group_scale_info(sketch, group)
        assert ginfo["ok"] is True, ginfo
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage
    finally:
        taskpanel._prompt_helix = original
        panel.reject()
        App.closeDocument(document.Name)


def test_the_closed_helix_dialog_has_three_pitches_radius_clock_and_jog():
    from freecad.Sketch3D import helixdialog

    def validate(values):
        if values.get("closed", False):
            if (
                values["start_radius"] != values["end_radius"]
                or values["start_condition"] != values["end_condition"]
            ):
                return False, "A closed helix needs matching ends."
        return True, ""

    def pitch_info(values):
        pitch = float(values["pitch"])
        mode = values["pitch_mode"]
        if mode == "Minimum" and abs(pitch - 16.0) < 1e-9:
            pitches = {"Average": 20.0, "Minimum": 16.0, "Maximum": 24.0}
        elif mode == "Minimum":
            pitches = {"Minimum": pitch, "Average": pitch + 2.0, "Maximum": pitch + 4.0}
        elif mode == "Maximum":
            pitches = {"Maximum": pitch, "Average": pitch - 2.0, "Minimum": pitch - 4.0}
        else:
            pitches = {"Average": pitch, "Minimum": pitch - 2.0, "Maximum": pitch + 2.0}
        return {"pitch_values": pitches, "base_turns": 4, "end_clock": 0.0}

    jog_calls = []

    def jog(values, field, steps):
        jog_calls.append((field, steps))
        return {
            "pitch": {"Average": 20.0, "Minimum": 16.0, "Maximum": 24.0}[field],
            "pitch_values": {"Average": 20.0, "Minimum": 16.0, "Maximum": 24.0},
            "turns": 3.0,
        }

    params = {
        "kind": "path",
        "hand": "Right",
        "pitch": 20.0,
        "pitch_mode": "Average",
        "start_radius": 8.0,
        "end_radius": 8.0,
        "start_condition": "Parallel",
        "end_condition": "Parallel",
        "start_clock": 0.0,
        "closed": True,
    }
    dialog = helixdialog.HelixDialog(
        None,
        "Helix/Spiral",
        params,
        options={
            "kind": "path",
            "scenario": "closed_path",
            "pitch_info": pitch_info,
            "jog_closed_pitch": jog,
        },
        validate=validate,
    )
    try:
        notice = dialog.notice_label.text().lower()
        assert "path is closed" in notice and "closed" in notice
        assert not hasattr(dialog, "closed_checkbox")
        assert not hasattr(dialog, "pitch_mode_group")
        assert not hasattr(dialog, "minimum_radio")
        assert not hasattr(dialog, "start_condition_combo")
        assert not hasattr(dialog, "end_condition_combo")
        assert not hasattr(dialog, "lock_clocks_checkbox")
        assert not hasattr(dialog, "average_pitch_expression_button")
        assert not hasattr(dialog, "minimum_pitch_expression_button")
        assert not hasattr(dialog, "maximum_pitch_expression_button")
        assert not hasattr(dialog, "end_radius_spin")
        assert dialog.average_pitch_spin.value() == 20.0
        assert dialog.minimum_pitch_spin.value() == 18.0
        assert dialog.maximum_pitch_spin.value() == 22.0
        assert dialog.radius_spin.value() == 8.0
        assert dialog.clock_angle_spin.value() == 0.0
        assert dialog.radius_expression_button.objectName() == (
            "helixExpressionButton_start_radius"
        )
        assert dialog.clock_angle_expression_button.objectName() == (
            "helixExpressionButton_start_clock"
        )
        values = dialog.values()
        assert values["closed"] is True, values
        assert values["start_radius"] == 8.0 and values["end_radius"] == 8.0
        assert values["start_condition"] == "Parallel", values
        assert values["end_condition"] == "Parallel", values
        assert dialog.ok_button.isEnabled()

        dialog.maximum_pitch_spin.setValue(30.0)
        assert dialog.values()["pitch_mode"] == "Maximum"
        assert dialog.values()["pitch"] == 30.0
        assert dialog.minimum_pitch_spin.value() == 26.0
        assert dialog.average_pitch_spin.value() == 28.0

        dialog.minimum_pitch_spin.stepBy(1)
        assert jog_calls[-1] == ("Minimum", 1), jog_calls
        assert dialog.average_pitch_spin.value() == 20.0
        assert dialog.minimum_pitch_spin.value() == 16.0
        assert dialog.maximum_pitch_spin.value() == 24.0
        values = dialog.values()
        assert values["pitch_mode"] == "Minimum" and values["pitch"] == 16.0
        dialog.minimum_pitch_spin.stepBy(-1)
        assert jog_calls[-1] == ("Minimum", -1), jog_calls
        dialog._accept()
        assert dialog.action() == "ok"
    finally:
        dialog.deleteLater()

    def evaluator(field, text):
        text = str(text).strip()
        if text == "Sheet.r":
            return 12.0
        if text == "Sheet.a":
            return 75.0
        if text == "60 deg":
            return 60.0
        if text == "Sheet.turns":
            return 4.0
        raise ValueError("Unknown expression.")

    expr = helixdialog.HelixDialog(
        None,
        "Helix/Spiral",
        dict(
            params,
            expressions={"start_radius": "Sheet.r", "start_clock": "Sheet.a"},
        ),
        options={
            "kind": "path",
            "scenario": "closed_path",
            "expression_evaluator": evaluator,
            "pitch_info": pitch_info,
        },
        validate=validate,
    )
    try:
        values = expr.values()
        assert values["expressions"] == {
            "start_radius": "Sheet.r",
            "start_clock": "Sheet.a",
        }, values
        assert abs(values["start_radius"] - 12.0) < 1e-9, values
        assert abs(values["start_clock"] - 75.0) < 1e-9, values
        assert not expr.radius_spin.isEnabled()
        assert not expr.clock_angle_spin.isEnabled()
        assert not expr._expression_widgets["start_radius"].isHidden()
        assert not expr._expression_widgets["start_clock"].isHidden()
        assert "Sheet.r" in expr.radius_expression_label.text()
        assert "Sheet.a" in expr.clock_angle_expression_label.text()
        expr.radius_clear_button.click()
        assert expr.radius_spin.isEnabled()
        assert abs(expr.radius_spin.value() - 12.0) < 1e-9
        assert expr.values()["expressions"] == {"start_clock": "Sheet.a"}
        record = {}

        def drive_clock():
            expression_dialog = QtWidgets.QApplication.activeModalWidget()
            record["family"] = getattr(expression_dialog, "_family", None)
            edit = expression_dialog.findChild(
                QtWidgets.QLineEdit, "expressionValue"
            )
            record["initial"] = edit.text()
            edit.setText("60 deg")
            expression_dialog._try_accept()

        QtCore.QTimer.singleShot(30, drive_clock)
        expr.clock_angle_expression_button.click()
        assert record.get("family") == "Angle", record
        assert abs(expr.values()["start_clock"] - 60.0) < 1e-9
        assert expr.values()["expressions"] == {"start_clock": "60 deg"}
        assert expr.ok_button.isEnabled()
        expr._accept()
        assert expr.action() == "ok"
    finally:
        expr.deleteLater()

    closed_turns = helixdialog.HelixDialog(
        None,
        "Helix/Spiral",
        dict(params, expressions={"turns": "Sheet.turns"}),
        options={
            "kind": "path",
            "scenario": "closed_path",
            "expression_evaluator": evaluator,
            "pitch_info": pitch_info,
        },
        validate=validate,
    )
    try:
        values = closed_turns.values()
        assert values["expressions"] == {"turns": "Sheet.turns"}, values
        assert abs(values["turns"] - 4.0) < 1e-9, values
        assert values["turn_drive"] is True, values
        assert closed_turns.turns_expression_button.objectName() == (
            "helixExpressionButton_turns"
        )
        assert not closed_turns.turns_spin.isEnabled()
        assert not closed_turns.average_pitch_spin.isEnabled()
        assert not closed_turns.minimum_pitch_spin.isEnabled()
        assert not closed_turns.maximum_pitch_spin.isEnabled()
        assert closed_turns.radius_spin.isEnabled()
        assert closed_turns.clock_angle_spin.isEnabled()
        label = closed_turns.turns_expression_label.text()
        assert "Sheet.turns" in label and "4" in label, label
        assert "mm" not in label.lower(), label
        assert closed_turns.ok_button.isEnabled()

        # Clearing keeps the snapped number as plain turns and unlocks pitch.
        closed_turns.turns_clear_button.click()
        values = closed_turns.values()
        assert values["expressions"] == {}, values
        assert abs(values["turns"] - 4.0) < 1e-9, values
        assert values["turn_drive"] is True, values
        assert closed_turns.turns_spin.isEnabled()
        for spin in (
            closed_turns.average_pitch_spin,
            closed_turns.minimum_pitch_spin,
            closed_turns.maximum_pitch_spin,
        ):
            assert spin.isEnabled()
    finally:
        closed_turns.deleteLater()


def test_the_real_point_spiral_dialog_notifies_and_uses_its_fields():
    from freecad.Sketch3D import helixdialog

    document = App.newDocument("panel_real_spiral_dialog")
    sketch = core.create(document)
    centre = core.add_point(sketch, (10, 20, 30))
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original = taskpanel._prompt_helix
    seen = {}

    def real_prompt(parent, title, params, options=None, validate=None):
        dialog = helixdialog.HelixDialog(
            parent, title, params, options=options, validate=validate
        )
        try:
            seen["scenario"] = options.get("scenario")
            seen["notice"] = dialog.notice_label.text()
            assert "point spiral" in dialog.notice_label.text().lower()
            assert "point 1" in dialog.source_label.text().lower()
            assert dialog.values()["kind"] == "spiral"
            assert dialog.values()["start_radius"] == 5.0
            assert dialog.values()["end_radius"] == 25.0
            assert dialog.pitch_expression_button is not None
            assert dialog.start_radius_expression_button is not None
            assert dialog.end_radius_expression_button is not None
            assert abs(dialog.turns_spin.value() - 4.0) < 1e-6
            assert dialog.values()["turn_drive"] is False
            assert dialog.values()["turns"] == 4.0
            dialog.turns_spin.setValue(8.0)
            assert dialog.values()["turn_drive"] is True
            assert dialog.values()["turns"] == 8.0
            assert abs(dialog.pitch_spin.value() - 2.5) < 1e-6
            assert abs(dialog.turns_spin.value() - 8.0) < 1e-6
            dialog.pitch_spin.setValue(4.0)
            assert dialog.values()["turn_drive"] is False
            assert abs(dialog.turns_spin.value() - 5.0) < 1e-6
            dialog.turns_spin.setValue(6.0)
            assert abs(dialog.pitch_spin.value() - 20.0 / 6.0) < 1e-6
            dialog.end_radius_spin.setValue(15.0)
            assert abs(dialog.pitch_spin.value() - 10.0 / 6.0) < 1e-6
            assert abs(dialog.turns_spin.value() - 6.0) < 1e-6
            dialog._accept()
            return dialog.values(), dialog.action()
        finally:
            dialog.deleteLater()

    taskpanel._prompt_helix = real_prompt
    try:
        panel._select(points=[centre])
        panel.start_helix_tool()
        assert seen.get("scenario") == "spiral", seen
        entry = core.helices(sketch)[0]
        assert entry["kind"] == "spiral" and entry["centre"] == centre, entry
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage
        params = core.helix_parameters(sketch, 0)
        assert abs(params["end_radius"] - 15.0) < 1e-6, params
        assert abs(params["turns"] - 6.0) < 1e-6, params
        assert abs(params["pitch"] - 10.0 / 6.0) < 1e-6, params

        reopened = {}

        def reopened_prompt(parent, title, params, options=None, validate=None):
            dialog = helixdialog.HelixDialog(
                parent, title, params, options=options, validate=validate
            )
            try:
                reopened["scenario"] = options.get("scenario")
                reopened["turns"] = dialog.turns_spin.value()
                reopened["pitch"] = dialog.pitch_spin.value()
                dialog.turns_spin.setValue(4.0)
                assert abs(dialog.pitch_spin.value() - 2.5) < 1e-6
                dialog._accept()
                return dialog.values(), dialog.action()
            finally:
                dialog.deleteLater()

        taskpanel._prompt_helix = reopened_prompt
        panel._select(helices=[0])
        panel.start_helix_tool()
        assert reopened.get("scenario") == "spiral", reopened
        assert abs(reopened["turns"] - 6.0) < 1e-5, reopened
        assert abs(reopened["pitch"] - 10.0 / 6.0) < 1e-5, reopened
        params = core.helix_parameters(sketch, 0)
        assert abs(params["turns"] - 4.0) < 1e-5, params
        assert abs(params["pitch"] - 2.5) < 1e-5, params
    finally:
        taskpanel._prompt_helix = original
        panel.reject()
        App.closeDocument(document.Name)


def test_the_real_panel_turns_expression_edits_and_recomputes():
    from freecad.Sketch3D import helixdialog

    document = App.newDocument("panel_real_turns_expression")
    sheet = document.addObject("Spreadsheet::Sheet", "Sheet")
    sheet.set("A1", "4")
    sheet.setAlias("A1", "turns")
    sheet.set("A2", "20 mm")
    sheet.setAlias("A2", "pitch")
    document.recompute()
    sketch = core.create(document, name="TurnsExprSketch")
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (100, 0, 0))
    segment = core.add_segment(sketch, first, second)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original = taskpanel._prompt_helix

    def real_prompt(parent, title, params, options=None, validate=None):
        dialog = helixdialog.HelixDialog(
            parent, title, params, options=options, validate=validate
        )
        try:
            assert abs(dialog.turns_spin.value() - 5.0) < 1e-3
            record = {}

            def drive_turns():
                expression_dialog = QtWidgets.QApplication.activeModalWidget()
                record["family"] = getattr(
                    expression_dialog, "_family", None
                )
                edit = expression_dialog.findChild(
                    QtWidgets.QLineEdit, "expressionValue"
                )
                preview = expression_dialog.findChild(
                    QtWidgets.QLabel, "expressionPreview"
                )
                error = expression_dialog.findChild(
                    QtWidgets.QLabel, "expressionError"
                )
                record["initial"] = edit.text()
                edit.setText("Sheet.turns")
                record["preview"] = preview.text()
                record["error_visible"] = error.isVisible()
                expression_dialog._try_accept()

            QtCore.QTimer.singleShot(30, drive_turns)
            dialog.turns_expression_button.click()
            assert record.get("family") == "Number", record
            assert "mm" not in record.get("initial", "").lower(), record
            assert "deg" not in record.get("initial", "").lower(), record
            assert record.get("preview") == "= 4", record
            assert record.get("error_visible") is False, record
            values = dialog.values()
            assert values["expressions"] == {"turns": "Sheet.turns"}, values
            assert values["turn_drive"] is True, values
            assert abs(values["turns"] - 4.0) < 1e-6, values
            assert abs(values["pitch"] - 25.0) < 1e-2, values
            assert not dialog.turns_spin.isEnabled()
            for spin in (
                dialog.average_pitch_spin,
                dialog.minimum_pitch_spin,
                dialog.maximum_pitch_spin,
            ):
                assert not spin.isEnabled()
            assert not dialog.average_pitch_expression_button.isEnabled()
            assert not dialog.minimum_pitch_expression_button.isEnabled()
            assert not dialog.maximum_pitch_expression_button.isEnabled()
            assert dialog.turns_expression_button.isEnabled()
            label = dialog.turns_expression_label.text()
            assert "Sheet.turns" in label and "4" in label, label
            assert "mm" not in label.lower(), label
            assert dialog.ok_button.isEnabled()
            dialog._accept()
            return dialog.values(), dialog.action()
        finally:
            dialog.deleteLater()

    taskpanel._prompt_helix = real_prompt
    try:
        panel._select(segments=[segment])
        panel.start_helix_tool()
        entry = core.helices(sketch)[0]
        assert entry["expressions"] == {"turns": "Sheet.turns"}, entry
        prop = entry["expression_properties"]["turns"]
        assert sketch.getTypeIdOfProperty(prop) == "App::PropertyFloat"
        params = core.helix_parameters(sketch, 0)
        assert abs(params["turns"] - 4.0) < 1e-5, params
        assert abs(params["pitch"] - 25.0) < 1e-2, params

        sheet.set("A1", "5")
        document.recompute()
        params = core.helix_parameters(sketch, 0)
        assert abs(params["turns"] - 5.0) < 1e-5, params
        assert abs(params["pitch"] - 20.0) < 1e-2, params
        assert core.helices(sketch)[0]["expressions"] == {
            "turns": "Sheet.turns"
        }

        reopened = {}

        def reopened_prompt(parent, title, params, options=None, validate=None):
            dialog = helixdialog.HelixDialog(
                parent, title, params, options=options, validate=validate
            )
            try:
                values = dialog.values()
                assert values["expressions"] == {
                    "turns": "Sheet.turns"
                }, values
                assert values["turn_drive"] is True, values
                assert abs(values["turns"] - 5.0) < 1e-5, values
                assert not dialog.turns_spin.isEnabled()
                assert not dialog.average_pitch_spin.isEnabled()
                label = dialog.turns_expression_label.text()
                assert "Sheet.turns" in label and "5" in label, label
                dialog.turns_clear_button.click()
                values = dialog.values()
                assert values["expressions"] == {}, values
                assert values["turn_drive"] is True, values
                assert abs(values["turns"] - 5.0) < 1e-5, values
                assert dialog.turns_spin.isEnabled()
                assert dialog.average_pitch_spin.isEnabled()
                assert dialog.average_pitch_expression_button.isEnabled()
                dialog._accept()
                return dialog.values(), dialog.action()
            finally:
                dialog.deleteLater()

        taskpanel._prompt_helix = reopened_prompt
        panel._select(helices=[0])
        panel.start_helix_tool()
        entry = core.helices(sketch)[0]
        assert entry.get("expressions", {}) == {}, entry
        params = core.helix_parameters(sketch, 0)
        assert abs(params["turns"] - 5.0) < 1e-5, params
        assert abs(params["pitch"] - 20.0) < 1e-2, params
        sheet.set("A1", "6")
        document.recompute()
        params = core.helix_parameters(sketch, 0)
        assert abs(params["turns"] - 5.0) < 1e-5, params
    finally:
        taskpanel._prompt_helix = original
        panel.reject()
        App.closeDocument(document.Name)


def test_the_real_open_dialog_turns_are_computed_and_editable():
    from freecad.Sketch3D import helixdialog

    document = App.newDocument("panel_real_open_turns")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (100, 0, 0))
    segment = core.add_segment(sketch, first, second)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original = taskpanel._prompt_helix

    def real_prompt(parent, title, params, options=None, validate=None):
        dialog = helixdialog.HelixDialog(
            parent, title, params, options=options, validate=validate
        )
        try:
            assert abs(dialog.turns_spin.value() - 5.0) < 1e-3
            assert dialog.values()["turn_drive"] is False
            assert abs(dialog.average_pitch_spin.value() - 20.0) < 1e-3

            dialog.turns_spin.setValue(4.0)
            values = dialog.values()
            assert values["turn_drive"] is True, values
            assert abs(values["turns"] - 4.0) < 1e-6, values
            assert values["clock_drive"] is False, values
            assert abs(values["pitch"] - 25.0) < 1e-2, values
            for spin in (
                dialog.average_pitch_spin,
                dialog.minimum_pitch_spin,
                dialog.maximum_pitch_spin,
            ):
                assert abs(spin.value() - 25.0) < 1e-2, spin.value()
            assert abs(dialog.turns_spin.value() - 4.0) < 1e-6

            dialog.turns_spin.setValue(3.5)
            values = dialog.values()
            assert values["turn_drive"] is True, values
            expected = 100.0 / 3.5
            assert abs(dialog.average_pitch_spin.value() - expected) < 1e-2
            assert abs(values["pitch"] - expected) < 1e-2, values

            dialog.average_pitch_spin.setValue(25.0)
            values = dialog.values()
            assert values["turn_drive"] is False, values
            assert abs(values["pitch"] - 25.0) < 1e-6, values
            assert abs(dialog.turns_spin.value() - 4.0) < 1e-3

            dialog.turns_spin.setValue(6.0)
            values = dialog.values()
            assert values["turn_drive"] is True, values
            assert abs(values["pitch"] - 100.0 / 6.0) < 1e-2, values
            assert abs(dialog.turns_spin.value() - 6.0) < 1e-6
            dialog._accept()
            return dialog.values(), dialog.action()
        finally:
            dialog.deleteLater()

    taskpanel._prompt_helix = real_prompt
    try:
        panel._select(segments=[segment])
        panel.start_helix_tool()
        entry = core.helices(sketch)[0]
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage
        params = core.helix_parameters(sketch, 0)
        assert abs(params["turns"] - 6.0) < 1e-4, params
        assert abs(params["pitch"] - 100.0 / 6.0) < 1e-2, params

        reopened = {}

        def reopened_prompt(parent, title, params, options=None, validate=None):
            dialog = helixdialog.HelixDialog(
                parent, title, params, options=options, validate=validate
            )
            try:
                reopened["turns"] = dialog.turns_spin.value()
                reopened["pitch"] = dialog.average_pitch_spin.value()
                dialog.turns_spin.setValue(5.0)
                assert abs(dialog.average_pitch_spin.value() - 20.0) < 1e-2
                dialog._accept()
                return dialog.values(), dialog.action()
            finally:
                dialog.deleteLater()

        taskpanel._prompt_helix = reopened_prompt
        panel._select(helices=[0])
        panel.start_helix_tool()
        assert abs(reopened["turns"] - 6.0) < 1e-4, reopened
        assert abs(reopened["pitch"] - 100.0 / 6.0) < 1e-2, reopened
        params = core.helix_parameters(sketch, 0)
        assert abs(params["turns"] - 5.0) < 1e-4, params
        assert abs(params["pitch"] - 20.0) < 1e-2, params
    finally:
        taskpanel._prompt_helix = original
        panel.reject()
        App.closeDocument(document.Name)


def test_the_real_closed_dialog_turns_are_computed_and_snap():
    from freecad.Sketch3D import helixdialog

    document = App.newDocument("panel_real_closed_turns")
    sheet = document.addObject("Spreadsheet::Sheet", "Sheet")
    sheet.set("A1", "4.3")
    sheet.setAlias("A1", "turns")
    document.recompute()
    sketch = core.create(document)
    for point in ((0, 0, 0), (100, 0, 0), (100, 100, 0), (0, 100, 0)):
        core.add_point(sketch, point)
    for first, second in ((0, 1), (1, 2), (2, 3), (3, 0)):
        core.add_segment(sketch, first, second)
    core.solve(sketch, recompute=True)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original = taskpanel._prompt_helix

    def real_prompt(parent, title, params, options=None, validate=None):
        dialog = helixdialog.HelixDialog(
            parent, title, params, options=options, validate=validate
        )
        try:
            info = options["pitch_info"](dialog.values())
            assert info is not None, dialog.error_label.text()
            assert abs(dialog.turns_spin.value() - info["turns"]) < 1e-3, (
                dialog.turns_spin.value(),
                info,
            )
            assert not dialog.turns_spin.keyboardTracking()
            assert dialog.values()["turn_drive"] is False

            record = {}

            def drive_closed_turns():
                expression_dialog = QtWidgets.QApplication.activeModalWidget()
                edit = expression_dialog.findChild(
                    QtWidgets.QLineEdit, "expressionValue"
                )
                record["initial"] = edit.text()
                edit.setText("Sheet.turns")
                expression_dialog._try_accept()

            QtCore.QTimer.singleShot(30, drive_closed_turns)
            dialog.turns_expression_button.click()
            values = dialog.values()
            assert values["expressions"] == {"turns": "Sheet.turns"}, values
            assert values["turn_drive"] is True, values
            assert abs(values["turns"] - 4.3) < 1e-6, values
            assert abs(dialog.turns_spin.value() - 4.0) < 1e-6, (
                dialog.turns_spin.value(),
            )
            label = dialog.turns_expression_label.text()
            assert "Sheet.turns" in label and "4.3" in label, label
            assert "mm" not in label.lower(), label
            assert not dialog.turns_spin.isEnabled()
            for spin in (
                dialog.average_pitch_spin,
                dialog.minimum_pitch_spin,
                dialog.maximum_pitch_spin,
            ):
                assert not spin.isEnabled()
            snapped = options["pitch_info"](values)
            assert snapped is not None, dialog.error_label.text()
            assert abs(snapped["turns"] - 4.0) < 1e-6, snapped
            assert dialog.ok_button.isEnabled()
            dialog.turns_clear_button.click()
            values = dialog.values()
            assert values["expressions"] == {}, values
            assert values["turn_drive"] is True, values
            assert abs(values["turns"] - 4.0) < 1e-6, values
            assert dialog.turns_spin.isEnabled()
            assert dialog.average_pitch_spin.isEnabled()

            dialog.turns_spin.setValue(4.3)
            values = dialog.values()
            assert values["turn_drive"] is True, values
            assert abs(values["turns"] - 4.0) < 1e-6, values
            snapped = options["pitch_info"](values)
            assert snapped is not None, dialog.error_label.text()
            assert abs(snapped["turns"] - 4.0) < 1e-6, snapped
            assert abs(dialog.turns_spin.value() - 4.0) < 1e-6
            assert abs(values["pitch"] - snapped["pitch_values"]["Average"]) < 1e-3
            assert abs(dialog.values()["pitch"] - snapped["pitch_values"]["Average"]) < 1e-3
            for name, spin in (
                ("Average", dialog.average_pitch_spin),
                ("Minimum", dialog.minimum_pitch_spin),
                ("Maximum", dialog.maximum_pitch_spin),
            ):
                assert abs(spin.value() - snapped["pitch_values"][name]) < 1e-3

            dialog.turns_spin.setValue(4.8)
            snapped = options["pitch_info"](dialog.values())
            assert snapped is not None
            assert abs(snapped["turns"] - 5.0) < 1e-6, snapped
            assert abs(dialog.turns_spin.value() - 5.0) < 1e-6

            dialog.turns_spin.setValue(3.2)
            snapped = options["pitch_info"](dialog.values())
            assert snapped is not None
            assert abs(snapped["turns"] - 3.0) < 1e-6, snapped
            assert abs(dialog.turns_spin.value() - 3.0) < 1e-6

            dialog.average_pitch_spin.stepBy(1)
            values = dialog.values()
            assert values["turn_drive"] is False, values
            assert "turns" not in values, values
            assert abs(dialog.turns_spin.value() - 2.0) < 1e-6, (
                dialog.turns_spin.value(),
            )

            dialog.turns_spin.setValue(4.2)
            snapped = options["pitch_info"](dialog.values())
            assert snapped is not None
            assert abs(snapped["turns"] - 4.0) < 1e-6, snapped
            dialog._accept()
            return dialog.values(), dialog.action()
        finally:
            dialog.deleteLater()

    taskpanel._prompt_helix = real_prompt
    try:
        panel._select(segments=[0, 1, 2, 3])
        panel.start_helix_tool()
        entry = core.helices(sketch)[0]
        assert entry["closed"] is True, entry
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage
        params = core.helix_parameters(sketch, 0)
        assert abs(params["turns"] - 4.0) < 1e-4, params
        curve = core.helix_curve_points(sketch, 0)
        assert max(abs(curve[0][i] - curve[-1][i]) for i in range(3)) < 1e-6

        reopened = {}

        def reopened_prompt(parent, title, params, options=None, validate=None):
            dialog = helixdialog.HelixDialog(
                parent, title, params, options=options, validate=validate
            )
            try:
                reopened["turns"] = dialog.turns_spin.value()
                dialog.turns_spin.setValue(5.2)
                assert abs(dialog.turns_spin.value() - 5.0) < 1e-6
                snapped = options["pitch_info"](dialog.values())
                assert snapped is not None, dialog.error_label.text()
                assert abs(snapped["turns"] - 5.0) < 1e-6
                dialog._accept()
                return dialog.values(), dialog.action()
            finally:
                dialog.deleteLater()

        taskpanel._prompt_helix = reopened_prompt
        panel._select(helices=[0])
        panel.start_helix_tool()
        assert abs(reopened["turns"] - 4.0) < 1e-4, reopened
        params = core.helix_parameters(sketch, 0)
        assert abs(params["turns"] - 5.0) < 1e-4, params
        curve = core.helix_curve_points(sketch, 0)
        assert max(abs(curve[0][i] - curve[-1][i]) for i in range(3)) < 1e-6
    finally:
        taskpanel._prompt_helix = original
        panel.reject()
        App.closeDocument(document.Name)


def test_the_real_open_helix_dialog_locks_rolls_and_unlocks_clocks():
    from freecad.Sketch3D import helixdialog

    document = App.newDocument("panel_real_open_dialog")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (100, 0, 0))
    segment = core.add_segment(sketch, first, second)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original = taskpanel._prompt_helix
    records = []

    def real_prompt(parent, title, params, options=None, validate=None):
        dialog = helixdialog.HelixDialog(
            parent, title, params, options=options, validate=validate
        )
        try:
            assert options.get("scenario") == "open_path"
            assert dialog.lock_clocks_checkbox.isChecked()
            assert abs(dialog.average_pitch_spin.value() - 20.0) < 1e-3
            assert abs(dialog.minimum_pitch_spin.value() - 20.0) < 1e-3
            assert abs(dialog.maximum_pitch_spin.value() - 20.0) < 1e-3
            assert abs(dialog.end_clock_spin.value()) < 1e-3

            dialog.start_clock_spin.setValue(30.0)
            assert abs(dialog.end_clock_spin.value() - 30.0) < 1e-4
            values = dialog.values()
            assert values["lock_clocks"] is True
            assert abs(values["start_clock"] - 30.0) < 1e-6
            assert abs(values["end_clock"] - 30.0) < 1e-4
            assert abs(values["pitch"] - 20.0) < 1e-3

            dialog.lock_clocks_checkbox.setChecked(False)
            assert dialog.values()["clock_drive"] is True
            dialog.end_clock_spin.setValue(90.0)
            values = dialog.values()
            assert values["lock_clocks"] is False
            assert values["clock_drive"] is True
            assert abs(values["start_clock"] - 30.0) < 1e-6
            assert abs(values["end_clock"] - 90.0) < 1e-6
            expected = 100.0 / (5.0 + 1.0 / 6.0)
            assert abs(values["pitch"] - expected) < 1e-3, values
            for spin in (
                dialog.average_pitch_spin,
                dialog.minimum_pitch_spin,
                dialog.maximum_pitch_spin,
            ):
                assert abs(spin.value() - expected) < 1e-3, spin.value()

            dialog.average_pitch_spin.setValue(25.0)
            values = dialog.values()
            assert values["clock_drive"] is False
            assert abs(values["pitch"] - 25.0) < 1e-6
            assert abs(values["start_clock"] - 30.0) < 1e-6
            assert abs(values["end_clock"] - 30.0) < 1e-3, values
            assert abs(dialog.end_clock_spin.value() - 30.0) < 1e-3
            records.append(values)
            dialog._accept()
            return dialog.values(), dialog.action()
        finally:
            dialog.deleteLater()

    taskpanel._prompt_helix = real_prompt
    try:
        panel._select(segments=[segment])
        panel.start_helix_tool()
        assert records, "the real dialog did not run"
        entry = core.helices(sketch)[0]
        assert entry["lock_clocks"] is False, entry
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage
        params = core.helix_parameters(sketch, 0)
        assert params["lock_clocks"] is False, params
        assert abs(params["pitch"] - 25.0) < 1e-3, params
        assert abs(params["start_clock"] - 30.0) < 1e-4, params
        assert abs(params["end_clock"] - 30.0) < 1e-3, params
    finally:
        taskpanel._prompt_helix = original
        panel.reject()
        App.closeDocument(document.Name)


def test_the_real_closed_helix_dialog_uses_computed_pitches_and_jogs():
    from freecad.Sketch3D import helixdialog

    document = App.newDocument("panel_real_closed_dialog")
    sketch = core.create(document)
    for point in ((0, 0, 0), (100, 0, 0), (100, 100, 0), (0, 100, 0)):
        core.add_point(sketch, point)
    for first, second in ((0, 1), (1, 2), (2, 3), (3, 0)):
        core.add_segment(sketch, first, second)
    core.solve(sketch, recompute=True)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original = taskpanel._prompt_helix
    records = []

    def real_prompt(parent, title, params, options=None, validate=None):
        dialog = helixdialog.HelixDialog(
            parent, title, params, options=options, validate=validate
        )
        try:
            assert options.get("scenario") == "closed_path"
            assert "path is closed" in dialog.notice_label.text().lower()
            values = dialog.values()
            info = options["pitch_info"](values)
            assert info is not None, dialog.error_label.text()
            for name, spin in (
                ("Average", dialog.average_pitch_spin),
                ("Minimum", dialog.minimum_pitch_spin),
                ("Maximum", dialog.maximum_pitch_spin),
            ):
                assert abs(spin.value() - info["pitch_values"][name]) < 1e-3, (
                    name,
                    spin.value(),
                    info,
                )
            before = dialog.average_pitch_spin.value()
            before_turns = info["turns"]
            dialog.average_pitch_spin.stepBy(-1)
            after = dialog.average_pitch_spin.value()
            assert after < before - 1e-6, (before, after)
            values = dialog.values()
            info_after = options["pitch_info"](values)
            assert info_after["turns"] > before_turns + 1e-6, (
                before_turns,
                info_after,
            )
            for name, spin in (
                ("Average", dialog.average_pitch_spin),
                ("Minimum", dialog.minimum_pitch_spin),
                ("Maximum", dialog.maximum_pitch_spin),
            ):
                assert abs(spin.value() - info_after["pitch_values"][name]) < 1e-3
            dialog.average_pitch_spin.stepBy(1)
            info_back = options["pitch_info"](dialog.values())
            assert abs(info_back["turns"] - before_turns) < 1e-6, (
                info_back,
                before_turns,
            )
            records.append(dialog.values())
            dialog._accept()
            return dialog.values(), dialog.action()
        finally:
            dialog.deleteLater()

    taskpanel._prompt_helix = real_prompt
    try:
        panel._select(segments=[0, 1, 2, 3])
        panel.start_helix_tool()
        assert records, "the real dialog did not run"
        entry = core.helices(sketch)[0]
        assert entry["closed"] is True, entry
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage
        curve = core.helix_curve_points(sketch, 0)
        assert max(abs(curve[0][i] - curve[-1][i]) for i in range(3)) < 1e-6
    finally:
        taskpanel._prompt_helix = original
        panel.reject()
        App.closeDocument(document.Name)



def test_locked_clock_edit_on_a_curved_open_path_is_a_rigid_roll():
    from freecad.Sketch3D import helixdialog

    document = App.newDocument("panel_curved_locked_roll")
    sketch = core.create(document)
    for point in ((0, 0, 0), (100, 0, 0), (100, 100, 0)):
        core.add_point(sketch, point)
    first = core.add_segment(sketch, 0, 1)
    second = core.add_segment(sketch, 1, 2)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original = taskpanel._prompt_helix
    record = {}

    def real_prompt(parent, title, params, options=None, validate=None):
        dialog = helixdialog.HelixDialog(
            parent, title, params, options=options, validate=validate
        )
        try:
            assert options.get("scenario") == "open_path"
            assert dialog.lock_clocks_checkbox.isChecked()
            before = options["pitch_info"](dialog.values())
            assert before is not None, dialog.error_label.text()
            before_turns = before["turns"]
            before_values = dialog.values()
            before_pitch = before_values["pitch"]
            before_end = before_values["end_clock"]
            before_pitch_values = dict(before["pitch_values"])

            dialog.start_clock_spin.setValue(40.0)
            values = dialog.values()
            after = options["pitch_info"](values)
            assert after is not None, dialog.error_label.text()
            assert abs(after["turns"] - before_turns) < 1e-6, (
                before_turns,
                after["turns"],
            )
            shifted_end = (before_end + 40.0) % 360.0
            assert abs(values["start_clock"] - 40.0) < 1e-6, values
            assert abs(values["end_clock"] - shifted_end) < 1e-3, (
                values,
                shifted_end,
            )
            assert abs(dialog.end_clock_spin.value() - shifted_end) < 1e-3
            assert abs(values["pitch"] - before_pitch) < 0.05, (
                before_pitch,
                values["pitch"],
            )
            # Average pitch is the mean gap and stays nearly unchanged when
            # the phase rolls; the rolled candidate supplies the shown fields.
            assert abs(
                after["pitch_values"]["Average"]
                - before_pitch_values["Average"]
            ) < 0.05, (before_pitch_values, after["pitch_values"])
            record["end"] = shifted_end

            # Editing the end clock rolls both clocks by the same delta too.
            current_start = dialog.start_clock_spin.value()
            new_end = (dialog.end_clock_spin.value() + 50.0) % 360.0
            dialog.end_clock_spin.setValue(new_end)
            values = dialog.values()
            rolled = options["pitch_info"](values)
            assert rolled is not None, dialog.error_label.text()
            assert abs(rolled["turns"] - before_turns) < 1e-6, rolled["turns"]
            shifted_start = (current_start + 50.0) % 360.0
            assert abs(dialog.start_clock_spin.value() - shifted_start) < 1e-3
            assert abs(values["end_clock"] - new_end) < 1e-3, values
            record["start"] = shifted_start
            record["end"] = new_end
            record["turns"] = before_turns
            dialog._accept()
            return dialog.values(), dialog.action()
        finally:
            dialog.deleteLater()

    taskpanel._prompt_helix = real_prompt
    try:
        panel._select(segments=[first, second])
        panel.start_helix_tool()
        assert record, "the real dialog did not run"
        entry = core.helices(sketch)[0]
        assert entry["lock_clocks"] is True, entry
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage
        params = core.helix_parameters(sketch, 0)
        assert abs(params["start_clock"] - record["start"]) < 1e-3, params
        assert abs(params["end_clock"] - record["end"]) < 1e-3, params
    finally:
        taskpanel._prompt_helix = original
        panel.reject()
        App.closeDocument(document.Name)


def test_the_pitch_fx_button_prefills_its_own_field():
    from freecad.Sketch3D import helixdialog

    document = App.newDocument("panel_pitch_fx_mode")
    sketch = core.create(document)
    for point in ((0, 0, 0), (100, 0, 0), (100, 100, 0)):
        core.add_point(sketch, point)
    first = core.add_segment(sketch, 0, 1)
    second = core.add_segment(sketch, 1, 2)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original = taskpanel._prompt_helix
    original_dialog = helixdialog.quantity.ExpressionDialog
    seen = []
    record = {}

    class FakeExpressionDialog:
        def __init__(self, parent=None, **kwargs):
            self.initial = str(kwargs.get("expression") or "")
            self.evaluator = kwargs.get("evaluator")
            seen.append(self.initial)

        def exec(self):
            return True

        def expression(self):
            return self.initial

        def value(self):
            return float(self.evaluator(self.initial))

    def real_prompt(parent, title, params, options=None, validate=None):
        dialog = helixdialog.HelixDialog(
            parent, title, params, options=options, validate=validate
        )
        try:
            average = dialog.average_pitch_spin.value()
            minimum = dialog.minimum_pitch_spin.value()
            maximum = dialog.maximum_pitch_spin.value()
            assert abs(maximum - average) > 1e-3, (average, minimum, maximum)
            before = options["pitch_info"](dialog.values())
            helixdialog.quantity.ExpressionDialog = FakeExpressionDialog
            dialog.maximum_pitch_expression_button.click()
            assert seen, "the expression editor did not open"
            assert abs(float(seen[-1].replace(" mm", "")) - maximum) < 1e-3, (
                seen[-1],
                maximum,
            )
            values = dialog.values()
            assert values["pitch_mode"] == "Maximum", values
            assert "pitch" in values["expressions"], values
            assert abs(values["pitch"] - maximum) < 1e-3, values
            assert abs(dialog.average_pitch_spin.value() - average) < 1e-3
            assert abs(dialog.minimum_pitch_spin.value() - minimum) < 1e-3
            after = options["pitch_info"](values)
            assert after is not None, dialog.error_label.text()
            assert abs(after["turns"] - before["turns"]) < 1e-5, (
                before["turns"],
                after["turns"],
            )
            for name in ("Average", "Minimum", "Maximum"):
                assert abs(
                    after["pitch_values"][name] - before["pitch_values"][name]
                ) < 1e-3
            record["expression"] = values["expressions"]["pitch"]
            record["pitch"] = maximum
            dialog._accept()
            return dialog.values(), dialog.action()
        finally:
            dialog.deleteLater()

    taskpanel._prompt_helix = real_prompt
    try:
        panel._select(segments=[first, second])
        panel.start_helix_tool()
        assert record, "the real dialog did not run"
        entry = core.helices(sketch)[0]
        assert entry["pitch_mode"] == "Maximum", entry
        assert entry["expressions"]["pitch"] == record["expression"], entry
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage
        params = core.helix_parameters(sketch, 0)
        assert params["pitch_mode"] == "Maximum", params
        assert abs(params["pitch"] - record["pitch"]) < 1e-3, params
    finally:
        helixdialog.quantity.ExpressionDialog = original_dialog
        taskpanel._prompt_helix = original
        panel.reject()
        App.closeDocument(document.Name)


def test_unlocked_clock_across_zero_updates_the_pitch_nominally():
    from freecad.Sketch3D import helixdialog

    document = App.newDocument("panel_clock_nominal")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (100, 0, 0))
    segment = core.add_segment(sketch, first, second)
    panel = taskpanel.SketchTaskPanel(sketch)
    panel.open()
    original = taskpanel._prompt_helix

    def real_prompt(parent, title, params, options=None, validate=None):
        dialog = helixdialog.HelixDialog(
            parent, title, params, options=options, validate=validate
        )
        try:
            assert abs(dialog.average_pitch_spin.value() - 20.0) < 1e-3
            dialog.lock_clocks_checkbox.setChecked(False)
            dialog.start_clock_spin.setValue(30.0)
            values = dialog.values()
            assert values["clock_drive"] is True, values
            assert abs(values["start_clock"] - 30.0) < 1e-6
            assert abs(values["end_clock"]) < 1e-6
            expected = 100.0 / (5.0 - 1.0 / 12.0)
            info = options["pitch_info"](values)
            assert info is not None, dialog.error_label.text()
            assert abs(info["turns"] - (5.0 - 1.0 / 12.0)) < 1e-5, info
            assert abs(dialog.average_pitch_spin.value() - expected) < 1e-3, (
                dialog.average_pitch_spin.value(),
                expected,
            )
            assert dialog.minimum_pitch_spin.value() == dialog.average_pitch_spin.value()

            dialog.start_clock_spin.setValue(0.0)
            assert abs(dialog.average_pitch_spin.value() - 20.0) < 1e-3
            dialog.end_clock_spin.setValue(330.0)
            values = dialog.values()
            info = options["pitch_info"](values)
            assert info is not None, dialog.error_label.text()
            assert abs(info["turns"] - (5.0 - 1.0 / 12.0)) < 1e-5, info
            assert abs(dialog.average_pitch_spin.value() - expected) < 1e-3, (
                dialog.average_pitch_spin.value(),
                expected,
            )
            dialog._accept()
            return dialog.values(), dialog.action()
        finally:
            dialog.deleteLater()

    taskpanel._prompt_helix = real_prompt
    try:
        panel._select(segments=[segment])
        panel.start_helix_tool()
        assert len(core.helices(sketch)) == 1
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage
        params = core.helix_parameters(sketch, 0)
        assert abs(params["pitch"] - 100.0 / (5.0 - 1.0 / 12.0)) < 1e-3, params
        assert abs(params["start_clock"]) < 1e-4, params
        assert abs(params["end_clock"] - 330.0) < 1e-3, params
    finally:
        taskpanel._prompt_helix = original
        panel.reject()
        App.closeDocument(document.Name)


# FreeCADCmd runs a script under its own file name rather than "__main__", with
# the path in sys.argv, so this tells "run" from "import" for both entry points.
if __name__ == "__main__" or (
    sys.argv[1:2] and os.path.abspath(sys.argv[1]) == os.path.abspath(__file__)
):
    sys.exit(main())
