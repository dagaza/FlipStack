"""Data-safety tests. They run against a temporary folder, never your real data."""
import json
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

from support import DATA_HOME, ROOT, DataTest, db


def write(path, content):
    with open(path, "wb" if isinstance(content, bytes) else "w") as f:
        f.write(content)
    return path


def read(path):
    with open(path, "rb") as f:
        return f.read()


def deck_path(fname):
    return os.path.join(db.DATA_DIR, fname)


class ExistingDecksAreNeverOverwritten(DataTest):
    def test_names_that_map_to_the_same_file(self):
        first = self.make_deck("C", 3)
        second = db.create_empty_deck("C#")
        self.assertNotEqual(first, second)
        self.assertEqual(len(db.load_deck(first)), 3)

    def test_csv_import(self):
        first = self.make_deck("Spanish", 5)
        path = write(os.path.join(self.work, "spanish.csv"), "hola,hello\n")
        self.assertTrue(db.import_csv(path, "spanish"))
        self.assertEqual(len(db.load_deck(first)), 5)
        self.assertEqual(len(db.get_all_decks()), 2)

    def test_name_without_usable_characters(self):
        self.assertEqual(db.create_empty_deck("???"), "deck.json")

    def test_tutorial_is_created_once(self):
        fname = db.create_tutorial_deck()
        count = len(db.load_deck(fname))
        db.add_card_to_deck(fname, "mine", "x")
        self.assertEqual(db.create_tutorial_deck(), fname)
        self.assertEqual(len(db.load_deck(fname)), count + 1)
        self.assertEqual(db.get_all_decks(), [fname])


