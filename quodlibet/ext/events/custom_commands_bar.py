# Copyright 2026 Quod Libet fork contributors
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 2 of the License, or
# (at your option) any later version.

"""Shows the commands of the Custom Commands plugin as panel buttons.

The buttons run their command on the song that is playing.

The commands themselves are still defined and edited in the Custom Commands
plugin (and stored in its ``customcommands.json``). This plugin only adds
presentation settings, so both plugins keep working on their own.

Per command, stored in ``customcommandsbar.json``:

* ``show``:   whether the command gets a button (default: yes)
* ``label``:  the button text (default: the command's name)
* ``folder``: a folder to group the button in (default: none)
* ``after``:  what to put after the button: ``break`` (start a new row),
              ``vline`` (a vertical divider) or ``hline`` (a horizontal
              divider on its own row)

For the whole bar, stored in Quod Libet's own config: how buttons are
aligned in each row, and whether button width and height are automatic or
set by hand (see `parse_size` for the accepted values).
"""

import importlib
import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field

from gi.repository import Gdk, Gtk, Pango

import quodlibet
from quodlibet import _, app, util
from quodlibet.plugins import PluginConfigMixin
from quodlibet.plugins.events import EventPlugin
from quodlibet.plugins.gui import UserInterfacePlugin
from quodlibet.qltk import ErrorMessage, Icons, add_css
from quodlibet.util.dprint import print_d, print_e, print_w
from quodlibet.util.json_data import JSONObjectDict

# -- Settings files ---------------------------------------------------------


def settings_path():
    return os.path.join(quodlibet.get_user_dir(), "lists", "customcommandsbar.json")


def _custom_commands():
    """The Custom Commands plugin module.

    Imported lazily, so that this plugin still loads (and can explain what is
    wrong) if that module is unavailable."""
    return importlib.import_module("quodlibet.ext.songsmenu.custom_commands")


def load_commands():
    """Returns a dict of command name -> `Command`, in the order they are
    defined in the Custom Commands plugin (falling back to its defaults)."""
    module = _custom_commands()
    commands = None
    try:
        with open(module.CustomCommands.COMS_FILE, encoding="utf-8") as f:
            commands = JSONObjectDict.from_json(module.Command, f.read())
    except (OSError, ValueError) as e:
        print_d(f"Couldn't read custom commands ({e}), using defaults")
    if not commands:
        commands = {c.name: c for c in module.CustomCommands.DEFAULT_COMS}
    return commands


def load_settings(filename=None):
    """Returns a dict of command name -> dict of presentation settings"""
    filename = filename or settings_path()
    try:
        with open(filename, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        print_w(f"Couldn't read custom commands bar settings ({e})")
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): v for k, v in data.items() if isinstance(v, dict)}


def save_settings(settings, filename=None):
    filename = filename or settings_path()
    os.makedirs(os.path.dirname(filename), exist_ok=True)
    temp = filename + ".tmp"
    with open(temp, "w", encoding="utf-8") as f:
        json.dump(settings, f, indent=4, ensure_ascii=False)
    os.replace(temp, filename)


# -- What the bar contains --------------------------------------------------

SEPARATOR_KINDS = ("break", "vline", "hline")


@dataclass
class BarButton:
    command: str
    """Name of the command this button runs"""
    label: str
    """Text shown on the button"""


@dataclass
class BarSeparator:
    kind: str
    """``break`` (new row), ``vline`` (vertical divider in the row) or
    ``hline`` (horizontal divider on its own row)"""


@dataclass
class BarFolder:
    name: str
    items: list = field(default_factory=list)
    """`BarButton`s and `BarSeparator`s inside the folder"""

    @property
    def buttons(self):
        return [i for i in self.items if isinstance(i, BarButton)]


