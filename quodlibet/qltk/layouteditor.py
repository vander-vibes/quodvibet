# Copyright 2026 Quod Libet fork contributors
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 2 of the License, or
# (at your option) any later version.

"""The layout of the main window's panels, and the "Layout" window to edit it.

Panels are discovered by walking the main window's widget tree, so a new panel
shows up as soon as its class is defined in `quodlibet.qltk.panels`.

The layout (order, visibility, borders, sizing modes, sizes and weights) is
saved in its own file, `layout`, in the user directory: one section per panel,
named after it (`PlaybackPanel` is `[playback]`), and `[window]` for what is
about the window as a whole.

Panels can be added to the default ones from the "Layout" window: those that
plugins provide, and blank ones, for which a source file is written into
`quodlibet.qltk.panels`, to be filled in by a developer.

The panels are in one or more stacks, side by side (see
`quodlibet.qltk.panelstackrow`). The
"Layout" window lists them in the `PanelStackEditor` of
`quodlibet.qltk.panelstackeditor`.

The settings of a single panel are edited in the "Panel Editor" (see
`quodlibet.qltk.paneleditor`), the other view of the "Layout" window.
"""

import contextlib
import importlib
import importlib.util
import inspect
import os
import re
import shutil
import string
import sys
import weakref
from collections.abc import Callable
from configparser import Error
from dataclasses import dataclass
from functools import partial

from gi.repository import Gtk

import quodlibet
from quodlibet import _, print_d, print_w
from quodlibet.plugins import PluginManager
from quodlibet.plugins.gui import UserInterfacePlugin
from quodlibet.qltk import Icons
from quodlibet.qltk.panelborder import (
    BORDER_CLASS,
    BORDER_STYLES,
    DEFAULT_BORDER_STYLE,
    draw_border,
    parse_color,
    remove_border,
)
from quodlibet.qltk.panelslot import PanelSlot, PanelStack
from quodlibet.qltk.window import PersistentWindowMixin, UniqueWindow
from quodlibet.util.config import Config
from quodlibet.util.dprint import print_exc

# --- the layout file

LAYOUT_FILENAME = "layout"
WINDOW_SECTION = "window"
ADDED_OPTION = "added_panels"
"""The names of the panels that were added to the default ones"""
STACKS_OPTION = "stacks"
"""The ids of the panel stacks, from left to right"""
STACK_OPTION = "stack"
"""The stack of a panel, unless it is in the main one"""
REMOVED_OPTION = "removed_panels"
"""The default and plugin panels that were removed, and so are not shown"""
NEW_PANEL_SIZE = "60px"
"""The height a blank panel starts with, as it may have no content to size it"""
PLUGIN_PANEL_SIZE = "150px"
"""The height a plugin panel starts with: it scrolls, so asks for hardly any"""
DEFAULT_PANELS = ("playback", "browser", "queue", "utility")
"""The default panels offered by the "+" menu, in its order"""
RESERVED_NAMES = {*DEFAULT_PANELS, "sidebar", "plugin", WINDOW_SECTION}
"""Names which a new panel can't have"""


class LayoutConfig(Config):
    """A `Config` which adds missing sections when an option is set."""

    def set(self, section, option, value):
        if not self.has_section(section):
            self.add_section(section)
        super().set(section, option, value)

    def remove_section(self, section):
        """Forget all options of `section`, if there is one"""
        self._config.remove_section(section)

    def sections(self) -> list[str]:
        return self._config.sections()


layout_config = LayoutConfig()
_filename = None


def default_layout_path():
    return os.path.join(quodlibet.get_user_dir(), LAYOUT_FILENAME)


def init_layout(filename=None):
    """Load the layout from `filename`.

    Without a filename the layout is empty, and `save_layout()` does nothing."""

    global _filename

    layout_config.clear()
    _filename = filename
    if filename is None:
        return
    try:
        layout_config.read(filename)
    except (OSError, Error):
        print_w(f"Reading layout file {filename!r} failed.")
        layout_config.clear()
        # keep the broken file, as it is going to be overwritten
        try:
            shutil.copy(filename, filename + ".not-valid")
        except OSError:
            pass


def save_layout() -> bool:
    """Write the layout file. Returns `False` if that failed."""
    if _filename is None:
        return True
    try:
        layout_config.write(_filename)
    except OSError:
        print_w("Unable to write the layout file.")
        return False
    return True


# --- the panels

PANELS_PACKAGE = "quodlibet.qltk.panels"

# The default border color of each panel
BORDER_COLORS = {
    "BrowserPanel": "#e5484d",
    "PlaybackPanel": "#3584e4",
    "SidebarPanel": "#33d17a",
    "QueuePanel": "#ff7800",
    "UtilityPanel": "#9141ac",
    # all panels which are not default ones
    "AddedPanel": "#e5a50a",
}
# The state is kept as style classes on the widgets themselves
HIDDEN_CLASS = "ql-panel-layout-hidden"
"""Hidden from the Layout window"""
NO_SHOW_ALL_CLASS = "ql-panel-layout-no-show-all"
"""Had `no_show_all` set before we hid it, and gets it back"""


