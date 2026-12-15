# Copyright 2026 Quod Libet fork contributors
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 2 of the License, or
# (at your option) any later version.

"""Drawing the border of a panel.

What the border looks like is saved in the layout file, which is the business
of `quodlibet.qltk.layouteditor`. This module only draws it.
"""

import weakref

from gi.repository import Gdk, Gtk

BORDER_CLASS = "ql-panel-layout-border"
BORDER_STYLES = (
    "solid",
    "dashed",
    "dotted",
    "double",
    "groove",
    "ridge",
    "inset",
    "outset",
)
DEFAULT_BORDER_STYLE = BORDER_STYLES[0]

# The CSS of each widget with a border, to be able to take it away again
_providers: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


def parse_color(text: str) -> str | None:
    """`text` as "#rrggbb", or `None` if it isn't a color"""
    rgba = Gdk.RGBA()
    if not rgba.parse(text):
        return None
    channels = (rgba.red, rgba.green, rgba.blue)
    return "#" + "".join(f"{round(c * 255):02x}" for c in channels)


def _css(color: str, style: str) -> bytes:
    # A "double" border needs room for its two lines and the gap between them
    width = 3 if style == "double" else 2
    return f".{BORDER_CLASS} {{ border: {width}px {style} {color}; }}".encode()


def remove_border(widget: Gtk.Widget):
    context = widget.get_style_context()
    context.remove_class(BORDER_CLASS)
    if provider := _providers.pop(widget, None):
        context.remove_provider(provider)
    widget.queue_resize()


def draw_border(widget: Gtk.Widget, color: str, style: str):
    """Give `widget` a border, replacing the one it may have"""
    remove_border(widget)
    provider = Gtk.CssProvider()
    provider.load_from_data(_css(color, style))
    context = widget.get_style_context()
    context.add_provider(provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    context.add_class(BORDER_CLASS)
    _providers[widget] = provider
