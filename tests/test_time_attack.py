"""Tests for the rules and records of time attack."""
import unittest

from support import DataTest, db
from time_attack import Round


class RoundTest(unittest.TestCase):
    def setUp(self):
        self.now = 50
        self.round = Round(10, 4, now=lambda: self.now)

    def card(self, seconds, rating):
        self.round.ask()
        self.round.resume()
        self.now += seconds
        self.round.answer()
        self.round.rate(rating)

    def test_score(self):
        self.card(2, 3); self.card(4, 2); self.card(3, 1); self.card(10, 2)
        self.assertEqual((self.round.known, self.round.best_run, self.round.average), (2, 2, 3))

    def test_nothing_in_time(self):
        self.card(10, 2)
        self.assertEqual((self.round.known, self.round.best_run, self.round.average), (0, 0, None))

    def test_pausing(self):
        r = self.round
        self.now += 5
        self.assertEqual(r.left, 10) # Not started yet
        r.resume(); self.now += 3; r.resume(); self.now += 1; r.pause(); r.pause(); self.now += 99
        self.assertEqual(r.left, 6)
        r.resume(); self.now += 5
        self.assertTrue(r.answer())
        r.resume(); self.now += 99 # Too late to restart it
        self.assertEqual(r.used, 9)
        r.ask()
        self.assertEqual(r.left, 10)


class RecordTest(DataTest):
    def test_best_result_is_kept(self):
        deck = self.make_deck("Deck")
        self.assertIsNone(db.load_time_attack_record(deck, 10))
        self.assertFalse(db.save_time_attack_result(deck, 10, 0, 20, None))
        for known, average, is_record in ((12, 5.0, True), (12, 5.0, False), (12, 4.0, True), (11, 1.0, False), (13, 9.0, True)):
            self.assertEqual(db.save_time_attack_result(deck, 10, known, 20, average), is_record)
        self.assertEqual(db.load_time_attack_record(deck, 10), {"known": 13, "total": 20, "average": 9.0})
        self.assertIsNone(db.load_time_attack_record(deck, 5))

    def test_deleting_a_deck_removes_only_its_records(self):
        decks = [self.make_deck(f"Deck {n}") for n in range(12)]
        for deck in decks: db.save_time_attack_result(deck, 10, 1, 1, 1.0)
        db.save_time_limit(15)
        db.delete_deck(decks[0])
        self.assertEqual([bool(db.load_time_attack_record(d, 10)) for d in decks], [False] + [True] * 11)
        self.assertEqual(db.load_time_limit(), 15)
        self.assertFalse(db.save_time_attack_result(decks[0], 10, 1, 1, 1.0)) # Its round was still open

    def test_records_are_in_backups(self):
        deck = self.make_deck("Deck")
        db.save_time_attack_result(deck, 10, 3, 4, 2.5)
        backup = db.create_backup()
        db.delete_deck(deck)
        db.restore_backup(backup)
        self.assertEqual(db.load_time_attack_record(deck, 10)["known"], 3)


if __name__ == "__main__":
    unittest.main()
