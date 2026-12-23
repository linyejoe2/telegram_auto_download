"""
downloaders/pikpak_downloader.py — Download the videos / photos of a PikPak share link (v3.15.0).

Supported URL form:
  https://mypikpak.com/s/<share_id>[/<anything>][?pwd=<提取碼>]

No PikPak account is needed. The calls are the ones alist's `pikpak_share` driver makes (PikPak's
web client, unofficial API):
  1. POST user.mypikpak.net/v1/shield/captcha/init  -> a captcha token (signed with the web client's
     md5 chain), sent as X-Captcha-Token on every API call; error_code 9 = expired -> fetch a new one
  2. GET  /drive/v1/share (only with a 提取碼)         -> pass_code_token
  3. GET  /drive/v1/share/detail                      -> the files of a folder (paged)
  4. GET  /drive/v1/share/file_info                   -> web_content_link, a direct download URL that
     expires, so it is asked for right before each file is downloaded

Preview limit (v3.18.1): for many videos web_content_link is empty and file_info only has `medias`
(Original / 1080P / ...) with params `anonymous_play_range` (e.g. 0.40) / `anonymous_play_seconds`.
Without a PikPak login those URLs serve only the first ~55-62 % of the file (a plain GET answers 206 with
a shorter Content-Length, ranges further on answer 416, the very end is served for the MP4 index), so the
result plays until the middle and then fails. Such files are reported as 只能預覽 and not downloaded, and
every download is checked against the share's size: an incomplete file is never recorded.

Logged in (v3.21.0: only the PikPak web login of Firefox and the tokens saved from it, never a password,
see ShareClient._sign_in(); checked on the web library's 🔑 登入檢查 page via login_status()) such files are saved into the account's drive one at a time,
downloaded whole from there and deleted for good (v3.21.0: files:batchDelete only, waiting for its task;
trash + delete right after each other left copies in the trash; when the space is short the trash is
emptied once per download, see empty_trash()). Before each one the account's
download allowance is read (/vip/v1/quantity/list?type=transfer; free: 20 GB a day, 4 TB a month); when it
doesn't cover the file the download waits, asks again every QUOTA_POLL s and goes on by itself (the
status message has 「⏹ 停止等待」, bot callback pk_stop:<token> -> stop_waiting()).
v3.20.1: a login that stops working during a download (Firefox's 2-hour access token: Firefox refreshes it
itself and the old refresh token stops working) is replaced by reading Firefox's login again first; when no
login works the account part waits (wait_for_login(), every LOGIN_POLL s, same 「⏹ 停止等待」) instead of
reporting the rest as preview-only. save() reuses a copy an earlier attempt left in the drive (all pages of
the folder, 「name(1)」 names) and clean_pending(files) deletes every copy of the share's files in the folders
copies went to (pikpak_pending.json `folders`), so leftovers no longer fill the 6 GB drive.

Flow (same as the other link downloaders):
  1. start_flow() — list the share (videos / photos, sub folders included), show the folder keyboard
  2. download()   — after the folder is confirmed: download every media file not downloaded yet into
     the chosen folder, keeping the share's folder structure; record each file

Records: file_unique_id = `pikpak_<file id>`, file_id = `<share url>?file=<file id>` (so the source
link is the share and `is_url_downloaded(share url)` knows it; 下載紀錄 can download that one file
again: download() with a `?file=` URL fetches only that file).
"""

import asyncio
import hashlib
import json
import logging
import math
import mimetypes
import os
import re
import sys
import time
import uuid
from urllib.parse import parse_qs, urlparse

logger = logging.getLogger(__name__)

_project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)

API = 'https://api-drive.mypikpak.net'
CAPTCHA_URL = 'https://user.mypikpak.net/v1/shield/captcha/init'
SHARE_PAGE = 'https://mypikpak.com/s/'

# PikPak's web client (as in alist's pikpak_share driver)
CLIENT_ID = 'YUMx5nI8ZU8Ap8pm'
CLIENT_VERSION = '2.0.0'
PACKAGE_NAME = 'mypikpak.com'
USER_AGENT = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) '
              'Chrome/117.0.0.0 Safari/537.36')
ALGORITHMS = [
    'C9qPpZLN8ucRTaTiUMWYS9cQvWOE', '+r6CQVxjzJV6LCV', 'F', 'pFJRC', '9WXYIDGrwTCz2OiVlgZa90qpECPD6olt',
    '/750aCr4lm/Sly/c', 'RB+DT/gZCrbV', '', 'CyLsf7hdkIRxRm215hl', '7xHvLi2tOYP0Y92b',
    'ZGTXXxu8E/MIWaEDB+Sm/', '1UI3', 'E7fP5Pfijd+7K+t6Tg/NhuLq0eEUVChpJSkrKxpO',
    'ihtqpG6FMt65+Xk+tWUH2', 'NhXXU9rg4XXdzo7u5o',
]

USER_API = 'https://user.mypikpak.net'
CLIENT_SECRET = 'dbw2OtmVEeuUvIptb1Coyg'   # PikPak web client (alist / PikPakAPI)
AUTH_EXPIRED = (16, 4121, 4122)            # access token expired / invalid: log in again
PIKPAK_ORIGIN = 'https://mypikpak.com'     # Firefox keeps the web login in this site's localStorage

# logged-in downloads (free account: 6 GB drive, 20 GB download a day, 4 TB a month)
ACCOUNT_MAX_FILE = int(5.8 * 1024 ** 3)    # bigger files are skipped (a free drive holds 6 GB)
RESTORE_WAIT = 180                         # seconds to wait for a saved copy to show up in the drive
RESTORE_WAIT_PER_GB = 60                   # + this much per GB (a big copy may take longer)
RESTORE_WAIT_MAX = 900
TASK_WAIT = 60                             # seconds to wait for a delete / empty-trash task PikPak runs afterwards
QUOTA_POLL = 300                          # allowance used up: ask PikPak again every 5 minutes, then go on
LOGIN_POLL = 300                           # login lost during a download: try to log in again every 5 minutes
QUOTA_POLL_FAILURES = 12                   # give up after this many failed checks in a row (an hour)
PENDING_FILE = 'pikpak_pending.json'       # <downloads>/.tad: copies in the drive not deleted yet
SESSION_FILE = 'pikpak_session.json'       # <app dir>, per PC like the Telethon session: login tokens
# (logging in again for every link gets the account held for review by PikPak: tokens are kept and refreshed)

FOLDER_KIND = 'drive#folder'
MAX_DEPTH = 8            # sub folder levels read
MAX_FILES = 5000         # entries read per share
PARALLEL = 3             # files downloaded at the same time
RETRIES = 3              # attempts per file (a retry resumes the .part)
CHUNK = 1 << 20

_SHARE_RE = re.compile(r'https?://(www\.)?mypikpak\.(com|net)/s/(?P<id>[\w-]+)', re.IGNORECASE)


class PikPakError(Exception):
    """A readable reason the share can't be read (shown to the user)."""


class LoginError(PikPakError):
    """The PikPak account login failed or stopped working (the reason is readable)."""


class NoRetry(PikPakError):
    """This file is skipped for a reason a retry doesn't change; `group` = the reason in the summary."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.group = reason


class PreviewOnly(NoRetry):
    """PikPak serves only part of this file without a login: retrying doesn't help."""

    def __init__(self, fraction: float = 0):
        self.fraction = fraction
        share = f'約前 {fraction * 100:.0f}%' if fraction else '一部分'
        super().__init__(f'PikPak 只開放預覽（沒有登入只能下載{share}），無法下載完整檔案')
        self.group = PREVIEW_REASON


