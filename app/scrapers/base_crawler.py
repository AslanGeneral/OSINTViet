import asyncio
from typing import Optional

from playwright.async_api import (
    async_playwright,
    Browser,
    BrowserContext,
    Page,
    Playwright,
    Route,
)


async def _block_heavy_assets(route: Route) -> None:
    if route.request.resource_type in {"image", "media", "font"}:
        await route.abort()
    else:
        await route.continue_()


class BaseChromiumCrawler:
    """Own one Playwright process and one browser per crawler instance.

    The lifecycle is guarded by an ``asyncio.Lock`` so concurrent callers can
    never start two Playwright drivers or leak a browser when initialization
    fails.  ``close`` is idempotent and must be called on application shutdown.
    """

    def __init__(self, headless: bool = True):
        self.headless = headless
        self.browser: Optional[Browser] = None
        self.context: Optional[BrowserContext] = None
        self._playwright: Optional[Playwright] = None
        self._lifecycle_lock = asyncio.Lock()

    def _browser_is_alive(self) -> bool:
        return bool(self.browser is not None and self.browser.is_connected())

    async def init_browser(self):
        """Start Playwright and Chromium once, even under concurrent calls."""
        async with self._lifecycle_lock:
            if self._browser_is_alive() and self.context is not None:
                return
            await self._close_locked()

            playwright = None
            browser = None
            try:
                playwright = await async_playwright().start()
                browser = await playwright.chromium.launch(
                    headless=self.headless,
                    args=[
                        "--no-sandbox",
                        "--disable-setuid-sandbox",
                        "--disable-dev-shm-usage",
                        "--disable-accelerated-2d-canvas",
                        "--no-first-run",
                        "--no-zygote",
                        "--disable-gpu",
                    ],
                )
                context = await browser.new_context(
                    user_agent=(
                        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
                    ),
                    viewport={"width": 1920, "height": 1080},
                    locale="vi-VN",
                )
                # Block images/media/fonts to reduce bandwidth and latency.
                await context.route("**/*", _block_heavy_assets)
            except Exception:
                if browser is not None:
                    try:
                        await browser.close()
                    except Exception:
                        pass
                if playwright is not None:
                    try:
                        await playwright.stop()
                    except Exception:
                        pass
                raise

            self._playwright = playwright
            self.browser = browser
            self.context = context

    async def get_page(self) -> Page:
        if not self._browser_is_alive() or self.context is None:
            await self.init_browser()
        assert self.context is not None
        return await self.context.new_page()

    async def _close_locked(self) -> None:
        context, browser, playwright = self.context, self.browser, self._playwright
        self.context = None
        self.browser = None
        self._playwright = None
        if context is not None:
            try:
                await context.close()
            except Exception:
                pass
        if browser is not None:
            try:
                await browser.close()
            except Exception:
                pass
        if playwright is not None:
            try:
                await playwright.stop()
            except Exception:
                pass

    async def close(self):
        async with self._lifecycle_lock:
            await self._close_locked()

    async def __aenter__(self):
        await self.init_browser()
        return self

    async def __aexit__(self, exc_type, exc, tb):
        await self.close()
        return False
