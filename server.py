import asyncio
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
from urllib.parse import urlparse

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from focus_service import (
    ALLOWED_FOCUS_DURATIONS,
    MAX_REWARD_PAINT,
    PAINT_PER_MINUTE,
    ROOM_LIGHT_TARGET,
    calc_focus_reward,
    cancel_focus_run,
    complete_focus_run,
    get_current_focus_state,
    get_room_lights,
    start_focus_run,
    ts_to_cn_date,
    ts_to_cn_iso,
)
from limiter import RateLimiterStore, WordFilter

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
DB_PATH = Path(os.environ.get("NIGHTDESK_DB_PATH", str(BASE_DIR / "study.db")))
BLOCKED_WORDS_PATH = BASE_DIR / "blocked_words.txt"
TZ_CN = timezone(timedelta(hours=8))

SESSION_COOKIE_NAME = "nightdesk_session"
SESSION_TTL_SEC = 30 * 86400
WS_TICKET_TTL_SEC = 30.0
WS_MAX_INBOUND_BYTES = 8192

CANVAS_W = 64
CANVAS_H = 40
PIXEL_COOLDOWN_SEC = 2.0

UNIQUE_BRUSH_PALETTE = [
    "#F5B759", "#38BDF8", "#F472B6", "#4ADE80", "#A78BFA", "#FB7185",
    "#22D3EE", "#FDE047", "#FB923C", "#34D399", "#818CF8", "#E879F9",
    "#F87171", "#2DD4BF", "#A3E635", "#60A5FA", "#FBBF24", "#C084FC",
    "#F43F5E", "#10B981", "#0EA5E9", "#EC4899", "#84CC16", "#F97316",
]

ALLOWED_AVATARS = {
    "cat", "capybara", "owl", "shiba", "astronaut", "frog",
    "ghost", "penguin", "koala", "fox", "robot", "panda",
}

PRESET_TRACKS = [
    {"id": "midnight_rhodes", "title": "午夜电钢 · Midnight Rhodes", "bpm": 74, "mood": "温暖柔和"},
    {"id": "rainy_jazz", "title": "雨夜爵士 · Rainy Jazz", "bpm": 68, "mood": "慵懒治愈"},
    {"id": "starlight_piano", "title": "星空琴键 · Starlight Keys", "bpm": 64, "mood": "静谧专注"},
    {"id": "cyber_chill", "title": "赛博缓拍 · Neon Lo-Fi", "bpm": 80, "mood": "微醺律动"},
]

LEVELS = [
    (0, 1, "刚坐下"),
    (30, 2, "渐入佳境"),
    (120, 3, "自习室常客"),
    (300, 4, "图书馆钉子户"),
    (600, 5, "深夜卷王"),
    (1200, 6, "学术传奇"),
]

# Injectable clock for deterministic unit/regression tests
now_fn: Callable[[], float] = time.time
limiter = RateLimiterStore(now_fn=lambda: now_fn())
word_filter = WordFilter(BLOCKED_WORDS_PATH)
scrypt_semaphore = asyncio.Semaphore(2)
ws_tickets: Dict[str, Tuple[int, str, float]] = {}  # ticket -> (user_id, session_token, expires_at)

# Runtime lightweight metrics (no PII/task bodies)
metrics: Dict[str, int] = {
    "ws_connects": 0,
    "ws_disconnects": 0,
    "focus_settle_failures": 0,
    "rate_limited_events": 0,
}


def today_str() -> str:
    return ts_to_cn_date(now_fn())


def now_iso() -> str:
    return ts_to_cn_iso(now_fn())


def hsl_to_hex(h: float, s: float, l: float) -> str:
    c = (1 - abs(2 * l - 1)) * s
    x = c * (1 - abs(((h / 60.0) % 2) - 1))
    m = l - c / 2
    if h < 60:
        r, g, b = c, x, 0
    elif h < 120:
        r, g, b = x, c, 0
    elif h < 180:
        r, g, b = 0, c, x
    elif h < 240:
        r, g, b = 0, x, c
    elif h < 300:
        r, g, b = x, 0, c
    else:
        r, g, b = c, 0, x
    return "#{:02X}{:02X}{:02X}".format(
        int(round((r + m) * 255)),
        int(round((g + m) * 255)),
        int(round((b + m) * 255)),
    )


def allocate_unique_color(conn: sqlite3.Connection) -> str:
    used = {
        r["brush_color"].upper()
        for r in conn.execute("SELECT brush_color FROM users WHERE brush_color != ''").fetchall()
        if r["brush_color"]
    }
    for color in UNIQUE_BRUSH_PALETTE:
        if color.upper() not in used:
            return color.upper()
    idx = len(used)
    for step in range(360):
        hue = ((idx + step) * 137.508) % 360.0
        candidate = hsl_to_hex(hue, 0.82, 0.62)
        if candidate not in used:
            return candidate
    return "#F5B759"


def get_level_info(total_minutes: int) -> Dict[str, Any]:
    current = LEVELS[0]
    next_lvl = None
    for idx, item in enumerate(LEVELS):
        if total_minutes >= item[0]:
            current = item
            next_lvl = LEVELS[idx + 1] if idx + 1 < len(LEVELS) else None
    return {
        "level": current[1],
        "title": current[2],
        "current_min": total_minutes,
        "floor_min": current[0],
        "next_min": next_lvl[0] if next_lvl else current[0],
        "next_title": next_lvl[2] if next_lvl else "已达满级",
    }


def hash_password(password: str, salt: Optional[bytes] = None) -> str:
    if salt is None:
        salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32)
    return f"{salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        salt_hex, hash_hex = stored.split("$", 1)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(hash_hex)
        actual = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32)
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


async def run_scrypt_limited(fn: Callable[..., Any], *args: Any) -> Any:
    try:
        await asyncio.wait_for(scrypt_semaphore.acquire(), timeout=1.5)
    except asyncio.TimeoutError:
        metrics["rate_limited_events"] += 1
        raise HTTPException(
            status_code=429,
            detail="当前登录/注册人数较多，请稍后 2 秒再试",
            headers={"Retry-After": "2"},
        )
    try:
        return await asyncio.to_thread(fn, *args)
    finally:
        scrypt_semaphore.release()


def get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH), timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute("PRAGMA busy_timeout=8000;")
    return conn


def run_db(fn: Callable[[sqlite3.Connection], Any]) -> Any:
    conn = get_db()
    try:
        return fn(conn)
    finally:
        conn.close()


async def db_call(fn: Callable[[sqlite3.Connection], Any]) -> Any:
    return await asyncio.to_thread(run_db, fn)


