# Copyright 2026 Quod Libet fork contributors
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 2 of the License, or
# (at your option) any later version.

"""The layout of the main window's panels, and the "Layout" window to edit it.

Panels are discovered by walking the main window's widget tree, so a new panel
shows up as soon as its class is defined in `quodlibet.qltk.panels`.

The layout (order, visibility, borders, sizing modes, sizes and weights) is
saved in its own file, `layout`, in the user directory: one section per panel,
named after it (`PlaybackPanel` is `[playback]`), and `[window]` for what is
about the window as a whole.
"""

import os
import shutil
import weakref
from configparser import Error
from dataclasses import dataclass
from decimal import Decimal

from gi.repository import Gdk, GLib, Gtk

import quodlibet
from quodlibet import _, print_w, util
from quodlibet.qltk import Icons
from quodlibet.qltk.panelslot import (
    FIXED,
    PROPORTIONAL,
    SIZE_SPEC_RE,
    SIZING_MODES,
    PanelSlot,
    PanelStack,
    parse_size_spec,
)
from quodlibet.qltk.window import PersistentWindowMixin, UniqueWindow
from quodlibet.util.config import Config

# --- the layout file

LAYOUT_FILENAME = "layout"
WINDOW_SECTION = "window"


class LayoutConfig(Config):
    """A `Config` which adds missing sections when an option is set."""

    def set(self, section, option, value):
        if not self.has_section(section):
            self.add_section(section)
        super().set(section, option, value)


layout_config = LayoutConfig()
_filename = None


def default_layout_path():
    return os.path.join(quodlibet.get_user_dir(), LAYOUT_FILENAME)


def init_layout(filename=None):
    """Load the layout from `filename`.

    Without a filename the layout is empty, and `save_layout()` does nothing."""

    global _filename

    layout_config.clear()
    _filename = filename
    if filename is None:
        return
    try:
        layout_config.read(filename)
    except (OSError, Error):
        print_w(f"Reading layout file {filename!r} failed.")
        layout_config.clear()
        # keep the broken file, as it is going to be overwritten
        try:
            shutil.copy(filename, filename + ".not-valid")
        except OSError:
            pass


def save_layout():
    if _filename is None:
        return
    try:
        layout_config.write(_filename)
    except OSError:
        print_w("Unable to write the layout file.")


# --- the panels

PANELS_PACKAGE = "quodlibet.qltk.panels"

# The state is kept as style classes on the widgets themselves, so there is
# nothing to keep in sync, nor to leak, on the Python side.
BORDER_CLASS = "ql-panel-layout-border"
BORDER_COLORS = {
    "BrowserPanel": "#e5484d",
    "PlaybackPanel": "#3584e4",
    "SidebarPanel": "#33d17a",
    "QueuePanel": "#ff7800",
    "UtilityPanel": "#9141ac",
}
HIDDEN_CLASS = "ql-panel-layout-hidden"
"""Hidden from the Layout window"""
NO_SHOW_ALL_CLASS = "ql-panel-layout-no-show-all"
"""Had `no_show_all` set before we hid it, and gets it back"""


def _border_color_class(panel_name):
    suffix = panel_name.removesuffix("Panel").lower()
    return f"{BORDER_CLASS}-{suffix}"


BORDER_CSS = "\n".join(
    [
        f".{BORDER_CLASS} {{ border: 2px solid #e5484d; }}",
        *(
            f".{BORDER_CLASS}.{_border_color_class(type_)} {{ border-color: {color}; }}"
            for type_, color in BORDER_COLORS.items()
        ),
    ]
).encode()


def panel_name(panel: Gtk.Widget) -> str:
    """The name of a panel, as used for its section in the layout file"""
    return type(panel).__name__.removesuffix("Panel").lower()


