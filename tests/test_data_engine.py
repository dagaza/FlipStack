"""Data tests. They run against a temporary folder, never your real data."""
import datetime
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
from random import Random
from unittest import mock
from xml.etree import ElementTree

from support import DATA_HOME, ROOT, DataTest, db, read, snapshot, write


class Decks(DataTest):
    def test_similar_names_are_separate_decks(self):
        ids = [self.make_deck(name, i) for i, name in enumerate(("C", "C#", "C++", "???", "a/b"))]
        self.assertEqual(self.deck_names(), ["C", "C#", "C++", "???", "a/b"])
        self.assertEqual([len(db.load_deck(i)) for i in ids], [0, 1, 2, 3, 4])

    def test_taken_names_get_a_number(self):
        for name in ("Spanish", "spanish", " Spanish ", ""): db.create_empty_deck(name)
        self.assertEqual(self.deck_names(), ["Spanish", "spanish 2", "Spanish 3", "Deck"])

    def test_import_never_touches_an_existing_deck(self):
        first = self.make_deck("Spanish", 5)
        self.assertTrue(db.import_csv(write(self.work + "/x.csv", "hola,hello"), "Spanish"))
        self.assertEqual(self.deck_names(), ["Spanish", "Spanish 2"])
        self.assertEqual(len(db.load_deck(first)), 5)

    def test_rename(self):
        a, b = self.make_deck("A"), self.make_deck("B")
        self.assertFalse(db.rename_deck(a, "b"))
        self.assertFalse(db.rename_deck(a, "  "))
        self.assertTrue(db.rename_deck(a, "a")) # Only the case changed
        self.assertEqual(self.deck_names(), ["a", "B"])

    def test_mastery(self):
        deck = self.make_deck(cards=4)
        cards = db.load_deck(deck)
        for card in cards[:2]: db.update_card_progress(card["id"], 3)
        db.edit_card(cards[1]["id"], "q", "a", suspended=True)
        self.assertEqual(db.get_deck(deck)["mastery"], 0.25)
        self.assertEqual(db.get_deck(db.create_empty_deck("Empty"))["mastery"], 0.0)

    def test_deleting_keeps_the_activity(self):
        deck = self.make_deck("A")
        db.update_card_progress(db.load_deck(deck)[0]["id"], 3)
        card_id = db.load_deck(deck)[0]["id"]
        db.delete_deck(deck)
        self.assertEqual(db.get_heatmap_data(), {datetime.date.today().isoformat(): 1})
        self.assertIsNone(db.get_deck(deck))
        self.assertEqual(db.load_deck(deck), [])
        self.assertFalse(db.update_card_progress(card_id, 3))  # A session that was still open
        self.assertEqual(sum(db.get_heatmap_data().values()), 1)

    def test_ids_are_never_reused(self):
        deck = self.make_deck()
        card_id = db.load_deck(deck)[0]["id"]
        db.delete_deck(deck)
        new = self.make_deck()
        self.assertNotEqual(new, deck)
        self.assertNotEqual(db.load_deck(new)[0]["id"], card_id)

    def test_tutorial_is_created_once(self):
        deck = db.create_tutorial_deck()
        count = len(db.load_deck(deck))
        self.assertGreater(count, 10)
        db.add_card_to_deck(deck, "mine", "x")
        self.assertEqual(db.create_tutorial_deck(), deck)
        self.assertEqual(len(db.load_deck(deck)), count + 1)
        self.assertEqual(db.get_deck(deck)["category"], "FlipStack Tutorial")


