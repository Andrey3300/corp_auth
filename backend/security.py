"""Server-side sessions, CSRF, administrator identity and TOTP."""
from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from dataclasses import dataclass

import pyotp
from fastapi import HTTPException, Request, Response

from .config import Settings
from .db import Database, audit

SESSION_COOKIE = 'korpus_session'
FLOW_COOKIE = 'korpus_oauth'
SESSION_SECONDS = 12 * 60 * 60
MFA_SECONDS = 30 * 60


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def csrf_for(settings: Settings, raw_session: str) -> str:
    return hmac.new(settings.session_secret.encode(), raw_session.encode(), hashlib.sha256).hexdigest()


def set_cookie(response: Response, name: str, value: str, settings: Settings, *, max_age: int, path: str = '/') -> None:
    response.set_cookie(name, value, httponly=True, secure=settings.secure_cookie,
                        samesite='lax', max_age=max_age, path=path)


def create_session(db: Database, settings: Settings, response: Response, user_id: str) -> None:
    token = secrets.token_urlsafe(48)
    now = int(time.time())
    with db.connection() as conn:
        conn.execute('INSERT INTO sessions(id_hash,user_id,expires_at,mfa_at) VALUES(?,?,?,?)',
                     (digest(token), user_id, now + SESSION_SECONDS, None))
        audit(conn, user_id, 'session.login')
    set_cookie(response, SESSION_COOKIE, token, settings, max_age=SESSION_SECONDS)


@dataclass
class Principal:
    user_id: str
    session_hash: str
    raw_session: str
    is_admin: bool
    mfa_verified: bool


def get_principal(request: Request, required: bool = True) -> Principal | None:
    settings: Settings = request.app.state.settings
    db: Database = request.app.state.db
    token = request.cookies.get(SESSION_COOKIE, '')
    if not token or len(token) > 256:
        if required:
            raise HTTPException(401, 'Требуется вход')
        return None
    now = int(time.time())
    session_hash = digest(token)
    with db.connection() as conn:
        row = conn.execute('SELECT * FROM sessions WHERE id_hash=? AND expires_at>?', (session_hash, now)).fetchone()
        if not row:
            if required:
                raise HTTPException(401, 'Сессия истекла. Войдите снова')
            return None
        is_admin = bool(conn.execute('SELECT 1 FROM characters WHERE user_id=? AND id=?',
                                     (row['user_id'], int(settings.admin_character_id))).fetchone())
    return Principal(row['user_id'], session_hash, token, is_admin,
                     bool(row['mfa_at'] and int(row['mfa_at']) >= now - MFA_SECONDS))


def require_csrf(request: Request, principal: Principal) -> None:
    expected = csrf_for(request.app.state.settings, principal.raw_session)
    provided = request.headers.get('X-CSRF-Token', '')
    if not provided or not hmac.compare_digest(expected, provided):
        raise HTTPException(403, 'Проверка безопасности сессии не пройдена')


def require_admin(principal: Principal) -> None:
    if not principal.is_admin:
        raise HTTPException(403, 'Требуются права администратора')
    if not principal.mfa_verified:
        raise HTTPException(403, 'Подтвердите вход администратора одноразовым кодом')


def permissions_for(db: Database, principal: Principal, corp_id: int) -> set[str]:
    """Union site grants scoped to this corporation or the one whole group."""
    from .constants import CORPORATE_PERMISSIONS, PERMISSIONS
    if principal.is_admin:
        require_admin(principal)
    with db.connection() as conn:
        rows = conn.execute('''
            SELECT permission FROM corporation_access WHERE user_id=? AND corporation_id=?
            UNION
            SELECT rp.permission FROM role_assignments ra
            JOIN role_permissions rp ON rp.role_id=ra.role_id
            WHERE ra.user_id=? AND (ra.corporation_id IS NULL OR ra.corporation_id=?)
        ''', (principal.user_id, corp_id, principal.user_id, corp_id)).fetchall()
    permissions = {r['permission'] for r in rows if r['permission'] in PERMISSIONS}
    # This function covers corporate endpoints. Personal access has a separate
    # consent, scope and MFA check in pilots.py; do not mix those grants here.
    return permissions | (set(CORPORATE_PERMISSIONS) if principal.is_admin else set())


def require_permission(request: Request, principal: Principal, corp_id: int, permission: str) -> None:
    if permission not in permissions_for(request.app.state.db, principal, corp_id):
        raise HTTPException(403, 'Нет доступа к этому разделу корпорации')


def verify_mfa(db: Database, settings: Settings, principal: Principal, code: str) -> None:
    if not principal.is_admin:
        raise HTTPException(403, 'Подтверждение недоступно')
    now = int(time.time())
    if len(code) != 6 or not code.isdigit():
        raise HTTPException(400, 'Введите шесть цифр из приложения-аутентификатора')
    totp = pyotp.TOTP(settings.admin_totp_secret)
    current_counter = now // totp.interval
    matches = [counter for counter in (current_counter - 1, current_counter, current_counter + 1)
               if hmac.compare_digest(totp.at(counter * totp.interval), code)]
    with db.connection() as conn:
        conn.execute('BEGIN IMMEDIATE')
        # Use the administrator user ID as the throttle key: opening a new session
        # must not reset failed attempts.
        throttle_key = principal.user_id
        row = conn.execute('SELECT * FROM mfa_attempts WHERE session_hash=?', (throttle_key,)).fetchone()
        if row and row['locked_until'] > now:
            raise HTTPException(429, 'Слишком много попыток. Попробуйте позже')
        counter = matches[0] if matches else -1
        used = counter >= 0 and conn.execute('SELECT 1 FROM mfa_used_codes WHERE counter=?', (counter,)).fetchone()
        if counter < 0 or used:
            fails = (row['failures'] if row and row['locked_until'] == 0 else 0) + 1
            locked = now + 300 if fails >= 5 else 0
            conn.execute('INSERT INTO mfa_attempts(session_hash,failures,locked_until) VALUES(?,?,?) '
                         'ON CONFLICT(session_hash) DO UPDATE SET failures=excluded.failures,locked_until=excluded.locked_until',
                         (throttle_key, fails, locked))
            audit(conn, principal.user_id, 'admin.mfa_failed')
            # Commit intentionally before returning the error so the throttle persists.
            conn.commit()
            raise HTTPException(401, 'Код неверный или уже использован')
        conn.execute('INSERT INTO mfa_used_codes(counter,used_at) VALUES(?,?)', (counter, now))
        conn.execute('DELETE FROM mfa_used_codes WHERE used_at<?', (now - 3600,))
        conn.execute('DELETE FROM mfa_attempts WHERE session_hash=?', (throttle_key,))
        conn.execute('UPDATE sessions SET mfa_at=? WHERE id_hash=?', (now, principal.session_hash))
        audit(conn, principal.user_id, 'admin.mfa_verified')
