"""Commands: create a 3D sketch, edit one, and the helpers both need."""

from __future__ import annotations

import os

import FreeCAD as App
import FreeCADGui
import Part
import pivy.coin as coin

try:  # FreeCAD 1.1+ ships Qt6; 1.0 and older ship Qt5.
    from PySide6 import QtGui, QtWidgets
except ImportError:  # pragma: no cover - depends on the FreeCAD build
    from PySide2 import QtGui, QtWidgets

#: Qt6 moved ``QAction`` from QtWidgets to QtGui; Qt5 keeps it in QtWidgets.
_ACTION = getattr(QtGui, "QAction", None) or getattr(QtWidgets, "QAction")

from . import core
from . import geometry
from . import taskpanel
from .viewprovider import ViewProviderSketch

#: freecad/Sketch3D/commands.py -> addon root (three directories up)
_ADDON_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_ICONS = os.path.join(_ADDON_ROOT, "Resources", "Icons")

CREATE_COMMAND = "Sketch3D_Create"
EDIT_COMMAND = "Sketch3D_Edit"
SHOW_PLANE_COMMAND = "Sketch3D_ShowPlane"
HELIX_COMMAND = "Sketch3D_Helix"
FILLET_COMMAND = "Sketch3D_Fillet"
CHAMFER_COMMAND = "Sketch3D_Chamfer"
EXTERNAL_COMMAND = "Sketch3D_ImportExternal"
EXTERNAL_TOOL = "external"
SILHOUETTE_COMMAND = "Sketch3D_CreateSilhouette"
SILHOUETTE_TOOL = "silhouette"
CONSTRUCTION_COMMAND = "Sketch3D_Construction"
GROUP_COMMAND = "Sketch3D_Group"
UNGROUP_COMMAND = "Sketch3D_Ungroup"
SCALE_COMMAND = "Sketch3D_Scale"
TRIMEX_COMMAND = "Sketch3D_Trimex"
KNOT_COMMAND = "Sketch3D_Knot"

#: Toolbar toggle per global plane, and the icon that carries that plane's colour.
PLANE_COMMANDS = {
    "XY": "Sketch3D_PlaneXY",
    "XZ": "Sketch3D_PlaneXZ",
    "YZ": "Sketch3D_PlaneYZ",
}
PLANE_ICONS = {
    "XY": "Sketch3DPlaneXY.svg",
    "XZ": "Sketch3DPlaneXZ.svg",
    "YZ": "Sketch3DPlaneYZ.svg",
}

#: Toolbar toggle per snap mode, and the icon that rings the snap target.
SNAP_COMMANDS = {
    "XY": "Sketch3D_SnapXY",
    "XZ": "Sketch3D_SnapXZ",
    "YZ": "Sketch3D_SnapYZ",
    "Points": "Sketch3D_SnapPoints",
    "View": "Sketch3D_SnapView",
}
SNAP_ICONS = {
    "XY": "Sketch3DSnapXY.svg",
    "XZ": "Sketch3DSnapXZ.svg",
    "YZ": "Sketch3DSnapYZ.svg",
    "Points": "Sketch3DSnapPoints.svg",
    "View": "Sketch3DSnapView.svg",
}
SNAP_TIPS = {
    "XY": "Land a clicked or dragged point on the global XY plane (z = 0)",
    "XZ": "Land a clicked or dragged point on the global XZ plane (y = 0)",
    "YZ": "Land a clicked or dragged point on the global YZ plane (x = 0)",
    "Points": "Land a clicked or dragged point exactly on an existing point or the origin",
    "View": (
        "Land a clicked point on the plane that faces the view, at the depth of "
        "the last point picked or drawn, or of the sketch origin"
    ),
}

#: Element creation tools, in toolbar order, as ``(tool id, menu label, name)``.
#: The command name is ``Sketch3D_<name>`` and the icon ``Sketch3D<name>.svg``:
#: the 2D Sketcher's geometry icon, with a red, green and blue three-arrow 3D
#: axes badge over it.
TOOLS = (
    ("polyline", "Polyline", "CreatePolyline"),
    ("line", "Line", "CreateLine"),
    ("arc", "Arc 3P", "CreateArc3P"),
    ("arc_centre", "Centre Arc", "CreateArcCentre"),
    ("circle", "Circle", "CreateCircle"),
    ("circle3", "Circle 3P", "CreateCircle3P"),
    ("point", "Point", "CreatePoint"),
)
TOOL_COMMANDS = {
    tool: "Sketch3D_" + name for tool, _label, name in TOOLS
}
TOOL_ICONS = {
    tool: "Sketch3D" + name + ".svg" for tool, _label, name in TOOLS
}
TOOL_LABELS = {tool: label for tool, label, _name in TOOLS}

