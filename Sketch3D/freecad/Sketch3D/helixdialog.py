"""The Helix/Spiral dialog.

Three boxes share one dialog:

* a point spiral from one point or the sketch origin;
* a helix along an open chain of segments and arcs;
* a closed loop helix along a closed circuit or one circle.

The box validates through a callback supplied by the panel, so the same checks
drive the live preview and the OK button.  A second callback supplies the three
computed pitch values (Average, Minimum and Maximum) of the current candidate,
so editing one pitch field fills in the other two.
"""

from __future__ import annotations

import math
import os

from . import quantity

try:  # FreeCAD 1.1+ ships Qt6; 1.0 and older ship Qt5.
    from PySide6 import QtCore, QtGui, QtWidgets
except ImportError:  # pragma: no cover - depends on the FreeCAD build
    from PySide2 import QtCore, QtGui, QtWidgets

#: Helix/spiral values that can be driven by expressions.
EXPRESSION_FIELDS = (
    "pitch",
    "start_radius",
    "end_radius",
    "start_clock",
    "turns",
)

#: Expression fields measured as an angle.
ANGLE_FIELDS = ("start_clock", "end_clock")

#: Expression fields measured as a plain dimensionless number.
NUMBER_FIELDS = ("turns",)

FIELD_LABELS = {
    "pitch": "Pitch",
    "start_radius": "Start radius",
    "end_radius": "End radius",
    "start_clock": "Clock angle",
    "turns": "Turns",
}

FIELD_UNITS = {
    "pitch": "mm",
    "start_radius": "mm",
    "end_radius": "mm",
    "start_clock": "deg",
    "turns": "",
}

PITCH_MODES = ("Average", "Minimum", "Maximum")

PITCH_MODE_TIPS = {
    "Average": (
        "Set the pitch to the average gap between matching points on "
        "neighbouring turns"
    ),
    "Minimum": (
        "Set the pitch to the smallest gap between matching points on "
        "neighbouring turns"
    ),
    "Maximum": (
        "Set the pitch to the largest gap between matching points on "
        "neighbouring turns"
    ),
}

CONDITION_TIPS = {
    "Free": "Natural end: the helix keeps its own turn rate",
    "Parallel": (
        "End tangent parallel to the mother line, keeping the radius; the "
        "turn rate and radius derivative ease to zero at the end"
    ),
    "Continuous": (
        "End on the mother line with matching tangent; the radius is 0 and "
        "the turn rate and radius derivative ease to zero at the end"
    ),
}


