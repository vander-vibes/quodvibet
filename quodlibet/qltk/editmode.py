# Copyright 2026 Quod Libet fork contributors
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 2 of the License, or
# (at your option) any later version.

"""The "Edit Mode" of the main window: rearranging panels and panel stacks by
dragging them around in the window itself.

While it is on, `EditCanvas` covers the stacks. It paints a picture of each
panel, taken once, so the panels are neither redrawn nor get any input.
Moves are made in the real window right away. "Save" writes them to the layout
file, "Revert" goes back to the last saved arrangement.
"""

from dataclasses import dataclass

import cairo
from gi.repository import Gdk, GLib, Gtk

from quodlibet import _
from quodlibet.qltk import Icons
from quodlibet.qltk.layouteditor import (
    Arrangement,
    find_entries,
    listed_entries,
    move,
    move_stack,
    move_to_stack,
    panel_stacks,
    save_layout,
)
from quodlibet.qltk.msg import ErrorMessage
from quodlibet.qltk.paneleditor import UnsavedChangesPrompt
from quodlibet.qltk.panelslot import PanelSlot, PanelStack
from quodlibet.qltk.x import Button

MARGIN = 5
"""The space around each panel"""
HANDLE_HEIGHT = 20
"""The height of the handle at the top of each stack"""
DIM = 0.75
"""The opacity of the pictures of the panels"""
DRAG_THRESHOLD = 4


@dataclass
class Card:
    """One panel, or header widget, as shown on the canvas"""

    widget: Gtk.Widget
    stack: PanelStack
    area: Gdk.Rectangle
    surface: cairo.ImageSurface | None

    @property
    def movable(self) -> bool:
        return isinstance(self.widget, PanelSlot)


@dataclass
class Column:
    """One panel stack on the canvas"""

    stack: PanelStack
    area: Gdk.Rectangle
    handle: Gdk.Rectangle


def _rectangle(x, y, width, height) -> Gdk.Rectangle:
    rectangle = Gdk.Rectangle()
    rectangle.x, rectangle.y = int(x), int(y)
    rectangle.width, rectangle.height = max(1, int(width)), max(1, int(height))
    return rectangle


def _contains(area: Gdk.Rectangle, x: float, y: float) -> bool:
    return area.x <= x < area.x + area.width and area.y <= y < area.y + area.height


def _take_picture(widget: Gtk.Widget) -> cairo.ImageSurface | None:
    width = widget.get_allocated_width()
    height = widget.get_allocated_height()
    if not widget.get_mapped() or width < 1 or height < 1:
        return None
    scale = widget.get_scale_factor()
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, width * scale, height * scale)
    surface.set_device_scale(scale, scale)
    widget.draw(cairo.Context(surface))
    return surface


