import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

# Configure isolated temp DB before importing server
_TMP_DIR = tempfile.TemporaryDirectory()
os.environ["NIGHTDESK_DB_PATH"] = str(Path(_TMP_DIR.name) / "test_study.db")
os.environ["NIGHTDESK_ADMINS"] = "owner_admin"

from fastapi.testclient import TestClient

import backup_db
import server
from focus_service import calc_focus_reward, complete_focus_run, get_room_lights, start_focus_run


class FakeClock:
    def __init__(self, start_ts: float = 1766534400.0):  # 2025-12-24 08:00:00 CST
        self.t = start_ts

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


class NightDeskV110RegressionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = FakeClock()
        server.now_fn = self.clock
        server.limiter = server.RateLimiterStore(now_fn=self.clock)
        server.ws_tickets.clear()
        server.manager.rooms.clear()
        server.manager.music.clear()

        db_file = Path(os.environ["NIGHTDESK_DB_PATH"])
        if db_file.exists():
            db_file.unlink()
        for suffix in ("-wal", "-shm"):
            p = Path(str(db_file) + suffix)
            if p.exists():
                p.unlink()
        server.DB_PATH = db_file
        server.init_db()
        self.client = TestClient(server.app)

    def _register(self, username: str, password: str = "pass1234", invite_code: str = ""):
        return self.client.post(
            "/api/register",
            json={"username": username, "password": password, "avatar": "cat", "invite_code": invite_code},
            headers={"X-Requested-With": "NightDesk"},
        )

    def test_01_shared_nat_and_admin_invite_bypass_and_no_implicit_admin(self):
        # 4 roommates on the same shared IP all register smoothly
        for i in range(4):
            r = self._register(f"roommate_{i}")
            self.assertEqual(r.status_code, 200)
            self.assertFalse(r.json()["user"]["is_admin"], "No implicit admin on registration")

        # Explicit admin via NIGHTDESK_ADMINS
        r_admin = self._register("owner_admin")
        self.assertEqual(r_admin.status_code, 200)
        self.assertTrue(r_admin.json()["user"]["is_admin"])
        admin_tok = r_admin.json()["token"]

        # Create admin invite code
        inv = self.client.post(
            "/api/admin/invites",
            json={"max_uses": 5},
            headers={"Authorization": f"Bearer {admin_tok}"},
        )
        self.assertEqual(inv.status_code, 200)
        code = inv.json()["code"]

        # Exhaust remaining 5 of 10/hr IP registrations
        for i in range(5):
            self.assertEqual(self._register(f"extra_{i}").status_code, 200)

        # 11th without invite gets 429
        blocked = self._register("blocked_user")
        self.assertEqual(blocked.status_code, 429)

        # Using valid invite code bypasses IP limit cleanly!
        ok_inv = self._register("invited_friend", invite_code=code)
        self.assertEqual(ok_inv.status_code, 200)

    def test_02_login_backoff_and_cookie_csrf(self):
        self._register("alice", "secret123")
        # 3 failures trigger progressive backoff
        for _ in range(3):
            r = self.client.post("/api/login", json={"username": "alice", "password": "wrong"})
            self.assertEqual(r.status_code, 400)
        r4 = self.client.post("/api/login", json={"username": "alice", "password": "wrong"})
        self.assertEqual(r4.status_code, 429)

        # Advance clock past backoff -> login succeeds & sets HttpOnly cookie
        self.clock.advance(20)
        ok = self.client.post("/api/login", json={"username": "alice", "password": "secret123"})
        self.assertEqual(ok.status_code, 200)
        self.assertIn(server.SESSION_COOKIE_NAME, ok.cookies)

        # Cross-origin cookie POST must be rejected by CSRF guard
        csrf_bad = self.client.post(
            "/api/focus/cancel",
            json={},
            headers={"Origin": "https://evil.example.com"},
        )
        self.assertEqual(csrf_bad.status_code, 403)

    def test_03_focus_runs_idempotent_settlement_and_offline_recovery(self):
        reg = self._register("bob")
        tok = reg.json()["token"]
        hdr = {"Authorization": f"Bearer {tok}"}

        # Start 25m run
        st = self.client.post("/api/focus/start", json={"room_id": "midnight", "minutes": 25, "task": "高数"}, headers=hdr)
        self.assertEqual(st.status_code, 200)
        run_id = st.json()["run"]["run_id"]
        self.assertEqual(st.json()["run"]["reward"], 200)  # Cap 200 confirmed

        # Duplicate start returns the SAME running run
        st2 = self.client.post("/api/focus/start", json={"room_id": "midnight", "minutes": 45, "task": "大物"}, headers=hdr)
        self.assertEqual(st2.json()["run"]["run_id"], run_id)
        self.assertTrue(st2.json()["reused"])

        # Premature completion rejected
        self.clock.advance(600)
        early = self.client.post("/api/focus/complete", json={"run_id": run_id}, headers=hdr)
        self.assertEqual(early.status_code, 409)
        self.assertEqual(early.json()["status"], "too_early")

        # Advance past 25m (simulate offline wake-up recovery)
        self.clock.advance(1000)
        cur = self.client.get("/api/focus/current", headers=hdr)
        self.assertEqual(cur.json()["running_run"]["run_id"], run_id)

        # Settle 3 times -> ONLY adds 25m, 200 paint, 1 log, 1 sys message!
        r1 = self.client.post("/api/focus/complete", json={"run_id": run_id}, headers=hdr)
        r2 = self.client.post("/api/focus/complete", json={"run_id": run_id}, headers=hdr)
        r3 = self.client.post("/api/focus/complete", json={"run_id": run_id}, headers=hdr)
        self.assertEqual(r1.json()["status"], "settled")
        self.assertEqual(r2.json()["status"], "already_settled")
        self.assertEqual(r3.json()["status"], "already_settled")

        me = self.client.get("/api/me", headers=hdr).json()["user"]
        self.assertEqual(me["total_focus_minutes"], 25)
        self.assertEqual(me["paint_charges"], 30 + 200)

        conn = server.get_db()
        log_cnt = conn.execute("SELECT COUNT(*) FROM focus_logs WHERE user_id = ?", (me["id"],)).fetchone()[0]
        msg_cnt = conn.execute("SELECT COUNT(*) FROM messages WHERE room_id = 'midnight' AND msg_type = 'system'").fetchone()[0]
        conn.close()
        self.assertEqual(log_cnt, 1)
        self.assertEqual(msg_cnt, 1)

    def test_04_cross_midnight_and_dorm_lights_rules(self):
        # Set clock to 2025-12-24 23:30:00 CST (UTC+8)
        self.clock.t = 1766534400.0 + 15.5 * 3600
        users = []
        for i in range(4):
            r = self._register(f"dorm_{i}")
            users.append((r.json()["user"]["id"], r.json()["token"]))

        # User 0 completes 1-minute trial -> does NOT light a window
        h0 = {"Authorization": f"Bearer {users[0][1]}"}
        t_run = self.client.post("/api/focus/start", json={"room_id": "midnight", "minutes": 1, "task": "试一下"}, headers=h0).json()["run"]["run_id"]
        self.clock.advance(65)
        self.client.post("/api/focus/complete", json={"run_id": t_run}, headers=h0)
        lights = self.client.get("/api/rooms/midnight/lights", headers=h0).json()["room_lights"]
        self.assertEqual(lights["lit_count"], 0)

        # User 0 starts 25m at 23:31 -> ends 23:56 (still Dec 24), settles late at 00:05 (Dec 25) -> counts for Dec 24 (yesterday)!
        late_run = self.client.post("/api/focus/start", json={"room_id": "midnight", "minutes": 25, "task": "夜读"}, headers=h0).json()["run"]["run_id"]
        self.clock.advance(34 * 60)  # Now Dec 25 00:05 CST
        self.client.post("/api/focus/complete", json={"run_id": late_run}, headers=h0)
        lights_dec25 = self.client.get("/api/rooms/midnight/lights", headers=h0).json()["room_lights"]
        self.assertEqual(lights_dec25["lit_count"], 0)
        self.assertEqual(lights_dec25["yesterday_lit_count"], 1)

        # On Dec 25: User 0 completes TWICE in midnight -> still 1/4, lofi room remains 0/4!
        for _ in range(2):
            rid = self.client.post("/api/focus/start", json={"room_id": "midnight", "minutes": 25, "task": "卷"}, headers=h0).json()["run"]["run_id"]
            self.clock.advance(25 * 60 + 2)
            self.client.post("/api/focus/complete", json={"run_id": rid}, headers=h0)
        l_mid = self.client.get("/api/rooms/midnight/lights", headers=h0).json()["room_lights"]
        l_lofi = self.client.get("/api/rooms/lofi/lights", headers=h0).json()["room_lights"]
        self.assertEqual(l_mid["lit_count"], 1)
        self.assertEqual(l_lofi["lit_count"], 0)

        # Users 1, 2, 3 each complete 25m -> 2/4 unlocks cat, 4/4 unlocks stars!
        for idx in (1, 2, 3):
            hi = {"Authorization": f"Bearer {users[idx][1]}"}
            rid = self.client.post("/api/focus/start", json={"room_id": "midnight", "minutes": 25, "task": "一起亮灯"}, headers=hi).json()["run"]["run_id"]
            self.clock.advance(25 * 60 + 2)
            self.client.post("/api/focus/complete", json={"run_id": rid}, headers=hi)
        l_final = self.client.get("/api/rooms/midnight/lights", headers=h0).json()["room_lights"]
        self.assertEqual(l_final["lit_count"], 4)
        self.assertTrue(l_final["unlocked_cat"])
        self.assertTrue(l_final["unlocked_stars"])

    def test_05_pixel_atomic_rules_noop_protect_and_owner_erase(self):
        u1 = self._register("artist_a").json()
        u2 = self._register("artist_b").json()
        tok1 = u1["token"]
        uid1, uid2 = u1["user"]["id"], u2["user"]["id"]

        # Create protect_mode room
        pr = self.client.post(
            "/api/rooms",
            json={"name": "协作保护房", "protect_mode": True},
            headers={"Authorization": f"Bearer {tok1}"},
        ).json()["room"]["id"]

        conn = server.get_db()
        try:
            # First free pixel placed
            st1, res1 = server.apply_pixel_tx(conn, pr, uid1, 5, 5, False)
            self.assertEqual(st1, "updated")
            self.assertEqual(res1["pixels_placed"], 1)
            self.assertEqual(res1["paint_charges"], 30)  # Free cooldown used, charge untouched

            # Repaint own same-color pixel -> noop, zero charge, zero score increment
            st_noop, res_noop = server.apply_pixel_tx(conn, pr, uid1, 5, 5, False)
            self.assertEqual(st_noop, "noop")
            self.assertEqual(res_noop["pixels_placed"], 1)
            self.assertEqual(res_noop["paint_charges"], 30)

            # User 2 cannot overwrite User 1 in protect_mode room
            st_prot, _ = server.apply_pixel_tx(conn, pr, uid2, 5, 5, False)
            self.assertEqual(st_prot, "error")

            # User 2 cannot erase User 1's pixel
            st_er, _ = server.apply_pixel_tx(conn, pr, uid2, 5, 5, True)
            self.assertEqual(st_er, "error")

            # User 1 CAN erase own pixel without extra score
            st_ok, res_ok = server.apply_pixel_tx(conn, pr, uid1, 5, 5, True)
            self.assertEqual(st_ok, "updated")
            self.assertEqual(res_ok["pixels_placed"], 1)
        finally:
            conn.close()

    def test_06_ws_short_ticket_legacy_upgrade_and_backup(self):
        reg = self._register("ws_user").json()
        tok = reg["token"]
        tkt = self.client.post("/api/ws-ticket", headers={"Authorization": f"Bearer {tok}"}).json()["ticket"]

        with self.client.websocket_connect(f"/ws/midnight?ticket={tkt}") as ws:
            init_msg = ws.receive_json()
            self.assertEqual(init_msg["type"], "init")
            self.assertIn("room_lights", init_msg)
            self.assertIn("focus", init_msg)
            # Drain join members_sync
            ws.receive_json()

            # Legacy complete_focus without run_id -> upgrade_required (never accepts raw minutes)
            ws.send_json({"type": "complete_focus", "minutes": 60})
            resp = ws.receive_json()
            self.assertEqual(resp["type"], "upgrade_required")

            # Chat rate limit: 3 in 5s ok, 4th blocked
            for i in range(3):
                ws.send_json({"type": "chat", "content": f"hello {i}", "is_danmaku": False})
                m = ws.receive_json()
                self.assertEqual(m["type"], "new_message")
            ws.send_json({"type": "chat", "content": "hello 4", "is_danmaku": False})
            rl = ws.receive_json()
            self.assertEqual(rl["type"], "rate_limit")

        # Verify SQLite official backup script works cleanly on temp DB
        out = backup_db.run_backup(server.DB_PATH, Path(_TMP_DIR.name) / "bkp")
        self.assertTrue(out.exists())


if __name__ == "__main__":
    unittest.main()
