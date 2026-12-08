"""Chrome TLS + HTTP/2 fingerprint session adapter for auth-gated extractors."""

from __future__ import annotations

import copy
from http import HTTPStatus
from typing import Any
from urllib.parse import urlsplit

import requests
from requests.cookies import RequestsCookieJar
from requests.structures import CaseInsensitiveDict

from ..core.logging import get_logger

logger = get_logger("providers.chrome_session")

CHROME_IMPERSONATE_TARGET = "chrome136"
WINDOWS_CHROME_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36"
)
WINDOWS_SEC_CH_UA = '"Chromium";v="136", "Google Chrome";v="136", "Not.A/Brand";v="99"'

_DOCUMENT_ACCEPT = (
    "text/html,application/xhtml+xml,application/xml;q=0.9,"
    "image/avif,image/webp,image/apng,*/*;q=0.8"
)
_STRIPPED_INIT_HEADERS = {
    "user-agent",
    "accept",
    "accept-encoding",
    "sec-ch-ua",
    "sec-ch-ua-mobile",
    "sec-ch-ua-platform",
    "sec-fetch-dest",
    "sec-fetch-mode",
    "sec-fetch-site",
    "sec-fetch-user",
    "upgrade-insecure-requests",
}


def _import_curl_cffi() -> Any | None:
    try:
        from curl_cffi import requests as cf_requests  # type: ignore[import-untyped]

        return cf_requests
    except Exception:
        return None


def _is_xhr_or_api_request(method: str, url: str, headers: CaseInsensitiveDict[str]) -> bool:
    if method.upper() == "POST":
        return True
    lowered_url = url.lower()
    if "/api/graphql" in lowered_url or "/api/" in lowered_url:
        return True
    if str(headers.get("Sec-Fetch-Mode", "")).strip().lower() == "cors":
        return True
    if headers.get("X-Requested-With"):
        return True
    return False


def _same_origin(url_a: str, url_b: str) -> bool:
    try:
        pa = urlsplit(url_a)
        pb = urlsplit(url_b)
        return (
            bool(pa.scheme and pb.scheme)
            and pa.scheme.lower() == pb.scheme.lower()
            and pa.netloc.lower() == pb.netloc.lower()
        )
    except Exception:
        return False


