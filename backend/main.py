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
from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, Field

from . import corporate_contracts, corporate_sync, pilots, pilot_details, pilot_scheduler, pilot_sync, public_pilots, sso, sync
from .build import frontend_build_error
from .config import ROOT, Settings
from .constants import APP_BUILD, APP_REVISION, CORPORATE_PERMISSIONS, MODULE_PERMISSIONS, MODULE_SCOPES, PERMISSIONS
from .corporate_catalog import EXTENDED_CATEGORIES, EXTENDED_MODULES, EXTENDED_SCOPES, disclosure as corporate_disclosure
from .db import Database, audit, dump
from .pilot_catalog import CURRENT_SHARING_POLICY, LEGACY_SHARING_POLICY, PILOT_DETAILS, PILOT_SCOPES, disclosure
from .name_resolver import NameResolver
from .security import (FLOW_COOKIE, SESSION_COOKIE, Principal, create_session, csrf_for,
                       get_principal, permissions_for, require_admin, require_csrf, require_permission, set_cookie, verify_mfa)


class AuthStart(BaseModel):
    purpose: str = 'login'
    modules: list[str] = Field(default_factory=list, max_length=7)
    # Explicit recovery/identity-only choice, never silently downscope a grant.
    basic: bool = False


class MFAInput(BaseModel):
    code: str = Field(min_length=6, max_length=6)


class AccessInput(BaseModel):
    user_id: str = Field(min_length=1, max_length=100)
    corporation_id: int = Field(gt=0, lt=2**63)
    permissions: list[str] = Field(max_length=len(CORPORATE_PERMISSIONS))