LOGIN_HINT = '用 Firefox 打開 mypikpak.com 登入（影片庫的「🔑 登入檢查」頁可以確認）'
PREVIEW_REASON = ('只開放預覽、沒有下載（PikPak 沒有登入只給前面一部分，下載了也會播到一半就壞掉；'
                  f'{LOGIN_HINT}，就能用帳號下載完整檔案）')
TOO_BIG_REASON = '超過 5.8 GB、沒有下載（免費帳號的 PikPak 雲端只有 6 GB）'
NO_SPACE_REASON = 'PikPak 雲端空間不夠、沒有下載'
QUOTA_STOPPED_REASON = '停止等待 PikPak 下載額度、沒有下載（再傳一次連結會接著下載）'
LOGIN_STOPPED_REASON = '停止等待 PikPak 登入、沒有下載（登入後再傳一次連結會接著下載）'

# downloads waiting for the allowance: token -> Event set by the bot's 「⏹ 停止等待」 button (pk_stop:<token>)
_quota_waits = {}


def stop_waiting(token: str) -> bool:
    """Stop a download that waits for the PikPak allowance (the files left are reported as not downloaded).
    False when no download with that token is waiting."""
    event = _quota_waits.get(token)
    if event is None:
        return False
    event.set()
    return True


def _play_range(file_info: dict) -> float:
    """params.anonymous_play_range (0.40 = preview only) or 1 when the file isn't limited."""
    try:
        value = float((file_info.get('params') or {}).get('anonymous_play_range') or 1)
    except (TypeError, ValueError):
        return 1
    return value if 0 < value < 1 else 1


def share_id_of(url: str) -> str:
    m = _SHARE_RE.match(url or '')
    return m.group('id') if m else ''


def share_url(share_id: str) -> str:
    return SHARE_PAGE + share_id


def _query(url: str, key: str) -> str:
    return (parse_qs(urlparse(url).query).get(key) or [''])[0]


def _md5(text: str) -> str:
    return hashlib.md5(text.encode()).hexdigest()


def _safe_name(name: str) -> str:
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', '_', name or '').strip().rstrip('.')
    return name[:150] or 'file'


def _media_kind(name: str) -> str:
    """'video' / 'photo' by extension, '' for anything else (apk, txt, zip... are skipped)."""
    from library.media import is_image, is_video
    return 'video' if is_video(name) else 'photo' if is_image(name) else ''


def _timestamp(value) -> float:
    """expires_at of Firefox's credentials: ISO text ('2026-12-22T12:18:21.041Z') or a number (s / ms)."""
    if isinstance(value, (int, float)):
        return value / 1000 if value > 10 ** 11 else float(value)
    try:
        from datetime import datetime
        return datetime.fromisoformat(str(value).replace('Z', '+00:00')).timestamp()
    except (TypeError, ValueError):
        return 0


def _firefox_device(raw: str) -> str:
    """PikPak's web device id 'wdi10.<32 hex id><32 hex>' -> the id sent as X-Device-ID."""
    m = re.match(r'(?:wdi\d+\.)?([0-9a-f]{32})', raw or '')
    return m.group(1) if m else _md5(raw or uuid.uuid4().hex)


def firefox_login() -> dict:
    """The PikPak web login Firefox keeps (localStorage of mypikpak.com): {access_token, refresh_token,
    expires_at (unix s), user_id, device, profile}. Raises PikPakError with a readable reason."""
    from downloaders import firefox_profile
    key = 'credentials_' + CLIENT_ID
    try:
        values, path = firefox_profile.local_storage(PIKPAK_ORIGIN, {key, 'deviceid'})
    except firefox_profile.FirefoxError as e:
        raise PikPakError(str(e))
    try:
        cred = json.loads(values.get(key) or '{}')
    except ValueError:
        cred = {}
    if not isinstance(cred, dict) or not (cred.get('access_token') or cred.get('refresh_token')):
        raise PikPakError('Firefox 沒有登入 PikPak（用 Firefox 打開 mypikpak.com 登入一次）')
    return {'access_token': cred.get('access_token') or '', 'refresh_token': cred.get('refresh_token') or '',
            'expires_at': _timestamp(cred.get('expires_at')), 'user_id': cred.get('sub') or '',
            'device': _firefox_device(values.get('deviceid') or ''), 'profile': firefox_profile.profile_name(path)}


