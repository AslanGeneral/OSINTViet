"""Admin Portal API for article publishing, system telemetry, API testing, live frontend customization, and Unified API Distributor connection."""

import hashlib
import ipaddress
import json
import logging
import os
import socket
import tempfile
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlmodel import select

from app.core.config import settings
from app.core.database import async_session_factory
from app.core.security import verify_admin
from app.models.article import Article
from app.models.cache_log import CachePurgeAuditRow
from app.models.workflow_run import WorkflowRun
from app.scrapers.scraper_worker import scraper_orchestrator
from app.services.embedding_engine import embedding_engine
from app.services.llm_engine import apply_unified_api_config

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/admin", tags=["Admin Portal & System Control"])

CONFIG_FILE_PATH = os.path.join(os.path.dirname(__file__), "../../../config/site_config.json")
UNIFIED_API_CONFIG_PATH = os.path.join(os.path.dirname(__file__), "../../../config/unified_api_config.json")


def _validate_public_base_url(base_url: str) -> str:
    """Reject non-HTTP(S) and non-public distributor URLs (SSRF guard).

    Literal IPs and every address returned by DNS must be globally routable.
    This blocks localhost, RFC1918, link-local, metadata and other reserved
    targets before an admin-authenticated request can reach them.
    """
    url = (base_url or "").strip()
    if not url:
        raise HTTPException(status_code=400, detail="Base URL không được để trống.")
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"}:
        raise HTTPException(status_code=400, detail="Base URL chỉ chấp nhận http hoặc https.")
    if not parsed.hostname:
        raise HTTPException(status_code=400, detail="Base URL không có hostname hợp lệ.")
    if parsed.username or parsed.password:
        raise HTTPException(status_code=400, detail="Base URL không được chứa thông tin đăng nhập.")
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Base URL có cổng không hợp lệ.") from exc

    try:
        infos = socket.getaddrinfo(
            parsed.hostname, port, type=socket.SOCK_STREAM
        )
    except socket.gaierror as exc:
        raise HTTPException(
            status_code=400,
            detail=f"Không phân giải được hostname {parsed.hostname!r}.",
        ) from exc

    addresses = {info[4][0] for info in infos if info and info[4]}
    if not addresses:
        raise HTTPException(status_code=400, detail="Base URL không phân giải được địa chỉ IP.")
    for address in addresses:
        try:
            ip = ipaddress.ip_address(address)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Base URL phân giải ra IP không hợp lệ.") from exc
        if not ip.is_global:
            raise HTTPException(
                status_code=400,
                detail=(
                    "Base URL trỏ tới địa chỉ nội bộ/không công khai "
                    f"({address}). Chỉ cho phép endpoint công khai."
                ),
            )
    return url


