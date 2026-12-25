import json
import os
import csv
import io
import datetime
import html
import shutil
import glob
import zipfile
import sqlite3
import re
import tempfile
import sys
import filecmp
from urllib.parse import unquote

import old_library

# --- PATH CONFIGURATION ---

# 1. Decide where user data lives
def _resolve_base_dir():
    """
    Installed copies (Flatpak, or a read-only location such as a mounted AppImage)
    use the standard Linux data path, e.g. ~/.local/share/flipstack. A writable source
    checkout uses a local 'user_data' folder, so development doesn't touch real data.
    """
    project_root = os.path.dirname(os.path.abspath(__file__))
    installed = any(os.environ.get(v) for v in ("FLATPAK_ID", "XDG_DATA_HOME"))
    if installed or not os.access(project_root, os.W_OK):
        base_data = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
        return os.path.join(base_data, "flipstack")
    return os.path.join(project_root, "user_data")

BASE_DIR = _resolve_base_dir()

# 2. Files and sub-folders inside that Base Directory
DB_FILE = os.path.join(BASE_DIR, "flipstack.db")          # <--- Decks, cards, history
SETTINGS_FILE = os.path.join(BASE_DIR, "settings.json")
ASSETS_DIR = os.path.join(BASE_DIR, "assets")             # <--- User images/audio go here
BACKUP_DIR = os.path.join(BASE_DIR, "backups")

# 3. Create them if they don't exist
for d in [BASE_DIR, ASSETS_DIR, BACKUP_DIR]:
    os.makedirs(d, exist_ok=True)

# --- SETTINGS FILE ACCESS ---
#  * _write_json never leaves a half-written file behind, even if we crash mid-save.
#  * _read_json never lets damaged data be silently overwritten by the next save.

_notices = []  # Messages the user hasn't seen yet

def take_notices():
    """Returns messages for the user (e.g. about damaged files), once."""
    new = list(_notices)
    _notices.clear()
    return new

def _write_json(path, data, indent=None):
    """Writes to a temporary file first, then swaps it into place in one step."""
    path = os.path.realpath(path)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".saving-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=indent)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, os.stat(path).st_mode & 0o777 if os.path.exists(path) else 0o644)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp): os.remove(tmp)
        raise

def _read_json(path, default):
    """Returns the file's content, or `default` if it's missing, unreadable or damaged."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, type(default)): return data
    except FileNotFoundError:
        return default
    except OSError as e:
        print(f"Could not read {path}: {e}")
        return default
    except ValueError:  # Invalid JSON or invalid UTF-8
        pass
    try:
        copy = _keep_damaged_copy(path)
        os.remove(path)
        _notices.append(f"{os.path.basename(path)} is damaged and can't be read. It was kept as {os.path.basename(copy)}.")
    except OSError as e:
        print(f"Could not set aside {path}: {e}")
    return default

def _keep_damaged_copy(path):
    copy, n = f"{path}.damaged", 1
    while os.path.exists(copy) and not file_is_identical(path, copy):
        n += 1
        copy = f"{path}.damaged{n}"
    if not os.path.exists(copy): shutil.copy2(path, copy)
    return copy

# --- Settings ---
def load_settings():
    default = {"sound_enabled": True}
    return {**default, **_read_json(SETTINGS_FILE, {})}

def save_settings(settings):
    _write_json(SETTINGS_FILE, settings)

# --- DATABASE ---
SCHEMA_VERSION = 1
_SCHEMA = """
CREATE TABLE categories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE
);
CREATE TABLE decks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,           -- Never reused, so an old ID can't point to a new deck
    name TEXT NOT NULL,
    category_id INTEGER REFERENCES categories ON DELETE SET NULL, -- NULL = Uncategorized
    created_at TEXT                                 -- NULL = before the database existed
);
CREATE TABLE cards (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    deck_id INTEGER NOT NULL REFERENCES decks ON DELETE CASCADE,
    front TEXT NOT NULL, back TEXT NOT NULL, hint TEXT NOT NULL,
    image TEXT, audio TEXT,                         -- File names inside the assets folder
    bucket INTEGER NOT NULL, next_review TEXT,
    miss_streak INTEGER NOT NULL, suspended INTEGER NOT NULL
);
CREATE INDEX cards_by_deck ON cards (deck_id);
CREATE TABLE card_tags (
    card_id INTEGER NOT NULL REFERENCES cards ON DELETE CASCADE,
    position INTEGER NOT NULL,
    tag TEXT NOT NULL,
    PRIMARY KEY (card_id, position)
) WITHOUT ROWID;
CREATE TABLE reviews (                              -- Kept when their card or deck is deleted
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    card_id INTEGER REFERENCES cards ON DELETE SET NULL, -- NULL = also: before the database existed
    deck_id INTEGER REFERENCES decks ON DELETE SET NULL,
    timestamp TEXT,
    rating INTEGER NOT NULL,                        -- 3 = Good, 2 = Hard, 1 = Miss
    session_id TEXT,
    hint_used INTEGER NOT NULL
);
CREATE INDEX reviews_by_deck ON reviews (deck_id);
CREATE INDEX reviews_by_card ON reviews (card_id);
CREATE TABLE app_state (key TEXT PRIMARY KEY, value) WITHOUT ROWID;
"""
_CARD_FIELDS = ["front", "back", "hint", "image", "audio", "bucket", "next_review", "miss_streak", "suspended"]
_ADD_CARD = f"INSERT INTO cards (deck_id, {', '.join(_CARD_FIELDS)}) VALUES (?{', ?' * len(_CARD_FIELDS)})"

DatabaseError = sqlite3.Error

class LibraryError(Exception):
    """The library can't be opened. The message is written for the user."""
    def __init__(self, message, is_damaged=False):
        super().__init__(message)
        self.is_damaged = is_damaged # Restoring a backup would help

