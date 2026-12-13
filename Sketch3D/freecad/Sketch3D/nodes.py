"""Coin scene graph for the 3D sketch.

Split out of the view provider so the drawing code can be checked without a
GUI: ``pivy.coin`` imports fine in console mode, while ``FreeCADGui`` does not.

The scene is one separator with these parts:

* the three global planes (XY, XZ, YZ), each a coloured grid on the world origin,
* the sketch plane: a grid and a border on its own origin,
* the origin triad: the three global axes, endless while the sketch is open,
  plus the origin marker,
* the sketch geometry: segments, arcs, circles and points,
* distance indicators for the plane-distance constraints,
* a dimension line with its value for each point-to-point Distance,
* an arc with its value for each Angle,
* a small box around each locked point,
* a highlight layer for the current selection,
* the snap marker: a ring around the spot a snap will put the point.
"""

from __future__ import annotations

import math

import pivy.coin as coin

from . import geometry
from . import solver

#: Pixels across a sketch point, and the default of ``update`` too.  A point
#: has to be found by eye against a two-pixel line of the same amber, and six
#: pixels was too close to the line width to pick out; ten make the dot read at
#: a glance and give the cursor more to aim at.
DEFAULT_POINT_PIXELS = 10.0

#: Colours used when the view properties are not set.
COLORS = {
    "plane": (0.62, 0.66, 0.70),
    "grid": (0.55, 0.58, 0.62),
    "border": (0.35, 0.38, 0.42),
    # Amber: readable on a white background and on the default dark one.
    "line": (0.85, 0.47, 0.10),
    "point": (1.0, 0.62, 0.15),
    "highlight": (0.15, 0.75, 1.0),
    "axis_x": (0.90, 0.25, 0.25),
    "axis_y": (0.35, 0.80, 0.30),
    "axis_z": (0.30, 0.50, 0.95),
}


#: One colour per global plane: the light of the two axes the plane holds.
#: XY is pale yellow (red X and green Y), XZ pale magenta (red X and blue Z),
#: YZ pale cyan (green Y and blue Z).  Pale on purpose: a plane takes the mix of
#: its own axes, so a saturated grid can no longer be taken for the axis it does
#: not hold - a blue XY grid used to read as the Z axis.
PLANE_COLORS = {
    "XY": (0.90, 0.86, 0.45),
    "XZ": (0.88, 0.62, 0.88),
    "YZ": (0.45, 0.80, 0.85),
}

#: A deeper shade of each plane colour, for the plane-distance marks.  A grid is
#: pale so that it stays behind the geometry, but a drop line has to be read at a
#: glance: the pale yellow is only 1.4:1 against a light background, while every
#: shade here holds at least 3.2:1 against white and against the dark 3D one.
PLANE_MARK_COLORS = {
    "XY": (0.56, 0.53, 0.26),
    "XZ": (0.62, 0.44, 0.62),
    "YZ": (0.32, 0.54, 0.57),
}

#: Colour of a point-to-point dimension line and its value.  Violet keeps it
#: apart from the plane colours and from the amber geometry, and it is readable
#: on both a white and a dark 3D background.
DIMENSION_COLOR = (0.72, 0.42, 0.95)

#: Colour of the box drawn around a locked point.
LOCK_COLOR = (0.10, 0.70, 0.70)

#: Colour of the geometry once the sketch is fully constrained.  Green is what
#: the 2D sketcher uses for a sketch with nothing left to constrain, and it
#: stands out from the amber of geometry that can still move.
CONSTRAINED_COLOR = (0.10, 0.70, 0.20)

#: Colour of construction geometry: the blue of the 2D sketcher's construction
#: lines, deep enough to stay readable on a white background and on a dark one.
#: The fully constrained green deliberately does not replace it: scaffolding
#: keeps its own colour, as it does in the sketcher.
CONSTRUCTION_COLOR = (0.22, 0.30, 0.85)

#: The snap marker, in the two ambers of the snap button icons: a deeper ring
#: around a light centre dot.  Deeper than the geometry on purpose, so the ring
#: still reads when it is drawn around an amber point.
SNAP_RING_COLOR = (0.76, 0.42, 0.07)
SNAP_DOT_COLOR = (1.0, 0.77, 0.30)

#: Line width of the snap ring.  A marker does not follow the sketch's line
#: weight: it is a pointer, and has to stand out from what it points at.
SNAP_WIDTH = 2.5

#: Normal of each global plane.
PLANE_NORMALS = {
    "XY": (0.0, 0.0, 1.0),
    "XZ": (0.0, 1.0, 0.0),
    "YZ": (1.0, 0.0, 0.0),
}


def axis_length(size, reach=0.0):
    """How far the origin triad's axes reach from the origin, in model units.

    *reach* is how far they must go to cross the view, which the view provider
    measures from the camera; 0 means the sketch is closed and the triad is the
    short stub that marks the origin.
    """
    if reach and float(reach) > 0.0:
        return max(float(reach), 1.0)
    return max(float(size) * 0.12, 1.0)


_SKIP_TYPE = []