@dataclass
class Entry:
    """One row of the list"""

    title: str
    widget: Gtk.Widget
    """The panel itself"""
    container: Gtk.Widget
    """What gets hidden: the panel, or whatever wraps it in the main box"""
    slot: Gtk.Widget
    """The child of the main box that it is in"""

    @property
    def movable(self) -> bool:
        """If it has its place in the main box to itself"""
        return self.container is self.slot

    @property
    def tooltip(self) -> str:
        cls = type(self.widget)
        return f"{cls.__module__}.{cls.__name__}"

    @property
    def display_title(self) -> str:
        return self.title.removesuffix("Panel")


def is_panel(widget: Gtk.Widget) -> bool:
    module = type(widget).__module__
    return module == PANELS_PACKAGE or module.startswith(PANELS_PACKAGE + ".")


def _find_panel(widget: Gtk.Widget) -> Gtk.Widget | None:
    """The first panel in `widget`, or in its descendants.

    Looks at the widget before its children, so the innermost parts of a
    panel (such as its buttons) are never mistaken for panels."""
    if is_panel(widget):
        return widget
    if isinstance(widget, Gtk.Container):
        for child in widget.get_children():
            found = _find_panel(child)
            if found is not None:
                return found
    return None


def _entries_in(child: Gtk.Widget, slot: Gtk.Widget) -> list[Entry]:
    """The entries in `child`, which is `slot` or part of it."""
    # A panel may be wrapped in something plain, such as a resizable panel in
    # its `PanelSlot`.
    panel = _find_panel(child)
    if panel is None:
        return []
    return [Entry(type(panel).__name__, panel, child, slot)]


def find_entries(window: Gtk.Window) -> list[Entry]:
    """The panels of the main window in UI order (top to bottom).

    The children of a Gtk.Box are listed in the order they appear on screen,
    also when `pack_start()` and `pack_end()` are mixed."""
    root = window.get_child()
    if not isinstance(root, Gtk.Box):
        return []

    entries = []
    for child in root.get_children():
        found = _entries_in(child, child)
        if found:
            entries.extend(found)
        # The menu bar and widgets that plugins add to the window header are
        # not panels. Skipping them keeps the list about panels and stops them
        # from being moved by mistake.
    return entries


def _has_class(widget: Gtk.Widget, name: str) -> bool:
    return widget.get_style_context().has_class(name)


def has_border(entry: Entry) -> bool:
    return _has_class(entry.widget, BORDER_CLASS)


_border_css_installed = False


def _install_border_css():
    """Add the border styles to the screen, the first time they are needed"""
    global _border_css_installed

    if _border_css_installed:
        return
    provider = Gtk.CssProvider()
    provider.load_from_data(BORDER_CSS)
    Gtk.StyleContext.add_provider_for_screen(
        Gdk.Screen.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
    )
    _border_css_installed = True


def set_border(entry: Entry, on: bool):
    layout_config.set(panel_name(entry.widget), "border", str(on))
    if on:
        _install_border_css()
    context = entry.widget.get_style_context()
    if on:
        context.add_class(BORDER_CLASS)
        if type(entry.widget).__name__ in BORDER_COLORS:
            context.add_class(_border_color_class(type(entry.widget).__name__))
    else:
        context.remove_class(BORDER_CLASS)
        context.remove_class(_border_color_class(type(entry.widget).__name__))
    entry.widget.queue_draw()


def set_shown(entry: Entry, shown: bool):
    layout_config.set(panel_name(entry.widget), "visible", str(shown))
    container = entry.container
    if shown == container.get_visible():
        return

    context = container.get_style_context()
    if shown:
        if context.has_class(HIDDEN_CLASS):
            # Back to how it was
            context.remove_class(HIDDEN_CLASS)
            container.set_no_show_all(context.has_class(NO_SHOW_ALL_CLASS))
            context.remove_class(NO_SHOW_ALL_CLASS)
    elif not context.has_class(HIDDEN_CLASS):
        context.add_class(HIDDEN_CLASS)
        if container.get_no_show_all():
            context.add_class(NO_SHOW_ALL_CLASS)
        # Stop a `show_all()` further up from bringing it back
        container.set_no_show_all(True)
    if isinstance(entry.slot, PanelSlot):
        entry.slot.set_panel_visible(shown)
        return

    targets = [container]
    if entry.widget is not container:
        targets.append(entry.widget)
    if shown:
        for target in targets:
            target.show()
    else:
        for target in reversed(targets):
            target.hide()


