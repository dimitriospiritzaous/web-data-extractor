import asyncio


class ScraperController:
    def __init__(self) -> None:
        self._stop = asyncio.Event()
        self._cloudflare_continue = asyncio.Event()
        self._running = False
        self.waiting_for_cloudflare = False

    @property
    def is_running(self) -> bool:
        return self._running

    def request_stop(self) -> None:
        self._stop.set()
        self._cloudflare_continue.set()

    def signal_cloudflare_continue(self) -> None:
        self._cloudflare_continue.set()

    async def wait_for_cloudflare_continue(self) -> None:
        self._cloudflare_continue.clear()
        await self._cloudflare_continue.wait()

    def reset(self) -> None:
        self._stop.clear()
        self._cloudflare_continue.clear()
        self._running = False
        self.waiting_for_cloudflare = False


controller = ScraperController()
