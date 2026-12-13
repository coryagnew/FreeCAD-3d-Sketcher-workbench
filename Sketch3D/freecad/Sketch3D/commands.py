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
                "Show or hide the working plane: the sketch plane, its grid, "
                "and the world plane it lies on"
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
