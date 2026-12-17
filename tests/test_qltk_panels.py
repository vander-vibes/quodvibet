# Copyright 2026 Quod Libet fork contributors
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 2 of the License, or
# (at your option) any later version.

import random
import time
from types import SimpleNamespace
from unittest import mock

from gi.repository import Gtk
from senf import fsnative

from quodlibet import app, browsers, config, qltk
from quodlibet.commands import registry
from quodlibet.ext.events.themeswitcher import ThemeSwitcher
from quodlibet.formats import AudioFile
from quodlibet.library import SongLibrary
from quodlibet.player.nullbe import NullPlayer
from quodlibet.plugins.gui import UserInterfacePluginHandler
from quodlibet.qltk import panels
from quodlibet.qltk.layouteditor import init_layout, layout_config
from quodlibet.qltk.panels.browserpanel import BrowserPanel
from quodlibet.qltk.panels.playbackpanel import PlaybackPanel
from quodlibet.qltk.panels.queuepanel import QueuePanel
from quodlibet.qltk.panels.sidebarpanel import SidebarPanel
from quodlibet.qltk.panels.utilitypanel import QueueButton, UtilityPanel
from quodlibet.qltk.panelslot import (
    FIXED,
    PROPORTIONAL,
    PanelSlot,
    PanelStack,
    parse_size_spec,
)
from quodlibet.qltk.queue import QueueExpander
from tests import TestCase, destroy_fake_app, init_fake_app, run_gtk_loop


def pump():
    """Lets GTK do its layout, which takes a few frames"""
    for _i in range(25):
        run_gtk_loop()
        time.sleep(0.01)


def find_widget(widget, cls):
    """The first widget of type `cls` in `widget` or below it"""
    if isinstance(widget, cls):
        return widget
    if isinstance(widget, Gtk.Container):
        for child in widget.get_children():
            found = find_widget(child, cls)
            if found is not None:
                return found
    return None


class TPanelNaming(TestCase):
    def test_canonical_names_have_the_panel_suffix(self):
        for cls in (
            BrowserPanel,
            PlaybackPanel,
            UtilityPanel,
            QueuePanel,
            SidebarPanel,
        ):
            assert cls.__name__.endswith("Panel")

    def test_browser_panel_is_exported_by_the_package(self):
        assert panels.BrowserPanel is BrowserPanel


class TPanelSizeSpec(TestCase):
    def test_absolute_units_convert_to_logical_pixels(self):
        assert parse_size_spec("12px") == 12
        assert parse_size_spec("72pt") == 96
        assert parse_size_spec("1pc") == 16
        assert parse_size_spec("1in") == 96
        assert parse_size_spec("2.54cm") == 96
        assert parse_size_spec("25.4mm") == 96

    def test_font_relative_units_use_a_default_or_widget_font(self):
        label = Gtk.Label(label="text")
        for unit in ("em", "rem", "ex", "ch"):
            assert parse_size_spec(f"1{unit}") > 0
            assert parse_size_spec(f"1{unit}", label) > 0

    def test_invalid_or_non_finite_size_specs_are_rejected(self):
        for spec in ("-1px", "1vw", "nope", "9" * 400 + "px"):
            with self.assertRaises(ValueError):
                parse_size_spec(spec)


class TQueuePanel(TestCase):
    def setUp(self):
        config.init()
        init_layout()
        self.panels = []

    def tearDown(self):
        for panel in self.panels:
            panel.destroy()
        config.quit()

    def _make(self, visible):
        layout_config.set("queue", "visible", visible)
        panel = QueuePanel(SongLibrary(), NullPlayer())
        self.panels.append(panel)
        return panel

    def test_is_a_queue_expander(self):
        assert isinstance(self._make(True), QueueExpander)

    def test_exported_by_the_package(self):
        assert panels.QueuePanel is QueuePanel

    def test_visible_as_configured(self):
        assert self._make(True).get_visible()
        assert not self._make(False).get_visible()

    def test_show_all_does_not_reveal_it(self):
        panel = self._make(False)
        box = Gtk.VBox()
        box.add(panel)
        box.show_all()
        assert not panel.get_visible()
        box.destroy()

    def test_show_all_keeps_it_visible(self):
        panel = self._make(True)
        box = Gtk.VBox()
        box.add(panel)
        box.show_all()
        assert panel.get_visible()
        box.destroy()

    def test_visibility_is_saved(self):
        panel = self._make(True)
        panel.set_visible(False)
        assert not layout_config.getboolean("queue", "visible")
        panel.set_visible(True)
        assert layout_config.getboolean("queue", "visible")

    def test_initial_state_is_not_saved(self):
        layout_config.set("queue", "visible", True)
        with mock.patch.object(layout_config, "set") as set_:
            panel = QueuePanel(SongLibrary(), NullPlayer())
            self.panels.append(panel)
        assert not [
            c for c in set_.call_args_list if c.args[:2] == ("queue", "visible")
        ]


def make_stack_window(slot, height=400):
    """A window with `slot` below a Proportional content panel, like the real one"""
    content = Gtk.Label(label="content")
    content.show()
    content_slot = PanelSlot(
        content,
        "memory",
        mode_option="content_panel_mode",
        default_mode=PROPORTIONAL,
        weight_option="content_panel_weight",
    )
    stack = PanelStack()
    stack.pack_start(content_slot, False, True, 0)
    stack.register_panel(content_slot)
    stack.pack_start(slot, False, True, 0)
    stack.register_panel(slot)
    window = Gtk.Window()
    window.set_default_size(300, height)
    window.add(stack)
    window.show_all()
    return window, stack, content_slot


