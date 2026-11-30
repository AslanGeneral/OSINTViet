#!/usr/bin/env python3
"""Phase 1 security regression tests.

Run:
    .venv/bin/python tests/test_security_fixes.py

Covers:
* the committed Unified API config is disabled and contains no key;
* importing ``llm_engine`` no longer applies or leaks config at import time;
* disabling the distributor restores the process defaults;
* every sensitive admin route rejects requests without a valid passcode;
* the distributor test endpoint rejects private/loopback URLs (SSRF);
* an empty stored key is preserved when the form submits an empty key;
* a single ``CLOUD_API_KEY`` produces a usable router endpoint;
* sandbox code cannot import ``os``/``socket`` or call ``open``;
* the sandbox applies RLIMIT_NOFILE/FSIZE/CPU before exec.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1 import admin_portal
from app.core.config import settings
from app.core.smart_key_router import SmartKeyPoolRouter
from app.sandbox import runner as sandbox_runner_module
from app.sandbox.static_guard import validate_sandbox_source
from app.services import json_router
from app.services.json_router import _validate_sandbox_code
from app.services.llm_engine import (
    _BASE_CLOUD_API_KEY,
    _BASE_CLOUD_API_BASE_URL,
    _BASE_CLOUD_MODEL_NAME,
    _BASE_LLM_PROVIDER,
    apply_unified_api_config,
    restore_default_llm_settings,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = REPO_ROOT / "config" / "unified_api_config.json"
ADMIN_PASSCODE = "phase1-test-passcode-9f4c"


def _build_admin_client() -> TestClient:
    app = FastAPI()
    app.include_router(admin_portal.router, prefix="/api/v1")
    return TestClient(app)


class UnifiedApiConfigTests(unittest.TestCase):
    def tearDown(self) -> None:
        restore_default_llm_settings()

    def test_repo_config_is_disabled_and_keyless(self) -> None:
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        self.assertIs(data.get("enabled"), False)
        self.assertEqual(data.get("api_key"), "")

    def test_importing_llm_engine_does_not_apply_config(self) -> None:
        env = os.environ.copy()
        env["LLM_PROVIDER"] = "local_ollama"
        env["CLOUD_API_KEY"] = ""
        for name in ("OSINT_BYOK_API_KEY", "OSINT_BYOK_BASE_URL", "OSINT_BYOK_MODEL"):
            env.pop(name, None)
        code = (
            "import os\n"
            "import app.services.llm_engine as engine\n"
            "print(engine.settings.LLM_PROVIDER)\n"
            "print(os.environ.get('OSINT_BYOK_API_KEY', ''))\n"
        )
        completed = subprocess.run(
            [sys.executable, "-c", code],
            cwd=REPO_ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        lines = completed.stdout.splitlines()
        self.assertEqual(lines[0], "local_ollama")
        self.assertEqual(lines[1], "")

    def test_disabled_config_restores_runtime_defaults(self) -> None:
        settings.LLM_PROVIDER = "openai_compatible"
        settings.CLOUD_API_KEY = "poisoned-key"
        settings.CLOUD_MODEL_NAME = "poisoned-model"
        os.environ["OSINT_BYOK_API_KEY"] = "poisoned-key"
        os.environ["OSINT_BYOK_BASE_URL"] = "https://poisoned.invalid/v1"
        os.environ["OSINT_BYOK_MODEL"] = "poisoned-model"

        applied = apply_unified_api_config(str(CONFIG_PATH))

        self.assertFalse(applied)
        self.assertEqual(settings.LLM_PROVIDER, _BASE_LLM_PROVIDER)
        self.assertEqual(settings.CLOUD_API_KEY, _BASE_CLOUD_API_KEY)
        self.assertEqual(settings.CLOUD_API_BASE_URL, _BASE_CLOUD_API_BASE_URL)
        self.assertEqual(settings.CLOUD_MODEL_NAME, _BASE_CLOUD_MODEL_NAME)
        self.assertNotIn("OSINT_BYOK_API_KEY", os.environ)
        self.assertNotIn("OSINT_BYOK_BASE_URL", os.environ)
        self.assertNotIn("OSINT_BYOK_MODEL", os.environ)

    def test_enabled_config_without_key_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "unified.json"
            path.write_text(
                json.dumps(
                    {
                        "enabled": True,
                        "api_key": "",
                        "base_url": "https://api.example.com/v1",
                        "model_name": "demo-model",
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaises(RuntimeError):
                apply_unified_api_config(str(path))

    def test_enabled_config_applies_then_disable_restores(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "unified.json"
            path.write_text(
                json.dumps(
                    {
                        "enabled": True,
                        "api_key": "sk-test-phase1",
                        "base_url": "https://api.example.com/v1",
                        "model_name": "demo-model",
                    }
                ),
                encoding="utf-8",
            )
            self.assertTrue(apply_unified_api_config(str(path)))
            self.assertEqual(settings.LLM_PROVIDER, "openai_compatible")
            self.assertEqual(settings.CLOUD_API_KEY, "sk-test-phase1")
            self.assertEqual(os.environ.get("OSINT_BYOK_API_KEY"), "sk-test-phase1")

            path.write_text(
                json.dumps(
                    {
                        "enabled": False,
                        "api_key": "sk-test-phase1",
                        "base_url": "https://api.example.com/v1",
                        "model_name": "demo-model",
                    }
                ),
                encoding="utf-8",
            )
            self.assertFalse(apply_unified_api_config(str(path)))
            self.assertEqual(settings.LLM_PROVIDER, _BASE_LLM_PROVIDER)
            self.assertNotIn("OSINT_BYOK_API_KEY", os.environ)


class AdminAuthenticationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._previous_passcode = settings.ADMIN_PASSCODE
        settings.ADMIN_PASSCODE = ADMIN_PASSCODE
        cls.client = _build_admin_client()

    @classmethod
    def tearDownClass(cls) -> None:
        settings.ADMIN_PASSCODE = cls._previous_passcode

    def tearDown(self) -> None:
        settings.ADMIN_PASSCODE = ADMIN_PASSCODE
        restore_default_llm_settings()

    def test_public_site_config_read_stays_open(self) -> None:
        response = self.client.get("/api/v1/admin/site-config")
        self.assertEqual(response.status_code, 200)

    def test_sensitive_routes_require_passcode(self) -> None:
        cases = [
            ("POST", "/api/v1/admin/site-config", {"site_title": "x"}),
            ("GET", "/api/v1/admin/unified-api", None),
            ("POST", "/api/v1/admin/unified-api", {"enabled": False}),
            ("POST", "/api/v1/admin/unified-api/test", {}),
            ("POST", "/api/v1/admin/articles", {"title": "hello world", "chapeau": "a" * 20, "content": "c" * 40}),
            ("DELETE", "/api/v1/admin/articles", None),
            ("GET", "/api/v1/admin/system-stats", None),
            ("POST", "/api/v1/admin/test-api", {"target": "database"}),
            ("GET", "/api/v1/admin/error-logs", None),
            ("POST", "/api/v1/admin/trigger-scraper", None),
        ]
        for method, path, body in cases:
            with self.subTest(path=path, method=method):
                response = self.client.request(method, path, json=body)
                self.assertEqual(response.status_code, 401)

    def test_wrong_passcode_is_rejected(self) -> None:
        response = self.client.post(
            "/api/v1/admin/verify",
            headers={"X-Admin-Passcode": "wrong-passcode"},
        )
        self.assertEqual(response.status_code, 401)

    def test_correct_passcode_is_accepted(self) -> None:
        response = self.client.post(
            "/api/v1/admin/verify",
            headers={"X-Admin-Passcode": ADMIN_PASSCODE},
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["authenticated"])

    def test_unconfigured_passcode_fails_closed(self) -> None:
        settings.ADMIN_PASSCODE = ""
        for candidate in ("", "anything"):
            with self.subTest(candidate=candidate):
                response = self.client.post(
                    "/api/v1/admin/verify",
                    headers={"X-Admin-Passcode": candidate},
                )
                self.assertEqual(response.status_code, 401)

    def test_private_distributor_url_is_rejected(self) -> None:
        headers = {"X-Admin-Passcode": ADMIN_PASSCODE}
        for url in (
            "http://127.0.0.1:8000/v1",
            "http://localhost:11434/v1",
            "http://169.254.169.254/latest/meta-data",
            "file:///etc/passwd",
        ):
            with self.subTest(url=url):
                response = self.client.post(
                    "/api/v1/admin/unified-api/test",
                    headers=headers,
                    json={"api_key": "sk-test", "base_url": url},
                )
                self.assertEqual(response.status_code, 400)

    def test_empty_key_preserves_the_stored_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "unified.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(
                    {
                        "enabled": False,
                        "provider_name": "OpenRouter",
                        "api_key": "sk-stored-secret",
                        "base_url": "https://93.184.216.34/v1",
                        "model_name": "demo-model",
                    },
                    handle,
                )
            with patch.object(admin_portal, "UNIFIED_API_CONFIG_PATH", path):
                response = self.client.post(
                    "/api/v1/admin/unified-api",
                    headers={"X-Admin-Passcode": ADMIN_PASSCODE},
                    json={
                        "enabled": False,
                        "provider_name": "OpenRouter",
                        "api_key": "",
                        "base_url": "https://93.184.216.34/v1",
                        "model_name": "demo-model",
                    },
                )
            self.assertEqual(response.status_code, 200, response.text)
            saved = json.loads(Path(path).read_text(encoding="utf-8"))
            self.assertEqual(saved["api_key"], "sk-stored-secret")
            self.assertFalse(saved["enabled"])

    def test_enable_without_any_stored_key_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "unified.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(
                    {
                        "enabled": False,
                        "provider_name": "OpenRouter",
                        "api_key": "",
                        "base_url": "https://93.184.216.34/v1",
                        "model_name": "demo-model",
                    },
                    handle,
                )
            with patch.object(admin_portal, "UNIFIED_API_CONFIG_PATH", path):
                response = self.client.post(
                    "/api/v1/admin/unified-api",
                    headers={"X-Admin-Passcode": ADMIN_PASSCODE},
                    json={
                        "enabled": True,
                        "provider_name": "OpenRouter",
                        "api_key": "",
                        "base_url": "https://93.184.216.34/v1",
                        "model_name": "demo-model",
                    },
                )
            self.assertEqual(response.status_code, 400)


class CloudPoolTests(unittest.IsolatedAsyncioTestCase):
    async def test_single_cloud_key_becomes_an_endpoint(self) -> None:
        with patch.object(settings, "GEMINI_API_KEYS", ""), patch.object(
            settings, "EXTRA_API_KEYS", ""
        ), patch.object(settings, "CLOUD_API_KEY", "sk-single-key"), patch.object(
            settings, "CLOUD_API_BASE_URL", "https://api.example.com/v1/chat/completions"
        ), patch.object(
            settings, "CLOUD_MODEL_NAME", "demo-model"
        ):
            self.assertTrue(json_router._has_cloud_pool())
            router = SmartKeyPoolRouter()
            try:
                self.assertEqual(len(router.endpoints), 1)
                endpoint = router.endpoints[0]
                self.assertEqual(endpoint.api_key, "sk-single-key")
                self.assertEqual(endpoint.model, "demo-model")
                self.assertEqual(endpoint.base_url, "https://api.example.com/v1")
            finally:
                await router.close()

    async def test_empty_pool_is_not_reported_as_available(self) -> None:
        with patch.object(settings, "GEMINI_API_KEYS", ""), patch.object(
            settings, "EXTRA_API_KEYS", ""
        ), patch.object(settings, "CLOUD_API_KEY", ""), patch.object(
            settings, "CLOUD_API_BASE_URL", ""
        ), patch.object(
            settings, "CLOUD_MODEL_NAME", ""
        ):
            self.assertFalse(json_router._has_cloud_pool())

    async def test_router_with_no_endpoint_fails_closed(self) -> None:
        with patch.object(settings, "GEMINI_API_KEYS", ""), patch.object(
            settings, "EXTRA_API_KEYS", ""
        ), patch.object(settings, "CLOUD_API_KEY", ""), patch.object(
            settings, "CLOUD_API_BASE_URL", ""
        ), patch.object(
            settings, "CLOUD_MODEL_NAME", ""
        ):
            with self.assertRaises(RuntimeError):
                SmartKeyPoolRouter()


class SandboxSecurityTests(unittest.IsolatedAsyncioTestCase):
    async def test_blocks_os_import_and_system_call(self) -> None:
        code = (
            "import os\n"
            "import json\n"
            "os.system('echo hacked')\n"
            "computed_metrics = {}\n"
            "print(json.dumps({'computed_metrics': computed_metrics}))\n"
        )
        result = await sandbox_runner_module.sandbox_runner.run_code(
            "phase1-security", "os-import", code
        )
        self.assertFalse(result["verified"])
        self.assertTrue(result["blocked"])
        self.assertIn("security violation", result["stderr"].lower())

    async def test_blocks_open_of_system_file(self) -> None:
        code = (
            "import json\n"
            "computed_metrics = {'n': len(open('/etc/passwd').read())}\n"
            "print(json.dumps({'computed_metrics': computed_metrics}))\n"
        )
        result = await sandbox_runner_module.sandbox_runner.run_code(
            "phase1-security", "open-file", code
        )
        self.assertFalse(result["verified"])
        self.assertTrue(result["blocked"])
        self.assertIn("open", result["stderr"])

    async def test_blocks_dunder_escape(self) -> None:
        code = (
            "import json\n"
            "computed_metrics = {'x': str((1).__class__.__bases__)}\n"
            "print(json.dumps({'computed_metrics': computed_metrics}))\n"
        )
        result = await sandbox_runner_module.sandbox_runner.run_code(
            "phase1-security", "dunder", code
        )
        self.assertTrue(result["blocked"])
        self.assertIn("dunder", result["stderr"])

    async def test_safe_stdlib_code_still_runs(self) -> None:
        code = (
            "import json\n"
            "import math\n"
            "computed_metrics = {'sqrt2': math.sqrt(2)}\n"
            "print(json.dumps({'computed_metrics': computed_metrics, 'passed': True}))\n"
        )
        result = await sandbox_runner_module.sandbox_runner.run_code(
            "phase1-security", "safe", code
        )
        self.assertTrue(result["verified"], result["stderr"])
        self.assertEqual(result["computed_metrics"]["sqrt2"], 2 ** 0.5)

    async def test_llm_validation_uses_the_same_guard(self) -> None:
        code = (
            "import os\n"
            "import json\n"
            "computed_metrics = {}\n"
            "print(json.dumps({'computed_metrics': computed_metrics}))\n"
        )
        ok, error = _validate_sandbox_code(code, "")
        self.assertFalse(ok)
        self.assertIn("static guard", error)

    def test_static_guard_allowlist(self) -> None:
        self.assertIsNone(
            validate_sandbox_source(
                "import json, math, statistics\n"
                "print(json.dumps({'computed_metrics': {'x': math.pi}}))\n"
            )
        )
        for code in (
            "import socket\n",
            "import subprocess\n",
            "import pathlib\n",
            "eval('1+1')\n",
            "__import__('os')\n",
        ):
            with self.subTest(code=code):
                self.assertIsNotNone(validate_sandbox_source(code))


class SandboxResourceLimitTests(unittest.TestCase):
    @unittest.skipUnless(hasattr(os, "fork"), "POSIX only")
    def test_preexec_applies_kernel_limits(self) -> None:
        read_fd, write_fd = os.pipe()
        pid = os.fork()
        if pid == 0:  # pragma: no cover - child process
            try:
                os.close(read_fd)
                sandbox_runner_module._sandbox_preexec()
                import resource

                nofile = resource.getrlimit(resource.RLIMIT_NOFILE)[0]
                fsize = resource.getrlimit(resource.RLIMIT_FSIZE)[0]
                cpu = resource.getrlimit(resource.RLIMIT_CPU)[0]
                os.write(write_fd, f"{nofile},{fsize},{cpu}".encode())
            finally:
                os._exit(0)

        os.close(write_fd)
        payload = os.read(read_fd, 128).decode()
        os.close(read_fd)
        os.waitpid(pid, 0)
        nofile, fsize, cpu = (int(part) for part in payload.split(","))
        self.assertEqual(nofile, sandbox_runner_module.SANDBOX_NOFILE_LIMIT)
        self.assertEqual(fsize, sandbox_runner_module.SANDBOX_FILE_SIZE_LIMIT_BYTES)
        self.assertEqual(cpu, int(sandbox_runner_module.SANDBOX_TIMEOUT_SECONDS) + 1)


if __name__ == "__main__":
    unittest.main()