class DamagedFiles(DataTest):
    def test_damaged_deck_survives_the_next_save(self):
        fname = self.make_deck(cards=20)
        damaged = read(deck_path(fname))[:-20]
        write(deck_path(fname), damaged)
        db.add_card_to_deck(fname, "new", "card")
        self.assertEqual(read(deck_path(fname) + ".damaged"), damaged)
        self.assertEqual(len(db.load_deck(fname)), 1)
        self.assertEqual(db.get_all_decks(), [fname])

    def test_damaged_history_survives_a_review(self):
        write(db.HISTORY_FILE, '[{"deck": "x"')
        db.log_review("x", 3)
        self.assertEqual(read(db.HISTORY_FILE + ".damaged"), b'[{"deck": "x"')

    def test_each_damaged_version_is_kept_once(self):
        fname = self.make_deck()
        for content in ("[1", "[1", "[2"):
            write(deck_path(fname), content)
            db.load_deck(fname)
        self.assertEqual(read(deck_path(fname) + ".damaged"), b"[1")
        self.assertEqual(read(deck_path(fname) + ".damaged2"), b"[2")
        self.assertEqual(db.take_damaged_file_names(), [fname])
        self.assertEqual(db.take_damaged_file_names(), [])

    def test_failed_save_keeps_the_old_file(self):
        fname = self.make_deck(cards=3)
        before = read(deck_path(fname))
        with self.assertRaises(TypeError):
            db.save_deck(fname, [{"front": "ok"}, {"front": object()}])
        with mock.patch.object(db.os, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                db.save_deck(fname, [])
        self.assertEqual(read(deck_path(fname)), before)
        self.assertEqual(os.listdir(db.DATA_DIR), [fname])

    @unittest.skipIf(os.geteuid() == 0, "root can read everything")
    def test_unreadable_deck_is_not_replaced(self):
        fname = self.make_deck(cards=3)
        os.chmod(deck_path(fname), 0)
        self.assertEqual(db.load_deck(fname), [])
        with self.assertRaises(PermissionError):
            db.add_card_to_deck(fname, "q", "a")
        os.chmod(deck_path(fname), 0o644)
        self.assertEqual(len(db.load_deck(fname)), 3)

    def test_saving_keeps_file_permissions(self):
        fname = self.make_deck()
        os.chmod(deck_path(fname), 0o600)
        db.add_card_to_deck(fname, "q", "a")
        self.assertEqual(stat.S_IMODE(os.stat(deck_path(fname)).st_mode), 0o600)


class BackupAndRestore(DataTest):
    def make_library(self):
        img = write(os.path.join(self.work, "cat.png"), b"cat picture")
        fname = db.create_empty_deck("Animals", "Biology")
        db.add_category("Biology")
        db.add_card_to_deck(fname, "cat", "gato", img)
        db.update_card_progress(fname, db.load_deck(fname)[0]["id"], 3)
        db.save_settings({"theme": "dark"})
        return fname

    def snapshot(self):
        return {os.path.relpath(os.path.join(d, f), db.BASE_DIR): read(os.path.join(d, f))
                for d, _, files in os.walk(db.BASE_DIR) if d != db.BACKUP_DIR for f in files}

    def test_round_trip(self):
        fname = self.make_library()
        before = self.snapshot()
        self.assertIn("assets/cat.png", before)
        backup = db.create_backup()

        db.delete_deck(fname)
        os.remove(db.get_asset_path("cat.png"))
        self.make_deck("Added later")
        db.save_settings({"theme": "light"})

        self.assertTrue(db.restore_backup(backup))
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(len(os.listdir(db.BACKUP_DIR)), 2) # Includes the safety backup

    def test_backups_in_the_same_second_are_kept(self):
        self.make_deck()
        self.assertEqual(len({db.create_backup() for _ in range(3)}), 3)

    def test_old_decks_only_backup(self):
        old_zip = os.path.join(self.work, "old.zip")
        with zipfile.ZipFile(old_zip, "w") as z:
            z.writestr("home/me/FlipStack/user_data/decks/", "")
            z.writestr("home/me/FlipStack/user_data/decks/old.json", '[{"id": "1", "front": "q", "back": "a"}]')
        other = self.make_deck("Other")
        self.assertTrue(db.restore_backup(old_zip))
        self.assertEqual(len(db.load_deck("old.json")), 1)
        self.assertEqual(len(db.load_deck(other)), 1)

    def test_bad_files_change_nothing(self):
        self.make_library()
        before = self.snapshot()
        good = read(db.create_backup())
        unrelated = os.path.join(self.work, "unrelated.zip")
        with zipfile.ZipFile(unrelated, "w") as z:
            z.writestr("holiday.txt", "hi")
        for path in (unrelated,
                     write(os.path.join(self.work, "cut.zip"), good[:len(good) // 2]),
                     os.path.join(self.work, "missing.zip")):
            self.assertFalse(db.restore_backup(path))
            self.assertEqual(self.snapshot(), before)

    def test_failure_halfway_is_undone(self):
        fname = self.make_library()
        backup = db.create_backup()
        db.add_card_to_deck(fname, "added", "later")
        before = self.snapshot()
        real_rename = os.rename
        def failing_rename(src, dst):
            if os.path.basename(dst) == "history.json" and "/new/" in src: raise OSError("boom")
            real_rename(src, dst)
        with mock.patch.object(db.os, "rename", failing_rename):
            self.assertFalse(db.restore_backup(backup))
        self.assertEqual(self.snapshot(), before)

    def test_entries_outside_the_data_folder_are_ignored(self):
        evil = os.path.join(self.work, "evil.zip")
        with zipfile.ZipFile(evil, "w") as z:
            z.writestr(db.BACKUP_MANIFEST, "{}")
            z.writestr("decks/ok.json", "[]")
            z.writestr("../escaped.json", "x")
            z.writestr("decks/../../escaped.json", "x")
        self.assertTrue(db.restore_backup(evil))
        self.assertFalse(os.path.exists(os.path.join(DATA_HOME, "escaped.json")))
        self.assertEqual(db.get_all_decks(), ["ok.json"])


class StorageLocation(unittest.TestCase):
    def location(self, folder, **env):
        out = subprocess.run([sys.executable, "-B", "-c", "import data_engine; print(data_engine.BASE_DIR)"],
                             cwd="/", env={"PYTHONPATH": folder, "HOME": self.home, **env},
                             capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout.strip()

    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="flipstack-home-")
        self.app = tempfile.mkdtemp(prefix="flipstack-app-")
        self.addCleanup(shutil.rmtree, self.home)
        self.addCleanup(shutil.rmtree, self.app)
        shutil.copy(os.path.join(ROOT, "data_engine.py"), self.app)

    @unittest.skipIf(os.geteuid() == 0, "root can write everywhere")
    def test_read_only_install_uses_the_home_folder(self):
        os.chmod(self.app, 0o555)
        self.addCleanup(os.chmod, self.app, 0o755)
        self.assertEqual(self.location(self.app), os.path.join(self.home, ".local/share/flipstack"))

    def test_source_checkout_uses_user_data(self):
        self.assertEqual(self.location(self.app), os.path.join(self.app, "user_data"))

    def test_flatpak(self):
        self.assertEqual(self.location(self.app, FLATPAK_ID="x", XDG_DATA_HOME=self.home + "/data"),
                         os.path.join(self.home, "data/flipstack"))


class RenameDeck(DataTest):
    def test_moves_category_and_history(self):
        fname = self.make_deck("Old")
        db.set_deck_category(fname, "Biology")
        db.log_review(fname, 3)
        new = db.rename_deck(fname, "New")
        self.assertEqual(db.get_all_decks(), [new])
        self.assertEqual(db.get_deck_category(new), "Biology")
        self.assertEqual(len(db.get_deck_history(new)), 1)

    def test_refuses_taken_or_unusable_names(self):
        a, b = self.make_deck("A", 1), self.make_deck("B", 2)
        self.assertIsNone(db.rename_deck(a, "B"))
        self.assertIsNone(db.rename_deck(a, "???"))
        self.assertEqual((len(db.load_deck(a)), len(db.load_deck(b))), (1, 2))

    def test_open_session_does_not_bring_the_old_deck_back(self):
        fname = self.make_deck("Old")
        card_id = db.load_deck(fname)[0]["id"]
        new = db.rename_deck(fname, "New")
        db.update_card_progress(fname, card_id, 3)
        db.edit_card(fname, card_id, "x", "y")
        db.delete_card(fname, card_id)
        self.assertEqual(db.get_all_decks(), [new])


class AnkiImport(DataTest):
    def make_apkg(self, notes, media, files, collection="collection.anki2"):
        db_file = os.path.join(self.work, collection)
        conn = sqlite3.connect(db_file)
        conn.execute("CREATE TABLE notes (flds TEXT)")
        conn.executemany("INSERT INTO notes VALUES (?)", [("\x1f".join(n),) for n in notes])
        conn.commit(); conn.close()
        path = os.path.join(self.work, "deck.apkg")
        with zipfile.ZipFile(path, "w") as z:
            z.write(db_file, collection)
            z.writestr("media", json.dumps(media))
            for name, content in files.items(): z.writestr(name, content)
        return path

    def test_media_cannot_escape_the_assets_folder(self):
        absolute = os.path.join(self.work, "absolute.txt")
        path = self.make_apkg([("q", "a")],
                              {"0": "../../escaped.txt", "1": absolute, "2": "..", "../../3": "x.txt", "4": 5},
                              {"0": "bad", "1": "bad", "2": "bad", "4": "bad"})
        self.assertTrue(db.import_anki_apkg(path, "deck"))
        self.assertFalse(os.path.exists(os.path.join(DATA_HOME, "escaped.txt")))
        self.assertFalse(os.path.exists(absolute))
        self.assertEqual(sorted(os.listdir(db.ASSETS_DIR)), ["absolute.txt", "escaped.txt"])

    def test_media_does_not_replace_existing_files(self):
        write(os.path.join(db.ASSETS_DIR, "cat.png"), b"mine")
        path = self.make_apkg([('<img src="cat.png">cat', "gato"), ('<img src="my%20dog.png">dog', "perro"),
                               ('<img src="/etc/hostname">x', "y")],
                              {"0": "cat.png", "1": "my dog.png"}, {"0": b"them", "1": b"dog!"})
        self.assertTrue(db.import_anki_apkg(path, "deck"))
        self.assertEqual(read(db.get_asset_path("cat.png")), b"mine")
        cat, dog, other = db.load_deck("deck.json")
        self.assertEqual(read(db.get_asset_path(cat["image"])), b"them")
        self.assertEqual(read(db.get_asset_path(dog["image"])), b"dog!")
        self.assertIsNone(other["image"])

    def test_current_anki_with_support_for_older_versions(self):
        # Such packages have a placeholder in .anki2 and the real cards in .anki21
        path = self.make_apkg([("q", "a")], {}, {"collection.anki2": "placeholder"}, "collection.anki21")
        self.assertTrue(db.import_anki_apkg(path, "deck"))
        self.assertEqual(db.load_deck("deck.json")[0]["front"], "q")

    def test_compressed_format_is_reported(self):
        path = self.make_apkg([("Please update", "")], {}, {"collection.anki21b": "compressed"})
        with self.assertRaises(db.UnsupportedAnkiFormat):
            db.import_anki_apkg(path, "deck")
        self.assertEqual(db.get_all_decks(), [])


class CsvImport(DataTest):
    def imported(self, content):
        path = write(os.path.join(self.work, "x.csv"), content)
        if not db.import_csv(path, "imported"): return None
        return [(c["front"], c["back"]) for c in db.load_deck("imported.json")]

    def test_reads_its_own_export(self):
        cards = [("Hello, world", "line 1\nline 2; more"), ('say "hi"', "a\tb"), ("ñandú", "日本語"), ("1,5", "x")]
        fname = db.create_empty_deck("Original")
        for front, back in cards: db.add_card_to_deck(fname, front, back)
        path = os.path.join(self.work, "export.csv")
        self.assertTrue(db.export_deck_to_csv(fname, path))
        self.assertEqual(self.imported(read(path)), cards)

    def test_delimiters(self):
        for content, expected in {
            "a,b\nc,d\n": [("a", "b"), ("c", "d")],
            "Hello, you;Hola, tu\nbye;adios\n": [("Hello, you", "Hola, tu"), ("bye", "adios")],
            "Hello, you;Hola\n": [("Hello, you", "Hola")],
            "Hello, you\tHola, tu\r\nbye\tadios\r\n": [("Hello, you", "Hola, tu"), ("bye", "adios")],
            "front,back,tags\nq; r,a,t\n": [("front", "back"), ("q; r", "a")],
        }.items():
            with self.subTest(content):
                self.assertEqual(self.imported(content), expected)
                db.delete_deck("imported.json")

    def test_stray_quotes_do_not_swallow_the_file(self):
        self.assertEqual(self.imported('"unclosed,a\nb,c\n"d" e,f\n'), [("unclosed", "a"), ("b", "c"), ('d" e', "f")])

    def test_encodings(self):
        self.assertEqual(self.imported("\ufeffaño,year".encode("utf-8")), [("año", "year")])
        db.delete_deck("imported.json")
        self.assertEqual(self.imported("año,year".encode("latin-1")), [("año", "year")])

    def test_file_without_cards(self):
        for content in ("", "just text\n", "front only,\n"):
            self.assertIsNone(self.imported(content))
        self.assertEqual(db.get_all_decks(), [])


if __name__ == "__main__":
    unittest.main()
