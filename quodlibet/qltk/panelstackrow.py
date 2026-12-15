# Copyright 2026 Quod Libet fork contributors
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 2 of the License, or
# (at your option) any later version.

"""The panel stacks of the main window side by side, and their widths.

The width of a stack is sized like the height of a panel: Locked and Fixed
stacks keep their configured width, and Fixed ones can be resized with a
handle. Proportional stacks divide the space left over after the others, by
their relative weights. Without a Proportional stack the window is kept as
wide as its content, or the stacks are centered when it cannot be resized.
"""

from gi.repository import Gdk, GLib, GObject, Gtk

from quodlibet import config
from quodlibet.qltk.panelslot import (
    FIXED,
    PROPORTIONAL,
    SIZING_MODES,
    PanelStack,
    limit_window_size,
    parse_size_spec,
)


class StackWidth:
    """The sizing of the width of one stack.

    It has the sizing methods of a `PanelSlot`, so that a `SizingControl` can
    edit either. Nothing but a width that is being dragged is kept here, all
    else is read from the store.
    """

    DEFAULT_MODE = PROPORTIONAL
    DEFAULT_WEIGHT = 100.0

    def __init__(self, row: "PanelStackRow", stack: PanelStack):
        self._row = row
        self._stack = stack
        self._live = None

    @property
    def section(self) -> str:
        """Where it is saved. A panel name can't contain a "-"."""
        return f"stack-{self._stack.stack_id}"

    def _read(self, option: str, default: str) -> str:
        return self._row.store.get(self.section, option, default)

    def get_mode(self) -> str:
        mode = self._read("mode", self.DEFAULT_MODE)
        return mode if mode in SIZING_MODES else self.DEFAULT_MODE

    def set_mode(self, mode: str):
        if mode not in SIZING_MODES:
            raise ValueError(f"Invalid stack sizing mode: {mode}")
        if mode == self.get_mode():
            return
        width = self._stack.get_allocated_width()
        self._row.store.set(self.section, "mode", mode)
        # A stack which gets its own width starts with the one it has
        if mode != PROPORTIONAL and self.get_size_spec() is None and width > 1:
            self._row.store.set(self.section, "size", f"{width}px")
        self._row.on_widths_changed()

    def get_size_spec(self) -> str | None:
        if self._live is not None:
            return self._live
        spec = self._read("size", "")
        try:
            parse_size_spec(spec, self._stack)
        except ValueError:
            return None
        return spec

    def get_size_px(self) -> float:
        spec = self.get_size_spec()
        if spec is None:
            return float(self._stack.get_allocated_width())
        return parse_size_spec(spec, self._stack)

    def set_size_spec(self, value, *, persist: bool = True):
        spec = str(value).strip()
        parse_size_spec(spec, self._stack)
        if persist:
            self._live = None
            self._row.store.set(self.section, "size", spec)
        else:
            self._live = spec
        self._row.on_widths_changed()

    def get_weight(self) -> float:
        try:
            weight = float(self._read("weight", ""))
        except ValueError:
            return self.DEFAULT_WEIGHT
        return weight if 0 <= weight <= 100 else self.DEFAULT_WEIGHT

    def set_weight(self, weight: float):
        if not 0 <= weight <= 100:
            raise ValueError("Enter a weight from 0 to 100")
        self._row.store.set(self.section, "weight", str(float(weight)))
        self._row.on_widths_changed()

    def forget(self):
        """Drop what was saved, when the stack is removed"""
        for option in ("mode", "size", "weight"):
            if self._row.store.has_option(self.section, option):
                self._row.store.remove_option(self.section, option)


class _WidthGrip(Gtk.EventBox):
    """The handle between two stacks that resizes one of them when dragged"""

    WIDTH = 6

    def __init__(self):
        super().__init__(no_show_all=True)
        self.stack = None
        """The stack it resizes, while it is shown"""
        self.direction = 1
        """1 if dragging to the right makes the stack wider, -1 otherwise"""
        self.set_size_request(self.WIDTH, -1)
        separator = Gtk.Separator(orientation=Gtk.Orientation.VERTICAL)
        separator.set_halign(Gtk.Align.CENTER)
        separator.show()
        self.add(separator)
        self.add_events(
            Gdk.EventMask.BUTTON_PRESS_MASK
            | Gdk.EventMask.BUTTON_RELEASE_MASK
            | Gdk.EventMask.BUTTON1_MOTION_MASK
        )
        self.connect("realize", self._on_realize)

    def _on_realize(self, widget):
        window = self.get_window()
        window.set_cursor(Gdk.Cursor.new_from_name(window.get_display(), "col-resize"))