def panel_name(panel: Gtk.Widget) -> str:
    """The name of a panel, as used for its section in the layout file

    A class which is used for several panels names each with `layout_name`."""
    default = type(panel).__name__.removesuffix("Panel").lower()
    return getattr(panel, "layout_name", default)


@dataclass
class Entry:
    """One row of the list"""

    title: str
    widget: Gtk.Widget
    """The panel itself"""
    container: Gtk.Widget
    """What gets hidden: the panel, or whatever wraps it in the main box"""
    slot: Gtk.Widget
    """The child of a panel stack that it is in"""

    @property
    def stack(self) -> PanelStack:
        return self.slot.get_parent()

    @property
    def movable(self) -> bool:
        """If it has its place in a stack to itself"""
        return self.container is self.slot

    @property
    def added(self) -> bool:
        """If it was added to the panels, rather than being a default one"""
        return getattr(self.widget, "removable", False)

    @property
    def tooltip(self) -> str:
        if tooltip := getattr(self.widget, "layout_tooltip", None):
            return tooltip
        cls = type(self.widget)
        name = f"{cls.__module__}.{cls.__name__}"
        # Where to find the file of a panel that is there to be worked on
        return f"{name}\n{inspect.getfile(cls)}" if self.added else name

    @property
    def default_title(self) -> str:
        """What the panel is called, unless it was renamed"""
        default = self.title.removesuffix("Panel")
        return getattr(self.widget, "display_title", default)

    @property
    def display_title(self) -> str:
        name = panel_name(self.widget)
        return layout_config.get(name, "title", self.default_title)


def set_title(entry: Entry, title: str):
    """Rename a panel. This only changes what the "Layout" window calls it.

    An empty `title` goes back to the default one."""
    name = panel_name(entry.widget)
    title = title.strip()
    if title and title != entry.default_title:
        layout_config.set(name, "title", title)
    elif layout_config.has_option(name, "title"):
        layout_config.remove_option(name, "title")


def is_panel(widget: Gtk.Widget) -> bool:
    module = type(widget).__module__
    return module == PANELS_PACKAGE or module.startswith(PANELS_PACKAGE + ".")


def _find_panel(widget: Gtk.Widget) -> Gtk.Widget | None:
    """The first panel in `widget`, or in its descendants.

    Looks at the widget before its children, so the innermost parts of a
    panel (such as its buttons) are never mistaken for panels."""
    if is_panel(widget):
        return widget
    if isinstance(widget, Gtk.Container):
        for child in widget.get_children():
            found = _find_panel(child)
            if found is not None:
                return found
    return None


def _entries_in(child: Gtk.Widget, slot: Gtk.Widget) -> list[Entry]:
    """The entries in `child`, which is `slot` or part of it."""
    # A panel may be wrapped in something plain, such as a resizable panel in
    # its `PanelSlot`.
    panel = _find_panel(child)
    if panel is None:
        return []
    return [Entry(type(panel).__name__, panel, child, slot)]


def create_slot(panel: Gtk.Widget, **kwargs) -> PanelSlot:
    """A `PanelSlot` for `panel` which keeps its settings in the layout file"""
    return PanelSlot(
        panel,
        panel_name(panel),
        store=layout_config,
        mode_option="mode",
        size_option="size",
        weight_option="weight",
        **kwargs,
    )


def find_entries(window: Gtk.Window) -> list[Entry]:
    """The panels of the main window: stack by stack from left to right, and
    each from top to bottom.

    The children of a Gtk.Box are listed in the order they appear on screen,
    also when `pack_start()` and `pack_end()` are mixed."""
    row = getattr(window, "stack_row", None)
    if row is None:
        return []

    entries = []
    for stack in row.get_stacks():
        for child in stack.get_children():
            # Widgets that plugins add to the window header are not panels.
            # Skipping them keeps the list about panels and stops them from
            # being moved by mistake.
            entries.extend(_entries_in(child, child))
    return entries


def _has_class(widget: Gtk.Widget, name: str) -> bool:
    return widget.get_style_context().has_class(name)


def has_border(entry: Entry) -> bool:
    return _has_class(entry.widget, BORDER_CLASS)


def _border_type(entry: Entry) -> str:
    return "AddedPanel" if entry.added else type(entry.widget).__name__


def default_border_color(entry: Entry) -> str:
    return BORDER_COLORS.get(_border_type(entry), BORDER_COLORS["AddedPanel"])


def get_border_color(entry: Entry) -> str:
    """The color of the panel's border, as "#rrggbb" """
    saved = layout_config.get(panel_name(entry.widget), "border_color", "")
    return parse_color(saved) or default_border_color(entry)