_conn = None  # Use as `with _conn:` when changing something, so it's saved completely or not at all

def _connect(path):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn

def _open_checked(path):
    """Opens an existing database, or raises LibraryError."""
    conn = None
    try:
        conn = _connect(path)
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise LibraryError("Your library was saved by a newer version of FlipStack. Please update the app.")
        if version < 1 or conn.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok":
            raise LibraryError("Your library file is damaged.", is_damaged=True)
        return conn
    except sqlite3.OperationalError as e: # In use, no permission, disk full...
        if conn: conn.close()
        raise LibraryError(f"Your library couldn't be opened ({e}).")
    except sqlite3.DatabaseError:
        if conn: conn.close()
        raise LibraryError("Your library file is damaged.", is_damaged=True)
    except LibraryError:
        if conn: conn.close()
        raise

def open_library():
    """
    Must be called before any other function that uses decks, cards or history.
    Creates the database on first use, converting the old JSON files if there are any.
    """
    global _conn
    if _conn: return
    try:
        if not os.path.exists(DB_FILE):
            if old_library.exists(BASE_DIR): _convert_old_library()
            else: _build_database(DB_FILE)
        conn = _open_checked(DB_FILE)
    except LibraryError:
        raise
    except Exception as e:
        raise LibraryError(f"Your library couldn't be created ({e}).")
    _conn = conn
    _move_converted_files()

def close_library():
    global _conn
    if _conn: _conn.close()
    _conn = None

def _build_database(path, content=None, state=()):
    """Creates a database in one step: `path` only appears once it's complete and checked."""
    tmp = path + ".new"
    _remove_database(tmp)
    try:
        conn = _connect(tmp)
        try:
            conn.executescript("BEGIN;" + _SCHEMA) # Saved together with the content below
            with conn:
                if content: _insert_library(conn, content)
                conn.executemany("INSERT INTO app_state VALUES (?, ?)", state)
                conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        finally:
            conn.close()
        if content:
            conn = _open_checked(tmp)
            try: saved = dump_library(conn)
            finally: conn.close()
            for part in saved:
                if saved[part] != content[part]: raise ValueError(f"the converted {part} don't match")
        os.replace(tmp, path)
    finally:
        _remove_database(tmp)

def _remove_database(path):
    for p in (path, path + "-journal"):
        if os.path.exists(p): os.remove(p)

def _insert_library(conn, content):
    conn.executemany("INSERT INTO categories (name) VALUES (?)", [(c,) for c in content["categories"]])
    deck_ids = {None: None}
    for deck in content["decks"]:
        deck_ids[deck["name"]] = conn.execute(
            "INSERT INTO decks (name, category_id) VALUES (?, (SELECT id FROM categories WHERE name = ?))",
            (deck["name"], deck["category"])).lastrowid
        _insert_cards(conn, deck_ids[deck["name"]], deck["cards"])
    conn.executemany(
        "INSERT INTO reviews (deck_id, timestamp, rating, session_id, hint_used) VALUES (?, ?, ?, ?, ?)",
        [(deck_ids[r["deck"]], r["timestamp"], r["rating"], r["session_id"], r["hint_used"]) for r in content["reviews"]])
    conn.executemany("INSERT INTO app_state VALUES (?, ?)",
                     [(k, content[k]) for k in ("streak", "last_study_date")])

def _insert_cards(conn, deck_id, cards):
    for card in cards:
        card_id = conn.execute(_ADD_CARD, [deck_id] + [card[f] for f in _CARD_FIELDS]).lastrowid
        _save_tags(conn, card_id, card["tags"])

def _save_tags(conn, card_id, tags):
    conn.execute("DELETE FROM card_tags WHERE card_id = ?", (card_id,))
    conn.executemany("INSERT INTO card_tags VALUES (?, ?, ?)", [(card_id, i, t) for i, t in enumerate(tags)])

def _read_cards(conn, deck_id):
    tags = {}
    for row in conn.execute("SELECT card_id, tag FROM card_tags JOIN cards ON cards.id = card_id "
                            "WHERE deck_id = ? ORDER BY card_id, position", (deck_id,)):
        tags.setdefault(row["card_id"], []).append(row["tag"])
    cards = [dict(row) for row in conn.execute(
        f"SELECT id, {', '.join(_CARD_FIELDS)} FROM cards WHERE deck_id = ? ORDER BY id", (deck_id,))]
    for card in cards:
        card["tags"] = tags.get(card["id"], [])
        card["suspended"] = bool(card["suspended"])
    return cards

def dump_library(conn):
    """Everything except IDs, in the form old_library.read() returns. Used to check a conversion."""
    decks = [dict(row) for row in conn.execute(
        "SELECT decks.id, decks.name, categories.name AS category "
        "FROM decks LEFT JOIN categories ON categories.id = category_id ORDER BY decks.id")]
    for deck in decks:
        deck["cards"] = _read_cards(conn, deck.pop("id"))
        for card in deck["cards"]: del card["id"]
    state = dict(conn.execute("SELECT key, value FROM app_state").fetchall())
    return {
        "categories": [row["name"] for row in conn.execute("SELECT name FROM categories ORDER BY id")],
        "decks": decks,
        "reviews": [{**dict(row), "hint_used": bool(row["hint_used"])} for row in conn.execute(
            "SELECT decks.name AS deck, timestamp, rating, session_id, hint_used "
            "FROM reviews LEFT JOIN decks ON decks.id = deck_id ORDER BY reviews.id")],
        "streak": state.get("streak", 0), "last_study_date": state.get("last_study_date")}

