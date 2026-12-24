import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
DB_PATH = BASE_DIR / "study.db"
TZ_CN = timezone(timedelta(hours=8))

CANVAS_W = 64
CANVAS_H = 40
PIXEL_COOLDOWN_SEC = 2.0

UNIQUE_BRUSH_PALETTE = [
    "#F5B759", "#38BDF8", "#F472B6", "#4ADE80", "#A78BFA", "#FB7185",
    "#22D3EE", "#FDE047", "#FB923C", "#34D399", "#818CF8", "#E879F9",
    "#F87171", "#2DD4BF", "#A3E635", "#60A5FA", "#FBBF24", "#C084FC",
    "#F43F5E", "#10B981", "#0EA5E9", "#EC4899", "#84CC16", "#F97316",
]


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

ALLOWED_AVATARS = {
    "cat", "capybara", "owl", "shiba", "astronaut", "frog",
    "ghost", "penguin", "koala", "fox", "robot", "panda"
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


def now_cn() -> datetime:
    return datetime.now(TZ_CN)


def today_str() -> str:
    return now_cn().strftime("%Y-%m-%d")


def now_iso() -> str:
    return now_cn().strftime("%Y-%m-%d %H:%M:%S")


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


def get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def init_db() -> None:
    conn = get_db()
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
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS sessions (
                token TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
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

            CREATE TABLE IF NOT EXISTS focus_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                room_id TEXT NOT NULL,
                minutes INTEGER NOT NULL,
                task TEXT NOT NULL DEFAULT '',
                date_str TEXT NOT NULL,
                completed_at TEXT NOT NULL,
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
            """
        )

        # Safe column migration for existing DBs
        for alter_sql in [
            "ALTER TABLE users ADD COLUMN paint_charges INTEGER NOT NULL DEFAULT 30",
            "ALTER TABLE users ADD COLUMN pixels_placed INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE users ADD COLUMN brush_color TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE users ADD COLUMN is_admin INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE rooms ADD COLUMN password_hash TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE rooms ADD COLUMN is_hidden INTEGER NOT NULL DEFAULT 0",
        ]:
            try:
                conn.execute(alter_sql)
            except sqlite3.OperationalError:
                pass

        # Ensure first user (site owner) has admin role
        conn.execute("UPDATE users SET is_admin = 1 WHERE id = 1")

        # Ensure every existing user has a unique assigned brush_color
        missing_color_users = conn.execute("SELECT id FROM users WHERE brush_color IS NULL OR brush_color = '' ORDER BY id ASC").fetchall()
        for row in missing_color_users:
            col = allocate_unique_color(conn)
            conn.execute("UPDATE users SET brush_color = ? WHERE id = ?", (col, row["id"]))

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
        "id": row["id"],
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
                "id": r["id"],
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
                "id": r["id"],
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
                "id": r["id"],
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


class RegisterReq(BaseModel):
    username: str = Field(..., min_length=2, max_length=20)
    password: str = Field(..., min_length=4, max_length=64)
    nickname: Optional[str] = Field(None, max_length=20)
    avatar: str = Field("cat")
    bio: Optional[str] = Field("今天也要好好专注！", max_length=60)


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


class UnlockRoomReq(BaseModel):
    password: str = Field(..., min_length=1, max_length=32)


class ConnectionInfo:
    def __init__(self, conn_id: str, ws: WebSocket, user: Dict[str, Any], seat_index: int):
        self.conn_id = conn_id
        self.ws = ws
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
        self.last_focus_submit_ts: float = 0.0
        self.last_pixel_ts: float = 0.0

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
                "started_at": time.time(),
                "paused_offset": 0.0,
                "dj_nickname": "系统电台",
                "queue": [],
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

    async def connect(self, room_id: str, ws: WebSocket, user: Dict[str, Any]) -> ConnectionInfo:
        await ws.accept()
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
        info = ConnectionInfo(conn_id, ws, user, seat_index)
        self.rooms[room_id][conn_id] = info
        return info

    def disconnect(self, room_id: str, conn_id: str) -> Optional[ConnectionInfo]:
        members = self.rooms.get(room_id)
        if not members:
            return None
        return members.pop(conn_id, None)

    def get_members_list(self, room_id: str) -> List[Dict[str, Any]]:
        members = self.rooms.get(room_id, {})
        return sorted((m.to_dict() for m in members.values()), key=lambda x: x["seat_index"])

    def online_count(self, room_id: str) -> int:
        return len(self.rooms.get(room_id, {}))

    async def broadcast(self, room_id: str, payload: Dict[str, Any]) -> None:
        members = list(self.rooms.get(room_id, {}).values())
        dead: List[str] = []
        text = json.dumps(payload, ensure_ascii=False)
        for m in members:
            try:
                await m.ws.send_text(text)
            except Exception:
                dead.append(m.conn_id)
        for cid in dead:
            self.disconnect(room_id, cid)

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


def get_user_by_token(token: Optional[str]) -> Optional[Dict[str, Any]]:
    if not token:
        return None
    conn = get_db()
    try:
        row = conn.execute("SELECT user_id FROM sessions WHERE token = ?", (token,)).fetchone()
        if not row:
            return None
        return fetch_user_profile(conn, int(row["user_id"]))
    finally:
        conn.close()


def require_user(authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    token = None
    if authorization and authorization.startswith("Bearer "):
        token = authorization[7:].strip()
    user = get_user_by_token(token)
    if not user:
        raise HTTPException(status_code=401, detail="请先登录账号")
    return user


def optional_user(authorization: Optional[str] = Header(None)) -> Optional[Dict[str, Any]]:
    token = None
    if authorization and authorization.startswith("Bearer "):
        token = authorization[7:].strip()
    return get_user_by_token(token)


def require_admin(user: Dict[str, Any] = Depends(require_user)) -> Dict[str, Any]:
    if not user.get("is_admin"):
        raise HTTPException(status_code=403, detail="仅管理员可访问后台")
    return user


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


@app.post("/api/register")
def register(req: RegisterReq) -> Dict[str, Any]:
    username = req.username.strip()
    if not re.match(r"^[A-Za-z0-9_\u4e00-\u9fa5]{2,20}$", username):
        raise HTTPException(status_code=400, detail="用户名仅支持2-20位中英文、数字或下划线")
    avatar = req.avatar if req.avatar in ALLOWED_AVATARS else "cat"
    nickname = (req.nickname or username).strip()[:20] or username
    bio = (req.bio or "今天也要好好专注！").strip()[:60]

    conn = get_db()
    try:
        exists = conn.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone()
        if exists:
            raise HTTPException(status_code=400, detail="这个用户名已经被注册啦，换一个吧")
        pw_hash = hash_password(req.password)
        brush_color = allocate_unique_color(conn)
        with conn:
            total_users = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
            is_admin = 1 if total_users == 0 else 0
            cur = conn.execute(
                """
                INSERT INTO users (username, password_hash, nickname, avatar, bio, paint_charges, brush_color, is_admin, created_at)
                VALUES (?, ?, ?, ?, ?, 30, ?, ?, ?)
                """,
                (username, pw_hash, nickname, avatar, bio, brush_color, is_admin, now_iso()),
            )
            user_id = cur.lastrowid
            token = secrets.token_urlsafe(32)
            conn.execute(
                "INSERT INTO sessions (token, user_id, created_at) VALUES (?, ?, ?)",
                (token, user_id, now_iso()),
            )
        user = fetch_user_profile(conn, int(user_id))
        return {"token": token, "user": user}
    finally:
        conn.close()


@app.post("/api/login")
def login(req: LoginReq) -> Dict[str, Any]:
    username = req.username.strip()
    conn = get_db()
    try:
        row = conn.execute("SELECT id, password_hash FROM users WHERE username = ?", (username,)).fetchone()
        if not row or not verify_password(req.password, row["password_hash"]):
            raise HTTPException(status_code=400, detail="用户名或密码不正确")
        token = secrets.token_urlsafe(32)
        with conn:
            conn.execute(
                "INSERT INTO sessions (token, user_id, created_at) VALUES (?, ?, ?)",
                (token, row["id"], now_iso()),
            )
        user = fetch_user_profile(conn, int(row["id"]))
        return {"token": token, "user": user}
    finally:
        conn.close()


@app.post("/api/logout")
def logout(authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    if authorization and authorization.startswith("Bearer "):
        token = authorization[7:].strip()
        conn = get_db()
        try:
            with conn:
                conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
        finally:
            conn.close()
    return {"ok": True}


@app.get("/api/me")
def get_me(user: Dict[str, Any] = Depends(require_user)) -> Dict[str, Any]:
    conn = get_db()
    try:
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
        return {"user": user, "recent_logs": [dict(r) for r in logs]}
    finally:
        conn.close()


@app.put("/api/me")
async def update_me(req: UpdateProfileReq, user: Dict[str, Any] = Depends(require_user)) -> Dict[str, Any]:
    nickname = req.nickname.strip()[:20] if req.nickname is not None else user["nickname"]
    if not nickname:
        raise HTTPException(status_code=400, detail="昵称不能为空")
    avatar = req.avatar if (req.avatar and req.avatar in ALLOWED_AVATARS) else user["avatar"]
    bio = req.bio.strip()[:60] if req.bio is not None else user["bio"]

    conn = get_db()
    try:
        with conn:
            conn.execute(
                "UPDATE users SET nickname = ?, avatar = ?, bio = ? WHERE id = ?",
                (nickname, avatar, bio, user["id"]),
            )
        updated = fetch_user_profile(conn, int(user["id"]))
    finally:
        conn.close()

    if updated:
        await manager.sync_user_profile_everywhere(updated)
    return {"user": updated}


@app.get("/api/rooms")
def list_rooms(user: Optional[Dict[str, Any]] = Depends(optional_user)) -> Dict[str, Any]:
    conn = get_db()
    try:
        rows = conn.execute(
            "SELECT id, name, description, theme, password_hash, is_hidden, created_by, created_at FROM rooms WHERE is_hidden = 0 ORDER BY rowid ASC"
        ).fetchall()
        rooms = []
        for r in rows:
            item = {
                "id": r["id"],
                "name": r["name"],
                "description": r["description"],
                "theme": r["theme"],
                "has_password": bool(r["password_hash"]),
                "is_hidden": bool(r["is_hidden"]),
                "unlocked": user_can_enter_room(conn, r, user) if user else (not bool(r["password_hash"])),
                "created_at": r["created_at"],
                "online_count": manager.online_count(r["id"]),
                "music_title": manager.get_music(r["id"])["track_title"],
            }
            rooms.append(item)
        return {"rooms": rooms, "presets": PRESET_TRACKS}
    finally:
        conn.close()


@app.get("/api/rooms/{room_id}/info")
def get_room_info(room_id: str, user: Optional[Dict[str, Any]] = Depends(optional_user)) -> Dict[str, Any]:
    conn = get_db()
    try:
        r = conn.execute(
            "SELECT id, name, description, theme, password_hash, is_hidden, created_by, created_at FROM rooms WHERE id = ?",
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
                "unlocked": user_can_enter_room(conn, r, user) if user else (not bool(r["password_hash"])),
                "online_count": manager.online_count(r["id"]),
                "music_title": manager.get_music(r["id"])["track_title"],
            }
        }
    finally:
        conn.close()


@app.post("/api/rooms/{room_id}/unlock")
def unlock_room(room_id: str, req: UnlockRoomReq, user: Dict[str, Any] = Depends(require_user)) -> Dict[str, Any]:
    conn = get_db()
    try:
        r = conn.execute("SELECT id, password_hash FROM rooms WHERE id = ?", (room_id,)).fetchone()
        if not r:
            raise HTTPException(status_code=404, detail="房间不存在")
        if r["password_hash"] and not verify_password(req.password, r["password_hash"]):
            raise HTTPException(status_code=403, detail="房间密码不对哦，再确认一下")
        with conn:
            conn.execute(
                "INSERT OR IGNORE INTO room_access (room_id, user_id, granted_at) VALUES (?, ?, ?)",
                (room_id, user["id"], now_iso()),
            )
        return {"ok": True}
    finally:
        conn.close()


@app.post("/api/rooms")
def create_room(req: CreateRoomReq, user: Dict[str, Any] = Depends(require_user)) -> Dict[str, Any]:
    name = req.name.strip()[:24]
    desc = req.description.strip()[:80] or "一起来学习听歌涂鸦摸鱼吧！"
    theme = req.theme if req.theme in {"night", "cafe", "neon"} else "night"
    raw_pwd = (req.password or "").strip()
    pwd_hash = hash_password(raw_pwd) if raw_pwd else ""
    is_hidden = 1 if req.is_hidden else 0
    room_id = "room_" + secrets.token_hex(4)

    conn = get_db()
    try:
        count = conn.execute("SELECT COUNT(*) AS c FROM rooms").fetchone()["c"]
        if count >= 50:
            raise HTTPException(status_code=400, detail="自习室数量已达上限（50间）")
        with conn:
            conn.execute(
                """
                INSERT INTO rooms (id, name, description, theme, password_hash, is_hidden, created_by, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (room_id, name, desc, theme, pwd_hash, is_hidden, user["id"], now_iso()),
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
                "unlocked": True,
                "online_count": 0,
                "music_title": manager.get_music(room_id)["track_title"],
            }
        }
    finally:
        conn.close()


@app.get("/api/admin/overview")
def admin_overview(admin: Dict[str, Any] = Depends(require_admin)) -> Dict[str, Any]:
    conn = get_db()
    try:
        room_rows = conn.execute(
            """
            SELECT r.id, r.name, r.description, r.theme, r.password_hash, r.is_hidden, r.created_at,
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
        return {"rooms": rooms, "users": [dict(u) for u in user_rows]}
    finally:
        conn.close()


@app.delete("/api/admin/rooms/{room_id}")
async def admin_delete_room(room_id: str, admin: Dict[str, Any] = Depends(require_admin)) -> Dict[str, Any]:
    if room_id in {"midnight", "lofi", "finals"}:
        raise HTTPException(status_code=400, detail="系统默认房间不能删除哦")
    conn = get_db()
    try:
        with conn:
            conn.execute("DELETE FROM pixels WHERE room_id = ?", (room_id,))
            conn.execute("DELETE FROM messages WHERE room_id = ?", (room_id,))
            conn.execute("DELETE FROM rooms WHERE id = ?", (room_id,))
    finally:
        conn.close()
    members = list(manager.rooms.pop(room_id, {}).values())
    for m in members:
        try:
            await m.ws.close(code=4404, reason="Room deleted")
        except Exception:
            pass
    return {"ok": True}


@app.get("/api/leaderboard")
def get_leaderboard() -> Dict[str, Any]:
    conn = get_db()
    try:
        return fetch_leaderboard(conn)
    finally:
        conn.close()


@app.websocket("/ws/{room_id}")
async def websocket_room(ws: WebSocket, room_id: str, token: str = Query(...)):
    user = get_user_by_token(token)
    if not user:
        await ws.close(code=4401, reason="Unauthorized")
        return

    conn = get_db()
    try:
        room_row = conn.execute(
            "SELECT id, name, description, theme, password_hash, is_hidden, created_by FROM rooms WHERE id = ?",
            (room_id,),
        ).fetchone()
        if not room_row:
            await ws.close(code=4404, reason="Room not found")
            return
        if not user_can_enter_room(conn, room_row, user):
            await ws.close(code=4403, reason="Password required")
            return
        room_dict = {
            "id": room_row["id"],
            "name": room_row["name"],
            "description": room_row["description"],
            "theme": room_row["theme"],
            "has_password": bool(room_row["password_hash"]),
            "is_hidden": bool(room_row["is_hidden"]),
        }
        recent_msgs = fetch_recent_messages(conn, room_id, limit=40)
        lb = fetch_leaderboard(conn)
        pixels = fetch_room_pixels(conn, room_id)
    finally:
        conn.close()

    member = await manager.connect(room_id, ws, user)
    try:
        await ws.send_text(
            json.dumps(
                {
                    "type": "init",
                    "room": room_dict,
                    "self_conn_id": member.conn_id,
                    "members": manager.get_members_list(room_id),
                    "music": manager.get_music(room_id),
                    "server_time": time.time(),
                    "messages": recent_msgs,
                    "leaderboard": lb,
                    "presets": PRESET_TRACKS,
                    "canvas": {
                        "width": CANVAS_W,
                        "height": CANVAS_H,
                        "cooldown_sec": PIXEL_COOLDOWN_SEC,
                        "pixels": pixels,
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
            try:
                data = json.loads(raw)
            except Exception:
                continue

            action = data.get("type")
            if action == "ping":
                await ws.send_text(json.dumps({"type": "pong", "server_time": time.time()}))
                continue

            if action == "status_update":
                status = data.get("status", "idle")
                if status not in {"idle", "focusing", "break"}:
                    status = "idle"
                member.status = status
                member.task = str(data.get("task", ""))[:28].strip()
                dur = data.get("duration_min", 0)
                try:
                    dur = max(0, min(180, int(dur)))
                except Exception:
                    dur = 0
                member.timer_duration_min = dur
                if status in {"focusing", "break"} and dur > 0:
                    rem = data.get("remaining_sec")
                    try:
                        rem_sec = max(1, min(dur * 60, int(rem)))
                    except Exception:
                        rem_sec = dur * 60
                    member.timer_end_ts = time.time() + rem_sec
                else:
                    member.timer_end_ts = None

                await manager.broadcast(
                    room_id,
                    {"type": "members_sync", "members": manager.get_members_list(room_id)},
                )

            elif action == "complete_focus":
                now_ts = time.time()
                if now_ts - member.last_focus_submit_ts < 15:
                    continue
                try:
                    minutes = int(data.get("minutes", 0))
                except Exception:
                    minutes = 0
                if minutes < 1 or minutes > 180:
                    continue
                task = str(data.get("task", "")).strip()[:40] or "沉浸专注"
                reward_paint = min(200, minutes * 10)
                member.last_focus_submit_ts = now_ts
                member.status = "idle"
                member.timer_end_ts = None

                db = get_db()
                try:
                    with db:
                        db.execute(
                            """
                            INSERT INTO focus_logs (user_id, room_id, minutes, task, date_str, completed_at)
                            VALUES (?, ?, ?, ?, ?, ?)
                            """,
                            (member.user_id, room_id, minutes, task, today_str(), now_iso()),
                        )
                        db.execute(
                            """
                            UPDATE users
                            SET total_focus_minutes = total_focus_minutes + ?,
                                total_sessions = total_sessions + 1,
                                paint_charges = paint_charges + ?
                            WHERE id = ?
                            """,
                            (minutes, reward_paint, member.user_id),
                        )
                        sys_text = f"🎉 {member.nickname} 完成了 {minutes} 分钟「{task}」专注打卡，获得 +{reward_paint} 滴专注颜料🎨！"
                        cur = db.execute(
                            """
                            INSERT INTO messages (room_id, user_id, nickname, avatar, content, msg_type, color, created_at)
                            VALUES (?, ?, ?, ?, ?, 'system', '#4ADE80', ?)
                            """,
                            (room_id, member.user_id, member.nickname, member.avatar, sys_text, now_iso()),
                        )
                        msg_id = cur.lastrowid
                    updated_user = fetch_user_profile(db, member.user_id)
                    lb_new = fetch_leaderboard(db)
                finally:
                    db.close()

                if updated_user:
                    await manager.sync_user_profile_everywhere(updated_user)
                await manager.broadcast(
                    room_id,
                    {
                        "type": "focus_completed",
                        "user_id": member.user_id,
                        "user": updated_user,
                        "reward_paint": reward_paint,
                        "leaderboard": lb_new,
                        "message": {
                            "id": msg_id,
                            "room_id": room_id,
                            "user_id": member.user_id,
                            "nickname": member.nickname,
                            "avatar": member.avatar,
                            "content": sys_text,
                            "msg_type": "system",
                            "color": "#4ADE80",
                            "created_at": now_iso(),
                        },
                    },
                )

            elif action == "pixel_place":
                try:
                    x = int(data.get("x", -1))
                    y = int(data.get("y", -1))
                except Exception:
                    continue
                if not (0 <= x < CANVAS_W and 0 <= y < CANVAS_H):
                    continue
                raw_color = str(data.get("color", "")).strip()
                is_erase = raw_color == "" or raw_color.lower() == "erase"

                # Enforce strict rule 1: everyone paints strictly with their own unique assigned brush_color
                paint_color = member.brush_color.upper()

                db = get_db()
                try:
                    if is_erase:
                        existing = db.execute(
                            "SELECT user_id, nickname FROM pixels WHERE room_id = ? AND x = ? AND y = ?",
                            (room_id, x, y),
                        ).fetchone()
                        if not existing:
                            continue
                        # Enforce strict rule 2: can ONLY erase pixels drawn by yourself
                        if existing["user_id"] != member.user_id:
                            await ws.send_text(
                                json.dumps(
                                    {
                                        "type": "pixel_error",
                                        "detail": f"这格是「{existing['nickname']}」画的，只能擦除你自己画的像素哦！",
                                    },
                                    ensure_ascii=False,
                                )
                            )
                            continue
                        ts = now_iso()
                        with db:
                            db.execute("DELETE FROM pixels WHERE room_id = ? AND x = ? AND y = ?", (room_id, x, y))
                        await manager.broadcast(
                            room_id,
                            {
                                "type": "pixel_update",
                                "pixel": {
                                    "x": x,
                                    "y": y,
                                    "color": "",
                                    "user_id": None,
                                    "nickname": "",
                                    "updated_at": ts,
                                },
                                "user_id": member.user_id,
                                "paint_charges": member.paint_charges,
                                "pixels_placed": member.pixels_placed,
                                "used_charge": False,
                            },
                        )
                        continue

                    now_ts = time.time()
                    elapsed = now_ts - member.last_pixel_ts
                    use_charge = False

                    if elapsed < PIXEL_COOLDOWN_SEC:
                        if member.paint_charges > 0:
                            use_charge = True
                        else:
                            await ws.send_text(
                                json.dumps(
                                    {
                                        "type": "pixel_cooldown",
                                        "retry_after": round(PIXEL_COOLDOWN_SEC - elapsed, 2),
                                    }
                                )
                            )
                            continue

                    ts = now_iso()
                    with db:
                        db.execute(
                            """
                            INSERT INTO pixels (room_id, x, y, color, user_id, nickname, updated_at)
                            VALUES (?, ?, ?, ?, ?, ?, ?)
                            ON CONFLICT(room_id, x, y) DO UPDATE SET
                                color = excluded.color,
                                user_id = excluded.user_id,
                                nickname = excluded.nickname,
                                updated_at = excluded.updated_at
                            """,
                            (room_id, x, y, paint_color, member.user_id, member.nickname, ts),
                        )
                        if use_charge:
                            db.execute(
                                "UPDATE users SET paint_charges = MAX(0, paint_charges - 1), pixels_placed = pixels_placed + 1 WHERE id = ?",
                                (member.user_id,),
                            )
                            member.paint_charges = max(0, member.paint_charges - 1)
                        else:
                            db.execute(
                                "UPDATE users SET pixels_placed = pixels_placed + 1 WHERE id = ?",
                                (member.user_id,),
                            )
                            member.last_pixel_ts = now_ts
                        member.pixels_placed += 1
                finally:
                    db.close()

                await manager.broadcast(
                    room_id,
                    {
                        "type": "pixel_update",
                        "pixel": {
                            "x": x,
                            "y": y,
                            "color": paint_color,
                            "user_id": member.user_id,
                            "nickname": member.nickname,
                            "updated_at": ts,
                        },
                        "user_id": member.user_id,
                        "paint_charges": member.paint_charges,
                        "pixels_placed": member.pixels_placed,
                        "used_charge": use_charge,
                    },
                )

            elif action == "chat":
                content = str(data.get("content", "")).strip()[:160]
                if not content:
                    continue
                is_danmaku = bool(data.get("is_danmaku", False))
                color = str(data.get("color", "#FFFFFF"))
                if not re.match(r"^#[0-9A-Fa-f]{6}$", color):
                    color = "#FFFFFF"
                msg_type = "danmaku" if is_danmaku else "chat"
                ts = now_iso()

                db = get_db()
                try:
                    with db:
                        cur = db.execute(
                            """
                            INSERT INTO messages (room_id, user_id, nickname, avatar, content, msg_type, color, created_at)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (room_id, member.user_id, member.nickname, member.avatar, content, msg_type, color, ts),
                        )
                        msg_id = cur.lastrowid
                finally:
                    db.close()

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
                if kind not in {"like", "coffee"} or target_uid <= 0:
                    continue

                col = "likes_received" if kind == "like" else "coffees_received"
                db = get_db()
                try:
                    with db:
                        db.execute(f"UPDATE users SET {col} = {col} + 1 WHERE id = ?", (target_uid,))
                    target_profile = fetch_user_profile(db, target_uid)
                finally:
                    db.close()

                if target_profile:
                    await manager.sync_user_profile_everywhere(target_profile)
                    await manager.broadcast(
                        room_id,
                        {
                            "type": "interaction",
                            "from_nickname": member.nickname,
                            "target_user_id": target_uid,
                            "target_nickname": target_profile["nickname"],
                            "kind": kind,
                        },
                    )

            elif action == "music_control":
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
                        music["started_at"] = time.time()
                        music["paused_offset"] = 0.0
                        music["dj_nickname"] = member.nickname
                elif cmd == "play_url":
                    url = str(data.get("audio_url", "")).strip()
                    title = str(data.get("title", "")).strip()[:40] or "自定义音乐"
                    if url.startswith(("http://", "https://")) and len(url) <= 500:
                        music["mode"] = "url"
                        music["track_id"] = "custom"
                        music["track_title"] = f"🎵 {title}"
                        music["audio_url"] = url
                        music["is_playing"] = True
                        music["started_at"] = time.time()
                        music["paused_offset"] = 0.0
                        music["dj_nickname"] = member.nickname
                elif cmd == "toggle_play":
                    if music["is_playing"]:
                        music["paused_offset"] = max(0.0, time.time() - music["started_at"])
                        music["is_playing"] = False
                    else:
                        music["started_at"] = time.time() - music["paused_offset"]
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
                    music["started_at"] = time.time()
                    music["paused_offset"] = 0.0
                    music["dj_nickname"] = member.nickname

                await manager.broadcast(
                    room_id,
                    {"type": "music_sync", "music": music, "server_time": time.time()},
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
