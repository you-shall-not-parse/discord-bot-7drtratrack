from __future__ import annotations

import asyncio
import hmac
import html
import io
import json
import logging
import os
import re
import secrets
import sqlite3
import time
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlparse

import discord
from aiohttp import ClientSession, ClientTimeout, web
from openpyxl import Workbook

from config import MAIN_GUILD_ID
from data_paths import data_path
import hll_ratings
from rank_order import DEFAULT_RANK_ORDER
from spreadsheet_security import safe_spreadsheet_value
from state_io import atomic_json_dump

logger = logging.getLogger(__name__)

FRONTEND_DIR = Path(__file__).resolve().parent.parent / "liberationapp" / "frontend"
CLAN_EMBLEM_PATH = Path(__file__).resolve().parent.parent / "data" / "emblem_7dr.png"
MAP_IMAGES_DIR = Path(__file__).resolve().parent.parent / "data" / "map_images"
WEBSITE_BACKGROUND_PATH = Path(__file__).resolve().parent.parent / "data" / "website_backg.webp"
WEB_HOST = os.getenv("FRONTLINE_WEB_HOST", "127.0.0.1")
WEB_PORT = int(os.getenv("FRONTLINE_WEB_PORT", "7020"))
SESSION_COOKIE = "hll_frontline_session"
ADMIN_SESSION_COOKIE = "hll_frontline_admin_session"
SESSION_SECONDS = 24 * 60 * 60
ADMIN_SESSION_SECONDS = 4 * 60 * 60
ACTIVE_SESSION_WINDOW_SECONDS = 5 * 60
MAX_ACTIVE_SESSIONS = 300
LOGIN_WINDOW_SECONDS = 15 * 60
LOGIN_MAX_FAILURES = 5
TURNSTILE_VERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
TURNSTILE_SITE_KEY = "0x4AAAAAAEjLElnYaILQaVYk"
TURNSTILE_HOSTNAME = "hllfrontline.com"
LOGIN_NAME_MAX_LENGTH = 80
HLLV_SEARCH_MAX_LENGTH = 64
HLLV_SEARCH_MIN_LENGTH = 2
HLLV_SEARCH_WINDOW_SECONDS = 60
HLLV_SEARCH_MAX_REQUESTS = 30
RAT_OF_THE_WEEK_ROLE_ID = 1461087295930106020
SERVER_STATUS_CACHE_SECONDS = 45
SERVER_STATUS_HISTORY_LIMIT = 200
DASHBOARD_CACHE_SECONDS = 30
DEFAULT_SERVER_STATUS_CHANNEL_IDS = "1441751747935735878"
HIGHLIGHTS_CHANNEL_ID = 1097913605539774485
HIGHLIGHTS_CACHE_SECONDS = 60
HIGHLIGHTS_HISTORY_LIMIT = 100
HIGHLIGHTS_MAX_POSTS = 30
HIGHLIGHTS_MAX_MEDIA_PER_POST = 4
BUILDING_INSPECTOR_CHANNEL_IDS = (1550851736523112469, 1098333222540152944)
BUILDING_REPORT_MAX_IMAGE_BYTES = 8 * 1024 * 1024
BUILDING_REPORT_MAX_DESCRIPTION_LENGTH = 1500
BUILDING_REPORT_WINDOW_SECONDS = 60 * 60
BUILDING_REPORT_MAX_REQUESTS = 5
BUILDING_REPORT_IMAGE_TYPES = {
    "gif": ("image/gif", "gif"),
    "jpeg": ("image/jpeg", "jpg"),
    "png": ("image/png", "png"),
    "webp": ("image/webp", "webp"),
    "heic": ("image/heic", "heic"),
}
BUILDING_REPORT_STATE_PATH = Path(data_path("building_inspector_reports.json"))
BUILDING_REPORT_STATUSES = ("Submitted", "Under review", "Action required", "Resolved", "Closed")
KNOWLEDGE_BASE_PATH = Path(__file__).resolve().parent.parent / "liberationapp" / "knowledge_base.json"
EXTERNAL_LINKS = {
    "stats": "https://7drstats.hllfrontline.com/",
    "history": "https://7drstats.hllfrontline.com/games",
    "kofi": "https://ko-fi.com/7tharmoureddivisonclan",
    "merch": "https://7dr-hll-merch.myshopify.com/",
    "twitch": os.getenv("FRONTLINE_TWITCH_URL", "").strip(),
}


@dataclass(frozen=True)
class WebSession:
    expires_at: int
    claimed_name: str
    last_seen_at: int
    member_id: int | None = None


class _WebsiteInteractionFollowup:
    def __init__(self) -> None:
        self.messages: list[str] = []

    async def send(self, content: str | None = None, **_kwargs: Any) -> None:
        self.messages.append(str(content or "Request completed."))


class _WebsiteInteraction:
    def __init__(self, member: discord.Member) -> None:
        self.user = member
        self.guild = member.guild
        self.channel_id = None
        self.followup = _WebsiteInteractionFollowup()