# --- Converting the old JSON files ---
def _convert_old_library():
    """Builds the database from the JSON files. They are only moved aside once it's in place."""
    try:
        if not _backup_old_library(): raise OSError("the backup couldn't be saved")
        content = old_library.read(BASE_DIR)
        folder, n = "before-sqlite", 1
        while os.path.exists(os.path.join(BASE_DIR, folder)):
            n += 1
            folder = f"before-sqlite-{n}"
        _build_database(DB_FILE, content, state=[("move_old_files_to", folder)])
    except Exception as e:
        raise LibraryError("FlipStack now keeps your decks in a database, but converting them failed. "
                           f"Your existing files were not changed. ({e})")
    if content["problems"]:
        _notices.extend(f"{p} The original is in the “{folder}” folder." for p in content["problems"])

def _move_converted_files():
    """
    Moves the JSON files out of the way after a conversion. If that was interrupted,
    it's finished the next time the app starts.
    """
    row = _conn.execute("SELECT value FROM app_state WHERE key = 'move_old_files_to'").fetchone()
    if not row: return
    try:
        old_library.move_aside(BASE_DIR, row["value"])
        with _conn: _conn.execute("DELETE FROM app_state WHERE key = 'move_old_files_to'")
    except (OSError, sqlite3.Error) as e:
        print(f"Could not move the old files yet: {e}")

# --- Categories ---
def get_categories():
    return ["Uncategorized"] + [row["name"] for row in _conn.execute("SELECT name FROM categories ORDER BY id")]

def add_category(name):
    if name not in get_categories():
        with _conn: _conn.execute("INSERT INTO categories (name) VALUES (?)", (name,))

def delete_category(name):
    """Its decks become Uncategorized."""
    with _conn: _conn.execute("DELETE FROM categories WHERE name = ?", (name,))

def rename_category(old_name, new_name):
    """Returns False if the new name is already taken."""
    if new_name == old_name: return True
    if new_name in get_categories(): return False
    with _conn: _conn.execute("UPDATE categories SET name = ? WHERE name = ?", (new_name, old_name))
    return True

def set_deck_category(deck_id, category):
    with _conn:
        _conn.execute("UPDATE decks SET category_id = (SELECT id FROM categories WHERE name = ?) WHERE id = ?",
                      (category, deck_id))

# --- Global Search ---
def search_global(query):
    """
    Returns a dictionary with structured search results:
    {
        'decks': [{'id':..., 'name':...}, ...],
        'cards': [{'id':..., 'front':..., 'back':..., 'deck_id':..., 'deck_name':...}, ...],
        'tags': [tag_name, ...]
    }
    """
    query = query.lower().strip()
    if not query: return {'decks': [], 'cards': [], 'tags': []}

    # Compared in Python because SQLite only ignores case for A-Z, not for letters like Ñ
    def matching(sql, *fields):
        return [dict(row) for row in _conn.execute(sql) if any(query in row[f].lower() for f in fields)]

    return {
        'decks': matching("SELECT id, name FROM decks ORDER BY id", "name"),
        'cards': matching("SELECT cards.id, front, back, deck_id, decks.name AS deck_name "
                          "FROM cards JOIN decks ON decks.id = deck_id ORDER BY deck_id, cards.id", "front", "back"),
        'tags': sorted(row["tag"] for row in matching("SELECT DISTINCT tag FROM card_tags", "tag")),
    }

def get_cards_by_tag(tag):
    """Returns cards from all decks in the same form as search_global()['cards']. Ignores case."""
    same = [row["tag"] for row in _conn.execute("SELECT DISTINCT tag FROM card_tags") if row["tag"].lower() == tag.lower()]
    return [dict(row) for row in _conn.execute(
        "SELECT cards.id, front, back, deck_id, decks.name AS deck_name FROM cards JOIN decks ON decks.id = deck_id "
        f"WHERE cards.id IN (SELECT card_id FROM card_tags WHERE tag IN ({', '.join('?' * len(same))})) "
        "ORDER BY deck_id, cards.id", same)]

# --- Asset Handling ---
def save_asset(source_path, name=None):
    """
    Copies a file into ASSETS_DIR and returns the FINAL filename used.
    1. Keeps the original filename (or `name`, if given) when possible.
    2. If a different file already has that name, appends a counter (image_1.png).
    """
    if not source_path or not os.path.exists(source_path):
        return None

    # 1. Get the filename (e.g., "my_photo.jpg")
    original_filename = os.path.basename(name or source_path)
    name_part, extension = os.path.splitext(original_filename)

    # 2. Basic cleanup (remove characters that break Linux filesystems)
    # Allows letters, numbers, spaces, hyphens, underscores
    safe_name = re.sub(r'[^\w\s-]', '', name_part).strip().replace(' ', '_')
    if not safe_name: safe_name = "asset" # Fallback if name was only special chars

    final_filename = f"{safe_name}{extension}"
    destination_path = os.path.join(ASSETS_DIR, final_filename)

    try:
        # 3. Collision Detection: reuse an identical file, otherwise pick a new name
        counter = 1
        while os.path.exists(destination_path):
            if file_is_identical(source_path, destination_path):
                return final_filename
            final_filename = f"{safe_name}_{counter}{extension}"
            destination_path = os.path.join(ASSETS_DIR, final_filename)
            counter += 1

        # 4. Perform the Copy
        shutil.copy2(source_path, destination_path)
        return final_filename
    except OSError as e:
        print(f"Error copying asset: {e}")
        return None

