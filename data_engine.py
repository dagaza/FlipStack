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

# 2. Define Sub-folders based on that Base Directory
DATA_DIR = os.path.join(BASE_DIR, "decks")       # <--- JSON files go here
ASSETS_DIR = os.path.join(BASE_DIR, "assets")     # <--- User images/audio go here
BACKUP_DIR = os.path.join(BASE_DIR, "backups")

# 3. Create them if they don't exist
for d in [BASE_DIR, DATA_DIR, ASSETS_DIR, BACKUP_DIR]:
    os.makedirs(d, exist_ok=True)

STATS_FILE = os.path.join(BASE_DIR, "stats.json")
SETTINGS_FILE = os.path.join(BASE_DIR, "settings.json")
HISTORY_FILE = os.path.join(BASE_DIR, "history.json")
CATEGORIES_FILE = os.path.join(BASE_DIR, "categories.json")
DECK_META_FILE = os.path.join(BASE_DIR, "deck_meta.json")
COLORS_FILE = os.path.join(BASE_DIR, "deck_colors.json")

# --- SAFE FILE ACCESS ---
# Every JSON file goes through these two helpers:
#  * _write_json never leaves a half-written file behind, even if we crash mid-save.
#  * _read_json never lets damaged data be silently overwritten by the next save.

_damaged_files = {}  # path -> already shown to the user?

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
    """
    Returns the file's content, or `default` if it doesn't exist.
    A damaged file is copied aside before `default` is returned, so a later save
    can't destroy it. Other errors (e.g. no permission) are raised: callers that
    are about to save must not mistake "can't read" for "empty".
    """
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, type(default)): return data
    except FileNotFoundError:
        return default
    except ValueError:  # Invalid JSON or invalid UTF-8
        pass
    _keep_damaged_copy(path)
    return default

def _read_json_or_default(path, default):
    """For display only: anything unreadable is shown as `default`."""
    try:
        return _read_json(path, default)
    except OSError as e:
        print(f"Could not read {path}: {e}")
        return default

def _keep_damaged_copy(path):
    copy, n = f"{path}.damaged", 1
    while os.path.exists(copy) and not file_is_identical(path, copy):
        n += 1
        copy = f"{path}.damaged{n}"
    if not os.path.exists(copy): shutil.copy2(path, copy)
    _damaged_files.setdefault(path, False)

def take_damaged_file_names():
    """Names of damaged files the user hasn't been told about yet."""
    new = [p for p, shown in _damaged_files.items() if not shown]
    for p in new: _damaged_files[p] = True
    return [os.path.basename(p) for p in new]

# --- Settings ---
def load_settings():
    default = {"sound_enabled": True}
    return {**default, **_read_json_or_default(SETTINGS_FILE, {})}

def save_settings(settings):
    _write_json(SETTINGS_FILE, settings)

# --- Categories ---
def _with_default_category(cats):
    return cats if "Uncategorized" in cats else ["Uncategorized"] + cats

def get_categories():
    return _with_default_category(_read_json_or_default(CATEGORIES_FILE, []))

def add_category(name):
    cats = _with_default_category(_read_json(CATEGORIES_FILE, []))
    if name not in cats:
        cats.append(name)
        _write_json(CATEGORIES_FILE, cats)

def delete_category(name):
    if name == "Uncategorized": return
    cats = _with_default_category(_read_json(CATEGORIES_FILE, []))
    if name in cats:
        cats.remove(name)
        _write_json(CATEGORIES_FILE, cats)

def get_deck_category(filename):
    return _read_json_or_default(DECK_META_FILE, {}).get(filename, "Uncategorized")

def set_deck_category(filename, category):
    meta = _read_json(DECK_META_FILE, {})
    meta[filename] = category
    _write_json(DECK_META_FILE, meta)

