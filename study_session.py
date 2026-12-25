import gi
import data_engine as db
import time_attack
import math
from datetime import datetime
import uuid
import random
import subprocess
import threading
import os
import html

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
gi.require_version('Pango', '1.0')
from gi.repository import Gtk, Adw, Gdk, Gio, GLib, GObject, Pango

class StudySession(Gtk.Box):
    def __init__(self, deck_id, navigation_callback=None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.deck_id = deck_id
        self.nav_callback = navigation_callback 
        self.session_id = str(uuid.uuid4())
        
        self.session_stats = {"good": 0, "hard": 0, "miss": 0, "total": 0, "session_id": self.session_id}
        
        self.is_cram_mode = False
        self.is_reverse_mode = False
        self.hint_used = False

        # --- NEW: State Flags ---
        self.current_img_path = None 
        self.input_locked = False       # <--- Prevents ghost clicks
        self.has_finished_deck = False  # <--- Prevents double audio
        self.is_editing = False
        self.pending_rating = None      # (rating, timer) while the flash is showing
        self.no_good_reason = None      # Why this card can't be rated Good
        self.is_time_attack = False
        self.round = None               # The time_attack.Round, from its start until its result is closed
        self.clock_tick = 0             # Updates the countdown while it's running
        # ------------------------

        self.setup_css()
        self.load_cards()
        self.current_index = 0
        self.is_flipped = False
        
        self.build_ui()
        self.setup_views()
        self.refresh_view()

        self.key_controller = Gtk.EventControllerKey()
        self.key_controller.connect("key-pressed", self.on_key_pressed)
        self.add_controller(self.key_controller)

        self.setup_gestures()

        # The countdown pauses while this screen or its window isn't in use
        self.connect("map", self.on_map)
        self.connect_after("unmap", self.on_unmap) # Before that, it still counts as mapped

    def setup_css(self):
        css_provider = Gtk.CssProvider()
        css_provider.load_from_string("""
            /* RATING BUTTONS: tinted, and filled when pointed at */
            .rate-btn { min-height: 52px; border-radius: 14px; font-weight: bold; transition: background-color 150ms, color 150ms; }
            .rate-btn .key { font-size: 11px; font-weight: normal; opacity: 0.65; }
            .rate-btn.good { color: @success_color; background: alpha(@success_bg_color, 0.16); }
            .rate-btn.good:hover { color: white; background: #26a269; }
            .rate-btn.hard { color: @warning_color; background: alpha(@warning_bg_color, 0.20); }
            .rate-btn.hard:hover { color: rgba(0, 0, 0, 0.8); background: #f5c211; }
            .rate-btn.miss { color: @error_color; background: alpha(@error_bg_color, 0.14); }
            .rate-btn.miss:hover { color: white; background: #e01b24; }
            .progress-label { font-size: 12px; color: alpha(currentColor, 0.7); }
            .card-btn-edit { background: transparent; color: alpha(currentColor, 0.5); box-shadow: none; margin-right: 20px;}
            .card-btn-edit:hover { color: currentColor; background: alpha(currentColor, 0.1); }
            .audio-btn-large { padding: 10px; border-radius: 50%; background: alpha(currentColor, 0.1); color: #3584e4; }
            .audio-btn-large:hover { background: alpha(#3584e4, 0.2); }
            .hint-text { color: mix(#b04fc4, @card_fg_color, 0.3); font-weight: bold; } /* Darker in light mode, lighter in dark mode */

            .countdown { font-size: 13px; font-weight: bold; font-feature-settings: "tnum"; }
            .countdown trough, .countdown progress { min-height: 6px; border-radius: 3px; }
            .countdown progress { background: @accent_bg_color; transition: background-color 250ms; }
            .countdown.low progress { background: #f5c211; }
            .countdown.critical progress { background: #ed333b; }
            .countdown.critical label { color: @error_color; }

            /* THE CARD. Its edge glows in the color of the rating, or violet once a hint was used.
               The colors appear quickly, then fade slowly while the next card slides in. */
            .study-card {
                background-color: @card_bg_color;
                border: 2px solid alpha(currentColor, 0.08);
                border-radius: 22px;
                box-shadow: 0 0 0 0 transparent, 0 6px 24px alpha(black, 0.08);
                transition: border-color 500ms ease-out, box-shadow 500ms ease-out;
            }
            .study-card.hint { border-color: #c061cb; box-shadow: 0 0 0 3px alpha(#c061cb, 0.18), 0 6px 28px alpha(#c061cb, 0.22); transition-duration: 250ms; }
            .study-card.good { border-color: #2ec27e; box-shadow: 0 0 0 5px alpha(#2ec27e, 0.28), 0 6px 36px alpha(#2ec27e, 0.45); transition-duration: 90ms; }
            .study-card.hard { border-color: #f5c211; box-shadow: 0 0 0 5px alpha(#f5c211, 0.30), 0 6px 36px alpha(#f5c211, 0.45); transition-duration: 90ms; }
            .study-card.miss { border-color: #ed333b; box-shadow: 0 0 0 5px alpha(#ed333b, 0.26), 0 6px 36px alpha(#ed333b, 0.45); transition-duration: 90ms; }
        """)
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css_provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    def build_ui(self):
        deck_name = db.get_deck(self.deck_id)["name"]
        
        # FIX: Reduced margins for mobile
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        header.set_margin_top(10); header.set_margin_bottom(10)
        header.set_margin_start(10); header.set_margin_end(10)
        
        # FIX: Allow title to shrink/ellipsize
        title = Gtk.Label(label=deck_name, xalign=0)
        title.add_css_class("title-2")
        title.set_ellipsize(Pango.EllipsizeMode.END) 
        title.set_hexpand(True) # Takes available space
        
        header.append(title)
        
        # Buttons (Compact)
        self.btn_rev = btn_rev = Gtk.ToggleButton(icon_name="object-rotate-left-symbolic"); btn_rev.set_tooltip_text("Reverse Mode"); btn_rev.add_css_class("flat"); btn_rev.connect("toggled", self.on_reverse_toggled); header.append(btn_rev)
        self.btn_cram = btn_cram = Gtk.ToggleButton(icon_name="weather-storm-symbolic"); btn_cram.set_tooltip_text("Cram Mode"); btn_cram.add_css_class("flat"); btn_cram.connect("toggled", self.on_cram_toggled); header.append(btn_cram)
        self.btn_time = Gtk.ToggleButton(icon_name="alarm-symbolic", tooltip_text="Time Attack", css_classes=["flat"]); self.btn_time.connect("toggled", self.on_time_attack_toggled); header.append(self.btn_time)
        self.btn_shuf = btn_shuf = Gtk.Button(icon_name="media-playlist-shuffle-symbolic"); btn_shuf.set_tooltip_text("Shuffle"); btn_shuf.add_css_class("flat"); btn_shuf.connect("clicked", self.on_shuffle_clicked); header.append(btn_shuf)
        btn_add = Gtk.Button(icon_name="list-add-symbolic"); btn_add.set_tooltip_text("Add Card"); btn_add.add_css_class("flat"); btn_add.connect("clicked", self.on_add_clicked); header.append(btn_add)
        
        self.append(header); self.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))

        # --- CENTERED PROGRESS ROW ---
        prog_row = Gtk.CenterBox()
        prog_row.set_margin_top(5); prog_row.set_margin_bottom(5)
        
        # Center: Progress Stack
        self.prog_stack = prog_stack = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        self.progress_bar = Gtk.ProgressBar()
        self.progress_bar.set_size_request(200, -1) 
        self.progress_bar.set_halign(Gtk.Align.CENTER)
        self.lbl_progress = Gtk.Label(label="0 / 0")
        self.lbl_progress.add_css_class("progress-label")
        prog_stack.append(self.progress_bar)
        prog_stack.append(self.lbl_progress)
        
        prog_row.set_center_widget(prog_stack)
        
        # End: Edit Button
        edit_container = Gtk.Box()
        edit_container.set_margin_end(20) 
        self.btn_card_edit = Gtk.Button(icon_name="document-edit-symbolic")
        self.btn_card_edit.set_tooltip_text("Edit This Card")
        self.btn_card_edit.add_css_class("card-btn-edit")
        self.btn_card_edit.connect("clicked", self.on_edit_clicked)
        edit_container.append(self.btn_card_edit)
        
        prog_row.set_end_widget(edit_container)
        self.append(prog_row)

        # --- STAGE: the card, with the buttons below it ---
        self.card_stack = Gtk.Stack(transition_duration=250, vexpand=True, hhomogeneous=False)
        self.countdown = Gtk.Box(spacing=12, margin_top=14, margin_start=20, margin_end=20, visible=False, css_classes=["countdown"])
        self.countdown_bar = Gtk.ProgressBar(hexpand=True, valign=Gtk.Align.CENTER)
        self.lbl_countdown = Gtk.Label(width_chars=9, xalign=1)
        self.countdown.append(self.countdown_bar); self.countdown.append(self.lbl_countdown)
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        card.append(self.countdown); card.append(self.card_stack)
        self.toast_overlay = Adw.ToastOverlay(child=card) # The window's own would cover the rating buttons
        self.card_frame = Adw.Bin(child=self.toast_overlay) # Stays in place while its content changes

        self.action_stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=150)

        self.stage = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18, vexpand=True, margin_top=14, margin_bottom=20)
        self.stage.append(self.card_frame)
        self.stage.append(self.action_stack)
        height_limit = Adw.Clamp(orientation=Gtk.Orientation.VERTICAL, maximum_size=580, tightening_threshold=580, child=self.stage)
        self.append(Adw.Clamp(maximum_size=680, tightening_threshold=680, vexpand=True, child=height_limit))

    def load_cards(self):
        all_cards = db.load_deck(self.deck_id)
        self.total_cards_in_deck = len(all_cards) # <--- NEW: Track total size
        self.known_ids = {c["id"] for c in all_cards}
        if self.is_time_attack:
            playable = [c for c in all_cards if not c.get("suspended")]
            self.cards = random.sample(playable, min(len(playable), time_attack.CARDS_PER_ROUND))
        elif self.is_cram_mode: self.cards = all_cards; random.shuffle(self.cards)
        else:
            today = datetime.today().isoformat()
            due = [c for c in all_cards if not c.get("suspended") and (not c.get("next_review") or c.get("next_review") <= today)]
            self.cards = sorted(due, key=lambda c: c.get("next_review") or "0000-00-00")

    def sync_cards(self):
        """
        Picks up added, edited and deleted cards without losing our place.
        (load_cards() would drop the cards rated so far, so current_index would
        point further ahead and skip cards.)
        """
        if self.is_time_attack and not self.round: self.load_cards(); return
        saved = {c["id"]: c for c in db.load_deck(self.deck_id)}
        self.total_cards_in_deck = len(saved)
        if self.round: # Always keeps the cards it started with. New ones can be in the next round
            self.cards = [saved.get(c["id"], c) for c in self.cards]
            return
        done = [saved[c["id"]] for c in self.cards[:self.current_index] if c["id"] in saved]
        left = [saved[c["id"]] for c in self.cards[self.current_index:] if c["id"] in saved]
        new = [c for c in saved.values() if c["id"] not in self.known_ids]
        self.cards = done + left + new
        self.current_index = len(done)
        self.known_ids |= set(saved)
    
    def setup_views(self):
        # 0. Void
        page_void = Adw.StatusPage(icon_name="folder-new-symbolic", title="Empty Deck", description="This deck has no cards yet.")
        btn_add_first = Gtk.Button(label="Add Your First Card"); btn_add_first.add_css_class("pill"); btn_add_first.add_css_class("suggested-action")
        btn_add_first.connect("clicked", self.on_add_clicked); page_void.set_child(btn_add_first)
        self.card_stack.add_named(page_void, "void")

        # 1. Empty
        page = Adw.StatusPage(icon_name="edit-copy-symbolic", title="Deck Complete", description="No cards due right now.")
        btn_cram = Gtk.Button(label="Review All Cards"); btn_cram.add_css_class("pill")
        btn_cram.connect("clicked", lambda x: self.on_cram_toggled(None, force_on=True))
        btn_time = Gtk.Button(label="Time Attack", css_classes=["pill"])
        btn_time.connect("clicked", lambda b: self.btn_time.set_active(True))
        choices = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, halign=Gtk.Align.CENTER)
        choices.append(btn_cram); choices.append(btn_time); page.set_child(choices)
        self.card_stack.add_named(page, "empty")

        # 2. Done
        page_done = Adw.StatusPage(icon_name="emblem-ok-symbolic", title="Session Complete!", description="Great job!")
        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=15); vbox.set_halign(Gtk.Align.CENTER)
        row1 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10); row1.set_halign(Gtk.Align.CENTER)
        btn_close = Gtk.Button(label="Close Deck"); btn_close.add_css_class("pill"); btn_close.connect("clicked", lambda x: self.nav_callback("close", None)); row1.append(btn_close)
        btn_stats = Gtk.Button(label="Show Performance"); btn_stats.add_css_class("pill"); btn_stats.connect("clicked", lambda x: self.nav_callback("stats", self.session_stats)); row1.append(btn_stats); vbox.append(row1)
        btn_play = Gtk.Button(label="Play Again"); btn_play.add_css_class("suggested-action"); btn_play.add_css_class("pill"); btn_play.set_size_request(200, -1); btn_play.connect("clicked", lambda x: self.restart_session()); vbox.append(btn_play)
        page_done.set_child(vbox); self.card_stack.add_named(page_done, "done")

        # 3. Front
        def label(*css_classes):
            return Gtk.Label(wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, justify=Gtk.Justification.CENTER, css_classes=css_classes)

        def page(name):
            """A side of the card. It scrolls if the content is too long for the card."""
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16, valign=Gtk.Align.CENTER,
                          margin_top=24, margin_bottom=24, margin_start=24, margin_end=24)
            scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, child=box)
            self.card_stack.add_named(scroll, name)
            return box, scroll

        def picture():
            img = Gtk.Picture(content_fit=Gtk.ContentFit.SCALE_DOWN, visible=False)
            img.set_size_request(-1, 150)
            img.set_cursor(Gdk.Cursor.new_from_name("pointer", None))
            click = Gtk.GestureClick(); click.connect("pressed", self.on_image_click)
            img.add_controller(click)
            return img

        def audio_button():
            btn = Gtk.Button(icon_name="audio-volume-high-symbolic", tooltip_text="Play Audio", css_classes=["audio-btn-large"],
                             halign=Gtk.Align.CENTER, visible=False)
            btn.set_size_request(60, 60)
            btn.connect("clicked", self.on_play_card_audio)
            return btn

        box_front, self.scroll_front = page("front")
        self.img_front, self.btn_audio_front, self.lbl_front = picture(), audio_button(), label("card-text")
        self.btn_hint = Gtk.Button(label="💡 Hint", css_classes=["pill", "flat"], halign=Gtk.Align.CENTER)
        self.btn_hint.connect("clicked", self.on_hint_clicked)
        self.lbl_hint = label("hint-text")
        self.lbl_hint.set_size_request(-1, 42) # As high as the button it replaces, so the question doesn't move
        self.lbl_tags = label("dim-label", "caption")
        for widget in (self.img_front, self.btn_audio_front, self.lbl_front, self.btn_hint, self.lbl_hint, self.lbl_tags):
            box_front.append(widget)

        # 4. Back
        box_back, self.scroll_back = page("back")
        self.img_back, self.btn_audio_back = picture(), audio_button()
        self.lbl_back_ctx, self.lbl_back = label("dim-label"), label("card-text")
        divider = Gtk.Separator(halign=Gtk.Align.CENTER)
        divider.set_size_request(120, -1)
        for widget in (self.img_back, self.btn_audio_back, self.lbl_back_ctx, divider, self.lbl_back):
            box_back.append(widget)

        # 5. Buttons below the card
        self.btn_flip = Gtk.Button(label="Show Answer (Space)", css_classes=["pill", "suggested-action"], halign=Gtk.Align.CENTER)
        self.btn_flip.set_size_request(220, 52)
        self.btn_flip.connect("clicked", self.flip_card)
        self.action_stack.add_named(self.btn_flip, "flip")

        def rate_button(name, key, rating):
            content = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER)
            content.append(Gtk.Label(label=name))
            content.append(Gtk.Label(label=key, css_classes=["key"]))
            btn = Gtk.Button(child=content, css_classes=["flat", "rate-btn", name.lower()])
            btn.update_property([Gtk.AccessibleProperty.LABEL], [name])
            btn.connect("clicked", lambda b: self.rate_card(rating))
            btn_box.append(btn)
            return btn
        btn_box = Gtk.Box(spacing=12, homogeneous=True)
        self.btn_good = rate_button("Good", "1", 3)
        rate_button("Hard", "2", 2)
        rate_button("Miss", "3", 1)
        self.action_stack.add_named(btn_box, "rate")

        # 6. Time attack: before and after a round
        def button(label, action, *css_classes):
            btn = Gtk.Button(label=label, css_classes=["pill", *css_classes], halign=Gtk.Align.CENTER)
            btn.connect("clicked", lambda b: action())
            return btn

        self.page_setup = Adw.StatusPage(icon_name="alarm-symbolic", title="Time Attack", css_classes=["compact"])
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18, halign=Gtk.Align.CENTER)
        limits = Gtk.Box(css_classes=["linked"], halign=Gtk.Align.CENTER)
        self.time_limit = db.load_time_limit()
        first = None
        for seconds in time_attack.LIMITS:
            btn = Gtk.ToggleButton(label=f"{seconds} s", group=first, active=seconds == self.time_limit)
            btn.set_size_request(64, -1)
            btn.update_property([Gtk.AccessibleProperty.LABEL], [f"{seconds} seconds per card"])
            btn.connect("toggled", self.on_time_limit_toggled, seconds)
            limits.append(btn)
            first = first or btn
        self.lbl_record = Gtk.Label(css_classes=["dim-label"], wrap=True, justify=Gtk.Justification.CENTER)
        self.btn_start = button("Start", self.start_round, "suggested-action")
        self.btn_start.set_size_request(200, -1)
        for widget in (limits, self.lbl_record, self.btn_start): box.append(widget)
        self.page_setup.set_child(box); self.card_stack.add_named(self.page_setup, "setup")

        self.page_result = Adw.StatusPage(icon_name="alarm-symbolic", css_classes=["compact"])
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=15, halign=Gtk.Align.CENTER)
        row = Gtk.Box(spacing=10, halign=Gtk.Align.CENTER)
        row.append(button("Change Time", self.close_round))
        row.append(button("Exit", lambda: self.btn_time.set_active(False)))
        btn_again = button("Play Again", self.start_round, "suggested-action"); btn_again.set_size_request(200, -1)
        box.append(row); box.append(btn_again)
        self.page_result.set_child(box); self.card_stack.add_named(self.page_result, "result")

    def show_page(self, name):
        """Shows a side of the card, or one of the messages (which aren't on a card)."""
        is_card = name in ("front", "back")
        # The answer fades in on the same card. A new card slides in.
        self.card_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE if name == "back" else Gtk.StackTransitionType.SLIDE_LEFT)
        if is_card: self.card_frame.add_css_class("study-card")
        else: self.card_frame.remove_css_class("study-card")
        margin = 16 if is_card else 0 # The messages need the full width on phones
        self.stage.set_margin_start(margin); self.stage.set_margin_end(margin)
        self.action_stack.set_visible(is_card)
        self.countdown.set_visible(is_card and bool(self.round))
        if is_card: self.action_stack.set_visible_child_name("rate" if name == "back" else "flip")
        self.card_stack.set_visible_child_name(name)

    def show_message(self, text):
        self.toast_overlay.add_toast(Adw.Toast.new(text))

    def set_edge(self, color):
        """Makes the card's edge glow: "good", "hard", "miss", "hint", or None."""
        for css_class in ("good", "hard", "miss", "hint"):
            if css_class == color: self.card_frame.add_css_class(css_class)
            else: self.card_frame.remove_css_class(css_class)

    @property
    def card_is_shown(self): return self.card_stack.get_visible_child_name() in ("front", "back")

    def refresh_view(self):
        # Reset input lock so user can interact with the new card
        self.input_locked = False 
        
        self.hint_used = False
        self.no_good_reason = None
        self.set_edge(None)
        total = len(self.cards)
        
        # Update progress bar logic...
        if total > 0: self.progress_bar.set_fraction(self.current_index / total); self.lbl_progress.set_label(f"{self.current_index + 1} / {total}")
        else: self.progress_bar.set_fraction(0); self.lbl_progress.set_label("0 / 0")
        
        is_setup = self.is_time_attack and not self.round
        self.prog_stack.set_visible(not is_setup)
        self.btn_card_edit.set_visible(bool(self.cards) and self.current_index < len(self.cards) and not is_setup)
        self.btn_card_edit.set_sensitive(not self.round) # The dialog would show the answer
        for btn in (self.btn_cram, self.btn_shuf): btn.set_sensitive(not self.is_time_attack)
        self.btn_rev.set_sensitive(not self.round or self.current_index >= total)
        
        if self.total_cards_in_deck == 0: 
            self.show_page("void")
            self.lbl_progress.set_label("0 / 0")
            return

        if is_setup: self.show_setup(); return

        if not self.cards: self.show_page("empty"); return

        # --- FIX: DOUBLE AUDIO PREVENTION ---
        if self.current_index >= len(self.cards): 
            self.show_page("result" if self.round else "done")
            self.lbl_progress.set_label(f"{total} / {total}")
            
            # Only play sound if NOT already finished
            if not self.has_finished_deck:
                self.has_finished_deck = True
                self.play_sound("cheering")
            return
        # ------------------------------------

        # Reset finish flag if we are viewing cards again
        self.has_finished_deck = False
        
        self.fill_card()
        for scroll in (self.scroll_front, self.scroll_back): scroll.get_vadjustment().set_value(0)
        self.is_flipped = False
        self.show_page("front")
        if self.round: self.round.ask(); self.update_clock()
        if self.get_mapped(): self.focus_card() # Don't steal focus if another screen is open

    def fill_card(self):
        card = self.cards[self.current_index]
        f_text = card["back"] if self.is_reverse_mode else card["front"]; b_text = card["front"] if self.is_reverse_mode else card["back"]
        self.lbl_front.set_markup(db.format_text(f_text)); self.lbl_back_ctx.set_markup(db.format_text(f_text)); self.lbl_back.set_markup(db.format_text(b_text))
        tags = card.get("tags", []); self.lbl_tags.set_text("#" + " #".join(tags)) if tags else self.lbl_tags.set_text("")
        hint_txt = card.get("hint", ""); self.btn_hint.set_visible(bool(hint_txt)); self.lbl_hint.set_text(hint_txt); self.lbl_hint.set_visible(False)
        
        # Image Logic
        img_visible = False
        self.current_img_path = None # Reset tracker
        if card.get("image"):
            path = db.get_asset_path(card["image"])
            if path and os.path.exists(path): 
                self.img_front.set_filename(path)
                self.img_back.set_filename(path)
                self.current_img_path = path # Store for lightbox
                img_visible = True
        self.img_front.set_visible(img_visible)
        self.img_back.set_visible(img_visible)

        audio_visible = False
        if card.get("audio") and db.get_asset_path(card["audio"]): audio_visible = True
        self.btn_audio_front.set_visible(audio_visible); self.btn_audio_back.set_visible(audio_visible)

    def focus_card(self):
        """Makes the study shortcuts (Space, 1, 2, 3) work without clicking the card first."""
        page = self.card_stack.get_visible_child_name()
        if page == "front": self.btn_flip.grab_focus()
        elif page == "setup": self.btn_start.grab_focus()

    def on_hint_clicked(self, btn):
        self.hint_used = True
        self.no_good_reason = "'Good' isn't available after using a hint."
        self.btn_hint.set_visible(False); self.lbl_hint.set_visible(True)
        self.set_edge("hint") # Until it's rated
        self.focus_card() # The focused button is gone
    
    def flip_card(self, *args):
        # Prevent flipping if already locked (though unlikely here)
        if self.input_locked or self.is_editing or not self.card_is_shown: return
        self.show_answer()

    def show_answer(self):
        is_late = bool(self.round) and not self.round.answer()
        if is_late: self.no_good_reason = "'Good' isn't available after the time ran out."
        focus = self.get_root().get_focus() if self.get_root() else None
        self.play_sound("flip")
        self.is_flipped = True
        self.show_page("back")
        self.btn_card_edit.set_sensitive(True)
        self.update_clock()
        # When time runs out, someone could be using another part of the window
        if not is_late or not focus or focus.is_ancestor(self): self.scroll_back.grab_focus() # Otherwise "Good" gets the focus, and pressing Space again would rate the card

        self.btn_good.set_sensitive(not self.no_good_reason)
        self.btn_good.set_tooltip_text(self.no_good_reason or "")

        # FIX: Lock input for 300ms to prevent ghost clicks on grading buttons.
        # Longer when time runs out: a click on "Show Answer" may already be on its way,
        # and "Hard" is now in the same place.
        self.input_locked = True
        GLib.timeout_add(700 if is_late else 300, self._unlock_input)

    def _unlock_input(self):
        self.input_locked = False
        return False

    def setup_gestures(self):
        # Swipe Controller (Left/Right/Up)
        swipe = Gtk.GestureSwipe()
        # Note: GestureSwipe automatically detects X/Y velocity.
        # We handle direction logic inside on_swipe instead.
        swipe.connect("swipe", self.on_swipe)
        self.add_controller(swipe)

    def on_swipe(self, controller, vel_x, vel_y):
        if self.input_locked or self.is_editing or not self.card_is_shown: return
        
        # Only handle swipes if we are looking at the BACK of a card
        if not self.is_flipped: 
            return

        # Check if the swipe is vertical or horizontal
        if abs(vel_y) > abs(vel_x):
            # VERTICAL SWIPE
            if vel_y < 0: # Swipe Up -> Hard
                self.rate_card(2)
        else:
            # HORIZONTAL SWIPE
            if vel_x > 0: # Swipe Right -> Good
                if self.no_good_reason: self.show_message(self.no_good_reason)
                else: self.rate_card(3)
            elif vel_x < 0: # Swipe Left -> Miss
                self.rate_card(1)

    def rate_card(self, rating):
        # 1. Check Lock
        if self.input_locked or self.is_editing or not self.card_is_shown: return
        
        # 2. LOCK IMMEDIATELY to prevent accidental swipes (e.g. "Good" click + micro-swipe up)
        self.input_locked = True 
        
        self.set_edge({3: "good", 2: "hard", 1: "miss"}[rating])

        def fade_out():
            self.pending_rating = None # This timer is already ending
            self._finalize_rating(rating)
            return False

        self.pending_rating = (rating, GLib.timeout_add(150, fade_out))

    def finish_pending_rating(self):
        """
        Saves a rating that is still waiting for its flash to end. Call this before
        changing the cards or their order, or the rating would go to the wrong card.
        """
        if not self.pending_rating: return
        rating, timer = self.pending_rating
        self.pending_rating = None
        GLib.source_remove(timer)
        self._finalize_rating(rating)

    def _finalize_rating(self, rating):
        if rating == 3: self.play_sound("good")
        elif rating == 1: self.play_sound("miss")
        
        self.session_stats["total"] += 1
        if rating == 3: self.session_stats["good"] += 1
        elif rating == 2: self.session_stats["hard"] += 1
        elif rating == 1: self.session_stats["miss"] += 1
        
        if self.round: # Practice: isn't saved, and doesn't change when the card is due
            self.round.rate(rating)
            if self.current_index + 1 == len(self.cards): self.finish_round()
        elif not self.is_cram_mode:
            is_leech = db.update_card_progress(self.cards[self.current_index]["id"], rating, self.session_id, self.hint_used)
            if is_leech:
                self.show_message("Card suspended after 8 misses in a row. You can unsuspend it in Edit Deck.")
            
            if self.nav_callback: self.nav_callback("progress", None)

        self.current_index += 1
        self.refresh_view()

    def play_sound(self, type):
        settings = db.load_settings()
        if not settings.get("sound_enabled", True): return

        # 1. Locate the App's Assets Folder
        # This works in Flatpak (/app/share/flipstack/assets) AND Local (flipstack/assets)
        app_install_dir = os.path.dirname(os.path.abspath(__file__))
        app_assets_dir = os.path.join(app_install_dir, "assets", "sounds")

        # 2. Define our bundled sounds
        # Note: We renamed them to simple names (good.oga, miss.oga) when copying
        sound_map = {
            "good": os.path.join(app_assets_dir, "good.oga"),
            "miss": os.path.join(app_assets_dir, "miss.oga"),
            "flip": os.path.join(app_assets_dir, "flip.wav"),
            #New: Cheering sound on session complete
            "cheering": os.path.join(app_assets_dir, "cheering.wav")
        }

        # 3. Play
        target_path = sound_map.get(type)
        if target_path and os.path.exists(target_path):
            threading.Thread(target=lambda: subprocess.run(["paplay", target_path], stderr=subprocess.DEVNULL), daemon=True).start()
        else:
            print(f"Sound Warning: Missing asset '{target_path}'")
    
    def on_play_card_audio(self, btn):
        if not self.cards: return
        card = self.cards[self.current_index]
        if card.get("audio"):
            path = db.get_asset_path(card["audio"])
            if path and os.path.exists(path): threading.Thread(target=lambda: subprocess.run(["paplay", path]), daemon=True).start()
    
    def on_speak_clicked(self, btn):
        if not self.cards: return
        card = self.cards[self.current_index]
        if card.get("audio") and db.get_asset_path(card["audio"]): self.on_play_card_audio(None); return
        text = card["back"] if self.is_flipped else card["front"]
        if self.is_reverse_mode: text = card["front"] if self.is_flipped else card["back"]
        threading.Thread(target=lambda: subprocess.run(["spd-say", text]), daemon=True).start()
    
    # FIXED: Restart session also resets stats WITH ID
    def restart_session(self): 
        self.has_finished_deck = False # <--- Reset flag
        self.current_index = 0
        self.session_id = str(uuid.uuid4())
        self.session_stats = {"good": 0, "hard": 0, "miss": 0, "total": 0, "session_id": self.session_id}
        self.load_cards()
        self.refresh_view()
    
    def on_reverse_toggled(self, btn): self.finish_pending_rating(); self.is_reverse_mode = btn.get_active(); self.refresh_view()
    
    def on_cram_toggled(self, btn, force_on=False):
        self.finish_pending_rating()
        self.has_finished_deck = False # <--- Reset flag
        if force_on: self.is_cram_mode = True
        else: self.is_cram_mode = btn.get_active()
        self.current_index = 0; self.load_cards(); self.refresh_view()
    
    def on_shuffle_clicked(self, btn):
        self.finish_pending_rating()
        if not self.cards: return
        rem = self.cards[self.current_index:]; done = self.cards[:self.current_index]; random.shuffle(rem); self.cards = done + rem; self.refresh_view(); self.show_message("Cards Shuffled")
    
    def on_key_pressed(self, controller, keyval, keycode, state):
        if self.input_locked or self.is_editing or not self.card_is_shown: return False

        if keyval == Gdk.KEY_space and not self.is_flipped: 
            self.flip_card()
            return True
            
        if keyval in (Gdk.KEY_Up, Gdk.KEY_Down): # For text that is too long for the card
            scroll = self.scroll_back if self.is_flipped else self.scroll_front
            scroll.emit("scroll-child", Gtk.ScrollType.STEP_UP if keyval == Gdk.KEY_Up else Gtk.ScrollType.STEP_DOWN, False)
            return True

        if self.is_flipped:
            if keyval == Gdk.KEY_1:
                if self.no_good_reason: self.show_message(self.no_good_reason)
                else: self.rate_card(3)
                return True
            if keyval == Gdk.KEY_2: self.rate_card(2); return True
            if keyval == Gdk.KEY_3: self.rate_card(1); return True
        return False
    
    # --- TIME ATTACK ---
    def on_time_attack_toggled(self, btn):
        self.finish_pending_rating()
        self.is_time_attack = btn.get_active()
        self.close_round()

    def close_round(self):
        """Back to the choice of time, or to the usual cards when time attack is off."""
        self.round = None
        self.update_clock()
        self.has_finished_deck = False
        self.current_index = 0
        self.load_cards(); self.refresh_view()
        if self.get_mapped(): self.focus_card()

    def on_time_limit_toggled(self, btn, seconds):
        if not btn.get_active(): return
        self.time_limit = seconds
        db.save_time_limit(seconds)
        self.show_setup()

    def describe_record(self):
        record = db.load_time_attack_record(self.deck_id, self.time_limit)
        return f"{record['known']} of {record['total']}, {record['average']:.1f} s on average" if record else None

    def show_setup(self):
        count = len(self.cards)
        cards = f"{count} random cards" if count == time_attack.CARDS_PER_ROUND else f"{count} cards" if count != 1 else "1 card"
        self.page_setup.set_description(f"{cards}. Know each answer before its time runs out.\nJust practice: your schedule stays the same."
                                        if count else "All cards in this deck are suspended.")
        record = self.describe_record()
        self.lbl_record.set_label(f"Your record: {record}" if record else "No record yet for this time")
        self.btn_start.set_sensitive(count > 0)
        self.show_page("setup")

    def start_round(self):
        self.load_cards() # Draws other cards
        if not self.cards: self.close_round(); return
        self.round = time_attack.Round(self.time_limit, len(self.cards))
        self.has_finished_deck = False
        self.current_index = 0
        self.refresh_view()

    def finish_round(self):
        r = self.round
        had_record = self.describe_record() is not None
        is_record = db.save_time_attack_result(self.deck_id, r.seconds, r.known, r.total, r.average)
        self.page_result.set_title(f"{r.known} of {r.total} known in time")
        details = [f"{r.average:.1f} s on average"] if r.average is not None else []
        if r.best_run > 1: details.append(f"{r.best_run} in a row")
        record = self.describe_record()
        if is_record: details.append("\n🏆 New record!" if had_record else "\nThat's your record to beat.")
        elif record: details.append(f"\nYour record: {record}")
        self.page_result.set_description(" · ".join(details).replace(" · \n", "\n").strip())

    def on_map(self, *args):
        self.window = self.get_root()
        self.window_handler = self.window.connect("notify::is-active", self.update_clock)
        self.update_clock()

    def on_unmap(self, *args):
        self.window.disconnect(self.window_handler)
        self.update_clock()

    def is_in_use(self): return self.get_mapped() and self.get_root().is_active()

    def update_clock(self, *args):
        """Runs the countdown while a question can be answered, and pauses it otherwise."""
        is_running = bool(self.round) and self.current_index < len(self.cards) and not self.is_flipped \
                     and not self.is_editing and self.is_in_use()
        if is_running:
            self.round.resume()
            if not self.clock_tick: self.clock_tick = self.add_tick_callback(self.on_clock_tick)
        else:
            if self.round: self.round.pause()
            if self.clock_tick: self.remove_tick_callback(self.clock_tick); self.clock_tick = 0
        if self.round: self.show_time()

    def on_clock_tick(self, *args):
        self.show_time()
        if self.round.left > 0: return GLib.SOURCE_CONTINUE
        self.clock_tick = 0
        self.show_answer()
        return GLib.SOURCE_REMOVE

    def show_time(self):
        r, share = self.round, self.round.left / self.round.seconds
        self.countdown_bar.set_fraction(share)
        for css_class, is_on in (("low", 0.2 < share <= 0.5), ("critical", share <= 0.2)):
            if is_on: self.countdown.add_css_class(css_class)
            else: self.countdown.remove_css_class(css_class)
        self.lbl_countdown.set_label("Time's up" if r.in_time is False else f"{r.used:.1f} s" if r.in_time
                                     else f"{math.ceil(r.left)} s" if r.is_running else "Paused")

    def on_add_clicked(self, *args): self.finish_pending_rating(); self.show_card_dialog(mode="add")
    
    def on_edit_clicked(self, *args):
        self.finish_pending_rating()
        if not self.cards or self.current_index >= len(self.cards): return
        card = self.cards[self.current_index]; self.show_card_dialog(mode="edit", card=card)

    def show_card_dialog(self, mode, card=None):
        self.is_editing = True # <--- LOCK INPUTS IMMEDIATELY
        self.update_clock()
        title = "Add Card" if mode == "add" else "Edit Card"
        d = Adw.MessageDialog(heading=title, transient_for=self.get_root())
        d.set_modal(True)
        d.add_response("cancel", "Cancel")
        d.add_response("save", "Save")
        d.set_response_appearance("save", Adw.ResponseAppearance.SUGGESTED)
        
        # Responsive Height Check
        win_width = self.get_root().get_width()
        is_narrow = win_width < 500
        box_height = 90 if is_narrow else 150
        
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        
        # Front
        box.append(Gtk.Label(label="Front", xalign=0))
        tf = Gtk.TextView(); tf.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        tf.set_left_margin(10); tf.set_right_margin(10)
        tf.set_top_margin(10); tf.set_bottom_margin(10)
        if card: tf.get_buffer().set_text(card.get("front", ""))

        scroll_f = Gtk.ScrolledWindow(min_content_height=box_height) 
        scroll_f.set_propagate_natural_height(True)
        scroll_f.set_hexpand(True)
        scroll_f.set_child(tf)
        box.append(Gtk.Frame(child=scroll_f))
        
        # Back
        box.append(Gtk.Label(label="Back", xalign=0))
        tb = Gtk.TextView(); tb.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        tb.set_left_margin(10); tb.set_right_margin(10)
        tb.set_top_margin(10); tb.set_bottom_margin(10)
        if card: tb.get_buffer().set_text(card.get("back", ""))

        scroll_b = Gtk.ScrolledWindow(min_content_height=box_height)
        scroll_b.set_propagate_natural_height(True)
        scroll_b.set_hexpand(True)
        scroll_b.set_child(tb)
        box.append(Gtk.Frame(child=scroll_b))
        
        # Metadata
        box.append(Gtk.Label(label="Hint (Optional)", xalign=0)); th = Gtk.Entry()
        if card: th.set_text(card.get("hint", ""))
        box.append(th)
        box.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))
        box.append(Gtk.Label(label="Tags (comma separated)", xalign=0)); ent_tags = Gtk.Entry() 
        if card: ent_tags.set_text(", ".join(card.get("tags", [])))
        box.append(ent_tags)

        self.temp_img = card.get("image") if card else None
        self.temp_aud = card.get("audio") if card else None

        # Media Rows
        row_img = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        lbl_img = Gtk.Label(label=os.path.basename(self.temp_img) if self.temp_img else "No Image", hexpand=True, xalign=0)
        lbl_img.set_ellipsize(3)
        btn_img_del = Gtk.Button(icon_name="user-trash-symbolic", visible=bool(self.temp_img))
        btn_img_add = Gtk.Button(icon_name="insert-image-symbolic")
        
        def on_img_del(b): self.temp_img = None; lbl_img.set_label("No Image"); btn_img_del.set_visible(False)
        def on_img_pick(b): self.pick_file("image", lambda p: setattr(self, 'temp_img', p) or lbl_img.set_label(os.path.basename(p)) or btn_img_del.set_visible(True))
        btn_img_del.connect("clicked", on_img_del); btn_img_add.connect("clicked", on_img_pick)
        row_img.append(lbl_img); row_img.append(btn_img_add); row_img.append(btn_img_del); box.append(row_img)

        row_aud = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        lbl_aud = Gtk.Label(label=os.path.basename(self.temp_aud) if self.temp_aud else "No Audio", hexpand=True, xalign=0)
        lbl_aud.set_ellipsize(3)
        btn_aud_del = Gtk.Button(icon_name="user-trash-symbolic", visible=bool(self.temp_aud))
        btn_aud_add = Gtk.Button(icon_name="audio-volume-high-symbolic")
        
        def on_aud_del(b): self.temp_aud = None; lbl_aud.set_label("No Audio"); btn_aud_del.set_visible(False)
        def on_aud_pick(b): self.pick_file("audio", lambda p: setattr(self, 'temp_aud', p) or lbl_aud.set_label(os.path.basename(p)) or btn_aud_del.set_visible(True))
        btn_aud_del.connect("clicked", on_aud_del); btn_aud_add.connect("clicked", on_aud_pick)
        row_aud.append(lbl_aud); row_aud.append(btn_aud_add); row_aud.append(btn_aud_del); box.append(row_aud)

        # FIX: Layout Inversion (Scroll -> Clamp -> Content)
        # This puts the scrollbar at the dialog edge, not overlaying text.
        scroll_main = Gtk.ScrolledWindow()
        scroll_main.set_propagate_natural_height(True)
        scroll_main.set_max_content_height(500) 

        clamp = Adw.Clamp(maximum_size=800)
        # Add padding to keep text off the scrollbar
        clamp.set_margin_start(12); clamp.set_margin_end(12); clamp.set_margin_bottom(12)
        clamp.set_child(box)
        
        scroll_main.set_child(clamp)
        d.set_extra_child(scroll_main)

        def on_r(dlg, res):
            if res == "save":
                bf, bb = tf.get_buffer(), tb.get_buffer()
                f = bf.get_text(bf.get_start_iter(), bf.get_end_iter(), True).strip()
                b = bb.get_text(bb.get_start_iter(), bb.get_end_iter(), True).strip()
                tags = [t.strip() for t in ent_tags.get_text().split(",") if t.strip()]
                hint_val = th.get_text().strip()
                if f and b:
                    if mode == "add": db.add_card_to_deck(self.deck_id, f, b, self.temp_img, self.temp_aud, tags, hint_val)
                    else: db.edit_card(card["id"], f, b, self.temp_img, self.temp_aud, tags, card.get("suspended", False), hint_val)
                    self.sync_cards()
                    if not self.round: self.refresh_view()
                    elif mode == "edit": self.fill_card() # Stays on the answer
            
            # --- UNLOCK LOGIC ---
            # We delay unlocking slightly to swallow any "Enter/Space" key release events 
            # that triggered the Save button, preventing them from flipping the card underneath.
            def unlock():
                self.is_editing = False
                self.update_clock()
                return False
            GLib.timeout_add(200, unlock) 
            
        d.connect("response", on_r)
        d.present()

    def pick_file(self, type_hint, callback):
        if hasattr(Gtk, "FileDialog"):
            d = Gtk.FileDialog(); f = Gtk.FileFilter()
            if type_hint == "image": f.set_name("Images"); f.add_pixbuf_formats()
            elif type_hint == "audio": f.set_name("Audio"); f.add_mime_type("audio/*")
            filters = Gio.ListStore.new(Gtk.FileFilter); filters.append(f); d.set_filters(filters); d.set_default_filter(f)
            def on_o(f, r):
                try: 
                    res = f.open_finish(r)
                    if res: 
                        path = res.get_path()
                        if type_hint == "audio" and os.path.getsize(path) > 10 * 1024 * 1024: self.show_message("File too large! Max 10MB."); return
                        callback(path)
                except: pass
            d.open(self.get_root(), None, on_o)

            # --- NEW: LIGHTBOX METHODS ---
    def on_image_click(self, gesture, n_press, x, y):
        if self.current_img_path:
            self.show_lightbox(self.current_img_path)

    def show_lightbox(self, path):
        # Create a modal window
        win = Adw.Window(title="Image View")
        win.set_modal(True)
        win.set_transient_for(self.get_root())
        
        # Adaptive size (90% of screen)
        root_w = self.get_root().get_width()
        root_h = self.get_root().get_height()
        win.set_default_size(int(root_w * 0.9), int(root_h * 0.9))
        
        # Toolbar
        tb_view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        tb_view.add_top_bar(header)
        
        # FIX: Add a container with margins to act as a "Matte"
        # This forces a 20px gap around the image so it never touches the border
        matte = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        matte.set_margin_top(20)
        matte.set_margin_bottom(20)
        matte.set_margin_start(20)
        matte.set_margin_end(20)
        
        # The Picture
        pic = Gtk.Picture.new_for_filename(path)
        # CONTAIN ensures the aspect ratio is preserved
        pic.set_content_fit(Gtk.ContentFit.CONTAIN)
        # can_shrink is crucial to stop it from forcing the window larger
        pic.set_can_shrink(True) 
        
        # Expand to fill the "matte" box (minus the margins)
        pic.set_hexpand(True)
        pic.set_vexpand(True)
        
        matte.append(pic)
        tb_view.set_content(matte)
        
        win.set_content(tb_view)
        win.present()