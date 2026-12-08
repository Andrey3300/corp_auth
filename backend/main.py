"""Korpus: a read-only, single-group EVE corporation pilot."""
from __future__ import annotations

import hmac
import json
import sqlite3
import threading
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlencode

from cryptography.fernet import Fernet
from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from . import demo, sso, sync
from .config import ROOT, Settings
from .constants import MODULE_PERMISSIONS, MODULE_SCOPES, PERMISSIONS
from .db import Database, audit, dump
from .security import (FLOW_COOKIE, SESSION_COOKIE, Principal, create_session, csrf_for,
                       get_principal, permissions_for, require_admin, require_csrf, require_permission, set_cookie, verify_mfa)


class AuthStart(BaseModel):
    purpose: str = 'login'
    modules: list[str] = Field(default_factory=list, max_length=7)


class MFAInput(BaseModel):
    code: str = Field(min_length=6, max_length=6)


class DemoLink(BaseModel):
    character_id: int | None = None


class AccessInput(BaseModel):
    user_id: str = Field(min_length=1, max_length=100)
    corporation_id: int = Field(gt=0, lt=2**63)
    permissions: list[str] = Field(max_length=4)


class RoleInput(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    permissions: list[str] = Field(max_length=4)


class AssignmentInput(BaseModel):
    user_id: str = Field(min_length=1, max_length=100)
    role_id: str = Field(min_length=1, max_length=100)
    corporation_id: int | None = Field(default=None, gt=0, lt=2**63)


def valid_id(value: int) -> int:
    if value <= 0 or value >= 2**63:
        raise HTTPException(404, 'Не найдено')
    return value


def character_dict(row) -> dict:
    return {'id': row['id'], 'name': row['name'], 'corporation_id': row['corporation_id'],
            'corporation_name': row['corporation_name'], 'is_primary': bool(row['is_primary']),
            'source_state': row['source_state'], 'scopes': json.loads(row['scopes']) if row['scopes'] else [],
            'source_updated_at': row['source_updated_at']}


def session_payload(request: Request, principal: Principal | None) -> dict:
    settings: Settings = request.app.state.settings
    result = {'mode': settings.mode, 'sso_configured': settings.sso_configured,
              'authenticated': bool(principal), 'user': None, 'characters': [], 'csrf': None}
    if not principal:
        return result
    with request.app.state.db.connection() as conn:
        chars = conn.execute('''SELECT c.*, s.state AS source_state, s.scopes AS scopes,
                             s.updated_at AS source_updated_at FROM characters c
                             LEFT JOIN sources s ON s.character_id=c.id
                             WHERE c.user_id=? ORDER BY c.is_primary DESC,c.created_at,c.id''',
                             (principal.user_id,)).fetchall()
    result.update(user={'id': principal.user_id, 'name': chars[0]['name'] if chars else 'Пилот',
                        'is_admin': principal.is_admin, 'mfa_verified': principal.mfa_verified,
                        'needs_mfa': principal.is_admin and not principal.mfa_verified},
                  characters=[character_dict(c) for c in chars], csrf=csrf_for(settings, principal.raw_session))
    return result


def accessible_permissions(db: Database, principal: Principal, corp_id: int) -> set[str]:
    return permissions_for(db, principal, corp_id)


def state_dict(row) -> dict | None:
    if not row:
        return None
    return {'module': row['module'], 'status': row['status'], 'last_success': row['last_success'],
            'next_allowed_at': row['next_allowed_at'], 'last_error': row['last_error'],
            'source_character_id': row['source_character_id'], 'complete': bool(row['complete']),
            'last_snapshot_count': row['last_snapshot_count']}


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    settings.validate()
    db = Database(settings.database_path)
    db.initialize()
    with db.connection() as conn:
        marker = conn.execute("SELECT value FROM app_metadata WHERE key='mode'").fetchone()
        if marker and marker['value'] != settings.mode:
            raise RuntimeError('Эта база создана для другого режима. Используйте отдельные базы demo и live.')
        conn.execute("INSERT OR IGNORE INTO app_metadata(key,value) VALUES('mode',?)", (settings.mode,))
        if not conn.execute("SELECT 1 FROM app_metadata WHERE key='owner_binding_v1'").fetchone():
            if not settings.demo:
                # Sessions from an older build cannot prove character ownership.
                conn.execute('DELETE FROM sessions')
                conn.execute("UPDATE sources SET state='reauthorize',last_error='Необходимо подтвердить владельца персонажа.' "
                             "WHERE character_id IN (SELECT id FROM characters WHERE owner_hash IS NULL OR owner_hash='')")
            conn.execute("INSERT INTO app_metadata(key,value) VALUES('owner_binding_v1','1')")
    if settings.demo:
        demo.seed(db)
    with db.connection() as conn:
        conn.execute("UPDATE events SET delivery_state='uncertain', delivery_error='Доставка прервалась при перезапуске; автоматический повтор отключён.' WHERE delivery_state='sending'")
    stop = threading.Event()

    def worker():
        if stop.wait(10):
            return
        while not stop.is_set():
            try:
                with db.connection() as conn:
                    corp_ids = [r['id'] for r in conn.execute('SELECT id FROM corporations').fetchall()]
                for corp_id in corp_ids:
                    if stop.is_set():
                        return
                    sync.sync_corporation(db, settings, corp_id)
            except Exception:
                # Avoid logging secrets or external request URLs.
                pass
            stop.wait(60)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        thread = None
        if settings.start_worker and not settings.demo:
            thread = threading.Thread(target=worker, name='esi-sync', daemon=True)
            thread.start()
        yield
        stop.set()
        if thread:
            thread.join(timeout=2)

    app = FastAPI(title='КОРПУС', docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.settings = settings
    app.state.db = db

    @app.middleware('http')
    async def security_headers(request: Request, call_next):
        path = request.url.path
        try:
            response = await call_next(request)
        finally:
            if path == '/api/auth/callback':
                # Uvicorn formats its access line when response headers are sent.
                # Strip codes/state from that line after the route has read them.
                # Reverse proxies must still be configured not to log query strings.
                request.scope['query_string'] = b''
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'no-referrer'
        csp = "default-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; img-src 'self' data:"
        if not settings.demo:
            # Live can also be exposed through a tunnel without the Caddy proxy.
            # Keep demo embeddable for local previews, but never frame live pages.
            csp += "; frame-ancestors 'none'"
            response.headers['X-Frame-Options'] = 'DENY'
        response.headers['Content-Security-Policy'] = csp
        response.headers['Permissions-Policy'] = 'camera=(), microphone=(), geolocation=()'
        if settings.secure_cookie:
            response.headers['Strict-Transport-Security'] = 'max-age=31536000'
        response.headers['Cache-Control'] = 'no-store' if path.startswith('/api/') else 'no-cache'
        return response

    @app.get('/api/health')
    def health():
        return {'ok': True, 'mode': settings.mode}

    @app.get('/api/session')
    def get_session(request: Request):
        return session_payload(request, get_principal(request, required=False))

    @app.post('/api/demo/login')
    def demo_login():
        if not settings.demo:
            raise HTTPException(404, 'Недоступно')
        response = JSONResponse({'ok': True})
        create_session(db, settings, response, demo.DEMO_USER)
        return response

    @app.post('/api/auth/logout')
    def logout(request: Request):
        principal = get_principal(request)
        require_csrf(request, principal)
        with db.connection() as conn:
            conn.execute('DELETE FROM sessions WHERE id_hash=?', (principal.session_hash,))
            audit(conn, principal.user_id, 'session.logout')
        response = JSONResponse({'ok': True})
        response.delete_cookie(SESSION_COOKIE, path='/', secure=settings.secure_cookie, httponly=True, samesite='lax')
        return response

    @app.post('/api/auth/mfa')
    def mfa(payload: MFAInput, request: Request):
        principal = get_principal(request)
        require_csrf(request, principal)
        verify_mfa(db, settings, principal, payload.code)
        return {'ok': True}

    @app.post('/api/auth/start')
    def auth_start(payload: AuthStart, request: Request):
        if not settings.sso_configured:
            raise HTTPException(503, 'Настройте EVE SSO на сервере. В демо-режиме реальная авторизация отключена.')
        if payload.purpose not in ('login', 'link', 'source'):
            raise HTTPException(400, 'Неизвестный тип авторизации')
        principal = get_principal(request, required=payload.purpose != 'login')
        scopes: list[str] = []
        if payload.purpose in ('link', 'source'):
            require_csrf(request, principal)
            if principal.is_admin:
                require_admin(principal)
        if payload.purpose == 'source':
            require_admin(principal)
            if not payload.modules or any(name not in MODULE_SCOPES for name in payload.modules):
                raise HTTPException(400, 'Выберите разрешения для источника')
            scopes = sorted({MODULE_SCOPES[name] for name in payload.modules})
        url, state = sso.authorization_url(settings, db, payload.purpose,
                                           principal.user_id if principal and payload.purpose != 'login' else None,
                                           principal.session_hash if principal and payload.purpose != 'login' else None,
                                           scopes)
        response = JSONResponse({'url': url})
        set_cookie(response, FLOW_COOKIE, state, settings, max_age=600, path='/api/auth/callback')
        return response

    @app.get('/api/auth/callback')
    def auth_callback(request: Request, state: str = '', code: str = '', error: str = ''):
        # Do not reflect upstream errors, authorization codes or state into the page/log.
        status = 'auth_error'
        principal = get_principal(request, required=False)
        response = RedirectResponse('/?auth=failed', status_code=303)
        try:
            if not settings.sso_configured:
                raise sso.ExternalError('SSO отключён')
            flow = sso.consume_flow(settings, db, state, request.cookies.get(FLOW_COOKIE, ''))
            if error or not code:
                raise sso.ExternalError('Авторизация отменена')
            if flow['purpose'] != 'login':
                if not principal or principal.user_id != flow['user_id'] or principal.session_hash != flow['session_hash']:
                    raise sso.ExternalError('Сессия изменилась')
                if principal.is_admin or flow['purpose'] == 'source':
                    require_admin(principal)
            tokens = sso.exchange_code(settings, code, flow['verifier'])
            claims = sso.validate_access_token(settings, tokens['access_token'])
            character_id = claims['character_id']
            if not set(flow['requested_scopes']).issubset(set(claims['scopes'])):
                raise sso.ExternalError('Не предоставлены необходимые разрешения')
            try:
                profile = sso.character_profile(settings, character_id)
            except sso.ExternalError:
                if flow['purpose'] == 'source':
                    raise
                profile = {'corporation_id': None, 'corporation_name': None, 'ticker': ''}
            now = int(time.time())
            with sso.source_lock(character_id), db.connection() as conn:
                conn.execute('BEGIN IMMEDIATE')
                existing = conn.execute('SELECT * FROM characters WHERE id=?', (character_id,)).fetchone()
                if existing and (not existing['owner_hash'] or not hmac.compare_digest(existing['owner_hash'], claims['owner_hash'])):
                    # An EVE character can be transferred to a different account.
                    # Never let its new owner inherit the old owner's site account.
                    conn.execute('DELETE FROM sessions WHERE user_id=?', (existing['user_id'],))
                    conn.execute("UPDATE sources SET state='reauthorize',last_error=? WHERE character_id=?",
                                 ('Владелец персонажа не совпадает или не был подтверждён.', character_id))
                    audit(conn, existing['user_id'], 'character.owner_mismatch', f'character={character_id}')
                    # Persist revocation even though the OAuth flow is rejected.
                    conn.commit()
                    raise sso.OwnerMismatch('Владелец персонажа не совпадает с прежней привязкой.')
                if flow['purpose'] == 'login':
                    user_id = existing['user_id'] if existing else uuid.uuid4().hex
                    if not existing:
                        conn.execute('INSERT INTO users(id,created_at) VALUES(?,?)', (user_id, now))
                        conn.execute('INSERT INTO characters(id,user_id,name,corporation_id,corporation_name,owner_hash,is_primary,created_at) VALUES(?,?,?,?,?,?,1,?)',
                                     (character_id, user_id, claims['name'], profile['corporation_id'], profile['corporation_name'], claims['owner_hash'], now))
                    else:
                        conn.execute('UPDATE characters SET name=?,corporation_id=COALESCE(?,corporation_id),corporation_name=COALESCE(?,corporation_name) WHERE id=?',
                                     (claims['name'], profile['corporation_id'], profile['corporation_name'], character_id))
                    audit(conn, user_id, 'eve.login', f'character={character_id}')
                    status = 'login'
                elif flow['purpose'] == 'link':
                    user_id = principal.user_id
                    if existing and existing['user_id'] != user_id:
                        raise sso.ExternalError('Этот персонаж уже привязан к другой учётной записи')
                    if not existing:
                        conn.execute('INSERT INTO characters(id,user_id,name,corporation_id,corporation_name,owner_hash,is_primary,created_at) VALUES(?,?,?,?,?,?,0,?)',
                                     (character_id, user_id, claims['name'], profile['corporation_id'], profile['corporation_name'], claims['owner_hash'], now))
                    else:
                        conn.execute('UPDATE characters SET name=?,corporation_id=COALESCE(?,corporation_id),corporation_name=COALESCE(?,corporation_name) WHERE id=?',
                                     (claims['name'], profile['corporation_id'], profile['corporation_name'], character_id))
                    audit(conn, user_id, 'character.linked', f'character={character_id}')
                    status = 'linked'
                else:
                    user_id = principal.user_id
                    if not existing or existing['user_id'] != user_id:
                        raise sso.ExternalError('Сначала привяжите персонажа к текущему пользователю')
                    refresh = tokens.get('refresh_token')
                    if not isinstance(refresh, str) or not refresh:
                        raise sso.ExternalError('EVE SSO не предоставил обновляемую авторизацию')
                    corp_id = profile['corporation_id']
                    encrypted = Fernet(settings.token_key.encode()).encrypt(refresh.encode()).decode()
                    conn.execute('UPDATE characters SET name=?,corporation_id=?,corporation_name=? WHERE id=?',
                                 (claims['name'], corp_id, profile['corporation_name'], character_id))
                    conn.execute('INSERT INTO corporations(id,name,ticker,created_at) VALUES(?,?,?,?) '
                                 'ON CONFLICT(id) DO UPDATE SET name=excluded.name,ticker=excluded.ticker',
                                 (corp_id, profile['corporation_name'], profile['ticker'], now))
                    conn.execute('INSERT INTO sources(character_id,corporation_id,refresh_token_encrypted,scopes,state,last_error,updated_at) VALUES(?,?,?,?,?,?,?) '
                                 'ON CONFLICT(character_id) DO UPDATE SET corporation_id=excluded.corporation_id,refresh_token_encrypted=excluded.refresh_token_encrypted,'
                                 'scopes=excluded.scopes,state=excluded.state,last_error=NULL,updated_at=excluded.updated_at',
                                 (character_id, corp_id, encrypted, dump(claims['scopes']), 'ready', None, now))
                    # A new source can unblock a missing-source state. Do not clear
                    # error cooldowns: an earlier page may still be cached by ESI.
                    conn.execute("UPDATE sync_states SET next_allowed_at=0 WHERE corporation_id=? AND status='no_source'", (corp_id,))
                    audit(conn, user_id, 'source.authorized', f'character={character_id}; corporation={corp_id}')
                    status = 'source'
            response = RedirectResponse('/?' + urlencode({'auth': status}), status_code=303)
            if flow['purpose'] == 'login':
                if principal:
                    with db.connection() as conn:
                        conn.execute('DELETE FROM sessions WHERE id_hash=?', (principal.session_hash,))
                create_session(db, settings, response, user_id)
        except sso.OwnerMismatch:
            response = RedirectResponse('/?auth=owner_changed', status_code=303)
        except HTTPException:
            response = RedirectResponse('/?auth=failed', status_code=303)
        except (sso.ExternalError, ValueError, KeyError, TypeError):
            response = RedirectResponse('/?auth=failed', status_code=303)
        finally:
            response.delete_cookie(FLOW_COOKIE, path='/api/auth/callback', secure=settings.secure_cookie, httponly=True, samesite='lax')
        return response

    @app.get('/api/corporations')
    def corporations(request: Request):
        principal = get_principal(request)
        with db.connection() as conn:
            corps = conn.execute('SELECT * FROM corporations ORDER BY name').fetchall()
        result = []
        for corp in corps:
            permissions = accessible_permissions(db, principal, corp['id'])
            if permissions:
                result.append({'id': corp['id'], 'name': corp['name'], 'ticker': corp['ticker'],
                               'permissions': sorted(permissions)})
        return result

    @app.get('/api/corporations/{corp_id}/overview')
    def overview(corp_id: int, request: Request):
        valid_id(corp_id)
        principal = get_principal(request)
        permissions = accessible_permissions(db, principal, corp_id)
        if not permissions:
            raise HTTPException(403, 'Нет доступа к корпорации')
        with db.connection() as conn:
            corp = conn.execute('SELECT * FROM corporations WHERE id=?', (corp_id,)).fetchone()
            if not corp:
                raise HTTPException(404, 'Корпорация не найдена')
            states = conn.execute('SELECT * FROM sync_states WHERE corporation_id=?', (corp_id,)).fetchall()
            counts = {}
            for module, permission in MODULE_PERMISSIONS.items():
                if permission in permissions:
                    counts[module] = conn.execute('SELECT COUNT(*) AS n FROM records WHERE corporation_id=? AND module=?',
                                                  (corp_id, module)).fetchone()['n']
            linked = None
            if 'members' in permissions:
                linked = conn.execute("SELECT COUNT(DISTINCT r.record_id) AS n FROM records r JOIN characters c ON CAST(c.id AS TEXT)=r.record_id WHERE r.corporation_id=? AND r.module='members'", (corp_id,)).fetchone()['n']
            total_balance = None
            if 'finance' in permissions:
                entries = conn.execute("SELECT data FROM records WHERE corporation_id=? AND module='wallets'", (corp_id,)).fetchall()
                if entries:
                    total_balance = sum(float(json.loads(r['data']).get('balance', 0)) for r in entries)
            sources = []
            if principal.is_admin:
                sources = [dict(r) for r in conn.execute('SELECT c.id,c.name,s.state,s.scopes,s.updated_at FROM sources s JOIN characters c ON c.id=s.character_id WHERE s.corporation_id=? ORDER BY s.updated_at DESC', (corp_id,)).fetchall()]
                for source in sources:
                    source['scopes'] = json.loads(source['scopes'])
        return {'corporation': {'id': corp['id'], 'name': corp['name'], 'ticker': corp['ticker']},
                'counts': counts, 'linked_members': linked, 'wallet_total': total_balance,
                'states': [state_dict(s) for s in states if MODULE_PERMISSIONS.get(s['module']) in permissions],
                'sources': sources, 'permissions': sorted(permissions)}

    @app.get('/api/corporations/{corp_id}/records/{module}')
    def records(corp_id: int, module: str, request: Request):
        valid_id(corp_id)
        principal = get_principal(request)
        permission = MODULE_PERMISSIONS.get(module)
        if not permission:
            raise HTTPException(404, 'Раздел не найден')
        require_permission(request, principal, corp_id, permission)
        with db.connection() as conn:
            if not conn.execute('SELECT 1 FROM corporations WHERE id=?', (corp_id,)).fetchone():
                raise HTTPException(404, 'Корпорация не найдена')
            state = conn.execute('SELECT * FROM sync_states WHERE corporation_id=? AND module=?', (corp_id, module)).fetchone()
            rows = conn.execute('SELECT record_id,data,observed_at FROM records WHERE corporation_id=? AND module=?', (corp_id, module)).fetchall()
            connected = {str(r['id']) for r in conn.execute('SELECT id FROM characters').fetchall()} if module == 'members' else set()
        result = []
        for row in rows:
            item = json.loads(row['data'])
            item['_observed_at'] = row['observed_at']
            if module == 'members':
                item['linked_to_site'] = row['record_id'] in connected
            if module == 'contracts' and state and state['last_success']:
                # Older databases may predate explicit snapshot markers.
                if not isinstance(item.get('_archived'), bool):
                    item['_archived'] = row['observed_at'] < state['last_success']
            result.append(item)
        return {'items': result, 'state': state_dict(state)}

    @app.get('/api/corporations/{corp_id}/events')
    def events(corp_id: int, request: Request):
        valid_id(corp_id)
        principal = get_principal(request)
        permissions = accessible_permissions(db, principal, corp_id)
        if not permissions:
            raise HTTPException(403, 'Нет доступа к корпорации')
        allowed_modules = [m for m, p in MODULE_PERMISSIONS.items() if p in permissions]
        placeholders = ','.join('?' for _ in allowed_modules)
        with db.connection() as conn:
            rows = conn.execute(f'SELECT id,module,kind,description,created_at,delivery_state,delivery_error FROM events WHERE corporation_id=? AND module IN ({placeholders}) ORDER BY created_at DESC,id DESC LIMIT 100',
                                (corp_id, *allowed_modules)).fetchall()
        return [dict(row) for row in rows]

    @app.post('/api/corporations/{corp_id}/sync')
    def run_sync(corp_id: int, request: Request, tasks: BackgroundTasks):
        valid_id(corp_id)
        principal = get_principal(request)
        require_csrf(request, principal)
        require_admin(principal)
        with db.connection() as conn:
            if not conn.execute('SELECT 1 FROM corporations WHERE id=?', (corp_id,)).fetchone():
                raise HTTPException(404, 'Корпорация не найдена')
            audit(conn, principal.user_id, 'sync.requested', f'corporation={corp_id}')
        tasks.add_task(sync.sync_corporation, db, settings, corp_id)
        return {'ok': True, 'message': 'Синхронизация запущена; интервалы кеша ESI соблюдаются.'}

    @app.post('/api/demo/link')
    def demo_link(payload: DemoLink, request: Request):
        principal = get_principal(request)
        require_csrf(request, principal)
        if not settings.demo:
            raise HTTPException(404, 'Недоступно')
        candidates = demo.MEMBERS + demo.LOGISTICS_MEMBERS
        with db.connection() as conn:
            conn.execute('BEGIN IMMEDIATE')
            attached = {r['id'] for r in conn.execute('SELECT id FROM characters').fetchall()}
            selected = next(((cid, name) for cid, name in candidates if cid not in attached and
                             (payload.character_id is None or payload.character_id == cid)), None)
            if not selected:
                raise HTTPException(409, 'Персонаж уже привязан или демонстрационный список закончился')
            cid, name = selected
            corp_id = demo.CORP_ID if cid in dict(demo.MEMBERS) else demo.LOGISTICS_ID
            corp_name = 'Aurora Expedition' if corp_id == demo.CORP_ID else 'Aurora Logistics'
            conn.execute('INSERT INTO characters(id,user_id,name,corporation_id,corporation_name,is_primary,created_at) VALUES(?,?,?,?,?,0,?)',
                         (cid, principal.user_id, name, corp_id, corp_name, int(time.time())))
            audit(conn, principal.user_id, 'demo.character_linked', f'character={cid}')
        return {'ok': True, 'name': name}

    @app.post('/api/me/characters/{char_id}/primary')
    def set_primary(char_id: int, request: Request):
        valid_id(char_id)
        principal = get_principal(request)
        require_csrf(request, principal)
        if principal.is_admin:
            require_admin(principal)
        with db.connection() as conn:
            conn.execute('BEGIN IMMEDIATE')
            if not conn.execute('SELECT 1 FROM characters WHERE id=? AND user_id=?', (char_id, principal.user_id)).fetchone():
                raise HTTPException(404, 'Персонаж не найден')
            conn.execute('UPDATE characters SET is_primary=0 WHERE user_id=?', (principal.user_id,))
            conn.execute('UPDATE characters SET is_primary=1 WHERE id=?', (char_id,))
            audit(conn, principal.user_id, 'character.primary', f'character={char_id}')
        return {'ok': True}

    @app.delete('/api/me/characters/{char_id}')
    def unlink_character(char_id: int, request: Request):
        valid_id(char_id)
        principal = get_principal(request)
        require_csrf(request, principal)
        if principal.is_admin:
            require_admin(principal)
        with sso.source_lock(char_id), db.connection() as conn:
            conn.execute('BEGIN IMMEDIATE')
            char = conn.execute('SELECT * FROM characters WHERE id=? AND user_id=?', (char_id, principal.user_id)).fetchone()
            if not char:
                raise HTTPException(404, 'Персонаж не найден')
            if not settings.demo and str(char_id) == settings.admin_character_id:
                raise HTTPException(409, 'Нельзя отвязать назначенного администратора без изменения серверной конфигурации')
            count = conn.execute('SELECT COUNT(*) AS n FROM characters WHERE user_id=?', (principal.user_id,)).fetchone()['n']
            if count <= 1:
                raise HTTPException(409, 'Сначала привяжите другого персонажа, чтобы не потерять вход')
            conn.execute('DELETE FROM characters WHERE id=?', (char_id,))
            if char['is_primary']:
                next_char = conn.execute('SELECT id FROM characters WHERE user_id=? ORDER BY created_at,id LIMIT 1', (principal.user_id,)).fetchone()
                conn.execute('UPDATE characters SET is_primary=1 WHERE id=?', (next_char['id'],))
            audit(conn, principal.user_id, 'character.unlinked', f'character={char_id}')
        return {'ok': True}

    @app.get('/api/admin/users')
    def users(request: Request):
        principal = get_principal(request)
        require_admin(principal)
        with db.connection() as conn:
            users = conn.execute('SELECT * FROM users ORDER BY created_at').fetchall()
            chars = conn.execute('SELECT id,user_id,name,corporation_id,corporation_name FROM characters ORDER BY name').fetchall()
            grants = conn.execute('SELECT user_id,corporation_id,permission FROM corporation_access').fetchall()
            assignments = conn.execute('''SELECT a.id,a.user_id,a.role_id,a.corporation_id,r.name AS role_name
                                          FROM role_assignments a JOIN roles r ON r.id=a.role_id''').fetchall()
        return [{'id': user['id'], 'characters': [dict(c) for c in chars if c['user_id'] == user['id']],
                 'grants': [dict(g) for g in grants if g['user_id'] == user['id']],
                 'assignments': [dict(a) for a in assignments if a['user_id'] == user['id']]} for user in users]

    @app.put('/api/admin/access')
    def set_access(payload: AccessInput, request: Request):
        principal = get_principal(request)
        require_csrf(request, principal)
        require_admin(principal)
        if any(p not in PERMISSIONS for p in payload.permissions):
            raise HTTPException(400, 'Неизвестное разрешение')
        with db.connection() as conn:
            conn.execute('BEGIN IMMEDIATE')
            if not conn.execute('SELECT 1 FROM users WHERE id=?', (payload.user_id,)).fetchone() or not conn.execute('SELECT 1 FROM corporations WHERE id=?', (payload.corporation_id,)).fetchone():
                raise HTTPException(404, 'Пользователь или корпорация не найдены')
            conn.execute('DELETE FROM corporation_access WHERE user_id=? AND corporation_id=?', (payload.user_id, payload.corporation_id))
            conn.executemany('INSERT INTO corporation_access(user_id,corporation_id,permission) VALUES(?,?,?)',
                             [(payload.user_id, payload.corporation_id, p) for p in sorted(set(payload.permissions))])
            audit(conn, principal.user_id, 'access.changed', f'user={payload.user_id}; corporation={payload.corporation_id}; permissions={",".join(sorted(set(payload.permissions)))}')
        return {'ok': True}

    @app.get('/api/admin/roles')
    def list_roles(request: Request):
        principal = get_principal(request)
        require_admin(principal)
        with db.connection() as conn:
            roles = conn.execute('SELECT * FROM roles ORDER BY name').fetchall()
            perms = conn.execute('SELECT role_id,permission FROM role_permissions').fetchall()
        return [{'id': r['id'], 'name': r['name'],
                 'permissions': sorted(p['permission'] for p in perms if p['role_id'] == r['id'])} for r in roles]

    def save_role(payload: RoleInput, principal: Principal, role_id: str | None = None):
        name = payload.name.strip()
        if not name or any(p not in PERMISSIONS for p in payload.permissions):
            raise HTTPException(400, 'Укажите название и допустимые разрешения')
        is_new = role_id is None
        role_id = role_id or uuid.uuid4().hex
        try:
            with db.connection() as conn:
                conn.execute('BEGIN IMMEDIATE')
                if not is_new and not conn.execute('SELECT 1 FROM roles WHERE id=?', (role_id,)).fetchone():
                    raise HTTPException(404, 'Роль не найдена')
                if is_new:
                    conn.execute('INSERT INTO roles(id,name,created_at) VALUES(?,?,?)', (role_id, name, int(time.time())))
                else:
                    conn.execute('UPDATE roles SET name=? WHERE id=?', (name, role_id))
                    conn.execute('DELETE FROM role_permissions WHERE role_id=?', (role_id,))
                conn.executemany('INSERT INTO role_permissions(role_id,permission) VALUES(?,?)',
                                 [(role_id, p) for p in sorted(set(payload.permissions))])
                audit(conn, principal.user_id, 'role.created' if is_new else 'role.changed',
                      f'role={role_id}; permissions={",".join(sorted(set(payload.permissions)))}')
        except sqlite3.IntegrityError as exc:
            raise HTTPException(409, 'Роль с таким названием уже существует') from exc
        return {'id': role_id, 'name': name, 'permissions': sorted(set(payload.permissions))}

    @app.post('/api/admin/roles')
    def create_role(payload: RoleInput, request: Request):
        principal = get_principal(request)
        require_csrf(request, principal)
        require_admin(principal)
        return save_role(payload, principal)

    @app.put('/api/admin/roles/{role_id}')
    def update_role(role_id: str, payload: RoleInput, request: Request):
        principal = get_principal(request)
        require_csrf(request, principal)
        require_admin(principal)
        return save_role(payload, principal, role_id)

    @app.delete('/api/admin/roles/{role_id}')
    def delete_role(role_id: str, request: Request):
        principal = get_principal(request)
        require_csrf(request, principal)
        require_admin(principal)
        with db.connection() as conn:
            if not conn.execute('SELECT 1 FROM roles WHERE id=?', (role_id,)).fetchone():
                raise HTTPException(404, 'Роль не найдена')
            conn.execute('DELETE FROM roles WHERE id=?', (role_id,))
            audit(conn, principal.user_id, 'role.deleted', f'role={role_id}')
        return {'ok': True}

    @app.post('/api/admin/assignments')
    def assign_role(payload: AssignmentInput, request: Request):
        principal = get_principal(request)
        require_csrf(request, principal)
        require_admin(principal)
        with db.connection() as conn:
            conn.execute('BEGIN IMMEDIATE')
            if not conn.execute('SELECT 1 FROM users WHERE id=?', (payload.user_id,)).fetchone() or not conn.execute('SELECT 1 FROM roles WHERE id=?', (payload.role_id,)).fetchone():
                raise HTTPException(404, 'Пользователь или роль не найдены')
            if payload.corporation_id is not None and not conn.execute('SELECT 1 FROM corporations WHERE id=?', (payload.corporation_id,)).fetchone():
                raise HTTPException(404, 'Корпорация не найдена')
            conn.execute('INSERT OR IGNORE INTO role_assignments(user_id,role_id,corporation_id) VALUES(?,?,?)',
                         (payload.user_id, payload.role_id, payload.corporation_id))
            audit(conn, principal.user_id, 'role.assigned',
                  f'user={payload.user_id}; role={payload.role_id}; scope={payload.corporation_id or "group"}')
        return {'ok': True}

    @app.delete('/api/admin/assignments/{assignment_id}')
    def remove_assignment(assignment_id: int, request: Request):
        principal = get_principal(request)
        require_csrf(request, principal)
        require_admin(principal)
        with db.connection() as conn:
            assignment = conn.execute('SELECT * FROM role_assignments WHERE id=?', (assignment_id,)).fetchone()
            if not assignment:
                raise HTTPException(404, 'Назначение не найдено')
            conn.execute('DELETE FROM role_assignments WHERE id=?', (assignment_id,))
            audit(conn, principal.user_id, 'role.revoked', f'user={assignment["user_id"]}; role={assignment["role_id"]}; scope={assignment["corporation_id"] or "group"}')
        return {'ok': True}

    @app.get('/api/admin/integrations')
    def integration_status(request: Request):
        principal = get_principal(request)
        require_admin(principal)
        return {'discord_configured': bool(settings.discord_bot_token and settings.discord_channel_id),
                'discord_channel_id': settings.discord_channel_id if settings.discord_channel_id else None,
                'mode': settings.mode}

    @app.post('/api/admin/discord/test')
    def discord_test(request: Request):
        principal = get_principal(request)
        require_csrf(request, principal)
        require_admin(principal)
        state, message = sync.test_discord(db, settings, '[КОРПУС] Тестовое уведомление. Подключение работает.')
        with db.connection() as conn:
            audit(conn, principal.user_id, 'discord.test', f'state={state}')
        return {'state': state, 'message': message}

    @app.get('/api/admin/audit')
    def audit_log(request: Request):
        principal = get_principal(request)
        require_admin(principal)
        with db.connection() as conn:
            rows = conn.execute('SELECT action,details,created_at FROM audit_log ORDER BY id DESC LIMIT 100').fetchall()
        return [dict(row) for row in rows]

    dist = ROOT / 'frontend' / 'dist'

    @app.get('/{path:path}', include_in_schema=False)
    def frontend(path: str):
        # API typos must never receive the HTML app.
        if path == 'api' or path.startswith('api/'):
            raise HTTPException(404, 'Не найдено')
        candidate = (dist / path).resolve()
        if dist.exists() and candidate.is_relative_to(dist.resolve()) and candidate.is_file():
            return FileResponse(candidate)
        index = dist / 'index.html'
        if index.exists():
            return FileResponse(index)
        return JSONResponse({'message': 'Интерфейс не собран. Выполните npm ci && npm run build в frontend/.'}, status_code=503)

    return app


app = create_app()
