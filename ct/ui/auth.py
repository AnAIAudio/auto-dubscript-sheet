"""AnAI 공통 서비스 API를 통해 Microsoft 로그인을 처리한다."""

import hashlib
import os
import secrets
import time
from html import escape
from pathlib import Path
from urllib.parse import urlsplit

import requests
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from ct.core import workspace
from ct.services import database

ORIGIN = os.getenv("DUBSCRIPT_PUBLIC_ORIGIN", "http://localhost:8790").rstrip("/")
SERVICE_API = os.getenv(
    "ANAI_SERVICE_API_URL", "https://rcbrbeak6c.ap-northeast-1.awsapprunner.com"
).rstrip("/")
SESSION_TTL = 8 * 60 * 60
# 공통 서비스 API는 어느 Microsoft 계정이든 가입시키므로, 사내 도메인의 계정만 DubNote에 들어오게 한다.
ALLOWED_EMAIL_DOMAINS = frozenset(
    domain.strip().lower()
    for domain in os.getenv("DUBSCRIPT_ALLOWED_EMAIL_DOMAINS", "an-ai.ai").split(",")
    if domain.strip()
)
SECURE = urlsplit(ORIGIN).scheme == "https"
if not SECURE and urlsplit(ORIGIN).hostname not in ("localhost", "127.0.0.1", "::1"):
    raise ValueError("DUBSCRIPT_PUBLIC_ORIGIN에는 HTTPS 주소가 필요합니다.")
PREFIX = "__Host-" if SECURE else ""
SESSION = PREFIX + "dubnote_session"
FLOW = PREFIX + "dubnote_login"
PUBLIC = {
    "/healthz",
    "/login",
    "/auth/microsoft",
    "/microsoft",
    "/static/style.css",
    "/static/brand/anai_mark.svg",
}
router = APIRouter()


class ForbiddenAccount(Exception):
    """회사 계정이 아니라 DubNote를 쓸 수 없는 사용자."""


def is_company_account(email):
    local, separator, domain = str(email or "").strip().lower().rpartition("@")
    return bool(local and separator and domain in ALLOWED_EMAIL_DOMAINS)


def _digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def _cookie(response, name, value, age):
    response.set_cookie(
        name, value, max_age=age, httponly=True, secure=SECURE, samesite="lax"
    )


def _user(request):
    token = request.cookies.get(SESSION)
    if token:
        with database.connect() as db:
            row = db.execute(
                "SELECT user_id, name FROM dubnote.sessions WHERE token=%s AND expires>%s",
                (_digest(token), time.time()),
            ).fetchone()
        if row:
            return {"id": str(row[0]), "name": row[1]}


async def authenticate(request, call_next):
    path = request.url.path
    if path in PUBLIC:
        response = await call_next(request)
    elif not (user := await run_in_threadpool(_user, request)):
        response = (
            JSONResponse({"detail": "로그인이 필요해요."}, status_code=401)
            if path.startswith("/api/") or request.method not in ("GET", "HEAD")
            else RedirectResponse("/login", status_code=303)
        )
    elif request.method not in ("GET", "HEAD", "OPTIONS") and (
        request.headers.get("origin", ORIGIN) != ORIGIN
        or request.headers.get("sec-fetch-site") == "cross-site"
    ):
        response = JSONResponse(
            {"detail": "요청 출처를 확인해 주세요."}, status_code=403
        )
    else:
        request.state.user = user
        with workspace.for_owner(user["id"]):
            response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@router.get("/login", response_class=HTMLResponse)
def login(request: Request):
    if _user(request):
        return RedirectResponse("/", status_code=303)
    message = {
        "cancelled": "로그인이 취소됐어요.",
        "expired": "로그인 요청이 만료됐어요. 다시 시작해 주세요.",
        "service": "로그인을 완료하지 못했어요. 잠시 후 다시 시도해 주세요.",
        "forbidden": "회사 계정으로만 로그인할 수 있어요. 회사 Microsoft 계정으로 다시 시도해 주세요.",
    }.get(request.query_params.get("error"), "")
    page = Path(__file__).with_name("login.html").read_text("utf-8")
    return page.replace("{{origin}}", escape(ORIGIN, quote=True)).replace(
        "{{error}}", message
    )


def _api(endpoint, **kwargs):
    response = requests.get(
        SERVICE_API + "/api/user/" + endpoint,
        timeout=15,
        allow_redirects=False,
        headers={"Origin": ORIGIN, **kwargs.pop("headers", {})},
        **kwargs,
    )
    if response.status_code != 200:
        raise ValueError("Authentication service unavailable")
    return response


@router.get("/auth/microsoft")
def start_login():
    browser, state = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    try:
        url = _api("microsoft", params={"state": state}).text.strip()
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.netloc != "login.microsoftonline.com":
            raise ValueError("Invalid Microsoft authorization URL")
    except (requests.RequestException, ValueError):
        return RedirectResponse("/login?error=service", status_code=303)
    with database.connect() as db:
        db.execute("DELETE FROM dubnote.logins WHERE expires<=%s", (time.time(),))
        db.execute(
            "INSERT INTO dubnote.logins VALUES (%s,%s,%s)",
            (_digest(browser), state, time.time() + 600),
        )
    response = RedirectResponse(url, status_code=303)
    _cookie(response, FLOW, browser, 600)
    return response


@router.get("/microsoft")
def callback(request: Request, state: str = "", code: str = ""):
    with database.connect() as db:
        valid = db.execute(
            "DELETE FROM dubnote.logins WHERE browser=%s AND state=%s AND expires>%s",
            (_digest(request.cookies.get(FLOW, "")), state, time.time()),
        ).rowcount
    if not valid:
        return RedirectResponse("/login?error=expired", status_code=303)
    response = RedirectResponse("/login?error=cancelled", status_code=303)
    if code:
        try:
            token = _api("microsoft_redirect", params={"code": code}).json()
            if not isinstance(token, str) or not token:
                raise ValueError("Missing token")
            result = _api("auth-check", headers={"Authorization": token}).json()
            user = result["data"]
            if result["result"] is not True or not workspace.is_owner(user["id"]):
                raise ValueError("Invalid account")
            if not is_company_account(user.get("user_email")):
                raise ForbiddenAccount
            session = secrets.token_urlsafe(32)
            with database.connect() as db:
                db.execute(
                    "DELETE FROM dubnote.sessions WHERE expires<=%s OR token=%s",
                    (time.time(), _digest(request.cookies.get(SESSION, ""))),
                )
                db.execute(
                    "INSERT INTO dubnote.sessions VALUES (%s,%s,%s,%s)",
                    (
                        _digest(session),
                        user["id"],
                        user.get("user_name") or user.get("user_email") or "",
                        time.time() + SESSION_TTL,
                    ),
                )
            response = RedirectResponse("/", status_code=303)
            _cookie(response, SESSION, session, SESSION_TTL)
        except ForbiddenAccount:
            response = RedirectResponse("/login?error=forbidden", status_code=303)
        except (requests.RequestException, ValueError, KeyError, TypeError):
            response = RedirectResponse("/login?error=service", status_code=303)
    response.delete_cookie(FLOW, secure=SECURE, httponly=True)
    return response


@router.post("/auth/logout")
def logout(request: Request):
    with database.connect() as db:
        db.execute(
            "DELETE FROM dubnote.sessions WHERE token=%s",
            (_digest(request.cookies[SESSION]),),
        )
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(SESSION, secure=SECURE, httponly=True)
    return response
