import asyncio
import base64
import hashlib
import json
import secrets
import time
import uuid
import webbrowser
from urllib.parse import urlencode, urlsplit, parse_qs

import httpx
import jwt

AUTH = 'https://auth.openai.com'
RESOURCE = 'https://api.openai.com/v1'
SCOPES = 'openid profile email offline_access resource.invoke chatgpt.tokens.use.direct'


class AuthError(Exception):
    pass


def validate_id(token, jwks, client_id, nonce=None, subject=None):
    header = jwt.get_unverified_header(token)
    if header.get('alg') != 'RS256':
        raise AuthError('Недопустимая подпись ID token.')
    key = next((k for k in jwks['keys'] if k.get('kid') == header.get('kid')), None)
    if key is None:
        raise AuthError('Ключ подписи не найден.')
    claims = jwt.decode(token, jwt.PyJWK(key).key, algorithms=['RS256'], audience=client_id,
                        issuer=AUTH, options={'require': ['exp', 'iat', 'sub', 'iss', 'aud']})
    if nonce is not None and not secrets.compare_digest(str(claims.get('nonce', '')), nonce):
        raise AuthError('Nonce не совпадает.')
    if subject is not None and claims['sub'] != subject:
        raise AuthError('Выполнен вход в другой аккаунт. Добавьте его отдельно.')
    return claims


