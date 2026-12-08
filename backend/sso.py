"""EVE SSO Authorization Code + PKCE, JWT verification and bounded ESI calls."""
from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
import threading
import time
from urllib.parse import urlencode, urlparse

import httpx
import jwt
from cryptography.fernet import Fernet

from .cache import cache_deadline
from .config import Settings
from .constants import ESI_COMPATIBILITY_DATE
from .db import Database, audit, dump
from .security import digest

SSO_BASE = 'https://login.eveonline.com'
ESI_BASE = 'https://esi.evetech.net'
JWT_ISSUERS = ('https://login.eveonline.com', 'https://login.eveonline.com/', 'login.eveonline.com', 'login.eveonline.com/')
_JWKS = {'expires': 0.0, 'keys': []}
_JWKS_LOCK = threading.Lock()
_REFRESH_LOCKS: dict[int, threading.RLock] = {}
_REFRESH_LOCKS_LOCK = threading.Lock()


def source_lock(character_id: int):
    # One process only: also held across collection and unlink/reauthorization so
    # that no in-flight token is used after unlink has completed.
    with _REFRESH_LOCKS_LOCK:
        return _REFRESH_LOCKS.setdefault(character_id, threading.RLock())

# Explicit read-only ESI allowlist. The only POST is the public name lookup below;
# no browser-controlled path, scope, or URL can reach the ESI integration.
_ESI_GET_PATTERNS = tuple(re.compile(pattern) for pattern in (
    r'/characters/[0-9]+',
    r'/corporations/[0-9]+',
    r'/corporations/[0-9]+/(?:members|contracts|structures|starbases|wallets)',
    r'/corporations/[0-9]+/starbases/[0-9]+',
    r'/corporations/[0-9]+/wallets/[1-7]/(?:journal|transactions)',
))


class ExternalError(Exception):
    def __init__(self, message: str, *, status: int = 0, retry_after: int = 0,
                 http_status: int | None = None, cache_until: int = 0,
                 successful_response: bool = False):
        super().__init__(message)
        self.message = message
        # status can also be an application-level classification; http_status is
        # populated only when an external service actually returned that code.
        self.status = status
        self.retry_after = retry_after
        self.http_status = http_status
        # Earliest safe retry after any successfully received, cached pages.
        self.cache_until = cache_until
        # Even malformed 2xx bodies may have populated the upstream cache.
        self.successful_response = successful_response


class OwnerMismatch(ExternalError):
    """A transferred or legacy character must not access a prior site account."""


def _esi_403_hint(response: httpx.Response) -> str:
    """Allowlisted clues only; an ESI error can itself contain a token or URL.

    Current OpenAPI specifies a free-form `error` and optional details; older
    responses may contain `sso_status`. Do not copy free-form values verbatim:
    exact matching and a bounded numeric status prevent arbitrary upstream
    content from entering our database or UI.
    """
    unknown = 'Дополнительный признак причины 403 не распознан.'
    try:
        content_type = response.headers.get('Content-Type', '').split(';', 1)[0].strip().lower()
        if content_type != 'application/json' or len(response.content) > 4096:
            return unknown
        body = json.loads(response.content)
        if not isinstance(body, dict):
            return unknown
        hints = []
        if body.get('error') == 'Character does not have required role(s)':
            hints.append('В ответе ESI указано отсутствие требуемой роли; причина расхождения с игрой не установлена.')
        sso_status = body.get('sso_status')
        if type(sso_status) is int and 100 <= sso_status <= 599:
            hints.append(f'В ответе ESI указан sso_status={sso_status}; его причина не установлена.')
        return ' '.join(hints) if hints else unknown
    except (ValueError, UnicodeError, RecursionError):
        return unknown