class PanelStackRow(Gtk.Box):
    """The panel stacks of a window, side by side.

    There is always the main stack. Others can be added to either side of it.
    Their widths are saved in `store` (a `Config`, or the main config).

    `widths-changed` is emitted when the sizing of a stack changes.
    """

    __gsignals__ = {
        "widths-changed": (GObject.SignalFlags.RUN_LAST, None, ()),
    }

    MIN_SIDE_WIDTH = 60
    """The least width of a stack beside the main one, so that an empty one
    can be seen"""

    def __init__(self, main_stack: PanelStack, store=config):
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL)
        self.store = store
        self.main_stack = main_stack
        self._sizings = {}
        self._grips = []
        self._drag = None
        self._fit_source = 0
        self._fitted = None
        self._toplevel = None
        self._toplevel_handler = 0
        self.pack_start(main_stack, True, True, 0)
        self.connect("destroy", self._on_destroy)
        self.connect("hierarchy-changed", self._on_hierarchy_changed)

    def get_stacks(self) -> list[PanelStack]:
        """The stacks, from left to right"""
        return [c for c in self.get_children() if isinstance(c, PanelStack)]

    def sizing(self, stack: PanelStack) -> StackWidth:
        if stack not in self._sizings:
            self._sizings[stack] = StackWidth(self, stack)
        return self._sizings[stack]

    def add_stack(self, stack_id: str, side: Gtk.PositionType) -> PanelStack:
        """Add an empty stack at the far left or the far right"""
        stack = PanelStack(stack_id)
        stack.show()
        self.pack_start(stack, True, True, 0)
        if side == Gtk.PositionType.LEFT:
            self.reorder_child(stack, 0)
        # One handle per boundary is the most there can be
        grip = _WidthGrip()
        grip.connect("button-press-event", self._on_grip_press)
        grip.connect("motion-notify-event", self._on_grip_motion)
        grip.connect("button-release-event", self._on_grip_release)
        self._grips.append(grip)
        self.pack_start(grip, False, False, 0)
        self.on_widths_changed()
        return stack

    def remove_stack(self, stack: PanelStack):
        """Remove an empty stack. The main one stays."""
        if stack is self.main_stack or stack.get_children():
            raise ValueError("Only an empty stack beside the main one can be removed")
        self.sizing(stack).forget()
        del self._sizings[stack]
        self._drag = None
        self._grips.pop().destroy()
        stack.destroy()
        self.on_widths_changed()
        self.main_stack._schedule_fit()

    def on_widths_changed(self):
        self._update_grips()
        self._fitted = None
        self.queue_resize()
        self.emit("widths-changed")

    # --- handles

    def _update_grips(self):
        """Give each Fixed stack a handle on the side facing the main stack"""
        stacks = self.get_stacks()
        main = stacks.index(self.main_stack)
        taken = {}  # by boundary: 0 is between the first and the second stack
        fixed = [s for s in stacks if self.sizing(s).get_mode() == FIXED]
        # The side stacks first, which have only one side to choose from
        for stack in sorted(fixed, key=lambda s: s is self.main_stack):
            index = stacks.index(stack)
            if index == main:
                boundaries = [index, index - 1]
            else:
                boundaries = [index] if index < main else [index - 1]
            for boundary in boundaries:
                if 0 <= boundary < len(stacks) - 1 and boundary not in taken:
                    taken[boundary] = stack
                    break

        for boundary, grip in enumerate(self._grips):
            stack = taken.get(boundary)
            grip.stack = stack
            if stack is not None:
                grip.direction = 1 if stacks.index(stack) == boundary else -1
            grip.set_visible(stack is not None)

    def _on_grip_press(self, grip, event):
        if event.button != 1 or grip.stack is None:
            return False
        widths = self._layout_widths(self._available(self.get_allocated_width()))
        width = grip.stack.get_allocated_width()
        others = [s for s in self._proportional() if s is not grip.stack]
        room = max(
            0, self._available(self.get_allocated_width()) - sum(widths.values())
        )
        room += sum(max(0, widths[s] - self._minimum_width(s)) for s in others)
        window = self._window()
        if (
            not self._proportional()
            and window is not None
            and self.main_stack._window_can_fit(window)
        ):
            # The window grows along with the stack
            room = max(room, 100000)
        self._drag = (grip.stack, event.x_root, width, width + room)
        return True

    def _on_grip_motion(self, grip, event):
        if self._drag is None:
            return False
        stack, start_x, start, limit = self._drag
        wanted = start + grip.direction * (event.x_root - start_x)
        width = int(max(self._minimum_width(stack), min(limit, wanted)))
        self.sizing(stack).set_size_spec(f"{width}px", persist=False)
        return True

    def _on_grip_release(self, grip, event):
        if self._drag is None or event.button != 1:
            return False
        stack = self._drag[0]
        self._drag = None
        sizing = self.sizing(stack)
        if sizing._live is not None:
            sizing.set_size_spec(sizing._live)
        return True

    # --- widths

    def _minimum_width(self, stack: PanelStack) -> int:
        minimum, _natural = stack.get_preferred_width()
        if stack is self.main_stack:
            return minimum
        return max(minimum, self.MIN_SIDE_WIDTH)

    def _proportional(self) -> list[PanelStack]:
        return [
            s for s in self.get_stacks() if self.sizing(s).get_mode() == PROPORTIONAL
        ]

    def _base_width(self, stack: PanelStack) -> int:
        """The width before the spare space is shared out"""
        minimum = self._minimum_width(stack)
        sizing = self.sizing(stack)
        if sizing.get_mode() == PROPORTIONAL or sizing.get_size_spec() is None:
            return minimum
        return int(max(minimum, sizing.get_size_px()))

    def _grips_width(self) -> int:
        return sum(_WidthGrip.WIDTH for grip in self._grips if grip.stack is not None)

    def _required_width(self) -> int:
        return sum(map(self._base_width, self.get_stacks())) + self._grips_width()

    def _available(self, width: int) -> int:
        return max(0, width - self._grips_width())

    def _layout_widths(self, available: int) -> dict:
        stacks = self.get_stacks()
        widths = {s: self._base_width(s) for s in stacks}
        # Too narrow: the stacks above their minimum give up space
        overflow = max(0, sum(widths.values()) - available)
        spare = {s: widths[s] - self._minimum_width(s) for s in stacks}
        shrinkable = [s for s in stacks if spare[s] > 0]
        reduction = min(overflow, sum(spare[s] for s in shrinkable))
        for s, share in PanelStack._distribute(reduction, shrinkable, spare).items():
            widths[s] -= share
        proportional = self._proportional()
        weights = {s: self.sizing(s).get_weight() for s in proportional}
        extra = max(0, available - sum(widths.values()))
        for s, share in PanelStack._distribute(extra, proportional, weights).items():
            widths[s] += share
        return widths

    def do_get_request_mode(self):
        return Gtk.SizeRequestMode.CONSTANT_SIZE

    def do_get_preferred_width(self):
        minimum = self._required_width()
        natural = self._grips_width()
        for stack in self.get_stacks():
            if self.sizing(stack).get_mode() == PROPORTIONAL:
                natural += max(self._base_width(stack), stack.get_preferred_width()[1])
            else:
                natural += self._base_width(stack)
        return minimum, max(minimum, natural)

    def do_get_preferred_height(self):
        heights = [s.get_preferred_height() for s in self.get_stacks()]
        return max(h[0] for h in heights), max(h[1] for h in heights)

    def do_get_preferred_height_for_width(self, _width):
        return self.do_get_preferred_height()

    def do_get_preferred_width_for_height(self, _height):
        return self.do_get_preferred_width()

    def do_size_allocate(self, allocation):
        self.set_allocation(allocation)
        self.set_clip(allocation)
        available = self._available(allocation.width)
        widths = self._layout_widths(available)
        x = allocation.x
        if not self._proportional():
            x += max(0, available - sum(widths.values())) // 2
            required = self._required_width()
            # Only once for each size, as the window may not be able to follow
            if self._fitted != (required, allocation.width):
                self._fitted = (required, allocation.width)
                self._schedule_fit()
        elif self._fitted is not None:
            self._fitted = None
            self._schedule_fit()

        for index, stack in enumerate(self.get_stacks()):
            self._allocate_child(stack, x, widths[stack], allocation)
            x += widths[stack]
            if index < len(self._grips) and self._grips[index].stack is not None:
                self._allocate_child(
                    self._grips[index], x, _WidthGrip.WIDTH, allocation
                )
                x += _WidthGrip.WIDTH

    @staticmethod
    def _allocate_child(child, x, width, allocation):
        rectangle = Gdk.Rectangle()
        rectangle.x, rectangle.y = x, allocation.y
        rectangle.width, rectangle.height = max(1, width), allocation.height
        child.size_allocate(rectangle)

    def do_draw(self, cairo_context):
        for child in self.get_children():
            self.propagate_draw(child, cairo_context)
        return False

    # --- fitting the window to the content, as `PanelStack` does for height

    def _window(self) -> Gtk.Window | None:
        toplevel = self.get_toplevel()
        return toplevel if isinstance(toplevel, Gtk.Window) else None

    def _schedule_fit(self):
        if not self._fit_source:
            self._fit_source = GLib.idle_add(self._on_fit_idle)

    def _on_fit_idle(self):
        self._fit_source = 0
        window = self._window()
        if window is None or not window.get_realized():
            return GLib.SOURCE_REMOVE
        if self._proportional() or not self.main_stack._window_can_fit(window):
            limit_window_size(window, width=None)
            return GLib.SOURCE_REMOVE
        allocated = self.get_allocated_width()
        target = window.get_allocated_width() + self._required_width() - allocated
        limit_window_size(window, width=target)
        if abs(target - window.get_allocated_width()) >= 2:
            window.resize(max(1, target), max(1, window.get_allocated_height()))
        return GLib.SOURCE_REMOVE

    def _on_hierarchy_changed(self, _widget, _previous_toplevel):
        window = self._window()
        if window is self._toplevel:
            return
        if self._toplevel_handler:
            self._toplevel.disconnect(self._toplevel_handler)
        self._toplevel = window
        self._toplevel_handler = (
            window.connect("window-state-event", self._on_window_state) if window else 0
        )

    def _on_window_state(self, _window, event):
        if event.changed_mask & PanelStack._FIT_STATES:
            self._fitted = None
            self.queue_resize()
        return False

    def _on_destroy(self, _widget):
        if self._fit_source:
            GLib.source_remove(self._fit_source)
            self._fit_source = 0
        if self._toplevel_handler:
            self._toplevel.disconnect(self._toplevel_handler)
            self._toplevel_handler = 0