# --- Global Search & Tags ---
def search_global(query):
    """
    Returns a dictionary with structured search results:
    {
        'decks': [filename, ...],
        'cards': [{'front':..., 'back':..., 'deck':...}, ...],
        'tags': [tag_name, ...]
    }
    """
    results = {'decks': [], 'cards': [], 'tags': []}
    if not query: return results
    
    query = query.lower().strip()
    files = get_all_decks()
    
    # Track unique tags to avoid duplicates
    found_tags = set()

    for fname in files:
        # 1. Search Deck Names
        display_name = fname.replace(".json", "").replace("_", " ")
        if query in display_name.lower():
            results['decks'].append(fname)

        # 2. Search Cards & Tags
        cards = load_deck(fname)
        for card in cards:
            # Check Content
            f_text = card.get("front", "").lower()
            b_text = card.get("back", "").lower()
            
            if query in f_text or query in b_text:
                results['cards'].append({
                    "deck_name": display_name,
                    "filename": fname,
                    "front": card["front"],
                    "back": card["back"],
                    "id": card["id"]
                })
            
            # Check Tags
            for tag in card.get("tags", []):
                if query in tag.lower():
                    found_tags.add(tag)

    results['tags'] = sorted(list(found_tags))
    return results

def get_cards_by_tag(tag):
    tag = tag.lower().strip()
    files = get_all_decks()
    virtual_deck = []
    for fname in files:
        cards = load_deck(fname)
        for card in cards:
            if tag in [t.lower() for t in card.get("tags", [])]:
                virtual_deck.append(card)
    return virtual_deck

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
def get_all_decks():
    if not os.path.exists(DATA_DIR): return []
    return [f for f in os.listdir(DATA_DIR) if f.endswith(".json")]

def _read_deck(filename):
    """Use this (not load_deck) when the result will be saved back."""
    return _read_json(os.path.join(DATA_DIR, filename), [])

def load_deck(filename):
    return _read_json_or_default(os.path.join(DATA_DIR, filename), [])

def deck_exists(filename):
    return os.path.exists(os.path.join(DATA_DIR, filename))

def save_deck(filename, cards):
    _write_json(os.path.join(DATA_DIR, filename), cards, indent=2)

def deck_filename(name):
    """'My Deck!' -> 'my_deck.json'. Empty if no usable characters are left."""
    safe = "".join([c for c in name if c.isalnum() or c in (' ', '_')]).strip()
    return f"{safe.lower().replace(' ', '_')}.json" if safe else ""

def deck_display_name(filename):
    return filename.replace(".json", "").replace("_", " ").title()

def create_empty_deck(name, category="Uncategorized"):
    """
    Creates a deck and returns its filename. Never touches an existing deck:
    if the name is taken, a number is added ('spanish_2.json').
    """
    base = (deck_filename(name) or "deck.json")[:-len(".json")]
    fname, n = f"{base}.json", 1
    while deck_exists(fname):
        n += 1
        fname = f"{base}_{n}.json"
    save_deck(fname, [])
    set_deck_category(fname, category)
    return fname

def delete_deck(filename):
    path = os.path.join(DATA_DIR, filename)
    if os.path.exists(path):
        os.remove(path)
    history = _read_json(HISTORY_FILE, [])
    kept = [e for e in history if e.get("deck") != filename]
    if len(kept) != len(history):
        _write_json(HISTORY_FILE, kept, indent=2)

def get_deck_mastery(filename):
    cards = load_deck(filename)
    if not cards: return 0.0
    learned = len([c for c in cards if c.get("bucket", 0) > 0 and not c.get("suspended", False)])
    return learned / len(cards)

# --- Card Logic ---
def add_card_to_deck(filename, front, back, image_path=None, audio_path=None, tags=None, hint=None):
    cards = _read_deck(filename)
    img_file = save_asset(image_path) if image_path else None
    aud_file = save_asset(audio_path) if audio_path else None
    
    cards.append({
        "id": str(datetime.datetime.now().timestamp()),
        "front": front, "back": back,
        "image": img_file,
        "audio": aud_file,
        "tags": tags or [],
        "hint": hint or "",
        "bucket": 0, "next_review": None,
        "miss_streak": 0,
        "suspended": False
    })
    save_deck(filename, cards)