class Auth:
    def __init__(self, store, vault):
        self.store, self.vault = store, vault
        self.refresh_lock = asyncio.Lock()
        self.login_lock = asyncio.Lock()
        if not store.get('host_id'):
            store.set('host_id', 'urn:uuid:' + str(uuid.uuid4()))

    def profiles(self):
        return self.store.get('profiles', [])

    def active(self):
        return self.store.get('account', '')

    async def discovery(self, client):
        r = await client.get(AUTH + '/.well-known/openid-configuration')
        r.raise_for_status()
        config = r.json()
        # Never send credentials to an unexpected discovery host.
        for field in ('jwks_uri', 'revocation_endpoint'):
            if field in config and not config[field].startswith(AUTH + '/'):
                raise AuthError('Неожиданный адрес OpenID.')
        return config

    async def sign_in(self, profile_id=None, consent=False):
        if self.login_lock.locked():
            raise AuthError('Вход уже выполняется.')
        async with self.login_lock:
            return await self._sign_in(profile_id, consent)

    async def _sign_in(self, profile_id, consent):
        old = self.vault.get('account:' + profile_id, {}) if profile_id else {}
        profile = next((p for p in self.profiles() if p['id'] == profile_id), None)
        issued = profile['client_id'] if profile else None
        state, nonce, verifier = (secrets.token_urlsafe(48) for _ in range(3))
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
        future = asyncio.get_running_loop().create_future()

        async def callback(reader, writer):
            status, body = '400 Bad Request', 'Invalid callback'
            try:
                header = await asyncio.wait_for(reader.readuntil(b'\r\n\r\n'), 5)
                request = header.decode('ascii').split('\r\n')[0].split(' ')
                parsed = urlsplit(request[1])
                params = parse_qs(parsed.query)
                if request[0] == 'GET' and parsed.path == '/auth/callback' and secrets.compare_digest(params.get('state', [''])[0], state):
                    if not future.done():
                        future.set_result({k: v[0] for k, v in params.items() if len(v) == 1})
                    status, body = '200 OK', 'Return to ChatGPT Telegram Bridge. You may close this tab.'
            except Exception:
                pass
            writer.write(f'HTTP/1.1 {status}\r\nContent-Type: text/plain\r\nCache-Control: no-store\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n{body}'.encode())
            await writer.drain()
            writer.close()

        server = await asyncio.start_server(callback, '127.0.0.1', 0, limit=16384)
        port = server.sockets[0].getsockname()[1]
        redirect = f'http://127.0.0.1:{port}/auth/callback'
        params = dict(client_id=issued or 'dynamic_agent_client', ext_agent_host_id=self.store.get('host_id'),
                      response_type='code', redirect_uri=redirect, scope=SCOPES, resource=RESOURCE,
                      state=state, nonce=nonce, code_challenge_method='S256', code_challenge=challenge)
        if not issued:
            params['agent_name_hint'] = 'ChatGPT Telegram Bridge'
        elif old.get('id_token'):
            params['id_token_hint'] = old['id_token']
        if consent:
            params['prompt'] = 'consent'
        try:
            webbrowser.open(AUTH + '/api/accounts/authorize?' + urlencode(params))
            result = await asyncio.wait_for(future, 300)
        finally:
            server.close()
            await server.wait_closed()
        if result.get('error'):
            raise AuthError('Вход отменён или разрешение не предоставлено.')
        client_id = result.get('client_id', issued)
        if not client_id or client_id == 'dynamic_agent_client' or (issued and client_id != issued):
            raise AuthError('Неверный client_id в ответе OAuth.')
        if not result.get('code'):
            raise AuthError('OAuth не вернул код.')
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.post(AUTH + '/api/accounts/oauth/token', data=dict(
                grant_type='authorization_code', client_id=client_id, code=result['code'],
                code_verifier=verifier, redirect_uri=redirect, resource=RESOURCE))
            if response.status_code != 200:
                raise AuthError(f'Обмен OAuth не выполнен (HTTP {response.status_code}). Повторите вход.')
            tokens = response.json()
            config = await self.discovery(client)
            keys = await client.get(config['jwks_uri'])
            keys.raise_for_status()
            identity = validate_id(tokens['id_token'], keys.json(), client_id, nonce, profile['subject'] if profile else None)
        pid = profile_id or str(uuid.uuid4())
        record = dict(tokens, expires_at=time.time() + tokens['expires_in'], client_id=client_id)
        record['scopes'] = tokens.get('scope', '').split()
        self.vault.set('account:' + pid, record)
        profiles = [p for p in self.profiles() if p['id'] != pid]
        profiles.append(dict(id=pid, client_id=client_id, subject=identity['sub'], email=identity.get('email', ''),
                             label=(identity.get('email') or identity['sub']) + ' · ' + client_id[-6:]))
        self.store.set('profiles', profiles)
        self.store.set('account', pid)
        return pid

    async def token(self):
        if self.vault.get('cloud:connection'):
            raise AuthError('В облачном режиме сессию обновляет сервер. Используйте команды бота.')
        async with self.refresh_lock:
            pid = self.active()
            record = self.vault.get('account:' + pid, {})
            if not record.get('access_token'):
                raise AuthError('Войдите через Continue with ChatGPT.')
            if 'chatgpt.tokens.use.direct' not in record.get('scopes', []):
                raise AuthError('Нет разрешения использовать подписку. Разрешите его в настройках входа.')
            if record.get('expires_at', 0) < time.time() + 90:
                earliest = record.get('earliest_refresh_at')
                if isinstance(earliest, (int, float)) and time.time() < earliest:
                    if record.get('expires_at', 0) <= time.time():
                        raise AuthError('Обновление входа пока недоступно. Повторите позже.')
                    return record['access_token']
                async with httpx.AsyncClient(timeout=30) as client:
                    r = await client.post(AUTH + '/api/accounts/oauth/token', data=dict(grant_type='refresh_token',
                        client_id=record['client_id'], refresh_token=record['refresh_token'], resource=RESOURCE))
                if r.status_code != 200:
                    raise AuthError(f'Не удалось обновить вход (HTTP {r.status_code}). Повторите вход при истечении сессии.')
                update = r.json()
                record.update(update)
                record['expires_at'] = time.time() + update['expires_in']
                if 'scope' in update:
                    record['scopes'] = update['scope'].split()
                self.vault.set('account:' + pid, record)
            if 'chatgpt.tokens.use.direct' not in record['scopes']:
                raise AuthError('Разрешение на использование подписки отозвано.')
            return record['access_token']

    async def sign_out(self):
        pid = self.active()
        record = self.vault.get('account:' + pid, {})
        if not record.get('refresh_token'):
            self.vault.set('account:' + pid, {})
            return True
        revoked = not record.get('refresh_token')
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                cfg = await self.discovery(client)
                for attempt in range(3):
                    r = await client.post(cfg['revocation_endpoint'], data=dict(token=record['refresh_token'],
                        token_type_hint='refresh_token', client_id=record['client_id']))
                    if r.status_code == 200:
                        revoked = True
                        break
                    if r.status_code < 500:
                        break
                    await asyncio.sleep(2 ** attempt)
        except (httpx.HTTPError, KeyError, ValueError):
            revoked = False
        finally:
            self.vault.set('account:' + pid, {})
        return revoked
