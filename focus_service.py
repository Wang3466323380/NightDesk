import secrets
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

TZ_CN = timezone(timedelta(hours=8))

ALLOWED_FOCUS_DURATIONS = {1, 25, 45, 60}
FORMAL_LIGHT_MIN_MINUTES = 25
ROOM_LIGHT_TARGET = 4
MAX_REWARD_PAINT = 200
PAINT_PER_MINUTE = 10


def calc_focus_reward(minutes: int) -> int:
    return min(MAX_REWARD_PAINT, max(0, int(minutes)) * PAINT_PER_MINUTE)


def ts_to_cn_date(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=TZ_CN).strftime("%Y-%m-%d")


def ts_to_cn_iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=TZ_CN).strftime("%Y-%m-%d %H:%M:%S")


def get_room_lights(
    conn: sqlite3.Connection,
    room_id: str,
    now_ts: float,
    target: int = ROOM_LIGHT_TARGET,
) -> Dict[str, Any]:
    today = ts_to_cn_date(now_ts)
    yesterday = ts_to_cn_date(now_ts - 86400)

    today_rows = conn.execute(
        """
        SELECT DISTINCT u.id, u.nickname, u.avatar, u.brush_color
        FROM focus_logs f
        JOIN users u ON u.id = f.user_id
        WHERE f.room_id = ? AND f.date_str = ? AND f.minutes >= ?
        ORDER BY MIN(f.id) ASC
        """,
        (room_id, today, FORMAL_LIGHT_MIN_MINUTES),
    ).fetchall() if False else conn.execute(
        """
        SELECT u.id, u.nickname, u.avatar, u.brush_color, MIN(f.id) AS first_id
        FROM focus_logs f
        JOIN users u ON u.id = f.user_id
        WHERE f.room_id = ? AND f.date_str = ? AND f.minutes >= ?
        GROUP BY u.id
        ORDER BY first_id ASC
        """,
        (room_id, today, FORMAL_LIGHT_MIN_MINUTES),
    ).fetchall()

    yday_row = conn.execute(
        """
        SELECT COUNT(DISTINCT user_id) AS cnt
        FROM focus_logs
        WHERE room_id = ? AND date_str = ? AND minutes >= ?
        """,
        (room_id, yesterday, FORMAL_LIGHT_MIN_MINUTES),
    ).fetchone()

    lit_count = len(today_rows)
    yday_count = int(yday_row["cnt"]) if yday_row else 0

    return {
        "room_id": room_id,
        "date": today,
        "lit_count": lit_count,
        "target": target,
        "unlocked_cat": lit_count >= 2,
        "unlocked_stars": lit_count >= target,
        "contributors": [
            {
                "id": int(r["id"]),
                "nickname": r["nickname"],
                "avatar": r["avatar"],
                "brush_color": r["brush_color"] or "#F5B759",
            }
            for r in today_rows[:12]
        ],
        "yesterday_date": yesterday,
        "yesterday_lit_count": yday_count,
    }


def start_focus_run(
    conn: sqlite3.Connection,
    user_id: int,
    room_id: str,
    minutes: int,
    task: str,
    now_fn: Callable[[], float] = time.time,
) -> Dict[str, Any]:
    if minutes not in ALLOWED_FOCUS_DURATIONS:
        raise ValueError("专注时长仅支持 1 / 25 / 45 / 60 分钟")
    clean_task = (task or "").strip()[:40] or "沉浸专注"
    now_ts = now_fn()

    with conn:
        # Verify room exists
        room = conn.execute("SELECT id, name FROM rooms WHERE id = ?", (room_id,)).fetchone()
        if not room:
            raise ValueError("房间不存在")

        existing = conn.execute(
            "SELECT * FROM focus_runs WHERE user_id = ? AND status = 'running' LIMIT 1",
            (user_id,),
        ).fetchone()
        if existing:
            return {
                "run": _run_row_to_dict(existing),
                "reused": True,
                "server_time": now_ts,
            }

        run_id = "run_" + secrets.token_hex(8)
        ends_at = now_ts + minutes * 60.0
        reward = calc_focus_reward(minutes)
        date_str = ts_to_cn_date(ends_at)
        conn.execute(
            """
            INSERT INTO focus_runs (id, user_id, room_id, task, minutes, started_at, ends_at, status, reward, date_str)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'running', ?, ?)
            """,
            (run_id, user_id, room_id, clean_task, minutes, now_ts, ends_at, reward, date_str),
        )
        row = conn.execute("SELECT * FROM focus_runs WHERE id = ?", (run_id,)).fetchone()
        return {
            "run": _run_row_to_dict(row),
            "reused": False,
            "server_time": now_ts,
        }


def cancel_focus_run(
    conn: sqlite3.Connection,
    user_id: int,
    run_id: Optional[str] = None,
    now_fn: Callable[[], float] = time.time,
) -> Dict[str, Any]:
    now_ts = now_fn()
    with conn:
        if run_id:
            cur = conn.execute(
                "UPDATE focus_runs SET status = 'cancelled', completed_at = ? WHERE id = ? AND user_id = ? AND status = 'running'",
                (ts_to_cn_iso(now_ts), run_id, user_id),
            )
        else:
            cur = conn.execute(
                "UPDATE focus_runs SET status = 'cancelled', completed_at = ? WHERE user_id = ? AND status = 'running'",
                (ts_to_cn_iso(now_ts), user_id),
            )
    return {"cancelled": cur.rowcount > 0, "server_time": now_ts}


