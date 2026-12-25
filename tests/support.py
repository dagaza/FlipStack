"""Loads the app's modules against a temporary folder, so tests never touch real data."""
import atexit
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
        shutil.rmtree(db.BASE_DIR, ignore_errors=True)
        for d in (db.DATA_DIR, db.ASSETS_DIR, db.BACKUP_DIR):
            os.makedirs(d)
        db._damaged_files.clear()
        self.work = tempfile.mkdtemp(prefix="flipstack-work-")
        self.addCleanup(shutil.rmtree, self.work)

    def make_deck(self, name="Deck", cards=1):
        fname = db.create_empty_deck(name)
        for i in range(cards):
            db.add_card_to_deck(fname, f"q{i}", f"a{i}")
        return fname
