# The IOP Reboot Protocol

A retail title reboots the IOP once, mid-boot, to bring up a fresher module
set than `rom0:`'s own `IOPBTCONF` carries — a mechanism `docs/analysis/12`
already named (`REBOOT` "additionally imports `modload`, which matches the
reboot strings `10` found in `MODLOAD`") but did not trace, and
`docs/analysis/34` left the RESET_CMD handler itself as "not traced"
(`SifCmdResetData_t{header,arglen,mode,arg[80]}` was only a header-derived
shape). `docs/analysis/41` found the same mechanism named, but unreferenced,
inside `EELOAD` — the string `"rom0:UDNL rom0:EELOADCNF"`. This document reads
`REBOOT`, `UDNL` and `MODLOAD`'s reboot core directly, to settle the wire
protocol, the argument grammar, the merge rule and the hand-over precisely
enough to rebuild a `REBOOT`/`UDNL` pair and, on the EE side, whatever calls
`sceSifIopReset`.

```sh
python3 tools/romdir.py assets/SCPH-50000.bin --extract <outdir>   # outside the repo
for m in REBOOT UDNL MODLOAD IGREETING ADDDRV EELOAD; do
  python3 tools/irxinfo.py <outdir>/$m --imports
done
python3 tools/irxinfo.py <outdir>/REBOOT --dump-load <outdir>/REBOOT.text
python3 tools/romdis.py <outdir>/REBOOT.text --cpu iop --vma 0 --range 0x0 0x1e0
python3 tools/irxinfo.py <outdir>/UDNL --dump-load <outdir>/UDNL.text
python3 tools/romdis.py <outdir>/UDNL.text --cpu iop --vma 0 --range 0x16c 0x4c8
python3 tools/irxinfo.py <outdir>/MODLOAD --dump-load <outdir>/MODLOAD.text
python3 tools/romdis.py <outdir>/MODLOAD.text --cpu iop --vma 0 --range 0x1508 0x1504
```

One outside lead is used here, in the pattern `docs/analysis/24` set: a
sibling project of the same author's, `PS2e/docs/hw-notes.md`, not part of
this repository, contributed a black-box observation of the same retail
sequence (its own emulator's console/DMA trace, not disassembly). It is
marked wherever used, and this document says explicitly where its own
disassembly could and could not confirm it.

## 1. The wire protocol: `SIF_CMD_RESET_CMD`

`docs/analysis/34` §2 pinned the reserved command range as
`SIF_CMD_ID_SYSTEM | n`, `n = 3` for `RESET_CMD` — `cid = 0x80000003` — but
left its handler and body unread. `REBOOT`'s own code supplies both.

**REBOOT+0xc8 reads the packet.** This is the function registered as the
system-command callback (§2), and it is what runs directly in the SIF
dispatch path when a `cid = 0x80000003` packet arrives:

```
0xc8..0xd0:  $4 = the incoming packet
0xd0: lw $2, 0x10($4)              # arglen
0xd8: blez $2, +copy skipped
0xe4: lbu $3, 0x18($2)             # source byte i, from packet+0x18+i
0xec: sb  $3, 0x8($2)              # dest byte i, into a local buffer+8+i
      (loop while i < arglen)
0x104: lw $2, 0x14($4)             # mode
0x10c: sw $2, 0x4($5)              # dest+4 = mode
0x110: jal thevent.7($4=evflag, $5=0x400)   # SetEventFlag
```

`+0x10` sits right after a 16-byte header, `+0x14` right after that, `+0x18`
after that — which **confirms `SifCmdResetData_t`'s field layout by offset,
byte for byte**, not merely by header comment:

```
struct SifCmdResetData_t {
    SifCmdHeader_t header;  // +0x00, 16 bytes (docs/analysis/34 §2)
    u32 arglen;              // +0x10
    u32 mode;                 // +0x14
    char arg[80];               // +0x18
};
```

The handler does nothing but copy `arg[0..arglen)` and `mode` into a local
buffer and post an event flag — it runs in dispatch context and cannot
block, so it hands the real work to a thread (below).

**The RESET_CMD reboot argument is one blob, tokenised later, not by
`REBOOT`.** `arg[80]` carries the whole string —
`"rom0:UDNL rom0:EELOADCNF"` or, for a title's own reboot,
`"rom0:UDNL cdrom0:\MODULES\IOPRP310.IMG;1"` — and `REBOOT` passes it on
**verbatim** to `MODLOAD` (§2). By the time `UDNL`'s own entry point sees it,
it is already a conventional `argc`/`argv` (`UDNL`'s prologue saves `$a0` as
`argc` and `$a1` as `argv` directly), with `argv[0]` its own invocation path
and `argv[1..]` the rest of the string split on whitespace. **Where that
split happens was not isolated in this pass** — it is somewhere inside
`MODLOAD`'s syscall-12 trap or the function it calls (§2) — flagged in
Open Questions.

**Registration, not `SIFCMD`'s own entry.** `docs/analysis/34` §5 left "exact
writer of `SIF_CMD_RESET_CMD`'s handler... not located" as unresolved. It is
`REBOOT`'s own module-init code, not `SIFCMD`:

```
REBOOT+0x160: $16 = 0x3f0                       # see the caution below
REBOOT+0x168: jal sifcmd.4 ; sw $2, 0x0($16)     # result stashed at $16+0
REBOOT+0x170: $4 = 0x80000003                     # lui $4,0x8000; ori $4,$4,3
REBOOT+0x178: $5 = &REBOOT+0xc8                    # the handler above
REBOOT+0x180: jal sifcmd.10 ($4=cid, $6=$16)        # == sceSifAddCmdHandler
```

`sifcmd` ordinal 10 is called with `(cid, handler, harg)` — the same
`{handler, harg}` shape `docs/analysis/34` already found `sceSifAddCmdHandler`
uses for the dispatch tables — so **`sceSifAddCmdHandler(0x80000003,
REBOOT+0xc8, harg)`** is what makes `0x80000003` live. This runs once, from a
worker thread `REBOOT`'s module entry creates and starts (`thbase.4` =
CreateThread with `entry = REBOOT+0x128`, `thbase.6` = StartThread), not from
`REBOOT`'s residency-rule entry point itself — the entry point's only job is
to spawn that thread and return.

**Caution — a coincidental address, not BOOT-8's table.** `REBOOT+0x160`
builds `$16 = 0x3f0` as a plain link-time constant
(`lui $16,0; addiu $16,$16,0x3f0`). `spec/03` BOOT-8 also pins an absolute
IOP address `0x3F0` — the boot-parameter-table pointer `EECONF`/`SIFINIT`/
`SIFCMD`/`IGREETING` all consult. **These are almost certainly not the same
cell.** The boot block and `IOPBOOT` run in place at fixed ROM addresses, so
a literal `0x3F0` there is the real absolute address; `REBOOT` is a
relocated IRX (`spec/02` IRX-2/IRX-9's link-then-relocate model), so the same
bit pattern most likely resolves, after relocation, to `REBOOT`'s own load
address plus `0x3f0` — an offset into `REBOOT`'s own `.data`/`.bss`
(`sizes ... bss 0x60` from `irxinfo`), not the shared table. This was not
independently confirmed either way in this pass (it would need the actual
relocated load address, which needs `MODLOAD`'s or `LOADCORE`'s own
relocation step observed at run time) — flagged in Open Questions, and worth
remembering before assuming any reboot code touches BOOT-8's table.

**The event flag, and when "Get Reboot Request From EE" prints.** After
registering the handler, the same worker thread calls `thevent.10` —
`WaitEventFlag(evflag, 0x400, mode)` — on the same flag id the `0xc8` handler
signals with `SetEventFlag(evflag, 0x400)`. So the thread **blocks** right
after registering, and only after an actual `RESET_CMD` packet has arrived
and been unpacked does it print `"Get Reboot Request From EE"` (the string
sits at `REBOOT+0x3bc`, printed right after the wait returns) — the string
names a real event, not a readiness banner. `"Reboot service module.
(99/11/10)"` (`REBOOT+0x398`) prints earlier, unconditionally, right after
the thread starts (and, conditionally, a re-`sceSifInit` — `sifman.5` — if
`sifman.29`'s check says the SIF is not already up).

**SIF flags and the DMA channel are silenced, not merely handed off.**
Immediately after the wait returns, before calling into `MODLOAD`:

```
REBOOT+0x1ac: jal sifman.22 ($4 = 0x00020000)    # SIF_STAT_CMDINIT's bit value
REBOOT+0x1c4: sw $zero, 0xBF801538                # SIF1 CHCR (IOP side, KSEG1), = 0
```

`0xBF801538` is exactly the SIF1 (EE→IOP) channel's IOP-side `CHCR` mirror
`docs/analysis/34` §1 already identified (`"0xbf801528/0xbf801538 ... CHCR of
chan 9 / chan 10"`). Zeroing it stops the receiving channel outright, before
any teardown starts. This is a direct, disassembly-level confirmation of the
outside lead already carried in `docs/project-state.md` §4 ("in-flight FIFO
state must be discarded") and restated more sharply in `PS2e/docs/hw-notes.md`
(a sibling project of the same author's, not part of this repository): *"the
IOP reboots via UDNL without going through the ROM reset stub (no POST
codes). In-flight SIF FIFO state must be discarded at that point or the new
kernel's `sifcmd` handshake parses stale garbage and EELOAD retries
forever."* `sifman.22`'s exact target register was not independently
confirmed (only the argument value, `0x00020000`, matching
`SIF_STAT_CMDINIT`'s bit); if it does write `SMFLG`, BOOT-10c's asymmetric
rule (`spec/03`) means an IOP write can only *set* bits there, so this would
be REBOOT *announcing* something rather than clearing it — the clearing, if
any, is unresolved and may simply not exist (the CHCR write may be doing all
the work the outside lead describes).

**What was not found: no `0x80000003` construction anywhere in `EELOAD`.**
A raw byte scan of `EELOAD`'s full 61,840 bytes for the pattern
`03 00 00 80` (little-endian `0x80000003`), and a scan of every
`lui $x,0x8000` in its disassembly for a following `ori $x,$x,0x3`, found
**no** construction of the RESET_CMD cid anywhere in the file — nor any
reference to the `"rom0:UDNL rom0:EELOADCNF"` string at `0x8E760`
(`docs/analysis/41` §4 already noted the string is "not traced to a call
site"; this independently confirms it with two different search strategies).
Yet `PS2e/docs/hw-notes.md` (same attribution as above) reports observing
exactly this call, twice, roughly 0.7 s apart, in the middle of a boot chain
it traced as `OSDSYS ExecutePs2GameDisk → LoadExecPS2 → EELOAD (0x82000,
entered via eret) → chains rom0:PS2LOGO → LoadExecPS2(cdrom0:ELF) → EELOAD
resets the IOP with "rom0:UDNL rom0:EELOADCNF" → sceCdDiskReady →
sceCdSearchFile/sceCdRead for the ELF`. Read together: the reset happens on
the **second** entry into the `0x06`/`EELOAD`-staging path of that chain (the
one loading the disc's own ELF, after `PS2LOGO` has already run), and
`EELOAD` itself — the file this document's byte search covered completely —
contains no code that could issue it. The caller is most likely `PS2LOGO`
(chained through the same `LoadExecPS2`/syscall-`0x06` path,
`docs/analysis/41` §2/§3), not `EELOAD`'s own `main`. `PS2LOGO`'s own code was
not read in this pass (out of budget here, and its animation payload is
off-limits under `docs/clean-room-policy.md` §3 regardless) — left open.

**What is inferred, not observed, on the EE client side.** No SDK-built EE
binary in this ROM or in `M1`'s own program calls `sceSifIopReset` (the M1
program "opts out of that weak hook", `docs/analysis/34` §1), so nothing here
disassembles the client's own reset/resync code. Structurally, though, three
things must follow from what **is** confirmed:
- `SIF_SYSREG_MAINADDR`/`SUBADDR`/`RPCINIT` (software registers 0/1/2,
  `docs/analysis/34` §1/§6) live entirely in the EE's own RAM — the IOP never
  touches them — so "resetting" them is pure EE-side bookkeeping: zeroing the
  cells `sceSifSetReg` writes, which forces the next `sceSifInitRpc` to
  renegotiate `INIT_CMD`/`SET_SREG` (`spec/03` BOOT-12c) from scratch rather
  than short-circuiting at its "already active" check (`docs/analysis/34` §1
  step 4).
- Since the IOP's `SIFCMD` command layer and the SIF1 channel are explicitly
  silenced by `REBOOT` before teardown (above), any client waiting on a
  pending command at that moment cannot be answered — a correctly-behaved
  `sceSifIopSync` must poll something that only becomes true again once the
  *new* kernel's `SIFMAN`/`SIFCMD` have re-run their own BOOT-10/BOOT-12b
  bring-up, which re-raises `SIF_STAT_SIFINIT` (`0x10000`) in `SMFLG` exactly
  as it did at cold boot (`docs/analysis/34` §1 step 5) — the same bit
  `REBOOT`'s own thread's conditional `sifman.5` call would also re-trigger
  if the merged kernel calls it again. No distinct `SIF_STAT_BOOTEND`-style
  bit was found anywhere in this pass (no ps2sdk header was available to
  confirm or refute one exists) — flagged in Open Questions rather than
  assumed.
- The three-tier picture — RESET_CMD sent, `SifIopSync` waiting on
  `SIF_STAT_SIFINIT` reappearing, `SifInitRpc` renegotiating — accounts for
  the whole observable shape without needing a fourth mechanism, but it is a
  reconstruction from the IOP-side evidence above, not a read of EE-side
  code, and should be verified the moment an SDK client that actually calls
  `sceSifIopReset` is available to trace (a natural M2 follow-up, `tests/m1`
  or `OSDSYS`'s own boot path once decoded further).

## 2. The IOP side: teardown, merge, and hand-over

**`modload.4` is a syscall trap, not a normal export.** `REBOOT` calls it
with `($4 = arg_ptr, $5 = mode)`, and its body is five instructions:
build a fixed `"modload"` tag string, `syscall` number `0xC` (12), return.
**The IOP kernel's syscall 12 is the reboot entry point** — where that slot's
table entry is installed (presumably by `MODLOAD` at its own module-init
time) was not traced in this pass.

**The real teardown/reload function**, `MODLOAD+0x12e0`..`0x1504` (called
`(tag, arg, mode)` by shape; its own parameters land in `$21`/`$20`), does,
in order:

1. **Conditional print, gated by `mode`'s top bit.** `$16 = mode &
   0x80000000` (`+0x1308`), and `beqz $16, 0x132c` (`+0x1314`) skips the
   print of `" ReBootStart: Terminate resident Libraries"` (string at
   `+0x1980`; `docs/analysis/03`/`10` already found it). **Only the printing
   is gated.** An earlier reading of this section had the walk below gated
   too; it is not — the branch lands on `+0x132c`, the walk's own first
   instruction, and the second print inside the loop (the module's tag,
   `"  %.8s %x \n"` at `+0x19ac`) has its own `beqz $19` at `+0x1378`.
2. **Walk the registered export tables, unconditionally, and call ordinal 2
   of each.** An earlier reading of this step had it walking a module list;
   re-read at the bytes, it does not. `loadcore` **ordinal 3** (`jal 0x1710`
   at `+0x132c`, the first stub of `MODLOAD`'s `loadcore` import table at
   `+0x16fc`) returns the address of `LOADCORE`'s own internals block, and
   `+0x1334` dereferences that block's **word 0** — the head of the
   registered-export-table registry, the list `RegisterLibraryEntries` links
   a table into by writing the old head over the table's magic (`spec/02`
   IRX-4c). The module records are a different list, at `+0x10` of the same
   block, and this walk never reads it.

   Per table, `+0x1348`..`+0x13a4`: entries 0, 1 and 2 (`spec/02` IRX-5:
   header `+0x14`, `+0x18`, `+0x1c`) must all be non-null, and **entry 2 —
   ordinal 2 — is what is called**, as `fn(0)` (`lw $2, 0x8($16)` with
   `$16 = table+0x14`, then `jalr $2` with `move $4, $zero` at `+0x1398`).
   The next link is captured at `+0x134c` *before* any check or call, so a
   hook that unregisters its own table does not derail the walk. The header's
   flags at `+0xa` are never read: an inherited table (IRX-10b) is called
   like any other.

   This is a generic teardown hook distinct from, and coarser than, the
   ordinary non-residency teardown `spec/02` IRX-12b describes (which runs
   *inside* a module's own entry return, not from an external walk). It is
   consistent with the reference reserving ordinal 2 across modules with
   nothing to tear down (IRX-6a), and it is the caller `docs/analysis/48` §7
   could not find for `SECRMAN`'s own ordinal 2. **A rebuild's reboot path
   must occupy ordinal 2 of every
   export table it registers**, not just implement IRX-12b — a module whose
   table stops short of three entries is simply skipped, and one with no
   export table at all is never reached.
3. **Re-apply BOOT-4 step 1's bus/RAM-controller table, without the reset
   vector — unless `mode` says otherwise.** These are two separately gated
   things, not one. `MODLOAD` re-reads `CP0 $15` (`PRId`) and re-evaluates
   BOOT-3's exact discriminator (`PRId < 0x10 || *(u32*)0xBF801450 & 8`) to
   pick **one** word out of the boot block as a table pointer — `+0x8` or
   `+0xc` of `0xBFC02000` — and walks `(address,value)` pairs from it until a
   zero address (`+0x13fc`..`+0x1414`), the same routine BOOT-4 step 1
   already describes. **`mode` bit 0 set skips that apply entirely**
   (`andi $2, $20, 1; bnez` at `+0x13b4`). Then, separately, **`mode` bit 1
   clear** (`+0x141c`) re-evaluates the same discriminator to pick `+0x10` or
   `+0x14` and passes that word to **`loadcore` ordinal 21** (`jal 0x1758`
   at `+0x1454`), `SetCacheCtrl` by IOP-5a's header name. What those two
   words hold was not read. **This is the mechanism behind the outside lead's "no
   POST codes"**: the update reboot re-runs a subset of BOOT-4's own table
   application in software, in place, without re-entering `0xBFC02000` at
   all — so none of BOOT-5's POST writes fire a second time, and a rebuild's
   software reboot path must call the same table-apply logic directly rather
   than re-triggering the reset vector.
4. **Re-run the self-locating ROMDIR scan** against the fixed ROM window
   (`$4=0xBFC00000, $5=0xBFC10000`) — the **eighth** independent copy of this
   scan across the image (after the boot block, `IOPBOOT`, `MODLOAD`'s own
   module-loading use, `ROMDRV`, the EE reset vector, `EELOAD`, and `UDNL`
   itself, per docs/analysis/11 §"four times over", `41` §2, and §"UDNL"
   below — the count keeps growing every time another file is read).
5. **The scan is looking for `"IOPBOOT"`** — the string is at `+0x19b8`, the
   lookup at `+0x1478` — and the `jalr $16` after it re-enters the ROM's own
   boot loader. This was previously flagged as "almost certainly `UDNL`";
   **it is not.** Read at `+0x1488`..`+0x14e0`:

   ```
   1488  lb    $3, 0x0($21)          # the argument string's first byte
   1490  bnez  $3, 0x14b4            # non-empty: the update path
   1498  jal   0x16d4                # QueryMemSize
   14a0  addiu $2, $2, 0x100
   14a4  srl   $4, $2, 0x14          # $a0 = RAM in MB
   14a8  addiu $5, $zero, 0x1        # $a1 = mode 1
   14b0  move  $6, $zero             # $a2 = no command line
   14b4  addiu $4, $zero, 0x480      # the update path
   14b8  jal   0x12c0                # copy the argument to absolute 0x480
   14d0  andi  $5, $20, 0xff00       # $a1 = (mode & 0xff00) | 2
   14d4  ori   $5, $5, 0x2
   14d8  addiu $6, $zero, 0x480      # $a2 = the command line
   14dc  jalr  $16                   # IOPBOOT(ramMB, mode, cmdline, 0)
   14e0  move  $7, $zero
   ```

   So **a reboot is two stages**: `MODLOAD` hands control to `IOPBOOT`, and
   `IOPBOOT` — not `MODLOAD` — is what eventually reaches `UDNL`. An empty
   argument gives mode `1`, a plain soft reboot; an argument gives mode `2`
   and leaves the string at the fixed address `0x480`.

### The second stage: `IOPBOOT` mode 2, `IOPBTCON2`, and who loads `UDNL`

**`IOPBOOT` picks its boot list by mode.** At `IOPBOOT+0xd0`..`+0x110` it
copies the string `"IOPBTCONF"` (at `IOPBOOT+0x1154`) onto its stack and then
overwrites the ninth byte with `'0' + mode`:

```
a0d8  lui   $20, 0xbfc5
a0dc  addiu $20, $20, -0x4eac     # -> IOPBOOT+0x1154, "IOPBTCONF"
a0e0  jal   0x578                 # copy it to $sp+0x90
a0e8  addiu $2, $17, 0x30         # $17 = mode, + '0'
a0ec  sb    $2, 0x98($sp)         # the 'F' becomes the digit
a100  jal   0xd58                 # look the name up in the archive
a108  bnez  $2, 0x140             # found: use it
a110  jal   0x578                 # not found: fall back to "IOPBTCONF"
```

So a mode-2 reboot turns `"IOPBTCONF"` into `"IOPBTCON2"` and boots **the
24-name list of that name** — the
24-name list `docs/analysis/10` and `spec/03` BOOT-9e recorded as "named by
nothing". It is present in the reference archive at `0x1ecb0`, and its
contents say what it is for: it keeps `CDVDMAN`, `SIO2MAN`, `MCMAN` and
`ADDDRV`, and drops `REBOOT`, `SIFCMD`, `SIFINIT`, `LOADFILE`, `CDVDFSV`,
`FILEIO`, `EESYNC` and `EECONF`. **That is a kernel with enough of a drive
to read `cdrom0:` and nothing to talk to the EE with** — exactly what an
intermediate stage needs, and it also explains `ADDDRV`'s
`"ROM directory not found"` appearing in a reboot trace with no reference to
`ADDDRV` anywhere in `REBOOT`/`MODLOAD`/`UDNL`: it is simply the seventeenth
name of this list.

**The block and the records, read out of the bytes.** `IOPBOOT+0x30`..`+0xa8`
builds eight words at the absolute address `0x00020000` — `$19 = 0x20000`,
`$21`/`$17`/`$16` are its own `(ramMB, mode, cmdline)` arguments:

```
a068  sw $21, 0x00($19)      # RAM in MiB
a06c  sw $17, 0x04($19)      # the mode
a070  sw $zero, 0x08($19)    # the command line, cleared
a078  sw $4,  0x1c($19)      # the module list, starting at 0x20020
a080  jal 0x578              # with a command line: copy it to 0x20020,
a084  sw $4,  0x08($19)      #   point +0x08 at it, and push +0x1c past it
```

and `LOADCORE+0x50`..`+0xa8` reads all eight back. `+0x0c` is the record of
the `SYSMEM` the loader already started, `+0x10`/`+0x14` a region to keep
reserved, `+0x18` the list's length. `LOADCORE+0xc8` then writes its own
record table's address to **both** `0x3F0` and `0x3F4`.

A record's shape falls out of `loadcore` ordinal 12 (`LOADCORE+0x640`), which
is the only reader:

```
 640  lw   $3, 0x3f0($zero)
 648  lw   $2, 0x0($3)        # a zero header word ends the list
 658  lbu  $2, 0x2($3)        # byte 2 is the key
 660  beq  $4, $2, 0x694      #   ... and the record's *address* is returned
 668  lbu  $2, 0x3($3)        # byte 3 is the count of extra words
 674  addiu $2, $2, 0x4       # so the stride is 4 + 4*extra
```

Bytes 0-1 are a 16-bit value. `LOADCORE+0x120` builds key 4 from the block's
mode halfword (`lhu $2, 0x3c($fp)` / `or $2, 0x40000`), which is why key 4 is
the boot mode and why `IGREETING`'s four banners are exactly the four modes.
Written up as `spec/03` BOOT-8a-c.

**`MODLOAD` is what loads `UDNL`, from a bootup callback, in the second
stage.** Its module entry reads boot record key 4 and registers one:

```
  20  jal   0x1738                 # loadcore, boot record key 4
  24  addiu $4, $zero, 0x4
  30  lbu   $3, 0x0($2)            # the mode byte
  38  bne   $3, 0x2, 0x5c          # only in a mode-2 boot
  44  addiu $4, $4, 0x760          # the callback
  4c  jal   0x1750                 # loadcore's bootup-callback registration
```

The callback at `+0x760` reads boot record key 5, panics with
`"Reboot fail! need file name argument"` (`+0x1904`) if there is none, and
otherwise dispatches on `mode >> 8`: `0` calls the load-and-start path at
`+0xd24` with `argv[0]` and hands it the rest as arguments, `1` takes a
second path at `+0xe00`. `argv[0]` for a title's reboot is `"rom0:UDNL"`.

**The tokenising is `LOADCORE`'s, not `MODLOAD`'s**, which closes the open
question about where it happens. `LOADCORE+0x25c`..`+0x290` allocates an
array on its own stack, calls a splitter at `+0x11e0` with the block's
command-line pointer, and registers key 5 as a record with **one extra
word** — `lui $2, 0x105` is `(extra 1) << 24 | (key 5) << 16` — that word
being the array. `MODLOAD`'s callback reads `argv` straight out of it. The
string therefore travels as a boot record, tokenised once, and never as a
`UDNL` argument built by `REBOOT`.

### `UDNL`: the merge core

Entered as `entry(argc, argv, 0, module_record)` — `argv[0]` is `UDNL`'s own
invocation path (e.g. `"rom0:UDNL"`), `argv[1..]` the rest of the RESET_CMD
argument string, already tokenised by the time `UDNL` sees it (§1).

**Every named source is opened, and rom0 is always one of them, unnamed.**
For each `argv[i]`, `i ≥ 1`: `ioman.4` opens it, `ioman.8` (`lseek`) measures
its size; failure panics `"file '%s' can't open"` and stops. Independently of
what `argv` names, `UDNL` **always** re-runs the ROM-window self-locating
scan (`$4=0xBFC00000, $5=0xBFC10000`) exactly like the boot block/`IOPBOOT`
— so `rom0`'s own archive is unconditionally in the pool of sources `UDNL`
can resolve names against, whether or not anything in `argv` names it.

**`IOPBTCONF` is resolved by name across that pool, then parsed with a
richer grammar than `IOPBOOT`'s.** A helper walks every opened source plus
the rom0 scan looking for an entry literally named `IOPBTCONF`, panicking
`"panic ! '%s' not found"` only if **none** of them has one — which, given
rom0's scan is unconditional, can only happen if rom0's own archive is
somehow missing its `IOPBTCONF` (not this project's scenario: the retail
title's `cdrom0:\MODULES\IOPRP310.IMG` lacks one, but rom0 always supplies
one, so the lookup succeeds using rom0's copy). The resolved file is then
tokenised:

| Leading byte | Effect |
| --- | --- |
| `@` (hex) | base address, same as `IOPBOOT`'s grammar (`spec/03` BOOT-9) |
| `"!addr "` | parses hex and appends `(hex << 2) \| 1` to the target list — the tagged entry `spec/03` BOOT-8d describes, which tells the new `loadcore` where to put the module after it |
| `"!include "` | takes a **name**, resolves it across the sources and **recurses** into this same parser over what it finds |
| anything else | a module name, resolved as below |

**The merge rule: highest `EXTINFO` version wins, across every source.** Name
resolution (`UDNL`'s `0x878` helper) does **not** prefer the caller's archive
over rom0, or vice versa — it walks **every** opened source plus the rom0
scan result, and for every entry matching the token's name, reads that entry's
`EXTINFO` type-`0x02` record (`spec/01` ARC-6b) and keeps the highest. Only
after the scan does it re-resolve the winning entry to copy its data in.

**The field is the archive's, not the module's.** An earlier pass of this
section had the half-word coming from the module's `.iopmod`, which reads as
the same number on a well-formed archive — ARC-6c requires the two to agree —
but is not what the code does. `0x878` reaches the version through `0x13d8`,
which takes the `EXTINFO` slice the name lookup has already computed and walks
it by record type; no ELF header is parsed anywhere on this path, so a
candidate carrying no type-`0x02` record compares as version 0 whatever its
`.iopmod` says. `docs/analysis/51` §4 reads the same compare and states the
ordering and tie rules that go with it. Reproduce:

```sh
python3 tools/romdir.py assets/SCPH-50000.bin --extract <outdir> --only UDNL
python3 tools/romdis.py <outdir>/UDNL --cpu iop --slice 0x90 0x17b0 --vma 0
# 0x878   the resolver: the name is truncated to ten bytes, sources walked
#         from the last registered down to the first
# 0x8e4   no winner yet (-1) and best version 0
# 0x928   the EXTINFO lookup, type 2; its answer is what the compare reads
# 0x948   lhu of the record's value half-word -- skipped, leaving 0, when the
#         lookup found no such record
# 0x954   a later candidate replaces the winner only on a strictly greater
#         version, so the first match found wins a tie
# 0x13d8  the EXTINFO walk itself: the entry's slice size at +0xa, the slice
#         pointer at +8, the record type in the header word's top byte
```

This is the precise mechanism behind the observed retail merge. Rom0's own
`IOPBTCONF` supplies the **order** (all 29 names, since it is the only
`IOPBTCONF` in the pool when the caller's archive has none) — `BOOT-9c`'s
"load order is not storage order" applies here exactly as it does at cold
boot. Then, name by name:

- The 16 names the title's `IOPRP310.IMG` also carries (`SYSMEM LOADCORE
  SIFCMD SIFMAN THREADMAN IOMAN MODLOAD FILEIO CDVDMAN CDVDFSV LOADFILE
  TIMEMANI ROMDRV EESYNC SYSCLIB STDIO`) resolve to whichever copy has the
  higher version — in practice the disc's, since a shipped title's own
  module build is newer than a several-year-old retail BIOS's. This is
  confirmed independently: the disc's own `THREADMAN` (in the extracted `<outdir>`
  copy of `IOPRP310.IMG`, not part of this ROM) carries the literal string
  `"IOP Realtime Kernel Ver. 2.2"`, which is absent everywhere in
  `assets/SCPH-50000.bin` (checked with `strings` across the whole 4 MiB
  image); rom0's own `THREADMAN` carries `"IOP Realtime Kernel Ver.0.9.1"`
  instead (`0x3593a` in the reference image). The console banner switching
  between these two exact strings is not a coincidence of wording — it is
  this merge rule picking the newer file.
- The other 13 names rom0 alone supplies (`EXCEPMAN INTRMANP INTRMANI
  SSBUSC DMACMAN TIMEMANP HEAPLIB EECONF VBLANK IGREETING REBOOT SIFINIT
  SECRMAN`) have exactly one candidate each and load from rom0 unchanged —
  which is also why `REBOOT` itself (never present on a title's disc)
  survives every reboot as the *same*, never-reloaded resident service and
  its worker thread.

**`"ROM directory not found"` remains unexplained by this pass.** It is
`ADDDRV`'s only string, and `ADDDRV` is the only one of the 91 extracted
files that carries it. Neither `UDNL` nor `REBOOT` nor `MODLOAD`'s reboot
core references the literal name `"ADDDRV"` anywhere in their bytes (checked
by direct search), yet the observed retail console trace for the title's own
reboot prints exactly this string, right after `"Get Reboot Request From
EE"`. `docs/analysis/10` only ever placed `ADDDRV` in `OSDCNF`'s alternate
boot list. How it enters a plain `sceSifIopReset` reboot at all is open —
possibly `MODLOAD`'s `0x12e0` function reaches it before handing off to
`UDNL` (the unresolved `jalr $16` step, §"An indirect call" above, was not
traced past its own address computation), possibly by archive **position**
rather than by name. Left in Open Questions rather than guessed.

**Staging and hand-over are read in `docs/analysis/51`,** which supersedes
what this section guessed: the buffer is a plain concatenation of the source
*files*, not of the resolved modules, and the hand-over does not go near
`IOPBOOT`.

**`0x1F8100` is not in the reference at all.** It is this project's own boot
bookkeeping (`src/boot/iopboot.cpp`), which is why nothing in `UDNL`,
`IOPBOOT` or `MODLOAD` refers to it. Closed in `docs/analysis/51`.
### `IGREETING`'s banner pins the console-message sequence

`docs/analysis/12` already found `IGREETING` consults boot record key 4 and
prints "the boot banner and a diagnostic line," without reading which value
selects which text. It resolves the whole observed message sequence
directly:

```
IGREETING+0x10: jal loadcore.12 ($4 = 4)     # boot record, key 4
IGREETING+0x30: lhu $3, 0x0($16)              # the record's selector word
```

Branching on that word: `0` prints `"Hard reset boot"` (`0xa50`), `1`
`"Soft reboot"` (`0xa60`), `2` **`"Update rebooting.."`** (`0xa84`), `3`
**`"Update reboot complete"`** (`0xa6c`). An earlier reading of this file had
`2` and `3` the other way round; the branches are unambiguous
(`IGREETING+0x58: beq $3, 2 -> 0xa0` which loads `0xa84`, `+0x60: beq $3, 3
-> 0x90` which loads `0xa6c`), and the corrected order is also the one the
observed console shows: the intermediate mode-2 boot announces
`"Update rebooting.."` and the merged kernel that `UDNL` hands to announces
`"Update reboot complete"`. Every one of those four is
printed **in addition to**, right
before, a generic line built from `"\nPlayStation 2 ======== "` plus a
`%04x-%04x`/`%x`/`%lx, %ldMB` CPU-identification format string, unconditional
regardless of the selector's value (or its absence — a null boot record
falls through to the generic line alone). This is exactly the observed
`"PlayStation 2 ======== \nUpdate rebooting.."` pairing from the task's own
boot trace, now pinned to a specific record value (`2`) rather than read off
a console transcript.

**`IGREETING` reloads on every reboot, since it is not one of the 16 names a
disc's `IOPRP*.IMG` supplies** (§2's merge rule), so it prints this banner
fresh each time rom0's copy is picked up again. **Nobody writes the selector
as such: it is the boot mode.** `LOADCORE` turns the mode `IOPBOOT` was
entered with into boot record key 4, so the value follows the two-stage
chain of §2 directly — `0` at the cold boot, `1` for an argument-less soft
reboot, `2` for the intermediate stage `MODLOAD` starts with
`(mode & 0xff00) | 2`, and `3` for the kernel `UDNL` finally hands to, which
is why all four values are reachable and why a title's reboot shows two
banners rather than one. That closes the question of who writes `2` and
`3`; it also removes the dependence on whether `REBOOT+0x160`'s `$16` is
BOOT-8's cell (the caution above still stands on its own terms).

## 3. What differs for `EELOAD`'s own reboot

The mechanism is identical — the same `SIF_CMD_RESET_CMD`, the same `REBOOT`/
`MODLOAD`/`UDNL` chain, the same highest-version-wins merge. What differs is
only the **argument**: `"rom0:UDNL rom0:EELOADCNF"` names a nested archive
(`EELOADCNF`, `docs/analysis/10` §"Boot configurations are nested archives")
rather than a disc path. `EELOADCNF`'s own `IOPBTCONF` (`docs/analysis/10`)
differs from rom0's by exactly two substitutions — `LOADFILE → XLOADFILE`,
`CDVDMAN → XCDVDMAN` — both disc-facing drivers, which is exactly what a
subsequent `cdrom0:` read needs and nothing else does; every other name is
identical to rom0's, so under `UDNL`'s version-wins rule those two resolve to
`EELOADCNF`'s copies (presumably built with higher version numbers than
rom0's, the same mechanism the title's own reboot exercises with 16 names
instead of 2) and everything else keeps rom0's modules untouched. Note that
`EELOADCNF`'s own `IOPBTCONF` entry, per `docs/analysis/10`'s byte diff, is
the **same length** as rom0's and substitutes by position — consistent with
"same 29-name order, different file behind two of the names" rather than a
shorter, hand-picked list.

Whether it is `EELOAD` itself, or `PS2LOGO` chained through the same
syscall-`0x06` path, that actually issues this reset is the open question §1
already states plainly: `EELOAD`'s own 61,840 bytes contain no construction
of `cid = 0x80000003` and no reference to the format string that names this
exact reboot, despite `docs/analysis/41` finding the string present and
`PS2e/docs/hw-notes.md` (same attribution as §1) observing the call happen
twice in the middle of a chain that re-enters the `0x06` path a second time
for `PS2LOGO`. Given `EELOADCNF`'s substitutions are disc-driver-specific,
and the outside lead places the reset immediately before `sceCdDiskReady`,
the most likely caller is whatever runs between `PS2LOGO`'s hand-back and the
disc's own ELF load — which this pass did not disassemble.

**What an emulator needs**, distilled from §1 and §2 together:
- The RESET_CMD packet's exact field offsets (§1), so a rebuild's `REBOOT`
  parses the same argument string an SDK client sends.
- The IOP-side SIF1 channel (`CHCR` at `0xBF801538`) explicitly silenced
  before teardown starts (§1) — an emulator's DMA state must tolerate being
  zeroed mid-reboot without treating it as a fault, and a rebuild's `REBOOT`
  must do the same zeroing or risk the stale-FIFO failure the outside lead
  describes.
- No re-entry of the reset vector (`0xBFC02000`) at all — an emulator's own
  BIOS-boot detection (if it keys off the reset vector, as PCSX2's fast-boot
  hook does for the EE side per `docs/analysis/25`) must not expect a second
  hardware reset here; the update reboot is entirely software, driven by
  `MODLOAD`'s syscall-12 handler re-applying a bus-config table and jumping
  into `UDNL` (§2).
- On the EE side, nothing beyond re-running `sceSifInitRpc`'s existing
  `INIT_CMD`/`SET_SREG` exchange (`spec/03` BOOT-12c, already built) should
  be needed once the merged kernel re-raises `SIF_STAT_SIFINIT` — no new EE
  kernel syscall or SIF slot is implicated by anything found in this pass.

## What this pins for the rebuild

- `SifCmdResetData_t` is confirmed byte-for-byte:
  `{header:16, arglen@0x10:4, mode@0x14:4, arg[80]@0x18}`.
- `REBOOT`'s only job at its own module entry is spawning one worker thread;
  that thread registers `sceSifAddCmdHandler(0x80000003, handler, harg)`,
  then blocks on an event flag the handler signals per packet — a rebuild's
  `REBOOT` needs the same split between a non-blocking dispatch-context
  handler and a blocking worker thread, not one function doing both.
- The reboot silences the IOP-side SIF1 `CHCR` (`0xBF801538 = 0`) before
  handing off — a rebuild must do this, and an emulator target must tolerate
  it.
- `modload`'s reboot entry is IOP kernel **syscall 12**, not an ordinary
  export call.
- **A reboot is two stages, not one.** `MODLOAD+0x12e0` ends by re-entering
  `IOPBOOT` with `(ramMB, mode, cmdline, 0)`; `IOPBOOT` selects the boot list
  `"IOPBTCON" + ('0' + mode)` and falls back to `IOPBTCONF`, so a reboot with
  an argument comes up on `IOPBTCON2` — a kernel with `CDVDMAN`, `SIO2MAN`,
  `MCMAN` and `ADDDRV` and with nothing that talks to the EE. `MODLOAD`'s own
  entry registers a bootup callback when boot record key 4 reads `2`, and
  that callback is what loads `argv[0]` — `rom0:UDNL`. A rebuild therefore
  needs `IOPBOOT` to take arguments and pick a list, `LOADCORE` to carry boot
  records and run bootup callbacks, and an `IOPBTCON2` in the archive, before
  any of `UDNL` matters.
- `ADDDRV`'s `"ROM directory not found"` in a reboot trace is not a mystery:
  it is the seventeenth name of `IOPBTCON2`.
- The teardown-and-reload core (`MODLOAD+0x12e0`) re-applies BOOT-4 step 1's
  bus-config table **without** re-entering the reset vector — "no POST
  codes" is a direct consequence of this, not a separate fact to reproduce.
- `UDNL`'s merge rule is **highest-`EXTINFO`-version wins per name**, scanned
  across every source it is handed **plus** an always-present, unconditional
  scan of rom0's own archive — not "archive overrides rom0" or "rom0 is a
  fallback." The load **order** always comes from whichever source supplies
  an `IOPBTCONF` (rom0's, when the caller's archive has none, as in this
  project's disc-boot scenario).
- `UDNL`'s own `IOPBTCONF` grammar is a strict superset of `IOPBOOT`'s
  (`spec/03` BOOT-9): it actually implements `"!addr "` — as the tagged list
  entry of BOOT-8d — and adds `"!include "`, a nested list by name; `IOPBOOT`
  recognises neither.
- `EELOAD`'s and a title's own reboot are the **same mechanism** with a
  different argument string; nothing EE-kernel-specific is implicated.
- `IGREETING`'s boot-record key 4 selects the exact console banner
  (`0`=Hard reset boot, `1`=Soft reboot, `2`=Update rebooting..,
  `3`=Update reboot complete), always followed by a generic CPU-identification
  line — a rebuild's boot-record table needs this same key with these same
  four values to reproduce the observed message sequence. The key is simply
  the mode `IOPBOOT` was entered with: `LOADCORE+0x120` reads the boot-info
  block's mode halfword, ORs in `key << 16`, and registers it. `UDNL` sets
  `3` in the header it hands the merged kernel (`UDNL+0x374`), which is why a
  title's reboot prints two banners.

## Open questions

- ~~**Where the RESET_CMD argument string is tokenised**~~ — **answered.**
  It is not tokenised on the way to `UDNL` at all: `MODLOAD+0x12e0` copies it
  verbatim to absolute `0x480` and hands it to `IOPBOOT` as a command line,
  `LOADCORE` turns it into boot record key 5, and `MODLOAD`'s mode-2 bootup
  callback splits it there (`+0x7a8`), taking `argv[0]` as the module to
  load and the rest as its arguments.
- **Whether `REBOOT+0x160`'s `$16 = 0x3f0` is BOOT-8's shared absolute table
  cell or an offset into `REBOOT`'s own relocated `.data`/`.bss`.** Flagged
  as "most likely the latter" above but not confirmed either way; needs the
  module's actual relocated load address, observed at run time.
- **`sifman` ordinals 5/22/29's exact SDK names**, and specifically whether
  ordinal 22 (called with argument `0x00020000`, `SIF_STAT_CMDINIT`'s bit
  value) writes `SMFLG` at all — no ps2sdk header was available in this pass
  to confirm, and BOOT-10c's asymmetric write rule (`spec/03`) means an IOP
  write there could only set, not clear, that bit if it does.
- ~~**Whether a distinct `SIF_STAT_BOOTEND`-shaped bit exists**~~ —
  **answered by observation, not by disassembly.** `SLPS-25918`, run against
  this project's own image, sends the `0x80000003` packet and then spins on
  syscall `0x7A` (`sceSifGetReg`) with `reg = 4` (`SMFLG`) from one
  instruction, testing `0x40000` — and it spins there forever until that bit
  is *raised*. So the bit exists, it is distinct from `SIF_STAT_SIFINIT`
  (`0x10000`) and `SIF_STAT_CMDINIT` (`0x20000`), and the client waits for it
  to **appear**, having cleared it itself before sending (a write from the EE
  clears `SMFLG`, `spec/03` BOOT-10c). This corrects
  `docs/analysis/43-fileio-and-title-boot.md` §8, which read the same loop as
  polling "until it clears". Reproduce by running the image under an emulator
  with a retail disc and the EE syscall trace on; the loop is the last thing
  in it. What raises the bit on the reference — the merged kernel's own
  `SIFMAN`/`SIFCMD` bring-up, or `REBOOT`'s conditional `sifman.5`/`sifman.22`
  pair — is still not read from the ROM.
- ~~**`MODLOAD+0x12e0`'s final `jalr $16`**~~ — **answered, and it was not
  `UDNL`.** It is `IOPBOOT`, entered as `(ramMB, mode, cmdline, 0)`; the
  string it looks up is `"IOPBOOT"` at `+0x19b8`. See §2 step 5.
- ~~**`"ROM directory not found"` (`ADDDRV`'s only string) appearing in a
  plain `sceSifIopReset` reboot's console trace**~~ — **answered.** `ADDDRV`
  is the seventeenth name in `IOPBTCON2`, the list the intermediate stage
  boots. Nothing references it by name because nothing has to.
- **`UDNL`'s per-module copy loop and the final staged-kernel hand-over**
  (entry address, jump/`eret`, and whatever becomes of BOOT-8's table for
  the new kernel core) — the merge rule and the staging allocation are
  pinned; the actual copy and hand-over were not reached before this pass's
  budget ran out.
- ~~**`"!include "`'s consumer**~~ — closed in `docs/analysis/51`: the two
  directives were swapped in this reading. Original note: parsed and tagged distinctly from a plain
  module name, but what reads that tag was not traced.
- **IOP address `0x1F8100`** — not located as an argument block, a stack, or
  anything else in this pass; whether it is load-bearing for a rebuild is
  open.
- **Which code actually issues `EELOAD`'s own `sceSifIopReset`.** `EELOAD`'s
  61,840 bytes contain no construction of `cid = 0x80000003` and no
  reference to `"rom0:UDNL rom0:EELOADCNF"` at `0x8E760` (confirmed by two
  independent byte-level searches), yet `PS2e/docs/hw-notes.md` (a sibling
  project of the same author's, not part of this repository) observed the
  call happening twice, mid-chain, around a second entry into the `0x06`
  path for the disc's own ELF. `PS2LOGO`, chained through the same path
  right before it, was not disassembled in this pass and is the likeliest
  candidate.
