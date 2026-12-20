"""Sketch3D: an editable, constrainable sketch in three dimensions for FreeCAD.

Unlike ``Sketcher::SketchObject``, which is tied to one 2D plane, this sketch
stores free points in space and solves its constraints in 3D, so points can be
pushed off the sketch plane by constraints, distances are true 3D distances and
the 3D view (navigation cube included) stays usable while editing.

The package is split so most of it can be tested without a GUI:

``geometry``    pure maths used for plane picking and screen-space hit testing
``solver``      the constraint solver (numpy only)
``core``        the ``App::FeaturePython`` document object and editing API
``nodes``       the coin scene graph (pivy only)
``viewprovider``/``taskpanel``/``commands``/``init_gui``
                the GUI layer, imported only by FreeCAD's GUI startup
"""

__version__ = "0.16.0"