def edit_card(filename, card_id, f_txt, b_txt, img_path=None, aud_path=None, tags=None, suspended=False, hint=None):
    if not deck_exists(filename): return
    cards = _read_deck(filename)
    for c in cards:
        if c["id"] == card_id:
            c["front"] = f_txt
            c["back"] = b_txt
            if img_path:
                if os.sep in img_path: c["image"] = save_asset(img_path)
                else: c["image"] = img_path # Keep existing filename
            else:
                c["image"] = None # Clear it

            if aud_path:
                if os.sep in aud_path: c["audio"] = save_asset(aud_path)
                else: c["audio"] = aud_path
            else:
                c["audio"] = None

            if tags is not None: c["tags"] = tags
            c["hint"] = hint or ""
            c["suspended"] = suspended
            if not suspended: c["miss_streak"] = 0
            break
    save_deck(filename, cards)

def delete_card(filename, cid):
    if not deck_exists(filename): return
    cards = _read_deck(filename)
    new_c = [c for c in cards if c["id"] != cid]
    save_deck(filename, new_c)

# --- Progress ---
# UPDATED: Added hint_used logic
def log_review(deck, rating, sid=None, hint_used=False):
    entry = { 
        "timestamp": datetime.datetime.now().isoformat(), 
        "deck": deck, 
        "rating": rating, 
        "session_id": sid,
        "hint_used": hint_used 
    }
    hist = _read_json(HISTORY_FILE, [])
    hist.append(entry)
    if len(hist) > 10000:
        hist = hist[-10000:]
    _write_json(HISTORY_FILE, hist, indent=2)

def get_deck_history(filename):
    return [d for d in _read_json_or_default(HISTORY_FILE, []) if d.get("deck") == filename]

def get_heatmap_data():
    data = {}
    for h in _read_json_or_default(HISTORY_FILE, []):
        ts = h.get("timestamp", h.get("date"))
        if not ts: continue
        day = ts.split("T")[0]
        data[day] = data.get(day, 0) + 1
    return data

# UPDATED: Added hint_used param
def update_card_progress(filename, card_id, rating, session_id=None, hint_used=False):
    # The deck may have been renamed or deleted while its session was still open.
    # Saving here would bring it back as an empty "ghost" deck.
    if not deck_exists(filename): return False
    cards = _read_deck(filename)
    log_review(filename, rating, session_id, hint_used)
    leech_alert = False
    
    for c in cards:
        if c["id"] == card_id:
            if rating == 1:
                c["miss_streak"] = c.get("miss_streak", 0) + 1
                if c["miss_streak"] >= 8:
                    c["suspended"] = True
                    leech_alert = True
            else:
                c["miss_streak"] = 0

            if rating == 3: c["bucket"] = c.get("bucket", 0) + 1
            elif rating == 1: c["bucket"] = 0
            if rating == 2 and c.get("bucket", 0) == 0: c["bucket"] = 1
            
            days = 0 if c.get("bucket", 0) == 0 else 2 ** c["bucket"]
            c["next_review"] = (datetime.date.today() + datetime.timedelta(days=days)).isoformat()
            break
            
    save_deck(filename, cards)
    update_streak()
    return leech_alert

# --- Backup & Restore ---
BACKUP_MANIFEST = "flipstack-backup.json"
_BACKUP_FILES = [STATS_FILE, SETTINGS_FILE, HISTORY_FILE, CATEGORIES_FILE, DECK_META_FILE, COLORS_FILE]
_BACKUP_DIRS = [DATA_DIR, ASSETS_DIR]

