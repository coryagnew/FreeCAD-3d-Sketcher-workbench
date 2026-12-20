"""Small geometry helpers that do not need FreeCAD or Qt.

Everything works on plain ``(x, y, z)`` tuples or anything indexable with three
items, so the modules stay testable from a terminal.
"""

from __future__ import annotations

import math


def add(a, b):
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def scale(a, factor):
    return (a[0] * factor, a[1] * factor, a[2] * factor)


def dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def cross(a, b):
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def length(a):
    return math.sqrt(dot(a, a))


def unit(a):
    size = length(a)
    if size < 1e-12:
        return (0.0, 0.0, 0.0)
    return scale(a, 1.0 / size)


def rotate(vector, axis, angle):
    """*vector* turned about *axis* by *angle* radians (Rodrigues' formula)."""
    axis = unit(axis)
    if length(axis) < 1e-12:
        return tuple(vector)
    cosine = math.cos(angle)
    sine = math.sin(angle)
    return add(
        add(scale(vector, cosine), scale(cross(axis, vector), sine)),
        scale(axis, dot(axis, vector) * (1.0 - cosine)),
    )


def angle_between(direction_a, direction_b):
    """The angle between two vectors in radians, in ``[0, pi]``.

    ``atan2`` of the cross and dot products stays accurate near 0 and pi, where
    ``acos`` of the normalised dot product loses precision.
    """
    return math.atan2(length(cross(direction_a, direction_b)), dot(direction_a, direction_b))


def axis_view_direction(axis, view, minimum=0.02):
    """The part of *axis* across *view*, unit length, or ``None``.

    This is the line an origin axis is drawn along while the sketch is open: the
    axis direction with its run along the view taken out.  An axis that points
    at the camera has no line on screen; *minimum* says how small counts as
    none.  Both the drawing and the picking ask here, so they cannot drift.
    """
    direction = unit(axis)
    facing = unit(view)
    if length(direction) < 1e-12 or length(facing) < 1e-12:
        return None
    along = dot(direction, facing)
    across = sub(direction, scale(facing, along))
    span = length(across)
    if span < minimum:
        return None
    return scale(across, 1.0 / span)


def corner_angle(points, first, second):
    """The angle at the corner two segments share, in degrees.

    *points* are the sketch points and *first*/*second* the two segments, as
    ``(start, end)`` point index pairs.  Returns ``(degrees, corner, other_a,
    other_b)``, or ``None`` when the two segments do not meet at exactly one
    point or one of them has no length.
    """
    shared = set(first) & set(second)
    if len(shared) != 1:
        return None
    corner = shared.pop()
    other_a = first[0] if first[1] == corner else first[1]
    other_b = second[0] if second[1] == corner else second[1]
    away_a = sub(points[other_a], points[corner])
    away_b = sub(points[other_b], points[corner])
    if length(away_a) < 1e-12 or length(away_b) < 1e-12:
        return None
    return math.degrees(angle_between(away_a, away_b)), corner, other_a, other_b


def plane_basis(normal):
    """Two unit vectors spanning the plane with the given *normal*."""
    normal = unit(normal)
    helper = (1.0, 0.0, 0.0)
    if abs(dot(normal, helper)) > 0.9:
        helper = (0.0, 1.0, 0.0)
    u = unit(cross(helper, normal))
    v = unit(cross(normal, u))
    return u, v


def plane_corners(origin, normal, size):
    """The four corners of the (square) sketch plane, counter-clockwise."""
    u, v = plane_basis(normal)
    half = float(size) * 0.5
    return [
        add(origin, add(scale(u, -half), scale(v, -half))),
        add(origin, add(scale(u, half), scale(v, -half))),
        add(origin, add(scale(u, half), scale(v, half))),
        add(origin, add(scale(u, -half), scale(v, half))),
    ]


def project_on_plane(point, origin, normal):
    """Drop *point* onto the plane perpendicular to *normal* through *origin*."""
    normal = unit(normal)
    distance = dot(sub(point, origin), normal)
    return sub(point, scale(normal, distance))


