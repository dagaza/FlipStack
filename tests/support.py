"""Loads the app's modules against a temporary folder, so tests never touch real data."""
import atexit
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

DATA_HOME = tempfile.mkdtemp(prefix="flipstack-tests-")
atexit.register(shutil.rmtree, DATA_HOME, ignore_errors=True)
with mock.patch.dict(os.environ, {"XDG_DATA_HOME": DATA_HOME}):
    import data_engine as db


class DataTest(unittest.TestCase):
    """Starts every test with an empty library."""

    def setUp(self):
        assert db.BASE_DIR.startswith(DATA_HOME), db.BASE_DIR
        self.reset_folder()
        db.open_library()
        self.addCleanup(db.close_library)
        self.work = tempfile.mkdtemp(prefix="flipstack-work-")
        self.addCleanup(shutil.rmtree, self.work)

    def reset_folder(self):
        db.close_library()
        db.take_notices()
        shutil.rmtree(db.BASE_DIR, ignore_errors=True)
        for d in (db.ASSETS_DIR, db.BACKUP_DIR):
            os.makedirs(d)

    def make_deck(self, name="Deck", cards=1):
        deck_id = db.create_empty_deck(name)
        with db._conn: # All at once: saving cards one by one is slow on a busy disk
            db._insert_cards(db._conn, deck_id, [db._new_card(f"q{i}", f"a{i}") for i in range(cards)])
        return deck_id

    def deck_names(self):
        return [d["name"] for d in db.get_decks()]


def write(path, content):
    """Writes text, bytes, or (anything else) JSON."""
    if not isinstance(content, (str, bytes)): content = json.dumps(content)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(content if isinstance(content, bytes) else content.encode("utf-8"))
    return path


def read(path):
    with open(path, "rb") as f:
        return f.read()


def snapshot(folder):
    """{relative path: content} of everything in a folder, except backups."""
    return {os.path.relpath(os.path.join(d, f), folder): read(os.path.join(d, f))
            for d, _, files in os.walk(folder) if os.path.basename(d) != "backups" for f in files}