class ShareClient:
    """One share, always read anonymously (logged in, a free account gets no URL for the share's original
    file: need_more_quota). With `login` the client also logs in to the user's PikPak account for the
    account calls only (auth=True): files the share serves only as a preview are saved into the account's
    drive and downloaded whole from there (save() / own_link() / discard()). How it logs in: _sign_in().
    Use as `async with ShareClient(share_id, pwd, login=True) as c:`; a failed login leaves the client
    anonymous with the reason in `account_error`."""

    def __init__(self, share_id: str, pass_code: str = '', login: bool = False):
        self.share_id = share_id
        self.pass_code = pass_code
        self.pass_token = ''
        self.login = login
        self.account_error = ''
        self.source = ''            # where the tokens come from: always 'firefox' (v3.21.0)
        self.via = ''               # how this client got them: 'firefox' / 'saved'
        # replaced by the login's own device id (tokens belong to a device; a new one may have to be verified)
        self.device = _md5(share_id + uuid.uuid4().hex)
        self.captcha = ''           # anonymous calls (the share)
        self.captcha_auth = ''      # logged-in calls (the account's drive)
        self.token = ''
        self.refresh_token = ''
        self.user_id = ''
        self.expires_at = 0.0
        self.dead = set()           # access tokens PikPak refused: not used again
        self.session = None

    @property
    def logged_in(self) -> bool:
        return bool(self.token)

    async def __aenter__(self):
        import aiohttp
        self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, sock_connect=30, sock_read=60))
        if self.login:
            try:
                await self._sign_in()
            except PikPakError as e:
                self.account_error = str(e)
                logger.warning(f'PikPak 帳號登入失敗，改用未登入的方式: {e}')
                self.token = self.user_id = ''
        await self._refresh_captcha('GET:/drive/v1/share:batch_file_info')
        if self.pass_code:
            data = await self._get('/drive/v1/share', {'share_id': self.share_id, 'pass_code': self.pass_code,
                                                      'thumbnail_size': 'SIZE_LARGE', 'limit': '100'})
            self.pass_token = data.get('pass_code_token') or ''
        return self

    async def __aexit__(self, *exc):
        await self.session.close()

    def _headers(self, auth: bool = False) -> dict:
        headers = {'User-Agent': USER_AGENT, 'X-Client-ID': CLIENT_ID, 'X-Device-ID': self.device,
                   'X-Captcha-Token': self.captcha_auth if auth else self.captcha}
        if auth and self.token:
            headers['Authorization'] = 'Bearer ' + self.token
        return headers

    async def _refresh_captcha(self, action: str, meta: dict = None, auth: bool = False):
        if meta is None:
            ts = str(int(time.time() * 1000))
            sign = CLIENT_ID + CLIENT_VERSION + PACKAGE_NAME + self.device + ts
            for a in ALGORITHMS:
                sign = _md5(sign + a)
            meta = {'client_version': CLIENT_VERSION, 'package_name': PACKAGE_NAME,
                    'user_id': self.user_id if auth else '', 'timestamp': ts, 'captcha_sign': '1.' + sign}
        body = {'action': action, 'captcha_token': self.captcha_auth if auth else self.captcha, 'client_id': CLIENT_ID,
                'device_id': self.device, 'meta': meta, 'redirect_uri': 'xlaccsdk01://xbase.cloud/callback?state=harbor'}
        try:
            async with self.session.post(CAPTCHA_URL, json=body, headers=self._headers(auth)) as r:
                data = await r.json(content_type=None)
        except Exception as e:
            raise PikPakError(f'無法連線到 PikPak：{e}')
        if not data.get('captcha_token'):
            if data.get('url'):
                raise PikPakError('PikPak 要求驗證這台電腦：請先用瀏覽器登入 mypikpak.com 一次再試')
            raise PikPakError(f"PikPak 拒絕了驗證（{data.get('error_description') or data.get('error') or data}）")
        if auth:
            self.captcha_auth = data['captcha_token']
        else:
            self.captcha = data['captcha_token']

    def _take(self, data: dict, source: str, via: str):
        self.token, self.refresh_token = data.get('access_token') or '', data.get('refresh_token') or ''
        self.user_id = data.get('user_id') or ''
        self.expires_at = float(data.get('expires_at') or 0)
        self.source, self.via = source, via
        self.device = data.get('device') or self.device

    async def _sign_in(self):
        """Log in with Firefox's PikPak login only (v3.21.0: no password, logging in with it got the account
        held for review by PikPak), in this order:
          1. Firefox's login while its access token is fresh (used as is: Firefox refreshes it itself)
          2. the tokens saved in pikpak_session.json (refreshed when old)
          3. Firefox's refresh token when its access token is old (the new tokens are saved and used from
             then on; Firefox may have to log in again the next time mypikpak.com is opened there)
        Access tokens PikPak already refused (self.dead) are skipped. Raises LoginError."""
        errors, ff = [], None
        try:
            ff = await asyncio.get_running_loop().run_in_executor(None, firefox_login)
        except PikPakError as e:
            errors.append(f'Firefox：{e}')
        if (ff and ff['access_token'] and ff['access_token'] not in self.dead
                and time.time() < ff['expires_at'] - 300):
            self._take(ff, 'firefox', 'firefox')
            return
        saved = _session_load()
        if saved:
            self._take(saved, saved['source'], 'saved')
            if self.token not in self.dead and time.time() < self.expires_at - 300:
                return
            try:
                await self._refresh()
                return
            except PikPakError as e:
                errors.append(f'儲存的登入已失效（{e}）')
        if ff and ff['refresh_token'] and ff['refresh_token'] != saved.get('refresh_token'):
            self._take(ff, 'firefox', 'firefox')
            try:
                await self._refresh()
                return
            except PikPakError as e:
                errors.append(f'Firefox 的 PikPak 登入已過期（{e}），用 Firefox 打開 mypikpak.com 重新登入')
        self.token = ''
        self.account_error = '；'.join(errors) or f'沒有可用的 PikPak 登入（{LOGIN_HINT}）'
        raise LoginError(self.account_error)

    async def _relogin(self):
        """The access token stopped working during a download: log in again the same way (Firefox has
        usually refreshed its own login by then: read it again first), never with the refused token."""
        if self.token:
            self.dead.add(self.token)
        await self._sign_in()

    async def relogin(self):
        """Log in again after the login stopped working (raises LoginError while it can't)."""
        await self._relogin()
        self.account_error = ''
        self.captcha_auth = ''          # was for the old login: a new one is asked for (as after _sign_in)

    async def _refresh(self):
        if not self.refresh_token:
            raise PikPakError('沒有 refresh token')
        try:
            async with self.session.post(USER_API + '/v1/auth/token', params={'client_id': CLIENT_ID},
                                         json={'client_id': CLIENT_ID, 'client_secret': CLIENT_SECRET,
                                               'grant_type': 'refresh_token', 'refresh_token': self.refresh_token},
                                         headers={'User-Agent': USER_AGENT, 'X-Device-ID': self.device}) as r:
                data = await r.json(content_type=None)
        except Exception as e:
            raise PikPakError(f'無法連線到 PikPak：{e}')
        if not data.get('access_token'):
            self.token = ''
            raise PikPakError(data.get('error') or f'HTTP {r.status}')
        self._took_tokens(data)

    def _took_tokens(self, data: dict):
        self.token, self.refresh_token = data['access_token'], data.get('refresh_token') or self.refresh_token
        self.user_id = data.get('sub') or self.user_id
        self.expires_at = time.time() + int(data.get('expires_in') or 3600)
        _session_save({'source': self.source, 'device': self.device, 'access_token': self.token, 'refresh_token': self.refresh_token,
                       'user_id': self.user_id, 'expires_at': self.expires_at})

    async def _call(self, method: str, path: str, params: dict = None, body: dict = None,
                    fresh_captcha: bool = False, auth: bool = False) -> dict:
        """One drive API call (auth = as the account); refreshes the captcha token (error 9) or logs in
        again (expired token)."""
        if fresh_captcha:
            await self._refresh_captcha(f'{method}:{path}', auth=auth)
        relogged = False
        for _ in range(4):
            try:
                async with self.session.request(method, API + path, params=params, json=body,
                                                headers=self._headers(auth)) as r:
                    data = await r.json(content_type=None)
            except Exception as e:
                raise PikPakError(f'無法連線到 PikPak：{e}')
            code = (data or {}).get('error_code') or 0
            if code == 9:                       # captcha token expired
                await self._refresh_captcha(f'{method}:{path}', auth=auth)
                continue
            if auth and code in AUTH_EXPIRED:
                if not self.login or relogged:
                    raise LoginError(f'PikPak 不接受這個登入（{data.get("error") or code}）')
                relogged = True
                await self._relogin()
                await self._refresh_captcha(f'{method}:{path}', auth=True)
                continue
            if code == 10:
                raise PikPakError('PikPak 回應操作太頻繁，請稍後再試')
            if code:
                raise PikPakError(data.get('error_description') or data.get('error') or f'PikPak 錯誤 {code}')
            return data or {}
        raise PikPakError('PikPak 驗證一直失敗')

    async def _get(self, path: str, params: dict) -> dict:
        return await self._call('GET', path, params)

    async def folder(self, parent_id: str = '') -> list:
        """The entries of one folder of the share ('' = the share's top level)."""
        files, page = [], ''
        while True:
            params = {'share_id': self.share_id, 'parent_id': parent_id, 'thumbnail_size': 'SIZE_LARGE',
                      'with_audit': 'true', 'limit': '100', 'pass_code_token': self.pass_token,
                      'filters': json.dumps({'phase': {'eq': 'PHASE_TYPE_COMPLETE'}, 'trashed': {'eq': False}})}
            if page:
                params['page_token'] = page
            data = await self._get('/drive/v1/share/detail', params)
            status = data.get('share_status') or 'OK'
            if status in ('PASS_CODE_EMPTY', 'PASS_CODE_ERROR'):
                raise PikPakError('這個分享需要提取碼：請在連結後面加上 ?pwd=提取碼 再傳一次'
                                  if status == 'PASS_CODE_EMPTY' else '提取碼不正確')
            if status != 'OK':
                raise PikPakError(data.get('share_status_text') or f'分享無法使用（{status}）')
            files += data.get('files') or []
            page = data.get('next_page_token') or ''
            if not page or len(files) >= MAX_FILES:
                return files

    async def walk(self) -> list:
        """Every file of the share: [{id, name, size, path (folders inside the share, list)}]."""
        out, todo = [], [('', [])]
        while todo and len(out) < MAX_FILES:
            parent, path = todo.pop(0)
            for f in await self.folder(parent):
                if f.get('kind') == FOLDER_KIND:
                    if len(path) < MAX_DEPTH:
                        todo.append((f.get('id') or '', path + [f.get('name') or '']))
                elif f.get('id'):
                    out.append({'id': f['id'], 'name': f.get('name') or f['id'],
                                'size': int(f.get('size') or 0), 'path': path})
        return out

    async def link(self, file_id: str) -> dict:
        """{name, size, url, preview} with a fresh direct download URL; `preview` = the share of the file
        PikPak serves without a login (1 = all of it)."""
        data = await self._get('/drive/v1/share/file_info', {'share_id': self.share_id, 'file_id': file_id,
                                                            'pass_code_token': self.pass_token})
        f = data.get('file_info') or {}
        url = f.get('web_content_link') or ''
        preview = 1
        if not url:
            medias = f.get('medias') or []
            original = next((m for m in medias if m.get('is_origin')), medias[0] if medias else {})
            url = (original.get('link') or {}).get('url') or ''
            preview = _play_range(f)             # only the player's URLs: limited for anonymous users
        if not url:
            raise PikPakError('PikPak 沒有給這個檔案的下載網址')
        return {'name': f.get('name') or file_id, 'size': int(f.get('size') or 0), 'url': url, 'preview': preview}

    async def fetch(self, url: str, dest: str, on_bytes, expected: int = 0) -> int:
        """Download `url` to `dest` (via dest.part, resumed by a retry). Returns the size. With `expected`
        (the share's size) a shorter result raises PreviewOnly and the .part is removed."""
        part = dest + '.part'
        have = os.path.getsize(part) if os.path.exists(part) else 0
        headers = {'User-Agent': USER_AGENT}
        if have:
            headers['Range'] = f'bytes={have}-'
        async with self.session.get(url, headers=headers) as r:
            if r.status == 416:                     # nothing more to give: complete, or the preview limit
                pass
            elif r.status not in (200, 206):
                raise PikPakError(f'下載網址回應 HTTP {r.status}')
            else:
                if r.status == 200:
                    have = 0
                with open(part, 'ab' if have else 'wb') as out:
                    async for chunk in r.content.iter_chunked(CHUNK):
                        out.write(chunk)
                        on_bytes(len(chunk))
        got = os.path.getsize(part) if os.path.exists(part) else 0
        if expected and got != expected:
            try:
                os.remove(part)
            except OSError:
                pass
            if got < expected:
                raise PreviewOnly(got / expected)
            raise PikPakError(f'下載的大小不對（{got} / {expected} bytes）')
        os.replace(part, dest)
        return os.path.getsize(dest)


    # ─── logged in: save a file of the share into the account's drive, download it, delete it ──

    async def transfer_left(self) -> dict:
        """The account's download allowance: {day, day_total, month, month_total} in bytes (left / limit;
        a missing limit counts as unlimited)."""
        data = await self._call('GET', '/vip/v1/quantity/list', {'type': 'transfer'}, auth=True)
        base = data.get('base') or {}
        out = {}
        for name, key in (('day', 'download_daily'), ('month', 'download')):
            q = base.get(key) or {}
            total = int(q.get('total_assets') or 0)
            out[name + '_total'] = total or float('inf')
            out[name] = max(total - int(q.get('assets') or 0), 0) if total else float('inf')
        return out

    async def space_left(self) -> int:
        """Free space of the drive: limit - usage (usage counts the trash too; usage_in_trash is not
        reliable, rclone ignores it as well, and subtracting it again counted the trash twice)."""
        quota = (await self._call('GET', '/drive/v1/about', auth=True)).get('quota') or {}
        if quota.get('is_unlimited'):
            return 1 << 62
        return int(quota.get('limit') or 0) - int(quota.get('usage') or 0)

    async def _wait_task(self, data: dict, what: str):
        """Deleting files and emptying the trash are tasks PikPak runs after answering: wait until the task
        is done, so the space is really free before the next file is saved."""
        task = (data or {}).get('task_id')
        if not task:
            return
        delay, deadline = 0.5, time.time() + TASK_WAIT
        while time.time() < deadline:
            try:
                info = await self._call('GET', f'/drive/v1/tasks/{task}', auth=True)
            except LoginError:
                raise
            except PikPakError as e:
                logger.debug(f'PikPak：讀不到{what}的進度: {e}')
                return
            phase = info.get('phase') or ''
            if phase == 'PHASE_TYPE_ERROR':
                raise PikPakError(f'PikPak {what}失敗（{info.get("message") or phase}）')
            if phase in ('', 'PHASE_TYPE_COMPLETE'):
                return
            await asyncio.sleep(delay)
            delay = min(delay * 2, 5)
        logger.warning(f'PikPak：{what}等了 {TASK_WAIT} 秒還沒完成')

    async def empty_trash(self):
        """Delete everything in the drive's trash for good. Files deleted on the PikPak site (or left there
        by versions before 3.21.0, which trashed a copy and then deleted it while the trash task was still
        running) stay in the trash and keep taking the drive's space."""
        data = await self._call('PATCH', '/drive/v1/files/trash:empty', fresh_captcha=True, auth=True)
        await self._wait_task(data, '清空資源回收桶')

    async def drive_files(self, folder: str) -> list:
        """Every entry (not trashed) of a folder of the account's drive, all pages."""
        files, page = [], ''
        while True:
            params = {'parent_id': folder, 'limit': '100', 'thumbnail_size': 'SIZE_SMALL',
                      'filters': json.dumps({'trashed': {'eq': False}})}
            if page:
                params['page_token'] = page
            data = await self._call('GET', '/drive/v1/files', params, auth=True)
            files += data.get('files') or []
            page = data.get('next_page_token') or ''
            if not page or len(files) >= MAX_FILES:
                return files

    async def save(self, file_id: str, name: str, size: int) -> str:
        """Save one file of the share into the drive (PikPak puts it in "Pack From Shared");
        returns the id of the copy once it is there. A copy an earlier attempt left there is used
        instead of saving the file again (each extra copy takes drive space)."""
        folders = _pending_folders()
        copies = []
        for folder in folders:
            try:
                copies = [f for f in await self.drive_files(folder) if _is_copy(f, name, size)]
            except LoginError:
                raise
            except PikPakError:
                continue
            if copies:
                break
        done = [f for f in copies if f.get('phase') == 'PHASE_TYPE_COMPLETE']
        if done:
            copy = max(done, key=lambda f: f.get('created_time') or '')
            _pending_add(copy['id'])
            logger.info(f'PikPak：沿用雲端裡已有的 {name}')
            return copy['id']
        if copies:          # still being copied (an earlier attempt): wait for it
            folder = copies[0].get('parent_id') or folder
        else:
            data = await self._call('POST', '/drive/v1/share/restore',
                                    body={'share_id': self.share_id, 'pass_code_token': self.pass_token,
                                          'file_ids': [file_id]}, fresh_captcha=True, auth=True)
            folder = data.get('file_id') or ''
            _pending_add_folder(folder)
        deadline = time.time() + min(RESTORE_WAIT + size / 1024 ** 3 * RESTORE_WAIT_PER_GB, RESTORE_WAIT_MAX)
        while time.time() < deadline:
            await asyncio.sleep(2)
            done = [f for f in await self.drive_files(folder)
                    if _is_copy(f, name, size) and f.get('phase') == 'PHASE_TYPE_COMPLETE']
            if done:
                copy = max(done, key=lambda f: f.get('created_time') or '')
                _pending_add(copy['id'])
                return copy['id']
        raise PikPakError('轉存到 PikPak 雲端後一直找不到檔案')

    async def own_link(self, own_id: str) -> str:
        info = await self._call('GET', f'/drive/v1/files/{own_id}', {'usage': 'FETCH', 'thumbnail_size': 'SIZE_SMALL'},
                                fresh_captcha=True, auth=True)
        url = info.get('web_content_link') or ((info.get('links') or {}).get('application/octet-stream') or {}).get('url')
        if not url:
            raise PikPakError('PikPak 沒有給雲端檔案的下載網址')
        return url

    async def _gone(self, own_id: str) -> bool:
        """The drive no longer has this file (deleted elsewhere): nothing left to delete."""
        try:
            await self._call('GET', f'/drive/v1/files/{own_id}', {'thumbnail_size': 'SIZE_SMALL'}, auth=True)
        except LoginError:
            raise
        except PikPakError as e:
            text = str(e).lower()
            return 'not_found' in text or 'not found' in text or 'not exist' in text or '不存在' in text
        return False

    async def discard(self, own_ids: list):
        """Delete the copies for good (not into the trash, which keeps taking space) and wait until PikPak
        has done it."""
        if not own_ids:
            return
        try:
            data = await self._call('POST', '/drive/v1/files:batchDelete', body={'ids': own_ids},
                                    fresh_captcha=True, auth=True)
            await self._wait_task(data, '刪除雲端檔案')
        except LoginError:
            raise
        except PikPakError:
            if len(own_ids) == 1:
                if not await self._gone(own_ids[0]):
                    raise
            else:       # one id that is already gone must not keep the others in the drive
                failed = []
                for one in own_ids:
                    try:
                        await self.discard([one])
                    except LoginError:
                        raise
                    except PikPakError as e:
                        failed.append(str(e))
                if failed:
                    raise PikPakError(f'{len(failed)} 個雲端檔案刪除失敗（{failed[0]}）')
                return
        _pending_remove(own_ids)

    async def clean_pending(self, files: list = None):
        """Delete copies an interrupted download left in the drive (ids in .tad/pikpak_pending.json). With
        the share's `files`, also every copy of one of them in the folders saved copies went to (a copy
        that showed up after save() gave up waiting was never recorded and kept taking space)."""
        ids = _pending_load()
        if files:
            sizes = {}
            for f in files:
                sizes.setdefault(f['size'], []).append(f['name'])
            folders, known = _pending_folders(), True
            if not folders:     # (pending files from before 3.20.1 don't know the folder) the top level + its folders
                known = False
                try:
                    top = await self.drive_files('')
                except LoginError:
                    raise
                except PikPakError as e:
                    logger.debug(f'PikPak：讀不到雲端的資料夾: {e}')
                    top = []
                folders = ([''] if top else []) + [d['id'] for d in top if d.get('kind') == FOLDER_KIND and d.get('id')][:20]
            for folder in folders:
                try:
                    found = await self.drive_files(folder)
                except LoginError:
                    raise
                except PikPakError as e:
                    logger.debug(f'PikPak：讀不到雲端資料夾 {folder}: {e}')
                    continue
                copies = [d['id'] for d in found if d.get('id') and d['id'] not in ids and
                          any(_is_copy(d, name, int(d.get('size') or 0)) for name in sizes.get(int(d.get('size') or 0), []))]
                if copies and not known and folder:
                    _pending_add_folder(folder)
                ids += copies
        if ids:
            try:
                await self.discard(ids)
                logger.info(f'PikPak：清掉留在雲端的 {len(ids)} 個檔案')
            except LoginError:
                raise
            except PikPakError as e:
                logger.warning(f'PikPak：清除留在雲端的檔案失敗: {e}')


