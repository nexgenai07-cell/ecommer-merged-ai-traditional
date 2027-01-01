"""Small HTTP client for the existing Django REST Framework API.

Configure ECOMMERCE_API_BASE_URL to the URL ending in /api/v1.
Admin endpoints require ECOMMERCE_API_TOKEN with the same auth scheme as
configured by the project (Bearer by default; configurable via env).
"""
from __future__ import annotations
import mimetypes
import os
from pathlib import Path
from typing import Any, Mapping
import json
from contextvars import ContextVar
import requests
from http.cookiejar import DefaultCookiePolicy
from requests.adapters import HTTPAdapter

# Ek hi Session: connection (TCP+TLS) dobara istemal hota hai, har tool call par naya handshake (~200-500ms) nahi.
# Cookies band: identity sirf Authorization / X-Cart-Session header se chalti hai, server ki koi cookie yaad nahi rakhni.
_session = requests.Session()
_session.cookies.set_policy(DefaultCookiePolicy(allowed_domains=[]))
_adapter = HTTPAdapter(pool_connections=4, pool_maxsize=16)
_session.mount("https://", _adapter)
_session.mount("http://", _adapter)

# MCP server process ko bridge (chat/services/mcp_bridge.py) saari settings env se deta hai. Us surat me .env dhoondna
# nahi chahiye (warna Django project ke baqi secrets bhi is process me aa sakte hain). Sirf alag se chalane par .env parho.
if "ECOMMERCE_API_BASE_URL" not in os.environ:
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except ImportError:
        pass

# In-process (python_tools fallback) ke liye: admin session ke dauran chat backend yahan temporary admin token rakhta hai.
# MCP server process me ye hamesha None rehta hai (token env se aata hai: ECOMMERCE_API_TOKEN).
token_override: ContextVar = ContextVar("ecommerce_token_override", default=None)


class DRFAPIError(RuntimeError):
    """Raised when the DRF server returns an HTTP error."""
    def __init__(self, status_code: int, payload: Any):
        self.status_code = status_code
        self.payload = payload
        super().__init__(f"DRF API returned HTTP {status_code}: {payload}")


class DRFClient:
    def __init__(self, base_url: str | None = None, token: str | None = None,
                 auth_scheme: str | None = None, timeout: float | None = None):
        self.base_url = (base_url or os.getenv(
            "ECOMMERCE_API_BASE_URL", "http://127.0.0.1:8000/api/v1"
        )).rstrip("/")
        self.token = token if token is not None else os.getenv("ECOMMERCE_API_TOKEN", "")
        self.auth_scheme = auth_scheme or os.getenv("ECOMMERCE_API_AUTH_SCHEME", "Bearer")
        self.timeout = timeout or float(os.getenv("ECOMMERCE_API_TIMEOUT", "30"))

    def request(self, method: str, path: str, *, params: Mapping[str, Any] | None = None,
                json: Any = None, files: dict | None = None, data: Any = None,
                require_auth: bool = False,
                headers: Mapping[str, str] | None = None) -> Any:
        # All paths used by this package are fixed relative endpoint paths.
        url = f"{self.base_url}/{path.lstrip('/')}"
        request_headers = {"Accept": "application/json"}
        token = token_override.get() or self.token
        if token:
            request_headers["Authorization"] = f"{self.auth_scheme} {token}".strip()
        # Extra per-call headers (e.g. X-Cart-Session for guest cart/wishlist).
        if headers:
            request_headers.update(headers)
        if require_auth and not token:
            raise RuntimeError(
                "This endpoint requires admin authentication. Set ECOMMERCE_API_TOKEN."
            )
        response = _session.request(
            method=method.upper(), url=url, params=params, json=json, data=data,
            files=files, headers=request_headers, timeout=self.timeout,
        )
        try:
            payload = response.json()
        except ValueError:
            payload = response.text
        if not response.ok:
            raise DRFAPIError(response.status_code, payload)
        return {"status_code": response.status_code, "data": payload}

    @staticmethod
    def form_values(values: Mapping[str, Any]) -> dict[str, str]:
        """Convert simple serializer values to multipart form fields."""
        result: dict[str, str] = {}
        for key, value in values.items():
            if value is None:
                continue
            if isinstance(value, (dict, list)):
                result[key] = json.dumps(value)
            elif isinstance(value, bool):
                result[key] = "true" if value else "false"
            else:
                result[key] = str(value)
        return result

    def upload_file(self, method: str, path: str, file_path: str, *,
                    field_name: str = "image", data: dict | None = None,
                    require_auth: bool = True) -> Any:
        file = Path(file_path)
        if not file.is_file():
            raise FileNotFoundError(f"Image file does not exist: {file_path}")
        # File ke saath Content-Type bhi bhejna zaroori hai: bina iske backend ka content_type check
        # (jaise QR payment screenshot: "File must be an image") fail ho jata hai.
        mime = {".webp": "image/webp"}.get(file.suffix.lower()) or mimetypes.guess_type(file.name)[0] or "application/octet-stream"
        with file.open("rb") as stream:
            return self.request(
                method, path,
                files={field_name: (file.name, stream, mime)},
                data=self.form_values(data or {}), require_auth=require_auth,
            )


client = DRFClient()