def get_border_style(entry: Entry) -> str:
    """One of `BORDER_STYLES`"""
    name = panel_name(entry.widget)
    saved = layout_config.get(name, "border_style", DEFAULT_BORDER_STYLE)
    return saved if saved in BORDER_STYLES else DEFAULT_BORDER_STYLE


def _set_border_option(entry: Entry, option: str, value: str, default: str):
    """Save a part of the border's look, and redraw a border which is shown"""
    name = panel_name(entry.widget)
    if value != default:
        layout_config.set(name, option, value)
    elif layout_config.has_option(name, option):
        layout_config.remove_option(name, option)
    if has_border(entry):
        draw_border(entry.widget, get_border_color(entry), get_border_style(entry))


def set_border_color(entry: Entry, color: str):
    parsed = parse_color(color)
    if parsed is None:
        raise ValueError(f"Invalid border color: {color}")
    _set_border_option(entry, "border_color", parsed, default_border_color(entry))


def set_border_style(entry: Entry, style: str):
    if style not in BORDER_STYLES:
        raise ValueError(f"Invalid border style: {style}")
    _set_border_option(entry, "border_style", style, DEFAULT_BORDER_STYLE)


def set_border(entry: Entry, on: bool):
    layout_config.set(panel_name(entry.widget), "border", str(on))
    if on:
        draw_border(entry.widget, get_border_color(entry), get_border_style(entry))
    else:
        remove_border(entry.widget)


def set_shown(entry: Entry, shown: bool):
    layout_config.set(panel_name(entry.widget), "visible", str(shown))
    container = entry.container
    if shown == container.get_visible():
        return

    context = container.get_style_context()
    if shown:
        if context.has_class(HIDDEN_CLASS):
            # Back to how it was
            context.remove_class(HIDDEN_CLASS)
            container.set_no_show_all(context.has_class(NO_SHOW_ALL_CLASS))
            context.remove_class(NO_SHOW_ALL_CLASS)
    elif not context.has_class(HIDDEN_CLASS):
        context.add_class(HIDDEN_CLASS)
        if container.get_no_show_all():
            context.add_class(NO_SHOW_ALL_CLASS)
        # Stop a `show_all()` further up from bringing it back
        container.set_no_show_all(True)
    if isinstance(entry.slot, PanelSlot):
        entry.slot.set_panel_visible(shown)
        return

    targets = [container]
    if entry.widget is not container:
        targets.append(entry.widget)
    if shown:
        for target in targets:
            target.show()
    else:
        for target in reversed(targets):
            target.hide()


# --- the panel stacks


def panel_stacks(window: Gtk.Window) -> list[PanelStack]:
    """The stacks of the main window, from left to right"""
    return window.stack_row.get_stacks()


def _saved_stack(window: Gtk.Window, name: str) -> PanelStack:
    """The stack the panel called `name` belongs in"""
    stack_id = layout_config.get(name, STACK_OPTION, PanelStack.MAIN_ID)
    stacks = panel_stacks(window)
    return next((s for s in stacks if s.stack_id == stack_id), window.main_stack)


def _set_saved_stack(name: str, stack: PanelStack):
    if stack.stack_id != PanelStack.MAIN_ID:
        layout_config.set(name, STACK_OPTION, stack.stack_id)
    elif layout_config.has_option(name, STACK_OPTION):
        layout_config.remove_option(name, STACK_OPTION)


def _save_stack_ids(window: Gtk.Window):
    ids = [stack.stack_id for stack in panel_stacks(window)]
    if ids != [PanelStack.MAIN_ID]:
        layout_config.setstringlist(WINDOW_SECTION, STACKS_OPTION, ids)
    elif layout_config.has_option(WINDOW_SECTION, STACKS_OPTION):
        layout_config.remove_option(WINDOW_SECTION, STACKS_OPTION)


def add_stack(window: Gtk.Window, side: Gtk.PositionType) -> PanelStack:
    """Add an empty panel stack at the far left or right of the main window"""
    used = {stack.stack_id for stack in panel_stacks(window)}
    number = 1
    while f"stack{number}" in used:
        number += 1
    stack = window.stack_row.add_stack(f"stack{number}", side)
    _save_stack_ids(window)
    return stack


def remove_stack(window: Gtk.Window, stack: PanelStack):
    """Remove a stack with no listed panels.

    Raises `ValueError` for the main stack, or one with panels."""
    listed = any(e.stack is stack for e in listed_entries(window))
    if stack is window.main_stack or listed:
        raise ValueError(_("This stack can't be removed."))
    # Removed default panels are still there, only hidden
    for entry in find_entries(window):
        if entry.stack is stack:
            _relocate(entry.slot, window.main_stack)
    # A new stack of this id must not get the panels which were in this one
    for section in layout_config.sections():
        if layout_config.get(section, STACK_OPTION, "") == stack.stack_id:
            layout_config.remove_option(section, STACK_OPTION)
    window.stack_row.remove_stack(stack)
    _save_stack_ids(window)


