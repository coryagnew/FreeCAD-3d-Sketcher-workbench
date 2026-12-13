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

import math

import FreeCAD as App
import Part

from . import geometry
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
    "EqualLength",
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
}

#: Colour name of each global plane, as used in the toolbar and the labels: the
#: pale mix of the light of its two axes, the colour its grid is drawn in.
PLANE_HINTS = {"XY": "pale yellow", "XZ": "pale magenta", "YZ": "pale cyan"}

#: Object property that switches one global plane on or off.
PLANE_PROPERTY = "ShowPlane{}"

#: Link to the hidden Part feature that carries the sketch's shape.
CARRIER_PROPERTY = "ShapeObject"

#: Suffix of that Part feature's name.
CARRIER_SUFFIX = "_Shape"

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

#: Object property that keeps the corner of a fillet as a construction point.
KEEP_CORNER_PROPERTY = "KeepFilletCorner"

#: What a fillet does when the sketch has no such property: delete the corner.
KEEP_CORNER_DEFAULT = False

#: Object property that makes a new constraint the sketch already holds go away,
#: as the 2D sketcher's "Auto remove redundants" option does.
REDUNDANT_PROPERTY = "AutoRemoveRedundants"

#: What a new sketch does: keep every constraint, as a 2D sketch does until the
#: option is turned on.
REDUNDANT_DEFAULT = False

#: Where the value each measure was last given is kept: FreeCAD's own user
#: parameters, so the next dialog starts there in any sketch and any file, and
#: after a restart.  A fillet radius, a chamfer distance, a radius, a diameter
#: and a distance each keep their own.  The tests point this at their own group.
LAST_VALUES_PATH = "User parameter:BaseApp/Preferences/Mod/Sketch3D/LastValues"

#: The measures that remember their last value.
LAST_VALUE_KEYS = ("Fillet", "Chamfer", "Radius", "Diameter", "Distance")

#: Stands in for the parameter store when FreeCAD has none, as a bare
#: interpreter has none.
_LAST_VALUES = {}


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
                "and be tangent at every joint. With this on, a plain click in "
                "the 3D view selects the whole path; Ctrl keeps one element",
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
        for kind in ("Point", "Segment", "Arc", "Circle"):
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
        if not hasattr(obj, "Constraints"):
            obj.addProperty(
                "App::PropertyPythonObject",
                "Constraints",
                "Sketch",
                "List of constraint dictionaries, see freecad.Sketch3D.solver",
            )
            obj.Constraints = []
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
                "Keep the corner as a construction point when a fillet rounds "
                "it, so the constraints and dimensions that use it stay attached",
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
        shape, status = _profile_shape_and_status(obj)
        obj.Shape = shape
        if hasattr(obj, "SingleWireStatus"):
            obj.SingleWireStatus = status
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

    # -- sub-elements ----------------------------------------------------------

    def getSubObjects(self, obj, reason=0):
        """The segments, arcs and circles as ``Edge1``, ... and the points as ``Vertex1``, ....

        Construction geometry is scaffolding, so it is not part of the shape and
        gets no name here; :func:`profile_shape` leaves it out for the same
        reason.  The panel still selects it, and it is still solved.
        """
        try:
            edges = (
                len(usable_segments(obj))
                + len(usable_arcs(obj))
                + len(usable_circles(obj))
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

        ``Edge<n>`` is the n-th segment, then the n-th arc, then the n-th circle
        that carries an edge, ``Vertex<n>`` the n-th point, and the empty name the
        whole sketch. Other workbenches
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
            # Only the segments, arcs and circles that carry an edge have a name.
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
        # Nothing to do: solving is explicit, so editing geometry never starts
        # a solve loop of its own.
        return

    def __getstate__(self):
        return None

    def __setstate__(self, state):
        return None

    def onDocumentRestored(self, obj):
        """Give a sketch made by an older version what it lacks."""
        self._add_properties(obj)
        if _migrate_kept_corner_angles(obj):
            # The repaired rows hold at the saved geometry, so one solve says
            # so: without it the file would still show the old conflict and
            # amber state until the user pressed Solve.
            solve(obj, recompute=False)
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


def build_shape(points, segments, arcs=(), circles=(), construction_points=()):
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
    a real ``Part.Circle`` edge).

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
    hidden = [index for index, flag in enumerate(point_flags) if flag]
    return obj.Points, kept_segments, kept_arcs, kept_circles, hidden


#: How close two element ends must be to count as one joint of a single wire.
SINGLE_WIRE_POINT_TOLERANCE = 1e-8

#: Largest angle in radians between two edges that still counts as tangent.
SINGLE_WIRE_ANGLE_TOLERANCE = 1e-3