class Categories(DataTest):
    def test_life_cycle(self):
        for name in ("A", "B", "A", "Uncategorized"): db.add_category(name)
        self.assertEqual(db.get_categories(), ["Uncategorized", "A", "B"])
        deck = db.create_empty_deck("Deck", "A")
        self.assertFalse(db.rename_category("A", "B"))
        self.assertFalse(db.rename_category("A", "Uncategorized"))
        self.assertTrue(db.rename_category("A", "C"))
        self.assertEqual(db.get_deck(deck)["category"], "C")
        db.set_deck_category(deck, "B")
        self.assertEqual(db.get_deck(deck)["category"], "B")
        db.delete_category("B")
        self.assertEqual(db.get_deck(deck)["category"], "Uncategorized")
        self.assertEqual(db.get_categories(), ["Uncategorized", "C"])


class Cards(DataTest):
    def test_edit(self):
        image = write(self.work + "/cat.png", b"cat")
        deck = db.create_empty_deck("Deck")
        db.add_card_to_deck(deck, "q", "a", image, None, ["x", "y", "x"], "hint")
        card = db.load_deck(deck)[0]
        self.assertEqual((card["image"], card["tags"], card["hint"]), ("cat.png", ["x", "y", "x"], "hint"))
        db.edit_card(card["id"], "q2", "a2", card["image"], None, ["z"], True, None)
        card = db.load_deck(deck)[0]
        self.assertEqual((card["front"], card["image"], card["tags"], card["hint"], card["suspended"]),
                         ("q2", "cat.png", ["z"], "", True))
        db.edit_card(card["id"], "q2", "a2", None, write(self.work + "/a.oga", b"meow"))
        card = db.load_deck(deck)[0]
        self.assertEqual((card["image"], card["audio"], card["tags"]), (None, "a.oga", ["z"]))
        db.edit_card(12345, "x", "y")
        db.delete_card(card["id"])
        self.assertEqual(db.load_deck(deck), [])

    def test_search(self):
        deck = db.create_empty_deck("Animales")
        db.add_card_to_deck(deck, "ÑANDÚ", "bird 100%", None, None, ["Fauna"])
        db.add_card_to_deck(deck, "cat", "gato", None, None, ["fauna", "pets"])
        self.assertEqual([c["front"] for c in db.search_global("ñandú")["cards"]], ["ÑANDÚ"])
        self.assertEqual([c["front"] for c in db.search_global("0%")["cards"]], ["ÑANDÚ"])
        self.assertEqual(db.search_global("%")["cards"][0]["deck_name"], "Animales")
        self.assertEqual(db.search_global("FAUNA")["tags"], ["Fauna", "fauna"])
        self.assertEqual([d["id"] for d in db.search_global("animal")["decks"]], [deck])
        self.assertEqual(db.search_global("  "), {"decks": [], "cards": [], "tags": []})

    def test_cards_by_tag(self):
        a, b = self.make_deck("A", 0), self.make_deck("B", 0)
        db.add_card_to_deck(a, "1", "x", None, None, ["Fauna", "fauna"])
        db.add_card_to_deck(a, "2", "x", None, None, ["faunas"])
        db.add_card_to_deck(b, "3", "x", None, None, ["other", "FAUNA"])
        self.assertEqual([(c["front"], c["deck_name"]) for c in db.get_cards_by_tag("fauna")], [("1", "A"), ("3", "B")])
        self.assertEqual(set(db.get_cards_by_tag("fauna")[0]), set(db.search_global("1")["cards"][0]))
        self.assertEqual(db.get_cards_by_tag("missing"), [])


