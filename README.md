# PS2BiosRebuild

A reimplementation of the PlayStation 2 BIOS, written from a specification
derived by analysing retail ROM images. The target is a 4 MiB image that an
emulator accepts in place of a retail BIOS and boots software with.

Status: **the image boots software: an independently built program runs on it, on PCSX2 and PS2e.**
It builds from source, its IOP boots a kernel of its own — exceptions,
interrupts, threads, files, a module loader — its EE comes up on our own
kernel, the two meet across the SIF, and a program built with the PS2SDK
toolchain runs to its end on it: threads, semaphores, `SifInitRpc`, and
`SifLoadModule("rom0:SIO2MAN")` answering a module loaded from the archive.
What is thin is depth: twelve of the boot list's twenty-nine modules exist,
sixty-eight of the 125 syscall slots are served, and no disc is read yet.

Behind that, both CPUs are fully surveyed — the archive format, the boot block,
all twenty-nine modules of the IOP boot list, and the EE kernel down to the
arguments of each of its 125 syscalls — and five specifications are written,
each with a gate that has been tested in both directions: an archive built from
`docs/spec/01-rom-archive.md` reproduces both reference images byte for byte,
every IRX module passes `tools/irxinfo.py --check`, and `tools/iopsim.py`,
`tools/eesim.py` and `tools/ps2sim.py` boot the IOP, the EE, and the two
against each other. [`docs/project-state.md`](docs/project-state.md) is the
working document; [`docs/implementation.md`](docs/implementation.md) is the
output side.

The method is the same at every step: observations from the reference images go
into `docs/analysis/` with the command that reproduces each claim, behavioural
specifications distilled from them go into `docs/spec/`, and the implementation
is written from the specifications. [`docs/clean-room-policy.md`](docs/clean-room-policy.md) states
the rules — and their current limits — honestly.

## Requirements

| Tool | Version used |
| --- | --- |
| Python | 3.11+ |
| CMake | 3.28+ |
| Ninja | any |
| LLVM (clang, ld.lld, llvm-objcopy) | 22 |

No cross-gcc is needed: clang assembles MIPS for both processors.

```sh
cmake -B build -G Ninja -DCMAKE_TOOLCHAIN_FILE=cmake/toolchain-mipsel-ps2.cmake
ninja -C build          # build/rom.bin
ninja -C build check    # judge it against docs/spec/
```

## Tooling

Reference images go in `assets/` (gitignored — see
[`docs/clean-room-policy.md`](docs/clean-room-policy.md)). Extracted contents
must also stay outside the repository.

| Tool | Purpose |
| --- | --- |
| `tools/romdir.py` | Parse the ROM's ROMDIR file table: list, extract, decode ROMVER/EXTINFO, diff two images. |
| `tools/mkromdir.py` | Build a ROM archive from a manifest, per `docs/spec/01-rom-archive.md`. |
| `tools/irxinfo.py` | Inspect an extracted IOP module: `.iopmod` metadata, library tables, export ordinals. |
| `tools/romdis.py` | Disassemble a raw image or module, for either CPU, at a chosen address. |
| `tools/iopsim.py` | Boot an image's IOP side on a simulated R3000 and judge it against `docs/spec/`. |
| `tools/eeksys.py` | Report or check the EE kernel's exception and syscall tables. |
| `tools/eeabi.py` | Infer each EE syscall's arguments and return value, and check them against `docs/spec/05-ee-syscall-abi.md`. |
| `tools/eesim.py` | Boot an image's EE side on a simulated R5900, call its syscalls, and judge both against `docs/spec/`. |
| `tools/ps2sim.py` | Boot both CPUs together across a modelled SIF, so each stops waiting for the other. |
| `tools/mkromver.py` | Write the archive's ROMVER file. |
| `tools/mkirx.py` | Turn a linked ELF into an IOP module, per `docs/spec/02-module-abi.md`. |
| `tools/imgcheck.py` | Judge our own built image at the depth the build has reached. |

```sh
# what the archive holds, with computed offsets
python3 tools/romdir.py assets/SCPH-50000.bin --list

# identify an image
python3 tools/romdir.py assets/SCPH-50000.bin --romver

# per-file metadata
python3 tools/romdir.py assets/SCPH-50000.bin --extinfo SYSMEM

# what changed between two models
python3 tools/romdir.py assets/SCPH-50000.bin --compare assets/SCPH-70000.bin

# build an archive from a manifest
python3 tools/mkromdir.py manifest.txt -o out.bin --size 0x400000 --list
```

Modules are analysed after extracting them (to a directory outside the
repository), then inspected and disassembled:

```sh
python3 tools/romdir.py assets/SCPH-50000.bin --extract <outdir>
python3 tools/irxinfo.py <outdir>/SYSMEM --exports
python3 tools/irxinfo.py <outdir>/SYSMEM --dump-load <outdir>/SYSMEM.text
python3 tools/romdis.py <outdir>/SYSMEM.text --cpu iop --vma 0 --range 0x60 0xd8
```

