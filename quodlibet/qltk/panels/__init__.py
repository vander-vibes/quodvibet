# Copyright 2004-2005 Joe Wreschnig, Michael Urman, Iñigo Serna
#           2012 Christoph Reiter
#           2012-2023 Nick Boultbee
#           2017 Uriel Zajaczkovski
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 2 of the License, or
# (at your option) any later version.

"""The panels of the main window.

A panel is a top-level part of the window that the Layout window can find,
hide, draw a border around, and move. A panel lives in a module named
``<role>panel.py`` after the class it holds, and is named ``*Panel`` after its
role, not after where it happens to be shown: the playback panel is still
called that when the Layout window moves it to the bottom, and the utility panel is
not tied to displaying a status.

Layout wrappers (``PanelSlot``) deliberately live outside this package. The
Layout window treats every class defined in here as a panel.
"""

from quodlibet.qltk.panels.browserpanel import BrowserPanel
from quodlibet.qltk.panels.playbackpanel import PlaybackPanel
from quodlibet.qltk.panels.pluginpanel import PluginPanel
from quodlibet.qltk.panels.queuepanel import QueuePanel
from quodlibet.qltk.panels.sidebarpanel import SidebarPanel
from quodlibet.qltk.panels.utilitypanel import UtilityPanel

__all__ = [
    "BrowserPanel",
    "PlaybackPanel",
    "PluginPanel",
    "QueuePanel",
    "SidebarPanel",
    "UtilityPanel",
]
