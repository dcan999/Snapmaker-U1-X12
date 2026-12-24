// Optional U1-X12 AHUB INA238 acquisition.
// SPDX-License-Identifier: GPL-3.0-or-later

#include <stdint.h>
#include "basecmd.h"
#include "board/gpio.h"
#include "board/misc.h"
#include "command.h"
#include "hardware/structs/sio.h"
#include "sched.h"
#include "sensor_bulk.h"

#define SDA (1u << 4)
#define SCL (1u << 3)
#define LINES (SDA | SCL)
#define HALF_CYCLE_US 5
#define TRANSFER_US 650
#define STRETCH_US 20
#define PAIR_US 3800
#define RETRY_US 1000000
#define AUDIT_US 500000
#define FRAME_BYTES 17u

#define INA_CONFIG 0x00
#define INA_ADC_CONFIG 0x01
#define INA_SHUNT 0x04
#define INA_BUS 0x05
#define INA_MANUFACTURER 0x3e
#define INA_DEVICE 0x3f
#define INA_RANGE 0x0010
// Continuous shunt + bus, 280 us each, one conversion per result.
#define INA_ADC 0xb6c0

DECL_CONSTANT("U1X12_DPM_REV", 1);

// SIO output latches stay low. Toggling output enable makes both pins open
// drain without touching the AHUB boot, enable, ADC or watchdog registers.
static void
release(uint32_t lines)
{
    sio_hw->gpio_oe_clr = lines;
}

static void
pull_low(uint32_t lines)
{
    sio_hw->gpio_oe_set = lines;
}

static uint8_t
line_high(uint32_t line)
{
    return !!(sio_hw->gpio_in & line);
}

static void
half_cycle(void)
{
    uint32_t until = timer_read_time() + timer_from_us(HALF_CYCLE_US);
    while (timer_is_before(timer_read_time(), until))
        ;
}

static uint8_t
raise_clock(uint32_t deadline)
{
    uint32_t stretch = timer_read_time() + timer_from_us(STRETCH_US);
    release(SCL);
    while (!line_high(SCL)) {
        uint32_t now = timer_read_time();
        if (!timer_is_before(now, stretch) || !timer_is_before(now, deadline))
            return 0;
    }
    return timer_is_before(timer_read_time(), deadline);
}

static uint8_t
start(uint32_t deadline)
{
    release(SDA);
    half_cycle();
    if (!raise_clock(deadline))
        return 0;
    half_cycle();
    if (!line_high(SDA))
        return 0;
    pull_low(SDA);
    half_cycle();
    pull_low(SCL);
    return 1;
}

static uint8_t
clock_bit(uint8_t bit, uint8_t *received, uint32_t deadline)
{
    if (bit)
        release(SDA);
    else
        pull_low(SDA);
    half_cycle();
    if (!raise_clock(deadline))
        return 0;
    half_cycle();
    *received = line_high(SDA);
    pull_low(SCL);
    return 1;
}

static uint8_t
write_byte(uint8_t byte, uint32_t deadline)
{
    uint8_t received;
    for (uint8_t mask = 0x80; mask; mask >>= 1)
        if (!clock_bit(byte & mask, &received, deadline))
            return 0;
    return clock_bit(1, &received, deadline) && !received;
}

static uint8_t
read_byte(uint8_t *byte, uint8_t last, uint32_t deadline)
{
    uint8_t received, value = 0;
    for (uint8_t i = 0; i < 8; ++i) {
        if (!clock_bit(1, &received, deadline))
            return 0;
        value = (value << 1) | received;
    }
    *byte = value;
    return clock_bit(last, &received, deadline);
}

static uint8_t
transfer(uint8_t addr, uint8_t reg, uint16_t *value, uint8_t read)
{
    uint32_t deadline = timer_read_time() + timer_from_us(TRANSFER_US);
    uint8_t started = start(deadline);
    uint8_t ok = started && write_byte(addr << 1, deadline)
        && write_byte(reg, deadline);
    if (ok && read) {
        uint8_t high, low;
        ok = start(deadline) && write_byte((addr << 1) | 1, deadline)
            && read_byte(&high, 0, deadline) && read_byte(&low, 1, deadline);
        if (ok)
            *value = ((uint16_t)high << 8) | low;
    } else if (ok) {
        ok = write_byte(*value >> 8, deadline) && write_byte(*value, deadline);
    }

    // End a NACK like any other completed transaction. A stuck line or
    // expired transfer instead leaves both pins released for the next try.
    if (started && !line_high(SCL)
        && timer_is_before(timer_read_time(), deadline)) {
        pull_low(SDA);
        half_cycle();
        if (raise_clock(deadline)) {
            half_cycle();
            release(SDA);
            half_cycle();
        } else {
            ok = 0;
        }
    }
    release(LINES);
    return ok && line_high(SCL) && line_high(SDA);
}

