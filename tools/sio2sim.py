#!/usr/bin/env python3
"""The serial interface, a controller and a memory card, for `tools/iopsim.py`.

    import sio2sim
    bus, cpu, exports, idle = sio2sim.boot(image, pad=sio2sim.Pad(),
                                           modules=("SIO2MAN", "PADMAN"))

Nothing else in `tools/` models SIO2, so `SIO2MAN` and the three modules above
it -- `PADMAN`, `MCMAN`, `MCSERV` -- would otherwise be judged by emulators
only. This is the hardware they need and no more: the register block of
`docs/spec/06-iop-kernel.md` IOP-6b, the two DMA channels a card's frames
travel on, a digital controller on port 0, a card on port 2, and the SIF's
IOP-to-EE channel completing, so that what a module pushes to the EE lands
somewhere a check can read it.

Every transfer completes inside the write that starts it. The model is strict
where a driver can be wrong without an emulator noticing: the port comes from
the two low bits of each SEND3 slot (pads on 0/1, cards on 2/3 -- a driver
that addresses a card on port 0 finds nothing), command and reply lengths are
the slot's own two fields, and the bytes come from DMA only when the channel
was started before the transfer, from the byte FIFO otherwise.

The modules are loaded on request, the way a program's `SifLoadModule` would
load them, and their blocking entry points are called from a thread of this
harness's own (`Runner`) -- the thread a call would otherwise borrow after the
boot is the idle thread, which the scheduler assumes can never wait.
"""

from __future__ import annotations

import pathlib
import sys
from typing import NamedTuple

sys.path.insert(0, "tools")

import fsvcheck  # noqa: E402
import iopsim  # noqa: E402
import scmdcheck  # noqa: E402

# IOP-6b: 33 words from 0x1F808200 (the accessor indices of src/iop/sio2man.cpp).
SIO2 = 0x1F808200
SEND3_END = SIO2 + 16 * 4
DATA_OUT, DATA_IN = SIO2 + 0x60, SIO2 + 0x64
CTRL, RECV1, RECV2, RECV3 = SIO2 + 0x68, SIO2 + 0x6C, SIO2 + 0x70, SIO2 + 0x74
ISTAT = SIO2 + 0x80
CTRL_START, CTRL_RESET = 0x1, 0xC
IRQ_SIO2 = 17

# RECV1 as a driver judges it: 0x1000 in the top nibble of the low word is a
# device that answered; 0xD000 with bit 16 is nothing on the port. PADMAN
# tests bits 13 and 16, MCMAN the nibble.
RECV1_PRESENT, RECV1_ABSENT = 0x1100, 0x1D100
RECV2_OK = 0xF

# DMA channels 11 (to the interface) and 12 (from it): MADR, BCR, CHCR.
DMA_SIO2_IN, DMA_SIO2_OUT = 0x1F801540, 0x1F801550
DMA_START = 0x01000000

# SIF0, the IOP -> EE channel, and the flag its completion raises (ch9 is bit
# 2 of the second bank: enable 18, flag 26) behind DICR's master enable.
SIF0 = 0x1F801520
SIF0_TAG_END, SIF0_ADDRESS = 0x80000000, 0x3FFFFFFF
DICR, DICR2 = 0x1F8010F4, 0x1F801574
DICR_MASTER = 1 << 23
SIF0_ENABLE, SIF0_FLAG = 1 << 18, 1 << 26

EE_RAM = 32 * 1024 * 1024


