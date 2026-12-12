# Copyright 2026 Quod Libet fork contributors
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 2 of the License, or
# (at your option) any later version.

"""Holds the width of a widget's contents while it is being resized.

A list renders all of its visible rows again whenever a column width changes,
which is too slow to do for every step of a window resize.
"""

from gi.repository import Gdk, GLib

SETTLE_MS = 150
"""A resize is over once the width has not changed for this long"""


class WidthHold:
    """Decides which width the contents of `widget` get while it is resized.

    The first change of width applies at once, so that maximizing or tiling a
    window is not delayed. Changes which follow closely are held back until
    the width settles. Call `width_for()` from `do_size_allocate()`.
    """

    def __init__(self, widget, settle_ms=SETTLE_MS):
        self._widget = widget
        self._settle_ms = settle_ms
        self._width = None
        self._latest = None
        self._source = 0
        widget.connect("unmap", self._cancel)
        widget.connect("destroy", self._cancel)

    @property
    def holding(self) -> bool:
        return self._width != self._latest

    def width_for(self, allocated_width: int) -> int:
        """The width to give the contents, now that this one is allocated"""

        if not self._widget.get_mapped():
            self._cancel()
            self._width = self._latest = allocated_width
        elif allocated_width != self._latest:
            resizing = bool(self._source)
            self._cancel()
            self._source = GLib.timeout_add(self._settle_ms, self._on_settled)
            self._latest = allocated_width
            if not resizing:
                self._width = allocated_width
        elif not self._source:
            self._width = allocated_width
        return self._width

    def allocation_for(self, allocation: Gdk.Rectangle) -> Gdk.Rectangle:
        """A copy of `allocation`, with the width to give the contents"""

        held = Gdk.Rectangle()
        held.x, held.y = allocation.x, allocation.y
        held.width = self.width_for(allocation.width)
        held.height = allocation.height
        return held

    def _on_settled(self):
        self._source = 0
        if self.holding:
            self._widget.queue_resize()
            # Contents which were stretched meanwhile are drawn properly now
            self._widget.queue_draw()
        return GLib.SOURCE_REMOVE

    def _cancel(self, *args):
        if self._source:
            GLib.source_remove(self._source)
            self._source = 0
