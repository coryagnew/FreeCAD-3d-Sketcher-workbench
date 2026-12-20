# Sketch3D — an editable sketch in three dimensions for FreeCAD

**Maintainer:** Cory Agnew <CoryAgnew103@gmail.com>

**Repository:** <https://github.com/coryagnew/FreeCAD-3d-Sketcher-workbench>

FreeCAD's Sketcher is planar by design: a sketch lives on one 2D plane and its
constraints are 2D constraints. This addon adds a second, different thing: a
**3D sketch** whose points are free in space and whose constraints are solved in
three dimensions.

The sketch still looks and feels like a sketch — there is a visible plane with a
grid, an origin with its three axes, click-to-place points, connected segments
and constraint toolbars — but nothing is locked to that plane. Opening a sketch
points the camera straight down its plane, so it starts in that plane's top view;
after that the camera is yours, and the navigation cube, the standard views and
every navigation style keep working while you draw, which is what makes drawing
in 3D bearable.

It is a sibling of the **Plane Normal Constraint** addon (the momentary
`Shift+Z` constraint for Draft): the same idea of working in real 3D, taken one
step further. Both addons can be installed at the same time.

## Install

Copy (or link) this folder into the `Mod` directory of the FreeCAD version you
run, then restart FreeCAD. To find the exact path for your version, run
`FreeCAD.getUserAppDataDir()` in FreeCAD's Python console and use its `Mod`
folder. Current releases use a versioned folder named `v<MAJOR>-<MINOR>`:

