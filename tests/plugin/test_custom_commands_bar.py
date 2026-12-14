# Copyright 2026 Quod Libet fork contributors
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 2 of the License, or
# (at your option) any later version.

import json
import os
import tempfile
from unittest import mock

from gi.repository import Gdk, Gtk

from quodlibet import app, config
from quodlibet.formats import AudioFile
from quodlibet.util.json_data import JSONObjectDict
from tests import destroy_fake_app, init_fake_app, run_gtk_loop
from tests.plugin import PluginTestCase


class TCustomCommandsBar(PluginTestCase):
    def setUp(self):
        self.mod = self.modules["CustomCommandsBar"]
        self.Command = self.mod._custom_commands().Command
        self.plugin_cls = self.plugins["CustomCommandsBar"].cls
        config.init()
        init_fake_app()
        self._patchers = []
        self.tmp = tempfile.TemporaryDirectory()
        self.settings_file = os.path.join(self.tmp.name, "settings.json")

    def tearDown(self):
        # Before the fake app goes away, or it would tear down the mocks
        for patcher in self._patchers:
            patcher.stop()
        destroy_fake_app()
        config.quit()
        self.tmp.cleanup()

    def _commands(self, *names):
        return JSONObjectDict.from_list([self.Command(n, "echo") for n in names])

    def test_layout_defaults_to_one_button_per_command(self):
        layout = self.mod.plan_layout(self._commands("A", "B"), {})
        assert layout == [self.mod.BarButton("A", "A"), self.mod.BarButton("B", "B")]

    def test_layout_label_is_separate_from_name(self):
        settings = {"A long descriptive name": {"label": " Go "}}
        layout = self.mod.plan_layout(
            self._commands("A long descriptive name"), settings
        )
        assert layout == [self.mod.BarButton("A long descriptive name", "Go")]

    def test_layout_blank_label_falls_back_to_name(self):
        layout = self.mod.plan_layout(self._commands("A"), {"A": {"label": "  "}})
        assert layout[0].label == "A"

    def test_layout_hidden_commands_are_skipped(self):
        layout = self.mod.plan_layout(self._commands("A", "B"), {"A": {"show": False}})
        assert [b.command for b in layout] == ["B"]

    def test_layout_playlist_only_commands_are_skipped(self):
        commands = JSONObjectDict.from_list(
            [self.Command("P", "echo", pattern="<~playlistname>")]
        )
        assert self.mod.plan_layout(commands, {}) == []

    def test_layout_folders_group_in_order_of_first_appearance(self):
        settings = {
            "A": {"folder": "Burn"},
            "C": {"folder": "Burn"},
            "D": {"folder": " Other "},
        }
        layout = self.mod.plan_layout(self._commands("A", "B", "C", "D"), settings)
        assert len(layout) == 3
        assert layout[0].name == "Burn"
        assert [b.command for b in layout[0].buttons] == ["A", "C"]
        assert layout[1] == self.mod.BarButton("B", "B")
        assert layout[2].name == "Other"

    def test_folder_with_only_hidden_commands_is_not_shown(self):
        settings = {"A": {"folder": "F", "show": False}}
        assert self.mod.plan_layout(self._commands("A"), settings) == []

    def test_settings_roundtrip(self):
        settings = {"A": {"label": "x", "folder": "y", "show": False}}
        self.mod.save_settings(settings, self.settings_file)
        assert self.mod.load_settings(self.settings_file) == settings

    def test_settings_save_creates_missing_directory(self):
        path = os.path.join(self.tmp.name, "nested", "dir", "s.json")
        self.mod.save_settings({"A": {}}, path)
        assert os.path.exists(path)

    def test_settings_missing_or_broken_file_gives_empty(self):
        assert self.mod.load_settings(self.settings_file) == {}
        with open(self.settings_file, "w", encoding="utf-8") as f:
            f.write("{not json")
        assert self.mod.load_settings(self.settings_file) == {}
        with open(self.settings_file, "w", encoding="utf-8") as f:
            json.dump({"A": "not a dict", "B": {"label": "ok"}}, f)
        assert self.mod.load_settings(self.settings_file) == {"B": {"label": "ok"}}

    def test_load_commands_falls_back_to_defaults(self):
        commands = self.mod.load_commands()
        assert commands
        assert "Compress files" in commands

    def test_bar_buttons_and_callback(self):
        called = []
        bar = self.mod.CommandsBar(called.append)
        layout = [
            self.mod.BarButton("A", "Short"),
            self.mod.BarFolder("F", [self.mod.BarButton("B", "B")]),
        ]
        bar.rebuild(layout)
        assert len(bar.buttons) == 2
        assert bar.buttons[0].get_label() == "Short"
        assert bar.buttons[0].get_tooltip_text() == "A"
        assert bar.buttons[1].get_tooltip_text() is None
        # Disabled until there is a selection
        assert not any(b.get_sensitive() for b in bar.buttons)
        bar.set_buttons_sensitive(True)
        assert all(b.get_sensitive() for b in bar.buttons)
        bar.buttons[0].clicked()
        bar.buttons[1].clicked()
        assert called == ["A", "B"]
        bar.destroy()

    def test_bar_rebuild_keeps_buttons_sensitivity_and_folder_state(self):
        bar = self.mod.CommandsBar(lambda name: None)
        layout = [self.mod.BarFolder("F", [self.mod.BarButton("B", "B")])]
        bar.rebuild(layout)
        bar.set_buttons_sensitive(True)
        bar.wrap.get_children()[0].set_expanded(True)
        bar.rebuild(layout)
        assert bar.wrap.get_children()[0].get_expanded()
        assert bar.buttons[0].get_sensitive()
        bar.destroy()

    def test_bar_empty_layout_shows_hint(self):
        bar = self.mod.CommandsBar(lambda name: None)
        bar.rebuild([])
        assert bar.buttons == []
        assert len(bar.wrap.get_children()) == 1
        bar.destroy()

    def test_prefs_widget_saves_and_notifies(self):
        changes = []
        widget = self.mod.PrefsWidget(
            lambda: changes.append(1), filename=self.settings_file
        )
        widget._set("Compress files", "label", "Zip")
        widget._set("Compress files", "folder", "Files")
        assert len(changes) == 2
        saved = self.mod.load_settings(self.settings_file)
        assert saved["Compress files"] == {"label": "Zip", "folder": "Files"}
        # A fresh widget picks the saved values up
        again = self.mod.PrefsWidget(lambda: None, filename=self.settings_file)
        assert again._settings == saved
        widget.destroy()
        again.destroy()

    def test_prefs_widget_save_failure_does_not_notify(self):
        changes = []
        widget = self.mod.PrefsWidget(
            lambda: changes.append(1), filename=self.settings_file
        )
        with mock.patch.object(self.mod, "save_settings", side_effect=OSError("no")):
            widget._set("Compress files", "label", "Zip")
        assert changes == []
        widget.destroy()

    def test_sidebar_buttons_follow_playback(self):
        plugin = self.plugin_cls()
        with mock.patch.object(self.mod, "load_settings", return_value={}):
            bar = plugin.create_panel()
        try:
            assert bar.buttons
            assert not any(b.get_sensitive() for b in bar.buttons)

            song = AudioFile({"~filename": "/dev/null", "title": "t"})
            app.player.emit("song-started", song)
            assert all(b.get_sensitive() for b in bar.buttons)
            app.player.emit("song-ended", song, False)
            assert not any(b.get_sensitive() for b in bar.buttons)
        finally:
            plugin.disabled()
            bar.destroy()
        # Nothing left connected to the player, and no stale instance
        assert plugin._player_sigs == ()
        assert self.plugin_cls._current is None
        app.player.emit("song-started", song)

    def test_refresh_current_rebuilds_enabled_bar(self):
        plugin = self.plugin_cls()
        with mock.patch.object(self.mod, "load_settings", return_value={}):
            bar = plugin.create_panel()
        try:
            count = len(bar.buttons)
            hidden = {"Compress files": {"show": False}}
            with mock.patch.object(self.mod, "load_settings", return_value=hidden):
                self.plugin_cls.refresh_current()
            assert len(bar.buttons) == count - 1
        finally:
            plugin.disabled()
            bar.destroy()

    def _plugin_with_command(self, command, songs):
        plugin = self.plugin_cls()
        plugin._commands = {command.name: command}
        window = mock.Mock()
        player = mock.Mock(song=songs[0] if songs else None)
        for name, value in (("window", window), ("player", player)):
            patcher = mock.patch.object(app, name, value)
            patcher.start()
            self._patchers.append(patcher)
        return plugin, window

    def test_run_command_runs_on_the_playing_song(self):
        command = mock.Mock(warn_threshold=50)
        command.name = "X"
        songs = [AudioFile({"~filename": "/dev/null"})]
        plugin, window = self._plugin_with_command(command, songs)
        with mock.patch.object(app, "window", window):
            plugin._run_command("X")
        command.run.assert_called_once_with(songs)

    def test_run_command_with_nothing_playing_does_nothing(self):
        command = mock.Mock(warn_threshold=50)
        command.name = "X"
        plugin, window = self._plugin_with_command(command, [])
        with mock.patch.object(app, "window", window):
            plugin._run_command("X")
        command.run.assert_not_called()

    def test_run_command_unknown_name_does_nothing(self):
        plugin = self.plugin_cls()
        plugin._commands = {}
        plugin._run_command("nope")

    def test_run_command_ignores_the_selection(self):
        command = mock.Mock(warn_threshold=50)
        command.name = "X"
        playing = [AudioFile({"~filename": "/dev/null/playing"})]
        plugin, window = self._plugin_with_command(command, playing)
        selected = [AudioFile({"~filename": "/dev/null/selected"})]
        window.songlist.get_selected_songs.return_value = selected
        plugin._run_command("X")
        command.run.assert_called_once_with(playing)

    def test_run_command_failure_shows_error(self):
        command = mock.Mock(warn_threshold=50)
        command.name = "X"
        command.run.side_effect = RuntimeError("boom")
        songs = [AudioFile({"~filename": "/dev/null"})]
        plugin, window = self._plugin_with_command(command, songs)
        with mock.patch.object(app, "window", window):
            with mock.patch.object(self.mod, "ErrorMessage") as error:
                plugin._run_command("X")
        error.assert_called_once()
        assert "boom" in error.call_args[0][2]
        error.return_value.run.assert_called_once()