def file_is_identical(file1, file2):
    """True only if both files have exactly the same content."""
    return filecmp.cmp(file1, file2, shallow=False)

def get_asset_path(filename):
    if not filename: return None
    return os.path.join(ASSETS_DIR, filename)

# --- Deck Logic ---
def get_decks():
    """Returns [{'id', 'name', 'category', 'mastery'}, ...]. Mastery is the share of learned cards, 0 to 1."""
    return [dict(row) for row in _conn.execute("""
        SELECT decks.id, decks.name, COALESCE(categories.name, 'Uncategorized') AS category,
               COALESCE((SELECT AVG(bucket > 0 AND NOT suspended) FROM cards WHERE deck_id = decks.id), 0.0) AS mastery
        FROM decks LEFT JOIN categories ON categories.id = category_id ORDER BY decks.id""")]

def get_deck(deck_id):
    """Returns the deck as in get_decks(), or None if it doesn't exist."""
    return next((d for d in get_decks() if d["id"] == deck_id), None)

def load_deck(deck_id):
    """Returns the deck's cards. Changing them doesn't save anything: use edit_card()."""
    return _read_cards(_conn, deck_id)

def _deck_names(except_id=None):
    return {row["name"].casefold() for row in _conn.execute("SELECT name FROM decks WHERE id IS NOT ?", (except_id,))}

def create_empty_deck(name, category="Uncategorized"):
    """Creates a deck and returns its ID. If the name is taken, a number is added ('Spanish 2')."""
    with _conn: return _create_deck(name, category)

def _create_deck(name, category="Uncategorized"):
    name = old_library.unique_name(name.strip() or "Deck", _deck_names())
    return _conn.execute(
        "INSERT INTO decks (name, category_id, created_at) VALUES (?, (SELECT id FROM categories WHERE name = ?), ?)",
        (name, category, datetime.datetime.now().isoformat())).lastrowid

def rename_deck(deck_id, new_name):
    """Returns False if the name is empty or belongs to another deck."""
    new_name = new_name.strip()
    if not new_name or new_name.casefold() in _deck_names(except_id=deck_id): return False
    with _conn: _conn.execute("UPDATE decks SET name = ? WHERE id = ?", (new_name, deck_id))
    return True

def delete_deck(deck_id):
    """Deletes the deck and its cards. Its past reviews still count in the activity heatmap."""
    with _conn:
        _conn.execute("DELETE FROM decks WHERE id = ?", (deck_id,))
        _conn.execute("DELETE FROM app_state WHERE key GLOB ?", (f"time_attack/{deck_id}/*",))

# --- Card Logic ---
def _new_card(front, back, image=None, audio=None, tags=None, hint=None):
    return {"front": front, "back": back, "hint": hint or "", "image": image, "audio": audio, "tags": tags or [],
            "bucket": 0, "next_review": None, "miss_streak": 0, "suspended": False}

def add_card_to_deck(deck_id, front, back, image_path=None, audio_path=None, tags=None, hint=None):
    image = save_asset(image_path) if image_path else None
    audio = save_asset(audio_path) if audio_path else None
    with _conn: _insert_cards(_conn, deck_id, [_new_card(front, back, image, audio, tags, hint)])

def edit_card(card_id, front, back, img_path=None, aud_path=None, tags=None, suspended=False, hint=None):
    """img_path/aud_path: a new file to copy, the current asset name to keep it, or None to remove it."""
    if not _conn.execute("SELECT 1 FROM cards WHERE id = ?", (card_id,)).fetchone(): return
    image, audio = (save_asset(p) if p and os.sep in p else p or None for p in (img_path, aud_path))
    with _conn:
        _conn.execute(
            "UPDATE cards SET front = ?, back = ?, hint = ?, image = ?, audio = ?, suspended = ?, "
            "miss_streak = CASE WHEN ? THEN miss_streak ELSE 0 END WHERE id = ?",
            (front, back, hint or "", image, audio, suspended, suspended, card_id))
        if tags is not None: _save_tags(_conn, card_id, tags)

def delete_card(card_id):
    with _conn: _conn.execute("DELETE FROM cards WHERE id = ?", (card_id,))

# --- Progress ---
def get_deck_history(deck_id):
    return [{**dict(row), "hint_used": bool(row["hint_used"])} for row in _conn.execute(
        "SELECT card_id, timestamp, rating, session_id, hint_used FROM reviews "
        "WHERE deck_id = ? AND timestamp IS NOT NULL ORDER BY id", (deck_id,))]

def get_heatmap_data():
    """Returns {'2026-01-31': number of reviews, ...}, including those of deleted decks."""
    return dict(_conn.execute("SELECT substr(timestamp, 1, 10), COUNT(*) FROM reviews "
                              "WHERE timestamp IS NOT NULL GROUP BY 1").fetchall())

def update_card_progress(card_id, rating, session_id=None, hint_used=False):
    """Records a review and schedules the card. Returns True if this suspended the card as a leech."""
    card = _conn.execute("SELECT deck_id, bucket, miss_streak, suspended FROM cards WHERE id = ?", (card_id,)).fetchone()
    if not card: return False # Deleted while its session was still open

    bucket = {3: card["bucket"] + 1, 2: max(card["bucket"], 1), 1: 0}[rating]
    miss_streak = card["miss_streak"] + 1 if rating == 1 else 0
    is_leech = miss_streak >= 8
    days = 0 if bucket == 0 else 2 ** bucket
    next_review = (datetime.date.today() + datetime.timedelta(days=days)).isoformat()

    with _conn:
        _conn.execute("INSERT INTO reviews (card_id, deck_id, timestamp, rating, session_id, hint_used) VALUES (?, ?, ?, ?, ?, ?)",
                      (card_id, card["deck_id"], datetime.datetime.now().isoformat(), rating, session_id, hint_used))
        _conn.execute("UPDATE cards SET bucket = ?, miss_streak = ?, suspended = ?, next_review = ? WHERE id = ?",
                      (bucket, miss_streak, is_leech or card["suspended"], next_review, card_id))
        _update_streak()
    return is_leech