def ray_plane_intersection(ray_origin, ray_direction, plane_origin, plane_normal):
    """Where a ray hits a plane, or ``None`` when they are parallel.

    ``ray_direction`` does not have to be normalised.
    """
    normal = unit(plane_normal)
    denominator = dot(normal, ray_direction)
    if abs(denominator) < 1e-9:
        return None
    parameter = dot(normal, sub(plane_origin, ray_origin)) / denominator
    return add(ray_origin, scale(ray_direction, parameter))


def ray_line_closest(ray_origin, ray_direction, point, direction):
    """The point of the line through *point* along *direction* nearest the ray.

    The cursor is a ray and a global axis is a line: where they come closest is
    where the cursor points along that axis.  ``None`` when the two are (nearly)
    parallel - an axis pointing straight at the camera has no single point on
    it nearest to the cursor.
    """
    axis = unit(direction)
    ray = unit(ray_direction)
    offset = sub(ray_origin, point)
    parallel = dot(ray, axis)
    denominator = 1.0 - parallel * parallel
    if abs(denominator) < 1e-9:
        return None
    along = (dot(axis, offset) - parallel * dot(ray, offset)) / denominator
    return add(point, scale(axis, along))


def point_segment_distance_2d(point, start, end):
    """Distance from *point* to the 2D segment *start*-*end* (all ``(x, y)``)."""
    px, py = point
    ax, ay = start
    bx, by = end
    dx, dy = bx - ax, by - ay
    denominator = dx * dx + dy * dy
    if denominator < 1e-12:
        return math.hypot(px - ax, py - ay)
    t = ((px - ax) * dx + (py - ay) * dy) / denominator
    t = max(0.0, min(1.0, t))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def point_in_rect(point, rect, tolerance=1e-9):
    """Whether the 2D *point* lies in the closed rectangle *rect*.

    *rect* is ``(x_min, y_min, x_max, y_max)``.  The boundary counts as inside,
    with a small *tolerance* for floating point rounding.
    """
    left, top, right, bottom = (float(value) for value in rect)
    x, y = float(point[0]), float(point[1])
    return (
        left - tolerance <= x <= right + tolerance
        and top - tolerance <= y <= bottom + tolerance
    )


def segment_touches_rect(start, end, rect, tolerance=1e-9):
    """Whether the 2D segment *start*-*end* enters or touches *rect*.

    The rectangle is closed and grown by *tolerance*.  A segment that crosses
    it, ends inside it or only touches a corner or an edge counts as touching.
    Liang-Barsky clipping gives the answer in one pass.
    """
    left, top, right, bottom = (float(value) for value in rect)
    left -= tolerance
    top -= tolerance
    right += tolerance
    bottom += tolerance
    x0, y0 = float(start[0]), float(start[1])
    x1, y1 = float(end[0]), float(end[1])
    dx = x1 - x0
    dy = y1 - y0
    near, far = 0.0, 1.0
    for step, distance in (
        (-dx, x0 - left),
        (dx, right - x0),
        (-dy, y0 - top),
        (dy, bottom - y0),
    ):
        if abs(step) <= 1e-15:
            if distance < 0.0:
                return False
            continue
        ratio = distance / step
        if step < 0.0:
            if ratio > far:
                return False
            if ratio > near:
                near = ratio
        else:
            if ratio < near:
                return False
            if ratio < far:
                far = ratio
    return near <= far


def polyline_contained_in_rect(points, rect, tolerance=1e-9):
    """Whether every 2D point of *points* lies in *rect*.

    An empty list, or a point that was not projected (``None``), is not
    contained.
    """
    points = list(points)
    if not points:
        return False
    return all(
        point is not None and point_in_rect(point, rect, tolerance)
        for point in points
    )


