from __future__ import annotations

import re

from test_core import Base

from cicada.app import room

USB = "alsa_input.usb-Jabra_Speak_510-00.mono-fallback"
BUILT_IN = "alsa_input.pci-0000_00_1f.3.analog-stereo"


class Pulse:
    ok = True

    def __init__(self, default):
        self.sources = {BUILT_IN: 2, USB: 1}
        self.default = default
        self.loaded = {}
        self.next = 1

    def server(self):
        return {"sink": "alsa_output.speakers", "source": self.default}

    def modules(self):
        return [(i, name, arg) for i, (name, arg) in self.loaded.items()]

    def load(self, name, args):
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
        if name in self.sources:
            self.default = name

    def close(self):
        pass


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
        self.assertEqual(USB, room.VirtualMic().real_mic)