#: Fillet and Chamfer moved from the task panel to the geometry toolbar.  Like
#: the element tools they are checkable and active while the panel is open;
#: with two segments selected they act at once, otherwise they wait for two
#: segment clicks.
CORNER_COMMANDS = {"fillet": FILLET_COMMAND, "chamfer": CHAMFER_COMMAND}
CORNER_ICONS = {
    "fillet": "Sketch3DFillet.svg",
    "chamfer": "Sketch3DChamfer.svg",
}

#: Constraint toolbar commands, one per entry of the panel's constraint tables:
#: kind -> command name ``Sketch3D_Constrain<kind>``.  The point constraints
#: toolbar holds the point based constraints (Distance/Length also measures a
#: segment); the line constraints toolbar holds the element constraints.
POINT_CONSTRAINT_COMMANDS = {
    kind: "Sketch3D_Constrain" + kind
    for kind, _label, _tip in taskpanel.POINT_CONSTRAINTS
}
LINE_CONSTRAINT_COMMANDS = {
    kind: "Sketch3D_Constrain" + kind
    for kind, _label, _tip in taskpanel.SEGMENT_CONSTRAINTS
}
CONSTRAINT_COMMANDS = {**POINT_CONSTRAINT_COMMANDS, **LINE_CONSTRAINT_COMMANDS}
CONSTRAINT_ICONS = {
    kind: "Sketch3DConstrain" + kind + ".svg" for kind in CONSTRAINT_COMMANDS
}
CONSTRAINT_SPECS = {
    kind: (label, tip)
    for kind, label, tip in (
        taskpanel.POINT_CONSTRAINTS + taskpanel.SEGMENT_CONSTRAINTS
    )
}

#: Tooltip of the Construction toggle, which shares the geometry toolbar.
CONSTRUCTION_TIP = (
    "Turn the selected points, segments, arcs, circles and helices into "
    "construction geometry, or back. With nothing selected this is the drawing "
    "mode: while "
    "it is on, new points, segments, arcs and circles are construction "
    "geometry. Construction geometry is drawn blue and dashed while the panel "
    "is open, is solved and constrained like the rest, and stays out of the "
    "sketch's shape, as in the 2D sketcher"
)

GROUP_TIP = (
    "Bind the selected points, segments, arcs, circles, helices and spirals into "
    "one rigid group. A helix or spiral brings its control points, radial helper "
    "lines and mother path or centre into the group. Its elements keep their "
    "relative positions, sizes and shapes, while the whole group stays free to "
    "move and turn in 3D until constraints hold it. Grouped geometry is drawn "
    "purple inside a dashed purple boundary."
)
UNGROUP_TIP = (
    "Delete the boundaries of the groups the selection touches. "
    "Every member of a touched group becomes independent geometry again."
)
TRIMEX_TIP = (
    "Extend or trim an open line, arc or B-spline at one of its end points. "
    "Select the element and its end point, or select just the end point. "
    "Enter a positive length in the floating dialog to extend it "
    "tangentially by that amount, or a negative length to trim it by that "
    "amount. A live preview shows the result before you apply it"
)
KNOT_TIP = (
    "Create a knot B-spline in free space, or edit the selected knot. Choose "
    "a simple overhand knot or a Monkey's Fist, then give its tightness "
    "factor, size and whether the ends are open. OK creates or updates the "
    "knot in one undo step. Double-click a knot in the view or element list "
    "to edit it"
)

#: FreeCAD's own view presets, used when the sketch plane is a world plane, so
#: the result is exactly what the navigation cube calls Top, Front and Right.
_STANDARD_VIEWS = (
    ((0.0, 0.0, 1.0), "viewTop"),
    ((0.0, 1.0, 0.0), "viewFront"),
    ((1.0, 0.0, 0.0), "viewRight"),
)

#: Candidates for the screen-up axis, most preferred first: a plane is looked at
#: with world Z pointing up where it can be, then Y, then X.
_UP_AXES = ((0.0, 0.0, 1.0), (0.0, 1.0, 0.0), (1.0, 0.0, 0.0))


def is_sketch(obj):
    """True for a ``Sketch3D`` document object."""
    return obj is not None and isinstance(getattr(obj, "Proxy", None), core.Sketch3D)