def load_stats():
    return {"streak": 0, "last_study_date": None,
            **dict(_conn.execute("SELECT key, value FROM app_state WHERE key IN ('streak', 'last_study_date')").fetchall())}

def get_current_streak():
    """The streak to show: 0 once a whole day was missed."""
    stats = load_stats()
    yesterday = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
    return stats["streak"] if (stats["last_study_date"] or "") >= yesterday else 0

def _update_streak():
    stats = load_stats()
    today = datetime.date.today()
    if stats["last_study_date"] == today.isoformat(): return
    yesterday = (today - datetime.timedelta(days=1)).isoformat()
    streak = stats["streak"] + 1 if stats["last_study_date"] == yesterday else 1
    _conn.executemany("INSERT OR REPLACE INTO app_state VALUES (?, ?)",
                      [("streak", streak), ("last_study_date", today.isoformat())])

# --- Time Attack ---
# In the database instead of the settings, so that records are part of it, and
# because the main window overwrites the settings with its own copy.
def _load_state(key):
    row = _conn.execute("SELECT value FROM app_state WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None

def _save_state(key, value):
    with _conn: _conn.execute("INSERT OR REPLACE INTO app_state VALUES (?, ?)", (key, value))

def load_time_limit(): return _load_state("time_attack_seconds") or 10
def save_time_limit(seconds): _save_state("time_attack_seconds", seconds)

def load_time_attack_record(deck_id, seconds):
    """Returns {"known": 14, "total": 20, "average": 4.2}, or None."""
    record = _load_state(f"time_attack/{deck_id}/{seconds}")
    return json.loads(record) if record else None

def save_time_attack_result(deck_id, seconds, known, total, average):
    """Keeps the result if it's the best one: most cards known, then the fastest answers. Returns True if so."""
    old = load_time_attack_record(deck_id, seconds)
    if not known or not get_deck(deck_id): return False
    if old and (known, -average) <= (old["known"], -old["average"]): return False
    _save_state(f"time_attack/{deck_id}/{seconds}", json.dumps({"known": known, "total": total, "average": average}))
    return True

# --- Backup & Restore ---
BACKUP_MANIFEST = "flipstack-backup.json"
BACKUP_VERSION = 2 # 1 = JSON files, 2 = database. Before that: only decks, without a manifest

def create_backup():
    """Saves decks, media, history, categories and settings. Returns the ZIP path, or None."""
    copy = os.path.join(BACKUP_DIR, ".flipstack.db.tmp")
    try:
        _remove_database(copy)
        target = sqlite3.connect(copy)
        try: _conn.backup(target)
        finally: target.close()
        return _write_backup([(copy, "flipstack.db"), (SETTINGS_FILE, "settings.json")], [ASSETS_DIR], BACKUP_VERSION)
    except (OSError, sqlite3.Error) as e:
        print(f"Backup failed: {e}")
        return None
    finally:
        _remove_database(copy)

def _backup_old_library():
    files = [os.path.join(BASE_DIR, f) for f in old_library.FILES] + [SETTINGS_FILE]
    folders = [os.path.join(BASE_DIR, old_library.DECKS_FOLDER), ASSETS_DIR]
    return _write_backup([(f, os.path.basename(f)) for f in files], folders, 1)

def _write_backup(files, folders, version):
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    zip_path, n = os.path.join(BACKUP_DIR, f"flipstack_backup_{ts}.zip"), 1
    while os.path.exists(zip_path):
        n += 1
        zip_path = os.path.join(BACKUP_DIR, f"flipstack_backup_{ts}_{n}.zip")
    tmp = zip_path + ".tmp"
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, strict_timestamps=False) as z:
            z.writestr(BACKUP_MANIFEST, json.dumps({"version": version}))
            for path, name in files:
                if os.path.exists(path): z.write(path, name)
            for folder in folders:
                for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
                    path = os.path.join(folder, name)
                    if os.path.isfile(path): z.write(path, f"{os.path.basename(folder)}/{name}")
        os.replace(tmp, zip_path)
        return zip_path
    except Exception as e:
        print(f"Backup failed: {e}")
        if os.path.exists(tmp): os.remove(tmp)
        return None

def _files_to_restore(z):
    """
    Returns ({ZIP entry: path relative to BASE_DIR}, backup version), ignoring
    anything unexpected. Version 0 backups only contain decks, stored under
    whatever folder the app was started from.
    """
    names = z.namelist()
    if BACKUP_MANIFEST not in names:
        old_decks = {n: re.search(r"(?:^|/)decks/([^/]+\.json)$", n) for n in names}
        return {n: f"decks/{m.group(1)}" for n, m in old_decks.items() if m}, 0

    version = json.loads(z.read(BACKUP_MANIFEST)).get("version", 1)
    if version > BACKUP_VERSION: raise ValueError("this backup was made by a newer version of FlipStack")
    top_level = {"settings.json", *(["flipstack.db"] if version == 2 else old_library.FILES)}
    folders = {"assets"} if version == 2 else {"assets", old_library.DECKS_FOLDER}
    wanted = {}
    for n in names:
        folder, _, name = n.rpartition("/")
        if n in top_level or (folder in folders and name not in ("", ".", "..")):
            wanted[n] = n
    return wanted, version