def polyline_touches_rect(points, rect, tolerance=1e-9):
    """Whether a 2D polyline lies in, crosses or touches *rect*.

    A point that was not projected (``None``) skips its own links, as the
    nearest-polyline picking does.
    """
    points = list(points)
    if any(
        point is not None and point_in_rect(point, rect, tolerance)
        for point in points
    ):
        return True
    for first, second in zip(points, points[1:]):
        if first is None or second is None:
            continue
        if segment_touches_rect(first, second, rect, tolerance):
            return True
    return False


def nearest_polyline(position, polylines, tolerance):
    """The index of the polyline nearest a 2D *position*, or ``None``.

    *polylines* is a list of ``(index, screen points)``; the distance is the
    distance to the segments that are drawn, so a click on a shared vertex
    counts for both segments that meet there.  A point that could not be
    projected is ``None`` and simply skips its segments.  The nearest wins, and
    nothing farther than *tolerance* is a hit.
    """
    best = None
    best_distance = tolerance
    for index, screen in polylines:
        for first, second in zip(screen, screen[1:]):
            if first is None or second is None:
                continue
            distance = point_segment_distance_2d(position, first, second)
            if distance <= best_distance:
                best, best_distance = index, distance
    return best


def circle_through(first, middle, last):
    """Centre and radius of the circle through three points, or ``None``.

    ``None`` means the three points lie on one line, so there is no circle
    through them.
    """
    a = sub(middle, first)
    b = sub(last, first)
    across = cross(a, b)
    area = length(across)
    if area < 1e-12:
        return None
    # The circumcentre of the triangle, in the plane the three points span.
    offset = add(scale(cross(b, across), dot(a, a)), scale(cross(across, a), dot(b, b)))
    centre = add(first, scale(offset, 1.0 / (2.0 * area * area)))
    return centre, length(sub(first, centre))


def arc_normal(first, middle, last):
    """Unit normal of the plane three points span, or ``None`` in a line.

    The normal faces the way the arc was drawn, so the side of the plane is
    kept: an arc drawn the other way through the same points has the opposite
    normal, and an angle to an axis reads that side.
    """
    across = sub(middle, first)
    along = sub(last, first)
    normal = cross(across, along)
    area = length(normal)
    size = length(across) * length(along)
    if area <= 1e-12 * max(1.0, size):
        return None
    return scale(normal, 1.0 / area)


def arc_points(first, middle, last, step_angle=math.pi / 90.0):
    """Points along the arc that runs from *first* to *last* through *middle*.

    ``None`` means the three points lie on one line, so there is no arc.  The
    samples share the circle through the three points, and ``step_angle`` is the
    largest angle between two of them, so the result reads as a smooth curve: a
    quarter circle gets 45 steps with the default 2°.
    """
    circle = circle_through(first, middle, last)
    if circle is None:
        return None
    centre, radius = circle
    if radius < 1e-12:  # pragma: no cover - three points on one spot
        return None
    normal = unit(cross(sub(middle, first), sub(last, first)))
    start = unit(sub(first, centre))
    across = unit(cross(normal, start))

    def turn(point):
        offset = sub(point, centre)
        return math.atan2(dot(offset, across), dot(offset, start))

    sweep = math.remainder(turn(last), 2.0 * math.pi)
    middle_at = math.remainder(turn(middle), 2.0 * math.pi)
    # Take the way round the circle that passes the middle point.
    if sweep > 0.0:
        if not 0.0 < middle_at < sweep:
            sweep -= 2.0 * math.pi
    elif not sweep < middle_at < 0.0:
        sweep += 2.0 * math.pi
    steps = max(2, int(math.ceil(abs(sweep) / step_angle)))
    points = []
    for step in range(steps + 1):
        phi = sweep * step / steps
        points.append(
            add(
                centre,
                add(
                    scale(start, radius * math.cos(phi)),
                    scale(across, radius * math.sin(phi)),
                ),
            )
        )
    return points


