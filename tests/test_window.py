"""Main window tests. They need a display, but never show a window on it."""
import os
import time
import unittest
from unittest import mock

from support import DataTest, db

try:
    import gi
    gi.require_version("Gtk", "4.0")
    from gi.repository import Gtk
    HAS_DISPLAY = Gtk.init_check()
except (ImportError, ValueError):
    HAS_DISPLAY = False

if HAS_DISPLAY:
    import main
    from gi.repository import Adw, Gio, GLib


@unittest.skipUnless(HAS_DISPLAY, "needs GTK 4 and a display")
class WindowTest(DataTest):
    @classmethod
    def setUpClass(cls):
        # A separate, non-unique ID: never talks to a running copy of FlipStack
        cls.app = Adw.Application(application_id="io.github.dagaza.FlipStack.Tests",
                                  flags=Gio.ApplicationFlags.NON_UNIQUE)
        cls.app.register(None)

    def setUp(self):
        super().setUp()
        db.save_settings({"first_run": False, "sound_enabled": False})
        self.dialogs = []
        patcher = mock.patch.object(Adw.MessageDialog, "present", lambda d: self.dialogs.append(d))
        patcher.start()
        self.addCleanup(patcher.stop)

    def open_window(self):
        win = main.FlipStackWindow(self.app)
        self.addCleanup(win.destroy)
        return win

    def answer(self, response, text=None):
        dialog = self.dialogs.pop()
        if text is not None: dialog.get_extra_child().set_text(text)
        dialog.response(response)

    def study(self, *cards):
        """Opens a session for the given cards and returns it. Cards are dicts of non-default fields."""
        fname = self.make_deck("Study", len(cards))
        deck = db.load_deck(fname)
        for i, (saved, fields) in enumerate(zip(deck, cards)): saved.update(id=str(i), **fields)
        db.save_deck(fname, deck)
        self.win = self.open_window()
        self.win.open_study_session(fname)
        return self.win.content_stack.get_visible_child()

    def current(self, session):
        return session.cards[session.current_index]["front"]

    def rate(self, session, rating):
        session.is_flipped = True
        session.input_locked = False
        session.rate_card(rating)

    def wait(self, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            GLib.MainContext.default().iteration(False)

    def toasts(self, win):
        shown = []
        win.toast_overlay = mock.Mock(add_toast=lambda t: shown.append(t.get_title()))
        return shown

    def save_card_dialog(self, session, card=None, front=None):
        """Saves the add/edit dialog, optionally with new text on the front."""
        session.show_card_dialog("edit" if card else "add", card)
        dialog = self.dialogs.pop()
        views = []
        def find(widget):
            if isinstance(widget, Gtk.TextView): views.append(widget)
            child = widget.get_first_child()
            while child:
                find(child)
                child = child.get_next_sibling()
        find(dialog.get_extra_child())
        views[0].get_buffer().set_text(front)
        if not card: views[1].get_buffer().set_text("back")
        dialog.response("save")

    def open_screens(self, win):
        return sorted(p.get_name() for p in win.content_stack.get_pages()
                      if p.get_name().startswith(("study_", "edit_", "stats_")))

    def test_rename_deck(self):
        fname = self.make_deck("Old Name")
        other = self.make_deck("Other")
        win = self.open_window()
        win.open_study_session(other)
        win.open_study_session(fname)
        session = win.content_stack.get_visible_child()

        win.on_rename_deck(fname)
        self.assertEqual(self.dialogs[0].get_extra_child().get_text(), "Old Name")
        self.answer("rename", "New Name")

        self.assertEqual(sorted(db.get_all_decks()), ["new_name.json", other])
        self.assertEqual(self.open_screens(win), [f"study_{other}"])
        self.assertEqual(win.content_stack.get_visible_child_name(), "dashboard")
        session._finalize_rating(3) # A rating that was still in progress
        self.assertEqual(sorted(db.get_all_decks()), ["new_name.json", other])

    def test_rename_to_a_taken_name_changes_nothing(self):
        fname, other = self.make_deck("A"), self.make_deck("B")
        win = self.open_window()
        win.on_rename_deck(fname)
        self.answer("rename", "B")
        self.assertEqual(sorted(db.get_all_decks()), [fname, other])

    def test_delete_closes_the_decks_screens(self):
        fname = self.make_deck()
        win = self.open_window()
        win.open_study_session(fname)
        win.open_editor(fname)
        win.on_delete_deck(fname)
        self.answer("delete")
        self.assertEqual(db.get_all_decks(), [])
        self.assertEqual(self.open_screens(win), [])

    def test_restore(self):
        fname = self.make_deck()
        backup = db.create_backup()
        win = self.open_window()
        win.open_study_session(fname)
        db.delete_deck(fname)
        db.save_settings({"first_run": False, "sound_enabled": True})

        win.confirm_restore(backup)
        self.answer("cancel")
        self.assertEqual(db.get_all_decks(), [])
        win.confirm_restore(backup)
        self.answer("restore")
        self.assertEqual(db.get_all_decks(), [fname])
        self.assertFalse(win.settings["sound_enabled"])
        self.assertEqual(self.open_screens(win), [])

    def test_shortcuts_work_right_after_opening_a_deck(self):
        session = self.study({}, {})
        self.assertEqual(self.win.get_focus(), session.btn_flip)

    def test_editing_midway_keeps_the_place(self):
        session = self.study(*[{}] * 8)
        for _ in range(3): session._finalize_rating(3)
        self.assertEqual(self.current(session), "q3")
        self.save_card_dialog(session, session.cards[3], "q3 edited")
        self.assertEqual(self.current(session), "q3 edited")
        self.assertEqual(len(session.cards), 8)

    def test_added_card_joins_the_end_of_the_session(self):
        session = self.study(*[{}] * 4)
        for _ in range(2): session._finalize_rating(3)
        self.save_card_dialog(session, front="new")
        self.assertEqual(self.current(session), "q2")
        self.assertEqual([c["front"] for c in session.cards], ["q0", "q1", "q2", "q3", "new"])

    def test_adding_to_an_empty_or_finished_session(self):
        session = self.study()
        self.assertEqual(session.card_stack.get_visible_child_name(), "void")
        self.save_card_dialog(session, front="first")
        self.assertEqual(self.current(session), "first")
        session._finalize_rating(3)
        self.assertEqual(session.card_stack.get_visible_child_name(), "done")
        self.save_card_dialog(session, front="second")
        self.assertEqual(session.card_stack.get_visible_child_name(), "front")
        self.assertEqual(self.current(session), "second")

    def test_cards_deleted_elsewhere_leave_the_session(self):
        session = self.study(*[{}] * 5)
        for _ in range(2): session._finalize_rating(3)
        db.delete_card(session.filename, "0")
        db.delete_card(session.filename, "3")
        session.sync_cards()
        self.assertEqual(self.current(session), "q2")
        self.assertEqual([c["front"] for c in session.cards], ["q1", "q2", "q4"])

    def test_suspended_cards_are_only_shown_when_cramming(self):
        session = self.study({"suspended": True}, {})
        self.assertEqual([c["front"] for c in session.cards], ["q1"])
        session.on_cram_toggled(None, force_on=True)
        self.assertEqual(len(session.cards), 2)

    def test_eighth_miss_suspends_and_says_so(self):
        session = self.study({"miss_streak": 7}, {})
        with mock.patch.object(self.win.toast_overlay, "add_toast") as add_toast:
            session._finalize_rating(1)
        self.assertIn("suspended", add_toast.call_args[0][0].get_title())
        self.assertTrue(db.load_deck(session.filename)[0]["suspended"])

    def test_rating_goes_to_the_rated_card_when_the_order_changes(self):
        changes = {"cram": lambda s: s.on_cram_toggled(None, force_on=True),
                   "shuffle": lambda s: s.on_shuffle_clicked(None),
                   "add": lambda s: s.on_add_clicked(),
                   "edit": lambda s: s.on_edit_clicked()}
        for name, change in changes.items():
            with self.subTest(name):
                session = self.study(*[{}] * 6)
                self.rate(session, 1)
                change(session)
                self.wait(0.25)
                missed = [c["front"] for c in db.load_deck(session.filename) if c["miss_streak"]]
                self.assertEqual(missed, ["q0"])
                self.assertEqual(len(db.get_deck_history(session.filename)), 1)
                db.delete_deck(session.filename)

    def test_rating_is_saved_after_the_flash(self):
        session = self.study({}, {})
        self.rate(session, 3)
        self.assertEqual(db.get_deck_history(session.filename), [])
        self.wait(0.25)
        self.assertEqual(len(db.get_deck_history(session.filename)), 1)
        self.assertEqual(self.current(session), "q1")

    def test_import_says_what_happened(self):
        win = self.open_window()
        shown = self.toasts(win)
        for filename, content in (("good.CSV", "a,b"), ("bad.csv", "nothing"), ("notes.txt", "a,b")):
            path = os.path.join(self.work, filename)
            with open(path, "w") as f: f.write(content)
            win.import_from(path)
        with mock.patch.object(db, "import_anki_apkg", side_effect=db.UnsupportedAnkiFormat):
            win.import_from("new.apkg")
        self.assertEqual(shown[0], "Import Successful")
        self.assertIn("no cards", shown[1])
        self.assertIn(".csv or .apkg", shown[2])
        self.assertIn("Support older Anki versions", shown[3])
        self.assertEqual(db.get_all_decks(), ["good.json"])


if __name__ == "__main__":
    unittest.main()
