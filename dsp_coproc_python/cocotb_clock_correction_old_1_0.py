# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""clock_correction with the correction switched off, next to channelizer_registers, which it replaces: the same samples with the same times"""
from vcst.utils import set_top_level

from dsp_coproc_python.coco_clock_correction_1_0 import FASTEST, ON, STEPS, Bench
from dsp_coproc_python.coco_helpers_1_0 import parameterize_test

set_top_level("clock_correction_cocotb_1_0", "entity", "dsp_coproc")

DELAY = 200  # clocks. The old block gets everything so much later, so that its first sample can be the one that the path of the new one began with


class Both(Bench):
    def __init__(self, dut, **options):
        super().__init__(dut, inside=dut.correction, **options)
        self.late, self.old, self.history = [], [], []
        for name in ("i_old_write", "i_old_write_address", "i_old_write_data", "i_old_sample", "i_old_run"):
            getattr(dut, name).value = 0

    def _drive(self):
        """The old block gets the sample, the time and i_run of DELAY clocks ago. What software writes to it is in self.late: (clock, address, value)"""
        write, now = self.write_now, self.now
        super()._drive()
        dut, then = self.dut, now - DELAY
        if write and STEPS <= write[0] < STEPS + 6:
            self.late.append((now + DELAY, *write))
        dut.i_old_sample.value = self._words[max(0, then) % len(self._words)]
        dut.i_old_run.value = self.runs[then] if then >= 0 else 0
        due = [entry for entry in self.late if entry[0] <= now]
        dut.i_old_write.value = int(bool(due))
        if due:
            self.late.remove(due[0])
            assert due[0][0] == now, "two writes in the same clock"
            dut.i_old_write_address.value, dut.i_old_write_data.value = due[0][1:]

    def _look(self):
        super()._look()
        if self.dut.o_old_valid.value == 1:
            then = self.now - DELAY  # the clock in which it would have come without the delay
            self.old.append((then, int(self.dut.o_old_sample.value), (then + self.offsets[then]) % (1 << 64)))

    def _watch(self):
        """Its reset ends 2 clocks after the write that switches it on"""
        before = self.path
        super()._watch()
        if self.path is not before:
            if self.path:
                self.late.append((self.now + DELAY - 2, ON, 1))
            else:
                self.late.append((self.now + DELAY, ON, 0))


async def against_the_old_one(dut, starts: int, most_blocks: int, power_saving: bool):
    """New frequencies before each start. The old block has its samples at times that are those of i_time, the new one has them in o_time"""
    bench = Both(dut, power_saving=power_saving, period=FASTEST, jitter=100)
    rng = bench.rng
    await bench.do_reset()
    compared = 0
    for number in range(starts):
        if number:
            await bench.new_oscillators()
        await bench.next(2 * DELAY)
        found, old = len(bench.found), len(bench.old)
        bench.run = 1
        await bench.write(ON, 1)
        await bench.wait_for_start()
        begin = bench.path.begin
        await bench.next(bench.model.delay + (1 + rng.randint(1, most_blocks)) * bench.period + rng.randrange(bench.period))
        await bench.write(ON, 0)
        await bench.next(2 * DELAY)
        new, old = bench.found[found:], bench.old[old:]
        count = min(len(new), len(old))  # not whole blocks: with power saving the last samples of a block may come too late for the end
        assert count > bench.samples // 2 and abs(len(new) - len(old)) < bench.samples // 2, f"{len(new)} samples, and {len(old)} of the old block"
        for (_, sample, time), (clock, old_sample, old_time) in zip(new[:count], old):
            assert (sample, time) == (old_sample, old_time), f"start {number}: {sample:x} with the time {time}, and not {old_sample:x} with {old_time}"
        assert old[0][0] == begin + bench.period + bench.model.delay
        compared += count
    bench.check()
    dut._log.info(f"{compared} samples are the same, with the same times")


async def same_registers(dut, power_saving):
    """A program for the old block does not see another one, but for the version"""
    bench = Both(dut, power_saving=power_saving)
    await bench.do_reset()
    await bench.new_oscillators()
    await bench.switch(0)
    await bench.next(2 * DELAY)
    for address in (*range(96, 105), 95, 105, 200):
        value = await bench.read(address)
        assert value == dut.o_old_read_data.value.to_unsigned() + (address == ON), f"address {address}"


for saving, end in ((False, ""), (True, "_power_saving")):
    parameterize_test(against_the_old_one, "old" + end, starts=5, most_blocks=4, power_saving=saving, limit_ms=30)
    parameterize_test(against_the_old_one, "real_blocks" + end, starts=1, most_blocks=1, power_saving=saving, limit_ms=30)
    parameterize_test(same_registers, "old_registers" + end, power_saving=saving, limit_ms=30)