def create_backup():
    """Saves decks, media, history, categories and settings. Returns the ZIP path, or None."""
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    zip_path, n = os.path.join(BACKUP_DIR, f"flipstack_backup_{ts}.zip"), 1
    while os.path.exists(zip_path):
        n += 1
        zip_path = os.path.join(BACKUP_DIR, f"flipstack_backup_{ts}_{n}.zip")
    tmp = zip_path + ".tmp"
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, strict_timestamps=False) as z:
            z.writestr(BACKUP_MANIFEST, json.dumps({"version": 1}))
            for path in _BACKUP_FILES:
                if os.path.exists(path): z.write(path, os.path.basename(path))
            for folder in _BACKUP_DIRS:
                for name in sorted(os.listdir(folder)):
                    path = os.path.join(folder, name)
                    if os.path.isfile(path) and not name.startswith(".saving-"):
                        z.write(path, f"{os.path.basename(folder)}/{name}")
        os.replace(tmp, zip_path)
        return zip_path
    except Exception as e:
        print(f"Backup failed: {e}")
        if os.path.exists(tmp): os.remove(tmp)
        return None

def _files_to_restore(z):
    """
    Returns ({ZIP entry: path relative to BASE_DIR}, is_full_backup), ignoring
    anything unexpected.
    Backups made before the manifest existed only contain decks, stored under
    whatever folder the app was started from.
    """
    names = z.namelist()
    if BACKUP_MANIFEST not in names:
        old_decks = {n: re.search(r"(?:^|/)decks/([^/]+\.json)$", n) for n in names}
        return {n: f"decks/{m.group(1)}" for n, m in old_decks.items() if m}, False

    top_level = {os.path.basename(p) for p in _BACKUP_FILES}
    folders = {os.path.basename(p) for p in _BACKUP_DIRS}
    wanted = {}
    for n in names:
        folder, _, name = n.rpartition("/")
        if n in top_level or (folder in folders and name not in ("", ".", "..")):
            wanted[n] = n
    return wanted, True

def restore_backup(zip_path):
    """
    Restores a backup ZIP. A full backup replaces the current data; an old
    decks-only backup puts its decks back and leaves everything else alone.
    The current data is always backed up first. Returns True on success, and
    leaves the current data as it was on failure.
    """
    staging = None
    swapped = []  # (live path, where the previous version was moved to, or None)
    try:
        with zipfile.ZipFile(zip_path) as z:
            wanted, is_full = _files_to_restore(z)
            if not wanted or z.testzip() is not None: return False
            if not create_backup(): return False

            staging = tempfile.mkdtemp(dir=BASE_DIR, prefix=".restoring-")
            new_root, old_root = os.path.join(staging, "new"), os.path.join(staging, "old")
            for sub in ("decks", "assets"):
                os.makedirs(os.path.join(new_root, sub))
                os.makedirs(os.path.join(old_root, sub))
            for entry, rel in wanted.items():
                with z.open(entry) as src, open(os.path.join(new_root, rel), "wb") as dst:
                    shutil.copyfileobj(src, dst)

        if is_full:
            # Whole folders are swapped, so items missing from the backup go away
            targets = [os.path.basename(p) for p in _BACKUP_DIRS + _BACKUP_FILES]
            for sub in ("decks", "assets"): os.rmdir(os.path.join(old_root, sub))
        else:
            targets = list(dict.fromkeys(wanted.values()))

        for rel in targets:
            live, new, old = (os.path.join(r, rel) for r in (BASE_DIR, new_root, old_root))
            had_previous = os.path.exists(live)
            if had_previous: os.rename(live, old)
            swapped.append((live, old if had_previous else None))
            if os.path.exists(new): os.rename(new, live)
        _damaged_files.clear()
        return True
    except Exception as e:
        print(f"Restore failed: {e}")
        try:
            for live, old in reversed(swapped):
                if os.path.isdir(live): shutil.rmtree(live)
                elif os.path.exists(live): os.remove(live)
                if old: os.rename(old, live)
        except OSError as undo_error:
            print(f"Could not undo the restore: {undo_error}. Previous data kept in {staging}")
            staging = None # Don't clean up: it holds the only live copy of the old files
        return False
    finally:
        if staging: shutil.rmtree(staging, ignore_errors=True)

