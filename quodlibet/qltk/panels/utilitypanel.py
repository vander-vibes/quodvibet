# Copyright 2004-2005 Joe Wreschnig, Michael Urman, Iñigo Serna
#           2012 Christoph Reiter
#           2012-2023 Nick Boultbee
#           2017 Uriel Zajaczkovski
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 2 of the License, or
# (at your option) any later version.

from gi.repository import Gio, Gtk, GObject

from quodlibet import _, qltk
from quodlibet.qltk.notif import StatusBar, TaskController
from quodlibet.qltk.x import HighlightToggleButton


class QueueButton(HighlightToggleButton):
    def __init__(self, queue, queue_slot=None):
        # XXX: view-list isn't part of the fdo spec, so fall back t justify..
        gicon = Gio.ThemedIcon.new_from_names(
            [
                "view-list-symbolic",
                "format-justify-fill-symbolic",
                "view-list",
                "format-justify",
            ]
        )
        image = Gtk.Image.new_from_gicon(gicon, Gtk.IconSize.SMALL_TOOLBAR)

        super().__init__(image=image)

        self.set_name("ql-queue-button")
        qltk.add_css(
            self,
            """
            #ql-queue-button {
                padding: 0px;
            }
        """,
        )
        self.set_size_request(26, 26)

        self._queue = queue
        self._queue_slot = queue_slot
        self._queue_binding = queue.bind_property(
            "visible", self, "active", GObject.BindingFlags.SYNC_CREATE
        )
        self.connect("toggled", self._on_toggled)

        self.set_tooltip_text(_("Toggle queue visibility"))

    def _on_toggled(self, button):
        visible = button.get_active()
        if self._queue_slot is None:
            self._queue.set_visible(visible)
        else:
            self._queue_slot.set_panel_visible(visible)


class UtilityPanel(Gtk.HBox):
    """A strip of auxiliary controls and status information.

    It is deliberately not called a status bar: the Layout window can move it, and
    what it contains may change. It holds the play-order controls, the status
    and task display, and the queue toggle.

    The widgets sit in an inner row with margins. That keeps the padding
    inside the panel, so the Layout window can draw a border around the whole
    panel instead of around an inset child.
    """

    def __init__(self, play_order, queue, queue_slot=None):
        super().__init__()
        self.set_name("ql-utility-panel")
        self.get_style_context().add_class("primary-toolbar")
        qltk.add_css(
            self,
            "#ql-utility-panel { background-color: @theme_bg_color; }",
        )
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        row.set_margin_top(1)
        row.set_margin_bottom(4)
        row.set_margin_start(6)
        row.set_margin_end(6)
        self.pack_start(row, True, True, 0)

        row.pack_start(play_order, False, True, 0)
        self.status_bar = StatusBar(TaskController.default_instance)
        row.pack_start(self.status_bar, True, True, 0)
        queue_button = QueueButton(queue, queue_slot)

        row.pack_start(queue_button, False, True, 0)