def current_sketch():
    """The selected 3D sketch, or the active one."""
    for obj in FreeCADGui.Selection.getSelection():
        if is_sketch(obj):
            return obj
        # Clicks land on the hidden Part feature that mirrors the sketch (it is
        # the one FreeCAD's own tools can take), so it counts as the sketch too.
        owner = core.sketch_of_carrier(obj)
        if owner is not None:
            return owner
    active = getattr(FreeCADGui.ActiveDocument, "ActiveView", None)
    obj = active.getActiveObject("Sketch3D") if active is not None else None
    return obj if is_sketch(obj) else None


def plane_from_selection():
    """Plane of the selected planar face, or the global XY plane."""
    for item in FreeCADGui.Selection.getSelectionEx():
        for sub_object in item.SubObjects:
            if isinstance(sub_object, Part.Face):
                normal = sub_object.normalAt(0, 0)
                if normal.Length > 1e-9:
                    normal.normalize()
                    return tuple(sub_object.CenterOfMass), tuple(normal)
    return (0.0, 0.0, 0.0), (0.0, 0.0, 1.0)


def create_sketch():
    """Create a sketch (on the selected face, if there is one) and edit it."""
    document = App.ActiveDocument or App.newDocument()
    origin, normal = plane_from_selection()

    document.openTransaction("Create 3D sketch")
    try:
        sketch = core.create(document, origin=origin, normal=normal)
        ViewProviderSketch(sketch.ViewObject)
    finally:
        document.commitTransaction()
    document.recompute()

    open_editor(sketch)
    return sketch


def open_editor(sketch):
    """Open the editing panel for *sketch*, looking straight at its plane."""
    if sketch is None:
        return None
    look_at_sketch(sketch)
    _sync_plane_buttons()
    _sync_snap_buttons()
    return taskpanel.open_editor(sketch)


def edit_sketch():
    sketch = current_sketch()
    if sketch is None:
        App.Console.PrintWarning(
            "Sketch3D: select a 3D sketch first, or create one.\n"
        )
        return None
    return open_editor(sketch)


# -- looking at the sketch plane ------------------------------------------------


def _active_view():
    """The active 3D view, or ``None`` without a GUI (console build)."""
    try:
        return FreeCADGui.ActiveDocument.ActiveView
    except Exception:  # no GUI document, or no view in it
        return None


def camera_rotation(normal):
    """The camera rotation that looks straight down *normal*.

    The camera is placed on the side the normal points to, so the plane is seen
    from the front, with the world Z axis up where the plane allows it.  Returns
    ``None`` for a normal that is not a usable direction.
    """
    normal = geometry.unit(tuple(normal))
    if geometry.length(normal) < 1e-9:
        return None
    for axis in _UP_AXES:
        up = geometry.sub(axis, geometry.scale(normal, geometry.dot(normal, axis)))
        if geometry.length(up) < 0.2:  # that axis is edge-on to this plane
            continue
        up = geometry.unit(up)
        right = geometry.unit(geometry.cross(up, normal))
        return App.Rotation(
            App.Vector(*right), App.Vector(*up), App.Vector(*normal), "ZXY"
        )
    return None


def look_at_sketch(sketch, view=None):
    """Turn the camera to look straight at the sketch plane (its top view)."""
    if view is None:
        view = _active_view()
    if view is None:
        return False
    try:
        normal = App.Vector(sketch.PlaneNormal)
    except (AttributeError, TypeError, ValueError):
        return False
    if normal.Length < 1e-9:
        return False
    normal.normalize()

    try:
        for axis, method in _STANDARD_VIEWS:
            if abs(normal.dot(App.Vector(*axis))) > 1.0 - 1e-6:
                getattr(view, method)()
                view.redraw()
                return True
        rotation = camera_rotation(tuple(normal))
        if rotation is None:
            return False
        # Set the camera itself rather than through the view wrapper, which
        # silently ignores an orientation while the view is not in front.
        view.getCameraNode().orientation.setValue(coin.SbRotation(*rotation.Q))
        view.redraw()
        return True
    except Exception as error:  # a refusing view must not break the command
        App.Console.PrintWarning(
            "Sketch3D: could not look at the sketch plane: {}\n".format(error)
        )
        return False


# -- global plane switches ------------------------------------------------------


def _state_sketch():
    """The sketch whose plane switches the toolbar shows the state of."""
    sketch = current_sketch()
    if sketch is not None:
        return sketch
    document = App.ActiveDocument
    for obj in (document.Objects if document is not None else []):
        if is_sketch(obj):
            return obj
    return None