def restore_backup(zip_path):
    """
    Restores a backup ZIP. A full backup replaces the current data; an old
    decks-only backup puts its decks back and leaves everything else alone.
    The current data is always backed up first. Returns True on success, and
    leaves the current data as it was on failure.
    Also works while the library is closed because its file is damaged.
    """
    was_open = _conn is not None
    staging = None
    swapped = []  # (live path, where the previous version was moved to, or None)
    try:
        staging = tempfile.mkdtemp(dir=BASE_DIR, prefix=".restoring-")
        new_root, old_root = os.path.join(staging, "new"), os.path.join(staging, "old")
        for path in (new_root, old_root, os.path.join(new_root, "decks"), os.path.join(new_root, "assets")):
            os.mkdir(path)

        with zipfile.ZipFile(zip_path) as z:
            wanted, version = _files_to_restore(z)
            if not wanted or z.testzip() is not None: return False
            for entry, rel in wanted.items():
                with z.open(entry) as src, open(os.path.join(new_root, rel), "wb") as dst:
                    shutil.copyfileobj(src, dst)

        new_db, problems = os.path.join(new_root, "flipstack.db"), []
        if version < 2:
            content = old_library.read(new_root)
            problems = content["problems"]
            _build_database(new_db, content)
        _open_checked(new_db).close()

        if was_open:
            if not create_backup(): return False
        elif os.path.exists(DB_FILE):
            _keep_damaged_copy(DB_FILE)

        if version == 0 and was_open:
            _replace_decks(content["decks"])
        else:
            # A leftover journal must go too: it would corrupt the restored database
            targets = ["flipstack.db", "flipstack.db-journal"] + (["assets", "settings.json"] if version else [])
            close_library()
            for rel in targets:
                live, new, old = (os.path.join(r, rel) for r in (BASE_DIR, new_root, old_root))
                had_previous = os.path.exists(live)
                if had_previous: os.rename(live, old)
                swapped.append((live, old if had_previous else None))
                if os.path.exists(new): os.rename(new, live)
            open_library()
        _notices.extend(problems)
        return True
    except Exception as e:
        print(f"Restore failed: {e}")
        close_library() if swapped else None
        try:
            for live, old in reversed(swapped):
                if os.path.isdir(live): shutil.rmtree(live)
                elif os.path.exists(live): os.remove(live)
                if old: os.rename(old, live)
        except OSError as undo_error:
            print(f"Could not undo the restore: {undo_error}. Previous data kept in {staging}")
            staging = None # Don't clean up: it holds the only live copy of the old files
        if was_open: open_library()
        return False
    finally:
        if staging: shutil.rmtree(staging, ignore_errors=True)

def _replace_decks(decks):
    """Puts decks back, replacing the cards of decks that have the same name."""
    with _conn:
        ids = {row["name"].casefold(): row["id"] for row in _conn.execute("SELECT id, name FROM decks")}
        for deck in decks:
            deck_id = ids.get(deck["name"].casefold()) or _create_deck(deck["name"])
            _conn.execute("DELETE FROM cards WHERE deck_id = ?", (deck_id,))
            _insert_cards(_conn, deck_id, deck["cards"])

# --- MARKDOWN PARSER (FINAL ROBUST VERSION) ---
_CODE = re.compile(r'```([\s\S]*?)```|`([^`\n]+)`')
# As in standard Markdown, the markers must touch the text: "2 * 3 * 4" isn't italic
_STYLES = {
    "b": re.compile(r'\*\*(?=\S)(.+?)(?<=\S)\*\*(?!\*)'),
    "i": re.compile(r'(?<!\*)\*(?=[^\s*]|\*\*\S)(.+?)(?<=[^\s*])\*(?!\*)'),
    "s": re.compile(r'~~(?=\S)(.+?)(?<=\S)~~'),
}

def _style_text(text, tags=("b", "i", "s")):
    """Styles are nested, never overlapping. Pango rejects "<b>a <i>b</b> c</i>"."""
    result, position = [], 0
    matches = {tag: _STYLES[tag].search(text) for tag in tags}
    while True:
        for tag, match in matches.items():
            if match and match.start() < position: matches[tag] = _STYLES[tag].search(text, position)
        found = [tag for tag in tags if matches[tag]]
        if not found: break
        tag = min(found, key=lambda t: matches[t].start())
        match = matches[tag]
        inside = _style_text(match.group(1), [t for t in tags if t != tag])
        result += [text[position:match.start()], f"<{tag}>{inside}</{tag}>"]
        position = match.end()
    return "".join(result) + text[position:]

def format_text(text):
    """Converts a card's Markdown to Pango markup. The result is always valid, whatever the text is."""
    if not text: return ""

    # 1. Escape HTML first (Critical for Pango)
    text = html.escape(text.replace("\0", ""))

    # 2. Take the code out, so that the styles below don't change it. "\0" marks its place.
    code = []
    def take_out(match):
        block, inline = match.groups()
        if inline:
            code.append(f'<span font_family="monospace" background="#3d3d3d" foreground="#f2f2f2"> {inline} </span>')
        else:
            block = re.sub(r'^[\w+#.-]+[ \t]*\n', '', block) # The language, as in ```python
            code.append(f'\n<span font_family="monospace" background="#303030" foreground="#eeeeee" size="small"> {block} </span>\n')
        return "\0"
    text = _CODE.sub(take_out, text)

    # 3. Headers, bold, italic and strikethrough, which can't continue on the next line
    lines = []
    for line in text.split("\n"):
        size = next((size for prefix, size in (("# ", "x-large"), ("## ", "large")) if line.startswith(prefix)), None)
        if size: lines.append(f'<span size="{size}" weight="bold">{_style_text(line.split(" ", 1)[1])}</span>')
        else: lines.append(_style_text(line))

    # 4. Put the code back
    pieces = iter(code)
    return re.sub("\0", lambda match: next(pieces), "\n".join(lines))

