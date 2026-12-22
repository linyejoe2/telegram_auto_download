"""
downloaders/firefox_profile.py — Read what a site stored in the user's Firefox (v3.20.0).

Used for the logins the downloaders borrow from Firefox:
  - PikPak keeps its web login in localStorage (`credentials_<client id>` + `deviceid`)
  - X keeps its login in cookies (`auth_token`, `ct0`)

Firefox may be running: its sqlite files are copied (with the -wal journal) to a temp folder and read from
there, never opened in place. The profile used is the one whose file was written last (the profile the
user is actually using), like yt-dlp does for cookies.

localStorage (storage/default/<origin>/ls/data.sqlite, table data): compression_type 1 = snappy (raw
format, decoded here without a dependency), conversion_type 1 = UTF-8 text.
"""

import glob
import os
import shutil
import sqlite3
import sys
import tempfile
import time


class FirefoxError(Exception):
    """A readable reason the data could not be read."""


def profiles_root() -> str:
    if sys.platform == 'win32':
        return os.path.join(os.environ.get('APPDATA', ''), 'Mozilla', 'Firefox', 'Profiles')
    if sys.platform == 'darwin':
        return os.path.expanduser('~/Library/Application Support/Firefox/Profiles')
    return os.path.expanduser('~/.mozilla/firefox')


def _newest(relative: str) -> str:
    """The `relative` file of the profile that wrote it last ('' when no profile has it)."""
    found = []
    for profile in glob.glob(os.path.join(profiles_root(), '*')):
        path = os.path.join(profile, relative)
        if os.path.isfile(path):
            mtime = os.path.getmtime(path)
            wal = path + '-wal'
            if os.path.isfile(wal):
                mtime = max(mtime, os.path.getmtime(wal))
            found.append((mtime, path))
    return max(found)[1] if found else ''


def profile_name(path: str) -> str:
    """The profile folder of a file inside it (for messages)."""
    root = os.path.normcase(os.path.abspath(profiles_root()))
    rel = os.path.relpath(os.path.normcase(os.path.abspath(path)), root)
    return rel.split(os.sep)[0]


def _query(path: str, sql: str, args=()) -> list:
    """Run `sql` on a copy of the sqlite file `path` (Firefox keeps its files locked / in a journal)."""
    folder = tempfile.mkdtemp(prefix='tad_ff_')
    try:
        copy = os.path.join(folder, 'db.sqlite')
        shutil.copyfile(path, copy)
        if os.path.isfile(path + '-wal'):
            shutil.copyfile(path + '-wal', copy + '-wal')
        db = sqlite3.connect(copy)
        try:
            return db.execute(sql, args).fetchall()
        finally:
            db.close()
    except (OSError, sqlite3.Error) as e:
        raise FirefoxError(f'讀不到 Firefox 的資料：{e}')
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _origin_dir(origin: str) -> str:
    """'https://mypikpak.com' -> 'https+++mypikpak.com' (Firefox's folder name for an origin)."""
    return origin.replace('://', '+++').replace(':', '+')


def local_storage(origin: str, keys=None) -> tuple:
    """(values {key: text}, path of the file read). `keys` = only these keys (None = all). Raises
    FirefoxError when Firefox / the site's storage isn't there."""
    if not os.path.isdir(profiles_root()):
        raise FirefoxError('這台電腦找不到 Firefox 的設定檔')
    path = _newest(os.path.join('storage', 'default', _origin_dir(origin), 'ls', 'data.sqlite'))
    if not path:
        raise FirefoxError(f'Firefox 沒有 {origin} 的資料（沒有用 Firefox 開過這個網站）')
    rows = _query(path, 'select key, compression_type, value from data')
    out = {}
    for key, compression, value in rows:
        if keys is not None and key not in keys:
            continue
        if isinstance(value, str):
            out[key] = value
            continue
        raw = bytes(value or b'')
        try:
            if compression == 1:
                raw = snappy_decompress(raw)
            out[key] = raw.decode('utf-8')
        except (ValueError, UnicodeDecodeError):
            continue
    return out, path


def cookies(host_suffixes, names=None) -> tuple:
    """([{name, value, host, expires (unix s, 0 = session)}], path of the cookie file) for hosts ending
    with one of `host_suffixes` (e.g. ('x.com', 'twitter.com')); `names` = only these cookies."""
    if not os.path.isdir(profiles_root()):
        raise FirefoxError('這台電腦找不到 Firefox 的設定檔')
    path = _newest('cookies.sqlite')
    if not path:
        raise FirefoxError('Firefox 沒有 cookie 資料')
    rows = _query(path, 'select name, value, host, expiry from moz_cookies')
    out = []
    for name, value, host, expiry in rows:
        if names is not None and name not in names:
            continue
        h = (host or '').lstrip('.').lower()
        if any(h == s or h.endswith('.' + s) for s in host_suffixes):
            expiry = int(expiry or 0)
            if expiry > 10 ** 11:            # newer Firefox writes milliseconds
                expiry //= 1000
            if expiry and expiry < time.time():
                continue
            out.append({'name': name, 'value': value, 'host': h, 'expires': expiry})
    return out, path


def snappy_decompress(data: bytes) -> bytes:
    """Raw snappy (no framing), as Firefox stores larger localStorage values."""
    pos, length, shift = 0, 0, 0
    while True:                                   # varint: uncompressed length
        if pos >= len(data):
            raise ValueError('snappy: truncated length')
        b = data[pos]
        pos += 1
        length |= (b & 0x7f) << shift
        if b < 0x80:
            break
        shift += 7
    out = bytearray()
    while pos < len(data):
        tag = data[pos]
        pos += 1
        kind = tag & 3
        if kind == 0:                             # literal
            n = tag >> 2
            if n >= 60:
                extra = n - 59
                n = int.from_bytes(data[pos:pos + extra], 'little')
                pos += extra
            n += 1
            out += data[pos:pos + n]
            pos += n
            continue
        if kind == 1:
            n = ((tag >> 2) & 7) + 4
            offset = ((tag >> 5) << 8) | data[pos]
            pos += 1
        elif kind == 2:
            n = (tag >> 2) + 1
            offset = int.from_bytes(data[pos:pos + 2], 'little')
            pos += 2
        else:
            n = (tag >> 2) + 1
            offset = int.from_bytes(data[pos:pos + 4], 'little')
            pos += 4
        if offset <= 0 or offset > len(out):
            raise ValueError('snappy: bad offset')
        for _ in range(n):                        # copies may overlap themselves
            out.append(out[-offset])
    if len(out) != length:
        raise ValueError('snappy: wrong length')
    return bytes(out)
