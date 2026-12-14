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
from decimal import Decimal
from functools import partial

from gi.repository import Gdk, GLib, Gtk

import quodlibet
from quodlibet import _, print_d, print_w, qltk, util
from quodlibet.plugins import PluginManager
from quodlibet.plugins.gui import UserInterfacePlugin
from quodlibet.qltk import Icons
from quodlibet.qltk.getstring import GetStringDialog
from quodlibet.qltk.msg import ConfirmationPrompt, ErrorMessage
from quodlibet.qltk.panelslot import (
    FIXED,
    PROPORTIONAL,
    SIZE_SPEC_RE,
    SIZING_MODES,
    PanelSlot,
    PanelStack,
    parse_size_spec,
)
from quodlibet.qltk.window import PersistentWindowMixin, UniqueWindow
from quodlibet.util.config import Config
from quodlibet.util.dprint import print_exc

# --- the layout file

LAYOUT_FILENAME = "layout"
WINDOW_SECTION = "window"
ADDED_OPTION = "added_panels"
"""The names of the panels that were added to the default ones"""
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


def save_layout():
    if _filename is None:
        return
    try:
        layout_config.write(_filename)
    except OSError:
        print_w("Unable to write the layout file.")


# --- the panels

PANELS_PACKAGE = "quodlibet.qltk.panels"

# The state is kept as style classes on the widgets themselves, so there is
# nothing to keep in sync, nor to leak, on the Python side.
BORDER_CLASS = "ql-panel-layout-border"
BORDER_COLORS = {
    "BrowserPanel": "#e5484d",
    "PlaybackPanel": "#3584e4",
    "SidebarPanel": "#33d17a",
    "QueuePanel": "#ff7800",
    "UtilityPanel": "#9141ac",
    # all panels which are not default ones
    "AddedPanel": "#e5a50a",
}
HIDDEN_CLASS = "ql-panel-layout-hidden"
"""Hidden from the Layout window"""
NO_SHOW_ALL_CLASS = "ql-panel-layout-no-show-all"
"""Had `no_show_all` set before we hid it, and gets it back"""


def _border_color_class(panel_name):
    suffix = panel_name.removesuffix("Panel").lower()
    return f"{BORDER_CLASS}-{suffix}"


BORDER_CSS = "\n".join(
    [
        f".{BORDER_CLASS} {{ border: 2px solid #e5484d; }}",
        *(
            f".{BORDER_CLASS}.{_border_color_class(type_)} {{ border-color: {color}; }}"
            for type_, color in BORDER_COLORS.items()
        ),
    ]
).encode()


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
    """The child of the main box that it is in"""

    @property
    def movable(self) -> bool:
        """If it has its place in the main box to itself"""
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
    """The panels of the main window in UI order (top to bottom).

    The children of a Gtk.Box are listed in the order they appear on screen,
    also when `pack_start()` and `pack_end()` are mixed."""
    root = window.get_child()
    if not isinstance(root, Gtk.Box):
        return []

    entries = []
    for child in root.get_children():
        found = _entries_in(child, child)
        if found:
            entries.extend(found)
        # The menu bar and widgets that plugins add to the window header are
        # not panels. Skipping them keeps the list about panels and stops them
        # from being moved by mistake.
    return entries


def _has_class(widget: Gtk.Widget, name: str) -> bool:
    return widget.get_style_context().has_class(name)


def has_border(entry: Entry) -> bool:
    return _has_class(entry.widget, BORDER_CLASS)


_border_css_installed = False


def _install_border_css():
    """Add the border styles to the screen, the first time they are needed"""
    global _border_css_installed

    if _border_css_installed:
        return
    provider = Gtk.CssProvider()
    provider.load_from_data(BORDER_CSS)
    Gtk.StyleContext.add_provider_for_screen(
        Gdk.Screen.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
    )
    _border_css_installed = True


def _border_type(entry: Entry) -> str:
    return "AddedPanel" if entry.added else type(entry.widget).__name__