class Reviews(DataTest):
    def rate(self, *ratings):
        deck = self.make_deck()
        card_id = db.load_deck(deck)[0]["id"]
        results = [db.update_card_progress(card_id, r, "s", r == 2) for r in ratings]
        return deck, db.load_deck(deck)[0], results

    def test_scheduling(self):
        for ratings, bucket, days in (((3,), 1, 2), ((2,), 1, 2), ((1,), 0, 0), ((3, 3, 2), 2, 4), ((3, 3, 1), 0, 0)):
            with self.subTest(ratings):
                _, card, _ = self.rate(*ratings)
                due = datetime.date.today() + datetime.timedelta(days=days)
                self.assertEqual((card["bucket"], card["next_review"]), (bucket, due.isoformat()))

    def test_leech(self):
        _, card, results = self.rate(*[1] * 8)
        self.assertEqual(results, [False] * 7 + [True])
        self.assertTrue(card["suspended"])

    def test_history_says_which_card(self):
        deck, card, _ = self.rate(3, 2)
        history = db.get_deck_history(deck)
        self.assertEqual([(h["card_id"], h["rating"], h["session_id"], h["hint_used"]) for h in history],
                         [(card["id"], 3, "s", False), (card["id"], 2, "s", True)])

    def test_streak(self):
        today = datetime.date.today()
        for days_ago, before, after in ((0, 5, 5), (1, 5, 6), (2, 5, 1)):
            with db._conn:
                db._conn.executemany("INSERT OR REPLACE INTO app_state VALUES (?, ?)", [
                    ("streak", before), ("last_study_date", (today - datetime.timedelta(days=days_ago)).isoformat())])
            self.rate(3)
            self.assertEqual(db.load_stats(), {"streak": after, "last_study_date": today.isoformat()})

    def test_missed_days_end_the_streak(self):
        self.assertEqual(db.get_current_streak(), 0)
        for days_ago, shown in ((0, 5), (1, 5), (2, 0), (40, 0)):
            day = (datetime.date.today() - datetime.timedelta(days=days_ago)).isoformat()
            with db._conn: db._conn.executemany("INSERT OR REPLACE INTO app_state VALUES (?, ?)", [("streak", 5), ("last_study_date", day)])
            self.assertEqual(db.get_current_streak(), shown)

    def test_failed_save_changes_nothing(self):
        deck = self.make_deck()
        card = db.load_deck(deck)[0]
        with mock.patch.object(db, "_update_streak", side_effect=sqlite3.OperationalError("disk full")):
            with self.assertRaises(db.DatabaseError):
                db.update_card_progress(card["id"], 3)
        self.assertEqual(db.load_deck(deck), [card])
        self.assertEqual(db.get_deck_history(deck), [])


class CardText(DataTest):
    def test_styles(self):
        for text, markup in (
            ("**b** *i* ~~s~~", "<b>b</b> <i>i</i> <s>s</s>"),
            ("***both*** **a *b* c**", "<b><i>both</i></b> <b>a <i>b</i> c</b>"),
            ("**a *b** c*", "<b>a *b</b> c*"),
            ("2 * 3 * 4, f(*args, **kwargs)", "2 * 3 * 4, f(*args, **kwargs)"),
            ("# A *b*\n## C\n#d", '<span size="x-large" weight="bold">A <i>b</i></span>\n<span size="large" weight="bold">C</span>\n#d'),
            ("<b> & **<i>**", "&lt;b&gt; &amp; <b>&lt;i&gt;</b>"),
            ("*a\nb*", "*a\nb*"),
            ("", ""),
        ):
            self.assertEqual(db.format_text(text), markup)

    def test_code_is_shown_as_it_is(self):
        for text, code in (("`*args, **kwargs`", " *args, **kwargs "), ("```python\n# a\nx = 2**3**4 ~~\n```", " # a\nx = 2**3**4 ~~\n "),
                           ("```c++\nint *p, *q;```", " int *p, *q; "), ("**see `a*b*`**", " a*b* ")):
            self.assertIn(f">{code}</span>", db.format_text(text))

    def test_markup_is_always_valid(self):
        random = Random(1)
        parts = ["*", "**", "***", "~~", "`", "```", "# ", "\n", " ", "a", "&", "<", "'", "\0", "é"]
        for _ in range(3000):
            text = "".join(random.choice(parts) for _ in range(random.randint(1, 14)))
            ElementTree.fromstring(f"<markup>{db.format_text(text)}</markup>")
        db.format_text("*a " * 2000 + "**b" * 2000) # Doesn't fail on very long lines