class ChromeImpersonatedSession:
    """Drop-in ``requests.Session`` adapter backed by curl_cffi BoringSSL Chrome TLS."""

    def __init__(self, cf_requests: Any) -> None:
        self._cf_requests = cf_requests
        self._session = cf_requests.Session(impersonate=CHROME_IMPERSONATE_TARGET)
        # gallery-dl extractors (notably twitter) invoke RequestsCookieJar APIs
        # such as cookies.get("ct0", domain=...), .set(...), and del cookies[...].
        # curl_cffi's default jar is a raw http.cookiejar.CookieJar lacking those.
        self._session.cookies.jar = RequestsCookieJar()
        self.headers: CaseInsensitiveDict[str] = CaseInsensitiveDict(
            {
                "User-Agent": WINDOWS_CHROME_UA,
                "sec-ch-ua": WINDOWS_SEC_CH_UA,
                "sec-ch-ua-mobile": "?0",
                "sec-ch-ua-platform": '"Windows"',
                "Accept-Language": "en-US,en;q=0.9",
                "Accept-Encoding": "gzip, deflate, br, zstd",
            }
        )

    @property
    def cookies(self) -> RequestsCookieJar:
        return self._session.cookies.jar

    def close(self) -> None:
        try:
            self._session.close()
        except Exception:
            pass

    def _build_request_headers(
        self,
        method: str,
        url: str,
        call_headers: dict[str, Any] | None,
    ) -> dict[str, str]:
        merged: CaseInsensitiveDict[str] = CaseInsensitiveDict(self.headers)
        if call_headers:
            for key, val in call_headers.items():
                if val is not None:
                    merged[str(key)] = str(val)

        # Always pin consistent Windows Chrome 136 headers so curl_cffi's macOS
        # preset defaults never mix with Windows session cookies.
        merged["User-Agent"] = WINDOWS_CHROME_UA
        merged["sec-ch-ua"] = WINDOWS_SEC_CH_UA
        merged["sec-ch-ua-mobile"] = "?0"
        merged["sec-ch-ua-platform"] = '"Windows"'
        merged.setdefault("Accept-Language", "en-US,en;q=0.9")
        merged["Accept-Encoding"] = "gzip, deflate, br, zstd"

        explicit_keys = {str(k).lower() for k in (call_headers or {})}

        if _is_xhr_or_api_request(method, url, merged):
            merged["Sec-Fetch-Dest"] = "empty"
            merged["Sec-Fetch-Mode"] = "cors"
            if "sec-fetch-site" not in explicit_keys:
                referer = str(merged.get("Referer") or "")
                merged["Sec-Fetch-Site"] = (
                    "same-origin"
                    if (not referer or _same_origin(referer, url))
                    else "same-site"
                )
            merged.pop("Upgrade-Insecure-Requests", None)
            merged.pop("Sec-Fetch-User", None)
            if "accept" not in explicit_keys:
                merged["Accept"] = "*/*"
        else:
            merged["Sec-Fetch-Dest"] = "document"
            merged["Sec-Fetch-Mode"] = "navigate"
            merged["Sec-Fetch-User"] = "?1"
            merged["Upgrade-Insecure-Requests"] = "1"
            if "sec-fetch-site" not in explicit_keys:
                referer = str(merged.get("Referer") or "")
                merged["Sec-Fetch-Site"] = (
                    "same-origin" if (referer and _same_origin(referer, url)) else "none"
                )
            if "accept" not in explicit_keys:
                merged["Accept"] = _DOCUMENT_ACCEPT

        return dict(merged)

    def request(self, method: str, url: str, **kwargs: Any) -> Any:
        call_headers = kwargs.get("headers")
        final_headers = self._build_request_headers(method, url, call_headers)

        req_kwargs: dict[str, Any] = {"headers": final_headers}
        for key in ("timeout", "data", "params", "verify", "allow_redirects", "stream"):
            if key in kwargs and kwargs[key] is not None:
                req_kwargs[key] = kwargs[key]
        if kwargs.get("proxies"):
            req_kwargs["proxies"] = kwargs["proxies"]

        cf_exc = getattr(self._cf_requests, "exceptions", None)
        cf_timeout = getattr(cf_exc, "Timeout", ()) if cf_exc else ()
        cf_conn = getattr(cf_exc, "ConnectionError", ()) if cf_exc else ()
        cf_req = getattr(cf_exc, "RequestException", ()) if cf_exc else ()

        try:
            resp = self._session.request(method, url, **req_kwargs)
        except Exception as exc:
            if cf_timeout and isinstance(exc, cf_timeout):
                raise requests.exceptions.Timeout(str(exc)) from exc
            if cf_conn and isinstance(exc, cf_conn):
                raise requests.exceptions.ConnectionError(str(exc)) from exc
            if cf_req and isinstance(exc, cf_req):
                raise requests.exceptions.RequestException(str(exc)) from exc
            raise

        if not getattr(resp, "reason", None):
            try:
                setattr(resp, "reason", HTTPStatus(int(resp.status_code)).phrase)
            except Exception:
                setattr(resp, "reason", "")
        if not hasattr(resp, "history"):
            try:
                setattr(resp, "history", [])
            except Exception:
                pass
        return resp


def mount_chrome_session(extractor: Any) -> bool:
    """Replace an initialized gallery-dl extractor's session with Chrome HTTP/2 TLS."""
    mod = getattr(type(extractor), "__module__", "") or ""
    if not mod.startswith("gallery_dl."):
        return False

    cf_requests = _import_curl_cffi()
    if cf_requests is None:
        return False

    old_session = getattr(extractor, "session", None)
    if isinstance(old_session, ChromeImpersonatedSession):
        return True

    try:
        chrome_session = ChromeImpersonatedSession(cf_requests)
    except Exception as exc:
        logger.debug("ChromeImpersonatedSession unavailable (%s); keeping default session.", exc)
        return False

    if old_session is not None:
        old_headers = getattr(old_session, "headers", None) or {}
        try:
            for key, val in old_headers.items():
                if val is None:
                    continue
                if str(key).lower() in _STRIPPED_INIT_HEADERS:
                    continue
                chrome_session.headers[str(key)] = str(val)
        except Exception:
            pass

        old_cookies = getattr(old_session, "cookies", None)
        if old_cookies is not None:
            try:
                for ck in old_cookies:
                    try:
                        chrome_session.cookies.set_cookie(copy.copy(ck))
                    except Exception:
                        chrome_session._session.cookies.set(
                            ck.name,
                            ck.value,
                            domain=getattr(ck, "domain", ""),
                            path=getattr(ck, "path", "/"),
                        )
            except Exception:
                pass

    extractor.session = chrome_session
    extractor.cookies = chrome_session.cookies

    if old_session is not None and hasattr(old_session, "close"):
        try:
            old_session.close()
        except Exception:
            pass
    return True
