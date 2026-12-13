from __future__ import annotations

import os
import sys
import types
import unittest
from datetime import datetime, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from test_core import Base  # noqa: E402
from cicada.core import aac  # noqa: E402
from cicada.core.models import TranscriptLine  # noqa: E402
from cicada.core.session_store import SessionStore  # noqa: E402
from cicada.core.support import Paths  # noqa: E402

try:
    from cicada.app import ui, records_window  # noqa: E402
except (ImportError, ValueError):
    ui = records_window = None


def window(store, *methods):
    w = mock.MagicMock()
    w.app.store = store
    for name in methods:
        setattr(w, name, types.MethodType(getattr(records_window.RecordsWindow, name), w))
    return w


def meeting(store, day):
    s = store.begin(datetime(2026, 12, day, 9, tzinfo=timezone.utc))
    store.append(s.id, TranscriptLine(id="h1-1", src="hi", srcLang="en", dstLang="zh-CN"))
    store.end(s.id)
    return s.id


@unittest.skipIf(records_window is None, "no GTK")
class Deleting(Base):
    def setUp(self):
        super().setUp()
        for name in ("Gtk", "GLib", "text", "panel", "pad"):
            p = mock.patch.object(ui, name)
            p.start()
            self.addCleanup(p.stop)
        self.store = SessionStore()
        self.a, self.b = meeting(self.store, 1), meeting(self.store, 2)
        self.w = window(self.store, "delete", "commit_delete")
        self.w.pending_delete = None
        self.w.toasts = ui.Toasts(mock.MagicMock())

    def kept(self, sid):
        return self.store.get(sid) is not None and os.path.isdir(os.path.join(Paths.sessions(), sid))

    def delete_both(self):
        self.w.delete(self.store.get(self.a))
        self.w.delete(self.store.get(self.b))

    def test_undo_brings_back_the_second_of_two_quick_deletes(self):
        self.delete_both()
        self.assertFalse(self.kept(self.a))
        self.assertTrue(self.kept(self.b))
        clicked = [c.args[1] for c in ui.Gtk.Button.return_value.connect.call_args_list if c.args[0] == "clicked"]
        clicked[-1]()
        self.assertTrue(self.kept(self.b))
        self.assertIsNone(self.w.pending_delete)

    def test_the_second_delete_happens_when_its_toast_times_out(self):
        self.delete_both()
        self.w.toasts._timed_out()
        self.assertFalse(self.kept(self.a))
        self.assertFalse(self.kept(self.b))
        self.assertIsNone(self.w.pending_delete)


@unittest.skipIf(records_window is None, "no GTK")
class Recording(Base):
    def test_a_recording_still_being_rewrapped_is_not_ready_to_play(self):
        store = SessionStore()
        s = store.get(meeting(store, 1))
        path = store.audio_path(s.id)
        for p in (aac.partial(path), path):
            with open(p, "wb") as f:
                f.write(b"\0" * 64)
        w = window(store, "_audio_state")
        with mock.patch("cicada.app.media.can_play", return_value=True):
            self.assertIsNone(w._audio_state(s, False))
            os.remove(aac.partial(path))
            self.assertEqual("ready", w._audio_state(s, False))


@unittest.skipIf(records_window is None, "no GTK")
class Sharing(Base):
    def test_share_turns_on_once_a_stopping_meeting_has_ended(self):
        for name in ("ui", "Gtk", "GLib"):
            p = mock.patch.object(records_window, name)
            p.start()
            self.addCleanup(p.stop)
        store = SessionStore()
        s = store.begin(datetime(2026, 12, 13, 9, tzinfo=timezone.utc))
        store.append(s.id, TranscriptLine(id="h1-1", src="hi", srcLang="en", dstLang="zh-CN"))
        w = window(store, "show_detail", "_show_detail", "_update_detail", "_transcript_column", "_share_button", "_audio_state")
        w.app.listen.listening, w.app.listen.session_id, w.app.listen.recording = True, s.id, None
        w.selected, w._built_key, w.columns, w.mode, w.player, w._player_sid = s.id, None, None, "both", None, None
        w._speakers.return_value = ({}, {}, {})
        shown = records_window.ui.button.return_value.set_sensitive
        w.show_detail()
        w.app.listen.listening = False
        w.show_detail()
        self.assertEqual(mock.call(False), shown.call_args)
        w._editing = "h1-1"
        store.end(s.id)
        w.show_detail()
        self.assertEqual(mock.call(True), shown.call_args)
        self.assertEqual("h1-1", w._editing)


@unittest.skipIf(records_window is None, "no GTK")
class Playing(Base):
    def test_marks_the_line_playing_when_a_later_room_line_was_saved_before_it(self):
        store = SessionStore()
        s = store.begin(datetime(2026, 12, 13, 9, tzinfo=timezone.utc))
        for i, (t, via) in enumerate([(50, None), (62, "room"), (58, None), (70, None)]):
            store.append(s.id, TranscriptLine(id="h1-%d" % i, t=t, src="line %d" % i, srcLang="en", dstLang="zh-CN", via=via))
        store.end(s.id)
        w = window(store, "_highlight")
        w._player_sid, w._hl_row, w._loader = s.id, None, None
        w._rows = [(None, mock.MagicMock()) for _ in s.lines]
        w._highlight(58, True, True)
        self.assertEqual("h1-2", w._hl_line.id)
        self.assertIs(w._rows[2][1], w._hl_row)


if __name__ == "__main__":
    unittest.main()