class EditCanvas(Gtk.DrawingArea):
    """Covers the panel stacks, and lets their contents be dragged around.

    `on_moved` is called after something was moved.
    """

    def __init__(self, window: Gtk.Window, on_moved):
        super().__init__(can_focus=True)
        self._window = window
        self._row = window.stack_row
        self._on_moved = on_moved
        self.columns: list[Column] = []
        self.cards: list[Card] = []
        self._press = None
        self._dragged = None
        self._pointer = (0, 0)
        # The places the pictures were taken at, and if they are to be checked
        self._places = None
        self._stale = True
        self.add_events(
            Gdk.EventMask.BUTTON_PRESS_MASK
            | Gdk.EventMask.BUTTON_RELEASE_MASK
            | Gdk.EventMask.POINTER_MOTION_MASK
            | Gdk.EventMask.KEY_PRESS_MASK
        )
        self._row_handler = self._row.connect_after(
            "size-allocate", lambda *args: self.schedule_capture()
        )
        self.connect("destroy", self._on_destroy)

    def _on_destroy(self, *args):
        if self._row.handler_is_connected(self._row_handler):
            self._row.disconnect(self._row_handler)

    def schedule_capture(self):
        """Look for changed places before the next drawing. Only then are the
        sizes of all widgets settled."""
        self._stale = True
        self.queue_draw()

    def capture(self):
        """Lay the panels out on the canvas, and take pictures of them.

        Nothing is done unless a panel or stack changed its place or size, so
        that what goes on in the panels doesn't show."""
        self._stale = False
        origin = self._row.get_allocation()
        stacks = []
        for stack in panel_stacks(self._window):
            allocation = stack.get_allocation()
            children = [
                (child, child.get_allocation())
                for child in stack.get_children()
                if child.get_visible() and child.get_allocated_height() > 1
            ]
            stacks.append((stack, allocation, children))
        places = [
            (widget, a.x, a.y, a.width, a.height)
            for stack, allocation, children in stacks
            for widget, a in [(stack, allocation), *children]
        ]
        if places == self._places:
            return
        self._places = places

        columns, cards = [], []
        for stack, allocation, children in stacks:
            left, top = allocation.x - origin.x, allocation.y - origin.y
            width, height = allocation.width, allocation.height
            handle = _rectangle(
                left + MARGIN, top + MARGIN, width - 2 * MARGIN, HANDLE_HEIGHT
            )
            columns.append(Column(stack, _rectangle(left, top, width, height), handle))
            # What is below the handle is squeezed to make room for it
            used = HANDLE_HEIGHT + MARGIN
            factor = max(0, height - used) / max(1, height)
            for child, place in children:
                card = _rectangle(
                    left + MARGIN,
                    top + used + (place.y - allocation.y) * factor + MARGIN,
                    width - 2 * MARGIN,
                    place.height * factor - 2 * MARGIN,
                )
                cards.append(Card(child, stack, card, _take_picture(child)))
        self.columns, self.cards = columns, cards

    # --- dragging

    def _card_at(self, x, y) -> Card | None:
        return next(
            (c for c in self.cards if c.movable and _contains(c.area, x, y)), None
        )

    def _column_at(self, x) -> Column:
        """The column at `x`, or the nearest one"""
        return min(
            self.columns,
            key=lambda c: max(c.area.x - x, 0, x - c.area.x - c.area.width + 1),
        )

    def _drop_place(self, x, y):
        """Where what is being dragged would go: the stack and the card to put
        it before (or `None` for the end), or the place among the stacks"""
        if isinstance(self._dragged, Column):
            others = [c for c in self.columns if c.stack is not self._dragged.stack]
            return sum(x > c.area.x + c.area.width / 2 for c in others)
        column = self._column_at(x)
        for card in self.cards:
            if (
                card.stack is column.stack
                and card.movable
                and card.widget is not self._dragged.widget
                and y < card.area.y + card.area.height / 2
            ):
                return column.stack, card.widget
        return column.stack, None

    def do_button_press_event(self, event):
        self.grab_focus()
        if event.button != 1:
            return True
        x, y = event.x, event.y
        handle = next((c for c in self.columns if _contains(c.handle, x, y)), None)
        item = handle or self._card_at(x, y)
        self._press = (item, x, y) if item else None
        return True

    def do_motion_notify_event(self, event):
        self._pointer = (event.x, event.y)
        if self._press is not None and self._dragged is None:
            item, x, y = self._press
            if max(abs(event.x - x), abs(event.y - y)) >= DRAG_THRESHOLD:
                self._dragged = item
        if self._dragged is not None:
            self.queue_draw()
        else:
            over = self._card_at(event.x, event.y) or any(
                _contains(c.handle, event.x, event.y) for c in self.columns
            )
            self._set_cursor("grab" if over else "default")
        return True

    def do_button_release_event(self, event):
        if event.button != 1:
            return True
        if self._dragged is not None:
            self.drop(event.x, event.y)
        self._press = self._dragged = None
        self.queue_draw()
        return True

    def do_key_press_event(self, event):
        if event.keyval == Gdk.KEY_Escape:
            self._press = self._dragged = None
            self.queue_draw()
        # Or keys such as Tab would take the focus to the panels
        return True

    def drop(self, x, y) -> bool:
        """Move what is being dragged to `x`, `y`. Returns whether it moved."""
        if isinstance(self._dragged, Column):
            moved = move_stack(
                self._window, self._dragged.stack, self._drop_place(x, y)
            )
        else:
            moved = self._drop_card(self._dragged, *self._drop_place(x, y))
        if moved:
            # The Layout window has to hear of it too
            self._row.on_widths_changed()
            self.schedule_capture()
            self._on_moved()
        return moved

    def _drop_card(self, card: Card, stack: PanelStack, before) -> bool:
        entries = find_entries(self._window)
        entry = next((e for e in entries if e.slot is card.widget), None)
        if entry is None:
            return False
        others = [
            e.slot
            for e in listed_entries(self._window, stack)
            if e.slot is not entry.slot
        ]
        position = others.index(before) if before in others else len(others)
        if entry.stack is stack:
            return move(self._window, entry, position)
        return move_to_stack(self._window, entry, stack, position)

    def _set_cursor(self, name):
        if window := self.get_window():
            window.set_cursor(Gdk.Cursor.new_from_name(window.get_display(), name))

    # --- drawing

    def _color(self, name, fallback):
        found, color = self.get_style_context().lookup_color(name)
        if not found:
            color = Gdk.RGBA()
            color.parse(fallback)
        return color

    def _paint(self, cr, card: Card, area: Gdk.Rectangle, opacity: float):
        Gdk.cairo_set_source_rgba(cr, self._color("theme_base_color", "#ffffff"))
        cr.rectangle(area.x, area.y, area.width, area.height)
        cr.fill()
        if card.surface is None:
            return
        device_scale = card.surface.get_device_scale()[0]
        width = card.surface.get_width() / device_scale
        height = card.surface.get_height() / device_scale
        scale = min(area.width / width, area.height / height)
        cr.save()
        cr.translate(
            area.x + (area.width - width * scale) / 2,
            area.y + (area.height - height * scale) / 2,
        )
        cr.scale(scale, scale)
        cr.set_source_surface(card.surface, 0, 0)
        cr.paint_with_alpha(opacity)
        cr.restore()

    def do_draw(self, cr):
        if self._stale:
            self.capture()
        background = self._color("theme_bg_color", "#eeeeee")
        foreground = self._color("theme_fg_color", "#333333")
        selected = self._color("theme_selected_bg_color", "#3584e4")
        # Opaque, so that nothing of the real panels shows through
        cr.set_source_rgb(background.red, background.green, background.blue)
        cr.paint()

        for column in self.columns:
            handle = column.handle
            cr.set_source_rgba(foreground.red, foreground.green, foreground.blue, 0.15)
            cr.rectangle(handle.x, handle.y, handle.width, handle.height)
            cr.fill()
            Gdk.cairo_set_source_rgba(cr, foreground)
            for line in range(3):
                cr.rectangle(
                    handle.x + handle.width / 2 - 12, handle.y + 5 + line * 4, 24, 2
                )
            cr.fill()

        for card in self.cards:
            self._paint(cr, card, card.area, DIM)

        if self._dragged is not None:
            self._draw_drag(cr, selected)
        return True

    def _draw_drag(self, cr, color):
        x, y = self._pointer
        place = self._drop_place(x, y)
        Gdk.cairo_set_source_rgba(cr, color)
        if isinstance(self._dragged, Column):
            others = [c for c in self.columns if c.stack is not self._dragged.stack]
            if not others:
                return
            if place < len(others):
                edge = others[place].area.x
            else:
                edge = others[-1].area.x + others[-1].area.width
            cr.rectangle(edge - 2, 0, 4, self.get_allocated_height())
            cr.fill()
            area = self._dragged.handle
            cr.rectangle(x - area.width / 2, y - area.height / 2, area.width, 4)
            cr.fill()
            return

        stack, before = place
        column = next(c for c in self.columns if c.stack is stack)
        cards = [
            c
            for c in self.cards
            if c.stack is stack and c.widget is not self._dragged.widget
        ]
        if before is not None:
            line = next(c.area.y for c in cards if c.widget is before) - MARGIN
        elif cards:
            line = cards[-1].area.y + cards[-1].area.height + MARGIN
        else:
            line = column.handle.y + column.handle.height + MARGIN
        cr.rectangle(column.handle.x, line - 2, column.handle.width, 4)
        cr.fill()
        # The picture of the panel follows the pointer
        area = self._dragged.area
        ghost = _rectangle(x - area.width / 2, y, area.width, area.height)
        self._paint(cr, self._dragged, ghost, DIM)


