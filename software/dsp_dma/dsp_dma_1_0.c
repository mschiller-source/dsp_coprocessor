/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * See dsp_dma_1_0.h
 */
#define _POSIX_C_SOURCE 200809L

#include "dsp_dma_1_0.h"

#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stdatomic.h>
#include <string.h>
#include <sys/ioctl.h>
#include <time.h>
#include <unistd.h>

/* The registers of a channel, and the bits in them: axi_sgdma_channel_regs_1_0 */
enum { CONTROL = 0x00, STATUS = 0x04, TAIL = 0x14, HEAD = 0x18, IRQ_ENABLE = 0x1C, IRQ_PENDING = 0x20 };
#define CONTROL_ENABLE 0x1u
#define STATUS_ERROR 0x70u
#define EVENT_DONE 0x1u
#define EVENT_ERROR 0x2u

/* A descriptor: address, length and flags, status, 0 */
#define DESCRIPTOR_BYTES 32u
#define STATUS_OFFSET 16u
#define LAST (1ull << 32)
#define INTERRUPT (1ull << 33)
#define DONE (1ull << 32)
#define END (1ull << 33)
#define SATURATED (1ull << 34)
#define ERROR (1ull << 35)
#define START (1ull << 36)

static uint32_t get(const dsp_hardware *hardware, const dsp_channel *channel, uint32_t offset) {
    return hardware->read_register(hardware->context, channel->window + offset);
}

static void set(const dsp_hardware *hardware, const dsp_channel *channel, uint32_t offset, uint32_t value) {
    hardware->write_register(hardware->context, channel->window + offset, value);
}

static uint32_t after(const dsp_channel *channel, uint32_t index) {
    return index + 1 == channel->descriptors ? 0 : index + 1;
}

/* The processor is little endian, as the DMA */
static void write_descriptor(const dsp_channel *channel, uint32_t index, uint64_t address, uint64_t length_and_flags) {
    const uint64_t words[4] = {address, length_and_flags, 0, 0};
    const dsp_memory *ring = &channel->ring;
    ring->write(ring->context, (uint64_t)index * DESCRIPTOR_BYTES, words, sizeof words);
    ring->sync_for_device(ring->context, (uint64_t)index * DESCRIPTOR_BYTES, DESCRIPTOR_BYTES);
}

/* Takes back the buffers that the DMA has read */
static void release(const dsp_hardware *hardware, dsp_channel *channel) {
    const uint32_t head = get(hardware, channel, HEAD);
    const dsp_memory *buffers = &channel->buffers;
    if (head >= channel->descriptors)
        return;  /* there is no such one: the hardware does not answer */
    for (; channel->released != head; channel->released = after(channel, channel->released))
        buffers->sync_for_cpu(buffers->context, (uint64_t)channel->released * channel->buffer_bytes, channel->buffer_bytes);
}

/* One stays free: with all of them in use TAIL would be HEAD, as with none */
static uint32_t free_descriptors(const dsp_channel *channel) {
    return (channel->released + channel->descriptors - channel->next - 1) % channel->descriptors;
}

int dsp_send(const dsp_hardware *hardware, dsp_channel *channel, const void *header, uint32_t header_bytes, uint64_t samples,
             uint32_t sample_bytes) {
    if (!header_bytes || header_bytes % 16 || header_bytes > channel->buffer_bytes || !sample_bytes || sample_bytes % 4 || samples % 16)
        return DSP_TOO_LARGE;
    if (free_descriptors(channel) < 2)
        release(hardware, channel);
    if (free_descriptors(channel) < 2)
        return DSP_NOT_YET;
    const dsp_memory *buffers = &channel->buffers;
    const uint64_t offset = (uint64_t)channel->next * channel->buffer_bytes;
    buffers->write(buffers->context, offset, header, header_bytes);
    buffers->sync_for_device(buffers->context, offset, header_bytes);
    write_descriptor(channel, channel->next, buffers->address + offset, header_bytes);
    channel->next = after(channel, channel->next);
    write_descriptor(channel, channel->next, samples, sample_bytes | LAST | INTERRUPT);
    channel->next = after(channel, channel->next);
    set(hardware, channel, TAIL, channel->next);
    return DSP_DONE;
}