def set_border(entry: Entry, on: bool):
    layout_config.set(panel_name(entry.widget), "border", str(on))
    if on:
        _install_border_css()
    context = entry.widget.get_style_context()
    if on:
        context.add_class(BORDER_CLASS)
        if _border_type(entry) in BORDER_COLORS:
            context.add_class(_border_color_class(_border_type(entry)))
    else:
        context.remove_class(BORDER_CLASS)
        context.remove_class(_border_color_class(_border_type(entry)))
    entry.widget.queue_draw()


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
    """Put a panel below all the others, and return its slot"""
    panel.show()
    slot = create_slot(panel)
    if slot.get_size_spec() is None:
        slot.set_size_spec(size)
    root = window.get_child()
    root.pack_start(slot, False, True, 0)
    root.register_panel(slot)
    return slot


def _unpack(window: Gtk.Window, entry: Entry):
    """Take an added panel out of the window. Its settings are kept."""
    if release := getattr(entry.widget, "release", None):
        release()
    window.get_child().unregister_panel(entry.slot)
    entry.slot.destroy()


def add_panel(window: Gtk.Window, text: str) -> Entry:
    """Add a blank panel called `text` below the other panels.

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


def listed_entries(window: Gtk.Window) -> list[Entry]:
    """The panels which are in the layout: all but the removed ones"""
    removed = _removed_names()
    return [e for e in find_entries(window) if panel_name(e.widget) not in removed]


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


def _restore_plugin_panel(window: Gtk.Window, name: str):
    unmark_removed(name)
    _show_plugin_panel(window, name)


def _enable_plugin(window: Gtk.Window, plugin):
    name = plugin_panel_name(plugin.id)
    unmark_removed(name)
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


def available_panels(window: Gtk.Window) -> list[AvailablePanel]:
    """The panels which are not default ones, and can be added"""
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
        add = partial(_restore_plugin_panel, window, name)
        found.append(AvailablePanel(title, _("Provided by a plugin"), add, discard))

    manager = PluginManager.instance
    for name, plugin in plugins.items():
        if not manager.enabled(plugin) and name not in registered:
            add = partial(_enable_plugin, window, plugin)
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
        add = partial(add_panel, window, title)
        found.append(AvailablePanel(title, filename, add, discard))

    return sorted(found, key=lambda panel: panel.title.casefold())


_default_orders: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
"""The default panel slots of each main box, in the order before reordering"""


def _panel_slots(window: Gtk.Window) -> list[Gtk.Widget]:
    """The children of the main box that hold panels, top to bottom"""
    return list(dict.fromkeys(entry.slot for entry in find_entries(window)))


def _default_order(window: Gtk.Window) -> list[Gtk.Widget] | None:
    """The order without any reordering: the default panels as they were, then
    the added ones as they were added. `None` if nothing was ever reordered."""
    cached = _default_orders.get(window.get_child())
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


def _set_order(window: Gtk.Window, slots: list[Gtk.Widget]):
    """Arrange the panel `slots` in the places that panels take up now.

    Everything else (the menu bar, header widgets) stays where it is."""
    root = window.get_child()
    if root not in _default_orders:
        _default_orders[root] = list(
            dict.fromkeys(e.slot for e in find_entries(window) if not e.added)
        )
    children = root.get_children()
    places = [i for i, child in enumerate(children) if child in slots]
    for place, slot in zip(places, slots, strict=True):
        children[place] = slot
    for position, child in enumerate(children):
        root.reorder_child(child, position)


def move(window: Gtk.Window, entry: Entry, position: int) -> bool:
    """Move `entry` to `position` among the listed panels, counted from 0.

    The panels in between move up or down to make room. Panels never go above
    the menu bar, as that isn't listed. Returns whether anything moved."""
    slots = list(dict.fromkeys(e.slot for e in listed_entries(window)))
    if not entry.movable or entry.slot not in slots:
        return False
    position = max(0, min(position, len(slots) - 1))
    if slots.index(entry.slot) == position:
        return False

    slots.remove(entry.slot)
    slots.insert(position, entry.slot)
    _set_order(window, slots)
    _save_order(window)
    return True


def has_moved(window: Gtk.Window) -> bool:
    default = _default_order(window)
    return default is not None and default != _panel_slots(window)


def restore_order(window: Gtk.Window):
    """Put the panels back in their default order, added ones at the bottom"""
    layout_config.remove_option(WINDOW_SECTION, "order")
    default = _default_order(window)
    if default is not None:
        _set_order(window, default)