def _wire_chain_order(edges):
    """The edges as one chain in running order, or ``(None, False, reason)``.

    The check is geometric: a joint is one shared point, or two points a
    Coincident holds together, so the ends are matched by where they are.  At
    every joint exactly two edges have to meet, the two edges have to leave it
    in opposite directions, and the whole set has to be one open or closed
    chain with no branch.  The edges come back oriented along that chain, which
    is the order ``Part.Wire`` needs: given a mixed list it can drop an edge.
    """
    if not edges:
        return None, False, "there is no edge to join"
    ends = []
    for index, edge in enumerate(edges):
        try:
            start = edge.valueAt(edge.FirstParameter)
            end = edge.valueAt(edge.LastParameter)
            start_direction = App.Vector(edge.tangentAt(edge.FirstParameter))
            end_direction = App.Vector(edge.tangentAt(edge.LastParameter))
        except Exception:
            return None, False, "an edge has no tangent at an end"
        if start_direction.Length < 1e-12 or end_direction.Length < 1e-12:
            return None, False, "an edge has no tangent at an end"
        start_direction.normalize()
        end_direction.normalize()
        # Pointing away from the joint into the edge itself: two edges that run
        # on smoothly leave their joint in opposite directions.
        ends.append((index, start, start_direction))
        ends.append((index, end, -end_direction))
    clusters = []
    end_cluster = [0] * len(ends)
    for position, (piece, point, outward) in enumerate(ends):
        for cluster_index, cluster in enumerate(clusters):
            if (point - cluster["point"]).Length <= SINGLE_WIRE_POINT_TOLERANCE:
                cluster["ends"].append((piece, outward))
                break
        else:
            cluster_index = len(clusters)
            clusters.append({"point": point, "ends": [(piece, outward)]})
        end_cluster[position] = cluster_index
    open_ends = []
    for cluster_index, cluster in enumerate(clusters):
        count = len(cluster["ends"])
        if count > 2:
            return None, False, "a joint has more than two edges (a branch)"
        if count == 1:
            open_ends.append(cluster_index)
            continue
        first_piece, first_outward = cluster["ends"][0]
        second_piece, second_outward = cluster["ends"][1]
        if first_outward.dot(second_outward) > -math.cos(
            SINGLE_WIRE_ANGLE_TOLERANCE
        ):
            return None, False, "the edges at a joint are not tangent"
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
            root = find(cluster["ends"][0][0])
            other = find(cluster["ends"][1][0])
            if root != other:
                parents[other] = root
    if len({find(index) for index in range(len(edges))}) != 1:
        return None, False, "the elements are in more than one piece"

    # Follow the chain from an open end, or all the way round from the first
    # edge when it closes on itself.
    if open_ends:
        current_cluster = open_ends[0]
        piece = clusters[current_cluster]["ends"][0][0]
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
            for other, _outward in clusters[next_cluster]["ends"]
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


def build_wire(points, segments, arcs=(), circles=()):
    """One ``Part.Wire`` through the sketch's elements, or ``(None, reason)``.

    The elements must form exactly one chain, open or closed, with no branch,
    and the two edges at every joint must be tangent.  A circle is a closed
    chain of its own, so it can be the only element of such a shape but cannot
    join a chain of segments and arcs.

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
    points, kept_segments, kept_arcs, kept_circles, hidden = _profile_geometry(obj)
    return build_shape(
        points, kept_segments, kept_arcs, kept_circles, construction_points=hidden
    )


def _profile_shape_and_status(obj):
    """The sketch's shape and the line ``SingleWireStatus`` shows for it."""
    points, kept_segments, kept_arcs, kept_circles, hidden = _profile_geometry(obj)
    if bool(getattr(obj, "SingleWire", False)):
        wire, reason = build_wire(points, kept_segments, kept_arcs, kept_circles)
        if wire is not None:
            return wire, "one wire ({} edges)".format(len(wire.Edges))
        return (
            build_shape(
                points,
                kept_segments,
                kept_arcs,
                kept_circles,
                construction_points=hidden,
            ),
            "not one wire: {}".format(reason),
        )
    return (
        build_shape(
            points,
            kept_segments,
            kept_arcs,
            kept_circles,
            construction_points=hidden,
        ),
        "",
    )