class Pad:
    """A DualShock 2 left in digital mode: the answers `PADMAN` v1.14's probe,
    configuration ladder and poll expect, with buttons active low on the wire.
    """

    BUTTONS = ("select", "l3", "r3", "start", "up", "right", "down", "left",
               "l2", "r2", "l1", "r1", "triangle", "circle", "cross", "square")
    DIGITAL, CONFIG = 0x41, 0xF3

    def __init__(self) -> None:
        self.held = 0
        self.config = False

    def press(self, *names: str) -> None:
        self.held = 0
        for name in names:
            self.held |= 1 << self.BUTTONS.index(name)

    def respond(self, command: bytes, length: int) -> bytes:
        op = command[1] if len(command) > 1 else 0
        arg = command[3] if len(command) > 3 else 0
        reply = bytearray([0xFF, self.CONFIG if self.config else self.DIGITAL,
                           0x5A])
        if not self.config:
            if op in (0x42, 0x43):
                wire = ~self.held & 0xFFFF
                reply += bytes([wire & 0xFF, wire >> 8])
        else:
            reply += {
                0x40: bytes([0, 0, 2, 0, 0, 0x5A]),
                0x45: bytes([3, 2, 0, 2, 1, 0]),
                0x46: bytes([0, 0, 1, 2, 0, 0x0A]) if arg == 0
                else bytes([0, 0, 1, 1, 1, 0x14]),
                0x47: bytes([0, 0, 2, 0, 1, 0]),
                0x4C: bytes([0, 0, 0, 4, 0, 0]) if arg == 0
                else bytes([0, 0, 0, 7, 0, 0]),
            }.get(op, bytes(6))
        if op == 0x43:
            self.config = arg == 1                 # after the answer is built
        return bytes(reply[:length]).ljust(length, b"\0")


class Card:
    """An 8 MB card: 16384 pages of 512 bytes, each followed by its 16-byte
    spare area, stored the way the card image files are (docs/analysis/55
    §0.1). No error-correcting code is computed, since `MCMAN` compares none.
    """

    PAGE, SPARE, PAGES, PER_BLOCK = 512, 16, 16384, 16
    RECORD = PAGE + SPARE

    def __init__(self, image: bytes | None = None) -> None:
        size = self.RECORD * self.PAGES
        self.image = bytearray(image if image is not None else b"\xff" * size)
        if len(self.image) != size:
            raise SystemExit(f"card image is {len(self.image)} bytes, "
                             f"want {size}")
        self.terminator = 0x66                     # until the first reset
        self.cursor = 0
        self.commands: list[int] = []

    def respond(self, command: bytes, length: int) -> bytes:
        op = command[1]
        self.commands.append(op)
        term = self.terminator

        def ack(n: int) -> bytearray:
            return bytearray(n - 2) + bytes([0x2B, term])

        if op in (0x11, 0x12, 0x81, 0x82):
            reply = ack(4)
        elif op == 0xF3:
            self.terminator = 0x55
            reply = bytearray([0, 0, 0, 0x2B, 0x55])
        elif op in (0x21, 0x22, 0x23):
            self.cursor = int.from_bytes(command[2:6], "little") * self.RECORD
            reply = ack(9)
        elif op == 0x26:
            spec = (self.PAGE.to_bytes(2, "little")
                    + self.PER_BLOCK.to_bytes(2, "little")
                    + self.PAGES.to_bytes(4, "little"))
            xor = 0
            for byte in spec:
                xor ^= byte
            reply = bytearray([0, 0, 0x2B]) + spec + bytes([xor, term])
        elif op == 0x27:
            self.terminator = command[2]
            reply = bytearray([0, 0, 0, 0x2B, self.terminator])
        elif op == 0x28:
            reply = bytearray([0, 0, 0x2B, term, term])
        elif op == 0x43:
            size = command[2]
            data = self.image[self.cursor:self.cursor + size]
            self.cursor += size
            xor = 0
            for byte in data:
                xor ^= byte
            reply = bytearray([0, 0, 0, 0x2B]) + data + bytes([xor, term])
        else:
            reply = ack(max(length, 4))
        return bytes(reply[:length]).ljust(length, b"\0")


class Frame(NamedTuple):
    """One sub-transfer as the interface carried it."""
    port: int
    regdata: int                                   # its SEND3 word
    port_ctrl1: int                                # that port's SEND1 word
    command: bytes
    reply: bytes