The IOP side of an image can be booted and judged without any emulator:

```sh
python3 tools/iopsim.py assets/SCPH-50000.bin           # report the boot
python3 tools/iopsim.py assets/SCPH-50000.bin --check   # judge it, exit 1 on failure
```

The EE kernel is read out of the archive and judged against its two
specifications:

```sh
python3 tools/romdir.py assets/SCPH-50000.bin --extract <outdir>
python3 tools/eeksys.py <outdir>/KERNEL --check   # tables and vectors, spec/04
python3 tools/eeabi.py  <outdir>/KERNEL --check   # syscall signatures, spec/05
python3 tools/eeabi.py  <outdir>/KERNEL --slot 0x18   # one slot, in detail
```

The EE side can also be booted, which needs no extraction — it reaches the
kernel, prints what the kernel prints, and can call individual syscalls:

```sh
python3 tools/eesim.py assets/SCPH-50000.bin            # report the boot
python3 tools/eesim.py assets/SCPH-50000.bin --check    # judge it, exit 1 on failure
python3 tools/eesim.py assets/SCPH-50000.bin --syscall 0x14 3
```

Run against each other, the two simulators unblock one another: the IOP boot
runs to completion, tears down its last one-shot module, and data moves between
the two processors over the SIF.

```sh
python3 tools/ps2sim.py assets/SCPH-50000.bin            # report the joint boot
python3 tools/ps2sim.py assets/SCPH-50000.bin --check    # judge it
python3 tools/ps2sim.py assets/SCPH-50000.bin --traffic  # the SIF conversation
```

## Layout

```
assets/                 reference ROM images (not committed)
docs/project-state.md   start here: status, method, next steps
docs/analysis/          observations from the reference images, with repro commands
docs/spec/              behavioural specifications - the input to the build
docs/clean-room-policy.md
tools/                  host-side analysis tooling
```

```
src/boot/               the boot block and the memory-controller bring-up
src/kernel/             the EE kernel
src/link/               one link script per component
src/rom/                the archive manifest and its EXTINFO sources
cmake/                  the LLVM toolchain file
```

## Target notes

The PS2 is a two-CPU machine and its BIOS serves both:

- The **EE** (Emotion Engine, MIPS R5900) runs the kernel (`KERNEL` in the
  archive) and the OSD.
- The **IOP** (I/O processor, a PS1-class R3000 derivative) runs a modular
  kernel: ~90 relocatable ELF modules stored as individual files in the ROM,
  loaded in the order a text file (`IOPBTCONF`) dictates.

So unlike the PS1 ROM — one monolithic kernel — this ROM is a file archive,
and the reimplementation is correspondingly per-file:
[`docs/analysis/01-rom-layout.md`](docs/analysis/01-rom-layout.md) documents
the archive format itself.

## Emulator notes

The image is developed against two emulators, PS2e and PCSX2. PS2e is the one
that decides whether something is finished: a behaviour that works there is
treated as done, and a failure seen only on PCSX2 is recorded here instead of
being worked around in the image. Both entries below are therefore
PCSX2-specific, and neither is a defect in the ROM.

- **No SIO2 transfer completes when its command bytes are written through the
  data register.** The controller driver pushes a record every vertical blank
  and the frame counter advances, but the status register reads zero, the
  reply is all zeros, and the control register's start bit reads back still
  set — the transfer never ran. The same image and the same serial module
  drive the memory card over the DMA path on that emulator without trouble, and
  PS2e completes both paths. The reference shell reaches SIO2 by DMA, so retail
  software never asked this path of an emulator.
- **The IOP's DMA busy bit never clears.** No longer waited on anywhere, since
  the IOP's drivers take the channel's interrupt instead; the cause is still
  unknown.

Both are written up with their measurements in
[`docs/project-state.md`](docs/project-state.md) §7.

## Documentation index

- [`docs/project-state.md`](docs/project-state.md) — where the work stands,
  how it is done, what is next. The handover document, kept current.
- `docs/analysis/NN-*.md` — observations from the reference images, every
  claim naming the command that reproduces it.
- `docs/spec/NN-*.md` — behavioural specifications with numbered requirement
  IDs (`ARC-1`, `ARC-6b`, …), the input to the implementation.
- [`docs/implementation.md`](docs/implementation.md) — how the image is built,
  what it does so far, and every deviation from the reference with its reason.
- [`docs/clean-room-policy.md`](docs/clean-room-policy.md) — what is and is
  not enforced, and why the "clean room" label is not yet accurate.

## License

[Zero-Clause BSD](LICENSE) (0BSD) — public-domain-equivalent: use, copy,
modify and distribute for any purpose, with no attribution requirement and no
warranty.

One third-party file is bundled: the OSD's font, M+ BITMAP FONTS
`mplus_f12r.bdf`, under `third_party/fonts/`. Its licence grants the same
freedoms and attaches no conditions at all;
[`licenses/mplus`](licenses/mplus) keeps the notice and the provenance anyway,
so that where the font came from stays checkable.