# --- IMPORTERS ---
def _parse_csv(text):
    """Returns the rows of a CSV file, working out which delimiter it uses."""
    def parse(delimiter):
        try:
            return list(csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True))
        except csv.Error:
            # Stray quotes, e.g. '"foo" bar, baz'. Treat them as plain text, or one
            # unclosed quote would swallow the rest of the file.
            rows = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, quoting=csv.QUOTE_NONE)
            return [[field.strip().strip('"') for field in row] for row in rows]

    def score(delimiter, rows):
        widths = [len(r) for r in rows if r]
        return (sum(w >= 2 for w in widths),                   # Splits the most rows,
                -len(set(widths)),                             # into the same number of columns,
                -text.count(delimiter + " ") / max(text.count(delimiter), 1)) # and isn't just punctuation

    candidates = [(d, parse(d)) for d in (",", ";", "\t")]
    return max(candidates, key=lambda c: score(*c))[1]

def import_csv(path, name):
    """Creates a deck from the first two columns. Returns False if there are no cards in the file."""
    try:
        with open(path, "rb") as f: raw = f.read()
        try: text = raw.decode("utf-8-sig")
        except UnicodeDecodeError: text = raw.decode("latin-1")
        rows = _parse_csv(text)
    except (OSError, csv.Error) as e:
        print(f"CSV Import Error: {e}")
        return False

    fields = [(row[0].strip(), row[1].strip()) for row in rows if len(row) >= 2]
    return _import_cards(name, [_new_card(front, back) for front, back in fields if front and back])

def _import_cards(name, cards):
    if not cards: return False
    with _conn: _insert_cards(_conn, _create_deck(name), cards)
    return True

class UnsupportedAnkiFormat(Exception):
    """The package uses Anki's newer, compressed format."""

def _import_anki_media(extracted_dir):
    """
    Copies the package's media into ASSETS_DIR and returns {name in package: saved name}.
    The names come from an untrusted file, so any folder part ('../../x') is dropped,
    and existing assets are never overwritten.
    """
    saved = {}
    try:
        with open(os.path.join(extracted_dir, "media"), "r", encoding="utf-8") as f:
            media_map = json.load(f)
        items = list(media_map.items())
    except (OSError, ValueError, AttributeError):
        return saved # No media, or a newer format we can't read
    for key, original in items:
        if not isinstance(original, str) or os.path.basename(key) != key: continue
        flat_name = os.path.basename(original.replace("\\", "/"))
        source = os.path.join(extracted_dir, key)
        if flat_name in ("", ".", "..") or not os.path.isfile(source): continue
        final = save_asset(source, flat_name)
        if final: saved[original] = final
    return saved

def import_anki_apkg(path, name):
    """Returns False if there are no cards in the file. Raises UnsupportedAnkiFormat."""
    if not path or not os.path.exists(path): return False
    try:
        with tempfile.TemporaryDirectory() as temp_dir:
            with zipfile.ZipFile(path, 'r') as z:
                z.extractall(temp_dir)
            # In newer packages collection.anki2 only holds a "please update Anki" note.
            # The real cards are in .anki21 (readable) or .anki21b (compressed).
            if os.path.exists(os.path.join(temp_dir, "collection.anki21b")):
                raise UnsupportedAnkiFormat()
            db_path = os.path.join(temp_dir, "collection.anki21")
            if not os.path.exists(db_path):
                db_path = os.path.join(temp_dir, "collection.anki2")
            if not os.path.exists(db_path): return False
            media_names = _import_anki_media(temp_dir)
            conn = sqlite3.connect(db_path)
            cursor = conn.cursor()
            cursor.execute("SELECT flds FROM notes")
            rows = cursor.fetchall()
            cards = []
            for row in rows:
                if not row or not row[0]: continue
                fields = row[0].split('\x1f')
                if len(fields) >= 2:
                    front_raw = fields[0]
                    back_raw = fields[1]
                    img_match = re.search(r'<img src="([^"]+)"', front_raw + back_raw)
                    # Only accept images that came with the package
                    image_file = None
                    if img_match:
                        src = html.unescape(img_match.group(1))
                        image_file = media_names.get(src) or media_names.get(unquote(src))
                    # OLD LINE:
                    # clean_f = re.sub(r'<[^>]+>', '', front_raw).strip()
                    # clean_b = re.sub(r'<[^>]+>', '', back_raw).strip()

                    # NEW FIX: Unescape HTML entities (converts &nbsp; to real space)
                    clean_f = html.unescape(re.sub(r'<[^>]+>', '', front_raw)).strip()
                    clean_b = html.unescape(re.sub(r'<[^>]+>', '', back_raw)).strip()
                    
                    if clean_f and clean_b:
                        cards.append(_new_card(clean_f, clean_b, image_file))
            conn.close()
            return _import_cards(name, cards)
    except UnsupportedAnkiFormat:
        raise
    except Exception as e:
        print(f"Anki Import Error: {e}")
        return False
    return False

def export_deck_to_csv(deck_id, path):
    try:
        with open(path, 'w', newline='', encoding='utf-8') as f:
            csv.writer(f).writerows((c["front"], c["back"]) for c in load_deck(deck_id))
        return True
    except OSError as e:
        print(f"Export failed: {e}")
        return False