def move_stack(window: Gtk.Window, stack: PanelStack, position: int) -> bool:
    """Move a stack to `position` among the stacks, counted from 0 on the
    left. Returns whether anything moved."""
    stacks = panel_stacks(window)
    position = max(0, min(position, len(stacks) - 1))
    if stacks.index(stack) == position:
        return False
    row = window.stack_row
    # The row has other children too, so go by the stack that is there now
    row.reorder_child(stack, row.get_children().index(stacks[position]))
    row.on_widths_changed()
    _save_stack_ids(window)
    return True


def _relocate(slot: Gtk.Widget, stack: PanelStack):
    """Put a slot at the bottom of another stack"""
    source = slot.get_parent()
    if source is stack:
        return
    # For those who watch the panel: it is not being removed
    slot.moving_to = stack
    source.unregister_panel(slot)
    stack.pack_start(slot, False, True, 0)
    stack.register_panel(slot)
    slot.moving_to = None


# --- added panels

PANEL_TEMPLATE = string.Template(
    '''\
# Copyright 2026 Quod Libet fork contributors
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 2 of the License, or
# (at your option) any later version.

"""The "$title" panel.

Created by the Layout window as a starting point, to be edited. Quod Libet
has to be restarted for changes to show.
"""

from gi.repository import Gtk


class ${stem}Panel(Gtk.Box):
    """TODO: say what this panel is for."""

    removable = True
    """It is not a default panel, so it can be removed in the Layout window"""
    display_title = "$title"

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        # Add the content of the panel here, and show it. The player and the
        # library can be found in `quodlibet.app`.
'''
)


def panels_directory() -> str:
    """Where the source files of the panels are"""
    # Imported here: the panels package imports this module
    from quodlibet.qltk import panels

    return panels.__path__[0]


def parse_new_panel_name(text: str) -> tuple[str, str]:
    """The class name stem and the title for a panel called `text`.

    "lyrics viewer" gives `("LyricsViewer", "Lyrics viewer")`, for the class
    `LyricsViewerPanel` in `lyricsviewerpanel.py`."""
    words = re.findall(r"[A-Za-z0-9]+", text)
    if words and words[-1].lower() == "panel":
        words.pop()
    if not re.fullmatch(r"[A-Za-z0-9 _-]*", text) or not (
        words and words[0][0].isalpha()
    ):
        raise ValueError(_("Use letters, digits and spaces, and start with a letter."))
    stem = "".join(word[0].upper() + word[1:] for word in words)
    title = " ".join(words)
    return stem, title[0].upper() + title[1:]


def _added_names() -> list[str]:
    names = layout_config.getstringlist(WINDOW_SECTION, ADDED_OPTION, [])
    return list(dict.fromkeys(n for n in names if n.isidentifier()))


def _set_added_names(names: list[str]):
    layout_config.setstringlist(WINDOW_SECTION, ADDED_OPTION, names)


def _panel_class(name: str) -> type:
    """The class of the panel written for `name`.

    Raises if its module can't be imported, or doesn't have such a panel."""
    module = importlib.import_module(f"{PANELS_PACKAGE}.{name}panel")
    for cls in vars(module).values():
        if (
            isinstance(cls, type)
            and cls.__name__.lower() == f"{name}panel"
            and getattr(cls, "removable", False)
        ):
            return cls
    raise ValueError(f"No removable panel called {name!r} in {module.__name__}")


def _find_entry(window: Gtk.Window, name: str) -> Entry | None:
    entries = find_entries(window)
    return next((e for e in entries if panel_name(e.widget) == name), None)


def _pack(window: Gtk.Window, panel: Gtk.Widget, size: str) -> Gtk.Widget:
    """Put a panel at the bottom of its stack, and return its slot"""
    panel.show()
    slot = create_slot(panel)
    if slot.get_size_spec() is None:
        slot.set_size_spec(size)
    stack = _saved_stack(window, panel_name(panel))
    stack.pack_start(slot, False, True, 0)
    stack.register_panel(slot)
    return slot


def _unpack(window: Gtk.Window, entry: Entry):
    """Take an added panel out of the window. Its settings are kept."""
    if release := getattr(entry.widget, "release", None):
        release()
    entry.stack.unregister_panel(entry.slot)
    entry.slot.destroy()


