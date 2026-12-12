from __future__ import annotations

import os
import re
import threading
import unittest
from types import SimpleNamespace

from test_core import Base

from cicada.app import room
from cicada.core.settings import AppSettings

try:
    from cicada.app import main
except (ImportError, ValueError):
    main = None

USB = "alsa_input.usb-Jabra_Speak_510-00.mono-fallback"
BUILT_IN = "alsa_input.pci-0000_00_1f.3.analog-stereo"
USB_OUT = "alsa_output.usb-Jabra_Speak_510-00.analog-stereo"
SPEAKERS = "alsa_output.pci-0000_00_1f.3.analog-stereo"


class Pulse:
    ok = True
    broken = False
    slow = False
    stale = None

    def __init__(self, default):
        self.next = 1
        self.restart()
        self.default = default
        self.sink = USB_OUT

    def restart(self):
        self.sources = {BUILT_IN: 2, USB: 1}
        self.sinks = {SPEAKERS: 2, USB_OUT: 1}
        self.loaded = {}
        self.default = max(self.sources, key=self.sources.get)
        self.sink = max(self.sinks, key=self.sinks.get)

    def server(self):
        source, self.stale = self.stale or self.default, None
        if source not in self.sources:
            source = max(self.sources, key=self.sources.get)
        sink = self.sink if self.sink in self.sinks else max(self.sinks, key=self.sinks.get)
        return {"sink": sink, "source": source}

    def modules(self):
        return [(i, name, arg) for i, (name, arg) in self.loaded.items()]

    def load(self, name, args):
        if self.broken:
            return None
        made = re.search(r"source_name=(\S+)", args)
        if made:
            self.sources[made.group(1)] = 0
        made = re.search(r"sink_name=(\S+)", args)
        if made:
            self.sinks[made.group(1)] = 0
        self.loaded[self.next] = (name, args)
        self.next += 1
        return self.next - 1

    def unload(self, index):
        args = self.loaded.pop(index)[1]
        made = re.search(r"source_name=(\S+)", args)
        if made:
            del self.sources[made.group(1)]
        made = re.search(r"sink_name=(\S+)", args)
        if made:
            del self.sinks[made.group(1)]
        if self.default not in self.sources:
            self.default = max(self.sources, key=self.sources.get)
        if self.sink not in self.sinks:
            self.sink = max(self.sinks, key=self.sinks.get)

    def set_default_source(self, name):
        if name not in self.sources:
            return False
        if self.slow and not self.stale:
            self.stale = self.default
        self.default = name
        return True

    def set_default_sink(self, name):
        if name in self.sinks:
            self.sink = name

    def close(self):
        self.stale = None


