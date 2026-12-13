from __future__ import annotations

import time
import unittest
from types import SimpleNamespace
from unittest import mock

from test_core import Base

from cicada.core import vocabulary as vocab
from cicada.core.strings import L, LF

try:
    import gi
    gi.require_version("Gtk", "3.0")
    gi.require_version("Gdk", "3.0")
    from gi.repository import Gdk, GLib, Gtk
except (ImportError, ValueError):
    Gdk = None


def walk(w):
    yield w
    if isinstance(w, Gtk.Container):
        for c in w.get_children():
            yield from walk(c)


@unittest.skipIf(Gdk is None or Gdk.Display.get_default() is None, "needs GTK 3 and a display")
class WordListTests(Base):
    def setUp(self):
        super().setUp()
        self.win = None

    def tearDown(self):
        if self.win is not None:
            self.win.destroy()
            self.pump()
        super().tearDown()

    def pump(self):
        while Gtk.events_pending():
            Gtk.main_iteration_do(False)

    def wait(self, done):
        end = time.monotonic() + 2
        while not done() and time.monotonic() < end:
            self.pump()
            time.sleep(0.01)
        self.assertTrue(done())

    def make(self, words):
        from cicada.app.word_list import WordList
        voc = vocab.Vocabulary(None)
        voc.import_text("\n".join(words))
        app = SimpleNamespace(vocabulary=voc, settings=SimpleNamespace(fixMisheard=True, askNames=True, save=lambda: None),
                              ling=SimpleNamespace(usable=True, provider=SimpleNamespace(name="Ling")),
                              show_settings=lambda **_: None)
        wl = WordList(app, lambda _title, box: box)
        voc.on_change = lambda: GLib.idle_add(lambda: wl.refresh() and False)
        self.win = Gtk.OffscreenWindow()
        self.win.add(wl.widget)
        self.win.show_all()
        ev = Gdk.Event.new(Gdk.EventType.FOCUS_CHANGE)
        ev.focus_change.in_ = 1
        ev.focus_change.window = self.win.get_window()
        self.win.send_focus_change(ev)
        self.pump()
        return voc, wl

    def rows(self):
        return [w for w in walk(self.win) if isinstance(w, Gtk.Button) and w.get_tooltip_text() == L("点一下改写法")
                and w.is_drawable()]

    def test_typing_in_the_search_box_keeps_it_focused(self):
        _voc, wl = self.make(["Word%d" % i for i in range(15)])
        search = next(w for w in walk(self.win) if isinstance(w, Gtk.SearchEntry))
        search.grab_focus()
        for typed, shown in (("W", 15), ("Word1", 6), ("Word12", 1)):
            search.set_text(typed)
            self.wait(lambda: wl.query == typed)
            self.pump()
            self.assertIs(search, self.win.get_focus())
            self.assertEqual(shown, len(self.rows()))

    def renaming(self, wl, word):
        wl._edit(word)
        self.pump()
        entry = self.win.get_focus()
        self.assertEqual(word, entry.get_text())
        entry.set_text("NewNa")
        return entry

    def words(self, voc):
        return [t.word for t in voc.snapshot()]

    def test_a_live_fix_while_renaming_keeps_the_half_typed_name_unsaved(self):
        voc, wl = self.make(["OldName", "Morpho"])
        entry = self.renaming(wl, "OldName")
        voc.used("Morpho")
        self.pump()
        self.assertEqual(["OldName", "Morpho"], self.words(voc))
        self.assertIs(entry, self.win.get_focus())
        entry.set_text("NewName")
        entry.activate()
        self.pump()
        self.assertEqual(["NewName", "Morpho"], self.words(voc))
        self.assertTrue(any(isinstance(w, Gtk.Label) and w.get_text() == LF("改过 %lld 次", 1) for w in walk(self.win)))

    def test_renaming_a_word_that_is_not_listed_keeps_the_list_updating(self):
        voc, wl = self.make(["OldName", "Morpho"])
        wl._edit("Nope")
        voc.import_text("Added")
        self.pump()
        self.assertEqual(3, len(self.rows()))

    def undo_links(self):
        return [w for w in walk(self.win) if isinstance(w, Gtk.Button) and w.get_label() == L("撤销") and w.is_drawable()]

    def deleted_while_renaming(self):
        voc, wl = self.make(["OldName", "Morpho", "Uniswap"])
        expire = []
        with mock.patch.object(GLib, "timeout_add_seconds", lambda _s, f: expire.append(f)):
            wl._remove(voc.snapshot()[2])
        self.pump()
        entry = self.renaming(wl, "OldName")
        return voc, entry, expire[0]

    def test_the_undo_row_timing_out_while_renaming_keeps_the_half_typed_name_unsaved(self):
        voc, entry, expire = self.deleted_while_renaming()
        self.assertTrue(expire())
        self.pump()
        self.assertEqual(["OldName", "Morpho"], self.words(voc))
        self.assertIs(entry, self.win.get_focus())
        entry.activate()
        self.pump()
        self.assertEqual(["NewNa", "Morpho"], self.words(voc))
        self.assertEqual(1, len(self.undo_links()))
        self.assertFalse(expire())
        self.pump()
        self.assertEqual([], self.undo_links())

    def test_the_undo_row_kept_by_a_rename_still_brings_the_word_back(self):
        voc, entry, expire = self.deleted_while_renaming()
        expire()
        entry.activate()
        self.pump()
        links = self.undo_links()
        self.assertEqual(1, len(links))
        links[0].clicked()
        self.pump()
        self.assertEqual(["NewNa", "Morpho", "Uniswap"], self.words(voc))


if __name__ == "__main__":
    unittest.main()