class PitchSpinBox(QtWidgets.QDoubleSpinBox):
    """A pitch spin box whose arrows can step to computed values."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.step_callback = None

    def stepBy(self, steps):
        callback = self.step_callback
        if callable(callback):
            try:
                if callback(self, int(steps)):
                    return
            except Exception:  # pragma: no cover - defensive
                pass
        super().stepBy(steps)


class HelixDialog(QtWidgets.QDialog):
    """Edit the values of a point spiral, an open path helix or a closed one."""

    def __init__(self, parent, title, params, options=None, validate=None):
        super().__init__(parent)
        self.setWindowTitle(str(title))
        self._options = dict(options or {})
        self._validate = validate
        self._action = "cancel"
        self._updating = False
        self._scenario = self._resolve_scenario(params)
        self._kind = "spiral" if self._scenario == "spiral" else "path"
        self._expressions = {field: "" for field in EXPRESSION_FIELDS}
        self._expression_values = {}
        self._expression_errors = {}
        self._expression_widgets = {}
        self._expression_dialog_open = False
        self._suggestions = tuple(
            str(item)
            for item in (self._options.get("expression_suggestions") or ())
            if str(item)
        )
        self._pitch_spins = {}
        self._pitch_mode = "Average"
        self._base_turns = 1
        self._turns = None
        self._turn_drive = False
        self._hold_turns = False
        self._clock_drive = False
        self._shown_clocks = {"start": 0.0, "end": 0.0}
        self._hidden_conditions = ("Free", "Free")
        self._build_ui()
        self.set_values(params)
        self.resize(540, 430)

    # -- scenario --------------------------------------------------------------

    def _resolve_scenario(self, params):
        explicit = str(self._options.get("scenario") or "")
        if explicit in ("spiral", "open_path", "closed_path"):
            return explicit
        params = params if isinstance(params, dict) else {}
        kind = str(self._options.get("kind") or params.get("kind") or "path")
        if kind == "spiral":
            return "spiral"
        if self._options.get("can_close") or params.get("closed"):
            return "closed_path"
        return "open_path"

    def _allowed_fields(self):
        if self._scenario == "closed_path":
            return ("start_radius", "start_clock", "turns")
        if self._scenario == "spiral":
            return ("pitch", "start_radius", "end_radius", "turns")
        return ("pitch", "start_radius", "end_radius", "turns")

    def _notice_text(self):
        override = str(self._options.get("notice_text") or "")
        if override:
            return override
        if self._scenario == "spiral":
            return "You are creating a point spiral."
        if self._scenario == "closed_path":
            return (
                "The selected path is closed. You are creating a closed loop "
                "helix."
            )
        return ""

    # -- construction ----------------------------------------------------------

    def _make_spin(self, minimum, maximum, step=1.0):
        spin = QtWidgets.QDoubleSpinBox()
        spin.setRange(float(minimum), float(maximum))
        spin.setDecimals(6)
        spin.setSingleStep(float(step))
        return spin

    def _build_ui(self):
        layout = QtWidgets.QVBoxLayout(self)
        notice_text = self._notice_text()
        self.notice_label = QtWidgets.QLabel(notice_text)
        self.notice_label.setWordWrap(True)
        self.notice_label.setStyleSheet("font-weight: bold;")
        self.notice_label.setVisible(bool(notice_text))
        layout.addWidget(self.notice_label)

        source_text = str(self._options.get("source_text") or "")
        self.source_label = QtWidgets.QLabel(source_text)
        self.source_label.setWordWrap(True)
        self.source_label.setVisible(bool(source_text))
        layout.addWidget(self.source_label)

        form = QtWidgets.QFormLayout()
        self._form = form

        self.hand_combo = QtWidgets.QComboBox()
        self.hand_combo.addItems(["Right", "Left"])
        self.hand_combo.setToolTip(
            "Right hand follows the right-hand rule around the travel "
            "direction; Left hand turns the other way"
        )
        form.addRow(QtWidgets.QLabel("Hand"), self.hand_combo)

        if self._scenario == "spiral":
            self._build_spiral_box(form)
        elif self._scenario == "closed_path":
            self._build_closed_box(form)
        else:
            self._build_open_box(form)

        layout.addLayout(form)

        self.error_label = QtWidgets.QLabel("")
        self.error_label.setWordWrap(True)
        layout.addWidget(self.error_label)

        buttons = QtWidgets.QHBoxLayout()
        self.repick_button = None
        if self._options.get("can_repick"):
            self.repick_button = QtWidgets.QPushButton(
                str(self._options.get("repick_label") or "Re-pick...")
            )
            self.repick_button.setToolTip(
                "Close this dialog, pick the new mother line or centre in the "
                "view, then press Helix/Spiral again"
            )
            self.repick_button.clicked.connect(self._repick)
            buttons.addWidget(self.repick_button)
        buttons.addStretch(1)
        self.button_box = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.StandardButton.Ok
            | QtWidgets.QDialogButtonBox.StandardButton.Cancel
        )
        self.ok_button = self.button_box.button(
            QtWidgets.QDialogButtonBox.StandardButton.Ok
        )
        self.button_box.accepted.connect(self._accept)
        self.button_box.rejected.connect(self._reject)
        buttons.addWidget(self.button_box)
        layout.addLayout(buttons)

        self.hand_combo.currentIndexChanged.connect(self._parameter_edited)

    def _build_spiral_box(self, form):
        self._spiral_pitch_spin = self._make_spin(1e-6, 1e9)
        self._add_numeric_row(
            form,
            "pitch",
            "Pitch (mm)",
            self._spiral_pitch_spin,
            "Distance between matching points on neighbouring turns",
        )
        self._spiral_pitch_spin.valueChanged.connect(
            lambda _value: self._pitch_edited("Average")
        )

        self._add_turns_row(
            form,
            0.001,
            "Number of turns, computed from the pitch, start radius and end "
            "radius. Type a value to set the turns and update the pitch. "
            "Disabled while a pitch expression sets the pitch.",
        )

        self.start_radius_spin = self._make_spin(0.0, 1e9)
        self._add_numeric_row(
            form,
            "start_radius",
            "Start radius (mm)",
            self.start_radius_spin,
            "Distance from the spiral centre to the spiral start point",
        )
        self.start_radius_spin.valueChanged.connect(self._changed)

        self.end_radius_spin = self._make_spin(0.0, 1e9)
        self._add_numeric_row(
            form,
            "end_radius",
            "End radius (mm)",
            self.end_radius_spin,
            "Distance from the spiral centre to the spiral end point",
        )
        self.end_radius_spin.valueChanged.connect(self._changed)

    def _build_open_box(self, form):
        self.pitch_group = QtWidgets.QGroupBox("Pitch measured between turns")
        pitch_form = QtWidgets.QFormLayout(self.pitch_group)
        for name in PITCH_MODES:
            spin = PitchSpinBox()
            spin.setRange(1e-6, 1e9)
            spin.setDecimals(6)
            spin.setSingleStep(1.0)
            spin.setToolTip(PITCH_MODE_TIPS[name])
            suffix = None if name == "Average" else name
            button = self._expression_button("pitch", suffix=suffix, mode=name)
            row = QtWidgets.QHBoxLayout()
            row.addWidget(spin, 1)
            row.addWidget(button)
            pitch_form.addRow(QtWidgets.QLabel(name + " (mm)"), row)
            self._pitch_spins[name] = spin
            setattr(self, name.lower() + "_pitch_spin", spin)
            setattr(self, name.lower() + "_pitch_expression_button", button)
            spin.valueChanged.connect(
                lambda _value, mode=name: self._pitch_edited(mode)
            )
        self.pitch_expression_button = self.average_pitch_expression_button
        self._make_expression_status(pitch_form, "pitch")
        form.addRow(self.pitch_group)

        self._add_turns_row(
            form,
            1.0,
            "Number of turns, computed from the pitch. Type a value to set "
            "the turns and update the pitch. Disabled while a pitch "
            "expression sets the pitch.",
        )

        self.lock_clocks_checkbox = QtWidgets.QCheckBox(
            "Lock start and end clock angles and pitch"
        )
        self.lock_clocks_checkbox.setToolTip(
            "Keep the start clock angle, end clock angle and pitch locked "
            "together. Changing one clock angle rolls the helix around the "
            "mother line and moves both ends. Clear this option to set both "
            "clock angles from 0 to 360 degrees and let the pitch follow."
        )
        self.lock_clocks_checkbox.toggled.connect(self._lock_toggled)
        form.addRow(self.lock_clocks_checkbox)

        self.start_clock_spin = self._make_spin(0.0, 360.0)
        self.start_clock_spin.setToolTip(
            "Start clock angle in degrees, 0 at 12 o'clock, clockwise looking "
            "along the path"
        )
        form.addRow(
            QtWidgets.QLabel("Start clock angle (deg)"), self.start_clock_spin
        )
        self.start_clock_spin.valueChanged.connect(
            lambda _value: self._clock_edited("start")
        )

        self.end_clock_spin = self._make_spin(0.0, 360.0)
        self.end_clock_spin.setToolTip(
            "End clock angle in degrees, 0 at 12 o'clock, clockwise looking "
            "along the path"
        )
        form.addRow(
            QtWidgets.QLabel("End clock angle (deg)"), self.end_clock_spin
        )
        self.end_clock_spin.valueChanged.connect(
            lambda _value: self._clock_edited("end")
        )

        self.start_radius_spin = self._make_spin(0.0, 1e9)
        self._add_numeric_row(
            form,
            "start_radius",
            "Start radius (mm)",
            self.start_radius_spin,
            "Distance from the mother line to the helix start point",
        )
        self.start_radius_spin.valueChanged.connect(self._parameter_edited)

        self.end_radius_spin = self._make_spin(0.0, 1e9)
        self._add_numeric_row(
            form,
            "end_radius",
            "End radius (mm)",
            self.end_radius_spin,
            "Distance from the mother line to the helix end point",
        )
        self.end_radius_spin.valueChanged.connect(self._parameter_edited)

        self.start_condition_label = QtWidgets.QLabel("Start condition")
        self.start_condition_combo = QtWidgets.QComboBox()
        self.start_condition_combo.addItems(["Free", "Parallel", "Continuous"])
        for name, tip in CONDITION_TIPS.items():
            self.start_condition_combo.setItemData(
                self.start_condition_combo.findText(name),
                tip,
                QtCore.Qt.ToolTipRole,
            )
        form.addRow(self.start_condition_label, self.start_condition_combo)
        self.start_condition_combo.currentIndexChanged.connect(
            self._parameter_edited
        )

        self.end_condition_label = QtWidgets.QLabel("End condition")
        self.end_condition_combo = QtWidgets.QComboBox()
        self.end_condition_combo.addItems(["Free", "Parallel", "Continuous"])
        for name, tip in CONDITION_TIPS.items():
            self.end_condition_combo.setItemData(
                self.end_condition_combo.findText(name),
                tip,
                QtCore.Qt.ToolTipRole,
            )
        form.addRow(self.end_condition_label, self.end_condition_combo)
        self.end_condition_combo.currentIndexChanged.connect(
            self._parameter_edited
        )

    def _build_closed_box(self, form):
        self.pitch_group = QtWidgets.QGroupBox("Pitch measured between turns")
        pitch_form = QtWidgets.QFormLayout(self.pitch_group)
        for name in PITCH_MODES:
            spin = PitchSpinBox()
            spin.setRange(1e-6, 1e9)
            spin.setDecimals(6)
            spin.setSingleStep(1.0)
            spin.setToolTip(
                PITCH_MODE_TIPS[name]
                + ". Use the up and down arrows to step to the next available "
                "closed pitch value."
            )
            spin.step_callback = (
                lambda box, steps, mode=name: self._step_closed_pitch(
                    box, steps, mode
                )
            )
            pitch_form.addRow(QtWidgets.QLabel(name + " (mm)"), spin)
            self._pitch_spins[name] = spin
            setattr(self, name.lower() + "_pitch_spin", spin)
            spin.valueChanged.connect(
                lambda _value, mode=name: self._pitch_edited(mode)
            )
        form.addRow(self.pitch_group)

        self._add_turns_row(
            form,
            1.0,
            "Number of turns, computed from the closed pitch. Type a value to "
            "snap to the nearest closed turn count and update the pitch.",
        )

        self.radius_spin = self._make_spin(0.0, 1e9)
        self._add_numeric_row(
            form,
            "start_radius",
            "Radius (mm)",
            self.radius_spin,
            "Distance from the mother line to the helix",
        )
        self.radius_spin.valueChanged.connect(self._changed)
        self.radius_expression_button = self.start_radius_expression_button
        self.radius_expression_label = self.start_radius_expression_label
        self.radius_clear_button = self.start_radius_clear_button

        self.clock_angle_spin = self._make_spin(0.0, 360.0)
        self._add_numeric_row(
            form,
            "start_clock",
            "Clock angle (deg)",
            self.clock_angle_spin,
            "Clock angle in degrees, 0 at 12 o'clock, clockwise looking "
            "along the path",
        )
        self.clock_angle_spin.valueChanged.connect(self._changed)
        self.clock_angle_expression_button = self.start_clock_expression_button
        self.clock_angle_expression_label = self.start_clock_expression_label
        self.clock_angle_clear_button = self.start_clock_clear_button

    # -- expression fields -----------------------------------------------------

    def _expression_button(self, field, suffix=None, mode=None):
        button = QtWidgets.QPushButton("fx", self)
        name = "helixExpressionButton_" + field
        if suffix:
            name += "_" + str(suffix)
        button.setObjectName(name)
        button.setToolTip(
            "Open the expression editor for {} (formula editor)".format(
                FIELD_LABELS[field].lower()
            )
        )
        button.setFixedWidth(34)
        icon_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
            "Resources",
            "Icons",
            "Sketch3DExpression.svg",
        )
        if os.path.exists(icon_path):
            try:
                button.setIcon(QtGui.QIcon(icon_path))
            except Exception:  # pragma: no cover - defensive
                pass
        button.clicked.connect(
            lambda _checked=False, field_name=field, pitch_mode=mode: (
                self._open_expression_editor(field_name, mode=pitch_mode)
            )
        )
        return button

    def _make_expression_status(self, form, field):
        label = QtWidgets.QLabel(self)
        label.setObjectName("helixExpressionLabel_" + field)
        label.setWordWrap(True)
        clear = QtWidgets.QPushButton("Clear expression", self)
        clear.setObjectName("helixClearExpression_" + field)
        clear.setToolTip("Remove the expression and type a plain value again")
        clear.clicked.connect(
            lambda _checked=False, name=field: self._clear_expression(name)
        )
        widget = QtWidgets.QWidget(self)
        expr_row = QtWidgets.QHBoxLayout(widget)
        expr_row.setContentsMargins(0, 0, 0, 0)
        expr_row.addWidget(label, 1)
        expr_row.addWidget(clear)
        widget.hide()
        form.addRow(widget)
        setattr(self, field + "_expression_label", label)
        setattr(self, field + "_clear_button", clear)
        self._expression_widgets[field] = widget
        return widget

    def _add_turns_row(self, form, minimum, tooltip):
        self.turns_spin = self._make_spin(minimum, 200.0)
        self.turns_spin.setToolTip(tooltip)
        self.turns_spin.setKeyboardTracking(False)
        button = self._expression_button("turns")
        row = QtWidgets.QHBoxLayout()
        row.addWidget(self.turns_spin, 1)
        row.addWidget(button)
        form.addRow(QtWidgets.QLabel("Turns"), row)
        self._make_expression_status(form, "turns")
        self.turns_expression_button = button
        self.turns_spin.valueChanged.connect(self._turns_edited)
        return self.turns_spin

    def _add_numeric_row(self, form, field, label_text, spin, tooltip):
        spin.setToolTip(tooltip)
        button = self._expression_button(field)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(spin, 1)
        row.addWidget(button)
        form.addRow(QtWidgets.QLabel(label_text), row)
        self._make_expression_status(form, field)
        setattr(self, field + "_expression_button", button)
        return spin

    @property
    def pitch_spin(self):
        if self._scenario == "spiral":
            return self._spiral_pitch_spin
        return self._pitch_spins.get(
            self._pitch_mode, self._pitch_spins.get("Average")
        )

    def _spin_for(self, field):
        if field == "pitch":
            return self.pitch_spin
        if field == "start_radius":
            if self._scenario == "closed_path":
                return self.radius_spin
            return self.start_radius_spin
        if field == "end_radius":
            return self.end_radius_spin
        if field == "start_clock":
            if self._scenario == "closed_path":
                return self.clock_angle_spin
            return self.start_clock_spin
        if field == "end_clock":
            return self.end_clock_spin
        if field == "turns":
            return self.turns_spin
        raise KeyError(field)

    def _evaluate_expression(self, field, text):
        evaluator = self._options.get("expression_evaluator")
        if callable(evaluator):
            return float(evaluator(field, text))
        raw = str(text or "").strip()
        if raw.startswith("="):
            raw = raw[1:].strip()
        if not raw:
            raise ValueError("Enter an expression.")
        if field in ANGLE_FIELDS:
            value, _unit = quantity.parse_value(raw, "Angle")
            value = float(value)
            if not math.isfinite(value) or value < -1e-9 or value > 360.0 + 1e-9:
                raise ValueError("A clock angle has to be from 0 to 360 degrees.")
            return max(0.0, min(360.0, value))
        if field in NUMBER_FIELDS:
            value = quantity.parse_number(raw)
            if not math.isfinite(value):
                raise ValueError("Enter a finite value.")
            if value <= 1e-9:
                raise ValueError("The number of turns must be greater than zero.")
            if value > 200.0 + 1e-9:
                raise ValueError("The number of turns must be 200 or less.")
            if self._scenario == "spiral":
                if value < 0.001 - 1e-9:
                    raise ValueError("A flat spiral needs at least 0.001 turns.")
            elif self._scenario == "closed_path":
                if value <= 1.0 + 1e-9:
                    raise ValueError(
                        "A closed loop helix needs more than one turn."
                    )
            elif value < 1.0 - 1e-9:
                raise ValueError("An open path helix needs at least one turn.")
            return value
        value, _unit = quantity.parse_value(raw, "Length")
        value = float(value)
        if not math.isfinite(value):
            raise ValueError("Enter a finite value.")
        if field == "pitch" and value <= 0.0:
            raise ValueError("Pitch must be greater than zero.")
        if field in ("start_radius", "end_radius") and value < 0.0:
            raise ValueError("Radii cannot be negative.")
        if value > 1e9 + 1e-6:
            raise ValueError("Enter a value up to 1e9 mm.")
        return value

    def _show_expression(self, field, expression, value):
        label = getattr(self, field + "_expression_label")
        unit = FIELD_UNITS.get(field, "mm")
        if value is None:
            label.setText("Expression: {} = ?".format(expression))
        else:
            shown = quantity.format_number(value)
            if unit:
                label.setText(
                    "Expression: {} = {} {}".format(expression, shown, unit)
                )
            else:
                label.setText("Expression: {} = {}".format(expression, shown))
        self._expression_widgets[field].show()

    def _hide_expression(self, field):
        widget = self._expression_widgets.get(field)
        if widget is not None:
            widget.hide()
        label = getattr(self, field + "_expression_label", None)
        if label is not None:
            label.setText("")

    def _set_expression(self, field, expression, value):
        expression = str(expression or "").strip()
        if not expression:
            return
        self._expressions[field] = expression
        self._expression_values[field] = float(value)
        self._expression_errors.pop(field, None)
        if field == "pitch":
            self._turn_drive = False
            if self._scenario == "open_path":
                self._clock_drive = False
                self._hold_turns = False
        elif field == "turns":
            self._turn_drive = True
            if self._scenario == "open_path":
                self._clock_drive = False
                self._hold_turns = False
        self._updating = True
        try:
            self._spin_for(field).setValue(float(value))
        finally:
            self._updating = False
        self._show_expression(field, expression, float(value))
        self._changed()

    def _clear_expression(self, field):
        if not self._expressions.get(field):
            return
        self._expressions[field] = ""
        self._expression_values.pop(field, None)
        self._expression_errors.pop(field, None)
        if field == "pitch":
            self._turn_drive = False
            if self._scenario == "open_path":
                self._clock_drive = False
                self._hold_turns = False
        elif field == "turns":
            if self._expressions.get("pitch"):
                self._turn_drive = False
            else:
                self._turn_drive = True
                if self._scenario == "open_path":
                    self._clock_drive = False
                    self._hold_turns = False
        self._hide_expression(field)
        self._changed()

    def _open_expression_editor(self, field, mode=None):
        if self._expression_dialog_open:
            return
        current = self._expressions.get(field) or ""
        unit = FIELD_UNITS.get(field, "mm")
        if current:
            start = current
        else:
            if field == "pitch" and mode in self._pitch_spins:
                value = float(self._pitch_spins[mode].value())
            else:
                value = self._field_value(field)
            shown = quantity.format_number(value)
            start = "{} {}".format(shown, unit) if unit else shown
        if field in ANGLE_FIELDS:
            family = "Angle"
        elif field in NUMBER_FIELDS:
            family = "Number"
        else:
            family = "Length"
        self._expression_dialog_open = True
        try:
            dialog = quantity.ExpressionDialog(
                self,
                title="Expression editor",
                prompt="Expression for {}:".format(FIELD_LABELS[field].lower()),
                expression=start,
                evaluator=lambda text: self._evaluate_expression(field, text),
                suggestions=self._suggestions,
                family_name=family,
            )
            accepted = bool(dialog.exec())
            expression = dialog.expression()
            value = dialog.value()
        finally:
            self._expression_dialog_open = False
        if accepted:
            if field == "pitch" and mode:
                self._pitch_mode = mode
            self._set_expression(field, expression, value)

    # -- values ----------------------------------------------------------------

    def set_values(self, params):
        """Fill the dialog from a parameter dictionary."""
        params = dict(params or {})
        allowed = self._allowed_fields()
        raw_expressions = params.get("expressions")
        if not isinstance(raw_expressions, dict):
            raw_expressions = {}
        self._expressions = {field: "" for field in EXPRESSION_FIELDS}
        self._expression_values = {}
        self._expression_errors = {}
        self._turns = None
        self._turn_drive = False
        self._hold_turns = False
        self._updating = True
        try:
            hand = str(params.get("hand") or "Right")
            self.hand_combo.setCurrentIndex(
                max(0, self.hand_combo.findText(hand))
            )
            if self._scenario == "spiral":
                pitch_value = float(params.get("pitch", 1.0))
                start_radius = float(params.get("start_radius", 0.0))
                end_radius = float(params.get("end_radius", 0.0))
                self._spiral_pitch_spin.setValue(pitch_value)
                self.start_radius_spin.setValue(start_radius)
                self.end_radius_spin.setValue(end_radius)
                turns = params.get("turns")
                if turns is None:
                    radius_span = abs(end_radius - start_radius)
                    turns = (
                        radius_span / pitch_value
                        if pitch_value > 0.0
                        else 1.0
                    )
                try:
                    turns = float(turns)
                except (TypeError, ValueError):
                    turns = 1.0
                if not math.isfinite(turns):
                    turns = 1.0
                turns = max(0.001, min(200.0, turns))
                self.turns_spin.setValue(turns)
                self._turns = turns if params.get("turns") is not None else None
            elif self._scenario == "open_path":
                mode = str(params.get("pitch_mode") or "Average")
                if mode not in PITCH_MODES:
                    mode = "Average"
                self._pitch_mode = mode
                pitch_values = params.get("pitch_values")
                if not isinstance(pitch_values, dict):
                    pitch_values = {}
                fallback = float(params.get("pitch", 1.0))
                for name in PITCH_MODES:
                    value = pitch_values.get(name)
                    if value is None:
                        value = fallback
                    self._pitch_spins[name].setValue(float(value))
                self._base_turns = int(params.get("base_turns", 1) or 1)
                if self._base_turns < 1:
                    self._base_turns = 1
                turns = params.get("turns")
                if turns is None:
                    turns = float(self._base_turns)
                try:
                    turns = float(turns)
                except (TypeError, ValueError):
                    turns = float(self._base_turns)
                if not math.isfinite(turns):
                    turns = float(self._base_turns)
                turns = max(1.0, min(200.0, turns))
                self.turns_spin.setValue(turns)
                self._turns = (
                    float(params.get("turns"))
                    if params.get("turns") is not None
                    else None
                )
                lock = bool(params.get("lock_clocks", True))
                self.lock_clocks_checkbox.setChecked(lock)
                self._clock_drive = not lock
                start_clock = float(params.get("start_clock", 0.0) or 0.0)
                end_clock = float(params.get("end_clock", 0.0) or 0.0)
                self.start_clock_spin.setValue(start_clock)
                self.end_clock_spin.setValue(end_clock)
                self._shown_clocks = {
                    "start": float(self.start_clock_spin.value()),
                    "end": float(self.end_clock_spin.value()),
                }
                self.start_radius_spin.setValue(
                    float(params.get("start_radius", 0.0))
                )
                self.end_radius_spin.setValue(
                    float(params.get("end_radius", 0.0))
                )
                start_condition = str(params.get("start_condition") or "Free")
                end_condition = str(params.get("end_condition") or "Free")
                self.start_condition_combo.setCurrentIndex(
                    max(
                        0,
                        self.start_condition_combo.findText(start_condition),
                    )
                )
                self.end_condition_combo.setCurrentIndex(
                    max(0, self.end_condition_combo.findText(end_condition))
                )
            else:
                mode = str(params.get("pitch_mode") or "Average")
                if mode not in PITCH_MODES:
                    mode = "Average"
                self._pitch_mode = mode
                pitch_values = params.get("pitch_values")
                if not isinstance(pitch_values, dict):
                    pitch_values = {}
                fallback = float(params.get("pitch", 1.0))
                for name in PITCH_MODES:
                    value = pitch_values.get(name)
                    if value is None:
                        value = fallback
                    self._pitch_spins[name].setValue(float(value))
                self._base_turns = int(params.get("base_turns", 1) or 1)
                if self._base_turns < 1:
                    self._base_turns = 1
                turns = params.get("turns")
                if turns is None:
                    turns = float(self._base_turns)
                try:
                    turns = float(turns)
                except (TypeError, ValueError):
                    turns = float(self._base_turns)
                if not math.isfinite(turns):
                    turns = float(self._base_turns)
                turns = max(1.0, min(200.0, turns))
                self.turns_spin.setValue(turns)
                self._turns = (
                    float(params.get("turns"))
                    if params.get("turns") is not None
                    else None
                )
                radius = params.get("start_radius")
                if radius is None:
                    radius = params.get("radius", 0.0)
                self.radius_spin.setValue(float(radius))
                self.clock_angle_spin.setValue(
                    float(params.get("start_clock", 0.0) or 0.0)
                )
                start_condition = str(params.get("start_condition") or "Free")
                end_condition = str(params.get("end_condition") or "Free")
                if start_condition in CONDITION_TIPS and (
                    end_condition == start_condition or not end_condition
                ):
                    condition = start_condition
                else:
                    condition = "Free"
                self._hidden_conditions = (condition, condition)

            for field in allowed:
                expression = str(raw_expressions.get(field) or "").strip()
                if not expression:
                    self._hide_expression(field)
                    continue
                self._expressions[field] = expression
                try:
                    value = self._evaluate_expression(field, expression)
                except ValueError as error:
                    self._expression_errors[field] = str(error)
                    self._show_expression(field, expression, None)
                else:
                    self._expression_values[field] = float(value)
                    self._spin_for(field).setValue(float(value))
                    if field == "pitch":
                        self._turn_drive = False
                        self._clock_drive = False
                    elif field == "turns":
                        self._turn_drive = True
                        if self._scenario == "open_path":
                            self._clock_drive = False
                            self._hold_turns = False
                    self._show_expression(field, expression, float(value))
        finally:
            self._updating = False
        self._changed()

    def _field_value(self, field):
        if self._expressions.get(field) and field in self._expression_values:
            return float(self._expression_values[field])
        return float(self._spin_for(field).value())

    def _expressions_map(self):
        return {
            field: expression
            for field, expression in self._expressions.items()
            if expression and field in self._allowed_fields()
        }

    def values(self):
        """The dialog values as a parameter dictionary."""
        if self._scenario == "spiral":
            return {
                "kind": "spiral",
                "hand": self.hand_combo.currentText(),
                "pitch": self._field_value("pitch"),
                "pitch_mode": "Average",
                "start_radius": self._field_value("start_radius"),
                "end_radius": self._field_value("end_radius"),
                "start_condition": "Free",
                "end_condition": "Free",
                "closed": False,
                "turns": self._field_value("turns"),
                "turn_drive": bool(
                    self._turn_drive or self._expressions.get("turns")
                ),
                "expressions": self._expressions_map(),
            }
        if self._scenario == "closed_path":
            mode = self._pitch_mode
            if mode not in PITCH_MODES:
                mode = "Average"
            radius = self._field_value("start_radius")
            start_condition, end_condition = self._hidden_conditions
            turns_driven = bool(
                self._turn_drive or self._expressions.get("turns")
            )
            values = {
                "kind": "path",
                "hand": self.hand_combo.currentText(),
                "pitch": self._field_value("pitch"),
                "pitch_mode": mode,
                "start_radius": radius,
                "end_radius": radius,
                "start_condition": start_condition,
                "end_condition": end_condition,
                "closed": True,
                "start_clock": self._field_value("start_clock"),
                "end_clock": self._field_value("start_clock"),
                "lock_clocks": True,
                "base_turns": int(self._base_turns or 1),
                "turn_drive": turns_driven,
                "expressions": self._expressions_map(),
            }
            if turns_driven:
                values["turns"] = self._field_value("turns")
            return values
        mode = self._pitch_mode
        if mode not in PITCH_MODES:
            mode = "Average"
        start_condition = self.start_condition_combo.currentText()
        end_condition = self.end_condition_combo.currentText()
        start_radius = self._field_value("start_radius")
        end_radius = self._field_value("end_radius")
        if start_condition == "Continuous":
            start_radius = 0.0
        if end_condition == "Continuous":
            end_radius = 0.0
        lock = bool(self.lock_clocks_checkbox.isChecked())
        turns_driven = bool(self._turn_drive or self._expressions.get("turns"))
        values = {
            "kind": "path",
            "hand": self.hand_combo.currentText(),
            "pitch": self._field_value("pitch"),
            "pitch_mode": mode,
            "start_radius": start_radius,
            "end_radius": end_radius,
            "start_condition": start_condition,
            "end_condition": end_condition,
            "closed": False,
            "start_clock": float(self.start_clock_spin.value()),
            "end_clock": float(self.end_clock_spin.value()),
            "lock_clocks": lock,
            "clock_drive": bool((not lock) and self._clock_drive),
            "base_turns": int(self._base_turns or 1),
            "turn_drive": turns_driven,
            "expressions": self._expressions_map(),
        }
        if turns_driven:
            values["turns"] = self._field_value("turns")
        elif self._turns is not None:
            values["turns"] = float(self._turns)
        if lock and self._hold_turns and self._turns is not None:
            values["hold_turns"] = True
        return values

    def action(self):
        """``"ok"``, ``"repick"`` or ``"cancel"``."""
        return self._action

    # -- state -----------------------------------------------------------------

    def _turns_edited(self, *_args):
        if self._updating:
            return
        if self._expressions.get("turns"):
            return
        if self._scenario in ("spiral", "open_path") and self._expressions.get(
            "pitch"
        ):
            return
        self._turn_drive = True
        if self._scenario == "open_path":
            self._clock_drive = False
            self._hold_turns = False
        self._changed()

    def _parameter_edited(self, *_args):
        if self._updating:
            return
        if self._scenario == "open_path":
            self._hold_turns = False
        self._changed()

    def _pitch_edited(self, mode):
        if self._updating:
            return
        if mode in self._pitch_spins:
            self._pitch_mode = mode
        self._turn_drive = False
        if self._scenario == "open_path":
            self._clock_drive = False
            self._hold_turns = False
        self._changed()

    def _clock_edited(self, which):
        if self._updating:
            return
        if self._scenario != "open_path":
            self._changed()
            return
        self._turn_drive = False
        spin = self.start_clock_spin if which == "start" else self.end_clock_spin
        new_value = float(spin.value())
        previous = float(self._shown_clocks.get(which, new_value))
        if self.lock_clocks_checkbox.isChecked():
            delta = new_value - previous
            other_which = "end" if which == "start" else "start"
            other = (
                self.end_clock_spin
                if other_which == "end"
                else self.start_clock_spin
            )
            shifted = (float(other.value()) + delta) % 360.0
            if abs(shifted - 360.0) < 1e-9 or shifted < 1e-12:
                shifted = 0.0
            self._updating = True
            try:
                other.setValue(shifted)
                self._shown_clocks[which] = new_value
                self._shown_clocks[other_which] = float(other.value())
            finally:
                self._updating = False
            # Hold the turn count so a locked clock change is a rigid roll
            # around the mother line rather than a fresh pitch solve.
            self._hold_turns = self._turns is not None
        else:
            self._clock_drive = True
            self._hold_turns = False
            self._shown_clocks[which] = new_value
        self._changed()

    def _lock_toggled(self, checked):
        if self._updating:
            return
        if self._scenario == "open_path":
            self._clock_drive = not bool(checked)
            self._turn_drive = False
            self._hold_turns = False
            self._shown_clocks = {
                "start": float(self.start_clock_spin.value()),
                "end": float(self.end_clock_spin.value()),
            }
        self._changed()

    def _step_closed_pitch(self, _spin, steps, mode):
        if self._scenario != "closed_path":
            return False
        if self._expressions.get("turns"):
            return False
        callback = self._options.get("jog_closed_pitch")
        if not callable(callback):
            return False
        self._pitch_mode = mode
        self._turn_drive = False
        values = self.values()
        try:
            result = callback(values, mode, int(steps))
        except Exception:  # pragma: no cover - defensive
            result = None
        if not isinstance(result, dict):
            return False
        pitch_values = result.get("pitch_values")
        if not isinstance(pitch_values, dict) or not pitch_values:
            return False
        self._updating = True
        try:
            for name, target in self._pitch_spins.items():
                value = pitch_values.get(name)
                if value is not None:
                    target.setValue(float(value))
            turns = result.get("turns")
            if turns is not None:
                try:
                    turns = float(turns)
                    self._turns = turns
                    if abs(self.turns_spin.value() - turns) > 1e-9:
                        self.turns_spin.setValue(turns)
                    base = int(math.floor(turns + 1e-9))
                    if base >= 1:
                        self._base_turns = base
                except (TypeError, ValueError):
                    pass
        finally:
            self._updating = False
        self._changed()
        return True

    def _sync_state(self):
        allowed = self._allowed_fields()
        if self._scenario == "spiral":
            pitch_expression = bool(self._expressions.get("pitch"))
            turns_expression = bool(self._expressions.get("turns"))
            self._spiral_pitch_spin.setEnabled(
                not pitch_expression and not turns_expression
            )
            self.pitch_expression_button.setEnabled(not turns_expression)
            self.turns_spin.setEnabled(
                not turns_expression and not pitch_expression
            )
            self.turns_expression_button.setEnabled(not pitch_expression)
            self.start_radius_spin.setEnabled(
                not self._expressions.get("start_radius")
            )
            self.end_radius_spin.setEnabled(
                not self._expressions.get("end_radius")
            )
            return
        if self._scenario == "closed_path":
            turns_expression = bool(self._expressions.get("turns"))
            for spin in self._pitch_spins.values():
                spin.setEnabled(not turns_expression)
            self.turns_spin.setEnabled(not turns_expression)
            self.radius_spin.setEnabled(
                not self._expressions.get("start_radius")
            )
            self.clock_angle_spin.setEnabled(
                not self._expressions.get("start_clock")
            )
            return
        pitch_expression = bool(self._expressions.get("pitch"))
        turns_expression = bool(self._expressions.get("turns"))
        for spin in self._pitch_spins.values():
            spin.setEnabled(not pitch_expression and not turns_expression)
        for button in (
            self.average_pitch_expression_button,
            self.minimum_pitch_expression_button,
            self.maximum_pitch_expression_button,
        ):
            button.setEnabled(not turns_expression)
        self.turns_spin.setEnabled(not turns_expression and not pitch_expression)
        self.turns_expression_button.setEnabled(not pitch_expression)
        start_continuous = (
            self.start_condition_combo.currentText() == "Continuous"
        )
        if start_continuous and not self._expressions.get("start_radius"):
            self.start_radius_spin.setValue(0.0)
        self.start_radius_spin.setEnabled(
            not start_continuous
            and not self._expressions.get("start_radius")
        )
        end_continuous = self.end_condition_combo.currentText() == "Continuous"
        if end_continuous and not self._expressions.get("end_radius"):
            self.end_radius_spin.setValue(0.0)
        self.end_radius_spin.setEnabled(
            not end_continuous and not self._expressions.get("end_radius")
        )

    def _apply_pitch_info(self, info):
        pitch_values = info.get("pitch_values")
        self._updating = True
        try:
            if isinstance(pitch_values, dict) and pitch_values:
                for name in PITCH_MODES:
                    spin = self._pitch_spins.get(name)
                    value = pitch_values.get(name)
                    if spin is not None and value is not None:
                        value = float(value)
                        if abs(spin.value() - value) > 1e-9:
                            spin.setValue(value)
            if self._scenario == "spiral":
                spiral_pitch = None
                if isinstance(pitch_values, dict):
                    spiral_pitch = pitch_values.get("Average")
                if spiral_pitch is None:
                    spiral_pitch = info.get("pitch")
                if spiral_pitch is not None:
                    spiral_pitch = float(spiral_pitch)
                    if abs(self._spiral_pitch_spin.value() - spiral_pitch) > 1e-9:
                        self._spiral_pitch_spin.setValue(spiral_pitch)
            turns = info.get("turns")
            if turns is not None:
                try:
                    turns = float(turns)
                except (TypeError, ValueError):
                    turns = None
                if turns is not None:
                    self._turns = turns
                    if self._scenario == "spiral":
                        shown_turns = max(0.001, min(200.0, turns))
                    else:
                        shown_turns = max(1.0, min(200.0, turns))
                    if abs(self.turns_spin.value() - shown_turns) > 1e-9:
                        self.turns_spin.setValue(shown_turns)
            if self._scenario == "open_path":
                lock = bool(self.lock_clocks_checkbox.isChecked())
                if lock or not self._clock_drive:
                    end_clock = info.get("end_clock")
                    if end_clock is not None:
                        end_clock = float(end_clock)
                        if abs(self.end_clock_spin.value() - end_clock) > 1e-9:
                            self.end_clock_spin.setValue(end_clock)
                self._shown_clocks = {
                    "start": float(self.start_clock_spin.value()),
                    "end": float(self.end_clock_spin.value()),
                }
            base_turns = info.get("base_turns")
            if base_turns is not None:
                try:
                    base_turns = int(base_turns)
                except (TypeError, ValueError):
                    base_turns = None
                if base_turns is not None and base_turns >= 1:
                    self._base_turns = base_turns
        finally:
            self._updating = False

    def _validate_values(self, values):
        if callable(self._validate):
            try:
                ok, message = self._validate(values)
            except Exception as error:  # pragma: no cover - defensive
                return False, str(error)
            return bool(ok), str(message or "")
        return True, ""

    def _changed(self, *_args):
        if self._updating:
            return
        self._updating = True
        try:
            self._sync_state()
        finally:
            self._updating = False
        values = self.values()
        ok, message = self._validate_values(values)
        if ok:
            callback = self._options.get("pitch_info")
            if callable(callback):
                try:
                    info = callback(values)
                except Exception:
                    info = None
                if isinstance(info, dict):
                    self._apply_pitch_info(info)
                    values = self.values()
                    ok, message = self._validate_values(values)
        errors = [
            self._expression_errors[field]
            for field in self._allowed_fields()
            if self._expression_errors.get(field)
        ]
        if ok and errors:
            ok, message = False, errors[0]
        self.error_label.setText(str(message or ""))
        self.error_label.setStyleSheet("" if ok else "color: #b00020;")
        self.ok_button.setEnabled(bool(ok))
        callback = self._options.get("on_change")
        if callable(callback):
            try:
                callback(self.values())
            except Exception:  # pragma: no cover - a preview must not break the dialog
                pass

    def _accept(self):
        errors = [
            self._expression_errors[field]
            for field in self._allowed_fields()
            if self._expression_errors.get(field)
        ]
        if errors:
            self.error_label.setText(str(errors[0]))
            self.error_label.setStyleSheet("color: #b00020;")
            self.ok_button.setEnabled(False)
            return
        ok, message = self._validate_values(self.values())
        if not ok:
            self.error_label.setText(
                str(message or "The helix values are not valid.")
            )
            self.error_label.setStyleSheet("color: #b00020;")
            self.ok_button.setEnabled(False)
            return
        self._action = "ok"
        self.accept()

    def _repick(self):
        self._action = "repick"
        self.accept()

    def _reject(self):
        self._action = "cancel"
        self.reject()