class RealMicrophone(Base):
    def setUp(self):
        super().setUp()
        self.pulse = Pulse(USB)
        self.addCleanup(setattr, room, "_Session", room._Session)
        room._Session = lambda: self.pulse

    def test_a_crash_while_interpreting_still_gives_it_back(self):
        self.assertTrue(room.VirtualMic().create())
        self.assertEqual(room.MIC, self.pulse.default)
        mic = room.VirtualMic()
        self.assertTrue(mic.create())
        self.assertEqual(USB, mic.real_mic)
        mic.remove()
        self.assertEqual(USB, self.pulse.default)

    def test_a_crash_and_a_restart_of_the_sound_server_still_give_it_back(self):
        self.assertTrue(room.VirtualMic().create())
        self.pulse.restart()
        self.assertEqual(BUILT_IN, self.pulse.default)
        mic = room.VirtualMic()
        self.assertTrue(mic.create())
        self.assertEqual(USB, mic.real_mic)
        mic.remove()
        self.assertEqual(USB, self.pulse.default)

    def test_a_slow_switch_of_the_default_still_gives_it_back(self):
        for restart in (False, True):
            with self.subTest(restart=restart):
                self.pulse = Pulse(USB)
                self.assertTrue(room.VirtualMic().create())
                if restart:
                    self.pulse.restart()
                self.pulse.slow = True
                mic = room.VirtualMic()
                self.assertTrue(mic.create())
                self.assertEqual(USB, mic.real_mic)
                mic.remove()
                self.assertEqual(USB, self.pulse.default)

    def test_after_a_restart_without_it_the_default_is_used(self):
        self.assertTrue(room.VirtualMic().create())
        self.pulse.restart()
        del self.pulse.sources[USB]
        mic = room.VirtualMic()
        self.assertTrue(mic.create())
        self.assertEqual(BUILT_IN, mic.real_mic)
        mic.remove()
        self.assertEqual(BUILT_IN, self.pulse.default)

    def test_turning_it_off_forgets_it(self):
        mic = room.VirtualMic()
        self.assertTrue(mic.create())
        mic.remove()
        self.pulse.set_default_source(BUILT_IN)
        self.assertTrue(mic.create())
        self.assertEqual(BUILT_IN, mic.real_mic)
        mic.remove()
        self.pulse.set_default_source(USB)
        mic = room.VirtualMic()
        self.assertTrue(mic.create())
        self.assertEqual(USB, mic.real_mic)

    def test_quitting_after_the_sound_server_stopped_keeps_it(self):
        mic = room.VirtualMic()
        self.assertTrue(mic.create())
        self.pulse.ok = False
        mic.remove()
        self.pulse.ok = True
        self.pulse.restart()
        mic = room.VirtualMic()
        self.assertTrue(mic.create())
        self.assertEqual(USB, mic.real_mic)

    def test_turning_it_off_while_it_is_being_made_still_gives_it_back(self):
        loading, go = threading.Event(), threading.Event()
        load = self.pulse.load

        def slow(name, args):
            loading.set()
            go.wait(5)
            return load(name, args)
        self.pulse.load = slow
        mic = room.VirtualMic()
        made = threading.Thread(target=mic.create)
        made.start()
        loading.wait(5)
        off = threading.Thread(target=mic.remove)
        off.start()
        off.join(0.2)
        go.set()
        made.join(5)
        off.join(5)
        mic.remove()
        self.assertEqual(USB, self.pulse.default)

    def test_a_restart_of_the_sound_server_while_interpreting_still_gives_it_back(self):
        for unreachable in (False, True):
            with self.subTest(unreachable=unreachable):
                self.pulse = Pulse(USB)
                mic = room.VirtualMic()
                self.assertTrue(mic.create())
                if unreachable:
                    self.pulse.ok = False
                    mic.remove()
                    self.pulse.ok = True
                self.pulse.restart()
                mic.remove()
                self.assertEqual(USB, self.pulse.default)
                self.assertTrue(mic.create())
                self.assertEqual(USB, mic.real_mic)

    def test_a_failed_start_forgets_it(self):
        self.pulse.broken = True
        mic = room.VirtualMic()
        self.assertFalse(mic.create())
        self.pulse.broken = False
        self.pulse.set_default_source(BUILT_IN)
        self.assertTrue(mic.create())
        self.assertEqual(BUILT_IN, mic.real_mic)

    def test_a_mic_saved_by_earlier_versions_is_not_trusted(self):
        with open(os.path.join(os.path.dirname(room._saved_path()), "real-mic"), "w") as f:
            f.write(USB)
        self.pulse.set_default_source(BUILT_IN)
        mic = room.VirtualMic()
        self.assertTrue(mic.create())
        self.assertEqual(BUILT_IN, mic.real_mic)

    def test_a_launch_with_interpreting_off_forgets_it_and_keeps_the_default(self):
        self.assertTrue(room.VirtualMic().create())
        self.pulse.set_default_source(BUILT_IN)
        mic = room.VirtualMic()
        mic.remove()
        self.assertEqual(BUILT_IN, self.pulse.default)
        self.assertTrue(mic.create())
        self.assertEqual(BUILT_IN, mic.real_mic)

    def test_a_launch_with_interpreting_off_after_a_crash_and_a_restart_gives_it_back(self):
        self.assertTrue(room.VirtualMic().create())
        self.pulse.restart()
        room.VirtualMic().remove()
        self.assertEqual(USB, self.pulse.default)
        self.assertIsNone(room.VirtualMic().real_mic)