def entry(mod, kind, width=0, height=0, **kwargs):
    return mod.Entry(kind, width, height, **kwargs)


class TLayoutRows(PluginTestCase):
    """The pure part of the row layout: no widgets involved"""

    def setUp(self):
        self.mod = self.modules["CustomCommandsBar"]

    def _layout(self, entries, avail=100, align="left", stretch=True):
        return self.mod.layout_rows(
            entries, avail, spacing=4, row_spacing=4, align=align, stretch=stretch
        )

    def _buttons(self, *widths, height=20):
        return [entry(self.mod, "button", w, height) for w in widths]

    def test_empty(self):
        placed, height = self._layout([])
        assert placed == {}
        assert height == 0

    def test_buttons_share_a_row_when_they_fit(self):
        placed, height = self._layout(self._buttons(30, 30, 30))
        assert [(placed[i].x, placed[i].y) for i in range(3)] == [
            (0, 0),
            (34, 0),
            (68, 0),
        ]
        assert height == 20

    def test_wraps_when_the_row_is_full(self):
        placed, height = self._layout(self._buttons(40, 40, 40), avail=90)
        assert (placed[1].x, placed[1].y) == (44, 0)
        assert (placed[2].x, placed[2].y) == (0, 24)
        assert height == 44

    def test_button_wider_than_the_row_is_clamped(self):
        placed, _ = self._layout(self._buttons(500), avail=100)
        assert placed[0].width == 100

    def test_row_break_starts_a_new_row(self):
        entries = [*self._buttons(20, 20), entry(self.mod, "break"), *self._buttons(20)]
        placed, height = self._layout(entries)
        assert placed[3].y == 24
        assert 2 not in placed  # breaks aren't placed
        assert height == 44

    def test_leading_trailing_and_repeated_breaks_make_no_empty_rows(self):
        brk = entry(self.mod, "break")
        entries = [brk, *self._buttons(20), brk, brk, *self._buttons(20), brk]
        _, height = self._layout(entries)
        assert height == 44

    def test_vertical_divider_sits_between_buttons(self):
        entries = [
            entry(self.mod, "button", 30, 20),
            entry(self.mod, "vline", 1),
            entry(self.mod, "button", 30, 20),
        ]
        placed, _ = self._layout(entries)
        assert placed[1].visible
        assert (placed[1].x, placed[1].width) == (34, 1)
        assert placed[1].height == 20  # as tall as the row
        assert placed[2].x == 39

    def test_vertical_dividers_at_row_edges_are_hidden(self):
        entries = [
            entry(self.mod, "vline", 1),
            *self._buttons(30),
            entry(self.mod, "vline", 1),
            entry(self.mod, "break"),
            *self._buttons(30),
            entry(self.mod, "vline", 1),
        ]
        placed, _ = self._layout(entries)
        assert not placed[0].visible
        assert not placed[2].visible
        assert not placed[5].visible
        assert placed[1].x == 0

    def test_vertical_divider_that_ends_up_last_after_wrapping_is_hidden(self):
        entries = [
            *self._buttons(40, 40),
            entry(self.mod, "vline", 1),
            *self._buttons(40),
        ]
        placed, _ = self._layout(entries, avail=85)
        assert not placed[2].visible
        assert placed[3].y == 24

    def test_repeated_vertical_dividers_collapse(self):
        entries = [
            *self._buttons(20),
            entry(self.mod, "vline", 1),
            entry(self.mod, "vline", 1),
            *self._buttons(20),
        ]
        placed, _ = self._layout(entries)
        assert placed[1].visible
        assert not placed[2].visible

    def test_block_takes_a_row_of_its_own(self):
        block = entry(self.mod, "block", 10, 0, height_for_width=lambda w: w // 5)
        placed, height = self._layout([*self._buttons(20), block, *self._buttons(20)])
        assert (placed[1].x, placed[1].y, placed[1].width) == (0, 24, 100)
        assert placed[1].height == 20
        assert placed[2].y == 24 + 20 + 4
        assert height == 24 + 20 + 4 + 20

    def test_alignment_left_right_center(self):
        # 30 + 4 + 30 = 64 used of 100
        for align, first_x in (("left", 0), ("right", 36), ("center", 18)):
            placed, _ = self._layout(self._buttons(30, 30), align=align)
            assert placed[0].x == first_x, align
            assert placed[1].x == first_x + 34, align
            assert placed[0].width == 30, align

    def test_alignment_does_not_move_blocks(self):
        block = entry(self.mod, "block", 10, 10)
        placed, _ = self._layout([block], align="right")
        assert (placed[0].x, placed[0].width) == (0, 100)

    def test_alignment_applies_to_each_row_separately(self):
        entries = [*self._buttons(30, 30, 30), *self._buttons(10)]
        placed, _ = self._layout(entries, align="right", avail=100)
        # first row: 3 buttons, 98 wide. second row: one 10px button
        assert placed[0].x == 2
        assert placed[3].x == 90

    def test_justify_stretches_buttons_to_fill_the_row(self):
        placed, _ = self._layout(self._buttons(30, 30), align="justify")
        assert (placed[0].x, placed[0].width) == (0, 48)
        assert (placed[1].x, placed[1].width) == (52, 48)

    def test_justify_hands_out_the_remainder_one_pixel_at_a_time(self):
        placed, _ = self._layout(self._buttons(30, 30), align="justify", avail=101)
        assert [placed[0].width, placed[1].width] == [49, 48]
        assert placed[1].x + placed[1].width == 101

    def test_justify_lets_a_lone_button_fill_the_row(self):
        placed, _ = self._layout(self._buttons(30), align="justify")
        assert placed[0].width == 100

    def test_justify_only_stretches_buttons_not_dividers(self):
        entries = [
            entry(self.mod, "button", 30, 20),
            entry(self.mod, "vline", 1),
            entry(self.mod, "button", 30, 20),
        ]
        placed, _ = self._layout(entries, align="justify")
        assert placed[1].width == 1
        assert placed[0].width + placed[2].width + 1 + 8 == 100

    def test_justify_without_stretch_spreads_the_gaps(self):
        placed, _ = self._layout(
            self._buttons(30, 30, 30), align="justify", stretch=False
        )
        assert [placed[i].width for i in range(3)] == [30, 30, 30]
        assert placed[0].x == 0
        assert placed[2].x + placed[2].width == 100
        assert placed[1].x - (placed[0].x + 30) == placed[2].x - (placed[1].x + 30)

    def test_justify_without_stretch_keeps_a_lone_button_left(self):
        placed, _ = self._layout(self._buttons(30), align="justify", stretch=False)
        assert (placed[0].x, placed[0].width) == (0, 30)

    def test_row_height_is_the_tallest_and_others_are_centered(self):
        entries = [entry(self.mod, "button", 20, 30), entry(self.mod, "button", 20, 20)]
        placed, height = self._layout(entries)
        assert height == 30
        assert placed[0].y == 0
        assert placed[1].y == 5


class TSizes(PluginTestCase):
    def setUp(self):
        self.mod = self.modules["CustomCommandsBar"]
        self.spec = self.mod.SizeSpec

    def test_parse_plain_numbers_use_the_default_unit(self):
        assert self.mod.parse_size("32", "px") == self.spec(True, 32, "px")
        assert self.mod.parse_size("2.5", "em") == self.spec(True, 2.5, "em")
        assert self.mod.parse_size(" 2,5 ") == self.spec(True, 2.5, "em")

    def test_parse_own_unit_overrides_the_default(self):
        assert self.mod.parse_size("40px", "em") == self.spec(True, 40, "px")
        assert self.mod.parse_size("2.5 EM", "px") == self.spec(True, 2.5, "em")

    def test_parse_relative(self):
        for text in ("x2", "*2", "X2", "\u00d72", " x 2 "):
            assert self.mod.parse_size(text) == self.spec(True, 2, "em", True), text
        assert self.mod.parse_size("x1.5").value == 1.5

    def test_parse_rejects_nonsense(self):
        for text in (
            "",
            None,
            "abc",
            "0",
            "-3",
            "x",
            "x0",
            "x2px",
            "2 3",
            "1e3",
            "4pt",
        ):
            assert self.mod.parse_size(text) is None, text

    def test_resolve_auto_keeps_the_natural_size(self):
        auto = self.mod.AUTO
        assert self.mod.resolve_size((70, 25), (10, 20), auto, auto, 16) == (70, 25)

    def test_resolve_manual_sizes_are_exact(self):
        width, height = self.spec(True, 5, "em"), self.spec(True, 30, "px")
        assert self.mod.resolve_size((70, 25), (0, 20), width, height, 16) == (80, 30)

    def test_resolve_each_dimension_is_independent(self):
        width = self.spec(True, 50, "px")
        auto = self.mod.AUTO
        assert self.mod.resolve_size((70, 25), (0, 20), width, auto, 16) == (50, 25)
        assert self.mod.resolve_size((70, 25), (0, 20), auto, width, 16) == (70, 50)

    def test_resolve_width_relative_to_height(self):
        width, height = self.spec(True, 2, "em", True), self.spec(True, 32, "px")
        assert self.mod.resolve_size((70, 25), (0, 20), width, height, 16) == (64, 32)

    def test_resolve_height_relative_to_width(self):
        width, height = self.spec(True, 100, "px"), self.spec(True, 0.5, "em", True)
        assert self.mod.resolve_size((70, 25), (0, 20), width, height, 16) == (100, 50)

    def test_resolve_relative_to_an_automatic_dimension(self):
        width = self.spec(True, 2, "em", True)
        assert self.mod.resolve_size((70, 25), (0, 20), width, self.mod.AUTO, 16) == (
            50,
            25,
        )

    def test_resolve_height_cannot_go_below_the_minimum(self):
        width, height = self.spec(True, 3, "em", True), self.spec(True, 5, "px")
        # height is raised to 20, and the relative width follows that
        assert self.mod.resolve_size((70, 25), (0, 20), width, height, 16) == (60, 20)

    def test_resolve_never_gives_zero(self):
        tiny = self.spec(True, 0.001, "px")
        assert self.mod.resolve_size((70, 25), (0, 0), tiny, tiny, 16) == (1, 1)


class TOptions(PluginTestCase):
    def setUp(self):
        self.mod = self.modules["CustomCommandsBar"]
        self.plugin_cls = self.plugins["CustomCommandsBar"].cls
        config.init()

    def tearDown(self):
        config.quit()

    def test_defaults(self):
        options = self.mod.BarOptions.load(self.plugin_cls)
        assert options == self.mod.BarOptions()
        assert options.specs() == (self.mod.AUTO, self.mod.AUTO)
        assert options.problems() == {}

    def test_load_saved_values(self):
        for name, value in [
            ("align", "justify"),
            ("width_manual", "true"),
            ("width_text", "x2"),
            ("height_manual", "true"),
            ("height_text", "30px"),
            ("unit", "px"),
        ]:
            self.plugin_cls.config_set(name, value)
        options = self.mod.BarOptions.load(self.plugin_cls)
        assert options.align == "justify"
        width, height = options.specs()
        assert width == self.mod.SizeSpec(True, 2, "px", relative=True)
        assert height == self.mod.SizeSpec(True, 30, "px")

    def test_load_ignores_unknown_choices(self):
        self.plugin_cls.config_set("align", "diagonal")
        self.plugin_cls.config_set("unit", "furlong")
        options = self.mod.BarOptions.load(self.plugin_cls)
        assert (options.align, options.unit) == ("left", "em")

    def test_text_is_ignored_unless_manual(self):
        options = self.mod.BarOptions(width_text="garbage", height_text="x2")
        assert options.specs() == (self.mod.AUTO, self.mod.AUTO)
        assert options.problems() == {}

    def test_invalid_manual_text_counts_as_auto_and_is_reported(self):
        options = self.mod.BarOptions(width_manual=True, width_text="wide")
        assert options.specs() == (self.mod.AUTO, self.mod.AUTO)
        assert list(options.problems()) == ["width"]

    def test_both_relative_is_reported_and_ignored(self):
        options = self.mod.BarOptions(
            width_manual=True, width_text="x2", height_manual=True, height_text="*3"
        )
        assert options.specs() == (self.mod.AUTO, self.mod.AUTO)
        assert sorted(options.problems()) == ["height", "width"]

    def test_one_relative_is_fine(self):
        options = self.mod.BarOptions(
            width_manual=True, width_text="x2", height_manual=True, height_text="32"
        )
        assert options.problems() == {}
        width, height = options.specs()
        assert width.relative and not height.relative


class TLayoutPlan(PluginTestCase):
    def setUp(self):
        self.mod = self.modules["CustomCommandsBar"]
        self.Command = self.mod._custom_commands().Command

    def _commands(self, *names):
        return JSONObjectDict.from_list([self.Command(n, "echo") for n in names])

    def test_after_adds_separators(self):
        settings = {
            "A": {"after": "break"},
            "B": {"after": "vline"},
            "C": {"after": "hline"},
        }
        layout = self.mod.plan_layout(self._commands("A", "B", "C", "D"), settings)
        kinds = [
            type(i).__name__ + (":" + i.kind if hasattr(i, "kind") else "")
            for i in layout
        ]
        assert kinds == [
            "BarButton",
            "BarSeparator:break",
            "BarButton",
            "BarSeparator:vline",
            "BarButton",
            "BarSeparator:hline",
            "BarButton",
        ]

    def test_after_inside_a_folder_stays_in_the_folder(self):
        settings = {"A": {"folder": "F", "after": "break"}}
        layout = self.mod.plan_layout(self._commands("A", "B"), settings)
        assert len(layout) == 2  # the folder, and B
        folder = layout[0]
        assert [type(i).__name__ for i in folder.items] == ["BarButton", "BarSeparator"]
        assert [b.command for b in folder.buttons] == ["A"]

    def test_unknown_or_none_after_is_ignored(self):
        settings = {"A": {"after": "none"}, "B": {"after": "sparkles"}}
        layout = self.mod.plan_layout(self._commands("A", "B"), settings)
        assert all(isinstance(i, self.mod.BarButton) for i in layout)

    def test_hidden_commands_leave_no_separator(self):
        settings = {"A": {"show": False, "after": "hline"}}
        assert self.mod.plan_layout(self._commands("A"), settings) == []


class TWrapBox(PluginTestCase):
    """The container, with real widgets"""

    def setUp(self):
        self.mod = self.modules["CustomCommandsBar"]
        config.init()
        init_fake_app()

    def tearDown(self):
        destroy_fake_app()
        config.quit()

    def _allocate(self, wrap, width):
        height = wrap.get_preferred_height_for_width(width)[1]
        rect = Gdk.Rectangle()
        rect.x, rect.y, rect.width, rect.height = 10, 20, width, height
        wrap.size_allocate(rect)
        return rect

    def _wrap(self, options=None, labels=("One", "Two", "Three", "Four")):
        wrap = self.mod.WrapBox(options)
        buttons = []
        for label in labels:
            button = Gtk.Button(label=label)
            wrap.add_item("button", button)
            buttons.append(button)
        wrap.show_all()
        return wrap, buttons

    def test_buttons_keep_their_own_width_and_share_rows(self):
        wrap, buttons = self._wrap()
        self._allocate(wrap, 600)
        sizes = [b.get_allocation() for b in buttons]
        assert len({s.y for s in sizes}) == 1  # one row
        natural = [b.get_preferred_width()[1] for b in buttons]
        assert [s.width for s in sizes] == natural
        assert len(set(natural)) > 1  # and they differ
        assert sizes[0].x == 10  # offsets include the container's position
        assert sizes[0].y == 20
        wrap.destroy()

    def test_narrow_container_wraps_and_is_taller(self):
        wrap, buttons = self._wrap()
        wide = wrap.get_preferred_height_for_width(600)[1]
        narrow = wrap.get_preferred_height_for_width(60)[1]
        assert narrow > wide
        self._allocate(wrap, 60)
        assert len({b.get_allocation().y for b in buttons}) == len(buttons)
        wrap.destroy()

    def test_preferred_width_is_the_widest_button(self):
        wrap, buttons = self._wrap()
        widest = max(b.get_preferred_width()[1] for b in buttons)
        minimum, natural = wrap.get_preferred_width()
        assert natural == widest
        assert minimum == 0
        wrap.destroy()

    def test_row_break_and_justify(self):
        options = self.mod.BarOptions(align="justify")
        wrap, buttons = self._wrap(options)
        wrap.add_item("break")
        late = Gtk.Button(label="Late")
        wrap.add_item("button", late)
        late.show()
        self._allocate(wrap, 600)
        assert late.get_allocation().y > buttons[0].get_allocation().y
        first_row = [b.get_allocation() for b in buttons]
        assert first_row[0].x == 10
        assert first_row[-1].x + first_row[-1].width == 10 + 600
        assert late.get_allocation().width == 600
        wrap.destroy()

    def test_manual_sizes_are_exact(self):
        options = self.mod.BarOptions(
            width_manual=True, width_text="90px", height_manual=True, height_text="x0.5"
        )
        # height is relative to the width: 90 * 0.5
        wrap, buttons = self._wrap(options)
        self._allocate(wrap, 600)
        for button in buttons:
            area = button.get_allocation()
            assert (area.width, area.height) == (90, 45)
        wrap.destroy()

    def test_manual_sizes_in_em_follow_the_font(self):
        options = self.mod.BarOptions(
            width_manual=True, width_text="6", height_manual=True, height_text="3"
        )
        wrap, buttons = self._wrap(options)
        self._allocate(wrap, 900)
        em = wrap._em_px()
        assert em > 4
        area = buttons[0].get_allocation()
        assert (area.width, area.height) == (round(6 * em), round(3 * em))
        wrap.destroy()

    def test_manual_width_can_be_narrower_than_the_text(self):
        wrap, buttons = self._wrap()
        wide = buttons[2]  # "Three"
        width = self.mod._chrome_width(wide) + 5  # the theme decides the frame
        assert width < wide.get_preferred_width()[1]
        wrap.set_options(
            self.mod.BarOptions(width_manual=True, width_text=f"{width}px")
        )
        self._allocate(wrap, 600)
        assert wide.get_allocation().width == width
        wrap.destroy()

    def test_manual_width_cannot_squash_the_button_frame(self):
        options = self.mod.BarOptions(width_manual=True, width_text="1px")
        wrap, buttons = self._wrap(options)
        self._allocate(wrap, 300)
        width = buttons[0].get_allocation().width
        assert 1 < width < 40
        wrap.destroy()

    def test_horizontal_divider_and_folder_take_whole_rows(self):
        wrap, buttons = self._wrap(labels=("A", "B"))
        line = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
        wrap.add_item("block", line)
        late = Gtk.Button(label="C")
        wrap.add_item("button", late)
        wrap.show_all()
        self._allocate(wrap, 300)
        assert line.get_allocation().width == 300
        assert line.get_allocation().y > buttons[0].get_allocation().y
        assert late.get_allocation().y > line.get_allocation().y
        wrap.destroy()

    def test_vertical_divider_is_hidden_at_the_end_of_a_row(self):
        wrap, buttons = self._wrap(labels=("A",))
        line = Gtk.Separator(orientation=Gtk.Orientation.VERTICAL)
        wrap.add_item("vline", line)
        wrap.show_all()
        self._allocate(wrap, 300)
        assert not line.get_child_visible()
        wrap.destroy()

    def test_remove_and_clear(self):
        wrap, buttons = self._wrap()
        wrap.remove(buttons[0])
        assert buttons[0].get_parent() is None
        assert len(wrap.get_children()) == 3
        wrap.clear()
        assert wrap.get_children() == []
        wrap.destroy()

    def test_changing_options_changes_the_layout(self):
        wrap, buttons = self._wrap()
        self._allocate(wrap, 600)
        before = buttons[0].get_allocation().width
        wrap.set_options(self.mod.BarOptions(width_manual=True, width_text="123px"))
        self._allocate(wrap, 600)
        assert buttons[0].get_allocation().width == 123 != before
        wrap.destroy()

    def test_draws_without_errors(self):
        window = Gtk.OffscreenWindow()
        options = self.mod.BarOptions(width_manual=True, width_text="30px")
        wrap, _buttons = self._wrap(options)
        window.add(wrap)
        window.set_size_request(300, 200)
        window.show_all()
        run_gtk_loop()
        assert window.get_pixbuf() is not None
        window.destroy()


class TBarAndPreferences(PluginTestCase):
    def setUp(self):
        self.mod = self.modules["CustomCommandsBar"]
        self.plugin_cls = self.plugins["CustomCommandsBar"].cls
        config.init()
        init_fake_app()
        self.tmp = tempfile.TemporaryDirectory()
        self.settings_file = os.path.join(self.tmp.name, "settings.json")

    def tearDown(self):
        destroy_fake_app()
        config.quit()
        self.tmp.cleanup()

    def test_bar_builds_separators_folders_and_options(self):
        bar = self.mod.CommandsBar(lambda name: None)
        layout = [
            self.mod.BarButton("A", "A"),
            self.mod.BarSeparator("break"),
            self.mod.BarSeparator("vline"),
            self.mod.BarSeparator("hline"),
            self.mod.BarFolder(
                "F", [self.mod.BarButton("B", "B"), self.mod.BarSeparator("break")]
            ),
        ]
        options = self.mod.BarOptions(width_manual=True, width_text="9")
        bar.rebuild(layout, options)
        assert len(bar.buttons) == 2
        # button, vline, hline and folder (a break has no widget)
        assert len(bar.wrap.get_children()) == 4
        # exact widths hide text, so the full name is offered as a tooltip
        assert bar.buttons[0].get_tooltip_text() == "A"
        bar.destroy()

    def test_bar_remembers_options_between_rebuilds(self):
        bar = self.mod.CommandsBar(lambda name: None)
        bar.rebuild([self.mod.BarButton("A", "A")], self.mod.BarOptions(align="right"))
        bar.rebuild([self.mod.BarButton("A", "A")])
        assert bar.wrap._options.align == "right"
        bar.destroy()

    def test_prefs_options_are_saved_and_applied(self):
        changes = []
        widget = self.mod.PrefsWidget(
            lambda: changes.append(1),
            filename=self.settings_file,
            plugin=self.plugin_cls,
        )
        widget._align_combo.set_active_id("justify")
        widget._unit_combo.set_active_id("px")
        widget._manual_buttons["width"].set_active(True)
        widget._size_entries["width"].set_text("120")
        widget._manual_buttons["height"].set_active(True)
        widget._size_entries["height"].set_text("x0.25")
        assert changes
        options = self.mod.BarOptions.load(self.plugin_cls)
        assert options.align == "justify"
        assert options.unit == "px"
        width, height = options.specs()
        assert width == self.mod.SizeSpec(True, 120, "px")
        assert height == self.mod.SizeSpec(True, 0.25, "px", relative=True)
        widget.destroy()

    def test_prefs_size_field_is_only_editable_when_manual(self):
        widget = self.mod.PrefsWidget(
            lambda: None, filename=self.settings_file, plugin=self.plugin_cls
        )
        entry = widget._size_entries["width"]
        manual = widget._manual_buttons["width"]
        assert not manual.get_active()
        assert not entry.get_sensitive()
        manual.set_active(True)
        assert entry.get_sensitive()
        widget.destroy()

    def test_prefs_flag_invalid_sizes(self):
        widget = self.mod.PrefsWidget(
            lambda: None, filename=self.settings_file, plugin=self.plugin_cls
        )
        position = Gtk.EntryIconPosition.SECONDARY
        entry = widget._size_entries["width"]
        widget._manual_buttons["width"].set_active(True)
        entry.set_text("wide")
        assert entry.get_icon_name(position) is not None
        assert entry.get_icon_tooltip_text(position)
        entry.set_text("12")
        assert entry.get_icon_name(position) is None
        widget.destroy()

    def test_prefs_after_choice_is_saved_per_command(self):
        widget = self.mod.PrefsWidget(
            lambda: None, filename=self.settings_file, plugin=self.plugin_cls
        )
        widget._set("Compress files", "after", "hline")
        saved = self.mod.load_settings(self.settings_file)
        assert saved["Compress files"]["after"] == "hline"
        widget.destroy()

    def test_plugin_preferences_builds_the_widget(self):
        widget = self.plugin_cls.PluginPreferences(None)
        assert isinstance(widget, self.mod.PrefsWidget)
        widget.destroy()

    def test_enabled_bar_follows_option_changes(self):
        plugin = self.plugin_cls()
        bar = plugin.create_panel()
        try:
            self.plugin_cls.config_set("align", "right")
            self.plugin_cls.refresh_current()
            assert bar.wrap._options.align == "right"
        finally:
            plugin.disabled()
            bar.destroy()
