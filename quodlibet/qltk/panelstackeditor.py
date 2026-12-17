# Copyright 2026 Quod Libet fork contributors
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 2 of the License, or
# (at your option) any later version.

"""The "Panel Stack Editor": the view of the "Layout" window which lists the
panel stacks of the main window and the panels in them.

The layout itself is changed through `quodlibet.qltk.layouteditor`.
"""

from collections.abc import Callable
from functools import partial

from gi.repository import Gdk, GLib, Gtk

from quodlibet import _, qltk, util
from quodlibet.qltk import Icons
from quodlibet.qltk.getstring import GetStringDialog
from quodlibet.qltk.msg import ConfirmationPrompt, ErrorMessage
from quodlibet.qltk.panelslot import PanelStack
from quodlibet.qltk.sizingcontrol import SizingControl
from quodlibet.util.dprint import print_exc
from quodlibet.qltk.layouteditor import (
    AvailablePanel,
    DEFAULT_PANELS,
    Discard,
    Entry,
    add_panel,
    add_stack,
    available_panels,
    find_entries,
    has_moved,
    listed_entries,
    move,
    move_to_stack,
    panel_name,
    panel_stacks,
    remove_panel,
    remove_stack,
    restore_order,
    set_shown,
    unmark_removed,
)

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


class _PanelItem(Gtk.MenuItem):
    """An entry of the "+" menu with a "×" beside it.

    A menu item can't hold a button which works, so the menu checks with
    `is_on_close()` whether a click was on the "×".
    """

    def __init__(self, panel: AvailablePanel):
        super().__init__()
        self.panel = panel
        box = Gtk.Box(spacing=18)
        box.pack_start(Gtk.Label(label=panel.title, xalign=0), True, True, 0)
        self._close = Gtk.Image.new_from_icon_name(
            "window-close-symbolic", Gtk.IconSize.MENU
        )
        if panel.discard is None:
            # Kept, so that the entries line up
            self._close.set_opacity(0)
        box.pack_start(self._close, False, False, 0)
        self.add(box)
        self.set_tooltip_text(panel.tooltip)

    def is_on_close(self, x_root: float, y_root: float) -> bool:
        window = self._close.get_window()
        if self.panel.discard is None or window is None:
            return False
        _known, x, y = window.get_origin()
        area = self._close.get_allocation()
        # A few pixels around the icon count too
        return (
            -4 <= x_root - x - area.x < area.width + 4
            and -4 <= y_root - y - area.y < area.height + 4
        )


