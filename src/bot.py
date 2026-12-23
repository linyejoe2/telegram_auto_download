import asyncio
import os
import re
import sys
import logging
import time
import queue
from collections import deque
from dataclasses import dataclass
from functools import partial
from typing import Awaitable, Callable
from telethon import TelegramClient
from telethon.errors import FloodWaitError, RPCError
from telethon.tl.types import DocumentAttributeVideo, PeerChannel
from telegram import Update, BotCommand, InputMediaPhoto, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import NetworkError, RetryAfter
from telegram.ext import Application, MessageHandler, CallbackQueryHandler, CommandHandler, filters, ContextTypes

from . import flood_gate
from .monitor import DownloadMonitor
from .downloader import MediaDownloader, describe
from .folder_navigator import FolderNavigator
from . import chat_scanner, download_tags
from .records import DownloadRecords
from .file_viewer import FileViewer, build_preview, build_batch_preview, build_frame_preview, probe_video, fmt_size
from .video_loader import (find_ffmpeg, needs_compression, existing_compressed, compress_video,
                           MAX_UPLOAD_BYTES, TARGET_HEIGHT, TARGET_BITRATE_KBPS)
from config.config import get_startup_scan_count, get_parallel_downloads, LOGS_DIR
from downloaders import url_parser

# 設定日誌
log_queue = queue.Queue()
class QueueHandler(logging.Handler):
    def __init__(self, log_queue):
        super().__init__()
        self.log_queue = log_queue
    
    def emit(self, record):
        self.log_queue.put(self.format(record))
# bot.log goes to <app dir>/logs with the other reports (it used to be src/logs, i.e. _internal/src/logs
# inside the installed app)
os.makedirs(LOGS_DIR, exist_ok=True)
log_file = os.path.join(LOGS_DIR, 'bot.log')

# Configure root logger with GUI-friendly settings
try:
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
        handlers=[
            logging.FileHandler(log_file, encoding='utf-8'),
            QueueHandler(log_queue)
        ],
        force=True  # Force reconfiguration if already configured
    )
except Exception as e:
    # Fallback logging configuration for GUI environments
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
        filename=log_file,
        filemode='a',
        encoding='utf-8'
    )
    # Add queue handler separately
    root_logger = logging.getLogger()
    root_logger.addHandler(QueueHandler(log_queue))
logger = logging.getLogger(__name__)
logging.getLogger('httpx').setLevel(logging.WARNING)
logging.getLogger('telethon.client.updates').setLevel(logging.WARNING)


# t.me/<username>/<id>, t.me/c/<channel id>/<id> (also .../<topic id>/<id>); a query such as ?single
# (added when copying the link of one item of an album) is ignored: the whole post is downloaded
_TME_RE = re.compile(
    r'https?://(?:www\.)?(?:t|telegram)\.me/(?:c/(?P<cid>\d+)|(?P<user>[A-Za-z][A-Za-z0-9_]{3,}))'
    r'/(?:\d+/)?(?P<mid>\d+)(?P<query>\?\S*)?',
    re.IGNORECASE,
)


def parse_tme_link(text: str):
    """{'cid', 'user', 'mid'} for the first t.me message link in `text`, else None."""
    m = _TME_RE.search(text or '')
    if not m:
        return None
    return {'cid': m.group('cid'), 'user': m.group('user'), 'mid': int(m.group('mid'))}


_BACKGROUND = set()   # delayed edits waiting for a Telegram flood wait to end


@dataclass
class FlowItem:
    """One request waiting for its turn to ask the user for a folder, then download.

    `present` shows the folder selector (or the first step towards it). `message` is the
    status message edited while the item waits (None until presented for startup-scan items).
    """
    label: str
    user_id: int
    message: object
    present: Callable[[], Awaitable[None]]
    future: object = None   # resolved by the folder confirmation with a download runner, or None = cancelled
    flood_retries: int = 0  # times this item was put back because Telegram rate-limited the bot (v3.9.1)


TELEGRAM, LINK = 'telegram', 'link'   # DownloadJob.kind
_ASK = object()                       # _ask_tags_then: ask for 主演 / 系列 (else: the given tags)


@dataclass
class DownloadJob:
    """A download whose folder (and 主演 / 系列) is decided, waiting for or using a download slot (v3.12.0).

    Up to PARALLEL_DOWNLOADS jobs run at once; only one TELEGRAM job at a time (Telegram downloads share
    the account's rate limit, one already fetches 5 files at once), LINK jobs fill the other slots.
    """
    label: str
    user_id: int
    message: object                   # status message (None: sent by `run` itself)
    kind: str
    run: Callable[[], Awaitable[None]]
    tags: dict = None                 # 主演 / 系列 set for the files it records
    head: str = ''                    # shown above the 等待下載空位 line
    item: FlowItem = None             # the request it came from (scan / rescan duplicate check)
    jid: int = 0
    task: object = None