def _action_checked(name):
    """Checked state of the toolbar button for the command *name*, or ``None``."""
    try:
        main = FreeCADGui.getMainWindow()
    except Exception:  # console build, or no main window yet
        return None
    if main is None:
        return None
    for action in main.findChildren(_ACTION):
        if action.objectName() == name:
            return bool(action.isChecked())
    return None


def _sync_toggle_buttons(commands, checked_for):
    """Tick the button of each command in *commands* as *checked_for* says."""
    try:
        main = FreeCADGui.getMainWindow()
    except Exception:  # console build, or no main window yet
        return
    if main is None:
        return
    actions = {action.objectName(): action for action in main.findChildren(_ACTION)}
    for value, name in commands.items():
        action = actions.get(name)
        if action is None:
            continue
        blocked = action.blockSignals(True)
        try:
            action.setChecked(bool(checked_for(value)))
        finally:
            action.blockSignals(blocked)


def _sync_plane_buttons():
    """Make the three toolbar buttons show which planes are actually drawn."""
    sketch = _state_sketch()
    _sync_toggle_buttons(
        PLANE_COMMANDS,
        lambda plane: True if sketch is None else core.plane_visible(sketch, plane),
    )


def _sync_show_plane_button():
    """Make the Show plane button show whether the plane is drawn."""
    panel = taskpanel.current_panel()
    _sync_toggle_buttons(
        {True: SHOW_PLANE_COMMAND},
        lambda _checked: panel is not None and panel.working_plane,
    )


def _sync_snap_buttons():
    """Make the five snap buttons show the mode the sketch snaps with."""
    sketch = _state_sketch()
    mode = core.snap_mode(sketch) if sketch is not None else core.SNAP_MODE
    _sync_toggle_buttons(SNAP_COMMANDS, lambda snap: mode == snap)


def _sync_tool_buttons():
    """Make the element, corner and import buttons show the running tool."""
    panel = taskpanel.current_panel()
    _sync_toggle_buttons(
        {
            **TOOL_COMMANDS,
            **CORNER_COMMANDS,
            EXTERNAL_TOOL: EXTERNAL_COMMAND,
            SILHOUETTE_TOOL: SILHOUETTE_COMMAND,
        },
        lambda tool: panel is not None and panel.tool == tool,
    )


def _sync_construction_button():
    """Make the Construction button show the panel's construction drawing mode."""
    panel = taskpanel.current_panel()
    _sync_toggle_buttons(
        {True: CONSTRUCTION_COMMAND},
        lambda _checked: panel is not None and panel.construction_mode,
    )


def set_snap_mode(mode):
    """Make every 3D sketch of the document snap to *mode*.

    The choice is kept for sketches created later, like the plane switches: a
    snap that was switched on does not come back off with the next sketch.
    Returns True when *mode* is one of the snaps, False otherwise.
    """
    if mode not in core.SNAP_MODES:
        return False
    core.SNAP_MODE = mode
    document = App.ActiveDocument
    for obj in (document.Objects if document is not None else []):
        if is_sketch(obj):
            core.set_snap_mode(obj, mode)
    _sync_snap_buttons()
    return True


def set_plane_visible(plane, visible):
    """Show or hide the global *plane* on every 3D sketch of the document.

    The choice is also kept for sketches created later, so a plane that was
    switched off does not come back with the next sketch.
    """
    plane = str(plane).upper()
    if plane not in core.PLANES:
        return False
    core.PLANE_VISIBILITY[plane] = bool(visible)
    document = App.ActiveDocument
    for obj in (document.Objects if document is not None else []):
        if is_sketch(obj):
            core.set_plane_visible(obj, plane, bool(visible))
    _sync_plane_buttons()
    return True


# -- commands -------------------------------------------------------------------


class CreateCommand:
    def GetResources(self):
        return {
            "MenuText": "Create 3D sketch",
            "ToolTip": (
                "Create a sketch that is editable and constrainable in three "
                "dimensions. Select a planar face first to sketch against it."
            ),
            "Pixmap": os.path.join(_ICONS, "Sketch3DCreate.svg"),
        }

    def IsActive(self):
        return True

    def Activated(self):
        create_sketch()


class EditCommand:
    def GetResources(self):
        return {
            "MenuText": "Edit 3D sketch",
            "ToolTip": "Edit the selected 3D sketch.",
            "Pixmap": os.path.join(_ICONS, "Sketch3DEdit.svg"),
        }

    def IsActive(self):
        return current_sketch() is not None

    def Activated(self):
        edit_sketch()