def _skip_fit_type():
    """The ``SoSkipBoundingGroup`` type, if this build has it; cached once."""
    if not _SKIP_TYPE:
        try:
            _SKIP_TYPE.append(coin.SoType.fromName("SoSkipBoundingGroup"))
        except Exception:  # noqa: BLE001 - a missing node must not stop drawing
            _SKIP_TYPE.append(None)
    return _SKIP_TYPE[0]


def _skip_fit_group():
    """A group that *Fit All* leaves out, if this build has one.

    The endless axes must not stretch the view when FreeCAD fits the sketch: a
    fit to a line several times the view long would shrink the sketch to a dot.
    FreeCAD's own Sketcher keeps its stretched axes out of the fit with
    an ``SoSkipBoundingGroup``, so the same node is used here.  It comes from
    the GUI library; without it, the axes go in a plain separator and the fit
    takes them in.
    """
    try:
        entry = _skip_fit_type()
        node = entry.createInstance() if entry is not None else None
        if node is not None:
            # The node starts in its INCLUDE mode, and the mode is what tells a
            # bounding box action to leave the children out; set it here, so the
            # first fit of a fresh view already skips the axes instead of only
            # the fits that come after FreeCAD has switched the mode itself.
            field = node.getField("mode")
            if field is not None:
                field.setValue(1)  # EXCLUDE_BBOX
            return node
    except Exception:  # noqa: BLE001 - a missing node must not stop drawing
        pass
    return coin.SoSeparator()


def _base_color(color):
    node = coin.SoBaseColor()
    node.rgb = color
    return node


def _label(position, text, color, size=12.0):
    """Billboarded text at *position*: the value next to its dimension line."""
    separator = coin.SoSeparator()
    translation = coin.SoTranslation()
    translation.translation.setValue(
        float(position[0]), float(position[1]), float(position[2])
    )
    separator.addChild(translation)
    separator.addChild(_base_color(color))
    label = coin.SoText2()
    label.string = text
    label.fontSize = size
    label.justification = coin.SoText2.CENTER
    separator.addChild(label)
    return separator