def get_current_focus_state(
    conn: sqlite3.Connection,
    user_id: int,
    now_fn: Callable[[], float] = time.time,
) -> Dict[str, Any]:
    now_ts = now_fn()
    running = conn.execute(
        "SELECT * FROM focus_runs WHERE user_id = ? AND status = 'running' LIMIT 1",
        (user_id,),
    ).fetchone()
    last_completed = conn.execute(
        "SELECT * FROM focus_runs WHERE user_id = ? AND status = 'completed' ORDER BY ends_at DESC LIMIT 1",
        (user_id,),
    ).fetchone()
    return {
        "running_run": _run_row_to_dict(running) if running else None,
        "last_receipt": _run_row_to_dict(last_completed) if last_completed else None,
        "server_time": now_ts,
    }


def complete_focus_run(
    conn: sqlite3.Connection,
    user_id: int,
    run_id: str,
    now_fn: Callable[[], float] = time.time,
) -> Tuple[str, Dict[str, Any]]:
    """Atomically and idempotently settles a focus run.

    Returns (status_code, result_dict):
      - ("settled", {...}) first-time completion (caller should broadcast!)
      - ("already_settled", {...}) idempotent replay of existing receipt (DO NOT re-broadcast!)
      - ("too_early", {"remaining_sec": ...})
      - ("not_found", {"detail": ...})
      - ("invalid_state", {"detail": ...})
    """
    now_ts = now_fn()
    with conn:
        run = conn.execute("SELECT * FROM focus_runs WHERE id = ?", (run_id,)).fetchone()
        if not run or int(run["user_id"]) != int(user_id):
            return "not_found", {"detail": "未找到对应的专注轮次"}

        if run["status"] == "completed":
            return "already_settled", {
                "receipt": _run_row_to_dict(run),
                "already_settled": True,
                "server_time": now_ts,
            }

        if run["status"] != "running":
            return "invalid_state", {"detail": "该轮专注已取消或结束"}

        remaining = float(run["ends_at"]) - now_ts
        if remaining > 1.5:
            return "too_early", {
                "detail": f"距离结束还有 {int(remaining)} 秒，暂不能提前结算",
                "remaining_sec": round(remaining, 1),
                "ends_at": float(run["ends_at"]),
                "server_time": now_ts,
            }

        completed_iso = ts_to_cn_iso(now_ts)
        # Conditional atomic transition running -> completed
        cur = conn.execute(
            "UPDATE focus_runs SET status = 'completed', completed_at = ? WHERE id = ? AND status = 'running'",
            (completed_iso, run_id),
        )
        if cur.rowcount == 0:
            latest = conn.execute("SELECT * FROM focus_runs WHERE id = ?", (run_id,)).fetchone()
            return "already_settled", {
                "receipt": _run_row_to_dict(latest),
                "already_settled": True,
                "server_time": now_ts,
            }

        minutes = int(run["minutes"])
        reward = int(run["reward"])
        room_id = run["room_id"]
        task = run["task"] or "沉浸专注"
        date_str = run["date_str"]  # Attribution by ends_at Beijing date!

        conn.execute(
            """
            INSERT INTO focus_logs (user_id, room_id, minutes, task, date_str, completed_at, run_id)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (user_id, room_id, minutes, task, date_str, completed_iso, run_id),
        )
        conn.execute(
            """
            UPDATE users
            SET total_focus_minutes = total_focus_minutes + ?,
                total_sessions = total_sessions + 1,
                paint_charges = paint_charges + ?
            WHERE id = ?
            """,
            (minutes, reward, user_id),
        )

        user_row = conn.execute("SELECT nickname, avatar FROM users WHERE id = ?", (user_id,)).fetchone()
        nickname = user_row["nickname"] if user_row else "同学"
        avatar = user_row["avatar"] if user_row else "cat"

        room_exists = conn.execute("SELECT 1 FROM rooms WHERE id = ?", (room_id,)).fetchone() is not None
        sys_msg = None
        if room_exists:
            light_tag = "，点亮了宿舍的一扇窗 🏢✨" if minutes >= FORMAL_LIGHT_MIN_MINUTES else ""
            sys_text = f"🎉 {nickname} 完成了 {minutes} 分钟「{task}」专注打卡，获得 +{reward} 滴颜料🎨{light_tag}"
            mcur = conn.execute(
                """
                INSERT INTO messages (room_id, user_id, nickname, avatar, content, msg_type, color, created_at)
                VALUES (?, ?, ?, ?, ?, 'system', '#4ADE80', ?)
                """,
                (room_id, user_id, nickname, avatar, sys_text, completed_iso),
            )
            sys_msg = {
                "id": mcur.lastrowid,
                "room_id": room_id,
                "user_id": user_id,
                "nickname": nickname,
                "avatar": avatar,
                "content": sys_text,
                "msg_type": "system",
                "color": "#4ADE80",
                "created_at": completed_iso,
            }

        updated_run = conn.execute("SELECT * FROM focus_runs WHERE id = ?", (run_id,)).fetchone()
        room_lights = get_room_lights(conn, room_id, now_ts) if room_exists else None

        return "settled", {
            "receipt": _run_row_to_dict(updated_run),
            "already_settled": False,
            "room_id": room_id,
            "room_exists": room_exists,
            "message": sys_msg,
            "room_lights": room_lights,
            "server_time": now_ts,
        }


def _run_row_to_dict(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "run_id": row["id"],
        "user_id": int(row["user_id"]),
        "room_id": row["room_id"],
        "task": row["task"],
        "minutes": int(row["minutes"]),
        "started_at": float(row["started_at"]),
        "ends_at": float(row["ends_at"]),
        "status": row["status"],
        "reward": int(row["reward"]),
        "date_str": row["date_str"],
        "completed_at": row["completed_at"],
    }