_default_orders: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
"""The panel slots of each main box, in the order before any reordering"""


def _panel_slots(window: Gtk.Window) -> list[Gtk.Widget]:
    """The children of the main box that hold panels, top to bottom"""
    return list(dict.fromkeys(entry.slot for entry in find_entries(window)))


def _set_order(window: Gtk.Window, slots: list[Gtk.Widget]):
    """Arrange the panel `slots` in the places that panels take up now.

    Everything else (the menu bar, header widgets) stays where it is."""
    root = window.get_child()
    _default_orders.setdefault(root, _panel_slots(window))
    children = root.get_children()
    places = [i for i, child in enumerate(children) if child in slots]
    for place, slot in zip(places, slots, strict=True):
        children[place] = slot
    for position, child in enumerate(children):
        root.reorder_child(child, position)


def move(window: Gtk.Window, entry: Entry, position: int) -> bool:
    """Move `entry` to `position` among the panels, counted from 0 at the top.

    The panels in between move up or down to make room. Panels never go above
    the menu bar, as that isn't listed. Returns whether anything moved."""
    slots = _panel_slots(window)
    if not entry.movable or entry.slot not in slots:
        return False
    position = max(0, min(position, len(slots) - 1))
    if slots.index(entry.slot) == position:
        return False

    slots.remove(entry.slot)
    slots.insert(position, entry.slot)
    _set_order(window, slots)
    names = [panel_name(e.widget) for e in find_entries(window)]
    layout_config.setstringlist(WINDOW_SECTION, "order", names)
    return True


def has_moved(window: Gtk.Window) -> bool:
    default = _default_orders.get(window.get_child())
    return default is not None and default != _panel_slots(window)


def restore_order(window: Gtk.Window):
    """Put the panels back in their default order"""
    layout_config.remove_option(WINDOW_SECTION, "order")
    default = _default_orders.get(window.get_child())
    if default is not None:
        current = _panel_slots(window)
        _set_order(window, [slot for slot in default if slot in current])


def apply_layout(window: Gtk.Window):
    """Apply the saved order, visibility and borders to the panels of `window`.

    Sizing is applied by each `PanelSlot` itself, and the visibility of the
    queue by its `QueuePanel`."""
    order = layout_config.getstringlist(WINDOW_SECTION, "order", [])
    if order:

        def position(entry):
            name = panel_name(entry.widget)
            return order.index(name) if name in order else len(order)

        entries = sorted(find_entries(window), key=position)
        _set_order(window, list(dict.fromkeys(e.slot for e in entries)))

    for entry in find_entries(window):
        name = panel_name(entry.widget)
        if name != "queue" and not layout_config.getboolean(name, "visible", True):
            set_shown(entry, False)
        if layout_config.getboolean(name, "border", False):
            set_border(entry, True)


# --- the "Layout" window

DRAG_TARGET = "application/x-quodlibet-panel"
"""What a dragged row of the table carries: the name of its panel"""
HIDDEN_OPACITY = 0.4
"""How strongly the row of a hidden panel shows"""


