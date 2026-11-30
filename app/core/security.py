import hmac

from fastapi import HTTPException, Security, status
from fastapi.security import APIKeyHeader
from app.core.config import settings

api_key_header = APIKeyHeader(name="X-Admin-Passcode", auto_error=False)


def _passcode_matches(candidate: str) -> bool:
    configured = settings.ADMIN_PASSCODE or ""
    # Fail closed when no passcode is configured: an empty setting must never
    # turn into an empty-password login.
    if not configured.strip() or not candidate:
        return False
    return hmac.compare_digest(candidate, configured)


async def verify_admin(passcode: str = Security(api_key_header)):
    """Reject every admin request without a valid X-Admin-Passcode header."""
    if not _passcode_matches(passcode or ""):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Khóa quản trị không hợp lệ hoặc chưa được cấu hình.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return True