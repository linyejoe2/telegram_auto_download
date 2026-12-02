import os
import json
import logging
from typing import Dict, List, Tuple, Optional
from dataclasses import dataclass
from telegram import InlineKeyboardButton, InlineKeyboardMarkup

logger = logging.getLogger(__name__)

MAX_PATH_HISTORY = 5
MAX_TAG_HISTORY = 5      # 主演 / 系列 entries kept; the bot offers the 3 newest as buttons
HISTORY_FILE = 'history.json'
FOLDERS_PER_ROW = 2


@dataclass
class NavigationState:
    """用戶資料夾導航狀態"""
    user_id: int
    current_path: str = ""          # 相對於 base_path 的路徑
    pending_messages: List = None   # 等待下載的消息
    media_counts: Dict[str, int] = None
    awaiting_folder_selection: bool = False
    awaiting_folder_name: bool = False  # 等待用戶輸入新資料夾名稱
    current_folders: List = None    # 目前目錄的資料夾列表（供索引回調使用）
    path_history: List = None       # 已確認過的路徑歷史（最近在前）
    nav_message: object = None      # 導航訊息對象（用於編輯）
    pending_url: str = None         # 待下載的 URL（非 Telegram 媒體）
    url_type: str = None            # URL 類型，例如 'youtube'
    pending_job: object = None      # async job(folder, message) run after the folder is confirmed (/chats)
    site_tags: dict = None          # 主演 from the video page (Pornhub cast / avple actors), offered as
                                    # 「🎬 使用影片資訊」 at the 主演 / 系列 step (v3.13.0)

    def __post_init__(self):
        if self.pending_messages is None:
            self.pending_messages = []
        if self.media_counts is None:
            self.media_counts = {'video': 0, 'photo': 0, 'document': 0}
        if self.current_folders is None:
            self.current_folders = []
        if self.path_history is None:
            self.path_history = []


