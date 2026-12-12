from __future__ import annotations

import os
import sys
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import test_core as tc  # noqa: E402
from cicada.core import jsonfmt  # noqa: E402
from cicada.core.audio import PcmAudioSource  # noqa: E402
from cicada.core.ling import LingClient, Response  # noqa: E402
from cicada.core.listen import ListenEngine  # noqa: E402
from cicada.core.live_fixes import LiveFixes  # noqa: E402
from cicada.core.models import TranscriptLine  # noqa: E402
from cicada.core.notes import NotesEngine  # noqa: E402
from cicada.core.session_store import SessionStore  # noqa: E402
from cicada.core.settings import AppSettings  # noqa: E402
from cicada.core.support import Paths  # noqa: E402
from cicada.core.translator import Translator  # noqa: E402
from cicada.core.vocabulary import Vocabulary  # noqa: E402

TRANSLATING = "You translate live meeting subtitles"
HEARD = [("en", "First one.", "第一句。"), ("en", "Second one.", "第二句。"), ("en", "Third one.", "第三句。"), ("en", "Fourth one.", "第四句。")]
FIRST_TWO = {"First one.": "第一句。", "Second one.": "第二句。"}


def until(done, seconds=5.0):
    end = time.monotonic() + seconds
    while not done() and time.monotonic() < end:
        time.sleep(0.02)
    return done()


class Wire(tc.Fake):
    def __init__(self, heard=HEARD):
        super().__init__(self.answer)
        self.heard = heard
        self.hears = 0
        self.asked = []
        self.google = 0

    def answer(self, body):
        if "Ming-3.0-audio-flash" in body:
            with self.lock:
                lang, original, translation = self.heard[self.hears % len(self.heard)]
                self.hears += 1
            return tc.reply("LANG: %s\nORIGINAL: %s\nTRANSLATION: %s" % (lang, original, translation))
        if TRANSLATING not in body:
            return tc.reply("{}")
        prompt = tc.content(body, 0)
        with self.lock:
            self.asked.append(prompt)
        dst = next(t for _, o, t in self.heard if prompt.endswith("Subtitle: " + o))
        return tc.reply(jsonfmt.write({"translation": dst, "fixes": []}, pretty=False) if "point out words" in prompt else dst)

    def send(self, url, method, body, headers, timeout):
        if "translate.googleapis.com" in url:
            with self.lock:
                self.google += 1
            return Response(200, '[[["谷歌","",null,null,1]]]')
        return super().send(url, method, body, headers, timeout)


class Modes(tc.Base):
    def test_each_mode_shows_its_lines(self):
        from cicada.core.subtitles import displayed
        self.assertEqual(("EN", "中"), displayed("EN", "中", "both"))
        self.assertEqual(("", "EN"), displayed("EN", None, "both"))
        self.assertEqual(("", "EN"), displayed("EN", "", "both"))
        self.assertEqual(("", "EN"), displayed("EN", "EN", "both"))
        self.assertEqual(("", "中"), displayed("EN", "中", "translation"))
        self.assertEqual(("", "EN"), displayed("EN", None, "translation"))
        self.assertEqual(("", "EN"), displayed("EN", "", "translation"))
        self.assertEqual(("", "EN"), displayed("EN", "中", "original"))
        self.assertEqual(("", "EN"), displayed("EN", None, "original"))

    def test_the_setting_is_saved_under_the_macs_key(self):
        s = AppSettings()
        self.assertEqual("both", s.subtitles)
        self.assertFalse(s.translation_off)
        self.assertFalse(AppSettings(subtitles="translation").translation_off)
        s.subtitles = "original"
        s.save()
        with open(Paths.settings(), encoding="utf-8") as f:
            self.assertEqual("original", jsonfmt.parse_object(f.read())["subtitles"])
        back = AppSettings.load()
        self.assertEqual("original", back.subtitles)
        self.assertTrue(back.translation_off)

    def test_an_unknown_value_loads_as_both(self):
        AppSettings(subtitles="bilingual").save()
        self.assertEqual("both", AppSettings.load().subtitles)


