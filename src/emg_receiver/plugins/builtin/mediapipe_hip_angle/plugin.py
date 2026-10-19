from __future__ import annotations

import asyncio

from emg_receiver.plugins.base import PluginContext


class HipAnglePlugin:
    """Display the hip angle from the shared pose detector; raw poses are recorded there."""

    async def start(self, context: PluginContext) -> None:
        self._context = context
        self._subscription = context.subscribe("plugin.result.mediapipe_body_state")
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        self._subscription.close()
        self._task.cancel()
        try:
            await self._task
        except asyncio.CancelledError:
            pass

    async def on_session_start(self, _session) -> None:
        pass

    async def on_session_stop(self, _session) -> None:
        pass

    async def _run(self) -> None:
        while True:
            observation = await self._subscription.get()
            self._context.publish("plugin.result.mediapipe_hip_angle", {
                "frame_id": observation["frame_id"],
                "timestamp_ns": observation["timestamp_ns"],
                "hip_angle": observation["hip_angle"],
            })


def create_plugin() -> HipAnglePlugin:
    return HipAnglePlugin()
