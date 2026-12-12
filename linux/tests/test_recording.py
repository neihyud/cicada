from __future__ import annotations

import os
import sys
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import test_core as tc  # noqa: E402
from cicada.core import aac  # noqa: E402
from cicada.core.audio import RATE, PcmAudioSource  # noqa: E402
from cicada.core.ling import Response  # noqa: E402
from cicada.core.listen import ListenEngine, RoomMix  # noqa: E402
from array import array  # noqa: E402
from cicada.core.models import TranscriptLine  # noqa: E402
from cicada.core.notes import NotesEngine  # noqa: E402
from cicada.core.session_store import SessionStore  # noqa: E402
from cicada.core.settings import AppSettings  # noqa: E402
from cicada.core.translator import Translator  # noqa: E402


def adts(n: int, rate_index: int = 8, body: int = 20) -> bytes:
    length = 7 + body
    head = bytes([0xFF, 0xF1, 0x40 | (rate_index << 2), 0x40 | ((length >> 11) & 0x03),
                  (length >> 3) & 0xFF, ((length & 0x07) << 5) | 0x1F, 0xFC])
    return (head + bytes(body)) * n


class Adts(unittest.TestCase):
    def test_reads_frames_and_their_length(self):
        data = adts(250)
        self.assertEqual(250, len(list(aac.frames(data))))
        self.assertAlmostEqual(250 * 1024 / 16000, aac.seconds(data))

    def test_a_torn_last_frame_goes(self):
        data = adts(10) + adts(1)[:12]
        self.assertEqual(adts(10), aac.cut(data, None))

    def test_cuts_at_the_meetings_end(self):
        data = adts(100)
        kept = aac.cut(data, 3.0)
        self.assertAlmostEqual(3.008, aac.seconds(kept), places=3)
        self.assertEqual(data, aac.cut(data, 60))

    def test_partial_name(self):
        self.assertEqual("/x/20261106-101010/system.aac", aac.partial("/x/20261106-101010/system.m4a"))


class HasAudio(tc.Base):
    def test_a_meeting_with_a_recording_says_so(self):
        store = SessionStore()
        s = store.begin(datetime(2026, 1, 1, 2, tzinfo=timezone.utc))
        store.append(s.id, TranscriptLine(id="h1-1", src="hi", srcLang="en", dstLang="zh-CN"))
        os.makedirs(os.path.dirname(store.audio_path(s.id)), exist_ok=True)
        with open(aac.partial(store.audio_path(s.id)), "wb") as f:
            f.write(adts(5))
        store.end(s.id)
        self.assertTrue(store.get(s.id).hasAudio)
        with open(os.path.join(os.path.dirname(store.audio_path(s.id)), "session.json"), encoding="utf-8") as f:
            self.assertIn('"hasAudio" : true', f.read())
        self.assertEqual([s.id], SessionStore().unfinished_audio())

    def test_without_one_it_says_none(self):
        store = SessionStore()
        s = store.begin(datetime(2026, 1, 1, 2, tzinfo=timezone.utc))
        store.append(s.id, TranscriptLine(id="h1-1", src="hi", srcLang="en", dstLang="zh-CN"))
        store.end(s.id)
        self.assertFalse(store.get(s.id).hasAudio)
        self.assertEqual([], store.unfinished_audio())


class FakeRecorder:
    def __init__(self):
        self.samples = 0
        self.pcm = array("h")
        self.closed = False
        self.finished = threading.Event()
        self.until = "unset"

    def write(self, buf):
        assert not self.closed
        self.samples += len(buf)
        self.pcm.extend(buf)

    def close(self):
        self.closed = True

    def finish(self, until):
        self.until = until
        self.finished.set()


class Recording(tc.Base):
    def engine(self):
        ling = tc.client(tc.Fake(lambda body: tc.reply("LANG: en\nORIGINAL: Hello.\nTRANSLATION: 你好。")
                                 if "Ming-3.0-audio-flash" in body else tc.reply("{}")))
        tc.LingClient.spacing = 0.05
        store = SessionStore()
        return store, ListenEngine(ling, Translator(ling), store, NotesEngine(ling, store), AppSettings(target="zh-CN"))

    def run_meeting(self, engine, ended_at=None):
        rec = FakeRecorder()
        engine.recorder = lambda sid: rec
        src = PcmAudioSource(lambda: tc.concat(tc.tone(1.0), tc.silence(1.5)), speed=0)
        done = threading.Event()
        src.on_ended = lambda why: done.set()
        engine.start(src, "file")
        self.assertTrue(engine.recording)
        done.wait(10)
        time.sleep(0.5)
        heard = engine.heard_seconds
        engine.stop(ended_at)
        return rec, heard

    def test_every_sample_heard_is_written_then_rewrapped(self):
        store, engine = self.engine()
        rec, heard = self.run_meeting(engine)
        self.assertTrue(rec.closed)
        self.assertEqual(round(heard * RATE), rec.samples)
        self.assertTrue(rec.finished.wait(5))
        self.assertIsNone(rec.until)
        self.assertFalse(engine.recording)

    def test_a_meeting_that_ended_by_itself_is_cut_there(self):
        store, engine = self.engine()
        rec, _ = self.run_meeting(engine, ended_at=datetime.now(timezone.utc) + timedelta(seconds=-0.5))
        self.assertTrue(rec.finished.wait(5))
        s = store.get(engine.session_id)
        self.assertIsNotNone(s, "a line was heard, so the meeting is kept")
        self.assertAlmostEqual(s.duration, rec.until, places=3)

    def test_no_recorder_no_recording(self):
        _store, engine = self.engine()
        engine.recorder = lambda sid: None
        src = PcmAudioSource(lambda: tc.silence(0.3), speed=0)
        engine.start(src, "file")
        self.assertFalse(engine.recording)
        engine.stop()


