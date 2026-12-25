"""Converting libraries and backups made before FlipStack had a database."""
import json
import os
import shutil
import unittest
import zipfile
from unittest import mock

import old_library
from support import DataTest, db, read, snapshot, write

CARD = {"id": "1.5", "front": "q", "back": "a", "image": None, "audio": None, "tags": [], "hint": "",
        "bucket": 0, "next_review": None, "miss_streak": 0, "suspended": False}
CAT = {**CARD, "id": "2.5", "front": "**cat** 🐈", "image": "cat.png", "tags": ["b", "a", "b"], "hint": "meow",
       "bucket": 3, "next_review": "2026-03-01", "miss_streak": 2, "suspended": True}
FILES = {
    "decks/spanish_verbs.json": [CARD, CAT],
    "decks/日本語.json": [{"id": "3", "front": "minimal", "back": "imported"}],
    "decks/empty.json": [],
    "deck_meta.json": {"spanish_verbs.json": "Languages", "日本語.json": "Deleted category", "gone.json": "Languages"},
    "categories.json": ["Uncategorized", "Languages", "Unused"],
    "history.json": [
        {"timestamp": "2026-02-01T10:00:00", "deck": "spanish_verbs.json", "rating": 3, "session_id": "s", "hint_used": True},
        {"date": "2026-02-02", "deck": "spanish_verbs.json", "rating": 1},
        {"timestamp": "2026-02-03T10:00:00", "deck": "gone.json", "rating": 2, "session_id": None, "hint_used": False}],
    "stats.json": {"streak": 7, "last_study_date": "2026-02-03"},
    "settings.json": {"first_run": False, "theme": "dark"},
    "assets/cat.png": b"cat picture",
}


class ConversionTest(DataTest):
    def setUp(self):
        super().setUp()
        self.reset_folder()

    def write_old_library(self, **changes):
        for name, content in {**FILES, **changes}.items():
            write(os.path.join(db.BASE_DIR, name), content)
        return snapshot(db.BASE_DIR)

    def cards(self, name):
        deck_id = next(d["id"] for d in db.get_decks() if d["name"] == name)
        return [{k: v for k, v in c.items() if k != "id"} for c in db.load_deck(deck_id)]

    def check_library(self):
        self.assertEqual([(d["name"], d["category"]) for d in db.get_decks()],
                         [("Empty", "Uncategorized"), ("Spanish Verbs", "Languages"), ("日本語", "Uncategorized")])
        self.assertEqual(self.cards("Spanish Verbs"), [{k: v for k, v in c.items() if k != "id"} for c in (CARD, CAT)])
        self.assertEqual(self.cards("日本語")[0]["front"], "minimal")
        self.assertEqual(db.get_categories(), ["Uncategorized", "Languages", "Unused"])
        self.assertEqual(db.get_heatmap_data(), {"2026-02-01": 1, "2026-02-02": 1, "2026-02-03": 1})
        self.assertEqual([(h["timestamp"], h["rating"], h["session_id"], h["hint_used"], h["card_id"])
                          for h in db.get_deck_history(db.get_decks()[1]["id"])],
                         [("2026-02-01T10:00:00", 3, "s", True, None), ("2026-02-02T12:00:00", 1, None, False, None)])
        self.assertEqual(db.load_stats(), {"streak": 7, "last_study_date": "2026-02-03"})
        self.assertEqual(db.load_settings()["theme"], "dark")


