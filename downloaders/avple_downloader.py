"""
downloaders/avple_downloader.py — Download videos from avple.tv (v3.11.0).

Supported URL form:
  https://avple.tv/video/<id>

The site has no yt-dlp extractor and sits behind a Cloudflare bot check, so:
  1. the video page is fetched with curl_cffi impersonating Chrome (plain requests get 403);
  2. its Next.js data (__NEXT_DATA__ -> props.pageProps.instance) holds title, tags, length and
     `play` (a relative HLS path) + `play_source_type`;
  3. the stream URL is built like the site's player does: a mirror host picked from the player
     script's host list + /file/avple-asserts/ (or avple-images) + play. The CDN itself is open
     (no cookies / Referer), so yt-dlp downloads the HLS stream directly.

Flow (same as the other link downloaders):
  1. start_flow()  — fetch metadata, store pending_url, show folder keyboard
  2. download()    — called after folder confirmed; download, pHash, dedup, record
"""

import asyncio
import json
import logging
import os
import random
import re
import sys
import time
import urllib.request
import uuid

logger = logging.getLogger(__name__)

# Ensure the project root is importable (for src.records)
_project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)

SITE = 'https://avple.tv'
# where the site serves its scripts (Next.js assetPrefix)
ASSET_PREFIX = 'https://asserts.avple.tv/file/avple-asserts'

# The player's mirror hosts (all serve the same files). Read from the player script at run time
# (`_player_hosts`); these copies (seen 2026-12) are the fallback when that fails.
VIDEO_HOSTS = [
    'd862cp', 'q2cyl7', 'u89ey', 'zo392', 'wo880', '6m7d', '8bb88', 'fa678', 'pg2z7', '1xp60',
    '47b61', 'i3qss', '10j99', 'je40u', 's2jfy',
]
IMAGE_HOSTS = ['hqua8q61at']
CDN = 'cdnedge.live'

_NEXT_DATA_RE = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)
_HOSTS_RE = re.compile(r'\[((?:"[\w-]+\.cdnedge\.live",?)+)\]')

_hosts_cache: dict = {}   # 'video' / 'image' -> host labels read from the player script


class AvpleError(Exception):
    """A readable reason the video can't be fetched (shown to the user)."""


def video_id(url: str) -> str:
    m = re.search(r'/video/(\d+)', url)
    return m.group(1) if m else ''


def _session():
    try:
        from curl_cffi import requests as cffi_requests
    except ImportError:
        raise AvpleError('需要 curl_cffi 套件才能讀取 avple.tv（pip install curl_cffi）')
    return cffi_requests.Session(impersonate='chrome')


def _player_hosts(session, html: str) -> dict:
    """{'video': [...], 'image': [...]} host labels from the player script, else the built-in lists.

    The script has `u=[<video hosts>]` and `h=[<image hosts>]`; the asserts mirrors used for
    `play_source_type` 12-14 / 17-18 are the video hosts with "1" added to the first label.
    """
    if _hosts_cache:
        return _hosts_cache
    found = {'video': VIDEO_HOSTS, 'image': IMAGE_HOSTS}
    for path in re.findall(r'/_next/static/chunks/[\w.-]+\.js', html):
        try:
            js = session.get(ASSET_PREFIX + path, timeout=20).text
        except Exception:
            continue
        if 'avple-asserts' not in js or CDN not in js:
            continue
        lists = [re.findall(r'"([\w-]+)\.cdnedge\.live"', m) for m in _HOSTS_RE.findall(js)]
        lists.sort(key=len, reverse=True)
        if lists and len(lists[0]) >= 3:
            found = {'video': lists[0], 'image': lists[-1] if len(lists) > 1 else IMAGE_HOSTS}
            break
    _hosts_cache.update(found)
    return found


def stream_candidates(source_type, play: str, hosts: dict) -> list:
    """Possible stream URLs in the order to try, following the site's player (`m(type, play)`)."""
    if not play:
        return []
    if not source_type or source_type == 5 or play.startswith(('http://', 'https://')):
        return [play]
    play = play.lstrip('/')
    if source_type in (12, 13, 14, 17, 18):
        labels, bucket = [h + '1' for h in hosts['video']], 'avple-asserts'
    elif source_type in (1, 1001):
        labels, bucket = list(hosts['image']), 'avple-images'
    elif source_type in (2, 3, 4, 7, 8):
        labels, bucket = list(hosts['video']), 'avple-images'
    else:
        raise AvpleError(f'不支援的影片來源類型 {source_type}')
    random.shuffle(labels)
    return [f'https://{label}.{CDN}/file/{bucket}/{play}' for label in labels]