class NothingWrittenDown(tc.Base):
    def meeting(self, main, room=None, recorded=True):
        ling = tc.client(tc.Fake(lambda body: Response(401, "{}")))
        tc.LingClient.spacing = 0.02
        store = SessionStore()
        engine = ListenEngine(ling, Translator(ling), store, NotesEngine(ling, store), AppSettings(target="zh-CN"))
        rec = FakeRecorder()

        def recorder(sid):
            path = aac.partial(store.audio_path(sid))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                f.write(adts(5))
            return rec
        engine.recorder = recorder if recorded else (lambda sid: None)
        sources = [PcmAudioSource(lambda: main, speed=0)] + ([PcmAudioSource(lambda: room, speed=0)] if room is not None else [])
        done = [threading.Event() for _ in sources]
        for src, d in zip(sources, done):
            src.on_ended = lambda why, d=d: d.set()
        engine.start(sources[0], "file" if room is None else "both")
        if room is not None:
            engine.start_room(sources[1], gated=False)
        for d in done:
            d.wait(10)
        time.sleep(0.5)
        sid = engine.session_id
        engine.stop()
        engine._pool.shutdown(wait=True)
        engine.notes._work.shutdown(wait=True)
        store.flush()
        return store, sid, rec

    def test_speech_the_ai_service_could_not_write_down_keeps_its_recording(self):
        store, sid, rec = self.meeting(tc.concat(tc.tone(4.0), tc.silence(1.0)))
        s = SessionStore().get(sid)
        self.assertIsNotNone(s, "the recording is all that's left of this meeting")
        self.assertEqual(([], True, store.audio_path(sid)), (s.lines, s.hasAudio, s.sourcePath))
        self.assertTrue(os.path.isfile(aac.partial(store.audio_path(sid))))
        self.assertTrue(rec.finished.is_set())

    def test_speech_heard_only_in_the_room_counts_too(self):
        _store, sid, _rec = self.meeting(tc.silence(5.0), room=tc.concat(tc.tone(4.0, amp=0.2), tc.silence(1.0)))
        s = SessionStore().get(sid)
        self.assertIsNotNone(s)
        self.assertEqual(([], True), (s.lines, s.room))

    def test_a_moment_of_sound_is_not_a_meeting(self):
        store, sid, _rec = self.meeting(tc.concat(tc.tone(1.0), tc.silence(4.0)))
        self.assertIsNone(store.get(sid))
        self.assertFalse(os.path.exists(os.path.dirname(store.audio_path(sid))))

    def test_without_a_recording_there_is_nothing_to_keep(self):
        store, sid, _rec = self.meeting(tc.concat(tc.tone(4.0), tc.silence(1.0)), recorded=False)
        self.assertIsNone(store.get(sid))