# --- STATISTICS ENGINE ---
def log_stats(deck_name, rating):
    """
    Logs a review event to stats.json.
    Rating: 3=Good (Correct), 2=Hard (Correct), 1=Miss (Incorrect)
    """
    stats_path = os.path.join(DATA_DIR, 'stats.json')
    today = datetime.now().strftime("%Y-%m-%d")
    
    data = {}
    if os.path.exists(stats_path):
        try:
            with open(stats_path, 'r') as f:
                data = json.load(f)
        except: pass

    # Initialize structure: data[deck_name][date]
    if deck_name not in data: data[deck_name] = {}
    if today not in data[deck_name]: 
        data[deck_name][today] = {"correct": 0, "total": 0}

    # Update counts
    data[deck_name][today]["total"] += 1
    # We count Good (3) and Hard (2) as "Correct" for accuracy tracking
    if rating >= 2:
        data[deck_name][today]["correct"] += 1
        
    try:
        with open(stats_path, 'w') as f:
            json.dump(data, f, indent=2)
    except Exception as e:
        print(f"Failed to save stats: {e}")

def get_stats_history(deck_name):
    """Returns the last 7 days of stats for the graph."""
    stats_path = os.path.join(DATA_DIR, 'stats.json')
    if not os.path.exists(stats_path): return {}
    try:
        with open(stats_path, 'r') as f:
            full_data = json.load(f)
            return full_data.get(deck_name, {})
    except: return {}

# --- Utils ---
def load_stats():
    return {"streak": 0, "last_study_date": None, **_read_json_or_default(STATS_FILE, {})}

def save_stats(stats):
    _write_json(STATS_FILE, stats)

def update_streak():
    stats = load_stats()
    today = datetime.date.today().isoformat()
    if stats.get("last_study_date") == today: return stats["streak"]
    if stats.get("last_study_date"):
        delta = (datetime.date.today() - datetime.date.fromisoformat(stats["last_study_date"])).days
        if delta == 1: stats["streak"] += 1
        else: stats["streak"] = 1
    else: stats["streak"] = 1
    stats["last_study_date"] = today
    save_stats(stats)
    return stats["streak"]

# --- MARKDOWN PARSER (FINAL ROBUST VERSION) ---
def format_text(text):
    if not text: return ""
    
    # 1. Escape HTML first (Critical for Pango)
    text = html.escape(text)

    # 2. Helper function to process code blocks
    def code_block_replacer(match):
        content = match.group(1)
        
        if re.match(r'^\w+\s*\n', content):
            parts = content.split('\n', 1)
            if len(parts) > 1:
                content = parts[1] # Keep everything after the first line
        
        return f'\n<span font_family="monospace" background="#303030" foreground="#eeeeee" size="small"> {content} </span>\n'

    # 3. Apply the Code Block Regex
    text = re.sub(r'```([\s\S]*?)```', code_block_replacer, text)

    # 4. Inline Code (`...`)
    text = re.sub(
        r'`([^`\n]+)`', 
        r'<span font_family="monospace" background="#3d3d3d" foreground="#f2f2f2"> \1 </span>', 
        text
    )

    # 5. Bold (**...**)
    text = re.sub(r'\*\*(.*?)\*\*', r'<b>\1</b>', text)

    # 6. Italic (*...*)
    text = re.sub(r'\*(?!\*)(.*?)\*', r'<i>\1</i>', text)

    # 7. Strikethrough (~~...~~)
    text = re.sub(r'~~(.*?)~~', r'<s>\1</s>', text)

    # 8. Headers (# ...)
    text = re.sub(r'^# (.*?)$', r'<span size="x-large" weight="bold">\1</span>', text, flags=re.MULTILINE)
    text = re.sub(r'^## (.*?)$', r'<span size="large" weight="bold">\1</span>', text, flags=re.MULTILINE)
    
    return text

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

    cards = []
    for row in rows:
        if len(row) < 2: continue
        front, back = row[0].strip(), row[1].strip()
        if front and back:
            cards.append({
                "id": str(datetime.datetime.now().timestamp())+str(len(cards)),
                "front": front, "back": back,
                "bucket": 0, "suspended": False,
                "hint": ""
            })
    if not cards: return False
    save_deck(create_empty_deck(name), cards)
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
                        cards.append({
                            "id": str(datetime.datetime.now().timestamp())+str(len(cards)),
                            "front": clean_f, "back": clean_b, "image": image_file,
                            "bucket": 0, "suspended": False, "next_review": None, "hint": ""
                        })
            conn.close()
            if cards:
                fname = create_empty_deck(name)
                save_deck(fname, cards)
                return True
    except UnsupportedAnkiFormat:
        raise
    except Exception as e:
        print(f"Anki Import Error: {e}")
        return False
    return False