def _session_path() -> str:
    from config.config import get_app_dir
    return os.path.join(get_app_dir(), SESSION_FILE)


# pikpak_session.json: {source 'firefox', device, access_token, refresh_token, user_id, expires_at}
# (3.20.x also wrote `account` / `password_login_at` and password logins: dropped / ignored)
TOKEN_KEYS = ('source', 'account', 'device', 'access_token', 'refresh_token', 'user_id', 'expires_at')


def _session_raw() -> dict:
    try:
        with open(_session_path(), encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _session_write(data: dict):
    path = _session_path()
    tmp = path + '.tmp'
    try:
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f)
        os.replace(tmp, path)
    except OSError as e:
        logger.warning(f'PikPak 登入資訊存檔失敗: {e}')


def _session_load() -> dict:
    """The saved tokens of a chain started from Firefox's login, {} otherwise (a password login saved by
    3.20.x or older is not used)."""
    data = _session_raw()
    if not (data.get('access_token') or data.get('refresh_token')) or data.get('source') != 'firefox':
        return {}
    return data


def _session_save(tokens: dict):
    data = {k: v for k, v in _session_raw().items() if k not in TOKEN_KEYS}
    _session_write({**data, **tokens})


def forget_saved_login():
    """Drop the saved tokens (the next download takes Firefox's login again)."""
    _session_write({k: v for k, v in _session_raw().items() if k not in TOKEN_KEYS + ('password_login_at',)})