def request_json(method: str, url: str, *, headers=None, params=None, data=None, json_body=None,
                 esi_auth_request: bool = False):
    # Only callers below supply fixed service hosts; never accept a URL from the browser.
    try:
        response = httpx.request(method, url, headers=headers, params=params, data=data, json=json_body,
                                 timeout=httpx.Timeout(20, connect=8), follow_redirects=False)
    except httpx.HTTPError as exc:
        raise ExternalError('Сервис EVE недоступен. Попробуйте позже.') from exc
    if response.status_code in (420, 429):
        try:
            wait = max(60, min(int(response.headers.get('Retry-After', response.headers.get('X-Esi-Error-Limit-Reset', '60'))), 86400))
        except ValueError:
            wait = 300
        raise ExternalError('Сервис EVE ограничил частоту запросов. Повторим позже.', status=429,
                            retry_after=wait, http_status=response.status_code)
    if response.status_code in (401, 403):
        message = 'Нет доступа: проверьте авторизацию, scope и игровую роль персонажа.'
        # Only authenticated ESI 403s are classified, never SSO responses or
        # arbitrary bodies. The clue has no effect on retries or source choice.
        if response.status_code == 403 and esi_auth_request:
            message = 'ESI отклонил запрос; по одному HTTP 403 причина не установлена. ' + _esi_403_hint(response)
        raise ExternalError(message, status=response.status_code, http_status=response.status_code)
    if response.status_code >= 400 or response.status_code < 200 or response.status_code >= 300:
        raise ExternalError('Сервис EVE вернул ошибку. Данные не обновлены.',
                            status=response.status_code, http_status=response.status_code)
    try:
        return response.json(), response.headers
    except ValueError as exc:
        raise ExternalError('Некорректный ответ сервиса EVE. Данные не обновлены.',
                            http_status=response.status_code, cache_until=cache_deadline(response.headers),
                            successful_response=True) from exc


def authorization_url(settings: Settings, db: Database, purpose: str, user_id: str | None,
                      session_hash: str | None, scopes: list[str]) -> tuple[str, str]:
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
    encrypted = Fernet(settings.token_key.encode()).encrypt(verifier.encode()).decode()
    with db.connection() as conn:
        conn.execute('DELETE FROM oauth_flows WHERE expires_at<?', (int(time.time()),))
        conn.execute('INSERT INTO oauth_flows(state_hash,verifier_encrypted,purpose,user_id,session_hash,requested_scopes,expires_at) VALUES(?,?,?,?,?,?,?)',
                     (digest(state), encrypted, purpose, user_id, session_hash, dump(scopes), int(time.time()) + 600))
    params = {'response_type': 'code', 'client_id': settings.client_id, 'redirect_uri': settings.redirect_uri,
              'state': state, 'code_challenge': challenge, 'code_challenge_method': 'S256'}
    if scopes:
        params['scope'] = ' '.join(scopes)
    return f'{SSO_BASE}/v2/oauth/authorize?{urlencode(params)}', state


def consume_flow(settings: Settings, db: Database, state: str, cookie_state: str):
    import hmac
    if not state or not cookie_state or len(state) > 256 or not hmac.compare_digest(state, cookie_state):
        raise ExternalError('Проверка входа не пройдена. Начните авторизацию заново.')
    with db.connection() as conn:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute('SELECT * FROM oauth_flows WHERE state_hash=? AND expires_at>?',
                           (digest(state), int(time.time()))).fetchone()
        if not row:
            raise ExternalError('Авторизация истекла или уже использована. Начните заново.')
        conn.execute('DELETE FROM oauth_flows WHERE state_hash=?', (digest(state),))
        flow = dict(row)
    try:
        flow['verifier'] = Fernet(settings.token_key.encode()).decrypt(flow['verifier_encrypted'].encode()).decode()
        flow['requested_scopes'] = json.loads(flow['requested_scopes'])
    except Exception as exc:
        raise ExternalError('Не удалось проверить авторизацию. Начните заново.') from exc
    return flow


def exchange_code(settings: Settings, code: str, verifier: str):
    if not code or len(code) > 4096:
        raise ExternalError('Неверный код авторизации')
    result, _ = request_json('POST', SSO_BASE + '/v2/oauth/token',
                             data={'grant_type': 'authorization_code', 'code': code,
                                   'client_id': settings.client_id, 'code_verifier': verifier},
                             headers={'User-Agent': settings.user_agent})
    if not isinstance(result, dict) or not result.get('access_token'):
        raise ExternalError('EVE SSO не вернул токен доступа.')
    return result


