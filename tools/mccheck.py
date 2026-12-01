#!/usr/bin/env python3
"""Judge MCMAN and MCSERV over SIO2MAN against a modelled interface and card.

    python3 tools/mccheck.py build/bios.bin
    python3 tools/mccheck.py build/bios.bin --card <card image>

`docs/spec/06-iop-kernel.md` IOP-15 asks one question from the EE -- is a
formatted card in the slot, and what is in its root directory -- and answers
it through the first client in the archive of the serial module's DMA path.
None of the three modules is on the boot list, so without this they are
judged by emulators only.

So: boot the image under `tools/iopsim.py`, load the three modules from
`rom0:`, and call the service's dispatcher from a thread with
`tools/sio2sim.py`'s interface and a card on the bus. The card is built here
from `docs/analysis/55` §0.1's layout, with what a driver can get wrong
silently placed on purpose: the root's clusters are not consecutive, so a
walk that steps to the next cluster instead of following the table reads the
wrong entry; one slot inside the root's length is not in use; and the slot
after the length reads as every bit set, which passes a one-bit in-use test.
The card also carries a full allocation table, laid out the way the real
formatter leaves it -- a count needs something to count.

What the driver lists is compared with what this file's own reader finds on
the same image, field by field, and the reader is the part that can be
pointed at a real card with `--card`. Also checked: the batch shape IOP-15d
fixes, the ladder's codes for a formatted card, an unformatted one and an
empty slot (IOP-15c), that a second question about the same card costs the
two batches the ladder's short-circuit promises, and IOP-15j's free-cluster
count against the builder's own tally, this file's reader, and (on a real
image with `--card`) the two agreeing with each other only.
"""

from __future__ import annotations

import argparse
import pathlib
import sys

sys.path.insert(0, "tools")

import fsvcheck  # noqa: E402
import sio2sim  # noqa: E402

SID = 0x80000400
FNO_GET_DIR, FNO_SLOT_INFO = 0x76, 0x78
RECORD = 0x40
EE_SLOT_RECORD, EE_LISTING = 0x00180000, 0x00200000

SAME_CARD, CARD_CHANGED, NOT_FORMATTED = 0, -1, -2

SERIAL_PORT = 2                         # IOP-15b: the caller's port 0
PORT_CTRL1 = 0xFF020405
BLOCK = 0x24 * 4                        # IOP-15d

# docs/analysis/55 §0.1.
PAGE, RECORD_BYTES = 512, 528
PAGES_PER_CLUSTER, PAGES_PER_BLOCK = 2, 16
CLUSTER = PAGE * PAGES_PER_CLUSTER
ENTRIES_PER_CLUSTER = CLUSTER // 4        # R+0x158, the driver's kEntriesPerCluster
CLUSTERS = 8192                           # superblock +0x30
FIRST_CLUSTER, INDIRECT, TABLE = 41, 8, 9
ENTRY = 512
IN_USE, DIRECTORY = 0x8000, 0x0020
END = 0xFFFFFFFF