def arc_polyline(first, middle, last, step_angle=math.pi / 90.0):
    """A smooth polyline along the arc through three points, or ``None``.

    Three collinear points fall back to the points themselves: that is the
    straight edge the arc collapses to, so drawing and picking stay in step with
    the shape.  ``None`` means there is no arc at all, when the first and last
    point are the same.
    """
    samples = arc_points(first, middle, last, step_angle)
    if samples is not None:
        return samples
    if length(sub(first, last)) < 1e-12:
        return None
    return [tuple(float(c) for c in point) for point in (first, middle, last)]


def circle_radius(centre, rim, normal):
    """The radius a circle through *rim* around *centre* has in that plane.

    Only the part of the offset that lies in the plane counts, so a rim point
    dragged off the plane still sizes the circle by what is visible of it.
    """
    offset = sub(rim, centre)
    across = sub(offset, scale(normal, dot(offset, normal)))
    return length(across)


def circle_normal(centre, rim, view):
    """The normal of a circle through *centre* and *rim* that faces the camera.

    *view* is the direction the camera looks along, as the sketch's view
    reports it.  Two points leave the circle's plane free, and the view decides
    the rest: the normal is the look direction turned round, with its part along
    the radius taken out, so the circle runs through the rim point and its plane
    is as square to the view as that allows.  A rim placed across the screen
    gives exactly the direction the camera faces, which is the circle that faces
    the camera; a rim snapped onto a point off the screen plane tilts the plane
    just enough to keep it there.

    ``None`` when the two points meet, or the rim lies straight along the view
    from the centre: every circle through those points would be seen edge-on,
    so there is no radius to draw.
    """
    offset = sub(rim, centre)
    if length(offset) < 1e-12:
        return None
    facing = tuple(float(c) for c in view)
    if length(facing) < 1e-12:
        facing = (0.0, 0.0, -1.0)
    direction = unit(offset)
    # The look direction with its part along the radius taken out, turned round
    # so the normal points out of the screen: the radius then lies in the plane,
    # and nothing else is left to choose.
    normal = scale(
        sub(facing, scale(direction, dot(facing, direction))), -1.0
    )
    if length(normal) < 1e-6:
        return None
    return unit(normal)


def ellipse_axes(u, v):
    """Principal axes of the ellipse with conjugate radii *u* and *v*.

    The ellipse is ``centre + u * cos(t) + v * sin(t)``.  Its two semi-axes
    are orthogonal, with lengths the singular values of the matrix of *u* and
    *v*; the major one is returned first.  ``None`` means *u* and *v* leave
    no area, so there is no ellipse.
    """
    a = dot(u, u)
    b = dot(u, v)
    d = dot(v, v)
    trace = a + d
    determinant = a * d - b * b
    if a <= 1e-18 or d <= 1e-18 or determinant <= 1e-18 * max(1.0, trace * trace):
        return None
    diff = a - d
    disc = math.hypot(diff, 2.0 * b)
    major_sq = 0.5 * (trace + disc)
    minor_sq = max(0.0, 0.5 * (trace - disc))
    if major_sq <= 1e-18 or minor_sq <= 1e-18:
        return None
    if abs(b) > 1e-12 * max(1.0, trace):
        wx = b
        wy = major_sq - a
        size = math.hypot(wx, wy)
        if size < 1e-15:
            wx, wy = 1.0, 0.0
        else:
            wx, wy = wx / size, wy / size
    elif a >= d:
        wx, wy = 1.0, 0.0
    else:
        wx, wy = 0.0, 1.0
    # The second parameter-space axis is a quarter turn the same way, so the
    # two principal vectors keep the side of the original (u, v) plane.
    major = add(scale(u, wx), scale(v, wy))
    minor = add(scale(u, -wy), scale(v, wx))
    return {
        "major": major,
        "minor": minor,
        "major_radius": math.sqrt(major_sq),
        "minor_radius": math.sqrt(minor_sq),
        "angle": math.atan2(wy, wx),
    }


