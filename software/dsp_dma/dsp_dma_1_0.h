/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * Sends and receives packets with the scatter gather DMA, for programs with many packets a second
 *
 * This is only what has to be done for each packet. dsp_coproc_python/sgdma_1_0.py starts and stops the channels, and says what is wrong when
 * one has stopped. While a channel is used from here, nothing else may use it. The registers and the descriptors are in ip/axi_sgdma.
 *
 * No function here waits, except dsp_sleep(). A program does all it can, and then sleeps until an interrupt:
 *
 *     for (;;) {
 *         ... dsp_send() and dsp_receive(), as long as they do something ...
 *         dsp_clear(hardware, channel);          for all of its channels
 *         ... once more: what comes from here on ends the sleep ...
 *         if (!dsp_runs(hardware, channel)) ...
 *         dsp_sleep(hardware, channels, number, seconds);
 *     }
 */
#ifndef DSP_DMA_1_0_H
#define DSP_DMA_1_0_H

#include <stdint.h>

enum { DSP_NOT_YET = 0, DSP_DONE = 1, DSP_TOO_LARGE = -1, DSP_NO_PACKET = -2 };

enum { DSP_ERROR = 1, DSP_SATURATED = 2, DSP_START = 4, DSP_END = 8 };  /* flags of a packet */

/* What differs between the board and a simulation. context goes to each function as it is */
typedef struct {
    void *context;
    uint32_t (*read_register)(void *context, uint32_t offset);
    void (*write_register)(void *context, uint32_t offset, uint32_t value);
    void (*wait_interrupt)(void *context, double seconds);  /* until there is one, or until this time is over */
    double (*now)(void *context);                           /* seconds */
} dsp_hardware;

/* Memory that the DMA can reach. The processor may only touch what belongs to it, between sync_for_cpu and sync_for_device.
 * sync_for_device is also a barrier: what was written before is in memory when it returns, whatever part it is for */
typedef struct {
    void *context;
    uint64_t address;  /* for the DMA */
    void (*write)(void *context, uint64_t offset, const void *data, uint64_t size);
    void (*read)(void *context, uint64_t offset, void *data, uint64_t size);
    void (*sync_for_device)(void *context, uint64_t offset, uint64_t size);
    void (*sync_for_cpu)(void *context, uint64_t offset, uint64_t size);
} dsp_memory;

/* A channel that sgdma_1_0.py has just started, with none of its buffers used yet, or none given to the hardware for dsp_offer().
 * The rest is 0 then */
typedef struct {
    uint32_t window;        /* of its registers */
    uint32_t descriptors;   /* in its ring */
    uint32_t buffer_bytes;  /* of the buffer that each of them has */
    dsp_memory ring, buffers;
    uint32_t next;          /* the next descriptor for software */
    uint32_t released;      /* from software, and with dsp_offer(): those before this one are free again */
    uint32_t filled;        /* to software: bytes of a packet that has not arrived completely */
} dsp_channel;

/* Sends a packet: a header, which is copied, and samples that are in memory for the DMA already, after their sync_for_device.
 * The header is a multiple of 16 bytes and fits into a buffer. The samples are a multiple of 4 bytes, and begin at a multiple of 16.
 * DSP_NOT_YET if there are not two free descriptors. The samples must stay as they are until dsp_sent() */
int dsp_send(const dsp_hardware *hardware, dsp_channel *channel, const void *header, uint32_t header_bytes, uint64_t samples,
             uint32_t sample_bytes);

/* 1 if the DMA has read all packets, so that their samples can be written over, after a sync_for_cpu */
int dsp_sent(const dsp_hardware *hardware, dsp_channel *channel);

/* Takes what has come of the next packet. It may be in several buffers. DSP_DONE when it is complete. Until then the next call needs the
 * same data. DSP_TOO_LARGE if there is not enough room, and DSP_NO_PACKET if the first buffer is not the start of one. After these two the channel has
 * to be stopped */
int dsp_receive(const dsp_hardware *hardware, dsp_channel *channel, void *data, uint32_t room, uint32_t *size, uint32_t *flags);

/* To software, with memory of your own in the place of dsp_receive() and the buffers of the channel. So the results of the FPGA are where they
 * are needed, and nobody copies them. The channel has to be started without buffers.
 * A packet takes one after the other of these pieces of memory: each until it is full, or until the packet ends. The next packet begins in
 * the next one. address and bytes: multiples of 256, after the sync_for_device of this memory. DSP_NOT_YET if there is no free descriptor.
 * interrupt: whether it is an event when this one is done */
int dsp_offer(const dsp_hardware *hardware, dsp_channel *channel, uint64_t address, uint32_t bytes, int interrupt);

/* What is in the oldest piece of memory that was offered. Its sync_for_cpu is up to you. DSP_NOT_YET as long as the hardware has it.
 * flags: also DSP_START and DSP_END, if the packet starts or ends there. The two others are only there with DSP_END */
int dsp_filled(const dsp_hardware *hardware, dsp_channel *channel, uint32_t *bytes, uint32_t *flags);

/* Forgets the events of the channel up to now */
void dsp_clear(const dsp_hardware *hardware, const dsp_channel *channel);

/* 0 if the channel has stopped: by an error, or because somebody has stopped it */
int dsp_runs(const dsp_hardware *hardware, const dsp_channel *channel);

/* Until one of these channels has an event, also one that has come since dsp_clear(), or until the time is over */
void dsp_sleep(const dsp_hardware *hardware, dsp_channel *const *channels, uint32_t number, double seconds);

/* The hardware of the board, for programs that have opened it: what kr260_1_0.py has in its Registers and Regions */
typedef struct {
    volatile uint32_t *registers;
    const char *device;  /* of UIO, for the interrupt */
} dsp_board;

typedef struct {
    uint8_t *data;       /* where the region is in this program */
    uint64_t start;      /* of this memory in the region */
    int file;            /* of the region. -1 without caches: then a sync is only the barrier */
    int device_writes;
    int is_ring;
} dsp_board_memory;

dsp_hardware dsp_board_hardware(dsp_board *board);
dsp_memory dsp_board_buffer(dsp_board_memory *memory, uint64_t address);

#endif
