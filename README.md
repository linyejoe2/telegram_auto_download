# Telegram Auto Download Bot v3.21.0

A high-performance Telegram bot that automatically downloads and backs up media from forwarded messages, media groups, and replies. Supports both CLI and GUI with interactive folder navigation, download-record tracking, and real-time progress.

---

## ✨ Features

- **🖥️ GUI Application**  
  Windows desktop app with system tray, real-time logs, and easy configuration.
  The Database tab lists recent downloads and has a **Clean Empty Files** button (v3.3.2) that deletes 0-byte files with no source link after confirmation.
The Diagnostics tab (v3.6.1) shows live CPU use per thread and child process and can save a 10 s CPU profile, to find what keeps the app busy; thread names tell the bot and web library workers apart, and the web library line shows the last folder scan time and files still being written (v3.6.2).

- **📦 Windows Installer**  
  One-click setup — no Python required. Professional packaging with auto-updates.
  **Start with Windows** (v3.16.3): the installer task is checked by default (untick it to skip), or use the Configuration tab > Bot Control "Start with Windows" checkbox; the app then starts hidden in the system tray at sign-in (current user's Run entry, no admin rights; a Task Manager "Disable" is respected). Run `python main.py --gui --startup` for the same behaviour from source.

- **📁 Folder Navigation**  
  Interactive inline keyboard buttons to browse and choose download location, with previous-path quick-select.

- **🗃️ Download Records**  
  Tracks download history and prevents duplicates. Each file's record is kept beside it in a hidden `.<file>.meta.json` and deleted downloads in `<DOWNLOADS_PATH>/.tad/deleted.json` (v3.3.0, no database), so history and library data travel with the folder.

- **⚡ High Performance**  
  Concurrent downloads (up to 5 files per message), several requests downloading in parallel (v3.12.0), real-time metrics, and progress display.

- **🌐 URL Video Downloader**  
  Send a YouTube, X (Twitter), Pornhub, avple.tv, or PikPak share link — the bot fetches metadata, lets you pick a folder, then downloads with live progress.

- **🐦 X Account Download**  
  Send `https://x.com/<user>` — the bot scans the account, reports post/video/photo counts, then downloads all media and/or screenshots of posts.

- **📚 Chat Download (v3.4.0)**  
  Send `/chats` to pick a group or channel you joined and download all its photos and videos, skipping what you already have; interrupted downloads resume after a restart.

- **🧾 Request Queue**  
  Keep sending posts and links while a download runs — each asks for its folder in turn and starts downloading as soon as you answer, in parallel with the others (v3.12.0).

- **🔎 Startup Scan**  
  On start, the bot queues anything you sent it recently that was not downloaded yet.

- **📂 Chat File Viewer**  
  Send `/files` to browse folders, preview folder videos, check the source link of, and delete downloaded files right from Telegram (owner only).

- **🎬 Web Video Library (v3.0.0)**  
  Watch and manage downloaded videos and photos in a browser: screenshots, search, tags, live transcoding, download history, password protected. (v3.17.0) The 設定 > 服務 section shows the Telegram Bot status and can restart the bot or the whole app from the browser. (v3.18.0) Rate videos and photos with five hearts (half steps) and add your own tags, then filter and sort by them.

- **🤖 AI Recognition (v3.5.0)**  
  Select items in the web library and let AI suggest 主演 (face match) or 系列 (same person + outfit, via an Ollama vision model); you review and apply the results on the 🤖 AI 辨識 page. It reuses the people database's face references, so a job starts quickly (v3.6.3). (v3.14.0) Matching is stricter and items that already have 主演 are not recognised for new actors.

- **👥 People Database (v3.6.0)**  
  The web library keeps a face database behind the 主演 tags: new videos / photos are recognised automatically and tagged with the right person, unknown faces are collected as 未命名人物 you can name on the 👥 人物 page. (v3.14.0) Stricter matching (a face must be close to a good share of that person's videos), items whose 主演 you set at download or by hand are left alone, and ☆ on a person's page picks the thumbnail face.

- **🗂 Series Classifier (v3.7.0)**  
  The 🗂 分類器 page shows your 系列 as folder-style cards above the items that have none: drag an item (or a selection) onto a series to add it, create a new series by dropping on 「＋ 新系列」, rename a series with ✎. A series can also be renamed from the library page's 系列 filter.

- **Hover preview & resizable classifier (v3.7.1)**  
  Rest the mouse on a video card for 1 s (library or 分類器) to play a short muted preview clip; it is made on first use and cached beside the screenshots (v3.10.1: in the library the preview grows to show the whole picture, portrait or wide; the video page's 9 screenshots keep their own shape instead of being cropped to 16:9). The 分類器 divider between the series and the unclassified items can be dragged (double-click resets) and bigger series albums show more covers.

- **Classifier Canvas (v3.8.0)**  
  The 分類器's unclassified items are now a free canvas: every item shows its whole picture (portrait videos are no longer cropped) in neat rows. Drag items anywhere or onto a series, drag on empty space to box-select, scroll to pan, Shift + scroll or pinch to zoom (10 %–400 %), and use 「排列」 (最新加入 / 依標題) to tidy everything up again.

- **Download tags & whole t.me posts (v3.9.0)**  
  After you confirm the folder, the bot asks for 主演 / 系列 (one message, or tap a recent combination, or skip); the tags are saved with every downloaded file so the web library and 人物資料庫 pick them up. t.me links now always download the whole post (every item of an album plus media replies).

- **Descriptions for link downloads (v3.10.0)**  
  X, Pornhub and YouTube downloads and X account downloads now save the post text as the file's 描述 too (X: the tweet text, YouTube: the video description, Pornhub: the video title), shown and searchable in the web library like Telegram message text.

- **Video page actors (v3.13.0)**  
  For Pornhub and avple.tv links the 主演 / 系列 step shows the actors listed on the video page and a 🎬 使用影片資訊 button that uses them as 主演 in one tap (or type your own names, e.g. Chinese names).

---

## 🚀 Quick Start

### ✅ Recommended: Windows Installer

1. **Download** `TelegramAutoDownload-Setup-v3.21.0.exe` from Releases  
2. **Install** — No Python required  
3. **Launch** the app, configure API credentials in GUI  
4. **Run** the bot (minimizes to system tray)

---

### 🧰 Build From Source

```bash
# 1. Clone & Install
git clone <repository-url>
cd telegram_auto_download
pip install -r requirements.txt

# 2. Configure (.env file)
API_ID=your_api_id
API_HASH=your_api_hash
PHONE_NUMBER=+1234567890
BOT_TOKEN=your_bot_token
DOWNLOADS_PATH=downloads # optional: downloads folder (default <app dir>/downloads); download records are kept beside each file and in <DOWNLOADS_PATH>/.tad/ (v3.3.0)
STARTUP_SCAN_COUNT=30   # optional: messages checked at startup (0 = off)
PARALLEL_DOWNLOADS=3    # optional: requests downloading at the same time (1-10, default 3; GUI Configuration > Downloads, no restart, v3.12.0)
WEB_ENABLED=1           # optional: start the web video library with the bot (v3.0.0)
SIMILARITY_THRESHOLD=70 # optional: % similarity at which same-length videos are grouped as versions (v3.1.0)
WEB_PORT=8765           # optional: library port (default 8765)
WEB_HOST=0.0.0.0        # optional: 0.0.0.0 = any location, 127.0.0.1 = this PC only
MAX_THREADS=16          # optional: most CPU threads ffmpeg / OpenCV / numpy / worker pools may use (default 16, at most the PC's cores; GUI Configuration > Performance, v3.6.3)
# STREAM_ENCODER=cpu   # optional: force CPU for the live transcode instead of NVIDIA NVENC (v3.4.1)
# OLLAMA_BASE_URL=http://localhost:11434 # optional: Ollama server for AI 辨識系列 (v3.5.0; set from the GUI "Web Library" tab)
# OLLAMA_MODEL=         # optional: Ollama vision model (empty = first model that can see pictures; set from the GUI "Web Library" tab)
# PikPak needs no .env settings: log in to mypikpak.com in Firefox and the bot uses that login (v3.21.0; old PIKPAK_ACCOUNT / PIKPAK_PASSWORD / PIKPAK_FIREFOX lines are ignored)
# WEB_PASSWORD_HASH / WEB_SECRET are written by the GUI "Web Library" tab; set the password there

# 3. Build the web library frontend (needs Node.js 18+ and ffmpeg/ffprobe in PATH)
cd frontend && npm install && npm run build && cd ..

# 4. Run
python main.py       # CLI
python run_gui.py    # GUI (Windows)
```

### 🏗️ Building Windows Installer

You can build a standalone Windows installer (.exe) that bundles the bot and all its dependencies—no Python installation needed on the target machine.

#### ✅ Requirements

Install the following on your Windows system:

1. Python 3.8+ (64-bit recommended)
    - Download: <https://www.python.org/downloads/>
    - Make sure to check "Add Python to PATH" during installation.

2. Inno Setup 6.x
    - Download: <https://jrsoftware.org/isdl.php>
    - Install and ensure ISCC.exe is available in your system PATH.

3. PyInstaller
    - Install via pip: `pip install pyinstaller`

4. Node.js 18+ (v3.0.0, builds the web library frontend)
    - Download: <https://nodejs.org/>

#### 🛠️ Build Steps

Run: `package_windows.bat` (reuses `build_env\` and the PyInstaller cache for faster rebuilds; `package_windows.bat fresh` rebuilds everything from scratch, e.g. after removing a package from `requirements.txt`)

> This script performs the following:
>
> - Builds the web library frontend (`npm ci && npm run build` in `frontend/`, fails if Node.js is missing)
> - Runs PyInstaller using `packaging/telegram_bot.spec`
> - Generates a standalone EXE in /dist
> - Calls Inno Setup (`packaging/installer.iss`) to generate the final installer .exe in /installer_output
>
> All build inputs (spec, installer script, manifest, version / icon generators) live in `packaging/`; run the script from the project root.

## 🔐 API Credentials

- API ID & Hash: my.telegram.org/apps → Create App
- Bot Token: Message @BotFather → /newbot
- Phone Number: Your full number with country code (e.g., +1234567890)

## 📁 Folder Navigation

Forward any media to the bot. An inline keyboard appears automatically:

| Button | Action |
|---|---|
| `📁 FolderName` | Enter that subfolder |
| `⬆️ 返回上級` | Go up one level (hidden at root) |
| `✅ 確認這裡` | Confirm current location, then the 主演 / 系列 step (below) before the download starts |
| `📝 新建資料夾` | Prompt to type a new folder name |
| `♻️ 套用上一個` | (v3.12.0) Use the previous download's folder and 主演 / 系列 in one tap, skipping both steps (shown once a previous download exists) |
| `🕐 /prev/path` | Jump to a previously used path |

Up to 5 previously confirmed paths are remembered and shown as quick-select buttons.

### 主演 / 系列 step (v3.9.0)

After `✅ 確認這裡` the same message asks for 主演 / 系列. Send one message (your message is deleted afterwards):

```
王小明、陳小美
夏日海灘
```

Line 1 = 主演 (several names separated by `,` `，` `、` `/` `;` `&`), line 2 = 系列 (optional); use `-` to leave a field empty (e.g. `-` then the series), or labelled lines `主演：…` / `系列：…` in any order.

| Button | Action |
|---|---|
| `🎬 使用影片資訊：主演：…` | (v3.13.0) Pornhub / avple.tv only: use the actors listed on the video page as 主演 and start the download (shown only when the page lists actors) |
| `🕐 主演：… ｜ 系列：…` | Reuse one of the 3 latest combinations (up to 5 are remembered) |
| `⏭ 跳過，直接下載` | Download without tags |
| `❌ 取消（不下載）` | Cancel this item |

No answer within 10 minutes downloads without tags. The tags are written into every downloaded file's record (主演 is merged with existing ones, 系列 is set), so the web library and 人物資料庫 show them; it works for forwards, albums, t.me links, YouTube / X / Pornhub / avple.tv / PikPak, X accounts, `/chats` and the startup scan. Files skipped as already downloaded and re-downloads from 下載紀錄 are not tagged.

For Pornhub (the page's Pornstars) and avple.tv (the page's actors) the prompt also shows 「🎬 影片頁面上的主演：…」 (v3.13.0); tapping `🎬 使用影片資訊` uses those names (no 系列, neither site has one), nothing is added unless you tap it.

## 🌐 URL Video Download

Send any supported video URL directly to the bot (no forwarding needed):

| Platform | Example URL |
|---|---|
| YouTube | `https://youtu.be/...` · `https://youtube.com/watch?v=...` · `/shorts/...` |
| X / Twitter | `https://x.com/i/status/...` · `https://twitter.com/.../status/...` |
| Pornhub | `https://www.pornhub.com/view_video.php?viewkey=...` · `interstitial?viewkey=...` · any Pornhub domain (www / cn / jp ..., pornhubpremium, `.org`) |
| avple.tv | `https://avple.tv/video/<id>` |
| PikPak share | `https://mypikpak.com/s/<share_id>` · with a 提取碼: `https://mypikpak.com/s/<share_id>?pwd=<提取碼>` |

The bot fetches metadata (title, duration, size), then shows the folder selection keyboard. After confirming, it downloads the video, computes a perceptual hash for duplicate detection, and records it. For Pornhub and avple.tv the actors on the video page can be applied as 主演 with one button (v3.13.0).

> **Note:** X and Pornhub downloads use Firefox browser cookies for authentication. Make sure you are logged in to those sites in Firefox on the same machine. avple.tv (v3.11.0) needs no cookies: its page is read with `curl_cffi` (installed by `requirements.txt`; from source run `pip install curl_cffi`) and the video stream is downloaded with yt-dlp; the folder prompt shows title, actors, length and tags, and the description holds the title, actors and tags.

> **PikPak share (v3.15.0):** no PikPak account needed. The bot reads the whole share (sub folders included), shows the video / photo counts and total size, then downloads only videos and photos (apk, txt... are skipped) into the folder you pick, keeping the share's folder structure, 3 files at a time. For a share with a 提取碼 add `?pwd=<提取碼>` to the link. Sending the same link again downloads only what is missing. It uses PikPak's unofficial web API, so it may stop working if PikPak changes it.
>
> **Preview-only videos and account mode (v3.19.0):** PikPak lets anonymous users download only about 55-62 % of some videos in a share (the preview part). The bot detects this, reports those files as 只開放預覽, does not record them as downloaded and warns about earlier incomplete downloads when you send the link. To get the whole file, log in to mypikpak.com in Firefox on the PC that runs the bot (see the login paragraph below): for each such file, one at a time, the bot saves it to your PikPak drive, downloads it, then deletes it for good (not into the trash) so the drive space is freed again; when the drive is still too full, the bot empties the PikPak trash once per download (this also removes files you deleted on the PikPak site). Files over 5.8 GB are skipped (a free drive holds 6 GB), and the share summary shows how much of today's transfer allowance is left. When the daily / monthly allowance of a free account is used up, the download waits instead of stopping: it asks PikPak every 5 minutes and continues by itself once the allowance is enough (files that need no account keep downloading meanwhile; 「⏹ 停止等待（已下載的保留）」 on the status message stops the wait, send the link again later; restarting the app also ends the wait). The login is cached in `pikpak_session.json` (app folder, no e-mail stored).
>
> **PikPak login from Firefox (v3.20.0, Firefox only since v3.21.0):** log in to mypikpak.com in Firefox once and the bot uses that login (read from Firefox's profile, also while Firefox is running; no account or password is stored or asked for, and the `.env` account / password of 3.19.0 / 3.20.0 are no longer used, you can delete those lines). Order: 1) Firefox's login while its token is fresh, 2) the login saved in `pikpak_session.json`, 3) Firefox's refresh token when its token is old. Firefox refreshes its token about every 2 hours, and the bot follows it: when its token is refused it reads Firefox's newer login. If no login works any more (Firefox logged out, no Firefox profile), the files that need the account are no longer reported 只開放預覽 within seconds: the download pauses with 「⏸ PikPak 的登入失效了…」, asks every 5 minutes and continues by itself once you log in to mypikpak.com in Firefox again (files that need no account keep downloading; 「⏹ 停止等待」 gives up, send the link again later). Copies a failed or interrupted file left in your PikPak drive are cleaned up (a leftover copy used to fill the 6 GB drive and make later files fail with 「PikPak 雲端空間不夠」); a file in your drive with exactly the same name and size as a file of the share being downloaded counts as such a copy and is deleted. The web library's 🔑 登入檢查 page shows which login is used.

## 🐦 X Account Download

Send an account URL (`https://x.com/<user>`, also `/media`, `/with_replies`, `/tweets`). The bot scans the account with gallery-dl (Firefox cookies, ~3,200 post timeline limit; large accounts can take several minutes) and replies with counts: 文章 N 篇 (含媒體 M 篇) / 影片 N 部 / 照片 N 張. Retweets are excluded. Keep gallery-dl up to date (the installer build does it; from source run `pip install --upgrade gallery-dl`), X changes often.

Then choose a mode with the inline buttons:

| Button | Action |
|---|---|
| `⬇️ 下載媒體` | Download photos and videos |
| `⬇️📸 下載媒體 + 截圖` | Download media and screenshot each media post |
| `📸 只截圖` | Screenshots only |

After the mode, the usual folder keyboard appears. Output goes to `<folder>/x_<username>/` (screenshots in `screenshots/`). Media files are named `<tweetid>_<n>.<ext>` and duplicates are skipped. Posts without media are counted but never downloaded or screenshotted.

> **Note:** You must be logged in to X in Firefox on the same machine (v3.20.0: the web library's 🔑 登入檢查 page checks that login live and shows the account and the yt-dlp / gallery-dl versions). Screenshots require a one-time Chromium install: click **Install** in the GUI Configuration tab > Screenshot Engine (or run `playwright install chromium` when running from source). Media download works without it.

## 🔗 t.me Link Download

Send a Telegram message link (`https://t.me/<channel>/<id>` or `https://t.me/c/<id>/<id>`, owner only) and the bot reads it with the logged-in account, so channels that block forwarding ("restrict saving content") can still be backed up, as long as that account can see the message. The whole post is always downloaded: every photo / video of the album (a `?single` link copied from one item of an album is treated the same) plus media replies / comments, including those under the album's other items; a post that isn't an album is only itself. Then choose the folder (and 主演 / 系列) as usual.

## 📚 Chat Download (/chats)

Send `/chats` (owner only; also in the Telegram command menu) to list the groups and channels the logged-in account has joined, most recent first, 10 per page (👥 group / 📢 channel, `◀` `▶` to page). `/chats <keyword>` filters by name. Tap one and the bot scans its whole history with Telegram's photo/video filter (progress shown, `✖ 停止掃描` to cancel), then shows a summary (total, photos, videos, already downloaded, and the count and size to download) above the usual folder selector. The item waits its turn in the request queue like any other.

- **Skips what you have:** items already downloaded, including deleted ones, are skipped at scan time, before downloading, so running `/chats` on the same group again only fetches what is missing.
- **Download:** files go straight into the chosen folder, 5 at a time, with progress every 5 seconds and a `⏹ 停止下載` button (the half-written file is removed). Only photos and videos (Telegram's filter) are included, not images sent as files.
- **Resume:** a started download is saved in `<DOWNLOADS_PATH>/.tad/chat_jobs.json`; if the bot stops or the PC restarts, the next start continues it ("⏯ 繼續上次未完成的下載", straight into the Telegram download slot), rescans and continues, skipping what is already there. Stopping or finishing removes the job.
- **Description (v3.4.0):** every Telegram download (forward, album, t.me link, startup scan / `/rescan`, `/chats`, re-download) stores the original message text as `description` in the file's hidden `.<file>.meta.json`: the message's own text, else the album caption, else the root post's text for replies. Since v3.10.0 X posts, Pornhub (the video title), YouTube (the video description) and X account downloads (the tweet text) store it too; since v3.11.0 avple.tv (title, 演員, 標籤). Files downloaded before v3.4.0 (link downloads: before v3.10.0) have none.

## 🧾 Request Queue & Startup Scan

The bot accepts forwarded posts, albums, X/YouTube/avple.tv/PikPak links and X account links even while downloads are running. Items wait in a queue (shown with their queue position) and are asked one at a time for the folder and 主演 / 系列 (or tap `♻️ 套用上一個`); once you answer, the download starts at once and the next item is asked right away (v3.12.0, before, the next selector appeared only after the download finished). Up to `PARALLEL_DOWNLOADS` (default 3, GUI Configuration > Downloads) downloads run together, but only one Telegram download at a time (they share the account's rate limit, so a long `/chats` download holds that slot while link downloads continue). A download waiting for a slot shows 「⏳ 等待下載空位（第 n 位）」 with a `❌ 取消（不下載）` button; running downloads cannot be cancelled (except `/chats` with `⏹`). Tap `❌ 取消` on a selector (or the X-account mode buttons) to skip an item; an unanswered selector times out after 30 minutes. Resumed `/chats` jobs and 下載紀錄 re-downloads go straight to the download slots. The queue is kept in memory and is dropped when the bot stops.

On startup the bot checks the last `STARTUP_SCAN_COUNT` messages you sent it (default 30, `0` = off; also set in GUI Configuration > Bot Configuration > "Startup scan (messages)") against the download records and queues every forwarded channel post/album or X/YouTube/avple.tv/PikPak link not yet downloaded, one item each. X account links are not scanned; forwards from supergroups/anonymous admins are skipped. Send `/rescan` (owner only, optional message count, e.g. `/rescan 50`) to run the same scan again at any time; items already in the queue are not added twice.

**Telegram rate limit (v3.9.1):** when Telegram answers "Flood control exceeded" the bot cannot reply for a while. It pauses its messages to that chat, shows waiting items again and sends 下載完成 once the wait is over, and then rescans automatically so forwarded posts and YouTube / X links you sent meanwhile are queued. `t.me` links sent during the wait must be sent again.

## 📂 File Viewer

Send `/files` (owner only; also in the Telegram command menu) to browse the downloads folder with inline buttons, the same way as the folder selector: all sub folders of the current level in a 2-per-row grid (no paging), followed by the newest 30 files of the level (tap one for its details, source link, preview and delete), with folder/video/photo/file counts and total size. `/files <folder-or-file>` opens that path directly; a file path opens the file details. Hidden files and unfinished `.part` downloads are not shown.

- **Folder video preview:** `🎞 預覽資料夾影片 (n)` sends one screenshot (at 15s) of every video in the current folder as albums of 10, captioned with the relative path, timestamp and source link; `🎞 預覽資料夾內所有影片 (n)` also includes sub folders (shown only when they add videos). `▶️ 下一頁（剩餘 n 部）` generates the next 10 below the previous albums and shows `已預覽 x/y 部影片`; unreadable videos are skipped.
- **Folder photo loading (v2.7.3):** `🖼 載入照片 (n)` / `🖼 載入所有照片 (n)` (with sub folders) send the folder's photos as albums of 10 (caption: relative path, size, source link) with the same lazy `▶️ 下一頁`.

- **Details & source link:** `/files <file path>` shows size, modified time, location, video duration/resolution and download time, plus its source and a `🔗 開啟來源` button (Telegram post `https://t.me/c/<channel>/<message>`, the original YouTube/X/Pornhub/avple.tv URL, the PikPak share link, or `https://x.com/i/status/<id>` for X account downloads; "未知" if the file has no download record).
- **Single-file preview (`🖼 預覽`):** images are sent as a photo; videos as an album of 3 screenshots (at 15s, the middle and 15s before the end; videos under 45s use 10%/50%/90%).
- **Load video (`📤 載入影片`):** uploads the video to the chat with Telethon (up to 2 GB, no Bot API 50 MB limit). Videos over 500 MB or above 4000 kbps are compressed first with ffmpeg (H.265, 720p, 2000 kbps; ffmpeg must be in PATH or set `FFMPEG_PATH`). The compressed copy is saved as a hidden `.<name>.720p_h265.mp4` in the same folder (not shown in the viewer) and re-used next time.
- **Delete (`🗑 刪除`):** asks for confirmation first. Only files and empty folders can be deleted. The download record is kept, so the startup scan will not download a deleted file again.
- **Owner only:** only the account the Telethon session is logged in as can use the viewer, and all paths are confined to the downloads folder.

## 🎬 Web Video Library

A browser app (v3.0.0) for watching and managing the videos in your downloads folder. Telegram and system settings stay in the Windows app.

- **Setup:** open the GUI **Web Library** tab, set a password (at least 8 characters, stored only as a hash), choose the port (default 8765) and access (any location `0.0.0.0` / this PC only), then click **Start** (tick **Start on launch** to run it with the app; `main.py --cli` also starts it when `WEB_ENABLED=1`). **Open in Browser** or use the URLs shown in the tab, e.g. `http://localhost:8765/library/` (v3.1.1: the library lives under `/library`; the site root `/` is an empty page). Changing the password logs out every session; 5 wrong passwords lock that client for 15 minutes.
- **Icon (v3.13.1):** the library has its own pink play-button icon in the browser tab, and can be added to a phone's home screen (iOS / Android) with it.
- **Remote access:** the library speaks plain HTTP, so for access from outside put it behind an HTTPS tunnel (Cloudflare Tunnel or Tailscale are recommended) or use port forwarding at your own risk.
- **Versions (v3.1.0):** videos whose lengths differ by at most 3 s are compared on their first, middle and last screenshots (grayscale SSIM); if the mean similarity reaches the threshold (default 70 %, set under **Same-video similarity** in the Web Library tab) they are grouped as versions of one video. The library shows a group once (best quality, "N 個版本" badge); the video page has a 版本 box to switch 線路 (playback continues at the same time) and 「從群組移出」 to split a wrong match (never grouped again). 標題 / 主演 / 系列 are shared by the group. The whole library is checked when the web library starts; a new download that matches is grouped automatically and the bot sends a Telegram notice. Videos with Chinese (non-ASCII) folder or file names are compared too (v3.4.6).
- **Folder tree (v3.0.1):** the left side lists every folder with video counts; click to browse, `＋ 新增` adds a folder, drag a video or folder onto a folder to move it, right-click (or `⋯`) a folder to rename / add a sub folder / delete it (empty only) and right-click a video to open, rename, go to its folder or delete. Moved and renamed videos keep their info and screenshots.
- **Library page:** card or list view (grid / list icons, remembered per browser) of videos (card view is a masonry layout: each cover keeps its own shape, so portrait videos are not cropped; title, 系列 and 主演 sit on a translucent gradient over the bottom of the picture, length or photo size and version count are a small pill at the top right, v3.16.2), search, filter by 主演 / 系列 / 橫式 / 直式 (portrait and landscape as shown on screen, rotated phone videos included, v3.16.1), sort by 最新加入 / 標題 / 片長 / 檔案大小 / 畫質 (resolution, then bit rate; the list view shows bit rate under the resolution, v3.0.2) / 系列 (items without one last) / 隨機 (a fixed random order kept across reloads; 🎲 shuffles again, v3.6.3) (filters are kept in the URL, also after a reload; the scroll position is remembered per view, so going back from a video or reloading returns to the same spot, v3.4.9), rescan, and a count of videos still being processed. (v3.21.0) On phones the header is two compact rows (title, count, view switch, rescan, menu; then search, a 「篩選」 button and ☑ 選取): the filters (影片 / 圖片 / 全部, 橫式 / 直式, 主演 / 系列 / 標籤 / 評分, 不正常, sort, 清除篩選) are folded away until you tap 「篩選」, which shows a count badge while filters are on; wider screens are unchanged.
- **Video page:** cover with play button and a 3x3 screenshot grid (click a screenshot to play from there); edit 標題 / 主演 (multi-select tags) / 系列 / 來源 (auto-filled from the download record) / 描述 (v3.4.0: the original Telegram message text, or since v3.10.0 the X post / video description, editable, kept per file and not shared by versions; the library search matches it too); Video Info (size, bit rate, bit depth, codec, fps, audio, duration, playback mode, location); download the original, regenerate screenshots, delete (with confirmation).
- **Playback:** the original file is played when the browser supports it; otherwise (or if it fails) the server transcodes live with ffmpeg to H.264/AAC with seek, ±10s, volume, fullscreen and keys Space / ←/→ / F. Safari/iOS cannot play the live transcode. (v3.4.1) A 畫質 menu is in both modes: 原始 (only when playable, shows the file bit rate) and 2160p, 1080p 高 / 低, 720p 高 / 低, 480p 高 / 低 (video max 16000 / 8000 / 4500 / 4000 / 2000 / 1500 / 800 kbps); only levels that fit the video are offered, switching keeps the position; (v3.4.3) the choice applies to that video only and the default comes from the 設定 page. Transcoding uses an NVIDIA GPU (NVENC) when available, else the CPU; set `STREAM_ENCODER=cpu` to force the CPU. (v3.4.2) On phones the controls fit two rows, a tap shows / hides them and they hide by themselves after 3 s while playing; fullscreen fills the whole screen including the notch, with a 填滿 / 完整 button to crop or show the full picture. (v3.4.5) The original file now uses the same custom controls (the browser's native menu for speed / picture-in-picture / download is no longer shown), and on a touch screen swiping sideways on the player, also in fullscreen, switches to the previous / next video in the library page's current order (same folder / search / filters / sort), like Telegram's viewer: the picture follows your finger, a short flick or 60 px switches, the new video starts from the beginning and fullscreen stays on. Only works when the video was opened from the library page, not from 下載紀錄. (v3.7.2) The same swipe (or the ‹ › buttons / ←/→) also works on the screenshot view before playing, and switching videos no longer stalls the page: the browser's old video connection and the server's ffmpeg are released at once, and a browser may keep at most 2 live transcodes open.
- **AI 辨識 (v3.5.0):** select videos / photos, then 👤 辨識主演 or 👗 辨識系列 (bottom bar, or 👤 AI 辨識主演 / 👗 AI 辨識系列 in the right-click menu of a selection); a toast links to 查看進度 and the job runs in the background, one at a time. The 🤖 AI 辨識 page (☰ menu) shows the queue (排隊中 / 執行中 / 完成 / 失敗 / 已取消, progress bar, 取消 / 刪除) and a status line (face models installed, Ollama reachable and model). **Nothing changes until you 套用 a result or 略過 it.** 主演: faces are matched with local face models (OpenCV YuNet + SFace, 12 frames per video) against items that already have 主演; you get 建議主演 (tick and 套用已選), 未知人物 cards (the same face in several items: leave out a wrong item, type a name, 設為主演) and 無法辨識 with reasons. (v3.14.0) Items that already have 主演 are skipped (「已有主演，不辨識新主演」), and a match now needs similarity >= 0.50 with at least the top 10 % of that actor's videos (at least 1), shown under the results. 系列: items of the same person wearing the same outfit are grouped (outfit described and compared by an Ollama vision model; the name is pre-filled from an existing series or 「主演 + 服裝簡稱」, then 設為系列). Set the Ollama URL and model in the GUI Web Library tab (**AI Recognition (Ollama)**, Load Models lists the vision models, no restart); 辨識主演 doesn't need Ollama. Results and per-file caches (faces, outfit crops) are kept in `<downloads>/.tad/recognition.json` and the hidden `.shots` folders.
- **人物資料庫 (v3.6.0):** the 👥 人物 page (☰ menu) is a face database behind the 主演 tags. Named people are built from the tags of your items. New items (those the library saw after the database was created) are recognised as soon as their screenshots are ready: a face that matches a named person adds that 主演 tag automatically (shown with an 自動 badge on the person's page), a face that matches nobody becomes a 未命名人物. Existing items are recognised only after you press 「🔍 掃描全部未掃描的項目」 (can be stopped, survives restarts). The page has 已命名 / 未命名 tabs with counts, search and face cards (people seen only once are hidden behind 「顯示只出現一次的」); open a person to 命名 / 改名 (a name that already exists merges), 合併到…, 🗑 刪除人物 (removes its 主演 tag from all items), 🎬 在媒體庫查看, or tick wrong items and press 「不是這個人」 (the tag is removed and never added to that item again; removing an auto tag by hand in the library is remembered too). Tags stay the source of truth. Data is in `<downloads>/.tad/people.json` + `people.npy`; the face models are the same as 🤖 AI 辨識. (v3.14.0) Stricter rule: a face is tagged only when it is close (>= 0.50) to the best 10 % of that person's videos (replaces the mean of the 3 closest); items that already have 主演 not added by the database (typed when downloading or tagged by hand) are not recognised for new actors, they only serve as references; earlier auto tags and unnamed people stay and scanned items are not re-checked. On a person's page ☆ / ★ next to an item sets that face as the person's thumbnail.
- **Ratings & tags (v3.18.0):** on a video or photo page, right under the cover (under the player while playing, under the photo), set a rating of five hearts in half steps (click the left half of a heart for x.5, click the current value again to clear) and 標籤 (free tags, separate from 主演 / 系列; the most used ones are one-tap chips). Changes are saved at once, so they can be set while the video plays; there is no bulk rating / tagging in the list. The Library page has 標籤 and 評分 filters (N 以上 / 已評分 / 未評分), a 評分 sort and tag search; cards show a ♥ pill. Rating and tags are shared by all versions of a video and kept if a file is deleted and downloaded again. The video page no longer makes the page wider than a phone screen when playing a portrait video.
- **Login check (v3.20.0):** the 🔑 登入檢查 page (☰ menu, before ⚙ 設定) checks the logins the download sources need, live, when you open it (and when you come back to the browser tab after 30 s; ↻ 重新檢查). PikPak (v3.21.0: Firefox login only, no account / password form or checkbox any more): which login is in use (Firefox's or the saved one), masked user, drive space, today's / this month's download allowance, the Firefox login (token expiry, profile; amber 「PikPak 的登入已過期，用 Firefox 打開 mypikpak.com 重新登入」 when it is old and no login works), the saved login (清除儲存的登入) and, when no login works, how to log in. X: 已登入 @name (private / suspended / expired shown as errors), Firefox cookie expiry and the yt-dlp / gallery-dl versions (gallery-dl below 1.32.21 can't scan X accounts). Tokens and cookies are never sent to the browser.
- **Service & restart (v3.17.0):** the 設定 page's 服務 section shows the Telegram Bot state (執行中 / 已停止 with how long and the reason / 重新啟動中), and the ☰ menu shows the same status above 登出 (「重新啟動 →」 when stopped). 「🔄 重新啟動 Bot」 restarts only the bot (reloads `.env`); 「⟳ 重新啟動整個程式」 closes the Windows app and opens a new copy (hidden in the tray if it was), then the page reports 程式已重新啟動. Both ask first: downloads in progress are interrupted (`/chats` jobs resume). Not available when started with `--cli`. The bot also now shows as Stopped in the Windows app when it dies, and when the network is not ready at startup (common right after Windows starts, log `getaddrinfo failed`) it retries connecting to Telegram every 5-60 s instead of giving up.
- **Side menu & settings (v3.4.3):** the ☰ button at the top right of every page opens a menu sliding in from the right with 🎬 媒體庫 / 📜 下載紀錄 / 🗂 分類器 (v3.7.0) / 👥 人物 (v3.6.0) / 🤖 AI 辨識 (v3.5.0) / 🔑 登入檢查 (v3.20.0) / ⚙ 設定 and 登出 (the left side stays the folder tree); the release (「Telegram Auto Download v3.14.1」) is shown in small grey text under 登出 (v3.14.1). The 設定 page sets the default playback quality (原始 or 2160p ... 480p 低, each with its bit rate cap and approximate data per hour) and whether fullscreen fills the screen (填滿) or shows the full picture (完整); saved per browser, so a phone and a PC can differ. The player's 畫質 menu only changes the current video.
- **Where data is stored:** next to each video as hidden files `.<file>.meta.json` (title, actors, series, labels, rating, source, description, cached info) and `.<file>.shots/01.jpg-09.jpg`; the chat `/files` viewer skips them. Deleting from the web also removes the video, these files and the hidden `.720p_h265` copy. The downloads folder is rescanned every 5 minutes.
- **Photos (v3.3.0):** the library also lists photos (.jpg .jpeg .png .gif .webp .bmp) with a thumbnail and Photo Info (size, format, bit depth, location); the 影片 / 圖片 / 全部 toggle on the filter row picks what is shown (remembered per browser, `?kind=` in the URL). The photo page has a large image, ‹ › (or ←/→) to the neighbors in the same folder, regenerate thumbnail, and delete, which continues with the next photo. Photos are not grouped as versions. (v3.3.3) On phones you swipe left or right to switch photos, and the neighbors are preloaded so the next photo opens at once.
- **Download history (v3.3.0):** the 📜 下載紀錄 page (☰ menu, v3.4.3) lists every download, existing and deleted, with search and status / type filters. Deleting a file keeps its record (and 標題 / 主演 / 系列 / 來源), so the startup scan and `/rescan` do not offer it again; a deleted row has ⬇ 重新下載, which queues it into its original folder. Re-download needs the bot running on that PC.
- **Damaged-file check (v3.19.0):** a video cut short (an interrupted download, or the preview part of a PikPak share) still shows its full length, so it used to look fine until playback stopped. The library now checks every video when its screenshots are made (and once for existing videos after updating): if screenshots from some position on, or some in the middle, can't be read, or nothing can be read from the last 10 s, the item gets a red 「⚠ 檔案不完整」 pill (reason on hover) and the video page shows the reason with ⬇ 重新下載. The filter row has a 「⚠ 不正常 (n)」 toggle (only shown when there are some) listing broken and damaged items; damaged videos get no hover preview and are not matched as versions, and a newly downloaded damaged file sends a Telegram notice. Cuts under 1 s and cut `.ts` files are not detected. Runs only while the web library runs.
- **Re-download broken files (v3.3.1):** a video or photo that is incomplete or damaged shows a red box on its page with how its source will be found (its own record, a deleted record with the same file name, or the Telegram message id in the file name) and a ⬇ 重新下載 button; the broken copy is replaced once the source is found. Needs the bot running on that PC.
- **Multi-select delete & edit (v3.3.4):** `☑ 選取` on the filter row turns on select mode: click toggles an item, Shift+click selects a range, Ctrl/⌘+click selects even outside select mode. The bottom bar offers 全選, 🏷 編輯主演 / 系列 (add 主演 to all, remove an existing 主演, keep / set / clear 系列) and 🗑 刪除 (confirmation, deleted items stay in 下載紀錄); Esc ends, Ctrl/⌘+A selects all shown, Delete deletes; dragging a selected item to a folder moves them all, and right-click on a selected item gives the same actions. (v3.3.5) With a mouse, drag on empty space to draw a selection box (Shift adds, Ctrl toggles; the page scrolls at the top / bottom edge), and Shift / Ctrl clicks work like Windows Explorer: Shift+click selects the range from the last clicked item, Ctrl+Shift+click adds it; a click on empty space clears the selection. (v3.4.4) With 2 or more videos selected, 🔗 嘗試合併 (bottom bar, or 🔗 嘗試合併為同一部片 in the right-click menu) compares them first (same length ±3 s and screenshot similarity) and merges nothing yet; (v3.4.7) a dialog has a 相似度門檻 slider (40–99 %) that regroups live, shows 「將合併成 N 部片（共 M 部影片）」 with the groups by similarity, the videos that stay apart and those that can't be compared, and 確定合併 groups the shown result as versions (取消 merges nothing); a wrong merge can be undone with 「從群組移出」 on the video page. (v3.4.8) With exactly 2 videos selected, 🔬 加強比對 (bottom bar or right-click, by hand only) is a deeper check for copies with a cut start / end or a scaled / cropped / letterboxed picture: it aligns the two videos in time and compares matching frames, shows the score with a verdict and aligned frame pairs, and 合併為同一部片 merges them.
- **Open from another PC (v3.2.0):** the download records (stored beside each file, with deleted ones and folder history in `<downloads>/.tad/`, v3.3.0; an old `downloads.db` is imported once and renamed `downloads.db.migrated`) and paths relative to the downloads folder let you open the folder from another PC like an Obsidian vault (shared drive or synced folder, any path or drive letter) and its history and library data come with it. `.env`, Telegram sessions, logs and the web password stay per PC. Run the bot on only one PC at a time (one bot token); the web library can run on several.
- **Requirements:** ffmpeg and ffprobe in PATH or `FFMPEG_PATH` (not bundled). Building from source needs `cd frontend && npm install && npm run build` (Node.js 18+). AI 辨識 (v3.5.0): when running from source the two face models (YuNet + SFace, a few MB, from the official OpenCV Zoo with a SHA-256 check) download once on first use to `%LOCALAPPDATA%/TelegramAutoDownload/models`; the installer bundles them when `library/models` exists at build time. 辨識系列 also needs an Ollama server with a vision model.

## 📄 License & Disclaimer

MIT License.
For educational/personal backup use only.
You must comply with Telegram’s Terms of Service.