class TQueueSlot(TestCase):
    def setUp(self):
        config.init()
        init_layout()
        self.windows = []

    def tearDown(self):
        for window in self.windows:
            window.destroy()
        config.quit()

    def _make(self, expanded=True, visible=True):
        layout_config.set("queue", "visible", visible)
        if not config.has_option("memory", "queue_panel_size"):
            config.set("memory", "queue_panel_size", "150px")
        queue = QueuePanel(SongLibrary(), NullPlayer())
        queue.set_expanded(expanded)
        slot = PanelSlot(
            queue,
            "memory",
            grip_edge=Gtk.PositionType.TOP,
            takes_share=queue.get_expanded,
            on_expand=lambda: queue.set_expanded(True),
            mode_option="queue_panel_mode",
            default_mode=FIXED,
            size_option="queue_panel_size",
            weight_option="queue_panel_weight",
        )
        window, stack, _content = make_stack_window(slot)
        self.windows.append(window)
        pump()
        return slot, queue, stack

    def test_holds_the_panel(self):
        slot, queue, stack = self._make()
        assert slot.panel is queue
        assert queue.get_parent().get_parent() is slot
        assert slot.get_parent() is stack

    def test_size_from_the_config(self):
        config.set("memory", "queue_panel_size", "200px")
        slot, _queue, _stack = self._make()
        assert slot.get_size_px() == 200
        assert slot.get_allocation().height == 200

    def test_size_does_not_follow_a_window_resize(self):
        slot, _queue, _stack = self._make()
        self.windows[-1].resize(300, 600)
        pump()
        assert slot.get_allocation().height == 150

    def test_dragging_to_the_limit_does_not_grow_the_window(self):
        slot, _queue, stack = self._make()
        window = self.windows[-1]
        initial_height = window.get_allocated_height()
        press = SimpleNamespace(button=1, y_root=0)
        motion = SimpleNamespace(y_root=-10000)
        assert slot._on_press(slot._grip, press)
        assert slot._on_motion(slot._grip, motion)
        pump()
        assert window.get_allocated_height() <= initial_height
        assert slot.get_allocation().height < stack.get_allocation().height

    def test_collapsed_queue_takes_only_its_title(self):
        slot, _queue, stack = self._make(expanded=False)
        assert slot.get_allocation().height < stack.get_allocation().height * 0.2

    def test_expanded_queue_has_room(self):
        slot, _queue, stack = self._make(expanded=True)
        assert slot.get_allocation().height > stack.get_allocation().height * 0.15

    def test_size_is_saved_after_a_drag(self):
        slot, _queue, _stack = self._make(expanded=True)
        top = slot._grips[Gtk.PositionType.TOP]
        assert slot._on_press(top, SimpleNamespace(button=1, y_root=100))
        assert slot._on_motion(top, SimpleNamespace(y_root=70))
        assert slot._on_release(top, SimpleNamespace(button=1, y_root=70))
        pump()
        assert config.get("memory", "queue_panel_size") == "180px"
        assert slot.get_allocation().height == 180

    def test_size_is_kept_while_collapsed(self):
        slot, queue, _stack = self._make(expanded=True)
        slot.set_size_spec("200px")
        queue.set_expanded(False)
        pump()
        assert config.get("memory", "queue_panel_size") == "200px"
        assert slot.get_allocation().height < 100

    def test_expanding_brings_back_the_size(self):
        slot, queue, _stack = self._make(expanded=True)
        slot.set_size_spec("200px")
        pump()
        queue.set_expanded(False)
        pump()
        queue.set_expanded(True)
        pump()
        assert slot.get_allocation().height == 200

    def test_dragging_the_handle_pulls_the_queue_out(self):
        slot, queue, _stack = self._make(expanded=False)
        event = SimpleNamespace(button=1, y_root=0)
        assert slot._on_press(slot._grip, event)
        assert queue.get_expanded()
        # Pulled out from its collapsed height, not jumped to the saved size
        assert slot.get_size_px() < 100

    def test_dragging_an_expanded_queue_stops_at_its_minimum(self):
        slot, _queue, _stack = self._make(expanded=True)
        press = SimpleNamespace(button=1, y_root=0)
        motion = SimpleNamespace(y_root=200)
        assert slot._on_press(slot._grip, press)
        assert slot._on_motion(slot._grip, motion)
        pump()
        minimum, _natural = slot._box.get_preferred_height()
        assert slot.get_allocation().height == minimum

    def test_only_the_preferred_grip_is_shown(self):
        slot, _queue, _stack = self._make(expanded=True)
        assert slot.get_grip_edges() == (Gtk.PositionType.TOP,)

    def test_the_grip_resizes_against_the_content(self):
        slot, _queue, _stack = self._make(expanded=True)
        initial = slot.get_allocation().height
        top = slot._grips[Gtk.PositionType.TOP]
        assert slot._on_press(top, SimpleNamespace(button=1, y_root=100))
        assert slot._on_motion(top, SimpleNamespace(y_root=80))
        pump()
        assert slot.get_allocation().height > initial
        assert slot._on_release(top, SimpleNamespace(button=1, y_root=80))

    def test_clicking_the_collapsed_handle_keeps_the_saved_size(self):
        slot, queue, _stack = self._make(expanded=True)
        slot.set_size_spec("200px")
        pump()
        queue.set_expanded(False)
        pump()
        event = SimpleNamespace(button=1, y_root=0)
        assert slot._on_press(slot._grip, event)
        assert slot._on_release(slot._grip, event)
        pump()
        assert queue.get_expanded()
        assert slot.get_size_spec() == "200px"
        assert config.get("memory", "queue_panel_size") == "200px"

    def test_clicking_the_handle_with_another_button_does_nothing(self):
        slot, queue, _stack = self._make(expanded=False)
        event = SimpleNamespace(button=3, y_root=0)
        assert not slot._on_press(slot._grip, event)
        assert not queue.get_expanded()

    def test_hiding_the_queue_hides_the_slot(self):
        slot, queue, _stack = self._make()
        assert slot.get_visible()
        queue.set_visible(False)
        assert not slot.get_visible()
        queue.set_visible(True)
        assert slot.get_visible()

    def test_hidden_queue_cannot_be_resized(self):
        slot, _queue, _stack = self._make(visible=False)
        event = SimpleNamespace(button=1, y_root=0)
        assert not slot.get_visible()
        assert not slot._on_press(slot._grip, event)

    def test_hidden_queue_stays_hidden(self):
        slot, _queue, stack = self._make(visible=False)
        assert not slot.get_visible()
        stack.show_all()
        assert not slot.get_visible()


