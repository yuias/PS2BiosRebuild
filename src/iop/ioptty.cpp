// IOPTTY: the console the merged kernel would otherwise lose.
//
// Our own STDIO writes the console byte itself. After a title's reboot merges
// its own modules over ours (docs/analysis/45), STDIO and IOMAN both come from
// the disc, and the disc's `printf` writes descriptor 1 through IOMAN. IOMAN's
// entry opens descriptors 0 and 1 on a `tty` device of its own whose every
// operation returns 0 -- the reference ROM's IOMAN does the same -- so the
// bytes are accepted and dropped, and the one instrument this project debugs
// the IOP with goes dark exactly when the merged kernel starts running.
//
// This module replaces that device with one that writes, and re-opens the two
// descriptors on it: a descriptor keeps the device it was opened on, so
// registering alone would change nothing. It also installs the hook `sysmem`
// ordinal 14 forwards to (docs/spec/02-module-abi.md IRX-6c), which is where
// IOMAN's own error messages go. It is on neither reference boot list -- it
// is ours, and the deviation is in docs/implementation.md -- but it survives a
// merge for the same reason our EXCEPMAN does: no source the merge opens
// carries this name, so rom0's copy is the only candidate.

#include "module.hpp"

#include <stdint.h>

extern "C" {
// SYSCLIB ordinal 18: `prnt(writer, ctx, format, args)`, the same formatter
// STDIO uses.
int _import_sysclib_prnt(void (*out)(void *, int), void *ctx, const char *format,
                         void *args);
// SYSMEM ordinal 15: install the hook ordinal 14 forwards to.
int _import_sysmem_set_kprintf(int (*hook)(void *, const char *, void *),
                               void *context);
int _import_ioman_open(const char *name, int flags);
int _import_ioman_close(int fd);
int _import_ioman_add_drv(void *device);
int _import_ioman_del_drv(const char *name);
}

namespace {

// The IOP's console byte, as in `src/iop/stdio.cpp`.
constexpr uintptr_t kConsole = 0xBF80380C;

void putByte(uint8_t c) {
    *reinterpret_cast<volatile uint8_t *>(kConsole) = c;
}

// `prnt` opens with a 0x200 marker of its own; drop anything that is not a
// byte the caller asked for.
void emit(void *, int c) {
    if (c >= 0 && c < 0x100) {
        putByte(static_cast<uint8_t>(c));
    }
}

// The hook's third argument is already the caller's variadic list: `Kprintf`
// started it and passes it on, so this must not start one of its own.
int consoleHook(void *, const char *format, void *args) {
    return _import_sysclib_prnt(emit, nullptr, format, args);
}

// --- the device (IOP-4a's record and operation table) -----------------------

int succeed() {
    return 0;
}

int refuse() {
    return -5;                                  // EIO
}

// The disc's `printf` puts a carriage return before every newline. Our own
// STDIO does not, and the console already ends its lines on the newline.
int write(void *, const uint8_t *buffer, int size) {
    for (int k = 0; k < size; k++) {
        if (buffer[k] != '\r') {
            putByte(buffer[k]);
        }
    }
    return size;
}

using Op = int (*)();

// init, deinit, format, open, close, read, write, lseek, ioctl, remove, mkdir,
// rmdir, dopen, dclose, dread, getstat, chstat.
Op operations[17] = {
    succeed, succeed, refuse, succeed, succeed, refuse,
    reinterpret_cast<Op>(write),
    refuse, refuse, refuse, refuse, refuse, refuse, refuse, refuse, refuse,
    refuse,
};

struct Device {
    const char *name;
    uint32_t type;
    uint32_t version;
    const char *description;
    Op *ops;
};

// Type 1 is a character device: the disc's STDIO tests that bit before
// treating a descriptor as a console.
Device console = {"tty", 1, 1, "CONSOLE", operations};

}  // namespace

PS2_IMPORTS_BEGIN("sysclib\0", 0x0101)
PS2_IMPORT(_import_sysclib_prnt, 18)
PS2_IMPORTS_END()

PS2_IMPORTS_BEGIN("sysmem\0\0", 0x0101)
PS2_IMPORT(_import_sysmem_set_kprintf, 15)
PS2_IMPORTS_END()

PS2_IMPORTS_BEGIN("ioman\0\0\0", 0x0102)
PS2_IMPORT(_import_ioman_open, 4)
PS2_IMPORT(_import_ioman_close, 5)
PS2_IMPORT(_import_ioman_add_drv, 20)
PS2_IMPORT(_import_ioman_del_drv, 21)
PS2_IMPORTS_END()

extern "C" {

int _module_start(int, char **) {
    (void)_import_sysmem_set_kprintf(consoleHook, nullptr);
    // IOMAN refuses a second device of the same name, so its own goes first.
    // Both closes precede both opens because a descriptor is the lowest free
    // slot, and `printf` writes descriptor 1, which must allow writing.
    (void)_import_ioman_del_drv("tty");
    if (_import_ioman_add_drv(&console) < 0) {
        return 0;                                // the hook alone still stays
    }
    (void)_import_ioman_close(0);
    (void)_import_ioman_close(1);
    (void)_import_ioman_open("tty:", 3);
    (void)_import_ioman_open("tty:", 2);
    return 0;                                    // resident: the hook is here
}

}  // extern "C"