def _number_text(value):
    """A short label for a value: ``12.5`` rather than ``12.500000``."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    text = "{:.3f}".format(number).rstrip("0").rstrip(".")
    return text if text not in ("", "-0") else "0"


def _perpendicular(direction):
    """A unit vector at right angles to *direction*."""
    for helper in ((0.0, 0.0, 1.0), (0.0, 1.0, 0.0), (1.0, 0.0, 0.0)):
        across = geometry.cross(direction, helper)
        if geometry.length(across) > 0.2:
            return geometry.unit(across)
    return (1.0, 0.0, 0.0)


def _box_edges(center, half):
    """Corners and index pairs of a small cube around *center*."""
    corners = [
        (center[0] + sx * half, center[1] + sy * half, center[2] + sz * half)
        for sx in (-1.0, 1.0)
        for sy in (-1.0, 1.0)
        for sz in (-1.0, 1.0)
    ]
    pairs = []
    for index, corner in enumerate(corners):
        for other in range(index + 1, len(corners)):
            steps = sum(
                1
                for axis in range(3)
                if abs(corner[axis] - corners[other][axis]) > 1e-9
            )
            if steps == 1:  # an edge, not a face or body diagonal
                pairs.append((index, other))
    return corners, pairs


def _flags(values, length):
    """*values* as a list of bools, padded or cut to *length*."""
    flags = [bool(value) for value in (values or ())][:length]
    return flags + [False] * (length - len(flags))


def _unit(direction):
    """*direction* as a unit tuple, or ``None`` for no direction."""
    if direction is None:
        return None
    values = [float(value) for value in direction]
    length = math.sqrt(sum(value * value for value in values))
    if length <= 1e-12:
        return None
    return tuple(value / length for value in values)


def _coordinates(points):
    node = coin.SoCoordinate3()
    node.point.setValues(0, len(points), [tuple(float(c) for c in point) for point in points])
    return node


def _line_set(points, index_pairs, color, width, dashed=False):
    """A ``SoIndexedLineSet`` for *points* joined as ``index_pairs``."""
    separator = coin.SoSeparator()
    separator.addChild(_base_color(color))
    style = coin.SoDrawStyle()
    style.lineWidth = width
    if dashed:
        # Marks belonging to a constraint are dashed, so they read as
        # annotations even when they run along a grid of the same colour.
        style.linePattern = 0x3333
    separator.addChild(style)
    separator.addChild(_coordinates(points))

    indices = []
    for start, end in index_pairs:
        indices.extend([start, end, -1])
    lines = coin.SoIndexedLineSet()
    if indices:
        lines.coordIndex.setValues(0, len(indices), indices)
    separator.addChild(lines)
    return separator


def _point_set(points, color, size):
    separator = coin.SoSeparator()
    separator.addChild(_base_color(color))
    style = coin.SoDrawStyle()
    style.pointSize = size
    separator.addChild(style)
    separator.addChild(_coordinates(points))
    separator.addChild(coin.SoPointSet())
    return separator


class SketchNodes:
    """Builds and updates the scene graph of one sketch."""

    def __init__(self):
        self.root = coin.SoSeparator()

        light = coin.SoLightModel()
        light.model = coin.SoLightModel.BASE_COLOR
        self.root.addChild(light)

        self.global_root = coin.SoSeparator()
        self.plane_root = coin.SoSeparator()
        self.axis_root = coin.SoSeparator()
        self.geometry_root = coin.SoSeparator()
        self.constraints_root = coin.SoSeparator()
        self.highlight_root = coin.SoSeparator()
        # The snap marker is drawn last: it is a cursor for the next click, not
        # part of the sketch, so nothing may cover it.
        self.snap_root = coin.SoSeparator()
        self.root.addChild(self.global_root)
        self.root.addChild(self.plane_root)
        self.root.addChild(self.axis_root)
        self.root.addChild(self.geometry_root)
        self.root.addChild(self.constraints_root)
        self.root.addChild(self.highlight_root)
        self.root.addChild(self.snap_root)

        #: The global planes only change with their extent and spacing.
        self._global_signature = None
        self.global_rebuilds = 0

        # The origin triad has a layer of its own: while the sketch is open its
        # axes follow the camera, and only those four nodes are rebuilt on a
        # zoom, not the plane's grid.
        self._axis_state = None
        self._axis_signature = None
        self.axis_reach = 0.0

        # The plane and its grid only change when the plane does, which makes
        # rebuilding them on every mouse movement of a drag pure waste.
        self._plane_signature = None
        self.plane_rebuilds = 0

    # -- public API ------------------------------------------------------------

    def update(
        self,
        points,
        segments,
        arcs=(),
        plane_origin=(0.0, 0.0, 0.0),
        plane_normal=(0.0, 0.0, 1.0),
        plane_size=100.0,
        grid_spacing=10.0,
        show_plane=True,
        show_grid=True,
        working_plane=True,
        line_width=2.0,
        point_size=DEFAULT_POINT_PIXELS,
        selected_points=(),
        selected_segments=(),
        selected_arcs=(),
        colors=None,
        selected_origin=False,
        selected_axis=None,
        show_global_planes=True,
        plane_distances=(),
        sketch_plane_distances=(),
        distances=(),
        angles=(),
        locked=(),
        plane_visibility=None,
        trailing=None,
        editing=False,
        fully_constrained=False,
        snap=None,
        construction_points=(),
        construction_segments=(),
        construction_arcs=(),
        circles=(),
        selected_circles=(),
        construction_circles=(),
        point_count=None,
        axis_reach=0.0,
        axis_view=None,
    ):
        """Rebuild the scene for the given sketch state.

        ``arcs`` are ``(start, middle, end)`` point index triples; they are drawn
        as a fine polyline of the true arc the three points carry, and the ones
        in ``selected_arcs`` are drawn in the highlight layer.  ``circles`` are
        ``(centre, normal, radius)`` entries already resolved to positions: a
        circle is drawn as a closed polyline around its true curve, and the ones
        in ``selected_circles`` are drawn in the highlight layer.
        ``distances`` are ``(start, end, value)`` dimension lines and ``angles``
        are ``(corner, far_a, far_b, value)`` arcs at a shared corner.
        ``plane_distances`` are ``(position, plane)`` marks for the three global
        planes, and ``sketch_plane_distances`` are ``(position, foot)`` marks
        for points held off the sketch plane: a drop line to the foot, with a
        small cross there.
        ``trailing`` is an optional ``(start, end)`` point pair drawn as a
        rubber band while a segment is being placed, or a list of such pairs
        when the preview is a curve, as the three-point arc tool shows it. ``snap`` is an optional
        ``(position, radius, facing)``: the ring marking where the active snap
        will put the point, with the radius in model units and the ring facing
        *facing*. ``editing`` says whether
        the sketch is open in its task panel: the planes are editing furniture,
        so without it only the geometry and the short origin triad are drawn.
        Open, the triad's axes run endless across the view, the way the 2D
        sketcher draws its axes.
        ``fully_constrained`` draws the geometry in the constrained colour.
        ``working_plane`` is the Show plane toolbar button: False leaves the
        sketch plane and its grid out of the scene, and the world plane that
        stands in for it when the sketch lies on one of them.
        ``point_count`` is how many entries of ``points`` are the sketch's own:
        a preview appends its samples after them, and those are curve samples
        that must not be drawn as point markers.
        ``construction_points``, ``construction_segments``,
        ``construction_arcs`` and ``construction_circles`` flag the geometry
        drawn as construction: blue,
        and dashed for the edges, so scaffolding reads as scaffolding.  Like
        the planes, construction geometry is editing furniture: it is drawn
        only while the sketch is open in its task panel, because outside it
        the sketch is its shape, and its shape has no scaffolding.
        """
        palette = dict(COLORS)
        if colors:
            palette.update({key: value for key, value in colors.items() if value})

        if fully_constrained:
            # The colour *is* the message, so it wins over the view's own line
            # and point colours: a sketch with nothing left to constrain is
            # drawn green.
            palette["line"] = CONSTRAINED_COLOR
            palette["point"] = CONSTRAINED_COLOR

        visibility = {
            name: bool((plane_visibility or {}).get(name, True))
            for name in ("XY", "XZ", "YZ")
        }

        # When the sketch plane lies on one of the world planes, that plane *is*
        # the working plane: its coloured grid stands in for the sketch plane's
        # own surface, and switching the world plane off switches the working
        # plane off with it, instead of leaving a second grid behind.
        # Outside the task panel no plane is drawn at all: they only get in the
        # way of the geometry the other workbenches are looking at.
        sketch_plane = self._global_plane_of(plane_origin, plane_normal)
        surface = bool(editing) and sketch_plane is None

        # The Show plane button turns off exactly one plane: the sketch plane's
        # own surface and grid, and the world plane that stands in for it when
        # the two are the same plane.
        if not working_plane:
            show_plane = False
            show_grid = False
            if sketch_plane is not None:
                visibility[sketch_plane] = False

        # The origin triad: short stubs unless the sketch is open, when its axes
        # run across the view.  *axis_reach* is how far the view provider
        # measured the camera says they must go, *axis_view* which way the
        # camera looks; the triad's own layer keeps a camera move from
        # rebuilding the plane grid below.
        self._axis_view = _unit(axis_view)
        self._axis_state = (
            tuple(float(c) for c in plane_origin),
            float(plane_size),
            (
                tuple(palette["axis_x"]),
                tuple(palette["axis_y"]),
                tuple(palette["axis_z"]),
                tuple(palette["point"]),
            ),
            bool(editing),
            self._axis_view,
            selected_axis if selected_axis in (0, 1, 2) else None,
            tuple(palette["highlight"]),
        )
        self.axis_reach = max(0.0, float(axis_reach))
        axis_signature = (self._axis_state, round(self.axis_reach, 6))
        if axis_signature != self._axis_signature:
            self._build_axes()
            self._axis_signature = axis_signature

        signature = (
            tuple(float(c) for c in plane_origin),
            tuple(float(c) for c in plane_normal),
            float(plane_size),
            float(grid_spacing),
            bool(show_plane),
            bool(show_grid),
            bool(surface),
            tuple(palette["plane"]),
            tuple(palette["grid"]),
            tuple(palette["border"]),
        )
        global_signature = (
            bool(editing),
            bool(show_global_planes),
            float(plane_size),
            float(grid_spacing),
            tuple(visibility[name] for name in ("XY", "XZ", "YZ")),
            tuple(tuple(PLANE_COLORS[name]) for name in ("XY", "XZ", "YZ")),
        )
        if global_signature != self._global_signature:
            self._build_global_planes(
                plane_size,
                grid_spacing,
                bool(show_global_planes) and bool(editing),
                visibility,
            )
            self._global_signature = global_signature

        if signature != self._plane_signature:
            self._build_plane(
                plane_origin,
                plane_normal,
                plane_size,
                grid_spacing,
                show_plane,
                show_grid,
                palette,
                surface,
            )
            self._plane_signature = signature
        self._build_geometry(
            points,
            segments,
            line_width,
            point_size,
            palette,
            trailing=trailing,
            arcs=arcs,
            construction_points=construction_points,
            construction_segments=construction_segments,
            construction_arcs=construction_arcs,
            circles=circles,
            construction_circles=construction_circles,
            point_count=point_count,
            editing=bool(editing),
        )
        self._build_constraint_marks(
            plane_distances,
            line_width,
            distances,
            locked,
            max(min(float(plane_size) * 0.015, 2.0), 0.4),
            angles,
            sketch_distances=sketch_plane_distances,
        )
        self._build_highlight(
            points,
            segments,
            selected_points,
            selected_segments,
            line_width,
            point_size,
            palette,
            plane_origin,
            selected_origin,
            arcs=arcs,
            selected_arcs=selected_arcs,
            circles=circles,
            selected_circles=selected_circles,
        )
        self._build_snap_marker(snap)

    # -- parts -----------------------------------------------------------------

    @staticmethod
    def _sits_on(sketch_origin, sketch_normal, plane):
        """True when the sketch plane already is the global *plane*."""
        try:
            if max(abs(float(c)) for c in sketch_origin) > 1e-6:
                return False
            normal = PLANE_NORMALS[plane]
            length = sum(float(sketch_normal[i]) ** 2 for i in range(3)) ** 0.5
            if length < 1e-9:
                return False
            cosine = sum(
                float(sketch_normal[i]) * normal[i] for i in range(3)
            ) / length
            return abs(cosine) > 1.0 - 1e-6
        except (TypeError, ValueError, KeyError):
            return False

    @classmethod
    def _global_plane_of(cls, origin, normal):
        """Name of the global plane the sketch plane lies on, or ``None``."""
        for name in ("XY", "XZ", "YZ"):
            if cls._sits_on(origin, normal, name):
                return name
        return None

    def _build_global_planes(self, size, grid_spacing, show, visibility=None):
        """The world planes: coloured, see-through grids on the origin."""
        self.global_rebuilds += 1
        self.global_root.removeAllChildren()
        if not show:
            return

        origin = (0.0, 0.0, 0.0)
        for name in ("XY", "XZ", "YZ"):
            if visibility is not None and not visibility.get(name, True):
                continue
            colour = PLANE_COLORS[name]
            normal = PLANE_NORMALS[name]
            corners = geometry.plane_corners(origin, normal, size)
            if grid_spacing and grid_spacing > 0:
                grid = geometry.grid_lines(origin, normal, grid_spacing, size)
                coordinates = []
                pairs = []
                for start, end in grid:
                    pairs.append((len(coordinates), len(coordinates) + 1))
                    coordinates.extend([start, end])
                self.global_root.addChild(
                    _line_set(coordinates, pairs, colour, 1.0)
                )
            self.global_root.addChild(
                _line_set(
                    corners, [(0, 1), (1, 2), (2, 3), (3, 0)], colour, 2.0
                )
            )

    def _add_angle_mark(self, corner, far_a, far_b, value, line_width):
        """A dashed arc at a shared corner, with the angle written beside it."""
        corner = tuple(float(c) for c in corner)
        away_a = geometry.sub(tuple(float(c) for c in far_a), corner)
        away_b = geometry.sub(tuple(float(c) for c in far_b), corner)
        span_a = geometry.length(away_a)
        span_b = geometry.length(away_b)
        if span_a < 1e-9 or span_b < 1e-9:
            return
        unit_a = geometry.scale(away_a, 1.0 / span_a)
        unit_b = geometry.scale(away_b, 1.0 / span_b)
        angle = geometry.angle_between(unit_a, unit_b)
        turn = geometry.cross(unit_a, unit_b)
        # Short enough to stay inside the corner, long enough to read.
        radius = min(0.3 * min(span_a, span_b), 8.0)
        if angle < 1e-6:
            return  # the arms lie on top of each other: no corner to mark
        if geometry.length(turn) < 1e-9:
            # Straight through: the arms span no plane, so there is no arc to
            # draw, but the value still belongs at the joint.
            self.constraints_root.addChild(
                _label(
                    geometry.add(
                        corner, geometry.scale(_perpendicular(unit_a), radius * 1.45)
                    ),
                    _number_text(value) + "°",
                    DIMENSION_COLOR,
                )
            )
            return
        turn = geometry.unit(turn)
        across = geometry.unit(geometry.cross(turn, unit_a))

        steps = max(2, int(math.ceil(angle / (math.pi / 12.0))))
        arc = []
        for step in range(steps + 1):
            phi = angle * step / steps
            direction = geometry.add(
                geometry.scale(unit_a, math.cos(phi)),
                geometry.scale(across, math.sin(phi)),
            )
            arc.append(geometry.add(corner, geometry.scale(direction, radius)))
        self.constraints_root.addChild(
            _line_set(
                arc, [(k, k + 1) for k in range(len(arc) - 1)], DIMENSION_COLOR, line_width + 1.0, True
            )
        )

        # The value, just outside the middle of the arc.
        half = angle * 0.5
        middle = geometry.add(
            geometry.scale(unit_a, math.cos(half)), geometry.scale(across, math.sin(half))
        )
        self.constraints_root.addChild(
            _label(
                geometry.add(corner, geometry.scale(middle, radius * 1.45)),
                _number_text(value) + "°",
                DIMENSION_COLOR,
            )
        )

    def _add_drop_mark(self, point, foot, colour, line_width):
        """A dashed drop line from *point* to *foot*, and two ticks there.

        The ticks run square to the line, so they lie in the plane the foot is
        on.  A mark from a world plane and one from the sketch plane are drawn
        the same way, with the colour of the plane it belongs to.
        """
        drop = geometry.sub(point, foot)
        span = geometry.length(drop)
        if span < 1e-9:
            return
        down = geometry.scale(drop, 1.0 / span)
        across = _perpendicular(down)
        other = _unit(geometry.cross(down, across)) or across
        self.constraints_root.addChild(
            _line_set([point, foot], [(0, 1)], colour, line_width + 1.0, True)
        )
        tick = min(max(span * 0.25, 0.5), 3.0)
        for direction in (across, other):
            self.constraints_root.addChild(
                _line_set(
                    [
                        geometry.add(foot, geometry.scale(direction, -tick)),
                        geometry.add(foot, geometry.scale(direction, tick)),
                    ],
                    [(0, 1)],
                    colour,
                    line_width + 1.0,
                    True,
                )
            )

    def _build_constraint_marks(
        self,
        marks,
        line_width,
        distances=(),
        locked=(),
        marker=1.0,
        angles=(),
        sketch_distances=(),
    ):
        """Drop lines for plane distances, dimension lines, angles and lock boxes."""
        self.constraints_root.removeAllChildren()
        for position, plane in marks or ():
            colour = PLANE_MARK_COLORS.get(plane)
            axis = solver.PLANE_AXES.get(plane)
            if colour is None or axis is None:
                continue
            point = tuple(float(c) for c in position)
            if abs(point[axis]) < 1e-9:
                # A zero distance has no drop line to draw.  A small cross on
                # the point, in the plane's colour, still says it is held there.
                half = max(float(marker) * 0.5, 0.2)
                across = [index for index in range(3) if index != axis]
                first = list(point)
                first[across[0]] -= half
                second = list(point)
                second[across[0]] += half
                third = list(point)
                third[across[1]] -= half
                fourth = list(point)
                fourth[across[1]] += half
                self.constraints_root.addChild(
                    _line_set(
                        [
                            tuple(first),
                            tuple(second),
                            tuple(third),
                            tuple(fourth),
                        ],
                        [(0, 1), (2, 3)],
                        colour,
                        line_width + 1.0,
                        True,
                    )
                )
                continue
            foot = list(point)
            foot[axis] = 0.0
            self._add_drop_mark(point, tuple(foot), colour, line_width)

        # A point held off the sketch plane: the same drop line, along the
        # sketch normal, with a small cross where it lands.  Violet, not the
        # plane's pale grey: the grid behind would swallow a grey mark.
        for position, foot in sketch_distances or ():
            point = tuple(float(c) for c in position)
            base = tuple(float(c) for c in foot)
            drop = geometry.sub(point, base)
            span = geometry.length(drop)
            if span < 1e-9:
                continue
            self._add_drop_mark(point, base, DIMENSION_COLOR, line_width)

        for start, end, value in distances or ():
            first = tuple(float(c) for c in start)
            second = tuple(float(c) for c in end)
            direction = geometry.sub(second, first)
            span = geometry.length(direction)
            if span < 1e-9:  # coincident: nothing to measure
                continue
            direction = geometry.scale(direction, 1.0 / span)
            across = _perpendicular(direction)
            tick = min(span * 0.12, 3.0)

            # The measured span itself, with a tick across each end.
            self.constraints_root.addChild(
                _line_set(
                    [first, second], [(0, 1)], DIMENSION_COLOR, line_width + 1.0, True
                )
            )
            for point in (first, second):
                self.constraints_root.addChild(
                    _line_set(
                        [
                            geometry.sub(point, geometry.scale(across, tick)),
                            geometry.add(point, geometry.scale(across, tick)),
                        ],
                        [(0, 1)],
                        DIMENSION_COLOR,
                        line_width + 1.0,
                        True,
                    )
                )

            # The value, just off the middle of the line.
            middle = geometry.scale(geometry.add(first, second), 0.5)
            self.constraints_root.addChild(
                _label(
                    geometry.add(middle, geometry.scale(across, tick * 1.6)),
                    _number_text(value),
                    DIMENSION_COLOR,
                )
            )

        for corner, far_a, far_b, value in angles or ():
            self._add_angle_mark(corner, far_a, far_b, value, line_width)

        # A locked point is pinned: a small box marks it as fixed.
        half = max(float(marker) * 0.5, 0.2)
        for position in locked or ():
            center = tuple(float(c) for c in position)
            corners, pairs = _box_edges(center, half)
            self.constraints_root.addChild(
                _line_set(corners, pairs, LOCK_COLOR, line_width, False)
            )

    def _build_plane(
        self,
        origin,
        normal,
        size,
        grid_spacing,
        show_plane,
        show_grid,
        palette,
        surface=True,
    ):
        """The sketch plane's own grid and outline."""
        self.plane_rebuilds += 1
        self.plane_root.removeAllChildren()
        if not show_plane:
            return

        origin = tuple(float(c) for c in origin)
        normal = tuple(float(c) for c in normal)
        corners = geometry.plane_corners(origin, normal, size)
        if surface:

        # No filled face: the plane is drawn as a grid plus a border, so it is
        # see-through and nothing behind it is hidden.  A translucent face was
        # tried and measured: Coin's material transparency is heavily damped in
        # FreeCAD's viewer, so even ``transparency = 1.0`` still renders at about
        # half opacity and keeps covering the geometry behind the plane.

            if show_grid and grid_spacing and grid_spacing > 0:
                grid = geometry.grid_lines(origin, normal, grid_spacing, size)
                coordinates = []
                pairs = []
                for start, end in grid:
                    pairs.append((len(coordinates), len(coordinates) + 1))
                    coordinates.extend([start, end])
                self.plane_root.addChild(
                    _line_set(coordinates, pairs, palette["grid"], 1.0)
                )

            # The outline carries the plane colour, since there is no filled face
            # left for it to tint.
            self.plane_root.addChild(
                _line_set(
                    corners, [(0, 1), (1, 2), (2, 3), (3, 0)], palette["plane"], 2.0
                )
            )

    def _build_axes(self):
        """The origin triad: short stubs closed, endless axes while open.

        Open, the axes run both ways through the origin, far enough to leave the
        view on every side, the way the 2D sketcher draws its axes.  Each line
        is the axis's projected direction in the plane of the view through the
        origin: the projection looks the same, and the line keeps one depth, so
        the camera's near and far planes cannot clip it when the view is wide.
        They are put in a group that *Fit All* leaves out, so fitting the sketch
        does not follow them; closed, the triad is the small size marker that is
        left in place of the sketch plane.
        """
        self.axis_root.removeAllChildren()
        if self._axis_state is None:
            return
        (
            origin,
            size,
            colours,
            editing,
            view,
            selected_axis,
            highlight,
        ) = self._axis_state
        endless = bool(editing) and self.axis_reach > 0.0
        length = axis_length(size, self.axis_reach if endless else 0.0)
        separator = coin.SoSeparator()
        axes = _skip_fit_group() if endless else separator
        for axis, colour in enumerate(colours[:3]):
            direction = [0.0, 0.0, 0.0]
            direction[axis] = 1.0
            if endless and view is not None:
                # The part of the axis across the view; an axis that points
                # straight at the camera has none, and is its origin dot.  The
                # picking asks the same helper, so the line picked is the line
                # drawn.
                across = geometry.axis_view_direction(direction, view)
                if across is None:
                    continue
                direction = list(across)
            # Closed, the triad is a marker that only points out from the
            # origin; open, the lines run both ways through it.
            start = (
                [origin[i] - length * direction[i] for i in range(3)]
                if endless
                else list(origin)
            )
            end = [origin[i] + length * direction[i] for i in range(3)]
            # A selected axis is drawn like any other selected element: the
            # highlight colour, and heavier, so it reads as picked.
            selected = axis == selected_axis
            axes.addChild(
                _line_set(
                    [tuple(start), tuple(end)],
                    [(0, 1)],
                    highlight if selected else colour,
                    4.0 if selected else 2.0,
                )
            )
        if endless:
            separator.addChild(axes)
        # The origin dot stays outside the skip group: it is small, and it is a
        # reference the sketch may be built on, so a fit should keep it in view.
        # Three pixels bigger than a sketch point, so it still reads as the
        # reference the geometry is built on.
        separator.addChild(
            _point_set([origin], colours[3], DEFAULT_POINT_PIXELS + 3.0)
        )
        self.axis_root.addChild(separator)

    def set_axis_reach(self, reach, view=None):
        """Redraw the origin triad for a new camera zoom or direction.

        The axes of the open sketch follow the view, so this runs on every
        camera move; it touches only the three lines and the origin dot, never
        the plane grid.
        """
        reach = max(0.0, float(reach))
        view = _unit(view)
        if self._axis_state is None:
            self.axis_reach = reach
            self._axis_view = view
            return
        if (
            abs(reach - self.axis_reach) <= max(1e-9, 0.002 * max(reach, 1.0))
            and view == self._axis_view
        ):
            return
        self.axis_reach = reach
        self._axis_view = view
        state = list(self._axis_state)
        state[4] = view
        self._axis_state = tuple(state)
        self._build_axes()
        self._axis_signature = (self._axis_state, round(reach, 6))

    def _build_geometry(
        self,
        points,
        segments,
        line_width,
        point_size,
        palette,
        trailing=None,
        arcs=(),
        construction_points=(),
        construction_segments=(),
        construction_arcs=(),
        circles=(),
        construction_circles=(),
        point_count=None,
        editing=True,
    ):
        self.geometry_root.removeAllChildren()
        vectors = [tuple(float(c) for c in point) for point in points]
        segment_flags = _flags(construction_segments, len(segments))
        arc_flags = _flags(construction_arcs, len(arcs or ()))
        circle_flags = _flags(construction_circles, len(circles or ()))

        # Segments are drawn as they are; an arc is sampled along its true
        # circle, so the line set only exists in the view - the sketch's shape
        # carries the real arc edge.  Construction geometry goes into its own
        # line set, so it can be dashed without dashing the profile.
        coordinates = list(vectors)
        pairs = []
        construction_pairs = []
        for index, (start, end) in enumerate(segments):
            if not (0 <= start < len(vectors) and 0 <= end < len(vectors)):
                continue
            if segment_flags[index] and not editing:
                continue  # scaffolding is not drawn with the panel closed
            target = construction_pairs if segment_flags[index] else pairs
            target.append((start, end))
        for index, (start, middle, end) in enumerate(arcs or ()):
            if not all(0 <= ref < len(vectors) for ref in (start, middle, end)):
                continue
            if arc_flags[index] and not editing:
                continue  # nor its sampled curve, which would go unused
            curve = geometry.arc_polyline(
                vectors[start], vectors[middle], vectors[end]
            )
            if not curve or len(curve) < 2:
                continue
            base = len(coordinates)
            coordinates.extend(curve)
            target = construction_pairs if arc_flags[index] else pairs
            target.extend(
                (base + step, base + step + 1) for step in range(len(curve) - 1)
            )
        for index, entry in enumerate(circles or ()):
            if circle_flags[index] and not editing:
                continue  # scaffolding again
            centre, normal, radius = entry
            curve = geometry.circle_polyline(centre, normal, radius)
            if not curve or len(curve) < 2:
                continue
            base = len(coordinates)
            coordinates.extend(curve)
            target = construction_pairs if circle_flags[index] else pairs
            target.extend(
                (base + step, base + step + 1) for step in range(len(curve) - 1)
            )
        if pairs:
            self.geometry_root.addChild(
                _line_set(coordinates, pairs, palette["line"], line_width)
            )
        if construction_pairs:
            # Dashed as well as blue: scaffolding has to read as scaffolding
            # from any angle, where a colour alone can blend with a plane.
            self.geometry_root.addChild(
                _line_set(
                    coordinates,
                    construction_pairs,
                    CONSTRUCTION_COLOR,
                    line_width,
                    dashed=True,
                )
            )
        if trailing is not None:
            # One pair for the straight rubber band of the line tools, several
            # when a curve is previewed as a polyline, like the arc being drawn.
            links = [trailing]
            if trailing and isinstance(trailing[0], (tuple, list)):
                links = list(trailing)
            live = [
                pair
                for pair in links
                if 0 <= pair[0] < len(vectors) and 0 <= pair[1] < len(vectors)
            ]
            if live:
                self.geometry_root.addChild(
                    _line_set(vectors, live, palette["highlight"], line_width + 1.0)
                )
        # A preview's curve samples are appended after the sketch's points, so
        # only the first ``point_count`` entries are points that get a marker.
        visible = len(vectors)
        if point_count is not None:
            visible = max(0, min(int(point_count), len(vectors)))
        if visible:
            point_flags = _flags(construction_points, visible)
            ordinary = [
                vector
                for index, vector in enumerate(vectors[:visible])
                if not point_flags[index]
            ]
            scaffolding = [
                vector for index, vector in enumerate(vectors[:visible]) if point_flags[index]
            ]
            if ordinary:
                self.geometry_root.addChild(
                    _point_set(ordinary, palette["point"], point_size)
                )
            if scaffolding and editing:
                self.geometry_root.addChild(
                    _point_set(scaffolding, CONSTRUCTION_COLOR, point_size)
                )

    def _build_highlight(
        self,
        points,
        segments,
        selected_points,
        selected_segments,
        line_width,
        point_size,
        palette,
        origin=None,
        selected_origin=False,
        arcs=(),
        selected_arcs=(),
        circles=(),
        selected_circles=(),
    ):
        self.highlight_root.removeAllChildren()
        vectors = [tuple(float(c) for c in point) for point in points]

        # The sketch origin is selectable, so it highlights like a point.
        if selected_origin and origin is not None:
            self.highlight_root.addChild(
                _point_set(
                    [tuple(float(c) for c in origin)],
                    palette["highlight"],
                    point_size + 7.0,
                )
            )

        selected_points = [
            index for index in selected_points if 0 <= index < len(vectors)
        ]
        if selected_points:
            self.highlight_root.addChild(
                _point_set(
                    [vectors[index] for index in selected_points],
                    palette["highlight"],
                    point_size + 4.0,
                )
            )

        pairs = []
        for index in selected_segments:
            if 0 <= index < len(segments):
                start, end = segments[index]
                if 0 <= start < len(vectors) and 0 <= end < len(vectors):
                    pairs.append((start, end))
        if pairs:
            self.highlight_root.addChild(
                _line_set(vectors, pairs, palette["highlight"], line_width + 2.0)
            )

        # A selected arc is drawn along its true curve, like the geometry above.
        arc_points = []
        arc_pairs = []
        for index in selected_arcs:
            if not 0 <= index < len(arcs):
                continue
            start, middle, end = arcs[index]
            if not all(0 <= ref < len(vectors) for ref in (start, middle, end)):
                continue
            curve = geometry.arc_polyline(
                vectors[start], vectors[middle], vectors[end]
            )
            if not curve:
                continue
            base = len(arc_points)
            arc_points.extend(curve)
            arc_pairs.extend(
                (base + step, base + step + 1) for step in range(len(curve) - 1)
            )
        if arc_pairs:
            self.highlight_root.addChild(
                _line_set(
                    arc_points, arc_pairs, palette["highlight"], line_width + 2.0
                )
            )

        # A selected circle is drawn along its true curve too.
        circle_points = []
        circle_pairs = []
        for index in selected_circles:
            if not 0 <= index < len(circles or ()):
                continue
            centre, normal, radius = circles[index]
            curve = geometry.circle_polyline(centre, normal, radius)
            if not curve:
                continue
            base = len(circle_points)
            circle_points.extend(curve)
            circle_pairs.extend(
                (base + step, base + step + 1) for step in range(len(curve) - 1)
            )
        if circle_pairs:
            self.highlight_root.addChild(
                _line_set(
                    circle_points, circle_pairs, palette["highlight"], line_width + 2.0
                )
            )

    def set_snap(self, snap):
        """Rebuild only the snap marker layer.

        The ring is sized in pixels, so it has to follow the camera: on a zoom
        the view provider can call this instead of rebuilding the whole scene.
        """
        self._build_snap_marker(snap)

    def _build_snap_marker(self, snap):
        """A ring and a centre dot where the active snap will put the point.

        The ring faces the viewer, so it reads as a circle from any direction,
        and it is the size the view asked for rather than the size of the
        sketch: a marker is a pointer, and has to stay legible when the sketch
        is zoomed out as well as in.
        """
        self.snap_root.removeAllChildren()
        if snap is None:
            return
        centre, radius, facing = snap
        centre = tuple(float(c) for c in centre)
        radius = float(radius)
        facing = geometry.unit(tuple(float(c) for c in facing))
        across = _perpendicular(facing)
        up = geometry.cross(facing, across)

        steps = 24
        ring = [
            tuple(
                centre[axis]
                + radius
                * (
                    math.cos(2.0 * math.pi * step / steps) * across[axis]
                    + math.sin(2.0 * math.pi * step / steps) * up[axis]
                )
                for axis in range(3)
            )
            for step in range(steps)
        ]
        self.snap_root.addChild(
            _line_set(
                ring,
                [(step, (step + 1) % steps) for step in range(steps)],
                SNAP_RING_COLOR,
                SNAP_WIDTH,
            )
        )
        self.snap_root.addChild(_point_set([centre], SNAP_DOT_COLOR, 4.0))
