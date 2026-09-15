#!/usr/bin/env python3
"""Judge PADMAN over SIO2MAN against a modelled serial interface and controller.

    python3 tools/padcheck.py build/rom.bin

`docs/spec/06-iop-kernel.md` IOP-14 is a driver that moves data to the EE
without being asked: a client opens port 0 once, and from then on a record
arrives in its memory every vertical blank. Neither module is on the boot
list, and nothing in an RPC trace shows the frames, so without this both are
judged by emulators only.

So: boot the image under `tools/iopsim.py`, load `rom0:SIO2MAN` and
`rom0:PADMAN` the way a program would, open the port through the service's
dispatcher, and raise the start-of-blank interrupt by hand with
`tools/sio2sim.py`'s interface and controller on the bus. What is checked is
what a rebuild gets wrong silently: the discovery sequence sent whole and in
order (IOP-14f), the three register words carried exactly (IOP-14e), one
batch and one push per blank and none before the open (IOP-14d), the record's
fields and its alternating halves (IOP-14g), the buttons left active low, and
a port with nothing on it never reading as a controller.
"""

import pathlib
import sys

sys.path.insert(0, "tools")

import fsvcheck  # noqa: E402
import sio2sim  # noqa: E402

SID = 0x8000010F
OPEN, PORTS, SLOTS, CLOSE = 0x80000100, 0x8000010B, 0x8000010C, 0x8000010D
EE_AREA = 0x00100000

IRQ_VBLANK = 0
FRAME_STEPS = 100_000                  # far more than one blank's work takes

POLL = bytes.fromhex("0142000000")
DISCOVERY = [
    POLL,
    bytes.fromhex("0143000100"),
    bytes.fromhex("0145005a5a5a5a5a5a"),
    bytes.fromhex("014600005a5a5a5a5a"),
    bytes.fromhex("014700005a5a5a5a5a"),
    bytes.fromhex("014c00005a5a5a5a5a"),
    bytes.fromhex("0141005a5a5a5a5a5a"),
    bytes.fromhex("014300005a5a5a5a5a"),
    POLL,
]
PORT_CTRL1 = 0xFFC00505
REGDATA = {5: 0x00140540, 9: 0x00240940}


class Driver:
    """One booted machine with the two modules loaded and a way to talk to
    the service and to advance the blank."""

    def __init__(self, image: pathlib.Path, pad: sio2sim.Pad | None) -> None:
        self.bus, self.cpu, exports, idle = sio2sim.boot(
            image, pad=pad, modules=("SIO2MAN", "PADMAN"))
        # The service thread registers on its own schedule, after the entry.
        sio2sim.run(self.cpu, 300_000)
        server = fsvcheck.findServer(self.bus, SID)
        self.dispatch = self.word(server + 4)
        self.request = self.word(server + 8)
        self.runner = sio2sim.Runner(self.bus, self.cpu, exports, idle)

    def word(self, at: int) -> int:
        return int.from_bytes(self.bus.ram[at:at + 4], "little")

    def rpc(self, *words: int) -> list[int]:
        """IOP-14b: the code travels in word 0 and the reply is the request."""
        packed = b"".join(w.to_bytes(4, "little") for w in words)
        packed = packed.ljust(0x20, b"\0")
        self.bus.ram[self.request:self.request + len(packed)] = packed
        reply = self.runner.call(self.dispatch, (0, self.request, len(packed)))
        return [self.word(reply + 4 * k) for k in range(5)]

    def blank(self, count: int = 1) -> None:
        for _ in range(count):
            self.bus.raiseIrq(IRQ_VBLANK)
            sio2sim.run(self.cpu, FRAME_STEPS)

    def record(self) -> bytes:
        """The newer of the two halves, as IOP-14g's client picks it."""
        ee = self.bus.ee
        halves = [bytes(ee[EE_AREA + o:EE_AREA + o + 0x40]) for o in (0, 0x40)]
        return max(halves, key=lambda h: int.from_bytes(h[:4], "little"))


