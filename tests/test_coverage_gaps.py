#!/usr/bin/env python3
"""Regression and coverage-gap tests for API endpoints, BYOK, ProbLog,
Tournament, CEGAR, CLI flag routing, and dependency sync.

Run:
    .venv/bin/python tests/test_coverage_gaps.py
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import sys
import tempfile
import tomllib
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlmodel import SQLModel, select

import main as root_main
from app import main as web_main
from app.api.v1 import admin_portal, indicating_room, pipeline_v2, reading_room
from app.core.config import settings
from app.logic_engine.problog_scanner import (
    DynamicProbLogScanner,
    _load_compiled_memory,
    sanitize_prolog_atom,
)
from app.memory.blackboard_store import SharedBlackboard as StoreBlackboard
from app.models.article import Article
from app.orchestrator.cegar_loop import CEGARRepairEngine, _verify_bounds
from app.orchestrator.tournament import (
    TournamentDAGOrchestrator,
    clean_facts_dict,
    compute_hybrid_fitness,
    extract_clean_json,
)
from app.pipeline_v2 import byok_router
from app.pipeline_v2.contracts import (
    EffectiveMode,
    MacroResult,
    PipelineOutput,
    RevalidationReport,
)
from app.pipeline_v2.errors import InputError, LLMError, RevalidationError
from app.schemas.macro_schema import HouseholdImpact, MacroBreakdownResponse
from app.schemas.tournament_schema import Hypothesis
from app.schemas.universal_orchestrator_schema import (
    DynamicRuleSpec,
    MetricBoundSpec,
    TaskOntologySchema,
)

ADMIN_PASSCODE = "coverage-gap-passcode-99"


class DependencySyncTests(unittest.TestCase):
    def test_requirements_and_pyproject_are_synchronized(self) -> None:
        req_text = (ROOT / "requirements.txt").read_text(encoding="utf-8").lower()
        pyproject = tomllib.loads(
            (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        )
        pyproject_deps = " ".join(pyproject["project"]["dependencies"]).lower()

        required_clio_cusp = (
            "torch",
            "timesfm",
            "transformers",
            "safetensors",
            "igraph",
            "leidenalg",
            "polars",
        )
        required_platform = (
            "fastapi",
            "sqlmodel",
            "chromadb",
            "problog",
            "arch",
            "pmdarima",
            "playwright",
            "pyarrow",
            "uvicorn",
            "jinja2",
        )
        for pkg in required_clio_cusp + required_platform:
            with self.subTest(pkg=pkg):
                self.assertIn(pkg, req_text)
                self.assertIn(pkg, pyproject_deps)


class CliDispatchMainTests(unittest.TestCase):
    def test_main_routes_equals_flags_to_pipeline_v2(self) -> None:
        self.assertTrue(
            root_main._is_pipeline_v2_invocation(["--mode=macro", "--query=CPI"])
        )
        self.assertTrue(
            root_main._is_pipeline_v2_invocation(["--context-file=ctx.json"])
        )
        self.assertTrue(
            root_main._is_pipeline_v2_invocation(["--household-file=hh.json"])
        )
        self.assertTrue(root_main._is_pipeline_v2_invocation(["quarantine-list"]))
        self.assertFalse(root_main._is_pipeline_v2_invocation(["--query", "CPI"]))
        self.assertFalse(root_main._is_pipeline_v2_invocation([]))

    def test_main_dispatches_mode_equals_macro(self) -> None:
        with patch.object(sys, "argv", ["main.py", "--mode=macro", "--query=CPI"]), \
             patch("app.pipeline_v2.cli.main", return_value=0) as cli_main:
            with self.assertRaises(SystemExit) as ctx:
                root_main.main()
        self.assertEqual(ctx.exception.code, 0)
        cli_main.assert_called_once_with(["--mode=macro", "--query=CPI"])


class ReadingRoomAndAdminEndpointTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._prev_passcode = settings.ADMIN_PASSCODE
        settings.ADMIN_PASSCODE = ADMIN_PASSCODE
        cls._tmpdir = tempfile.TemporaryDirectory()
        db_path = Path(cls._tmpdir.name) / "api.db"
        cls.engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
        cls.session_factory = async_sessionmaker(cls.engine, expire_on_commit=False)

        async def _create() -> None:
            async with cls.engine.begin() as conn:
                await conn.run_sync(SQLModel.metadata.create_all)

        asyncio.run(_create())
        cls._prev_admin_factory = admin_portal.async_session_factory
        cls._prev_reading_factory = reading_room.async_session_factory
        admin_portal.async_session_factory = cls.session_factory
        reading_room.async_session_factory = cls.session_factory

        app = FastAPI()
        app.include_router(admin_portal.router, prefix="/api/v1")
        app.include_router(reading_room.router, prefix="/api/v1")
        cls.client = TestClient(app)

    @classmethod
    def tearDownClass(cls) -> None:
        admin_portal.async_session_factory = cls._prev_admin_factory
        reading_room.async_session_factory = cls._prev_reading_factory
        settings.ADMIN_PASSCODE = cls._prev_passcode
        asyncio.run(cls.engine.dispose())
        cls._tmpdir.cleanup()

    def setUp(self) -> None:
        async def _clear() -> None:
            async with self.session_factory() as session:
                for row in (await session.execute(select(Article))).scalars().all():
                    await session.delete(row)
                await session.commit()

        asyncio.run(_clear())

    @property
    def admin_headers(self):
        return {"X-Admin-Passcode": ADMIN_PASSCODE}

    def test_create_article_indexes_chromadb_without_overwriting_sqlite_payload(self) -> None:
        fake_embed = SimpleNamespace(
            index_article=AsyncMock(return_value=True),
            delete_articles=MagicMock(),
        )
        payload = {
            "title": "Giá dầu thế giới tăng mạnh quý 4",
            "chapeau": "Biến động nguồn cung đẩy chi phí vận tải và bán lẻ tăng theo.",
            "content": "Giá dầu thô Brent tăng 12% trong tháng qua, kéo theo áp lực lên giá xăng trong nước và chi phí logistics.",
            "thumbnail": "https://example.com/thumb.jpg",
            "source": "Ban Biên Tập OSINT",
            "url": "https://example.com/oil",
            "domain_tag": "energy_fuel",
        }
        with patch.object(admin_portal, "embedding_engine", fake_embed):
            res = self.client.post(
                "/api/v1/admin/articles",
                json=payload,
                headers=self.admin_headers,
            )
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertTrue(body["vector_indexed"])
        fake_embed.index_article.assert_awaited_once()
        kwargs = fake_embed.index_article.await_args.kwargs
        self.assertFalse(kwargs["persist_to_db"])

        # Reading Room still gets chapeau & thumbnail from SQLite payload_json
        list_res = self.client.get("/api/v1/reading-room/articles?limit=5")
        self.assertEqual(list_res.status_code, 200)
        articles = list_res.json()
        self.assertEqual(len(articles), 1)
        self.assertEqual(articles[0]["chapeau"], payload["chapeau"])
        self.assertEqual(articles[0]["thumbnail"], payload["thumbnail"])

        detail_res = self.client.get(
            f"/api/v1/reading-room/articles/{body['article_id']}"
        )
        self.assertEqual(detail_res.status_code, 200)
        self.assertEqual(detail_res.json()["title"], payload["title"])

        # Purge deletes from both SQLite and ChromaDB
        with patch.object(admin_portal, "embedding_engine", fake_embed):
            del_res = self.client.delete(
                f"/api/v1/admin/articles?article_id={body['article_id']}",
                headers=self.admin_headers,
            )
        self.assertEqual(del_res.status_code, 200)
        fake_embed.delete_articles.assert_called_once_with([body["article_id"]])

    def test_create_article_succeeds_even_if_chromadb_offline(self) -> None:
        fake_embed = SimpleNamespace(
            index_article=AsyncMock(side_effect=RuntimeError("ollama offline")),
            delete_articles=MagicMock(),
        )
        with patch.object(admin_portal, "embedding_engine", fake_embed):
            res = self.client.post(
                "/api/v1/admin/articles",
                json={
                    "title": "Lạm phát cơ bản ổn định trong quý 1",
                    "chapeau": "Chỉ số giá tiêu dùng tăng nhẹ theo mùa vụ.",
                    "content": "Số liệu tổng hợp cho thấy lạm phát cơ bản giữ ở mức kiểm soát nhờ nguồn cung lương thực dồi dào.",
                },
                headers=self.admin_headers,
            )
        self.assertEqual(res.status_code, 200, res.text)
        self.assertFalse(res.json()["vector_indexed"])

    def test_reading_room_article_not_found_returns_404(self) -> None:
        res = self.client.get("/api/v1/reading-room/articles/nonexistent-id")
        self.assertEqual(res.status_code, 404)

    def test_reading_room_breakdown_enforces_vietnamese_prompt_and_validation(self) -> None:
        short = self.client.post(
            "/api/v1/reading-room/breakdown",
            json={"raw_article_text": "Quá ngắn"},
        )
        self.assertEqual(short.status_code, 400)

        captured_prompts = []

        async def _fake_generate_structured(prompt, response_model):
            captured_prompts.append(prompt)
            return MacroBreakdownResponse(
                article_title="Giá xăng tăng ảnh hưởng chi tiêu",
                original_macro_thesis="Giá dầu tăng làm tăng chi phí vận chuyển.",
                layman_summary="Xăng đắt hơn khiến tiền đi lại và đồ ăn tăng theo.",
                micro_impacts=[
                    HouseholdImpact(
                        category="Xăng dầu",
                        expected_change_pct=5.2,
                        layman_explanation="Đổ đầy bình xe máy tốn thêm vài chục nghìn mỗi tháng.",
                    )
                ],
                recommended_actions=["Gộp chuyến đi lại", "Theo dõi chi tiêu xăng"],
                confidence_score=0.85,
            )

        with patch.object(
            reading_room.llm_router,
            "generate_structured",
            side_effect=_fake_generate_structured,
        ):
            res = self.client.post(
                "/api/v1/reading-room/breakdown",
                json={
                    "raw_article_text": "Giá dầu thế giới tăng mạnh khiến chi phí vận tải và giá thực phẩm trong nước chịu áp lực tăng đáng kể."
                },
            )
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(len(captured_prompts), 1)
        self.assertIn("tiếng Việt", captured_prompts[0])
        self.assertEqual(res.json()["micro_impacts"][0]["category"], "Xăng dầu")

    def test_reading_room_semantic_search(self) -> None:
        empty = self.client.post(
            "/api/v1/reading-room/semantic-search",
            json={"query": "   ", "top_k": 3},
        )
        self.assertEqual(empty.status_code, 400)

        with patch.object(
            reading_room.embedding_engine,
            "semantic_search",
            AsyncMock(return_value=[{"document": "CPI tăng 3.8%", "similarity": 0.91}]),
        ):
            res = self.client.post(
                "/api/v1/reading-room/semantic-search",
                json={"query": "lạm phát CPI", "top_k": 3},
            )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["results"][0]["similarity"], 0.91)


class IndicatingRoomEndpointTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        app = FastAPI()
        app.include_router(indicating_room.router, prefix="/api/v1")
        cls.client = TestClient(app)

    def test_forecast_rejects_mismatched_lengths_and_computes_valid_series(self) -> None:
        bad = self.client.post(
            "/api/v1/indicating-room/forecast",
            json={"series_name": "CPI", "dates": ["2024-01-01"], "values": [1.0, 2.0]},
        )
        self.assertEqual(bad.status_code, 400)

        dates = [f"{2022 + i // 12}-{(i % 12) + 1:02d}-01" for i in range(36)]
        values = [3.0 + 0.05 * i + (0.2 if i % 2 == 0 else -0.1) for i in range(36)]
        ok = self.client.post(
            "/api/v1/indicating-room/forecast",
            json={"series_name": "CPI_VNM", "dates": dates, "values": values},
        )
        self.assertEqual(ok.status_code, 200, ok.text)
        body = ok.json()
        self.assertEqual(body["series_name"], "CPI_VNM")
        self.assertEqual(len(body["historical_data"]), 36)
        self.assertGreater(len(body["forecast_data"]), 0)
        self.assertIn("selected_order", body["diagnostics"])

    def test_parameters_and_live_fetch_routes(self) -> None:
        p = self.client.get("/api/v1/indicating-room/parameters?country=vietnam")
        self.assertEqual(p.status_code, 200)
        self.assertEqual(p.json()["country_key"], "vietnam")

        all_p = self.client.get("/api/v1/indicating-room/parameters/all")
        self.assertEqual(all_p.status_code, 200)
        self.assertEqual(set(all_p.json().keys()), {"us", "uk", "china", "vietnam"})

        with patch.object(
            indicating_room.trading_economics_scraper,
            "scrape_live_country",
            AsyncMock(return_value={"data_source": "live"}),
        ):
            live = self.client.post(
                "/api/v1/indicating-room/live-fetch",
                json={"country": "vietnam"},
            )
        self.assertEqual(live.status_code, 200)
        self.assertEqual(live.json()["status"], "queued")


class PipelineV2RunAndMainSpaTests(unittest.TestCase):
    def test_pipeline_v2_run_endpoint_success_and_error_codes(self) -> None:
        app = FastAPI()
        app.include_router(pipeline_v2.router, prefix="/api/v1")
        client = TestClient(app)

        ok_output = PipelineOutput(
            run_id="run_test_ok",
            mode_used="macro",
            status="ok",
            macro=MacroResult(run_id="run_test_ok", summary="Tóm tắt vĩ mô"),
            validation=RevalidationReport(run_id="run_test_ok", passed=True),
        )

        class _OkOrch:
            def __init__(self, **kwargs):
                pass

            async def run(self, **kwargs):
                return SimpleNamespace(exit_code=0, output=ok_output)

        class _InputErrOrch:
            def __init__(self, **kwargs):
                pass

            async def run(self, **kwargs):
                raise InputError("Thiếu dữ liệu đầu vào")

        class _RevalFailOrch:
            def __init__(self, **kwargs):
                pass

            async def run(self, **kwargs):
                out = PipelineOutput(
                    run_id="run_fail",
                    mode_used="macro",
                    status="failed",
                    validation=RevalidationReport(run_id="run_fail", passed=False),
                )
                return SimpleNamespace(exit_code=5, output=out)

        with patch.object(pipeline_v2, "PipelineOrchestrator", _OkOrch):
            res = client.post(
                "/api/v1/pipeline-v2/run",
                json={"query": "Phân tích lạm phát", "mode": "macro"},
            )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["run_id"], "run_test_ok")

        with patch.object(pipeline_v2, "PipelineOrchestrator", _InputErrOrch):
            bad = client.post(
                "/api/v1/pipeline-v2/run",
                json={"query": "Phân tích lạm phát", "mode": "auto"},
            )
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(bad.json()["detail"]["code"], "INVALID_INPUT")

        with patch.object(pipeline_v2, "PipelineOrchestrator", _RevalFailOrch):
            reval = client.post(
                "/api/v1/pipeline-v2/run",
                json={"query": "Phân tích lạm phát", "mode": "macro"},
            )
        self.assertEqual(reval.status_code, 422)
        self.assertFalse(reval.json()["validation"]["passed"])

    def test_main_spa_and_fallback_template_routes(self) -> None:
        async def _check() -> None:
            transport = httpx.ASGITransport(app=web_main.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                health = await client.get("/health")
                self.assertEqual(health.status_code, 200)
                self.assertEqual(health.json()["status"], "healthy")

                routes = (
                    "/",
                    "/reading-room",
                    "/articles",
                    "/indicating-room",
                    "/tool",
                    "/analysis-room",
                    "/co-scientist-lab",
                    "/pipeline-v2",
                    "/about",
                    "/admin",
                )
                for route in routes:
                    resp = await client.get(route)
                    self.assertEqual(resp.status_code, 200, route)

                # With missing dist directory, Jinja2 fallback templates must render cleanly
                with tempfile.TemporaryDirectory() as empty_dist:
                    with patch.object(web_main, "FRONTEND_DIST_DIR", empty_dist):
                        for route in routes:
                            resp = await client.get(route)
                            self.assertEqual(resp.status_code, 200, f"fallback {route}")
                            self.assertIn("text/html", resp.headers.get("content-type", ""))

        asyncio.run(_check())


class ByokRouterTests(unittest.IsolatedAsyncioTestCase):
    def test_read_key_from_stdin(self) -> None:
        self.assertEqual(
            byok_router.read_key_from_stdin(io.StringIO("sk-test-key-123\n")),
            "sk-test-key-123",
        )
        with self.assertRaises(InputError):
            byok_router.read_key_from_stdin(io.StringIO("   \n"))

    async def test_openai_single_key_router_fallback_and_redaction(self) -> None:
        with self.assertRaises(InputError):
            byok_router.OpenAISingleKeyRouter(
                api_key="", base_url="https://api.example.com/v1", model="m", timeout_seconds=5.0
            )

        router = byok_router.OpenAISingleKeyRouter(
            api_key="sk-secret-value-xyz",
            base_url="https://api.example.com/v1",
            model="gpt-test",
            timeout_seconds=5.0,
        )

        # Simulate 400 on response_format then 200 on retry
        seen_payloads = []

        class _FakeClient:
            def __init__(self, responses):
                self._responses = list(responses)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def post(self, url, json=None, headers=None):
                seen_payloads.append(dict(json or {}))
                return self._responses.pop(0)

        resp_400 = SimpleNamespace(status_code=400, text="unsupported response_format")
        resp_200 = SimpleNamespace(
            status_code=200,
            text="ok",
            json=lambda: {
                "model": "gpt-test-resolved",
                "choices": [{"message": {"content": '{"ok": true}'}}],
            },
        )
        with patch.object(
            byok_router.httpx,
            "AsyncClient",
            lambda **kw: _FakeClient([resp_400, resp_200]),
        ):
            out = await router.call_worker("worker", "sys", "usr")
        self.assertEqual(out, '{"ok": true}')
        self.assertIn("response_format", seen_payloads[0])
        self.assertNotIn("response_format", seen_payloads[1])
        self.assertEqual(router.last_model, "gpt-test-resolved")

        # 401 error redacts secret
        resp_401 = SimpleNamespace(
            status_code=401, text="invalid key sk-secret-value-xyz"
        )
        with patch.object(
            byok_router.httpx,
            "AsyncClient",
            lambda **kw: _FakeClient([resp_401]),
        ):
            with self.assertRaises(LLMError) as ctx:
                await router.call_worker("worker", "sys", "usr")
        self.assertNotIn("sk-secret-value-xyz", str(ctx.exception))

        await router.close()
        self.assertEqual(router._api_key, "")

    def test_build_router_uses_byok_env_or_falls_back(self) -> None:
        with patch.dict(
            os.environ,
            {"OSINT_BYOK_API_KEY": "sk-byok-mem-1", "OSINT_BYOK_MODEL": "m-custom"},
            clear=False,
        ), patch.object(byok_router, "_load_env_file", lambda: None):
            bundle = byok_router.build_router()
        self.assertTrue(bundle.using_byok)
        self.assertEqual(bundle.extra_secrets, ["sk-byok-mem-1"])
        self.assertIsInstance(bundle.router.inner, byok_router.OpenAISingleKeyRouter)
        self.assertEqual(bundle.router.inner.model, "m-custom")

        with patch.dict(os.environ, {}, clear=True), patch.object(
            byok_router, "_load_env_file", lambda: None
        ), patch(
            "app.services.json_router.build_orchestrator_router",
            return_value="default-router",
        ):
            fallback = byok_router.build_router()
        self.assertFalse(fallback.using_byok)
        self.assertEqual(fallback.router, "default-router")


class ProbLogScannerExtraTests(unittest.TestCase):
    def test_sanitize_prolog_atom_and_compat_scan(self) -> None:
        self.assertEqual(sanitize_prolog_atom("123-CPI %!"), "p_123_cpi")
        self.assertEqual(sanitize_prolog_atom(""), "p")

        scanner = DynamicProbLogScanner()
        with patch(
            "app.logic_engine.problog_scanner._run_problog_process",
            return_value={
                "viable(h_1)": 0.9,
                "has_conflict(h_1)": 0.7,
                "conflict_0(h_1)": 0.7,
            },
        ):
            res = scanner.scan_hypothesis(
                "H-1",
                {"cpi": 0.9},
                ontology=TaskOntologySchema(
                    domain_tag="macro",
                    allowed_predicates=["cpi"],
                    positive_rules=[
                        DynamicRuleSpec(
                            rule_id="p1",
                            weight=0.9,
                            conditions=["cpi"],
                            description_vi="ok",
                        )
                    ],
                    conflict_rules=[
                        DynamicRuleSpec(
                            rule_id="c1",
                            weight=0.8,
                            conditions=["cpi"],
                            description_vi="Mâu thuẫn cao",
                        )
                    ],
                ),
            )
        self.assertEqual(res["status"], "NEEDS_REPAIR")
        self.assertGreater(res["conflict_penalty"], 0.65)
        self.assertEqual(len(res["conflict_trace"]), 1)

    def test_syntax_error_and_compiled_memory_weight_clamping(self) -> None:
        scanner = DynamicProbLogScanner()
        ont = TaskOntologySchema(
            domain_tag="macro",
            allowed_predicates=["cpi"],
            positive_rules=[
                DynamicRuleSpec(
                    rule_id="p1", weight=0.9, conditions=["cpi"], description_vi="ok"
                )
            ],
            conflict_rules=[],
        )
        with patch(
            "app.logic_engine.problog_scanner._run_problog_process",
            return_value={"error": "syntax error"},
        ):
            res = scanner.scan_hypothesis_dynamic("h1", {"cpi": 0.8}, ont)
        self.assertEqual(res["status"], "SYNTAX_ERROR")

        with tempfile.TemporaryDirectory() as tmp:
            mem_path = Path(tmp) / "mem.json"
            mem_path.write_text(
                json.dumps(
                    {
                        "macro": [
                            {
                                "rule_id": "r_old",
                                "weight": 5.0,
                                "conditions": ["cpi"],
                                "description_vi": "clamped",
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            rules = _load_compiled_memory("macro", str(mem_path))
        self.assertEqual(len(rules), 1)
        self.assertEqual(rules[0].weight, 0.99)


class TournamentAndCegarTests(unittest.IsolatedAsyncioTestCase):
    def test_tournament_helpers_and_hybrid_fitness(self) -> None:
        self.assertEqual(
            extract_clean_json("```json\n{\"a\": 1}\n```"),
            {"a": 1},
        )
        self.assertEqual(extract_clean_json("not json"), {})
        cleaned = clean_facts_dict({"a": 2.5, "b": -1, "c": "bad", "d": 0.4})
        self.assertEqual(cleaned, {"a": 0.95, "b": 0.05, "d": 0.4})

        h1 = Hypothesis(id="h1", generation=1, title="A", mechanism="M1", elo_rating=1400.0, net_fuzzy_score=0.8)
        h2 = Hypothesis(id="h2", generation=1, title="B", mechanism="M2", elo_rating=1200.0, net_fuzzy_score=0.2)
        fitness = compute_hybrid_fitness([h1, h2], alpha=0.5)
        self.assertGreater(fitness["h1"], fitness["h2"])
        self.assertAlmostEqual(fitness["h1"], 0.9, places=3)
        self.assertAlmostEqual(fitness["h2"], 0.1, places=3)

    async def test_tournament_dag_phases(self) -> None:
        orch = TournamentDAGOrchestrator(
            base_url="http://localhost:9999/v1",
            api_key="dummy",
            candidate_models=["m1", "m2"],
        )
        self.assertEqual(orch._pick_model("worker", preferred_model="m2"), "m2")

        async def _fake_call(system, user, max_retries=3, role="worker", preferred_model=None):
            if role == "worker" and "Synthesize" in system:
                return json.dumps({
                    "title": "Hybrid",
                    "mechanism": "Merged",
                    "assumptions": ["a1"],
                    "facts": {"cpi": 0.9},
                })
            if role == "worker":
                return json.dumps({
                    "title": "Hyp",
                    "mechanism": "Mech",
                    "assumptions": ["a1"],
                    "facts": {"cpi": 0.8},
                })
            if role == "structuring_worker":
                return json.dumps({
                    "domain_tag": "macro",
                    "allowed_predicates": ["cpi"],
                    "positive_rules": [
                        {"rule_id": "r1", "weight": 0.9, "conditions": ["cpi"], "description_vi": "ok"}
                    ],
                    "conflict_rules": [],
                })
            if role == "practical_critic":
                return json.dumps({"empirical_flaws": [], "verified_external_evidence": ["ev"]})
            if role == "theoretical_critic":
                return json.dumps({"theoretical_risks": [], "enforced_sandbox_bounds": []})
            if role == "judge":
                return json.dumps({
                    "winner_id": "gen_1_hyp_1",
                    "loser_id": "gen_1_hyp_2",
                    "rationale": "better",
                })
            return "{}"

        bb = StoreBlackboard("task_t", "Test problem", [])
        with patch.object(orch, "_call_llm_with_retry", side_effect=_fake_call), \
             patch("app.orchestrator.tournament.problog_scanner.scan_hypothesis_dynamic", return_value={"net_fuzzy_score": 0.85, "conflict_trace": []}):
            hyps = await orch.phase_generate(bb, num_agents=2)
            self.assertEqual(len(hyps), 2)
            await orch.phase_reflect(bb)
            await orch.phase_tournament_rank(bb)
            evolved = await orch.phase_evolve(bb)
        self.assertEqual(evolved[0].id, "gen_1_hybrid_crossover")
        await orch.close()

    async def test_cegar_repair_switches_model_and_injects_stderr(self) -> None:
        self.assertTrue(
            _verify_bounds(
                '{"computed_metrics": {"x": 1.5}}',
                [MetricBoundSpec(metric_name="x", operator="in_range", threshold_value=1.0, upper_bound=2.0, unit="%")],
            )
        )
        self.assertFalse(
            _verify_bounds(
                '{"computed_metrics": {"x": 3.0}}',
                [MetricBoundSpec(metric_name="x", operator="<=", threshold_value=2.0, unit="%")],
            )
        )

        orch = TournamentDAGOrchestrator(
            base_url="http://localhost:9999/v1",
            api_key="dummy",
            candidate_models=["model-1", "model-2"],
        )
        calls = []

        async def _fake_call(system, user, max_retries=3, role="sandbox_worker", preferred_model=None):
            calls.append({"system": system, "preferred_model": preferred_model})
            return json.dumps({
                "repaired_mechanism_vi": "Sửa thành công",
                "updated_facts": {"cpi": 0.7},
                "python_simulation_code": "import json\nprint(json.dumps({'computed_metrics': {'x': 1.0}}))",
            })

        exec_results = [
            {"exit_code": 1, "stdout": "", "stderr": "ZeroDivisionError"},
            {"exit_code": 0, "stdout": '{"computed_metrics": {"x": 1.0}}', "stderr": "", "computed_metrics": {"x": 1.0}},
        ]
        cegar = CEGARRepairEngine(orch)
        hyp = Hypothesis(id="h_cegar", generation=1, title="T", mechanism="M", facts={"cpi": 0.5})
        bounds = [MetricBoundSpec(metric_name="x", operator="<=", threshold_value=2.0, unit="%")]

        with patch.object(orch, "_call_llm_with_retry", side_effect=_fake_call), \
             patch("app.orchestrator.cegar_loop.sandbox_runner.run_code", AsyncMock(side_effect=exec_results)), \
             patch("app.orchestrator.cegar_loop.sandbox_runner.cleanup", AsyncMock(return_value=None)), \
             patch("app.orchestrator.cegar_loop.problog_scanner.scan_hypothesis", return_value={"status": "PASSED", "viability_score": 0.9, "conflict_penalty": 0.05, "net_fuzzy_score": 0.85}):
            res = await cegar.repair_hypothesis(hyp, ["conflict"], parameter_bounds=bounds, max_attempts=2)

        self.assertTrue(res["success"])
        self.assertEqual(len(calls), 2)
        self.assertNotEqual(calls[0]["preferred_model"], calls[1]["preferred_model"])
        self.assertIn("ZeroDivisionError", calls[1]["system"])
        self.assertIn("receipt", res["sandbox_certificate"])

        # Two failures -> DEAD_BRANCH
        with patch.object(orch, "_call_llm_with_retry", side_effect=_fake_call), \
             patch("app.orchestrator.cegar_loop.sandbox_runner.run_code", AsyncMock(return_value={"exit_code": 1, "stdout": "", "stderr": "fail"})), \
             patch("app.orchestrator.cegar_loop.sandbox_runner.cleanup", AsyncMock(return_value=None)):
            dead = await cegar.repair_hypothesis(hyp, ["conflict"], parameter_bounds=bounds, max_attempts=2)
        self.assertFalse(dead["success"])
        self.assertEqual(hyp.status, "DEAD_BRANCH")
        await orch.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