class Listening(tc.Base):
    def engine(self, wire, settings):
        LingClient.spacing = 0.05
        ling = tc.client(wire)
        store = SessionStore()
        translator = Translator(ling, wire)
        engine = ListenEngine(ling, translator, store, NotesEngine(ling, store), settings)
        engine.fixes = LiveFixes(store, Vocabulary(None), settings)
        translator.fix_context = engine.fixes.context
        translator.on_fixes = engine.fixes.received
        return engine, store

    def hear(self, engine, store, n=2):
        jobs = []
        submit = engine._pool.submit

        def tracked(*a):
            f = submit(*a)
            jobs.append(f)
            return f
        engine._pool.submit = tracked
        pcm = tc.concat(*[x for _ in range(n) for x in (tc.tone(1.0), tc.silence(1.0))])
        engine.start(PcmAudioSource(lambda: pcm, speed=0), "file")
        self.assertTrue(until(lambda: len(store.lines(engine.session_id)) == n and all(f.done() for f in list(jobs))),
                        "every stretch is heard and its own translate job has run")
        return engine.session_id

    def settle(self, engine):
        engine.stop()
        engine._pool.shutdown(wait=True)
        engine.store.flush()

    def test_original_only_asks_for_no_translation_and_keeps_none(self):
        wire = Wire()
        engine, store = self.engine(wire, AppSettings(target="zh-CN", subtitles="original"))
        sid = self.hear(engine, store)
        self.settle(engine)
        lines = store.lines(sid)
        self.assertEqual(2, wire.hears)
        self.assertEqual(0, len(wire.asked) + wire.google, "no translation, misheard-word or Google request")
        self.assertEqual([None, None], [l.dst for l in lines], "the translation that came with recognition is dropped")
        self.assertEqual(["zh-CN", "zh-CN"], [l.dstLang for l in lines])

    def test_both_and_translation_only_still_translate(self):
        for mode in ("both", "translation"):
            with self.subTest(mode):
                wire = Wire()
                engine, store = self.engine(wire, AppSettings(target="zh-CN", subtitles=mode))
                sid = self.hear(engine, store)
                self.settle(engine)
                self.assertEqual((2, 0), (len(wire.asked), wire.google))
                self.assertEqual(FIRST_TWO, {l.src: l.dst for l in store.lines(sid)})

    def test_a_switch_while_a_line_waits_for_its_voiceprint_follows_the_new_mode(self):
        for before, after, asked in (("original", "both", 1), ("both", "original", 0)):
            with self.subTest(before + " to " + after):
                wire = Wire(HEARD[:1])
                engine, store = self.engine(wire, AppSettings(target="zh-CN", subtitles=before))
                waiting, go = threading.Event(), threading.Event()
                voice = engine._voice

                def held(seg, heard, voice=voice, waiting=waiting, go=go):
                    waiting.set()
                    go.wait(5)
                    return voice(seg, heard)
                engine._voice = held
                engine.start(PcmAudioSource(lambda: tc.concat(tc.tone(1.0), tc.silence(1.0)), speed=0), "file")
                self.assertTrue(waiting.wait(5), "the line is heard")
                engine.set_subtitles(after)
                go.set()
                self.assertTrue(until(lambda: len(store.lines(engine.session_id)) == 1))
                self.settle(engine)
                self.assertEqual((asked, 0), (len(wire.asked), wire.google))
                self.assertEqual("第一句。" if asked else None, store.lines(engine.session_id)[0].dst)

    def test_leaving_original_while_listening_translates_what_was_left(self):
        wire = Wire()
        engine, store = self.engine(wire, AppSettings(target="zh-CN", subtitles="original"))
        sid = self.hear(engine, store)
        engine.set_subtitles("both")
        self.assertTrue(until(lambda: all(l.dst for l in store.lines(sid))), "the lines heard in 只看原文 get their translation")
        self.settle(engine)
        self.assertEqual(FIRST_TWO, {l.src: l.dst for l in store.lines(sid)})
        self.assertEqual(2, len(wire.asked))
        self.assertEqual("both", AppSettings.load().subtitles)

    def test_only_the_last_three_heard_lines_are_translated(self):
        wire = Wire()
        engine, store = self.engine(wire, AppSettings(target="zh-CN", subtitles="original"))
        sid = self.hear(engine, store, 4)
        store.append(sid, TranscriptLine(id="m1", t=9.0, speaker="me", src="好的。", dst="OK.", srcLang="zh-CN", dstLang="en"))
        engine.set_subtitles("translation")
        left = [True, False, False, False, False]
        self.assertTrue(until(lambda: [l.dst is None for l in store.lines(sid)] == left), "the three heard last, not what I said")
        self.settle(engine)
        self.assertEqual(left, [l.dst is None for l in store.lines(sid)])
        self.assertEqual(3, len(wire.asked))

    def test_a_line_that_has_its_translation_is_not_sent_again(self):
        wire = Wire()
        engine, store = self.engine(wire, AppSettings(target="zh-CN", subtitles="original"))
        sid = self.hear(engine, store)
        first = store.lines(sid)[0]
        first.dst = "第一句。"
        store.replace(sid, first)
        engine.set_subtitles("both")
        self.assertTrue(until(lambda: all(l.dst for l in store.lines(sid))))
        self.settle(engine)
        self.assertEqual(["Second one."], [p.rsplit("Subtitle: ", 1)[1] for p in wire.asked])

    def test_follow_system_resumes_each_line_into_its_own_target(self):
        wire = Wire([("en", "Hello all.", "大家好。"), ("zh", "谢谢大家。", "Thank you all.")])
        settings = AppSettings(subtitles="original")
        settings.resolved_target = lambda src: "en" if src == "zh-CN" else "zh-CN"
        engine, store = self.engine(wire, settings)
        sid = self.hear(engine, store)
        engine.set_subtitles("both")
        self.assertTrue(until(lambda: all(l.dst for l in store.lines(sid))), "my own language is translated too")
        self.settle(engine)
        self.assertEqual({"Hello all.": ("大家好。", "zh-CN"), "谢谢大家。": ("Thank you all.", "en")},
                         {l.src: (l.dst, l.dstLang) for l in store.lines(sid)})

    def test_nothing_is_translated_when_not_listening(self):
        wire = Wire()
        engine, store = self.engine(wire, AppSettings(target="zh-CN", subtitles="original"))
        sid = self.hear(engine, store)
        engine.stop()
        engine.set_subtitles("both")
        self.settle(engine)
        self.assertEqual(0, len(wire.asked) + wire.google)
        self.assertEqual([None, None], [l.dst for l in store.lines(sid)])

    def test_a_switch_is_saved_and_an_unknown_mode_is_both(self):
        engine, _ = self.engine(Wire(), AppSettings(target="zh-CN"))
        engine.set_subtitles("original")
        self.assertEqual("original", AppSettings.load().subtitles)
        engine.set_subtitles("bilingual")
        self.assertEqual("both", engine.settings.subtitles)
        self.assertEqual("both", AppSettings.load().subtitles)


if __name__ == "__main__":
    unittest.main()