int dsp_sent(const dsp_hardware *hardware, dsp_channel *channel) {
    if (channel->released != channel->next)
        release(hardware, channel);
    return channel->released == channel->next;
}

int dsp_receive(const dsp_hardware *hardware, dsp_channel *channel, void *data, uint32_t room, uint32_t *size, uint32_t *flags) {
    const dsp_memory *ring = &channel->ring, *buffers = &channel->buffers;
    for (;;) {
        uint64_t status = 0;
        ring->read(ring->context, (uint64_t)channel->next * DESCRIPTOR_BYTES + STATUS_OFFSET, &status, sizeof status);
        if (!(status & DONE))
            return DSP_NOT_YET;
        const uint32_t bytes = (uint32_t)status;
        if (!(status & START) != !!channel->filled)
            return DSP_NO_PACKET;
        if (bytes > channel->buffer_bytes || bytes > room - channel->filled)
            return DSP_TOO_LARGE;
        const uint64_t offset = (uint64_t)channel->next * channel->buffer_bytes;
        buffers->sync_for_cpu(buffers->context, offset, channel->buffer_bytes);
        buffers->read(buffers->context, offset, (uint8_t *)data + channel->filled, bytes);
        buffers->sync_for_device(buffers->context, offset, channel->buffer_bytes);
        channel->filled += bytes;
        write_descriptor(channel, channel->next, buffers->address + offset, channel->buffer_bytes | INTERRUPT);
        /* The one before this is given back: this one stays, so that TAIL never catches up with HEAD */
        set(hardware, channel, TAIL, channel->next);
        channel->next = after(channel, channel->next);
        if (status & END) {
            *size = channel->filled;
            *flags = (status & ERROR ? DSP_ERROR : 0u) | (status & SATURATED ? DSP_SATURATED : 0u);
            channel->filled = 0;
            return DSP_DONE;
        }
    }
}

int dsp_offer(const dsp_hardware *hardware, dsp_channel *channel, uint64_t address, uint32_t bytes, int interrupt) {
    if (!bytes || bytes % 256 || address % 256)
        return DSP_TOO_LARGE;
    if (!free_descriptors(channel))
        return DSP_NOT_YET;
    write_descriptor(channel, channel->next, address, bytes | (interrupt ? INTERRUPT : 0));
    channel->next = after(channel, channel->next);
    set(hardware, channel, TAIL, channel->next);
    return DSP_DONE;
}

int dsp_filled(const dsp_hardware *hardware, dsp_channel *channel, uint32_t *bytes, uint32_t *flags) {
    (void)hardware;
    uint64_t status = 0;
    if (channel->released == channel->next)
        return DSP_NOT_YET;
    channel->ring.read(channel->ring.context, (uint64_t)channel->released * DESCRIPTOR_BYTES + STATUS_OFFSET, &status, sizeof status);
    if (!(status & DONE))
        return DSP_NOT_YET;
    *bytes = (uint32_t)status;
    *flags = (status & START ? DSP_START : 0u) | (status & END ? DSP_END : 0u);
    if (status & END)
        *flags |= (status & ERROR ? DSP_ERROR : 0u) | (status & SATURATED ? DSP_SATURATED : 0u);
    channel->released = after(channel, channel->released);
    return DSP_DONE;
}

void dsp_clear(const dsp_hardware *hardware, const dsp_channel *channel) {
    set(hardware, channel, IRQ_PENDING, EVENT_DONE);
}

int dsp_runs(const dsp_hardware *hardware, const dsp_channel *channel) {
    return !(get(hardware, channel, STATUS) & STATUS_ERROR) && get(hardware, channel, CONTROL) & CONTROL_ENABLE;
}

void dsp_sleep(const dsp_hardware *hardware, dsp_channel *const *channels, uint32_t number, double seconds) {
    /* The interrupt is for all channels together, and an event that nobody waits for would keep it active. So it is only on during a sleep */
    for (uint32_t n = 0; n < number; n++)
        set(hardware, channels[n], IRQ_ENABLE, EVENT_DONE | EVENT_ERROR);
    hardware->wait_interrupt(hardware->context, seconds);
    for (uint32_t n = 0; n < number; n++)
        set(hardware, channels[n], IRQ_ENABLE, 0);
}