def _first_working(urls: list) -> str:
    """The first stream URL whose playlist answers (mirrors can be down)."""
    for url in urls[:8]:
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0', 'Referer': SITE + '/'})
            with urllib.request.urlopen(req, timeout=15) as r:
                if r.status == 200 and r.read(7) == b'#EXTM3U':
                    return url
        except Exception as e:
            logger.info(f'avple 串流來源無法使用 {url}: {e}')
    raise AvpleError('找不到可用的影片串流來源')


def fetch_info(url: str) -> dict:
    """Blocking: the video's metadata + a working stream URL."""
    session = _session()
    r = session.get(url, timeout=30)
    if r.status_code == 404:
        raise AvpleError('找不到這部影片（404）')
    if r.status_code != 200:
        raise AvpleError(f'avple.tv 回應 HTTP {r.status_code}')
    m = _NEXT_DATA_RE.search(r.text)
    if not m:
        raise AvpleError('頁面格式不符，可能網站已改版')
    try:
        inst = json.loads(m.group(1))['props']['pageProps']['instance']
    except (ValueError, KeyError, TypeError):
        raise AvpleError('頁面沒有影片資料，可能網站已改版或影片已移除')
    hosts = _player_hosts(session, r.text)
    stream = _first_working(stream_candidates(inst.get('play_source_type'), inst.get('play') or '', hosts))
    return {
        'id': str(inst.get('_id') or video_id(url)),
        'title': (inst.get('title') or '').strip() or video_id(url),
        'tags': [t for t in inst.get('tags') or [] if isinstance(t, str)],
        'actors': [a for a in inst.get('acters') or [] if isinstance(a, str)],
        'length': inst.get('timeLengh') or '',
        'release': inst.get('release') or '',
        'stream': stream,
    }


def description_of(info: dict) -> str:
    """The file's 描述: the title, plus the site's tags / actors so the library search finds them."""
    lines = [info.get('title') or '']
    if info.get('actors'):
        lines.append('演員：' + '、'.join(info['actors']))
    if info.get('tags'):
        lines.append('標籤：' + '、'.join(info['tags']))
    return '\n'.join(line for line in lines if line)


