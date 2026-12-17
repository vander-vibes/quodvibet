# Copyright 2026 Quod Libet fork contributors
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 2 of the License, or
# (at your option) any later version.

"""The "Panel Editor": the settings of one panel, as a view of the "Layout"
window.

Changes show in the main window right away. "Save" writes them to the layout
file, "Revert" goes back to how things were when the editor was opened or
last saved.

A new setting needs a field in `PanelSettings` and a row in `PanelEditor`.
"""

from collections.abc import Callable
from dataclasses import dataclass

from gi.repository import Gdk, GLib, Gtk

from quodlibet import _, qltk
from quodlibet.qltk import Icons
from quodlibet.qltk.layouteditor import (
    Entry,
    get_border_color,
    get_border_style,
    has_border,
    save_layout,
    set_border,
    set_border_color,
    set_border_style,
    set_title,
)
from quodlibet.qltk.msg import ErrorMessage, WarningMessage
from quodlibet.qltk.panelborder import BORDER_STYLES
from quodlibet.qltk.panelslot import PanelSlot, PanelStack
from quodlibet.qltk.sizingcontrol import SizingControl
from quodlibet.qltk.x import Button


@dataclass(frozen=True)
class PanelSettings:
    """What the Panel Editor can change about a panel"""

    title: str
    border: bool
    border_color: str
    border_style: str
    mode: str | None = None
    size_spec: str | None = None
    """`None` for the natural height of the panel"""
    weight: float | None = None

    @classmethod
    def read(cls, entry: Entry) -> "PanelSettings":
        slot = entry.slot
        sizing = {}
        if isinstance(slot, PanelSlot):
            sizing = {
                "mode": slot.get_mode(),
                "size_spec": slot.get_size_spec(),
                "weight": slot.get_weight(),
            }
        return cls(
            entry.display_title,
            has_border(entry),
            get_border_color(entry),
            get_border_style(entry),
            **sizing,
        )

    def apply(self, entry: Entry):
        set_title(entry, self.title)
        set_border_color(entry, self.border_color)
        set_border_style(entry, self.border_style)
        set_border(entry, self.border)
        slot = entry.slot
        if not isinstance(slot, PanelSlot):
            return
        slot.set_mode(self.mode)
        if self.size_spec is None:
            slot.clear_size_spec()
        else:
            slot.set_size_spec(self.size_spec)
        slot.set_weight(self.weight)


class UnsavedChangesPrompt(WarningMessage):
    """Asks what to do with unsaved changes"""

    RESPONSE_SAVE = 1
    RESPONSE_DISCARD = 2

    def __init__(self, parent, title: str):
        super().__init__(
            parent,
            _("Save the changes to “%s”?") % title,
            _("They are lost if they are discarded."),
            buttons=Gtk.ButtonsType.NONE,
        )
        self.add_button(_("_Discard"), self.RESPONSE_DISCARD)
        self.add_button(_("_Cancel"), Gtk.ResponseType.CANCEL)
        self.add_icon_button(_("_Save"), Icons.DOCUMENT_SAVE, self.RESPONSE_SAVE)
        self.set_default_response(Gtk.ResponseType.CANCEL)


