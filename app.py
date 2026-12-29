import hashlib
import hmac
import math
import os
import re
import secrets
import sqlite3
from datetime import datetime, timezone, timedelta
from flask import Flask, jsonify, request

app = Flask(__name__)
KST = timezone(timedelta(hours=9))
DATA_DIR = os.environ.get("DATA_DIR") or os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(DATA_DIR, "inquiries.db")
USERNAME_RE = re.compile(r"^[a-zA-Z0-9_]{4,24}$")
SIGNUP_BONUS = 10000
UNIT = "C.V"
DEFAULT_ADMIN_USERNAME = "sinseungyu"
VALID_ROLES = ("USER", "VIP", "ADMIN")


def now_str():
    return datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S KST")


def get_db():
    os.makedirs(DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=8)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS inquiries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT NOT NULL,
            name TEXT NOT NULL,
            contact TEXT NOT NULL DEFAULT '미기재',
            message TEXT NOT NULL,
            user_id TEXT DEFAULT '',
            notified INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL UNIQUE COLLATE NOCASE,
            nickname TEXT NOT NULL,
            pw_salt TEXT NOT NULL,
            pw_hash TEXT NOT NULL,
            points INTEGER NOT NULL DEFAULT 10000,
            role TEXT NOT NULL DEFAULT 'USER',
            created_at TEXT NOT NULL
        )
        """
    )
    cols = [r["name"] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
    if "points" not in cols:
        conn.execute("ALTER TABLE users ADD COLUMN points INTEGER NOT NULL DEFAULT 10000")
    if "role" not in cols:
        conn.execute("ALTER TABLE users ADD COLUMN role TEXT NOT NULL DEFAULT 'USER'")

    # Ensure sinseungyu is always ADMIN if registered
    conn.execute(
        "UPDATE users SET role = 'ADMIN' WHERE LOWER(username) = LOWER(?)",
        (DEFAULT_ADMIN_USERNAME,),
    )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sessions (
            token TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY(user_id) REFERENCES users(id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS point_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            delta INTEGER NOT NULL,
            balance_after INTEGER NOT NULL,
            reason TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY(user_id) REFERENCES users(id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS bets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            match_id TEXT NOT NULL,
            league TEXT NOT NULL,
            match_name TEXT NOT NULL,
            pick_side TEXT NOT NULL,
            pick_label TEXT NOT NULL,
            odds REAL NOT NULL,
            stake INTEGER NOT NULL,
            potential_payout INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'PENDING',
            created_at TEXT NOT NULL,
            settled_at TEXT,
            FOREIGN KEY(user_id) REFERENCES users(id)
        )
        """
    )
    conn.commit()
    return conn


def hash_password(password, salt_hex=None):
    salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 120_000)
    return salt.hex(), digest.hex()


def verify_password(password, salt_hex, expected_hash_hex):
    _, actual_hex = hash_password(password, salt_hex)
    return hmac.compare_digest(actual_hex, expected_hash_hex)


def get_bearer_token():
    auth = request.headers.get("Authorization") or ""
    if auth.startswith("Bearer "):
        return auth[7:].strip()
    return ""


def get_session_user(conn):
    token = get_bearer_token()
    if not token:
        return None
    row = conn.execute(
        """
        SELECT u.id, u.username, u.nickname, u.points, u.role, u.created_at
        FROM sessions s
        JOIN users u ON u.id = s.user_id
        WHERE s.token = ?
        """,
        (token,),
    ).fetchone()
    return dict(row) if row else None


def is_owner():
    return (request.headers.get("X-User-Role") or "") == "owner"


def is_admin(conn):
    if is_owner():
        return True
    u = get_session_user(conn)
    if not u:
        return False
    return (u.get("role") or "").upper() == "ADMIN" or u.get("username", "").lower() == DEFAULT_ADMIN_USERNAME


def format_user_payload(u):
    role = (u.get("role") or "USER").upper()
    if (u.get("username") or "").lower() == DEFAULT_ADMIN_USERNAME:
        role = "ADMIN"
    return {
        "id": u["id"],
        "username": u["username"],
        "nickname": u["nickname"],
        "points": u["points"],
        "role": role,
        "is_admin": role == "ADMIN" or is_owner(),
        "created_at": u["created_at"],
    }


@app.get("/api/load")
def load():
    return jsonify(ok=True)