class Settings(DataTest):
    def test_damaged_file_is_kept(self):
        write(db.SETTINGS_FILE, '{"theme": "da')
        self.assertEqual(db.load_settings(), {"sound_enabled": True})
        self.assertEqual(read(db.SETTINGS_FILE + ".damaged"), b'{"theme": "da')
        self.assertIn("settings.json is damaged", db.take_notices()[0])
        db.load_settings()
        self.assertEqual(db.take_notices(), [])

    def test_failed_save_keeps_the_old_file(self):
        db.save_settings({"theme": "dark"})
        os.chmod(db.SETTINGS_FILE, 0o600)
        with self.assertRaises(TypeError): db.save_settings({"a": 1, "b": object()})
        self.assertEqual(db.load_settings()["theme"], "dark")
        db.save_settings({"theme": "light"})
        self.assertEqual(stat.S_IMODE(os.stat(db.SETTINGS_FILE).st_mode), 0o600)
        self.assertEqual([f for f in os.listdir(db.BASE_DIR) if f.startswith(".saving")], [])


class OpeningTheLibrary(DataTest):
    def reopen(self, content=None):
        db.close_library()
        if content is not None: write(db.DB_FILE, content)
        db.open_library()

    def test_data_is_still_there(self):
        deck = self.make_deck("Deck", 3)
        self.reopen()
        self.assertEqual(len(db.load_deck(deck)), 3)

    def test_damaged_files(self):
        self.make_deck("Deck", 200)
        db.close_library()
        good = read(db.DB_FILE)
        for name, content in {"garbage": b"not a database" * 100, "empty": b"", "cut short": good[:len(good) // 2],
                              "overwritten": good[:4096] + b"\xff" * 8192 + good[12288:]}.items():
            with self.subTest(name):
                with self.assertRaises(db.LibraryError) as e: self.reopen(content)
                self.assertTrue(e.exception.is_damaged)
                self.assertEqual(read(db.DB_FILE), content) # Nothing was "repaired" or replaced

    def test_newer_version(self):
        db._conn.execute("PRAGMA user_version = 99")
        with self.assertRaises(db.LibraryError) as e: self.reopen()
        self.assertFalse(e.exception.is_damaged)
        self.assertIn("newer version", str(e.exception))

    @unittest.skipIf(os.geteuid() == 0, "root can read everything")
    def test_no_permission_is_not_damage(self):
        os.chmod(db.DB_FILE, 0)
        self.addCleanup(os.chmod, db.DB_FILE, 0o600)
        with self.assertRaises(db.LibraryError) as e: self.reopen()
        self.assertFalse(e.exception.is_damaged)


class BackupAndRestore(DataTest):
    def make_library(self):
        db.add_category("Biology")
        deck = db.create_empty_deck("Animals", "Biology")
        db.add_card_to_deck(deck, "cat", "gato", write(self.work + "/cat.png", b"cat picture"), None, ["pets"])
        db.update_card_progress(db.load_deck(deck)[0]["id"], 3)
        db.save_settings({"theme": "dark"})
        return deck

    def state(self):
        files = snapshot(db.BASE_DIR)
        del files["flipstack.db"]
        return db.dump_library(db._conn), files

    def test_round_trip(self):
        deck = self.make_library()
        before = self.state()
        backup = db.create_backup()
        with zipfile.ZipFile(backup) as z:
            self.assertEqual(sorted(z.namelist()), ["assets/cat.png", "flipstack-backup.json", "flipstack.db", "settings.json"])

        db.delete_deck(deck)
        os.remove(db.get_asset_path("cat.png"))
        self.make_deck("Added later")
        db.save_settings({"theme": "light"})

        self.assertTrue(db.restore_backup(backup))
        self.assertEqual(self.state(), before)
        self.make_deck("Still works")
        self.assertEqual(len(os.listdir(db.BACKUP_DIR)), 2) # Includes the safety backup

    def test_backups_in_the_same_second_are_kept(self):
        self.assertEqual(len({db.create_backup() for _ in range(3)}), 3)

    def test_bad_files_change_nothing(self):
        self.make_library()
        before = self.state()
        good = read(db.create_backup())
        def make(name, **entries):
            with zipfile.ZipFile(self.work + "/" + name, "w") as z:
                for entry, content in entries.items(): z.writestr(entry.replace("__", ".").replace("_", "-"), content)
            return self.work + "/" + name
        for path in (make("unrelated.zip", holiday__txt="hi"),
                     make("damaged.zip", flipstack_backup__json='{"version": 2}', flipstack__db="garbage"),
                     make("no-db.zip", flipstack_backup__json='{"version": 2}', settings__json="{}"),
                     make("newer.zip", flipstack_backup__json='{"version": 3}', flipstack__db="x"),
                     write(self.work + "/cut.zip", good[:len(good) // 2]),
                     self.work + "/missing.zip"):
            with self.subTest(path):
                self.assertFalse(db.restore_backup(path))
                self.assertEqual(self.state(), before)

    def test_failure_halfway_is_undone(self):
        deck = self.make_library()
        backup = db.create_backup()
        db.add_card_to_deck(deck, "added", "later")
        before = self.state()
        real_rename = os.rename
        def failing_rename(src, dst):
            if os.path.basename(dst) == "settings.json" and "/new/" in src: raise OSError("boom")
            real_rename(src, dst)
        with mock.patch.object(db.os, "rename", failing_rename):
            self.assertFalse(db.restore_backup(backup))
        self.assertEqual(self.state(), before)
        self.make_deck("Still works")

    def test_replacing_a_damaged_library(self):
        self.make_library()
        before = self.state()
        backup = db.create_backup()
        db.close_library()
        write(db.DB_FILE, b"garbage")
        write(db.DB_FILE + "-journal", b"leftover")
        with self.assertRaises(db.LibraryError): db.open_library()
        self.assertTrue(db.restore_backup(backup))
        self.assertEqual(read(db.DB_FILE + ".damaged"), b"garbage")
        os.remove(db.DB_FILE + ".damaged")
        self.assertEqual(self.state(), before)

    def test_unfinished_write_does_not_leak_into_the_restored_library(self):
        # After a crash, SQLite uses the leftover journal to undo the unfinished write.
        # Next to a different database, that would overwrite good pages with old ones.
        deck = self.make_deck("Deck", 300)
        backup = db.create_backup()
        for _ in range(20): db.add_card_to_deck(deck, "later " * 500, "x")
        db._conn.execute("PRAGMA cache_size = 1")
        db._conn.execute("UPDATE cards SET front = 'unfinished ' || front")
        journal = read(db.DB_FILE + "-journal")
        self.assertGreater(len(journal), 4096)
        db.close_library()
        write(db.DB_FILE, b"garbage")
        write(db.DB_FILE + "-journal", journal)

        self.assertTrue(db.restore_backup(backup))
        db.close_library()
        db.open_library()
        self.assertEqual([c["front"] for c in db.load_deck(deck)], [f"q{i}" for i in range(300)])

    def test_entries_outside_the_data_folder_are_ignored(self):
        with zipfile.ZipFile(db.create_backup(), "a") as z:
            z.writestr("../escaped.json", "x")
            z.writestr("assets/../../escaped.json", "x")
            path = z.filename
        self.assertTrue(db.restore_backup(path))
        self.assertFalse(os.path.exists(os.path.join(DATA_HOME, "escaped.json")))


class Export(DataTest):
    def test_json(self):
        deck = db.create_empty_deck("Deck")
        db.add_card_to_deck(deck, "q", "ñ", None, None, ["t"], "h")
        self.assertTrue(db.export_deck_to_json(deck, self.work + "/x.json"))
        card = json.loads(read(self.work + "/x.json"))[0]
        self.assertEqual(card, {"id": str(db.load_deck(deck)[0]["id"]), "front": "q", "back": "ñ", "image": None,
                                "audio": None, "tags": ["t"], "hint": "h", "bucket": 0, "next_review": None,
                                "miss_streak": 0, "suspended": False})
        self.assertFalse(db.export_deck_to_json(deck, self.work + "/missing/x.json"))


class Packaging(unittest.TestCase):
    def test_versions_match(self):
        version = read(os.path.join(ROOT, "pyproject.toml")).decode().split('version = "')[1].split('"')[0]
        releases = ElementTree.fromstring(read(os.path.join(ROOT, "io.github.dagaza.FlipStack.metainfo.xml"))).find("releases")
        self.assertEqual(releases[0].get("version"), version)

    def test_every_module_is_installed(self):
        # A module missing from this list would make the AppImage crash at startup
        config = read(os.path.join(ROOT, "pyproject.toml")).decode()
        listed = json.loads(config.split("py-modules = ")[1].split("\n")[0])
        self.assertEqual(sorted(listed), sorted(f[:-3] for f in os.listdir(ROOT) if f.endswith(".py")))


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
        for module in ("data_engine.py", "old_library.py"): shutil.copy(os.path.join(ROOT, module), self.app)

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
        cat, dog, other = db.load_deck(db.get_decks()[0]["id"])
        self.assertEqual(read(db.get_asset_path(cat["image"])), b"them")
        self.assertEqual(read(db.get_asset_path(dog["image"])), b"dog!")
        self.assertIsNone(other["image"])

    def test_current_anki_with_support_for_older_versions(self):
        # Such packages have a placeholder in .anki2 and the real cards in .anki21
        path = self.make_apkg([("q", "a")], {}, {"collection.anki2": "placeholder"}, "collection.anki21")
        self.assertTrue(db.import_anki_apkg(path, "deck"))
        self.assertEqual(db.load_deck(db.get_decks()[0]["id"])[0]["front"], "q")

    def test_compressed_format_is_reported(self):
        path = self.make_apkg([("Please update", "")], {}, {"collection.anki21b": "compressed"})
        with self.assertRaises(db.UnsupportedAnkiFormat):
            db.import_anki_apkg(path, "deck")
        self.assertEqual(db.get_decks(), [])


class CsvImport(DataTest):
    def imported(self, content):
        path = write(os.path.join(self.work, "x.csv"), content)
        if not db.import_csv(path, "imported"): return None
        deck_id = db.get_decks()[-1]["id"]
        cards = [(c["front"], c["back"]) for c in db.load_deck(deck_id)]
        db.delete_deck(deck_id)
        return cards

    def test_reads_its_own_export(self):
        cards = [("Hello, world", "line 1\nline 2; more"), ('say "hi"', "a\tb"), ("ñandú", "日本語"), ("1,5", "x")]
        deck_id = db.create_empty_deck("Original")
        for front, back in cards: db.add_card_to_deck(deck_id, front, back)
        path = os.path.join(self.work, "export.csv")
        self.assertTrue(db.export_deck_to_csv(deck_id, path))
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

    def test_stray_quotes_do_not_swallow_the_file(self):
        self.assertEqual(self.imported('"unclosed,a\nb,c\n"d" e,f\n'), [("unclosed", "a"), ("b", "c"), ('d" e', "f")])

    def test_encodings(self):
        self.assertEqual(self.imported("\ufeffaño,year".encode("utf-8")), [("año", "year")])
        self.assertEqual(self.imported("año,year".encode("latin-1")), [("año", "year")])

    def test_file_without_cards(self):
        for content in ("", "just text\n", "front only,\n"):
            self.assertIsNone(self.imported(content))
        self.assertEqual(db.get_decks(), [])


if __name__ == "__main__":
    unittest.main()
