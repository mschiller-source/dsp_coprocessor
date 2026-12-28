/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * See sample_memory_1_0.h
 */
#define _DEFAULT_SOURCE

#include "sample_memory_1_0.h"

#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <stdio.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

/* What the driver says about a device. 0 if this is not one of its devices */
static int value(const char *path, const char *name, uint64_t *number) {
    char file[4096];
    const char *device = strrchr(path, '/');
    const int length = snprintf(file, sizeof file, "/sys/class/u-dma-buf/%s/%s", device ? device + 1 : path, name);
    if (length < 0 || length >= (int)sizeof file)
        return 0;
    FILE *stream = fopen(file, "re");
    if (!stream)
        return 0;
    const int found = fscanf(stream, "%" SCNi64, (int64_t *)number) == 1; /* 0x... or decimal */
    fclose(stream);
    return found;
}

int sample_memory_open(sample_memory *memory, const char *path, size_t bytes, int cached) {
    uint64_t address = 0, size = 0;
    struct stat info;
    const int is_device = stat(path, &info) == 0 && S_ISCHR(info.st_mode);
    if (is_device && !(value(path, "phys_addr", &address) && value(path, "size", &size))) {
        errno = ENODEV;
        return -1;
    }
    /* With O_SYNC, a device with sync-mode 2 is not in the cache */
    const int file = open(path, is_device ? O_RDWR | O_CLOEXEC | (cached ? 0 : O_SYNC) : O_RDWR | O_CREAT | O_CLOEXEC, 0644);
    if (file < 0)
        return -1;
    if (!is_device && fstat(file, &info) == 0) {
        size = (uint64_t)info.st_size;
        if (size < bytes && ftruncate(file, (off_t)bytes) == 0)
            size = bytes;
    }
    errno = EINVAL; /* no size */
    void *data = size && size >= bytes ? mmap(NULL, size, PROT_READ | PROT_WRITE, MAP_SHARED, file, 0) : MAP_FAILED;
    if (data == MAP_FAILED) {
        const int problem = errno;
        close(file);
        errno = problem;
        return -1;
    }
    memory->board = (dsp_board_memory){data, 0, is_device && cached ? file : -1, 0, 0};
    memory->ring = (sample_ring_memory){data, size, address, NULL, &memory->board};
    if (is_device && cached)
        memory->ring.sync_for_device = dsp_board_buffer(&memory->board, address).sync_for_device;
    else
        close(file); /* the memory stays */
    return 0;
}

void sample_memory_close(sample_memory *memory) {
    munmap(memory->ring.data, memory->ring.bytes);
    if (memory->board.file >= 0)
        close(memory->board.file);
}