def add_panel(window: Gtk.Window, text: str, stack: PanelStack | None = None) -> Entry:
    """Add a blank panel called `text` at the bottom of `stack`, which is the
    main one by default.

    Its source file is created, unless there is one already (such as for a
    panel that was removed before), which is then used as it is.

    Raises `ValueError` for a name that can't be used, `OSError` if the file
    can't be written, and whatever importing an existing file raises."""
    stem, title = parse_new_panel_name(text)
    name = stem.lower()
    if name in RESERVED_NAMES or _find_entry(window, name):
        raise ValueError(_("This name is already in use."))

    path = os.path.join(panels_directory(), f"{name}panel.py")
    if not os.path.exists(path):
        with open(path, "x", encoding="utf-8") as handle:
            handle.write(PANEL_TEMPLATE.substitute(stem=stem, title=title))
        print_d(f"Created {path}")
        importlib.invalidate_caches()

    panel = _panel_class(name)()
    # Nothing that was set for an earlier panel of this name carries over
    layout_config.remove_section(name)
    _set_saved_stack(name, stack or window.main_stack)
    slot = _pack(window, panel, NEW_PANEL_SIZE)
    _set_added_names([*_added_names(), name])
    _save_order_if_set(window)
    return next(e for e in find_entries(window) if e.slot is slot)


def remove_panel(window: Gtk.Window, entry: Entry):
    """Take a panel out of the layout, to be added again from the "+" menu.

    A default panel is only hidden, as the window needs it, and keeps its
    place and settings. Other panels are taken out of the window: the source
    file is kept, and a plugin stays enabled."""
    name = panel_name(entry.widget)
    if not entry.added:
        set_shown(entry, False)
        _set_removed_names([*_removed_names(), name])
        return

    _unpack(window, entry)
    if name in _registered_plugins(window):
        _set_removed_names([*_removed_names(), name])
    else:
        _set_added_names([n for n in _added_names() if n != name])
    layout_config.remove_section(name)
    _drop_from_order(name)
    _save_order_if_set(window)


def unmark_removed(name: str):
    """List the panel called `name` again, such as when it gets shown"""
    names = _removed_names()
    if name in names:
        _set_removed_names([n for n in names if n != name])


def listed_entries(window: Gtk.Window, stack: PanelStack | None = None) -> list[Entry]:
    """The panels which are in the layout: all but the removed ones.

    With a `stack`, only those in it."""
    removed = _removed_names()
    return [
        e
        for e in find_entries(window)
        if panel_name(e.widget) not in removed and stack in (None, e.stack)
    ]


def _drop_from_order(name: str):
    order = layout_config.getstringlist(WINDOW_SECTION, "order", [])
    if name in order:
        order.remove(name)
        layout_config.setstringlist(WINDOW_SECTION, "order", order)


def delete_panel(window: Gtk.Window, name: str):
    """Delete the source file of a blank panel which isn't in the layout,
    and forget all about it.

    Raises `ValueError` for any other panel, `OSError` if the file can't be
    deleted."""
    if name in RESERVED_NAMES or _find_entry(window, name):
        raise ValueError(_("This panel can't be deleted."))
    path = os.path.join(panels_directory(), f"{name}panel.py")
    os.remove(path)
    with contextlib.suppress(OSError):
        os.remove(importlib.util.cache_from_source(path))

    # Or a new panel of this name would get the module which was loaded
    module = f"{name}panel"
    sys.modules.pop(f"{PANELS_PACKAGE}.{module}", None)
    package = sys.modules[PANELS_PACKAGE]
    if hasattr(package, module):
        delattr(package, module)
    importlib.invalidate_caches()

    _set_added_names([n for n in _added_names() if n != name])
    layout_config.remove_section(name)
    _drop_from_order(name)


# --- the panels of plugins

_plugin_panels: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
"""For each main window, the title and content of each enabled plugin's panel"""


def plugin_panel_name(plugin_id: str) -> str:
    """The name of a plugin's panel. It can't clash with that of a module."""
    return "plugin-" + re.sub(r"[^a-z0-9]", "", plugin_id.lower())


def _registered_plugins(window: Gtk.Window) -> dict:
    return _plugin_panels.setdefault(window, {})


def _removed_names() -> list[str]:
    return layout_config.getstringlist(WINDOW_SECTION, REMOVED_OPTION, [])


def _set_removed_names(names: list[str]):
    values = list(dict.fromkeys(names))
    layout_config.setstringlist(WINDOW_SECTION, REMOVED_OPTION, values)


def _show_plugin_panel(window: Gtk.Window, name: str):
    """Put the panel of an enabled plugin where, and how, it was last"""
    # Imported here: the panels package imports this module
    from quodlibet.qltk.panels.pluginpanel import PluginPanel

    title, content = _registered_plugins(window)[name]
    _pack(window, PluginPanel(name, title, content), PLUGIN_PANEL_SIZE)
    _apply_saved_order(window)
    _apply_settings(_find_entry(window, name))


def add_plugin_panel(
    window: Gtk.Window, plugin_id: str, title: str, content: Gtk.Widget
):
    """Add the panel of a plugin that got enabled, unless it was removed"""
    name = plugin_panel_name(plugin_id)
    _registered_plugins(window)[name] = (title, content)
    if name not in _removed_names():
        _show_plugin_panel(window, name)


def remove_plugin_panel(window: Gtk.Window, plugin_id: str):
    """Remove the panel of a plugin that got disabled, keeping its settings"""
    name = plugin_panel_name(plugin_id)
    entry = _find_entry(window, name)
    if entry:
        _unpack(window, entry)
    _registered_plugins(window).pop(name, None)


