"""Register the 3D Sketch workbench.

FreeCAD's GUI imports this once at start-up.  The workbench holds the sketch,
geometry, plane and snap commands; the editing itself happens in the task panel
that the commands open.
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
        from . import commands  # importing registers the commands

        # The element creation tools come first, then the Construction toggle,
        # Group, Ungroup, Scale, 3D Trimex and 3D Knot, Helix/Spiral, Import
        # external geometry, Create silhouette, and the Fillet and Chamfer
        # corner tools.
        geometry_commands = [
            commands.TOOL_COMMANDS[tool] for tool in commands.TOOL_COMMANDS
        ] + [
            commands.CONSTRUCTION_COMMAND,
            commands.GROUP_COMMAND,
            commands.UNGROUP_COMMAND,
            commands.SCALE_COMMAND,
            commands.TRIMEX_COMMAND,
            commands.KNOT_COMMAND,
            commands.HELIX_COMMAND,
            commands.EXTERNAL_COMMAND,
            commands.SILHOUETTE_COMMAND,
            commands.FILLET_COMMAND,
            commands.CHAMFER_COMMAND,
        ]
        # The constraint buttons leave the task panel for their own two
        # toolbars: point constraints, then line (element) constraints.
        point_constraint_commands = list(
            commands.POINT_CONSTRAINT_COMMANDS.values()
        )
        line_constraint_commands = list(
            commands.LINE_CONSTRAINT_COMMANDS.values()
        )
        self.appendToolbar("3D Sketch", _COMMANDS)
        self.appendToolbar(
            "3D Sketch planes", _PLANE_COMMANDS + _SHOW_PLANE_COMMANDS
        )
        self.appendToolbar("3D Sketch snapping", _SNAP_COMMANDS)
        self.appendToolbar("3D Sketch geometry", geometry_commands)
        self.appendToolbar(
            "3D Sketch point constraints", point_constraint_commands
        )
        self.appendToolbar("3D Sketch line constraints", line_constraint_commands)
        self.appendMenu(
            "3D Sketch",
            _COMMANDS
            + geometry_commands
            + point_constraint_commands
            + line_constraint_commands
            + _PLANE_COMMANDS
            + _SHOW_PLANE_COMMANDS
            + _SNAP_COMMANDS,
        )

    def Activated(self):
        from . import commands

        # The plane and snap buttons show what the current sketch does, and the
        # tool and construction buttons show what the open panel is running.
        commands._sync_plane_buttons()
        commands._sync_show_plane_button()
        commands._sync_snap_buttons()
        commands._sync_tool_buttons()
        commands._sync_construction_button()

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