def plan_layout(commands, settings):
    """Decides what the bar shows, without touching any widgets.

    Returns a list of `BarButton`, `BarSeparator` and `BarFolder`, in the
    order the commands are defined (a folder sits where its first command is).
    Commands that only make sense for playlists, and hidden ones, are skipped.
    """
    layout = []
    folders = {}
    for name, command in commands.items():
        if command.playlists_only:
            continue
        conf = settings.get(name, {})
        if not conf.get("show", True):
            continue
        label = str(conf.get("label") or "").strip() or name
        folder = str(conf.get("folder") or "").strip()
        if folder:
            if folder not in folders:
                folders[folder] = BarFolder(folder)
                layout.append(folders[folder])
            target = folders[folder].items
        else:
            target = layout
        target.append(BarButton(name, label))
        after = conf.get("after")
        if after in SEPARATOR_KINDS:
            target.append(BarSeparator(after))
    return layout


# -- Button sizes -----------------------------------------------------------

UNITS = ("em", "px")
ALIGNMENTS = ("left", "right", "center", "justify")

_SIZE_RE = re.compile(
    r"^\s*(?P<rel>[*x\u00d7])?\s*(?P<num>\d+(?:[.,]\d+)?|[.,]\d+)\s*(?P<unit>px|em)?\s*$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class SizeSpec:
    """How one dimension (width or height) of a button is decided"""

    manual: bool = False
    """If not set, the size fits the button's contents"""
    value: float = 0.0
    unit: str = "em"
    """``em`` (the font size) or ``px`` (pixels)"""
    relative: bool = False
    """If set, `value` is a multiple of the other dimension, not a size"""


AUTO = SizeSpec()


def parse_size(text, default_unit="em"):
    """Parses what a person typed for a manual size. Returns a `SizeSpec`,
    or None if it isn't valid.

    * ``32``, ``2.5``: a size in `default_unit`
    * ``40px``, ``2.5em``: a size with its own unit
    * ``x2``, ``*2``, ``x1.5``: that many times the other dimension
    """
    match = _SIZE_RE.match(text or "")
    if not match:
        return None
    value = float(match["num"].replace(",", "."))
    if value <= 0:
        return None
    if match["rel"]:
        if match["unit"]:
            return None
        return SizeSpec(True, value, default_unit, relative=True)
    unit = (match["unit"] or default_unit).lower()
    return SizeSpec(True, value, unit)


def resolve_size(natural, minimum, width_spec, height_spec, em_px):
    """Works out a button's size in pixels.

    `natural` and `minimum` are the (width, height) the button asks for.
    Manual sizes are exact, except that they can't go below `minimum`.
    """

    def absolute(spec):
        return max(1, round(spec.value * (em_px if spec.unit == "em" else 1)))

    width, height = natural
    if width_spec.manual and not width_spec.relative:
        width = max(absolute(width_spec), minimum[0])
    if height_spec.manual and not height_spec.relative:
        height = max(absolute(height_spec), minimum[1])
    # A relative size is a multiple of the other one, as it ended up
    if width_spec.manual and width_spec.relative:
        width = max(round(height * width_spec.value), minimum[0], 1)
    if height_spec.manual and height_spec.relative:
        height = max(round(width * height_spec.value), minimum[1], 1)
    return width, height


@dataclass
class BarOptions:
    """Settings for the whole bar"""

    align: str = "left"
    width_manual: bool = False
    width_text: str = "8"
    height_manual: bool = False
    height_text: str = "2.5"
    unit: str = "em"

    def specs(self):
        """The (width, height) `SizeSpec`s. Invalid values count as automatic."""
        width = AUTO
        if self.width_manual:
            width = parse_size(self.width_text, self.unit) or AUTO
        height = AUTO
        if self.height_manual:
            height = parse_size(self.height_text, self.unit) or AUTO
        if width.relative and height.relative:
            return AUTO, AUTO
        return width, height

    def problems(self):
        """Returns a dict of "width" / "height" -> what's wrong with it"""
        problems = {}
        parsed = {}
        for dim in ("width", "height"):
            if not getattr(self, f"{dim}_manual"):
                continue
            spec = parse_size(getattr(self, f"{dim}_text"), self.unit)
            if spec is None:
                problems[dim] = _("Enter a number such as 32, 40px or 2.5em, or x2.")
            parsed[dim] = spec
        if (
            all(s is not None and s.relative for s in parsed.values())
            and len(parsed) == 2
        ):
            msg = _("Width and height can't both be relative to each other.")
            problems["width"] = problems["height"] = msg
        return problems

    @classmethod
    def load(cls, plugin):
        """Reads the options from the plugin's config"""
        default = cls()
        align = plugin.config_get("align", default.align)
        unit = plugin.config_get("unit", default.unit)
        return cls(
            align=align if align in ALIGNMENTS else default.align,
            width_manual=plugin.config_get_bool("width_manual", False),
            width_text=plugin.config_get("width_text", default.width_text),
            height_manual=plugin.config_get_bool("height_manual", False),
            height_text=plugin.config_get("height_text", default.height_text),
            unit=unit if unit in UNITS else default.unit,
        )


# -- Row layout -------------------------------------------------------------


@dataclass
class Entry:
    """One thing to place: sizes are in pixels"""

    kind: str
    """``button``, ``vline`` (a divider inside a row), ``block`` (something
    that takes a whole row, like a folder) or ``break`` (starts a new row)"""
    width: int = 0
    height: int = 0
    min_width: int = 0
    height_for_width: Callable[[int], int] | None = None
    """For blocks: the height they need at a given width"""


@dataclass
class Placed:
    index: int
    x: int = 0
    y: int = 0
    width: int = 0
    height: int = 0
    visible: bool = True


def layout_rows(entries, avail, spacing, row_spacing, align="left", stretch=True):
    """Arranges entries in rows that fit `avail` pixels of width.

    Returns ({entry index: `Placed`}, total height). Row breaks have no
    placement. Dividers that would start or end a row are hidden.

    With `align` set to ``justify`` each row is filled up: buttons grow if
    `stretch` is set, otherwise (their size is exact) the gaps between the
    row's items grow instead.
    """
    avail = max(int(avail), 0)
    rows = []
    widths = {}
    hidden = set()
    row = []
    row_width = 0

    def finish():
        nonlocal row, row_width
        while row and entries[row[-1]].kind == "vline":
            hidden.add(row.pop())
        if row:
            rows.append(row)
        row, row_width = [], 0

    for index, entry in enumerate(entries):
        if entry.kind == "break":
            finish()
        elif entry.kind == "block":
            finish()
            rows.append([index])
        else:
            width = min(entry.width, avail)
            fits = not row or row_width + spacing + width <= avail
            if entry.kind == "vline":
                if not row or entries[row[-1]].kind == "vline" or not fits:
                    hidden.add(index)
                    continue
            elif not fits:
                finish()
            row_width = width if not row else row_width + spacing + width
            row.append(index)
            widths[index] = width
    finish()

    placed = {i: Placed(i, visible=False) for i in hidden}
    y = 0
    for number, row in enumerate(rows):
        if number:
            y += row_spacing
        first = entries[row[0]]
        if first.kind == "block":
            height = first.height_for_width(avail) if first.height_for_width else 0
            height = max(height, first.height)
            placed[row[0]] = Placed(row[0], 0, y, avail, height)
            y += height
            continue

        row_height = max(entries[i].height for i in row)
        sizes = [widths[i] for i in row]
        gaps = [spacing] * (len(row) - 1)
        extra = max(avail - (sum(sizes) + sum(gaps)), 0)
        x = 0
        if align == "right":
            x = extra
        elif align == "center":
            x = extra // 2
        elif align == "justify":
            growing = [k for k, i in enumerate(row) if entries[i].kind == "button"]
            if stretch and growing:
                share, rest = divmod(extra, len(growing))
                for pos, k in enumerate(growing):
                    sizes[k] += share + (1 if pos < rest else 0)
            elif gaps:
                share, rest = divmod(extra, len(gaps))
                for pos in range(len(gaps)):
                    gaps[pos] += share + (1 if pos < rest else 0)

        for k, index in enumerate(row):
            entry = entries[index]
            height = row_height if entry.kind == "vline" else entry.height
            top = y + (row_height - height) // 2
            placed[index] = Placed(index, x, top, sizes[k], height)
            x += sizes[k] + (gaps[k] if k < len(gaps) else 0)
        y += row_height
    return placed, y


def _chrome_width(widget):
    """The width a widget's own padding and border take, so that a button
    squeezed to nothing still has room for its frame"""
    context = widget.get_style_context()
    state = widget.get_state_flags()
    padding = context.get_padding(state)
    border = context.get_border(state)
    return padding.left + padding.right + border.left + border.right + 1


class WrapBox(Gtk.Container):
    """Lays its children out in rows, starting a new row when one is full.

    Unlike `Gtk.FlowBox` the children keep their own widths, and it supports
    row breaks, dividers and per-row alignment (see `layout_rows`).
    """

    __gtype_name__ = "QLCustomCommandsWrapBox"

    SPACING = 4

    # Defaults, because Gtk can call back into us while the object is being
    # set up or torn down, when the instance attributes don't exist
    _items = ()
    _options = BarOptions()

    def __init__(self, options=None):
        super().__init__()
        self.set_has_window(False)
        self._items = []
        self._options = options or BarOptions()

    def set_options(self, options):
        self._options = options
        self.queue_resize()

    def add_item(self, kind, widget=None):
        """Adds a ``button``, ``vline`` or ``block`` widget, or a ``break``"""
        self._items.append((kind, widget))
        if widget is not None:
            widget.set_parent(self)
        self.queue_resize()

    def clear(self):
        for _kind, widget in list(self._items):
            if widget is not None:
                widget.destroy()
        self._items = []
        self.queue_resize()

    # Gtk.Container

    def do_add(self, widget):
        self.add_item("button", widget)

    def do_remove(self, widget):
        for item in self._items:
            if item[1] is widget:
                self._items.remove(item)
                widget.unparent()
                self.queue_resize()
                return

    def do_forall(self, include_internals, callback, *callback_data):
        for _kind, widget in list(self._items):
            if widget is not None:
                callback(widget, *callback_data)

    # Size requests

    def _em_px(self):
        desc = self.get_pango_context().get_font_description()
        size = desc.get_size() / Pango.SCALE if desc else 0
        if size <= 0:
            size = 10
        if desc and desc.get_size_is_absolute():
            return max(size, 1)
        settings = Gtk.Settings.get_default()
        dpi = settings.get_property("gtk-xft-dpi") / 1024 if settings else 0
        if dpi <= 0:
            dpi = 96
        return max(size * dpi / 72, 1)

    def _entries(self):
        width_spec, height_spec = self._options.specs()
        em_px = self._em_px()
        entries = []
        for kind, widget in self._items:
            if kind == "break":
                entries.append(Entry("break"))
            elif kind == "block":
                minimum, natural = widget.get_preferred_width()

                def height_for_width(width, widget=widget):
                    return widget.get_preferred_height_for_width(width)[1]

                entries.append(
                    Entry(
                        "block",
                        width=natural,
                        min_width=minimum,
                        height_for_width=height_for_width,
                    )
                )
            elif kind == "vline":
                entries.append(Entry("vline", width=widget.get_preferred_width()[1]))
            else:
                nat_w = widget.get_preferred_width()[1]
                min_h, nat_h = widget.get_preferred_height()
                # A button may be made narrower than its text (it gets
                # clipped, see do_draw), but not narrower than its frame,
                # and not too short to show a line
                width, height = resolve_size(
                    (nat_w, nat_h),
                    (_chrome_width(widget), min_h),
                    width_spec,
                    height_spec,
                    em_px,
                )
                entries.append(Entry("button", width, height))
        return entries

    def _layout(self, width):
        width_spec, _height_spec = self._options.specs()
        return layout_rows(
            self._entries(),
            width,
            self.SPACING,
            self.SPACING,
            self._options.align,
            stretch=not width_spec.manual,
        )

    def do_get_request_mode(self):
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def do_get_preferred_width(self):
        minimum = natural = 0
        for entry in self._entries():
            if entry.kind != "break":
                natural = max(natural, entry.width)
            minimum = max(minimum, entry.min_width)
        return minimum, max(minimum, natural)

    def do_get_preferred_height_for_width(self, width):
        height = self._layout(width)[1]
        return height, height

    def do_get_preferred_height(self):
        height = self._layout(self.do_get_preferred_width()[1])[1]
        return height, height

    def do_get_preferred_width_for_height(self, height):
        return self.do_get_preferred_width()

    def do_draw(self, cr):
        # Clip each child to its own area, so that text which doesn't fit a
        # button of an exact size is hidden instead of spilling over
        mine = self.get_allocation()
        for _kind, widget in list(self._items):
            if widget is None or not widget.get_child_visible():
                continue
            area = widget.get_allocation()
            cr.save()
            cr.rectangle(area.x - mine.x, area.y - mine.y, area.width, area.height)
            cr.clip()
            self.propagate_draw(widget, cr)
            cr.restore()
        return False

    def do_size_allocate(self, allocation):
        self.set_allocation(allocation)
        placed, _total = self._layout(allocation.width)
        for index, (_kind, widget) in enumerate(self._items):
            if widget is None:
                continue
            spot = placed.get(index)
            if spot is None or not spot.visible:
                widget.set_child_visible(False)
                continue
            widget.set_child_visible(True)
            rect = Gdk.Rectangle()
            rect.x = allocation.x + spot.x
            rect.y = allocation.y + spot.y
            rect.width = spot.width
            rect.height = spot.height
            widget.size_allocate(rect)


# -- Widgets ----------------------------------------------------------------


def _bold(text):
    return f"<b>{util.escape(text)}</b>"


class CommandsBar(Gtk.ScrolledWindow):
    """The panel contents: buttons, dividers, and expanders for folders"""

    def __init__(self, run_callback):
        super().__init__()
        self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.set_shadow_type(Gtk.ShadowType.NONE)
        self._run_callback = run_callback
        self._options = BarOptions()
        self._expanded = {}
        self.buttons = []
        self._sensitive = False
        # One container for the whole life of the bar, which is emptied and
        # refilled: replacing it inside the scrolled window upsets GTK
        self.wrap = WrapBox(self._options)
        self.wrap.set_property("margin", 6)
        self.add(self.wrap)
        viewport = self.get_child()
        if isinstance(viewport, Gtk.Viewport):
            viewport.set_shadow_type(Gtk.ShadowType.NONE)

    def rebuild(self, layout, options=None):
        if options is not None:
            self._options = options
        self.wrap.clear()
        self.wrap.set_options(self._options)
        self.buttons = []

        if not layout:
            hint = Gtk.Label(
                label=_(
                    "No commands to show. Add some in the Custom Commands "
                    "plugin, or check this plugin's preferences."
                ),
                xalign=0,
            )
            hint.set_line_wrap(True)
            self.wrap.add_item("block", hint)
        self._fill(self.wrap, layout)
        self.show_all()

    def set_buttons_sensitive(self, sensitive):
        self._sensitive = sensitive
        for button in self.buttons:
            button.set_sensitive(sensitive)

    def _make_wrap(self):
        return WrapBox(self._options)

    def _fill(self, wrap, items):
        for item in items:
            if isinstance(item, BarFolder):
                wrap.add_item("block", self._make_folder(item))
            elif isinstance(item, BarSeparator):
                if item.kind == "break":
                    wrap.add_item("break")
                elif item.kind == "vline":
                    wrap.add_item(
                        "vline", Gtk.Separator(orientation=Gtk.Orientation.VERTICAL)
                    )
                else:
                    wrap.add_item(
                        "block", Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
                    )
            else:
                wrap.add_item("button", self._make_button(item))

    def _make_button(self, item):
        width_spec, height_spec = self._options.specs()
        button = Gtk.Button(label=item.label)
        if height_spec.manual:
            # Otherwise the theme's minimum height would limit manual heights
            add_css(button, "* { min-height: 0; }")
        if item.label != item.command or width_spec.manual:
            # The full name is the useful thing to know when the text is short
            button.set_tooltip_text(item.command)
        button.set_sensitive(self._sensitive)
        button.connect("clicked", lambda *args: self._run_callback(item.command))
        self.buttons.append(button)
        return button

    def _make_folder(self, folder):
        expander = Gtk.Expander(label=folder.name)
        expander.set_expanded(self._expanded.get(folder.name, False))
        expander.connect("notify::expanded", self._on_expanded, folder.name)
        wrap = self._make_wrap()
        wrap.set_property("margin-start", 12)
        wrap.set_property("margin-top", 3)
        self._fill(wrap, folder.items)
        expander.add(wrap)
        return expander

    def _on_expanded(self, expander, _pspec, name):
        self._expanded[name] = expander.get_expanded()


class PrefsWidget(Gtk.Box):
    """Settings for the whole bar, and per command: whether to show it, its
    button text, folder, and what comes after it"""

    ALIGN_CHOICES = (
        ("left", _("Left")),
        ("right", _("Right")),
        ("center", _("Centered")),
        ("justify", _("Justified")),
    )
    UNIT_CHOICES = (
        ("em", _("em (relative to the font size)")),
        ("px", _("px (pixels)")),
    )
    AFTER_CHOICES = (
        ("none", _("Nothing")),
        ("break", _("Row break")),
        ("vline", _("Vertical divider")),
        ("hline", _("Horizontal divider")),
    )

    def __init__(self, on_change, filename=None, plugin=None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self._on_change = on_change
        self._filename = filename
        self._plugin = plugin or CustomCommandsBar
        self._settings = {}
        self._options = BarOptions.load(self._plugin)
        self._size_entries = {}
        self._manual_buttons = {}

        self.pack_start(self._build_options(), False, False, 0)

        title = Gtk.Label(xalign=0)
        title.set_markup(_bold(_("Commands")))
        self.pack_start(title, False, False, 0)

        self._scroller = Gtk.ScrolledWindow()
        self._scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        self._scroller.set_shadow_type(Gtk.ShadowType.IN)
        self._scroller.set_min_content_height(200)
        self.pack_start(self._scroller, True, True, 0)

        reload_button = Gtk.Button(label=_("Reload commands"))
        reload_button.set_halign(Gtk.Align.START)
        reload_button.set_tooltip_text(
            _("Use after changing commands in the Custom Commands plugin")
        )
        reload_button.connect("clicked", lambda *args: self.rebuild())
        self.pack_start(reload_button, False, False, 0)

        self.rebuild()
        self._show_problems()
        self.show_all()

    # Settings for the whole bar

    def _build_options(self):
        options = self._options
        grid = Gtk.Grid(column_spacing=12, row_spacing=6)

        title = Gtk.Label(xalign=0)
        title.set_markup(_bold(_("Layout")))
        grid.attach(title, 0, 0, 3, 1)

        align = self._make_combo(self.ALIGN_CHOICES, options.align)
        align.connect("changed", self._on_combo, "align")
        self._align_combo = align
        grid.attach(Gtk.Label(label=_("Alignment in each row:"), xalign=0), 0, 1, 1, 1)
        grid.attach(align, 1, 1, 2, 1)

        for row, (dim, text) in enumerate(
            (("width", _("Button width:")), ("height", _("Button height:"))), start=2
        ):
            auto = Gtk.RadioButton(label=_("Auto"))
            auto.set_tooltip_text(_("Fit the button's text"))
            manual = Gtk.RadioButton.new_with_label_from_widget(auto, _("Manual"))
            manual.set_tooltip_text(
                _("Use an exact size; text that doesn't fit is hidden")
            )
            is_manual = getattr(options, f"{dim}_manual")
            manual.set_active(is_manual)
            auto.set_active(not is_manual)
            entry = Gtk.Entry(text=getattr(options, f"{dim}_text"), width_chars=8)
            entry.set_sensitive(is_manual)
            entry.set_tooltip_text(
                _(
                    "A number (32), a number with a unit (40px, 2.5em), "
                    "or a multiple of the other size (x2)"
                )
            )
            entry.connect("changed", self._on_size_text, dim)
            manual.connect("toggled", self._on_manual_toggled, dim, entry)
            self._size_entries[dim] = entry
            self._manual_buttons[dim] = manual

            box = Gtk.Box(spacing=6)
            box.pack_start(auto, False, False, 0)
            box.pack_start(manual, False, False, 0)
            box.pack_start(entry, False, False, 0)
            grid.attach(Gtk.Label(label=text, xalign=0), 0, row, 1, 1)
            grid.attach(box, 1, row, 2, 1)

        unit = self._make_combo(self.UNIT_CHOICES, options.unit)
        unit.connect("changed", self._on_combo, "unit")
        self._unit_combo = unit
        grid.attach(Gtk.Label(label=_("Unit for plain numbers:"), xalign=0), 0, 4, 1, 1)
        grid.attach(unit, 1, 4, 2, 1)

        hint = Gtk.Label(
            label=_(
                "In Manual sizes, x2 (or *2) means twice the other size. For "
                "example, a height of 2.5 and a width of x2 gives buttons "
                "that are 2.5 em high and 5 em wide. With Justified alignment "
                "and a manual width, the gaps between buttons grow instead "
                "of the buttons."
            ),
            xalign=0,
        )
        hint.set_line_wrap(True)
        grid.attach(hint, 0, 5, 3, 1)
        return grid

    @staticmethod
    def _make_combo(choices, active):
        combo = Gtk.ComboBoxText()
        for key, text in choices:
            combo.append(key, text)
        combo.set_active_id(active)
        return combo

    def _save_option(self, name, value):
        self._plugin.config_set(name, value)
        self._options = BarOptions.load(self._plugin)
        self._show_problems()
        self._on_change()

    def _on_combo(self, combo, name):
        self._save_option(name, combo.get_active_id())

    def _on_manual_toggled(self, button, dim, entry):
        manual = button.get_active()
        entry.set_sensitive(manual)
        self._save_option(f"{dim}_manual", "true" if manual else "false")

    def _on_size_text(self, entry, dim):
        self._save_option(f"{dim}_text", entry.get_text())

    def _show_problems(self):
        problems = self._options.problems()
        for dim, entry in self._size_entries.items():
            message = problems.get(dim)
            icon = Icons.DIALOG_WARNING if message else None
            entry.set_icon_from_icon_name(Gtk.EntryIconPosition.SECONDARY, icon)
            entry.set_icon_tooltip_text(Gtk.EntryIconPosition.SECONDARY, message)

    # Settings per command

    def rebuild(self):
        self._settings = load_settings(self._filename)
        commands = load_commands()

        old = self._scroller.get_child()
        if old is not None:
            old.destroy()

        grid = Gtk.Grid(column_spacing=12, row_spacing=6, margin=6)
        headers = [_("Show"), _("Command"), _("Button text"), _("Folder"), _("After")]
        for column, text in enumerate(headers):
            grid.attach(Gtk.Label(label=text, xalign=0), column, 0, 1, 1)

        row = 1
        for name, command in commands.items():
            if command.playlists_only:
                continue
            conf = self._settings.get(name, {})

            show = Gtk.CheckButton(active=bool(conf.get("show", True)))
            show.connect(
                "toggled", lambda w, n=name: self._set(n, "show", w.get_active())
            )

            title = Gtk.Label(label=name, xalign=0, hexpand=True)
            title.set_ellipsize(Pango.EllipsizeMode.END)
            title.set_max_width_chars(32)

            label = Gtk.Entry(text=str(conf.get("label") or ""), placeholder_text=name)
            label.connect(
                "changed", lambda w, n=name: self._set(n, "label", w.get_text())
            )

            folder = Gtk.Entry(
                text=str(conf.get("folder") or ""), placeholder_text=_("(none)")
            )
            folder.connect(
                "changed", lambda w, n=name: self._set(n, "folder", w.get_text())
            )

            after = self._make_combo(self.AFTER_CHOICES, conf.get("after") or "none")
            after.connect(
                "changed", lambda w, n=name: self._set(n, "after", w.get_active_id())
            )

            for column, widget in enumerate([show, title, label, folder, after]):
                grid.attach(widget, column, row, 1, 1)
            row += 1

        self._scroller.add(grid)
        grid.show_all()

    def _set(self, name, key, value):
        self._settings.setdefault(name, {})[key] = value
        try:
            save_settings(self._settings, self._filename)
        except OSError as e:
            print_e(f"Couldn't save custom commands bar settings ({e})")
            return
        self._on_change()


# -- The plugin -------------------------------------------------------------


class CustomCommandsBar(EventPlugin, UserInterfacePlugin, PluginConfigMixin):
    PLUGIN_ID = "CustomCommandsBar"
    PLUGIN_NAME = _("Custom Commands Bar")
    PLUGIN_DESC = _(
        "Shows your Custom Commands as buttons in a panel, with optional "
        "button text, folders, dividers and sizing. The buttons act on the "
        "song that is playing. The commands are edited in the Custom "
        "Commands plugin."
    )
    PLUGIN_ICON = Icons.APPLICATION_UTILITIES

    _current = None
    """The enabled instance, so that preferences can refresh it"""

    _bar = None
    _commands = None
    _player = None
    _player_sigs = ()

    def create_panel(self):
        self._commands = {}
        self._bar = CommandsBar(self._run_command)
        self._player = app.player
        self._player_sigs = [
            self._player.connect("song-started", self._on_song_started),
            self._player.connect("song-ended", self._on_song_ended),
        ]
        type(self)._current = self
        self.refresh()
        return self._bar

    def disabled(self):
        if self._player is not None:
            for sig in self._player_sigs:
                self._player.disconnect(sig)
        self._player = self._bar = None
        self._player_sigs = ()
        if type(self)._current is self:
            type(self)._current = None

    @classmethod
    def refresh_current(cls):
        if cls._current is not None:
            cls._current.refresh()

    @classmethod
    def PluginPreferences(cls, parent):  # noqa
        return PrefsWidget(cls.refresh_current, plugin=cls)

    def refresh(self):
        if self._bar is None:
            return
        self._commands = load_commands()
        layout = plan_layout(self._commands, load_settings())
        self._bar.rebuild(layout, BarOptions.load(type(self)))
        self._bar.set_buttons_sensitive(app.player.song is not None)

    def _on_song_started(self, player, song):
        if self._bar is not None:
            self._bar.set_buttons_sensitive(True)

    def _on_song_ended(self, player, song, stopped):
        # If another song follows, "song-started" turns the buttons back on
        if self._bar is not None:
            self._bar.set_buttons_sensitive(False)

    def _run_command(self, name):
        command = (self._commands or {}).get(name)
        if command is None:
            print_w(f"Unknown custom command {name!r}")
            return
        song = app.player.song
        if song is None:
            return
        print_d(f"Running {name!r} on the playing song")
        try:
            command.run([song])
        except Exception as err:
            print_e(f"Couldn't run command {name}: {type(err)} {err} at:")
            util.print_exc()
            ErrorMessage(
                app.window,
                _("Unable to run custom command %s") % util.escape(name),
                util.escape(str(err)),
            ).run()