def apply_layout(window: Gtk.Window):
    """Add the saved added panels to `window`, then apply the saved order,
    visibility and borders to its panels.

    Sizing is applied by each `PanelSlot` itself, and the visibility of the
    queue by its `QueuePanel`."""
    for name in _added_names():
        try:
            _pack(window, _panel_class(name)(), NEW_PANEL_SIZE)
        except Exception:
            # A file that is being worked on must not stop Quod Libet from
            # starting. It stays listed, to be there again once it is fixed.
            print_w(f"Loading the panel {name!r} failed")
            print_exc()

    _apply_saved_order(window)
    for entry in find_entries(window):
        _apply_settings(entry)


def _apply_saved_order(window: Gtk.Window):
    order = layout_config.getstringlist(WINDOW_SECTION, "order", [])
    if not order:
        return

    def position(entry):
        name = panel_name(entry.widget)
        return order.index(name) if name in order else len(order)

    entries = sorted(find_entries(window), key=position)
    _set_order(window, list(dict.fromkeys(e.slot for e in entries)))


def _apply_settings(entry: Entry):
    """Apply the saved visibility and border of a panel"""
    name = panel_name(entry.widget)
    if name != "queue" and not layout_config.getboolean(name, "visible", True):
        set_shown(entry, False)
    if layout_config.getboolean(name, "border", False):
        set_border(entry, True)


# --- the "Layout" window

DRAG_TARGET = "application/x-quodlibet-panel"
"""What a dragged row of the table carries: the name of its panel"""
SIZING_COLUMN = 5
HIDDEN_OPACITY = 0.4
"""How strongly the row of a hidden panel shows"""


class _DragHandle(Gtk.EventBox):
    """What a row of the table is dragged by"""

    def __init__(self, entry: Entry):
        super().__init__()
        self.entry = entry
        self.add(Gtk.Image.new_from_icon_name(Icons.OPEN_MENU, Gtk.IconSize.BUTTON))

        if not entry.movable:
            self.set_sensitive(False)
            self.set_tooltip_text(_("It shares its place with other panels"))
            return

        self.set_tooltip_text(_("Drag to reorder"))
        target = Gtk.TargetEntry.new(DRAG_TARGET, Gtk.TargetFlags.SAME_APP, 0)
        self.drag_source_set(
            Gdk.ModifierType.BUTTON1_MASK, [target], Gdk.DragAction.MOVE
        )
        self.connect("realize", self._on_realize)
        self.connect("drag-begin", self._on_drag_begin)
        self.connect("drag-data-get", self._on_drag_data_get)

    def _on_realize(self, widget):
        window = self.get_window()
        window.set_cursor(Gdk.Cursor.new_from_name(window.get_display(), "grab"))

    def _on_drag_begin(self, widget, context):
        label = Gtk.Label(label=self.entry.display_title, margin=6)
        label.show()
        Gtk.drag_set_icon_widget(context, label, 0, 0)

    def _on_drag_data_get(self, widget, context, selection, info, time):
        name = panel_name(self.entry.widget)
        selection.set(selection.get_target(), 8, name.encode("ascii"))


class _PanelItem(Gtk.MenuItem):
    """An entry of the "+" menu with a "×" beside it.

    A menu item can't hold a button which works, so the menu checks with
    `is_on_close()` whether a click was on the "×".
    """

    def __init__(self, panel: AvailablePanel):
        super().__init__()
        self.panel = panel
        box = Gtk.Box(spacing=18)
        box.pack_start(Gtk.Label(label=panel.title, xalign=0), True, True, 0)
        self._close = Gtk.Image.new_from_icon_name(
            "window-close-symbolic", Gtk.IconSize.MENU
        )
        if panel.discard is None:
            # Kept, so that the entries line up
            self._close.set_opacity(0)
        box.pack_start(self._close, False, False, 0)
        self.add(box)
        self.set_tooltip_text(panel.tooltip)

    def is_on_close(self, x_root: float, y_root: float) -> bool:
        window = self._close.get_window()
        if self.panel.discard is None or window is None:
            return False
        _known, x, y = window.get_origin()
        area = self._close.get_allocation()
        # A few pixels around the icon count too
        return (
            -4 <= x_root - x - area.x < area.width + 4
            and -4 <= y_root - y - area.y < area.height + 4
        )