class Machine(fsvcheck.Machine):
    """The IOP bus with the serial interface and the SIF's sending channel."""

    def __init__(self, rom: bytes, pad: Pad | None = None,
                 card: Card | None = None) -> None:
        super().__init__(rom)
        self.devices = {0: pad, 2: card}
        self.fifo_in = bytearray()
        self.fifo_out = bytearray()
        self.transfers: list[Frame] = []
        self.ee = bytearray(EE_RAM)
        self.pushed: list[tuple[int, bytes]] = []  # (EE address, bytes)

    # -- the interface ---------------------------------------------------------

    def read(self, addr: int, size: int) -> int:
        phys = addr & 0x1FFFFFFF
        if phys == DATA_IN:
            return self.fifo_out.pop(0) if self.fifo_out else 0
        if phys == RECV2:
            return RECV2_OK
        return super().read(addr, size)

    def write(self, addr: int, size: int, value: int, pc: int) -> None:
        phys = addr & 0x1FFFFFFF
        if phys == DATA_OUT:
            self.fifo_in.append(value & 0xFF)
            return
        if phys == ISTAT:
            self.io[ISTAT] = self.io.get(ISTAT, 0) & ~value
            return
        if phys == CTRL:
            if value & CTRL_RESET and not value & CTRL_START:
                self.fifo_in.clear()
                self.fifo_out.clear()
            self.io[CTRL] = value & ~CTRL_START
            if value & CTRL_START:
                self.transfer()
            return
        super().write(addr, size, value, pc)
        if phys == SIF0 + 8 and value & DMA_START:
            self.sendToEe()

    def _channel(self, base: int):
        """A started DMA channel's (address, block bytes), or None."""
        if not self.io.get(base + 8, 0) & DMA_START:
            return None
        bcr = self.io.get(base + 4, 0)
        return self.io.get(base, 0) & 0x1FFFFF, (bcr & 0xFFFF) * 4

    def transfer(self) -> None:
        dma_in = self._channel(DMA_SIO2_IN)
        dma_out = self._channel(DMA_SIO2_OUT)
        taken = 0
        recv1 = RECV1_PRESENT
        self.fifo_out.clear()
        for index, at in enumerate(range(SIO2, SEND3_END, 4)):
            slot = self.io.get(at, 0)
            if slot == 0:
                break
            port = slot & 3
            in_len, out_len = (slot >> 8) & 0x1FF, (slot >> 18) & 0x1FF
            if dma_in is not None:
                start = dma_in[0] + index * dma_in[1]
                command = bytes(self.ram[start:start + in_len])
            else:
                command = bytes(self.fifo_in[taken:taken + in_len])
                taken += in_len
            device = self.devices.get(port)
            wanted = 0x01 if port < 2 else 0x81
            if device is not None and command[:1] == bytes([wanted]):
                reply = device.respond(command, out_len)
            else:
                reply = b"\xff" * out_len
                recv1 = RECV1_ABSENT
            self.transfers.append(Frame(port, slot,
                                        self.io.get(SIO2 + 0x40 + 8 * port, 0),
                                        command, reply))
            if dma_out is not None:
                start = dma_out[0] + index * dma_out[1]
                self.ram[start:start + out_len] = reply
            else:
                self.fifo_out += reply
        self.fifo_in.clear()
        for base in (DMA_SIO2_IN, DMA_SIO2_OUT):
            self.io[base + 8] = self.io.get(base + 8, 0) & ~DMA_START
        self.io[RECV1] = recv1
        self.io[ISTAT] = self.io.get(ISTAT, 0) | 1
        self.raiseIrq(IRQ_SIO2)

    # -- SIF0 --------------------------------------------------------------------

    def sendToEe(self) -> None:
        """Walk the send blocks at TADR, copy each run into EE memory at the
        address its tag names, and raise the channel's completion."""
        tadr = self.io.get(SIF0 + 0xC, 0) & 0x1FFFFF
        for _ in range(64):
            header = int.from_bytes(self.ram[tadr:tadr + 4], "little")
            words = int.from_bytes(self.ram[tadr + 4:tadr + 8], "little")
            dest = int.from_bytes(self.ram[tadr + 12:tadr + 16], "little")
            source = header & SIF0_ADDRESS & 0x1FFFFF
            data = bytes(self.ram[source:source + words * 4])
            dest &= 0x1FFFFFF
            self.ee[dest:dest + len(data)] = data
            self.pushed.append((dest, data))
            tadr += 16
            if header & SIF0_TAG_END:
                break
        else:
            raise SystemExit("SIF0 send blocks ran past 64 without an end")
        self.io[SIF0 + 8] = self.io.get(SIF0 + 8, 0) & ~DMA_START
        dicr2 = self.io.get(DICR2, 0)
        if dicr2 & SIF0_ENABLE and self.io.get(DICR, 0) & DICR_MASTER:
            self.io[DICR2] = dicr2 | SIF0_FLAG
            self.raiseIrq(iopsim.IRQ_DMA)


