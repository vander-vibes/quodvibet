# Copyright 2004-2005 Joe Wreschnig, Michael Urman, Iñigo Serna
#           2012 Christoph Reiter
#           2012-2023 Nick Boultbee
#           2017 Uriel Zajaczkovski
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 2 of the License, or
# (at your option) any later version.

from gi.repository import Gtk

from quodlibet.qltk.layouteditor import layout_config, unmark_removed
from quodlibet.qltk.queue import QueueExpander
from quodlibet.qltk.resizehold import WidthHold


class QueuePanel(QueueExpander):
    """The play queue, as it is shown in the main window.

    This is a `QueueExpander` that also looks after what the main window used
    to do for it: whether it is shown is saved in the layout file (`queue`,
    `visible`), and it stays hidden when `show_all()` is called on a parent.

    Where the panel is placed, and how much room it gets, is up to the main
    window: it packs the panel in a `PanelSlot`.
    """

    def __init__(self, library, player):
        super().__init__(library, player)
        self._width_hold = WidthHold(self)

        # Not revealed by a `show_all()` further up; the setting decides
        self.set_no_show_all(True)
        self.set_visible(layout_config.getboolean("queue", "visible", False))

        # Connected only now, so that setting the initial state isn't saved
        self.connect("notify::visible", self._on_visible_changed)

    def do_size_allocate(self, allocation):
        held = self._width_hold.allocation_for(allocation)
        Gtk.Expander.do_size_allocate(self, held)

    def _on_visible_changed(self, panel, param):
        layout_config.set("queue", "visible", str(self.get_visible()))
        # The queue button can bring back a queue removed in the Layout window
        if self.get_visible():
            unmark_removed("queue")