# --- what can be added


def _restore_plugin_panel(window: Gtk.Window, name: str, stack: PanelStack):
    unmark_removed(name)
    _set_saved_stack(name, stack)
    _show_plugin_panel(window, name)


def _enable_plugin(window: Gtk.Window, plugin, stack: PanelStack):
    name = plugin_panel_name(plugin.id)
    unmark_removed(name)
    _set_saved_stack(name, stack)
    manager = PluginManager.instance
    manager.enable(plugin, True)
    manager.save()


def _disable_plugin(window: Gtk.Window, plugin):
    name = plugin_panel_name(plugin.id)
    # So that the panel is there when the plugin is enabled again
    unmark_removed(name)
    manager = PluginManager.instance
    manager.enable(plugin, False)
    manager.save()


def _ui_plugins() -> dict:
    """The plugins which provide a panel, by the name of that panel"""
    manager = PluginManager.instance
    return {
        plugin_panel_name(plugin.id): plugin
        for plugin in (manager.plugins if manager else [])
        if issubclass(plugin.cls, UserInterfacePlugin)
    }


@dataclass
class Discard:
    """What the "×" of an entry in the "+" menu does, once confirmed"""

    question: str
    detail: str
    button: str
    icon: str
    run: Callable[[], None]


@dataclass
class AvailablePanel:
    """A panel which is not a default one, and can be added"""

    title: str
    tooltip: str
    add: Callable[[], object]
    discard: Discard | None = None


def available_panels(
    window: Gtk.Window, stack: PanelStack | None = None
) -> list[AvailablePanel]:
    """The panels which are not default ones, and can be added to `stack`"""
    stack = stack or window.main_stack
    present = {panel_name(e.widget) for e in find_entries(window)}
    registered = _registered_plugins(window)
    plugins = _ui_plugins()
    found = []

    for name, (title, _content) in registered.items():
        if name in present:
            continue
        discard = None
        if plugin := plugins.get(name):
            discard = Discard(
                _("Disable the plugin “%s”?") % plugin.name,
                _(
                    "Its panel goes with it. The plugin can be enabled again from "
                    "this menu, or in the Plugins window."
                ),
                _("_Disable"),
                Icons.PROCESS_STOP,
                partial(_disable_plugin, window, plugin),
            )
        add = partial(_restore_plugin_panel, window, name, stack)
        found.append(AvailablePanel(title, _("Provided by a plugin"), add, discard))

    manager = PluginManager.instance
    for name, plugin in plugins.items():
        if not manager.enabled(plugin) and name not in registered:
            add = partial(_enable_plugin, window, plugin, stack)
            found.append(AvailablePanel(plugin.name, _("Enables the plugin"), add))

    directory = panels_directory()
    for filename in os.listdir(directory):
        match = re.fullmatch(r"([a-z][a-z0-9]*)panel\.py", filename)
        if not match or match[1] in RESERVED_NAMES | present:
            continue
        try:
            title = _panel_class(match[1]).display_title
        except Exception:
            print_exc()
            continue
        path = os.path.join(directory, filename)
        discard = Discard(
            _("Delete the panel “%s”?") % title,
            _("The file %s will be deleted from disk.") % path,
            _("_Delete"),
            Icons.EDIT_DELETE,
            partial(delete_panel, window, match[1]),
        )
        add = partial(add_panel, window, title, stack)
        found.append(AvailablePanel(title, filename, add, discard))

    return sorted(found, key=lambda panel: panel.title.casefold())


_default_orders: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
"""The default panel slots of each main stack, in their original order"""


def _panel_slots(window: Gtk.Window) -> list[Gtk.Widget]:
    """The slots that hold panels, in the order of `find_entries()`"""
    return list(dict.fromkeys(entry.slot for entry in find_entries(window)))


def _remember_default_order(window: Gtk.Window):
    """Must be called before any panel is added or moved"""
    if window.main_stack not in _default_orders:
        _default_orders[window.main_stack] = [
            e.slot for e in find_entries(window) if not e.added
        ]


def _default_order(window: Gtk.Window) -> list[Gtk.Widget] | None:
    """The order without any reordering: the default panels as they were, then
    the added ones as they were added. `None` if it isn't known."""
    cached = _default_orders.get(window.main_stack)
    if cached is None:
        return None
    entries = find_entries(window)
    current = [e.slot for e in entries]
    names = _added_names()

    def position(entry):
        name = panel_name(entry.widget)
        return names.index(name) if name in names else len(names)

    added = sorted((e for e in entries if e.added), key=position)
    defaults = [slot for slot in cached if slot in current]
    return defaults + [e.slot for e in added]