class FrontlineWeb:
    """Small aiohttp site that presents live data owned by the Discord cogs."""

    def __init__(self, bot):
        self.bot = bot
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None
        self._app_pin = os.getenv("APPPIN", "")
        self._admin_pin = os.getenv("FRONTLINE_ADMIN_PIN", "").strip()
        self._turnstile_site_key = TURNSTILE_SITE_KEY
        self._turnstile_secret_key = (
            os.getenv("TURNSTILE_SECRET", "").strip()
            or os.getenv("TURNSTILE_SECRET_KEY", "").strip()
        )
        self._turnstile_hostname = TURNSTILE_HOSTNAME
        self._sessions: dict[str, WebSession] = {}
        self._admin_sessions: dict[str, int] = {}
        self._login_failures: dict[str, list[float]] = {}
        self._hllv_searches: dict[str, list[float]] = {}
        self._building_report_submissions: dict[str, list[float]] = {}
        self._building_reports = self._load_building_reports()
        self._building_reports_lock = asyncio.Lock()
        self._server_status_cache: tuple[float, list[dict[str, Any]]] = (0.0, [])
        self._server_status_lock = asyncio.Lock()
        self._highlights_cache: tuple[float, list[dict[str, Any]]] = (0.0, [])
        self._highlights_lock = asyncio.Lock()
        self._dashboard_cache: tuple[float, bytes | None] = (0.0, None)
        self._dashboard_cache_lock = asyncio.Lock()

    async def start(self) -> None:
        if len(self._app_pin) < 8:
            raise RuntimeError("APPPIN must be set to at least 8 characters in the environment or .env file")
        if not self._turnstile_secret_key:
            raise RuntimeError("TURNSTILE_SECRET must be set in the environment or .env file")

        app = web.Application(
            middlewares=[self._security_headers, self._pin_auth],
            client_max_size=64 * 1024,
        )
        app.router.add_get("/api/health", self.health)
        app.router.add_get("/login", self.login_page)
        app.router.add_post("/login", self.login)
        app.router.add_post("/logout", self.logout)
        app.router.add_get("/admin", self.admin_page)
        app.router.add_post("/admin/logout", self.admin_logout)
        app.router.add_get("/api/dashboard", self.dashboard)
        app.router.add_get("/api/hll-ratings", self.hll_ratings)
        app.router.add_get("/api/hllv-search", self.hllv_search)
        app.router.add_get("/api/session-member", self.session_member)
        app.router.add_get("/api/my-performance", self.my_progress)
        app.router.add_get("/api/my-progress", self.my_progress)  # Previous dashboard clients.
        app.router.add_post("/api/session-member", self.select_session_member)
        app.router.add_get("/api/member-search", self.member_search)
        app.router.add_get("/api/building-inspector-reports", self.building_inspector_reports)
        app.router.add_post("/api/building-inspector-reports", self.submit_building_inspector_report)
        app.router.add_get("/api/game-request-options", self.game_request_options)
        app.router.add_post("/api/game-requests", self.submit_game_request)
        app.router.add_get("/api/knowledge-base", self.knowledge_base)
        app.router.add_post("/admin/building-reports/{reference}", self.admin_update_building_report)
        app.router.add_get("/assets/maps/{filename}", self.map_asset)
        app.router.add_get("/assets/{filename}", self.asset)
        app.router.add_get("/exports/rollcalls/{key}.html", self.rollcall_html_export)
        app.router.add_get("/exports/rollcalls/{key}.xlsx", self.rollcall_excel_export)
        app.router.add_get("/exports/trainees/{key}.html", self.trainee_html_export)
        app.router.add_get("/exports/trainees/{key}.xlsx", self.trainee_excel_export)
        app.router.add_get("/rollcalls/{key}", self.report_page)
        app.router.add_get("/trainees/{key}", self.report_page)
        app.router.add_get("/", self.index)

        self._runner = web.AppRunner(app, access_log=logger)
        await self._runner.setup()
        try:
            self._site = web.TCPSite(self._runner, WEB_HOST, WEB_PORT)
            await self._site.start()
        except Exception:
            await self._runner.cleanup()
            self._runner = None
            self._site = None
            raise
        logger.info("HLL Frontline web app listening on http://%s:%s", WEB_HOST, WEB_PORT)

    async def stop(self) -> None:
        if self._runner:
            await self._runner.cleanup()
            self._runner = None
            self._site = None

    @web.middleware
    async def _security_headers(self, request: web.Request, handler):
        response = await handler(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = "camera=(self), microphone=(), geolocation=()"
        turnstile_script = " https://challenges.cloudflare.com" if self._turnstile_enabled else ""
        turnstile_frame = "frame-src https://challenges.cloudflare.com; " if self._turnstile_enabled else ""
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'; "
            f"script-src 'self'{turnstile_script}; {turnstile_frame}connect-src 'self'; "
            "img-src 'self' data: blob: https://cdn.discordapp.com https://media.discordapp.net https://*.discordapp.net; "
            "media-src 'self' https://cdn.discordapp.com https://media.discordapp.net https://*.discordapp.net; "
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
            "font-src 'self' https://fonts.gstatic.com"
        )
        if request.secure or request.headers.get("X-Forwarded-Proto", "").casefold() == "https":
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        if request.path.startswith(
            ("/api/", "/exports/", "/admin", "/rollcalls/", "/trainees/")
        ) or request.path in {"/login", "/"}:
            response.headers["Cache-Control"] = "no-store"
        return response

    @web.middleware
    async def _pin_auth(self, request: web.Request, handler):
        if self._is_sensitive_path(request.raw_path.split("?", 1)[0]):
            return web.Response(text="Not found.", status=404, content_type="text/plain")
        if request.path in {"/login", "/api/health"} or request.path.startswith("/assets/"):
            return await handler(request)
        if request.path.startswith("/admin"):
            if self._valid_admin_session(request.cookies.get(ADMIN_SESSION_COOKIE, "")):
                return await handler(request)
            return web.HTTPSeeOther(location="/login?next=%2Fadmin")
        if self._valid_session(request.cookies.get(SESSION_COOKIE, "")):
            return await handler(request)
        if request.path.startswith("/api/"):
            return web.json_response({"error": "Authentication required", "login_url": "/login"}, status=401)
        next_url = quote(self._safe_next(str(request.rel_url)), safe="")
        return web.HTTPSeeOther(location=f"/login?next={next_url}")

    @staticmethod
    def _is_sensitive_path(value: str) -> bool:
        path = str(value or "")
        # Decode twice to catch common encoded-dot probes without interpreting
        # the path as a filesystem location.
        for _ in range(2):
            decoded = unquote(path)
            if decoded == path:
                break
            path = decoded
        segments = [segment.casefold() for segment in path.replace("\\", "/").split("/") if segment]
        if any(segment.startswith(".") for segment in segments):
            return True
        sensitive_names = {
            "config.php",
            "credentials.json",
            "docker-compose.yml",
            "id_rsa",
            "secrets.json",
            "wp-config.php",
        }
        return any(segment in sensitive_names for segment in segments)

    @staticmethod
    def _safe_next(value: str | None) -> str:
        candidate = str(value or "/")
        return candidate if candidate.startswith("/") and not candidate.startswith("//") else "/"

    def _new_session(self, claimed_name: str) -> str | None:
        now = int(time.time())
        self._sessions = {
            token: session
            for token, session in self._sessions.items()
            if session.expires_at >= now
        }
        if len(self._sessions) >= MAX_ACTIVE_SESSIONS:
            return None
        token = secrets.token_urlsafe(32)
        self._sessions[token] = WebSession(
            expires_at=now + SESSION_SECONDS,
            claimed_name=claimed_name,
            last_seen_at=now,
        )
        return token

    def _valid_session(self, token: str) -> bool:
        session = self._sessions.get(token)
        if session is None:
            return False
        if session.expires_at < int(time.time()):
            self._sessions.pop(token, None)
            return False
        now = int(time.time())
        if session.last_seen_at != now:
            self._sessions[token] = WebSession(
                expires_at=session.expires_at,
                claimed_name=session.claimed_name,
                last_seen_at=now,
                member_id=session.member_id,
            )
        return True

    def _new_admin_session(self) -> str:
        now = int(time.time())
        self._admin_sessions = {
            token: expires_at for token, expires_at in self._admin_sessions.items() if expires_at >= now
        }
        token = secrets.token_urlsafe(32)
        self._admin_sessions[token] = now + ADMIN_SESSION_SECONDS
        return token

    def _valid_admin_session(self, token: str) -> bool:
        expires_at = self._admin_sessions.get(token)
        if expires_at is None:
            return False
        if expires_at < int(time.time()):
            self._admin_sessions.pop(token, None)
            return False
        return True

    @staticmethod
    def _normalise_login_name(value: object) -> str | None:
        raw = str(value or "")
        if len(raw) > LOGIN_NAME_MAX_LENGTH or any(not character.isprintable() for character in raw):
            return None
        name = " ".join(raw.split())
        return name if name and len(name) <= LOGIN_NAME_MAX_LENGTH else None

    @staticmethod
    def _operator_login_notice(claimed_name: str) -> None:
        logging.getLogger().warning("%s has logged into your website!", claimed_name)

    @staticmethod
    def _client_key(request: web.Request) -> str:
        forwarded = (
            request.headers.get("CF-Connecting-IP")
            or request.headers.get("X-Real-IP")
            or request.headers.get("X-Forwarded-For", "").split(",", 1)[0].strip()
        )
        return forwarded or request.remote or "unknown"

    def _recent_failures(self, request: web.Request) -> list[float]:
        key = self._client_key(request)
        cutoff = time.monotonic() - LOGIN_WINDOW_SECONDS
        recent = [attempt for attempt in self._login_failures.get(key, []) if attempt >= cutoff]
        if recent:
            self._login_failures[key] = recent
        else:
            self._login_failures.pop(key, None)
        return recent

    @property
    def _turnstile_enabled(self) -> bool:
        return bool(self._turnstile_site_key and self._turnstile_secret_key)

    @staticmethod
    def _valid_turnstile_result(result: object, expected_hostname: str) -> bool:
        if not isinstance(result, dict) or result.get("success") is not True:
            return False
        hostname = str(result.get("hostname") or "").casefold()
        action = str(result.get("action") or "")
        return hmac.compare_digest(hostname, expected_hostname.casefold()) and action == "login"

    async def _verify_turnstile(self, request: web.Request, token: str) -> bool:
        if not self._turnstile_enabled or not token or len(token) > 2048:
            return False
        payload = {
            "secret": self._turnstile_secret_key,
            "response": token,
            "remoteip": self._client_key(request),
        }
        try:
            async with ClientSession(timeout=ClientTimeout(total=10)) as session:
                async with session.post(TURNSTILE_VERIFY_URL, data=payload) as response:
                    if response.status != 200:
                        logger.warning("Turnstile Siteverify returned HTTP %s", response.status)
                        return False
                    result = await response.json(content_type=None)
        except Exception:
            logger.warning("Turnstile Siteverify request failed", exc_info=True)
            return False
        return self._valid_turnstile_result(result, self._turnstile_hostname)

    async def login_page(self, request: web.Request) -> web.Response:
        if self._valid_admin_session(request.cookies.get(ADMIN_SESSION_COOKIE, "")):
            return web.HTTPSeeOther(location="/admin")
        if self._valid_session(request.cookies.get(SESSION_COOKIE, "")):
            return web.HTTPSeeOther(location=self._safe_next(request.query.get("next")))
        return self._login_document(
            next_url=self._safe_next(request.query.get("next")),
            error_code=str(request.query.get("error") or ""),
        )

    async def login(self, request: web.Request) -> web.Response:
        next_url = self._safe_next(request.query.get("next"))
        failures = self._recent_failures(request)
        if len(failures) >= LOGIN_MAX_FAILURES:
            return web.Response(
                text="Too many login attempts. Try again in 15 minutes.",
                status=429,
                content_type="text/plain",
                headers={"Retry-After": str(LOGIN_WINDOW_SECONDS)},
            )

        form = await request.post()
        next_url = self._safe_next(str(form.get("next") or next_url))
        supplied_pin = str(form.get("pin") or "")
        claimed_name = self._normalise_login_name(form.get("name"))
        is_admin_login = bool(self._admin_pin) and hmac.compare_digest(
            supplied_pin.encode("utf-8"), self._admin_pin.encode("utf-8")
        )
        is_user_login = hmac.compare_digest(supplied_pin.encode("utf-8"), self._app_pin.encode("utf-8"))
        if self._turnstile_enabled:
            turnstile_token = str(form.get("cf-turnstile-response") or "")
            if not await self._verify_turnstile(request, turnstile_token):
                logger.warning(
                    "Rejected HLL Frontline login after failed Turnstile verification claimed_name=%r client_ip=%s",
                    claimed_name or "Administrator",
                    self._client_key(request),
                )
                return web.HTTPSeeOther(location=f"/login?error=turnstile&next={quote(next_url, safe='')}")

        client_ip = self._client_key(request)
        if is_admin_login:
            self._login_failures.pop(client_ip, None)
            logger.info("Successful HLL Frontline admin login client_ip=%s", client_ip)
            response = web.HTTPSeeOther(location="/admin")
            response.set_cookie(
                ADMIN_SESSION_COOKIE,
                self._new_admin_session(),
                max_age=ADMIN_SESSION_SECONDS,
                httponly=True,
                secure=True,
                samesite="Strict",
                path="/",
            )
            return response

        if claimed_name is None:
            if not is_user_login:
                self._login_failures.setdefault(client_ip, []).append(time.monotonic())
                logger.warning("Rejected HLL Frontline PIN login without a valid name client_ip=%s", client_ip)
                return web.HTTPSeeOther(location=f"/login?error=1&next={quote(next_url, safe='')}")
            return web.HTTPSeeOther(location=f"/login?error=name&next={quote(next_url, safe='')}")
        if not is_user_login:
            self._login_failures.setdefault(self._client_key(request), []).append(time.monotonic())
            logger.warning(
                "Rejected HLL Frontline PIN login claimed_name=%r client_ip=%s",
                claimed_name,
                self._client_key(request),
            )
            return web.HTTPSeeOther(location=f"/login?error=1&next={quote(next_url, safe='')}")

        self._login_failures.pop(client_ip, None)
        session_token = self._new_session(claimed_name)
        if session_token is None:
            logger.warning(
                "Rejected HLL Frontline login because the active-session limit was reached "
                "claimed_name=%r client_ip=%s limit=%s",
                claimed_name,
                client_ip,
                MAX_ACTIVE_SESSIONS,
            )
            return self._login_document(next_url=next_url, error_code="capacity", status=503)

        logger.info("Successful HLL Frontline login claimed_name=%r client_ip=%s", claimed_name, client_ip)
        # The production service directs stderr to bot_error.log. Use the root
        # console logger for this explicit operator-facing notice while keeping
        # the detailed authentication audit in bot_web.log.
        self._operator_login_notice(claimed_name)
        response = web.HTTPSeeOther(location=next_url)
        response.set_cookie(
            SESSION_COOKIE,
            session_token,
            max_age=SESSION_SECONDS,
            httponly=True,
            secure=True,
            samesite="Strict",
            path="/",
        )
        return response

    async def logout(self, request: web.Request) -> web.Response:
        session = self._sessions.pop(request.cookies.get(SESSION_COOKIE, ""), None)
        if session is not None:
            logger.info(
                "HLL Frontline logout claimed_name=%r client_ip=%s",
                session.claimed_name,
                self._client_key(request),
            )
        response = web.HTTPSeeOther(location="/login")
        response.del_cookie(SESSION_COOKIE, path="/")
        return response

    async def admin_logout(self, request: web.Request) -> web.Response:
        self._admin_sessions.pop(request.cookies.get(ADMIN_SESSION_COOKIE, ""), None)
        response = web.HTTPSeeOther(location="/login")
        response.del_cookie(ADMIN_SESSION_COOKIE, path="/")
        return response

    @staticmethod
    def _load_building_reports() -> dict[str, dict[str, Any]]:
        try:
            payload = json.loads(BUILDING_REPORT_STATE_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        reports = payload.get("reports") if isinstance(payload, dict) else None
        return reports if isinstance(reports, dict) else {}

    def _save_building_reports(self) -> None:
        atomic_json_dump(
            BUILDING_REPORT_STATE_PATH,
            {"reports": self._building_reports},
            indent=2,
            ensure_ascii=False,
        )

    def _building_report_admin_rows(self) -> str:
        reports = sorted(
            self._building_reports.values(),
            key=lambda item: str(item.get("created_at") or ""),
            reverse=True,
        )[:100]
        rows = []
        for report in reports:
            reference = html.escape(str(report.get("reference") or ""), quote=True)
            current_status = str(report.get("status") or "Submitted")
            options = "".join(
                f'<option value="{html.escape(status, quote=True)}"'
                f'{" selected" if status == current_status else ""}>{html.escape(status)}</option>'
                for status in BUILDING_REPORT_STATUSES
            )
            rows.append(
                "<tr>"
                f"<td><strong>{reference}</strong><br><small>{html.escape(str(report.get('created_at') or ''))}</small></td>"
                f"<td>{html.escape(str(report.get('claimed_name') or 'Unknown'))}</td>"
                f"<td>{html.escape(str(report.get('description') or ''))}</td>"
                f'<td><form class="status-form" method="post" action="/admin/building-reports/{reference}">'
                f'<select name="status">{options}</select><button type="submit">Update</button></form></td>'
                "</tr>"
            )
        return "".join(rows) or '<tr><td class="admin-empty" colspan="4">No building reports submitted.</td></tr>'

    async def admin_update_building_report(self, request: web.Request) -> web.Response:
        reference = str(request.match_info.get("reference") or "")
        form = await request.post()
        status = str(form.get("status") or "")
        if status not in BUILDING_REPORT_STATUSES:
            raise web.HTTPBadRequest(text="Invalid report status.")
        async with self._building_reports_lock:
            report = self._building_reports.get(reference)
            if not isinstance(report, dict):
                raise web.HTTPNotFound(text="Report not found.")
            report["status"] = status
            report["updated_at"] = datetime.now(timezone.utc).isoformat()
            self._save_building_reports()
        return web.HTTPSeeOther(location="/admin#building-reports")

    def _session_snapshot(self) -> tuple[int, int, list[WebSession]]:
        now = int(time.time())
        self._sessions = {
            token: session for token, session in self._sessions.items() if session.expires_at >= now
        }
        sessions = sorted(
            self._sessions.values(),
            key=lambda session: (-session.last_seen_at, session.claimed_name.casefold()),
        )
        active_count = sum(now - session.last_seen_at <= ACTIVE_SESSION_WINDOW_SECONDS for session in sessions)
        unique_names = len({session.claimed_name.casefold() for session in sessions})
        return active_count, unique_names, sessions

    async def admin_page(self, _request: web.Request) -> web.Response:
        path = FRONTEND_DIR / "admin.html"
        if not path.is_file():
            raise web.HTTPNotFound(text="Admin frontend is missing.")

        active_count, unique_names, sessions = self._session_snapshot()
        now = int(time.time())
        rows = []
        for session in sessions:
            seconds_ago = max(0, now - session.last_seen_at)
            if seconds_ago < 60:
                last_seen = "Just now"
            elif seconds_ago < 3600:
                last_seen = f"{seconds_ago // 60}m ago"
            else:
                last_seen = f"{seconds_ago // 3600}h ago"
            expires = datetime.fromtimestamp(session.expires_at, timezone.utc).strftime("%d/%m/%y %H:%M UTC")
            status = "Active" if seconds_ago <= ACTIVE_SESSION_WINDOW_SECONDS else "Idle"
            rows.append(
                "<tr>"
                f"<td>{html.escape(session.claimed_name)}</td>"
                f'<td><span class="session-state {status.casefold()}">{status}</span></td>'
                f"<td>{last_seen}</td>"
                f"<td>{expires}</td>"
                "</tr>"
            )
        if not rows:
            rows.append('<tr><td class="admin-empty" colspan="4">No user sessions are currently logged in.</td></tr>')

        document = path.read_text(encoding="utf-8")
        replacements = {
            "{{ACTIVE_COUNT}}": str(active_count),
            "{{SESSION_COUNT}}": str(len(sessions)),
            "{{UNIQUE_NAMES}}": str(unique_names),
            "{{SESSION_LIMIT}}": str(MAX_ACTIVE_SESSIONS),
            "{{SESSION_ROWS}}": "".join(rows),
            "{{BUILDING_REPORT_ROWS}}": self._building_report_admin_rows(),
            "{{UPDATED_AT}}": datetime.now(timezone.utc).strftime("%d/%m/%y %H:%M:%S UTC"),
        }
        for placeholder, value in replacements.items():
            document = document.replace(placeholder, value)
        return web.Response(text=document, content_type="text/html", charset="utf-8")

    def _login_document(self, *, next_url: str, error_code: str, status: int = 200) -> web.Response:
        path = FRONTEND_DIR / "login.html"
        if not path.is_file():
            raise web.HTTPNotFound(text="Login frontend is missing.")
        document = path.read_text(encoding="utf-8")
        document = document.replace("{{NEXT}}", html.escape(next_url, quote=True))
        if self._turnstile_enabled:
            turnstile_head = (
                '<link rel="preconnect" href="https://challenges.cloudflare.com">\n'
                '  <script src="https://challenges.cloudflare.com/turnstile/v0/api.js" async defer></script>'
            )
            turnstile_widget = (
                f'<div class="cf-turnstile" data-sitekey="{html.escape(self._turnstile_site_key, quote=True)}" '
                'data-action="login" data-theme="dark"></div>'
            )
        else:
            turnstile_head = ""
            turnstile_widget = ""
        error_messages = {
            "1": "The PIN was not recognised.",
            "capacity": f"The website has reached its limit of {MAX_ACTIVE_SESSIONS} active logins. Try again later.",
            "name": "Enter a valid name of no more than 80 characters.",
            "turnstile": "The security check was not completed. Please try again.",
        }
        document = document.replace("{{TURNSTILE_HEAD}}", turnstile_head)
        document = document.replace("{{TURNSTILE_WIDGET}}", turnstile_widget)
        document = document.replace("{{ERROR}}", error_messages.get(error_code, ""))
        return web.Response(text=document, status=status, content_type="text/html", charset="utf-8")

    async def health(self, _request: web.Request) -> web.Response:
        guild = self.bot.get_guild(MAIN_GUILD_ID)
        return web.json_response(
            {
                "status": "ok" if guild else "starting",
                "discord_ready": bool(self.bot.is_ready()),
                "guild_available": guild is not None,
            },
            status=200 if guild else 503,
        )

    def _allow_hllv_search(self, request: web.Request) -> bool:
        key = self._client_key(request)
        cutoff = time.monotonic() - HLLV_SEARCH_WINDOW_SECONDS
        recent = [attempt for attempt in self._hllv_searches.get(key, []) if attempt >= cutoff]
        if len(recent) >= HLLV_SEARCH_MAX_REQUESTS:
            self._hllv_searches[key] = recent
            return False
        recent.append(time.monotonic())
        self._hllv_searches[key] = recent
        return True

    async def hllv_search(self, request: web.Request) -> web.Response:
        if not self._allow_hllv_search(request):
            return web.json_response(
                {"error": "Too many searches. Try again in a minute."},
                status=429,
                headers={"Retry-After": str(HLLV_SEARCH_WINDOW_SECONDS)},
            )

        query = " ".join(str(request.query.get("q") or "").split())
        if not HLLV_SEARCH_MIN_LENGTH <= len(query) <= HLLV_SEARCH_MAX_LENGTH:
            return web.json_response(
                {"error": f"Enter between {HLLV_SEARCH_MIN_LENGTH} and {HLLV_SEARCH_MAX_LENGTH} characters."},
                status=400,
            )

        guild = self.bot.get_guild(MAIN_GUILD_ID)
        names = self.bot.get_cog("HLLVNames")
        if guild is None or names is None:
            raise web.HTTPServiceUnavailable(
                text='{"error":"The HLLV directory is unavailable"}',
                content_type="application/json",
            )

        records = names._search_records(guild, names._records(guild.id), query)[:20]
        results = []
        for user_id, hllv_name in records:
            member = guild.get_member(user_id)
            if member is None:
                continue
            results.append(
                {
                    "discord_name": str(member.display_name),
                    "hllv_name": str(hllv_name),
                }
            )
        return web.json_response({"query": query, "results": results})

    @staticmethod
    def _normalise_infringement_description(value: object) -> str | None:
        raw = str(value or "").replace("\r\n", "\n").replace("\r", "\n").strip()
        if not raw or len(raw) > BUILDING_REPORT_MAX_DESCRIPTION_LENGTH:
            return None
        if any(not character.isprintable() and character not in "\n\t" for character in raw):
            return None
        return raw

    @staticmethod
    def _detect_report_image(data: bytes) -> tuple[str, str] | None:
        if data.startswith(b"\xff\xd8\xff"):
            return BUILDING_REPORT_IMAGE_TYPES["jpeg"]
        if data.startswith(b"\x89PNG\r\n\x1a\n"):
            return BUILDING_REPORT_IMAGE_TYPES["png"]
        if data.startswith((b"GIF87a", b"GIF89a")):
            return BUILDING_REPORT_IMAGE_TYPES["gif"]
        if len(data) >= 12 and data.startswith(b"RIFF") and data[8:12] == b"WEBP":
            return BUILDING_REPORT_IMAGE_TYPES["webp"]
        if len(data) >= 12 and data[4:8] == b"ftyp" and data[8:12] in {
            b"heic", b"heix", b"hevc", b"hevx", b"mif1",
        }:
            return BUILDING_REPORT_IMAGE_TYPES["heic"]
        return None

    def _allow_building_report(self, request: web.Request) -> bool:
        session_token = request.cookies.get(SESSION_COOKIE, "")
        key = session_token or self._client_key(request)
        cutoff = time.monotonic() - BUILDING_REPORT_WINDOW_SECONDS
        recent = [
            attempt
            for attempt in self._building_report_submissions.get(key, [])
            if attempt >= cutoff
        ]
        if len(recent) >= BUILDING_REPORT_MAX_REQUESTS:
            self._building_report_submissions[key] = recent
            return False
        recent.append(time.monotonic())
        self._building_report_submissions[key] = recent
        return True

    async def _building_report_channels(self) -> list[Any]:
        channels = []
        for channel_id in BUILDING_INSPECTOR_CHANNEL_IDS:
            channel = self.bot.get_channel(channel_id)
            if channel is None:
                try:
                    channel = await self.bot.fetch_channel(channel_id)
                except (discord.NotFound, discord.Forbidden, discord.HTTPException) as exc:
                    raise RuntimeError(f"Discord channel {channel_id} is unavailable") from exc
            if not callable(getattr(channel, "send", None)):
                raise RuntimeError(f"Discord channel {channel_id} is not messageable")
            channels.append(channel)
        return channels

    async def _publish_building_report(
        self,
        *,
        claimed_name: str,
        description: str,
        image_data: bytes,
        image_content_type: str,
        image_extension: str,
        category: str = "Other",
        location: str = "Not specified",
        severity: str = "Routine",
        reference: str = "",
    ) -> list[Any]:
        channels = await self._building_report_channels()
        filename = f"building-infringement.{image_extension}"
        embed = discord.Embed(
            title="Registered Building Inspector Report",
            description=description,
            colour=discord.Colour.orange(),
            timestamp=datetime.now(timezone.utc),
        )
        embed.add_field(name="Website login name", value=claimed_name, inline=False)
        if reference:
            embed.add_field(name="Reference", value=reference, inline=True)
        embed.add_field(name="Category", value=category, inline=True)
        embed.add_field(name="Severity", value=severity, inline=True)
        embed.add_field(name="Location", value=location, inline=False)
        embed.set_image(url=f"attachment://{filename}")
        embed.set_footer(text="Submitted through HLL Frontline")

        sent_messages = []
        try:
            for channel in channels:
                sent_messages.append(
                    await channel.send(
                        embed=embed,
                        file=discord.File(io.BytesIO(image_data), filename=filename),
                        allowed_mentions=discord.AllowedMentions.none(),
                    )
                )
        except Exception:
            for message in sent_messages:
                try:
                    await message.delete()
                except Exception:
                    logger.warning("Could not roll back a partial building-inspector report", exc_info=True)
            raise

        logger.info(
            "Building inspector report submitted claimed_name=%r content_type=%s size=%s channels=%s",
            claimed_name,
            image_content_type,
            len(image_data),
            BUILDING_INSPECTOR_CHANNEL_IDS,
        )
        return sent_messages

    async def submit_building_inspector_report(self, request: web.Request) -> web.Response:
        if not request.content_type.startswith("multipart/form-data"):
            return web.json_response({"error": "Submit a description and image."}, status=400)
        if not self._allow_building_report(request):
            return web.json_response(
                {"error": "Too many reports. Try again later."},
                status=429,
                headers={"Retry-After": str(BUILDING_REPORT_WINDOW_SECONDS)},
            )

        session = self._sessions.get(request.cookies.get(SESSION_COOKIE, ""))
        if session is None:
            return web.json_response({"error": "Authentication required"}, status=401)

        description: str | None = None
        category = "Other"
        location = "Not specified"
        severity = "Routine"
        image_data: bytes | None = None
        try:
            upload_request = request.clone(
                client_max_size=BUILDING_REPORT_MAX_IMAGE_BYTES + (256 * 1024)
            )
            reader = await upload_request.multipart()
            while True:
                field = await reader.next()
                if field is None:
                    break
                if field.name == "description":
                    description = self._normalise_infringement_description(await field.text())
                elif field.name == "category":
                    candidate = " ".join((await field.text()).split())
                    if candidate in {"Fire safety", "Structural", "Access", "Services", "Site safety", "Other"}:
                        category = candidate
                elif field.name == "severity":
                    candidate = " ".join((await field.text()).split())
                    if candidate in {"Routine", "Urgent", "Immediate danger"}:
                        severity = candidate
                elif field.name == "location":
                    candidate = " ".join((await field.text()).split())
                    if candidate and len(candidate) <= 200:
                        location = candidate
                elif field.name == "image" and field.filename:
                    chunks = bytearray()
                    while True:
                        chunk = await field.read_chunk(size=64 * 1024)
                        if not chunk:
                            break
                        chunks.extend(chunk)
                        if len(chunks) > BUILDING_REPORT_MAX_IMAGE_BYTES:
                            return web.json_response(
                                {"error": "The image must be no larger than 8 MB."},
                                status=413,
                            )
                    image_data = bytes(chunks)
        except web.HTTPRequestEntityTooLarge:
            return web.json_response(
                {"error": "The complete submission must be no larger than 8 MB."},
                status=413,
            )
        except (ValueError, web.HTTPException):
            return web.json_response({"error": "The submitted form could not be read."}, status=400)

        if description is None:
            return web.json_response(
                {"error": f"Enter an infringement description of no more than {BUILDING_REPORT_MAX_DESCRIPTION_LENGTH} characters."},
                status=400,
            )
        if not image_data:
            return web.json_response({"error": "Take or upload a picture of the infringement."}, status=400)
        detected_image = self._detect_report_image(image_data)
        if detected_image is None:
            return web.json_response(
                {"error": "Upload a JPEG, PNG, GIF, WebP, or HEIC image."},
                status=400,
            )
        image_content_type, image_extension = detected_image

        reference = f"RBI-{datetime.now(timezone.utc):%Y%m%d}-{secrets.token_hex(3).upper()}"
        report_record = {
            "reference": reference,
            "claimed_name": session.claimed_name,
            "description": description,
            "category": category,
            "location": location,
            "severity": severity,
            "status": "Submitted",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "discord_messages": [],
        }
        try:
            async with self._building_reports_lock:
                self._building_reports[reference] = report_record
                self._save_building_reports()
            sent_messages = await self._publish_building_report(
                claimed_name=session.claimed_name,
                description=description,
                category=category,
                location=location,
                severity=severity,
                image_data=image_data,
                image_content_type=image_content_type,
                image_extension=image_extension,
                reference=reference,
            )
        except Exception:
            async with self._building_reports_lock:
                self._building_reports.pop(reference, None)
                try:
                    self._save_building_reports()
                except Exception:
                    logger.warning("Could not clean up failed building-report state", exc_info=True)
            logger.exception("Could not store or deliver building-inspector report")
            return web.json_response(
                {"error": "The report could not be delivered to Discord. Please try again."},
                status=502,
            )
        async with self._building_reports_lock:
            report_record["discord_messages"] = [
                {"id": int(message.id), "url": str(getattr(message, "jump_url", ""))}
                for message in sent_messages
                if getattr(message, "id", None) is not None
            ]
            try:
                self._save_building_reports()
            except Exception:
                logger.warning("Could not store Discord links for building report %s", reference, exc_info=True)
        return web.json_response(
            {
                "ok": True,
                "reference": reference,
                "message": f"Report {reference} sent to the building inspectors.",
            }
        )

    async def building_inspector_reports(self, request: web.Request) -> web.Response:
        session = self._sessions.get(request.cookies.get(SESSION_COOKIE, ""))
        if session is None:
            return web.json_response({"error": "Authentication required"}, status=401)
        reports = [
            report
            for report in self._building_reports.values()
            if str(report.get("claimed_name") or "").casefold() == session.claimed_name.casefold()
        ]
        reports.sort(key=lambda item: str(item.get("created_at") or ""), reverse=True)
        return web.json_response({"reports": reports[:50]})

    def _session_member(self, request: web.Request) -> tuple[WebSession | None, discord.Member | None]:
        session = self._sessions.get(request.cookies.get(SESSION_COOKIE, ""))
        guild = self.bot.get_guild(MAIN_GUILD_ID)
        if session is None or guild is None:
            return session, None
        if session.member_id is not None:
            return session, guild.get_member(session.member_id)
        wanted = " ".join(session.claimed_name.split()).casefold()
        matches = []
        for member in guild.members:
            names = {
                " ".join(str(value or "").split()).casefold()
                for value in (member.display_name, member.name, member.global_name)
                if value
            }
            if wanted in names:
                matches.append(member)
        return session, matches[0] if len(matches) == 1 else None

    @staticmethod
    def _member_summary(member) -> dict[str, str]:
        return {"id": str(member.id), "display_name": member.display_name, "username": member.name}

    async def session_member(self, request: web.Request) -> web.Response:
        _session, member = self._session_member(request)
        return web.json_response({"member": self._member_summary(member) if member else None})

    async def my_progress(self, request: web.Request) -> web.Response:
        from cogs.HLLInfLeaderboard import HLLInfLeaderboard
        from member_progress import profile

        _, member = self._session_member(request)
        if member is None:
            return web.json_response({"member": None})
        diary = self.bot.get_cog("WarDiaryCog")
        records = list(diary._get_match_records()) if diary else []
        imports = dict(diary._stats_imports) if diary else {}
        report = await asyncio.to_thread(
            profile, member.id, HLLInfLeaderboard._is_leaderboard_eligible(member), records, imports
        )
        if not diary:
            report["warnings"].append("War Diary is temporarily unavailable.")
        return web.json_response({"member": self._member_summary(member), **report})

    async def member_search(self, request: web.Request) -> web.Response:
        if not self._allow_hllv_search(request):
            return web.json_response({"error": "Too many searches. Try again in a minute."}, status=429)
        query = str(request.query.get("q") or "").strip().casefold()
        if not 2 <= len(query) <= 80:
            return web.json_response({"error": "Enter between 2 and 80 characters."}, status=400)
        guild = self.bot.get_guild(MAIN_GUILD_ID)
        if guild is None:
            return web.json_response({"error": "Discord members are unavailable."}, status=503)
        matches = [
            member for member in guild.members
            if not member.bot and any(
                query in str(value or "").casefold()
                for value in (member.display_name, member.name, member.global_name, member.id)
            )
        ]
        matches.sort(key=lambda member: (member.display_name.casefold(), member.id))
        return web.json_response({"members": [self._member_summary(member) for member in matches[:20]]})

    async def select_session_member(self, request: web.Request) -> web.Response:
        token = request.cookies.get(SESSION_COOKIE, "")
        if not self._valid_session(token):
            return web.json_response({"error": "Authentication required"}, status=401)
        # A same-origin script header prevents cross-site form submissions.
        if request.headers.get("X-Requested-With") != "HLLFrontline":
            return web.json_response({"error": "Use the website member selector."}, status=403)
        try:
            payload = await request.json()
            member_id = int(payload["member_id"])
        except (ValueError, TypeError, KeyError):
            return web.json_response({"error": "Select a Discord member."}, status=400)
        guild = self.bot.get_guild(MAIN_GUILD_ID)
        member = guild.get_member(member_id) if guild else None
        if member is None or member.bot:
            return web.json_response({"error": "That person is no longer a member of the server."}, status=400)
        self._sessions[token] = replace(self._sessions[token], member_id=member.id)
        return web.json_response({"member": self._member_summary(member)})

    async def game_request_options(self, request: web.Request) -> web.Response:
        from cogs.event_map_requests import ADMIN_CAM_SERVER_OPTIONS, MAP_SERVER_OPTIONS, _variant_label

        _session, member = self._session_member(request)
        request_cog = self.bot.get_cog("EventMapRequests")
        if request_cog is None:
            return web.json_response({"error": "The request service is unavailable."}, status=503)
        map_options: dict[str, list[dict[str, Any]]] = {}
        for server_name, server_label in MAP_SERVER_OPTIONS.items():
            try:
                maps = await asyncio.wait_for(request_cog._map_catalogue(server_name), timeout=10)
            except Exception:
                logger.warning("Website map catalogue unavailable for %s", server_name, exc_info=True)
                maps = []
            map_options[server_name] = [
                {
                    **map_data,
                    "label": f"{map_data['friendly_name']} — {_variant_label(map_data)}",
                    "midpoints": [],
                }
                for map_data in maps
            ]
            for map_data in map_options[server_name]:
                try:
                    map_data["midpoints"] = await request_cog._midpoint_options(
                        {**map_data, "server_name": server_name}
                    )
                except Exception:
                    logger.warning("Website midpoint catalogue unavailable for %s", server_name, exc_info=True)
                    break
        return web.json_response(
            {
                "member_resolved": member is not None,
                "map_servers": MAP_SERVER_OPTIONS,
                "admin_cam_servers": ADMIN_CAM_SERVER_OPTIONS,
                "maps": map_options,
            }
        )

    async def submit_game_request(self, request: web.Request) -> web.Response:
        from cogs.event_map_requests import ADMIN_CAM_SERVER_OPTIONS, MAP_SERVER_OPTIONS

        _session, member = self._session_member(request)
        if member is None:
            return web.json_response(
                {"error": "Select yourself using the 'I am' member search at the top of the page."},
                status=400,
            )
        request_cog = self.bot.get_cog("EventMapRequests")
        if request_cog is None:
            return web.json_response({"error": "The request service is unavailable."}, status=503)
        try:
            payload = await request.json()
        except (json.JSONDecodeError, web.HTTPException):
            return web.json_response({"error": "The request could not be read."}, status=400)

        kind = str(payload.get("kind") or "")
        server_name = str(payload.get("server_name") or "")
        interaction = _WebsiteInteraction(member)
        if kind == "map":
            server_label = MAP_SERVER_OPTIONS.get(server_name)
            if server_label is None:
                return web.json_response({"error": "Choose a valid map server."}, status=400)
            requested_rcon = str(payload.get("rcon_name") or "")
            try:
                maps = await request_cog._map_catalogue(server_name)
            except Exception:
                logger.warning("Website map request catalogue failed", exc_info=True)
                return web.json_response({"error": "The map catalogue is unavailable."}, status=503)
            map_data = next((item for item in maps if item.get("rcon_name") == requested_rcon), None)
            if map_data is None:
                return web.json_response({"error": "Choose a valid map."}, status=400)
            await request_cog.create_request(
                interaction,
                {**map_data, "server_name": server_name, "server_label": server_label,
                 "midpoint": str(payload.get("midpoint") or "")},
            )
        elif kind == "admin_cam":
            server_label = ADMIN_CAM_SERVER_OPTIONS.get(server_name)
            try:
                duration_hours = int(payload.get("duration_hours"))
            except (TypeError, ValueError):
                duration_hours = 0
            if server_label is None or not 1 <= duration_hours <= 168:
                return web.json_response({"error": "Choose a valid server and duration from 1 to 168 hours."}, status=400)
            await request_cog.create_admin_cam_request(
                interaction,
                duration_hours=duration_hours,
                server_name=server_name,
                server_label=server_label,
            )
        else:
            return web.json_response({"error": "Choose a valid request type."}, status=400)

        message = interaction.followup.messages[-1] if interaction.followup.messages else "Request completed."
        success = "sent to staff" in message
        return web.json_response({"ok": success, "message": message}, status=200 if success else 400)

    async def knowledge_base(self, _request: web.Request) -> web.Response:
        try:
            payload = json.loads(KNOWLEDGE_BASE_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return web.json_response({"error": "The knowledge base is unavailable."}, status=503)
        articles = payload.get("articles") if isinstance(payload, dict) else None
        if not isinstance(articles, list):
            return web.json_response({"error": "The knowledge base is unavailable."}, status=503)
        return web.json_response({"articles": articles})

    @staticmethod
    def _event_payload(guild) -> list[dict[str, Any]]:
        now = datetime.now(timezone.utc)
        events = []
        for event in getattr(guild, "scheduled_events", ()):
            status = str(getattr(getattr(event, "status", None), "name", getattr(event, "status", ""))).casefold()
            start = getattr(event, "start_time", None)
            if status not in {"scheduled", "active"} or not isinstance(start, datetime):
                continue
            if start.tzinfo is None:
                start = start.replace(tzinfo=timezone.utc)
            if status != "active" and start < now:
                continue
            end = getattr(event, "end_time", None)
            if isinstance(end, datetime) and end.tzinfo is None:
                end = end.replace(tzinfo=timezone.utc)
            events.append(
                {
                    "name": str(getattr(event, "name", "Scheduled event")),
                    "start_time": start.astimezone(timezone.utc).isoformat(),
                    "end_time": end.astimezone(timezone.utc).isoformat() if isinstance(end, datetime) else None,
                    "location": str(getattr(event, "location", "") or ""),
                    "url": str(getattr(event, "url", "") or ""),
                    "status": status,
                    "interested": int(getattr(event, "user_count", 0) or 0),
                }
            )
        return sorted(events, key=lambda item: item["start_time"])[:25]

    @staticmethod
    def _war_diary_payload(cog) -> dict[str, Any]:
        if cog is None:
            return {
                "summary": {"played": 0, "wins": 0, "losses": 0},
                "opponents": [],
                "maps": [],
                "map_sides": [],
                "recent": [],
                "kills_leaderboard": {"rows": [], "recorded": 0, "imported": 0},
                "leaderboard_2027": {"rows": [], "recorded": 0, "imported": 0},
            }

        from cogs.wardiary import HOME_CLAN_NAME, WAR_DIARY_MAP_IMAGE_FILES, _normalize_stats_link

        matches: list[dict[str, Any]] = []
        opponents: dict[str, dict[str, Any]] = {}
        maps: dict[str, dict[str, Any]] = {}
        map_sides: dict[tuple[str, str], dict[str, Any]] = {}
        for raw in cog._get_match_records():
            score_match = re.fullmatch(r"\s*(\d+)\s*[-:]\s*(\d+)\s*", str(raw.get("result") or ""))
            if score_match is not None:
                home_score, away_score = (int(value) for value in score_match.groups())
                outcome = "win" if home_score > away_score else "loss" if home_score < away_score else "draw"
                display_score = f"{home_score}-{away_score}"
            elif isinstance(raw.get("is_7dr_win"), bool):
                outcome = "win" if raw["is_7dr_win"] else "loss"
                display_score = outcome.title()
            else:
                continue
            opponent = " ".join(str(raw.get("opponent_clan_name") or "Unknown clan").split())
            opponent_key = opponent.casefold()
            record = opponents.setdefault(
                opponent_key,
                {"name": opponent, "played": 0, "wins": 0, "losses": 0, "draws": 0},
            )
            record["played"] += 1
            record[{"win": "wins", "loss": "losses", "draw": "draws"}[outcome]] += 1
            clan_name = str(raw.get("clan_name") or HOME_CLAN_NAME)
            normalized_clan = re.sub(r"[^a-z0-9]", "", clan_name.casefold())
            allies_clan = str(raw.get("allies_clan") or raw.get("allied_clan") or "")
            axis_clan = str(raw.get("axis_clan") or "")
            clan_is_allies = bool(normalized_clan) and re.sub(
                r"[^a-z0-9]", "", allies_clan.casefold()
            ) == normalized_clan
            clan_is_axis = bool(normalized_clan) and re.sub(
                r"[^a-z0-9]", "", axis_clan.casefold()
            ) == normalized_clan
            side = (
                "allies"
                if clan_is_allies and not clan_is_axis
                else "axis"
                if clan_is_axis and not clan_is_allies
                else "unknown"
            )
            map_name = " ".join(str(raw.get("map_name") or "Unknown").split())
            map_record = maps.setdefault(
                map_name.casefold(),
                {
                    "name": map_name,
                    "played": 0,
                    "wins": 0,
                    "losses": 0,
                    "draws": 0,
                    "allies": 0,
                    "axis": 0,
                    "side_unknown": 0,
                },
            )
            map_record["played"] += 1
            map_record[{"win": "wins", "loss": "losses", "draw": "draws"}[outcome]] += 1
            map_record[{"allies": "allies", "axis": "axis", "unknown": "side_unknown"}[side]] += 1
            map_side_record = map_sides.setdefault(
                (map_name.casefold(), side),
                {
                    "name": map_name,
                    "side": side,
                    "played": 0,
                    "wins": 0,
                    "losses": 0,
                    "draws": 0,
                },
            )
            map_side_record["played"] += 1
            map_side_record[{"win": "wins", "loss": "losses", "draw": "draws"}[outcome]] += 1
            source_map_filename = WAR_DIARY_MAP_IMAGE_FILES.get(map_name, "")
            map_filename = Path(source_map_filename).with_suffix(".webp").name if source_map_filename else ""
            try:
                stats_url = _normalize_stats_link(str(raw.get("stats_link") or "")) or ""
            except ValueError:
                stats_url = ""
            parsed_stats_url = urlparse(stats_url)
            if parsed_stats_url.scheme != "https" or not parsed_stats_url.hostname:
                stats_url = ""
            matches.append(
                {
                    "opponent": opponent,
                    "date": str(raw.get("match_date") or ""),
                    "map": map_name,
                    "midpoint": " ".join(str(raw.get("midpoint_name") or "").split()),
                    "map_image": f"/assets/maps/{quote(map_filename, safe='')}" if map_filename else "",
                    "stats_url": stats_url,
                    "score": display_score,
                    "outcome": outcome,
                    "side": side,
                    "played_as": " ".join(str(raw.get("played_as") or "").split()),
                }
            )

        def date_key(item: dict[str, Any]) -> datetime:
            for date_format in ("%d/%m/%y", "%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y"):
                try:
                    return datetime.strptime(item["date"], date_format)
                except ValueError:
                    continue
            return datetime.min

        matches.sort(key=date_key, reverse=True)
        opponent_rows = sorted(opponents.values(), key=lambda row: (-row["played"], row["name"].casefold()))
        map_rows = sorted(maps.values(), key=lambda row: (-row["played"], row["name"].casefold()))
        for row in map_rows:
            row["win_rate"] = round(row["wins"] / row["played"] * 100, 1)
        side_order = {"axis": 0, "allies": 1, "unknown": 2}
        map_side_rows = sorted(
            map_sides.values(),
            key=lambda row: (
                -maps[row["name"].casefold()]["played"],
                row["name"].casefold(),
                side_order[row["side"]],
            ),
        )
        for row in map_side_rows:
            row["win_rate"] = round(row["wins"] / row["played"] * 100, 1)
        wins = sum(match["outcome"] == "win" for match in matches)
        losses = sum(match["outcome"] == "loss" for match in matches)
        return {
            "summary": {"played": len(matches), "wins": wins, "losses": losses},
            "opponents": opponent_rows,
            "maps": map_rows,
            "map_sides": map_side_rows,
            "recent": matches,
            "kills_leaderboard": cog.get_kills_leaderboard() if callable(getattr(cog, "get_kills_leaderboard", None)) else {"rows": [], "recorded": len(matches), "imported": 0},
            "leaderboard_2027": cog.get_kills_leaderboard(year=2027) if callable(getattr(cog, "get_kills_leaderboard", None)) else {"rows": [], "recorded": 0, "imported": 0},
        }

    @staticmethod
    def _botr_payload(guild) -> dict[str, Any]:
        role = guild.get_role(RAT_OF_THE_WEEK_ROLE_ID)
        if role is None:
            role = next(
                (candidate for candidate in getattr(guild, "roles", ()) if candidate.id == RAT_OF_THE_WEEK_ROLE_ID),
                None,
            )
        holders = sorted(
            (str(member.display_name) for member in getattr(role, "members", ()) if not getattr(member, "bot", False)),
            key=str.casefold,
        )
        return {"role_id": str(RAT_OF_THE_WEEK_ROLE_ID), "holders": holders}

    @staticmethod
    def _read_leaderboards(guild) -> list[dict[str, Any]]:
        from cogs.HLLArmLeaderboard import DB_FILE as ARM_DB_FILE, STATS_ARM, format_seconds_as_hhmmss, is_life_stat
        from cogs.HLLInfLeaderboard import DB_FILE as INF_DB_FILE, STATS, HLLInfLeaderboard

        def guild_member(user_id: object):
            try:
                return guild.get_member(int(user_id))
            except (TypeError, ValueError):
                return None

        def member_name(user_id: object) -> str:
            member = guild_member(user_id)
            return str(member.display_name) if member is not None else "Former member"

        groups: list[dict[str, Any]] = []
        sources = (
            (
                "Infantry & Recon",
                Path(INF_DB_FILE),
                "user_id",
                STATS,
                "SELECT user_id, MAX(value) AS best FROM submissions "
                "WHERE stat = ? AND proof_verified = 1 "
                "GROUP BY user_id ORDER BY best DESC, user_id ASC",
                True,
            ),
            (
                "Armour",
                Path(ARM_DB_FILE),
                "crew_key",
                STATS_ARM,
                "SELECT crew_key, MAX(value) AS best FROM submissions_arm "
                "WHERE stat = ? AND proof_verified = 1 "
                "GROUP BY crew_key ORDER BY best DESC, crew_key ASC LIMIT 3",
                False,
            ),
        )
        for title, path, owner_column, stats, query, filter_infantry_members in sources:
            category = {"title": title, "records": []}
            if not path.is_file():
                groups.append(category)
                continue
            try:
                with sqlite3.connect(path) as database:
                    for stat in stats:
                        rows = database.execute(query, (stat,)).fetchall()
                        leaders = []
                        for owner, value in rows:
                            if owner_column == "crew_key":
                                names = [member_name(user_id) for user_id in str(owner).split(",") if user_id]
                                name = ", ".join(names) or "Former crew"
                                display_value = format_seconds_as_hhmmss(value) if is_life_stat(stat) else str(value)
                            else:
                                member = guild_member(owner)
                                if filter_infantry_members and not HLLInfLeaderboard._is_leaderboard_eligible(member):
                                    continue
                                name = str(member.display_name)
                                display_value = str(value)
                            leaders.append({"name": name, "value": display_value})
                            if len(leaders) == 3:
                                break
                        if leaders:
                            category["records"].append({"stat": stat, "leaders": leaders})
            except sqlite3.Error:
                logger.warning("Could not read %s website leaderboard", title, exc_info=True)
            groups.append(category)
        return groups

    @staticmethod
    def _normalise_server_status(raw: dict[str, Any], fallback_name: str) -> dict[str, Any]:
        if isinstance(raw.get("current_map"), dict):
            current = raw["current_map"]
            upcoming = raw.get("next_map") or {}
            return {
                "available": True,
                "name": raw.get("server_name") or fallback_name,
                "map": current.get("pretty_name") or current.get("id") or "Unknown",
                "players": int(raw["num_allied_players"]) + int(raw["num_axis_players"]),
                "time_remaining_seconds": max(0, int(raw.get("time_remaining") or 0)),
                "next_map": (upcoming.get("pretty_name") or upcoming.get("id") or "")
                            if isinstance(upcoming, dict) else str(upcoming),
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
        raise ValueError("Missing CRCON current map")

    @staticmethod
    def _server_status_channel_ids() -> tuple[int, ...]:
        values = []
        for raw in os.getenv(
            "FRONTLINE_SERVER_STATUS_CHANNEL_IDS",
            DEFAULT_SERVER_STATUS_CHANNEL_IDS,
        ).split(","):
            candidate = raw.strip()
            if not candidate:
                continue
            try:
                channel_id = int(candidate)
            except ValueError:
                logger.warning("Ignoring invalid server-status Discord channel ID %r", candidate)
                continue
            if channel_id > 0 and channel_id not in values:
                values.append(channel_id)
        return tuple(values)

    @staticmethod
    def _discord_media_url(value: object) -> str:
        candidate = str(value or "").strip()
        parsed = urlparse(candidate)
        hostname = (parsed.hostname or "").casefold()
        if parsed.scheme != "https":
            return ""
        if hostname == "cdn.discordapp.com" or hostname == "media.discordapp.net" or hostname.endswith(".discordapp.net"):
            return candidate
        return ""

    @staticmethod
    def _attachment_media_kind(attachment) -> str:
        content_type = str(getattr(attachment, "content_type", "") or "").casefold()
        if content_type.startswith("image/"):
            return "image"
        if content_type.startswith("video/"):
            return "video"
        suffix = Path(str(getattr(attachment, "filename", "") or "")).suffix.casefold()
        if suffix in {".jpg", ".jpeg", ".png", ".gif", ".webp"}:
            return "image"
        if suffix in {".mp4", ".webm", ".mov", ".m4v"}:
            return "video"
        return ""

    @classmethod
    def _highlight_from_message(cls, message, guild_id: int, channel_id: int) -> dict[str, Any] | None:
        media: list[dict[str, Any]] = []
        for attachment in list(getattr(message, "attachments", ()) or ()):
            is_spoiler = getattr(attachment, "is_spoiler", None)
            if callable(is_spoiler) and is_spoiler():
                continue
            kind = cls._attachment_media_kind(attachment)
            if not kind:
                continue
            url = cls._discord_media_url(getattr(attachment, "url", None))
            if not url:
                continue
            media.append(
                {
                    "kind": kind,
                    "url": url,
                    "content_type": str(getattr(attachment, "content_type", "") or "")[:100],
                    "filename": str(getattr(attachment, "filename", "") or "Highlight")[:255],
                    "width": int(getattr(attachment, "width", 0) or 0),
                    "height": int(getattr(attachment, "height", 0) or 0),
                }
            )
            if len(media) >= HIGHLIGHTS_MAX_MEDIA_PER_POST:
                break
        if not media:
            return None

        author = getattr(message, "author", None)
        avatar = getattr(author, "display_avatar", None)
        avatar_url = cls._discord_media_url(getattr(avatar, "url", None))
        created_at = getattr(message, "created_at", None)
        if not isinstance(created_at, datetime):
            created_at = datetime.now(timezone.utc)
        elif created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=timezone.utc)
        message_id = int(getattr(message, "id", 0) or 0)
        jump_url = str(getattr(message, "jump_url", "") or "")
        if not jump_url and message_id:
            jump_url = f"https://discord.com/channels/{guild_id}/{channel_id}/{message_id}"

        caption = str(getattr(message, "clean_content", None) or getattr(message, "content", "") or "").strip()
        return {
            "id": str(message_id),
            "author": str(getattr(author, "display_name", None) or getattr(author, "name", None) or "7DR member")[:80],
            "author_avatar": avatar_url,
            "caption": caption[:800],
            "created_at": created_at.astimezone(timezone.utc).isoformat(),
            "url": jump_url,
            "media": media,
        }

    async def _read_discord_highlights(self) -> list[dict[str, Any]]:
        channel = self.bot.get_channel(HIGHLIGHTS_CHANNEL_ID)
        if channel is None:
            channel = await self.bot.fetch_channel(HIGHLIGHTS_CHANNEL_ID)
        history = getattr(channel, "history", None)
        if not callable(history):
            raise RuntimeError("the configured highlights channel has no message history")

        guild = getattr(channel, "guild", None)
        guild_id = int(getattr(guild, "id", MAIN_GUILD_ID) or MAIN_GUILD_ID)
        posts: list[dict[str, Any]] = []
        async for message in history(limit=HIGHLIGHTS_HISTORY_LIMIT):
            post = self._highlight_from_message(message, guild_id, HIGHLIGHTS_CHANNEL_ID)
            if post is not None:
                posts.append(post)
            if len(posts) >= HIGHLIGHTS_MAX_POSTS:
                break
        return posts

    async def _highlights_payload(self) -> list[dict[str, Any]]:
        cached_at, cached = self._highlights_cache
        if time.monotonic() - cached_at < HIGHLIGHTS_CACHE_SECONDS:
            return cached

        async with self._highlights_lock:
            cached_at, cached = self._highlights_cache
            if time.monotonic() - cached_at < HIGHLIGHTS_CACHE_SECONDS:
                return cached
            try:
                posts = await asyncio.wait_for(self._read_discord_highlights(), timeout=12)
            except Exception as exc:
                logger.warning("Could not read Discord highlights channel %s: %s", HIGHLIGHTS_CHANNEL_ID, exc)
                return cached
            self._highlights_cache = (time.monotonic(), posts)
            return posts

    @classmethod
    def _discord_status_embed(cls, embed, *, content: str, updated_at: datetime) -> dict[str, Any]:
        def bounded(value: object, limit: int) -> str:
            return str(value or "")[:limit]

        image = getattr(embed, "image", None)
        thumbnail = getattr(embed, "thumbnail", None)
        image_url = cls._discord_media_url(getattr(image, "proxy_url", None))
        if not image_url:
            image_url = cls._discord_media_url(getattr(image, "url", None))
        if not image_url:
            image_url = cls._discord_media_url(getattr(thumbnail, "proxy_url", None))
        if not image_url:
            image_url = cls._discord_media_url(getattr(thumbnail, "url", None))

        fields = []
        for field in list(getattr(embed, "fields", ()) or ())[:25]:
            fields.append(
                {
                    "name": bounded(getattr(field, "name", ""), 256),
                    "value": bounded(getattr(field, "value", ""), 1024),
                    "inline": bool(getattr(field, "inline", False)),
                }
            )
        author = getattr(embed, "author", None)
        footer = getattr(embed, "footer", None)
        colour = getattr(getattr(embed, "colour", None), "value", None)
        return {
            "available": True,
            "source": "discord_webhook",
            "name": bounded(getattr(embed, "title", "") or getattr(author, "name", "") or "Server status", 256),
            "content": bounded(content, 2000),
            "description": bounded(getattr(embed, "description", ""), 4096),
            "fields": fields,
            "footer": bounded(getattr(footer, "text", ""), 2048),
            "image_url": image_url,
            "colour": int(colour) if isinstance(colour, int) else None,
            "updated_at": updated_at.astimezone(timezone.utc).isoformat(),
        }

    @staticmethod
    def _live_status_server_id(embed) -> str:
        values = [str(getattr(embed, "description", "") or "")]
        values.extend(str(getattr(field, "value", "") or "") for field in getattr(embed, "fields", ()) or ())
        for value in values:
            match = re.search(r"https://[^\s)>]+/servers/([^/\s?#]+)/live\b", value, re.IGNORECASE)
            if match:
                return match.group(1).casefold()
        return ""

    @classmethod
    def _is_live_status_embed(cls, embed) -> bool:
        title = str(getattr(embed, "title", "") or getattr(getattr(embed, "author", None), "name", "") or "")
        if re.search(r"\b(?:top\s+players|leaderboards?|high\s+scores|player\s+records)\b", title, re.IGNORECASE):
            return False
        values = [str(getattr(embed, "description", "") or "")]
        for field in getattr(embed, "fields", ()) or ():
            values.extend((str(getattr(field, "name", "") or ""), str(getattr(field, "value", "") or "")))
        text = re.sub(r"[*_`]", "", "\n".join(values)).casefold()
        has_players = bool(re.search(r"\b(?:players|player count|total players)\b", text))
        has_map = bool(re.search(r"\b(?:currently playing|current map|match time remaining|time remaining)\b", text))
        return has_players and (has_map or bool(cls._live_status_server_id(embed)))

    @staticmethod
    def _is_public_status(payload: dict[str, Any]) -> bool:
        return bool(re.search(r"\bpublic\b", str(payload.get("name") or ""), re.IGNORECASE))

    async def _discord_server_status_payload(self, channel_ids: tuple[int, ...]) -> list[dict[str, Any]]:
        results: dict[tuple[Any, ...], dict[str, Any]] = {}

        def collect(message) -> None:
            webhook_id = getattr(message, "webhook_id", None)
            if webhook_id is None:
                return
            for embed in getattr(message, "embeds", ()) or ():
                if not self._is_live_status_embed(embed):
                    continue
                server_id = self._live_status_server_id(embed)
                identity = str(getattr(embed, "title", "") or getattr(getattr(embed, "author", None), "name", "") or "server-status").casefold()
                key = ("server", server_id) if server_id else ("webhook", int(webhook_id), identity)
                timestamp = getattr(message, "edited_at", None) or getattr(message, "created_at", None)
                if not isinstance(timestamp, datetime):
                    timestamp = datetime.now(timezone.utc)
                if timestamp.tzinfo is None:
                    timestamp = timestamp.replace(tzinfo=timezone.utc)
                payload = self._discord_status_embed(embed, content=str(getattr(message, "content", "") or ""), updated_at=timestamp)
                payload["server_id"] = server_id
                previous = results.get(key)
                if previous is None or payload["updated_at"] > previous["updated_at"]:
                    results[key] = payload

        for channel_id in channel_ids:
            channel = self.bot.get_channel(channel_id)
            if channel is None:
                try:
                    channel = await self.bot.fetch_channel(channel_id)
                except Exception as exc:
                    logger.warning("Could not access server-status Discord channel %s: %s", channel_id, exc)
                    continue
            history = getattr(channel, "history", None)
            if not callable(history):
                logger.warning("Server-status Discord channel %s has no message history", channel_id)
                continue
            pins = getattr(channel, "pins", None)
            if callable(pins):
                try:
                    for message in await pins():
                        collect(message)
                except Exception as exc:
                    logger.warning("Could not read pinned server status in channel %s: %s", channel_id, exc)
            try:
                async for message in history(limit=SERVER_STATUS_HISTORY_LIMIT):
                    collect(message)
            except Exception as exc:
                logger.warning("Could not read server-status Discord channel %s: %s", channel_id, exc)
        return sorted(results.values(), key=lambda payload: (not self._is_public_status(payload), payload["name"]))

    async def _server_status_payload(self) -> list[dict[str, Any]]:
        cached_at, cached = self._server_status_cache
        if time.monotonic() - cached_at < SERVER_STATUS_CACHE_SECONDS:
            return cached

        async with self._server_status_lock:
            cached_at, cached = self._server_status_cache
            if time.monotonic() - cached_at < SERVER_STATUS_CACHE_SECONDS:
                return cached

            channel_ids = self._server_status_channel_ids()
            webhook_payload = []
            if channel_ids:
                webhook_payload = await self._discord_server_status_payload(channel_ids)
                # Public always comes from CRCON, even if a stale webhook is pinned.
                webhook_payload = [row for row in webhook_payload if not self._is_public_status(row)]

            from config.hll_API_config import get_hll_backend_status
            from hll_API_backend import get_hll_backend_client

            async def fetch(alias: str, label: str) -> dict[str, Any] | None:
                status = get_hll_backend_status(alias)
                if not status.get("panel_url") or not status.get("api_key_present"):
                    return None
                try:
                    raw = await asyncio.wait_for(
                        get_hll_backend_client(alias).get_mapvote_game_state(),
                        timeout=12,
                    )
                    if not isinstance(raw, dict):
                        raise RuntimeError("empty server response")
                    return self._normalise_server_status(raw, label)
                except Exception as exc:
                    logger.warning("Website server status unavailable for %s: %s", alias, exc)
                    return {
                        "available": False,
                        "name": label,
                        "map": "Unknown",
                        "players": None,
                        "time_remaining_seconds": None,
                        "next_map": "",
                        "updated_at": datetime.now(timezone.utc).isoformat(),
                    }

            results = await asyncio.gather(
                fetch("server_2", "7DR Public Server"),
            )
            payload = [result for result in results if result is not None] + webhook_payload
            self._server_status_cache = (time.monotonic(), payload)
            return payload

    async def dashboard(self, _request: web.Request) -> web.Response:
        cached_at, cached_body = self._dashboard_cache
        if cached_body is None or time.monotonic() - cached_at >= DASHBOARD_CACHE_SECONDS:
            async with self._dashboard_cache_lock:
                cached_at, cached_body = self._dashboard_cache
                if cached_body is None or time.monotonic() - cached_at >= DASHBOARD_CACHE_SECONDS:
                    payload = await self._build_dashboard_payload()
                    cached_body = json.dumps(payload).encode("utf-8")
                    self._dashboard_cache = (time.monotonic(), cached_body)

        return web.Response(body=cached_body, content_type="application/json", charset="utf-8")

    async def hll_ratings(self, request: web.Request) -> web.Response:
        """Only serve local snapshots. Opening a tab never calls the upstream API."""
        player = request.query.get("player")
        try:
            if player is not None:
                if player != "clan" and not re.fullmatch(r"[0-9a-f]{24}", player):
                    return web.json_response({"error": "Invalid player selection."}, status=400)
                series = await asyncio.to_thread(hll_ratings.history, player)
                return web.json_response({"history": series})
            board = await asyncio.to_thread(hll_ratings.standings, active_only=True)
            board["warning"] = getattr(self.bot.get_cog("WarDiaryCog"), "ratings_error", None)
            return web.json_response(board)
        except sqlite3.Error:
            logger.exception("Cannot read HLL Records history")
            return web.json_response({"error": "Rating history is temporarily unavailable."}, status=503)

    async def _build_dashboard_payload(self) -> dict[str, Any]:
        guild = self.bot.get_guild(MAIN_GUILD_ID)
        if guild is None:
            raise web.HTTPServiceUnavailable(
                text='{"error":"Discord data is not ready yet"}',
                content_type="application/json",
            )

        rollcall = self.bot.get_cog("RollCallCog")
        trainee = self.bot.get_cog("MultiTraineeTracker")
        if rollcall is None or trainee is None:
            raise web.HTTPServiceUnavailable(
                text='{"error":"Dashboard data providers are unavailable"}',
                content_type="application/json",
            )

        server_status_task = asyncio.create_task(self._server_status_payload())
        highlights_task = asyncio.create_task(self._highlights_payload())
        leaderboards_task = asyncio.create_task(asyncio.to_thread(self._read_leaderboards, guild))

        # The roll-call cog serialises workbook mutations with this lock. Reading under
        # the same lock prevents the API seeing a half-written weekly refresh.
        async with rollcall._lock:
            rollcalls = await asyncio.to_thread(self._rollcall_payload, rollcall, guild)
        trainees = self._trainee_payload(trainee, guild)
        server_status, highlights, leaderboards = await asyncio.gather(
            server_status_task,
            highlights_task,
            leaderboards_task,
        )
        war_diary = self.bot.get_cog("WarDiaryCog")

        return {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "guild": {"name": guild.name},
            "external_links": EXTERNAL_LINKS,
            "server_status": server_status,
            "highlights": highlights,
            "events": self._event_payload(guild),
            "war_diary": self._war_diary_payload(war_diary),
            "leaderboards": leaderboards,
            "botr": self._botr_payload(guild),
            "rollcalls": rollcalls,
            "trainee_tracks": trainees,
        }

    def _rollcall_payload(self, cog, guild) -> list[dict[str, Any]]:
        workbook = cog._load_or_create_workbook()
        result: list[dict[str, Any]] = []

        for cfg in cog.ROLLCALLS if hasattr(cog, "ROLLCALLS") else ():
            # Kept for compatibility if configuration is moved onto the cog later.
            result.append(self._one_rollcall(cog, guild, workbook, cfg))

        if result:
            return result

        # Current cogs keep configuration at module scope.
        from cogs.rollcall import ROLLCALLS

        return [self._one_rollcall(cog, guild, workbook, cfg) for cfg in ROLLCALLS]

    def _one_rollcall(self, cog, guild, workbook, cfg) -> dict[str, Any]:
        ws = cog._get_or_create_sheet(workbook, cfg)
        state = cog._rc_state(cfg.key)
        week = state.get("current_week") or cog._week_label(cog._rollcall_date_for_now())
        status = cog._get_week_status(ws, week)
        expected = cog._expected_members(guild, cfg)
        expected_ids = {member.id for member in expected}

        def display_name(user_id: int, stored: str = "") -> str:
            member = guild.get_member(user_id)
            return member.display_name if member else stored or str(user_id)

        workbook_members: dict[int, str] = {}
        for row in range(2, ws.max_row + 1):
            try:
                user_id = int(str(ws.cell(row=row, column=1).value))
            except (TypeError, ValueError):
                continue
            workbook_members[user_id] = str(ws.cell(row=row, column=2).value or "")

        current_people = []
        for member in expected:
            value = status.get(member.id, "")
            current_people.append(
                {
                    "name": member.display_name,
                    "status": self._normalise_rollcall_status(value),
                }
            )

        headers = cog._sheet_headers(ws)
        week_headers = [header for header in headers[2:] if cog._parse_week_header(header)]
        history = []
        for header in reversed(week_headers[-12:]):
            values = cog._get_week_status(ws, header)
            active_values = [values.get(user_id, "") for user_id in expected_ids]
            history.append(
                {
                    "week": header,
                    "attending": sum(value == "✅" for value in active_values),
                    "partial": sum(value == "🅾️" for value in active_values),
                    "missing": sum(value not in ("✅", "🅾️") for value in active_values),
                }
            )

        report_members = []
        report_user_ids = list(workbook_members)
        report_user_ids.extend(user_id for user_id in expected_ids if user_id not in workbook_members)
        week_statuses = {header: cog._get_week_status(ws, header) for header in week_headers}
        for user_id in report_user_ids:
            member = guild.get_member(user_id)
            is_former = cog._is_former_member(member)
            active, flags = self._rollcall_member_state(user_id, expected_ids, member, is_former)
            rank, rank_order = self._member_rank(None if is_former else member)
            attendance = {
                header: week_statuses[header].get(user_id, "")
                for header in week_headers
            }
            report_members.append(
                {
                    "name": display_name(user_id, workbook_members.get(user_id, "")),
                    "rank": rank,
                    "rank_order": rank_order,
                    "flags": flags,
                    "active": active,
                    "missed_streak": self._missed_rollcall_streak(attendance, week_headers),
                    "attendance": attendance,
                }
            )

        departed_count = sum(not member["active"] for member in report_members)
        attending = sum(person["status"] == "attending" for person in current_people)

        return {
            "key": cfg.key,
            "title": cfg.title,
            "week": week,
            "locked": cog._is_rollcall_locked(state),
            "summary": {
                "total": len(current_people),
                "attending": attending,
                "missing": len(current_people) - attending,
                "rate": round((attending / len(current_people)) * 100) if current_people else 0,
            },
            "members": current_people,
            "history": history,
            "report_columns": week_headers,
            "report_members": report_members,
            "departed_count": departed_count,
        }

    @staticmethod
    def _rollcall_member_state(user_id: int, expected_ids: set[int], member, is_former: bool) -> tuple[bool, list[str]]:
        """Classify current role members separately from retained attendance history."""
        if member is None:
            return False, ["LEFT"]
        if is_former:
            return False, ["FORMER"]
        if user_id not in expected_ids:
            return False, ["ARCHIVED"]
        return True, []

    @staticmethod
    def _member_rank(member) -> tuple[str, int]:
        if member is None:
            return "Former member", len(DEFAULT_RANK_ORDER) + 1

        display_name = " ".join(str(getattr(member, "display_name", "") or "").strip().split())
        if "#" in display_name:
            display_name = display_name.split("#", 1)[0].strip()
        display_name_folded = display_name.casefold()

        # Clan ranks are normally prefixes in Discord display names. Prefer the
        # longest matching variant so "Lt Gen" is not mistaken for "Lt".
        display_matches: list[tuple[int, int, str]] = []
        for order, (code, variants) in enumerate(DEFAULT_RANK_ORDER):
            for variant in variants:
                prefix = variant.casefold().strip()
                if (
                    display_name_folded == prefix
                    or display_name_folded.startswith(prefix + " ")
                    or display_name_folded.startswith(prefix + ".")
                ):
                    display_matches.append((len(prefix), order, code))
        if display_matches:
            _length, order, code = max(display_matches, key=lambda match: match[0])
            return code, order

        # Retain role matching as a fallback for members whose nickname omits rank.
        def normalise(value: str) -> str:
            return re.sub(r"[^a-z0-9]", "", str(value).casefold())

        member_roles = {normalise(role.name) for role in getattr(member, "roles", [])}
        for order, (code, variants) in enumerate(DEFAULT_RANK_ORDER):
            accepted = {normalise(code), *(normalise(variant) for variant in variants)}
            if member_roles & accepted:
                return code, order
        return "Unranked", len(DEFAULT_RANK_ORDER)

    @staticmethod
    def _normalise_rollcall_status(value: str) -> str:
        if value == "✅":
            return "attending"
        if value == "🅾️":
            return "other-rollcall"
        return "missing"

    @staticmethod
    def _missed_rollcall_streak(attendance: dict[str, str], week_headers: list[str]) -> int:
        """Count consecutive explicit misses, starting with the newest roll call."""
        streak = 0
        for header in reversed(week_headers):
            if attendance.get(header) != "❌":
                break
            streak += 1
        return streak

    def _trainee_payload(self, cog, guild) -> list[dict[str, Any]]:
        from cogs.multi_trainee_tracker import BEHIND_AFTER_DAYS, TRACKS

        now = datetime.now(timezone.utc)
        result = []
        for cfg in TRACKS:
            rows = cog._collect_rows(guild, cfg)
            members = []
            for row in rows:
                joined = row["join_date"]
                if joined.tzinfo is None:
                    joined = joined.replace(tzinfo=timezone.utc)
                days = max(0, (now - joined).days)
                behind = joined < now - timedelta(days=BEHIND_AFTER_DAYS)
                members.append(
                    {
                        "name": row["display_name"],
                        "username": row["username"],
                        "joined": joined.date().isoformat(),
                        "review_due": row["plus_14"].date().isoformat(),
                        "days": days,
                        "behind": behind,
                        "checks": row["checks"],
                    }
                )
            result.append(
                {
                    "key": cfg.key,
                    "title": cfg.title,
                    "behind_after_days": BEHIND_AFTER_DAYS,
                    "summary": {
                        "total": len(members),
                        "behind": sum(member["behind"] for member in members),
                        "current": sum(not member["behind"] for member in members),
                    },
                    "check_labels": [label for label, _ in cfg.check_roles],
                    "members": members,
                }
            )
        return result

    async def asset(self, request: web.Request) -> web.StreamResponse:
        filename = request.match_info["filename"]
        if filename == "emblem_7dr.png":
            path = CLAN_EMBLEM_PATH
        elif filename == "website_backg.webp":
            path = WEBSITE_BACKGROUND_PATH
        elif filename in {"app.css", "app.js", "ratings.js", "progress.js", "report.js"}:
            path = FRONTEND_DIR / filename
        else:
            raise web.HTTPNotFound()
        if not path.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(path, headers={"Cache-Control": "no-cache"})

    async def map_asset(self, request: web.Request) -> web.StreamResponse:
        from cogs.wardiary import WAR_DIARY_MAP_IMAGE_FILES

        filename = request.match_info["filename"]
        allowed_filenames = {Path(value).with_suffix(".webp").name for value in WAR_DIARY_MAP_IMAGE_FILES.values()}
        if filename not in allowed_filenames:
            raise web.HTTPNotFound()
        path = MAP_IMAGES_DIR / filename
        if not path.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(path)

    async def index(self, _request: web.Request) -> web.StreamResponse:
        path = FRONTEND_DIR / "index.html"
        if not path.is_file():
            raise web.HTTPNotFound(text="Frontend assets are missing.")
        return web.FileResponse(path)

    async def report_page(self, request: web.Request) -> web.StreamResponse:
        key = request.match_info["key"]
        if request.path.startswith("/rollcalls/"):
            from cogs.rollcall import ROLLCALLS

            valid_keys = {cfg.key for cfg in ROLLCALLS}
        else:
            from cogs.multi_trainee_tracker import TRACKS

            valid_keys = {cfg.key for cfg in TRACKS}
        if key not in valid_keys:
            raise web.HTTPNotFound()

        path = FRONTEND_DIR / "report.html"
        if not path.is_file():
            raise web.HTTPNotFound(text="Report frontend is missing.")
        return web.FileResponse(path)

    def _require_guild_and_cog(self, cog_name: str):
        guild = self.bot.get_guild(MAIN_GUILD_ID)
        cog = self.bot.get_cog(cog_name)
        if guild is None or cog is None:
            raise web.HTTPServiceUnavailable(text="Report data is not ready yet.")
        return guild, cog

    @staticmethod
    def _rollcall_config(key: str):
        from cogs.rollcall import ROLLCALLS

        config = next((cfg for cfg in ROLLCALLS if cfg.key == key), None)
        if config is None:
            raise web.HTTPNotFound()
        return config

    @staticmethod
    def _trainee_config(key: str):
        from cogs.multi_trainee_tracker import TRACKS

        config = next((cfg for cfg in TRACKS if cfg.key == key), None)
        if config is None:
            raise web.HTTPNotFound()
        return config

    async def rollcall_html_export(self, request: web.Request) -> web.Response:
        guild, cog = self._require_guild_and_cog("RollCallCog")
        config = self._rollcall_config(request.match_info["key"])
        async with cog._lock:
            workbook = await asyncio.to_thread(cog._load_or_create_workbook)
            worksheet = cog._get_or_create_sheet(workbook, config)
            state = cog._rc_state(config.key)
            week = state.get("current_week") or cog._week_label(cog._rollcall_date_for_now())
            document = cog._render_html(guild, worksheet, config, highlight_week=week)
        return web.Response(text=document, content_type="text/html", charset="utf-8")

    async def rollcall_excel_export(self, request: web.Request) -> web.Response:
        _guild, cog = self._require_guild_and_cog("RollCallCog")
        config = self._rollcall_config(request.match_info["key"])
        async with cog._lock:
            workbook = await asyncio.to_thread(cog._load_or_create_workbook)
            cog._get_or_create_sheet(workbook, config)
            output = io.BytesIO()
            await asyncio.to_thread(workbook.save, output)
        return self._excel_response(output.getvalue(), "rollcall.xlsx")

    async def trainee_html_export(self, request: web.Request) -> web.Response:
        guild, cog = self._require_guild_and_cog("MultiTraineeTracker")
        config = self._trainee_config(request.match_info["key"])
        rows = cog._collect_rows(guild, config)
        document = cog._render_html(config, rows)
        return web.Response(text=document, content_type="text/html", charset="utf-8")

    async def trainee_excel_export(self, request: web.Request) -> web.Response:
        guild, cog = self._require_guild_and_cog("MultiTraineeTracker")
        config = self._trainee_config(request.match_info["key"])
        rows = cog._collect_rows(guild, config)

        workbook = Workbook()
        worksheet = workbook.active
        worksheet.title = config.title[:31]
        headers = ["Name", "Username", "Join Date", "+14 Days"] + [label for label, _ in config.check_roles]
        worksheet.append(headers)
        for row in rows:
            worksheet.append(
                [
                    safe_spreadsheet_value(row["display_name"]),
                    safe_spreadsheet_value(row["username"]),
                    row["join_date"].date(),
                    row["plus_14"].date(),
                    *("Yes" if row["checks"].get(label) else "No" for label, _ in config.check_roles),
                ]
            )
        worksheet.freeze_panes = "A2"
        worksheet.auto_filter.ref = worksheet.dimensions
        for column in worksheet.columns:
            letter = column[0].column_letter
            worksheet.column_dimensions[letter].width = min(
                42,
                max(12, max(len(str(cell.value or "")) for cell in column) + 2),
            )

        output = io.BytesIO()
        await asyncio.to_thread(workbook.save, output)
        return self._excel_response(output.getvalue(), f"{config.key}_trainee_tracker.xlsx")

    @staticmethod
    def _excel_response(content: bytes, filename: str) -> web.Response:
        return web.Response(
            body=content,
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )


async def setup(bot) -> None:
    service = FrontlineWeb(bot)
    await service.start()
    bot.frontline_web = service


async def teardown(bot) -> None:
    service = getattr(bot, "frontline_web", None)
    if service:
        await service.stop()
        del bot.frontline_web