def get_jwks(force: bool = False):
    with _JWKS_LOCK:
        now = time.time()
        if not force and _JWKS['expires'] > now and _JWKS['keys']:
            return _JWKS['keys']
        metadata, _ = request_json('GET', SSO_BASE + '/.well-known/oauth-authorization-server')
        uri = metadata.get('jwks_uri', '') if isinstance(metadata, dict) else ''
        parsed = urlparse(uri)
        # Metadata is external input: never forward tokens or fetch arbitrary hosts.
        if parsed.scheme != 'https' or parsed.hostname != 'login.eveonline.com' or parsed.username or parsed.password or parsed.port not in (None, 443):
            raise ExternalError('Некорректные метаданные EVE SSO')
        jwks, _ = request_json('GET', uri)
        keys = jwks.get('keys', []) if isinstance(jwks, dict) else []
        if not isinstance(keys, list) or not keys:
            raise ExternalError('Не удалось получить ключи EVE SSO')
        _JWKS.update(expires=now + 300, keys=keys)
        return keys


def validate_access_token(settings: Settings, token: str) -> dict:
    try:
        header = jwt.get_unverified_header(token)
        if header.get('alg') != 'RS256' or not isinstance(header.get('kid'), str):
            raise ValueError('unexpected signing algorithm')
        key = None
        for force in (False, True):
            keys = get_jwks(force)
            matches = [item for item in keys if item.get('kid') == header['kid'] and item.get('kty') == 'RSA'
                       and item.get('alg', 'RS256') == 'RS256']
            if len(matches) == 1:
                key = jwt.PyJWK.from_dict(matches[0], algorithm='RS256').key
                break
        if key is None:
            raise ValueError('unknown signing key')
        claims = jwt.decode(token, key=key, algorithms=['RS256'], audience='EVE Online', issuer=JWT_ISSUERS,
                            options={'require': ['sub', 'iss', 'aud', 'exp', 'owner']})
        aud = claims.get('aud')
        if not isinstance(aud, list) or settings.client_id not in aud or 'EVE Online' not in aud:
            raise ValueError('incorrect audience')
        match = re.fullmatch(r'CHARACTER:EVE:(\d{1,19})', str(claims.get('sub', '')))
        if not match or not 0 < int(match.group(1)) < 2**63:
            raise ValueError('invalid character id')
        scopes = claims.get('scp', [])
        if isinstance(scopes, str):
            scopes = scopes.split()
        if not isinstance(scopes, list) or not all(isinstance(s, str) for s in scopes):
            raise ValueError('invalid scopes')
        owner = claims.get('owner')
        if not isinstance(owner, str) or not owner.strip() or len(owner) > 512:
            raise ValueError('missing character owner')
        # Store only a digest of CCP's character-and-owner hash, not the raw claim.
        return {'character_id': int(match.group(1)), 'name': str(claims.get('name', 'Пилот'))[:200],
                'owner_hash': digest(owner), 'scopes': scopes}
    except ExternalError:
        raise
    except Exception as exc:
        raise ExternalError('Не удалось проверить подлинность токена EVE SSO.') from exc