class Conversion(ConversionTest):
    def test_everything_arrives_and_nothing_is_deleted(self):
        before = self.write_old_library()
        db.open_library()
        self.check_library()
        self.assertEqual(db.take_notices(), [])

        after = snapshot(db.BASE_DIR)
        del after["flipstack.db"]
        self.assertEqual({k.replace("before-sqlite/", ""): v for k, v in after.items()}, before)
        self.assertEqual(sorted(os.listdir(db.BASE_DIR)),
                         ["assets", "backups", "before-sqlite", "flipstack.db", "settings.json"])

        backup, = os.listdir(db.BACKUP_DIR)
        with zipfile.ZipFile(os.path.join(db.BACKUP_DIR, backup)) as z:
            self.assertEqual({n: z.read(n) for n in z.namelist() if n != db.BACKUP_MANIFEST}, before)

    def test_happens_only_once(self):
        self.write_old_library()
        db.open_library()
        self.make_deck("New")
        db.close_library()
        db.open_library()
        self.assertEqual(len(db.get_decks()), 4)
        self.assertEqual(len(os.listdir(db.BACKUP_DIR)), 1)

    def test_undoing_and_converting_again(self):
        self.write_old_library()
        db.open_library()
        db.close_library()
        os.remove(db.DB_FILE)
        for name in os.listdir(db.BASE_DIR + "/before-sqlite"):
            shutil.move(f"{db.BASE_DIR}/before-sqlite/{name}", db.BASE_DIR)
        db.open_library()
        self.check_library()
        self.assertTrue(os.path.exists(db.BASE_DIR + "/before-sqlite-2/decks/empty.json"))

    def test_damaged_files_do_not_block_the_rest(self):
        self.write_old_library(**{"decks/broken.json": '[{"front": "q"', "decks/wrong.json": {"not": "a list"},
                                  "decks/binary.json": b"\xff\xfe\x00", "decks/partly.json": [CARD, "junk", None],
                                  "history.json": FILES["history.json"] + ["junk", {"rating": "x"}]})
        db.open_library()
        notices = "\n".join(db.take_notices())
        for expected in ("broken.json is damaged", "wrong.json is damaged", "binary.json is damaged",
                         "2 unreadable cards in partly.json", "2 unreadable entries in history.json"):
            self.assertIn(expected, notices)
        self.assertEqual(self.deck_names(), ["Empty", "Partly", "Spanish Verbs", "日本語"])
        self.assertEqual(len(self.cards("Partly")), 1)
        self.assertEqual(sum(db.get_heatmap_data().values()), 3)
        self.assertEqual(read(db.BASE_DIR + "/before-sqlite/decks/broken.json"), b'[{"front": "q"')

    def test_damaged_category_list_is_rebuilt(self):
        self.write_old_library(**{"categories.json": "[", "history.json": "["})
        db.open_library()
        self.assertEqual(db.get_categories(), ["Uncategorized", "Languages", "Deleted category"])
        self.assertEqual(db.get_decks()[1]["category"], "Languages")

    def test_odd_values(self):
        self.write_old_library(**{
            "decks/odd.json": [{"front": 5, "back": None, "tags": "x", "bucket": -1, "miss_streak": "2", "image": ""},
                               {"front": "\ud83d", "back": "nul\0", "tags": [1], "bucket": 10**30}],
            "decks/Odd.json": [CARD], "decks/.json": [CARD], "categories.json": ["A", "A", "", None, "Uncategorized"]})
        db.open_library()
        self.assertEqual(self.deck_names(), ["Deck", "Odd", "Empty", "Odd 2", "Spanish Verbs", "日本語"])
        self.assertEqual([(c["front"], c["back"], c["tags"], c["bucket"], c["image"]) for c in self.cards("Odd 2")],
                         [("5", "", [], 0, None), ("?", "nul\0", ["1"], 0, None)])
        self.assertEqual(db.get_categories(), ["Uncategorized", "A"])


