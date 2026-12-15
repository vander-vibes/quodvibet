# Copyright 2026 Quod Libet fork contributors
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 2 of the License, or
# (at your option) any later version.

"""The controls for the sizing of a panel, or of a panel stack.

Shared by the "Layout" view and the "Panel Editor".
"""

from decimal import Decimal

from gi.repository import Gdk, GObject, Gtk

from quodlibet import _
from quodlibet.qltk.panelslot import (
    FIXED,
    PROPORTIONAL,
    SIZE_SPEC_RE,
    SIZING_MODES,
    parse_size_spec,
)


_CSS_INSTALLED = False


def _ensure_css():
    global _CSS_INSTALLED
    if _CSS_INSTALLED:
        return
    provider = Gtk.CssProvider()
    provider.load_from_data(
        b"""
        entry.sizing-value { padding-right: 24px; padding-left: 2px; min-height: 0px; }
        button.sizing-step {
            min-height: 0px;
            min-width: 0px;
            padding: 0px 1px;
            margin: 0px;
            border-width: 0px;
            box-shadow: none;
        }
        """
    )
    screen = Gdk.Screen.get_default()
    if screen is not None:
        Gtk.StyleContext.add_provider_for_screen(
            screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
    _CSS_INSTALLED = True


def _step_size_spec(value: str, amount: int, panel: Gtk.Widget) -> str:
    match = SIZE_SPEC_RE.fullmatch(value)
    if match is None:
        raise ValueError("Enter a non-negative size such as 180, 12pt, or 10em")
    parse_size_spec(value, panel)
    number = max(Decimal(0), Decimal(match.group("value")) + amount)
    formatted = format(number, "f")
    if "." in formatted:
        formatted = formatted.rstrip("0").rstrip(".")
    return f"{formatted}{match.group('unit')}"


def _value_tooltip(mode: str) -> str:
    if mode == PROPORTIONAL:
        return _(
            "Relative weight from 0 to 100. Click − or + to adjust; "
            "Shift-click changes the value by 10."
        )
    return _(
        "Size; bare numbers use logical pixels. Units: px, pt, pc, in, "
        "cm, mm, em, rem, ex, ch. Click − or + to adjust; Shift-click "
        "changes the value by 10."
    )


class SizingControl(Gtk.Box):
    """The sizing mode, value and steppers of one sizable thing.

    That is a `PanelSlot` for the height of a panel, or a `StackWidth`: they
    have the same sizing methods.

    Changes are applied to the slot right away. A typed value is applied on
    Enter, on leaving the entry, or by `commit()`.

    `value-edited` is emitted when the text of the value changes.
    """

    __gsignals__ = {
        "value-edited": (GObject.SignalFlags.RUN_LAST, None, ()),
    }

    def __init__(self, slot, panel: Gtk.Widget):
        super().__init__(spacing=2)
        self._slot = slot if hasattr(slot, "set_mode") else None
        self._panel = panel
        self._shift = {}
        # What the entry was last set to, to tell it apart from typed text
        self._shown = ""

        _ensure_css()

        self._mode = Gtk.ComboBoxText()
        for mode in SIZING_MODES:
            self._mode.append(mode, _(mode.capitalize()))
        self._mode_handler = self._mode.connect("changed", self._on_mode_changed)
        self.pack_start(self._mode, False, True, 0)

        self._value = Gtk.Entry(width_chars=7, max_width_chars=7)
        self._value.set_alignment(1.0)
        self._value.get_style_context().add_class("sizing-value")
        # Or it would take over drags of rows that pass over it
        self._value.drag_dest_unset()
        self._value.connect("activate", lambda *args: self.commit())
        self._value.connect("focus-out-event", self._on_value_focus_out)
        self._value.connect("changed", self._on_value_changed)

        arrows = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            halign=Gtk.Align.END,
            valign=Gtk.Align.FILL,
        )
        for icon_name, tooltip, direction in [
            ("pan-up-symbolic", _("Increase value"), 1),
            ("pan-down-symbolic", _("Decrease value"), -1),
        ]:
            button = Gtk.Button.new_from_icon_name(icon_name, Gtk.IconSize.MENU)
            button.set_relief(Gtk.ReliefStyle.NONE)
            button.set_can_focus(False)
            button.get_style_context().add_class("sizing-step")
            button.set_tooltip_text(f"{tooltip} ({_('Shift-click for 10')})")
            button.connect("button-press-event", self.on_step_button_press)
            button.connect("clicked", self._on_step_clicked, direction)
            arrows.pack_start(button, True, True, 0)

        overlay = Gtk.Overlay()
        overlay.add(self._value)
        overlay.add_overlay(arrows)
        overlay.set_overlay_pass_through(arrows, False)
        self.pack_start(overlay, False, True, 0)

        self.set_sensitive(self._slot is not None)
        self.update(force=True)

    @property
    def pending(self) -> bool:
        """If there is a typed value which was not applied"""
        return self._value.get_text() != self._shown

    def update(self, force: bool = False):
        """Show the state of the slot.

        Unless `force` is set, a value that is being typed is left alone."""
        mode = self._slot.get_mode() if self._slot else FIXED
        # Only showing the state, which must not be saved as a choice
        self._mode.handler_block(self._mode_handler)
        self._mode.set_active_id(mode)
        self._mode.handler_unblock(self._mode_handler)
        if self._slot is None:
            return

        if force or not self._value.has_focus():
            if mode == PROPORTIONAL:
                self._show(f"{self._slot.get_weight():g}%")
            else:
                self._show(
                    self._slot.get_size_spec() or f"{self._slot.get_size_px():g}px"
                )
            self._set_error(None)
        elif not self._value.get_style_context().has_class("error"):
            self._set_error(None)

    def commit(self) -> bool:
        """Apply a typed value. Returns `False` if it can't be used."""
        if self._slot is None or not self.pending:
            return True
        try:
            if self._slot.get_mode() == PROPORTIONAL:
                self._slot.set_weight(self._typed_weight())
                value = f"{self._slot.get_weight():g}%"
            else:
                self._slot.set_size_spec(self._value.get_text())
                value = self._slot.get_size_spec()
        except ValueError as error:
            self._set_error(str(error))
            return False
        self._show(value)
        self._set_error(None)
        return True

    def on_step_button_press(self, button, event):
        self._shift[button] = bool(event.state & Gdk.ModifierType.SHIFT_MASK)
        return False

    def _on_step_clicked(self, button, direction):
        if self._slot is None:
            return
        amount = direction * (10 if self._shift.pop(button, False) else 1)
        try:
            if self._slot.get_mode() == PROPORTIONAL:
                weight = self._typed_weight() + amount
                self._slot.set_weight(min(100, max(0, weight)))
                value = f"{self._slot.get_weight():g}%"
            else:
                value = _step_size_spec(self._value.get_text(), amount, self._panel)
                self._slot.set_size_spec(value)
        except ValueError as error:
            self._set_error(str(error))
            return
        self._show(value)
        self._set_error(None)

    def _typed_weight(self) -> float:
        return float(self._value.get_text().strip().removesuffix("%").strip())

    def _show(self, value: str):
        # Set first, so that handlers of "changed" don't see it as typed
        self._shown = value
        self._value.set_text(value)

    def _set_error(self, message: str | None):
        context = self._value.get_style_context()
        if message is None:
            context.remove_class("error")
            mode = self._slot.get_mode() if self._slot else FIXED
            self._value.set_tooltip_text(_value_tooltip(mode))
        else:
            context.add_class("error")
            self._value.set_tooltip_text(message)

    def _on_mode_changed(self, control):
        if self._slot is not None:
            self._slot.set_mode(control.get_active_id())
            self.update(force=True)

    def _on_value_focus_out(self, _control, _event):
        self.commit()
        # Let GTK go on handling the event
        return False

    def _on_value_changed(self, value_entry):
        self.emit("value-edited")