class Crashed(tc.Base):
    def crash(self, hour, frames=None, room=False):
        store = SessionStore()
        s = store.begin(datetime(2026, 1, 1, hour, tzinfo=timezone.utc))
        if room:
            store.mark_room(s.id)
            store._timer.cancel()
            store.flush()
        path = store.audio_path(s.id)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if frames is not None:
            with open(aac.partial(path), "wb") as f:
                f.write(adts(frames))
        return s, path

    def test_a_recording_cut_off_by_a_crash_is_in_meetings_after_a_relaunch(self):
        s, path = self.crash(2, frames=500)
        store = SessionStore()
        got = store.get(s.id)
        self.assertIsNotNone(got, "the recording is all that's left of this meeting")
        self.assertEqual((s.title, s.startedAt, [], True, path, 32.0),
                         (got.title, got.startedAt, got.lines, got.hasAudio, got.sourcePath, got.duration))
        self.assertEqual([s.id], store.unfinished_audio())
        os.replace(aac.partial(path), path)
        self.assertIsNotNone(SessionStore().get(s.id), "finished, it is still a meeting")

    def test_a_crash_in_the_first_seconds_leaves_nothing(self):
        crashed = [self.crash(hour, frames) for hour, frames in ((2, None), (3, 0), (4, 40))]
        store = SessionStore()
        for s, path in crashed:
            self.assertIsNone(store.get(s.id))
            self.assertFalse(os.path.exists(os.path.dirname(path)))

    def test_a_room_meeting_cut_off_before_its_first_line_is_judged_the_same(self):
        kept, path = self.crash(2, frames=500, room=True)
        empty, gone = self.crash(3, room=True)
        store = SessionStore()
        got = store.get(kept.id)
        self.assertEqual(([], True, True, path, 32.0), (got.lines, got.room, got.hasAudio, got.sourcePath, got.duration))
        self.assertIsNone(store.get(empty.id))
        self.assertFalse(os.path.exists(os.path.dirname(gone)))

    def test_a_finished_recording_without_its_record_is_left_alone(self):
        s, path = self.crash(2)
        with open(path, "wb") as f:
            f.write(b"m4a")
        self.assertIsNone(SessionStore().get(s.id))
        self.assertTrue(os.path.isfile(path))

    def test_a_recording_an_earlier_launch_already_finished_stays_in_meetings(self):
        store = SessionStore()
        s = store.begin(datetime(2026, 1, 1, 2, tzinfo=timezone.utc))
        store.mark_room(s.id)
        store.set_has_audio(s.id)
        store._timer.cancel()
        store.flush()
        path = store.audio_path(s.id)
        with open(path, "wb") as f:
            f.write(b"m4a")
        got = SessionStore().get(s.id)
        self.assertIsNotNone(got, "earlier versions listed it with its recording")
        self.assertEqual(([], True, True), (got.lines, got.room, got.hasAudio))
        self.assertTrue(os.path.isfile(path))


def loud(pcm, a, b):
    return max((abs(v) for v in pcm[int(a * RATE):int(b * RATE)]), default=0)


class Mix(unittest.TestCase):
    def test_the_room_is_added_where_it_was_heard(self):
        rec = FakeRecorder()
        mix = RoomMix(rec)
        for i in range(30):
            mix.write(array("h", [1000] * 1600))
            if 10 <= i < 20:
                mix.room(array("h", [500] * 1600), i * 1600)
        mix.close()
        self.assertTrue(rec.closed)
        self.assertEqual(3 * RATE, rec.samples)
        self.assertEqual(1000, loud(rec.pcm, 0, 1))
        self.assertEqual(1500, loud(rec.pcm, 1, 2))
        self.assertEqual(1000, loud(rec.pcm, 2, 3))

    def test_a_room_buffer_a_little_late_is_still_mixed(self):
        rec = FakeRecorder()
        mix = RoomMix(rec)
        for i in range(20):
            mix.write(array("h", [0] * 1600))
            if i >= 5:
                mix.room(array("h", [700] * 1600), (i - 5) * 1600)
        mix.close()
        self.assertEqual(700, min(rec.pcm[:int(1.5 * RATE)]))

    def test_the_room_alone_is_the_recording_and_it_clips_instead_of_wrapping(self):
        rec = FakeRecorder()
        mix = RoomMix(rec)
        mix.write(array("h", [30000] * 1600))
        mix.room(array("h", [30000] * 1600), 0)
        mix.room(array("h", [800] * 1600), 2 * RATE)
        mix.close()
        self.assertEqual(32767, rec.pcm[0])
        self.assertEqual(2 * RATE + 1600, rec.samples)
        self.assertEqual(0, loud(rec.pcm, 0.2, 2))
        self.assertEqual(800, rec.pcm[-1])

    def test_both_lanes_end_up_in_the_file(self):
        from test_hybrid import both_engine
        store = SessionStore()
        e = both_engine(store, "x")
        rec = FakeRecorder()
        e.recorder = lambda sid: rec
        main = PcmAudioSource(lambda: tc.concat(tc.tone(1.0), tc.silence(1.0)), speed=1)
        room = PcmAudioSource(lambda: tc.concat(tc.silence(0.5), tc.tone(1.6, amp=0.2), tc.silence(0.4)), speed=1)
        done = [threading.Event(), threading.Event()]
        main.on_ended = lambda why: done[0].set()
        room.on_ended = lambda why: done[1].set()
        e.start(main, "both")
        e.start_room(room, gated=False)
        for d in done:
            d.wait(10)
        time.sleep(0.3)
        e.stop()
        self.assertTrue(rec.closed)
        self.assertTrue(rec.finished.wait(5))
        self.assertGreater(loud(rec.pcm, 1.2, 2.0), 3000, "the room's tone, after the computer's ended")


if __name__ == "__main__":
    unittest.main()