def profile_shape(obj):
    """The sketch's ``Part`` shape: its geometry without the construction parts.

    Construction geometry is scaffolding: it is solved and can be constrained
    like the rest, but it is not part of the shape other workbenches build on,
    exactly as in the 2D sketcher.  With ``SingleWire`` on, the shape is one
    wire when the elements form one tangent chain; otherwise it stays the usual
    compound, and ``SingleWireStatus`` says why.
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
    element" - so every sketch owns a plain Part feature next to it.  That
    feature carries the compound with the same edges and vertices in element
    order; the sketch's own shape is that compound too, unless ``SingleWire``
    joins it into one wire.  The 3D view selects the feature when an element is
    clicked, which is what lets a 2D sketch map the edges and the points.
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


def ensure_shape_carrier(obj):
    """Create the hidden Part feature mirroring *obj*, unless it is there."""
    existing = shape_carrier(obj)
    if existing is not None:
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
            carrier = document.addObject("Part::Feature", name)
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


def constraints_of(obj):
    """The constraint list, never ``None``."""
    return list(obj.Constraints or [])


def locked_points(obj):
    """Indices of the points a Lock constraint already pins."""
    return solver.locked_points(constraints_of(obj))


def lock_rows(obj, points=(), segment_indices=(), arc_indices=(), circle_indices=()):
    """Lock constraints pinning the selection where it is now.

    One row per element: a point pins itself, a segment its two ends, an arc
    its start, middle and end, a circle its centre and rim.  A group an earlier group already covers is left
    out, so a segment selected together with one of its own ends locks once;
    points a Lock already pins are left to it.  Every element keeps its own
    row, so two chained segments pin the point they share in both rows: the
    rank of the constraint equations counts it once, and removing one row frees
    one line.  Rows hold the current positions, and the list is empty when
    there is nothing left to lock.
    """
    pairs = segments(obj)
    triples = arcs(obj)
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
    elements += [(index,) for index in points]

    pinned = locked_points(obj)
    rows = []
    covered = set()
    for element in elements:
        group = list(
            dict.fromkeys(
                index for index in element if index != ORIGIN and 0 <= index < count
            )
        )
        if not group or all(index in covered for index in group):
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


def add_point(obj, position):
    """Append a point and return its index."""
    points = list(obj.Points)
    points.append(App.Vector(*position))
    obj.Points = points
    _pad_construction(obj, "Point")
    return len(points) - 1


def set_point(obj, index, position):
    points = list(obj.Points)
    points[index] = App.Vector(*position)
    obj.Points = points


def set_points(obj, positions):
    """Move several points at once: ``index -> position`` in one assignment.

    Far cheaper than copying the list per point, and a stale index is skipped.
    """
    points = list(obj.Points)
    for index, position in positions.items():
        if 0 <= index < len(points):
            points[index] = App.Vector(*position)
    obj.Points = points


def add_segment(obj, first, second):
    """Append a segment between two point indices and return its index."""
    if first == second:
        raise ValueError("a segment needs two different points")
    segments = list(obj.Segments)
    segments.extend([int(first), int(second)])
    obj.Segments = segments
    _pad_construction(obj, "Segment")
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
    it; an arc's normal comes from its three points.  Locked points are re-pinned
    where the turn puts them, so a Lock follows the element instead of fighting
    it.  Returns the row indices whose angles no single normal can meet.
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
                centre = tuple(obj.Points[centre_index])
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
            if rotation is not None:
                axis, angle = rotation
                for point in rim_points:
                    if point == centre_index:
                        continue
                    try:
                        position = tuple(obj.Points[point])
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
                positions = [tuple(obj.Points[point]) for point in triple]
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
        obj.Constraints = constraints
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


def toggle_construction(obj, points=(), segments=(), arcs=(), circles=()):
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


def _set_arcs(obj, triples, flags=None):
    """Write arcs back, adding the property to sketches made before it existed.

    Every write goes through here: a document saved before arcs were a property
    has no ``Arcs`` at all, and assigning it directly would raise in the middle
    of a fillet, after the corner had already been cut.  *flags* are the
    construction flags of the arcs, one per triple; without them the arcs keep
    the flags they have now.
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


def _set_circles(obj, entries, normals=None, flags=None):
    """Write circles back, adding their properties to an older sketch.

    Every write goes through here, like ``_set_arcs``: a document saved before
    circles existed has no ``Circles`` property at all, and assigning it
    directly would raise in the middle of an edit.  *normals* are one normal per
    entry; without them the circles keep the normals they have.  *flags* are the
    construction flags, one per entry.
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

    A fillet that keeps its corner trims the arms back to the arc, so they no
    longer share the corner point: it stays as construction, held on each arm's
    endless line by an ``OnSegment`` row.  The angle the legs make there is
    what that fillet's ``Angle`` row is measured at, and what the panel should
    offer when the two trimmed arms are picked.  Returns ``(degrees, corner,
    other_a, other_b)`` like :func:`segment_angle`, or ``None`` when no such
    point holds both lines.  An arm whose two ends lie on opposite sides of
    the point runs through it and has no one direction to read, so it is
    refused rather than guessed at.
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


def set_size_constraint(obj, index, kind, value):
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
    constraints[index] = dict(constraints[index], type=kind, value=number)
    obj.Constraints = constraints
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
    and where it moved to; a missing entry is an element that was deleted, so
    the constraint that named it goes with it.  A Tangent names two elements
    and a Radius or Diameter one, so the same rule covers both.
    """
    default = (
        "Arc"
        if constraint.get("type") in SIZE_CONSTRAINTS + ("EqualRadius", "ArcMid")
        else "Segment"
    )
    refs, kinds = _element_kinds(constraint, default)
    mapped = []
    for kind, ref in zip(kinds, refs):
        table = maps.get(kind) or {}
        if ref not in table:
            return None
        mapped.append(table[ref])
    return dict(constraint, refs=mapped, kinds=list(kinds))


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


