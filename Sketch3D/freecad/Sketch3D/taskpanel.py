"""The editing panel for a 3D sketch.

The panel is the whole editing experience: it listens to the 3D view directly
(its own mouse picking, not FreeCAD's sub-element selection), so points can be
placed on the sketch plane and selected with a click or a dragged box, and the
constraint toolbar commands act on whatever is selected.

Because nothing is bound to a plane, the camera is never touched: the
navigation cube, the standard views and every navigation style keep working.
"""

from __future__ import annotations

import math
import time

import FreeCAD as App
import FreeCADGui
import pivy.coin as coin

try:  # FreeCAD 1.1+ ships Qt6; 1.0 and older ship Qt5.
    from PySide6 import QtCore, QtWidgets
except ImportError:  # pragma: no cover - depends on the FreeCAD build
    from PySide2 import QtCore, QtWidgets

from . import core, geometry, helix, helixdialog, quantity, solver

#: How close (in pixels) a click must be to hit a point.
POINT_TOLERANCE = 12.0

#: How close (in pixels) a click must be to hit a segment.
SEGMENT_TOLERANCE = 8.0

#: How far (in pixels) an arc's third point must be off the line between its
#: ends: a click nearer than this makes an arc that only looks straight.
ARC_CLEARANCE = 8.0

#: How far (in pixels) an aimed circle's rim has to be from its centre: a click
#: nearer than this makes a circle the size of the point it is drawn from.
CIRCLE_CLEARANCE = 6.0

#: How far (in pixels) the third point of a three-point circle has to be off
#: the line through the first two: on that line there is no circle, and nearly
#: on it the circle is too big to aim.
CIRCLE3_LINE_CLEARANCE = 8.0

#: How far the mouse has to travel (in pixels) before a press becomes a drag.
DRAG_THRESHOLD = 3.0

#: How far (in pixels) a double click may move between its two presses.
DOUBLE_CLICK_SLOP = 6.0

#: The pickable kinds that can belong to a rigid group.
_GROUP_HIT_KINDS = {
    "point": "Point",
    "segment": "Segment",
    "arc": "Arc",
    "circle": "Circle",
    "ellipse": "Ellipse",
    "helix": "Helix",
    "bspline": "BSpline",
}

#: The pickable kinds that can start a contiguous chain selection.
_CHAIN_HIT_KINDS = {"segment": "Segment", "arc": "Arc"}

#: Snapshot keys whose entries count as copied or pasted geometry elements.
_COPY_COUNT_KEYS = (
    "points",
    "segments",
    "arcs",
    "circles",
    "ellipses",
    "bsplines",
    "helices",
)


def _double_click_seconds():
    """The system double-click time in seconds, with a safe fallback."""
    try:
        application = QtWidgets.QApplication.instance()
        milliseconds = (
            int(application.doubleClickInterval())
            if application is not None
            else 0
        )
    except Exception:  # pragma: no cover - no Qt application to ask
        milliseconds = 0
    return milliseconds / 1000.0 if milliseconds > 0 else 0.45


def _is_double_click(last, now, position, target=None, target_slot=2):
    """Whether *last* press and this one make a double click.

    *last* is ``(time, position, ...)``.  When *target* is given, its slot in
    *last* must match too, so a double click stays on the same element.
    """
    if last is None:
        return False
    if target is not None and last[target_slot] != target:
        return False
    return (
        now - last[0] <= _double_click_seconds()
        and math.hypot(position[0] - last[1][0], position[1] - last[1][1])
        <= DOUBLE_CLICK_SLOP
    )

#: How long a drag waits before the next live solve, as a multiple of what the
#: last solve cost.  A movement that would come sooner is not applied and not
#: painted, so the view only ever shows solved positions; a cheap solve is paid
#: for on every movement, an expensive one is given room to keep the cursor
#: moving.
LIVE_SOLVE_COST = 1.2

#: The shortest live-solve wait, in seconds: a solve that costs almost nothing
#: still gets a small gap, so a burst of mouse events cannot pile up on it.
LIVE_SOLVE_FLOOR = 0.008

#: Default for "work the held axis out yourself" arguments.
_UNSET = object()

#: The global axes a held Shift+axis constrains to, as unit vectors.
GLOBAL_AXES = {
    "X": (1.0, 0.0, 0.0),
    "Y": (0.0, 1.0, 0.0),
    "Z": (0.0, 0.0, 1.0),
}

#: How closely the view may look along an axis before it can no longer be
#: followed on screen: ``cos(12 degrees)``.  Nearer than that a pixel of cursor
#: movement would become a leap of hundreds of units along the axis.
_AXIS_VIEW_LIMIT = 0.978

#: The tools that draw a chain, and so have a direction an axis can hold.
DRAW_TOOLS = ("line", "polyline")

#: The corner tools: they wait for two clicks on connected segments when no
#: pair is selected, and apply once after that pair.
CORNER_TOOLS = ("fillet", "chamfer")
CORNER_LABELS = {"fillet": "Fillet", "chamfer": "Chamfer"}

try:  # FreeCAD 1.1+ ships Qt6, 1.0 and older Qt5.
    _SHIFT_MODIFIER = QtCore.Qt.KeyboardModifier.ShiftModifier
    _CTRL_MODIFIER = QtCore.Qt.KeyboardModifier.ControlModifier
    _ALT_MODIFIER = QtCore.Qt.KeyboardModifier.AltModifier
    _META_MODIFIER = QtCore.Qt.KeyboardModifier.MetaModifier
except AttributeError:  # pragma: no cover - the Qt5 spelling
    _SHIFT_MODIFIER = QtCore.Qt.ShiftModifier
    _CTRL_MODIFIER = QtCore.Qt.ControlModifier
    _ALT_MODIFIER = QtCore.Qt.AltModifier
    _META_MODIFIER = QtCore.Qt.MetaModifier

try:  # The Delete key, in the same two spellings.
    _DELETE_KEY = QtCore.Qt.Key.Key_Delete
except AttributeError:  # pragma: no cover - the Qt5 spelling
    _DELETE_KEY = QtCore.Qt.Key_Delete

try:  # Copy and paste, in the same two spellings.
    _COPY_KEY = QtCore.Qt.Key.Key_C
    _PASTE_KEY = QtCore.Qt.Key.Key_V
except AttributeError:  # pragma: no cover - the Qt5 spelling
    _COPY_KEY = QtCore.Qt.Key_C
    _PASTE_KEY = QtCore.Qt.Key_V

try:  # The fold arrow and its alignment, in the newer Qt spelling.
    _ARROW_DOWN = QtCore.Qt.ArrowType.DownArrow
    _ARROW_RIGHT = QtCore.Qt.ArrowType.RightArrow
    _ALIGN_LEFT = QtCore.Qt.AlignmentFlag.AlignLeft
    _TEXT_BESIDE_ICON = QtCore.Qt.ToolButtonStyle.ToolButtonTextBesideIcon
    _ELEMENT_ROLE = QtCore.Qt.ItemDataRole.UserRole
    _CHECKED_STATE = QtCore.Qt.CheckState.Checked
    _UNCHECKED_STATE = QtCore.Qt.CheckState.Unchecked
    _USER_CHECKABLE = QtCore.Qt.ItemFlag.ItemIsUserCheckable
except AttributeError:  # pragma: no cover - the Qt5 spelling
    _ARROW_DOWN = QtCore.Qt.DownArrow
    _ARROW_RIGHT = QtCore.Qt.RightArrow
    _ALIGN_LEFT = QtCore.Qt.AlignLeft
    _TEXT_BESIDE_ICON = QtCore.Qt.ToolButtonTextBesideIcon
    _ELEMENT_ROLE = QtCore.Qt.UserRole
    _CHECKED_STATE = QtCore.Qt.Checked
    _UNCHECKED_STATE = QtCore.Qt.Unchecked
    _USER_CHECKABLE = QtCore.Qt.ItemIsUserCheckable

try:  # The 2D sketcher's dimension key.
    _D_KEY = QtCore.Qt.Key.Key_D
except AttributeError:  # pragma: no cover - the Qt5 spelling
    _D_KEY = QtCore.Qt.Key_D

#: (constraint type, button label, tool tip) for point based constraints.
POINT_CONSTRAINTS = (
    (
        "Coincident",
        "Coincident",
        "Make two selected points the same point, or put one selected point "
        "on a selected segment's line, arc's circle (the point can lie "
        "outside the drawn arc) or circle's edge",
    ),
    (
        "Distance",
        "Distance/Length",
        "Set the 3D distance between two selected points, or the length of a "
        "selected segment",
    ),
    (
        "Lock",
        "Lock",
        "Pin the selected points, segments, arcs and circles where they are "
        "now: a point where it is, a segment by both ends, an arc by its start, "
        "middle and end, a circle by its centre and rim. Press Lock again on "
        "locked geometry to unlock it",
    ),
    (
        "OnPlane",
        "Distance from sketch plane",
        "Set the signed distance from the sketch plane, along its normal, for "
        "the selected points and for every control point and end of the "
        "selected segments, arcs and circles: the plane the sketch was created "
        "on, which may be a selected face's plane and not the global XY plane. "
        "0 holds the points on the plane",
    ),
    ("AlignX", "Align X", "Give two selected points the same X coordinate"),
    ("AlignY", "Align Y", "Give two selected points the same Y coordinate"),
    ("AlignZ", "Align Z", "Give two selected points the same Z coordinate"),
    (
        "Symmetric",
        "Symmetric",
        "Make the first two selected points symmetric about the third, which is "
        "picked last and becomes their midpoint; with a segment selected, "
        "mirror two points about its line instead, or mirror the first "
        "selected line's ends about the second; with an X, Y or Z axis "
        "selected, mirror two points about that axis",
    ),
    (
        "PlaneDistanceXY",
        "Distance XY",
        "Set the signed distance from the global XY plane (pale yellow) for "
        "the selected points and for every control point and end of the "
        "selected segments, arcs and circles; 0 holds the points on the plane",
    ),
    (
        "PlaneDistanceXZ",
        "Distance XZ",
        "Set the signed distance from the global XZ plane (pale magenta) for "
        "the selected points and for every control point and end of the "
        "selected segments, arcs and circles; 0 holds the points on the plane",
    ),
    (
        "PlaneDistanceYZ",
        "Distance YZ",
        "Set the signed distance from the global YZ plane (pale cyan) for the "
        "selected points and for every control point and end of the selected "
        "segments, arcs and circles; 0 holds the points on the plane",
    ),
)

#: (constraint type, button label, tool tip) for the constraints on elements:
#: segments, and the two elements a Tangent can join.
SEGMENT_CONSTRAINTS = (
    (
        "Parallel",
        "Parallel",
        "Make two selected segments parallel, hold a segment parallel to a "
        "circle's plane, so both ends stay the same distance from it and the "
        "segment can slide in the plane; hold two circles' or arcs' plane "
        "normals parallel, or with an axis selected hold a circle's or arc's "
        "plane normal along it",
    ),
    (
        "Perpendicular",
        "Perpendicular",
        "Make two selected segments perpendicular and, when neither is tied "
        "into other geometry, bring their endless lines to one common point; "
        "where a segment and an arc, or two arcs, share a point or have ends "
        "joined by a Coincident, make their tangents square at the joint, so "
        "the joint decides which part of the arc is square; hold a "
        "segment square to a circle's plane, so it runs along the plane normal, "
        "keeps its length and can slide anywhere in the plane; hold plane "
        "normals square for two circles, or two arcs that do not meet, or with "
        "an axis selected hold a circle's or arc's plane normal square to it",
    ),
    (
        "Angle",
        "Angle",
        "Set the angle between two selected segments, which are brought to "
        "one common point when neither is tied into other geometry, between "
        "two circles' or arcs' plane normals, or between a selected circle "
        "or arc and an axis, measured from its plane normal",
    ),
    (
        "EqualLength",
        "Equal",
        "Give two or more selected segments the same length, two or more "
        "selected arcs or circles the same radius, or a selection with a "
        "segment the same length: a segment's straight length, an arc's "
        "length along its curve, and a circle's circumference",
    ),
    (
        "Tangent",
        "Tangent",
        "Make two selected elements leave a joint as one smooth line, or make "
        "a contiguous chain of selected segments and arcs smooth at every "
        "joint; touch a circle with a line, an arc or another circle. Two lines that "
        "do not meet at one point are made collinear instead: they come onto "
        "one endless line, each keeping its length. Two circles touch in one "
        "plane, and that plane is free to turn: drag a circle's points to "
        "pitch, roll or yaw the pair",
    ),
    (
        "Radius",
        "Radius",
        "Give the selected arc or circle this radius",
    ),
    (
        "Diameter",
        "Diameter",
        "Give the selected arc or circle this diameter (twice its radius)",
    ),
)

#: Button label per constraint kind, so a message can name the button that was
#: pressed instead of the type the constraint stores.
_CONSTRAINT_LABELS = {
    kind: label for kind, label, _tip in POINT_CONSTRAINTS + SEGMENT_CONSTRAINTS
}
#: Rows that only the axis path adds still get a name in the edit dialog.
_CONSTRAINT_LABELS.update(
    {
        "AngleAxis": "Angle to axis",
        "NormalAngleAxis": "Normal angle to axis",
        "NormalAngleElement": "Normal angle to element",
        "SymmetricLine": "Symmetric",
        "SymmetricAxis": "Symmetric",
        "EqualRadius": "Equal radius",
        "ArcMid": "Arc middle",
        "OnCircle": "On circle",
        "OnSegment": "On line",
        "OnArc": "On arc",
        "Collinear": "Collinear",
        "ClockAngle": "Clock angle",
    }
)


def _constraint_label(kind):
    """The button label for *kind*, or the kind itself when it has no button."""
    return _CONSTRAINT_LABELS.get(kind, kind)


def _prompt_quantity(
    parent, title, prompt, value, minimum, maximum, decimals=6, **options
):
    """Ask for one dimension value with a unit suffix dialog.

    Returns ``(converted value, accepted, unit suffix, name, expression)``, with
    the value in the sketch's own units: millimetres or degrees.  Replacing this
    function with a stub answers the prompt without a GUI; a stub may return
    the plain ``(value, accepted)`` pair, the three-tuple with a unit suffix, a
    four-tuple with a name, or the full five-tuple.
    """
    family = options.get("family") or quantity.family(options.get("kind", "Distance"))
    unit = options.get("unit")
    dialog = quantity.QuantityDialog(
        parent,
        title,
        prompt,
        value,
        family_name=family,
        unit=unit,
        minimum=minimum,
        maximum=maximum,
        decimals=decimals,
        name=options.get("name", ""),
        expression=options.get("expression", ""),
        used_names=options.get("used_names", ()),
        evaluator=options.get("evaluator"),
        suggestions=options.get("suggestions", ()),
    )
    if not dialog.exec():
        return 0.0, False, dialog.unit(), dialog.name(), dialog.expression()
    return (
        dialog.value(),
        True,
        dialog.unit(),
        dialog.name(),
        dialog.expression(),
    )


def _prompt_helix(parent, title, params, options=None, validate=None):
    """Ask for the helix or spiral values; returns ``(values, action)``.

    *action* is ``"ok"``, ``"repick"`` or ``"cancel"``.  Replacing this
    function with a stub answers the dialog without a GUI; a stub may return
    ``(values, action)``, a plain values dictionary (taken as OK), or ``None``
    (taken as cancel).
    """
    dialog = helixdialog.HelixDialog(
        parent, title, params, options=options, validate=validate
    )
    if not dialog.exec():
        return None, dialog.action()
    return dialog.values(), dialog.action()


def _prompt_name(parent, title, prompt, name="", used_names=()):
    """Ask for a constraint name; returns ``(name, accepted)``."""
    dialog = quantity.NameDialog(
        parent, title, prompt, name=name, used_names=used_names
    )
    if not dialog.exec():
        return "", False
    return dialog.name(), True


#: How close a click has to be to an origin axis line to pick it, in pixels.
#: The same reach as a segment: the lines are drawn just as thin.
AXIS_TOLERANCE = 8.0


def _point_line_distance(point, start, end):
    """Distance from *point* to the endless line through *start* and *end*."""
    dx = float(end[0]) - float(start[0])
    dy = float(end[1]) - float(start[1])
    span = dx * dx + dy * dy
    if span < 1e-12:
        return math.hypot(point[0] - start[0], point[1] - start[1])
    return abs(dy * (point[0] - start[0]) - dx * (point[1] - start[1])) / math.sqrt(
        span
    )


_INSTRUCTIONS = {
    None: (
        "Choose Polyline, Line, Arc 3P, Centre Arc, Circle, Circle 3P or Point "
        "on the 3D Sketch geometry toolbar to draw. Click a point, a segment, "
        "an arc or a circle to select it (Ctrl+click "
        "adds to the selection), then press a constraint button on the 3D "
        "Sketch point constraints or line constraints toolbar. Drag on empty space "
        "to select elements in a box: left to right selects what is fully "
        "inside, and right to left also selects what touches the box. Ctrl+drag "
        "adds the box to the selection. Select one segment "
        "and press D to set its length, or two points to set the distance "
        "between them, as in the 2D sketcher. Press Delete to remove "
        "the selected geometry. Dragging a selected point, segment, arc or "
        "circle takes the whole selection with it. Press Construction to turn "
        "the selection into scaffolding: it is "
        "drawn blue and dashed and left out of the sketch's shape, but it is "
        "solved and constrained like the rest; with nothing selected it is the "
        "drawing mode, so what you draw next is construction too. Hold Shift+X, "
        "Shift+Y or Shift+Z to drag along that global axis; a snap is ringed "
        "while you drag. Snap View puts a new point in the plane that faces "
        "the camera, at the depth of the last point picked or drawn, or of the "
        "sketch origin. The origin axes are references too: click one, then "
        "Coincident or Distance ties a point to it, and Parallel, Perpendicular "
        "or Angle ties a segment to it. Coincident also puts one point on a "
        "segment, arc or circle when one of those is selected with the point. "
        "Symmetric takes three points, or two "
        "points and a mirror segment; with two segments, the first selected "
        "line's ends mirror about the second. With an X, Y or Z axis selected, "
        "two points mirror about that axis. Press Group to bind the selected "
        "geometry into one rigid group: its elements keep their relative "
        "positions, sizes and shapes, and dragging any member moves the whole "
        "group freely in 3D until constraints hold it. Double-click a grouped "
        "element to select its whole group. Groups are drawn in "
        "purple inside a dashed purple boundary. Press Ungroup to remove the "
        "boundary of every group the selection touches. Press Ctrl+C to copy "
        "the selected geometry and Ctrl+V to paste an unconstrained copy. "
        "Geometry imported from another object starts locked with Lock "
        "constraints; select it and press Lock to unlock it for editing. "
        "Select one line, arc or B-spline and one of its end points, then "
        "press 3D Trimex to extend it by a positive amount or trim it by a "
        "negative amount, with a live preview. Press 3D Knot to open a "
        "floating dialog: choose a knot type, tightness factor and size, then "
        "press OK to create a B-spline knot in free space at the sketch origin."
    ),
    "line": (
        "Line: click two points to place one segment. The first point lands "
        "on the sketch plane, or where the active snap puts it; the second "
        "lands across the view from it, so a tilted view can leave the plane. Hold Shift+X, Shift+Y or Shift+Z to "
        "draw parallel to that global axis, or Shift+P to draw at right angles "
        "to the sketch plane. A snap is ringed where the point "
        "will land. Escape or a right click ends the tool."
    ),
    "arc": (
        "Arc 3P: click one end point, then the other end, then the point that "
        "bulges the arc. The third point is pulled onto the perpendicular from "
        "the line between the ends, across the view, so the arc bulges the way "
        "you see it; a point or plane snap puts the third point exactly where "
        "the snap says instead. With two points selected, pressing Arc 3P takes "
        "them as the ends, so only the click that bulges the arc is left. "
        "Escape or a right click ends the tool."
    ),
    "arc_centre": (
        "Centre Arc: click the centre, then the first rim point, then the second "
        "rim point. The centre and the first rim give the radius; an empty "
        "second click is pulled onto the same circle, so it only sets the other "
        "end, while a point you click must already be on that circle. The "
        "three points fix the plane, so the arc can lie in any plane in space, "
        "and it takes the shorter way round. The centre is a reference click: "
        "it is not added as a point, and the arc keeps its three points. "
        "Escape or a right click ends the tool."
    ),
    "circle": (
        "Circle: click the centre point, then a point that gives the radius. "
        "The second click is aimed across the view, so the circle faces you; a "
        "point or plane snap puts the radius point exactly where the snap says "
        "instead, and the circle's plane tilts just enough to keep it there. "
        "With Circle: Fix plane on, the second click is the rim point and a third "
        "click fixes the circle's plane: it is placed on the sketch plane, or "
        "where the active snap puts it, and must be off the line between the "
        "centre and the rim. The centre and rim give the radius; the third "
        "click sets the plane and does not add a point. The finished circle "
        "keeps a third control point, a quarter turn round its rim, so its "
        "plane shows in space. Escape or a right click ends the tool."
    ),
    "circle3": (
        "Circle 3P: click three points on the circle. The circle goes through "
        "all three, in the plane they span, so it is fully defined in 3D. The "
        "second and third points are placed across the view, so the circle "
        "faces you while you aim; a point or plane snap puts a point exactly "
        "where the snap says instead. The two extra rim points stay on the "
        "circle when it moves or is resized. Escape or a right click ends the "
        "tool."
    ),
    "polyline": (
        "Polyline: click point after point, the segments chain as you go. The "
        "first point lands on the sketch plane, or where the active snap puts "
        "it; each later point lands across the view from the last, so a tilted "
        "view can leave the plane. Hold "
        "Shift+X, Shift+Y or Shift+Z to draw parallel to that global axis, or "
        "Shift+P to draw at right angles to the sketch plane. A "
        "snap is ringed where the point will land. Escape or a right click ends "
        "the chain."
    ),
    "point": (
        "Point: click on the sketch plane or the active snap plane, where a "
        "snap is ringed. Escape or a right click ends the tool."
    ),
    "fillet": (
        "Fillet: round the corners of connected segments with arcs, as the 2D "
        "sketcher's fillet does. Select two segments, or a multi-selected open "
        "or closed chain of segments, and press Fillet; curved elements in the "
        "selection are ignored. Or press Fillet first and click two segments in "
        "turn; then type the radius. The arc is held tangent at both ends with "
        "a radius and a middle, so a fully constrained sketch stays fully "
        "constrained. Escape or a right click ends the tool."
    ),
    "chamfer": (
        "Chamfer: cut the corners of connected segments with straight edges, as "
        "the 2D sketcher's chamfer does. Select two segments, or a "
        "multi-selected open or closed chain of segments, and press Chamfer; "
        "curved elements in the selection are ignored. Or press Chamfer first "
        "and click two segments in turn; then type the distance. Escape or a "
        "right click ends the tool."
    ),
    "external": (
        "Import external geometry: select an edge, a face outline or a vertex of "
        "another object and press Import external geometry, or press it first "
        "and click the edge, face or vertex in the 3D view. The real external "
        "geometry becomes sketch elements you can select, constrain and toggle "
        "with Construction. Imported geometry is locked at its current position "
        "with Lock constraints. Select it and press Lock to unlock it for "
        "editing. Copy it with Ctrl+C and paste it with Ctrl+V to get an "
        "unconstrained copy you can move. Whole solids and "
        "shells are refused by this tool; use Create silhouette for a projected "
        "outline. Escape or a right click ends the tool."
    ),
    "silhouette": (
        "Create silhouette: select one solid, several solids or faces and press "
        "Create silhouette, or press it first and select the objects in the 3D "
        "view or the tree view. The tool projects them flat to the current view "
        "at the depth of the centre of the selection. Overlapping projections "
        "merge into one outline; separate projections become separate "
        "silhouettes. Holes are included. Each silhouette and hole is listed in "
        "a floating dialog: keep its box ticked or untick it to remove it, or "
        "click its preview line in the 3D view. Unticking an outline also removes "
        "its holes. Press Finalize silhouette in the dialog to add the accepted "
        "geometry to the sketch as one rigid group. Press Cancel silhouette, "
        "Escape, a right click or the toolbar button again to cancel."
    ),
}

def tool_tip(tool):
    """The toolbar tooltip for the element creation tool *tool*."""
    return _INSTRUCTIONS[tool]


# -- event plumbing ------------------------------------------------------------
#
# FreeCAD offers two ways to listen to the 3D view, and they hand the callback
# different things:
#
# * ``addEventCallbackPivy(coin.SoMouseButtonEvent.getClassTypeId(), cb)`` passes
#   an SoEventCallback: ``cb.getEvent().getButton()``, an int.
# * ``addEventCallback("SoMouseButtonEvent", cb)`` passes a plain dict:
#   ``cb["Button"] == "BUTTON1"``.
#
# Both are normalised here, and the Pivy form is preferred because it is the one
# FreeCAD's own Draft and CAM tools use.

#: Coin event classes per listener, and their names for the string callback form.
_EVENT_CLASSES = {
    "mouse": coin.SoMouseButtonEvent,
    "move": coin.SoLocation2Event,
    "key": coin.SoKeyboardEvent,
}

_EVENT_TYPES = {
    "mouse": "SoMouseButtonEvent",
    "move": "SoLocation2Event",
    "key": "SoKeyboardEvent",
}


def _event_of(info):
    """The underlying event of either callback flavour."""
    getter = getattr(info, "getEvent", None)
    return getter() if callable(getter) else info


def _ctrl_down(event=None):
    """Whether Ctrl is held, in the order FreeCAD itself asks the question.

    The Sketcher tests Qt's modifier state, so that is tried first, and the
    click event's own flag and the physical key state follow: the mouse callback
    of the 3D view has been seen to arrive with no Ctrl reported at all, and a
    selection that depended on that alone could not add a second element.
    """
    try:
        modifiers = QtWidgets.QApplication.keyboardModifiers()
        if modifiers & _CTRL_MODIFIER:
            return True
    except Exception:  # pragma: no cover - no Qt, or no modifiers to read
        pass
    try:
        if event is not None and event.wasCtrlDown():
            return True
    except Exception:  # pragma: no cover - the dict flavour has no method
        pass
    try:
        import ctypes

        if ctypes.windll.user32.GetAsyncKeyState(0x11) & 0x8000:
            return True
    except Exception:  # pragma: no cover - not Windows, or no ctypes
        pass
    return False


def _mouse_details(info):
    """``(button, state, (x, y), ctrl)`` from either callback flavour."""
    event = _event_of(info)
    if isinstance(event, dict):
        button = str(event.get("Button", ""))
        state = str(event.get("State", ""))
        position = event.get("Position") or (0.0, 0.0)
        ctrl = bool(event.get("Ctrl", False)) or _ctrl_down()
    else:
        button = "BUTTON{}".format(int(event.getButton()))
        state = "DOWN" if event.getState() == coin.SoMouseButtonEvent.DOWN else "UP"
        position = event.getPosition()
        ctrl = _ctrl_down(event)
    return button, state, (float(position[0]), float(position[1])), ctrl


def _mark_handled(info):
    """Consume the event so FreeCAD does not also act on it.

    Without this, a left button press that starts a point drag also starts
    FreeCAD's own selection box, and the viewer then keeps the mouse motion for
    itself instead of passing it on to the sketch.
    """
    setter = getattr(info, "setHandled", None)
    if callable(setter):
        try:
            setter()
            return
        except Exception:  # pragma: no cover - defensive
            return
    if isinstance(info, dict):
        try:
            info["Handled"] = True
        except Exception:  # pragma: no cover - defensive
            pass


def _screen_box_bounds(first, second):
    """Normalised ``(left, top, right, bottom)`` of a screen box."""
    x1, x2 = sorted((float(first[0]), float(second[0])))
    y1, y2 = sorted((float(first[1]), float(second[1])))
    return (x1, y1, x2, y2)


def _mouse_position(info):
    """The cursor position in pixels, from either callback flavour."""
    event = _event_of(info)
    if isinstance(event, dict):
        position = event.get("Position")
        if position is None:
            position = (event.get("X", 0.0), event.get("Y", 0.0))
    else:
        position = event.getPosition()
    return (float(position[0]), float(position[1]))


def _is_key(info, name, coin_key):
    """True for a press of *name*, in either callback flavour of key events."""
    event = _event_of(info)
    if isinstance(event, dict):
        return (
            str(event.get("Key", "")).upper() == name
            and str(event.get("State", "DOWN")).upper() != "UP"
        )
    if event.getKey() != coin_key:
        return False
    return getattr(event, "getState", lambda: None)() == coin.SoKeyboardEvent.DOWN


def _key_target(watched=None):
    """The widget a key was aimed at: the one with the focus, else *watched*.

    Qt hands a key up to a parent when the widget that had it ignores the key -
    a read-only text box such as the report view does exactly that - so the
    event's own target is not always what the key was for, and the focus is.
    """
    application = QtWidgets.QApplication.instance()
    focus = application.focusWidget() if application is not None else None
    if focus is not None:
        try:
            # A closed dialog can leave Qt's focus pointer on one of its
            # hidden children; a hidden widget is not editing text.
            if not focus.isVisible():
                focus = None
        except Exception:  # pragma: no cover - defensive
            pass
    return focus if focus is not None else watched


#: The widgets whose Delete edits text, the panel's own and FreeCAD's alike.
_TEXT_WIDGETS = (
    QtWidgets.QLineEdit,
    QtWidgets.QTextEdit,
    QtWidgets.QPlainTextEdit,
    QtWidgets.QAbstractSpinBox,
    QtWidgets.QComboBox,
)


def _takes_text_editing(watched=None):
    """Whether Delete belongs to a text field rather than to the sketch.

    The panel's own fields - the coordinate boxes, and the spin boxes of the
    value dialogs - take Delete as "remove the character at the cursor", and so
    do FreeCAD's own text widgets: the Python console and the report view.  The
    key goes to them untouched.

    Both the widget the event reached and the one with the focus are asked: Qt
    hands a key the widget ignored up to a parent, and a text box is exactly a
    widget that ignores Delete.  Qt hands the key to the line edit inside a spin
    box, so both kinds are named.
    """
    return any(isinstance(target, _TEXT_WIDGETS) for target in (watched, _key_target()))


def _no_command_modifier(event):
    """Whether Ctrl, Alt and Meta are all up, so the key is a plain one."""
    try:
        modifiers = event.modifiers()
    except Exception:  # pragma: no cover - an event without them
        return True
    return not (modifiers & (_CTRL_MODIFIER | _ALT_MODIFIER | _META_MODIFIER))


def _ctrl_only(event):
    """Whether Ctrl alone is held, as Ctrl+C and Ctrl+V ask."""
    try:
        modifiers = event.modifiers()
    except Exception:  # pragma: no cover - an event without them
        return False
    if not (modifiers & _CTRL_MODIFIER):
        return False
    return not (modifiers & (_SHIFT_MODIFIER | _ALT_MODIFIER | _META_MODIFIER))


def _command_modifier_held():
    """Whether Ctrl, Alt or Meta is held now, as Qt sees the keyboard.

    A Coin key event carries no modifier state, so the view's own D road asks
    Qt: Ctrl+D and Alt+D stay FreeCAD's there too, as they are for the
    application filter.
    """
    application = QtWidgets.QApplication.instance()
    if application is None:
        return False
    try:
        modifiers = application.keyboardModifiers()
    except Exception:  # pragma: no cover - an old Qt
        return False
    return bool(modifiers & (_CTRL_MODIFIER | _ALT_MODIFIER | _META_MODIFIER))


def _dialog_open():
    """Whether a modal dialog is in front, such as a value prompt."""
    application = QtWidgets.QApplication.instance()
    if application is None:
        return False
    try:
        return application.activeModalWidget() is not None
    except Exception:  # pragma: no cover - an old Qt
        return False


class _KeyFilter(QtCore.QObject):
    """The panel's own key log, and the shortcuts that end or remove things.

    The 3D view does not always deliver key events to the sketch's callbacks, so
    keys are read here, before any widget sees them. Every key that goes down or
    up is told to *on_key*, which is what the Shift+X/Y/Z axis constraint is
    built on: the axis has to be known while the button is held, when the view
    already has its own grip on the mouse. Escape is swallowed on top of that
    while there is a tool to end; otherwise FreeCAD gets it and closes the panel,
    which is what Escape does in the 2D sketcher too. Delete, on the other hand,
    is always the panel's while it is open: it removes the selection, and a
    Delete that reached FreeCAD would take the selected document object, the
    whole sketch. It is left alone only while a text field is being edited,
    where it belongs to the field. D, the 2D sketcher's dimension key, is the
    panel's in the same way: it acts on the selection rather than typing a
    letter into the sketch, and a text field keeps its own.
    """

    def __init__(
        self,
        callback,
        on_key=None,
        on_delete=None,
        on_dimension=None,
        on_copy=None,
        on_paste=None,
    ):
        super().__init__()
        self.callback = callback
        self.on_key = on_key
        self.on_delete = on_delete
        self.on_dimension = on_dimension
        self.on_copy = on_copy
        self.on_paste = on_paste

    def eventFilter(self, watched, event):  # noqa: N802 - Qt's spelling
        try:
            kind = event.type()
            if kind == QtCore.QEvent.Type.ShortcutOverride:
                # Qt asks the window before it runs a shortcut.  Claim Delete
                # here while the panel is open, so FreeCAD's own Delete action
                # cannot take the open sketch or its shape mirror from the
                # tree.  The key press still arrives for a text box to edit
                # its text, and the key press branch below handles the rest.
                if event.key() == _DELETE_KEY and self.on_delete is not None:
                    event.accept()
                    return True
            if kind in (
                QtCore.QEvent.Type.KeyPress,
                QtCore.QEvent.Type.KeyRelease,
            ):
                if self.on_key is not None and not event.isAutoRepeat():
                    self.on_key(event.key(), kind == QtCore.QEvent.Type.KeyPress)
                if (
                    kind == QtCore.QEvent.Type.KeyPress
                    and event.key() == QtCore.Qt.Key.Key_Escape
                    and self.callback()
                ):
                    return True
                if (
                    kind == QtCore.QEvent.Type.KeyPress
                    and event.key() == _DELETE_KEY
                    and self.on_delete is not None
                    and not _takes_text_editing(_key_target(watched))
                ):
                    # Delete is the panel's while it is open: passed on, FreeCAD
                    # would take the selected document object, the whole sketch.
                    # A key held down is one press, not a run of deletes.
                    if not event.isAutoRepeat():
                        self.on_delete(watched)
                    return True
                if (
                    kind == QtCore.QEvent.Type.KeyPress
                    and event.key() == _COPY_KEY
                    and self.on_copy is not None
                    and _ctrl_only(event)
                    and not _takes_text_editing(_key_target(watched))
                    and not _dialog_open()
                ):
                    if event.isAutoRepeat() or self.on_copy():
                        return True
                if (
                    kind == QtCore.QEvent.Type.KeyPress
                    and event.key() == _PASTE_KEY
                    and self.on_paste is not None
                    and _ctrl_only(event)
                    and not _takes_text_editing(_key_target(watched))
                    and not _dialog_open()
                ):
                    if event.isAutoRepeat() or self.on_paste():
                        return True
                if (
                    kind == QtCore.QEvent.Type.KeyPress
                    and event.key() == _D_KEY
                    and self.on_dimension is not None
                    and not _takes_text_editing(_key_target(watched))
                    and _no_command_modifier(event)
                    and not _dialog_open()
                ):
                    # D is the 2D sketcher's dimension key: one segment gives
                    # its length, two points the distance between them.  A
                    # held key is one dimension, not a run of dialogs, and the
                    # repeat is still swallowed so FreeCAD never sees it.  A
                    # handler that declines the key leaves it to FreeCAD.
                    if event.isAutoRepeat() or self.on_dimension():
                        return True
            elif kind in (
                QtCore.QEvent.Type.WindowDeactivate,
                QtCore.QEvent.Type.ApplicationDeactivate,
            ):
                # Keys released while another window has the focus never
                # arrive: forget everything rather than stay stuck on an axis.
                if self.on_key is not None:
                    self.on_key(None, False)
        except Exception:  # pragma: no cover - defensive
            pass
        return False


def _defer(callback, milliseconds=0):
    """Run *callback* from the event loop, not inside the event being handled."""
    try:
        QtCore.QTimer.singleShot(milliseconds, callback)
    except Exception:  # pragma: no cover - no Qt event loop
        callback()


def _close_context_menu():
    """Close the right-click menu, if this click opened one.

    FreeCAD opens the menu on the release, after the panel has ended the tool;
    closing it here leaves the click meaning "end the chain" and nothing else.
    """
    try:
        application = QtWidgets.QApplication.instance()
        if application is None:
            return
        # Only a menu: a popup of a combo box or a spin box belongs to the
        # panel, not to the view's right click.  The menu is looked up among
        # the top-level widgets because the active view keeps the activation,
        # so ``activePopupWidget`` can be empty while the menu is on screen.
        for widget in application.topLevelWidgets():
            if isinstance(widget, QtWidgets.QMenu) and widget.isVisible():
                widget.close()
    except Exception:  # pragma: no cover - no application, or it is going away
        pass


def _view():
    return FreeCADGui.ActiveDocument.ActiveView


def _belongs_to_sketch(obj, sketch):
    """True when *obj* is *sketch* or the Part feature that mirrors it."""
    if obj is sketch:
        return True
    try:
        return core.sketch_of_carrier(obj) is sketch
    except Exception:
        return False


class _DocumentWatcher:
    """Tells the open panel when undo or redo moves the ground under it.

    FreeCAD calls these slots on every document observer.  The panel only
    listens for the two that change history, and only for the document it
    edits; teardown removes the observer again, so a closed panel never hears
    anything.
    """

    def __init__(self, panel):
        self.panel = panel

    def _follows(self, document):
        return (
            document is not None
            and document is getattr(self.panel.obj, "Document", None)
        )

    def slotUndoDocument(self, document):
        if self._follows(document):
            self.panel._follow_document()

    def slotRedoDocument(self, document):
        if self._follows(document):
            self.panel._follow_document()


class _ExternalSelectionWatcher:
    """Import external geometry or collect silhouette picks while the tool waits.

    While the Import external geometry tool is active the panel leaves clicks
    in the 3D view to FreeCAD, so FreeCAD's own selection chooses the real
    external edge, face or vertex.  This observer hears that selection and
    imports it; the tool stays active for more picks until Escape or a right
    click, as the 2D sketcher's external geometry tool does.  The Create
    silhouette tool also leaves picks to FreeCAD: this observer hears each
    selection change and shows a fresh silhouette preview for the selected
    solids or faces.
    """

    def __init__(self, panel):
        self.panel = panel
        self._pending = False

    def _queue(self):
        panel = self.panel
        if self._pending or panel._closed or panel.tool not in (
            "external",
            "silhouette",
        ):
            return
        self._pending = True
        _defer(self._run)

    def _run(self):
        self._pending = False
        panel = self.panel
        if panel._closed or panel.tool not in ("external", "silhouette"):
            return
        if panel.tool == "silhouette":
            panel._silhouette_selection_changed()
            return
        shapes, skipped = panel._external_shapes_from_selection()
        if not shapes:
            if skipped:
                panel._set_note(
                    "Select an edge, a face or a vertex of another object, not "
                    "the sketch itself."
                )
            return
        if panel._import_external_shapes(shapes, skipped):
            panel._clear_external_selection()

    def addSelection(self, document, object, element="", position=None):
        self._queue()

    def removeSelection(self, document, object, element=None, position=None):
        pass

    def setSelection(self, document):
        self._queue()

    def clearSelection(self, document=None):
        pass


class SilhouetteReviewDialog(QtWidgets.QDialog):
    """Floating dialog to keep or remove silhouette loops before finalizing."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("silhouetteReviewDialog")
        self.setWindowTitle("Finalize silhouette as one group")
        self.setModal(False)
        layout = QtWidgets.QVBoxLayout(self)
        prompt = QtWidgets.QLabel(
            "Keep or remove each silhouette and hole. Unticked loops are left "
            "out. Finalizing adds the kept loops to the sketch as one rigid group."
        )
        prompt.setWordWrap(True)
        layout.addWidget(prompt)
        self.loop_list = QtWidgets.QListWidget()
        self.loop_list.setObjectName("silhouetteList")
        self.loop_list.setToolTip(
            "Tick a silhouette or hole to keep it in the final sketch, or untick "
            "it to remove it. Unticking an outline also removes its holes. "
            "Clicking a preview line in the 3D view toggles its row too"
        )
        self.loop_list.setMinimumHeight(110)
        layout.addWidget(self.loop_list, 1)
        buttons = QtWidgets.QHBoxLayout()
        self.finalize_button = QtWidgets.QPushButton("Finalize silhouette")
        self.finalize_button.setToolTip(
            "Add the accepted silhouettes and holes to the sketch as one rigid "
            "group on the silhouette plane"
        )
        self.finalize_button.setDefault(True)
        buttons.addWidget(self.finalize_button)
        self.cancel_button = QtWidgets.QPushButton("Cancel silhouette")
        self.cancel_button.setToolTip("Discard the preview and add nothing")
        buttons.addWidget(self.cancel_button)
        layout.addLayout(buttons)
        self.resize(420, 280)


class ScaleGroupDialog(QtWidgets.QDialog):
    """Floating dialog to scale selected geometry with a live preview."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("scaleGroupDialog")
        self.setWindowTitle("Scale selection")
        self.setModal(False)
        layout = QtWidgets.QVBoxLayout(self)
        self.prompt_label = QtWidgets.QLabel(
            "Scale the selected geometry about the anchor point. Uniform uses one "
            "factor; non-uniform uses one factor per axis."
        )
        self.prompt_label.setWordWrap(True)
        layout.addWidget(self.prompt_label)

        anchor_box = QtWidgets.QGroupBox("Anchor point (stays fixed)")
        anchor_layout = QtWidgets.QVBoxLayout(anchor_box)
        anchor_row = QtWidgets.QHBoxLayout()
        self.anchor_x = QtWidgets.QDoubleSpinBox()
        self.anchor_y = QtWidgets.QDoubleSpinBox()
        self.anchor_z = QtWidgets.QDoubleSpinBox()
        for label, spin in zip("XYZ", (self.anchor_x, self.anchor_y, self.anchor_z)):
            spin.setRange(-1.0e9, 1.0e9)
            spin.setDecimals(6)
            spin.setSingleStep(1.0)
            anchor_row.addWidget(QtWidgets.QLabel(label))
            anchor_row.addWidget(spin)
        anchor_layout.addLayout(anchor_row)
        self.reset_anchor_button = QtWidgets.QPushButton("Use selection centre")
        self.reset_anchor_button.setToolTip(
            "Put the anchor back at the centre of the selected geometry"
        )
        anchor_layout.addWidget(self.reset_anchor_button)
        layout.addWidget(anchor_box)

        mode_box = QtWidgets.QGroupBox("Scale type")
        mode_layout = QtWidgets.QHBoxLayout(mode_box)
        self.uniform_button = QtWidgets.QRadioButton("Uniform")
        self.nonuniform_button = QtWidgets.QRadioButton("Non-uniform")
        self.uniform_button.setChecked(True)
        mode_layout.addWidget(self.uniform_button)
        mode_layout.addWidget(self.nonuniform_button)
        layout.addWidget(mode_box)

        factor_box = QtWidgets.QGroupBox("Factors")
        factor_layout = QtWidgets.QFormLayout(factor_box)
        self.factor_spin = QtWidgets.QDoubleSpinBox()
        self.x_spin = QtWidgets.QDoubleSpinBox()
        self.y_spin = QtWidgets.QDoubleSpinBox()
        self.z_spin = QtWidgets.QDoubleSpinBox()
        for spin in (self.factor_spin, self.x_spin, self.y_spin, self.z_spin):
            spin.setRange(0.001, 100000.0)
            spin.setDecimals(6)
            spin.setSingleStep(0.1)
            spin.setValue(1.0)
        self.factor_label = QtWidgets.QLabel("Uniform factor")
        self.x_label = QtWidgets.QLabel("X factor")
        self.y_label = QtWidgets.QLabel("Y factor")
        self.z_label = QtWidgets.QLabel("Z factor")
        factor_layout.addRow(self.factor_label, self.factor_spin)
        factor_layout.addRow(self.x_label, self.x_spin)
        factor_layout.addRow(self.y_label, self.y_spin)
        factor_layout.addRow(self.z_label, self.z_spin)
        self.axes_combo = QtWidgets.QComboBox()
        self.axes_combo.addItems(["Selection axes", "World axes"])
        self.axes_combo.setToolTip(
            "The three directions the non-uniform factors apply along"
        )
        factor_layout.addRow("Axes", self.axes_combo)
        layout.addWidget(factor_box)

        self.message_label = QtWidgets.QLabel()
        self.message_label.setWordWrap(True)
        layout.addWidget(self.message_label)

        buttons = QtWidgets.QHBoxLayout()
        self.apply_button = QtWidgets.QPushButton("Apply scale")
        self.apply_button.setToolTip(
            "Apply the scale to the selected geometry in one undo step"
        )
        self.apply_button.setDefault(True)
        buttons.addWidget(self.apply_button)
        self.cancel_button = QtWidgets.QPushButton("Cancel scale")
        self.cancel_button.setToolTip(
            "Close the dialog and leave the sketch unchanged"
        )
        buttons.addWidget(self.cancel_button)
        layout.addLayout(buttons)
        self.resize(460, 420)


class TrimexDialog(QtWidgets.QDialog):
    """Floating dialog to extend or trim selected geometry with a live preview."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("trimexDialog")
        self.setWindowTitle("3D Trimex")
        self.setModal(False)
        layout = QtWidgets.QVBoxLayout(self)
        self.prompt_label = QtWidgets.QLabel(
            "Select one open line, arc or B-spline and one of its end points, "
            "or select just the end point. Enter a positive length to extend "
            "the selected end along its tangent, or a negative length to trim "
            "it by that length."
        )
        self.prompt_label.setWordWrap(True)
        layout.addWidget(self.prompt_label)
        amount_box = QtWidgets.QGroupBox("Amount")
        amount_layout = QtWidgets.QHBoxLayout(amount_box)
        self.amount_spin = QtWidgets.QDoubleSpinBox()
        self.amount_spin.setRange(-1.0e9, 1.0e9)
        self.amount_spin.setDecimals(6)
        self.amount_spin.setSingleStep(0.5)
        self.amount_spin.setValue(1.0)
        self.amount_spin.setToolTip(
            "A positive amount extends the selected end; a negative amount trims it"
        )
        amount_layout.addWidget(self.amount_spin)
        layout.addWidget(amount_box)
        self.message_label = QtWidgets.QLabel()
        self.message_label.setWordWrap(True)
        layout.addWidget(self.message_label)
        buttons = QtWidgets.QHBoxLayout()
        self.apply_button = QtWidgets.QPushButton("Apply Trimex")
        self.apply_button.setToolTip(
            "Apply the extension or trim to the selected geometry in one undo step"
        )
        self.apply_button.setDefault(True)
        buttons.addWidget(self.apply_button)
        self.cancel_button = QtWidgets.QPushButton("Cancel Trimex")
        self.cancel_button.setToolTip(
            "Close the dialog and leave the sketch unchanged"
        )
        buttons.addWidget(self.cancel_button)
        layout.addLayout(buttons)
        self.resize(440, 230)


class KnotDialog(QtWidgets.QDialog):
    """Floating dialog to create or edit a B-spline knot in free space."""

    _CREATE_PROMPT = (
        "Choose the knot type, its tightness factor and its size. "
        "The B-spline knot is created in free space at the sketch origin."
    )
    _EDIT_PROMPT = (
        "Change the knot type, tightness factor, size or ends. "
        "Press OK to update the existing B-spline in place."
    )

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("knotDialog")
        self.setWindowTitle("3D Knot")
        self.setModal(False)
        layout = QtWidgets.QVBoxLayout(self)
        self.prompt_label = QtWidgets.QLabel(self._CREATE_PROMPT)
        self.prompt_label.setWordWrap(True)
        layout.addWidget(self.prompt_label)
        form = QtWidgets.QFormLayout()
        self.type_combo = QtWidgets.QComboBox()
        for kind, label in core.KNOT_TYPES:
            self.type_combo.addItem(label, kind)
        self.type_combo.setToolTip("The kind of knot to create")
        form.addRow("Knot type", self.type_combo)
        self.tightness_spin = QtWidgets.QDoubleSpinBox()
        self.tightness_spin.setRange(
            core.KNOT_MIN_TIGHTNESS, core.KNOT_MAX_TIGHTNESS
        )
        self.tightness_spin.setDecimals(3)
        self.tightness_spin.setSingleStep(0.1)
        self.tightness_spin.setValue(core.KNOT_DEFAULT_TIGHTNESS)
        self.tightness_spin.setToolTip(
            "Overhand knot: larger values make the knot deeper in 3D. "
            "Monkey's Fist: larger values spread the three coils wider around "
            "the ball"
        )
        form.addRow("Tightness factor", self.tightness_spin)
        self.size_spin = QtWidgets.QDoubleSpinBox()
        self.size_spin.setRange(core.KNOT_MIN_SIZE, core.KNOT_MAX_SIZE)
        self.size_spin.setDecimals(3)
        self.size_spin.setSingleStep(1.0)
        self.size_spin.setValue(core.KNOT_DEFAULT_SIZE)
        self.size_spin.setToolTip("The largest overall span of the knot")
        form.addRow("Size", self.size_spin)
        self.open_check = QtWidgets.QCheckBox("Open ends (two free ends)")
        self.open_check.setToolTip(
            "Leave the knot as an open B-spline with two free ends instead "
            "of a closed loop"
        )
        self.open_ends_check = self.open_check
        form.addRow("Ends", self.open_check)
        layout.addLayout(form)
        self.message_label = QtWidgets.QLabel()
        self.message_label.setWordWrap(True)
        layout.addWidget(self.message_label)
        buttons = QtWidgets.QHBoxLayout()
        buttons.addStretch(1)
        self.button_box = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.StandardButton.Ok
            | QtWidgets.QDialogButtonBox.StandardButton.Cancel
        )
        self.ok_button = self.button_box.button(
            QtWidgets.QDialogButtonBox.StandardButton.Ok
        )
        self.cancel_button = self.button_box.button(
            QtWidgets.QDialogButtonBox.StandardButton.Cancel
        )
        self.ok_button.setDefault(True)
        self.ok_button.setToolTip(
            "Create the knot B-spline in one undo step and close the dialog"
        )
        self.cancel_button.setToolTip(
            "Close the dialog and leave the sketch unchanged"
        )
        buttons.addWidget(self.button_box)
        layout.addLayout(buttons)
        self.resize(420, 240)

    def set_edit_mode(self, editing):
        """Show the dialog as a knot editor or as a knot creator."""
        if editing:
            self.setWindowTitle("Edit 3D Knot")
            self.prompt_label.setText(self._EDIT_PROMPT)
            self.ok_button.setToolTip(
                "Update the knot B-spline in one undo step and close the dialog"
            )
        else:
            self.setWindowTitle("3D Knot")
            self.prompt_label.setText(self._CREATE_PROMPT)
            self.ok_button.setToolTip(
                "Create the knot B-spline in one undo step and close the dialog"
            )

    def set_values(self, values=None, **kwargs):
        """Fill the controls from a dict of knot values or keyword values."""
        data = dict(values) if isinstance(values, dict) else {}
        data.update(kwargs)
        if data.get("kind") is not None:
            try:
                kind_id = core.knot_type_id(data["kind"])
            except ValueError:
                kind_id = None
            if kind_id is not None:
                index = self.type_combo.findData(kind_id)
                if index >= 0:
                    self.type_combo.setCurrentIndex(index)
        if data.get("tightness") is not None:
            self.tightness_spin.setValue(float(data["tightness"]))
        if data.get("size") is not None:
            self.size_spin.setValue(float(data["size"]))
        if data.get("open_ends") is not None:
            self.open_check.setChecked(bool(data["open_ends"]))

    def values(self):
        """The dialog's knot type, tightness factor, size and open-ends state."""
        return {
            "kind": self.type_combo.currentData()
            or core.KNOT_DEFAULT_TYPE,
            "tightness": float(self.tightness_spin.value()),
            "size": float(self.size_spin.value()),
            "open_ends": bool(self.open_check.isChecked()),
        }


class SketchTaskPanel:
    """Task panel that edits one ``Sketch3D`` object."""

    def __init__(self, obj):
        self.obj = obj
        self.view = None
        self.tool = None
        #: The corner tool waiting for the event loop to run its dialog, and
        #: the two segments it was scheduled for.
        self._corner_pending_tool = None
        self._corner_pending_segments = None
        self.construction_mode = False
        self.chain_last = None
        self.arc_ends = []
        self.arc_centre = None
        self.arc_centre_rim = None
        self.circle_centre = None
        self.circle_rims = []
        self.circle_plane_centre = None
        self.circle_plane_rim = None
        #: The last point the Point tool placed, as ``(index, spot)``, so Snap
        #: View can keep the next one at that depth.  Other tools read their
        #: own half-drawn geometry for the same thing.
        self._view_last_point = None
        #: Points the running drawing tool placed for an element it has not
        #: finished, as ``(index, spot)`` pairs.  Ending the tool before the
        #: element is complete removes the unused ones, so no orphan is left.
        self._draft_points = []
        self._watcher = None
        self._selection_watcher = None
        self.selected_points = []
        self.selected_segments = []
        self.selected_arcs = []
        self.selected_circles = []
        self.selected_helices = []
        self.selected_bsplines = []
        self.selected_ellipses = []
        #: The helix index whose source is being re-picked, or ``None``.
        self._helix_repick = None
        #: The source fields of the helix dialog that is open, or ``None``.
        self._helix_base = None
        #: The curve points shown as the helix dialog's live preview.
        self._helix_preview = None
        self._helix_preview_result = None
        #: ``(time, position, helix index)`` of the last helix press, for a
        #: double click that opens the edit dialog.
        self._last_helix_click = None
        #: ``(time, position, group id, hit)`` of the last grouped press, for a
        #: double click that selects the whole group.
        self._last_group_click = None
        #: ``(time, position, hit)`` of the last segment or arc press, for a
        #: double click that selects its contiguous chain.
        self._last_chain_click = None
        #: The arcs and circles in the order they were picked, as
        #: ``("Arc", index)`` or ``("Circle", index)`` pairs.  The first one a
        #: normal-angle pair names is the element that turns.
        self.selection_order = []
        self.selected_origin = False
        #: The origin axis picked as a reference: 0, 1, 2 for X, Y, Z, or None.
        self.selected_axis = None
        self._callbacks = []
        self._updating = False
        self._drag = None
        #: The empty-space press that may become a box selection drag.
        self._box_select = None
        self._render_manager = None
        self._last_redraw = None
        self._drag_apply_pending = False
        #: ``(key, fixed_points)`` kept between presses until the sketch changes.
        self._fixed_cache = None
        #: True while the D key's value dialog waits for the event loop.
        self._dimension_pending = False
        #: Last unit suffix picked in a dimension dialog, per unit family.
        self._value_units = {"Length": "mm", "Angle": "deg"}
        self._key_filter = None
        self._preview = (None, None, None, None)
        #: ``(left, top, right, bottom, crossing)`` of the drawn selection box.
        self._selection_box = None
        self._snap_marker = None
        self._keys_held = set()
        self._cursor = None
        #: Whether the last right press ended a tool, so its release is ours too.
        self._right_click_tool = False
        #: When that press happened, so a lost release cannot linger forever.
        self._right_click_time = 0.0
        self._hold_name = None
        self._hold_text = None
        self._status_before_hold = None
        self._note = None
        #: Copied sketch geometry, as a plain snapshot: pasting makes an
        #: unconstrained copy and never carries imported-geometry locks over.
        self._clipboard = None
        #: Silhouette review: the projected loops and which ones are accepted.
        self._silhouette_data = None
        self._silhouette_accepted = []
        self._silhouette_updating = False
        self._silhouette_click_swallow = False
        self._scale_group_id = None
        self._scale_info = None
        self._scale_preview = None
        self._scale_updating = False
        self._trimex_info = None
        self._trimex_preview = None
        self._trimex_updating = False
        self._knot_open = False
        #: The knot B-spline index the open dialog edits, or ``None`` when it
        #: creates a new knot.
        self._knot_edit_index = None
        #: ``(time, position, knot index)`` of the last knot click, for a
        #: double click that opens the edit dialog.
        self._last_knot_click = None
        self._closed = False

        self.form = QtWidgets.QWidget()
        self.form.setWindowTitle("3D Sketch")
        self._build_ui()
        self._update_ui()

    # -- construction ----------------------------------------------------------

    def _build_ui(self):
        layout = QtWidgets.QVBoxLayout(self.form)

        # The tool instructions sit under a fold header.  They start open the
        # first time, then stay the way the user left them.
        expanded = core.instructions_open()
        self.instructions_toggle = QtWidgets.QToolButton()
        self.instructions_toggle.setObjectName("instructionsToggle")
        self.instructions_toggle.setText("Instructions")
        self.instructions_toggle.setCheckable(True)
        self.instructions_toggle.setAutoRaise(True)
        self.instructions_toggle.setToolButtonStyle(_TEXT_BESIDE_ICON)
        self.instructions_toggle.setArrowType(
            _ARROW_DOWN if expanded else _ARROW_RIGHT
        )
        self.instructions_toggle.setToolTip(
            "Show or hide the instructions for the active tool"
        )
        self.instructions_toggle.setChecked(expanded)
        self.instructions_toggle.toggled.connect(self._instructions_toggled)
        layout.addWidget(self.instructions_toggle, 0, _ALIGN_LEFT)

        self.instructions = QtWidgets.QLabel()
        self.instructions.setWordWrap(True)
        self.instructions.setVisible(expanded)
        layout.addWidget(self.instructions)

        # Both checkboxes share one row, to keep the panel compact.
        options_row = QtWidgets.QHBoxLayout()
        options_row.setContentsMargins(0, 0, 0, 0)
        options_row.setSpacing(12)

        self.fix_plane_button = QtWidgets.QCheckBox("Circle: Fix plane")
        self.fix_plane_button.setToolTip(
            "When on, the Circle tool takes a third click that fixes the "
            "circle's plane. When off, two clicks make a circle that faces the "
            "view"
        )
        self.fix_plane_button.toggled.connect(self._fix_plane_toggled)
        options_row.addWidget(self.fix_plane_button)

        self.keep_corner_button = QtWidgets.QCheckBox("Fillet/Chamfer: keep corner")
        self.keep_corner_button.setToolTip(
            "Keep the corner as a construction point when a fillet rounds it or "
            "a chamfer cuts it. On by default. The point stays where the two legs "
            "meet, so the constraints and dimensions that use the corner stay "
            "attached. Off, the corner is deleted with its constraints; a fully constrained "
            "sketch keeps it when rows need it"
        )
        self.keep_corner_button.setChecked(core.keep_corner_option(self.obj))
        self.keep_corner_button.toggled.connect(self._keep_corner_toggled)
        options_row.addWidget(self.keep_corner_button)
        options_row.addStretch(1)
        layout.addLayout(options_row)

        element_box = QtWidgets.QGroupBox("Elements")
        element_layout = QtWidgets.QVBoxLayout(element_box)
        self.element_list = QtWidgets.QListWidget()
        self.element_list.setObjectName("elementList")
        self.element_list.setSelectionMode(
            QtWidgets.QAbstractItemView.SelectionMode.ExtendedSelection
        )
        self.element_list.setToolTip(
            "Every point, line, arc, circle and helix or spiral in the sketch. "
            "Click a row to select that element in the sketch; Ctrl+click or "
            "Shift+click adds more. Double-click a grouped element to select "
            "its whole group. Picks in the 3D view mark their rows here"
        )
        self.element_list.setMinimumHeight(96)
        self.element_list.setMaximumHeight(180)
        self.element_list.itemSelectionChanged.connect(
            self._element_list_selection_changed
        )
        self.element_list.itemDoubleClicked.connect(
            self._element_double_clicked
        )
        element_layout.addWidget(self.element_list)
        layout.addWidget(element_box)
        self._element_signature = None

        self.selection_label = QtWidgets.QLabel()
        layout.addWidget(self.selection_label)

        coordinates = QtWidgets.QGroupBox("Selected point")
        coordinate_layout = QtWidgets.QHBoxLayout(coordinates)
        self.coordinate_fields = []
        for axis in "XYZ":
            coordinate_layout.addWidget(QtWidgets.QLabel(axis))
            field = QtWidgets.QDoubleSpinBox()
            field.setRange(-1e6, 1e6)
            field.setDecimals(4)
            field.setSingleStep(1.0)
            field.valueChanged.connect(self._on_coordinates_edited)
            coordinate_layout.addWidget(field)
            self.coordinate_fields.append(field)
        coordinates.setEnabled(False)
        self.coordinate_group = coordinates
        layout.addWidget(coordinates)

        constraint_box = QtWidgets.QGroupBox("Constraints")
        constraint_layout = QtWidgets.QVBoxLayout(constraint_box)
        self.constraint_list = QtWidgets.QListWidget()
        self.constraint_list.setSelectionMode(
            QtWidgets.QAbstractItemView.SelectionMode.ExtendedSelection
        )
        self.constraint_list.setToolTip(
            "Click a constraint to select it. Hold Ctrl and click to add or "
            "remove one row, or hold Shift and click to select a range. "
            "Remove selected constraint removes every selected row."
        )
        constraint_layout.addWidget(self.constraint_list)
        self.constraint_list.itemDoubleClicked.connect(self._edit_constraint)
        constraint_buttons = QtWidgets.QHBoxLayout()
        self.edit_button = QtWidgets.QPushButton("Edit")
        self.edit_button.setToolTip(
            "Change the value of the selected constraint without deleting it "
            "(a double click on the row does the same)"
        )
        self.edit_button.clicked.connect(self._edit_constraint)
        constraint_buttons.addWidget(self.edit_button)
        self.rename_button = QtWidgets.QPushButton("Rename")
        self.rename_button.setToolTip(
            "Give the selected constraint a name, or change its name. A named "
            "valued constraint can be used as Constraints.<name> in an "
            "expression, or as Sketch.Constraints.<name> in another object or "
            "a spreadsheet"
        )
        self.rename_button.clicked.connect(self._rename_constraint)
        constraint_buttons.addWidget(self.rename_button)
        self.remove_button = QtWidgets.QPushButton("Remove selected constraint")
        self.remove_button.setToolTip(
            "Remove the selected constraint, or all selected constraints in "
            "one undo step"
        )
        self.remove_button.clicked.connect(self._remove_constraint)
        constraint_buttons.addWidget(self.remove_button)
        self.solve_button = QtWidgets.QPushButton("Solve")
        self.solve_button.clicked.connect(self._solve_now)
        constraint_buttons.addWidget(self.solve_button)
        constraint_layout.addLayout(constraint_buttons)
        self.redundant_button = QtWidgets.QCheckBox("Auto remove redundants")
        self.redundant_button.setToolTip(
            "When on, a new constraint the sketch already holds is removed at "
            "once, as the 2D sketcher's Auto remove redundants option does. "
            "The setting is saved with the sketch and is on by default"
        )
        self.redundant_button.setChecked(core.auto_remove_redundants(self.obj))
        self.redundant_button.toggled.connect(self._redundant_toggled)
        constraint_layout.addWidget(self.redundant_button)
        layout.addWidget(constraint_box)

        self._build_silhouette_dialog()
        self._build_scale_dialog()
        self._build_trimex_dialog()
        self._build_knot_dialog()

        self.status = QtWidgets.QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        layout.addStretch(1)

    def _build_silhouette_dialog(self):
        """Make the floating review dialog that sits outside the task panel."""
        dialog = SilhouetteReviewDialog(self.form)
        dialog.loop_list.itemChanged.connect(self._silhouette_item_changed)
        dialog.finalize_button.clicked.connect(self._finalize_silhouette)
        dialog.cancel_button.clicked.connect(self._cancel_silhouette)
        dialog.rejected.connect(self._cancel_silhouette)
        self.silhouette_dialog = dialog

    def _build_scale_dialog(self):
        """Make the floating Scale dialog outside the task panel layout."""
        dialog = ScaleGroupDialog(self.form)
        dialog.anchor_x.valueChanged.connect(self._scale_controls_changed)
        dialog.anchor_y.valueChanged.connect(self._scale_controls_changed)
        dialog.anchor_z.valueChanged.connect(self._scale_controls_changed)
        dialog.reset_anchor_button.clicked.connect(self._reset_scale_anchor)
        dialog.uniform_button.toggled.connect(self._scale_controls_changed)
        dialog.nonuniform_button.toggled.connect(self._scale_controls_changed)
        dialog.factor_spin.valueChanged.connect(self._scale_controls_changed)
        dialog.x_spin.valueChanged.connect(self._scale_controls_changed)
        dialog.y_spin.valueChanged.connect(self._scale_controls_changed)
        dialog.z_spin.valueChanged.connect(self._scale_controls_changed)
        dialog.axes_combo.currentIndexChanged.connect(self._scale_controls_changed)
        dialog.apply_button.clicked.connect(self._apply_scale)
        dialog.cancel_button.clicked.connect(self._cancel_scale)
        dialog.rejected.connect(self._cancel_scale)
        self.scale_dialog = dialog

    def _build_trimex_dialog(self):
        """Make the floating 3D Trimex dialog outside the task panel layout."""
        dialog = TrimexDialog(self.form)
        dialog.amount_spin.valueChanged.connect(self._trimex_controls_changed)
        dialog.apply_button.clicked.connect(self._apply_trimex)
        dialog.cancel_button.clicked.connect(self._cancel_trimex)
        dialog.rejected.connect(self._cancel_trimex)
        self.trimex_dialog = dialog

    def _build_knot_dialog(self):
        """Make the floating 3D Knot dialog outside the task panel layout."""
        dialog = KnotDialog(self.form)
        dialog.button_box.accepted.connect(self._apply_knot)
        dialog.button_box.rejected.connect(self._cancel_knot)
        dialog.rejected.connect(self._cancel_knot)
        self.knot_dialog = dialog

    # -- task panel protocol ---------------------------------------------------

    def open(self):
        """Hook the 3D view: own mouse picking, so no Draft or Snapper needed.

        FreeCAD calls this itself when the dialog opens; the guard keeps the
        callbacks from being installed twice when ``open_editor`` also calls it.
        """
        if self._callbacks:
            return
        self.view = _view()
        self._render_manager = self._find_render_manager()
        self._hook_events()
        self._selection_watcher = _ExternalSelectionWatcher(self)
        try:
            FreeCADGui.Selection.addObserver(self._selection_watcher)
        except Exception:
            # A build without a selection observer still imports the selection
            # chosen before the command is pressed.
            self._selection_watcher = None
        self._update_ui()
        # Follow undo and redo made outside the panel - the Undo command, the
        # menu, Ctrl+Z - because the panel reads the sketch to label it, and
        # history moving under it would leave the label telling the wrong story.
        self._watcher = _DocumentWatcher(self)
        App.addDocumentObserver(self._watcher)
        # The working planes belong to the editing session: show them now, and
        # hide them again whenever the panel goes away. FreeCAD does not always
        # route a closed task dialog through accept()/reject() - closing it from
        # code does not - but it always destroys the form widget.
        _set_editing(self.obj, True)
        self._install_key_filter()
        form = getattr(self, "form", None)
        if form is not None:
            try:
                form.destroyed.connect(lambda *_args: self._on_form_destroyed())
            except Exception:  # pragma: no cover - an old Qt without the signal
                pass

    def _on_form_destroyed(self):
        """The dialog's widgets are gone: the panel is closed for good.

        This is the one shutdown FreeCAD always takes - closing the panel from
        code never reaches accept() or reject() - and it can happen in the
        middle of a drag, so the whole teardown belongs here.  It is idempotent:
        whichever path arrives first does the work, the other finds it done.
        """
        global _open_panel
        if _open_panel is self:
            _open_panel = None
        try:
            self._cleanup()
        except Exception:  # pragma: no cover - the objects may be going already
            pass

    def _find_render_manager(self):
        """The Coin render manager of the active view, when there is one.

        Only a fallback for repainting: it is ``view.redraw()`` that makes the
        view paint (see :meth:`_redraw`).
        """
        get_viewer = getattr(self.view, "getViewer", None)
        if not callable(get_viewer):
            return None
        try:
            viewer = get_viewer()
        except Exception:  # pragma: no cover - defensive
            return None
        get_manager = getattr(viewer, "getSoRenderManager", None)
        if not callable(get_manager):
            return None
        try:
            return get_manager()
        except Exception:  # pragma: no cover - defensive
            return None

    def _hook_events(self):
        """Listen to clicks, moves and keys: Pivy style when available."""
        add_pivy = getattr(self.view, "addEventCallbackPivy", None)
        listeners = (
            ("mouse", self._on_mouse),
            ("move", self._on_move),
            ("key", self._on_key),
        )
        for kind, handler in listeners:
            try:
                if callable(add_pivy):
                    event_class = _EVENT_CLASSES[kind]
                    # The very same SoType object has to be handed back to
                    # removeEventCallbackPivy for the callback to be removed.
                    event_type = event_class.getClassTypeId()
                    handle = add_pivy(event_type, handler)
                    self._callbacks.append(("pivy", event_type, handle))
                else:
                    name = _EVENT_TYPES[kind]
                    handle = self.view.addEventCallback(name, handler)
                    self._callbacks.append(("name", name, handle))
            except Exception as error:  # pragma: no cover - defensive
                App.Console.PrintError(
                    "Sketch3D: cannot listen to the {} event: {}\n".format(kind, error)
                )

    def accept(self):
        self._cleanup()
        return True

    def reject(self):
        self._cleanup()
        return True

    def getStandardButtons(self):
        button = QtWidgets.QDialogButtonBox.StandardButton.Close
        # Qt6 hands out an enum that does not convert with int() on PySide6.
        return int(getattr(button, "value", button))

    def _cleanup(self):
        global _open_panel
        try:
            if self._selection_watcher is not None:
                try:
                    FreeCADGui.Selection.removeObserver(self._selection_watcher)
                except Exception:  # pragma: no cover - a build without an observer
                    pass
                self._selection_watcher = None
            # First, so a panel on its way out never hears the document again.
            if self._watcher is not None:
                App.removeDocumentObserver(self._watcher)
                self._watcher = None
            self._cancel_drag()
            self._cancel_box_select()
            self._clear_silhouette()
            self._clear_scale(redraw=False)
            self._clear_trimex(redraw=False)
            self._clear_knot(redraw=False)
            self._set_tool(None)
            self._set_preview(None)
            self._set_helix_preview(None)
            self._helix_repick = None
            self._release_key_filter()
            view = self.view or _view()
            for style, key, handle in self._callbacks:
                try:
                    if style == "pivy":
                        view.removeEventCallbackPivy(key, handle)
                    else:
                        view.removeEventCallback(key, handle)
                except Exception:  # pragma: no cover - the view may be gone already
                    pass
            self._callbacks = []
            if _open_panel is self:
                _open_panel = None
            # The construction toggle belongs to the open panel: it clears with it.
            try:
                from . import commands

                commands._sync_construction_button()
            except Exception:  # pragma: no cover - no toolbar to tick
                pass
            proxy = getattr(self.obj.ViewObject, "Proxy", None)
            if proxy is not None and hasattr(proxy, "set_selection"):
                proxy.set_selection((), ())
        finally:
            # Editing is over: the working planes go with the panel, and an
            # error on the way out must not leave the sketch locked open.
            self._release_key_filter()
            if _open_panel is self:
                _open_panel = None
            try:
                _set_editing(self.obj, False)
            except Exception:  # pragma: no cover - the objects may be going already
                pass

    # -- input -----------------------------------------------------------------

    def _follow_document(self):
        """Look at the sketch again after an undo or redo made outside the panel."""
        if self._closed:
            return
        if self._scale_group_id is not None:
            # The geometry the open Scale dialog describes may have changed.
            self._clear_scale(redraw=False)
        if self._trimex_info is not None:
            # The geometry the open Trimex dialog describes may have changed.
            self._clear_trimex(redraw=False)
        if self._knot_open:
            # The sketch changed under the open knot dialog.
            self._clear_knot(redraw=False)
        # Undo or redo may have taken back the very thing the note was about.
        self._note = None
        self._update_ui()

    # -- input -----------------------------------------------------------------

    def _on_mouse(self, info):
        button, state, position, ctrl = _mouse_details(info)
        if button == "BUTTON2":
            # FreeCAD's own Qt-to-Coin mapping makes the right button BUTTON2
            # and the middle one BUTTON3, so this is the right click.  It ends
            # the running tool, as it does in the 2D sketcher, and its release
            # is kept too: that is the event FreeCAD opens its context menu on,
            # and a menu over the view is not wanted right after the chain ends.
            if state == "DOWN":
                self._right_click_tool = self._end_tool()
                self._right_click_time = time.monotonic()
                if self._right_click_tool:
                    _mark_handled(info)
                return
            # Only the release that belongs to that press is kept; a release
            # lost to another window must not swallow the next one.
            if (
                self._right_click_tool
                and time.monotonic() - self._right_click_time <= 2.0
            ):
                _mark_handled(info)
                _defer(_close_context_menu)
            self._right_click_tool = False
            return
        if button != "BUTTON1":
            # The middle button (BUTTON3) is the orbit button: it is left to
            # FreeCAD, event and all, so the view can be turned mid-chain.
            return
        if state == "DOWN" and (
            self._scale_group_id is not None
            or self._trimex_info is not None
            or self._knot_open
        ):
            # A click in the view changes the selection or starts a drag; the
            # open floating dialog must not keep describing the old state.
            if self._scale_group_id is not None:
                self._clear_scale(redraw=False)
            if self._trimex_info is not None:
                self._clear_trimex(redraw=False)
            if self._knot_open:
                self._clear_knot(redraw=False)
        if self.tool == "external":
            # Leave the click to FreeCAD: its native pick chooses the external
            # edge, face or vertex, and the selection watcher imports it.
            return
        if self.tool == "silhouette":
            # A click on a preview loop toggles it; other clicks are left to
            # FreeCAD so objects can be picked or changed while the tool runs.
            if state == "UP" and self._silhouette_click_swallow:
                self._silhouette_click_swallow = False
                _mark_handled(info)
                return
            if state == "DOWN" and self._silhouette_data is not None:
                hit = self._silhouette_loop_at(position)
                if hit is not None:
                    self._toggle_silhouette_loop(hit)
                    self._silhouette_click_swallow = True
                    _mark_handled(info)
                    return
            return
        if state == "UP":
            if self._box_select is not None:
                _mark_handled(info)
                self._finish_box_select(position)
                return
            if self._drag is not None:
                _mark_handled(info)
            self._finish_drag()
            return
        if state != "DOWN":
            return
        if self._box_select is not None:
            # A new press starts a fresh gesture: a lost release, or a
            # press-only click, must not leave the old box waiting for motion.
            self._cancel_box_select()
        try:
            # Ctrl+click on another 3D object belongs to FreeCAD, even when it
            # overlaps sketch geometry or an axis: its native selection must
            # choose that external edge, face or vertex for import.
            if self.tool is None and ctrl and self._external_pick_at(position):
                self._end_overlays()
                return
            # With no tool running, pressing on a point starts a drag; a press
            # that does not travel is still just a selection.
            if self.tool is None and not ctrl:
                # The points the selection would move.  They also win a tie, so
                # a corner a second point sits on still starts the drag of the
                # selection that holds it.
                chosen = self._selected_points()
                hit = self._hit_at(position, chosen)
                group_id = self._group_double_click(hit, position)
                if group_id is not None:
                    self._select_whole_group(group_id)
                    chosen = self._selected_points()
                elif self._chain_double_click_select(hit, position):
                    _mark_handled(info)
                    return
                elif self._knot_double_click(hit, position):
                    _mark_handled(info)
                    return
                # A press on something the selection already holds takes the
                # whole selection along, and leaves the selection as it was: it
                # is how several points, segments and arcs are moved as one.
                if (
                    chosen
                    and self._selection_is_multiple()
                    and self._selection_holds(hit, chosen)
                ):
                    drag_points = core.expand_group_points(self.obj, chosen)
                    if core.fully_constrained(self.obj):
                        # Every point is already fixed.  A drag could only make
                        # the solver work out that nothing may move, and a fast
                        # one could jump the geometry to another solution.
                        if group_id is None:
                            self._set_status(
                                "The sketch is fully constrained. Remove a "
                                "constraint to move this geometry."
                            )
                        _mark_handled(info)
                        return
                    if self._refuse_fixed_drag(drag_points, "Move selection"):
                        if group_id is not None:
                            self._set_status(
                                "Selected all of Group {}.".format(group_id)
                            )
                        _mark_handled(info)
                        return
                    self._begin_drag(
                        position, drag_points, "Move selection", targets=chosen
                    )
                    if group_id is not None and self._drag is not None:
                        # A double click keeps the whole group selected; a
                        # press that moves drags that group instead.
                        self._drag["selected_group"] = group_id
                    moving_groups = core.group_ids_for_selection(
                        self.obj, points=chosen
                    )
                    if moving_groups:
                        self._set_status(
                            "Moving {} together: {}. Release to place it.".format(
                                ", ".join(
                                    "Group {}".format(group)
                                    for group in moving_groups
                                ),
                                self._selection_summary(
                                    include_origin=False, include_axis=False
                                ),
                            )
                        )
                    else:
                        self._set_status(
                            "Moving the selection together: {}. Release to place "
                            "it.".format(
                                self._selection_summary(
                                    include_origin=False, include_axis=False
                                )
                            )
                        )
                    _mark_handled(info)
                    return
                # The origin is a reference point: it selects, but it never
                # moves, exactly like the origin in the 2D sketcher.
                if hit is not None and hit[0] == "origin":
                    self._select(origin=True)
                    self._set_status(
                        "Sketch origin selected. Add a constraint (Coincident, "
                        "Distance/Length, Align X/Y/Z) to tie a point to it."
                    )
                    _mark_handled(info)
                    return
                # An axis is a fixed reference as well: it selects, and it is
                # then used as the 2D sketcher's axes are, in a constraint.
                if hit is not None and hit[0] == "axis":
                    self._select(axis=hit[1])
                    self._set_status(
                        "{} axis selected. Coincident or Distance ties a point "
                        "to it; Parallel, Perpendicular or Angle ties a segment "
                        "to it.".format("XYZ"[hit[1]])
                    )
                    _mark_handled(info)
                    return
                # An ungrouped helix is selected as a whole; it is edited by a
                # double click or the Helix/Spiral toolbar command, not
                # dragged.  A grouped helix curve drags its whole group like
                # any other grouped member.
                if (
                    hit is not None
                    and hit[0] == "helix"
                    and not core.is_grouped(self.obj, "Helix", hit[1])
                ):
                    self._click_select(position, ctrl)
                    _mark_handled(info)
                    return
                # Anything else: select it and drag the points it is made of.
                if hit is not None:
                    selection, points, label = self._press_action(hit)
                    self._select(**selection)
                    drag_points = self._drag_control_points(hit, points)
                    drag_points = core.expand_group_points(self.obj, drag_points)
                    if core.fully_constrained(self.obj):
                        # The selection still happens; the drag does not.  A
                        # fully constrained sketch cannot move, and a solve on
                        # every mouse movement would only show it springing
                        # back - or, after a large jump, another solution.
                        self._set_status(
                            "The sketch is fully constrained. Remove a "
                            "constraint to move this geometry."
                        )
                        _mark_handled(info)
                        return
                    if self._refuse_fixed_drag(drag_points, label):
                        _mark_handled(info)
                        return
                    moving_points = core.expand_group_points(self.obj, points)
                    targets = self._drag_control_points(hit, points)
                    if core.group_ids_for_selection(self.obj, points=points):
                        label = label.replace("Move ", "Move group ")
                    self._begin_drag(
                        position, moving_points, label, targets=targets
                    )
                    _mark_handled(info)
                    return
                # A press on another 3D object is an external pick.  Leave
                # it to FreeCAD so its native selection can choose the edge,
                # face or vertex for Import external geometry.  A plain click
                # still clears the sketch selection, as an empty click does.
                if self._external_pick_at(position):
                    self._end_overlays()
                    self._click_select(position, False)
                    return
                # A press on empty space closes the selection as a click, and
                # starts a box drag if the mouse then travels.  The press is
                # handled so FreeCAD does not open its own selection box too.
                self._click_select(position, False)
                self._begin_box_select(position, additive=False)
                _mark_handled(info)
                return
            elif self.tool is None and self._hit_at(position) is None:
                # Ctrl+drag on empty space starts a box that adds to what is
                # already selected instead of replacing it.
                self._begin_box_select(position, additive=True)
                _mark_handled(info)
                return
            elif self.tool in CORNER_TOOLS and self._hit_at(position) is None:
                # While Fillet or Chamfer waits for its two segments, an empty
                # press clears the selection or drags a box as it does with no
                # tool running.
                self._click_corner_tool(position, ctrl)
                self._begin_box_select(position, additive=bool(ctrl))
                _mark_handled(info)
                return
            self._handle_click(position, ctrl)
        except Exception as error:  # a click must never take the GUI down
            App.Console.PrintError(
                "Sketch3D: click handling failed: {}: {}\n".format(
                    type(error).__name__, error
                )
            )

    def _on_key(self, info):
        if _is_key(info, "ESCAPE", coin.SoKeyboardEvent.ESCAPE):
            if self._helix_repick is not None:
                self._helix_repick = None
                self._set_status("Helix re-pick cancelled.")
            self._end_tool()
            return
        # The view's own key events are a second road for Delete, for a build
        # where the application-wide filter does not see it.  The key is marked
        # handled either way: FreeCAD's own Delete would take the whole sketch.
        if _is_key(info, "DELETE", coin.SoKeyboardEvent.DELETE):
            self._delete_key()
            _mark_handled(info)
        # D is the 2D sketcher's dimension key, and the view's own key events
        # are its second road, for a build where the application filter does
        # not see the keys.
        if _is_key(info, "D", coin.SoKeyboardEvent.D):
            if self._dimension_key():
                _mark_handled(info)

    def _dimension_key(self):
        """Open Distance/Length for the selection, as the 2D sketcher's D does.

        One selected segment asks for its length, and two selected points ask
        for the distance between them.  The dialog waits for the event loop
        instead of opening inside the key event, so the key that opened it
        cannot land in its field.  A second press before the dialog shows is
        ignored, a text field keeps its own D, and a key pressed with Ctrl,
        Alt or Meta is FreeCAD's.  True means the key was taken.
        """
        if self._closed or self._drag is not None or self._box_select is not None:
            return False
        if _command_modifier_held():
            # Ctrl+D, Alt+D and Meta+D are FreeCAD's, not the sketch's.  The
            # view's own key event cannot say so, and the filter's road has
            # already checked its event; this is the one place both roads obey.
            return False
        if _dialog_open() or _takes_text_editing():
            return False
        if self.tool is not None:
            # The click after this key is the tool's, not a selection: say how
            # to get to the dimension instead of opening a dialog over it.
            self._set_status(
                "End the drawing tool first (Escape), then select a segment "
                "or two points and press D."
            )
            return True
        if not self._dimension_pending:
            self._dimension_pending = True
            _defer(self._apply_dimension)
        return True

    def _apply_dimension(self):
        """Do what the D key asked, once the key event has gone."""
        self._dimension_pending = False
        if (
            self._closed
            or self._drag is not None
            or self._box_select is not None
            or self.tool is not None
        ):
            return
        self._apply_constraint("Distance")

    def _end_tool(self):
        """Leave the running tool, drag or box; True when there was one."""
        if self._scale_group_id is not None:
            self._cancel_scale()
            return True
        self._set_preview(None)
        ended = False
        if self.tool == "silhouette" or self._silhouette_data is not None:
            self._clear_silhouette()
            if self.tool == "silhouette":
                self._set_tool(None)
            self._set_status("Create silhouette cancelled.")
            return True
        if self._box_select is not None:
            self._cancel_box_select()
            ended = True
        if self._drag is not None:
            self._cancel_drag()
            ended = True
        if self.tool is not None:
            self._set_tool(None)
            ended = True
        return ended

    def _install_key_filter(self):
        """Catch Escape, Delete and D, and log the keys, wherever the focus is."""
        if self._key_filter is not None:
            return
        try:
            application = QtWidgets.QApplication.instance()
            if application is None:
                return
            self._key_filter = _KeyFilter(
                self._end_tool,
                self._track_key,
                self._delete_key,
                self._dimension_key,
                self._copy_key,
                self._paste_key,
            )
            application.installEventFilter(self._key_filter)
        except Exception:  # pragma: no cover - an old Qt, or no application
            self._key_filter = None

    def _release_key_filter(self):
        """Stop listening to keys, so a closed panel gets none of them."""
        self._closed = True
        self._keys_held = set()
        key_filter, self._key_filter = self._key_filter, None
        if key_filter is None:
            return
        try:
            application = QtWidgets.QApplication.instance()
            if application is not None:
                application.removeEventFilter(key_filter)
        except Exception:  # pragma: no cover - the application is going away
            pass

    def _on_move(self, info):
        """Record the cursor during a drag, or rubber-band the next segment."""
        try:
            position = _mouse_position(info)
        except Exception:  # pragma: no cover - defensive
            return
        # Kept so a key press can redraw the preview or reapply a drag without
        # waiting for the mouse to move again.
        self._cursor = position
        if self._box_select is not None:
            try:
                self._update_box_select(info, position)
            except Exception as error:  # never let a box drag break the GUI
                App.Console.PrintError(
                    "Sketch3D: selection box failed: {}: {}\n".format(
                        type(error).__name__, error
                    )
                )
                self._cancel_box_select()
            return
        drag = self._drag
        if drag is None:
            self._preview_at(position)
            return
        try:
            drag["position"] = position
            drag["moves"] += 1
            _mark_handled(info)

            if not drag["active"]:
                travelled = math.hypot(
                    position[0] - drag["press"][0], position[1] - drag["press"][1]
                )
                if travelled < DRAG_THRESHOLD:
                    return
                drag["active"] = True
                # Kept so Escape can put the geometry back even when undo is
                # disabled, where aborting the transaction cannot roll back.
                drag["snapshot"] = [
                    tuple(float(c) for c in point) for point in self.obj.Points
                ]
                self.obj.Document.openTransaction(drag.get("label", "Move point"))

            # Applied from the event loop, not from inside Coin's event
            # handling: a repaint requested while the event is still being
            # handled can be swallowed, which is exactly what a frozen preview
            # looks like.  A zero-delay timer runs as soon as the callback
            # returns.
            self._schedule_drag_apply()
        except Exception as error:  # never let a drag break the GUI
            App.Console.PrintError(
                "Sketch3D: dragging failed: {}: {}\n".format(type(error).__name__, error)
            )
            self._cancel_drag()

    def _preview_at(self, position):
        """Draw the next segment from the last placed point to the cursor.

        This is what makes a polyline show up as it is drawn instead of only on
        each click, the way the 2D sketcher does it.  A held Shift+axis turns
        the rubber band straight as soon as the key goes down.  The snap marker
        comes from the same decision, so it is drawn with the rubber band - and
        on its own for the first point of a chain and for the Point tool, which
        have no rubber band to show it.
        """
        if self.tool == "arc":
            self._preview_arc(position)
            return
        if self.tool == "arc_centre":
            self._preview_arc_centre(position)
            return
        if self.tool == "circle":
            if self.circle_fix_plane:
                self._preview_circle_plane(position)
            else:
                self._preview_circle(position)
            return
        if self.tool == "circle3":
            self._preview_circle3(position)
            return
        if self.tool not in DRAW_TOOLS:
            # The Point tool always places on the plane rather than reusing a
            # point, so a snap is the only thing it has to show before the
            # click.  The edge-on note belongs to the click: hovering is quiet.
            self._set_preview(None)
            try:
                if self.tool == "point":
                    self._plane_point(position, note=False)
                else:
                    self._set_snap(None)
            except Exception:  # pragma: no cover - a preview must never break the GUI
                pass
            return
        try:
            index, target = self._placement(position)
        except Exception:  # pragma: no cover - a preview must never break the GUI
            return
        if target is None:
            self._end_overlays()
            return
        if index is not None:
            # The click will reuse this point: mark that spot, whatever the
            # snap would have done on its own.
            self._set_snap(target)
        if self.chain_last is not None:
            self._set_preview(self.chain_last, target)
        else:
            self._set_preview(None)

    def _preview_arc(self, position):
        """Show the arc being drawn: the band for the next end, then the arc.

        The arc is previewed through the third point the click would give it, so
        the preview and the click can never show different arcs.
        """
        try:
            ends = self._live_arc_ends()
            if not ends:
                index, target = self._placement(position)
                self._set_preview(None)
                if index is not None:
                    self._set_snap(target)
                return
            start = self._arc_end_indices()[0]
            if len(ends) == 1:
                index, target = self._placement(position)
                if target is None:
                    self._end_overlays()
                    return
                if index is not None:
                    self._set_snap(target)
                self._set_preview(start, target)
                return
            _index, middle = self._arc_middle(position, note=False)
            if middle is None:
                self._end_overlays()
                return
            self._set_preview(start, ends[1], middle)
        except Exception:  # pragma: no cover - a preview must never break the GUI
            pass

    def _preview_arc_centre(self, position):
        """Show the centre arc: the centre, then the radius, then the arc."""
        try:
            centre = self._live_arc_centre()
            if centre is None:
                _index, spot = self._circle_centre_at(position)
                self._set_preview(None)
                if spot is not None:
                    self._set_snap(spot)
                return
            _centre_index, centre_spot = centre
            rim = self._live_arc_centre_rim()
            if rim is None:
                _index, target, normal = self._circle_rim(
                    position, note=False, centre=centre, need_normal=False
                )
                if target is None:
                    self._end_overlays()
                    return
                if normal is None:
                    self._set_preview(None)
                    self._set_snap(target)
                    return
                radius = geometry.circle_radius(centre_spot, target, normal)
                if radius <= 1e-12:
                    self._end_overlays()
                    return
                self._set_snap(target)
                self._set_preview(None, circle=(centre_spot, normal, radius))
                return
            rim_index, rim_spot = rim
            _index, target, _normal = self._circle_rim(
                position,
                note=False,
                centre=centre,
                need_normal=False,
                ignore=(rim_index,),
            )
            if target is None:
                self._end_overlays()
                return
            shape = self._arc_centre_shape(centre_spot, rim_spot, target)
            if shape is None:
                self._set_preview(None)
                return
            end, middle = shape
            self._set_snap(end)
            self._set_preview(rim_index, end, middle)
        except Exception:  # pragma: no cover - a preview must never break the GUI
            pass

    def _preview_circle(self, position):
        """Show the circle being drawn: the next centre, then the whole circle.

        The circle is previewed through the rim point the click would give it,
        so the preview and the click can never show different circles.
        """
        try:
            centre = self._live_circle_centre()
            if centre is None:
                index, _spot = self._circle_centre_at(position)
                self._set_preview(None)
                if index is not None:
                    self._set_snap(tuple(float(c) for c in self.obj.Points[index]))
                return
            centre_index, centre_spot = centre
            _index, target, normal = self._circle_rim(position, note=False)
            if target is None or normal is None:
                self._end_overlays()
                return
            radius = geometry.circle_radius(centre_spot, target, normal)
            if radius is None or radius <= 1e-12:
                self._end_overlays()
                return
            self._set_preview(
                centre_index, target, circle=(centre_spot, normal, radius)
            )
        except Exception:  # pragma: no cover - a preview must never break the GUI
            pass

    def _preview_circle3(self, position):
        """Show the three-point circle being drawn.

        With two points picked, the whole circle through them and the cursor is
        drawn, so the circle the next click makes is exactly what is on screen.
        Before that the preview is the chord to the next point, or only its
        snap marker for the first one.
        """
        try:
            rims = self._live_circle_rims()
            anchor = rims[0][1] if rims else None
            _index, target = self._circle3_point(
                position,
                anchor,
                ignore=[ref for ref, _spot in rims],
                note=False,
            )
            if target is None:
                self._end_overlays()
                return
            if not rims:
                self._set_preview(None)
                return
            if len(rims) == 1:
                self._set_preview(rims[0][0], target)
                return
            gap = self._circle3_line_gap(rims[0][1], rims[1][1], target)
            if gap is not None and gap < CIRCLE3_LINE_CLEARANCE:
                # Too flat to aim: the same click is refused, so the preview
                # must not promise a circle the click will not make.
                self._set_preview(None)
                return
            circle = geometry.circle_through(rims[0][1], rims[1][1], target)
            if circle is None:
                self._set_preview(None)
                return
            centre, radius = circle
            normal = geometry.unit(
                geometry.cross(
                    geometry.sub(rims[1][1], rims[0][1]),
                    geometry.sub(target, rims[0][1]),
                )
            )
            # No radius line: the centre of a circle through three points is
            # not a point of the sketch yet, so there is nowhere to draw it
            # from.  The whole curve shows all the shape that matters.
            self._set_preview(None, circle=(centre, normal, radius))
        except Exception:  # pragma: no cover - a preview must never break the GUI
            pass

    def _preview_circle_plane(self, position):
        """Show the centre-first circle: next centre, then rim, then its plane."""
        try:
            centre = self._live_circle_plane_centre()
            if centre is None:
                index, _spot = self._circle_centre_at(position)
                self._set_preview(None)
                if index is not None:
                    self._set_snap(tuple(float(c) for c in self.obj.Points[index]))
                return
            centre_index, centre_spot = centre
            rim = self._live_circle_plane_rim()
            if rim is None:
                _index, target, normal = self._circle_rim(
                    position, note=False, centre=centre, need_normal=False
                )
                if target is None:
                    self._end_overlays()
                    return
                if normal is None:
                    self._set_preview(centre_index, target)
                    return
                radius = geometry.circle_radius(centre_spot, target, normal)
                if radius <= 1e-12:
                    self._set_preview(centre_index, target)
                    return
                self._set_preview(
                    centre_index, target, circle=(centre_spot, normal, radius)
                )
                return

            rim_index, rim_spot = rim
            _index, target = self._circle3_point(
                position, ignore=(centre_index, rim_index), note=False
            )
            if target is None:
                self._end_overlays()
                return
            plane, _note = self._circle_plane(
                centre_spot, rim_spot, target
            )
            if plane is None:
                self._set_preview(None)
                return
            normal, radius = plane
            self._set_preview(
                centre_index, target, circle=(centre_spot, normal, radius)
            )
        except Exception:  # pragma: no cover - a preview must never break the GUI
            pass

    def _set_snap(self, position):
        """Keep the snap marker in the view, repainting only when it moves."""
        try:
            wanted = None if position is None else tuple(float(c) for c in position)
            changed = wanted != self._snap_marker
            self._snap_marker = wanted
            proxy = getattr(getattr(self.obj, "ViewObject", None), "Proxy", None)
            setter = getattr(proxy, "set_snap", None)
            if callable(setter):
                # Offered every time, not only when the spot changed: the view
                # re-sizes the ring for the camera as it is now, so a zoom
                # under a parked cursor is caught up with on the next move.
                setter(wanted)
            if changed:
                self._redraw()
        except Exception:  # pragma: no cover - a marker must never break the GUI
            self._snap_marker = None

    def _end_overlays(self):
        """Nothing is being shown at the cursor any more: no band, no marker."""
        self._set_preview(None)
        self._set_snap(None)

    def _set_preview(self, start, position=None, middle=None, circle=None):
        """Keep the rubber band in the view, repainting only when it moves.

        A *middle* point turns the band into the arc through the three points,
        which is how the three-point arc tool shows the arc it is about to make.
        A *circle* - ``(centre, normal, radius)`` - turns it into the whole
        circle, with a radius line from point *start* when one is given.  The
        two-click circle uses its centre there; the three-point circle has no
        point of the sketch at its centre yet, so it passes ``None`` and shows
        only the curve.
        """
        try:
            wanted = (
                start,
                tuple(position) if position is not None else None,
                tuple(middle) if middle is not None else None,
                (
                    (
                        tuple(float(c) for c in circle[0]),
                        tuple(float(c) for c in circle[1]),
                        float(circle[2]),
                    )
                    if circle is not None
                    else None
                ),
            )
            if wanted == self._preview:
                return
            self._preview = wanted
            proxy = getattr(getattr(self.obj, "ViewObject", None), "Proxy", None)
            setter = getattr(proxy, "set_preview", None)
            if callable(setter):
                setter(start, position, middle, circle)
            self._redraw()
        except Exception:  # pragma: no cover - a preview must never break the GUI
            self._preview = (None, None, None, None)

    def _set_helix_preview(self, points):
        """Show or clear the helix dialog's live preview curve."""
        wanted = None
        if points:
            try:
                wanted = [tuple(float(c) for c in point) for point in points]
            except (TypeError, ValueError):
                wanted = None
        if wanted == self._helix_preview:
            return
        self._helix_preview = wanted
        setter = getattr(self._view_proxy(), "set_preview_helix", None)
        if callable(setter):
            try:
                setter(wanted)
            except Exception:  # pragma: no cover - a view going away
                pass
        self._redraw()

    def _set_selection_box(self, box):
        """Keep the dragged selection box in the view, repainting on change."""
        try:
            wanted = None
            if box is not None:
                left, top, right, bottom, crossing = box
                wanted = (
                    float(left),
                    float(top),
                    float(right),
                    float(bottom),
                    bool(crossing),
                )
            if wanted == self._selection_box:
                return
            self._selection_box = wanted
            proxy = self._view_proxy()
            setter = getattr(proxy, "set_selection_box", None)
            if callable(setter):
                setter(wanted)
            self._redraw()
        except Exception:  # pragma: no cover - a box must never break the GUI
            self._selection_box = None

    def _schedule_drag_apply(self):
        if self._drag_apply_pending:
            return
        self._drag_apply_pending = True
        try:
            QtCore.QTimer.singleShot(0, self._apply_drag_position)
        except Exception:  # pragma: no cover - no Qt event loop
            self._drag_apply_pending = False
            self._apply_drag_position()

    def _apply_drag_position(self, axis=_UNSET, force=False):
        """Move the dragged geometry to the last known cursor position.

        *axis* pins the global axis to follow; left out, the keys decide, so
        pressing or letting go of Shift+X/Y/Z takes effect immediately.  The
        solve runs before anything is repainted: the view must never show a
        position the constraints reject, or a locked or fully constrained
        point would jump to the cursor and back on every mouse movement.
        """
        self._drag_apply_pending = False
        drag = self._drag
        if drag is None or not drag["active"] or drag.get("position") is None:
            return
        try:
            # The drag happens in the plane through the dragged geometry that
            # faces the camera, so it keeps its depth and can move in X, Y and Z
            # depending on how the view is oriented.  Every dragged point moves
            # by the same offset, which is what makes a segment translate
            # rigidly instead of stretching.
            hit = self._ray_hit(drag["position"], drag["anchor"], drag["normal"])
            if hit is None:
                return
            start = drag["start_hit"]
            offset = (hit[0] - start[0], hit[1] - start[1], hit[2] - start[2])
            if axis is _UNSET:
                axis = self._axis_held()
            drag["axis"] = axis
            if axis is not None and self._axis_cannot_follow(axis, drag["normal"]):
                # A drag cannot move along an axis pointing at the camera either:
                # say so rather than promising a move that never comes.
                self._say_axis_refused(axis)
            marker = None
            if axis is None:
                offset, marker = self._snapped_offset(drag, offset)
            else:
                # The held axis is momentary and beats the standing snap mode.
                offset = self._axis_offset(GLOBAL_AXES[axis], offset)
            self._set_snap(marker)
            drag["last"] = hit

            # A guided drag only asks the solver for the grabbed points; the
            # guide moves the rest of the rigid group or tangent arc chain.
            # Building targets for every member on every mouse movement was
            # wasted work.
            if drag.get("guide"):
                wanted_indices = [
                    index
                    for index in drag.get("targets", ())
                    if index in drag["origins"]
                ]
            else:
                wanted_indices = drag["points"]
            wanted = {}
            for index in wanted_indices:
                origin = drag["origins"][index]
                target = tuple(
                    origin[coordinate] + offset[coordinate] for coordinate in range(3)
                )
                wanted[index] = target
            # A release at the target the last live solve already reached
            # needs neither a second solve nor a second repaint.
            if (
                force
                and not drag.get("guide")
                and drag.get("settled")
                and drag.get("last_target") == wanted
            ):
                return
            # Written and solved together, before anything is painted: the
            # sketch the view shows is never the raw cursor target.  False
            # means this movement is too soon after the last solve, and it is
            # skipped whole - the next one catches up with the cursor.
            if not self._write_solved(drag, wanted, force):
                return
            self._update_transient()
            drag["updates"] += 1
            self._redraw(immediate=True)
        except Exception as error:  # pragma: no cover - never break the GUI
            App.Console.PrintError(
                "Sketch3D: dragging failed: {}: {}\n".format(type(error).__name__, error)
            )
            self._cancel_drag()

    def _solve_or_restore(
        self,
        before=None,
        recompute=False,
        drag_targets=None,
        iterations=None,
        drag_reference=None,
    ):
        """Solve, and put the geometry back when the rows cannot all hold.

        A drag must never leave a position the solver rejected.  Without this,
        a conflicting row lets the dragged point go wherever the cursor is - a
        kept fillet corner would leave the two leg lines it is meant to sit on
        - and that broken shape is what the file then saves.  The failed solve
        still sets ``SolvedOK`` and its message, so the panel names the row
        that has to go.  *before* is the geometry to put back; left out, the
        points as they are now.  Returns ``(held, seconds)``.
        """
        if before is None:
            before = [tuple(point) for point in self.obj.Points]
        started = time.monotonic()
        if drag_targets:
            core.solve(
                self.obj,
                recompute=recompute,
                drag_targets=drag_targets,
                iterations=iterations,
                compute_dof=iterations is None,
                drag_reference=drag_reference,
            )
        else:
            core.solve(self.obj, recompute=recompute)
        elapsed = time.monotonic() - started
        if not self.obj.SolvedOK:
            self.obj.Points = [App.Vector(*point) for point in before]
            if recompute:
                self.obj.recompute()
            return False, elapsed
        return True, elapsed

    def _schedule_drag_retry(self, wait):
        """Apply the latest cursor after a skipped movement's wait ends.

        Without this, a movement that arrives sooner than the solve wait is
        dropped, so the preview can stay behind a cursor that has stopped.
        """
        if self._drag is None or self._drag.get("retry_pending"):
            return
        drag = self._drag
        drag["retry_pending"] = True

        def retry():
            if self._drag is not drag:
                return
            drag["retry_pending"] = False
            if not drag.get("active"):
                return
            try:
                self._apply_drag_position()
            except Exception as error:  # pragma: no cover - never break the GUI
                App.Console.PrintError(
                    "Sketch3D: drag retry failed: {}: {}\n".format(
                        type(error).__name__, error
                    )
                )

        try:
            QtCore.QTimer.singleShot(max(1, int(wait * 1000.0) + 1), retry)
        except Exception:  # pragma: no cover - no Qt event loop
            drag["retry_pending"] = False

    def _write_solved(self, drag, wanted, force=False):
        """Write the cursor target, then solve it, before anything is painted.

        This is the one place the drag's rule lives: a movement inside the wait
        costs nothing and paints nothing, so no position the solver rejects can
        reach the view; the release is forced, so the last cursor position is
        never dropped.  The cost of the solve decides the next wait, so an
        ordinary sketch follows every movement while a heavy one still leaves
        the event loop room to keep the cursor alive.  False means this
        movement was skipped.
        """
        constrained = bool(core.constraints_of(self.obj))
        if constrained and not force:
            now = time.monotonic()
            wait = drag["last_solve"] + drag["solve_wait"] - now
            if wait > 0.0:
                self._schedule_drag_retry(wait)
                return False
            drag["last_solve"] = now
        # One assignment for the whole gesture: a selection can hold hundreds
        # of points, and copying the list for each of them is the one thing
        # that made a big drag feel slow.
        before = (
            [tuple(point) for point in self.obj.Points] if constrained else None
        )
        if drag.get("guide"):
            locked = drag.get("guide_locked", ())
            guide_targets = {
                index: wanted[index]
                for index in drag.get("targets", ())
                if index in wanted and index not in locked
            }
            if not guide_targets:
                drag["wanted"] = {}
                return False
            drag["settled"] = False
            drag["last_target"] = None
            held, elapsed = self._solve_or_restore(
                before,
                drag_targets=guide_targets,
                iterations=None if force else 4,
                drag_reference=drag.get("guide_reference"),
            )
            drag["solve_wait"] = max(LIVE_SOLVE_COST * elapsed, LIVE_SOLVE_FLOOR)
            drag["refused"] = not held
            if not held:
                drag["wanted"] = {}
                return False
            drag["wanted"] = guide_targets
            drag["settled"] = True
            drag["last_target"] = guide_targets
            return True
        core.set_points(self.obj, wanted)
        drag["wanted"] = wanted
        drag["settled"] = False
        drag["last_target"] = None
        if constrained:
            held, elapsed = self._solve_or_restore(before)
            drag["solve_wait"] = max(LIVE_SOLVE_COST * elapsed, LIVE_SOLVE_FLOOR)
            drag["refused"] = not held
            if not held:
                # The cursor target is not a shape the sketch can take, so
                # nothing moved: the last good geometry is what stays on
                # screen, and the solver's message names the row at fault.
                drag["wanted"] = {}
                return False
            drag["settled"] = True
            drag["last_target"] = wanted
        return True

    def _update_transient(self):
        """Cheap panel refresh for the middle of a drag.

        Deliberately skips the constraint list: rebuilding it on every mouse
        movement is wasted work and makes the list flicker while dragging.
        """
        proxy = self._view_proxy()
        if proxy is not None and hasattr(proxy, "set_selection"):
            selection = (
                self.selected_points,
                self.selected_segments,
                self.selected_arcs,
                self.selected_origin,
            )
            selection_keywords = {
                "circles": self.selected_circles,
                "helices": self.selected_helices,
                "bsplines": self.selected_bsplines,
            }
            if self.selected_ellipses:
                selection_keywords["ellipses"] = self.selected_ellipses
            selection_moving = getattr(proxy, "set_selection_moving", None)
            moving_refresh = getattr(proxy, "refresh_moving", None)
            if callable(selection_moving):
                selection_moving(*selection, **selection_keywords)
            elif callable(moving_refresh):
                proxy.set_selection(*selection, refresh=False, **selection_keywords)
                moving_refresh()
            else:
                proxy.set_selection(*selection, **selection_keywords)

        self._updating = True
        try:
            if len(self.selected_points) == 1:
                position = tuple(self.obj.Points[self.selected_points[0]])
                for field, value in zip(self.coordinate_fields, position):
                    field.setValue(float(value))
        finally:
            self._updating = False

    def _redraw(self, immediate=False):
        """Force the 3D view to repaint the sketch now.

        ``view.redraw()`` comes first, in both modes: it is the only call that
        actually makes FreeCAD's 3D view paint.  Measured in a real GUI session,
        the Coin render manager's ``scheduleRedraw()`` and ``render()`` - and
        ``FreeCADGui.updateGui()`` - all return normally without producing a
        single paint event, because FreeCAD 1.x draws the view into a
        ``QOpenGLWidget`` that only reaches the screen from its own paint event.
        Trying those first is what kept a drag frozen: the scene had already
        changed, the widget just never repainted.
        """
        attempts = []
        for name in ("redraw", "update"):
            action = getattr(self.view, name, None)
            if callable(action):
                attempts.append((name, action))
        if immediate:
            action = getattr(self._render_manager, "render", None)
            if callable(action):
                attempts.append(("render", action))
        for name in ("scheduleRedraw", "requestRender"):
            action = getattr(self._render_manager, name, None)
            if callable(action):
                attempts.append((name, action))
        update_gui = getattr(FreeCADGui, "updateGui", None)
        if callable(update_gui):
            attempts.append(("updateGui", update_gui))

        for name, action in attempts:
            try:
                action()
                self._last_redraw = name
                return
            except Exception:  # pragma: no cover - try the next one
                continue

    def _begin_drag(self, position, points, label="Move point", targets=None):
        """Start dragging *points* together, in place, with the cursor.

        The drag plane passes through the geometry (through the midpoint for a
        segment) and faces the camera, so a rotated view allows moving in Z as
        well.  The cursor offset from where the press landed is remembered, so
        the geometry does not jump to the cursor on the first movement.
        """
        points = list(points)
        if targets is None:
            targets = points
        targets = [
            int(index)
            for index in dict.fromkeys(targets)
            if 0 <= int(index) < len(self.obj.Points)
        ]
        if not targets:
            targets = list(points)
        # A drag says where things are going; the tool's step hint does not apply.
        self._note = None
        origins = {index: tuple(self.obj.Points[index]) for index in points}
        if len(points) == 1:
            anchor = origins[points[0]]
        else:
            anchor = tuple(
                sum(origins[index][axis] for index in points) / len(points)
                for axis in range(3)
            )
        normal = tuple(self.view.getViewDirection())
        start = self._ray_hit(position, anchor, normal)
        constraints = core.constraints_of(self.obj)
        guide = bool(
            constraints
            and core.group_ids_for_selection(self.obj, points=points)
        )
        if constraints and not guide:
            arc_rows = core.arcs(self.obj)
            fillet_arcs = set()
            for row in constraints:
                if row.get("type") != "Radius" or not row.get("fillet"):
                    continue
                row_kinds = list(row.get("kinds") or ())
                for offset, ref in enumerate(row.get("refs") or ()):
                    kind = row_kinds[offset] if offset < len(row_kinds) else "Arc"
                    if str(kind) != "Arc":
                        continue
                    try:
                        fillet_arcs.add(int(ref))
                    except (TypeError, ValueError):
                        continue
            touched = set(points)
            for row in constraints:
                if row.get("type") != "Tangent":
                    continue
                row_kinds = list(row.get("kinds") or ())
                for offset, ref in enumerate(row.get("refs") or ()):
                    kind = (
                        row_kinds[offset]
                        if offset < len(row_kinds)
                        else "Segment"
                    )
                    if str(kind) != "Arc":
                        continue
                    try:
                        number = int(ref)
                    except (TypeError, ValueError):
                        continue
                    if number in fillet_arcs or not 0 <= number < len(arc_rows):
                        continue
                    if touched & set(arc_rows[number]):
                        guide = True
                        break
                if guide:
                    break
        self._drag = {
            "points": points,
            "targets": targets,
            "origins": origins,
            "guide": guide,
            "guide_locked": (
                set(core.locked_points(self.obj)) | set(self._fixed_points())
                if guide
                else ()
            ),
            "guide_reference": (
                [tuple(point) for point in self.obj.Points] if guide else None
            ),
            "wanted": {},
            "anchor": anchor,
            "start_hit": start if start is not None else anchor,
            "press": position,
            "position": position,
            "last": anchor,
            "normal": normal,
            "label": label,
            "axis": None,
            "active": False,
            "moves": 0,
            "updates": 0,
            # The gesture owns its live-solve rate: a new drag starts with no
            # wait and no previous solve, so its first movement is shown.
            "last_solve": 0.0,
            "solve_wait": 0.0,
            "retry_pending": False,
            "settled": False,
            "last_target": None,
        }
        axis = self._axis_held()
        if axis is not None:
            self._announce_hold(axis, "moving")
        # The hover marker ends here: a press that does not travel is a
        # selection, and the marker comes back with the first snapped move.
        self._end_overlays()
        self._set_view_moving(True)

    def _finish_drag(self):
        # Finish along the axis the drag was following: letting go of the keys a
        # moment before the button must not jolt the geometry off the axis.
        drag = self._drag
        # Forced: the last cursor position is applied even when a movement a
        # moment ago used up the solve budget, so letting go never drops motion.
        self._apply_drag_position(
            drag.get("axis") if drag is not None else _UNSET, force=True
        )
        drag = self._drag
        self._drag = None
        self._drag_apply_pending = False
        self._end_overlays()
        if drag is None:
            # No drag started: the press already refreshed the panel, and a
            # refusal message in the status line must stay there.
            return
        if not drag["active"]:
            self._set_view_moving(False)
            self._update_ui()
            if drag.get("selected_group") is not None:
                self._set_status(
                    "Selected all of Group {}.".format(drag["selected_group"])
                )
            return
        # A real move is not part of a double click on the geometry.
        self._last_group_click = None
        self._last_chain_click = None

        App.Console.PrintMessage(
            "Sketch3D: drag ended after {} move event(s), {} live update(s), "
            "repaint via: {}.\n".format(
                drag.get("moves", 0),
                drag.get("updates", 0),
                self._last_redraw or "nothing",
            )
        )

        document = self.obj.Document
        # A drag the constraints held completely still changed nothing.  Keep
        # no undo step for it: an undo that puts back the same positions is
        # invisible, and it sits between the user and the step they want back.
        snapshot = drag.get("snapshot")
        unchanged = bool(snapshot) and all(
            abs(point[axis] - snapshot[index][axis]) <= 1e-7
            for index, point in enumerate(self.obj.Points)
            for axis in range(3)
        )
        if unchanged:
            document.abortTransaction()
        else:
            document.commitTransaction()
        if not drag.get("refused") and not drag.get("settled"):
            # The last movement did not solve (an unconstrained drag writes
            # its target directly), so settle with one solve.  A constrained
            # drag whose last target was solved already needs only the
            # recompute; a refused drag is left alone.
            self._solve_or_restore(recompute=True)
        else:
            self.obj.recompute()
        self._set_view_moving(False)
        self._update_ui()

        # Point out when the constraints pulled the geometry back, otherwise it
        # looks like the drag simply did not take.
        pulled = 0.0
        for index, wanted in drag.get("wanted", {}).items():
            final = tuple(self.obj.Points[index])
            pulled = max(
                pulled,
                math.sqrt(
                    sum((final[axis] - wanted[axis]) ** 2 for axis in range(3))
                ),
            )
        if pulled > 1e-6:
            subject = "The point was" if len(drag["points"]) == 1 else "The geometry was"
            self._set_status(
                "{} moved back by its constraints ({:.4g} mm). ".format(subject, pulled)
                + (self.obj.SolverMessage or "")
            )

    def _cancel_drag(self):
        self._last_group_click = None
        self._last_chain_click = None
        drag = self._drag
        self._drag = None
        self._drag_apply_pending = False
        self._end_overlays()
        if drag is None:
            return
        if not drag["active"]:
            self._set_view_moving(False)
            return
        try:
            # Undo may be off, in which case aborting the transaction cannot
            # roll back: the snapshot is what puts the geometry back.
            snapshot = drag.get("snapshot")
            if snapshot is not None:
                self.obj.Points = [tuple(point) for point in snapshot]
        except Exception:  # pragma: no cover - never break the GUI
            pass
        try:
            self.obj.Document.abortTransaction()
        except Exception:  # pragma: no cover - nothing sensible to do
            pass
        self._set_view_moving(False)

    def _begin_box_select(self, position, additive=False):
        """Remember an empty press as the start of a possible box drag."""
        point = (float(position[0]), float(position[1]))
        self._end_overlays()
        self._box_select = {
            "press": point,
            "position": point,
            "additive": bool(additive),
            "active": False,
            "moves": 0,
        }
        self._set_selection_box(None)

    def _update_box_select(self, info, position):
        """Grow the box from the empty press; draw it once the drag travels."""
        box = self._box_select
        if box is None:
            return
        box["position"] = (float(position[0]), float(position[1]))
        box["moves"] += 1
        _mark_handled(info)
        if not box["active"]:
            travelled = math.hypot(
                position[0] - box["press"][0],
                position[1] - box["press"][1],
            )
            if travelled < DRAG_THRESHOLD:
                return
            box["active"] = True
        bounds = _screen_box_bounds(box["press"], box["position"])
        crossing = box["position"][0] < box["press"][0]
        self._set_selection_box(bounds + (crossing,))

    def _finish_box_select(self, position=None):
        """Select the elements in the box when the left button goes up."""
        box = self._box_select
        if box is not None and position is not None:
            # The release can arrive without a final motion event, or at a
            # slightly different spot: it is the real end of the drag.
            box["position"] = (float(position[0]), float(position[1]))
        self._box_select = None
        self._set_selection_box(None)
        self._end_overlays()
        if box is None:
            return
        travelled = math.hypot(
            box["position"][0] - box["press"][0],
            box["position"][1] - box["press"][1],
        )
        if not box["active"] and travelled < DRAG_THRESHOLD:
            return
        bounds = _screen_box_bounds(box["press"], box["position"])
        crossing = box["position"][0] < box["press"][0]
        self._select_box(bounds, crossing, additive=box["additive"])
        self._follow_corner_tool_selection()
        self._redraw()

    def _cancel_box_select(self):
        """Drop the selection box drag without changing the selection."""
        if self._box_select is None and self._selection_box is None:
            return
        self._box_select = None
        self._set_selection_box(None)
        self._end_overlays()

    def _set_view_moving(self, moving):
        """Tell the view a drag is moving points, so its fixed marks wait."""
        setter = getattr(self._view_proxy(), "set_moving", None)
        if callable(setter):
            try:
                setter(bool(moving))
            except Exception:  # pragma: no cover - a view going away
                pass

    def _handle_click(self, position, additive=False):
        self._end_overlays()
        if self.tool == "polyline":
            self._click_polyline(position)
        elif self.tool == "line":
            self._click_line(position)
        elif self.tool == "arc":
            self._click_arc(position)
        elif self.tool == "arc_centre":
            self._click_arc_centre(position)
        elif self.tool == "circle":
            if self.circle_fix_plane:
                self._click_circle_plane(position)
            else:
                self._click_circle(position)
        elif self.tool == "circle3":
            self._click_circle3(position)
        elif self.tool == "point":
            self._click_point(position)
        elif self.tool in CORNER_TOOLS:
            self._click_corner_tool(position, additive)
        else:
            self._click_select(position, additive)
        # The click placed, or did not place, the point: the marker comes back
        # on the next mouse movement, for the next one.
        self._end_overlays()

    def _corner_segment_at(self, position):
        """The segment a click picks while Fillet or Chamfer is active.

        The corner tools act on segments, so a click on or near an endpoint
        counts as the segment there instead of selecting its point.  When two
        segments meet under the cursor, one not picked yet wins, so the click
        that completes the pair adds the second segment.
        """
        points = self.obj.Points
        picked = set(self.selected_segments)
        best = None
        best_distance = SEGMENT_TOLERANCE
        for index, (start, end) in enumerate(core.segments(self.obj)):
            if not (0 <= start < len(points) and 0 <= end < len(points)):
                continue
            first = self._to_screen(points[start])
            second = self._to_screen(points[end])
            if first is None or second is None:
                continue
            distance = geometry.point_segment_distance_2d(position, first, second)
            if distance > best_distance:
                continue
            if distance < best_distance or best is None:
                best, best_distance = index, distance
            elif index not in picked and best in picked:
                best, best_distance = index, distance
        return best

    def _click_corner_tool(self, position, additive=False):
        """Pick segments for the active Fillet or Chamfer tool.

        A plain click on a segment adds it to the pair instead of replacing the
        segment picked first, so the user clicks one segment and then the other.
        Two selected segments open the same dialog as when they were selected
        before the tool button was pressed.  Near an endpoint, the segment
        wins over the point so the corner can be clicked where it is.
        """
        segment = self._corner_segment_at(position)
        if segment is None:
            hit = self._hit_at(position)
            if hit is None or hit[0] != "segment":
                self._click_select(position, additive)
                self._set_note(self._corner_prompt())
                return
            segment = hit[1]
        if additive:
            self._select(
                points=self.selected_points,
                segments=_toggle(self.selected_segments, segment),
                arcs=self.selected_arcs,
                circles=self.selected_circles,
                helices=self.selected_helices,
                bsplines=self.selected_bsplines,
                ellipses=self.selected_ellipses,
                origin=self.selected_origin,
                axis=self.selected_axis,
                order=list(self.selection_order),
            )
        else:
            self._select(segments=_toggle(self.selected_segments, segment))
        self._follow_corner_tool_selection()

    def _follow_corner_tool_selection(self):
        """Apply or prompt after any selection change while a corner tool waits."""
        if self.tool not in CORNER_TOOLS:
            return
        if len(self.selected_segments) >= 2:
            self._schedule_corner_apply()
        else:
            self._set_note(self._corner_prompt())

    def _click_select(self, position, additive=False):
        """Select what a press at *position* lands on, adding with *additive*.

        The hit comes from `_hit_at`, the same order the drag start uses, so the
        two can never disagree about what the cursor is over.  Additive keeps
        every other kind and toggles the kind that was hit.
        """
        hit = self._hit_at(position)
        if hit is None:
            self._last_group_click = None
            self._last_chain_click = None
            self._last_knot_click = None
            if not additive:
                self._select()
            return
        if not additive:
            group_id = self._group_double_click(hit, position)
            if group_id is not None:
                self._select_whole_group(group_id)
                return
            if self._chain_double_click_select(hit, position):
                return
        else:
            self._last_group_click = None
            self._last_chain_click = None
            self._last_knot_click = None
        if self._knot_double_click(hit, position, additive=additive):
            return
        kind, index = hit
        if kind == "helix":
            now = time.monotonic()
            last = self._last_helix_click
            self._last_helix_click = (now, position, index)
            if not additive and _is_double_click(
                last, now, position, index, 2
            ):
                self._last_helix_click = None
                self._select(helices=[index])
                _defer(lambda index=index: self._edit_helix(index))
                return
        else:
            self._last_helix_click = None
        if kind == "origin":
            self._select(
                points=self.selected_points if additive else [],
                segments=self.selected_segments if additive else [],
                arcs=self.selected_arcs if additive else [],
                circles=self.selected_circles if additive else [],
                helices=self.selected_helices if additive else [],
                bsplines=self.selected_bsplines if additive else [],
                ellipses=self.selected_ellipses if additive else [],
                origin=(not self.selected_origin) if additive else True,
                axis=self.selected_axis if additive else None,
                order=self.selection_order if additive else [],
            )
            return
        if kind == "axis":
            # One axis at a time: a second one replaces the first, and an
            # additive click on the selected one takes it out again.
            self._select(
                points=self.selected_points if additive else [],
                segments=self.selected_segments if additive else [],
                arcs=self.selected_arcs if additive else [],
                circles=self.selected_circles if additive else [],
                helices=self.selected_helices if additive else [],
                bsplines=self.selected_bsplines if additive else [],
                ellipses=self.selected_ellipses if additive else [],
                origin=self.selected_origin if additive else False,
                axis=(
                    None
                    if additive and self.selected_axis == index
                    else index
                ),
                order=self.selection_order if additive else [],
            )
            return
        selection = {
            "points": self.selected_points if additive else [],
            "segments": self.selected_segments if additive else [],
            "arcs": self.selected_arcs if additive else [],
            "circles": self.selected_circles if additive else [],
            "helices": self.selected_helices if additive else [],
            "bsplines": self.selected_bsplines if additive else [],
            "ellipses": self.selected_ellipses if additive else [],
            "origin": self.selected_origin if additive else False,
            "axis": self.selected_axis if additive else None,
            "order": list(self.selection_order) if additive else [],
        }
        key = {
            "point": "points",
            "segment": "segments",
            "arc": "arcs",
            "circle": "circles",
            "helix": "helices",
            "bspline": "bsplines",
            "ellipse": "ellipses",
        }[kind]
        selection[key] = _toggle(selection[key], index) if additive else [index]
        if key in ("arcs", "circles"):
            entry = ("Arc" if key == "arcs" else "Circle", index)
            order = [picked for picked in selection["order"] if picked != entry]
            if entry in selection[key]:
                order.append(entry)
            selection["order"] = order
        self._select(**selection)

    def _add_point(self, position):
        """Add a point, construction too while the construction mode is on."""
        index = core.add_point(self.obj, position)
        if self.construction_mode:
            core.set_construction(self.obj, "Point", index, True)
        return index

    def _add_segment(self, start, end):
        """Add a segment, construction too while the construction mode is on."""
        index = core.add_segment(self.obj, start, end)
        if self.construction_mode:
            core.set_construction(self.obj, "Segment", index, True)
        return index

    def _add_arc(self, first, middle, last):
        """Add an arc, construction too while the construction mode is on."""
        index = core.add_arc(self.obj, first, middle, last)
        if self.construction_mode:
            core.set_construction(self.obj, "Arc", index, True)
        return index

    def _add_circle(self, centre, rim, normal, third=True):
        """Add a circle, construction too while the construction mode is on.

        A finished circle keeps a third control point, a quarter turn round the
        rim from its rim point.  Three points are what show which way a circle
        faces in space, as they do for an arc.  A caller that brings its own
        rim points - the three-point circle - passes ``third=False``.
        """
        index = core.add_circle(self.obj, centre, rim, normal)
        if self.construction_mode:
            core.set_construction(self.obj, "Circle", index, True)
        if third:
            self._add_circle_third_point(index)
        return index

    def _add_circle_third_point(self, index):
        """Put a control point across the circle from its rim point.

        The point sits a quarter turn round the rim, in the circle's plane: with
        the centre and the rim point it is what shows that plane in space.  Its
        OnCircle row keeps it on the rim, so a change of radius or plane takes
        it along, and it drags with the circle.  A circle whose rim point sits
        on its centre has no across direction and gets no third point.
        """
        try:
            centre, rim = core.circles(self.obj)[index]
            facing = core.circle_normals(self.obj)[index]
            centre_spot = tuple(float(c) for c in self.obj.Points[centre])
            rim_spot = tuple(float(c) for c in self.obj.Points[rim])
        except (IndexError, TypeError, ValueError):
            return None
        offset = geometry.sub(rim_spot, centre_spot)
        radius = core.circle_radius(self.obj, index)
        across = geometry.cross(facing, offset)
        if radius is None or radius < 1e-9 or geometry.length(across) < 1e-12:
            return None
        spot = geometry.add(
            centre_spot, geometry.scale(geometry.unit(across), float(radius))
        )
        point = self._add_point(spot)
        core.add_on_circle(self.obj, point, index, quarter=True)
        return point

    def _click_point(self, position):
        position3d = self._plane_point(position)
        if position3d is None:
            return
        index = self._edit("Add point", lambda: self._add_point(position3d))
        self._view_last_point = (
            index,
            tuple(float(c) for c in self.obj.Points[index]),
        )
        self._select(points=[index])
        self._finish_edit()
        self._note_plane_edge(position)

    def _click_line(self, position):
        """One segment: first click sets the start, the second ends it."""
        index = self._point_at(position)
        if index is None:
            return

        placed = True
        if self.chain_last is None:
            self.chain_last = index
        elif index != self.chain_last:
            start = self.chain_last
            self._edit("Add segment", lambda: self._add_segment(start, index))
            # Both ends are used now, so a later cancel has nothing to drop.
            self._draft_points = []
            # The tool stays active, ready for another segment.
            self.chain_last = None
        else:
            placed = False
            self._set_note(self._zero_length_note("the start"))
        self._select(points=[index])
        self._finish_edit()
        if placed:
            self._note_plane_edge(position)

    def _zero_length_note(self, where):
        """What to say when a click lands back on the point it starts from.

        *where* names the point for the snap case: "the start" for the Line
        tool, "the last one" for the polyline.  A held Shift+key is its own
        case: no snap had a say, so the snap gets no blame.
        """
        if self._held_name() is not None:
            return (
                "The click lands back on {0}, so there is no segment to add. "
                "Move along the line the keys hold to give it a length.".format(
                    where
                )
            )
        return (
            "The snap puts the point on {0}, so there is no segment to add. "
            "Move along the snap plane, or rotate the view to see more of "
            "it.".format(where)
        )

    def _click_polyline(self, position):
        """Chained segments: every click continues from the previous point."""
        index = self._point_at(position)
        if index is None:
            return

        placed = True
        if self.chain_last is None:
            self.chain_last = index
        elif index != self.chain_last:
            start = self.chain_last
            self._edit("Add segment", lambda: self._add_segment(start, index))
            # Both ends are used now, so a later cancel has nothing to drop.
            self._draft_points = []
            self.chain_last = index
        else:
            placed = False
            self._set_note(self._zero_length_note("the last one"))
        self._select(points=[index])
        self._finish_edit()
        if placed:
            self._note_plane_edge(position)

    def _view_direction(self):
        """The direction the camera looks along, or the sketch plane's normal.

        A view asking to place a point uses the real camera; without one (the
        console build) the sketch plane's normal is the sensible stand-in, so
        the arc still bulges within the plane.
        """
        try:
            return tuple(float(c) for c in self.view.getViewDirection())
        except Exception:  # pragma: no cover - no view to ask
            return tuple(float(c) for c in self.obj.PlaneNormal)

    def _view_up_direction(self):
        """The up direction of the view, or ``None`` when it cannot be read."""
        view = self.view
        for name in ("getUpDirection", "getUp"):
            try:
                getter = getattr(view, name, None)
                if callable(getter):
                    values = getter()
                    up = tuple(float(c) for c in values)
                    if geometry.length(up) > 1e-9:
                        return up
            except Exception:  # pragma: no cover - vary by FreeCAD version
                pass
        try:
            getter = getattr(view, "getCameraOrientation", None)
            if callable(getter):
                orientation = getter()
                if hasattr(orientation, "multVec"):
                    vector = orientation.multVec(App.Vector(0, 1, 0))
                    up = (float(vector[0]), float(vector[1]), float(vector[2]))
                    if geometry.length(up) > 1e-9:
                        return up
        except Exception:  # pragma: no cover - view without a camera API
            pass
        orientation = None
        try:
            camera = view.getCameraNode()
            orientation = camera.orientation.getValue()
        except Exception:  # pragma: no cover - view without a Coin camera
            orientation = None
        if orientation is not None:
            vector = None
            if hasattr(orientation, "multVec"):
                try:
                    vector = orientation.multVec(coin.SbVec3f(0.0, 1.0, 0.0))
                except Exception:
                    try:
                        vector = orientation.multVec(App.Vector(0, 1, 0))
                    except Exception:
                        vector = None
            if vector is not None:
                up = (float(vector[0]), float(vector[1]), float(vector[2]))
                if geometry.length(up) > 1e-9:
                    return up
            if isinstance(orientation, (tuple, list)) and len(orientation) == 4:
                x, y, z, w = (float(c) for c in orientation)
                # Rotate (0, 1, 0) by the quaternion (x, y, z, w).
                up = (
                    2.0 * (x * y - w * z),
                    1.0 - 2.0 * (x * x + z * z),
                    2.0 * (y * z + w * x),
                )
                if geometry.length(up) > 1e-9:
                    return up
        return None

    def _arc_spot(self, index):
        """Where point *index* is, for recording an end of the arc being drawn."""
        return tuple(float(c) for c in self.obj.Points[index])

    def _live_arc_pairs(self):
        """The arc's ends picked so far, as ``(index, spot)`` pairs, pruned.

        Each end is kept with the spot it was picked at, so an undo or a delete
        that removes an earlier point - which shifts every index after it -
        drops the half-drawn arc instead of aiming it at whatever point now has
        that index.  A point that went away takes its end with it.  This is the
        one reader of ``arc_ends``: everything else asks it first, so no caller
        can depend on pruning having happened somewhere else.
        """
        points = self.obj.Points
        kept = []
        for index, spot in self.arc_ends:
            if not 0 <= index < len(points):
                continue
            position = tuple(float(c) for c in points[index])
            if geometry.length(geometry.sub(position, spot)) > 1e-6:
                continue
            kept.append((index, position))
        if len(kept) != len(self.arc_ends):
            self.arc_ends = kept
        return kept

    def _live_arc_ends(self):
        """The positions of the arc's ends picked so far, dropping stale ones."""
        return [position for _index, position in self._live_arc_pairs()]

    def _arc_end_indices(self):
        """The point indices of the arc's ends picked so far."""
        return [index for index, _spot in self._live_arc_pairs()]

    def _arc_is_real(self, first, middle, last, note=True):
        """Whether the three points make an arc rather than a straight line."""
        if geometry.arc_points(first, middle, last) is not None:
            return True
        if note:
            self._arc_refuse(
                "The third point has to be off the straight line between the two "
                "ends."
            )
        return False

    def _arc_refuse(self, note, speak=True):
        """Stop the arc here and say why, in a note a refresh keeps showing.

        The refusal goes through the note channel, not the plain status line:
        the click that asked for it may have changed the sketch, and the refresh
        that follows would put the solver message over a plain status.
        """
        self._set_snap(None)
        if speak:
            self._set_note(note)
        return None, None

    def _arc_middle(self, position, note=True):
        """The third point of the arc being drawn, and the point it reuses.

        Returns ``(index, position)``: *index* is the existing point the middle
        lands on, or ``None`` with a new position.  ``(None, None)`` means there
        is no arc to make here, and *note* puts the reason in the status - the
        preview asks silently, so hovering can never hide the tool's hint.

        A point under the cursor is reused like any other placement and is taken
        as it is, a snap wins over the perpendicular - an existing point or the
        origin first, then the active global plane - and otherwise the click
        bulges the arc: the point is pulled onto the perpendicular from the line
        between the two ends, across the view, as far from that line as the
        cursor is.  So the arc reads as perpendicular to the view, and a snap
        can put its third point exactly where the snap says instead.
        """
        ends = self._live_arc_ends()
        if len(ends) != 2:
            return None, None
        first, last = ends
        indices = self._arc_end_indices()

        index = self._nearest_point(
            position, tolerance=POINT_TOLERANCE + 4.0, ignore=indices
        )
        if index is not None:
            target = self._arc_spot(index)
            self._set_snap(target)
            if not self._arc_is_real(first, target, last, note):
                return None, None
            return index, target

        view = self._view_direction()
        mode = core.snap_mode(self.obj)
        # One third point, whichever way it was chosen: an existing point or the
        # origin, the active global plane, or the bulge across the view.  The
        # checks below then ask the same questions of all of them.
        snapped = self._snap_point(position, ignore=indices)
        aimed = True
        if snapped is not None:
            # A point the click snapped to is where the third point goes.
            target, aimed = snapped, False
        elif mode in core.SNAP_PLANES:
            base = self._ray_hit(
                position, tuple(self.obj.PlaneOrigin), tuple(self.obj.PlaneNormal)
            )
            target = self._snap_plane_point(position, mode, base, note)
            if target is None:
                return self._arc_refuse(
                    "Neither the sketch plane nor the active snap plane can "
                    "take this click from the view. Rotate the view and try "
                    "again.",
                    note,
                )
        else:
            if mode == core.SNAP_VIEW:
                # The ends already lie in the plane that faces the view, so any
                # point on that plane is measured across the chord the same
                # way.  The sketch plane may be edge-on and cannot place it.
                plain = self._view_hit(position, first)
            else:
                plain = self._ray_hit(
                    position,
                    tuple(self.obj.PlaneOrigin),
                    tuple(self.obj.PlaneNormal),
                )
            if plain is None:
                return self._arc_refuse(
                    "The view cannot place the third point here. Rotate the "
                    "view and try again."
                    if mode == core.SNAP_VIEW
                    else (
                        "The sketch plane is seen edge-on, so the click cannot "
                        "be placed. Rotate the view with the navigation cube "
                        "and try again."
                    ),
                    note,
                )
            bulge = geometry.arc_bulge(first, last, view, plain)
            if bulge is None:
                return self._arc_refuse(
                    "The two ends are in line with the view, so the arc has no "
                    "side to bulge to. Rotate the view, or give the third point "
                    "a snap.",
                    note,
                )
            target = geometry.arc_middle(first, last, view, bulge)
        self._set_snap(target)
        if not self._arc_is_real(first, target, last, note):
            return None, None
        if aimed:
            # The bulge is aimed with the mouse, so how far off the line it is,
            # is a question about the screen: a click two pixels off the chord
            # makes an arc that looks straight - and one whose radius runs to
            # thousands of millimetres, with a stray point a hair off the line
            # to show for it.  A snap is honoured as it is; an aim has to be
            # clear of the line by a few pixels.
            pixels = self._pixels_per_mm(first, last, view)
            bulge = geometry.arc_bulge(first, last, view, target)
            if (
                pixels is not None
                and bulge is not None
                and abs(bulge) * pixels < ARC_CLEARANCE
            ):
                return self._arc_refuse(
                    "The third point has to be off the line between the ends: a "
                    "click this close to it would make the arc look straight.",
                    note,
                )
        return None, target

    def _arc_centre_shape(self, centre, first, target):
        """The end and middle of a centre arc, or ``None`` when there is none.

        The first rim sets the radius.  The second click sets only the end's
        direction from the centre: the end is pulled onto the same circle, so
        the two rims and the computed middle are all the same distance from
        the centre and the arc is not stretched.  ``None`` means the two arms
        are in a line, so the plane has no side to face and the click cannot
        make an arc.
        """
        first_arm = geometry.sub(first, centre)
        second_arm = geometry.sub(target, centre)
        radius = geometry.length(first_arm)
        reach = geometry.length(second_arm)
        if radius < 1e-9 or reach < 1e-9:
            return None
        across = geometry.cross(first_arm, second_arm)
        if geometry.length(across) <= 1e-9 * radius * reach:
            return None
        direction = geometry.unit(second_arm)
        end = geometry.add(centre, geometry.scale(direction, radius))
        middle = geometry.add(
            centre,
            geometry.scale(
                geometry.unit(geometry.add(geometry.unit(first_arm), direction)),
                radius,
            ),
        )
        if geometry.arc_points(first, middle, end) is None:
            return None
        return end, middle

    def _pixels_per_mm(self, first, last, view):
        """How many pixels one millimetre across the chord takes on screen.

        The middle point a millimetre from the line is measured where the arc
        is, so zoom, perspective and a rotated view are all accounted for.
        ``None`` when the chord has no across direction or the view cannot
        project it yet, so a camera that is not ready never refuses a click.
        """
        foot = geometry.arc_middle(first, last, view, 0.0)
        across = geometry.arc_middle(first, last, view, 1.0)
        if foot is None or across is None:
            return None
        start = self._to_screen(foot)
        end = self._to_screen(across)
        if start is None or end is None:
            return None
        return math.hypot(end[0] - start[0], end[1] - start[1])

    def _make_arc(self, first, middle, last, middle_position):
        """Add the arc's middle point and the arc as one edit, one undo step.

        *middle* is the existing point the middle lands on, or ``None`` to add a
        new point at *middle_position*.
        """

        def create():
            middle_index = (
                self._add_point(middle_position) if middle is None else middle
            )
            return self._add_arc(first, middle_index, last)

        return self._edit("Add arc", create)

    def _click_arc(self, position):
        """Three-point arc: the two ends first, then the point that bulges it."""
        ends = self._live_arc_pairs()
        if len(ends) < 2:
            index = self._point_at(position)
            if index is None:
                return
            if not ends:
                self.arc_ends = [(index, self._arc_spot(index))]
                self._select(points=[index])
                note = "Arc: click the other end point."
            elif index == self._arc_end_indices()[0]:
                note = "Arc: the second end has to be another point."
            else:
                self.arc_ends.append((index, self._arc_spot(index)))
                self._select(points=self._arc_end_indices())
                note = (
                    "Arc: move away from the line between the ends to bulge the "
                    "arc, then click. A point or plane snap puts the third "
                    "point there instead."
                )
            # The refresh that follows writes the solver message, so the tool's
            # own note comes after it - and survives any later refresh.
            self._finish_edit()
            self._set_note(note)
            return

        index, middle = self._arc_middle(position)
        if middle is None:
            self._end_overlays()
            return
        first, last = self._arc_end_indices()
        existing = core.arcs(self.obj)
        if index is not None and (
            (first, index, last) in existing or (last, index, first) in existing
        ):
            # The same three points again: an identical edge nobody can see.
            self._end_overlays()
            self._set_note("That arc is already there: click another third point.")
            return
        arc = self._make_arc(first, index, last, middle)
        self.arc_ends = []
        self._draft_points = []
        self._select(arcs=[arc])
        self._finish_edit()
        self._set_note(
            "Arc added. Click one end point of the next one, or press Escape to "
            "finish."
        )

    def _click_arc_centre(self, position):
        """Centre-first arc: the centre, the first rim, then the second rim.

        The centre is a reference click, not a new point: the arc keeps the two
        rim points and the middle point its three-point form needs.  The first
        rim gives the radius; the second click sets only the other end's
        direction, and the end is pulled onto the same circle.
        """
        centre = self._live_arc_centre()
        if centre is None:
            index, spot = self._circle_centre_at(position)
            if spot is None:
                return
            self.arc_centre = (index, tuple(float(c) for c in spot))
            self.arc_centre_rim = None
            self._select(points=[index] if index is not None else [])
            self._finish_edit()
            self._set_note(
                "Centre Arc: click the first rim point. The centre sets the "
                "radius; it is not added as a point."
            )
            return

        _centre_index, centre_spot = centre
        rim = self._live_arc_centre_rim()
        if rim is None:
            index, target, _normal = self._circle_rim(
                position,
                centre=centre,
                need_normal=True,
                shape="arc",
                point="first rim point",
            )
            if target is None:
                return
            if index is None:
                index = self._edit("Add point", lambda: self._add_point(target))
                self._draft_point(index)
            self.arc_centre_rim = (
                index,
                tuple(float(c) for c in self.obj.Points[index]),
            )
            self._select(points=[index])
            self._finish_edit()
            self._set_note(
                "Centre Arc: click the second rim point. An empty click lands "
                "on the circle at the first rim's distance from the centre; a "
                "point you click must already be on that circle."
            )
            return

        first_index, first_spot = rim
        _index, target, _normal = self._circle_rim(
            position,
            centre=centre,
            need_normal=False,
            ignore=(first_index,),
            shape="arc",
            point="second rim point",
        )
        if target is None:
            return
        picked = self._exact_point(target, ignore=(first_index,))
        if picked is not None:
            radius = geometry.length(geometry.sub(first_spot, centre_spot))
            reach = geometry.length(geometry.sub(target, centre_spot))
            if abs(reach - radius) > 1e-6:
                self._end_overlays()
                self._set_note(
                    "Centre Arc: that point is not on the first rim's circle. "
                    "Click an empty spot to place the second rim on the circle, "
                    "or a point at the first rim's distance from the centre."
                )
                return
        if geometry.length(geometry.sub(target, first_spot)) < 1e-9:
            self._end_overlays()
            self._set_note(
                "Centre Arc: the second rim point has to be a different spot "
                "from the first."
            )
            return
        shape = self._arc_centre_shape(centre_spot, first_spot, target)
        if shape is None:
            self._end_overlays()
            self._set_note(
                "Centre Arc: the second rim point is on the line through the "
                "centre and the first rim, so the arc has no plane. Click off "
                "that line."
            )
            return
        end, middle = shape

        end_index = self._exact_point(end, ignore=(first_index,))
        middle_index = self._exact_point(middle, ignore=(first_index, end_index))
        existing = core.arcs(self.obj)
        if (
            end_index is not None
            and middle_index is not None
            and (
                (first_index, middle_index, end_index) in existing
                or (end_index, middle_index, first_index) in existing
            )
        ):
            self._end_overlays()
            self._set_note(
                "That arc is already there: click another second rim point."
            )
            return

        def create():
            end_ref = self._add_point(end) if end_index is None else end_index
            middle_ref = (
                self._add_point(middle) if middle_index is None else middle_index
            )
            return self._add_arc(first_index, middle_ref, end_ref)

        arc = self._edit("Add arc", create)
        self.arc_centre = None
        self.arc_centre_rim = None
        self._draft_points = []
        self._select(arcs=[arc])
        self._finish_edit()
        self._set_note(
            "Centre Arc added. Click the centre of the next arc, or press "
            "Escape to finish."
        )

    def _arc_ends_from_selection(self):
        """Take the two selected points as the arc's ends, when there are two.

        The third point is still the tool's to place - perpendicular to the view
        or snapped - so pressing Arc 3P with two points selected leaves one
        click rather than drawing an arc nobody could aim.  Returns a note for
        the status line, or ``None`` when the selection is not two points.
        """
        if len(self.selected_points) != 2:
            return None
        if (
            self.selected_segments
            or self.selected_arcs
            or self.selected_circles
            or self.selected_ellipses
            or self.selected_helices
            or self.selected_bsplines
            or self.selected_origin
        ):
            return None
        points = self.obj.Points
        first, last = self.selected_points
        if not (0 <= first < len(points) and 0 <= last < len(points)):
            return None
        first_spot, last_spot = self._arc_spot(first), self._arc_spot(last)
        if geometry.length(geometry.sub(first_spot, last_spot)) < 1e-9:
            return "Arc: the two selected points are on the same spot."
        self.arc_ends = [(first, first_spot), (last, last_spot)]
        return (
            "Arc: the two selected points are its ends. Move away from the line "
            "between them to bulge the arc, then click to place it."
        )

    def _circle_centre_at(self, position):
        """Where the circle's centre goes: a point under the cursor, or a spot.

        A point under the cursor is reused like any other placement; otherwise
        the centre is placed like a point of the other tools, on the sketch
        plane and after the active snap.  When that plane is seen edge-on the
        click lands on the plane through the sketch origin that faces the
        camera instead: a circle does not need the sketch plane, so the tool
        still works from a side view, where the other tools cannot place one.
        """
        index = self._nearest_point(position, tolerance=POINT_TOLERANCE + 4.0)
        if index is not None:
            return index, tuple(float(c) for c in self.obj.Points[index])
        mode = core.snap_mode(self.obj)
        if mode == core.SNAP_VIEW:
            # The centre starts at the plane that faces the camera: at the
            # origin's depth until a point has been picked or drawn.
            return None, self._view_plane_point(position, note=False)
        origin = tuple(self.obj.PlaneOrigin)
        hit = self._ray_hit(position, origin, tuple(self.obj.PlaneNormal))
        if hit is None:
            hit = self._ray_hit(position, origin, self._view_direction())
        if hit is None:  # pragma: no cover - the camera plane is never edge-on
            self._set_snap(None)
            return None, None
        if mode in core.SNAP_PLANES:
            return None, self._snap_plane_point(position, mode, hit)
        return None, self._snapped_position(hit, position)

    def _live_pair(self, pair):
        """The ``(index, position)`` of a picked point, or ``None`` when it moved.

        Each point is kept with the spot it was picked at, so an undo or a
        delete that shifts every later index drops the half-drawn geometry
        instead of aiming it at whatever point took that index.
        """
        if pair is None:
            return None
        index, spot = pair
        points = self.obj.Points
        if not 0 <= index < len(points):
            return None
        position = tuple(float(c) for c in points[index])
        if geometry.length(geometry.sub(position, spot)) > 1e-6:
            return None
        return index, position

    def _live_circle_centre(self):
        """The centre of the circle being drawn, or ``None`` when it moved.

        ``None`` when no centre is waiting, or when an undo or a delete shifted
        it away from the spot it was picked at.
        """
        centre = self._live_pair(self.circle_centre)
        if centre is None:
            self.circle_centre = None
        return centre

    def _live_circle_rims(self):
        """The rim points picked so far, as ``(index, position)`` pairs, pruned."""
        kept = []
        for pair in self.circle_rims:
            live = self._live_pair(pair)
            if live is not None:
                kept.append(live)
        if len(kept) != len(self.circle_rims):
            self.circle_rims = kept
        return kept

    def _live_circle_plane_centre(self):
        """The centre of the centre-first circle, or ``None`` when it moved."""
        centre = self._live_pair(self.circle_plane_centre)
        if centre is None:
            self.circle_plane_centre = None
        return centre

    def _live_circle_plane_rim(self):
        """The rim point of the centre-first circle, or ``None`` when it moved."""
        rim = self._live_pair(self.circle_plane_rim)
        if rim is None:
            self.circle_plane_rim = None
        return rim

    def _live_arc_centre(self):
        """The centre of the centre arc, or ``None`` when it moved.

        A centre on an existing point is dropped when that point moves or goes
        away, as the circle's centre is.  A centre clicked on empty space is a
        fixed reference and cannot move.
        """
        if self.arc_centre is None:
            return None
        index, spot = self.arc_centre
        if index is None:
            return None, tuple(float(c) for c in spot)
        centre = self._live_pair((index, spot))
        if centre is None:
            self.arc_centre = None
        return centre

    def _live_arc_centre_rim(self):
        """The first rim of the centre arc, or ``None`` when it moved."""
        rim = self._live_pair(self.arc_centre_rim)
        if rim is None:
            self.arc_centre_rim = None
        return rim

    def _circle_refuse(self, note, speak=True):
        """Stop the circle here and say why, in a note a refresh keeps showing."""
        self._set_snap(None)
        if speak:
            self._set_note(note)
        return None, None, None

    def _circle_rim(
        self,
        position,
        note=True,
        centre=None,
        need_normal=True,
        ignore=(),
        shape="circle",
        point="second point",
    ):
        """The point the circle's radius is measured to, and the circle's plane.

        Returns ``(index, position, normal)``: *index* is the existing point the
        rim lands on, or ``None`` with a new position, and *normal* is the plane
        the circle is drawn in.  ``(None, None, None)`` means there is no circle
        to make here, and *note* puts the reason in the status - the preview asks
        silently, so hovering can never hide the tool's hint.

        *centre* is the ``(index, spot)`` a caller already holds, or ``None`` for
        the live centre of the two-click circle.  With *need_normal* false the
        caller's third point will fix the plane, so a rim in line with the view
        is accepted as long as it is some distance from the centre.

        A point under the cursor is reused as it is.  Otherwise a snap wins over
        the aim - an existing point or the origin first, then the active global
        plane - and without one the click lands on the plane through the centre
        that faces the camera, so the circle is drawn across the screen, facing
        the view.  Either way the plane is as square to the view as the two
        points allow, which is what makes an aimed radius perpendicular to it.
        *ignore* skips points the caller is already using, such as the first rim
        of a centre arc when its second rim is picked.  *shape* and *point* name
        the element and the click in the refusal notes, so the centre arc says
        "arc" and "first rim point" rather than the circle's words.
        """
        if centre is None:
            centre = self._live_circle_centre()
        if centre is None:
            return None, None, None
        centre_index, centre_spot = centre
        view = self._view_direction()
        ignored = tuple(ignore)
        if centre_index is not None:
            ignored += (centre_index,)

        index = self._nearest_point(
            position, tolerance=POINT_TOLERANCE + 4.0, ignore=ignored
        )
        if index is not None:
            target = tuple(float(c) for c in self.obj.Points[index])
            self._set_snap(target)
            if geometry.length(geometry.sub(target, centre_spot)) < 1e-9:
                return self._circle_refuse(
                    "The {} has to be a different spot from the centre.".format(
                        point
                    ),
                    note,
                )
            normal = geometry.circle_normal(centre_spot, target, view)
            if normal is None and need_normal:
                return self._circle_refuse(
                    "The {} has to be a different spot from the centre, and off "
                    "the line of sight, or the {} is only seen edge-on.".format(
                        point, shape
                    ),
                    note,
                )
            return index, target, normal

        # The plane through the centre that faces the camera: a click there is
        # exactly the radius the circle looks like it has.
        plain = self._ray_hit(position, centre_spot, view)
        if plain is None:  # pragma: no cover - that plane is never edge-on
            return self._circle_refuse(
                "The view is looking along the {}'s plane, so the click "
                "cannot be placed. Rotate the view and try again.".format(shape),
                note,
            )
        snapped = self._snap_point(position, ignore=ignored)
        aimed = True
        if snapped is not None:
            target, aimed = snapped, False
        elif core.snap_mode(self.obj) in core.SNAP_PLANES:
            target = self._snap_plane_point(
                position, core.snap_mode(self.obj), plain, note
            )
            if target is None:
                return self._circle_refuse(
                    "Neither the {}'s plane nor the active snap plane can "
                    "take this click from the view. Rotate the view and try "
                    "again.".format(shape),
                    note,
                )
        else:
            target = plain
        self._set_snap(target)
        if geometry.length(geometry.sub(target, centre_spot)) < 1e-9:
            return self._circle_refuse(
                "The {} has to be a different spot from the centre.".format(point),
                note,
            )
        normal = geometry.circle_normal(centre_spot, target, view)
        if normal is None and need_normal:
            return self._circle_refuse(
                "The {} is in line with the view from the centre: the {} "
                "would be seen edge-on. Rotate the view, or give the {} a "
                "snap.".format(point, shape, point),
                note,
            )
        if aimed:
            # An aimed radius is a question about the screen: a click on the
            # centre makes a circle too small to see, and one too close to it
            # is the same circle as the point it was drawn from.
            centre_screen = self._to_screen(centre_spot)
            target_screen = self._to_screen(target)
            if centre_screen is not None and target_screen is not None:
                pixels = math.hypot(
                    target_screen[0] - centre_screen[0],
                    target_screen[1] - centre_screen[1],
                )
                if pixels < CIRCLE_CLEARANCE:
                    return self._circle_refuse(
                        "The {} is too small: click further from the centre.".format(
                            shape
                        ),
                        note,
                    )
        return None, target, normal

    def _make_circle(self, centre, rim, rim_position, normal):
        """Add the circle's rim point and the circle as one edit, one undo step.

        *rim* is the existing point the rim lands on, or ``None`` to add a new
        point at *rim_position*.
        """

        def create():
            rim_index = self._add_point(rim_position) if rim is None else rim
            return self._add_circle(centre, rim_index, normal)

        return self._edit("Add circle", create)

    def _click_circle(self, position):
        """Two-point circle: the centre first, then a point on the circle."""
        centre = self._live_circle_centre()
        if centre is None:
            index, spot = self._circle_centre_at(position)
            if index is None:
                if spot is None:
                    return
                index = self._edit("Add point", lambda: self._add_point(spot))
                self._draft_point(index)
            self.circle_centre = (
                index,
                tuple(float(c) for c in self.obj.Points[index]),
            )
            self._select(points=[index])
            self._finish_edit()
            self._set_note(
                "Circle: click the spot that gives the radius. Across the view "
                "the circle faces you; a point or plane snap decides its plane "
                "instead."
            )
            return

        centre_index, centre_spot = centre
        index, target, normal = self._circle_rim(position)
        if target is None:
            self._end_overlays()
            return
        if index is not None and core.circle_exists(
            self.obj, centre_index, index, normal
        ):
            self._end_overlays()
            self._set_note(
                "That circle is already there: click a spot that gives it a "
                "radius it does not have yet."
            )
            return
        circle = self._make_circle(centre_index, index, target, normal)
        self.circle_centre = None
        self._draft_points = []
        self._select(circles=[circle])
        self._finish_edit()
        self._set_note(
            "Circle added. Click the centre of the next one, or press Escape to "
            "finish."
        )

    def _circle3_point(self, position, anchor=None, ignore=(), note=True):
        """Where the next point of the three-point circle goes.

        Returns ``(index, position)``: *index* is the existing point the click
        reuses, or ``None`` with a new position.  A point under the cursor
        wins; otherwise the click lands on the plane through *anchor* that
        faces the camera, so the circle is aimed across the view, and the
        active point or plane snap moves the spot to where the snap says.

        ``(None, None)`` means the view cannot place the point.  *note* puts the
        reason in the status; the preview asks silently.
        """
        index = self._nearest_point(
            position, tolerance=POINT_TOLERANCE + 4.0, ignore=ignore
        )
        if index is not None:
            target = tuple(float(c) for c in self.obj.Points[index])
            self._set_snap(target)
            return index, target
        mode = core.snap_mode(self.obj)
        view = self._view_direction()
        if mode == core.SNAP_VIEW:
            # The plane that faces the camera, through the last point picked
            # or drawn; the sketch origin fixes the depth before there is one.
            plain = self._view_hit(position)
        else:
            plain = None
            if anchor is not None:
                plain = self._ray_hit(position, anchor, view)
            if plain is None:
                # The sketch plane is the first choice for a point that has no
                # anchor yet; a sketch plane seen edge-on falls back to the
                # one through the sketch origin that faces the camera, as the
                # two-click circle's centre does.
                plain = self._ray_hit(
                    position,
                    tuple(self.obj.PlaneOrigin),
                    tuple(self.obj.PlaneNormal),
                )
            if plain is None and anchor is None:
                # The sketch plane is edge-on: place the point on the plane
                # through the origin that faces the camera, so a circle can
                # still start from a side or front view.
                plain = self._ray_hit(
                    position, tuple(self.obj.PlaneOrigin), view
                )
        if plain is None:  # pragma: no cover - the camera plane is never edge-on
            self._set_snap(None)
            if note:
                self._set_status(
                    "The view is looking along the plane a point would be "
                    "placed on, so the click cannot be placed. Rotate the view "
                    "and try again."
                )
            return None, None
        snapped = self._snap_point(position, ignore=ignore)
        if snapped is not None:
            target = snapped
        elif mode in core.SNAP_PLANES:
            target = self._snap_plane_point(position, mode, plain, note)
            if target is None:
                return None, None
        else:
            target = plain
        self._set_snap(target)
        return None, target

    def _circle3_line_gap(self, first, second, target):
        """Screen distance from *target* to the line through *first* and *second*.

        ``None`` when the view cannot project the three points, so a camera
        that is not ready never refuses a click.
        """
        first_screen = self._to_screen(first)
        second_screen = self._to_screen(second)
        target_screen = self._to_screen(target)
        if first_screen is None or second_screen is None or target_screen is None:
            return None
        return _point_line_distance(target_screen, first_screen, second_screen)

    def _circle_plane(self, centre_spot, rim_spot, target):
        """The normal and radius the centre-first third point gives, or a reason.

        The third point only fixes the plane; the radius is the centre-to-rim
        distance measured in that plane.  Returns ``((normal, radius), "")``,
        or ``(None, note)`` when the third point is on the centre-rim line, too
        close to it on screen, or leaves the rim on the plane's normal.
        """
        gap = self._circle3_line_gap(centre_spot, rim_spot, target)
        if gap is not None and gap < CIRCLE3_LINE_CLEARANCE:
            return None, (
                "Circle: the third point is too close to the line between "
                "the centre and the rim, so it cannot fix the plane. Click "
                "further off that line."
            )
        normal = geometry.unit(
            geometry.cross(
                geometry.sub(rim_spot, centre_spot),
                geometry.sub(target, centre_spot),
            )
        )
        if normal is None:
            return None, (
                "Circle: the third point is on the line between the centre "
                "and the rim, so there is no plane to fix. Click off that line."
            )
        radius = geometry.circle_radius(centre_spot, rim_spot, normal)
        if radius <= 1e-9:
            return None, (
                "Circle: the rim point lies on the plane's normal, so the "
                "circle has no radius. Click a rim point across the view, or "
                "snap it off that line."
            )
        return (normal, radius), ""

    def _click_circle3(self, position):
        """Three-point circle: three points on the rim make the circle.

        The circumcentre is added as the circle's centre point, and the first
        rim point is the circle's rim: the other two stay ordinary sketch
        points that the circle passes through.  The circle, its centre, and a
        newly placed third point all go in as one edit.
        """
        rims = self._live_circle_rims()
        if len(rims) < 2:
            anchor = rims[0][1] if rims else None
            index, target = self._circle3_point(
                position, anchor, ignore=[ref for ref, _spot in rims]
            )
            if target is None:
                return
            if any(
                geometry.length(geometry.sub(target, spot)) < 1e-9
                for _ref, spot in rims
            ):
                self._end_overlays()
                self._set_note("Circle 3P: click a different point each time.")
                return
            if index is None:
                index = self._edit("Add point", lambda: self._add_point(target))
                self._draft_point(index)
            self.circle_rims.append(
                (index, tuple(float(c) for c in self.obj.Points[index]))
            )
            self._select(points=[index])
            self._finish_edit()
            self._set_note(
                "Circle 3P: click the second point on the circle."
                if len(rims) == 0
                else "Circle 3P: click the third point on the circle."
            )
            return

        first_index, first_spot = rims[0]
        second_index, second_spot = rims[1]
        index, target = self._circle3_point(
            position, first_spot, ignore=[first_index, second_index]
        )
        if target is None:
            return
        if any(
            geometry.length(geometry.sub(target, spot)) < 1e-9
            for _ref, spot in rims
        ):
            self._end_overlays()
            self._set_note("Circle 3P: click a different point each time.")
            return
        gap = self._circle3_line_gap(first_spot, second_spot, target)
        if gap is not None and gap < CIRCLE3_LINE_CLEARANCE:
            # On the line there is no circle at all; a hair off it there is a
            # circle so large that a camera rounding error decides its centre.
            # The aim has to be clear of the line, exactly as an arc's is.
            self._end_overlays()
            self._set_note(
                "Circle 3P: the third point is too close to the line through the "
                "first two. On that line there is no circle, and nearly on it "
                "the circle is too big to aim. Click further off that line."
            )
            return
        circle = geometry.circle_through(first_spot, second_spot, target)
        if circle is None:
            self._end_overlays()
            self._set_note(
                "Circle 3P: the three points are in a line, so there is no "
                "circle through them. Click a point off that line."
            )
            return
        centre, _radius = circle
        normal = geometry.unit(
            geometry.cross(
                geometry.sub(second_spot, first_spot),
                geometry.sub(target, first_spot),
            )
        )

        def create():
            third_index = self._add_point(target) if index is None else index
            centre_index = self._add_point(centre)
            # The three clicked points are the control points this circle
            # needs, so it gets no fourth one from the ordinary circle path.
            circle_index = self._add_circle(
                centre_index, first_index, normal, third=False
            )
            # The first rim point is the circle's rim; the other two are held
            # on it, so they ride the circle when it is dragged or resized.
            core.add_on_circle(self.obj, second_index, circle_index)
            core.add_on_circle(self.obj, third_index, circle_index)
            return circle_index

        circle_index = self._edit("Add circle", create)
        self.circle_rims = []
        self._draft_points = []
        self._select(circles=[circle_index])
        self._finish_edit()
        self._set_note(
            "Circle added with its three points held on it. Press Escape to "
            "drag the circle, or click the first point of the next one."
        )

    def _click_circle_plane(self, position):
        """Centre-first three-point circle: centre, rim, then the plane point.

        The centre and rim are ordinary points and give the radius.  The third
        point is placed on the sketch plane, or at a snap, and fixes the
        circle's plane; it is a temporary reference and is not added to the
        sketch.
        """
        centre = self._live_circle_plane_centre()
        if centre is None:
            index, spot = self._circle_centre_at(position)
            if index is None:
                if spot is None:
                    return
                index = self._edit("Add point", lambda: self._add_point(spot))
                self._draft_point(index)
            self.circle_plane_centre = (
                index,
                tuple(float(c) for c in self.obj.Points[index]),
            )
            self.circle_plane_rim = None
            self._select(points=[index])
            self._finish_edit()
            self._set_note(
                "Circle: click a point on the rim. It is aimed across the "
                "view, or at a snap."
            )
            return

        centre_index, centre_spot = centre
        rim = self._live_circle_plane_rim()
        if rim is None:
            index, target, _normal = self._circle_rim(
                position, centre=centre, need_normal=False
            )
            if target is None:
                return
            if index is None:
                index = self._edit("Add point", lambda: self._add_point(target))
                self._draft_point(index)
            self.circle_plane_rim = (
                index,
                tuple(float(c) for c in self.obj.Points[index]),
            )
            self._select(points=[index])
            self._finish_edit()
            self._set_note(
                "Circle: click a third point that fixes the circle's plane. "
                "It must be off the line between the centre and the rim."
            )
            return

        rim_index, rim_spot = rim
        _index, target = self._circle3_point(
            position, ignore=(centre_index, rim_index)
        )
        if target is None:
            return
        if any(
            geometry.length(geometry.sub(target, spot)) < 1e-9
            for spot in (centre_spot, rim_spot)
        ):
            self._end_overlays()
            self._set_note("Circle: click a different point each time.")
            return
        plane, note = self._circle_plane(centre_spot, rim_spot, target)
        if plane is None:
            self._end_overlays()
            self._set_note(note)
            return
        normal, _radius = plane
        if core.circle_exists(self.obj, centre_index, rim_index, normal):
            self._end_overlays()
            self._set_note(
                "Circle: that circle is already there. Click a different "
                "rim or third point."
            )
            return

        def create():
            return self._add_circle(centre_index, rim_index, normal)

        circle_index = self._edit("Add circle", create)
        self.circle_plane_centre = None
        self.circle_plane_rim = None
        self._draft_points = []
        self._select(circles=[circle_index])
        self._finish_edit()
        self._set_note(
            "Circle added from its centre; the third point fixed its plane. "
            "Click the centre of the next one, or press Escape to drag the "
            "circle."
        )

    def _placement(self, position):
        """What a click of the line or polyline tools makes here.

        Returns ``(index, position3d)``: the existing point the click reuses,
        with its position, or ``None`` and the spot a new point goes on (also
        ``None`` when the plane cannot be placed).  A point within the pick
        tolerance is reused; so is a point a snap lands exactly on, even when
        the cursor is far from it.  A held Shift+axis, or Shift+P, keeps a new
        point on its line, so it wins over the point snap - except for a point
        that already lies on that line, which is the better target because
        landing on it keeps the chain joined up.

        The click and the preview both ask this, so the rubber band and the
        snap marker can never show a spot the click then abandons.
        """
        held = self._held_name() if self.chain_last is not None else None
        index = self._nearest_point(position, tolerance=POINT_TOLERANCE + 4.0)
        if index is not None and (
            held is None or self._on_line(index, self._held_direction(held))
        ):
            return index, tuple(float(c) for c in self.obj.Points[index])
        target = self._next_position(position)
        if target is None:
            return None, None
        # A snap can put the click exactly on an existing point even when the
        # cursor is not near it: reuse that point rather than add a second one
        # on the same spot, which would make a zero-length segment.
        points = self.obj.Points
        for other in range(len(points) - 1, -1, -1):
            point = points[other]
            if geometry.length(geometry.sub(tuple(point), target)) < 1e-9:
                return other, tuple(float(c) for c in point)
        return None, target

    def _point_at(self, position):
        """The existing point under the cursor, or a new one where it lands."""
        index, position3d = self._placement(position)
        if index is not None:
            return index
        if position3d is None:
            return None
        return self._draft_point(self._add_point(position3d))

    def _draft_point(self, index):
        """Remember a point the running tool placed, for a cancelled element."""
        self._draft_points.append(
            (index, tuple(float(c) for c in self.obj.Points[index]))
        )
        return index

    def _live_draft(self, pair):
        """The current index of a draft point, or ``None`` when it is gone.

        A delete or an undo before the point moves its index but not the point
        itself, so a failed index match looks for the one point still on the
        recorded spot.  More than one point on the spot is ambiguous, and no
        point there means the draft went with the delete.
        """
        index, spot = pair
        points = self.obj.Points
        if 0 <= index < len(points):
            position = tuple(float(c) for c in points[index])
            if geometry.length(geometry.sub(position, spot)) <= 1e-6:
                return index
        matches = [
            other
            for other in range(len(points))
            if geometry.length(
                geometry.sub(tuple(float(c) for c in points[other]), spot)
            )
            <= 1e-6
        ]
        if len(matches) == 1:
            return matches[0]
        return None

    def _on_line(self, index, direction):
        """Whether point *index* sits on the direction line through the chain's start.

        Only an exact fit counts: a point a hair off the line would break the
        direction the key asks for, which is worse than a fresh point.
        """
        points = self.obj.Points
        if self.chain_last is None:
            return False
        if not (0 <= index < len(points) and 0 <= self.chain_last < len(points)):
            return False
        start = tuple(float(c) for c in points[self.chain_last])
        offset = geometry.sub(tuple(float(c) for c in points[index]), start)
        along = geometry.dot(offset, direction)
        away = geometry.sub(offset, geometry.scale(direction, along))
        return geometry.length(away) < 1e-6

    def _delete_key(self, watched=None):
        """Delete the selected sketch elements and the constraints they held.

        One press is one undo step, however many elements go with it: deleting
        a point also takes the segments, arcs and circles that run through it,
        and `core.delete_elements` is what keeps that order right.

        *watched* is the widget the key was delivered to, when the caller knows
        it, and the one with the focus otherwise.  A text field - the panel's
        coordinate boxes, FreeCAD's Python console - keeps its own Delete, which
        edits text, and a selected constraint row is removed with the panel's
        own button.  Everywhere else the key is the panel's whether or not
        anything is selected: left for FreeCAD it would delete the selected
        document object, the sketch.
        """
        if self._closed or self._drag is not None:
            return
        if _takes_text_editing(watched):
            return
        if _key_target(watched) is self.constraint_list:
            # The list is where constraints are removed, and a row is what the
            # user is aiming at: say which button does it rather than take
            # geometry instead.  The list is asked as a whole, because a label
            # written under the focus that has been refreshed has no row yet.
            self._set_status(
                "Select a constraint or constraints and press Remove selected "
                "constraint to delete them: the Delete key removes sketch "
                "elements."
            )
            return
        if not (
            self.selected_points
            or self.selected_segments
            or self.selected_arcs
            or self.selected_circles
            or self.selected_ellipses
            or self.selected_helices
            or self.selected_bsplines
        ):
            if self.selected_origin:
                # Selected, and the one thing a sketch cannot lose.
                self._set_status("The sketch origin cannot be deleted.")
            elif self.selected_axis is not None:
                # The axes are references, not geometry to remove.
                self._set_status(
                    "The origin axes cannot be deleted: they are fixed references."
                )
            else:
                # The key acts on the selection, not on what is under the
                # cursor: say so instead of doing nothing at all.
                self._set_status(
                    "Select a point, segment, arc, circle, ellipse or helix "
                    "first, then press Delete."
                )
            return
        removed = self._edit(
            "Delete selection",
            lambda: core.delete_elements(
                self.obj,
                self.selected_points,
                self.selected_segments,
                self.selected_arcs,
                self.selected_circles,
                helix_indices=self.selected_helices,
                bspline_indices=self.selected_bsplines,
                ellipse_indices=self.selected_ellipses,
            ),
        )
        if not removed:
            # Everything that was selected had already gone.
            self._select()
            return
        self._reset_drawing_after_reindex()
        self._select()
        self._finish_edit()
        self._set_note(
            "Deleted {} element{} from the sketch.".format(
                removed, "" if removed == 1 else "s"
            )
        )

    # -- copy and paste --------------------------------------------------------

    def _copy_selection(self):
        """Copy the selected sketch geometry into the panel's clipboard."""
        if not (
            self.selected_points
            or self.selected_segments
            or self.selected_arcs
            or self.selected_circles
            or self.selected_ellipses
            or self.selected_helices
            or self.selected_bsplines
        ):
            self._set_status("Select sketch geometry to copy.")
            return False
        snapshot = core.copy_elements(
            self.obj,
            points=self.selected_points,
            segments=self.selected_segments,
            arcs=self.selected_arcs,
            circles=self.selected_circles,
            bsplines=self.selected_bsplines,
            ellipses=self.selected_ellipses,
            helices=self.selected_helices,
        )
        if snapshot is None:
            self._set_status("Select sketch geometry to copy.")
            return False
        self._clipboard = snapshot
        total = sum(
            len(snapshot.get(key) or []) for key in _COPY_COUNT_KEYS
        )
        group_ids = core.snapshot_group_ids(snapshot)
        selected_groups = core.group_ids_for_selection(
            self.obj,
            points=self.selected_points,
            segments=self.selected_segments,
            arcs=self.selected_arcs,
            circles=self.selected_circles,
            helices=self.selected_helices,
            bsplines=self.selected_bsplines,
            ellipses=self.selected_ellipses,
        )
        if group_ids:
            message = (
                "Copied {} geometry element{} in {} whole group{}. Paste gives an "
                "unconstrained copy in new group{}.".format(
                    total,
                    "" if total == 1 else "s",
                    len(group_ids),
                    "" if len(group_ids) == 1 else "s",
                    "" if len(group_ids) == 1 else "s",
                )
            )
        else:
            message = (
                "Copied {} geometry element{}. Paste gives an unconstrained copy.".format(
                    total, "" if total == 1 else "s"
                )
            )
        if snapshot.get("helices"):
            message += (
                " Helices and spirals copy with their helpers and source geometry."
            )
        if any(group_id not in group_ids for group_id in selected_groups):
            message += (
                " Group membership is kept only when the whole group is copied."
            )
        self._set_status(message)
        return True

    def _paste_selection(self):
        """Paste an unconstrained copy of the copied geometry and select it."""
        if self._clipboard is None:
            self._set_status(
                "Nothing to paste. Select geometry and press Ctrl+C first."
            )
            return False
        # Drop unfinished drawing points first, so the pasted points get fresh
        # indices after them and the tool does not continue from a stale one.
        self._reset_drawing_after_reindex()
        result = self._edit(
            "Paste geometry", lambda: core.paste_elements(self.obj, self._clipboard)
        )
        if not result:
            self._set_status("Nothing was pasted.")
            return False
        total = sum(
            len(result.get(key) or []) for key in _COPY_COUNT_KEYS
        )
        self._select(
            points=result["points"],
            segments=result["segments"],
            arcs=result["arcs"],
            circles=result["circles"],
            ellipses=result.get("ellipses", []),
            helices=result.get("helices", []),
            bsplines=result.get("bsplines", []),
        )
        self._finish_edit()
        groups = result.get("groups") or []
        if groups:
            self._set_status(
                "Pasted {} geometry element{} as unconstrained geometry in {} new "
                "group{}. Drag the selection to move the copy.".format(
                    total,
                    "" if total == 1 else "s",
                    len(groups),
                    "" if len(groups) == 1 else "s",
                )
            )
        else:
            self._set_status(
                "Pasted {} geometry element{} as unconstrained geometry. Drag the "
                "selection to move the copy.".format(
                    total, "" if total == 1 else "s"
                )
            )
        return True

    def _copy_key(self, watched=None):
        """Ctrl+C key handler; a text field keeps its own copy."""
        if self._closed or self._drag is not None:
            return False
        if _takes_text_editing(watched) or _dialog_open():
            return False
        self._copy_selection()
        return True

    def _paste_key(self, watched=None):
        """Ctrl+V key handler; a text field keeps its own paste."""
        if self._closed or self._drag is not None:
            return False
        if _takes_text_editing(watched) or _dialog_open():
            return False
        self._paste_selection()
        return True

    # -- picking ---------------------------------------------------------------

    def _to_screen(self, position3d):
        try:
            screen = self.view.getPointOnScreen(App.Vector(*position3d))
        except Exception:  # a point behind the camera, or no camera yet
            return None
        return (float(screen[0]), float(screen[1]))

    def _origin_at(self, position, tolerance=POINT_TOLERANCE):
        """True when *position* is on the sketch origin."""
        screen = self._to_screen(tuple(self.obj.PlaneOrigin))
        if screen is None:
            return False
        return math.hypot(screen[0] - position[0], screen[1] - position[1]) <= tolerance

    def _axis_at(self, position, tolerance=AXIS_TOLERANCE):
        """Index of the origin axis line under *position*, or ``None``.

        The lines are the endless ones the panel draws through the plane
        origin, so this projects the same direction and measures the distance
        to that screen line.  An axis that points at the camera has no line to
        pick; the origin dot is checked before the axes, so it still wins.
        """
        try:
            origin = tuple(float(c) for c in self.obj.PlaneOrigin)
            view = geometry.unit(
                tuple(float(c) for c in self.view.getViewDirection())
            )
        except Exception:  # pragma: no cover - no camera yet
            return None
        if geometry.length(view) < 1e-9:
            return None
        screen_origin = self._to_screen(origin)
        if screen_origin is None:
            return None
        step = max(float(getattr(self.obj, "PlaneSize", 100.0)), 1.0) * 0.25
        best = None
        best_distance = tolerance
        for axis, name in enumerate(("X", "Y", "Z")):
            across = geometry.axis_view_direction(GLOBAL_AXES[name], view)
            if across is None:
                continue  # points at the camera: it has no line on screen
            far = tuple(origin[i] + across[i] * step for i in range(3))
            screen_far = self._to_screen(far)
            if screen_far is None:
                continue
            distance = _point_line_distance(position, screen_origin, screen_far)
            if distance < best_distance:
                best, best_distance = axis, distance
        return best

    def _exact_point(self, position, ignore=()):
        """Index of the point at *position*, or ``None``.

        Only a point on the exact spot counts.  The centre arc computes its end
        and middle, so reusing a point a little off would make the arc the
        wrong shape rather than merely moving it.
        """
        ignored = set(ignore)
        for index in range(len(self.obj.Points) - 1, -1, -1):
            if index in ignored:
                continue
            point = tuple(float(c) for c in self.obj.Points[index])
            if geometry.length(geometry.sub(point, position)) < 1e-9:
                return index
        return None

    def _nearest_point(
        self, position, tolerance=POINT_TOLERANCE, ignore=(), preferred=()
    ):
        """Index of the point under *position*, skipping the ones in *ignore*.

        Two points can sit in exactly the same spot - a Coincident corner is two
        points at one place - so the tie rule says: a point in *preferred* wins,
        otherwise the last one wins, as it always has.
        """
        best = None
        best_distance = tolerance
        ignore = set(ignore)
        preferred = set(preferred)
        for index, point in enumerate(self.obj.Points):
            if index in ignore:
                continue
            screen = self._to_screen(point)
            if screen is None:
                continue
            distance = math.hypot(screen[0] - position[0], screen[1] - position[1])
            if distance < best_distance or (
                distance == best_distance
                and (best not in preferred or index in preferred)
            ):
                best, best_distance = index, distance
        return best

    def _nearest_segment(self, position, tolerance=SEGMENT_TOLERANCE):
        best = None
        best_distance = tolerance
        for index, (start, end) in enumerate(core.segments(self.obj)):
            start_screen = self._to_screen(self.obj.Points[start])
            end_screen = self._to_screen(self.obj.Points[end])
            if start_screen is None or end_screen is None:
                continue
            distance = geometry.point_segment_distance_2d(position, start_screen, end_screen)
            if distance <= best_distance:
                best, best_distance = index, distance
        return best

    def _nearest_arc(self, position, tolerance=SEGMENT_TOLERANCE):
        """Index of the arc under *position*, or ``None``."""
        points = self.obj.Points
        best = None
        best_distance = tolerance
        for index, triple in enumerate(core.arcs(self.obj)):
            if not all(0 <= ref < len(points) for ref in triple):
                continue
            start, middle, end = triple
            curve = geometry.arc_polyline(
                tuple(points[start]), tuple(points[middle]), tuple(points[end])
            )
            if not curve:
                continue
            screen = [self._to_screen(point) for point in curve]
            for first, second in zip(screen, screen[1:]):
                if first is None or second is None:
                    continue
                distance = geometry.point_segment_distance_2d(position, first, second)
                if distance <= best_distance:
                    best, best_distance = index, distance
        return best

    def _nearest_bspline(self, position, tolerance=SEGMENT_TOLERANCE):
        """Index of the B-spline curve under *position*, or ``None``."""
        curves = []
        for index in range(len(core.bsplines(self.obj))):
            curve = core.bspline_curve_points(self.obj, index)
            if not curve or len(curve) < 2:
                continue
            screen = [self._to_screen(point) for point in curve]
            curves.append((index, screen))
        return geometry.nearest_polyline(position, curves, tolerance)

    def _nearest_ellipse(self, position, tolerance=SEGMENT_TOLERANCE):
        """Index of the ellipse curve under *position*, or ``None``."""
        curves = []
        for index in range(len(core.ellipses(self.obj))):
            curve = core.ellipse_curve_points(self.obj, index)
            if not curve or len(curve) < 2:
                continue
            screen = [self._to_screen(point) for point in curve]
            curves.append((index, screen))
        return geometry.nearest_polyline(position, curves, tolerance)

    def _nearest_helix(self, position, tolerance=SEGMENT_TOLERANCE):
        """Index of the helix or spiral curve under *position*, or ``None``."""
        curves = []
        for index in range(len(core.helices(self.obj))):
            curve = core.helix_curve_points(self.obj, index)
            if not curve or len(curve) < 2:
                continue
            screen = [self._to_screen(point) for point in curve]
            curves.append((index, screen))
        return geometry.nearest_polyline(position, curves, tolerance)

    def _nearest_circle(self, position, tolerance=SEGMENT_TOLERANCE):
        """Index of the circle under *position*, or ``None``.

        A circle is picked along the curve that is drawn for it, so what the
        click lands on is what the eye sees, whatever plane the circle is in.
        """
        # The points are read once for the whole pick: reading them again for
        # every circle made a pick cost grow with the sketch's size squared.
        vectors = [tuple(float(c) for c in point) for point in self.obj.Points]
        normals = core.circle_normals(self.obj)
        curves = []
        for index, (centre, rim) in enumerate(core.circles(self.obj)):
            if not (0 <= centre < len(vectors) and 0 <= rim < len(vectors)):
                continue
            normal = normals[index] if index < len(normals) else (0.0, 0.0, 1.0)
            radius = geometry.circle_radius(vectors[centre], vectors[rim], normal)
            if radius <= 1e-12:
                # Collapsed onto its centre: no curve is drawn, so its centre is
                # the only place it can still be found and removed.
                screen = self._to_screen(vectors[centre])
                if screen is not None:
                    curves.append((index, [screen, screen]))
                continue
            curve = geometry.circle_polyline(vectors[centre], normal, radius)
            if curve:
                curves.append((index, [self._to_screen(point) for point in curve]))
        return geometry.nearest_polyline(position, curves, tolerance)

    def _cursor_ray(self, position):
        """The ray under the cursor, as ``(origin, direction)``, or ``None``."""
        try:
            anchor = self.view.getPoint(int(position[0]), int(position[1]))
        except Exception as error:  # pragma: no cover - defensive
            App.Console.PrintError(
                "Sketch3D: cannot read the cursor point: {}\n".format(error)
            )
            return None

        if str(self.view.getCameraType()) == "Perspective":
            camera = self.view.getCameraNode().getField("position").getValue()
            origin = (camera[0], camera[1], camera[2])
            return origin, geometry.sub(anchor, origin)
        return (anchor[0], anchor[1], anchor[2]), tuple(self.view.getViewDirection())

    def _ray_hit(self, position, plane_origin, plane_normal):
        """Where the ray under the cursor meets a plane, or ``None``."""
        ray = self._cursor_ray(position)
        if ray is None:
            return None
        return geometry.ray_plane_intersection(
            ray[0], ray[1], plane_origin, plane_normal
        )

    def _view_snap_anchor(self):
        """The spot the Snap View plane goes through, or ``None`` for the origin.

        This is the last point the running tool picked or drew: a chain's last
        point, an arc's latest end, a circle's centre, a three-point circle's
        latest rim.  The Point tool keeps the last point it placed.  With no
        such point the sketch origin gives the depth.
        """
        points = self.obj.Points
        if self.chain_last is not None and 0 <= self.chain_last < len(points):
            return tuple(float(c) for c in points[self.chain_last])
        ends = self._live_arc_ends()
        if ends:
            return ends[-1]
        centre = self._live_circle_centre()
        if centre is not None:
            return centre[1]
        rims = self._live_circle_rims()
        if rims:
            return rims[-1][1]
        centre = self._live_circle_plane_centre()
        if centre is not None:
            rim = self._live_circle_plane_rim()
            return rim[1] if rim is not None else centre[1]
        if self.tool == "point" and self._view_last_point is not None:
            live = self._live_pair(self._view_last_point)
            if live is not None:
                return live[1]
        return None

    def _view_hit(self, position, anchor=None):
        """Where the cursor ray meets the plane that faces the view.

        The plane goes through *anchor* - the last point the running tool
        picked or drew, or the sketch origin when there is none - so the hit
        is the spot under the cursor at that depth.  Reading the camera on
        every call is what turns the plane with the view when the sketch is
        orbited in the middle of a tool.
        """
        if anchor is None:
            anchor = self._view_snap_anchor()
        if anchor is None:
            anchor = tuple(float(c) for c in self.obj.PlaneOrigin)
        return self._ray_hit(position, anchor, self._view_direction())

    def _view_plane_point(self, position, anchor=None, note=True):
        """Where the click lands on the plane that faces the camera.

        Marks the spot only when it differs from where the sketch plane would
        put it, so there is no ring to explain when the two are the same.
        """
        hit = self._view_hit(position, anchor)
        if hit is None:
            self._set_snap(None)
            if note:
                self._set_status(
                    "The plane that faces the view cannot take this click. "
                    "Rotate the view and try again."
                )
            return None
        plain = self._ray_hit(
            position, tuple(self.obj.PlaneOrigin), tuple(self.obj.PlaneNormal)
        )
        # A ring under the cursor would say nothing: mark the spot only when
        # the click would have landed somewhere else without the snap.
        marker = hit if plain is None or _moved(hit, plain) else None
        self._set_snap(marker)
        return hit

    def _plane_point(self, position, note=True):
        """Where the click lands: the active snap plane, or the sketch plane.

        A plane snap meets its own plane, so the point is exactly under the
        cursor there, even when the sketch plane is somewhere else or seen
        edge-on.  Snap View's plane faces the camera, through the last point
        picked or drawn, or through the sketch origin before there is one.
        Without a snap the sketch plane is the drawing plane.  *note* can be
        turned off by a preview, which meets the same edge-on plane while
        merely hovering: the message belongs to the click.
        """
        mode = core.snap_mode(self.obj)
        if mode == core.SNAP_VIEW:
            return self._view_plane_point(position, note=note)
        if mode in core.SNAP_PLANES:
            base = self._ray_hit(
                position, tuple(self.obj.PlaneOrigin), tuple(self.obj.PlaneNormal)
            )
            return self._snap_plane_point(position, mode, base, note)
        hit = self._ray_hit(
            position, tuple(self.obj.PlaneOrigin), tuple(self.obj.PlaneNormal)
        )
        if hit is None:
            self._set_snap(None)
            if note:
                self._set_status(
                    "The sketch plane is seen edge-on, so the click cannot be "
                    "placed. Rotate the view with the navigation cube and try "
                    "again."
                )
            return None
        return self._snapped_position(hit, position)

    def _note_plane_edge(self, position):
        """Explain a plane snap that had to land on the plane's visible edge.

        Only a plane seen edge-on needs the note; the direct hit needs none.
        The caller runs this after its edit, because an edit clears a note.
        """
        if self._held_name() is not None:
            # A held Shift+key placed the point on its own line: the snap had
            # no say, so there is no visible edge to explain.
            return
        mode = core.snap_mode(self.obj)
        if mode not in core.SNAP_PLANES:
            return
        normal = GLOBAL_AXES["XYZ"[core.SNAP_PLANES[mode]]]
        if self._ray_hit(position, (0.0, 0.0, 0.0), normal) is not None:
            return
        self._set_note(
            "Snap {}: the plane is seen edge-on here, so the point lands on "
            "its visible edge. Rotate the view to use the whole plane.".format(mode)
        )

    def _snap_plane_point(self, position, mode, base=None, note=True):
        """Where the click meets the active global *mode* plane, or ``None``.

        The ray meets the plane itself when the view can see it, so the point
        stays under the cursor and the plane keeps its own two coordinates:
        Snap XZ on an XY sketch gives the XZ plane, not the X axis.  *base* is
        the spot the click would take without the snap; a plane seen edge-on
        falls back to the visible edge there, which is all that can be seen of
        the plane.  With no *base* and no visible plane, the click is refused.
        """
        axis = core.SNAP_PLANES[mode]
        normal = GLOBAL_AXES["XYZ"[axis]]
        hit = self._ray_hit(position, (0.0, 0.0, 0.0), normal)
        if hit is None:
            if base is None:
                self._set_snap(None)
                if note:
                    self._set_status(
                        "The global {} plane is seen edge-on, so the click "
                        "cannot be placed. Rotate the view, or choose another "
                        "snap.".format(mode)
                    )
                return None
            hit = list(base)
            hit[axis] = 0.0
            hit = tuple(hit)
        # A ring under the cursor would say nothing: mark the spot only when the
        # click would have landed somewhere else without the snap.
        marker = None
        if base is None or _moved(hit, base):
            marker = hit
        self._set_snap(marker)
        return hit

    # -- constraining to a global axis -----------------------------------------

    def _track_key(self, key, down):
        """Follow the keys held down, for the Shift+X/Y/Z and Shift+P constraints.

        *key* is a Qt key code, or ``None`` when the application lost the focus
        and everything held has to be forgotten.
        """
        if self._closed:
            return
        if key is None:
            self._keys_held = set()
        elif down:
            self._keys_held.add(key)
        else:
            self._keys_held.discard(key)
        held = self._held_name()
        if held == self._hold_name:
            return
        if held is not None and not self._axis_matters():
            # Nothing for the keys to hold to yet: no note to make, and none to
            # clear either, so the status stays as it is.
            return
        action = "moving" if self._drag is not None else "drawing"
        self._announce_hold(held, action)
        # The geometry under the still cursor follows the key straight away,
        # instead of waiting for the next mouse movement.  Only taking a key up
        # is left as it is: what the keys last put down stays until the cursor
        # moves again, so a drag does not jump when the keys go first.
        if held is not None and self._drag is not None and self._drag["active"]:
            self._schedule_drag_apply()
        elif self._cursor is not None:
            self._preview_at(self._cursor)

    def _announce_hold(self, name, action="drawing"):
        """Say which direction is held, and put the old status back when it goes.

        The old text only comes back if the note is still what is showing: a
        message the drag or a solve wrote in the meantime is worth more than
        what was there before the keys went down.
        """
        if name is not None:
            if self.status.text() != self._hold_text:
                # Keep the newest thing that is not the note itself, so an edit
                # made while the keys are held is what comes back afterwards.
                self._status_before_hold = self.status.text()
            self._hold_name = name
            if name == "P":
                self._hold_text = (
                    "Shift+P: {0} at right angles to the sketch plane.".format(
                        action
                    )
                )
            else:
                self._hold_text = (
                    "Shift+{0}: {1} along the global {0} axis.".format(name, action)
                )
            self._set_status(self._hold_text)
            return
        previous, self._status_before_hold = self._status_before_hold, None
        note, self._hold_text = self._hold_text, None
        self._hold_name = None
        if previous is not None and note is not None and self.status.text() == note:
            self._set_status(previous)

    def _axis_matters(self):
        """Whether a held axis can act right now: a drag, or a chain under way."""
        if self._drag is not None:
            return True
        return self.tool in DRAW_TOOLS and self.chain_last is not None

    def _held_name(self):
        """The direction the held keys ask for: ``"P"``, ``"X"``, ``"Y"``, ``"Z"``.

        Shift+P is the sketch plane's normal, so the next point keeps to the line
        at right angles to the working plane.  A drag is moved across the view
        and keeps to the global axes only, so P is ignored while one runs.
        """
        if self._drag is None and self._normal_held():
            return "P"
        return self._axis_held()

    def _normal_held(self):
        """Whether Shift+P is held: the plane's normal is the direction."""
        if not self._shift_down():
            return False
        return QtCore.Qt.Key.Key_P in self._keys_held

    def _held_direction(self, name):
        """The unit direction *name* holds: an axis, or the sketch plane's normal."""
        if name == "P":
            normal = tuple(float(c) for c in self.obj.PlaneNormal)
            length = geometry.length(normal)
            if length < 1e-12:
                return (0.0, 0.0, 1.0)
            return tuple(c / length for c in normal)
        return GLOBAL_AXES[name]

    def _axis_held(self):
        """The global axis a held Shift+axis asks for: ``"X"``, ``"Y"``, ``"Z"``.

        Read from the keys this panel has seen, with Qt's own modifier state as
        the fallback for a Shift that went down before the panel opened.  Only
        one axis is ever meant, so X wins over Y over Z if several are held.
        """
        if not self._shift_down():
            return None
        for name in ("X", "Y", "Z"):
            if getattr(QtCore.Qt.Key, "Key_" + name) in self._keys_held:
                return name
        return None

    def _shift_down(self):
        """Whether Shift is held, by the panel's own key log or by Qt."""
        if QtCore.Qt.Key.Key_Shift in self._keys_held:
            return True
        try:
            modifiers = QtWidgets.QApplication.keyboardModifiers()
        except Exception:  # pragma: no cover - no application to ask
            return False
        return bool(modifiers & _SHIFT_MODIFIER)

    def _direction_cannot_follow(self, direction, ray):
        """Whether *ray*, a viewing direction, looks too nearly along *direction*."""
        return (
            abs(geometry.dot(geometry.unit(ray), geometry.unit(direction)))
            > _AXIS_VIEW_LIMIT
        )

    def _axis_cannot_follow(self, axis, direction):
        """Whether *direction* (a viewing ray) is too close to *axis* to follow."""
        return self._direction_cannot_follow(GLOBAL_AXES[axis], direction)

    def _say_hold_refused(self, name):
        """Explain a held direction this view cannot show, and remember the note."""
        self._hold_name = name
        if name == "P":
            self._hold_text = (
                "Shift+P: the sketch plane's normal points at the camera, so "
                "nothing can follow it here. Rotate the view to move at right "
                "angles to the plane."
            )
        else:
            self._hold_text = (
                "Shift+{0}: the global {0} axis points at the camera, so nothing "
                "can follow it here. Rotate the view to move along it.".format(name)
            )
        self._set_status(self._hold_text)

    def _line_point(self, direction, start, position):
        """The cursor, pulled onto the line through *start* along *direction*.

        Shift+X/Y/Z and Shift+P ask the next point to lie on a line through the
        last point: the direction decides which way and the cursor decides how
        far, the way the Draft workbench does it.  The point is the closest
        approach of the cursor ray to that line, so a direction that leaves the
        sketch plane works too - an XY sketch can draw along global Z with
        Shift+Z, or straight up out of the plane with Shift+P.

        ``None`` when the direction cannot be followed from this view: one
        pointing at the camera has no direction on screen, and one nearly so
        would turn a pixel of cursor movement into a leap along it.
        """
        ray = self._cursor_ray(position)
        if ray is None:
            return None
        if self._direction_cannot_follow(direction, ray[1]):
            return None
        return geometry.ray_line_closest(ray[0], ray[1], start, direction)

    def _next_position(self, position):
        """Where the next point goes: on a held direction, the view, or a plane.

        A chained point with no plane snap is placed across the view from the
        last one, so a tilted view lets a chain leave the sketch plane.  A
        plane snap puts it on that world plane instead, at the clicked place.
        A held direction that cannot be followed refuses the click rather than
        quietly placing a point that breaks the line the keys ask for.
        """
        held = self._held_name() if self.chain_last is not None else None
        if held is None:
            if (
                self.chain_last is not None
                and core.snap_mode(self.obj) not in core.SNAP_PLANES
            ):
                return self._chain_point(position)
            return self._plane_point(position)
        # The held direction decides while it is held, so the snap and its
        # marker step aside for it.
        self._set_snap(None)
        if self.status.text() != self._hold_text:
            # A click ends with the solver's message: say which direction is in
            # force again as soon as the cursor moves, while the keys are held.
            self._announce_hold(held, "drawing")
        start = tuple(float(c) for c in self.obj.Points[self.chain_last])
        target = self._line_point(self._held_direction(held), start, position)
        if target is None:
            # Recorded as the note, so letting go of the keys clears it again.
            self._say_hold_refused(held)
        return target

    def _chain_point(self, position):
        """Where the next point of a chain goes: across the view from the last.

        A screen has no depth, so the point is placed on the plane through the
        last point that faces the camera: the cursor then gives its place
        across the screen exactly.  In a top view that plane is the sketch
        plane; in a tilted view it lets the chain leave the sketch plane and
        become a real 3D chain, which the plane snaps can then pin down.
        """
        start = tuple(float(c) for c in self.obj.Points[self.chain_last])
        hit = self._ray_hit(position, start, self._view_direction())
        if hit is None:
            # A view that cannot name a plane: the sketch plane is the fallback.
            return self._plane_point(position)
        return self._snapped_position(hit, position)

    @staticmethod
    def _axis_offset(direction, offset):
        """*offset* cut down to the global *direction*; the other axes drop.

        Every dragged point moves by the same offset, so a segment or an arc
        slides along the axis instead of being reshaped, exactly as it does
        without the key.
        """
        along = sum(offset[index] * direction[index] for index in range(3))
        return tuple(along * direction[index] for index in range(3))

    # -- snapping --------------------------------------------------------------

    def _screen_distance(self, screen, point):
        """Pixel distance from *screen* to *point*, or ``None`` off the view."""
        projected = self._to_screen(tuple(point))
        if projected is None:
            return None
        return math.hypot(projected[0] - screen[0], projected[1] - screen[1])

    def _snap_point(self, screen, ignore=()):
        """The point Snap Points lands on at *screen*, or ``None``.

        The sketch origin counts as one: it is drawn, it can be picked and a
        constraint can use it, so a snap that ignored it would be a surprise.
        The nearest candidate wins, so a point nearer than the origin is not
        beaten by it when the two are within the same few pixels.
        """
        if core.snap_mode(self.obj) != core.SNAP_POINTS:
            return None
        ignored = set(ignore)
        candidates = [tuple(self.obj.PlaneOrigin)]
        candidates.extend(
            tuple(point) for index, point in enumerate(self.obj.Points) if index not in ignored
        )
        best = None
        best_distance = POINT_TOLERANCE
        for candidate in candidates:
            distance = self._screen_distance(screen, candidate)
            if distance is not None and distance <= best_distance:
                best, best_distance = candidate, distance
        return best

    def _snapped_position(self, position, screen):
        """Where a point being placed lands, once the point snap is applied.

        A plane snap is decided before this by `_snap_plane_point`; here only
        an existing point or the origin can move the spot.  The spot is marked
        in the view at the same time, so the snap is visible before the click.
        """
        plain = tuple(float(c) for c in position)
        target = self._snap_point(screen)
        if target is not None:
            self._set_snap(target)
            return target
        self._set_snap(None)
        return plain

    def _snapped_offset(self, drag, offset):
        """*offset*, aimed so the snap puts the grabbed geometry in place.

        Returns the offset and the spot its snap marker belongs on, or ``None``
        when no snap moves the drag.  A drag is a move rather than a reshape:
        the spot under the press — a point, or the middle of a segment — lands
        where the snap says and the rest of the geometry follows it by the same
        offset, so a segment keeps its length and angle.  Only a single dragged
        point can land on another point, since a whole segment cannot be put on
        one without changing its shape.
        """
        anchor = drag["anchor"]
        axis = core.SNAP_PLANES.get(core.snap_mode(self.obj))
        if axis is not None:
            snapped = tuple(
                -anchor[coordinate] if coordinate == axis else offset[coordinate]
                for coordinate in range(3)
            )
            marker = None
            if _moved(snapped, offset):
                marker = tuple(
                    anchor[coordinate] + snapped[coordinate] for coordinate in range(3)
                )
            return snapped, marker
        if len(drag["points"]) == 1:
            target = self._snap_point(drag["position"], ignore=drag["points"])
            if target is not None:
                return (
                    tuple(
                        target[coordinate] - anchor[coordinate]
                        for coordinate in range(3)
                    ),
                    target,
                )
        return offset, None

    # -- selection -------------------------------------------------------------

    def _selected_points(self, include_riders=True):
        # (B-spline control poles are included below.)
        """Every point the selection would move, once each, in index order.

        A selected segment or arc is moved by moving its points, so their ends
        count even when the points themselves are not selected.  A circle's
        extra rim points ride along with it unless *include_riders* is false;
        the fixed check leaves them out because they do not decide where the
        circle is.
        """
        points = set(self.selected_points)
        segments = core.segments(self.obj)
        for index in self.selected_segments:
            if 0 <= index < len(segments):
                points.update(segments[index])
        arcs = core.arcs(self.obj)
        for index in self.selected_arcs:
            if 0 <= index < len(arcs):
                points.update(arcs[index])
        entries = core.circles(self.obj)
        for index in self.selected_circles:
            if 0 <= index < len(entries):
                points.update(entries[index])
                if include_riders:
                    # A three-point circle owns its extra rim points: dragging the
                    # circle carries them along, so it moves as one shape rather
                    # than leaving them behind on the old curve.
                    points.update(core.circle_points(self.obj, index))
        for index in self.selected_bsplines:
            points.update(core.bspline_poles(self.obj, index))
        for index in self.selected_ellipses:
            points.update(core.ellipse_points(self.obj, index) or ())
        for index in self.selected_helices:
            group_id = core.group_of_element(self.obj, "Helix", index)
            if group_id > 0:
                points.update(core.group_points_of(self.obj, group_id))
        return sorted(
            index for index in points if 0 <= index < len(self.obj.Points)
        )

    def _drag_control_points(self, hit, points):
        """The points whose freedom decides whether a press may start a drag.

        For a circle that is its centre and rim point: extra points held on
        its rim ride along when it moves, but one that can slide round a fixed
        rim does not make the circle itself movable.
        """
        if hit[0] == "circle":
            entries = core.circles(self.obj)
            if 0 <= hit[1] < len(entries):
                return list(entries[hit[1]])
        if hit[0] == "ellipse":
            return list(core.ellipse_points(self.obj, hit[1]) or ())
        return list(points)

    def _mobility_key(self):
        """A hashable picture of everything the fixed-point check reads."""
        return core.mobility_key(self.obj)

    def _fixed_points(self):
        """Points the constraints fix now, cached until the sketch changes.

        Building the constraint Jacobian is too much work to repeat on every
        press, so the answer is kept with a picture of the state it came from.
        """
        try:
            key = self._mobility_key()
        except Exception:  # pragma: no cover - a cache must never break a press
            return core.fixed_points(self.obj)
        if self._fixed_cache is None or self._fixed_cache[0] != key:
            self._fixed_cache = (key, core.fixed_points(self.obj))
        return self._fixed_cache[1]

    def _refuse_fixed_drag(self, points, label):
        """Refuse a drag the constraints cannot move, and say why.

        True means every point in *points* is held completely in place.  The
        press still selects the geometry; only the drag does not start, so a
        partly constrained sketch never enters the live solve loop just to
        put the geometry back on every mouse movement.
        """
        points = [
            index
            for index in dict.fromkeys(points)
            if 0 <= index < len(self.obj.Points)
        ]
        if not points:
            return False
        wanted = set(points)
        if not core.constraints_of(self.obj):
            return False
        if len(core.locked_points(self.obj) & wanted) < len(wanted):
            if len(self._fixed_points().intersection(wanted)) < len(wanted):
                return False
        subject = {
            "Move point": "This point is",
            "Move segment": "This segment is",
            "Move arc": "This arc is",
            "Move circle": "This circle is",
            "Move ellipse": "This ellipse is",
            "Move B-spline": "This B-spline is",
            "Move helix": "This helix or spiral is",
            "Move selection": "The selection is",
        }.get(label, "This geometry is")
        self._set_status(
            subject + " fixed by the constraints. Remove a constraint to move it."
        )
        return True

    def _selection_is_multiple(self):
        """Whether more than one thing is selected, so it can move as one."""
        return (
            len(self.selected_points)
            + len(self.selected_segments)
            + len(self.selected_arcs)
            + len(self.selected_circles)
            + len(self.selected_ellipses)
            + len(self.selected_helices)
            + len(self.selected_bsplines)
            + (1 if self.selected_origin else 0)
            + (1 if self.selected_axis is not None else 0)
        ) > 1

    def _hit_at(self, position, preferred=()):
        """What a press at *position* picks, in the order picking always uses.

        ``(kind, index)`` with kind ``point``, ``origin``, ``segment``, ``arc``
        or ``circle``, or ``None`` when the press is on nothing.  Every press path and
        the "is this already selected?" question go through this one order, so
        they can never disagree about what a press landed on.  *preferred* points
        win a tie, which is how a corner the selection holds keeps it.
        """
        index = self._nearest_point(position, preferred=preferred)
        if index is not None:
            # A click clearly on a line, away from its end point, selects the
            # line; a click near the end point still selects the point.  This
            # lets a short line and one of its end points be picked together.
            if index not in set(preferred):
                segment = self._nearest_segment(position)
                if segment is not None:
                    start, end = core.segments(self.obj)[segment]
                    first = self._to_screen(self.obj.Points[start])
                    second = self._to_screen(self.obj.Points[end])
                    point_screen = self._to_screen(self.obj.Points[index])
                    if (
                        first is not None
                        and second is not None
                        and point_screen is not None
                    ):
                        line_distance = geometry.point_segment_distance_2d(
                            position, first, second
                        )
                        point_distance = math.hypot(
                            point_screen[0] - position[0],
                            point_screen[1] - position[1],
                        )
                        if line_distance + POINT_TOLERANCE * 0.35 < point_distance:
                            return "segment", segment
            return "point", index
        if self._origin_at(position):
            return "origin", None
        segment = self._nearest_segment(position)
        if segment is not None:
            return "segment", segment
        arc = self._nearest_arc(position)
        if arc is not None:
            return "arc", arc
        circle = self._nearest_circle(position)
        if circle is not None:
            return "circle", circle
        ellipse_index = self._nearest_ellipse(position)
        if ellipse_index is not None:
            return "ellipse", ellipse_index
        bspline_index = self._nearest_bspline(position)
        if bspline_index is not None:
            return "bspline", bspline_index
        helix_index = self._nearest_helix(position)
        if helix_index is not None:
            return "helix", helix_index
        # The axes come last: geometry lying on one is still the geometry.
        axis = self._axis_at(position)
        if axis is not None:
            return "axis", axis
        return None

    def _external_pick_at(self, position):
        """True when FreeCAD's view hit-test finds another object under *position*.

        The sketch's own elements are found by ``_hit_at``.  A hit on another
        document object is external geometry: its click must reach FreeCAD so
        the native selection can choose the edge, face or vertex for import.
        Turning it into a box selection would swallow the pick.  A hit on this
        sketch, its carrier, or empty space is not external.
        """
        if self.view is None:
            return False
        getter = getattr(self.view, "getObjectInfo", None)
        if not callable(getter):
            return False
        try:
            found = getter((float(position[0]), float(position[1])))
        except Exception:
            return False
        if not isinstance(found, dict):
            return False
        target = found.get("ParentObject")
        if target is None:
            target = found.get("Object")
        if target is None:
            return False
        if isinstance(target, str):
            try:
                document = getattr(self.obj, "Document", None)
                resolved = (
                    document.getObject(target) if document is not None else None
                )
            except Exception:
                resolved = None
            if resolved is not None:
                target = resolved
        if _belongs_to_sketch(target, self.obj):
            return False
        name = getattr(target, "Name", None)
        if name is None and isinstance(target, str):
            name = target
        return name != getattr(self.obj, "Name", None)

    def _press_action(self, hit):
        """What a press on *hit* starts: how to select it, its points, a name.

        One row per pickable kind, so a press that is not moving a selection and
        not picking the origin selects the thing it landed on and drags the
        points that thing is made of - a segment by its two ends, an arc by the
        three points it runs through, a circle by its centre, rim and the rim
        points held on it - and a new pickable kind is one more case here rather
        than another branch in the press path.
        """
        kind, index = hit
        if kind == "segment":
            return (
                {"segments": [index]},
                core.segment_points(self.obj, index),
                "Move segment",
            )
        if kind == "arc":
            return {"arcs": [index]}, core.arcs(self.obj)[index], "Move arc"
        if kind == "circle":
            points = list(core.circles(self.obj)[index])
            for point in core.circle_points(self.obj, index):
                if point not in points:
                    points.append(point)
            points = [point for point in points if 0 <= point < len(self.obj.Points)]
            return {"circles": [index]}, points, "Move circle"
        if kind == "helix":
            group_id = core.group_of_element(self.obj, "Helix", index)
            if group_id > 0:
                return (
                    {"helices": [index]},
                    core.group_points_of(self.obj, group_id),
                    "Move helix",
                )
            return {"helices": [index]}, [], "Move helix"
        if kind == "bspline":
            return (
                {"bsplines": [index]},
                core.bspline_poles(self.obj, index),
                "Move B-spline",
            )
        if kind == "ellipse":
            ellipse_index = index
            points = (
                list(core.ellipse_points(self.obj, ellipse_index) or ())
            )
            return {"ellipses": [ellipse_index]}, points, "Move ellipse"
        return {"points": [index]}, [index], "Move point"

    def _selection_holds(self, hit, points):
        """Whether *hit* lands on something the selection already holds.

        A point counts when the selection would move it, including a point at
        the end of a selected segment or arc.  The origin never counts: it is a
        fixed reference, so pressing it selects it instead of starting a move it
        could not make.
        """
        if hit is None:
            return False
        kind, index = hit
        if kind == "point":
            return index in points
        if kind == "segment":
            return index in self.selected_segments
        if kind == "arc":
            return index in self.selected_arcs
        if kind == "circle":
            return index in self.selected_circles
        if kind == "helix":
            return index in self.selected_helices
        if kind == "bspline":
            return index in self.selected_bsplines
        if kind == "ellipse":
            return index in self.selected_ellipses
        return False

    def _selection_summary(self, include_origin=True, include_axis=True):
        """What is selected, as the words the panel shows (or an empty string)."""
        parts = []
        if self.selected_points:
            parts.append("{} point(s)".format(len(self.selected_points)))
        if self.selected_segments:
            parts.append("{} segment(s)".format(len(self.selected_segments)))
        if self.selected_arcs:
            parts.append("{} arc(s)".format(len(self.selected_arcs)))
        if self.selected_circles:
            parts.append("{} circle(s)".format(len(self.selected_circles)))
        if self.selected_ellipses:
            parts.append("{} ellipse(s)".format(len(self.selected_ellipses)))
        if self.selected_helices:
            parts.append("{} helix/spiral(s)".format(len(self.selected_helices)))
        if self.selected_bsplines:
            parts.append("{} B-spline(s)".format(len(self.selected_bsplines)))
        if include_origin and self.selected_origin:
            parts.append("origin")
        if include_axis and self.selected_axis is not None:
            parts.append("{} axis".format("XYZ"[self.selected_axis]))
        return ", ".join(parts)

    def _box_hits(self, bounds, crossing):
        """Element indices in the screen *bounds*, and touching if *crossing*.

        A point used by a segment, arc or circle belongs to that element and
        is not selected as a separate point, the same as a click on the
        element.  Only loose points are picked as points by a box.
        """
        vectors = [tuple(float(c) for c in point) for point in self.obj.Points]
        screens = [self._to_screen(point) for point in vectors]
        segments = core.segments(self.obj)
        arcs = core.arcs(self.obj)
        circles = core.circles(self.obj)
        segments_hit = []
        for index, (start, end) in enumerate(segments):
            if not (0 <= start < len(screens) and 0 <= end < len(screens)):
                continue
            first, second = screens[start], screens[end]
            if first is None or second is None:
                continue
            contained = geometry.polyline_contained_in_rect((first, second), bounds)
            if contained or (
                crossing and geometry.segment_touches_rect(first, second, bounds)
            ):
                segments_hit.append(index)

        arcs_hit = []
        for index, triple in enumerate(arcs):
            if not all(0 <= ref < len(vectors) for ref in triple):
                continue
            start, middle, end = triple
            curve = geometry.arc_polyline(
                vectors[start], vectors[middle], vectors[end]
            )
            if not curve:
                continue
            screen_curve = [self._to_screen(point) for point in curve]
            contained = geometry.polyline_contained_in_rect(screen_curve, bounds)
            if contained or (
                crossing and geometry.polyline_touches_rect(screen_curve, bounds)
            ):
                arcs_hit.append(index)

        circles_hit = []
        normals = core.circle_normals(self.obj)
        for index, (centre, rim) in enumerate(circles):
            if not (0 <= centre < len(vectors) and 0 <= rim < len(vectors)):
                continue
            normal = normals[index] if index < len(normals) else (0.0, 0.0, 1.0)
            radius = geometry.circle_radius(vectors[centre], vectors[rim], normal)
            if radius <= 1e-12:
                screen_curve = [screens[centre], screens[centre]]
            else:
                curve = geometry.circle_polyline(vectors[centre], normal, radius)
                if not curve:
                    continue
                screen_curve = [self._to_screen(point) for point in curve]
            contained = geometry.polyline_contained_in_rect(screen_curve, bounds)
            if contained or (
                crossing and geometry.polyline_touches_rect(screen_curve, bounds)
            ):
                circles_hit.append(index)

        bsplines = core.bsplines(self.obj)
        bsplines_hit = []
        for index in range(len(bsplines)):
            curve = core.bspline_curve_points(self.obj, index)
            if not curve or len(curve) < 2:
                continue
            screen_curve = [self._to_screen(point) for point in curve]
            contained = geometry.polyline_contained_in_rect(screen_curve, bounds)
            if contained or (
                crossing and geometry.polyline_touches_rect(screen_curve, bounds)
            ):
                bsplines_hit.append(index)

        ellipses = core.ellipses(self.obj)
        ellipses_hit = []
        for index in range(len(ellipses)):
            curve = core.ellipse_curve_points(self.obj, index)
            if not curve or len(curve) < 2:
                continue
            screen_curve = [self._to_screen(point) for point in curve]
            contained = geometry.polyline_contained_in_rect(screen_curve, bounds)
            if contained or (
                crossing and geometry.polyline_touches_rect(screen_curve, bounds)
            ):
                ellipses_hit.append(index)

        helices = core.helices(self.obj)
        helices_hit = []
        for index in range(len(helices)):
            curve = core.helix_curve_points(self.obj, index)
            if not curve or len(curve) < 2:
                continue
            screen_curve = [self._to_screen(point) for point in curve]
            contained = geometry.polyline_contained_in_rect(screen_curve, bounds)
            if contained or (
                crossing and geometry.polyline_touches_rect(screen_curve, bounds)
            ):
                helices_hit.append(index)

        # Every control point of a curve stays with its curve, even when the
        # curve itself is not in the box: an endpoint inside a window box does
        # not turn into a point selection on its own.
        used = set(
            core.control_points(
                self.obj,
                segment_indices=range(len(segments)),
                arc_indices=range(len(arcs)),
                circle_indices=range(len(circles)),
                bspline_indices=range(len(bsplines)),
                ellipse_indices=range(len(ellipses)),
            )
        )
        points_hit = [
            index
            for index, screen in enumerate(screens)
            if screen is not None
            and index not in used
            and geometry.point_in_rect(screen, bounds)
        ]
        return (
            points_hit,
            segments_hit,
            arcs_hit,
            circles_hit,
            ellipses_hit,
            helices_hit,
            bsplines_hit,
        )

    def _select_box(self, bounds, crossing, additive=False):
        """Select what the screen box contains, or touches for crossing."""
        (
            points,
            segments,
            arcs,
            circles,
            ellipses,
            helices,
            bsplines,
        ) = self._box_hits(bounds, crossing)
        if additive:
            merged_points = sorted(set(self.selected_points) | set(points))
            merged_segments = sorted(set(self.selected_segments) | set(segments))
            merged_arcs = sorted(set(self.selected_arcs) | set(arcs))
            merged_circles = sorted(set(self.selected_circles) | set(circles))
            merged_ellipses = sorted(set(self.selected_ellipses) | set(ellipses))
            merged_helices = sorted(set(self.selected_helices) | set(helices))
            merged_bsplines = sorted(set(self.selected_bsplines) | set(bsplines))
            order = list(self.selection_order)
            for key, indices in (("Arc", merged_arcs), ("Circle", merged_circles)):
                for index in indices:
                    entry = (key, index)
                    if entry not in order:
                        order.append(entry)
            self._select(
                points=merged_points,
                segments=merged_segments,
                arcs=merged_arcs,
                circles=merged_circles,
                ellipses=merged_ellipses,
                helices=merged_helices,
                bsplines=merged_bsplines,
                origin=self.selected_origin,
                axis=self.selected_axis,
                order=order,
            )
            return
        self._select(
            points=points,
            segments=segments,
            arcs=arcs,
            circles=circles,
            ellipses=ellipses,
            helices=helices,
            bsplines=bsplines,
        )

    def _select(
        self,
        points=(),
        segments=(),
        arcs=(),
        origin=False,
        circles=(),
        axis=None,
        order=None,
        helices=(),
        bsplines=(),
        ellipses=(),
    ):
        if self._scale_group_id is not None:
            # A new selection means the open Scale dialog no longer matches it.
            self._clear_scale()
        if self._trimex_info is not None:
            # A new selection means the open Trimex dialog no longer matches it.
            self._clear_trimex()
        if self._knot_open:
            # A new selection closes the floating knot dialog as well.
            self._clear_knot()
        self.selected_points = list(points)
        self.selected_segments = list(segments)
        self.selected_arcs = list(arcs)
        self.selected_circles = list(circles)
        self.selected_ellipses = list(ellipses)
        self.selected_helices = list(helices)
        self.selected_bsplines = list(bsplines)
        if order is None:
            order = [("Arc", index) for index in self.selected_arcs]
            order.extend(("Circle", index) for index in self.selected_circles)
        self.selection_order = list(order)
        self.selected_origin = bool(origin)
        self.selected_axis = axis if axis in (0, 1, 2) else None
        self._update_ui()

    def _update_ui(self):
        # An undo or a delete can take away what was selected, and everything
        # below reads the geometry by index: drop what is no longer there.
        if self.selected_axis not in (0, 1, 2):
            self.selected_axis = None
        # Build the element rows once here: their counts prune the selection,
        # and the same rows fill the element list further down.  Reading every
        # geometry list again for the counts made each selection cost grow
        # with the square of the sketch size.
        rows = self._element_rows()
        counts = {}
        for kind, index, _label in rows:
            if index + 1 > counts.get(kind, 0):
                counts[kind] = index + 1
        self.selected_points = [
            index
            for index in self.selected_points
            if 0 <= index < counts.get("Point", 0)
        ]
        self.selected_segments = [
            index
            for index in self.selected_segments
            if 0 <= index < counts.get("Segment", 0)
        ]
        self.selected_arcs = [
            index
            for index in self.selected_arcs
            if 0 <= index < counts.get("Arc", 0)
        ]
        self.selected_circles = [
            index
            for index in self.selected_circles
            if 0 <= index < counts.get("Circle", 0)
        ]
        self.selected_ellipses = [
            index
            for index in self.selected_ellipses
            if 0 <= index < counts.get("Ellipse", 0)
        ]
        self.selected_helices = [
            index
            for index in self.selected_helices
            if 0 <= index < counts.get("Helix", 0)
        ]
        self.selected_bsplines = [
            index
            for index in self.selected_bsplines
            if 0 <= index < counts.get("BSpline", 0)
        ]
        chosen_normals = {
            ("Arc", index) for index in self.selected_arcs
        } | {("Circle", index) for index in self.selected_circles}
        order = []
        for entry in self.selection_order:
            try:
                key = (str(entry[0]), int(entry[1]))
            except (IndexError, TypeError, ValueError):
                continue
            if key in chosen_normals and key not in order:
                order.append(key)
        for key in ("Arc", "Circle"):
            for index in (
                self.selected_arcs if key == "Arc" else self.selected_circles
            ):
                if (key, index) not in order:
                    order.append((key, index))
        self.selection_order = order
        self._updating = True
        try:
            proxy = self._view_proxy()
            if proxy is not None and hasattr(proxy, "set_selection"):
                selection_kwargs = {
                    "axis": self.selected_axis,
                    "helices": self.selected_helices,
                    "bsplines": self.selected_bsplines,
                }
                if self.selected_ellipses:
                    selection_kwargs["ellipses"] = self.selected_ellipses
                proxy.set_selection(
                    self.selected_points,
                    self.selected_segments,
                    self.selected_arcs,
                    self.selected_origin,
                    self.selected_circles,
                    **selection_kwargs,
                )

            chosen = (
                [("Point", index) for index in self.selected_points]
                + [("Segment", index) for index in self.selected_segments]
                + [("Arc", index) for index in self.selected_arcs]
                + [("Circle", index) for index in self.selected_circles]
                + [("Ellipse", index) for index in self.selected_ellipses]
                + [("Helix", index) for index in self.selected_helices]
                + [("BSpline", index) for index in self.selected_bsplines]
            )
            summary = self._selection_summary()
            if chosen and all(
                core.is_construction(self.obj, kind, index) for kind, index in chosen
            ):
                summary = summary + ", construction" if summary else "construction"
            group_ids = {
                core.group_of_element(self.obj, kind, index)
                for kind, index in chosen
            }
            group_ids.discard(0)
            if chosen and len(group_ids) == 1:
                summary = (
                    summary + ", Group {}".format(next(iter(group_ids)))
                    if summary
                    else "Group {}".format(next(iter(group_ids)))
                )
            self.selection_label.setText("Selected: " + (summary or "nothing"))

            selected = set()
            for kind, indices in (
                ("Point", self.selected_points),
                ("Segment", self.selected_segments),
                ("Arc", self.selected_arcs),
                ("Circle", self.selected_circles),
                ("Ellipse", self.selected_ellipses),
                ("Helix", self.selected_helices),
                ("BSpline", self.selected_bsplines),
            ):
                selected.update((kind, index) for index in indices)
            signature = tuple(rows)
            blocked = self.element_list.blockSignals(True)
            try:
                before_selected = {
                    row
                    for row in range(self.element_list.count())
                    if self.element_list.item(row).isSelected()
                }
                if signature != self._element_signature:
                    self._element_signature = signature
                    self.element_list.clear()
                    for kind, index, label in rows:
                        item = QtWidgets.QListWidgetItem(label)
                        item.setData(_ELEMENT_ROLE, (kind, index))
                        self.element_list.addItem(item)
                    before_selected = set()
                selected_rows = [
                    row
                    for row, (kind, index, _label) in enumerate(rows)
                    if (kind, index) in selected
                ]
                current = self.element_list.currentRow()
                added = [row for row in selected_rows if row not in before_selected]
                target = None
                if added:
                    target = added[0]
                elif selected_rows and current not in selected_rows:
                    target = selected_rows[0]
                if target is not None:
                    self.element_list.setCurrentRow(target)
                for row, (kind, index, _label) in enumerate(rows):
                    item = self.element_list.item(row)
                    if item is not None:
                        item.setSelected((kind, index) in selected)
                if target is not None:
                    self.element_list.scrollToItem(
                        self.element_list.item(target)
                    )
                elif not selected_rows and current >= 0 and before_selected:
                    self.element_list.setCurrentRow(-1)
            finally:
                self.element_list.blockSignals(blocked)

            single = (
                len(self.selected_points) == 1
                and not self.selected_segments
                and not self.selected_arcs
                and not self.selected_circles
                and not self.selected_ellipses
                and not self.selected_helices
                and not self.selected_bsplines
                and not self.selected_origin
                and self.selected_axis is None
            )
            locked_single = False
            if single:
                point_index = self.selected_points[0]
                locked = core.locked_points(self.obj)
                if point_index in locked:
                    locked_single = True
                else:
                    group_id = core.point_group(self.obj, point_index)
                    if group_id and any(
                        member in locked
                        for member in core.group_points_of(self.obj, group_id)
                    ):
                        locked_single = True
            self.coordinate_group.setEnabled(single and not locked_single)
            if single:
                coordinates = tuple(self.obj.Points[self.selected_points[0]])
                for field, value in zip(self.coordinate_fields, coordinates):
                    field.setValue(float(value))

            selected_constraints = sorted(
                row
                for row in (
                    self.constraint_list.row(item)
                    for item in self.constraint_list.selectedItems()
                )
                if row >= 0
            )
            current_constraint = self.constraint_list.currentRow()
            blocked = self.constraint_list.blockSignals(True)
            try:
                self.constraint_list.clear()
                for constraint in core.constraints_of(self.obj):
                    self.constraint_list.addItem(
                        core.constraint_text(constraint, self.obj)
                    )
                # Keep a Ctrl/Shift selection across Solve and ordinary
                # refreshes, the way the element list keeps its rows.
                count = self.constraint_list.count()
                for row in selected_constraints:
                    if 0 <= row < count:
                        self.constraint_list.item(row).setSelected(True)
                if 0 <= current_constraint < count:
                    self.constraint_list.selectionModel().setCurrentIndex(
                        self.constraint_list.model().index(current_constraint, 0),
                        QtCore.QItemSelectionModel.SelectionFlag.NoUpdate,
                    )
            finally:
                self.constraint_list.blockSignals(blocked)

            self.instructions.setText(_INSTRUCTIONS[self.tool])
            self.redundant_button.setChecked(
                core.auto_remove_redundants(self.obj)
            )
            # A tool's step hint outranks the solver message: it says what the
            # click just asked for, and the refresh is what would hide it.
            if self._note is not None:
                self.status.setText(self._note)
            else:
                self.status.setText(self.obj.SolverMessage or "No constraints yet.")
        finally:
            self._updating = False

    # -- edits -----------------------------------------------------------------

    def _edit(self, name, function, solve=True):
        """Run *function* inside one transaction and return its result.

        The solve belongs to the edit: undo has to take the moved points back
        along with the change that moved them, and a solve after the commit
        would leave the geometry behind.  ``solve=False`` is for an edit that
        must not solve at all, such as typing exact coordinates, or one that
        solves itself and says what it did, such as a fillet on a fully
        constrained sketch.
        """
        # The note belongs to the state before this edit; what it says next is
        # the edited sketch's own business.
        self._note = None
        document = self.obj.Document
        document.openTransaction(name)
        try:
            result = function()
            if solve:
                core.solve(self.obj, recompute=False)
        except Exception:
            try:
                document.abortTransaction()
            except Exception:  # pragma: no cover - an old document object
                pass
            raise
        else:
            document.commitTransaction()
        return result

    def _finish_edit(self):
        """Recompute and refresh the panel after an edit that has solved."""
        self.obj.recompute()
        self._update_ui()
        self._redraw()

    def _reset_drawing_after_reindex(self):
        """Forget a drawing tool's numbered points after geometry changes indices."""
        if self.tool is None:
            return
        self.chain_last = None
        self.arc_ends = []
        self.circle_centre = None
        self.circle_rims = []
        self.circle_plane_centre = None
        self.circle_plane_rim = None
        self._view_last_point = None
        self._end_overlays()
        self._discard_draft_points()

    def _discard_draft_points(self):
        """Delete the points a tool placed for an element it never finished.

        A point the tool reused is not a draft, and a point that geometry or a
        constraint now uses - a polyline's end point or a locked point, for one
        - stays.  The highest index is removed first, so each removal leaves
        the indices below it alone.
        """
        draft = self._draft_points
        self._draft_points = []
        if not draft:
            return False
        used = set()
        for pair in core.segments(self.obj):
            used.update(pair)
        for triple in core.arcs(self.obj):
            used.update(triple)
        for pair in core.circles(self.obj):
            used.update(pair)
        # A constraint the user put on the point holds it too: cancelling the
        # element must not take the constraint away with it.
        constrained = set()
        for constraint in core.constraints_of(self.obj):
            if constraint.get("type") in core.POINT_REF_KINDS:
                constrained.update(constraint.get("refs") or [])
        doomed = []
        for pair in draft:
            index = self._live_draft(pair)
            if index is None:
                continue
            if index in used or index in constrained or index in doomed:
                continue
            doomed.append(index)
        if not doomed:
            return False
        self._edit(
            "Cancel drawing",
            lambda: [
                core.delete_point(self.obj, index)
                for index in sorted(doomed, reverse=True)
            ],
        )
        self.obj.recompute()
        return True

    @property
    def circle_fix_plane(self):
        """Whether the Circle tool's Fix plane box is ticked."""
        return self.fix_plane_button.isChecked()

    def _clear_circle_draft(self):
        """Forget a half-drawn Circle in either of its two modes."""
        self.circle_centre = None
        self.circle_plane_centre = None
        self.circle_plane_rim = None
        self._end_overlays()

    def _view_proxy(self):
        """The sketch's view provider proxy, when the GUI has one."""
        return getattr(getattr(self.obj, "ViewObject", None), "Proxy", None)

    @property
    def working_plane(self):
        """Whether the working plane is drawn, as the Show plane button sees it.

        The plane is editing furniture, so its switch is a view setting of the
        session: the sketch's own ``ShowPlane`` and world-plane switches are
        left as they are, and no undo step is made.  A plane that the older
        ``ShowPlane`` property holds off is not drawn, so the button reads off
        too instead of staying ticked over an empty view.
        """
        return bool(getattr(self._view_proxy(), "working_plane", True)) and bool(
            getattr(self.obj, "ShowPlane", True)
        )

    def set_working_plane(self, shown):
        """Show or hide the working plane, as the Show plane button asks.

        Pressing Show plane when the old ``ShowPlane`` property holds the plane
        off turns that property back on, so the button can always show what it
        says it shows.  Without a view - the console build - there is no plane
        to hide either, so there is nothing to do.
        """
        if shown and not bool(getattr(self.obj, "ShowPlane", True)):
            try:
                self.obj.ShowPlane = True
            except Exception:  # pragma: no cover - a read-only copy of the sketch
                pass
        setter = getattr(self._view_proxy(), "set_working_plane", None)
        if not callable(setter):
            return
        try:
            setter(bool(shown))
        except Exception:  # pragma: no cover - a view going away
            return
        self._redraw()

    def _instructions_toggled(self, checked):
        """Fold the tool instructions away, or open them, and remember it."""
        expanded = bool(checked)
        self.instructions.setVisible(expanded)
        self.instructions_toggle.setArrowType(
            _ARROW_DOWN if expanded else _ARROW_RIGHT
        )
        core.set_instructions_open(expanded)

    def _element_rows(self):
        """Every sketch element as ``(kind, index, label)``, in panel order."""
        rows = []
        kinds = (
            "Point",
            "Segment",
            "Arc",
            "Circle",
            "Ellipse",
            "Helix",
            "BSpline",
        )
        # Read each flag list once per kind, not once per row: reading it per
        # row rebuilt every geometry list for every element (O(n^2)).
        construction_flags = {
            kind: core.construction(self.obj, kind) for kind in kinds
        }
        group_ids = {
            kind: core.group_membership(self.obj, kind) for kind in kinds
        }

        def add(kind, index, label):
            flags = construction_flags[kind]
            if 0 <= index < len(flags) and flags[index]:
                label += " (construction)"
            groups = group_ids[kind]
            group_id = groups[index] if 0 <= index < len(groups) else 0
            if group_id:
                label += " (Group {})".format(group_id)
            rows.append((kind, index, label))

        segments = core.segments(self.obj)
        arcs = core.arcs(self.obj)
        circles = core.circles(self.obj)
        ellipses = core.ellipses(self.obj)
        helices = core.helices(self.obj)
        bsplines = core.bsplines(self.obj)
        for index in range(len(self.obj.Points)):
            add("Point", index, "Point P{}".format(index + 1))
        for index, (start, end) in enumerate(segments):
            add(
                "Segment",
                index,
                "Line S{} (P{}, P{})".format(index + 1, start + 1, end + 1),
            )
        for index, (start, middle, end) in enumerate(arcs):
            add(
                "Arc",
                index,
                "Arc A{} (P{}, P{}, P{})".format(
                    index + 1, start + 1, middle + 1, end + 1
                ),
            )
        for index, (centre, rim) in enumerate(circles):
            add(
                "Circle",
                index,
                "Circle C{} (P{}, P{})".format(index + 1, centre + 1, rim + 1),
            )
        for index in range(len(ellipses)):
            points = core.ellipse_points(self.obj, index)
            if points is None:
                add("Ellipse", index, "Ellipse E{}".format(index + 1))
            else:
                centre, major, minor = points
                add(
                    "Ellipse",
                    index,
                    "Ellipse E{} (P{}, P{}, P{})".format(
                        index + 1, centre + 1, major + 1, minor + 1
                    ),
                )
        for index, entry in enumerate(helices):
            kind = entry.get("kind") if isinstance(entry, dict) else "path"
            name = "Spiral" if str(kind) == "spiral" else "Helix"
            add("Helix", index, "{} H{}".format(name, index + 1))
        for index in range(len(bsplines)):
            add("BSpline", index, "B-spline B{}".format(index + 1))
        return rows

    def _group_double_click(self, hit, position):
        """The group id when *hit* is the second click on one group member.

        The first click is left alone: a short, steady press on a grouped
        element does not select more than that element.  The next press on the
        same element, within the double-click time, asks for the whole group.
        """
        if hit is None or hit[0] not in _GROUP_HIT_KINDS:
            self._last_group_click = None
            return None
        kind, index = hit
        group_id = core.group_of_element(self.obj, _GROUP_HIT_KINDS[kind], index)
        if group_id <= 0:
            self._last_group_click = None
            return None
        now = time.monotonic()
        position = (float(position[0]), float(position[1]))
        last = self._last_group_click
        self._last_group_click = (now, position, group_id, hit)
        if (
            _is_double_click(last, now, position)
            and last[2] == group_id
            and last[3] == hit
        ):
            self._last_group_click = None
            return group_id
        return None

    def _chain_double_click_select(self, hit, position):
        """Select the contiguous chain on the second click on an element.

        Returns True when the press was the second click on a segment or arc.
        It selects the clicked element's chain, stopping at a fork.  Either
        way the second press does not start a drag.
        """
        if hit is None or hit[0] not in _CHAIN_HIT_KINDS:
            self._last_chain_click = None
            return False
        now = time.monotonic()
        position = (float(position[0]), float(position[1]))
        last = self._last_chain_click
        self._last_chain_click = (now, position, hit)
        if not _is_double_click(last, now, position, hit, 2):
            return False
        self._last_chain_click = None
        self._last_group_click = None
        self._last_helix_click = None
        self._select_element_chain(_CHAIN_HIT_KINDS[hit[0]], hit[1])
        return True


    def _knot_index_at_hit(self, hit):
        """The knot B-spline index behind a hit on the curve or a control point."""
        if hit is None:
            return None
        kind, value = hit
        if kind == "bspline":
            try:
                index = int(value)
            except (TypeError, ValueError):
                return None
            if core.knot_info(self.obj, index) is None:
                return None
            return index
        if kind != "point":
            return None
        try:
            point = int(value)
        except (TypeError, ValueError):
            return None
        for index in range(len(core.bsplines(self.obj))):
            if core.knot_info(self.obj, index) is None:
                continue
            if point in core.bspline_poles(self.obj, index):
                return index
        return None

    def _knot_double_click(self, hit, position, additive=False):
        """Open the 3D Knot edit dialog on a double click on a knot."""
        index = None if additive else self._knot_index_at_hit(hit)
        if index is None:
            self._last_knot_click = None
            return False
        now = time.monotonic()
        position = (float(position[0]), float(position[1]))
        last = self._last_knot_click
        self._last_knot_click = (now, position, index)
        if not _is_double_click(last, now, position, index, 2):
            return False
        self._last_knot_click = None
        self._last_group_click = None
        self._last_chain_click = None
        self._select(bsplines=[index])
        _defer(lambda index=index: self._edit_knot(index))
        return True


    def _select_element_chain(self, kind, index):
        """Select the segment or arc chain through the clicked element."""
        chain, reason = core.element_chain(self.obj, kind, index)
        if chain is None:
            if kind == "Segment":
                self._select(segments=[index])
            else:
                self._select(arcs=[index])
            self._set_status("Chain selection refused: {}.".format(reason))
            return
        self._select(segments=chain["segments"], arcs=chain["arcs"])
        count = len(chain["segments"]) + len(chain["arcs"])
        self._set_status("Selected the chain of {} element(s).".format(count))

    def _select_whole_group(self, group_id):
        """Select every point and element that belongs to group *group_id*."""
        members = core.group_members(self.obj, group_id)
        if members is None:
            return
        self._last_group_click = None
        self._last_helix_click = None
        self._last_chain_click = None
        self._last_knot_click = None
        order = [("Arc", index) for index in members["arcs"]]
        order.extend(("Circle", index) for index in members["circles"])
        self._select(
            points=members["points"],
            segments=members["segments"],
            arcs=members["arcs"],
            circles=members["circles"],
            helices=members["helices"],
            bsplines=members["bsplines"],
            ellipses=members["ellipses"],
            origin=False,
            axis=None,
            order=order,
        )
        self._set_status("Selected all of Group {}.".format(group_id))

    def _element_double_clicked(self, item=None):
        """Select the whole group, edit a knot, or select the chain on a row."""
        if self._closed or item is None:
            return
        data = item.data(_ELEMENT_ROLE)
        if not data:
            return
        try:
            kind, index = data
            index = int(index)
            group_id = core.group_of_element(self.obj, kind, index)
        except (TypeError, ValueError):
            return
        if group_id > 0:
            self._select_whole_group(group_id)
        elif kind == "BSpline" and core.knot_info(self.obj, index) is not None:
            self._last_group_click = None
            self._last_helix_click = None
            self._last_chain_click = None
            self._last_knot_click = None
            self._select(bsplines=[index])
            _defer(lambda index=index: self._edit_knot(index))
        elif kind in ("Segment", "Arc"):
            self._last_group_click = None
            self._last_helix_click = None
            self._last_chain_click = None
            self._last_knot_click = None
            self._select_element_chain(kind, index)

    def _element_list_selection_changed(self):
        """Select in the sketch what is selected in the element list."""
        if self._updating:
            return
        points = []
        segments = []
        arcs = []
        circles = []
        ellipses = []
        helices = []
        bsplines = []
        chosen_normals = set()
        for item in self.element_list.selectedItems():
            data = item.data(_ELEMENT_ROLE)
            if not data:
                continue
            kind, index = data
            if kind == "Point":
                points.append(index)
            elif kind == "Segment":
                segments.append(index)
            elif kind == "Arc":
                arcs.append(index)
                chosen_normals.add(("Arc", index))
            elif kind == "Circle":
                circles.append(index)
                chosen_normals.add(("Circle", index))
            elif kind == "Ellipse":
                ellipses.append(index)
            elif kind == "Helix":
                helices.append(index)
            elif kind == "BSpline":
                bsplines.append(index)
        # Keep the earlier pick order for the normal-angle tools when rows
        # stay selected, then add newly picked arcs and circles.
        order = [
            entry for entry in self.selection_order if entry in chosen_normals
        ]
        for kind, indices in (("Arc", arcs), ("Circle", circles)):
            for index in indices:
                entry = (kind, index)
                if entry not in order:
                    order.append(entry)
        self._select(
            points=sorted(points),
            segments=sorted(segments),
            arcs=sorted(arcs),
            circles=sorted(circles),
            ellipses=sorted(ellipses),
            helices=sorted(helices),
            bsplines=sorted(bsplines),
            order=order,
        )
        self._follow_corner_tool_selection()
        self._redraw()

    def _fix_plane_toggled(self, checked):
        """Switch the Circle tool between two clicks and a fixed plane.

        Turning the box while a circle is half drawn starts that circle again:
        one mode holds a centre, the other a centre and a rim, and the other
        mode cannot use them.  Points the tool placed are dropped with it.
        """
        if self.tool != "circle":
            return
        self._clear_circle_draft()
        self._discard_draft_points()
        self._update_ui()
        self._redraw()
        self._set_note(
            "Circle: click the centre point. Circle: Fix plane is on, so a third "
            "click will fix the circle's plane."
            if self.circle_fix_plane
            else "Circle: click the centre point, then a point that gives the "
            "radius."
        )

    def _corner_prompt(self):
        """What the active Fillet or Chamfer tool asks for next."""
        label = CORNER_LABELS[self.tool]
        count = len(self.selected_segments)
        if count == 1:
            return (
                "{}: click the second connected segment. Escape or a right "
                "click cancels.".format(label)
            )
        if count > 1:
            return (
                "{}: select two or more connected segments, or a chain. Escape "
                "or a right click cancels.".format(label)
            )
        return (
            "{}: click the first segment, then the second connected segment. "
            "Escape or a right click cancels.".format(label)
        )

    def _schedule_corner_apply(self):
        """Run the active corner tool from the event loop after the second pick.

        The dialog is not opened inside Coin's mouse event: it waits for the
        event to finish, like the helix edit dialog does.
        """
        tool = self.tool
        if tool not in CORNER_TOOLS:
            return
        self._corner_pending_tool = tool
        self._corner_pending_segments = tuple(self.selected_segments)
        _defer(self._finish_pending_corner_tool)

    def _finish_pending_corner_tool(self):
        """Apply the active corner tool once the second segment is picked."""
        tool = self._corner_pending_tool
        picked = self._corner_pending_segments
        self._corner_pending_tool = None
        self._corner_pending_segments = None
        if self._closed or tool is None or self.tool != tool:
            return
        if len(self.selected_segments) < 2 or tuple(self.selected_segments) != picked:
            self._set_note(self._corner_prompt())
            return
        # The tool acts once, as the 2D sketcher's does: leave it before the
        # dialog runs, so the button clears and the result's message stands.
        self._set_tool(None)
        if tool == "fillet":
            self._apply_fillet()
        elif tool == "chamfer":
            self._apply_chamfer()

    def _set_tool(self, tool):
        self._corner_pending_tool = None
        self._corner_pending_segments = None
        if self._box_select is not None:
            self._cancel_box_select()
        if tool is not None and self._scale_group_id is not None:
            self._clear_scale(redraw=False)
        if tool is not None and self._trimex_info is not None:
            self._clear_trimex(redraw=False)
        if tool is not None and self._knot_open:
            self._clear_knot(redraw=False)
        if tool is not None and self._helix_repick is not None:
            self._helix_repick = None
        previous = self.tool
        self.tool = tool if tool != self.tool else None
        if previous == "silhouette" and self.tool != "silhouette":
            self._clear_silhouette()
        discarded = False
        if previous is not None and previous != self.tool:
            # Line and Polyline hand the same chain on to each other: the
            # point the user placed is the start the new tool carries on from.
            handoff = (
                self.tool in ("line", "polyline")
                and previous in ("line", "polyline")
                and self.chain_last is not None
            )
            if not handoff:
                # Any other tool starts a new element.  The old one was never
                # finished, so its points go with it; a reused point stays.
                self.chain_last = None
                self.arc_ends = []
                self.arc_centre = None
                self.arc_centre_rim = None
                self.circle_centre = None
                self.circle_rims = []
                self.circle_plane_centre = None
                self.circle_plane_rim = None
                self._view_last_point = None
                discarded = self._discard_draft_points()
        if self.tool not in DRAW_TOOLS:
            self.chain_last = None
        if self.tool != "arc":
            self.arc_ends = []
        if self.tool != "arc_centre":
            self.arc_centre = None
            self.arc_centre_rim = None
        if self.tool != "circle":
            self._clear_circle_draft()
        if self.tool != "circle3":
            self.circle_rims = []
        self._end_overlays()
        self._note = None
        note = None
        if self.tool == "arc":
            # Two selected points are the ends the button was pressed for, so
            # only the click that aims the third point is left.
            note = self._arc_ends_from_selection()
        elif self.tool in CORNER_TOOLS:
            note = self._corner_prompt()
        self._update_ui()
        if discarded:
            # The points are gone, so the view has to show the sketch without
            # them as soon as the tool is out of the way.
            self._redraw()
        if note:
            # After the refresh, which writes the solver message.
            self._set_note(note)
        # The geometry toolbar shows which tool is running, whichever way the
        # tool changed: its button, Escape or a right click.
        try:
            from . import commands

            commands._sync_tool_buttons()
        except Exception:  # pragma: no cover - no toolbar to tick
            pass

    def _set_status(self, message):
        """Show *message* in the status line, replacing the tool's note.

        A plain message is about what just happened, so a note (see `_set_note`)
        no longer applies: `_update_ui` is the one place that puts a note back,
        and only while it is the latest thing said.
        """
        self._note = None
        self.status.setText(message)

    def _set_note(self, message):
        """Show the tool's own guidance, which a refresh keeps on screen.

        A click that changes the sketch makes the document observer refresh the
        panel, and that refresh writes the solver message: a step hint like
        "click the other end point" would be gone before it could be read.  The
        note is what the refresh shows instead, until the next edit clears it or
        a new note replaces it.
        """
        self._note = message
        if message is not None:
            self.status.setText(message)

    def _on_coordinates_edited(self, _value=None):
        if self._updating or self.selected_origin or len(self.selected_points) != 1:
            return
        index = self.selected_points[0]
        locked = core.locked_points(self.obj)
        group_id = core.point_group(self.obj, index)
        group_locked = bool(group_id) and any(
            member in locked for member in core.group_points_of(self.obj, group_id)
        )
        if index in locked or group_locked:
            position = tuple(self.obj.Points[index])
            for field, value in zip(self.coordinate_fields, position):
                field.setValue(float(value))
            self._set_status(
                "This point is locked. Press Lock or remove its Lock constraint "
                "to edit it. Ctrl+C and Ctrl+V paste an unconstrained copy."
            )
            return
        position = tuple(field.value() for field in self.coordinate_fields)
        self._edit(
            "Move point", lambda: core.set_point(self.obj, index, position), solve=False
        )
        self._finish_edit()

    def _solve_now(self):
        core.solve(self.obj, recompute=True)
        self._update_ui()

    # -- external geometry -----------------------------------------------------

    def _external_shapes_from_selection(self):
        """Part shapes chosen in FreeCAD outside this sketch, plus self count."""
        shapes = []
        skipped = 0
        try:
            items = list(FreeCADGui.Selection.getSelectionEx() or [])
        except Exception:
            items = []
        for item in items:
            obj = getattr(item, "Object", None)
            if obj is None:
                continue
            if _belongs_to_sketch(obj, self.obj):
                skipped += 1
                continue
            names = [
                name
                for name in (getattr(item, "SubElementNames", None) or [])
                if name
            ]
            sub_objects = list(getattr(item, "SubObjects", None) or [])
            if names:
                if len(sub_objects) >= len(names):
                    shapes.extend(
                        shape
                        for shape in sub_objects[: len(names)]
                        if shape is not None
                    )
                else:
                    shape = getattr(obj, "Shape", None)
                    if shape is not None:
                        for name in names:
                            try:
                                found = shape.getElement(name)
                            except Exception:
                                found = None
                            if found is not None:
                                shapes.append(found)
            else:
                shape = getattr(obj, "Shape", None)
                if shape is not None:
                    shapes.append(shape)
        return shapes, skipped

    def _clear_external_selection(self):
        try:
            FreeCADGui.Selection.clearSelection()
        except Exception:
            pass

    def _import_external_shapes(self, shapes, skipped=0):
        """Import *shapes* into the sketch in one undoable edit."""
        try:
            summary = self._edit(
                "Import external geometry",
                lambda: core.import_external_geometry(
                    self.obj, shapes, construction=self.construction_mode
                ),
            )
        except ValueError as error:
            self._set_status(str(error))
            return False
        self._finish_edit()
        total = int(summary.get("total", 0))
        subject = "it" if total == 1 else "them"
        message = "Imported {} external geometry element{}".format(
            total, "" if total == 1 else "s"
        )
        if self.construction_mode:
            message += " as construction geometry"
        message += ". Select {} and press Construction to toggle.".format(subject)
        message += (
            " {} locked with Lock constraints; press Lock to unlock, or use "
            "Ctrl+C and Ctrl+V for an unconstrained copy.".format(
                "It is" if total == 1 else "They are"
            )
        )
        if skipped:
            message += " The sketch itself was skipped."
        self._set_status(message)
        return True

    def start_external_geometry(self):
        """Import selected external geometry, or start the pick-in-view tool."""
        if self._closed:
            return
        if self.tool == "external":
            self._set_tool(None)
            self._set_status("Import external geometry cancelled.")
            return
        shapes, skipped = self._external_shapes_from_selection()
        if shapes:
            if self._import_external_shapes(shapes, skipped):
                self._clear_external_selection()
            return
        if skipped:
            self._set_status(
                "Select an edge, a face or a vertex of another object, not the "
                "sketch itself."
            )
            return
        self._set_tool("external")
        self._set_note(_INSTRUCTIONS["external"])

    # -- silhouette ------------------------------------------------------------

    def _silhouette_shapes_from_selection(self):
        """Selected external solids, shells or faces, plus skip counts."""
        shapes, skipped = self._external_shapes_from_selection()
        valid = []
        invalid = 0
        for shape in shapes:
            try:
                shape_type = str(shape.ShapeType)
                faces = list(shape.Faces)
            except Exception:
                invalid += 1
                continue
            if shape_type in (
                "Solid",
                "Face",
                "Shell",
                "CompSolid",
                "Compound",
            ) and faces:
                valid.append(shape)
            else:
                invalid += 1
        return valid, skipped, invalid

    def _show_silhouette(self, data):
        """Show *data* as the current silhouette preview with all loops kept."""
        self._silhouette_data = data
        self._silhouette_accepted = [True] * len(data.get("loops") or ())
        self._refresh_silhouette_ui()
        self._update_silhouette_preview()
        self._set_note(
            "Silhouette preview: tick or untick each silhouette or hole in the "
            "floating dialog, or click a loop in the 3D view, then press "
            "Finalize silhouette."
        )

    def start_silhouette(self):
        """Project the selected solids/faces, or wait for picks in the view."""
        if self._closed:
            return
        if self._scale_group_id is not None:
            self._clear_scale(redraw=False)
        if self._trimex_info is not None:
            self._clear_trimex(redraw=False)
        if self._knot_open:
            self._clear_knot(redraw=False)
        if self.tool == "silhouette":
            self._cancel_silhouette()
            return
        shapes, skipped, invalid = self._silhouette_shapes_from_selection()
        if not shapes:
            if skipped:
                self._set_status(
                    "Select a solid or face of another object, not the sketch itself."
                )
                return
            if invalid:
                self._set_status("Select a solid or face, not an edge or vertex.")
                return
            self._set_tool("silhouette")
            self._silhouette_data = None
            self._silhouette_accepted = []
            self._refresh_silhouette_ui()
            self._set_note(
                "Select one solid, several solids or faces. The silhouette "
                "preview and its floating dialog appear then."
            )
            return
        try:
            data = core.compute_silhouette(shapes, self._view_direction())
        except ValueError as error:
            self._set_status(str(error))
            return
        self._set_tool("silhouette")
        self._show_silhouette(data)

    def _silhouette_selection_changed(self):
        """Refresh the waiting silhouette preview after FreeCAD selection changes."""
        if self._closed or self.tool != "silhouette":
            return
        shapes, skipped, invalid = self._silhouette_shapes_from_selection()
        if not shapes:
            if self._silhouette_data is not None:
                return
            if skipped:
                self._set_note(
                    "Select a solid or face of another object, not the sketch itself."
                )
            elif invalid:
                self._set_note("Select a solid or face, not an edge or vertex.")
            return
        try:
            data = core.compute_silhouette(shapes, self._view_direction())
        except ValueError as error:
            if self._silhouette_data is not None:
                self._clear_silhouette()
            self._set_note(str(error))
            return
        self._show_silhouette(data)

    def _show_silhouette_dialog(self):
        """Show the floating review dialog, and lift it when it was hidden."""
        dialog = self.silhouette_dialog
        was_hidden = dialog.isHidden() or not dialog.isVisible()
        dialog.show()
        if was_hidden:
            dialog.raise_()
            dialog.activateWindow()

    def _refresh_silhouette_ui(self):
        """Rebuild the line and hole checkbox rows for the current preview."""
        if not hasattr(self, "silhouette_dialog"):
            return
        dialog = self.silhouette_dialog
        loop_list = dialog.loop_list
        loops = list((self._silhouette_data or {}).get("loops") or ())
        self._silhouette_updating = True
        try:
            loop_list.clear()
            for index, loop in enumerate(loops):
                kind = loop.get("kind") or "outer"
                label = loop.get("label") or (
                    "Hole {}".format(index + 1)
                    if kind == "hole"
                    else "Outline {}".format(index + 1)
                )
                edges = int(loop.get("edges") or 0)
                item = QtWidgets.QListWidgetItem(
                    "{} ({} edge{})".format(
                        label, edges, "" if edges == 1 else "s"
                    )
                )
                try:
                    item.setFlags(item.flags() | _USER_CHECKABLE)
                except Exception:
                    pass
                item.setData(_ELEMENT_ROLE, index)
                accepted = (
                    bool(self._silhouette_accepted[index])
                    if index < len(self._silhouette_accepted)
                    else True
                )
                item.setCheckState(
                    _CHECKED_STATE if accepted else _UNCHECKED_STATE
                )
                loop_list.addItem(item)
            dialog.finalize_button.setEnabled(
                bool(loops) and any(self._silhouette_accepted[: len(loops)])
            )
            if loops:
                self._show_silhouette_dialog()
            else:
                dialog.hide()
        finally:
            self._silhouette_updating = False

    def _update_silhouette_preview(self):
        """Show accepted loops bright and rejected loops dimmed dashed."""
        entries = []
        loops = list((self._silhouette_data or {}).get("loops") or ())
        for index, loop in enumerate(loops):
            accepted = (
                bool(self._silhouette_accepted[index])
                if index < len(self._silhouette_accepted)
                else True
            )
            points = loop.get("polyline") or ()
            if len(points) >= 2:
                entries.append(
                    (
                        points,
                        accepted,
                        str(loop.get("kind") or "outer"),
                    )
                )
        proxy = None
        try:
            proxy = self._view_proxy()
        except Exception:
            proxy = None
        setter = getattr(proxy, "set_preview_silhouette", None)
        if callable(setter):
            try:
                setter(entries or None)
            except Exception:
                pass
        try:
            self._redraw()
        except Exception:
            pass

    def _clear_silhouette(self, redraw=True):
        """Drop the silhouette preview, review rows and pending loops."""
        self._silhouette_data = None
        self._silhouette_accepted = []
        self._silhouette_click_swallow = False
        if hasattr(self, "silhouette_dialog"):
            dialog = self.silhouette_dialog
            self._silhouette_updating = True
            try:
                dialog.loop_list.clear()
                dialog.finalize_button.setEnabled(False)
                dialog.hide()
            finally:
                self._silhouette_updating = False
        proxy = None
        try:
            proxy = self._view_proxy()
        except Exception:
            proxy = None
        setter = getattr(proxy, "set_preview_silhouette", None)
        if callable(setter):
            try:
                setter(None)
            except Exception:
                pass
        if redraw:
            try:
                self._redraw()
            except Exception:
                pass

    def _silhouette_item_changed(self, item=None):
        if self._silhouette_updating or item is None:
            return
        index = item.data(_ELEMENT_ROLE)
        try:
            index = int(index)
        except (TypeError, ValueError):
            return
        self._set_silhouette_accepted(
            index, item.checkState() == _CHECKED_STATE, refresh=False
        )

    def _sync_silhouette_checks(self):
        """Show the accepted state on every silhouette and hole row."""
        if not hasattr(self, "silhouette_dialog"):
            return
        loop_list = self.silhouette_dialog.loop_list
        self._silhouette_updating = True
        try:
            for row in range(loop_list.count()):
                item = loop_list.item(row)
                try:
                    index = int(item.data(_ELEMENT_ROLE))
                except (TypeError, ValueError):
                    continue
                accepted = (
                    bool(self._silhouette_accepted[index])
                    if index < len(self._silhouette_accepted)
                    else True
                )
                state = _CHECKED_STATE if accepted else _UNCHECKED_STATE
                if item.checkState() != state:
                    item.setCheckState(state)
        finally:
            self._silhouette_updating = False

    def _set_silhouette_accepted(self, index, accepted, refresh=True):
        """Keep or remove one silhouette or hole and update the preview."""
        loops = list((self._silhouette_data or {}).get("loops") or ())
        if not 0 <= index < len(loops):
            return False
        while len(self._silhouette_accepted) < len(loops):
            self._silhouette_accepted.append(True)
        value = bool(accepted)
        self._silhouette_accepted[index] = value
        loop = loops[index]
        if loop.get("kind") == "outer":
            outline = loop.get("silhouette")
            if outline is not None:
                for other, candidate in enumerate(loops):
                    if other == index:
                        continue
                    if (
                        candidate.get("kind") == "hole"
                        and candidate.get("silhouette") == outline
                    ):
                        self._silhouette_accepted[other] = value
        if refresh:
            self._refresh_silhouette_ui()
        else:
            self._sync_silhouette_checks()
            if hasattr(self, "silhouette_dialog"):
                self.silhouette_dialog.finalize_button.setEnabled(
                    any(self._silhouette_accepted[: len(loops)])
                )
        self._update_silhouette_preview()
        self._set_note(
            "Silhouette preview: {} of {} silhouettes and holes kept. Toggle a "
            "row in the floating dialog or click a loop, then press Finalize "
            "silhouette.".format(
                sum(1 for value in self._silhouette_accepted[: len(loops)] if value),
                len(loops),
            )
        )
        return True

    def _toggle_silhouette_loop(self, index):
        """Toggle whether one silhouette or hole is accepted."""
        loops = list((self._silhouette_data or {}).get("loops") or ())
        if not 0 <= index < len(loops):
            return False
        current = (
            bool(self._silhouette_accepted[index])
            if index < len(self._silhouette_accepted)
            else True
        )
        return self._set_silhouette_accepted(index, not current)

    def _silhouette_loop_at(self, position, tolerance=10.0):
        """Index of the silhouette preview loop under screen *position*."""
        if self._silhouette_data is None:
            return None
        loops = self._silhouette_data.get("loops") or ()
        best = None
        best_distance = float(tolerance)
        for index, loop in enumerate(loops):
            points = loop.get("polyline") or ()
            if len(points) < 2:
                continue
            projected = []
            for point in points:
                screen = self._to_screen(point)
                if screen is None:
                    projected = []
                    break
                projected.append(screen)
            if len(projected) < 2:
                continue
            for start, end in zip(projected, projected[1:]):
                distance = geometry.point_segment_distance_2d(
                    position, start, end
                )
                if distance < best_distance:
                    best_distance = distance
                    best = index
        return best

    def _finalize_silhouette(self, *_args):
        """Add the accepted silhouette lines and holes to the sketch."""
        data = self._silhouette_data
        if data is None:
            return
        loops = list(data.get("loops") or ())
        accepted = [
            loop
            for index, loop in enumerate(loops)
            if index < len(self._silhouette_accepted)
            and self._silhouette_accepted[index]
        ]
        if not accepted:
            self._set_status(
                "Select at least one silhouette or hole before finalizing the silhouette."
            )
            return
        try:
            summary = self._edit(
                "Create silhouette",
                lambda: core.add_silhouette_loops(self.obj, accepted),
            )
        except ValueError as error:
            self._set_status(str(error))
            return
        accepted_count = len(accepted)
        rejected_count = len(loops) - accepted_count
        self._clear_silhouette(redraw=False)
        self._set_tool(None)
        self._clear_external_selection()
        self._finish_edit()
        total = int(summary.get("total", 0))
        group_id = summary.get("group")
        message = "Silhouette finalized: added {} sketch element{} in {} loop{} as Group {}.".format(
            total,
            "" if total == 1 else "s",
            accepted_count,
            "" if accepted_count == 1 else "s",
            group_id,
        )
        if rejected_count:
            message += " Rejected {} unchecked loop{}.".format(
                rejected_count, "" if rejected_count == 1 else "s"
            )
        self._set_status(message)

    def _cancel_silhouette(self, *_args):
        """Cancel the silhouette wait or review without adding geometry."""
        if self.tool != "silhouette" and self._silhouette_data is None:
            return
        self._clear_silhouette()
        if self.tool == "silhouette":
            self._set_tool(None)
        self._set_status("Create silhouette cancelled.")

    # -- scale selection -------------------------------------------------------

    def _clear_scale(self, redraw=True):
        """Drop the scale preview and hide the floating Scale dialog."""
        had_preview = self._scale_preview is not None
        active = self._scale_group_id is not None
        self._scale_group_id = None
        self._scale_info = None
        self._scale_preview = None
        if hasattr(self, "scale_dialog"):
            self._scale_updating = True
            try:
                self.scale_dialog.hide()
            finally:
                self._scale_updating = False
        if (had_preview or active) and self._silhouette_data is None:
            proxy = None
            try:
                proxy = self._view_proxy()
            except Exception:
                proxy = None
            setter = getattr(proxy, "set_preview_silhouette", None)
            if callable(setter):
                try:
                    setter(None)
                except Exception:
                    pass
            if redraw:
                try:
                    self._redraw()
                except Exception:
                    pass

    def _cancel_scale(self, *_args):
        """Cancel the scale dialog without changing the sketch."""
        if self._scale_group_id is None:
            return
        self._clear_scale()
        self._set_status("Scale cancelled.")

    def _reset_scale_anchor(self, *_args):
        """Put the anchor back at the default centre of the selection."""
        if self._scale_info is None or not hasattr(self, "scale_dialog"):
            return
        dialog = self.scale_dialog
        self._scale_updating = True
        try:
            for spin, value in zip(
                (dialog.anchor_x, dialog.anchor_y, dialog.anchor_z),
                self._scale_info.get("anchor") or (0.0, 0.0, 0.0),
            ):
                spin.setValue(float(value))
        finally:
            self._scale_updating = False
        self._refresh_scale_preview()

    def _update_scale_mode_controls(self):
        """Show the factor boxes that belong to the chosen scale type."""
        if not hasattr(self, "scale_dialog"):
            return
        dialog = self.scale_dialog
        uniform = dialog.uniform_button.isChecked()
        dialog.factor_label.setVisible(uniform)
        dialog.factor_spin.setVisible(uniform)
        for label, spin in (
            (dialog.x_label, dialog.x_spin),
            (dialog.y_label, dialog.y_spin),
            (dialog.z_label, dialog.z_spin),
        ):
            label.setVisible(not uniform)
            spin.setVisible(not uniform)
        dialog.axes_combo.setEnabled(not uniform)

    def _scale_parameters(self):
        """Read the dialog into ``(anchor, factors, axes)``."""
        dialog = self.scale_dialog
        anchor = (
            float(dialog.anchor_x.value()),
            float(dialog.anchor_y.value()),
            float(dialog.anchor_z.value()),
        )
        if dialog.uniform_button.isChecked():
            factor = float(dialog.factor_spin.value())
            factors = (factor, factor, factor)
        else:
            factors = (
                float(dialog.x_spin.value()),
                float(dialog.y_spin.value()),
                float(dialog.z_spin.value()),
            )
        axes = "group" if dialog.axes_combo.currentIndex() == 0 else "world"
        return anchor, factors, axes

    def _scale_controls_changed(self, *_args):
        if self._scale_updating or self._scale_group_id is None:
            return
        self._refresh_scale_preview()

    def _refresh_scale_preview(self):
        """Compute and show a live scale preview without changing the sketch."""
        if self._scale_group_id is None or not hasattr(self, "scale_dialog"):
            return
        dialog = self.scale_dialog
        self._update_scale_mode_controls()
        anchor, factors, axes = self._scale_parameters()
        members = (self._scale_info or {}).get("members") or {}
        try:
            preview = core.selection_scale_preview(
                self.obj,
                points=members.get("points") or (),
                segments=members.get("segments") or (),
                arcs=members.get("arcs") or (),
                circles=members.get("circles") or (),
                helices=members.get("helices") or (),
                bsplines=members.get("bsplines") or (),
                ellipses=members.get("ellipses") or (),
                anchor=anchor,
                factors=factors,
                axes=axes,
            )
        except ValueError as error:
            self._scale_preview = None
            dialog.apply_button.setEnabled(False)
            dialog.message_label.setText(str(error))
            proxy = None
            try:
                proxy = self._view_proxy()
            except Exception:
                proxy = None
            setter = getattr(proxy, "set_preview_silhouette", None)
            if callable(setter):
                try:
                    setter(None)
                except Exception:
                    pass
            try:
                self._redraw()
            except Exception:
                pass
            return
        self._scale_preview = preview
        entries = [
            (points, True, "scale")
            for points in preview
            if len(points) >= 1
        ]
        proxy = None
        try:
            proxy = self._view_proxy()
        except Exception:
            proxy = None
        setter = getattr(proxy, "set_preview_silhouette", None)
        if callable(setter):
            try:
                setter(entries or None)
            except Exception:
                pass
        dialog.apply_button.setEnabled(True)
        if dialog.uniform_button.isChecked():
            description = "uniform factor {:.6g}".format(factors[0])
        else:
            description = "factors {} along {} axes".format(
                ", ".join("{:.6g}".format(value) for value in factors),
                "selection" if axes == "group" else "world",
            )
        subject = (
            "Group {}".format(self._scale_group_id)
            if self._scale_group_id
            else "the selection"
        )
        dialog.message_label.setText(
            "Preview: {} with {}. Apply commits it as one undo step.".format(
                subject, description
            )
        )
        try:
            self._redraw()
        except Exception:
            pass

    def scale_selection(self):
        """Open the floating Scale dialog for the selected geometry."""
        if self._closed:
            return False
        if self.tool is not None or self._silhouette_data is not None:
            self._set_status("End the running tool first, then scale geometry.")
            return False
        info = core.selection_scale_info(
            self.obj,
            points=self.selected_points,
            segments=self.selected_segments,
            arcs=self.selected_arcs,
            circles=self.selected_circles,
            helices=self.selected_helices,
            bsplines=self.selected_bsplines,
            ellipses=self.selected_ellipses,
        )
        if not info.get("ok"):
            self._set_status(info.get("reason") or "Select geometry to scale.")
            return False
        self._clear_scale(redraw=False)
        self._clear_trimex(redraw=False)
        self._clear_knot(redraw=False)
        self._scale_group_id = int(info.get("group") or 0)
        self._scale_info = info
        dialog = self.scale_dialog
        self._scale_updating = True
        try:
            for spin, value in zip(
                (dialog.anchor_x, dialog.anchor_y, dialog.anchor_z),
                info.get("anchor") or (0.0, 0.0, 0.0),
            ):
                spin.setValue(float(value))
            dialog.uniform_button.setChecked(True)
            dialog.factor_spin.setValue(1.0)
            dialog.x_spin.setValue(1.0)
            dialog.y_spin.setValue(1.0)
            dialog.z_spin.setValue(1.0)
            dialog.axes_combo.setCurrentIndex(0)
            dialog.message_label.setText("")
        finally:
            self._scale_updating = False
        self._update_scale_mode_controls()
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()
        self._refresh_scale_preview()
        return True

    def _apply_scale(self, *_args):
        """Apply the dialog's scale as one undo step."""
        if self._scale_group_id is None:
            return
        members = (self._scale_info or {}).get("members") or {}
        anchor, factors, axes = self._scale_parameters()
        try:
            summary = self._edit(
                "Scale selection",
                lambda: core.scale_selection(
                    self.obj,
                    points=members.get("points") or (),
                    segments=members.get("segments") or (),
                    arcs=members.get("arcs") or (),
                    circles=members.get("circles") or (),
                    helices=members.get("helices") or (),
                    bsplines=members.get("bsplines") or (),
                    ellipses=members.get("ellipses") or (),
                    anchor=anchor,
                    factors=factors,
                    axes=axes,
                ),
                solve=False,
            )
        except ValueError as error:
            self._set_status(str(error))
            self.scale_dialog.message_label.setText(str(error))
            return
        self._clear_scale(redraw=False)
        self._finish_edit()
        saved_factors = ", ".join(
            "{:.6g}".format(value)
            for value in summary.get("factors", factors)
        )
        if int(summary.get("group") or 0):
            self._set_status(
                "Scaled Group {}: factors {}.".format(
                    summary["group"], saved_factors
                )
            )
        else:
            self._set_status("Scaled selection: factors {}.".format(saved_factors))

    # -- 3D Trimex -------------------------------------------------------------

    def _trimex_selection(self, info):
        """Selection keyword arguments named by a Trimex info row."""
        kind = info.get("kind")
        index = info.get("index")
        return {
            "points": [info.get("point")],
            "segments": [index] if kind == "Segment" else [],
            "arcs": [index] if kind == "Arc" else [],
            "bsplines": [index] if kind == "BSpline" else [],
        }

    def _clear_trimex(self, redraw=True):
        """Drop the Trimex preview and hide the floating 3D Trimex dialog."""
        had_preview = self._trimex_preview is not None
        active = self._trimex_info is not None
        self._trimex_info = None
        self._trimex_preview = None
        if hasattr(self, "trimex_dialog"):
            self._trimex_updating = True
            try:
                self.trimex_dialog.hide()
            finally:
                self._trimex_updating = False
        if (had_preview or active) and self._silhouette_data is None:
            proxy = None
            try:
                proxy = self._view_proxy()
            except Exception:
                proxy = None
            setter = getattr(proxy, "set_preview_silhouette", None)
            if callable(setter):
                try:
                    setter(None)
                except Exception:
                    pass
            if redraw:
                try:
                    self._redraw()
                except Exception:
                    pass

    def _cancel_trimex(self, *_args):
        """Cancel the 3D Trimex dialog without changing the sketch."""
        if self._trimex_info is None:
            return
        self._clear_trimex()
        self._set_status("3D Trimex cancelled.")

    def _trimex_controls_changed(self, *_args):
        if self._trimex_updating or self._trimex_info is None:
            return
        self._refresh_trimex_preview()

    def _refresh_trimex_preview(self):
        """Compute and show a live 3D Trimex preview without changing the sketch."""
        if self._trimex_info is None or not hasattr(self, "trimex_dialog"):
            return
        dialog = self.trimex_dialog
        info = self._trimex_info
        selection = self._trimex_selection(info)
        amount = float(dialog.amount_spin.value())
        try:
            preview = core.trimex_preview(
                self.obj,
                points=selection["points"],
                segments=selection["segments"],
                arcs=selection["arcs"],
                bsplines=selection["bsplines"],
                amount=amount,
            )
        except ValueError as error:
            self._trimex_preview = None
            dialog.apply_button.setEnabled(False)
            dialog.message_label.setText(str(error))
            proxy = None
            try:
                proxy = self._view_proxy()
            except Exception:
                proxy = None
            setter = getattr(proxy, "set_preview_silhouette", None)
            if callable(setter):
                try:
                    setter(None)
                except Exception:
                    pass
            try:
                self._redraw()
            except Exception:
                pass
            return
        self._trimex_preview = preview
        entries = [
            (points, True, "trimex")
            for points in preview
            if len(points) >= 2
        ]
        proxy = None
        try:
            proxy = self._view_proxy()
        except Exception:
            proxy = None
        setter = getattr(proxy, "set_preview_silhouette", None)
        if callable(setter):
            try:
                setter(entries or None)
            except Exception:
                pass
        dialog.apply_button.setEnabled(True)
        if amount > 0.0:
            description = "extend the selected {} by {:.6g}".format(
                info.get("label") or "geometry", abs(amount)
            )
        else:
            description = "trim the selected {} by {:.6g}".format(
                info.get("label") or "geometry", abs(amount)
            )
        dialog.message_label.setText(
            "Preview: {}. Apply commits it as one undo step.".format(description)
        )
        try:
            self._redraw()
        except Exception:
            pass

    def trimex_selection(self):
        """Open the floating 3D Trimex dialog for the selected geometry."""
        if self._closed:
            return False
        if self.tool is not None or self._silhouette_data is not None:
            # Pressing 3D Trimex while a drawing tool is still running ends
            # that tool, so a just-drawn line can be trimmed at once.
            self._end_tool()
        info = core.trimex_info(
            self.obj,
            points=self.selected_points,
            segments=self.selected_segments,
            arcs=self.selected_arcs,
            bsplines=self.selected_bsplines,
            circles=self.selected_circles,
            helices=self.selected_helices,
            ellipses=self.selected_ellipses,
        )
        if not info.get("ok"):
            self._set_status(
                info.get("reason")
                or "Select one line, arc or B-spline and one of its end points."
            )
            return False
        self._clear_scale(redraw=False)
        self._clear_trimex(redraw=False)
        self._clear_knot(redraw=False)
        self._trimex_info = info
        dialog = self.trimex_dialog
        self._trimex_updating = True
        try:
            dialog.amount_spin.setValue(1.0)
            dialog.message_label.setText("")
        finally:
            self._trimex_updating = False
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()
        self._refresh_trimex_preview()
        self._set_status(
            "3D Trimex: enter a positive amount to extend or a negative amount "
            "to trim."
        )
        return True

    def _apply_trimex(self, *_args):
        """Apply the dialog's 3D Trimex as one undo step."""
        if self._trimex_info is None:
            return
        info = self._trimex_info
        selection = self._trimex_selection(info)
        amount = float(self.trimex_dialog.amount_spin.value())
        try:
            summary = self._edit(
                "3D Trimex",
                lambda: core.trimex_apply(
                    self.obj,
                    points=selection["points"],
                    segments=selection["segments"],
                    arcs=selection["arcs"],
                    bsplines=selection["bsplines"],
                    amount=amount,
                ),
                solve=False,
            )
        except ValueError as error:
            self._set_status(str(error))
            self.trimex_dialog.message_label.setText(str(error))
            return
        self._clear_trimex(redraw=False)
        self._finish_edit()
        result_selection = self._trimex_selection(summary)
        result_point = summary.get("point")
        result_point = int(result_point) if result_point is not None else -1
        if 0 <= result_point < len(self.obj.Points):
            self._select(
                points=result_selection["points"],
                segments=result_selection["segments"],
                arcs=result_selection["arcs"],
                bsplines=result_selection["bsplines"],
            )
            self._redraw()
        self._set_status(
            "{} the selected {} by {:.6g}.".format(
                summary.get("action") or "Changed",
                summary.get("label") or "geometry",
                float(summary.get("amount") or 0.0),
            )
        )

    # -- 3D Knot ---------------------------------------------------------------

    def _clear_knot(self, redraw=False):
        """Hide the floating 3D Knot dialog and clear its open state."""
        was_open = self._knot_open or (
            hasattr(self, "knot_dialog") and not self.knot_dialog.isHidden()
        )
        self._knot_open = False
        self._knot_edit_index = None
        if hasattr(self, "knot_dialog"):
            self.knot_dialog.hide()
        if was_open and redraw:
            try:
                self._redraw()
            except Exception:
                pass

    def _cancel_knot(self, *_args):
        """Cancel the 3D Knot dialog without changing the sketch."""
        if not self._knot_open and (
            not hasattr(self, "knot_dialog") or self.knot_dialog.isHidden()
        ):
            return
        editing = self._knot_edit_index is not None
        self._clear_knot()
        self._set_status(
            "3D Knot edit cancelled." if editing else "3D Knot cancelled."
        )

    def _selected_knot_index(self):
        """The single selected knot B-spline index, or ``None``.

        A knot is selected by its B-spline, by any of its own control points,
        or by both together, as a paste selects them.  A selection that also
        holds another element kind is not a single knot selection.
        """
        if (
            self.selected_origin
            or self.selected_axis is not None
            or self.selected_segments
            or self.selected_arcs
            or self.selected_circles
            or self.selected_helices
            or self.selected_ellipses
        ):
            return None
        if len(self.selected_bsplines) > 1:
            return None
        candidate = None
        if self.selected_bsplines:
            try:
                candidate = int(self.selected_bsplines[0])
            except (TypeError, ValueError):
                return None
            if core.knot_info(self.obj, candidate) is None:
                return None
        if self.selected_points:
            selected = set()
            for raw in self.selected_points:
                try:
                    selected.add(int(raw))
                except (TypeError, ValueError):
                    return None
            owners = []
            for index in range(len(core.bsplines(self.obj))):
                if core.knot_info(self.obj, index) is None:
                    continue
                if selected.issubset(set(core.bspline_poles(self.obj, index))):
                    owners.append(index)
            if len(owners) != 1:
                return None
            if candidate is not None and candidate != owners[0]:
                return None
            candidate = owners[0]
        return candidate

    def _knot_selection_is_empty(self):
        return not (
            self.selected_points
            or self.selected_segments
            or self.selected_arcs
            or self.selected_circles
            or self.selected_helices
            or self.selected_bsplines
            or self.selected_ellipses
            or self.selected_origin
            or self.selected_axis is not None
        )

    def _show_knot_dialog(self):
        dialog = self.knot_dialog
        dialog.message_label.setText("")
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def start_knot_tool(self):
        """Create a knot, or edit the selected knot, with the 3D Knot dialog."""
        if self._closed:
            return False
        if self.tool is not None or self._silhouette_data is not None:
            self._set_status("End the running tool first, then create a knot.")
            return False
        if self._knot_open:
            self._show_knot_dialog()
            return True
        edit_index = self._selected_knot_index()
        if edit_index is not None:
            return self._edit_knot(edit_index)
        if not self._knot_selection_is_empty():
            self._set_status(
                "Select one knot to edit, or clear the selection to create a "
                "new knot."
            )
            return False
        self._clear_scale(redraw=False)
        self._clear_trimex(redraw=False)
        self._clear_knot(redraw=False)
        self._knot_open = True
        self._knot_edit_index = None
        dialog = self.knot_dialog
        dialog.set_edit_mode(False)
        dialog.set_values(
            kind=core.KNOT_DEFAULT_TYPE,
            tightness=core.KNOT_DEFAULT_TIGHTNESS,
            size=core.KNOT_DEFAULT_SIZE,
            open_ends=False,
        )
        self._show_knot_dialog()
        self._set_status(
            "3D Knot: choose a knot type, tightness factor and size, then press OK."
        )
        return True

    def _edit_knot(self, index):
        """Open the floating 3D Knot dialog to edit knot B-spline *index*."""
        if self._closed:
            return False
        try:
            index = int(index)
        except (TypeError, ValueError):
            self._set_status("The knot no longer exists.")
            return False
        if not 0 <= index < len(core.bsplines(self.obj)):
            self._set_status("The knot no longer exists.")
            return False
        info = core.knot_info(self.obj, index)
        if info is None:
            self._set_status("The selected B-spline is not a 3D knot.")
            return False
        if self.tool is not None:
            self._end_tool()
        self._clear_scale(redraw=False)
        self._clear_trimex(redraw=False)
        self._clear_knot(redraw=False)
        self._select(bsplines=[index])
        self._knot_open = True
        self._knot_edit_index = index
        dialog = self.knot_dialog
        dialog.set_edit_mode(True)
        dialog.set_values(info)
        self._show_knot_dialog()
        self._set_status(
            "3D Knot: change the knot values, then press OK to update it."
        )
        return True

    def _apply_knot(self, *_args):
        """Create or update the chosen knot B-spline as one undo step."""
        if not self._knot_open:
            return
        dialog = self.knot_dialog
        values = dialog.values()
        editing_index = self._knot_edit_index
        try:
            if editing_index is not None:
                summary = self._edit(
                    "Update 3D knot",
                    lambda: core.update_knot(
                        self.obj,
                        editing_index,
                        kind=values["kind"],
                        tightness=values["tightness"],
                        size=values["size"],
                        open_ends=values["open_ends"],
                    ),
                )
            else:
                summary = self._edit(
                    "Create 3D knot",
                    lambda: core.add_knot(
                        self.obj,
                        kind=values["kind"],
                        tightness=values["tightness"],
                        size=values["size"],
                        open_ends=values["open_ends"],
                    ),
                )
        except ValueError as error:
            dialog.message_label.setText(str(error))
            self._set_status(str(error))
            return
        dialog.accept()
        self._clear_knot()
        self._finish_edit()
        index = summary.get("index")
        if index is None and editing_index is not None:
            index = editing_index
        index = int(index) if index is not None else -1
        if 0 <= index < len(core.bsplines(self.obj)):
            self._select(bsplines=[index])
            self._redraw()
        ends = "open ends" if summary.get("open_ends") else "closed ends"
        verb = "Updated" if editing_index is not None else "Created"
        self._set_status(
            "{} a {} B-spline (size {:.6g}, tightness factor {:.6g}, {}).".format(
                verb,
                str(summary.get("label") or "knot").lower(),
                float(summary.get("size") or 0.0),
                float(summary.get("tightness") or 0.0),
                ends,
            )
        )

    # -- helix and spiral ------------------------------------------------------

    def _helix_source_from_selection(self, expected_kind=None):
        """Read the selection as a helix path or a flat spiral centre.

        Returns ``(base, defaults, source_text)``.  Raises
        :class:`helix.HelixError` with a message for the user when the
        selection cannot make a helix or spiral.
        """
        if self.selected_helices:
            raise helix.HelixError(
                "Clear the helix selection to choose a new path or centre."
            )
        if self.selected_axis is not None:
            raise helix.HelixError(
                "Clear the axis selection: a helix uses a path, or a flat "
                "spiral uses one point or the origin."
            )
        points = [tuple(float(c) for c in point) for point in self.obj.Points]
        segments_now = core.segments(self.obj)
        arcs_now = core.arcs(self.obj)
        circles_now = core.circles(self.obj)
        circle_normals_now = core.circle_normals(self.obj)
        if self.selected_segments or self.selected_arcs or self.selected_circles:
            if expected_kind == "spiral":
                raise helix.HelixError(
                    "A flat spiral is centred on one point or the origin; clear "
                    "the path selection."
                )
            if self.selected_origin:
                raise helix.HelixError(
                    "Clear the origin from the selection: a path helix uses a "
                    "contiguous chain of segments and arcs, or one circle."
                )
            endpoints = set()
            for index in self.selected_segments:
                if 0 <= index < len(segments_now):
                    endpoints.update(segments_now[index])
            for index in self.selected_arcs:
                if 0 <= index < len(arcs_now):
                    triple = arcs_now[index]
                    endpoints.add(triple[0])
                    endpoints.add(triple[2])
            for index in self.selected_circles:
                if 0 <= index < len(circles_now):
                    endpoints.update(circles_now[index])
                    endpoints.update(core.circle_points(self.obj, index))
            if any(point not in endpoints for point in self.selected_points):
                raise helix.HelixError(
                    "The selection mixes a path with loose points; select only "
                    "the path, or one point for a flat spiral."
                )
            path_refs = helix.order_path_refs(
                points,
                segments_now,
                arcs_now,
                self.selected_segments,
                self.selected_arcs,
                self.selected_circles,
                circles_now,
                circle_normals_now,
            )
            path = helix.path_from_pieces(
                points,
                segments_now,
                arcs_now,
                path_refs,
                circles_now,
                circle_normals_now,
            )
            if path is None or path.total_length <= 1e-9:
                if self.selected_circles:
                    raise helix.HelixError("The selected circle has no radius.")
                raise helix.HelixError("The selected path has no length.")
            length = path.total_length
            circuit = bool(getattr(path, "closed", False))
            pitch = max(length / 5.0, 1e-3)
            radius = max(1.0, min(10.0, length / 10.0))
            base = {
                "kind": "path",
                "path": path_refs,
                "closed": circuit,
                "start_clock": 0.0,
            }
            defaults = {
                "kind": "path",
                "hand": "Right",
                "pitch": pitch,
                "pitch_mode": "Average",
                "start_radius": radius,
                "end_radius": radius,
                "start_condition": "Free",
                "end_condition": "Free",
                "closed": circuit,
                "start_clock": 0.0,
                "end_clock": 0.0,
                "lock_clocks": True,
                "base_turns": 1,
            }
            if self.selected_circles:
                source_text = (
                    "Mother path: 1 circle, length {:.6g} mm{}"
                ).format(length, ", closed circuit" if circuit else "")
            else:
                source_text = (
                    "Mother path: {} segment(s) and {} arc(s), length {:.6g} mm{}"
                ).format(
                    len(self.selected_segments),
                    len(self.selected_arcs),
                    length,
                    ", closed circuit" if circuit else "",
                )
            return base, defaults, source_text
        if expected_kind == "path":
            raise helix.HelixError(
                "Select a contiguous chain of segments and arcs, or one circle, "
                "for the mother path."
            )
        if self.selected_origin and self.selected_points:
            raise helix.HelixError(
                "Select one point for the spiral centre, or nothing for the "
                "origin."
            )
        if len(self.selected_points) > 1:
            raise helix.HelixError(
                "Select one point for the spiral centre, or nothing for the "
                "origin."
            )
        if len(self.selected_points) == 1:
            centre = self.selected_points[0]
            if not 0 <= centre < len(self.obj.Points):
                raise helix.HelixError("The selected centre point no longer exists.")
            source_text = "Flat spiral centred on point {}".format(centre + 1)
        else:
            centre = None
            source_text = "Flat spiral at the sketch origin, flat to the view"
        normal = geometry.unit(
            tuple(float(c) for c in self._view_direction())
        )
        if geometry.length(normal) < 1e-9:
            normal = geometry.unit(tuple(float(c) for c in self.obj.PlaneNormal))
        reference = helix.plane_reference(normal, self._view_up_direction())
        base = {
            "kind": "spiral",
            "centre": centre,
            "normal": [float(c) for c in normal],
            "reference": [float(c) for c in reference],
            "start_clock": 0.0,
        }
        defaults = {
            "kind": "spiral",
            "hand": "Right",
            "pitch": 5.0,
            "start_radius": 5.0,
            "end_radius": 25.0,
            "pitch_mode": "Average",
            "start_condition": "Free",
            "end_condition": "Free",
            "start_clock": 0.0,
        }
        return base, defaults, source_text

    def _helix_preview_details_cached(self, spec):
        """Run the preview once for the same values from validate and change."""
        def freeze(value):
            if isinstance(value, dict):
                return tuple(
                    sorted((str(key), freeze(item)) for key, item in value.items())
                )
            if isinstance(value, (list, tuple)):
                return tuple(freeze(item) for item in value)
            if isinstance(value, float):
                return round(value, 12)
            return value

        key = freeze(spec)
        cached = self._helix_preview_result
        if cached is not None and cached[0] == key:
            return cached[1]
        try:
            candidate = core.build_helix_candidate(self.obj, spec)
        except helix.HelixError as error:
            result = (False, None, str(error), None)
        except Exception as error:  # pragma: no cover - defensive
            result = (False, None, str(error), None)
        else:
            result = (
                True,
                candidate.get("curve_points"),
                candidate.get("warning", ""),
                candidate,
            )
        self._helix_preview_result = (key, result)
        return result

    def _helix_preview_cached(self, spec):
        ok, curve, message, _candidate = self._helix_preview_details_cached(spec)
        return ok, curve, message

    def _helix_base_can_close(self, base):
        if str(base.get("kind") or "path") != "path":
            return False
        try:
            points = [tuple(float(c) for c in point) for point in self.obj.Points]
            path = helix.path_from_pieces(
                points,
                core.segments(self.obj),
                core.arcs(self.obj),
                base.get("path") or [],
                core.circles(self.obj),
                core.circle_normals(self.obj),
            )
        except Exception:
            return False
        return bool(path is not None and getattr(path, "closed", False))

    def _helix_validate(self, base, values):
        spec = dict(base)
        spec.update(values or {})
        ok, _curve, message = self._helix_preview_cached(spec)
        if not ok:
            return False, message
        return True, message or ""

    def _helix_dialog_changed(self, values):
        if self._helix_base is None:
            return
        spec = dict(self._helix_base)
        spec.update(values or {})
        ok, curve, _message = self._helix_preview_cached(spec)
        self._set_helix_preview(curve if ok else None)

    def _run_helix_dialog(
        self,
        index,
        base,
        params,
        title,
        source_text,
        can_repick,
        repick_label,
    ):
        """Run the dialog with live preview; returns ``(values, action)``."""
        self._helix_base = dict(base)
        self._helix_preview_result = None
        self._set_helix_preview(None)
        can_close = self._helix_base_can_close(base)
        kind = str(base.get("kind") or "path")
        if kind == "spiral":
            scenario = "spiral"
        elif bool(base.get("closed", False)) or (
            isinstance(params, dict) and bool(params.get("closed", False))
        ):
            scenario = "closed_path"
        else:
            scenario = "open_path"
        if isinstance(params, dict):
            params = dict(params)
            params["closed"] = scenario == "closed_path"

        def evaluate_expression(field, text):
            context = {
                "kind": "spiral" if scenario == "spiral" else "path",
                "closed": scenario == "closed_path",
            }
            return core.evaluate_helix_expression(
                self.obj, field, text, spec=context
            )

        def pitch_info(values):
            spec = dict(base)
            spec.update(values or {})
            ok, _curve, _message, candidate = (
                self._helix_preview_details_cached(spec)
            )
            if not ok or not candidate:
                return None
            return {
                key: candidate.get(key)
                for key in (
                    "pitch_values",
                    "start_clock",
                    "end_clock",
                    "turns",
                    "base_turns",
                    "closed",
                )
            }

        def jog_closed_pitch(values, field, steps):
            spec = dict(base)
            spec.update(values or {})
            try:
                return core.step_closed_helix_pitch(self.obj, spec, field, steps)
            except helix.HelixError:
                return None

        options = {
            "kind": base.get("kind", "path"),
            "scenario": scenario,
            "source_text": source_text,
            "can_repick": bool(can_repick),
            "repick_label": repick_label,
            "can_close": can_close,
            "pitch_info": pitch_info,
            "jog_closed_pitch": jog_closed_pitch,
            "on_change": self._helix_dialog_changed,
            "expression_evaluator": evaluate_expression,
            "expression_suggestions": [
                "Constraints." + name for name in self._used_constraint_names()
            ],
        }
        validate = lambda values: self._helix_validate(base, values)
        self._helix_dialog_changed(params)
        result = _prompt_helix(
            self.form, title, params, options=options, validate=validate
        )
        self._helix_base = None
        self._helix_preview_result = None
        self._set_helix_preview(None)
        if result is None:
            return None, "cancel"
        if isinstance(result, dict):
            return result, "ok"
        try:
            values, action = result
        except (TypeError, ValueError):
            return None, "cancel"
        return values, str(action or "cancel")

    def start_helix_tool(self):
        """Create a helix or spiral, or edit the selected or re-picked one."""
        if self._closed or self._helix_base is not None:
            return
        if self.tool is not None:
            self._end_tool()
        if self._helix_repick is not None:
            index = self._helix_repick
            entries = core.helices(self.obj)
            if not 0 <= index < len(entries):
                self._helix_repick = None
                self._set_status("The helix no longer exists.")
                return
            entry = entries[index]
            kind = str(entry.get("kind") or "path")
            try:
                base, _defaults, source_text = self._helix_source_from_selection(
                    expected_kind=kind
                )
            except helix.HelixError as error:
                self._set_status(str(error))
                return
            params = core.helix_parameters(self.obj, index) or {}
            params = dict(params)
            params["kind"] = kind
            params.setdefault("expressions", dict(entry.get("expressions") or {}))
            base["start_clock"] = float(
                params.get("start_clock", entry.get("start_clock", 0.0)) or 0.0
            )
            repick_label = "Re-pick path" if kind == "path" else "Re-pick centre"
            values, action = self._run_helix_dialog(
                index,
                base,
                params,
                "Edit Helix/Spiral",
                source_text,
                True,
                repick_label,
            )
            if action == "repick":
                self._helix_repick = index
                self._set_status(
                    "Select the new {} and press Helix/Spiral again.".format(
                        "mother path" if kind == "path" else "centre point"
                    )
                )
                return
            if action != "ok" or values is None:
                self._helix_repick = None
                self._set_status("Helix edit cancelled.")
                return
            spec = dict(base)
            spec.update(values)
            ok, message = self._edit(
                "Edit helix", lambda: core.update_helix(self.obj, index, spec)
            )
            if not ok:
                self._helix_repick = index
                self._set_status(message or "The helix could not be updated.")
                return
            self._helix_repick = None
            self._finish_edit()
            self._select(helices=[index])
            if message and self.obj.SolvedOK:
                self._set_note("Helix updated. " + message)
            else:
                self._set_note("Helix updated.")
            return
        if self.selected_helices:
            if (
                len(self.selected_helices) == 1
                and not self.selected_points
                and not self.selected_segments
                and not self.selected_arcs
                and not self.selected_circles
                and not self.selected_bsplines
                and not self.selected_origin
                and self.selected_axis is None
            ):
                self._edit_helix(self.selected_helices[0])
                return
            self._set_status(
                "Select one helix to edit, or clear the helix selection to "
                "create a new one."
            )
            return
        try:
            base, defaults, source_text = self._helix_source_from_selection()
        except helix.HelixError as error:
            self._set_status(str(error))
            return
        values, action = self._run_helix_dialog(
            None,
            base,
            defaults,
            "Helix/Spiral",
            source_text,
            False,
            "",
        )
        if action != "ok" or values is None:
            self._set_status("Helix cancelled.")
            return
        spec = dict(base)
        spec.update(values)
        result = self._edit("Add helix", lambda: core.add_helix(self.obj, spec))
        if not result or result[0] is None:
            self._set_status(
                (result[1] if result else "") or "The helix could not be added."
            )
            return
        index, warning = result
        self._finish_edit()
        self._select(helices=[index])
        if warning and self.obj.SolvedOK:
            self._set_note("Helix added. " + warning)
        else:
            self._set_note("Helix added.")

    def _edit_helix(self, index):
        """Open the edit dialog for helix *index* with live preview."""
        entries = core.helices(self.obj)
        try:
            index = int(index)
        except (TypeError, ValueError):
            self._set_status("The helix no longer exists.")
            return
        if not 0 <= index < len(entries):
            self._set_status("The helix no longer exists.")
            return
        entry = entries[index]
        kind = str(entry.get("kind") or "path")
        params = core.helix_parameters(self.obj, index)
        if params is None:
            params = {
                "kind": kind,
                "hand": str(entry.get("hand") or "Right"),
                "pitch": float(entry.get("pitch", 1.0)),
                "pitch_mode": str(entry.get("pitch_mode") or "Average"),
                "start_radius": float(entry.get("start_radius", 0.0)),
                "end_radius": float(entry.get("end_radius", 0.0)),
                "start_condition": str(entry.get("start_condition") or "Free"),
                "end_condition": str(entry.get("end_condition") or "Free"),
                "closed": bool(entry.get("closed", False)),
                "start_clock": float(entry.get("start_clock", 0.0)),
                "end_clock": float(entry.get("end_clock", 0.0)),
                "lock_clocks": bool(entry.get("lock_clocks", True)),
                "turns": float(entry.get("turns", 1.0) or 1.0),
                "base_turns": int(entry.get("base_turns", 1) or 1),
                "expressions": dict(entry.get("expressions") or {}),
            }
        params = dict(params)
        params["kind"] = kind
        start_clock = float(
            params.get("start_clock", entry.get("start_clock", 0.0)) or 0.0
        )
        if kind == "path":
            base = {
                "kind": "path",
                "path": [list(item) for item in entry.get("path") or []],
                "closed": bool(entry.get("closed", False)),
                "start_clock": start_clock,
            }
            if any(
                str(item[0]) == "Circle"
                for item in base["path"]
                if item
            ):
                source_text = "Mother path: 1 circle, closed circuit"
                try:
                    path = helix.path_from_pieces(
                        [
                            tuple(float(c) for c in point)
                            for point in self.obj.Points
                        ],
                        core.segments(self.obj),
                        core.arcs(self.obj),
                        base["path"],
                        core.circles(self.obj),
                        core.circle_normals(self.obj),
                    )
                except Exception:
                    path = None
                if path is not None:
                    source_text = (
                        "Mother path: 1 circle, length {:.6g} mm, closed circuit"
                    ).format(path.total_length)
            else:
                source_text = "Mother path: {} piece(s)".format(
                    len(base["path"])
                )
            repick_label = "Re-pick path"
        else:
            base = {
                "kind": "spiral",
                "centre": entry.get("centre"),
                "normal": list(entry.get("normal") or (0.0, 0.0, 1.0)),
                "reference": list(entry.get("reference") or (0.0, 1.0, 0.0)),
                "start_clock": start_clock,
            }
            centre = entry.get("centre")
            source_text = (
                "Flat spiral centred on point {}".format(int(centre) + 1)
                if centre is not None and not entry.get("centre_owned")
                else "Flat spiral at the sketch origin"
            )
            repick_label = "Re-pick centre"
        values, action = self._run_helix_dialog(
            index,
            base,
            params,
            "Edit Helix/Spiral",
            source_text,
            True,
            repick_label,
        )
        if action == "repick":
            self._helix_repick = index
            self._set_status(
                "Select the new {} and press Helix/Spiral again.".format(
                    "mother path" if kind == "path" else "centre point"
                )
            )
            return
        if action != "ok" or values is None:
            self._set_status("Helix edit cancelled.")
            return
        spec = dict(base)
        spec.update(values)
        ok, message = self._edit(
            "Edit helix", lambda: core.update_helix(self.obj, index, spec)
        )
        if not ok:
            self._set_status(message or "The helix could not be updated.")
            return
        self._finish_edit()
        self._select(helices=[index])
        if message and self.obj.SolvedOK:
            self._set_note("Helix updated. " + message)
        else:
            self._set_note("Helix updated.")

    def _apply_clock_angle(self, segment_index):
        """Add or edit the ClockAngle row on a radial construction line."""
        info = core.radial_clock_info(self.obj, segment_index)
        if info is None:
            self._set_status(
                "Clock angle works on a helix's radial construction line."
            )
            return
        helix_index, end = info
        params = core.helix_parameters(self.obj, helix_index) or {}
        existing = core.find_clock_constraint(self.obj, segment_index)
        if existing is not None:
            current = core.clock_angle_value(self.obj, segment_index)
        else:
            current = float(params.get(end + "_clock", 0.0) or 0.0)
        value, accepted, name, expression = self._ask_dimension(
            "ClockAngle",
            current,
            "Clock angle",
            "Clock angle (0 = 12 o'clock, clockwise looking along the path):",
            ignore_index=existing,
        )
        if not accepted:
            return
        if not self._check_constraint_metadata(
            "ClockAngle", name, expression, ignore_index=existing
        ):
            return
        if existing is not None:
            def change():
                if expression:
                    core.set_constraint_expression(self.obj, existing, expression)
                    self._apply_metadata_to_row(
                        existing, name, "", clear_name=True, clear_expression=False
                    )
                else:
                    core.set_constraint_value(self.obj, existing, float(value))
                    self._apply_metadata_to_row(
                        existing, name, "", clear_name=True, clear_expression=True
                    )

            self._edit("Edit constraint", change)
        else:
            row = core.clock_constraint_row(self.obj, segment_index, float(value))
            if row is None:
                self._set_status("The radial construction line no longer exists.")
                return
            if name:
                row["name"] = name
            if expression:
                row["expression"] = expression
            self._edit(
                "Add constraint", lambda: core.add_constraint(self.obj, row)
            )
        self._finish_edit()
        if self.obj.SolvedOK:
            self._set_note(
                "Clock angle set to {:.6g} degrees; the helix pitch follows the "
                "new turn fraction.".format(float(value))
            )

    def _construction_clicked(self, mode=None):
        """Toggle the selection, or with none, what the drawing tools create.

        With a selection the drawing mode is left alone; the toolbar's
        Construction button keeps showing that mode, not the selection.  A
        *mode* value (FreeCAD's new button state) sets the drawing mode instead
        of flipping it; without one it flips.
        """
        if (
            self.selected_points
            or self.selected_segments
            or self.selected_arcs
            or self.selected_circles
            or self.selected_ellipses
            or self.selected_helices
            or self.selected_bsplines
        ):
            self._toggle_construction()
            return
        if self.selected_origin:
            # The origin is not geometry: it has no flag to turn over.
            self._set_status(
                "The sketch origin is a fixed reference: it has no construction "
                "state."
            )
            return
        if self.selected_axis is not None:
            # The axes are references as well, not geometry of the sketch.
            self._set_status(
                "The origin axes are fixed references: they have no construction "
                "state."
            )
            return
        if mode is None:
            self.construction_mode = not self.construction_mode
        else:
            self.construction_mode = bool(mode)
        self._set_status(
            "New points, segments, arcs and circles will be construction "
            "geometry."
            if self.construction_mode
            else "New points, segments, arcs and circles will be ordinary "
            "geometry."
        )

    def _toggle_construction(self):
        """Turn the selected geometry into construction, or back again."""
        if not (
            self.selected_points
            or self.selected_segments
            or self.selected_arcs
            or self.selected_circles
            or self.selected_ellipses
            or self.selected_helices
            or self.selected_bsplines
        ):
            self._set_status(
                "Select a point, a segment, an arc, a circle, an ellipse, a helix "
                "or a B-spline to toggle its construction state."
            )
            return
        count, construction = self._edit(
            "Toggle construction",
            lambda: core.toggle_construction(
                self.obj,
                self.selected_points,
                self.selected_segments,
                self.selected_arcs,
                self.selected_circles,
                helices=self.selected_helices,
                bsplines=self.selected_bsplines,
                ellipses=self.selected_ellipses,
            ),
            solve=False,
        )
        self._finish_edit()
        self._set_status(
            "{} element(s) are now {}.".format(
                count,
                "construction geometry" if construction else "ordinary geometry",
            )
        )

    def group_selection(self):
        """Bind the selected geometry into one new rigid group.

        Every selected element and its control points join the group.  The
        solver keeps them rigid relative to each other while leaving the group
        free to move and turn in 3D until constraints hold it.  Returns True
        when a group boundary was created.
        """
        if self._closed:
            return False
        if not (
            self.selected_points
            or self.selected_segments
            or self.selected_arcs
            or self.selected_circles
            or self.selected_ellipses
            or self.selected_helices
            or self.selected_bsplines
        ):
            self._set_status("Select geometry to group.")
            return False
        try:
            group_id = self._edit(
                "Group geometry",
                lambda: core.group_elements(
                    self.obj,
                    points=self.selected_points,
                    segments=self.selected_segments,
                    arcs=self.selected_arcs,
                    circles=self.selected_circles,
                    helices=self.selected_helices,
                    bsplines=self.selected_bsplines,
                    ellipses=self.selected_ellipses,
                ),
                solve=False,
            )
        except ValueError as error:
            self._set_status(str(error))
            return False
        self._finish_edit()
        self._set_status(
            "Grouped the selection as Group {}. Drag any member to move the "
            "whole group in 3D; add constraints to hold it.".format(group_id)
        )
        return True

    def ungroup_selection(self):
        """Delete the boundaries of the groups the selection touches."""
        if self._closed:
            return False
        if not (
            self.selected_points
            or self.selected_segments
            or self.selected_arcs
            or self.selected_circles
            or self.selected_ellipses
            or self.selected_helices
            or self.selected_bsplines
        ):
            self._set_status("Select grouped geometry to ungroup.")
            return False
        touched = core.group_ids_for_selection(
            self.obj,
            points=self.selected_points,
            segments=self.selected_segments,
            arcs=self.selected_arcs,
            circles=self.selected_circles,
            helices=self.selected_helices,
            bsplines=self.selected_bsplines,
            ellipses=self.selected_ellipses,
        )
        if not touched:
            self._set_status("The selection is not in a group.")
            return False
        try:
            removed = self._edit(
                "Ungroup geometry",
                lambda: core.ungroup_elements(
                    self.obj,
                    points=self.selected_points,
                    segments=self.selected_segments,
                    arcs=self.selected_arcs,
                    circles=self.selected_circles,
                    helices=self.selected_helices,
                    bsplines=self.selected_bsplines,
                    ellipses=self.selected_ellipses,
                ),
                solve=False,
            )
        except ValueError as error:
            self._set_status(str(error))
            return False
        self._finish_edit()
        if removed:
            self._set_status(
                "Removed {}: the geometry is ungrouped and independent "
                "again.".format(
                    ", ".join("Group {}".format(group) for group in touched)
                )
            )
            return True
        self._set_status("The selection is not in a group.")
        return False

    def _selected_constraint_rows(self):
        """The selected constraint rows, in list order.

        Extended selection lets a click, Ctrl+click and Shift+click pick one
        row, several rows or a range.  Only visibly selected rows count: a
        Ctrl+click that turns the last row off leaves the current row on that
        row, and it must not be removed or edited by accident.
        """
        rows = []
        for item in self.constraint_list.selectedItems():
            row = self.constraint_list.row(item)
            if row >= 0 and row not in rows:
                rows.append(row)
        return sorted(rows)

    def _single_constraint_row(self, action):
        """The one selected constraint row, or None after a status message."""
        rows = self._selected_constraint_rows()
        if not rows:
            self._set_status("Select a constraint in the list first.")
            return None
        if len(rows) != 1:
            self._set_status(
                "Select only one constraint to {}: several rows are selected.".format(
                    action
                )
            )
            return None
        return rows[0]

    def _remove_constraint(self, *_args):
        rows = self._selected_constraint_rows()
        if not rows:
            self._set_status("Select a constraint in the list first.")
            return
        constraints = core.constraints_of(self.obj)
        rows = [row for row in rows if 0 <= row < len(constraints)]
        if not rows:
            self._set_status("Select a constraint in the list first.")
            return

        def remove_rows():
            # Highest row first: each removal then leaves the lower rows alone.
            for row in reversed(rows):
                core.remove_constraint(self.obj, row)

        self._edit("Delete constraint", remove_rows)
        self._finish_edit()
        if len(rows) > 1:
            self._set_status("Removed {} constraints.".format(len(rows)))

    def _edit_constraint(self, item=None, *_args):
        """Give the selected constraint a new value instead of replacing it."""
        row = -1
        if isinstance(item, QtWidgets.QListWidgetItem):
            row = self.constraint_list.row(item)
        if row < 0:
            row = self._single_constraint_row("edit")
            if row is None:
                return
        constraints = core.constraints_of(self.obj)
        if not 0 <= row < len(constraints):
            return
        constraint = constraints[row]
        kind = constraint.get("type")
        if kind == "ArcMid":
            # The row holds no value: it is the fillet's own rule that the
            # middle sits halfway between the ends.  There is no button to add
            # it, so do not tell the user to remove it and add it again.
            self._set_status(
                "The arc middle row has no value to edit. Delete it to free "
                "the middle of the arc."
            )
            return
        if kind not in core.VALUE_CONSTRAINTS:
            self._set_status(
                "Edit works on a distance, an angle or a radius: remove it "
                "and add it again instead."
            )
            return
        existing_name = str(constraint.get("name") or "").strip()
        existing_expression = str(constraint.get("expression") or "").strip()
        value, accepted, name, expression = self._ask_dimension(
            kind,
            float(constraint.get("value") or 0.0),
            "Edit " + _constraint_label(kind),
            name=existing_name,
            expression=existing_expression,
            ignore_index=row,
        )
        if not accepted:
            return
        if kind in core.SIZE_CONSTRAINTS and float(value) <= 0.0:
            # The add path says this before it adds; an edit says it too, rather
            # than accepting the dialog and leaving the row as it was.
            self._set_status(
                "A {} has to be more than zero.".format(_constraint_label(kind).lower())
            )
            return
        if not self._check_constraint_metadata(
            kind, name, expression, ignore_index=row
        ):
            return

        if kind in ("NormalAngleAxis", "NormalAngleElement"):
            subject = core.normal_angle_subject(constraint)
            if subject is None:
                self._set_status("This normal angle has lost its circle or arc.")
                return
            element_kind, element_index = subject
            if (
                core.normal_angle_target(
                    self.obj,
                    element_kind,
                    element_index,
                    override=(row, float(value)),
                )
                is None
            ):
                self._set_status(
                    "Those angles cannot all hold on one plane normal. Change "
                    "one of them."
                )
                return

        if kind in core.PLANE_DISTANCE or kind == "OnPlane":
            # One distance per point: a duplicate of the same measurement could
            # only average with the new value, so it goes as this one changes.
            refs = list(constraint.get("refs") or [])

            def change_plane_distance():
                kept = core.set_plane_distance(
                    self.obj,
                    kind,
                    refs,
                    float(value),
                    index=row,
                    keep_expression_property=bool(expression),
                )
                if kept is not None:
                    self._apply_metadata_to_row(
                        kept,
                        name,
                        expression,
                        clear_name=True,
                        clear_expression=True,
                    )
                return kept

            kept = self._edit("Edit constraint", change_plane_distance)
            if kept is not None:
                row = kept
        else:

            def change_value():
                if expression:
                    core.set_constraint_expression(self.obj, row, expression)
                    self._apply_metadata_to_row(
                        row,
                        name,
                        "",
                        clear_name=True,
                        clear_expression=False,
                    )
                else:
                    core.set_constraint_value(self.obj, row, float(value))
                    self._apply_metadata_to_row(
                        row,
                        name,
                        "",
                        clear_name=True,
                        clear_expression=True,
                    )

            self._edit("Edit constraint", change_value)
        self._finish_edit()
        # Keep the row selected, so a value can be nudged again straight away.
        if 0 <= row < self.constraint_list.count():
            self.constraint_list.setCurrentRow(row)

    def _rename_constraint(self, *_args):
        """Give the selected constraint a name, valued or not."""
        row = self._single_constraint_row("rename")
        if row is None:
            return
        constraints = core.constraints_of(self.obj)
        if not 0 <= row < len(constraints):
            return
        constraint = constraints[row]
        old_name = str(constraint.get("name") or "").strip()
        label = _constraint_label(constraint.get("type"))
        used = self._used_constraint_names(ignore_index=row)
        new_name, accepted = _prompt_name(
            self.form,
            "Rename " + label,
            "Name of the constraint (optional):",
            old_name,
            used,
        )
        if not accepted:
            return
        try:
            checked = core.validate_constraint_name(
                self.obj, new_name, ignore_index=row
            )
        except ValueError as error:
            self._set_status(str(error))
            return
        if checked == old_name:
            self._set_status(
                "The constraint keeps the name '{}'.".format(checked)
                if checked
                else "The constraint has no name."
            )
            return
        try:
            self._edit(
                "Rename constraint",
                lambda: core.set_constraint_name(self.obj, row, checked),
                solve=False,
            )
        except ValueError as error:
            self._set_status(str(error))
            return
        self._finish_edit()
        if 0 <= row < self.constraint_list.count():
            self.constraint_list.setCurrentRow(row)
        self._set_status(
            "Renamed the constraint to '{}'.".format(checked)
            if checked
            else "Removed the constraint name."
        )

    def _used_constraint_names(self, ignore_index=None):
        names = []
        for index, constraint in enumerate(core.constraints_of(self.obj)):
            if index == ignore_index:
                continue
            name = str(constraint.get("name") or "").strip()
            if name:
                names.append(name)
        return names

    def _check_constraint_metadata(
        self, kind, name, expression, ignore_index=None
    ):
        """Check a name and expression before an edit changes the sketch."""
        try:
            if ignore_index is not None and not name:
                rows = core.constraints_of(self.obj)
                if 0 <= ignore_index < len(rows):
                    old_name = str(rows[ignore_index].get("name") or "").strip()
                    if old_name and core.constraint_name_in_use(
                        self.obj, old_name, ignore_index=ignore_index
                    ):
                        raise ValueError(
                            "Cannot clear the name '{}': other expressions use "
                            "it. Rename it instead.".format(old_name)
                        )
            if name:
                core.validate_constraint_name(
                    self.obj, name, ignore_index=ignore_index
                )
            if expression:
                value = core.evaluate_constraint_expression(
                    self.obj,
                    expression,
                    kind,
                    name=name,
                    ignore_index=ignore_index,
                )
                if not core._expression_value_allowed({"type": kind}, value):
                    raise ValueError(
                        core._expression_range_message({"type": kind}, value)
                    )
        except ValueError as error:
            self._set_status(str(error))
            return False
        return True

    def _apply_metadata_to_row(
        self,
        row,
        name,
        expression,
        clear_name=False,
        clear_expression=False,
    ):
        """Store a constraint's name and expression on an existing row."""
        constraints = core.constraints_of(self.obj)
        if not 0 <= row < len(constraints):
            return True
        current = constraints[row]
        try:
            if name or (clear_name and current.get("name")):
                core.set_constraint_name(self.obj, row, name)
            if expression or (clear_expression and current.get("expression")):
                core.set_constraint_expression(self.obj, row, expression)
        except ValueError as error:
            self._set_status(str(error))
            return False
        return True

    def _ask_with_units(
        self,
        kind,
        title,
        prompt,
        value,
        minimum,
        maximum,
        decimals=4,
        name="",
        expression="",
        ignore_index=None,
    ):
        """Ask for a value with a unit suffix, in the sketch's own units.

        Lengths are kept in millimetres and angles in degrees, so the suffix
        picked or typed in the dialog is converted before the caller sees the
        number; a plain number is read in the suffix picked next to it.  The
        dialog also carries an optional constraint name and expression editor.
        """
        family = quantity.family(kind)
        choices = quantity.UNITS[family]
        remembered = self._value_units.get(family, choices[0][0])
        if not quantity.has_unit(family, remembered):
            remembered = choices[0][0]
        used_names = self._used_constraint_names(ignore_index=ignore_index)
        suggestions = ["Constraints." + item for item in used_names]
        minimum = float(minimum)
        maximum = float(maximum)
        significant = max(6, int(decimals or 6))

        def evaluator(text, proposed_name):
            result = core.evaluate_constraint_expression(
                self.obj,
                text,
                kind,
                name=proposed_name,
                ignore_index=ignore_index,
            )
            if not core._expression_value_allowed({"type": kind}, result):
                raise ValueError(
                    core._expression_range_message({"type": kind}, result)
                )
            tolerance_low = max(1e-12, 1e-9 * abs(minimum))
            tolerance_high = max(1e-12, 1e-9 * abs(maximum))
            if result < minimum - tolerance_low or result > maximum + tolerance_high:
                raise ValueError(
                    quantity.range_message(
                        family, minimum, maximum, significant
                    )
                )
            return result

        result = _prompt_quantity(
            self.form,
            title,
            prompt,
            float(value),
            minimum,
            maximum,
            decimals,
            family=family,
            unit=remembered,
            name=name,
            expression=expression,
            used_names=used_names,
            evaluator=evaluator,
            suggestions=suggestions,
        )
        if len(result) == 2:
            converted, accepted = result
            chosen = remembered
            returned_name = name
            returned_expression = expression
        elif len(result) == 3:
            converted, accepted, chosen = result
            returned_name = name
            returned_expression = expression
        elif len(result) == 4:
            converted, accepted, chosen, returned_name = result
            returned_expression = expression
        else:
            converted, accepted, chosen, returned_name, returned_expression = result[:5]
        if not accepted:
            return 0.0, False, str(returned_name or "").strip(), str(
                returned_expression or ""
            ).strip()
        if not quantity.has_unit(family, chosen):
            chosen = remembered
        self._value_units[family] = chosen
        return (
            float(converted),
            True,
            str(returned_name or "").strip(),
            str(returned_expression or "").strip(),
        )

    def _ask_dimension(
        self,
        kind,
        value,
        title,
        prompt=None,
        name="",
        expression="",
        ignore_index=None,
    ):
        """Ask for one number and its optional name and expression."""
        if kind in core.SIZE_CONSTRAINTS:
            # The range has to hold the size the panel offers: an almost flat
            # arc can have a radius far above a thousand million, and clamping
            # it would quietly set a different size.
            return self._ask_with_units(
                kind,
                title,
                "{} of the selected element:".format(kind),
                value,
                0.0,
                max(1e9, abs(float(value)) * 10.0),
                name=name,
                expression=expression,
                ignore_index=ignore_index,
            )
        if quantity.family(kind) == "Angle":
            if kind == "ClockAngle":
                if prompt is None:
                    prompt = (
                        "Clock angle (0 = 12 o'clock, clockwise looking along "
                        "the path):"
                    )
                return self._ask_with_units(
                    kind,
                    title,
                    prompt,
                    value,
                    0.0,
                    360.0,
                    name=name,
                    expression=expression,
                    ignore_index=ignore_index,
                )
            if prompt is None:
                if kind == "NormalAngleAxis":
                    prompt = "Angle between the plane normal and the axis:"
                elif kind == "NormalAngleElement":
                    prompt = "Angle between the two plane normals:"
                elif kind == "AngleAxis":
                    prompt = "Angle between the segment and the axis:"
                else:
                    prompt = "Angle between the two segments:"
            return self._ask_with_units(
                kind,
                title,
                prompt,
                value,
                0.0,
                180.0,
                name=name,
                expression=expression,
                ignore_index=ignore_index,
            )
        if kind == "OnPlane":
            return self._ask_with_units(
                kind,
                title,
                "Signed distance along the sketch plane normal (0 holds the "
                "point on the plane):",
                value,
                -1e9,
                1e9,
                name=name,
                expression=expression,
                ignore_index=ignore_index,
            )
        if kind in core.PLANE_DISTANCE:
            axis = core.PLANE_AXES[core.PLANE_DISTANCE[kind]]
            return self._ask_with_units(
                kind,
                title,
                "Signed distance along {} (the plane goes through the world "
                "origin):".format("XYZ"[axis]),
                value,
                -1e9,
                1e9,
                name=name,
                expression=expression,
                ignore_index=ignore_index,
            )
        return self._ask_with_units(
            kind,
            title,
            prompt or "Distance between the two points:",
            value,
            0.0,
            1e9,
            name=name,
            expression=expression,
            ignore_index=ignore_index,
        )

    def _ask_value(self, kind, value, title, prompt=None):
        """Ask for one number of *kind*: a distance, a plane distance or an angle.

        The dialog carries a unit suffix list, so the value can be given in
        millimetres, inches (``in`` or ``"``), centimetres and so on, or in
        degrees, radians or gradians for an angle.
        """
        value, accepted, _name, _expression = self._ask_dimension(
            kind, value, title, prompt
        )
        return value, accepted

    def _point_refs(self):
        """Selected point references, with the sketch origin as ``core.ORIGIN``."""
        refs = list(self.selected_points)
        if self.selected_origin:
            refs.append(core.ORIGIN)
        return refs

    def _ref_position(self, reference):
        """Position of a point reference, which may be the origin."""
        if reference == core.ORIGIN:
            return tuple(self.obj.PlaneOrigin)
        return tuple(self.obj.Points[reference])

    def _selected_element_points(self, elements):
        """The points selected elements use, including rim points on circles."""
        points = set()
        for element, index in elements:
            if element == "Segment":
                points.update(core.segment_points(self.obj, index))
            elif element == "Arc":
                points.update(core.arcs(self.obj)[index])
            elif element == "Circle":
                points.update(core.circles(self.obj)[index])
                points.update(core.circle_points(self.obj, index))
            elif element == "Ellipse":
                points.update(core.ellipse_points(self.obj, index) or ())
        return points

    def _apply_symmetric(self, points, segments, axis=None):
        """Mirror two points about a point, a segment or a global axis.

        The three-point form is the 2D sketcher's point symmetry: the point
        picked last is the middle.  The other form mirrors two points about a
        selected segment's line; with two segments, the first line's ends are
        the pair and the second line is the mirror.  With a global axis
        selected, two points mirror about that axis.
        """
        if axis is not None:
            self._apply_symmetric_axis(points, segments, axis)
            return
        if len(points) == 3 and not segments:
            if core.symmetric_exists(self.obj, points):
                self._set_status(
                    "Those three points already have a Symmetric constraint."
                )
                return
            constraint = {"type": "Symmetric", "refs": list(points)}
            self._edit(
                "Add constraint",
                lambda: core.add_constraint(self.obj, constraint),
            )
            self._finish_edit()
            self._set_note(
                "{} added: the first two points are symmetric about the "
                "third.".format(core.constraint_text(constraint, self.obj))
            )
            return
        if self.selected_arcs or self.selected_circles:
            self._set_status(
                "Symmetric works on points and segments. Clear the arcs and "
                "circles from the selection."
            )
            return
        if len(points) == 2 and len(segments) == 1:
            self._add_symmetric_line(points, segments[0])
            return
        if not points and len(segments) == 2:
            pair_line, mirror_line = segments
            start, end = core.segment_points(self.obj, pair_line)
            direction = geometry.sub(
                tuple(self.obj.Points[end]), tuple(self.obj.Points[start])
            )
            if geometry.length(direction) < 1e-9:
                self._set_status(
                    "The line to mirror has no length. Stretch it first."
                )
                return
            self._add_symmetric_line([start, end], mirror_line)
            return
        self._set_status(
            "Symmetric takes three points, or two points and the origin; it "
            "also takes two points and a segment to mirror them about, or two "
            "segments: the first line's ends mirrored about the second. With "
            "an X, Y or Z axis selected, it takes two points: they mirror "
            "about that axis."
        )

    def _apply_symmetric_axis(self, points, segments, axis):
        """Add the two-point, mirror-axis form of Symmetric."""
        name = "XYZ"[axis]
        if self.selected_arcs or self.selected_circles:
            self._set_status(
                "Symmetric with the {} axis takes two points. Clear the arcs "
                "and circles from the selection.".format(name)
            )
            return
        if segments:
            self._set_status(
                "Symmetric with the {} axis takes two points and the axis. "
                "Clear the segments, or clear the axis to use a segment as "
                "the mirror.".format(name)
            )
            return
        if len(points) != 2:
            self._set_status(
                "Symmetric with the {} axis takes exactly two points: select "
                "two points and the {} axis.".format(name, name)
            )
            return
        first, second = points
        if int(first) == int(second):
            self._set_status("Symmetric needs two different points.")
            return
        for point in points:
            if point == core.ORIGIN or core.point_axis_distance(
                self.obj, point, axis
            ) < 1e-9:
                self._set_status(
                    "A point on the mirror axis is its own mirror. Select "
                    "two points off the axis."
                )
                return
        if core.symmetric_axis_exists(self.obj, points, axis):
            self._set_status(
                "Those two points are already mirrored about the {} axis.".format(
                    name
                )
            )
            return
        constraint = {
            "type": "SymmetricAxis",
            "refs": [int(first), int(second)],
            "axis": int(axis),
        }
        self._edit(
            "Add constraint",
            lambda: core.add_constraint(self.obj, constraint),
        )
        self._finish_edit()
        self._set_note(
            "{} added: the two points are mirrored about the axis.".format(
                core.constraint_text(constraint, self.obj)
            )
        )

    def _add_symmetric_line(self, points, line):
        """Add the two-point, mirror-segment form of Symmetric."""
        first, second = points
        if int(first) == int(second):
            self._set_status("Symmetric needs two different points.")
            return
        pairs = core.segments(self.obj)
        if not 0 <= line < len(pairs):
            return
        start, end = pairs[line]
        start_spot = tuple(self.obj.Points[start])
        direction = geometry.sub(tuple(self.obj.Points[end]), start_spot)
        if geometry.length(direction) < 1e-9:
            self._set_status(
                "The mirror segment has no length. Stretch it first."
            )
            return
        unit = geometry.unit(direction)
        for point in points:
            offset = geometry.sub(self._ref_position(point), start_spot)
            if geometry.length(geometry.cross(offset, unit)) < 1e-9:
                self._set_status(
                    "A point on the mirror segment is its own mirror. Select "
                    "two points off the line."
                )
                return
        if core.symmetric_line_exists(self.obj, points, line):
            self._set_status(
                "Those two points are already mirrored about that line."
            )
            return
        constraint = {
            "type": "SymmetricLine",
            "refs": [int(first), int(second)],
            "line": int(line),
        }
        self._edit(
            "Add constraint",
            lambda: core.add_constraint(self.obj, constraint),
        )
        self._finish_edit()
        self._set_note(
            "{} added: the two points are mirrored about the line.".format(
                core.constraint_text(constraint, self.obj)
            )
        )

    def _equal_constraint(self, elements):
        """The EqualLength or EqualRadius row for the selected elements, or
        ``None``.

        Two or more segments, arcs or circles may be selected.  When a segment
        is among them, every element is held to the same length: a segment's
        straight length, an arc's length along its curve, and a circle's
        circumference.  With only arcs and circles the row keeps their radii
        equal.  Elements already joined by an old row share one representative,
        so the new row does not repeat a condition the sketch already holds.  A
        status line explains why no row was made.  The elements' own points may
        be in the selection - dragging an element selects them - but any other
        point means the user meant something else.
        """
        elements = list(dict.fromkeys(elements))
        if (
            len(elements) < 2
            or self.selected_origin
            or self.selected_axis is not None
        ):
            self._set_status(
                "Equal takes two or more segments, arcs or circles: clear the "
                "other elements from the selection."
            )
            return None
        own_points = self._selected_element_points(elements)
        if any(point not in own_points for point in self._point_refs()):
            self._set_status(
                "Equal works on the selected elements: clear the other points "
                "from the selection."
            )
            return None
        ordered = sorted(
            elements,
            key=lambda element: (
                ("Segment", "Arc", "Circle").index(element[0]),
                int(element[1]),
            ),
        )
        keys = [(element, int(index)) for element, index in ordered]
        if any(element == "Segment" for element, _index in ordered):
            for element, index in ordered:
                if core.element_length(self.obj, element, index) is not None:
                    continue
                if element == "Segment":
                    self._set_status(
                        "One of those segments has no length. Move a point "
                        "first."
                    )
                elif element == "Arc":
                    self._set_status(
                        "One of those elements has no length yet: the arc's "
                        "three points are in a line."
                    )
                else:
                    self._set_status(
                        "One of those elements has no length yet: the circle's "
                        "rim point sits on its centre."
                    )
                return None
            pairs = core.segments(self.obj)
            triples = core.arcs(self.obj)
            for element, index in ordered:
                if element != "Segment":
                    continue
                try:
                    start, end = pairs[index]
                except (IndexError, TypeError):
                    continue
                for arc_kind, arc_index in ordered:
                    if arc_kind != "Arc":
                        continue
                    try:
                        triple = triples[arc_index]
                    except (IndexError, TypeError):
                        continue
                    if {start, end} == {triple[0], triple[2]}:
                        self._set_status(
                            "A line and an arc with the same two ends cannot "
                            "have equal length: the arc's curve is always "
                            "longer than its chord."
                        )
                        return None
            parts = core.equal_selection_parts(self.obj, "EqualLength", keys)
            if len(parts) <= 1:
                self._set_status("Those elements already have equal lengths.")
                return None
            refs = [index for _element, index in parts]
            kinds = [element for element, _index in parts]
            return {"type": "EqualLength", "refs": refs, "kinds": kinds}
        for element, index in ordered:
            if core.element_radius(self.obj, element, index) is None:
                self._set_status(
                    "One of those elements has no radius yet: {}.".format(
                        "the arc's three points are in a line"
                        if element == "Arc"
                        else "the circle's rim point sits on its centre"
                    )
                )
                return None
        parts = core.equal_selection_parts(self.obj, "EqualRadius", keys)
        if len(parts) <= 1:
            self._set_status("Those arcs or circles already have equal radii.")
            return None
        refs = [index for _element, index in parts]
        kinds = [element for element, _index in parts]
        return {"type": "EqualRadius", "refs": refs, "kinds": kinds}

    def _apply_on_circle(self, point, circle):
        """Hold one point on a circle's edge, as an OnCircle row."""
        centre, rim = core.circles(self.obj)[circle]
        if point in (centre, rim):
            self._set_status("That point already defines the circle.")
            return
        if point in core.circle_points(self.obj, circle):
            self._set_status("That point is on that circle already.")
            return
        self._edit(
            "Add constraint",
            lambda: core.add_on_circle(self.obj, point, circle),
        )
        self._finish_edit()

    def _apply_on_segment(self, point, segment):
        """Hold one point on the endless line through a segment."""
        start, end = core.segments(self.obj)[segment]
        if point in (start, end):
            self._set_status("That point already defines the segment.")
            return
        span = geometry.length(
            geometry.sub(
                tuple(self.obj.Points[end]), tuple(self.obj.Points[start])
            )
        )
        if span < 1e-9:
            self._set_status(
                "The segment has no length yet: move one end first."
            )
            return
        if core.find_constraints(self.obj, "OnSegment", [point, segment]):
            self._set_status("That point is on that line already.")
            return
        self._edit(
            "Add constraint",
            lambda: core.add_on_segment(self.obj, point, segment),
        )
        self._finish_edit()

    def _apply_on_arc(self, point, arc):
        """Hold one point on the supporting circle of an arc."""
        if point in core.arcs(self.obj)[arc]:
            self._set_status("That point already defines the arc.")
            return
        if core.element_radius(self.obj, "Arc", arc) is None:
            self._set_status(
                "The arc's three points are in a line, so it has no circle "
                "to sit on."
            )
            return
        if core.find_constraints(self.obj, "OnArc", [point, arc]):
            self._set_status("That point is on that arc already.")
            return
        self._edit(
            "Add constraint",
            lambda: core.add_on_arc(self.obj, point, arc),
        )
        self._finish_edit()
        self._set_note(
            "The point is held on the arc's circle; it can lie outside the "
            "drawn arc."
        )

    def _coincident_on_element(self, points):
        """The one-point and one-element forms of Coincident, or ``False``.

        The button keeps the two-point form for itself and takes over the old
        On circle button's case.  It adds the new point-on-segment and
        point-on-arc cases too, so one button says what the selection means.
        Returns ``True`` when it answered the press, including a refusal.
        """
        segments = self.selected_segments
        arcs = self.selected_arcs
        circles = self.selected_circles
        if self.selected_axis is not None:
            if points or segments or arcs or circles:
                self._set_status(
                    "Coincident with the {} axis selected puts one point on "
                    "the axis. Clear the axis to use a segment, arc or "
                    "circle.".format("XYZ"[self.selected_axis])
                )
                return True
            return False
        if len(points) == 1:
            if len(segments) == 1 and not arcs and not circles:
                self._apply_on_segment(points[0], segments[0])
                return True
            if len(arcs) == 1 and not segments and not circles:
                self._apply_on_arc(points[0], arcs[0])
                return True
            if len(circles) == 1 and not segments and not arcs:
                self._apply_on_circle(points[0], circles[0])
                return True
            if segments or arcs or circles:
                self._set_status(
                    "Coincident takes one point and one segment, arc or "
                    "circle: clear the other elements from the selection."
                )
                return True
            self._set_status(
                "Coincident takes two points, or one point and one segment, "
                "arc or circle."
            )
            return True
        if len(points) == 2 and (segments or arcs or circles):
            self._set_status(
                "Coincident with two points joins them. Clear the segment, "
                "arc or circle, or clear one point to put it on the element."
            )
            return True
        if len(points) != 2 and (points or segments or arcs or circles):
            self._set_status(
                "Coincident takes two points, or one point and one segment, "
                "arc or circle."
            )
            return True
        return False

    def _apply_constraint(self, kind):
        points = self._point_refs()
        segments = self.selected_segments

        if kind in core.PLANE_DISTANCE or kind == "OnPlane":
            self._apply_plane_distance(kind)
            return

        # The origin axes are references, as in the 2D sketcher: one point can
        # be put on an axis or given its distance from it, and one segment can
        # be held parallel, perpendicular or at an angle to it.  These are
        # answered first, before the buttons that want two points or two
        # segments; a selection that does not fit gets a message that says so.
        axis = self.selected_axis
        if axis is not None:
            name = "XYZ"[axis]
            others = self.selected_arcs or self.selected_circles
            if kind in ("Coincident", "Distance") and not (
                points or segments or others
            ):
                self._set_status(
                    "Select one point to {} the {} axis.".format(
                        "put on"
                        if kind == "Coincident"
                        else "measure its distance from",
                        name,
                    )
                )
                return
            if kind in ("Coincident", "Distance") and not (
                segments or others
            ):
                if len(points) != 1:
                    self._set_status(
                        "{} with the {} axis selected takes one point. Clear "
                        "the axis to use two points.".format(
                            _constraint_label(kind), name
                        )
                    )
                    return
                self._apply_axis_point(kind, points[0], axis)
                return
            if kind in ("Coincident", "Distance") and not points and len(
                segments
            ) == 1 and not others:
                self._set_status(
                    "{} with an axis takes one point. Select the point to "
                    "measure, or clear the axis to dimension the segment.".format(
                        _constraint_label(kind)
                    )
                )
                return
            if kind in ("AlignX", "AlignY", "AlignZ") and not (
                segments or others
            ):
                if len(points) == 1:
                    self._set_status(
                        "Align X/Y/Z works between two points. For one point "
                        "and the {} axis, use Coincident or Distance.".format(name)
                    )
                    return
            normals = [("Arc", index) for index in self.selected_arcs]
            normals.extend(("Circle", index) for index in self.selected_circles)
            if kind in ("Parallel", "Perpendicular", "Angle"):
                if normals and not points and not segments and len(normals) == 1:
                    self._apply_axis_normal(kind, normals[0], axis)
                    return
                if normals and (points or segments or len(normals) > 1):
                    self._set_status(
                        "With an axis, select one circle or arc for its plane "
                        "normal, or one segment for its direction."
                    )
                    return
                if not (points or segments or others):
                    self._set_status(
                        "Select one segment to hold it {} the {} axis, or one "
                        "circle or arc for its plane normal.".format(
                            {
                                "Parallel": "parallel to",
                                "Perpendicular": "perpendicular to",
                                "Angle": "at an angle to",
                            }[kind],
                            name,
                        )
                    )
                    return
                if not (points or others) and len(segments) == 1:
                    self._apply_axis_segment(kind, segments[0], axis)
                    return
            if kind == "Lock" and not (
                points or segments or others or self.selected_bsplines
            ):
                self._set_status("The {} axis is fixed already.".format(name))
                return

        if (
            self.selected_axis is None
            and kind in ("Parallel", "Perpendicular")
            and not self.selected_origin
        ):
            # A segment and a circle: Perpendicular holds the line along the
            # circle's plane normal, Parallel holds it across the normal, so
            # both ends stay one distance from the plane.  An arc has ends only
            # where it meets the other element, so its joint rule stays with
            # Perpendicular.
            own_points = self._selected_element_points(
                [("Segment", index) for index in self.selected_segments]
                + [("Arc", index) for index in self.selected_arcs]
                + [("Circle", index) for index in self.selected_circles]
            )
            extra_points = any(
                point not in own_points for point in self.selected_points
            )
            if (
                not extra_points
                and not self.selected_arcs
                and len(self.selected_circles) == 1
                and len(self.selected_segments) == 1
            ):
                self._apply_plane_relation(
                    "ParallelPlane" if kind == "Parallel" else "PerpendicularPlane",
                    self.selected_segments[0],
                    self.selected_circles[0],
                )
                return
            if kind == "Perpendicular":
                if (
                    not extra_points
                    and not self.selected_circles
                    and len(self.selected_arcs) == 1
                    and len(self.selected_segments) == 1
                ):
                    elements = [
                        ("Arc", self.selected_arcs[0]),
                        ("Segment", self.selected_segments[0]),
                    ]
                    self._apply_joint_perpendicular(elements)
                    return
                if (
                    not extra_points
                    and not self.selected_circles
                    and not self.selected_segments
                    and len(self.selected_arcs) == 2
                ):
                    elements = [
                        ("Arc", self.selected_arcs[0]),
                        ("Arc", self.selected_arcs[1]),
                    ]
                    if self._joint_perpendicular_row(elements) is not None:
                        self._apply_joint_perpendicular(elements)
                        return

        if (
            self.selected_axis is None
            and kind in ("Parallel", "Perpendicular", "Angle")
            and (self.selected_arcs or self.selected_circles)
        ):
            elements = self._normal_pair_selection()
            if self.selected_points or self.selected_segments or self.selected_origin:
                if kind in ("Parallel", "Perpendicular") and self.selected_segments:
                    self._set_status(
                        "{} between a segment and a plane takes exactly one "
                        "segment and one circle: clear the other elements from "
                        "the selection.".format(_constraint_label(kind))
                    )
                else:
                    self._set_status(
                        "{} between plane normals takes exactly two circles or "
                        "arcs: clear the other elements from the selection.".format(
                            _constraint_label(kind)
                        )
                    )
                return
            if elements is None:
                self._set_status(
                    "{} between plane normals takes exactly two circles or "
                    "arcs.".format(_constraint_label(kind))
                )
                return
            self._apply_element_normal(kind, elements)
            return

        if kind == "Coincident" and self._coincident_on_element(points):
            return

        # Most buttons add one constraint; Lock adds one per element and hands
        # the whole list to the common add below.
        rows = None
        collinear = False
        if kind in ("Coincident", "Distance", "AlignX", "AlignY", "AlignZ"):
            length_of_segment = kind == "Distance" and not points and len(segments) == 1
            if length_of_segment:
                # A selected line is dimensioned by its length, the way the 2D
                # sketcher does it: the constraint is between its two ends.
                points = list(core.segment_points(self.obj, segments[0]))
            if len(points) != 2 or points.count(core.ORIGIN) > 1:
                if kind == "Distance":
                    self._set_status(
                        "Distance/Length takes one segment, for its length, "
                        "or two points, for the distance between them."
                    )
                else:
                    self._set_status(
                        "Select exactly two points for {}.".format(
                            _constraint_label(kind)
                        )
                    )
                return
            constraint = {"type": kind, "refs": points}
            if kind == "Distance":
                value = _distance(
                    self._ref_position(points[0]), self._ref_position(points[1])
                )
                title, prompt = "3D distance", "Distance between the two points:"
                if length_of_segment:
                    # The button promises a length, so ask for one.
                    title, prompt = "Length", "Length of the selected segment:"
                value, accepted, name, expression = self._ask_dimension(
                    kind, value, title, prompt
                )
                if not accepted:
                    return
                if not self._check_constraint_metadata(kind, name, expression):
                    return
                constraint["value"] = float(value)
                if name:
                    constraint["name"] = name
                if expression:
                    constraint["expression"] = expression
        elif kind == "Symmetric":
            self._apply_symmetric(points, segments, self.selected_axis)
            return
        elif kind in ("Parallel", "Perpendicular"):
            if len(segments) != 2:
                self._set_status(
                    "Select exactly two segments for {}.".format(
                        _constraint_label(kind)
                    )
                )
                return
            constraint = {"type": kind, "refs": list(segments)}
        elif kind == "EqualLength":
            elements = [("Segment", index) for index in self.selected_segments]
            elements.extend(("Arc", index) for index in self.selected_arcs)
            elements.extend(("Circle", index) for index in self.selected_circles)
            elements = list(dict.fromkeys(elements))
            if len(elements) < 2:
                self._set_status(
                    "Equal takes two or more segments, arcs or circles: select "
                    "at least two."
                )
                return
            constraint = self._equal_constraint(elements)
            if constraint is None:
                return
        elif kind == "Angle":
            if (
                len(segments) == 1
                and not self.selected_arcs
                and not self.selected_circles
                and self.selected_axis is None
                and not self.selected_origin
                and core.radial_clock_info(self.obj, segments[0]) is not None
            ):
                own = set(core.segment_points(self.obj, segments[0]))
                if any(point not in own for point in points):
                    self._set_status(
                        "Clock angle uses the radial construction line: clear "
                        "the other points from the selection."
                    )
                    return
                self._apply_clock_angle(segments[0])
                return
            if len(segments) != 2:
                self._set_status("Select exactly two segments for Angle.")
                return
            corner = core.segment_angle(self.obj, segments[0], segments[1])
            kept_at = None
            if corner is not None:
                current = corner[0]
            else:
                kept = core.segment_corner(self.obj, segments[0], segments[1])
                if kept is not None:
                    # A fillet trimmed these arms away from a corner it kept:
                    # the angle at that point is the one the user means, and
                    # the row has to name it to be measured there.
                    current = kept[0]
                    kept_at = kept[1]
                else:
                    # Two lines without a common endpoint have no corner to
                    # measure at: the angle is held between their directions,
                    # and the row also aims them at one point.
                    current = core.segment_direction_angle(
                        self.obj, segments[0], segments[1]
                    )
                    if current is None:
                        self._set_status(
                            "Both segments need a length before the angle "
                            "between them can be set."
                        )
                        return
            value, accepted, name, expression = self._ask_dimension(
                "Angle", current, "Angle"
            )
            if not accepted:
                return
            if not self._check_constraint_metadata("Angle", name, expression):
                return
            constraint = {"type": kind, "refs": list(segments), "value": float(value)}
            if name:
                constraint["name"] = name
            if expression:
                constraint["expression"] = expression
            if kept_at is not None:
                constraint["corner"] = kept_at
        elif kind == "Tangent":
            elements = [("Segment", index) for index in self.selected_segments]
            elements.extend(("Arc", index) for index in self.selected_arcs)
            elements.extend(("Circle", index) for index in self.selected_circles)
            if len(elements) > 2:
                self._apply_endpoint_tangent_chain(elements)
                return
            if len(elements) != 2:
                self._set_status(
                    "Tangent takes two segments, arcs, circles, or a mix of "
                    "them, or a contiguous chain of segments and arcs: select "
                    "at least two elements."
                )
                return
            constraint = {
                "type": kind,
                "refs": [ref for _element, ref in elements],
                "kinds": [element for element, _ref in elements],
            }
            remote = any(element == "Circle" for element, _ref in elements)
            if remote:
                own_points = self._selected_element_points(elements)
                if any(reference not in own_points for reference in points):
                    self._set_status(
                        "Tangency uses the selected elements: clear the other "
                        "points from the selection."
                    )
                    return
                problem = core.tangent_remote_problem(self.obj, constraint)
                if problem is not None:
                    self._set_status(problem)
                    return
                if core.tangent_exists(
                    self.obj, constraint["refs"], constraint["kinds"]
                ):
                    self._set_status(
                        "Those two elements already have a Tangent constraint."
                    )
                    return
                mode = core.tangent_mode(self.obj, constraint)
                if mode is not None:
                    constraint["mode"] = mode
            else:
                corners = core.tangent_corners(self.obj, constraint)
                if corners is None:
                    # Dual purpose, as the 2D sketcher's Tangent button: two
                    # lines that do not meet at a joint are made collinear, so
                    # their endless lines lie on one line.
                    if not all(
                        element == "Segment" for element, _ref in elements
                    ):
                        self._set_status(
                            "Tangency needs a joint: the two selected elements "
                            "have to share one point, or their ends have to be "
                            "joined by a Coincident.  Make them meet first, "
                            "then constrain the joint."
                        )
                        return
                    own_points = self._selected_element_points(elements)
                    if any(reference not in own_points for reference in points):
                        self._set_status(
                            "Collinearity uses the two selected lines: clear "
                            "the other points from the selection."
                        )
                        return
                    pairs = [
                        core.segment_points(self.obj, index)
                        for _element, index in elements
                    ]
                    if set(pairs[0]) == set(pairs[1]):
                        self._set_status(
                            "Those two lines use the same two points: they "
                            "are the same line, so no constraint is needed."
                        )
                        return
                    lengths = [
                        core.segment_length(self.obj, index)
                        for _element, index in elements
                    ]
                    if any(
                        length is None or length < 1e-12 for length in lengths
                    ):
                        self._set_status(
                            "A line has no length, so it has no direction. "
                            "Move a point first."
                        )
                        return
                    if core.collinear_exists(self.obj, constraint["refs"]):
                        self._set_status(
                            "Those two lines already have a Collinear "
                            "constraint."
                        )
                        return
                    constraint = {
                        "type": "Collinear",
                        "refs": list(constraint["refs"]),
                    }
                    collinear = True
                elif any(reference not in corners for reference in points):
                    self._set_status(
                        "Tangency works at the joint: clear the other points "
                        "from the selection."
                    )
                    return
                if not collinear:
                    if core.tangent_has_no_direction(self.obj, constraint):
                        self._set_status(
                            "One of those elements has no direction at the "
                            "joint (a segment of no length, or an arc whose "
                            "points are in a line), so it has no tangent "
                            "there.  Move a point first."
                        )
                        return
                    if core.tangent_exists(
                        self.obj, constraint["refs"], constraint["kinds"]
                    ):
                        self._set_status(
                            "Those two elements already have a Tangent "
                            "constraint."
                        )
                        return
        elif kind in core.SIZE_CONSTRAINTS:
            elements = [("Arc", index) for index in self.selected_arcs]
            elements.extend(("Circle", index) for index in self.selected_circles)
            if len(elements) != 1 or self.selected_segments:
                self._set_status(
                    "{} takes one arc or one circle: select just it.".format(
                        _constraint_label(kind)
                    )
                )
                return
            element, ref = elements[0]
            # The element's own points may be in the selection - dragging the
            # arc or circle selects them - but a point that is not on it says
            # the user meant something else.
            if element == "Arc":
                own = set(core.arcs(self.obj)[ref])
            else:
                own = set(core.circles(self.obj)[ref])
            if any(reference not in own for reference in points):
                self._set_status(
                    "{} works on one arc or one circle: clear the other "
                    "points from the selection.".format(_constraint_label(kind))
                )
                return
            radius = core.element_radius(self.obj, element, ref)
            if radius is None:
                self._set_status(
                    "That {} has no radius yet: {}.  Move a point first.".format(
                        "arc" if element == "Arc" else "circle",
                        "its three points are in a line"
                        if element == "Arc"
                        else "its rim point sits on its centre",
                    )
                )
                return
            current = radius if kind == "Radius" else 2.0 * radius
            row = core.size_row(self.obj, element, ref)
            existing_name = ""
            existing_expression = ""
            if row is not None:
                existing = core.constraints_of(self.obj)[row]
                existing_name = str(existing.get("name") or "").strip()
                existing_expression = str(existing.get("expression") or "").strip()
            value, accepted, name, expression = self._ask_dimension(
                kind,
                current,
                _constraint_label(kind),
                name=existing_name,
                expression=existing_expression,
                ignore_index=row,
            )
            if not accepted:
                return
            if float(value) <= 0.0:
                self._set_status(
                    "A {} has to be more than zero.".format(
                        _constraint_label(kind).lower()
                    )
                )
                return
            if not self._check_constraint_metadata(
                kind, name, expression, ignore_index=row
            ):
                return
            if row is not None:
                # A radius and a diameter are the same measurement, so pressing
                # the other button changes the row rather than adding a second
                # size for the solver to average.

                def change_size():
                    core.set_size_constraint(
                        self.obj,
                        row,
                        kind,
                        float(value),
                        keep_expression_property=bool(expression),
                    )
                    self._apply_metadata_to_row(
                        row,
                        name,
                        expression,
                        clear_name=True,
                        clear_expression=True,
                    )

                self._edit("Edit constraint", change_size)
                self._finish_edit()
                return
            constraint = {
                "type": kind,
                "refs": [ref],
                "kinds": [element],
                "value": float(value),
            }
            if name:
                constraint["name"] = name
            if expression:
                constraint["expression"] = expression
        elif kind == "Lock":
            # One Lock per element, so each can be removed on its own; core
            # decides which points an element is and which are already held.
            # A selection that is already locked is unlocked by the same press.
            if not (
                self.selected_points
                or self.selected_segments
                or self.selected_arcs
                or self.selected_circles
                or self.selected_bsplines
            ):
                if self.selected_origin:
                    self._set_status("The sketch origin is already fixed.")
                else:
                    self._set_status(
                        "Select a point, a segment, an arc, a circle or a "
                        "B-spline to lock or unlock."
                    )
                return
            count, locked = self._edit(
                "Toggle lock",
                lambda: core.toggle_lock(
                    self.obj,
                    points,
                    self.selected_segments,
                    self.selected_arcs,
                    self.selected_circles,
                    bspline_indices=self.selected_bsplines,
                ),
            )
            self._finish_edit()
            if locked:
                return
            if count:
                self._set_note(
                    "Lock removed: {} point{} unlocked.".format(
                        count, "" if count == 1 else "s"
                    )
                )
            else:
                self._set_status("No point was locked or unlocked.")
            return
        else:
            self._set_status("Unknown constraint {}.".format(kind))
            return

        if rows is None:
            rows = [constraint]
        for row in rows:
            if row.get("type") in core.SET_REF_KINDS:
                # These references are a set, so they are stored the same
                # however they were picked; the origin stays last, as it reads.
                row["refs"] = sorted(
                    row["refs"], key=lambda ref: (ref == core.ORIGIN, ref)
                )
        before = len(core.constraints_of(self.obj))
        self._edit(
            "Add constraint",
            lambda: [core.add_constraint(self.obj, row) for row in rows],
        )
        self._finish_edit()
        if (
            collinear
            and len(core.constraints_of(self.obj)) > before
            and self.obj.SolvedOK
        ):
            self._set_note(
                "Collinear added: the two lines lie on one endless line."
            )
        if (
            kind == "EqualLength"
            and len(core.constraints_of(self.obj)) > before
            and self.obj.SolvedOK
        ):
            added = core.constraints_of(self.obj)[-1]
            measure = (
                "length" if added.get("type") == "EqualLength" else "radius"
            )
            self._set_note(
                "{} added: the selected elements share one {}.".format(
                    core.constraint_text(added, self.obj), measure
                )
            )
        if (
            len(core.constraints_of(self.obj)) > before
            and self.obj.SolvedOK
            and kind in ("Angle", "Perpendicular")
            and len(segments) == 2
        ):
            added = core.constraints_of(self.obj)[-1]
            if (
                added.get("corner") is None
                and core.segment_angle(self.obj, segments[0], segments[1]) is None
            ):
                # The aim is invisible: say whether this pair got one, so a
                # pair that is already tied into other geometry is not a
                # silent surprise.  A failed solve keeps its own message.
                aims = bool(added.get("meet"))
                parallel = False
                if kind == "Angle":
                    try:
                        parallel = (
                            abs(
                                math.sin(
                                    math.radians(float(added.get("value")))
                                )
                            )
                            <= 1e-9
                        )
                    except (TypeError, ValueError):
                        parallel = False
                    if parallel:
                        aims = False
                text = core.constraint_text(added, self.obj)
                if parallel:
                    self._set_note(
                        "{} added: parallel lines have no single point of "
                        "convergence.".format(text)
                    )
                elif aims:
                    self._set_note(
                        "{} added: the two lines aim at one common point.".format(
                            text
                        )
                    )
                else:
                    self._set_note(
                        "{} added: the lines are already tied into other "
                        "geometry, so only their directions are held.".format(
                            text
                        )
                    )
    def _apply_axis_point(self, kind, point, axis):
        """Tie one point to an origin axis: on it, or at a distance from it."""
        name = "XYZ"[axis]
        if point == core.ORIGIN:
            self._set_status(
                "The sketch origin lies on every axis: select a point of the "
                "geometry."
            )
            return
        current = core.point_axis_distance(self.obj, point, axis)
        if kind == "Coincident":
            if current < 1e-9:
                self._set_status(
                    "Point {} is already on the {} axis.".format(point + 1, name)
                )
                return
            constraint = {"type": "OnAxis", "refs": [point], "axis": axis}
            self._edit(
                "Add constraint", lambda: core.add_constraint(self.obj, constraint)
            )
            self._finish_edit()
            return
        # One distance per point and axis: pressing the button again asks for
        # the value it already has and changes it, instead of adding a second
        # measurement for the solver to average.
        rows = [
            row
            for row, existing in enumerate(core.constraints_of(self.obj))
            if existing.get("type") == "AxisDistance"
            and list(existing.get("refs") or []) == [point]
            and core.constraint_axis(existing) == name
        ]
        value = current
        existing_name = ""
        existing_expression = ""
        if rows:
            existing = core.constraints_of(self.obj)[rows[0]]
            value = float(existing.get("value") or 0.0)
            existing_name = str(existing.get("name") or "").strip()
            existing_expression = str(existing.get("expression") or "").strip()
        value, accepted, constraint_name, expression = self._ask_dimension(
            "Distance",
            value,
            "Distance to the {} axis".format(name),
            "Distance from point {} to the axis:".format(point + 1),
            name=existing_name,
            expression=existing_expression,
            ignore_index=rows[0] if rows else None,
        )
        if not accepted:
            return
        if not self._check_constraint_metadata(
            "AxisDistance",
            constraint_name,
            expression,
            ignore_index=rows[0] if rows else None,
        ):
            return
        if rows:

            def change_axis_distance():
                core.set_constraint_value(
                    self.obj,
                    rows[0],
                    float(value),
                    keep_expression_property=bool(expression),
                )
                self._apply_metadata_to_row(
                    rows[0],
                    constraint_name,
                    expression,
                    clear_name=True,
                    clear_expression=True,
                )

            self._edit("Edit constraint", change_axis_distance)
        else:
            constraint = {
                "type": "AxisDistance",
                "refs": [point],
                "axis": axis,
                "value": float(value),
            }
            if constraint_name:
                constraint["name"] = constraint_name
            if expression:
                constraint["expression"] = expression
            self._edit(
                "Add constraint", lambda: core.add_constraint(self.obj, constraint)
            )
        self._finish_edit()

    def _normal_pair_selection(self):
        """Two selected circles or arcs as ``(subject, reference)``, or ``None``.

        The first one picked turns; the second is its reference.  The order is
        the one the clicks made, so a circle can turn against an arc as readily
        as the other way round.
        """
        chosen = {
            ("Arc", index) for index in self.selected_arcs
        } | {("Circle", index) for index in self.selected_circles}
        elements = [entry for entry in self.selection_order if entry in chosen]
        if len(elements) != 2:
            return None
        return elements

    def _endpoint_tangent_chain(self, elements):
        """The joints along one contiguous chain of segments and arcs.

        Returns ``(pairs, problem)``.  *pairs* is a list of adjacent element
        pairs in chain order, one per joint, or ``None`` with a message when
        the selection is not one unbroken chain of ends.  Two elements meet at
        an end when they share it, or when a Coincident joins their ends.  A
        circle has no ends, so it is not part of a chain, and a joint at an
        arc's middle point is not an endpoint joint.
        """
        elements = list(dict.fromkeys(elements))
        if any(kind == "Circle" for kind, _index in elements):
            return None, (
                "Endpoint tangency takes a contiguous chain of segments and "
                "arcs: clear the circles from the selection."
            )
        if any(kind not in ("Segment", "Arc") for kind, _index in elements):
            return None, (
                "Endpoint tangency takes a contiguous chain of segments and "
                "arcs: clear the other elements from the selection."
            )
        ordered = sorted(
            elements,
            key=lambda element: (
                ("Segment", "Arc").index(element[0]),
                int(element[1]),
            ),
        )
        pairs = core.segments(self.obj)
        triples = core.arcs(self.obj)
        other_elements = (
            "Endpoint tangency takes a contiguous chain of segments and arcs: "
            "clear the other elements from the selection."
        )
        ends = {}
        for kind, index in ordered:
            try:
                if kind == "Segment":
                    ends[(kind, index)] = tuple(
                        int(point) for point in pairs[index]
                    )
                else:
                    triple = triples[index]
                    ends[(kind, index)] = (int(triple[0]), int(triple[2]))
            except (IndexError, TypeError, ValueError):
                return None, other_elements

        neighbours = {element: [] for element in ordered}
        for slot, first in enumerate(ordered):
            for second in ordered[slot + 1 :]:
                row = {
                    "type": "Tangent",
                    "refs": [first[1], second[1]],
                    "kinds": [first[0], second[0]],
                }
                corners = core.tangent_corners(self.obj, row)
                if corners is None:
                    continue
                first_corner, second_corner = corners
                if (
                    first_corner not in ends[first]
                    or second_corner not in ends[second]
                ):
                    continue
                neighbours[first].append((second, first_corner))
                neighbours[second].append((first, second_corner))

        not_contiguous = (
            "Endpoint tangency needs a contiguous chain: each selected segment "
            "or arc must meet its neighbour at an end, with no gaps or branches."
        )
        if any(not neighbours[element] for element in ordered):
            return None, not_contiguous
        if any(len(neighbours[element]) > 2 for element in ordered):
            return None, not_contiguous
        for element in ordered:
            if len(neighbours[element]) == 2:
                corners = [
                    corner for _neighbour, corner in neighbours[element]
                ]
                if corners[0] == corners[1]:
                    return None, not_contiguous
        seen = set()
        stack = [ordered[0]]
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            for neighbour, _corner in neighbours[current]:
                if neighbour not in seen:
                    stack.append(neighbour)
        if len(seen) != len(ordered):
            return None, not_contiguous

        starts = [
            element for element in ordered if len(neighbours[element]) == 1
        ]
        start = starts[0] if starts else ordered[0]
        chain = [start]
        joints = []
        previous = None
        current = start
        while len(chain) < len(ordered):
            options = [
                (neighbour, corner)
                for neighbour, corner in neighbours[current]
                if neighbour != previous
            ]
            if not options:
                return None, not_contiguous
            neighbour, _corner = min(
                options,
                key=lambda item: (
                    ("Segment", "Arc").index(item[0][0]),
                    int(item[0][1]),
                ),
            )
            joints.append((current, neighbour))
            chain.append(neighbour)
            previous, current = current, neighbour
        if any(
            neighbour == start for neighbour, _corner in neighbours[current]
        ):
            joints.append((current, start))
        return joints, None

    def _apply_endpoint_tangent_chain(self, elements):
        """Hold each joint of a contiguous chain of segments and arcs tangent."""
        elements = list(dict.fromkeys(elements))
        if self.selected_origin or self.selected_axis is not None:
            self._set_status(
                "Tangency works on the selected chain: clear the origin and "
                "axes from the selection."
            )
            return
        own_points = self._selected_element_points(elements)
        if any(point not in own_points for point in self._point_refs()):
            self._set_status(
                "Tangency works on the selected chain: clear the other points "
                "from the selection."
            )
            return
        joints, problem = self._endpoint_tangent_chain(elements)
        if problem is not None:
            self._set_status(problem)
            return
        rows = [
            {
                "type": "Tangent",
                "refs": [first[1], second[1]],
                "kinds": [first[0], second[0]],
            }
            for first, second in joints
        ]
        for row in rows:
            if core.tangent_has_no_direction(self.obj, row):
                self._set_status(
                    "One of those elements has no direction at the joint (a "
                    "segment of no length, or an arc whose points are in a "
                    "line), so it has no tangent there.  Move a point first."
                )
                return
        missing = [
            row
            for row in rows
            if not core.tangent_exists(self.obj, row["refs"], row["kinds"])
        ]
        if not missing:
            self._set_status(
                "Those elements already have a Tangent constraint at every "
                "joint."
            )
            return
        self._edit(
            "Add constraint",
            lambda: [core.add_constraint(self.obj, row) for row in missing],
        )
        self._finish_edit()

    def _joint_perpendicular_row(self, elements):
        """The joint row for *elements*, or ``None`` when they have no joint.

        Perpendicular at a joint is a property of the point the two elements
        share, or of the two points a Coincident joins, so a pair with neither
        has no place for the row.  The row itself is the solver's shape; this
        only checks that the pair the panel is about to use has the joint that
        shape needs.
        """
        constraint = {
            "type": "PerpendicularJoint",
            "refs": [index for _kind, index in elements],
            "kinds": [kind for kind, _index in elements],
        }
        if core.tangent_corners(self.obj, constraint) is None:
            return None
        return constraint

    def _apply_joint_perpendicular(self, elements):
        """Hold an arc and another element square where they meet.

        The joint is one point they share, or two points a Coincident joins, so
        the row uses the arc's tangent there: the other element is made square
        to it, which puts a segment along the arc's radius at that point.  Two
        arcs use their own tangents there.  A pair with no joint is refused: the
        solver has no point to choose, and turning one arc's plane square to
        the other's would move the geometry the user selected.
        """
        constraint = self._joint_perpendicular_row(elements)
        if constraint is None:
            self._set_status(
                "Perpendicular between an arc and another element needs one "
                "point they both use, or two ends joined by a Coincident. "
                "Two arcs that do not meet use their plane normals instead."
            )
            return
        if core.tangent_has_no_direction(self.obj, constraint):
            self._set_status(
                "The arc's points are in a line, or a segment has no length, "
                "so there is no tangent at the point they share."
            )
            return
        wanted = sorted(zip(constraint["kinds"], constraint["refs"]))
        for row in core.constraints_of(self.obj):
            if row.get("type") != "PerpendicularJoint":
                continue
            refs = list(row.get("refs") or [])
            kinds = list(row.get("kinds") or [])
            if sorted(zip(kinds, refs)) == wanted:
                self._set_status(
                    "Those elements already have a Perpendicular at their joint."
                )
                return

        def add_row():
            # A Perpendicular added before this joint rule was known was a
            # plane-normal row.  It still turns the arc out of its plane, so a
            # fresh press replaces it with the joint row for the same pair.
            rows = core.constraints_of(self.obj)
            for index in reversed(range(len(rows))):
                row = rows[index]
                refs = list(row.get("refs") or [])
                kinds = list(row.get("kinds") or [])
                if sorted(zip(kinds, refs)) != wanted:
                    continue
                if row.get("type") != "NormalAngleElement":
                    continue
                try:
                    value = float(row.get("value"))
                except (TypeError, ValueError):
                    value = None
                label = str(row.get("label") or "")
                if label == "Perpendicular" or (
                    value is not None and abs(value - 90.0) < 1e-9
                ):
                    core.remove_constraint(self.obj, index)
            core.add_constraint(self.obj, constraint)

        self._edit("Add constraint", add_row)
        self._finish_edit()

    def _apply_plane_relation(self, constraint_type, segment, circle):
        """Hold a segment square or parallel to a circle's plane.

        PerpendicularPlane runs the line along the plane normal, so its endless
        line pierces the plane.  ParallelPlane runs it across the normal, so
        both ends stay the same distance from the plane.  Both hold the
        direction only: the line keeps its length and can slide in the plane,
        or along the normal, and the circle is not turned.
        """
        relation = (
            "perpendicular"
            if constraint_type == "PerpendicularPlane"
            else "parallel"
        )
        if core.element_normal(self.obj, "Circle", circle) is None:
            self._set_status(
                "That circle has no plane to be {} to.".format(relation)
            )
            return
        try:
            start, end = core.segment_points(self.obj, segment)
            span = geometry.length(
                geometry.sub(
                    tuple(self.obj.Points[end]), tuple(self.obj.Points[start])
                )
            )
        except (IndexError, TypeError):
            return
        if span < 1e-9:
            self._set_status(
                "The segment has no length, so it has no direction to hold "
                "{} to the plane.".format(relation)
            )
            return
        constraint = {
            "type": constraint_type,
            "refs": [segment, circle],
            "kinds": ["Segment", "Circle"],
        }
        for row in core.constraints_of(self.obj):
            if row.get("type") != constraint_type:
                continue
            if list(row.get("refs") or []) == constraint["refs"] and list(
                row.get("kinds") or []
            ) == constraint["kinds"]:
                self._set_status(
                    "That segment is already {} to the plane of that "
                    "circle.".format(relation)
                )
                return
        self._edit(
            "Add constraint", lambda: core.add_constraint(self.obj, constraint)
        )
        self._finish_edit()

    def _apply_element_normal(self, kind, elements):
        """Hold one plane normal at an angle to another element's normal."""
        subject_kind, subject_index = elements[0]
        reference_kind, reference_index = elements[1]
        normal = core.element_normal(self.obj, subject_kind, subject_index)
        reference = core.element_normal(self.obj, reference_kind, reference_index)
        if normal is None:
            self._set_status(
                "The first arc's points are in a line, so it has no plane "
                "normal to angle."
            )
            return
        if reference is None:
            self._set_status(
                "The second arc's points are in a line, so it has no plane "
                "normal to angle against."
            )
            return
        constraint_name = ""
        expression = ""
        if kind == "Angle":
            current = math.degrees(geometry.angle_between(normal, reference))
            subject_name = "{}{}".format(subject_kind[0], subject_index + 1)
            reference_name = "{}{}".format(
                reference_kind[0], reference_index + 1
            )
            value, accepted, constraint_name, expression = self._ask_dimension(
                "Angle",
                current,
                "Angle between plane normals",
                "Angle between the two plane normals. {} turns; "
                "{} is the reference.".format(subject_name, reference_name),
            )
            if not accepted:
                return
            if not self._check_constraint_metadata(
                "NormalAngleElement", constraint_name, expression
            ):
                return
        else:
            value = 0.0 if kind == "Parallel" else 90.0
        constraint = {
            "type": "NormalAngleElement",
            "refs": [subject_index, reference_index],
            "kinds": [subject_kind, reference_kind],
            "value": float(value),
            "label": kind,
        }
        if constraint_name:
            constraint["name"] = constraint_name
        if expression:
            constraint["expression"] = expression
        if (
            core.normal_angle_target(
                self.obj, subject_kind, subject_index, extra=constraint
            )
            is None
        ):
            self._set_status(
                "Those angles cannot all hold on one plane normal. Change "
                "one of them."
            )
            return
        self._edit(
            "Add constraint", lambda: core.add_constraint(self.obj, constraint)
        )
        self._finish_edit()

    def _apply_axis_normal(self, kind, element, axis):
        """Hold a circle's or arc's plane normal against an origin axis.

        Parallel and Perpendicular are the 0° and 90° cases of the same row; an
        Angle asks for its own number.  A second row against another axis fixes
        the plane's direction completely, so one row per axis is enough and they
        can be added one at a time.
        """
        element_kind, index = element
        name = "XYZ"[axis]
        normal = core.element_normal(self.obj, element_kind, index)
        if normal is None:
            self._set_status(
                "The arc's points are in a line, so it has no plane normal to "
                "angle."
            )
            return
        constraint_name = ""
        expression = ""
        if kind == "Angle":
            unit = [0.0, 0.0, 0.0]
            unit[axis] = 1.0
            current = math.degrees(geometry.angle_between(normal, unit))
            value, accepted, constraint_name, expression = self._ask_dimension(
                "Angle",
                current,
                "Normal angle to the {} axis".format(name),
                "Angle between the plane normal and the {} axis, in "
                "degrees:".format(name),
            )
            if not accepted:
                return
            if not self._check_constraint_metadata(
                "NormalAngleAxis", constraint_name, expression
            ):
                return
        else:
            value = 0.0 if kind == "Parallel" else 90.0
        constraint = {
            "type": "NormalAngleAxis",
            "refs": [index],
            "kinds": [element_kind],
            "axis": axis,
            "value": float(value),
            "label": kind,
        }
        if constraint_name:
            constraint["name"] = constraint_name
        if expression:
            constraint["expression"] = expression
        if (
            core.normal_angle_target(
                self.obj, element_kind, index, extra=constraint
            )
            is None
        ):
            self._set_status(
                "Those angles cannot all hold on one plane normal. Change one "
                "of them."
            )
            return
        self._edit(
            "Add constraint", lambda: core.add_constraint(self.obj, constraint)
        )
        self._finish_edit()

    def _apply_axis_segment(self, kind, segment, axis):
        """Hold one segment against an origin axis."""
        name = "XYZ"[axis]
        if kind == "Angle":
            current = core.segment_axis_angle(self.obj, segment, axis)
            if current is None:
                self._set_status(
                    "The segment needs a length before its angle to the {} "
                    "axis can be set.".format(name)
                )
                return
            value, accepted, constraint_name, expression = self._ask_dimension(
                "Angle",
                current,
                "Angle to the {} axis".format(name),
                "Angle between the segment and the {} axis:".format(name),
            )
            if not accepted:
                return
            if not self._check_constraint_metadata(
                "AngleAxis", constraint_name, expression
            ):
                return
            constraint = {
                "type": "AngleAxis",
                "refs": [segment],
                "axis": axis,
                "value": float(value),
            }
            if constraint_name:
                constraint["name"] = constraint_name
            if expression:
                constraint["expression"] = expression
        else:
            constraint = {"type": kind + "Axis", "refs": [segment], "axis": axis}
        self._edit("Add constraint", lambda: core.add_constraint(self.obj, constraint))
        self._finish_edit()

    def _apply_plane_distance(self, kind):
        """Hold every point of the selection at one distance from one plane.

        The points are the selected points and the control points and ends of
        the selected elements: both ends of a segment, the start, middle and
        end of an arc, and the centre and rim points of a circle.  A point
        shared by several selected elements is held once.  The sketch plane is
        the fourth plane the panel measures from, and its distance runs along
        the sketch normal; 0 holds the points on the plane.
        """
        on_sketch = kind == "OnPlane"
        plane = (
            "the sketch plane"
            if on_sketch
            else "the {} plane".format(core.PLANE_DISTANCE[kind])
        )
        points = core.control_points(
            self.obj,
            self.selected_points,
            self.selected_segments,
            self.selected_arcs,
            self.selected_circles,
            bspline_indices=self.selected_bsplines,
        )
        if self.selected_origin and not points:
            self._set_status(
                "The sketch origin is on the sketch plane already."
                if on_sketch
                else "The sketch origin has a fixed distance to every plane."
            )
            return
        if not points:
            self._set_status(
                "Select one or more points, segments, arcs or circles to give "
                "them a distance from {}.".format(plane)
            )
            return
        # One distance per point and plane: asking again changes it.  A second
        # one - 5 and -5, say - could only average out, and the point would
        # fall back onto the plane instead of crossing it.
        existing = []
        for point in points:
            rows = core.find_constraints(self.obj, kind, [point])
            if rows:
                existing.append(rows[0])
        changing = len(existing) == len(points)
        first_existing = existing[0] if existing else None
        existing_name = ""
        existing_expression = ""
        if first_existing is not None:
            first_row = core.constraints_of(self.obj)[first_existing]
            value = float(first_row.get("value") or 0.0)
            existing_name = str(first_row.get("name") or "").strip()
            existing_expression = str(first_row.get("expression") or "").strip()
        else:
            value = self._plane_offset(kind, points[0])
        title = ("Change the distance " if changing else "Distance ") + (
            "from the sketch plane" if on_sketch else "to " + plane
        )
        value, accepted, constraint_name, expression = self._ask_dimension(
            kind,
            value,
            title,
            name=existing_name,
            expression=existing_expression,
            ignore_index=first_existing,
        )
        if not accepted:
            return
        if not self._check_constraint_metadata(
            kind,
            constraint_name,
            expression,
            ignore_index=first_existing,
        ):
            return

        def apply():
            saved_points = {
                index: tuple(float(c) for c in point)
                for index, point in enumerate(self.obj.Points)
            }
            saved_normals = core.circle_normals(self.obj)
            core.align_curves_for_plane(
                self.obj, kind, self.selected_arcs, self.selected_circles
            )
            core.set_plane_distances(
                self.obj,
                kind,
                points,
                float(value),
                keep_expression_property=bool(expression),
            )
            affected = []
            for point in dict.fromkeys(points):
                found = core.find_constraints(self.obj, kind, [point])
                if found:
                    affected.append(found[0])
            for position, row_index in enumerate(affected):
                self._apply_metadata_to_row(
                    row_index,
                    constraint_name if position == 0 else "",
                    expression,
                    clear_name=(position == 0),
                    clear_expression=True,
                )
            report = core.solve(self.obj, recompute=False)
            if not report.get("ok"):
                # A failed solve leaves the geometry as it was, including the
                # arcs and circles that were turned before it.
                core.set_points(self.obj, saved_points)
                core.set_circle_normals(self.obj, saved_normals)
            return report

        self._edit(
            "Edit constraint" if changing else "Add constraint",
            apply,
            solve=False,
        )
        self._finish_edit()
        # Say what the rows say, not the dialog's number again: a zero row
        # reads "on the sketch plane" and a nonzero one "5 from" it.
        rows = core.find_constraints(self.obj, kind, [points[0]])
        text = ""
        if rows:
            text = core.constraint_text(
                core.constraints_of(self.obj)[rows[0]], self.obj
            )
        status = text + "." if text else ""
        if len(points) > 1 and self.obj.SolvedOK:
            status = (
                status + " {} points held at this distance.".format(len(points))
            ).strip()
        if self.obj.SolverMessage:
            status = (status + " " + self.obj.SolverMessage).strip()
        self._set_status(status)

    def _plane_offset(self, kind, reference):
        """The signed distance a new row of *kind* starts from.

        A new distance row is offered the point's distance now, so pressing OK
        keeps it where it is.  The sketch plane is measured along its own
        normal; a global plane along the matching world axis.
        """
        position = self._ref_position(reference)
        if kind != "OnPlane":
            axis = core.PLANE_AXES[core.PLANE_DISTANCE[kind]]
            return float(position[axis])
        return core.sketch_plane_distance(self.obj, position)

    def _keep_corner_toggled(self, checked):
        """Save the keep-corner option for fillets and chamfers on the sketch."""
        core.set_keep_corner_option(self.obj, checked)

    def _redundant_toggled(self, checked):
        """Save the auto-remove option on the sketch."""
        core.set_auto_remove_redundants(self.obj, checked)

    def start_corner_tool(self, tool):
        """Start Fillet or Chamfer with a selection or as the active tool.

        Two selected segments apply at once, exactly as the old panel button
        did. With fewer selected, the tool stays active until two segments are
        clicked, as the 2D sketcher's Fillet and Chamfer do.
        """
        if self._closed or tool not in CORNER_TOOLS:
            return
        if self._box_select is not None:
            self._cancel_box_select()
        if len(self.selected_segments) >= 2:
            if self.tool is not None:
                self._set_tool(None)
            if tool == "fillet":
                self._apply_fillet()
            else:
                self._apply_chamfer()
            return
        if self.tool != tool:
            self._set_tool(tool)
        else:
            self._set_note(self._corner_prompt())

    def _apply_fillet(self):
        """Round the selected corner or chain of corners."""
        self._apply_corner_tool(
            "Fillet",
            "Radius:",
            core.fillet_limit,
            core.fillet_corner,
            core.fillet_chain_limit,
            core.fillet_chain,
        )

    def _apply_chamfer(self):
        """Cut the selected corner or chain of corners."""
        self._apply_corner_tool(
            "Chamfer",
            "Distance:",
            core.chamfer_limit,
            core.chamfer_corner,
            core.chamfer_chain_limit,
            core.chamfer_chain,
        )

    def _apply_corner_tool(
        self, name, measure, limit_of, reshape, limit_chain_of, reshape_chain
    ):
        """Ask for the size and let *reshape* rebuild the selected corner.

        Fillet and Chamfer differ only in what they ask for and what they build,
        so the selection check, the dialog, the undo step and the clean-up after
        the corner point disappears are shared here.
        """
        segments = list(self.selected_segments)
        if len(segments) < 2:
            self._set_status(
                "Select two connected segments to {}.".format(name.lower())
            )
            return
        if len(segments) == 2:
            limit, problem = limit_of(self.obj, segments[0], segments[1])
        else:
            limit, problem = limit_chain_of(self.obj, segments)
        if limit is None:
            self._set_status(problem)
            return
        value, accepted, constraint_name, expression = self._ask_with_units(
            name,
            name,
            measure,
            _corner_default(name, limit),
            1e-9,
            limit,
        )
        if not accepted:
            return
        metadata_kind = "Radius" if name == "Fillet" else "Distance"
        if not self._check_constraint_metadata(
            metadata_kind, constraint_name, expression
        ):
            return

        outcome = {}

        def action():
            before_valued = {
                (
                    row.get("type"),
                    tuple(row.get("refs") or []),
                    tuple(row.get("kinds") or []),
                )
                for row in core.constraints_of(self.obj)
                if row.get("type") in core.VALUE_CONSTRAINTS
            }
            keep_corner = (
                True
                if name == "Chamfer" and (constraint_name or expression)
                else None
            )
            if len(segments) == 2:
                ok, message = reshape(
                    self.obj,
                    segments[0],
                    segments[1],
                    value,
                    keep_corner=keep_corner,
                )
            else:
                ok, message = reshape_chain(
                    self.obj,
                    segments,
                    value,
                    keep_corner=keep_corner,
                )
            outcome["ok"] = ok
            outcome["message"] = message
            if ok and (constraint_name or expression):
                new_rows = []
                for index, row in enumerate(core.constraints_of(self.obj)):
                    if row.get("type") not in core.VALUE_CONSTRAINTS:
                        continue
                    key = (
                        row.get("type"),
                        tuple(row.get("refs") or []),
                        tuple(row.get("kinds") or []),
                    )
                    if key in before_valued:
                        continue
                    new_rows.append(index)
                if new_rows:
                    for position, row_index in enumerate(new_rows):
                        self._apply_metadata_to_row(
                            row_index,
                            constraint_name if position == 0 else "",
                            expression,
                            clear_name=False,
                            clear_expression=False,
                        )
                else:
                    outcome["metadata_missing"] = True
            return ok

        # The reshape builds the new geometry already at the size asked for.
        # On a fully constrained sketch the reshape solves itself, to confirm
        # and record that it is still fully constrained; any other sketch is
        # left unsolved, so the tool does not drag geometry that had nothing to
        # do with it.
        self._edit("{} corner".format(name), action, solve=False)
        if not outcome.get("ok"):
            self._set_status(
                outcome.get("message")
                or "The {} could not be applied.".format(name.lower())
            )
            return
        core.set_last_value(name, float(value))

        # The corner point is gone, so whatever was selected no longer means the
        # same thing: start the selection again.
        self.selected_points = []
        self.selected_segments = []
        self.selected_arcs = []
        self.selected_origin = False
        self._finish_edit()
        message = outcome.get("message") or "{}ed the corner.".format(name)
        if outcome.get("metadata_missing") and (constraint_name or expression):
            message = (
                message
                + " The {} has no size constraint to name or drive with an expression.".format(
                    name.lower()
                )
            ).strip()
        self._set_status(message)


def _moved(first, second):
    """Whether two points differ enough to say a snap moved the point."""
    return max(abs(float(first[axis]) - float(second[axis])) for axis in range(3)) > 1e-6


def _toggle(values, value):
    """Add *value* to *values* or remove it when it is already there.

    The order is the order things were picked in.  A constraint that has to know
    which point is which - Symmetric's third point is the symmetry point - reads
    it from here, as the 2D sketcher reads the order the selection was made in;
    everything that only wants a set sorts it for itself.
    """
    values = list(values)
    if value in values:
        values.remove(value)
    else:
        values.append(value)
    return values


def _corner_default(name, limit):
    """The size a fillet or chamfer dialog starts on.

    The value last typed for that tool, kept inside the corner's limit, or a
    quarter of the limit when nothing was typed yet.
    """
    stored = core.last_value(name)
    if stored is None:
        return max(limit * 0.25, 1e-9)
    return min(max(stored, 1e-9), max(limit, 1e-9))


def _distance(first, second):
    return math.sqrt(
        sum((float(first[index]) - float(second[index])) ** 2 for index in range(3))
    )


def _panel_alive(panel):
    """Whether a panel's widgets still exist (FreeCAD deletes them on close)."""
    try:
        form = getattr(panel, "form", None)
        if form is None:
            return False
        form.objectName()  # raises once Qt has deleted the C++ object
        return True
    except Exception:
        return False


def _set_editing(obj, editing):
    """Tell the view provider whether the sketch is open in its panel."""
    try:
        proxy = getattr(getattr(obj, "ViewObject", None), "Proxy", None)
        setter = getattr(proxy, "set_editing", None)
        if callable(setter):
            setter(bool(editing))
    except Exception:  # pragma: no cover - a deleted object or no GUI
        return


#: The panel that is open, if any: it is closed before another one opens.
_open_panel = None


def current_panel():
    """The open 3D sketch panel, or ``None``."""
    return _open_panel


def open_editor(obj):
    """Open (or replace) the editing panel for *obj*."""
    global _open_panel
    if obj is None:
        return None
    previous, _open_panel = _open_panel, None
    if previous is not None and _panel_alive(previous):
        # Closing it here rather than through the task view is what takes the
        # previous sketch's working planes out of the 3D view.
        previous.reject()
    if FreeCADGui.Control.activeDialog():
        FreeCADGui.Control.closeDialog()
    panel = SketchTaskPanel(obj)
    FreeCADGui.Control.showDialog(panel)
    panel.open()
    _open_panel = panel
    # The toolbar's Show plane and tool buttons have to match this panel: the
    # plane switch is kept by the view and the running tool by the panel.
    try:
        from . import commands

        commands._sync_show_plane_button()
        commands._sync_tool_buttons()
        commands._sync_construction_button()
    except Exception:  # pragma: no cover - no toolbar to tick
        pass
    return panel