| OS | Path |
| --- | --- |
| Windows | `%APPDATA%\FreeCAD\Mod\` (1.0), `%APPDATA%\FreeCAD\v1-1\Mod\` (1.1), `%APPDATA%\FreeCAD\v1-2\Mod\` (1.2), `%APPDATA%\FreeCAD\v26-3\Mod\` (26.3) |
| Linux | `~/.local/share/FreeCAD/Mod/` (1.0), `~/.local/share/FreeCAD/v1-1/Mod/` (1.1), `~/.local/share/FreeCAD/v1-2/Mod/` (1.2), `~/.local/share/FreeCAD/v26-3/Mod/` (26.3) |
| macOS | `~/Library/Application Support/FreeCAD/Mod/` (1.0), `.../FreeCAD/v1-1/Mod/` (1.1), `.../FreeCAD/v1-2/Mod/` (1.2), `.../FreeCAD/v26-3/Mod/` (26.3) |

The folder must be named `Sketch3D` and contain `package.xml`:

```
…\Mod\Sketch3D\package.xml
```

While developing, link the folder instead of copying it, so edits are picked up
on the next FreeCAD start (change `v26-3` to the folder for your version):

```bat
mklink /J "%APPDATA%\FreeCAD\v26-3\Mod\Sketch3D" "C:\path\to\Sketch3D"
```

```bash
ln -s /path/to/Sketch3D ~/.local/share/FreeCAD/v26-3/Mod/Sketch3D   # Linux, macOS
```

Requires FreeCAD 1.0 or newer (both PySide6 and PySide2 are supported) and
numpy, which FreeCAD already ships. Tested with FreeCAD 1.2 (OpenCASCADE
7.8.1) and FreeCAD 26.3 (OpenCASCADE 8.0.2).

## Use

1. Switch to the **3D Sketch** workbench (or use the **Create 3D sketch**
   toolbar button from any workbench, once the addon is loaded).
2. Optional: select a planar face first. The sketch plane is then taken from
   that face; otherwise it is the global XY plane.
3. The task panel opens with the sketch plane, a see-through grid and the three
   origin axes, which run across the view the way the 2D sketcher's do. Rotate
   freely — the navigation cube works as usual. The geometry buttons are on the
   **3D Sketch geometry** toolbar: **Polyline**, **Line**, **Arc 3P**,
   **Centre Arc**, **Circle**, **Circle 3P**, **Point**, **Construction**,
   **Group**, **Ungroup**, **Scale**, **3D Trimex**, **3D Knot**, **Helix/Spiral**,
   **Import external geometry**, **Create silhouette**, **Fillet** and
   **Chamfer**.
   They are active while the sketch panel is open. The creation, Construction,
   Fillet and Chamfer icons are the 2D Sketcher's, with red point accents; the
   Group, Ungroup, Scale, 3D Trimex, 3D Knot, Helix/Spiral, Import external
   geometry and Create silhouette icons are the addon's own. The creation,
   3D Trimex, 3D Knot, Import and Create silhouette icons carry the same red,
   green and blue three-arrow 3D axes badge. Press a creation button to start its tool; the
   button stays pressed while the tool runs. Press it again, press `Escape`, or
   right-click in the view to end the tool. **Fillet** and **Chamfer** work on
   a selection of two segments, or stay pressed while you click the first
   segment and then the second, as in the 2D sketcher; see [Fillet](#fillet)
   and [Chamfer](#chamfer). **Import external geometry** imports a selected
   edge, face outline or vertex, or waits for picks in the 3D view; see
   [Import external geometry](#import-external-geometry). **Create silhouette**
   projects selected solids or faces along the current view into one or more
   flat 2D outlines with holes, with a choice to keep or remove each silhouette
   and hole before it is finalized; see [Create silhouette](#create-silhouette).
   **Construction** is a toggle: with
   a selection it turns the selected geometry into construction or back; with
   nothing selected it stays pressed as the drawing mode. **Group** and
   **Ungroup** create and delete rigid-group boundaries, and **Scale** scales
   the selected geometry (one element, several elements or a box selection)
   with a live preview; see [Scale selected geometry](#scale-selected-geometry).
   **3D Trimex** extends or trims a selected line, arc or B-spline from its
   selected end point; see [3D Trimex](#3d-trimex). **3D Knot** creates a
   closed or open knot B-spline in free space; see [3D Knot](#3d-knot). **Circle: Fix plane**
   and **Fillet/Chamfer: keep corner** sit together in one row of the task panel.
   At the top of the panel, **Instructions** folds the info text for the active
   tool away or opens it again. It starts open the first time, and it stays
   the way you left it in later panels and after a restart. The **Elements**
   box lists every point, line, arc, circle, ellipse and helix or spiral in
   the sketch, with construction geometry and group membership marked. Click a row to select that element;
   Ctrl+click or Shift+click selects more than one, and picks in the 3D view
   mark their rows too.

   The constraint buttons are on two more toolbars, **3D Sketch point
   constraints** and **3D Sketch line constraints**, active while the sketch
   panel is open. Their icons follow the 2D Sketcher's constraint-icon style,
   with green points and the same red, green and blue three-arrow badge: the
   point constraints use a red accent and the line constraints a blue one, so
   the two toolbars and the element creation icons stay easy to tell apart.
4. **Polyline**: click point after point; each click adds a segment continuing
   from the previous point, so a whole chain is one running tool. While the
   next segment is unplaced it is drawn live from the last point to the cursor
   and follows the mouse, as the 2D sketcher's rubber band does. The first
   point lands on the sketch plane; each later point lands on the plane through
   the last one that faces the view, so a chain can leave the sketch plane when
   the view is tilted. A plane snap pins every point to that world plane
   instead. Hold `Shift+X`, `Shift+Y` or `Shift+Z` to draw the next segment
   parallel to that global axis, or `Shift+P` to draw it at right angles to the
   working plane (see the drag notes below: the rules are the same). The middle
   button still orbits the view in the middle of a chain, and
   the chain goes on after the orbit. `Escape`, a right click, or clicking the
   button again ends it — the same ways out as in the 2D sketcher. The right click that ends the
   chain does not also open FreeCAD's context menu. `Escape` is caught wherever
   the focus is, so it ends the tool even when the 3D view does not see the key
   itself.
5. **Line**: click two points for one segment. The second point lands across
   the view from the first, as in a polyline, so a tilted view can make a line
   leave the sketch plane. The tool stays active and the next click starts a
   new segment, so a series of separate lines is quick.
6. **Arc 3P**: three clicks make a three-point arc: one end, the other end,
   then the point that bulges it. That third point is pulled onto the
   perpendicular from the line between the ends, in the plane of the view, as
   far from the line as the cursor is, so the arc always bulges the way you see
   it; a point or plane snap puts it exactly where the snap says instead. A
   click on the line, or within a few pixels of it, is refused and the status
   line says so: an arc that flat would only look like a straight line. The arc
   is real geometry - selectable, constrainable, lockable, deletable - and the
   tool stays active for the next one. With two points selected, pressing
   **Arc 3P** takes them as the ends, so only the click that bulges the arc is
   left.

   **Centre Arc** starts from the centre: click the centre, then the first rim
   point, then the second rim point. The centre and the first rim give the
   radius. The second click sets only the other end's direction from the
   centre: an empty click is pulled onto the same circle, so its distance from
   the centre does not matter. A click on an existing point must be on that
   circle, because the point is used as it is. The three points fix the plane,
   so the arc can lie in any plane in space, and it takes the shorter way
   round. The centre is a reference click: it is not added as a point, and the
   arc keeps its three points - the two rims and the middle point it computes.
   To make an arc longer than a half circle, use **Arc 3P**. The tool stays
   active for the next one; `Escape` or a right click ends it.
7. **Circle**: click the centre, then a rim point. With **Circle: Fix plane**
   off, those two clicks make a circle in space. The circle's plane is the one
   that faces the camera while still running through the rim point, so the
   second click is aimed across the view and the circle faces you; a point or
   plane snap puts the radius point exactly where the snap says instead, and the
   plane tilts just enough to keep it there. The radius is the distance to the
   rim point, so dragging that point resizes the circle, and the centre is
   placed like any other point. The finished circle keeps a third control
   point, a quarter turn round the rim from its rim point: with the centre and
   the rim point it shows the plane the circle lies in.

   **Circle: Fix plane** is off by default. Tick it to fix the circle's plane instead:
   click the centre, then a point on the rim, then a third point that fixes the
   plane. The rim point is aimed across the view, or placed at a point or plane
   snap. The third point is placed on the sketch plane, or at a snap, and must
   be off the line between the centre and the rim. The centre and rim give the
   radius; the third point only fixes the plane and is not added. Turning the
   box while a circle is half drawn starts that circle again. The finished
   circle keeps a control point of its own, a quarter turn round the rim, so
   its plane can be read in space. The tool stays active for the next one;
   `Escape` or a right click ends it.

   **Circle 3P** makes the circle through three points on its rim. The
   **Circle: Fix plane** box does not apply to it; its three points always fix
   the plane. Three points
   fix a circle in space without asking the view which way it faces: the plane
   is the one the three points span. The second and third points are placed
   across the view while you aim, or exactly where a point or plane snap says;
   from a side or front view, where the sketch plane is edge-on, the points land
   on the plane through the sketch origin that faces the camera. The centre is
   added as a point, and the first rim point stays the circle's rim, so dragging
   them still moves and resizes the circle. The other two rim points are held on
   the circle by two OnCircle constraints, so they follow it when it is dragged
   or given a new radius, and dragging the circle takes all three picked points
   with it. The two OnCircle rows appear in the constraint list and can be
   removed like any other constraint; select the point and the circle and press
   **Coincident** to put one back. A circle drawn before version 0.12.5 has no
   such rows: bind each extra rim point once the same way, or draw the circle
   again. The tool stays active for the next one; `Escape` or a right click ends
   it.

8. **Point**: click somewhere on the plane.

   Every click that lands near an existing point reuses it instead of creating a
   duplicate, so chained and closed shapes snap together.

   Ending a drawing tool before its element is finished removes the points it
   placed and did not use. A point that the tool reused stays, and so does a
   point of a finished element or one the user constrained. Line and Polyline
   hand the chain on to each other; any other tool starts a new element.
9. **Click a point, a segment, an arc or a circle** to select it.
   `Ctrl+click` adds to the selection (that is how two-point and two-segment
   constraints get their members). With the sketch panel closed, a click in the
   3D view uses the same rule: it replaces the selection, `Ctrl+click` adds, and
   a click on empty space clears the selection. With `SingleWire` on, a plain
   click selects the whole wire path instead of one edge (see below).
   `Ctrl+click` still picks one element at a time, so a line and its endpoint
   can be selected together.

   With no drawing tool active, double-click a segment or arc to select its
   chain: the clicked element and every segment or arc joined to it end to end.
   Elements join when they share an end point, or when a Coincident joins their
   end points. An open chain and a closed loop are both selected; the chain
   replaces the selection, so no points, circles or other elements stay
   selected. If the connected geometry has a fork (a joint where three or more
   element ends meet), the chain stops at the fork and keeps to the clicked
   element's own branch; the other branches are not selected. Double-clicking a
   grouped element still selects its whole group. The same chain selection works
   when a segment or arc row is double-clicked in the element list.

   **Drag a box on empty space** to select elements, as in the 2D sketcher.
   Drag from top left to bottom right to select every point, segment, arc and
   circle fully contained in the box. Drag from bottom right to top left to
   select everything contained in the box and everything touching or crossing
   it. A point used by a segment, arc or circle belongs to that element and is
   not selected as a separate point by a box; click a point directly to select
   it alone. Only loose points are selected as points by a box. The box is blue
   while it selects contained elements only, and green and dashed while it also
   selects touching ones. `Ctrl+drag` on empty space adds the box's elements to
   the selection, and `Escape` during a drag cancels the box. The sketch origin
   and the axes are not elements and are not picked by a box.
10. **Drag a point** to move it. The point moves in the plane of the *current
   view*, so:

   - in a top view it slides in X and Y and keeps its Z;
   - in a front or side view it slides in Z;
   - in a rotated view it moves in that screen plane, which is usually the most
     natural way to nudge something in 3D.

   The sketch updates **live** while you drag, like dragging in the 2D sketcher:
   the point follows the cursor, the segments attached to it bend with it, the
   constraints are re-solved before each repaint (at a rate that keeps the
   cursor responsive), the XYZ fields follow, and the 3D view is repainted as
   each solve lands. The view never shows a position the solver has rejected,
   so a dragged point held back by a constraint never jumps to the cursor and
   back.

   **Dragging a segment** moves it in place in the same way: pressing away from
   every point but on a line grabs that line and both of its ends follow the
   cursor, so the segment translates rigidly instead of stretching. A point
   always wins over a segment under the cursor, so you can still move one end.
   **Dragging an arc** works the same way: pressing on its curve grabs the arc
   and moves the three points it runs through together, so it keeps its shape.

   **Dragging a circle** works the same way: pressing its curve grabs the
   circle and moves its centre and rim point together, so it keeps its radius.

   **Dragging a selection** moves several elements as one. `Ctrl+click` or a
   box selects them, then press on any selected point, segment or arc and every
   selected element follows the cursor by the same offset: they keep their
   shapes and their spacing, and the selection stays selected, so the next drag
   takes it again. Pressing something that is *not* selected still picks just
   that element, and pressing empty space clears the selection and starts a
   selection box if the mouse moves; to move one element on its own while
   several are selected, click empty space (or `Ctrl+click` the others out of
   the selection) first. The sketch origin is a
   fixed reference: it can be part of the selection but it never moves with it.

   **`Shift+X`, `Shift+Y`, `Shift+Z`** hold the gesture to a global axis. With
   the keys down, a dragged point, segment or arc moves only along that axis,
   and a polyline's next point goes on the line through the last one that runs
   parallel to it: the cursor decides how far, the axis decides the direction.
   The axis is the *global* one, not an axis of the sketch plane, so `Shift+Z`
   on an XY sketch draws a segment straight up in Z and leaves the plane, which
   is exactly what a 3D sketch is for. While a key combination is held the axis
   wins over the snap modes (`Snap XY` no longer flattens the drag), except that
   a click right on an existing point *that already lies on the axis* still
   reuses that point. Let go of the keys and everything behaves as before; the
   status line says which axis is in force while it is.

   If a view looks straight down a global axis, that axis has nothing to follow
   on screen: a drag along it does not move, and a drawing click refuses to
   place a point, both saying so in the status line rather than quietly putting
   the geometry off the axis. Rotate the view a little, as with any drag.

   **`Shift+P`** asks for the other direction: the Line and Polyline tools put
   the next point on the line through the last one that is at right angles to
   the working plane, so the segment leaves the plane along the plane's normal.
   Hold `Shift` and `P` while you place the point, as with the axis keys, and
   let go to draw freely again. The keys beat the snap modes here too, and a
   view that looks straight along the normal — the top view of an XY sketch, for
   one — cannot show that line, so the click is refused and the status line says
   which way to rotate the view. Like the axis keys, this is a placing aid: the
   point is put on the line, and no constraint row is added, so a later drag can
   take it off again.

   A press that does not move is just a selection; `Escape` during a drag
   cancels it. A point, segment, arc or circle that the constraints hold
   completely in place, or a selection all of whose elements are held that way,
   still selects on a press, but it does not start a drag: the status line says
   it is fixed, and that removing a constraint frees it. A selection that also
   holds a movable element still drags: the fixed points stay where they are
   and the mobile ones follow the cursor. A circle counts as fixed when its
   centre and rim point are fixed, even if another point on its rim can still
   slide. Geometry that is only held back in part still drags, and the status
   line says how far the constraints held it back when you let go. A drag the
   sketch cannot solve leaves the geometry where it was, and the status line
   names the row that cannot hold.
   Each drag is a single undo step, except a drag that ends where it started,
   which changes nothing and leaves no step behind.
11. Apply a constraint from the **3D Sketch point constraints** or **3D Sketch
   line constraints** toolbar. The point constraints toolbar holds
   **Coincident**, **Distance/Length**, **Lock**, **Distance from sketch
   plane**, **Align X**, **Align Y**, **Align Z**, **Symmetric**, **Distance
   XY**, **Distance XZ** and **Distance YZ**. The line constraints toolbar
   holds the constraints on elements: **Parallel**, **Perpendicular**,
   **Angle**, **Equal**, **Tangent**, **Radius** and **Diameter**. Some
   buttons work on more than one kind of element: **Distance/Length** measures
   two points or one segment, **Coincident** also puts a point on a segment,
   arc or circle, and **Symmetric** accepts points or segments. **Fillet** and
   **Chamfer** are on the geometry toolbar; **Fillet/Chamfer: keep corner**
   stays in the task panel beside **Circle: Fix plane**. The
   sketch re-solves immediately and the status line reports the result. A row
   that cannot hold leaves the geometry where it was and names itself in the
   status line. With one segment or two points selected, press `D` to apply
   **Distance/Length** the way the 2D sketcher does, without moving the mouse
   to the toolbar.

   The **Auto remove redundants** box under the constraint list does what the
   2D sketcher's option of the same name does: a new constraint the sketch
   already holds is removed at once, and the status line says so. It is on by
   default, and it is saved with the sketch.
12. **Delete key**: select points, segments, arcs or circles and press
    `Delete` to remove them in one undo step, together with the constraints
    that referenced them. To delete one element, click it to select it first:
    the key acts on the selection, not on what is under the cursor. While a
    drawing tool is running, end it with `Escape` or a right click before you
    select. When a segment, arc or circle goes, the points that
    only it used go with it: a point stays when another element runs through
    it, or when a circle that stays still holds it on its rim. No other
    constraint keeps a leftover point: a `Lock`, a plane or axis pin, a
    coincidence or a dimension goes with the point. The constraints that still
    have something to hold are kept, and the ones that lost what they held go
    with the geometry. While the panel is open the key is the panel's, so
    FreeCAD's own Delete never takes the sketch object away from under it. The
    panel claims the Delete shortcut before FreeCAD sees it, and the view
    provider also refuses to delete the open sketch or its shape mirror from
    the tree view. Close the panel before you delete the sketch. A text box
    being edited - a coordinate field, FreeCAD's Python console, its report
    view - keeps its own Delete, and with the constraint list focused the
    status line points at **Remove selected constraint** instead.
13. **Construction**: select points, segments, arcs, circles, ellipses, helices
    or B-splines and press **Construction** on the **3D Sketch geometry** toolbar
    to turn them into scaffolding, drawn blue and dashed and left out of the
    sketch's shape — see [construction geometry](#construction-geometry).
14. **Import external geometry**: select an edge, a face or a vertex of
    another object and press **Import external geometry** on the **3D Sketch
    geometry** toolbar, or press it with nothing selected and click the edge,
    face or vertex in the 3D view. Imported geometry arrives locked at its
    current position with ordinary Lock constraints; press **Lock** on it to
    unlock it for moving and editing, and it still toggles between real and
    construction geometry with **Construction**. To move a copy, select it,
    press `Ctrl+C` and `Ctrl+V`, then drag the unconstrained copy. Whole solids
    and shells are refused — see
    [import external geometry](#import-external-geometry).
15. **Copy and paste**: select points, segments, arcs, circles, ellipses,
    B-splines, helices or spirals and press `Ctrl+C`, then `Ctrl+V` to paste
    an unconstrained copy in place. The copy keeps the construction state of
    the original but has no constraints or Lock rows, so copied locked geometry
    pastes free, and it is selected after pasting so it can be dragged at once.
    A copied helix or
    spiral brings its helper points, radial helper lines and mother path or
    centre; its parameter expressions are not copied. A whole rigid group in
    the selection pastes as a new rigid group with its own group id and
    centre, including a group that contains a helix or spiral; a partial group
    selection pastes ungrouped. A copied imported B-spline is a real B-spline
    with free control poles, and it can be grouped like any other B-spline.
    Copy and paste works while the sketch panel is open; text fields keep
    their own `Ctrl+C` and `Ctrl+V`.
16. **Group and Ungroup**: select two or more points, segments, arcs, circles,
    ellipses, helices or spirals — or a B-spline, including a copied imported
    B-spline — and press **Group** on the **3D Sketch geometry** toolbar. Each
    selected element and its control points join one rigid group; a helix or
    spiral also brings its helper points, radial helper lines and mother path
    or centre into the group. Their relative positions, sizes and shapes stay
    fixed, while the whole group remains free to move and turn in 3D until
    constraints hold it. Press **Ungroup** with any member of a group selected
    to delete that group boundary; every member becomes independent geometry
    again. Press **Scale** with any selection to scale it about an anchor
    point; a touched group scales whole. See
    [Scale selected geometry](#scale-selected-geometry).

A click places its point on the sketch plane when nothing else gives its depth:
the first point of a chain, a single point, or a point that no snap moves. The
next point of a **Line** or **Polyline** is placed across the view instead, on
the plane through the last point that faces the camera, so a tilted view lets
the chain leave the sketch plane and become a real 3D chain. An active plane
snap overrides both and puts the point on that world plane, exactly under the
cursor when the view can see the plane. The plane stays a drawing aid, not a
restriction. The third point of an
**Arc 3P**, the rims of a **Centre Arc** and the radius point of a **Circle**
are placed across the view too, so a view that does not look straight at the
plane puts them off the plane (see the arc and circle tools above). A circle's centre also falls back to the plane
through the sketch origin that faces the camera when the sketch plane is seen
edge-on, so the tool keeps working from a side view.

### Colours

New sketches draw their geometry in amber (`LineColor`, `PointColor` in the
**View** tab). White was the old default and it vanishes on a white 3D
background, while dark lines vanish on the usual dark one; amber reads on both.
The colour is a per-sketch view property, so it is saved with the document and
can be changed at any time without touching FreeCAD's preferences.

The points are ten pixels across (`PointSize`, also in the **View** tab). At
six pixels a dot and a line of the same amber were too alike to tell apart; at
ten a point reads at a glance and the cursor has more to aim at. A sketch saved
with the old six-pixel default is lifted to ten once; any other size it holds
is left alone.

Fixed profile geometry is green by default. A point the constraints hold
completely in place turns green, and so does an element whose defining points
are all fixed: a segment with both ends fixed, an arc with its three points
fixed, and a circle with its centre and rim point fixed. A partly fixed
element shows green only on its fixed points; the element itself keeps the
sketch colour until all of it is fixed. The green wins over
`LineColor`/`PointColor`, because the colour is the signal: free a point again
and the sketch re-solves and goes back to its own colour. When the last degree
of freedom goes, every point and element is fixed, so every profile point and
element is green, the way the 2D sketcher shows it, and the status line says
so. `DoF` and `FullyConstrained` in the **Data** tab carry the same state, as
the number of degrees of freedom left and whether there are none.

Grouped geometry is purple, with grouped construction geometry dashed purple
and a dashed purple bounding box and `Group N` label round each group. That
keeps grouped geometry visibly apart from ungrouped amber geometry and from
blue construction geometry, even when a group is fixed.

Construction geometry keeps its blue colour, dashed lines for edges and blue
points, whether it is fixed or not. A fixed construction point keeps its blue
dot inside a larger green one, so it reads as a blue dot with a green ring. A
fixed construction segment, arc or circle is not drawn with a green line: it
stays blue and dashed, and its fixed state shows on its defining points, which
are green (a green ring around the blue dot when the point is construction
too). A construction element with a free defining point shows no green mark on
that point, so it reads as not fixed. Selection is hot pink and always draws
over the geometry: a selected line is a wider solid line and a selected point a
larger dot, so a selected construction line covers its blue dashes and reads as
picked. The drag rule uses the same fixed set, so a point or element with fixed
defining points refuses a drag and frees when its last defining point is freed.

### The origin

The origin of the sketch plane is selectable, the way it is in the 2D sketcher:
click its dot (or `Ctrl+click` to add it to a selection) and it shows up as a
highlighted point you can use in any constraint that takes points — `Coincident`
to pin a point to the origin, `Distance/Length` from the origin, `Align X/Y/Z`
against it, or `Symmetric` about it. It is a fixed reference, so it is never
dragged and `Lock`/`Distance from sketch plane` refuse it: the origin is already fixed
and already on its plane.

The three axes are selectable too, the way the 2D sketcher's are: click a line
and it highlights in the selection colour. With one point and an axis,
**Coincident** puts the point on the axis and **Distance/Length** gives the
point's distance from it; pressing that distance again changes it. With two points and an axis, **Symmetric** mirrors the two points about the
axis. With one segment and an axis, **Parallel**, **Perpendicular** and **Angle** hold the
segment against it; the angle runs from the axis to the segment's own
start-to-end direction. With one circle or arc and an axis, the same three
buttons act on its plane normal: **Angle** holds the angle between the normal and
the axis, and **Parallel** and **Perpendicular** are the 0° and 90° cases. Two
angles on different axes fix the direction of the plane. The turn is rigid: the
circle or arc turns about its own centre, keeps its centre and radius, and takes
the points held on it along. If the chosen angles cannot share one plane normal,
the panel refuses the row and says so. A point or a segment under the cursor still wins over an
axis, so the axes never get in the way of the geometry. They are fixed
references, not geometry: `Lock`, `Construction` and the `Delete` key say so
instead of changing them.

While the sketch is open, the origin's three axes run from edge to edge of the
view, the way the 2D sketcher draws its axes, so the global X, Y and Z
directions are always in sight. They follow the camera: they stretch across the
view at every zoom, and each line keeps one depth, the origin's, so the camera's
near and far planes cannot cut their ends off. They do not count when FreeCAD
fits the view to the sketch, so **Fit All** still fits the geometry and not the
axes. Closed, the triad shrinks back to a short marker of the origin and does
not reach into the views of other workbenches.

### Global planes

The three world planes are drawn as see-through coloured grids on the world
origin — **pale yellow XY**, **pale magenta XZ**, **pale cyan YZ**. Each takes
the light of the two axes it holds: red with green makes yellow, red with blue
makes magenta, green with blue makes cyan. Pale, so a plane never reads as the
one axis it does not hold — a saturated blue XY grid used to look like the Z
axis. Their grids leave the world axes and the plane borders to their own lines,
so no two lines lie on the same place. The origin triad is drawn either way.

The working plane is separate from the three world planes. When the sketch plane
lies on one of the world planes, the working plane keeps its own grid and outline,
drawn dashed over the coloured grid: the colour shows between the dashes, so
both grids stay readable and each switch has its own visible effect.

All of this is editing furniture and only appears while the sketch is open in
its task panel: close the panel and the coloured grids and the sketch's own
plane go with it, leaving the geometry and the origin triad for the other
workbenches to work with. Switching workbench with the panel open closes it, so
the planes disappear there too.

Each plane has its own toolbar button, painted in that plane's colour: **XY
plane**, **XZ plane** and **YZ plane**. A button switches its plane on and off for
every 3D sketch in the document — the pressed state is whether the grid is shown
— so the XZ grid can be kept out of the way while drawing on XY. The buttons
work while a sketch is being edited, and a plane that is switched off stays off
for sketches created afterwards.

The same switches are in the Data tab of each sketch (`ShowPlaneXY`,
`ShowPlaneXZ`, `ShowPlaneYZ`), saved with the document, and `ShowGlobalPlanes`
turns all three off at once. Pressing a plane button again turns the master
switch back on, so the button never stays pressed over a hidden plane.

**Show plane**, on the planes toolbar, switches the working plane off and on
while a sketch is open: the sketch plane, its grid and outline. It is independent
of the **XY plane**, **XZ plane** and **YZ plane** buttons: those switch only the
world planes, even when the sketch lies on one of them. It leaves the Data tab
switches alone and makes no undo step: the plane is editing furniture, so the
switch is a view setting of the session, and it stays where you left it when the
panel is reopened. The button is greyed out while no sketch is open, because only
an open sketch draws a plane.

A **Distance XY / Distance XZ / Distance YZ** constraint draws a dashed line from
the point straight to its plane in a deeper shade of that plane's colour, so it
is obvious which of the three the point is measured from and the line stays
readable over the pale grid. The value is a *signed* distance along the
plane normal — Z for XY, Y for XZ, X for YZ — measured from the world origin, so
negative values sit on the other side of the plane.

### Snapping

Five more toolbar buttons decide where a clicked or dragged point lands:
**Snap XY**, **Snap XZ**, **Snap YZ**, **Snap Points** and **Snap View**. They
are one choice rather than five independent switches — a point can only land
in one place, so switching one on switches the others off, and pressing the
active one turns snapping off again. Like the plane buttons, pressing one sets
it for every sketch of the document and for sketches created afterwards; the
button that is pressed is the one the sketch being edited uses. The choice is
saved with each sketch (`SnapMode` in the Data tab).

- **Snap XY / Snap XZ / Snap YZ** put the point on that world plane — `z = 0`,
  `y = 0` or `x = 0`. A click then lands on the plane even when the sketch plane
  is somewhere else, so a point can be pinned to a world plane while drawing,
  without adding a constraint. When the view can see the plane, the click meets
  it along the view line, so the point is exactly under the cursor and the plane
  keeps its own two coordinates: Snap XZ on an XY sketch gives the XZ plane, not
  the X axis. A plane seen edge-on has no depth to click, so the point lands on
  its visible edge, at the depth the click would have used without the snap;
  when neither plane can take the click, it is refused. A snap that lands a
  chain point on its own last point adds no segment, and the status line says
  why. With no plane snap, a chain follows the view: a sketch on XY keeps a
  chain on XY in a top view, but in a tilted view the chain leaves the plane,
  and Snap XY pins it back to `z = 0`. A drag is a move rather than a reshape:
  the spot under the press — a point, or the middle of a segment — lands on the
  plane and the rest of the geometry follows, so a segment keeps its length and
  angle.
- **Snap Points** lands the point exactly on an existing point of the sketch —
  or on the sketch origin, which is drawn, pickable and usable in constraints —
  within the same pick tolerance a click uses. A point placed that close starts
  out coincident with it, and a point being dragged snaps onto it while it is
  dragged. A whole segment only follows a plane snap: one point cannot land on
  another. The line and polyline tools already reuse a nearby point in every
  mode, so for them Snap Points adds the origin to what can be picked.
- **Snap View** puts the point on the plane that faces the camera: the plane of
  the screen. The plane starts at the depth of the sketch origin. Once a point
  has been picked or drawn, it moves to that point's depth — a chain's last
  point, an arc's latest end, a circle's centre or latest rim point, or the
  last point the Point tool placed. The point then lands exactly under the
  cursor at that depth, so a drawn element stays square to the view instead of
  following the sketch plane into the distance. Orbiting with the mode still on
  turns the plane with the view: the next click uses the new direction, through
  the last point or the origin. A drag already moves in the plane that faces
  the camera, so Snap View changes nothing there.

While a snap is in force, the spot the point will land on is marked in the 3D
view with a small amber ring and a lighter centre dot — the ring of the snap
buttons, about the size of a point marker. It follows the cursor while a point
is being placed or dragged, so the snap is visible before the click or the
release instead of only after it. It is measured against the view as the cursor
moves, so it stays legible however far the sketch is zoomed. It is left out
when it would sit exactly under the cursor and say nothing: snapping a point
that is already on the plane, with nothing to show. A held `Shift` axis hides it
as well — the axis decides the direction and the snap steps aside.

### Measuring a line

Select a segment and press **Distance/Length** on the **3D Sketch point
constraints** toolbar, and the constraint is put between its two endpoints, so
the dimension is the line's length — the same
gesture as in the 2D sketcher, where a line plus the distance constraint gives a
length. The dimension line and its value are drawn at once (violet, see below),
and dragging either end stretches the line to that length.

The same measurement is a key away: with the panel open, select the segment and
press `D` — the 2D sketcher's shortcut — and the length dialog opens. Select two
points instead and `D` asks for the distance between them. A text box being
edited keeps its own `D`, and so does `Ctrl+D`, so typing a value in a field is
never cut short.

The dialog starts on the size the selection has now, so pressing OK keeps the
geometry where it is: **Distance/Length**, **Radius** and **Diameter** fill in
the current length, distance, radius or diameter. **Fillet** and **Chamfer**
start on the value you typed last for that measure, kept inside the corner's
limit, so a run of equal fillets or chamfers is typed once. A fillet radius and
a chamfer distance keep their own value. The values are kept in FreeCAD's
settings, so the next sketch, the next file and the next session start from
them too. Editing a constraint still shows that constraint's own value.

### Units in dimension dialogs

Every dimension dialog is a quantity field, the way the 2D sketcher's is. Type
a value with a unit suffix straight into the field, such as `10 mm`, `1 in`,
`2"`, `1/2 in`, `1 ft` or `0.5 rad`, or type a plain number and pick its suffix
from the **Unit** list beside the field. The list offers `mm` for millimetres,
`"` or `in` for inches, `cm`, `m`, `ft` or `'` for feet, `um`, `km`, `yd`,
`mi`, `nm`, `dm`, `mil` and `thou`; an angle takes `deg` or `°` for degrees,
`rad` for radians and `gon` for gradians. A plain number is read in the
suffix picked in the list, starting with `mm` for a length and `deg` for an
angle. FreeCAD's own quantity parser reads the value, so a suffix typed here
means the same as in the 2D sketcher.