class PanelStackView(Gtk.Frame):
    """The wrapper of one panel stack: a table of its panels, in the order of
    the UI, and the "+" button to add some.

    `on_edit` is called with the `Entry` of a panel whose "Edit" button was
    pressed. Without it, those buttons are insensitive. `on_changed` is called
    after something was changed which other stacks may have to show.
    """

    def __init__(
        self,
        window: Gtk.Window,
        stack: PanelStack,
        on_edit: Callable[[Entry], None] | None,
        on_changed: Callable[[], None],
    ):
        super().__init__(valign=Gtk.Align.FILL)
        self._window = window
        self.stack = stack
        self._on_edit = on_edit
        self._on_changed = on_changed
        self._table = None
        self._rows = []
        self._row_details = []
        self._drop_gap = None
        self._refresh_source = 0
        self._add_menu = None

        self._body = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=6, border_width=6
        )
        self.add(self._body)
        # On the body, so that a stack without any rows can be dropped on too
        self._accept_drops(self._body)

        width = Gtk.Box(spacing=12)
        width.pack_start(Gtk.Label(label=_("Width"), xalign=0), False, True, 0)
        self.width = SizingControl(window.stack_row.sizing(stack), stack)
        width.pack_start(self.width, False, True, 0)
        self._body.pack_start(width, False, True, 0)

        self.remove_button = Gtk.Button.new_from_icon_name(
            "list-remove-symbolic", Gtk.IconSize.BUTTON
        )
        self.remove_button.set_tooltip_text(_("Remove this empty panel stack"))
        self.remove_button.set_halign(Gtk.Align.END)
        self.remove_button.set_no_show_all(True)
        self.remove_button.connect("clicked", self._on_remove_stack_clicked)
        self._body.pack_end(self.remove_button, False, True, 0)

        self.connect("destroy", self._on_destroy)
        self.refresh()

    @property
    def title(self) -> str:
        if self.stack is self._window.main_stack:
            return _("Main")
        stacks = [s for s in panel_stacks(self._window) if s is not self.stack]
        main = stacks.index(self._window.main_stack)
        left = panel_stacks(self._window).index(self.stack) <= main
        return _("Left") if left else _("Right")

    def _on_destroy(self, *args):
        if self._refresh_source:
            GLib.source_remove(self._refresh_source)
            self._refresh_source = 0

    def _schedule_refresh(self):
        if not self._refresh_source:
            self._refresh_source = GLib.idle_add(self._on_refresh_idle)

    def is_outdated(self) -> bool:
        """If the rows are not those of the panels in the stack"""
        listed = [e.slot for e in listed_entries(self._window, self.stack)]
        return [row[0].slot for row in self._rows] != listed

    def update_status(self):
        """Show the stack width and panel visibility."""
        self.width.update()
        for row, details in zip(self._rows, self._row_details, strict=True):
            entry, visible_button = row
            self._sync_visibility_button(visible_button, entry)
            # Only dimmed, not made insensitive: GTK 3 reports a wrong drop
            # position while a row is dragged over an insensitive widget
            opacity = 1.0 if entry.container.get_visible() else HIDDEN_OPACITY
            for widget in details:
                widget.set_opacity(opacity)

    def refresh(self):
        """Rebuild the table from the current state of the window"""
        if self._table is not None:
            self._table.destroy()
            self._table = None
        self._rows = []
        self._row_details = []

        self.set_label(self.title)
        entries = listed_entries(self._window, self.stack)
        table = self._build_table(entries)
        self._table = table
        self._body.pack_start(table, False, True, 0)
        table.show_all()
        removable = not entries and self.stack is not self._window.main_stack
        self.remove_button.set_visible(removable)
        self.update_status()

    def _build_table(self, entries: list[Entry]) -> Gtk.Grid:
        grid = Gtk.Grid(column_spacing=12, row_spacing=6)
        grid.connect_after("draw", self._on_draw_drop_line)

        headers = {0: _("Move"), 1: _("Panel")}
        for column, text in headers.items():
            header = Gtk.Label(xalign=0)
            header.set_markup(f"<b>{util.escape(text)}</b>")
            grid.attach(header, column, 0, 1, 1)

        add = Gtk.Button.new_from_icon_name("list-add-symbolic", Gtk.IconSize.BUTTON)
        add.set_tooltip_text(_("Add a panel"))
        add.set_hexpand(True)
        add.set_halign(Gtk.Align.FILL)
        add.connect("clicked", self._on_add_clicked)
        grid.attach(add, 0, len(entries) + 1, 6, 1)

        for row, entry in enumerate(entries, start=1):
            grid.attach(_DragHandle(entry), 0, row, 1, 1)

            title = Gtk.Label(xalign=0, hexpand=True)
            title.set_tooltip_text(entry.tooltip)
            grid.attach(title, 1, row, 1, 1)
            title.set_text(entry.display_title)

            edit = Gtk.Button.new_from_icon_name(
                "document-edit-symbolic", Gtk.IconSize.BUTTON
            )
            edit.set_relief(Gtk.ReliefStyle.NONE)
            edit.set_tooltip_text(_("Edit"))
            edit.set_sensitive(self._on_edit is not None)
            edit.connect("clicked", self._on_edit_clicked, entry)
            grid.attach(edit, 2, row, 1, 1)

            visible = Gtk.Button()
            visible.set_relief(Gtk.ReliefStyle.NONE)
            visible.connect("clicked", self._on_visibility_clicked, entry)
            self._sync_visibility_button(visible, entry)
            grid.attach(visible, 3, row, 1, 1)

            remove = Gtk.Button.new_from_icon_name(
                "list-remove-symbolic", Gtk.IconSize.BUTTON
            )
            remove.set_relief(Gtk.ReliefStyle.NONE)
            remove.set_tooltip_text(_("Remove this panel"))
            remove.connect("clicked", self._on_remove_clicked, entry)
            grid.attach(remove, 4, row, 1, 1)

            # What is greyed out while the panel is hidden
            self._row_details.append((title,))
            self._rows.append((entry, visible))

        return grid

    # --- reordering by drag and drop

    def _accept_drops(self, widget: Gtk.Widget):
        """Let rows, also of other stacks, be dropped anywhere on `widget`."""
        target = Gtk.TargetEntry.new(DRAG_TARGET, Gtk.TargetFlags.SAME_APP, 0)
        # The line between the rows is drawn here, instead of GTK's highlight
        widget.drag_dest_set(
            Gtk.DestDefaults.MOTION | Gtk.DestDefaults.DROP,
            [target],
            Gdk.DragAction.MOVE,
        )
        widget.connect("drag-motion", self._on_drag_motion)
        widget.connect("drag-leave", self._on_drag_leave)
        widget.connect("drag-data-received", self._on_drag_data_received)

    def _row_bounds(self, grid: Gtk.Grid) -> list[tuple[int, int]]:
        """The top and bottom of each panel row, relative to `grid`."""
        bounds = []
        for row in range(1, len(self._rows) + 1):
            # The title cell defines the row height
            cell = grid.get_child_at(1, row)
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

    def _gap_from(self, widget: Gtk.Widget, x: int, y: int) -> int:
        """The gap nearest to a position which is relative to `widget`"""
        _x, table_y = widget.translate_coordinates(self._table, x, y)
        return self._gap_at(self._table, table_y)

    def _on_drag_motion(self, widget, context, x, y, time):
        self._set_drop_gap(self._table, self._gap_from(widget, x, y))
        # Let GTK go on to set the drag status
        return False

    def _on_drag_leave(self, widget, context, time):
        self._set_drop_gap(self._table, None)

    def _on_drag_data_received(self, widget, context, x, y, selection, info, time):
        name = (selection.get_data() or b"").decode("ascii")
        moved = self._drop_panel(name, self._gap_from(widget, x, y))
        context.finish(moved, False, time)

    def _drop_panel(self, name: str, gap: int) -> bool:
        """Move the panel called `name` into the `gap` between two rows. It may
        come from another stack."""
        entries = find_entries(self._window)
        entry = next((e for e in entries if panel_name(e.widget) == name), None)
        if entry is None:
            return False
        if entry.stack is self.stack:
            names = [panel_name(row[0].widget) for row in self._rows]
            if name not in names:
                return False
            # Taking the row out moves the gaps below it up by one
            position = gap - 1 if gap > names.index(name) else gap
            moved = move(self._window, entry, position)
        else:
            moved = move_to_stack(self._window, entry, self.stack, gap)
        if not moved:
            return False
        # Not right away: a table holds the widget that is being dragged
        self._schedule_refresh()
        return True

    def _on_refresh_idle(self):
        self._refresh_source = 0
        self._on_changed()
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

    def _ask(self, title, text, value, button_label) -> str | None:
        """Ask for a line of text. `None` if cancelled."""
        dialog = GetStringDialog(
            qltk.get_top_parent(self),
            title,
            text,
            button_label=button_label,
            button_icon=Icons.DOCUMENT_SAVE,
        )
        return dialog.run(text=value)

    def _show_error(self, title, description):
        parent = qltk.get_top_parent(self)
        ErrorMessage(parent, title, description).run()

    def _build_add_menu(self) -> Gtk.Menu:
        menu = Gtk.Menu()

        def append(label, callback, *args, tooltip=None):
            item = Gtk.MenuItem(label=label)
            item.set_tooltip_text(tooltip)
            item.connect("activate", callback, *args)
            menu.append(item)
            return item

        append("-blank panel-", self._on_add_blank)

        # Adding a default panel which was removed or hidden shows it again
        entries = {panel_name(e.widget): e for e in find_entries(self._window)}
        for name in DEFAULT_PANELS:
            if entry := entries.get(name):
                item = append(entry.display_title, self._on_show_default, entry)
                # One which is shown in another stack is moved to this one
                item.set_sensitive(
                    entry.stack is not self.stack or not entry.container.get_visible()
                )

        menu.append(Gtk.SeparatorMenuItem())
        others = available_panels(self._window, self.stack)
        for panel in others:
            item = _PanelItem(panel)
            item.connect("activate", self._on_add_available, panel.add)
            menu.append(item)
        if not others:
            append(_("(none)"), lambda *args: None).set_sensitive(False)

        menu.connect("button-release-event", self._on_menu_button_release)
        menu.connect("key-press-event", self._on_menu_key_press)
        menu.show_all()
        return menu

    def _on_menu_button_release(self, menu, event):
        for item in menu.get_children():
            if isinstance(item, _PanelItem) and item.is_on_close(
                event.x_root, event.y_root
            ):
                self._close_menu_and_discard(menu, item.panel)
                # Or the entry would be activated
                return True
        return False

    def _on_menu_key_press(self, menu, event):
        item = menu.get_selected_item()
        if (
            event.keyval == Gdk.KEY_Delete
            and isinstance(item, _PanelItem)
            and item.panel.discard
        ):
            self._close_menu_and_discard(menu, item.panel)
            return True
        return False

    def _close_menu_and_discard(self, menu, panel):
        menu.popdown()
        # Not right away: the menu has to be gone before asking
        GLib.idle_add(self._discard, panel)

    def _confirm(self, discard: Discard) -> bool:
        dialog = ConfirmationPrompt(
            qltk.get_top_parent(self),
            discard.question,
            discard.detail,
            discard.button,
            discard.icon,
        )
        return dialog.run() == ConfirmationPrompt.RESPONSE_INVOKE

    def _discard(self, panel: AvailablePanel):
        if not self._confirm(panel.discard):
            return
        try:
            panel.discard.run()
        except Exception as error:
            print_exc()
            self._show_error(_("Unable to remove the panel"), str(error))
            return
        self._on_changed()

    def _on_add_clicked(self, button):
        if self._add_menu is not None:
            self._add_menu.destroy()
        self._add_menu = self._build_add_menu()
        self._add_menu.attach_to_widget(self, None)
        self._add_menu.popup_at_widget(
            button, Gdk.Gravity.SOUTH_WEST, Gdk.Gravity.NORTH_WEST, None
        )

    def _on_add_blank(self, item):
        text = self._ask(_("New Panel"), _("Name of the panel:"), "", _("_Create"))
        if text is not None:
            self._add(partial(add_panel, self._window, text, self.stack))

    def _on_show_default(self, item, entry):
        unmark_removed(panel_name(entry.widget))
        move_to_stack(self._window, entry, self.stack)
        set_shown(entry, True)
        self._on_changed()

    def _on_add_available(self, item, add):
        self._add(add)

    def _add(self, add):
        try:
            add()
        except Exception as error:
            print_exc()
            self._show_error(_("Unable to add the panel"), str(error))
            return
        self._on_changed()

    def _on_edit_clicked(self, button, entry):
        self._on_edit(entry)

    def _on_remove_clicked(self, button, entry):
        remove_panel(self._window, entry)
        self._on_changed()

    def _on_remove_stack_clicked(self, button):
        remove_stack(self._window, self.stack)
        self._on_changed()

    def _sync_visibility_button(self, button: Gtk.Button, entry: Entry):
        visible = entry.container.get_visible()
        icon = "view-reveal-symbolic" if visible else "view-conceal-symbolic"
        image = button.get_image()
        if isinstance(image, Gtk.Image):
            image.set_from_icon_name(icon, Gtk.IconSize.BUTTON)
        else:
            button.set_image(Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.BUTTON))
            button.get_image().show()
        button.set_tooltip_text(
            _("Hide this panel") if visible else _("Show this panel")
        )

    def _on_visibility_clicked(self, button, entry):
        set_shown(entry, not entry.container.get_visible())
        self.update_status()