class HelixCommand:
    """Create a helix or flat spiral, or edit the selected one.

    The command belongs to the open sketch panel, like the plane and snap
    toggles: with a contiguous path selected it makes a path helix, with one
    point or nothing selected it makes a flat spiral, and with a helix selected
    it reopens the edit dialog.
    """

    def GetResources(self):
        return {
            "MenuText": "Helix/Spiral",
            "ToolTip": (
                "Create a helix along a selected contiguous path, or a flat "
                "spiral from a selected point or the origin. With a helix "
                "selected, edit its hand, pitch, radii and end conditions."
            ),
            "Pixmap": os.path.join(_ICONS, "Sketch3DHelix.svg"),
            "CmdType": "ForEdit",
        }

    def IsActive(self):
        return taskpanel.current_panel() is not None

    def Activated(self):
        panel = taskpanel.current_panel()
        if panel is not None:
            panel.start_helix_tool()


class CreateElementCommand:
    """Toolbar toggle that starts one element creation tool in the panel.

    The buttons used to live in the task panel and now sit on the geometry
    toolbar.  A button stays pressed while its tool runs, and pressing it again
    ends the tool, as the panel button did.
    """

    def __init__(self, tool):
        self.tool = tool

    def GetResources(self):
        return {
            "MenuText": TOOL_LABELS[self.tool],
            "ToolTip": taskpanel.tool_tip(self.tool),
            "Pixmap": os.path.join(_ICONS, TOOL_ICONS[self.tool]),
            "Checkable": True,
            # The tools draw into the sketch open in its task panel, and
            # FreeCAD greys out commands without this flag while one is open.
            "CmdType": "ForEdit",
        }

    def IsActive(self):
        return taskpanel.current_panel() is not None

    def Activated(self, index=None):
        panel = taskpanel.current_panel()
        if panel is None:
            return
        # FreeCAD passes the new checked state as *index*: make the panel tool
        # match it.  Without it, fall back to the panel's own toggle.
        if index is None:
            panel._set_tool(self.tool)
        elif index:
            if panel.tool != self.tool:
                panel._set_tool(self.tool)
        elif panel.tool == self.tool:
            panel._set_tool(self.tool)


class CornerCommand:
    """Toolbar toggle for Fillet or Chamfer, like the 2D sketcher's tools.

    With two or more segments selected the command acts on the corner or the
    whole chain at once.  With fewer it stays pressed while the panel waits
    for the two segment clicks; pressing it again, Escape or a right click ends
    it.  The button does not stay pressed after corners are shaped, so
    FreeCAD's check mark is synced to the panel.
    """

    def __init__(self, tool):
        self.tool = tool

    def GetResources(self):
        return {
            "MenuText": taskpanel.CORNER_LABELS[self.tool],
            "ToolTip": taskpanel.tool_tip(self.tool),
            "Pixmap": os.path.join(_ICONS, CORNER_ICONS[self.tool]),
            "Checkable": True,
            "CmdType": "ForEdit",
        }

    def IsActive(self):
        return taskpanel.current_panel() is not None

    def Activated(self, index=None):
        panel = taskpanel.current_panel()
        if panel is None:
            return
        if index is None:
            if panel.tool == self.tool:
                panel._end_tool()
            else:
                panel.start_corner_tool(self.tool)
        elif index:
            if panel.tool != self.tool:
                panel.start_corner_tool(self.tool)
        elif panel.tool == self.tool:
            panel._end_tool()
        # A selection-first press has already finished the corner, and a
        # cancelling press has ended the tool: show that on the button.
        _sync_tool_buttons()


class ImportExternalGeometryCommand:
    """Toolbar toggle for importing real edges, face outlines and vertices.

    With external geometry selected the command imports it at once and does
    not stay pressed.  With nothing selected it stays pressed while the panel
    waits for picks in the 3D view: FreeCAD's own selection chooses the real
    edge, face or vertex, and the panel imports it.  A second press, Escape or
    a right click ends the tool.  Whole solids and shells are refused.
    """

    def GetResources(self):
        return {
            "MenuText": "Import external geometry",
            "ToolTip": taskpanel.tool_tip(EXTERNAL_TOOL),
            "Pixmap": os.path.join(_ICONS, "Sketch3DExternal.svg"),
            "Checkable": True,
            "CmdType": "ForEdit",
        }

    def IsActive(self):
        return taskpanel.current_panel() is not None

    def Activated(self, index=None):
        panel = taskpanel.current_panel()
        if panel is None:
            return
        if index is None:
            panel.start_external_geometry()
        elif index:
            if panel.tool != EXTERNAL_TOOL:
                panel.start_external_geometry()
        elif panel.tool == EXTERNAL_TOOL:
            # The panel owns the cancel message and tool state; pressing the
            # active button again is the same as starting it a second time.
            panel.start_external_geometry()
        # A selection-first press has already finished the import, and a
        # cancelling press has ended the tool: show that on the button.
        _sync_tool_buttons()


