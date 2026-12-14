# Copyright 2026 Quod Libet fork contributors
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 2 of the License, or
# (at your option) any later version.

from gi.repository import Gtk

from quodlibet import _


class PluginPanel(Gtk.ScrolledWindow):
    """The panel of one plugin (see `UserInterfacePlugin`).

    It scrolls, as the content may be higher than the room it is given. The
    content belongs to the plugin, and outlives the panel: see `release()`.
    """

    removable = True

    def __init__(self, layout_name: str, title: str, content: Gtk.Widget):
        super().__init__()
        self.layout_name = layout_name
        self.display_title = title
        self.layout_tooltip = _("Provided by the plugin “%s”") % title
        self.set_shadow_type(Gtk.ShadowType.NONE)
        self.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)

        self._content = content
        self._box = Gtk.Box()
        self._box.pack_start(content, True, True, 0)
        self.add(self._box)
        self.show_all()

    def release(self):
        """Let go of the content, so it isn't destroyed with the panel"""
        self._box.remove(self._content)
