from __future__ import annotations

import os
import re
import threading

from test_core import Base

from cicada.app import room

USB = "alsa_input.usb-Jabra_Speak_510-00.mono-fallback"
BUILT_IN = "alsa_input.pci-0000_00_1f.3.analog-stereo"


class Pulse:
    ok = True
    broken = False
    slow = False
    stale = None

    def __init__(self, default):
        self.next = 1
        self.restart()
        self.default = default

    def restart(self):
        self.sources = {BUILT_IN: 2, USB: 1}
        self.loaded = {}
        self.default = max(self.sources, key=self.sources.get)

    def server(self):
        source, self.stale = self.stale or self.default, None
        if source not in self.sources:
            source = max(self.sources, key=self.sources.get)
        return {"sink": "alsa_output.speakers", "source": source}

    def modules(self):
        return [(i, name, arg) for i, (name, arg) in self.loaded.items()]

    def load(self, name, args):
        if self.broken:
            return None
        made = re.search(r"source_name=(\S+)", args)
        if made:
            self.sources[made.group(1)] = 0
        self.loaded[self.next] = (name, args)
        self.next += 1
        return self.next - 1

    def unload(self, index):
        made = re.search(r"source_name=(\S+)", self.loaded.pop(index)[1])
        if made:
            del self.sources[made.group(1)]
        if self.default not in self.sources:
            self.default = max(self.sources, key=self.sources.get)

    def set_default_source(self, name):
        if name not in self.sources:
            return False
        if self.slow and not self.stale:
            self.stale = self.default
        self.default = name
        return True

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
        mic.leftovers()
        self.assertEqual(BUILT_IN, self.pulse.default)
        self.assertTrue(mic.create())
        self.assertEqual(BUILT_IN, mic.real_mic)

    def test_a_launch_with_interpreting_off_after_a_crash_and_a_restart_gives_it_back(self):
        self.assertTrue(room.VirtualMic().create())
        self.pulse.restart()
        room.VirtualMic().leftovers()
        self.assertEqual(USB, self.pulse.default)
        self.assertIsNone(room.VirtualMic().real_mic)