class CreateSilhouetteCommand:
    """Toolbar toggle for projecting selected solids and faces to a silhouette.

    With solids or faces selected the command shows the silhouette preview at
    once.  With nothing selected it stays pressed and waits for picks in the
    3D view or the tree view.  A floating dialog lists every outline and hole
    so each can be kept or rejected before finalization.  A second press,
    Escape, a right click, Cancel or closing the dialog leaves the review
    without adding geometry.
    """

    def GetResources(self):
        return {
            "MenuText": "Create silhouette",
            "ToolTip": taskpanel.tool_tip(SILHOUETTE_TOOL),
            "Pixmap": os.path.join(_ICONS, "Sketch3DSilhouette.svg"),
            "Checkable": True,
            "CmdType": "ForEdit",
        }

    def IsActive(self):
        return taskpanel.current_panel() is not None

    def Activated(self, index=None):
        panel = taskpanel.current_panel()
        if panel is None:
            return
        if index is None:
            panel.start_silhouette()
        elif index:
            if panel.tool != SILHOUETTE_TOOL:
                panel.start_silhouette()
        elif panel.tool == SILHOUETTE_TOOL:
            panel.start_silhouette()
        # A selection-first press has already finished or cancelled the tool;
        # show that on the button.
        _sync_tool_buttons()


class ConstraintCommand:
    """Toolbar button that applies one constraint to the open panel's selection.

    The button does not stay pressed: it acts once on the current selection and
    reports the result in the panel's status line, like the old panel button.
    """

    def __init__(self, kind):
        self.kind = kind

    def GetResources(self):
        label, tip = CONSTRAINT_SPECS[self.kind]
        return {
            "MenuText": label,
            "ToolTip": tip,
            "Pixmap": os.path.join(_ICONS, CONSTRAINT_ICONS[self.kind]),
            # Constraints are applied while a sketch is being edited, and
            # FreeCAD greys out commands without this flag while one is open.
            "CmdType": "ForEdit",
        }

    def IsActive(self):
        return taskpanel.current_panel() is not None

    def Activated(self, index=None):
        panel = taskpanel.current_panel()
        if panel is not None:
            panel._apply_constraint(self.kind)


class ConstructionCommand:
    """Toolbar toggle for construction geometry, like the 2D Sketcher's.

    With a selection it turns the selected elements into construction geometry
    or back, and the button keeps showing the drawing mode.  With nothing
    selected it flips the drawing mode itself.
    """

    def GetResources(self):
        return {
            "MenuText": "Construction",
            "ToolTip": CONSTRUCTION_TIP,
            "Pixmap": os.path.join(_ICONS, "Sketch3DConstruction.svg"),
            "Checkable": True,
            # Construction is switched while a sketch is being edited, and
            # FreeCAD greys out commands without this flag while one is open.
            "CmdType": "ForEdit",
        }

    def IsActive(self):
        return taskpanel.current_panel() is not None

    def Activated(self, index=None):
        panel = taskpanel.current_panel()
        if panel is None:
            return
        # FreeCAD passes the new checked state of the toggle as *index*.  With
        # nothing selected that is the drawing mode; with a selection it is
        # left to the selection toggle and the sync below puts the check mark
        # back on the drawing mode.
        panel._construction_clicked(index)
        _sync_construction_button()


class GroupCommand:
    """Toolbar button that binds the selected geometry into one rigid group."""

    def GetResources(self):
        return {
            "MenuText": "Group",
            "ToolTip": GROUP_TIP,
            "Pixmap": os.path.join(_ICONS, "Sketch3DGroup.svg"),
            "CmdType": "ForEdit",
        }

    def IsActive(self):
        return taskpanel.current_panel() is not None

    def Activated(self):
        panel = taskpanel.current_panel()
        if panel is not None:
            panel.group_selection()


