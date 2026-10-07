import asyncio
import unittest

from emg_receiver.runtime.event_bus import EventBus, LossPolicy, QueueOverflow


class EventBusTests(unittest.IsolatedAsyncioTestCase):
    async def test_drop_oldest_subscription_keeps_newest_values(self):
        bus = EventBus()
        subscription = bus.subscribe("waveform", capacity=2, loss_policy=LossPolicy.DROP_OLDEST)

        bus.publish("waveform", 1)
        bus.publish("waveform", 2)
        bus.publish("waveform", 3)

        self.assertEqual(await subscription.get(), 2)
        self.assertEqual(await subscription.get(), 3)
        self.assertEqual(subscription.dropped_count, 1)

    async def test_lossless_subscription_reports_overflow(self):
        bus = EventBus()
        subscription = bus.subscribe("recording", capacity=1, loss_policy=LossPolicy.ERROR)
        bus.publish("recording", "first")

        with self.assertRaisesRegex(QueueOverflow, "recording"):
            bus.publish("recording", "second")

        self.assertEqual(await subscription.get(), "first")

    async def test_unbounded_subscription_keeps_every_value(self):
        bus = EventBus()
        subscription = bus.subscribe("waveform", capacity=None)

        for value in range(100):
            bus.publish("waveform", value)

        self.assertEqual(
            [subscription.get_nowait() for _ in range(100)],
            list(range(100)),
        )
        self.assertEqual(subscription.dropped_count, 0)

    async def test_closed_subscription_no_longer_receives_events(self):
        bus = EventBus()
        subscription = bus.subscribe("status", capacity=1)
        subscription.close()
        bus.publish("status", "ignored")

        with self.assertRaises(asyncio.QueueEmpty):
            subscription.get_nowait()

    async def test_wildcard_exclusions_are_filtered_before_queueing(self):
        bus = EventBus()
        subscription = bus.subscribe(
            "*",
            capacity=2,
            excluded_streams={"camera.frames", "exg.samples"},
        )

        for index in range(10):
            bus.publish("camera.frames", index)
            bus.publish("exg.samples", index)
        bus.publish("plugin.result.detector", {"state": "OPEN"})

        self.assertEqual(
            await subscription.get(),
            ("plugin.result.detector", {"state": "OPEN"}),
        )
        self.assertEqual(subscription.dropped_count, 0)

    async def test_stream_specific_subscription_rejects_exclusions(self):
        bus = EventBus()

        with self.assertRaisesRegex(ValueError, "wildcard"):
            bus.subscribe("waveform", excluded_streams={"camera.frames"})


if __name__ == "__main__":
    unittest.main()
