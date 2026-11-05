"""Thin HTTP client for the FastAPI backend. The dashboard holds only the user's short-lived
access token in server-side Streamlit session state; it never sees provider or database secrets."""

from __future__ import annotations

import os
from typing import Any

import httpx
import streamlit as st

API_URL = os.environ.get("RCP_API_URL", "http://localhost:8000")
PUBLIC_API_URL = os.environ.get("RCP_PUBLIC_API_URL", API_URL)


class ApiError(Exception):
    def __init__(self, status: int, detail: Any) -> None:
        super().__init__(str(detail))
        self.status, self.detail = status, detail

    @property
    def message(self) -> str:
        d = self.detail
        if isinstance(d, dict):
            return str(d.get("message") or d)
        if isinstance(d, list):
            return "; ".join(str(x.get("msg", x)) for x in d)
        return str(d)


def _headers(extra: dict[str, str] | None = None) -> dict[str, str]:
    h: dict[str, str] = {}
    if tok := st.session_state.get("token"):
        h["Authorization"] = f"Bearer {tok}"
    if bid := st.session_state.get("business_id"):
        h["X-Business-Id"] = bid
    h.update(extra or {})
    return h


def request(
    method: str,
    path: str,
    *,
    json: Any = None,
    params: dict | None = None,
    files: dict | None = None,
    headers: dict[str, str] | None = None,
    raw: bool = False,
) -> Any:
    r = httpx.request(
        method,
        f"{API_URL}/api/v1{path}",
        json=json,
        params=params,
        files=files,
        headers=_headers(headers),
        timeout=30,
    )
    if r.status_code == 401 and path != "/auth/login":
        st.session_state.pop("token", None)
    if r.status_code >= 400:
        try:
            detail = r.json().get("detail")
        except ValueError:
            detail = r.text
        raise ApiError(r.status_code, detail)
    if raw:
        return r.content
    return r.json() if r.content else None


def get(path: str, **kw: Any) -> Any:
    return request("GET", path, **kw)


def post(path: str, **kw: Any) -> Any:
    return request("POST", path, **kw)


def patch(path: str, **kw: Any) -> Any:
    return request("PATCH", path, **kw)


def put(path: str, **kw: Any) -> Any:
    return request("PUT", path, **kw)


def delete(path: str, **kw: Any) -> Any:
    return request("DELETE", path, **kw)


def can(perm: str) -> bool:
    return perm in st.session_state.get("permissions", [])


def show_error(e: ApiError) -> None:
    st.error(f"{e.message} (HTTP {e.status})")
