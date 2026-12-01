# PS2BiosRebuild

A reimplementation of the PlayStation 2 BIOS, written from a specification
derived by analysing retail ROM images. The target is a 4 MiB image that an
emulator accepts in place of a retail BIOS and boots software with.

Status: **the image runs a retail game.** It builds from source, its IOP boots
a kernel of its own — exceptions, interrupts, threads, files, a module loader —
its EE comes up on our own kernel, and the two meet across the SIF. On top of
that it draws a screen, reads its settings out of the console's non-volatile
memory, reads a controller, lists a memory card and says how much room is left
on it, and starts what is in the disc drive. A retail title then reboots the
IOP with its own module image, which is merged over the ROM's by version, and
plays on the kernel that merge staged.

What is thin is depth. The gate prints the list on every run: 25 of the boot
list's twenty-nine modules are built, 79 of the 125 EE syscall slots do their
own work and the rest report themselves, nothing preempts a running thread on
a timer yet, and of the modules a title loads on request only the four the
archive holds exist.

Behind that, both CPUs are fully surveyed — the archive format, the boot block,
all twenty-nine modules of the IOP boot list, and the EE kernel down to the
arguments of each of its 125 syscalls — and six specifications are written,
each with a gate that has been tested in both directions: an archive built from
`docs/spec/01-rom-archive.md` reproduces both reference images byte for byte,
every IRX module passes `tools/irxinfo.py --check`, `tools/iopsim.py`,
`tools/eesim.py` and `tools/ps2sim.py` boot the IOP, the EE and the two against
each other, and the controller and memory-card drivers are judged against a
modelled serial interface rather than in an emulator.
[`docs/project-state.md`](docs/project-state.md) is the working document;
[`docs/implementation.md`](docs/implementation.md) is the output side.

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
ninja -C build          # build/bios.bin
ninja -C build check    # judge it against docs/spec/
```

`ninja -C build dist` packs that image with `LICENSE` and everything under `licenses/`
into `build/ps2bios-rebuild-<version>-<githash>.zip`. The hash is the one the OSD's
version line shows, with a trailing `+` when the tree is dirty.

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
| `tools/iopmerge.py` | Model the module merge a reboot performs, and judge it — over the reference archives, and over archives it builds itself for the cases no reference input produces. |
| `tools/sio2sim.py` | Model the serial interface, a controller and a memory card, so the drivers above them can be judged without an emulator. |
| `tools/padcheck.py` | Judge the controller driver against that model. |
| `tools/mccheck.py` | Judge the memory-card driver and its service against that model, and against a real card image with `--card`. |
| `tools/makefont.py` | Pack the OSD's bitmap font into the form the image carries. |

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
docs/implementation.md  what is built, and every deviation with its reason
docs/clean-room-policy.md
tools/                  host-side analysis tooling, and the offline gates
tests/                  programs built against the image rather than into it
```

```
src/boot/               the boot block and the memory-controller bring-up
src/kernel/             the EE kernel
src/iop/                the IOP's own modules, one file each
src/ee/                 the boot tail and the shell that runs on it
src/link/               one link script per component
src/rom/                the archive manifest and its EXTINFO sources
third_party/fonts/      the OSD's bitmap font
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

The image is developed against two emulators, PS2e and PCSX2, and PS2e is the
one that says whether something is finished. Two behaviours appear only on
PCSX2. Neither is a defect in the ROM and neither is worked around in it; they
are written down here so that anyone running the image there knows what they
are looking at.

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
