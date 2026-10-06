# EXG_34DA4082 timestamped BLE protocol

This document records the protocol observed from the development firmware on
2026-09-30.  It is based on 2,797 `TS01` frames and 61 successful clock
exchanges captured from `EXG_34DA4082`; fields marked reserved remain empirical,
not vendor-confirmed.

## BLE service

The device exposes Nordic UART Service (NUS):

| Direction | UUID | Properties |
|---|---|---|
| PC to sensor (RX) | `6e400002-b5a3-f393-e0a9-e50e24dcca9e` | write, write-without-response |
| Sensor to PC (TX) | `6e400003-b5a3-f393-e0a9-e50e24dcca9e` | notify |

Treat notifications as byte-stream fragments.  The measured stack delivered
one 232-byte data frame or one 14-byte reply per notification, but the receiver
must also handle fragmentation, coalescing, noise, and interleaving.

## `TS01` signal frame (232 bytes)

All multi-byte integers are little-endian.

| Offset | Size | Meaning |
|---:|---:|---|
| 0 | 2 | frame magic `AD DE` |
| 2 | 4 | ASCII version `TS01` |
| 6 | 4 | first sample RTC tick; only the low 24 bits are valid |
| 10 | 4 | last sample RTC tick; only the low 24 bits are valid |
| 14 | 6 | reserved; always zero in all captured frames |
| 20 | 52 | channel 1: 13 sample records |
| 72 | 52 | channel 2: 13 sample records |
| 124 | 52 | channel 3: 13 sample records |
| 176 | 52 | channel 4: 13 sample records |
| 228 | 2 | trailer `EF BE` |
| 230 | 2 | reserved; always zero in the captured normal-mode frames |

Each four-byte sample record is:

| Relative offset | Size | Meaning |
|---:|---:|---|
| 0 | 3 | signed 24-bit EXG code, little-endian, two's complement |
| 3 | 1 | sample counter `1..250`, wrapping `250 -> 1` |

All four channels carry the same counter sequence.  A code is converted to
volts as `code * 4.5 / gain / 2^23`; the current receiver uses gain 24.

The two packet ticks identify the first and thirteenth samples.  The 11 inner
timestamps are linearly interpolated in tick space.  Captured first-to-last
spans ranged from 1,563 to 1,574 ticks (median 1,570).  Independent counting
against Windows QPC measured about 250.466 samples/s; do not derive timestamps
by assuming exactly 250 Hz.

## Clock exchange

The PC sends six bytes:

```text
53 59 30 31 ii ii
 S  Y  0  1  uint16 sync_id
```

The device replies with 14 bytes:

```text
53 52 30 31 ii ii  m2 m2 m2 m2  m3 m3 m3 m3
 S  R  0  1  id    uint32         uint32
```

`m2` is the device RTC tick when it receives the request and `m3` is the tick
when it sends the reply.  Although encoded as `uint32`, both are 24-bit values
and wrap at `2^24`.  The nominal RTC rate is 32,768 Hz, supported by both data
frames and clock replies measured against Windows QPC.

The host records monotonic times `p1` immediately before writing `SY01` and
`p4` upon parsing `SR01`.  It maps the sensor midpoint `(m2 + m3) / 2` to the
host midpoint `(p1 + p4) / 2`, keeps the lowest-RTT exchanges, and fits drift
over longer recordings.  This removes BLE delivery delay from sample time;
notification arrival time is not used as the sample timestamp.

## Legacy calendar command

The existing program also sends:

```text
55 03 06 YY MM DD hh mm ss AA
```

This command has only one-second resolution and is not the precision clock
alignment mechanism. One capture showed a sensor tick/counter restart after
the command, so the receiver does not send it during normal connection or
reconnection. The diagnostic tool can still send it explicitly when requested.
`SY01/SR01` plus the packet RTC ticks provide the preferred PC alignment; when
no exchange succeeds, packet tick/arrival regression provides a non-fatal
fallback.

## Remaining uncertainty

Packet captures establish the wire format and clock behavior, but cannot prove
whether the firmware latches each endpoint tick exactly at ADC DRDY, during SPI
readout, or later.  Measuring that fixed acquisition offset requires the new
firmware source or a shared electrical/optical event visible to both the EXG
input and camera.

## Legacy ACC compatibility

The archived firmware defines ACC as three signed little-endian `int16`
samples per axis at 50 Hz. In its combined mode, bytes 2–7 are X, 8–13 are Y,
and 14–19 are Z inside the 232-byte frame. It also defines a 22-byte ACC-only
frame containing the same 18-byte payload between `AD DE` and `EF BE`.

The receiver accepts both legacy layouts for display. A `TS01` frame is never
decoded as ACC: its bytes 2–19 contain the protocol version and sensor ticks,
not accelerometer samples. Therefore the current timestamped firmware must send
an additional legacy ACC-only notification (or define a new ACC message) for a
live ACC graph while retaining `TS01` clock synchronization.
