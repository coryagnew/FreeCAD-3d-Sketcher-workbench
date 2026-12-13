"""Register the 3D Sketch workbench.

FreeCAD's GUI imports this once at start-up.  The workbench holds the two
commands; the editing itself happens in the task panel that the commands open.
"""

from __future__ import annotations

import os

import FreeCAD
import FreeCADGui

# freecad/Sketch3D/init_gui.py -> addon root (three directories up)
_ADDON_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_ICON = os.path.join(_ADDON_ROOT, "Resources", "Icons", "Sketch3D.svg")

_COMMANDS = ["Sketch3D_Create", "Sketch3D_Edit"]

#: One toggle per global plane, in the plane's own colour, and the switch for
#: the working plane of the sketch being edited.
_PLANE_COMMANDS = ["Sketch3D_PlaneXY", "Sketch3D_PlaneXZ", "Sketch3D_PlaneYZ"]
_SHOW_PLANE_COMMANDS = ["Sketch3D_ShowPlane"]

#: One toggle per snap target: a global plane, an existing point, or the view.
_SNAP_COMMANDS = [
    "Sketch3D_SnapXY",
    "Sketch3D_SnapXZ",
    "Sketch3D_SnapYZ",
    "Sketch3D_SnapPoints",
    "Sketch3D_SnapView",
]


class Sketch3DWorkbench(FreeCADGui.Workbench):
    """Entry in the workbench selector for 3D sketches."""

    MenuText = "3D Sketch"
    ToolTip = (
        "Draw points, segments, arcs and circles in space and constrain them in "
        "three dimensions."
    )
    Icon = _ICON

    def Initialize(self):
        from . import commands  # noqa: F401  # importing registers the commands

        self.appendToolbar("3D Sketch", _COMMANDS)
        self.appendToolbar(
            "3D Sketch planes", _PLANE_COMMANDS + _SHOW_PLANE_COMMANDS
        )
        self.appendToolbar("3D Sketch snapping", _SNAP_COMMANDS)
        self.appendMenu(
            "3D Sketch",
            _COMMANDS + _PLANE_COMMANDS + _SHOW_PLANE_COMMANDS + _SNAP_COMMANDS,
        )

    def Activated(self):
        from . import commands

        # The plane and snap buttons show what the current sketch does.
        commands._sync_plane_buttons()
        commands._sync_show_plane_button()
        commands._sync_snap_buttons()

    def Deactivated(self):
        return

    def GetClassName(self):
        return "Gui::PythonWorkbench"


FreeCADGui.addWorkbench(Sketch3DWorkbench())

# A menu entry outside the workbench, so the command is reachable from any
# workbench through the global menu bar once this addon is loaded.
try:
    FreeCADGui.addCommand  # noqa: B018 - just checks the GUI is usable
except Exception:  # pragma: no cover - defensive
    FreeCAD.Console.PrintWarning("Sketch3D: the GUI is not available, skipping the menu.\n")