enum init_step {
    PROBE_MFG, PROBE_MODEL, WRITE_RANGE, WRITE_ADC, CHECK_RANGE, CHECK_ADC,
    ONLINE,
};

struct ina238 {
    uint32_t retry_at, audit_at;
    uint8_t addr, step, verify_adc;
    uint8_t backed_off;
};

struct dpm {
    struct timer timer;
    struct sensor_bulk bulk;
    struct ina238 channel[2];
    uint32_t interval, frame_clock, bench_until;
    uint16_t next_seq, frame_seq;
    uint16_t shunt[2], bus[2];
    uint8_t stage, current_ok, valid, oid, epoch, fast;
    volatile uint8_t active;
};

static struct dpm *monitor;
static struct task_wake sample_wake;

static void
back_off(struct ina238 *channel, uint32_t now)
{
    channel->step = PROBE_MFG;
    channel->backed_off = 1;
    channel->retry_at = now + timer_from_us(RETRY_US);
}

static void
init_channel(struct ina238 *channel, uint32_t now)
{
    if (channel->backed_off && timer_is_before(now, channel->retry_at))
        return;
    channel->backed_off = 0;

    uint16_t value = 0;
    uint8_t ok;
    switch (channel->step) {
    case PROBE_MFG:
        ok = transfer(channel->addr, INA_MANUFACTURER, &value, 1)
            && value == 0x5449;
        break;
    case PROBE_MODEL:
        ok = transfer(channel->addr, INA_DEVICE, &value, 1)
            && (value >> 4) == 0x238;
        break;
    case WRITE_RANGE:
        value = INA_RANGE;
        ok = transfer(channel->addr, INA_CONFIG, &value, 0);
        break;
    case WRITE_ADC:
        value = INA_ADC;
        ok = transfer(channel->addr, INA_ADC_CONFIG, &value, 0);
        break;
    case CHECK_RANGE:
        ok = transfer(channel->addr, INA_CONFIG, &value, 1)
            && value == INA_RANGE;
        break;
    default:
        ok = transfer(channel->addr, INA_ADC_CONFIG, &value, 1)
            && value == INA_ADC;
    }
    if (ok) {
        if (++channel->step == ONLINE) {
            channel->audit_at = now + timer_from_us(AUDIT_US);
            channel->verify_adc = 0;
        }
    } else {
        back_off(channel, now);
    }
}

static void
read_current(struct dpm *dpm, uint8_t index, uint32_t now)
{
    struct ina238 *channel = &dpm->channel[index];
    if (channel->step != ONLINE) {
        init_channel(channel, now);
        return;
    }
    if (transfer(channel->addr, INA_SHUNT, &dpm->shunt[index], 1))
        dpm->current_ok |= 1u << index;
    else
        back_off(channel, now);
}

static void
read_voltage(struct dpm *dpm, uint8_t index, uint32_t now)
{
    if (!(dpm->current_ok & (1u << index)))
        return;
    struct ina238 *channel = &dpm->channel[index];
    if (transfer(channel->addr, INA_BUS, &dpm->bus[index], 1)
        && !(dpm->bus[index] & 0x8000))
        dpm->valid |= 1u << index;
    else
        back_off(channel, now);
}

static void
audit_channel(struct dpm *dpm, uint8_t index, uint32_t now)
{
    struct ina238 *channel = &dpm->channel[index];
    if (!(dpm->valid & (1u << index))
        || timer_is_before(now, channel->audit_at))
        return;
    uint16_t value;
    uint8_t reg = channel->verify_adc ? INA_ADC_CONFIG : INA_CONFIG;
    uint16_t expected = channel->verify_adc ? INA_ADC : INA_RANGE;
    if (transfer(channel->addr, reg, &value, 1) && value == expected) {
        channel->verify_adc ^= 1;
        channel->audit_at = now + timer_from_us(AUDIT_US);
    } else {
        dpm->valid &= ~(1u << index);
        back_off(channel, now);
    }
}

static void
write_le16(uint8_t *dest, uint16_t value)
{
    dest[0] = value;
    dest[1] = value >> 8;
}