class PanelStackEditor(Gtk.Box):
    """The panel stacks of the main window side by side, each in its
    `PanelStackView`, with buttons to add stacks to the left and right.
    """

    def __init__(
        self, window: Gtk.Window, on_edit: Callable[[Entry], None] | None = None
    ):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self._window = window
        self._on_edit = on_edit
        self._views = {}
        self._handlers = {}
        self._refresh_source = 0
        self._destroyed = False
        # Widths also change by dragging in the main window
        self._row_handler = window.stack_row.connect(
            "widths-changed", self._on_widths_changed
        )

        row = Gtk.Box(spacing=6)
        self.add_left = self._new_add_button(
            Gtk.PositionType.LEFT, _("Add a panel stack on the left")
        )
        row.pack_start(self.add_left, False, True, 0)
        self._stack_box = Gtk.Box(spacing=6)
        scroller = Gtk.ScrolledWindow(
            propagate_natural_width=True, propagate_natural_height=True
        )
        scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        scroller.add(self._stack_box)
        row.pack_start(scroller, True, True, 0)
        self.add_right = self._new_add_button(
            Gtk.PositionType.RIGHT, _("Add a panel stack on the right")
        )
        row.pack_start(self.add_right, False, True, 0)
        self.pack_start(row, True, True, 0)

        buttons = Gtk.Box(spacing=6, halign=Gtk.Align.START)
        reload_button = Gtk.Button.new_from_icon_name(
            Icons.VIEW_REFRESH, Gtk.IconSize.BUTTON
        )
        reload_button.set_tooltip_text(_("Reload the list of panels"))
        reload_button.connect("clicked", lambda *args: self.refresh())
        buttons.pack_start(reload_button, False, True, 0)
        self._restore = Gtk.Button.new_from_icon_name(
            Icons.EDIT_UNDO, Gtk.IconSize.BUTTON
        )
        self._restore.set_tooltip_text(_("Restore the original order"))
        self._restore.connect("clicked", self._on_restore_clicked)
        buttons.pack_start(self._restore, False, True, 0)
        self.pack_start(buttons, False, True, 0)

        self.connect("destroy", self._on_destroy)
        # A remembered window size may be from when there were fewer stacks
        self.connect("map", lambda *args: self._widen_window())
        self.refresh()
        self.show_all()

    def _new_add_button(self, side: Gtk.PositionType, tooltip: str) -> Gtk.Button:
        button = Gtk.Button.new_from_icon_name("list-add-symbolic", Gtk.IconSize.BUTTON)
        button.set_tooltip_text(tooltip)
        button.set_valign(Gtk.Align.FILL)
        button.connect("clicked", self._on_add_stack_clicked, side)
        return button

    @property
    def views(self) -> list[PanelStackView]:
        """The wrappers of the stacks, from left to right"""
        return [self._views[stack] for stack in panel_stacks(self._window)]

    @property
    def main_view(self) -> PanelStackView:
        return self._views[self._window.main_stack]

    def refresh(self):
        """Show the current stacks and their panels"""
        if self._destroyed:
            # A view may still have had a refresh queued
            return
        stacks = panel_stacks(self._window)
        for stack in [s for s in self._views if s not in stacks]:
            self._forget(stack)
        for position, stack in enumerate(stacks):
            view = self._views.get(stack)
            if view is None:
                view = PanelStackView(self._window, stack, self._on_edit, self.refresh)
                self._views[stack] = view
                # Plugins add and remove panels also while this is open
                self._handlers[stack] = stack.connect(
                    "layout-changed", self._on_layout_changed
                )
                self._stack_box.pack_start(view, False, True, 0)
                view.show_all()
            else:
                view.refresh()
            self._stack_box.reorder_child(view, position)
        self._restore.set_sensitive(has_moved(self._window))
        self._widen_window()

    def _forget(self, stack: PanelStack):
        # A removed stack has been destroyed, which disconnected it already
        handler = self._handlers.pop(stack)
        if stack.handler_is_connected(handler):
            stack.disconnect(handler)
        self._views.pop(stack).destroy()

    def _on_destroy(self, *args):
        self._destroyed = True
        if self._window.stack_row.handler_is_connected(self._row_handler):
            self._window.stack_row.disconnect(self._row_handler)
        if self._refresh_source:
            GLib.source_remove(self._refresh_source)
            self._refresh_source = 0
        self._views.clear()
        for stack, handler in self._handlers.items():
            if stack.handler_is_connected(handler):
                stack.disconnect(handler)
        self._handlers.clear()

    def _on_widths_changed(self, row):
        # Panels and stacks can also be moved in the main window
        stale = [v.stack for v in self._stack_box.get_children()] != row.get_stacks()
        if stale or any(
            view.is_outdated()
            for stack, view in self._views.items()
            if stack in row.get_stacks()
        ):
            if not self._refresh_source:
                self._refresh_source = GLib.idle_add(self._on_refresh_idle)
            return
        for stack, view in self._views.items():
            # One which was just removed has no sizing any more
            if stack in row.get_stacks():
                view.width.update()

    def _on_layout_changed(self, stack: PanelStack):
        view = self._views.get(stack)
        if view is None:
            return
        if view.is_outdated():
            if not self._refresh_source:
                self._refresh_source = GLib.idle_add(self._on_refresh_idle)
        else:
            view.update_status()

    def _on_refresh_idle(self):
        self._refresh_source = 0
        self.refresh()
        return GLib.SOURCE_REMOVE

    def _on_add_stack_clicked(self, button, side: Gtk.PositionType):
        add_stack(self._window, side)
        self.refresh()

    def _widen_window(self):
        """Make the window wide enough to see all stacks, if the screen allows.
        Beyond that they can be scrolled."""
        window = self.get_toplevel()
        if not isinstance(window, Gtk.Window):
            return
        _minimum, natural = window.get_preferred_size()
        width, height = window.get_size()
        if natural.width > width:
            window.resize(natural.width, height)

    def _on_restore_clicked(self, button):
        restore_order(self._window)
        self.refresh()
