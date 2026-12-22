"""
downloaders/x_login.py — Is the X login the downloaders borrow from Firefox working? (v3.20.0)

X downloads (yt-dlp, x_downloader) and X account scans (gallery-dl, x_profile_downloader) use the cookies
of the user's Firefox. The web library's 🔑 登入檢查 page calls login_status():
  - Firefox cookies auth_token / ct0 (/ twid = the logged-in user id) on x.com
  - a live check: GET x.com/i/api/1.1/account/multi/list.json (the web app's account switcher) with those
    cookies and X's public web bearer token -> the account's screen name, is_auth_valid, is_suspended,
    is_protected; 401 = the login expired
  - the installed yt-dlp / gallery-dl versions (gallery-dl below GALLERY_DL_MIN can't read X)
Nothing secret is returned (no cookie values).
"""

import asyncio
import urllib.parse

ACCOUNTS_URL = 'https://x.com/i/api/1.1/account/multi/list.json'
# X's public web-client bearer token (the same one gallery-dl / yt-dlp send; not a user secret)
BEARER = ('AAAAAAAAAAAAAAAAAAAAANRILgAAAAAAnNwIzUejRCOuH5E6I8xnZz4puTs%3D'
          '1Zv7ttfk8LF81IUq16cHjhLTvJu4FA33AGWWjCpTnA')
USER_AGENT = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:133.0) Gecko/20100101 Firefox/133.0'
GALLERY_DL_MIN = (1, 32, 21)      # older versions fail on X's ondemand.s key (account scans)
HOSTS = ('x.com', 'twitter.com')


def _version_tuple(text: str) -> tuple:
    parts = []
    for p in (text or '').split('.'):
        digits = ''.join(ch for ch in p if ch.isdigit())
        if not digits:
            break
        parts.append(int(digits))
    return tuple(parts)


def tools() -> dict:
    out = {}
    try:
        import yt_dlp.version
        out['yt_dlp'] = yt_dlp.version.__version__
    except Exception:
        out['yt_dlp'] = ''
    try:
        import gallery_dl.version
        out['gallery_dl'] = gallery_dl.version.__version__
    except Exception:
        out['gallery_dl'] = ''
    out['gallery_dl_min'] = '.'.join(map(str, GALLERY_DL_MIN))
    out['gallery_dl_ok'] = bool(out['gallery_dl']) and _version_tuple(out['gallery_dl']) >= GALLERY_DL_MIN
    return out


def firefox_cookies() -> dict:
    """{found, profile, cookies {name: value} (only for the live check, never returned), expires, user_id, error}."""
    from downloaders import firefox_profile
    try:
        rows, path = firefox_profile.cookies(HOSTS, {'auth_token', 'ct0', 'twid'})
    except firefox_profile.FirefoxError as e:
        return {'found': False, 'error': str(e)}
    # x.com first (twitter.com cookies are left over from before the rename)
    rows.sort(key=lambda c: c['host'] != 'x.com')
    jar = {}
    for c in rows:
        jar.setdefault(c['name'], c)
    if 'auth_token' not in jar or 'ct0' not in jar:
        return {'found': False, 'profile': firefox_profile.profile_name(path),
                'error': 'Firefox 沒有登入 X（用 Firefox 打開 x.com 登入一次）'}
    twid = urllib.parse.unquote(jar['twid']['value']) if 'twid' in jar else ''
    return {'found': True, 'profile': firefox_profile.profile_name(path),
            'cookies': {k: v['value'] for k, v in jar.items()}, 'expires': jar['auth_token']['expires'],
            'user_id': twid.split('=')[-1] if twid else ''}


async def check(cookies: dict, user_id: str = '') -> dict:
    """Live check with the Firefox cookies: {ok, user, name, suspended, protected} or {ok: False, error}."""
    import aiohttp
    headers = {'authorization': 'Bearer ' + BEARER, 'x-csrf-token': cookies['ct0'],
               'x-twitter-auth-type': 'OAuth2Session', 'x-twitter-active-user': 'yes', 'User-Agent': USER_AGENT,
               'Cookie': f"auth_token={cookies['auth_token']}; ct0={cookies['ct0']}"}
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as s:
            async with s.get(ACCOUNTS_URL, headers=headers) as r:
                status = r.status
                data = await r.json(content_type=None)
    except asyncio.TimeoutError:
        return {'ok': False, 'error': '連線到 X 逾時'}
    except Exception as e:
        return {'ok': False, 'error': f'無法連線到 X：{e}'}
    if status in (401, 403):
        return {'ok': False, 'expired': True,
                'error': 'X 的登入已失效（Firefox 裡的 X 被登出了），用 Firefox 打開 x.com 重新登入'}
    users = (data or {}).get('users') if isinstance(data, dict) else None
    if status != 200 or not isinstance(users, list):
        return {'ok': False, 'error': f'X 回應 HTTP {status}，無法確認登入（X 可能改了網站）'}
    me = next((u for u in users if str(u.get('user_id')) == str(user_id)), None) or \
        next((u for u in users if u.get('is_auth_valid')), None)
    if not me:
        return {'ok': False, 'expired': True, 'error': 'X 的登入已失效，用 Firefox 打開 x.com 重新登入'}
    out = {'ok': bool(me.get('is_auth_valid')) and not me.get('is_suspended'),
           'user': '@' + (me.get('screen_name') or ''), 'name': me.get('name') or '',
           'suspended': bool(me.get('is_suspended')), 'protected': bool(me.get('is_protected'))}
    if me.get('is_suspended'):
        out['error'] = '這個 X 帳號被停用（suspended），下載可能會失敗'
    elif not me.get('is_auth_valid'):
        out['error'] = 'X 的登入已失效，用 Firefox 打開 x.com 重新登入'
    return out


async def login_status() -> dict:
    firefox = await asyncio.get_running_loop().run_in_executor(None, firefox_cookies)
    cookies = firefox.pop('cookies', None)
    result = {'firefox': firefox, 'tools': await asyncio.get_running_loop().run_in_executor(None, tools)}
    result['check'] = await check(cookies, firefox.get('user_id', '')) if cookies else \
        {'ok': False, 'error': firefox.get('error') or 'Firefox 沒有登入 X'}
    firefox.pop('user_id', None)
    return result