# -- running modules ---------------------------------------------------------------


class Exports:
    """Export tables by tag, scanned once: a RAM scan per lookup is seconds."""

    def __init__(self, bus) -> None:
        self.bus = bus
        self.tables: dict[str, int] = {}

    def rescan(self) -> None:
        for at, tag, _version, _flags in iopsim.scanLibraries(self.bus)[0]:
            self.tables[tag] = at                  # the newest generation wins

    def __call__(self, tag: str, ordinal: int) -> int:
        if tag not in self.tables:
            self.rescan()
        if tag not in self.tables:
            raise SystemExit(f"{tag}: not registered")
        at = self.tables[tag] + 0x14 + 4 * ordinal
        return int.from_bytes(self.bus.ram[at:at + 4], "little")


# The IOP's scratchpad: nothing in the image uses it, so it can hold the
# stack of the one call made before the harness has a stack of its own.
BOOTSTRAP_STACK = 0x1F8003F0
STACK_BYTES = 0x4000


class Idle:
    """Calls made from the thread that is running when the boot ends.

    That is the idle thread, whose stack is 0x200 bytes: `scmdcheck.call`
    runs a routine on whatever `$sp` it finds, and a module load that deep
    writes over the thread manager's own records below it. So every call
    here runs on a stack of the harness's.
    """

    def __init__(self, cpu, exports: Exports) -> None:
        self.cpu = cpu
        self.stack = BOOTSTRAP_STACK
        base = self(exports("sysmem", 4), (0, STACK_BYTES, 0))
        self.stack = base + STACK_BYTES - 16

    def __call__(self, entry: int, args, steps: int = 2_000_000) -> int:
        saved = self.cpu.r[29]
        self.cpu.r[29] = self.stack
        try:
            return scmdcheck.call(self.cpu, entry, args, steps)
        finally:
            self.cpu.r[29] = saved


def boot(image: pathlib.Path, pad: Pad | None = None, card: Card | None = None,
         modules: tuple[str, ...] = (), steps: int = 1_000_000):
    """Boot to the idle thread, then load `modules` from rom0: in order."""
    bus = Machine(image.read_bytes(), pad, card)
    cpu = iopsim.Cpu(bus)
    while cpu.steps < steps and cpu.stop_reason is None:
        cpu.step()
    # Everything below borrows the running thread, which must be the idle
    # loop: two addresses, the branch and its slot. A boot that has grown past
    # `steps` would otherwise hand a live module's thread to the harness.
    seen = set()
    for _ in range(64):
        if cpu.stop_reason is not None:
            break
        cpu.step()
        seen.add(cpu.pc)
    if cpu.stop_reason is not None:
        raise SystemExit(f"boot stopped: {cpu.stop_reason}")
    if len(seen) > 2:
        raise SystemExit(f"the boot is still running after {steps} steps "
                         f"(pc {cpu.pc:#010x}); raise the step count")
    exports = Exports(bus)
    idle = Idle(cpu, exports)
    load = exports("modload", 7)                   # LoadStartModule
    path = idle(exports("sysmem", 4), (0, 0x40, 0))
    for name in modules:
        text = f"rom0:{name}".encode() + b"\0"
        bus.ram[path:path + len(text)] = text
        result = path + 0x3C
        module = idle(load, (path, 0, 0, result), steps=20_000_000)
        started = int.from_bytes(bus.ram[result:result + 4], "little")
        if module & 0x80000000 or started != 0:
            raise SystemExit(f"rom0:{name}: LoadStartModule answered "
                             f"{module:#x}, entry {started:#x}")
    exports.rescan()
    return bus, cpu, exports, idle


def _i(op: int, rs: int, rt: int, imm: int) -> int:
    return (op << 26) | (rs << 21) | (rt << 16) | (imm & 0xFFFF)