def export_deck_to_csv(fname, path):
    cards = load_deck(fname)
    try:
        with open(path, 'w', newline='', encoding='utf-8') as f:
            writer = csv.writer(f)
            for c in cards: writer.writerow([c.get('front',''), c.get('back','')])
        return True
    except: return False

def export_deck_to_json(fname, path):
    try:
        shutil.copy(os.path.join(DATA_DIR, fname), path)
        return True
    except: return False

def rename_deck(old_filename, new_display_name):
    """
    Renames a deck file and updates all references in history and meta files.
    Returns the new filename, or None if the name is unusable or already taken.
    """
    new_filename = deck_filename(new_display_name)
    if new_filename == old_filename: return old_filename
    if not new_filename or deck_exists(new_filename): return None

    try:
        # Read everything first, so an unreadable file stops us before we change anything
        meta = _read_json(DECK_META_FILE, {})
        history = _read_json(HISTORY_FILE, [])

        os.rename(os.path.join(DATA_DIR, old_filename), os.path.join(DATA_DIR, new_filename))

        if old_filename in meta:
            meta[new_filename] = meta.pop(old_filename)
            _write_json(DECK_META_FILE, meta)

        entries = [e for e in history if e.get("deck") == old_filename]
        if entries:
            for entry in entries: entry["deck"] = new_filename
            _write_json(HISTORY_FILE, history, indent=2)

        return new_filename
    except OSError as e:
        print(f"Rename failed: {e}")
        return None

def rename_category(old_name, new_name):
    """
    Renames a category in the list and updates all decks assigned to it.
    """
    if old_name == "Uncategorized": return False # Can't rename default
    
    # 1. Update Categories List
    cats = _with_default_category(_read_json(CATEGORIES_FILE, []))
    if old_name in cats:
        cats[cats.index(old_name)] = new_name
        _write_json(CATEGORIES_FILE, cats)

    # 2. Update references in Deck Meta
    meta = _read_json(DECK_META_FILE, {})
    moved = [f for f, cat in meta.items() if cat == old_name]
    if moved:
        for filename in moved: meta[filename] = new_name
        _write_json(DECK_META_FILE, meta)
    return True

