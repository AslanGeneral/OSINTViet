#!/usr/bin/env python3
"""Regression tests for the Phase 5 AI orchestrator/concurrency fixes.

Run:
    .venv/bin/python tests/test_phase5_ai_fixes.py
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np

from app.core.config import settings
from app.core.plugin_registry import hub
from app.core.smart_key_router import SmartKeyPoolRouter, _Endpoint
from app.logic_engine.problog_scanner import DynamicProbLogScanner
from app.memory.negative_memory_compiler import NegativeMemoryCompiler
from app.orchestrator.universal_pipeline import (
    UniversalCoScientistPipeline,
)
from app.pipeline_v2.config import load_pipeline_config
from app.pipeline_v2.contracts import (
    CacheLogEntry,
    MacroClaim,
    MacroResult,
    RawMaterial,
)
from app.pipeline_v2.revalidation import Revalidator
from app.schemas.universal_orchestrator_schema import (
    DynamicRuleSpec,
    FinalOrchestratorOutput,
    IngestedClusterSchema,
    MetricBoundSpec,
    TaskOntologySchema,
)
from app.services import embedding_engine as embedding_module
from app.services.embedding_engine import (
    EmbeddingFilterEngine,
    _NUMERICAL_UNIT_RE,
    parse_localized_number,
)
from app.services.json_router import JsonEnforcingRouter
from app.services.llm_engine import LLMRoutingEngine

REPO_ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
class _FakeHttpResponse:
    status_code = 200

    def raise_for_status(self) -> None:
        return None

    def json(self):
        return {"choices": [{"message": {"content": '{"ok": true}'}}]}


class _FakeHttp:
    def __init__(self) -> None:
        self.calls = []

    async def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return _FakeHttpResponse()


def _key_router(endpoints):
    router = object.__new__(SmartKeyPoolRouter)
    router.endpoints = endpoints
    router._success = {}
    router._trials = {}
    router._role_calls = {}
    router._judge_models_in_use = set()
    router._worker_models_in_use = set()
    router.last_model = ""
    router._http = _FakeHttp()
    return router


class _Blackboard:
    def __init__(self, negatives=None):
        self.negatives = list(negatives or [])
        self.state = {}

    async def get_negative_constraints(self):
        return list(self.negatives)

    async def add_hypothesis(self, hypothesis):
        return None

    async def add_negative_constraint(self, constraint):
        self.negatives.append(constraint)

    async def store_ontology(self, ontology):
        return None

    async def set_state(self, key, value):
        self.state[key] = value


class _EmbeddingClient:
    def __init__(self, mapping):
        self.mapping = mapping

    async def get_embeddings_batch(self, texts, input_type="search_document"):
        return [self.mapping.get(text) for text in texts]


def _cluster() -> IngestedClusterSchema:
    return IngestedClusterSchema(
        cluster_id="cluster_1",
        crag_verification_state="CORRECT",
        structured_facts_summary=[{"fact": "cpi"}],
        raw_excerpts=["CPI tăng"],
        induced_ontology=TaskOntologySchema(
            domain_tag="macro_econ",
            allowed_predicates=["cpi", "policy_rate"],
            positive_rules=[
                DynamicRuleSpec(
                    rule_id="r1",
                    weight=0.9,
                    conditions=["cpi"],
                    description_vi="CPI cao thì khả thi.",
                )
            ],
            conflict_rules=[],
        ),
    )


def _hypothesis(hyp_id: str, title: str = "Lạm phát") -> dict:
    return {
        "hypothesis_id": hyp_id,
        "hypothesis_title_vi": title,
        "mechanism_vi": f"Cơ chế của {hyp_id}",
        "prolog_predicates": {"cpi": 0.8, "policy_rate": 0.2},
        "practical_critic_search_queries": [],
        "sandbox_forced_params": {},
        "assumptions": [],
        "elo_rating": 1200.0,
    }


class _Stage6Router:
    def __init__(self, models, responses):
        self.endpoints = [
            SimpleNamespace(model=model, available=lambda: True)
            for model in models
        ]
        self._responses = list(responses)
        self.calls = []
        self.last_model = ""

    async def call_worker(
        self,
        role,
        system_prompt,
        user_prompt,
        preferred_model=None,
        temperature=0.4,
    ):
        self.calls.append(
            {"role": role, "preferred_model": preferred_model}
        )
        self.last_model = preferred_model or self.endpoints[0].model
        return self._responses.pop(0)


def _sandbox_payload() -> str:
    return json.dumps(
        {
            "repaired_mechanism_vi": "Cơ chế đã được sửa để thỏa biên.",
            "updated_facts": {"cpi": 0.4},
            "python_simulation_code": (
                "import json\n"
                "print(json.dumps({'computed_metrics': {'x': 1.0}, "
                "'passed': True, 'all_bounds_satisfied': True}))"
            ),
        },
        ensure_ascii=False,
    )


# ---------------------------------------------------------------------------
# Router: role isolation + preferred model + last_model
# ---------------------------------------------------------------------------
class SmartKeyRouterPhase5Tests(unittest.IsolatedAsyncioTestCase):
    async def test_worker_then_judge_never_reuses_worker_model(self) -> None:
        router = _key_router(
            [
                _Endpoint(
                    "worker_a",
                    "http://a",
                    "key-a",
                    "model-a",
                    ["worker", "judge"],
                ),
                _Endpoint(
                    "judge_b",
                    "http://b",
                    "key-b",
                    "model-b",
                    ["judge"],
                ),
            ]
        )
        await router.call_worker("worker", "system", "user")
        self.assertEqual(router.last_model, "model-a")

        await router.call_worker(
            "judge", "system", "user", preferred_model="model-a"
        )
        self.assertEqual(router.last_model, "model-b")

    def test_preferred_model_must_satisfy_role_isolation(self) -> None:
        router = _key_router(
            [
                _Endpoint(
                    "only",
                    "http://a",
                    "key-a",
                    "model-a",
                    ["worker", "judge"],
                )
            ]
        )
        router.register_worker_model("model-a", "worker")
        with self.assertRaises(RuntimeError):
            router._pick_open_endpoint("judge", "model-a")

    def test_judge_selection_does_not_fallback_to_worker_model(self) -> None:
        pipeline = UniversalCoScientistPipeline(
            _key_router(
                [
                    _Endpoint(
                        "only",
                        "http://a",
                        "key-a",
                        "model-a",
                        ["worker", "judge"],
                    )
                ]
            ),
            _Blackboard(),
        )
        pipeline.router._worker_models_in_use.add("model-a")
        self.assertEqual(pipeline._pick_judge_models(), [])


class JsonEnforcingRouterPhase5Tests(unittest.IsolatedAsyncioTestCase):
    async def test_preferred_model_is_forwarded_and_last_model_is_live(self) -> None:
        class _Inner:
            def __init__(self):
                self.last_model = "live-1"
                self.calls = []

            async def call_worker(
                self,
                role,
                system_prompt,
                user_prompt,
                preferred_model=None,
                temperature=0.4,
            ):
                self.calls.append(preferred_model)
                return json.dumps(
                    {"winner_id": None, "rationale_vi": "Chưa đủ bằng chứng."}
                )

        inner = _Inner()
        router = JsonEnforcingRouter(inner)
        self.assertEqual(router.last_model, "live-1")
        await router.call_worker(
            "judge", "system", "user", preferred_model="judge-model"
        )
        self.assertEqual(inner.calls, ["judge-model"])
        inner.last_model = "live-2"
        self.assertEqual(router.last_model, "live-2")


# ---------------------------------------------------------------------------
# Universal pipeline stages
# ---------------------------------------------------------------------------
class PipelineStageWiringTests(unittest.IsolatedAsyncioTestCase):
    async def test_stage3_runs_exactly_once_per_run(self) -> None:
        pipeline = UniversalCoScientistPipeline(
            SimpleNamespace(), _Blackboard()
        )
        cluster = _cluster()
        hypotheses = [_hypothesis("gen_1_hyp_1"), _hypothesis("gen_1_hyp_2")]
        report = SimpleNamespace(
            hypothesis_id="gen_1_hyp_1",
            enforced_sandbox_bounds=[],
            empirical_flaws=[],
            theoretical_risks=[],
            prolog_scan_result={"net_fuzzy_score": 0.5, "conflict_trace": []},
        )
        final = FinalOrchestratorOutput(
            task_id="task_1",
            domain_tag="macro_econ",
            viable_pareto_frontier=[],
            rejected_dead_branches=[],
            newly_compiled_negative_rules=[],
        )

        pipeline.stage1_ingest_and_structure = AsyncMock(
            return_value=cluster
        )
        pipeline.stage2_workers_gen = AsyncMock(return_value=hypotheses)
        pipeline.stage3_embedding_proximity = AsyncMock(
            side_effect=lambda hyps: hyps
        )
        pipeline.stage4_run_dual_critics_and_prolog = AsyncMock(
            return_value=report
        )
        pipeline.stage5_elo_tournament = AsyncMock(
            side_effect=lambda hyps, reports: hyps
        )
        pipeline.stage6_sandbox_rewrite = AsyncMock(
            return_value={
                "status": "VIABLE",
                "hypothesis": hypotheses[0],
                "attempts": 1,
                "sandbox_certificate": {
                    "receipt": "r",
                    "computed_metrics": {"x": 1},
                    "bounds_satisfied": True,
                },
                "repair_ticket": {},
                "stderr_trace": [],
                "model_history": [],
            }
        )
        pipeline.stage7_export = AsyncMock(return_value=final)

        result = await pipeline.run("query", "macro_econ", [])

        self.assertIs(result, final)
        self.assertEqual(pipeline.stage2_workers_gen.await_count, 1)
        self.assertEqual(pipeline.stage3_embedding_proximity.await_count, 1)

    async def test_stage3_excludes_require_rebranch_hypotheses(self) -> None:
        pipeline = UniversalCoScientistPipeline(
            SimpleNamespace(),
            _Blackboard(
                negatives=[{"lesson_vi": "Lạm phát do cung tiền"}]
            ),
        )
        hypotheses = [
            _hypothesis("gen_1_hyp_1", "Lạm phát do cung tiền"),
            _hypothesis("gen_1_hyp_2", "Lạm phát do giá lương thực"),
        ]
        vectors = [
            np.array([1.0, 0.0], dtype=np.float32),
            np.array([1.0, 0.0], dtype=np.float32),
            np.array([0.0, 1.0], dtype=np.float32),
        ]
        with patch.object(
            embedding_module.embedding_engine,
            "check_hypothesis_proximity",
            AsyncMock(return_value=[]),
        ), patch.object(
            embedding_module.embedding_engine,
            "get_embeddings_batch",
            AsyncMock(return_value=vectors),
        ):
            alive = await pipeline.stage3_embedding_proximity(hypotheses)

        self.assertEqual(
            [item["hypothesis_id"] for item in alive], ["gen_1_hyp_2"]
        )
        self.assertEqual(
            hypotheses[0]["status"], "REBRANCH_REQUIRED"
        )

    async def test_stage3_fails_closed_when_embedding_is_missing(self) -> None:
        pipeline = UniversalCoScientistPipeline(
            SimpleNamespace(),
            _Blackboard(negatives=[{"lesson_vi": "Bài học cũ"}]),
        )
        hypotheses = [
            _hypothesis("gen_1_hyp_1"),
            _hypothesis("gen_1_hyp_2"),
        ]
        with patch.object(
            embedding_module.embedding_engine,
            "check_hypothesis_proximity",
            AsyncMock(return_value=[]),
        ), patch.object(
            embedding_module.embedding_engine,
            "get_embeddings_batch",
            AsyncMock(
                return_value=[
                    np.array([1.0, 0.0], dtype=np.float32),
                    None,
                    np.array([0.0, 1.0], dtype=np.float32),
                ]
            ),
        ):
            with self.assertRaises(RuntimeError):
                await pipeline.stage3_embedding_proximity(hypotheses)


class Stage1IngestorIsolationTests(unittest.IsolatedAsyncioTestCase):
    async def test_disable_ingestors_never_mutates_global_registry(self) -> None:
        called = []

        async def _ingestor(_query):
            called.append(True)
            return []

        registry = {"sentinel": _ingestor}
        pipeline = UniversalCoScientistPipeline(
            SimpleNamespace(
                call_worker=AsyncMock(
                    return_value=json.dumps(
                        _cluster().model_dump(mode="json"),
                        ensure_ascii=False,
                    )
                )
            ),
            _Blackboard(),
            disable_ingestors=True,
        )
        with patch.object(hub, "data_ingestors", registry), patch.object(
            embedding_module.embedding_engine,
            "filter_and_ingest_news",
            AsyncMock(return_value=None),
        ), patch.object(
            embedding_module.embedding_engine,
            "semantic_search",
            AsyncMock(return_value=[]),
        ):
            cluster = await pipeline.stage1_ingest_and_structure(
                "query", [], "macro_econ"
            )
            self.assertIs(hub.data_ingestors, registry)

        self.assertEqual(called, [])
        self.assertEqual(cluster.cluster_id, "cluster_1")

    def test_disabled_theory_algorithms_do_not_mutate_registry(self) -> None:
        registry = {
            "macro_stress_v57": object(),
            "arima_garch": object(),
            "arima_garch_legacy": object(),
        }
        pipeline = UniversalCoScientistPipeline(
            SimpleNamespace(),
            _Blackboard(),
            disabled_theory_algorithms=["arima_garch", "arima_garch_legacy"],
        )
        with patch.object(hub, "theory_algorithms", registry):
            active = dict(pipeline._active_theory_algorithms())
            self.assertEqual(list(active), ["macro_stress_v57"])
            self.assertIs(hub.theory_algorithms, registry)
            self.assertEqual(len(registry), 3)


# ---------------------------------------------------------------------------
# Stage 6 model switching + sandbox attestation
# ---------------------------------------------------------------------------
class Stage6SandboxTests(unittest.IsolatedAsyncioTestCase):
    def _pipeline(self, router) -> UniversalCoScientistPipeline:
        pipeline = UniversalCoScientistPipeline(router, _Blackboard())
        return pipeline

    async def test_attempt_two_requests_a_different_model(self) -> None:
        router = _Stage6Router(
            ["model-a", "model-b"], [_sandbox_payload(), _sandbox_payload()]
        )
        pipeline = self._pipeline(router)
        cluster = _cluster()
        failures = [
            {"exit_code": 1, "stdout": "", "stderr": "boom"},
            {
                "exit_code": 0,
                "stdout": (
                    '{"computed_metrics": {"x": 1.0}, "passed": true, '
                    '"all_bounds_satisfied": true}'
                ),
                "stderr": "",
                "computed_metrics": {"x": 1.0},
            },
        ]
        bounds = [
            MetricBoundSpec(
                metric_name="x",
                operator="<=",
                threshold_value=2.0,
                unit="%",
            )
        ]
        with patch.object(
            __import__(
                "app.orchestrator.universal_pipeline",
                fromlist=["sandbox_runner"],
            ).sandbox_runner,
            "run_code",
            AsyncMock(side_effect=failures),
        ), patch.object(
            __import__(
                "app.orchestrator.universal_pipeline",
                fromlist=["sandbox_runner"],
            ).sandbox_runner,
            "cleanup",
            AsyncMock(return_value=None),
        ):
            result = await pipeline.stage6_sandbox_rewrite(
                "task_1",
                _hypothesis("gen_1_hyp_1"),
                None,
                cluster,
                bounds,
            )

        self.assertEqual(result["status"], "VIABLE")
        self.assertEqual(result["attempts"], 2)
        self.assertIsNone(router.calls[0]["preferred_model"])
        self.assertEqual(router.calls[1]["preferred_model"], "model-b")
        self.assertFalse(
            any(
                "MODEL_SWITCH_UNAVAILABLE" in item
                for item in result["stderr_trace"]
            )
        )
        self.assertTrue(
            result["sandbox_certificate"]["bounds_satisfied"]
        )

    async def test_missing_alternative_model_is_reported(self) -> None:
        router = _Stage6Router(
            ["model-a"], [_sandbox_payload(), _sandbox_payload()]
        )
        pipeline = self._pipeline(router)
        failures = [
            {"exit_code": 1, "stdout": "", "stderr": "boom"},
            {"exit_code": 1, "stdout": "", "stderr": "boom"},
        ]
        with patch.object(
            __import__(
                "app.orchestrator.universal_pipeline",
                fromlist=["sandbox_runner"],
            ).sandbox_runner,
            "run_code",
            AsyncMock(side_effect=failures),
        ), patch.object(
            __import__(
                "app.orchestrator.universal_pipeline",
                fromlist=["sandbox_runner"],
            ).sandbox_runner,
            "cleanup",
            AsyncMock(return_value=None),
        ):
            result = await pipeline.stage6_sandbox_rewrite(
                "task_1",
                _hypothesis("gen_1_hyp_1"),
                None,
                _cluster(),
            )

        self.assertEqual(result["status"], "DEAD_BRANCH")
        self.assertTrue(
            any(
                item.startswith("MODEL_SWITCH_UNAVAILABLE")
                for item in result["stderr_trace"]
            )
        )

    def test_sandbox_success_requires_explicit_contract_flags(self) -> None:
        pipeline = UniversalCoScientistPipeline(
            SimpleNamespace(), _Blackboard()
        )
        bound = MetricBoundSpec(
            metric_name="x",
            operator="<=",
            threshold_value=2.0,
            unit="%",
        )
        self.assertTrue(
            pipeline._verify_universal_bounds(
                '{"computed_metrics": {"x": 1.0}, "passed": true, '
                '"all_bounds_satisfied": true}',
                [bound],
            )
        )
        self.assertFalse(
            pipeline._verify_universal_bounds(
                '{"computed_metrics": {"x": 1.0}}', [bound]
            )
        )
        self.assertFalse(
            pipeline._verify_universal_bounds(
                '{"computed_metrics": {"x": 1.0}, "passed": false, '
                '"all_bounds_satisfied": true}',
                [bound],
            )
        )
        self.assertFalse(
            pipeline._verify_universal_bounds(
                '{"computed_metrics": {"x": NaN}, "passed": true, '
                '"all_bounds_satisfied": true}',
                [bound],
            )
        )


# ---------------------------------------------------------------------------
# ProbLog scanner: viable guard + killable timeout
# ---------------------------------------------------------------------------
class ProbLogPhase5Tests(unittest.IsolatedAsyncioTestCase):
    def _ontology(self, positive_rules):
        return TaskOntologySchema(
            domain_tag="macro_econ",
            allowed_predicates=["cpi", "policy_rate"],
            positive_rules=positive_rules,
            conflict_rules=[],
        )

    def test_missing_viable_rule_fails_closed_without_running_problog(self) -> None:
        scanner = DynamicProbLogScanner()
        with patch(
            "app.logic_engine.problog_scanner._run_problog_process"
        ) as run:
            result = scanner.scan_hypothesis_dynamic(
                "gen_1_hyp_1",
                {"cpi": 0.9},
                self._ontology([]),
            )
        self.assertEqual(result["status"], "REJECTED")
        self.assertEqual(result["viability_score"], 0.0)
        run.assert_not_called()

    def test_timeout_result_is_explicit(self) -> None:
        scanner = DynamicProbLogScanner()
        ontology = self._ontology(
            [
                DynamicRuleSpec(
                    rule_id="r1",
                    weight=0.9,
                    conditions=["cpi"],
                    description_vi="ok",
                )
            ]
        )
        with patch(
            "app.logic_engine.problog_scanner._run_problog_process",
            return_value={"timeout": True},
        ):
            result = scanner.scan_hypothesis_dynamic(
                "gen_1_hyp_1", {"cpi": 0.9}, ontology
            )
        self.assertEqual(result["status"], "TIMEOUT")
        self.assertIn("bị kill", result["error"])

    def test_net_fuzzy_score_uses_returned_probabilities(self) -> None:
        scanner = DynamicProbLogScanner()
        ontology = self._ontology(
            [
                DynamicRuleSpec(
                    rule_id="r1",
                    weight=0.9,
                    conditions=["cpi"],
                    description_vi="ok",
                )
            ]
        )
        with patch(
            "app.logic_engine.problog_scanner._run_problog_process",
            return_value={
                "viable(gen_1_hyp_1)": 0.8,
                "has_conflict(gen_1_hyp_1)": 0.25,
                "conflict_0(gen_1_hyp_1)": 0.25,
            },
        ):
            result = scanner.scan_hypothesis_dynamic(
                "gen_1_hyp_1", {"cpi": 0.9}, ontology
            )
        self.assertAlmostEqual(result["net_fuzzy_score"], 0.6)
        self.assertEqual(result["status"], "PASSED")


# ---------------------------------------------------------------------------
# Embedding vector-space isolation and localized numbers
# ---------------------------------------------------------------------------
class _FakeChroma:
    def __init__(self):
        self.names = []

    def get_or_create_collection(self, name, metadata=None):
        self.names.append(name)
        return SimpleNamespace(name=name)


class EmbeddingPhase5Tests(unittest.TestCase):
    def _engine(self, chroma=None) -> EmbeddingFilterEngine:
        return EmbeddingFilterEngine(
            provider="embeddinggemma",
            chroma_client=chroma or _FakeChroma(),
            http_client=object(),
            collection_name="phase5_test",
        )

    def test_vectors_from_different_models_use_different_collections(self) -> None:
        chroma = _FakeChroma()
        engine = self._engine(chroma)
        first = engine.active_collection_name
        self.assertEqual(engine.collection.name, first)
        engine.ollama_model = "another-embedding-model"
        second = engine.active_collection_name
        self.assertNotEqual(first, second)
        self.assertEqual(engine.collection.name, second)
        self.assertEqual(set(chroma.names), {first, second})
        self.assertEqual(len(first.rsplit("__", 1)[1]), 10)

    def test_provider_status_reports_active_embedding_space(self) -> None:
        engine = self._engine()
        status = engine.provider_status()
        self.assertEqual(
            status["embedding_space"],
            f"{engine.provider}:{engine.ollama_model}",
        )
        self.assertEqual(
            status["collection_name"], engine.active_collection_name
        )

    def test_localized_numbers_are_not_silently_rescaled(self) -> None:
        cases = {
            "1.200,5": 1200.5,
            "1,200.5": 1200.5,
            "1.200": 1200.0,
            "0.125": 0.125,
            "3.5": 3.5,
            "1.234.567": 1234567.0,
            "12,34": 12.34,
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(parse_localized_number(raw), expected)

    def test_numerical_conflict_uses_parsed_values(self) -> None:
        engine = self._engine()
        result = engine._detect_numerical_conflict(
            ["Lạm phát 5,5%", "Lạm phát 12,5%"]
        )
        self.assertTrue(result["has_numerical_divergence"])
        self.assertEqual(
            result["spread"]["percent"]["values"], [5.5, 12.5]
        )
        multi = _NUMERICAL_UNIT_RE.search("GDP 1.234.567,8 tỷ")
        self.assertIsNotNone(multi)
        self.assertEqual(
            parse_localized_number(multi.group(1)), 1234567.8
        )


# ---------------------------------------------------------------------------
# Re-validation: active similarity threshold + redaction
# ---------------------------------------------------------------------------
class RevalidationPhase5Tests(unittest.IsolatedAsyncioTestCase):
    def _entry(self) -> CacheLogEntry:
        return CacheLogEntry(
            entry_id="entry-1",
            run_id="run-1",
            state="consumed_by_engine",
            content="CPI tăng do giá lương thực",
        )

    async def test_grounding_rejects_unrelated_claim_at_new_threshold(self) -> None:
        text = "CPI tăng do giá lương thực"
        other = "Chính sách tiền tệ độc lập"
        client = _EmbeddingClient(
            {text: [1.0, 0.0], other: [0.0, 1.0]}
        )
        revalidator = Revalidator(embedding_client=client)
        macro = MacroResult(
            run_id="run-1",
            summary="Tóm tắt",
            claims=[
                MacroClaim(
                    text=other,
                    support=["entry-1", "https://example.com/source"],
                )
            ],
        )
        check = await revalidator._grounding(macro, None, [self._entry()])
        self.assertFalse(check.passed)
        self.assertIn("0.620", check.failed_items[0])
        self.assertIn("embedding cosine", check.method or "")

    async def test_grounding_accepts_supported_claim(self) -> None:
        text = "CPI tăng do giá lương thực"
        client = _EmbeddingClient({text: [1.0, 0.0]})
        revalidator = Revalidator(embedding_client=client)
        macro = MacroResult(
            run_id="run-1",
            summary="Tóm tắt",
            claims=[
                MacroClaim(
                    text=text,
                    support=["entry-1", "https://example.com/source"],
                )
            ],
        )
        check = await revalidator._grounding(macro, None, [self._entry()])
        self.assertTrue(check.passed, check.failed_items)

    async def test_consistency_failure_excerpt_redacts_secrets(self) -> None:
        entry_text = "CPI tăng do giá lương thực"
        secret_text = "api_key=sk-supersecretvalue12345"
        client = _EmbeddingClient(
            {entry_text: [1.0, 0.0], secret_text: [0.0, 1.0]}
        )
        config = load_pipeline_config().revalidation
        revalidator = Revalidator(config, embedding_client=client)
        macro = MacroResult(
            run_id="run-1",
            summary="Tóm tắt",
            claims=[MacroClaim(text=secret_text, support=[])],
        )
        check = await revalidator._consistency(
            macro, None, [self._entry()], dry_run=True
        )
        self.assertFalse(check.passed)
        self.assertIn("[REDACTED]", check.failed_items[0])
        self.assertNotIn("supersecretvalue", check.failed_items[0])
        self.assertIn("0.620", check.method or "")

    def test_config_uses_aligned_similarity_thresholds(self) -> None:
        config = load_pipeline_config().revalidation
        self.assertEqual(config.grounding_similarity_threshold, 0.62)
        self.assertEqual(config.consistency_similarity_threshold, 0.62)


# ---------------------------------------------------------------------------
# Explicit orchestration context (no env/global mutation)
# ---------------------------------------------------------------------------
class OrchestratorContextTests(unittest.IsolatedAsyncioTestCase):
    async def test_s6_passes_context_without_mutating_environment(self) -> None:
        from app.pipeline_v2.orchestrator import PipelineOrchestrator

        captured = {}

        class _FakePipeline:
            def __init__(self, router, blackboard, **kwargs):
                captured.update(kwargs)
                self.router = router

            async def run(self, *args, **kwargs):
                return SimpleNamespace(
                    task_id="task_1",
                    domain_tag="macro_econ",
                    viable_pareto_frontier=[],
                    rejected_dead_branches=[],
                    newly_compiled_negative_rules=[],
                    model_dump=lambda mode="json": {"task_id": "task_1"},
                )

        orchestrator = PipelineOrchestrator(
            embedding_client=object(), include_orchestration_in_output=False
        )
        raw = RawMaterial(
            run_id="run-1",
            query="Lạm phát CPI",
            requested_mode="macro",
            query_breakdown={
                "run_id": "run-1",
                "query": "Lạm phát CPI",
                "macro_topics": ["inflation"],
                "micro_topics": [],
                "search_queries": ["CPI"],
            },
        )
        macro = MacroResult(
            run_id="run-1",
            summary="Tóm tắt vĩ mô",
            artifact_path="/tmp/explicit_macro.json",
        )
        bundle = SimpleNamespace(
            router=SimpleNamespace(
                trace=[], last_model="model-a", extra_secrets=[]
            ),
            extra_secrets=[],
            warnings=[],
        )
        registry = {"sentinel": object()}
        env_before = dict(os.environ)
        with tempfile.TemporaryDirectory() as directory, patch(
            "app.orchestrator.universal_pipeline.UniversalCoScientistPipeline",
            _FakePipeline,
        ), patch("app.plugins.load_plugins", lambda: None), patch.object(
            hub, "data_ingestors", registry
        ):
            summary = await orchestrator._run_orchestrator(
                run_id="run-1",
                raw=raw,
                macro=macro,
                micro=None,
                bundle=bundle,
                run_dir=Path(directory),
                write_artifacts=False,
                persist_opt_in=False,
                warnings=[],
            )
            self.assertIs(hub.data_ingestors, registry)
            self.assertEqual(
                list(Path(directory).rglob("macro_stress_invocations")), []
            )

        self.assertIsNotNone(summary)
        self.assertEqual(
            captured["theory_context"]["artifact_path"],
            "/tmp/explicit_macro.json",
        )
        self.assertNotIn("invocation_dir", captured["theory_context"])
        self.assertEqual(
            captured["compiled_memory_path"],
            str(Path(directory) / "verifier_compiled_memory.json"),
        )
        self.assertTrue(captured["disable_ingestors"])
        self.assertEqual(dict(os.environ), env_before)

    def test_orchestration_sources_have_no_process_global_mutation(self) -> None:
        for relative in (
            "app/pipeline_v2/orchestrator.py",
            "app/services/full_circle_workflow.py",
        ):
            source = (REPO_ROOT / relative).read_text(encoding="utf-8")
            with self.subTest(file=relative):
                self.assertNotIn("os.environ[", source)
                self.assertNotIn("hub.data_ingestors.clear()", source)
                self.assertNotIn(
                    ".COMPILED_MEMORY_PATH =", source
                )
                self.assertNotIn("theory_algorithms.pop(", source)


class TheoryPluginContextTests(unittest.IsolatedAsyncioTestCase):
    async def test_macro_plugin_prefers_explicit_artifact_path(self) -> None:
        from app.plugins.critics_theoretical import macro_stress_v57

        seen = []

        def _fake_load(path=None):
            seen.append(path)
            return None

        with patch.object(
            macro_stress_v57, "_load_artifact", side_effect=_fake_load
        ), patch.dict(
            os.environ,
            {"MACRO_STRESS_ARTIFACT_PATH": "/env/ignored.json"},
            clear=False,
        ):
            result = await macro_stress_v57.macro_stress_v57_theory(
                {}, artifact_path="/explicit/macro.json"
            )
        self.assertEqual(seen, ["/explicit/macro.json"])
        self.assertEqual(result["status"], "SKIPPED")

    def test_macro_plugin_invocation_dir_is_explicit(self) -> None:
        from app.plugins.critics_theoretical import macro_stress_v57

        with tempfile.TemporaryDirectory() as explicit, \
                tempfile.TemporaryDirectory() as env_dir, patch.dict(
                    os.environ,
                    {"MACRO_STRESS_INVOCATION_DIR": env_dir},
                    clear=False,
                ):
            macro_stress_v57._record_invocation({}, {}, explicit)
            self.assertEqual(len(list(Path(explicit).glob("*.json"))), 1)
            self.assertEqual(list(Path(env_dir).glob("*.json")), [])

    async def test_arima_plugin_accepts_explicit_stats_path(self) -> None:
        from app.plugins.critics_theoretical import arima_garch_theory

        seen = []

        def _fake_load(path=None):
            seen.append(path)
            return None

        with patch.object(
            arima_garch_theory, "_load_artifact", side_effect=_fake_load
        ):
            result = await arima_garch_theory.arima_garch_theory(
                {}, stats_path="/explicit/stats.json"
            )
        self.assertEqual(seen, ["/explicit/stats.json"])
        self.assertEqual(result["status"], "SKIPPED")


# ---------------------------------------------------------------------------
# LLM cache key, CLI dispatch, run-scoped compiled memory, MatrAIx labels
# ---------------------------------------------------------------------------
class LlmCacheKeyTests(unittest.TestCase):
    def test_local_provider_keys_on_local_model_name(self) -> None:
        engine = LLMRoutingEngine()
        with patch.object(settings, "LLM_PROVIDER", "local_ollama"), patch.object(
            settings, "LOCAL_MODEL_NAME", "local-one"
        ), patch.object(settings, "CLOUD_MODEL_NAME", "cloud-one"):
            first = engine._get_cache_key("prompt", "Schema")
            cloud_key = engine._get_cache_key("prompt", "Schema")
        with patch.object(settings, "LLM_PROVIDER", "local_ollama"), patch.object(
            settings, "LOCAL_MODEL_NAME", "local-two"
        ), patch.object(settings, "CLOUD_MODEL_NAME", "cloud-one"):
            second = engine._get_cache_key("prompt", "Schema")
        self.assertNotEqual(first, second)
        self.assertEqual(first, cloud_key)


class CliDispatchTests(unittest.TestCase):
    def test_mode_equals_form_is_routed_to_pipeline_v2(self) -> None:
        import run_full_workflow

        self.assertTrue(
            run_full_workflow._is_pipeline_v2_invocation(
                ["--mode=macro", "--query", "CPI"]
            )
        )
        self.assertTrue(
            run_full_workflow._is_pipeline_v2_invocation(
                ["--mode", "macro"]
            )
        )
        self.assertFalse(
            run_full_workflow._is_pipeline_v2_invocation(
                ["--query", "CPI"]
            )
        )


class FullCircleRecheckTests(unittest.TestCase):
    def test_default_theory_accepts_run_scoped_exclusion(self) -> None:
        from app.services.full_circle_workflow import (
            _is_default_theory_registry,
        )

        registered = {
            "macro_stress_v57": object(),
            "arima_garch": object(),
        }
        self.assertTrue(
            _is_default_theory_registry(
                registered, ["arima_garch", "arima_garch_legacy"]
            )
        )
        self.assertFalse(_is_default_theory_registry(registered, []))
        self.assertTrue(
            _is_default_theory_registry(
                {"macro_stress_v57": object()}, []
            )
        )


class NegativeMemoryPathTests(unittest.TestCase):
    def test_two_compilers_use_independent_paths(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            first = Path(directory) / "run-a.json"
            second = Path(directory) / "run-b.json"
            compiler_a = NegativeMemoryCompiler(
                compiled_memory_path=str(first)
            )
            compiler_b = NegativeMemoryCompiler(
                compiled_memory_path=str(second)
            )
            compiler_a._save_store({"macro_econ": [{"rule_id": "a"}]})
            compiler_b._save_store({"macro_econ": [{"rule_id": "b"}]})
            self.assertIn(
                '"rule_id": "a"', first.read_text(encoding="utf-8")
            )
            self.assertNotIn(
                '"rule_id": "a"', second.read_text(encoding="utf-8")
            )


class MatraixMockLabelTests(unittest.IsolatedAsyncioTestCase):
    async def test_survey_responses_are_labeled_mock(self) -> None:
        from app.matraix_sim.survey_task import MatraixSurveyRunner

        runner = MatraixSurveyRunner([])
        response = await runner._query_agent(
            None,
            {"id": 1, "price_sensitivity": "High"},
            "lạm phát",
        )
        self.assertEqual(response.data_source, "mock")
        self.assertTrue(response.is_synthetic)
        self.assertTrue(response.will_cut_spending)

    async def test_aggregate_rejects_empty_and_labels_output(self) -> None:
        from app.matraix_sim.aggregrator import aggregate_survey_metrics
        from app.matraix_sim.survey_task import SurveyResponse

        with self.assertRaises(ValueError):
            aggregate_survey_metrics([])
        result = aggregate_survey_metrics(
            [
                SurveyResponse(
                    agent_id=1,
                    will_cut_spending=True,
                    cut_category="Dining Out",
                    sentiment_score=-0.5,
                ),
                SurveyResponse(
                    agent_id=2,
                    will_cut_spending=False,
                    cut_category="None",
                    sentiment_score=0.1,
                ),
            ]
        )
        self.assertEqual(result["data_source"], "mock")
        self.assertTrue(result["is_synthetic"])
        self.assertIn("mock", result["warning_vi"])

    def test_cached_personas_are_relabelled_on_read(self) -> None:
        from app.matraix_sim import persona_loader

        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / "personas.json"
            cache.write_text(
                json.dumps([{"id": 1, "price_sensitivity": "High"}]),
                encoding="utf-8",
            )
            with patch.object(persona_loader, "CACHE_FILE", str(cache)):
                personas = persona_loader.PersonaManager(
                    sample_size=1
                ).load_personas()
        self.assertEqual(personas[0]["data_source"], "mock")
        self.assertTrue(personas[0]["is_synthetic"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