class _DragHandle(Gtk.EventBox):
    """What a row of the table is dragged by"""

    def __init__(self, entry: Entry):
        super().__init__()
        self.entry = entry
        self.add(Gtk.Image.new_from_icon_name(Icons.OPEN_MENU, Gtk.IconSize.BUTTON))

        if not entry.movable:
            self.set_sensitive(False)
            self.set_tooltip_text(_("It shares its place with other panels"))
            return

        self.set_tooltip_text(_("Drag to reorder"))
        target = Gtk.TargetEntry.new(DRAG_TARGET, Gtk.TargetFlags.SAME_APP, 0)
        self.drag_source_set(
            Gdk.ModifierType.BUTTON1_MASK, [target], Gdk.DragAction.MOVE
        )
        self.connect("realize", self._on_realize)
        self.connect("drag-begin", self._on_drag_begin)
        self.connect("drag-data-get", self._on_drag_data_get)

    def _on_realize(self, widget):
        window = self.get_window()
        window.set_cursor(Gdk.Cursor.new_from_name(window.get_display(), "grab"))

    def _on_drag_begin(self, widget, context):
        label = Gtk.Label(label=self.entry.display_title, margin=6)
        label.show()
        Gtk.drag_set_icon_widget(context, label, 0, 0)

    def _on_drag_data_get(self, widget, context, selection, info, time):
        name = panel_name(self.entry.widget)
        selection.set(selection.get_target(), 8, name.encode("ascii"))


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