def equal_radius_exists(obj, refs, kinds):
    """Whether the same two arcs or circles already have an EqualRadius row."""
    if len(refs) != len(kinds):
        return False
    try:
        wanted = sorted((str(kind), int(ref)) for kind, ref in zip(kinds, refs))
    except (TypeError, ValueError):
        return False
    for constraint in constraints_of(obj):
        if constraint.get("type") != "EqualRadius":
            continue
        existing, existing_kinds = _element_kinds(constraint, "Arc")
        if len(existing) != len(existing_kinds):
            continue
        try:
            pair = sorted(
                (str(kind), int(ref))
                for kind, ref in zip(existing_kinds, existing)
            )
        except (TypeError, ValueError):
            continue
        if pair == wanted:
            return True
    return False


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
        if kind in (
            "Angle",
            "Perpendicular",
            "Parallel",
            "Collinear",
            "EqualLength",
        ):
            candidates = refs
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
        obj.Constraints = constraints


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
        obj.Constraints = constraints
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
        constraints,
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
        obj.Constraints = constraints
        _mark_removed_redundant(obj)
        return None
    obj.Constraints = constraints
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
    first = len(constraints)
    constraints.extend(rows)
    kept_rows = set(range(len(constraints)))
    if check_repeats and auto_remove_redundants(obj):
        repeated = set(
            solver.redundant_constraints(
                [tuple(point) for point in obj.Points],
                list(obj.Segments),
                constraints,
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
    obj.Constraints = kept_constraints
    for index in range(first, len(constraints)):
        if index not in kept_rows:
            _mark_removed_redundant(obj)
    return [moved[index] for index in range(first, len(constraints)) if index in moved]


def remove_constraint(obj, index):
    constraints = constraints_of(obj)
    if 0 <= index < len(constraints):
        del constraints[index]
        obj.Constraints = constraints
        return True
    return False


#: Constraints that keep a single number, so they can be given a new value.
#: An OnPlane row keeps the point's signed distance from the sketch plane,
#: measured along the sketch normal, so 0 holds the point on the plane.
VALUE_CONSTRAINTS = (
    ("Distance", "Angle", "AxisDistance", "AngleAxis", "OnPlane")
    + tuple(solver.NORMAL_CONSTRAINTS)
    + tuple(solver.PLANE_DISTANCE)
    + SIZE_CONSTRAINTS
)


def set_constraint_value(obj, index, value):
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
    constraints[index] = updated
    obj.Constraints = constraints
    return True


def set_plane_distance(obj, kind, refs, value, index=None):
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
    if not set_constraint_value(obj, keep, value):
        return None
    below = sum(1 for row in rows if row < keep)
    constraints = constraints_of(obj)
    for row in reversed(rows):
        if row != keep:
            del constraints[row]
    obj.Constraints = constraints
    return keep - below


def sketch_plane_distance(obj, position):
    """Signed distance of *position* from the sketch plane, along its normal.

    The normal is read as a direction, so the answer is a true length and the
    same number the solver holds an OnPlane row's value at.  A sketch whose
    normal has no length has no side to measure from, so the answer is zero.
    """
    offset = geometry.sub(position, obj.PlaneOrigin)
    return geometry.dot(offset, geometry.unit(obj.PlaneNormal))


def _element_uses_point(obj, index):
    """Whether a surviving segment, arc or circle runs through point *index*."""
    if any(index in pair for pair in segments(obj)):
        return True
    if any(index in triple for triple in arcs(obj)):
        return True
    return any(index in pair for pair in circles(obj))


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
    return removed


def delete_point(obj, index):
    """Delete a point plus every segment, arc, circle and constraint that used it."""
    points = list(obj.Points)
    if not 0 <= index < len(points):
        return False
    del points[index]

    triples = arcs(obj)
    point_flags = construction(obj, "Point")
    segment_flags = construction(obj, "Segment")
    arc_flags = construction(obj, "Arc")

    kept_segments = []
    kept_segment_flags = []
    segment_map = {}  # old segment index -> its index after the removal
    for position, (start, end) in enumerate(segments(obj)):
        if index in (start, end):
            continue
        segment_map[position] = len(kept_segments) // 2
        kept_segment_flags.append(segment_flags[position])
        kept_segments.append(_shift(start, index))
        kept_segments.append(_shift(end, index))

    kept_arcs = []
    kept_arc_flags = []
    arc_map = {}  # old arc index -> its index after the removal
    for position, triple in enumerate(triples):
        if index in triple:
            continue
        arc_map[position] = len(kept_arcs)
        kept_arcs.append(tuple(_shift(ref, index) for ref in triple))
        kept_arc_flags.append(arc_flags[position])

    # The circles are rebuilt before the constraints are read, because a
    # Radius or Diameter on one of them has to follow the renumbering too.
    (
        kept_circles,
        kept_circle_normals,
        kept_circle_flags,
        circle_map,
    ) = _circles_without_point(obj, index)

    element_maps = {
        "Segment": segment_map,
        "Arc": arc_map,
        "Circle": circle_map,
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
            mapped = [segment_map.get(ref) for ref in refs]
            if any(ref is None for ref in mapped):
                continue
            refs = mapped
        elif kind in ELEMENT_CONSTRAINTS:
            # A Tangent, Radius or Diameter names elements, so it goes with the
            # one that went and is renumbered with every element that stayed.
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

    obj.Points = points
    obj.Segments = kept_segments
    _set_arcs(obj, kept_arcs, kept_arc_flags)
    _set_circles(obj, kept_circles, kept_circle_normals, kept_circle_flags)
    _write_construction(obj, "Point", point_flags)
    _write_construction(obj, "Segment", kept_segment_flags)
    obj.Constraints = kept_constraints
    return True


def _circles_without_point(obj, removed):
    """The circles with point *removed* dropped, and the others renumbered.

    Returns ``(entries, normals, flags, mapping)``, where *mapping* is the old
    index of each circle that stayed and its index after the removal.  A circle
    that used the point goes with it, exactly as a segment or an arc does, and
    the circles that stay have their indices shifted like every other point.
    Every deletion that removes a point goes through this, so a circle can never
    end up aimed at whatever point took the index - nor can a Radius or
    Diameter written for one.
    """
    entries = []
    normals = []
    flags = []
    mapping = {}
    current_normals = circle_normals(obj)
    current_flags = construction(obj, "Circle")
    for position, (centre, rim) in enumerate(circles(obj)):
        if removed in (centre, rim):
            continue
        mapping[position] = len(entries)
        entries.append((_shift(centre, removed), _shift(rim, removed)))
        normals.append(current_normals[position])
        flags.append(current_flags[position])
    return entries, normals, flags, mapping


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
            mapped = [segment_map.get(ref) for ref in refs]
            if any(ref is None for ref in mapped):
                continue
            refs = mapped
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
        elif kind == "SymmetricLine":
            # A mirror segment that went takes the row; the others move down.
            remapped = _remap_symmetric_line(constraint, None, segment_map)
            if remapped is None:
                continue
            constraint = remapped
        kept_constraints.append(dict(constraint, refs=refs))

    obj.Segments = kept
    _write_construction(obj, "Segment", flags)
    obj.Constraints = kept_constraints
    if cleanup:
        _drop_orphaned_points(obj, ends)
    return True


def delete_arc(obj, index, cleanup=True):
    """Delete one arc, its element constraints, and the points only it used."""
    triples = arcs(obj)
    if not 0 <= index < len(triples):
        return False
    ends = triples[index]
    flags = construction(obj, "Arc")
    kept_triples = []
    kept_flags = []
    arc_map = {}
    for position, triple in enumerate(triples):
        if position == index:
            continue
        arc_map[position] = len(kept_triples)
        kept_triples.append(tuple(triple))
        kept_flags.append(flags[position])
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
        if kind not in ELEMENT_CONSTRAINTS:
            kept_constraints.append(constraint)
            continue
        remapped = _remap_element(constraint, element_maps)
        if remapped is not None:
            kept_constraints.append(remapped)
    _set_arcs(obj, kept_triples, kept_flags)
    obj.Constraints = kept_constraints
    if cleanup:
        _drop_orphaned_points(obj, ends)
    return True


def delete_circle(obj, index, cleanup=True):
    """Delete one circle, its constraints, and the points only it used."""
    entries = circles(obj)
    if not 0 <= index < len(entries):
        return False
    candidates = tuple(entries[index]) + tuple(circle_points(obj, index))
    normals = circle_normals(obj)
    flags = construction(obj, "Circle")
    circle_map = {}
    for position in range(len(entries)):
        if position != index:
            circle_map[position] = position - 1 if position > index else position
    del entries[index]
    del normals[index]
    if 0 <= index < len(flags):
        del flags[index]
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
        if kind not in ELEMENT_CONSTRAINTS:
            kept_constraints.append(constraint)
            continue
        remapped = _remap_element(constraint, element_maps)
        if remapped is not None:
            kept_constraints.append(remapped)
    _set_circles(obj, entries, normals, flags)
    obj.Constraints = kept_constraints
    if cleanup:
        _drop_orphaned_points(obj, candidates)
    return True


def delete_elements(
    obj, point_indices=(), segment_indices=(), arc_indices=(), circle_indices=()
):
    """Delete points, segments, arcs and circles; returns how many left the sketch.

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
    chosen_points = sorted({index for index in point_indices if 0 <= index < point_count})
    chosen_segments = sorted(
        {index for index in segment_indices if 0 <= index < pair_count}
    )
    chosen_arcs = sorted({index for index in arc_indices if 0 <= index < triple_count})
    chosen_circles = sorted(
        {index for index in circle_indices if 0 <= index < circle_count}
    )
    candidates = set()
    for index in chosen_circles:
        candidates.update(circles(obj)[index])
        candidates.update(circle_points(obj, index))
    for index in chosen_arcs:
        candidates.update(arcs(obj)[index])
    for index in chosen_segments:
        candidates.update(segments(obj)[index])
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
    left_points = len(obj.Points)
    left_segments = len(segments(obj))
    left_arcs = len(arcs(obj))
    left_circles = len(circles(obj))
    return (
        (point_count - left_points)
        + (pair_count - left_segments)
        + (triple_count - left_arcs)
        + (circle_count - left_circles)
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


def keep_fillet_corner(obj):
    """Whether a fillet on this sketch keeps the corner as a construction point."""
    return bool(getattr(obj, KEEP_CORNER_PROPERTY, KEEP_CORNER_DEFAULT))


def set_keep_fillet_corner(obj, flag=True):
    """Store the fillet's keep-corner option on the sketch, adding it if missing."""
    if not hasattr(obj, KEEP_CORNER_PROPERTY):
        Sketch3D._add_properties(obj)
    setattr(obj, KEEP_CORNER_PROPERTY, bool(flag))
    return bool(flag)


def _last_values_group():
    """The parameter group the values are kept in, or ``None`` without one."""
    try:
        return App.ParamGet(LAST_VALUES_PATH)
    except Exception:  # pragma: no cover - FreeCAD always has parameters
        return None


def last_value(key):
    """The value measure *key* was last given, or ``None``.

    *key* is the measure a dialog asks for: ``Fillet``, ``Chamfer``, ``Radius``,
    ``Diameter`` or ``Distance``.  Sizes are more than zero, so a missing or
    broken entry reads as ``None`` and the dialog falls back to the measurement.
    """
    key = str(key)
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
    for key in LAST_VALUE_KEYS:
        try:
            group.RemFloat(key)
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
        "were changed to a length.".format(released)
    )


def _trimmed_pair(pair, corner, tangent):
    """A segment *pair* with its corner end replaced by the tangent point.

    The tangent point takes the corner's place in the pair, so the segment
    keeps the direction it had; reversing it would turn every Angle row that
    names it upside down.
    """
    return (tangent, pair[1]) if pair[0] == corner else (pair[0], tangent)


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
    del points[removed]

    point_flags = construction(obj, "Point")
    segment_flags = construction(obj, "Segment")
    arc_flags = construction(obj, "Arc")
    # Filleting construction arms leaves the new edge scaffolding too, so a
    # rounded corner does not turn into profile by accident.
    rebuilt_construction = bool(segment_flags[first] and segment_flags[second])

    old_count = len(corner["pairs"])
    mapping = {}
    kept_segments = []
    kept_segment_flags = []
    for index, pair in enumerate(rebuilt):
        if pair is None:
            continue
        if index < old_count:
            mapping[index] = len(kept_segments)
            kept_segment_flags.append(segment_flags[index])
        else:
            kept_segment_flags.append(rebuilt_construction)
        kept_segments.append((_shift(pair[0], removed), _shift(pair[1], removed)))

    kept_arcs = []
    kept_arc_flags = []
    arc_map = {}  # old arc index -> its index after the reshape
    for position, triple in enumerate(arcs(obj)):
        if removed in triple:
            continue
        arc_map[position] = len(kept_arcs)
        kept_arcs.append(tuple(_shift(point, removed) for point in triple))
        kept_arc_flags.append(arc_flags[position])
    added_arcs = []
    for triple in new_arcs:
        added_arcs.append(len(kept_arcs))
        kept_arcs.append(tuple(_shift(point, removed) for point in triple))
        kept_arc_flags.append(rebuilt_construction)

    # The circles are rebuilt before the constraints are read, because a Radius
    # or Diameter on one of them has to follow the renumbering too.
    (
        kept_circles,
        kept_circle_normals,
        kept_circle_flags,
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
            if any(ref not in mapping for ref in refs):
                dropped += 1
                continue
            refs = [mapping[ref] for ref in refs]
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
    _set_arcs(obj, kept_arcs, kept_arc_flags)
    _set_circles(obj, kept_circles, kept_circle_normals, kept_circle_flags)
    _write_construction(obj, "Point", point_flags)
    _write_construction(obj, "Segment", kept_segment_flags)
    obj.Constraints = kept_constraints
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
    to hold and is dropped.  The corner is flagged construction, so it leaves
    the shape but stays in the sketch.  Returns ``(dropped, mapping,
    added_arcs)`` like :func:`_replace_corner`.
    """
    corner_index = corner["corner"]
    segment_flags = construction(obj, "Segment")
    rebuilt_construction = bool(segment_flags[first] and segment_flags[second])

    old_count = len(corner["pairs"])
    mapping = {}
    kept_segments = []
    kept_segment_flags = []
    for index, pair in enumerate(rebuilt):
        if pair is None:
            continue
        if index < old_count:
            mapping[index] = len(kept_segments)
            kept_segment_flags.append(segment_flags[index])
        else:
            kept_segment_flags.append(rebuilt_construction)
        kept_segments.append((pair[0], pair[1]))

    old_arcs = [tuple(triple) for triple in arcs(obj)]
    kept_arcs = list(old_arcs)
    kept_arc_flags = construction(obj, "Arc")
    added_arcs = []
    for triple in new_arcs:
        added_arcs.append(len(kept_arcs))
        kept_arcs.append(tuple(triple))
        kept_arc_flags.append(rebuilt_construction)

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
            # the fillet used up takes the row with it.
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
            if any(ref not in mapping for ref in refs):
                dropped += 1
                continue
            rewritten = dict(constraint, refs=[mapping[ref] for ref in refs])
            if kind == "Angle" and set(refs) == {first, second}:
                # The angle between the two arms is measured at the corner,
                # which stays.  The arms no longer meet there, so without the
                # point a solve would read the supplement of the angle between
                # their directions and report the fillet as a conflict.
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
    _set_arcs(obj, kept_arcs, kept_arc_flags)
    _write_construction(obj, "Point", point_flags)
    _write_construction(obj, "Segment", kept_segment_flags)
    obj.Constraints = kept_constraints
    return dropped, mapping, added_arcs


def _release_equal_lengths(obj, trimmed):
    """Turn equal-length rows the trim made untrue into one length row.

    Trimming an arm changes its length, so an EqualLength between it and a
    segment that stayed can no longer hold.  That row was fixing the staying
    segment's length, so it becomes a Distance between that segment's ends at
    the length it has; an existing Distance on those points takes its place
    with no row added.  Removing the row outright would leave a fully
    constrained sketch with a degree of freedom.  Returns how many rows were
    changed.
    """
    trimmed = {int(index) for index in trimmed if index is not None}
    if not trimmed:
        return 0
    pairs = segments(obj)
    points = [tuple(float(c) for c in point) for point in obj.Points]

    def length_of(reference):
        try:
            start, end = pairs[int(reference)]
            return math.sqrt(
                sum(
                    (points[start][axis] - points[end][axis]) ** 2
                    for axis in range(3)
                )
            )
        except (IndexError, TypeError, ValueError):
            return None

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
        try:
            refs = [int(ref) for ref in list(constraint.get("refs") or [])]
        except (TypeError, ValueError):
            kept.append(constraint)
            continue
        if len(refs) != 2 or not any(ref in trimmed for ref in refs):
            kept.append(constraint)
            continue
        lengths = [length_of(ref) for ref in refs]
        if any(length is None for length in lengths):
            kept.append(constraint)
            continue
        if abs(lengths[0] - lengths[1]) <= 1e-7 * max(
            1.0, lengths[0], lengths[1]
        ):
            kept.append(constraint)
            continue
        # The equality has no shape to hold any more.  Hold the segment that
        # did not change at the length it has, so the sketch keeps every
        # degree of freedom it had before the trim.
        staying = [ref for ref in refs if ref not in trimmed]
        other = staying[0] if staying else refs[0]
        try:
            start, end = pairs[other]
            length = float(length_of(other))
        except (IndexError, TypeError, ValueError):
            kept.append(constraint)
            continue
        changed += 1
        if has_distance(start, end):
            continue
        kept.append(
            {
                "type": "Distance",
                "refs": [start, end],
                "value": length,
            }
        )
    if changed:
        obj.Constraints = kept
    return changed


def fillet_limit(obj, first, second):
    """Largest radius that still fits the corner, as ``(radius, message)``.

    The radius is ``None`` when the two segments cannot be filleted, and the
    message then says why.
    """
    corner, message = _corner(obj, first, second)
    if corner is None:
        return None, message
    reach = min(corner["length_a"], corner["length_b"])
    return reach * math.tan(corner["angle"] * 0.5), ""


def fillet_corner(obj, first, second, radius, keep_corner=None):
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
    ``KeepFilletCorner`` option, which the task panel's **Fillet: keep corner**
    box sets.  When that option is off and the sketch was fully constrained, a
    corner that rows name is kept automatically: deleting it would take those
    rows away and could free the arms, so the sketch would not stay fully
    constrained.  The message says why.  An explicit ``False`` still deletes
    the corner and the rows that used it, as a fillet always did.  When both
    arms are used up there is no arm left to hold the corner on, so it is
    deleted either way.

    Returns ``(True, message)``, or ``(False, message)`` saying what is wrong.
    """
    corner, message = _corner(obj, first, second)
    if corner is None:
        return False, message
    radius = float(radius)
    if radius <= 0.0:
        return False, "The fillet radius has to be bigger than zero."
    limit, _problem = fillet_limit(obj, first, second)
    if limit is not None and radius > limit:
        return False, (
            "The radius is too big for these segments; {:.4g} is the largest "
            "that fits.".format(limit)
        )
    was_fully_constrained = fully_constrained(obj)
    auto_kept = False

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
    if keep_corner is None:
        keep_corner = keep_fillet_corner(obj)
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
    # With both arms used up there is no line left to hold the corner on.
    keep_corner = bool(keep_corner) and not (used_a and used_b)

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
    if auto_kept:
        kept = (
            " The corner is kept as a construction point so the sketch stays "
            "fully constrained."
        )
    elif keep_corner:
        kept = " The corner is kept as a construction point."
    else:
        kept = ""
    message = "Filleted the corner with an arc.{}{}{}".format(
        kept, _dropped_note(dropped, keep_corner), _released_note(released)
    )
    if was_fully_constrained:
        # The old geometry was fully determined, and the fillet built every new
        # point at its one place.  Solving here confirms that and sets the green
        # state again; it should not move a single point.
        report = solve(obj, recompute=False)
        if not report.get("ok") or not fully_constrained(obj):
            message = "{} {}".format(
                message, obj.SolverMessage or "The solve did not settle."
            ).strip()
        else:
            message += " The sketch is still fully constrained."
    else:
        _invalidate_solver_state(obj)
    return True, message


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
    where the corner of a fillet is: the arms stop at the arc's tangent points.
    One row per arm keeps the construction point where the two legs meet, so the
    constraints and dimensions that named the old corner still measure it.  A
    row that is already there, or an arm the fillet used up, adds nothing.
    """
    for arm in (first, second):
        if arm not in segment_map:
            continue
        refs = [corner_index, segment_map[arm]]
        if find_constraints(obj, "OnSegment", refs):
            continue
        add_constraint(
            obj,
            {
                "type": "OnSegment",
                "refs": refs,
                "kinds": ["Point", "Segment"],
            },
        )


def chamfer_limit(obj, first, second):
    """Largest cut that still fits the corner, as ``(distance, message)``.

    The distance is ``None`` when the two segments cannot be chamfered, and the
    message then says why.
    """
    corner, message = _corner(obj, first, second)
    if corner is None:
        return None, message
    return min(corner["length_a"], corner["length_b"]), ""


def chamfer_corner(obj, first, second, distance):
    """Cut the corner two connected segments share with a straight edge.

    The 2D sketcher's equal-distance chamfer: both segments are trimmed back
    *distance* from the corner, the corner point goes away and one straight
    segment joins the two cut points.  A chamfer is that single segment, while a
    fillet's arc carries a middle point between its ends.  An EqualLength row
    that the trim makes untrue is changed to a Distance on the staying segment,
    the way a fillet does it.

    Returns ``(True, message)``, or ``(False, message)`` saying what is wrong.
    """
    corner, message = _corner(obj, first, second)
    if corner is None:
        return False, message
    distance = float(distance)
    if distance <= 0.0:
        return False, "The chamfer distance has to be bigger than zero."
    limit, _problem = chamfer_limit(obj, first, second)
    if limit is not None and distance > limit:
        return False, (
            "The distance is too big for these segments; {:.4g} is the largest "
            "that fits.".format(limit)
        )

    # At the largest distance the cut lands on an arm's far end: the arm is used
    # up, so the cut starts there and the empty arm is dropped rather than left
    # as a segment with no length.
    corner_at = corner["corner_at"]
    reach = 1e-9 * max(corner["length_a"], corner["length_b"], 1.0)
    used_a = corner["length_a"] - distance <= reach
    used_b = corner["length_b"] - distance <= reach

    points = corner["points"]
    base = len(points)
    new_points = []
    if used_a:
        cut_a_index = corner["other_a"]
    else:
        cut_a_index = base + len(new_points)
        new_points.append(geometry.add(corner_at, geometry.scale(corner["direction_a"], distance)))
    if used_b:
        cut_b_index = corner["other_b"]
    else:
        cut_b_index = base + len(new_points)
        new_points.append(geometry.add(corner_at, geometry.scale(corner["direction_b"], distance)))
    points = points + new_points

    rebuilt = []
    for position, (start, end) in enumerate(corner["pairs"]):
        if position == corner["first"]:
            rebuilt.append(None if used_a else (corner["other_a"], cut_a_index))
        elif position == corner["second"]:
            rebuilt.append(None if used_b else (cut_b_index, corner["other_b"]))
        else:
            rebuilt.append((start, end))
    rebuilt.append((cut_a_index, cut_b_index))

    dropped, segment_map, _added_arcs = _replace_corner(
        obj, corner, first, second, points, rebuilt
    )
    released = _release_equal_lengths(
        obj, (segment_map.get(first), segment_map.get(second))
    )
    _invalidate_solver_state(obj)
    return True, "Chamfered the corner.{}{}".format(
        _dropped_note(dropped), _released_note(released)
    )


# -- solving -------------------------------------------------------------------


def fully_constrained(obj):
    """True when the last solve left no degree of freedom: nothing else fits."""
    return bool(
        getattr(obj, "SolvedOK", False)
        and getattr(obj, "DoF", -1) == 0
        and len(getattr(obj, "Points", ())) > 0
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


def solve(obj, recompute=True):
    """Solve the constraints, write the moved points back and report the result.

    A solve that cannot satisfy every row writes no points: a conflict must not
    move the geometry - a locked point, a kept fillet corner - to a best fit
    that holds none of the rows.  The returned report still names the rows that
    cannot hold together, so the panel can say what has to go.
    """
    _migrate_aims(obj)
    _migrate_kept_corner_angles(obj)
    unapplied = apply_normal_angles(obj)
    plane_origin = tuple(obj.PlaneOrigin)
    plane_normal = tuple(obj.PlaneNormal)
    report = solver.solve(
        [tuple(point) for point in obj.Points],
        list(obj.Segments),
        constraints_of(obj),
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
            points, segments(obj), arcs(obj), circles(obj), constraints_of(obj)
        )
        obj.Points = [App.Vector(*point) for point in points]
        normals = report.get("circle_normals")
        if normals:
            # A normal-angle constraint turns a circle's stored plane; the first
            # rim and every OnCircle point were solved into that plane.
            _set_circles(
                obj, circles(obj), normals, construction(obj, "Circle")
            )
    obj.SolvedOK = report["ok"]
    obj.DoF = int(report["dof"])
    obj.FullyConstrained = fully_constrained(obj)
    obj.SolverMessage = describe(
        report, constraints_of(obj), _take_removed_redundants(obj)
    )
    if recompute:
        obj.recompute()
    return report


def describe(report, constraints, removed=0):
    """One-line human summary of a solve report.

    *removed* is how many redundant constraints the last edit dropped, which is
    said after the solve's own result.
    """
    total = len(constraints)
    broken = report.get("broken") or []
    problems = report["problems"]

    def name(index):
        if 0 <= index < total:
            return constraints[index].get("type", "?")
        return "?"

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
            names.append("{} #{} - {}".format(kind, index + 1, reason))
        more = "" if len(broken) <= 4 else ", ..."
        faults.append("Cannot act: {}{}".format("; ".join(names), more))
    if problems:
        names = [
            "{0} #{1} ({2:.3g})".format(name(index), index + 1, residual)
            for index, residual in problems[:4]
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

    The sketch is needed for the one kind that names an element rather than the
    points it holds: a Lock over a segment's ends reads as that segment.
    """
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
        return "Equal length {}".format(_refs_text(refs, True))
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
    they keep working and the choice can be stored afterwards.
    """
    name = PLANE_PROPERTY.format(plane)
    if not hasattr(obj, name):
        _add_plane_properties(obj)
    return bool(getattr(obj, name, True))


def set_plane_visible(obj, plane, visible):
    """Draw or hide the global *plane* for the sketch *obj*."""
    name = PLANE_PROPERTY.format(plane)
    if not hasattr(obj, name):
        _add_plane_properties(obj)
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
