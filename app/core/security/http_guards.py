"""Pure HTTP security guards: same-origin checks, private response headers, cookies."""

from __future__ import annotations

from urllib.parse import urlsplit

from fastapi import Request, Response


def same_origin(request: Request) -> bool:
    """Return True if Origin/Referer matches Host and Sec-Fetch-Site is not cross-site."""
    if (request.headers.get("sec-fetch-site") or "").strip().lower() == "cross-site":
        return False
    host = (request.headers.get("host") or request.url.netloc or "").strip().lower()
    if not host:
        return False
    origin = (request.headers.get("origin") or "").strip()
    if origin:
        if origin.lower() == "null":
            return False
        parsed = urlsplit(origin)
        return parsed.netloc.lower() == host
    referer = (request.headers.get("referer") or "").strip()
    if referer:
        parsed = urlsplit(referer)
        return parsed.netloc.lower() == host
    return True


def private_response(response: Response, *, cache_control: str = "no-store") -> Response:
    """Mark a response non-cacheable and prevent MIME sniffing."""
    response.headers["Cache-Control"] = cache_control
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    return response


def set_session_cookie(
    response: Response,
    cookie_name: str,
    token: str,
    *,
    secure: bool = False,
    max_age: int | None = None,
) -> Response:
    """Set the deployment-scoped HttpOnly SameSite=Strict session cookie."""
    response.set_cookie(
        cookie_name,
        token,
        max_age=max_age,
        httponly=True,
        samesite="strict",
        path="/",
        secure=secure,
    )
    return response


def clear_session_cookie(response: Response, cookie_name: str) -> Response:
    """Clear the deployment-scoped session cookie."""
    return set_session_cookie(response, cookie_name, "", max_age=0)