def esi_get(settings: Settings, path: str, token: str | None = None, params: dict | None = None):
    if not any(pattern.fullmatch(path) for pattern in _ESI_GET_PATTERNS):
        raise ExternalError('Этот запрос ESI не разрешён в режиме чтения.')
    headers = {'User-Agent': settings.user_agent, 'X-Compatibility-Date': ESI_COMPATIBILITY_DATE,
               'Accept': 'application/json'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    return request_json('GET', ESI_BASE + path, headers=headers, params=params,
                        esi_auth_request=bool(token))


def esi_names(settings: Settings, ids: list[int]) -> dict[int, str]:
    names: dict[int, str] = {}
    ids = list(dict.fromkeys(int(i) for i in ids if isinstance(i, int) and i > 0))
    headers = {'User-Agent': settings.user_agent, 'X-Compatibility-Date': ESI_COMPATIBILITY_DATE,
               'Accept': 'application/json'}
    for offset in range(0, len(ids), 1000):
        try:
            result, _ = request_json('POST', ESI_BASE + '/universe/names', headers=headers, json_body=ids[offset:offset + 1000])
            if isinstance(result, list):
                for item in result:
                    if isinstance(item, dict) and isinstance(item.get('id'), int) and isinstance(item.get('name'), str):
                        names[item['id']] = item['name']
        except ExternalError as exc:
            # ID itself is a safe fallback; it is not proof that an entity was removed.
            # Do not continue consuming the error budget after a rate limit.
            if exc.status == 429:
                raise
            continue
    return names


def character_profile(settings: Settings, character_id: int) -> dict:
    char, _ = esi_get(settings, f'/characters/{int(character_id)}')
    if not isinstance(char, dict) or not isinstance(char.get('corporation_id'), int):
        raise ExternalError('Не удалось определить корпорацию персонажа.')
    corp_id = char['corporation_id']
    corp, _ = esi_get(settings, f'/corporations/{corp_id}')
    if not isinstance(corp, dict):
        raise ExternalError('Не удалось получить сведения о корпорации.')
    return {'corporation_id': corp_id, 'corporation_name': str(corp.get('name') or f'Корпорация {corp_id}')[:200],
            'ticker': str(corp.get('ticker') or '')[:20]}


def refresh_source(settings: Settings, db: Database, character_id: int, required_scope: str) -> str:
    with source_lock(character_id):
        with db.connection() as conn:
            row = conn.execute('SELECT s.refresh_token_encrypted,s.scopes,c.owner_hash,c.user_id FROM sources s '
                               'JOIN characters c ON c.id=s.character_id WHERE s.character_id=? AND s.state=?',
                               (character_id, 'ready')).fetchone()
        if not row or required_scope not in json.loads(row['scopes']):
            raise ExternalError('У источника отсутствует нужное разрешение ESI.', status=403)
        try:
            refresh_token = Fernet(settings.token_key.encode()).decrypt(row['refresh_token_encrypted'].encode()).decode()
        except Exception as exc:
            raise ExternalError('Не удалось расшифровать токен источника. Требуется повторная авторизация.') from exc
        try:
            result, _ = request_json('POST', SSO_BASE + '/v2/oauth/token',
                                     data={'grant_type': 'refresh_token', 'refresh_token': refresh_token, 'client_id': settings.client_id},
                                     headers={'User-Agent': settings.user_agent})
        except ExternalError as exc:
            if exc.status in (400, 401):
                with db.connection() as conn:
                    conn.execute("UPDATE sources SET state='reauthorize',last_error=? WHERE character_id=?",
                                 ('Обновление токена отклонено; повторите авторизацию.', character_id))
                # Try the next candidate, rather than treating a revoked source as a global outage.
                raise ExternalError('Источник нужно авторизовать заново.', status=401,
                                    http_status=exc.http_status) from exc
            raise
        if not isinstance(result, dict):
            raise ExternalError('Не удалось обновить авторизацию персонажа.')
        rotated = result.get('refresh_token')
        if rotated is not None:
            if not isinstance(rotated, str) or not rotated:
                raise ExternalError('EVE SSO вернул некорректный токен обновления.')
            # Preserve a rotation as soon as the trusted HTTPS response arrives.
            # Verification below can fail temporarily (e.g. JWKS unavailable),
            # but no access token is used without signature and owner checks.
            encrypted = Fernet(settings.token_key.encode()).encrypt(rotated.encode()).decode()
            with db.connection() as conn:
                conn.execute('UPDATE sources SET refresh_token_encrypted=?,updated_at=? WHERE character_id=?',
                             (encrypted, int(time.time()), character_id))
        access_token = result.get('access_token')
        if not isinstance(access_token, str) or not access_token:
            raise ExternalError('Не удалось обновить авторизацию персонажа.')
        claims = validate_access_token(settings, access_token)
        if claims['character_id'] != character_id:
            raise ExternalError('Обновлённая авторизация не соответствует источнику.', status=403)
        if not row['owner_hash'] or not secrets.compare_digest(row['owner_hash'], claims['owner_hash']):
            with db.connection() as conn:
                conn.execute('DELETE FROM sessions WHERE user_id=?', (row['user_id'],))
                conn.execute("UPDATE sources SET state='reauthorize',last_error=? WHERE character_id=?",
                             ('Владелец персонажа не совпадает или не был подтверждён.', character_id))
                audit(conn, row['user_id'], 'character.owner_mismatch', f'character={character_id}')
            raise OwnerMismatch('Владелец источника изменился; требуется проверка привязки.', status=401)
        if required_scope not in claims['scopes']:
            raise ExternalError('Обновлённая авторизация не содержит нужного scope.', status=403)
        with db.connection() as conn:
            conn.execute('UPDATE sources SET scopes=?,updated_at=? WHERE character_id=?',
                         (dump(claims['scopes']), int(time.time()), character_id))
        return access_token