class TSidebarPanel(TestCase):
    def setUp(self):
        self.panels = []

    def tearDown(self):
        for panel in self.panels:
            panel.destroy()

    def _make(self):
        panel = SidebarPanel()
        self.panels.append(panel)
        return panel

    def test_exported_by_the_package(self):
        assert panels.SidebarPanel is SidebarPanel

    def test_hidden_to_begin_with(self):
        panel = self._make()
        assert panel.empty
        assert not panel.get_visible()
        assert panel.get_no_show_all()

    def test_show_all_does_not_reveal_it_while_empty(self):
        panel = self._make()
        box = Gtk.VBox()
        box.add(panel)
        box.show_all()
        assert not panel.get_visible()
        box.destroy()

    def test_a_page_shows_it(self):
        panel = self._make()
        label = Gtk.Label(label="content")
        page = panel.add_sidebar(label, "Name")
        assert not panel.empty
        assert panel.get_visible()
        assert panel.get_n_pages() == 1
        assert isinstance(page, Gtk.ScrolledWindow)
        assert label.is_ancestor(page)
        assert page.get_visible()
        assert label.get_visible()
        assert panel.get_tab_label_text(page) == "Name"
        assert not panel.get_tab_detachable(page)
        # and the tab, which is easy to forget with `no_show_all`
        assert panel.get_tab_label(page).get_visible()

    def test_a_tall_page_does_not_make_it_tall(self):
        """It scrolls instead: the panel's parent decides how high it is"""
        panel = self._make()
        tall = Gtk.Label(label="tall")
        tall.set_size_request(-1, 600)
        panel.add_sidebar(tall, "Tall")
        minimum, _natural = panel.get_preferred_height()
        assert minimum < 100

    def test_a_wide_page_does_not_make_it_wide(self):
        panel = self._make()
        wide = Gtk.Label(label="wide")
        wide.set_size_request(1200, -1)
        panel.add_sidebar(wide, "Wide")
        minimum, _natural = panel.get_preferred_width()
        assert minimum < 300

    def test_the_last_page_hides_it(self):
        panel = self._make()
        a = panel.add_sidebar(Gtk.Label(), "a")
        b = panel.add_sidebar(Gtk.Label(), "b")
        panel.remove_sidebar(a)
        assert panel.get_visible()
        assert not panel.empty
        panel.remove_sidebar(b)
        assert not panel.get_visible()
        assert panel.empty

    def test_a_page_after_hiding_shows_it_again(self):
        panel = self._make()
        panel.add_sidebar(Gtk.Label(), "a")
        panel.hide()
        panel.add_sidebar(Gtk.Label(), "b")
        assert panel.get_visible()

    def test_stays_hidden_for_show_all_after_the_pages_are_gone(self):
        panel = self._make()
        page = panel.add_sidebar(Gtk.Label(), "a")
        panel.remove_sidebar(page)
        box = Gtk.VBox()
        box.add(panel)
        box.show_all()
        assert not panel.get_visible()
        box.destroy()


class TSidebarSlot(TestCase):
    def setUp(self):
        config.init()
        init_layout()
        self.windows = []

    def tearDown(self):
        for window in self.windows:
            window.destroy()
        config.quit()

    def _make(self, with_page=True):
        if not config.has_option("memory", "sidebar_panel_size"):
            config.set("memory", "sidebar_panel_size", "100px")
        sidebar = SidebarPanel()
        slot = PanelSlot(
            sidebar,
            "memory",
            mode_option="sidebar_panel_mode",
            default_mode=FIXED,
            size_option="sidebar_panel_size",
            weight_option="sidebar_panel_weight",
        )
        window, stack, content = make_stack_window(slot)
        self.windows.append(window)
        page = None
        if with_page:
            page = sidebar.add_sidebar(Gtk.Label(label="page"), "Page")
        pump()
        return slot, sidebar, content, stack, page

    def test_holds_the_panel(self):
        slot, sidebar, _content, stack, _page = self._make()
        assert slot.panel is sidebar
        assert sidebar.get_parent().get_parent() is slot
        assert slot.get_parent() is stack

    def test_size_from_the_config(self):
        slot, _sidebar, _content, _stack, _page = self._make()
        assert slot.get_size_px() == 100
        assert slot.get_allocation().height == 100

    def test_the_old_options_are_not_used(self):
        """Those were for a sidebar beside the browsers"""
        config.set("memory", "sidebar_pos", 0.8)
        slot, _sidebar, _content, _stack, _page = self._make()
        assert slot.get_allocation().height == 100

    def test_size_is_saved(self):
        slot, _sidebar, _content, _stack, _page = self._make()
        slot.set_size_spec("120px")
        pump()
        assert config.get("memory", "sidebar_panel_size") == "120px"

    def test_content_has_all_the_room_without_a_page(self):
        slot, _sidebar, content, stack, _page = self._make(with_page=False)
        assert not slot.get_visible()
        assert content.get_allocation().height == stack.get_allocation().height

    def test_content_shares_the_room_with_a_page(self):
        slot, _sidebar, content, stack, _page = self._make()
        total = stack.get_allocation().height
        assert content.get_allocation().height < total * 0.9
        assert slot.get_allocation().height > total * 0.1

    def test_only_the_preferred_grip_is_shown(self):
        slot, _sidebar, _content, _stack, _page = self._make()
        assert slot.get_grip_edges() == (Gtk.PositionType.BOTTOM,)

    def test_the_grip_resizes_against_the_content(self):
        slot, _sidebar, _content, _stack, _page = self._make()
        initial = slot.get_allocation().height
        bottom = slot._grips[Gtk.PositionType.BOTTOM]
        assert slot._on_press(bottom, SimpleNamespace(button=1, y_root=100))
        assert slot._on_motion(bottom, SimpleNamespace(y_root=120))
        pump()
        assert slot.get_allocation().height > initial
        assert slot._on_release(bottom, SimpleNamespace(button=1, y_root=120))

    def test_size_survives_the_sidebar_coming_and_going(self):
        slot, sidebar, _content, _stack, page = self._make()
        slot.set_size_spec("120px")
        pump()
        sidebar.remove_sidebar(page)
        pump()
        assert not slot.get_visible()
        sidebar.add_sidebar(Gtk.Label(label="again"), "Again")
        pump()
        assert config.get("memory", "sidebar_panel_size") == "120px"
        assert slot.get_allocation().height == 120


