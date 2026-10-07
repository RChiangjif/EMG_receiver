from __future__ import annotations

import asyncio
from collections.abc import Collection
from enum import Enum
import threading
from typing import Any


class LossPolicy(str, Enum):
    DROP_OLDEST = "drop_oldest"
    ERROR = "error"


class QueueOverflow(RuntimeError):
    pass


class Subscription:
    def __init__(
        self,
        bus: "EventBus",
        stream: str,
        capacity: int | None,
        loss_policy: LossPolicy,
        excluded_streams: Collection[str] = (),
    ) -> None:
        self._bus = bus
        self.stream = stream
        self.loss_policy = loss_policy
        self.excluded_streams = frozenset(excluded_streams)
        self._queue: asyncio.Queue[Any] = asyncio.Queue(
            maxsize=0 if capacity is None else capacity
        )
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            self._loop = None
        self._thread_id = threading.get_ident()
        self.dropped_count = 0
        self.closed = False

    async def get(self) -> Any:
        return await self._queue.get()

    def get_nowait(self) -> Any:
        return self._queue.get_nowait()

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self._bus._unsubscribe(self)

    def _publish(self, value: Any) -> None:
        if self.closed:
            return
        if (
            self._loop is not None
            and self._loop.is_running()
            and threading.get_ident() != self._thread_id
        ):
            self._loop.call_soon_threadsafe(self._publish_now, value)
            return
        self._publish_now(value)

    def _publish_now(self, value: Any) -> None:
        if self.closed:
            return
        if self._queue.full():
            if self.loss_policy is LossPolicy.ERROR:
                raise QueueOverflow(
                    f"lossless subscription for {self.stream!r} overflowed"
                )
            self._queue.get_nowait()
            self.dropped_count += 1
        self._queue.put_nowait(value)


class EventBus:
    def __init__(self) -> None:
        self._subscriptions: dict[str, set[Subscription]] = {}

    def subscribe(
        self,
        stream: str,
        capacity: int | None = 1,
        loss_policy: LossPolicy = LossPolicy.DROP_OLDEST,
        excluded_streams: Collection[str] = (),
    ) -> Subscription:
        if not stream.strip():
            raise ValueError("stream name is required")
        if capacity is not None and capacity <= 0:
            raise ValueError("capacity must be positive")
        if stream != "*" and excluded_streams:
            raise ValueError("excluded streams are supported only for wildcard subscriptions")
        subscription = Subscription(
            self,
            stream,
            capacity,
            loss_policy,
            excluded_streams,
        )
        self._subscriptions.setdefault(stream, set()).add(subscription)
        return subscription

    def publish(self, stream: str, value: Any) -> None:
        subscriptions = set(self._subscriptions.get(stream, ()))
        if stream != "*":
            subscriptions.update(self._subscriptions.get("*", ()))
        for subscription in tuple(subscriptions):
            if subscription.stream == "*":
                if stream in subscription.excluded_streams:
                    continue
                subscription._publish((stream, value))
            else:
                subscription._publish(value)

    def has_subscribers(self, stream: str) -> bool:
        return bool(
            self._subscriptions.get(stream)
            or (stream != "*" and self._subscriptions.get("*"))
        )

    def _unsubscribe(self, subscription: Subscription) -> None:
        subscriptions = self._subscriptions.get(subscription.stream)
        if subscriptions is None:
            return
        subscriptions.discard(subscription)
        if not subscriptions:
            self._subscriptions.pop(subscription.stream, None)
