"""
Reads the JSON files FlipStack used before it had a database.

Only needed to convert an old library, or an old backup, into the database.
Nothing here ever changes the old files.
"""
import json
import os
import shutil

DECKS_FOLDER = "decks"
FILES = ["categories.json", "deck_meta.json", "history.json", "stats.json", "deck_colors.json"]


def exists(base_dir):
    """True if there is anything to convert in this folder."""
    folder = os.path.join(base_dir, DECKS_FOLDER)
    return any(os.path.exists(os.path.join(base_dir, f)) for f in FILES) or \
        (os.path.isdir(folder) and any(f.endswith(".json") for f in os.listdir(folder)))


def move_aside(base_dir, folder_name):
    """Moves the old files into base_dir/folder_name. Safe to repeat if it was interrupted."""
    target = os.path.join(base_dir, folder_name)
    os.makedirs(target, exist_ok=True)
    for name in os.listdir(base_dir):
        # Includes copies of damaged files, such as 'history.json.damaged'
        if name == DECKS_FOLDER or any(name == f or name.startswith(f + ".damaged") for f in FILES):
            source, destination = os.path.join(base_dir, name), os.path.join(target, name)
            if not os.path.exists(destination): shutil.move(source, destination)


def display_name(filename):
    """The deck name the app used to show for a file."""
    return filename[:-len(".json")].replace("_", " ").title().strip() or "Deck"


def unique_name(name, taken):
    """Adds a number if the name is in `taken` (a set of casefolded names)."""
    candidate, n = name, 1
    while candidate.casefold() in taken:
        n += 1
        candidate = f"{name} {n}"
    return candidate


def read(base_dir):
    """
    Returns the whole library in the same form as data_engine.dump_library(), plus:
      'problems': messages about anything that couldn't be read
    Damaged files are reported and skipped. Other errors (e.g. no permission) are
    raised, because then the data is fine and we just can't see it.
    """
    problems = []

    def load(relative_path, expected_type):
        try:
            with open(os.path.join(base_dir, relative_path), "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, expected_type): return data
        except FileNotFoundError:
            return expected_type()
        except (ValueError, RecursionError): # Invalid JSON or invalid UTF-8
            pass
        problems.append(f"{os.path.basename(relative_path)} is damaged and couldn't be read.")
        return None

    meta = load("deck_meta.json", dict) or {}
    categories = load("categories.json", list)
    if categories is None: categories = list(meta.values()) # Rebuild the list from its decks
    names = {}
    for c in categories:
        if _text(c).strip() and _text(c) != "Uncategorized": names.setdefault(_text(c), None)
    categories = list(names)

    decks, names_by_file, taken = [], {}, set()
    folder = os.path.join(base_dir, DECKS_FOLDER)
    for filename in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
        if not filename.endswith(".json"): continue
        cards = load(os.path.join(DECKS_FOLDER, filename), list)
        if cards is None: continue
        readable = [c for c in cards if isinstance(c, dict)]
        if len(readable) != len(cards):
            problems.append(f"{len(cards) - len(readable)} unreadable cards in {filename} were skipped.")
        name = unique_name(display_name(_text(filename)), taken)
        taken.add(name.casefold())
        names_by_file[filename] = name
        category = _text(meta.get(filename))
        decks.append({"name": name, "category": category if category in names else None,
                      "cards": [_card(c) for c in readable]})

    reviews, skipped = [], 0
    for entry in load("history.json", list) or []:
        if not isinstance(entry, dict) or entry.get("rating") not in (1, 2, 3):
            skipped += 1
            continue
        when = entry.get("timestamp") or (f"{entry['date']}T12:00:00" if entry.get("date") else None)
        reviews.append({
            # Old reviews don't say which card they were for
            "deck": names_by_file.get(entry.get("deck")) if isinstance(entry.get("deck"), str) else None,
            "timestamp": _text(when) or None, "rating": int(entry["rating"]),
            "session_id": _text(entry.get("session_id")) or None, "hint_used": bool(entry.get("hint_used"))})
    if skipped: problems.append(f"{skipped} unreadable entries in history.json were skipped.")

    stats = load("stats.json", dict) or {}
    return {"categories": categories, "decks": decks, "reviews": reviews,
            "streak": _number(stats.get("streak")), "last_study_date": _text(stats.get("last_study_date")) or None,
            "problems": problems}


def _card(c):
    tags = c.get("tags")
    return {"front": _text(c.get("front")), "back": _text(c.get("back")), "hint": _text(c.get("hint")),
            "image": _text(c.get("image")) or None, "audio": _text(c.get("audio")) or None,
            "tags": [_text(t) for t in tags] if isinstance(tags, list) else [],
            "bucket": _number(c.get("bucket")), "next_review": _text(c.get("next_review")) or None,
            "miss_streak": _number(c.get("miss_streak")), "suspended": bool(c.get("suspended"))}


def _text(value):
    if value is None: return ""
    return str(value).encode("utf-8", "replace").decode("utf-8") # Broken emoji can't be stored


def _number(value):
    return value if isinstance(value, int) and 0 <= value < 2**31 else 0
