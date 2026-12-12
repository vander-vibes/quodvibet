# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 2 of the License, or
# (at your option) any later version.

import os

from gi.repository import Gtk, GdkPixbuf, Gdk

from tests import TestCase, mkstemp, init_fake_app, destroy_fake_app
from quodlibet import config
from quodlibet.formats import AudioFile
from quodlibet.qltk.cover import (
    CoverImage,
    BigCenteredImage,
    ResizeImage,
    get_no_cover_pixbuf,
)


class TCoverImage(TestCase):
    def setUp(self):
        config.init()
        init_fake_app()
        fd, self.fn = mkstemp()
        os.close(fd)
        pb = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, True, 8, 150, 10)
        pb.savev(self.fn, "png", [], [])

    def tearDown(self):
        destroy_fake_app()
        config.quit()
        os.remove(self.fn)

    def test_set_song(self):
        c = CoverImage()
        c.set_song(AudioFile({"~filename": "woo"}))
        event = Gdk.Event.new(Gdk.EventType.BUTTON_PRESS)
        event.type.button = 1
        c.emit("button-press-event", event)
        c.destroy()

    def test_big_window(self):
        parent = Gtk.Window()
        w = BigCenteredImage("foobar", open(self.fn, "rb"), parent)
        w.destroy()

    def test_resize(self):
        w = ResizeImage(False)
        w.set_file(open(self.fn, "rb"))
        w.set_file(None)
        w.destroy()

    def test_no_cover(self):
        pb = get_no_cover_pixbuf(5, 10)
        self.assertEqual(pb.get_width(), 5)
        self.assertEqual(pb.get_height(), 5)

        pb = get_no_cover_pixbuf(10, 5)
        self.assertEqual(pb.get_width(), 5)
        self.assertEqual(pb.get_height(), 5)


class TResizeImageSurfaceCache(TestCase):
    def setUp(self):
        config.init()
        self.image = ResizeImage(True)
        self.window = Gtk.OffscreenWindow()
        self.window.add(self.image)
        self.window.set_size_request(100, 80)
        self.window.show_all()
        pb = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, True, 8, 200, 160)
        pb.fill(0x336699FF)
        self.image._pixbuf = pb
        self.image._dirty = False
        self.image._path = "cover.png"
        self.calls = []
        import quodlibet.qltk.cover as cover_module

        self.cover_module = cover_module
        self.original_scale = cover_module.scale

        def counting_scale(*args, **kwargs):
            self.calls.append(args[1])
            return self.original_scale(*args, **kwargs)

        cover_module.scale = counting_scale

    def tearDown(self):
        self.cover_module.scale = self.original_scale
        self.window.destroy()
        config.quit()

    def draw(self):
        import cairo

        surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, 300, 300)
        self.image.do_draw(cairo.Context(surface))

    def test_drawn_again_without_scaling(self):
        self.draw()
        self.draw()
        assert len(self.calls) == 1

    def test_scaled_again_for_new_size(self):
        self.draw()
        self.window.set_size_request(60, 40)
        self.window.resize(60, 40)
        while Gtk.events_pending():
            Gtk.main_iteration()
        self.draw()
        assert len(self.calls) == 2

    def test_scaled_again_for_new_image(self):
        self.draw()
        pb = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, True, 8, 50, 50)
        self.image._pixbuf = pb
        self.draw()
        assert len(self.calls) == 2

    def test_scaled_again_after_style_change(self):
        self.draw()
        self.image.emit("style-updated")
        self.draw()
        assert len(self.calls) == 2