# ─── web library 🔑 登入檢查 (library/server.py /api/logins/pikpak) ──────────────

def mask_account(text: str) -> str:
    """'someone@example.com' -> 'so***@e***.com', a phone / name keeps its first 2 and last 2 characters."""
    text = text or ''
    if '@' in text:
        local, _, domain = text.partition('@')
        host, dot, tld = domain.rpartition('.')
        return f'{local[:2]}***@{(host or tld)[:1]}***{dot}{tld if host else ""}'
    return text[:2] + '***' + text[-2:] if len(text) > 4 else text[:1] + '***'


def _finite(value):
    return None if value == float('inf') else value


async def check_login() -> dict:
    """Log in the way a download would (Firefox's login, else the saved tokens) and read the account:
    {ok, via, user, space, allowance} or {ok: False, error}."""
    import aiohttp
    c = ShareClient('')
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60)) as c.session:
            await c._sign_in()
            about = await c._call('GET', '/drive/v1/about', fresh_captcha=True, auth=True)
            allowance = await c.transfer_left()
            user = ''
            try:
                async with c.session.get(USER_API + '/v1/user/me', headers=c._headers(True)) as r:
                    me = await r.json(content_type=None)
                user = mask_account(me.get('email') or me.get('phone_number') or me.get('name') or '')
            except Exception:
                pass
    except PikPakError as e:
        return {'ok': False, 'error': str(e)}
    except Exception as e:
        return {'ok': False, 'error': f'無法連線到 PikPak：{e}'}
    quota = about.get('quota') or {}
    return {'ok': True, 'via': c.via, 'source': c.source, 'user': user, 'expires_at': c.expires_at,
            'space': {'limit': None if quota.get('is_unlimited') else int(quota.get('limit') or 0),
                      'usage': int(quota.get('usage') or 0), 'trash': int(quota.get('usage_in_trash') or 0)},
            'allowance': {k: _finite(v) for k, v in allowance.items()}}