def ellipse_polyline(
    centre, u, v, start=0.0, end=2.0 * math.pi, step_angle=math.pi / 90.0
):
    """A smooth polyline along the ellipse ``centre + u cos t + v sin t``.

    The parameter runs from *start* to *end*; a full turn includes the last
    point, which meets the first one.  ``None`` means the two radii leave no
    ellipse.
    """
    if ellipse_axes(u, v) is None:
        return None
    span = float(end) - float(start)
    if abs(span) <= 1e-12:
        return None
    steps = max(8, int(math.ceil(abs(span) / step_angle)))
    centre = tuple(float(c) for c in centre)
    points = []
    for step in range(steps + 1):
        angle = float(start) + span * step / steps
        points.append(
            add(
                centre,
                add(
                    scale(u, math.cos(angle)),
                    scale(v, math.sin(angle)),
                ),
            )
        )
    return points


def circle_polyline(centre, normal, radius, step_angle=math.pi / 90.0):
    """A smooth closed polyline around the circle, or ``None`` for no radius.

    The last point is the first one again, so drawing a line through the whole
    list closes the loop; ``step_angle`` is the largest angle between two
    samples, exactly as for :func:`arc_polyline`.
    """
    radius = float(radius)
    if radius <= 1e-12:
        return None
    u, v = plane_basis(normal)
    centre = tuple(float(c) for c in centre)
    steps = max(8, int(math.ceil(2.0 * math.pi / step_angle)))
    points = []
    for step in range(steps + 1):
        phi = 2.0 * math.pi * step / steps
        points.append(
            add(
                centre,
                add(
                    scale(u, radius * math.cos(phi)),
                    scale(v, radius * math.sin(phi)),
                ),
            )
        )
    return points


def arc_across(view, first, last):
    """The direction an arc from *first* to *last* bulges across *view*.

    Perpendicular to the line between the two ends and to the view direction, so
    the bulge is fully visible in the current view; ``None`` when the ends meet,
    or the line between them points straight along the view and has no side to
    bulge to.
    """
    chord = sub(last, first)
    span = length(chord)
    if span < 1e-12:
        return None
    across = cross(unit(view), scale(chord, 1.0 / span))
    if length(across) < 1e-9:
        return None
    return unit(across)


def arc_bulge(first, last, view, point):
    """How far *point* bulges the chord from *first* to *last*, across *view*.

    ``None`` when the chord has no across direction - see `arc_across`.
    """
    across = arc_across(view, first, last)
    if across is None:
        return None
    return dot(sub(point, scale(add(first, last), 0.5)), across)


def arc_middle(first, last, view, distance):
    """The middle point of a symmetric arc from *first* to *last*.

    The point sits on the perpendicular bisector of the chord, in the plane of
    the view, *distance* from the chord's middle, so the arc bulges by exactly
    that much.  ``None`` when the chord has no across direction.
    """
    across = arc_across(view, first, last)
    if across is None:
        return None
    return add(scale(add(first, last), 0.5), scale(across, distance))


def grid_lines(
    origin,
    normal,
    spacing,
    size,
    skip_border=False,
    skip_axis=False,
):
    """Grid segments ``[(start, end), ...]`` lying in the sketch plane.

    ``skip_border`` leaves out lines at the edge of the square, where the
    plane's outline already lies: two lines at the same depth flicker.
    ``skip_axis`` leaves out the two centre lines, so the coloured world axes
    can draw there without a second line fighting them.
    """
    if spacing is None or spacing <= 0:
        return []
    u, v = plane_basis(normal)
    half = float(size) * 0.5
    steps = int(half / spacing)
    lines = []
    for step in range(-steps, steps + 1):
        offset = step * spacing
        if abs(offset) > half + 1e-9:
            continue
        if skip_border and abs(abs(offset) - half) <= 1e-9:
            continue
        if skip_axis and abs(offset) <= 1e-9:
            continue
        u_start = add(origin, add(scale(u, offset), scale(v, -half)))
        u_end = add(origin, add(scale(u, offset), scale(v, half)))
        v_start = add(origin, add(scale(u, -half), scale(v, offset)))
        v_end = add(origin, add(scale(u, half), scale(v, offset)))
        lines.append((u_start, u_end))
        lines.append((v_start, v_end))
    return lines