class FolderNavigator:
    """資料夾導航管理器 — 使用 Inline Keyboard Buttons"""

    def __init__(self, base_path: str = "./downloads"):
        self.base_path = os.path.abspath(base_path)
        self.user_states: Dict[int, NavigationState] = {}
        os.makedirs(self.base_path, exist_ok=True)

    # ─── path history (kept in <downloads>/.tad/history.json, v3.2.0) ───────

    def _history_file(self) -> str:
        from config.config import get_data_dir
        return os.path.join(get_data_dir(self.base_path), HISTORY_FILE)

    def _read_history_file(self) -> dict:
        try:
            with open(self._history_file(), encoding='utf-8') as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except FileNotFoundError:
            return {}
        except Exception as e:
            logger.warning(f"讀取路徑歷史失敗: {e}")
            return {}

    def _load_history(self, user_id: int) -> List[str]:
        paths = self._read_history_file().get('folder_history', {}).get(str(user_id), [])
        return [p for p in paths if isinstance(p, str)][:MAX_PATH_HISTORY]

    def _update_history_file(self, key: str, user_id: int, value: list):
        data = self._read_history_file()        # re-read: another device may have written meanwhile
        data.setdefault(key, {})[str(user_id)] = value
        path = self._history_file()
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)

    def _save_history(self, user_id: int, history: List[str]):
        try:
            self._update_history_file('folder_history', user_id, history)
        except Exception as e:
            logger.warning(f"儲存路徑歷史失敗: {e}")

    # ─── 主演 / 系列 typed before a download (history.json "tag_history", v3.9.0) ──

    def get_tag_history(self, user_id: int) -> List[dict]:
        from src.download_tags import normalize
        entries = self._read_history_file().get('tag_history', {}).get(str(user_id), [])
        return [t for t in (normalize(e) for e in entries) if t][:MAX_TAG_HISTORY]

    def remember_tags(self, user_id: int, tags: dict):
        """Most recent first, without duplicates (compared case-insensitively)."""
        from src.download_tags import normalize
        tags = normalize(tags)
        if not tags:
            return

        def key(t):
            return ([a.lower() for a in t['actors']], t['series'].lower())
        history = [tags] + [t for t in self.get_tag_history(user_id) if key(t) != key(tags)]
        try:
            self._update_history_file('tag_history', user_id, history[:MAX_TAG_HISTORY])
        except Exception as e:
            logger.warning(f"儲存主演 / 系列紀錄失敗: {e}")

    # ─── the last download's folder + 主演 / 系列 (history.json "last_settings", v3.12.0) ──
    # offered as 「♻️ 套用上一個」 in the folder selector: one tap skips both steps

    def get_last_settings(self, user_id: int) -> Optional[dict]:
        """{'folder': relative path ('' = root), 'tags': {...} or None}, or None."""
        from src.download_tags import normalize
        last = self._read_history_file().get('last_settings', {}).get(str(user_id))
        if not isinstance(last, dict) or not isinstance(last.get('folder'), str):
            return None
        return {'folder': last['folder'], 'tags': normalize(last.get('tags'))}

    def remember_last_settings(self, user_id: int, folder: str, tags: Optional[dict]):
        from src.download_tags import normalize
        rel = os.path.relpath(os.path.abspath(folder), self.base_path)
        if rel == '.':
            rel = ''
        if rel.startswith('..'):
            return
        try:
            self._update_history_file('last_settings', user_id,
                                      {'folder': rel.replace(os.sep, '/'), 'tags': normalize(tags)})
        except Exception as e:
            logger.warning(f"儲存上一個下載設定失敗: {e}")

    def select_path(self, user_id: int, rel: str) -> bool:
        """Jump to `rel` (relative to the downloads folder; created if it was removed). False if it lies outside."""
        full = os.path.normpath(os.path.join(self.base_path, rel)) if rel else self.base_path
        if os.path.commonpath([os.path.abspath(full), self.base_path]) != self.base_path:
            return False
        os.makedirs(full, exist_ok=True)
        rel = os.path.relpath(full, self.base_path)
        self.get_user_state(user_id).current_path = '' if rel == '.' else rel.replace(os.sep, '/')
        return True

    # ─── state helpers ───────────────────────────────────────────────────────

    def get_user_state(self, user_id: int) -> NavigationState:
        if user_id not in self.user_states:
            self.user_states[user_id] = NavigationState(user_id=user_id, path_history=self._load_history(user_id))
        return self.user_states[user_id]

    def is_awaiting_folder_selection(self, user_id: int) -> bool:
        return self.get_user_state(user_id).awaiting_folder_selection

    def is_awaiting_folder_name(self, user_id: int) -> bool:
        state = self.get_user_state(user_id)
        return state.awaiting_folder_selection and state.awaiting_folder_name

    def set_awaiting_folder_name(self, user_id: int, value: bool):
        self.get_user_state(user_id).awaiting_folder_name = value

    def get_selected_path(self, user_id: int) -> str:
        state = self.get_user_state(user_id)
        if state.current_path:
            return os.path.join(self.base_path, state.current_path)
        return self.base_path

    def get_pending_messages(self, user_id: int) -> List:
        return self.get_user_state(user_id).pending_messages

    def clear_user_state(self, user_id: int):
        """清除導航狀態，但保留路徑歷史以便下次使用"""
        if user_id not in self.user_states:
            return
        history = self.user_states[user_id].path_history
        self.user_states[user_id] = NavigationState(user_id=user_id)
        self.user_states[user_id].path_history = history
        logger.info(f"已清除用戶 {user_id} 的導航狀態（保留路徑歷史）")

    # ─── navigation actions ──────────────────────────────────────────────────

    def start_folder_selection(
        self, user_id: int, messages: List, media_counts: Dict[str, int]
    ) -> Tuple[str, InlineKeyboardMarkup]:
        state = self.get_user_state(user_id)
        state.pending_messages = messages
        state.media_counts = media_counts
        state.awaiting_folder_selection = True
        state.awaiting_folder_name = False
        state.current_path = ""
        state.nav_message = None
        state.site_tags = None          # a link downloader sets it again right after (set_site_actors)
        return self._generate_folder_ui(state)

    def set_site_actors(self, user_id: int, actors) -> None:
        """主演 listed on the video page (no 系列: the sites have no such field), offered at the tag step."""
        from src.download_tags import normalize
        self.get_user_state(user_id).site_tags = normalize(
            {'actors': [a for a in actors or [] if isinstance(a, str)], 'series': ''})

    def navigate_into(self, user_id: int, folder_index: int) -> Tuple[str, InlineKeyboardMarkup]:
        state = self.get_user_state(user_id)
        if folder_index < 0 or folder_index >= len(state.current_folders):
            return self._generate_folder_ui(state)

        folder_name = state.current_folders[folder_index]
        target_path = f"{state.current_path}/{folder_name}" if state.current_path else folder_name
        target_full = os.path.join(self.base_path, target_path)

        if os.path.isdir(target_full):
            state.current_path = target_path
            logger.info(f"用戶 {user_id} 進入資料夾: {state.current_path}")

        return self._generate_folder_ui(state)

    def navigate_up(self, user_id: int) -> Tuple[str, InlineKeyboardMarkup]:
        state = self.get_user_state(user_id)
        if state.current_path:
            parts = state.current_path.split('/')
            state.current_path = '/'.join(parts[:-1]) if len(parts) > 1 else ""
            logger.info(f"用戶 {user_id} 返回上級: {state.current_path or '/'}")
        return self._generate_folder_ui(state)

    def navigate_to_history(self, user_id: int, history_index: int) -> Tuple[str, InlineKeyboardMarkup]:
        state = self.get_user_state(user_id)
        if history_index < 0 or history_index >= len(state.path_history):
            return self._generate_folder_ui(state)

        hist_path = state.path_history[history_index]
        full_path = os.path.join(self.base_path, hist_path) if hist_path else self.base_path
        if os.path.isdir(full_path):
            state.current_path = hist_path
            logger.info(f"用戶 {user_id} 選擇歷史路徑: {hist_path or '/'}")

        return self._generate_folder_ui(state)

    def create_folder_and_navigate(self, user_id: int, folder_name: str) -> Tuple[str, InlineKeyboardMarkup]:
        state = self.get_user_state(user_id)
        state.awaiting_folder_name = False

        invalid_chars = set(r'/\:*?"<>|')
        if not folder_name or any(c in invalid_chars for c in folder_name):
            return self._generate_folder_ui(state)

        current_full = os.path.join(self.base_path, state.current_path) if state.current_path else self.base_path
        new_folder_full = os.path.join(current_full, folder_name)

        try:
            os.makedirs(new_folder_full, exist_ok=True)
            state.current_path = f"{state.current_path}/{folder_name}" if state.current_path else folder_name
            logger.info(f"用戶 {user_id} 創建並進入資料夾: {state.current_path}")
        except Exception as e:
            logger.error(f"創建資料夾失敗: {e}")

        return self._generate_folder_ui(state)

    def confirm_selection(self, user_id: int) -> Tuple[str, bool]:
        """確認選擇，更新路徑歷史，返回 (display_path, True)"""
        state = self.get_user_state(user_id)
        display_path = f"/{state.current_path}" if state.current_path else "/"

        # Update history (deduplicate, most recent first)
        rel = state.current_path
        if rel in state.path_history:
            state.path_history.remove(rel)
        state.path_history.insert(0, rel)
        state.path_history = state.path_history[:MAX_PATH_HISTORY]
        self._save_history(user_id, state.path_history)

        state.awaiting_folder_selection = False
        logger.info(f"用戶 {user_id} 確認存放位置: {display_path}")
        return display_path, True

    # ─── UI generation ───────────────────────────────────────────────────────

    def _generate_folder_ui(self, state: NavigationState) -> Tuple[str, InlineKeyboardMarkup]:
        display_path = f"/{state.current_path}" if state.current_path else "/"
        current_full = os.path.join(self.base_path, state.current_path) if state.current_path else self.base_path

        folders = []
        media_counts = {'video': 0, 'photo': 0, 'document': 0}

        try:
            if os.path.exists(current_full):
                for item in os.listdir(current_full):
                    if item.startswith('.'):    # .tad data folder, library sidecars (.<file>.shots), etc.
                        continue
                    item_path = os.path.join(current_full, item)
                    if os.path.isdir(item_path):
                        folders.append(item)
                    elif os.path.isfile(item_path):
                        lower = item.lower()
                        if any(lower.endswith(e) for e in ['.mp4', '.avi', '.mkv', '.mov', '.wmv', '.flv', '.webm']):
                            media_counts['video'] += 1
                        elif any(lower.endswith(e) for e in ['.jpg', '.jpeg', '.png', '.gif', '.bmp', '.webp']):
                            media_counts['photo'] += 1
                        elif any(lower.endswith(e) for e in ['.pdf', '.doc', '.docx', '.txt', '.zip', '.rar', '.7z']):
                            media_counts['document'] += 1
                folders.sort()
        except Exception as e:
            logger.warning(f"讀取資料夾列表失敗: {e}")

        state.current_folders = folders

        # ── Text ──
        text = (
            f"📂 請選擇存放位置\n"
            f"目前在: {display_path}\n"
            f"影片 {media_counts['video']} 個 | 照片 {media_counts['photo']} 個 | 檔案 {media_counts['document']} 個"
        )

        # ── Keyboard ──
        keyboard = []

        # Subfolder buttons (FOLDERS_PER_ROW per row)
        for i in range(0, len(folders), FOLDERS_PER_ROW):
            row = []
            for j in range(FOLDERS_PER_ROW):
                idx = i + j
                if idx < len(folders):
                    name = folders[idx]
                    label = f"📁 {name[:18]}{'…' if len(name) > 18 else ''}"
                    row.append(InlineKeyboardButton(label, callback_data=f"fn_cd:{idx}"))
            keyboard.append(row)

        # Navigation row
        nav_row = []
        if state.current_path:
            nav_row.append(InlineKeyboardButton("⬆️ 返回上級", callback_data="fn_up"))
        nav_row.append(InlineKeyboardButton("✅ 確認這裡", callback_data="fn_ok"))
        keyboard.append(nav_row)

        # The last download's folder + 主演 / 系列 in one tap (v3.12.0)
        last = self.get_last_settings(state.user_id)
        if last is not None:
            from src.download_tags import describe
            label = f"♻️ 套用上一個：/{last['folder']}"
            tags = describe(last['tags'])
            label += f" ｜ {tags}" if tags else " ｜ 無主演 / 系列"
            if len(label) > 48:
                label = label[:47] + "…"
            keyboard.append([InlineKeyboardButton(label, callback_data="fn_last")])

        # Create folder button
        keyboard.append([InlineKeyboardButton("📝 新建資料夾", callback_data="fn_cr")])

        # Previous paths (at most 3 in one row)
        valid_history = [
            (idx, p) for idx, p in enumerate(state.path_history)
            if os.path.isdir(os.path.join(self.base_path, p) if p else self.base_path)
        ]
        if valid_history:
            history_row = []
            for idx, hist_path in valid_history[:3]:
                label = f"🕐 /{hist_path}" if hist_path else "🕐 /"
                if len(label) > 20:
                    label = label[:19] + "…"
                history_row.append(InlineKeyboardButton(label, callback_data=f"fn_prev:{idx}"))
            keyboard.append(history_row)

        # Skip this item (it won't be downloaded) so the next queued item can proceed
        keyboard.append([InlineKeyboardButton("❌ 取消（不下載）", callback_data="fn_cancel")])

        return text, InlineKeyboardMarkup(keyboard)