@app.post("/api/auth/register")
def register():
    data = request.get_json(silent=True) or {}
    username = str(data.get("username") or "").strip()
    nickname = str(data.get("nickname") or "").strip()[:20]
    password = str(data.get("password") or "")

    if not USERNAME_RE.match(username):
        return jsonify(ok=False, error="아이디는 영문·숫자·밑줄(_) 4~24자로 입력해 주세요."), 400
    if len(nickname) < 2:
        return jsonify(ok=False, error="닉네임은 2자 이상 입력해 주세요."), 400
    if len(password) < 6 or len(password) > 128:
        return jsonify(ok=False, error="비밀번호는 6자 이상으로 설정해 주세요."), 400

    salt_hex, hash_hex = hash_password(password)
    ts = now_str()
    token = secrets.token_urlsafe(32)
    initial_role = "ADMIN" if username.lower() == DEFAULT_ADMIN_USERNAME else "USER"

    conn = get_db()
    try:
        try:
            cur = conn.execute(
                "INSERT INTO users (username, nickname, pw_salt, pw_hash, points, role, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (username, nickname, salt_hex, hash_hex, SIGNUP_BONUS, initial_role, ts),
            )
        except sqlite3.IntegrityError:
            return jsonify(ok=False, error="이미 사용 중인 아이디입니다."), 409

        uid = cur.lastrowid
        conn.execute(
            "INSERT INTO point_logs (user_id, delta, balance_after, reason, created_at) VALUES (?, ?, ?, ?, ?)",
            (uid, SIGNUP_BONUS, SIGNUP_BONUS, f"신규 가입 자동 지급 ({SIGNUP_BONUS:,} {UNIT})", ts),
        )
        conn.execute(
            "INSERT INTO sessions (token, user_id, created_at) VALUES (?, ?, ?)",
            (token, uid, ts),
        )
        conn.commit()
    finally:
        conn.close()

    return jsonify(
        ok=True,
        token=token,
        user=format_user_payload({
            "id": uid,
            "username": username,
            "nickname": nickname,
            "points": SIGNUP_BONUS,
            "role": initial_role,
            "created_at": ts,
        }),
    )


@app.post("/api/auth/login")
def login():
    data = request.get_json(silent=True) or {}
    username = str(data.get("username") or "").strip()
    password = str(data.get("password") or "")

    if not username or not password:
        return jsonify(ok=False, error="아이디와 비밀번호를 입력해 주세요."), 400

    conn = get_db()
    try:
        row = conn.execute(
            "SELECT id, username, nickname, pw_salt, pw_hash, points, role, created_at FROM users WHERE username = ?",
            (username,),
        ).fetchone()
        if not row or not verify_password(password, row["pw_salt"], row["pw_hash"]):
            return jsonify(ok=False, error="아이디 또는 비밀번호가 일치하지 않습니다."), 401

        ts = now_str()
        token = secrets.token_urlsafe(32)
        conn.execute(
            "INSERT INTO sessions (token, user_id, created_at) VALUES (?, ?, ?)",
            (token, row["id"], ts),
        )
        conn.commit()
        user = format_user_payload(dict(row))
    finally:
        conn.close()

    return jsonify(ok=True, token=token, user=user)


@app.get("/api/auth/me")
def me():
    conn = get_db()
    try:
        user = get_session_user(conn)
    finally:
        conn.close()
    if not user:
        return jsonify(ok=False, error="로그인이 필요합니다."), 401
    return jsonify(ok=True, user=format_user_payload(user))


@app.post("/api/auth/logout")
def logout():
    token = get_bearer_token()
    if token:
        conn = get_db()
        try:
            conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
            conn.commit()
        finally:
            conn.close()
    return jsonify(ok=True)


