# Copyright 2026 Quod Libet fork contributors
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 2 of the License, or
# (at your option) any later version.

import os
import sys
import time
from types import SimpleNamespace
from unittest import mock

from gi.repository import Gdk, Gtk

from quodlibet import app, config, player
from quodlibet.plugins.gui import UserInterfacePlugin
from quodlibet.qltk import layouteditor, paneleditor, panels
from quodlibet.qltk.layouteditor import LayoutWindow
from quodlibet.qltk.panelstackeditor import PanelStackEditor
from quodlibet.library import SongFileLibrary, SongLibrarian
from quodlibet.qltk.notif import TaskController
from quodlibet.qltk.panels.utilitypanel import QueueButton
from quodlibet.qltk.panelslot import PROPORTIONAL
from quodlibet.qltk.quodlibetwindow import QuodLibetWindow
from tests import TestCase, destroy_fake_app, init_fake_app, mkdtemp, run_gtk_loop


class TPanelLayout(TestCase):
    def _forget_panels(self):
        panels.__path__.remove(self.panel_dir)
        for filename in os.listdir(self.panel_dir):
            name = filename.removesuffix(".py")
            sys.modules.pop(f"{panels.__name__}.{name}", None)
            if hasattr(panels, name):
                delattr(panels, name)

    def setUp(self):
        self.panel_dir = mkdtemp()
        panels.__path__.append(self.panel_dir)
        patcher = mock.patch.object(
            layouteditor, "panels_directory", return_value=self.panel_dir
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._forget_panels)
        self.mod = layouteditor
        config.init()
        init_fake_app()
        TaskController.default_instance = TaskController()

        self.library = SongFileLibrary()
        self.library.librarian = SongLibrarian()
        self.player = player.init_player("nullbe", self.library.librarian)
        self.window = QuodLibetWindow(self.library, self.player, headless=True)
        app.window = self.window

    def tearDown(self):
        self.mod.init_layout()
        self.window.destroy()
        if SongFileLibrary.librarian:
            SongFileLibrary.librarian.destroy()
            SongFileLibrary.librarian = None
        QuodLibetWindow.windows.clear()
        destroy_fake_app()
        config.quit()

    def _entries(self):
        return self.mod.find_entries(self.window)

    def _titles(self):
        return [e.title for e in self._entries()]

    def _ys(self):
        """Where the entries are in the window, from the top"""
        # Time is needed for the layout to be updated after a change
        for _i in range(25):
            run_gtk_loop()
            time.sleep(0.01)
        return [
            e.container.translate_coordinates(self.window, 0, 0)[1]
            for e in self._entries()
        ]

    def _entry(self, title):
        return [e for e in self._entries() if e.title == title][0]

    def _queue_slot(self):
        return self.window.queue_slot

    def _show_queue(self):
        self.window.queue_panel.set_visible(True)
        self.window.show_all()
        run_gtk_loop()

    def _sidebar_slot(self):
        return self.window.sidebar_slot

    def _show_panels(self):
        """Everything shown, to be able to look at where things are"""
        self.window.add_sidebar(Gtk.Label(label="a page"), "Page")
        self._show_queue()

    # --- what is found

    def test_order_follows_the_ui(self):
        titles = self._titles()
        assert titles[0] == "PlaybackPanel"
        assert titles[1] == "SidebarPanel"
        assert titles[2] == "BrowserPanel"
        assert titles[3:] == ["QueuePanel", "UtilityPanel"]

    def test_entries_are_in_screen_order(self):
        self._show_panels()
        ys = self._ys()
        assert ys == sorted(ys)
        assert len(set(ys)) == len(ys)

    def test_browser_is_a_panel(self):
        entries = self._entries()
        browser = entries[2]
        assert browser.widget is self.window.browser_panel
        assert all(self.mod.is_panel(entry.widget) for entry in entries)

    def test_header_widgets_are_not_listed(self):
        self.window.add_header_widget(Gtk.Label(label="header"))
        entries = self._entries()
        # Header widgets do not add rows to the panel list.
        assert len(entries) == 5
        assert [e.title for e in entries].count("BrowserPanel") == 1
        assert not any(e.title == "GtkLabel" for e in entries)

    def test_looks_inside_the_wrappers(self):
        _top, sidebar, browser, queue, _status = self._entries()
        assert sidebar.container is self._sidebar_slot()
        assert sidebar.widget is self.window.sidebar_panel
        assert browser.container is self.window.browser_slot
        assert browser.widget is self.window.browser_panel
        assert queue.container is self._queue_slot()
        assert queue.widget is self.window.queue_panel
        # the wrapper is not a panel itself
        assert "PanelSlot" not in self._titles()

    def test_places(self):
        top, sidebar, browser, queue, status = self._entries()
        assert sidebar.slot is self._sidebar_slot()
        assert queue.slot is self._queue_slot()
        assert browser.slot is browser.container is self.window.browser_slot
        assert top.slot is top.container is self.window.playback_slot
        assert status.slot is status.container is self.window.utility_slot
        assert status.widget is self.window.utility_panel
        entries = (top, sidebar, browser, queue, status)
        assert all(e.movable for e in entries)

    # --- hiding

    def test_hide_and_show(self):
        top = self._entries()[0]
        assert top.container.get_visible()
        self.mod.set_shown(top, False)
        assert not top.container.get_visible()
        # A `show_all()` further up must not bring it back
        self.window.main_stack.show_all()
        assert not top.container.get_visible()
        self.mod.set_shown(top, True)
        assert top.container.get_visible()
        assert top.container.get_no_show_all()

    def test_hide_status_bar(self):
        status = self._entries()[-1]
        assert status.container is self.window.utility_slot
        assert status.widget is self.window.utility_panel
        self.mod.set_shown(status, False)
        assert not status.container.get_visible()

    def test_hide_browser_panel(self):
        browser = self._entry("BrowserPanel")
        self._entry("PlaybackPanel").slot.set_mode(PROPORTIONAL)
        self.mod.set_shown(browser, False)
        assert not browser.container.get_visible()
        self.window.main_stack.show_all()
        assert not browser.container.get_visible()
        self.mod.set_shown(browser, True)
        assert browser.container.get_visible()

    def test_border_colors_are_panel_specific(self):
        colors = [self.mod.get_border_color(entry) for entry in self._entries()]
        assert len(set(colors)) == len(colors)

    def test_hiding_twice_does_nothing(self):
        top = self._entries()[0]
        self.mod.set_shown(top, False)
        self.mod.set_shown(top, False)
        self.mod.set_shown(top, True)
        assert top.container.get_visible()

    def test_hide_the_queue(self):
        self._show_queue()
        queue = self._entry("QueuePanel")
        slot = self._queue_slot()
        self.mod.set_shown(queue, False)
        assert not self.window.queue_panel.get_visible()
        assert not slot.get_visible()
        self.mod.set_shown(queue, True)
        assert self.window.queue_panel.get_visible()
        assert slot.get_visible()
        # It had this on from the start, and must keep it: a `show_all()`
        # would reveal the queue when it has been turned off otherwise
        assert queue.container.get_no_show_all()

    def test_hiding_the_queue_is_its_own_setting(self):
        """The one thing that is saved, as it is the queue's own switch"""
        self._show_queue()
        queue = self._entry("QueuePanel")
        self.mod.set_shown(queue, False)
        assert not layouteditor.layout_config.getboolean("queue", "visible")

    def test_showing_the_queue_again_forgets_it(self):
        self.window.queue_panel.set_visible(False)
        queue = self._entry("QueuePanel")
        self.mod.set_shown(queue, True)
        self.mod.set_shown(queue, False)
        assert not self.window.queue_panel.get_visible()

    def test_the_sidebar_is_hidden_to_begin_with(self):
        sidebar = self._entry("SidebarPanel")
        slot = self._sidebar_slot()
        assert not sidebar.container.get_visible()
        assert not slot.get_visible()
        assert sidebar.container.get_no_show_all()

    def test_show_the_empty_sidebar_and_undo(self):
        sidebar = self._entry("SidebarPanel")
        slot = self._sidebar_slot()
        self.mod.set_shown(sidebar, True)
        assert self.window.sidebar_panel.get_visible()
        assert slot.get_visible()
        self.mod.set_shown(sidebar, False)
        assert not self.window.sidebar_panel.get_visible()
        assert not slot.get_visible()
        assert self.window.sidebar_panel.get_no_show_all()

    def test_hide_the_sidebar_with_a_page(self):
        page = self.window.add_sidebar(Gtk.Label(label="a page"), "Page")
        sidebar = self._entry("SidebarPanel")
        slot = self._sidebar_slot()
        assert self.window.sidebar_panel.get_visible()
        self.mod.set_shown(sidebar, False)
        assert not self.window.sidebar_panel.get_visible()
        assert not slot.get_visible()
        # Another page must not be hidden too, nor must it stay hidden
        self.mod.set_shown(sidebar, True)
        assert self.window.sidebar_panel.get_visible()
        assert slot.get_visible()
        assert self.window.sidebar_panel.get_no_show_all()
        self.window.remove_sidebar(page)
        assert not self.window.sidebar_panel.get_visible()
        assert not slot.get_visible()

    # --- borders

    def test_border(self):
        top = self._entries()[0]
        assert not self.mod.has_border(top)
        self.mod.set_border(top, True)
        assert self.mod.has_border(top)
        self.mod.set_border(top, False)
        assert not self.mod.has_border(top)

    def test_border_around_the_queue(self):
        queue = self._entry("QueuePanel")
        self.mod.set_border(queue, True)
        assert self.mod.has_border(queue)
        assert self.mod._has_class(self.window.queue_panel, self.mod.BORDER_CLASS)

    # --- moving

    def _step(self, entry, offset):
        """Move `entry` by one place, up (-1) or down (1)."""
        widgets = [e.widget for e in self._entries()]
        position = widgets.index(entry.widget) + offset
        return self.mod.move(self.window, entry, position)

    def test_move_over_several_places(self):
        top = self._entries()[0]
        assert self.mod.move(self.window, top, 3)
        assert self._titles() == [
            "SidebarPanel",
            "BrowserPanel",
            "QueuePanel",
            "PlaybackPanel",
            "UtilityPanel",
        ]

    def test_move_down(self):
        self._show_panels()
        top = self._entries()[0]
        assert self._step(top, 1)
        # Every panel has its own place, so this is one step
        titles = self._titles()
        assert titles[0] == "SidebarPanel"
        assert titles[1] == "PlaybackPanel"
        assert titles[2] == "BrowserPanel"
        assert titles[3:] == ["QueuePanel", "UtilityPanel"]
        ys = self._ys()
        assert ys == sorted(ys)

    def test_move_top_bar_under_status_bar(self):
        self._show_panels()
        top = self._entries()[0]
        for _i in range(4):
            assert self._step(top, 1)
        assert not self._step(top, 1)  # the end
        assert self._titles() == [
            "SidebarPanel",
            "BrowserPanel",
            "QueuePanel",
            "UtilityPanel",
            "PlaybackPanel",
        ]
        ys = self._ys()
        assert ys == sorted(ys)

    def test_swap_top_bar_and_status_bar(self):
        self._show_panels()
        top, *_middle, status = self._entries()
        for _i in range(4):
            self._step(top, 1)
        # Now the status bar is right above the top bar; swap them back
        assert self._step(status, 1)
        titles = self._titles()
        assert titles == [
            "SidebarPanel",
            "BrowserPanel",
            "QueuePanel",
            "PlaybackPanel",
            "UtilityPanel",
        ]
        ys = self._ys()
        assert ys == sorted(ys)

    def test_move_up(self):
        self._show_panels()
        status = self._entries()[-1]
        assert self._step(status, -1)
        titles = self._titles()
        assert titles[:2] == ["PlaybackPanel", "SidebarPanel"]
        assert titles[2] == "BrowserPanel"
        assert titles[3:] == ["UtilityPanel", "QueuePanel"]
        ys = self._ys()
        assert ys == sorted(ys)

    def test_cant_move_past_the_ends(self):
        top, *_middle, status = self._entries()
        assert not self._step(top, -1)
        assert not self._step(status, 1)
        assert not self.mod.has_moved(self.window)

    def test_every_panel_can_move(self):
        _top, sidebar, browser, queue, status = self._entries()
        assert sidebar.movable
        assert browser.movable
        assert queue.movable
        assert status.movable

    def test_browser_panel_can_be_moved(self):
        browser = self._entry("BrowserPanel")
        before = self.window.main_stack.get_children()
        assert self._step(browser, 1)
        assert self.window.main_stack.get_children() != before
        assert self._titles()[2] == "QueuePanel"

    def test_move_the_queue_on_its_own(self):
        """Unlike before, the queue does not drag the content with it"""
        self._show_panels()
        queue = self._entry("QueuePanel")
        assert self._step(queue, -1)
        assert self._titles() == [
            "PlaybackPanel",
            "SidebarPanel",
            "QueuePanel",
            "BrowserPanel",
            "UtilityPanel",
        ]
        ys = self._ys()
        assert ys == sorted(ys)

    def test_moving_keeps_panels_in_their_slots(self):
        sidebar_slot = self._sidebar_slot()
        queue_slot = self._queue_slot()
        self._step(self._entries()[0], 1)
        assert self._sidebar_slot() is sidebar_slot
        assert self._queue_slot() is queue_slot
        assert sidebar_slot.panel is self.window.sidebar_panel
        assert queue_slot.panel is self.window.queue_panel
        assert self.window.sidebar_panel.get_parent().get_parent() is sidebar_slot
        assert self.window.queue_panel.get_parent().get_parent() is queue_slot

    def test_menu_bar_stays_on_top(self):
        root = self.window.get_child()
        menubar = root.get_children()[0].get_children()[0]
        assert isinstance(menubar, Gtk.MenuBar)
        top = self._entries()[0]
        assert not self._step(top, -1)
        self._step(top, 1)
        assert root.get_children()[0].get_children()[0] is menubar

    def test_moving_keeps_hidden_and_border_state(self):
        top = self._entries()[0]
        self.mod.set_border(top, True)
        self.mod.set_shown(top, False)
        self._step(top, 1)
        top = self._entry("PlaybackPanel")
        assert self.mod.has_border(top)
        assert not top.container.get_visible()

    def test_restore_order(self):
        before = self.window.main_stack.get_children()
        top = self._entries()[0]
        self._step(top, 1)
        self._step(top, 1)
        assert self.mod.has_moved(self.window)
        self.mod.restore_order(self.window)
        assert not self.mod.has_moved(self.window)
        assert self.window.main_stack.get_children() == before

    # --- the window and its menu entry

    def test_settings_menu(self):
        items = self.window.ui.get_widget("/Menu/Settings").get_submenu()
        assert len([i for i in items.get_children() if i.get_visible()]) == 5
        for name in ["Preferences", "Plugins", "Layout", "EditMode"]:
            assert self.window.ui.get_widget(f"/Menu/Settings/{name}")
        assert self.window.ui.get_widget("/Menu/File/Preferences") is None
        assert self.window.ui.get_widget("/Menu/File/Plugins") is None

    def test_layout_menu_entry_opens_one_window(self):
        item = self.window.ui.get_widget("/Menu/Settings/Layout")
        item.activate()
        item.activate()
        opened = [w for w in LayoutWindow.windows if isinstance(w, LayoutWindow)]
        assert len(opened) == 1
        assert not opened[0].get_modal()
        opened[0].destroy()

    def test_closing_the_window_keeps_the_changes(self):
        window = LayoutWindow(self.window)
        top = self._entries()[0]
        self.mod.set_shown(top, False)
        window.destroy()
        assert not top.container.get_visible()
        assert not LayoutWindow.is_not_unique()

    # --- the layout file

    def test_layout_is_restored(self):
        path = os.path.join(mkdtemp(), "layout")
        self.mod.init_layout(path)
        playback = self._entry("PlaybackPanel")
        self.mod.set_shown(playback, False)
        self.mod.set_border(playback, True)
        self._step(playback, 1)
        self.window.sidebar_slot.set_mode("locked")
        self.window.browser_slot.set_size_spec("300px")
        titles = self._titles()
        self.mod.save_layout()

        self.window.destroy()
        self.mod.init_layout(path)
        self.window = app.window = QuodLibetWindow(
            self.library, self.player, headless=True
        )

        assert self._titles() == titles
        playback = self._entry("PlaybackPanel")
        assert not playback.container.get_visible()
        assert self.mod.has_border(playback)
        assert self.window.sidebar_slot.get_mode() == "locked"
        assert self.window.browser_slot.get_size_spec() == "300px"
        assert self.mod.has_moved(self.window)
        self.mod.restore_order(self.window)
        assert self._titles()[0] == "PlaybackPanel"
        assert not self.mod.layout_config.has_option("window", "order")

    def test_a_new_page_keeps_a_hidden_sidebar_hidden(self):
        self.mod.layout_config.set("sidebar", "visible", "False")
        self.window.add_sidebar(Gtk.Label(label="a page"), "Page")
        assert not self.window.sidebar_panel.get_visible()
        assert not self.window.sidebar_slot.get_visible()

        self.mod.set_shown(self._entry("SidebarPanel"), True)
        assert self.window.sidebar_slot.get_visible()

    def test_refreshing_the_editor_saves_nothing(self):
        editor = PanelStackEditor(self.window).main_view
        page = self.window.add_sidebar(Gtk.Label(label="a page"), "Page")
        editor.refresh()
        self.window.remove_sidebar(page)
        editor.update_status()
        assert not self.mod.layout_config.has_option("sidebar", "visible")
        editor.destroy()

    def test_broken_layout_file(self):
        path = os.path.join(mkdtemp(), "layout")
        with open(path, "w") as h:
            h.write("not a config file")
        self.mod.init_layout(path)
        assert self.mod.layout_config.is_empty()
        assert os.path.exists(path + ".not-valid")

    # --- the editor

    def _cells(self, grid, row):
        return [
            c
            for c in grid.get_children()
            if grid.child_get_property(c, "top-attach") == row
        ]

    def _row_titles(self, grid):
        return {
            grid.child_get_property(c, "top-attach"): c.get_text()
            for c in grid.get_children()
            if isinstance(c, Gtk.Label)
            and grid.child_get_property(c, "left-attach") == 3
            and grid.child_get_property(c, "top-attach") > 0
        }

    def _headers(self, grid):
        return {
            grid.child_get_property(c, "left-attach"): c.get_text()
            for c in grid.get_children()
            if isinstance(c, Gtk.Label)
            and grid.child_get_property(c, "top-attach") == 0
        }

    def _sizing_controls(self, grid, row):
        sizing = self._cell(grid, row, 5)
        children = sizing.get_children()
        return (
            next(c for c in children if isinstance(c, Gtk.ComboBoxText)),
            next(c for c in children if isinstance(c, Gtk.Entry)),
            next(c for c in children if isinstance(c, Gtk.Box)).get_children(),
        )

    def test_preferences(self):
        prefs = PanelStackEditor(self.window).main_view
        grid = prefs._table
        assert isinstance(grid, Gtk.Grid)
        # header + five rows
        rows = {grid.child_get_property(c, "top-attach") for c in grid.get_children()}
        assert rows == {0, 1, 2, 3, 4, 5, 6}  # the last has "+"
        titles = self._row_titles(grid)
        assert self._headers(grid) == {
            0: "Move",
            1: "#",
            3: "Panel",
            5: "Sizing",
            6: "Border",
        }
        assert titles[1] == "Playback"
        assert titles[2] == "Sidebar"
        assert titles[3] == "Browser"
        assert [titles[4], titles[5]] == ["Queue", "Utility"]
        assert all(not title.endswith("Panel") for title in titles.values())
        # Every panel has visibility, sizing-mode and border controls.
        for row in range(1, 6):
            checks = [
                c for c in self._cells(grid, row) if isinstance(c, Gtk.CheckButton)
            ]
            assert len(checks) == 2
        prefs.destroy()

    def test_preferences_sizing_controls_work(self):
        prefs = PanelStackEditor(self.window).main_view
        grid = prefs._table
        top = self._entries()[0]

        def checks(row):
            cells = [
                c for c in self._cells(grid, row) if isinstance(c, Gtk.CheckButton)
            ]
            return sorted(
                cells, key=lambda c: grid.child_get_property(c, "left-attach")
            )

        visible, border = checks(1)
        assert visible.get_active()
        assert not border.get_active()
        border.set_active(True)
        assert self.mod.has_border(top)

        sizing = self._cell(grid, 1, 5)
        mode = next(c for c in sizing.get_children() if isinstance(c, Gtk.ComboBoxText))
        value = next(c for c in sizing.get_children() if isinstance(c, Gtk.Entry))
        assert mode.get_active_id() == "fixed"
        assert "%" not in value.get_text()
        mode.set_active_id("locked")
        assert top.slot.get_mode() == "locked"
        value.set_text("145px")
        value.emit("activate")
        assert top.slot.get_size_spec() == "145px"

        browser_mode, browser_value, _buttons = self._sizing_controls(grid, 3)
        browser_mode.set_active_id("proportional")
        browser_value.set_text("35%")
        browser_value.emit("activate")
        assert self.window.browser_slot.get_mode() == "proportional"
        assert self.window.browser_slot.get_weight() == 35

        visible.set_active(False)
        assert not top.container.get_visible()

        # The sidebar and queue are hidden to begin with; the browser is not.
        for row, panel in [
            (2, self.window.sidebar_panel),
            (3, self.window.browser_panel),
            (4, self.window.queue_panel),
        ]:
            panel_visible, panel_border = checks(row)
            assert panel_visible.get_active() == (row == 3)
            panel_visible.set_active(True)
            assert panel.get_visible()
            panel_border.set_active(True)
            assert self._has_border(panel)
        prefs.destroy()

    def _cell(self, grid, row, column):
        return next(
            cell
            for cell in self._cells(grid, row)
            if grid.child_get_property(cell, "left-attach") == column
        )

    def _row_of(self, title):
        return next(
            row
            for row, entry in enumerate(self._entries(), start=1)
            if entry.title == title
        )

    def test_sizing_modes_are_bound_to_their_panel_rows(self):
        self._show_panels()
        self.window.queue_panel.set_expanded(True)
        run_gtk_loop()
        prefs = PanelStackEditor(self.window).main_view
        grid = prefs._table
        entries = self._entries()
        modes = ("locked", "fixed", "proportional")
        for entry in entries:
            sizing = self._cell(grid, self._row_of(entry.title), 5)
            mode = next(
                c for c in sizing.get_children() if isinstance(c, Gtk.ComboBoxText)
            )
            current = entry.slot.get_mode()
            selected = next(mode for mode in modes if mode != current)
            mode.set_active_id(selected)
            assert entry.slot.get_mode() == selected
            name = layouteditor.panel_name(entry.widget)
            assert layouteditor.layout_config.get(name, "mode") == selected
        prefs.destroy()

    def test_sizing_control_visibility_tracks_mode(self):
        self._show_panels()
        prefs = PanelStackEditor(self.window).main_view
        grid = prefs._table
        sizing = self._cell(grid, self._row_of("SidebarPanel"), 5)
        mode = next(c for c in sizing.get_children() if isinstance(c, Gtk.ComboBoxText))
        value = next(c for c in sizing.get_children() if isinstance(c, Gtk.Entry))

        assert mode.get_active_id() == "fixed"
        assert "%" not in value.get_text()
        mode.set_active_id("proportional")
        assert value.get_text().endswith("%")
        mode.set_active_id("locked")
        assert "%" not in value.get_text()
        prefs.destroy()

    def test_invalid_size_input_is_reported_without_replacing_the_setting(self):
        prefs = PanelStackEditor(self.window).main_view
        grid = prefs._table
        _mode, value, _buttons = self._sizing_controls(
            grid, self._row_of("SidebarPanel")
        )

        value.set_text("12vw")
        value.emit("activate")
        assert self.window.sidebar_slot.get_size_spec() is None
        assert self.mod._has_class(value, "error")
        assert "unit" in value.get_tooltip_text().lower()

        value.set_text("12pt")
        value.emit("activate")
        assert self.window.sidebar_slot.get_size_spec() == "12pt"
        assert not self.mod._has_class(value, "error")
        prefs.destroy()

    def test_leaving_the_size_entry_applies_the_value(self):
        prefs = PanelStackEditor(self.window).main_view
        _mode, value, _buttons = self._sizing_controls(
            prefs._table, self._row_of("SidebarPanel")
        )
        value.set_text("12pt")
        event = Gdk.Event.new(Gdk.EventType.FOCUS_CHANGE)
        # GTK is told to go on handling the event
        assert value.emit("focus-out-event", event) is False
        assert self.window.sidebar_slot.get_size_spec() == "12pt"

        value.set_text("12vw")
        value.emit("focus-out-event", event)
        assert self.window.sidebar_slot.get_size_spec() == "12pt"
        assert self.mod._has_class(value, "error")
        prefs.destroy()

    def test_size_steppers_preserve_units_and_shift_changes_step(self):
        prefs = PanelStackEditor(self.window).main_view
        grid = prefs._table
        _mode, value, buttons = self._sizing_controls(
            grid, self._row_of("SidebarPanel")
        )
        sizing = self._cell(grid, self._row_of("SidebarPanel"), 5)
        assert [button.get_label() for button in buttons] == ["−", "+"]
        assert value.get_width_chars() >= len(value.get_text())
        value.set_text("12.5pt")
        value.emit("activate")
        decrease, increase = buttons
        increase.clicked()
        assert value.get_text() == "13.5pt"
        sizing.on_step_button_press(
            increase, SimpleNamespace(state=Gdk.ModifierType.SHIFT_MASK)
        )
        increase.clicked()
        assert value.get_text() == "23.5pt"
        value.set_text("123456789px")
        assert value.get_width_chars() >= len(value.get_text())

        value.set_text("0px")
        value.emit("activate")
        decrease.clicked()
        assert value.get_text() == "0px"
        prefs.destroy()

    def test_proportional_steppers_show_percent_and_clamp_weights(self):
        prefs = PanelStackEditor(self.window).main_view
        grid = prefs._table
        mode, value, buttons = self._sizing_controls(grid, self._row_of("BrowserPanel"))
        sizing = self._cell(grid, self._row_of("BrowserPanel"), 5)
        assert mode.get_active_id() == "proportional"
        assert value.get_text() == "100%"
        assert [button.get_label() for button in buttons] == ["−", "+"]
        decrease, increase = buttons

        value.set_text("101%")
        value.emit("activate")
        assert self.window.browser_slot.get_weight() == 100
        assert self.mod._has_class(value, "error")
        value.set_text("100%")
        value.emit("activate")
        increase.clicked()
        assert value.get_text() == "100%"

        sizing.on_step_button_press(
            decrease, SimpleNamespace(state=Gdk.ModifierType.SHIFT_MASK)
        )
        decrease.clicked()
        assert value.get_text() == "90%"
        value.set_text("0%")
        value.emit("activate")
        sizing.on_step_button_press(
            decrease, SimpleNamespace(state=Gdk.ModifierType.SHIFT_MASK)
        )
        decrease.clicked()
        assert value.get_text() == "0%"
        mode.set_active_id("fixed")
        assert "%" not in value.get_text()
        prefs.destroy()

    def test_resize_handles_follow_sizing_modes(self):
        self._show_panels()
        self.window.queue_panel.set_expanded(True)
        run_gtk_loop()
        stack = self.window.main_stack
        bottom = Gtk.PositionType.BOTTOM
        assert stack.grip_edges(self.window.browser_slot) == ()
        assert stack.grip_edges(self._sidebar_slot()) == (bottom,)
        assert stack.grip_edges(self._queue_slot()) == (Gtk.PositionType.TOP,)
        self.window.sidebar_slot.set_mode("locked")
        assert stack.grip_edges(self._sidebar_slot()) == ()
        self.window.sidebar_slot.set_mode("fixed")
        assert stack.grip_edges(self._sidebar_slot()) == (bottom,)

    def test_proportional_queue_can_be_hidden_and_collapsed(self):
        self._show_panels()
        stack = self.window.main_stack
        self.window.queue_panel.set_expanded(False)
        run_gtk_loop()
        prefs = PanelStackEditor(self.window).main_view
        grid = prefs._table
        row = self._row_of("QueuePanel")
        sizing = self._cell(grid, row, 5)
        mode = next(c for c in sizing.get_children() if isinstance(c, Gtk.ComboBoxText))
        visible = self._cell(grid, row, 2)
        assert visible.get_sensitive()
        mode.set_active_id("proportional")
        assert self.window.queue_slot.get_mode() == PROPORTIONAL
        assert self.window.queue_slot not in stack.proportional_slots()
        self.window.queue_panel.set_expanded(True)
        run_gtk_loop()
        assert self.window.queue_slot in stack.proportional_slots()
        self.window.queue_panel.set_expanded(False)
        run_gtk_loop()
        assert not self.window.queue_panel.get_expanded()
        assert self.window.queue_slot not in stack.proportional_slots()
        visible.set_active(False)
        assert not self.window.queue_slot.get_visible()
        prefs.destroy()

    def test_queue_button_and_visibility_checkbox_share_state(self):
        self._show_queue()
        prefs = PanelStackEditor(self.window).main_view
        grid = prefs._table
        visible = self._cell(grid, self._row_of("QueuePanel"), 2)
        button = next(
            child
            for child in self.window.utility_panel.get_children()[0].get_children()
            if isinstance(child, QueueButton)
        )

        button.set_active(False)
        assert not self.window.queue_panel.get_visible()
        assert not visible.get_active()

        visible.set_active(True)
        assert self.window.queue_panel.get_visible()
        assert button.get_active()

        self.window.queue_slot.set_mode(PROPORTIONAL)
        assert button.get_sensitive()
        assert visible.get_sensitive()
        prefs.destroy()

    def test_handles_column_is_removed_and_move_column_is_first(self):
        prefs = PanelStackEditor(self.window).main_view
        grid = prefs._table

        assert self._headers(grid) == {
            0: "Move",
            1: "#",
            3: "Panel",
            5: "Sizing",
            6: "Border",
        }
        assert not any(
            isinstance(child, Gtk.Label) and child.get_text() == "Handles"
            for child in grid.get_children()
        )
        assert all(
            grid.child_get_property(child, "left-attach") < 8
            for child in grid.get_children()
        )
        prefs.destroy()

    def _has_border(self, widget):
        return self.mod._has_class(widget, self.mod.BORDER_CLASS)

    def _drop(self, editor, panel, gap):
        moved = editor._drop_panel(panel, gap)
        run_gtk_loop()
        return moved

    def test_every_row_has_a_drag_handle(self):
        editor = PanelStackEditor(self.window).main_view
        for row in range(1, 6):
            handle = self._cell(editor._table, row, 0)
            assert handle.entry.movable
            assert handle.drag_source_get_target_list() is not None
        editor.destroy()

    def _menu(self, editor):
        """The entries of the "+" menu, `None` for the divider"""
        # Kept, as its entries do nothing once the menu is gone
        self._open_menu = menu = editor._build_add_menu()
        return {
            None
            if isinstance(i, Gtk.SeparatorMenuItem)
            else (i.panel.title if hasattr(i, "panel") else i.get_label()): i
            for i in menu.get_children()
        }

    def _click_add(self, editor, name):
        with mock.patch.object(editor, "_ask", return_value=name):
            self._menu(editor)["-blank panel-"].activate()
        run_gtk_loop()

    def _discard(self, editor, title, confirmed=True):
        item = self._menu(editor)[title]
        with mock.patch.object(editor, "_confirm", return_value=confirmed) as ask:
            editor._discard(item.panel)
        run_gtk_loop()
        return ask.call_args[0][0]

    def test_only_added_panels_have_a_close_button(self):
        editor = PanelStackEditor(self.window).main_view
        self._click_add(editor, "Lyrics")
        self._cell(editor._table, 6, 7).clicked()
        items = self._menu(editor)
        assert items["Lyrics"].panel.discard
        for label in ["-blank panel-", "Playback", "Queue"]:
            assert not hasattr(items[label], "panel")
        editor.destroy()

    def test_delete_a_blank_panel(self):
        editor = PanelStackEditor(self.window).main_view
        self._click_add(editor, "Lyrics")
        self._drop(editor, "lyrics", 0)
        self._cell(editor._table, 1, 7).clicked()
        path = self._source("lyricspanel.py")

        question = self._discard(editor, "Lyrics", confirmed=False)
        assert path in question.detail
        assert os.path.exists(path)

        self._discard(editor, "Lyrics")
        assert not os.path.exists(path)
        assert "Lyrics" not in self._menu(editor)
        assert not self.mod.layout_config.has_section("lyrics")
        editor.destroy()

    def test_a_deleted_panel_is_written_anew(self):
        entry = self.mod.add_panel(self.window, "Lyrics")
        with open(self._source("lyricspanel.py"), "a", encoding="utf-8") as handle:
            handle.write("\nLyricsPanel.display_title = 'Old'\n")
        self.mod.remove_panel(self.window, entry)
        self.mod.delete_panel(self.window, "lyrics")
        again = self.mod.add_panel(self.window, "Lyrics")
        assert type(again.widget).display_title == "Lyrics"

    def test_panels_that_cannot_be_deleted(self):
        self.mod.add_panel(self.window, "Lyrics")
        for name in ["lyrics", "queue", "plugin"]:
            with self.assertRaises(ValueError):
                self.mod.delete_panel(self.window, name)
        assert os.path.exists(self._source("lyricspanel.py"))

    def test_closing_a_plugin_panel_disables_the_plugin(self):
        class Plugin(UserInterfacePlugin):
            pass

        plugin = SimpleNamespace(cls=Plugin, id="Fake", name="Fake")
        enabled = {"Fake"}

        def enable(plugin, status):
            if status:
                enabled.add(plugin.id)
                self.mod.add_plugin_panel(self.window, "Fake", "Fake", Gtk.Label())
            else:
                enabled.discard(plugin.id)
                self.mod.remove_plugin_panel(self.window, "Fake")

        manager = mock.Mock(plugins=[plugin])
        manager.enabled.side_effect = lambda p: p.id in enabled
        manager.enable.side_effect = enable
        with mock.patch.object(self.mod.PluginManager, "instance", manager):
            self.mod.add_plugin_panel(self.window, "Fake", "Fake", Gtk.Label())
            editor = PanelStackEditor(self.window).main_view
            self._cell(editor._table, 6, 7).clicked()

            self._discard(editor, "Fake")
            assert not enabled
            manager.save.assert_called_with()
            # still offered, to enable it, but with nothing to close
            item = self._menu(editor)["Fake"]
            assert item.panel.discard is None

            item.activate()
            assert self._titles()[-1] == "PluginPanel"
        editor.destroy()

    def test_add_menu_order(self):
        self.mod.add_plugin_panel(self.window, "Fake", "Fake", Gtk.Label())
        editor = PanelStackEditor(self.window).main_view
        self._cell(editor._table, 6, 7).clicked()
        items = self._menu(editor)
        assert list(items) == [
            "-blank panel-",
            "Playback",
            "Browser",
            "Queue",
            "Utility",
            None,
            "Fake",
        ]
        # default panels which are shown can't be added again
        assert not items["Playback"].get_sensitive()
        assert items["Queue"].get_sensitive()
        items["Queue"].activate()
        assert self.window.queue_slot.get_visible()
        editor.destroy()

    def test_add_menu_with_nothing_else(self):
        editor = PanelStackEditor(self.window).main_view
        items = self._menu(editor)
        assert list(items)[-2:] == [None, "(none)"]
        assert not items["(none)"].get_sensitive()
        editor.destroy()

    def test_removed_blank_panel_is_offered_again(self):
        editor = PanelStackEditor(self.window).main_view
        self._click_add(editor, "lyrics viewer")
        self._cell(editor._table, 6, 7).clicked()
        self._menu(editor)["Lyrics viewer"].activate()
        assert self._titles()[-1] == "LyricsViewerPanel"
        editor.destroy()

    def test_remove_and_restore_a_plugin_panel(self):
        content = Gtk.Label(label="content")
        self.mod.add_plugin_panel(self.window, "Thumb Rating", "Rating", content)
        entry = self._entries()[-1]
        assert entry.display_title == "Rating"
        assert entry.added
        assert entry.slot.get_size_spec() == "150px"

        self.mod.remove_panel(self.window, entry)
        assert len(self._entries()) == 5
        names = self.mod.layout_config.getstringlist("window", "removed_panels")
        assert names == ["plugin-thumbrating"]

        editor = PanelStackEditor(self.window).main_view
        self._menu(editor)["Rating"].activate()
        assert len(self._entries()) == 6
        assert content.get_visible()
        assert content.get_toplevel() is self.window
        editor.destroy()

    def test_disabled_plugin_keeps_its_place_and_settings(self):
        def enable():
            self.mod.add_plugin_panel(self.window, "Fake", "Fake", Gtk.Label())

        enable()
        entry = self._entries()[-1]
        self.mod.move(self.window, entry, 1)
        entry.slot.set_size_spec("90px")
        self.mod.set_shown(entry, False)
        self.mod.remove_plugin_panel(self.window, "Fake")
        assert len(self._entries()) == 5
        # a new order is saved while it is gone
        self.mod.move(self.window, self._entries()[-1], 0)

        enable()
        titles = [e.display_title for e in self._entries()]
        assert titles.index("Fake") == titles.index("Playback") + 1
        entry = self._entries()[titles.index("Fake")]
        assert entry.slot.get_size_spec() == "90px"
        assert not entry.container.get_visible()

    def test_the_table_follows_plugins(self):
        editor = PanelStackEditor(self.window).main_view
        self.mod.add_plugin_panel(self.window, "Fake", "Fake", Gtk.Label())
        run_gtk_loop()
        assert self._row_titles(editor._table)[6] == "Fake"
        self.mod.remove_plugin_panel(self.window, "Fake")
        run_gtk_loop()
        assert 6 not in self._row_titles(editor._table)
        editor.destroy()

    def test_the_menu_enables_a_plugin(self):
        class Plugin(UserInterfacePlugin):
            pass

        plugin = SimpleNamespace(cls=Plugin, id="Fake", name="Fake")
        manager = mock.Mock(plugins=[plugin])
        manager.enabled.return_value = False
        with mock.patch.object(self.mod.PluginManager, "instance", manager):
            editor = PanelStackEditor(self.window).main_view
            self._menu(editor)["Fake"].activate()
        manager.enable.assert_called_once_with(plugin, True)
        manager.save.assert_called_once_with()
        editor.destroy()

    def _source(self, filename):
        return os.path.join(self.panel_dir, filename)

    def test_add_creates_a_source_file(self):
        editor = PanelStackEditor(self.window).main_view
        self._click_add(editor, "lyrics viewer")
        path = self._source("lyricsviewerpanel.py")
        with open(path, encoding="utf-8") as handle:
            source = handle.read()
        compile(source, path, "exec")
        assert "class LyricsViewerPanel(Gtk.Box):" in source
        entry = self._entries()[-1]
        assert entry.display_title == "Lyrics viewer"
        assert entry.added and entry.widget.get_visible()
        assert entry.slot.get_size_spec() == "60px"
        assert path in entry.tooltip
        assert self._cell(editor._table, 6, 7) is not None
        assert not self.mod.has_moved(self.window)
        editor.destroy()

    def test_cancelling_adds_nothing(self):
        editor = PanelStackEditor(self.window).main_view
        self._click_add(editor, None)
        assert len(self._entries()) == 5
        assert not os.listdir(self.panel_dir)
        editor.destroy()

    def test_names_that_cannot_be_used(self):
        self.mod.add_panel(self.window, "Lyrics")
        for name in ["", "  ", "1st", "a.b", "../x", "ü", "window", "Browser"]:
            with self.assertRaises(ValueError):
                self.mod.add_panel(self.window, name)
        with self.assertRaises(ValueError):
            self.mod.add_panel(self.window, "lyrics panel")
        assert os.listdir(self.panel_dir).count("lyricspanel.py") == 1
        assert len(self._entries()) == 6

    def test_an_error_is_shown(self):
        editor = PanelStackEditor(self.window).main_view
        with mock.patch.object(editor, "_show_error") as show:
            self._click_add(editor, "Browser")
        assert show.called
        editor.destroy()

    def test_remove_keeps_the_source_file(self):
        editor = PanelStackEditor(self.window).main_view
        children = self.window.main_stack.get_children()
        self._click_add(editor, "Lyrics")
        self._drop(editor, "lyrics", 0)
        self._cell(editor._table, 1, 7).clicked()
        run_gtk_loop()
        config_ = self.mod.layout_config
        assert not config_.has_section("lyrics")
        assert "lyrics" not in config_.getstringlist("window", "order")
        assert config_.getstringlist("window", "added_panels") == []
        assert self.window.main_stack.get_children() == children
        assert os.path.exists(self._source("lyricspanel.py"))
        editor.destroy()

    def test_adding_again_uses_the_existing_file(self):
        entry = self.mod.add_panel(self.window, "Lyrics")
        self.mod.remove_panel(self.window, entry)
        with open(self._source("lyricspanel.py"), "a", encoding="utf-8") as handle:
            handle.write("# my work\n")
        self.mod.add_panel(self.window, "Lyrics")
        with open(self._source("lyricspanel.py"), encoding="utf-8") as handle:
            assert handle.read().endswith("# my work\n")

    def _listed(self):
        return [e.display_title for e in self.mod.listed_entries(self.window)]

    def test_every_row_can_be_removed(self):
        editor = PanelStackEditor(self.window).main_view
        for row in range(1, 6):
            assert self._cell(editor._table, row, 7) is not None
        editor.destroy()

    def test_remove_and_add_a_default_panel(self):
        editor = PanelStackEditor(self.window).main_view
        children = self.window.main_stack.get_children()
        self._cell(editor._table, 1, 7).clicked()
        assert "Playback" not in self._listed()
        assert "Playback" not in self._row_titles(editor._table).values()
        assert not self.window.playback_slot.get_visible()
        # the window still has it
        assert self.window.main_stack.get_children() == children

        item = self._menu(editor)["Playback"]
        assert item.get_sensitive()
        item.activate()
        assert self._listed()[0] == "Playback"
        assert self.window.playback_slot.get_visible()
        editor.destroy()

    def test_the_queue_button_brings_back_a_removed_queue(self):
        editor = PanelStackEditor(self.window).main_view
        self.mod.remove_panel(self.window, self._entry("QueuePanel"))
        editor.refresh()
        assert "Queue" not in self._listed()
        self.window.queue_slot.set_panel_visible(True)
        run_gtk_loop()
        assert "Queue" in self._listed()
        assert "Queue" in self._row_titles(editor._table).values()
        editor.destroy()

    def test_every_panel_removed(self):
        editor = PanelStackEditor(self.window).main_view
        for _number in range(5):
            self._cell(editor._table, 1, 7).clicked()
            run_gtk_loop()
        assert not self._listed()
        # the "+" button is still there to add them again
        self._menu(editor)["Utility"].activate()
        assert self._listed() == ["Utility"]
        editor.destroy()

    def test_dropping_with_a_removed_panel(self):
        editor = PanelStackEditor(self.window).main_view
        self.mod.remove_panel(self.window, self._entry("SidebarPanel"))
        editor.refresh()
        assert self._drop(editor, "playback", 2)
        assert self._listed()[:2] == ["Browser", "Playback"]
        editor.destroy()

    def test_removed_default_panels_stay_removed(self):
        path = os.path.join(mkdtemp(), "layout")
        self.mod.init_layout(path)
        for name in ["PlaybackPanel", "QueuePanel", "SidebarPanel"]:
            self.mod.remove_panel(self.window, self._entry(name))
        self.mod.save_layout()

        self.window.destroy()
        self.mod.init_layout(path)
        self.window = app.window = QuodLibetWindow(
            self.library, self.player, headless=True
        )

        assert self._listed() == ["Browser", "Utility"]
        assert not self.window.playback_slot.get_visible()
        # a plugin using the sidebar doesn't bring it back
        self.window.add_sidebar(Gtk.Label(label="a page"), "Page")
        assert not self.window.sidebar_slot.get_visible()

    def test_restore_order_keeps_added_panels(self):
        added = self.mod.add_panel(self.window, "Lyrics")
        assert self.mod.move(self.window, added, 0)
        self.mod.restore_order(self.window)
        assert self._titles()[-1] == "LyricsPanel"
        assert len(self._entries()) == 6
        assert not self.mod.has_moved(self.window)

    def test_added_panels_are_restored(self):
        path = os.path.join(mkdtemp(), "layout")
        self.mod.init_layout(path)
        lyrics = self.mod.add_panel(self.window, "Lyrics")
        lyrics.slot.set_size_spec("90px")
        self.mod.set_title(lyrics, "Words")
        self.mod.move(self.window, lyrics, 1)
        self.mod.set_shown(self.mod.add_panel(self.window, "Scope"), False)
        self.mod.save_layout()

        self.window.destroy()
        self.mod.init_layout(path)
        self.window = app.window = QuodLibetWindow(
            self.library, self.player, headless=True
        )

        entries = self._entries()
        assert len(entries) == 7
        assert entries[1].display_title == "Words"
        assert entries[1].slot.get_size_spec() == "90px"
        assert entries[-1].display_title == "Scope"
        assert not entries[-1].container.get_visible()
        self.mod.restore_order(self.window)
        assert [e.display_title for e in self._entries()][-2:] == ["Words", "Scope"]

    def test_a_broken_panel_does_not_stop_the_window(self):
        with open(self._source("brokenpanel.py"), "w", encoding="utf-8") as handle:
            handle.write("this is not python")
        self.mod.layout_config.set("window", "added_panels", "broken,missing")
        self.mod.apply_layout(self.window)
        assert len(self._entries()) == 5
        names = self.mod.layout_config.getstringlist("window", "added_panels")
        assert names == ["broken", "missing"]

    # --- panel stacks

    def _stacks(self):
        return self.mod.panel_stacks(self.window)

    def _stack_editor(self):
        editor = PanelStackEditor(self.window)
        self.addCleanup(editor.destroy)
        return editor

    def _names(self, stack):
        entries = self.mod.listed_entries(self.window, stack)
        return [self.mod.panel_name(e.widget) for e in entries]

    def test_buttons_add_empty_stacks_on_either_side(self):
        editor = self._stack_editor()
        editor.add_left.clicked()
        editor.add_right.clicked()
        left, main, right = self._stacks()
        assert main is self.window.main_stack
        assert self._names(left) == self._names(right) == []
        assert [view.stack for view in editor.views] == [left, main, right]
        assert [view.get_label() for view in editor.views] == [
            "Left",
            "Main",
            "Right",
        ]
        assert editor.views[0].remove_button.get_visible()
        assert not editor.main_view.remove_button.get_visible()

    def test_drag_a_panel_to_another_stack_and_back(self):
        editor = self._stack_editor()
        editor.add_right.clicked()
        main, right = self._stacks()
        view = editor.views[1]
        assert view._drop_panel("queue", 0)
        assert view._drop_panel("sidebar", 0)
        assert self._names(right) == ["sidebar", "queue"]
        assert "queue" not in self._names(main)
        assert self.mod.has_moved(self.window)
        run_gtk_loop()
        assert editor.main_view._drop_panel("queue", 1)
        assert self._names(main).index("queue") == 1
        assert self.mod.layout_config.get("queue", "stack", "") == ""

    def test_restore_brings_panels_back_to_the_main_stack(self):
        main = self.window.main_stack
        before = self._names(main)
        stack = self.mod.add_stack(self.window, Gtk.PositionType.LEFT)
        self.mod.move_to_stack(self.window, self._entry("QueuePanel"), stack)
        self.mod.restore_order(self.window)
        assert self._names(main) == before
        assert self._names(stack) == []
        assert not self.mod.has_moved(self.window)

    def test_add_a_panel_to_another_stack(self):
        stack = self.mod.add_stack(self.window, Gtk.PositionType.RIGHT)
        self.mod.add_panel(self.window, "lyrics", stack)
        assert self._names(stack) == ["lyrics"]
        self.mod.add_stack(self.window, Gtk.PositionType.LEFT)
        editor = self._stack_editor()
        left = editor.views[0]
        menu = left._build_add_menu()
        queue = next(i for i in menu.get_children() if i.get_label() == "Queue")
        assert queue.get_sensitive()
        queue.activate()
        assert self._names(left.stack) == ["queue"]

    def test_only_empty_side_stacks_can_be_removed(self):
        stack = self.mod.add_stack(self.window, Gtk.PositionType.RIGHT)
        self.mod.move_to_stack(self.window, self._entry("QueuePanel"), stack)
        for occupied in (stack, self.window.main_stack):
            with self.assertRaises(ValueError):
                self.mod.remove_stack(self.window, occupied)
        self.mod.remove_panel(self.window, self._entry("QueuePanel"))
        editor = self._stack_editor()
        editor.views[1].remove_button.clicked()
        assert self._stacks() == [self.window.main_stack]
        assert len(editor.views) == 1
        # The removed panel is kept, in the main stack
        assert self._entry("QueuePanel").stack is self.window.main_stack
        assert not self.mod.layout_config.has_option("window", "stacks")

    def test_stacks_are_restored(self):
        path = os.path.join(mkdtemp(), "layout")
        self.mod.init_layout(path)
        for side in [Gtk.PositionType.LEFT] * 2 + [Gtk.PositionType.RIGHT]:
            self.mod.add_stack(self.window, side)
        ids = [s.stack_id for s in self._stacks()]
        right = self._stacks()[-1]
        self.mod.move_to_stack(self.window, self._entry("QueuePanel"), right)
        self.mod.move_to_stack(self.window, self._entry("SidebarPanel"), right, 0)
        self.mod.save_layout()
        self.window.destroy()
        self.mod.init_layout(path)
        self.window = app.window = QuodLibetWindow(
            self.library, self.player, headless=True
        )
        assert [s.stack_id for s in self._stacks()] == ids
        assert self._names(self._stacks()[-1]) == ["sidebar", "queue"]

    def test_stacks_are_side_by_side_and_share_the_window_height(self):
        self.window.set_default_size(900, 700)
        self.window.show_all()
        stack = self.mod.add_stack(self.window, Gtk.PositionType.LEFT)
        for _i in range(25):
            run_gtk_loop()
            time.sleep(0.01)
        left, main = stack.get_allocation(), self.window.main_stack.get_allocation()
        assert left.width >= 60
        assert left.x + left.width <= main.x
        assert (left.y, left.height) == (main.y, main.height)

    # --- Edit Mode

    def _edit_mode(self, stacks=1):
        self.window.set_default_size(1000, 700)
        self.window.show_all()
        for _i in range(stacks - 1):
            self.mod.add_stack(self.window, Gtk.PositionType.RIGHT)
        self.window.ui.get_widget("/Menu/Settings/EditMode").set_active(True)
        self._settle()
        return self.window.edit_mode

    def _card(self, mode, name):
        return next(
            c
            for c in mode.canvas.cards
            if c.movable and self.mod.panel_name(c.widget.panel) == name
        )

    def _drag(self, mode, source, x, y):
        canvas = mode.canvas
        start = source.x + source.width / 2, source.y + source.height / 2
        canvas.do_button_press_event(SimpleNamespace(button=1, x=start[0], y=start[1]))
        canvas.do_motion_notify_event(SimpleNamespace(x=x, y=y))
        canvas.do_button_release_event(SimpleNamespace(button=1, x=x, y=y))
        self._settle()

    def test_edit_mode_covers_the_panels(self):
        assert not self.window.edit_mode.buttons.get_visible()
        mode = self._edit_mode()
        assert mode.buttons.get_visible()
        assert mode.canvas.has_focus()
        assert not mode.save_button.get_sensitive()
        row = self.window.stack_row.get_allocation()
        assert mode.canvas.get_allocation().width == row.width
        assert mode.canvas.get_allocation().height == row.height
        column = mode.canvas.columns[0]
        for card in mode.canvas.cards:
            assert card.surface is not None
            assert card.area.x - column.area.x == 5
            assert card.area.y > column.handle.y + column.handle.height

        self.window.browser.activate()
        self.window.songlist.grab_focus()
        self._settle()
        assert mode.canvas.has_focus()

    def test_edit_mode_buttons_are_centered(self):
        mode = self._edit_mode()
        allocation = mode.buttons.get_allocation()
        middle = allocation.x + allocation.width / 2
        assert abs(middle - self.window.get_allocated_width() / 2) <= 2

    def test_drag_a_panel_and_cancel(self):
        mode = self._edit_mode(stacks=2)
        main, side = self._stacks()
        before = self._names(main)
        column = mode.canvas.columns[1]
        self._drag(
            mode,
            self._card(mode, "playback").area,
            column.area.x + column.area.width / 2,
            300,
        )
        assert self._names(side) == ["playback"]
        assert mode.is_dirty()
        assert mode.save_button.get_sensitive()

        mode.cancel_button.clicked()
        assert not mode.active
        assert self._names(main) == before
        assert self._names(side) == []

    def test_drag_a_panel_within_its_stack_and_revert(self):
        mode = self._edit_mode()
        main = self.window.main_stack
        before = self._names(main)
        utility = self._card(mode, "utility").area
        self._drag(mode, utility, utility.x + 10, 30)
        assert self._names(main)[0] == "utility"
        mode.revert_button.clicked()
        assert self._names(main) == before
        assert mode.active
        assert not mode.is_dirty()

    def test_drag_a_stack_by_its_handle_and_save(self):
        path = os.path.join(mkdtemp(), "layout")
        self.mod.init_layout(path)
        mode = self._edit_mode(stacks=2)
        main, side = self._stacks()
        self._drag(mode, mode.canvas.columns[1].handle, 2, 10)
        assert self._stacks() == [side, main]
        mode.save_button.clicked()
        assert not mode.is_dirty()
        saved = self.mod.LayoutConfig()
        saved.read(path)
        assert saved.getstringlist("window", "stacks") == ["stack1", "main"]
        mode.cancel_button.clicked()
        assert self._stacks() == [side, main]

    def test_toggling_edit_mode_off_asks_about_unsaved_moves(self):
        mode = self._edit_mode(stacks=2)
        main, side = self._stacks()
        item = self.window.ui.get_widget("/Menu/Settings/EditMode")
        self._drag(mode, mode.canvas.columns[1].handle, 2, 10)
        cancel = Gtk.ResponseType.CANCEL
        with mock.patch.object(mode, "_ask_unsaved", return_value=cancel):
            item.set_active(False)
        assert mode.active
        assert item.get_active()
        discard = paneleditor.UnsavedChangesPrompt.RESPONSE_DISCARD
        with mock.patch.object(mode, "_ask_unsaved", return_value=discard):
            item.set_active(False)
        assert not mode.active
        assert self._stacks() == [main, side]

    def test_quitting_in_edit_mode_drops_unsaved_moves(self):
        mode = self._edit_mode(stacks=2)
        self._drag(mode, mode.canvas.columns[1].handle, 2, 10)
        self.window.destroy()
        assert self.mod.layout_config.getstringlist("window", "stacks") == [
            "main",
            "stack1",
        ]

    def test_panel_editor_stays_open_when_its_panel_is_moved(self):
        stack = self.mod.add_stack(self.window, Gtk.PositionType.RIGHT)
        window, editor = self._edit()
        self.mod.move_to_stack(self.window, self._entry("PlaybackPanel"), stack)
        self._settle()
        assert window.panel_editor is editor

    # --- stack widths

    def _settle(self):
        for _i in range(25):
            run_gtk_loop()
            time.sleep(0.01)

    def _two_stacks(self):
        self.window.set_default_size(1200, 700)
        self.window.show_all()
        stack = self.mod.add_stack(self.window, Gtk.PositionType.RIGHT)
        self._settle()
        return self.window.main_stack, stack

    def _widths(self):
        return [s.get_allocated_width() for s in self._stacks()]

    def test_each_stack_has_width_controls(self):
        editor = self._stack_editor()
        editor.add_right.clicked()
        for view in editor.views:
            mode, value, _buttons = view.width.get_children()
            assert mode.get_active_id() == "proportional"
            assert value.get_text() == "100%"

    def test_proportional_weights_share_the_spare_width(self):
        main, side = self._two_stacks()
        row = self.window.stack_row
        before = side.get_allocated_width()
        row.sizing(side).set_weight(25)
        self._settle()
        assert side.get_allocated_width() < before
        assert sum(self._widths()) == row.get_allocated_width()

    def test_fixed_width_has_a_handle_and_locked_has_none(self):
        main, side = self._two_stacks()
        row = self.window.stack_row
        sizing = row.sizing(side)
        sizing.set_mode("fixed")
        sizing.set_size_spec("200px")
        self._settle()
        assert side.get_allocated_width() == 200
        grip = row._grips[0]
        assert grip.get_visible()
        assert grip.stack is side

        # The stack is on the right, so dragging left makes it wider
        assert row._on_grip_press(grip, SimpleNamespace(button=1, x_root=500))
        assert row._on_grip_motion(grip, SimpleNamespace(x_root=450))
        self._settle()
        assert side.get_allocated_width() == 250
        assert not self.mod.layout_config.get("stack-stack1", "size", "") == "250px"
        assert row._on_grip_release(grip, SimpleNamespace(button=1))
        assert self.mod.layout_config.get("stack-stack1", "size") == "250px"

        sizing.set_mode("locked")
        self._settle()
        assert not grip.get_visible()
        assert side.get_allocated_width() == 250

    def test_window_fits_the_width_without_a_proportional_stack(self):
        main, side = self._two_stacks()
        row = self.window.stack_row
        for stack, width in [(main, 600), (side, 200)]:
            row.sizing(stack).set_mode("fixed")
            row.sizing(stack).set_size_spec(f"{width}px")
        self._settle()
        assert self._widths() == [600, 200]
        assert abs(self.window.get_allocated_width() - row._required_width()) <= 2

    def test_width_settings_are_saved_and_forgotten_with_the_stack(self):
        path = os.path.join(mkdtemp(), "layout")
        self.mod.init_layout(path)
        _main, side = self._two_stacks()
        self.window.stack_row.sizing(side).set_mode("locked")
        self.window.stack_row.sizing(side).set_size_spec("180px")
        self.mod.save_layout()
        self.window.destroy()
        self.mod.init_layout(path)
        self.window = app.window = QuodLibetWindow(
            self.library, self.player, headless=True
        )
        side = self._stacks()[1]
        sizing = self.window.stack_row.sizing(side)
        assert (sizing.get_mode(), sizing.get_size_spec()) == ("locked", "180px")
        self.mod.remove_stack(self.window, side)
        stack = self.mod.add_stack(self.window, Gtk.PositionType.RIGHT)
        assert self.window.stack_row.sizing(stack).get_mode() == "proportional"

    # --- the Panel Editor

    def _edit(self, row=1):
        """The Layout window, switched to the Panel Editor of a row"""
        window = LayoutWindow(self.window)
        self.addCleanup(window.destroy)
        self._cell(window.layout_editor.main_view._table, row, 4).clicked()
        return window, window.panel_editor

    def test_edit_button_switches_the_view(self):
        window, editor = self._edit()
        assert editor.name_entry.get_text() == "Playback"
        assert not editor.save_button.get_sensitive()
        assert not editor.revert_button.get_sensitive()
        editor.back_button.clicked()
        assert window.panel_editor is None

    def test_rename_in_the_panel_editor(self):
        window, editor = self._edit()
        editor.name_entry.set_text("  Now playing ")
        assert editor.is_dirty()
        editor.save_button.clicked()
        assert not editor.is_dirty()
        editor.back_button.clicked()
        assert self._row_titles(window.layout_editor.main_view._table)[1] == (
            "Now playing"
        )

    def test_revert_restores_every_setting(self):
        _window, editor = self._edit()
        slot = self._entries()[0].slot
        before = (slot.get_mode(), slot.get_size_spec(), slot.get_weight())
        assert before[1] is None
        editor.name_entry.set_text("Other")
        editor.border_check.set_active(True)
        mode, value, _buttons = editor.sizing.get_children()
        value.set_text("90px")
        value.emit("activate")
        mode.set_active_id("locked")
        editor.revert_button.clicked()
        assert not editor.is_dirty()
        assert (slot.get_mode(), slot.get_size_spec(), slot.get_weight()) == before
        assert not self.mod.layout_config.has_option("playback", "size")
        assert not self.mod.has_border(self._entries()[0])
        assert editor.name_entry.get_text() == "Playback"

    def test_border_color_and_style(self):
        _window, editor = self._edit()
        entry = self._entries()[0]
        default = self.mod.get_border_color(entry)
        assert not editor.color_button.get_sensitive()
        assert not editor.style_combo.get_sensitive()
        editor.border_check.set_active(True)
        assert editor.color_button.get_sensitive()
        editor.save()

        color = Gdk.RGBA()
        color.parse("#102030")
        editor.color_button.set_rgba(color)
        editor.color_button.emit("color-set")
        editor.style_combo.set_active_id("dashed")
        assert editor.is_dirty()
        assert self.mod.get_border_color(entry) == "#102030"
        assert self.mod.get_border_style(entry) == "dashed"

        editor.revert()
        assert not editor.is_dirty()
        assert self.mod.get_border_color(entry) == default
        assert self.mod.get_border_style(entry) == "solid"
        assert not self.mod.layout_config.has_option("playback", "border_color")
        assert not self.mod.layout_config.has_option("playback", "border_style")

    def test_border_look_is_restored(self):
        path = os.path.join(mkdtemp(), "layout")
        self.mod.init_layout(path)
        entry = self._entries()[0]
        self.mod.set_border_color(entry, "#102030")
        self.mod.set_border_style(entry, "double")
        self.mod.set_border(entry, True)
        self.mod.save_layout()
        self.window.destroy()
        self.mod.init_layout(path)
        self.window = app.window = QuodLibetWindow(
            self.library, self.player, headless=True
        )
        entry = self._entries()[0]
        assert self.mod.has_border(entry)
        assert self.mod.get_border_color(entry) == "#102030"
        assert self.mod.get_border_style(entry) == "double"

    def test_bad_border_settings_fall_back_to_the_default(self):
        entry = self._entries()[0]
        default = self.mod.get_border_color(entry)
        self.mod.layout_config.set("playback", "border_color", "nope; }")
        self.mod.layout_config.set("playback", "border_style", "wavy")
        self.mod.set_border(entry, True)
        assert self.mod.get_border_color(entry) == default
        assert self.mod.get_border_style(entry) == "solid"

    def test_back_asks_about_unsaved_changes(self):
        prompt = paneleditor.UnsavedChangesPrompt
        for response, stays, border in [
            (Gtk.ResponseType.CANCEL, True, True),
            (prompt.RESPONSE_DISCARD, False, False),
            (prompt.RESPONSE_SAVE, False, True),
        ]:
            window, editor = self._edit()
            editor.border_check.set_active(True)
            with mock.patch.object(editor, "_ask_unsaved", return_value=response):
                editor.back_button.clicked()
            assert (window.panel_editor is not None) == stays
            assert self.mod.has_border(self._entries()[0]) == border
            window.destroy()

    def test_closing_the_window_asks_about_unsaved_changes(self):
        window, editor = self._edit()
        editor.border_check.set_active(True)
        cancel = Gtk.ResponseType.CANCEL
        with mock.patch.object(editor, "_ask_unsaved", return_value=cancel):
            window.close()
            run_gtk_loop()
        assert LayoutWindow.is_not_unique()

    def test_quitting_drops_unsaved_changes(self):
        _window, editor = self._edit()
        editor.border_check.set_active(True)
        self.window.destroy()
        assert not self.mod.layout_config.getboolean("playback", "border")

    def test_typed_value_can_be_saved_directly(self):
        _window, editor = self._edit()
        _mode, value, _buttons = editor.sizing.get_children()
        value.set_text("90px")
        assert editor.save_button.get_sensitive()
        editor.save_button.clicked()
        assert self._entries()[0].slot.get_size_spec() == "90px"
        value.set_text("12vw")
        assert not editor.save()
        assert editor.is_dirty()
        editor.revert()

    def test_leaving_an_unchanged_value_does_not_set_it(self):
        _window, editor = self._edit()
        _mode, value, _buttons = editor.sizing.get_children()
        value.emit("focus-out-event", Gdk.Event.new(Gdk.EventType.FOCUS_CHANGE))
        assert self._entries()[0].slot.get_size_spec() is None
        assert not editor.is_dirty()

    def test_panel_editor_closes_if_its_panel_is_removed(self):
        self.mod.add_plugin_panel(self.window, "fake", "Fake", Gtk.Label())
        window, editor = self._edit(row=6)
        editor.border_check.set_active(True)
        self.mod.remove_plugin_panel(self.window, "fake")
        assert window.panel_editor is None
        assert not self.mod.layout_config.getboolean("plugin-fake", "border")

    def test_hidden_panels_are_greyed_out(self):
        self.mod.set_shown(self._entry("PlaybackPanel"), False)
        editor = PanelStackEditor(self.window).main_view

        def bright(row):
            return [
                self._cell(editor._table, row, column).get_opacity() > 0.9
                for column in range(7)
            ]

        greyed = [True, False, True, False, True, False, False]
        assert bright(1) == greyed
        assert all(bright(3))

        self._cell(editor._table, 1, 2).set_active(True)
        assert all(bright(1))
        self._cell(editor._table, 3, 2).set_active(False)
        assert bright(3) == greyed
        editor.destroy()

    def test_greying_follows_the_queue(self):
        editor = PanelStackEditor(self.window).main_view
        title = self._cell(editor._table, 4, 3)
        assert title.get_opacity() < 0.9  # the queue is off by default
        self.window.queue_slot.set_panel_visible(True)
        run_gtk_loop()
        assert title.get_opacity() > 0.9
        editor.destroy()

    def test_drop_rebuilds_the_table(self):
        editor = PanelStackEditor(self.window).main_view
        assert not editor.get_ancestor(PanelStackEditor)._restore.get_sensitive()
        # below the third row
        assert self._drop(editor, "playback", 3)
        titles = self._row_titles(editor._table)
        assert [titles[row] for row in range(1, 6)] == [
            "Sidebar",
            "Browser",
            "Playback",
            "Queue",
            "Utility",
        ]
        assert editor.get_ancestor(PanelStackEditor)._restore.get_sensitive()
        editor.destroy()

    def test_drop_upwards_and_at_the_ends(self):
        editor = PanelStackEditor(self.window).main_view
        assert self._drop(editor, "utility", 0)
        assert self._titles()[0] == "UtilityPanel"
        assert self._drop(editor, "utility", 5)
        assert self._titles()[-1] == "UtilityPanel"
        editor.destroy()

    def test_drop_that_changes_nothing(self):
        editor = PanelStackEditor(self.window).main_view
        # the gaps right above and below a row are where it already is
        assert not self._drop(editor, "sidebar", 1)
        assert not self._drop(editor, "sidebar", 2)
        assert not self._drop(editor, "no such panel", 0)
        assert not self.mod.has_moved(self.window)
        editor.destroy()

    def test_restore_button(self):
        editor = PanelStackEditor(self.window).main_view
        before = self.window.main_stack.get_children()
        self._drop(editor, "playback", 2)
        editor.get_ancestor(PanelStackEditor)._restore.clicked()
        assert self.window.main_stack.get_children() == before
        assert not editor.get_ancestor(PanelStackEditor)._restore.get_sensitive()
        editor.destroy()


class TPanelLayoutHelpers(TestCase):
    def setUp(self):
        self.mod = layouteditor

    def test_box_children_are_in_screen_order(self):
        """`find_entries()` relies on this, also with a mix of pack_*()"""
        win = Gtk.Window()
        box = Gtk.VBox()
        win.add(box)
        labels = [Gtk.Label(label=x) for x in "abcd"]
        box.pack_start(labels[0], False, True, 0)
        box.pack_end(labels[1], False, True, 0)
        box.pack_start(labels[2], False, True, 0)
        box.pack_end(labels[3], False, True, 0)
        win.show_all()
        run_gtk_loop()
        ys = [w.get_allocation().y for w in box.get_children()]
        assert ys == sorted(ys)
        win.destroy()

    def test_is_panel(self):
        assert not self.mod.is_panel(Gtk.Label())
