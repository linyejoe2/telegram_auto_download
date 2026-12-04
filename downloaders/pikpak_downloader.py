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

FOLDER_KIND = 'drive#folder'
MAX_DEPTH = 8            # sub folder levels read
MAX_FILES = 5000         # entries read per share
PARALLEL = 3             # files downloaded at the same time
RETRIES = 3              # attempts per file (a retry resumes the .part)
CHUNK = 1 << 20

_SHARE_RE = re.compile(r'https?://(www\.)?mypikpak\.(com|net)/s/(?P<id>[\w-]+)', re.IGNORECASE)


class PikPakError(Exception):
    """A readable reason the share can't be read (shown to the user)."""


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


class ShareClient:
    """One share, read anonymously. Use as `async with ShareClient(share_id, pwd) as c:`."""

    def __init__(self, share_id: str, pass_code: str = ''):
        self.share_id = share_id
        self.pass_code = pass_code
        self.pass_token = ''
        self.device = _md5(share_id + uuid.uuid4().hex)
        self.captcha = ''
        self.session = None

    async def __aenter__(self):
        import aiohttp
        self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, sock_connect=30, sock_read=60))
        await self._refresh_captcha('GET:/drive/v1/share:batch_file_info')
        if self.pass_code:
            data = await self._get('/drive/v1/share', {'share_id': self.share_id, 'pass_code': self.pass_code,
                                                      'thumbnail_size': 'SIZE_LARGE', 'limit': '100'})
            self.pass_token = data.get('pass_code_token') or ''
        return self

    async def __aexit__(self, *exc):
        await self.session.close()

    def _headers(self) -> dict:
        return {'User-Agent': USER_AGENT, 'X-Client-ID': CLIENT_ID, 'X-Device-ID': self.device,
                'X-Captcha-Token': self.captcha}

    async def _refresh_captcha(self, action: str):
        ts = str(int(time.time() * 1000))
        sign = CLIENT_ID + CLIENT_VERSION + PACKAGE_NAME + self.device + ts
        for a in ALGORITHMS:
            sign = _md5(sign + a)
        body = {'action': action, 'captcha_token': self.captcha, 'client_id': CLIENT_ID, 'device_id': self.device,
                'meta': {'client_version': CLIENT_VERSION, 'package_name': PACKAGE_NAME, 'user_id': '',
                         'timestamp': ts, 'captcha_sign': '1.' + sign},
                'redirect_uri': ''}
        try:
            async with self.session.post(CAPTCHA_URL, json=body, headers=self._headers()) as r:
                data = await r.json(content_type=None)
        except Exception as e:
            raise PikPakError(f'無法連線到 PikPak：{e}')
        if not data.get('captcha_token'):
            raise PikPakError(f"PikPak 拒絕了驗證（{data.get('error_description') or data.get('error') or data}）")
        self.captcha = data['captcha_token']

    async def _get(self, path: str, params: dict) -> dict:
        for _ in range(3):
            try:
                async with self.session.get(API + path, params=params, headers=self._headers()) as r:
                    data = await r.json(content_type=None)
            except Exception as e:
                raise PikPakError(f'無法連線到 PikPak：{e}')
            code = data.get('error_code') or 0
            if code == 9:                       # captcha token expired
                await self._refresh_captcha('GET:' + path)
                continue
            if code == 10:
                raise PikPakError('PikPak 回應操作太頻繁，請稍後再試')
            if code:
                raise PikPakError(data.get('error_description') or data.get('error') or f'PikPak 錯誤 {code}')
            return data
        raise PikPakError('PikPak 驗證一直失敗')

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
        """{name, size, url} with a fresh direct download URL."""
        data = await self._get('/drive/v1/share/file_info', {'share_id': self.share_id, 'file_id': file_id,
                                                            'pass_code_token': self.pass_token})
        f = data.get('file_info') or {}
        url = f.get('web_content_link') or ''
        if not url:
            medias = f.get('medias') or []
            url = ((medias[0].get('link') or {}).get('url') or '') if medias else ''
        if not url:
            raise PikPakError('PikPak 沒有給這個檔案的下載網址')
        return {'name': f.get('name') or file_id, 'size': int(f.get('size') or 0), 'url': url}

    async def fetch(self, url: str, dest: str, on_bytes) -> int:
        """Download `url` to `dest` (via dest.part, resumed by a retry). Returns the size."""
        part = dest + '.part'
        have = os.path.getsize(part) if os.path.exists(part) else 0
        headers = {'User-Agent': USER_AGENT}
        if have:
            headers['Range'] = f'bytes={have}-'
        async with self.session.get(url, headers=headers) as r:
            if r.status == 416:                     # the .part is already complete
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
        os.replace(part, dest)
        return os.path.getsize(dest)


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
        try:
            async with ShareClient(share_id, _query(url, 'pwd')) as client:
                files = await client.walk()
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
        done = sum(1 for f in s['media'] if _already(f['id']))
        lines = [f"☁️ PikPak 分享：{title[:80]}",
                 f"🎬 影片 {s['videos']} 部、🖼 圖片 {s['photos']} 張，共 {_gb(s['size'])}"]
        if s['other']:
            lines.append(f"（略過 {s['other']} 個非影片 / 圖片的檔案）")
        if done:
            lines.append(f"✅ 其中 {done} 個已下載過，會略過")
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
        stats = {'bytes': 0, 'done': 0, 'skipped': 0, 'failed': []}

        try:
            async with ShareClient(share_id, _query(url, 'pwd')) as client:
                await _safe_edit(processing_msg, "🔍 正在讀取 PikPak 分享...")
                if only:
                    info = await client.link(only)
                    todo = [{'id': only, 'name': info['name'], 'size': info['size'], 'path': []}]
                else:
                    media = _summary(await client.walk())['media']
                    todo = [f for f in media if not _already(f['id'])]
                    stats['skipped'] = len(media) - len(todo)
                total = len(todo)
                total_bytes = sum(f['size'] for f in todo)
                if not todo:
                    await _safe_edit(processing_msg, "✅ 這個分享的影片 / 圖片都已下載過")
                    return

                sem = asyncio.Semaphore(PARALLEL)
                stop_ticker = asyncio.Event()

                async def ticker():
                    while not stop_ticker.is_set():
                        try:
                            await asyncio.wait_for(stop_ticker.wait(), 5)
                        except asyncio.TimeoutError:
                            pass
                        if stop_ticker.is_set():
                            return
                        speed = stats['bytes'] / max(time.time() - start, 0.1) / 1024 ** 2
                        pct = stats['bytes'] / total_bytes * 100 if total_bytes else 0
                        await _safe_edit(processing_msg,
                                         f"⬇️ PikPak 下載中：{stats['done']}/{total} 個檔案\n"
                                         f"📦 {_gb(stats['bytes'])} / {_gb(total_bytes)}（{pct:.1f}%）\n"
                                         f"⚡ {speed:.1f} MB/s"
                                         + (f"\n❌ 失敗 {len(stats['failed'])} 個" if stats['failed'] else ''))

                async def one(f):
                    async with sem:
                        folder = os.path.join(dest_dir, *[_safe_name(p) for p in f['path']]) if not only else dest_dir
                        os.makedirs(folder, exist_ok=True)
                        dest = os.path.join(folder, _safe_name(f['name']))
                        error = None

                        def on_bytes(n):
                            stats['bytes'] += n
                        for attempt in range(RETRIES):
                            if f['size'] and os.path.exists(dest) and os.path.getsize(dest) == f['size']:
                                size = f['size']             # already there (no record yet): just record it
                                break
                            try:
                                info = await client.link(f['id'])       # fresh URL: they expire
                                size = await client.fetch(info['url'], dest, on_bytes)
                                break
                            except Exception as e:
                                error = e
                                logger.warning(f"PikPak 下載失敗（第 {attempt + 1} 次）{f['name']}: {e}")
                                await asyncio.sleep(3 * (attempt + 1))
                        else:
                            stats['failed'].append(f"{f['name']}：{error}")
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

        took = time.time() - start
        lines = [f"✅ PikPak 下載完成：{stats['done']}/{total} 個檔案",
                 f"📦 {_gb(stats['bytes'])}，{took / 60:.1f} 分鐘（{stats['bytes'] / max(took, 0.1) / 1024 ** 2:.1f} MB/s）"]
        if stats['skipped']:
            lines.append(f"⏭ 已下載過略過 {stats['skipped']} 個")
        if stats['failed']:
            lines.append(f"❌ 失敗 {len(stats['failed'])} 個（再傳一次連結會只下載缺的）：")
            lines += [f"  • {t[:120]}" for t in stats['failed'][:5]]
        lines.append(f"📁 {dest_dir}")
        await _safe_edit(processing_msg, '\n'.join(lines))


def _already(file_id: str) -> bool:
    """Downloaded before and still on disk (a deleted file can be downloaded again)."""
    from src.records import DownloadRecords
    rec = DownloadRecords().get_downloaded_file_info(f'pikpak_{file_id}')
    return bool(rec and not rec.get('deleted') and os.path.exists(rec.get('file_path') or ''))


async def _safe_edit(msg, text: str) -> None:
    try:
        await msg.edit_text(text)
    except Exception:
        pass