/* ---------------------------------------------------------------- the board --------------------------------------------------------------- */

static uint32_t board_read(void *context, uint32_t offset) {
    return ((const dsp_board *)context)->registers[offset / 4];
}

static void board_write(void *context, uint32_t offset, uint32_t value) {
    ((const dsp_board *)context)->registers[offset / 4] = value;
}

static double board_now(void *context) {
    (void)context;
    struct timespec time;
    clock_gettime(CLOCK_MONOTONIC, &time);
    return (double)time.tv_sec + (double)time.tv_nsec * 1e-9;
}

static void board_wait(void *context, double seconds) {
    /* Linux counts the interrupts for every open file. With one of its own, no thread can miss what another one has seen */
    const int file = open(((const dsp_board *)context)->device, O_RDWR | O_CLOEXEC);
    const uint32_t on = 1;
    if (file < 0)
        return;
    /* Linux has switched the interrupt off when it came. If it is still active, it comes again at once */
    if (write(file, &on, sizeof on) == (ssize_t)sizeof on) {
        struct pollfd interrupt = {.fd = file, .events = POLLIN};
        poll(&interrupt, 1, seconds > 0 ? (int)(seconds * 1000) + 1 : 0);
    }
    close(file);
}

/* For everybody that sees the memory, not only for the other processors as the fence of C */
static void barrier(void) {
    atomic_thread_fence(memory_order_seq_cst);
#ifdef __aarch64__
    __asm__ volatile("dsb sy" : : : "memory");
#endif
}

/* The ring is in no cache, and the DMA uses it at the same time. So each of its words is written and read with one access: memcpy() may use
 * others, and some of them are not allowed there */
static void board_copy_in(void *context, uint64_t offset, const void *data, uint64_t size) {
    const dsp_board_memory *memory = context;
    uint8_t *place = memory->data + memory->start + offset;
    if (!memory->is_ring) {
        memcpy(place, data, size);
        return;
    }
    for (uint64_t n = 0; n < size / 8; n++)
        ((volatile uint64_t *)(void *)place)[n] = ((const uint64_t *)data)[n];
}

static void board_copy_out(void *context, uint64_t offset, void *data, uint64_t size) {
    const dsp_board_memory *memory = context;
    const uint8_t *place = memory->data + memory->start + offset;
    if (!memory->is_ring) {
        memcpy(data, place, size);
        return;
    }
    for (uint64_t n = 0; n < size / 8; n++)
        ((uint64_t *)data)[n] = ((const volatile uint64_t *)(const void *)place)[n];
}

/* Writes the cache to memory, or forgets what is in it, with the requests of u-dma-buf: _IOW('U', 5 and 6, uint64_t) */
static void board_sync(const dsp_board_memory *memory, unsigned long request, uint64_t offset, uint64_t size) {
    enum { CACHE_LINE = 64, TO_DEVICE = 1, FROM_DEVICE = 2 };
    barrier();
    if (memory->file < 0)
        return;
    const uint64_t first = (memory->start + offset) / CACHE_LINE * CACHE_LINE;
    const uint64_t lines = (memory->start + offset + size - first + CACHE_LINE - 1) / CACHE_LINE * CACHE_LINE;
    const uint64_t direction = memory->device_writes ? FROM_DEVICE : TO_DEVICE;
    const uint64_t command = first << 32 | lines | direction << 2 | 1;
    while (ioctl(memory->file, request, &command) < 0 && errno == EINTR)
        ;
}

static void board_sync_for_cpu(void *context, uint64_t offset, uint64_t size) {
    board_sync(context, 0x40085505ul, offset, size);
}

static void board_sync_for_device(void *context, uint64_t offset, uint64_t size) {
    board_sync(context, 0x40085506ul, offset, size);
}

dsp_hardware dsp_board_hardware(dsp_board *board) {
    return (dsp_hardware){board, board_read, board_write, board_wait, board_now};
}

dsp_memory dsp_board_buffer(dsp_board_memory *memory, uint64_t address) {
    return (dsp_memory){memory, address, board_copy_in, board_copy_out, board_sync_for_device, board_sync_for_cpu};
}
