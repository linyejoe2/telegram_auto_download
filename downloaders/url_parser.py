"""
downloaders/url_parser.py — URL detection and dispatch to site-specific downloaders.
"""

import re
import logging
from typing import Optional

logger = logging.getLogger(__name__)

# Generic URL detector
_URL_RE = re.compile(r'https?://\S+', re.IGNORECASE)

# YouTube patterns (youtube.com/watch, /shorts, /embed, youtu.be)
_YOUTUBE_RE = re.compile(
    r'https?://(www\.)?(youtube\.com/(watch|shorts|embed|v)/|youtu\.be/)[\w\-]',
    re.IGNORECASE
)

# X / Twitter patterns (x.com or twitter.com .../status/...)
_X_RE = re.compile(
    r'https?://(www\.)?(x\.com|twitter\.com)/[^/\s]+/status/\d+',
    re.IGNORECASE
)

# X / Twitter profile URL (x.com/<user>, optionally /media /with_replies /tweets)
_X_PROFILE_RE = re.compile(
    r'https?://(www\.)?(x\.com|twitter\.com)/(?P<user>\w{1,15})/?(media|with_replies|tweets)?/?(\?\S*)?$',
    re.IGNORECASE
)
_X_RESERVED = {
    'home', 'i', 'explore', 'search', 'settings', 'notifications', 'messages',
    'compose', 'intent', 'share', 'hashtag', 'login', 'signup', 'tos', 'privacy',
}


def extract_x_username(url: str) -> Optional[str]:
    m = _X_PROFILE_RE.match(url)
    if m and m.group('user').lower() not in _X_RESERVED:
        return m.group('user')
    return None


# Pornhub patterns: any subdomain (www, m, cn, jp, de, rt…, or none), pornhub / pornhubpremium on
# .com / .net / .org (the hosts yt-dlp's extractor accepts); view_video, interstitial or embed.
# (Before v3.11.0 only two-letter subdomains matched, so www.pornhub.com links were refused.)
_PORNHUB_RE = re.compile(
    r'https?://([\w-]+\.)*pornhub(premium)?\.(com|net|org)/'
    r'(view_video\.php\?(\S*&)?viewkey=|interstitial\?(\S*&)?viewkey=|embed/)[\w]+',
    re.IGNORECASE
)

# avple.tv video pages (v3.11.0)
_AVPLE_RE = re.compile(r'https?://(www\.)?avple\.tv/video/\d+', re.IGNORECASE)

# PikPak share links (v3.15.0): mypikpak.com/s/<share id>[/...][?pwd=<提取碼>]
_PIKPAK_RE = re.compile(r'https?://(www\.)?mypikpak\.(com|net)/s/[\w-]+', re.IGNORECASE)

SUPPORTED_TEXT = 'YouTube、X (Twitter)、P站、avple.tv、PikPak 分享'


def extract_url(text: str) -> Optional[str]:
    """Return the first HTTP(S) URL found in text, or None."""
    if not text:
        return None
    m = _URL_RE.search(text)
    return m.group(0).rstrip('.,)') if m else None


def detect_type(url: str) -> Optional[str]:
    """Return a downloader type string, or None if unsupported."""
    if _YOUTUBE_RE.match(url):
        return 'youtube'
    if _X_RE.match(url):
        return 'x'
    if _PORNHUB_RE.match(url):
        return 'pornhub'
    if _AVPLE_RE.match(url):
        return 'avple'
    if _PIKPAK_RE.match(url):
        return 'pikpak'
    if extract_x_username(url):
        return 'x_profile'
    return None


async def handle_url(url: str, url_type: str, user_id: int, processing_msg, folder_navigator) -> bool:
    """
    Start the download flow for a detected URL:
      1. Fetch metadata from the appropriate downloader
      2. Store pending_url on the navigation state
      3. Show the folder-selection keyboard

    Returns True if handled, False otherwise.
    """
    if url_type == 'youtube':
        from .youtube_downloader import YouTubeDownloader
        await YouTubeDownloader().start_flow(url, user_id, processing_msg, folder_navigator)
        return True

    if url_type == 'x':
        from .x_downloader import XDownloader
        await XDownloader().start_flow(url, user_id, processing_msg, folder_navigator)
        return True

    if url_type == 'x_profile':
        from .x_profile_downloader import XProfileDownloader
        await XProfileDownloader().start_flow(extract_x_username(url), user_id, processing_msg)
        return True

    if url_type == 'pornhub':
        from .p_downloader import PDownloader
        await PDownloader().start_flow(url, user_id, processing_msg, folder_navigator)
        return True

    if url_type == 'avple':
        from .avple_downloader import AvpleDownloader
        await AvpleDownloader().start_flow(url, user_id, processing_msg, folder_navigator)
        return True

    if url_type == 'pikpak':
        from .pikpak_downloader import PikPakDownloader
        await PikPakDownloader().start_flow(url, user_id, processing_msg, folder_navigator)
        return True

    await processing_msg.edit_text(f"❌ 不支援的連結類型，目前支援 {SUPPORTED_TEXT}")
    return False


async def download_confirmed(
    user_id: int,
    url: str,
    url_type: str,
    processing_msg,
    folder_navigator,
    selected_path: Optional[str] = None,
    scan=None,
) -> None:
    """
    Called after the user confirms the destination folder (possibly later, from the
    download queue — so selected_path / scan can be captured up front and passed in).
    Delegates to the appropriate site-specific downloader.
    """
    selected_path = selected_path or folder_navigator.get_selected_path(user_id)

    if url_type == 'youtube':
        from .youtube_downloader import YouTubeDownloader
        await YouTubeDownloader().download(url, selected_path, processing_msg)
    elif url_type == 'x':
        from .x_downloader import XDownloader
        await XDownloader().download(url, selected_path, processing_msg)
    elif url_type == 'x_profile':
        from .x_profile_downloader import XProfileDownloader
        await XProfileDownloader().download(user_id, selected_path, processing_msg, scan=scan)
    elif url_type == 'pornhub':
        from .p_downloader import PDownloader
        await PDownloader().download(url, selected_path, processing_msg)
    elif url_type == 'avple':
        from .avple_downloader import AvpleDownloader
        await AvpleDownloader().download(url, selected_path, processing_msg)
    elif url_type == 'pikpak':
        from .pikpak_downloader import PikPakDownloader
        await PikPakDownloader().download(url, selected_path, processing_msg)
    else:
        await processing_msg.edit_text(f"❌ 不支援的下載類型: {url_type}")