def export_deck_to_json(deck_id, path):
    try:
        with open(path, 'w', encoding='utf-8') as f:
            json.dump([{**c, "id": str(c["id"])} for c in load_deck(deck_id)], f, indent=2)
        return True
    except OSError as e:
        print(f"Export failed: {e}")
        return False

def create_tutorial_deck():
    """Generates a comprehensive tutorial deck for first-time users."""
    
    # 1. Ensure the Category exists
    add_category("FlipStack Tutorial")

    # 2. Don't create it twice (e.g. if the settings file was reset)
    name = "Welcome to FlipStack"
    for deck in get_decks():
        if deck["name"].casefold() == name.casefold(): return deck["id"]

    # 3. Create the empty deck
    deck_id = create_empty_deck(name, "FlipStack Tutorial")

    # 4. Add cards
    
    # --- BASICS ---
    add_card_to_deck(deck_id,
        "**Welcome to FlipStack!**\n\nHow do you flip a card to see the answer?", 
        "**Tap anywhere** on the card if on mobile, or click/tap the Show Answer button below. You can also press **Space** on your keyboard.\n\n(Try it now!)", 
        None, None, ["tutorial", "basics"], "Tap to Flip")

    # Card 2: Grading (Swipe Gestures)
    add_card_to_deck(deck_id,
        "**How do you grade a card?**\n\n(Try swiping this card now!)", 
        "You can use the buttons below, or **Swipe** the card:\n\n• **Swipe Right:** Good (Green)\n• **Swipe Up:** Hard (Yellow)\n• **Swipe Left:** Miss (Red)", 
        None, None, ["tutorial", "gestures"], "Swipe to Grade")

    # Card 3: Mobile Navigation
    add_card_to_deck(deck_id,
        "**Where are the Deck and Category Options?**\n\n(Edit Deck, Rename, Export, Delete)", 
        "In the Library list, tap the **Menu Icon (⋮)** on the right side of any deck or category row.", 
        None, None, ["tutorial", "navigation"], None)

    # --- 2. STUDY MODES ---
    add_card_to_deck(deck_id,
        "What is **Cram Mode**?",
        "Click the **Storm** icon (cloud with lightning) in the study header toolbar above.\n\nThis lets you review **all** cards in the deck immediately, ignoring the daily schedule. Useful for last-minute exam prep!",
        None, None, ["study-modes"], "Storm Icon")

    add_card_to_deck(deck_id,
        "What is **Reverse Mode**?",
        "Click the **Rotate** icon (circular arrow) in the study header toolbar above to swap the Front and Back of cards temporarily.\n\nGreat for testing your knowledge from both directions.",
        None, None, ["study-modes"], "Rotate Icon")

    add_card_to_deck(deck_id,
        "What is **Time Attack**?",
        "Click the **Alarm Clock** icon in the study header toolbar above, and try to know each answer before its time runs out.\n\nIt's only practice: it doesn't change when your cards are due.",
        None, None, ["study-modes"], "Alarm Clock Icon")

    add_card_to_deck(deck_id,
        "How do you **Shuffle** cards?",
        "Click the **Shuffle** icon (crossed arrows) in the study header toolbar above to randomize the order of the remaining cards in your current session.",
        None, None, ["study-modes"], "Randomize")

    # --- 3. EDITING & IMAGES ---
    add_card_to_deck(deck_id,
        "How do you **Edit** a card while studying?",
        "Click the **Pencil Icon** in the top-right corner of the card area.\n\nYou can also edit the entire deck via the Library menu.",
        None, None, ["editing"], "Pencil Icon")

    add_card_to_deck(deck_id,
        "**Did you know?**\n\nWhat happens if you tap an image on a card?", 
        "It opens in a **Lightbox**!\n\nThis lets you zoom in and view large diagrams clearly, even on small screens.", 
        None, None, ["images"], "Zoom")

    # --- 4. DATA MANAGEMENT ---
    add_card_to_deck(deck_id,
        "How do you see **Performance Stats**?",
        "In the Library list, tap the **Menu Icon (⋮)** next to any deck and select **View Stats**.\n\nThis shows your study history and retention rates.",
        None, None, ["data"], "Kebab Menu")

    add_card_to_deck(deck_id,
        "How do you **Import** decks?",
        "Open the **Main Menu (≡)** at the top-right of the Library and select **Import Deck**.\n\nWe support **CSV** files and **Anki (.apkg)** packages.",
        None, None, ["data"], "Hamburger Menu")

    add_card_to_deck(deck_id,
        "How do you **Backup** your data?",
        "Open the **Main Menu (≡)** and select **Backup Data**.\n\nThis creates a full ZIP backup of all your decks and media.",
        None, None, ["data"], "Hamburger Menu")

    # --- 5. SETTINGS ---
    add_card_to_deck(deck_id,
        "How do you toggle **Dark/Light Mode**?",
        "Click the **Sun/Moon** icon in the main toolbar at the top of the Library screen.",
        None, None, ["appearance"], "Toolbar")

    add_card_to_deck(deck_id,
        "How do you turn **Sound Effects** On/Off?",
        "Click the **Speaker** icon in the main toolbar to mute app sounds (flip/grade effects).\n\n(Note: This does not mute audio attached to specific cards.)",
        None, None, ["settings"], "Toolbar")

    add_card_to_deck(deck_id,
        "How do you change the **Font**?",
        "Open the **Main Menu (≡)** and select **Text Settings**.\n\nYou can adjust the font family and size for all cards to improve readability.",
        None, None, ["appearance"], "Hamburger Menu")
    return deck_id