class RoleInput(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    permissions: list[str] = Field(max_length=len(PERMISSIONS))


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
    corporate_scopes = set(MODULE_SCOPES.values())
    if settings.corporate_extended_enabled:
        corporate_scopes.update(EXTENDED_SCOPES)
    result = {'mode': settings.mode, 'build': APP_BUILD, 'revision': APP_REVISION, 'sso_configured': settings.sso_configured,
              'pilot_data_enabled': settings.pilot_data_enabled,
              'corporate_extended_enabled': settings.corporate_extended_enabled,
              'pilot_disclosure': disclosure() if settings.pilot_data_enabled else [],
              'corporate_disclosure': corporate_disclosure() if settings.corporate_extended_enabled else [],
              'corporate_scopes': sorted(corporate_scopes) if (settings.pilot_data_enabled or settings.corporate_extended_enabled) else [],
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
            'last_snapshot_count': row['last_snapshot_count'],
            'last_attempt_at': row['last_attempt_at'], 'last_error_at': row['last_error_at']}


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    settings.validate()
    db = Database(settings.database_path)
    # Validate name-cache crypto before changing an existing database. The
    # resolver constructor has no database or network side effects.
    names = NameResolver(db, settings)
    db.initialize()
    detail_refreshes = pilot_details.DetailRefreshQueue(db, settings)
    pilot_jobs = pilot_scheduler.PilotScheduler(db, settings)
    with db.connection() as conn:
        # Keep the legacy marker to reject incompatible databases on later starts.
        conn.execute("INSERT OR IGNORE INTO app_metadata(key,value) VALUES('mode','live')")
        if not conn.execute("SELECT 1 FROM app_metadata WHERE key='owner_binding_v1'").fetchone():
            # Sessions from an older build cannot prove character ownership.
            conn.execute('DELETE FROM sessions')
            conn.execute("UPDATE sources SET state='reauthorize',last_error='Необходимо подтвердить владельца персонажа.' "
                         "WHERE character_id IN (SELECT id FROM characters WHERE owner_hash IS NULL OR owner_hash='')")
            conn.execute("INSERT INTO app_metadata(key,value) VALUES('owner_binding_v1','1')")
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
                    conn.execute("DELETE FROM app_metadata WHERE key LIKE 'pilot_revoked:%' AND CAST(value AS INTEGER)<?",
                                 (time.time_ns() // 1_000_000 - 620_000,))
                for corp_id in corp_ids:
                    if stop.is_set():
                        return
                    sync.sync_corporation(db, settings, corp_id)
            except Exception:
                # Avoid logging secrets or external request URLs.
                pass
            stop.wait(60)

    def corporate_extended_worker():
        if stop.wait(15):
            return
        while not stop.is_set():
            try:
                with db.connection() as conn:
                    corps = [row['id'] for row in conn.execute('SELECT id FROM corporations ORDER BY id')]
                for corp_id in corps:
                    if stop.is_set():
                        return
                    try:
                        corporate_sync.sync_corporation(db, settings, corp_id)
                    except Exception:
                        # Do not log corporate data, tokens, or ESI URLs.
                        continue
            except Exception:
                pass
            stop.wait(60)

    def detail_refresh_worker():
        while not stop.wait(5):
            try:
                detail_refreshes.run_once()
            except Exception:
                # Never log private identifiers, response contents or tokens.
                stop.wait(60)

    def name_worker():
        # A queue of public IDs is populated only from authorized snapshots.
        # Resolution is independent of private collection and never blocks a page.
        while not stop.wait(3):
            try:
                names.run_once()
            except Exception:
                # Retain queued IDs; never log IDs from private snapshots.
                stop.wait(60)

    def attach_names(result: dict) -> dict:
        if result.get('items') is not None:
            try:
                result['names'], result['names_pending'] = names.for_payload(result['items'])
            except (sqlite3.Error, ValueError, TypeError):
                # Showing the saved snapshot is more important than enrichment.
                result['names'], result['names_pending'] = {}, False
        return result

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        threads = []
        if settings.start_worker:
            threads.append(threading.Thread(target=worker, name='esi-sync', daemon=True))
            threads.append(threading.Thread(target=name_worker, name='eve-public-names', daemon=True))
            if settings.pilot_data_enabled:
                threads.append(threading.Thread(target=pilot_jobs.run, name='pilot-esi-sync', daemon=True))
                threads.append(threading.Thread(target=detail_refresh_worker, name='pilot-detail-refresh', daemon=True))
            if settings.corporate_extended_enabled:
                threads.append(threading.Thread(target=corporate_extended_worker, name='corporate-extra-sync', daemon=True))
            for thread in threads:
                thread.start()
        yield
        stop.set()
        pilot_jobs.close()
        for thread in threads:
            thread.join(timeout=2)

    app = FastAPI(title='КОРПУС', docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.settings = settings
    app.state.db = db
    app.state.names = names
    app.state.detail_refreshes = detail_refreshes
    app.state.pilot_jobs = pilot_jobs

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
        csp = "default-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; img-src 'self' data:; frame-ancestors 'none'"
        # The application may be exposed through a tunnel without Caddy.
        response.headers['X-Frame-Options'] = 'DENY'
        response.headers['X-Korpus-Build'] = APP_BUILD
        response.headers['Content-Security-Policy'] = csp
        response.headers['Permissions-Policy'] = 'camera=(), microphone=(), geolocation=()'
        if settings.secure_cookie:
            response.headers['Strict-Transport-Security'] = 'max-age=31536000'
        response.headers['Cache-Control'] = 'no-store' if path.startswith('/api/') else 'no-cache'
        return response

    @app.get('/api/health')
    def health():
        return {'ok': True, 'mode': settings.mode, 'build': APP_BUILD, 'revision': APP_REVISION}

    @app.get('/api/session')
    def get_session(request: Request):
        return session_payload(request, get_principal(request, required=False))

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
            raise HTTPException(503, 'Настройте EVE SSO на сервере.')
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
            if payload.basic or not payload.modules or any(name not in MODULE_SCOPES for name in payload.modules):
                raise HTTPException(400, 'Выберите разрешения для источника')
            scopes = sorted({MODULE_SCOPES[name] for name in payload.modules})
        if settings.pilot_data_enabled and not payload.basic:
            # Full disclosed request. Extensions are included only after a
            # separate server opt-in and registration of their CCP scopes.
            scopes = set(PILOT_SCOPES) | set(MODULE_SCOPES.values())
            if settings.corporate_extended_enabled:
                scopes.update(EXTENDED_SCOPES)
            scopes = sorted(scopes)
        elif payload.purpose == 'source' and settings.corporate_extended_enabled:
            # With personal sync off, sources still explicitly approve every
            # enabled corporate section at once. No write scopes are requested.
            scopes = sorted(set(MODULE_SCOPES.values()) | set(EXTENDED_SCOPES))
        policy = (CURRENT_SHARING_POLICY if settings.pilot_data_enabled and set(PILOT_SCOPES).issubset(scopes)
                  else LEGACY_SHARING_POLICY)
        url, state = sso.authorization_url(settings, db, payload.purpose,
                                           principal.user_id if principal and payload.purpose != 'login' else None,
                                           principal.session_hash if principal and payload.purpose != 'login' else None,
                                           scopes, sharing_policy=policy)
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
            if flow.get('sharing_policy') not in (LEGACY_SHARING_POLICY, CURRENT_SHARING_POLICY):
                raise sso.ExternalError('Неизвестные условия авторизации. Начните заново.')
            if error or not code:
                raise sso.ExternalError('Авторизация отменена')
            if flow['purpose'] != 'login':
                if not principal or principal.user_id != flow['user_id'] or principal.session_hash != flow['session_hash']:
                    raise sso.ExternalError('Сессия изменилась')
                if principal.is_admin or flow['purpose'] == 'source':
                    require_admin(principal)
            with sso.exchange_authorization(settings, code, flow['verifier']) as (tokens, claims):
                character_id = claims['character_id']
                personal_requested = settings.pilot_data_enabled and set(PILOT_SCOPES).issubset(flow['requested_scopes'])
                # Serialize affiliation, grant replacement, unlink and collectors.
                with sso.source_lock(character_id):
                    source_before = pilot_before = None
                    if flow['requested_scopes']:
                        # A successfully exchanged, signed scoped grant may have
                        # invalidated the old refresh token already. Persist a
                        # fail-closed marker *before* later checks/network/DB work;
                        # successful callbacks restore only the appropriate rows.
                        with sso.snapshot_lock(character_id), db.connection() as conn:
                            conn.execute('BEGIN IMMEDIATE')
                            source_before = conn.execute('SELECT state,scopes FROM sources WHERE character_id=?', (character_id,)).fetchone()
                            pilot_before = conn.execute('SELECT state FROM pilot_authorizations WHERE character_id=?', (character_id,)).fetchone()
                            conn.execute("UPDATE sources SET state='reauthorize',last_error=? WHERE character_id=?",
                                         ('Новая авторизация не завершена; повторите подключение источника.', character_id))
                            conn.execute("UPDATE pilot_authorizations SET state='reauthorize' WHERE character_id=?", (character_id,))
                    if flow['purpose'] != 'login':
                        # The flow can wait on a collector or SSO. Do not link
                        # or alter a source after the initiating session expires.
                        principal = get_principal(request, required=False)
                        if not principal or principal.user_id != flow['user_id'] or principal.session_hash != flow['session_hash']:
                            raise sso.ExternalError('Сессия изменилась')
                        if principal.is_admin or flow['purpose'] == 'source':
                            require_admin(principal)
                    with db.connection() as conn:
                        if sso.flow_precedes_personal_removal(conn, flow, character_id):
                            raise sso.ExternalError('Данные персонажа были удалены после начала этой авторизации. Начните заново.')
                    if not set(flow['requested_scopes']).issubset(set(claims['scopes'])):
                        raise sso.ExternalError('Не предоставлены необходимые разрешения')
                    verified_corp, verified_at = None, None
                    if personal_requested:
                        try:
                            verified_corp, verified_at = pilot_sync.verified_corporation(db, settings, character_id)
                            profile = pilot_sync.corporation_profile(db, settings, verified_corp)
                        except sso.ExternalError:
                            if flow['purpose'] == 'source':
                                raise
                            # Current-policy group access does not depend on
                            # affiliation. Legacy and corporation-scoped roles
                            # remain closed until their checks can be satisfied.
                            profile = {'corporation_id': None, 'corporation_name': None, 'ticker': ''}
                    else:
                        try:
                            profile = sso.character_profile(settings, character_id)
                        except sso.ExternalError:
                            if flow['purpose'] == 'source':
                                raise
                            profile = {'corporation_id': None, 'corporation_name': None, 'ticker': ''}
                    now = int(time.time())
                    with sso.snapshot_lock(character_id), db.connection() as conn:
                        conn.execute('BEGIN IMMEDIATE')
                        existing = conn.execute('SELECT * FROM characters WHERE id=?', (character_id,)).fetchone()
                        if existing and (not existing['owner_hash'] or not hmac.compare_digest(existing['owner_hash'], claims['owner_hash'])):
                            # An EVE character can be transferred to a different account.
                            # Never let its new owner inherit the old owner's site account.
                            conn.execute('DELETE FROM sessions WHERE user_id=?', (existing['user_id'],))
                            conn.execute("UPDATE sources SET state='reauthorize',last_error=? WHERE character_id=?",
                                         ('Владелец персонажа не совпадает или не был подтверждён.', character_id))
                            conn.execute("UPDATE pilot_authorizations SET state='reauthorize' WHERE character_id=?", (character_id,))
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
                            # Keep existing error cooldowns; only a missing-source state is unblocked.
                            conn.execute("UPDATE sync_states SET next_allowed_at=0 WHERE corporation_id=? AND status='no_source'", (corp_id,))
                            conn.execute("UPDATE corporate_extended_snapshots SET next_allowed_at=0 WHERE corporation_id=? AND status='no_source'", (corp_id,))
                            conn.execute("UPDATE corporate_contract_details SET next_allowed_at=0 WHERE corporation_id=? AND status='no_source'", (corp_id,))
                            audit(conn, user_id, 'source.authorized', f'character={character_id}; corporation={corp_id}')
                            status = 'source'
                        if personal_requested:
                            refresh = tokens.get('refresh_token')
                            if not isinstance(refresh, str) or not refresh:
                                raise sso.ExternalError('EVE SSO не предоставил обновляемую авторизацию')
                            encrypted = Fernet(settings.token_key.encode()).encrypt(refresh.encode()).decode()
                            # Both rows always carry the same token generation. A broad
                            # login never silently removes existing corporate scopes.
                            conn.execute('UPDATE sources SET refresh_token_encrypted=?,scopes=?,updated_at=? WHERE character_id=?',
                                         (encrypted, dump(claims['scopes']), now, character_id))
                            if flow['purpose'] == 'source':
                                conn.execute("UPDATE sources SET state='ready',last_error=NULL WHERE character_id=?", (character_id,))
                            elif source_before and source_before['state'] == 'ready':
                                # A prior source may have broader scopes (for
                                # example after an extension was disabled). A
                                # normal pilot login must not silently claim that
                                # the narrowed source still has those rights.
                                if set(json.loads(source_before['scopes'])).issubset(claims['scopes']):
                                    conn.execute("UPDATE sources SET state='ready',last_error=NULL WHERE character_id=?", (character_id,))
                                else:
                                    conn.execute("UPDATE sources SET state='reauthorize',last_error=? WHERE character_id=?",
                                                 ('Новая авторизация не содержит прежние права источника; проверьте настройки и подключите его заново.', character_id))
                            conn.execute('''INSERT INTO pilot_authorizations(character_id,refresh_token_encrypted,scopes,state,
                                         consent_corporation_id,verified_corporation_id,corporation_checked_at,updated_at,sharing_policy)
                                         VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(character_id) DO UPDATE SET
                                         refresh_token_encrypted=excluded.refresh_token_encrypted,scopes=excluded.scopes,
                                         state=excluded.state,consent_corporation_id=excluded.consent_corporation_id,
                                         verified_corporation_id=excluded.verified_corporation_id,
                                         corporation_checked_at=excluded.corporation_checked_at,updated_at=excluded.updated_at,
                                         sharing_policy=excluded.sharing_policy''',
                                         (character_id, encrypted, dump(claims['scopes']), 'ready',
                                          verified_corp, verified_corp, verified_at, now, flow['sharing_policy']))
                            conn.execute('DELETE FROM app_metadata WHERE key=?', (f'pilot_error_pause:{character_id}',))
                            audit(conn, user_id, 'pilot.authorized', f'character={character_id}')
                        elif flow['purpose'] == 'source':
                            # If a narrowed corporate authorization replaced the grant,
                            # never continue using an obsolete personal refresh token.
                            if pilot_before:
                                state = pilot_before['state'] if set(PILOT_SCOPES).issubset(claims['scopes']) else 'reauthorize'
                                conn.execute('UPDATE pilot_authorizations SET refresh_token_encrypted=?,scopes=?,state=?,updated_at=? WHERE character_id=?',
                                             (encrypted, dump(claims['scopes']), state, now, character_id))
            response = RedirectResponse('/?' + urlencode({'auth': status}), status_code=303)
            if flow['purpose'] == 'login':
                if principal:
                    with db.connection() as conn:
                        conn.execute('DELETE FROM sessions WHERE id_hash=?', (principal.session_hash,))
                create_session(db, settings, response, user_id)
            if personal_requested and settings.start_worker:
                # The transaction and login session have succeeded. Existing
                # jobs remain recoverable by the periodic/startup scan.
                pilot_jobs.wake(character_id)
        except sso.OwnerMismatch:
            response = RedirectResponse('/?auth=owner_changed', status_code=303)
        except HTTPException:
            response = RedirectResponse('/?auth=failed', status_code=303)
        except (sso.ExternalError, ValueError, KeyError, TypeError, sqlite3.Error):
            response = RedirectResponse('/?auth=failed', status_code=303)
        finally:
            response.delete_cookie(FLOW_COOKIE, path='/api/auth/callback', secure=settings.secure_cookie, httponly=True, samesite='lax')
        return response

    @app.get('/api/pilots')
    def pilot_directory(request: Request, offset: int = Query(default=0, ge=0, le=1000000000),
                        limit: int = Query(default=50, ge=1, le=200),
                        q: str = Query(default='', max_length=100)):
        return pilots.directory(db, settings, get_principal(request), offset, limit, q)

    @app.get('/api/pilots/{char_id}')
    def pilot_profile(char_id: int, request: Request):
        valid_id(char_id)
        get_principal(request)
        with sso.snapshot_lock(char_id):
            principal = get_principal(request)
            result = pilots.profile(db, settings, principal, char_id)
            # Do not reveal a collection problem for a roster-only identity to
            # users who have no right to the character's personal categories.
            result['worker_error'] = bool(settings.start_worker and settings.pilot_data_enabled and
                                          (result['pilot']['owned'] or result['categories'] or principal.is_admin) and
                                          pilot_jobs.has_error(char_id))
            return result

    @app.get('/api/pilots/{char_id}/portrait')
    def pilot_portrait(char_id: int, request: Request):
        valid_id(char_id)
        principal = get_principal(request)
        pilots.pilot_context(db, settings, principal, char_id)
        try:
            image, media_type = sso.character_portrait(settings, char_id)
        except sso.ExternalError as exc:
            raise HTTPException(503, exc.message) from exc
        pilots.pilot_context(db, settings, get_principal(request), char_id)
        return Response(image, media_type=media_type)

    @app.post('/api/pilots/{char_id}/public/{kind}')
    def pilot_public(char_id: int, kind: str, request: Request):
        valid_id(char_id)
        principal = get_principal(request)
        require_csrf(request, principal)
        if kind not in public_pilots.PUBLIC_KINDS:
            raise HTTPException(404, 'Раздел не найден')
        with sso.source_lock(char_id):
            principal = get_principal(request)
            require_csrf(request, principal)
            pilots.pilot_context(db, settings, principal, char_id)
            try:
                result = public_pilots.load(db, settings, char_id, kind)
            except sso.ExternalError as exc:
                status = exc.status if exc.status in (403, 404, 429) else 503
                raise HTTPException(status, exc.message) from exc
            # A role, roster entry, session or MFA could change while ESI waits.
            principal = get_principal(request)
            require_csrf(request, principal)
            pilots.pilot_context(db, settings, principal, char_id)
            return pilots.browser_numbers(result)

    @app.get('/api/pilots/{char_id}/data/{module}')
    def pilot_data(char_id: int, module: str, request: Request,
                   offset: int = Query(default=0, ge=0, le=1000000000),
                   limit: int = Query(default=100, ge=1, le=200),
                   journal_filter: str = Query(default='all', max_length=32)):
        valid_id(char_id)
        get_principal(request)
        with sso.snapshot_lock(char_id):
            principal = get_principal(request)
            result = pilots.module_data(db, settings, principal, char_id, module, offset, limit, journal_filter)
            # Decrypting a large page can take time. Revalidate the session and
            # role after that work, not only before waiting for the lock.
            principal = get_principal(request)
            _module, context = pilots.authorize_module(db, settings, principal, char_id, module)
            if result['items'] is not None:
                with db.connection() as conn:
                    state = conn.execute('''SELECT status,data_encrypted IS NOT NULL AS has_data FROM pilot_snapshots
                                            WHERE character_id=? AND module=?''', (char_id, module)).fetchone()
                if not state or not state['has_data'] or state['status'] == 'forbidden':
                    raise HTTPException(404, 'Раздел недоступен')
            result = attach_names(result)
            # Enrichment itself can take time (large lists/SQLite contention).
            principal = get_principal(request)
            _module, context = pilots.authorize_module(db, settings, principal, char_id, module)
            if not context['owned'] and result['items'] is not None:
                with db.connection() as conn:
                    audit(conn, principal.user_id, 'pilot.data_viewed', f'character={char_id}; category={module}')
            return result

    @app.post('/api/me/characters/{char_id}/personal/sync')
    def sync_personal(char_id: int, request: Request, tasks: BackgroundTasks):
        valid_id(char_id)
        principal = get_principal(request)
        require_csrf(request, principal)
        if principal.is_admin:
            require_admin(principal)
        if not settings.pilot_data_enabled:
            raise HTTPException(404, 'Личные данные отключены')
        with db.connection() as conn:
            if not conn.execute('SELECT 1 FROM characters WHERE id=? AND user_id=?', (char_id, principal.user_id)).fetchone():
                raise HTTPException(404, 'Персонаж не найден')
            if not conn.execute("SELECT 1 FROM pilot_authorizations WHERE character_id=? AND state='ready'", (char_id,)).fetchone():
                raise HTTPException(409, 'Личный доступ не авторизован')
        tasks.add_task(pilot_sync.sync_pilot, db, settings, char_id)
        return {'ok': True, 'message': 'Проверим доступные разделы с учётом пауз и кеша ESI.'}

    @app.delete('/api/me/characters/{char_id}/personal')
    def stop_personal(char_id: int, request: Request):
        valid_id(char_id)
        principal = get_principal(request)
        require_csrf(request, principal)
        if principal.is_admin:
            require_admin(principal)
        with sso.source_lock(char_id), sso.snapshot_lock(char_id), db.connection() as conn:
            principal = get_principal(request)
            require_csrf(request, principal)
            if principal.is_admin:
                require_admin(principal)
            conn.execute('BEGIN IMMEDIATE')
            if not conn.execute('SELECT 1 FROM characters WHERE id=? AND user_id=?', (char_id, principal.user_id)).fetchone():
                raise HTTPException(404, 'Персонаж не найден')
            # Cascades delete encrypted snapshots and saved mail bodies. Do not
            # revoke a CCP-wide grant that may also run a corporate source.
            sso.mark_personal_removal(conn, char_id)
            conn.execute('DELETE FROM pilot_authorizations WHERE character_id=?', (char_id,))
            # Also clear the optional public cache; it may be fetched again only
            # by a user who can still see this character's site identity.
            conn.execute('DELETE FROM pilot_public_cache WHERE character_id=?', (char_id,))
            conn.execute('DELETE FROM app_metadata WHERE key IN (?,?,?,?,?)',
                         (f'pilot_corp_retry:{char_id}', f'pilot_mail_next:{char_id}', f'pilot_detail_next:{char_id}',
                          f'pilot_detail_turn:{char_id}', f'pilot_error_pause:{char_id}'))
            audit(conn, principal.user_id, 'pilot.personal_disabled', f'character={char_id}')
        detail_refreshes.clear(char_id)
        names.clear()
        return {'ok': True, 'message': 'Личные данные удалены с сайта. Отзыв доступа в CCP выполняется отдельно.'}

    @app.post('/api/pilots/{char_id}/mail/{mail_id}')
    def pilot_mail(char_id: int, mail_id: int, request: Request):
        valid_id(char_id)
        valid_id(mail_id)
        principal = get_principal(request)
        require_csrf(request, principal)
        # Already archived bodies are returned locally, without waiting for the
        # background collector or initiating another ESI request. A missing
        # body falls back to the network path only after releasing this lock.
        with sso.snapshot_lock(char_id):
            principal = get_principal(request)
            require_csrf(request, principal)
            pilots.authorize_module(db, settings, principal, char_id, 'mail')
            try:
                cached = pilot_sync.cached_mail_body(db, settings, char_id, mail_id)
            except sso.ExternalError as exc:
                raise HTTPException(503, exc.message) from exc
            if cached is not None:
                principal = get_principal(request)
                require_csrf(request, principal)
                _module, context = pilots.authorize_module(db, settings, principal, char_id, 'mail')
                if pilot_sync.cached_mail_body(db, settings, char_id, mail_id) is None:
                    raise HTTPException(404, 'Письмо не найдено или недоступно')
                if not context['owned']:
                    with db.connection() as conn:
                        audit(conn, principal.user_id, 'pilot.mail_viewed', f'character={char_id}; mail={mail_id}')
                return pilots.browser_numbers(cached)
            # A known denial or an unknown header cannot become an eligible
            # request by waiting behind the collector. Reject it locally.
            with db.connection() as conn:
                known = conn.execute("""SELECT 1 FROM pilot_history h
                                        JOIN pilot_snapshots s ON s.character_id=h.character_id AND s.module='mail'
                                        WHERE h.character_id=? AND h.module='mail' AND h.record_id=?
                                          AND s.data_encrypted IS NOT NULL AND s.status!='forbidden'""",
                                     (char_id, str(mail_id))).fetchone()
            if not known:
                raise HTTPException(404, 'Письмо не найдено или недоступно')
        with sso.source_lock(char_id):
            principal = get_principal(request)
            require_csrf(request, principal)
            # This performs the same server-side owner/role/consent checks as
            # every other private category; IDs are never arbitrary ESI paths.
            headers = pilots.module_data(db, settings, principal, char_id, 'mail', 0, 1)
            if headers['items'] is None:
                raise HTTPException(404, 'Письмо не найдено или недоступно')
            try:
                result = pilot_sync.mail_body(db, settings, char_id, mail_id)
            except sso.ExternalError as exc:
                status = exc.status if exc.status in (403, 404, 429) else 403 if exc.status == 401 else 503
                raise HTTPException(status, exc.message) from exc
            # The session, MFA or permission may have been removed while ESI
            # was answering; a captured Principal alone is not sufficient.
            principal = get_principal(request)
            if pilots.module_data(db, settings, principal, char_id, 'mail', 0, 1)['items'] is None:
                raise HTTPException(404, 'Письмо не найдено или недоступно')
            context = pilots.pilot_context(db, settings, principal, char_id)
            if not context['owned']:
                with db.connection() as conn:
                    audit(conn, principal.user_id, 'pilot.mail_viewed', f'character={char_id}; mail={mail_id}')
            return pilots.browser_numbers(result)

    @app.post('/api/pilots/{char_id}/details/{kind}/{record_id}')
    def pilot_detail(char_id: int, kind: str, record_id: str, request: Request):
        valid_id(char_id)
        principal = get_principal(request)
        require_csrf(request, principal)
        detail = PILOT_DETAILS.get(kind)
        if not detail or len(record_id) > 40:
            raise HTTPException(404, 'Запись не найдена или недоступна')
        # Return an already-saved detail locally. The worker refreshes ordinary
        # details separately; an uncached detail still uses the on-demand path.
        with sso.snapshot_lock(char_id):
            principal = get_principal(request)
            require_csrf(request, principal)
            pilots.authorize_module(db, settings, principal, char_id, detail.module)
            try:
                cached = pilot_details.cached_detail(db, settings, char_id, kind, record_id)
            except sso.ExternalError as exc:
                status = exc.status if exc.status in (403, 404, 429) else 403 if exc.status == 401 else 503
                raise HTTPException(status, exc.message) from exc
            if cached is not None:
                principal = get_principal(request)
                require_csrf(request, principal)
                _module, context = pilots.authorize_module(db, settings, principal, char_id, detail.module)
                # Recheck the independent detail scope and known parent after
                # decryption as well as the parent category and viewer's role.
                try:
                    pilot_details._authorized_detail(db, settings, char_id, kind, record_id)
                except sso.ExternalError as exc:
                    status = exc.status if exc.status in (403, 404, 429) else 503
                    raise HTTPException(status, exc.message) from exc
                cached = attach_names(cached)
                principal = get_principal(request)
                require_csrf(request, principal)
                _module, context = pilots.authorize_module(db, settings, principal, char_id, detail.module)
                if not context['owned']:
                    with db.connection() as conn:
                        audit(conn, principal.user_id, 'pilot.detail_viewed', f'character={char_id}; section={kind}; record={record_id}')
                cached['refresh_pending'] = detail_refreshes.schedule_if_due(
                    char_id, kind, pilot_details._record_id(detail, record_id))
                return pilots.browser_numbers(cached)
        with sso.source_lock(char_id):
            principal = get_principal(request)
            require_csrf(request, principal)
            parent = pilots.module_data(db, settings, principal, char_id, detail.module, 0, 1)
            if parent['items'] is None:
                raise HTTPException(404, 'Раздел недоступен')
            try:
                result = pilot_details.get_detail(db, settings, char_id, kind, record_id, refresh_cached=True)
            except sso.ExternalError as exc:
                status = exc.status if exc.status in (403, 404, 429) else 403 if exc.status == 401 else 503
                raise HTTPException(status, exc.message) from exc
            # A parent, its independent detail scope, the viewer's role or the
            # session may have changed while CCP was answering. Recheck all of
            # them under the snapshot lock before disclosing the result.
            with sso.snapshot_lock(char_id):
                principal = get_principal(request)
                require_csrf(request, principal)
                parent = pilots.module_data(db, settings, principal, char_id, detail.module, 0, 1)
                if parent['items'] is None:
                    raise HTTPException(404, 'Раздел недоступен')
                try:
                    _detail, _id, _parent, current = pilot_details._authorized_detail(db, settings, char_id, kind, record_id)
                except sso.ExternalError as exc:
                    status = exc.status if exc.status in (403, 404, 429) else 503
                    raise HTTPException(status, exc.message) from exc
                if result['items'] is not None and (not current or current['status'] == 'forbidden'):
                    raise HTTPException(404, 'Подробности сейчас недоступны')
                result = attach_names(result)
                result['refresh_pending'] = False
                principal = get_principal(request)
                require_csrf(request, principal)
                _module, context = pilots.authorize_module(db, settings, principal, char_id, detail.module)
                if not context['owned'] and result['items'] is not None:
                    with db.connection() as conn:
                        audit(conn, principal.user_id, 'pilot.detail_viewed', f'character={char_id}; section={kind}; record={record_id}')
                return pilots.browser_numbers(result)

    @app.get('/api/pilots/{char_id}/details/{kind}/{record_id}/cached')
    def pilot_detail_cached(char_id: int, kind: str, record_id: str, request: Request):
        # Status/data revalidation for an open detail. Never refreshes tokens or
        # contacts ESI, even if the background collector is still occupied.
        valid_id(char_id)
        detail = PILOT_DETAILS.get(kind)
        if not detail or len(record_id) > 40:
            raise HTTPException(404, 'Запись не найдена или недоступна')
        with sso.snapshot_lock(char_id):
            principal = get_principal(request)
            pilots.authorize_module(db, settings, principal, char_id, detail.module)
            try:
                _detail, canonical, _parent, row = pilot_details._authorized_detail(db, settings, char_id, kind, record_id)
                if row and row['data_encrypted'] and row['status'] != 'forbidden':
                    result = pilot_details._detail_result(db, char_id, kind, canonical,
                        pilot_sync.decrypt_json(settings, row['data_encrypted']), row['status'],
                        row['last_success'], row['last_error'])
                else:
                    result = {'items': None, 'status': row['status'] if row else 'waiting',
                              'last_success': row['last_success'] if row else None,
                              'last_error': row['last_error'] if row else None, 'version_count': 0}
            except sso.ExternalError as exc:
                status = exc.status if exc.status in (403, 404) else 503
                raise HTTPException(status, exc.message) from exc
            principal = get_principal(request)
            _module, context = pilots.authorize_module(db, settings, principal, char_id, detail.module)
            result = attach_names(result)
            principal = get_principal(request)
            _module, context = pilots.authorize_module(db, settings, principal, char_id, detail.module)
            result['refresh_pending'] = detail_refreshes.is_pending(char_id, kind, canonical)
            if not context['owned'] and result['items'] is not None:
                with db.connection() as conn:
                    audit(conn, principal.user_id, 'pilot.detail_viewed',
                          f'character={char_id}; section={kind}; record={canonical}')
            return pilots.browser_numbers(result)

    @app.get('/api/pilots/{char_id}/details/{kind}/{record_id}/versions')
    def pilot_detail_versions(char_id: int, kind: str, record_id: str, request: Request,
                              offset: int = Query(default=0, ge=0, le=1000000000),
                              limit: int = Query(default=5, ge=1, le=20)):
        valid_id(char_id)
        get_principal(request)
        detail = PILOT_DETAILS.get(kind)
        if not detail or len(record_id) > 40:
            raise HTTPException(404, 'Запись не найдена или недоступна')
        with sso.snapshot_lock(char_id):
            principal = get_principal(request)
            if pilots.module_data(db, settings, principal, char_id, detail.module, 0, 1)['items'] is None:
                raise HTTPException(404, 'Раздел недоступен')
            try:
                result = pilot_details.versions(db, settings, char_id, kind, record_id, offset, limit)
            except sso.ExternalError as exc:
                status = exc.status if exc.status in (403, 404) else 503
                raise HTTPException(status, exc.message) from exc
            # Role/session revocation while an encrypted page is being read must
            # not disclose even a previously authorized version.
            principal = get_principal(request)
            if pilots.module_data(db, settings, principal, char_id, detail.module, 0, 1)['items'] is None:
                raise HTTPException(404, 'Раздел недоступен')
            context = pilots.pilot_context(db, settings, principal, char_id)
            if not context['owned'] and result['items']:
                with db.connection() as conn:
                    audit(conn, principal.user_id, 'pilot.detail_history_viewed',
                          f'character={char_id}; section={kind}; record={record_id}')
            return pilots.browser_numbers(result)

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
            connected = {str(r['id']): r['name'] for r in conn.execute('SELECT id,name FROM characters').fetchall()} if module == 'members' else {}
        result = []
        unresolved_names = 0
        for row in rows:
            item = json.loads(row['data'])
            item['_observed_at'] = row['observed_at']
            if module == 'members':
                item['linked_to_site'] = row['record_id'] in connected
                # Match an SSO identity only by the exact character ID. Keep
                # both names searchable if a rename or stale cache makes them
                # differ; neither the alias nor the fallback adds roster rows.
                site_name = connected.get(row['record_id'])
                if site_name:
                    item['site_name'] = site_name
                if item.get('name'):
                    item['name_source'] = 'esi'
                elif site_name:
                    item['name'] = site_name
                    item['name_source'] = 'site'
                else:
                    item['name_source'] = 'unresolved'
                    unresolved_names += 1
            if module == 'contracts' and state and state['last_success']:
                # Older databases may predate explicit snapshot markers.
                if not isinstance(item.get('_archived'), bool):
                    item['_archived'] = row['observed_at'] < state['last_success']
            result.append(item)
        # Permissions can change while decoding a large stored collection.
        require_permission(request, get_principal(request), corp_id, permission)
        response = {'items': result, 'state': state_dict(state)}
        if module == 'members':
            response['unresolved_names'] = unresolved_names
        attach_names(response)
        for item in result:
            for field in ('type', 'system'):
                if not item.get(f'{field}_name') and item.get(f'{field}_id') is not None:
                    item[f'{field}_name'] = response.get('names', {}).get(f"{field}_id:{item[f'{field}_id']}", '')
        require_permission(request, get_principal(request), corp_id, permission)
        return pilots.browser_numbers(response)

    @app.post('/api/corporations/{corp_id}/contracts/{contract_id}/{kind}')
    def corporate_contract_detail(corp_id: int, contract_id: int, kind: str, request: Request,
                                  offset: int = Query(default=0, ge=0, le=1000000000),
                                  limit: int = Query(default=50, ge=1, le=200)):
        valid_id(corp_id)
        valid_id(contract_id)
        principal = get_principal(request)
        require_csrf(request, principal)
        require_permission(request, principal, corp_id, 'contracts')
        if kind not in corporate_contracts.KINDS:
            raise HTTPException(404, 'Подробности недоступны')
        try:
            result = corporate_contracts.load(db, settings, corp_id, contract_id, kind)
        except sso.ExternalError as exc:
            status = exc.status if exc.status in (403, 404, 429) else 403 if exc.status == 401 else 503
            raise HTTPException(status, exc.message) from exc
        # A session, corporate role or parent contract can disappear during ESI.
        principal = get_principal(request)
        require_csrf(request, principal)
        require_permission(request, principal, corp_id, 'contracts')
        try:
            corporate_contracts.require_parent(db, corp_id, contract_id, kind)
        except sso.ExternalError as exc:
            raise HTTPException(404, exc.message) from exc
        if result['items'] is not None:
            with db.connection() as conn:
                current = conn.execute('''SELECT status,data_encrypted IS NOT NULL AS has_data FROM corporate_contract_details
                                          WHERE corporation_id=? AND contract_id=? AND kind=?''',
                                       (corp_id, contract_id, kind)).fetchone()
                if not current or not current['has_data'] or current['status'] == 'forbidden':
                    raise HTTPException(404, 'Подробности недоступны')
                audit(conn, principal.user_id, 'corporate.contract_detail_viewed',
                      f'corporation={corp_id}; contract={contract_id}; section={kind}')
            result['total'] = len(result['items'])
            result['items'] = result['items'][offset:offset + limit]
        else:
            result['total'] = None
        result['offset'] = offset
        result = attach_names(result)
        principal = get_principal(request)
        require_csrf(request, principal)
        require_permission(request, principal, corp_id, 'contracts')
        try:
            corporate_contracts.require_parent(db, corp_id, contract_id, kind)
        except sso.ExternalError as exc:
            raise HTTPException(404, exc.message) from exc
        if result['items'] is not None:
            with db.connection() as conn:
                current = conn.execute('''SELECT status,data_encrypted IS NOT NULL AS has_data FROM corporate_contract_details
                                          WHERE corporation_id=? AND contract_id=? AND kind=?''',
                                       (corp_id, contract_id, kind)).fetchone()
            if not current or not current['has_data'] or current['status'] == 'forbidden':
                raise HTTPException(404, 'Подробности недоступны')
        return pilots.browser_numbers(result)

    @app.get('/api/corporations/{corp_id}/extended')
    def corporate_extended_catalog(corp_id: int, request: Request):
        valid_id(corp_id)
        principal = get_principal(request)
        permissions = accessible_permissions(db, principal, corp_id)
        if not permissions.intersection(EXTENDED_CATEGORIES):
            raise HTTPException(403, 'Нет доступа к дополнительным разделам')
        with db.connection() as conn:
            if not conn.execute('SELECT 1 FROM corporations WHERE id=?', (corp_id,)).fetchone():
                raise HTTPException(404, 'Корпорация не найдена')
        sections = corporate_sync.categories(db, corp_id, permissions) if settings.corporate_extended_enabled else []
        current = accessible_permissions(db, get_principal(request), corp_id)
        if not current.intersection(EXTENDED_CATEGORIES):
            raise HTTPException(403, 'Нет доступа к дополнительным разделам')
        # Revoke metadata for a category if its role changed during the read.
        sections = [section for section in sections if section['id'] in current]
        return {'enabled': settings.corporate_extended_enabled, 'categories': sections}

    @app.get('/api/corporations/{corp_id}/extended/{key}')
    def corporate_extended_data(corp_id: int, key: str, request: Request,
                                offset: int = Query(default=0, ge=0, le=1000000000),
                                limit: int = Query(default=100, ge=1, le=200)):
        valid_id(corp_id)
        module = EXTENDED_MODULES.get(key)
        if not settings.corporate_extended_enabled or not module:
            raise HTTPException(404, 'Раздел не найден')
        principal = get_principal(request)
        require_permission(request, principal, corp_id, module.category)
        with db.connection() as conn:
            if not conn.execute('SELECT 1 FROM corporations WHERE id=?', (corp_id,)).fetchone():
                raise HTTPException(404, 'Корпорация не найдена')
        try:
            result = corporate_sync.module_data(db, settings, corp_id, module, offset, limit)
        except sso.ExternalError as exc:
            raise HTTPException(503, exc.message) from exc
        # Check both the session and the category again after decryption.
        principal = get_principal(request)
        require_permission(request, principal, corp_id, module.category)
        if result['items'] is not None:
            with db.connection() as conn:
                state = conn.execute('''SELECT status,data_encrypted IS NOT NULL AS has_data FROM corporate_extended_snapshots
                                        WHERE corporation_id=? AND module=?''', (corp_id, key)).fetchone()
                if not state or not state['has_data'] or state['status'] == 'forbidden':
                    raise HTTPException(404, 'Раздел недоступен')
                audit(conn, principal.user_id, 'corporate.extended_viewed', f'corporation={corp_id}; section={key}')
        result = attach_names(result)
        principal = get_principal(request)
        require_permission(request, principal, corp_id, module.category)
        if result['items'] is not None:
            with db.connection() as conn:
                state = conn.execute('''SELECT status,data_encrypted IS NOT NULL AS has_data FROM corporate_extended_snapshots
                                        WHERE corporation_id=? AND module=?''', (corp_id, key)).fetchone()
            if not state or not state['has_data'] or state['status'] == 'forbidden':
                raise HTTPException(404, 'Раздел недоступен')
        return pilots.browser_numbers(result)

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
        if settings.corporate_extended_enabled:
            tasks.add_task(corporate_sync.sync_corporation, db, settings, corp_id)
        return {'ok': True, 'message': 'Синхронизация запущена; интервалы кеша ESI соблюдаются.'}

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
        with sso.source_lock(char_id), sso.snapshot_lock(char_id), db.connection() as conn:
            principal = get_principal(request)
            require_csrf(request, principal)
            if principal.is_admin:
                require_admin(principal)
            conn.execute('BEGIN IMMEDIATE')
            char = conn.execute('SELECT * FROM characters WHERE id=? AND user_id=?', (char_id, principal.user_id)).fetchone()
            if not char:
                raise HTTPException(404, 'Персонаж не найден')
            if str(char_id) == settings.admin_character_id:
                raise HTTPException(409, 'Нельзя отвязать назначенного администратора без изменения серверной конфигурации')
            count = conn.execute('SELECT COUNT(*) AS n FROM characters WHERE user_id=?', (principal.user_id,)).fetchone()['n']
            sso.mark_personal_removal(conn, char_id)
            conn.execute('DELETE FROM characters WHERE id=?', (char_id,))
            conn.execute('DELETE FROM pilot_public_cache WHERE character_id=?', (char_id,))
            conn.execute('DELETE FROM app_metadata WHERE key IN (?,?,?,?,?)',
                         (f'pilot_corp_retry:{char_id}', f'pilot_mail_next:{char_id}', f'pilot_detail_next:{char_id}',
                          f'pilot_detail_turn:{char_id}', f'pilot_error_pause:{char_id}'))
            if count == 1:
                # Last character: remove the now-empty account, its sessions,
                # authorizations and assignments rather than retaining its data.
                conn.execute('DELETE FROM oauth_flows WHERE user_id=?', (principal.user_id,))
                conn.execute('DELETE FROM users WHERE id=?', (principal.user_id,))
            elif char['is_primary']:
                next_char = conn.execute('SELECT id FROM characters WHERE user_id=? ORDER BY created_at,id LIMIT 1', (principal.user_id,)).fetchone()
                conn.execute('UPDATE characters SET is_primary=1 WHERE id=?', (next_char['id'],))
            audit(conn, principal.user_id, 'character.unlinked', f'character={char_id}')
        detail_refreshes.clear(char_id)
        names.clear()
        response = JSONResponse({'ok': True, 'account_deleted': count == 1})
        if count == 1:
            response.delete_cookie(SESSION_COOKIE, path='/', secure=settings.secure_cookie, httponly=True, samesite='lax')
        return response

    @app.get('/api/admin/corporations/{corp_id}/roster-search')
    def admin_roster_search(corp_id: int, request: Request, q: str = Query(min_length=2, max_length=100),
                            offset: int = Query(default=0, ge=0, le=1000000000),
                            limit: int = Query(default=30, ge=1, le=100)):
        """Compare locally registered identities with one *stored* ESI roster.

        Only the MFA-verified administrator may see site identities outside a
        corporation. No ESI request, inferred membership or personal data is
        involved. The timestamp says how old the comparison is.
        """
        valid_id(corp_id)
        require_admin(get_principal(request))
        needle = q.strip().casefold()
        if len(needle) < 2:
            raise HTTPException(400, 'Введите не менее двух символов имени или ID')
        with db.connection() as conn:
            conn.create_function('casefold', 1, lambda text: (text or '').casefold(), deterministic=True)
            conn.execute('BEGIN')
            if not conn.execute('SELECT 1 FROM corporations WHERE id=?', (corp_id,)).fetchone():
                raise HTTPException(404, 'Корпорация не найдена')
            state = conn.execute("SELECT last_success,complete FROM sync_states WHERE corporation_id=? AND module='members'", (corp_id,)).fetchone()
            complete = bool(state and state['last_success'] and state['complete'])
            args = (needle, needle)
            where = 'WHERE instr(casefold(c.name),?)>0 OR instr(CAST(c.id AS TEXT),?)>0'
            total = conn.execute(f'SELECT COUNT(*) FROM characters c {where}', args).fetchone()[0]
            rows = conn.execute(f'''SELECT c.id,c.name,c.corporation_id,c.corporation_name,
                                   EXISTS(SELECT 1 FROM records r WHERE r.corporation_id=? AND r.module='members'
                                          AND r.record_id=CAST(c.id AS TEXT)) AS found
                                   FROM characters c {where} ORDER BY c.name COLLATE NOCASE,c.id LIMIT ? OFFSET ?''',
                                (corp_id, *args, limit, offset)).fetchall()
        # Session/MFA can have been revoked while the local search was running.
        require_admin(get_principal(request))
        items = [{'id': row['id'], 'name': row['name'], 'corporation_id': row['corporation_id'],
                  'corporation_name': row['corporation_name'],
                  'roster_status': ('present' if row['found'] else 'absent') if complete else 'unknown'} for row in rows]
        return {'items': pilots.browser_numbers(items), 'total': total, 'offset': offset,
                'snapshot_at': state['last_success'] if state else None, 'snapshot_complete': complete}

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
        # Personal categories are granted by explicit role assignments only.
        if any(p not in CORPORATE_PERMISSIONS for p in payload.permissions):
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
        build_error = frontend_build_error(dist)
        if build_error:
            return JSONResponse({'message': build_error}, status_code=503)
        candidate = (dist / path).resolve()
        if candidate.is_relative_to(dist.resolve()) and candidate.is_file():
            return FileResponse(candidate)
        return FileResponse(dist / 'index.html')

    return app


app = create_app()