The value is converted to the sketch's own units when it is accepted -
millimetres for a length and degrees for an angle - so `2"` holds a length of
50.8 mm, `1 in` the same, and `0.5 rad` holds about 28.65°. Changing the
suffix in an open dialog converts the number shown to the new unit; leaving
the number untouched keeps the exact size it stood for. The dialog remembers
the suffix used last for lengths and for angles while the panel is open, so
a run of inch dimensions is typed once. A value of the wrong kind, such as a
mass or a length in an angle dialog, keeps the dialog open and says what is
wrong. The constraint list and the 3D labels show the model value, in
millimetres or degrees.

This works for every value the panel asks for: **Distance/Length**, **Radius**,
**Diameter**, **Distance to axis**, the plane distances, **Angle** in all its
forms, **Fillet** and **Chamfer**, and **Edit** on an existing dimension row.

### Names and expressions

Every dimension dialog has a **Name** field and an **fx** button, like the 2D
sketcher's dimension dialog. Type a name such as `Width` to name the constraint;
the name must start with a letter or underscore and use only letters, digits and
underscores, and it must be unique in the sketch. Click **fx**, or type `=` in
the value field, to open the expression editor. The editor checks the expression
as you type and shows its value below the field; **OK** stores the expression and
disables the plain value field until **Clear expression** is pressed. A named
valued constraint can be used in another expression of the same sketch as
`Constraints.Width`, and from another object or a spreadsheet as
`Sketch.Constraints.Width` (using the sketch's object name).

Expressions use FreeCAD's own expression engine, so numbers, units, functions,
spreadsheet aliases such as `Sheet.width`, `App::VarSet` properties such as
`Vars.width`, and other document objects all work. These are FreeCAD's
global-variable mechanisms: a spreadsheet alias or a `VarSet` property is one
named value that several sketches and other objects can share. A length
expression must
give a length (or a plain number, read in millimetres) and an angle expression
must give an angle (or a plain number, read in degrees). A turns expression
must give a plain number without a unit. A wrong unit, a syntax error, a
missing name, a loop between expressions and a value outside the constraint's
range are refused with a message, and the dialog stays open. When a
spreadsheet cell, VarSet property or named constraint changes, the sketch
recomputes, solves and updates its shape; other objects that use
`Sketch.Constraints.<name>` follow too.

The **Helix/Spiral** dialog uses the same formula editor on the **Pitch**,
**Turns**, **Start radius** and **End radius** fields of a point spiral and an
open path helix, and on the one **Radius**, one **Clock angle** and **Turns**
field of a closed loop helix. Each field has its own **fx** button; an
expression-driven value shows its expression and value below the row, disables
the spin box, and has a **Clear expression** button. Spreadsheet aliases,
`App::VarSet` properties, named constraints such as `Constraints.Width` and
other document objects work there too. Length values (plain numbers are
millimetres) stay in range: pitch greater than zero, radii zero or more, no
value above 1e9 mm, and the whole helix or spiral within the 200-turn limit. A
clock angle expression is an angle (plain numbers are degrees) from 0 to 360
degrees; a radius expression on a closed loop helix drives both ends of the
helix. A turns expression is a plain dimensionless number without a unit, at
most 200: a point spiral needs at least 0.001 turns (and a pitch of at most
1e9 mm), an open path helix needs at least 1 turn, and a closed loop helix needs
more than 1 turn and snaps to the nearest allowed closing turn count. Pitch and
Turns cannot both have expressions at the same time: while a
pitch expression drives a point spiral or an open path helix its turns **fx**
button is disabled, and while a turns expression drives it its pitch fields and
pitch **fx** buttons are disabled. Closed loop pitch fields have no formula
editor: their values are computed from the allowed closing turn counts. A radius
expression on a **Continuous** end stays stored but inactive
while that radius is 0. When a source changes, the sketch recomputes and
updates the helix or spiral curve and its construction helper points, and the
expressions are saved with the file. The Clock angle constraint row also uses
the same dimension dialog, so it can be named and driven by an expression like
any other angle.

The constraint list supports multi-selection: click a row to select it,
`Ctrl+click` to add or remove a row, or `Shift+click` to select a range. **Remove
selected constraint** removes every selected row in one undo step. **Edit** and
**Rename** work on one row at a time and ask for a single selection.

Named constraints show their name at the start of their row in the constraint
list, and an expression-driven row ends with `(fx)`. **Rename** gives any
constraint - valued or not - a name or changes it; renaming a valued constraint
rewrites the local `Constraints.<old>` references in the sketch's other
expressions, and the `Sketch.Constraints.<old>` references in other document
objects and spreadsheet cells, to the new name. A name that an expression still
uses cannot be cleared; rename it instead. Naming or expression-driving a
chamfer keeps its corner as construction geometry, so its cut distance is held
by Distance rows that carry the name and expression. Names, expressions and the
hidden properties that link them to FreeCAD's expression engine are saved with
the sketch and restored when the file is reopened.

### Measuring an angle

Select two segments and press **Angle**: the dialog offers the angle they make
now, in degrees by default, and the constraint keeps it there. The angle can
be typed in degrees, radians or gradians (see [Units in dimension
dialogs](#units-in-dimension-dialogs)). Two segments that share a
point are measured *inside* the corner — between the two directions leaving
the shared point — so it is the angle you see at the joint, not its supplement.
The solve turns the arms rather than resizing them: an arm nobody dimensioned is
rotated about the corner instead of being stretched, a point a `Lock` pins is
not dragged, and a `Distance/Length` on an arm that asks for a different length
still wins.

Two segments that do not share a point are brought together when the pair is
otherwise on its own: the solve turns and moves them until their endless lines
cross at one point, then holds the angle at that crossing. The point of
convergence can lie past the ends of either segment, and it is not drawn.
Invisible or not, the two lines aim at it, so a skew pair in space becomes a
pair of lines that meet. A pair already tied into other geometry — another
angle, parallel or perpendicular row, a shared endpoint, or another element on
one of its points — keeps its offset and is only held to the angle, so a chain
of angles is not forced into a loop. The status line says which happened when
the constraint is added. An angle of 0° or 180° asks for parallel lines, which
have no single crossing point unless they lie on one another, so that pair
keeps its offset and is only held to its direction. A row saved before the aim
existed takes it on its next solve if its pair is otherwise on its own. A joint whose arms are already in one line can still be given
an angle — there is no visible corner to read, so the joint opens in the sketch
plane, which is the direction you are drawing in. The arc and its value are
drawn at the corner, they follow the geometry while you drag, and a 180° joint
shows the value without an arc since there is no plane to draw one in.

A circle or an arc can be angled by its **plane normal**. Select one circle or
arc and one origin axis, then press **Angle**: the dialog offers the angle
between the plane normal and the axis now. Add a second angle on another axis to
fix the plane completely; each row stays in the list and can be edited like any
other angle. The turn is rigid, about the circle's centre: the centre and the
radius stay put, the stored normal turns, and the rim point and every point held
on the circle go round with the plane. An arc turns about the centre of the
circle through its three points, so its centre and radius stay put too. A point
held by a **Lock** follows the turn, and its Lock is re-pinned where the turn
puts it. If the angles cannot all share one plane normal, the row is refused
before it is added, and a saved set that cannot be met is reported. An arc whose
three points are in a line has no plane, so that row is reported as having
nothing to measure. The angle has no corner to draw an arc at, so it is shown
only in the constraint list.

Two circles, two arcs that do not meet, or one of each can be angled to each
other the same way. Select both and press **Angle**: the first selected element
turns, and the second is its reference. Select the one you want to turn first.
**Parallel**, and **Perpendicular** for circles or arcs that do not meet, are
the 0° and 90° cases. Those rows read as `Angle C1 normal to C2 = 30°` or
`Angle A1 normal to C1 = 60°`. The turn is rigid, and a chain of rows settles
from the reference back. The row holds the relative angle after that, so a
later solve may turn either element to keep it. A row that would make a loop,
or one that names an arc with no plane, is refused before it is added. A saved
row that cannot be met is reported like any other angle.

When the two elements meet at a point, **Perpendicular** uses that joint
instead. Select a segment and an arc, or two arcs, that share a point, or whose
ends are joined by a Coincident, and press **Perpendicular**: the other element
is made square to the arc's tangent at the joint, so a segment runs along the
arc's radius there. The joint decides which part of the arc is used; when it is
an end, that end is the one. Two arcs with no shared point and no Coincident
between their ends have no joint to choose, so they use their plane normals; a
segment and an arc with no joint are refused with a message. A circle has no
ends, so a circle and an arc, or two circles, always use their plane normals.

### Fillet

Select two segments that meet at a corner and press **Fillet** on the geometry
toolbar, then type the radius. Or press **Fillet** first and click the two
segments in turn (near an endpoint counts as its segment, and a drag box works
too): the tool stays active, the button stays pressed, and the same dialog
opens after the second click. `Escape`, a right click or pressing the
button again ends the active tool. Like the 2D sketcher's fillet, the corner is
rounded: both segments are trimmed back to the arc's tangent points.
**Fillet/Chamfer: keep corner** is on by default, so the corner point stays as
a construction point; turn the box off to delete it when nothing needs it (a
fillet on a fully constrained sketch keeps a corner that rows name even then). The dialog starts
on the radius you typed last, kept inside the corner's limit, so a run of equal
fillets is typed once. The dialog offers
the largest radius that still fits, and refuses a bigger one
with a message naming that limit. At that maximum the arc reaches the end of the
shorter arm, so the arm itself is used up and no empty segment is left behind.
Pressing **Fillet** does not solve an under-constrained sketch: the arc is built
at the radius and tangent to both arms already, so the other geometry stays
where it is. A sketch that was fully constrained is solved at the end, because
the fillet holds every point it adds; the panel then says the sketch is still
fully constrained. If the trim makes an `EqualLength` row untrue - it names a
trimmed arm and one or more elements that stayed - the staying elements keep
the equality they had among themselves, and one staying segment becomes a
`Distance` on the length it has; when no segment stayed, the row becomes a
`Distance` on its first segment. The sketch keeps its degrees of freedom and
nothing else moves.

The fillet is real geometry, not a stand-in:

* The arc is a `Part.Arc` edge of the sketch's shape, tangent to both arms. The
  fillet adds three points - the two tangent points and a middle point between
  them - and one arc through them, so a quarter circle is a single edge whose
  length is a quarter of the circle's.
* The fillet also adds a `Radius` row holding the radius that was typed, a
  `Tangent` row between the arc and each arm it kept, and an `ArcMid` row. The
  arc's two ends are the arms' own endpoints, not separate points joined later:
  the trim moves each arm's end to the tangent point, and the arc is built
  through it, so the end-to-end coincidence is the point itself. The `Tangent`
  row adds the tangency there. The radius then stays the size that was asked
  for, and the arc stays tangent when a solve moves an arm: a length that the
  trim shortened, a constraint added while finishing a fully constrained
  sketch, a drag. While both arms are
  there, the two Tangent rows also keep the arc's plane in the arms' plane,
  where a fillet belongs. Without these rows the arc's three points are free,
  and a solve can bend the arc across the corner or resize it - the fillet then
  looks cut off and out of plane, the way a fully constrained sketch can push
  it. **Auto remove redundants** never drops these rows: they name the new arc,
  so none of them can repeat a row the sketch already held. Delete the Radius
  row to let a fillet resize with its arms instead.
* The `ArcMid` row holds the arc's middle halfway between its two ends. The
  Radius and Tangent rows fix the circle, but a three-point arc still has a
  middle that can slide round that circle: the arc would then draw the long way
  round, and the middle point could be dragged off the tangent shape. With the
  row, the fillet is as constrained as a 2D fillet: an end-to-end tangency at
  each end, a radius, and a middle that follows them. On a fully constrained
  sketch the middle cannot move; a direct move is solved back to the arc.
  Delete the `ArcMid` row to free the middle again, for example to make a
  normal three-point arc out of the fillet.
* A solve keeps the arc on the short way round between its tangent points. If
  an older fillet has no `ArcMid` row, its middle is still free, so a solve
  could slide it to the far side of the circle; the arc would then draw the
  long way and look folded back across the corner, although it was still
  tangent and the right size. A row that holds the middle point itself is left
  alone, so the arc can still take the long way.
* Only corners where exactly *two* segments meet can be filleted; a polyline
  joint with three or more segments is refused rather than guessed at.
* With **Fillet/Chamfer: keep corner** off, on an under-constrained sketch, or
  on a fully constrained one whose corner carries no rows of its own, the
  corner point is deleted, so constraints that referenced it (a `Lock` on the
  corner, a `Distance/Length` to it, ...) are removed too, and the message in
  the panel says how many. An `Angle` between the two arms goes with
  it, since the corner it was measured at is gone. Constraints on the two arms
  themselves are kept, and the segments keep their indices. Each trimmed arm
  also keeps the direction it was stored in, so an `Angle` row on one arm still
  measures the angle it did before.
* On a fully constrained sketch, the panel keeps a corner that rows name even
  when **Fillet/Chamfer: keep corner** is off. Deleting it would take those rows away,
  and they can be the only thing holding the arms; the sketch would not stay
  fully constrained. The message says why. It is the same construction point
  the box keeps. An explicit core call with `keep_corner=False` still deletes
  it.
* Leave **Fillet/Chamfer: keep corner** on in the task panel (beside
  **Circle: Fix plane**) before pressing Fillet or Chamfer to keep the corner
  on an under-constrained sketch too. The
  box is on by default for each new sketch. The corner stays as a construction
  point at the meeting of
  the two leg lines, held there by an `On line` row on each arm that is left,
  so every row that names the corner as a point - a `Lock`, a `Distance`, an
  `On circle`, a `Symmetric` - stays attached and still measures that point.
  The point is not a free handle: it is held on the two lines, so a solve puts
  it back where they meet, and a drag the sketch cannot solve does not move it
  off them.
  An `Angle` between the two arms stays too, and still measures the value it
  did: the row keeps the corner point it is measured at, because the trimmed
  arms no longer meet there. Without that point a solve would read the angle
  between the arms' stored directions - the supplement, for arms drawn in
  opposite senses - and report the fillet as a conflict on a sketch that was
  fully constrained before it. The point is also why the row follows a new
  value: change the angle and the legs, the fillet and the kept corner turn
  together. So does a `Perpendicular` between their directions. Being construction,
  the point is not in the sketch's shape. The setting is saved in the sketch. A
  `Tangent` or
  a `Perpendicular` that acts at the joint the trim took away still goes, and so
  does a row on an arm the fillet used up.
  At the largest radius both arms can be used up; there is then no leg to hold
  the corner on, so it is deleted as before. Both arm lines are gone with it,
  so nothing is left to hold the arc's plane: in that exact case the sketch can
  keep one degree of freedom, and the panel's message says so. A row that
  measures a trimmed arm itself, such as an `EqualLength` with that shorter
  arm, keeps its equality among the elements that stayed and becomes a length
  on one staying segment (or on its first segment when none stayed), so it
  cannot pull against the fillet.

The arc is picked like the rest of the sketch: click it in the 3D view to select
it (the panel reads `1 arc(s)`) and press `Delete` to take it out, which leaves
the two trimmed arms open and removes the middle point that only the arc used;
the two tangent points stay with their arms. While the arc is there, its three
points are ordinary sketch points, so they can be selected and constrained. The
middle is also held by the `ArcMid` row: on a fully constrained sketch it does
not move, and a direct move is solved back to the arc. The panel does not start
a drag on a fully constrained sketch at all: it selects the geometry and says
the sketch is fully constrained, so a drag cannot make the solver fight for a
move that is not allowed or jump to another solution.

### Chamfer

Select two segments that meet at a corner and press **Chamfer** on the
geometry toolbar, then type the distance. Or press **Chamfer** first and click
the two segments in turn: the tool stays active, the button stays pressed, and
the same dialog opens after the second click. `Escape`, a right click or
pressing the button again ends the active tool. Like the 2D sketcher's
equal-distance chamfer, both segments are trimmed back by that distance from
the corner and one straight segment joins the two cut points; the corner point
itself goes away when nothing keeps it. The
dialog offers the largest distance that still fits (the shorter of the two arms)
and refuses a bigger one with a message naming that limit. At that maximum the
cut reaches the far end of the shorter arm, so the arm is used up rather than
left with no length.

Everything else matches [filleting](#fillet): only corners where exactly two
segments meet are accepted, an `EqualLength` that the trim makes untrue keeps
its equality among the elements that stayed and becomes a length on one staying
segment (or on its first segment when none stayed), each trimmed arm keeps the
direction it was stored in, and the other segments keep their indices.
**Fillet/Chamfer: keep corner** applies to chamfers with the same rule as
fillets: the box is on by default, and with the box on the corner stays as a
construction point, held by an
`OnSegment` row on each arm that is left, so the constraints and dimensions
that name it stay attached (a `Lock`, a `Distance`, an `On circle`, a
`Symmetric`, and an `Angle` between the two arms, which still measures the same
value). A kept corner also gets a `Distance` row to each cut point at the
chamfer distance, so a fully constrained sketch is solved at the end and stays
fully constrained. With the box off on a fully constrained sketch, a corner
that rows name is kept the same way. An explicit call with `keep_corner=False`
deletes the corner and the constraints that used it, with a message saying how
many, and an `Angle` between the two arms goes with the corner. When the
distance uses up both arms, no leg is left to hold the corner, so it is deleted
as before. A fillet rounds the corner with a real arc; a chamfer is a single
straight segment, so it adds no point of its own between the cut points.

### Circles

**Circle** draws a circle in space from its centre. With **Circle: Fix plane**
off, two clicks are enough: the first sets the centre, the second sets the
radius. Two points leave the circle's plane free, and the view decides the rest:
the plane is the one that faces the camera while still running through the
second point. A radius placed across the screen therefore makes a circle that
faces you exactly - that is what makes the tool work from any view, without
turning the camera first - and a point snapped off the screen plane tilts the
plane just enough to keep it on the curve.

With the box off, the second click is placed like the third point of an arc:

* a point under the cursor is reused as it is, and so is a point **Snap Points**
  lands on, even when it is off the screen plane;
* a **Snap XY / XZ / YZ** click puts the radius point on that world plane, so the
  snap decides the circle's plane instead of the view;
* with no snap, the click lands on the plane through the centre that faces the
  camera, so the circle is drawn across the screen.

With the box off, a second point in line with the view from the centre is
refused, with a message: every circle through those two points would be seen
edge-on, so there would be nothing to draw. A click closer to the centre than a
few pixels is refused too - the circle would be the size of the point - and so
is the same centre, rim and plane again, which would lay a circle on its own
edge. The centre is placed like any other point, on the sketch plane after the
active snap or reused from an existing one; when the sketch plane is seen
edge-on the centre lands on the camera-facing plane through the sketch origin
instead, so a circle can still be started from a side view.

With **Circle: Fix plane** on, the tool takes three clicks. The first two are
the centre and a rim point; the rim is placed as above. The third point fixes
the plane: it lands on the sketch plane, or where the active snap puts it, and
must be off the line between the centre and the rim. It is not added as a
point. The centre and rim give the radius. Turning the box while a circle is
half drawn starts that circle again.

The rim point is a real sketch point, and it is what holds the radius: drag it
and the circle grows and shrinks, constrain it and the circle follows. The circle
carries no constraints of its own, so it is moved by moving its two points,
exactly as an arc is moved by its three. It is picked along the curve that is
drawn - selectable, draggable, lockable, deletable and toggleable to
construction like the rest of the geometry - and it becomes a real `Part.Circle`
edge of the shape, numbered after the segments and the arcs, so adding a circle
never renames an edge that was already there.

The plane is decided when the circle is drawn - by the view, or by the third
point when **Circle: Fix plane** is on - and stored with it (`CircleNormals`,
one normal per entry of `Circles`). Editing the points keeps that plane: the
third control point is held on the circle, so it follows a radius or plane
change instead of turning the circle.

**Circle 3P** is a separate tool. Its three picked points always fix the plane,
so the box does not change it.

A circle whose rim is constrained onto its centre has no radius left: it has no
edge and nothing is drawn for it, but it is still there. Its centre is where it
can still be found, and deleting either of its two points removes it.

### Helix and spiral

The **3D Sketch geometry** toolbar holds the seven element creation commands,
the **Construction** toggle, **Group**, **Ungroup**, **Scale**, **3D Trimex**,
**3D Knot**, **Helix/Spiral**, **Import external geometry**, **Create
silhouette**, **Fillet** and **Chamfer**.
**Helix/Spiral** is active while a sketch panel is open and is also in the
**3D Sketch** menu. It reads the current selection and opens one of three
boxes:

* one selected point, or nothing selected, opens a **point spiral** box. It
  says the user is creating a point spiral, centred on that point or on the
  sketch origin lying flat to the current view, and uses the existing spiral
  options and behaviours;
* an open line, arc segment or contiguous open chain of segments and arcs opens
  an **open path helix** box around that mother path;
* a closed chain or one circle opens a **closed loop helix** box. The box says
  the selected path is closed and always makes a closed loop helix;
* anything else - a disconnected or branching chain, a circle mixed with other
  elements, several loose points, or a path mixed with loose points - is
  refused with a message in the status line.

The values are checked as you type, and the helix or spiral is shown as a live
preview in the view while the dialog is open. **OK** adds it as one undo step;
**Cancel** leaves the sketch as it was. There is no separate closed helix check
box.

**Pitch**, **Turns**, **Start radius** and **End radius** of a point spiral and
an open path helix each have an **fx** button for the formula editor (see
[Names and expressions](#names-and-expressions)). The expression and its value
show under the row, and **Clear expression** returns it to a plain typed value.
Spreadsheet aliases, `App::VarSet` properties, `Constraints.<name>` of the same
sketch and other document objects drive the helix or spiral; when a source
changes, the curve and its construction helper points update on recompute. A
radius expression is stored but inactive while that end condition is
**Continuous**. A turns expression must be a plain number (no unit): from 0.001
to 200 for a point spiral (with pitch at most 1e9 mm), from 1 to 200 for an open
path helix, and above 1 to 200 for a closed loop helix; it cannot be combined
with a pitch expression on the same helix. Expressions are kept when the helix
is edited or its source is re-picked,
and are saved with the sketch. A closed loop helix has one **Radius** field, one
**Clock angle** field and one **Turns** field, each with an **fx** button; its
three pitch fields have no formula editor because their values are computed
from the allowed closing turn counts. A turns expression on a closed loop helix
snaps to the nearest closing turn count.

* **Hand** - Right or Left. For a path helix, Right follows the right-hand rule
  around the travel direction and Left turns the other way. For a flat spiral,
  Right turns counter-clockwise in the head-on view (looking along its normal)
  and Left clockwise.
* **Pitch** - for a point spiral, the distance between matching points on
  neighbouring turns. A flat spiral uses `abs(end radius - start radius) /
  pitch` turns.
* **Turns** - all three boxes show the number of turns and each has an **fx**
  button. Type a new value to make turns drive the helix: the pitch fields update
  to their computed values, and on an open path the end clock angle follows the
  new turn count. On a closed loop helix, a typed turn count snaps to the
  nearest count that closes the curve. A turns expression takes a plain number
  without a unit and at most 200: at least 0.001 for a point spiral (with pitch
  at most 1e9 mm), at least 1 for an open path helix, and more than 1 for a
  closed loop helix, where it snaps to the nearest closing turn count. When a
  pitch expression
  drives a point spiral or an open path helix, the Turns field and its **fx**
  button are disabled. When a turns expression drives it, the Turns field and the
  pitch fields with their **fx** buttons are disabled; on a closed loop helix a
  turns expression disables the three pitch fields.
* **Average / Minimum / Maximum (open path)** - an open path helix shows three
  pitch fields for the gaps between matching points on neighbouring turns:
  Average is the mean gap, Minimum the smallest gap and Maximum the largest
  gap. Editing one field makes it the active pitch and solves the helix for it;
  the other two fields fill with their computed, editable values. On a straight
  path all the gaps are equal, so the three fields agree.
* **Lock start and end clock angles and pitch** - an open path helix option,
  checked by default. It keeps the start clock angle, end clock angle and pitch
  together: altering one clock angle rolls the helix around the mother line and
  moves both ends by the same amount, while the pitch stays the same. When it is
  clear, both clock angles can be set independently from 0 to 360 degrees and
  the pitch follows the turn fraction between them.
* **Start clock angle / End clock angle** - for an open path helix, in degrees
  from 0 to 360, 0 at 12 o'clock, increasing clockwise looking along the travel
  direction.
* **Average / Minimum / Maximum (closed loop)** - a closed loop helix shows the
  three computed pitch fields. Only turn counts that close the curve are
  allowed, so the pitch values are a discrete set. Typing a value picks the
  nearest allowed value; the up and down arrows beside a pitch field jog it to
  the next or previous available computed pitch value. No formula editor is
  shown beside these fields.
* **Radius / Clock angle** - a closed loop helix has one radius field and one
  clock angle field. There are no start or end condition fields for a closed
  loop helix: its ends always meet. With a sharp seam corner the allowed turn
  counts are whole turns; a smooth non-planar loop can add a fractional
  frame-twist offset. One turn is not allowed for a closed helix because it
  leaves no gap between passes.
* **Start radius / End radius** - for an open path helix, the distance from the
  mother line to the helix start and end points. Both may be zero only when the
  other is not; a flat spiral needs different start and end radii.
* **Start condition / End condition** - for an open path helix. **Free** is the
  natural end. **Parallel** keeps the end tangent parallel to the mother line
  and keeps the radius, easing the turn rate and radius derivative to zero near
  the end. **Continuous** puts the end on the mother line with a matching
  tangent; its radius is 0 and the radius field is greyed out.

A path helix keeps the mother path exact: straight pieces stay straight and
arcs stay on their true circle. The frame is carried along the path by parallel
transport, so a planar path stays flat and a path that turns in space does not
flip. At a sharp joint the frame eases from the incoming direction to the
outgoing one over a short blend on both sides of the joint, so the helix stays
continuous instead of jumping. The blend uses a quarter of the shorter
adjoining piece on each side. Inside the blend the normal and binormal turn
together and are not square to the local path tangent; outside it they are the
exact transported frame. On a closed circuit with a sharp corner at the seam,
the seam frame is the same at both ends of the loop, so vertical, tilted and
non-planar circuits close at whole turns for either hand and any start clock.
A helix whose radius is larger than an arc's or circle's
bend radius is allowed, with a warning in the dialog. A pitch that would need more
than 200 turns, or a spiral whose radii would need more than 200 turns, is
refused with a clear message rather than making an unusable curve.

Each helix or spiral is built from construction geometry, so it can be adjusted
without reopening the dialog:

* a construction point at the helix start and another at the helix end;
* for a path helix, a construction line running radially out from the mother
  path's start point to the helix start point, and the same from the mother
  path's end point to the helix end point;
* for a flat spiral, a centre point (the selected point, or a new free
  construction point at the origin), the start and end construction points, and
  radial construction lines from the centre to each end when its radius is not
  zero.

The helper points and lines are construction geometry: drawn blue and dashed
while the panel is open, solved and constrained like the rest, and left out of
the sketch's shape. Dragging a helper point changes the radius or the clock
position, and the helix follows. A zero-radius end has no radial line; its
helper point is held on the mother point by a Coincident instead.

Each radial construction line gets a **Clock angle** constraint, so the
perpendicular construction lines can be constrained to an "o'clock" position
looking at the start or end point head-on. Select one radial line and press
**Angle** (or edit its `ClockAngle` row in the list) to set the angle from 0°
to 360°. 0° is 12 o'clock: for a path helix it is world up projected square to
the travel direction (world Y when the path runs nearly along Z); for a flat
spiral it is the reference direction in the view plane. The clock increases
clockwise looking along the travel direction (for a flat spiral, clockwise in
its head-on view). Changing the clock angle keeps
the helper's radius and changes the turn fraction, so the pitch follows; this
is what lets nested helixes be clocked to mesh. Dragging the helper radially
changes the radius without changing its clock.

A helix or spiral can be put in a rigid group. Press **Group** with it selected:
its helper points, radial helper lines and, for a path helix, every mother path
segment or arc and its control points join the group too. A spiral brings its
centre point, whether that point was chosen or created with the spiral. The
whole group then moves, turns and scales as one rigid body, and the helix or
spiral follows its grouped helpers and mother geometry. Dragging the grouped
helix or spiral curve moves the whole group, like any other grouped member.

The helix is selectable geometry. Double-click it in the view, or select it and
press **Helix/Spiral**, to reopen the dialog with the effective pitch and radii
it has now. A grouped helix or spiral is the exception: double-clicking it
selects its whole group, like any other grouped element. **Re-pick path** (or
**Re-pick centre**) closes the dialog and remembers the helix; select the new
mother path or centre point and press **Helix/Spiral** again to reopen the
dialog for the same helix with the new source. **OK** is one undo step and
**Cancel** restores the previous state.

Deleting a selected helix with **Delete** removes the helix and its radial
construction lines, and removes its construction points when no other geometry
or helix uses them. Deleting a mother path element or a helper point drops the
helix and cleans up its unrelated helpers. A helix can also be toggled to
construction like other geometry; a construction helix stays out of the shape.

Each helix or spiral is one real `Part.BSplineCurve` edge of the sketch's
shape, appended after the segments, arcs, circles and ellipses. A construction
helix has no edge. A closed helix with a smooth seam is a periodic cubic
B-spline with matching tangent and curvature at the seam. This makes its
Frenet frame close round the loop, so a Part Sweep along it gives one valid
closed solid with **Frenet** on; the default frame twists along a closed
non-planar path and gives an invalid solid. A closed helix is capped at 720
poles: a longer sample loop is resampled evenly and refitted, as a periodic
spline for a smooth seam or a clamped spline for a sharp seam. If the reduced
curve differs from the full loop by more than 0.2 mm, the helix is refused and
the dialog asks you to split the path into multiple sections. A closed helix
with a sharp seam corner keeps its corner, and no start or end point is needed.
`SingleWire` joins segments, arcs and closed ellipses, so a sketch with a helix
or B-spline keeps its compound shape and `SingleWireStatus` says why.

### Import external geometry

Press **Import external geometry** on the **3D Sketch geometry** toolbar to
bring real geometry from another object into the sketch.

* Select an edge, a face or a vertex of another object before pressing the
  button, or press it with nothing selected and click the edge, face or vertex
  in the 3D view. In the waiting tool, FreeCAD's own pick chooses the real
  sub-element and the tool stays pressed for more picks; press it again, press
  `Escape`, or right-click in the view to end it. When a plain click in the 3D
  view selects a whole solid, expand it in the tree to pick its edge, face or
  vertex, or Ctrl+click the sub-element in the view.
* A line edge becomes a segment, a circular edge an arc or a circle, and a
  vertex a point. A face imports the edges of all its boundary wires, the
  outer boundary and any inner holes. A B-spline or Bezier edge becomes one
  real B-spline curve (`Part.BSplineCurve`): its control poles are imported as
  points, locked like the rest, and the sketch's shape carries one smooth
  B-spline edge instead of a chain of straight segments. The curve keeps its
  degree, knots, multiplicities, weights and periodicity. An ellipse or any
  other curve that is not a B-spline is still sampled along its real edge and
  imported as connected segments. A B-spline edge that cannot be rebuilt as a
  real curve is refused with a message.
* Shared endpoints reuse one imported point, so a face outline comes in as a
  closed chain. Imported elements are locked at their saved position with
  ordinary **Lock** constraints: they can be selected, constrained against,
  deleted and toggled with **Construction**, but they cannot be moved,
  dragged or coordinate-edited until unlocked. Select the imported elements
  and press **Lock** (or remove their Lock rows in the constraint list) to
  unlock them; they then move and edit like drawn geometry. A constraint that
  would move a still-locked imported point fails and moves nothing. To get a
  movable copy without unlocking the original, select the imported elements
  and press `Ctrl+C` then `Ctrl+V`: the pasted copy has no constraints or Lock
  rows, so it can be dragged or edited freely. A whole rigid group in the
  selection pastes as a new unconstrained group. Copy and paste works on
  points, segments, arcs, circles, ellipses, B-splines, helices and spirals; a
  copied helix or spiral brings its helper points, radial lines and source
  geometry.
* The **Construction** drawing mode decides how a new import arrives. With the
  mode off (the default) imported elements are ordinary geometry; while the
  mode is on they arrive as construction geometry. Either way **Construction**
  on a selection toggles the imported elements between construction and real
  geometry.

Only real edges, face boundaries and vertices are imported by this tool. A
whole solid or shell is refused with a message; to turn solids or faces into a
flat outline, use [Create silhouette](#create-silhouette) instead. The sketch
itself and its hidden shape mirror are skipped when they are in the selection.

A B-spline is one element in the panel and in the shape. Its control poles are
ordinary sketch points: they can be selected, constrained and deleted. Press
**Lock** with a B-spline selected to lock all its poles in one row, or lock its
poles one by one; pressing **Lock** again on it unlocks its poles. A fixed
B-spline draws in the fixed green colour, like fixed
line geometry. A pasted copy has free poles, so dragging a pole changes the curve and dragging
the curve moves all its poles; grouping a pasted copy (or several copies
together) includes every pole, which keeps the curve rigid. A B-spline can be toggled with
**Construction**, selected, copied and deleted. There is no tool to draw a new
B-spline and no tangent or radius constraint for one.

### Create silhouette

Press **Create silhouette** on the **3D Sketch geometry** toolbar to project
selected solids, faces, or several of them together along the current camera
view into a flat 2D silhouette.

* Select one solid, several solids, one face, or several faces before pressing
  the button, or press it with nothing selected and pick in the 3D view or the
  tree view afterwards. The tool keeps a selection-first or tool-first flow,
  and in the waiting tool the preview follows your selection. A whole
  assembly, Part container, or component inside one can be selected, as well as
  its faces. Overlapping projections merge into one outline; objects that do not
  overlap in the view become separate silhouettes in the same preview and final
  sketch.
* The silhouette follows the outer extent of the selected objects or faces and
  includes their holes. It lies flat in a plane square to the view, at the
  depth of the centre of the selected objects: nearer or farther camera view
  does not move the result except to that centre depth. Curved shapes are
  projected from their visible outline. A selected face that is edge-on in the
  view has no visible area and is rejected with a message.
* Before finalizing, a floating review dialog opens with one row for each
  silhouette outline and hole, all accepted at first. The dialog is separate
  from the task panel, so it stays easy to see on a small monitor. Clear a
  row's tick, or click its loop in the 3D view, to remove that silhouette or
  hole; clearing an outline also removes its holes. Rejected loops draw dim and
  dashed while accepted loops draw bright. **Finalize silhouette** adds only the
  accepted loops to the sketch as one new rigid group and leaves the selection
  cleared; **Cancel silhouette** (or pressing the toolbar button again,
  `Escape`, right-click in the view, or closing the dialog) discards the
  preview. Finalized geometry is ordinary, unlocked sketch geometry in a rigid
  group: points, segments, arcs, circles, ellipses and real B-splines can be selected,
  edited, constrained and toggled with **Construction**, and **Ungroup**
  separates them. The whole finalization is one undo step.

### Construction geometry

Construction geometry is scaffolding: geometry you constrain other things to but
do not want in the sketch's shape. Select a point, a segment, an arc, a circle,
a helix, ellipse or B-spline — `Ctrl+click` several — and press **Construction** on the
**3D Sketch geometry** toolbar, and it turns into construction geometry, drawn
**blue and dashed** instead of amber. Press it again and it is ordinary geometry once more. A mixed selection goes all one way
in a press: it becomes construction unless everything in it already was, in
which case the press turns it all back. Each press is one undo step, and the
selection label says `construction` when everything selected is construction.

With nothing selected the **Construction** button is the **drawing mode**
instead, the way the 2D sketcher's toggle works: it stays pressed, and the
points, segments, arcs and circles the **Point**, **Line**, **Polyline**,
**Arc 3P**, **Centre Arc** and **Circle** tools place next are construction
too, so a whole scaffold is drawn in one go. Press it again and what you draw is ordinary
geometry again; drawing over an existing point reuses it and leaves it as it is.

Construction geometry is drawn while the sketch is open in its task panel. With
the panel closed the sketch is drawn as its shape, and its shape has no
scaffolding, so it is not shown — the same way the 2D sketcher hides it outside
edit mode.

Scaffolding is solved and constrained exactly like the rest: a construction
segment still has a length, an angle to its neighbours and constraints of its
own, which is what makes it useful as a reference. What changes is the
**shape**: a construction segment, arc, circle or point is left out of the
sketch's
`Shape` and out of the hidden mirror `Sketch3D_Shape`, so a profile built on
the sketch ignores it, the way it does in the 2D sketcher. Because it is not in
the shape it has no `Edge<n>`/`Vertex<n>` name either; it is selected in the task
panel, which picks it exactly like ordinary geometry, so it can be dragged,
constrained and toggled back.

Construction is a per-element flag, so a construction segment's two ends are
ordinary points unless you flag them too: a point is geometry of its own here,
and a corner shared with an ordinary segment has to stay in the profile.
Filleting or chamfering a corner keeps its new edge (the arc or the cut
segment) construction only when both arms were construction, so a corner that
was scaffolding on both sides stays scaffolding.

### Rigid groups

A rigid group binds selected geometry together without holding it to the
world. Select two or more points, segments, arcs, circles, ellipses, helices or
spirals — or a B-spline, including a copied imported B-spline with free control
poles — and press **Group** on the **3D Sketch geometry** toolbar. Every
selected element and all the control points it uses, including a circle's
extra rim points and a B-spline's control poles, join one group. A selected
helix or spiral also brings in its helper points, radial helper lines and its
mother path or centre point, so the rigid group holds everything that defines
the curve. Each element keeps its relative position, dimension and shape to the
others: segment lengths, angles, arc shapes, circle planes and helix or spiral
shapes stay rigid together, while the whole group is free to move and turn in
3D with six degrees of freedom for a non-planar group (five for collinear
points, and the same six for a circle with a free plane orientation). Dragging
any member moves the whole group; dragging a member of a group that has a Lock
or another constraint moves the group the way that constraint allows, and a
fully constrained group refuses the drag like fixed geometry.

With no drawing tool active, double-click any grouped element in the view, or
double-click its row in the element list, to select the whole group: every
grouped point and every grouped segment, arc, circle, ellipse, helix, spiral or
B-spline becomes selected together. A single click still selects only the
element under the cursor. An ungrouped segment or arc starts the contiguous
chain selection described above instead.

Constraints target individual members as usual, so a group is held only as
much as its members are constrained: one locked point leaves the group free to
turn around it, two locked points leave a rotation about the line through them,
and enough constraints on its members hold the whole group in place. The
status line and constraint list count only the user's constraints; the hidden
rigid-group row is not shown and cannot be removed except by ungrouping.
Grouping or ungrouping does not move geometry, except for the group centre
point described next.

Making a group also adds a real construction **point at the centre of the
group's bounding box** (the same point the Scale tool starts at). It joins the
group, so it moves and scales with the other members, and dragging it drags the
whole group. It is marked as construction in the element list, can be selected
or picked in the view like any other point, and works as the centre point of a
**Symmetric** constraint. Ungrouping keeps it in the sketch as independent
construction geometry. Grouping again reuses a free construction point already
at the centre instead of adding a duplicate. If deleting geometry leaves a
group with only this construction point, the point and the group are removed.

Grouped geometry is drawn **purple**, grouped construction geometry as dashed
purple, and each group gets a **dashed purple bounding box** with a `Group N`
label, so grouped elements read apart from ungrouped geometry. The element list
marks each member with `(Group N)` and the selection label names the group
when everything selected is in one group.

Press **Ungroup** with any member of a group selected to delete its boundary.
Every group the selection touches is dissolved whole; its elements become
independent geometry again and keep their positions. Creating and deleting a
group boundary is one undo step each. Grouping a helix or spiral includes its
helper points, radial helper lines and mother path or centre; its own clock
constraints step aside while it is grouped so the group can turn in 3D, and
come back when it is ungrouped. Filleting or chamfering a corner of grouped
segments adds the new arc, cut points and segments to the same group, and
deleting geometry removes its group flags with it. Copy and paste keeps whole
groups: when the copied selection holds every member of a rigid group (the
construction centre point may be left out), pasting makes a new rigid group
with a fresh group id, its own centre point, no user constraints and no Lock
rows. The original group stays as it is. Copying several
whole groups makes the same number of new groups, and selecting only part of a
group pastes those elements ungrouped. A copied group can be dragged and
constrained like any other group. A copied helix or spiral brings its helper
points, radial helper lines and mother path or centre into the copy; its
parameter expressions and other constraints are not copied. A group that
contains a helix or spiral pastes as a new group, and the new helix or spiral
stays rigid with its group.

### Scale selected geometry

Select any geometry and press **Scale** on the **3D Sketch geometry** toolbar.
The selection can be one point or element, several picked points or elements,
or a box selection. It does not need to be in a group. A floating, non-modal
dialog opens outside the task panel.

If the selection touches a rigid group, the whole group is scaled with it, so
the group keeps its shape. Other selected geometry outside the group is scaled
too. Selecting only members of one group still scales that whole group.

* **Anchor point** - the point that stays fixed. Its X, Y and Z fields start
  at the centre of the selection's bounding box; **Use selection centre** puts
  them back there.
* **Scale type** - **Uniform** uses one factor for all directions.
  **Non-uniform** uses separate X, Y and Z factors along the chosen axes.
* **Axes** - **Selection axes** follow the selected geometry: the longest
  segment (or the major axis of an ellipse or the first circle's radius), the
  across direction in its plane and the plane normal. **World axes** use the
  global X, Y and Z directions.
* **Live preview** - changing the anchor, type, factors or axes updates a blue
  preview of the moved points and curves in the view. The sketch itself does
  not change until you apply.
* **Apply scale** closes the dialog and commits the whole selection change as
  one undo step. **Cancel scale**, or `Escape`, closes it and leaves the
  sketch unchanged.

Every factor must be greater than zero. The tool refuses a selection with a
user constraint that names any selected point or element, including the full
members of a touched group, and refuses locked geometry; remove the
constraints, unlock the geometry or ungroup it first. Constraints on geometry
outside the selection do not block the scale.

Helices and flat spirals scale like other geometry. Scaling a path helix moves
and scales its mother path, its helper points and its radial construction
lines; the mother path and helper geometry therefore have to be free of user
constraints (the automatic clock angle rows follow the scale). Scaling a flat
spiral moves its centre point, scales its helper points and radii, and turns
its plane with a non-uniform scale. A selection or box selection that contains
a helix or spiral uses the same live preview, anchor, factors and axes. A
helix value driven by an expression is refused until the expression is cleared.

Uniform scaling keeps circles and arcs as circles and arcs. Non-uniform
stretching that makes a circle or arc non-round rebuilds it as a real ellipse
or elliptical arc (`Part.Ellipse` / `Part.ArcOfEllipse`, an `Ellipse` element
with a `Part::GeomEllipse` shape edge). It removes the old circle or arc,
adds the ellipse's extra control point, keeps the group of the old element
and keeps the construction flag. Ellipses are real elements: they show in the
element list, select, move with their group, toggle with **Construction**,
copy, paste and delete, and their shape edges follow circles and come before
B-splines.

### 3D Trimex

Select one open line, arc or B-spline and one of its end points, then press
**3D Trimex** on the **3D Sketch geometry** toolbar. You can also select just
the end point when it belongs to only one open line, arc or B-spline. A
floating, non-modal dialog opens outside the task panel.

Enter an amount in the dialog:

* A positive amount extends the selected end tangentially by that length. A
  line gets longer along its direction; an arc continues round its circle; a
  B-spline appends a tangent line at its end point.
* A negative amount trims that end by that length. A line shortens along its
  direction; an arc loses arc length from that end; a B-spline is shortened
  along the curve.

The preview updates in the 3D view as you change the amount and the view
repaints at once. **Apply Trimex** closes the dialog and commits the change in
one undo step. **Cancel Trimex**, or `Escape`, closes it and leaves the sketch
unchanged.

The selected line, arc or B-spline and its control points must be free of user
constraints and must not belong to a rigid group, and the selected end point
must not be locked. Remove constraints, unlock the geometry or ungroup it
first. For an arc, select an end point, not the middle point. A closed B-spline
has no open end to extend or trim. A trim too large for the geometry is
refused without changing it.

### 3D Knot

Press **3D Knot** on the **3D Sketch geometry** toolbar with nothing selected.
A floating dialog opens and asks for these values:

* **Knot type** - the shape of the knot. **Simple overhand knot** is the
  first type and is an overhand knot (trefoil). **Monkey's Fist knot** is the
  second type: three coils wrap a ball around the X, Y and Z axes, with each
  coil turned three times around the ball.
* **Tightness factor** - how tight the knot turns are; the factor must be
  greater than zero. For the overhand knot, larger values make the knot
  deeper in 3D. For the Monkey's Fist, larger values spread the three coils
  wider around the ball and make the fist fuller.
* **Size** - the largest overall span of the knot in sketch units. The size
  must be greater than zero.
* **Open ends** - leave this box clear for a closed loop. Tick **Open ends
  (two free ends)** to cut the loop open at its seam and make an open cubic
  B-spline with two free ends.

Press **OK** to close the dialog and create the knot as one B-spline with its
control points, centred at the sketch origin in free space. The closed knot is
periodic; the open knot is not periodic and has two distinct ends. The knot
follows the sketch plane: on the XY plane it stands in 3D around the origin.
The new change is one undo step. Press **Cancel**, or `Escape`, to close the
dialog and leave the sketch unchanged. Starting another tool, making a new
selection or undoing outside the panel also closes the dialog.

A knot stays editable after creation. Select the knot B-spline and press
**3D Knot** again, or double-click the knot in the 3D view or in the element
list. The dialog opens as **Edit 3D Knot** with the current knot type, tightness
factor, size and open-ends state filled in. Press **OK** to update the same
B-spline in place as one undo step; its control point indices and B-spline
index stay the same. Press **Cancel**, or `Escape`, to leave the knot
unchanged. The knot values are saved in the document, so the knot stays
editable after saving and reloading.

### Constraints in the 3D view

Constraints show themselves while you work, in a layer drawn over the geometry:

| Constraint | What you see |
| --- | --- |
| Distance/Length | A dashed violet dimension line between the two points, a tick across each end, and the value (e.g. `18`) at the middle. A distance to the sketch origin is drawn the same way. |
| Angle | A dashed violet arc between the two arms of the corner, and the value (e.g. `90°`) just outside it. Two segments without a shared endpoint have no corner to draw it at, even when the solve makes their extensions meet, and a plane normal has no corner either, so those angles are shown only in the list. |
| Lock | A small teal box around each pinned point |
| Distance XY / XZ / YZ | A dashed drop line to the plane in a deeper shade of that plane's colour, with ticks where it lands; a point already on the plane gets a small cross there instead |
| Distance from sketch plane | A dashed violet drop line along the sketch normal to the point's foot on the sketch plane, with a small cross there; a point on the plane draws nothing, because the row already reads 0 |

The values are read live: drag a point and its dimension line, value and drop
lines all follow. Violet and teal are chosen to stand out from the amber
geometry, the plane colours (pale yellow, pale magenta and pale cyan) and the
light grey sketch plane, and to
stay readable on both a white and a dark 3D background. The marks belong to the
sketch, not to the selection, so they are not saved as geometry — they are
rebuilt from the constraint list every time the sketch is drawn.

### Constraints

| Constraint | Needs | What it enforces |
| --- | --- | --- |
| Coincident | 2 points, or 1 point and 1 segment, arc or circle | With two points, they become the same point. With a segment, the point stays on the segment's endless line. With an arc or a circle, the point stays on its circle, in its plane at its radius, and follows the circle when it moves or changes radius |
| On line | 1 point and 1 segment | The point stays on the segment's endless line, so it can slide past either end; this is the row Coincident adds for a point and a segment |
| On arc | 1 point and 1 arc | The point stays on the arc's supporting circle, in its plane at its radius; this is the row Coincident adds for a point and an arc, and the point can lie outside the drawn span |
| Distance/Length | 2 points, or 1 segment | 3D distance between the two points, or the length of the selected line |
| Lock | any points, segments, arcs and circles | Pins them where they are: a point itself, both ends of a segment, the start, middle and end of an arc, the centre and rim of a circle. Pressing **Lock** again on locked geometry unlocks it |
| Distance from sketch plane | 1 or more points, segments, arcs and circles | Signed distance from the sketch plane, along its normal, wherever the sketch was created: the global XY plane, or the plane of a selected face. Every selected point and every control point and end of a selected segment, arc or circle gets one row at the same signed distance: both ends of a segment, the start, middle and end of an arc, and the centre and rim points of a circle. 0 holds the points on the plane; a nonzero distance draws a drop line from each point to its foot on the plane |
| Align X / Y / Z | 2 points | Equal coordinate along that global axis |
| Symmetric | 3 points, 2 points and the origin, 2 points and a segment, 2 segments, or 2 points and a global axis | The first two points become symmetric about the third, which becomes their midpoint; with a segment, the two points mirror across its infinite line, with two segments the first line's ends mirror about the second, and with an X, Y or Z axis selected the two points mirror across that axis through the sketch plane origin |
| Parallel | 2 segments; a segment and a circle; two circles or arcs; or 1 circle or arc and an axis | The segments are parallel in space; a segment is parallel to the circle's plane, so both ends stay the same distance from it; the two plane normals are parallel; or the plane normal is along the axis |
| Perpendicular | 2 segments; a segment and an arc, or 2 arcs, that share a point or have ends joined by a Coincident; a segment and a circle; two circles or arcs that do not meet; or 1 circle or arc and an axis | The segments are perpendicular in space and, when the pair is otherwise on its own, their endless lines meet; at a joint the elements' tangents are square, so a segment runs along the arc's radius there; a segment and a circle's plane hold the segment along the plane normal, so its endless line pierces the plane and it can slide anywhere in it; otherwise the two plane normals are square to each other, or the plane normal is square to the axis |
| Angle | 2 segments, two circles or arcs, 1 circle or arc and an axis, or 1 radial construction line of a helix or spiral | The angle at the point the two segments' endless lines meet when the pair is otherwise on its own, between two plane normals, between the plane normal and the axis, or the clock angle of a radial construction line, in degrees |
| Clock angle | 1 radial construction line of a helix or spiral | The radial line points at the given o'clock position around the mother path tangent (or the spiral plane normal), from 0° to 360°: 0° is 12 o'clock, and the angle increases clockwise looking along the travel direction. Changing it keeps the helper radius and changes the helix turn fraction, so the pitch follows |
| Equal length | 2 or more segments, arcs, circles, or a mix with a segment | The elements have the same length: a segment's straight length, an arc's length along its curve, or a circle's circumference |
| Equal radius | 2 or more arcs, circles, or a mix of them | The elements have the same radius, so their diameters are equal too |
| Tangent | 2 segments, arcs, or one of each, that share a point or have ends joined by a Coincident; 3 or more segments and arcs in one contiguous chain; 2 lines that do not meet; a segment and a circle; a circle and an arc or circle | At a joint, the two leave it as one line: a segment runs along an arc's tangent there, and two segments straighten into one. A contiguous chain gets one Tangent row at every joint. Two lines with no joint come onto one endless line, each keeping its length, and the row reads `Collinear`. A line and a circle touch in the circle's plane; two circles touch outside or inside in one shared plane, which is free to pitch, roll and yaw with a drag; an arc turns to the circle's plane |
| Radius | 1 arc or circle | The arc or circle has this radius |
| Diameter | 1 arc or circle | The arc or circle has this diameter (twice its radius) |
| Distance XY | 1 or more points, segments, arcs and circles | Signed distance from the global XY plane (pale yellow) for every selected point and every control point and end of a selected segment, arc or circle |
| Distance XZ | 1 or more points, segments, arcs and circles | Signed distance from the global XZ plane (pale magenta) for every selected point and every control point and end of a selected segment, arc or circle |
| Distance YZ | 1 or more points, segments, arcs and circles | Signed distance from the global YZ plane (pale cyan) for every selected point and every control point and end of a selected segment, arc or circle |

`Distance XY`, `Distance XZ`, `Distance YZ` and `Distance from sketch plane`
take 0. A zero distance holds the points on that plane, so it is the way to pin
them to a global plane that is not the sketch plane, or to the sketch plane
itself. `Distance from sketch plane` measures along the sketch plane's own
normal, even when that plane is tilted: a positive value holds the points off
the plane on the side the normal points to, and a negative value on the other
side. A nonzero distance draws a dashed drop line from the point to its foot on
the plane, with a small cross there, so the gap reads at a glance.

These four buttons work on more than one selected point or element. The panel
asks once for one signed distance and holds every relevant point at it: the
selected points, both ends of a selected segment, the start, middle and end of
a selected arc, and the centre and rim points of a selected circle (including
extra rim points held on it). A point shared by several selected elements is
held once. Each point gets one row of the same plane distance, so asking again
changes those rows instead of adding a second measurement; the list shows one
row per point. Limiting a segment's two ends to one distance holds the whole
segment parallel to the plane. An arc or a circle drawn in another plane turns
rigidly about its centre so its plane is parallel to the measured plane,
keeping its radius and shape; a circle's stored plane normal and its extra rim
points turn with it. Limiting all its control points then holds the whole arc
or circle at that distance.

The **Lock** button also unlocks: press it on geometry that is already locked
and the Lock rows give up the selected points. A row that holds several points
keeps the others locked, so unlocking one end of a locked segment leaves the
other end held. A mixed selection locks its free points; but when every point
in the selection is already held (some by Lock rows and some by other
constraints, as after a fillet), pressing **Lock** unlocks the Lock rows.
Imported geometry arrives locked with these same Lock rows, so pressing
**Lock** on it unlocks it for editing; copy and paste still makes a free copy.

The point constraints also accept the **origin** as one of their points, so
`Coincident` between a point and the origin pins that point to the sketch
origin, and `Coincident` can also place the origin on a segment, arc or circle.

The `Coincident` button chooses its point form from the selection: two points
make them the same point, one point and one segment hold the point on the
segment's endless line, and one point with one arc or circle holds the point on
the arc's or circle's circle.  The constraint list names the last two forms
`On line` and `On arc`.  A point on an arc is held on the arc's supporting
circle, so it can lie outside the part the arc draws.  If two points and an
element are selected together, the button asks you to clear one side first; it
does not guess which form you meant.

`Angle` works between two segments whether or not they meet. Two that share a
point are measured at that corner. Two that do not share a point and are
otherwise on their own are moved until their endless lines cross, and the angle
is held at that crossing, so the constraint costs two degrees of freedom rather
than one. A pair already tied into other geometry keeps its offset and is held
to the angle only. The crossing is invisible and can lie past the ends of
either segment. An angle of 0° or 180° is the exception: parallel lines have no
single crossing point, so a pair that asks for one keeps its offset and is only
held to its direction. With an axis,
the same button measures a circle's or arc's plane
normal, not its rim: those rows read as `Angle C1 normal to the X axis = 30°`.
Two circles or arcs read as `Angle C1 normal to C2 = 30°`, and a mixed pair
turns the one picked first. A segment's direction runs from its first point to its second - the
way it was drawn - and the solver turns the lines rather than stretching them,
though a line whose length is dimensioned still follows its dimension. Because a
line has no arrow, an angle of 60° and one of 120° put the two lines in the same
relation, with one of them reversed; the solve goes the nearer way to the number
asked for. Two lines that lie in one plane turn in that plane, so a pair in the
  sketch plane stays flat and a pair in a tilted plane stays in it. A free
skew pair is first brought into one plane, which is exactly what makes its
extensions cross. A solve keeps its movement within ten times the
reach its constraints ask for, so a set of angles that cannot all hold reports
the conflict and leaves the geometry as it was, instead of dragging the sketch
away.

`Parallel` and `Perpendicular` have a stationary spot of their own - arms
exactly at right angles, or exactly in line - and the solver turns one arm a few
degrees to leave it, keeping both arms' lengths. `Perpendicular` also brings two
segments that do not share a point together, the way `Angle` does, so its lines
meet as well as square. A pair of constraints that contradict each other is
reported and the sketch is left alone.

`Perpendicular` also works between a segment and a circle. A circle has a
plane, and the segment is held square to it: the line runs along the plane
normal, so its endless line pierces the plane at a right angle. Only the
direction is held, so the line may slide anywhere in the plane - through the
centre, near the rim or far outside it - and along the normal too. Nothing ties
it to the centre or the rim, and it keeps its length; a `Distance` on that
length still wins. The row removes the two degrees of freedom the line's
heading had, and no more. It reads `Perpendicular S1 to the plane of C1`. A
line that starts exactly in the plane is turned five degrees toward the normal
before the solve, because the square relation has no slope there. An arc that
shares a point with the segment, or is joined to it by a Coincident, keeps the
joint rule above, so the joint still decides which part of the arc is square;
an arc with no joint is still refused, because turning its plane would move
geometry the user did not select.

`Parallel` also works between a segment and a circle. The line is held across
the circle's plane normal, so both of its ends stay the same signed distance
from the plane - one common offset, not necessarily zero. The line keeps its
length and may slide in the plane and along the normal. The row does not turn
the circle: its plane stays as drawn, so nothing in the row chooses the roll of
the circle around the line. The sketch has no handle for turning a circle's
plane yet. A line that starts exactly square to the plane is turned five
degrees across the normal before the solve, because the parallel relation has
no slope there. The row reads `Parallel S1 to the plane of C1`.

`Tangent` works on a joint, on two loose lines, or on a circle. At a joint,
select two segments, arcs, or one of each that share one point or have ends
joined by a Coincident, and press **Tangent**. The constraint holds the
directions there: a segment leaving an arc runs across the arc's radius, two
arcs leave with the same tangent, and two segments straighten into one line -
the way a path carries on, with the two arms pointing away from each other
rather than folding up.

A chain of three or more selected segments and arcs is accepted when the
selection is contiguous: each element meets the next at an end, either at a
shared point or through a Coincident. Press **Tangent** once and the panel adds
one row at every joint. The selection order does not matter, and an open chain
is read from one end to the other. A gap, a branch, or a circle in the
selection is refused, because a circle has no ends to join.

Two lines with no joint use the button's second purpose: they become
**collinear**, as the 2D sketcher's Tangent button makes them. The second line
turns to the first line's direction and slides across until both endless lines
are one line, and both lines keep their lengths. The row reads `Collinear S1,
S2` in the list. A locked end keeps its line in place, so the other line moves
instead; with a locked end on both lines the solve reports the conflict and
moves nothing. A pair tied into a chain still moves, because the row has to
reach the other line. A solve that cannot hold every row puts the geometry back
as it was.

A pair with a circle has no joint to use. A line and a circle: the line's
endless line lies in the circle's plane, and its distance from the centre is
the radius, so it touches the circle. A circle and an arc or a second circle:
their full circles touch in one shared plane, each reaching the contact along a
radius square to one common tangent line. That plane is not fixed: drag either
circle's points and the pair pitches, rolls and yaws as one, with the contact
still on both rims. The panel refuses two circles that face different ways,
because they have no one plane to share; draw them in the same plane first. The
contact may sit anywhere round the rim, so the pair stays free to roll round
one another. The panel picks the outside or inside relation nearest the current
geometry and writes it on the row, so a solve does not swap the two answers.
The constraint list writes `(inside)` when the two planes are one, which is
where the word holds. An `Angle` row on either circle still has its say: it
sets where that circle's plane points, and if that holds the two planes apart,
the Tangent has no one plane to share and the solve names the row as
unsatisfied instead of dropping the angle. An arc is measured as its whole
circle, so the touch point can be outside the part of the arc that is drawn; an
arc's plane is carried by its three points, so an arc turns to the circle's
plane to touch it.

Each segment keeps its length and a joint is held where it is, unless another
constraint asks for both to move: a `Distance` on a segment still wins, as it
does everywhere else. A free arc or circle may still be reshaped, so `Lock` it
or give it a `Radius` if its size must not change. A pair that has no joint and is not two lines - a segment and an arc,
or two arcs - has nothing to be tangent at, so the panel refuses it rather than
adding a constraint that could not act. A joint with a segment of no length or
an arc whose three points are in a line is refused for the same reason. If a drag ever
makes one of those, the status line says the Tangent cannot act rather than
counting it as satisfied.

A joint holds two conditions in space, because the two directions have to line
up in both of the axes across them. A line with a circle holds three: the line
lies in the circle's plane, and its distance from the centre is the radius. Two
circles hold three: both rims and both centres lie in one plane, so the centre
distance is fixed by the two radii. The contact may sit anywhere on the rim, so
the pair keeps one degree of freedom to roll round one another, and the shared
plane keeps two more: it pitches and yaws with a drag. A pair with an arc holds
the plane rule instead, because the arc turns into the circle's plane.
Where the solve has
no slope to follow - a segment aimed at an arc's centre, two arms at right
angles, a line through a circle's centre, two concentric circles - the solver
moves one element a little first, as it does for `Parallel`.

`Radius` and `Diameter` keep the size of one element: select one arc or one
circle and press either button. They are the same measurement, so pressing one
on an element that already has the other changes that row instead of adding a
second size. An arc's radius is the circle through its three points; a circle's
is what its plane shows, so a rim point dragged off the plane does not count.
The dialog offers the size the element has now, and accepting it solves the
sketch to the new number. A diameter is twice the radius. Either holds one
condition, so an arc loses one of its nine degrees of freedom and a circle one
of its six. An arc whose three points are in a line has no radius, and a circle
whose rim point sits on its centre has none either: the panel refuses such a
pair, and if a drag ever makes one the status line says the size cannot act.
The row reads `Radius A1 = 10` or `Diameter C2 = 25`, and it can be edited in
the list like a distance. An almost straight arc has a very long radius, and a
size far from the one it has moves the arc's middle point to the new height
before the solve, so a tenfold or a hundredfold change settles at once. A size
the chord is too short to express is not forced: the arc stays as it was, and
the status says the size cannot be reached. A distance, a plane distance, a
radius or a diameter counts as met within a millionth of its own value, so the
accuracy grows with the size.

`Equal length` holds two or more segments, arcs, circles, or a mix with a
segment to the same length. A segment's length is its straight length, an
arc's is the length along its curve from one end to the other through its
middle point, and a circle's is its circumference. The **Equal** button
chooses by the selection: any selection with a segment gets Equal length, so
a line and an arc are made the same length, if they can; two or more arcs or
circles with no segment get Equal radius. Select the elements and press
**Equal**; the row reads `Equal length S1, A1, C1` or `Equal radius A1, C1,
C2`. One row can name any number of elements, and each one after the first is
held to the first one's length or radius. The panel refuses a selection with a
segment of no length, an arc whose points are in a line, or a circle whose rim
point sits on its centre; a saved row that loses a length is reported instead
of passing as satisfied.

An `Equal length` row holds only the lengths: it does not put the elements in
one plane, make their planes parallel, or tie their centres together, and a
circle's stored plane stays as drawn. `Equal radius` holds only the sizes: an
arc or circle keeps its radius, and equal radii mean equal diameters, so a
`Radius` or `Diameter` row on any of them must agree with it. Elements that
already share a length or radius through an old row count as one group: if the
whole selection already shares it, the panel adds nothing and says so.
Otherwise the new row joins one element from each group, so no condition is
repeated. A saved `Equal length` row keeps the elements that stayed equal when
one of them is deleted, as long as two remain; a fillet keeps the staying
elements equal too and holds one staying segment at its length.

`Symmetric` is the 2D sketcher's point symmetry, in space: the first two
selected points become mirror images of each other about the third, which ends
up exactly halfway between them — all three coordinates, so the three points lie
in one line with the third in the middle. The point picked last is the symmetry
point, so select the two points to mirror first and the point between them last;
the **origin** can be the symmetry point as well (select the two points, then the
origin), which centres them on it. The origin is always taken as the point
between the two, whatever order it was picked in, so it cannot stand in for one
of the mirrored pair. The solve may move any of the three points to settle the
symmetry — `Lock` the two ends first to keep them where they are and let only the
middle point move — and it holds three coordinates, so a sketch with just this
constraint keeps three degrees of freedom fewer than it had.

The same button has the 2D sketcher's other form: select two points and a
segment, and the points become mirror images across the segment's line. Select
two segments instead and the first line's two ends are the pair, mirrored about
the second line; the order picked is the order used. The mirror is the whole
infinite line through the segment, not only the drawn part, and the symmetry
holds in space: the pair's midpoint lies on the line and the line joining the
pair is square to it. The row reads `Symmetric P1, P2 about line S3`. Unlike
the three-point form, either mirrored point may be the **origin**; the mirror
segment must have a length, and neither mirrored point may lie on the line,
because a point on the line is its own mirror. The solve may move the pair or
the line, so `Lock` what has to stay; the constraint holds three conditions, so
it removes three degrees of freedom.

With an **X**, **Y** or **Z** axis selected, select two points and press
**Symmetric**: the points mirror across that global axis line through the sketch
plane origin. The pair's midpoint lies on the axis and the line joining the pair
is square to it; the pair is free to move along the axis and to orbit it in
opposite positions. The row reads `Symmetric P1, P2 about the X axis`. Neither
mirrored point may lie on the axis (the origin lies on every axis), because a
point on the axis is its own mirror. As with the segment form, the constraint
holds three conditions, so it removes three degrees of freedom.

`Lock` works on whole elements as well as on points: a selected segment is held
by both of its ends, a selected arc by its start, middle and end, a selected
circle by its centre and its rim, so one press leaves that line or arc fully
constrained — and the sketch too, once nothing
else in it is free. Each element gets its own Lock, named after the element it
holds (`Lock S1` for a segment, `Lock A1` for an arc, `Lock C1` for a circle,
`Lock P3` for a point) so
it can be removed on its own, and an element that a Lock already holds is left alone:
pressing it again says so instead of pinning the same points twice. A Lock
holds points, but it does not keep a bare point behind when the segment or arc
it was put on is deleted: the automatic cleanup removes a point that only the
deleted element used, and the Lock goes with it.

The **Selected point** fields let you type exact coordinates for one selected
point; **Solve** re-runs the solver on demand, and any constraint in the list can
be removed again. The status line under the list reports the solve: how many
degrees of freedom are left, or that the sketch is fully constrained.

A distance, a plane distance, an angle, a radius or a diameter keeps its value
editable: select it in the list and press **Edit** (or double-click the row) and
the dialog offers the value it has now. Accepting re-solves the sketch, so the geometry follows the
new number — no need to delete the constraint and add it again. The points it
was put between stay as they are, so measuring between other points is still a
remove and add, and so are the constraints that hold no number to edit
(Coincident, Parallel, ...).

A plane distance is one measurement per point: pressing its button again for a
point that already has one changes that distance — the dialog offers the value
it has now, and a second, contradictory distance is not added. Two of them (5
and -5, say) would only average out, which drops the point back onto the plane
instead of moving it to the other side. Any duplicates a sketch already has go
when the distance is changed, from the button or from the list.

### Using the sketch in other workbenches

With the task panel closed the sketch behaves like any other Part feature in the
3D view: click a line and it is selected as `Edge1` (the n-th segment that has
an edge, followed by the arcs, then the circles, then the helices), click a point
and it is selected as `Vertex1` (the n-th point). Construction geometry has
no name there, because it is not part of the shape; it is picked in the task
panel instead. Both are highlighted in
the view and shown in the tree, and either can be used as a reference elsewhere
— attach a datum plane to one, measure it, map it into a 2D sketch, pipe along
it, and so on. While the task panel is open a click edits the sketch instead.

The selection lands on **`Sketch3D_Shape`**, the hidden Part feature every 3D
sketch carries as a mirror of itself (labelled *3D Sketch (shape)*, switched
invisible in the view). It exists because FreeCAD's own tools only accept a
`Part::Feature`, which the scripted sketch object is not: the Sketcher's
external geometry refuses everything else, so a selection of the sketch would be
unusable. The mirror has the same edges and vertices in element order, so the
same `Edge<n>`/`Vertex<n>` names, and it follows every edit; picking the sketch
in the tree or through `getSubObject` keeps working as before. When
`SingleWire` joins the sketch's own shape into one wire (see below), the mirror
keeps the compound, so those names still point at the same elements.

A click selects the element under the cursor, and `Ctrl`-click adds another one
to the selection; `Ctrl`-clicking an element that is already selected takes it
out again. Clicking empty space, or Esc, clears the selection as it always does.
The modifier is read the way the 2D Sketcher reads it, from Qt's own keyboard
state.

The selection is made when the mouse button is released, after FreeCAD's own
pointer pick has finished with the click: that pick finds nothing under the
cursor (the geometry is drawn by this addon, not by a Part view provider) and
would otherwise clear the selection again straight away. What was selected
before the click is remembered as well, so that clearing does not eat the
elements picked earlier — and if the clear arrives after the selection is made,
a short check puts it back.

Each segment is also addressable by name:

```python
>>> sketch.getSubObjects()                # ('Edge1', 'Edge2', ..., 'Vertex1', ...)
>>> sketch.getSubObject("Edge2").Length    # the second segment
>>> sketch.getSubObject("Vertex3").Point   # the third point
```

A segment whose two points meet has no line for OCC to make, so it carries no
edge and gets no `Edge` name: the segments after it keep the numbering their
edges really have, and the hidden mirror's shape leaves it out as well. Such a
sketch is still fully usable - the two points are simply one place to click.

#### Mapping the sketch into a 2D sketch

Select an edge or a point of the 3D sketch in the 3D view, open the 2D sketch,
and press **External geometry**: the element you picked is mapped, endpoints
included. That works because the click selects the sketch's hidden Part mirror
(see above), which is exactly the kind of object `SketchObject::addExternal`
accepts; the scripted sketch itself is refused with *Not able to add external
shape element …*.

Making the sketch itself a `Part::FeaturePython` was measured to work for the
external geometry too, but the C++ view provider which comes with that type
draws the shape itself and cannot host the Python scene that draws the live
sketch — assigning it crashed FreeCAD 1.2 — so the mirror is the way around it.
If you prefer, a **SubShapeBinder** of the sketch works as well: it is also a
Part feature; with `SingleWire` off it has one edge per segment and one vertex
per point.

#### One wire for a sweep

The **SingleWire** switch in the Data tab makes the sketch's `Shape` one wire
instead of a compound of separate edges. Tick it for a sweep along a complex
path: FreeCAD then has one curve to follow, not a set of edges.

The segments and arcs must form exactly one chain, open or closed, with no
branch: every joint joins exactly two of them, and every segment and arc is
part of the chain. A bare point is not an edge, so it does not appear in the
wire. A joint may be a sharp corner; the edges do not have to be tangent there.
A circle is a closed chain of its own, so it can be the only element of such a
sketch; it cannot join segments or arcs.

If the sketch does not meet those rules, it keeps its usual compound shape and
the `SingleWireStatus` row in the Data tab says why. A joint may be one shared
point or two points joined by a Coincident. Construction geometry does not
count.

When the one wire is made, the read-only `SingleWireLength` row in the Data tab
shows its total length, through all of its lines and arcs. It is 0 when
`SingleWire` is off or the elements do not form one wire.

With `SingleWire` on, a plain click on the sketch in the 3D view selects the
whole path, not one edge. The hidden mirror `Sketch3D_Shape` is selected as one
object, and a Part Sweep uses all of its edges. That saves the clicks that
selecting the chain edge by edge needs. `Ctrl+click` keeps the element pick, so
a line and its endpoint can still be selected together. The mirror still keeps
a compound shape with its edges in element order, so `Edge<n>` still names the
same element there; only the plain click is different.

A SubShapeBinder of the sketch gets the same rule. It has its own view provider,
so its edge pick arrives after FreeCAD's own click; the sketch view provider
watches that pick and puts the whole binder in its place. A plain click on the
binder is then one whole path, which is what a PartDesign AdditivePipe or
SubtractivePipe accepts as the spine. A `Ctrl+click` on the binder keeps the
single edge or point, so a selection of several elements still works. This applies to a binder made from the
sketch object in the tree, not from the mirror: make the binder from the sketch,
and make it after you set `SingleWire`, because a binder made before the change
may keep its old shape. An open chain binds as one wire. A closed chain binds as
a **Face** by default; set the binder's `MakeFace` property to false to keep one
closed wire.

A helix cannot join **SingleWire**. To sweep along a closed smooth helix,
select its `Edge<n>` and tick **Frenet** in the Part Sweep task panel.

#### Downgrade to child sub objects

The **Downgrade options:** group in the Data tab holds three mutually exclusive
checkboxes. Each checked option creates a hidden `Part::Feature` child for each
matching set of the sketch's visible geometry, shown in a tree under the sketch
and usable by other workbenches. Construction geometry is not part of a child's
shape. Checking one option clears the other two; clearing all options removes
the children and returns the sketch to its usual shape.

- **DowngradeToGroups**: one child for each rigid group, containing all of the
group's visible elements. Each element that is not in a group gets its own
child (for example, an ungrouped segment and each of its ungrouped points).
- **DowngradeToContiguous**: one child for each chain of segments and arcs
joined end to end by shared points or `Coincident` rows, as in `SingleWire`.
An orphaned element gets its own child. An element whose end meets a fork of
three or more element ends gets its own child too. Circles, ellipses,
B-splines, helices and loose points are not part of a segment/arc chain and
get their own children.
- **DowngradeToCoplanar**: one child for each set of elements lying in the same
plane, including a single planar circle, arc, ellipse or planar curve. Segments
that share a plane are grouped; skew segments stay separate. Elements that do
not lie in a common plane (such as a 3D helix or a non-planar B-spline) and
loose points not on a plane set get their own child.

## How it works

The sketch is an `App::FeaturePython` object with a `Shape` property of its own,
so it still has a normal `Part` shape (one edge per segment that has two
distinct points, one edge per arc, per circle and per helix, one vertex per
point) for pipes, sweeps, lofts and the rest of the Part workbench — or, with
`SingleWire` on, one wire through the segments and arcs. It is not a
`Part::FeaturePython` on purpose: that type comes with a C++ view provider
(`PartGui::ViewProviderPartExt`) which draws the shape itself and silently
ignores the Python scene a scripted view provider registers, so the sketch
geometry would never be drawn and the shape - stale until the next recompute -
would be all you see. That is exactly why a drag used to show nothing until the
mouse was released.

Because the geometry is drawn by the Python view provider and not by a Part view
provider, FreeCAD cannot pick it by itself. A left click in the 3D view (the same
`addEventCallbackPivy` hook the task panel uses) is turned into a selection by hand: the view provider finds the point, segment, arc or circle nearest the
click on screen and selects it as its `Edge<n>`/`Vertex<n>` name. The proxy implements `getSubObjects()` and `getSubObject()` as
well, which is how the rest of FreeCAD resolves `Sketch3D.Edge3` when the sketch
is used as a reference in another workbench.

```
Sketch3D/
├─ package.xml, Init.py, InitGui.py      addon metadata and entry points
├─ LICENSE-Code                          MIT licence
├─ Resources/Icons/*.svg                 workbench and command icons
├─ tests/*.py                            headless checks
└─ freecad/Sketch3D/
   ├─ __init__.py    package version and overview
   ├─ geometry.py    pure maths: plane basis, ray/plane picking, 2D hit tests
   ├─ helix.py       pure maths: path frames, helix and spiral sampling, pitch
   ├─ solver.py      the constraint solver (numpy, damped least squares)
   ├─ quantity.py    unit suffixes and the dimension dialog
   ├─ expressions.py named constraints and expression links
   ├─ core.py        document object, editing API, solve-and-report
   ├─ nodes.py       the coin scene: plane, grid, origin, points, segments,
   │                 arcs, circles, helices and spirals
   ├─ viewprovider.py drawing and selection highlighting
   ├─ taskpanel.py   the editing panel and its mouse/keyboard picking
   ├─ helixdialog.py the Helix/Spiral dialog
   ├─ commands.py    create/edit, constraint and plane commands
   └─ init_gui.py    workbench registration
```

Notes on the design:

- **Constraints are residual equations on the point coordinates**, so the solver
  is just a least-squares problem over all three coordinates at once. A
  minimum-norm Gauss-Newton step means an under-constrained sketch moves as
  little as possible instead of jumping around, and a genuinely over-constrained
  sketch reports which constraints cannot hold instead of silently distorting
  geometry.
- **Picking is done by the addon, not by FreeCAD's sub-element selection**: a
  click is projected onto the sketch plane with a ray/depth intersection
  (`view.getPoint`, camera position or view direction), and points, segments,
  arcs and circles are hit-tested in screen space (`view.getPointOnScreen`). No Draft, no
  `Gui.Snapper`, no monkey-patching, and it works the same on any FreeCAD build.
- **The camera is never constrained**, so the navigation cube always works; if
  the plane happens to be edge-on the panel says so instead of guessing where
  the click went.
- **The sketch is the view provider's one display mode**: `getDisplayModes`
  names it, and `attach` hands the scene over with `addDisplayMode`, so FreeCAD
  draws it, follows the object's `Visibility` and gives the tree an eye that
  matches - hiding the sketch from the tree really hides it. A view provider
  with no display mode has nothing to switch on, which is why the eye used to
  stay crossed however visible the sketch was. The node is registered
  unpickable, so a click is still turned into a selection of the hidden shape by
  the addon's own hit-testing.
- **The working plane is a grid and an outline, not a filled face**: Coin's
  material transparency is damped in FreeCAD's viewer, so even
  `transparency = 1.0` still paints at roughly half opacity and a tinted face
  keeps hiding the geometry behind it. The grid, the outline and the origin
  triad are see-through, so nothing behind the plane is hidden; the `PlaneColor`
  view property colours the outline.
- **The sketch origin is a constraint reference** (`refs` may contain
  `core.ORIGIN`, i.e. `-1`). The solver resolves that index to the fixed plane
  origin instead of a point, so the usual point constraints work against it
  without adding a variable or ever moving it.
- **A drag consumes its own mouse events** (`SoEventCallback.setHandled()`).
  Otherwise FreeCAD starts its own selection box on the same left-button press
  and then keeps the mouse motion for itself, which is what stops a preview
  from ever reaching the sketch.
- **The drag update runs from a zero-delay timer**, not from inside Coin's event
  handling, where a repaint request can be dropped.
- **The drag repaints the view with `view.redraw()`**, which is the only call
  that makes FreeCAD's 3D view paint. FreeCAD 1.x draws the view into a
  `QOpenGLWidget`, so Coin rendering and Qt painting are two separate steps:
  measured in a real GUI session, `getSoRenderManager().scheduleRedraw()`,
  `render()` and `Gui.updateGui()` each produce **zero** paint events, while
  `view.redraw()` produces one — even with the mouse button held down. Calling
  `render()` first and never reaching `redraw()` is what made a drag look frozen
  while the scene had already changed.
- **A drag does not rebuild the plane or grid**: `SketchNodes` keeps a signature
  of the plane parameters and only redraws the plane when it actually changes,
  so a drag only touches the point, segment and highlight nodes.
- **One drag moves a list of points by one shared offset**, which is why a
  point drag and a segment drag are the same code: the press is turned into a
  hit on a camera-facing plane through the geometry (through the midpoint for a
  segment), and the offset between that hit and the current hit is added to
  every dragged point. A segment therefore keeps its length and its direction.
- **Dragging uses the view plane, not the sketch plane**: the cursor ray is
  intersected with the plane through the point that faces the camera, so the
  point keeps its depth along the view direction and only moves in the two
  screen axes. That is the same idea as drawing a freehand B-spline in the
  Curves workbench, and it is why rotating the view is how you reach Z.
- The constraint list is stored as a `PropertyPythonObject`, so it is saved with
  the document and survives a reload.

## Tests

The parts below the GUI are checked headlessly, using FreeCAD's own interpreter.
Run these commands from the `Sketch3D` folder:

```bash
"<FreeCAD install>/bin/FreeCADCmd.exe" tests/test_core_math.py
"<FreeCAD install>/bin/FreeCADCmd.exe" tests/test_document.py
"<FreeCAD install>/bin/FreeCADCmd.exe" tests/test_panel_headless.py
```

On Windows, for example, `<FreeCAD install>` is `C:\Program Files\FreeCAD 1.2`
or `C:\Program Files\FreeCAD 26.3`. All three checks pass on FreeCAD 1.2
(OpenCASCADE 7.8.1) and FreeCAD 26.3 (OpenCASCADE 8.0.2).

`test_document.py` covers the object, deletions, the circle and helix geometry
and their `Edge` numbering, the over-constrained report and a save/reload round
trip; `test_panel_headless.py` drives the real task panel through a fake
orthographic view to exercise picking, adding geometry, selecting and applying
constraints, and the Helix/Spiral dialog and edit flow.

The tree's visibility eye comes from FreeCAD's own view provider, which the
headless tests cannot see: after touching the view provider, open a sketch and
check that its row shows an open eye, and that clicking the eye hides the
drawing and crosses it out again.

## Known limitations

- An `Angle` of 0° or 180° between segments that do not share a point holds
  their directions parallel but leaves their offset as it is: parallel lines do
  not cross unless they lie on one another.
- An `Angle` or `Perpendicular` brings two segments to one point only when the
  pair is otherwise on its own. A pair already tied into other geometry keeps
  its offset, so a chain of angles is not forced into a loop; the status line
  says which happened when the constraint is added.
- The solver is numerical, not symbolic, and the degrees of freedom behind
  "fully constrained" are counted locally: the rank of the constraint equations
  at the current geometry. A sketch sitting exactly on a singular spot can be
  counted as freer than it is. A `Parallel` between arms exactly at right
  angles, a `Perpendicular` between arms exactly in line, and an `Angle`
  starting exactly in line are all stationary points: the solver turns one line
  a little so it can leave them (a hundredth of a degree for an `Angle`, five
  degrees for a `Parallel` or `Perpendicular`), but the count at that first spot
  is still the singular one. An `Angle` already exactly at its target of 0° or
  180° is counted the same way until one of the two is nudged.
- No B-spline drawing tool, trim or dimension-driven editing in the 3D view:
  points, straight segments, arcs and circles are drawn there, while imported
  B-splines arrive as real B-spline curves with fixed knots and weights. A
  B-spline has no tangent, curvature or radius constraint of its own; its
  control poles are constrained as points. The **Arc 3P** tool draws a three-point
  arc and the **Centre Arc** tool draws one from a centre and two rims; a fillet
  makes one at a corner, and either is a real `Part.Arc` edge; the
  **Circle** tool draws a two-point circle, a real `Part.Circle` edge. An arc
  keeps no points of its own beyond the ones it runs through; a circle keeps
  one extra control point a quarter turn round its rim, held there by its
  OnCircle row. Both move with their points; a `Radius` or `Diameter` holds
  their size, and either can be selected, locked and deleted.
- There is no ellipse drawing tool and no radius or centre constraint for an
  ellipse yet. Ellipses come from non-uniform scaling of a grouped circle or
  arc; they can be selected, moved with their group, toggled as construction,
  copied and deleted. Scaling refuses a group with a member constraint or
  locked geometry, and factors must be greater than zero.
- A circle's plane is fixed when it is drawn. Its three control points - the
  centre, the rim point and a point a quarter turn round the rim - show that
  plane in space, but moving them does not turn it: an `Angle` row turns a
  circle, and a Tangent pair pitches its shared plane with a drag. Its radius is
  the distance to its rim point, which a `Radius` or `Diameter` holds.
- A Tangent joins two elements at a joint or on a circle, adds one row at
  every joint of a contiguous chain of segments and arcs, and makes two lines
  with no joint collinear. A remote arc is
  measured as its whole circle, so its touch point can be outside the drawn
  part. Two circles touch in one shared plane, and that plane turns with a drag
  on either circle's points; two drawn in different planes are refused, so
  draw them in one plane first. An arc turns to the circle's plane. A free arc
  or circle may be reshaped by a solve - `Lock` it or give it a `Radius`.
  A segment-and-arc pair with no joint is refused.
- Segments are individual, not wires: branching is allowed, chains are not
  merged into a single `Part.Wire`.
- Constraint toolbar buttons work on the current selection only; there is no
  constraint icon overlay drawn in the 3D view.
- A selection is a list of element indices, and an undo or a redo made elsewhere
  renumbers them: a selection made before one can name a different element than
  the one that was picked. Click the elements again after such an undo before
  dragging or deleting them.
- In the three-point Symmetric form the sketch origin can only be the point in
  the middle, not one of the two mirrored points: it is read as the symmetry
  point whenever it is selected, whatever order it was picked in. In the
  two-point segment form the origin can be either of the mirrored pair. In the
  axis form the origin cannot be selected, because it lies on every axis.
- Construction geometry is scaffolding and stays out of the sketch's `Shape`, as
  in the 2D sketcher, but it has no `Edge<n>`/`Vertex<n>` name for other
  workbenches because those names are the shape's edges and vertices. The panel
  picks it, so it can still be selected, constrained and toggled back.
- A helix mother path must be one contiguous chain of segments and arcs, open
  or a circuit, or one circle. A closed helix needs a circuit or one circle,
  the same start and end radius and condition, and a turn count that closes the
  curve; its pitch is locked to those turn counts. Its one radius and one clock
  angle can use expressions, but its pitch fields cannot. A closed helix with a
  smooth seam is a periodic C2 B-spline; a
  closed helix with a sharp seam corner keeps its corner. A helix is stored as
  a sampled `Part.BSplineCurve` edge, so it is a real curve in the shape but not
  an analytic helix primitive; the sampling is capped at 8192 points and 200
  turns.
- A helix is edited through its dialog, its helper points and its radial
  construction lines; dragging an ungrouped helix curve itself does not move
  it. Dragging a grouped helix or spiral curve moves its whole group. A
  `ClockAngle` row holds the direction of a radial line, so dragging that
  helper radially changes the radius while dragging it around the clock snaps
  it to the constrained angle.
- A helix or spiral joins a rigid group with its helper points, radial helper
  lines and mother path or centre. Double-clicking a grouped helix or spiral
  selects the whole group; double-clicking an ungrouped one opens its dialog.
  A group dragged from the panel translates with the cursor; rotations and
  tilts of a free group come from its constraints and from solving against
  constrained members.

## License

MIT for the code, see `LICENSE-Code`. Icons borrowed from FreeCAD's Sketcher
workbench keep their FreeCAD LGPL2+ metadata and license; the addon's own
icons use the same MIT license as the code.