def main() -> int:
    image = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "build/rom.bin")
    failures: list[str] = []

    def show(value) -> str:
        if isinstance(value, bool):
            return repr(value)
        if isinstance(value, int):
            return hex(value) if value > 9 else str(value)
        if isinstance(value, (list, set)) and value \
                and all(isinstance(v, int) for v in value):
            return "[" + ", ".join(show(v) for v in value) + "]"
        if isinstance(value, bytes):
            return value.hex(" ")
        return repr(value)

    def expect(name: str, got, want) -> None:
        ok = got == want
        print(f"  {'ok  ' if ok else 'FAIL'} {name}: {show(got)}"
              f"{'' if ok else f'  want {show(want)}'}")
        if not ok:
            failures.append(name)

    pad = sio2sim.Pad()
    driver = Driver(image, pad)
    bus = driver.bus
    print(f"{SID:#010x} dispatcher {driver.dispatch:#010x}, "
          f"request buffer {driver.request:#010x}")

    print("\nbefore any open, a blank moves nothing (IOP-14d step 1):")
    driver.blank(2)
    expect("frames on the wire", len(bus.transfers), 0)
    expect("records pushed", len(bus.pushed), 0)

    print("\nthe service (IOP-14b, IOP-14c):")
    expect("port count", driver.rpc(PORTS)[3], 2)
    expect("slot count on port 0", driver.rpc(SLOTS, 0)[3], 1)
    reply = driver.rpc(OPEN, 0, 0, 0, EE_AREA)
    expect("open answers 1", reply[3], 1)
    expect("word 0 survives in the reply", reply[0], OPEN)
    expect("a second open answers 0", driver.rpc(OPEN, 0, 0, 0, EE_AREA)[3], 0)

    print("\ndiscovery, whole and in order (IOP-14f):")
    pushed_before = len(bus.pushed)
    driver.blank(len(DISCOVERY))
    frames = bus.transfers[-len(DISCOVERY):]
    expect("one frame per blank", len(bus.transfers), len(DISCOVERY))
    expect("the commands", [f.command.hex() for f in frames],
           [c.hex() for c in DISCOVERY])
    expect("all on serial port 0", {f.port for f in frames}, {0})
    expect("port_ctrl1 carried exactly", {f.port_ctrl1 for f in frames},
           {PORT_CTRL1})
    expect("regdata carried exactly", [f.regdata for f in frames],
           [REGDATA[len(c)] for c in DISCOVERY])
    expect("at least one push per blank",
           len(bus.pushed) - pushed_before >= len(DISCOVERY), True)

    print("\nsteady polling, nothing held (IOP-14e, IOP-14g):")
    driver.blank(2)
    record = driver.record()
    frame = int.from_bytes(record[:4], "little")
    expect("the poll", bus.transfers[-1].command, POLL)
    expect("slot state: stable and configured", record[4], 6)
    expect("this frame's reply was good", record[6:8], b"\x01\x00")
    expect("the block is valid", record[8], 0)
    expect("the controller's id", record[9], 0x41)
    expect("buttons as the wire sent them", record[0x0a:0x0c], b"\xff\xff")
    expect("the reply's 0x5a", record[0x27], 0x5A)
    expect("the valid marker", record[0x28:0x2c], (0x20).to_bytes(4, "little"))
    expect("it entered a configuration mode", record[0x2d], 2)
    expect("the model byte from the 0x45 frame", record[0x2e], 3)

    print("\none record per blank, alternating halves:")
    driver.blank()
    newer = driver.record()
    counter = int.from_bytes(newer[:4], "little")
    expect("the counter advanced by one", counter, frame + 1)
    at = bus.pushed[-1][0]
    expect("it landed in the half its counter names",
           at, EE_AREA + (0x40 if (counter & 1) else 0))

    print("\ncross and start held, then released:")
    pad.press("cross", "start")
    driver.blank()
    expect("active low: start is bit 3, cross bit 14",
           driver.record()[0x0a:0x0c], bytes([0xF7, 0xBF]))
    pad.press()
    driver.blank()
    expect("released", driver.record()[0x0a:0x0c], b"\xff\xff")

    print("\nclose (IOP-14c):")
    expect("close answers 1", driver.rpc(CLOSE, 0, 0)[3], 1)
    count = len(bus.transfers)
    driver.blank(2)
    expect("a blank after close moves nothing", len(bus.transfers), count)

    print("\nnothing on the port (IOP-14g):")
    empty = Driver(image, None)
    empty.rpc(OPEN, 0, 0, 0, EE_AREA)
    empty.blank(12)
    record = empty.record()
    expect("the interface said nothing answered",
           all(f.reply == b"\xff" * len(f.reply) for f in empty.bus.transfers),
           True)
    expect("never a good reply", record[6:8], b"\x00\x00")
    expect("never discovery past the probe",
           {f.command for f in empty.bus.transfers}, {POLL})

    print("\nall ok" if not failures
          else f"\n{len(failures)} failure(s): {', '.join(failures)}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