def _read_site_config() -> Dict[str, Any]:
    if os.path.exists(CONFIG_FILE_PATH):
        try:
            with open(CONFIG_FILE_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Cannot read site config at %s: %s", CONFIG_FILE_PATH, exc)
    return {
        "site_title": "OSINT Monitor",
        "project_name": "OSINT Monitor",
        "tagline": "Open-Source Quantitative Intelligence Platform",
        "project_description": "Là công cụ định lượng nguồn mở, cung cấp giải pháp thân thiện và dễ hiểu cho người dùng cá nhân, với sự hỗ trợ của Trí tuệ Nhân tạo",
        "project_description_en": "An open-source quantitative tool providing user-friendly, accessible solutions for individual households, powered by Artificial Intelligence",
        "announcement": "Bản tin Vĩ mô: Theo dõi sát sao biến động lạm phát, giá nhiên liệu và tác động truyền dẫn đến ngân sách hộ gia đình năm 2026.",
        "auto_fetch_interval_hours": 6,
        "enable_live_scraper": True,
        "enable_dual_mode": True,
        "enable_dark_mode": True,
        "show_ticker": True,
    }


def _write_site_config(cfg: Dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(CONFIG_FILE_PATH)), exist_ok=True)
    with open(CONFIG_FILE_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def _read_unified_api_config() -> Dict[str, Any]:
    if os.path.exists(UNIFIED_API_CONFIG_PATH):
        try:
            with open(UNIFIED_API_CONFIG_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except (OSError, json.JSONDecodeError) as exc:
            # Fail closed: a corrupt config is reported as disabled instead of
            # crashing every admin read. The caller never receives a raw key.
            logger.warning(
                "Cannot read unified API config at %s: %s",
                UNIFIED_API_CONFIG_PATH,
                exc,
            )
    return {
        "enabled": False,
        "provider_name": "OpenRouter",
        "api_key": "",
        "base_url": settings.CLOUD_API_BASE_URL or "https://openrouter.ai/api/v1",
        "model_name": settings.CLOUD_MODEL_NAME or "google/gemini-2.0-flash-exp:free",
    }


def _write_unified_api_config(cfg: Dict[str, Any]) -> None:
    """Write the config atomically with owner-only permissions when possible."""
    target = os.path.abspath(UNIFIED_API_CONFIG_PATH)
    directory = os.path.dirname(target)
    os.makedirs(directory, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".unified_api_", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        try:
            os.chmod(tmp_path, 0o600)
        except OSError:
            pass
        os.replace(tmp_path, target)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


# =====================================================================
# 0. Xác thực Admin
# =====================================================================
@router.post("/verify", dependencies=[Depends(verify_admin)])
async def verify_admin_passcode():
    """Xác thực passcode Admin. Frontend gọi endpoint này trước khi mở portal."""
    return {"authenticated": True, "message": "Xác thực quản trị thành công."}


# =====================================================================
# 1. Quản lý nội dung Frontend (IV.3)
# =====================================================================
@router.get("/site-config")
async def get_site_config():
    """Lấy cấu hình hiển thị nội dung và cờ tính năng frontend.

    Endpoint này công khai vì mọi trang cần đọc nội dung hiển thị.  Ghi cấu
    hình thì bắt buộc passcode.
    """
    return _read_site_config()


class SiteConfigPayload(BaseModel):
    site_title: Optional[str] = None
    project_name: Optional[str] = None
    tagline: Optional[str] = None
    project_description: Optional[str] = None
    project_description_en: Optional[str] = None
    announcement: Optional[str] = None
    announcement_en: Optional[str] = None
    auto_fetch_interval_hours: Optional[int] = None
    enable_live_scraper: Optional[bool] = None
    enable_dual_mode: Optional[bool] = None
    enable_dark_mode: Optional[bool] = None
    show_ticker: Optional[bool] = None
    custom_notice: Optional[str] = None


@router.post("/site-config", dependencies=[Depends(verify_admin)])
async def update_site_config(payload: SiteConfigPayload):
    """Cập nhật các chuỗi text hiển thị và bật/tắt tính năng trên frontend."""
    current = _read_site_config()
    data = payload.model_dump(exclude_unset=True)
    current.update(data)
    _write_site_config(current)
    return {"message": "Cấu hình frontend đã được lưu thành công!", "config": current}


# =====================================================================
# 2. Unified API Distributor Config & Test
# =====================================================================
class UnifiedApiPayload(BaseModel):
    enabled: bool = False
    provider_name: str = "OpenRouter"
    api_key: Optional[str] = Field(
        None,
        description=(
            "API Key từ Unified Distributor. Bỏ trống khi cập nhật để giữ khóa "
            "đã lưu; gửi chuỗi rỗng cũng được hiểu là giữ nguyên."
        ),
    )
    base_url: str = Field("https://openrouter.ai/api/v1", description="Base URL của distributor")
    model_name: str = Field("google/gemini-2.0-flash-exp:free", description="Mã mô hình AI")


@router.get("/unified-api", dependencies=[Depends(verify_admin)])
async def get_unified_api_config():
    """Lấy thông tin cấu hình Unified API Distributor hiện tại."""
    cfg = _read_unified_api_config()
    key = cfg.get("api_key", "")
    masked_key = ""
    if key:
        masked_key = f"{key[:6]}••••••••{key[-4:]}" if len(key) > 10 else "••••••••"
    return {
        "enabled": cfg.get("enabled", False),
        "provider_name": cfg.get("provider_name", "OpenRouter"),
        "base_url": cfg.get("base_url", "https://openrouter.ai/api/v1"),
        "model_name": cfg.get("model_name", "google/gemini-2.0-flash-exp:free"),
        "is_configured": bool(key),
        "masked_key": masked_key,
        "current_llm_provider": settings.LLM_PROVIDER,
    }


@router.post("/unified-api", dependencies=[Depends(verify_admin)])
async def update_unified_api_config(payload: UnifiedApiPayload):
    """Lưu cấu hình và áp dụng (hoặc gỡ) distributor một cách tường minh."""
    base_url = _validate_public_base_url(payload.base_url)
    model_name = payload.model_name.strip()
    provider_name = payload.provider_name.strip() or "OpenRouter"
    if not model_name:
        raise HTTPException(status_code=400, detail="Tên mô hình không được để trống.")

    current = _read_unified_api_config()
    submitted_key = (payload.api_key or "").strip()
    effective_key = submitted_key or str(current.get("api_key") or "").strip()
    if payload.enabled and not effective_key:
        raise HTTPException(
            status_code=400,
            detail="Không thể bật distributor khi chưa có API key.",
        )

    cfg_data = {
        "enabled": bool(payload.enabled),
        "provider_name": provider_name,
        # An empty submission preserves the stored key; it is never echoed back.
        "api_key": effective_key,
        "base_url": base_url,
        "model_name": model_name,
    }
    _write_unified_api_config(cfg_data)

    try:
        applied = apply_unified_api_config(UNIFIED_API_CONFIG_PATH)
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    if applied:
        message = (
            f"Đã lưu và kích hoạt Unified API Distributor ({provider_name}) thành công!"
        )
    else:
        message = (
            "Đã lưu cấu hình. Unified API Distributor đang tắt; hệ thống trở về "
            "LLM provider mặc định."
        )

    return {
        "message": message,
        "provider": settings.LLM_PROVIDER,
        "model": settings.CLOUD_MODEL_NAME,
        "base_url": settings.CLOUD_API_BASE_URL,
        "enabled": applied,
    }


class UnifiedApiTestPayload(BaseModel):
    api_key: Optional[str] = None
    base_url: Optional[str] = None
    model_name: Optional[str] = None


@router.post("/unified-api/test", dependencies=[Depends(verify_admin)])
async def test_unified_api_distributor(payload: Optional[UnifiedApiTestPayload] = None):
    """Kiểm tra kết nối trực tiếp đến Unified API Distributor bằng cách gửi prompt ngắn."""
    cfg = _read_unified_api_config()
    api_key = (
        (payload.api_key.strip() if payload and payload.api_key else "")
        or str(cfg.get("api_key") or "").strip()
        or settings.CLOUD_API_KEY.strip()
    )
    base_url = (
        (payload.base_url.strip() if payload and payload.base_url else "")
        or str(cfg.get("base_url") or "").strip()
        or settings.CLOUD_API_BASE_URL.strip()
        or "https://openrouter.ai/api/v1"
    )
    model_name = (
        (payload.model_name.strip() if payload and payload.model_name else "")
        or str(cfg.get("model_name") or "").strip()
        or settings.CLOUD_MODEL_NAME.strip()
        or "google/gemini-2.0-flash-exp:free"
    )

    if not api_key:
        raise HTTPException(status_code=400, detail="Chưa có API key để kiểm tra kết nối!")
    base_url = _validate_public_base_url(base_url)

    clean_base = base_url.rstrip("/")
    url = clean_base if clean_base.endswith("/chat/completions") else f"{clean_base}/chat/completions"

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    req_body = {
        "model": model_name,
        "messages": [
            {"role": "user", "content": "Respond with 'API_CONNECTED_SUCCESSFULLY' and say hello."}
        ],
        "max_tokens": 50,
    }

    start_time = time.time()
    async with httpx.AsyncClient(timeout=30.0) as client:
        try:
            res = await client.post(url, headers=headers, json=req_body)
            res.raise_for_status()
            data = res.json()
            reply = data["choices"][0]["message"]["content"]
            latency_ms = round((time.time() - start_time) * 1000, 2)
            return {
                "status": "success",
                "latency_ms": latency_ms,
                "message": f"Kết nối Unified API Distributor thành công!",
                "reply": reply.strip(),
                "model": model_name,
                "endpoint": url,
            }
        except httpx.HTTPStatusError as e:
            return {
                "status": "error",
                "error": f"HTTP {e.response.status_code}: {e.response.text[:300]}",
                "endpoint": url,
            }
        except Exception as e:
            return {
                "status": "error",
                "error": f"Lỗi kết nối: {str(e)}",
                "endpoint": url,
            }


# =====================================================================
# 3. Đăng tải bài viết mới & Quản lý bài viết (IV.1)
# =====================================================================
class CreateArticleRequest(BaseModel):
    title: str = Field(..., min_length=5)
    chapeau: str = Field(..., min_length=10)
    content: str = Field(..., min_length=30)
    thumbnail: Optional[str] = None
    source: str = "Ban Biên Tập OSINT"
    url: Optional[str] = ""
    domain_tag: str = "macro_econ"


@router.post("/articles", dependencies=[Depends(verify_admin)])
async def create_new_article(req: CreateArticleRequest):
    """Đăng tải bài viết phân tích vĩ mô mới vào cơ sở dữ liệu."""
    article_id = hashlib.sha256(f"{req.title}-{time.time()}".encode()).hexdigest()
    payload = {
        "article_id": article_id,
        "title": req.title,
        "chapeau": req.chapeau,
        "thumbnail": req.thumbnail,
        "source": req.source,
        "url": req.url,
        "created_by": "admin",
    }

    new_article = Article(
        id=article_id,
        title=req.title,
        source=req.source,
        url=req.url or "",
        raw_content=req.content,
        cleaned_content=req.content,
        relevance_score=0.95,
        domain_tag=req.domain_tag,
        payload_json=json.dumps(payload, ensure_ascii=False),
        ingested_at=datetime.now(timezone.utc),
    )

    async with async_session_factory() as session:
        session.add(new_article)
        await session.commit()

    vector_indexed = False
    try:
        index_text = f"{req.title}. {req.chapeau}\n\n{req.content}"
        vector_indexed = bool(
            await embedding_engine.index_article(
                article_id=article_id,
                text=index_text,
                metadata={
                    "article_id": article_id,
                    "title": req.title[:500],
                    "source": req.source[:200],
                    "link": (req.url or "")[:1000],
                    "domain_tag": req.domain_tag[:120],
                    "score": 0.95,
                },
                persist_to_db=False,
            )
        )
    except Exception as exc:
        logger.warning("Cannot index article %s into ChromaDB: %s", article_id, exc)

    return {
        "message": "Bài viết đã được đăng tải thành công!",
        "article_id": article_id,
        "title": req.title,
        "vector_indexed": vector_indexed,
    }


@router.delete("/articles", dependencies=[Depends(verify_admin)])
async def purge_articles(article_id: Optional[str] = Query(None, description="ID bài viết cần xóa, bỏ trống để xóa toàn bộ")):
    """Xóa bài viết hoặc xóa toàn bộ bài viết mẫu để trả về trạng thái trống (null)."""
    async with async_session_factory() as session:
        if article_id:
            article = await session.get(Article, article_id)
            if not article:
                raise HTTPException(status_code=404, detail="Không tìm thấy bài viết")
            await session.delete(article)
            await session.commit()
            embedding_engine.delete_articles([article_id])
            return {"message": f"Đã xóa bài viết {article_id}", "deleted_count": 1}
        else:
            res = await session.execute(select(Article))
            all_rows = list(res.scalars().all())
            deleted_ids = [row.id for row in all_rows]
            for row in all_rows:
                await session.delete(row)
            await session.commit()
            embedding_engine.delete_articles(deleted_ids if deleted_ids else None)
            return {"message": "Đã xóa toàn bộ bài viết mẫu. Hệ thống hiện ở trạng thái trống (null).", "deleted_count": len(all_rows)}


# =====================================================================
# 4. Quản lý token, kiểm tra hệ thống và tần suất cào tự động (IV.2)
# =====================================================================
@router.get("/system-stats", dependencies=[Depends(verify_admin)])
async def get_system_stats():
    """Lấy số liệu tổng quan hệ thống, trạng thái token và cơ sở dữ liệu."""
    async with async_session_factory() as session:
        articles_count = int(
            (await session.execute(select(func.count()).select_from(Article))).scalar_one()
        )
        runs_count = int(
            (
                await session.execute(
                    select(func.count()).select_from(WorkflowRun)
                )
            ).scalar_one()
        )
        audits_count = int(
            (
                await session.execute(
                    select(func.count()).select_from(CachePurgeAuditRow)
                )
            ).scalar_one()
        )

    def mask_key(k: str) -> str:
        if not k:
            return "Chưa cấu hình"
        if len(k) <= 8:
            return "••••••••"
        return f"{k[:4]}••••••••{k[-4:]}"

    unified_cfg = _read_unified_api_config()

    return {
        "database": {
            "articles_count": articles_count,
            "workflow_runs_count": runs_count,
            "cache_audits_count": audits_count,
            "status": "connected",
        },
        "tokens": {
            "unified_api": mask_key(unified_cfg.get("api_key", "")),
            "unified_enabled": unified_cfg.get("enabled", False),
            "unified_provider": unified_cfg.get("provider_name", "OpenRouter"),
            "gemini": mask_key(settings.GEMINI_API_KEYS),
            "cloud_openai": mask_key(settings.CLOUD_API_KEY),
            "cohere": mask_key(settings.COHERE_API_KEY),
            "admin_passcode": "••••••••",
        },
        "llm_engine": {
            "provider": settings.LLM_PROVIDER,
            "local_ollama_url": settings.LOCAL_OLLAMA_URL,
            "local_model": settings.LOCAL_MODEL_NAME,
            "cloud_model": settings.CLOUD_MODEL_NAME,
            "cloud_base_url": settings.CLOUD_API_BASE_URL,
        },
        "embedding": embedding_engine.provider_status(),
        "site_config": _read_site_config(),
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


class ApiTestRequest(BaseModel):
    target: str = Field(..., description="Mục tiêu test: 'database', 'embedding', 'llm', 'scraper'")


@router.post("/test-api", dependencies=[Depends(verify_admin)])
async def run_api_test(req: ApiTestRequest):
    """Kiểm tra hoạt động và đo độ trễ (latency) của các API backend."""
    target = req.target.lower().strip()
    start_time = time.time()

    if target == "database":
        try:
            async with async_session_factory() as session:
                res = await session.execute(select(Article).limit(1))
                _ = res.scalars().first()
            latency_ms = round((time.time() - start_time) * 1000, 2)
            return {"status": "success", "target": "database", "latency_ms": latency_ms, "message": "SQLite async session kết nối hoàn hảo."}
        except Exception as e:
            return {"status": "error", "target": "database", "error": str(e)}

    elif target == "embedding":
        try:
            vectors = await embedding_engine.get_embeddings_batch(
                ["embedding health probe"], input_type="search_query"
            )
            if not vectors or vectors[0] is None:
                raise RuntimeError("Embedding provider trả về vector rỗng.")
            latency_ms = round((time.time() - start_time) * 1000, 2)
            return {
                "status": "success",
                "target": "embedding",
                "latency_ms": latency_ms,
                "dimension": int(len(vectors[0])),
                "details": embedding_engine.provider_status(),
            }
        except Exception as e:
            return {"status": "error", "target": "embedding", "error": str(e)}

    elif target == "llm":
        try:
            provider = settings.LLM_PROVIDER
            if provider == "local_ollama":
                url = f"{settings.LOCAL_OLLAMA_URL.rstrip('/')}/api/tags"
                async with httpx.AsyncClient(timeout=15.0) as client:
                    res = await client.get(url)
                    res.raise_for_status()
                    models = [
                        str(item.get("name") or "")
                        for item in (res.json().get("models") or [])
                    ]
                model = settings.LOCAL_MODEL_NAME
                configured_url = settings.LOCAL_OLLAMA_URL
            else:
                base = settings.CLOUD_API_BASE_URL.rstrip("/")
                url = base if base.endswith("/models") else f"{base}/models"
                if not settings.CLOUD_API_KEY.strip():
                    raise RuntimeError(
                        "CLOUD_API_KEY đang trống nhưng LLM_PROVIDER=openai_compatible."
                    )
                async with httpx.AsyncClient(timeout=15.0) as client:
                    res = await client.get(
                        url,
                        headers={
                            "Authorization": f"Bearer {settings.CLOUD_API_KEY}"
                        },
                    )
                    res.raise_for_status()
                    payload = res.json()
                models = [
                    str(item.get("id") or "")
                    for item in (payload.get("data") or [])
                ]
                model = settings.CLOUD_MODEL_NAME
                configured_url = settings.CLOUD_API_BASE_URL

            latency_ms = round((time.time() - start_time) * 1000, 2)
            model_present = model in models
            return {
                "status": "success" if model_present else "error",
                "target": "llm",
                "latency_ms": latency_ms,
                "provider": provider,
                "configured_url": configured_url,
                "model": model,
                "model_present": model_present,
                "available_models": models[:20],
                **(
                    {}
                    if model_present
                    else {"error": f"Mô hình {model!r} không có trong danh sách khả dụng."}
                ),
            }
        except Exception as e:
            return {"status": "error", "target": "llm", "error": str(e)}

    elif target == "scraper":
        playwright = None
        browser = None
        try:
            from playwright.async_api import async_playwright

            playwright = await async_playwright().start()
            browser = await playwright.chromium.launch(
                headless=True,
                args=["--no-sandbox", "--disable-dev-shm-usage"],
            )
            version = browser.version
            latency_ms = round((time.time() - start_time) * 1000, 2)
            return {
                "status": "success",
                "target": "scraper",
                "latency_ms": latency_ms,
                "browser_version": version,
                "message": "Playwright Chromium headless đã khởi chạy thành công.",
            }
        except Exception as e:
            return {"status": "error", "target": "scraper", "error": str(e)}
        finally:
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

    raise HTTPException(status_code=400, detail=f"Mục tiêu test không hợp lệ: {req.target}")


@router.get("/error-logs", dependencies=[Depends(verify_admin)])
async def get_error_and_audit_logs():
    """Xem danh sách các bản ghi audit và trạng thái cách ly."""
    async with async_session_factory() as session:
        statement = (
            select(CachePurgeAuditRow)
            .order_by(CachePurgeAuditRow.requested_at.desc())
            .limit(20)
        )
        result = await session.execute(statement)
        audits = list(result.scalars().all())

    return {
        "recent_purges": [
            {
                "audit_id": a.audit_id,
                "run_id": a.run_id,
                "dry_run": a.dry_run,
                "entries_verified": a.entries_verified,
                "entries_removed": a.entries_removed,
                "outcome": a.outcome,
                "requested_at": a.requested_at.isoformat() if a.requested_at else "",
                "completed_at": a.completed_at.isoformat() if a.completed_at else "",
                "error_redacted": a.error_redacted,
            }
            for a in audits
        ],
        "system_status": "ok",
    }


# =====================================================================
# 5. Trigger Scraper (Giữ nguyên tương thích)
# =====================================================================
@router.post("/trigger-scraper", dependencies=[Depends(verify_admin)])
async def trigger_manual_crawl(background_tasks: BackgroundTasks):
    """Kích hoạt bot Playwright cào dữ liệu chạy ngầm trong BackgroundTasks"""
    background_tasks.add_task(scraper_orchestrator.run_daily_pipeline)
    return {"message": "Đã ra lệnh cho bot Chromium Playwright khởi chạy ngầm!"}
