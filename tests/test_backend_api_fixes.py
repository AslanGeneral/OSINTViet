#!/usr/bin/env python3
"""Phase 2 backend regression tests.

Run:
    .venv/bin/python tests/test_backend_api_fixes.py

Covers:
* cache-purge audit rows use the real model fields and no longer crash;
* system statistics use SQL COUNT instead of loading every row;
* ``/pipeline-v2/jobs`` returns immediately and runs the pipeline in a task;
* a missing World Bank series fails with the series code, not a bogus
  "30 sources" rule;
* Trading Economics parsing produces real values and never falls back to
  bundled synthetic numbers;
* the Playwright crawler starts exactly one driver under concurrent calls.
"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlmodel import SQLModel, select

from app.api.v1 import admin_portal
from app.api.v1 import pipeline_v2 as pipeline_api
from app.core.config import settings
from app.models.article import Article
from app.models.cache_log import CachePurgeAuditRow
from app.models.workflow_run import WorkflowRun
from app.scrapers import base_crawler
from app.scrapers.tradingeconomics_scraper import (
    TradingEconomicsScraper,
    _parse_tables,
)
from app.services import macro_stress as macro_stress_service

ADMIN_PASSCODE = "phase2-test-passcode-77"


class BackendApiTestBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._previous_passcode = settings.ADMIN_PASSCODE
        settings.ADMIN_PASSCODE = ADMIN_PASSCODE
        cls._tmpdir = tempfile.TemporaryDirectory()
        db_path = Path(cls._tmpdir.name) / "phase2.db"
        cls.engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
        cls.session_factory = async_sessionmaker(
            cls.engine, expire_on_commit=False
        )

        async def _create_schema() -> None:
            async with cls.engine.begin() as connection:
                await connection.run_sync(SQLModel.metadata.create_all)

        asyncio.run(_create_schema())
        cls._previous_factory = admin_portal.async_session_factory
        admin_portal.async_session_factory = cls.session_factory

        app = FastAPI()
        app.include_router(admin_portal.router, prefix="/api/v1")
        cls.client = TestClient(app)

    @classmethod
    def tearDownClass(cls) -> None:
        admin_portal.async_session_factory = cls._previous_factory
        settings.ADMIN_PASSCODE = cls._previous_passcode
        asyncio.run(cls.engine.dispose())
        cls._tmpdir.cleanup()

    def setUp(self) -> None:
        async def _clear() -> None:
            async with self.session_factory() as session:
                for model in (Article, WorkflowRun, CachePurgeAuditRow):
                    rows = (await session.execute(select(model))).scalars().all()
                    for row in rows:
                        await session.delete(row)
                await session.commit()

        asyncio.run(_clear())

    @property
    def headers(self):
        return {"X-Admin-Passcode": ADMIN_PASSCODE}


class AdminAuditTests(BackendApiTestBase):
    def test_error_logs_use_real_audit_fields(self) -> None:
        requested = datetime(2026, 1, 2, 3, 4, tzinfo=timezone.utc)
        completed = datetime(2026, 1, 2, 3, 5, tzinfo=timezone.utc)

        async def _seed() -> None:
            async with self.session_factory() as session:
                session.add(
                    CachePurgeAuditRow(
                        audit_id="audit-1",
                        run_id="run-1",
                        requested_at=requested,
                        completed_at=completed,
                        outcome="purged",
                        entries_verified=7,
                        entries_removed=6,
                    )
                )
                await session.commit()

        asyncio.run(_seed())
        response = self.client.get("/api/v1/admin/error-logs", headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        row = response.json()["recent_purges"][0]
        self.assertEqual(row["run_id"], "run-1")
        self.assertEqual(row["entries_verified"], 7)
        self.assertEqual(row["entries_removed"], 6)
        self.assertEqual(row["outcome"], "purged")
        self.assertTrue(row["requested_at"].startswith("2026-01-02T03:04"))
        self.assertTrue(row["completed_at"].startswith("2026-01-02T03:05"))
        self.assertEqual(response.json()["system_status"], "ok")

    def test_system_stats_counts_rows(self) -> None:
        async def _seed() -> None:
            async with self.session_factory() as session:
                session.add(Article(id="a1", title="one"))
                session.add(Article(id="a2", title="two"))
                session.add(WorkflowRun(run_id="r1", status="completed"))
                session.add(
                    CachePurgeAuditRow(audit_id="p1", run_id="r1", outcome="purged")
                )
                session.add(
                    CachePurgeAuditRow(audit_id="p2", run_id="r2", outcome="purged")
                )
                await session.commit()

        asyncio.run(_seed())
        response = self.client.get(
            "/api/v1/admin/system-stats", headers=self.headers
        )
        self.assertEqual(response.status_code, 200, response.text)
        database = response.json()["database"]
        self.assertEqual(database["articles_count"], 2)
        self.assertEqual(database["workflow_runs_count"], 1)
        self.assertEqual(database["cache_audits_count"], 2)


class _FakeOutput(BaseModel):
    run_id: str = "job-output"
    mode: str = "macro"


class _BlockingOrchestrator:
    started = asyncio.Event()
    release = asyncio.Event()

    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs

    async def run(self, **kwargs):
        type(self).started.set()
        await type(self).release.wait()
        return SimpleNamespace(exit_code=0, output=_FakeOutput())


class _FailingOrchestrator:
    def __init__(self, **kwargs) -> None:
        pass

    async def run(self, **kwargs):
        raise ValueError("simulated pipeline failure")


class PipelineJobTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        pipeline_api._JOBS.clear()
        pipeline_api._JOB_TASKS.clear()
        _BlockingOrchestrator.started = asyncio.Event()
        _BlockingOrchestrator.release = asyncio.Event()
        app = FastAPI()
        app.include_router(pipeline_api.router, prefix="/api/v1")
        self.app = app

    async def _client(self) -> httpx.AsyncClient:
        transport = httpx.ASGITransport(app=self.app)
        return httpx.AsyncClient(transport=transport, base_url="http://test")

    async def test_job_endpoint_is_non_blocking_and_completes(self) -> None:
        async with await self._client() as client:
            with patch.object(
                pipeline_api, "PipelineOrchestrator", _BlockingOrchestrator
            ):
                started_at = time.perf_counter()
                response = await client.post(
                    "/api/v1/pipeline-v2/jobs", json={"query": "test query"}
                )
                elapsed = time.perf_counter() - started_at
                self.assertEqual(response.status_code, 202, response.text)
                self.assertLess(elapsed, 1.0)
                job_id = response.json()["job_id"]
                self.assertEqual(response.json()["status"], "queued")

                await asyncio.wait_for(
                    _BlockingOrchestrator.started.wait(), timeout=2.0
                )
                running = await client.get(f"/api/v1/pipeline-v2/jobs/{job_id}")
                self.assertEqual(running.json()["status"], "running")

                _BlockingOrchestrator.release.set()
                final = None
                for _ in range(200):
                    polled = await client.get(
                        f"/api/v1/pipeline-v2/jobs/{job_id}"
                    )
                    final = polled.json()
                    if final["status"] in {"completed", "failed"}:
                        break
                    await asyncio.sleep(0.01)
                self.assertEqual(final["status"], "completed")
                self.assertEqual(final["output"]["run_id"], "job-output")

    async def test_job_failure_is_reported(self) -> None:
        async with await self._client() as client:
            with patch.object(
                pipeline_api, "PipelineOrchestrator", _FailingOrchestrator
            ):
                response = await client.post(
                    "/api/v1/pipeline-v2/jobs", json={"query": "fail"}
                )
                job_id = response.json()["job_id"]
                final = None
                for _ in range(200):
                    polled = await client.get(
                        f"/api/v1/pipeline-v2/jobs/{job_id}"
                    )
                    final = polled.json()
                    if final["status"] in {"completed", "failed"}:
                        break
                    await asyncio.sleep(0.01)
                self.assertEqual(final["status"], "failed")
                self.assertIsNotNone(final["error"])

    async def test_unknown_job_returns_404(self) -> None:
        async with await self._client() as client:
            response = await client.get("/api/v1/pipeline-v2/jobs/job_missing")
            self.assertEqual(response.status_code, 404)

    async def test_job_can_be_cancelled(self) -> None:
        async with await self._client() as client:
            with patch.object(
                pipeline_api, "PipelineOrchestrator", _BlockingOrchestrator
            ):
                response = await client.post(
                    "/api/v1/pipeline-v2/jobs", json={"query": "cancel"}
                )
                job_id = response.json()["job_id"]
                await asyncio.wait_for(
                    _BlockingOrchestrator.started.wait(), timeout=2.0
                )
                cancelled = await client.delete(
                    f"/api/v1/pipeline-v2/jobs/{job_id}"
                )
                self.assertEqual(cancelled.json()["status"], "cancelled")
                _BlockingOrchestrator.release.set()
                await asyncio.sleep(0.05)


class MacroPanelTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    async def _fake_fetch(client, country_code, source_code, semaphore):
        if source_code == "SP.DYN.LE00.IN":
            raise RuntimeError("simulated World Bank outage")
        rows = [
            {"year": year, "value": 1.0 + (year - 1996) * 0.01}
            for year in macro_stress_service.PANEL_YEARS
        ]
        return (
            "live",
            rows,
            f"https://api.worldbank.org/v2/{source_code}",
            "live",
        )

    async def test_missing_series_names_the_series_not_a_source_count(self) -> None:
        with patch.object(
            macro_stress_service, "_fetch_source", self._fake_fetch
        ):
            with self.assertRaises(RuntimeError) as context:
                await macro_stress_service.fetch_world_bank_panel("VNM")
        message = str(context.exception)
        self.assertIn("LIFE_EXPECTANCY", message)
        self.assertIn("source failures", message)
        self.assertNotIn("at least 30", message)

    async def test_complete_panel_keeps_36_series(self) -> None:
        async def _all_sources(client, country_code, source_code, semaphore):
            rows = [
                {"year": year, "value": 2.0 + (year - 1996) * 0.02}
                for year in macro_stress_service.PANEL_YEARS
            ]
            return (
                "live",
                rows,
                f"https://api.worldbank.org/v2/{source_code}",
                "live",
            )

        with patch.object(
            macro_stress_service, "_fetch_source", _all_sources
        ):
            panel, metadata = await macro_stress_service.fetch_world_bank_panel(
                "VNM"
            )
        self.assertEqual(panel.n_series, 36)
        self.assertEqual(panel.series_codes[0], "GDP_YOY")
        self.assertEqual(metadata["failures"], [])


TE_HTML = """
<html><body>
<table>
  <thead>
    <tr><th>Indicator</th><th>Last</th><th>Previous</th>
        <th>Highest</th><th>Lowest</th><th>Unit</th><th>Date</th></tr>
  </thead>
  <tbody>
    <tr><td>GDP Growth Rate</td><td>7.4%</td><td>6.9%</td>
        <td>8.0</td><td>5.0</td><td>%</td><td>Q3/2026</td></tr>
    <tr><td>Inflation Rate</td><td>3.82%</td><td>3.45%</td>
        <td>4.0</td><td>2.0</td><td>%</td><td>Sep/2026</td></tr>
    <tr><td>Unemployment Rate</td><td>2.24%</td><td>2.29%</td>
        <td>3.0</td><td>1.5</td><td>%</td><td>Q3/2026</td></tr>
    <tr><td>Stock Market</td><td>1,258.42</td><td>1,253.57</td>
        <td>1,262.1</td><td>1,252.0</td><td>points</td><td>Oct/2026</td></tr>
  </tbody>