class PanelLayoutEditor(Gtk.Box):
    """A table of the panels, in the order of the UI"""

    def __init__(self, window):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self._window = window
        self._table = None
        self._rows = []
        self._row_details = []
        self._drop_gap = None
        self._refresh_source = 0
        self._step_shift = {}
        self._stack = None
        self._stack_handler = 0

        self._body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.pack_start(self._body, False, True, 0)

        buttons = Gtk.Box(spacing=6)
        buttons.set_halign(Gtk.Align.START)
        refresh = Gtk.Button.new_from_icon_name(Icons.VIEW_REFRESH, Gtk.IconSize.BUTTON)
        refresh.set_tooltip_text(_("Reload the list of panels"))
        refresh.connect("clicked", lambda *args: self.refresh())
        buttons.pack_start(refresh, False, True, 0)
        self._restore = Gtk.Button.new_from_icon_name(
            Icons.EDIT_UNDO, Gtk.IconSize.BUTTON
        )
        self._restore.set_tooltip_text(_("Restore the original order"))
        self._restore.connect("clicked", self._on_restore_clicked)
        buttons.pack_start(self._restore, False, True, 0)
        self._body.pack_end(buttons, False, True, 0)

        self.connect("destroy", self._on_destroy)
        self.refresh()
        self.show_all()

    def _on_destroy(self, *args):
        if self._refresh_source:
            GLib.source_remove(self._refresh_source)
            self._refresh_source = 0
        self._watch(None)

    def _watch(self, stack):
        """Follow `stack` for changes that are not made from this table."""
        if self._stack is stack:
            return
        if self._stack is not None and self._stack_handler:
            self._stack.disconnect(self._stack_handler)
        self._stack = stack
        self._stack_handler = (
            stack.connect("layout-changed", self._on_layout_changed)
            if stack is not None
            else 0
        )

    def _on_layout_changed(self, _stack):
        self._update_status()

    def _update_status(self, force_entry=None):
        """Show panel mode, configured value, and visibility."""
        for row, details in zip(self._rows, self._row_details, strict=True):
            entry, visible, visible_handler, *rest = row
            mode_control, mode_handler, value_entry = rest
            # Only showing the state, which must not be saved as a choice
            visible.handler_block(visible_handler)
            visible.set_active(entry.container.get_visible())
            visible.handler_unblock(visible_handler)
            # Only dimmed, not made insensitive: GTK 3 reports a wrong drop
            # position while a row is dragged over an insensitive widget
            opacity = 1.0 if entry.container.get_visible() else HIDDEN_OPACITY
            for widget in details:
                widget.set_opacity(opacity)
            mode = entry.slot.get_mode() if isinstance(entry.slot, PanelSlot) else FIXED
            mode_control.handler_block(mode_handler)
            mode_control.set_active_id(mode)
            mode_control.handler_unblock(mode_handler)
            if isinstance(entry.slot, PanelSlot):
                update_value = entry is force_entry or not value_entry.has_focus()
                if update_value:
                    if mode == PROPORTIONAL:
                        value = f"{entry.slot.get_weight():g}%"
                    else:
                        value = entry.slot.get_size_spec() or (
                            f"{entry.slot.get_size_px():g}px"
                        )
                    value_entry.set_text(value)
                    value_entry.get_style_context().remove_class("error")
                if update_value or not value_entry.get_style_context().has_class(
                    "error"
                ):
                    value_entry.set_tooltip_text(self._value_tooltip(mode))

    @staticmethod
    def _value_tooltip(mode):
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

    def refresh(self):
        """Rebuild the table from the current state of the window"""
        if self._table is not None:
            self._table.destroy()
            self._table = None
        self._rows = []
        self._row_details = []
        self._step_shift.clear()

        window = self._window
        self._restore.set_sensitive(has_moved(window))
        entries = find_entries(window)
        if not entries:
            table = Gtk.Label(label=_("No panels found."), xalign=0)
        else:
            table = self._build_table(entries)
        self._table = table
        self._body.pack_start(table, False, True, 0)
        table.show_all()
        parent = entries[0].slot.get_parent() if entries else None
        self._watch(parent if isinstance(parent, PanelStack) else None)
        self._update_status()

    def _build_table(self, entries: list[Entry]) -> Gtk.Grid:
        grid = Gtk.Grid(column_spacing=12, row_spacing=6)
        self._accept_drops(grid)

        # The column of checkboxes, between "#" and "Panel", has no header
        headers = {0: _("Move"), 1: _("#"), 3: _("Panel"), 4: _("Sizing")}
        headers[5] = _("Border")
        for column, text in headers.items():
            header = Gtk.Label(xalign=0)
            header.set_markup(f"<b>{util.escape(text)}</b>")
            grid.attach(header, column, 0, 1, 1)

        for row, entry in enumerate(entries, start=1):
            grid.attach(_DragHandle(entry), 0, row, 1, 1)

            number = Gtk.Label(label=str(row), xalign=1)
            title = Gtk.Label(xalign=0, hexpand=True)
            title.set_tooltip_text(entry.tooltip)
            grid.attach(number, 1, row, 1, 1)
            grid.attach(title, 3, row, 1, 1)
            title.set_text(entry.display_title)

            visible = Gtk.CheckButton(active=entry.container.get_visible())
            visible.set_tooltip_text(_("Visible"))
            visible_handler = visible.connect(
                "toggled", self._on_visible_toggled, entry
            )
            grid.attach(visible, 2, row, 1, 1)

            sizing = Gtk.Box(spacing=2)
            mode_control = Gtk.ComboBoxText()
            for mode in SIZING_MODES:
                mode_control.append(mode, _(mode.capitalize()))
            mode_control.set_active_id(
                entry.slot.get_mode() if isinstance(entry.slot, PanelSlot) else FIXED
            )
            mode_handler = mode_control.connect("changed", self._on_mode_changed, entry)
            sizing.pack_start(mode_control, False, True, 0)

            value_entry = Gtk.Entry(width_chars=7)
            # Or it would take over drags of rows that pass over it
            value_entry.drag_dest_unset()
            value_entry.set_tooltip_text(
                self._value_tooltip(mode_control.get_active_id())
            )
            value_entry.connect("activate", self._on_value_activate, entry)
            value_entry.connect("focus-out-event", self._on_value_focus_out, entry)
            value_entry.connect("changed", self._on_value_text_changed)
            sizing.pack_start(value_entry, False, True, 0)

            steppers = Gtk.Box()
            steppers.get_style_context().add_class("linked")
            for label, tooltip, direction in [
                ("−", _("Decrease value"), -1),
                ("+", _("Increase value"), 1),
            ]:
                step_button = Gtk.Button.new_with_label(label)
                step_button.set_tooltip_text(f"{tooltip} ({_('Shift-click for 10')})")
                step_button.connect("button-press-event", self._on_step_button_press)
                step_button.connect(
                    "clicked", self._on_step_clicked, entry, value_entry, direction
                )
                steppers.pack_start(step_button, False, True, 0)
            sizing.pack_start(steppers, False, True, 0)

            grid.attach(sizing, 4, row, 1, 1)

            border = Gtk.CheckButton(active=has_border(entry))
            border.connect("toggled", self._on_border_toggled, entry)
            grid.attach(border, 5, row, 1, 1)

            # What is greyed out while the panel is hidden
            self._row_details.append((number, title, sizing, border))
            self._rows.append(
                (
                    entry,
                    visible,
                    visible_handler,
                    mode_control,
                    mode_handler,
                    value_entry,
                )
            )

        return grid

    # --- reordering by drag and drop

    def _accept_drops(self, grid: Gtk.Grid):
        """Let rows be dropped anywhere on `grid`."""
        target = Gtk.TargetEntry.new(DRAG_TARGET, Gtk.TargetFlags.SAME_APP, 0)
        # The line between the rows is drawn here, instead of GTK's highlight
        grid.drag_dest_set(
            Gtk.DestDefaults.MOTION | Gtk.DestDefaults.DROP,
            [target],
            Gdk.DragAction.MOVE,
        )
        grid.connect("drag-motion", self._on_drag_motion)
        grid.connect("drag-leave", self._on_drag_leave)
        grid.connect("drag-data-received", self._on_drag_data_received)
        grid.connect_after("draw", self._on_draw_drop_line)

    def _row_bounds(self, grid: Gtk.Grid) -> list[tuple[int, int]]:
        """The top and bottom of each panel row, relative to `grid`."""
        bounds = []
        for row in range(1, len(self._rows) + 1):
            # The sizing controls are the tallest cell of a row
            cell = grid.get_child_at(4, row)
            _x, top = cell.translate_coordinates(grid, 0, 0)
            bounds.append((top, top + cell.get_allocated_height()))
        return bounds

    def _gap_at(self, grid: Gtk.Grid, y: int) -> int:
        """The gap between rows that is nearest to `y`: 0 is above the first."""
        return sum(y > (top + bottom) / 2 for top, bottom in self._row_bounds(grid))

    def _set_drop_gap(self, grid: Gtk.Grid, gap: int | None):
        if gap != self._drop_gap:
            self._drop_gap = gap
            grid.queue_draw()

    def _on_drag_motion(self, grid, context, x, y, time):
        self._set_drop_gap(grid, self._gap_at(grid, y))
        # Let GTK go on to set the drag status
        return False

    def _on_drag_leave(self, grid, context, time):
        self._set_drop_gap(grid, None)

    def _on_drag_data_received(self, grid, context, x, y, selection, info, time):
        name = (selection.get_data() or b"").decode("ascii")
        moved = self._drop_panel(name, self._gap_at(grid, y))
        context.finish(moved, False, time)

    def _drop_panel(self, name: str, gap: int) -> bool:
        """Move the panel called `name` into the `gap` between two rows."""
        entries = [row[0] for row in self._rows]
        names = [panel_name(entry.widget) for entry in entries]
        if name not in names:
            return False
        source = names.index(name)
        # Taking the row out moves the gaps below it up by one
        position = gap - 1 if gap > source else gap
        if not move(self._window, entries[source], position):
            return False
        # Not right away: the table holds the widget that is being dragged
        if not self._refresh_source:
            self._refresh_source = GLib.idle_add(self._on_refresh_idle)
        return True

    def _on_refresh_idle(self):
        self._refresh_source = 0
        self.refresh()
        return GLib.SOURCE_REMOVE

    def _on_draw_drop_line(self, grid, cairo_context):
        bounds = self._row_bounds(grid) if self._drop_gap is not None else []
        if not bounds:
            return False
        if self._drop_gap < len(bounds):
            y = bounds[self._drop_gap][0] - grid.get_row_spacing() / 2
        else:
            y = bounds[-1][1]
        context = grid.get_style_context()
        found, color = context.lookup_color("theme_selected_bg_color")
        if not found:
            color = context.get_color(context.get_state())
        Gdk.cairo_set_source_rgba(cairo_context, color)
        cairo_context.rectangle(0, y - 1, grid.get_allocated_width(), 2)
        cairo_context.fill()
        return False

    def _on_restore_clicked(self, button):
        restore_order(self._window)
        self.refresh()

    def _on_visible_toggled(self, button, entry):
        set_shown(entry, button.get_active())
        self._update_status()

    def _on_mode_changed(self, control, entry):
        if isinstance(entry.slot, PanelSlot):
            entry.slot.set_mode(control.get_active_id())
            self._update_status(force_entry=entry)

    def _on_value_activate(self, control, entry):
        self._commit_value(control, entry)

    def _on_value_focus_out(self, control, _event, entry):
        self._commit_value(control, entry)
        # Let GTK go on handling the event
        return False

    def _commit_value(self, control, entry):
        """Apply what was typed in `control` to the slot of `entry`."""
        if isinstance(entry.slot, PanelSlot):
            try:
                mode = entry.slot.get_mode()
                if mode == PROPORTIONAL:
                    value = control.get_text().strip()
                    if value.endswith("%"):
                        value = value[:-1].strip()
                    entry.slot.set_weight(float(value))
                else:
                    entry.slot.set_size_spec(control.get_text())
            except ValueError as error:
                control.get_style_context().add_class("error")
                control.set_tooltip_text(str(error))
                return
            control.get_style_context().remove_class("error")
            control.set_tooltip_text(self._value_tooltip(mode))
            if mode == PROPORTIONAL:
                control.set_text(f"{entry.slot.get_weight():g}%")
            else:
                control.set_text(entry.slot.get_size_spec())

    def _on_value_text_changed(self, value_entry):
        value_entry.set_width_chars(max(7, len(value_entry.get_text())))

    def _on_step_button_press(self, button, event):
        self._step_shift[button] = bool(event.state & Gdk.ModifierType.SHIFT_MASK)
        return False

    def _on_step_clicked(self, button, entry, value_entry, direction):
        if isinstance(entry.slot, PanelSlot):
            step = 10 if self._step_shift.pop(button, False) else 1
            mode = entry.slot.get_mode()
            try:
                if mode == PROPORTIONAL:
                    value = value_entry.get_text().strip()
                    if value.endswith("%"):
                        value = value[:-1].strip()
                    weight = float(value) + direction * step
                    entry.slot.set_weight(min(100, max(0, weight)))
                    value_entry.set_text(f"{entry.slot.get_weight():g}%")
                else:
                    size_spec = _step_size_spec(
                        value_entry.get_text(), direction * step, entry.widget
                    )
                    entry.slot.set_size_spec(size_spec)
                    value_entry.set_text(size_spec)
            except ValueError as error:
                value_entry.get_style_context().add_class("error")
                value_entry.set_tooltip_text(str(error))
                return
            value_entry.get_style_context().remove_class("error")
            value_entry.set_tooltip_text(self._value_tooltip(mode))

    def _on_border_toggled(self, button, entry):
        set_border(entry, button.get_active())


class LayoutWindow(UniqueWindow, PersistentWindowMixin):
    """Holds the `PanelLayoutEditor` of the main window.

    It is not modal, so that changes can be seen and tried out right away.
    Closing it keeps them.
    """

    def __init__(self, parent):
        if self.is_not_unique():
            return
        super().__init__(dialog=False)
        self.set_title(_("Layout"))
        self.set_border_width(12)
        self.set_transient_for(parent)
        self.enable_window_tracking("layout")

        self.editor = PanelLayoutEditor(parent)
        self.add(self.editor)
        self.editor.show()