def _save_order(window: Gtk.Window):
    names = [panel_name(e.widget) for e in find_entries(window)]
    # Panels which are not there now (such as of a disabled plugin) keep their
    # place, after the one they followed
    old = layout_config.getstringlist(WINDOW_SECTION, "order", [])
    for i, name in enumerate(old):
        if name not in names:
            before = next((n for n in reversed(old[:i]) if n in names), None)
            names.insert(names.index(before) + 1 if before else 0, name)
    layout_config.setstringlist(WINDOW_SECTION, "order", names)


def _save_order_if_set(window: Gtk.Window):
    """Keep a saved order in step with panels that were added or removed"""
    if layout_config.has_option(WINDOW_SECTION, "order"):
        _save_order(window)


def _set_order(stack: PanelStack, slots: list[Gtk.Widget]):
    """Arrange the panel `slots` in the places that they take up in `stack`.

    Everything else (header widgets) stays where it is."""
    children = stack.get_children()
    places = [i for i, child in enumerate(children) if child in slots]
    for place, slot in zip(places, slots, strict=True):
        children[place] = slot
    for position, child in enumerate(children):
        stack.reorder_child(child, position)


def move(window: Gtk.Window, entry: Entry, position: int) -> bool:
    """Move `entry` to `position` among the listed panels of its stack,
    counted from 0.

    The panels in between move up or down to make room. Returns whether
    anything moved."""
    stack = entry.stack
    slots = list(dict.fromkeys(e.slot for e in listed_entries(window, stack)))
    if not entry.movable or entry.slot not in slots:
        return False
    position = max(0, min(position, len(slots) - 1))
    if slots.index(entry.slot) == position:
        return False

    slots.remove(entry.slot)
    slots.insert(position, entry.slot)
    _set_order(stack, slots)
    _save_order(window)
    return True


def move_to_stack(
    window: Gtk.Window, entry: Entry, stack: PanelStack, position: int | None = None
) -> bool:
    """Move `entry` to another stack, to `position` among its listed panels, or
    to the bottom. Returns whether anything moved."""
    if not entry.movable or entry.stack is stack:
        return False
    listed = [e.slot for e in listed_entries(window, stack)]
    _relocate(entry.slot, stack)
    slots = [e.slot for e in find_entries(window) if e.stack is stack]
    if position is not None and 0 <= position < len(listed):
        slots.remove(entry.slot)
        slots.insert(slots.index(listed[position]), entry.slot)
        _set_order(stack, slots)
    _set_saved_stack(panel_name(entry.widget), stack)
    _save_order(window)
    return True


def has_moved(window: Gtk.Window) -> bool:
    if any(e.stack is not window.main_stack for e in find_entries(window)):
        return True
    default = _default_order(window)
    return default is not None and default != _panel_slots(window)


def restore_order(window: Gtk.Window):
    """Put all panels back into the main stack, in their default order, added
    ones at the bottom. Empty stacks stay."""
    layout_config.remove_option(WINDOW_SECTION, "order")
    for entry in find_entries(window):
        if entry.stack is not window.main_stack:
            _relocate(entry.slot, window.main_stack)
            _set_saved_stack(panel_name(entry.widget), window.main_stack)
    default = _default_order(window)
    if default is not None:
        _set_order(window.main_stack, default)


@dataclass(frozen=True)
class Arrangement:
    """Which stacks there are, and which panels are in them, in what order"""

    stacks: tuple[str, ...]
    """The ids of the stacks, from left to right"""
    panels: tuple[tuple[str, tuple[str, ...]], ...]
    """The names of the panels of each stack, from top to bottom"""

    @classmethod
    def read(
        cls, window: Gtk.Window, only: "Arrangement | None" = None
    ) -> "Arrangement":
        """The current arrangement.

        With `only`, panels which are not part of it are left out, such as
        ones that were added since it was read."""
        known = None
        if only is not None:
            known = {name for _id, names in only.panels for name in names}
        stacks = panel_stacks(window)
        panels = []
        for stack in stacks:
            names = (panel_name(e.widget) for e in listed_entries(window, stack))
            names = tuple(n for n in names if known is None or n in known)
            panels.append((stack.stack_id, names))
        return cls(tuple(s.stack_id for s in stacks), tuple(sorted(panels)))

    def apply(self, window: Gtk.Window):
        """Arrange the stacks and panels of `window` this way again. Panels
        which have gone are skipped."""
        present = {s.stack_id: s for s in panel_stacks(window)}
        for stack_id in self.stacks:
            if stack_id not in present:
                present[stack_id] = window.stack_row.add_stack(
                    stack_id, Gtk.PositionType.RIGHT
                )
        for position, stack_id in enumerate(self.stacks):
            move_stack(window, present[stack_id], position)

        entries = {panel_name(e.widget): e for e in find_entries(window)}
        for stack_id, names in self.panels:
            stack = present[stack_id]
            slots = []
            for name in names:
                if entry := entries.get(name):
                    _relocate(entry.slot, stack)
                    _set_saved_stack(name, stack)
                    slots.append(entry.slot)
            others = [
                e.slot
                for e in find_entries(window)
                if e.stack is stack and e.slot not in slots
            ]
            _set_order(stack, slots + others)

        for stack_id, stack in present.items():
            if stack_id not in self.stacks and not listed_entries(window, stack):
                remove_stack(window, stack)
        _save_stack_ids(window)
        _save_order(window)


