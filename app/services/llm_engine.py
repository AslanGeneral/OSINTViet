import hashlib
import json
import os
from typing import Optional, Type, TypeVar
import httpx
from pydantic import BaseModel
from app.core.config import settings

T = TypeVar("T", bound=BaseModel)

DEFAULT_UNIFIED_API_CONFIG_PATH = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "../../config/unified_api_config.json")
)

# Snapshot the process defaults once.  Disabling the distributor must restore
# these values instead of leaving an admin-entered key active for the rest of
# the process lifetime.
_BASE_LLM_PROVIDER = settings.LLM_PROVIDER
_BASE_CLOUD_API_KEY = settings.CLOUD_API_KEY
_BASE_CLOUD_API_BASE_URL = settings.CLOUD_API_BASE_URL
_BASE_CLOUD_MODEL_NAME = settings.CLOUD_MODEL_NAME

_BYOK_ENV_KEYS = (
    "OSINT_BYOK_API_KEY",
    "OSINT_BYOK_BASE_URL",
    "OSINT_BYOK_MODEL",
)


def restore_default_llm_settings() -> None:
    """Restore the provider/key values captured at import time."""
    settings.LLM_PROVIDER = _BASE_LLM_PROVIDER
    settings.CLOUD_API_KEY = _BASE_CLOUD_API_KEY
    settings.CLOUD_API_BASE_URL = _BASE_CLOUD_API_BASE_URL
    settings.CLOUD_MODEL_NAME = _BASE_CLOUD_MODEL_NAME
    for name in _BYOK_ENV_KEYS:
        os.environ.pop(name, None)


def apply_unified_api_config(config_path: Optional[str] = None) -> bool:
    """Apply the Unified API Distributor config explicitly.

    This function is never executed at import time.  It is called from the
    application lifespan and from the admin endpoint after a config write, so a
    stale or disabled file cannot silently change the process-wide LLM provider.

    Returns ``True`` only when an enabled config with a non-empty API key was
    applied.  Malformed files and enabled-but-keyless configs raise instead of
    being swallowed: a half-configured distributor must fail closed.
    """
    path = config_path or DEFAULT_UNIFIED_API_CONFIG_PATH
    if not os.path.exists(path):
        restore_default_llm_settings()
        return False

    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(
            f"Unified API config at {path} is unreadable or invalid JSON: {exc}"
        ) from exc

    if not isinstance(data, dict):
        raise RuntimeError(
            f"Unified API config at {path} must be a JSON object, got {type(data).__name__}"
        )

    if not data.get("enabled"):
        restore_default_llm_settings()
        return False

    api_key = str(data.get("api_key") or "").strip()
    base_url = str(data.get("base_url") or "").strip()
    model_name = str(data.get("model_name") or "").strip()
    if not api_key:
        raise RuntimeError(
            "Unified API config is enabled but api_key is empty. "
            "Disable it or provide a key."
        )
    if not base_url or not model_name:
        raise RuntimeError(
            "Unified API config is enabled but base_url or model_name is empty."
        )

    settings.CLOUD_API_KEY = api_key
    settings.CLOUD_API_BASE_URL = base_url
    settings.CLOUD_MODEL_NAME = model_name
    settings.LLM_PROVIDER = "openai_compatible"
    os.environ["OSINT_BYOK_API_KEY"] = api_key
    os.environ["OSINT_BYOK_BASE_URL"] = base_url
    os.environ["OSINT_BYOK_MODEL"] = model_name
    return True