def create_tutorial_deck():
    """Generates a comprehensive tutorial deck for first-time users."""
    
    # 1. Ensure the Category exists
    add_category("FlipStack Tutorial")

    # 2. Don't create it twice (e.g. if the settings file was reset)
    existing = deck_filename("Welcome to FlipStack")
    if load_deck(existing):
        return existing

    # 3. Create the empty deck and CAPTURE the sanitized filename
    deck_name = create_empty_deck("Welcome to FlipStack", "FlipStack Tutorial")

    # 4. Add cards using the CORRECT sanitized filename
    
    # --- BASICS ---
    add_card_to_deck(deck_name, 
        "**Welcome to FlipStack!**\n\nHow do you flip a card to see the answer?", 
        "**Tap anywhere** on the card if on mobile, or click/tap the Show Answer button below. You can also press **Space** on your keyboard.\n\n(Try it now!)", 
        None, None, ["tutorial", "basics"], "Tap to Flip")

    # Card 2: Grading (Swipe Gestures)
    add_card_to_deck(deck_name, 
        "**How do you grade a card?**\n\n(Try swiping this card now!)", 
        "You can use the buttons below, or **Swipe** the card:\n\n• **Swipe Right:** Good (Green)\n• **Swipe Up:** Hard (Yellow)\n• **Swipe Left:** Miss (Red)", 
        None, None, ["tutorial", "gestures"], "Swipe to Grade")

    # Card 3: Mobile Navigation
    add_card_to_deck(deck_name, 
        "**Where are the Deck and Category Options?**\n\n(Edit Deck, Rename, Export, Delete)", 
        "In the Library list, tap the **Menu Icon (⋮)** on the right side of any deck or category row.", 
        None, None, ["tutorial", "navigation"], None)

    # --- 2. STUDY MODES ---
    add_card_to_deck(deck_name, 
        "What is **Cram Mode**?",
        "Click the **Storm** icon (cloud with lightning) in the study header toolbar above.\n\nThis lets you review **all** cards in the deck immediately, ignoring the daily schedule. Useful for last-minute exam prep!",
        None, None, ["study-modes"], "Storm Icon")

    add_card_to_deck(deck_name, 
        "What is **Reverse Mode**?",
        "Click the **Rotate** icon (circular arrow) in the study header toolbar above to swap the Front and Back of cards temporarily.\n\nGreat for testing your knowledge from both directions.",
        None, None, ["study-modes"], "Rotate Icon")

    add_card_to_deck(deck_name, 
        "How do you **Shuffle** cards?",
        "Click the **Shuffle** icon (crossed arrows) in the study header toolbar above to randomize the order of the remaining cards in your current session.",
        None, None, ["study-modes"], "Randomize")

    # --- 3. EDITING & IMAGES ---
    add_card_to_deck(deck_name, 
        "How do you **Edit** a card while studying?",
        "Click the **Pencil Icon** in the top-right corner of the card area.\n\nYou can also edit the entire deck via the Library menu.",
        None, None, ["editing"], "Pencil Icon")

    add_card_to_deck(deck_name, 
        "**Did you know?**\n\nWhat happens if you tap an image on a card?", 
        "It opens in a **Lightbox**!\n\nThis lets you zoom in and view large diagrams clearly, even on small screens.", 
        None, None, ["images"], "Zoom")

    # --- 4. DATA MANAGEMENT ---
    add_card_to_deck(deck_name, 
        "How do you see **Performance Stats**?",
        "In the Library list, tap the **Menu Icon (⋮)** next to any deck and select **View Stats**.\n\nThis shows your study history and retention rates.",
        None, None, ["data"], "Kebab Menu")

    add_card_to_deck(deck_name, 
        "How do you **Import** decks?",
        "Open the **Main Menu (≡)** at the top-right of the Library and select **Import Deck**.\n\nWe support **CSV** files and **Anki (.apkg)** packages.",
        None, None, ["data"], "Hamburger Menu")

    add_card_to_deck(deck_name, 
        "How do you **Backup** your data?",
        "Open the **Main Menu (≡)** and select **Backup Data**.\n\nThis creates a full ZIP backup of all your decks and media.",
        None, None, ["data"], "Hamburger Menu")

    # --- 5. SETTINGS ---
    add_card_to_deck(deck_name, 
        "How do you toggle **Dark/Light Mode**?",
        "Click the **Sun/Moon** icon in the main toolbar at the top of the Library screen.",
        None, None, ["appearance"], "Toolbar")

    add_card_to_deck(deck_name, 
        "How do you turn **Sound Effects** On/Off?",
        "Click the **Speaker** icon in the main toolbar to mute app sounds (flip/grade effects).\n\n(Note: This does not mute audio attached to specific cards.)",
        None, None, ["settings"], "Toolbar")

    add_card_to_deck(deck_name, 
        "How do you change the **Font**?",
        "Open the **Main Menu (≡)** and select **Text Settings**.\n\nYou can adjust the font family and size for all cards to improve readability.",
        None, None, ["appearance"], "Hamburger Menu")
    return deck_name