# IOP-15j's walk. BOUND is the mount's own scan, not superblock +0x38 (which
# reads 8135 on both real images): the gap between the two is entries the
# real formatter already marked free, so a driver on the wrong bound counts
# them and this builder has to leave that gap in place to catch it.
BOUND = min(CLUSTERS // 1000 * 1000 + 1, CLUSTERS - FIRST_CLUSTER)
FORMATTED_ENTRIES = 8135                  # measured on both images; not the bound
TABLE_CLUSTERS = 32
FREE = 0x7FFFFFFF


def le32(data, at: int) -> int:
    return int.from_bytes(data[at:at + 4], "little")


# -- the card, both ways ---------------------------------------------------------


def readCluster(image: bytes, absolute: int) -> bytes:
    pages = [absolute * PAGES_PER_CLUSTER + k for k in range(PAGES_PER_CLUSTER)]
    return b"".join(image[p * RECORD_BYTES:p * RECORD_BYTES + PAGE]
                    for p in pages)


def tableEntry(image: bytes, n: int) -> int:
    """Allocation-table entry `n`, by the two indirections the reference's
    chain walk and its free-cluster walk both use: the superblock's indirect
    list at +0x50 indexed by `n / (per * per)`, that cluster read to give the
    table cluster indexed by `(n / per) % per`, and the entry at `n % per`."""
    superblock = image[:PAGE]
    indirect = [le32(superblock, 0x50 + 4 * k) for k in range(8)]
    per = ENTRIES_PER_CLUSTER
    tables = readCluster(image, indirect[n // (per * per)])
    table = readCluster(image, le32(tables, (n // per) % per * 4))
    return le32(table, n % per * 4)


def freeClusters(image: bytes) -> int:
    """IOP-15j's walk, done off the image itself: entries with bit 31 clear
    over [0, BOUND). Not an oracle for the driver's own answer -- it shares
    the driver's bound and bit test -- but it judges the indirections and the
    test against a real card's layout, the way walkRoot judges the chain
    walk."""
    return sum(1 for n in range(BOUND) if not tableEntry(image, n) & 0x80000000)


def walkRoot(image: bytes) -> list[bytes]:
    """Every in-use entry of the root after the two conventional ones, read
    straight off the image: page 0's fields, the two-level table, and the
    root's own length as the bound (docs/analysis/55 §0.1)."""
    superblock = image[:PAGE]
    first = le32(superblock, 0x34)

    def successor(cluster: int) -> int | None:
        entry = tableEntry(image, cluster)
        if entry == END or not entry & 0x80000000:
            return None
        return entry & 0x7FFFFFFF

    chain = [0]
    root = readCluster(image, first)
    length = le32(root, 4)
    while len(chain) * (CLUSTER // ENTRY) < length:
        following = successor(chain[-1])
        if following is None:
            raise SystemExit("the root's chain ends before its length")
        chain.append(following)
    entries = []
    for index in range(2, length):
        cluster = readCluster(image, first + chain[index // 2])
        entry = cluster[index % 2 * ENTRY:(index % 2 + 1) * ENTRY]
        if le32(entry, 0) & IN_USE:
            entries.append(entry)
    return entries


def listingOf(entry: bytes) -> bytes:
    """IOP-15g's 0x40-byte record for one directory entry."""
    return (entry[0x08:0x10] + entry[0x18:0x20] + entry[0x04:0x08]
            + entry[0x00:0x02] + entry[0x02:0x04] + entry[0x20:0x24]
            + bytes(4) + entry[0x40:0x60])


def directoryEntry(name: bytes, mode: int, length: int, cluster: int,
                   slot: int, attributes: int = 0, stamp: int = 0) -> bytes:
    entry = bytearray(ENTRY)
    entry[0x00:0x04] = mode.to_bytes(4, "little")
    entry[0x04:0x08] = length.to_bytes(4, "little")
    entry[0x08:0x10] = bytes([0, 1 + stamp, 2, 3, 4, 5]) + (2026).to_bytes(2, "little")
    entry[0x10:0x14] = cluster.to_bytes(4, "little")
    entry[0x14:0x18] = slot.to_bytes(4, "little")
    entry[0x18:0x20] = bytes([0, 6 + stamp, 7, 8, 9, 10]) + (2026).to_bytes(2, "little")
    entry[0x20:0x24] = attributes.to_bytes(4, "little")
    entry[0x40:0x40 + len(name)] = name
    return bytes(entry)


def allocatedOn(saves: list[tuple[bytes, int]], root_chain: list[int]) -> int:
    """How many clusters a card built by buildCard has actually allocated:
    the root's own chain plus one cluster per save entry the builder writes,
    counting the slot whose in-use bit is clear -- the builder still writes
    that cluster, so it is still allocated."""
    return len(root_chain) + len(saves)


def buildCard(saves: list[tuple[bytes, int]], root_chain: list[int]) -> bytearray:
    """A formatted card whose root holds `saves` (a name, and 0 for a slot
    not in use) over the relative clusters `root_chain`, in that order. The
    allocation table is laid down the way the real formatter leaves it: free
    markers out to FORMATTED_ENTRIES, erased flash beyond that, so a driver
    walking the wrong bound is caught by this file's own reader."""
    image = bytearray(b"\xff" * RECORD_BYTES * 16384)

    def putCluster(absolute: int, data: bytes) -> None:
        for k in range(PAGES_PER_CLUSTER):
            at = (absolute * PAGES_PER_CLUSTER + k) * RECORD_BYTES
            image[at:at + PAGE] = data[k * PAGE:(k + 1) * PAGE]

    # Only the part of the identifier the driver compares; the rest of the
    # card's own string stays out of the tree (docs/clean-room-policy.md §3).
    superblock = bytearray(PAGE)
    superblock[0:8] = b"Sony PS2"
    superblock[0x28:0x2a] = PAGE.to_bytes(2, "little")
    superblock[0x2a:0x2c] = PAGES_PER_CLUSTER.to_bytes(2, "little")
    superblock[0x2c:0x2e] = PAGES_PER_BLOCK.to_bytes(2, "little")
    superblock[0x30:0x34] = CLUSTERS.to_bytes(4, "little")
    superblock[0x34:0x38] = FIRST_CLUSTER.to_bytes(4, "little")
    superblock[0x38:0x3c] = (8135).to_bytes(4, "little")
    superblock[0x40:0x48] = (1023).to_bytes(4, "little") + (1022).to_bytes(4, "little")
    superblock[0x50:0x54] = INDIRECT.to_bytes(4, "little")
    image[0:PAGE] = superblock

    # The real formatter's own layout: free out to FORMATTED_ENTRIES, erased
    # flash past it. Allocated clusters (the root's chain, each save) are
    # marked over that default afterwards.
    fat = ([FREE] * FORMATTED_ENTRIES
           + [END] * (TABLE_CLUSTERS * ENTRIES_PER_CLUSTER - FORMATTED_ENTRIES))
    for here, following in zip(root_chain, root_chain[1:]):
        fat[here] = 0x80000000 | following
    fat[root_chain[-1]] = END
    save_clusters = [c for c in range(1, 64) if c not in root_chain]
    entries = [directoryEntry(b".", IN_USE | DIRECTORY | 0x407, 2 + len(saves), 0, 0),
               directoryEntry(b"..", IN_USE | DIRECTORY | 0x407, 0, 0, 0)]
    for index, (name, in_use) in enumerate(saves):
        cluster = save_clusters[index]
        mode = (IN_USE if in_use else 0) | DIRECTORY | 0x407
        entries.append(directoryEntry(name, mode, 2, cluster, 2 + index,
                                      attributes=0x10 * (index + 1),
                                      stamp=index))
        putCluster(FIRST_CLUSTER + cluster,
                   directoryEntry(b".", IN_USE | DIRECTORY, 2, 0, 2 + index)
                   + directoryEntry(b"..", IN_USE | DIRECTORY, 0, 0, 0))
        fat[cluster] = END       # allocated, whether or not the save is in use
    for position, relative in enumerate(root_chain):
        pair = entries[2 * position:2 * position + 2]
        data = b"".join(pair).ljust(CLUSTER, b"\xff")
        putCluster(FIRST_CLUSTER + relative, data)

    indirect = bytearray(b"\0" * CLUSTER)
    for k in range(TABLE_CLUSTERS):
        indirect[4 * k:4 * k + 4] = (TABLE + k).to_bytes(4, "little")
        slice_ = fat[k * ENTRIES_PER_CLUSTER:(k + 1) * ENTRIES_PER_CLUSTER]
        putCluster(TABLE + k, b"".join(v.to_bytes(4, "little") for v in slice_))
    putCluster(INDIRECT, bytes(indirect))
    return image


# -- the service -----------------------------------------------------------------


class Service:
    def __init__(self, image: pathlib.Path, card: sio2sim.Card | None) -> None:
        self.bus, self.cpu, exports = sio2sim.boot(
            image, card=card, modules=("SIO2MAN", "MCMAN", "MCSERV"))
        sio2sim.run(self.cpu, 300_000)
        server = fsvcheck.findServer(self.bus, SID)
        self.dispatch = le32(self.bus.ram, server + 4)
        self.request = le32(self.bus.ram, server + 8)
        self.runner = sio2sim.Runner(self.bus, self.cpu, exports)

    def call(self, fno: int, words: list[int], path: bytes = b"") -> int:
        packed = bytearray(0x20)
        for k, w in enumerate(words):
            packed[4 * k:4 * k + 4] = w.to_bytes(4, "little")
        if path:
            packed[0x14:0x14 + len(path)] = path
        self.bus.ram[self.request:self.request + len(packed)] = packed
        reply = self.runner.call(self.dispatch, (fno, self.request, len(packed)),
                                 steps=100_000_000)
        value = le32(self.bus.ram, reply)
        return value - (1 << 32) if value & 0x80000000 else value

    def slotInfo(self, want_free: bool = False) -> int:
        return self.call(FNO_SLOT_INFO,
                         [0, 0, 0, 1, int(want_free), 0, 0, EE_SLOT_RECORD])

    def listRoot(self, count: int = 8) -> list[bytes]:
        got = self.call(FNO_GET_DIR, [0, 0, 0, count, EE_LISTING], b"/*")
        ee = self.bus.ee
        return [bytes(ee[EE_LISTING + RECORD * k:EE_LISTING + RECORD * (k + 1)])
                for k in range(max(got, 0))]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("image", type=pathlib.Path, nargs="?",
                        default=pathlib.Path("build/bios.bin"))
    parser.add_argument("--card", type=pathlib.Path,
                        help="also list a real card image and compare it "
                             "with this file's reader")
    args = parser.parse_args()
    failures: list[str] = []

    def expect(name: str, got, want) -> None:
        ok = got == want

        def show(value) -> str:
            if isinstance(value, list) and value and isinstance(value[0], bytes) \
                    and len(value[0]) == RECORD:
                return f"{len(value)} records " + repr(names(value))
            return repr(value)
        print(f"  {'ok  ' if ok else 'FAIL'} {name}: {show(got)}"
              f"{'' if ok else f'  want {show(want)}'}")
        if not ok:
            failures.append(name)

    def names(records: list[bytes]) -> list[bytes]:
        return [r[0x20:0x40].split(b"\0")[0] for r in records]

    # -- a card with saves on it ----------------------------------------------

    saves = [(b"SAVE-ONE", 1), (b"GONE", 0), (b"SAVE-TWO", 1)]
    root_chain = [0, 5, 3]
    image = buildCard(saves, root_chain=root_chain)
    card = sio2sim.Card(image)
    service = Service(args.image, card)
    bus = service.bus
    print(f"{SID:#010x} dispatcher {service.dispatch:#010x}, "
          f"request buffer {service.request:#010x}")

    print("\nslot info on a formatted card (IOP-15c, IOP-15h):")
    expect("a card, newly mounted", service.slotInfo(), CARD_CHANGED)
    record = bytes(bus.ee[EE_SLOT_RECORD:EE_SLOT_RECORD + RECORD])
    expect("the record names this format", le32(record, 0), 2)

    print("\nthe batch (IOP-15d):")
    frames = bus.transfers
    expect("every frame on serial port 2", {f.port for f in frames}, {SERIAL_PORT})
    expect("port_ctrl1", {f.port_ctrl1 for f in frames}, {PORT_CTRL1})
    expect("regdata = port | 0x70 | len << 8 | len << 18",
           [f.regdata for f in frames if f.regdata != SERIAL_PORT | 0x70
            | (len(f.command) << 8) | (len(f.command) << 18)], [])
    expect("the ladder reset and set the terminator",
           [c for c in card.commands if c in (0xF3, 0x27)], [0xF3, 0x27])
    # The second spare block's first page, 1022 * 16: the one set-page frame
    # of the mount whose check byte is not zero.
    spare = (1022 * PAGES_PER_BLOCK).to_bytes(4, "little")
    check = spare[0] ^ spare[1] ^ spare[2] ^ spare[3]
    expect("set page carries the page and its check byte",
           [f.command[:7].hex() for f in frames
            if f.command[1] == 0x23 and f.command[2:6] == spare][:1],
           [(bytes([0x81, 0x23]) + spare + bytes([check])).hex()])
    chunk_lengths = sorted({len(f.command) for f in frames if f.command[1] == 0x43})
    expect("data chunks and the tail", chunk_lengths, [22, 134])

    print("\nthe same card again costs the short-circuit's two batches:")
    before = len(frames)
    expect("the same card", service.slotInfo(), SAME_CARD)
    expect("frames", [f.command[1] for f in bus.transfers[before:]], [0x11, 0x28])

    print("\nthe driver's free count, on the card with saves (IOP-15j):")
    # A third call on the same card, so detect still answers SAME_CARD; the
    # count rides in the record regardless.
    expect("the same card, asked for the count",
           service.slotInfo(want_free=True), SAME_CARD)
    record = bytes(bus.ee[EE_SLOT_RECORD:EE_SLOT_RECORD + RECORD])
    want_free = BOUND - allocatedOn(saves, root_chain)
    expect("free clusters, against the builder's own tally",
           le32(record, 4), want_free)
    expect("free clusters, against this file's reader",
           le32(record, 4), freeClusters(bytes(image)))

    print("\nthe root, against this file's reader (IOP-15f, IOP-15g):")
    want = [listingOf(e) for e in walkRoot(bytes(image))]
    expect("the reader itself finds the two saves in use",
           names(want), [b"SAVE-ONE", b"SAVE-TWO"])
    expect("the reader's free count on the card with saves",
           freeClusters(bytes(image)), BOUND - allocatedOn(saves, root_chain))
    empty_image = buildCard([], root_chain=[0])
    expect("the reader's free count on the empty card",
           freeClusters(bytes(empty_image)), BOUND - allocatedOn([], root_chain=[0]))
    got = service.listRoot()
    expect("the names", names(got), names(want))
    expect("the records, byte for byte", got, want)
    expect("a continuation after the end lists nothing",
           service.call(FNO_GET_DIR, [0, 0, 1, 8, EE_LISTING], b"/*"), 0)

    print("\na formatted card with nothing on it:")
    empty = Service(args.image, sio2sim.Card(empty_image))
    expect("a card, newly mounted", empty.slotInfo(), CARD_CHANGED)
    expect("no entries", empty.listRoot(), [])
    expect("the same card, asked for the count",
           empty.slotInfo(want_free=True), SAME_CARD)
    empty_record = bytes(empty.bus.ee[EE_SLOT_RECORD:EE_SLOT_RECORD + RECORD])
    empty_want_free = BOUND - allocatedOn([], root_chain=[0])
    expect("free clusters, against the builder's own tally",
           le32(empty_record, 4), empty_want_free)
    expect("free clusters, against this file's reader",
           le32(empty_record, 4), freeClusters(bytes(empty_image)))

    print("\nan erased card, and an empty slot:")
    erased = Service(args.image, sio2sim.Card())
    expect("not formatted", erased.slotInfo(), NOT_FORMATTED)
    expect("nothing listed", erased.listRoot(), [])
    # NOT_FORMATTED is below kCardChanged, so serveSlotInfo never writes the
    # count; the record's word 4 stays whatever it started as, zero.
    expect("not formatted, asked for the count",
           erased.slotInfo(want_free=True), NOT_FORMATTED)
    erased_record = bytes(erased.bus.ee[EE_SLOT_RECORD:EE_SLOT_RECORD + RECORD])
    expect("free clusters unwritten on an unformatted card",
           le32(erased_record, 4), 0)
    absent = Service(args.image, None)
    code = absent.slotInfo()
    expect(f"none of the three card answers ({code})",
           code in (SAME_CARD, CARD_CHANGED, NOT_FORMATTED), False)
    record = bytes(absent.bus.ee[EE_SLOT_RECORD:EE_SLOT_RECORD + RECORD])
    expect("the record names no card", le32(record, 0), 0)
    code = absent.slotInfo(want_free=True)
    expect(f"still none of the three, asked for the count ({code})",
           code in (SAME_CARD, CARD_CHANGED, NOT_FORMATTED), False)
    record = bytes(absent.bus.ee[EE_SLOT_RECORD:EE_SLOT_RECORD + RECORD])
    expect("free clusters unwritten on an empty slot", le32(record, 4), 0)

    if args.card is not None:
        print(f"\n{args.card}, against this file's reader:")
        data = args.card.read_bytes()
        real = Service(args.image, sio2sim.Card(data))
        code = real.slotInfo()
        expect("a formatted card", code, CARD_CHANGED)
        want = [listingOf(e) for e in walkRoot(data)]
        got = real.listRoot()
        print(f"  the reader finds {len(want)} entries")
        expect("the records, byte for byte", got, want)

        # Not an oracle for the reference's own answer -- the reader shares
        # the driver's bound and bit test -- but this judges the two
        # indirections and the top-bit test against a real card's layout,
        # the way walkRoot already judges the chain walk.
        real.slotInfo(want_free=True)
        record = bytes(real.bus.ee[EE_SLOT_RECORD:EE_SLOT_RECORD + RECORD])
        driver_free = le32(record, 4)
        reader_free = freeClusters(data)
        print(f"  the driver answers {driver_free} free, "
              f"the reader {reader_free}")
        expect("the driver against this file's reader", driver_free, reader_free)

        # The witness for the Design section's untested claim about the
        # table's tail: past +0x38 the entries read erased flash, not the
        # free marker -- the free marker sits earlier, between the bound and
        # +0x38, which is what makes a driver on +0x38 overcount.
        first, capacity = le32(data, 0x38), le32(data, 0x30)
        tail = [tableEntry(data, n) for n in range(first, capacity)]
        print(f"  past +0x38: {tail.count(END)} read 0xffffffff, "
              f"{tail.count(FREE)} read 0x7fffffff")

    print("\nall ok" if not failures
          else f"\n{len(failures)} failure(s): {', '.join(failures)}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