def _table_columns(conn: sqlite3.Connection, table: str) -> Set[str]:
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def init_db() -> None:
    conn = get_db()
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        with conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT UNIQUE NOT NULL,
                    password_hash TEXT NOT NULL,
                    nickname TEXT NOT NULL,
                    avatar TEXT NOT NULL DEFAULT 'cat',
                    bio TEXT NOT NULL DEFAULT '今天也要好好专注！',
                    total_focus_minutes INTEGER NOT NULL DEFAULT 0,
                    total_sessions INTEGER NOT NULL DEFAULT 0,
                    likes_received INTEGER NOT NULL DEFAULT 0,
                    coffees_received INTEGER NOT NULL DEFAULT 0,
                    paint_charges INTEGER NOT NULL DEFAULT 30,
                    pixels_placed INTEGER NOT NULL DEFAULT 0,
                    brush_color TEXT NOT NULL DEFAULT '',
                    is_admin INTEGER NOT NULL DEFAULT 0,
                    last_free_pixel_ts REAL NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS sessions (
                    token TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    expires_at REAL NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS rooms (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    description TEXT NOT NULL,
                    theme TEXT NOT NULL DEFAULT 'night',
                    password_hash TEXT NOT NULL DEFAULT '',
                    is_hidden INTEGER NOT NULL DEFAULT 0,
                    protect_mode INTEGER NOT NULL DEFAULT 0,
                    created_by INTEGER,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS room_access (
                    room_id TEXT NOT NULL,
                    user_id INTEGER NOT NULL,
                    granted_at TEXT NOT NULL,
                    PRIMARY KEY (room_id, user_id),
                    FOREIGN KEY (room_id) REFERENCES rooms(id) ON DELETE CASCADE,
                    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS focus_runs (
                    id TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    room_id TEXT NOT NULL,
                    task TEXT NOT NULL DEFAULT '',
                    minutes INTEGER NOT NULL,
                    started_at REAL NOT NULL,
                    ends_at REAL NOT NULL,
                    status TEXT NOT NULL DEFAULT 'running',
                    reward INTEGER NOT NULL DEFAULT 0,
                    date_str TEXT NOT NULL,
                    completed_at TEXT,
                    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS focus_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    room_id TEXT NOT NULL,
                    minutes INTEGER NOT NULL,
                    task TEXT NOT NULL DEFAULT '',
                    date_str TEXT NOT NULL,
                    completed_at TEXT NOT NULL,
                    run_id TEXT,
                    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    room_id TEXT NOT NULL,
                    user_id INTEGER,
                    nickname TEXT NOT NULL,
                    avatar TEXT NOT NULL DEFAULT 'cat',
                    content TEXT NOT NULL,
                    msg_type TEXT NOT NULL DEFAULT 'chat',
                    color TEXT NOT NULL DEFAULT '#FFFFFF',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS pixels (
                    room_id TEXT NOT NULL,
                    x INTEGER NOT NULL,
                    y INTEGER NOT NULL,
                    color TEXT NOT NULL,
                    user_id INTEGER,
                    nickname TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (room_id, x, y)
                );

                CREATE TABLE IF NOT EXISTS invite_codes (
                    code TEXT PRIMARY KEY,
                    created_by INTEGER,
                    max_uses INTEGER NOT NULL DEFAULT 20,
                    used_count INTEGER NOT NULL DEFAULT 0,
                    revoked INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS room_mutes (
                    room_id TEXT NOT NULL,
                    user_id INTEGER NOT NULL,
                    muted_until REAL NOT NULL,
                    PRIMARY KEY (room_id, user_id)
                );

                CREATE TABLE IF NOT EXISTS user_blocks (
                    blocker_id INTEGER NOT NULL,
                    blocked_id INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (blocker_id, blocked_id),
                    FOREIGN KEY (blocker_id) REFERENCES users(id) ON DELETE CASCADE,
                    FOREIGN KEY (blocked_id) REFERENCES users(id) ON DELETE CASCADE
                );
                """
            )

            # Explicit, repeatable schema migrations checking existing columns first
            user_cols = _table_columns(conn, "users")
            for col, ddl in [
                ("paint_charges", "INTEGER NOT NULL DEFAULT 30"),
                ("pixels_placed", "INTEGER NOT NULL DEFAULT 0"),
                ("brush_color", "TEXT NOT NULL DEFAULT ''"),
                ("is_admin", "INTEGER NOT NULL DEFAULT 0"),
                ("last_free_pixel_ts", "REAL NOT NULL DEFAULT 0"),
            ]:
                if col not in user_cols:
                    conn.execute(f"ALTER TABLE users ADD COLUMN {col} {ddl}")

            session_cols = _table_columns(conn, "sessions")
            if "expires_at" not in session_cols:
                conn.execute("ALTER TABLE sessions ADD COLUMN expires_at REAL NOT NULL DEFAULT 0")
                conn.execute("UPDATE sessions SET expires_at = ? WHERE expires_at = 0", (now_fn() + SESSION_TTL_SEC,))

            room_cols = _table_columns(conn, "rooms")
            for col, ddl in [
                ("password_hash", "TEXT NOT NULL DEFAULT ''"),
                ("is_hidden", "INTEGER NOT NULL DEFAULT 0"),
                ("protect_mode", "INTEGER NOT NULL DEFAULT 0"),
            ]:
                if col not in room_cols:
                    conn.execute(f"ALTER TABLE rooms ADD COLUMN {col} {ddl}")

            log_cols = _table_columns(conn, "focus_logs")
            if "run_id" not in log_cols:
                conn.execute("ALTER TABLE focus_logs ADD COLUMN run_id TEXT")

            # Indexes for focus_runs uniqueness, room lights, stats, and chat queries
            conn.executescript(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS idx_focus_runs_one_running
                    ON focus_runs(user_id) WHERE status = 'running';
                CREATE UNIQUE INDEX IF NOT EXISTS idx_focus_logs_run_id
                    ON focus_logs(run_id) WHERE run_id IS NOT NULL;
                CREATE INDEX IF NOT EXISTS idx_focus_user_date
                    ON focus_logs(user_id, date_str);
                CREATE INDEX IF NOT EXISTS idx_focus_room_date
                    ON focus_logs(room_id, date_str, user_id);
                CREATE INDEX IF NOT EXISTS idx_messages_room_id
                    ON messages(room_id, id);
                """
            )

            # Assign unique brush colors to any legacy users without one
            missing_color = conn.execute(
                "SELECT id FROM users WHERE brush_color IS NULL OR brush_color = '' ORDER BY id ASC"
            ).fetchall()
            for row in missing_color:
                conn.execute("UPDATE users SET brush_color = ? WHERE id = ?", (allocate_unique_color(conn), row["id"]))

            # Explicit admin designation via env NIGHTDESK_ADMINS (no implicit id=1 escalation)
            explicit_admins = [
                u.strip() for u in os.environ.get("NIGHTDESK_ADMINS", "").split(",") if u.strip()
            ]
            for uname in explicit_admins:
                conn.execute("UPDATE users SET is_admin = 1 WHERE username = ?", (uname,))

            default_rooms = [
                ("midnight", "🌙 深夜卷王房", "安静沉浸，和大家一起把今晚的进度条拉满", "night"),
                ("lofi", "☕ 摸鱼听歌房", "放点 Lo-Fi 轻音乐，边听歌边涂鸦写作业", "cafe"),
                ("finals", "📚 期末急救室", "高数大物英语速通，互相递咖啡监督不摆烂", "neon"),
            ]
            for rid, name, desc, theme in default_rooms:
                conn.execute(
                    "INSERT OR IGNORE INTO rooms (id, name, description, theme, created_by, created_at) VALUES (?, ?, ?, ?, NULL, ?)",
                    (rid, name, desc, theme, now_iso()),
                )
    finally:
        conn.close()


def fetch_user_profile(conn: sqlite3.Connection, user_id: int) -> Optional[Dict[str, Any]]:
    row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    if not row:
        return None
    today_row = conn.execute(
        "SELECT COALESCE(SUM(minutes), 0) AS today_min FROM focus_logs WHERE user_id = ? AND date_str = ?",
        (user_id, today_str()),
    ).fetchone()
    today_min = int(today_row["today_min"]) if today_row else 0
    total_min = int(row["total_focus_minutes"])
    return {
        "id": int(row["id"]),
        "username": row["username"],
        "nickname": row["nickname"],
        "avatar": row["avatar"],
        "bio": row["bio"],
        "total_focus_minutes": total_min,
        "today_focus_minutes": today_min,
        "total_sessions": int(row["total_sessions"]),
        "likes_received": int(row["likes_received"]),
        "coffees_received": int(row["coffees_received"]),
        "paint_charges": int(row["paint_charges"]),
        "pixels_placed": int(row["pixels_placed"]),
        "brush_color": row["brush_color"] or "#F5B759",
        "is_admin": bool(row["is_admin"]),
        "level_info": get_level_info(total_min),
        "created_at": row["created_at"],
    }


def fetch_leaderboard(conn: sqlite3.Connection) -> Dict[str, List[Dict[str, Any]]]:
    tday = today_str()
    today_rows = conn.execute(
        """
        SELECT u.id, u.nickname, u.avatar, u.total_focus_minutes, u.likes_received, u.coffees_received,
               COALESCE(SUM(f.minutes), 0) AS today_minutes
        FROM users u
        LEFT JOIN focus_logs f ON f.user_id = u.id AND f.date_str = ?
        GROUP BY u.id
        HAVING today_minutes > 0
        ORDER BY today_minutes DESC, u.total_focus_minutes DESC
        LIMIT 20
        """,
        (tday,),
    ).fetchall()

    all_rows = conn.execute(
        """
        SELECT id, nickname, avatar, total_focus_minutes, likes_received, coffees_received, total_sessions, pixels_placed
        FROM users
        ORDER BY total_focus_minutes DESC, pixels_placed DESC, id ASC
        LIMIT 20
        """
    ).fetchall()

    artist_rows = conn.execute(
        """
        SELECT id, nickname, avatar, total_focus_minutes, pixels_placed, coffees_received
        FROM users
        WHERE pixels_placed > 0
        ORDER BY pixels_placed DESC, id ASC
        LIMIT 20
        """
    ).fetchall()

    return {
        "today": [
            {
                "id": int(r["id"]),
                "nickname": r["nickname"],
                "avatar": r["avatar"],
                "minutes": int(r["today_minutes"]),
                "likes": int(r["likes_received"]),
                "coffees": int(r["coffees_received"]),
                "level_info": get_level_info(int(r["total_focus_minutes"])),
            }
            for r in today_rows
        ],
        "all_time": [
            {
                "id": int(r["id"]),
                "nickname": r["nickname"],
                "avatar": r["avatar"],
                "minutes": int(r["total_focus_minutes"]),
                "sessions": int(r["total_sessions"]),
                "likes": int(r["likes_received"]),
                "coffees": int(r["coffees_received"]),
                "pixels": int(r["pixels_placed"]),
                "level_info": get_level_info(int(r["total_focus_minutes"])),
            }
            for r in all_rows
        ],
        "artists": [
            {
                "id": int(r["id"]),
                "nickname": r["nickname"],
                "avatar": r["avatar"],
                "pixels": int(r["pixels_placed"]),
                "coffees": int(r["coffees_received"]),
                "level_info": get_level_info(int(r["total_focus_minutes"])),
            }
            for r in artist_rows
        ],
    }


def fetch_recent_messages(conn: sqlite3.Connection, room_id: str, limit: int = 40) -> List[Dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT id, room_id, user_id, nickname, avatar, content, msg_type, color, created_at
        FROM messages
        WHERE room_id = ?
        ORDER BY id DESC
        LIMIT ?
        """,
        (room_id, limit),
    ).fetchall()
    return [dict(r) for r in reversed(rows)]


def fetch_room_pixels(conn: sqlite3.Connection, room_id: str) -> List[Dict[str, Any]]:
    rows = conn.execute(
        "SELECT x, y, color, user_id, nickname, updated_at FROM pixels WHERE room_id = ?",
        (room_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def fetch_blocked_ids(conn: sqlite3.Connection, user_id: int) -> List[int]:
    rows = conn.execute("SELECT blocked_id FROM user_blocks WHERE blocker_id = ?", (user_id,)).fetchall()
    return [int(r["blocked_id"]) for r in rows]


def get_client_ip(request: Request) -> str:
    peer = request.client.host if request.client else "127.0.0.1"
    if peer in {"127.0.0.1", "::1"}:
        xff = request.headers.get("x-forwarded-for", "").strip()
        if xff:
            return xff.split(",")[0].strip()
        xri = request.headers.get("x-real-ip", "").strip()
        if xri:
            return xri
    return peer


def is_https_request(request: Request) -> bool:
    if request.url.scheme == "https":
        return True
    peer = request.client.host if request.client else ""
    if peer in {"127.0.0.1", "::1"}:
        return request.headers.get("x-forwarded-proto", "").lower() == "https"
    return False


def check_csrf_for_cookie(request: Request) -> None:
    """Enforce same-origin check when request authenticates via cookie."""
    if request.headers.get("authorization", "").startswith("Bearer "):
        return
    if SESSION_COOKIE_NAME not in request.cookies:
        return
    origin = request.headers.get("origin")
    referer = request.headers.get("referer")
    host = request.headers.get("host", "")
    if origin:
        parsed = urlparse(origin)
        if parsed.netloc and host and parsed.netloc != host:
            raise HTTPException(status_code=403, detail="CSRF 来源校验失败")
    elif referer:
        parsed = urlparse(referer)
        if parsed.netloc and host and parsed.netloc != host:
            raise HTTPException(status_code=403, detail="CSRF 来源校验失败")
    elif request.headers.get("x-requested-with") != "NightDesk":
        raise HTTPException(status_code=403, detail="缺少安全请求头")


def set_session_cookie(response: Response, request: Request, token: str) -> None:
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=SESSION_TTL_SEC,
        httponly=True,
        samesite="lax",
        secure=is_https_request(request),
        path="/",
    )


def extract_session_token(request: Request, authorization: Optional[str]) -> Optional[str]:
    if authorization and authorization.startswith("Bearer "):
        return authorization[7:].strip()
    cookie_tok = request.cookies.get(SESSION_COOKIE_NAME)
    if cookie_tok:
        return cookie_tok.strip()
    return None


def get_user_by_token_sync(conn: sqlite3.Connection, token: Optional[str]) -> Optional[Dict[str, Any]]:
    if not token:
        return None
    row = conn.execute("SELECT user_id, expires_at FROM sessions WHERE token = ?", (token,)).fetchone()
    if not row:
        return None
    exp = float(row["expires_at"] or 0)
    if exp > 0 and now_fn() > exp:
        with conn:
            conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
        return None
    return fetch_user_profile(conn, int(row["user_id"]))


def user_can_enter_room(conn: sqlite3.Connection, room_row: sqlite3.Row, user: Dict[str, Any]) -> bool:
    if not room_row["password_hash"]:
        return True
    if user.get("is_admin"):
        return True
    if room_row["created_by"] and int(room_row["created_by"]) == int(user["id"]):
        return True
    granted = conn.execute(
        "SELECT 1 FROM room_access WHERE room_id = ? AND user_id = ?",
        (room_row["id"], user["id"]),
    ).fetchone()
    return granted is not None


class RegisterReq(BaseModel):
    username: str = Field(..., min_length=2, max_length=20)
    password: str = Field(..., min_length=4, max_length=64)
    nickname: Optional[str] = Field(None, max_length=20)
    avatar: str = Field("cat")
    bio: Optional[str] = Field("今天也要好好专注！", max_length=60)
    invite_code: Optional[str] = Field("", max_length=32)


class LoginReq(BaseModel):
    username: str = Field(..., min_length=2, max_length=20)
    password: str = Field(..., min_length=4, max_length=64)


class UpdateProfileReq(BaseModel):
    nickname: Optional[str] = Field(None, min_length=1, max_length=20)
    avatar: Optional[str] = None
    bio: Optional[str] = Field(None, max_length=60)


class CreateRoomReq(BaseModel):
    name: str = Field(..., min_length=2, max_length=24)
    description: str = Field("一起来学习听歌涂鸦摸鱼吧！", max_length=80)
    theme: str = Field("night")
    password: Optional[str] = Field("", max_length=32)
    is_hidden: bool = Field(False)
    protect_mode: bool = Field(False)


class UnlockRoomReq(BaseModel):
    password: str = Field(..., min_length=1, max_length=32)


class ChangeRoomPasswordReq(BaseModel):
    password: Optional[str] = Field("", max_length=32)


class MuteUserReq(BaseModel):
    user_id: int
    minutes: int = Field(10, ge=1, le=1440)


class StartFocusReq(BaseModel):
    room_id: str
    minutes: int
    task: Optional[str] = Field("", max_length=40)


class CompleteFocusReq(BaseModel):
    run_id: str = Field(..., min_length=4, max_length=64)


class CancelFocusReq(BaseModel):
    run_id: Optional[str] = None


class CreateInviteReq(BaseModel):
    max_uses: int = Field(20, ge=1, le=500)


class ConnectionInfo:
    def __init__(self, conn_id: str, ws: WebSocket, user: Dict[str, Any], seat_index: int, session_token: str = ""):
        self.conn_id = conn_id
        self.ws = ws
        self.session_token = session_token
        self.user_id = user["id"]
        self.username = user["username"]
        self.nickname = user["nickname"]
        self.avatar = user["avatar"]
        self.bio = user["bio"]
        self.total_focus_minutes = user["total_focus_minutes"]
        self.today_focus_minutes = user["today_focus_minutes"]
        self.likes_received = user["likes_received"]
        self.coffees_received = user["coffees_received"]
        self.paint_charges = user["paint_charges"]
        self.pixels_placed = user["pixels_placed"]
        self.brush_color = user["brush_color"]
        self.level_info = user["level_info"]
        self.seat_index = seat_index
        self.status = "idle"
        self.task = ""
        self.timer_end_ts: Optional[float] = None
        self.timer_duration_min: int = 0
        self.focus_room_id: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "conn_id": self.conn_id,
            "user_id": self.user_id,
            "nickname": self.nickname,
            "avatar": self.avatar,
            "bio": self.bio,
            "total_focus_minutes": self.total_focus_minutes,
            "today_focus_minutes": self.today_focus_minutes,
            "likes_received": self.likes_received,
            "coffees_received": self.coffees_received,
            "paint_charges": self.paint_charges,
            "pixels_placed": self.pixels_placed,
            "brush_color": self.brush_color,
            "level_info": self.level_info,
            "seat_index": self.seat_index,
            "status": self.status,
            "task": self.task,
            "timer_end_ts": self.timer_end_ts,
            "timer_duration_min": self.timer_duration_min,
        }


class RoomManager:
    def __init__(self) -> None:
        self.rooms: Dict[str, Dict[str, ConnectionInfo]] = {}
        self.music: Dict[str, Dict[str, Any]] = {}

    def get_music(self, room_id: str) -> Dict[str, Any]:
        if room_id not in self.music:
            default_idx = {"midnight": 0, "lofi": 1, "finals": 3}.get(room_id, 0)
            preset = PRESET_TRACKS[default_idx]
            self.music[room_id] = {
                "mode": "synth",
                "track_id": preset["id"],
                "track_title": preset["title"],
                "audio_url": "",
                "is_playing": True,
                "started_at": now_fn(),
                "paused_offset": 0.0,
                "dj_nickname": "系统电台",
            }
        return self.music[room_id]

    def _allocate_seat(self, room_id: str, user_id: int) -> int:
        members = self.rooms.get(room_id, {})
        for m in members.values():
            if m.user_id == user_id:
                return m.seat_index
        used = {m.seat_index for m in members.values()}
        i = 0
        while i in used:
            i += 1
        return i

    async def connect(
        self,
        room_id: str,
        ws: WebSocket,
        user: Dict[str, Any],
        session_token: str = "",
        active_run: Optional[Dict[str, Any]] = None,
    ) -> ConnectionInfo:
        await ws.accept()
        metrics["ws_connects"] += 1
        if room_id not in self.rooms:
            self.rooms[room_id] = {}
        stale_ids = [cid for cid, m in self.rooms[room_id].items() if m.user_id == user["id"]]
        seat_index = self._allocate_seat(room_id, user["id"])
        for cid in stale_ids:
            old = self.rooms[room_id].pop(cid, None)
            if old:
                try:
                    await old.ws.close(code=4001, reason="Replaced by new tab")
                except Exception:
                    pass
        conn_id = secrets.token_hex(8)
        info = ConnectionInfo(conn_id, ws, user, seat_index, session_token=session_token)
        # Restore visible focus badge ONLY in the run's origin room
        if active_run and active_run["room_id"] == room_id and active_run["status"] == "running":
            info.status = "focusing"
            info.task = active_run["task"]
            info.timer_end_ts = active_run["ends_at"]
            info.timer_duration_min = active_run["minutes"]
            info.focus_room_id = room_id
        self.rooms[room_id][conn_id] = info
        return info

    def disconnect(self, room_id: str, conn_id: str) -> Optional[ConnectionInfo]:
        members = self.rooms.get(room_id)
        if not members:
            return None
        removed = members.pop(conn_id, None)
        if removed:
            metrics["ws_disconnects"] += 1
        return removed

    def is_user_online_in_room(self, room_id: str, user_id: int) -> bool:
        return any(m.user_id == user_id for m in self.rooms.get(room_id, {}).values())

    def get_members_list(self, room_id: str) -> List[Dict[str, Any]]:
        members = self.rooms.get(room_id, {})
        return sorted((m.to_dict() for m in members.values()), key=lambda x: x["seat_index"])

    def online_count(self, room_id: str) -> int:
        return len(self.rooms.get(room_id, {}))

    async def broadcast(self, room_id: str, payload: Dict[str, Any]) -> None:
        members = list(self.rooms.get(room_id, {}).values())
        if not members:
            return
        text = json.dumps(payload, ensure_ascii=False)
        dead: List[str] = []

        async def _send_one(m: ConnectionInfo) -> None:
            try:
                await asyncio.wait_for(m.ws.send_text(text), timeout=3.0)
            except Exception:
                dead.append(m.conn_id)

        await asyncio.gather(*(_send_one(m) for m in members))
        for cid in dead:
            self.disconnect(room_id, cid)

    async def send_to_user_in_room(self, room_id: str, user_id: int, payload: Dict[str, Any]) -> None:
        text = json.dumps(payload, ensure_ascii=False)
        for m in list(self.rooms.get(room_id, {}).values()):
            if m.user_id == user_id:
                try:
                    await asyncio.wait_for(m.ws.send_text(text), timeout=3.0)
                except Exception:
                    pass

    async def close_session_connections(self, session_token: str) -> None:
        if not session_token:
            return
        for room_id, members in list(self.rooms.items()):
            for cid, m in list(members.items()):
                if m.session_token == session_token:
                    members.pop(cid, None)
                    try:
                        await m.ws.close(code=4401, reason="Session revoked")
                    except Exception:
                        pass

    async def close_non_owner_connections(self, room_id: str, creator_id: Optional[int]) -> None:
        members = self.rooms.get(room_id, {})
        for cid, m in list(members.items()):
            if creator_id and m.user_id == creator_id:
                continue
            members.pop(cid, None)
            try:
                await m.ws.close(code=4403, reason="Room password changed")
            except Exception:
                pass

    async def update_user_focus_seat(
        self,
        user_id: int,
        origin_room_id: str,
        status: str,
        task: str = "",
        ends_at: Optional[float] = None,
        duration_min: int = 0,
    ) -> None:
        members = self.rooms.get(origin_room_id, {})
        changed = False
        for m in members.values():
            if m.user_id == user_id:
                m.status = status
                m.task = task
                m.timer_end_ts = ends_at
                m.timer_duration_min = duration_min
                m.focus_room_id = origin_room_id if status == "focusing" else None
                changed = True
        if changed:
            await self.broadcast(origin_room_id, {"type": "members_sync", "members": self.get_members_list(origin_room_id)})

    async def sync_user_profile_everywhere(self, user: Dict[str, Any]) -> None:
        for room_id, members in list(self.rooms.items()):
            changed = False
            for m in members.values():
                if m.user_id == user["id"]:
                    m.nickname = user["nickname"]
                    m.avatar = user["avatar"]
                    m.bio = user["bio"]
                    m.total_focus_minutes = user["total_focus_minutes"]
                    m.today_focus_minutes = user["today_focus_minutes"]
                    m.likes_received = user["likes_received"]
                    m.coffees_received = user["coffees_received"]
                    m.paint_charges = user["paint_charges"]
                    m.pixels_placed = user["pixels_placed"]
                    m.brush_color = user["brush_color"]
                    m.level_info = user["level_info"]
                    changed = True
            if changed:
                await self.broadcast(room_id, {"type": "members_sync", "members": self.get_members_list(room_id)})


manager = RoomManager()
app = FastAPI(title="夜航自习室 · NightDesk")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
def on_startup() -> None:
    init_db()


async def require_user(
    request: Request,
    authorization: Optional[str] = Header(None),
) -> Dict[str, Any]:
    token = extract_session_token(request, authorization)
    user = await db_call(lambda c: get_user_by_token_sync(c, token))
    if not user:
        raise HTTPException(status_code=401, detail="请先登录账号")
    return user


async def optional_user(
    request: Request,
    authorization: Optional[str] = Header(None),
) -> Optional[Dict[str, Any]]:
    token = extract_session_token(request, authorization)
    if not token:
        return None
    return await db_call(lambda c: get_user_by_token_sync(c, token))


async def require_admin(user: Dict[str, Any] = Depends(require_user)) -> Dict[str, Any]:
    if not user.get("is_admin"):
        raise HTTPException(status_code=403, detail="仅管理员可访问后台")
    return user


@app.post("/api/register")
async def register(req: RegisterReq, request: Request, response: Response) -> Dict[str, Any]:
    username = req.username.strip()
    if not re.match(r"^[A-Za-z0-9_\u4e00-\u9fa5]{2,20}$", username):
        raise HTTPException(status_code=400, detail="用户名仅支持2-20位中英文、数字或下划线")
    avatar = req.avatar if req.avatar in ALLOWED_AVATARS else "cat"
    nickname = (req.nickname or username).strip()[:20] or username
    bio = (req.bio or "今天也要好好专注！").strip()[:60]
    if word_filter.contains_blocked(nickname) or word_filter.contains_blocked(bio):
        raise HTTPException(status_code=400, detail="昵称或签名包含不支持的词汇，请修改后重试")

    client_ip = get_client_ip(request)
    invite = (req.invite_code or "").strip()

    # Validate invite code first; valid invite code bypasses shared-IP hourly limit
    has_valid_invite = False
    if invite:
        def _chk_inv(c: sqlite3.Connection) -> bool:
            r = c.execute(
                "SELECT code, max_uses, used_count, revoked FROM invite_codes WHERE code = ?",
                (invite,),
            ).fetchone()
            return bool(r and not r["revoked"] and int(r["used_count"]) < int(r["max_uses"]))

        has_valid_invite = await db_call(_chk_inv)
        if not has_valid_invite:
            raise HTTPException(status_code=400, detail="邀请码无效或已过期")

    if not has_valid_invite:
        ok, retry_after = limiter.check_sliding_window(f"reg:{client_ip}", limit=10, window_sec=3600)
        if not ok:
            metrics["rate_limited_events"] += 1
            raise HTTPException(
                status_code=429,
                detail=f"当前网络注册过于频繁，请稍后再试（或向房主索取邀请码）",
                headers={"Retry-After": str(int(max(1, retry_after)))},
            )

    pw_hash = await run_scrypt_limited(hash_password, req.password)

    def _insert_user(conn: sqlite3.Connection) -> Dict[str, Any]:
        exists = conn.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone()
        if exists:
            raise HTTPException(status_code=400, detail="这个用户名已经被注册啦，换一个吧")
        brush_color = allocate_unique_color(conn)
        explicit_admins = {u.strip() for u in os.environ.get("NIGHTDESK_ADMINS", "").split(",") if u.strip()}
        is_admin = 1 if username in explicit_admins else 0
        token = secrets.token_urlsafe(32)
        exp = now_fn() + SESSION_TTL_SEC
        with conn:
            if has_valid_invite:
                conn.execute(
                    "UPDATE invite_codes SET used_count = used_count + 1 WHERE code = ?",
                    (invite,),
                )
            cur = conn.execute(
                """
                INSERT INTO users (username, password_hash, nickname, avatar, bio, paint_charges, brush_color, is_admin, created_at)
                VALUES (?, ?, ?, ?, ?, 30, ?, ?, ?)
                """,
                (username, pw_hash, nickname, avatar, bio, brush_color, is_admin, now_iso()),
            )
            user_id = int(cur.lastrowid)
            conn.execute(
                "INSERT INTO sessions (token, user_id, expires_at, created_at) VALUES (?, ?, ?, ?)",
                (token, user_id, exp, now_iso()),
            )
        return {"token": token, "user": fetch_user_profile(conn, user_id)}

    result = await db_call(_insert_user)
    set_session_cookie(response, request, result["token"])
    return result


@app.post("/api/login")
async def login(req: LoginReq, request: Request, response: Response) -> Dict[str, Any]:
    username = req.username.strip()
    client_ip = get_client_ip(request)
    fail_key = f"login:{username.lower()}:{client_ip}"

    # Check progressive backoff BEFORE running scrypt
    ok, wait_sec = limiter.check_backoff(fail_key)
    if not ok:
        metrics["rate_limited_events"] += 1
        raise HTTPException(
            status_code=429,
            detail=f"登录尝试过多，请 {int(max(1, wait_sec))} 秒后再试",
            headers={"Retry-After": str(int(max(1, wait_sec)))},
        )

    row = await db_call(
        lambda c: c.execute("SELECT id, password_hash FROM users WHERE username = ?", (username,)).fetchone()
    )
    if not row:
        limiter.record_failure(fail_key)
        raise HTTPException(status_code=400, detail="用户名或密码不正确")

    valid = await run_scrypt_limited(verify_password, req.password, row["password_hash"])
    if not valid:
        limiter.record_failure(fail_key)
        raise HTTPException(status_code=400, detail="用户名或密码不正确")

    limiter.reset_failures(fail_key)

    def _create_session(conn: sqlite3.Connection) -> Dict[str, Any]:
        token = secrets.token_urlsafe(32)
        exp = now_fn() + SESSION_TTL_SEC
        with conn:
            conn.execute(
                "INSERT INTO sessions (token, user_id, expires_at, created_at) VALUES (?, ?, ?, ?)",
                (token, int(row["id"]), exp, now_iso()),
            )
        return {"token": token, "user": fetch_user_profile(conn, int(row["id"]))}

    result = await db_call(_create_session)
    set_session_cookie(response, request, result["token"])
    return result


@app.post("/api/logout")
async def logout(request: Request, response: Response, authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    check_csrf_for_cookie(request)
    token = extract_session_token(request, authorization)
    if token:
        await db_call(lambda c: c.execute("DELETE FROM sessions WHERE token = ?", (token,)) and c.commit())
        await manager.close_session_connections(token)
    response.delete_cookie(SESSION_COOKIE_NAME, path="/")
    return {"ok": True}


@app.post("/api/ws-ticket")
async def create_ws_ticket(
    request: Request,
    authorization: Optional[str] = Header(None),
    user: Dict[str, Any] = Depends(require_user),
) -> Dict[str, Any]:
    check_csrf_for_cookie(request)
    now_ts = now_fn()
    # Clean expired tickets
    for k in [tk for tk, (_, _, exp) in ws_tickets.items() if exp <= now_ts]:
        ws_tickets.pop(k, None)
    ticket = secrets.token_urlsafe(24)
    session_token = extract_session_token(request, authorization) or ""
    ws_tickets[ticket] = (int(user["id"]), session_token, now_ts + WS_TICKET_TTL_SEC)
    return {"ticket": ticket, "expires_in": int(WS_TICKET_TTL_SEC)}


@app.get("/api/me")
async def get_me(user: Dict[str, Any] = Depends(require_user)) -> Dict[str, Any]:
    def _load(conn: sqlite3.Connection) -> Dict[str, Any]:
        logs = conn.execute(
            """
            SELECT f.id, f.minutes, f.task, f.completed_at, r.name AS room_name
            FROM focus_logs f
            LEFT JOIN rooms r ON r.id = f.room_id
            WHERE f.user_id = ?
            ORDER BY f.id DESC
            LIMIT 15
            """,
            (user["id"],),
        ).fetchall()
        focus_state = get_current_focus_state(conn, user["id"], now_fn=now_fn)
        blocked_ids = fetch_blocked_ids(conn, user["id"])
        return {
            "user": user,
            "recent_logs": [dict(r) for r in logs],
            "focus": focus_state,
            "blocked_ids": blocked_ids,
        }

    return await db_call(_load)


@app.put("/api/me")
async def update_me(
    req: UpdateProfileReq,
    request: Request,
    user: Dict[str, Any] = Depends(require_user),
) -> Dict[str, Any]:
    check_csrf_for_cookie(request)
    nickname = req.nickname.strip()[:20] if req.nickname is not None else user["nickname"]
    if not nickname:
        raise HTTPException(status_code=400, detail="昵称不能为空")
    avatar = req.avatar if (req.avatar and req.avatar in ALLOWED_AVATARS) else user["avatar"]
    bio = req.bio.strip()[:60] if req.bio is not None else user["bio"]
    if word_filter.contains_blocked(nickname) or word_filter.contains_blocked(bio):
        raise HTTPException(status_code=400, detail="昵称或签名包含不支持的词汇")

    def _upd(conn: sqlite3.Connection) -> Optional[Dict[str, Any]]:
        with conn:
            conn.execute(
                "UPDATE users SET nickname = ?, avatar = ?, bio = ? WHERE id = ?",
                (nickname, avatar, bio, user["id"]),
            )
        return fetch_user_profile(conn, int(user["id"]))

    updated = await db_call(_upd)
    if updated:
        await manager.sync_user_profile_everywhere(updated)
    return {"user": updated}


@app.get("/api/rooms")
async def list_rooms(user: Optional[Dict[str, Any]] = Depends(optional_user)) -> Dict[str, Any]:
    def _list(conn: sqlite3.Connection) -> Dict[str, Any]:
        rows = conn.execute(
            "SELECT id, name, description, theme, password_hash, is_hidden, protect_mode, created_by, created_at FROM rooms WHERE is_hidden = 0 ORDER BY rowid ASC"
        ).fetchall()
        rooms = []
        for r in rows:
            rooms.append(
                {
                    "id": r["id"],
                    "name": r["name"],
                    "description": r["description"],
                    "theme": r["theme"],
                    "has_password": bool(r["password_hash"]),
                    "is_hidden": bool(r["is_hidden"]),
                    "protect_mode": bool(r["protect_mode"]),
                    "created_by": r["created_by"],
                    "unlocked": user_can_enter_room(conn, r, user) if user else (not bool(r["password_hash"])),
                    "created_at": r["created_at"],
                    "online_count": manager.online_count(r["id"]),
                    "music_title": manager.get_music(r["id"])["track_title"],
                }
            )
        return {"rooms": rooms, "presets": PRESET_TRACKS}

    return await db_call(_list)


@app.get("/api/rooms/{room_id}/info")
async def get_room_info(room_id: str, user: Optional[Dict[str, Any]] = Depends(optional_user)) -> Dict[str, Any]:
    def _info(conn: sqlite3.Connection) -> Dict[str, Any]:
        r = conn.execute(
            "SELECT id, name, description, theme, password_hash, is_hidden, protect_mode, created_by, created_at FROM rooms WHERE id = ?",
            (room_id,),
        ).fetchone()
        if not r:
            raise HTTPException(status_code=404, detail="这个房间不存在或已被删除")
        return {
            "room": {
                "id": r["id"],
                "name": r["name"],
                "description": r["description"],
                "theme": r["theme"],
                "has_password": bool(r["password_hash"]),
                "is_hidden": bool(r["is_hidden"]),
                "protect_mode": bool(r["protect_mode"]),
                "created_by": r["created_by"],
                "unlocked": user_can_enter_room(conn, r, user) if user else (not bool(r["password_hash"])),
                "online_count": manager.online_count(r["id"]),
                "music_title": manager.get_music(r["id"])["track_title"],
            }
        }

    return await db_call(_info)


@app.get("/api/rooms/{room_id}/lights")
async def api_room_lights(room_id: str, user: Dict[str, Any] = Depends(require_user)) -> Dict[str, Any]:
    def _lights(conn: sqlite3.Connection) -> Dict[str, Any]:
        r = conn.execute(
            "SELECT id, password_hash, created_by FROM rooms WHERE id = ?", (room_id,)
        ).fetchone()
        if not r:
            raise HTTPException(status_code=404, detail="房间不存在")
        if not user_can_enter_room(conn, r, user):
            raise HTTPException(status_code=403, detail="无权查看该房间亮灯进度")
        return {"room_lights": get_room_lights(conn, room_id, now_fn()), "server_time": now_fn()}

    return await db_call(_lights)


@app.post("/api/rooms/{room_id}/unlock")
async def unlock_room(
    room_id: str,
    req: UnlockRoomReq,
    request: Request,
    user: Dict[str, Any] = Depends(require_user),
) -> Dict[str, Any]:
    check_csrf_for_cookie(request)
    fail_key = f"unlock:{user['id']}:{room_id}"
    ok, wait_sec = limiter.check_backoff(fail_key)
    if not ok:
        metrics["rate_limited_events"] += 1
        raise HTTPException(
            status_code=429,
            detail=f"密码尝试过多，请 {int(max(1, wait_sec))} 秒后再试",
            headers={"Retry-After": str(int(max(1, wait_sec)))},
        )

    r = await db_call(lambda c: c.execute("SELECT id, password_hash FROM rooms WHERE id = ?", (room_id,)).fetchone())
    if not r:
        raise HTTPException(status_code=404, detail="房间不存在")

    if r["password_hash"]:
        valid = await run_scrypt_limited(verify_password, req.password, r["password_hash"])
        if not valid:
            limiter.record_failure(fail_key)
            raise HTTPException(status_code=403, detail="房间密码不对哦，再确认一下")

    limiter.reset_failures(fail_key)
    await db_call(
        lambda c: (
            c.execute(
                "INSERT OR IGNORE INTO room_access (room_id, user_id, granted_at) VALUES (?, ?, ?)",
                (room_id, user["id"], now_iso()),
            ),
            c.commit(),
        )
    )
    return {"ok": True}


@app.put("/api/rooms/{room_id}/password")
async def change_room_password(
    room_id: str,
    req: ChangeRoomPasswordReq,
    request: Request,
    user: Dict[str, Any] = Depends(require_user),
) -> Dict[str, Any]:
    check_csrf_for_cookie(request)
    r = await db_call(lambda c: c.execute("SELECT id, created_by FROM rooms WHERE id = ?", (room_id,)).fetchone())
    if not r:
        raise HTTPException(status_code=404, detail="房间不存在")
    if not user.get("is_admin") and r["created_by"] != user["id"]:
        raise HTTPException(status_code=403, detail="只有房主或管理员可以修改房间密码")

    raw_pwd = (req.password or "").strip()
    pwd_hash = await run_scrypt_limited(hash_password, raw_pwd) if raw_pwd else ""

    def _update_pwd(conn: sqlite3.Connection) -> None:
        with conn:
            conn.execute("UPDATE rooms SET password_hash = ? WHERE id = ?", (pwd_hash, room_id))
            conn.execute("DELETE FROM room_access WHERE room_id = ? AND user_id != ?", (room_id, user["id"]))

    await db_call(_update_pwd)
    if pwd_hash:
        await manager.broadcast(room_id, {"type": "notice", "detail": "🔒 房主已更新房间密码，其他成员需重新验证"})
        await manager.close_non_owner_connections(room_id, r["created_by"])
    return {"ok": True, "has_password": bool(pwd_hash)}


@app.post("/api/rooms/{room_id}/mute")
async def mute_user_in_room(
    room_id: str,
    req: MuteUserReq,
    request: Request,
    user: Dict[str, Any] = Depends(require_user),
) -> Dict[str, Any]:
    check_csrf_for_cookie(request)
    r = await db_call(lambda c: c.execute("SELECT id, created_by FROM rooms WHERE id = ?", (room_id,)).fetchone())
    if not r:
        raise HTTPException(status_code=404, detail="房间不存在")
    if not user.get("is_admin") and r["created_by"] != user["id"]:
        raise HTTPException(status_code=403, detail="只有房主或管理员可以禁言成员")
    if req.user_id == user["id"]:
        raise HTTPException(status_code=400, detail="不能禁言自己")

    until = now_fn() + req.minutes * 60.0
    await db_call(
        lambda c: (
            c.execute(
                "INSERT INTO room_mutes (room_id, user_id, muted_until) VALUES (?, ?, ?) ON CONFLICT(room_id, user_id) DO UPDATE SET muted_until = excluded.muted_until",
                (room_id, req.user_id, until),
            ),
            c.commit(),
        )
    )
    return {"ok": True, "muted_until": until}


@app.post("/api/rooms")
async def create_room(
    req: CreateRoomReq,
    request: Request,
    user: Dict[str, Any] = Depends(require_user),
) -> Dict[str, Any]:
    check_csrf_for_cookie(request)
    name = req.name.strip()[:24]
    desc = req.description.strip()[:80] or "一起来学习听歌涂鸦摸鱼吧！"
    if word_filter.contains_blocked(name) or word_filter.contains_blocked(desc):
        raise HTTPException(status_code=400, detail="房间名称或简介包含不支持的词汇")
    theme = req.theme if req.theme in {"night", "cafe", "neon"} else "night"
    raw_pwd = (req.password or "").strip()
    pwd_hash = await run_scrypt_limited(hash_password, raw_pwd) if raw_pwd else ""
    is_hidden = 1 if req.is_hidden else 0
    protect_mode = 1 if req.protect_mode else 0
    room_id = "room_" + secrets.token_hex(4)

    def _create(conn: sqlite3.Connection) -> Dict[str, Any]:
        count = conn.execute("SELECT COUNT(*) AS c FROM rooms").fetchone()["c"]
        if count >= 50:
            raise HTTPException(status_code=400, detail="自习室数量已达上限（50间）")
        with conn:
            conn.execute(
                """
                INSERT INTO rooms (id, name, description, theme, password_hash, is_hidden, protect_mode, created_by, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (room_id, name, desc, theme, pwd_hash, is_hidden, protect_mode, user["id"], now_iso()),
            )
            conn.execute(
                "INSERT OR IGNORE INTO room_access (room_id, user_id, granted_at) VALUES (?, ?, ?)",
                (room_id, user["id"], now_iso()),
            )
        return {
            "room": {
                "id": room_id,
                "name": name,
                "description": desc,
                "theme": theme,
                "has_password": bool(pwd_hash),
                "is_hidden": bool(is_hidden),
                "protect_mode": bool(protect_mode),
                "created_by": user["id"],
                "unlocked": True,
                "online_count": 0,
                "music_title": manager.get_music(room_id)["track_title"],
            }
        }

    return await db_call(_create)


# ---- Focus Run REST Endpoints (Reliable Persistence & Recovery) ----

@app.get("/api/focus/current")
async def api_focus_current(user: Dict[str, Any] = Depends(require_user)) -> Dict[str, Any]:
    return await db_call(lambda c: get_current_focus_state(c, user["id"], now_fn=now_fn))


@app.post("/api/focus/start")
async def api_focus_start(
    req: StartFocusReq,
    request: Request,
    user: Dict[str, Any] = Depends(require_user),
) -> Dict[str, Any]:
    check_csrf_for_cookie(request)
    if req.minutes not in ALLOWED_FOCUS_DURATIONS:
        raise HTTPException(status_code=400, detail="专注时长仅支持 1 / 25 / 45 / 60 分钟")

    def _start(conn: sqlite3.Connection) -> Dict[str, Any]:
        r = conn.execute("SELECT id, password_hash, created_by FROM rooms WHERE id = ?", (req.room_id,)).fetchone()
        if not r:
            raise HTTPException(status_code=404, detail="房间不存在")
        if not user_can_enter_room(conn, r, user):
            raise HTTPException(status_code=403, detail="无权在该房间开始专注")
        return start_focus_run(conn, user["id"], req.room_id, req.minutes, req.task or "", now_fn=now_fn)

    try:
        res = await db_call(_start)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    run = res["run"]
    await manager.update_user_focus_seat(
        user["id"], run["room_id"], "focusing", run["task"], run["ends_at"], run["minutes"]
    )
    return res


@app.post("/api/focus/cancel")
async def api_focus_cancel(
    req: CancelFocusReq,
    request: Request,
    user: Dict[str, Any] = Depends(require_user),
) -> Dict[str, Any]:
    check_csrf_for_cookie(request)
    current = await db_call(lambda c: get_current_focus_state(c, user["id"], now_fn=now_fn))
    origin_room = current["running_run"]["room_id"] if current["running_run"] else None
    res = await db_call(lambda c: cancel_focus_run(c, user["id"], req.run_id, now_fn=now_fn))
    if origin_room:
        await manager.update_user_focus_seat(user["id"], origin_room, "idle", "", None, 0)
    return res


@app.post("/api/focus/complete")
async def api_focus_complete(
    req: CompleteFocusReq,
    request: Request,
    user: Dict[str, Any] = Depends(require_user),
) -> Dict[str, Any]:
    check_csrf_for_cookie(request)

    def _settle(conn: sqlite3.Connection) -> Tuple[str, Dict[str, Any]]:
        status, payload = complete_focus_run(conn, user["id"], req.run_id, now_fn=now_fn)
        if status in {"settled", "already_settled"}:
            payload["user"] = fetch_user_profile(conn, user["id"])
            if status == "settled":
                payload["leaderboard"] = fetch_leaderboard(conn)
        return status, payload

    status, payload = await db_call(_settle)
    if status == "not_found":
        metrics["focus_settle_failures"] += 1
        raise HTTPException(status_code=404, detail=payload["detail"])
    if status in {"invalid_state", "too_early"}:
        metrics["focus_settle_failures"] += 1
        return JSONResponse(status_code=409, content={"status": status, **payload})

    if status == "settled":
        updated_user = payload.get("user")
        origin_room = payload["room_id"]
        if updated_user:
            await manager.sync_user_profile_everywhere(updated_user)
        await manager.update_user_focus_seat(user["id"], origin_room, "idle", "", None, 0)
        if payload.get("room_exists"):
            await manager.broadcast(
                origin_room,
                {
                    "type": "focus_completed",
                    "user_id": user["id"],
                    "user": updated_user,
                    "leaderboard": payload.get("leaderboard"),
                    "message": payload.get("message"),
                    "room_lights": payload.get("room_lights"),
                },
            )
    return {"status": status, **payload}


# ---- Personal Block List ----

@app.post("/api/blocks/{target_id}")
async def block_user(target_id: int, request: Request, user: Dict[str, Any] = Depends(require_user)) -> Dict[str, Any]:
    check_csrf_for_cookie(request)
    if target_id == user["id"]:
        raise HTTPException(status_code=400, detail="不能屏蔽自己")
    await db_call(
        lambda c: (
            c.execute(
                "INSERT OR IGNORE INTO user_blocks (blocker_id, blocked_id, created_at) VALUES (?, ?, ?)",
                (user["id"], target_id, now_iso()),
            ),
            c.commit(),
        )
    )
    return {"ok": True, "blocked_ids": await db_call(lambda c: fetch_blocked_ids(c, user["id"]))}


@app.delete("/api/blocks/{target_id}")
async def unblock_user(target_id: int, request: Request, user: Dict[str, Any] = Depends(require_user)) -> Dict[str, Any]:
    check_csrf_for_cookie(request)
    await db_call(
        lambda c: (
            c.execute("DELETE FROM user_blocks WHERE blocker_id = ? AND blocked_id = ?", (user["id"], target_id)),
            c.commit(),
        )
    )
    return {"ok": True, "blocked_ids": await db_call(lambda c: fetch_blocked_ids(c, user["id"]))}


# ---- Admin Endpoints ----

@app.get("/api/admin/overview")
async def admin_overview(admin: Dict[str, Any] = Depends(require_admin)) -> Dict[str, Any]:
    def _ov(conn: sqlite3.Connection) -> Dict[str, Any]:
        room_rows = conn.execute(
            """
            SELECT r.id, r.name, r.description, r.theme, r.password_hash, r.is_hidden, r.protect_mode, r.created_at,
                   u.nickname AS creator_name,
                   (SELECT COUNT(*) FROM pixels p WHERE p.room_id = r.id) AS pixel_count
            FROM rooms r
            LEFT JOIN users u ON u.id = r.created_by
            ORDER BY r.rowid ASC
            """
        ).fetchall()
        rooms = [
            {
                "id": r["id"],
                "name": r["name"],
                "description": r["description"],
                "theme": r["theme"],
                "has_password": bool(r["password_hash"]),
                "is_hidden": bool(r["is_hidden"]),
                "protect_mode": bool(r["protect_mode"]),
                "creator_name": r["creator_name"] or "系统默认",
                "pixel_count": int(r["pixel_count"]),
                "online_count": manager.online_count(r["id"]),
                "created_at": r["created_at"],
                "is_default": r["id"] in {"midnight", "lofi", "finals"},
            }
            for r in room_rows
        ]
        user_rows = conn.execute(
            """
            SELECT id, username, nickname, avatar, brush_color, total_focus_minutes, pixels_placed, is_admin, created_at
            FROM users
            ORDER BY id ASC
            """
        ).fetchall()
        invites = conn.execute(
            "SELECT code, max_uses, used_count, revoked, created_at FROM invite_codes ORDER BY created_at DESC LIMIT 15"
        ).fetchall()
        return {
            "rooms": rooms,
            "users": [dict(u) for u in user_rows],
            "invites": [dict(i) for i in invites],
            "metrics": dict(metrics),
        }

    return await db_call(_ov)


@app.post("/api/admin/invites")
async def admin_create_invite(
    req: CreateInviteReq,
    request: Request,
    admin: Dict[str, Any] = Depends(require_admin),
) -> Dict[str, Any]:
    check_csrf_for_cookie(request)
    code = "ND-" + secrets.token_hex(3).upper()
    await db_call(
        lambda c: (
            c.execute(
                "INSERT INTO invite_codes (code, created_by, max_uses, used_count, revoked, created_at) VALUES (?, ?, ?, 0, 0, ?)",
                (code, admin["id"], req.max_uses, now_iso()),
            ),
            c.commit(),
        )
    )
    return {"code": code, "max_uses": req.max_uses}


@app.delete("/api/admin/invites/{code}")
async def admin_revoke_invite(
    code: str,
    request: Request,
    admin: Dict[str, Any] = Depends(require_admin),
) -> Dict[str, Any]:
    check_csrf_for_cookie(request)
    await db_call(lambda c: (c.execute("UPDATE invite_codes SET revoked = 1 WHERE code = ?", (code,)), c.commit()))
    return {"ok": True}


@app.delete("/api/admin/messages/{msg_id}")
async def admin_delete_message(
    msg_id: int,
    request: Request,
    admin: Dict[str, Any] = Depends(require_admin),
) -> Dict[str, Any]:
    check_csrf_for_cookie(request)

    def _del(conn: sqlite3.Connection) -> Optional[str]:
        row = conn.execute("SELECT room_id FROM messages WHERE id = ?", (msg_id,)).fetchone()
        if not row:
            return None
        with conn:
            conn.execute("DELETE FROM messages WHERE id = ?", (msg_id,))
        return row["room_id"]

    room_id = await db_call(_del)
    if room_id:
        await manager.broadcast(room_id, {"type": "message_deleted", "message_id": msg_id})
    return {"ok": True}


@app.delete("/api/admin/rooms/{room_id}")
async def admin_delete_room(
    room_id: str,
    request: Request,
    admin: Dict[str, Any] = Depends(require_admin),
) -> Dict[str, Any]:
    check_csrf_for_cookie(request)
    if room_id in {"midnight", "lofi", "finals"}:
        raise HTTPException(status_code=400, detail="系统默认房间不能删除哦")

    def _del_room(conn: sqlite3.Connection) -> None:
        with conn:
            conn.execute("DELETE FROM pixels WHERE room_id = ?", (room_id,))
            conn.execute("DELETE FROM messages WHERE room_id = ?", (room_id,))
            conn.execute("DELETE FROM room_mutes WHERE room_id = ?", (room_id,))
            conn.execute("DELETE FROM rooms WHERE id = ?", (room_id,))

    await db_call(_del_room)
    members = list(manager.rooms.pop(room_id, {}).values())
    for m in members:
        try:
            await m.ws.close(code=4404, reason="Room deleted")
        except Exception:
            pass
    return {"ok": True}


@app.get("/api/leaderboard")
async def get_leaderboard() -> Dict[str, Any]:
    return await db_call(fetch_leaderboard)


# ---- Atomic Pixel Write Transaction ----

def apply_pixel_tx(
    conn: sqlite3.Connection,
    room_id: str,
    user_id: int,
    x: int,
    y: int,
    is_erase: bool,
) -> Tuple[str, Dict[str, Any]]:
    now_ts = now_fn()
    with conn:
        user_row = conn.execute(
            "SELECT nickname, brush_color, paint_charges, pixels_placed, last_free_pixel_ts FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
        if not user_row:
            return "error", {"detail": "用户不存在"}

        room_row = conn.execute("SELECT protect_mode FROM rooms WHERE id = ?", (room_id,)).fetchone()
        if not room_row:
            return "error", {"detail": "房间不存在"}

        paint_color = (user_row["brush_color"] or "#F5B759").upper()
        nickname = user_row["nickname"]
        charges = int(user_row["paint_charges"])
        placed = int(user_row["pixels_placed"])
        last_free_ts = float(user_row["last_free_pixel_ts"] or 0.0)
        protect_mode = bool(room_row["protect_mode"])

        existing = conn.execute(
            "SELECT color, user_id, nickname, updated_at FROM pixels WHERE room_id = ? AND x = ? AND y = ?",
            (room_id, x, y),
        ).fetchone()

        if is_erase:
            if not existing:
                return "noop", {"paint_charges": charges, "pixels_placed": placed}
            if existing["user_id"] != user_id:
                return "error", {"detail": f"这格是「{existing['nickname']}」画的，只能擦除你自己画的像素哦！"}
            ts = now_iso()
            conn.execute("DELETE FROM pixels WHERE room_id = ? AND x = ? AND y = ?", (room_id, x, y))
            return "updated", {
                "pixel": {"x": x, "y": y, "color": "", "user_id": None, "nickname": "", "updated_at": ts},
                "paint_charges": charges,
                "pixels_placed": placed,
                "used_charge": False,
            }

        # Repainting own pixel with same color -> no-op, zero deduction, zero score increment!
        if existing and existing["user_id"] == user_id and (existing["color"] or "").upper() == paint_color:
            return "noop", {
                "pixel": {
                    "x": x,
                    "y": y,
                    "color": existing["color"],
                    "user_id": existing["user_id"],
                    "nickname": existing["nickname"],
                    "updated_at": existing["updated_at"],
                },
                "paint_charges": charges,
                "pixels_placed": placed,
            }

        # Collaborative protection mode: prevent overwriting another user's pixel
        if protect_mode and existing and existing["user_id"] and existing["user_id"] != user_id:
            return "error", {"detail": f"本房间开启了协作保护，不能覆盖「{existing['nickname']}」已画的格子哦"}

        elapsed = now_ts - last_free_ts
        use_charge = False
        if elapsed < PIXEL_COOLDOWN_SEC:
            if charges > 0:
                use_charge = True
            else:
                return "cooldown", {"retry_after": round(PIXEL_COOLDOWN_SEC - elapsed, 2)}

        if use_charge:
            cur = conn.execute(
                "UPDATE users SET paint_charges = paint_charges - 1, pixels_placed = pixels_placed + 1 WHERE id = ? AND paint_charges > 0",
                (user_id,),
            )
            if cur.rowcount == 0:
                return "cooldown", {"retry_after": round(max(0.1, PIXEL_COOLDOWN_SEC - elapsed), 2)}
            new_charges = charges - 1
        else:
            conn.execute(
                "UPDATE users SET last_free_pixel_ts = ?, pixels_placed = pixels_placed + 1 WHERE id = ?",
                (now_ts, user_id),
            )
            new_charges = charges

        ts = now_iso()
        conn.execute(
            """
            INSERT INTO pixels (room_id, x, y, color, user_id, nickname, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(room_id, x, y) DO UPDATE SET
                color = excluded.color,
                user_id = excluded.user_id,
                nickname = excluded.nickname,
                updated_at = excluded.updated_at
            """,
            (room_id, x, y, paint_color, user_id, nickname, ts),
        )
        return "updated", {
            "pixel": {
                "x": x,
                "y": y,
                "color": paint_color,
                "user_id": user_id,
                "nickname": nickname,
                "updated_at": ts,
            },
            "paint_charges": new_charges,
            "pixels_placed": placed + 1,
            "used_charge": use_charge,
        }


# ---- WebSocket Room Hub ----

@app.websocket("/ws/{room_id}")
async def websocket_room(
    ws: WebSocket,
    room_id: str,
    ticket: Optional[str] = Query(None),
    token: Optional[str] = Query(None),
):
    # Verify Origin matches host if Origin header is present
    origin = ws.headers.get("origin")
    host = ws.headers.get("host", "")
    if origin and host:
        parsed = urlparse(origin)
        if parsed.netloc and parsed.netloc != host:
            await ws.close(code=4403, reason="Origin rejected")
            return

    user: Optional[Dict[str, Any]] = None
    session_token = ""

    if ticket:
        entry = ws_tickets.pop(ticket, None)
        if entry and entry[2] > now_fn():
            uid, session_token, _ = entry
            user = await db_call(lambda c: fetch_user_profile(c, uid))
    if not user:
        cookie_tok = ws.cookies.get(SESSION_COOKIE_NAME)
        fallback_tok = cookie_tok or token
        if fallback_tok:
            session_token = fallback_tok
            user = await db_call(lambda c: get_user_by_token_sync(c, fallback_tok))

    if not user:
        await ws.close(code=4401, reason="Unauthorized")
        return

    def _load_room_init(conn: sqlite3.Connection) -> Tuple[Optional[str], Dict[str, Any]]:
        room_row = conn.execute(
            "SELECT id, name, description, theme, password_hash, is_hidden, protect_mode, created_by FROM rooms WHERE id = ?",
            (room_id,),
        ).fetchone()
        if not room_row:
            return "not_found", {}
        if not user_can_enter_room(conn, room_row, user):
            return "forbidden", {}
        focus_state = get_current_focus_state(conn, user["id"], now_fn=now_fn)
        return None, {
            "room": {
                "id": room_row["id"],
                "name": room_row["name"],
                "description": room_row["description"],
                "theme": room_row["theme"],
                "has_password": bool(room_row["password_hash"]),
                "is_hidden": bool(room_row["is_hidden"]),
                "protect_mode": bool(room_row["protect_mode"]),
                "created_by": room_row["created_by"],
            },
            "messages": fetch_recent_messages(conn, room_id, limit=40),
            "leaderboard": fetch_leaderboard(conn),
            "pixels": fetch_room_pixels(conn, room_id),
            "room_lights": get_room_lights(conn, room_id, now_fn()),
            "focus": focus_state,
            "blocked_ids": fetch_blocked_ids(conn, user["id"]),
        }

    err, init_data = await db_call(_load_room_init)
    if err == "not_found":
        await ws.close(code=4404, reason="Room not found")
        return
    if err == "forbidden":
        await ws.close(code=4403, reason="Password required")
        return

    member = await manager.connect(
        room_id,
        ws,
        user,
        session_token=session_token,
        active_run=init_data["focus"]["running_run"],
    )
    try:
        await ws.send_text(
            json.dumps(
                {
                    "type": "init",
                    "room": init_data["room"],
                    "self_conn_id": member.conn_id,
                    "members": manager.get_members_list(room_id),
                    "music": manager.get_music(room_id),
                    "server_time": now_fn(),
                    "messages": init_data["messages"],
                    "leaderboard": init_data["leaderboard"],
                    "presets": PRESET_TRACKS,
                    "room_lights": init_data["room_lights"],
                    "focus": init_data["focus"],
                    "blocked_ids": init_data["blocked_ids"],
                    "rules": {
                        "max_reward_paint": MAX_REWARD_PAINT,
                        "paint_per_minute": PAINT_PER_MINUTE,
                        "light_target": ROOM_LIGHT_TARGET,
                    },
                    "canvas": {
                        "width": CANVAS_W,
                        "height": CANVAS_H,
                        "cooldown_sec": PIXEL_COOLDOWN_SEC,
                        "protect_mode": init_data["room"]["protect_mode"],
                        "pixels": init_data["pixels"],
                    },
                },
                ensure_ascii=False,
            )
        )
        await manager.broadcast(
            room_id,
            {
                "type": "members_sync",
                "members": manager.get_members_list(room_id),
                "notice": f"✨ {member.nickname} 拎着书包坐进了自习室",
            },
        )

        while True:
            raw = await ws.receive_text()
            if len(raw.encode("utf-8")) > WS_MAX_INBOUND_BYTES:
                metrics["rate_limited_events"] += 1
                await ws.send_text(json.dumps({"type": "rate_limit", "detail": "单条消息过大（超过 8 KiB）"}, ensure_ascii=False))
                continue

            try:
                data = json.loads(raw)
            except Exception:
                continue
            if not isinstance(data, dict):
                continue

            action = data.get("type")
            if action == "ping":
                await ws.send_text(
                    json.dumps(
                        {"type": "pong", "client_ts": data.get("client_ts"), "server_time": now_fn()}
                    )
                )
                continue

            if action == "status_update":
                # Only allow updating idle / break display; focusing runs go through start_focus!
                status = data.get("status", "idle")
                if status not in {"idle", "break"}:
                    continue
                member.status = status
                member.task = str(data.get("task", ""))[:28].strip()
                if status == "break":
                    dur = max(1, min(30, int(data.get("duration_min", 5) or 5)))
                    member.timer_duration_min = dur
                    member.timer_end_ts = now_fn() + dur * 60
                else:
                    member.timer_duration_min = 0
                    member.timer_end_ts = None
                await manager.broadcast(room_id, {"type": "members_sync", "members": manager.get_members_list(room_id)})

            elif action == "start_focus":
                try:
                    minutes = int(data.get("minutes", 25))
                except Exception:
                    continue
                task = str(data.get("task", "")).strip()[:40]
                try:
                    res = await db_call(lambda c: start_focus_run(c, member.user_id, room_id, minutes, task, now_fn=now_fn))
                except ValueError as exc:
                    await ws.send_text(json.dumps({"type": "focus_error", "detail": str(exc)}, ensure_ascii=False))
                    continue
                run = res["run"]
                await ws.send_text(json.dumps({"type": "focus_started", **res}, ensure_ascii=False))
                await manager.update_user_focus_seat(
                    member.user_id, run["room_id"], "focusing", run["task"], run["ends_at"], run["minutes"]
                )

            elif action == "cancel_focus":
                run_id = data.get("run_id")
                current = await db_call(lambda c: get_current_focus_state(c, member.user_id, now_fn=now_fn))
                origin_room = current["running_run"]["room_id"] if current["running_run"] else room_id
                res = await db_call(lambda c: cancel_focus_run(c, member.user_id, run_id, now_fn=now_fn))
                await ws.send_text(json.dumps({"type": "focus_cancelled", **res}, ensure_ascii=False))
                await manager.update_user_focus_seat(member.user_id, origin_room, "idle", "", None, 0)

            elif action == "complete_focus":
                run_id = str(data.get("run_id", "")).strip()
                if not run_id:
                    await ws.send_text(
                        json.dumps(
                            {
                                "type": "upgrade_required",
                                "detail": "检测到旧版专注协议，请刷新页面或更新到最新版夜航自习室以可靠记录专注",
                            },
                            ensure_ascii=False,
                        )
                    )
                    continue

                def _ws_settle(conn: sqlite3.Connection) -> Tuple[str, Dict[str, Any]]:
                    st, pl = complete_focus_run(conn, member.user_id, run_id, now_fn=now_fn)
                    if st in {"settled", "already_settled"}:
                        pl["user"] = fetch_user_profile(conn, member.user_id)
                        if st == "settled":
                            pl["leaderboard"] = fetch_leaderboard(conn)
                    return st, pl

                st, pl = await db_call(_ws_settle)
                if st in {"not_found", "invalid_state", "too_early"}:
                    metrics["focus_settle_failures"] += 1
                    await ws.send_text(json.dumps({"type": "focus_settle_error", "status": st, **pl}, ensure_ascii=False))
                    continue

                # Send private receipt back to owner
                await ws.send_text(
                    json.dumps(
                        {
                            "type": "focus_receipt",
                            "status": st,
                            "receipt": pl["receipt"],
                            "user": pl.get("user"),
                            "already_settled": pl.get("already_settled", False),
                        },
                        ensure_ascii=False,
                    )
                )

                if st == "settled":
                    updated_user = pl.get("user")
                    origin_room = pl["room_id"]
                    if updated_user:
                        await manager.sync_user_profile_everywhere(updated_user)
                    await manager.update_user_focus_seat(member.user_id, origin_room, "idle", "", None, 0)
                    if pl.get("room_exists"):
                        await manager.broadcast(
                            origin_room,
                            {
                                "type": "focus_completed",
                                "user_id": member.user_id,
                                "user": updated_user,
                                "leaderboard": pl.get("leaderboard"),
                                "message": pl.get("message"),
                                "room_lights": pl.get("room_lights"),
                            },
                        )

            elif action == "pixel_place":
                ok_rate, retry_rate = limiter.check_token_bucket(f"px:{member.user_id}", rate=20.0, capacity=30.0)
                if not ok_rate:
                    metrics["rate_limited_events"] += 1
                    await ws.send_text(
                        json.dumps({"type": "pixel_cooldown", "retry_after": retry_rate, "reason": "rate"})
                    )
                    continue
                try:
                    x = int(data.get("x", -1))
                    y = int(data.get("y", -1))
                except Exception:
                    continue
                if not (0 <= x < CANVAS_W and 0 <= y < CANVAS_H):
                    continue
                raw_color = str(data.get("color", "")).strip()
                is_erase = raw_color == "" or raw_color.lower() == "erase"

                tx_status, tx_res = await db_call(lambda c: apply_pixel_tx(c, room_id, member.user_id, x, y, is_erase))
                if tx_status == "error":
                    await ws.send_text(json.dumps({"type": "pixel_error", "detail": tx_res["detail"]}, ensure_ascii=False))
                elif tx_status == "cooldown":
                    await ws.send_text(json.dumps({"type": "pixel_cooldown", "retry_after": tx_res["retry_after"]}))
                elif tx_status == "noop":
                    await ws.send_text(
                        json.dumps(
                            {
                                "type": "pixel_noop",
                                "paint_charges": tx_res["paint_charges"],
                                "pixels_placed": tx_res["pixels_placed"],
                            }
                        )
                    )
                elif tx_status == "updated":
                    member.paint_charges = tx_res["paint_charges"]
                    member.pixels_placed = tx_res["pixels_placed"]
                    await manager.broadcast(
                        room_id,
                        {
                            "type": "pixel_update",
                            "pixel": tx_res["pixel"],
                            "user_id": member.user_id,
                            "paint_charges": tx_res["paint_charges"],
                            "pixels_placed": tx_res["pixels_placed"],
                            "used_charge": tx_res["used_charge"],
                        },
                    )

            elif action == "chat":
                content = str(data.get("content", "")).strip()[:160]
                if not content:
                    continue
                # Check room mute
                muted_until = await db_call(
                    lambda c: c.execute(
                        "SELECT muted_until FROM room_mutes WHERE room_id = ? AND user_id = ?",
                        (room_id, member.user_id),
                    ).fetchone()
                )
                if muted_until and float(muted_until["muted_until"]) > now_fn():
                    rem = int(float(muted_until["muted_until"]) - now_fn())
                    await ws.send_text(
                        json.dumps({"type": "rate_limit", "detail": f"你在本房间暂时被禁言，剩余 {rem} 秒"}, ensure_ascii=False)
                    )
                    continue

                ok_chat, retry_chat = limiter.check_sliding_window(f"chat:{member.user_id}", limit=3, window_sec=5.0)
                if not ok_chat:
                    metrics["rate_limited_events"] += 1
                    await ws.send_text(
                        json.dumps(
                            {"type": "rate_limit", "detail": f"发言太快啦，请 {retry_chat} 秒后再发", "retry_after": retry_chat},
                            ensure_ascii=False,
                        )
                    )
                    continue

                if not limiter.check_duplicate_text(f"dup:{member.user_id}", content, window_sec=10.0):
                    await ws.send_text(
                        json.dumps({"type": "rate_limit", "detail": "10 秒内请勿重复发送相同内容"}, ensure_ascii=False)
                    )
                    continue

                if word_filter.contains_blocked(content):
                    await ws.send_text(
                        json.dumps({"type": "rate_limit", "detail": "消息包含不支持的敏感词，未能发送"}, ensure_ascii=False)
                    )
                    continue

                is_danmaku = bool(data.get("is_danmaku", False))
                color = str(data.get("color", "#FFFFFF"))
                if not re.match(r"^#[0-9A-Fa-f]{6}$", color):
                    color = "#FFFFFF"
                msg_type = "danmaku" if is_danmaku else "chat"
                ts = now_iso()

                def _save_msg(conn: sqlite3.Connection) -> int:
                    with conn:
                        cur = conn.execute(
                            """
                            INSERT INTO messages (room_id, user_id, nickname, avatar, content, msg_type, color, created_at)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (room_id, member.user_id, member.nickname, member.avatar, content, msg_type, color, ts),
                        )
                        return int(cur.lastrowid)

                msg_id = await db_call(_save_msg)
                await manager.broadcast(
                    room_id,
                    {
                        "type": "new_message",
                        "message": {
                            "id": msg_id,
                            "room_id": room_id,
                            "user_id": member.user_id,
                            "nickname": member.nickname,
                            "avatar": member.avatar,
                            "content": content,
                            "msg_type": msg_type,
                            "color": color,
                            "created_at": ts,
                        },
                    },
                )

            elif action == "interact":
                try:
                    target_uid = int(data.get("target_user_id", 0))
                except Exception:
                    continue
                kind = data.get("kind", "like")
                if kind not in {"like", "coffee"} or target_uid <= 0 or target_uid == member.user_id:
                    await ws.send_text(json.dumps({"type": "rate_limit", "detail": "只能给同房间的其他在线同学点赞或递咖啡哦"}, ensure_ascii=False))
                    continue
                if not manager.is_user_online_in_room(room_id, target_uid):
                    await ws.send_text(json.dumps({"type": "rate_limit", "detail": "对方当前不在这个房间里"}, ensure_ascii=False))
                    continue
                ok_int, retry_int = limiter.check_sliding_window(f"int:{member.user_id}:{target_uid}", limit=1, window_sec=10.0)
                if not ok_int:
                    metrics["rate_limited_events"] += 1
                    await ws.send_text(
                        json.dumps({"type": "rate_limit", "detail": f"给同一位同学互动需间隔 10 秒（剩余 {retry_int}s）"}, ensure_ascii=False)
                    )
                    continue

                col = "likes_received" if kind == "like" else "coffees_received"

                def _inc(conn: sqlite3.Connection) -> Optional[Dict[str, Any]]:
                    with conn:
                        conn.execute(f"UPDATE users SET {col} = {col} + 1 WHERE id = ?", (target_uid,))
                    return fetch_user_profile(conn, target_uid)

                target_profile = await db_call(_inc)
                if target_profile:
                    await manager.sync_user_profile_everywhere(target_profile)
                    await manager.broadcast(
                        room_id,
                        {
                            "type": "interaction",
                            "from_user_id": member.user_id,
                            "from_nickname": member.nickname,
                            "target_user_id": target_uid,
                            "target_nickname": target_profile["nickname"],
                            "kind": kind,
                        },
                    )

            elif action == "music_control":
                ok_m, retry_m = limiter.check_sliding_window(f"music:{room_id}", limit=1, window_sec=10.0)
                if not ok_m:
                    metrics["rate_limited_events"] += 1
                    await ws.send_text(
                        json.dumps({"type": "rate_limit", "detail": f"全房切歌冷却中，请 {retry_m} 秒后再操作（本机静音不受限制）"}, ensure_ascii=False)
                    )
                    continue

                music = manager.get_music(room_id)
                cmd = data.get("cmd")
                if cmd == "select_preset":
                    tid = str(data.get("track_id", ""))
                    found = next((p for p in PRESET_TRACKS if p["id"] == tid), None)
                    if found:
                        music["mode"] = "synth"
                        music["track_id"] = found["id"]
                        music["track_title"] = found["title"]
                        music["audio_url"] = ""
                        music["is_playing"] = True
                        music["started_at"] = now_fn()
                        music["paused_offset"] = 0.0
                        music["dj_nickname"] = member.nickname
                elif cmd == "play_url":
                    url = str(data.get("audio_url", "")).strip()
                    title = str(data.get("title", "")).strip()[:40] or "自定义音乐"
                    if not url.startswith("https://") or len(url) > 500:
                        await ws.send_text(
                            json.dumps({"type": "rate_limit", "detail": "远程点歌仅支持安全的 https:// 音频直链"}, ensure_ascii=False)
                        )
                        continue
                    music["mode"] = "url"
                    music["track_id"] = "custom"
                    music["track_title"] = f"🎵 {title}"
                    music["audio_url"] = url
                    music["is_playing"] = True
                    music["started_at"] = now_fn()
                    music["paused_offset"] = 0.0
                    music["dj_nickname"] = member.nickname
                elif cmd == "toggle_play":
                    if music["is_playing"]:
                        music["paused_offset"] = max(0.0, now_fn() - music["started_at"])
                        music["is_playing"] = False
                    else:
                        music["started_at"] = now_fn() - music["paused_offset"]
                        music["is_playing"] = True
                    music["dj_nickname"] = member.nickname
                elif cmd == "next_track":
                    cur_idx = next((i for i, p in enumerate(PRESET_TRACKS) if p["id"] == music["track_id"]), -1)
                    nxt_preset = PRESET_TRACKS[(cur_idx + 1) % len(PRESET_TRACKS)]
                    music["mode"] = "synth"
                    music["track_id"] = nxt_preset["id"]
                    music["track_title"] = nxt_preset["title"]
                    music["audio_url"] = ""
                    music["is_playing"] = True
                    music["started_at"] = now_fn()
                    music["paused_offset"] = 0.0
                    music["dj_nickname"] = member.nickname

                await manager.broadcast(
                    room_id,
                    {"type": "music_sync", "music": music, "server_time": now_fn()},
                )

    except WebSocketDisconnect:
        pass
    finally:
        left = manager.disconnect(room_id, member.conn_id)
        if left:
            await manager.broadcast(
                room_id,
                {
                    "type": "members_sync",
                    "members": manager.get_members_list(room_id),
                    "notice": f"👋 {left.nickname} 收拾书包离开了自习室",
                },
            )


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
def serve_index() -> FileResponse:
    return FileResponse(str(STATIC_DIR / "index.html"))