# ---------- Virtual C.V Betting ----------
@app.post("/api/bets")
def place_bet():
    data = request.get_json(silent=True) or {}
    match_id = str(data.get("match_id") or "").strip()[:64]
    league = str(data.get("league") or "").strip()[:40]
    match_name = str(data.get("match_name") or "").strip()[:140]
    pick_side = str(data.get("pick_side") or "").strip().lower()
    pick_label = str(data.get("pick_label") or "").strip()[:60]
    try:
        odds = round(float(data.get("odds")), 2)
        stake = int(data.get("stake"))
    except (TypeError, ValueError):
        return jsonify(ok=False, error="베팅 금액과 배당률을 확인해 주세요."), 400

    if not match_id or pick_side not in ("home", "draw", "away"):
        return jsonify(ok=False, error="유효한 경기 선택이 아닙니다."), 400
    if odds < 1.01 or odds > 100.0:
        return jsonify(ok=False, error="유효하지 않은 배당률입니다."), 400
    if stake < 10 or stake > 10_000_000:
        return jsonify(ok=False, error=f"베팅 금액은 최소 10 {UNIT} 이상이어야 합니다."), 400

    potential = int(math.floor(stake * odds))
    ts = now_str()

    conn = get_db()
    try:
        user = get_session_user(conn)
        if not user:
            return jsonify(ok=False, error="로그인이 필요합니다."), 401

        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT points FROM users WHERE id = ?", (user["id"],)).fetchone()
        if not row or row["points"] < stake:
            conn.rollback()
            return jsonify(ok=False, error=f"보유 {UNIT}가 부족합니다. (현재 {row['points'] if row else 0:,} {UNIT})"), 400

        new_bal = row["points"] - stake
        conn.execute("UPDATE users SET points = ? WHERE id = ?", (new_bal, user["id"]))
        cur = conn.execute(
            """
            INSERT INTO bets (user_id, match_id, league, match_name, pick_side, pick_label, odds, stake, potential_payout, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', ?)
            """,
            (user["id"], match_id, league, match_name, pick_side, pick_label, odds, stake, potential, ts),
        )
        bet_id = cur.lastrowid
        conn.execute(
            "INSERT INTO point_logs (user_id, delta, balance_after, reason, created_at) VALUES (?, ?, ?, ?, ?)",
            (user["id"], -stake, new_bal, f"경기 베팅 #{bet_id} ({pick_label} · {odds:.2f})", ts),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        return jsonify(ok=False, error="베팅 처리 중 오류가 발생했습니다."), 500
    finally:
        conn.close()

    return jsonify(ok=True, bet_id=bet_id, points=new_bal, potential_payout=potential)


@app.get("/api/bets/mine")
def my_bets():
    conn = get_db()
    try:
        user = get_session_user(conn)
        if not user:
            return jsonify(ok=False, error="로그인이 필요합니다."), 401
        bets = [
            dict(r) for r in conn.execute(
                "SELECT * FROM bets WHERE user_id = ? ORDER BY id DESC LIMIT 40", (user["id"],)
            ).fetchall()
        ]
        logs = [
            dict(r) for r in conn.execute(
                "SELECT * FROM point_logs WHERE user_id = ? ORDER BY id DESC LIMIT 40", (user["id"],)
            ).fetchall()
        ]
    finally:
        conn.close()
    return jsonify(ok=True, points=user["points"], bets=bets, logs=logs)


# ---------- Admin Dashboard ----------
@app.get("/api/admin/overview")
def admin_overview():
    conn = get_db()
    try:
        if not is_admin(conn):
            return jsonify(ok=False, error="관리자만 접근할 수 있습니다."), 403
        users = [
            {
                "id": r["id"],
                "username": r["username"],
                "nickname": r["nickname"],
                "role": r["role"],
                "points": r["points"],
                "pw_status": "암호화 보관 (평문 열람 불가)",
                "created_at": r["created_at"],
            }
            for r in conn.execute(
                "SELECT id, username, nickname, role, points, created_at FROM users ORDER BY id DESC"
            ).fetchall()
        ]
        bets = [
            dict(r) for r in conn.execute(
                """
                SELECT b.*, u.username, u.nickname
                FROM bets b
                JOIN users u ON u.id = b.user_id
                ORDER BY b.id DESC LIMIT 60
                """
            ).fetchall()
        ]
        logs = [
            dict(r) for r in conn.execute(
                """
                SELECT p.*, u.username, u.nickname
                FROM point_logs p
                JOIN users u ON u.id = p.user_id
                ORDER BY p.id DESC LIMIT 80
                """
            ).fetchall()
        ]
        inquiries = [
            dict(r) for r in conn.execute(
                "SELECT id, created_at, name, contact, message, notified FROM inquiries ORDER BY id DESC LIMIT 50"
            ).fetchall()
        ]
    finally:
        conn.close()
    return jsonify(ok=True, users=users, bets=bets, logs=logs, inquiries=inquiries)


@app.post("/api/admin/points")
def admin_adjust_points():
    data = request.get_json(silent=True) or {}
    try:
        target_id = int(data.get("user_id"))
        delta = int(data.get("delta"))
    except (TypeError, ValueError):
        return jsonify(ok=False, error="대상 회원과 금액을 확인해 주세요."), 400
    reason = str(data.get("reason") or ("관리자 충전" if delta > 0 else "관리자 차감")).strip()[:80]
    if delta == 0 or abs(delta) > 100_000_000:
        return jsonify(ok=False, error="유효한 금액을 입력해 주세요."), 400

    ts = now_str()
    conn = get_db()
    try:
        if not is_admin(conn):
            return jsonify(ok=False, error="관리자만 접근할 수 있습니다."), 403
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT id, nickname, points FROM users WHERE id = ?", (target_id,)).fetchone()
        if not row:
            conn.rollback()
            return jsonify(ok=False, error="회원을 찾을 수 없습니다."), 404
        new_bal = max(0, row["points"] + delta)
        actual_delta = new_bal - row["points"]
        conn.execute("UPDATE users SET points = ? WHERE id = ?", (new_bal, target_id))
        conn.execute(
            "INSERT INTO point_logs (user_id, delta, balance_after, reason, created_at) VALUES (?, ?, ?, ?, ?)",
            (target_id, actual_delta, new_bal, f"[관리자] {reason}", ts),
        )
        conn.commit()
    finally:
        conn.close()

    return jsonify(ok=True, user_id=target_id, nickname=row["nickname"], points=new_bal)


@app.post("/api/admin/role")
def admin_set_role():
    data = request.get_json(silent=True) or {}
    try:
        target_id = int(data.get("user_id"))
    except (TypeError, ValueError):
        return jsonify(ok=False, error="대상 회원을 확인해 주세요."), 400
    role = str(data.get("role") or "").upper()
    if role not in VALID_ROLES:
        return jsonify(ok=False, error="역할은 USER / VIP / ADMIN 중 하나여야 합니다."), 400

    conn = get_db()
    try:
        if not is_admin(conn):
            return jsonify(ok=False, error="관리자만 접근할 수 있습니다."), 403
        row = conn.execute("SELECT username FROM users WHERE id = ?", (target_id,)).fetchone()
        if not row:
            return jsonify(ok=False, error="회원을 찾을 수 없습니다."), 404
        if row["username"].lower() == DEFAULT_ADMIN_USERNAME and role != "ADMIN":
            return jsonify(ok=False, error="기본 관리자 계정의 ADMIN 권한은 해제할 수 없습니다."), 400
        conn.execute("UPDATE users SET role = ? WHERE id = ?", (role, target_id))
        conn.commit()
    finally:
        conn.close()
    return jsonify(ok=True, user_id=target_id, role=role)


@app.post("/api/admin/reset-password")
def admin_reset_password():
    data = request.get_json(silent=True) or {}
    try:
        target_id = int(data.get("user_id"))
    except (TypeError, ValueError):
        return jsonify(ok=False, error="대상 회원을 확인해 주세요."), 400
    new_pw = str(data.get("new_password") or "")
    if len(new_pw) < 6 or len(new_pw) > 128:
        return jsonify(ok=False, error="새 비밀번호는 6자 이상이어야 합니다."), 400

    salt_hex, hash_hex = hash_password(new_pw)
    conn = get_db()
    try:
        if not is_admin(conn):
            return jsonify(ok=False, error="관리자만 접근할 수 있습니다."), 403
        row = conn.execute("SELECT id, username FROM users WHERE id = ?", (target_id,)).fetchone()
        if not row:
            return jsonify(ok=False, error="회원을 찾을 수 없습니다."), 404
        conn.execute("UPDATE users SET pw_salt = ?, pw_hash = ? WHERE id = ?", (salt_hex, hash_hex, target_id))
        conn.execute("DELETE FROM sessions WHERE user_id = ?", (target_id,))
        conn.commit()
    finally:
        conn.close()
    return jsonify(ok=True, user_id=target_id)


@app.post("/api/admin/bets/settle")
def admin_settle_bet():
    data = request.get_json(silent=True) or {}
    try:
        bet_id = int(data.get("bet_id"))
    except (TypeError, ValueError):
        return jsonify(ok=False, error="베팅 번호를 확인해 주세요."), 400
    outcome = str(data.get("outcome") or "").upper()
    if outcome not in ("WON", "LOST", "VOID"):
        return jsonify(ok=False, error="처리 결과는 WON / LOST / VOID 중 하나여야 합니다."), 400

    ts = now_str()
    conn = get_db()
    try:
        if not is_admin(conn):
            return jsonify(ok=False, error="관리자만 접근할 수 있습니다."), 403
        conn.execute("BEGIN IMMEDIATE")
        bet = conn.execute("SELECT * FROM bets WHERE id = ?", (bet_id,)).fetchone()
        if not bet:
            conn.rollback()
            return jsonify(ok=False, error="베팅 내역을 찾을 수 없습니다."), 404
        if bet["status"] != "PENDING":
            conn.rollback()
            return jsonify(ok=False, error="이미 정산된 베팅입니다."), 400

        conn.execute("UPDATE bets SET status = ?, settled_at = ? WHERE id = ?", (outcome, ts, bet_id))
        credit = 0
        reason = ""
        if outcome == "WON":
            credit = bet["potential_payout"]
            reason = f"베팅 적중 #{bet_id} ({bet['pick_label']})"
        elif outcome == "VOID":
            credit = bet["stake"]
            reason = f"베팅 취소 환불 #{bet_id}"

        if credit > 0:
            urow = conn.execute("SELECT points FROM users WHERE id = ?", (bet["user_id"],)).fetchone()
            new_bal = (urow["points"] if urow else 0) + credit
            conn.execute("UPDATE users SET points = ? WHERE id = ?", (new_bal, bet["user_id"]))
            conn.execute(
                "INSERT INTO point_logs (user_id, delta, balance_after, reason, created_at) VALUES (?, ?, ?, ?, ?)",
                (bet["user_id"], credit, new_bal, reason, ts),
            )
        conn.commit()
    finally:
        conn.close()

    return jsonify(ok=True, bet_id=bet_id, outcome=outcome, credited=credit)


# ---------- Text-only Inquiries ----------
@app.post("/api/inquiry")
def submit_inquiry():
    data = request.get_json(silent=True) or {}
    message = str(data.get("message") or "").strip()[:1500]
    if not message:
        return jsonify(ok=False, error="문의 내용을 입력해 주세요."), 400

    conn = get_db()
    try:
        user = get_session_user(conn)
        name = f"{user['nickname']} ({user['username']})" if user else str(data.get("name") or "회원").strip()[:60]
        contact = str(data.get("contact") or "앱 내 문의함").strip()[:120]
        ts = now_str()
        user_id = str(request.headers.get("X-User") or "")[:80]
        cur = conn.execute(
            "INSERT INTO inquiries (created_at, name, contact, message, user_id, notified) VALUES (?, ?, ?, ?, ?, 0)",
            (ts, name, contact, message, user_id),
        )
        conn.commit()
        inq_id = cur.lastrowid
    finally:
        conn.close()
    return jsonify(ok=True, id=inq_id, created_at=ts)


@app.get("/api/inquiries")
def list_inquiries():
    conn = get_db()
    try:
        if not is_admin(conn):
            return jsonify(ok=False, error="운영자만 열람할 수 있습니다."), 403
        rows = conn.execute(
            "SELECT id, created_at, name, contact, message, notified FROM inquiries ORDER BY id DESC LIMIT 50"
        ).fetchall()
        items = [dict(r) for r in rows]
    finally:
        conn.close()
    return jsonify(ok=True, items=items)


@app.post("/api/inquiries/ack")
def ack_inquiries():
    conn = get_db()
    try:
        if not is_admin(conn):
            return jsonify(ok=False, error="권한이 없습니다."), 403
        conn.execute("UPDATE inquiries SET notified = 1 WHERE notified = 0")
        conn.commit()
    finally:
        conn.close()
    return jsonify(ok=True)



def auto_settle_from_matches(matches):
    """Automatically settle PENDING bets for matches that finished (status == FINAL) with numeric scores."""
    by_id = {}
    for m in (matches or []):
        if m.get("status") != "FINAL":
            continue
        hs = m.get("home", {}).get("score")
        as_ = m.get("away", {}).get("score")
        try:
            h_val = float(hs)
            a_val = float(as_)
        except (TypeError, ValueError):
            continue
        if h_val > a_val:
            by_id[str(m.get("id"))] = "home"
        elif a_val > h_val:
            by_id[str(m.get("id"))] = "away"
        else:
            by_id[str(m.get("id"))] = "draw"

    if not by_id:
        return 0

    settled = 0
    ts = now_str()
    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        pending = conn.execute("SELECT * FROM bets WHERE status = 'PENDING'").fetchall()
        for bet in pending:
            actual = by_id.get(str(bet["match_id"]))
            if not actual:
                continue
            outcome = "WON" if bet["pick_side"] == actual else "LOST"
            conn.execute("UPDATE bets SET status = ?, settled_at = ? WHERE id = ?", (outcome, ts, bet["id"]))
            if outcome == "WON":
                credit = bet["potential_payout"]
                urow = conn.execute("SELECT points FROM users WHERE id = ?", (bet["user_id"],)).fetchone()
                new_bal = (urow["points"] if urow else 0) + credit
                conn.execute("UPDATE users SET points = ? WHERE id = ?", (new_bal, bet["user_id"]))
                conn.execute(
                    "INSERT INTO point_logs (user_id, delta, balance_after, reason, created_at) VALUES (?, ?, ?, ?, ?)",
                    (bet["user_id"], credit, new_bal, f"경기 결과 자동 정산 적중 #{bet['id']} ({bet['pick_label']})", ts),
                )
            settled += 1
        conn.commit()
    except Exception:
        conn.rollback()
    finally:
        conn.close()
    return settled
