"""Main window tests. They need a display, but never show a window on it."""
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
    from gi.repository import Adw, Gio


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


if __name__ == "__main__":
    unittest.main()