class InterruptedConversion(ConversionTest):
    def fails(self):
        with self.assertRaises(db.LibraryError) as e: db.open_library()
        self.assertFalse(e.exception.is_damaged)
        self.assertIn("were not changed", str(e.exception))

    def test_any_failure_leaves_the_old_files_alone(self):
        before = self.write_old_library()
        real_dump = db.dump_library
        def lossy_dump(conn):
            content = real_dump(conn)
            content["decks"][1]["cards"][0]["back"] = "changed"
            return content
        for name, broken in {
            "backup": mock.patch.object(db, "_backup_old_library", return_value=None),
            "insert": mock.patch.object(db, "_insert_cards", side_effect=db.DatabaseError("disk full")),
            "check": mock.patch.object(db, "dump_library", lossy_dump),
            "finish": mock.patch.object(db.os, "replace", side_effect=OSError("disk full")),
        }.items():
            with self.subTest(name):
                with broken: self.fails()
                self.assertEqual(snapshot(db.BASE_DIR), before)
        db.open_library() # Works on the next start
        self.check_library()

    @unittest.skipIf(os.geteuid() == 0, "root can read everything")
    def test_unreadable_deck_is_not_mistaken_for_an_empty_one(self):
        before = self.write_old_library()
        path = db.BASE_DIR + "/decks/spanish_verbs.json"
        os.chmod(path, 0)
        self.fails()
        with self.assertRaises(PermissionError): old_library.read(db.BASE_DIR)
        os.chmod(path, 0o644)
        self.assertEqual(snapshot(db.BASE_DIR), before)

    def test_leftovers_of_a_crash_are_replaced(self):
        self.write_old_library()
        write(db.DB_FILE + ".new", b"half a database")
        write(db.DB_FILE + ".new-journal", b"leftover")
        db.open_library()
        self.check_library()
        self.assertFalse(os.path.exists(db.DB_FILE + ".new"))

    def test_moving_the_old_files_is_finished_later(self):
        before = self.write_old_library()
        real_move = shutil.move
        def failing_move(src, dst):
            if src.endswith("history.json"): raise OSError("interrupted")
            return real_move(src, dst)
        with mock.patch.object(old_library.shutil, "move", failing_move): db.open_library()
        self.check_library()
        self.make_deck("Added in between")
        db.close_library()
        db.open_library()
        self.assertEqual(len(db.get_decks()), 4)
        self.assertFalse(os.path.exists(db.BASE_DIR + "/history.json"))
        kept = snapshot(db.BASE_DIR + "/before-sqlite")
        self.assertEqual(kept, {k: v for k, v in before.items() if k in kept})
        self.assertEqual(len(kept), 7)


class OldBackups(ConversionTest):
    def old_backup(self, prefix="", **manifest):
        path = os.path.join(self.work, "old.zip")
        with zipfile.ZipFile(path, "w") as z:
            for name, content in FILES.items():
                if prefix and not name.startswith("decks/"): continue
                z.writestr(prefix + name, content if isinstance(content, bytes) else json.dumps(content))
            if manifest: z.writestr(db.BACKUP_MANIFEST, json.dumps(manifest))
        return path

    def test_full_backup(self):
        db.open_library()
        self.make_deck("Replaced")
        write(db.get_asset_path("other.png"), b"x")
        self.assertTrue(db.restore_backup(self.old_backup(version=1)))
        self.check_library()
        self.assertEqual(os.listdir(db.ASSETS_DIR), ["cat.png"])
        self.assertEqual(sorted(os.listdir(db.BASE_DIR)), ["assets", "backups", "flipstack.db", "settings.json"])

    def test_decks_only_backup_leaves_everything_else_alone(self):
        db.open_library()
        db.save_settings({"theme": "light"})
        self.make_deck("Other")
        db.add_category("Mine")
        same_name = db.create_empty_deck("spanish verbs", "Mine")
        db.add_card_to_deck(same_name, "replaced", "x")
        db.update_card_progress(db.load_deck(same_name)[0]["id"], 3)
        self.assertTrue(db.restore_backup(self.old_backup("home/me/FlipStack/user_data/")))
        self.assertEqual([(d["name"], d["category"]) for d in db.get_decks()],
                         [("Other", "Uncategorized"), ("spanish verbs", "Mine"), ("Empty", "Uncategorized"), ("日本語", "Uncategorized")])
        self.assertEqual([c["front"] for c in self.cards("spanish verbs")], ["q", CAT["front"]])
        self.assertEqual(len(db.get_deck_history(same_name)), 1)
        self.assertEqual(db.load_settings()["theme"], "light")

    def test_decks_only_backup_replaces_a_damaged_library(self):
        write(db.DB_FILE, b"garbage")
        db.save_settings({"theme": "light"})
        write(db.get_asset_path("cat.png"), b"cat")
        self.assertTrue(db.restore_backup(self.old_backup("home/me/")))
        self.assertEqual(self.deck_names(), ["Empty", "Spanish Verbs", "日本語"])
        self.assertEqual(db.load_settings()["theme"], "light")
        self.assertTrue(os.path.exists(db.get_asset_path("cat.png")))


if __name__ == "__main__":
    unittest.main()
