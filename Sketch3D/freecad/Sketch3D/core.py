"""The ``Sketch3D`` document object.

A 3D sketch is deliberately *not* a ``Sketcher::SketchObject``: that object is
bound to a single 2D plane by design.  Here the geometry is a list of free
points in space plus segments that reference them, and "being a sketch" comes
from the constraints in :mod:`freecad.Sketch3D.solver`, which are solved in
three dimensions.

The object keeps a ``Part`` shape as well, so a finished sketch can be used by
any other Part tool (sweeps, pipes, lofts, ...).
"""

from __future__ import annotations

import copy
import math
import re

import FreeCAD as App
import Part

from . import expressions
from . import geometry
from . import helix
from . import quantity
from . import solver

#: Document object type.  The sketch keeps a ``Shape`` property of its own (see
#: ``_add_properties``) instead of being a ``Part::FeaturePython``: that type
#: brings a C++ view provider which draws the shape itself and which silently
#: ignores the Python scene the view provider registers, so the shape - stale
#: until the next recompute - would be drawn on top of the live sketch.  A Part
#: feature type is also what FreeCAD's Sketcher external geometry insists on;
#: binding the sketch first is the supported way around that (see README).
TYPE_ID = "App::FeaturePython"

#: Default label for new sketches.
DEFAULT_LABEL = "3D Sketch"

#: Reference to the sketch origin in constraint ``refs`` (the plane origin). It is
#: fixed: a constraint may use it, the solver never moves it.
ORIGIN = solver.ORIGIN

#: The global planes, in the order they are drawn.
PLANES = ("XY", "XZ", "YZ")

#: Constraint types whose ``refs`` are segment indices rather than point indices.
SEGMENT_KINDS = (
    "Parallel",
    "Collinear",
    "Perpendicular",
    "Angle",
    "ParallelAxis",
    "PerpendicularAxis",
    "AngleAxis",
)

#: Constraint types that keep one size of one element: a Radius, or a Diameter,
#: which is the same measurement held as twice the radius.  Their ``refs`` are
#: element indices and ``kinds`` says which list each is in, as for a Tangent.
SIZE_CONSTRAINTS = tuple(solver.SIZE_CONSTRAINTS)

#: Constraints whose ``refs`` name elements (with ``kinds``) rather than points:
#: they move down with an element that survives and go with one that is deleted.
ELEMENT_CONSTRAINTS = (
    (
        "Tangent",
        "ArcMid",
        "PerpendicularJoint",
        "PerpendicularPlane",
        "ParallelPlane",
        "EqualLength",
        "EqualRadius",
    )
    + SIZE_CONSTRAINTS
    + tuple(solver.NORMAL_CONSTRAINTS)
)

#: Constraints whose references are points, so the references move down with a
#: deleted point and go when it was one of them.  Segment constraints carry
#: segment indices, which their own callers remap.
POINT_REF_KINDS = (
    "Coincident",
    "Distance",
    "AlignX",
    "AlignY",
    "AlignZ",
    "Symmetric",
    "SymmetricAxis",
    "Lock",
    "OnPlane",
    "OnAxis",
    "AxisDistance",
) + tuple(solver.PLANE_DISTANCE)

#: Point constraints whose references are a set: which point was picked first
#: says nothing about them, so they are stored sorted - the origin last - and
#: read the same however they were selected.  Symmetric is the one point
#: constraint whose order carries meaning: its third reference is the point
#: between the other two.
SET_REF_KINDS = ("Coincident", "Distance", "AlignX", "AlignY", "AlignZ", "OnPlane")

#: The property holding the construction flags of each kind of geometry, one
#: flag per element, kept in step with the geometry as it is added and deleted.
CONSTRUCTION_PROPERTIES = {
    "Point": "ConstructionPoints",
    "Segment": "ConstructionSegments",
    "Arc": "ConstructionArcs",
    "Circle": "ConstructionCircles",
    "Ellipse": "ConstructionEllipses",
    "Helix": "ConstructionHelices",
    "BSpline": "ConstructionBSplines",
}

#: The property holding the rigid-group id of each element of each kind.  A
#: positive id names a group; 0 is ungrouped geometry.  One flag per element,
#: kept in step with the geometry as it is added and deleted, like construction.
GROUP_PROPERTIES = {
    "Point": "GroupPoints",
    "Segment": "GroupSegments",
    "Arc": "GroupArcs",
    "Circle": "GroupCircles",
    "Ellipse": "GroupEllipses",
    "Helix": "GroupHelices",
    "BSpline": "GroupBSplines",
}

#: Legacy property from older files: one permanent lock flag per point that
#: was set by an external geometry import.  Restore turns the flags into
#: visible Lock constraints; new imports use Lock constraints directly.
IMPORTED_LOCK_PROPERTY = "ImportedLockPoints"

#: Colour name of each global plane, as used in the toolbar and the labels: the
#: pale mix of the light of its two axes, the colour its grid is drawn in.
PLANE_HINTS = {"XY": "pale yellow", "XZ": "pale magenta", "YZ": "pale cyan"}

#: Object property that switches one global plane on or off.
PLANE_PROPERTY = "ShowPlane{}"

#: Link to the hidden Part feature that carries the sketch's shape.
CARRIER_PROPERTY = "ShapeObject"

#: Suffix of that Part feature's name.
CARRIER_SUFFIX = "_Shape"

#: The three mutually exclusive downgrade options in the Data tab.  Each one
#: turns the sketch into child Part features: one for each rigid group, each
#: contiguous set, or each coplanar set.
DOWNGRADE_TO_GROUPS = "DowngradeToGroups"
DOWNGRADE_TO_CONTIGUOUS = "DowngradeToContiguous"
DOWNGRADE_TO_COPLANAR = "DowngradeToCoplanar"
DOWNGRADE_PROPERTIES = (
    (DOWNGRADE_TO_GROUPS, "groups"),
    (DOWNGRADE_TO_CONTIGUOUS, "contiguous"),
    (DOWNGRADE_TO_COPLANAR, "coplanar"),
)
DOWNGRADE_MODE_BY_PROPERTY = dict(DOWNGRADE_PROPERTIES)
DOWNGRADE_OPTION_GROUP = "Downgrade options:"
DOWNGRADE_OBJECTS_PROPERTY = "DowngradeObjects"
DOWNGRADE_CHILD_TYPE = "Part::Feature"
DOWNGRADE_KINDS = ("Point", "Segment", "Arc", "Circle", "Ellipse", "Helix", "BSpline")
DOWNGRADE_CURVE_ORDER = ("Segment", "Arc", "Circle", "Ellipse", "BSpline", "Helix")
#: Properties whose change can change a downgrade partition.  Syncing from
#: ``onChanged`` keeps adding and removing children out of ``execute``.
DOWNGRADE_WATCHED_PROPERTIES = (
    "Points",
    "Segments",
    "Arcs",
    "Circles",
    "CircleNormals",
    "Ellipses",
    "Helices",
    "BSplines",
    "Constraints",
) + tuple(CONSTRUCTION_PROPERTIES.values()) + tuple(GROUP_PROPERTIES.values())
_DOWNGRADE_KIND_ORDER = {
    kind: rank for rank, kind in enumerate(DOWNGRADE_CURVE_ORDER + ("Point",))
}

#: Global planes a distance constraint can use, and the axis it is measured along.
PLANE_AXES = solver.PLANE_AXES
PLANE_DISTANCE = solver.PLANE_DISTANCE

#: Which global planes are drawn.  The plane toolbar buttons change this, so a
#: sketch created after a plane was switched off starts with it off as well.
PLANE_VISIBILITY = {name: True for name in PLANES}

#: The snap modes, as the snap toolbar names them.  One is active at a time: a
#: plane mode puts a placed or dragged point on that world plane, "Points" puts
#: it exactly on an existing point of the sketch, and "View" puts it on the
#: plane that faces the camera, at the depth of the last point picked or drawn
#: (or of the sketch origin when there is none).
SNAP_MODES = ("None", "XY", "XZ", "YZ", "Points", "View")

#: Snap to a global plane, and the coordinate that plane takes away.
SNAP_PLANES = PLANE_AXES

#: Snap to an existing point of the sketch.
SNAP_POINTS = "Points"

#: Snap to the plane that faces the current view, at the depth of the last
#: point picked or drawn, or of the sketch origin when there is no last point.
SNAP_VIEW = "View"

#: Object property holding one sketch's snap mode.
SNAP_PROPERTY = "SnapMode"

#: The snap mode new sketches start with; the snap toolbar changes it.
SNAP_MODE = "None"

#: Object property that keeps the corner of a fillet or chamfer as a
#: construction point.  The name is kept as it was so saved sketches keep their
#: setting.
KEEP_CORNER_PROPERTY = "KeepFilletCorner"

#: What a fillet or chamfer does when the sketch has no such property: keep
#: the corner.
KEEP_CORNER_DEFAULT = True

#: Object property that makes a new constraint the sketch already holds go away,
#: as the 2D sketcher's "Auto remove redundants" option does.
REDUNDANT_PROPERTY = "AutoRemoveRedundants"

#: What a new sketch does: remove at once a new constraint the sketch already
#: holds.
REDUNDANT_DEFAULT = True

#: Where the value each measure was last given is kept: FreeCAD's own user
#: parameters, so the next dialog starts there in any sketch and any file, and
#: after a restart.  A fillet radius and a chamfer distance each keep their own.
#: Distances, radii and diameters are measured as-is and are not kept.  The
#: tests point this at their own group.
LAST_VALUES_PATH = "User parameter:BaseApp/Preferences/Mod/Sketch3D/LastValues"

#: The measures that remember their last value.
LAST_VALUE_KEYS = ("Fillet", "Chamfer")

#: Measures older versions remembered.  They are measured as-is now, so only
#: their saved values are cleared.
_RETIRED_LAST_VALUE_KEYS = ("Distance", "Radius", "Diameter")

#: Stands in for the parameter store when FreeCAD has none, as a bare
#: interpreter has none.
_LAST_VALUES = {}

#: Where the task panel remembers whether the tool info text is open.  It
#: starts open the first time, then stays the way the user left it in every
#: sketch and after a restart.  The tests point this at their own group.
INSTRUCTIONS_OPEN_PATH = "User parameter:BaseApp/Preferences/Mod/Sketch3D/TaskPanel"

#: The key inside that parameter group.
INSTRUCTIONS_OPEN_KEY = "InstructionsOpen"

#: Stands in for the saved fold state when FreeCAD has no parameter store.
_INSTRUCTIONS_OPEN = True


class Sketch3D:
    """Scripted object holding the points, segments, constraints and plane."""

    def __init__(self, obj):
        obj.Proxy = self
        self._add_properties(obj)

    @staticmethod
    def _add_properties(obj):
        if not hasattr(obj, "Shape"):
            obj.addProperty(
                "Part::PropertyPartShape",
                "Shape",
                "Sketch",
                "Shape of the sketch, so other Part tools can use it",
            )
        if not hasattr(obj, "SingleWire"):
            obj.addProperty(
                "App::PropertyBool",
                "SingleWire",
                "Shape",
                "Join the shape into one wire: the elements must form one chain "
                "with no branch. With this on, a plain click in the 3D view "
                "selects the whole path; Ctrl keeps one element",
            )
            obj.SingleWire = False
        if not hasattr(obj, "SingleWireStatus"):
            obj.addProperty(
                "App::PropertyString",
                "SingleWireStatus",
                "Shape",
                "Result of the last SingleWire shape build",
            )
            obj.SingleWireStatus = ""
            try:
                # A result, not an input: read it, do not type in it, and do
                # not make the object recompute again when it is written.
                obj.setEditorMode("SingleWireStatus", 1)
                obj.setPropertyStatus("SingleWireStatus", "NoRecompute")
            except Exception:  # pragma: no cover - an older FreeCAD build
                pass
        if not hasattr(obj, "SingleWireLength"):
            obj.addProperty(
                "App::PropertyLength",
                "SingleWireLength",
                "Shape",
                "Total length of the one wire when SingleWire joins the sketch, "
                "or 0 when the sketch is not one wire",
            )
            obj.SingleWireLength = 0.0
            try:
                # A result, not an input: read it, do not type in it, and do
                # not make the object recompute again when it is written.
                obj.setEditorMode("SingleWireLength", 1)
                obj.setPropertyStatus("SingleWireLength", "NoRecompute")
            except Exception:  # pragma: no cover - an older FreeCAD build
                pass
        if not hasattr(obj, "Points"):
            obj.addProperty(
                "App::PropertyVectorList",
                "Points",
                "Sketch",
                "Free points of the sketch, in three dimensions",
            )
        if not hasattr(obj, "Segments"):
            obj.addProperty(
                "App::PropertyIntegerList",
                "Segments",
                "Sketch",
                "Segments as flattened point index pairs: i, j, i, j, ...",
            )
        if not hasattr(obj, "Arcs"):
            obj.addProperty(
                "App::PropertyIntegerList",
                "Arcs",
                "Sketch",
                "Arcs as flattened point index triples: start, middle, end, ...",
            )
        if not hasattr(obj, "Circles"):
            obj.addProperty(
                "App::PropertyIntegerList",
                "Circles",
                "Sketch",
                "Circles as flattened point index pairs: centre, rim, centre, rim, ...",
            )
        if not hasattr(obj, "CircleNormals"):
            obj.addProperty(
                "App::PropertyVectorList",
                "CircleNormals",
                "Sketch",
                "Plane normal of each circle, in the order of Circles",
            )
        if not hasattr(obj, "Ellipses"):
            obj.addProperty(
                "App::PropertyPythonObject",
                "Ellipses",
                "Sketch",
                "Ellipses and elliptical arcs: centre and axis point indices plus parameter range",
            )
            obj.Ellipses = []
        if not hasattr(obj, "Helices"):
            obj.addProperty(
                "App::PropertyPythonObject",
                "Helices",
                "Sketch",
                "Helixes and flat spirals, as a list of definition dictionaries",
            )
            obj.Helices = []
        if not hasattr(obj, "BSplines"):
            obj.addProperty(
                "App::PropertyPythonObject",
                "BSplines",
                "Sketch",
                "B-spline curves: pole point indices, degree, knots, weights and periodicity",
            )
            obj.BSplines = []
        for kind in ("Point", "Segment", "Arc", "Circle", "Ellipse", "Helix", "BSpline"):
            name = CONSTRUCTION_PROPERTIES[kind]
            if not hasattr(obj, name):
                obj.addProperty(
                    "App::PropertyBoolList",
                    name,
                    "Sketch",
                    "Which {}s are construction geometry: they are solved "
                    "like the rest, but left out of the sketch's shape".format(
                        kind.lower()
                    ),
                )
        for kind in ("Point", "Segment", "Arc", "Circle", "Ellipse", "Helix", "BSpline"):
            name = GROUP_PROPERTIES[kind]
            if not hasattr(obj, name):
                obj.addProperty(
                    "App::PropertyIntegerList",
                    name,
                    "Sketch",
                    "Rigid-group id of each {}: positive ids share one group, "
                    "0 is ungrouped".format(kind.lower()),
                )
                setattr(obj, name, [])
        if not hasattr(obj, "Constraints"):
            obj.addProperty(
                "App::PropertyPythonObject",
                "Constraints",
                "Sketch",
                "List of constraint dictionaries, see freecad.Sketch3D.solver",
            )
            obj.Constraints = expressions.NamedConstraints([])
        if not hasattr(obj, "PlaneOrigin"):
            obj.addProperty(
                "App::PropertyVector",
                "PlaneOrigin",
                "Plane",
                "Origin of the plane the sketch is drawn against",
            )
            obj.PlaneOrigin = App.Vector(0, 0, 0)
        if not hasattr(obj, "PlaneNormal"):
            obj.addProperty(
                "App::PropertyVector",
                "PlaneNormal",
                "Plane",
                "Normal of the plane the sketch is drawn against",
            )
            obj.PlaneNormal = App.Vector(0, 0, 1)
        if not hasattr(obj, "PlaneSize"):
            obj.addProperty(
                "App::PropertyLength",
                "PlaneSize",
                "Plane",
                "Edge length of the displayed sketch plane",
            )
            obj.PlaneSize = 100.0
        if not hasattr(obj, "GridSpacing"):
            obj.addProperty(
                "App::PropertyLength",
                "GridSpacing",
                "Plane",
                "Spacing of the displayed grid (0 hides it)",
            )
            obj.GridSpacing = 10.0
        if not hasattr(obj, "ShowPlane"):
            obj.addProperty(
                "App::PropertyBool", "ShowPlane", "Plane", "Show the sketch plane"
            )
            obj.ShowPlane = True
        if not hasattr(obj, "ShowGlobalPlanes"):
            obj.addProperty(
                "App::PropertyBool",
                "ShowGlobalPlanes",
                "Plane",
                "Show the three global plane grids",
            )
            obj.ShowGlobalPlanes = True
        _add_plane_properties(obj)
        _add_snap_property(obj)
        if not hasattr(obj, "ShowGrid"):
            obj.addProperty(
                "App::PropertyBool", "ShowGrid", "Plane", "Show the grid on the sketch plane"
            )
            obj.ShowGrid = True
        if not hasattr(obj, CARRIER_PROPERTY):
            obj.addProperty(
                "App::PropertyLink",
                CARRIER_PROPERTY,
                "Sketch",
                "Hidden Part feature that mirrors the shape, so FreeCAD's own\n"
                "tools (the Sketcher's external geometry) can take the sketch",
            )
        if not hasattr(obj, KEEP_CORNER_PROPERTY):
            obj.addProperty(
                "App::PropertyBool",
                KEEP_CORNER_PROPERTY,
                "Sketch",
                "Keep the corner as a construction point when a fillet or chamfer "
                "cuts it, so the constraints and dimensions that use it stay attached",
            )
            obj.KeepFilletCorner = KEEP_CORNER_DEFAULT
        if not hasattr(obj, "SolvedOK"):
            obj.addProperty(
                "App::PropertyBool", "SolvedOK", "Solver", "True when every constraint holds"
            )
            obj.SolvedOK = True
        if not hasattr(obj, "SolverMessage"):
            obj.addProperty(
                "App::PropertyString", "SolverMessage", "Solver", "Result of the last solve"
            )
            obj.SolverMessage = ""
        if not hasattr(obj, "DoF"):
            obj.addProperty(
                "App::PropertyInteger",
                "DoF",
                "Solver",
                "Coordinates the constraints still leave free (-1 before the first "
                "solve)",
            )
            obj.DoF = -1
        if not hasattr(obj, "FullyConstrained"):
            obj.addProperty(
                "App::PropertyBool",
                "FullyConstrained",
                "Solver",
                "True when the last solve left no degree of freedom, so nothing else "
                "can be constrained",
            )
            obj.FullyConstrained = False
        if not hasattr(obj, REDUNDANT_PROPERTY):
            obj.addProperty(
                "App::PropertyBool",
                REDUNDANT_PROPERTY,
                "Solver",
                "Remove a new constraint at once when the sketch already holds "
                "it, as the 2D sketcher's Auto remove redundants does",
            )
            obj.AutoRemoveRedundants = REDUNDANT_DEFAULT
        for name, mode in DOWNGRADE_PROPERTIES:
            if not hasattr(obj, name):
                obj.addProperty(
                    "App::PropertyBool",
                    name,
                    DOWNGRADE_OPTION_GROUP,
                    "Downgrade the sketch into child sub objects by {} "
                    "(only one downgrade option can be on at a time)".format(
                        mode if mode != "groups" else "rigid groups"
                    ),
                )
        if not hasattr(obj, DOWNGRADE_OBJECTS_PROPERTY):
            obj.addProperty(
                "App::PropertyLinkList",
                DOWNGRADE_OBJECTS_PROPERTY,
                DOWNGRADE_OPTION_GROUP,
                "Child sub objects made by the active downgrade option",
            )
            for status in ("Hidden", "NoRecompute"):
                try:
                    obj.setPropertyStatus(DOWNGRADE_OBJECTS_PROPERTY, status)
                except Exception:  # pragma: no cover - an older FreeCAD build
                    pass

    def note_redundant_removal(self):
        """Count a new constraint the sketch already held and dropped.

        The count is transient: the next solve reports it and starts again.
        """
        self._removed_redundants = getattr(self, "_removed_redundants", 0) + 1

    def take_removed_redundants(self):
        """How many redundant constraints were dropped since the last solve."""
        count = getattr(self, "_removed_redundants", 0)
        self._removed_redundants = 0
        return count

    # -- FeaturePython protocol ------------------------------------------------

    def execute(self, obj):
        self._in_execute = True
        try:
            sync_expressions(obj)
            shape, status, wire_length = _profile_shape_and_status(obj)
            obj.Shape = shape
            if hasattr(obj, "SingleWireStatus"):
                obj.SingleWireStatus = status
            if hasattr(obj, "SingleWireLength"):
                obj.SingleWireLength = wire_length
            carrier = shape_carrier(obj)
            if carrier is not None:
                try:
                    # The mirror keeps its edges in element order, so Edge<n> still
                    # names the same element there when SingleWire joins the shape.
                    carrier.Shape = (
                        compound_shape(obj) if shape.ShapeType == "Wire" else shape
                    )
                except Exception:  # pragma: no cover - a document being torn down
                    pass
            # Children are created and removed by onChanged, outside a
            # document recompute; execute only refreshes their shapes.
            self._apply_downgrade(obj, rebuild=False, allow_changes=False)
        finally:
            self._in_execute = False

    # -- sub-elements ----------------------------------------------------------

    def getSubObjects(self, obj, reason=0):
        """The segments, arcs, circles, ellipses, B-splines and helices as ``Edge1``, ... and the points as ``Vertex1``, ....

        Construction geometry is scaffolding, so it is not part of the shape and
        gets no name here; :func:`profile_shape` leaves it out for the same
        reason.  The panel still selects it, and it is still solved.
        """
        try:
            edges = (
                len(usable_segments(obj))
                + len(usable_arcs(obj))
                + len(usable_circles(obj))
                + len(usable_ellipses(obj))
                + len(usable_bsplines(obj))
                + len(usable_helices(obj))
            )
            names = ["Edge{}".format(index + 1) for index in range(edges)]
            names.extend(
                "Vertex{}".format(index + 1) for index in range(len(usable_points(obj)))
            )
        except Exception:  # the object is still being built
            return tuple()
        return tuple(names)

    def getSubObject(
        self, obj, subname, retType=0, matrix=None, transform=True, depth=0
    ):
        """Resolve a sub-element name of this sketch to its ``Part`` shape.

        ``Edge<n>`` is the n-th segment, then the n-th arc, then the n-th circle,
        then the n-th B-spline, then the n-th helix that carries an edge;
        ``Vertex<n>`` the n-th point, and the empty name the whole sketch.
        Other workbenches
        resolve references such as ``Sketch3D.Edge3`` through this, so the sketch
        geometry can be used as a reference elsewhere.

        Construction geometry has no name here, because it is not part of the
        shape; the panel still selects it, and it is still solved.
        """
        if matrix is None:
            matrix = App.Matrix()
        name = str(subname or "")
        shape = None
        try:
            points = [tuple(float(c) for c in point) for point in obj.Points]
        except Exception:  # the object is still being built
            return None
        if name.startswith("Edge"):
            try:
                index = int(name[4:]) - 1
            except ValueError:
                index = -1
            # Only the segments, arcs, circles, B-splines and helices that carry an edge have a name.
            pairs = usable_segments(obj)
            if 0 <= index < len(pairs):
                start, end = pairs[index]
                try:
                    shape = Part.makeLine(points[start], points[end])
                except Part.OCCError:
                    shape = None
            elif index >= len(pairs):
                usable = usable_arcs(obj)
                raw = index - len(pairs)
                if 0 <= raw < len(usable):
                    shape = _arc_shape(points, usable[raw])
                else:
                    circles = usable_circles(obj)
                    raw = index - len(pairs) - len(usable)
                    if 0 <= raw < len(circles):
                        centre, rim, normal = circles[raw]
                        shape = _circle_shape(points, (centre, rim), normal)
                    else:
                        ellipses = usable_ellipses(obj)
                        raw = index - len(pairs) - len(usable) - len(circles)
                        if 0 <= raw < len(ellipses):
                            shape = _ellipse_shape_from_profile(ellipses[raw])
                        else:
                            curves = usable_bsplines(obj)
                            raw = (
                                index
                                - len(pairs)
                                - len(usable)
                                - len(circles)
                                - len(ellipses)
                            )
                            if 0 <= raw < len(curves):
                                shape = _bspline_shape_from_profile(curves[raw])
                            else:
                                helices = usable_helices(obj)
                                raw = (
                                    index
                                    - len(pairs)
                                    - len(usable)
                                    - len(circles)
                                    - len(ellipses)
                                    - len(curves)
                                )
                                if 0 <= raw < len(helices):
                                    shape = _helix_shape(helices[raw])
        elif name.startswith("Vertex"):
            try:
                index = int(name[6:]) - 1
            except ValueError:
                index = -1
            row = point_of_vertex(obj, index)
            if row is not None:
                try:
                    shape = Part.Vertex(App.Vector(*points[row]))
                except Part.OCCError:
                    shape = None
        elif not name:
            shape = obj.Shape
        if shape is None:
            return None
        return (obj, matrix) if retType == 1 else (obj, matrix, shape)

    def onChanged(self, obj, prop):
        # The constraint list is a NamedConstraints so expressions can read
        # named constraints as attributes.  A plain list assigned by an older
        # file, an undo step or a script is wrapped again here.  Solving stays
        # explicit, so editing geometry never starts a solve loop of its own.
        if prop == "Constraints":
            current = obj.Constraints
            if not isinstance(current, expressions.NamedConstraints):
                if getattr(self, "_wrapping_constraints", False):
                    return
                self._wrapping_constraints = True
                try:
                    obj.Constraints = expressions.NamedConstraints(
                        list(current or [])
                    )
                finally:
                    self._wrapping_constraints = False
        elif prop in DOWNGRADE_MODE_BY_PROPERTY:
            self._apply_downgrade(
                obj,
                preferred=prop if bool(getattr(obj, prop, False)) else None,
                rebuild=True,
            )
            return
        elif prop in DOWNGRADE_WATCHED_PROPERTIES:
            if not getattr(self, "_in_execute", False):
                self._apply_downgrade(obj, rebuild=False)
            return
        if prop == "Constraints" and not getattr(self, "_in_execute", False):
            self._apply_downgrade(obj, rebuild=False)
        return

    def _apply_downgrade(
        self, obj, preferred=None, rebuild=False, allow_changes=True
    ):
        """Keep the downgrade checkboxes exclusive and their children in step."""
        if getattr(self, "_syncing_downgrade", False):
            return
        props = tuple(name for name, _mode in DOWNGRADE_PROPERTIES)
        if not hasattr(obj, DOWNGRADE_OBJECTS_PROPERTY) or not all(
            hasattr(obj, name) for name in props
        ):
            return
        if preferred is None and not rebuild:
            # Most edits happen with every downgrade option off; do not pay for
            # the sync on every point move in that common case.
            if not any(bool(getattr(obj, name, False)) for name in props):
                if not (getattr(obj, DOWNGRADE_OBJECTS_PROPERTY, None) or []):
                    return
        if preferred is not None and not bool(getattr(obj, preferred, False)):
            preferred = None
        if preferred is None:
            for name, _mode in DOWNGRADE_PROPERTIES:
                if bool(getattr(obj, name, False)):
                    preferred = name
                    break
        self._syncing_downgrade = True
        try:
            for name, _mode in DOWNGRADE_PROPERTIES:
                wanted = name == preferred
                if bool(getattr(obj, name, False)) != wanted:
                    setattr(obj, name, wanted)
            _sync_downgrade_objects(
                obj,
                mode=DOWNGRADE_MODE_BY_PROPERTY.get(preferred),
                rebuild=rebuild,
                allow_changes=allow_changes,
            )
        finally:
            self._syncing_downgrade = False

    def __getstate__(self):
        return None

    def __setstate__(self, state):
        return None

    def onDocumentRestored(self, obj):
        """Give a sketch made by an older version what it lacks."""
        self._add_properties(obj)
        if hasattr(obj, "SingleWireLength"):
            # A file saved before SingleWireLength existed has no saved value.
            # Take it from the restored wire shape so the Data tab is right
            # before the next recompute.
            try:
                shape = getattr(obj, "Shape", None)
                is_wire = bool(getattr(obj, "SingleWire", False)) and (
                    getattr(shape, "ShapeType", "") == "Wire"
                )
                obj.SingleWireLength = float(shape.Length) if is_wire else 0.0
            except Exception:  # pragma: no cover - a partial shape on restore
                obj.SingleWireLength = 0.0
        if not isinstance(obj.Constraints, expressions.NamedConstraints):
            _set_constraints(obj, constraints_of(obj))
        migrated_locks = _migrate_imported_locks(obj)
        expressions.prune_expression_properties(obj, constraints_of(obj))
        _prune_helix_expression_properties(obj, helices(obj))
        sync_expressions(obj)
        _migrate_tangent_senses(obj)
        if _migrate_kept_corner_angles(obj) or migrated_locks:
            # The repaired rows hold at the saved geometry, so one solve says
            # so: without it the file would still show the old conflict and
            # amber state until the user pressed Solve.
            solve(obj, recompute=False)
        self._apply_downgrade(obj, rebuild=False)
        _restore_view_provider(obj)


def _restore_view_provider(obj):
    """Ask the view code to attach the sketch view after a restore.

    The attach itself lives with the view provider.  A console build has no
    view to give the object, so there is no import and no work then.
    """
    if getattr(obj, "ViewObject", None) is None:
        return
    try:
        from .viewprovider import restore_view_provider

        restore_view_provider(obj)
    except Exception as error:  # pragma: no cover - a view that cannot attach
        App.Console.PrintWarning(
            "Sketch3D: could not restore the sketch view: {}\n".format(error)
        )


# -- geometry helpers ----------------------------------------------------------


def _arc_usable(points, triple):
    """Whether an arc entry can carry an edge: three distinct, valid points.

    ``Part.Arc`` refuses points that touch, and a line from a point to itself
    does not exist either, so such an arc has no edge at all.  Every edge name
    the sub-element list gives out has to match an edge that is really there,
    hence the filter.
    """
    if not all(0 <= ref < len(points) for ref in triple):
        return False
    start, middle, end = triple
    if len({start, middle, end}) != 3:
        return False
    for first, second in ((start, middle), (middle, end), (start, end)):
        if geometry.length(geometry.sub(points[first], points[second])) < 1e-12:
            return False
    return True


def _arc_shape(points, triple):
    """``Part`` shape of one arc, or the line it collapses to, or ``None``.

    ``Part.Arc`` refuses three points in one line, so a degenerate arc becomes
    the straight edge from its first to its last point: every arc entry then
    still yields exactly one edge, and the sub-element numbering cannot drift
    away from what ``build_shape`` made.
    """
    start, middle, end = triple
    try:
        return Part.Arc(
            App.Vector(*points[start]),
            App.Vector(*points[middle]),
            App.Vector(*points[end]),
        ).toShape()
    except (Part.OCCError, ValueError):
        pass
    try:
        return Part.makeLine(points[start], points[end])
    except (Part.OCCError, ValueError):
        return None


def _circle_radius(points, entry, normal):
    """The radius of one circle: how far its rim is from the centre in its plane.

    A rim point dragged off the circle's plane still sizes the circle by what is
    left of it in the plane, which is the radius the drawn edge has.
    """
    centre, rim = entry
    return geometry.circle_radius(points[centre], points[rim], normal)


def _circle_usable(points, entry, normal):
    """Whether a circle can carry an edge: two valid points and a real radius."""
    centre, rim = entry
    if not (0 <= centre < len(points) and 0 <= rim < len(points)):
        return False
    return _circle_radius(points, entry, normal) > MIN_EDGE_LENGTH


def _circle_shape(points, entry, normal):
    """``Part`` shape of one circle, or ``None`` when it has no radius."""
    centre, rim = entry
    radius = _circle_radius(points, entry, normal)
    if radius <= MIN_EDGE_LENGTH:
        return None
    try:
        return Part.Circle(
            App.Vector(*points[centre]), App.Vector(*normal), radius
        ).toShape()
    except (Part.OCCError, ValueError):  # pragma: no cover - a circle always builds
        return None


def _ellipse_profile(points, entry):
    """Resolved ellipse or elliptical arc from one stored entry, or ``None``.

    The stored points are the centre, a point at the end of one conjugate
    radius, and a point at the end of the other.  ``start`` and ``end`` are
    parameters around that basis; a closed ellipse runs the whole turn.
    """
    if not isinstance(entry, dict):
        return None
    try:
        centre = int(entry.get("center"))
        major = int(entry.get("major"))
        minor = int(entry.get("minor"))
        start = float(entry.get("start", 0.0))
        end = float(entry.get("end", 2.0 * math.pi))
    except (TypeError, ValueError, OverflowError):
        return None
    if not all(0 <= index < len(points) for index in (centre, major, minor)):
        return None
    if major == centre or minor == centre or major == minor:
        return None
    if not (math.isfinite(start) and math.isfinite(end)):
        return None
    closed = bool(entry.get("closed", False))
    if closed:
        start = 0.0
        end = 2.0 * math.pi
    elif abs(end - start) <= 1e-12:
        return None
    centre_point = tuple(float(c) for c in points[centre])
    u = geometry.sub(tuple(float(c) for c in points[major]), centre_point)
    v = geometry.sub(tuple(float(c) for c in points[minor]), centre_point)
    axes = geometry.ellipse_axes(u, v)
    if axes is None:
        return None
    if axes["major_radius"] <= MIN_EDGE_LENGTH or axes["minor_radius"] <= MIN_EDGE_LENGTH:
        return None
    return {
        "center_index": centre,
        "major_index": major,
        "minor_index": minor,
        "center": centre_point,
        "u": u,
        "v": v,
        "major_vector": axes["major"],
        "minor_vector": axes["minor"],
        "major_radius": axes["major_radius"],
        "minor_radius": axes["minor_radius"],
        "start": start,
        "end": end,
        "closed": closed,
    }


def _ellipse_usable(points, entry):
    """Whether an ellipse entry can carry an edge."""
    return _ellipse_profile(points, entry) is not None


def _ellipse_shape_from_profile(profile):
    """A real ``Part`` ellipse edge (or elliptical arc) for *profile*."""
    if profile is None:
        return None
    centre = App.Vector(*profile["center"])
    major = App.Vector(*profile["major_vector"])
    minor = App.Vector(*profile["minor_vector"])
    try:
        ellipse = Part.Ellipse(centre + major, centre + minor, centre)
        if profile["closed"]:
            return ellipse.toShape()
        ex = tuple(float(c) for c in ellipse.XAxis)
        ey = tuple(float(c) for c in ellipse.YAxis)
        major_radius = float(ellipse.MajorRadius)
        minor_radius = float(ellipse.MinorRadius)
        if major_radius <= MIN_EDGE_LENGTH or minor_radius <= MIN_EDGE_LENGTH:
            return None

        def alpha(parameter):
            offset = geometry.add(
                geometry.scale(profile["u"], math.cos(parameter)),
                geometry.scale(profile["v"], math.sin(parameter)),
            )
            x = geometry.dot(offset, ex) / major_radius
            y = geometry.dot(offset, ey) / minor_radius
            return math.atan2(y, x) % (2.0 * math.pi)

        first = alpha(profile["start"])
        last = alpha(profile["end"])
        shape = Part.ArcOfEllipse(ellipse, first, last).toShape()
        if profile["end"] < profile["start"]:
            shape = shape.reversed()
        return shape
    except (Part.OCCError, ValueError, ZeroDivisionError):
        return None


def _helix_usable(curve):
    """Whether a sampled helix can carry a B-spline edge."""
    if not curve or len(curve) < 2:
        return False
    distinct = 0
    previous = None
    for point in curve:
        try:
            current = tuple(float(c) for c in point)
        except (TypeError, ValueError):
            return False
        if previous is None or geometry.length(geometry.sub(current, previous)) > 1e-12:
            distinct += 1
        previous = current
    return distinct >= 2


#: Largest angle between the first and last sample steps of a closed helix for
#: its seam to count as smooth.  A turn has 36 samples, so a smooth seam turns
#: by about 10 degrees between its two chord steps; a corner turns far more.
_HELIX_SMOOTH_SEAM_ANGLE = math.radians(45.0)


def _helix_curve_vectors(curve):
    """Deduplicated ``App.Vector`` samples of one curve."""
    vectors = []
    for point in curve or ():
        vector = App.Vector(*(float(c) for c in point))
        if vectors and (vector - vectors[-1]).Length <= 1e-12:
            continue
        vectors.append(vector)
    return vectors


def _closed_helix_seam_kind(vectors):
    """``"smooth"``, ``"sharp"`` or ``None`` for a helix sample loop."""
    if len(vectors) < 5 or (vectors[0] - vectors[-1]).Length > 1e-6:
        return None
    before = vectors[-1] - vectors[-2]
    after = vectors[1] - vectors[0]
    if (
        before.Length > 1e-12
        and after.Length > 1e-12
        and before.dot(after)
        >= before.Length * after.Length * math.cos(_HELIX_SMOOTH_SEAM_ANGLE)
    ):
        return "smooth"
    return "sharp"


def _periodic_helix_edge(vectors):
    """Periodic C2 cubic B-spline edge through a closed sample loop."""
    ring = [(float(v.x), float(v.y), float(v.z)) for v in vectors[:-1]]
    poles = helix.closed_helix_poles(ring)
    if poles is None:
        return None
    try:
        spline = Part.BSplineCurve()
        count = len(poles)
        spline.buildFromPolesMultsKnots(
            [App.Vector(*pole) for pole in poles],
            [1] * (count + 1),
            [step / float(count) for step in range(count + 1)],
            True,
            3,
        )
        return spline.toShape()
    except (Part.OCCError, ValueError):
        return None


def _sharp_closed_helix_edge(vectors):
    """Clamped cubic B-spline edge for a closed helix with a corner seam.

    A long loop is resampled evenly to fit the closed-helix pole cap while
    keeping its seam point at both ends.  Raises HelixError when the reduced
    curve deviates from the original loop by more than the limit.
    """
    ring = [(float(v.x), float(v.y), float(v.z)) for v in vectors[:-1]]
    reduced = len(ring) + 3 > helix.MAX_CLOSED_HELIX_POLES
    if reduced:
        sample_count = helix.MAX_CLOSED_HELIX_POLES - 3
        while sample_count >= 4:
            samples = helix._closed_uniform_samples(ring, count=sample_count)
            if samples is None:
                return None
            targets = [App.Vector(*point) for point in samples]
            targets.append(targets[0])
            try:
                spline = Part.BSplineCurve()
                spline.interpolate(targets)
            except (Part.OCCError, ValueError):
                return None
            extra = spline.NbPoles - helix.MAX_CLOSED_HELIX_POLES
            if extra <= 0:
                break
            sample_count -= extra
        else:
            return None
    else:
        try:
            spline = Part.BSplineCurve()
            spline.interpolate(vectors)
        except (Part.OCCError, ValueError):
            return None
    if reduced:
        max_deviation = 0.0
        for point in ring:
            vec = App.Vector(*point)
            try:
                parameter = spline.parameter(vec)
                fitted = spline.value(parameter)
            except (Part.OCCError, ValueError):
                return None
            deviation = (fitted - vec).Length
            if deviation > max_deviation:
                max_deviation = deviation
        helix.check_closed_helix_deviation(max_deviation)
    return spline.toShape()


def _check_closed_helix_curve(curve):
    """Raise HelixError when a closed helix curve exceeds the pole fit limit."""
    vectors = _helix_curve_vectors(curve)
    kind = _closed_helix_seam_kind(vectors) if len(vectors) >= 5 else None
    if kind is None:
        return
    ring = [(float(v.x), float(v.y), float(v.z)) for v in vectors[:-1]]
    if kind == "smooth":
        helix.closed_helix_poles(ring)
    elif len(ring) + 3 > helix.MAX_CLOSED_HELIX_POLES:
        _sharp_closed_helix_edge(vectors)


def _helix_shape(curve):
    """``Part`` edge of one sampled helix, or ``None`` when it cannot build.

    A closed helix with a smooth seam becomes a periodic cubic B-spline with a
    C2 join at the seam, so its Frenet frame is continuous round the loop and
    ``Part::Sweep`` can close a profile sweep along it.  A closed helix with a
    sharp seam is a clamped B-spline that keeps the corner; both are capped at
    the closed-helix pole limit.  Other helices are clamped B-splines through
    their sample points.
    """
    if not _helix_usable(curve):
        return None
    vectors = _helix_curve_vectors(curve)
    if len(vectors) < 2:
        return None
    kind = _closed_helix_seam_kind(vectors) if len(vectors) >= 5 else None
    if kind == "smooth":
        try:
            edge = _periodic_helix_edge(vectors)
        except helix.HelixError:
            return None
        if edge is not None:
            return edge
    elif kind == "sharp":
        try:
            return _sharp_closed_helix_edge(vectors)
        except helix.HelixError:
            return None
    try:
        spline = Part.BSplineCurve()
        spline.interpolate(vectors)
        return spline.toShape()
    except (Part.OCCError, ValueError):
        try:
            return Part.BSplineCurve(vectors).toShape()
        except (Part.OCCError, ValueError):
            return None


def build_shape(
    points,
    segments,
    arcs=(),
    circles=(),
    construction_points=(),
    helices=(),
    bsplines=(),
    ellipses=(),
):
    """``Part`` shape for the sketch: a vertex per point, then one edge per segment.

    The vertices come first on purpose. A compound numbers the vertices of all
    its children in order, so with the edges first their endpoints take
    ``Vertex1``, ``Vertex2``, ... and ``Vertex3`` names an edge end instead of
    the third sketch point. Other workbenches resolve a sub-element name against
    this shape, so the numbering has to agree with ``getSubObjects`` and
    ``getSubObject``: ``Vertex<n>`` is the n-th point, ``Edge<n>`` the n-th
    segment that has an edge, then the n-th arc (*arcs* are ``(start, middle,
    end)`` point index triples, each becoming a real ``Part.Arc`` edge), then the
    n-th circle (*circles* are ``(centre, rim, normal)`` entries, each becoming
    a real ``Part.Circle`` edge), then the n-th ellipse (*ellipses* are ellipse
    profiles, each becoming a real ``Part.Ellipse`` or ``Part.ArcOfEllipse``
    edge), then the n-th B-spline (*bsplines* are pole
    profiles, each becoming a real ``Part.BSplineCurve`` edge), then the n-th
    helix (*helices* are sampled polylines or B-spline profiles).

    A segment whose points meet has no line to make, so it is left out here and
    gets no ``Edge`` name: the segments after it keep the numbering their edges
    really have, exactly as the arcs do.

    ``construction_points`` are point indices left out of the vertex list:
    construction geometry is scaffolding, so it is not part of the profile.
    """
    points = [tuple(float(c) for c in point) for point in points]
    vectors = [App.Vector(point) for point in points]
    hidden = set(int(index) for index in construction_points or ())
    shapes = []
    for index, vector in enumerate(vectors):
        if index in hidden:
            continue
        try:
            shapes.append(Part.Vertex(vector))
        except Part.OCCError:  # pragma: no cover - a vertex always builds
            continue
    for start, end in solver.segments_of(segments):
        if not _segment_usable(points, (start, end)):
            continue
        try:
            shapes.append(Part.makeLine(vectors[start], vectors[end]))
        except Part.OCCError:
            continue
    for triple in arcs or ():
        if not _arc_usable(vectors, triple):
            continue
        shape = _arc_shape(vectors, triple)
        if shape is not None:
            shapes.append(shape)
    for entry in circles or ():
        centre, rim, normal = entry
        if not _circle_usable(vectors, (centre, rim), normal):
            continue
        shape = _circle_shape(vectors, (centre, rim), normal)
        if shape is not None:
            shapes.append(shape)
    for profile in ellipses or ():
        shape = _ellipse_shape_from_profile(profile)
        if shape is not None:
            shapes.append(shape)
    for profile in bsplines or ():
        shape = _bspline_shape_from_profile(profile)
        if shape is not None:
            shapes.append(shape)
    for curve in helices or ():
        shape = _helix_shape(curve)
        if shape is not None:
            shapes.append(shape)
    if not shapes:
        return Part.Shape()
    return Part.makeCompound(shapes)


def _profile_geometry(obj):
    """The sketch's geometry without the construction parts.

    The points, the segments, the arcs, the circles and the indices of the
    construction points, in the shape ``build_shape`` and ``build_wire`` take.
    """
    point_flags = construction(obj, "Point")
    segment_flags = construction(obj, "Segment")
    arc_flags = construction(obj, "Arc")
    circle_flags = construction(obj, "Circle")
    kept_segments = [
        value
        for index, pair in enumerate(segments(obj))
        if not segment_flags[index]
        for value in pair
    ]
    kept_arcs = [
        triple for index, triple in enumerate(arcs(obj)) if not arc_flags[index]
    ]
    normals = circle_normals(obj)
    kept_circles = [
        (centre, rim, normals[index])
        for index, (centre, rim) in enumerate(circles(obj))
        if not circle_flags[index]
    ]
    kept_helices = usable_helices(obj)
    kept_bsplines = usable_bsplines(obj)
    ellipse_flags = construction(obj, "Ellipse")
    kept_ellipses = [
        profile
        for index, profile in enumerate(_ellipse_profiles(obj))
        if not ellipse_flags[index]
    ]
    hidden = [index for index, flag in enumerate(point_flags) if flag]
    return (
        obj.Points,
        kept_segments,
        kept_arcs,
        kept_circles,
        kept_helices,
        kept_bsplines,
        kept_ellipses,
        hidden,
    )


#: How close two element ends must be to count as one joint of a single wire.
SINGLE_WIRE_POINT_TOLERANCE = 1e-8

def _wire_chain_order(edges):
    """The edges as one chain in running order, or ``(None, False, reason)``.

    The check is geometric: a joint is one shared point, or two points a
    Coincident holds together, so the ends are matched by where they are.  At
    every joint exactly two edges have to meet, and the whole set has to be one
    open or closed chain with no branch.  The joint may be a sharp corner; the
    parts do not have to run on smoothly.  The edges come back oriented along
    that chain, which is the order ``Part.Wire`` needs: given a mixed list it
    can drop an edge.
    """
    if not edges:
        return None, False, "there is no edge to join"
    ends = []
    for index, edge in enumerate(edges):
        try:
            start = edge.valueAt(edge.FirstParameter)
            end = edge.valueAt(edge.LastParameter)
        except Exception:
            return None, False, "an edge has no end"
        ends.append((index, start))
        ends.append((index, end))
    clusters = []
    end_cluster = [0] * len(ends)
    for position, (piece, point) in enumerate(ends):
        for cluster_index, cluster in enumerate(clusters):
            if (point - cluster["point"]).Length <= SINGLE_WIRE_POINT_TOLERANCE:
                cluster["ends"].append(piece)
                break
        else:
            cluster_index = len(clusters)
            clusters.append({"point": point, "ends": [piece]})
        end_cluster[position] = cluster_index
    open_ends = []
    for cluster_index, cluster in enumerate(clusters):
        count = len(cluster["ends"])
        if count > 2:
            return None, False, "a joint has more than two edges (a branch)"
        if count == 1:
            open_ends.append(cluster_index)
    if len(open_ends) not in (0, 2):
        return None, False, "the elements do not form one chain"
    parents = list(range(len(edges)))

    def find(index):
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    for cluster in clusters:
        if len(cluster["ends"]) == 2:
            root = find(cluster["ends"][0])
            other = find(cluster["ends"][1])
            if root != other:
                parents[other] = root
    if len({find(index) for index in range(len(edges))}) != 1:
        return None, False, "the elements are in more than one piece"

    # Follow the chain from an open end, or all the way round from the first
    # edge when it closes on itself.
    if open_ends:
        current_cluster = open_ends[0]
        piece = clusters[current_cluster]["ends"][0]
    else:
        piece = 0
        current_cluster = end_cluster[1]
    ordered = []
    seen = set()
    while piece not in seen:
        seen.add(piece)
        start_cluster = end_cluster[2 * piece]
        finish_cluster = end_cluster[2 * piece + 1]
        if current_cluster == start_cluster:
            ordered.append(edges[piece])
            next_cluster = finish_cluster
        else:
            ordered.append(edges[piece].reversed())
            next_cluster = start_cluster
        candidates = [
            other
            for other in clusters[next_cluster]["ends"]
            if other != piece
        ]
        if not candidates:
            break
        if len(candidates) > 1:  # pragma: no cover - count > 2 already refused
            return None, False, "a joint has more than two edges (a branch)"
        piece = candidates[0]
        current_cluster = next_cluster
    if len(ordered) != len(edges):
        return None, False, "the elements are in more than one piece"
    return ordered, not open_ends, None


def element_chain(obj, kind, index):
    """Every segment and arc joined end to end to one element.

    A joint is a point shared by two ends, or two points tied by a Coincident
    constraint.  Only the start and end points of a segment or arc are joints;
    an arc's middle point is not one.  The chain can be open or a closed loop.
    A joint where three or more element ends meet is a fork: the chain stops
    there, so the clicked element's own branch is selected without crossing
    into another branch.

    Returns ``(chain, reason)``.  *chain* is a dict with sorted ``segments``
    and ``arcs`` lists, or ``None`` with a short reason why no chain was
    selected.
    """
    if kind not in ("Segment", "Arc"):
        return None, "a chain is made of segments and arcs"
    try:
        clicked_index = int(index)
    except (TypeError, ValueError):
        return None, "the element no longer exists"
    point_count = len(obj.Points)

    def is_point(ref):
        return 0 <= ref < point_count

    def is_ref(ref):
        return ref == ORIGIN or is_point(ref)

    parents = {}

    def find(point):
        root = point
        while parents.get(root, root) != root:
            root = parents[root]
        while point != root:
            parent = parents.get(point, point)
            parents[point] = root
            point = parent
        return root

    def union(first, second):
        first_root, second_root = find(first), find(second)
        if first_root != second_root:
            parents[second_root] = first_root

    for row in constraints_of(obj):
        if not isinstance(row, dict) or row.get("type") != "Coincident":
            continue
        refs = row.get("refs") or []
        if len(refs) != 2:
            continue
        try:
            first, second = int(refs[0]), int(refs[1])
        except (TypeError, ValueError):
            continue
        if is_ref(first) and is_ref(second):
            union(first, second)

    ends = {}
    for segment_index, entry in enumerate(segments(obj)):
        try:
            first, second = int(entry[0]), int(entry[1])
        except (IndexError, TypeError, ValueError):
            continue
        if is_point(first) and is_point(second):
            ends[("Segment", segment_index)] = (first, second)
    for arc_index, entry in enumerate(arcs(obj)):
        try:
            first, middle, last = int(entry[0]), int(entry[1]), int(entry[2])
        except (IndexError, TypeError, ValueError):
            continue
        if is_point(first) and is_point(middle) and is_point(last):
            ends[("Arc", arc_index)] = (first, last)

    clicked = (kind, clicked_index)
    if clicked not in ends:
        return None, "the element no longer exists"

    element_joints = {}
    joints = {}
    for element, (first, second) in ends.items():
        first_joint, second_joint = find(first), find(second)
        element_joints[element] = (first_joint, second_joint)
        joints.setdefault(first_joint, set()).add(element)
        joints.setdefault(second_joint, set()).add(element)

    chosen = {clicked}
    pending = [clicked]
    while pending:
        element = pending.pop()
        for joint in set(element_joints[element]):
            neighbours = joints[joint]
            if len(neighbours) > 2:
                # A fork ends this chain.  The other branches are separate
                # chains and are not swept into the selection.
                continue
            for neighbour in neighbours:
                if neighbour not in chosen:
                    chosen.add(neighbour)
                    pending.append(neighbour)

    return {
        "segments": sorted(
            element_index
            for element_kind, element_index in chosen
            if element_kind == "Segment"
        ),
        "arcs": sorted(
            element_index
            for element_kind, element_index in chosen
            if element_kind == "Arc"
        ),
    }, None


def build_wire(points, segments, arcs=(), circles=(), ellipses=()):
    """One ``Part.Wire`` through the sketch's elements, or ``(None, reason)``.

    The elements must form exactly one chain, open or closed, with no branch.
    A circle is a closed chain of its own, so it can be the only element of such
    a shape but cannot join a chain of segments and arcs.

    The reason is a short phrase for the user: it says why the elements were
    not joined, instead of leaving a compound shape without a word.
    """
    points = [tuple(float(c) for c in point) for point in points]
    vectors = [App.Vector(point) for point in points]
    edges = []
    for start, end in solver.segments_of(segments):
        if not _segment_usable(points, (start, end)):
            continue
        try:
            edges.append(Part.makeLine(vectors[start], vectors[end]))
        except Part.OCCError:
            return None, "a segment could not be made into an edge"
    for triple in arcs or ():
        if not _arc_usable(vectors, triple):
            continue
        shape = _arc_shape(vectors, triple)
        if shape is None:
            return None, "an arc could not be made into an edge"
        edges.append(shape)
    circle_edges = []
    for entry in circles or ():
        centre, rim, normal = entry
        if not _circle_usable(vectors, (centre, rim), normal):
            continue
        shape = _circle_shape(vectors, (centre, rim), normal)
        if shape is None:
            return None, "a circle could not be made into an edge"
        circle_edges.append(shape)
    for profile in ellipses or ():
        shape = _ellipse_shape_from_profile(profile)
        if shape is not None and profile.get("closed"):
            circle_edges.append(shape)
        elif shape is not None:
            edges.append(shape)
    if circle_edges:
        if edges or len(circle_edges) > 1:
            return None, "a circle cannot join a chain of other edges"
        try:
            wire = Part.Wire(circle_edges)
        except Part.OCCError:
            return None, "the circle could not be made into a wire"
        if len(wire.Edges) != 1 or not wire.isClosed():
            return None, "the circle did not close"
        return wire, ""
    if not edges:
        return None, "there is no edge to join"
    ordered, closed, problem = _wire_chain_order(edges)
    if problem is not None:
        return None, problem
    try:
        wire = Part.Wire(ordered)
    except (Part.OCCError, ValueError):
        return None, "the edges could not be joined into one wire"
    if len(wire.Edges) != len(edges):
        return None, "the edges could not be joined into one wire"
    # A joined chain has one vertex per joint plus the two open ends; a closed
    # chain has one per edge.  A wire that did not really meet leaves more.
    expected = len(edges) if closed else len(edges) + 1
    if wire.isClosed() != closed or len(wire.Vertexes) != expected:
        return None, "the edges do not meet"
    return wire, ""


def compound_shape(obj):
    """The sketch's shape with one edge per element, in element order.

    The hidden mirror carries this shape even when ``SingleWire`` joins the
    sketch's own shape into one wire: the mirror has to keep the element order,
    so ``Edge<n>`` still names the same element there.
    """
    (
        points,
        kept_segments,
        kept_arcs,
        kept_circles,
        kept_helices,
        kept_bsplines,
        kept_ellipses,
        hidden,
    ) = _profile_geometry(obj)
    return build_shape(
        points,
        kept_segments,
        kept_arcs,
        kept_circles,
        construction_points=hidden,
        helices=kept_helices,
        bsplines=kept_bsplines,
        ellipses=kept_ellipses,
    )


def _profile_shape_and_status(obj):
    """The sketch's shape, ``SingleWireStatus`` line and wire length."""
    (
        points,
        kept_segments,
        kept_arcs,
        kept_circles,
        kept_helices,
        kept_bsplines,
        kept_ellipses,
        hidden,
    ) = _profile_geometry(obj)
    if bool(getattr(obj, "SingleWire", False)):
        if kept_helices or kept_bsplines:
            return (
                build_shape(
                    points,
                    kept_segments,
                    kept_arcs,
                    kept_circles,
                    construction_points=hidden,
                    helices=kept_helices,
                    bsplines=kept_bsplines,
                    ellipses=kept_ellipses,
                ),
                "not one wire: a helix or B-spline cannot join a wire",
                0.0,
            )
        wire, reason = build_wire(
            points, kept_segments, kept_arcs, kept_circles, kept_ellipses
        )
        if wire is not None:
            return (
                wire,
                "one wire ({} edges)".format(len(wire.Edges)),
                float(wire.Length),
            )
        return (
            build_shape(
                points,
                kept_segments,
                kept_arcs,
                kept_circles,
                construction_points=hidden,
                ellipses=kept_ellipses,
            ),
            "not one wire: {}".format(reason),
            0.0,
        )
    return (
        build_shape(
            points,
            kept_segments,
            kept_arcs,
            kept_circles,
            construction_points=hidden,
            helices=kept_helices,
            bsplines=kept_bsplines,
            ellipses=kept_ellipses,
        ),
        "",
        0.0,
    )


def profile_shape(obj):
    """The sketch's ``Part`` shape: its geometry without the construction parts.

    Construction geometry is scaffolding: it is solved and can be constrained
    like the rest, but it is not part of the shape other workbenches build on,
    exactly as in the 2D sketcher.  With ``SingleWire`` on, the shape is one
    wire when the elements form one chain with no branch; otherwise it stays the
    usual compound, and ``SingleWireStatus`` says why.  ``SingleWireLength`` holds
    the joined wire's total length, or 0 when there is no one wire.
    """
    return _profile_shape_and_status(obj)[0]


# -- creation and editing API --------------------------------------------------


def create(
    doc=None,
    origin=(0.0, 0.0, 0.0),
    normal=(0.0, 0.0, 1.0),
    size=100.0,
    name="Sketch3D",
    label=None,
):
    """Add a new 3D sketch to *doc* (the active document by default)."""
    doc = doc or App.ActiveDocument or App.newDocument()
    obj = doc.addObject(TYPE_ID, name)
    Sketch3D(obj)
    obj.PlaneOrigin = App.Vector(*origin)
    obj.PlaneNormal = App.Vector(*normal)
    obj.PlaneSize = float(size)
    obj.Label = label or DEFAULT_LABEL
    obj.recompute()
    ensure_shape_carrier(obj)
    return obj


def shape_carrier(obj):
    """The hidden Part feature that mirrors *obj*'s shape, or ``None``.

    FreeCAD's own tools only take a ``Part::Feature`` - the Sketcher's external
    geometry refuses anything else with "Not able to add external shape
    element" - so every sketch owns a Part feature next to it.  That feature
    carries the compound with the same edges and vertices in element order;
    the sketch's own shape is that compound too, unless ``SingleWire`` joins it
    into one wire.  The 3D view selects the feature when an element is clicked,
    which is what lets a 2D sketch map the edges and the points.
    """
    carrier = getattr(obj, CARRIER_PROPERTY, None)
    if carrier is None:
        return None
    try:
        if carrier.Document is not obj.Document or obj.Document is None:
            return None
    except Exception:  # pragma: no cover - a deleted or half-built object
        return None
    return carrier


def _guard_shape_carrier(carrier):
    """Give a Python carrier its view-provider deletion veto, when GUIs exist."""
    if getattr(carrier, "TypeId", "") != "Part::FeaturePython":
        return
    view_object = getattr(carrier, "ViewObject", None)
    if view_object is None:
        return
    try:
        from . import viewprovider

        if isinstance(getattr(view_object, "Proxy", None), viewprovider.ShapeCarrierGuard):
            return
        viewprovider.ShapeCarrierGuard(view_object)
    except Exception:  # pragma: no cover - no GUI or an old view provider
        pass


def ensure_shape_carrier(obj):
    """Create the hidden Part feature mirroring *obj*, unless it is there."""
    existing = shape_carrier(obj)
    if existing is not None:
        _guard_shape_carrier(existing)
        return existing
    try:
        document = obj.Document
    except Exception:  # pragma: no cover
        return None
    if document is None:
        return None
    carrier = None
    for name in (obj.Name + CARRIER_SUFFIX, ""):
        try:
            # FeaturePython keeps the Part shape display and adds a Python
            # view provider hook, used to veto deletion while the sketch is
            # open.  Plain Part::Feature carriers in old files stay as they are.
            carrier = document.addObject("Part::FeaturePython", name)
        except Exception:  # pragma: no cover - a name that is already taken
            continue
        break
    if carrier is None:  # pragma: no cover - a document that takes no objects
        return None
    carrier.Label = "{} (shape)".format(obj.Label)
    try:
        carrier.Shape = compound_shape(obj)
    except Exception:  # pragma: no cover
        pass
    view_object = getattr(carrier, "ViewObject", None)
    if view_object is not None and bool(getattr(view_object, "Visibility", False)):
        try:
            view_object.Visibility = False
        except Exception:  # pragma: no cover
            pass
    try:
        setattr(obj, CARRIER_PROPERTY, carrier)
    except Exception:  # pragma: no cover
        return None
    _guard_shape_carrier(carrier)
    return carrier


def sketch_of_carrier(obj):
    """The sketch whose hidden mirror *obj* is, or ``None``."""
    for owner in getattr(obj, "InList", ()):
        if isinstance(getattr(owner, "Proxy", None), Sketch3D):
            if getattr(owner, CARRIER_PROPERTY, None) is obj:
                return owner
    return None


def remove_shape_carrier(obj):
    """Drop the mirror when the sketch itself goes."""
    carrier = shape_carrier(obj)
    if carrier is None:
        return
    try:
        obj.Document.removeObject(carrier.Name)
    except Exception:  # pragma: no cover - the document is closing
        pass


# -- downgrade to child sub objects --------------------------------------------


def downgrade_mode(obj):
    """The active downgrade mode name, or ``None`` when all boxes are off."""
    for prop, mode in DOWNGRADE_PROPERTIES:
        if bool(getattr(obj, prop, False)):
            return mode
    return None


def downgrade_objects(obj):
    """The child Part features the active downgrade option owns."""
    raw = list(getattr(obj, DOWNGRADE_OBJECTS_PROPERTY, None) or [])
    document = getattr(obj, "Document", None)
    children = []
    for child in raw:
        if child is None:
            continue
        try:
            if document is not None and child.Document is not document:
                continue
            if document is not None and child not in document.Objects:
                continue
        except Exception:
            continue
        if not any(existing is child for existing in children):
            children.append(child)
    return children


def is_downgrade_child(obj, candidate):
    """Whether *candidate* is one of the sketch's generated downgrade children."""
    if obj is None or candidate is None:
        return False
    return any(child is candidate for child in downgrade_objects(obj))


def _write_downgrade_links(obj, children):
    if not hasattr(obj, DOWNGRADE_OBJECTS_PROPERTY):
        return
    current = list(getattr(obj, DOWNGRADE_OBJECTS_PROPERTY, None) or [])
    current_names = [getattr(child, "Name", None) for child in current]
    wanted_names = [getattr(child, "Name", None) for child in children]
    if current_names == wanted_names:
        return
    try:
        setattr(obj, DOWNGRADE_OBJECTS_PROPERTY, list(children))
    except Exception:  # pragma: no cover - a closed or restoring document
        pass


def _remove_document_object(document, child):
    if document is None or child is None:
        return
    try:
        if child in document.Objects:
            document.removeObject(child.Name)
    except Exception:  # pragma: no cover - a closing document
        pass


def remove_downgrade_objects(obj):
    """Remove every generated downgrade child from the document and its links."""
    document = getattr(obj, "Document", None)
    children = downgrade_objects(obj)
    _write_downgrade_links(obj, [])
    for child in children:
        _remove_document_object(document, child)


def _empty_downgrade_subset(category, label=""):
    subset = {"category": category, "label": label}
    for kind in DOWNGRADE_KINDS:
        subset[kind] = set()
    return subset


def _downgrade_element_order(element):
    kind, index = element
    return (_DOWNGRADE_KIND_ORDER.get(kind, len(_DOWNGRADE_KIND_ORDER)), int(index))


def _curve_point_refs(obj, kind, index):
    """The valid point indices that define the curve element *kind*/*index*."""
    count = len(obj.Points)
    refs = set()

    def add(value):
        try:
            number = int(value)
        except (TypeError, ValueError):
            return
        if 0 <= number < count:
            refs.add(number)

    if kind == "Segment":
        entries = segments(obj)
        if 0 <= index < len(entries):
            for value in entries[index]:
                add(value)
    elif kind == "Arc":
        entries = arcs(obj)
        if 0 <= index < len(entries):
            for value in entries[index]:
                add(value)
    elif kind == "Circle":
        entries = circles(obj)
        if 0 <= index < len(entries):
            for value in entries[index]:
                add(value)
            try:
                for value in circle_points(obj, index):
                    add(value)
            except Exception:
                pass
    elif kind == "Ellipse":
        entries = ellipses(obj)
        if 0 <= index < len(entries):
            entry = entries[index]
            for key in ("center", "major", "minor"):
                add(entry.get(key))
    elif kind == "BSpline":
        entries = bsplines(obj)
        if 0 <= index < len(entries):
            for value in entries[index].get("poles") or []:
                add(value)
    elif kind == "Helix":
        entries = helices(obj)
        if 0 <= index < len(entries):
            entry = entries[index]
            for key in ("start_point", "end_point", "centre"):
                add(entry.get(key))
    return refs


def _add_downgrade_support_points(obj, subset):
    """Add the non-construction defining points of a subset's curves."""
    point_flags = construction(obj, "Point")
    included = set(subset["Point"])
    for kind in DOWNGRADE_CURVE_ORDER:
        for index in subset[kind]:
            for point in _curve_point_refs(obj, kind, index):
                if 0 <= point < len(point_flags) and not point_flags[point]:
                    included.add(point)
    subset["Point"] = included


def _downgrade_shape(obj, subset):
    """Build the Part shape of one downgrade subset."""
    try:
        points = [tuple(float(c) for c in point) for point in obj.Points]
        point_flags = construction(obj, "Point")
        included_points = {
            index
            for index in subset.get("Point") or ()
            if 0 <= index < len(points) and not point_flags[index]
        }
        hidden = [index for index in range(len(points)) if index not in included_points]

        segment_entries = segments(obj)
        flat_segments = []
        for index in sorted(subset.get("Segment") or ()):
            if 0 <= index < len(segment_entries):
                start, end = segment_entries[index]
                flat_segments.extend((int(start), int(end)))

        arc_entries = arcs(obj)
        arc_list = [
            tuple(arc_entries[index])
            for index in sorted(subset.get("Arc") or ())
            if 0 <= index < len(arc_entries)
        ]

        circle_entries = circles(obj)
        normals = circle_normals(obj)
        circle_list = []
        for index in sorted(subset.get("Circle") or ()):
            if 0 <= index < len(circle_entries):
                centre, rim = circle_entries[index]
                normal = normals[index] if index < len(normals) else (0.0, 0.0, 1.0)
                circle_list.append((centre, rim, normal))

        ellipse_entries = ellipses(obj)
        ellipse_profiles = []
        for index in sorted(subset.get("Ellipse") or ()):
            if 0 <= index < len(ellipse_entries):
                profile = _ellipse_profile(obj.Points, ellipse_entries[index])
                if profile is not None:
                    ellipse_profiles.append(profile)

        bspline_entries = bsplines(obj)
        bspline_profiles = []
        for index in sorted(subset.get("BSpline") or ()):
            if 0 <= index < len(bspline_entries):
                profile = _bspline_profile(obj.Points, bspline_entries[index])
                if profile is not None:
                    bspline_profiles.append(profile)

        helix_curves = []
        helix_entries = helices(obj)
        for index in sorted(subset.get("Helix") or ()):
            if 0 <= index < len(helix_entries):
                curve = helix_curve_points(obj, index)
                if curve:
                    helix_curves.append(curve)

        return build_shape(
            obj.Points,
            flat_segments,
            arc_list,
            circle_list,
            construction_points=hidden,
            helices=helix_curves,
            bsplines=bspline_profiles,
            ellipses=ellipse_profiles,
        )
    except Exception:  # pragma: no cover - a partial or torn-down object
        return Part.Shape()


def _hide_downgrade_child(child):
    view_object = getattr(child, "ViewObject", None)
    if view_object is None:
        return
    try:
        # The sketch itself draws the geometry; the children are for the tree
        # and for other workbenches, so they do not draw a second time.
        view_object.Visibility = False
    except Exception:  # pragma: no cover - no GUI or a closed view
        pass


def _downgrade_shape_signature(shape):
    """A cheap geometric signature, so an unchanged child is not touched again.

    Part.Shape.isEqual compares underlying shapes, not geometry, so two shapes
    built from the same elements can compare unequal.  The signature compares
    what a user sees: types, sizes, bounds, edge lengths and vertex positions.
    """
    if shape is None:
        return None
    try:
        if hasattr(shape, "isNull") and shape.isNull():
            return ("null",)
        box = shape.BoundBox
        edges = tuple(sorted(round(float(edge.Length), 9) for edge in shape.Edges))
        vertices = tuple(
            sorted(
                (
                    round(float(vertex.Point.x), 9),
                    round(float(vertex.Point.y), 9),
                    round(float(vertex.Point.z), 9),
                )
                for vertex in shape.Vertexes
            )
        )
        return (
            str(shape.ShapeType),
            len(shape.Edges),
            len(shape.Wires),
            len(shape.Faces),
            len(shape.Vertexes),
            round(float(shape.Length), 9),
            round(float(shape.Area), 9),
            round(float(shape.Volume), 9),
            round(float(box.XMin), 9),
            round(float(box.YMin), 9),
            round(float(box.ZMin), 9),
            round(float(box.XMax), 9),
            round(float(box.YMax), 9),
            round(float(box.ZMax), 9),
            edges,
            vertices,
        )
    except Exception:
        return None


def _assign_downgrade_shape(child, shape):
    try:
        current = getattr(child, "Shape", None)
        current_signature = _downgrade_shape_signature(current)
        if current_signature is not None:
            if current_signature == _downgrade_shape_signature(shape):
                return
    except Exception:
        pass
    try:
        child.Shape = shape
    except Exception:  # pragma: no cover - a deleted or closing child
        pass


def _group_downgrade_subsets(obj):
    subsets = []
    keys = {
        "Point": "points",
        "Segment": "segments",
        "Arc": "arcs",
        "Circle": "circles",
        "Ellipse": "ellipses",
        "Helix": "helices",
        "BSpline": "bsplines",
    }
    for entry in groups(obj):
        subset = _empty_downgrade_subset(
            "group", "Group {}".format(entry["id"])
        )
        for kind in DOWNGRADE_KINDS:
            flags = construction(obj, kind)
            for index in entry.get(keys[kind]) or ():
                if 0 <= index < len(flags) and not flags[index]:
                    subset[kind].add(index)
        subsets.append(subset)
    for kind in DOWNGRADE_KINDS:
        flags = construction(obj, kind)
        memberships = group_membership(obj, kind)
        for index in range(len(memberships)):
            if (
                memberships[index] == 0
                and index < len(flags)
                and not flags[index]
            ):
                subset = _empty_downgrade_subset(
                    "ungrouped",
                    "Ungrouped {} {}".format(kind, index + 1),
                )
                subset[kind].add(index)
                subsets.append(subset)
    return subsets


def _contiguous_downgrade_subsets(obj):
    point_count = len(obj.Points)

    def is_point(ref):
        return 0 <= ref < point_count

    def is_ref(ref):
        return ref == ORIGIN or is_point(ref)

    parents = {}

    def find(point):
        root = point
        while parents.get(root, root) != root:
            root = parents[root]
        while point != root:
            parent = parents.get(point, point)
            parents[point] = root
            point = parent
        return root

    def union(first, second):
        first_root, second_root = find(first), find(second)
        if first_root != second_root:
            parents[second_root] = first_root

    for row in constraints_of(obj):
        if not isinstance(row, dict) or row.get("type") != "Coincident":
            continue
        refs = row.get("refs") or []
        if len(refs) != 2:
            continue
        try:
            first, second = int(refs[0]), int(refs[1])
        except (TypeError, ValueError):
            continue
        if is_ref(first) and is_ref(second):
            union(first, second)

    ends = {}
    segment_flags = construction(obj, "Segment")
    for segment_index, entry in enumerate(segments(obj)):
        if segment_index < len(segment_flags) and segment_flags[segment_index]:
            continue
        try:
            first, second = int(entry[0]), int(entry[1])
        except (IndexError, TypeError, ValueError):
            continue
        if is_point(first) and is_point(second):
            ends[("Segment", segment_index)] = (find(first), find(second))
    arc_flags = construction(obj, "Arc")
    for arc_index, entry in enumerate(arcs(obj)):
        if arc_index < len(arc_flags) and arc_flags[arc_index]:
            continue
        try:
            first, middle, last = int(entry[0]), int(entry[1]), int(entry[2])
        except (IndexError, TypeError, ValueError):
            continue
        if is_point(first) and is_point(middle) and is_point(last):
            ends[("Arc", arc_index)] = (find(first), find(last))

    joints = {}
    for key, (first_joint, second_joint) in ends.items():
        joints.setdefault(first_joint, []).append(key)
        joints.setdefault(second_joint, []).append(key)

    forked = set()
    for key, (first_joint, second_joint) in ends.items():
        if any(
            len(joints[joint]) > 2
            for joint in {first_joint, second_joint}
        ):
            forked.add(key)

    remaining = sorted(
        (key for key in ends if key not in forked), key=_downgrade_element_order
    )
    adjacency = {key: set() for key in remaining}
    for members in joints.values():
        live = {key for key in members if key in adjacency}
        if len(live) >= 2:
            for key in live:
                adjacency[key].update(live - {key})

    seen = set()
    components = []
    for key in remaining:
        if key in seen:
            continue
        stack = [key]
        seen.add(key)
        component = []
        while stack:
            current = stack.pop()
            component.append(current)
            for neighbour in adjacency.get(current, ()):
                if neighbour not in seen:
                    seen.add(neighbour)
                    stack.append(neighbour)
        components.append(sorted(component, key=_downgrade_element_order))

    def component_is_orphan(component):
        if len(component) != 1:
            return False
        key = component[0]
        if adjacency.get(key):
            return False
        first_joint, second_joint = ends[key]
        return first_joint != second_joint

    items = []
    for key in sorted(forked, key=_downgrade_element_order):
        items.append(
            (_downgrade_element_order(key), "fork", [key])
        )
    for component in components:
        category = "orphan" if component_is_orphan(component) else "contiguous"
        items.append(
            (_downgrade_element_order(component[0]), category, component)
        )

    other_curves = []
    for kind in ("Circle", "Ellipse", "BSpline", "Helix"):
        flags = construction(obj, kind)
        for index in range(_construction_length(obj, kind)):
            if index < len(flags) and flags[index]:
                continue
            other_curves.append((kind, index))
    for key in sorted(other_curves, key=_downgrade_element_order):
        items.append((_downgrade_element_order(key), "orphan", [key]))

    used_points = set()
    for kind in DOWNGRADE_CURVE_ORDER:
        flags = construction(obj, kind)
        for index in range(_construction_length(obj, kind)):
            if index < len(flags) and flags[index]:
                continue
            used_points.update(_curve_point_refs(obj, kind, index))
    point_flags = construction(obj, "Point")
    for index in range(point_count):
        if index < len(point_flags) and point_flags[index]:
            continue
        if index in used_points:
            continue
        key = ("Point", index)
        items.append((_downgrade_element_order(key), "orphan", [key]))

    items.sort(key=lambda item: item[0])
    counters = {"contiguous": 0, "fork": 0, "orphan": 0}
    templates = {
        "contiguous": "Contiguous {}",
        "fork": "Fork {}",
        "orphan": "Orphan {}",
    }
    subsets = []
    for _order, category, keys in items:
        counters[category] += 1
        subset = _empty_downgrade_subset(
            category, templates[category].format(counters[category])
        )
        for kind, index in keys:
            subset[kind].add(index)
        if any(kind != "Point" for kind, _index in keys):
            _add_downgrade_support_points(obj, subset)
        subsets.append(subset)
    return subsets


def _coplanar_tolerance(points):
    scale = 1.0
    for point in points:
        for value in point:
            try:
                scale = max(scale, abs(float(value)))
            except (TypeError, ValueError):
                pass
    return 1e-7 + 1e-9 * scale


def _points_plane(points, tolerance):
    """One plane through *points*, and whether the points are all collinear.

    Returns ``(plane, False)`` for a coplanar non-collinear set,
    ``(None, False)`` when the points are not coplanar, and ``(None, True)``
    when there are too few points or they all lie on one line.
    """
    pts = []
    for point in points:
        try:
            pts.append(tuple(float(c) for c in point))
        except (TypeError, ValueError):
            continue
    if len(pts) < 3:
        return None, True
    origin = pts[0]
    far = origin
    far_length = 0.0
    for point in pts[1:]:
        distance = geometry.length(geometry.sub(point, origin))
        if distance > far_length:
            far_length = distance
            far = point
    if far_length <= tolerance:
        return None, True
    first_direction = geometry.sub(far, origin)
    best = None
    best_length = 0.0
    for point in pts:
        cross = geometry.cross(first_direction, geometry.sub(point, origin))
        length = geometry.length(cross)
        if length > best_length:
            best_length = length
            best = cross
    if best is None or best_length <= tolerance * max(1.0, far_length):
        return None, True
    normal = geometry.unit(best)
    for point in pts:
        if abs(geometry.dot(geometry.sub(point, origin), normal)) > tolerance:
            return None, False
    return (origin, normal), False


def _same_coplanar_plane(first, second, tolerance):
    origin_a, normal_a = first
    origin_b, normal_b = second
    if abs(geometry.dot(normal_a, normal_b)) < 1.0 - 1e-7:
        return False
    return (
        abs(geometry.dot(geometry.sub(origin_b, origin_a), normal_a)) <= tolerance
    )


def _point_on_coplanar_plane(point, plane, tolerance):
    origin, normal = plane
    return abs(geometry.dot(geometry.sub(point, origin), normal)) <= tolerance


def _element_plane_info(obj, kind, index, points, tolerance):
    """Describe how one curve element lies in space for coplanar grouping."""
    orphan = {"class": "orphan", "plane": None, "points": []}
    try:
        if kind == "Segment":
            entries = segments(obj)
            if not 0 <= index < len(entries):
                return orphan
            first, second = (int(value) for value in entries[index])
            if not (0 <= first < len(points) and 0 <= second < len(points)):
                return orphan
            return {
                "class": "line",
                "plane": None,
                "points": [points[first], points[second]],
            }
        if kind == "Arc":
            entries = arcs(obj)
            if not 0 <= index < len(entries):
                return orphan
            triple = tuple(int(value) for value in entries[index])
            if len(triple) != 3 or any(not 0 <= value < len(points) for value in triple):
                return orphan
            pts = [points[value] for value in triple]
            plane, collinear = _points_plane(pts, tolerance)
            if plane is not None:
                return {"class": "plane", "plane": plane, "points": pts}
            if collinear:
                return {"class": "line", "plane": None, "points": pts}
            return orphan
        if kind == "Circle":
            entries = circles(obj)
            normals = circle_normals(obj)
            if not 0 <= index < len(entries) or index >= len(normals):
                return orphan
            centre, rim = entries[index]
            if not (0 <= centre < len(points) and 0 <= rim < len(points)):
                return orphan
            normal = tuple(float(c) for c in normals[index])
            if geometry.length(normal) < 1e-9:
                return orphan
            if not _circle_usable(points, (centre, rim), normal):
                return orphan
            return {
                "class": "plane",
                "plane": (points[centre], geometry.unit(normal)),
                "points": [points[centre]],
            }
        if kind == "Ellipse":
            entries = ellipses(obj)
            if not 0 <= index < len(entries):
                return orphan
            profile = _ellipse_profile(obj.Points, entries[index])
            if profile is None:
                return orphan
            normal = geometry.cross(profile["u"], profile["v"])
            if geometry.length(normal) < 1e-9:
                return orphan
            return {
                "class": "plane",
                "plane": (profile["center"], geometry.unit(normal)),
                "points": [profile["center"]],
            }
        if kind == "BSpline":
            entries = bsplines(obj)
            if not 0 <= index < len(entries):
                return orphan
            poles = []
            for value in entries[index].get("poles") or []:
                pole = int(value)
                if not 0 <= pole < len(points):
                    return orphan
                poles.append(points[pole])
            if len(poles) < 2:
                return orphan
            plane, collinear = _points_plane(poles, tolerance)
            if plane is not None:
                return {"class": "plane", "plane": plane, "points": poles}
            if collinear:
                return {"class": "line", "plane": None, "points": poles}
            return orphan
        if kind == "Helix":
            if not 0 <= index < len(helices(obj)):
                return orphan
            curve = helix_curve_points(obj, index)
            if not curve or len(curve) < 2:
                return orphan
            pts = [tuple(float(c) for c in point) for point in curve]
            plane, collinear = _points_plane(pts, tolerance)
            if plane is not None:
                return {"class": "plane", "plane": plane, "points": pts}
            if collinear:
                return {"class": "line", "plane": None, "points": pts}
            return orphan
    except (TypeError, ValueError, IndexError):
        return orphan
    return orphan


def _coplanar_downgrade_subsets(obj):
    coords = [tuple(float(c) for c in point) for point in obj.Points]
    tolerance = _coplanar_tolerance(coords)
    records = []
    for kind in DOWNGRADE_CURVE_ORDER:
        flags = construction(obj, kind)
        for index in range(_construction_length(obj, kind)):
            if index < len(flags) and flags[index]:
                continue
            record = _element_plane_info(obj, kind, index, coords, tolerance)
            record["key"] = (kind, index)
            records.append(record)

    clusters = []
    for record in records:
        if record["class"] != "plane":
            continue
        placed = None
        for cluster in clusters:
            if _same_coplanar_plane(
                cluster["plane"], record["plane"], tolerance
            ):
                placed = cluster
                break
        if placed is None:
            clusters.append(
                {
                    "plane": record["plane"],
                    "elements": [record["key"]],
                    "points": list(record.get("points") or ()),
                }
            )
        else:
            placed["elements"].append(record["key"])
            placed["points"].extend(record.get("points") or ())

    remaining_lines = []
    for record in records:
        if record["class"] != "line":
            continue
        placed = None
        for cluster in clusters:
            if all(
                _point_on_coplanar_plane(point, cluster["plane"], tolerance)
                for point in record["points"]
            ):
                placed = cluster
                break
        if placed is not None:
            placed["elements"].append(record["key"])
            placed["points"].extend(record["points"])
        else:
            remaining_lines.append(record)

    flex_clusters = []
    for record in remaining_lines:
        placed = None
        for cluster in flex_clusters:
            if cluster["plane"] is not None:
                fits = all(
                    _point_on_coplanar_plane(
                        point, cluster["plane"], tolerance
                    )
                    for point in record["points"]
                )
                if fits:
                    placed = cluster
                    cluster["points"].extend(record["points"])
                    break
            else:
                union_points = cluster["points"] + list(record["points"])
                plane, collinear = _points_plane(union_points, tolerance)
                if plane is not None or collinear:
                    placed = cluster
                    cluster["points"] = union_points
                    if plane is not None:
                        cluster["plane"] = plane
                    break
        if placed is not None:
            placed["elements"].append(record["key"])
        else:
            pts = list(record["points"])
            plane, _collinear = _points_plane(pts, tolerance)
            flex_clusters.append(
                {
                    "plane": plane,
                    "elements": [record["key"]],
                    "points": pts,
                }
            )

    all_clusters = clusters + flex_clusters
    used_points = set()
    for record in records:
        kind, index = record["key"]
        used_points.update(_curve_point_refs(obj, kind, index))
    point_flags = construction(obj, "Point")
    orphan_points = []
    for index in range(len(coords)):
        if index < len(point_flags) and point_flags[index]:
            continue
        if index in used_points:
            continue
        placed = None
        for cluster in all_clusters:
            if cluster["plane"] is None:
                continue
            if _point_on_coplanar_plane(
                coords[index], cluster["plane"], tolerance
            ):
                placed = cluster
                break
        if placed is not None:
            placed.setdefault("loose_points", []).append(index)
        else:
            orphan_points.append(index)

    items = []
    for cluster in all_clusters:
        elements = list(cluster["elements"])
        if not elements:
            continue
        if cluster["plane"] is not None or len(elements) > 1:
            category = "coplanar"
        else:
            category = "orphan"
        order = min(_downgrade_element_order(key) for key in elements)
        items.append(
            (
                order,
                category,
                elements,
                list(cluster.get("loose_points") or ()),
            )
        )
    for record in records:
        if record["class"] != "orphan":
            continue
        key = record["key"]
        items.append((_downgrade_element_order(key), "orphan", [key], []))
    for index in orphan_points:
        key = ("Point", index)
        items.append((_downgrade_element_order(key), "orphan", [key], []))

    items.sort(key=lambda item: item[0])
    counters = {"coplanar": 0, "orphan": 0}
    templates = {"coplanar": "Coplanar {}", "orphan": "Orphan {}"}
    subsets = []
    for _order, category, keys, loose_indices in items:
        counters[category] += 1
        subset = _empty_downgrade_subset(
            category, templates[category].format(counters[category])
        )
        for kind, index in keys:
            subset[kind].add(index)
        if any(kind != "Point" for kind, _index in keys):
            _add_downgrade_support_points(obj, subset)
        for index in loose_indices:
            subset["Point"].add(index)
        subsets.append(subset)
    return subsets


def _downgrade_subsets(obj, mode):
    if mode == "groups":
        return _group_downgrade_subsets(obj)
    if mode == "contiguous":
        return _contiguous_downgrade_subsets(obj)
    if mode == "coplanar":
        return _coplanar_downgrade_subsets(obj)
    return []


def _sync_downgrade_objects(obj, mode=None, rebuild=False, allow_changes=True):
    """Create, update or remove the downgrade children for *obj*'s option."""
    if mode is None:
        mode = downgrade_mode(obj)
    document = getattr(obj, "Document", None)
    existing = downgrade_objects(obj)
    if document is None:
        return existing
    if mode is None:
        if allow_changes:
            remove_downgrade_objects(obj)
        return []
    try:
        subsets = _downgrade_subsets(obj, mode)
    except Exception:  # pragma: no cover - a partial object during teardown
        subsets = []
    expected_labels = [subset.get("label", "") for subset in subsets]
    current_labels = [getattr(child, "Label", "") for child in existing]
    reuse = (
        not rebuild
        and len(existing) == len(subsets)
        and current_labels == expected_labels
    )
    if not reuse:
        if not allow_changes:
            # A document recompute cannot add or remove objects safely.  The
            # watched properties already synced the structure in onChanged;
            # here the existing children only get their latest shapes.
            for child, subset in zip(existing, subsets):
                _assign_downgrade_shape(child, _downgrade_shape(obj, subset))
            return existing
        old = existing
        _write_downgrade_links(obj, [])
        for child in old:
            # Move the old label out of the way first: when FreeCAD defers a
            # removal to the end of a transaction, the new child must still be
            # able to keep the exact expected label.
            try:
                child.Label = "{} (removed)".format(getattr(child, "Name", "child"))
            except Exception:
                pass
            _remove_document_object(document, child)
        children = []
        for subset in subsets:
            try:
                child = document.addObject(
                    DOWNGRADE_CHILD_TYPE, obj.Name + "_Downgrade"
                )
            except Exception:  # pragma: no cover - a closed document
                child = None
            if child is None:
                continue
            child.Label = subset.get("label", "")
            _hide_downgrade_child(child)
            children.append(child)
        _write_downgrade_links(obj, children)
    else:
        children = existing
    for child, subset in zip(children, subsets):
        _assign_downgrade_shape(child, _downgrade_shape(obj, subset))
    return children


def constraints_of(obj):
    """The constraint list, never ``None``."""
    return list(obj.Constraints or [])


def _set_constraints(obj, constraints):
    """Store *constraints* as a NamedConstraints list.

    Hidden expression properties of rows that are no longer in the list are
    cleared and removed here, so deleting a constraint or dropping a duplicate
    does not leave an orphan property behind.
    """
    rows = list(constraints or [])
    kept_properties = {
        str(row.get("expression_property"))
        for row in rows
        if isinstance(row, dict) and row.get("expression_property")
    }
    try:
        previous = list(obj.Constraints or [])
    except Exception:
        previous = []
    for row in previous:
        if not isinstance(row, dict):
            continue
        prop = row.get("expression_property")
        if prop and str(prop) not in kept_properties:
            expressions.release_expression_property(obj, prop)
    obj.Constraints = expressions.NamedConstraints(rows)
    return obj.Constraints


def _expression_value_allowed(constraint, value):
    """Whether an expression result fits the constraint's own range."""
    if not math.isfinite(float(value)):
        return False
    kind = constraint.get("type")
    number = float(value)
    if kind in ("Distance", "AxisDistance") and number < 0.0:
        return False
    if kind in SIZE_CONSTRAINTS and number <= 0.0:
        return False
    if kind in ("Fillet", "Chamfer") and number <= 0.0:
        return False
    if kind in (
        "Angle",
        "AngleAxis",
        "NormalAngleAxis",
        "NormalAngleElement",
    ) and (number < -1e-9 or number > 180.0 + 1e-9):
        return False
    if kind == "ClockAngle" and (number < -1e-9 or number > 360.0 + 1e-9):
        return False
    if kind in PLANE_DISTANCE or kind == "OnPlane":
        if abs(number) > 1e9 + 1e-6:
            return False
    return True


def _expression_range_message(constraint, value):
    kind = constraint.get("type")
    if kind in SIZE_CONSTRAINTS:
        return "A {} has to be more than zero.".format(str(kind).lower())
    if kind in ("Distance", "AxisDistance"):
        return "A distance cannot be negative."
    if kind in (
        "Angle",
        "AngleAxis",
        "NormalAngleAxis",
        "NormalAngleElement",
    ):
        return "An angle has to be from 0 to 180 degrees."
    if kind == "ClockAngle":
        return "A clock angle has to be from 0 to 360 degrees."
    return "The expression gives a value outside the allowed range."


def validate_constraint_name(obj, name, ignore_index=None):
    """Check a constraint name against the sketch's other constraints."""
    return expressions.validate_constraint_name(obj, name, ignore_index=ignore_index)


def evaluate_constraint_expression(
    obj, expression, kind, name=None, ignore_index=None
):
    """Evaluate an expression for a constraint of *kind* in model units."""
    constraints = constraints_of(obj)
    return expressions.evaluate_expression(
        obj,
        expression,
        kind,
        constraints=constraints,
        ignore_index=ignore_index,
        pending_name=name,
    )


def sync_expressions(obj, solve_after=True):
    """Evaluate every expression row and helix parameter, and solve when changed.

    FreeCAD's expression engine tracks the external sources through the hidden
    typed properties.  The values are evaluated here as well so a chain of
    named constraints in the same sketch resolves in dependency order and a
    loop is reported instead of recursing.  An expression that cannot be
    evaluated keeps the row's last good value and prints a warning.
    """
    proxy = getattr(obj, "Proxy", None)
    if getattr(proxy, "_syncing_expressions", False):
        return False
    constraints = constraints_of(obj)
    needs_wrapper = not isinstance(obj.Constraints, expressions.NamedConstraints)
    has_constraint_expressions = any(
        isinstance(row, dict) and str(row.get("expression") or "").strip()
        for row in constraints
    )
    has_helix_expressions = any(
        isinstance(entry, dict) and _helix_expressions_of(entry)
        for entry in helices(obj)
    )
    if not has_helix_expressions:
        _prune_helix_expression_properties(obj, helices(obj))
    if not has_constraint_expressions and not has_helix_expressions:
        if needs_wrapper:
            _set_constraints(obj, constraints)
        return False
    if proxy is not None:
        proxy._syncing_expressions = True
    try:
        constraints_changed = False
        if has_constraint_expressions:
            updated_rows = []
            for index, constraint in enumerate(constraints):
                if not isinstance(constraint, dict):
                    updated_rows.append(constraint)
                    continue
                expression = str(constraint.get("expression") or "").strip()
                if not expression:
                    updated_rows.append(constraint)
                    continue
                try:
                    value = expressions.evaluate_expression(
                        obj,
                        expression,
                        constraint.get("type"),
                        constraints=constraints,
                        ignore_index=index,
                    )
                except ValueError as error:
                    App.Console.PrintWarning(
                        "Sketch3D: expression on constraint {} failed: {}\n".format(
                            index + 1, error
                        )
                    )
                    updated_rows.append(constraint)
                    continue
                if not _expression_value_allowed(constraint, value):
                    App.Console.PrintWarning(
                        "Sketch3D: expression on constraint {} gives an out-of-range value.\n".format(
                            index + 1
                        )
                    )
                    updated_rows.append(constraint)
                    continue
                updated = dict(constraint, value=float(value))
                try:
                    prop = expressions.ensure_expression_property(obj, updated)
                    if not expressions.expression_bound(obj, prop, expression):
                        expressions.bind_expression(obj, updated, expression, value)
                    else:
                        try:
                            if abs(float(getattr(obj, prop)) - float(value)) > 1e-12:
                                setattr(obj, prop, float(value))
                        except Exception:
                            pass
                except Exception as error:
                    App.Console.PrintWarning(
                        "Sketch3D: could not bind expression on constraint {}: {}\n".format(
                            index + 1, error
                        )
                    )
                    updated_rows.append(constraint)
                    continue
                if (
                    abs(float(constraint.get("value") or 0.0) - float(value)) > 1e-12
                    or updated.get("expression_property")
                    != constraint.get("expression_property")
                ):
                    constraints_changed = True
                updated_rows.append(updated)
            if constraints_changed or needs_wrapper:
                _set_constraints(obj, updated_rows)
        elif needs_wrapper:
            _set_constraints(obj, constraints)
        if constraints_changed and solve_after:
            solve(obj, recompute=False)
        helix_changed = _sync_helix_expressions(obj)
        if helix_changed and solve_after:
            solve(obj, recompute=False)
        return bool(constraints_changed or helix_changed)
    finally:
        if proxy is not None:
            proxy._syncing_expressions = False


def locked_points(obj):
    """Indices pinned by Lock constraints."""
    return set(solver.locked_points(constraints_of(obj)))


def _lock_groups(
    obj,
    points=(),
    segment_indices=(),
    arc_indices=(),
    circle_indices=(),
    bspline_indices=(),
):
    """Point groups the Lock tool acts on, in the order it reads the selection.

    A segment gives its two ends, an arc its start, middle and end, a circle
    its centre and rim, a B-spline all its control poles, and a point itself.
    Points outside the sketch and the fixed origin are left out.
    """
    pairs = segments(obj)
    triples = arcs(obj)
    curves = bsplines(obj)
    count = len(obj.Points)
    elements = [
        pairs[index] for index in segment_indices if 0 <= index < len(pairs)
    ]
    elements += [
        triples[index] for index in arc_indices if 0 <= index < len(triples)
    ]
    entries = circles(obj)
    elements += [
        entries[index] for index in circle_indices if 0 <= index < len(entries)
    ]
    elements += [
        tuple(bspline_poles(obj, index))
        for index in bspline_indices
        if 0 <= index < len(curves)
    ]
    elements += [(index,) for index in points]
    groups = []
    for element in elements:
        group = list(
            dict.fromkeys(
                index for index in element if index != ORIGIN and 0 <= index < count
            )
        )
        if group:
            groups.append(group)
    return groups


def lock_rows(
    obj,
    points=(),
    segment_indices=(),
    arc_indices=(),
    circle_indices=(),
    bspline_indices=(),
):
    """Lock constraints pinning the selection where it is now.

    One row per element: a point pins itself, a segment its two ends, an arc
    its start, middle and end, a circle its centre and rim, and a B-spline all
    of its control poles.  A group an earlier group already covers is left
    out, so a segment selected together with one of its own ends locks once;
    points a Lock already pins are left to it.  Every element keeps its own
    row, so two chained segments pin the point they share in both rows: the
    rank of the constraint equations counts it once, and removing one row frees
    one line.  Rows hold the current positions, and the list is empty when
    there is nothing left to lock.
    """
    pinned = locked_points(obj)
    rows = []
    covered = set()
    for group in _lock_groups(
        obj, points, segment_indices, arc_indices, circle_indices, bspline_indices
    ):
        if all(index in covered for index in group):
            continue
        covered.update(group)
        free = [index for index in group if index not in pinned]
        if not free:
            continue
        rows.append(
            {
                "type": "Lock",
                "refs": free,
                "value": [
                    float(coordinate)
                    for index in free
                    for coordinate in obj.Points[index]
                ],
            }
        )
    return rows


def _migrate_imported_locks(obj):
    """Turn legacy permanent imported-lock flags into visible Lock rows.

    Older files stored one permanent lock flag per imported point instead of
    Lock rows.  Restore calls this once, so those points stay locked by rows
    the user can see, unlock and delete like any other Lock constraint.
    """
    try:
        raw_flags = list(getattr(obj, IMPORTED_LOCK_PROPERTY, None) or [])
    except TypeError:
        raw_flags = []
    if not raw_flags:
        return 0
    try:
        setattr(obj, IMPORTED_LOCK_PROPERTY, [])
    except Exception:
        pass
    count = len(obj.Points)
    indices = [
        index
        for index, flag in enumerate(raw_flags[:count])
        if flag
    ]
    if not indices:
        return 0
    flagged = set(indices)
    segment_indices = [
        index
        for index, (start, end) in enumerate(segments(obj))
        if start in flagged and end in flagged
    ]
    arc_indices = [
        index
        for index, triple in enumerate(arcs(obj))
        if triple and all(point in flagged for point in triple)
    ]
    circle_indices = [
        index
        for index, (centre, rim) in enumerate(circles(obj))
        if centre in flagged and rim in flagged
    ]
    bspline_indices = []
    for index in range(len(bsplines(obj))):
        poles = bspline_poles(obj, index)
        if poles and all(point in flagged for point in poles):
            bspline_indices.append(index)
    rows = lock_rows(
        obj,
        points=indices,
        segment_indices=segment_indices,
        arc_indices=arc_indices,
        circle_indices=circle_indices,
        bspline_indices=bspline_indices,
    )
    if rows:
        add_constraints(obj, rows, check_repeats=False)
    return len(rows)


def _unlock_points_from_rows(constraints, wanted):
    """Drop *wanted* points from the Lock rows of *constraints*.

    Returns ``(constraints, unlocked)``: the rows left after the edit, and the
    indices of the points a Lock row no longer holds.  A Lock row that names
    more points keeps them locked with their own value triples; a row left
    with no points is removed.  Other constraints pass through untouched, and
    a malformed Lock row - one the solver skips and so never pins anything -
    stays as it was.  The input list and its rows are not modified.
    """
    kept = []
    unlocked = set()
    for constraint in constraints:
        if constraint.get("type") != "Lock":
            kept.append(constraint)
            continue
        refs = list(constraint.get("refs") or [])
        try:
            values = list(constraint.get("value") or [])
        except TypeError:
            values = []
        if len(values) < 3 * len(refs):
            kept.append(constraint)
            continue
        remaining_refs = []
        remaining_values = []
        stripped = False
        for position, ref in enumerate(refs):
            try:
                index = int(ref)
            except (TypeError, ValueError):
                index = None
            if index is not None and index >= 0 and index in wanted:
                unlocked.add(index)
                stripped = True
                continue
            remaining_refs.append(ref)
            remaining_values.extend(values[3 * position : 3 * position + 3])
        if not stripped:
            kept.append(constraint)
        elif remaining_refs:
            kept.append(
                dict(constraint, refs=remaining_refs, value=remaining_values)
            )
    return kept, unlocked


def toggle_lock(
    obj,
    points=(),
    segment_indices=(),
    arc_indices=(),
    circle_indices=(),
    bspline_indices=(),
):
    """Lock the selected geometry where it is, or unlock it if it is locked.

    Works like the Construction toggle: when every selected point is already
    pinned, the Lock rows give up the selected points; anything else is
    locked where it is now, so a mixed selection locks its free points.      Only
    the selected points leave a Lock row, so unlocking one end of a locked
    segment leaves the other end pinned.  Returns ``(count, locked)``: how
    many points changed state, and whether the action was a lock (``True``)
    or an unlock (``False``).  A lock that auto-remove drops as already
    satisfied returns ``(0, True)``; an unlock that changed nothing returns
    ``(0, False)``.
    """
    groups = _lock_groups(
        obj, points, segment_indices, arc_indices, circle_indices, bspline_indices
    )
    selected = list(
        dict.fromkeys(index for group in groups for index in group)
    )
    if not selected:
        return 0, False
    def unlock_selected():
        constraints, unlocked = _unlock_points_from_rows(
            constraints_of(obj), wanted
        )
        if unlocked:
            _set_constraints(obj, constraints)
        return len(unlocked), False

    pinned = locked_points(obj)
    wanted = set(selected)
    if all(index in pinned for index in selected):
        return unlock_selected()
    if pinned & wanted:
        # The selection mixes Lock rows with points held by other constraints,
        # such as the new points of a fillet.  When every selected point is
        # already held, pressing Lock means unlock: adding Lock rows there
        # would add nothing and would leave the old locks in place.
        fixed = fixed_points(obj)
        if all(index in fixed for index in selected):
            return unlock_selected()
    rows = lock_rows(
        obj, points, segment_indices, arc_indices, circle_indices, bspline_indices
    )
    if not rows:
        return 0, True
    before = len(constraints_of(obj))
    # Batch the rows so auto-remove checks their redundancy once, not once per
    # row.  A single check on a large or already constrained sketch can build
    # a full Jacobian and take seconds; repeating it per row can hang the UI.
    add_constraints(obj, rows)
    added = sum(
        len(row.get("refs") or ())
        for row in constraints_of(obj)[before:]
    )
    return added, True


def add_point(obj, position):
    """Append a point and return its index."""
    points = list(obj.Points)
    points.append(App.Vector(*position))
    obj.Points = points
    _pad_construction(obj, "Point")
    _pad_group_membership(obj, "Point")
    return len(points) - 1


def set_point(obj, index, position):
    """Move one point, or its whole rigid group, unless locked.

    A point in a group translates every point of that group by the same delta,
    so the group keeps its shape.  A Lock constraint on any point of the group
    pins the whole group.
    """
    locked = locked_points(obj)
    if index in locked:
        return
    group_id = point_group(obj, index)
    if group_id:
        members = group_points_of(obj, group_id)
        if any(member in locked for member in members):
            return
        old = tuple(float(coordinate) for coordinate in obj.Points[index])
        delta = tuple(float(position[axis]) - old[axis] for axis in range(3))
        set_points(
            obj,
            {
                member: tuple(
                    float(coordinate) + delta[axis]
                    for axis, coordinate in enumerate(obj.Points[member])
                )
                for member in members
            },
        )
        return
    points = list(obj.Points)
    points[index] = App.Vector(*position)
    obj.Points = points


def set_points(obj, positions):
    """Move several points at once: ``index -> position`` in one assignment.

    Far cheaper than copying the list per point, and a stale index is skipped.
    A locked point is left in place.  A rigid group only moves as a whole: a
    request must name every point of the group with the same translation, or
    the group stays where it is.
    """
    points = list(obj.Points)
    locked = locked_points(obj)
    flags = group_membership(obj, "Point")
    requested_groups = {}
    for raw_index, position in positions.items():
        try:
            index = int(raw_index)
        except (TypeError, ValueError):
            continue
        if not 0 <= index < len(points) or index in locked:
            continue
        group_id = flags[index] if index < len(flags) else 0
        try:
            target = tuple(float(coordinate) for coordinate in position)
        except (TypeError, ValueError):
            continue
        if group_id:
            requested_groups.setdefault(group_id, {})[index] = target
        else:
            points[index] = App.Vector(*target)
    for group_id, requested in requested_groups.items():
        members = [
            index
            for index, flag in enumerate(flags)
            if flag == group_id and 0 <= index < len(points)
        ]
        if not members or any(member in locked for member in members):
            continue
        if any(member not in requested for member in members):
            continue
        originals = {
            member: tuple(float(coordinate) for coordinate in points[member])
            for member in members
        }
        base = members[0]
        delta = tuple(
            requested[base][axis] - originals[base][axis] for axis in range(3)
        )
        if any(
            abs(
                requested[member][axis]
                - originals[member][axis]
                - delta[axis]
            )
            > 1e-7
            for member in members
            for axis in range(3)
        ):
            continue
        for member in members:
            points[member] = App.Vector(
                *(originals[member][axis] + delta[axis] for axis in range(3))
            )
    obj.Points = points


def add_segment(obj, first, second):
    """Append a segment between two point indices and return its index."""
    if first == second:
        raise ValueError("a segment needs two different points")
    segments = list(obj.Segments)
    segments.extend([int(first), int(second)])
    obj.Segments = segments
    _pad_construction(obj, "Segment")
    _pad_group_membership(obj, "Segment")
    return len(segments) // 2 - 1


def segment_points(obj, index):
    """The two point indices of a segment."""
    return solver.segments_of(obj.Segments)[index]


def segment_length(obj, index):
    """The length of one segment, or ``None`` when its reference is stale."""
    try:
        start, end = segment_points(obj, index)
        delta = geometry.sub(tuple(obj.Points[end]), tuple(obj.Points[start]))
    except (IndexError, TypeError, ValueError):
        return None
    return geometry.length(delta)


def segments(obj):
    """All segments as ``(start, end)`` point index pairs."""
    return solver.segments_of(obj.Segments)


def arcs(obj):
    """All arcs as ``(start, middle, end)`` point index triples."""
    values = list(getattr(obj, "Arcs", None) or [])
    return [tuple(values[index : index + 3]) for index in range(0, len(values) - 2, 3)]


def circles(obj):
    """All circles as ``(centre, rim)`` point index pairs.

    The rim point is on the circle: how far it sits from the centre measured in
    the circle's plane is the radius.  The plane itself is in
    :func:`circle_normals`, one normal per circle, because two points cannot say
    which way the circle faces.
    """
    values = list(getattr(obj, "Circles", None) or [])
    return [
        (int(values[index]), int(values[index + 1]))
        for index in range(0, len(values) - 1, 2)
    ]


def ellipses(obj):
    """The ellipse and elliptical-arc definitions stored on the sketch.

    Each entry is a dictionary with ``center``, ``major`` and ``minor`` point
    indices, ``start`` and ``end`` parameter angles, and ``closed`` for a full
    ellipse.  A malformed entry stays in place as an empty dictionary.
    """
    entries = getattr(obj, "Ellipses", None) or []
    return [copy.deepcopy(entry) if isinstance(entry, dict) else {} for entry in entries]


def ellipse_points(obj, index):
    """The ``(center, major, minor)`` point indices of ellipse *index*, or ``None``."""
    entries = ellipses(obj)
    if not 0 <= index < len(entries):
        return None
    entry = entries[index]
    try:
        return int(entry.get("center")), int(entry.get("major")), int(entry.get("minor"))
    except (TypeError, ValueError, AttributeError):
        return None


def _set_ellipses(obj, entries, flags=None, groups=None):
    """Write ellipse definitions back, adding their properties to an old sketch."""
    if not hasattr(obj, "Ellipses"):
        Sketch3D._add_properties(obj)
    cleaned = [copy.deepcopy(entry) if isinstance(entry, dict) else {} for entry in entries]
    obj.Ellipses = cleaned
    if flags is None:
        flags = construction(obj, "Ellipse")
    _write_construction(obj, "Ellipse", list(flags)[: len(cleaned)])
    if groups is None:
        groups = group_membership(obj, "Ellipse")
    _write_group_membership(obj, "Ellipse", list(groups)[: len(cleaned)])


def add_ellipse(obj, entry):
    """Append an ellipse definition and return its index."""
    entries = ellipses(obj)
    entries.append(copy.deepcopy(entry))
    _set_ellipses(obj, entries)
    return len(entries) - 1


def ellipse_shape(obj, index):
    """The real ``Part`` ellipse edge of element *index*, or ``None``."""
    entries = ellipses(obj)
    if not 0 <= index < len(entries):
        return None
    return _ellipse_shape_from_profile(_ellipse_profile(obj.Points, entries[index]))


def ellipse_curve_points(obj, index, steps=None):
    """Points sampled along ellipse *index* for drawing and picking."""
    entries = ellipses(obj)
    if not 0 <= index < len(entries):
        return []
    profile = _ellipse_profile(obj.Points, entries[index])
    if profile is None:
        return []
    step_angle = math.pi / 90.0
    if steps is not None:
        step_angle = abs(profile["end"] - profile["start"]) / max(1, int(steps))
    curve = geometry.ellipse_polyline(
        profile["center"],
        profile["u"],
        profile["v"],
        profile["start"],
        profile["end"],
        step_angle=step_angle,
    )
    return [tuple(float(c) for c in point) for point in (curve or [])]


def circle_points(obj, index):
    """The points an OnCircle constraint holds on the circle at *index*.

    A three-point circle keeps its two extra rim points on the circle with one
    OnCircle row each; this is how the panel knows they belong to the circle
    when it moves, so they travel with it.  A malformed or dangling row is
    skipped rather than raising into a drag.
    """
    found = []
    for constraint in constraints_of(obj):
        if constraint.get("type") != "OnCircle":
            continue
        refs = list(constraint.get("refs") or [])
        if len(refs) != 2:
            continue
        try:
            point, circle = int(refs[0]), int(refs[1])
        except (TypeError, ValueError):
            continue
        if circle == index and point not in found:
            found.append(point)
    return found


def bsplines(obj):
    """The B-spline curve definitions stored on the sketch.

    Each entry is a dictionary with ``poles`` (point indices), ``degree``,
    ``knots``, ``multiplicities``, ``weights`` and ``periodic``.  A malformed
    entry is kept in place as an empty dictionary so the element indices and
    their flags never move apart.
    """
    entries = getattr(obj, "BSplines", None) or []
    return [dict(entry) if isinstance(entry, dict) else {} for entry in entries]


def bspline_poles(obj, index):
    """The point indices of the control poles of B-spline *index*."""
    entries = bsplines(obj)
    if not 0 <= index < len(entries):
        return []
    poles = []
    for value in entries[index].get("poles") or []:
        try:
            number = int(value)
        except (TypeError, ValueError):
            return []
        if not 0 <= number < len(obj.Points):
            return []
        poles.append(number)
    return poles


def _bspline_profile(points, entry):
    """The B-spline definition with pole coordinates, or ``None`` if invalid."""
    if not isinstance(entry, dict):
        return None
    try:
        degree = int(entry.get("degree", 0))
        periodic = bool(entry.get("periodic", False))
        knots = [float(k) for k in entry.get("knots") or []]
        multiplicities = [int(m) for m in entry.get("multiplicities") or []]
        raw_poles = list(entry.get("poles") or [])
        raw_weights = list(entry.get("weights") or [])
    except (TypeError, ValueError):
        return None
    if degree < 1 or len(raw_poles) < 2:
        return None
    if not knots or len(knots) != len(multiplicities):
        return None
    if raw_weights and len(raw_weights) != len(raw_poles):
        return None
    poles = []
    for raw in raw_poles:
        try:
            index = int(raw)
        except (TypeError, ValueError):
            return None
        if not 0 <= index < len(points):
            return None
        poles.append(tuple(float(c) for c in points[index]))
    try:
        weights = [float(w) for w in raw_weights] if raw_weights else [1.0] * len(poles)
    except (TypeError, ValueError):
        return None
    return {
        "poles": poles,
        "degree": degree,
        "knots": knots,
        "multiplicities": multiplicities,
        "weights": weights,
        "periodic": periodic,
    }


def _bspline_curve_from_profile(profile):
    """A real ``Part.BSplineCurve`` for *profile*, or ``None``."""
    if not profile:
        return None
    try:
        curve = Part.BSplineCurve()
        rational = any(abs(weight - 1.0) > 1e-12 for weight in profile["weights"])
        curve.buildFromPolesMultsKnots(
            [App.Vector(*pole) for pole in profile["poles"]],
            list(profile["multiplicities"]),
            list(profile["knots"]),
            bool(profile["periodic"]),
            int(profile["degree"]),
            list(profile["weights"]),
            rational,
        )
    except Exception:
        return None
    return curve


def _bspline_shape_from_profile(profile):
    """A real ``Part`` B-spline edge for *profile*, or ``None``."""
    curve = _bspline_curve_from_profile(profile)
    if curve is None:
        return None
    try:
        return curve.toShape()
    except Exception:
        return None


def _bspline_profile_of_object(obj, index):
    """The resolved B-spline definition of element *index*, or ``None``."""
    entries = bsplines(obj)
    if not 0 <= index < len(entries):
        return None
    return _bspline_profile(obj.Points, entries[index])


def bspline_shape(obj, index):
    """The real ``Part`` B-spline edge of element *index*, or ``None``."""
    return _bspline_shape_from_profile(_bspline_profile_of_object(obj, index))


def bspline_curve_points(obj, index, steps=None):
    """Points sampled along the true B-spline curve of element *index*."""
    profile = _bspline_profile_of_object(obj, index)
    edge = _bspline_shape_from_profile(profile)
    if profile is None or edge is None:
        return []
    if steps is None:
        steps = max(24, min(240, 16 * max(2, len(profile["poles"]))))
    try:
        first = float(edge.FirstParameter)
        last = float(edge.LastParameter)
        return [
            tuple(
                float(c)
                for c in edge.valueAt(first + (last - first) * step / steps)
            )
            for step in range(steps + 1)
        ]
    except Exception:
        return []


def add_bspline(obj, entry):
    """Append a B-spline definition and return its index."""
    entries = bsplines(obj)
    entries.append(copy.deepcopy(entry))
    _set_bsplines(obj, entries)
    return len(entries) - 1


def control_points(
    obj,
    points=(),
    segment_indices=(),
    arc_indices=(),
    circle_indices=(),
    bspline_indices=(),
    ellipse_indices=(),
):
    """Sorted point indices that the selected points and elements control.

    A point controls itself, a segment its two ends, an arc its start, middle
    and end, a circle its centre, rim point and any extra rim points held on
    it, and a B-spline all of its control poles.  Shared points appear once,
    and stale references are skipped.
    """
    count = len(obj.Points)
    found = set()

    def add(value):
        try:
            number = int(value)
        except (TypeError, ValueError):
            return
        if 0 <= number < count:
            found.add(number)

    for index in points:
        add(index)
    pairs = segments(obj)
    for index in segment_indices:
        try:
            number = int(index)
        except (TypeError, ValueError):
            continue
        if 0 <= number < len(pairs):
            for point in pairs[number]:
                add(point)
    triples = arcs(obj)
    for index in arc_indices:
        try:
            number = int(index)
        except (TypeError, ValueError):
            continue
        if 0 <= number < len(triples):
            for point in triples[number]:
                add(point)
    entries = circles(obj)
    for index in circle_indices:
        try:
            number = int(index)
        except (TypeError, ValueError):
            continue
        if 0 <= number < len(entries):
            for point in entries[number]:
                add(point)
            for point in circle_points(obj, number):
                add(point)
    curves = bsplines(obj)
    for index in bspline_indices:
        try:
            number = int(index)
        except (TypeError, ValueError):
            continue
        if 0 <= number < len(curves):
            for point in curves[number].get("poles") or []:
                add(point)
    ellipse_entries = ellipses(obj)
    for index in ellipse_indices:
        try:
            number = int(index)
        except (TypeError, ValueError):
            continue
        if 0 <= number < len(ellipse_entries):
            for key in ("center", "major", "minor"):
                add(ellipse_entries[number].get(key))
    return sorted(found)


def element_normal(obj, kind, index):
    """The plane normal of an arc or circle, or ``None`` when it has none.

    A circle's normal is stored with it; an arc's comes from the plane its three
    points span, so an arc whose points are in a line has no normal to angle.
    """
    if kind == "Circle":
        normals = circle_normals(obj)
        if 0 <= index < len(normals):
            return normals[index]
        return None
    if kind == "Arc":
        triples = arcs(obj)
        if not 0 <= index < len(triples):
            return None
        try:
            first, middle, last = (
                tuple(obj.Points[point]) for point in triples[index]
            )
        except (IndexError, TypeError):
            return None
        return geometry.arc_normal(first, middle, last)
    return None


def _normal_pair(constraint):
    """The subject and reference of a normal-element row, or ``None``.

    The solver owns the row schema, so the one parser is there.  The first
    element is the one the row turns; the second is its reference.
    """
    return solver.normal_pair(constraint)


def _row_subject(constraint):
    """The element a normal-angle row turns, or ``None`` when it is malformed."""
    if constraint.get("type") == "NormalAngleAxis":
        kinds = list(constraint.get("kinds") or ())
        refs = list(constraint.get("refs") or ())
        if len(kinds) != 1 or len(refs) != 1:
            return None
        kind = str(kinds[0])
        if kind not in ("Arc", "Circle"):
            return None
        try:
            return kind, int(refs[0])
        except (TypeError, ValueError):
            return None
    pair = _normal_pair(constraint)
    return None if pair is None else pair[0]


def normal_angle_subject(constraint):
    """The ``(kind, index)`` a normal-angle row turns, or ``None``."""
    return _row_subject(constraint)


def _normal_rows(obj, kind, index):
    """The normal-angle rows that turn one element, with their indices."""
    found = []
    for number, constraint in enumerate(constraints_of(obj)):
        if constraint.get("type") not in solver.NORMAL_CONSTRAINTS:
            continue
        if _row_subject(constraint) == (str(kind), int(index)):
            found.append((number, constraint))
    return found


def _angle_value(value):
    """An angle from a row, in radians, or ``None`` when it is not usable."""
    try:
        target = math.radians(float(value))
    except (TypeError, ValueError):
        return None
    if not math.isfinite(target) or not 0.0 <= target <= math.pi:
        return None
    return target


def _row_reference(obj, constraint, subject, stack, memo):
    """The unit a row measures from: a global axis or another element's normal."""
    if constraint.get("type") == "NormalAngleAxis":
        return _axis_vector(constraint.get("axis"))
    pair = _normal_pair(constraint)
    if pair is None or pair[0] != subject:
        return None
    return _target_for(obj, pair[1], stack=stack, memo=memo)


def _axis_vector(axis):
    """The unit vector of a stored axis name or number, or ``None``."""
    try:
        if isinstance(axis, str):
            axis = "XYZ".index(axis.strip().upper())
        axis = int(axis)
        if not 0 <= axis < 3:
            return None
    except (TypeError, ValueError):
        return None
    vector = [0.0, 0.0, 0.0]
    vector[axis] = 1.0
    return tuple(vector)


def _cone_normal(normal, axis, target):
    """The normal nearest *normal* at *target* radians from *axis*."""
    angle = geometry.angle_between(normal, axis)
    if abs(angle - target) <= 1e-12:
        return geometry.unit(normal)
    turn = geometry.unit(geometry.cross(normal, axis))
    if geometry.length(turn) < 1e-12:
        turn = geometry.unit(geometry.cross(normal, (1.0, 0.0, 0.0)))
        if geometry.length(turn) < 1e-12:
            turn = geometry.unit(geometry.cross(normal, (0.0, 1.0, 0.0)))
    if geometry.length(turn) < 1e-12:
        return None
    return geometry.unit(geometry.rotate(normal, turn, angle - target))


def _cone_pair(axis_a, target_a, axis_b, target_b):
    """The normals at both angles to two non-parallel axes, or ``None``.

    The two dot products put the normal on a line parallel to the cross
    product; where that line meets the unit sphere gives the two answers.
    """
    cosine = geometry.dot(axis_a, axis_b)
    determinant = 1.0 - cosine * cosine
    if abs(determinant) < 1e-12:
        return None
    cosine_a = math.cos(target_a)
    cosine_b = math.cos(target_b)
    first = (cosine_a - cosine * cosine_b) / determinant
    second = (cosine_b - cosine * cosine_a) / determinant
    middle = geometry.add(
        geometry.scale(axis_a, first), geometry.scale(axis_b, second)
    )
    squared = geometry.dot(middle, middle)
    if squared > 1.0 + 1e-9:
        return None
    direction = geometry.unit(geometry.cross(axis_a, axis_b))
    height = math.sqrt(max(0.0, 1.0 - squared))
    return [
        geometry.unit(geometry.add(middle, geometry.scale(direction, height))),
        geometry.unit(geometry.add(middle, geometry.scale(direction, -height))),
    ]


def _same_cone(axis, target):
    """The same cone with a canonical axis direction.

    A cone around an axis and one around its opposite hold the same normals
    once the opposite's angle is measured from the other side.  Flipping the
    axis to a fixed side and taking the supplement of its angle lets two rows
    that describe that one cone compare equal: a reference normal of -Z at
    120 degrees is +Z at 60 degrees, not a second, unrelated cone.
    """
    axis = geometry.unit(axis)
    if geometry.length(axis) < 1e-12:
        return axis, target
    largest = max(range(3), key=lambda index: abs(axis[index]))
    if axis[largest] < 0.0:
        return geometry.scale(axis, -1.0), math.pi - target
    return axis, target


def _target_from_cones(normal, wanted):
    """The normal nearest *normal* that meets every ``(axis, angle)`` cone."""
    wanted = [_same_cone(axis, target) for axis, target in wanted]
    if not wanted:
        return normal
    if len(wanted) == 1:
        return _cone_normal(normal, *wanted[0])

    # Find two rows that are not the same cone; if every row shares one axis,
    # their values have to agree and one cone says it all.
    pair = None
    saw_skew = False
    for first in range(len(wanted)):
        for second in range(first + 1, len(wanted)):
            if (
                geometry.length(
                    geometry.cross(wanted[first][0], wanted[second][0])
                )
                < 1e-9
            ):
                continue
            saw_skew = True
            pair = _cone_pair(
                wanted[first][0],
                wanted[first][1],
                wanted[second][0],
                wanted[second][1],
            )
            if pair is not None:
                break
        if pair is not None:
            break
    if pair is None:
        if saw_skew:
            return None
        first = wanted[0]
        for axis, target in wanted[1:]:
            if abs(target - first[1]) > 1e-9:
                return None
        return _cone_normal(normal, *first)

    candidates = []
    for candidate in pair:
        if all(
            abs(geometry.angle_between(candidate, axis) - target) <= 1e-7
            for axis, target in wanted
        ):
            candidates.append(candidate)
    if not candidates:
        return None
    return max(candidates, key=lambda candidate: geometry.dot(candidate, normal))


def _target_for(obj, key, extra=None, override=None, stack=(), memo=None):
    """The unit normal one element can take after all its normal-angle rows.

    The reference of a normal-element row is resolved first, so a chain of
    angles settles from the far end back: the second element's own target is
    used, not the normal it has when the row is read.  A cycle, a missing
    plane, or a set of cones with no common direction gives ``None``.
    """
    if memo is None:
        memo = {}
    if key in memo:
        return memo[key]
    if key in stack:
        return None
    kind, index = key
    current = element_normal(obj, kind, index)
    if current is None:
        return None
    normal = geometry.unit(current)
    if geometry.length(normal) < 1e-12:
        return None

    wanted = []
    for number, constraint in _normal_rows(obj, kind, index):
        value = constraint.get("value")
        if override is not None and number == override[0]:
            value = override[1]
        target = _angle_value(value)
        axis = _row_reference(obj, constraint, key, stack + (key,), memo)
        if target is None or axis is None:
            return None
        wanted.append((axis, target))

    if extra is not None and _row_subject(extra) == key:
        target = _angle_value(extra.get("value"))
        axis = _row_reference(obj, extra, key, stack + (key,), memo)
        if target is None or axis is None:
            return None
        wanted.append((axis, target))

    result = _target_from_cones(normal, wanted)
    memo[key] = result
    return result


def normal_angle_target(obj, kind, index, extra=None, override=None):
    """A unit normal that meets every angle row of one element, or ``None``.

    The rows are cones around their axes: a global axis, or another element's
    plane normal.  One row gives the nearest normal on its cone; two
    non-parallel rows give the two points where their cones meet, and the
    current normal picks the nearer.  A set with no common normal - 60° from
    each of three axes, say - has no point on all the cones and returns
    ``None``, so the panel can refuse it before it becomes a row.

    A normal-element row is resolved against the reference element's own target
    normal, so a chain of rows settles from the far end back.  A cycle has no
    first element to settle and returns ``None``.
    """
    return _target_for(obj, (str(kind), int(index)), extra=extra, override=override)


def _rotation_axis_angle(current, target):
    """The shortest turn from one normal to another, or ``None`` if none is needed."""
    current = geometry.unit(current)
    target = geometry.unit(target)
    if geometry.length(current) < 1e-12 or geometry.length(target) < 1e-12:
        return None
    angle = geometry.angle_between(current, target)
    if angle <= 1e-12:
        return None
    axis = geometry.unit(geometry.cross(current, target))
    if geometry.length(axis) < 1e-12:
        # Exactly opposite: any quarter turn is the same, so pick one.
        axis = geometry.unit(geometry.cross(current, (1.0, 0.0, 0.0)))
        if geometry.length(axis) < 1e-12:
            axis = geometry.unit(geometry.cross(current, (0.0, 1.0, 0.0)))
        angle = math.pi
    return axis, angle


def apply_normal_angles(obj):
    """Turn each circle or arc that has normal-angle rows about its centre.

    The turn is rigid: the centre stays, the radius stays, and every point on
    the element goes round with its plane.  A circle's stored normal turns with
    it; an arc's normal comes from its three points.  Lock points are
    re-pinned where the turn puts them, so a Lock follows the element instead
    of fighting it.  Returns the row indices whose angles no single normal can
    meet.
    """
    elements = {}
    for number, constraint in enumerate(constraints_of(obj)):
        if constraint.get("type") not in solver.NORMAL_CONSTRAINTS:
            continue
        key = _row_subject(constraint)
        if key is None:
            continue
        elements.setdefault(key, []).append(number)
    if not elements:
        return []

    moved = {}
    normals = circle_normals(obj)
    changed_normals = False
    unapplied = []
    entries = circles(obj)
    triples = arcs(obj)
    targets = {
        key: normal_angle_target(obj, *key) for key in elements
    }
    turned_groups = set()
    user_locked = set()
    for constraint in constraints_of(obj):
        if constraint.get("type") != "Lock":
            continue
        for raw in constraint.get("refs") or []:
            try:
                user_locked.add(int(raw))
            except (TypeError, ValueError):
                continue

    def effective(position_point):
        if position_point in moved:
            return moved[position_point]
        return tuple(float(c) for c in obj.Points[position_point])

    def group_id_of(kind, index, points):
        group_id = group_of_element(obj, kind, index)
        if group_id:
            return group_id
        for point in points:
            group_id = point_group(obj, point)
            if group_id:
                return group_id
        return 0

    def turn_group(group_id, centre, axis, angle):
        """Turn every point of *group_id* rigidly about its centre or Lock.

        With one user-locked member the turn pivots on that member, so its
        Lock stays where it is instead of following the turn.  Several locked
        members can stay put only when they lie on the turn axis; otherwise the
        solver is left to settle the rows.
        """
        members = group_points_of(obj, group_id)
        if not members:
            return False
        locked_members = [point for point in members if point in user_locked]
        fixed = set()
        pivot = centre
        if locked_members:
            axis_length = geometry.length(axis)
            if axis_length < 1e-12:
                return False
            unit_axis = geometry.unit(axis)
            pivot = effective(locked_members[0])
            for point in locked_members[1:]:
                across = geometry.cross(
                    geometry.sub(effective(point), pivot), unit_axis
                )
                if geometry.length(across) > 1e-5:
                    return False
            fixed = set(locked_members)
        for point in members:
            if point in fixed:
                continue
            position = effective(point)
            moved[point] = geometry.add(
                pivot,
                geometry.rotate(geometry.sub(position, pivot), axis, angle),
            )
        member_set = set(members)
        for other, (other_centre, other_rim) in enumerate(entries):
            affected = {other_centre, other_rim}
            affected.update(circle_points(obj, other))
            if (
                group_of_element(obj, "Circle", other) == group_id
                or affected & member_set
            ):
                current_normal = (
                    normals[other]
                    if other < len(normals)
                    else (0.0, 0.0, 1.0)
                )
                normals[other] = geometry.unit(
                    geometry.rotate(current_normal, axis, angle)
                )
        return True

    for (kind, index), numbers in elements.items():
        target = targets.get((kind, index))
        if target is None:
            unapplied.extend(numbers)
            continue
        if kind == "Circle":
            if not 0 <= index < len(entries):
                unapplied.extend(numbers)
                continue
            centre_index, rim_index = entries[index]
            try:
                centre = effective(centre_index)
            except (IndexError, TypeError):
                unapplied.extend(numbers)
                continue
            current = normals[index] if index < len(normals) else (0.0, 0.0, 1.0)
            rotation = _rotation_axis_angle(current, target)
            rim_points = [rim_index]
            rim_points.extend(
                point
                for point in circle_points(obj, index)
                if point not in rim_points
            )
            group_id = group_id_of(
                "Circle", index, [centre_index] + rim_points
            )
            if group_id:
                # A grouped circle turns with its whole group.  The turn is
                # rigid about the circle centre, so the RigidGroup row stays
                # satisfied; a user Lock on a member follows the turn and is
                # re-pinned below, as it is for an ungrouped circle.
                if group_id in turned_groups:
                    continue
                if rotation is not None:
                    axis, angle = rotation
                    if turn_group(group_id, centre, axis, angle):
                        turned_groups.add(group_id)
                        normals[index] = target
                        changed_normals = True
                else:
                    normals[index] = target
                    changed_normals = True
                continue
            if rotation is not None:
                axis, angle = rotation
                for point in rim_points:
                    if point == centre_index:
                        continue
                    try:
                        position = effective(point)
                    except (IndexError, TypeError):
                        continue
                    moved[point] = geometry.add(
                        centre,
                        geometry.rotate(
                            geometry.sub(position, centre), axis, angle
                        ),
                    )
            normals[index] = target
            changed_normals = True
        elif kind == "Arc":
            if not 0 <= index < len(triples):
                unapplied.extend(numbers)
                continue
            triple = triples[index]
            try:
                positions = [effective(point) for point in triple]
            except (IndexError, TypeError):
                unapplied.extend(numbers)
                continue
            circle = geometry.circle_through(*positions)
            if circle is None:
                unapplied.extend(numbers)
                continue
            centre = circle[0]
            current = geometry.unit(
                geometry.cross(
                    geometry.sub(positions[1], positions[0]),
                    geometry.sub(positions[2], positions[0]),
                )
            )
            rotation = _rotation_axis_angle(current, target)
            group_id = group_id_of("Arc", index, triple)
            if group_id:
                if group_id in turned_groups:
                    continue
                if rotation is not None:
                    axis, angle = rotation
                    if turn_group(group_id, centre, axis, angle):
                        turned_groups.add(group_id)
                continue
            if rotation is not None:
                axis, angle = rotation
                for point, position in zip(triple, positions):
                    moved[point] = geometry.add(
                        centre,
                        geometry.rotate(
                            geometry.sub(position, centre), axis, angle
                        ),
                    )
        else:
            unapplied.extend(numbers)

    if moved:
        points = [App.Vector(*point) for point in obj.Points]
        for number, position in moved.items():
            if 0 <= number < len(points):
                points[number] = App.Vector(*position)
        obj.Points = points
    if changed_normals:
        _set_circles(obj, circles(obj), normals, construction(obj, "Circle"))

    # A Lock on a point that turned with its element pins the new position.
    constraints = constraints_of(obj)
    touched = False
    for constraint in constraints:
        if constraint.get("type") != "Lock":
            continue
        refs = list(constraint.get("refs") or [])
        values = list(constraint.get("value") or [])
        if len(values) < 3 * len(refs):
            continue
        changed = False
        for slot, ref in enumerate(refs):
            try:
                ref = int(ref)
            except (TypeError, ValueError):
                continue
            if ref in moved:
                values[3 * slot : 3 * slot + 3] = [
                    float(component) for component in moved[ref]
                ]
                changed = True
        if changed:
            constraint["value"] = values
            touched = True
    if touched:
        _set_constraints(obj, constraints)
    return unapplied


def circle_normals(obj):
    """The plane normal of each circle, as unit vectors, one per circle.

    A missing entry is filled in with the sketch plane's normal rather than left
    for a caller to trip over, so the lists always line up with the circles.
    """
    entries = circles(obj)
    values = list(getattr(obj, "CircleNormals", None) or [])
    normals = []
    for entry in values[: len(entries)]:
        normal = tuple(float(c) for c in entry)
        if geometry.length(normal) < 1e-9:
            normal = (0.0, 0.0, 1.0)
        normals.append(geometry.unit(normal))
    normals.extend([(0.0, 0.0, 1.0)] * (len(entries) - len(normals)))
    return normals


def element_radius(obj, kind, index):
    """The radius of the arc or circle at *index*, or ``None`` when it has none.

    An arc is the circle through its three points, so an arc whose points are
    in a line has no radius; a circle's is what its plane shows, and a circle
    whose rim point sits on its centre has none either.  The arc's radius comes
    from the solver, so the panel and the solve always agree on it.
    """
    if kind == "Arc":
        triples = arcs(obj)
        if not 0 <= index < len(triples):
            return None
        # The solver's own rule, so the number the panel offers is the number
        # the solve measures - including where an almost flat arc sits.
        radius = solver.arc_radius(list(obj.Points), triples[index])
        return None if radius is None else float(radius)
    if kind == "Circle":
        entries = circles(obj)
        if not 0 <= index < len(entries):
            return None
        # The solver's own rule here too, planes included.
        radius = solver.circle_radius(
            list(obj.Points), entries[index], circle_normals(obj)[index]
        )
        return None if radius is None else float(radius)
    return None


def element_length(obj, kind, index):
    """The length along an element, or ``None`` when it has none to compare.

    A segment's length is the distance between its ends, an arc's is the length
    along its curve from one end to the other through its middle point, and a
    circle's is its circumference.  ``None`` covers a missing element, a segment
    of no length, an arc whose points are in a line, and a circle whose rim
    point sits on its centre.  The solver measures the same values, so the panel
    and the solve always agree.
    """
    if kind == "Segment":
        length = segment_length(obj, index)
        if length is None or length < 1e-12:
            return None
        return float(length)
    if kind == "Arc":
        triples = arcs(obj)
        if not 0 <= index < len(triples):
            return None
        length = solver.arc_length(list(obj.Points), triples[index])
        if length is None or length < 1e-12:
            return None
        return float(length)
    if kind == "Circle":
        radius = element_radius(obj, "Circle", index)
        if radius is None or radius < 1e-12:
            return None
        return 2.0 * math.pi * float(radius)
    return None


def circle_radius(obj, index):
    """The radius of the circle at *index*, measured in its own plane.

    ``None`` when there is no such circle.  The value can be nothing, for two
    points that ended up on one spot: that circle has no edge and no name, but
    it is still there to be dragged out again.
    """
    entries = circles(obj)
    if not 0 <= index < len(entries):
        return None
    centre, rim = entries[index]
    points = [tuple(float(c) for c in point) for point in obj.Points]
    if not (0 <= centre < len(points) and 0 <= rim < len(points)):
        return None
    return _circle_radius(points, (centre, rim), circle_normals(obj)[index])



def add_arc(obj, first, middle, last):
    """Append an arc through three point indices and return its index.

    The arc runs from *first* to *last* through *middle*, so the middle point is
    what bulges it.  All three have to be different points of the sketch; three
    that lie on one line are allowed and draw as the straight edge the arc
    collapses to, which is what a fillet at its largest radius can need.  The
    same three points again would be an identical edge nobody can see or pick
    apart, so that is refused, in either direction.
    """
    count = len(obj.Points)
    for index in (first, middle, last):
        if not 0 <= int(index) < count:
            raise ValueError("an arc needs three points of the sketch")
    if len({int(first), int(middle), int(last)}) < 3:
        raise ValueError("an arc needs three different points")
    triple = (int(first), int(middle), int(last))
    existing = arcs(obj)
    if triple in existing or triple[::-1] in existing:
        raise ValueError("an arc through those three points is already there")
    triples = existing + [triple]
    _set_arcs(obj, triples)
    return len(triples) - 1


def circle_exists(obj, centre, rim, normal):
    """Whether that circle - those two points facing that way - is already there.

    The facing is compared either way round: a normal turned over draws the
    same circle, so it is the same edge nobody could tell apart.
    """
    facing = geometry.unit(tuple(float(c) for c in normal))
    for index, entry in enumerate(circles(obj)):
        if entry == (int(centre), int(rim)) and abs(
            geometry.dot(circle_normals(obj)[index], facing)
        ) > 1.0 - 1e-9:
            return True
    return False


def add_circle(obj, centre, rim, normal):
    """Append a circle through two point indices and return its index.

    *centre* is the sketch point at the middle and *rim* a point the circle runs
    through, so the radius is their distance measured in the circle's plane;
    *normal* is that plane's normal, taken as it is given (the view decides it
    when the tool draws one).  All three have to make a circle: two different
    points of the sketch, and a normal with a direction.  The same circle twice
    - the same centre and rim facing the same way - would be an identical edge
    nobody could see or pick apart, so that is refused.
    """
    count = len(obj.Points)
    try:
        centre, rim = int(centre), int(rim)
    except (TypeError, ValueError):
        raise ValueError("a circle needs two points of the sketch")
    for index in (centre, rim):
        if not 0 <= index < count:
            raise ValueError("a circle needs two points of the sketch")
    if centre == rim:
        raise ValueError("a circle needs two different points")
    facing = tuple(float(c) for c in normal)
    if geometry.length(facing) < 1e-6:
        raise ValueError("a circle needs a plane to be drawn in")
    facing = geometry.unit(facing)
    points = [tuple(float(c) for c in point) for point in obj.Points]
    if _circle_radius(points, (centre, rim), facing) <= MIN_EDGE_LENGTH:
        raise ValueError(
            "a circle needs a radius: the rim point cannot sit on the line "
            "through the centre along the plane's normal"
        )
    if circle_exists(obj, centre, rim, facing):
        raise ValueError("a circle through those two points is already there")
    entries = circles(obj)
    _set_circles(obj, entries + [(centre, rim)], circle_normals(obj) + [facing])
    return len(entries)


# -- helixes and flat spirals --------------------------------------------------

#: Helix and spiral parameters that can be driven by expressions.
HELIX_EXPRESSION_FIELDS = (
    "pitch",
    "start_radius",
    "end_radius",
    "start_clock",
    "end_clock",
    "turns",
)

#: Helix expression fields measured as an angle, not a length.
HELIX_ANGLE_EXPRESSION_FIELDS = ("start_clock", "end_clock")

#: Helix expression fields measured as a plain dimensionless number.
HELIX_NUMBER_EXPRESSION_FIELDS = ("turns",)

#: The only expression fields a closed loop helix supports.
HELIX_CLOSED_EXPRESSION_FIELDS = ("start_radius", "start_clock", "turns")


def _helix_expression_family(field):
    if str(field) in HELIX_NUMBER_EXPRESSION_FIELDS:
        return "Number"
    return (
        "Angle"
        if str(field) in HELIX_ANGLE_EXPRESSION_FIELDS
        else "Length"
    )


def _closed_expression_error(raw_expressions):
    """Message when a closed helix expression uses an unsupported field."""
    if not isinstance(raw_expressions, dict):
        return ""
    for field, text in raw_expressions.items():
        if not str(text or "").strip():
            continue
        if str(field) not in HELIX_CLOSED_EXPRESSION_FIELDS:
            return (
                "A closed helix supports expressions only on its radius, "
                "clock angle and turns."
            )
    return ""


def helices(obj):
    """The helix and spiral definitions stored on the sketch."""
    return list(getattr(obj, "Helices", None) or [])


def _helix_expressions_of(entry):
    raw = entry.get("expressions") if isinstance(entry, dict) else None
    if not isinstance(raw, dict):
        return {}
    result = {}
    for field in HELIX_EXPRESSION_FIELDS:
        text = str(raw.get(field) or "").strip()
        if text:
            result[field] = text
    return result


def _helix_expression_properties_of(entry):
    raw = entry.get("expression_properties") if isinstance(entry, dict) else None
    if not isinstance(raw, dict):
        return {}
    result = {}
    for field in HELIX_EXPRESSION_FIELDS:
        prop = str(raw.get(field) or "").strip()
        if prop:
            result[field] = prop
    return result


def _prune_helix_expression_properties(obj, entries):
    """Remove hidden helix expression properties no helix uses any more."""
    used = set()
    for entry in entries or []:
        used.update(_helix_expression_properties_of(entry).values())
    expressions.prune_expression_properties_with_prefix(
        obj, expressions.HELIX_EXPRESSION_PREFIX, used
    )


def _set_helices(obj, entries, prune=True):
    """Store the helix definitions, adding the property on an older sketch."""
    if not hasattr(obj, "Helices"):
        Sketch3D._add_properties(obj)
    # Deep copies keep FreeCAD's undo snapshots independent of later edits.
    obj.Helices = [copy.deepcopy(entry) for entry in entries]
    proxy = getattr(obj, "Proxy", None)
    cache = getattr(proxy, "_helix_geometry_cache", None)
    if isinstance(cache, dict):
        for key in [key for key in cache if key >= len(entries)]:
            cache.pop(key, None)
    if prune:
        _prune_helix_expression_properties(obj, obj.Helices)


def _check_helix_turns_value(value, spec=None):
    """Check a turns expression value against the helix's global limits."""
    if value <= 1e-9:
        raise ValueError("The number of turns must be greater than zero.")
    if value > helix.MAX_TURNS + 1e-9:
        raise ValueError(
            "The number of turns must be {} or less.".format(
                int(helix.MAX_TURNS)
            )
        )
    if not isinstance(spec, dict):
        return value
    if spec.get("closed"):
        if value <= 1.0 + 1e-9:
            raise ValueError("A closed loop helix needs more than one turn.")
        return value
    if str(spec.get("kind") or "path") == "spiral":
        if value < 0.001 - 1e-9:
            raise ValueError("A flat spiral needs at least 0.001 turns.")
        try:
            span = abs(
                float(spec.get("end_radius", 0.0))
                - float(spec.get("start_radius", 0.0))
            )
        except (TypeError, ValueError):
            span = 0.0
        if span > 0.0 and span / value > 1e9 + 1e-6:
            raise ValueError(
                "The flat spiral pitch must be 1e9 mm or less; use more "
                "turns or reduce the radius difference."
            )
        return value
    if value < 1.0 - 1e-9:
        raise ValueError("An open path helix needs at least one turn.")
    return value


def evaluate_helix_expression(obj, field, expression, spec=None):
    """Evaluate a helix parameter expression in its parameter's unit.

    Lengths are in millimetres, angles in degrees and turns are a plain
    number. Raises ``ValueError`` with a message for the user when the
    expression is invalid, has the wrong unit or gives a value outside the
    parameter's range.
    """
    field = str(field)
    if field not in HELIX_EXPRESSION_FIELDS:
        raise ValueError("Unknown helix parameter.")
    family = _helix_expression_family(field)
    if family == "Number":
        kind = "Number"
    elif family == "Angle":
        kind = "ClockAngle"
    else:
        kind = "Length"
    try:
        value = expressions.evaluate_expression(
            obj, expression, kind, constraints=constraints_of(obj)
        )
    except ValueError as error:
        raise ValueError(str(error)) from None
    value = float(value)
    if not math.isfinite(value):
        raise ValueError("Enter a finite value.")
    if family == "Number":
        return _check_helix_turns_value(value, spec)
    if family == "Angle":
        if value < -1e-9 or value > 360.0 + 1e-9:
            raise ValueError("A clock angle has to be from 0 to 360 degrees.")
        return max(0.0, min(360.0, value))
    if field == "pitch" and value <= helix.PITCH_TOL:
        raise ValueError("Pitch must be greater than zero.")
    if field in ("start_radius", "end_radius") and value < 0.0:
        raise ValueError("Radii cannot be negative.")
    if value > 1e9 + 1e-6:
        raise ValueError("Enter a value up to 1e9 mm.")
    return value


def _resolve_helix_expressions(obj, spec, raw_expressions):
    """Resolve helix parameter expressions into *spec*.

    Returns ``(resolved_spec, normalized_expressions, expression_values)``.
    """
    resolved = dict(spec)
    normalized = {}
    values = {}
    raw = raw_expressions if isinstance(raw_expressions, dict) else {}
    for field in HELIX_EXPRESSION_FIELDS:
        expression = str(raw.get(field) or "").strip()
        if not expression:
            continue
        text = expressions.normalize_expression(obj, expression)
        if not text:
            raise ValueError("Enter an expression.")
        value = evaluate_helix_expression(obj, field, text, spec=resolved)
        normalized[field] = text
        values[field] = value
        if field == "start_radius" and str(
            spec.get("start_condition") or "Free"
        ) == "Continuous":
            continue
        if field == "end_radius" and str(
            spec.get("end_condition") or "Free"
        ) == "Continuous":
            continue
        resolved[field] = value
    if "turns" in normalized:
        if "pitch" in normalized:
            raise ValueError(
                "Use an expression on either Pitch or Turns, not both."
            )
        resolved["turn_drive"] = True
        resolved["clock_drive"] = False
        resolved["hold_turns"] = False
    if spec.get("closed") and "start_radius" in normalized:
        resolved["end_radius"] = float(resolved["start_radius"])
    return resolved, normalized, values


def _bind_helix_expression_properties(
    obj, expression_values, expressions_map, properties_map
):
    """Create or update the hidden typed properties of helix expressions."""
    bound = {}
    for field, expression in expressions_map.items():
        family = _helix_expression_family(field)
        if family == "Angle":
            property_type = "App::PropertyAngle"
        elif family == "Number":
            property_type = "App::PropertyFloat"
        else:
            property_type = "App::PropertyLength"
        prop = expressions.ensure_typed_expression_property(
            obj,
            properties_map.get(field),
            property_type,
            expressions.HELIX_EXPRESSION_PREFIX,
            "Value of a helix parameter expression",
        )
        value = float(expression_values.get(field, 0.0))
        if not expressions.expression_bound(obj, prop, expression):
            expressions.bind_expression_property(obj, prop, expression, value)
        else:
            try:
                setattr(obj, prop, value)
            except Exception:
                pass
        bound[field] = prop
    return bound


def _helix_params_fallback(entry):
    mode = str(entry.get("pitch_mode") or "Average")
    pitch = float(entry.get("pitch", 1.0))
    return {
        "kind": str(entry.get("kind") or "path"),
        "hand": str(entry.get("hand") or "Right"),
        "pitch": pitch,
        "pitch_mode": mode,
        "pitch_values": {mode: pitch},
        "start_radius": float(entry.get("start_radius", 0.0)),
        "end_radius": float(entry.get("end_radius", 0.0)),
        "start_condition": str(entry.get("start_condition") or "Free"),
        "end_condition": str(entry.get("end_condition") or "Free"),
        "closed": bool(entry.get("closed", False)),
        "start_clock": float(entry.get("start_clock", 0.0) or 0.0),
        "end_clock": float(entry.get("end_clock", 0.0) or 0.0),
        "lock_clocks": bool(entry.get("lock_clocks", True)),
        "base_turns": int(entry.get("base_turns", 1) or 1),
    }


def _helix_update_spec(obj, index, entry, values=None):
    """Build an update_helix spec from the helix's current measured values."""
    kind = str(entry.get("kind") or "path")
    params = helix_parameters(obj, index) or _helix_params_fallback(entry)
    params = dict(params)
    params.pop("warning", None)
    params.pop("expressions", None)
    params.pop("kind", None)
    start_clock = float(
        params.get("start_clock", entry.get("start_clock", 0.0)) or 0.0
    )
    if kind == "path":
        spec = {
            "kind": "path",
            "path": [list(item) for item in entry.get("path") or []],
            "start_clock": start_clock,
        }
    else:
        spec = {
            "kind": "spiral",
            "centre": entry.get("centre"),
            "normal": list(entry.get("normal") or (0.0, 0.0, 1.0)),
            "reference": list(entry.get("reference") or (0.0, 1.0, 0.0)),
            "start_clock": start_clock,
        }
    for key in (
        "hand",
        "pitch",
        "pitch_mode",
        "start_radius",
        "end_radius",
        "start_condition",
        "end_condition",
        "closed",
        "end_clock",
        "lock_clocks",
        "base_turns",
    ):
        if key in params:
            spec[key] = params[key]
    if values:
        spec.update(values)
    return spec


def _sync_helix_expressions(obj):
    """Evaluate helix parameter expressions; return True when geometry changed."""
    entries = helices(obj)
    if not entries:
        return False
    changed = False
    for index in range(len(entries)):
        entries = helices(obj)
        if not 0 <= index < len(entries):
            continue
        entry = entries[index]
        if not isinstance(entry, dict):
            continue
        expr_map = _helix_expressions_of(entry)
        if not expr_map:
            continue
        props_map = _helix_expression_properties_of(entry)
        try:
            spec = _helix_update_spec(obj, index, entry)
            resolved, normalized, values = _resolve_helix_expressions(
                obj, spec, expr_map
            )
        except Exception as error:
            App.Console.PrintWarning(
                "Sketch3D: expression on helix {} failed: {}\n".format(
                    index + 1, error
                )
            )
            continue
        values_changed = False
        for field in normalized:
            # Turns is not stored directly on the entry; the geometry comparison
            # below compares the built turn count (including closed snapping).
            if field == "turns":
                continue
            if field == "start_radius" and str(
                spec.get("start_condition") or "Free"
            ) == "Continuous":
                continue
            if field == "end_radius" and str(
                spec.get("end_condition") or "Free"
            ) == "Continuous":
                continue
            try:
                old_value = float(entry.get(field, 0.0))
            except (TypeError, ValueError):
                old_value = 0.0
            if abs(old_value - float(resolved[field])) > 1e-12:
                values_changed = True
                break
        bindings_ok = True
        for field, expression in normalized.items():
            prop = props_map.get(field)
            if not prop or not expressions.expression_bound(obj, prop, expression):
                bindings_ok = False
                break
        update_spec = dict(resolved)
        update_spec["expressions"] = normalized
        geometry_matches = False
        if not values_changed and bindings_ok:
            try:
                candidate = build_helix_candidate(obj, update_spec)
                current = _helix_geometry(obj, entry, cache_index=index)
            except Exception:
                candidate = None
                current = None
            if candidate is not None and current is not None:
                geometry_matches = (
                    abs(float(candidate["turns"]) - float(current["turns"])) <= 1e-6
                    and abs(
                        float(candidate["start_clock"]) - float(current["start_clock"])
                    ) <= 1e-6
                    and abs(
                        float(candidate["end_clock"]) - float(current["end_clock"])
                    ) <= 1e-6
                    and abs(
                        float(candidate["start_radius"])
                        - float(current["start_radius"])
                    ) <= 1e-6
                    and abs(
                        float(candidate["end_radius"])
                        - float(current["end_radius"])
                    ) <= 1e-6
                )
        if not values_changed and bindings_ok and geometry_matches:
            continue
        ok, message = update_helix(obj, index, update_spec)
        if not ok:
            App.Console.PrintWarning(
                "Sketch3D: expression on helix {} failed: {}\n".format(
                    index + 1, message
                )
            )
            continue
        if values_changed or not geometry_matches:
            changed = True
    return changed


def set_helix_expression(obj, index, field, expression):
    """Drive helix parameter *field* with an expression, or clear it when empty."""
    entries = helices(obj)
    try:
        index = int(index)
    except (TypeError, ValueError):
        return False
    if not 0 <= index < len(entries):
        return False
    field = str(field)
    if field not in HELIX_EXPRESSION_FIELDS:
        return False
    entry = entries[index]
    expr_map = _helix_expressions_of(entry)
    text = str(expression or "").strip()
    if text:
        expr_map[field] = text
    else:
        expr_map.pop(field, None)
    spec = _helix_update_spec(obj, index, entry)
    spec["expressions"] = expr_map
    ok, message = update_helix(obj, index, spec)
    if not ok:
        raise ValueError(message or "The helix expression could not be set.")
    return True


def clear_helix_expression(obj, index, field):
    """Remove the expression from helix parameter *field*, keeping its value."""
    return set_helix_expression(obj, index, field, "")


def _point_tuple(obj, index):
    return tuple(float(c) for c in obj.Points[index])


def _path_clock_meta(path_refs, end):
    """Metadata a path ClockAngle row needs to find its tangent again."""
    if end == "start":
        kind, index, reverse = path_refs[0][0], int(path_refs[0][1]), bool(path_refs[0][2])
        path_end = 1 if reverse else 0
        sign = -1 if reverse else 1
    else:
        kind, index, reverse = path_refs[-1][0], int(path_refs[-1][1]), bool(path_refs[-1][2])
        path_end = 0 if reverse else 1
        sign = -1 if reverse else 1
    return {
        "path_kind": str(kind),
        "path_ref": index,
        "path_end": path_end,
        "path_sign": sign,
    }


def _clock_row_for_spec(spec, end, line_index, clock_degrees, clock_frame=None):
    if clock_frame:
        return {
            "type": "ClockAngle",
            "refs": [int(line_index)],
            "kinds": ["Segment"],
            "value": float(clock_degrees),
            "normal": [float(c) for c in clock_frame["normal"]],
            "reference": [float(c) for c in clock_frame["reference"]],
        }
    if str(spec.get("kind")) == "path":
        row = {
            "type": "ClockAngle",
            "refs": [int(line_index)],
            "kinds": ["Segment"],
            "value": float(clock_degrees),
        }
        row.update(_path_clock_meta(spec.get("path") or [], end))
        return row
    return {
        "type": "ClockAngle",
        "refs": [int(line_index)],
        "kinds": ["Segment"],
        "value": float(clock_degrees),
        "normal": [float(c) for c in spec.get("normal") or (0.0, 0.0, 1.0)],
        "reference": [float(c) for c in spec.get("reference") or (0.0, 1.0, 0.0)],
    }


def _clock_row_for_helix(entry, end, line_index, clock_degrees):
    if str(entry.get("kind")) == "path":
        frame = entry.get("clock_frame")
        if isinstance(frame, dict) and frame.get("normal") and frame.get("reference"):
            return {
                "type": "ClockAngle",
                "refs": [int(line_index)],
                "kinds": ["Segment"],
                "value": float(clock_degrees),
                "normal": [float(c) for c in frame["normal"]],
                "reference": [float(c) for c in frame["reference"]],
            }
        row = {
            "type": "ClockAngle",
            "refs": [int(line_index)],
            "kinds": ["Segment"],
            "value": float(clock_degrees),
        }
        row.update(_path_clock_meta(entry.get("path") or [], end))
        return row
    return {
        "type": "ClockAngle",
        "refs": [int(line_index)],
        "kinds": ["Segment"],
        "value": float(clock_degrees),
        "normal": [float(c) for c in entry.get("normal") or (0.0, 0.0, 1.0)],
        "reference": [float(c) for c in entry.get("reference") or (0.0, 1.0, 0.0)],
    }


def radial_clock_info(obj, segment_index):
    """``(helix_index, "start"|"end")`` when *segment_index* is a radial helper."""
    try:
        segment_index = int(segment_index)
    except (TypeError, ValueError):
        return None
    for index, entry in enumerate(helices(obj)):
        if entry.get("start_line") == segment_index:
            return index, "start"
        if entry.get("end_line") == segment_index:
            return index, "end"
    return None


def find_clock_constraint(obj, segment_index):
    """Index of the ClockAngle row on radial segment *segment_index*, or None."""
    try:
        segment_index = int(segment_index)
    except (TypeError, ValueError):
        return None
    for index, constraint in enumerate(constraints_of(obj)):
        if constraint.get("type") != "ClockAngle":
            continue
        refs = list(constraint.get("refs") or [])
        if len(refs) == 1 and int(refs[0]) == segment_index:
            return index
    return None


def clock_angle_value(obj, segment_index):
    """Current clock angle in degrees of a radial helper segment."""
    index = find_clock_constraint(obj, segment_index)
    if index is None:
        return 0.0
    try:
        return float(constraints_of(obj)[index].get("value", 0.0))
    except (TypeError, ValueError):
        return 0.0


def clock_constraint_row(obj, segment_index, value=None):
    """A ClockAngle row for radial segment *segment_index*, or ``None``."""
    info = radial_clock_info(obj, segment_index)
    if info is None:
        return None
    helix_index, end = info
    entries = helices(obj)
    if not 0 <= helix_index < len(entries):
        return None
    entry = entries[helix_index]
    if value is None:
        value = clock_angle_value(obj, segment_index)
    row = _clock_row_for_helix(entry, end, segment_index, value)
    existing = find_clock_constraint(obj, segment_index)
    if existing is not None:
        old = constraints_of(obj)[existing]
        for key in ("name", "expression", "expression_property"):
            if old.get(key):
                row[key] = old[key]
    return row


def _helix_plane(spec):
    normal = spec.get("normal")
    if normal is None:
        normal = tuple(float(c) for c in spec.get("plane_normal") or (0.0, 0.0, 1.0))
    normal = geometry.unit(tuple(float(c) for c in normal))
    if geometry.length(normal) < 1e-9:
        raise helix.HelixError("The spiral plane is not valid.")
    reference = spec.get("reference")
    if reference is None:
        reference = helix.plane_reference(normal)
    else:
        reference = tuple(float(c) for c in reference)
        reference = geometry.sub(
            reference, geometry.scale(normal, geometry.dot(reference, normal))
        )
        reference = geometry.unit(reference)
        if geometry.length(reference) < 1e-9:
            reference = helix.plane_reference(normal)
    return normal, reference


def build_helix_candidate(obj, spec):
    """Compute a helix or spiral from *spec* without changing the sketch.

    Raises :class:`helix.HelixError` with a message for the user when the
    parameters or the source geometry cannot make a helix.
    """
    kind = str(spec.get("kind") or "path")
    params = helix.validate_parameters(
        kind,
        spec.get("hand", "Right"),
        spec.get("pitch", 1.0),
        spec.get("pitch_mode", "Average"),
        spec.get("start_radius", 0.0),
        spec.get("end_radius", 0.0),
        spec.get("start_condition", "Free"),
        spec.get("end_condition", "Free"),
        spec.get("closed", False),
    )
    hand = params["hand"]
    pitch = params["pitch"]
    pitch_mode = params["pitch_mode"]
    start_radius = params["start_radius"]
    end_radius = params["end_radius"]
    start_condition = params["start_condition"]
    end_condition = params["end_condition"]
    closed = bool(params.get("closed", False))
    if closed:
        expression_error = _closed_expression_error(spec.get("expressions"))
        if expression_error:
            raise helix.HelixError(expression_error)
    points = [tuple(float(c) for c in point) for point in obj.Points]
    segments_now = segments(obj)
    arcs_now = arcs(obj)
    circles_now = circles(obj)
    circle_normals_now = circle_normals(obj)
    if kind == "path":
        path_refs = [
            [str(item[0]), int(item[1]), bool(item[2])]
            for item in (spec.get("path") or [])
        ]
        path = helix.path_from_pieces(
            points,
            segments_now,
            arcs_now,
            path_refs,
            circles_now,
            circle_normals_now,
        )
        if path is None:
            raise helix.HelixError(
                "The mother path is no longer a contiguous chain of segments "
                "and arcs, or one circle."
            )
        if closed and not path.closed:
            raise helix.HelixError(
                "A closed helix needs a mother path that forms a circuit."
            )
        start_clock = helix._mod360(spec.get("start_clock", 0.0))
        sharp_seam = bool(getattr(path, "sharp_seam", False))
        if sharp_seam:
            start_clock_tangent = path.seam_tangent
            start_clock_normal = path.seam_normal
            end_clock_tangent = path.seam_tangent
            end_clock_normal = path.seam_normal
            initial_normal = path.seam_normal
        else:
            start_clock_tangent = path.start_tangent
            initial_normal = helix.canonical_normal(path.start_tangent)
            start_clock_normal = initial_normal
            end_clock_tangent = path.end_tangent
            end_clock_normal = None
        lock_clocks = bool(spec.get("lock_clocks", True))
        clock_drive = (
            (not closed)
            and (not lock_clocks)
            and bool(spec.get("clock_drive", False))
        )
        hold_turns = (
            (not closed)
            and lock_clocks
            and bool(spec.get("hold_turns", False))
        )
        turn_drive = (not closed) and bool(spec.get("turn_drive", False))
        base_turns_spec = int(spec.get("base_turns", 1) or 1)
        if base_turns_spec < 1:
            base_turns_spec = 1
        stats = None
        effective_pitch = pitch
        warning = ""
        if closed:
            forced_turns = spec.get("turns")
            if forced_turns is not None:
                try:
                    requested_turns = float(forced_turns)
                except (TypeError, ValueError):
                    raise helix.HelixError(
                        "The closed helix turn count is not valid."
                    ) from None
                if (
                    not math.isfinite(requested_turns)
                    or requested_turns <= 1.0 + 1e-9
                    or requested_turns > helix.MAX_TURNS + 1e-9
                ):
                    raise helix.HelixError(
                        "The closed helix turn count is not valid."
                    )
                allowed_turns = helix.closed_turn_counts(
                    path,
                    hand,
                    math.radians(start_clock),
                    initial_normal,
                )
                if not allowed_turns:
                    raise helix.HelixError(
                        "The closed mother path cannot hold a closed helix."
                    )
                turns = min(
                    allowed_turns,
                    key=lambda value: abs(value - requested_turns),
                )
                if abs(turns - requested_turns) > 1e-9:
                    warning = (
                        "A closed loop helix closes at {:.6g} turns, so the "
                        "turn count snapped to it."
                    ).format(turns)
            else:
                turns, effective_pitch, warning = (
                    helix.solve_closed_turns_for_pitch(
                        path,
                        pitch,
                        pitch_mode,
                        hand,
                        math.radians(start_clock),
                        start_radius,
                        end_radius,
                        start_condition,
                        end_condition,
                        initial_normal,
                    )
                )
            stats = helix.path_gap_stats(
                path,
                hand,
                turns,
                math.radians(start_clock),
                start_radius,
                end_radius,
                start_condition,
                end_condition,
                initial_normal,
            )
            if not stats or pitch_mode not in stats:
                raise helix.HelixError(
                    "The closed mother path has no pitch that closes the helix."
                )
            effective_pitch = float(stats[pitch_mode])
        elif turn_drive:
            try:
                turns = float(spec.get("turns"))
            except (TypeError, ValueError):
                raise helix.HelixError(
                    "The helix turn count is not valid."
                ) from None
            if not math.isfinite(turns):
                raise helix.HelixError("The helix turn count is not valid.")
            if turns < 1.0 - 1e-9:
                raise helix.HelixError(
                    "An open path helix needs at least one turn."
                )
            if turns > helix.MAX_TURNS + 1e-9:
                raise helix.HelixError(
                    "The helix needs more than {} turns; increase the pitch or "
                    "shorten the path.".format(int(helix.MAX_TURNS))
                )
            stats = helix.path_gap_stats(
                path,
                hand,
                turns,
                math.radians(start_clock),
                start_radius,
                end_radius,
                start_condition,
                end_condition,
                initial_normal,
            )
            if not stats or pitch_mode not in stats:
                raise helix.HelixError("The path is too short for a helix.")
            effective_pitch = float(stats[pitch_mode])
            if (
                not math.isfinite(effective_pitch)
                or effective_pitch <= helix.PITCH_TOL
            ):
                raise helix.HelixError("Pitch must be greater than zero.")
            warning = ""
        elif clock_drive:
            twist = 0.0 if sharp_seam else helix.path_twist(path, initial_normal)
            end_clock_input = helix._mod360(spec.get("end_clock", 0.0))
            # Use the shortest signed angle so moving a clock across 0/360
            # changes the turn fraction smoothly by a small nominal amount.
            span = helix.hand_sign(hand) * (
                end_clock_input - start_clock - math.degrees(twist)
            )
            span = ((span + 180.0) % 360.0) - 180.0
            fraction = span / 360.0
            if abs(fraction) < 1e-9:
                fraction = 0.0
            reference = None
            if spec.get("turns") is not None:
                try:
                    reference = float(spec.get("turns"))
                except (TypeError, ValueError):
                    reference = None
                if reference is not None and not math.isfinite(reference):
                    reference = None
            if reference is not None:
                turns = fraction + math.floor(reference - fraction + 0.5)
            else:
                # No previous turn count: base_turns is the floor of the
                # stored turn count, so lift the signed fraction back into
                # [0, 1) to reconstruct it exactly.
                fraction_mod = fraction if fraction >= 0.0 else fraction + 1.0
                if fraction_mod > 1.0 - 1e-9 or fraction_mod < 1e-9:
                    fraction_mod = 0.0
                turns = base_turns_spec + fraction_mod
            if turns < 1.0 - 1e-9:
                turns = 1.0
            if turns > helix.MAX_TURNS + 1e-9:
                raise helix.HelixError(
                    "The helix needs more than {} turns; increase the pitch or "
                    "shorten the path.".format(int(helix.MAX_TURNS))
                )
            stats = helix.path_gap_stats(
                path,
                hand,
                turns,
                math.radians(start_clock),
                start_radius,
                end_radius,
                start_condition,
                end_condition,
                initial_normal,
            )
            if not stats or pitch_mode not in stats:
                raise helix.HelixError("The path is too short for a helix.")
            effective_pitch = float(stats[pitch_mode])
            if (
                not math.isfinite(effective_pitch)
                or effective_pitch <= helix.PITCH_TOL
            ):
                raise helix.HelixError("Pitch must be greater than zero.")
            warning = ""
        elif hold_turns:
            try:
                turns = float(spec.get("turns"))
            except (TypeError, ValueError):
                raise helix.HelixError(
                    "The helix turn count is not valid."
                ) from None
            if (
                not math.isfinite(turns)
                or turns < 1.0 - 1e-9
                or turns > helix.MAX_TURNS + 1e-9
            ):
                raise helix.HelixError("The helix turn count is not valid.")
            if turns < 1.0:
                turns = 1.0
            stats = helix.path_gap_stats(
                path,
                hand,
                turns,
                math.radians(start_clock),
                start_radius,
                end_radius,
                start_condition,
                end_condition,
                initial_normal,
            )
            if not stats or pitch_mode not in stats:
                raise helix.HelixError("The path is too short for a helix.")
            effective_pitch = float(stats[pitch_mode])
            if (
                not math.isfinite(effective_pitch)
                or effective_pitch <= helix.PITCH_TOL
            ):
                raise helix.HelixError("Pitch must be greater than zero.")
            warning = ""
        else:
            turns, warning = helix.solve_turns_for_pitch(
                path,
                pitch,
                pitch_mode,
                hand,
                math.radians(start_clock),
                start_radius,
                end_radius,
                start_condition,
                end_condition,
                initial_normal,
            )
            effective_pitch = pitch
        twist = 0.0 if sharp_seam else helix.path_twist(path, initial_normal)
        end_clock = helix._mod360(
            start_clock
            + helix.hand_sign(hand) * 360.0 * turns
            + math.degrees(twist)
        )
        start_position = geometry.add(
            path.start_position,
            geometry.scale(
                helix.path_clock_direction(
                    start_clock_tangent, start_clock, start_clock_normal
                ),
                start_radius,
            ),
        )
        end_position = geometry.add(
            path.end_position,
            geometry.scale(
                helix.path_clock_direction(
                    end_clock_tangent, end_clock, end_clock_normal
                ),
                end_radius,
            ),
        )
        curve = helix.path_helix_points(
            path,
            hand,
            turns,
            math.radians(start_clock),
            start_radius,
            end_radius,
            start_condition,
            end_condition,
            initial_normal,
        )
        if closed and len(curve) >= 5:
            _check_closed_helix_curve(curve)
        if stats is None:
            stats = helix.path_gap_stats(
                path,
                hand,
                turns,
                math.radians(start_clock),
                start_radius,
                end_radius,
                start_condition,
                end_condition,
                initial_normal,
            )
        if not closed and not clock_drive and not hold_turns and not turn_drive:
            effective_pitch = (
                stats[pitch_mode] if stats and pitch_mode in stats else pitch
            )
        pitch_values = {}
        if stats:
            for mode_name in helix.PITCH_MODES:
                if mode_name in stats:
                    pitch_values[mode_name] = float(stats[mode_name])
        if not pitch_values:
            pitch_values[pitch_mode] = float(effective_pitch)
        radius_warning = helix.path_radius_warning(
            path, start_radius, end_radius, start_condition, end_condition
        )
        if radius_warning:
            warning = (warning + " " + radius_warning).strip()
        base_turns = int(math.floor(turns + 1e-9))
        if base_turns < 1:
            base_turns = 1
        turn_fraction = turns - base_turns
        if turn_fraction < 1e-9:
            turn_fraction = 0.0
        return {
            "kind": "path",
            "path": path_refs,
            "path_object": path,
            "closed": closed,
            "sharp_seam": sharp_seam,
            "clock_frame": (
                {
                    "normal": [float(c) for c in path.seam_tangent],
                    "reference": [float(c) for c in path.seam_normal],
                }
                if sharp_seam
                else None
            ),
            "hand": hand,
            "pitch": (
                effective_pitch
                if (closed or clock_drive or hold_turns or turn_drive)
                else pitch
            ),
            "pitch_mode": pitch_mode,
            "pitch_values": pitch_values,
            "effective_pitch": effective_pitch,
            "lock_clocks": lock_clocks,
            "clock_drive": clock_drive,
            "start_radius": start_radius,
            "end_radius": end_radius,
            "start_condition": start_condition,
            "end_condition": end_condition,
            "start_clock": start_clock,
            "end_clock": end_clock,
            "base_turns": base_turns,
            "turn_fraction": turn_fraction,
            "turns": turns,
            "start_position": start_position,
            "end_position": end_position,
            "curve_points": curve,
            "warning": warning,
        }
    centre_index = spec.get("centre")
    if centre_index is None:
        centre_position = tuple(float(c) for c in obj.PlaneOrigin)
    else:
        try:
            centre_index = int(centre_index)
            centre_position = _point_tuple(obj, centre_index)
        except (IndexError, TypeError, ValueError):
            raise helix.HelixError("The spiral centre point no longer exists.") from None
    normal, reference = _helix_plane(spec)
    radius_span = abs(end_radius - start_radius)
    if bool(spec.get("turn_drive", False)):
        try:
            turns = float(spec.get("turns"))
        except (TypeError, ValueError):
            raise helix.HelixError(
                "The spiral turn count is not valid."
            ) from None
        if not math.isfinite(turns):
            raise helix.HelixError("The spiral turn count is not valid.")
        if turns <= 1e-9:
            raise helix.HelixError(
                "The number of turns must be greater than zero."
            )
        if turns > helix.MAX_TURNS + 1e-9:
            raise helix.HelixError(
                "The spiral needs more than {} turns; increase the pitch or reduce "
                "the radius difference.".format(int(helix.MAX_TURNS))
            )
        if radius_span <= 1e-12:
            raise helix.HelixError(
                "A flat spiral needs different start and end radii."
            )
        pitch = radius_span / turns
        if pitch > 1e9 + 1e-6:
            raise helix.HelixError(
                "The flat spiral pitch must be 1e9 mm or less; use more turns "
                "or reduce the radius difference."
            )
    else:
        turns = radius_span / pitch
        if turns <= 1e-12:
            raise helix.HelixError("A flat spiral needs different start and end radii.")
        if turns > helix.MAX_TURNS + 1e-9:
            raise helix.HelixError(
                "The spiral needs more than {} turns; increase the pitch or reduce "
                "the radius difference.".format(int(helix.MAX_TURNS))
            )
    start_clock = helix._mod360(spec.get("start_clock", 0.0))
    end_clock = helix._mod360(
        start_clock + helix.spiral_clock_sign(hand) * 360.0 * turns
    )
    start_position = geometry.add(
        centre_position,
        geometry.scale(
            helix.plane_clock_direction(normal, reference, start_clock),
            start_radius,
        ),
    )
    end_position = geometry.add(
        centre_position,
        geometry.scale(
            helix.plane_clock_direction(normal, reference, end_clock),
            end_radius,
        ),
    )
    curve = helix.spiral_points(
        centre_position,
        normal,
        reference,
        hand,
        turns,
        math.radians(start_clock),
        start_radius,
        end_radius,
    )
    base_turns = int(math.floor(turns + 1e-9))
    turn_fraction = turns - base_turns
    if turn_fraction < 1e-9:
        turn_fraction = 0.0
    return {
        "kind": "spiral",
        "centre": centre_index,
        "centre_owned": centre_index is None,
        "closed": False,
        "normal": [float(c) for c in normal],
        "reference": [float(c) for c in reference],
        "hand": hand,
        "pitch": pitch,
        "pitch_mode": "Average",
        "pitch_values": {"Average": float(pitch)},
        "lock_clocks": True,
        "clock_drive": False,
        "effective_pitch": abs(end_radius - start_radius) / turns,
        "start_radius": start_radius,
        "end_radius": end_radius,
        "start_condition": "Free",
        "end_condition": "Free",
        "start_clock": start_clock,
        "end_clock": end_clock,
        "base_turns": base_turns,
        "turn_fraction": turn_fraction,
        "turns": turns,
        "start_position": start_position,
        "end_position": end_position,
        "curve_points": curve,
        "warning": "",
    }


def preview_helix(obj, spec):
    """``(ok, curve_points, message)`` for the dialog's live preview."""
    try:
        candidate = build_helix_candidate(obj, spec)
    except helix.HelixError as error:
        return False, None, str(error)
    except Exception as error:  # pragma: no cover - defensive
        return False, None, str(error)
    return True, candidate["curve_points"], candidate.get("warning", "")


def _helix_geometry_data(obj, entry):
    """Measure a stored helix from the current construction geometry."""
    if not isinstance(entry, dict):
        return None
    kind = str(entry.get("kind") or "")
    points = [tuple(float(c) for c in point) for point in obj.Points]
    segments_now = segments(obj)
    arcs_now = arcs(obj)
    circles_now = circles(obj)
    circle_normals_now = circle_normals(obj)
    try:
        start_point = int(entry.get("start_point"))
        end_point = int(entry.get("end_point"))
    except (TypeError, ValueError):
        return None
    if not (0 <= start_point < len(points) and 0 <= end_point < len(points)):
        return None
    hand = str(entry.get("hand") or "Right")
    if kind == "path":
        path = helix.path_from_pieces(
            points,
            segments_now,
            arcs_now,
            entry.get("path") or [],
            circles_now,
            circle_normals_now,
        )
        if path is None:
            return None
        closed_entry = bool(entry.get("closed", False))
        if closed_entry and not path.closed:
            return None
        if getattr(path, "sharp_seam", False):
            tangent_start = path.seam_tangent
            tangent_end = path.seam_tangent
            normal_start = path.seam_normal
            normal_end = path.seam_normal
        else:
            tangent_start = path.start_tangent
            tangent_end = path.end_tangent
            normal_start = helix.canonical_normal(tangent_start)
            normal_end = helix.canonical_normal(tangent_end)
        offset_start = geometry.sub(points[start_point], path.start_position)
        across_start = geometry.sub(
            offset_start,
            geometry.scale(tangent_start, geometry.dot(offset_start, tangent_start)),
        )
        start_radius = geometry.length(across_start)
        if start_radius > helix.RADIUS_TOL:
            start_clock = helix.path_clock_angle(
                across_start, tangent_start, normal_start
            )
        else:
            start_radius = 0.0
            start_clock = helix._mod360(entry.get("start_clock", 0.0))
        start_condition = str(entry.get("start_condition") or "Free")
        end_condition = str(entry.get("end_condition") or "Free")
        if closed_entry:
            # A closed helix has one radial figure: its start helper drives the
            # curve, and the end mirror keeps it closed after helper edits.  The
            # turn fraction is the one that closes the frame, not a measured end
            # clock that could drift when only one helper is moved.
            if start_condition == "Continuous":
                return None
            end_condition = start_condition
            end_radius = start_radius
            if start_radius <= helix.RADIUS_TOL:
                return None
            theta_start = math.radians(start_clock)
            fraction = helix.path_closed_turn_fraction(
                path, hand, theta_start, normal_start
            )
            if fraction < 1e-9 or fraction > 1.0 - 1e-9:
                fraction = 0.0
            base_turns = int(entry.get("base_turns", 1) or 1)
            if base_turns < 1:
                base_turns = 1
            turns = base_turns + fraction
            if turns <= 1.0 + 1e-9 or turns > helix.MAX_TURNS + 1e-9:
                return None
            start_position = geometry.add(
                path.start_position,
                geometry.scale(
                    helix.path_clock_direction(
                        tangent_start, start_clock, normal_start
                    ),
                    start_radius,
                ),
            )
            end_position = start_position
            if getattr(path, "sharp_seam", False):
                end_clock = start_clock
            else:
                end_clock = helix.path_clock_angle(
                    geometry.sub(start_position, path.start_position),
                    tangent_end,
                    normal_end,
                )
            curve = helix.path_helix_points(
                path,
                hand,
                turns,
                theta_start,
                start_radius,
                end_radius,
                start_condition,
                end_condition,
                normal_start,
            )
            if len(curve) >= 5:
                try:
                    _check_closed_helix_curve(curve)
                except helix.HelixError:
                    return None
            pitch_mode = str(entry.get("pitch_mode") or "Average")
            effective_pitch = float(entry.get("pitch", 1.0))
            return {
                "kind": "path",
                "path": path,
                "closed": True,
                "_initial_normal": normal_start,
                "points": curve,
                "turns": turns,
                "base_turns": base_turns,
                "turn_fraction": fraction,
                "start_clock": start_clock,
                "end_clock": end_clock,
                "start_radius": start_radius,
                "end_radius": end_radius,
                "start_condition": start_condition,
                "end_condition": end_condition,
                "hand": hand,
                "pitch": effective_pitch,
                "pitch_mode": pitch_mode,
                "effective_pitch": effective_pitch,
                "warning": helix.path_radius_warning(
                    path, start_radius, end_radius, start_condition, end_condition
                ),
                "start_position": start_position,
                "end_position": end_position,
            }
        offset_end = geometry.sub(points[end_point], path.end_position)
        across_end = geometry.sub(
            offset_end,
            geometry.scale(tangent_end, geometry.dot(offset_end, tangent_end)),
        )
        end_radius = geometry.length(across_end)
        if end_radius > helix.RADIUS_TOL:
            end_clock = helix.path_clock_angle(across_end, tangent_end, normal_end)
        else:
            end_radius = 0.0
            end_clock = helix._mod360(entry.get("end_clock", 0.0))
        if start_condition == "Continuous":
            start_radius = 0.0
        if end_condition == "Continuous":
            end_radius = 0.0
        if start_radius <= helix.RADIUS_TOL and end_radius <= helix.RADIUS_TOL:
            return None
        transported_end, _binormal = path.frame(path.total_length, normal_start)
        theta_start = math.radians(start_clock)
        direction_end = helix.path_clock_direction(tangent_end, end_clock, normal_end)
        local_side_end = geometry.cross(tangent_end, transported_end)
        theta_end = math.atan2(
            geometry.dot(direction_end, local_side_end),
            geometry.dot(direction_end, transported_end),
        )
        sign = helix.hand_sign(hand)
        fraction = ((sign * (theta_end - theta_start)) % (2.0 * math.pi)) / (
            2.0 * math.pi
        )
        if fraction > 1.0 - 1e-9:
            fraction = 0.0
        base_turns = int(entry.get("base_turns", 1) or 1)
        if base_turns < 1:
            base_turns = 1
        turns = base_turns + fraction
        if turns < 1.0 - 1e-9:
            turns = 1.0
        if turns > helix.MAX_TURNS + 1e-9:
            return None
        curve = helix.path_helix_points(
            path,
            hand,
            turns,
            theta_start,
            start_radius,
            end_radius,
            start_condition,
            end_condition,
            normal_start,
        )
        pitch_mode = str(entry.get("pitch_mode") or "Average")
        effective_pitch = float(entry.get("pitch", 1.0))
        return {
            "kind": "path",
            "path": path,
            "closed": closed_entry,
            "_initial_normal": normal_start,
            "points": curve,
            "turns": turns,
            "base_turns": base_turns,
            "turn_fraction": fraction,
            "start_clock": start_clock,
            "end_clock": end_clock,
            "start_radius": start_radius,
            "end_radius": end_radius,
            "start_condition": start_condition,
            "end_condition": end_condition,
            "hand": hand,
            "pitch": effective_pitch,
            "pitch_mode": pitch_mode,
            "effective_pitch": effective_pitch,
            "warning": helix.path_radius_warning(
                path, start_radius, end_radius, start_condition, end_condition
            ),
            "start_position": geometry.add(
                path.start_position,
                geometry.scale(
                    helix.path_clock_direction(
                        tangent_start, start_clock, normal_start
                    ),
                    start_radius,
                ),
            ),
            "end_position": geometry.add(
                path.end_position,
                geometry.scale(
                    helix.path_clock_direction(tangent_end, end_clock, normal_end),
                    end_radius,
                ),
            ),
        }
    if kind == "spiral":
        try:
            centre = int(entry.get("centre"))
        except (TypeError, ValueError):
            return None
        if not 0 <= centre < len(points):
            return None
        try:
            normal = geometry.unit(tuple(float(c) for c in entry.get("normal")))
            reference = tuple(float(c) for c in entry.get("reference"))
        except (TypeError, ValueError):
            return None
        if geometry.length(normal) < 1e-9:
            return None
        reference = geometry.sub(
            reference, geometry.scale(normal, geometry.dot(reference, normal))
        )
        reference = geometry.unit(reference)
        if geometry.length(reference) < 1e-9:
            reference = helix.plane_reference(normal)
        centre_position = points[centre]
        offset_start = geometry.sub(points[start_point], centre_position)
        across_start = geometry.sub(
            offset_start, geometry.scale(normal, geometry.dot(offset_start, normal))
        )
        start_radius = geometry.length(across_start)
        if start_radius > helix.RADIUS_TOL:
            start_clock = helix.plane_clock_angle(across_start, normal, reference)
        else:
            start_radius = 0.0
            start_clock = helix._mod360(entry.get("start_clock", 0.0))
        offset_end = geometry.sub(points[end_point], centre_position)
        across_end = geometry.sub(
            offset_end, geometry.scale(normal, geometry.dot(offset_end, normal))
        )
        end_radius = geometry.length(across_end)
        if end_radius > helix.RADIUS_TOL:
            end_clock = helix.plane_clock_angle(across_end, normal, reference)
        else:
            end_radius = 0.0
            end_clock = helix._mod360(entry.get("end_clock", 0.0))
        if abs(end_radius - start_radius) <= helix.RADIUS_TOL:
            return None
        sign = helix.spiral_clock_sign(hand)
        fraction = (
            (sign * math.radians(end_clock - start_clock)) % (2.0 * math.pi)
        ) / (2.0 * math.pi)
        if fraction > 1.0 - 1e-9:
            fraction = 0.0
        base_turns = int(entry.get("base_turns", 0) or 0)
        if base_turns < 0:
            base_turns = 0
        turns = base_turns + fraction
        if turns <= 1e-9:
            fallback = float(entry.get("turn_fraction", 0.0) or 0.0)
            if fallback <= 1e-9:
                return None
            turns = fallback
            base_turns = int(math.floor(turns + 1e-9))
            fraction = turns - base_turns
        if turns > helix.MAX_TURNS + 1e-9:
            return None
        curve = helix.spiral_points(
            centre_position,
            normal,
            reference,
            hand,
            turns,
            math.radians(start_clock),
            start_radius,
            end_radius,
        )
        pitch = abs(end_radius - start_radius) / turns
        return {
            "kind": "spiral",
            "centre": centre,
            "closed": False,
            "centre_position": centre_position,
            "normal": normal,
            "reference": reference,
            "points": curve,
            "turns": turns,
            "base_turns": base_turns,
            "turn_fraction": fraction,
            "start_clock": start_clock,
            "end_clock": end_clock,
            "start_radius": start_radius,
            "end_radius": end_radius,
            "start_condition": "Free",
            "end_condition": "Free",
            "hand": hand,
            "pitch": pitch,
            "pitch_mode": "Average",
            "effective_pitch": pitch,
            "warning": "",
            "start_position": geometry.add(
                centre_position,
                geometry.scale(
                    helix.plane_clock_direction(normal, reference, start_clock),
                    start_radius,
                ),
            ),
            "end_position": geometry.add(
                centre_position,
                geometry.scale(
                    helix.plane_clock_direction(normal, reference, end_clock),
                    end_radius,
                ),
            ),
        }
    return None


def _freeze_helix_value(value):
    """A hashable copy of an entry value for the geometry cache key."""
    if isinstance(value, dict):
        return tuple(
            sorted(
                (str(key), _freeze_helix_value(item))
                for key, item in value.items()
            )
        )
    if isinstance(value, (list, tuple)):
        return tuple(_freeze_helix_value(item) for item in value)
    if isinstance(value, bool) or value is None or isinstance(
        value, (int, float, str)
    ):
        return value
    try:
        return float(value)
    except (TypeError, ValueError):
        return repr(value)


def _helix_geometry_cache(obj, index, entry):
    """The sketch's geometry cache and the key of this helix state."""
    proxy = getattr(obj, "Proxy", None)
    if proxy is None:
        return None, None
    try:
        points = tuple(tuple(float(c) for c in point) for point in obj.Points)
        segment_rows = tuple(
            tuple(int(value) for value in pair) for pair in segments(obj)
        )
        arc_rows = tuple(
            tuple(int(value) for value in triple) for triple in arcs(obj)
        )
        circle_rows = tuple(
            tuple(int(value) for value in pair) for pair in circles(obj)
        )
        normal_rows = tuple(
            tuple(float(value) for value in normal)
            for normal in circle_normals(obj)
        )
        signature = (
            index,
            points,
            segment_rows,
            arc_rows,
            circle_rows,
            normal_rows,
            _freeze_helix_value(entry),
        )
    except (AttributeError, TypeError, ValueError):
        return None, None
    cache = getattr(proxy, "_helix_geometry_cache", None)
    if cache is None:
        cache = {}
        try:
            proxy._helix_geometry_cache = cache
        except Exception:
            return None, None
    return cache, signature


def _helix_geometry(obj, entry, include_stats=False, cache_index=None):
    """Measure a stored helix, reusing the result while its geometry is unchanged."""
    if not isinstance(entry, dict):
        return None
    try:
        cache_index = None if cache_index is None else int(cache_index)
    except (TypeError, ValueError):
        cache_index = None
    cache = None
    signature = None
    if cache_index is not None:
        cache, signature = _helix_geometry_cache(obj, cache_index, entry)
    data = None
    measured = None
    hit = False
    if cache is not None:
        stored = cache.get(cache_index)
        if stored is not None and stored[0] == signature:
            data = stored[1]
            measured = stored[2]
            hit = True
    if not hit:
        data = _helix_geometry_data(obj, entry)
        if cache is not None:
            cache[cache_index] = (signature, data, None)
    if data is None or not include_stats:
        return data
    if measured is not None:
        return measured
    result = dict(data)
    if str(data.get("kind") or "") == "path":
        stats = helix.path_gap_stats(
            data["path"],
            data["hand"],
            data["turns"],
            math.radians(data["start_clock"]),
            data["start_radius"],
            data["end_radius"],
            data["start_condition"],
            data["end_condition"],
            data.get("_initial_normal"),
        )
        mode = str(data.get("pitch_mode") or "Average")
        if stats:
            result["pitch_values"] = {
                name: float(stats[name])
                for name in helix.PITCH_MODES
                if name in stats
            }
        if stats and mode in stats:
            result["pitch"] = result["effective_pitch"] = float(stats[mode])
    if cache is not None:
        stored = cache.get(cache_index)
        if stored is not None and stored[0] == signature:
            cache[cache_index] = (signature, data, result)
    return result


def helix_curve_points(obj, index):
    """Sampled curve of helix *index*, or ``None`` when it cannot build."""
    entries = helices(obj)
    if not 0 <= int(index) < len(entries):
        return None
    index = int(index)
    geometry_data = _helix_geometry(obj, entries[index], cache_index=index)
    if geometry_data is None:
        return None
    return list(geometry_data["points"])


def helix_parameters(obj, index):
    """The dialog values for helix *index*, measured from its geometry."""
    entries = helices(obj)
    if not 0 <= int(index) < len(entries):
        return None
    index = int(index)
    entry = entries[index]
    geometry_data = _helix_geometry(
        obj, entry, include_stats=True, cache_index=index
    )
    kind = str(entry.get("kind") or "path")
    if geometry_data is not None:
        return {
            "kind": kind,
            "hand": geometry_data["hand"],
            "pitch": geometry_data["effective_pitch"],
            "pitch_mode": geometry_data["pitch_mode"],
            "pitch_values": dict(geometry_data.get("pitch_values") or {}),
            "start_radius": geometry_data["start_radius"],
            "end_radius": geometry_data["end_radius"],
            "start_condition": geometry_data["start_condition"],
            "end_condition": geometry_data["end_condition"],
            "closed": bool(geometry_data.get("closed", False)),
            "start_clock": geometry_data["start_clock"],
            "end_clock": geometry_data["end_clock"],
            "lock_clocks": bool(entry.get("lock_clocks", True)),
            "turns": float(geometry_data.get("turns", 1.0) or 1.0),
            "base_turns": int(
                geometry_data.get("base_turns", entry.get("base_turns", 1)) or 1
            ),
            "warning": geometry_data.get("warning", ""),
            "expressions": _helix_expressions_of(entry),
        }
    mode = str(entry.get("pitch_mode") or "Average")
    pitch = float(entry.get("pitch", 1.0))
    return {
        "kind": kind,
        "hand": str(entry.get("hand") or "Right"),
        "pitch": pitch,
        "pitch_mode": mode,
        "pitch_values": {mode: pitch},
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
        "warning": "",
        "expressions": _helix_expressions_of(entry),
    }


def step_closed_helix_pitch(obj, spec, mode, steps):
    """Next or previous allowed closed-helix pitch in *mode*.

    A positive *steps* moves to a larger pitch and a negative one to a
    smaller pitch.  Returns a dict with ``pitch``, ``pitch_values`` and
    ``turns`` for the next allowed closed helix, or ``None`` at the end of
    the available values.
    """
    mode = str(mode)
    if mode not in helix.PITCH_MODES:
        raise helix.HelixError(
            "Pitch mode must be Average, Minimum or Maximum."
        )
    try:
        steps = int(steps)
    except (TypeError, ValueError):
        return None
    if steps == 0:
        return None
    work_spec = dict(spec or {})
    work_spec["closed"] = True
    work_spec.pop("turns", None)
    current = build_helix_candidate(obj, work_spec)
    path = current.get("path_object")
    values = current.get("pitch_values") or {}
    if path is None or not bool(getattr(path, "closed", False)):
        return None
    if mode not in values:
        return None
    hand = str(current["hand"])
    sharp = bool(current.get("sharp_seam", False))
    initial_normal = (
        path.seam_normal
        if sharp
        else helix.canonical_normal(path.start_tangent)
    )
    turns_list = helix.closed_turn_counts(
        path,
        hand,
        math.radians(float(current["start_clock"])),
        initial_normal,
    )
    if not turns_list:
        return None
    current_turns = float(current["turns"])
    index = min(
        range(len(turns_list)),
        key=lambda position: abs(turns_list[position] - current_turns),
    )
    direction = 1 if steps > 0 else -1
    remaining = abs(steps)
    result_values = {
        name: float(value)
        for name, value in values.items()
        if name in helix.PITCH_MODES
    }
    previous = float(values.get(mode, 0.0))
    result_turns = current_turns
    moved = 0
    while moved < remaining:
        found = None
        index -= direction
        while 0 <= index < len(turns_list):
            trial_spec = dict(work_spec)
            trial_spec["turns"] = turns_list[index]
            try:
                trial = build_helix_candidate(obj, trial_spec)
            except helix.HelixError:
                trial = None
            if trial is not None:
                trial_values = trial.get("pitch_values") or {}
                value = trial_values.get(mode)
                if value is not None and math.isfinite(float(value)):
                    value = float(value)
                    if direction > 0 and value > previous + 1e-12:
                        found = (trial, trial_values, value)
                        break
                    if direction < 0 and value < previous - 1e-12:
                        found = (trial, trial_values, value)
                        break
            index -= direction
        if found is None:
            break
        trial, trial_values, value = found
        result_values = {
            name: float(trial_values[name])
            for name in helix.PITCH_MODES
            if name in trial_values
        }
        previous = value
        result_turns = float(trial["turns"])
        moved += 1
    if moved == 0:
        return None
    return {
        "pitch": float(result_values[mode]),
        "pitch_values": result_values,
        "turns": result_turns,
    }


def _create_helix_helpers(obj, candidate, spec):
    """Add the construction points, radial lines and constraints for a helix."""
    kind = candidate["kind"]
    start_pt = add_point(obj, candidate["start_position"])
    set_construction(obj, "Point", start_pt, True)
    end_pt = add_point(obj, candidate["end_position"])
    set_construction(obj, "Point", end_pt, True)
    rows = []
    start_line = None
    end_line = None
    if kind == "path":
        path = candidate["path_object"]
        start_mother = path.start_point
        end_mother = path.end_point
        if candidate["start_radius"] > helix.RADIUS_TOL:
            start_line = add_segment(obj, start_mother, start_pt)
            set_construction(obj, "Segment", start_line, True)
            rows.append(
                _clock_row_for_spec(
                    spec,
                    "start",
                    start_line,
                    candidate["start_clock"],
                    candidate.get("clock_frame"),
                )
            )
        else:
            rows.append(
                {
                    "type": "Coincident",
                    "refs": [start_pt, start_mother],
                    "helix_auto": True,
                }
            )
        if candidate["end_radius"] > helix.RADIUS_TOL:
            end_line = add_segment(obj, end_mother, end_pt)
            set_construction(obj, "Segment", end_line, True)
            rows.append(
                _clock_row_for_spec(
                    spec,
                    "end",
                    end_line,
                    candidate["end_clock"],
                    candidate.get("clock_frame"),
                )
            )
        else:
            rows.append(
                {
                    "type": "Coincident",
                    "refs": [end_pt, end_mother],
                    "helix_auto": True,
                }
            )
        if rows:
            add_constraints(obj, rows, check_repeats=False)
        entry = {
            "kind": "path",
            "path": [list(item) for item in candidate["path"]],
            "closed": bool(candidate.get("closed", False)),
            "hand": candidate["hand"],
            "pitch": candidate["pitch"],
            "pitch_mode": candidate["pitch_mode"],
            "start_radius": candidate["start_radius"],
            "end_radius": candidate["end_radius"],
            "start_condition": candidate["start_condition"],
            "end_condition": candidate["end_condition"],
            "start_clock": candidate["start_clock"],
            "end_clock": candidate["end_clock"],
            "lock_clocks": bool(candidate.get("lock_clocks", True)),
            "base_turns": candidate["base_turns"],
            "turn_fraction": candidate["turn_fraction"],
            "start_point": start_pt,
            "end_point": end_pt,
            "start_line": start_line,
            "end_line": end_line,
        }
        if candidate.get("clock_frame"):
            entry["clock_frame"] = copy.deepcopy(candidate["clock_frame"])
        return entry
    centre = candidate.get("centre")
    centre_owned = centre is None
    if centre is None:
        centre = add_point(obj, tuple(obj.PlaneOrigin))
        set_construction(obj, "Point", centre, True)
    if candidate["start_radius"] > helix.RADIUS_TOL:
        start_line = add_segment(obj, centre, start_pt)
        set_construction(obj, "Segment", start_line, True)
        rows.append(
            _clock_row_for_spec(spec, "start", start_line, candidate["start_clock"])
        )
    else:
        rows.append(
            {
                "type": "Coincident",
                "refs": [start_pt, centre],
                "helix_auto": True,
            }
        )
    if candidate["end_radius"] > helix.RADIUS_TOL:
        end_line = add_segment(obj, centre, end_pt)
        set_construction(obj, "Segment", end_line, True)
        rows.append(
            _clock_row_for_spec(spec, "end", end_line, candidate["end_clock"])
        )
    else:
        rows.append(
            {
                "type": "Coincident",
                "refs": [end_pt, centre],
                "helix_auto": True,
            }
        )
    if rows:
        add_constraints(obj, rows, check_repeats=False)
    return {
        "kind": "spiral",
        "centre": centre,
        "centre_owned": centre_owned,
        "normal": list(candidate["normal"]),
        "reference": list(candidate["reference"]),
        "hand": candidate["hand"],
        "pitch": candidate["pitch"],
        "pitch_mode": "Average",
        "start_radius": candidate["start_radius"],
        "end_radius": candidate["end_radius"],
        "start_condition": "Free",
        "end_condition": "Free",
        "start_clock": candidate["start_clock"],
        "end_clock": candidate["end_clock"],
        "lock_clocks": True,
        "base_turns": candidate["base_turns"],
        "turn_fraction": candidate["turn_fraction"],
        "start_point": start_pt,
        "end_point": end_pt,
        "start_line": start_line,
        "end_line": end_line,
    }


def add_helix(obj, spec):
    """Add a helix or flat spiral from *spec*; returns ``(index, message)``."""
    if not hasattr(obj, "Helices"):
        Sketch3D._add_properties(obj)
    work_spec = dict(spec or {})
    raw_expressions = work_spec.pop("expressions", {}) or {}
    if work_spec.get("closed"):
        expression_error = _closed_expression_error(raw_expressions)
        if expression_error:
            return None, expression_error
    try:
        work_spec, normalized_expressions, expression_values = (
            _resolve_helix_expressions(obj, work_spec, raw_expressions)
        )
    except ValueError as error:
        return None, str(error)
    try:
        candidate = build_helix_candidate(obj, work_spec)
    except helix.HelixError as error:
        return None, str(error)
    try:
        bound_props = _bind_helix_expression_properties(
            obj, expression_values, normalized_expressions, {}
        )
    except ValueError as error:
        _prune_helix_expression_properties(obj, helices(obj))
        return None, str(error)
    entry = _create_helix_helpers(obj, candidate, work_spec)
    if normalized_expressions:
        entry["expressions"] = normalized_expressions
        entry["expression_properties"] = bound_props
    entries = helices(obj)
    entries.append(entry)
    _set_helices(obj, entries)
    _pad_construction(obj, "Helix")
    _pad_group_membership(obj, "Helix")
    return len(entries) - 1, candidate.get("warning", "")


def _normalise_path_refs(path_refs):
    return [
        [str(item[0]), int(item[1]), bool(item[2])]
        for item in (path_refs or [])
    ]


def _same_helix_source(old, spec):
    if str(old.get("kind")) != str(spec.get("kind")):
        return False
    if str(old.get("kind")) == "path":
        return _normalise_path_refs(old.get("path")) == _normalise_path_refs(
            spec.get("path")
        )
    old_centre = old.get("centre")
    new_centre = spec.get("centre")
    if old_centre != new_centre:
        return False
    try:
        old_normal = geometry.unit(tuple(float(c) for c in old.get("normal")))
        old_reference = geometry.unit(tuple(float(c) for c in old.get("reference")))
        new_normal = geometry.unit(tuple(float(c) for c in spec.get("normal")))
        new_reference = geometry.unit(tuple(float(c) for c in spec.get("reference")))
    except (TypeError, ValueError):
        return False
    return (
        geometry.dot(old_normal, new_normal) > 1.0 - 1e-9
        and geometry.dot(old_reference, new_reference) > 1.0 - 1e-9
    )


def _remove_coincident_rows(obj, first, second):
    constraints = constraints_of(obj)
    kept = []
    changed = False
    for constraint in constraints:
        if constraint.get("type") == "Coincident":
            refs = list(constraint.get("refs") or [])
            if len(refs) == 2:
                try:
                    pair = {int(refs[0]), int(refs[1])}
                except (TypeError, ValueError):
                    pair = set()
                if pair == {int(first), int(second)}:
                    changed = True
                    continue
        kept.append(constraint)
    if changed:
        _set_constraints(obj, kept)


def _ensure_coincident_row(obj, first, second):
    for constraint in constraints_of(obj):
        if constraint.get("type") != "Coincident":
            continue
        refs = list(constraint.get("refs") or [])
        if len(refs) == 2:
            try:
                if {int(refs[0]), int(refs[1])} == {int(first), int(second)}:
                    return
            except (TypeError, ValueError):
                continue
    add_constraints(
        obj,
        [
            {
                "type": "Coincident",
                "refs": [int(first), int(second)],
                "helix_auto": True,
            }
        ],
        check_repeats=False,
    )


def _update_clock_row(obj, line_index, clock_degrees, entry, end):
    row = _clock_row_for_helix(entry, end, line_index, clock_degrees)
    constraints = constraints_of(obj)
    found = None
    for index, constraint in enumerate(constraints):
        if constraint.get("type") != "ClockAngle":
            continue
        refs = list(constraint.get("refs") or [])
        if len(refs) == 1:
            try:
                if int(refs[0]) == int(line_index):
                    found = index
                    break
            except (TypeError, ValueError):
                continue
    if found is None:
        add_constraints(obj, [row], check_repeats=False)
        return
    updated = dict(constraints[found])
    updated["value"] = float(clock_degrees)
    for key in ("path_kind", "path_ref", "path_end", "path_sign", "normal", "reference"):
        if key in row:
            updated[key] = row[key]
        else:
            updated.pop(key, None)
    constraints[found] = updated
    _set_constraints(obj, constraints)


def update_helix(obj, index, spec):
    """Change an existing helix's parameters or source; returns ``(ok, message)``."""
    entries = [copy.deepcopy(entry) for entry in helices(obj)]
    try:
        index = int(index)
    except (TypeError, ValueError):
        return False, "The helix no longer exists."
    if not 0 <= index < len(entries):
        return False, "The helix no longer exists."
    old = entries[index]
    work_spec = dict(spec or {})
    if "expressions" in work_spec:
        raw_expressions = work_spec.pop("expressions") or {}
    else:
        raw_expressions = _helix_expressions_of(old)
    if work_spec.get("closed"):
        expression_error = _closed_expression_error(raw_expressions)
        if expression_error:
            return False, expression_error
    try:
        work_spec, normalized_expressions, expression_values = (
            _resolve_helix_expressions(obj, work_spec, raw_expressions)
        )
    except ValueError as error:
        return False, str(error)
    try:
        candidate = build_helix_candidate(obj, work_spec)
    except helix.HelixError as error:
        return False, str(error)
    old_props = _helix_expression_properties_of(old)
    prop_map = {
        field: old_props[field]
        for field in normalized_expressions
        if old_props.get(field)
    }
    try:
        bound_props = _bind_helix_expression_properties(
            obj, expression_values, normalized_expressions, prop_map
        )
    except ValueError as error:
        _prune_helix_expression_properties(obj, helices(obj))
        return False, str(error)
    spec = work_spec
    if not _same_helix_source(old, spec):
        entries = [copy.deepcopy(entry) for entry in helices(obj)]
        del entries[index]
        _set_helices(obj, entries, prune=False)
        _pad_construction(obj, "Helix")
        _remove_helix_helpers(obj, old)
        new_entry = _create_helix_helpers(obj, candidate, spec)
        if normalized_expressions:
            new_entry["expressions"] = normalized_expressions
            new_entry["expression_properties"] = bound_props
        entries = [copy.deepcopy(entry) for entry in helices(obj)]
        if index > len(entries):
            index = len(entries)
        entries.insert(index, new_entry)
        _set_helices(obj, entries)
        _pad_construction(obj, "Helix")
        return True, candidate.get("warning", "")

    # Same source: move the existing helper points and keep the user's other
    # constraints on them.  A radial line is added or removed only when a
    # radius crosses zero.
    frame_entry = dict(old)
    frame_entry["hand"] = candidate["hand"]
    frame_entry["start_clock"] = candidate["start_clock"]
    frame_entry["end_clock"] = candidate["end_clock"]
    if candidate["kind"] == "path":
        frame_entry["path"] = [list(item) for item in candidate["path"]]
        if candidate.get("clock_frame"):
            frame_entry["clock_frame"] = copy.deepcopy(candidate["clock_frame"])
        else:
            frame_entry.pop("clock_frame", None)
    else:
        frame_entry["normal"] = list(candidate["normal"])
        frame_entry["reference"] = list(candidate["reference"])
    start_pt = int(old.get("start_point"))
    end_pt = int(old.get("end_point"))
    set_points(
        obj,
        {
            start_pt: candidate["start_position"],
            end_pt: candidate["end_position"],
        },
    )
    if candidate["kind"] == "path":
        path = candidate["path_object"]
        mothers = {"start": path.start_point, "end": path.end_point}
    else:
        centre = int(old.get("centre"))
        mothers = {"start": centre, "end": centre}
    for end in ("start", "end"):
        entries = [copy.deepcopy(entry) for entry in helices(obj)]
        old = entries[index]
        helper_pt = int(old.get("start_point" if end == "start" else "end_point"))
        mother_pt = int(mothers[end])
        line_key = "start_line" if end == "start" else "end_line"
        line_index = old.get(line_key)
        radius = candidate["start_radius" if end == "start" else "end_radius"]
        clock = candidate["start_clock" if end == "start" else "end_clock"]
        if radius > helix.RADIUS_TOL:
            if line_index is None or not 0 <= int(line_index) < len(segments(obj)):
                _remove_coincident_rows(obj, helper_pt, mother_pt)
                line_index = add_segment(obj, mother_pt, helper_pt)
                set_construction(obj, "Segment", line_index, True)
                entries = [copy.deepcopy(entry) for entry in helices(obj)]
                old = entries[index]
                old[line_key] = line_index
                entries[index] = old
                _set_helices(obj, entries)
            _update_clock_row(obj, int(line_index), clock, frame_entry, end)
        else:
            if line_index is not None and 0 <= int(line_index) < len(segments(obj)):
                delete_segment(obj, int(line_index), cleanup=False)
                entries = [copy.deepcopy(entry) for entry in helices(obj)]
                old = entries[index]
                old[line_key] = None
                entries[index] = old
                _set_helices(obj, entries)
            _ensure_coincident_row(obj, helper_pt, mother_pt)
    entries = [copy.deepcopy(entry) for entry in helices(obj)]
    old = entries[index]
    old.update(
        {
            "closed": bool(candidate.get("closed", False)),
            "hand": candidate["hand"],
            "pitch": candidate["pitch"],
            "pitch_mode": candidate["pitch_mode"],
            "start_radius": candidate["start_radius"],
            "end_radius": candidate["end_radius"],
            "start_condition": candidate["start_condition"],
            "end_condition": candidate["end_condition"],
            "start_clock": candidate["start_clock"],
            "end_clock": candidate["end_clock"],
            "lock_clocks": bool(candidate.get("lock_clocks", True)),
            "base_turns": candidate["base_turns"],
            "turn_fraction": candidate["turn_fraction"],
        }
    )
    if candidate["kind"] == "path":
        old["path"] = [list(item) for item in candidate["path"]]
        if candidate.get("clock_frame"):
            old["clock_frame"] = copy.deepcopy(candidate["clock_frame"])
        else:
            old.pop("clock_frame", None)
    else:
        old["normal"] = list(candidate["normal"])
        old["reference"] = list(candidate["reference"])
    if normalized_expressions:
        old["expressions"] = normalized_expressions
        old["expression_properties"] = bound_props
    else:
        old.pop("expressions", None)
        old.pop("expression_properties", None)
    entries[index] = old
    _set_helices(obj, entries)
    _pad_construction(obj, "Helix")
    return True, candidate.get("warning", "")


def _point_used_by_geometry(obj, point):
    for pair in segments(obj):
        if point in pair:
            return True
    for triple in arcs(obj):
        if point in triple:
            return True
    for pair in circles(obj):
        if point in pair:
            return True
    return False


def _point_used_by_helix(obj, point):
    for entry in helices(obj):
        if entry.get("start_point") == point or entry.get("end_point") == point:
            return True
        if entry.get("centre") == point:
            return True
    return False


def _remove_helix_auto_constraints(obj, points):
    """Drop the automatic Coincident rows that tied helpers to the helix."""
    wanted = set()
    for point in points:
        try:
            wanted.add(int(point))
        except (TypeError, ValueError):
            continue
    if not wanted:
        return
    constraints = constraints_of(obj)
    kept = []
    changed = False
    for constraint in constraints:
        if (
            constraint.get("type") == "Coincident"
            and constraint.get("helix_auto")
        ):
            refs = list(constraint.get("refs") or [])
            hit = False
            for ref in refs:
                try:
                    if int(ref) in wanted:
                        hit = True
                        break
                except (TypeError, ValueError):
                    continue
            if hit:
                changed = True
                continue
        kept.append(constraint)
    if changed:
        _set_constraints(obj, kept)


def _remove_helix_helpers(obj, entry):
    """Delete a removed helix's radial lines and unrelated helper points."""
    removed_points = set()
    line_indices = []
    for key in ("start_line", "end_line"):
        value = entry.get(key)
        if value is None:
            continue
        try:
            value = int(value)
        except (TypeError, ValueError):
            continue
        if 0 <= value < len(segments(obj)) and value not in line_indices:
            line_indices.append(value)
    for line_index in sorted(line_indices, reverse=True):
        delete_segment(obj, line_index, cleanup=False)
    point_indices = []
    for key in ("start_point", "end_point"):
        value = entry.get(key)
        if value is None:
            continue
        try:
            value = int(value)
        except (TypeError, ValueError):
            continue
        if 0 <= value < len(obj.Points) and value not in point_indices:
            point_indices.append(value)
    if entry.get("centre_owned"):
        value = entry.get("centre")
        if value is not None:
            try:
                value = int(value)
            except (TypeError, ValueError):
                value = None
            if (
                value is not None
                and 0 <= value < len(obj.Points)
                and value not in point_indices
            ):
                point_indices.append(value)
    _remove_helix_auto_constraints(obj, point_indices)
    for point_index in sorted(point_indices, reverse=True):
        if not 0 <= point_index < len(obj.Points):
            continue
        if _point_used_by_geometry(obj, point_index):
            continue
        if _point_used_by_helix(obj, point_index):
            continue
        if delete_point(obj, point_index):
            removed_points.add(point_index)
    return removed_points


def _cleanup_dropped_helices(obj, dropped):
    """Remove helper geometry of helices that lost their source."""
    if not dropped:
        return set()
    line_indices = []
    for entry in dropped:
        for key in ("start_line", "end_line"):
            value = entry.get(key)
            if value is None:
                continue
            try:
                value = int(value)
            except (TypeError, ValueError):
                continue
            if 0 <= value < len(segments(obj)) and value not in line_indices:
                line_indices.append(value)
    for line_index in sorted(line_indices, reverse=True):
        delete_segment(obj, line_index, cleanup=False)
    point_indices = []
    for entry in dropped:
        keys = ["start_point", "end_point"]
        if entry.get("centre_owned"):
            keys.append("centre")
        for key in keys:
            value = entry.get(key)
            if value is None:
                continue
            try:
                value = int(value)
            except (TypeError, ValueError):
                continue
            if 0 <= value < len(obj.Points) and value not in point_indices:
                point_indices.append(value)
    _remove_helix_auto_constraints(obj, point_indices)
    removed_points = set()
    for point_index in sorted(point_indices, reverse=True):
        if not 0 <= point_index < len(obj.Points):
            continue
        if _point_used_by_geometry(obj, point_index):
            continue
        if _point_used_by_helix(obj, point_index):
            continue
        if delete_point(obj, point_index):
            removed_points.add(point_index)
    return removed_points


def delete_helix(obj, index):
    """Delete helix *index* and its unrelated construction helpers."""
    entries = helices(obj)
    try:
        index = int(index)
    except (TypeError, ValueError):
        return False
    if not 0 <= index < len(entries):
        return False
    entry = entries[index]
    helix_groups = group_membership(obj, "Helix")
    del entries[index]
    _set_helices(obj, entries)
    _pad_construction(obj, "Helix")
    if 0 <= index < len(helix_groups):
        del helix_groups[index]
    _write_group_membership(obj, "Helix", helix_groups[: len(entries)])
    _remove_helix_helpers(obj, entry)
    return True


def _remap_helices(
    obj, point_map=None, segment_map=None, arc_map=None, circle_map=None
):
    """Follow deleted geometry in every helix definition; return dropped ones."""
    entries = helices(obj)
    if not entries:
        return []
    original_groups = group_membership(obj, "Helix")
    kept = []
    kept_groups = []
    dropped = []
    changed = False

    def dropped_entry(entry):
        """Keep helper indices current for cleanup after point/segment shifts."""
        cleaned = dict(entry)
        if str(cleaned.get("kind")) == "path" and not any(
            str(item[0]) == "Circle"
            for item in (cleaned.get("path") or [])
            if item
        ):
            return cleaned
        for key in ("start_point", "end_point", "centre"):
            if key not in cleaned or cleaned.get(key) is None:
                continue
            try:
                value = int(cleaned[key])
            except (TypeError, ValueError):
                continue
            if point_map is not None and value in point_map:
                cleaned[key] = point_map[value]
        for key in ("start_line", "end_line"):
            if key not in cleaned or cleaned.get(key) is None:
                continue
            try:
                value = int(cleaned[key])
            except (TypeError, ValueError):
                cleaned[key] = None
                continue
            if segment_map is None:
                continue
            cleaned[key] = segment_map.get(value)
        return cleaned

    for position, entry in enumerate(entries):
        helix_group = original_groups[position] if position < len(original_groups) else 0
        new = dict(entry)
        alive = True
        for key in ("start_point", "end_point", "centre"):
            if key not in new or new.get(key) is None:
                continue
            try:
                old_value = int(new[key])
            except (TypeError, ValueError):
                alive = False
                break
            if point_map is not None:
                if old_value not in point_map:
                    alive = False
                    break
                new[key] = point_map[old_value]
                if new[key] != old_value:
                    changed = True
        if not alive:
            dropped.append(dropped_entry(entry))
            changed = True
            continue
        for key in ("start_line", "end_line"):
            if key not in new or new.get(key) is None:
                continue
            try:
                old_value = int(new[key])
            except (TypeError, ValueError):
                new[key] = None
                changed = True
                continue
            if segment_map is not None:
                if old_value not in segment_map:
                    new[key] = None
                    changed = True
                else:
                    new[key] = segment_map[old_value]
                    if new[key] != old_value:
                        changed = True
        if str(new.get("kind")) == "path":
            new_path = []
            for item in new.get("path") or []:
                try:
                    kind = str(item[0])
                    old_value = int(item[1])
                    reverse = bool(item[2])
                except (IndexError, TypeError, ValueError):
                    alive = False
                    break
                if kind == "Segment" and segment_map is not None:
                    if old_value not in segment_map:
                        alive = False
                        break
                    mapped = segment_map[old_value]
                elif kind == "Arc" and arc_map is not None:
                    if old_value not in arc_map:
                        alive = False
                        break
                    mapped = arc_map[old_value]
                elif kind == "Circle" and circle_map is not None:
                    if old_value not in circle_map or circle_map[old_value] is None:
                        alive = False
                        break
                    mapped = circle_map[old_value]
                else:
                    mapped = old_value
                if mapped != old_value:
                    changed = True
                new_path.append([kind, mapped, reverse])
            if not alive:
                dropped.append(dropped_entry(entry))
                changed = True
                continue
            new["path"] = new_path
        kept.append(new)
        kept_groups.append(helix_group)
    if changed:
        _set_helices(obj, kept)
        _pad_construction(obj, "Helix")
        _write_group_membership(obj, "Helix", kept_groups)
    return dropped


def _remap_clock_constraint(constraint, segment_map, arc_map, circle_map=None):
    """Follow deleted geometry in a ClockAngle row, or drop it."""
    refs = list(constraint.get("refs") or [])
    if len(refs) != 1:
        return None
    try:
        segment = int(refs[0])
    except (TypeError, ValueError):
        return None
    if segment_map is not None:
        if segment not in segment_map:
            return None
        segment = segment_map[segment]
    new = dict(constraint, refs=[segment])
    if "path_kind" in new:
        kind = str(new.get("path_kind"))
        try:
            ref = int(new.get("path_ref", -1))
        except (TypeError, ValueError):
            return None
        if kind == "Segment" and segment_map is not None:
            if ref not in segment_map:
                return None
            ref = segment_map[ref]
        elif kind == "Arc" and arc_map is not None:
            if ref not in arc_map:
                return None
            ref = arc_map[ref]
        elif kind == "Circle" and circle_map is not None:
            if ref not in circle_map or circle_map[ref] is None:
                return None
            ref = circle_map[ref]
        new["path_ref"] = ref
    return new


def add_on_circle(obj, point, circle, quarter=False):
    """Hold *point* on the edge of *circle* and return its index, or ``None``.

    ``None`` means the sketch already held that measurement and the auto remove
    redundants option dropped the new row.

    The point is kept in the circle's plane at the circle's radius, so it rides
    the circle when the circle moves or is given a new radius.  The row names the
    point and the circle, with the kinds that say which list each is in.  With
    ``quarter`` the point is also held square to the rim point, which fixes it a
    quarter turn round the circle instead of letting it slide; that is how the
    circle tools keep their third control point in place.
    """
    point, circle = int(point), int(circle)
    if point in circle_points(obj, circle):
        raise ValueError("that point is already held on that circle")
    row = {
        "type": "OnCircle",
        "refs": [point, circle],
        "kinds": ["Point", "Circle"],
    }
    if quarter:
        row["quarter"] = True
    return add_constraint(obj, row)


def add_on_segment(obj, point, segment):
    """Hold *point* on the endless line through *segment* and return its index.

    ``None`` means the sketch already held that measurement and the auto remove
    redundants option dropped the new row.

    The point is free to slide along the line, including past either end, the
    way the 2D sketcher's point-on-line constraint works.  The row names the
    point and the segment, with the kinds that say which list each is in.
    """
    point, segment = int(point), int(segment)
    try:
        start, end = segments(obj)[segment]
    except IndexError:
        raise ValueError("that segment does not exist") from None
    if point in (start, end):
        raise ValueError("that point already defines that segment")
    if geometry.length(geometry.sub(obj.Points[end], obj.Points[start])) < 1e-12:
        raise ValueError("that segment has no length yet")
    if find_constraints(obj, "OnSegment", [point, segment]):
        raise ValueError("that point is already held on that line")
    return add_constraint(
        obj,
        {
            "type": "OnSegment",
            "refs": [point, segment],
            "kinds": ["Point", "Segment"],
        },
    )


def add_on_arc(obj, point, arc):
    """Hold *point* on the circle of *arc* and return its index, or ``None``.

    ``None`` means the sketch already held that measurement and the auto remove
    redundants option dropped the new row.

    The drawn span is not part of the row: the point is held on the arc's
    supporting circle, so it may lie outside the part the arc draws.  This is
    the same whole-circle reading a remote Tangent uses.  The point is kept in
    the arc's plane at its radius, so it follows the arc when it moves or is
    resized.  The row names the point and the arc.
    """
    point, arc = int(point), int(arc)
    try:
        triple = arcs(obj)[arc]
    except IndexError:
        raise ValueError("that arc does not exist") from None
    if point in triple:
        raise ValueError("that point already defines that arc")
    if element_radius(obj, "Arc", arc) is None:
        raise ValueError("that arc has no circle yet")
    if find_constraints(obj, "OnArc", [point, arc]):
        raise ValueError("that point is already held on that arc")
    return add_constraint(
        obj,
        {
            "type": "OnArc",
            "refs": [point, arc],
            "kinds": ["Point", "Arc"],
        },
    )


def _construction_length(obj, kind):
    """How many elements of *kind* the sketch has."""
    if kind == "Point":
        return len(obj.Points)
    if kind == "Segment":
        return len(segments(obj))
    if kind == "Circle":
        return len(circles(obj))
    if kind == "Ellipse":
        return len(ellipses(obj))
    if kind == "Helix":
        return len(helices(obj))
    if kind == "BSpline":
        return len(bsplines(obj))
    return len(arcs(obj))


def construction(obj, kind):
    """The construction flags of *kind*: one per element, missing ones False.

    The flags follow the geometry written through this module.  A direct write
    to ``obj.Points``/``obj.Segments``/``obj.Arcs`` of a different length can
    leave them out of step, because a list of numbers carries no identity: add
    and delete geometry through the functions here.
    """
    name = CONSTRUCTION_PROPERTIES[kind]
    values = [bool(value) for value in (getattr(obj, name, None) or [])]
    length = _construction_length(obj, kind)
    return (values + [False] * length)[:length]


def _write_construction(obj, kind, flags):
    """Store the construction flags of *kind*, adding the property if missing."""
    name = CONSTRUCTION_PROPERTIES[kind]
    if not hasattr(obj, name):  # a sketch made before construction geometry
        Sketch3D._add_properties(obj)
    setattr(obj, name, [bool(flag) for flag in flags])


def _pad_construction(obj, kind):
    """Keep one flag per element of *kind*, new elements being ordinary geometry."""
    flags = construction(obj, kind)
    name = CONSTRUCTION_PROPERTIES[kind]
    if list(getattr(obj, name, None) or []) != flags:
        _write_construction(obj, kind, flags)


def is_construction(obj, kind, index):
    """Whether element *index* of *kind* is construction geometry."""
    flags = construction(obj, kind)
    return 0 <= index < len(flags) and flags[index]


def _flag_rows(obj, kind, rows, flag):
    """Give every row in *rows* the construction *flag* of *kind*, in one write."""
    flags = construction(obj, kind)
    chosen = [index for index in rows if 0 <= index < len(flags)]
    if not chosen:
        return False
    for index in chosen:
        flags[index] = bool(flag)
    _write_construction(obj, kind, flags)
    return True


def set_construction(obj, kind, index, flag=True):
    """Flag one element as construction geometry, or back as ordinary geometry."""
    return _flag_rows(obj, kind, [index], flag)


def toggle_construction(
    obj, points=(), segments=(), arcs=(), circles=(), helices=(), bsplines=(), ellipses=()
):
    """Toggle construction geometry on the given elements, all together.

    A selection that is already all construction goes back to ordinary
    geometry; anything else becomes construction, so a mixed selection turns
    into construction in one press.  Returns ``(count, construction)``: how
    many elements the toggle applied to, and the state they now have.
    """
    chosen = []
    states = []
    for kind, indices in (
        ("Point", points),
        ("Segment", segments),
        ("Arc", arcs),
        ("Circle", circles),
        ("Ellipse", ellipses),
        ("Helix", helices),
        ("BSpline", bsplines),
    ):
        flags = construction(obj, kind)
        for index in indices:
            if 0 <= index < len(flags) and (kind, index) not in chosen:
                chosen.append((kind, index))
                states.append(flags[index])
    if not chosen:
        return 0, False
    target = not all(states)
    for kind in CONSTRUCTION_PROPERTIES:
        _flag_rows(
            obj,
            kind,
            [index for chosen_kind, index in chosen if chosen_kind == kind],
            target,
        )
    return len(chosen), target


# -- rigid groups ---------------------------------------------------------------

#: Element kinds that can join a rigid group, and every kind that carries flags.
GROUP_KINDS = ("Point", "Segment", "Arc", "Circle", "Ellipse", "Helix", "BSpline")
GROUP_FLAG_KINDS = ("Point", "Segment", "Arc", "Circle", "Ellipse", "Helix", "BSpline")


def group_membership(obj, kind):
    """The group ids of *kind*: one per element, 0 when ungrouped.

    Missing entries are ungrouped, and the list is padded to the current number
    of elements just like the construction flags.
    """
    name = GROUP_PROPERTIES[kind]
    values = []
    for value in getattr(obj, name, None) or []:
        try:
            number = int(value)
        except (TypeError, ValueError):
            number = 0
        values.append(number if number > 0 else 0)
    length = _construction_length(obj, kind)
    return (values + [0] * length)[:length]


def _write_group_membership(obj, kind, values):
    """Store the group ids of *kind*, adding the property if it is missing."""
    name = GROUP_PROPERTIES[kind]
    numbers = [int(value) if int(value) > 0 else 0 for value in values]
    if not hasattr(obj, name):
        if not any(numbers):
            return
        Sketch3D._add_properties(obj)
    setattr(obj, name, numbers)


def _pad_group_membership(obj, kind):
    """Keep one group id per element of *kind*, new elements being ungrouped."""
    name = GROUP_PROPERTIES[kind]
    if not hasattr(obj, name):
        return
    values = group_membership(obj, kind)
    if list(getattr(obj, name, None) or []) != values:
        setattr(obj, name, values)


def group_of_element(obj, kind, index):
    """The group id of element *index* of *kind*, or 0 when ungrouped."""
    if kind not in GROUP_PROPERTIES:
        return 0
    flags = group_membership(obj, kind)
    try:
        number = int(index)
    except (TypeError, ValueError):
        return 0
    return flags[number] if 0 <= number < len(flags) else 0


def point_group(obj, index):
    """The group id of a point, or 0 when it is ungrouped."""
    return group_of_element(obj, "Point", index)


def is_grouped(obj, kind, index):
    """Whether element *index* of *kind* belongs to a rigid group."""
    return group_of_element(obj, kind, index) > 0


def group_points_of(obj, group_id):
    """Sorted point indices in group *group_id*."""
    try:
        group_id = int(group_id)
    except (TypeError, ValueError):
        return []
    if group_id <= 0:
        return []
    return [
        index
        for index, flag in enumerate(group_membership(obj, "Point"))
        if flag == group_id
    ]


def groups(obj):
    """All groups as dicts: ``id`` plus member index lists for each kind."""
    memberships = {
        kind: group_membership(obj, kind) for kind in GROUP_FLAG_KINDS
    }
    ids = sorted(
        {
            group_id
            for values in memberships.values()
            for group_id in values
            if group_id > 0
        }
    )
    keys = {
        "Point": "points",
        "Segment": "segments",
        "Arc": "arcs",
        "Circle": "circles",
        "Ellipse": "ellipses",
        "Helix": "helices",
        "BSpline": "bsplines",
    }
    result = []
    for group_id in ids:
        entry = {"id": group_id}
        for kind in GROUP_FLAG_KINDS:
            entry[keys[kind]] = [
                index
                for index, flag in enumerate(memberships[kind])
                if flag == group_id
            ]
        result.append(entry)
    return result


def group_members(obj, group_id):
    """The member index lists of one group, or ``None`` when it does not exist."""
    for entry in groups(obj):
        if entry["id"] == group_id:
            return entry
    return None


def expand_group_points(obj, points):
    """The given point indices plus every member of any group they touch."""
    selected = set()
    for value in points:
        try:
            index = int(value)
        except (TypeError, ValueError):
            continue
        if 0 <= index < len(obj.Points):
            selected.add(index)
    if not selected:
        return []
    flags = group_membership(obj, "Point")
    touched = {flags[index] for index in selected if flags[index] > 0}
    if touched:
        for index, flag in enumerate(flags):
            if flag in touched:
                selected.add(index)
    return sorted(selected)


def group_ids_for_selection(
    obj, points=(), segments=(), arcs=(), circles=(), helices=(), bsplines=(), ellipses=()
):
    """Sorted group ids touched by a selection of elements."""
    touched = set()
    for kind, indices in (
        ("Point", points),
        ("Segment", segments),
        ("Arc", arcs),
        ("Circle", circles),
        ("Ellipse", ellipses),
        ("Helix", helices),
        ("BSpline", bsplines),
    ):
        if kind not in GROUP_PROPERTIES:
            continue
        flags = group_membership(obj, kind)
        for raw in indices:
            try:
                index = int(raw)
            except (TypeError, ValueError):
                continue
            if 0 <= index < len(flags) and flags[index] > 0:
                touched.add(flags[index])
    return sorted(touched)


_segments_for_group = segments
_arcs_for_group = arcs
_circles_for_group = circles
_helices_for_group = helices


def _group_selection_indices(
    obj, points, segments, arcs, circles, helices, bspline_indices=(), ellipse_indices=()
):
    """Valid, duplicate-free indices for each kind of a grouping selection."""
    limits = {
        "Point": len(obj.Points),
        "Segment": len(_segments_for_group(obj)),
        "Arc": len(_arcs_for_group(obj)),
        "Circle": len(_circles_for_group(obj)),
        "Ellipse": len(ellipses(obj)),
        "Helix": len(_helices_for_group(obj)),
        "BSpline": len(bsplines(obj)),
    }
    chosen = {}
    for kind, indices in (
        ("Point", points),
        ("Segment", segments),
        ("Arc", arcs),
        ("Circle", circles),
        ("Ellipse", ellipse_indices),
        ("Helix", helices),
        ("BSpline", bspline_indices),
    ):
        valid = []
        for raw in indices:
            try:
                index = int(raw)
            except (TypeError, ValueError):
                continue
            if 0 <= index < limits[kind] and index not in valid:
                valid.append(index)
        chosen[kind] = valid
    return chosen


def _helix_dependency_indices(obj, helix_indices):
    """Valid helix indices and the points, segments, arcs and circles they use.

    A helix or spiral uses its helper points, radial helper lines and mother
    path or centre.  Missing or stale references are skipped.
    """
    entries = helices(obj)
    point_count = len(obj.Points)
    pairs = segments(obj)
    triples = arcs(obj)
    circle_rows = circles(obj)
    chosen = []
    point_ids = set()
    segment_ids = set()
    arc_ids = set()
    circle_ids = set()
    for raw in helix_indices:
        try:
            index = int(raw)
        except (TypeError, ValueError):
            continue
        if not 0 <= index < len(entries) or index in chosen:
            continue
        entry = entries[index]
        if not isinstance(entry, dict):
            continue
        chosen.append(index)
        for key in ("start_point", "end_point"):
            try:
                point = int(entry.get(key))
            except (TypeError, ValueError):
                continue
            if 0 <= point < point_count:
                point_ids.add(point)
        kind = str(entry.get("kind") or "path")
        if kind == "spiral":
            try:
                centre = int(entry.get("centre"))
            except (TypeError, ValueError):
                centre = None
            if centre is not None and 0 <= centre < point_count:
                point_ids.add(centre)
        for key in ("start_line", "end_line"):
            try:
                line = int(entry.get(key))
            except (TypeError, ValueError):
                continue
            if 0 <= line < len(pairs):
                segment_ids.add(line)
        if kind == "path":
            for item in entry.get("path") or []:
                try:
                    item_kind = str(item[0])
                    item_index = int(item[1])
                except (IndexError, TypeError, ValueError):
                    continue
                if item_kind == "Segment" and 0 <= item_index < len(pairs):
                    segment_ids.add(item_index)
                elif item_kind == "Arc" and 0 <= item_index < len(triples):
                    arc_ids.add(item_index)
                elif item_kind == "Circle" and 0 <= item_index < len(circle_rows):
                    circle_ids.add(item_index)
                    centre, rim = circle_rows[item_index]
                    for point in (centre, rim):
                        if 0 <= point < point_count:
                            point_ids.add(point)
                    for point in circle_points(obj, item_index):
                        if 0 <= point < point_count:
                            point_ids.add(point)
    return chosen, point_ids, segment_ids, arc_ids, circle_ids


def _include_helix_group_geometry(obj, chosen):
    """Add the helpers, radial lines and mother geometry of chosen helices."""
    _entries, point_ids, segment_ids, arc_ids, circle_ids = (
        _helix_dependency_indices(obj, chosen["Helix"])
    )
    chosen["Point"] = sorted(set(chosen["Point"]) | point_ids)
    chosen["Segment"] = sorted(set(chosen["Segment"]) | segment_ids)
    chosen["Arc"] = sorted(set(chosen["Arc"]) | arc_ids)
    chosen["Circle"] = sorted(set(chosen["Circle"]) | circle_ids)
    return chosen


def group_elements(
    obj, points=(), segments=(), arcs=(), circles=(), helices=(), bsplines=(), ellipses=()
):
    """Put the selected geometry in a new rigid group and return its id.

    Every control point of the selected elements joins the group, including
    all of a B-spline's control poles, whether the B-spline was imported or
    copied, so the points stay together and the elements keep their shape.
    A helix or spiral also brings its helper points, radial lines, mother path
    or centre into the group.  The new group is not constrained to the world:
    the solver keeps its members rigid while leaving the whole group free to
    move and turn in 3D.  Selected geometry that already belongs to a group
    raises ``ValueError``.
    """
    chosen = _group_selection_indices(
        obj, points, segments, arcs, circles, helices, bsplines, ellipses
    )
    if not any(chosen[kind] for kind in GROUP_KINDS):
        raise ValueError("Select geometry to group.")
    chosen = _include_helix_group_geometry(obj, chosen)
    member_points = control_points(
        obj,
        chosen["Point"],
        chosen["Segment"],
        chosen["Arc"],
        chosen["Circle"],
        bspline_indices=chosen["BSpline"],
        ellipse_indices=chosen["Ellipse"],
    )
    if not member_points and not any(
        chosen[kind] for kind in GROUP_KINDS if kind != "Point"
    ):
        raise ValueError("Select geometry to group.")
    for kind in GROUP_KINDS:
        flags = group_membership(obj, kind)
        indices = member_points if kind == "Point" else chosen[kind]
        for index in indices:
            if 0 <= index < len(flags) and flags[index] > 0:
                raise ValueError(
                    "Selected geometry is already in Group {}; ungroup it "
                    "first.".format(flags[index])
                )
    used = {
        flag
        for kind in GROUP_FLAG_KINDS
        for flag in group_membership(obj, kind)
        if flag > 0
    }
    group_id = max(used) + 1 if used else 1
    for kind in GROUP_KINDS:
        flags = group_membership(obj, kind)
        indices = member_points if kind == "Point" else chosen[kind]
        for index in indices:
            flags[index] = group_id
        _write_group_membership(obj, kind, flags)
    # Every new group gets a construction point at its bounding-box centre.
    # It is a group member, so the solver moves it with the rest of the group.
    add_group_center_point(obj, group_id)
    # Bring the solver state in step at once: the hidden RigidGroup row is
    # built from the geometry just grouped, and DoF / SolverMessage now show
    # the group as one rigid body free in 3D.
    solve(obj, recompute=False)
    return group_id


def ungroup_elements(
    obj, points=(), segments=(), arcs=(), circles=(), helices=(), bsplines=(), ellipses=()
):
    """Delete the boundaries of every group the selection touches.

    Each touched group is dissolved whole, even when only one member was
    selected.  Returns the number of group boundaries removed; 0 when the
    selection holds no grouped geometry.
    """
    chosen = _group_selection_indices(
        obj, points, segments, arcs, circles, helices, bsplines, ellipses
    )
    touched = set(
        group_ids_for_selection(
            obj,
            chosen["Point"],
            chosen["Segment"],
            chosen["Arc"],
            chosen["Circle"],
            chosen["Helix"],
            chosen["BSpline"],
            chosen["Ellipse"],
        )
    )
    if not touched:
        return 0
    for kind in GROUP_FLAG_KINDS:
        flags = group_membership(obj, kind)
        changed = False
        for index, flag in enumerate(flags):
            if flag in touched:
                flags[index] = 0
                changed = True
        if changed or hasattr(obj, GROUP_PROPERTIES[kind]):
            _write_group_membership(obj, kind, flags)
    solve(obj, recompute=False)
    return len(touched)


def ungroup_group(obj, group_id):
    """Delete one group boundary by id; returns 1 when removed, else 0."""
    try:
        group_id = int(group_id)
    except (TypeError, ValueError):
        return 0
    if group_id <= 0:
        return 0
    removed = False
    for kind in GROUP_FLAG_KINDS:
        flags = group_membership(obj, kind)
        changed = False
        for index, flag in enumerate(flags):
            if flag == group_id:
                flags[index] = 0
                changed = True
                removed = True
        if changed or hasattr(obj, GROUP_PROPERTIES[kind]):
            _write_group_membership(obj, kind, flags)
    if removed:
        solve(obj, recompute=False)
    return 1 if removed else 0


# -- group scaling --------------------------------------------------------------

_WORLD_AXES = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))


_SCALE_KIND_KEYS = (
    ("Point", "points"),
    ("Segment", "segments"),
    ("Arc", "arcs"),
    ("Circle", "circles"),
    ("Ellipse", "ellipses"),
    ("Helix", "helices"),
    ("BSpline", "bsplines"),
)


def _empty_scale_members():
    """An empty member map with one list for every geometry kind."""
    return {key: [] for _kind, key in _SCALE_KIND_KEYS}


def _selection_scale_members(
    obj, points=(), segments=(), arcs=(), circles=(), helices=(), bsplines=(), ellipses=()
):
    """Valid indices for a scale selection, with touched groups made whole.

    A selected helix or spiral brings the geometry that defines it into the
    scale too: its mother path or centre, its helper points and its radial
    helper lines.  Those elements can touch a rigid group, so the group
    closure runs after the helix members are added.
    """
    chosen = _group_selection_indices(
        obj, points, segments, arcs, circles, helices, bsplines, ellipses
    )
    members = _empty_scale_members()
    for kind, key in _SCALE_KIND_KEYS:
        members[key] = list(chosen[kind])
    touched = set()
    expanded_helices = set()
    while True:
        added_helix_members = False
        entries = list(getattr(obj, "Helices", None) or [])
        pending = []
        for raw in list(members.get("helices") or ()):
            try:
                helix_index = int(raw)
            except (TypeError, ValueError):
                continue
            if helix_index in expanded_helices or not 0 <= helix_index < len(entries):
                continue
            pending.append(helix_index)
        if pending:
            valid, add_points, add_segments, add_arcs, add_circles = (
                _helix_dependency_indices(obj, pending)
            )
            expanded_helices.update(valid)
            for key, added in (
                ("points", add_points),
                ("segments", add_segments),
                ("arcs", add_arcs),
                ("circles", add_circles),
            ):
                if not added:
                    continue
                merged = sorted(set(members[key]) | added)
                if merged != members[key]:
                    members[key] = merged
                    added_helix_members = True
        # A selected element can share a control point with a group member,
        # for example an ungrouped segment that starts at a grouped corner.
        # Check the control points too, so that group is pulled in whole.
        controlled = control_points(
            obj,
            points=members["points"],
            segment_indices=members["segments"],
            arc_indices=members["arcs"],
            circle_indices=members["circles"],
            bspline_indices=members["bsplines"],
            ellipse_indices=members["ellipses"],
        )
        found = set(
            group_ids_for_selection(
                obj,
                points=controlled,
                segments=members["segments"],
                arcs=members["arcs"],
                circles=members["circles"],
                helices=members["helices"],
                bsplines=members["bsplines"],
                ellipses=members["ellipses"],
            )
        )
        new_groups = sorted(found - touched)
        if not new_groups:
            if added_helix_members:
                continue
            break
        for group_id in new_groups:
            touched.add(group_id)
            entry = group_members(obj, group_id)
            if entry is None:
                continue
            for _kind, key in _SCALE_KIND_KEYS:
                members[key] = sorted(
                    set(members[key]) | set(entry.get(key) or ())
                )
    return members


def _members_have_geometry(members):
    """Whether a member map names at least one point or element."""
    return any(members.get(key) for _kind, key in _SCALE_KIND_KEYS)


def _members_geometry(obj, members, include_helices=True):
    """Point indices and sampled curves for the geometry in *members*."""
    point_ids = set(members.get("points") or [])
    point_ids.update(
        control_points(
            obj,
            segment_indices=members.get("segments") or (),
            arc_indices=members.get("arcs") or (),
            circle_indices=members.get("circles") or (),
            bspline_indices=members.get("bsplines") or (),
            ellipse_indices=members.get("ellipses") or (),
        )
    )
    points = [tuple(float(c) for c in point) for point in obj.Points]
    point_ids = sorted(index for index in point_ids if 0 <= index < len(points))
    curves = []
    pairs = segments(obj)
    for index in members.get("segments") or ():
        if not 0 <= index < len(pairs):
            continue
        start, end = pairs[index]
        if 0 <= start < len(points) and 0 <= end < len(points):
            curves.append([points[start], points[end]])
    triples = arcs(obj)
    for index in members.get("arcs") or ():
        if not 0 <= index < len(triples):
            continue
        start, middle, end = triples[index]
        if not all(0 <= ref < len(points) for ref in (start, middle, end)):
            continue
        curve = geometry.arc_polyline(points[start], points[middle], points[end])
        if curve:
            curves.append(curve)
    circle_entries = circles(obj)
    circle_norms = circle_normals(obj)
    for index in members.get("circles") or ():
        if not 0 <= index < len(circle_entries):
            continue
        centre, rim = circle_entries[index]
        if not 0 <= centre < len(points) or not 0 <= rim < len(points):
            continue
        normal = (
            circle_norms[index]
            if index < len(circle_norms)
            else (0.0, 0.0, 1.0)
        )
        radius = _circle_radius(points, (centre, rim), normal)
        curve = geometry.circle_polyline(points[centre], normal, radius)
        if curve:
            curves.append(curve)
    ellipse_entries = ellipses(obj)
    for index in members.get("ellipses") or ():
        if not 0 <= index < len(ellipse_entries):
            continue
        profile = _ellipse_profile(points, ellipse_entries[index])
        if profile is None:
            continue
        curve = geometry.ellipse_polyline(
            profile["center"],
            profile["u"],
            profile["v"],
            profile["start"],
            profile["end"],
        )
        if curve:
            curves.append(curve)
    for index in members.get("bsplines") or ():
        curve = bspline_curve_points(obj, index)
        if curve:
            curves.append(curve)
    if include_helices:
        for index in members.get("helices") or ():
            curve = helix_curve_points(obj, index)
            if curve:
                curves.append(curve)
    return point_ids, curves


def _members_touched_groups(obj, members):
    """Sorted group ids touched by the members of a scale selection."""
    touched = set()
    for kind, key in _SCALE_KIND_KEYS:
        if kind not in GROUP_PROPERTIES:
            continue
        flags = group_membership(obj, kind)
        for index in members.get(key) or ():
            if 0 <= index < len(flags) and flags[index] > 0:
                touched.add(flags[index])
    return sorted(touched)


def _single_group_of_members(obj, members):
    """The one group that holds every member, or 0 for a mixed selection."""
    found = set()
    for kind, key in _SCALE_KIND_KEYS:
        if kind not in GROUP_PROPERTIES:
            continue
        flags = group_membership(obj, kind)
        for index in members.get(key) or ():
            flag = flags[index] if 0 <= index < len(flags) else 0
            if flag <= 0:
                return 0
            found.add(flag)
            if len(found) > 1:
                return 0
    return found.pop() if len(found) == 1 else 0


def _members_scale_anchor(obj, members):
    """Centre of the bounding box of a selection's points and sampled curves."""
    point_ids, curves = _members_geometry(obj, members)
    coords = [tuple(float(c) for c in obj.Points[index]) for index in point_ids]
    coords.extend(
        tuple(float(c) for c in point)
        for curve in curves
        for point in curve
    )
    if not coords:
        return None
    low = [min(point[axis] for point in coords) for axis in range(3)]
    high = [max(point[axis] for point in coords) for axis in range(3)]
    return tuple(0.5 * (low[axis] + high[axis]) for axis in range(3))


def _group_scale_anchor(obj, group_id):
    """Centre of the bounding box of a group's points and sampled curves."""
    members = group_members(obj, group_id)
    if members is None:
        return None
    return _members_scale_anchor(obj, members)


def add_group_center_point(obj, group_id, reuse_ungrouped=True):
    """Add a construction point at the bounding-box centre of one group.

    The new point joins the group, so it moves with the group when the group
    moves or scales.  It can be selected like any other point, for example as
    the centre of a Symmetry constraint.  Returns the new point index, or
    ``None`` when the group does not exist or has no geometry.

    With *reuse_ungrouped* true, an ungrouped construction point already at
    the centre joins the group instead of adding a point.  Paste passes false
    so it never takes an unrelated free point; it reuses only a construction
    point copied with the group, or adds a fresh centre.
    """
    try:
        group_id = int(group_id)
    except (TypeError, ValueError):
        return None
    if group_id <= 0:
        return None
    centre = _group_scale_anchor(obj, group_id)
    if centre is None:
        return None
    tolerance = 1e-7 * max(1.0, max(abs(value) for value in centre))
    point_flags = construction(obj, "Point")
    locked = locked_points(obj)
    same_group_at_centre = None
    same_group_unused = []
    ungrouped_at_centre = None
    for index, point in enumerate(obj.Points):
        flag = point_group(obj, index)
        if flag not in (0, group_id):
            continue
        if not (0 <= index < len(point_flags) and point_flags[index]):
            continue
        if index in locked or _element_uses_point(obj, index):
            continue
        at_centre = all(
            abs(float(point[axis]) - centre[axis]) <= tolerance
            for axis in range(3)
        )
        if flag == group_id:
            if at_centre:
                same_group_at_centre = index
                break
            same_group_unused.append(index)
        elif at_centre:
            ungrouped_at_centre = index
    if same_group_at_centre is not None:
        return same_group_at_centre
    if not reuse_ungrouped and len(same_group_unused) == 1:
        # A stale centre copied from a group whose members changed stays the
        # one centre of the pasted group.
        return same_group_unused[0]
    if reuse_ungrouped and ungrouped_at_centre is not None:
        index = ungrouped_at_centre
    else:
        index = add_point(obj, centre)
        set_construction(obj, "Point", index, True)
    flags = group_membership(obj, "Point")
    if index >= len(flags):
        flags.extend([0] * (index + 1 - len(flags)))
    flags[index] = group_id
    _write_group_membership(obj, "Point", flags)
    return index


def _members_scale_problem(obj, members, point_ids, group_id=None):
    """Why *members* cannot be scaled, or an empty string."""
    label = "Group {}".format(group_id) if group_id is not None else "The selection"
    if not _members_have_geometry(members):
        return "{} has nothing to scale.".format(label)
    all_helices = helices(obj)
    helix_entries = []
    for raw in members.get("helices") or ():
        try:
            index = int(raw)
        except (TypeError, ValueError):
            continue
        if 0 <= index < len(all_helices) and isinstance(all_helices[index], dict):
            helix_entries.append(all_helices[index])
    helix_helpers = set()
    helix_clock_lines = set()
    for entry in helix_entries:
        for key in ("start_point", "end_point"):
            try:
                helix_helpers.add(int(entry.get(key)))
            except (TypeError, ValueError):
                pass
        for key in ("start_line", "end_line"):
            try:
                helix_clock_lines.add(int(entry.get(key)))
            except (TypeError, ValueError):
                pass
    locked = locked_points(obj)
    if any(index in locked for index in point_ids):
        if group_id is not None:
            return (
                "Group {} has locked geometry. Remove its constraints or ungroup "
                "it before scaling.".format(group_id)
            )
        if helix_entries:
            return (
                "The selection has locked geometry, including a helix or its "
                "mother line. Remove its constraints before scaling."
            )
        return (
            "The selection has locked geometry. Remove its constraints before "
            "scaling."
        )
    member_sets = {
        "Point": set(point_ids),
        "Segment": set(members.get("segments") or ()),
        "Arc": set(members.get("arcs") or ()),
        "Circle": set(members.get("circles") or ()),
        "Ellipse": set(members.get("ellipses") or ()),
        "Helix": set(members.get("helices") or ()),
        "BSpline": set(members.get("bsplines") or ()),
    }
    point_ref_types = {
        "Coincident",
        "Distance",
        "Lock",
        "AlignX",
        "AlignY",
        "AlignZ",
        "Symmetric",
        "SymmetricAxis",
        "SymmetricLine",
        "OnPlane",
        "AngleAxis",
    }
    segment_ref_types = {
        "Parallel",
        "Perpendicular",
        "Collinear",
        "Angle",
        "Tangent",
        "EqualLength",
        "ClockAngle",
    }
    arc_ref_types = {"Radius", "Diameter", "EqualRadius", "ArcMid"}

    def ref_touches(ref, kind):
        try:
            number = int(ref)
        except (TypeError, ValueError):
            return False
        if kind is not None:
            return number in member_sets.get(str(kind), ())
        return any(number in values for values in member_sets.values())

    def intrinsic_helix_row(constraint):
        """Whether the row is part of a selected helix's own construction."""
        kind = str(constraint.get("type") or "")
        refs = list(constraint.get("refs") or ())
        if kind == "ClockAngle" and len(refs) == 1:
            try:
                return int(refs[0]) in helix_clock_lines
            except (TypeError, ValueError):
                return False
        if kind == "OnCircle" and len(refs) == 2:
            try:
                point_ref, circle_ref = int(refs[0]), int(refs[1])
            except (TypeError, ValueError):
                return False
            return (
                point_ref in member_sets["Point"]
                and circle_ref in member_sets["Circle"]
            )
        if kind == "Coincident" and constraint.get("helix_auto") and helix_helpers:
            for ref in refs:
                try:
                    if int(ref) in helix_helpers:
                        return True
                except (TypeError, ValueError):
                    continue
        return False

    def touches_members(constraint):
        if not isinstance(constraint, dict):
            return False
        kind = str(constraint.get("type") or "")
        if kind in ("RigidGroup",):
            return False
        refs = list(constraint.get("refs") or ())
        kinds = list(constraint.get("kinds") or ())
        if len(kinds) != len(refs):
            if kind in point_ref_types:
                default = "Point"
            elif kind in segment_ref_types:
                default = "Segment"
            elif kind in arc_ref_types:
                default = "Arc"
            else:
                default = None
            kinds = [default] * len(refs)
        if any(ref_touches(ref, kind_) for ref, kind_ in zip(refs, kinds)):
            return True
        line = constraint.get("line")
        if line is not None:
            try:
                if int(line) in member_sets["Segment"]:
                    return True
            except (TypeError, ValueError):
                pass
        return False

    intrinsic_expression = False
    for constraint in constraints_of(obj):
        if intrinsic_helix_row(constraint):
            if str(constraint.get("expression") or "").strip():
                intrinsic_expression = True
            continue
        if touches_members(constraint):
            if group_id is not None:
                return (
                    "Group {} has constraints. Remove them or ungroup it before "
                    "scaling.".format(group_id)
                )
            if helix_entries:
                return (
                    "The selection has constraints on a helix or its mother "
                    "line. Remove them before scaling."
                )
            return (
                "The selection has constraints. Remove them before scaling."
            )
    if any(_helix_expressions_of(entry) for entry in helix_entries):
        if group_id is not None:
            return (
                "Group {} has constrained helix values. Remove them or ungroup "
                "it before scaling.".format(group_id)
            )
        return (
            "The selection has constraints on a helix value (an expression). "
            "Remove them before scaling."
        )
    if intrinsic_expression:
        if group_id is not None:
            return (
                "Group {} has a constrained helix clock angle. Remove it or "
                "ungroup it before scaling.".format(group_id)
            )
        return (
            "The selection has a constrained helix clock angle (an expression). "
            "Remove it before scaling."
        )
    return ""


def _members_scale_axes(obj, members, mode="group"):
    """Three unit directions for scaling the geometry in *members*.

    ``"world"`` gives the global X, Y and Z axes.  ``"group"`` follows the
    longest segment (or the first circle's radius, or the major ellipse axis),
    with the second axis across the geometry's plane and the third normal to it.
    """
    if str(mode).lower() in ("world", "global"):
        return _WORLD_AXES
    if str(mode).lower() not in ("group", "local", "selection"):
        raise ValueError("Unknown scale axes: {}".format(mode))
    point_ids, curves = _members_geometry(obj, members)
    points = [tuple(float(c) for c in point) for point in obj.Points]
    coords = [points[index] for index in point_ids]
    coords.extend(
        tuple(float(c) for c in point)
        for curve in curves
        for point in curve
    )
    if not coords:
        return _WORLD_AXES
    normal = None
    for index in members.get("circles") or ():
        norms = circle_normals(obj)
        if 0 <= index < len(norms):
            candidate = geometry.unit(tuple(float(c) for c in norms[index]))
            if geometry.length(candidate) > 1e-9:
                normal = candidate
                break
    if normal is None:
        triples = arcs(obj)
        for index in members.get("arcs") or ():
            if 0 <= index < len(triples):
                refs = list(triples[index])
                if len(refs) != 3 or any(not 0 <= ref < len(points) for ref in refs):
                    continue
                a, b, c = (points[ref] for ref in refs)
                candidate = geometry.arc_normal(a, b, c)
                if candidate is not None:
                    normal = geometry.unit(candidate)
                    break
    ellipse_axes = None
    if normal is None:
        entries = ellipses(obj)
        for index in members.get("ellipses") or ():
            if 0 <= index < len(entries):
                profile = _ellipse_profile(points, entries[index])
                if profile is not None:
                    normal = geometry.unit(
                        geometry.cross(profile["major_vector"], profile["minor_vector"])
                    )
                    ellipse_axes = profile
                    break
    if normal is not None and geometry.length(normal) < 1e-9:
        normal = None
    axis_u = None
    best = 0.0
    pairs = segments(obj)
    for index in members.get("segments") or ():
        if not 0 <= index < len(pairs):
            continue
        a, b = pairs[index]
        if not (0 <= a < len(points) and 0 <= b < len(points)):
            continue
        delta = geometry.sub(points[b], points[a])
        span = geometry.length(delta)
        if span > best:
            best = span
            axis_u = geometry.unit(delta)
    if axis_u is None and ellipse_axes is not None:
        candidate = geometry.unit(ellipse_axes["major_vector"])
        if geometry.length(candidate) > 1e-9:
            axis_u = candidate
    if axis_u is None:
        entry_list = circles(obj)
        for index in members.get("circles") or ():
            if not 0 <= index < len(entry_list):
                continue
            centre, rim = entry_list[index]
            if not (0 <= centre < len(points) and 0 <= rim < len(points)):
                continue
            delta = geometry.sub(points[rim], points[centre])
            if normal is not None:
                delta = geometry.sub(delta, geometry.scale(normal, geometry.dot(delta, normal)))
            if geometry.length(delta) > best:
                best = geometry.length(delta)
                axis_u = geometry.unit(delta)
    if axis_u is None and len(coords) >= 2:
        base = coords[0]
        far = max(coords, key=lambda point: geometry.length(geometry.sub(point, base)))
        if geometry.length(geometry.sub(far, base)) > 1e-12:
            axis_u = geometry.unit(geometry.sub(far, base))
    if axis_u is None:
        return _WORLD_AXES
    if normal is not None:
        projected = geometry.sub(axis_u, geometry.scale(normal, geometry.dot(axis_u, normal)))
        if geometry.length(projected) > 1e-9:
            axis_u = geometry.unit(projected)
    if normal is not None:
        axis_v = geometry.unit(geometry.cross(normal, axis_u))
    else:
        base = coords[0]
        best_off = 0.0
        across = None
        for point in coords:
            offset = geometry.sub(point, base)
            side = geometry.sub(offset, geometry.scale(axis_u, geometry.dot(offset, axis_u)))
            span = geometry.length(side)
            if span > best_off:
                best_off = span
                across = side
        if across is not None and best_off > 1e-9 * max(1.0, best):
            axis_v = geometry.unit(across)
        else:
            helper = min(
                _WORLD_AXES, key=lambda axis: abs(geometry.dot(axis, axis_u))
            )
            axis_v = geometry.unit(
                geometry.sub(helper, geometry.scale(axis_u, geometry.dot(helper, axis_u)))
            )
    if geometry.length(axis_v) < 1e-9:
        return _WORLD_AXES
    axis_w = geometry.unit(geometry.cross(axis_u, axis_v))
    if geometry.length(axis_w) < 1e-9:
        return _WORLD_AXES
    return (axis_u, axis_v, axis_w)


def group_scale_axes(obj, group_id, mode="group"):
    """Three unit directions for scaling one group."""
    text = str(mode).lower()
    if text in ("world", "global"):
        return _WORLD_AXES
    if text not in ("group", "local", "selection"):
        raise ValueError("Unknown scale axes: {}".format(mode))
    members = group_members(obj, group_id)
    if members is None:
        raise ValueError("Group {} does not exist.".format(group_id))
    return _members_scale_axes(obj, members, mode)


def _resolve_members_scale_axes(obj, members, axes):
    if isinstance(axes, str):
        return _members_scale_axes(obj, members, axes)
    try:
        basis = [geometry.unit(tuple(float(c) for c in axis)) for axis in axes]
    except (TypeError, ValueError):
        raise ValueError("The scale axes need three directions.")
    if len(basis) != 3 or any(geometry.length(axis) < 1e-9 for axis in basis):
        raise ValueError("The scale axes need three directions.")
    for first, second in ((0, 1), (0, 2), (1, 2)):
        if abs(geometry.dot(basis[first], basis[second])) > 1e-6:
            raise ValueError("The scale axes must be right angles to each other.")
    if geometry.dot(geometry.cross(basis[0], basis[1]), basis[2]) < 0.0:
        basis[2] = geometry.scale(basis[2], -1.0)
    return tuple(basis)


def _scale_factors(factors):
    if isinstance(factors, (int, float)):
        values = (float(factors),) * 3
    else:
        try:
            values = tuple(float(value) for value in factors)
        except (TypeError, ValueError):
            raise ValueError("Scale factors must be three numbers.")
        if len(values) == 1:
            values = values * 3
    if len(values) != 3 or not all(math.isfinite(value) for value in values):
        raise ValueError("Scale factors must be three numbers.")
    if any(value <= 0.0 for value in values):
        raise ValueError("Scale factors must be greater than zero.")
    return values


def _scale_anchor(anchor, default):
    if anchor is None:
        anchor = default
    try:
        values = tuple(float(c) for c in anchor)
    except (TypeError, ValueError):
        raise ValueError("The anchor point needs three coordinates.")
    if len(values) != 3 or not all(math.isfinite(c) for c in values):
        raise ValueError("The anchor point needs three coordinates.")
    return values


def _scale_point(point, anchor, axes, factors):
    offset = geometry.sub(point, anchor)
    moved = (0.0, 0.0, 0.0)
    for axis, factor in zip(axes, factors):
        amount = geometry.dot(offset, axis) * factor
        moved = geometry.add(moved, geometry.scale(axis, amount))
    return geometry.add(anchor, moved)


def _scale_vector(vector, axes, factors):
    moved = (0.0, 0.0, 0.0)
    for axis, factor in zip(axes, factors):
        amount = geometry.dot(vector, axis) * factor
        moved = geometry.add(moved, geometry.scale(axis, amount))
    return moved


def _linear_keeps_circle(first, second):
    size_first = geometry.length(first)
    size_second = geometry.length(second)
    size = max(size_first, size_second)
    if size <= 1e-12:
        return False
    return (
        abs(size_first - size_second) <= 1e-7 * size
        and abs(geometry.dot(first, second)) <= 1e-7 * size_first * size_second
    )


def _inverse_transpose_scale_vector(vector, axes, factors):
    """A scaled plane normal: the inverse transpose of the scale on *vector*."""
    moved = (0.0, 0.0, 0.0)
    for axis, factor in zip(axes, factors):
        amount = geometry.dot(vector, axis) / factor
        moved = geometry.add(moved, geometry.scale(axis, amount))
    return moved


class _HelixGeometryView:
    """The point and path lists ``_helix_geometry`` needs, without a sketch."""

    def __init__(
        self,
        points,
        segments_now,
        arcs_now,
        circles_now=(),
        circle_normals_now=(),
    ):
        self.Points = [tuple(float(c) for c in point) for point in points]
        self.Segments = [
            int(reference) for pair in segments_now for reference in pair
        ]
        self.Arcs = [
            int(reference) for triple in arcs_now for reference in triple
        ]
        self.Circles = [
            int(reference) for pair in circles_now for reference in pair
        ]
        self.CircleNormals = [
            [float(value) for value in normal]
            for normal in circle_normals_now
        ]


def _helix_row_index(constraints, segment_index):
    """Index of the ClockAngle row on *segment_index* in *constraints*, or None."""
    for index, constraint in enumerate(constraints):
        if not isinstance(constraint, dict) or constraint.get("type") != "ClockAngle":
            continue
        refs = list(constraint.get("refs") or ())
        if len(refs) != 1:
            continue
        try:
            if int(refs[0]) == int(segment_index):
                return index
        except (TypeError, ValueError):
            continue
    return None


def _plan_helix_scale(
    obj,
    selected_indices,
    old_points,
    new_points,
    segments_now,
    old_arcs,
    new_arcs,
    arc_map,
    axes,
    factors,
    circles_now=(),
    circle_normals_now=(),
    circle_map=None,
    measure_stats=False,
):
    """Plan the helix and spiral changes of a scale, without changing the sketch.

    *new_points* is a copy of the scaled point list; helper points may be moved
    in it so they stay square to the rebuilt mother path.  The function returns
    ``(points, entries, constraints, curves, changed, constraints_changed)``.
    ``curves`` maps each selected helix index to its rebuilt sampled curve.
    """
    all_helices = helices(obj)
    entries = [copy.deepcopy(entry) for entry in all_helices]
    constraints = [
        copy.deepcopy(row) if isinstance(row, dict) else row
        for row in constraints_of(obj)
    ]
    selected = []
    for raw in sorted(set(selected_indices or ())):
        try:
            index = int(raw)
        except (TypeError, ValueError):
            continue
        if 0 <= index < len(entries) and index not in selected:
            selected.append(index)
    selected_set = set(selected)
    curves = {}
    changed = False
    constraints_changed = False

    # Every helix path follows its arc indices when another selected arc turns
    # into an ellipse and leaves the arc list.
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            continue
        if str(entry.get("kind") or "path") != "path":
            continue
        new_path = []
        path_changed = False
        for item in entry.get("path") or []:
            try:
                item_kind = str(item[0])
                old_index = int(item[1])
                reverse = bool(item[2])
            except (IndexError, TypeError, ValueError):
                new_path = []
                break
            mapped = old_index
            if item_kind == "Arc":
                if old_index in arc_map:
                    mapped = arc_map[old_index]
                elif old_index >= len(new_arcs):
                    mapped = None
                if mapped is None or not 0 <= int(mapped) < len(new_arcs):
                    new_path = []
                    break
                mapped = int(mapped)
            elif item_kind == "Segment":
                if not 0 <= old_index < len(segments_now):
                    new_path = []
                    break
            elif item_kind == "Circle":
                if circle_map is not None:
                    if old_index not in circle_map or circle_map[old_index] is None:
                        new_path = []
                        break
                    mapped = circle_map[old_index]
                if not 0 <= mapped < len(circles_now):
                    new_path = []
                    break
                mapped = int(mapped)
            if mapped != old_index:
                path_changed = True
            new_path.append([item_kind, mapped, reverse])
        if path_changed and new_path:
            entry["path"] = new_path
            entries[index] = entry
            changed = True

    for index in selected:
        entry = entries[index]
        if not isinstance(entry, dict):
            continue
        kind = str(entry.get("kind") or "path")
        changed = True
        if kind == "path":
            path_refs = [
                [str(item[0]), int(item[1]), bool(item[2])]
                for item in entry.get("path") or []
                if len(item) >= 3
            ]
            path = helix.path_from_pieces(
                new_points,
                segments_now,
                new_arcs,
                path_refs,
                circles_now,
                circle_normals_now,
            )
            if path is None:
                entries[index] = entry
                continue
            sharp_seam = bool(getattr(path, "sharp_seam", False))
            if sharp_seam:
                entry["clock_frame"] = {
                    "normal": [float(c) for c in path.seam_tangent],
                    "reference": [float(c) for c in path.seam_normal],
                }
            else:
                entry.pop("clock_frame", None)
            for end in ("start", "end"):
                try:
                    helper_index = int(entry.get(end + "_point"))
                except (TypeError, ValueError):
                    continue
                mother_index = path.start_point if end == "start" else path.end_point
                if not (
                    0 <= helper_index < len(new_points)
                    and 0 <= mother_index < len(new_points)
                ):
                    continue
                if sharp_seam:
                    tangent = path.seam_tangent
                    reference_normal = path.seam_normal
                else:
                    tangent = (
                        path.start_tangent if end == "start" else path.end_tangent
                    )
                    reference_normal = None
                mother_position = new_points[mother_index]
                radial = geometry.sub(new_points[helper_index], mother_position)
                radial_length = geometry.length(radial)
                if radial_length <= helix.RADIUS_TOL:
                    new_points[helper_index] = mother_position
                    continue
                across = geometry.sub(
                    radial, geometry.scale(tangent, geometry.dot(radial, tangent))
                )
                if geometry.length(across) <= helix.RADIUS_TOL:
                    new_points[helper_index] = mother_position
                    continue
                direction = geometry.unit(across)
                new_points[helper_index] = geometry.add(
                    mother_position, geometry.scale(direction, radial_length)
                )
                entry[end + "_clock"] = helix.path_clock_angle(
                    direction, tangent, reference_normal
                )
            entries[index] = entry
        else:
            try:
                old_normal = geometry.unit(
                    tuple(float(c) for c in entry.get("normal") or (0.0, 0.0, 1.0))
                )
            except (TypeError, ValueError):
                old_normal = (0.0, 0.0, 1.0)
            if geometry.length(old_normal) < 1e-9:
                old_normal = (0.0, 0.0, 1.0)
            new_normal = geometry.unit(
                _inverse_transpose_scale_vector(old_normal, axes, factors)
            )
            if geometry.length(new_normal) < 1e-9:
                new_normal = old_normal
            try:
                old_reference = tuple(
                    float(c)
                    for c in (
                        entry.get("reference") or helix.plane_reference(old_normal)
                    )
                )
            except (TypeError, ValueError):
                old_reference = helix.plane_reference(old_normal)
            reference = _scale_vector(old_reference, axes, factors)
            reference = geometry.sub(
                reference, geometry.scale(new_normal, geometry.dot(reference, new_normal))
            )
            if geometry.length(reference) <= 1e-12:
                new_reference = helix.plane_reference(new_normal)
            else:
                new_reference = geometry.unit(reference)
            entry["normal"] = list(new_normal)
            entry["reference"] = list(new_reference)
            try:
                centre_index = int(entry.get("centre"))
            except (TypeError, ValueError):
                centre_index = None
            if centre_index is not None and 0 <= centre_index < len(new_points):
                centre_position = new_points[centre_index]
                for end in ("start", "end"):
                    try:
                        helper_index = int(entry.get(end + "_point"))
                    except (TypeError, ValueError):
                        continue
                    if not 0 <= helper_index < len(new_points):
                        continue
                    radial = geometry.sub(
                        new_points[helper_index], centre_position
                    )
                    radial = geometry.sub(
                        radial,
                        geometry.scale(new_normal, geometry.dot(radial, new_normal)),
                    )
                    if geometry.length(radial) <= helix.RADIUS_TOL:
                        new_points[helper_index] = centre_position
                        continue
                    new_points[helper_index] = geometry.add(
                        centre_position, radial
                    )
                    entry[end + "_clock"] = helix.plane_clock_angle(
                        radial, new_normal, new_reference
                    )
            entries[index] = entry

    view = _HelixGeometryView(
        new_points, segments_now, new_arcs, circles_now, circle_normals_now
    )
    for index in selected:
        entry = entries[index]
        if not isinstance(entry, dict):
            continue
        measured = _helix_geometry(view, entry, include_stats=measure_stats)
        if measured is None:
            continue
        entry["start_clock"] = float(measured["start_clock"])
        entry["end_clock"] = float(measured["end_clock"])
        entry["start_radius"] = float(measured["start_radius"])
        entry["end_radius"] = float(measured["end_radius"])
        if "turn_fraction" in measured:
            entry["turn_fraction"] = float(measured["turn_fraction"])
        if measure_stats and "effective_pitch" in measured:
            entry["pitch"] = float(measured["effective_pitch"])
        entries[index] = entry
        curves[index] = measured["points"]

    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            continue
        kind = str(entry.get("kind") or "path")
        if index not in selected_set and kind != "path":
            continue
        for end in ("start", "end"):
            try:
                line_index = int(entry.get(end + "_line"))
            except (TypeError, ValueError):
                continue
            if not 0 <= line_index < len(segments_now):
                continue
            row_index = _helix_row_index(constraints, line_index)
            if row_index is None:
                continue
            row = constraints[row_index]
            if index in selected_set:
                clock = float(entry.get(end + "_clock", row.get("value", 0.0)) or 0.0)
            else:
                clock = float(row.get("value", 0.0) or 0.0)
            try:
                replacement = _clock_row_for_helix(
                    entry, end, line_index, clock
                )
            except (IndexError, TypeError, ValueError):
                continue
            updated = copy.deepcopy(row)
            updated["value"] = clock
            for key in (
                "path_kind",
                "path_ref",
                "path_end",
                "path_sign",
                "normal",
                "reference",
            ):
                if key in replacement:
                    updated[key] = replacement[key]
                else:
                    updated.pop(key, None)
            if updated != row:
                constraints[row_index] = updated
                constraints_changed = True
    return (
        new_points,
        entries,
        constraints,
        curves,
        changed,
        constraints_changed,
    )


def _scale_info_from_members(obj, members, group_id=None):
    """What the Scale dialog needs to know about one selection of geometry."""
    point_ids, _curves = _members_geometry(obj, members)
    if _members_have_geometry(members):
        anchor = _members_scale_anchor(obj, members) or (0.0, 0.0, 0.0)
        try:
            axes = _members_scale_axes(obj, members, "group")
        except ValueError:
            axes = _WORLD_AXES
    else:
        anchor = (0.0, 0.0, 0.0)
        axes = _WORLD_AXES
    reason = _members_scale_problem(obj, members, point_ids, group_id)
    return {
        "group": int(group_id or 0),
        "groups": _members_touched_groups(obj, members),
        "ok": not reason,
        "reason": reason,
        "anchor": anchor,
        "axes": axes,
        "world_axes": _WORLD_AXES,
        "members": members,
    }


def group_scale_info(obj, group_id):
    """What the Scale dialog needs to know about one group."""
    try:
        group_id = int(group_id)
    except (TypeError, ValueError):
        return {
            "group": 0,
            "groups": [],
            "ok": False,
            "reason": "Select a group to scale.",
            "anchor": (0.0, 0.0, 0.0),
            "axes": _WORLD_AXES,
            "world_axes": _WORLD_AXES,
            "members": {},
        }
    members = group_members(obj, group_id)
    if members is None:
        return {
            "group": group_id,
            "groups": [],
            "ok": False,
            "reason": "Group {} does not exist.".format(group_id),
            "anchor": (0.0, 0.0, 0.0),
            "axes": _WORLD_AXES,
            "world_axes": _WORLD_AXES,
            "members": {},
        }
    return _scale_info_from_members(obj, members, group_id)


def selection_scale_info(
    obj, points=(), segments=(), arcs=(), circles=(), helices=(), bsplines=(), ellipses=()
):
    """What the Scale dialog needs to know about any selected geometry."""
    members = _selection_scale_members(
        obj, points, segments, arcs, circles, helices, bsplines, ellipses
    )
    if not _members_have_geometry(members):
        return {
            "group": 0,
            "groups": [],
            "ok": False,
            "reason": "Select geometry to scale.",
            "anchor": (0.0, 0.0, 0.0),
            "axes": _WORLD_AXES,
            "world_axes": _WORLD_AXES,
            "members": members,
        }
    single = _single_group_of_members(obj, members)
    return _scale_info_from_members(obj, members, single if single > 0 else None)


def _scale_preview_from_info(obj, info, anchor=None, factors=(1.0, 1.0, 1.0), axes="group"):
    if not info["ok"]:
        raise ValueError(info["reason"])
    anchor = _scale_anchor(anchor, info["anchor"])
    values = _scale_factors(factors)
    members = info["members"]
    basis = _resolve_members_scale_axes(obj, members, axes)
    point_ids, curves = _members_geometry(obj, members, include_helices=False)
    old_points = [tuple(float(c) for c in point) for point in obj.Points]
    sim_points = list(old_points)
    for index in point_ids:
        if 0 <= index < len(sim_points):
            sim_points[index] = _scale_point(
                old_points[index], anchor, basis, values
            )
    helix_indices = []
    for raw in members.get("helices") or ():
        try:
            index = int(raw)
        except (TypeError, ValueError):
            continue
        if 0 <= index < len(helices(obj)) and index not in helix_indices:
            helix_indices.append(index)
    helix_curves = {}
    if helix_indices:
        old_arcs = arcs(obj)
        identity = {index: index for index in range(len(old_arcs))}
        old_circles = circles(obj)
        old_normals = list(circle_normals(obj))
        circle_identity = {
            index: index for index in range(len(old_circles))
        }
        preview_normals = list(old_normals)
        protected_circles = set()
        for entry in helices(obj):
            if not isinstance(entry, dict) or str(entry.get("kind") or "path") != "path":
                continue
            for item in entry.get("path") or []:
                try:
                    if str(item[0]) == "Circle":
                        protected_circles.add(int(item[1]))
                except (IndexError, TypeError, ValueError):
                    continue
        for position in sorted(
            protected_circles & set(members.get("circles") or ())
        ):
            if not 0 <= position < len(old_circles):
                continue
            centre, rim = old_circles[position]
            if not (
                0 <= centre < len(old_points) and 0 <= rim < len(old_points)
            ):
                continue
            normal = (
                old_normals[position]
                if position < len(old_normals)
                else (0.0, 0.0, 1.0)
            )
            n_unit = geometry.unit(tuple(float(c) for c in normal))
            offset = geometry.sub(old_points[rim], old_points[centre])
            in_plane = geometry.sub(
                offset, geometry.scale(n_unit, geometry.dot(offset, n_unit))
            )
            if (
                geometry.length(n_unit) < 1e-9
                or geometry.length(in_plane) <= MIN_EDGE_LENGTH
            ):
                continue
            second = geometry.cross(n_unit, in_plane)
            moved_first = _scale_vector(in_plane, basis, values)
            moved_second = _scale_vector(second, basis, values)
            new_centre = _scale_point(old_points[centre], anchor, basis, values)
            sim_points[centre] = new_centre
            sim_points[rim] = geometry.add(new_centre, moved_first)
            new_normal = geometry.unit(
                geometry.cross(moved_first, moved_second)
            )
            if geometry.length(new_normal) < 1e-9:
                new_normal = n_unit
            preview_normals[position] = new_normal
        (
            sim_points,
            _entries,
            _constraints,
            helix_curves,
            _changed,
            _constraints_changed,
        ) = _plan_helix_scale(
            obj,
            helix_indices,
            old_points,
            sim_points,
            segments(obj),
            old_arcs,
            old_arcs,
            identity,
            basis,
            values,
            circles_now=old_circles,
            circle_normals_now=preview_normals,
            circle_map=circle_identity,
            measure_stats=False,
        )
    preview = []
    for index in point_ids:
        if 0 <= index < len(sim_points):
            preview.append([sim_points[index]])
    for curve in curves:
        preview.append(
            [
                _scale_point(tuple(float(c) for c in point), anchor, basis, values)
                for point in curve
            ]
        )
    for index in sorted(helix_indices):
        curve = helix_curves.get(index)
        if not curve:
            original = helix_curve_points(obj, index)
            if original:
                curve = [
                    _scale_point(
                        tuple(float(c) for c in point), anchor, basis, values
                    )
                    for point in original
                ]
        if curve:
            preview.append(
                [tuple(float(c) for c in point) for point in curve]
            )
    return preview


def scale_group_preview(obj, group_id, anchor=None, factors=(1.0, 1.0, 1.0), axes="group"):
    """Sampled polylines of a group after a scale, without changing the sketch."""
    return _scale_preview_from_info(
        obj, group_scale_info(obj, group_id), anchor, factors, axes
    )


def selection_scale_preview(
    obj,
    points=(),
    segments=(),
    arcs=(),
    circles=(),
    helices=(),
    bsplines=(),
    ellipses=(),
    anchor=None,
    factors=(1.0, 1.0, 1.0),
    axes="group",
):
    """Sampled points and curves of a selection after a scale, without changes."""
    info = selection_scale_info(
        obj, points, segments, arcs, circles, helices, bsplines, ellipses
    )
    return _scale_preview_from_info(obj, info, anchor, factors, axes)


def _scale_members_target(obj, info, anchor=None, factors=(1.0, 1.0, 1.0), axes="group"):
    """Scale the resolved members in *info* and return a small summary."""
    if not info["ok"]:
        raise ValueError(info["reason"])
    group_id = int(info.get("group") or 0)
    anchor = _scale_anchor(anchor, info["anchor"])
    values = _scale_factors(factors)
    basis = _resolve_members_scale_axes(obj, info["members"], axes)
    members = info["members"]
    point_ids, _curves = _members_geometry(obj, members)
    old_points = [tuple(float(c) for c in point) for point in obj.Points]
    current = list(old_points)
    for index in point_ids:
        if 0 <= index < len(current):
            current[index] = _scale_point(old_points[index], anchor, basis, values)

    point_flags = construction(obj, "Point")
    point_groups = group_membership(obj, "Point")
    while len(point_flags) < len(current):
        point_flags.append(False)
    while len(point_groups) < len(current):
        point_groups.append(0)
    extra_points = []

    def add_extra(position, flag, group):
        index = len(current) + len(extra_points)
        extra_points.append(
            (tuple(float(c) for c in position), bool(flag), int(group))
        )
        return index

    new_ellipse_entries = ellipses(obj)
    new_ellipse_flags = construction(obj, "Ellipse")
    new_ellipse_groups = group_membership(obj, "Ellipse")
    converted = 0
    orphan_points = []

    old_circles = circles(obj)
    old_normals = circle_normals(obj)
    old_circle_flags = construction(obj, "Circle")
    old_circle_groups = group_membership(obj, "Circle")
    group_circles = set(members.get("circles") or ())
    protected_circles = set()
    for entry in helices(obj):
        if not isinstance(entry, dict) or str(entry.get("kind") or "path") != "path":
            continue
        for item in entry.get("path") or []:
            try:
                if str(item[0]) == "Circle":
                    protected_circles.add(int(item[1]))
            except (IndexError, TypeError, ValueError):
                continue
    kept_circles = []
    kept_normals = []
    kept_circle_flags = []
    kept_circle_groups = []
    circle_map = {}
    for position, (centre, rim) in enumerate(old_circles):
        flag = old_circle_flags[position] if position < len(old_circle_flags) else False
        group = old_circle_groups[position] if position < len(old_circle_groups) else 0
        normal = old_normals[position] if position < len(old_normals) else (0.0, 0.0, 1.0)
        if position not in group_circles or not (0 <= centre < len(old_points) and 0 <= rim < len(old_points)):
            circle_map[position] = len(kept_circles)
            kept_circles.append((centre, rim))
            kept_normals.append(normal)
            kept_circle_flags.append(flag)
            kept_circle_groups.append(group)
            continue
        n_unit = geometry.unit(tuple(float(c) for c in normal))
        offset = geometry.sub(old_points[rim], old_points[centre])
        in_plane = geometry.sub(offset, geometry.scale(n_unit, geometry.dot(offset, n_unit)))
        if geometry.length(n_unit) < 1e-9 or geometry.length(in_plane) <= MIN_EDGE_LENGTH:
            circle_map[position] = len(kept_circles)
            kept_circles.append((centre, rim))
            kept_normals.append(normal)
            kept_circle_flags.append(flag)
            kept_circle_groups.append(group)
            continue
        second = geometry.cross(n_unit, in_plane)
        moved_first = _scale_vector(in_plane, basis, values)
        moved_second = _scale_vector(second, basis, values)
        new_centre = _scale_point(old_points[centre], anchor, basis, values)
        current[rim] = geometry.add(new_centre, moved_first)
        if (
            _linear_keeps_circle(moved_first, moved_second)
            or position in protected_circles
        ):
            new_normal = geometry.unit(geometry.cross(moved_first, moved_second))
            if geometry.length(new_normal) < 1e-9:
                new_normal = n_unit
            circle_map[position] = len(kept_circles)
            kept_circles.append((centre, rim))
            kept_normals.append(new_normal)
            kept_circle_flags.append(flag)
            kept_circle_groups.append(group)
        else:
            circle_map[position] = None
            minor_index = add_extra(
                geometry.add(new_centre, moved_second), flag, int(group)
            )
            new_ellipse_entries.append(
                {
                    "center": centre,
                    "major": rim,
                    "minor": minor_index,
                    "start": 0.0,
                    "end": 2.0 * math.pi,
                    "closed": True,
                }
            )
            new_ellipse_flags.append(bool(flag))
            new_ellipse_groups.append(int(group))
            converted += 1

    old_arcs = arcs(obj)
    old_arc_flags = construction(obj, "Arc")
    old_arc_groups = group_membership(obj, "Arc")
    group_arcs = set(members.get("arcs") or ())
    protected_arcs = set()
    for entry in helices(obj):
        if not isinstance(entry, dict) or str(entry.get("kind") or "path") != "path":
            continue
        for item in entry.get("path") or []:
            try:
                if str(item[0]) == "Arc":
                    protected_arcs.add(int(item[1]))
            except (IndexError, TypeError, ValueError):
                continue
    kept_arcs = []
    kept_arc_flags = []
    kept_arc_groups = []
    arc_map = {}

    def keep_arc(triple, flag, group):
        arc_map[position] = len(kept_arcs)
        kept_arcs.append(triple)
        kept_arc_flags.append(flag)
        kept_arc_groups.append(group)

    for position, triple in enumerate(old_arcs):
        flag = old_arc_flags[position] if position < len(old_arc_flags) else False
        group = old_arc_groups[position] if position < len(old_arc_groups) else 0
        if (
            position in protected_arcs
            or position not in group_arcs
            or any(not 0 <= ref < len(old_points) for ref in triple)
        ):
            keep_arc(triple, flag, group)
            continue
        first, middle, last = (old_points[ref] for ref in triple)
        circle = geometry.circle_through(first, middle, last)
        if circle is None:
            keep_arc(triple, flag, group)
            continue
        centre_point, _radius = circle
        normal = geometry.arc_normal(first, middle, last)
        if normal is None:
            keep_arc(triple, flag, group)
            continue
        u0 = geometry.sub(first, centre_point)
        v0 = geometry.cross(normal, u0)
        moved_first = _scale_vector(u0, basis, values)
        moved_second = _scale_vector(v0, basis, values)
        if _linear_keeps_circle(moved_first, moved_second):
            keep_arc(triple, flag, group)
            continue
        unit_u = geometry.unit(u0)
        unit_v = geometry.unit(v0)
        if geometry.length(unit_u) < 1e-9 or geometry.length(unit_v) < 1e-9:
            keep_arc(triple, flag, group)
            continue

        def turn(point):
            offset = geometry.sub(point, centre_point)
            return math.atan2(
                geometry.dot(offset, unit_v), geometry.dot(offset, unit_u)
            )

        sweep = math.remainder(turn(last), 2.0 * math.pi)
        middle_at = math.remainder(turn(middle), 2.0 * math.pi)
        if sweep > 0.0:
            if not 0.0 < middle_at < sweep:
                sweep -= 2.0 * math.pi
        elif not sweep < middle_at < 0.0:
            sweep += 2.0 * math.pi
        new_centre = _scale_point(centre_point, anchor, basis, values)
        current[triple[0]] = geometry.add(new_centre, moved_first)
        centre_index = add_extra(new_centre, flag, int(group))
        minor_index = add_extra(
            geometry.add(new_centre, moved_second), flag, int(group)
        )
        new_ellipse_entries.append(
            {
                "center": centre_index,
                "major": triple[0],
                "minor": minor_index,
                "start": 0.0,
                "end": sweep,
                "closed": False,
            }
        )
        new_ellipse_flags.append(bool(flag))
        new_ellipse_groups.append(int(group))
        orphan_points.extend((triple[1], triple[2]))
        arc_map[position] = None
        converted += 1

    final_points = list(current)
    for position, flag, group in extra_points:
        final_points.append(position)
        point_flags.append(bool(flag))
        point_groups.append(int(group))
    selected_helix_indices = []
    for raw in members.get("helices") or ():
        try:
            index = int(raw)
        except (TypeError, ValueError):
            continue
        if 0 <= index < len(helices(obj)) and index not in selected_helix_indices:
            selected_helix_indices.append(index)
    helix_entries = []
    helix_constraints = []
    helix_entries_changed = False
    helix_constraints_changed = False
    if helices(obj):
        (
            final_points,
            helix_entries,
            helix_constraints,
            _helix_curves,
            helix_entries_changed,
            helix_constraints_changed,
        ) = _plan_helix_scale(
            obj,
            selected_helix_indices,
            old_points,
            final_points,
            segments(obj),
            old_arcs,
            kept_arcs,
            arc_map,
            basis,
            values,
            circles_now=kept_circles,
            circle_normals_now=kept_normals,
            circle_map=circle_map,
            measure_stats=True,
        )
    obj.Points = [App.Vector(*point) for point in final_points]
    _write_construction(obj, "Point", point_flags)
    _write_group_membership(obj, "Point", point_groups)
    _set_circles(
        obj,
        kept_circles,
        kept_normals,
        kept_circle_flags,
        kept_circle_groups,
    )
    _set_arcs(obj, kept_arcs, kept_arc_flags, kept_arc_groups)
    _set_ellipses(
        obj,
        new_ellipse_entries,
        new_ellipse_flags,
        new_ellipse_groups,
    )
    if helix_entries_changed:
        _set_helices(obj, helix_entries)
    if helix_constraints_changed:
        _set_constraints(obj, helix_constraints)
    if orphan_points:
        _drop_orphaned_points(obj, orphan_points)
    solve(obj, recompute=False)
    return {
        "group": group_id,
        "groups": list(info.get("groups") or ()),
        "anchor": anchor,
        "factors": values,
        "axes": basis,
        "ellipses": converted,
        "helices": len(selected_helix_indices),
    }


def scale_group(obj, group_id, anchor=None, factors=(1.0, 1.0, 1.0), axes="group"):
    """Scale one rigid group about *anchor* and return a small summary.

    Uniform scaling uses one factor or three equal factors.  Non-uniform
    factors can be along the group's own axes, the world axes, or three given
    right-angled unit directions.  Circles and arcs whose plane is stretched
    unevenly become real ellipses or elliptical arcs.  The whole change stays
    one undo step in the caller.  Groups with user constraints or locked
    geometry are refused before anything moves.
    """
    return _scale_members_target(
        obj, group_scale_info(obj, group_id), anchor, factors, axes
    )


def scale_selection(
    obj,
    points=(),
    segments=(),
    arcs=(),
    circles=(),
    helices=(),
    bsplines=(),
    ellipses=(),
    anchor=None,
    factors=(1.0, 1.0, 1.0),
    axes="group",
):
    """Scale any selected geometry about *anchor* and return a small summary.

    The selection can hold ungrouped geometry, geometry in one or more rigid
    groups, or a mix.  Every group a selected element touches is scaled whole,
    so a rigid group keeps its shape.  The same factor, axis, constraint and
    lock rules as :func:`scale_group` apply to the selected geometry.
    """
    info = selection_scale_info(
        obj, points, segments, arcs, circles, helices, bsplines, ellipses
    )
    return _scale_members_target(obj, info, anchor, factors, axes)


# -- 3D Trimex ------------------------------------------------------------------

_trimex_segments = segments
_trimex_arcs = arcs
_trimex_bsplines = bsplines

_TRIMEX_LABELS = {
    "Segment": "line",
    "Arc": "arc",
    "BSpline": "B-spline",
}


def _trimex_indices(values):
    """Unique integer indices from a selection list."""
    result = []
    for raw in values or ():
        try:
            index = int(raw)
        except (TypeError, ValueError):
            continue
        if index not in result:
            result.append(index)
    return result


def _trimex_amount(amount):
    """Check a Trimex amount: positive extends, negative trims."""
    try:
        value = float(amount)
    except (TypeError, ValueError):
        raise ValueError("Enter a number for the 3D Trimex amount.")
    if not math.isfinite(value):
        raise ValueError("Enter a finite 3D Trimex amount.")
    if abs(value) <= 1e-12:
        raise ValueError(
            "Enter a positive amount to extend or a negative amount to trim."
        )
    return value


def _trimex_constraints_touch(obj, point_ids, kind, index):
    """Whether any constraint row touches the selected geometry."""
    point_ref_types = {
        "Coincident", "Distance", "Lock", "AlignX", "AlignY", "AlignZ",
        "Symmetric", "SymmetricAxis", "SymmetricLine", "OnPlane",
        "AngleAxis", "NormalAngleAxis",
    }
    segment_ref_types = {
        "Parallel", "Perpendicular", "Collinear", "Angle", "ClockAngle",
    }
    arc_ref_types = {"Radius", "Diameter", "EqualRadius", "ArcMid"}
    member_sets = {
        "Point": set(point_ids),
        "Segment": set(),
        "Arc": set(),
        "Circle": set(),
        "Ellipse": set(),
        "Helix": set(),
        "BSpline": set(),
    }
    member_sets[kind] = {int(index)}

    def touches(constraint):
        if not isinstance(constraint, dict):
            return False
        row_kind = str(constraint.get("type") or "")
        if row_kind == "RigidGroup":
            return False
        refs = list(constraint.get("refs") or ())
        kinds = list(constraint.get("kinds") or ())
        if len(kinds) != len(refs):
            if row_kind in point_ref_types:
                default = "Point"
            elif row_kind in segment_ref_types:
                default = "Segment"
            elif row_kind in arc_ref_types:
                default = "Arc"
            else:
                default = None
            kinds = [default] * len(refs)
        for ref, ref_kind in zip(refs, kinds):
            try:
                number = int(ref)
            except (TypeError, ValueError):
                continue
            if number in member_sets["Point"]:
                return True
            if ref_kind:
                if number in member_sets.get(str(ref_kind), ()):
                    return True
            elif number == int(index):
                return True
        line = constraint.get("line")
        if line is not None:
            try:
                if kind == "Segment" and int(line) == int(index):
                    return True
            except (TypeError, ValueError):
                pass
        return False

    return any(touches(constraint) for constraint in constraints_of(obj))


def _trimex_info_result(reason="", **values):
    info = {
        "ok": not reason,
        "reason": reason,
        "kind": None,
        "index": None,
        "point": None,
        "endpoint": None,
        "label": "",
    }
    info.update(values)
    return info


def _trimex_endpoint_candidates(obj, point_ids):
    """Open line, arc or B-spline ends named by the selected points.

    The selected points may be just the end point, or an end point together
    with control points of the same element (for example when a click on a
    dense B-spline curve picks one of its poles first).
    """
    points = [tuple(float(c) for c in p) for p in obj.Points]
    selected = set()
    for raw in point_ids or ():
        try:
            number = int(raw)
        except (TypeError, ValueError):
            continue
        if 0 <= number < len(points):
            selected.add(number)
    if not selected:
        return []
    candidates = []

    def add_candidate(kind, index, control, ends):
        if not selected.issubset(set(control)):
            return
        chosen = [point for point in ends if point in selected]
        if len(chosen) != 1:
            return
        endpoint = "start" if chosen[0] == ends[0] else "end"
        candidates.append((kind, index, chosen[0], endpoint))

    for index, pair in enumerate(_trimex_segments(obj)):
        if len(pair) != 2 or any(not 0 <= p < len(points) for p in pair):
            continue
        start, end = pair
        if start == end:
            continue
        add_candidate("Segment", index, [start, end], [start, end])
    for index, triple in enumerate(_trimex_arcs(obj)):
        if len(triple) != 3 or any(not 0 <= p < len(points) for p in triple):
            continue
        start, middle, end = triple
        if start == middle or middle == end or start == end:
            continue
        add_candidate("Arc", index, [start, middle, end], [start, end])
    for index in range(len(_trimex_bsplines(obj))):
        poles = bspline_poles(obj, index)
        if len(poles) < 2 or poles[0] == poles[-1]:
            continue
        if not selected.issubset(set(poles)):
            continue
        chosen = [pole for pole in (poles[0], poles[-1]) if pole in selected]
        if len(chosen) != 1:
            continue
        profile = _bspline_profile_of_object(obj, index)
        curve = _bspline_curve_from_profile(profile)
        if profile is None or curve is None:
            continue
        try:
            first = float(curve.FirstParameter)
            last = float(curve.LastParameter)
            start_point = tuple(float(c) for c in curve.value(first))
            end_point = tuple(float(c) for c in curve.value(last))
            closed = (
                bool(profile.get("periodic"))
                or geometry.length(geometry.sub(start_point, end_point))
                <= MIN_EDGE_LENGTH
            )
        except Exception:
            continue
        if closed:
            continue
        endpoint = "start" if chosen[0] == poles[0] else "end"
        curve_point = start_point if endpoint == "start" else end_point
        if geometry.length(geometry.sub(points[chosen[0]], curve_point)) > 1e-4:
            continue
        candidates.append(("BSpline", index, chosen[0], endpoint))
    return candidates


def trimex_info(
    obj,
    points=(),
    segments=(),
    arcs=(),
    bsplines=(),
    circles=(),
    helices=(),
    ellipses=(),
):
    """Resolve a 3D Trimex selection: one line, arc or B-spline and one end point."""
    point_ids = _trimex_indices(points)
    segment_ids = [
        index for index in _trimex_indices(segments)
        if 0 <= index < len(_trimex_segments(obj))
    ]
    arc_ids = [
        index for index in _trimex_indices(arcs)
        if 0 <= index < len(_trimex_arcs(obj))
    ]
    bspline_ids = [
        index for index in _trimex_indices(bsplines)
        if 0 <= index < len(_trimex_bsplines(obj))
    ]
    extra = bool(
        _trimex_indices(circles)
        or _trimex_indices(helices)
        or _trimex_indices(ellipses)
    )
    total = len(segment_ids) + len(arc_ids) + len(bspline_ids) + (1 if extra else 0)
    if total == 0 and point_ids:
        # The endpoint alone is enough when it belongs to one open element,
        # even if other selected points are that element's control points.
        # This is the usual result of a click near the end of a short line or
        # a closed-up curve, where picking prefers points over the curve.
        candidates = _trimex_endpoint_candidates(obj, point_ids)
        if not candidates:
            if len(point_ids) == 1:
                return _trimex_info_result(
                    "The selected point is not an end point of an open line, "
                    "arc or B-spline."
                )
            return _trimex_info_result(
                "Select only one end point of the line, arc or B-spline."
            )
        if len(candidates) > 1:
            return _trimex_info_result(
                "The selected point is an end point of more than one element. "
                "Select the line, arc or B-spline too."
            )
        kind, index, endpoint_point, _endpoint = candidates[0]
        point_ids = [endpoint_point]
        if kind == "Segment":
            segment_ids = [index]
        elif kind == "Arc":
            arc_ids = [index]
        else:
            bspline_ids = [index]
        total = 1
    if total != 1 or not point_ids:
        return _trimex_info_result(
            "Select one line, arc or B-spline and one of its end points."
        )
    if len(point_ids) != 1:
        if len(point_ids) > 1 and total == 1 and not extra:
            # An explicit element can be selected together with some of its
            # own control points; narrow those points to its one open end.
            if segment_ids:
                wanted_kind, wanted_index = "Segment", segment_ids[0]
            elif arc_ids:
                wanted_kind, wanted_index = "Arc", arc_ids[0]
            else:
                wanted_kind, wanted_index = "BSpline", bspline_ids[0]
            matches = [
                candidate
                for candidate in _trimex_endpoint_candidates(obj, point_ids)
                if candidate[0] == wanted_kind and candidate[1] == wanted_index
            ]
            if len(matches) == 1:
                point_ids = [matches[0][2]]
        if len(point_ids) != 1:
            return _trimex_info_result(
                "Select only one end point of the line, arc or B-spline."
            )
    if extra:
        return _trimex_info_result(
            "Select one line, arc or B-spline and one of its end points."
        )
    point_id = point_ids[0]
    if not 0 <= point_id < len(obj.Points):
        return _trimex_info_result(
            "Select one line, arc or B-spline and one of its end points."
        )
    all_points = [tuple(float(c) for c in p) for p in obj.Points]

    if segment_ids:
        index = segment_ids[0]
        pair = _trimex_segments(obj)[index]
        if len(pair) != 2 or any(not 0 <= p < len(all_points) for p in pair):
            return _trimex_info_result("The selected line is not valid.")
        start, end = pair
        if start == end:
            return _trimex_info_result("The selected line has no length.")
        if point_id == start:
            endpoint = "start"
        elif point_id == end:
            endpoint = "end"
        else:
            return _trimex_info_result(
                "The selected point is not an end point of the selected line."
            )
        kind = "Segment"
        control = [start, end]
    elif arc_ids:
        index = arc_ids[0]
        triple = _trimex_arcs(obj)[index]
        if len(triple) != 3 or any(not 0 <= p < len(all_points) for p in triple):
            return _trimex_info_result("The selected arc is not valid.")
        start, middle, end = triple
        if start == middle or middle == end or start == end:
            return _trimex_info_result("The selected arc is not valid.")
        if point_id == start:
            endpoint = "start"
        elif point_id == end:
            endpoint = "end"
        elif point_id == middle:
            return _trimex_info_result(
                "The selected point is the middle of the arc. Select an end point."
            )
        else:
            return _trimex_info_result(
                "The selected point is not an end point of the selected arc."
            )
        kind = "Arc"
        control = [start, middle, end]
    else:
        index = bspline_ids[0]
        poles = bspline_poles(obj, index)
        if len(poles) < 2:
            return _trimex_info_result("The selected B-spline is not valid.")
        if poles[0] == poles[-1]:
            return _trimex_info_result(
                "A closed B-spline has no open end to extend or trim."
            )
        if point_id == poles[0]:
            endpoint = "start"
        elif point_id == poles[-1]:
            endpoint = "end"
        else:
            return _trimex_info_result(
                "The selected point is not an end point of the selected B-spline."
            )
        profile = _bspline_profile_of_object(obj, index)
        curve = _bspline_curve_from_profile(profile)
        if profile is None or curve is None:
            return _trimex_info_result("The selected B-spline is not valid.")
        try:
            first = float(curve.FirstParameter)
            last = float(curve.LastParameter)
            start_point = tuple(float(c) for c in curve.value(first))
            end_point = tuple(float(c) for c in curve.value(last))
            closed = (
                bool(profile.get("periodic"))
                or geometry.length(geometry.sub(start_point, end_point)) <= MIN_EDGE_LENGTH
            )
        except Exception:
            return _trimex_info_result("The selected B-spline is not valid.")
        if closed:
            return _trimex_info_result(
                "A closed B-spline has no open end to extend or trim."
            )
        curve_point = start_point if endpoint == "start" else end_point
        if geometry.length(geometry.sub(all_points[point_id], curve_point)) > 1e-4:
            return _trimex_info_result(
                "The selected point is not an end point of the selected B-spline."
            )
        kind = "BSpline"
        control = list(poles)

    if group_of_element(obj, kind, index) or any(
        group_of_element(obj, "Point", point) for point in control
    ):
        return _trimex_info_result(
            "Ungroup the selected geometry before using 3D Trimex."
        )
    if point_id in locked_points(obj):
        return _trimex_info_result(
            "The selected end point is locked. Remove its Lock constraint before "
            "using 3D Trimex."
        )
    if _trimex_constraints_touch(obj, control, kind, index):
        return _trimex_info_result(
            "The selected geometry has constraints. Remove them before using 3D "
            "Trimex."
        )
    return _trimex_info_result(
        kind=kind,
        index=index,
        point=point_id,
        endpoint=endpoint,
        label=_TRIMEX_LABELS[kind],
    )


def _trimex_write_points(obj, updates):
    """Move validated points directly, rejecting stale indices before writing."""
    points = list(obj.Points)
    resolved = []
    for raw_index, position in updates.items():
        try:
            index = int(raw_index)
        except (TypeError, ValueError):
            raise ValueError(
                "The selected geometry changed. Close 3D Trimex and select it again."
            )
        if not 0 <= index < len(points):
            raise ValueError(
                "The selected geometry changed. Close 3D Trimex and select it again."
            )
        resolved.append((index, App.Vector(*(float(c) for c in position))))
    for index, vector in resolved:
        points[index] = vector
    obj.Points = points


def _trimex_segment_result(obj, info, amount):
    pair = segments(obj)[info["index"]]
    start, end = pair
    if len(pair) != 2 or start == end:
        raise ValueError("The selected line is not valid.")
    points = [tuple(float(c) for c in p) for p in obj.Points]
    if info["endpoint"] == "start":
        endpoint_point, other_point = points[start], points[end]
        edge = geometry.unit(geometry.sub(endpoint_point, other_point))
    else:
        endpoint_point, other_point = points[end], points[start]
        edge = geometry.unit(geometry.sub(endpoint_point, other_point))
    old_length = geometry.length(geometry.sub(endpoint_point, other_point))
    if old_length <= MIN_EDGE_LENGTH or geometry.length(edge) < 1e-9:
        raise ValueError("The selected line is not valid.")
    new_length = old_length + amount
    if new_length <= MIN_EDGE_LENGTH:
        raise ValueError("The trim is too large for the line.")
    new_endpoint = geometry.add(
        other_point, geometry.scale(edge, new_length)
    )
    if info["endpoint"] == "start":
        preview = [new_endpoint, other_point]
    else:
        preview = [other_point, new_endpoint]
    return {
        "kind": "Segment",
        "index": info["index"],
        "point": info["point"],
        "preview": preview,
        "updates": {info["point"]: new_endpoint},
        "length_before": old_length,
        "length_after": new_length,
    }


def _trimex_arc_result(obj, info, amount):
    start_index, middle_index, end_index = arcs(obj)[info["index"]]
    points = [tuple(float(c) for c in p) for p in obj.Points]
    start, middle, end = (
        points[start_index],
        points[middle_index],
        points[end_index],
    )
    circle = geometry.circle_through(start, middle, end)
    normal = geometry.arc_normal(start, middle, end)
    if circle is None or normal is None:
        raise ValueError("The selected arc is not valid.")
    centre, radius = circle
    if radius <= MIN_EDGE_LENGTH:
        raise ValueError("The selected arc is not valid.")
    normal = geometry.unit(normal)
    start_vector = geometry.unit(geometry.sub(start, centre))
    if geometry.length(start_vector) < 1e-9:
        raise ValueError("The selected arc is not valid.")
    across = geometry.unit(geometry.cross(normal, start_vector))

    def turn(point):
        offset = geometry.sub(point, centre)
        return math.atan2(
            geometry.dot(offset, across), geometry.dot(offset, start_vector)
        )

    sweep = math.remainder(turn(end), 2.0 * math.pi)
    middle_at = math.remainder(turn(middle), 2.0 * math.pi)
    if sweep > 0.0:
        if not 0.0 < middle_at < sweep:
            sweep -= 2.0 * math.pi
    elif not sweep < middle_at < 0.0:
        sweep += 2.0 * math.pi
    if abs(sweep) <= 1e-12:
        raise ValueError("The selected arc is not valid.")
    old_length = abs(sweep) * radius
    new_length = old_length + amount
    if new_length <= MIN_EDGE_LENGTH:
        raise ValueError("The trim is too large for the arc.")
    new_sweep_abs = new_length / radius
    if new_sweep_abs >= 2.0 * math.pi - 1e-6:
        raise ValueError("The extension is too long for the arc.")
    sign = 1.0 if sweep > 0.0 else -1.0
    new_sweep = sign * new_sweep_abs

    def at(angle):
        return geometry.add(
            centre,
            geometry.add(
                geometry.scale(start_vector, radius * math.cos(angle)),
                geometry.scale(across, radius * math.sin(angle)),
            ),
        )

    if info["endpoint"] == "end":
        start_angle = 0.0
        end_angle = new_sweep
        inside = (
            0.0 < middle_at < new_sweep
            if sign > 0.0
            else new_sweep < middle_at < 0.0
        )
        if amount < 0.0 and not inside:
            new_middle = at(new_sweep / 2.0)
            middle_moved = True
        else:
            new_middle = middle
            middle_moved = False
        new_start = start
        new_end = at(end_angle)
    else:
        start_angle = sweep - new_sweep
        end_angle = sweep
        low, high = sorted((start_angle, sweep))
        if amount < 0.0 and not low < middle_at < high:
            new_middle = at((start_angle + sweep) / 2.0)
            middle_moved = True
        else:
            new_middle = middle
            middle_moved = False
        new_start = at(start_angle)
        new_end = end

    steps = max(2, int(math.ceil(abs(new_sweep) / (math.pi / 90.0))))
    preview = [
        at(start_angle + new_sweep * step / steps)
        for step in range(steps + 1)
    ]
    updates = {
        (end_index if info["endpoint"] == "end" else start_index): (
            new_end if info["endpoint"] == "end" else new_start
        )
    }
    if middle_moved:
        updates[middle_index] = new_middle
    return {
        "kind": "Arc",
        "index": info["index"],
        "point": info["point"],
        "preview": preview,
        "updates": updates,
        "length_before": old_length,
        "length_after": new_length,
    }


def _bspline_profile_from_curve(curve):
    """Stored B-spline definition for a working ``Part.BSplineCurve``."""
    try:
        poles = [tuple(float(c) for c in pole) for pole in curve.getPoles()]
        weights = [float(weight) for weight in curve.getWeights()]
        knots = [float(knot) for knot in curve.getKnots()]
        multiplicities = [int(value) for value in curve.getMultiplicities()]
        degree = int(curve.Degree)
        periodic = bool(curve.isPeriodic())
    except Exception:
        return None
    if (
        len(poles) < 2
        or degree < 1
        or not knots
        or len(knots) != len(multiplicities)
        or len(weights) != len(poles)
    ):
        return None
    return {
        "poles": poles,
        "degree": degree,
        "knots": knots,
        "multiplicities": multiplicities,
        "weights": weights,
        "periodic": periodic,
    }


def _trimex_curve_points(curve):
    """Sampled polyline along a working B-spline curve."""
    try:
        first = float(curve.FirstParameter)
        last = float(curve.LastParameter)
        steps = max(24, min(240, 16 * max(2, int(curve.NbPoles))))
        return [
            tuple(
                float(c)
                for c in curve.value(first + (last - first) * step / steps)
            )
            for step in range(steps + 1)
        ]
    except Exception:
        return []


def _trimex_bspline_plan(obj, info, amount):
    """Plan a B-spline extension or trim without changing the sketch."""
    index = info["index"]
    point_id = info["point"]
    endpoint = info["endpoint"]
    entries = bsplines(obj)
    if not 0 <= index < len(entries):
        raise ValueError("The selected B-spline is not valid.")
    entry = copy.deepcopy(entries[index])
    profile = _bspline_profile(obj.Points, entry)
    curve = _bspline_curve_from_profile(profile)
    poles = bspline_poles(obj, index)
    if profile is None or curve is None or len(poles) < 2:
        raise ValueError("The selected B-spline is not valid.")
    if point_id not in (poles[0], poles[-1]):
        raise ValueError(
            "The selected point is not an end point of the selected B-spline."
        )
    try:
        first = float(curve.FirstParameter)
        last = float(curve.LastParameter)
        start_point = tuple(float(c) for c in curve.value(first))
        end_point = tuple(float(c) for c in curve.value(last))
        if geometry.length(geometry.sub(start_point, end_point)) <= MIN_EDGE_LENGTH:
            raise ValueError(
                "A closed B-spline has no open end to extend or trim."
            )
        parameter = first if endpoint == "start" else last
        curve_point = start_point if endpoint == "start" else end_point
        selected_point = tuple(float(c) for c in obj.Points[point_id])
        if geometry.length(geometry.sub(selected_point, curve_point)) > 1e-4:
            raise ValueError(
                "The selected point is not an end point of the selected B-spline."
            )
        tangent_result = curve.tangent(parameter)
        tangent_raw = (
            tangent_result[0]
            if isinstance(tangent_result, (tuple, list))
            else tangent_result
        )
        tangent = geometry.unit(tuple(float(c) for c in tangent_raw))
        if geometry.length(tangent) < 1e-9:
            raise ValueError("The selected B-spline has no tangent at that end.")
        old_length = float(curve.length())
        new_length = old_length + amount
        if new_length <= MIN_EDGE_LENGTH:
            raise ValueError("The trim is too large for the B-spline.")
        far_point = None
        if amount > 0.0:
            outward = (
                tangent if endpoint == "end" else geometry.scale(tangent, -1.0)
            )
            far_point = geometry.add(
                curve_point, geometry.scale(outward, amount)
            )
            line_poles = (
                [curve_point, far_point]
                if endpoint == "end"
                else [far_point, curve_point]
            )
            line = Part.BSplineCurve()
            line.buildFromPoles(
                [App.Vector(*pole) for pole in line_poles], False, 1
            )
            if endpoint == "end":
                working = curve.copy()
                working.join(line)
            else:
                working = line.copy()
                working.join(curve.copy())
        else:
            trim = abs(amount)
            if endpoint == "end":
                cut = curve.parameterAtDistance(old_length - trim, first)
                working = curve.copy()
                working.segment(first, cut)
            else:
                cut = curve.parameterAtDistance(trim, first)
                working = curve.copy()
                working.segment(cut, last)
        result_length = float(working.length())
        if result_length <= MIN_EDGE_LENGTH:
            raise ValueError("The trim is too large for the B-spline.")
        tolerance = max(1e-4, 1e-4 * max(1.0, new_length))
        if abs(result_length - new_length) > tolerance:
            raise ValueError("The B-spline could not be extended or trimmed.")
        if far_point is not None:
            end_parameter = (
                working.FirstParameter
                if endpoint == "start"
                else working.LastParameter
            )
            result_end = tuple(float(c) for c in working.value(end_parameter))
            if geometry.length(geometry.sub(result_end, far_point)) > tolerance:
                raise ValueError("The B-spline could not be extended.")
        result_profile = _bspline_profile_from_curve(working)
        if (
            result_profile is None
            or _bspline_shape_from_profile(result_profile) is None
        ):
            raise ValueError("The B-spline could not be extended or trimmed.")
    except ValueError:
        raise
    except Exception:
        raise ValueError("The B-spline could not be extended or trimmed.")
    old_poles = poles
    old_coords = [tuple(float(c) for c in obj.Points[p]) for p in old_poles]
    result_poles = result_profile["poles"]
    special_old = old_poles[0] if endpoint == "start" else old_poles[-1]
    special_slot = 0 if endpoint == "start" else len(result_poles) - 1
    mapping = [None] * len(result_poles)
    mapping[special_slot] = special_old
    available = []
    for pole_index, coord in zip(old_poles, old_coords):
        if pole_index != special_old:
            available.append([pole_index, coord, False])
    new_slots = []
    new_coords = []
    for slot, pole in enumerate(result_poles):
        if slot == special_slot:
            continue
        best = None
        best_distance = 1e-6
        for item in available:
            if item[2]:
                continue
            distance = geometry.length(geometry.sub(pole, item[1]))
            if distance <= best_distance:
                best = item
                best_distance = distance
        if best is None:
            mapping[slot] = -1
            new_slots.append(slot)
            new_coords.append(pole)
        else:
            mapping[slot] = best[0]
            best[2] = True
    preview = _trimex_curve_points(working)
    if len(preview) < 2:
        raise ValueError("The B-spline could not be extended or trimmed.")
    entry_template = copy.deepcopy(entry)
    entry_template.update(
        {
            "poles": [],
            "degree": int(result_profile["degree"]),
            "knots": list(result_profile["knots"]),
            "multiplicities": list(result_profile["multiplicities"]),
            "weights": list(result_profile["weights"]),
            "periodic": bool(result_profile["periodic"]),
        }
    )
    used_old = {value for value in mapping if value is not None and value >= 0}
    orphan_poles = [pole for pole in old_poles if pole not in used_old]
    return {
        "kind": "BSpline",
        "index": index,
        "point": point_id,
        "preview": preview,
        "length_before": old_length,
        "length_after": result_length,
        "bspline_plan": {
            "index": index,
            "entry_template": entry_template,
            "mapping": mapping,
            "new_slots": new_slots,
            "new_coords": new_coords,
            "special_old": special_old,
            "special_coord": result_poles[special_slot],
            "special_slot": special_slot,
            "orphan_poles": orphan_poles,
            "point_construction": is_construction(obj, "Point", old_poles[0]),
        },
    }


def _trimex_result(obj, info, amount):
    """Compute the full Trimex result for a validated selection."""
    kind = info["kind"]
    if kind == "Segment":
        return _trimex_segment_result(obj, info, amount)
    if kind == "Arc":
        return _trimex_arc_result(obj, info, amount)
    return _trimex_bspline_plan(obj, info, amount)


def trimex_preview(
    obj,
    points=(),
    segments=(),
    arcs=(),
    bsplines=(),
    circles=(),
    helices=(),
    ellipses=(),
    amount=0.0,
):
    """Sampled preview of the selected line, arc or B-spline after Trimex.

    Positive amounts extend the selected end along its tangent; negative
    amounts trim that end by the given length.  Nothing in the sketch changes.
    """
    info = trimex_info(
        obj, points, segments, arcs, bsplines, circles, helices, ellipses
    )
    if not info["ok"]:
        raise ValueError(info["reason"])
    value = _trimex_amount(amount)
    result = _trimex_result(obj, info, value)
    return [result["preview"]]


def trimex_apply(
    obj,
    points=(),
    segments=(),
    arcs=(),
    bsplines=(),
    circles=(),
    helices=(),
    ellipses=(),
    amount=0.0,
):
    """Apply 3D Trimex to the selected line, arc or B-spline and return a summary.

    A positive amount extends the selected end tangentially; a negative amount
    trims it by the given length.  The caller commits the change as one undo
    step, just as for scaling.
    """
    info = trimex_info(
        obj, points, segments, arcs, bsplines, circles, helices, ellipses
    )
    if not info["ok"]:
        raise ValueError(info["reason"])
    value = _trimex_amount(amount)
    result = _trimex_result(obj, info, value)
    kind = result["kind"]
    if kind in ("Segment", "Arc"):
        _trimex_write_points(obj, result["updates"])
        point_index = int(result["point"])
    else:
        plan = result["bspline_plan"]
        mapping = list(plan["mapping"])
        for slot, coordinate in zip(plan["new_slots"], plan["new_coords"]):
            new_index = add_point(obj, coordinate)
            if plan["point_construction"]:
                set_construction(obj, "Point", new_index, True)
            mapping[slot] = new_index
        _trimex_write_points(
            obj, {plan["special_old"]: plan["special_coord"]}
        )
        entries = _trimex_bsplines(obj)
        new_entry = copy.deepcopy(plan["entry_template"])
        new_entry["poles"] = mapping
        entries[plan["index"]] = new_entry
        _set_bsplines(obj, entries)
        _drop_orphaned_points(obj, plan["orphan_poles"])
        updated = _trimex_bsplines(obj)
        point_index = int(plan["special_old"])
        if (
            0 <= plan["index"] < len(updated)
            and 0 <= plan["special_slot"]
            < len(updated[plan["index"]].get("poles") or [])
        ):
            point_index = int(
                updated[plan["index"]]["poles"][plan["special_slot"]]
            )
    return {
        "ok": True,
        "kind": kind,
        "index": int(result["index"]),
        "point": point_index,
        "action": "Extended" if value > 0.0 else "Trimmed",
        "label": _TRIMEX_LABELS[kind],
        "amount": abs(value),
        "signed_amount": value,
        "length_before": float(result["length_before"]),
        "length_after": float(result["length_after"]),
    }


# -- 3D Knot --------------------------------------------------------------------

#: Knot types offered by the 3D Knot dialog: ``(type id, label)`` in menu order.
KNOT_TYPES = (
    ("overhand", "Simple overhand knot"),
    ("monkeys_fist", "Monkey's Fist knot"),
)
KNOT_LABELS = dict(KNOT_TYPES)
KNOT_DEFAULT_TYPE = "overhand"
KNOT_DEFAULT_KIND = KNOT_DEFAULT_TYPE
KNOT_DEFAULT_TIGHTNESS = 1.0
KNOT_DEFAULT_SIZE = 20.0
KNOT_MIN_TIGHTNESS = 0.01
KNOT_MAX_TIGHTNESS = 100.0
KNOT_MIN_SIZE = 0.001
KNOT_MAX_SIZE = 1.0e6
#: Samples around the closed knot used to fit its periodic cubic B-spline.
KNOT_SAMPLES = 48
#: Turns of each of the three coils that wrap the Monkey's Fist ball.
KNOT_MONKEY_TURNS = 3
#: Extra turn angle, in radians, at each Monkey's Fist coil seam.
KNOT_MONKEY_SEAM_ANGLE = 0.18
#: Tightness mapping for the Monkey's Fist coil spread on the ball.
KNOT_MONKEY_SPREAD_LOW = 0.10
KNOT_MONKEY_SPREAD_HIGH = 0.42
KNOT_MONKEY_SPREAD_CURVE = 0.7
#: Fraction of the loop left open between the free ends of an open fist.
KNOT_MONKEY_OPEN_GAP = 0.001


def knot_type_id(value=None):
    """Known knot type id for a type id or label; empty means the default."""
    if value is None or not str(value).strip():
        return KNOT_DEFAULT_TYPE

    def normalize(text):
        text = str(text).strip().lower().replace("\u2019", "'")
        return " ".join(text.replace("_", " ").replace("-", " ").split())

    text = normalize(value)
    plain = text.replace("'", "")
    for kind, label in KNOT_TYPES:
        names = set()
        for candidate in (kind, label, label.replace("Simple ", "")):
            name = normalize(candidate)
            names.add(name)
            names.add(name.replace("'", ""))
            if name.endswith(" knot"):
                short = name[: -len(" knot")]
                names.add(short)
                names.add(short.replace("'", ""))
        if kind == "overhand":
            names.add("trefoil")
        elif kind == "monkeys_fist":
            names.update(
                {
                    "monkey",
                    "monkeys",
                    "monkey fist",
                    "monkeys fist",
                    "monkeyfist",
                    "monkeysfist",
                }
            )
        if text in names or plain in names:
            return kind
    raise ValueError("Unknown knot type: {}.".format(value))


def _knot_frame(obj, origin=None, normal=None):
    """Resolved knot centre and unit normal for the sketch plane."""
    if origin is None:
        source = (
            getattr(obj, "PlaneOrigin", (0.0, 0.0, 0.0))
            if obj is not None
            else (0.0, 0.0, 0.0)
        )
        origin_point = tuple(float(c) for c in source)
    else:
        origin_point = tuple(float(c) for c in origin)
    if normal is None:
        source = (
            getattr(obj, "PlaneNormal", (0.0, 0.0, 1.0))
            if obj is not None
            else (0.0, 0.0, 1.0)
        )
        normal_value = tuple(float(c) for c in source)
    else:
        normal_value = tuple(float(c) for c in normal)
    normal_value = geometry.unit(normal_value)
    if geometry.length(normal_value) < 1e-9:
        normal_value = (0.0, 0.0, 1.0)
    return origin_point, normal_value


def _rotate_x(point, angle):
    """Rotate *point* about the X axis by *angle* radians."""
    x, y, z = point
    cosine = math.cos(angle)
    sine = math.sin(angle)
    return (x, y * cosine - z * sine, y * sine + z * cosine)


def _rotate_y(point, angle):
    """Rotate *point* about the Y axis by *angle* radians."""
    x, y, z = point
    cosine = math.cos(angle)
    sine = math.sin(angle)
    return (x * cosine + z * sine, y, -x * sine + z * cosine)


def _rotate_z(point, angle):
    """Rotate *point* about the Z axis by *angle* radians."""
    x, y, z = point
    cosine = math.cos(angle)
    sine = math.sin(angle)
    return (x * cosine - y * sine, x * sine + y * cosine, z)


def _rotate_about_axis(axis, point, angle):
    """Rotate *point* about a named global axis by *angle* radians."""
    if axis == "x":
        return _rotate_x(point, angle)
    if axis == "y":
        return _rotate_y(point, angle)
    return _rotate_z(point, angle)


def _monkey_fist_seams():
    """Start points of the three coils of a Monkey's Fist on the unit ball.

    Each coil turns around one global axis and ends a small seam angle past
    a whole number of turns.  The three small rotations combine into one
    rotation whose axis is the shared seam point, so the third coil ends
    exactly on the first coil's start point and the strand is one loop.
    The three start points are distinct, so no sample point is repeated.
    """
    seam = KNOT_MONKEY_SEAM_ANGLE

    def combined(point):
        return _rotate_y(
            _rotate_x(_rotate_z(point, seam), seam), seam
        )

    first_column = combined((1.0, 0.0, 0.0))
    second_column = combined((0.0, 1.0, 0.0))
    third_column = combined((0.0, 0.0, 1.0))
    axis = (
        second_column[2] - third_column[1],
        third_column[0] - first_column[2],
        first_column[1] - second_column[0],
    )
    length = math.sqrt(sum(value * value for value in axis))
    start = tuple(value / length for value in axis)
    second = _rotate_z(start, seam)
    third = _rotate_x(second, seam)
    return start, second, third


def knot_points(
    obj=None,
    kind="overhand",
    tightness=KNOT_DEFAULT_TIGHTNESS,
    size=KNOT_DEFAULT_SIZE,
    origin=None,
    normal=None,
    steps=None,
    open_ends=False,
):
    """Points around the chosen knot, centred at the sketch origin in free space.

    *size* is the largest overall span of the knot.  *tightness* shapes the
    overhand knot into a tighter or looser trefoil: larger values make it
    deeper in 3D.  For the Monkey's Fist, larger values spread the three
    wrapped coils wider around the ball and make the fist fuller.  With
    *open_ends* true the loop is cut open at its seam so the curve has two
    free ends instead of closing on itself.  The points are placed in the
    sketch plane through *origin* when given, otherwise at the sketch plane
    origin and normal.
    """
    kind_id = knot_type_id(kind)
    try:
        tight_value = float(tightness)
    except (TypeError, ValueError):
        raise ValueError("Enter a number for the knot tightness factor.")
    if not math.isfinite(tight_value):
        raise ValueError("Enter a finite knot tightness factor.")
    if tight_value <= 0.0:
        raise ValueError("The knot tightness factor must be greater than zero.")
    try:
        size_value = float(size)
    except (TypeError, ValueError):
        raise ValueError("Enter a number for the knot size.")
    if not math.isfinite(size_value):
        raise ValueError("Enter a finite knot size.")
    if size_value <= 0.0:
        raise ValueError("The knot size must be greater than zero.")
    try:
        count = int(steps) if steps is not None else KNOT_SAMPLES
    except (TypeError, ValueError):
        count = KNOT_SAMPLES
    count = max(8, count)
    open_value = bool(open_ends)
    # The open curve uses one fewer sample so its non-periodic cubic fit has
    # the same number of control poles as the closed periodic fit, which lets
    # an edit change between closed and open ends without adding or removing
    # pole points.  Both knot types follow this rule.
    sample_count = max(2, count - 1) if open_value else count
    raw = []
    if kind_id == "monkeys_fist":
        # Three coils wrap a ball around the global Z, X and Y axes.  Each
        # coil makes KNOT_MONKEY_TURNS turns while it slowly swings along its
        # axis, so the turns of one coil lie side by side instead of on top of
        # one another.  A small seam angle links the end of each coil to the
        # start of the next at distinct points on the ball.  Larger tightness
        # spreads the coils wider around the ball and makes the fist fuller.
        seams = _monkey_fist_seams()
        stages = (
            ("z", (0.0, 0.0, 1.0)),
            ("x", (1.0, 0.0, 0.0)),
            ("y", (0.0, 1.0, 0.0)),
        )
        spread_curve = math.tanh(
            KNOT_MONKEY_SPREAD_CURVE * math.log(tight_value)
        )
        spread = KNOT_MONKEY_SPREAD_LOW + (
            KNOT_MONKEY_SPREAD_HIGH - KNOT_MONKEY_SPREAD_LOW
        ) * 0.5 * (1.0 + spread_curve)
        if open_value:
            # Spread the open curve over nearly the whole loop so its two
            # free ends sit close together near the seam instead of leaving
            # a large gap in the last coil.
            parameters = [
                (1.0 - KNOT_MONKEY_OPEN_GAP) * step / float(sample_count - 1)
                for step in range(sample_count)
            ]
        else:
            parameters = [step / float(count) for step in range(sample_count)]
        turn_angle = (
            2.0 * math.pi * KNOT_MONKEY_TURNS + KNOT_MONKEY_SEAM_ANGLE
        )
        for parameter in parameters:
            position = 3.0 * parameter
            stage = min(2, int(position))
            local = position - stage
            axis_name, axis = stages[stage]
            start = seams[stage]
            base_axial = sum(a * b for a, b in zip(start, axis))
            radial = tuple(
                start[index] - base_axial * axis[index] for index in range(3)
            )
            radial_length = math.sqrt(sum(value * value for value in radial))
            axial = base_axial + spread * math.sin(2.0 * math.pi * local)
            radial_now = math.sqrt(max(1e-6, 1.0 - axial * axial))
            turned = _rotate_about_axis(axis_name, radial, local * turn_angle)
            scale = radial_now / radial_length
            raw.append(
                tuple(
                    axial * axis[index] + turned[index] * scale
                    for index in range(3)
                )
            )
    else:
        # A (2, 3) torus knot is a closed overhand knot (trefoil).  More
        # tightness thickens the torus tube relative to its main radius,
        # closing the inner hole and separating the crossings more strongly
        # in 3D.
        radius_ratio = tight_value / (tight_value + 1.0)
        for step in range(sample_count):
            angle = 2.0 * math.pi * step / count
            radial = 1.0 + radius_ratio * math.cos(3.0 * angle)
            raw.append(
                (
                    radial * math.cos(2.0 * angle),
                    radial * math.sin(2.0 * angle),
                    radius_ratio * math.sin(3.0 * angle),
                )
            )
    low = [min(point[axis] for point in raw) for axis in range(3)]
    high = [max(point[axis] for point in raw) for axis in range(3)]
    spans = [high[axis] - low[axis] for axis in range(3)]
    largest = max(spans)
    if largest <= 1e-12:
        raise ValueError("The knot size is too small.")
    factor = size_value / largest
    centre = [(low[axis] + high[axis]) * 0.5 for axis in range(3)]
    local = [
        tuple((point[axis] - centre[axis]) * factor for axis in range(3))
        for point in raw
    ]
    origin, normal = _knot_frame(obj, origin, normal)
    axis_u, axis_v = geometry.plane_basis(normal)
    return [
        geometry.add(
            origin,
            geometry.add(
                geometry.scale(axis_u, x),
                geometry.add(
                    geometry.scale(axis_v, y), geometry.scale(normal, z)
                ),
            ),
        )
        for x, y, z in local
    ]


def _knot_metadata(
    kind_id, tightness, size, open_ends, origin, normal, steps
):
    """Stored knot parameters so the knot can be edited after creation."""
    return {
        "kind": kind_id,
        "tightness": float(tightness),
        "size": float(size),
        "open_ends": bool(open_ends),
        "origin": [float(c) for c in origin],
        "normal": [float(c) for c in normal],
        "steps": int(steps),
    }


def _knot_curve_profile(
    obj,
    kind,
    tightness,
    size,
    origin=None,
    normal=None,
    steps=None,
    open_ends=False,
):
    """Fit, validate, scale and centre a knot's cubic B-spline profile."""
    kind_id = knot_type_id(kind)
    open_value = bool(open_ends)
    try:
        count = int(steps) if steps is not None else KNOT_SAMPLES
    except (TypeError, ValueError):
        count = KNOT_SAMPLES
    count = max(8, count)
    origin_point, normal_point = _knot_frame(obj, origin, normal)
    points = knot_points(
        obj,
        kind_id,
        tightness,
        size,
        origin=origin_point,
        normal=normal_point,
        steps=count,
        open_ends=open_value,
    )
    vectors = [App.Vector(*point) for point in points]
    periodic = not open_value
    try:
        curve = Part.BSplineCurve()
        try:
            curve.interpolate(vectors, PeriodicFlag=periodic)
        except TypeError:  # pragma: no cover - older FreeCAD keyword form
            curve.interpolate(vectors, periodic)
    except Exception:
        raise ValueError("The knot curve could not be created.")
    profile = _bspline_profile_from_curve(curve)
    shape = _bspline_shape_from_profile(profile) if profile is not None else None
    if profile is None or shape is None:
        raise ValueError("The knot curve could not be created.")

    def is_closed(target_profile, target_shape):
        try:
            return bool(target_shape.isClosed())
        except Exception:
            return bool(target_profile.get("periodic"))

    if open_value:
        if is_closed(profile, shape):
            raise ValueError("The knot curve could not be opened.")
        try:
            valid = bool(shape.isValid())
        except Exception:
            valid = True
        if not valid:
            raise ValueError("The knot curve could not be created.")
    elif not is_closed(profile, shape):
        raise ValueError("The knot curve could not be closed.")
    # The fitted spline can overshoot its sample points a little.  Scale and
    # centre the fitted curve so its actual largest span is exactly *size* and
    # its centre sits at the requested sketch origin.
    box = shape.BoundBox
    actual_span = max(box.XLength, box.YLength, box.ZLength)
    if actual_span <= MIN_EDGE_LENGTH:
        raise ValueError("The knot size is too small.")
    factor = float(size) / actual_span
    centre = (
        (box.XMin + box.XMax) * 0.5,
        (box.YMin + box.YMax) * 0.5,
        (box.ZMin + box.ZMax) * 0.5,
    )
    profile["poles"] = [
        tuple(
            origin_point[axis]
            + (float(pole[axis]) - centre[axis]) * factor
            for axis in range(3)
        )
        for pole in profile["poles"]
    ]
    shape = _bspline_shape_from_profile(profile)
    if shape is None:
        raise ValueError("The knot curve could not be created.")
    if open_value:
        if is_closed(profile, shape):
            raise ValueError("The knot curve could not be opened.")
        try:
            valid = bool(shape.isValid())
            first = shape.valueAt(shape.FirstParameter)
            last = shape.valueAt(shape.LastParameter)
        except Exception:
            valid = True
            first = last = None
        if not valid:
            raise ValueError("The knot curve could not be created.")
        if first is not None and (first - last).Length <= MIN_EDGE_LENGTH:
            raise ValueError("The open knot has no free ends.")
    elif not is_closed(profile, shape):
        raise ValueError("The knot curve could not be closed.")
    return {
        "kind": kind_id,
        "points": points,
        "profile": profile,
        "shape": shape,
        "origin": origin_point,
        "normal": normal_point,
        "tightness": float(tightness),
        "size": float(size),
        "open_ends": open_value,
        "steps": count,
    }


def _knot_effective_frame(obj, index, origin, size):
    """Current knot centre and span after a scale, drag or move.

    A knot can be scaled or moved by the ordinary sketch tools after it is
    made.  When its current B-spline bound box no longer matches the stored
    centre and size, those current values win, so a later edit keeps the
    knot where the user put it and at the size it now has.
    """
    shape = bspline_shape(obj, index)
    if shape is None:
        return origin, size
    try:
        box = shape.BoundBox
        span = max(box.XLength, box.YLength, box.ZLength)
        centre = (
            (box.XMin + box.XMax) * 0.5,
            (box.YMin + box.YMax) * 0.5,
            (box.ZMin + box.ZMax) * 0.5,
        )
    except Exception:
        return origin, size
    if not math.isfinite(span) or span <= MIN_EDGE_LENGTH:
        return origin, size
    tolerance = max(1e-5, float(size) * 1e-5)
    if abs(span - float(size)) <= tolerance and all(
        abs(centre[axis] - float(origin[axis])) <= tolerance
        for axis in range(3)
    ):
        return origin, size
    return tuple(centre), float(span)


def _legacy_knot_info(obj, index):
    """Recognize a closed overhand knot saved before editable metadata."""
    entries = bsplines(obj)
    if not 0 <= index < len(entries):
        return None
    entry = entries[index]
    if not isinstance(entry, dict):
        return None
    try:
        degree = int(entry.get("degree", 0))
        periodic = bool(entry.get("periodic", False))
        poles = list(entry.get("poles") or [])
        knots = list(entry.get("knots") or [])
    except (TypeError, ValueError):
        return None
    if (
        not periodic
        or degree != 3
        or len(poles) != KNOT_SAMPLES + 1
        or len(knots) != KNOT_SAMPLES + 1
    ):
        return None
    profile = _bspline_profile(obj.Points, entry)
    shape = _bspline_shape_from_profile(profile) if profile is not None else None
    if shape is None:
        return None
    try:
        if not shape.isClosed():
            return None
        box = shape.BoundBox
        size = max(box.XLength, box.YLength, box.ZLength)
        centre = (
            (box.XMin + box.XMax) * 0.5,
            (box.YMin + box.YMax) * 0.5,
            (box.ZMin + box.ZMax) * 0.5,
        )
    except Exception:
        return None
    if not math.isfinite(size) or size <= MIN_EDGE_LENGTH:
        return None
    origin, normal = _knot_frame(obj)
    return {
        "kind": KNOT_DEFAULT_TYPE,
        "label": KNOT_LABELS[KNOT_DEFAULT_TYPE],
        "tightness": KNOT_DEFAULT_TIGHTNESS,
        "size": float(size),
        "open_ends": False,
        "origin": tuple(centre),
        "normal": normal,
        "steps": KNOT_SAMPLES,
    }


def knot_info(obj, index):
    """Stored knot parameters of B-spline *index*, or ``None`` if not a knot."""
    try:
        index = int(index)
    except (TypeError, ValueError):
        return None
    entries = bsplines(obj)
    if not 0 <= index < len(entries):
        return None
    data = entries[index].get("knot")
    if not isinstance(data, dict):
        return _legacy_knot_info(obj, index)
    try:
        kind_id = knot_type_id(data.get("kind"))
        tightness = float(data.get("tightness", KNOT_DEFAULT_TIGHTNESS))
        size = float(data.get("size", KNOT_DEFAULT_SIZE))
        open_ends = bool(data.get("open_ends", False))
        origin = tuple(
            float(c) for c in (data.get("origin") or (0.0, 0.0, 0.0))
        )
        normal = tuple(
            float(c) for c in (data.get("normal") or (0.0, 0.0, 1.0))
        )
        steps = int(data.get("steps", KNOT_SAMPLES))
    except (TypeError, ValueError):
        return None
    if len(origin) != 3 or len(normal) != 3:
        return None
    if not math.isfinite(tightness) or tightness <= 0.0:
        return None
    if not math.isfinite(size) or size <= 0.0:
        return None
    origin, size = _knot_effective_frame(obj, index, origin, size)
    return {
        "kind": kind_id,
        "label": KNOT_LABELS[kind_id],
        "tightness": tightness,
        "size": size,
        "open_ends": open_ends,
        "origin": origin,
        "normal": normal,
        "steps": max(8, steps),
    }


def add_knot(
    obj,
    kind="overhand",
    tightness=KNOT_DEFAULT_TIGHTNESS,
    size=KNOT_DEFAULT_SIZE,
    origin=None,
    normal=None,
    steps=None,
    open_ends=False,
):
    """Add a B-spline in the shape of the chosen knot; returns a summary.

    The knot is created in free space around the sketch origin, as one real
    periodic B-spline with its own control points.  With *open_ends* true it
    is one open cubic B-spline with two free ends instead.  The stored knot
    parameters let the knot be edited later.  The change stays one undo step
    in the caller.
    """
    data = _knot_curve_profile(
        obj,
        kind,
        tightness,
        size,
        origin=origin,
        normal=normal,
        steps=steps,
        open_ends=open_ends,
    )
    kind_id = data["kind"]
    profile = data["profile"]
    pole_indices = [add_point(obj, pole) for pole in profile["poles"]]
    entry = {
        "poles": pole_indices,
        "degree": int(profile["degree"]),
        "knots": list(profile["knots"]),
        "multiplicities": list(profile["multiplicities"]),
        "weights": list(profile["weights"]),
        "periodic": bool(profile["periodic"]),
        "knot": _knot_metadata(
            kind_id,
            data["tightness"],
            data["size"],
            data["open_ends"],
            data["origin"],
            data["normal"],
            data["steps"],
        ),
    }
    index = add_bspline(obj, entry)
    return {
        "ok": True,
        "index": index,
        "kind": kind_id,
        "label": KNOT_LABELS[kind_id],
        "tightness": data["tightness"],
        "size": data["size"],
        "open_ends": data["open_ends"],
        "points": pole_indices,
        "curve_points": len(data["points"]),
    }


def update_knot(
    obj,
    index,
    kind=None,
    tightness=None,
    size=None,
    origin=None,
    normal=None,
    steps=None,
    open_ends=None,
):
    """Update a stored knot B-spline in place; returns a summary.

    The control points, pole indices and B-spline index stay where they are,
    so constraints and selection references to the knot remain valid.  The
    closed and open fits use the same number of poles.  The change stays one
    undo step in the caller.
    """
    try:
        index = int(index)
    except (TypeError, ValueError):
        raise ValueError("The selected B-spline is not a 3D knot.")
    info = knot_info(obj, index)
    if info is None:
        raise ValueError("The selected B-spline is not a 3D knot.")
    data = _knot_curve_profile(
        obj,
        info["kind"] if kind is None else kind,
        info["tightness"] if tightness is None else tightness,
        info["size"] if size is None else size,
        origin=info["origin"] if origin is None else origin,
        normal=info["normal"] if normal is None else normal,
        steps=info["steps"] if steps is None else steps,
        open_ends=info["open_ends"] if open_ends is None else open_ends,
    )
    profile = data["profile"]
    pole_indices = bspline_poles(obj, index)
    new_poles = profile["poles"]
    if len(pole_indices) != len(new_poles):
        raise ValueError("The knot curve could not be updated in place.")
    points = list(obj.Points)
    for point_index, pole in zip(pole_indices, new_poles):
        if not 0 <= point_index < len(points):
            raise ValueError("The selected B-spline is not a 3D knot.")
        points[point_index] = App.Vector(*pole)
    obj.Points = points
    entries = bsplines(obj)
    if not 0 <= index < len(entries):
        raise ValueError("The selected B-spline is not a 3D knot.")
    entry = entries[index]
    entry["poles"] = list(pole_indices)
    entry["degree"] = int(profile["degree"])
    entry["knots"] = list(profile["knots"])
    entry["multiplicities"] = list(profile["multiplicities"])
    entry["weights"] = list(profile["weights"])
    entry["periodic"] = bool(profile["periodic"])
    entry["knot"] = _knot_metadata(
        data["kind"],
        data["tightness"],
        data["size"],
        data["open_ends"],
        data["origin"],
        data["normal"],
        data["steps"],
    )
    entries[index] = entry
    _set_bsplines(obj, entries)
    return {
        "ok": True,
        "index": index,
        "kind": data["kind"],
        "label": KNOT_LABELS[data["kind"]],
        "tightness": data["tightness"],
        "size": data["size"],
        "open_ends": data["open_ends"],
        "points": pole_indices,
        "curve_points": len(data["points"]),
    }


#: Most sample points one curved external edge may add when it has no exact
#: sketch element (an ellipse, spline or helix shape becomes joined segments).
EXTERNAL_EDGE_MAX_SAMPLES = 300


def _external_point_key(position):
    """Rounded coordinates used to share points between imported edges."""
    return tuple(round(float(c), 6) for c in position)


def _external_piece_key(piece):
    """Geometry key that drops duplicate edges, faces and vertices."""
    kind = piece[0]
    if kind == "point":
        return (kind, _external_point_key(piece[1]))
    if kind == "segment":
        first = _external_point_key(piece[1])
        second = _external_point_key(piece[2])
        return (kind,) + tuple(sorted((first, second)))
    if kind == "arc":
        points = sorted(
            (
                _external_point_key(piece[1]),
                _external_point_key(piece[2]),
                _external_point_key(piece[3]),
            )
        )
        return (kind,) + tuple(points)
    if kind == "circle":
        centre = _external_point_key(piece[1])
        radius = round(geometry.length(geometry.sub(piece[2], piece[1])), 7)
        axis = [float(c) for c in piece[3]]
        for value in axis:
            if abs(value) > 1e-9:
                if value < 0.0:
                    axis = [-c for c in axis]
                break
        return (kind, centre, radius, tuple(round(c, 6) for c in axis))
    if kind == "polyline":
        return (
            kind,
            tuple(_external_point_key(point) for point in piece[1]),
            bool(piece[2]),
        )
    if kind == "bspline":
        profile = piece[1] if len(piece) > 1 else {}
        return (
            kind,
            tuple(
                _external_point_key(pole)
                for pole in profile.get("poles") or []
            ),
            int(profile.get("degree") or 0),
            tuple(round(float(k), 6) for k in profile.get("knots") or []),
            tuple(int(m) for m in profile.get("multiplicities") or []),
            tuple(round(float(w), 9) for w in profile.get("weights") or []),
            bool(profile.get("periodic")),
        )
    return piece


def _external_discretize_edge(edge, first, last):
    """Sample a curved edge into points along its real shape."""
    try:
        length = float(edge.Length)
    except (AttributeError, TypeError, ValueError):
        length = 0.0
    deflection = max(0.01, min(0.5, max(length, 1.0) / 300.0))
    try:
        points = [
            tuple(float(c) for c in point)
            for point in edge.discretize(Deflection=deflection)
        ]
    except Exception:  # pragma: no cover - an unusual curve shape
        points = []
    if len(points) < 2:
        try:
            points = [
                tuple(float(c) for c in edge.valueAt(first)),
                tuple(float(c) for c in edge.valueAt(last)),
            ]
        except Exception:
            return []
    if len(points) > EXTERNAL_EDGE_MAX_SAMPLES:
        step = (len(points) - 1) / float(EXTERNAL_EDGE_MAX_SAMPLES - 1)
        indices = [int(round(number * step)) for number in range(EXTERNAL_EDGE_MAX_SAMPLES)]
        indices[0], indices[-1] = 0, len(points) - 1
        points = [points[index] for index in indices]
    cleaned = []
    for point in points:
        if not cleaned or geometry.length(geometry.sub(point, cleaned[-1])) > MIN_EDGE_LENGTH:
            cleaned.append(point)
    return cleaned


def _external_bspline_piece(curve, first, last):
    """An actual B-spline curve profile for an external B-spline edge."""
    try:
        work = curve.copy()
        curve_first = float(work.FirstParameter)
        curve_last = float(work.LastParameter)
        if first > curve_first + 1e-9 or last < curve_last - 1e-9:
            work.segment(first, last)
        poles = [tuple(float(c) for c in pole) for pole in work.getPoles()]
        weights = [float(weight) for weight in work.getWeights()]
        knots = [float(knot) for knot in work.getKnots()]
        multiplicities = [int(value) for value in work.getMultiplicities()]
        degree = int(work.Degree)
        periodic = bool(work.isPeriodic())
    except Exception:
        return None
    if len(poles) < 2 or degree < 1 or not knots:
        return None
    if len(knots) != len(multiplicities) or len(weights) != len(poles):
        return None
    profile = {
        "poles": poles,
        "degree": degree,
        "knots": knots,
        "multiplicities": multiplicities,
        "weights": weights,
        "periodic": periodic,
    }
    if _bspline_shape_from_profile(profile) is None:
        return None
    return profile


def _external_edge_piece(edge):
    """``(kind, ...)`` geometry for one external edge, or ``None``."""
    curve = getattr(edge, "Curve", None)
    type_id = str(getattr(curve, "TypeId", "") or "")
    try:
        first = float(edge.FirstParameter)
        last = float(edge.LastParameter)
        if last < first:
            first, last = last, first
    except (AttributeError, TypeError, ValueError):
        return None

    def at(parameter):
        try:
            return tuple(float(c) for c in edge.valueAt(parameter))
        except Exception:
            return None

    if type_id in ("Part::GeomLine", "Part::GeomLineSegment"):
        start, end = at(first), at(last)
        if start is None or end is None:
            return None
        if geometry.length(geometry.sub(end, start)) <= MIN_EDGE_LENGTH:
            return None
        return ("segment", start, end)

    if type_id in ("Part::GeomCircle", "Part::GeomArcOfCircle"):
        try:
            centre = tuple(float(c) for c in curve.Center)
            axis = geometry.unit(tuple(float(c) for c in curve.Axis))
            radius = float(curve.Radius)
        except Exception:
            return None
        if radius <= MIN_EDGE_LENGTH or geometry.length(axis) <= 1e-9:
            return None
        try:
            closed = bool(edge.isClosed())
        except Exception:
            closed = False
        span = abs(last - first)
        if closed or abs(span - 2.0 * math.pi) <= 1e-7:
            rim = at(first)
            if rim is None:
                return None
            if geometry.length(geometry.sub(rim, centre)) <= MIN_EDGE_LENGTH:
                return None
            return ("circle", centre, rim, axis)
        start, middle, end = at(first), at((first + last) / 2.0), at(last)
        if start is None or middle is None or end is None:
            return None
        if geometry.length(geometry.sub(end, start)) <= MIN_EDGE_LENGTH:
            rim = middle
            if geometry.length(geometry.sub(rim, centre)) <= MIN_EDGE_LENGTH:
                return None
            return ("circle", centre, rim, axis)
        if geometry.arc_normal(start, middle, end) is None:
            return None
        return ("arc", start, middle, end)

    if type_id in ("Part::GeomBSplineCurve", "Part::GeomBezierCurve"):
        source = curve
        if type_id == "Part::GeomBezierCurve":
            try:
                source = curve.toBSpline()
            except Exception:
                source = None
        profile = (
            _external_bspline_piece(source, first, last)
            if source is not None
            else None
        )
        if profile is not None:
            return ("bspline", profile)
        raise ValueError(
            "The selected {} edge could not be imported as a real curve.".format(
                "Bezier" if type_id == "Part::GeomBezierCurve" else "B-spline"
            )
        )

    # Any other real curve (ellipse, hyperbola, parabola, helix shape) is
    # sampled along the edge itself and imported as joined segments.
    points = _external_discretize_edge(edge, first, last)
    if len(points) < 2:
        return None
    try:
        closed = bool(edge.isClosed())
    except Exception:
        closed = False
    if geometry.length(geometry.sub(points[0], points[-1])) <= MIN_EDGE_LENGTH:
        points = points[:-1]
        closed = True
    if len(points) < 2 or (closed and len(points) < 3):
        return None
    return ("polyline", tuple(points), closed)


def _collect_external_pieces(shape, pieces):
    """Add the vertices, edges and face outlines of one external shape."""
    if shape is None:
        return
    shape_type = str(getattr(shape, "ShapeType", "") or "")
    if shape_type in ("Solid", "Shell", "CompSolid"):
        raise ValueError(
            "A whole solid or shell cannot be imported. Select one of its "
            "edges, faces or vertices instead: expand the object in the tree, "
            "or Ctrl+click in the 3D view. Silhouettes and intersections are "
            "not made."
        )
    if shape_type == "Vertex":
        try:
            pieces.append(("point", tuple(float(c) for c in shape.Point)))
        except Exception:
            pass
        return
    if shape_type == "Edge":
        piece = _external_edge_piece(shape)
        if piece is not None:
            pieces.append(piece)
        return
    if shape_type == "Wire":
        for edge in getattr(shape, "Edges", ()) or ():
            _collect_external_pieces(edge, pieces)
        return
    if shape_type == "Face":
        wires = list(getattr(shape, "Wires", ()) or ())
        if not wires:
            outer = getattr(shape, "OuterWire", None)
            if outer is not None:
                wires = [outer]
        for wire in wires:
            for edge in getattr(wire, "Edges", ()) or ():
                _collect_external_pieces(edge, pieces)
        return
    if shape_type == "Compound":
        children = []
        try:
            children = list(shape.childShapes())
        except Exception:
            children = []
        if children:
            for child in children:
                _collect_external_pieces(child, pieces)
            return


def import_external_geometry(obj, shapes, construction=False):
    """Import real external geometry into *obj* and return element counts.

    *shapes* are Part shapes or sub-shapes selected from other objects: a
    vertex becomes a point, a line edge a segment, a circular edge a circle or
    arc, a B-spline or Bezier edge one real B-spline curve whose control poles
    are imported as points, and a face contributes the edges of all its
    boundary wires.  Any other curve (ellipse, hyperbola, parabola, helix
    shape) is sampled along the edge and imported as joined segments.
    Whole solids and shells are refused: no silhouette and no intersection of
    a solid is ever made.

    Shared endpoints reuse one imported point, so a face outline stays a closed
    chain.  With *construction* true every imported element is construction
    geometry; the Construction command can toggle it either way afterwards.
    The imported geometry is locked at its current position with visible Lock
    constraints.  Select it and press Lock, or remove the Lock rows, to unlock
    it for editing.  Copy and paste makes a free copy without the Lock rows.
    """
    pieces = []
    for shape in shapes or ():
        _collect_external_pieces(shape, pieces)
    unique = []
    seen = set()
    for piece in pieces:
        key = _external_piece_key(piece)
        if key in seen:
            continue
        seen.add(key)
        unique.append(piece)
    if not unique:
        raise ValueError(
            "The selection has no edge, face outline or vertex to import."
        )

    point_cache = {}
    created_points = []
    created_segments = []
    created_arcs = []
    created_circles = []
    created_bsplines = []

    def point_at(position):
        key = _external_point_key(position)
        if key in point_cache:
            return point_cache[key]
        index = add_point(obj, tuple(float(c) for c in position))
        point_cache[key] = index
        created_points.append(index)
        return index

    for piece in unique:
        kind = piece[0]
        if kind == "point":
            point_at(piece[1])
        elif kind == "segment":
            if _external_point_key(piece[1]) == _external_point_key(piece[2]):
                continue
            if geometry.length(geometry.sub(piece[2], piece[1])) <= MIN_EDGE_LENGTH:
                continue
            first = point_at(piece[1])
            second = point_at(piece[2])
            if first == second:
                continue
            created_segments.append(add_segment(obj, first, second))
        elif kind == "arc":
            start, middle, end = piece[1], piece[2], piece[3]
            keys = {
                _external_point_key(start),
                _external_point_key(middle),
                _external_point_key(end),
            }
            if len(keys) < 3 or geometry.arc_normal(start, middle, end) is None:
                continue
            start_index = point_at(start)
            middle_index = point_at(middle)
            end_index = point_at(end)
            if len({start_index, middle_index, end_index}) < 3:
                continue
            try:
                created_arcs.append(
                    add_arc(obj, start_index, middle_index, end_index)
                )
            except ValueError:
                continue
        elif kind == "circle":
            centre, rim, axis = piece[1], piece[2], piece[3]
            if _external_point_key(centre) == _external_point_key(rim):
                continue
            if geometry.circle_radius(centre, rim, axis) <= MIN_EDGE_LENGTH:
                continue
            centre_index = point_at(centre)
            rim_index = point_at(rim)
            if centre_index == rim_index:
                continue
            try:
                created_circles.append(
                    add_circle(obj, centre_index, rim_index, axis)
                )
            except ValueError:
                continue
        elif kind == "bspline":
            profile = piece[1]
            pole_indices = [
                point_at(tuple(float(c) for c in pole))
                for pole in profile.get("poles") or []
            ]
            if len(pole_indices) < 2:
                continue
            entry = {
                "poles": pole_indices,
                "degree": int(profile.get("degree") or 0),
                "knots": [float(k) for k in profile.get("knots") or []],
                "multiplicities": [
                    int(m) for m in profile.get("multiplicities") or []
                ],
                "weights": [float(w) for w in profile.get("weights") or []],
                "periodic": bool(profile.get("periodic")),
            }
            created_bsplines.append(add_bspline(obj, entry))
        elif kind == "polyline":
            points = []
            for point in piece[1]:
                if not points or _external_point_key(point) != _external_point_key(points[-1]):
                    points.append(point)
            closed = bool(piece[2])
            if closed and len(points) > 1 and _external_point_key(points[0]) == _external_point_key(points[-1]):
                points.pop()
            if len(points) < 2 or (closed and len(points) < 3):
                continue
            indices = [point_at(point) for point in points]
            pairs = list(zip(indices, indices[1:]))
            if closed:
                pairs.append((indices[-1], indices[0]))
            for first, second in pairs:
                if first == second:
                    continue
                created_segments.append(add_segment(obj, first, second))

    if construction:
        for index in created_points:
            set_construction(obj, "Point", index, True)
        for index in created_segments:
            set_construction(obj, "Segment", index, True)
        for index in created_arcs:
            set_construction(obj, "Arc", index, True)
        for index in created_circles:
            set_construction(obj, "Circle", index, True)
        for index in created_bsplines:
            set_construction(obj, "BSpline", index, True)

    total = (
        len(created_points)
        + len(created_segments)
        + len(created_arcs)
        + len(created_circles)
        + len(created_bsplines)
    )
    if total == 0:
        raise ValueError("The selection has no importable geometry.")
    if created_points:
        rows = lock_rows(
            obj,
            points=created_points,
            segment_indices=created_segments,
            arc_indices=created_arcs,
            circle_indices=created_circles,
            bspline_indices=created_bsplines,
        )
        if rows:
            add_constraints(obj, rows, check_repeats=False)
    return {
        "points": len(created_points),
        "segments": len(created_segments),
        "arcs": len(created_arcs),
        "circles": len(created_circles),
        "bsplines": len(created_bsplines),
        "total": total,
    }


# -- silhouettes ---------------------------------------------------------------


def _silhouette_unit(vector):
    """A unit vector along *vector*, or ``None`` for a zero length."""
    try:
        value = App.Vector(*vector)
    except (TypeError, ValueError):
        return None
    length = value.Length
    if length <= 1e-12:
        return None
    return value * (1.0 / length)


def _silhouette_axis_output(axis, direction):
    """Project a unit world axis with TechDraw and return its 2D vector."""
    try:
        import TechDraw

        result = TechDraw.projectEx(
            Part.makeLine(App.Vector(0, 0, 0), axis), direction
        )
    except Exception:
        return None
    for sub in result or ():
        if sub is None:
            continue
        try:
            if sub.isNull() or not sub.Edges:
                continue
            edge = sub.Edges[0]
            first = edge.valueAt(edge.FirstParameter)
            last = edge.valueAt(edge.LastParameter)
        except Exception:
            continue
        if first.Length > last.Length:
            first, last = last, first
        if last.Length <= 1e-9:
            continue
        return (float(last.x), float(last.y))
    return None


def _silhouette_basis(direction):
    """Two orthonormal view-plane axes that match TechDraw's 2D output.

    TechDraw projects onto its own rotated XY frame.  Projecting two unit world
    axes gives the columns of the 1x2 projection matrix, so the matching 3D
    axes are recovered exactly even when the camera looks along a world axis.
    """
    d = _silhouette_unit(direction)
    if d is None:
        raise ValueError("The current view has no direction to project along.")
    columns = {}
    for index, axis in enumerate(
        (App.Vector(1, 0, 0), App.Vector(0, 1, 0), App.Vector(0, 0, 1))
    ):
        output = _silhouette_axis_output(axis, d)
        if output is not None and math.hypot(output[0], output[1]) > 0.2:
            columns[index] = output
    a = [None, None, None]
    b = [None, None, None]
    for index, output in columns.items():
        a[index], b[index] = output
    missing = [index for index in range(3) if a[index] is None]
    for index in missing:
        known = [other for other in range(3) if a[other] is not None]
        if len(known) == 2 and abs(d[index]) > 1e-9:
            a[index] = -(
                a[known[0]] * d[known[0]] + a[known[1]] * d[known[1]]
            ) / d[index]
            b[index] = -(
                b[known[0]] * d[known[0]] + b[known[1]] * d[known[1]]
            ) / d[index]
    if any(value is None for value in a) or any(value is None for value in b):
        reference = (
            App.Vector(1, 0, 0) if abs(d.x) < 0.8 else App.Vector(0, 1, 0)
        )
        first = _silhouette_unit(d.cross(reference))
        second = _silhouette_unit(d.cross(first))
        if first is None or second is None:
            raise ValueError("Cannot build a projection frame for this view.")
        return first, second
    first = _silhouette_unit(a)
    second = _silhouette_unit(b)
    if first is None or second is None:
        raise ValueError("Cannot build a projection frame for this view.")
    return first, second


def _silhouette_matrix(rows):
    matrix = App.Matrix()
    matrix.A11, matrix.A12, matrix.A13, matrix.A14 = rows[0]
    matrix.A21, matrix.A22, matrix.A23, matrix.A24 = rows[1]
    matrix.A31, matrix.A32, matrix.A33, matrix.A34 = rows[2]
    matrix.A41, matrix.A42, matrix.A43, matrix.A44 = 0.0, 0.0, 0.0, 1.0
    return matrix


def _silhouette_rotation_to_xy(a, b, d):
    return _silhouette_matrix(
        [
            (a.x, a.y, a.z, 0.0),
            (b.x, b.y, b.z, 0.0),
            (d.x, d.y, d.z, 0.0),
        ]
    )


def _silhouette_transform_faces(faces, matrix):
    transformed = []
    for face in faces:
        try:
            if hasattr(face, "transformed"):
                moved = face.transformed(matrix)
            else:
                moved = face.copy()
                moved.transformShape(matrix)
            if moved.ShapeType == "Face":
                transformed.append(moved)
            else:
                transformed.extend(list(moved.Faces))
        except Exception:
            continue
    return transformed


def _silhouette_hlr_faces(shape, direction):
    """Project *shape* with TechDraw and build planar faces from its edges."""
    try:
        import TechDraw

        result = TechDraw.projectEx(shape, direction)
    except Exception:
        return []
    raw = []
    for name, sub in zip(
        ("V", "V1", "VN", "VO", "VI", "H", "H1", "HN", "HO", "HI"),
        result or (),
    ):
        if name not in ("V", "V1", "VO") or sub is None:
            continue
        try:
            if not sub.isNull():
                raw.extend(list(sub.Edges))
        except Exception:
            continue
    if not raw:
        return []
    bounds = Part.Compound(raw).BoundBox
    extent = max(bounds.XLength, bounds.YLength, 1e-9)
    micro = extent * 1e-3
    tolerance = extent * 1e-4

    def samples(edge, count=8):
        first = edge.FirstParameter
        last = edge.LastParameter
        return [
            edge.valueAt(first + (last - first) * index / count)
            for index in range(count + 1)
        ]

    distinct = []
    for edge in raw:
        try:
            if edge.Length <= micro:
                continue
            edge_samples = samples(edge)
        except Exception:
            continue
        duplicate = False
        for other in distinct:
            other_samples = samples(other)
            same = all(
                (left - right).Length <= tolerance
                for left, right in zip(other_samples, edge_samples)
            )
            reverse = all(
                (left - right).Length <= tolerance
                for left, right in zip(other_samples, reversed(edge_samples))
            )
            if same or reverse:
                duplicate = True
                break
        if not duplicate:
            distinct.append(edge)
    if not distinct:
        return []
    try:
        groups = Part.sortEdges(distinct)
        wires = []
        for group in groups:
            wire = Part.Wire(group)
            if not wire.isClosed():
                return []
            wires.append(wire)
        if not wires:
            return []
        for maker in ("Part::FaceMakerBullseye", "Part::FaceMakerCheese"):
            try:
                made = Part.makeFace(wires, maker)
                faces = [face for face in made.Faces if face.Area > 1e-9]
                if faces:
                    return faces
            except Exception:
                continue
    except Exception:
        return []
    return []


def _silhouette_perturb(direction, angle, first_weight, second_weight):
    reference = (
        App.Vector(1, 0, 0) if abs(direction.x) < 0.8 else App.Vector(0, 1, 0)
    )
    first = _silhouette_unit(direction.cross(reference))
    if first is None:
        return None
    second = _silhouette_unit(direction.cross(first))
    if second is None:
        return None
    return _silhouette_unit(
        direction
        + first * (angle * first_weight)
        + second * (angle * second_weight)
    )


def _silhouette_hlr_mapped(shape, base_direction, a, b, direction):
    faces = _silhouette_hlr_faces(shape, direction)
    if not faces or (direction - base_direction).Length <= 1e-12:
        return faces
    try:
        other_a, other_b = _silhouette_basis(direction)
        first = (a.dot(other_a), b.dot(other_a))
        second = (a.dot(other_b), b.dot(other_b))
        mapping = _silhouette_matrix(
            [
                (first[0], second[0], 0.0, 0.0),
                (first[1], second[1], 0.0, 0.0),
                (0.0, 0.0, 1.0, 0.0),
            ]
        )
        return _silhouette_transform_faces(faces, mapping)
    except Exception:
        return []


def _silhouette_planar_faces(shape, d, a, b):
    """Exact projection of planar faces: sweep each face along the view."""
    faces = list(getattr(shape, "Faces", ()) or ())
    if not faces:
        return []
    for face in faces:
        try:
            if str(face.Surface.TypeId) != "Part::GeomPlane":
                return []
        except Exception:
            return []
    bounds = shape.BoundBox
    diagonal = max(bounds.DiagonalLength, 1.0)
    reach = diagonal * 2.0 + abs(bounds.Center.dot(d)) + 10.0
    # Put the cut plane at this shape's projection and size it to cover the
    # projected bounds, so parts far from the origin are not missed.
    corners = [
        App.Vector(x, y, z)
        for x in (bounds.XMin, bounds.XMax)
        for y in (bounds.YMin, bounds.YMax)
        for z in (bounds.ZMin, bounds.ZMax)
    ]
    xs = [a.dot(point) for point in corners]
    ys = [b.dot(point) for point in corners]
    pad = max(1.0, diagonal * 0.05)
    xmin, xmax = min(xs) - pad, max(xs) + pad
    ymin, ymax = min(ys) - pad, max(ys) + pad
    plane_corners = [
        a * xmin + b * ymin,
        a * xmax + b * ymin,
        a * xmax + b * ymax,
        a * xmin + b * ymax,
    ]
    try:
        plane_face = Part.Face(
            Part.makePolygon(plane_corners + [plane_corners[0]])
        )
    except Exception:
        return []
    sections = []
    for face in faces:
        normal = None
        try:
            normal = _silhouette_unit(face.Surface.Axis)
        except Exception:
            normal = None
        if normal is None:
            try:
                normal = _silhouette_unit(face.normalAt(0, 0))
            except Exception:
                normal = None
        # A face seen edge-on projects to a line.  Extruding it gives a zero
        # thickness solid, which can corrupt the common with the cut plane.
        if normal is None or abs(normal.dot(d)) <= 1e-7:
            continue
        try:
            moved = face.copy()
            moved.translate(d * (-reach))
            swept = moved.extrude(d * (2.0 * reach))
            cut = swept.common(plane_face)
            sections.extend(
                section for section in cut.Faces if section.Area > 1e-9
            )
        except Exception:
            continue
    if not sections:
        return []
    return _silhouette_transform_faces(
        sections, _silhouette_rotation_to_xy(a, b, d)
    )


def _silhouette_tessellation_faces(shape, a, b):
    """Fallback projection: union projected mesh triangles of a shape."""
    bounds = shape.BoundBox
    diagonal = max(bounds.DiagonalLength, 1.0)
    deflection = max(diagonal * 0.01, 1e-4)
    try:
        vertices, facets = shape.tessellate(deflection)
    except Exception:
        return []
    if not vertices or not facets:
        return []
    points = [App.Vector(a.dot(vertex), b.dot(vertex), 0.0) for vertex in vertices]
    triangles = []
    for facet in facets:
        if len(facet) < 3:
            continue
        first, second, third = (points[facet[index]] for index in range(3))
        area = abs(
            (second.x - first.x) * (third.y - first.y)
            - (third.x - first.x) * (second.y - first.y)
        ) / 2.0
        if area <= max(diagonal * diagonal * 1e-12, 1e-12):
            continue
        try:
            triangles.append(
                Part.Face(
                    Part.makePolygon([first, second, third, first])
                )
            )
        except Exception:
            continue
    if not triangles:
        return []
    try:
        if len(triangles) == 1:
            result = triangles[0]
        else:
            result = triangles[0].fuse(triangles[1:])
        cleaned = result.removeSplitter()
        if cleaned.Faces:
            result = cleaned
        return [face for face in result.Faces if face.Area > 1e-9]
    except Exception:
        return triangles


def _silhouette_shape_faces(shape, d, a, b):
    """Projected planar faces in 2D for one selected solid, shell or face."""
    faces = list(getattr(shape, "Faces", ()) or ())
    if not faces:
        return [], "empty"
    all_planar = True
    for face in faces:
        try:
            if str(face.Surface.TypeId) != "Part::GeomPlane":
                all_planar = False
                break
        except Exception:
            all_planar = False
            break
    if all_planar:
        return _silhouette_planar_faces(shape, d, a, b), "planar"
    # Project curved shapes around their own centre.  Hidden-line projection
    # can stall when its input is far from the origin.  Shift the flat
    # result back to the shape's place on the view plane afterwards.
    try:
        center = shape.BoundBox.Center
        local = shape.copy()
        local.translate(center * -1.0)
    except Exception:
        center = App.Vector(0, 0, 0)
        local = shape
    exact = _silhouette_hlr_mapped(local, d, a, b, d)
    if exact:
        faces_2d = exact
        mode = "hlr"
    else:
        faces_2d = []
        mode = "tessellation"
        for angle, first, second in (
            (1e-3, 0, 1),
            (1e-3, 0, -1),
            (1e-3, 1, 0),
            (1e-3, -1, 0),
            (1e-2, 0, 1),
            (1e-2, 0, -1),
            (1e-2, 1, 0),
            (1e-2, -1, 0),
            (1e-3, 1, 1),
            (1e-3, 1, -1),
            (1e-2, 1, 1),
            (1e-2, 1, -1),
            (3e-2, 1, 2),
        ):
            direction = _silhouette_perturb(d, angle, first, second)
            if direction is None:
                continue
            faces_2d = _silhouette_hlr_mapped(local, d, a, b, direction)
            if faces_2d:
                mode = "hlr"
                break
        else:
            faces_2d = _silhouette_tessellation_faces(local, a, b)
    if faces_2d:
        dx = a.dot(center)
        dy = b.dot(center)
        if abs(dx) > 1e-12 or abs(dy) > 1e-12:
            matrix = _silhouette_matrix(
                [
                    (1.0, 0.0, 0.0, dx),
                    (0.0, 1.0, 0.0, dy),
                    (0.0, 0.0, 1.0, 0.0),
                ]
            )
            faces_2d = _silhouette_transform_faces(faces_2d, matrix)
    return faces_2d, mode


def _silhouette_union(faces):
    """Union coplanar 2D faces, returning one shape or ``None``."""
    useful = [face for face in faces if face.Area > 1e-9]
    if not useful:
        return None
    result = useful[0]
    try:
        if len(useful) > 1:
            fused = result.fuse(useful[1:])
            if fused.Faces:
                result = fused
        cleaned = result.removeSplitter()
        if cleaned.Faces:
            result = cleaned
    except Exception:
        return result
    return result


def _silhouette_same_wire(first, second):
    try:
        return bool(first.isSame(second))
    except Exception:
        pass
    try:
        return first.hashCode() == second.hashCode()
    except Exception:
        return first is second


def _silhouette_wire_polyline(wire, deflection):
    points = []
    try:
        points = [
            tuple(float(c) for c in point)
            for point in wire.discretize(Deflection=deflection)
        ]
    except Exception:
        points = []
    if len(points) < 2:
        points = []
        for edge in wire.Edges:
            try:
                samples = edge.discretize(Deflection=deflection)
            except Exception:
                samples = [edge.valueAt(edge.FirstParameter), edge.valueAt(edge.LastParameter)]
            for point in samples:
                item = tuple(float(c) for c in point)
                if not points or geometry.length(geometry.sub(item, points[-1])) > 1e-7:
                    points.append(item)
    if len(points) >= 2:
        if geometry.length(geometry.sub(points[0], points[-1])) > 1e-6:
            points.append(points[0])
    return points


def _silhouette_wire_pieces(wire, deflection):
    pieces = []
    for edge in wire.Edges:
        piece = None
        try:
            piece = _external_edge_piece(edge)
        except Exception:
            piece = None
        if piece is None or piece[0] == "point":
            points = []
            try:
                points = [
                    tuple(float(c) for c in point)
                    for point in edge.discretize(Deflection=deflection)
                ]
            except Exception:
                points = []
            if len(points) < 2:
                try:
                    points = [
                        tuple(float(c) for c in edge.valueAt(edge.FirstParameter)),
                        tuple(float(c) for c in edge.valueAt(edge.LastParameter)),
                    ]
                except Exception:
                    points = []
            if len(points) >= 2:
                piece = ("polyline", tuple(points), False)
        if piece is not None:
            pieces.append(piece)
    return pieces


def _silhouette_wire_area(wire):
    try:
        points = [point for point in wire.discretize(Deflection=0.05)]
    except Exception:
        return 0.0
    area = 0.0
    for index, point in enumerate(points):
        other = points[(index + 1) % len(points)]
        area += float(point.x) * float(other.y) - float(other.x) * float(point.y)
    return abs(area) / 2.0


def compute_silhouette(shapes, view_direction):
    """Project selected solids, shells or faces into flat 2D silhouettes.

    The projection uses the current camera direction.  The result lies on the
    plane normal to the view at the depth of the combined centre of the
    selection.  Overlapping projections merge into one outline, while separate
    projections stay as separate silhouettes on the same plane.  The returned
    loops each carry ``kind`` (``"outer"`` or ``"hole"``), a ``label``, the
    ``silhouette`` outline number they belong to, their edges already moved to
    the silhouette plane, ready-to-add sketch pieces and a closed preview
    polyline.
    """
    selected = [shape for shape in (shapes or ()) if shape is not None]
    if not selected:
        raise ValueError("Select a solid, several solids or faces to make a silhouette.")
    d = _silhouette_unit(view_direction)
    if d is None:
        raise ValueError("The current view has no direction to project along.")

    boxes = []
    for shape in selected:
        try:
            boxes.append(shape.BoundBox)
        except Exception:
            continue
    if not boxes:
        raise ValueError("The selected geometry has no outline to project.")
    low = [min(getattr(box, key) for box in boxes) for key in ("XMin", "YMin", "ZMin")]
    high = [max(getattr(box, key) for box in boxes) for key in ("XMax", "YMax", "ZMax")]
    center = App.Vector(
        (low[0] + high[0]) / 2.0,
        (low[1] + high[1]) / 2.0,
        (low[2] + high[2]) / 2.0,
    )
    depth = center.dot(d)
    a, b = _silhouette_basis(d)

    regions = []
    for shape in selected:
        faces_2d, _mode = _silhouette_shape_faces(shape, d, a, b)
        faces_2d = [face for face in faces_2d if face.Area > 1e-9]
        region = _silhouette_union(faces_2d)
        if region is None or not region.Faces:
            raise ValueError(
                "The selected geometry has no visible area in the current view."
            )
        regions.append(region)

    all_faces = [face for region in regions for face in region.Faces]
    combined = _silhouette_union(all_faces)
    if combined is None or not combined.Faces:
        raise ValueError("The selected geometry has no visible area in the current view.")

    diagonal = max(combined.BoundBox.DiagonalLength, 1.0)
    deflection = max(diagonal * 0.002, 0.01)
    plane_matrix = _silhouette_matrix(
        [
            (a.x, b.x, d.x, d.x * depth),
            (a.y, b.y, d.y, d.y * depth),
            (a.z, b.z, d.z, d.z * depth),
        ]
    )
    loops = []
    outer_count = 0
    hole_count = 0
    faces = sorted(combined.Faces, key=lambda face: face.Area, reverse=True)
    for face in faces:
        if face.Area <= max(combined.BoundBox.DiagonalLength ** 2 * 1e-12, 1e-9):
            continue
        outer_wire = face.OuterWire
        wires = [outer_wire]
        for wire in face.Wires:
            if not _silhouette_same_wire(wire, outer_wire):
                wires.append(wire)
        outline_number = outer_count + 1
        for wire in wires:
            try:
                moved = wire.copy()
                moved.transformShape(plane_matrix)
            except Exception:
                continue
            pieces = _silhouette_wire_pieces(moved, deflection)
            polyline = _silhouette_wire_polyline(moved, deflection)
            if not pieces and len(polyline) < 2:
                continue
            if _silhouette_same_wire(wire, outer_wire):
                outer_count = outline_number
                kind = "outer"
                label = "Outline {}".format(outer_count)
            else:
                hole_count += 1
                kind = "hole"
                label = "Hole {}".format(hole_count)
            loops.append(
                {
                    "kind": kind,
                    "label": label,
                    "silhouette": outline_number,
                    "edges": len(list(moved.Edges)),
                    "pieces": pieces,
                    "polyline": polyline,
                    "area": _silhouette_wire_area(wire),
                }
            )
    if not loops:
        raise ValueError("The selected geometry has no visible silhouette in the current view.")
    total_area = sum(face.Area for face in combined.Faces)
    return {
        "normal": tuple(float(c) for c in d),
        "center": tuple(float(c) for c in center),
        "depth": float(depth),
        "basis": (tuple(float(c) for c in a), tuple(float(c) for c in b)),
        "loops": loops,
        "area": float(total_area),
    }


def add_silhouette_loops(obj, loops):
    """Add accepted silhouette loops to *obj* as one new rigid group.

    *loops* is a list of loop dictionaries from :func:`compute_silhouette` (or
    a whole silhouette result).  The new points stay free and unlocked, and
    all accepted loops join one rigid group so the silhouette moves and stays
    together as one shape.  The group is still free to move and turn in 3D
    until constraints hold it, and it can be edited or ungrouped like any other
    sketch geometry.
    """
    if isinstance(loops, dict):
        loops = list(loops.get("loops") or ())
    entries = [loop for loop in (loops or ()) if isinstance(loop, dict)]
    if not entries:
        raise ValueError("Select at least one silhouette line or hole to add.")
    point_cache = {}
    created_points = []
    created_segments = []
    created_arcs = []
    created_circles = []
    created_bsplines = []
    used_loops = 0

    def point_at(position):
        key = _external_point_key(position)
        if key in point_cache:
            return point_cache[key]
        index = add_point(obj, tuple(float(c) for c in position))
        point_cache[key] = index
        created_points.append(index)
        return index

    for loop in entries:
        pieces = loop.get("pieces") or ()
        before = (
            len(created_segments),
            len(created_arcs),
            len(created_circles),
            len(created_bsplines),
        )
        for piece in pieces:
            if not piece:
                continue
            kind = piece[0]
            if kind == "segment":
                if _external_point_key(piece[1]) == _external_point_key(piece[2]):
                    continue
                if geometry.length(geometry.sub(piece[2], piece[1])) <= MIN_EDGE_LENGTH:
                    continue
                first = point_at(piece[1])
                second = point_at(piece[2])
                if first != second:
                    created_segments.append(add_segment(obj, first, second))
            elif kind == "arc":
                start, middle, end = piece[1], piece[2], piece[3]
                if geometry.arc_normal(start, middle, end) is None:
                    continue
                start_index = point_at(start)
                middle_index = point_at(middle)
                end_index = point_at(end)
                if len({start_index, middle_index, end_index}) < 3:
                    continue
                try:
                    created_arcs.append(
                        add_arc(obj, start_index, middle_index, end_index)
                    )
                except ValueError:
                    continue
            elif kind == "circle":
                centre, rim, axis = piece[1], piece[2], piece[3]
                if _external_point_key(centre) == _external_point_key(rim):
                    continue
                if geometry.circle_radius(centre, rim, axis) <= MIN_EDGE_LENGTH:
                    continue
                centre_index = point_at(centre)
                rim_index = point_at(rim)
                if centre_index == rim_index:
                    continue
                try:
                    created_circles.append(
                        add_circle(obj, centre_index, rim_index, axis)
                    )
                except ValueError:
                    continue
            elif kind == "bspline":
                profile = piece[1] if len(piece) > 1 else {}
                pole_indices = [
                    point_at(tuple(float(c) for c in pole))
                    for pole in profile.get("poles") or []
                ]
                if len(pole_indices) < 2:
                    continue
                entry = {
                    "poles": pole_indices,
                    "degree": int(profile.get("degree") or 0),
                    "knots": [float(k) for k in profile.get("knots") or []],
                    "multiplicities": [
                        int(m) for m in profile.get("multiplicities") or []
                    ],
                    "weights": [float(w) for w in profile.get("weights") or []],
                    "periodic": bool(profile.get("periodic")),
                }
                created_bsplines.append(add_bspline(obj, entry))
            elif kind == "polyline":
                raw_points = [
                    point
                    for point in piece[1]
                    if point is not None
                ]
                points = []
                for point in raw_points:
                    if not points or _external_point_key(point) != _external_point_key(points[-1]):
                        points.append(point)
                closed = bool(piece[2])
                if closed and len(points) > 1 and _external_point_key(points[0]) == _external_point_key(points[-1]):
                    points.pop()
                if len(points) < 2 or (closed and len(points) < 3):
                    continue
                indices = [point_at(point) for point in points]
                pairs = list(zip(indices, indices[1:]))
                if closed:
                    pairs.append((indices[-1], indices[0]))
                for first, second in pairs:
                    if first != second:
                        created_segments.append(add_segment(obj, first, second))
        if before != (
            len(created_segments),
            len(created_arcs),
            len(created_circles),
            len(created_bsplines),
        ):
            used_loops += 1

    total = (
        len(created_points)
        + len(created_segments)
        + len(created_arcs)
        + len(created_circles)
        + len(created_bsplines)
    )
    if total == 0:
        raise ValueError("The selected silhouette has no geometry to add.")
    group_id = group_elements(
        obj,
        points=created_points,
        segments=created_segments,
        arcs=created_arcs,
        circles=created_circles,
        bsplines=created_bsplines,
    )
    return {
        "points": len(created_points),
        "segments": len(created_segments),
        "arcs": len(created_arcs),
        "circles": len(created_circles),
        "bsplines": len(created_bsplines),
        "loops": used_loops,
        "total": total,
        "group": group_id,
    }


# These aliases keep copy_elements' keyword names (segments=, arcs=, circles=)
# from shadowing the functions that read the sketch's stored elements.
_segments_for_copy = segments
_arcs_for_copy = arcs
_circles_for_copy = circles
_circle_normals_for_copy = circle_normals
_ellipses_for_copy = ellipses
_helices_for_copy = helices


def _extra_selection_indices(existing, extra):
    """*extra* indices that *existing* does not already name, in order."""
    found = set()
    for raw in existing:
        try:
            found.add(int(raw))
        except (TypeError, ValueError):
            continue
    return [index for index in sorted(extra) if index not in found]


def _remap_helix_entry(
    entry, point_map, segment_map, arc_map, circle_map=None
):
    """Copy a helix entry with remapped references, or ``None`` if broken.

    Expressions are dropped because they are constraints: a copied helix is
    free.  A radial helper line that cannot be mapped becomes ``None``; a
    missing helper point, spiral centre or path piece refuses the copy.
    """
    if not isinstance(entry, dict):
        return None
    copied = copy.deepcopy(entry)
    copied.pop("expressions", None)
    copied.pop("expression_properties", None)
    for key in ("start_point", "end_point"):
        try:
            old_point = int(copied.get(key))
        except (TypeError, ValueError):
            return None
        if old_point not in point_map:
            return None
        copied[key] = point_map[old_point]
    kind = str(copied.get("kind") or "path")
    if kind == "spiral":
        try:
            old_centre = int(copied.get("centre"))
        except (TypeError, ValueError):
            return None
        if old_centre not in point_map:
            return None
        copied["centre"] = point_map[old_centre]
    for key in ("start_line", "end_line"):
        value = copied.get(key)
        if value is None:
            copied[key] = None
            continue
        try:
            old_line = int(value)
        except (TypeError, ValueError):
            copied[key] = None
            continue
        copied[key] = segment_map.get(old_line)
    if kind == "path":
        new_path = []
        for item in copied.get("path") or []:
            try:
                item_kind = str(item[0])
                old_index = int(item[1])
                reverse = bool(item[2])
            except (IndexError, TypeError, ValueError):
                return None
            if item_kind == "Segment":
                mapped = segment_map.get(old_index)
            elif item_kind == "Arc":
                mapped = arc_map.get(old_index)
            elif item_kind == "Circle":
                mapped = (
                    circle_map.get(old_index)
                    if circle_map is not None
                    else None
                )
            else:
                mapped = None
            if mapped is None:
                return None
            new_path.append([item_kind, mapped, reverse])
        if not new_path:
            return None
        copied["path"] = new_path
    return copied


def copy_elements(
    obj,
    points=(),
    segments=(),
    arcs=(),
    circles=(),
    bsplines=(),
    ellipses=(),
    helices=(),
):
    """Snapshot selected sketch geometry for pasting; constraints are not kept.

    The snapshot holds the selected points, the points the chosen elements
    use, and copies of the chosen segments, arcs, circles, ellipses,
    B-splines and helices or spirals with their construction state.  A helix
    or spiral also brings its helper points, radial helper lines and mother
    path or centre.  It holds no constraints and no imported-geometry
    locks, so a pasted copy is free to move even when the original is locked.
    Whole rigid groups in the selection keep their membership in the snapshot;
    a partial selection of a group stays ungrouped.
    """
    chosen_helices, helix_points, helix_segments, helix_arcs, helix_circles = (
        _helix_dependency_indices(obj, helices)
    )
    points = list(points) + _extra_selection_indices(
        points, helix_points
    )
    segments = list(segments) + _extra_selection_indices(
        segments, helix_segments
    )
    arcs = list(arcs) + _extra_selection_indices(arcs, helix_arcs)
    circles = list(circles) + _extra_selection_indices(
        circles, helix_circles
    )
    point_indices = control_points(
        obj,
        points,
        segments,
        arcs,
        circles,
        bspline_indices=bsplines,
        ellipse_indices=ellipses,
    )
    if not point_indices:
        return None
    point_map = {old: new for new, old in enumerate(point_indices)}
    point_flags = construction(obj, "Point")
    point_groups = group_membership(obj, "Point")
    points_data = [
        tuple(float(c) for c in obj.Points[index]) for index in point_indices
    ]
    point_construction = [
        bool(point_flags[index]) if index < len(point_flags) else False
        for index in point_indices
    ]
    point_groups_source = [
        int(point_groups[index]) if index < len(point_groups) else 0
        for index in point_indices
    ]
    copied_indices = {
        "Point": set(point_indices),
        "Segment": set(),
        "Arc": set(),
        "Circle": set(),
        "Ellipse": set(),
        "BSpline": set(),
        "Helix": set(chosen_helices),
    }

    pairs = _segments_for_copy(obj)
    segment_flags = construction(obj, "Segment")
    segment_group_flags = group_membership(obj, "Segment")
    segments_data = []
    segment_construction = []
    segment_groups_source = []
    segment_snapshot_map = {}
    for index in segments:
        if not 0 <= index < len(pairs):
            continue
        first, second = pairs[index]
        if first not in point_map or second not in point_map:
            continue
        segments_data.append((point_map[first], point_map[second]))
        segment_construction.append(
            bool(segment_flags[index]) if index < len(segment_flags) else False
        )
        segment_groups_source.append(
            int(segment_group_flags[index])
            if index < len(segment_group_flags)
            else 0
        )
        segment_snapshot_map[index] = len(segments_data) - 1
        copied_indices["Segment"].add(index)

    triples = _arcs_for_copy(obj)
    arc_flags = construction(obj, "Arc")
    arc_group_flags = group_membership(obj, "Arc")
    arcs_data = []
    arc_construction = []
    arc_groups_source = []
    arc_snapshot_map = {}
    for index in arcs:
        if not 0 <= index < len(triples):
            continue
        triple = triples[index]
        if any(point not in point_map for point in triple):
            continue
        arcs_data.append(tuple(point_map[point] for point in triple))
        arc_construction.append(
            bool(arc_flags[index]) if index < len(arc_flags) else False
        )
        arc_groups_source.append(
            int(arc_group_flags[index]) if index < len(arc_group_flags) else 0
        )
        arc_snapshot_map[index] = len(arcs_data) - 1
        copied_indices["Arc"].add(index)

    entries = _circles_for_copy(obj)
    normals = _circle_normals_for_copy(obj)
    circle_flags = construction(obj, "Circle")
    circle_group_flags = group_membership(obj, "Circle")
    circles_data = []
    circle_normals_data = []
    circle_construction = []
    circle_groups_source = []
    circle_snapshot_map = {}
    for index in circles:
        if not 0 <= index < len(entries):
            continue
        centre, rim = entries[index]
        if centre not in point_map or rim not in point_map:
            continue
        circles_data.append((point_map[centre], point_map[rim]))
        normal = (
            normals[index] if index < len(normals) else (0.0, 0.0, 1.0)
        )
        circle_normals_data.append(tuple(float(c) for c in normal))
        circle_construction.append(
            bool(circle_flags[index]) if index < len(circle_flags) else False
        )
        circle_groups_source.append(
            int(circle_group_flags[index])
            if index < len(circle_group_flags)
            else 0
        )
        circle_snapshot_map[index] = len(circles_data) - 1
        copied_indices["Circle"].add(index)

    ellipse_entries = _ellipses_for_copy(obj)
    ellipse_flags = construction(obj, "Ellipse")
    ellipse_group_flags = group_membership(obj, "Ellipse")
    ellipses_data = []
    ellipse_construction = []
    ellipse_groups_source = []
    for index in ellipses:
        if not 0 <= index < len(ellipse_entries):
            continue
        entry = ellipse_entries[index]
        try:
            centre = int(entry.get("center"))
            major = int(entry.get("major"))
            minor = int(entry.get("minor"))
        except (TypeError, ValueError, AttributeError):
            continue
        if any(point not in point_map for point in (centre, major, minor)):
            continue
        copied = copy.deepcopy(entry)
        copied["center"] = point_map[centre]
        copied["major"] = point_map[major]
        copied["minor"] = point_map[minor]
        ellipses_data.append(copied)
        ellipse_construction.append(
            bool(ellipse_flags[index]) if index < len(ellipse_flags) else False
        )
        ellipse_groups_source.append(
            int(ellipse_group_flags[index])
            if index < len(ellipse_group_flags)
            else 0
        )
        copied_indices["Ellipse"].add(index)

    entry_list = list(getattr(obj, "BSplines", None) or [])
    bspline_flags = construction(obj, "BSpline")
    bspline_group_flags = group_membership(obj, "BSpline")
    bsplines_data = []
    bspline_construction = []
    bspline_groups_source = []
    for index in bsplines:
        if not 0 <= index < len(entry_list):
            continue
        entry = entry_list[index]
        if not isinstance(entry, dict):
            continue
        try:
            poles = [int(raw) for raw in entry.get("poles") or []]
        except (TypeError, ValueError):
            continue
        if len(poles) < 2 or any(pole not in point_map for pole in poles):
            continue
        try:
            copied = {
                "poles": [point_map[pole] for pole in poles],
                "degree": int(entry.get("degree", 0)),
                "knots": [float(k) for k in entry.get("knots") or []],
                "multiplicities": [
                    int(m) for m in entry.get("multiplicities") or []
                ],
                "weights": [float(w) for w in entry.get("weights") or []],
                "periodic": bool(entry.get("periodic", False)),
            }
            if isinstance(entry.get("knot"), dict):
                copied["knot"] = copy.deepcopy(entry["knot"])
        except (TypeError, ValueError):
            continue
        bsplines_data.append(copied)
        bspline_construction.append(
            bool(bspline_flags[index]) if index < len(bspline_flags) else False
        )
        bspline_groups_source.append(
            int(bspline_group_flags[index])
            if index < len(bspline_group_flags)
            else 0
        )
        copied_indices["BSpline"].add(index)

    helix_entries = _helices_for_copy(obj)
    helix_flags = construction(obj, "Helix")
    helix_group_flags = group_membership(obj, "Helix")
    helices_data = []
    helix_construction = []
    helix_groups_source = []
    for index in chosen_helices:
        if not 0 <= index < len(helix_entries):
            continue
        entry = _remap_helix_entry(
            helix_entries[index],
            point_map,
            segment_snapshot_map,
            arc_snapshot_map,
            circle_snapshot_map,
        )
        if entry is None:
            continue
        helices_data.append(entry)
        helix_construction.append(
            bool(helix_flags[index]) if index < len(helix_flags) else False
        )
        helix_groups_source.append(
            int(helix_group_flags[index])
            if index < len(helix_group_flags)
            else 0
        )

    group_keys = {
        "Point": "points",
        "Segment": "segments",
        "Arc": "arcs",
        "Circle": "circles",
        "Ellipse": "ellipses",
        "Helix": "helices",
        "BSpline": "bsplines",
    }
    touched_groups = set()
    for kind in GROUP_FLAG_KINDS:
        flags = group_membership(obj, kind)
        for index in copied_indices[kind]:
            if 0 <= index < len(flags) and flags[index] > 0:
                touched_groups.add(flags[index])
    complete_groups = set()
    for group_id in sorted(touched_groups):
        entry = group_members(obj, group_id)
        if entry is None:
            continue
        complete = True
        for kind in GROUP_FLAG_KINDS:
            members = {
                int(index)
                for index in (entry.get(group_keys[kind]) or ())
            }
            copied = copied_indices[kind]
            if kind == "Point":
                missing = members - copied
                if not missing:
                    continue
                centre = _group_scale_anchor(obj, group_id)
                if centre is None:
                    complete = False
                    break
                tolerance = 1e-7 * max(
                    1.0, max(abs(float(v)) for v in centre)
                )
                off_centre = []
                for point in missing:
                    if not is_construction(obj, "Point", point):
                        complete = False
                        break
                    if _element_uses_point(obj, point):
                        complete = False
                        break
                    try:
                        position = tuple(float(c) for c in obj.Points[point])
                    except (IndexError, TypeError, ValueError):
                        complete = False
                        break
                    if any(
                        abs(position[axis] - float(centre[axis])) > tolerance
                        for axis in range(3)
                    ):
                        off_centre.append(point)
                if not complete:
                    break
                # A single unused construction point away from the centre can
                # be a stale group centre left after deleting a member.
                if off_centre and len(missing) != 1:
                    complete = False
            elif not members <= copied:
                complete = False
            if not complete:
                break
        if complete:
            complete_groups.add(group_id)

    def kept_group(value):
        number = int(value)
        return number if number in complete_groups else 0

    return {
        "points": points_data,
        "point_construction": point_construction,
        "point_groups": [kept_group(value) for value in point_groups_source],
        "segments": segments_data,
        "segment_construction": segment_construction,
        "segment_groups": [
            kept_group(value) for value in segment_groups_source
        ],
        "arcs": arcs_data,
        "arc_construction": arc_construction,
        "arc_groups": [kept_group(value) for value in arc_groups_source],
        "circles": circles_data,
        "circle_normals": circle_normals_data,
        "circle_construction": circle_construction,
        "circle_groups": [
            kept_group(value) for value in circle_groups_source
        ],
        "ellipses": ellipses_data,
        "ellipse_construction": ellipse_construction,
        "ellipse_groups": [
            kept_group(value) for value in ellipse_groups_source
        ],
        "bsplines": bsplines_data,
        "bspline_construction": bspline_construction,
        "bspline_groups": [
            kept_group(value) for value in bspline_groups_source
        ],
        "helices": helices_data,
        "helix_construction": helix_construction,
        "helix_groups": [
            kept_group(value) for value in helix_groups_source
        ],
    }


def snapshot_group_ids(snapshot):
    """Sorted source group ids that a copy snapshot keeps whole."""
    if not snapshot:
        return []
    found = set()
    for key in (
        "point_groups",
        "segment_groups",
        "arc_groups",
        "circle_groups",
        "ellipse_groups",
        "bspline_groups",
        "helix_groups",
    ):
        for value in snapshot.get(key) or []:
            try:
                group_id = int(value)
            except (TypeError, ValueError):
                continue
            if group_id > 0:
                found.add(group_id)
    return sorted(found)


def paste_elements(obj, snapshot):
    """Add a copy of *snapshot* with new, free points; returns new indices.

    The copy has no constraints or Lock rows, so it can be moved right after
    pasting even when the original was locked.  Construction flags are kept
    from the copy.  Helices and spirals are appended with remapped helper and
    source indices.  Whole groups kept in *snapshot* become new rigid groups
    with fresh ids and their own centre point; partial group copies pasted
    ungrouped stay free.
    """
    if not snapshot:
        return None
    points_data = list(snapshot.get("points") or [])
    if not points_data:
        return None
    pasted_groups = {}

    def note_group(values, offset, kind, index):
        if not 0 <= offset < len(values):
            return
        try:
            group_id = int(values[offset])
        except (TypeError, ValueError):
            return
        if group_id > 0:
            pasted_groups.setdefault(group_id, []).append(
                (str(kind), int(index))
            )

    old_count = len(obj.Points)
    points = list(obj.Points)
    point_flags = construction(obj, "Point")
    point_groups = group_membership(obj, "Point")
    snapshot_point_flags = list(snapshot.get("point_construction") or [])
    snapshot_point_groups = list(snapshot.get("point_groups") or [])
    for offset, position in enumerate(points_data):
        points.append(App.Vector(*(float(c) for c in position)))
        point_flags.append(
            bool(snapshot_point_flags[offset])
            if offset < len(snapshot_point_flags)
            else False
        )
        point_groups.append(0)
        note_group(snapshot_point_groups, offset, "Point", old_count + offset)
    obj.Points = points
    _write_construction(obj, "Point", point_flags)
    _write_group_membership(obj, "Point", point_groups)
    pasted_points = list(range(old_count, len(points)))

    segment_values = list(obj.Segments or [])
    segment_flags = construction(obj, "Segment")
    segment_groups = group_membership(obj, "Segment")
    snapshot_segment_flags = list(snapshot.get("segment_construction") or [])
    snapshot_segment_groups = list(snapshot.get("segment_groups") or [])
    pasted_segments = []
    segment_paste_map = {}
    for offset, pair in enumerate(snapshot.get("segments") or []):
        try:
            first, second = int(pair[0]), int(pair[1])
        except (IndexError, TypeError, ValueError):
            continue
        if not (0 <= first < len(points_data) and 0 <= second < len(points_data)):
            continue
        if first == second:
            continue
        segment_values.extend((old_count + first, old_count + second))
        segment_flags.append(
            bool(snapshot_segment_flags[offset])
            if offset < len(snapshot_segment_flags)
            else False
        )
        segment_groups.append(0)
        pasted_index = len(segment_values) // 2 - 1
        pasted_segments.append(pasted_index)
        segment_paste_map[offset] = pasted_index
        note_group(snapshot_segment_groups, offset, "Segment", pasted_index)
    obj.Segments = segment_values
    _write_construction(obj, "Segment", segment_flags)
    _write_group_membership(obj, "Segment", segment_groups)

    existing_arcs = arcs(obj)
    arc_flags = construction(obj, "Arc")
    arc_groups = group_membership(obj, "Arc")
    snapshot_arc_flags = list(snapshot.get("arc_construction") or [])
    snapshot_arc_groups = list(snapshot.get("arc_groups") or [])
    new_arcs = []
    accepted_arc_offsets = []
    for offset, triple in enumerate(snapshot.get("arcs") or []):
        try:
            refs = tuple(int(ref) for ref in triple)
        except (IndexError, TypeError, ValueError):
            continue
        if len(refs) != 3 or len(set(refs)) < 3:
            continue
        if any(not 0 <= ref < len(points_data) for ref in refs):
            continue
        new_arcs.append(tuple(old_count + ref for ref in refs))
        arc_flags.append(
            bool(snapshot_arc_flags[offset])
            if offset < len(snapshot_arc_flags)
            else False
        )
        arc_groups.append(0)
        accepted_arc_offsets.append(offset)
    base_arc = len(existing_arcs)
    _set_arcs(obj, existing_arcs + new_arcs, arc_flags, arc_groups)
    pasted_arcs = list(range(base_arc, base_arc + len(new_arcs)))
    arc_paste_map = {}
    for offset, pasted_index in zip(accepted_arc_offsets, pasted_arcs):
        arc_paste_map[offset] = pasted_index
        note_group(snapshot_arc_groups, offset, "Arc", pasted_index)

    existing_circles = circles(obj)
    existing_normals = circle_normals(obj)
    circle_flags = construction(obj, "Circle")
    circle_groups = group_membership(obj, "Circle")
    snapshot_circles = list(snapshot.get("circles") or [])
    snapshot_normals = list(snapshot.get("circle_normals") or [])
    snapshot_circle_flags = list(snapshot.get("circle_construction") or [])
    snapshot_circle_groups = list(snapshot.get("circle_groups") or [])
    new_circles = []
    new_normals = []
    accepted_circle_offsets = []
    for offset, pair in enumerate(snapshot_circles):
        try:
            centre, rim = int(pair[0]), int(pair[1])
        except (IndexError, TypeError, ValueError):
            continue
        if not (0 <= centre < len(points_data) and 0 <= rim < len(points_data)):
            continue
        if centre == rim:
            continue
        new_circles.append((old_count + centre, old_count + rim))
        normal = (
            snapshot_normals[offset]
            if offset < len(snapshot_normals)
            else (0.0, 0.0, 1.0)
        )
        try:
            new_normals.append(tuple(float(c) for c in normal))
        except (TypeError, ValueError):
            new_normals.append((0.0, 0.0, 1.0))
        circle_flags.append(
            bool(snapshot_circle_flags[offset])
            if offset < len(snapshot_circle_flags)
            else False
        )
        circle_groups.append(0)
        accepted_circle_offsets.append(offset)
    base_circle = len(existing_circles)
    _set_circles(
        obj,
        existing_circles + new_circles,
        existing_normals + new_normals,
        circle_flags,
        circle_groups,
    )
    pasted_circles = list(range(base_circle, base_circle + len(new_circles)))
    circle_paste_map = {}
    for offset, pasted_index in zip(accepted_circle_offsets, pasted_circles):
        circle_paste_map[offset] = pasted_index
        note_group(snapshot_circle_groups, offset, "Circle", pasted_index)

    existing_ellipses = ellipses(obj)
    ellipse_flags = construction(obj, "Ellipse")
    ellipse_groups = group_membership(obj, "Ellipse")
    snapshot_ellipse_flags = list(snapshot.get("ellipse_construction") or [])
    snapshot_ellipse_groups = list(snapshot.get("ellipse_groups") or [])
    new_ellipses = []
    accepted_ellipse_offsets = []
    for offset, entry in enumerate(snapshot.get("ellipses") or []):
        if not isinstance(entry, dict):
            continue
        try:
            centre = int(entry.get("center"))
            major = int(entry.get("major"))
            minor = int(entry.get("minor"))
        except (TypeError, ValueError):
            continue
        if any(not 0 <= ref < len(points_data) for ref in (centre, major, minor)):
            continue
        copied = copy.deepcopy(entry)
        copied["center"] = old_count + centre
        copied["major"] = old_count + major
        copied["minor"] = old_count + minor
        new_ellipses.append(copied)
        ellipse_flags.append(
            bool(snapshot_ellipse_flags[offset])
            if offset < len(snapshot_ellipse_flags)
            else False
        )
        ellipse_groups.append(0)
        accepted_ellipse_offsets.append(offset)
    base_ellipse = len(existing_ellipses)
    _set_ellipses(
        obj, existing_ellipses + new_ellipses, ellipse_flags, ellipse_groups
    )
    pasted_ellipses = list(range(base_ellipse, base_ellipse + len(new_ellipses)))
    for offset, pasted_index in zip(accepted_ellipse_offsets, pasted_ellipses):
        note_group(snapshot_ellipse_groups, offset, "Ellipse", pasted_index)

    existing_bsplines = bsplines(obj)
    bspline_flags = construction(obj, "BSpline")
    bspline_groups = group_membership(obj, "BSpline")
    snapshot_bspline_flags = list(snapshot.get("bspline_construction") or [])
    snapshot_bspline_groups = list(snapshot.get("bspline_groups") or [])
    new_bsplines = []
    accepted_bspline_offsets = []
    for offset, entry in enumerate(snapshot.get("bsplines") or []):
        if not isinstance(entry, dict):
            continue
        try:
            poles = [int(raw) for raw in entry.get("poles") or []]
            degree = int(entry.get("degree", 0))
            knots = [float(k) for k in entry.get("knots") or []]
            multiplicities = [
                int(m) for m in entry.get("multiplicities") or []
            ]
            weights = [float(w) for w in entry.get("weights") or []]
            periodic = bool(entry.get("periodic", False))
        except (TypeError, ValueError):
            continue
        if len(poles) < 2 or degree < 1 or not knots:
            continue
        if any(not 0 <= ref < len(points_data) for ref in poles):
            continue
        new_entry = {
            "poles": [old_count + ref for ref in poles],
            "degree": degree,
            "knots": knots,
            "multiplicities": multiplicities,
            "weights": weights,
            "periodic": periodic,
        }
        if isinstance(entry.get("knot"), dict):
            new_entry["knot"] = copy.deepcopy(entry["knot"])
        new_bsplines.append(new_entry)
        bspline_flags.append(
            bool(snapshot_bspline_flags[offset])
            if offset < len(snapshot_bspline_flags)
            else False
        )
        bspline_groups.append(0)
        accepted_bspline_offsets.append(offset)
    base_bspline = len(existing_bsplines)
    _set_bsplines(
        obj, existing_bsplines + new_bsplines, bspline_flags, bspline_groups
    )
    pasted_bsplines = list(
        range(base_bspline, base_bspline + len(new_bsplines))
    )
    for offset, pasted_index in zip(accepted_bspline_offsets, pasted_bsplines):
        note_group(snapshot_bspline_groups, offset, "BSpline", pasted_index)

    pasted_helices = []
    snapshot_helices = list(snapshot.get("helices") or [])
    if snapshot_helices:
        existing_helices = helices(obj)
        snapshot_helix_flags = list(snapshot.get("helix_construction") or [])
        snapshot_helix_groups = list(snapshot.get("helix_groups") or [])
        paste_point_map = {
            offset: old_count + offset for offset in range(len(points_data))
        }
        new_helices = []
        accepted_helix_offsets = []
        for offset, raw in enumerate(snapshot_helices):
            entry = _remap_helix_entry(
                raw,
                paste_point_map,
                segment_paste_map,
                arc_paste_map,
                circle_paste_map,
            )
            if entry is None:
                continue
            new_helices.append(entry)
            accepted_helix_offsets.append(offset)
        if new_helices:
            helix_flags = construction(obj, "Helix")
            for offset in accepted_helix_offsets:
                helix_flags.append(
                    bool(snapshot_helix_flags[offset])
                    if offset < len(snapshot_helix_flags)
                    else False
                )
            _set_helices(obj, existing_helices + new_helices)
            _write_construction(obj, "Helix", helix_flags)
            base_helix = len(existing_helices)
            pasted_helices = list(
                range(base_helix, base_helix + len(new_helices))
            )
            for offset, pasted_index in zip(
                accepted_helix_offsets, pasted_helices
            ):
                note_group(
                    snapshot_helix_groups, offset, "Helix", pasted_index
                )
    _pad_group_membership(obj, "Helix")

    created_groups = []
    if pasted_groups:
        used_ids = {
            flag
            for kind in GROUP_FLAG_KINDS
            for flag in group_membership(obj, kind)
            if flag > 0
        }
        next_group_id = max(used_ids) + 1 if used_ids else 1
        point_count_before_centers = len(obj.Points)
        for source_group in sorted(pasted_groups):
            new_group_id = next_group_id
            next_group_id += 1
            members_by_kind = {}
            for kind, index in pasted_groups[source_group]:
                if kind in GROUP_PROPERTIES:
                    members_by_kind.setdefault(kind, []).append(index)
            for kind, indices in members_by_kind.items():
                flags = group_membership(obj, kind)
                for index in indices:
                    if 0 <= index < len(flags):
                        flags[index] = new_group_id
                _write_group_membership(obj, kind, flags)
            add_group_center_point(obj, new_group_id, reuse_ungrouped=False)
            created_groups.append(new_group_id)
        extra_points = list(
            range(point_count_before_centers, len(obj.Points))
        )
        if extra_points:
            pasted_points.extend(extra_points)
        solve(obj, recompute=False)

    result = {
        "points": pasted_points,
        "segments": pasted_segments,
        "arcs": pasted_arcs,
        "circles": pasted_circles,
        "ellipses": pasted_ellipses,
        "bsplines": pasted_bsplines,
    }
    if pasted_helices:
        result["helices"] = pasted_helices
    if created_groups:
        result["groups"] = created_groups
    return result


#: Shortest segment that can carry a ``Part`` edge, in model units. Two points
#: that meet leave a segment with nothing to draw: OCC cannot make a line from
#: a point to itself, and a line a hair long makes an edge whose length raises.
MIN_EDGE_LENGTH = 1e-9


def _segment_usable(points, pair):
    """Whether a segment can carry an edge: two valid points, and some length."""
    start, end = pair
    if not (0 <= start < len(points) and 0 <= end < len(points)):
        return False
    return geometry.length(geometry.sub(points[start], points[end])) > MIN_EDGE_LENGTH


def _ellipse_profiles(obj):
    """One resolved ellipse profile per ellipse entry, ``None`` for a bad row."""
    return [_ellipse_profile(obj.Points, entry) for entry in ellipses(obj)]


def _shape_indices(obj, kind):
    """Indices of the elements of *kind* in the shape, in name order.

    Construction geometry is not in the shape, and neither is geometry that
    cannot carry an edge (a segment whose points meet, a collapsed arc), so
    neither has a name.
    """
    flags = construction(obj, kind)
    if kind == "Point":
        return [index for index, flag in enumerate(flags) if not flag]
    points = [tuple(float(c) for c in point) for point in obj.Points]
    if kind == "Circle":
        entries = circles(obj)
        normals = circle_normals(obj)
        return [
            index
            for index, entry in enumerate(entries)
            if not flags[index] and _circle_usable(points, entry, normals[index])
        ]
    if kind == "Ellipse":
        return [
            index
            for index, profile in enumerate(_ellipse_profiles(obj))
            if not flags[index] and profile is not None
        ]
    entries = segments(obj) if kind == "Segment" else arcs(obj)
    usable = _segment_usable if kind == "Segment" else _arc_usable
    return [
        index
        for index, entry in enumerate(entries)
        if not flags[index] and usable(points, entry)
    ]


def _edge_segments(obj):
    """Indices of the segments that have an edge, in ``Edge`` name order."""
    return _shape_indices(obj, "Segment")


def usable_segments(obj):
    """The segments that carry an edge, in the order their ``Edge`` names use."""
    pairs = segments(obj)
    return [pairs[index] for index in _edge_segments(obj)]


def segment_edge_name(obj, segment):
    """The ``Edge<n>`` name of the segment at index *segment*, or ``None``.

    A segment whose points meet has no edge, so it has no name either, and the
    segments after it keep the numbering their edges really have.  A
    construction segment is scaffolding: it stays out of the shape, so it has
    no name either, whichever way it is numbered.
    """
    rows = _edge_segments(obj)
    if segment not in rows:
        return None
    return "Edge{}".format(rows.index(segment) + 1)


def segment_of_edge(obj, index):
    """The segment index the 0-based edge *index* names, or ``None``.

    *index* counts edges the way ``getSubObject`` does, before the one added for
    the ``Edge`` name: the segments that have an edge come first.
    """
    rows = _edge_segments(obj)
    if not 0 <= index < len(rows):
        return None
    return rows[index]


def _edge_arcs(obj):
    """Indices of the arcs that have an edge, in ``Edge`` name order."""
    return _shape_indices(obj, "Arc")


def usable_arcs(obj):
    """The arcs that carry an edge, in the order their ``Edge`` names use."""
    triples = arcs(obj)
    return [triples[index] for index in _edge_arcs(obj)]


def arc_edge_name(obj, arc):
    """The ``Edge<n>`` name of the arc at index *arc*, or ``None``.

    An arc whose points touched has no edge, so it has no name either, and the
    arcs after it keep the numbering their edges really have.  A construction
    arc is not part of the shape, so it has no name either.
    """
    rows = _edge_arcs(obj)
    if arc not in rows:
        return None
    return "Edge{}".format(len(_edge_segments(obj)) + rows.index(arc) + 1)


def arc_of_edge(obj, index):
    """The arc index the 0-based edge *index* names, or ``None``.

    *index* counts edges the way ``getSubObject`` does, before the one added for
    the ``Edge`` name: the segments first, then the arcs that have an edge.
    """
    rows = _edge_arcs(obj)
    raw = index - len(_edge_segments(obj))
    if not 0 <= raw < len(rows):
        return None
    return rows[raw]


def _edge_circles(obj):
    """Indices of the circles that have an edge, in ``Edge`` name order."""
    return _shape_indices(obj, "Circle")


def usable_circles(obj):
    """The circles that carry an edge, as ``(centre, rim, normal)`` triples.

    The order is the one their ``Edge`` names use, so a caller can resolve a
    name against the list without numbering anything itself.
    """
    entries = circles(obj)
    normals = circle_normals(obj)
    return [
        (entries[index][0], entries[index][1], normals[index])
        for index in _edge_circles(obj)
    ]


def circle_edge_name(obj, circle):
    """The ``Edge<n>`` name of the circle at index *circle*, or ``None``.

    Circles follow the segments and arcs, so adding one never renames an edge
    that was already there.  A circle without a radius has no edge, and a
    construction circle is scaffolding, so neither has a name.
    """
    rows = _edge_circles(obj)
    if circle not in rows:
        return None
    return "Edge{}".format(
        len(_edge_segments(obj)) + len(_edge_arcs(obj)) + rows.index(circle) + 1
    )


def circle_of_edge(obj, index):
    """The circle index the 0-based edge *index* names, or ``None``.

    *index* counts edges the way ``getSubObject`` does, before the one added for
    the ``Edge`` name: the segments first, then the arcs, then the circles.
    """
    rows = _edge_circles(obj)
    raw = index - len(_edge_segments(obj)) - len(_edge_arcs(obj))
    if not 0 <= raw < len(rows):
        return None
    return rows[raw]


def _edge_ellipses(obj):
    """Indices of the ellipses that have an edge, in ``Edge`` name order."""
    return _shape_indices(obj, "Ellipse")


def usable_ellipses(obj):
    """The resolved ellipse profiles that carry an edge, in ``Edge`` order."""
    profiles = _ellipse_profiles(obj)
    return [profiles[index] for index in _edge_ellipses(obj)]


def ellipse_edge_name(obj, ellipse_index):
    """The ``Edge<n>`` name of the ellipse at *ellipse_index*, or ``None``."""
    rows = _edge_ellipses(obj)
    if ellipse_index not in rows:
        return None
    return "Edge{}".format(
        len(_edge_segments(obj))
        + len(_edge_arcs(obj))
        + len(_edge_circles(obj))
        + rows.index(ellipse_index)
        + 1
    )


def ellipse_of_edge(obj, index):
    """The ellipse index the 0-based edge *index* names, or ``None``."""
    rows = _edge_ellipses(obj)
    raw = (
        index
        - len(_edge_segments(obj))
        - len(_edge_arcs(obj))
        - len(_edge_circles(obj))
    )
    if not 0 <= raw < len(rows):
        return None
    return rows[raw]


def _edge_bsplines(obj):
    """Indices of the B-splines that have an edge, in ``Edge`` name order."""
    flags = construction(obj, "BSpline")
    entries = bsplines(obj)
    rows = []
    for index, entry in enumerate(entries):
        if index < len(flags) and flags[index]:
            continue
        profile = _bspline_profile(obj.Points, entry)
        if _bspline_shape_from_profile(profile) is not None:
            rows.append(index)
    return rows


def usable_bsplines(obj):
    """The B-spline profiles that carry an edge, in ``Edge`` name order."""
    entries = bsplines(obj)
    profiles = []
    for index in _edge_bsplines(obj):
        profile = _bspline_profile(obj.Points, entries[index])
        if profile is not None:
            profiles.append(profile)
    return profiles


def bspline_edge_name(obj, bspline_index):
    """The ``Edge<n>`` name of the B-spline at *bspline_index*, or ``None``."""
    rows = _edge_bsplines(obj)
    if bspline_index not in rows:
        return None
    return "Edge{}".format(
        len(_edge_segments(obj))
        + len(_edge_arcs(obj))
        + len(_edge_circles(obj))
        + len(_edge_ellipses(obj))
        + rows.index(bspline_index)
        + 1
    )


def bspline_of_edge(obj, index):
    """The B-spline index the 0-based edge *index* names, or ``None``."""
    rows = _edge_bsplines(obj)
    raw = (
        index
        - len(_edge_segments(obj))
        - len(_edge_arcs(obj))
        - len(_edge_circles(obj))
        - len(_edge_ellipses(obj))
    )
    if not 0 <= raw < len(rows):
        return None
    return rows[raw]


def _helix_edge_entries(obj):
    """``(index, curve)`` of the helices that have an edge, in name order."""
    flags = construction(obj, "Helix")
    rows = []
    for index in range(len(helices(obj))):
        if index < len(flags) and flags[index]:
            continue
        curve = helix_curve_points(obj, index)
        if _helix_usable(curve):
            rows.append((index, curve))
    return rows


def _edge_helices(obj):
    """Indices of the helices that have an edge, in ``Edge`` name order."""
    return [index for index, _curve in _helix_edge_entries(obj)]


def usable_helices(obj):
    """The sampled helices that carry an edge, in ``Edge`` name order."""
    return [curve for _index, curve in _helix_edge_entries(obj)]


def helix_edge_name(obj, helix_index):
    """The ``Edge<n>`` name of the helix at *helix_index*, or ``None``."""
    rows = _edge_helices(obj)
    if helix_index not in rows:
        return None
    return "Edge{}".format(
        len(_edge_segments(obj))
        + len(_edge_arcs(obj))
        + len(_edge_circles(obj))
        + len(_edge_ellipses(obj))
        + len(_edge_bsplines(obj))
        + rows.index(helix_index)
        + 1
    )


def helix_of_edge(obj, index):
    """The helix index the 0-based edge *index* names, or ``None``."""
    rows = _edge_helices(obj)
    raw = (
        index
        - len(_edge_segments(obj))
        - len(_edge_arcs(obj))
        - len(_edge_circles(obj))
        - len(_edge_ellipses(obj))
        - len(_edge_bsplines(obj))
    )
    if not 0 <= raw < len(rows):
        return None
    return rows[raw]


def usable_points(obj):
    """Indices of the points that are in the shape, in ``Vertex`` name order."""
    return _shape_indices(obj, "Point")


def vertex_name(obj, point):
    """The ``Vertex<n>`` name of the point at index *point*, or ``None``.

    A construction point is not part of the shape, so it has no name either;
    the panel still picks it, and it is still solved.
    """
    rows = usable_points(obj)
    if point not in rows:
        return None
    return "Vertex{}".format(rows.index(point) + 1)


def point_of_vertex(obj, index):
    """The point index the 0-based vertex *index* names, or ``None``."""
    rows = usable_points(obj)
    if not 0 <= index < len(rows):
        return None
    return rows[index]


def _set_arcs(obj, triples, flags=None, groups=None):
    """Write arcs back, adding the property to sketches made before it existed.

    Every write goes through here: a document saved before arcs were a property
    has no ``Arcs`` at all, and assigning it directly would raise in the middle
    of a fillet, after the corner had already been cut.  *flags* are the
    construction flags of the arcs, one per triple; *groups* are their group
    ids, one per triple.  A missing list keeps the ids already there, padded
    with ungrouped entries for added arcs.
    """
    if not hasattr(obj, "Arcs"):
        Sketch3D._add_properties(obj)
    values = []
    for triple in triples:
        values.extend(int(index) for index in triple)
    obj.Arcs = values
    if flags is None:
        flags = construction(obj, "Arc")
    _write_construction(obj, "Arc", list(flags)[: len(triples)])
    if groups is None:
        groups = group_membership(obj, "Arc")
    _write_group_membership(obj, "Arc", list(groups)[: len(triples)])


def _set_circles(obj, entries, normals=None, flags=None, groups=None):
    """Write circles back, adding their properties to an older sketch.

    Every write goes through here, like ``_set_arcs``: a document saved before
    circles existed has no ``Circles`` property at all, and assigning it
    directly would raise in the middle of an edit.  *normals* are one normal per
    entry; without them the circles keep the normals they have.  *flags* are the
    construction flags, one per entry; *groups* are their group ids.
    """
    if not hasattr(obj, "Circles") or not hasattr(obj, "CircleNormals"):
        Sketch3D._add_properties(obj)
    values = []
    for centre, rim in entries:
        values.extend((int(centre), int(rim)))
    obj.Circles = values
    if normals is None:
        normals = circle_normals(obj)
    packed = []
    for index in range(len(entries)):
        normal = normals[index] if index < len(normals) else (0.0, 0.0, 1.0)
        packed.append(App.Vector(*(float(c) for c in normal)))
    obj.CircleNormals = packed
    if flags is None:
        flags = construction(obj, "Circle")
    _write_construction(obj, "Circle", list(flags)[: len(entries)])
    if groups is None:
        groups = group_membership(obj, "Circle")
    _write_group_membership(obj, "Circle", list(groups)[: len(entries)])


def _set_bsplines(obj, entries, flags=None, groups=None):
    """Write B-spline definitions back, adding their properties to an older sketch.

    *flags* are the construction flags, one per curve; *groups* are their
    rigid-group ids.  Definitions are copied, so an undo snapshot never shares
    its lists with a later edit.
    """
    if not hasattr(obj, "BSplines"):
        Sketch3D._add_properties(obj)
    cleaned = [copy.deepcopy(entry) if isinstance(entry, dict) else {} for entry in entries]
    obj.BSplines = cleaned
    if flags is None:
        flags = construction(obj, "BSpline")
    _write_construction(obj, "BSpline", list(flags)[: len(cleaned)])
    if groups is None:
        groups = group_membership(obj, "BSpline")
    _write_group_membership(obj, "BSpline", list(groups)[: len(cleaned)])


def segment_angle(obj, first, second):
    """The angle two segments make at the point they share.

    Returns ``(degrees, corner, other_a, other_b)`` - see
    :func:`geometry.corner_angle` - or ``None`` when the two segments do not
    meet at exactly one point, in which case there is no corner to measure.
    """
    pairs = segments(obj)
    if not (0 <= first < len(pairs) and 0 <= second < len(pairs)):
        return None
    return geometry.corner_angle(obj.Points, pairs[first], pairs[second])


def segment_corner(obj, first, second):
    """The angle two segments make at a construction point on both their lines.

    A fillet or chamfer that keeps its corner trims the arms away from it, so
    they no longer share the corner point: it stays as construction, held on
    each arm's endless line by an ``OnSegment`` row.  The angle the legs make
    there is what that reshape's ``Angle`` row is measured at, and what the
    panel should offer when the two trimmed arms are picked.  Returns
    ``(degrees, corner, other_a, other_b)`` like :func:`segment_angle`, or
    ``None`` when no such point holds both lines.  An arm whose two ends lie on
    opposite sides of the point runs through it and has no one direction to
    read, so it is refused rather than guessed at.
    """
    pairs = segments(obj)
    if not (0 <= first < len(pairs) and 0 <= second < len(pairs)):
        return None
    points = [tuple(float(value) for value in point) for point in obj.Points]
    on_line = {}
    for row in constraints_of(obj):
        if row.get("type") != "OnSegment":
            continue
        refs = list(row.get("refs") or [])
        if len(refs) != 2:
            continue
        try:
            point, segment = int(refs[0]), int(refs[1])
        except (TypeError, ValueError):
            continue
        if segment in (first, second):
            on_line.setdefault(segment, set()).add(point)
    shared = on_line.get(first, set()) & on_line.get(second, set())
    for corner in sorted(shared):
        if not 0 <= corner < len(points):
            continue
        if corner in pairs[first] or corner in pairs[second]:
            continue
        if not is_construction(obj, "Point", corner):
            continue
        here = points[corner]
        far = []
        for segment in (first, second):
            start, end = pairs[segment]
            from_start = geometry.sub(points[start], here)
            from_end = geometry.sub(points[end], here)
            if geometry.dot(from_start, from_end) < 0.0:
                far = []
                break
            far.append(
                end
                if geometry.length(from_end) >= geometry.length(from_start)
                else start
            )
        if len(far) != 2:
            continue
        if min(
            geometry.length(geometry.sub(points[far[0]], here)),
            geometry.length(geometry.sub(points[far[1]], here)),
        ) < 1e-12:
            continue
        degrees = math.degrees(
            geometry.angle_between(
                geometry.sub(points[far[0]], here),
                geometry.sub(points[far[1]], here),
            )
        )
        return degrees, corner, far[0], far[1]
    return None


def segment_direction_angle(obj, first, second):
    """The angle between two segments' directions, in degrees, or ``None``.

    A segment's direction runs from its first point to its second.  Two
    segments that share a point have a corner instead, which is what
    :func:`segment_angle` measures; this is the angle an Angle constraint holds
    two lines without a common endpoint to, whether or not the row also aims
    them at one point.
    """
    pairs = segments(obj)
    if not (0 <= first < len(pairs) and 0 <= second < len(pairs)):
        return None
    pair_a = pairs[first]
    pair_b = pairs[second]
    away_a = geometry.sub(obj.Points[pair_a[1]], obj.Points[pair_a[0]])
    away_b = geometry.sub(obj.Points[pair_b[1]], obj.Points[pair_b[0]])
    if min(geometry.length(away_a), geometry.length(away_b)) < 1e-12:
        return None
    return math.degrees(geometry.angle_between(away_a, away_b))


def find_constraints(obj, kind, refs):
    """Indices of every constraint of *kind* over exactly *refs*.

    The order of the references counts, so the same kind over other points is
    ignored; :func:`set_plane_distance` owns the one-distance-per-point rule
    that needs this.
    """
    refs = list(refs)
    return [
        index
        for index, constraint in enumerate(constraints_of(obj))
        if constraint.get("type") == kind
        and list(constraint.get("refs") or []) == refs
    ]


def symmetric_exists(obj, refs):
    """Whether a Symmetric constraint already mirrors those two about that one.

    Which of the mirrored pair was picked first says nothing, so the reverse
    order is the same constraint and is not added a second time.
    """
    first, second, centre = refs
    for constraint in constraints_of(obj):
        if constraint.get("type") != "Symmetric":
            continue
        existing = list(constraint.get("refs") or [])
        if len(existing) != 3 or existing[2] != centre:
            continue
        if {existing[0], existing[1]} == {first, second}:
            return True
    return False


def symmetric_line_exists(obj, points, line):
    """Whether those two points are already mirrored about that segment.

    Which of the mirrored pair was picked first says nothing, and the mirror
    is the same whichever way the segment was drawn, so only the pair as a set
    and the segment index count.
    """
    first, second = points
    for constraint in constraints_of(obj):
        if constraint.get("type") != "SymmetricLine":
            continue
        existing = list(constraint.get("refs") or [])
        if len(existing) != 2:
            continue
        try:
            same_line = int(constraint.get("line")) == int(line)
        except (TypeError, ValueError):
            continue
        if same_line and {existing[0], existing[1]} == {first, second}:
            return True
    return False


def symmetric_axis_exists(obj, points, axis):
    """Whether those two points are already mirrored about that global axis.

    Which of the mirrored pair was picked first says nothing, and the axis is
    the same whether it is given as a number or a name, so only the pair as a
    set and the axis count.
    """
    wanted = solver.axis_index({"axis": axis})
    if wanted is None:
        return False
    first, second = points
    for constraint in constraints_of(obj):
        if constraint.get("type") != "SymmetricAxis":
            continue
        existing = list(constraint.get("refs") or [])
        if len(existing) != 2:
            continue
        if solver.axis_index(constraint) != wanted:
            continue
        if {existing[0], existing[1]} == {first, second}:
            return True
    return False


def _remap_symmetric_line(constraint, point_map, segment_map):
    """Move a SymmetricLine row's point refs and mirror line, or drop it.

    *point_map* maps every old point index to its new one, or is ``None`` when
    the point indices did not change.  A missing mirrored point or mirror
    segment returns ``None``, which drops the row.  The origin is fixed and is
    kept as it is.
    """
    refs = list(constraint.get("refs") or [])
    if len(refs) != 2:
        return None
    try:
        mirrored = [int(ref) for ref in refs]
        line = int(constraint.get("line"))
    except (TypeError, ValueError):
        return None
    if line not in segment_map:
        return None
    if point_map is None:
        moved = mirrored
    else:
        moved = []
        for point in mirrored:
            if point == ORIGIN:
                moved.append(ORIGIN)
            elif point in point_map:
                moved.append(point_map[point])
            else:
                return None
    return dict(constraint, refs=moved, line=segment_map[line])


def size_row(obj, kind, index):
    """Index of the Radius or Diameter row on that element, or ``None``.

    A radius and a diameter are the same measurement, so an element has at most
    one of them: pressing the other button changes the row instead of adding a
    second size for the solver to average.
    """
    for row, constraint in enumerate(constraints_of(obj)):
        if constraint.get("type") not in SIZE_CONSTRAINTS:
            continue
        refs, kinds = _element_kinds(constraint, "Arc")
        if len(refs) != 1 or len(kinds) != 1:
            continue
        try:
            if kinds[0] == kind and int(refs[0]) == int(index):
                return row
        except (TypeError, ValueError):
            continue
    return None


def set_size_constraint(obj, index, kind, value, keep_expression_property=False):
    """Make constraint *index* a Radius or Diameter of the given value.

    Pressing Radius on an element that already has a Diameter (or the other way
    round) changes the row's type and number, so the element keeps one size.
    """
    if kind not in SIZE_CONSTRAINTS:
        return False
    constraints = constraints_of(obj)
    if not 0 <= index < len(constraints):
        return False
    number = float(value)
    if not math.isfinite(number) or number <= 0.0:
        return False
    updated = dict(constraints[index], type=kind, value=number)
    updated.pop("expression", None)
    prop = updated.get("expression_property") if keep_expression_property else None
    if prop:
        try:
            obj.clearExpression(prop)
        except Exception:
            pass
        try:
            setattr(obj, prop, number)
        except Exception:
            pass
    else:
        updated.pop("expression_property", None)
    constraints[index] = updated
    _set_constraints(obj, constraints)
    return True


def _element_kinds(constraint, default="Segment"):
    """A row's element references and the kind of each, the kinds defaulted.

    ``refs`` mean element indices rather than point indices, so ``kinds`` says
    which list each one is in.  A row without it, or with a mismatched list, is
    the *default* kind: two segments for a Tangent, one arc for a size.
    """
    refs = list(constraint.get("refs") or [])
    kinds = list(constraint.get("kinds") or [])
    if len(kinds) != len(refs):
        kinds = [default] * len(refs)
    return refs, kinds


def tangent_corners(obj, constraint):
    """The two points at a Tangent or PerpendicularJoint's joint, or ``None``.

    A shared point gives the same point twice; two separate points joined by a
    Coincident give one point on each element.  The row has one joint only when
    exactly one of those holds, so a pair that does not meet, shares both ends,
    or has more than one Coincident pair gives ``None``.
    """
    pair = solver.joint_pair(
        segments(obj), arcs(obj), constraints_of(obj), constraint
    )
    if pair is None:
        return None
    return pair[2], pair[3]


def tangent_corner(obj, constraint):
    """One point a joint row acts at, or ``None``.

    A shared joint has one point; a Coincident pair has two, and this returns
    the first element's.  Use :func:`tangent_corners` when both matter.
    """
    corners = tangent_corners(obj, constraint)
    return None if corners is None else corners[0]


def _tangent_kinds(constraint):
    """A Tangent's references and the kind of each, kinds defaulted.

    A row without kinds is two segments, the way the panel writes a segment
    pair.
    """
    return _element_kinds(constraint, "Segment")


def tangent_element_pair(constraint):
    """The two ``(kind, index)`` elements a Tangent names, or ``None``.

    A Tangent names segments, arcs and circles.  A missing ``kinds`` list is two
    segments, the way a row saved by an older panel reads.
    """
    refs, kinds = _tangent_kinds(constraint)
    if len(refs) != 2 or len(kinds) != 2:
        return None
    pair = []
    for ref, kind in zip(refs, kinds):
        kind = str(kind)
        if kind not in ("Segment", "Arc", "Circle"):
            return None
        try:
            pair.append((kind, int(ref)))
        except (TypeError, ValueError):
            return None
    return tuple(pair)


def tangent_uses_circles(constraint):
    """Whether a Tangent names a circle, so it is measured on shapes."""
    pair = tangent_element_pair(constraint)
    return bool(pair) and any(kind == "Circle" for kind, _index in pair)


def tangent_mode(obj, constraint):
    """The external or internal branch of a circle Tangent.

    A line and a circle have one branch, so this is ``None``.  Two round
    elements start on the branch nearest the geometry they have now, or keep a
    mode already stored on the row.
    """
    entries = circles(obj)
    normals = circle_normals(obj)
    rows = [
        (centre, rim, normals[index])
        for index, (centre, rim) in enumerate(entries)
    ]
    return solver.tangent_mode(list(obj.Points), arcs(obj), rows, constraint)


def tangent_remote_problem(obj, constraint):
    """A message when a circle Tangent has no shape to use, or ``None``.

    A dangling reference is skipped like every other stale row.  A line with no
    length, or an arc or circle with no radius, cannot be measured.  Two circles
    also have to lie in parallel planes: a tangent pair shares one plane, and a
    circle's plane only turns with the pair, so two that face different ways
    have no one plane to share.
    """
    pair = tangent_element_pair(constraint)
    if pair is None or not any(kind == "Circle" for kind, _index in pair):
        return None
    pairs = segments(obj)
    triples = arcs(obj)
    entries = circles(obj)
    for kind, index in pair:
        if kind == "Segment":
            if not 0 <= index < len(pairs):
                return None
            start, end = pairs[index]
            try:
                span = geometry.length(
                    geometry.sub(tuple(obj.Points[end]), tuple(obj.Points[start]))
                )
            except (IndexError, TypeError):
                return None
            if span < 1e-12:
                return (
                    "A line has no length, so it has no tangent. Move a point "
                    "first."
                )
            continue
        if kind == "Arc":
            if not 0 <= index < len(triples):
                return None
        elif not 0 <= index < len(entries):
            return None
        if element_radius(obj, kind, index) is not None:
            continue
        if kind == "Arc":
            reason = "its three points are in a line"
        else:
            reason = "its rim point sits on its centre"
        return (
            "That {} has no radius ({}), so it cannot be tangent. Move a "
            "point first.".format("arc" if kind == "Arc" else "circle", reason)
        )
    if all(kind == "Circle" for kind, _index in pair):
        normals = [element_normal(obj, "Circle", index) for _kind, index in pair]
        if all(normal is not None for normal in normals):
            if geometry.length(geometry.cross(normals[0], normals[1])) > 1e-6:
                return (
                    "Two circles in different planes have to start in one "
                    "plane: draw them in the same plane first. Once they "
                    "touch, the shared plane turns with them."
                )
    return None


def _tangent_planes_are_one(obj, constraint):
    """Whether both round elements of a Tangent lie in one plane.

    A tangent pair shares one plane, so this is normally true and the row says
    outside or inside.  A drag may still hold the two planes apart for a moment
    - the panel refuses to add the row that way, but a solve can leave it so -
    and then neither word is true, so the row leaves it out rather than calling
    a leaning pair "inside".  A malformed row, one with a segment, or an element
    with no plane answers true, which keeps the plain wording.
    """
    pair = tangent_element_pair(constraint)
    if pair is None:
        return True
    normals = []
    for kind, index in pair:
        if kind == "Segment":
            return True
        normal = element_normal(obj, kind, index)
        if normal is None:
            return True
        try:
            normals.append(geometry.unit(tuple(normal)))
        except (TypeError, ValueError):
            return True
    if len(normals) != 2:
        return True
    return abs(float(geometry.dot(normals[0], normals[1]))) > 1.0 - 1e-6


def tangent_has_no_direction(obj, constraint):
    """Whether either element of a Tangent has no direction at its joint.

    A segment of no length runs nowhere, and an arc whose three points are in a
    line has no circle to leave along, so neither has a tangent at the joint.
    The solve can only report that the constraint cannot act, so the panel
    refuses such a pair when it is made - through the solver's own rule, so the
    refusal and its report always agree.
    """
    return solver.tangent_has_no_direction(
        list(obj.Points),
        segments(obj),
        arcs(obj),
        constraint,
        constraints_of(obj),
    )


def _tangent_elements(obj, constraint):
    """The point indices of a Tangent's two elements, or ``None``.

    A reference that no longer resolves means the element it named was deleted,
    so there is nothing left to be tangent to and the constraint is skipped.
    """
    refs, kinds = _tangent_kinds(constraint)
    if len(refs) != 2:
        return None
    pairs = segments(obj)
    triples = arcs(obj)
    found = []
    for ref, kind in zip(refs, kinds):
        try:
            number = int(ref)
        except (TypeError, ValueError):
            return None
        if kind == "Arc":
            if not 0 <= number < len(triples):
                return None
            found.append(tuple(triples[number]))
        elif kind == "Segment":
            if not 0 <= number < len(pairs):
                return None
            found.append(tuple(pairs[number]))
        else:
            return None
    return found


def _remap_element(constraint, maps):
    """*constraint* with its element references shifted, or ``None`` when one went.

    *maps* holds, per kind, the old element index of each element that stayed
    and where it moved to; a missing entry is an element that was deleted.  A
    Tangent, Radius or Diameter row goes when any element it names goes.  An
    EqualLength or EqualRadius row keeps the elements that stayed, as long as
    two are left, so removing one of three equal elements does not free the
    others.
    """
    default = (
        "Arc"
        if constraint.get("type") in SIZE_CONSTRAINTS + ("EqualRadius", "ArcMid")
        else "Segment"
    )
    refs, kinds = _element_kinds(constraint, default)
    mapped = []
    mapped_kinds = []
    missing = False
    for kind, ref in zip(kinds, refs):
        table = maps.get(kind) or {}
        if ref not in table:
            missing = True
            continue
        mapped.append(table[ref])
        mapped_kinds.append(kind)
    if constraint.get("type") in ("EqualLength", "EqualRadius"):
        if len(mapped) < 2:
            return None
        return dict(constraint, refs=mapped, kinds=list(mapped_kinds))
    if missing:
        return None
    return dict(constraint, refs=mapped, kinds=list(mapped_kinds))


def _remap_segment_constraint(constraint, mapping):
    """*constraint* with its segment references shifted, or ``None``.

    A Parallel, Angle or other row between segments goes when one it names goes.
    """
    refs = list(constraint.get("refs") or [])
    if any(ref not in mapping for ref in refs):
        return None
    return dict(constraint, refs=[mapping[ref] for ref in refs])


def tangent_exists(obj, refs, kinds):
    """Whether the same two elements already have a Tangent, either way round."""
    wanted = sorted(zip(kinds, refs))
    for constraint in constraints_of(obj):
        if constraint.get("type") != "Tangent":
            continue
        existing, existing_kinds = _tangent_kinds(constraint)
        if sorted(zip(existing_kinds, existing)) == wanted:
            return True
    return False


def collinear_exists(obj, refs):
    """Whether the same two segments already have a Collinear row, either way."""
    try:
        wanted = sorted(int(ref) for ref in refs)
    except (TypeError, ValueError):
        return False
    for constraint in constraints_of(obj):
        if constraint.get("type") != "Collinear":
            continue
        try:
            existing = sorted(
                int(ref) for ref in list(constraint.get("refs") or [])
            )
        except (TypeError, ValueError):
            continue
        if existing == wanted:
            return True
    return False


def _equal_keys(constraint, kind):
    """The element keys an equality row holds, in order, without duplicates.

    An EqualLength row names segments, arcs or circles with ``kinds``, which
    default to segments; an EqualRadius row names arcs and circles with
    ``kinds``, which default to arcs.  Malformed references are left out so one
    bad row cannot hide a good one.
    """
    if kind not in ("EqualLength", "EqualRadius"):
        return []
    default = "Segment" if kind == "EqualLength" else "Arc"
    allowed = (
        ("Segment", "Arc", "Circle")
        if kind == "EqualLength"
        else ("Arc", "Circle")
    )
    refs, kinds = _element_kinds(constraint, default)
    keys = []
    for element, ref in zip(kinds, refs):
        element = str(element)
        if element not in allowed:
            continue
        try:
            key = (element, int(ref))
        except (TypeError, ValueError):
            continue
        if key not in keys:
            keys.append(key)
    return keys


def _equal_roots(obj, kind):
    """The equality groups of *kind*: each element key mapped to its group root."""
    parent = {}

    def find(key):
        parent.setdefault(key, key)
        root = key
        while parent[root] != root:
            root = parent[root]
        while parent[key] != root:
            nxt = parent[key]
            parent[key] = root
            key = nxt
        return root

    for constraint in constraints_of(obj):
        if constraint.get("type") != kind:
            continue
        keys = _equal_keys(constraint, kind)
        if len(keys) < 2:
            continue
        root = find(keys[0])
        for key in keys[1:]:
            other = find(key)
            if other != root:
                parent[other] = root
    return {key: find(key) for key in list(parent)}


def equal_selection_parts(obj, kind, keys):
    """One selected key per group of elements already held equal, in order.

    *kind* is ``"EqualLength"`` or ``"EqualRadius"`` and *keys* are
    ``("Segment", index)``, ``("Arc", index)`` and ``("Circle", index)``
    pairs.  Elements already joined by equality rows are one group, so a
    large selection that
    overlaps an old row only needs one representative from that group: a new
    row over the parts adds one condition per new group and never repeats a
    condition the sketch already holds.  Duplicate keys are dropped.  A result
    of one key means the whole selection is already equal.
    """
    if kind not in ("EqualLength", "EqualRadius"):
        return []
    wanted = []
    for key in keys:
        if key not in wanted:
            wanted.append(key)
    roots = _equal_roots(obj, kind)
    seen = set()
    parts = []
    for key in wanted:
        root = roots.get(key, key)
        if root in seen:
            continue
        seen.add(root)
        parts.append(key)
    return parts


def _aim_available(obj, first_index, second_index, ignore=None):
    """Whether two segments are free enough for an angle to aim them.

    The aim moves both endless lines, so it is given only to a pair that is
    otherwise on its own: they do not share a point, none of their four points
    belongs to another segment, arc or circle, and no other segment constraint
    (or mirror line) names either of them.  A pair already in a chain keeps the
    direction-only angle, so adding an angle to a chain does not force the
    chain into a loop.  *ignore* is a row to skip, for checking an old row that
    is already in the list.
    """
    pairs = segments(obj)
    try:
        first = pairs[first_index]
        second = pairs[second_index]
    except (IndexError, TypeError):
        return False
    if set(first) & set(second):
        return False
    points = set(first) | set(second)
    for index, pair in enumerate(pairs):
        if index in (first_index, second_index):
            continue
        if points & set(pair):
            return False
    for triple in arcs(obj):
        if points & set(triple):
            return False
    for pair in circles(obj):
        if points & set(pair):
            return False
    named = {first_index, second_index}
    for row, constraint in enumerate(constraints_of(obj)):
        if row == ignore:
            continue
        kind = constraint.get("type")
        refs = list(constraint.get("refs") or [])
        if kind in ("Angle", "Perpendicular", "Parallel", "Collinear"):
            candidates = refs
        elif kind == "EqualLength":
            refs, kinds = _element_kinds(constraint, "Segment")
            candidates = [
                ref
                for element_kind, ref in zip(kinds, refs)
                if str(element_kind) == "Segment"
            ]
        elif kind == "Tangent":
            kinds = list(constraint.get("kinds") or ())
            candidates = [
                ref
                for offset, ref in enumerate(refs)
                if (kinds[offset] if offset < len(kinds) else "Segment")
                == "Segment"
            ]
        elif kind == "SymmetricLine":
            candidates = [constraint.get("line")]
        else:
            continue
        for ref in candidates:
            try:
                if int(ref) in named:
                    return False
            except (TypeError, ValueError):
                continue
    return True


def _tangent_skips_sense(constraint, constraints):
    """Whether a Tangent belongs to a fillet arc.

    A fillet already has its own Radius and ArcMid rows and may be unfolded
    back to the short way after a solve; a stored tangent side would fight
    that repair.  Other tangent arcs keep the side they were drawn on.
    """
    fillet_arcs = set()
    for row in constraints:
        if row.get("type") != "Radius" or not row.get("fillet"):
            continue
        kinds = list(row.get("kinds") or ())
        for offset, ref in enumerate(row.get("refs") or ()):
            kind = kinds[offset] if offset < len(kinds) else "Arc"
            if str(kind) != "Arc":
                continue
            try:
                fillet_arcs.add(int(ref))
            except (TypeError, ValueError):
                continue
    if not fillet_arcs:
        return False
    kinds = list(constraint.get("kinds") or ())
    for offset, ref in enumerate(constraint.get("refs") or ()):
        kind = kinds[offset] if offset < len(kinds) else "Segment"
        if str(kind) != "Arc":
            continue
        try:
            if int(ref) in fillet_arcs:
                return True
        except (TypeError, ValueError):
            continue
    return False


def _migrate_tangent_senses(obj):
    """Give older joint Tangent rows the side their arcs meet on.

    A row saved before ``sense`` existed has no way to tell an arc meeting its
    neighbour on one side of the tangent line from the arc turned inside out.
    The side is read once from the geometry the file was saved with, so every
    later solve and drag keeps that branch.
    """
    constraints = constraints_of(obj)
    if not any(
        constraint.get("type") == "Tangent"
        and constraint.get("sense") not in (-1, 1)
        and not _tangent_skips_sense(constraint, constraints)
        for constraint in constraints
    ):
        return False
    points = [tuple(float(value) for value in point) for point in obj.Points]
    segments = list(obj.Segments)
    arc_rows = arcs(obj)
    changed = False
    for index, constraint in enumerate(constraints):
        if constraint.get("type") != "Tangent":
            continue
        if constraint.get("sense") in (-1, 1):
            continue
        if _tangent_skips_sense(constraint, constraints):
            continue
        sense = solver.tangent_sense(
            points, segments, arc_rows, constraints, constraint
        )
        if sense in (-1, 1):
            constraints[index] = dict(constraint, sense=sense)
            changed = True
    if changed:
        _set_constraints(obj, constraints)
    return changed


def _migrate_aims(obj):
    """Give an older free pair's Angle or Perpendicular the aim flag.

    Rows saved before the aim existed have no flag.  A row between two
    free-standing segments is the case the aim is for, so it gets the flag
    once; a row already tied into other geometry keeps the directions only.
    """
    constraints = constraints_of(obj)
    changed = False
    for index, constraint in enumerate(constraints):
        if constraint.get("type") not in ("Angle", "Perpendicular"):
            continue
        if "meet" in constraint:
            continue
        refs = list(constraint.get("refs") or [])
        if len(refs) != 2:
            continue
        try:
            first, second = int(refs[0]), int(refs[1])
        except (TypeError, ValueError):
            continue
        if (
            first != second
            and _aim_available(obj, first, second, ignore=index)
        ):
            constraints[index] = dict(constraint, meet=True)
            changed = True
    if changed:
        _set_constraints(obj, constraints)


def _migrate_kept_corner_angles(obj):
    """Give an older kept corner's Angle row the corner it is measured at.

    A fillet that kept the corner used to leave the row between the two arms
    with no corner point on it.  After the trim the arms no longer share that
    point, so a solve read the angle between their stored directions, which is
    the supplement of the angle the corner has: the sketch then reported a
    conflict and lost its green state.  Such a row is recognized by the point
    the fillet holds on both arm lines, by its being construction, and by its
    value being the angle at that point and not the angle between the
    directions.  It gets the corner back, so it solves as it did before the
    fillet; nothing else is changed.
    """
    constraints = constraints_of(obj)
    pairs = segments(obj)
    points = [tuple(float(value) for value in point) for point in obj.Points]
    changed = False
    for index, constraint in enumerate(constraints):
        if constraint.get("type") != "Angle" or "corner" in constraint:
            continue
        refs = list(constraint.get("refs") or [])
        if len(refs) != 2:
            continue
        try:
            first, second = int(refs[0]), int(refs[1])
            value = float(constraint.get("value"))
        except (TypeError, ValueError):
            continue
        if not (0 <= first < len(pairs) and 0 <= second < len(pairs)):
            continue
        if set(pairs[first]) & set(pairs[second]):
            continue  # measured at a joint already
        kept = segment_corner(obj, first, second)
        if kept is None:
            continue
        corner_angle, corner, _other_a, _other_b = kept
        start_a, end_a = pairs[first]
        start_b, end_b = pairs[second]
        direction_a = geometry.sub(points[end_a], points[start_a])
        direction_b = geometry.sub(points[end_b], points[start_b])
        if min(geometry.length(direction_a), geometry.length(direction_b)) < 1e-12:
            continue
        direction_angle = math.degrees(
            geometry.angle_between(direction_a, direction_b)
        )
        if (
            abs(corner_angle - value) <= 1e-3
            and abs(direction_angle - value) > 1e-3
        ):
            constraints[index] = dict(constraint, corner=corner)
            changed = True
    if changed:
        _set_constraints(obj, constraints)
    return changed


def auto_remove_redundants(obj):
    """Whether a new constraint the sketch already holds goes away at once."""
    return bool(getattr(obj, REDUNDANT_PROPERTY, REDUNDANT_DEFAULT))


def set_auto_remove_redundants(obj, flag=True):
    """Turn the auto-remove option on or off, saving it on the sketch."""
    if not hasattr(obj, REDUNDANT_PROPERTY):
        return
    setattr(obj, REDUNDANT_PROPERTY, bool(flag))


def _solver_circles(obj):
    """The circle rows a solve reads: centre, rim point and plane normal."""
    return [
        (centre, rim, normal)
        for (centre, rim), normal in zip(circles(obj), circle_normals(obj))
    ]


def _repeats_a_constraint(obj, constraints, index):
    """Whether constraint *index* adds nothing the other rows do not hold."""
    return solver.constraint_adds_nothing(
        [tuple(point) for point in obj.Points],
        list(obj.Segments),
        _mark_grouped_helix_constraints(obj, constraints),
        index,
        plane_origin=tuple(obj.PlaneOrigin),
        plane_normal=tuple(obj.PlaneNormal),
        arcs=arcs(obj),
        circles=_solver_circles(obj),
    )


def _mark_removed_redundant(obj):
    """Tell the next solve that this edit dropped a redundant constraint."""
    proxy = getattr(obj, "Proxy", None)
    note = getattr(proxy, "note_redundant_removal", None)
    if note is not None:
        note()


def _take_removed_redundants(obj):
    """How many redundant constraints this edit dropped, and reset the count."""
    proxy = getattr(obj, "Proxy", None)
    taker = getattr(proxy, "take_removed_redundants", None)
    return int(taker()) if taker is not None else 0


def add_constraint(obj, constraint):
    """Append a constraint dictionary and return its index, or ``None``.

    A new Angle or Perpendicular between two free-standing segments also aims
    them at one point: the row gets ``meet``.  A pair already tied into other
    geometry holds only its directions, so a chain of angles is not forced
    into a loop.

    With the sketch's auto-remove option on, a constraint that adds no direction
    the sketch does not already hold is not kept: it is dropped here and
    ``None`` is returned, so the next solve can say what happened.
    """
    constraint = dict(constraint)
    name = str(constraint.get("name") or "").strip()
    if name:
        constraint["name"] = validate_constraint_name(obj, name)
    if str(constraint.get("expression") or "").strip():
        if constraint.get("type") not in VALUE_CONSTRAINTS:
            raise ValueError("Only a valued constraint can have an expression.")
    if (
        constraint.get("type") in ("Angle", "Perpendicular")
        and "meet" not in constraint
    ):
        refs = list(constraint.get("refs") or [])
        if len(refs) == 2:
            try:
                first, second = int(refs[0]), int(refs[1])
            except (TypeError, ValueError):
                first = second = None
            if (
                first is not None
                and first != second
                and _aim_available(obj, first, second)
            ):
                constraint["meet"] = True
    constraints = constraints_of(obj)
    constraints.append(constraint)
    index = len(constraints) - 1
    if auto_remove_redundants(obj) and _repeats_a_constraint(obj, constraints, index):
        # The sketch already holds this measurement, so the row would only
        # repeat it.  Drop it here, as a 2D sketch with auto remove redundants
        # does; the solve names what happened.
        del constraints[index]
        _set_constraints(obj, constraints)
        _mark_removed_redundant(obj)
        return None
    expression = str(constraint.get("expression") or "").strip()
    if expression:
        try:
            evaluated = expressions.evaluate_expression(
                obj,
                expression,
                constraint.get("type"),
                constraints=constraints,
                ignore_index=index,
                pending_name=constraint.get("name"),
            )
        except ValueError:
            del constraints[index]
            _set_constraints(obj, constraints)
            raise
        if not _expression_value_allowed(constraint, evaluated):
            del constraints[index]
            _set_constraints(obj, constraints)
            raise ValueError(_expression_range_message(constraint, evaluated))
        constraint = dict(
            constraint,
            value=float(evaluated),
            expression=expressions.normalize_expression(obj, expression),
        )
        constraints[index] = constraint
    if (
        constraint.get("type") == "Tangent"
        and constraint.get("sense") not in (-1, 1)
        and not _tangent_skips_sense(constraint, constraints)
    ):
        sense = solver.tangent_sense(
            [tuple(float(value) for value in point) for point in obj.Points],
            list(obj.Segments),
            arcs(obj),
            constraints,
            constraint,
        )
        if sense in (-1, 1):
            constraint = dict(constraint, sense=sense)
            constraints[index] = constraint
    _set_constraints(obj, constraints)
    return index


def add_constraints(obj, rows, check_repeats=True):
    """Append several constraint dictionaries at once, and return their indices.

    The batch form of :func:`add_constraint` for a tool that adds a set of rows
    in one go, such as a fillet.  The rows are taken as they are given, so a tool
    that needs the Angle/Perpendicular aiming still calls :func:`add_constraint`.
    What the batch saves is the auto-remove check: the geometry does not change
    between these rows, so its Jacobian is built once for the whole batch
    instead of once per row.  Returns the index of each row that was kept.

    *check_repeats* is ``False`` for rows a tool built as part of the new
    shape, such as a fillet's Radius and Tangents.  They name elements that did
    not exist before the tool ran, so none of them can repeat a row the sketch
    already holds: dropping one would leave the new shape with a degree of
    freedom the tool meant to close.  The check stays on for a row that names
    older geometry, where a repeat is possible and worth dropping.
    """
    rows = [dict(row) for row in rows]
    if not rows:
        return []
    constraints = constraints_of(obj)
    used_names = [
        str(row.get("name") or "").strip()
        for row in constraints
        if isinstance(row, dict) and str(row.get("name") or "").strip()
    ]
    for row in rows:
        name = str(row.get("name") or "").strip()
        if name:
            checked = quantity.validate_constraint_name(name, used_names)
            row["name"] = checked
            used_names.append(checked)
        if str(row.get("expression") or "").strip():
            if row.get("type") not in VALUE_CONSTRAINTS:
                raise ValueError("Only a valued constraint can have an expression.")
    first = len(constraints)
    constraints.extend(rows)
    kept_rows = set(range(len(constraints)))
    if check_repeats and auto_remove_redundants(obj):
        repeated = set(
            solver.redundant_constraints(
                [tuple(point) for point in obj.Points],
                list(obj.Segments),
                _mark_grouped_helix_constraints(obj, constraints),
                plane_origin=tuple(obj.PlaneOrigin),
                plane_normal=tuple(obj.PlaneNormal),
                arcs=arcs(obj),
                circles=_solver_circles(obj),
            )
        )
        # Only the new rows go: an older row stays where the user put it.
        kept_rows -= {index for index in repeated if index >= first}
    moved = {}
    kept_constraints = []
    for index, constraint in enumerate(constraints):
        if index not in kept_rows:
            continue
        moved[index] = len(kept_constraints)
        kept_constraints.append(constraint)
    for index, constraint in enumerate(kept_constraints):
        if not isinstance(constraint, dict):
            continue
        expression = str(constraint.get("expression") or "").strip()
        if not expression:
            continue
        try:
            evaluated = expressions.evaluate_expression(
                obj,
                expression,
                constraint.get("type"),
                constraints=kept_constraints,
                ignore_index=index,
                pending_name=constraint.get("name"),
            )
        except ValueError:
            raise
        if not _expression_value_allowed(constraint, evaluated):
            raise ValueError(_expression_range_message(constraint, evaluated))
        kept_constraints[index] = dict(
            constraint,
            value=float(evaluated),
            expression=expressions.normalize_expression(obj, expression),
        )
    if any(
        constraint.get("type") == "Tangent"
        and constraint.get("sense") not in (-1, 1)
        and not _tangent_skips_sense(constraint, kept_constraints)
        for constraint in kept_constraints[first:]
    ):
        points = [tuple(float(value) for value in point) for point in obj.Points]
        segments = list(obj.Segments)
        arc_rows = arcs(obj)
        for index in range(first, len(kept_constraints)):
            constraint = kept_constraints[index]
            if constraint.get("type") != "Tangent":
                continue
            if constraint.get("sense") in (-1, 1):
                continue
            if _tangent_skips_sense(constraint, kept_constraints):
                continue
            sense = solver.tangent_sense(
                points, segments, arc_rows, kept_constraints, constraint
            )
            if sense in (-1, 1):
                kept_constraints[index] = dict(constraint, sense=sense)
    _set_constraints(obj, kept_constraints)
    for index in range(first, len(constraints)):
        if index not in kept_rows:
            _mark_removed_redundant(obj)
    return [moved[index] for index in range(first, len(constraints)) if index in moved]


def remove_constraint(obj, index):
    constraints = constraints_of(obj)
    if 0 <= index < len(constraints):
        del constraints[index]
        _set_constraints(obj, constraints)
        return True
    return False


#: Constraints that keep a single number, so they can be given a new value.
#: An OnPlane row keeps the point's signed distance from the sketch plane,
#: measured along the sketch normal, so 0 holds the point on the plane.
VALUE_CONSTRAINTS = (
    ("Distance", "Angle", "AxisDistance", "AngleAxis", "OnPlane", "ClockAngle")
    + tuple(solver.NORMAL_CONSTRAINTS)
    + tuple(solver.PLANE_DISTANCE)
    + SIZE_CONSTRAINTS
)


def set_constraint_value(obj, index, value, keep_expression_property=False):
    """Give constraint *index* a new value, keeping its type and references.

    Only :data:`VALUE_CONSTRAINTS` keep one number; a distance cannot be
    negative and a plane distance can.  Anything else returns ``False`` and
    changes nothing.
    """
    constraints = constraints_of(obj)
    if not 0 <= index < len(constraints):
        return False
    constraint = constraints[index]
    kind = constraint.get("type")
    if kind not in VALUE_CONSTRAINTS:
        return False
    number = float(value)
    if not math.isfinite(number):
        return False
    if (
        kind == "Distance" or kind == "AxisDistance" or kind in SIZE_CONSTRAINTS
    ) and number < 0.0:
        return False
    if kind in SIZE_CONSTRAINTS and number == 0.0:
        # A radius of nothing has no edge to hold, and no slope to grow from.
        return False
    updated = dict(constraint)
    updated["value"] = number
    updated.pop("expression", None)
    prop = updated.get("expression_property") if keep_expression_property else None
    if prop:
        try:
            obj.clearExpression(prop)
        except Exception:
            pass
        try:
            setattr(obj, prop, number)
        except Exception:
            pass
    else:
        updated.pop("expression_property", None)
    constraints[index] = updated
    _set_constraints(obj, constraints)
    return True


def _document_names(obj):
    names = []
    for attribute in ("Name", "Label"):
        value = str(getattr(obj, attribute, "") or "").strip()
        if value and value not in names:
            names.append(value)
    return names


def _external_reference_pattern(obj):
    names = _document_names(obj)
    if not names:
        return None
    alternatives = "|".join(
        re.escape(name) for name in sorted(names, key=len, reverse=True)
    )
    return re.compile(
        r"(?<![\w.>])(<<(?:{})>>|(?:{}))\.Constraints\.([A-Za-z_][A-Za-z0-9_]*)".format(
            alternatives, alternatives
        )
    )


def _rewrite_external_expression(obj, expression, old_name, new_name):
    pattern = _external_reference_pattern(obj)
    if pattern is None:
        return expression

    def replace(match):
        if match.group(2) == old_name:
            return match.group(1) + ".Constraints." + new_name
        return match.group(0)

    return pattern.sub(replace, expression)


def _external_expression_uses(obj, expression, old_name):
    pattern = _external_reference_pattern(obj)
    if pattern is None:
        return False
    return any(
        match.group(2) == old_name for match in pattern.finditer(expression)
    )


def _other_document_objects(obj):
    document = getattr(obj, "Document", None)
    if document is None:
        return []
    try:
        return [other for other in document.Objects if other is not obj]
    except Exception:
        return []


def _external_reference_sources(obj, old_name):
    sources = []
    for other in _other_document_objects(obj):
        rows = getattr(other, "Constraints", None)
        if isinstance(rows, list):
            for index, row in enumerate(rows):
                if not isinstance(row, dict):
                    continue
                expression = str(row.get("expression") or "").strip()
                if expression and _external_expression_uses(obj, expression, old_name):
                    sources.append(
                        "{} constraint {}".format(
                            getattr(other, "Name", "?"), index + 1
                        )
                    )
        try:
            entries = list(other.ExpressionEngine)
        except Exception:
            entries = []
        for entry in entries:
            try:
                path, expression = entry[0], entry[1]
            except Exception:
                continue
            if _external_expression_uses(obj, str(expression or ""), old_name):
                sources.append(
                    "{} {}".format(getattr(other, "Name", "?"), path)
                )
        try:
            get_used = getattr(other, "getUsedCells", None)
            get_contents = getattr(other, "getContents", None)
            if callable(get_used) and callable(get_contents):
                for cell in list(get_used() or []):
                    try:
                        contents = str(get_contents(cell) or "")
                    except Exception:
                        continue
                    if contents.startswith("=") and _external_expression_uses(
                        obj, contents, old_name
                    ):
                        sources.append(
                            "{} cell {}".format(
                                getattr(other, "Name", "?"), cell
                            )
                        )
        except Exception:
            pass
    return sources


def _rewrite_external_references(obj, old_name, new_name):
    if not old_name or not new_name or old_name == new_name:
        return 0
    changed = 0
    for other in _other_document_objects(obj):
        rows = getattr(other, "Constraints", None)
        if isinstance(rows, list):
            updated_rows = []
            rows_changed = False
            for row in rows:
                if not isinstance(row, dict):
                    updated_rows.append(row)
                    continue
                expression = str(row.get("expression") or "").strip()
                if not expression:
                    updated_rows.append(row)
                    continue
                rewritten = _rewrite_external_expression(
                    obj, expression, old_name, new_name
                )
                if rewritten == expression:
                    updated_rows.append(row)
                    continue
                candidate = dict(row, expression=rewritten)
                prop = candidate.get("expression_property")
                if prop:
                    try:
                        other.setExpression(prop, rewritten)
                    except Exception:
                        try:
                            expressions.bind_expression(
                                other,
                                candidate,
                                rewritten,
                                float(row.get("value") or 0.0),
                            )
                        except Exception:
                            updated_rows.append(row)
                            continue
                updated_rows.append(candidate)
                rows_changed = True
                changed += 1
            if rows_changed:
                try:
                    _set_constraints(other, updated_rows)
                except Exception:
                    pass
        try:
            entries = list(other.ExpressionEngine)
        except Exception:
            entries = []
        for entry in entries:
            try:
                path, expression = entry[0], entry[1]
            except Exception:
                continue
            text = str(expression or "")
            rewritten = _rewrite_external_expression(
                obj, text, old_name, new_name
            )
            if rewritten == text:
                continue
            try:
                other.setExpression(path, rewritten)
                changed += 1
            except Exception:
                pass
        try:
            get_used = getattr(other, "getUsedCells", None)
            get_contents = getattr(other, "getContents", None)
            set_cell = getattr(other, "set", None)
            if (
                callable(get_used)
                and callable(get_contents)
                and callable(set_cell)
            ):
                for cell in list(get_used() or []):
                    try:
                        contents = str(get_contents(cell) or "")
                    except Exception:
                        continue
                    if not contents.startswith("="):
                        continue
                    rewritten = _rewrite_external_expression(
                        obj, contents, old_name, new_name
                    )
                    if rewritten == contents:
                        continue
                    try:
                        set_cell(cell, rewritten)
                        changed += 1
                    except Exception:
                        pass
        except Exception:
            pass
    return changed


def constraint_name_in_use(obj, name, ignore_index=None):
    """Whether another local or external expression refers to *name*."""
    old_name = str(name or "").strip()
    if not old_name:
        return False
    for other_index, other in enumerate(constraints_of(obj)):
        if other_index == ignore_index or not isinstance(other, dict):
            continue
        expression = str(other.get("expression") or "").strip()
        if expression and old_name in expressions.local_reference_names(
            obj, expression
        ):
            return True
    return bool(_external_reference_sources(obj, old_name))


def set_constraint_name(obj, index, name):
    """Give constraint *index* a name, or clear it with an empty name.

    Other constraints' expressions that refer to the old name are rewritten to
    the new one, in this sketch and in other document objects and spreadsheet
    cells, so renaming a dimension does not break the formulas that use it.
    Clearing a name that an expression still uses is refused.  Returns ``True``
    when the row exists; an invalid or duplicate name raises ``ValueError``.
    """
    constraints = constraints_of(obj)
    if not 0 <= index < len(constraints):
        return False
    checked = validate_constraint_name(obj, name, ignore_index=index)
    constraint = constraints[index]
    old_name = str(constraint.get("name") or "").strip()
    if (
        old_name
        and not checked
        and constraint_name_in_use(obj, old_name, ignore_index=index)
    ):
        raise ValueError(
            "Cannot clear the name '{}': other expressions use it. "
            "Rename it instead.".format(old_name)
        )
    updated = dict(constraint)
    if checked:
        updated["name"] = checked
    else:
        updated.pop("name", None)
    constraints[index] = updated
    if old_name and checked and old_name != checked:
        for other_index, other in enumerate(constraints):
            if other_index == index or not isinstance(other, dict):
                continue
            expression = str(other.get("expression") or "").strip()
            if not expression:
                continue
            rewritten = expressions.rename_local_reference(
                obj, expression, old_name, checked
            )
            if not rewritten or rewritten == expression:
                continue
            candidate = dict(other)
            try:
                expressions.bind_expression(
                    obj,
                    candidate,
                    rewritten,
                    float(other.get("value") or 0.0),
                )
            except ValueError:
                continue
            constraints[other_index] = candidate
    _set_constraints(obj, constraints)
    if old_name and checked and old_name != checked:
        _rewrite_external_references(obj, old_name, checked)
    return True


def set_constraint_expression(obj, index, expression):
    """Drive constraint *index* with an expression, or clear it when empty.

    The expression is evaluated and checked before it is stored.  A hidden
    typed property carries it to FreeCAD's expression engine, so spreadsheet
    aliases, VarSet properties and other document objects recompute the sketch
    when they change.  Raises ``ValueError`` with a message for the user when
    the expression is invalid, cyclic or out of range.
    """
    constraints = constraints_of(obj)
    if not 0 <= index < len(constraints):
        return False
    constraint = constraints[index]
    kind = constraint.get("type")
    if kind not in VALUE_CONSTRAINTS:
        return False
    text = str(expression or "").strip()
    if not text:
        return clear_constraint_expression(obj, index)
    try:
        evaluated = expressions.evaluate_expression(
            obj,
            text,
            kind,
            constraints=constraints,
            ignore_index=index,
        )
    except ValueError as error:
        raise ValueError(str(error)) from None
    if not _expression_value_allowed(constraint, evaluated):
        raise ValueError(_expression_range_message(constraint, evaluated))
    updated = dict(constraint, value=float(evaluated))
    try:
        expressions.bind_expression(obj, updated, text, evaluated)
    except ValueError as error:
        raise ValueError(str(error)) from None
    constraints[index] = updated
    _set_constraints(obj, constraints)
    return True


def clear_constraint_expression(obj, index):
    """Remove the expression from constraint *index*, keeping its value."""
    constraints = constraints_of(obj)
    if not 0 <= index < len(constraints):
        return False
    updated = dict(constraints[index])
    updated.pop("expression", None)
    updated.pop("expression_property", None)
    constraints[index] = updated
    _set_constraints(obj, constraints)
    return True


def set_plane_distance(
    obj, kind, refs, value, index=None, keep_expression_property=False
):
    """Set the distance of *kind* from its plane for *refs* to *value*.

    A point has one distance from a plane, so a second constraint of the same
    kind on it is the same measurement twice; the solver could only average
    the two, which is how a -5 next to a 5 dropped the point back onto the
    plane.  The constraint kept is *index* when it is one of them, the first
    otherwise, and the rest are removed.  Returns the kept constraint's index
    afterwards, or ``None`` when *refs* has no such constraint.
    """
    rows = find_constraints(obj, kind, refs)
    if not rows:
        return None
    keep = index if index in rows else rows[0]
    if not set_constraint_value(
        obj, keep, value, keep_expression_property=keep_expression_property
    ):
        return None
    below = sum(1 for row in rows if row < keep)
    constraints = constraints_of(obj)
    for row in reversed(rows):
        if row != keep:
            del constraints[row]
    _set_constraints(obj, constraints)
    return keep - below


def plane_distance_normal(obj, kind):
    """Unit normal of the plane a plane-distance constraint measures from."""
    if kind == "OnPlane":
        return geometry.unit(tuple(float(c) for c in obj.PlaneNormal))
    axis = PLANE_AXES.get(PLANE_DISTANCE.get(kind))
    if axis is None:
        return None
    normal = [0.0, 0.0, 0.0]
    normal[axis] = 1.0
    return tuple(normal)


def set_circle_normals(obj, normals):
    """Write the plane normal of each circle, keeping its points and flags.

    A circle with a locked point keeps its normal: turning it would move locked
    geometry in 3D space.
    """
    entries = circles(obj)
    values = list(normals)[: len(entries)]
    locked = locked_points(obj)
    grouped = any(
        is_grouped(obj, "Circle", index)
        or any(
            point_group(obj, point)
            for point in [entries[index][0], entries[index][1]]
            + list(circle_points(obj, index))
        )
        for index in range(len(entries))
    )
    if locked or grouped:
        current = circle_normals(obj)
        while len(values) < len(entries):
            position = len(values)
            values.append(
                current[position]
                if position < len(current)
                else (0.0, 0.0, 1.0)
            )
        for index, (centre, rim) in enumerate(entries):
            affected = [centre, rim] + list(circle_points(obj, index))
            fixed = is_grouped(obj, "Circle", index) or any(
                point_group(obj, point) for point in affected
            )
            if fixed or any(point in locked for point in affected):
                values[index] = (
                    current[index]
                    if index < len(current)
                    else (0.0, 0.0, 1.0)
                )
    _set_circles(
        obj,
        entries,
        values,
        construction(obj, "Circle"),
        group_membership(obj, "Circle"),
    )


def align_curves_for_plane(obj, kind, arc_indices=(), circle_indices=()):
    """Turn selected arcs and circles to lie parallel to a distance plane.

    A plane distance holds every control point of an element at one signed
    distance from the plane, so the points of an arc or circle all lie in a
    plane parallel to it.  An arc or circle drawn in another plane would
    otherwise flatten or collapse as the solve moves its points; turning it
    rigidly about its centre keeps its radius and span and puts its plane in
    line.  A circle's stored normal turns with it, and its extra rim points
    turn too.  Returns how many elements turned.
    """
    normal = plane_distance_normal(obj, kind)
    if normal is None or geometry.length(normal) < 1e-12:
        return 0
    target = geometry.unit(normal)
    locked = locked_points(obj)
    moved = {}
    turned = 0
    triples = arcs(obj)
    for raw in dict.fromkeys(arc_indices):
        try:
            index = int(raw)
        except (TypeError, ValueError):
            continue
        if not 0 <= index < len(triples):
            continue
        triple = triples[index]
        if is_grouped(obj, "Arc", index) or any(
            point_group(obj, point) for point in triple
        ):
            continue
        if any(point in locked for point in triple):
            continue
        try:
            positions = [
                tuple(float(c) for c in obj.Points[point]) for point in triple
            ]
        except (IndexError, TypeError, ValueError):
            continue
        circle = geometry.circle_through(*positions)
        if circle is None:
            continue
        centre, radius = circle
        if radius < 1e-12:
            continue
        facing = geometry.unit(
            geometry.cross(
                geometry.sub(positions[1], positions[0]),
                geometry.sub(positions[2], positions[0]),
            )
        )
        if geometry.length(facing) < 1e-12:
            continue
        aimed = (
            target
            if geometry.dot(facing, target) >= 0.0
            else geometry.scale(target, -1.0)
        )
        if geometry.dot(facing, aimed) >= 1.0 - 1e-9:
            continue
        axis = geometry.unit(geometry.cross(facing, aimed))
        if geometry.length(axis) < 1e-12:
            continue
        angle = geometry.angle_between(facing, aimed)
        for point, position in zip(triple, positions):
            moved[int(point)] = geometry.add(
                centre,
                geometry.rotate(
                    geometry.sub(position, centre), axis, angle
                ),
            )
        turned += 1
    entries = circles(obj)
    normals = circle_normals(obj)
    normals_changed = False
    for raw in dict.fromkeys(circle_indices):
        try:
            index = int(raw)
        except (TypeError, ValueError):
            continue
        if not 0 <= index < len(entries):
            continue
        centre_index, rim_index = entries[index]
        affected_circle = [centre_index, rim_index] + list(
            circle_points(obj, index)
        )
        if is_grouped(obj, "Circle", index) or any(
            point_group(obj, point) for point in affected_circle
        ):
            continue
        if any(point in locked for point in affected_circle):
            continue
        facing = geometry.unit(normals[index])
        if geometry.length(facing) < 1e-12:
            continue
        aimed = (
            target
            if geometry.dot(facing, target) >= 0.0
            else geometry.scale(target, -1.0)
        )
        if geometry.dot(facing, aimed) >= 1.0 - 1e-9:
            continue
        axis = geometry.unit(geometry.cross(facing, aimed))
        if geometry.length(axis) < 1e-12:
            continue
        angle = geometry.angle_between(facing, aimed)
        try:
            centre = tuple(float(c) for c in obj.Points[centre_index])
        except (IndexError, TypeError, ValueError):
            continue
        points = [rim_index]
        points.extend(
            point for point in circle_points(obj, index) if point != rim_index
        )
        for point in dict.fromkeys(points):
            try:
                position = tuple(float(c) for c in obj.Points[point])
            except (IndexError, TypeError, ValueError):
                continue
            moved[int(point)] = geometry.add(
                centre,
                geometry.rotate(
                    geometry.sub(position, centre), axis, angle
                ),
            )
        normals[index] = aimed
        normals_changed = True
        turned += 1
    if moved:
        set_points(obj, moved)
    if normals_changed:
        set_circle_normals(obj, normals)
    return turned


def set_plane_distances(obj, kind, points, value, keep_expression_property=False):
    """Give every point in *points* the same distance from *kind*'s plane.

    Each point gets one row of *kind*: a row it already has is changed in
    place, with duplicates removed the way :func:`set_plane_distance` does,
    and a point without one gets a new row.  Invalid points and points at the
    fixed origin are skipped.  Returns how many points hold this distance.
    """
    if kind not in PLANE_DISTANCE and kind != "OnPlane":
        return 0
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0
    if not math.isfinite(number):
        return 0
    held = 0
    for point in dict.fromkeys(points):
        try:
            point = int(point)
        except (TypeError, ValueError):
            continue
        if point == ORIGIN or not 0 <= point < len(obj.Points):
            continue
        if find_constraints(obj, kind, [point]):
            if (
                set_plane_distance(
                    obj,
                    kind,
                    [point],
                    number,
                    keep_expression_property=keep_expression_property,
                )
                is not None
            ):
                held += 1
        else:
            constraint = {"type": kind, "refs": [point], "value": number}
            if add_constraint(obj, constraint) is not None:
                held += 1
    return held


def sketch_plane_distance(obj, position):
    """Signed distance of *position* from the sketch plane, along its normal.

    The normal is read as a direction, so the answer is a true length and the
    same number the solver holds an OnPlane row's value at.  A sketch whose
    normal has no length has no side to measure from, so the answer is zero.
    """
    offset = geometry.sub(position, obj.PlaneOrigin)
    return geometry.dot(offset, geometry.unit(obj.PlaneNormal))


def _element_uses_point(obj, index):
    """Whether a surviving element or helix uses *index*."""
    if any(index in pair for pair in segments(obj)):
        return True
    if any(index in triple for triple in arcs(obj)):
        return True
    if any(index in pair for pair in circles(obj)):
        return True
    for entry in ellipses(obj):
        if index in (entry.get("center"), entry.get("major"), entry.get("minor")):
            return True
    if any(index in (entry.get("poles") or []) for entry in bsplines(obj)):
        return True
    for entry in helices(obj):
        if not isinstance(entry, dict):
            continue
        for key in ("start_point", "end_point"):
            try:
                if int(entry.get(key)) == index:
                    return True
            except (TypeError, ValueError):
                continue
        if str(entry.get("kind") or "path") == "spiral":
            try:
                if int(entry.get("centre")) == index:
                    return True
            except (TypeError, ValueError):
                pass
    return False


def _drop_orphaned_points(obj, candidates):
    """Delete the points in *candidates* that no surviving geometry holds.

    A point stays when a surviving segment, arc or circle runs through it, or
    when a circle that stays still holds it on its rim with an OnCircle row, as
    a three-point circle holds its two extra rim points, or when a surviving
    segment or arc holds it with an OnSegment or OnArc row.  Every other
    constraint on a point that goes is removed with it: a Lock, a plane
    distance, an axis pin, a Coincident or a dimension does not keep a leftover
    dot.  Points are tried from the highest index down, so each removal leaves
    the indices still to try unchanged.  Returns how many points went.
    """
    wanted = set()
    for value in candidates:
        try:
            wanted.add(int(value))
        except (TypeError, ValueError):
            continue

    keep = {point for point in wanted if _element_uses_point(obj, point)}
    circle_count = len(circles(obj))
    segment_count = len(segments(obj))
    arc_count = len(arcs(obj))
    for constraint in constraints_of(obj):
        kind = constraint.get("type")
        refs = list(constraint.get("refs") or [])
        if len(refs) != 2:
            continue
        try:
            point, element = int(refs[0]), int(refs[1])
        except (TypeError, ValueError):
            continue
        # The elements of the deleted geometry are gone already, so any
        # element still here is one that stays and can keep its point.
        if point not in wanted:
            continue
        if kind == "OnCircle" and 0 <= element < circle_count:
            keep.add(point)
        elif kind == "OnSegment" and 0 <= element < segment_count:
            keep.add(point)
        elif kind == "OnArc" and 0 <= element < arc_count:
            keep.add(point)

    removed = 0
    for index in sorted(wanted - keep, reverse=True):
        if not 0 <= index < len(obj.Points):
            continue
        if delete_point(obj, index):
            removed += 1
    _drop_lone_group_centers(obj)
    return removed


def _drop_lone_group_centers(obj):
    """Remove a group's construction centre when it is the group's only member."""
    for entry in list(groups(obj)):
        group_id = entry["id"]
        if any(
            entry.get(key)
            for key in (
                "segments",
                "arcs",
                "circles",
                "ellipses",
                "helices",
                "bsplines",
            )
        ):
            continue
        points = list(entry.get("points") or ())
        if len(points) != 1:
            continue
        point = points[0]
        if is_construction(obj, "Point", point):
            delete_point(obj, point)


def delete_point(obj, index):
    """Delete a point plus every segment, arc, circle and constraint that used it."""
    points = list(obj.Points)
    if not 0 <= index < len(points):
        return False
    del points[index]

    triples = arcs(obj)
    point_flags = construction(obj, "Point")
    point_groups = group_membership(obj, "Point")
    segment_flags = construction(obj, "Segment")
    segment_groups = group_membership(obj, "Segment")
    arc_flags = construction(obj, "Arc")
    arc_groups = group_membership(obj, "Arc")

    kept_segments = []
    kept_segment_flags = []
    kept_segment_groups = []
    segment_map = {}  # old segment index -> its index after the removal
    for position, (start, end) in enumerate(segments(obj)):
        if index in (start, end):
            continue
        segment_map[position] = len(kept_segments) // 2
        kept_segment_flags.append(segment_flags[position])
        kept_segment_groups.append(segment_groups[position])
        kept_segments.append(_shift(start, index))
        kept_segments.append(_shift(end, index))

    kept_arcs = []
    kept_arc_flags = []
    kept_arc_groups = []
    arc_map = {}  # old arc index -> its index after the removal
    for position, triple in enumerate(triples):
        if index in triple:
            continue
        arc_map[position] = len(kept_arcs)
        kept_arcs.append(tuple(_shift(ref, index) for ref in triple))
        kept_arc_flags.append(arc_flags[position])
        kept_arc_groups.append(arc_groups[position])

    # The circles are rebuilt before the constraints are read, because a
    # Radius or Diameter on one of them has to follow the renumbering too.
    (
        kept_circles,
        kept_circle_normals,
        kept_circle_flags,
        kept_circle_groups,
        circle_map,
    ) = _circles_without_point(obj, index)

    ellipse_entries = ellipses(obj)
    ellipse_flags = construction(obj, "Ellipse")
    ellipse_groups = group_membership(obj, "Ellipse")
    kept_ellipses = []
    kept_ellipse_flags = []
    kept_ellipse_groups = []
    ellipse_map = {}
    dropped_ellipse_points = set()
    for position, entry in enumerate(ellipse_entries):
        try:
            refs = [int(entry.get(key)) for key in ("center", "major", "minor")]
        except (TypeError, ValueError, AttributeError):
            refs = []
        if index in refs:
            dropped_ellipse_points.update(point for point in refs if point != index)
            continue
        ellipse_map[position] = len(kept_ellipses)
        new_entry = copy.deepcopy(entry)
        for key in ("center", "major", "minor"):
            try:
                new_entry[key] = _shift(int(new_entry.get(key)), index)
            except (TypeError, ValueError):
                continue
        kept_ellipses.append(new_entry)
        if position < len(ellipse_flags):
            kept_ellipse_flags.append(ellipse_flags[position])
        if position < len(ellipse_groups):
            kept_ellipse_groups.append(ellipse_groups[position])

    bspline_entries = bsplines(obj)
    bspline_flags = construction(obj, "BSpline")
    bspline_groups = group_membership(obj, "BSpline")
    kept_bsplines = []
    kept_bspline_flags = []
    kept_bspline_groups = []
    dropped_bspline_poles = set()
    for position, entry in enumerate(bspline_entries):
        try:
            poles = [int(raw) for raw in entry.get("poles") or []]
        except (TypeError, ValueError):
            poles = []
        if index in poles:
            dropped_bspline_poles.update(pole for pole in poles if pole != index)
            continue
        new_entry = copy.deepcopy(entry)
        if poles:
            new_entry["poles"] = [_shift(pole, index) for pole in poles]
        kept_bsplines.append(new_entry)
        if position < len(bspline_flags):
            kept_bspline_flags.append(bspline_flags[position])
        if position < len(bspline_groups):
            kept_bspline_groups.append(bspline_groups[position])

    element_maps = {
        "Segment": segment_map,
        "Arc": arc_map,
        "Circle": circle_map,
        "Ellipse": ellipse_map,
    }
    kept_constraints = []
    for constraint in constraints_of(obj):
        named = _shift_corner(constraint, index)
        if named is None:
            # The row is measured at the point that goes.
            continue
        constraint = named
        kind = constraint.get("type")
        refs = list(constraint.get("refs") or [])
        if kind in SEGMENT_KINDS:
            # A segment the constraint used went with the point, and the ones
            # that stayed moved down a place.
            remapped = _remap_segment_constraint(constraint, segment_map)
            if remapped is None:
                continue
            constraint = remapped
            refs = list(constraint["refs"])
        elif kind in ELEMENT_CONSTRAINTS:
            # A Tangent, EqualLength or other element row names elements, so it
            # goes with the one that went and is renumbered with every element
            # that stayed.
            remapped = _remap_element(constraint, element_maps)
            if remapped is None:
                continue
            constraint = remapped
            refs = list(constraint["refs"])
        elif kind == "OnCircle":
            # A point-on-circle row names a point and a circle: it goes with
            # either of them, and follows the renumbering of both.
            if len(refs) != 2:
                continue
            try:
                point_ref, circle_ref = int(refs[0]), int(refs[1])
            except (TypeError, ValueError):
                continue
            if point_ref == index or circle_ref not in circle_map:
                continue
            refs = [_shift(point_ref, index), circle_map[circle_ref]]
        elif kind == "OnSegment":
            # A point-on-line row names a point and a segment: it goes with
            # either of them, and follows the renumbering of both.
            if len(refs) != 2:
                continue
            try:
                point_ref, segment_ref = int(refs[0]), int(refs[1])
            except (TypeError, ValueError):
                continue
            if point_ref == index or segment_ref not in segment_map:
                continue
            refs = [_shift(point_ref, index), segment_map[segment_ref]]
        elif kind == "OnArc":
            # A point-on-arc row names a point and an arc: it goes with either
            # of them, and follows the renumbering of both.
            if len(refs) != 2:
                continue
            try:
                point_ref, arc_ref = int(refs[0]), int(refs[1])
            except (TypeError, ValueError):
                continue
            if point_ref == index or arc_ref not in arc_map:
                continue
            refs = [_shift(point_ref, index), arc_map[arc_ref]]
        elif kind == "ClockAngle":
            remapped = _remap_clock_constraint(
                constraint, segment_map, arc_map, circle_map
            )
            if remapped is None:
                continue
            constraint = remapped
            refs = list(constraint["refs"])
        elif kind == "SymmetricLine":
            # The mirrored pair and the mirror segment both have to survive;
            # each is renumbered like its own kind.
            remapped = _remap_symmetric_line(
                constraint,
                {
                    number: _shift(number, index)
                    for number in range(len(points) + 1)
                    if number != index
                },
                segment_map,
            )
            if remapped is None:
                continue
            constraint = remapped
            refs = list(constraint["refs"])
        elif kind in POINT_REF_KINDS:
            shifted = _shift_refs(refs, index)
            if shifted is None:
                continue
            refs = shifted
        kept_constraints.append(dict(constraint, refs=refs))

    if 0 <= index < len(point_flags):
        del point_flags[index]
    if 0 <= index < len(point_groups):
        del point_groups[index]

    obj.Points = points
    obj.Segments = kept_segments
    _set_arcs(obj, kept_arcs, kept_arc_flags, kept_arc_groups)
    _set_circles(
        obj,
        kept_circles,
        kept_circle_normals,
        kept_circle_flags,
        kept_circle_groups,
    )
    _set_ellipses(
        obj, kept_ellipses, kept_ellipse_flags, kept_ellipse_groups
    )
    _set_bsplines(
        obj, kept_bsplines, kept_bspline_flags, kept_bspline_groups
    )
    _write_construction(obj, "Point", point_flags)
    _write_group_membership(obj, "Point", point_groups)
    _write_construction(obj, "Segment", kept_segment_flags)
    _write_group_membership(obj, "Segment", kept_segment_groups)
    _set_constraints(obj, kept_constraints)
    point_map = {
        old: _shift(old, index)
        for old in range(len(points) + 1)
        if old != index
    }
    dropped = _remap_helices(
        obj,
        point_map=point_map,
        segment_map=segment_map,
        arc_map=arc_map,
        circle_map=circle_map,
    )
    _cleanup_dropped_helices(obj, dropped)
    dropped_points = dropped_bspline_poles | dropped_ellipse_points
    if dropped_points:
        _drop_orphaned_points(
            obj,
            [
                _shift(point, index)
                for point in dropped_points
                if point != index
            ],
        )
    return True


def _circles_without_point(obj, removed):
    """The circles with point *removed* dropped, and the others renumbered.

    Returns ``(entries, normals, flags, groups, mapping)``, where *mapping* is
    the old index of each circle that stayed and its index after the removal.
    A circle
    that used the point goes with it, exactly as a segment or an arc does, and
    the circles that stay have their indices shifted like every other point.
    Every deletion that removes a point goes through this, so a circle can never
    end up aimed at whatever point took the index - nor can a Radius or
    Diameter written for one.
    """
    entries = []
    normals = []
    flags = []
    groups = []
    mapping = {}
    current_normals = circle_normals(obj)
    current_flags = construction(obj, "Circle")
    current_groups = group_membership(obj, "Circle")
    for position, (centre, rim) in enumerate(circles(obj)):
        if removed in (centre, rim):
            continue
        mapping[position] = len(entries)
        entries.append((_shift(centre, removed), _shift(rim, removed)))
        normals.append(current_normals[position])
        flags.append(current_flags[position])
        groups.append(current_groups[position])
    return entries, normals, flags, groups, mapping


def delete_segment(obj, index, cleanup=True):
    """Delete a segment, its constraints, and the points only it used.

    *cleanup* is off while a larger selection is being deleted: the caller
    removes every chosen element first and cleans their points afterwards, so
    deleting one chosen segment cannot take another chosen one with it.
    """
    current = segments(obj)
    if not 0 <= index < len(current):
        return False
    ends = current[index]

    kept = []
    segment_map = {}
    for position, pair in enumerate(current):
        if position != index:
            segment_map[position] = len(kept) // 2
            kept.extend(pair)

    flags = construction(obj, "Segment")
    if 0 <= index < len(flags):
        del flags[index]
    groups = group_membership(obj, "Segment")
    if 0 <= index < len(groups):
        del groups[index]

    element_maps = {
        "Segment": segment_map,
        "Arc": {number: number for number in range(len(arcs(obj)))},
        "Circle": {number: number for number in range(len(circles(obj)))},
    }
    kept_constraints = []
    for constraint in constraints_of(obj):
        kind = constraint.get("type")
        refs = list(constraint.get("refs") or [])
        if kind in SEGMENT_KINDS:
            remapped = _remap_segment_constraint(constraint, segment_map)
            if remapped is None:
                continue
            constraint = remapped
            refs = list(constraint["refs"])
        elif kind in ELEMENT_CONSTRAINTS:
            remapped = _remap_element(constraint, element_maps)
            if remapped is None:
                continue
            constraint = remapped
            refs = list(constraint["refs"])
        elif kind == "OnSegment":
            # The line a point was held on is gone, or has moved down a place.
            if len(refs) != 2:
                continue
            try:
                point_ref, segment_ref = int(refs[0]), int(refs[1])
            except (TypeError, ValueError):
                continue
            if segment_ref == index or segment_ref not in segment_map:
                continue
            refs = [point_ref, segment_map[segment_ref]]
        elif kind == "ClockAngle":
            remapped = _remap_clock_constraint(constraint, segment_map, None)
            if remapped is None:
                continue
            constraint = remapped
            refs = list(constraint["refs"])
        elif kind == "SymmetricLine":
            # A mirror segment that went takes the row; the others move down.
            remapped = _remap_symmetric_line(constraint, None, segment_map)
            if remapped is None:
                continue
            constraint = remapped
        kept_constraints.append(dict(constraint, refs=refs))

    obj.Segments = kept
    _write_construction(obj, "Segment", flags)
    _write_group_membership(obj, "Segment", groups)
    _set_constraints(obj, kept_constraints)
    dropped = _remap_helices(obj, segment_map=segment_map)
    if cleanup:
        removed_points = _cleanup_dropped_helices(obj, dropped)
        adjusted = [
            point - sum(1 for removed in removed_points if removed < point)
            for point in ends
            if point not in removed_points
        ]
        _drop_orphaned_points(obj, adjusted)
    return True


def delete_arc(obj, index, cleanup=True):
    """Delete one arc, its element constraints, and the points only it used."""
    triples = arcs(obj)
    if not 0 <= index < len(triples):
        return False
    ends = triples[index]
    flags = construction(obj, "Arc")
    groups = group_membership(obj, "Arc")
    kept_triples = []
    kept_flags = []
    kept_groups = []
    arc_map = {}
    for position, triple in enumerate(triples):
        if position == index:
            continue
        arc_map[position] = len(kept_triples)
        kept_triples.append(tuple(triple))
        kept_flags.append(flags[position])
        kept_groups.append(groups[position])
    element_maps = {
        "Segment": {number: number for number in range(len(segments(obj)))},
        "Arc": arc_map,
        "Circle": {number: number for number in range(len(circles(obj)))},
    }
    kept_constraints = []
    for constraint in constraints_of(obj):
        kind = constraint.get("type")
        if kind == "OnArc":
            # The arc a point was held on is gone, or has moved down a place.
            refs = list(constraint.get("refs") or [])
            if len(refs) != 2:
                continue
            try:
                point_ref, arc_ref = int(refs[0]), int(refs[1])
            except (TypeError, ValueError):
                continue
            if arc_ref == index or arc_ref not in arc_map:
                continue
            kept_constraints.append(
                dict(constraint, refs=[point_ref, arc_map[arc_ref]])
            )
            continue
        if kind == "ClockAngle":
            remapped = _remap_clock_constraint(constraint, None, arc_map)
            if remapped is not None:
                kept_constraints.append(remapped)
            continue
        if kind not in ELEMENT_CONSTRAINTS:
            kept_constraints.append(constraint)
            continue
        remapped = _remap_element(constraint, element_maps)
        if remapped is not None:
            kept_constraints.append(remapped)
    _set_arcs(obj, kept_triples, kept_flags, kept_groups)
    _set_constraints(obj, kept_constraints)
    dropped = _remap_helices(obj, arc_map=arc_map)
    if cleanup:
        removed_points = _cleanup_dropped_helices(obj, dropped)
        adjusted = [
            point - sum(1 for removed in removed_points if removed < point)
            for point in ends
            if point not in removed_points
        ]
        _drop_orphaned_points(obj, adjusted)
    return True


def delete_circle(obj, index, cleanup=True):
    """Delete one circle, its constraints, and the points only it used."""
    entries = circles(obj)
    if not 0 <= index < len(entries):
        return False
    candidates = tuple(entries[index]) + tuple(circle_points(obj, index))
    normals = circle_normals(obj)
    flags = construction(obj, "Circle")
    groups = group_membership(obj, "Circle")
    circle_map = {}
    for position in range(len(entries)):
        if position != index:
            circle_map[position] = position - 1 if position > index else position
    del entries[index]
    del normals[index]
    if 0 <= index < len(flags):
        del flags[index]
    if 0 <= index < len(groups):
        del groups[index]
    element_maps = {
        "Segment": {number: number for number in range(len(segments(obj)))},
        "Arc": {number: number for number in range(len(arcs(obj)))},
        "Circle": circle_map,
    }
    kept_constraints = []
    for constraint in constraints_of(obj):
        kind = constraint.get("type")
        if kind == "OnCircle":
            # The circle it held a point on is gone, or has moved down a place.
            refs = list(constraint.get("refs") or [])
            if len(refs) != 2:
                continue
            try:
                point_ref, circle_ref = int(refs[0]), int(refs[1])
            except (TypeError, ValueError):
                continue
            if circle_ref == index:
                continue
            if circle_ref > index:
                circle_ref -= 1
            kept_constraints.append(
                dict(constraint, refs=[point_ref, circle_ref])
            )
            continue
        if kind == "ClockAngle":
            remapped = _remap_clock_constraint(constraint, None, None, circle_map)
            if remapped is not None:
                kept_constraints.append(remapped)
            continue
        if kind not in ELEMENT_CONSTRAINTS:
            kept_constraints.append(constraint)
            continue
        remapped = _remap_element(constraint, element_maps)
        if remapped is not None:
            kept_constraints.append(remapped)
    _set_circles(obj, entries, normals, flags, groups)
    _set_constraints(obj, kept_constraints)
    dropped = _remap_helices(obj, circle_map=circle_map)
    if cleanup:
        removed_points = _cleanup_dropped_helices(obj, dropped)
        adjusted = [
            point - sum(1 for removed in removed_points if removed < point)
            for point in candidates
            if point not in removed_points
        ]
        _drop_orphaned_points(obj, adjusted)
    return True


def delete_ellipse(obj, index, cleanup=True):
    """Delete one ellipse, and the points only it used."""
    entries = ellipses(obj)
    if not 0 <= index < len(entries):
        return False
    points = ellipse_points(obj, index) or ()
    flags = construction(obj, "Ellipse")
    groups = group_membership(obj, "Ellipse")
    kept = []
    kept_flags = []
    kept_groups = []
    for position, entry in enumerate(entries):
        if position == index:
            continue
        kept.append(copy.deepcopy(entry))
        if position < len(flags):
            kept_flags.append(flags[position])
        if position < len(groups):
            kept_groups.append(groups[position])
    _set_ellipses(obj, kept, kept_flags, kept_groups)
    if cleanup:
        _drop_orphaned_points(obj, points)
    return True


def delete_bspline(obj, index, cleanup=True):
    """Delete one B-spline, and the pole points only it used."""
    entries = bsplines(obj)
    if not 0 <= index < len(entries):
        return False
    poles = bspline_poles(obj, index)
    flags = construction(obj, "BSpline")
    groups = group_membership(obj, "BSpline")
    kept = []
    kept_flags = []
    kept_groups = []
    for position, entry in enumerate(entries):
        if position == index:
            continue
        kept.append(copy.deepcopy(entry))
        if position < len(flags):
            kept_flags.append(flags[position])
        if position < len(groups):
            kept_groups.append(groups[position])
    _set_bsplines(obj, kept, kept_flags, kept_groups)
    if cleanup:
        _drop_orphaned_points(obj, poles)
    return True


def delete_elements(
    obj,
    point_indices=(),
    segment_indices=(),
    arc_indices=(),
    circle_indices=(),
    helix_indices=(),
    bspline_indices=(),
    ellipse_indices=(),
):
    """Delete points, segments, arcs, circles, helices and B-splines; returns how many left the sketch.

    The order is the whole point of this function, and why it lives here rather
    than in a caller: deleting a point also takes the segments, arcs and circles
    that run
    through it, drops the constraints that held them, and renumbers everything
    after it.  So arcs and circles go first (deleting either moves no index),
    then segments, then points, each from the back, so every index is spent while
    it still means what the caller meant.  An index that is out of range is
    skipped, and a repeated one is spent once.

    The points of the chosen elements are cleaned up after every chosen
    element is gone, so a point shared by two chosen elements is removed only
    when nothing that stays still uses it.  The count includes what went with
    the selection - the arc a deleted point ran through, or a point that only
    the deleted elements used - so a caller can say how much the press really
    removed.
    """
    point_count = len(obj.Points)
    pair_count = len(segments(obj))
    triple_count = len(arcs(obj))
    circle_count = len(circles(obj))
    ellipse_count = len(ellipses(obj))
    helix_count = len(helices(obj))
    bspline_count = len(bsplines(obj))
    chosen_ellipses = sorted(
        {
            int(index)
            for index in ellipse_indices
            if isinstance(index, int) and 0 <= index < ellipse_count
        },
        reverse=True,
    )
    chosen_bsplines = sorted(
        {
            int(index)
            for index in bspline_indices
            if isinstance(index, int) and 0 <= index < bspline_count
        },
        reverse=True,
    )
    chosen_helices = sorted(
        {
            int(index)
            for index in helix_indices
            if isinstance(index, int) and 0 <= index < helix_count
        },
        reverse=True,
    )
    marker = "helix-delete-{}".format(id(obj))
    if chosen_helices:
        entries = helices(obj)
        for index in chosen_helices:
            entries[index] = dict(entries[index])
            entries[index]["_delete_marker"] = marker
        _set_helices(obj, entries)
    chosen_points = sorted({index for index in point_indices if 0 <= index < point_count})
    chosen_segments = sorted(
        {index for index in segment_indices if 0 <= index < pair_count}
    )
    chosen_arcs = sorted({index for index in arc_indices if 0 <= index < triple_count})
    chosen_circles = sorted(
        {index for index in circle_indices if 0 <= index < circle_count}
    )
    candidates = set()
    for index in chosen_ellipses:
        candidates.update(ellipse_points(obj, index) or ())
    for index in chosen_bsplines:
        candidates.update(bspline_poles(obj, index))
    for index in chosen_circles:
        candidates.update(circles(obj)[index])
        candidates.update(circle_points(obj, index))
    for index in chosen_arcs:
        candidates.update(arcs(obj)[index])
    for index in chosen_segments:
        candidates.update(segments(obj)[index])
    for index in reversed(chosen_ellipses):
        delete_ellipse(obj, index, cleanup=False)
    for index in reversed(chosen_bsplines):
        delete_bspline(obj, index, cleanup=False)
    for index in reversed(chosen_circles):
        delete_circle(obj, index, cleanup=False)
    for index in reversed(chosen_arcs):
        delete_arc(obj, index, cleanup=False)
    for index in reversed(chosen_segments):
        delete_segment(obj, index, cleanup=False)
    for index in reversed(chosen_points):
        delete_point(obj, index)
    gone = set(chosen_points)
    surviving = [
        point - sum(1 for removed in gone if removed < point)
        for point in candidates
        if point not in gone
    ]
    _drop_orphaned_points(obj, surviving)
    # The helix helpers are removed after the chosen geometry, one helix at a
    # time, so every remap from the helpers that go is seen by the next one.
    if chosen_helices:
        while True:
            entries = helices(obj)
            target = next(
                (
                    index
                    for index, entry in enumerate(entries)
                    if entry.get("_delete_marker") == marker
                ),
                None,
            )
            if target is None:
                break
            delete_helix(obj, target)
        entries = helices(obj)
        if any("_delete_marker" in entry for entry in entries):
            _set_helices(
                obj,
                [
                    {
                        key: value
                        for key, value in entry.items()
                        if key != "_delete_marker"
                    }
                    for entry in entries
                ],
            )
            _pad_construction(obj, "Helix")
    left_points = len(obj.Points)
    left_segments = len(segments(obj))
    left_arcs = len(arcs(obj))
    left_circles = len(circles(obj))
    left_ellipses = len(ellipses(obj))
    left_helices = len(helices(obj))
    left_bsplines = len(bsplines(obj))
    return (
        (point_count - left_points)
        + (pair_count - left_segments)
        + (triple_count - left_arcs)
        + (circle_count - left_circles)
        + (ellipse_count - left_ellipses)
        + (helix_count - left_helices)
        + (bspline_count - left_bsplines)
    )


def _shift(value, removed):
    """Index of *value* after the item at *removed* is deleted."""
    return value - 1 if value > removed else value


def _shift_corner(constraint, removed):
    """*constraint* with the corner point it is measured at renumbered.

    Returns ``None`` when the row is measured at the point at *removed*: it has
    nothing left to measure from, so the row goes with the point.
    """
    named = constraint.get("corner")
    if named is None:
        return constraint
    try:
        named = int(named)
    except (TypeError, ValueError):
        return constraint
    if named == removed:
        return None
    return dict(constraint, corner=_shift(named, removed))


def _shift_refs(refs, removed):
    """*refs* of a point constraint after a point at *removed* is deleted.

    Every reference is renumbered like the points themselves, so a Lock or an
    OnPlane keeps naming the point it was given instead of the one that moved
    into that index.  Returns ``None`` when the constraint named the removed
    point: it has nothing left to hold.
    """
    if removed in refs:
        return None
    return [_shift(ref, removed) for ref in refs]


def keep_corner_option(obj):
    """Whether a fillet or chamfer on this sketch keeps the corner construction."""
    return bool(getattr(obj, KEEP_CORNER_PROPERTY, KEEP_CORNER_DEFAULT))


def set_keep_corner_option(obj, flag=True):
    """Store the keep-corner option for fillets and chamfers on the sketch."""
    if not hasattr(obj, KEEP_CORNER_PROPERTY):
        Sketch3D._add_properties(obj)
    setattr(obj, KEEP_CORNER_PROPERTY, bool(flag))
    return bool(flag)


# The option started with fillets only.  Keep its old function names working so
# existing callers do not break.
keep_fillet_corner = keep_corner_option
set_keep_fillet_corner = set_keep_corner_option


def _last_values_group():
    """The parameter group the values are kept in, or ``None`` without one."""
    try:
        return App.ParamGet(LAST_VALUES_PATH)
    except Exception:  # pragma: no cover - FreeCAD always has parameters
        return None


def last_value(key):
    """The value measure *key* was last given, or ``None``.

    *key* is the measure a dialog asks for: ``Fillet`` or ``Chamfer``.  Sizes are
    more than zero, so a missing or broken entry reads as ``None`` and the dialog
    falls back to the measurement.  ``Distance``, ``Radius`` and ``Diameter`` are
    measured as-is, so they read as ``None`` too.
    """
    key = str(key)
    if key not in LAST_VALUE_KEYS:
        return None
    default = _LAST_VALUES.get(key, 0.0)
    group = _last_values_group()
    if group is not None:
        try:
            default = group.GetFloat(key, default)
        except Exception:  # pragma: no cover - a broken settings entry
            pass
    try:
        value = float(default)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) and value > 0.0 else None


def set_last_value(key, value):
    """Remember the value measure *key* was just given, for the next dialog."""
    key = str(key)
    if key not in LAST_VALUE_KEYS:
        return None
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value) or value <= 0.0:
        return None
    _LAST_VALUES[key] = value
    group = _last_values_group()
    if group is not None:
        try:
            group.SetFloat(key, value)
        except Exception:  # pragma: no cover - settings that cannot be written
            pass
    return value


def forget_last_values():
    """Drop the remembered values: the tests start each case from a clean slate."""
    _LAST_VALUES.clear()
    group = _last_values_group()
    if group is None:
        return
    for key in LAST_VALUE_KEYS + _RETIRED_LAST_VALUE_KEYS:
        try:
            group.RemFloat(key)
        except Exception:  # pragma: no cover - nothing is stored under that key
            pass


def _instructions_group():
    """The parameter group the task panel fold state is kept in."""
    try:
        return App.ParamGet(INSTRUCTIONS_OPEN_PATH)
    except Exception:  # pragma: no cover - FreeCAD always has parameters
        return None


def instructions_open():
    """Whether the task panel's tool info text starts open.

    With nothing saved it starts open.  After the user closes it, it stays
    closed until the user opens it again.
    """
    default = _INSTRUCTIONS_OPEN
    group = _instructions_group()
    if group is not None:
        try:
            default = group.GetBool(INSTRUCTIONS_OPEN_KEY, default)
        except Exception:  # pragma: no cover - a broken settings entry
            pass
    return bool(default)


def set_instructions_open(flag=True):
    """Remember whether the user left the task panel's info text open."""
    global _INSTRUCTIONS_OPEN
    _INSTRUCTIONS_OPEN = bool(flag)
    group = _instructions_group()
    if group is not None:
        try:
            group.SetBool(INSTRUCTIONS_OPEN_KEY, _INSTRUCTIONS_OPEN)
        except Exception:  # pragma: no cover - settings that cannot be written
            pass
    return _INSTRUCTIONS_OPEN


def forget_instructions_open():
    """Drop the saved fold state: the tests start each case with it open."""
    global _INSTRUCTIONS_OPEN
    _INSTRUCTIONS_OPEN = True
    group = _instructions_group()
    if group is None:
        return
    try:
        group.RemBool(INSTRUCTIONS_OPEN_KEY)
    except Exception:  # pragma: no cover - nothing is stored under that key
        pass


# -- fillet and chamfer -------------------------------------------------------


def _corner(obj, first, second):
    """The corner two connected segments share, plus what reshaping one needs."""
    pairs = segments(obj)
    if first == second or not (0 <= first < len(pairs) and 0 <= second < len(pairs)):
        return None, "Select two different segments."
    start_a, end_a = pairs[first]
    start_b, end_b = pairs[second]
    shared = {start_a, end_a} & {start_b, end_b}
    if len(shared) != 1:
        return None, (
            "The two segments have to meet at a point: select two connected segments."
        )
    corner = shared.pop()
    if sum(1 for pair in pairs if corner in pair) != 2:
        return None, "That corner is shared by more than two segments."

    points = [tuple(float(c) for c in point) for point in obj.Points]
    other_a = end_a if start_a == corner else start_a
    other_b = end_b if start_b == corner else start_b
    corner_at = points[corner]
    away_a = geometry.sub(points[other_a], corner_at)
    away_b = geometry.sub(points[other_b], corner_at)
    length_a = geometry.length(away_a)
    length_b = geometry.length(away_b)
    if min(length_a, length_b) < 1e-9:
        return None, "One of the segments has no length."

    direction_a = geometry.scale(away_a, 1.0 / length_a)
    direction_b = geometry.scale(away_b, 1.0 / length_b)
    cosine = max(-1.0, min(1.0, geometry.dot(direction_a, direction_b)))
    angle = math.acos(cosine)
    if angle < 1e-6:
        return None, (
            "The two segments lie on top of each other: there is no corner between "
            "them."
        )
    if angle > math.pi - 1e-6:
        return None, (
            "The two segments form one straight line: there is no corner between "
            "them."
        )

    return {
        "first": first,
        "second": second,
        "pairs": pairs,
        "corner": corner,
        "other_a": other_a,
        "other_b": other_b,
        "points": points,
        "corner_at": corner_at,
        "direction_a": direction_a,
        "direction_b": direction_b,
        "length_a": length_a,
        "length_b": length_b,
        "angle": angle,
    }, ""


def _corner_has_constraints(obj, index):
    """Whether any row names point *index* as a point.

    A Lock, a Distance or any other row on the corner is what deleting the
    corner would take away.  Segment rows, element rows and a joint row at the
    corner do not count: the trim drops those anyway, so keeping the point
    would not save them.
    """
    point_kinds = POINT_REF_KINDS + (
        "OnSegment",
        "OnArc",
        "OnCircle",
        "SymmetricLine",
    )
    for constraint in constraints_of(obj):
        kind = constraint.get("type")
        if kind not in point_kinds:
            continue
        refs = list(constraint.get("refs") or [])
        if kind in ("OnSegment", "OnArc", "OnCircle"):
            refs = refs[:1]
        for ref in refs:
            try:
                if int(ref) == index:
                    return True
            except (TypeError, ValueError):
                continue
    return False


def _dropped_note(dropped, kept_corner=False):
    """The sentence about constraints that a reshaped corner had to let go."""
    if not dropped:
        return ""
    if kept_corner:
        return " {} constraint(s) had nothing left to hold and were removed.".format(
            dropped
        )
    return " {} constraint(s) that used the corner were removed.".format(dropped)


def _released_note(released):
    """The sentence about equal-length rows the trim made untrue."""
    if not released:
        return ""
    return (
        " {} equal-length constraint(s) no longer held after the trim and "
        "were changed to keep their lengths.".format(released)
    )


def _trimmed_pair(pair, corner, replacement):
    """A segment *pair* with its corner end replaced by *replacement*.

    The replacement point takes the corner's place in the pair, so the segment
    keeps the direction it had; reversing it would turn every Angle row that
    names it upside down.  A fillet passes its tangent point and a chamfer its
    cut point.
    """
    return (replacement, pair[1]) if pair[0] == corner else (pair[0], replacement)


def _replace_corner(obj, corner, first, second, points, rebuilt, new_arcs=()):
    """Write the rebuilt sketch back with the corner point gone.

    *points* already holds every new point.  *rebuilt* has one entry per old
    segment - the new ``(start, end)`` pair, or ``None`` for a segment the
    reshape used up - followed by the segments it added; the pairs still use the
    point indices *points* had before the corner was deleted.  *new_arcs* are
    ``(start, middle, end)`` triples to add, in those same indices.  Constraints
    that used the corner, or a segment that is gone, are dropped; the rest keep
    their meaning with shifted indices.  An existing arc or circle that ran
    through the corner cannot survive it and is dropped, the other circles being
    renumbered like the points.  The edge it adds is construction when both arms
    are, so scaffolding stays scaffolding.  Returns ``(dropped, mapping,
    added_arcs)``: how many constraints were dropped, the old index of each
    segment that stayed and where it moved to, and the index of each arc it
    added.
    """
    removed = corner["corner"]
    point_groups = group_membership(obj, "Point")
    original_point_count = len(point_groups)
    if len(points) > len(point_groups):
        point_groups.extend([0] * (len(points) - len(point_groups)))
    point_groups = point_groups[: len(points)]
    segment_groups = group_membership(obj, "Segment")
    edge_group = 0
    if 0 <= first < len(segment_groups) and 0 <= second < len(segment_groups):
        if (
            segment_groups[first] == segment_groups[second]
            and segment_groups[first] > 0
        ):
            edge_group = segment_groups[first]
    del points[removed]
    if 0 <= removed < len(point_groups):
        del point_groups[removed]
    for position in range(original_point_count - 1, len(point_groups)):
        point_groups[position] = edge_group

    point_flags = construction(obj, "Point")
    segment_flags = construction(obj, "Segment")
    arc_flags = construction(obj, "Arc")
    arc_groups = group_membership(obj, "Arc")
    # Filleting construction arms leaves the new edge scaffolding too, so a
    # rounded corner does not turn into profile by accident.
    rebuilt_construction = bool(segment_flags[first] and segment_flags[second])

    old_count = len(corner["pairs"])
    mapping = {}
    kept_segments = []
    kept_segment_flags = []
    kept_segment_groups = []
    for index, pair in enumerate(rebuilt):
        if pair is None:
            continue
        if index < old_count:
            mapping[index] = len(kept_segments)
            kept_segment_flags.append(segment_flags[index])
            kept_segment_groups.append(
                segment_groups[index] if index < len(segment_groups) else 0
            )
        else:
            kept_segment_flags.append(rebuilt_construction)
            kept_segment_groups.append(edge_group)
        kept_segments.append((_shift(pair[0], removed), _shift(pair[1], removed)))

    kept_arcs = []
    kept_arc_flags = []
    kept_arc_groups = []
    arc_map = {}  # old arc index -> its index after the reshape
    for position, triple in enumerate(arcs(obj)):
        if removed in triple:
            continue
        arc_map[position] = len(kept_arcs)
        kept_arcs.append(tuple(_shift(point, removed) for point in triple))
        kept_arc_flags.append(arc_flags[position])
        kept_arc_groups.append(arc_groups[position])
    added_arcs = []
    for triple in new_arcs:
        added_arcs.append(len(kept_arcs))
        kept_arcs.append(tuple(_shift(point, removed) for point in triple))
        kept_arc_flags.append(rebuilt_construction)
        kept_arc_groups.append(edge_group)

    # The circles are rebuilt before the constraints are read, because a Radius
    # or Diameter on one of them has to follow the renumbering too.
    (
        kept_circles,
        kept_circle_normals,
        kept_circle_flags,
        kept_circle_groups,
        circle_map,
    ) = _circles_without_point(obj, removed)

    kept_constraints = []
    dropped = 0
    for constraint in constraints_of(obj):
        named = _shift_corner(constraint, removed)
        if named is None:
            # The row is measured at the corner this reshape takes away.
            dropped += 1
            continue
        constraint = named
        kind = constraint.get("type")
        refs = list(constraint.get("refs") or [])
        if kind == "Angle" and set(refs) == {first, second}:
            # The corner is gone, so there is no angle left to measure between
            # the two arms.
            dropped += 1
            continue
        if kind in ELEMENT_CONSTRAINTS:
            # A Tangent or PerpendicularJoint on the two reshaped arms has lost
            # its joint: the fillet put an arc between them.  A Radius or
            # Diameter on one of them has lost its arc, because the reshape
            # built a new one.  Any other goes with an element that is gone, and
            # is renumbered with the ones that stayed.
            if kind in ("Tangent", "PerpendicularJoint"):
                _, kinds = _tangent_kinds(constraint)
                segment_refs = [
                    ref
                    for ref, element_kind in zip(refs, kinds)
                    if element_kind == "Segment"
                ]
                if kind == "Tangent" and kinds == ["Segment", "Segment"]:
                    if set(segment_refs) == {first, second}:
                        dropped += 1
                        continue
                elif kind == "PerpendicularJoint":
                    # The row acts at the joint.  A shared joint is one point;
                    # a Coincident pair has one point on each element.  If the
                    # removed point is either one, the row goes with it.
                    corners = tangent_corners(obj, constraint)
                    if corners is not None and removed in corners:
                        dropped += 1
                        continue
            remapped = _remap_element(
                constraint,
                {"Segment": mapping, "Arc": arc_map, "Circle": circle_map},
            )
            if remapped is None:
                dropped += 1
                continue
            constraint = remapped
            refs = list(constraint["refs"])
        elif kind == "OnCircle":
            # The corner can be the point it holds, or the circle can have gone
            # with the corner; either way the row goes.  Otherwise both the
            # point and the circle follow the corner's removal.
            if len(refs) != 2:
                dropped += 1
                continue
            try:
                point_ref, circle_ref = int(refs[0]), int(refs[1])
            except (TypeError, ValueError):
                dropped += 1
                continue
            if point_ref == removed or circle_ref not in circle_map:
                dropped += 1
                continue
            refs = [_shift(point_ref, removed), circle_map[circle_ref]]
        elif kind == "OnSegment":
            # The corner can be the point the row holds, or a segment the
            # reshape rebuilt or removed; either way the row goes.  A segment
            # that merely shortened keeps its line, so the row can stay.
            if len(refs) != 2:
                dropped += 1
                continue
            try:
                point_ref, segment_ref = int(refs[0]), int(refs[1])
            except (TypeError, ValueError):
                dropped += 1
                continue
            if point_ref == removed or segment_ref not in mapping:
                dropped += 1
                continue
            refs = [_shift(point_ref, removed), mapping[segment_ref]]
        elif kind == "OnArc":
            # The corner can be the point the row holds, or the arc can have
            # gone with the corner; otherwise both references follow it.
            if len(refs) != 2:
                dropped += 1
                continue
            try:
                point_ref, arc_ref = int(refs[0]), int(refs[1])
            except (TypeError, ValueError):
                dropped += 1
                continue
            if point_ref == removed or arc_ref not in arc_map:
                dropped += 1
                continue
            refs = [_shift(point_ref, removed), arc_map[arc_ref]]
        elif kind == "SymmetricLine":
            remapped = _remap_symmetric_line(
                constraint,
                {
                    number: _shift(number, removed)
                    for number in range(len(points) + 1)
                    if number != removed
                },
                mapping,
            )
            if remapped is None:
                dropped += 1
                continue
            constraint = remapped
            refs = list(constraint["refs"])
        elif kind in SEGMENT_KINDS:
            remapped = _remap_segment_constraint(constraint, mapping)
            if remapped is None:
                dropped += 1
                continue
            refs = list(remapped["refs"])
        elif kind in POINT_REF_KINDS:
            shifted = _shift_refs(refs, removed)
            if shifted is None:
                dropped += 1
                continue
            refs = shifted
        kept_constraints.append(dict(constraint, refs=refs))

    if 0 <= removed < len(point_flags):
        del point_flags[removed]
    obj.Points = points
    obj.Segments = [value for pair in kept_segments for value in pair]
    _set_arcs(obj, kept_arcs, kept_arc_flags, kept_arc_groups)
    _set_circles(
        obj,
        kept_circles,
        kept_circle_normals,
        kept_circle_flags,
        kept_circle_groups,
    )
    _write_construction(obj, "Point", point_flags)
    _write_group_membership(obj, "Point", point_groups)
    _write_construction(obj, "Segment", kept_segment_flags)
    _write_group_membership(obj, "Segment", kept_segment_groups)
    _set_constraints(obj, kept_constraints)
    return dropped, mapping, added_arcs


def _replace_corner_keeping_point(
    obj, corner, first, second, points, rebuilt, new_arcs=()
):
    """Write the rebuilt sketch back with the corner kept as construction.

    *points* already holds every new point, the corner among them at its old
    index, so no point, arc or circle has to move.  *rebuilt* has one entry per
    old segment - the new ``(start, end)`` pair, or ``None`` for a segment the
    reshape used up - followed by any segments it added.  *new_arcs* are
    ``(start, middle, end)`` triples to add, in those same indices.

    Every row that names a point keeps naming the same point: that is what
    keeping it is for.  A row that measured the two arms at the joint the trim
    took away, or one that names an arm the reshape used up, has nothing left
    to hold and is dropped.  *new_arcs* is empty for a chamfer.  The corner is
    flagged construction, so it leaves the shape but stays in the sketch.
    Returns ``(dropped, mapping, added_arcs)`` like :func:`_replace_corner`.
    """
    corner_index = corner["corner"]
    segment_flags = construction(obj, "Segment")
    rebuilt_construction = bool(segment_flags[first] and segment_flags[second])
    segment_groups = group_membership(obj, "Segment")
    point_groups = group_membership(obj, "Point")
    point_groups = (point_groups + [0] * len(points))[: len(points)]
    original_point_count = len(obj.Points)
    edge_group = 0
    if 0 <= first < len(segment_groups) and 0 <= second < len(segment_groups):
        if (
            segment_groups[first] == segment_groups[second]
            and segment_groups[first] > 0
        ):
            edge_group = segment_groups[first]
    for position in range(original_point_count, len(point_groups)):
        point_groups[position] = edge_group

    old_count = len(corner["pairs"])
    mapping = {}
    kept_segments = []
    kept_segment_flags = []
    kept_segment_groups = []
    for index, pair in enumerate(rebuilt):
        if pair is None:
            continue
        if index < old_count:
            mapping[index] = len(kept_segments)
            kept_segment_flags.append(segment_flags[index])
            kept_segment_groups.append(
                segment_groups[index] if index < len(segment_groups) else 0
            )
        else:
            kept_segment_flags.append(rebuilt_construction)
            kept_segment_groups.append(edge_group)
        kept_segments.append((pair[0], pair[1]))

    old_arcs = [tuple(triple) for triple in arcs(obj)]
    kept_arcs = list(old_arcs)
    kept_arc_flags = construction(obj, "Arc")
    arc_groups = group_membership(obj, "Arc")
    kept_arc_groups = list(arc_groups)[: len(old_arcs)]
    added_arcs = []
    for triple in new_arcs:
        added_arcs.append(len(kept_arcs))
        kept_arcs.append(tuple(triple))
        kept_arc_flags.append(rebuilt_construction)
        kept_arc_groups.append(edge_group)

    maps = {
        "Segment": mapping,
        # Only the arcs that were already there: a stale row must not take the
        # new fillet arc for the one it named.
        "Arc": {index: index for index in range(len(old_arcs))},
        "Circle": {index: index for index in range(len(circles(obj)))},
    }

    kept_constraints = []
    dropped = 0
    for constraint in constraints_of(obj):
        kind = constraint.get("type")
        refs = list(constraint.get("refs") or [])
        if kind in ("Tangent", "PerpendicularJoint"):
            if kind == "Tangent":
                _, kinds = _tangent_kinds(constraint)
                if kinds == ["Segment", "Segment"] and set(refs) == {first, second}:
                    dropped += 1
                    continue
            # The trim took the joint away from the arms, so a row that acted
            # at the corner has nowhere left to act.
            corners = tangent_corners(obj, constraint)
            if corners is not None and corner_index in corners:
                dropped += 1
                continue
            remapped = _remap_element(constraint, maps)
            if remapped is None:
                dropped += 1
                continue
            kept_constraints.append(remapped)
            continue
        if kind in ELEMENT_CONSTRAINTS:
            remapped = _remap_element(constraint, maps)
            if remapped is None:
                dropped += 1
                continue
            kept_constraints.append(remapped)
            continue
        if kind == "OnSegment":
            # The point stays; an arm that was rebuilt keeps its line, and one
            # the reshape used up takes the row with it.
            if len(refs) != 2:
                dropped += 1
                continue
            try:
                point_ref, segment_ref = int(refs[0]), int(refs[1])
            except (TypeError, ValueError):
                dropped += 1
                continue
            if segment_ref not in mapping:
                dropped += 1
                continue
            kept_constraints.append(
                dict(constraint, refs=[point_ref, mapping[segment_ref]])
            )
            continue
        if kind == "SymmetricLine":
            remapped = _remap_symmetric_line(constraint, None, mapping)
            if remapped is None:
                dropped += 1
                continue
            kept_constraints.append(remapped)
            continue
        if kind in SEGMENT_KINDS:
            rewritten = _remap_segment_constraint(constraint, mapping)
            if rewritten is None:
                dropped += 1
                continue
            if kind == "Angle" and set(refs) == {first, second}:
                # The angle between the two arms is measured at the corner,
                # which stays.  The arms no longer meet there, so without the
                # point a solve would read the supplement of the angle between
                # their directions and report the reshape as a conflict.
                rewritten["corner"] = corner_index
            kept_constraints.append(rewritten)
            continue
        # Every other row names points, and every point kept its index.
        kept_constraints.append(constraint)

    point_flags = construction(obj, "Point")
    point_flags = (point_flags + [False] * len(points))[: len(points)]
    if 0 <= corner_index < len(point_flags):
        point_flags[corner_index] = True
    obj.Points = points
    obj.Segments = [value for pair in kept_segments for value in pair]
    _set_arcs(obj, kept_arcs, kept_arc_flags, kept_arc_groups)
    _write_construction(obj, "Point", point_flags)
    _write_group_membership(obj, "Point", point_groups)
    _write_construction(obj, "Segment", kept_segment_flags)
    _write_group_membership(obj, "Segment", kept_segment_groups)
    _set_constraints(obj, kept_constraints)
    return dropped, mapping, added_arcs


def _release_equal_lengths(obj, trimmed):
    """Turn equal-length rows the trim made untrue into lengths.

    Trimming an arm changes its length, so an EqualLength row that names it can
    no longer hold.  The elements that stayed keep the equality they had among
    themselves, and one staying segment becomes a Distance between its ends at
    the length it has; an existing Distance on those points takes its place
    with no row added.  With no staying segment the row becomes a Distance on
    its first segment instead.  Removing the row outright would leave a fully
    constrained sketch with a degree of freedom.  Returns how many rows were
    changed.
    """
    trimmed = {int(index) for index in trimmed if index is not None}
    if not trimmed:
        return 0
    pairs = segments(obj)
    points = [tuple(float(c) for c in point) for point in obj.Points]

    def has_distance(first, second):
        for row in constraints_of(obj):
            if row.get("type") != "Distance":
                continue
            refs = list(row.get("refs") or [])
            if len(refs) != 2:
                continue
            try:
                pair = {int(refs[0]), int(refs[1])}
            except (TypeError, ValueError):
                continue
            if pair == {first, second}:
                return True
        return False

    changed = 0
    kept = []
    for constraint in constraints_of(obj):
        if constraint.get("type") != "EqualLength":
            kept.append(constraint)
            continue
        refs, kinds = _element_kinds(constraint, "Segment")
        try:
            elements = [
                (str(kind), int(ref)) for kind, ref in zip(kinds, refs)
            ]
        except (TypeError, ValueError):
            kept.append(constraint)
            continue
        if len(elements) < 2:
            kept.append(constraint)
            continue
        touched = any(
            kind == "Segment" and index in trimmed
            for kind, index in elements
        )
        if not touched:
            kept.append(constraint)
            continue
        lengths = [
            element_length(obj, kind, index) for kind, index in elements
        ]
        if any(length is None for length in lengths):
            kept.append(constraint)
            continue
        if max(lengths) - min(lengths) <= 1e-7 * max(1.0, *lengths):
            kept.append(constraint)
            continue
        # The equality has no shape to hold any more.  Keep the elements that
        # did not change equal to each other, and hold one staying segment at
        # the length it has, so the sketch keeps every degree of freedom it had
        # before the trim.
        staying = list(
            dict.fromkeys(
                element
                for element in elements
                if not (element[0] == "Segment" and element[1] in trimmed)
            )
        )
        anchor = next(
            (element for element in staying if element[0] == "Segment"),
            None,
        )
        if anchor is None:
            anchor = next(
                element for element in elements if element[0] == "Segment"
            )
        try:
            start, end = pairs[anchor[1]]
            length = math.sqrt(
                sum(
                    (points[start][axis] - points[end][axis]) ** 2
                    for axis in range(3)
                )
            )
        except (IndexError, TypeError, ValueError):
            kept.append(constraint)
            continue
        changed += 1
        if len(staying) >= 2:
            kept.append(
                {
                    "type": "EqualLength",
                    "refs": [index for _kind, index in staying],
                    "kinds": [kind for kind, _index in staying],
                }
            )
        if has_distance(start, end):
            continue
        kept.append(
            {
                "type": "Distance",
                "refs": [start, end],
                "value": float(length),
            }
        )
    if changed:
        _set_constraints(obj, kept)
    return changed


def _resolve_keep_corner(
    obj, corner, keep_corner, was_fully_constrained, used_a, used_b
):
    """Whether a corner reshape keeps its corner, and whether it chose to.

    Shared by fillet and chamfer so both honour the same sketch option and
    both protect the rows on a fully constrained corner in the same way.  With
    both arms used up there is no leg line left to hold the corner on, so it
    is deleted even when it was asked for.
    """
    auto_kept = False
    if keep_corner is None:
        keep_corner = keep_corner_option(obj)
        if (
            not keep_corner
            and was_fully_constrained
            and not (used_a and used_b)
            and _corner_has_constraints(obj, corner["corner"])
        ):
            # Deleting the corner would take its rows with it, and on a fully
            # constrained sketch they can be the only thing holding the arms.
            # Keeping it as construction holds the sketch together without
            # putting the corner back in the shape.
            keep_corner = True
            auto_kept = True
    return bool(keep_corner) and not (used_a and used_b), auto_kept


def _kept_corner_note(keep_corner, auto_kept):
    """The sentence about a corner kept as construction geometry."""
    if auto_kept:
        return (
            " The corner is kept as a construction point so the sketch stays "
            "fully constrained."
        )
    if keep_corner:
        return " The corner is kept as a construction point."
    return ""


def _settle_corner_reshape(obj, message, was_fully_constrained):
    """Finish a reshape message and settle a fully constrained sketch.

    A reshape of a fully constrained sketch is solved at the end, to confirm
    and record that the sketch is still fully constrained.  Any other sketch
    is left unsolved, so the tool does not drag geometry that had nothing to do
    with it.
    """
    if not was_fully_constrained:
        _invalidate_solver_state(obj)
        return message
    report = solve(obj, recompute=False)
    if not report.get("ok") or not fully_constrained(obj):
        return "{} {}".format(
            message, obj.SolverMessage or "The solve did not settle."
        ).strip()
    return message + " The sketch is still fully constrained."


def fillet_limit(obj, first, second):
    """Largest radius that still fits the corner, as ``(radius, message)``.

    The radius is ``None`` when the two segments cannot be filleted, and the
    message then says why.  A corner joined by a Coincident row counts like a
    shared-point corner.
    """
    corner, message = _corner(obj, first, second)
    if corner is not None:
        reach = min(corner["length_a"], corner["length_b"])
        return reach * math.tan(corner["angle"] * 0.5), ""
    corners, _chain_message = _chain_corner_pairs(obj, [first, second])
    if corners:
        corner = corners[0]
        reach = min(corner["length_a"], corner["length_b"])
        return reach * math.tan(corner["angle"] * 0.5), ""
    return None, message


def _fillet_corner_impl(
    obj, first, second, radius, keep_corner=None, settle=True, details=None
):
    """Round the corner two connected segments share, with an arc of *radius*.

    Like the 2D sketcher's fillet: both segments are trimmed back to the arc's
    tangent points and the corner point goes away, unless *keep_corner* keeps
    it.  Each trimmed arm keeps the direction it was stored in, so an Angle row
    on either arm measures the same angle after the trim as before.  The arc is
    real: its start, middle and end are points of the sketch and
    the arc is stored between them, so the sketch's Part shape carries a
    ``Part.Arc`` edge - not a chain of straight segments - and the arc follows
    its three points when a constraint moves them.

    The arc is also given a Radius row, so a later solve keeps the size that was
    asked for, tied to each arm it kept with a Tangent row, and an ArcMid row
    holding its middle halfway between the tangent points.  Without the Tangents
    a later solve that moves an arm - a length the trim shortened, a constraint
    added while making the sketch fully constrained - would be free to move the
    tangent points and leave the arc bent across the corner or resized.  The two
    Tangent rows also hold the arc's plane in the arms' plane: a circle tangent
    to two lines at two points lies in their plane.  The ArcMid row stops the
    middle point sliding round the circle: the Radius and Tangents fix the
    circle, but without it the three-point arc could still draw the long way,
    and the middle would be a free degree of freedom.  A fillet arc is therefore
    as constrained as a 2D fillet: two end-to-end tangencies, a radius and a
    middle that follows them.  Delete the ArcMid row to free the middle again.

    A sketch that was fully constrained before the fillet is solved at the end,
    and should be fully constrained after it: the new arc has no free point
    left.  The exception is the exact largest radius that uses both arms up:
    no arm line is left to hold the arc's plane, so one degree of freedom can
    remain.  A fully constrained sketch can have an EqualLength row between a
    trimmed arm and a segment that stayed; the trim makes that row untrue, so
    it is changed to a Distance on the staying segment at the length it has.
    The sketch then keeps every degree of freedom it had instead of gaining a
    conflict or losing one.  An under-constrained sketch is not solved, so the
    rest of its geometry stays where it is; its solved flags are cleared until
    the next Solve.

    *keep_corner* keeps the corner point as construction geometry instead of
    deleting it.  It is held on the line of each arm that stays, so it remains
    the point where the two legs meet; the constraints and dimensions that used
    it stay attached and still measure that point.  ``None`` uses the sketch's
    keep-corner option, ``KeepFilletCorner``, which the task panel's
    **Fillet/Chamfer: keep corner** box sets and which applies to chamfers too.
    When that option is off and the sketch was fully constrained, a corner that
    rows name is kept automatically: deleting it would take those rows away and
    could free the arms, so the sketch would not stay fully constrained.  The
    message says why.  An explicit ``False`` still deletes the corner and the
    rows that used it.  When both arms are used up there is no arm left to hold
    the corner on, so it is deleted either way.

    Returns ``(True, message)``, or ``(False, message)`` saying what is wrong.
    """
    radius = float(radius)
    corner, message = _corner(obj, first, second)
    if corner is None:
        corners, _chain_message = _chain_corner_pairs(obj, [first, second])
        if not corners:
            return False, message
        if radius <= 0.0:
            return False, "The fillet radius has to be bigger than zero."
        spec = corners[0]
        limit = min(spec["length_a"], spec["length_b"]) * math.tan(
            spec["angle"] * 0.5
        )
        if radius > limit + 1e-9 * max(1.0, limit):
            return False, (
                "The radius is too big for these segments; {:.4g} is the "
                "largest that fits.".format(limit)
            )
        was_fully_constrained = fully_constrained(obj)
        _weld_selected_coincident_joints(obj, [first, second])
        corner, message = _corner(obj, first, second)
        if corner is None:
            return False, message
    else:
        if radius <= 0.0:
            return False, "The fillet radius has to be bigger than zero."
        limit, _problem = fillet_limit(obj, first, second)
        if limit is not None and radius > limit + 1e-9 * max(1.0, limit):
            return False, (
                "The radius is too big for these segments; {:.4g} is the "
                "largest that fits.".format(limit)
            )
        was_fully_constrained = fully_constrained(obj)

    angle = corner["angle"]
    tangent = radius / math.tan(angle * 0.5)
    corner_at = corner["corner_at"]
    tangent_a = geometry.add(
        corner_at, geometry.scale(corner["direction_a"], tangent)
    )
    tangent_b = geometry.add(
        corner_at, geometry.scale(corner["direction_b"], tangent)
    )
    bisector = geometry.unit(
        geometry.add(corner["direction_a"], corner["direction_b"])
    )
    centre = geometry.add(
        corner_at, geometry.scale(bisector, radius / math.sin(angle * 0.5))
    )

    # The arc's middle point: on the bisector of the two radii, on the side
    # facing the corner, which is where the fillet bulges.  Three points are all
    # a real arc needs, so the sketch stores those and no chain.
    middle = geometry.add(
        centre,
        geometry.scale(
            geometry.unit(
                geometry.add(
                    geometry.unit(geometry.sub(tangent_a, centre)),
                    geometry.unit(geometry.sub(tangent_b, centre)),
                )
            ),
            radius,
        ),
    )

    # At the largest radius the tangent point lands on an arm's far end: the arm
    # is used up, so the arc starts (or ends) there and the empty arm is dropped.
    reach = 1e-9 * max(corner["length_a"], corner["length_b"], 1.0)
    used_a = corner["length_a"] - tangent <= reach
    used_b = corner["length_b"] - tangent <= reach
    keep_corner, auto_kept = _resolve_keep_corner(
        obj, corner, keep_corner, was_fully_constrained, used_a, used_b
    )

    points = corner["points"]
    base = len(points)
    new_points = []
    if used_a:
        tangent_a_index = corner["other_a"]
    else:
        tangent_a_index = base + len(new_points)
        new_points.append(tangent_a)
    middle_index = base + len(new_points)
    new_points.append(middle)
    if used_b:
        tangent_b_index = corner["other_b"]
    else:
        tangent_b_index = base + len(new_points)
        new_points.append(tangent_b)
    points = points + new_points

    rebuilt = []
    for position, (start, end_index) in enumerate(corner["pairs"]):
        if position == corner["first"]:
            if used_a:
                rebuilt.append(None)
            else:
                # The trim moves the corner end to the tangent point.  Keep the
                # direction, so Angle rows on this arm still measure the same
                # angle and a later solve does not turn the arm to suit them.
                rebuilt.append(
                    _trimmed_pair(
                        corner["pairs"][first], corner["corner"], tangent_a_index
                    )
                )
        elif position == corner["second"]:
            if used_b:
                rebuilt.append(None)
            else:
                rebuilt.append(
                    _trimmed_pair(
                        corner["pairs"][second], corner["corner"], tangent_b_index
                    )
                )
        else:
            rebuilt.append((start, end_index))

    if keep_corner:
        dropped, segment_map, added_arcs = _replace_corner_keeping_point(
            obj,
            corner,
            first,
            second,
            points,
            rebuilt,
            new_arcs=[(tangent_a_index, middle_index, tangent_b_index)],
        )
        _tie_corner_point(obj, corner["corner"], segment_map, first, second)
    else:
        dropped, segment_map, added_arcs = _replace_corner(
            obj,
            corner,
            first,
            second,
            points,
            rebuilt,
            new_arcs=[(tangent_a_index, middle_index, tangent_b_index)],
        )
    _tie_arc_to_arms(obj, segment_map, added_arcs[0], first, second, radius)
    released = _release_equal_lengths(
        obj, (segment_map.get(first), segment_map.get(second))
    )
    kept = _kept_corner_note(keep_corner, auto_kept)
    message = "Filleted the corner with an arc.{}{}{}".format(
        kept, _dropped_note(dropped, keep_corner), _released_note(released)
    )
    if details is not None:
        details.update(
            segment_map=segment_map,
            dropped=dropped,
            released=released,
            keep_corner=bool(keep_corner),
            auto_kept=bool(auto_kept),
        )
    if settle:
        message = _settle_corner_reshape(obj, message, was_fully_constrained)
    return True, message


def fillet_corner(obj, first, second, radius, keep_corner=None):
    """Round the corner two connected segments share, with an arc of *radius*."""
    return _fillet_corner_impl(
        obj, first, second, radius, keep_corner=keep_corner, settle=True
    )


def _tie_arc_to_arms(obj, segment_map, arc_index, first, second, radius):
    """Hold the fillet's new arc at its radius, tangent, with its middle set.

    The arc is built at the radius that was asked for and tangent to both arms,
    so the rows start satisfied.  What they change is what a later solve may do:
    with them the arc keeps that size, stays tangent and keeps its plane when
    constraints move the arms around it.  The ArcMid row holds the middle point
    halfway between the tangent points, so it cannot slide round the circle and
    draw the long way, and the middle is not a free degree of freedom.

    An arm that the fillet used up is no longer a segment, so it gets no
    Tangent row.  *segment_map* is the renumbering the reshape wrote, so each
    row names the arm where it is now; *arc_index* is the new arc's own index.
    """
    rows = [
        {
            "type": "Radius",
            "refs": [arc_index],
            "kinds": ["Arc"],
            "value": float(radius),
            # Marks the arc as a fillet for the solve, even when both arms are
            # used up and there is no Tangent row to recognise it by.
            "fillet": True,
        }
    ]
    for arm in (first, second):
        if arm not in segment_map:
            continue
        rows.append(
            {
                "type": "Tangent",
                "refs": [segment_map[arm], arc_index],
                "kinds": ["Segment", "Arc"],
            }
        )
    # The middle point is on the arc, so Radius and the Tangents fix the
    # circle but not where the arc ends: the middle can still slide round it
    # and draw the long way.  This row holds it halfway between the tangent
    # points, which is what makes the fillet fully constrained.
    rows.append(
        {"type": "ArcMid", "refs": [arc_index], "kinds": ["Arc"]}
    )
    # One call for the set: with auto remove redundants on, the sketch is
    # scanned once for the four rows instead of once per row.  The rows are the
    # new arc's own shape - they name an arc that did not exist before - so the
    # auto-remove check must not drop one as a repeat: without a Tangent the
    # arc slides along the arm it is not tied to, and the sketch loses the
    # degree of freedom the fillet closed.
    add_constraints(obj, rows, check_repeats=False)


def _tie_corner_point(obj, corner_index, segment_map, first, second):
    """Hold a kept corner on the line of each arm that is still there.

    A point on the endless line of a segment can lie past its end, which is
    where the corner of a fillet or chamfer is: the arms stop at the tangent or
    cut points.  One row per arm keeps the construction point where the two
    legs meet, so the constraints and dimensions that named the old corner
    still measure it.  A row that is already there, or an arm the reshape used
    up, adds nothing.
    """
    rows = []
    for arm in (first, second):
        if arm not in segment_map:
            continue
        refs = [corner_index, segment_map[arm]]
        if find_constraints(obj, "OnSegment", refs):
            continue
        rows.append(
            {
                "type": "OnSegment",
                "refs": refs,
                "kinds": ["Point", "Segment"],
            }
        )
    if rows:
        # These rows hold the kept corner on the arms.  A duplicate row was
        # checked above, and a corner on a fully constrained sketch can make
        # an OnSegment row rank-neutral; it must stay anyway.  Adding the batch
        # also avoids one full solver Jacobian per arm, which made a long
        # chain fillet take seconds.
        add_constraints(obj, rows, check_repeats=False)


def _tie_chamfer_cut_points(
    obj, corner_index, cut_a_index, cut_b_index, used_a, used_b, distance
):
    """Hold the cut points of a kept-corner chamfer at the typed distance.

    A chamfer is a straight segment between the two cut points.  With the
    corner kept construction, each cut point is held at the chamfer distance
    from it; the OnSegment rows already keep the arms running through the
    corner, so these rows pin the cut points and a fully constrained sketch
    stays fully constrained.  An arm that was used up ends at its old far point
    and needs no row of its own.
    """
    rows = []
    for used, cut_index in ((used_a, cut_a_index), (used_b, cut_b_index)):
        if used:
            continue
        rows.append(
            {
                "type": "Distance",
                "refs": [corner_index, cut_index],
                "value": float(distance),
            }
        )
    if rows:
        # The cut points are new, so these rows cannot repeat an older one.
        add_constraints(obj, rows, check_repeats=False)


def chamfer_limit(obj, first, second):
    """Largest cut that still fits the corner, as ``(distance, message)``.

    The distance is ``None`` when the two segments cannot be chamfered, and the
    message then says why.  A corner joined by a Coincident row counts like a
    shared-point corner.
    """
    corner, message = _corner(obj, first, second)
    if corner is not None:
        return min(corner["length_a"], corner["length_b"]), ""
    corners, _chain_message = _chain_corner_pairs(obj, [first, second])
    if corners:
        corner = corners[0]
        return min(corner["length_a"], corner["length_b"]), ""
    return None, message


def _chamfer_corner_impl(
    obj, first, second, distance, keep_corner=None, settle=True, details=None
):
    """Cut the corner two connected segments share with a straight edge.

    The 2D sketcher's equal-distance chamfer: both segments are trimmed back
    *distance* from the corner and one straight segment joins the two cut
    points.  Each trimmed arm keeps the direction it was stored in, so an Angle
    row that names it still measures the same angle.  A chamfer is that single
    segment, while a fillet's arc carries a middle point between its ends.  An
    EqualLength row that the trim makes untrue is changed to a Distance on the
    staying segment, the way a fillet does it.

    *keep_corner* works like it does for :func:`fillet_corner`.  It keeps the
    corner point as construction geometry instead of deleting it, held on the
    line of each arm that stays, so rows and dimensions that named the corner
    stay attached and still measure that point.  ``None`` uses the sketch's
    keep-corner option (the task panel's **Fillet/Chamfer: keep corner** box),
    and an explicit ``True`` keeps the corner on an under-constrained sketch
    too.  When the option is off and the sketch is fully constrained, a corner
    that rows name is kept automatically so those rows stay attached.  When
    the distance uses up both arms there is no leg line left to hold the corner
    on, so it is deleted either way.  A kept corner also gets a Distance row to
    each cut point at the chamfer distance, so the chamfer keeps its size and a
    fully constrained sketch is solved at the end and stays fully constrained;
    an under-constrained sketch is not solved, so the rest of its geometry
    stays where it is.

    Returns ``(True, message)``, or ``(False, message)`` saying what is wrong.
    """
    distance = float(distance)
    corner, message = _corner(obj, first, second)
    if corner is None:
        corners, _chain_message = _chain_corner_pairs(obj, [first, second])
        if not corners:
            return False, message
        if distance <= 0.0:
            return False, "The chamfer distance has to be bigger than zero."
        spec = corners[0]
        limit = min(spec["length_a"], spec["length_b"])
        if distance > limit + 1e-9 * max(1.0, limit):
            return False, (
                "The distance is too big for these segments; {:.4g} is the "
                "largest that fits.".format(limit)
            )
        was_fully_constrained = fully_constrained(obj)
        _weld_selected_coincident_joints(obj, [first, second])
        corner, message = _corner(obj, first, second)
        if corner is None:
            return False, message
    else:
        if distance <= 0.0:
            return False, "The chamfer distance has to be bigger than zero."
        limit, _problem = chamfer_limit(obj, first, second)
        if limit is not None and distance > limit + 1e-9 * max(1.0, limit):
            return False, (
                "The distance is too big for these segments; {:.4g} is the "
                "largest that fits.".format(limit)
            )
        was_fully_constrained = fully_constrained(obj)

    # At the largest distance the cut lands on an arm's far end: the arm is used
    # up, so the cut starts there and the empty arm is dropped rather than left
    # as a segment with no length.
    corner_at = corner["corner_at"]
    reach = 1e-9 * max(corner["length_a"], corner["length_b"], 1.0)
    used_a = corner["length_a"] - distance <= reach
    used_b = corner["length_b"] - distance <= reach
    keep_corner, auto_kept = _resolve_keep_corner(
        obj, corner, keep_corner, was_fully_constrained, used_a, used_b
    )

    points = corner["points"]
    base = len(points)
    new_points = []
    if used_a:
        cut_a_index = corner["other_a"]
    else:
        cut_a_index = base + len(new_points)
        new_points.append(
            geometry.add(
                corner_at, geometry.scale(corner["direction_a"], distance)
            )
        )
    if used_b:
        cut_b_index = corner["other_b"]
    else:
        cut_b_index = base + len(new_points)
        new_points.append(
            geometry.add(
                corner_at, geometry.scale(corner["direction_b"], distance)
            )
        )
    points = points + new_points

    rebuilt = []
    for position, pair in enumerate(corner["pairs"]):
        if position == corner["first"]:
            rebuilt.append(
                None
                if used_a
                else _trimmed_pair(pair, corner["corner"], cut_a_index)
            )
        elif position == corner["second"]:
            rebuilt.append(
                None
                if used_b
                else _trimmed_pair(pair, corner["corner"], cut_b_index)
            )
        else:
            rebuilt.append(pair)
    rebuilt.append((cut_a_index, cut_b_index))

    if keep_corner:
        dropped, segment_map, _added_arcs = _replace_corner_keeping_point(
            obj, corner, first, second, points, rebuilt
        )
        _tie_corner_point(obj, corner["corner"], segment_map, first, second)
        _tie_chamfer_cut_points(
            obj,
            corner["corner"],
            cut_a_index,
            cut_b_index,
            used_a,
            used_b,
            distance,
        )
    else:
        dropped, segment_map, _added_arcs = _replace_corner(
            obj, corner, first, second, points, rebuilt
        )
    released = _release_equal_lengths(
        obj, (segment_map.get(first), segment_map.get(second))
    )
    kept = _kept_corner_note(keep_corner, auto_kept)
    message = "Chamfered the corner.{}{}{}".format(
        kept, _dropped_note(dropped, keep_corner), _released_note(released)
    )
    if details is not None:
        details.update(
            segment_map=segment_map,
            dropped=dropped,
            released=released,
            keep_corner=bool(keep_corner),
            auto_kept=bool(auto_kept),
        )
    if settle:
        message = _settle_corner_reshape(obj, message, was_fully_constrained)
    return True, message


def chamfer_corner(obj, first, second, distance, keep_corner=None):
    """Cut the corner two connected segments share with a straight edge."""
    return _chamfer_corner_impl(
        obj, first, second, distance, keep_corner=keep_corner, settle=True
    )


def _coincident_point_roots(obj):
    """Map each point to its joint group under the Coincident rows."""
    point_count = len(obj.Points)
    parents = {}

    def find(point):
        root = point
        while parents.get(root, root) != root:
            root = parents[root]
        while point != root:
            parent = parents.get(point, point)
            parents[point] = root
            point = parent
        return root

    def is_ref(ref):
        return ref == ORIGIN or 0 <= ref < point_count

    for row in constraints_of(obj):
        if not isinstance(row, dict) or row.get("type") != "Coincident":
            continue
        refs = row.get("refs") or []
        if len(refs) != 2:
            continue
        try:
            first, second = int(refs[0]), int(refs[1])
        except (TypeError, ValueError):
            continue
        if not (is_ref(first) and is_ref(second)):
            continue
        first_root = find(first)
        second_root = find(second)
        if first_root != second_root:
            parents[second_root] = first_root
    return find


def _replace_point_references(obj, old, new):
    """Name point *new* wherever the sketch named point *old*.

    Used before two points tied by a Coincident are merged for a chain fillet
    or chamfer.  The old point is still in the list here; :func:`delete_point`
    removes it afterwards and renumbers everything that stayed.
    """
    point_count = len(obj.Points)

    def mapped(value):
        try:
            number = int(value)
        except (TypeError, ValueError):
            return value
        return new if number == old else number

    pairs = segments(obj)
    obj.Segments = [mapped(value) for pair in pairs for value in pair]
    triples = [
        tuple(mapped(point) for point in triple) for triple in arcs(obj)
    ]
    _set_arcs(
        obj,
        triples,
        construction(obj, "Arc"),
        group_membership(obj, "Arc"),
    )
    circle_entries = [
        (mapped(centre), mapped(rim))
        for centre, rim in circles(obj)
    ]
    _set_circles(
        obj,
        circle_entries,
        circle_normals(obj),
        construction(obj, "Circle"),
        group_membership(obj, "Circle"),
    )
    ellipse_entries = []
    for entry in ellipses(obj):
        copied = copy.deepcopy(entry)
        for key in ("center", "major", "minor"):
            if copied.get(key) is not None:
                copied[key] = mapped(copied[key])
        ellipse_entries.append(copied)
    _set_ellipses(
        obj,
        ellipse_entries,
        construction(obj, "Ellipse"),
        group_membership(obj, "Ellipse"),
    )
    bspline_entries = []
    for entry in bsplines(obj):
        copied = copy.deepcopy(entry)
        copied["poles"] = [mapped(pole) for pole in copied.get("poles") or []]
        bspline_entries.append(copied)
    _set_bsplines(
        obj,
        bspline_entries,
        construction(obj, "BSpline"),
        group_membership(obj, "BSpline"),
    )
    _remap_helices(
        obj,
        point_map={number: mapped(number) for number in range(point_count)},
    )

    kept = []
    seen_coincident = set()
    for constraint in constraints_of(obj):
        if not isinstance(constraint, dict):
            kept.append(constraint)
            continue
        row = dict(constraint)
        if row.get("corner") is not None:
            try:
                corner = int(row["corner"])
            except (TypeError, ValueError):
                pass
            else:
                if corner == old:
                    row["corner"] = new
        kind = row.get("type")
        refs = list(row.get("refs") or [])
        if kind in POINT_REF_KINDS:
            refs = [mapped(ref) for ref in refs]
        elif kind in ("OnCircle", "OnSegment", "OnArc"):
            if len(refs) >= 1:
                refs[0] = mapped(refs[0])
        elif kind == "SymmetricLine":
            refs = [mapped(ref) for ref in refs]
        row["refs"] = refs
        if kind == "Coincident":
            if len(refs) == 2 and refs[0] == refs[1]:
                continue
            try:
                key = tuple(sorted(int(ref) for ref in refs))
            except (TypeError, ValueError):
                key = tuple(refs)
            if key in seen_coincident:
                continue
            seen_coincident.add(key)
        kept.append(row)
    _set_constraints(obj, kept)


def _weld_selected_coincident_joints(obj, selected):
    """Turn Coincident-joined chain ends into shared-point corners.

    The corner reshape works on one shared point.  Before it runs, every joint
    of the selected segments whose ends are tied by Coincident rows is fused to
    one point, keeping the lowest index; constraints on either point are
    remapped so nothing is lost.
    """
    indices = []
    for raw in selected or ():
        try:
            index = int(raw)
        except (TypeError, ValueError):
            continue
        if index not in indices:
            indices.append(index)
    for _pass in range(len(obj.Points) + 1):
        pairs = segments(obj)
        find = _coincident_point_roots(obj)
        groups = {}
        for index in indices:
            if not 0 <= index < len(pairs):
                continue
            first, second = pairs[index]
            for point in (first, second):
                if 0 <= point < len(obj.Points):
                    groups.setdefault(find(point), set()).add(point)
        merge = None
        for root in sorted(groups):
            points = sorted(groups[root])
            if len(points) > 1:
                merge = (points[0], points[-1])
                break
        if merge is None:
            return
        keep, remove = merge
        _replace_point_references(obj, remove, keep)
        delete_point(obj, remove)


def _chain_corner_pairs(obj, selected):
    """Eligible corners between the selected straight segments.

    A joint is a shared point or two ends tied by Coincident constraints, as
    in chain selection.  Curved elements are not segments and are ignored.
    Straight segments that continue in one line have no corner to shape and
    are skipped too.  Returns ``(corners, message)`` with one dict per corner
    holding its segment pair and angle, or ``None`` with the reason nothing
    can be done.
    """
    pairs = segments(obj)
    indices = []
    for raw in selected or ():
        try:
            index = int(raw)
        except (TypeError, ValueError):
            continue
        if 0 <= index < len(pairs) and index not in indices:
            indices.append(index)
    indices.sort()
    if len(indices) < 2:
        return None, "Select two connected segments."
    find = _coincident_point_roots(obj)
    all_segments_at = {}
    for index, (start, end) in enumerate(pairs):
        for root in {find(start), find(end)}:
            all_segments_at.setdefault(root, set()).add(index)
    selected_at = {}
    for index in indices:
        start, end = pairs[index]
        for root in {find(start), find(end)}:
            selected_at.setdefault(root, set()).add(index)
    points = [tuple(float(c) for c in point) for point in obj.Points]

    def endpoint_in(segment, root):
        start, end = pairs[segment]
        if find(start) == root:
            return start
        return end

    corners = []
    for root in sorted(selected_at):
        touching = selected_at[root]
        if len(touching) > 2:
            return None, "A corner is shared by more than two segments."
        if len(touching) != 2:
            continue
        if len(all_segments_at.get(root, ())) > 2:
            return None, "That corner is shared by more than two segments."
        first, second = sorted(touching)
        point_a = endpoint_in(first, root)
        point_b = endpoint_in(second, root)
        other_a = pairs[first][1] if pairs[first][0] == point_a else pairs[first][0]
        other_b = pairs[second][1] if pairs[second][0] == point_b else pairs[second][0]
        corner_a = points[point_a]
        corner_b = points[point_b]
        away_a = geometry.sub(points[other_a], corner_a)
        away_b = geometry.sub(points[other_b], corner_b)
        length_a = geometry.length(away_a)
        length_b = geometry.length(away_b)
        if min(length_a, length_b) < 1e-9:
            return None, "One of the segments has no length."
        direction_a = geometry.scale(away_a, 1.0 / length_a)
        direction_b = geometry.scale(away_b, 1.0 / length_b)
        cosine = max(-1.0, min(1.0, geometry.dot(direction_a, direction_b)))
        angle = math.acos(cosine)
        if angle < 1e-6 or angle > math.pi - 1e-6:
            continue
        corners.append(
            {
                "first": first,
                "second": second,
                "angle": angle,
                "length_a": length_a,
                "length_b": length_b,
            }
        )
    if not corners:
        if len(indices) == 2:
            return None, (
                "The two segments have to meet at a point: select two connected "
                "segments."
            )
        return None, "The selected segments have no connected corners to shape."
    return corners, ""


def _chain_limit(obj, selected, fillet):
    """Largest shared size that fits every corner of a selected chain.

    Adjacent corners trim the same segment from both ends, so the limit of one
    corner alone is not enough: the trims on each segment must fit its whole
    length together.  A fillet trims ``size / tan(angle / 2)`` at a corner and
    a chamfer trims ``size`` at each end.
    """
    pairs, problem = _chain_corner_pairs(obj, selected)
    if pairs is None:
        return None, problem
    all_pairs = segments(obj)
    points = [tuple(float(c) for c in point) for point in obj.Points]
    needs = {}
    for corner in pairs:
        first = corner["first"]
        second = corner["second"]
        factor = (
            1.0 / math.tan(corner["angle"] * 0.5) if fillet else 1.0
        )
        needs[first] = needs.get(first, 0.0) + factor
        needs[second] = needs.get(second, 0.0) + factor
    limit = math.inf
    for index, factor in needs.items():
        if factor <= 1e-15:
            continue
        start, end = all_pairs[index]
        try:
            length = geometry.length(
                geometry.sub(points[start], points[end])
            )
        except (IndexError, TypeError, ValueError):
            return None, "One of the segments has no length."
        limit = min(limit, length / factor)
    if not math.isfinite(limit) or limit <= 0.0:
        return None, "The selected segments have no corner to shape."
    return float(limit), ""


def fillet_chain_limit(obj, segments):
    """Largest radius that fits every corner of the selected chain."""
    return _chain_limit(obj, segments, True)


def chamfer_chain_limit(obj, segments):
    """Largest distance that fits every corner of the selected chain."""
    return _chain_limit(obj, segments, False)


def _reshape_chain(obj, selected, size, fillet, keep_corner):
    """Shape every eligible corner in *selected* with one shared size."""
    pairs, problem = _chain_corner_pairs(obj, selected)
    if pairs is None:
        return False, problem
    all_pairs = segments(obj)
    selected_indices = []
    for raw in selected or ():
        try:
            index = int(raw)
        except (TypeError, ValueError):
            continue
        if 0 <= index < len(all_pairs) and index not in selected_indices:
            selected_indices.append(index)
    value = float(size)
    if value <= 0.0:
        return False, (
            "The fillet radius has to be bigger than zero."
            if fillet
            else "The chamfer distance has to be bigger than zero."
        )
    limit, problem = _chain_limit(obj, selected, fillet)
    if limit is not None and value > limit + 1e-9 * max(1.0, limit):
        return False, (
            "The {} is too big for these segments; {:.4g} is the largest "
            "that fits.".format("radius" if fillet else "distance", limit)
        )
    was_fully_constrained = fully_constrained(obj)
    _weld_selected_coincident_joints(obj, selected)
    current = {index: index for index in range(len(all_pairs))}
    impl = _fillet_corner_impl if fillet else _chamfer_corner_impl
    corners_done = 0
    dropped = 0
    released = 0
    kept_any = False
    auto_kept_any = False
    for corner in pairs:
        original_first = corner["first"]
        original_second = corner["second"]
        first = current.get(original_first)
        second = current.get(original_second)
        if first is None or second is None:
            continue
        details = {}
        ok, message = impl(
            obj,
            first,
            second,
            value,
            keep_corner=keep_corner,
            settle=False,
            details=details,
        )
        if not ok:
            return False, message
        corners_done += 1
        dropped += int(details.get("dropped") or 0)
        released += int(details.get("released") or 0)
        kept_any = kept_any or bool(details.get("keep_corner"))
        auto_kept_any = auto_kept_any or bool(details.get("auto_kept"))
        segment_map = details.get("segment_map") or {}
        updated = {}
        for original, index in current.items():
            mapped = segment_map.get(index)
            if mapped is not None:
                updated[original] = mapped
        current = updated
    if corners_done == 0:
        return False, "The selected segments have no connected corners to shape."
    if fillet:
        message = (
            "Filleted the corner with an arc."
            if corners_done == 1
            else "Filleted {} corners with arcs.".format(corners_done)
        )
    else:
        message = (
            "Chamfered the corner."
            if corners_done == 1
            else "Chamfered {} corners.".format(corners_done)
        )
    if kept_any:
        if auto_kept_any:
            message += (
                " A corner is kept as a construction point so the sketch "
                "stays fully constrained."
            )
        elif corners_done == 1:
            message += " The corner is kept as a construction point."
        else:
            message += " The corners are kept as construction points."
    if dropped:
        message += " {} constraint(s) had nothing left to hold and were removed.".format(
            dropped
        )
    if released:
        message += _released_note(released)
    message = _settle_corner_reshape(obj, message, was_fully_constrained)
    return True, message


def fillet_chain(obj, segments, radius, keep_corner=None):
    """Round every corner of a selected open or closed segment chain."""
    return _reshape_chain(obj, segments, radius, True, keep_corner)


def chamfer_chain(obj, segments, distance, keep_corner=None):
    """Cut every corner of a selected open or closed segment chain."""
    return _reshape_chain(obj, segments, distance, False, keep_corner)


# -- solving -------------------------------------------------------------------


def fully_constrained(obj):
    """True when the last solve left no degree of freedom: nothing else fits."""
    return bool(
        getattr(obj, "SolvedOK", False)
        and getattr(obj, "DoF", -1) == 0
        and len(getattr(obj, "Points", ())) > 0
    )


def _distance_between(first, second):
    return math.dist(first, second)


def _basis_coefficients(basis, vector):
    """Coordinates of *vector* in a non-coplanar basis of three vectors."""
    first, second, third = basis
    determinant = geometry.dot(first, geometry.cross(second, third))
    if abs(determinant) < 1e-15:
        return None
    return [
        geometry.dot(vector, geometry.cross(second, third)) / determinant,
        geometry.dot(first, geometry.cross(vector, third)) / determinant,
        geometry.dot(first, geometry.cross(second, vector)) / determinant,
    ]


def _rigid_group_constraint(obj, entry):
    """Build the hidden solver row that holds one group rigid in 3D.

    The row is generated fresh from the group's current geometry.  Anchors are
    picked by the affine dimension of the group: one point for coincident
    points, two for a line, three for a plane and four for a solid frame.  Only
    anchor lengths and angles are held, plus each remaining point's coordinates
    in that frame, so the group has the 3, 5 or 6 degrees of freedom of a rigid
    body instead of the over-constrained complete graph.  A circle's normal is
    held to the frame as well, which adds its free normal variable in the
    solver.  Returns ``None`` for a group without enough geometry to need a
    row.
    """
    group_id = int(entry.get("id") or 0)
    point_ids = []
    for raw in entry.get("points") or []:
        try:
            index = int(raw)
        except (TypeError, ValueError):
            continue
        if 0 <= index < len(obj.Points) and index not in point_ids:
            point_ids.append(index)
    point_ids.sort()
    if len(point_ids) < 2:
        return None
    coords = {
        index: tuple(float(c) for c in obj.Points[index]) for index in point_ids
    }
    scale = max(
        [1.0]
        + [abs(value) for point in coords.values() for value in point]
    )
    epsilon = 1e-9 * scale
    pair = None
    longest = -1.0
    for first in range(len(point_ids)):
        for second in range(first + 1, len(point_ids)):
            distance = _distance_between(
                coords[point_ids[first]], coords[point_ids[second]]
            )
            if distance > longest:
                longest = distance
                pair = (point_ids[first], point_ids[second])

    def circle_normals_for(dimension, basis):
        normals = []
        for raw in entry.get("circles") or []:
            try:
                circle_index = int(raw)
            except (TypeError, ValueError):
                continue
            if not 0 <= circle_index < len(circles(obj)):
                continue
            facing = element_normal(obj, "Circle", circle_index)
            if facing is None:
                continue
            facing = geometry.unit(tuple(float(c) for c in facing))
            if geometry.length(facing) < 1e-12:
                continue
            if dimension == 1:
                dot_value = geometry.dot(facing, basis[0])
                normals.append(
                    {"circle": circle_index, "mode": 1, "dot": dot_value}
                )
            else:
                coefficients = _basis_coefficients(basis, facing)
                if coefficients is None:
                    continue
                normals.append(
                    {
                        "circle": circle_index,
                        "mode": dimension,
                        "coeffs": coefficients,
                    }
                )
        return normals

    if pair is None or longest <= epsilon:
        anchor = point_ids[0]
        origin = coords[anchor]
        members = [
            [index, []]
            for index in point_ids
            if index != anchor
        ]
        return {
            "type": "RigidGroup",
            "group_id": group_id,
            "group": True,
            "dimension": 0,
            "anchors": [anchor],
            "frame": [],
            "members": members,
            "normals": [],
            "hidden_label": "Group {}".format(group_id),
        }

    anchor_a, anchor_b = pair
    origin = coords[anchor_a]
    u = geometry.sub(coords[anchor_b], origin)
    length_u = geometry.length(u)
    unit_u = geometry.unit(u)
    perpendicular = {}
    for index in point_ids:
        if index in (anchor_a, anchor_b):
            continue
        offset = geometry.sub(coords[index], origin)
        along = geometry.dot(offset, unit_u)
        normal_part = geometry.sub(offset, geometry.scale(unit_u, along))
        perpendicular[index] = (geometry.length(normal_part), along)
    far_line = max(perpendicular, key=lambda key: perpendicular[key][0]) if perpendicular else None
    if far_line is None or perpendicular[far_line][0] <= epsilon:
        members = []
        u_squared = geometry.dot(u, u)
        for index in point_ids:
            if index in (anchor_a, anchor_b):
                continue
            offset = geometry.sub(coords[index], origin)
            alpha = geometry.dot(offset, u) / u_squared
            members.append([index, [alpha]])
        return {
            "type": "RigidGroup",
            "group_id": group_id,
            "group": True,
            "dimension": 1,
            "anchors": [anchor_a, anchor_b],
            "frame": [length_u],
            "members": members,
            "normals": circle_normals_for(1, [unit_u]),
            "hidden_label": "Group {}".format(group_id),
        }

    anchor_c = far_line
    v = geometry.sub(coords[anchor_c], origin)
    length_v = geometry.length(v)
    unit_v = geometry.unit(v)
    plane_normal = geometry.cross(u, v)
    plane_length = geometry.length(plane_normal)
    plane_unit = geometry.unit(plane_normal)
    out_of_plane = {
        index: abs(geometry.dot(plane_unit, geometry.sub(coords[index], origin)))
        for index in point_ids
        if index not in (anchor_a, anchor_b, anchor_c)
    }
    far_plane = (
        max(out_of_plane, key=lambda key: out_of_plane[key])
        if out_of_plane
        else None
    )
    if far_plane is None or out_of_plane[far_plane] <= epsilon:
        uu = geometry.dot(u, u)
        uv = geometry.dot(u, v)
        vv = geometry.dot(v, v)
        determinant = uu * vv - uv * uv
        members = []
        if abs(determinant) > 1e-15:
            for index in point_ids:
                if index in (anchor_a, anchor_b, anchor_c):
                    continue
                offset = geometry.sub(coords[index], origin)
                rhs_u = geometry.dot(offset, u)
                rhs_v = geometry.dot(offset, v)
                alpha = (rhs_u * vv - rhs_v * uv) / determinant
                beta = (rhs_v * uu - rhs_u * uv) / determinant
                members.append([index, [alpha, beta]])
        return {
            "type": "RigidGroup",
            "group_id": group_id,
            "group": True,
            "dimension": 2,
            "anchors": [anchor_a, anchor_b, anchor_c],
            "frame": [
                length_u,
                length_v,
                geometry.dot(u, v) / (length_u * length_v),
            ],
            "members": members,
            "normals": circle_normals_for(2, [u, v, plane_normal]),
            "hidden_label": "Group {}".format(group_id),
        }

    anchor_d = far_plane
    w = geometry.sub(coords[anchor_d], origin)
    basis = [u, v, w]
    length_w = geometry.length(w)
    if plane_length <= 1e-15 or length_w <= epsilon:
        return None
    members = []
    for index in point_ids:
        if index in (anchor_a, anchor_b, anchor_c, anchor_d):
            continue
        offset = geometry.sub(coords[index], origin)
        coefficients = _basis_coefficients(basis, offset)
        if coefficients is None:
            continue
        members.append([index, coefficients])
    return {
        "type": "RigidGroup",
        "group_id": group_id,
        "group": True,
        "dimension": 3,
        "anchors": [anchor_a, anchor_b, anchor_c, anchor_d],
        "frame": [
            length_u,
            length_v,
            length_w,
            geometry.dot(u, v) / (length_u * length_v),
            geometry.dot(u, w) / (length_u * length_w),
            geometry.dot(v, w) / (length_v * length_w),
        ],
        "members": members,
        "normals": circle_normals_for(3, basis),
        "hidden_label": "Group {}".format(group_id),
    }


def _grouped_helix_internal(obj):
    """Helper points and clock lines of helices that already sit in a group."""
    helper_points = set()
    clock_lines = set()
    flags = group_membership(obj, "Helix")
    for index, entry in enumerate(helices(obj)):
        if not isinstance(entry, dict):
            continue
        try:
            grouped = index < len(flags) and int(flags[index]) > 0
        except (TypeError, ValueError):
            grouped = False
        if not grouped:
            continue
        for key in ("start_point", "end_point", "centre"):
            try:
                point = int(entry.get(key))
            except (TypeError, ValueError):
                continue
            if point >= 0:
                helper_points.add(point)
        for key in ("start_line", "end_line"):
            value = entry.get(key)
            if value is None:
                continue
            try:
                line = int(value)
            except (TypeError, ValueError):
                continue
            if line >= 0:
                clock_lines.add(line)
    return helper_points, clock_lines


def _is_grouped_helix_row(constraint, helper_points, clock_lines):
    """Whether a helix's own helper row should step aside for its rigid group."""
    if not isinstance(constraint, dict):
        return False
    kind = str(constraint.get("type") or "")
    refs = list(constraint.get("refs") or ())
    if kind == "ClockAngle" and len(refs) == 1:
        try:
            return int(refs[0]) in clock_lines
        except (TypeError, ValueError):
            return False
    if kind == "Coincident" and constraint.get("helix_auto"):
        for ref in refs:
            try:
                if int(ref) in helper_points:
                    return True
            except (TypeError, ValueError):
                continue
    return False


def _rigid_rotation_basis(old_points, new_points):
    """Old and new orthonormal frames of a moved rigid point set.

    Returns ``(e1, e2, e3, f1, f2, f3)`` where the old frame maps to the new
    one, or ``None`` when the points do not span a plane.
    """
    count = len(old_points)
    if count < 3 or len(new_points) != count:
        return None
    origin_old = old_points[0]
    origin_new = new_points[0]
    first = None
    longest = 0.0
    for index in range(1, count):
        distance = geometry.length(geometry.sub(old_points[index], origin_old))
        if distance > longest:
            longest = distance
            first = index
    if first is None or longest < 1e-12:
        return None
    e1 = geometry.unit(geometry.sub(old_points[first], origin_old))
    f1 = geometry.unit(geometry.sub(new_points[first], origin_new))
    if geometry.length(e1) < 1e-9 or geometry.length(f1) < 1e-9:
        return None
    second = None
    widest = 0.0
    for index in range(1, count):
        if index == first:
            continue
        offset = geometry.sub(old_points[index], origin_old)
        across = geometry.sub(offset, geometry.scale(e1, geometry.dot(offset, e1)))
        width = geometry.length(across)
        if width > widest:
            widest = width
            second = index
    if second is None or widest <= 1e-9 * max(1.0, longest):
        return None
    e2 = geometry.unit(
        geometry.sub(
            geometry.sub(old_points[second], origin_old),
            geometry.scale(
                e1, geometry.dot(geometry.sub(old_points[second], origin_old), e1)
            ),
        )
    )
    offset_new = geometry.sub(new_points[second], origin_new)
    across_new = geometry.sub(
        offset_new, geometry.scale(f1, geometry.dot(offset_new, f1))
    )
    if geometry.length(across_new) < 1e-9:
        return None
    f2 = geometry.unit(across_new)
    e3 = geometry.unit(geometry.cross(e1, e2))
    f3 = geometry.unit(geometry.cross(f1, f2))
    if min(geometry.length(e3), geometry.length(f3)) < 1e-9:
        return None
    return e1, e2, e3, f1, f2, f3


def _apply_rigid_rotation(vector, basis):
    """Rotate *vector* by the rigid frame change in *basis*."""
    e1, e2, e3, f1, f2, f3 = basis
    moved = (0.0, 0.0, 0.0)
    for old_axis, new_axis in ((e1, f1), (e2, f2), (e3, f3)):
        moved = geometry.add(
            moved,
            geometry.scale(new_axis, geometry.dot(old_axis, vector)),
        )
    return moved


def _update_grouped_spiral_frames(obj, old_points, new_points):
    """Turn grouped spiral plane frames with their rigid group's rotation."""
    entries = helices(obj)
    if not entries:
        return False
    flags = group_membership(obj, "Helix")
    affected = {}
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            continue
        kind = str(entry.get("kind") or "path")
        if kind != "spiral" and not entry.get("clock_frame"):
            continue
        try:
            group_id = int(flags[index]) if index < len(flags) else 0
        except (TypeError, ValueError):
            group_id = 0
        if group_id <= 0:
            continue
        affected.setdefault(group_id, []).append(index)
    if not affected:
        return False
    entries = [copy.deepcopy(entry) for entry in entries]
    constraints = [
        copy.deepcopy(row) if isinstance(row, dict) else row
        for row in constraints_of(obj)
    ]
    changed = False
    for group_id, indices in sorted(affected.items()):
        member_ids = [
            point
            for point in group_points_of(obj, group_id)
            if 0 <= point < len(old_points) and point < len(new_points)
        ]
        if len(member_ids) < 3:
            continue
        old_coords = [tuple(float(c) for c in old_points[point]) for point in member_ids]
        new_coords = [tuple(float(c) for c in new_points[point]) for point in member_ids]
        basis = _rigid_rotation_basis(old_coords, new_coords)
        if basis is None:
            continue
        for index in indices:
            entry = entries[index]
            is_spiral = str(entry.get("kind") or "path") == "spiral"
            try:
                if is_spiral:
                    old_normal = geometry.unit(
                        tuple(float(c) for c in (entry.get("normal") or (0.0, 0.0, 1.0)))
                    )
                    old_reference = tuple(
                        float(c)
                        for c in (
                            entry.get("reference") or helix.plane_reference(old_normal)
                        )
                    )
                else:
                    frame = entry.get("clock_frame") or {}
                    old_normal = geometry.unit(
                        tuple(float(c) for c in frame.get("normal"))
                    )
                    old_reference = tuple(
                        float(c) for c in frame.get("reference")
                    )
            except (TypeError, ValueError):
                continue
            if geometry.length(old_normal) < 1e-9:
                old_normal = (0.0, 0.0, 1.0)
                old_reference = helix.plane_reference(old_normal)
            new_normal = geometry.unit(_apply_rigid_rotation(old_normal, basis))
            if geometry.length(new_normal) < 1e-9:
                continue
            rotated_reference = _apply_rigid_rotation(old_reference, basis)
            reference = geometry.sub(
                rotated_reference,
                geometry.scale(new_normal, geometry.dot(rotated_reference, new_normal)),
            )
            if geometry.length(reference) <= 1e-12:
                new_reference = helix.plane_reference(new_normal)
            else:
                new_reference = geometry.unit(reference)
            if (
                geometry.length(geometry.sub(new_normal, old_normal)) <= 1e-10
                and geometry.length(geometry.sub(new_reference, old_reference)) <= 1e-10
            ):
                continue
            if is_spiral:
                entry["normal"] = [float(c) for c in new_normal]
                entry["reference"] = [float(c) for c in new_reference]
            else:
                entry["clock_frame"] = {
                    "normal": [float(c) for c in new_normal],
                    "reference": [float(c) for c in new_reference],
                }
            for key in ("start_line", "end_line"):
                line = entry.get(key)
                if line is None:
                    continue
                try:
                    line_index = int(line)
                except (TypeError, ValueError):
                    continue
                row_index = _helix_row_index(constraints, line_index)
                if row_index is None:
                    continue
                row = constraints[row_index]
                if not isinstance(row, dict) or row.get("type") != "ClockAngle":
                    continue
                row["normal"] = [float(c) for c in new_normal]
                row["reference"] = [float(c) for c in new_reference]
            changed = True
    if changed:
        _set_helices(obj, entries)
        _set_constraints(obj, constraints)
    return changed


def _mark_grouped_helix_constraints(obj, constraints):
    """Copies of *constraints* with grouped helix helper rows flagged."""
    helper_points, clock_lines = _grouped_helix_internal(obj)
    if not helper_points and not clock_lines:
        return list(constraints)
    marked = []
    for row in constraints:
        if _is_grouped_helix_row(row, helper_points, clock_lines):
            row = dict(row, helix_grouped_skip=True)
        marked.append(row)
    return marked


def _constraints_with_hidden(obj, constraints=None):
    """The solve constraints plus hidden rigid-group rows.

    Returns ``(constraints, hidden_indices)``.  Every rigid group with two or
    more points gets one hidden RigidGroup row, rebuilt from the current
    geometry.  These rows are not stored in the sketch's visible constraint
    list, so no command can remove them and the constraint list does not count
    them.  A grouped helix's own helper rows are flagged so the rigid-group row
    governs its shape without fighting a turn in 3D; the stored rows stay
    untouched.
    """
    base = _mark_grouped_helix_constraints(
        obj, list(constraints_of(obj) if constraints is None else constraints)
    )
    extras = []
    hidden = []
    for entry in groups(obj):
        constraint = _rigid_group_constraint(obj, entry)
        if constraint is None:
            continue
        hidden.append(len(base) + len(extras))
        extras.append(constraint)
    return base + extras, tuple(hidden)


def fixed_points(obj, points=None):
    """Indices of points the constraints hold completely in place.

    With *points* given, only those indices are checked; without it, every
    point is.  A point a Lock constraint pins is fixed without measuring the
    constraint Jacobian, which keeps the common case cheap.
    """
    count = len(obj.Points)
    if points is None:
        wanted = set(range(count))
    else:
        wanted = set()
        for index in points:
            try:
                number = int(index)
            except (TypeError, ValueError):
                continue
            if 0 <= number < count:
                wanted.add(number)
    if not wanted:
        return set()
    constraints, _hidden = _constraints_with_hidden(obj)
    if not constraints:
        return set()
    pinned = solver.locked_points(constraints) & wanted
    if pinned == wanted:
        return pinned
    measured = solver.fixed_points(
        [tuple(point) for point in obj.Points],
        list(obj.Segments),
        constraints,
        plane_origin=tuple(obj.PlaneOrigin),
        plane_normal=tuple(obj.PlaneNormal),
        arcs=arcs(obj),
        circles=_solver_circles(obj),
    )
    return (measured & wanted) | pinned


def fixed_elements(obj):
    """Indices of the points and elements the constraints hold in place.

    Returns ``(points, segments, arcs, circles, bsplines, ellipses)``, each a
    set of indices.  An element counts as fixed only when every point that
    defines it is fixed: both ends of a segment, all three points of an arc,
    the centre and rim point of a circle, every control pole of a B-spline, and
    the centre and two radius points of an ellipse.  A further
    point held on a circle's rim can still slide round it and does not make the
    circle movable: the view and the drag rule use this same rule, so the green
    mark and the refused drag agree.
    """
    held = fixed_points(obj)
    return (
        held,
        {
            index
            for index, (start, end) in enumerate(segments(obj))
            if start in held and end in held
        },
        {
            index
            for index, triple in enumerate(arcs(obj))
            if all(ref in held for ref in triple)
        },
        {
            index
            for index, (centre, rim) in enumerate(circles(obj))
            if centre in held and rim in held
        },
        {
            index
            for index, entry in enumerate(bsplines(obj))
            if entry and all(ref in held for ref in bspline_poles(obj, index))
        },
        {
            index
            for index in range(len(ellipses(obj)))
            if ellipse_points(obj, index)
            and all(ref in held for ref in ellipse_points(obj, index))
        },
    )


def mobility_key(obj):
    """A hashable picture of everything the fixed-point check reads.

    The key holds the point count and coordinates, the elements, the B-spline
    definitions, the circle normals, the constraints and the sketch plane.  The
    view reuses its last answer while a drag moves points, so a repaint does not
    pay for a new constraint Jacobian; outside a drag any change here measures
    again.
    """

    def freeze(value):
        if isinstance(value, dict):
            return tuple(
                sorted((str(key), freeze(item)) for key, item in value.items())
            )
        if isinstance(value, (list, tuple)):
            return tuple(freeze(item) for item in value)
        if value is None or isinstance(value, (str, int, float, bool)):
            return value
        return repr(value)

    points = tuple(tuple(float(c) for c in point) for point in obj.Points)
    return (
        len(points),
        points,
        tuple(int(index) for index in obj.Segments),
        tuple(int(index) for index in (getattr(obj, "Arcs", ()) or ())),
        tuple(int(index) for index in (getattr(obj, "Circles", ()) or ())),
        tuple(freeze(entry) for entry in bsplines(obj)),
        tuple(
            tuple(float(c) for c in normal)
            for normal in circle_normals(obj)
        ),
        tuple(
            tuple(group_membership(obj, kind)) for kind in GROUP_FLAG_KINDS
        ),
        tuple(freeze(row) for row in constraints_of(obj)),
        tuple(float(c) for c in obj.PlaneOrigin),
        tuple(float(c) for c in obj.PlaneNormal),
    )


def _invalidate_solver_state(obj):
    """Clear the last solve's result after a reshape that did not solve.

    An under-constrained fillet and every chamfer are built already tangent and
    at the size asked for, so they do not need a solve - and solving there would
    drag the rest of an under-constrained sketch.  The new points and trimmed
    arms do change the degrees of freedom, though, and the old green
    fully-constrained flag would then be a lie.  The next solve fills the
    result in again.  A fillet on a fully constrained sketch solves itself, so
    it does not come here.
    """
    obj.SolvedOK = False
    obj.DoF = -1
    obj.FullyConstrained = False
    obj.SolverMessage = "The sketch changed since the last solve."


def _unfold_fillet_arcs(points, segments, arcs, circles, constraints):
    """Put every fillet arc back on the short way round its circle.

    A new fillet's middle point is held halfway between its ends by its ArcMid
    row.  An older fillet has no such row: the circle is set by three points, so
    sliding the middle along that circle keeps the Radius and the Tangent rows
    satisfied.  A solve may slide it past the chord, and the arc then draws the
    long way round - the fillet looks folded back across the corner even though
    it is still tangent and the size asked for.  The point across the centre is
    on the other side of every chord, so it stays on the same circle and puts
    the short way back.  An arc is a fillet here when it has a Radius or
    Diameter row and a Tangent row to a segment.  A middle that
    another row names, or that another element uses, is the user's; a flat arc
    has no side to choose, so both are left alone.
    """
    sized = set()
    marked = set()
    tangent_arcs = set()
    for constraint in constraints:
        kind = constraint.get("type")
        if kind in SIZE_CONSTRAINTS:
            refs, kinds = _element_kinds(constraint, "Arc")
            if len(refs) == 1 and kinds[0] == "Arc":
                try:
                    sized.add(int(refs[0]))
                    if constraint.get("fillet"):
                        marked.add(int(refs[0]))
                except (TypeError, ValueError):
                    pass
        elif kind == "Tangent":
            refs, kinds = _tangent_kinds(constraint)
            if len(refs) != 2:
                continue
            try:
                elements = [(int(ref), str(name)) for ref, name in zip(refs, kinds)]
            except (TypeError, ValueError):
                continue
            if sorted(name for _ref, name in elements) != ["Arc", "Segment"]:
                continue
            tangent_arcs.update(ref for ref, name in elements if name == "Arc")
    # A marked arc is a fillet even when both arms were used up and no Tangent
    # row is left; the tangent-and-size pair covers arcs made before the mark.
    fillets = (sized & tangent_arcs) | marked
    if not fillets:
        return points

    # A middle that a row names has a job of its own; moving it would break
    # that row.
    named = set()
    for constraint in constraints:
        kind = constraint.get("type")
        refs = list(constraint.get("refs") or [])
        if kind in ("OnSegment", "OnArc", "OnCircle"):
            refs = refs[:1]
        elif kind not in POINT_REF_KINDS and kind != "SymmetricLine":
            continue
        for ref in refs:
            try:
                named.add(int(ref))
            except (TypeError, ValueError):
                pass

    moved = list(points)
    for index in sorted(fillets):
        if not 0 <= index < len(arcs):
            continue
        try:
            triple = tuple(int(ref) for ref in arcs[index])
        except (TypeError, ValueError):
            continue
        if len(triple) != 3 or triple[1] in named:
            continue
        try:
            start, middle, last = (moved[ref] for ref in triple)
        except IndexError:
            continue
        # Another segment, arc or circle on this point would move with it.
        if any(triple[1] in pair for pair in segments):
            continue
        if any(triple[1] in pair for pair in circles):
            continue
        if any(
            triple[1] in other
            for position, other in enumerate(arcs)
            if position != index
        ):
            continue
        circle = geometry.circle_through(start, middle, last)
        if circle is None:
            continue
        centre, radius = circle
        if radius < 1e-12:
            continue
        to_middle = geometry.sub(middle, centre)
        to_ends = geometry.add(
            geometry.sub(start, centre), geometry.sub(last, centre)
        )
        if geometry.dot(to_middle, to_ends) >= 0.0:
            continue  # already on the short way round
        # Every chord splits the circle in two, and the point across the centre
        # is always on the side opposite the middle, so this swaps the long way
        # for the short one without moving off the circle.
        moved[triple[1]] = geometry.sub(geometry.scale(centre, 2.0), middle)
    return moved


def _clock_helper_has_other_constraint(constraints, row_index, helper, line):
    """Whether a row other than its ClockAngle constrains a radial helper.

    A user Distance, Lock or other row on the helper point or radial line
    decides the radius, so the post-solve clock projection must not reset it.
    """
    point_kinds = POINT_REF_KINDS + (
        "OnSegment",
        "OnArc",
        "OnCircle",
        "SymmetricLine",
    )
    for index, constraint in enumerate(constraints):
        if index == row_index or not isinstance(constraint, dict):
            continue
        kind = str(constraint.get("type") or "")
        refs = list(constraint.get("refs") or [])
        if kind in point_kinds:
            check = refs[:1] if kind in ("OnSegment", "OnArc", "OnCircle") else refs
            for ref in check:
                try:
                    if int(ref) == int(helper):
                        return True
                except (TypeError, ValueError):
                    continue
        if kind == "SymmetricLine":
            try:
                if int(constraint.get("line")) == int(line):
                    return True
            except (TypeError, ValueError):
                pass
            continue
        if kind == "ClockAngle":
            for ref in refs:
                try:
                    if int(ref) == int(line):
                        return True
                except (TypeError, ValueError):
                    continue
            continue
        if kind in SEGMENT_KINDS:
            for ref in refs:
                try:
                    if int(ref) == int(line):
                        return True
                except (TypeError, ValueError):
                    continue
            continue
        if kind in ELEMENT_CONSTRAINTS:
            element_refs, kinds = _element_kinds(
                constraint,
                "Segment" if kind in ("EqualLength", "Tangent") else "",
            )
            for element_kind, ref in zip(kinds, element_refs):
                if str(element_kind) != "Segment":
                    continue
                try:
                    if int(ref) == int(line):
                        return True
                except (TypeError, ValueError):
                    continue
    return False


def _project_clock_helpers(obj, radii_from=None):
    """Put each radial helper on its clock ray at the radius it already has.

    A ClockAngle row holds only the direction of the radial line.  Projecting
    the helper point onto the target ray before the solve keeps its radius
    while the clock angle changes (and handles a half-turn without the solver
    having to choose a turning direction).  Dragging the helper radially still
    changes the radius: the projection uses the radius the drag gave it.
    When *radii_from* is given, the radius is measured from those earlier
    points instead, so a solve that moved the mother point cannot change the
    helper's radius.
    """
    constraints = constraints_of(obj)
    if not any(row.get("type") == "ClockAngle" for row in constraints):
        return False
    _helper_points, grouped_clock_lines = _grouped_helix_internal(obj)
    points = [tuple(float(c) for c in point) for point in obj.Points]
    radius_points = points
    if radii_from is not None and len(radii_from) == len(points):
        radius_points = [
            tuple(float(c) for c in point) for point in radii_from
        ]
    array = solver.all_points(points)
    segs = segments(obj)
    arcs_now = arcs(obj)
    moved = {}
    for row_index, constraint in enumerate(constraints):
        if constraint.get("type") != "ClockAngle":
            continue
        refs = list(constraint.get("refs") or [])
        if len(refs) != 1:
            continue
        try:
            line_index = int(refs[0])
            if line_index in grouped_clock_lines:
                continue
            segment = segs[line_index]
            mother, helper = int(segment[0]), int(segment[1])
            radial = geometry.sub(
                radius_points[helper], radius_points[mother]
            )
        except (IndexError, TypeError, ValueError):
            continue
        if radii_from is not None and _clock_helper_has_other_constraint(
            constraints, row_index, helper, int(refs[0])
        ):
            continue
        radius = geometry.length(radial)
        if radius <= 1e-12:
            continue
        target = solver._clock_target(
            array, segs, arcs_now, _solver_circles(obj), constraint
        )
        if target is None:
            continue
        moved[helper] = geometry.add(
            points[mother], geometry.scale(tuple(float(c) for c in target), radius)
        )
    if moved:
        set_points(obj, moved)
        return True
    return False


def solve(
    obj,
    recompute=True,
    drag_targets=None,
    iterations=None,
    compute_dof=True,
    drag_reference=None,
):
    """Solve the constraints, write the moved points back and report the result.

    A solve that cannot satisfy every row writes no points: a conflict must not
    move the geometry - a locked point, a kept fillet corner - to a best fit
    that holds none of the rows.  The returned report still names the rows that
    cannot hold together, so the panel can say what has to go.
    """
    proxy = getattr(obj, "Proxy", None)
    if not getattr(proxy, "_syncing_expressions", False):
        sync_expressions(obj, solve_after=False)
    _migrate_aims(obj)
    _migrate_tangent_senses(obj)
    _migrate_kept_corner_angles(obj)
    before_projection = [tuple(float(c) for c in point) for point in obj.Points]
    rigid_before = [tuple(float(c) for c in point) for point in obj.Points]
    projected = _project_clock_helpers(obj)
    unapplied = apply_normal_angles(obj)
    plane_origin = tuple(obj.PlaneOrigin)
    plane_normal = tuple(obj.PlaneNormal)
    user_constraints = constraints_of(obj)
    solver_constraints, hidden_indices = _constraints_with_hidden(
        obj, user_constraints
    )
    if drag_targets:
        guide_options = {}
        if iterations is not None:
            guide_options["max_iterations"] = int(iterations)
            guide_options["live"] = True
        if not compute_dof:
            guide_options["compute_dof"] = False
        report = solver.guide(
            [tuple(point) for point in obj.Points],
            list(obj.Segments),
            solver_constraints,
            drag_targets,
            plane_origin=plane_origin,
            plane_normal=plane_normal,
            arcs=arcs(obj),
            circles=_solver_circles(obj),
            reference_points=drag_reference,
            **guide_options,
        )
    else:
        report = solver.solve(
            [tuple(point) for point in obj.Points],
            list(obj.Segments),
            solver_constraints,
            plane_origin=plane_origin,
            plane_normal=plane_normal,
            arcs=arcs(obj),
            circles=_solver_circles(obj),
        )

    if unapplied:
        # A set of angles with no common plane normal cannot be turned into a
        # shape; name the rows instead of letting the solve look successful.
        problems = list(report.get("problems") or [])
        known = {index for index, _residual in problems}
        for index in unapplied:
            if index not in known:
                problems.append((index, 1.0))
        problems.sort()
        report["problems"] = problems
        report["max_residual"] = max(
            [float(report.get("max_residual") or 0.0)]
            + [1.0 for _index in unapplied]
        )
        report["ok"] = False

    if report["ok"]:
        points = [
            tuple(float(value) for value in point) for point in report["points"]
        ]
        points = _unfold_fillet_arcs(
            points, segments(obj), arcs(obj), circles(obj), user_constraints
        )
        # A Lock row names a fixed position.  The solver holds it within its
        # tolerance; put pinned points back on the exact value the row stores.
        locked_positions = {}
        for constraint in user_constraints:
            if constraint.get("type") != "Lock":
                continue
            refs = list(constraint.get("refs") or [])
            try:
                values = list(constraint.get("value") or [])
            except TypeError:
                continue
            if len(values) < 3 * len(refs):
                continue
            for offset, raw in enumerate(refs):
                try:
                    index = int(raw)
                except (TypeError, ValueError):
                    continue
                if 0 <= index < len(points):
                    locked_positions[index] = tuple(
                        float(value)
                        for value in values[3 * offset : 3 * offset + 3]
                    )
        for index, position in locked_positions.items():
            points[index] = position
        obj.Points = [App.Vector(*point) for point in points]
        _update_grouped_spiral_frames(obj, rigid_before, points)
        if projected:
            # The solver can drift a radial helper's radius while it turns the
            # helper to follow a moved path point.  Put the helper back on its
            # clock ray at the radius it had before the solve.
            _project_clock_helpers(obj, radii_from=before_projection)
        normals = report.get("circle_normals")
        if normals:
            # A normal-angle constraint turns a circle's stored plane; the first
            # rim and every OnCircle point were solved into that plane.
            current_normals = circle_normals(obj)
            entries = circles(obj)
            safe_normals = [
                normals[index]
                if index < len(normals)
                else current_normals[index]
                for index in range(len(entries))
            ]
            _set_circles(
                obj, entries, safe_normals, construction(obj, "Circle")
            )
    if not report["ok"] and projected:
        # A failed solve must not move geometry, including the helper points
        # the clock projection placed before the solver ran.
        obj.Points = [App.Vector(*point) for point in before_projection]
    if drag_targets and not compute_dof:
        report["dof"] = int(getattr(obj, "DoF", 0) or 0)
    obj.SolvedOK = report["ok"]
    obj.DoF = int(report["dof"])
    obj.FullyConstrained = fully_constrained(obj)
    obj.SolverMessage = describe(
        report,
        solver_constraints,
        _take_removed_redundants(obj),
        hidden=hidden_indices,
    )
    if recompute:
        obj.recompute()
    return report


def describe(report, constraints, removed=0, hidden=()):
    """One-line human summary of a solve report.

    *removed* is how many redundant constraints the last edit dropped, which is
    said after the solve's own result.  *hidden* indices name constraints the
    solver uses but the sketch does not show - the synthetic RigidGroup rows for
    rigid groups - so they are not counted as user rows in the message.
    """
    hidden = {int(index) for index in hidden}
    total = sum(
        1 for index in range(len(constraints)) if index not in hidden
    )
    broken = report.get("broken") or []
    problems = report["problems"]

    def name(index):
        if index in hidden:
            if 0 <= index < len(constraints):
                return constraints[index].get("hidden_label") or "Hidden"
            return "Hidden"
        if 0 <= index < len(constraints):
            return constraints[index].get("type", "?")
        return "?"

    def numbered(index):
        kind = name(index)
        if index in hidden:
            return kind
        return "{} #{}".format(kind, index + 1)

    # A sketch can be both: a row with nothing to measure and constraints that
    # pull against each other are separate faults, and the line names both.
    faults = []
    if broken:
        names = []
        for index in broken[:4]:
            kind = name(index)
            if kind == "SymmetricLine":
                reason = "no mirror line: the segment has no length"
            elif kind in ("Tangent", "PerpendicularJoint"):
                if kind == "Tangent" and tangent_uses_circles(constraints[index]):
                    reason = (
                        "no shape to measure: a line has no length, or a "
                        "circle or arc has no radius"
                    )
                else:
                    reason = (
                        "no joint to act at: the elements have no shared point "
                        "or Coincident between their ends, or one has no "
                        "direction there"
                    )
            elif kind in ("PerpendicularPlane", "ParallelPlane"):
                reason = "no direction to measure: the segment has no length"
            elif kind == "EqualRadius":
                reason = (
                    "no radius to compare: an arc's points are in a line, or a "
                    "circle's rim point sits on its centre"
                )
            elif kind == "EqualLength":
                reason = (
                    "no length to compare: a segment's points meet, an arc's "
                    "points are in a line, a circle has no radius, or a line "
                    "and an arc share both ends"
                )
            elif kind in solver.NORMAL_CONSTRAINTS:
                reason = "no plane normal: the arc's points are in a line"
            elif kind in SIZE_CONSTRAINTS:
                reason = (
                    "no radius: its arc's points are in a line, or its circle's "
                    "rim point sits on its centre"
                )
            else:
                reason = (
                    "an element has no direction at the joint (a segment of no "
                    "length, or an arc whose points are in a line)"
                )
            names.append("{} - {}".format(numbered(index), reason))
        more = "" if len(broken) <= 4 else ", ..."
        faults.append("Cannot act: {}{}".format("; ".join(names), more))
    if problems:
        ordered = problems
        if len(problems) > 4:
            # Lock rows can fill the short list.  Name the other visible rows
            # first, so an equal-length or other conflict is not pushed out;
            # visible locks follow, and hidden rows come last.
            def problem_priority(item):
                index = item[0]
                if index in hidden:
                    return 2
                return 1 if name(index) == "Lock" else 0

            ordered = sorted(problems, key=problem_priority)
        names = [
            "{0} ({1:.3g})".format(numbered(index), residual)
            for index, residual in ordered[:4]
        ]
        more = "" if len(problems) <= 4 else ", ..."
        if all(name(index) in SIZE_CONSTRAINTS for index, _ in problems):
            # A size on its own that does not settle is not a conflict: the
            # element cannot be made that big or small at this geometry.
            faults.append(
                "Cannot reach: {}{} - the element cannot take that size".format(
                    ", ".join(names), more
                )
            )
        else:
            faults.append(
                "Cannot satisfy: {}{} - the sketch is over-constrained".format(
                    ", ".join(names), more
                )
            )
    if faults:
        text = ". ".join(faults) + "."
    elif total and report["dof"] == 0:
        text = "All {} constraint(s) satisfied: fully constrained.".format(total)
    elif total:
        text = (
            "All {} constraint(s) satisfied: {} degree(s) of freedom left.".format(
                total, report["dof"]
            )
        )
    elif report["dof"]:
        text = "No constraints yet: {} degree(s) of freedom left.".format(
            report["dof"]
        )
    elif not total:
        text = "No constraints yet: 0 degree(s) of freedom left."
    else:
        text = "All {} constraint(s) satisfied.".format(total)
    if removed == 1:
        text += " One redundant constraint was removed."
    elif removed:
        text += " {} redundant constraints were removed.".format(removed)
    return text


def _lock_subject(constraint, obj):
    """What a Lock holds, for its row: the segment, arc, circle, or the points.

    A Lock over exactly a segment's two ends reads as that segment (``S1``),
    one over exactly an arc's three points as that arc (``A1``), and one over
    exactly a circle's centre and rim as that circle (``C1``), so the list says
    which element a row holds without mapping point numbers back by hand.
    """
    refs = list(constraint.get("refs") or [])
    # The ends are a set: a row is still the segment or arc it holds whichever
    # way round its references were stored, so a hand-built sketch reads like
    # one made in the panel.
    ends = sorted(refs)
    for index, pair in enumerate(segments(obj)):
        if sorted(pair) == ends:
            return "S{}".format(index + 1)
    for index, triple in enumerate(arcs(obj)):
        if sorted(triple) == ends:
            return "A{}".format(index + 1)
    for index, pair in enumerate(circles(obj)):
        if sorted(pair) == ends:
            return "C{}".format(index + 1)
    return _refs_text(refs)


def constraint_text(constraint, obj):
    """Short label for a constraint, as shown in the task panel.

    A named constraint starts with its name, and an expression-driven one ends
    with ``(fx)``, as the 2D sketcher marks its expression dimensions.
    """
    text = _constraint_text_body(constraint, obj)
    name = str(constraint.get("name") or "").strip()
    if name:
        text = "{}: {}".format(name, text)
    if str(constraint.get("expression") or "").strip():
        text += " (fx)"
    return text


def _constraint_text_body(constraint, obj):
    """The label of a constraint without its name or expression marker."""
    kind = constraint.get("type", "?")
    refs = list(constraint.get("refs") or [])
    value = constraint.get("value")
    # A segment reference is an S, a point reference a P: P1, P2 for an angle
    # would read like points it does not use.
    segment = kind in SEGMENT_KINDS
    if kind == "Distance":
        return "{} {} = {:.4g}".format(kind, _refs_text(refs), float(value))
    name = constraint_axis(constraint)
    if name is not None:
        # The origin axes are references, so a row says which one it ties the
        # element to: "P3 on the X axis", not a bare axis number.
        if kind == "OnAxis":
            return "{} on the {} axis".format(_refs_text(refs), name)
        if kind == "SymmetricAxis":
            return "Symmetric {} about the {} axis".format(
                _refs_text(refs), name
            )
        if kind == "AxisDistance":
            return "Distance {} to the {} axis = {:.4g}".format(
                _refs_text(refs), name, float(value)
            )
        if kind == "ParallelAxis":
            return "Parallel {} to the {} axis".format(_refs_text(refs, True), name)
        if kind == "PerpendicularAxis":
            return "Perpendicular {} to the {} axis".format(
                _refs_text(refs, True), name
            )
        if kind == "AngleAxis":
            return "Angle {} to the {} axis = {:.4g}°".format(
                _refs_text(refs, True), name, float(value)
            )
        if kind == "NormalAngleAxis":
            label = str(constraint.get("label") or "Angle")
            return "{} {} normal to the {} axis = {:.4g}°".format(
                label,
                _element_refs_text(constraint, "Circle"),
                name,
                float(value),
            )
    if kind == "ClockAngle":
        return "ClockAngle {} = {:.4g}°".format(
            _refs_text(refs, True), float(value)
        )
    if kind == "Angle":
        return "{} {} = {:.4g}°".format(kind, _refs_text(refs, segment), float(value))
    if kind == "Symmetric" and len(refs) == 3:
        # Which of the three is the middle one is the whole point of the
        # constraint, so the row says it instead of leaving it to the order.
        return "Symmetric {} about {}".format(
            _refs_text(refs[:2]), _refs_text(refs[2:])
        )
    if kind == "SymmetricLine" and len(refs) == 2:
        try:
            line = int(constraint.get("line")) + 1
        except (TypeError, ValueError):
            line = "?"
        return "Symmetric {} about line S{}".format(_refs_text(refs), line)
    if kind == "NormalAngleElement":
        label = str(constraint.get("label") or "Angle")
        pair = _normal_pair(constraint)
        if pair is not None:
            return "{} {} normal to {} = {:.4g}°".format(
                label,
                _element_name(*pair[0]),
                _element_name(*pair[1]),
                float(value),
            )
    if kind == "Lock":
        return "Lock {}".format(_lock_subject(constraint, obj))
    if kind == "Tangent":
        text = "Tangent {}".format(_tangent_refs_text(constraint))
        if (
            str(constraint.get("mode") or "").strip().lower() == "internal"
            and _tangent_planes_are_one(obj, constraint)
        ):
            text += " (inside)"
        return text
    if kind == "EqualLength":
        return "Equal length {}".format(_element_refs_text(constraint, "Segment"))
    if kind == "EqualRadius":
        return "Equal radius {}".format(_element_refs_text(constraint, "Arc"))
    if kind == "PerpendicularJoint":
        return "Perpendicular {} at their joint".format(
            _element_refs_text(constraint)
        )
    if kind in ("PerpendicularPlane", "ParallelPlane"):
        refs, kinds = _element_kinds(constraint)
        if len(refs) == 2 and len(kinds) == 2:
            return "{} {} to the plane of {}".format(
                "Perpendicular" if kind == "PerpendicularPlane" else "Parallel",
                _element_name(kinds[0], refs[0]),
                _element_name(kinds[1], refs[1]),
            )
    if kind == "ArcMid":
        return "Arc middle {}".format(_element_refs_text(constraint, "Arc"))
    if kind in SIZE_CONSTRAINTS:
        return "{} {} = {:.4g}".format(
            kind, _element_refs_text(constraint, "Arc"), float(value)
        )
    if kind in solver.PLANE_DISTANCE:
        plane = solver.PLANE_DISTANCE[kind]
        if float(value or 0.0) == 0.0:
            return "{} on the global {} plane".format(_refs_text(refs), plane)
        return "{} is {:.4g} from the global {} plane".format(
            _refs_text(refs), float(value), plane
        )
    if kind == "OnSegment" and len(refs) == 2:
        return "{} on line {}".format(
            _refs_text(refs[:1]), _element_name("Segment", refs[1])
        )
    if kind == "OnArc" and len(refs) == 2:
        return "{} on arc {}".format(
            _refs_text(refs[:1]), _element_name("Arc", refs[1])
        )
    if kind == "OnCircle" and len(refs) == 2:
        try:
            circle = int(refs[1]) + 1
        except (TypeError, ValueError):
            return "{} on a circle".format(_refs_text(refs[:1]))
        return "{} on circle C{}".format(_refs_text(refs[:1]), circle)
    if kind == "OnPlane" and len(refs) == 1:
        distance = float(constraint.get("value") or 0.0)
        if distance == 0.0:
            return "{} on the sketch plane".format(_refs_text(refs))
        return "{} is {:.4g} from the sketch plane".format(
            _refs_text(refs), distance
        )
    return "{} {}".format(kind, _refs_text(refs, segment))


def _tangent_refs_text(constraint):
    """A Tangent's two elements as ``S1, A2``: which list each is in matters."""
    return _element_refs_text(constraint)


def _element_name(kind, ref):
    """One element as ``S1``, ``A2`` or ``C3``: which list it is in matters."""
    letters = {"Segment": "S", "Arc": "A", "Circle": "C"}
    try:
        number = int(ref) + 1
    except (TypeError, ValueError):
        number = ref
    return "{}{}".format(
        letters.get(str(kind)) or (str(kind)[:1].upper() or "?"), number
    )


def _element_refs_text(constraint, default="Segment"):
    """A row's elements as ``S1, A2`` or ``C1``: which list each is in matters."""
    refs, kinds = _element_kinds(constraint, default)
    return ", ".join(_element_name(kind, ref) for kind, ref in zip(kinds, refs))


def constraint_axis(constraint):
    """Name of the global axis a constraint names: ``"X"``, ``"Y"`` or ``"Z"``."""
    axis = solver.axis_index(constraint)
    return solver.AXIS_NAMES[axis] if axis is not None else None


def point_axis_distance(obj, index, axis):
    """How far point *index* is from the global *axis* through the plane origin."""
    offset = solver.off_axis(tuple(obj.Points[index]), tuple(obj.PlaneOrigin), axis)
    return float(math.sqrt(sum(float(value) ** 2 for value in offset)))


def segment_axis_angle(obj, index, axis):
    """Angle between segment *index* and the global *axis*, in degrees."""
    pairs = segments(obj)
    if not 0 <= index < len(pairs):
        return None
    start, end = pairs[index]
    direction = geometry.sub(tuple(obj.Points[end]), tuple(obj.Points[start]))
    if geometry.length(direction) < 1e-12:
        return None
    unit = [0.0, 0.0, 0.0]
    unit[int(axis)] = 1.0
    return math.degrees(geometry.angle_between(geometry.unit(direction), unit))


def _refs_text(refs, segment=False):
    prefix = "S" if segment else "P"
    return ", ".join(
        "Origin" if ref == ORIGIN else "{}{}".format(prefix, ref + 1) for ref in refs
    )


def _add_plane_properties(obj):
    """Add the per-plane switches to *obj*, if it does not have them yet."""
    for plane in PLANES:
        name = PLANE_PROPERTY.format(plane)
        if hasattr(obj, name):
            continue
        obj.addProperty(
            "App::PropertyBool",
            name,
            "Plane",
            "Show the global {} plane ({})".format(plane, PLANE_HINTS[plane]),
        )
        setattr(obj, name, bool(PLANE_VISIBILITY.get(plane, True)))


def plane_visible(obj, plane):
    """Whether the global *plane* is drawn for the sketch *obj*.

    Sketches saved before the switches existed get them added on first use, so
    they keep working and the choice can be stored afterwards.  The master
    ``ShowGlobalPlanes`` switch also has to be on, or the toolbar button would
    look pressed over a hidden plane.
    """
    name = PLANE_PROPERTY.format(plane)
    if not hasattr(obj, name):
        _add_plane_properties(obj)
    return bool(getattr(obj, name, True)) and bool(
        getattr(obj, "ShowGlobalPlanes", True)
    )


def set_plane_visible(obj, plane, visible):
    """Draw or hide the global *plane* for the sketch *obj*.

    This switch is independent of the working plane: hiding a world plane does
    not hide the sketch plane, even when the two lie on the same place.  Turning
    a plane on also releases the master ``ShowGlobalPlanes`` switch, so pressing
    a plane button always shows that plane again.
    """
    name = PLANE_PROPERTY.format(plane)
    if not hasattr(obj, name):
        _add_plane_properties(obj)
    if visible and hasattr(obj, "ShowGlobalPlanes") and not bool(obj.ShowGlobalPlanes):
        obj.ShowGlobalPlanes = True
    setattr(obj, name, bool(visible))


def _add_snap_property(obj):
    """Add the snap switch to *obj*, or bring an older one up to date.

    A sketch saved before a snap mode existed keeps the shorter enumeration in
    its file.  Setting the values again refreshes it in place, and the current
    choice is kept, so the new mode works without a new sketch.
    """
    if hasattr(obj, SNAP_PROPERTY):
        try:
            present = list(obj.getEnumerationsOfProperty(SNAP_PROPERTY))
        except Exception:  # pragma: no cover - a build without the reader
            present = []
        if all(mode in present for mode in SNAP_MODES):
            return
        current = str(getattr(obj, SNAP_PROPERTY, "") or SNAP_MODE)
        setattr(obj, SNAP_PROPERTY, list(SNAP_MODES))
        setattr(obj, SNAP_PROPERTY, current if current in SNAP_MODES else SNAP_MODE)
        return
    obj.addProperty(
        "App::PropertyEnumeration",
        SNAP_PROPERTY,
        "Snap",
        "Where a clicked or dragged point lands: on a global plane, exactly on "
        "an existing point, or in the plane that faces the current view",
    )
    # An enumeration takes its values first, and the current one after that.
    setattr(obj, SNAP_PROPERTY, list(SNAP_MODES))
    setattr(obj, SNAP_PROPERTY, SNAP_MODE)


def snap_mode(obj):
    """The snap mode of *obj*, one of :data:`SNAP_MODES`.

    Sketches saved before snapping existed get the property added on first use,
    so they keep working and the choice can be stored afterwards.
    """
    _add_snap_property(obj)
    mode = str(getattr(obj, SNAP_PROPERTY, SNAP_MODE) or SNAP_MODES[0])
    return mode if mode in SNAP_MODES else SNAP_MODES[0]


def set_snap_mode(obj, mode):
    """Make *obj* snap to *mode*, one of :data:`SNAP_MODES`."""
    _add_snap_property(obj)
    setattr(obj, SNAP_PROPERTY, mode if mode in SNAP_MODES else SNAP_MODES[0])
    return snap_mode(obj)
