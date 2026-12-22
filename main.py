#!/usr/bin/env python3
"""
Telegram Auto Download Bot - Main Entry Point

Unified entry point supporting both CLI and GUI modes.
"""

import asyncio
import sys
import os
import argparse
import io

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
# Restarted from the web library (src/autostart.py relaunch): wait until the old copy has exited so its
# port and the Telethon session are free
# (inline: importing the src package here would load config and .env too early)
if '--after-pid' in sys.argv[1:] and os.name == 'nt':
    try:
        import ctypes
        _handle = ctypes.windll.kernel32.OpenProcess(0x00100000, False,  # SYNCHRONIZE
                                                     int(sys.argv[sys.argv.index('--after-pid') + 1]))
        if _handle:
            ctypes.windll.kernel32.WaitForSingleObject(_handle, 60000)  # at most a minute
            ctypes.windll.kernel32.CloseHandle(_handle)
    except (IndexError, ValueError, OSError):
        pass
# Started by Windows at sign-in (src/autostart.py): the working folder is System32, so switch to the app
# folder before config loads .env (the Telethon session, assets and logs are relative to it too)
if '--startup' in sys.argv[1:]:
    os.chdir(os.path.dirname(os.path.abspath(sys.executable)) if getattr(sys, 'frozen', False)
             else os.path.dirname(os.path.abspath(__file__)))
# MAX_THREADS (default 16) must be in place before numpy / OpenCV load: their thread pools read it once
from config.config import apply_thread_limit
apply_thread_limit()

import cv2

def fix_stdin_stdout():
    """Fix stdin/stdout for PyInstaller GUI applications"""
    if getattr(sys, 'frozen', False):  # Running in PyInstaller bundle
        # Redirect stdin to prevent "lost sys.stdin" errors
        if sys.stdin is None or not hasattr(sys.stdin, 'fileno'):
            sys.stdin = io.StringIO('')
        
        # Ensure stdout and stderr exist
        if sys.stdout is None:
            sys.stdout = io.StringIO()
        if sys.stderr is None:
            sys.stderr = io.StringIO()

# Apply the fix before importing anything else
fix_stdin_stdout()

# Add the project root to Python path
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from config.config import validate_config, get_web_settings, DOWNLOADS_DIR, API_ID, API_HASH, PHONE_NUMBER, BOT_TOKEN
from src.bot import TelegramMediaBot

async def main():
    """Main function to run the Telegram bot in CLI mode."""
    try:
        # Validate configuration
        validate_config()
        print("✅ Configuration validated successfully")
        
        bot = TelegramMediaBot(API_ID, API_HASH, PHONE_NUMBER, BOT_TOKEN)

        # Web video library (WEB_ENABLED=1 and a password set in the GUI)
        web = get_web_settings()
        if web['enabled'] and web['password_hash'] and web['secret']:
            from library.server import LibraryServer
            loop = asyncio.get_running_loop()
            library = LibraryServer(lambda: os.getenv('DOWNLOADS_PATH') or DOWNLOADS_DIR, web['password_hash'],
                                    web['secret'], port=web['port'], host=web['host'],
                                    similarity_threshold=web['similarity'],
                                    on_grouped=lambda text: bot.notify_owner_threadsafe(loop, text),
                                    on_redownload=lambda record, replace=None: bot.request_redownload_threadsafe(
                                        loop, record, replace))
            await library.start()
            print(f"🎬 Web library: http://localhost:{web['port']}/library/")

        # Run the bot
        await bot.run()
        
    except ValueError as e:
        print(f"❌ Configuration error: {e}")
        sys.exit(1)
    except KeyboardInterrupt:
        print("\n🛑 Bot stopped by user")
    except Exception as e:
        print(f"❌ Unexpected error: {e}")
        sys.exit(1)

def run_gui(start_hidden: bool = False):
    """Run the GUI application (start_hidden: only the tray icon, used when Windows starts it)."""
    try:
        from src.ui import TelegramBotGUI
        app = TelegramBotGUI(start_hidden=start_hidden)
        app.run()
    except KeyboardInterrupt:
        print("\nGUI application stopped by user")
    except Exception as e:
        # In GUI mode, we might not have console output
        try:
            import tkinter.messagebox as mb
            mb.showerror("Error", f"Error starting GUI: {e}")
        except:
            # Fallback to file logging if GUI fails
            with open("error.log", "w") as f:
                f.write(f"Error starting GUI: {e}\n")
        sys.exit(1)

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Telegram Auto Download Bot")
    parser.add_argument("--gui", action="store_true", help="Run in GUI mode")
    parser.add_argument("--cli", action="store_true", help="Run in CLI mode (default)")
    parser.add_argument("--startup", action="store_true",
                        help="Started by Windows at sign-in: GUI hidden in the tray (Start with Windows)")
    parser.add_argument("--after-pid", type=int, metavar="PID",
                        help="Wait until this process has exited first (restart from the web library)")
    
    args = parser.parse_args()
    
    print(f"OpenCV version: {cv2.__version__}")
    
    # Default to GUI if no arguments provided and we're in a Windows environment
    # or if explicitly requested
    if args.gui or args.startup or (not args.cli and not sys.argv[1:] and os.name == 'nt'):
        run_gui(start_hidden=args.startup)
    else:
        asyncio.run(main())