def _step_size_spec(value: str, amount: int, panel: Gtk.Widget) -> str:
    match = SIZE_SPEC_RE.fullmatch(value)
    if match is None:
        raise ValueError("Enter a non-negative size such as 180, 12pt, or 10em")
    parse_size_spec(value, panel)
    number = max(Decimal(0), Decimal(match.group("value")) + amount)
    formatted = format(number, "f")
    if "." in formatted:
        formatted = formatted.rstrip("0").rstrip(".")
    return f"{formatted}{match.group('unit')}"


class PanelLayoutEditor(Gtk.Box):
    """A table of the panels, in the order of the UI"""

    def __init__(self, window):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self._window = window
        self._table = None
        self._rows = []
        self._row_details = []
        self._drop_gap = None
        self._refresh_source = 0
        self._add_menu = None
        self._step_shift = {}
        self._stack = None
        self._stack_handler = 0

        self._body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.pack_start(self._body, False, True, 0)

        buttons = Gtk.Box(spacing=6)
        buttons.set_halign(Gtk.Align.START)
        refresh = Gtk.Button.new_from_icon_name(Icons.VIEW_REFRESH, Gtk.IconSize.BUTTON)
        refresh.set_tooltip_text(_("Reload the list of panels"))
        refresh.connect("clicked", lambda *args: self.refresh())
        buttons.pack_start(refresh, False, True, 0)
        self._restore = Gtk.Button.new_from_icon_name(
            Icons.EDIT_UNDO, Gtk.IconSize.BUTTON
        )
        self._restore.set_tooltip_text(_("Restore the original order"))
        self._restore.connect("clicked", self._on_restore_clicked)
        buttons.pack_start(self._restore, False, True, 0)
        self._body.pack_end(buttons, False, True, 0)

        self.connect("destroy", self._on_destroy)
        self.refresh()
        self.show_all()

    def _on_destroy(self, *args):
        if self._refresh_source:
            GLib.source_remove(self._refresh_source)
            self._refresh_source = 0
        self._watch(None)

    def _watch(self, stack):
        """Follow `stack` for changes that are not made from this table."""
        if self._stack is stack:
            return
        if self._stack is not None and self._stack_handler:
            self._stack.disconnect(self._stack_handler)
        self._stack = stack
        self._stack_handler = (
            stack.connect("layout-changed", self._on_layout_changed)
            if stack is not None
            else 0
        )

    def _on_layout_changed(self, _stack):
        # Plugins add and remove panels also while the table is open
        listed = [entry.slot for entry in listed_entries(self._window)]
        if [row[0].slot for row in self._rows] != listed:
            self._schedule_refresh()
        else:
            self._update_status()

    def _schedule_refresh(self):
        if not self._refresh_source:
            self._refresh_source = GLib.idle_add(self._on_refresh_idle)

    def _update_status(self, force_entry=None):
        """Show panel mode, configured value, and visibility."""
        for row, details in zip(self._rows, self._row_details, strict=True):
            entry, visible, visible_handler, *rest = row
            mode_control, mode_handler, value_entry = rest
            # Only showing the state, which must not be saved as a choice
            visible.handler_block(visible_handler)
            visible.set_active(entry.container.get_visible())
            visible.handler_unblock(visible_handler)
            # Only dimmed, not made insensitive: GTK 3 reports a wrong drop
            # position while a row is dragged over an insensitive widget
            opacity = 1.0 if entry.container.get_visible() else HIDDEN_OPACITY
            for widget in details:
                widget.set_opacity(opacity)
            mode = entry.slot.get_mode() if isinstance(entry.slot, PanelSlot) else FIXED
            mode_control.handler_block(mode_handler)
            mode_control.set_active_id(mode)
            mode_control.handler_unblock(mode_handler)
            if isinstance(entry.slot, PanelSlot):
                update_value = entry is force_entry or not value_entry.has_focus()
                if update_value:
                    if mode == PROPORTIONAL:
                        value = f"{entry.slot.get_weight():g}%"
                    else:
                        value = entry.slot.get_size_spec() or (
                            f"{entry.slot.get_size_px():g}px"
                        )
                    value_entry.set_text(value)
                    value_entry.get_style_context().remove_class("error")
                if update_value or not value_entry.get_style_context().has_class(
                    "error"
                ):
                    value_entry.set_tooltip_text(self._value_tooltip(mode))

    @staticmethod
    def _value_tooltip(mode):
        if mode == PROPORTIONAL:
            return _(
                "Relative weight from 0 to 100. Click − or + to adjust; "
                "Shift-click changes the value by 10."
            )
        return _(
            "Size; bare numbers use logical pixels. Units: px, pt, pc, in, "
            "cm, mm, em, rem, ex, ch. Click − or + to adjust; Shift-click "
            "changes the value by 10."
        )

    def refresh(self):
        """Rebuild the table from the current state of the window"""
        if self._table is not None:
            self._table.destroy()
            self._table = None
        self._rows = []
        self._row_details = []
        self._step_shift.clear()

        window = self._window
        self._restore.set_sensitive(has_moved(window))
        table = self._build_table(listed_entries(window))
        self._table = table
        self._body.pack_start(table, False, True, 0)
        table.show_all()
        root = window.get_child()
        self._watch(root if isinstance(root, PanelStack) else None)
        self._update_status()

    def _build_table(self, entries: list[Entry]) -> Gtk.Grid:
        grid = Gtk.Grid(column_spacing=12, row_spacing=6)
        self._accept_drops(grid)

        # The column of checkboxes, between "#" and "Panel", has no header
        headers = {0: _("Move"), 1: _("#"), 3: _("Panel")}
        headers |= {SIZING_COLUMN: _("Sizing"), 6: _("Border")}
        for column, text in headers.items():
            header = Gtk.Label(xalign=0)
            header.set_markup(f"<b>{util.escape(text)}</b>")
            grid.attach(header, column, 0, 1, 1)

        add = Gtk.Button.new_from_icon_name("list-add-symbolic", Gtk.IconSize.BUTTON)
        add.set_tooltip_text(_("Add a panel"))
        add.connect("clicked", self._on_add_clicked)
        grid.attach(add, 0, len(entries) + 1, 1, 1)

        for row, entry in enumerate(entries, start=1):
            grid.attach(_DragHandle(entry), 0, row, 1, 1)

            number = Gtk.Label(label=str(row), xalign=1)
            title = Gtk.Label(xalign=0, hexpand=True)
            title.set_tooltip_text(entry.tooltip)
            grid.attach(number, 1, row, 1, 1)
            grid.attach(title, 3, row, 1, 1)
            title.set_text(entry.display_title)

            rename = Gtk.Button.new_from_icon_name(
                "document-edit-symbolic", Gtk.IconSize.BUTTON
            )
            rename.set_relief(Gtk.ReliefStyle.NONE)
            rename.set_tooltip_text(_("Rename this panel"))
            rename.connect("clicked", self._on_rename_clicked, entry)
            grid.attach(rename, 4, row, 1, 1)

            visible = Gtk.CheckButton(active=entry.container.get_visible())
            visible.set_tooltip_text(_("Visible"))
            visible_handler = visible.connect(
                "toggled", self._on_visible_toggled, entry
            )
            grid.attach(visible, 2, row, 1, 1)

            sizing = Gtk.Box(spacing=2)
            mode_control = Gtk.ComboBoxText()
            for mode in SIZING_MODES:
                mode_control.append(mode, _(mode.capitalize()))
            mode_control.set_active_id(
                entry.slot.get_mode() if isinstance(entry.slot, PanelSlot) else FIXED
            )
            mode_handler = mode_control.connect("changed", self._on_mode_changed, entry)
            sizing.pack_start(mode_control, False, True, 0)

            value_entry = Gtk.Entry(width_chars=7)
            # Or it would take over drags of rows that pass over it
            value_entry.drag_dest_unset()
            value_entry.set_tooltip_text(
                self._value_tooltip(mode_control.get_active_id())
            )
            value_entry.connect("activate", self._on_value_activate, entry)
            value_entry.connect("focus-out-event", self._on_value_focus_out, entry)
            value_entry.connect("changed", self._on_value_text_changed)
            sizing.pack_start(value_entry, False, True, 0)

            steppers = Gtk.Box()
            steppers.get_style_context().add_class("linked")
            for label, tooltip, direction in [
                ("−", _("Decrease value"), -1),
                ("+", _("Increase value"), 1),
            ]:
                step_button = Gtk.Button.new_with_label(label)
                step_button.set_tooltip_text(f"{tooltip} ({_('Shift-click for 10')})")
                step_button.connect("button-press-event", self._on_step_button_press)
                step_button.connect(
                    "clicked", self._on_step_clicked, entry, value_entry, direction
                )
                steppers.pack_start(step_button, False, True, 0)
            sizing.pack_start(steppers, False, True, 0)

            grid.attach(sizing, SIZING_COLUMN, row, 1, 1)

            border = Gtk.CheckButton(active=has_border(entry))
            border.connect("toggled", self._on_border_toggled, entry)
            grid.attach(border, 6, row, 1, 1)

            remove = Gtk.Button.new_from_icon_name(
                "list-remove-symbolic", Gtk.IconSize.BUTTON
            )
            remove.set_tooltip_text(_("Remove this panel"))
            remove.connect("clicked", self._on_remove_clicked, entry)
            grid.attach(remove, 7, row, 1, 1)

            # What is greyed out while the panel is hidden
            self._row_details.append((number, title, sizing, border))
            self._rows.append(
                (
                    entry,
                    visible,
                    visible_handler,
                    mode_control,
                    mode_handler,
                    value_entry,
                )
            )

        return grid

    # --- reordering by drag and drop

    def _accept_drops(self, grid: Gtk.Grid):
        """Let rows be dropped anywhere on `grid`."""
        target = Gtk.TargetEntry.new(DRAG_TARGET, Gtk.TargetFlags.SAME_APP, 0)
        # The line between the rows is drawn here, instead of GTK's highlight
        grid.drag_dest_set(
            Gtk.DestDefaults.MOTION | Gtk.DestDefaults.DROP,
            [target],
            Gdk.DragAction.MOVE,
        )
        grid.connect("drag-motion", self._on_drag_motion)
        grid.connect("drag-leave", self._on_drag_leave)
        grid.connect("drag-data-received", self._on_drag_data_received)
        grid.connect_after("draw", self._on_draw_drop_line)

    def _row_bounds(self, grid: Gtk.Grid) -> list[tuple[int, int]]:
        """The top and bottom of each panel row, relative to `grid`."""
        bounds = []
        for row in range(1, len(self._rows) + 1):
            # The sizing controls are the tallest cell of a row
            cell = grid.get_child_at(SIZING_COLUMN, row)
            _x, top = cell.translate_coordinates(grid, 0, 0)
            bounds.append((top, top + cell.get_allocated_height()))
        return bounds

    def _gap_at(self, grid: Gtk.Grid, y: int) -> int:
        """The gap between rows that is nearest to `y`: 0 is above the first."""
        return sum(y > (top + bottom) / 2 for top, bottom in self._row_bounds(grid))

    def _set_drop_gap(self, grid: Gtk.Grid, gap: int | None):
        if gap != self._drop_gap:
            self._drop_gap = gap
            grid.queue_draw()

    def _on_drag_motion(self, grid, context, x, y, time):
        self._set_drop_gap(grid, self._gap_at(grid, y))
        # Let GTK go on to set the drag status
        return False

    def _on_drag_leave(self, grid, context, time):
        self._set_drop_gap(grid, None)

    def _on_drag_data_received(self, grid, context, x, y, selection, info, time):
        name = (selection.get_data() or b"").decode("ascii")
        moved = self._drop_panel(name, self._gap_at(grid, y))
        context.finish(moved, False, time)

    def _drop_panel(self, name: str, gap: int) -> bool:
        """Move the panel called `name` into the `gap` between two rows."""
        entries = [row[0] for row in self._rows]
        names = [panel_name(entry.widget) for entry in entries]
        if name not in names:
            return False
        source = names.index(name)
        # Taking the row out moves the gaps below it up by one
        position = gap - 1 if gap > source else gap
        if not move(self._window, entries[source], position):
            return False
        # Not right away: the table holds the widget that is being dragged
        self._schedule_refresh()
        return True

    def _on_refresh_idle(self):
        self._refresh_source = 0
        self.refresh()
        return GLib.SOURCE_REMOVE

    def _on_draw_drop_line(self, grid, cairo_context):
        bounds = self._row_bounds(grid) if self._drop_gap is not None else []
        if not bounds:
            return False
        if self._drop_gap < len(bounds):
            y = bounds[self._drop_gap][0] - grid.get_row_spacing() / 2
        else:
            y = bounds[-1][1]
        context = grid.get_style_context()
        found, color = context.lookup_color("theme_selected_bg_color")
        if not found:
            color = context.get_color(context.get_state())
        Gdk.cairo_set_source_rgba(cairo_context, color)
        cairo_context.rectangle(0, y - 1, grid.get_allocated_width(), 2)
        cairo_context.fill()
        return False

    def _ask(self, title, text, value, button_label) -> str | None:
        """Ask for a line of text. `None` if cancelled."""
        dialog = GetStringDialog(
            qltk.get_top_parent(self),
            title,
            text,
            button_label=button_label,
            button_icon=Icons.DOCUMENT_SAVE,
        )
        return dialog.run(text=value)

    def _show_error(self, title, description):
        parent = qltk.get_top_parent(self)
        ErrorMessage(parent, title, description).run()

    def _build_add_menu(self) -> Gtk.Menu:
        menu = Gtk.Menu()

        def append(label, callback, *args, tooltip=None):
            item = Gtk.MenuItem(label=label)
            item.set_tooltip_text(tooltip)
            item.connect("activate", callback, *args)
            menu.append(item)
            return item

        append("-blank panel-", self._on_add_blank)

        # Adding a default panel which was removed or hidden shows it again
        entries = {panel_name(e.widget): e for e in find_entries(self._window)}
        for name in DEFAULT_PANELS:
            if entry := entries.get(name):
                item = append(entry.display_title, self._on_show_default, entry)
                item.set_sensitive(not entry.container.get_visible())

        menu.append(Gtk.SeparatorMenuItem())
        others = available_panels(self._window)
        for panel in others:
            item = _PanelItem(panel)
            item.connect("activate", self._on_add_available, panel.add)
            menu.append(item)
        if not others:
            append(_("(none)"), lambda *args: None).set_sensitive(False)

        menu.connect("button-release-event", self._on_menu_button_release)
        menu.connect("key-press-event", self._on_menu_key_press)
        menu.show_all()
        return menu

    def _on_menu_button_release(self, menu, event):
        for item in menu.get_children():
            if isinstance(item, _PanelItem) and item.is_on_close(
                event.x_root, event.y_root
            ):
                self._close_menu_and_discard(menu, item.panel)
                # Or the entry would be activated
                return True
        return False

    def _on_menu_key_press(self, menu, event):
        item = menu.get_selected_item()
        if (
            event.keyval == Gdk.KEY_Delete
            and isinstance(item, _PanelItem)
            and item.panel.discard
        ):
            self._close_menu_and_discard(menu, item.panel)
            return True
        return False

    def _close_menu_and_discard(self, menu, panel):
        menu.popdown()
        # Not right away: the menu has to be gone before asking
        GLib.idle_add(self._discard, panel)

    def _confirm(self, discard: Discard) -> bool:
        dialog = ConfirmationPrompt(
            qltk.get_top_parent(self),
            discard.question,
            discard.detail,
            discard.button,
            discard.icon,
        )
        return dialog.run() == ConfirmationPrompt.RESPONSE_INVOKE

    def _discard(self, panel: AvailablePanel):
        if not self._confirm(panel.discard):
            return
        try:
            panel.discard.run()
        except Exception as error:
            print_exc()
            self._show_error(_("Unable to remove the panel"), str(error))
            return
        self.refresh()

    def _on_add_clicked(self, button):
        if self._add_menu is not None:
            self._add_menu.destroy()
        self._add_menu = self._build_add_menu()
        self._add_menu.attach_to_widget(self, None)
        self._add_menu.popup_at_widget(
            button, Gdk.Gravity.SOUTH_WEST, Gdk.Gravity.NORTH_WEST, None
        )

    def _on_add_blank(self, item):
        text = self._ask(_("New Panel"), _("Name of the panel:"), "", _("_Create"))
        if text is not None:
            self._add(partial(add_panel, self._window, text))

    def _on_show_default(self, item, entry):
        unmark_removed(panel_name(entry.widget))
        set_shown(entry, True)
        self.refresh()

    def _on_add_available(self, item, add):
        self._add(add)

    def _add(self, add):
        try:
            add()
        except Exception as error:
            print_exc()
            self._show_error(_("Unable to add the panel"), str(error))
            return
        self.refresh()

    def _on_rename_clicked(self, button, entry):
        title = self._ask(
            _("Rename Panel"),
            _("New name (leave empty for the default):"),
            entry.display_title,
            _("_Rename"),
        )
        if title is None:
            return
        set_title(entry, title)
        self.refresh()

    def _on_remove_clicked(self, button, entry):
        # The rows are out of date until the table is rebuilt
        self._watch(None)
        remove_panel(self._window, entry)
        self.refresh()

    def _on_restore_clicked(self, button):
        restore_order(self._window)
        self.refresh()

    def _on_visible_toggled(self, button, entry):
        set_shown(entry, button.get_active())
        self._update_status()

    def _on_mode_changed(self, control, entry):
        if isinstance(entry.slot, PanelSlot):
            entry.slot.set_mode(control.get_active_id())
            self._update_status(force_entry=entry)

    def _on_value_activate(self, control, entry):
        self._commit_value(control, entry)

    def _on_value_focus_out(self, control, _event, entry):
        self._commit_value(control, entry)
        # Let GTK go on handling the event
        return False

    def _commit_value(self, control, entry):
        """Apply what was typed in `control` to the slot of `entry`."""
        if isinstance(entry.slot, PanelSlot):
            try:
                mode = entry.slot.get_mode()
                if mode == PROPORTIONAL:
                    value = control.get_text().strip()
                    if value.endswith("%"):
                        value = value[:-1].strip()
                    entry.slot.set_weight(float(value))
                else:
                    entry.slot.set_size_spec(control.get_text())
            except ValueError as error:
                control.get_style_context().add_class("error")
                control.set_tooltip_text(str(error))
                return
            control.get_style_context().remove_class("error")
            control.set_tooltip_text(self._value_tooltip(mode))
            if mode == PROPORTIONAL:
                control.set_text(f"{entry.slot.get_weight():g}%")
            else:
                control.set_text(entry.slot.get_size_spec())

    def _on_value_text_changed(self, value_entry):
        value_entry.set_width_chars(max(7, len(value_entry.get_text())))

    def _on_step_button_press(self, button, event):
        self._step_shift[button] = bool(event.state & Gdk.ModifierType.SHIFT_MASK)
        return False

    def _on_step_clicked(self, button, entry, value_entry, direction):
        if isinstance(entry.slot, PanelSlot):
            step = 10 if self._step_shift.pop(button, False) else 1
            mode = entry.slot.get_mode()
            try:
                if mode == PROPORTIONAL:
                    value = value_entry.get_text().strip()
                    if value.endswith("%"):
                        value = value[:-1].strip()
                    weight = float(value) + direction * step
                    entry.slot.set_weight(min(100, max(0, weight)))
                    value_entry.set_text(f"{entry.slot.get_weight():g}%")
                else:
                    size_spec = _step_size_spec(
                        value_entry.get_text(), direction * step, entry.widget
                    )
                    entry.slot.set_size_spec(size_spec)
                    value_entry.set_text(size_spec)
            except ValueError as error:
                value_entry.get_style_context().add_class("error")
                value_entry.set_tooltip_text(str(error))
                return
            value_entry.get_style_context().remove_class("error")
            value_entry.set_tooltip_text(self._value_tooltip(mode))

    def _on_border_toggled(self, button, entry):
        set_border(entry, button.get_active())


class LayoutWindow(UniqueWindow, PersistentWindowMixin):
    """Holds the `PanelLayoutEditor` of the main window.

    It is not modal, so that changes can be seen and tried out right away.
    Closing it keeps them.
    """

    def __init__(self, parent):
        if self.is_not_unique():
            return
        super().__init__(dialog=False)
        self.set_title(_("Layout"))
        self.set_border_width(12)
        self.set_transient_for(parent)
        self.enable_window_tracking("layout")

        self.editor = PanelLayoutEditor(parent)
        self.add(self.editor)
        self.editor.show()
