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

from quodlibet import print_d
from quodlibet.qltk.layouteditor import layout_config
from quodlibet.qltk.x import Notebook


class SidebarPanel(Notebook):
    """The pages that the plugins add (see `UserInterfacePlugin`).

    Hidden as long as there is no page. Where the panel is placed, and how
    much room it gets, is up to the main window: it packs the panel in a
    `PanelSlot`.

    The pages are made for a column, and some are tall. A strip may be less
    high than they are, and a page that doesn't fit would overflow it and hide
    behind what is above. So every page scrolls instead.
    """

    def __init__(self):
        super().__init__()
        # Not revealed by a `show_all()` further up: only a page does that
        self.set_no_show_all(True)

    @property
    def empty(self) -> bool:
        return not self.get_children()

    def add_sidebar(self, box: Gtk.Widget, name: str) -> Gtk.Widget:
        """Adds `box` as a page called `name`, and shows the panel.

        Returns the widget to give to `remove_sidebar()`."""

        vbox = Gtk.Box(margin=0)
        vbox.pack_start(box, True, True, 0)
        vbox.show()

        page = Gtk.ScrolledWindow()
        page.set_shadow_type(Gtk.ShadowType.NONE)
        page.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        page.add(vbox)
        page.show_all()

        self.append_page(page, label=name)
        self.set_tab_detachable(page, False)
        self._reveal()
        return page

    def remove_sidebar(self, widget: Gtk.Widget):
        """Removes a page that was added by `add_sidebar()`"""

        self.remove_page(self.page_num(widget))
        if self.empty:
            print_d("Hiding sidebar")
            self.hide()

    def _reveal(self):
        # `show_all()` does nothing with `no_show_all` set, but the panel and
        # what is in it (tab labels, pages) have to be shown
        self.set_no_show_all(False)
        self.show_all()
        self.set_no_show_all(True)
        # A new page must not bring back a panel hidden in the Layout window
        if not layout_config.getboolean("sidebar", "visible", True):
            self.hide()