static void
report_pair(struct dpm *dpm, uint32_t elapsed)
{
    uint8_t *data = &dpm->bulk.data[dpm->bulk.data_count];
    write_le16(data, dpm->frame_clock);
    write_le16(data + 2, dpm->frame_clock >> 16);
    write_le16(data + 4, dpm->frame_seq);
    data[6] = (dpm->epoch << 3) | (dpm->fast << 2) | dpm->valid;
    for (uint8_t index = 0; index < 2; ++index) {
        uint8_t valid = dpm->valid & (1u << index);
        write_le16(data + 7 + 4 * index, valid ? dpm->shunt[index] : 0);
        write_le16(data + 9 + 4 * index, valid ? dpm->bus[index] : 0);
    }
    uint32_t elapsed_us = elapsed / timer_from_us(1);
    write_le16(data + 15, elapsed_us > 65535 ? 65535 : elapsed_us);
    dpm->bulk.data_count += FRAME_BYTES;
    if (dpm->bulk.data_count + FRAME_BYTES > sizeof(dpm->bulk.data))
        sensor_bulk_report(&dpm->bulk, dpm->oid);
}

static uint_fast8_t
sample_due(struct timer *timer)
{
    struct dpm *dpm = container_of(timer, struct dpm, timer);
    uint32_t now = timer_read_time();
    uint16_t seq = dpm->next_seq++;
    if (!dpm->active) {
        if (dpm->fast && !timer_is_before(now, dpm->bench_until)) {
            dpm->fast = 0;
            dpm->interval = timer_from_us(20000);
        }
        dpm->frame_seq = seq;
        dpm->frame_clock = now;
        dpm->active = 1;
        sched_wake_task(&sample_wake);
    }
    // Keep the original cadence and let a busy frame drop a deadline.
    timer->waketime += dpm->interval;
    return SF_RESCHEDULE;
}

void
dpm_task(void)
{
    if (!sched_check_wake(&sample_wake) || !monitor || !monitor->active)
        return;
    struct dpm *dpm = monitor;
    uint32_t now = timer_read_time();
    if (now - dpm->frame_clock > timer_from_us(PAIR_US)) {
        dpm->valid = 0;
        dpm->stage = 6;
    } else if (dpm->stage < 2) {
        read_current(dpm, dpm->stage++, now);
    } else if (dpm->stage < 4) {
        read_voltage(dpm, dpm->stage++ - 2, now);
    } else {
        audit_channel(dpm, dpm->stage++ - 4, now);
    }
    // One bounded transaction per cooperative task pass. Timer IRQs stay
    // enabled and the other native tasks run between DPM transactions.
    if (dpm->stage < 6) {
        sched_wake_task(&sample_wake);
        return;
    }

    uint32_t elapsed = timer_read_time() - dpm->frame_clock;
    if (elapsed > timer_from_us(PAIR_US))
        dpm->valid = 0;
    report_pair(dpm, elapsed);
    dpm->stage = dpm->current_ok = dpm->valid = 0;
    dpm->active = 0;
}
DECL_TASK(dpm_task);

void
command_config_u1x12_dpm(uint32_t *args)
{
    uint8_t first = args[1], second = args[2];
    if (monitor || first < 0x40 || first > 0x4f || second < 0x40
        || second > 0x4f || first == second)
        return;
    struct dpm *dpm = oid_alloc(args[0], command_config_u1x12_dpm, sizeof(*dpm));
    dpm->oid = args[0];
    dpm->channel[0].addr = first;
    dpm->channel[1].addr = second;
    dpm->timer.func = sample_due;
    gpio_in_setup(4, 0);
    gpio_in_setup(3, 0);
    sio_hw->gpio_clr = LINES;
    monitor = dpm;
}
DECL_COMMAND(command_config_u1x12_dpm,
             "config_u1x12_dpm oid=%c addr1=%c addr2=%c");

void
command_query_u1x12_dpm(uint32_t *args)
{
    struct dpm *dpm = monitor;
    uint8_t hz = args[1];
    if (!dpm || dpm->oid != args[0] || (hz && hz != 50 && hz != 200))
        return;
    sched_del_timer(&dpm->timer);
    dpm->active = dpm->stage = dpm->current_ok = dpm->valid = 0;
    dpm->next_seq = 0;
    sensor_bulk_reset(&dpm->bulk);
    dpm->epoch = args[2] & 0x1f;
    dpm->fast = hz == 200;
    if (hz) {
        dpm->bench_until = timer_read_time() + timer_from_us(120000000);
        dpm->interval = timer_from_us(1000000 / hz);
        dpm->timer.waketime = timer_read_time() + dpm->interval;
        sched_add_timer(&dpm->timer);
    }
}
DECL_COMMAND(command_query_u1x12_dpm, "query_u1x12_dpm oid=%c hz=%c epoch=%c");

void
dpm_shutdown(void)
{
    if (monitor) {
        monitor->active = 0;
        release(LINES);
    }
}
DECL_SHUTDOWN(dpm_shutdown);