class TelegramMediaBot:
    """精簡重構版：合併重複邏輯並抽出共用方法"""

    def __init__(self, api_id, api_hash, phone_number, bot_token):
        self.api_id, self.api_hash = api_id, api_hash
        # media group handling
        self.media_groups = {}
        self.group_timers = {}

        # request queue: one item at a time is asked for its folder (+ 主演 / 系列); once answered its
        # download goes to the download slots below and the next item is asked at once (v3.12.0)
        self._items = deque()
        self._item_event = asyncio.Event()
        self._current_item = None
        self._jobs_waiting = deque()     # DownloadJobs waiting for a free slot
        self._jobs_running = []          # DownloadJobs downloading now
        self._job_seq = 0
        self._tag_prompts = {}           # user id -> {'answer': future, 'recent': [...]}: 主演 / 系列 step
        self.queue_task = None
        self.scan_task = None
        self.rescan_task = None
        self._flood_rescan = None        # rescan scheduled for the end of a Telegram flood wait (v3.9.1)
        self._scan_items = {}          # scan unit key -> its queued FlowItem (no duplicates on /rescan)

        # file viewer (/files): browse / preview / delete downloaded files - owner only
        self.owner_id = None
        self.file_viewer = FileViewer(lambda: self.folder_navigator.base_path)
        self.upload_client = None        # Telethon client logged in as the bot: uploads up to 2 GB (Bot API: 50 MB)
        self._loading = set()            # videos currently being compressed / uploaded

        # /chats: whole-chat downloads (src/chat_scanner.py)
        self._chat_lists = {}            # user id -> {'chats': [...], 'query': str}
        self._chat_scanning = {}         # user id -> {'stop': bool} while a scan runs
        self._chat_run = None            # running download: {'chat_id', 'task', 'stopped'}

        # Telethon client with GUI-friendly settings
        self.client = TelegramClient(
            'bot_session',
            api_id,
            api_hash,
            connection_retries=3,
            retry_delay=1,
            auto_reconnect=True,
            timeout=30,
            # system_version="4.16.30-vxCUSTOM",  # Custom version to avoid issues
            device_model="Desktop",
            # app_version="0.5.1",
            lang_code="en",
            system_lang_code="en"
        )

        # event loop
        self.loop = asyncio.get_event_loop()

        # components
        # Get downloads path from environment or use default; the database and the folder history
        # live inside it (<downloads>/.tad/, v3.2.0)
        from dotenv import load_dotenv
        from config.config import get_downloads_dir
        load_dotenv()
        downloads_path = get_downloads_dir()
        self.downloads_path = downloads_path

        self.monitor = DownloadMonitor(self.loop)
        self.downloader = MediaDownloader(self.client, max_concurrent_downloads=5)
        self.downloader.set_monitor(self.monitor)
        self.folder_navigator = FolderNavigator(base_path=downloads_path)

        self.phone_number = phone_number
        self.bot_token = bot_token

        # Bot Application (python-telegram-bot)
        # FloodGate: after "Flood control exceeded" nothing is posted to that chat until the wait is over
        self.app = Application.builder().token(bot_token).rate_limiter(flood_gate.FloodGate()).build()
        self.app.add_handler(CommandHandler('files', self.handle_files_command))
        self.app.add_handler(CommandHandler('rescan', self.handle_rescan_command))
        self.app.add_handler(CommandHandler('chats', self.handle_chats_command))
        self.app.add_handler(CallbackQueryHandler(self.handle_callback_query))
        self.app.add_handler(MessageHandler(filters.ALL, self.handle_message))
        self.app.add_error_handler(self._on_handler_error)

    # ---------------------- startup ----------------------
    async def start_client(self, gui_root=None):
        try:
            # Check if client is already connected
            if self.client.is_connected():
                logger.info('Telegram Client 已經連接')
                return
            
            # Check if session file exists
            session_file = 'bot_session.session'
            session_exists = os.path.exists(session_file)
            
            if session_exists:
                logger.info('發現現有會話文件，嘗試自動登入...')
                try:
                    # Import auth helper to get proper handlers
                    from .auth_helper import get_auth_helper
                    auth_helper = get_auth_helper(gui_root)
                    
                    # Try to start with existing session but with proper handlers for fallback
                    await self.client.start(
                        phone=self.phone_number,
                        code_callback=auth_helper.phone_code_callback,
                        password=auth_helper.password_callback
                    )
                    logger.info('Telegram Client 已啟動（使用現有會話）')
                    return
                except EOFError as e:
                    logger.warning(f'會話需要額外驗證但GUI不可用: {e}')
                    logger.warning('將刪除會話文件並重新認證')
                    # Remove session file that needs interactive input
                    try:
                        os.remove(session_file)
                        logger.info('已刪除需要互動認證的會話文件')
                    except Exception:
                        pass
                except Exception as e:
                    logger.warning(f'使用現有會話失敗，將重新認證: {e}')
                    # Remove invalid session file
                    try:
                        os.remove(session_file)
                        logger.info('已刪除無效的會話文件')
                    except Exception:
                        pass
            
            # Need authentication - import auth helper
            logger.info('需要進行認證...')
            from .auth_helper import authenticate_client, get_auth_helper
            
            # Get appropriate auth helper for environment
            auth_helper = get_auth_helper(gui_root)
            
            # Handle authentication based on environment
            if hasattr(sys, 'frozen'):  # Running in PyInstaller GUI
                logger.info('GUI模式：使用圖形界面進行認證')
                success = await authenticate_client(self.client, self.phone_number, auth_helper)
                if not success:
                    raise Exception("GUI authentication failed")
            else:
                # Development mode - try GUI first, fallback to console
                try:
                    success = await authenticate_client(self.client, self.phone_number, auth_helper)
                    if not success:
                        raise Exception("Authentication failed")
                except Exception as e:
                    logger.warning(f"GUI authentication failed, trying direct method: {e}")
                    await self.client.start(phone=self.phone_number)
            
            logger.info('Telegram Client 已啟動（新認證）')
            
        except EOFError as e:
            logger.error(f'認證失敗 - 輸入錯誤: {e}')
            logger.error('這通常表示需要重新認證或在控制台模式下首次設定')
            raise Exception("Authentication requires interactive input. Please run in console mode first or check session file.")
        except Exception as e:
            logger.error(f'Telegram Client 啟動失敗: {e}')
            # Check if it's an authentication issue
            if "phone" in str(e).lower() or "auth" in str(e).lower() or "eof" in str(e).lower():
                logger.error('認證問題：請檢查手機號碼和API憑證，或刪除 bot_session.session 文件重新認證')
            raise

    # ---------------------- helpers ----------------------
    async def get_message_and_replies(self, chat_id, message_id):
        """獲取原始訊息與回覆，統一錯誤處理
        Returns (original_message or None, list_of_replies)
        """
        try:
            chat = await self.client.get_entity(chat_id)
        except Exception as e:
            logger.error(f'無法獲取聊天實體 {chat_id}: {e}')
            return None, []

        try:
            original = await self.client.get_messages(chat, ids=message_id)
            if not original:
                logger.warning(f'未找到訊息 ID {message_id} in {chat_id}')
                return None, []
        except Exception as e:
            logger.error(f'無法獲取訊息 {message_id}: {e}')
            return None, []

        return original, await self._replies(chat, message_id)

    async def _replies(self, chat, message_id) -> list:
        """Replies to a message (a channel post's comments); [] when it has none or they can't be read."""
        replies = []
        try:
            async for r in self.client.iter_messages(chat, reply_to=message_id):
                replies.append(r)
        except Exception as e:
            logger.warning(f'獲取回覆失敗，但繼續處理: {e}')
        return replies

    async def _collect_media_from_original(self, chat_id, original_message, expected_size: int = None, search_range: int = 50):
        """
        精準收集與 original_message 屬於同一 media group 的 messages（優先使用 grouped_id）。
        - 只在 original_message 附近範圍內搜尋 (default search_range=50) 以提高準確度與效能。
        - 如果提供 expected_size，會優先回傳長度等於 expected_size 的組（若有）。
        Returns: list of messages (sorted by id asc). 若沒有 media，回傳 []。
        """
        try:
            # 如果 original 沒有 media，直接返回空
            if not getattr(original_message, "media", None):
                return []

            # 優先使用 grouped_id（最準確）
            gid = getattr(original_message, "grouped_id", None)

            # 定義搜尋區間（保守、靠近原訊息）
            base = original_message.id
            min_id = max(1, base - search_range)
            max_id = base + search_range

            found = []

            # 若有 grouped_id，直接在附近搜尋並過濾相同 grouped_id
            if gid:
                async for m in self.client.iter_messages(chat_id, min_id=min_id, max_id=max_id):
                    if getattr(m, "grouped_id", None) == gid and getattr(m, "media", None):
                        found.append(m)

                # 排序（由小到大，保證順序）
                if found:
                    found.sort(key=lambda x: x.id)
                    # 如果有 expected_size 且完全匹配則直接回傳
                    if expected_size is not None and len(found) == expected_size:
                        logger.info(f"找到完全匹配的 media group grouped_id={gid}, size={len(found)}")
                        return found
                    # 否則回傳目前找到的（應該就是正確的組）
                    logger.info(f"於附近找到 grouped_id={gid} 的 {len(found)} 則消息")
                    return found

                # 如果在附近沒找到（理論上很少遇到），做小範圍擴展搜尋（limit）
                async for m in self.client.iter_messages(chat_id, limit=200):
                    if getattr(m, "grouped_id", None) == gid and getattr(m, "media", None):
                        found.append(m)
                if found:
                    found.sort(key=lambda x: x.id)
                    logger.info(f"附近未找到，擴展搜尋後找到 grouped_id={gid} 的 {len(found)} 則消息")
                    return found

            # 若 original 沒有 grouped_id 或上述策略未找到任何結果：
            # 在附近收集所有有 grouped_id 的消息，分組後選擇最可能的一組
            candidates = {}
            async for m in self.client.iter_messages(chat_id, min_id=min_id, max_id=max_id):
                mgid = getattr(m, "grouped_id", None)
                if mgid and getattr(m, "media", None):
                    candidates.setdefault(mgid, []).append(m)

            if candidates:
                # 對每組排序
                for mgid, lst in candidates.items():
                    lst.sort(key=lambda x: x.id)

                # 若有 expected_size，優先選剛好相等的組
                if expected_size is not None:
                    for mgid, lst in candidates.items():
                        if len(lst) == expected_size:
                            logger.info(f"在附近找到與期望大小相符的 grouped_id={mgid}, size={len(lst)}")
                            return lst
                    # 否則挑選與期望差距最小的組
                    best_mgid, best_lst = min(candidates.items(), key=lambda kv: abs(len(kv[1]) - expected_size))
                    logger.info(f"選擇最接近期望大小的 grouped_id={best_mgid}, size={len(best_lst)}")
                    return best_lst

                # 沒有 expected_size 時，回傳最大組（最可能為完整 media group）
                largest_mgid, largest_lst = max(candidates.items(), key=lambda kv: len(kv[1]))
                logger.info(f"回傳附近最大的媒體組 grouped_id={largest_mgid}, size={len(largest_lst)}")
                return largest_lst

            # 最後 fallback：若 original 本身有 media，就回傳它
            logger.info("未找到任何 grouped_id 組合，fallback 回傳 original_message（若有 media）")
            return [original_message] if getattr(original_message, "media", None) else []

        except Exception as e:
            logger.warning(f"_collect_media_from_original 發生例外: {e}")
            # fallback 保守處理
            return [original_message] if getattr(original_message, "media", None) else []

    def _count_media_types(self, messages):
        counts = {'video': 0, 'photo': 0, 'document': 0}
        for m in messages:
            if getattr(m, 'video', None):
                counts['video'] += 1
            elif getattr(m, 'photo', None):
                counts['photo'] += 1
            elif getattr(m, 'document', None):
                counts['document'] += 1
        return counts

    async def _prepare_folder_selection(self, user_id, messages_to_download, processing_msg):
        """觸發 FolderNavigator 並編輯 processing_msg 顯示 Inline Keyboard"""
        counts = self._count_media_types(messages_to_download)
        nav_text, markup = self.folder_navigator.start_folder_selection(
            user_id, messages_to_download, {'video': 0, 'photo': 0, 'document': 0}
        )

        info_text = (
            f"📊 找到 {len(messages_to_download)} 個媒體文件\n"
            f"影片: {counts['video']} 個, 照片: {counts['photo']} 個, 檔案: {counts['document']} 個\n\n"
            f"{nav_text}"
        )

        await processing_msg.edit_text(info_text, reply_markup=markup)

    # ---------------------- callback query handling ----------------------
    async def handle_callback_query(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        query = update.callback_query
        user_id = query.from_user.id
        data = query.data or ""

        await query.answer()

        if data.startswith("fv_"):
            await self._handle_file_viewer_callback(user_id, query)
            return

        if data.startswith("ch_"):
            await self._handle_chats_callback(user_id, query)
            return

        if data.startswith("dl_x:"):        # cancel a download still waiting for a slot (v3.12.0)
            await self._cancel_waiting_job(user_id, data[5:], query.message)
            return

        if data.startswith("pk_stop:"):     # stop a PikPak download waiting for the allowance / a login (v3.18.1)
            from downloaders.pikpak_downloader import stop_waiting
            if not stop_waiting(data[8:]):  # already finished: just drop the stale button
                try:
                    await query.message.edit_reply_markup(reply_markup=None)
                except Exception:
                    pass
            return

        if data in ("xp_media", "xp_both", "xp_shot"):
            from downloaders.x_profile_downloader import XProfileDownloader
            await XProfileDownloader().on_mode_chosen(
                data, user_id, query.message, self.folder_navigator
            )
            return

        if not data.startswith("fn_"):
            return

        if data == "fn_cancel":
            await self._cancel_current(user_id, query.message)
            return

        if data in ("fn_tskip", "fn_tsite") or data.startswith("fn_tag:"):     # 主演 / 系列 step (after the folder)
            await self._handle_tag_callback(user_id, query)
            return

        if not self.folder_navigator.is_awaiting_folder_selection(user_id):
            await query.answer("此操作已過期，請重新發送媒體文件", show_alert=True)
            return

        try:
            if data == "fn_up":
                text, markup = self.folder_navigator.navigate_up(user_id)
                await query.message.edit_text(text, reply_markup=markup)

            elif data == "fn_ok":
                await self._confirm_selection(user_id, query.message)

            elif data == "fn_last":         # ♻️ 套用上一個: last folder + 主演 / 系列 (v3.12.0)
                last = self.folder_navigator.get_last_settings(user_id)
                if last and self.folder_navigator.select_path(user_id, last['folder']):
                    await self._confirm_selection(user_id, query.message, preset_tags=last['tags'])
                else:
                    text, markup = self.folder_navigator._generate_folder_ui(
                        self.folder_navigator.get_user_state(user_id))
                    await query.message.edit_text(text, reply_markup=markup)

            elif data.startswith("fn_cd:"):
                index = int(data[6:])
                text, markup = self.folder_navigator.navigate_into(user_id, index)
                await query.message.edit_text(text, reply_markup=markup)

            elif data.startswith("fn_prev:"):
                index = int(data[8:])
                text, markup = self.folder_navigator.navigate_to_history(user_id, index)
                await query.message.edit_text(text, reply_markup=markup)

            elif data == "fn_cr":
                state = self.folder_navigator.get_user_state(user_id)
                state.nav_message = query.message
                self.folder_navigator.set_awaiting_folder_name(user_id, True)
                await query.message.edit_text(
                    "📝 請輸入新資料夾名稱：\n直接發送一則文字訊息即可",
                    reply_markup=None
                )

        except Exception as e:
            logger.error(f"處理資料夾按鈕回調時出錯: {e}")

    # ---------------------- message handling ----------------------
    async def handle_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        msg = update.message
        user_id = msg.from_user.id

        # Handle new folder name input
        if self.folder_navigator.is_awaiting_folder_name(user_id) and msg.text:
            folder_name = msg.text.strip()
            state = self.folder_navigator.get_user_state(user_id)
            text, markup = self.folder_navigator.create_folder_and_navigate(user_id, folder_name)
            try:
                await msg.delete()
            except Exception:
                pass
            nav_msg = state.nav_message
            if nav_msg:
                await nav_msg.edit_text(text, reply_markup=markup)
            else:
                await msg.reply_text(text, reply_markup=markup)
            return

        # 主演 / 系列 typed for the download waiting after its folder was confirmed
        # (a link or a forwarded post is a new request, not an answer)
        if (user_id in self._tag_prompts and msg.text and not msg.forward_origin
                and not parse_tme_link(msg.text) and not url_parser.extract_url(msg.text)):
            tags = download_tags.parse(msg.text)
            if self._answer_tags(user_id, tags):
                try:
                    await msg.delete()
                except Exception:
                    pass
                return

        # t.me message link: read through the logged-in Telethon account (works for "restrict saving content" chats)
        link = parse_tme_link(msg.text) if msg.text else None
        if link:
            if not self._is_owner(user_id):
                await msg.reply_text("⛔ 只有 Bot 擁有者可以使用 t.me 連結下載")
            else:
                await self._handle_tme_link(msg, user_id, link)
            return

        # Detect URL (e.g. YouTube link)
        if msg.text:
            detected_url = url_parser.extract_url(msg.text)
            if detected_url:
                url_type = url_parser.detect_type(detected_url)
                if url_type:
                    processing_msg = await msg.reply_text("🔍 正在解析連結...")
                    await self.submit_flow(
                        user_id, detected_url, processing_msg,
                        partial(url_parser.handle_url, detected_url, url_type, user_id,
                                processing_msg, self.folder_navigator),
                    )
                else:
                    await msg.reply_text(f"❌ 不支援的連結類型，目前支援 {url_parser.SUPPORTED_TEXT} 網址")
                return

        # require forwarded message
        if not msg.forward_origin:
            await msg.reply_text(
                '請轉發一則訊息給我，我會備份該訊息及其所有回覆中的媒體文件到伺服器！\n\n'
                '支援的媒體類型：照片、影片、GIF、音訊等\n\n'
                f'也可以直接發送 {url_parser.SUPPORTED_TEXT} 網址進行下載'
            )
            return
        
        logger.info(f'收到新請求')

        # media group aggregator
        if msg.media_group_id:
            await self._handle_media_group(update, context)
        else:
            await self._handle_forwarded_single(update, context)

    async def _handle_media_group(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        msg = update.message
        mgid = msg.media_group_id
        self.media_groups.setdefault(mgid, []).append(msg)
        logger.info(f'收集媒體組 {mgid}: 現在 {len(self.media_groups[mgid])} 則')

        # reset timer
        if mgid in self.group_timers:
            self.group_timers[mgid].cancel()
        self.group_timers[mgid] = asyncio.create_task(self._process_media_group_delayed(mgid, 2.0))

    async def _process_media_group_delayed(self, media_group_id: str, delay: float):
        await asyncio.sleep(delay)
        if media_group_id not in self.media_groups:
            return
        msgs = self.media_groups.pop(media_group_id)
        logger.info(f'開始處理媒體組 {media_group_id}，包含 {len(msgs)} 個消息')

        primary = msgs[0]
        try:
            processing_msg = await primary.reply_text(f'🔄 正在分析媒體組 ({len(msgs)} 個文件)，請稍候...')
        except RetryAfter:
            self._rescan_after_flood()      # runs in a task, not a handler: the error handler won't see it
            return

        # extract forward info
        from telegram import MessageOriginChannel, MessageOriginChat
        try:
            if isinstance(primary.forward_origin, MessageOriginChannel):
                chat_id = primary.forward_origin.chat.id
                original_message_id = primary.forward_origin.message_id
                chat_name = primary.forward_origin.chat.title or primary.forward_origin.chat.username
            elif isinstance(primary.forward_origin, MessageOriginChat):
                chat_id = primary.forward_origin.sender_chat.id
                original_message_id = primary.forward_origin.message_id
                chat_name = primary.forward_origin.sender_chat.title or primary.forward_origin.sender_chat.username
            else:
                await processing_msg.edit_text('❌ 暫不支援來自私人聊天或隱藏用戶的轉發訊息')
                return

            await processing_msg.edit_text(f'📡 正在獲取來自 {chat_name} 的媒體組訊息...')
            original_message, replies = await self.get_message_and_replies(chat_id, original_message_id)
            if not original_message:
                await processing_msg.edit_text('❌ 無法獲取原訊息，請確認 Bot 權限或訊息是否存在')
                return

            # collect all messages to download: prefer collecting media group from origin
            messages_to_download = await self._collect_media_from_original(chat_id, original_message)
            # also include replies with media
            for r in replies:
                if getattr(r, 'media', None):
                    messages_to_download.append(r)
            describe(messages_to_download, root=original_message)   # message text -> file description

            if not messages_to_download:
                await processing_msg.edit_text('ℹ️ 該媒體組及相關回覆中沒有找到任何媒體文件')
                return

            user_id = primary.from_user.id
            await self.submit_flow(
                user_id, f"媒體組（{len(messages_to_download)} 個媒體）", processing_msg,
                partial(self._prepare_folder_selection, user_id, messages_to_download, processing_msg),
            )

        except RetryAfter:
            self._rescan_after_flood()
        except Exception as e:
            logger.error(f'處理媒體組錯誤: {e}')
            await self._safe_edit(processing_msg, f'❌ 處理媒體組時出錯: {e}')

    async def _handle_tme_link(self, msg, user_id: int, link: dict):
        """Download the media behind a t.me link with the user account's session (the owner's own login)."""
        processing_msg = await msg.reply_text('📡 正在透過登入帳號讀取連結訊息...')
        try:
            peer = PeerChannel(int(link['cid'])) if link['cid'] else link['user']
            original, replies = await self.get_message_and_replies(peer, link['mid'])
            if not original:
                await processing_msg.edit_text('❌ 讀取不到這則訊息：請確認登入的帳號可以看到它（需已加入該頻道/群組）')
                return

            # the whole post: every photo / video of its album, even for a link copied from one item of
            # the album (Telegram adds ?single to those, which used to download only that item). A post
            # that isn't an album is only itself (the nearby-album guess is for forwarded albums).
            single = [original] if getattr(original, 'media', None) else []
            if getattr(original, 'grouped_id', None):
                messages = await self._collect_media_from_original(peer, original) or single
            else:
                messages = single
            # replies / comments, also those under the album's other items
            for m in messages:
                if m.id != original.id:
                    replies += await self._replies(peer, m.id)
            album = len(messages)
            seen = {(m.chat_id, m.id) for m in messages}     # comments live in another chat (ids may repeat)
            for r in replies:
                if getattr(r, 'media', None) and (r.chat_id, r.id) not in seen:
                    seen.add((r.chat_id, r.id))
                    messages.append(r)
            logger.info(f"t.me 連結 {link['mid']}：貼文 {album} 個媒體、回覆 {len(messages) - album} 個")
            describe(messages, root=original)

            if not messages:
                await processing_msg.edit_text('ℹ️ 這則訊息沒有可下載的媒體文件')
                return

            await self.submit_flow(
                user_id, f"{len(messages)} 個媒體", processing_msg,
                partial(self._prepare_folder_selection, user_id, messages, processing_msg),
            )
        except Exception as e:
            logger.error(f'處理 t.me 連結時出錯: {e}')
            await processing_msg.edit_text(f'❌ 處理時出錯: {e}')

    async def _handle_forwarded_single(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        message = update.message
        processing_msg = await message.reply_text('🔄 正在備份中，請稍候...')

        from telegram import MessageOriginChannel, MessageOriginChat
        try:
            if isinstance(message.forward_origin, MessageOriginChannel):
                chat_id = message.forward_origin.chat.id
                original_message_id = message.forward_origin.message_id
                chat_name = message.forward_origin.chat.title or message.forward_origin.chat.username
            elif isinstance(message.forward_origin, MessageOriginChat):
                chat_id = message.forward_origin.sender_chat.id
                original_message_id = message.forward_origin.message_id
                chat_name = message.forward_origin.sender_chat.title or message.forward_origin.sender_chat.username
            else:
                await processing_msg.edit_text('❌ 暫不支援來自私人聊天或隱藏用戶的轉發訊息')
                return

            await processing_msg.edit_text(f'📡 正在獲取來自 {chat_name} 的訊息...')
            original_message, replies = await self.get_message_and_replies(chat_id, original_message_id)
            if not original_message:
                await processing_msg.edit_text('❌ 無法獲取原訊息，請確認 Bot 權限或訊息是否存在')
                return

            messages_to_download = []
            if getattr(original_message, 'media', None):
                messages_to_download.append(original_message)
            for r in replies:
                if getattr(r, 'media', None):
                    messages_to_download.append(r)
            describe(messages_to_download, root=original_message)

            if not messages_to_download:
                await processing_msg.edit_text('ℹ️ 該訊息及其回覆中沒有找到任何媒體文件')
                return

            user_id = message.from_user.id
            await self.submit_flow(
                user_id, f"{len(messages_to_download)} 個媒體", processing_msg,
                partial(self._prepare_folder_selection, user_id, messages_to_download, processing_msg),
            )

        except Exception as e:
            logger.error(f'處理訊息時出錯: {e}')
            await processing_msg.edit_text(f'❌ 處理時出錯: {e}')

    # ---------------------- download flow ----------------------
    async def _start_download_with_selected_folder(self, selected_folder: str, processing_msg, messages_to_download: list):
        try:
            os.makedirs(selected_folder, exist_ok=True)
            original_message_id = messages_to_download[0].id if messages_to_download else 0
            chat_name = 'Telegram'
            await self._download_and_monitor(processing_msg, messages_to_download, selected_folder, original_message_id, chat_name)
        except Exception as e:
            logger.error(f'開始下載時出錯: {e}')
            await self._safe_edit(processing_msg, f'❌ 開始下載時出錯: {e}')

    async def _download_and_monitor(self, processing_msg, messages_to_download, download_dir, original_message_id, chat_name):
        # init stats
        self.monitor.update_stats({
            'total_files': 0,
            'completed_files': 0,
            'failed_files': 0,
            'total_size': 0,
            'downloaded_size': 0,
            'start_time': time.time()
        })

        self.monitor.start_monitoring_thread(download_dir, processing_msg)

        try:
            # status edits never stop the download (e.g. when Telegram rate-limits the bot)
            await self._safe_edit(processing_msg, '📊 正在分析媒體文件...')
            total_size = 0
            for m in messages_to_download:
                if getattr(m, 'media', None):
                    total_size += self.downloader.get_media_size(m)

            total_size_mb = total_size / (1024**2)
            await self._safe_edit(processing_msg, f'🚀 開始下載 {len(messages_to_download)} 個媒體文件，總大小: {total_size_mb:.1f}MB...')

            # 設定訊息回調函數，讓下載器可以發送新訊息
            async def send_message_to_user(text):
                try:
                    await processing_msg.reply_text(text)
                except Exception as e:
                    logger.warning(f"發送訊息失敗: {e}")
            
            self.downloader.set_message_callback(send_message_to_user)
            all_files = await self.downloader.download_multiple_messages_concurrent(messages_to_download, download_dir)

        finally:
            self.monitor.stop_monitoring()

        stats = self.monitor.get_stats()
        elapsed = time.time() - stats['start_time']
        avg_speed = (stats['downloaded_size'] / (1024**2)) / max(elapsed, 1)
        disk = self.monitor.get_disk_usage(download_dir)

        result = (
            f"✅ 下載完成！\n原訊息 ID: {original_message_id}\n來源: {chat_name}\n"
            f"成功下載: {stats['completed_files']} 個媒體文件\n"
        )
        if stats['failed_files'] > 0:
            result += f"失敗: {stats['failed_files']} 個文件\n"

        if stats['total_size'] > 0:
            completion_rate = (stats['downloaded_size'] / stats['total_size']) * 100
            result += f"下載大小: {stats['downloaded_size']/(1024**2):.1f}MB / {stats['total_size']/(1024**2):.1f}MB ({completion_rate:.1f}%)\n"
        else:
            result += f"下載大小: {stats['downloaded_size']/(1024**2):.1f}MB\n"

        result += f"平均速度: {avg_speed:.1f}MB/s\n耗時: {elapsed:.1f}秒\n剩餘空間: {disk['free_gb']:.1f}GB\n儲存位置: {download_dir}"
        tags = download_tags.describe(download_tags.current())
        if tags:
            result += f"\n{tags}"

        await self._edit_when_allowed(processing_msg, result)
        logger.info(f"下載完成 - 成功: {stats['completed_files']}, 失敗: {stats['failed_files']}, 大小: {stats['downloaded_size']/(1024**2):.1f}MB, 速度: {avg_speed:.1f}MB/s")

    # ---------------------- file viewer (/files) ----------------------
    def _is_owner(self, user_id: int) -> bool:
        """Only the account the Telethon session is logged in as may browse or delete files."""
        return self.owner_id is not None and user_id == self.owner_id

    async def handle_files_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not self._is_owner(update.effective_user.id):
            await update.message.reply_text("⛔ 只有 Bot 擁有者可以瀏覽檔案")
            return
        result = self.file_viewer.start(update.effective_user.id, " ".join(context.args or []))
        await update.message.reply_text(result.text, reply_markup=result.markup)

    async def _handle_file_viewer_callback(self, user_id: int, query):
        if not self._is_owner(user_id):
            await query.message.reply_text("⛔ 只有 Bot 擁有者可以瀏覽檔案")
            return
        try:
            result = self.file_viewer.handle_callback(user_id, query.data)
            if result.text is not None:
                await self._safe_edit_markup(query.message, result.text, result.markup)
            if result.preview_path:
                asyncio.create_task(self._send_preview(query.message, result.preview_path))
            if result.batch:
                asyncio.create_task(self._send_preview_batch(query.message, result.batch))
            if result.load_path:
                asyncio.create_task(self._load_video(query.message, result.load_path))
        except Exception as e:
            logger.error(f"檔案瀏覽處理失敗: {e}")

    @staticmethod
    async def _safe_edit_markup(message, text: str, markup):
        try:
            await message.edit_text(text, reply_markup=markup)
        except Exception as e:
            if "not modified" not in str(e).lower():
                logger.warning(f"更新檔案瀏覽訊息失敗: {e}")

    async def _start_upload_client(self):
        """Second Telethon connection as the bot itself, so videos arrive as bot messages without the Bot API size limit."""
        try:
            client = TelegramClient('bot_upload_session', self.api_id, self.api_hash,
                                    connection_retries=3, retry_delay=1, auto_reconnect=True, timeout=30)
            await client.start(bot_token=self.bot_token)
            self.upload_client = client
            logger.info('影片上傳連線（Telethon Bot）已就緒')
        except Exception as e:
            logger.warning(f'影片上傳連線啟動失敗，「載入影片」將無法使用: {e}')

    async def _load_video(self, message, path: str):
        """Send a downloaded video to the chat through Telethon; big / high bitrate videos are compressed first."""
        key = os.path.normcase(path)
        if key in self._loading:
            await message.reply_text("⏳ 這個影片正在處理中")
            return
        self._loading.add(key)
        status = await message.reply_text("📤 準備載入影片...")
        try:
            await self._do_load_video(message, status, path)
        except Exception as e:
            logger.error(f"載入影片失敗 {path}: {e}")
            await self._safe_edit(status, f"❌ 載入影片失敗: {e}")
        finally:
            self._loading.discard(key)

    async def _do_load_video(self, message, status, path: str):
        client = self.upload_client
        if client is None or not client.is_connected():
            raise RuntimeError("上傳連線尚未就緒（請重新啟動 Bot）")
        loop = asyncio.get_running_loop()
        name = os.path.basename(path)

        info = await loop.run_in_executor(None, probe_video, path)
        duration = info[0] if info else 0
        upload_path, note = path, ""
        if await loop.run_in_executor(None, needs_compression, path, duration):
            ready = existing_compressed(path)
            if ready:
                upload_path, note = ready, f"🗜 {TARGET_HEIGHT}p H.265（使用已壓縮的預覽檔）"
            elif find_ffmpeg() is None:
                if os.path.getsize(path) > MAX_UPLOAD_BYTES:
                    raise RuntimeError("影片超過 0.5GB 且找不到 ffmpeg（請安裝並加入 PATH，或設定 FFMPEG_PATH）")
                note = "⚠️ 找不到 ffmpeg，已傳送原檔"
            else:
                box = {'p': 0.0}
                job = loop.run_in_executor(None, compress_video, path, duration, lambda f: box.__setitem__('p', f))
                while not job.done():
                    await asyncio.wait({job}, timeout=4)
                    await self._safe_edit(
                        status, f"🗜 壓縮中 {box['p'] * 100:.0f}%（H.265 {TARGET_HEIGHT}p {TARGET_BITRATE_KBPS}kbps）\n{name}")
                upload_path, note = await job, f"🗜 {TARGET_HEIGHT}p H.265（已壓縮，預覽檔以隱藏檔保存在原資料夾）"

        size = os.path.getsize(upload_path)
        if size > MAX_UPLOAD_BYTES:
            raise RuntimeError(f"檔案 {fmt_size(size)} 超過 Telegram 2GB 上傳上限")

        up_info = await loop.run_in_executor(None, probe_video, upload_path)
        attributes = [DocumentAttributeVideo(duration=int(up_info[0]), w=up_info[1], h=up_info[2],
                                             supports_streaming=True)] if up_info else None
        thumb = None
        try:
            import io
            thumb = io.BytesIO((await loop.run_in_executor(None, build_frame_preview, upload_path))[0])
            thumb.name = 'thumb.jpg'
        except Exception:
            pass

        peer = await self._resolve_upload_peer(client, message.chat)
        last = [0.0]

        async def on_progress(sent, total):
            now = time.time()
            if sent < total and now - last[0] < 4:
                return
            last[0] = now
            await self._safe_edit(status, f"📤 上傳中 {sent * 100 / total:.0f}%（{fmt_size(sent)} / {fmt_size(total)}）\n{name}")

        caption = name + (f"\n{note}" if note else "")
        await client.send_file(peer, upload_path, caption=caption, supports_streaming=True,
                               attributes=attributes, thumb=thumb, progress_callback=on_progress)
        try:
            await status.delete()
        except Exception:
            pass

    @staticmethod
    async def _resolve_upload_peer(client, chat):
        """The bot's own Telethon session only knows users it received updates from (the button press just was one)."""
        for attempt in range(2):
            try:
                return await client.get_input_entity(chat.id)
            except ValueError:
                if attempt == 0:
                    await asyncio.sleep(1.5)
        if getattr(chat, 'username', None):
            return await client.get_input_entity(chat.username)
        raise RuntimeError("上傳連線還不認識這個聊天室，請再傳一次 /files 後重試")

    async def _send_preview_batch(self, message, batch):
        """Folder preview: one screenshot per video as an album, then a fresh "next page" message
        below it. Earlier albums are kept; only the old control message is removed."""
        if batch.new_message:
            status = await message.reply_text("🎞 正在產生預覽...")
        else:
            status = message
            await self._safe_edit_markup(status, "🎞 正在產生預覽...", None)
        try:
            frames, failed = await asyncio.get_running_loop().run_in_executor(
                None, build_batch_preview, batch.paths, batch.names)
            if len(frames) == 1:
                await message.reply_photo(frames[0][0], caption=frames[0][1])
            elif frames:
                await message.reply_media_group([InputMediaPhoto(d, caption=c) for d, c in frames])
        except Exception as e:
            logger.warning(f"資料夾預覽失敗: {e}")
            await self._safe_edit_markup(status, f"❌ 預覽失敗: {e}", batch.markup)
            return
        text = batch.text + (f"\n⚠️ {failed} 個無法產生預覽" if failed else "")
        await message.reply_text(text, reply_markup=batch.markup)
        try:
            await status.delete()
        except Exception:
            pass

    async def _send_preview(self, message, path: str):
        """Send an image, or 3 screenshots of a video (~15s in, middle, 15s before the end)."""
        status = await message.reply_text("🖼 正在產生預覽...")
        try:
            frames = await asyncio.get_running_loop().run_in_executor(None, build_preview, path)
            name = os.path.basename(path)
            if len(frames) == 1:
                await message.reply_photo(frames[0][0], caption=f"{name}\n{frames[0][1]}")
            else:
                await message.reply_media_group(
                    [InputMediaPhoto(data, caption=f"{name}\n{label}") for data, label in frames]
                )
        except Exception as e:
            logger.warning(f"預覽失敗 {path}: {e}")
            await self._safe_edit(status, f"❌ 預覽失敗: {e}")
            return
        try:
            await status.delete()
        except Exception:
            pass

    # ---------------------- request queue ----------------------
    # Items wait here until it is their turn to ask the user for a folder (+ 主演 / 系列), one prompt at
    # a time. Once answered, the download goes to the download slots (DownloadJob, below) and the next
    # item is asked right away (v3.12.0; before, the next prompt waited for the previous download).
    SELECT_TIMEOUT = 30 * 60  # give up on an unanswered folder prompt so it can't block the queue forever
    FLOOD_RETRIES = 3         # times an item is shown again after Telegram rate-limited the bot

    async def submit_flow(self, user_id: int, label: str, message, present):
        await self.enqueue_flow(FlowItem(label, user_id, message, present))

    def _queue_text(self, item: FlowItem, position: int) -> str:
        ahead = position - 1 + (1 if self._current_item else 0)
        return (
            f"⏳ 排隊中（第 {position} 位，前方還有 {ahead} 個項目）\n"
            f"{item.label}\n前面的項目選好資料夾後，這裡會出現資料夾選擇"
        )

    async def enqueue_flow(self, item: FlowItem):
        busy = self._current_item is not None or bool(self._items)
        self._items.append(item)
        self._item_event.set()
        if busy:
            await self._safe_edit(item.message, self._queue_text(item, len(self._items)))
            logger.info(f"已加入佇列（等待中 {len(self._items)} 個）: {item.label}")

    def _flow_waiting(self, user_id: int) -> bool:
        """True while the user still has to answer a prompt (folder selector, or X-account mode choice)."""
        from downloaders.x_profile_downloader import has_pending_scan
        return self.folder_navigator.is_awaiting_folder_selection(user_id) or has_pending_scan(user_id)

    def _abandon_flow(self, user_id: int):
        from downloaders.x_profile_downloader import pop_pending_scan
        self.folder_navigator.clear_user_state(user_id)
        pop_pending_scan(user_id)

    async def _queue_worker(self):
        """Serve one item at a time: show its folder selector, wait for the answer (folder, then 主演 /
        系列), hand the download to the download slots (_schedule) and go on with the next item."""
        while True:
            while not self._items:
                self._item_event.clear()
                await self._item_event.wait()

            item = self._items.popleft()
            self._current_item = item
            if not flood_gate.blocked_for(item.user_id):
                for position, waiting in enumerate(list(self._items)[:10], start=1):
                    await self._safe_edit(waiting.message, self._queue_text(waiting, position))

            pause = 0.0
            try:
                logger.info(f"輪到佇列項目: {item.label}")
                item.future = asyncio.get_running_loop().create_future()
                await item.present()
                if not self._flow_waiting(item.user_id):
                    continue  # nothing to answer (the user already saw why, e.g. an error)
                runner = await asyncio.wait_for(item.future, self.SELECT_TIMEOUT)
                if runner is not None:
                    await runner()
            except asyncio.TimeoutError:
                self._abandon_flow(item.user_id)
                await self._safe_edit(item.message, "⌛ 等待選擇資料夾逾時，已取消這個項目")
            except asyncio.CancelledError:
                raise
            except RetryAfter as e:
                # Telegram blocked the bot's messages for a while: the user never saw this item's prompt,
                # so put it back at the front and show it again once the wait is over (v3.9.1)
                self._abandon_flow(item.user_id)
                if item.flood_retries < self.FLOOD_RETRIES:
                    item.flood_retries += 1
                    self._items.appendleft(item)
                    pause = max(flood_gate.blocked_for(item.user_id), flood_gate.seconds_of(e), 1.0)
                    logger.warning(f"Telegram 限流，{pause:.0f} 秒後重新顯示佇列項目: {item.label}")
                else:
                    logger.error(f"佇列項目因 Telegram 限流放棄 ({item.label}): {e}")
            except Exception as e:
                logger.error(f"佇列項目失敗 ({item.label}): {e}")
                self._abandon_flow(item.user_id)
                await self._safe_edit(item.message, f"❌ 任務失敗: {e}")
            finally:
                self._current_item = None
                item.future = None
            if pause:
                await asyncio.sleep(pause)

    async def _confirm_selection(self, user_id: int, message, preset_tags=_ASK):
        """Folder confirmed for the current item: hand the worker what it needs to download.
        preset_tags (♻️ 套用上一個): use these 主演 / 系列 instead of asking."""
        item = self._current_item
        if item is None or item.user_id != user_id or item.future is None or item.future.done():
            await message.edit_text("此操作已過期，請重新發送媒體文件")
            return

        nav = self.folder_navigator
        state = nav.get_user_state(user_id)
        pending_url, url_type = state.pending_url, state.url_type
        pending_job = state.pending_job
        site_tags = state.site_tags         # 主演 from the Pornhub / avple page (v3.13.0)

        display_path, _ = nav.confirm_selection(user_id)
        pending = list(nav.get_pending_messages(user_id))
        selected_folder = nav.get_selected_path(user_id)
        scan = None
        if pending_url and url_type == 'x_profile':
            from downloaders.x_profile_downloader import pop_pending_scan
            scan = pop_pending_scan(user_id)
        nav.clear_user_state(user_id)

        kind = LINK
        if pending_job:                 # /chats
            kind = TELEGRAM

            async def runner():
                await pending_job(selected_folder, message)
        elif pending:
            kind = TELEGRAM

            async def runner():
                await self._start_download_with_selected_folder(selected_folder, message, pending)
        elif pending_url and url_type:
            async def runner():
                await url_parser.download_confirmed(
                    user_id, pending_url, url_type, message, nav, selected_path=selected_folder, scan=scan)
        else:
            await message.edit_text("ℹ️ 沒有需要下載的項目")
            item.future.set_result(None)
            return

        item.future.set_result(self._ask_tags_then(item, message, display_path, selected_folder,
                                                   kind, runner, preset_tags, site_tags))

    # ---------------------- 主演 / 系列 before downloading (v3.9.0) ----------------------
    TAG_TIMEOUT = 10 * 60   # no answer: download without 主演 / 系列

    def _ask_tags_then(self, item: FlowItem, message, display_path: str, folder: str, kind: str, runner,
                       preset_tags=_ASK, site_tags=None):
        """Runner for the queue worker: ask for 主演 / 系列 (one message, two lines) or 跳過 (unless
        `preset_tags` is given), then hand the download to the download slots with them set, so every
        file it records gets them (src/download_tags.py). Returns as soon as it is scheduled.
        `site_tags` (主演 listed on the Pornhub / avple page) is offered as 「🎬 使用影片資訊」."""
        user_id = item.user_id

        async def ask_and_schedule():
            if preset_tags is _ASK:
                answer = asyncio.get_running_loop().create_future()
                recent = self.folder_navigator.get_tag_history(user_id)[:3]
                self._tag_prompts[user_id] = {'answer': answer, 'recent': recent, 'site': site_tags}
                try:
                    await message.edit_text(self._tag_prompt_text(display_path, site_tags),
                                            reply_markup=self._tag_prompt_markup(recent, site_tags))
                    tags = await asyncio.wait_for(answer, self.TAG_TIMEOUT)
                except asyncio.TimeoutError:
                    tags = None
                finally:
                    if self._tag_prompts.get(user_id, {}).get('answer') is answer:
                        del self._tag_prompts[user_id]
                if tags is False:       # ❌ 取消
                    return
                if tags:
                    self.folder_navigator.remember_tags(user_id, tags)
            else:
                tags = preset_tags
            self.folder_navigator.remember_last_settings(user_id, folder, tags)
            line = download_tags.describe(tags)
            head = f"📁 已確認存放位置: {display_path}\n" + (f"🎭 {line}\n" if line else "")
            await self._schedule(DownloadJob(item.label, user_id, message, kind, runner,
                                             tags=tags, head=head, item=item))
        return ask_and_schedule

    # ---------------------- download slots (v3.12.0) ----------------------
    def _job_fits(self, job: DownloadJob, running: list, limit: int) -> bool:
        if len(running) >= limit:
            return False
        return job.kind != TELEGRAM or not any(j.kind == TELEGRAM for j in running)

    async def _schedule(self, job: DownloadJob):
        """Start `job` now if a slot is free, else keep it waiting (its message says so, with ❌ 取消)."""
        self._job_seq += 1
        job.jid = self._job_seq
        self._jobs_waiting.append(job)
        started = self._dispatch()
        if job in started:
            return
        logger.info(f"等待下載空位（{len(self._jobs_waiting)} 個等待中）: {job.label}")
        await self._show_waiting(job)

    def _dispatch(self) -> list:
        """Start every waiting job that fits, oldest first (a link job may pass a Telegram job that is
        waiting for the Telegram slot). Returns the jobs started."""
        limit = get_parallel_downloads()
        started = []
        for job in list(self._jobs_waiting):
            if not self._job_fits(job, self._jobs_running, limit):
                continue
            self._jobs_waiting.remove(job)
            self._jobs_running.append(job)
            job.task = asyncio.create_task(self._run_job(job))
            started.append(job)
        return started

    def _waiting_text(self, job: DownloadJob) -> str:
        position = list(self._jobs_waiting).index(job) + 1
        limit = get_parallel_downloads()
        telegram_busy = job.kind == TELEGRAM and any(j.kind == TELEGRAM for j in self._jobs_running)
        why = ("Telegram 下載一次一個，等前一個 Telegram 下載完成" if telegram_busy and len(self._jobs_running) < limit
               else f"目前同時下載 {len(self._jobs_running)}/{limit} 個")
        return f"{job.head}⏳ 等待下載空位（第 {position} 位）\n{why}"

    async def _show_waiting(self, job: DownloadJob):
        if job.message is None or flood_gate.blocked_for(job.user_id):
            return
        markup = InlineKeyboardMarkup([[InlineKeyboardButton("❌ 取消（不下載）", callback_data=f"dl_x:{job.jid}")]])
        await self._safe_edit_markup(job.message, self._waiting_text(job), markup)

    async def _run_job(self, job: DownloadJob):
        # tags set explicitly: a task started from another job's finally would inherit that job's tags
        # (no reset needed: the task runs in its own copy of the context)
        download_tags.use(job.tags)
        try:
            logger.info(f"開始下載（同時 {len(self._jobs_running)} 個）: {job.label}")
            await self._safe_edit(job.message, f"{job.head}🚀 開始下載...")
            await job.run()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error(f"下載失敗 ({job.label}): {e}")
            await self._safe_edit(job.message, f"❌ 任務失敗: {e}")
        finally:
            if job in self._jobs_running:
                self._jobs_running.remove(job)
            if self._jobs_waiting:
                self._dispatch()
                for waiting in list(self._jobs_waiting)[:10]:
                    await self._show_waiting(waiting)

    async def _cancel_waiting_job(self, user_id: int, jid: str, message):
        job = next((j for j in self._jobs_waiting if str(j.jid) == jid and j.user_id == user_id), None)
        if job is None:
            await self._safe_edit(message, "ℹ️ 這個下載已經開始或已結束，無法取消")
            return
        self._jobs_waiting.remove(job)
        logger.info(f"已取消等待中的下載: {job.label}")
        await self._safe_edit(message, f"{job.head}❎ 已取消，不會下載這個項目")
        for waiting in list(self._jobs_waiting)[:10]:
            await self._show_waiting(waiting)

    def _job_items(self) -> list:
        return [j.item for j in (*self._jobs_waiting, *self._jobs_running) if j.item is not None]

    @staticmethod
    def _tag_prompt_text(display_path: str, site_tags=None) -> str:
        site = download_tags.describe(site_tags)
        return (
            f"📁 已確認存放位置: {display_path}\n\n"
            + (f"🎬 影片頁面上的{site}\n按「🎬 使用影片資訊」直接套用，或自己輸入（例如改成中文名）\n\n"
               if site else "")
            + "🎭 要加上主演 / 系列嗎？直接發送一則訊息：\n"
            "第一行：主演（多位用逗號或頓號分隔）\n"
            "第二行：系列（可省略）\n\n"
            "例如：\n王小明、陳小美\n夏日海灘\n\n"
            "只填系列時第一行打「-」；不需要就按「跳過」"
        )

    @staticmethod
    def _tag_prompt_markup(recent: list, site_tags=None) -> InlineKeyboardMarkup:
        keyboard = []
        if download_tags.describe(site_tags):
            label = f"🎬 使用影片資訊：{download_tags.describe(site_tags)}"
            keyboard.append([InlineKeyboardButton(label[:40] + ('…' if len(label) > 40 else ''),
                                                  callback_data="fn_tsite")])
        for i, tags in enumerate(recent):
            label = f"🕐 {download_tags.describe(tags)}"
            keyboard.append([InlineKeyboardButton(label[:40] + ('…' if len(label) > 40 else ''),
                                                  callback_data=f"fn_tag:{i}")])
        keyboard.append([InlineKeyboardButton("⏭ 跳過，直接下載", callback_data="fn_tskip")])
        keyboard.append([InlineKeyboardButton("❌ 取消（不下載）", callback_data="fn_cancel")])
        return InlineKeyboardMarkup(keyboard)

    def _answer_tags(self, user_id: int, tags) -> bool:
        """tags: dict, None = 跳過, False = 取消. False when no prompt is waiting."""
        prompt = self._tag_prompts.pop(user_id, None)
        if not prompt or prompt['answer'].done():
            return False
        prompt['answer'].set_result(tags)
        return True

    async def _handle_tag_callback(self, user_id: int, query):
        data = query.data
        tags = None
        if data == "fn_tsite":              # 🎬 使用影片資訊 (Pornhub / avple page, v3.13.0)
            tags = self._tag_prompts.get(user_id, {}).get('site')
        elif data.startswith("fn_tag:"):
            recent = self._tag_prompts.get(user_id, {}).get('recent') or []
            try:
                tags = recent[int(data[7:])]
            except (ValueError, IndexError):
                tags = None
        if not self._answer_tags(user_id, tags):
            await self._safe_edit(query.message, "此操作已過期，請重新發送媒體文件")

    async def _cancel_current(self, user_id: int, message):
        """User skipped the current item: drop it so the next queued item can proceed."""
        item = self._current_item
        self._abandon_flow(user_id)
        self._answer_tags(user_id, False)       # cancelled at the 主演 / 系列 step
        if item and item.user_id == user_id and item.future and not item.future.done():
            item.future.set_result(None)
        await self._safe_edit(message, "❎ 已取消，不會下載這個項目")

    @staticmethod
    async def _safe_edit(message, text: str):
        if message is None:
            return
        try:
            await message.edit_text(text)
        except Exception:
            pass  # unchanged text, deleted message, rate limit...

    async def _edit_when_allowed(self, message, text: str):
        """Edit now; if Telegram is rate-limiting the bot, edit once the wait is over (in the background),
        so a result message such as 下載完成 isn't lost."""
        try:
            await message.edit_text(text)
        except RetryAfter as e:
            async def later():
                await asyncio.sleep(max(flood_gate.blocked_for(message.chat_id), flood_gate.seconds_of(e), 1.0))
                await self._safe_edit(message, text)
            task = asyncio.create_task(later())
            _BACKGROUND.add(task)               # keep a reference until it has run
            task.add_done_callback(_BACKGROUND.discard)
        except Exception as e:
            if "not modified" not in str(e).lower():
                logger.warning(f"更新訊息失敗: {e}")

    # ---------------------- startup scan ----------------------
    def _is_media_downloaded(self, message) -> bool:
        """True if downloaded before (even if deleted since), or if it has no downloadable photo/document."""
        unique_id = self.downloader._get_file_unique_id(message)
        return unique_id is None or DownloadRecords().is_file_downloaded(str(unique_id))

    async def _find_undownloaded(self, sent_messages):
        """Check the user's own messages to the bot, oldest first.

        Returns one unit per forwarded post/album or link that is not fully downloaded:
        ('media', label, [messages]) or ('url', url, url_type).
        """
        from telethon import utils
        from telethon.tl.types import PeerChannel

        db = DownloadRecords()
        units, claimed, seen_urls, seen_groups = [], set(), set(), set()

        for m in sent_messages:
            try:
                text_url = url_parser.extract_url(getattr(m, 'message', '') or '')
                url_type = url_parser.detect_type(text_url) if text_url else None
                if url_type in ('youtube', 'x', 'avple', 'pikpak'):
                    check = text_url
                    if url_type == 'pikpak':     # records keep <share url>?file=<id>, the link may have more
                        from downloaders.pikpak_downloader import share_id_of, share_url
                        check = share_url(share_id_of(text_url))
                    if text_url not in seen_urls and not db.is_url_downloaded(check):
                        seen_urls.add(text_url)
                        units.append(('url', text_url, url_type))
                    continue

                fwd = m.fwd_from
                if not (fwd and isinstance(fwd.from_id, PeerChannel) and fwd.channel_post):
                    continue
                if m.grouped_id:  # an album is handled once, via its first message (like the live flow)
                    if m.grouped_id in seen_groups:
                        continue
                    seen_groups.add(m.grouped_id)

                chat_id = utils.get_peer_id(fwd.from_id)
                original, replies = await self.get_message_and_replies(chat_id, fwd.channel_post)
                if not original:
                    continue
                candidates = (await self._collect_media_from_original(chat_id, original)
                              if m.grouped_id else ([original] if original.media else []))
                candidates += [r for r in replies if getattr(r, 'media', None)]
                describe(candidates, root=original)
                missing = [c for c in candidates
                           if (c.chat_id, c.id) not in claimed and not self._is_media_downloaded(c)]
                if missing:
                    claimed.update((c.chat_id, c.id) for c in missing)
                    units.append(('media', f"轉發訊息（{len(missing)} 個媒體）", missing))
            except Exception as e:
                logger.warning(f"啟動掃描：略過一則無法檢查的訊息 {getattr(m, 'id', '?')}: {e}")

        return units

    async def _present_scan_unit(self, item: FlowItem, unit):
        """Show this startup-scan item to the user: a fresh message with its own folder selector."""
        item.message = await self.app.bot.send_message(chat_id=item.user_id, text=f"🔎 未下載項目：{item.label}")
        if unit[0] == 'media':
            await self._prepare_folder_selection(item.user_id, unit[2], item.message)
        else:
            await url_parser.handle_url(unit[1], unit[2], item.user_id, item.message, self.folder_navigator)

    @staticmethod
    def _scan_key(unit):
        """Identity of a scan unit, so a repeated scan does not queue what is already waiting."""
        if unit[0] == 'media':
            return ('media', tuple((getattr(m, 'chat_id', None), m.id) for m in unit[2]))
        return ('url', unit[1])

    def _scan_item_active(self, item) -> bool:
        return item is self._current_item or item in self._items or item in self._job_items()

    async def _startup_scan(self):
        """Look at the user's last N messages to the bot; queue every item that isn't downloaded yet."""
        limit = get_startup_scan_count()
        if limit <= 0:
            logger.info('啟動掃描已停用 (STARTUP_SCAN_COUNT=0)')
            return
        await asyncio.sleep(2)  # let polling come up first
        await self._scan_recent(limit)

    async def _scan_recent(self, limit: int, manual: bool = False):
        """Queue undownloaded items among the last `limit` messages the user sent the bot.

        Used at startup and by /rescan (manual=True: always reports back in the chat).
        """
        try:
            bot_user = await self.app.bot.get_me()
            entity = await self.client.get_entity(bot_user.username)
            me = await self.client.get_me()

            sent = []
            async for m in self.client.iter_messages(entity, limit=limit * 10):
                if m.out:  # skip the bot's own progress messages
                    sent.append(m)
                    if len(sent) >= limit:
                        break
            sent.reverse()
            logger.info(f'{"重新" if manual else "啟動"}掃描：檢查最近 {len(sent)} 則已發送給 Bot 的訊息...')

            units = await self._find_undownloaded(sent)
            waiting = {k: i for k, i in self._scan_items.items() if self._scan_item_active(i)}
            self._scan_items = waiting
            # links sent live and still in the queue are not queued a second time either
            queued_links = {i.label for i in [self._current_item, *self._items, *self._job_items()]
                            if i is not None}
            fresh = [u for u in units if self._scan_key(u) not in waiting
                     and not (u[0] == 'url' and u[1] in queued_links)]

            if not fresh:
                logger.info('掃描：沒有新的未下載項目')
                if manual:
                    already = len(units) - len(fresh)
                    extra = f"（另有 {already} 個已在佇列中）" if already else ""
                    await self.app.bot.send_message(
                        chat_id=me.id, text=f"🔎 重新掃描（最近 {len(sent)} 則訊息）：沒有新的未下載項目{extra}")
                return

            title = "重新掃描" if manual else "啟動掃描"
            try:
                await self.app.bot.send_message(
                    chat_id=me.id,
                    text=(f"🔎 {title}（最近 {len(sent)} 則訊息）發現 {len(fresh)} 個項目尚未下載。\n"
                          f"會逐一詢問存放位置；選好後就開始下載（或等待下載空位），並接著詢問下一個。"
                          f"不想下載的可按「❌ 取消」略過，「♻️ 套用上一個」沿用上一個項目的資料夾與主演 / 系列。"),
                )
            except RetryAfter as e:
                # rate-limited: queue the items anyway, the queue shows them once the wait is over
                logger.warning(f"掃描摘要未發送（Telegram 限流 {flood_gate.seconds_of(e):.0f} 秒），項目仍加入佇列")
            for unit in fresh:
                item = FlowItem(unit[1], me.id, None, None)
                item.present = partial(self._present_scan_unit, item, unit)
                self._scan_items[self._scan_key(unit)] = item
                await self.enqueue_flow(item)
            logger.info(f'掃描：{len(fresh)} 個尚未下載的項目已加入佇列')
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error(f'{"重新" if manual else "啟動"}掃描失敗: {e}')
            if manual:
                try:
                    await self.app.bot.send_message(chat_id=self.owner_id, text=f"❌ 重新掃描失敗: {e}")
                except Exception:
                    pass

    async def _on_handler_error(self, update, context: ContextTypes.DEFAULT_TYPE):
        """Error handler of the Bot API handlers. A request that arrived while Telegram was rate-limiting
        the bot got no answer (the reply failed): rescan once the wait is over, so forwarded posts and
        YouTube / X links sent meanwhile are queued then (v3.9.1)."""
        error = context.error
        if isinstance(error, RetryAfter):
            self._rescan_after_flood()
            return
        logger.error(f"處理 Telegram 更新時出錯: {error}", exc_info=error)

    def _rescan_after_flood(self):
        if self._flood_rescan and not self._flood_rescan.done():
            return
        wait = flood_gate.blocked_for() + 2
        logger.warning(f"Telegram 限流中，這段期間收到的訊息會在 {wait:.0f} 秒後重新掃描並加入佇列"
                       f"（t.me 連結請在之後重新傳送）")

        async def later():
            await asyncio.sleep(wait)
            while flood_gate.blocked_for() > 0:      # the wait got longer meanwhile
                await asyncio.sleep(flood_gate.blocked_for() + 2)
            logger.info("Telegram 限流結束，重新掃描限流期間收到的訊息")
            await self._scan_recent(get_startup_scan_count() or 30)
        self._flood_rescan = asyncio.create_task(later())

    async def handle_rescan_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Owner-only /rescan [count]: run the startup scan again on demand."""
        if not self._is_owner(update.effective_user.id):
            await update.message.reply_text("⛔ 只有 Bot 擁有者可以使用 /rescan")
            return
        if self.rescan_task and not self.rescan_task.done():
            await update.message.reply_text("⏳ 正在掃描中，請稍候")
            return
        arg = (context.args or [""])[0]
        limit = int(arg) if arg.isdigit() and int(arg) > 0 else (get_startup_scan_count() or 30)
        await update.message.reply_text(f"🔎 開始掃描最近 {limit} 則訊息...")
        self.rescan_task = asyncio.create_task(self._scan_recent(limit, manual=True))

    # ---------------------- /chats: download a whole group / channel ----------------------
    # Pick a group / channel the account has joined, scan all its photos and videos, skip what was
    # downloaded before (checked before downloading), choose a folder, download. A started download is
    # saved in .tad/chat_jobs.json and resumed (rescanned) after a restart. (src/chat_scanner.py)
    CHAT_BATCH = 50   # messages fetched at a time, right before they are downloaded (fresh file references)

    async def handle_chats_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_id = update.effective_user.id
        if not self._is_owner(user_id):
            await update.message.reply_text("⛔ 只有 Bot 擁有者可以使用 /chats")
            return
        query = ' '.join(context.args or []).strip()
        msg = await update.message.reply_text("📚 正在讀取已加入的群組 / 頻道...")
        try:
            chats = await chat_scanner.list_chats(self.client, query)
        except Exception as e:
            logger.error(f"讀取群組 / 頻道失敗: {e}")
            await self._safe_edit(msg, f"❌ 讀取群組 / 頻道失敗: {e}")
            return
        self._chat_lists[user_id] = {'chats': chats, 'query': query}
        text, markup = chat_scanner.render_chat_list(chats, 0, query)
        await self._safe_edit_markup(msg, text, markup)

    async def _handle_chats_callback(self, user_id: int, query):
        if not self._is_owner(user_id):
            await self._safe_edit(query.message, "⛔ 只有 Bot 擁有者可以使用 /chats")
            return
        data = query.data or ''
        if data.startswith('ch_stop:'):
            await self._stop_chat_download(data[8:], query.message)
            return
        if data == 'ch_scanstop':
            scanning = self._chat_scanning.get(user_id)
            if scanning:
                scanning['stop'] = True
            return
        if data == 'ch_x':
            self._chat_lists.pop(user_id, None)
            await self._safe_edit(query.message, "📚 已關閉群組 / 頻道列表")
            return
        listing = self._chat_lists.get(user_id)
        if not listing:
            await self._safe_edit(query.message, "此列表已過期，請重新輸入 /chats")
            return
        try:
            if data.startswith('ch_pg:'):
                text, markup = chat_scanner.render_chat_list(listing['chats'], int(data[6:]), listing['query'])
                await self._safe_edit_markup(query.message, text, markup)
            elif data.startswith('ch_pick:'):
                index = int(data[8:])
                if 0 <= index < len(listing['chats']):
                    self._chat_lists.pop(user_id, None)
                    chat = listing['chats'][index]
                    # scanning a big channel takes a while: don't block the update handler
                    task = asyncio.create_task(self._scan_chat_and_queue(user_id, chat, query.message))
                    self._chat_scanning.setdefault(user_id, {'stop': False})['task'] = task
        except ValueError:
            pass

    def _chat_stop_markup(self, chat_id) -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup([[InlineKeyboardButton("⏹ 停止下載", callback_data=f"ch_stop:{chat_id}")]])

    async def _scan_chat_and_queue(self, user_id: int, chat: dict, message):
        title = chat['title']
        flag = self._chat_scanning.get(user_id) or {'stop': False}
        if flag.get('running'):
            await self._safe_edit(message, "⏳ 已有一個掃描在進行中，請等它完成後再試")
            return
        flag['running'] = True
        self._chat_scanning[user_id] = flag
        stop_markup = InlineKeyboardMarkup([[InlineKeyboardButton("✖ 停止掃描", callback_data="ch_scanstop")]])
        try:
            await self._safe_edit_markup(message, f"🔎 正在掃描「{title}」的照片與影片...", stop_markup)

            async def progress(s):
                await self._safe_edit_markup(
                    message, f"🔎 正在掃描「{title}」...\n已檢查 {s['total']} 個媒體，其中 {len(s['ids'])} 個尚未下載",
                    stop_markup)

            scan = await chat_scanner.scan_chat(self.client, chat['entity'], self._is_media_downloaded,
                                                self.downloader.get_media_size, progress, lambda: flag['stop'])
        except Exception as e:
            logger.error(f"掃描「{title}」失敗: {e}")
            await self._safe_edit(message, f"❌ 掃描「{title}」失敗: {e}")
            return
        finally:
            self._chat_scanning.pop(user_id, None)

        if scan['stopped']:
            await self._safe_edit(message, f"⏹ 已停止掃描「{title}」")
            return
        if not scan['ids']:
            await self._safe_edit(
                message, f"✅ 「{title}」共 {scan['total']} 個照片 / 影片，全部都已下載過（含已刪除的）")
            return
        logger.info(f"/chats：「{title}」共 {scan['total']} 個媒體，{len(scan['ids'])} 個尚未下載")
        job = {'chat_id': chat['id'], 'title': title, 'user_id': user_id, 'entity': chat['entity'], 'scan': scan}
        await self.submit_flow(user_id, f"「{title}」{len(scan['ids'])} 個媒體", message,
                               partial(self._present_chat_job, user_id, job, message))

    async def _present_chat_job(self, user_id: int, job: dict, message):
        """The chat's turn in the queue: the usual folder selector, then _run_chat_download."""
        nav_text, markup = self.folder_navigator.start_folder_selection(
            user_id, [], {'video': job['scan']['videos'], 'photo': job['scan']['photos'], 'document': 0})
        self.folder_navigator.get_user_state(user_id).pending_job = partial(self._run_chat_download, job)
        await message.edit_text(f"{chat_scanner.scan_summary(job['title'], job['scan'])}\n\n{nav_text}",
                                reply_markup=markup)

    async def _chat_entity(self, chat_id: int):
        try:
            return await self.client.get_entity(chat_id)
        except Exception:
            async for d in self.client.iter_dialogs():
                if d.id == chat_id:
                    return d.entity
        raise ValueError('找不到這個群組 / 頻道（帳號可能已經退出）')

    async def _run_chat_download(self, job: dict, folder: str, status):
        """Download the not-yet-downloaded media of a chat into `folder` (also used to resume after a restart)."""
        base = self.folder_navigator.base_path
        title = job['title']
        rel = os.path.relpath(folder, base)
        job['folder'] = '' if rel == '.' else rel.replace(os.sep, '/')
        job['tags'] = download_tags.current()        # 主演 / 系列: kept for a resume after a restart
        chat_scanner.save_job(base, job)
        run = {'chat_id': str(job['chat_id']), 'stopped': False, 'task': None}
        self._chat_run = run
        prog = None
        try:
            os.makedirs(folder, exist_ok=True)
            entity = job.get('entity') or await self._chat_entity(int(job['chat_id']))
            scan = job.get('scan')
            if scan is None:   # resumed after a restart: scan again, what is already there is skipped
                await self._safe_edit_markup(status, f"🔎 繼續下載「{title}」：重新掃描中...",
                                             self._chat_stop_markup(job['chat_id']))
                scan = await chat_scanner.scan_chat(self.client, entity, self._is_media_downloaded,
                                                    self.downloader.get_media_size,
                                                    should_stop=lambda: run['stopped'])
            prog = {'done': 0, 'failed': 0, 'skipped': 0, 'total': len(scan['ids']), 'start': time.time()}
            if not run['stopped']:
                run['task'] = asyncio.create_task(self._download_chat_ids(entity, scan, folder, status, title, run, prog))
                await run['task']
        except asyncio.CancelledError:
            if not run['stopped']:
                raise          # the bot is stopping: keep the job, it continues at the next start
        except Exception as e:  # e.g. the account left the chat: don't retry this at every start
            logger.error(f"/chats：下載「{title}」失敗: {e}")
            chat_scanner.remove_job(base, job['chat_id'])
            await self._safe_edit(status, f"❌ 下載「{title}」失敗: {e}\n可再用 /chats 重試，已下載的會略過")
            return
        finally:
            self._chat_run = None

        chat_scanner.remove_job(base, job['chat_id'])
        prog = prog or {'done': 0, 'failed': 0, 'skipped': 0, 'total': 0, 'start': time.time()}
        if run['stopped']:
            head = f"⏹ 已停止下載「{title}」"
            tail = "再次 /chats 選同一個群組 / 頻道會從尚未下載的繼續"
        else:
            head = f"✅ 「{title}」下載完成"
            tail = "失敗的項目可再用 /chats 選同一個群組 / 頻道重新下載" if prog['failed'] else ""
        text = f"{head}\n{self._chat_progress_text(title, folder, prog, header=False)}"
        await self._safe_edit(status, f"{text}\n{tail}".strip())
        logger.info(f"/chats：「{title}」{'已停止' if run['stopped'] else '完成'} - 成功 {prog['done']}，"
                    f"失敗 {prog['failed']}，略過 {prog['skipped']}")

    async def _download_chat_ids(self, entity, scan: dict, folder: str, status, title: str, run: dict, prog: dict):
        """Fetch the messages in batches right before downloading them (5 at a time); each one is checked
        again first, so files downloaded meanwhile (or by an earlier, interrupted run) are skipped."""
        ids, captions = scan['ids'], scan['captions']
        workers = self.downloader.max_concurrent_downloads
        pipe = asyncio.Queue(maxsize=self.CHAT_BATCH)
        self.downloader.set_message_callback(None)
        self.monitor.update_stats({'total_files': len(ids), 'completed_files': 0, 'failed_files': 0,
                                   'total_size': scan['size'], 'downloaded_size': 0, 'start_time': time.time()})

        async def producer():
            for i in range(0, len(ids), self.CHAT_BATCH):
                batch = ids[i:i + self.CHAT_BATCH]
                while True:
                    try:
                        msgs = await self.client.get_messages(entity, ids=batch)
                        break
                    except FloodWaitError as e:
                        logger.warning(f"/chats：觸發限流，等待 {e.seconds} 秒")
                        await asyncio.sleep(e.seconds + 1)
                msgs = [m for m in msgs if m is not None and getattr(m, 'media', None)]
                prog['skipped'] += len(batch) - len(msgs)          # deleted from the chat meanwhile
                describe(msgs, captions=captions)
                for m in msgs:
                    if self._is_media_downloaded(m):
                        prog['skipped'] += 1
                        continue
                    await pipe.put(m)
            for _ in range(workers):
                await pipe.put(None)

        async def worker():
            while True:
                m = await pipe.get()
                if m is None:
                    return
                try:
                    files = await self.downloader.download_media_from_message(m, folder)
                except asyncio.CancelledError:
                    named = MediaDownloader.file_name_for(m)
                    if named:                              # don't leave a half-written .part behind
                        try:
                            os.remove(os.path.join(folder, named[0] + '.part'))
                        except OSError:
                            pass
                    raise
                prog['done' if files else 'failed'] += 1

        async def ticker():
            while True:
                await asyncio.sleep(5)
                await self._safe_edit_markup(status, self._chat_progress_text(title, folder, prog),
                                             self._chat_stop_markup(run['chat_id']))

        tick = asyncio.create_task(ticker())
        try:
            await self._safe_edit_markup(status, self._chat_progress_text(title, folder, prog),
                                         self._chat_stop_markup(run['chat_id']))
            await asyncio.gather(producer(), *(worker() for _ in range(workers)))
        finally:
            tick.cancel()

    def _chat_progress_text(self, title: str, folder: str, prog: dict, header: bool = True) -> str:
        size = (self.monitor.get_stats().get('downloaded_size') or 0) / 1024 ** 2
        elapsed = max(time.time() - prog['start'], 1)
        handled = prog['done'] + prog['failed'] + prog['skipped']
        lines = [f"📥 下載「{title}」：{handled}/{prog['total']}"] if header else []
        lines += [f"成功 {prog['done']}・失敗 {prog['failed']}・略過 {prog['skipped']}",
                  f"已下載 {size:.1f} MB・平均 {size / elapsed:.1f} MB/s・耗時 {elapsed / 60:.1f} 分鐘",
                  f"儲存位置: {folder}"]
        return "\n".join(lines)

    async def _stop_chat_download(self, chat_id: str, message):
        run = self._chat_run
        if not run or run['chat_id'] != chat_id:
            await self._safe_edit(message, "ℹ️ 這個下載已經結束")
            return
        run['stopped'] = True
        if run.get('task'):
            run['task'].cancel()

    async def _resume_chat_jobs(self):
        """Queue the chat downloads that were still running when the bot stopped."""
        base = self.folder_navigator.base_path
        for job in chat_scanner.load_jobs(base).values():
            try:
                folder = os.path.normpath(os.path.join(base, job.get('folder') or ''))
                if os.path.commonpath([os.path.abspath(folder), base]) != base:
                    folder = base                        # never write outside the downloads folder
                job = {'chat_id': int(job['chat_id']), 'title': str(job.get('title') or job['chat_id']),
                       'user_id': int(job.get('user_id') or self.owner_id), 'started': job.get('started'),
                       'tags': download_tags.normalize(job.get('tags'))}
            except (KeyError, TypeError, ValueError) as e:
                logger.warning(f"略過無法讀取的頻道下載工作: {e}")
                continue
            # no prompt: straight to the download slots (a Telegram job: one at a time)
            dl = DownloadJob(f"繼續下載「{job['title']}」", job['user_id'], None, TELEGRAM, None, tags=job.get('tags'))
            dl.run = partial(self._run_resumed_chat_job, dl, job, folder)
            await self._schedule(dl)
            logger.info(f"/chats：上次未完成的「{job['title']}」已排入下載")

    async def _run_resumed_chat_job(self, dl: DownloadJob, job: dict, folder: str):
        dl.message = await self.app.bot.send_message(
            chat_id=dl.user_id, text=f"⏯ 繼續上次未完成的下載：「{job['title']}」→ {folder}")
        await self._run_chat_download(job, folder, dl.message)

    # ---------------------- utilities ----------------------
    def notify_owner_threadsafe(self, loop, text: str):
        """Send `text` to the owner from another thread (e.g. the web library's similar-video notice)."""
        if self.owner_id and loop and loop.is_running():
            asyncio.run_coroutine_threadsafe(self.app.bot.send_message(chat_id=self.owner_id, text=text), loop)

    # ---------------------- download again (web library 下載紀錄) ----------------------
    def request_redownload_threadsafe(self, loop, record: dict, replace: str = None):
        """Called from the web library's thread: queue downloading a file again — a deleted one
        (下載紀錄), or a broken one still on disk (`replace`: removed once the source is reachable).
        Returns an error text, or None when it was queued (progress is shown in the owner's chat)."""
        if not (self.owner_id and loop and loop.is_running()):
            return '機器人尚未啟動完成，請稍後再試'
        uid, file_id = str(record.get('file_unique_id') or ''), str(record.get('file_id') or '')
        is_url = file_id.lower().startswith(('http://', 'https://'))
        has_chat = record.get('chat_id') or record.get('candidate_chats')
        if not uid.startswith('xprofile_') and not is_url and not (has_chat and record.get('message_id')):
            return '這筆紀錄沒有來源頻道 / 訊息資訊，無法重新下載'
        if is_url and not uid.startswith('xprofile_') and url_parser.detect_type(file_id) not in ('youtube', 'x', 'pornhub', 'avple', 'pikpak'):
            return '不支援重新下載這種連結'
        asyncio.run_coroutine_threadsafe(self._submit_redownload(record, replace), loop)
        return None

    async def _submit_redownload(self, record: dict, replace: str = None):
        name = record.get('file_name') or record.get('file_unique_id')
        what = '損毀的檔案' if replace else '網頁下載紀錄'
        try:
            status = await self.app.bot.send_message(chat_id=self.owner_id, text=f"🔁 {what}：重新下載「{name}」")
        except Exception as e:
            logger.error(f"重新下載：無法傳送訊息: {e}")
            return
        # no prompt (it goes back to the file's folder): straight to the download slots
        uid, file_id = str(record.get('file_unique_id') or ''), str(record.get('file_id') or '')
        is_link = uid.startswith('xprofile_') or file_id.lower().startswith(('http://', 'https://'))
        await self._schedule(DownloadJob(f"🔁 重新下載「{name}」", self.owner_id, status,
                                         LINK if is_link else TELEGRAM,
                                         partial(self._redownload_now, record, status, replace),
                                         head=f"🔁 {what}：重新下載「{name}」\n"))

    @staticmethod
    def _discard_broken(path: str):
        """Remove a broken file before its replacement is downloaded; its record goes to deleted.json
        (with title / actors / series, restored when the new file is recorded)."""
        if not path or not os.path.exists(path):
            return
        DownloadRecords().forget_file(path)
        os.remove(path)
        logger.info(f"重新下載：已移除損毀的檔案 {path}")

    async def _find_source_message(self, record: dict, status):
        """The Telegram message to download: the recorded one, or (no record) the message with the id
        from the file name in one of the candidate channels whose media would be saved under that name."""
        mid, name = int(record['message_id']), record.get('file_name') or ''
        if record.get('chat_id'):
            chats, check_name = [int(record['chat_id'])], False
        else:
            chats, check_name = record.get('candidate_chats') or [], True
            await self._safe_edit(status, f"🔍 沒有下載紀錄，正在 {len(chats)} 個頻道中尋找訊息 {mid}：{name}")
        for chat in chats:
            try:
                entity = await self.client.get_entity(PeerChannel(int(chat)))
                message = await self.client.get_messages(entity, ids=mid)
            except Exception as e:
                logger.debug(f"重新下載：頻道 {chat} 讀取訊息 {mid} 失敗: {e}")
                continue
            if not message or not getattr(message, 'media', None):
                continue
            named = self.downloader.file_name_for(message)
            if not check_name or (named and named[0] == name):
                return message
        return None

    async def _redownload_now(self, record: dict, status, replace: str = None):
        """Runs as a DownloadJob (when a download slot is free) into the file's folder."""
        folder = os.path.dirname(record.get('file_path') or '') or self.downloads_path
        name = record.get('file_name') or ''
        uid, file_id = str(record.get('file_unique_id') or ''), str(record.get('file_id') or '')
        try:
            os.makedirs(folder, exist_ok=True)
            if uid.startswith('xprofile_'):              # one photo / video of an X account download
                from downloaders.x_profile_downloader import _fetch
                path = os.path.join(folder, name)
                await self._safe_edit(status, f"⬇️ 重新下載中：{name}")
                # _fetch writes <path>.part and then replaces the file (a broken one of the same name too)
                await asyncio.get_running_loop().run_in_executor(None, _fetch, file_id, path)
                if replace and os.path.normcase(replace) != os.path.normcase(path):
                    self._discard_broken(replace)
                DownloadRecords().record_download(
                    file_unique_id=uid, file_id=file_id, message_id=record.get('message_id') or 0, chat_id=0,
                    file_name=name, file_path=path, original_file_name=name, file_size=os.path.getsize(path),
                    file_type=record.get('file_type'), mime_type=record.get('mime_type'))
                await self._safe_edit(status, f"✅ 已重新下載：{name}\n📁 {folder}")
            elif file_id.lower().startswith(('http://', 'https://')):
                # the broken copy would count as "already downloaded" (same fingerprint): remove it first;
                # its record stays in 下載紀錄, so a failed attempt can be retried from there
                self._discard_broken(replace)
                await url_parser.download_confirmed(self.owner_id, file_id, url_parser.detect_type(file_id), status,
                                                    self.folder_navigator, selected_path=folder)
            else:
                original = await self._find_source_message(record, status)
                if not original:
                    await self._safe_edit(status, f"❌ 找不到原訊息（可能已被刪除、帳號已不在該頻道，或不是從這些頻道下載的）：{name}"
                                                  + ("\n損毀的檔案仍保留著；可以把原訊息重新轉傳給 Bot" if replace else ""))
                    return
                self._discard_broken(replace)            # only now that the source is known to be reachable
                await self._start_download_with_selected_folder(folder, status, [original])
        except Exception as e:
            logger.error(f"重新下載失敗 {name}: {e}")
            await self._safe_edit(status, f"❌ 重新下載失敗：{e}")

    def get_download_statistics(self):
        return self.downloader.get_download_statistics()

    def cleanup_missing_files(self):
        return self.downloader.cleanup_missing_files()

    def get_recent_downloads(self, limit=10):
        return self.downloader.get_recent_downloads(limit)
    
    def update_downloads_path(self, new_path):
        """Update the downloads path and reinitialize folder navigator"""
        self.downloads_path = new_path
        self.folder_navigator = FolderNavigator(base_path=new_path)
        os.makedirs(new_path, exist_ok=True)

    async def _initialize_bot_api(self):
        """app.initialize() needs api.telegram.org. Right after Windows starts (Start with Windows) the
        network / DNS is often not ready yet ("getaddrinfo failed"), and giving up there left no bot: wait and
        try again instead (the Telethon session stays connected). Only network errors are retried, a wrong
        token still stops the bot; stopping / restarting it cancels the wait."""
        delay = 5
        while True:
            try:
                await self.app.initialize()
                return
            except NetworkError as e:  # also TimedOut
                logger.warning(f'連不上 Telegram Bot API（{e}），網路可能還沒準備好，{delay} 秒後重試…')
                await asyncio.sleep(delay)
                delay = min(delay * 2, 60)

    async def run(self):
        try:
            await self.start_client()
            self.owner_id = (await self.client.get_me()).id
            logger.info('正在啟動 Telegram Bot...')
            await self._initialize_bot_api()
            try:
                await self.app.bot.set_my_commands([
                    BotCommand('files', '瀏覽 / 預覽 / 刪除已下載的檔案'),
                    BotCommand('rescan', '重新掃描最近的訊息，找出尚未下載的項目'),
                    BotCommand('chats', '選擇已加入的群組 / 頻道，下載全部照片與影片'),
                ])
            except Exception as e:
                logger.warning(f'設定 Bot 指令選單失敗: {e}')
            await self.app.start()
            logger.info('Bot 已啟動！可以開始轉發訊息了')
            await self.app.updater.start_polling(bootstrap_retries=5)
            await self._start_upload_client()

            self.queue_task = asyncio.create_task(self._queue_worker())
            self.scan_task = asyncio.create_task(self._startup_scan())
            await self._resume_chat_jobs()

            while True:
                await asyncio.sleep(1)
                # polling that stopped by itself leaves a bot that no longer answers
                if not self.app.updater.running:
                    raise RuntimeError('Telegram 輪詢已停止')

        except Exception as e:
            # run() then returns normally: the Windows app sees it ended and shows why (last_error)
            self.last_error = str(e) or type(e).__name__
            logger.error(f'Bot 運行出錯: {e}')
        finally:
            self._jobs_waiting.clear()            # nothing new may start while stopping
            background = [t for t in (self.scan_task, self.rescan_task, self.queue_task) if t]
            background += [j.task for j in self._jobs_running if j.task]   # /chats jobs resume at the next start
            for task in background:
                task.cancel()
            await asyncio.gather(*background, return_exceptions=True)

            # Stop polling first so a restarted bot doesn't hit a polling Conflict
            if self.app.updater and self.app.updater.running:
                await self.app.updater.stop()
            if self.app.running:
                await self.app.stop()
            await self.app.shutdown()
            if self.upload_client:
                await self.upload_client.disconnect()
                self.upload_client = None
            await self.client.disconnect()