class EditMode:
    """Turns the "Edit Mode" of the main window on and off, following `action`.

    `overlay` holds the panel stacks, and `top_row` is the row of the menu
    bar, in whose middle the buttons show.
    """

    def __init__(self, window, top_row: Gtk.Box, overlay: Gtk.Overlay, action):
        self._window = window
        self._overlay = overlay
        self._action = action
        self.canvas = None
        self._saved = None
        self._focus_handler = 0

        self.buttons = Gtk.Box(spacing=6, border_width=2, no_show_all=True)
        self.save_button = Button(_("_Save"), Icons.DOCUMENT_SAVE)
        self.revert_button = Button(_("_Revert"), Icons.DOCUMENT_REVERT)
        self.cancel_button = Button(_("_Cancel"), Icons.PROCESS_STOP)
        self.save_button.connect("clicked", lambda *args: self.save())
        self.revert_button.connect("clicked", lambda *args: self.revert())
        self.cancel_button.connect("clicked", lambda *args: self.cancel())
        for button in (self.save_button, self.revert_button, self.cancel_button):
            button.show_all()
            self.buttons.pack_start(button, False, True, 0)
        top_row.set_center_widget(self.buttons)

        action.connect("toggled", self._on_toggled)
        window.connect("destroy", self._on_window_destroy)

    @property
    def active(self) -> bool:
        return self.canvas is not None

    def is_dirty(self) -> bool:
        """If there are unsaved moves"""
        if self._saved is None:
            return False
        return Arrangement.read(self._window, self._saved) != self._saved

    def save(self) -> bool:
        if not save_layout():
            ErrorMessage(
                self._window,
                _("Unable to save"),
                _("The layout file could not be written."),
            ).run()
            return False
        self._saved = Arrangement.read(self._window)
        self._update_buttons()
        return True

    def revert(self):
        """Go back to the last saved arrangement"""
        self._saved.apply(self._window)
        self._window.stack_row.on_widths_changed()
        self.canvas.schedule_capture()
        self._update_buttons()

    def cancel(self):
        """Revert, and leave Edit Mode"""
        self.revert()
        self._action.set_active(False)

    def _update_buttons(self):
        dirty = self.is_dirty()
        self.save_button.set_sensitive(dirty)
        self.revert_button.set_sensitive(dirty)

    def _on_toggled(self, action):
        if action.get_active():
            if not self.active:
                self._start()
        elif self.active:
            if self._confirm_leave():
                self._stop()
            else:
                action.set_active(True)

    def _start(self):
        self._saved = Arrangement.read(self._window)
        self.canvas = EditCanvas(self._window, self._update_buttons)
        self._overlay.add_overlay(self.canvas)
        self.canvas.show()
        self.buttons.show()
        self.canvas.grab_focus()
        self._focus_handler = self._window.connect("set-focus", self._on_set_focus)
        self._update_buttons()

    def _stop(self):
        self._window.disconnect(self._focus_handler)
        self._focus_handler = 0
        canvas, self.canvas = self.canvas, None
        canvas.destroy()
        self.buttons.hide()
        self._saved = None

    def _on_set_focus(self, window, widget):
        # Shortcuts, such as for searching, must not get into the panels
        if widget is not None and widget.is_ancestor(window.stack_row):
            GLib.idle_add(self._take_focus)

    def _take_focus(self):
        if self.canvas is not None:
            self.canvas.grab_focus()
        return GLib.SOURCE_REMOVE

    def _confirm_leave(self) -> bool:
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
        return UnsavedChangesPrompt(self._window, _("Layout")).run()

    def _on_window_destroy(self, *args):
        # Such as on quit: unsaved moves are dropped, and not written
        if self.active:
            if self.is_dirty():
                self._saved.apply(self._window)
            self._stop()