async def login_status() -> dict:
    """Everything the 登入檢查 page shows about PikPak; never contains a token."""
    firefox = {'found': False}
    try:
        info = await asyncio.get_running_loop().run_in_executor(None, firefox_login)
        firefox.update(found=True, profile=info['profile'], expires_at=info['expires_at'],
                       fresh=time.time() < info['expires_at'] - 300)
    except PikPakError as e:
        firefox['error'] = str(e)
    saved = _session_load()
    return {
        'firefox': firefox,
        'saved': {'expires_at': float(saved.get('expires_at') or 0)} if saved else None,
        'check': await check_login(),
    }


def _pending_path() -> str:
    from config.config import get_data_dir
    return os.path.join(get_data_dir(), PENDING_FILE)


# pikpak_pending.json: {version 2, ids: [copies not deleted yet], folders: [drive folders saved copies went to]}
MAX_PENDING_FOLDERS = 10


def _pending_raw() -> dict:
    try:
        with open(_pending_path(), encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _pending_load() -> list:
    return [str(i) for i in _pending_raw().get('ids') or []]


def _pending_folders() -> list:
    return [str(i) for i in _pending_raw().get('folders') or []]


def _pending_write(ids: list = None, folders: list = None):
    data = _pending_raw()
    path = _pending_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump({'version': 2, 'ids': ids if ids is not None else data.get('ids') or [],
                   'folders': folders if folders is not None else data.get('folders') or []}, f)
    os.replace(tmp, path)


def _pending_save(ids: list):
    _pending_write(ids=ids)


def _pending_add(own_id: str):
    ids = _pending_load()
    if own_id not in ids:
        _pending_save(ids + [own_id])


def _pending_remove(own_ids: list):
    ids = [i for i in _pending_load() if i not in own_ids]
    _pending_save(ids)


def _pending_add_folder(folder: str):
    folders = _pending_folders()
    if folder not in folders:
        _pending_write(folders=([folder] + folders)[:MAX_PENDING_FOLDERS])


def _is_copy(entry: dict, name: str, size: int) -> bool:
    """A file of the drive is a saved copy of the share's file `name` / `size` (PikPak may add 「(1)」 to the
    name when the folder already has one)."""
    if entry.get('kind') == FOLDER_KIND or int(entry.get('size') or 0) != size:
        return False
    got = entry.get('name') or ''
    if got == name:
        return True
    stem, ext = os.path.splitext(name)
    return re.fullmatch(re.escape(stem) + r'\s*[(（]\d+[)）]' + re.escape(ext), got) is not None

def _summary(files: list) -> dict:
    videos = [f for f in files if _media_kind(f['name']) == 'video']
    photos = [f for f in files if _media_kind(f['name']) == 'photo']
    return {'videos': len(videos), 'photos': len(photos), 'other': len(files) - len(videos) - len(photos),
            'size': sum(f['size'] for f in videos + photos), 'media': videos + photos}


def _gb(size: int) -> str:
    return f'{size / 1024 ** 3:.2f} GB' if size >= 1024 ** 3 else f'{size / 1024 ** 2:.1f} MB'


class PikPakDownloader:

    # ─── step 1: list the share + folder picker ──────────────────────────────

    async def start_flow(self, url: str, user_id: int, processing_msg, folder_navigator) -> None:
        await processing_msg.edit_text("🔍 正在讀取 PikPak 分享...")
        share_id = share_id_of(url)
        account_note, allowance, preview = '', None, 1
        try:
            async with ShareClient(share_id, _query(url, 'pwd'), login=True) as client:
                files = await client.walk()
                account_note = client.account_error
                first_video = next((f for f in files if _media_kind(f['name']) == 'video'), None)
                if first_video:
                    try:
                        preview = (await client.link(first_video['id']))['preview']
                        if preview < 1 and client.logged_in:
                            allowance = await client.transfer_left()
                    except PikPakError as e:
                        logger.debug(f'PikPak 預覽限制檢查失敗: {e}')
        except PikPakError as e:
            await processing_msg.edit_text(f"❌ 無法讀取 PikPak 分享\n{e}")
            return
        except Exception as e:
            logger.error(f'PikPak 分享讀取失敗: {e}')
            await processing_msg.edit_text(f"❌ 無法讀取 PikPak 分享：{e}")
            return

        s = _summary(files)
        if not s['media']:
            await processing_msg.edit_text(f"❌ 這個分享裡沒有影片或圖片（{len(files)} 個其他檔案）")
            return

        nav_text, markup = folder_navigator.start_folder_selection(user_id, [], {})
        state = folder_navigator.get_user_state(user_id)
        state.pending_url = url
        state.url_type = 'pikpak'

        title = (files[0]['path'][0] if files[0]['path'] and all(f['path'][:1] == files[0]['path'][:1] for f in files)
                 else share_id)
        done = sum(1 for f in s['media'] if _already(f['id'], f['size']))
        broken = [f for f in s['media'] if _incomplete(f['id'], f['size'])]
        lines = [f"☁️ PikPak 分享：{title[:80]}",
                 f"🎬 影片 {s['videos']} 部、🖼 圖片 {s['photos']} 張，共 {_gb(s['size'])}"]
        if s['other']:
            lines.append(f"（略過 {s['other']} 個非影片 / 圖片的檔案）")
        if done:
            lines.append(f"✅ 其中 {done} 個已下載過，會略過")
        if preview < 1 and allowance is not None:
            videos = [f for f in s['media'] if _media_kind(f['name']) == 'video' and not _already(f['id'], f['size'])]
            big = [f for f in videos if f['size'] > ACCOUNT_MAX_FILE]
            need = sum(f['size'] for f in videos if f['size'] <= ACCOUNT_MAX_FILE)
            lines.append("🔑 這個分享的影片 PikPak 只開放預覽，會用你的 PikPak 帳號轉存後下載完整檔案"
                         "（一次一個，下載完就從雲端刪除並清掉垃圾桶）")
            if allowance['day_total'] != float('inf'):
                days = math.ceil(need / allowance['day_total']) if need else 0
                lines.append(f"📊 今天的下載額度還剩 {_gb(allowance['day'])} / {_gb(allowance['day_total'])}；"
                             f"影片共 {_gb(need)}" + (f"，大約要 {days} 天" if days > 1 else ''))
                if need > allowance['day']:
                    lines.append("⏸ 額度用完會暫停，每 5 分鐘查一次額度，恢復後自動繼續（不用再傳連結）")
            if big:
                lines.append(f"⏭ {len(big)} 部超過 5.8 GB 會略過（免費帳號的雲端只有 6 GB）")
        elif preview < 1:
            lines.append("⚠️ 這個分享的影片 PikPak 只開放預覽：沒有登入只能下載前面一部分，"
                         "播到一半就會壞掉，所以影片會略過不下載（圖片不受影響）")
            lines.append(f"🔑 PikPak 帳號登入失敗：{account_note}" if account_note else
                         f"（{LOGIN_HINT}，就能用帳號下載完整影片）")
        if broken:
            lines.append(f"⚠️ 之前下載的 {len(broken)} 個檔案不完整（只有預覽的部分）：")
            lines += [f"  • {_incomplete(f['id'], f['size'])}" for f in broken[:5]]
        lines.append("📂 會保留分享裡的資料夾結構")
        await processing_msg.edit_text('\n'.join(lines) + f"\n\n{nav_text}", reply_markup=markup)

    # ─── step 2: download after the folder is confirmed ──────────────────────

    async def download(self, url: str, dest_dir: str, processing_msg) -> None:
        from src.records import DownloadRecords

        share_id = share_id_of(url)
        only = _query(url, 'file')            # 下載紀錄: download one file again
        os.makedirs(dest_dir, exist_ok=True)
        db = DownloadRecords()
        start = time.time()
        stats = {'bytes': 0, 'done': 0, 'skipped': 0, 'failed': [], 'not': {}}   # not: reason -> names
        # out: stop using the account (reason), skip the rest; wait: the allowance is used up, text while waiting
        account = {'lock': asyncio.Lock(), 'out': '', 'wait': '', 'login': False, 'trash_emptied': False}
        token = uuid.uuid4().hex[:12]
        stop_wait = asyncio.Event()
        _quota_waits[token] = stop_wait

        try:
            async with ShareClient(share_id, _query(url, 'pwd'), login=True) as client:
                await _safe_edit(processing_msg, "🔍 正在讀取 PikPak 分享...")
                # logged in at the start: files that need the account wait for a lost login instead of
                # being reported as preview-only
                account['login'] = client.logged_in
                if only:
                    info = await client.link(only)
                    media = todo = [{'id': only, 'name': info['name'], 'size': info['size'], 'path': []}]
                else:
                    media = _summary(await client.walk())['media']
                    todo = [f for f in media if not _already(f['id'], f['size'])]
                    stats['skipped'] = len(media) - len(todo)
                if client.logged_in:
                    try:
                        await client.clean_pending(media)
                    except LoginError as e:
                        logger.warning(f'PikPak：清除留在雲端的檔案時登入失效: {e}')
                total = len(todo)
                total_bytes = sum(f['size'] for f in todo)
                if not todo:
                    await _safe_edit(processing_msg, "✅ 這個分享的影片 / 圖片都已下載過")
                    return

                sem = asyncio.Semaphore(PARALLEL)
                stop_ticker = asyncio.Event()

                async def ticker():
                    shown = None
                    while not stop_ticker.is_set():
                        try:
                            await asyncio.wait_for(stop_ticker.wait(), 5)
                        except asyncio.TimeoutError:
                            pass
                        if stop_ticker.is_set():
                            return
                        pct = stats['bytes'] / total_bytes * 100 if total_bytes else 0
                        progress = (f"{stats['done']}/{total} 個檔案\n"
                                    f"📦 {_gb(stats['bytes'])} / {_gb(total_bytes)}（{pct:.1f}%）"
                                    + (f"\n❌ 失敗 {len(stats['failed'])} 個" if stats['failed'] else ''))
                        if account['wait'] and not stop_wait.is_set():
                            text, markup = f"{account['wait']}\n\n已下載 {progress}", _stop_markup(token)
                        else:
                            speed = stats['bytes'] / max(time.time() - start, 0.1) / 1024 ** 2
                            text, markup = f"⬇️ PikPak 下載中：{progress}\n⚡ {speed:.1f} MB/s", None
                        if (text, markup is None) != shown:     # waiting for hours: no identical edits
                            shown = (text, markup is None)
                            await _safe_edit(processing_msg, text, markup)

                async def wait_for_allowance(need: int, name: str):
                    """Called holding the account lock: returns once today's and this month's allowance cover
                    `need` bytes, asking PikPak every QUOTA_POLL s until then (other files that need no account
                    keep downloading). Raises NoRetry when 「⏹ 停止等待」 is pressed or PikPak can't be asked."""
                    failures = 0
                    left = await client.transfer_left()
                    while left['day'] < need or left['month'] < need:
                        daily = left['day'] < need
                        if not account['wait']:
                            logger.info(f"PikPak {'今天' if daily else '這個月'}的下載額度不夠"
                                        f"（剩 {_gb(left['day'] if daily else left['month'])}，要 {_gb(need)}），"
                                        f"每 {QUOTA_POLL // 60} 分鐘查一次")
                        at = time.strftime('%H:%M', time.localtime(time.time() + QUOTA_POLL))
                        account['wait'] = (
                            f"⏸ {'今天' if daily else '這個月'}的 PikPak 下載額度用完了"
                            f"（剩 {_gb(left['day'] if daily else left['month'])} / "
                            f"{_gb(left['day_total'] if daily else left['month_total'])}，"
                            f"下一個檔案「{name[:60]}」要 {_gb(need)}）\n"
                            f"🔄 每 {QUOTA_POLL // 60} 分鐘查一次額度，夠了就自動繼續（下次查詢 {at}）"
                            + ('' if daily else '\n（每月額度要到下個月才會恢復）')
                            + "\n⏹ 不想等可以按「停止等待」，之後再傳一次連結會接著下載")
                        try:
                            await asyncio.wait_for(stop_wait.wait(), QUOTA_POLL)
                        except asyncio.TimeoutError:
                            pass
                        if stop_wait.is_set():
                            account['wait'], account['out'] = '', QUOTA_STOPPED_REASON
                            logger.info('PikPak：停止等待下載額度')
                            raise NoRetry(QUOTA_STOPPED_REASON)
                        try:
                            left = await client.transfer_left()
                            failures = 0
                        except LoginError:
                            raise                       # via_account() waits for the login
                        except PikPakError as e:
                            failures += 1
                            logger.warning(f'PikPak 下載額度查詢失敗（連續第 {failures} 次）: {e}')
                            if failures >= QUOTA_POLL_FAILURES:
                                account['wait'] = ''
                                account['out'] = f'查不到 PikPak 下載額度（{e}）、沒有下載（再傳一次連結會接著下載）'
                                raise NoRetry(account['out'])
                    if account['wait']:
                        logger.info('PikPak 下載額度夠了，繼續下載')
                        account['wait'] = ''

                async def wait_for_login(reason: str):
                    """Called holding the account lock when the login stopped working: tries to log in again
                    every LOGIN_POLL s (Firefox's login is read again each time, so opening mypikpak.com in
                    Firefox is enough) until it works; files that need no account keep downloading. Copies
                    left in the drive by the interrupted file are deleted afterwards. Raises NoRetry when
                    「⏹ 停止等待」 is pressed."""
                    logger.warning(f'PikPak 登入失效，帳號下載暫停，每 {LOGIN_POLL // 60} 分鐘重試登入: {reason}')
                    while True:
                        at = time.strftime('%H:%M', time.localtime(time.time() + LOGIN_POLL))
                        account['wait'] = (
                            f"⏸ PikPak 的登入失效了，需要帳號的檔案暫停下載\n（{reason[:300]}）\n"
                            f"🔑 用 Firefox 打開 mypikpak.com 登入一下（或到影片庫的「🔑 登入檢查」頁看看）；"
                            f"每 {LOGIN_POLL // 60} 分鐘試一次，登入恢復就自動繼續（下次 {at}）\n"
                            "⏹ 不想等可以按「停止等待」，之後再傳一次連結會接著下載")
                        try:
                            await asyncio.wait_for(stop_wait.wait(), LOGIN_POLL)
                        except asyncio.TimeoutError:
                            pass
                        if stop_wait.is_set():
                            account['wait'], account['out'] = '', LOGIN_STOPPED_REASON
                            logger.info('PikPak：停止等待登入')
                            raise NoRetry(LOGIN_STOPPED_REASON)
                        try:
                            await client.relogin()
                            break
                        except PikPakError as e:
                            reason = str(e)
                            logger.info(f'PikPak 重新登入還是失敗: {reason}')
                    account['wait'] = ''
                    logger.info(f'PikPak 重新登入成功（{client.via}），繼續下載')
                    try:
                        await client.clean_pending(media)
                    except LoginError as e:
                        logger.warning(f'PikPak：清除留在雲端的檔案時登入又失效: {e}')

                async def one(f):
                    async with sem:
                        folder = os.path.join(dest_dir, *[_safe_name(p) for p in f['path']]) if not only else dest_dir
                        os.makedirs(folder, exist_ok=True)
                        dest = os.path.join(folder, _safe_name(f['name']))
                        error = None

                        def on_bytes(n):
                            stats['bytes'] += n

                        async def via_account():
                            """Save into the drive, download the whole file from there, delete the copy;
                            when the login stops working, wait for it (wait_for_login) and go on."""
                            async with account['lock']:            # one at a time: the drive holds 6 GB
                                while True:
                                    if account['out']:
                                        raise NoRetry(account['out'])
                                    try:
                                        if not client.logged_in:
                                            raise LoginError(client.account_error or 'PikPak 的登入失效了')
                                        return await account_steps()
                                    except LoginError as e:
                                        await wait_for_login(str(e))

                        async def account_steps():
                            size = f['size']
                            if size > ACCOUNT_MAX_FILE:
                                raise NoRetry(TOO_BIG_REASON)
                            part = dest + '.part'
                            need = size - (os.path.getsize(part) if os.path.exists(part) else 0)
                            await wait_for_allowance(need, f['name'])
                            if await client.space_left() < size:
                                await client.clean_pending(media)
                                left = await client.space_left()
                                if left < size and not account['trash_emptied']:     # once per download
                                    account['trash_emptied'] = True
                                    try:
                                        await client.empty_trash()
                                        logger.info('PikPak：雲端空間不夠，清空了資源回收桶')
                                    except LoginError:
                                        raise
                                    except PikPakError as e:
                                        logger.warning(f'PikPak：清空資源回收桶失敗: {e}')
                                    left = await client.space_left()
                                if left < size:
                                    logger.warning(f"PikPak 雲端空間不夠：剩 {_gb(max(left, 0))}，"
                                                   f"{f['name']} 要 {_gb(size)}")
                                    raise NoRetry(NO_SPACE_REASON)
                            own = await client.save(f['id'], f['name'], size)
                            try:
                                try:
                                    return await client.fetch(await client.own_link(own), dest, on_bytes, size)
                                except PreviewOnly as e:          # own files are whole: a real failure
                                    raise PikPakError(f'下載不完整（{e.fraction * 100:.0f}%）')
                            finally:
                                try:
                                    await client.discard([own])
                                except PikPakError as e:          # stays in pikpak_pending.json
                                    logger.warning(f"PikPak：雲端的 {f['name']} 刪除失敗，下次會再清: {e}")

                        for attempt in range(RETRIES):
                            if f['size'] and os.path.exists(dest) and os.path.getsize(dest) == f['size']:
                                size = f['size']             # already there (no record yet): just record it
                                break
                            try:
                                info = await client.link(f['id'])       # fresh URL: they expire
                                if info['preview'] < 1 and account['login']:
                                    size = await via_account()
                                elif info['preview'] < 1:
                                    raise PreviewOnly()     # (the API's 0.40 isn't the share actually served)
                                else:
                                    size = await client.fetch(info['url'], dest, on_bytes, f['size'] or info['size'])
                                break
                            except NoRetry as e:                # retrying doesn't change it
                                error = e
                                logger.warning(f"PikPak 略過 {f['name']}: {e}")
                                break
                            except Exception as e:
                                error = e
                                logger.warning(f"PikPak 下載失敗（第 {attempt + 1} 次）{f['name']}: {e}")
                                await asyncio.sleep(3 * (attempt + 1))
                        else:
                            stats['failed'].append(f"{f['name']}：{error}")
                            return
                        if isinstance(error, NoRetry):       # the loop stopped on it: nothing downloaded
                            stats['not'].setdefault(error.group, []).append(f['name'])
                            return
                        kind = _media_kind(f['name'])
                        db.record_download(
                            file_unique_id=f"pikpak_{f['id']}",
                            file_id=f"{share_url(share_id)}?file={f['id']}",
                            message_id=0, chat_id=0,
                            file_name=os.path.basename(dest), file_path=dest,
                            original_file_name=f['name'], file_size=size,
                            file_type=kind or 'document',
                            mime_type=mimetypes.guess_type(dest)[0] or 'application/octet-stream',
                            description='/'.join(f['path'] + [f['name']]),
                        )
                        stats['done'] += 1

                tick = asyncio.create_task(ticker())
                try:
                    await asyncio.gather(*(one(f) for f in todo))
                finally:
                    stop_ticker.set()
                    await tick
        except PikPakError as e:
            await _safe_edit(processing_msg, f"❌ PikPak 下載失敗：{e}")
            return
        finally:
            _quota_waits.pop(token, None)

        took = time.time() - start
        head = '✅ PikPak 下載完成' if stats['done'] or not (stats['not'] or stats['failed']) else '⚠️ PikPak 沒有下載任何檔案'
        lines = [f"{head}：{stats['done']}/{total} 個檔案",
                 f"📦 {_gb(stats['bytes'])}，{took / 60:.1f} 分鐘（{stats['bytes'] / max(took, 0.1) / 1024 ** 2:.1f} MB/s）"]
        if stats['skipped']:
            lines.append(f"⏭ 已下載過略過 {stats['skipped']} 個")
        for reason, names in stats['not'].items():
            lines.append(f"⚠️ {len(names)} 個{reason}：")
            lines += [f"  • {t[:120]}" for t in names[:5]]
        if stats['failed']:
            lines.append(f"❌ 失敗 {len(stats['failed'])} 個（再傳一次連結會只下載缺的）：")
            lines += [f"  • {t[:120]}" for t in stats['failed'][:5]]
        lines.append(f"📁 {dest_dir}")
        await _safe_edit(processing_msg, '\n'.join(lines))


def _record_path(file_id: str) -> str:
    """The path of an earlier download that is still on disk ('' = none / deleted)."""
    from src.records import DownloadRecords
    rec = DownloadRecords().get_downloaded_file_info(f'pikpak_{file_id}')
    path = (rec or {}).get('file_path') or ''
    return path if rec and not rec.get('deleted') and os.path.exists(path) else ''


def _already(file_id: str, size: int = 0) -> bool:
    """Downloaded before, still on disk and (when the share's size is known) complete; a deleted file
    can be downloaded again."""
    path = _record_path(file_id)
    return bool(path) and (not size or os.path.getsize(path) == size)


def _incomplete(file_id: str, size: int) -> str:
    """'name (x %)' of an earlier download that is smaller than the share's file (before v3.18.1 the
    preview part of a video was saved as if it were the whole file), else ''."""
    path = _record_path(file_id)
    if not path or not size:
        return ''
    have = os.path.getsize(path)
    return f'{os.path.basename(path)}（{have / size * 100:.0f}%）' if have < size else ''


def _stop_markup(token: str):
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
    return InlineKeyboardMarkup([[InlineKeyboardButton('⏹ 停止等待（已下載的保留）', callback_data=f'pk_stop:{token}')]])


async def _safe_edit(msg, text: str, markup=None) -> None:
    """Edit the status message; without `markup` the buttons are removed."""
    try:
        await msg.edit_text(text, reply_markup=markup)
    except Exception:
        pass