</table>
</body></html>
"""


class _FakePage:
    def __init__(self, html: str, status: int = 200):
        self._html = html
        self._status = status

    async def goto(self, url, **kwargs):
        return SimpleNamespace(status=self._status)

    async def content(self) -> str:
        return self._html

    async def close(self) -> None:
        return None


class TradingEconomicsTests(unittest.IsolatedAsyncioTestCase):
    def test_parser_extracts_real_numbers(self) -> None:
        stocks, indicators = _parse_tables(TE_HTML, "vietnam")
        by_code = {item["code"]: item for item in indicators}
        self.assertAlmostEqual(by_code["GDP"]["value"], 7.4)
        self.assertAlmostEqual(by_code["CPI"]["value"], 3.82)
        self.assertAlmostEqual(by_code["UNEMP"]["value"], 2.24)
        self.assertEqual(by_code["CPI"]["trend"], "up")
        self.assertEqual(len(stocks), 1)
        self.assertAlmostEqual(stocks[0]["value"], 1258.42)
        self.assertAlmostEqual(stocks[0]["high"], 1262.1)

    def test_unavailable_state_has_no_synthetic_numbers(self) -> None:
        scraper = TradingEconomicsScraper()
        result = scraper.get_parameters_for_country("vietnam")
        self.assertEqual(result["data_source"], "unavailable")
        self.assertEqual(result["stocks"], [])
        self.assertEqual(result["indicators"], [])
        self.assertIn("error", result)

    async def test_failed_scrape_does_not_return_bundled_data(self) -> None:
        scraper = TradingEconomicsScraper()

        async def _fail():
            raise RuntimeError("browser unavailable")

        scraper.get_page = _fail  # type: ignore[assignment]
        result = await scraper.scrape_live_country("vietnam")
        self.assertEqual(result["data_source"], "unavailable")
        self.assertEqual(result["stocks"], [])
        self.assertEqual(result["indicators"], [])
        self.assertIn("browser unavailable", result["error"])

    async def test_successful_scrape_is_live_then_cache(self) -> None:
        scraper = TradingEconomicsScraper()
        page = _FakePage(TE_HTML)

        async def _get_page():
            return page

        scraper.get_page = _get_page  # type: ignore[assignment]
        live = await scraper.scrape_live_country("vietnam")
        self.assertEqual(live["data_source"], "live")
        self.assertGreater(len(live["indicators"]), 0)
        cached = scraper.get_parameters_for_country("vietnam")
        self.assertEqual(cached["data_source"], "cache")
        self.assertEqual(cached["indicators"], live["indicators"])


class _FakeBrowser:
    def __init__(self):
        self.contexts = 0

    def is_connected(self) -> bool:
        return True

    async def new_context(self, **kwargs):
        self.contexts += 1
        return _FakeContext()

    async def close(self):
        return None


class _FakeContext:
    async def route(self, pattern, handler):
        return None

    async def new_page(self):
        return _FakePage("")

    async def close(self):
        return None


class _FakeChromium:
    def __init__(self, browser):
        self._browser = browser

    async def launch(self, **kwargs):
        return self._browser


class _FakePlaywright:
    def __init__(self, browser):
        self.chromium = _FakeChromium(browser)

    async def stop(self):
        return None


class _FakeStarter:
    def __init__(self, browser):
        self._browser = browser
        self.starts = 0

    async def start(self):
        self.starts += 1
        await asyncio.sleep(0)
        return _FakePlaywright(self._browser)


class CrawlerLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_concurrent_get_page_starts_one_driver(self) -> None:
        browser = _FakeBrowser()
        starter = _FakeStarter(browser)
        crawler = base_crawler.BaseChromiumCrawler()
        with patch.object(base_crawler, "async_playwright", lambda: starter):
            pages = await asyncio.gather(
                crawler.get_page(), crawler.get_page(), crawler.get_page()
            )
            self.assertEqual(len(pages), 3)
            self.assertEqual(starter.starts, 1)
            self.assertEqual(browser.contexts, 1)
            await crawler.close()
            await crawler.close()
            self.assertIsNone(crawler.browser)
            self.assertIsNone(crawler.context)


if __name__ == "__main__":
    unittest.main()