class ScaleCommand:
    """Toolbar button that opens the floating Scale dialog for a selection."""

    def GetResources(self):
        return {
            "MenuText": "Scale",
            "ToolTip": (
                "Scale the selected geometry about an anchor point, uniformly "
                "or by separate X, Y and Z factors, with a live preview. "
                "Any rigid group it touches scales whole"
            ),
            "Pixmap": os.path.join(_ICONS, "Sketch3DScale.svg"),
            "CmdType": "ForEdit",
        }

    def IsActive(self):
        return taskpanel.current_panel() is not None

    def Activated(self):
        panel = taskpanel.current_panel()
        if panel is not None:
            panel.scale_selection()


class TrimexCommand:
    """Toolbar button that opens the floating 3D Trimex dialog for a selection."""

    def GetResources(self):
        return {
            "MenuText": "3D Trimex",
            "ToolTip": TRIMEX_TIP,
            "Pixmap": os.path.join(_ICONS, "Sketch3DTrimex.svg"),
            "CmdType": "ForEdit",
        }

    def IsActive(self):
        return taskpanel.current_panel() is not None

    def Activated(self):
        panel = taskpanel.current_panel()
        if panel is not None:
            panel.trimex_selection()


class KnotCommand:
    """Toolbar button that opens the floating 3D Knot dialog."""

    def GetResources(self):
        return {
            "MenuText": "3D Knot",
            "ToolTip": KNOT_TIP,
            "Pixmap": os.path.join(_ICONS, "Sketch3DKnot.svg"),
            "CmdType": "ForEdit",
        }

    def IsActive(self):
        return taskpanel.current_panel() is not None

    def Activated(self):
        panel = taskpanel.current_panel()
        if panel is not None:
            panel.start_knot_tool()


class UngroupCommand:
    """Toolbar button that deletes the group boundaries a selection touches."""

    def GetResources(self):
        return {
            "MenuText": "Ungroup",
            "ToolTip": UNGROUP_TIP,
            "Pixmap": os.path.join(_ICONS, "Sketch3DUngroup.svg"),
            "CmdType": "ForEdit",
        }

    def IsActive(self):
        return taskpanel.current_panel() is not None

    def Activated(self):
        panel = taskpanel.current_panel()
        if panel is not None:
            panel.ungroup_selection()


class PlaneToggleCommand:
    """Toolbar toggle that shows or hides one global plane.

    The button and its icon carry the plane's pale colour, the colour its grid
    is drawn in; a plane-distance mark takes a deeper shade of the same mix, so
    its drop line stays readable over the grid.
    """

    plane = "XY"

    def GetResources(self):
        return {
            "MenuText": "{} plane".format(self.plane),
            "ToolTip": "Show or hide the global {} plane ({})".format(
                self.plane, core.PLANE_HINTS[self.plane]
            ),
            "Pixmap": os.path.join(_ICONS, PLANE_ICONS[self.plane]),
            "Checkable": True,
            # The planes are switched while a sketch is being edited, and FreeCAD
            # greys out commands without this flag while a task panel is open.
            "CmdType": "ForEdit",
        }

    def IsActive(self):
        return True

    def Activated(self, index=None):
        # FreeCAD passes the new checked state of the toggle as *index*; fall back
        # to the button itself, and to flipping the current state, without it.
        if index is not None:
            checked = bool(index)
        else:
            checked = _action_checked(PLANE_COMMANDS[self.plane])
            if checked is None:
                checked = not core.PLANE_VISIBILITY.get(self.plane, True)
        set_plane_visible(self.plane, checked)


class PlaneXYCommand(PlaneToggleCommand):
    plane = "XY"


class PlaneXZCommand(PlaneToggleCommand):
    plane = "XZ"


class PlaneYZCommand(PlaneToggleCommand):
    plane = "YZ"


class SnapToggleCommand:
    """Toolbar toggle that decides where a clicked or dragged point lands.

    The five make one choice rather than five independent switches: a point
    can only land in one place, so switching one on switches the others off,
    and pressing the active one turns snapping off again.
    """

    snap = "XY"

    def GetResources(self):
        return {
            "MenuText": "Snap {}".format(self.snap),
            "ToolTip": "{}. One snap at a time; press again to switch it off".format(
                SNAP_TIPS[self.snap]
            ),
            "Pixmap": os.path.join(_ICONS, SNAP_ICONS[self.snap]),
            "Checkable": True,
            # Snapping is used while a sketch is being edited, and FreeCAD greys
            # out commands without this flag while a task panel is open.
            "CmdType": "ForEdit",
        }

    def IsActive(self):
        return True

    def Activated(self, index=None):
        # FreeCAD passes the new checked state of the toggle as *index*; fall back
        # to the button itself, and to switching the mode on, without it.
        if index is not None:
            checked = bool(index)
        else:
            checked = _action_checked(SNAP_COMMANDS[self.snap])
            if checked is None:
                checked = core.SNAP_MODE != self.snap
        set_snap_mode(self.snap if checked else core.SNAP_MODES[0])


