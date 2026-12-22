"""Start with Windows: the app's value under the current user's Run key (no admin rights needed).

Windows starts the command at sign-in with System32 as the working folder, so the command carries
--startup: main.py then switches to the app folder first (.env, the Telethon session, assets and logs
are found relative to it) and the window starts hidden in the tray.
"""
import os
import sys

RUN_KEY = r'Software\Microsoft\Windows\CurrentVersion\Run'
# Task Manager's Startup apps tab keeps its on / off switch here (first byte odd = turned off)
APPROVED_KEY = r'Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run'
VALUE_NAME = 'TelegramAutoDownload'
STARTUP_ARG = '--startup'


def supported() -> bool:
    return os.name == 'nt'


def app_dir() -> str:
    """The folder of the exe (installed app) or of main.py (running from source)."""
    if getattr(sys, 'frozen', False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def launch_args() -> list:
    """How to start this app in GUI mode: the exe, or (from source) pythonw.exe + main.py."""
    if getattr(sys, 'frozen', False):
        return [os.path.abspath(sys.executable), '--gui']
    # from source: pythonw.exe so no console window opens
    python = os.path.abspath(sys.executable)
    pythonw = os.path.join(os.path.dirname(python), 'pythonw.exe')
    if os.path.exists(pythonw):
        python = pythonw
    return [python, os.path.join(app_dir(), 'main.py'), '--gui']


def command() -> str:
    """The command Windows runs at sign-in."""
    return ' '.join(f'"{a}"' if not a.startswith('--') else a for a in launch_args() + [STARTUP_ARG])


def relaunch(hidden: bool):
    """Start a new copy of the app that waits until this process has exited (main.py --after-pid), so
    the web library's port and the Telethon session are free by then. Raises OSError.
    hidden: start in the tray (--startup) as when Windows starts it."""
    import subprocess
    args = launch_args() + ['--after-pid', str(os.getpid())] + ([STARTUP_ARG] if hidden else [])
    env = dict(os.environ)
    # the new copy reads .env itself (a file edited by hand since this one started counts)
    try:
        from dotenv import dotenv_values
        for key in dotenv_values(os.path.join(app_dir(), '.env')):
            env.pop(key, None)
    except Exception:
        pass
    env['PYINSTALLER_RESET_ENVIRONMENT'] = '1'  # an independent instance, not a child of this bundle
    flags = 0
    if os.name == 'nt':
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    kwargs = dict(cwd=app_dir(), env=env, close_fds=True, stdin=subprocess.DEVNULL,
                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:  # leave the job object too, if any, so the new copy outlives this one
        subprocess.Popen(args, creationflags=flags | getattr(subprocess, 'CREATE_BREAKAWAY_FROM_JOB', 0), **kwargs)
    except OSError:
        subprocess.Popen(args, creationflags=flags, **kwargs)


def _read(key_path: str):
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
            return winreg.QueryValueEx(key, VALUE_NAME)[0]
    except OSError:
        return None


def registered_command():
    """The command in the Run key, or None."""
    return _read(RUN_KEY) if supported() else None


def turned_off_in_task_manager() -> bool:
    data = _read(APPROVED_KEY) if supported() else None
    return bool(data) and isinstance(data, bytes) and bool(data[0] & 1)


def is_enabled() -> bool:
    """Registered and not switched off in Task Manager."""
    return bool(registered_command()) and not turned_off_in_task_manager()


def _delete(key_path: str):
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, VALUE_NAME)
    except FileNotFoundError:
        pass


def enable():
    """Register the command (raises OSError when the registry can't be written)."""
    if not supported():
        raise OSError('Start with Windows is only available on Windows')
    import winreg
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
        winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_SZ, command())
    # an earlier "Disable" in Task Manager would keep it from running: clear it
    _delete(APPROVED_KEY)


def disable():
    if not supported():
        return
    _delete(RUN_KEY)
    _delete(APPROVED_KEY)


def refresh() -> bool:
    """Point an existing entry at this copy of the app (installed somewhere else, Python moved).
    Returns True when it was rewritten. Only the installed app does this, so running from source for
    development never takes over the installed app's entry."""
    if not getattr(sys, 'frozen', False):
        return False
    current = registered_command()
    if not current or current == command():
        return False
    import winreg
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
        winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_SZ, command())
    return True
