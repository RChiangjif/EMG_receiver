import asyncio
import csv
import json
import struct
import tempfile
import time
import unittest
from unittest.mock import patch
from types import SimpleNamespace

import numpy as np

from emg_receiver.constants import DEFAULT_DEVICE_NAME
from emg_receiver.core.protocol import RX_UUID, SyncResponse
from emg_receiver.core.time_sync import (
    ClockFit,
    SyncConfig,
    SyncObservation,
    anchor_epoch_ns,
)
from emg_receiver.core.waveform import WaveformService
from emg_receiver.runtime.event_bus import EventBus
from emg_receiver.recording.session import AcquisitionReadiness, SessionManager
from emg_receiver.services.connection import ConnectionService
from emg_receiver.services.receiver import ReceiverService
from emg_receiver.services.time_sync_runtime import TimeSyncRuntime


class FakeDevice:
    def __init__(self, name: str, address: str):
        self.name = name
        self.address = address


class FakeScanner:
    devices = []
    calls = 0

    @classmethod
    async def discover(cls, **_kwargs):
        cls.calls += 1
        return {
            device.address: (
                device,
                SimpleNamespace(local_name=device.name, rssi=-42),
            )
            for device in cls.devices
        }


class FakeClient:
    def __init__(self, device):
        self.device = device
        self.is_connected = False
        self.notification_handler = None

    async def connect(self):
        self.is_connected = True

    async def start_notify(self, _uuid, handler):
        self.notification_handler = handler

    async def stop_notify(self, _uuid):
        pass

    async def disconnect(self):
        self.is_connected = False


def ts01_frame(first_tick=1_000, last_tick=2_572, first_counter=1) -> bytes:
    frame = bytearray(232)
    frame[:2] = b"\xAD\xDE"
    frame[2:6] = b"TS01"
    frame[6:10] = first_tick.to_bytes(4, "little")
    frame[10:14] = last_tick.to_bytes(4, "little")
    for channel in range(4):
        for sample in range(13):
            offset = 20 + channel * 52 + sample * 4
            frame[offset + 3] = (first_counter - 1 + sample) % 250 + 1
    frame[228:230] = b"\xEF\xBE"
    return bytes(frame)


def acc_frame() -> bytes:
    frame = bytearray(b"\xAD\xDE")
    frame.extend(np.array([[1, 2, 3], [11, 12, 13], [21, 22, 23]], dtype="<i2").tobytes())
    frame.extend(b"\xEF\xBE")
    return bytes(frame)


def legacy_frame(first_counter=1) -> bytes:
    frame = bytearray(ts01_frame(first_counter=first_counter))
    frame[:20] = acc_frame()[:20]
    for channel in range(4):
        for sample in range(13):
            offset = 20 + channel * 52 + sample * 4
            frame[offset:offset + 3] = (channel * 1000 + sample + 1).to_bytes(3, "little")
    return bytes(frame)


SYNC_CONFIG = SyncConfig(
    sensor_tick_hz=32_768,
    initial_exchanges=2,
    exchange_interval_ms=1,
    background_interval_s=0.01,
    background_exchanges=1,
    final_exchanges=1,
    response_timeout_ms=100,
    lowest_rtt_fraction=1.0,
)


class ConnectionServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_pre_notify_setup_runs_before_notification_subscription(self):
        device = FakeDevice(DEFAULT_DEVICE_NAME, "uuid")
        FakeScanner.devices = [device]
        events = []

        class OrderedClient(FakeClient):
            async def connect(self):
                events.append("connect")
                await super().connect()

            async def start_notify(self, uuid, handler):
                events.append("notify")
                await super().start_notify(uuid, handler)

        service = ConnectionService(scanner=FakeScanner, client_factory=OrderedClient)

        async def before_notify(_client):
            events.append("datetime")

        await service.connect(
            DEFAULT_DEVICE_NAME,
            lambda *_args: None,
            before_notify=before_notify,
        )

        self.assertEqual(events, ["connect", "datetime", "notify"])
        await service.disconnect()

    async def test_name_selection_passes_scanned_device_object_to_client(self):
        wanted = FakeDevice(DEFAULT_DEVICE_NAME, "CORE-BLUETOOTH-UUID")
        FakeScanner.devices = [FakeDevice("other", "1"), wanted]
        created = []

        def factory(device):
            created.append(device)
            return FakeClient(device)

        service = ConnectionService(scanner=FakeScanner, client_factory=factory)
        await service.connect(DEFAULT_DEVICE_NAME, lambda *_args: None)

        self.assertIs(created[0], wanted)
        self.assertEqual(service.device.name, DEFAULT_DEVICE_NAME)
        await service.disconnect()

    async def test_reconnect_loop_retries_after_scan_failure(self):
        wanted = FakeDevice(DEFAULT_DEVICE_NAME, "device-id")

        class FlakyScanner(FakeScanner):
            calls = 0

            @classmethod
            async def discover(cls, **kwargs):
                cls.calls += 1
                if cls.calls == 1:
                    raise OSError("adapter restarting")
                cls.devices = [wanted]
                return await super().discover(**kwargs)

        connected = asyncio.Event()
        stop = asyncio.Event()
        service = ConnectionService(scanner=FlakyScanner, client_factory=FakeClient)

        async def on_connected(_client):
            connected.set()
            stop.set()

        await asyncio.wait_for(
            service.run_reconnecting(
                DEFAULT_DEVICE_NAME,
                lambda *_args: None,
                on_connected,
                stop,
                retry_delay=0,
            ),
            timeout=1,
        )

        self.assertTrue(connected.is_set())
        self.assertGreaterEqual(FlakyScanner.calls, 2)

    async def test_reconnect_loop_announces_retry_before_waiting(self):
        class FailingScanner(FakeScanner):
            @classmethod
            async def discover(cls, **_kwargs):
                raise OSError("adapter unavailable")

        events = []
        stop = asyncio.Event()
        service = ConnectionService(scanner=FailingScanner, client_factory=FakeClient)

        async def on_disconnected(reason):
            events.append(f"down:{reason}")

        async def on_retrying():
            events.append("retrying")
            stop.set()

        await asyncio.wait_for(
            service.run_reconnecting(
                DEFAULT_DEVICE_NAME,
                lambda *_args: None,
                lambda _client: None,
                stop,
                on_disconnected=on_disconnected,
                on_retrying=on_retrying,
                retry_delay=60,
            ),
            timeout=1,
        )

        self.assertEqual(events, ["down:adapter unavailable", "retrying"])


class TimeSyncRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_exchange_correlates_reply_and_produces_ready_fit(self):
        runtime = TimeSyncRuntime(SYNC_CONFIG)

        class Client:
            async def write_gatt_char(self, uuid, payload, response=False):
                self.uuid = uuid
                self.response = response
                sync_id = struct.unpack_from("<H", payload, 4)[0]
                runtime.handle_response(
                    SyncResponse(
                        sync_id,
                        10_000 + sync_id * 32,
                        10_000 + sync_id * 32,
                        time.perf_counter_ns(),
                    )
                )

        observations = await runtime.run_burst(Client(), count=2, burst_id=0)

        self.assertEqual(len(observations), 2)
        self.assertTrue(runtime.ready)
        self.assertEqual(runtime.fit().accepted_count, 2)


class ReceiverServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_duplicate_legacy_notifications_preserve_the_five_second_live_window(self):
        bus = EventBus()
        preview = bus.subscribe("waveform.exg", capacity=None)
        waveform = WaveformService(window_seconds=5, apply_filter=False)
        receiver = ReceiverService(bus=bus, waveform=waveform, sync_config=SYNC_CONFIG)
        receiver.display_epoch_anchor = (1_000_000_000, 0)
        try:
            for packet in range(100):
                payload = legacy_frame(packet * 13 % 250 + 1)
                arrived_ns = 1_000_000_000 + (packet * 13 + 12) * 4_000_000
                for delay_ns in (0, 10_000):
                    with patch(
                        "emg_receiver.services.receiver.time.perf_counter_ns",
                        return_value=arrived_ns + delay_ns,
                    ):
                        receiver.handle_notification(None, payload)

            self.assertEqual(receiver.status.sample_count, 1300)
            self.assertEqual(receiver.status.packet_count, 100)
            self.assertEqual(receiver.status.counter_gaps, 0)
            self.assertEqual(waveform.received_samples, 1300)
            self.assertEqual(waveform.acc_received_samples, 300)
            batches = [preview.get_nowait() for _ in range(100)]
            with self.assertRaises(asyncio.QueueEmpty):
                preview.get_nowait()
            self.assertEqual(batches[0].first_timestamp_ns, 2_000_000_000)
            self.assertEqual(batches[-1].first_timestamp_ns, 7_148_000_000)
            self.assertEqual(batches[-1].first_sample_index, 1287)
            self.assertEqual(batches[-1].batch.sensor_ticks.tolist(), list(range(1287, 1300)))
            self.assertEqual(receiver.clock_fit().ns_per_tick, 4_000_000)
        finally:
            preview.close()

    async def test_reconnecting_accepts_the_same_legacy_frame_as_the_previous_connection(self):
        waveform = WaveformService(apply_filter=False)
        receiver = ReceiverService(
            bus=EventBus(), waveform=waveform, sync_config=SYNC_CONFIG,
            datetime_settle_seconds=0,
        )
        payload = legacy_frame()
        receiver.handle_notification(None, payload)

        class Client:
            async def write_gatt_char(self, *_args, **_kwargs):
                pass

        await receiver._prepare_connection(Client())
        receiver.handle_notification(None, payload)

        self.assertEqual(receiver.status.sample_count, 13)
        self.assertEqual(waveform.received_samples, 26)
        self.assertTrue(receiver.status.protocol_ready)

    async def test_legacy_live_and_recording_work_without_clock_exchanges(self):
        with tempfile.TemporaryDirectory() as directory:
            bus = EventBus()
            preview = bus.subscribe("waveform.exg", capacity=1)
            waveform = WaveformService(window_seconds=1, apply_filter=False)
            sessions = SessionManager(directory)
            receiver = ReceiverService(
                bus=bus, waveform=waveform, sync_config=SYNC_CONFIG, sessions=sessions,
            )
            receiver.epoch_anchor = (1_000_000_000, 0)
            receiver.display_epoch_anchor = receiver.epoch_anchor
            commands = []

            class Client:
                async def write_gatt_char(self, *args, **kwargs):
                    commands.append(args)

            receiver.connection.client = Client()

            def receive(packet):
                arrived = 1_000_000_000 + (packet * 13 + 12) * 4_000_000
                with patch("emg_receiver.services.receiver.time.perf_counter_ns", return_value=arrived):
                    receiver.handle_notification(None, legacy_frame(packet * 13 % 250 + 1))

            for packet in range(20):
                receive(packet)
            self.assertTrue(waveform.ready)
            self.assertTrue(receiver.status.protocol_ready)
            self.assertFalse(receiver.status.clock_ready)
            self.assertFalse(receiver.time_sync.ready)
            self.assertEqual(receiver.status.timing_source, "host_sample_counter")
            self.assertEqual(preview.get_nowait().batch.sample_count, 13)

            session = await sessions.start(receiver.readiness())
            await receiver.start_recording_sync()
            for packet in (20, 21, 22, 23, 25):
                receive(packet)
            await receiver.stop_recording_sync()
            await sessions.stop(clock_fit=receiver.clock_fit(), epoch_anchor=receiver.epoch_anchor)

            with (session.directory / "exg/samples.csv").open(newline="") as source:
                rows = list(csv.DictReader(source))
            expected_indices = [*range(260, 312), *range(325, 338)]
            self.assertEqual([int(row["sensor_tick"]) for row in rows], expected_indices)
            self.assertEqual([int(row["counter"]) for row in rows], [index % 250 + 1 for index in expected_indices])
            self.assertEqual([int(row["timestamp_ns"]) for row in rows], [2_000_000_000 + index * 4_000_000 for index in expected_indices])
            self.assertEqual(set(rows[0]), {"timestamp_ns", "sensor_tick", "counter", "CH1", "CH2", "CH3", "CH4"})
            self.assertEqual(receiver.status.counter_gaps, 1)
            self.assertEqual(commands, [])
            timing = json.loads((session.directory / "exg/time_sync.json").read_text())
            self.assertEqual(timing["fit"]["source"], "host_sample_counter")
            self.assertEqual(timing["sensor_tick_kind"], "sample_counter")
            self.assertFalse(timing["synchronized"])
            self.assertEqual(timing["observations"], [])
            self.assertEqual(sessions.state, "idle")
            self.assertEqual(list(session.directory.rglob("*.tmp")), [])
            preview.close()

    async def test_connection_uses_legacy_datetime_handshake_before_notifications(self):
        device = FakeDevice(DEFAULT_DEVICE_NAME, "device-id")
        FakeScanner.devices = [device]
        events = []

        class OrderedClient(FakeClient):
            async def connect(self):
                events.append(("connect", None))
                await super().connect()

            async def write_gatt_char(self, _uuid, payload, response=False):
                if payload.startswith(b"\x55\x03\x06"):
                    events.append(("datetime", bytes(payload)))
                else:
                    events.append(("sync", bytes(payload)))

            async def start_notify(self, uuid, handler):
                events.append(("notify", None))
                await super().start_notify(uuid, handler)

        connection = ConnectionService(
            scanner=FakeScanner,
            client_factory=OrderedClient,
        )
        receiver = ReceiverService(
            bus=EventBus(),
            waveform=WaveformService(apply_filter=False),
            sync_config=SYNC_CONFIG,
            connection=connection,
        )

        await receiver.connect()
        await receiver._cancel_warmup_sync()

        self.assertEqual(
            [event for event, _payload in events[:3]],
            ["connect", "datetime", "notify"],
        )
        datetime_payload = events[1][1]
        self.assertEqual(len(datetime_payload), 10)
        self.assertEqual(datetime_payload[:3], b"\x55\x03\x06")
        self.assertEqual(datetime_payload[-1], 0xAA)
        await receiver.disconnect()

    async def test_server_recording_is_complete_across_preview_lifecycles(self):
        for preview_mode in ("absent", "slow", "reconnect"):
            with self.subTest(preview_mode=preview_mode), tempfile.TemporaryDirectory() as directory:
                bus = EventBus()
                sessions = SessionManager(directory)
                session = await sessions.start(
                    AcquisitionReadiness(protocol=True, clock=True, waveform=True)
                )
                receiver = ReceiverService(
                    bus=bus,
                    waveform=WaveformService(apply_filter=False),
                    sync_config=SYNC_CONFIG,
                    sessions=sessions,
                )
                preview = (
                    bus.subscribe("waveform.exg", capacity=1)
                    if preview_mode != "absent"
                    else None
                )

                receiver.handle_notification(None, ts01_frame())
                if preview_mode == "reconnect":
                    preview.close()
                    preview = bus.subscribe("waveform.exg", capacity=1)
                receiver.handle_notification(
                    None,
                    ts01_frame(first_tick=2_703, last_tick=4_275, first_counter=14),
                )

                await sessions.stop(
                    clock_fit=ClockFit(10_000, 1_000, 5_000_000, 8),
                    epoch_anchor=(1_000_000_000, 5_000_000),
                )
                with (session.directory / "exg/samples.csv").open(newline="") as source:
                    rows = list(csv.reader(source))

                self.assertEqual(len(rows) - 1, 26)
                self.assertEqual([int(row[2]) for row in rows[1:]], list(range(1, 27)))
                if preview_mode == "slow":
                    self.assertEqual(preview.dropped_count, 1)
                if preview is not None:
                    preview.close()

    async def test_automatic_reconnect_preserves_completed_waveform_warmup(self):
        waveform = WaveformService(
            sample_rate=13,
            window_seconds=1,
            apply_filter=False,
        )
        receiver = ReceiverService(
            bus=EventBus(),
            waveform=waveform,
            sync_config=SYNC_CONFIG,
            datetime_settle_seconds=0,
        )

        receiver.handle_notification(None, ts01_frame())
        self.assertTrue(waveform.ready)
        self.assertEqual(
            [marker["kind"] for marker in waveform.snapshot()["markers"]],
            ["calibrated"],
        )

        class Client:
            async def write_gatt_char(self, *_args, **_kwargs):
                pass

        await receiver._prepare_connection(Client())

        self.assertTrue(waveform.ready)
        self.assertEqual(waveform.received_samples, 13)

        receiver.handle_notification(None, ts01_frame())

        self.assertEqual(waveform.received_samples, 26)
        self.assertTrue(waveform.ready)
        self.assertEqual(waveform.snapshot()["markers"], [])

    async def test_legacy_acc_packet_updates_waveform_without_becoming_exg(self):
        bus = EventBus()
        acc_subscription = bus.subscribe("acc.samples", capacity=1)
        live_subscription = bus.subscribe("waveform.acc", capacity=1)
        waveform_subscription = bus.subscribe("waveform.status", capacity=1)
        legacy_subscription = bus.subscribe("waveform.snapshot", capacity=1)
        waveform = WaveformService(apply_filter=False)
        receiver = ReceiverService(
            bus=bus,
            waveform=waveform,
            sync_config=SYNC_CONFIG,
        )

        receiver.handle_notification(None, acc_frame())
        batch = await acc_subscription.get()
        live = live_subscription.get_nowait()
        status = await waveform_subscription.get()

        self.assertEqual(batch.sample_count, 3)
        self.assertIs(live.batch, batch)
        self.assertEqual(live.first_sample_index, 0)
        self.assertEqual(status["received_samples"], 0)
        self.assertEqual(status["acceleration"]["received_samples"], 3)
        with self.assertRaises(asyncio.QueueEmpty):
            legacy_subscription.get_nowait()
        self.assertFalse(receiver.status.protocol_ready)

    async def test_live_acc_batch_uses_first_sample_epoch_timestamp(self):
        bus = EventBus()
        live_subscription = bus.subscribe("waveform.acc", capacity=1)
        receiver = ReceiverService(
            bus=bus,
            waveform=WaveformService(apply_filter=False),
            sync_config=SYNC_CONFIG,
        )
        receiver.epoch_anchor = (2_000_000_000, 1_000_000)
        receiver.display_epoch_anchor = receiver.epoch_anchor

        with patch(
            "emg_receiver.services.receiver.time.perf_counter_ns",
            return_value=42_000_000,
        ):
            receiver.handle_notification(None, acc_frame())

        live = live_subscription.get_nowait()
        self.assertEqual(live.first_timestamp_ns, 2_001_000_000)

    async def test_initial_sync_continues_during_waveform_warmup(self):
        receiver = ReceiverService(
            bus=EventBus(),
            waveform=WaveformService(apply_filter=False),
            sync_config=SYNC_CONFIG,
        )

        class Client:
            async def write_gatt_char(self, _uuid, payload, response=False):
                sync_id = struct.unpack_from("<H", payload, 4)[0]
                now = time.perf_counter_ns()
                receiver.time_sync.handle_response(
                    SyncResponse(sync_id, 10_000 + sync_id * 32, 10_000 + sync_id * 32, now)
                )

        client = Client()
        receiver.connection.client = client
        await receiver._establish_sync(client)
        initial_count = len(receiver.time_sync.observations)
        await asyncio.sleep(0.025)

        self.assertGreater(len(receiver.time_sync.observations), initial_count)
        receiver.waveform.received_samples = receiver.waveform.capacity
        await receiver._cancel_warmup_sync()

    async def test_packet_timing_does_not_depend_on_host_arrival_gap(self):
        class Sessions:
            state = "recording"

            def __init__(self):
                self.reason = None

            async def interrupt(self, reason, **kwargs):
                self.reason = reason
                self.kwargs = kwargs
                self.state = "idle"

            def record_batch(self, _batch):
                pass

        sessions = Sessions()
        receiver = ReceiverService(
            bus=EventBus(),
            waveform=WaveformService(apply_filter=False),
            sync_config=SYNC_CONFIG,
            sessions=sessions,
        )
        receiver.time_sync.observations.append(
            SyncObservation(1, 1_000_000, 10_000, 10_000, 1_020_000, 0)
        )
        receiver.time_sync.ready = True
        receiver.epoch_anchor = (2_000_000_000, 1_010_000)
        receiver.status.clock_ready = True
        receiver.handle_notification(None, ts01_frame())

        receiver.handle_notification(
            None,
            ts01_frame(first_tick=1_000_000, last_tick=1_001_572, first_counter=14),
        )
        await asyncio.sleep(0)
        await asyncio.sleep(0)

        self.assertTrue(receiver.status.protocol_ready)
        self.assertTrue(receiver.status.clock_ready)
        self.assertTrue(receiver.time_sync.ready)
        self.assertIsNone(sessions.reason)
        self.assertEqual(receiver.status.packet_count, 2)
        self.assertIsNone(receiver.status.last_error)

    async def test_failed_initial_sync_keeps_connection_and_data_available(self):
        receiver = ReceiverService(
            bus=EventBus(),
            waveform=WaveformService(apply_filter=False),
            sync_config=SYNC_CONFIG,
        )

        class Client:
            async def write_gatt_char(self, *_args, **_kwargs):
                pass

        client = Client()
        receiver.connection.client = client
        await receiver._establish_sync(client)
        self.assertEqual(receiver.status.state, "connected")

        receiver.handle_notification(None, ts01_frame())
        self.assertTrue(receiver.status.protocol_ready)
        self.assertFalse(receiver.status.clock_ready)
        self.assertEqual(receiver.clock_fit().source, "packet_arrival")
        await receiver._cancel_warmup_sync()

    async def test_retrying_state_is_connecting_and_keeps_last_error(self):
        receiver = ReceiverService(
            bus=EventBus(),
            waveform=WaveformService(apply_filter=False),
            sync_config=SYNC_CONFIG,
        )
        receiver.status.state = "disconnected"
        receiver.status.last_error = "adapter unavailable"

        await receiver.handle_retrying()

        self.assertEqual(receiver.status.state, "connecting")
        self.assertEqual(receiver.status.last_error, "adapter unavailable")

    async def test_recording_sync_collects_background_and_final_observations(self):
        receiver = ReceiverService(
            bus=EventBus(),
            waveform=WaveformService(apply_filter=False),
            sync_config=SYNC_CONFIG,
        )

        class Client:
            async def write_gatt_char(self, _uuid, payload, response=False):
                sync_id = struct.unpack_from("<H", payload, 4)[0]
                now = time.perf_counter_ns()
                receiver.time_sync.handle_response(
                    SyncResponse(sync_id, 10_000 + sync_id * 32, 10_000 + sync_id * 32, now)
                )

        receiver.connection.client = Client()
        receiver.time_sync.ready = True

        await receiver.start_recording_sync()
        await asyncio.sleep(0.025)
        await receiver.stop_recording_sync()

        self.assertGreaterEqual(len(receiver.time_sync.observations), 2)

    async def test_valid_packet_publishes_typed_batch_and_updates_waveform(self):
        bus = EventBus()
        subscription = bus.subscribe("exg.samples", capacity=1)
        live_subscription = bus.subscribe("waveform.exg", capacity=1)
        waveform_subscription = bus.subscribe("waveform.status", capacity=1)
        legacy_subscription = bus.subscribe("waveform.snapshot", capacity=1)
        waveform = WaveformService(
            sample_rate=13,
            window_seconds=1,
            channel_indices=(0,),
            apply_filter=False,
        )
        receiver = ReceiverService(
            bus=bus,
            waveform=waveform,
            sync_config=SYNC_CONFIG,
        )

        receiver.handle_notification(None, ts01_frame())
        received = await subscription.get()
        live = live_subscription.get_nowait()
        waveform_status = await waveform_subscription.get()

        self.assertEqual(received.sample_count, 13)
        self.assertIs(live.batch, received)
        self.assertEqual(live.first_sample_index, 0)
        self.assertEqual(int(received.sensor_ticks[0]), 1_000)
        self.assertEqual(int(received.sensor_ticks[-1]), 2_572)
        self.assertTrue(waveform.ready)
        self.assertEqual(waveform_status["received_samples"], 13)
        with self.assertRaises(asyncio.QueueEmpty):
            legacy_subscription.get_nowait()
        self.assertTrue(receiver.status.protocol_ready)

    async def test_live_waveform_batch_uses_sensor_clock_epoch_timestamp(self):
        bus = EventBus()
        live_subscription = bus.subscribe("waveform.exg", capacity=1)
        receiver = ReceiverService(
            bus=bus,
            waveform=WaveformService(apply_filter=False),
            sync_config=SYNC_CONFIG,
        )
        receiver.epoch_anchor = (2_000_000_000, 1_000_000)
        receiver.display_epoch_anchor = receiver.epoch_anchor

        with patch(
            "emg_receiver.services.receiver.time.perf_counter_ns",
            return_value=2_000_000,
        ):
            receiver.handle_notification(None, ts01_frame())

        live = live_subscription.get_nowait()
        expected = anchor_epoch_ns(
            2_000_000_000,
            1_000_000,
            receiver.clock_fit().pc_ns(1_000),
        )
        self.assertEqual(live.first_timestamp_ns, expected)
        # Arrival uses the same epoch anchor, so the browser can derive delay.
        self.assertEqual(live.host_arrival_ns, 2_001_000_000)

    async def test_sync_clock_places_newest_samples_at_their_arrival(self):
        # The firmware's TS01 ticks run ~0.9 s early against SR01 time, so
        # the fastest recent packet sets where samples sit on the host clock.
        bus = EventBus()
        live_subscription = bus.subscribe("waveform.exg", capacity=4)
        receiver = ReceiverService(
            bus=bus,
            waveform=WaveformService(apply_filter=False),
            sync_config=SYNC_CONFIG,
        )
        receiver.time_sync.observations.append(
            SyncObservation(1, 1_000_000, 10_000, 10_000, 1_020_000, 0)
        )
        receiver.time_sync.ready = True
        receiver.epoch_anchor = (2_000_000_000, 0)
        receiver.display_epoch_anchor = receiver.epoch_anchor
        raw = receiver.time_sync.fit()
        slow_arrival = raw.pc_ns(2_572) + 950_000_000
        fast_arrival = raw.pc_ns(4_275) + 900_000_000

        with patch(
            "emg_receiver.services.receiver.time.perf_counter_ns",
            return_value=slow_arrival,
        ):
            receiver.handle_notification(None, ts01_frame())
        with patch(
            "emg_receiver.services.receiver.time.perf_counter_ns",
            return_value=fast_arrival,
        ):
            receiver.handle_notification(
                None,
                ts01_frame(first_tick=2_703, last_tick=4_275, first_counter=14),
            )

        fit = receiver.clock_fit()
        self.assertEqual(fit.arrival_offset_ns, 900_000_000)
        self.assertEqual(fit.pc_ns(4_275), fast_arrival)
        self.assertEqual(fit.pc_ns(2_572), slow_arrival - 50_000_000)
        first = live_subscription.get_nowait()
        second = live_subscription.get_nowait()
        # Each batch is placed with the clock known when it arrived.
        self.assertEqual(
            first.first_timestamp_ns,
            anchor_epoch_ns(2_000_000_000, 0, raw.pc_ns(1_000) + 950_000_000),
        )
        self.assertEqual(
            second.first_timestamp_ns,
            anchor_epoch_ns(2_000_000_000, 0, fit.pc_ns(2_703)),
        )

    async def test_slow_preview_drops_old_batch_without_dropping_recording(self):
        class Sessions:
            state = "recording"

            def __init__(self):
                self.batches = []

            def record_batch(self, received):
                self.batches.append(received)

        bus = EventBus()
        live_subscription = bus.subscribe("waveform.exg", capacity=1)
        sessions = Sessions()
        receiver = ReceiverService(
            bus=bus,
            waveform=WaveformService(apply_filter=False),
            sync_config=SYNC_CONFIG,
            sessions=sessions,
        )

        receiver.handle_notification(None, ts01_frame())
        receiver.handle_notification(
            None,
            ts01_frame(first_tick=2_703, last_tick=4_275, first_counter=14),
        )

        latest = live_subscription.get_nowait()
        self.assertEqual(len(sessions.batches), 2)
        self.assertEqual([item.sample_count for item in sessions.batches], [13, 13])
        self.assertEqual(latest.first_sample_index, 13)
        self.assertEqual(live_subscription.dropped_count, 1)

    async def test_stream_discontinuity_keeps_waveform_and_restarts_packet_clock(self):
        waveform = WaveformService(
            sample_rate=13,
            window_seconds=2,
            apply_filter=False,
        )
        receiver = ReceiverService(
            bus=EventBus(),
            waveform=waveform,
            sync_config=SYNC_CONFIG,
        )

        receiver.handle_notification(None, ts01_frame())
        receiver.handle_notification(
            None,
            ts01_frame(first_tick=2_703, last_tick=4_275, first_counter=14),
        )
        self.assertTrue(waveform.ready)

        receiver.handle_notification(
            None,
            ts01_frame(first_tick=4_000_000, last_tick=4_001_572, first_counter=50),
        )

        self.assertEqual(receiver.status.counter_gaps, 1)
        self.assertEqual(receiver.packet_clock.count, 1)
        self.assertEqual(waveform.received_samples, 39)
        self.assertTrue(waveform.ready)
        self.assertEqual(
            [marker["kind"] for marker in waveform.snapshot()["markers"]],
            ["calibrated"],
        )

    async def test_counter_gap_is_rejected_without_publishing(self):
        bus = EventBus()
        subscription = bus.subscribe("exg.samples", capacity=1)
        receiver = ReceiverService(
            bus=bus,
            waveform=WaveformService(apply_filter=False),
            sync_config=SYNC_CONFIG,
        )
        frame = bytearray(ts01_frame())
        frame[20 + 5 * 4 + 3] = 99

        receiver.handle_notification(None, bytes(frame))

        with self.assertRaises(asyncio.QueueEmpty):
            subscription.get_nowait()
        self.assertIn("counter", receiver.status.last_error.lower())

    async def test_disconnect_interrupts_active_session_with_available_fit(self):
        class Sessions:
            state = "recording"

            def __init__(self):
                self.reason = None

            async def interrupt(self, reason, **kwargs):
                self.reason = reason
                self.kwargs = kwargs

        sessions = Sessions()
        receiver = ReceiverService(
            bus=EventBus(),
            waveform=WaveformService(apply_filter=False),
            sync_config=SYNC_CONFIG,
            sessions=sessions,
        )
        receiver.time_sync.observations.append(
            SyncObservation(1, 1_000_000, 10_000, 10_000, 1_020_000, 0)
        )
        receiver.time_sync.ready = True
        receiver.epoch_anchor = (2_000_000_000, 1_010_000)

        await receiver.handle_disconnect("BLE disconnected")

        self.assertEqual(sessions.reason, "BLE disconnected")
        self.assertIn("clock_fit", sessions.kwargs)


if __name__ == "__main__":
    unittest.main()
