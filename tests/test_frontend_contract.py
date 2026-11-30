#!/usr/bin/env python3
"""Phase 3 frontend/backend contract regression tests.

Run:
    .venv/bin/python tests/test_frontend_contract.py

The checks are intentionally source-level: the frontend has no JavaScript test
runner in this repository, so the contract and no-fallback guarantees are
verified against the TypeScript sources, the reading-room template, and the
Pydantic models that define the wire format.
"""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.api.v1.pipeline_v2 import PipelineRunRequest
from app.pipeline_v2 import contracts
from app.schemas.macro_schema import MacroBreakdownResponse

TYPES_PATH = ROOT / "frontend" / "src" / "types" / "index.ts"
API_PATH = ROOT / "frontend" / "src" / "services" / "api.ts"
OUTPUT_VIEWER_PATH = (
    ROOT / "frontend" / "src" / "components" / "vscode" / "OutputViewer.tsx"
)
SITE_CONFIG_CONTEXT_PATH = (
    ROOT / "frontend" / "src" / "context" / "SiteConfigContext.tsx"
)
APP_TSX_PATH = ROOT / "frontend" / "src" / "App.tsx"
CHAT_PANEL_PATH = (
    ROOT / "frontend" / "src" / "components" / "vscode" / "ChatPanel.tsx"
)
READING_ROOM_PATH = ROOT / "app" / "templates" / "reading_room.html"


def _interface_fields(source: str, interface_name: str) -> set[str]:
    match = re.search(
        rf"export\s+interface\s+{re.escape(interface_name)}\s*\{{(.*?)\n\}}",
        source,
        flags=re.DOTALL,
    )
    if match is None:
        raise AssertionError(f"TypeScript interface {interface_name!r} not found")
    body = match.group(1)
    return set(re.findall(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\??\s*:", body, re.MULTILINE))


class PipelineContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.types_source = TYPES_PATH.read_text(encoding="utf-8")

    def _assert_model_fields(self, interface: str, model: type) -> None:
        declared = _interface_fields(self.types_source, interface)
        backend = set(model.model_fields)
        missing = backend - declared
        self.assertFalse(
            missing,
            f"{interface} is missing backend fields: {sorted(missing)}",
        )

    def test_pipeline_output_matches_backend(self) -> None:
        self._assert_model_fields("PipelineOutput", contracts.PipelineOutput)

    def test_nested_output_contracts_match_backend(self) -> None:
        pairs = {
            "MacroResult": contracts.MacroResult,
            "MacroClaim": contracts.MacroClaim,
            "MicroResult": contracts.MicroResult,
            "MicroTransmissionChain": contracts.MicroTransmissionChain,
            "RevalidationReport": contracts.RevalidationReport,
            "RevalidationCheck": contracts.RevalidationCheck,
            "PurgeReport": contracts.PurgeReport,
            "StructuredError": contracts.StructuredError,
            "ClassifierResult": contracts.ClassifierResult,
        }
        for interface, model in pairs.items():
            with self.subTest(interface=interface):
                self._assert_model_fields(interface, model)

    def test_request_contract_matches_http_endpoint(self) -> None:
        self._assert_model_fields("PipelineRunRequest", PipelineRunRequest)
        self._assert_model_fields("PersonalContext", contracts.PersonalContext)
        self._assert_model_fields("HouseholdProfile", contracts.HouseholdProfile)

    def test_article_breakdown_contract_matches_schema(self) -> None:
        self._assert_model_fields("MacroBreakdownResponse", MacroBreakdownResponse)
        self._assert_model_fields(
            "HouseholdImpact", MacroBreakdownResponse.model_fields["micro_impacts"].annotation.__args__[0]
        )


class NoFallbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.api_source = API_PATH.read_text(encoding="utf-8")
        cls.output_source = OUTPUT_VIEWER_PATH.read_text(encoding="utf-8")
        cls.reading_room_source = READING_ROOM_PATH.read_text(encoding="utf-8")

    def test_api_client_has_no_synthetic_pipeline_payloads(self) -> None:
        forbidden = [
            "run_sim_",
            "mockMap",
            "household_impacts",
            "verified_count",
            "purged_at",
        ]
        for marker in forbidden:
            with self.subTest(marker=marker):
                self.assertNotIn(marker, self.api_source)

    def test_output_viewer_has_no_fabricated_kpis(self) -> None:
        forbidden = [
            "0% ảo giác",
            "verified_count",
            "purged_at",
            "run_sim_",
        ]
        for marker in forbidden:
            with self.subTest(marker=marker):
                self.assertNotIn(marker, self.output_source)

    def test_reading_room_uses_real_breakdown_fields(self) -> None:
        for required in (
            "micro_impacts",
            "recommended_actions",
            "confidence_score",
        ):
            with self.subTest(required=required):
                self.assertIn(required, self.reading_room_source)
        for stale in (
            "household_impacts",
            "Net Fuzzy",
            "Giá thực phẩm dự báo biến động nhẹ",
            "ngưỡng tương đồng 0.42",
        ):
            with self.subTest(stale=stale):
                self.assertNotIn(stale, self.reading_room_source)

    def test_reading_room_escapes_api_values(self) -> None:
        self.assertIn("escapeHtml", self.reading_room_source)
        self.assertGreaterEqual(
            self.reading_room_source.count("escapeHtml("), 10
        )

    def test_site_config_update_does_not_fake_success(self) -> None:
        context_source = SITE_CONFIG_CONTEXT_PATH.read_text(encoding="utf-8")
        self.assertNotIn(
            "fallback to local state",
            context_source,
            "site-config updates must propagate API failures to the caller",
        )
        self.assertNotIn(
            "setConfig((prev) => ({ ...prev, ...newCfg }))",
            context_source,
            "the local config must only change after the backend commits it",
        )

    def test_site_config_read_does_not_hide_backend_errors(self) -> None:
        match = re.search(
            r"export\s+async\s+function\s+fetchSiteConfig\b.*?\n\}",
            self.api_source,
            flags=re.DOTALL,
        )
        self.assertIsNotNone(match)
        body = match.group(0)
        self.assertNotIn("catch", body)
        self.assertNotIn("return {", body)

    def test_react_spa_routes_cover_all_backend_pages(self) -> None:
        app_source = APP_TSX_PATH.read_text(encoding="utf-8")
        for route in (
            "/admin",
            "/reading-room",
            "/articles",
            "/indicating-room",
            "/tool",
            "/analysis-room",
            "/co-scientist-lab",
            "/pipeline-v2",
            "/about",
        ):
            with self.subTest(route=route):
                self.assertIn(route, app_source)
        self.assertIn("PipelineV2GuideView", app_source)
        self.assertIn("AboutView", app_source)

    def test_chat_panel_normalizes_budget_shares_to_one(self) -> None:
        chat_source = CHAT_PANEL_PATH.read_text(encoding="utf-8")
        self.assertIn("1 - (s0 + s1 + s2)", chat_source)
        self.assertIn("[0.25, 0.25, 0.25, 0.25]", chat_source)


if __name__ == "__main__":
    unittest.main(verbosity=2)