class TQueuePanelInWindow(TestCase):
    """The panel as used by the real main window, and what depends on it"""

    def setUp(self):
        config.init()
        init_layout()
        init_fake_app()

    def tearDown(self):
        destroy_fake_app()
        config.quit()

    def test_window_uses_the_panel(self):
        assert isinstance(app.window.queue_panel, QueuePanel)

    def test_browser_is_a_panel(self):
        panel = app.window.browser_panel
        assert isinstance(panel, BrowserPanel)
        assert panel.get_parent().get_parent() is app.window.browser_slot
        assert panel.get_child().get_parent() is panel

    def test_playback_and_utility_panels_have_slots(self):
        window = app.window
        assert isinstance(window.playback_panel, PlaybackPanel)
        assert isinstance(window.utility_panel, UtilityPanel)
        assert window.playback_slot.get_parent() is window.main_stack
        assert window.utility_slot.get_parent() is window.main_stack
        assert window.playback_panel.get_parent().get_parent() is window.playback_slot
        assert window.utility_panel.get_parent().get_parent() is window.utility_slot
        assert window.status_bar.get_parent().get_parent() is window.utility_panel

    def test_header_widgets_are_inserted_below_the_playback_panel(self):
        window = app.window
        strip = Gtk.Label(label="header")
        window.add_header_widget(strip)
        children = window.main_stack.get_children()
        assert children.index(strip) == children.index(window.playback_slot) + 1
        assert strip.get_visible()
        window.remove_header_widget(strip)
        assert strip.get_parent() is None
        strip.destroy()

    def test_queue_has_its_own_slot(self):
        slot = app.window.queue_slot
        assert isinstance(slot, PanelSlot)
        assert slot.panel is app.window.queue_panel
        assert app.window.queue_panel.get_parent().get_parent() is slot
        # in the main box of the window, with the other panels
        assert slot.get_parent() is app.window.main_stack

    def test_dragging_queue_does_not_grow_the_window(self):
        window = app.window
        window.set_default_size(600, 480)
        window.queue_panel.set_visible(True)
        window.queue_panel.set_expanded(True)
        window.add_sidebar(Gtk.Label(label="side"), "Side")
        window.show_all()
        pump()

        root = window.main_stack
        for index, panel in enumerate(
            (
                window.browser_slot,
                window.playback_slot,
                window.sidebar_slot,
                window.queue_slot,
                window.utility_slot,
            ),
            start=1,
        ):
            root.reorder_child(panel, index)
        pump()
        initial_height = window.get_allocated_height()

        press = SimpleNamespace(button=1, y_root=0)
        motion = SimpleNamespace(y_root=-10000)
        grip = window.queue_slot._grips[Gtk.PositionType.TOP]
        assert grip.get_visible()
        assert window.queue_slot._on_press(grip, press)
        assert window.queue_slot._on_motion(grip, motion)
        pump()

        assert window.get_allocated_height() <= initial_height

    def test_fixed_queue_grip_resizes_against_proportional_panels(self):
        window = app.window
        window.set_default_size(600, 900)
        window.add_sidebar(Gtk.Label(label="side"), "Side")
        window.queue_panel.set_visible(True)
        window.queue_panel.set_expanded(True)
        window.show_all()
        pump()

        slot = window.queue_slot
        grip = slot._grips[Gtk.PositionType.TOP]
        assert grip.get_visible()
        slot_height_before = slot.get_allocated_height()
        sidebar_before = window.sidebar_slot.get_allocated_height()
        browser_before = window.browser_slot.get_allocated_height()
        assert slot._on_press(grip, SimpleNamespace(button=1, y_root=100))
        assert slot._on_motion(grip, SimpleNamespace(y_root=90))
        pump()
        assert slot.get_allocated_height() - slot_height_before == 10
        assert window.sidebar_slot.get_allocated_height() == sidebar_before
        assert window.browser_slot.get_allocated_height() == browser_before - 10
        assert slot._on_release(grip, SimpleNamespace(button=1, y_root=90))
        pump()
        assert layout_config.get("queue", "size") == (
            f"{slot.get_allocated_height()}px"
        )

    def test_dragging_collapsed_queue_expands_in_the_managed_stack(self):
        window = app.window
        window.queue_panel.set_visible(True)
        window.queue_panel.set_expanded(False)
        window.show_all()
        pump()
        slot = window.queue_slot
        compact_height = slot.get_allocated_height()

        grip = slot._grips[Gtk.PositionType.TOP]
        assert slot._on_press(grip, SimpleNamespace(button=1, y_root=100))
        assert window.queue_panel.get_expanded()
        assert slot._on_motion(grip, SimpleNamespace(y_root=80))
        pump()

        assert slot.get_allocated_height() > compact_height
        assert slot._on_release(grip, SimpleNamespace(button=1, y_root=80))

    def _queue_in_window(self, expanded):
        window = app.window
        window.queue_panel.set_visible(True)
        window.queue_panel.set_expanded(expanded)
        window.show_all()
        pump()
        return window.queue_slot

    def _assert_queue_has_room(self):
        slot = app.window.queue_slot
        minimum, _natural = slot._box.get_preferred_height()
        assert slot.get_allocated_height() >= minimum
        below = app.window.utility_slot.get_allocation().y
        allocation = slot.get_allocation()
        assert allocation.y + allocation.height <= below

    def test_queue_is_never_smaller_than_it_needs(self):
        slot = self._queue_in_window(expanded=True)
        slot.set_size_spec("10px")
        pump()
        self._assert_queue_has_room()

        grip = slot._grips[Gtk.PositionType.TOP]
        assert slot._on_press(grip, SimpleNamespace(button=1, y_root=100))
        assert slot._on_motion(grip, SimpleNamespace(y_root=400))
        pump()
        self._assert_queue_has_room()
        assert slot._on_release(grip, SimpleNamespace(button=1, y_root=400))

    def test_collapsed_queue_has_room_for_its_border(self):
        slot = self._queue_in_window(expanded=False)
        add_css = Gtk.CssProvider()
        add_css.load_from_data(b"* { border: 3px solid red; }")
        app.window.queue_panel.get_style_context().add_provider(
            add_css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        app.window.queue_panel.queue_resize()
        pump()
        self._assert_queue_has_room()
        assert slot.get_allocated_height() == slot._minimum_height()

    def test_pressing_the_grip_of_a_collapsed_queue_gives_it_room(self):
        slot = self._queue_in_window(expanded=False)
        grip = slot._grips[Gtk.PositionType.TOP]
        assert slot._on_press(grip, SimpleNamespace(button=1, y_root=100))
        pump()
        self._assert_queue_has_room()
        height = slot.get_allocated_height()
        # The panel follows the pointer from the start, without a dead zone
        assert slot._on_motion(grip, SimpleNamespace(y_root=80))
        pump()
        assert slot.get_allocated_height() == height + 20
        assert slot._on_release(grip, SimpleNamespace(button=1, y_root=80))

    def test_locked_utility_has_no_resize_grip(self):
        window = app.window
        window.set_default_size(700, 900)
        window.add_sidebar(Gtk.Label(label="side"), "Side")
        window.show_all()
        pump()
        stack = window.main_stack
        slot = window.utility_slot
        assert slot.get_mode() == "locked"
        assert stack.grip_edges(slot) == ()

    def test_queue_is_below_the_content(self):
        slot = app.window.queue_slot
        root = app.window.main_stack
        assert slot.get_parent() is root
        assert root.get_children().index(slot) > root.get_children().index(
            app.window.browser_slot
        )

    def test_song_pane_is_only_the_song_list(self):
        songpane = app.window.songpane
        assert songpane is app.window.song_scroller
        assert songpane.get_child() is app.window.songlist
        assert not songpane.is_ancestor(app.window.queue_panel)
        assert not app.window.queue_panel.is_ancestor(songpane)

    def test_queue_spans_the_window_in_every_browser(self):
        """The reason for the panel: it doesn't depend on the browser"""
        app.window.queue_panel.set_visible(True)
        app.window.set_default_size(900, 600)
        app.window.show_all()
        names = [browsers.name(b) for b in browsers.browsers]
        assert len(names) > 5
        widths = {}
        for name in names:
            assert app.window.select_browser(name, app.library, app.player)
            pump()
            queue = app.window.queue_panel
            browser = app.window.browser_panel.get_child()
            browser = browser.get_child()
            assert browser is not None
            assert browser.get_parent() is app.window.browser_panel.get_child()
            window_width = app.window.main_stack.get_allocation().width
            assert queue.get_allocation().width == window_width, name
            assert queue.translate_coordinates(app.window, 0, 0)[0] == 0, name
            assert queue.get_parent().get_parent() is app.window.queue_slot, name
            # what the browser got is still there, and in its own place
            assert app.window.songpane.get_parent() is not None, name
            assert not app.window.queue_slot.is_ancestor(app.window.songpane), name
            widths[name] = app.window.songpane.get_allocation().width
        # not every browser has the song list beside it, so it's not
        # trivially true for them all
        assert min(widths.values()) < window_width * 0.9

    def test_playlist_uses_its_model(self):
        assert app.window.playlist.q is app.window.queue_panel.model

    def test_enqueue_ends_up_in_the_queue(self):
        """What the browsers rely on: `qltk.enqueue()`, `window.enqueue()`"""
        a = AudioFile({"~filename": "/dev/null/a", "title": "a"})
        b = AudioFile({"~filename": "/dev/null/b", "title": "b"})
        assert not app.window.queue_panel.model.get()

        qltk.enqueue([a])
        app.window.enqueue([b], limit=10)
        assert app.window.queue_panel.model.get() == [a, b]

    def test_queue_command(self):
        """Unlike `handle_line()`, `run()` doesn't hide an error"""
        panel = app.window.queue_panel
        slot = app.window.queue_slot
        registry.run(app, "queue", fsnative("1"))
        assert panel.get_visible()
        assert slot.get_visible()
        registry.run(app, "queue", fsnative("0"))
        assert not panel.get_visible()
        assert not slot.get_visible()
        registry.run(app, "queue", fsnative("t"))
        assert panel.get_visible()
        assert slot.get_visible()
        registry.run(app, "queue", fsnative("t"))
        assert not panel.get_visible()
        assert not slot.get_visible()
        assert not layout_config.getboolean("queue", "visible")

    def test_status_bar_button_follows_the_queue(self):
        button = find_widget(app.window, QueueButton)
        panel = app.window.queue_panel
        button.set_active(True)
        assert panel.get_visible()
        assert layout_config.getboolean("queue", "visible")
        button.set_active(False)
        assert not panel.get_visible()
        assert not layout_config.getboolean("queue", "visible")

    def test_button_follows_the_queue_the_other_way(self):
        button = find_widget(app.window, QueueButton)
        app.window.queue_panel.set_visible(True)
        assert button.get_active()
        app.window.queue_panel.set_visible(False)
        assert not button.get_active()

    def test_queue_button_uses_panel_visibility_and_remains_interactive(self):
        window = app.window
        button = find_widget(window, QueueButton)
        assert button.get_sensitive()

        button.set_active(True)
        assert window.queue_slot.get_visible()
        assert window.queue_panel.get_visible()

        window.queue_slot.set_mode(PROPORTIONAL)
        assert button.get_sensitive()
        button.set_active(False)
        assert not window.queue_slot.get_visible()
        assert not window.queue_panel.get_visible()

    def test_refresh(self):
        """Used by the preferences after the time format has changed"""
        app.window.queue_panel.refresh()


class TPanelStackResizing(TestCase):
    """Sizing modes, allocation and dragging in the real main window."""

    NAMES = ("playback", "sidebar", "browser", "queue", "utility")

    def setUp(self):
        config.init()
        init_layout()
        init_fake_app()
        window = app.window
        window.set_default_size(700, 900)
        window.add_sidebar(Gtk.Label(label="side"), "Side")
        window.queue_panel.set_visible(True)
        window.show_all()
        pump()
        self.window = window
        self.stack = window.main_stack

    def tearDown(self):
        destroy_fake_app()
        config.quit()

    def _slot(self, name):
        return getattr(self.window, name + "_slot")

    def _heights(self):
        return {n: self._slot(n).get_allocated_height() for n in self.NAMES}

    def _slots(self):
        return [c for c in self.stack.get_children() if isinstance(c, PanelSlot)]

    def _drag(self, slot, edge, delta):
        """Drag the handle by `delta` pixels (negative: up) and let go."""
        assert self.stack.begin_resize(slot, edge)
        state = self.stack._resize_state
        sign = 1 if edge == Gtk.PositionType.BOTTOM else -1
        self.stack.resize_slot(slot, edge, state["start"] + sign * delta)
        pump()
        during = dict(self.stack._last_heights)
        slot._dragged = True
        self.stack.commit_resize(slot)
        pump()
        return during

    def _filled(self):
        total = sum(
            c.get_allocated_height()
            for c in self.stack.get_children()
            if c.get_visible()
        )
        return abs(total - self.stack.get_allocated_height()) <= 1

    def test_default_sizing_modes(self):
        assert self.window.browser_slot.get_mode() == "proportional"
        assert self.window.browser_slot.get_weight() == 100
        assert self.window.playback_slot.get_mode() == "fixed"
        assert self.window.sidebar_slot.get_mode() == "fixed"
        assert self.window.queue_slot.get_mode() == "fixed"
        assert self.window.utility_slot.get_mode() == "locked"

    def test_fixed_sizes_remain_stable_when_the_window_grows(self):
        fixed_sizes = {
            self.window.playback_slot: "120px",
            self.window.sidebar_slot: "90px",
            self.window.queue_slot: "110px",
            self.window.utility_slot: "60px",
        }
        for slot, size in fixed_sizes.items():
            slot.set_size_spec(size)
        self.window.queue_panel.set_expanded(True)
        self.window.resize(700, 900)
        pump()
        before = {slot: slot.get_allocated_height() for slot in fixed_sizes}
        browser_before = self.window.browser_slot.get_allocated_height()

        self.window.resize(700, 1100)
        pump()

        for slot in fixed_sizes:
            assert slot.get_allocated_height() == before[slot]
        assert self.window.browser_slot.get_allocated_height() > browser_before

    def test_proportional_weights_distribute_the_remaining_height(self):
        browser = self.window.browser_slot
        sidebar = self.window.sidebar_slot
        browser.set_weight(25)
        sidebar.set_mode("proportional")
        sidebar.set_weight(75)
        self.window.resize(700, 1100)
        pump()

        browser_extra = browser.get_allocated_height() - browser._minimum_height()
        sidebar_extra = sidebar.get_allocated_height() - sidebar._minimum_height()
        assert browser_extra > 0
        assert abs(sidebar_extra - browser_extra * 3) <= 3

    def test_zero_weight_leaves_blank_space(self):
        browser = self.window.browser_slot
        browser.set_weight(0)
        pump()
        assert not self._filled()

    def test_no_proportional_panels_fit_the_window_to_the_content(self):
        browser = self.window.browser_slot
        browser.set_mode("fixed")
        pump()
        assert self._filled()
        # The window manager is told not to make the window any higher
        assert abs(self.stack._window_limit - self.window.get_allocated_height()) <= 2

        browser.set_mode("proportional")
        pump()
        assert self.stack._window_limit == PanelStack.NO_LIMIT

    def test_stacks_fit_the_window_to_the_tallest_one(self):
        self.window.browser_slot.set_mode("fixed")
        pump()
        height = self.window.get_allocated_height()
        row = self.window.stack_row
        side = row.add_stack("side", Gtk.PositionType.RIGHT)
        slot = self.window.utility_slot
        self.stack.unregister_panel(slot)
        side.pack_start(slot, False, True, 0)
        side.register_panel(slot)
        slot.set_size_spec(f"{height + 100}px")
        pump()
        tallest = side._required_height(side._visible_children())
        assert abs(side.get_allocated_height() - tallest) <= 2
        assert self.stack._window_limit == side._window_limit
        assert abs(side._window_limit - self.window.get_allocated_height()) <= 2

        # One proportional panel in any stack is enough to free the window
        self.window.browser_slot.set_mode("proportional")
        pump()
        assert side._window_limit == PanelStack.NO_LIMIT

    def test_fixed_size_constraints_are_in_the_stack_minimum(self):
        sizes = {
            self.window.playback_slot: 180,
            self.window.sidebar_slot: 130,
            self.window.queue_slot: 160,
            self.window.utility_slot: 70,
        }
        for slot, size in sizes.items():
            slot.set_size_spec(f"{size}px")
        pump()
        minimum, _natural = self.stack.get_preferred_height()
        assert minimum >= sum(sizes.values())

    def test_utility_panel_background_tracks_theme_switcher(self):
        switcher = ThemeSwitcher()
        preferences = None
        switcher.enabled()
        try:
            preferences = switcher.PluginPreferences()

            def find_combo(widget):
                if isinstance(widget, Gtk.ComboBoxText):
                    return widget
                if isinstance(widget, Gtk.Container):
                    for child in widget.get_children():
                        combo = find_combo(child)
                        if combo is not None:
                            return combo
                return None

            combo = find_combo(preferences)
            assert combo is not None
            for index in range(combo.get_model().iter_n_children(None)):
                combo.set_active(index)
                pump()
                context = self.window.utility_panel.get_style_context()
                found, expected = context.lookup_color("theme_bg_color")
                assert found
                actual = context.get_background_color(Gtk.StateFlags.NORMAL)
                assert (actual.red, actual.green, actual.blue, actual.alpha) == (
                    expected.red,
                    expected.green,
                    expected.blue,
                    expected.alpha,
                )
        finally:
            if preferences is not None:
                preferences.destroy()
            switcher.disabled()

    def test_only_fixed_panels_have_resize_handles(self):
        for expanded in (False, True):
            self.window.queue_panel.set_expanded(expanded)
            pump()
            for child in self._slots():
                expected = (child._grip_edge,) if child.get_mode() == "fixed" else ()
                assert self.stack.grip_edges(child) == expected, (child, expanded)

    def test_fixed_queue_keeps_its_handle_collapsed_or_not(self):
        for expanded in (False, True):
            self.window.queue_panel.set_expanded(expanded)
            pump()
            assert self.stack.grip_edges(self.window.queue_slot) == (
                Gtk.PositionType.TOP,
            )

    def test_a_drag_changes_the_fixed_panel_and_proportional_panels(self):
        self.window.queue_panel.set_expanded(True)
        pump()
        menu = self.stack.get_toplevel().get_child().get_children()[0].get_children()[0]
        proportional = set(self.stack.proportional_slots())
        for name in self.NAMES:
            slot = self._slot(name)
            for edge in self.stack.grip_edges(slot):
                before = dict(self.stack._last_heights)
                menu_before = menu.get_allocated_height()
                sign = 1 if edge == Gtk.PositionType.BOTTOM else -1
                assert self.stack.begin_resize(slot, edge)
                state = self.stack._resize_state
                self.stack.resize_slot(slot, edge, state["start"] + sign * 25)
                during = state["heights"]
                changed = {c for c in during if during[c] != before[c]}
                assert changed <= ({slot} | proportional), name
                assert sum(during.values()) == sum(before.values()), name
                pump()
                assert menu.get_allocated_height() == menu_before
                self.stack.cancel_resize(slot)
                pump()

    def test_a_drag_only_saves_the_dragged_panel(self):
        self.window.queue_panel.set_expanded(True)
        pump()
        for option in ("playback", "utility"):
            assert not layout_config.has_option(option, "size")
        self._drag(self.window.sidebar_slot, Gtk.PositionType.BOTTOM, 40)
        assert layout_config.has_option("sidebar", "size")
        for option in ("playback", "utility"):
            assert not layout_config.has_option(option, "size"), option
        assert not layout_config.has_option("browser", "size")

    def test_a_fixed_panel_cannot_grow_past_proportional_minimums(self):
        slot = self.window.queue_slot
        self.window.queue_panel.set_expanded(True)
        pump()
        edge = Gtk.PositionType.TOP
        assert self.stack.begin_resize(slot, edge)
        self.stack.resize_slot(slot, edge, 100000)
        pump()
        browser = self.window.browser_slot
        assert self.stack._resize_state["heights"][browser] == browser._minimum_height()
        self.stack.cancel_resize(slot)

    def test_a_drag_down_to_its_title_is_allowed_for_every_panel(self):
        for name in self.NAMES:
            slot = self._slot(name)
            for edge in self.stack.grip_edges(slot):
                assert self.stack.begin_resize(slot, edge)
                self.stack.resize_slot(slot, edge, -100000)
                heights = self.stack._resize_state["heights"]
                assert heights[slot] == slot._minimum_height()
                self.stack.cancel_resize(slot)

    def test_multiple_proportional_panels_are_supported(self):
        self.window.sidebar_slot.set_mode(PROPORTIONAL)
        pump()
        assert layout_config.get("sidebar", "mode") == "proportional"
        assert self.window.sidebar_slot.get_mode() == PROPORTIONAL
        assert self.window.browser_slot.get_mode() == PROPORTIONAL
        assert self.stack.grip_edges(self.window.sidebar_slot) == ()
        assert self.stack.grip_edges(self.window.browser_slot) == (())
        assert self.stack.grip_edges(self.window.playback_slot) == (
            Gtk.PositionType.BOTTOM,
        )
        assert self._filled()

    def test_hiding_the_last_proportional_panel_fits_the_window(self):
        self.window.browser_slot.set_panel_visible(False)
        pump()
        assert not self.window.browser_slot.get_visible()
        assert not self.window.browser_panel.get_visible()
        assert self._filled()

    def test_growing_a_panel_raises_the_height_limit(self):
        self.window.browser_slot.set_mode("fixed")
        self.window.queue_panel.set_expanded(True)
        pump()
        slot = self._slot("queue")
        edge = self.stack.grip_edges(slot)[0]
        limit = self.stack._window_limit
        self._drag(slot, edge, 40 if edge == Gtk.PositionType.BOTTOM else -40)
        assert self.stack._window_limit >= limit + 30

    def test_a_cancelled_resize_gives_the_size_back(self):
        self.window.queue_panel.set_expanded(True)
        pump()
        slot = self._slot("queue")
        edge = self.stack.grip_edges(slot)[0]
        before = slot.get_size_spec()
        assert self.stack.begin_resize(slot, edge)
        assert self.stack.is_resizing(slot)
        self.stack.resize_slot(slot, edge, self.stack._resize_state["start"] + 20)
        assert slot.get_size_spec() != before
        self.stack.cancel_resize(slot)
        assert not self.stack.is_resizing(slot)
        assert slot.get_size_spec() == before

    def test_a_panel_hiding_updates_the_layout_once(self):
        with mock.patch.object(self.stack, "_update_grips") as update:
            self.window.browser_slot.set_panel_visible(False)
        assert update.call_count == 1

    def test_proportional_queue_can_be_collapsed(self):
        self.window.queue_slot.set_mode(PROPORTIONAL)
        self.window.queue_panel.set_expanded(False)
        pump()
        queue = self.window.queue_slot
        assert queue.get_mode() == PROPORTIONAL
        assert not self.window.queue_panel.get_expanded()
        assert self._filled()
        assert self.stack.grip_edges(queue) == ()

    def test_layout_changed_is_emitted_when_what_is_in_effect_changes(self):
        seen = []
        self.stack.connect("layout-changed", lambda *args: seen.append(1))
        self.window.sidebar_slot.set_mode(PROPORTIONAL)
        assert seen
        del seen[:]
        self.window.queue_slot.set_visible(False)
        assert seen

    def test_a_slot_does_not_ask_for_its_last_height_as_a_minimum(self):
        for child in self._slots():
            if child.get_visible():
                minimum, natural = child.get_preferred_height()
                content_minimum = child._box.get_preferred_height()[0]
                if child.get_mode() == "proportional":
                    assert minimum == content_minimum
                else:
                    assert minimum >= content_minimum
                assert natural >= minimum
        minimum, _natural = self.stack.get_preferred_height()
        assert minimum < self.stack.get_allocated_height()

    def test_the_window_can_be_made_smaller_in_one_step(self):
        self.window.resize(700, 900)
        pump()
        self.window.resize(700, 500)
        pump()
        assert self.window.get_allocated_height() <= 520

    def test_the_layout_holds_whatever_is_done_to_the_panels(self):
        rng = random.Random(7)
        slots = self._slots()
        for step in range(60):
            action = rng.choice(
                ["drag", "drag", "mode", "hide", "show", "queue", "move"]
            )
            shown = [s for s in slots if s.get_visible()]
            if action == "drag" and shown:
                slot = rng.choice(shown)
                edges = self.stack.grip_edges(slot)
                if edges:
                    edge = edges[0]
                    if self.stack.begin_resize(slot, edge):
                        self.stack.resize_slot(slot, edge, rng.randint(-50, 700))
                        pump()
                        slot._dragged = True
                        self.stack.commit_resize(slot)
            elif action == "drag":
                pass
            elif action == "mode":
                slot = rng.choice(slots)
                slot.set_mode(rng.choice(("locked", "fixed", "proportional")))
                slot.set_weight(rng.choice((0, 25, 100)))
            elif action == "hide":
                rng.choice(slots).set_visible(False)
            elif action == "show":
                rng.choice(slots).set_visible(True)
            elif action == "queue":
                panel = self.window.queue_panel
                panel.set_expanded(not panel.get_expanded())
            else:
                order = self.stack.get_children()
                self.stack.reorder_child(rng.choice(slots), rng.randrange(len(order)))
            pump()
            self._check_invariants(step, action)

    def _check_invariants(self, step, action):
        context = (step, action)
        visible = [c for c in self.stack.get_children() if c.get_visible()]
        slots = [c for c in visible if isinstance(c, PanelSlot)]
        proportional = [
            s for s in self.stack.proportional_slots() if s.get_weight() > 0
        ]
        if proportional:
            assert self._filled(), context
        elif sum(self.stack._last_heights.values()) < self.stack._last_available:
            assert not self._filled(), context
        for slot in slots:
            assert slot.get_allocated_height() >= slot._minimum_height() - 1, context
        for slot in slots:
            edges = self.stack.grip_edges(slot)
            expected = (slot._grip_edge,) if slot.get_mode() == "fixed" else ()
            assert edges == expected, context


class FakePlugin:
    """What `UserInterfacePluginHandler` is given, with what it uses of it"""

    def __init__(self, widget):
        self.widget = widget
        self.id = "Fake Plugin"
        self.name = "Fake"
        self.cls = type(self)

    def get_instance(self):
        return self

    def create_panel(self):
        return self.widget


class TSidebarPanelInWindow(TestCase):
    def setUp(self):
        config.init()
        init_layout()
        init_fake_app()

    def tearDown(self):
        destroy_fake_app()
        config.quit()

    def _show(self):
        app.window.set_default_size(900, 600)
        app.window.show_all()
        pump()

    def test_window_uses_the_panel(self):
        assert isinstance(app.window.sidebar_panel, SidebarPanel)

    def test_layout(self):
        sidebar_panel = app.window.sidebar_panel
        slot = app.window.sidebar_slot
        assert isinstance(slot, PanelSlot)
        assert slot.panel is sidebar_panel
        assert sidebar_panel.get_parent().get_parent() is slot
        # in the main box, above the content and the queue
        assert slot.get_parent() is app.window.main_stack
        children = slot.get_parent().get_children()
        assert children.index(slot) < children.index(app.window.browser_slot)
        assert children.index(slot) < children.index(app.window.queue_slot)

    def test_hidden_while_there_is_nothing_in_it(self):
        self._show()
        assert app.window.sidebar_empty
        assert not app.window.sidebar_panel.get_visible()
        assert not app.window.sidebar_slot.get_visible()

    def test_window_api(self):
        """What the plugins are given, and what they rely on"""
        window = app.window
        label = Gtk.Label(label="x")
        page = window.add_sidebar(label, "Name")
        assert isinstance(page, Gtk.Widget)
        assert not window.sidebar_empty
        assert window.sidebar_panel.get_visible()
        assert window.sidebar_panel.get_tab_label_text(page) == "Name"

        window.hide_sidebar()
        assert not window.sidebar_panel.get_visible()
        assert not window.sidebar_slot.get_visible()
        window.add_sidebar(Gtk.Label(label="y"), "Other")
        assert window.sidebar_panel.get_visible()
        assert window.sidebar_slot.get_visible()

        window.remove_sidebar(page)
        assert not window.sidebar_empty
        assert window.sidebar_panel.get_visible()

    def test_removing_the_last_page(self):
        window = app.window
        page = window.add_sidebar(Gtk.Label(), "Name")
        window.remove_sidebar(page)
        assert window.sidebar_empty
        assert not window.sidebar_panel.get_visible()

    def test_plugin_handler(self):
        """A `UserInterfacePlugin` gets a panel of its own"""
        handler = UserInterfacePluginHandler()
        plugin = FakePlugin(Gtk.Label(label="from a plugin"))
        before = app.window.main_stack.get_children()
        handler.plugin_enable(plugin)
        added = app.window.main_stack.get_children()[len(before) :]
        assert len(added) == 1
        assert isinstance(added[0].panel, panels.PluginPanel)
        assert added[0].panel.layout_name == "plugin-fakeplugin"
        assert plugin.widget.get_visible()
        assert app.window.sidebar_empty
        handler.plugin_disable(plugin)
        assert app.window.main_stack.get_children() == before

    def test_plugin_without_a_panel(self):
        handler = UserInterfacePluginHandler()
        plugin = FakePlugin(None)
        before = app.window.main_stack.get_children()
        handler.plugin_enable(plugin)
        assert app.window.main_stack.get_children() == before
        handler.plugin_disable(plugin)

    def test_spans_the_window_above_the_content(self):
        self._show()
        app.window.add_sidebar(Gtk.Label(label="x"), "Name")
        pump()
        sidebar_panel = app.window.sidebar_panel
        window_width = app.window.main_stack.get_allocation().width
        # a pixel more on each side, as the notebook hides its frame at the edge
        assert window_width <= sidebar_panel.get_allocation().width <= window_width + 2
        assert sidebar_panel.translate_coordinates(app.window, 0, 0)[0] <= 0

        content = app.window.browser_panel
        content_y = content.translate_coordinates(app.window, 0, 0)[1]
        assert sidebar_panel.translate_coordinates(app.window, 0, 0)[1] < content_y

    def test_a_tall_page_stays_in_the_strip(self):
        """It used to be pushed up, behind the top bar and its tabs hidden"""
        self._show()
        tall = Gtk.Label(label="tall")
        tall.set_size_request(-1, 500)
        app.window.add_sidebar(tall, "Tall")
        pump()
        sidebar_panel = app.window.sidebar_panel
        below_playback_panel = (
            app.window.playback_panel.translate_coordinates(app.window, 0, 0)[1]
            + app.window.playback_panel.get_allocation().height
        )
        slot = app.window.sidebar_slot
        assert slot.translate_coordinates(app.window, 0, 0)[1] == below_playback_panel
        assert (
            sidebar_panel.translate_coordinates(app.window, 0, 0)[1]
            == below_playback_panel
        )
        assert sidebar_panel.get_allocation().height <= slot.get_allocation().height

    def test_the_real_plugins_do_not_overflow_it(self):
        """The pages of the plugins, which are tall (like the console)"""
        self._show()
        for height in (219, 300, 450):
            page = Gtk.Label(label="x")
            page.set_size_request(-1, height)
            app.window.add_sidebar(page, f"Page {height}")
        pump()
        sidebar_panel = app.window.sidebar_panel
        top = sidebar_panel.translate_coordinates(app.window, 0, 0)[1]
        assert top >= app.window.playback_panel.get_allocation().height
        assert sidebar_panel.get_tab_label(sidebar_panel.get_nth_page(0)).get_mapped()

    def test_spans_the_window_in_every_browser(self):
        self._show()
        app.window.add_sidebar(Gtk.Label(label="x"), "Name")
        window_width = app.window.main_stack.get_allocation().width
        for browser in browsers.browsers:
            name = browsers.name(browser)
            assert app.window.select_browser(name, app.library, app.player)
            pump()
            width = app.window.sidebar_panel.get_allocation().width
            assert window_width <= width <= window_width + 2, name

    def test_queue_still_spans_the_window(self):
        self._show()
        app.window.queue_panel.set_visible(True)
        app.window.add_sidebar(Gtk.Label(label="x"), "Name")
        pump()
        width = app.window.main_stack.get_allocation().width
        assert app.window.queue_panel.get_allocation().width == width

    def test_browsers_get_the_space_back_when_it_goes(self):
        self._show()
        content = app.window.browser_panel
        before = content.get_allocation().height
        page = app.window.add_sidebar(Gtk.Label(label="x"), "Name")
        pump()
        assert content.get_allocation().height < before
        app.window.remove_sidebar(page)
        pump()
        assert content.get_allocation().height == before

    def test_switching_browsers_keeps_the_page(self):
        page = app.window.add_sidebar(Gtk.Label(label="x"), "Name")
        for name in ("AlbumList", "Playlists", "SearchBar"):
            assert app.window.select_browser(name, app.library, app.player)
            assert page.get_parent() is app.window.sidebar_panel
            assert app.window.sidebar_panel.get_visible()