def _r(rs: int, rt: int, rd: int, fn: int) -> int:
    return (rs << 21) | (rt << 16) | (rd << 11) | fn


class Runner:
    """Calls into the IOP from a thread of the harness's own.

    The thread sleeps; a call writes the routine and its arguments into the
    thread's block, wakes it, and steps the machine until the thread says it
    is done. Whatever the routine waits on -- an event flag, an interrupt --
    gets the scheduler and the idle thread in the meantime, exactly as it
    would on the machine. `tick` runs every `slice` steps while waiting, which
    is where a caller raises the interrupts its hardware would.
    """

    ENTRY, ARGS, RESULT, STATE, SLEEP = 0x00, 0x04, 0x14, 0x18, 0x1C
    CODE = 0x40
    PENDING, DONE = 1, 2
    PRIORITY = 0x10
    STACK = 0x800

    def __init__(self, bus, cpu, exports: Exports, idle: Idle) -> None:
        self.bus, self.cpu, self.idle = bus, cpu, idle
        self.block = idle(exports("sysmem", 4), (0, 0x100, 0))
        s0, a0, t0, t9, v0, ra = 16, 4, 8, 25, 2, 31
        lw, sw, addiu, beq = 0x23, 0x2B, 0x09, 0x04
        code = [
            _r(a0, 0, s0, 0x21),                   # s0 = the block
            _i(lw, s0, t9, self.SLEEP),            # loop: SleepThread()
            _r(t9, 0, ra, 0x09),
            0,
            _i(lw, s0, t9, self.ENTRY),
            *[_i(lw, s0, a0 + k, self.ARGS + 4 * k) for k in range(4)],
            _r(t9, 0, ra, 0x09),
            0,
            _i(sw, s0, v0, self.RESULT),
            _i(addiu, 0, t0, self.DONE),
            _i(beq, 0, 0, -13),                    # back to the sleep
            _i(sw, s0, t0, self.STATE),
        ]
        for k, instruction in enumerate(code):
            self._put(self.CODE + 4 * k, instruction)
        self._put(self.SLEEP, exports("thbase", 24))
        params = self.block + 0x20
        for k, value in enumerate((0x02000000, 0, self.block + self.CODE,
                                   self.STACK, self.PRIORITY)):
            bus.ram[params + 4 * k:params + 4 * k + 4] = value.to_bytes(4, "little")
        self.thread = idle(exports("thbase", 4), (params,))
        if self.thread & 0x80000000:
            raise SystemExit(f"harness thread: CreateThread {self.thread:#x}")
        idle(exports("thbase", 6), (self.thread, self.block))
        self.wakeup = exports("thbase", 25)

    def _put(self, offset: int, value: int) -> None:
        at = self.block + offset
        self.bus.ram[at:at + 4] = (value & 0xFFFFFFFF).to_bytes(4, "little")

    def _get(self, offset: int) -> int:
        at = self.block + offset
        return int.from_bytes(self.bus.ram[at:at + 4], "little")

    def call(self, entry: int, args=(), steps: int = 5_000_000,
             tick=None, slice_: int = 20_000) -> int:
        self._put(self.ENTRY, entry)
        for k in range(4):
            self._put(self.ARGS + 4 * k, args[k] if k < len(args) else 0)
        self._put(self.STATE, self.PENDING)
        self.idle(self.wakeup, (self.thread,))
        taken = 0
        while self._get(self.STATE) != self.DONE:
            if taken >= steps or self.cpu.stop_reason is not None:
                raise SystemExit(f"call to {entry:#010x} did not finish in "
                                 f"{taken} steps (pc {self.cpu.pc:#010x}, "
                                 f"{self.cpu.stop_reason})")
            self.cpu.step()
            taken += 1
            if tick is not None and taken % slice_ == 0:
                tick()
        return self._get(self.RESULT)


def run(cpu, steps: int) -> None:
    """Let the machine run on its own: the idle thread, and whatever the
    interrupts raised since wake."""
    for _ in range(steps):
        cpu.step()
        if cpu.stop_reason is not None:
            raise SystemExit(f"stopped: {cpu.stop_reason}")