class AvpleDownloader:

    # ─── metadata ────────────────────────────────────────────────────────────

    async def get_info(self, url: str):
        """(info, None) or (None, reason)."""
        loop = asyncio.get_event_loop()
        try:
            return await loop.run_in_executor(None, fetch_info, url), None
        except AvpleError as e:
            return None, str(e)
        except Exception as e:
            logger.error(f'avple 影片資訊獲取失敗: {e}')
            return None, f'無法讀取影片頁面：{e}'

    # ─── step 1: show info + folder picker ───────────────────────────────────

    async def start_flow(self, url: str, user_id: int, processing_msg, folder_navigator) -> None:
        """Fetch metadata, attach pending_url to NavigationState, show folder keyboard."""
        await processing_msg.edit_text("🔍 正在獲取影片資訊...")

        info, reason = await self.get_info(url)
        if not info:
            await processing_msg.edit_text(f"❌ 無法獲取影片資訊\n{reason}")
            return

        title = info['title']
        preview = title[:80] + ('…' if len(title) > 80 else '')

        state = folder_navigator.get_user_state(user_id)
        state.pending_url = url
        state.url_type = 'avple'

        nav_text, markup = folder_navigator.start_folder_selection(user_id, [], {})

        state = folder_navigator.get_user_state(user_id)
        state.pending_url = url
        state.url_type = 'avple'
        folder_navigator.set_site_actors(user_id, info['actors'])   # 「🎬 使用影片資訊」 at the 主演 step

        lines = [f"🎬 {preview}"]
        if info['actors']:
            lines.append(f"👤 {'、'.join(info['actors'])}")
        lines.append(f"⏱ 時長: {info['length'] or '未知'}")
        if info['tags']:
            lines.append(f"🏷 {'、'.join(info['tags'][:8])}")
        await processing_msg.edit_text('\n'.join(lines) + f"\n\n{nav_text}", reply_markup=markup)

    # ─── step 2: download after folder confirmed ──────────────────────────────

    async def download(self, url: str, dest_dir: str, processing_msg) -> None:
        """
        Download the video (HLS via yt-dlp), compute pHash as file_unique_id, check for
        duplicates, and record it.
        """
        import yt_dlp
        from yt_dlp.utils import sanitize_filename
        from downloaders.phasher import get_video_phash_from_path
        from src.records import DownloadRecords

        os.makedirs(dest_dir, exist_ok=True)

        # the stream URL is looked up again: the folder may be chosen long after the link was sent
        await processing_msg.edit_text("🔍 正在取得影片串流...")
        info, reason = await self.get_info(url)
        if not info:
            await processing_msg.edit_text(f"❌ 下載失敗: {reason}")
            return

        uid = uuid.uuid4().hex[:8]
        name = sanitize_filename(info['title'], restricted=False)[:120].strip() or f"avple_{info['id']}"
        outtmpl = os.path.join(dest_dir, f'{name}_{uid}.%(ext)s')

        loop = asyncio.get_event_loop()
        last_edit = [0.0]

        def _progress_hook(d):
            if d['status'] != 'downloading':
                return
            now = time.time()
            if now - last_edit[0] < 3:
                return
            last_edit[0] = now

            downloaded = d.get('downloaded_bytes', 0) or 0
            total = d.get('total_bytes') or d.get('total_bytes_estimate') or 0
            speed = d.get('speed') or 0
            frag, frags = d.get('fragment_index'), d.get('fragment_count')

            if frag and frags:
                text = f"⬇️ 下載中: {frag / frags * 100:.1f}%  速度: {speed / (1024 ** 2):.1f} MB/s"
            elif total:
                text = f"⬇️ 下載中: {downloaded / total * 100:.1f}%  速度: {speed / (1024 ** 2):.1f} MB/s"
            else:
                text = f"⬇️ 已下載: {downloaded / (1024 ** 2):.1f} MB"

            asyncio.run_coroutine_threadsafe(_safe_edit(processing_msg, text), loop)

        opts = {
            'quiet': True,
            'no_warnings': True,
            'noprogress': True,   # the console bar; progress_hooks still report to Telegram
            'outtmpl': outtmpl,
            'merge_output_format': 'mp4',
            'concurrent_fragment_downloads': 8,
            'http_headers': {'Referer': SITE + '/'},
            'progress_hooks': [_progress_hook],
        }

        error: list = [None]

        def _do_download():
            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    ydl.extract_info(info['stream'], download=True)
            except Exception as e:
                error[0] = e

        await loop.run_in_executor(None, _do_download)

        if error[0]:
            await processing_msg.edit_text(f"❌ 下載失敗: {error[0]}")
            return

        matches = [
            os.path.join(dest_dir, f)
            for f in os.listdir(dest_dir)
            if uid in f and not f.endswith(('.part', '.ytdl'))
        ]
        if not matches:
            await processing_msg.edit_text("❌ 下載完成但找不到輸出檔案")
            return

        file_path = max(matches, key=os.path.getsize)
        file_name = os.path.basename(file_path)
        file_size = os.path.getsize(file_path)

        # ── pHash → file_unique_id ──
        await processing_msg.edit_text("🔢 正在計算影片指紋...")
        try:
            phash = await loop.run_in_executor(None, lambda: get_video_phash_from_path(file_path))
        except Exception as e:
            logger.warning(f"pHash 計算失敗: {e}")
            phash = None

        file_unique_id = phash if phash else f"avple_{info['id']}_{file_size}"

        # ── Duplicate check ──
        db = DownloadRecords()
        existing = db.get_downloaded_file_info(file_unique_id) if phash else None
        if existing and not existing['deleted'] and os.path.exists(existing['file_path']):
            existing_path = existing['file_path']
            try:
                os.remove(file_path)
            except Exception:
                pass
            await processing_msg.edit_text(f"⚠️ 此影片已於之前下載過\n📁 檔案位置: {existing_path}")
            return

        db.record_download(
            file_unique_id=file_unique_id,
            file_id=url,
            message_id=0,
            chat_id=0,
            file_name=file_name,
            file_path=file_path,
            original_file_name=file_name,
            file_size=file_size,
            file_type='video',
            mime_type='video/mp4',
            description=description_of(info),
        )

        await processing_msg.edit_text(
            f"✅ 下載完成！\n"
            f"📄 {file_name}\n"
            f"📦 {file_size / (1024 ** 2):.1f} MB\n"
            f"📁 {dest_dir}"
        )


async def _safe_edit(msg, text: str) -> None:
    try:
        await msg.edit_text(text)
    except Exception:
        pass