class SnapXYCommand(SnapToggleCommand):
    snap = "XY"


class SnapXZCommand(SnapToggleCommand):
    snap = "XZ"


class SnapYZCommand(SnapToggleCommand):
    snap = "YZ"


class SnapPointsCommand(SnapToggleCommand):
    snap = "Points"


class SnapViewCommand(SnapToggleCommand):
    snap = "View"


class ShowPlaneCommand:
    """Toolbar toggle for the working plane of the sketch being edited.

    The plane is drawn only while a 3D sketch is open in its task panel, so the
    button works on the open panel's sketch, and it is greyed out when no panel
    is open.  It changes the view alone: the sketch's ``ShowPlane`` and
    world-plane switches are left as they are, and no undo step is made.
    """

    def GetResources(self):
        return {
            "MenuText": "Show plane",
            "ToolTip": (
                "Show or hide the working plane: the sketch plane and its grid. "
                "The XY, XZ and YZ buttons control the world planes separately"
            ),
            "Pixmap": os.path.join(_ICONS, "Sketch3DShowPlane.svg"),
            "Checkable": True,
            # The plane exists only while a sketch is open for editing.
            "CmdType": "ForEdit",
        }

    def IsActive(self):
        return taskpanel.current_panel() is not None

    def Activated(self, index=None):
        panel = taskpanel.current_panel()
        if panel is None:
            return
        # FreeCAD passes the new checked state of the toggle as *index*; fall
        # back to the button itself, then to flipping the current state.
        if index is not None:
            checked = bool(index)
        else:
            checked = _action_checked(SHOW_PLANE_COMMAND)
            if checked is None:
                checked = not panel.working_plane
        panel.set_working_plane(checked)
        _sync_show_plane_button()


FreeCADGui.addCommand(SHOW_PLANE_COMMAND, ShowPlaneCommand())
FreeCADGui.addCommand(HELIX_COMMAND, HelixCommand())
FreeCADGui.addCommand(EXTERNAL_COMMAND, ImportExternalGeometryCommand())
FreeCADGui.addCommand(SILHOUETTE_COMMAND, CreateSilhouetteCommand())
FreeCADGui.addCommand(CONSTRUCTION_COMMAND, ConstructionCommand())
FreeCADGui.addCommand(GROUP_COMMAND, GroupCommand())
FreeCADGui.addCommand(UNGROUP_COMMAND, UngroupCommand())
FreeCADGui.addCommand(SCALE_COMMAND, ScaleCommand())
FreeCADGui.addCommand(TRIMEX_COMMAND, TrimexCommand())
FreeCADGui.addCommand(KNOT_COMMAND, KnotCommand())
for _tool, _command_name in TOOL_COMMANDS.items():
    FreeCADGui.addCommand(_command_name, CreateElementCommand(_tool))
del _tool, _command_name
for _tool, _command_name in CORNER_COMMANDS.items():
    FreeCADGui.addCommand(_command_name, CornerCommand(_tool))
del _tool, _command_name
for _kind, _command_name in CONSTRAINT_COMMANDS.items():
    FreeCADGui.addCommand(_command_name, ConstraintCommand(_kind))
del _kind, _command_name
FreeCADGui.addCommand(CREATE_COMMAND, CreateCommand())
FreeCADGui.addCommand(EDIT_COMMAND, EditCommand())
FreeCADGui.addCommand(PLANE_COMMANDS["XY"], PlaneXYCommand())
FreeCADGui.addCommand(PLANE_COMMANDS["XZ"], PlaneXZCommand())
FreeCADGui.addCommand(PLANE_COMMANDS["YZ"], PlaneYZCommand())
FreeCADGui.addCommand(SNAP_COMMANDS["XY"], SnapXYCommand())
FreeCADGui.addCommand(SNAP_COMMANDS["XZ"], SnapXZCommand())
FreeCADGui.addCommand(SNAP_COMMANDS["YZ"], SnapYZCommand())
FreeCADGui.addCommand(SNAP_COMMANDS["Points"], SnapPointsCommand())
FreeCADGui.addCommand(SNAP_COMMANDS["View"], SnapViewCommand())
