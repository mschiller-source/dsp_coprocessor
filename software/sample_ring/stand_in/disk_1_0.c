/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * A disk with problems, for tests of record_samples_1_0.c. It gets in front of the C library with LD_PRELOAD, and the environment says what is wrong:
 *
 *     DISK_ROOM    bytes for all files of the program together. What does not fit is refused, and a file that gets shorter makes room again
 *     DISK_LATE    bytes for all files together. What comes behind them is taken and forgotten. The program hears that only when it asks if all is
 *                  written, and only once. That is how a file server does it
 *     DISK_STALL   "BYTES SECONDS": the first write behind so many bytes takes so long
 *     DISK_SLOW    seconds that each pwrite() takes, however much it writes
 *     DISK_RATE    bytes that pwrite() writes in a second
 *     DISK_SYNC    seconds that each fdatasync() takes
 *     DISK_FREE    a file with the number of bytes that are free, for fstatvfs()
 *     DISK_NFS     if it is there: a file that is deleted while it is open only gets another name. That is how NFS does it. Here it keeps that name
 *
 * And some that are about the computer:
 *
 *     DISK_MEMORY  kB of memory that are available, as /proc/meminfo says
 *     DISK_SWAP    kB of swap that it has, together with DISK_MEMORY. The program may not lock any memory then
 *     DISK_LOOK    seconds that each statx() takes. The program looks with it if a ring is still the same, after it has copied samples of it. So it stands
 *                  still between one ring and the next, as if the processor had other things to do
 *
 * Only what is written with pwrite() and write() counts, and only for files. The program must not open them a second time.
 */
#define _GNU_SOURCE

#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/statfs.h>
#include <sys/statvfs.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

enum { MOST_FILES = 64 };

static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static long long sizes[MOST_FILES];
static int forgotten[MOST_FILES];

static int is_file(int file) {
    struct stat info;
    return file >= 0 && file < MOST_FILES && fstat(file, &info) == 0 && S_ISREG(info.st_mode);
}

static void wait_for(double seconds) {
    nanosleep(&(struct timespec){(time_t)seconds, (long)((seconds - (double)(time_t)seconds) * 1e9)}, NULL);
}

/* Whether a file can get this size with this room for all of them (NULL: any), and the wait before it */
static int fits(int file, long long size, const char *room) {
    static int stalled;
    const char *stall = getenv("DISK_STALL");
    long long all = size, bytes;
    double seconds = 0;
    pthread_mutex_lock(&lock);
    for (int n = 0; n < MOST_FILES; n++)
        all += n == file ? 0 : sizes[n];
    const int good = !room || all <= atoll(room);
    if (good && size > sizes[file])
        sizes[file] = size;
    const int waits = !stalled && stall && sscanf(stall, "%lld %lf", &bytes, &seconds) == 2 && all > bytes;
    stalled |= waits;
    pthread_mutex_unlock(&lock);
    if (waits)
        wait_for(seconds);
    return good;
}

ssize_t pwrite(int file, const void *data, size_t bytes, off_t offset) {
    if (getenv("DISK_SLOW"))
        wait_for(atof(getenv("DISK_SLOW")));
    if (getenv("DISK_RATE"))
        wait_for((double)bytes / atof(getenv("DISK_RATE")));
    const char *late = getenv("DISK_LATE");
    if (is_file(file) && !fits(file, (long long)offset + (long long)bytes, late ? late : getenv("DISK_ROOM"))) {
        if (late) {
            forgotten[file] = 1;
            return (ssize_t)bytes;
        }
        errno = ENOSPC;
        return -1;
    }
    return syscall(SYS_pwrite64, file, data, bytes, offset);
}

ssize_t write(int file, const void *data, size_t bytes) {
    if (is_file(file)) {
        const off_t place = lseek(file, 0, SEEK_CUR);
        if (!fits(file, (long long)place + (long long)bytes, getenv("DISK_ROOM"))) {
            errno = ENOSPC;
            return -1;
        }
    }
    return syscall(SYS_write, file, data, bytes);
}

int ftruncate(int file, off_t size) {
    if (is_file(file)) {
        pthread_mutex_lock(&lock);
        sizes[file] = size;
        pthread_mutex_unlock(&lock);
    }
    return (int)syscall(SYS_ftruncate, file, size);
}

int unlinkat(int folder, const char *name, int flags) {
    struct stat wanted, info;
    if (getenv("DISK_NFS") && fstatat(folder, name, &wanted, 0) == 0)
        for (int n = 0; n < MOST_FILES; n++)
            if (is_file(n) && fstat(n, &info) == 0 && info.st_dev == wanted.st_dev && info.st_ino == wanted.st_ino) {
                char other[32];
                snprintf(other, sizeof other, ".nfs%d", n);
                return renameat(folder, name, folder, other);
            }
    return (int)syscall(SYS_unlinkat, folder, name, flags);
}

int fdatasync(int file) {
    if (getenv("DISK_SYNC"))
        wait_for(atof(getenv("DISK_SYNC")));
    if (file >= 0 && file < MOST_FILES && forgotten[file]) {
        forgotten[file] = 0;
        errno = EIO;
        return -1;
    }
    return (int)syscall(SYS_fdatasync, file);
}

int fstatvfs(int file, struct statvfs *info) {
    struct statfs real;
    double bytes;
    FILE *in = getenv("DISK_FREE") ? fopen(getenv("DISK_FREE"), "r") : NULL;
    if (fstatfs(file, &real) < 0)
        return -1;
    *info = (struct statvfs){.f_blocks = real.f_blocks, .f_bavail = real.f_bavail, .f_frsize = (unsigned long)real.f_frsize};
    if (in && fscanf(in, "%lf", &bytes) == 1)
        *info = (struct statvfs){.f_blocks = 1, .f_bavail = (fsblkcnt_t)bytes, .f_frsize = 1};
    if (in)
        fclose(in);
    return 0;
}

int close(int file) {
    if (is_file(file)) {
        pthread_mutex_lock(&lock);
        sizes[file] = 0; /* only recording.json is closed before the end. It takes the place of the one before */
        pthread_mutex_unlock(&lock);
    }
    return (int)syscall(SYS_close, file);
}

int statx(int folder, const char *restrict name, int flags, unsigned mask, struct statx *restrict info) {
    if (getenv("DISK_LOOK"))
        wait_for(atof(getenv("DISK_LOOK")));
    return (int)syscall(SYS_statx, folder, name, flags, mask, info);
}

FILE *fopen(const char *name, const char *mode) {
    static char text[128];
    const char *swap = getenv("DISK_SWAP");
    if (!getenv("DISK_MEMORY") || strcmp(name, "/proc/meminfo"))
        return fopen64(name, mode);
    snprintf(text, sizeof text, "MemTotal: 1 kB\nMemAvailable: %s kB\nSwapTotal: %s kB\n", getenv("DISK_MEMORY"), swap ? swap : "0");
    return fmemopen(text, strlen(text), "r");
}

int mlock(const void *data, size_t bytes) {
    if (getenv("DISK_SWAP")) {
        errno = ENOMEM;
        return -1;
    }
    return (int)syscall(SYS_mlock, data, bytes);
}
