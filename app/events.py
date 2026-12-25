"""In-process pub/sub that feeds the browser over Server-Sent Events."""
import asyncio
import time
from collections import defaultdict


class Broker:
    def __init__(self) -> None:
        self.loop: asyncio.AbstractEventLoop | None = None
        self.subs: dict[int, set[asyncio.Queue]] = defaultdict(set)
        self.log: list[tuple[int, dict]] = []  # recent messages (handy for tests and debugging)

    def subscribe(self, user_id: int) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=500)
        self.subs[user_id].add(q)
        return q

    def unsubscribe(self, user_id: int, q: asyncio.Queue) -> None:
        self.subs[user_id].discard(q)

    def publish(self, user_id: int, event: str, data: dict | None = None) -> None:
        msg = {"event": event, "data": data or {}, "ts": time.time()}
        self.log.append((user_id, msg))
        del self.log[:-300]
        loop = self.loop
        if loop is not None and loop.is_running():
            loop.call_soon_threadsafe(self._deliver, user_id, msg)

    def _deliver(self, user_id: int, msg: dict) -> None:
        for q in list(self.subs.get(user_id, ())):
            try:
                q.put_nowait(msg)
            except asyncio.QueueFull:
                pass


broker = Broker()