class PanelEditor(Gtk.Box):
    """The settings of the panel of `entry`.

    `on_close` is called when the editor is done with: on "Back", or when the
    panel is taken out of the window.
    """

    def __init__(self, entry: Entry, on_close: Callable[[], None]):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self._entry = entry
        self._on_close = on_close
        self._saved = PanelSettings.read(entry)

        buttons = Gtk.Box(spacing=6, halign=Gtk.Align.START)
        self.back_button = Button(_("_Back"), Icons.GO_PREVIOUS)
        self.save_button = Button(_("_Save"), Icons.DOCUMENT_SAVE)
        self.revert_button = Button(_("_Revert"), Icons.DOCUMENT_REVERT)
        self.back_button.connect("clicked", self._on_back_clicked)
        self.save_button.connect("clicked", lambda *args: self.save())
        self.revert_button.connect("clicked", lambda *args: self.revert())
        # Apart from "Back", which leaves rather than changes anything
        self.save_button.set_margin_start(24)
        for button in (self.back_button, self.save_button, self.revert_button):
            buttons.pack_start(button, False, True, 0)
        self.pack_start(buttons, False, True, 0)

        self.name_entry = Gtk.Entry(hexpand=True)
        self.name_entry.set_placeholder_text(entry.default_title)
        self.name_entry.set_tooltip_text(_("Leave empty for the default name"))
        self._name_handler = self.name_entry.connect("changed", self._on_name_changed)

        self.border_check = Gtk.CheckButton(halign=Gtk.Align.START)
        self._border_handler = self.border_check.connect(
            "toggled", self._on_border_toggled
        )

        self.color_button = Gtk.ColorButton(halign=Gtk.Align.START)
        self.color_button.set_title(_("Border color"))
        # Only emitted when the user picks a color, not by `set_rgba()`
        self.color_button.connect("color-set", self._on_color_set)

        self.style_combo = Gtk.ComboBoxText(halign=Gtk.Align.START)
        for style in BORDER_STYLES:
            self.style_combo.append(style, _(style.capitalize()))
        self._style_handler = self.style_combo.connect(
            "changed", self._on_style_changed
        )

        self.sizing = SizingControl(entry.slot, entry.widget)
        self.sizing.connect("value-edited", lambda *args: self._update_buttons())

        grid = Gtk.Grid(column_spacing=12, row_spacing=6)
        rows = [
            (_("Name"), self.name_entry),
            (_("Border"), self.border_check),
            (_("Border color"), self.color_button),
            (_("Border style"), self.style_combo),
            (_("Sizing"), self.sizing),
        ]
        for row, (text, control) in enumerate(rows):
            label = Gtk.Label(label=text, xalign=0)
            label.set_tooltip_text(entry.tooltip)
            grid.attach(label, 0, row, 1, 1)
            grid.attach(control, 1, row, 1, 1)
        self.pack_start(grid, False, True, 0)

        # Sizes can also change from outside, such as by dragging a grip
        self._stack = entry.slot.get_parent()
        self._stack_handler = 0
        if isinstance(self._stack, PanelStack):
            self._stack_handler = self._stack.connect(
                "layout-changed", self._on_layout_changed
            )
        self.connect("destroy", lambda *args: self._unwatch())

        self._show_settings()

    def is_dirty(self) -> bool:
        """If there are unsaved changes"""
        return self.sizing.pending or PanelSettings.read(self._entry) != self._saved

    def save(self) -> bool:
        """Write the settings to the layout file. Returns whether it worked."""
        if not self.sizing.commit():
            return False
        if not save_layout():
            ErrorMessage(
                qltk.get_top_parent(self),
                _("Unable to save"),
                _("The layout file could not be written."),
            ).run()
            return False
        self._saved = PanelSettings.read(self._entry)
        self._show_settings()
        return True

    def revert(self):
        """Go back to the last saved settings"""
        self._saved.apply(self._entry)
        self._show_settings()

    def discard(self):
        """Drop unsaved changes, before the editor goes away"""
        self._unwatch()
        if self.is_dirty():
            self._saved.apply(self._entry)

    def confirm_leave(self) -> bool:
        """Ask about unsaved changes, if there are any.

        Returns whether the editor can be left."""
        if not self.is_dirty():
            return True
        response = self._ask_unsaved()
        if response == UnsavedChangesPrompt.RESPONSE_SAVE:
            return self.save()
        if response == UnsavedChangesPrompt.RESPONSE_DISCARD:
            self.revert()
            return True
        return False

    def _ask_unsaved(self):
        title = self._entry.display_title
        return UnsavedChangesPrompt(qltk.get_top_parent(self), title).run()

    def _show_settings(self):
        """Set all controls from the panel"""
        self.name_entry.handler_block(self._name_handler)
        self.name_entry.set_text(self._entry.display_title)
        self.name_entry.handler_unblock(self._name_handler)
        self.border_check.handler_block(self._border_handler)
        self.border_check.set_active(has_border(self._entry))
        self.border_check.handler_unblock(self._border_handler)
        color = Gdk.RGBA()
        color.parse(get_border_color(self._entry))
        self.color_button.set_rgba(color)
        self.style_combo.handler_block(self._style_handler)
        self.style_combo.set_active_id(get_border_style(self._entry))
        self.style_combo.handler_unblock(self._style_handler)
        self._update_border_controls()
        self.sizing.update(force=True)
        self._update_buttons()

    def _update_border_controls(self):
        """The look of a border can only be chosen while there is one"""
        on = self.border_check.get_active()
        self.color_button.set_sensitive(on)
        self.style_combo.set_sensitive(on)

    def _update_buttons(self):
        dirty = self.is_dirty()
        self.save_button.set_sensitive(dirty)
        self.revert_button.set_sensitive(dirty)

    def _unwatch(self):
        if self._stack_handler:
            self._stack.disconnect(self._stack_handler)
            self._stack_handler = 0

    def _on_layout_changed(self, stack):
        slot = self._entry.slot
        if getattr(slot, "moving_to", None) is not None:
            # To another stack, which is then the one to watch
            GLib.idle_add(self._rewatch)
            return
        if slot.get_parent() is not stack:
            # Such as the panel of a plugin that got disabled
            self.discard()
            self._on_close()
            return
        self.sizing.update()
        self._update_buttons()

    def _rewatch(self):
        if self._stack_handler:
            self._unwatch()
            self._stack = self._entry.slot.get_parent()
            self._stack_handler = self._stack.connect(
                "layout-changed", self._on_layout_changed
            )
            self._on_layout_changed(self._stack)
        return GLib.SOURCE_REMOVE

    def _on_name_changed(self, name_entry):
        set_title(self._entry, name_entry.get_text())
        self._update_buttons()

    def _on_border_toggled(self, button):
        set_border(self._entry, button.get_active())
        self._update_border_controls()
        self._update_buttons()

    def _on_color_set(self, button):
        set_border_color(self._entry, button.get_rgba().to_string())
        self._update_buttons()

    def _on_style_changed(self, combo):
        set_border_style(self._entry, combo.get_active_id())
        self._update_buttons()

    def _on_back_clicked(self, _button):
        if self.confirm_leave():
            self._on_close()