class LLMRoutingEngine:
    def __init__(self):
        self.provider = settings.LLM_PROVIDER
        self.cache_dir = settings.CACHE_DIR
        if settings.ENABLE_LLM_CACHE:
            os.makedirs(self.cache_dir, exist_ok=True)

    def _get_cache_key(self, prompt: str, schema_name: str) -> str:
        provider = getattr(settings, "LLM_PROVIDER", self.provider)
        # A local Ollama run must key on LOCAL_MODEL_NAME.  Keying every
        # provider on CLOUD_MODEL_NAME let two local models share cached
        # structured answers meant for different weights.
        if provider == "local_ollama":
            model_name = settings.LOCAL_MODEL_NAME
        else:
            model_name = settings.CLOUD_MODEL_NAME
        payload = f"{prompt}:{schema_name}:{provider}:{model_name}"
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    async def generate_structured(self, prompt: str, response_model: Type[T]) -> T:
        """Ép LLM trả về Structured Output theo format Pydantic model"""
        cache_key = self._get_cache_key(prompt, response_model.__name__)
        cache_path = os.path.join(self.cache_dir, f"{cache_key}.json")

        # 1. Kiểm tra Cache trước
        if settings.ENABLE_LLM_CACHE and os.path.exists(cache_path):
            with open(cache_path, "r", encoding="utf-8") as f:
                cached_data = json.load(f)
                return response_model.model_validate(cached_data)

        # 2. Xây dựng System Prompt với JSON Schema
        schema_json = json.dumps(response_model.model_json_schema(), indent=2)
        system_instruction = (
            "You are a macroeconomic intelligence analyst specialized in microeconomic translation. "
            "You MUST output valid JSON matching the following schema exactly. Do NOT wrap in markdown ticks:\n"
            f"{schema_json}"
        )

        # 3. Route request
        provider = getattr(settings, "LLM_PROVIDER", self.provider)
        if provider == "local_ollama":
            raw_json = await self._call_ollama(system_instruction, prompt)
        else:
            raw_json = await self._call_cloud_api(system_instruction, prompt)

        # 4. Parse & Validate
        cleaned = raw_json.strip()
        if cleaned.startswith("```"):
            import re
            cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
            cleaned = re.sub(r"\s*```$", "", cleaned)
        try:
            parsed_result = response_model.model_validate_json(cleaned)
        except Exception:
            import re
            m = re.search(r"\{.*\}", cleaned, re.DOTALL)
            if m:
                parsed_result = response_model.model_validate_json(m.group(0))
            else:
                raise

        # 5. Lưu Cache
        if settings.ENABLE_LLM_CACHE:
            with open(cache_path, "w", encoding="utf-8") as f:
                f.write(parsed_result.model_dump_json(indent=2))

        return parsed_result

    async def _call_ollama(self, system: str, user_content: str) -> str:
        """Gọi Ollama local endpoint trên Linux Mint"""
        url = f"{settings.LOCAL_OLLAMA_URL}/api/chat"
        payload = {
            "model": settings.LOCAL_MODEL_NAME,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user_content}
            ],
            "stream": False,
            "format": "json"  # Ép Ollama kích hoạt chế độ Constrained JSON Decoding
        }
        async with httpx.AsyncClient(timeout=120.0) as client:
            try:
                res = await client.post(url, json=payload)
                res.raise_for_status()
                data = res.json()
                return data["message"]["content"]
            except httpx.ConnectError:
                raise RuntimeError(
                    f"WTF bro! Ollama chưa chạy ở {settings.LOCAL_OLLAMA_URL}. "
                    "Gõ 'ollama serve' vào Terminal Linux Mint đi!"
                )

    async def _call_cloud_api(self, system: str, user_content: str) -> str:
        """Gọi OpenAI-compatible API từ Unified API Distributor hoặc Cloud endpoint"""
        if not settings.CLOUD_API_KEY.strip():
            raise RuntimeError(
                "LLM_PROVIDER=openai_compatible nhưng CLOUD_API_KEY đang trống. "
                "Cấu hình Unified API Distributor hoặc chuyển về local_ollama."
            )
        base = settings.CLOUD_API_BASE_URL.rstrip('/')
        url = base if base.endswith('/chat/completions') else f"{base}/chat/completions"
        headers = {
            "Authorization": f"Bearer {settings.CLOUD_API_KEY}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": settings.CLOUD_MODEL_NAME,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user_content}
            ],
            "response_format": {"type": "json_object"}
        }
        async with httpx.AsyncClient(timeout=90.0) as client:
            try:
                res = await client.post(url, headers=headers, json=payload)
                res.raise_for_status()
            except httpx.HTTPStatusError as exc:
                if "response_format" in exc.response.text.lower():
                    payload_fallback = dict(payload)
                    payload_fallback.pop("response_format", None)
                    res = await client.post(url, headers=headers, json=payload_fallback)
                    res.raise_for_status()
                else:
                    raise
            data = res.json()
            return data["choices"][0]["message"]["content"]

llm_router = LLMRoutingEngine()