def apply_layout(window: Gtk.Window):
    """Create the saved stacks and added panels of `window`, then apply the
    saved order, visibility and borders.

    Sizing is applied by each `PanelSlot` itself, and the visibility of the
    queue by its `QueuePanel`."""
    _remember_default_order(window)
    _create_saved_stacks(window)
    for name in _added_names():
        try:
            _pack(window, _panel_class(name)(), NEW_PANEL_SIZE)
        except Exception:
            # A file that is being worked on must not stop Quod Libet from
            # starting. It stays listed, to be there again once it is fixed.
            print_w(f"Loading the panel {name!r} failed")
            print_exc()

    for entry in find_entries(window):
        _relocate(entry.slot, _saved_stack(window, panel_name(entry.widget)))
    _apply_saved_order(window)
    for entry in find_entries(window):
        _apply_settings(entry)


def _create_saved_stacks(window: Gtk.Window):
    ids = layout_config.getstringlist(WINDOW_SECTION, STACKS_OPTION, [])
    ids = list(dict.fromkeys(i for i in ids if i.isidentifier()))
    if PanelStack.MAIN_ID not in ids:
        ids.insert(0, PanelStack.MAIN_ID)
    main = ids.index(PanelStack.MAIN_ID)
    present = {stack.stack_id for stack in panel_stacks(window)}
    # Each is added at the far end, so those on the left go nearest first
    left = [(i, Gtk.PositionType.LEFT) for i in reversed(ids[:main])]
    right = [(i, Gtk.PositionType.RIGHT) for i in ids[main + 1 :]]
    for stack_id, side in left + right:
        if stack_id not in present:
            window.stack_row.add_stack(stack_id, side)


def _apply_saved_order(window: Gtk.Window):
    order = layout_config.getstringlist(WINDOW_SECTION, "order", [])
    if not order:
        return

    def position(entry):
        name = panel_name(entry.widget)
        return order.index(name) if name in order else len(order)

    entries = sorted(find_entries(window), key=position)
    for stack in panel_stacks(window):
        slots = [e.slot for e in entries if e.stack is stack]
        _set_order(stack, list(dict.fromkeys(slots)))


def _apply_settings(entry: Entry):
    """Apply the saved visibility and border of a panel"""
    name = panel_name(entry.widget)
    if name != "queue" and not layout_config.getboolean(name, "visible", True):
        set_shown(entry, False)
    if layout_config.getboolean(name, "border", False):
        set_border(entry, True)


# --- the "Layout" window


class LayoutWindow(UniqueWindow, PersistentWindowMixin):
    """Holds the two views of the main window's layout: the
    `PanelStackEditor` with all panels, and the `PanelEditor` of one of them.

    It is not modal, so that changes can be seen and tried out right away.
    Closing it keeps them, apart from unsaved ones in the Panel Editor, which
    it asks about.
    """

    def __init__(self, parent):
        if self.is_not_unique():
            return
        super().__init__(dialog=False)
        self.set_title(_("Layout"))
        self.set_border_width(12)
        self.set_transient_for(parent)
        self.enable_window_tracking("layout")

        # Imported here: the editor imports this module
        from quodlibet.qltk.panelstackeditor import PanelStackEditor

        self._views = Gtk.Stack()
        self.add(self._views)
        self.layout_editor = PanelStackEditor(parent, on_edit=self.edit_panel)
        self.panel_editor = None
        self._views.add(self.layout_editor)
        self._views.show_all()

        self.connect("delete-event", self._on_delete_event)
        # Also when destroyed along with the main window, such as on quit
        self.connect("destroy", self._on_destroy)

    def edit_panel(self, entry: Entry):
        """Switch to the Panel Editor of the panel of `entry`"""
        # Imported here: the Panel Editor imports this module
        from quodlibet.qltk.paneleditor import PanelEditor

        self.panel_editor = PanelEditor(entry, on_close=self.show_layout)
        self._views.add(self.panel_editor)
        self.panel_editor.show_all()
        self._views.set_visible_child(self.panel_editor)

    def show_layout(self):
        """Switch back to the list of panels"""
        editor, self.panel_editor = self.panel_editor, None
        self.layout_editor.refresh()
        self._views.set_visible_child(self.layout_editor)
        if editor is not None:
            editor.destroy()

    def _on_delete_event(self, *args):
        # Returning True keeps the window open
        return self.panel_editor is not None and not self.panel_editor.confirm_leave()

    def _on_destroy(self, *args):
        if self.panel_editor is not None:
            self.panel_editor.discard()
            self.panel_editor = None