class RealOutput(Base):
    def setUp(self):
        super().setUp()
        self.pulse = Pulse(USB)
        self.addCleanup(setattr, room, "_Session", room._Session)
        room._Session = lambda: self.pulse

    def master(self):
        return [re.search(r"sink_master=(\S+)", arg).group(1) for _i, name, arg in self.pulse.modules()
                if name == "module-echo-cancel"]

    def talk(self):
        return room.EchoCanceller(room.TALK_SINK, room.TALK_MIC, room.TALK_STATE, agc_off=True)

    def test_a_crash_with_it_on_still_gives_it_back_at_the_next_launch(self):
        for restart in (False, True):
            for on in (False, True):
                with self.subTest(restart=restart, on=on):
                    self.pulse = Pulse(USB)
                    self.assertEqual(room.AEC_MIC, room.EchoCanceller().create(USB))
                    self.assertEqual(room.AEC_SINK, self.pulse.server()["sink"])
                    if restart:
                        self.pulse.restart()
                    echo = room.EchoCanceller()
                    echo.remove()
                    if on:
                        self.assertEqual(room.AEC_MIC, echo.create(USB))
                        self.assertEqual([USB_OUT], self.master())
                        echo.remove()
                    self.assertEqual(USB_OUT, self.pulse.server()["sink"])

    def test_turning_it_off_forgets_it(self):
        echo = room.EchoCanceller()
        echo.create(USB)
        echo.remove()
        self.pulse.set_default_sink(SPEAKERS)
        room.EchoCanceller().remove()
        self.assertEqual(SPEAKERS, self.pulse.server()["sink"])

    def test_quitting_after_the_sound_server_stopped_keeps_it(self):
        echo = room.EchoCanceller()
        echo.create(USB)
        self.pulse.ok = False
        echo.remove()
        self.pulse.ok = True
        self.pulse.restart()
        room.EchoCanceller().remove()
        self.assertEqual(USB_OUT, self.pulse.server()["sink"])

    def test_a_restart_while_it_is_on_still_gives_it_back(self):
        echo = self.talk()
        echo.create(USB)
        self.pulse.restart()
        echo.remove()
        self.assertEqual(USB_OUT, self.pulse.server()["sink"])
        self.assertEqual(room.TALK_MIC, echo.create(USB))
        self.assertEqual([USB_OUT], self.master())

    def test_a_failed_start_forgets_it(self):
        self.pulse.broken = True
        self.assertIsNone(room.EchoCanceller().create(USB))
        self.pulse.set_default_sink(SPEAKERS)
        room.EchoCanceller().remove()
        self.assertEqual(SPEAKERS, self.pulse.server()["sink"])

    def test_turning_it_off_while_it_is_being_made_still_gives_it_back(self):
        loading, go = threading.Event(), threading.Event()
        load = self.pulse.load

        def slow(name, args):
            loading.set()
            go.wait(5)
            return load(name, args)
        self.pulse.load = slow
        echo = self.talk()
        made = threading.Thread(target=echo.create, args=(USB,))
        made.start()
        loading.wait(5)
        off = threading.Thread(target=echo.remove)
        off.start()
        off.join(0.2)
        go.set()
        made.join(5)
        off.join(5)
        echo.remove()
        self.assertEqual(USB_OUT, self.pulse.server()["sink"])

    def test_an_output_saved_by_earlier_versions_is_not_trusted(self):
        for old, echo in (("real-sink", room.EchoCanceller), ("talk-sink", self.talk)):
            with self.subTest(old=old):
                with open(os.path.join(os.path.dirname(room._saved_path()), old), "w") as f:
                    f.write(USB_OUT)
                self.pulse.set_default_sink(SPEAKERS)
                echo().remove()
                self.assertEqual(SPEAKERS, self.pulse.server()["sink"])


@unittest.skipIf(main is None, "needs PyGObject and GTK 3")
class Interpreting(Base):
    def setUp(self):
        super().setUp()
        self.threads = set(threading.enumerate())
        self.pulse = Pulse(USB)
        self.addCleanup(setattr, room, "_Session", room._Session)
        room._Session = lambda: self.pulse
        self.started = []
        app = self.app = main.Controller.__new__(main.Controller)
        app.settings = AppSettings.load()
        app.room = room.VirtualMic()
        app.talk_echo = room.EchoCanceller(room.TALK_SINK, room.TALK_MIC, room.TALK_STATE, agc_off=True)
        app._talk_echo_lock = threading.Lock()
        app.echo = room.EchoCanceller()
        app.ling = SimpleNamespace(has_key=True, usable=True, speaks=True)
        app.speak = SimpleNamespace(active=False, cancel=lambda: None,
                                    start=lambda mic, cancelled, _why: self.started.append((mic.device, cancelled)))
        app.changed = app.show_notes = lambda: None
        self.assertTrue(app.set_speak_enabled(True))

    def tearDown(self):
        for t in set(threading.enumerate()) - self.threads:
            t.join(5)
        super().tearDown()

    def made_again(self):
        self.assertEqual(["module-null-sink", "module-remap-source", "module-echo-cancel"],
                         [name for _i, name, _a in self.pulse.modules()])
        self.assertEqual({"source": room.MIC, "sink": room.TALK_SINK}, self.pulse.server())
        self.assertEqual(USB, self.app.room.real_mic)

    def test_the_talk_key_after_a_restart_of_the_sound_server_makes_it_again(self):
        made = self.pulse.modules()
        self.app.toggle_speaking()
        self.assertEqual(made, self.pulse.modules())
        self.pulse.restart()
        self.app.toggle_speaking()
        self.made_again()
        self.assertEqual([(room.TALK_MIC, True)] * 2, self.started)

    def test_turning_it_on_after_an_off_that_missed_the_sound_server_makes_it_again(self):
        self.pulse.ok = False
        self.assertTrue(self.app.set_speak_enabled(False))
        self.pulse.ok = True
        self.pulse.restart()
        self.assertTrue(self.app.set_speak_enabled(True))
        self.made_again()
