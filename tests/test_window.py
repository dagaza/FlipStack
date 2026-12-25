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
        deck_id = self.make_deck("Study", len(cards))
        for saved, fields in zip(db.load_deck(deck_id), cards):
            for field, value in fields.items():
                with db._conn: db._conn.execute(f"UPDATE cards SET {field} = ? WHERE id = ?", (value, saved["id"]))
        self.win = self.open_window()
        self.win.open_study_session(deck_id)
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

    def text_views(self, dialog):
        found = []
        def find(widget):
            if isinstance(widget, Gtk.TextView): found.append(widget)
            child = widget.get_first_child()
            while child:
                find(child)
                child = child.get_next_sibling()
        find(dialog.get_extra_child())
        return found

    def save_card_dialog(self, session, card=None, front=None):
        """Saves the add/edit dialog, optionally with new text on the front."""
        session.show_card_dialog("edit" if card else "add", card)
        dialog = self.dialogs.pop()
        views = self.text_views(dialog)
        views[0].get_buffer().set_text(front)
        if not card: views[1].get_buffer().set_text("back")
        dialog.response("save")

    def open_screens(self, win):
        return sorted(p.get_name() for p in win.content_stack.get_pages()
                      if p.get_name().startswith(("study_", "edit_", "stats_")))

    def test_rename_deck(self):
        deck, other = self.make_deck("Old name"), self.make_deck("Other")
        win = self.open_window()
        win.open_study_session(deck)

        win.on_rename_deck(deck)
        self.assertEqual(self.dialogs[0].get_extra_child().get_text(), "Old name")
        self.answer("rename", "C++ & <more>")

        self.assertEqual(self.deck_names(), ["C++ & <more>", "Other"])
        self.assertEqual(list(win.progress_bars), [deck, other])
        self.assertEqual(self.open_screens(win), [])
        self.assertEqual(win.content_stack.get_visible_child_name(), "dashboard")
        win.open_study_session(other)
        win.on_rename_deck(deck)
        self.answer("rename", "C++")
        self.assertEqual(self.open_screens(win), [f"study_{other}"]) # Other decks aren't disturbed
        for open_screen in (win.open_study_session, win.open_editor, win.open_stats_view): open_screen(deck)

    def test_rename_to_a_taken_name_changes_nothing(self):
        deck = self.make_deck("A"); self.make_deck("B")
        win = self.open_window()
        shown = self.toasts(win)
        win.on_rename_deck(deck)
        self.answer("rename", "B")
        self.assertEqual(self.deck_names(), ["A", "B"])
        self.assertIn("taken", shown[0])

    def test_delete_closes_the_decks_screens(self):
        deck = self.make_deck()
        win = self.open_window()
        win.open_study_session(deck)
        session = win.content_stack.get_visible_child()
        self.rate(session, 3)
        win.open_editor(deck)
        win.on_delete_deck(deck)
        self.answer("delete")
        self.assertEqual(db.get_decks(), [])
        self.assertEqual(self.open_screens(win), [])
        self.wait(0.25) # The rating that was still in progress
        self.assertEqual(db.get_heatmap_data(), {})

    def test_restore(self):
        deck = self.make_deck()
        backup = db.create_backup()
        win = self.open_window()
        win.open_study_session(deck)
        db.delete_deck(deck)
        db.save_settings({"first_run": False, "sound_enabled": True})

        win.confirm_restore(backup)
        self.answer("cancel")
        self.assertEqual(db.get_decks(), [])
        win.confirm_restore(backup)
        self.answer("restore")
        self.assertEqual(self.deck_names(), ["Deck"])
        self.assertFalse(win.settings["sound_enabled"])
        self.assertEqual(self.open_screens(win), [])

    def test_deck_menu(self):
        """Every item in a deck's menu must reach the right deck."""
        self.make_deck("Other")
        deck = self.make_deck("Deck")
        db.add_category("Languages")
        win = self.open_window()
        for action, screen in (("deck_edit", "edit"), ("deck_stats", "stats")):
            win.activate_action(f"win.{action}", GLib.Variant("x", deck))
            self.assertEqual(win.content_stack.get_visible_child_name(), f"{screen}_{deck}")
        win.activate_action("win.deck_move", GLib.Variant("x", deck))
        dropdown = self.dialogs[0].get_extra_child().get_last_child()
        self.assertEqual(dropdown.get_selected(), 0)
        dropdown.set_selected(1)
        self.answer("move")
        self.assertEqual(db.get_deck(deck)["category"], "Languages")
        with mock.patch.object(win, "save_export_file") as export:
            win.activate_action("win.deck_export", GLib.Variant("x", deck))
        export.assert_called_once_with(deck)
        win.activate_action("win.deck_rename", GLib.Variant("x", deck)); self.answer("rename", "Renamed")
        win.activate_action("win.deck_delete", GLib.Variant("x", deck)); self.answer("delete")
        self.assertEqual(self.deck_names(), ["Other"])

    def test_sidebar(self):
        db.add_category("Languages")
        for name, category in (("Deck 10", None), ("Deck 2", None), ("C & C++", "Languages")):
            db.create_empty_deck(name, category or "Uncategorized")
        win = self.open_window()
        ids = {d["id"]: d["name"] for d in db.get_decks()}
        rows, i = [], 0
        while row := win.deck_list.get_row_at_index(i):
            if hasattr(row, "_deck_id"): rows.append(ids[row._deck_id])
            i += 1
        self.assertEqual(rows, ["Deck 2", "Deck 10", "C & C++"])

    def test_search_and_quick_edit(self):
        deck = self.make_deck("Searchable <b> deck", 2)
        win = self.open_window()
        win.search_entry.set_text("q1")
        win.on_search_trigger(None)
        win.quick_edit_card(deck, db.search_global("q1")["cards"][0])
        dialog = self.dialogs.pop()
        self.text_views(dialog)[0].get_buffer().set_text("changed")
        dialog.response("save")
        self.assertEqual([c["front"] for c in db.load_deck(deck)], ["q0", "changed"])

    def result_rows(self, win):
        rows, i = [], 0
        while row := win.search_results_list.get_row_at_index(i):
            rows.append(row.get_title() if isinstance(row, Adw.ActionRow) else f"[{row.get_child().get_text()}]")
            i += 1
        return rows

    def test_search_results(self):
        deck = self.make_deck("Fauna & co", 0)
        for front, tags in (("cat", ["fauna"]), ("dog <b>", ["Fauna", "pets"]), ("a fauna book", [])):
            db.add_card_to_deck(deck, front, "x", None, None, tags)
        win = self.open_window()
        win.open_editor(deck)
        win.search_entry.set_text("fauna")
        win.on_search_trigger(None)
        self.assertEqual(win.content_page.get_title(), "Search")
        self.assertEqual(self.result_rows(win), ["[Decks]", "Fauna &amp; co", "[Tags]", "#Fauna", "#fauna", "[Cards]", "a fauna book"])

        win.search_results_list.get_row_at_index(4).activate()
        self.assertEqual(self.result_rows(win), ["[Cards tagged #fauna]", "cat", "dog &lt;b&gt;"])

        # Editing a card refreshes the same results, not the ones for the search text
        win.quick_edit_card(deck, db.get_cards_by_tag("fauna")[0])
        dialog = self.dialogs.pop()
        self.text_views(dialog)[0].get_buffer().set_text("tiger")
        dialog.response("save")
        self.assertEqual(self.result_rows(win), ["[Cards tagged #fauna]", "tiger", "dog &lt;b&gt;"])

        win.on_search_trigger(None)
        win.search_results_list.get_row_at_index(1).activate()
        self.assertEqual(win.content_stack.get_visible_child_name(), f"study_{deck}")

        win.search_entry.set_text("a & <b")
        win.on_search_trigger(None)
        self.assertEqual(self.result_rows(win), ["No results found"])

    def test_many_results_are_shown_in_parts(self):
        self.make_deck("Deck", 250)
        win = self.open_window()
        win.search_entry.set_text("q")
        win.on_search_trigger(None)
        for shown, more in ((100, "150 more cards"), (200, "50 more cards")):
            rows = self.result_rows(win)
            self.assertEqual(rows, ["[Cards]"] + [f"q{i}" for i in range(shown)] + ["Show more"])
            row = win.search_results_list.get_row_at_index(shown + 1)
            self.assertEqual(row.get_subtitle(), more)
            row.activate()
        self.assertEqual(self.result_rows(win), ["[Cards]"] + [f"q{i}" for i in range(250)])

    def test_cards_never_show_the_previous_text(self):
        session = self.study({"front": "first"}, {"front": "**a *b** c*"})
        self.assertEqual(session.lbl_front.get_text(), "first")
        self.rate(session, 3)
        session.finish_pending_rating()
        self.assertEqual(session.lbl_front.get_text(), "a *b c*")

    def test_only_the_current_screen_is_kept(self):
        decks = [self.make_deck(f"Deck {i}") for i in range(3)]
        win = self.open_window()
        for deck in decks + decks[:1]:
            for open_screen, name in ((win.open_study_session, "study"), (win.open_editor, "edit"), (win.open_stats_view, "stats")):
                for _ in range(2):
                    open_screen(deck)
                    self.assertEqual(self.open_screens(win), [f"{name}_{deck}"])
                    self.assertEqual(win.content_stack.get_visible_child_name(), f"{name}_{deck}")
        win.on_dashboard_clicked(None)
        self.assertEqual(self.open_screens(win), [])

    def test_show_performance_after_a_session(self):
        session = self.study({})
        session._finalize_rating(3)
        self.win.handle_session_nav("stats", session.session_stats)
        self.assertEqual(self.open_screens(self.win), [f"stats_{session.deck_id}"])
        self.assertEqual(self.win.content_page.get_title(), "Stats: Study")

    def test_sidebar_shows_progress_while_studying(self):
        session = self.study({}, {})
        bar = self.win.progress_bars[session.deck_id]
        self.assertFalse(bar.get_visible())
        for progress in (0.5, 1.0):
            session._finalize_rating(3)
            self.assertEqual((bar.get_visible(), bar.get_value()), (True, progress))
        db.add_card_to_deck(session.deck_id, "new", "x")
        self.win.on_dashboard_clicked(None)
        self.assertAlmostEqual(bar.get_value(), 2 / 3)

    def test_editor_list_follows_the_deck(self):
        deck = self.make_deck("Deck", 5)
        win = self.open_window()
        win.open_editor(deck)
        editor = win.content_stack.get_visible_child()
        fronts = lambda: [item.card["front"] for item in editor.cards]
        items = list(editor.cards)
        cards = {c["front"]: c["id"] for c in db.load_deck(deck)}
        db.edit_card(cards["q1"], "q1b", "x"); editor.refresh_list()
        self.assertEqual(fronts(), ["q0", "q1b", "q2", "q3", "q4"])
        self.assertEqual([a is b for a, b in zip(items, editor.cards)], [True] * 5) # Or the list would jump
        db.edit_card(cards["q0"], "z", "x"); editor.refresh_list()
        self.assertEqual(fronts(), ["q1b", "q2", "q3", "q4", "z"])
        editor.toggle_sort(None)
        self.assertEqual(fronts(), ["z", "q4", "q3", "q2", "q1b"])
        for card_id in cards.values(): editor.on_delete_clicked(card_id)
        for _ in range(2):
            self.assertEqual(fronts(), [])
            self.assertTrue(editor.no_cards.is_ancestor(editor.scroll))
            db.add_card_to_deck(deck, "new", "x"); editor.refresh_list()
            self.assertEqual(fronts(), ["new"])
            self.assertTrue(editor.clamp.is_ancestor(editor.scroll))
            self.assertFalse(editor.no_cards.is_ancestor(editor.scroll))
            editor.on_delete_clicked(db.load_deck(deck)[0]["id"])

    def test_editor_changes_the_right_card(self):
        deck = self.make_deck("Deck", 3)
        win = self.open_window()
        win.open_editor(deck)
        editor = win.content_stack.get_visible_child()
        cards = db.load_deck(deck)
        editor.show_card_dialog("edit", cards[1])
        dialog = self.dialogs.pop()
        self.text_views(dialog)[0].get_buffer().set_text("changed")
        dialog.response("save")
        editor.confirm_delete(cards[0])
        self.answer("delete")
        self.assertEqual([c["front"] for c in db.load_deck(deck)], ["changed", "q2"])

    def test_first_run_creates_the_tutorial(self):
        db.save_settings({})
        self.open_window().show_welcome_dialog()
        self.assertEqual(self.deck_names(), ["Welcome to FlipStack"])

    def test_messages_from_a_conversion_are_shown(self):
        db._notices.append("a & b.json is damaged")
        with mock.patch.object(Adw.ToastOverlay, "add_toast") as add_toast: self.open_window()
        self.assertEqual(add_toast.call_args[0][0].get_title(), "a &amp; b.json is damaged")

    def test_library_that_cannot_be_opened(self):
        self.make_deck("Restored")
        backup = db.create_backup()
        db.close_library()
        with open(db.DB_FILE, "wb") as f: f.write(b"garbage")
        app = main.FlipStackApp()
        app.set_application_id("io.github.dagaza.FlipStack.Tests2")
        app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
        app.register(None)
        with mock.patch.object(Gtk.Window, "present"):
            app.activate()
            window, = app.get_windows()
            self.assertIsInstance(window, main.LibraryErrorWindow)
            self.assertIn("damaged", window.page.get_description())
            self.assertIsNotNone(window.page.get_child())
            window.restore_from(self.work + "/missing.zip")
            self.assertEqual(window.page.get_title(), "Restore Failed")
            window.restore_from(backup)
            window, = app.get_windows()
        self.addCleanup(window.destroy)
        self.assertIsInstance(window, main.FlipStackWindow)
        self.assertEqual(self.deck_names(), ["Restored"])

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
        for i in (0, 3): db.delete_card(session.cards[i]["id"])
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
        with mock.patch.object(session.toast_overlay, "add_toast") as add_toast:
            session._finalize_rating(1)
        self.assertIn("suspended", add_toast.call_args[0][0].get_title())
        self.assertTrue(db.load_deck(session.deck_id)[0]["suspended"])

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
                missed = [c["front"] for c in db.load_deck(session.deck_id) if c["miss_streak"]]
                self.assertEqual(missed, ["q0"])
                self.assertEqual(len(db.get_deck_history(session.deck_id)), 1)
                db.delete_deck(session.deck_id)

    def edge(self, session):
        return [c for c in session.card_frame.get_css_classes() if c in ("good", "hard", "miss", "hint")]

    def test_edge_shows_the_rating(self):
        session = self.study({}, {}, {}, {"hint": "h"})
        for rating, color in ((3, "good"), (2, "hard"), (1, "miss")):
            self.assertEqual(self.edge(session), [])
            session.flip_card()
            self.rate(session, rating)
            self.assertEqual(self.edge(session), [color])
            session.finish_pending_rating()
        session.on_hint_clicked(None)
        self.assertEqual(self.edge(session), ["hint"])
        session.flip_card()
        self.assertEqual(self.edge(session), ["hint"])
        self.assertFalse(session.btn_good.get_sensitive())
        self.rate(session, 2)
        self.assertEqual(self.edge(session), ["hard"])
        session.finish_pending_rating()
        self.assertEqual(self.edge(session), [])
        self.assertEqual(session.card_stack.get_visible_child_name(), "done")

    def test_buttons_match_the_side_of_the_card(self):
        session = self.study({}, {})
        for _ in range(2):
            self.assertEqual(session.action_stack.get_visible_child_name(), "flip")
            self.assertTrue(session.card_frame.has_css_class("study-card"))
            session.flip_card()
            self.assertEqual(session.action_stack.get_visible_child_name(), "rate")
            self.rate(session, 3)
            session.finish_pending_rating()
        self.assertFalse(session.action_stack.get_visible())
        self.assertFalse(session.card_frame.has_css_class("study-card"))

    def test_rating_is_saved_after_the_flash(self):
        session = self.study({}, {})
        self.rate(session, 3)
        self.assertEqual(db.get_deck_history(session.deck_id), [])
        self.wait(0.25)
        self.assertEqual(len(db.get_deck_history(session.deck_id)), 1)
        self.assertEqual(self.current(session), "q1")

    def test_import_says_what_happened(self):
        win = self.open_window()
        shown = self.toasts(win)
        for filename, content in (("good_deck.CSV", "a,b"), ("bad.csv", "nothing"), ("notes.txt", "a,b")):
            path = os.path.join(self.work, filename)
            with open(path, "w") as f: f.write(content)
            win.import_from(path)
        with mock.patch.object(db, "import_anki_apkg", side_effect=db.UnsupportedAnkiFormat):
            win.import_from("new.apkg")
        self.assertEqual(shown[0], "Import Successful")
        self.assertIn("no cards", shown[1])
        self.assertIn(".csv or .apkg", shown[2])
        self.assertIn("Support older Anki versions", shown[3])
        self.assertEqual(self.deck_names(), ["good deck"])


if __name__ == "__main__":
    unittest.main()
