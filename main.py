import sys
import os
import re
import traceback

# Force 'gl' renderer (Restored from your working version)
os.environ["GSK_RENDERER"] = "gl"

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
gi.require_version('PangoCairo', '1.0')

from gi.repository import Gtk, Adw, Gio, Gdk, GObject, GLib, Pango, PangoCairo

# Import your local modules
import data_engine as db
import study_session 
import deck_editor
import performance_view 
import dashboard_view 

def choose_backup(parent, callback):
    """Asks for a backup ZIP and calls callback(path), unless it's cancelled."""
    d = Gtk.FileDialog(title="Choose a Backup")
    f_zip = Gtk.FileFilter(); f_zip.set_name("FlipStack Backup"); f_zip.add_pattern("*.zip")
    filters = Gio.ListStore.new(Gtk.FileFilter); filters.append(f_zip)
    d.set_filters(filters)
    d.set_initial_folder(Gio.File.new_for_path(db.BACKUP_DIR))
    def on_open(d, res):
        try: f = d.open_finish(res)
        except GLib.Error: return # Cancelled
        if f and f.get_path(): callback(f.get_path())
    d.open(parent, None, on_open)

class LibraryErrorWindow(Adw.ApplicationWindow):
    """Shown instead of the main window when the library can't be opened."""
    def __init__(self, app, error):
        super().__init__(application=app, title="FlipStack")
        self.set_default_size(600, 450)
        self.page = Adw.StatusPage(icon_name="dialog-warning-symbolic", title="Couldn't Open Your Library")
        self.page.set_description(GLib.markup_escape_text(f"{error}\n\nYour data is in {db.BASE_DIR}"))
        if error.is_damaged:
            btn = Gtk.Button(label="Restore Backup…", halign=Gtk.Align.CENTER, css_classes=["pill", "suggested-action"])
            btn.connect("clicked", lambda b: choose_backup(self, self.restore_from))
            self.page.set_child(btn)
        view = Adw.ToolbarView(content=self.page)
        view.add_top_bar(Adw.HeaderBar())
        self.set_content(view)

    def restore_from(self, path):
        if db.restore_backup(path):
            FlipStackWindow(self.get_application()).present() # First, or the app would quit
            self.destroy()
        else:
            self.page.set_title("Restore Failed")
            self.page.set_description("That file isn't a usable FlipStack backup. You can try another one.")

class FlipStackWindow(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="FlipStack")

        # --- APP ID & ICONS ---
        self.set_startup_id("io.github.dagaza.FlipStack")
        GLib.set_prgname("io.github.dagaza.FlipStack")
        
        # Set minimum size to support 360px mobile width
        self.set_size_request(360, 600) 
        self.set_default_size(1100, 750)

        # --- THEME & STYLES ---
        self.settings = db.load_settings()
        self.apply_theme_settings()
        self.load_css_providers()

        # --- ACTIONS ---
        self.setup_actions()

        # --- MAIN LAYOUT ---
        self.split_view = Adw.NavigationSplitView()
        self.split_view.set_min_sidebar_width(360)
        self.split_view.set_max_sidebar_width(360)
        
        # --- 1. SIDEBAR PAGE (The "Library") ---
        self.sidebar_page = Adw.NavigationPage(title="Library", tag="sidebar")
        
        sidebar_toolbar_view = Adw.ToolbarView()
        
        # === ROW 1: HEADER BAR (Logo + Window Controls) ===
        header_bar = Adw.HeaderBar()
        header_bar.set_show_title(False)
        header_bar.add_css_class("flat")
        
        # Logo
        base_dir = os.path.dirname(os.path.abspath(__file__))
        logo_path = os.path.join(base_dir, "assets", "icons", "io.github.dagaza.FlipStack.svg")
        if os.path.exists(logo_path):
            logo_img = Gtk.Image.new_from_file(logo_path)
        else:
            logo_img = Gtk.Image.new_from_icon_name("applications-science-symbolic")
        logo_img.set_pixel_size(24)
        logo_img.set_margin_start(4)
        header_bar.pack_start(logo_img)
        
        sidebar_toolbar_view.add_top_bar(header_bar)

        # === ROW 2: TOOLBAR (Buttons) ===
        toolbar_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        toolbar_box.add_css_class("toolbar")
        toolbar_box.set_margin_bottom(8)
        toolbar_box.set_margin_start(8); toolbar_box.set_margin_end(8)
        
        # 1. Home
        self.btn_dash = Gtk.Button(icon_name="go-home-symbolic", css_classes=["flat"])
        self.btn_dash.set_tooltip_text("Dashboard")
        self.btn_dash.connect("clicked", self.on_dashboard_clicked)
        toolbar_box.append(self.btn_dash)

        # 2. Search
        self.btn_search_toggle = Gtk.ToggleButton(icon_name="system-search-symbolic", css_classes=["flat"])
        self.btn_search_toggle.set_tooltip_text("Toggle Search")
        self.btn_search_toggle.connect("toggled", self.on_search_toggled)
        toolbar_box.append(self.btn_search_toggle)

        # 3. Theme
        self.btn_theme = Gtk.Button(icon_name="weather-clear-night-symbolic", css_classes=["flat"])
        self.btn_theme.set_tooltip_text("Toggle Theme")
        self.btn_theme.connect("clicked", self.on_theme_toggle)
        toolbar_box.append(self.btn_theme)

        # 4. Sound
        self.btn_sound = Gtk.Button(css_classes=["flat"])
        self.btn_sound.set_tooltip_text("Toggle Sound")
        self.update_sound_icon() 
        self.btn_sound.connect("clicked", self.on_sound_toggle)
        toolbar_box.append(self.btn_sound)

        # Spacer (Pushes Menu to right)
        toolbar_box.append(Gtk.Label(hexpand=True))

        # 5. Menu (Hamburger)
        menu_model = Gio.Menu()
        
        def append_menu_item(menu, label, action, icon_name):
            item = Gio.MenuItem.new(label, action)
            icon = Gio.ThemedIcon.new(icon_name)
            item.set_icon(icon)
            menu.append_item(item)

        # Section 1: Create
        sec_create = Gio.Menu()
        append_menu_item(sec_create, "New Deck", "win.new_deck", "list-add-symbolic")
        append_menu_item(sec_create, "New Category", "win.new_category", "folder-new-symbolic")
        menu_model.append_section(None, sec_create)
        
        # Section 2: Data
        sec_data = Gio.Menu()
        append_menu_item(sec_data, "Import Deck", "win.import_deck", "document-open-symbolic")
        append_menu_item(sec_data, "Export Deck", "win.export_deck", "document-save-symbolic")
        append_menu_item(sec_data, "Backup Data", "win.backup_data", "document-save-as-symbolic")
        append_menu_item(sec_data, "Restore Backup", "win.restore_backup", "document-revert-symbolic")
        menu_model.append_section(None, sec_data)

        # Section 3: Preferences & Help
        sec_pref = Gio.Menu()
        append_menu_item(sec_pref, "Text Settings", "win.text_settings", "preferences-desktop-font-symbolic")
        append_menu_item(sec_pref, "Help", "win.help", "help-about-symbolic")
        menu_model.append_section(None, sec_pref)

        self.btn_menu = Gtk.MenuButton(icon_name="open-menu-symbolic")
        self.btn_menu.set_menu_model(menu_model)
        self.btn_menu.set_tooltip_text("Menu")
        toolbar_box.append(self.btn_menu)

        sidebar_toolbar_view.add_top_bar(toolbar_box)

        # === SIDEBAR CONTENT ===
        sidebar_content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        
        # --- Search Bar Setup ---
        self.search_revealer = Gtk.Revealer()
        self.search_revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_DOWN)
        
        # Container for Entry + Button
        search_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        search_box.set_margin_start(10); search_box.set_margin_end(10); search_box.set_margin_bottom(10)
        
        # 1. The Input Field
        self.search_entry = Gtk.Entry(placeholder_text="Search decks, cards, tags...")
        self.search_entry.set_hexpand(True)
        
        # FIX: The "activate" signal is the standard way to catch "Enter" on a Gtk.Entry
        self.search_entry.connect("activate", self.on_search_trigger)
        
        # 2. The "Go" Button
        btn_go_search = Gtk.Button(label="Go")
        btn_go_search.add_css_class("suggested-action") 
        btn_go_search.set_tooltip_text("Run Search")
        btn_go_search.connect("clicked", self.on_search_trigger)
        
        search_box.append(self.search_entry)
        search_box.append(btn_go_search)
        
        self.search_revealer.set_child(search_box)
        sidebar_content_box.append(self.search_revealer)

        # Deck List
        self.sidebar_scroll = Gtk.ScrolledWindow()
        self.sidebar_scroll.set_vexpand(True)
        self.deck_list = Gtk.ListBox()
        self.deck_list.add_css_class("navigation-sidebar")
        self.deck_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        
        # --- FIX FOR MOBILE NAVIGATION ---
        # 1. Enable activation on single click (standard for mobile lists)
        self.deck_list.set_activate_on_single_click(True)
        
        # 2. Connect to 'row-activated' instead of 'row-selected'
        # This ensures the action fires even if you tap the already-selected row.
        self.deck_list.connect("row-activated", self.on_deck_selected)
        # ---------------------------------
        
        self.sidebar_scroll.set_child(self.deck_list)
        sidebar_content_box.append(self.sidebar_scroll)
        
        sidebar_toolbar_view.set_content(sidebar_content_box)
        self.sidebar_page.set_child(sidebar_toolbar_view)
        self.split_view.set_sidebar(self.sidebar_page)


        # --- 2. CONTENT PAGE ---
        self.content_page = Adw.NavigationPage(title="Dashboard", tag="content")
        
        content_toolbar_view = Adw.ToolbarView()
        self.content_header = Adw.HeaderBar()
        content_toolbar_view.add_top_bar(self.content_header)
        
        self.content_stack = Gtk.Stack()
        self.content_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.content_stack.set_vexpand(True)
        self.content_stack.set_hexpand(True)
        
        # Dashboard Scrolling
        self.dash_scroll = Gtk.ScrolledWindow()
        self.dash_scroll.set_vexpand(True)
        self.dash_scroll.set_hexpand(True)
        self.dash_scroll.set_min_content_height(400)
        self.dash_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        
        self.dash_view = dashboard_view.DashboardView()
        self.dash_view.set_vexpand(True) 
        
        self.dash_scroll.set_child(self.dash_view)
        self.content_stack.add_named(self.dash_scroll, "dashboard")
        
        self.search_view = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        # FIX: Ensure search view expands
        self.search_view.set_vexpand(True)
        
        self.search_results_list = Gtk.ListBox(); self.search_results_list.add_css_class("boxed-list")
        
        s_s = Gtk.ScrolledWindow()
        # FIX: Ensure scrolled window expands
        s_s.set_vexpand(True)
        s_s.set_child(self.search_results_list)
        
        self.search_view.append(s_s)
        self.content_stack.add_named(self.search_view, "global_search")
        
        content_toolbar_view.set_content(self.content_stack)
        self.content_page.set_child(content_toolbar_view)
        self.split_view.set_content(self.content_page)


        # --- 3. RESPONSIVE SETUP ---
        bp = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 800px"))
        bp.add_setter(self.split_view, "collapsed", True)
        self.add_breakpoint(bp)

        self.toast_overlay = Adw.ToastOverlay()
        self.toast_overlay.set_child(self.split_view)
        self.set_content(self.toast_overlay)

        # --- FINAL INIT ---
        self.apply_font_settings()
        self.refresh_sidebar()
        
        if self.settings.get("first_run", True):
            GLib.idle_add(self.show_welcome_dialog)

    # --- ACTION SETUP ---
    def setup_actions(self):
        # Global Actions
        actions = [
            ('new_deck', self.on_new_deck_clicked),
            ('new_category', self.on_new_category_clicked),
            ('import_deck', self.on_import_clicked),
            ('export_deck', self.on_export_clicked),
            ('backup_data', self.on_backup_clicked),
            ('restore_backup', self.on_restore_clicked),
            ('text_settings', self.on_font_clicked),
            ('help', lambda x: self.show_welcome_dialog())
        ]
        for name, callback in actions:
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", lambda a, p, cb=callback: cb(None))
            self.add_action(action)

        # Deck Context Actions (Parameterized with the deck ID)
        deck_actions = [
            ('deck_stats', self.on_action_deck_stats),
            ('deck_edit', self.on_action_deck_edit),
            ('deck_move', self.on_action_deck_move),
            ('deck_rename', self.on_action_deck_rename),
            ('deck_export', self.on_action_deck_export),
            ('deck_delete', self.on_action_deck_delete)
        ]
        for name, callback in deck_actions:
            # "x" means it expects a whole number: the deck's ID
            action = Gio.SimpleAction.new(name, GLib.VariantType.new("x"))
            action.connect("activate", callback)
            self.add_action(action)

            # --- NEW: Category Context Actions ---
        cat_actions = [
            ('cat_rename', self.on_action_cat_rename),
            ('cat_delete', self.on_action_cat_delete)
        ]
        for name, callback in cat_actions:
            action = Gio.SimpleAction.new(name, GLib.VariantType.new("s"))
            action.connect("activate", callback)
            self.add_action(action)

    # --- ACTION HANDLERS FOR CATEGORY MENU ---
    def on_action_cat_rename(self, action, param):
        self.on_rename_category(param.get_string())

    def on_action_cat_delete(self, action, param):
        self.on_delete_category(param.get_string())

    # --- ACTION HANDLERS FOR DECK MENU ---
    def on_action_deck_stats(self, action, param):
        self.open_stats_view(param.get_int64())

    def on_action_deck_edit(self, action, param):
        self.open_editor(param.get_int64())

    def on_action_deck_move(self, action, param):
        self.on_move_deck(param.get_int64())

    def on_action_deck_rename(self, action, param):
        self.on_rename_deck(param.get_int64())

    def on_action_deck_export(self, action, param):
        # Direct export for specific deck
        self.save_export_file(param.get_int64())

    def on_action_deck_delete(self, action, param):
        self.on_delete_deck(param.get_int64())

    # --- HELPERS ---

    def load_css_providers(self):
        css_provider = Gtk.CssProvider()
        css_provider.load_from_string("""
            .red-icon { color: #ed333b; }
            .red-icon:hover { color: #c01c28; background: alpha(#ed333b, 0.1); }
            .heading { font-weight: bold; font-size: 11pt; color: alpha(currentColor, 0.8); }
            
            /* HEATMAP COLORS */
            .hm-0 { background-color: alpha(@theme_fg_color, 0.1); }
            .hm-future { background-color: transparent; border: 1px solid alpha(@theme_fg_color, 0.2); }
            .hm-1 { background-color: #26a269; opacity: 0.4; }
            .hm-2 { background-color: #26a269; opacity: 0.6; }
            .hm-3 { background-color: #26a269; opacity: 0.8; }
            .hm-4 { background-color: #26a269; opacity: 1.0; }

            /* CARD LIST (Deck Editor). Looks like .boxed-list, which only works for ListBox */
            .card-list { background: transparent; }
            .card-list > row { padding: 0; }
            .card-row { padding: 9px 8px 9px 14px; background-color: @card_bg_color; border-bottom: 1px solid @card_shade_color; }
            .card-row.first { margin-top: 12px; border-top-left-radius: 12px; border-top-right-radius: 12px; }
            .card-row.last { margin-bottom: 12px; border-bottom-left-radius: 12px; border-bottom-right-radius: 12px; border-bottom: none; }

            @keyframes flash_anim {
              0% { background-color: transparent; }
              50% { background-color: alpha(@theme_selected_bg_color, 0.4); }
              100% { background-color: transparent; }
            }
            .flash-row {
              animation-name: flash_anim;
              animation-duration: 0.8s;
              animation-iteration-count: 3;
              animation-timing-function: ease-in-out;
            }
        """)
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css_provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        
        self.font_provider = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), self.font_provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    def apply_theme_settings(self):
        style_manager = Adw.StyleManager.get_default()
        saved_theme = self.settings.get("theme", "system")
        if saved_theme == "dark": style_manager.set_color_scheme(Adw.ColorScheme.FORCE_DARK)
        elif saved_theme == "light": style_manager.set_color_scheme(Adw.ColorScheme.FORCE_LIGHT)
        else: style_manager.set_color_scheme(Adw.ColorScheme.DEFAULT)

    def natural_sort_key(self, s):
        return [int(text) if text.isdigit() else text.lower() for text in re.split(r'(\d+)', s)]

    # --- FONT LOGIC ---
    def on_font_clicked(self, btn):
        font_map = PangoCairo.FontMap.get_default()
        families = font_map.list_families()
        font_names = sorted([f.get_name() for f in families])
        curr_font = self.settings.get("font_family", "Cantarell")
        if curr_font not in font_names: font_names.insert(0, curr_font)

        sl_fonts = Gtk.StringList.new(font_names)
        dropdown = Gtk.DropDown(model=sl_fonts, enable_search=True)
        expression = Gtk.PropertyExpression.new(Gtk.StringObject, None, "string")
        dropdown.set_expression(expression)
        try: dropdown.set_selected(font_names.index(curr_font))
        except ValueError: dropdown.set_selected(0)

        curr_size = self.settings.get("font_size", 16)
        adj = Gtk.Adjustment(value=curr_size, lower=8, upper=72, step_increment=1, page_increment=5, page_size=0)
        spin_size = Gtk.SpinButton(adjustment=adj, climb_rate=1, digits=0)
        
        lbl_preview = Gtk.Label(label="The quick brown fox.", wrap=True, max_width_chars=40)
        scroll_preview = Gtk.ScrolledWindow(min_content_height=80, child=lbl_preview)
        
        def update_preview(*args):
            item = dropdown.get_selected_item()
            if not item: return
            f_name = item.get_string()
            f_size = int(adj.get_value())
            lbl_preview.set_markup(f"<span font_desc='{f_name} {f_size}'>{lbl_preview.get_text()}</span>")
        
        dropdown.connect("notify::selected-item", update_preview)
        adj.connect("value-changed", update_preview)
        update_preview()

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.append(Gtk.Label(label="Font Family", xalign=0, css_classes=["heading"]))
        box.append(dropdown)
        box.append(Gtk.Label(label="Size", xalign=0, css_classes=["heading"]))
        box.append(spin_size)
        box.append(Gtk.Separator())
        box.append(scroll_preview)
        
        d = Adw.MessageDialog(heading="Text Settings", transient_for=self)
        d.set_extra_child(box)
        d.add_response("cancel", "Cancel")
        d.add_response("save", "Save")
        d.set_response_appearance("save", Adw.ResponseAppearance.SUGGESTED)
        
        def on_resp(dlg, r):
            if r == "save":
                item = dropdown.get_selected_item()
                if item:
                    self.settings["font_family"] = item.get_string()
                    self.settings["font_size"] = int(adj.get_value())
                    db.save_settings(self.settings)
                    self.apply_font_settings()
            dlg.close()
        d.connect("response", on_resp)
        d.present()

    def apply_font_settings(self):
        fam = self.settings.get("font_family", "Cantarell")
        size = self.settings.get("font_size", 16)
        css = f".card-text {{ font-family: \"{fam}\"; font-size: {size}px; }}"
        self.font_provider.load_from_string(css)

    # --- NAVIGATION & ACTIONS ---

    def on_dashboard_clicked(self, btn):
        self.show_dashboard_silently()
        self.deck_list.select_row(None)
        self.split_view.set_show_content(True)

    def on_deck_selected(self, lb, row): 
        if row and hasattr(row, '_deck_id'):
            self.open_study_session(row._deck_id)
            # FIX: Use set_show_content(True) here too
            self.split_view.set_show_content(True)

    def open_study_session(self, deck_id):
        session = study_session.StudySession(deck_id, self.handle_session_nav)
        self.show_deck_screen(f"study_{deck_id}", session, db.get_deck(deck_id)["name"])
        session.focus_card() # Otherwise the keyboard still controls the sidebar

    def show_deck_screen(self, name, screen, title):
        """
        Shows a study/edit/stats screen and closes the previous ones. Nothing goes
        back to those (they're always built again), so they'd only use memory.
        """
        previous = self.deck_screens()
        same = self.content_stack.get_child_by_name(name)
        if same: self.content_stack.remove(same)
        self.content_stack.add_named(screen, name)
        self.content_stack.set_visible_child_name(name)
        self.content_page.set_title(title)
        for child in previous:
            if child != same: self.content_stack.remove(child)
        self.update_progress_bars()

    def show_main_screen(self, name, title):
        """Shows the dashboard or the search results, and closes any study/edit/stats screens."""
        self.content_stack.set_visible_child_name(name)
        self.content_page.set_title(title)
        self.discard_deck_views()
        self.update_progress_bars()

    def deck_screens(self, deck_id=None):
        """The open study/edit/stats screens of a deck, or of all decks."""
        prefixes = ("study_", "edit_", "stats_")
        names = tuple(f"{p}{deck_id}" for p in prefixes)
        return [page.get_child() for page in list(self.content_stack.get_pages())
                if (page.get_name() in names if deck_id else (page.get_name() or "").startswith(prefixes))]

    def update_progress_bars(self):
        """Updates the sidebar without rebuilding it, which would lose the scroll position."""
        mastery = {deck["id"]: deck["mastery"] for deck in db.get_decks()}
        for deck_id, bar in self.progress_bars.items():
            value = mastery.get(deck_id, 0)
            bar.set_value(value)
            bar.set_visible(value > 0)
            if value == 1.0: bar.add_css_class("accent")
            else: bar.remove_css_class("accent")

    def handle_session_nav(self, action, data):
        if action == "close": self.on_dashboard_clicked(None)
        elif action == "stats":
            view = self.content_stack.get_visible_child()
            deck_id = view.deck_id
            self.show_deck_screen(f"stats_{deck_id}", performance_view.PerformanceView(deck_id, data, self.go_back_to_dashboard),
                                  "Stats: " + db.get_deck(deck_id)["name"])
        elif action == "progress": self.update_progress_bars()

    def go_back_to_dashboard(self):
        self.on_dashboard_clicked(None)

    # --- SIDEBAR REFRESH ---
    def refresh_sidebar(self, search_query=""):
        while child := self.deck_list.get_first_child(): self.deck_list.remove(child)
        self.progress_bars = {} # {deck ID: LevelBar}
        
        all_decks = db.get_decks()
        cats = db.get_categories()
        
        if search_query:
            all_decks = [d for d in all_decks if search_query.lower() in d["name"].lower()]

        grouped = {c: [] for c in cats}
        for deck in all_decks:
            grouped[deck["category"]].append(deck)
            
        sorted_cats = sorted([c for c in cats if c != "Uncategorized"], key=self.natural_sort_key)
        sorted_cats.insert(0, "Uncategorized")
        
        for cat in sorted_cats:
            decks = grouped[cat]
            if not decks and search_query: continue 
            
            # Cat Header
            row_cat = Gtk.ListBoxRow(selectable=False, activatable=False)
            box_cat = Gtk.Box(spacing=10, margin_top=15, margin_bottom=5, margin_start=10)
            lbl_cat = Gtk.Label(label=cat, css_classes=["heading"], xalign=0)
            box_cat.append(lbl_cat)
            
            if cat != "Uncategorized":
                # Double-click to rename (Optional: You can keep or remove this)
                ctrl = Gtk.GestureClick(button=0)
                ctrl.connect("pressed", lambda g, n, x, y, c=cat: self.on_rename_category(c) if n==2 else None)
                lbl_cat.add_controller(ctrl)
                
                # --- NEW: KEBAB MENU FOR CATEGORY ---
                cat_menu = Gio.Menu()
                
                # Helper for category items
                def append_cat_item(m, label, action_name, arg, icon):
                    item = Gio.MenuItem.new(label, f"win.{action_name}")
                    item.set_action_and_target_value(f"win.{action_name}", GLib.Variant.new_string(arg))
                    item.set_icon(Gio.ThemedIcon.new(icon))
                    m.append_item(item)

                # 1. Rename
                append_cat_item(cat_menu, "Rename", "cat_rename", cat, "document-edit-symbolic")
                
                # 2. Delete (Separate section)
                sec_cat_del = Gio.Menu()
                append_cat_item(sec_cat_del, "Delete", "cat_delete", cat, "user-trash-symbolic")
                cat_menu.append_section(None, sec_cat_del)

                btn_cat_more = Gtk.MenuButton(icon_name="view-more-symbolic", css_classes=["flat"])
                btn_cat_more.set_menu_model(cat_menu)
                btn_cat_more.set_valign(Gtk.Align.CENTER)
                btn_cat_more.set_tooltip_text("Category Options")
                
                box_cat.append(btn_cat_more)
                # ------------------------------------

            row_cat.set_child(box_cat)
            self.deck_list.append(row_cat)
            
            # Decks
            decks.sort(key=lambda d: self.natural_sort_key(d["name"]))
            for deck in decks:
                deck_id, deck_name = deck["id"], deck["name"]
                display_name = deck_name
                if len(deck_name) > 23:
                    display_name = deck_name[:20] + "..."
                
                row = Gtk.ListBoxRow()
                row._deck_id = deck_id
                
                box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=3, margin_top=6, margin_bottom=6, margin_start=12, margin_end=6)
                
                try: icon = Adw.Avatar(size=32, text=deck_name, show_initials=True)
                except: icon = Gtk.Image.new_from_icon_name("folder-symbolic")
                box.append(icon)
                
                vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
                # CHANGE: Allow this box to grow, pushing the menu button to the right
                vbox.set_hexpand(True) 
                # vbox.set_size_request(150, -1)  <-- You can remove this fixed size now
                
                lbl = Gtk.Label(label=display_name, xalign=0, css_classes=["body"])
                # ... (Label logic) ...
                vbox.append(lbl)
                
                bar = Gtk.LevelBar(min_value=0, max_value=1.0)
                bar.set_size_request(140, 2) # Keep the bar small/fixed if you like
                bar.set_halign(Gtk.Align.START)
                vbox.append(bar)
                self.progress_bars[deck_id] = bar
                
                box.append(vbox)
                
                # --- KEBAB MENU IMPLEMENTATION ---
                menu = Gio.Menu()
                
                def append_deck_item(m, label, action_name, arg, icon):
                    item = Gio.MenuItem.new(label, f"win.{action_name}")
                    item.set_action_and_target_value(f"win.{action_name}", GLib.Variant.new_int64(arg))
                    item.set_icon(Gio.ThemedIcon.new(icon))
                    m.append_item(item)

                # 1. View Stats
                append_deck_item(menu, "View Stats", "deck_stats", deck_id, "power-profile-performance-symbolic")
                # 2. Edit Deck
                append_deck_item(menu, "Edit Deck", "deck_edit", deck_id, "document-edit-symbolic")

                # 3. --- NEW: Move Deck ---
                append_deck_item(menu, "Move Category", "deck_move", deck_id, "folder-symbolic")
                # ----------------------

                # 4. Rename
                append_deck_item(menu, "Rename", "deck_rename", deck_id, "document-properties-symbolic")
                # 5. Export
                append_deck_item(menu, "Export Deck", "deck_export", deck_id, "document-save-symbolic")
                
                # 6. Delete (Separate section)
                sec_del = Gio.Menu()
                append_deck_item(sec_del, "Delete", "deck_delete", deck_id, "user-trash-symbolic")
                menu.append_section(None, sec_del)

                btn_more = Gtk.MenuButton(icon_name="view-more-symbolic", css_classes=["flat"])
                btn_more.set_menu_model(menu)
                btn_more.set_valign(Gtk.Align.CENTER)
                
                box.append(btn_more)
                # ---------------------------------

                row.set_child(box)
                self.deck_list.append(row)

        self.update_progress_bars()

        for message in db.take_notices():
            # Stays until it's closed, so it can't be missed
            self.toast_overlay.add_toast(Adw.Toast(title=GLib.markup_escape_text(message), timeout=0))

    def show_dashboard_silently(self):
        # Unlike on_dashboard_clicked(), this doesn't force the view to slide
        # away from the Library on mobile.
        self.show_main_screen("dashboard", "Dashboard")
        self.dash_view.refresh()

    def discard_deck_views(self, deck_id=None):
        """Closes open study/edit/stats screens of a deck that was renamed or deleted (or of all decks)."""
        doomed = self.deck_screens(deck_id)
        if self.content_stack.get_visible_child() in doomed: self.show_dashboard_silently()
        for child in doomed:
            if child.get_parent(): self.content_stack.remove(child)

    # --- SEARCH ---
    def on_search_trigger(self, widget):
        """Triggered by Enter key or Search Button."""
        query = self.search_entry.get_text()
        if not query: return
        self.show_results(lambda: db.search_global(query), f"No matches for '{query}'")

    def on_tag_clicked(self, tag):
        self.show_results(lambda: {"decks": [], "cards": db.get_cards_by_tag(tag), "tags": []},
                          f"No cards are tagged #{tag}", cards_title=f"Cards tagged #{tag}")

    CARDS_PER_PAGE = 100 # More rows than this at once make the app freeze for a moment

    def show_results(self, find, nothing_found, cards_title="Cards"):
        """`find` returns results like db.search_global(). It's called again after a card was edited."""
        self.reload_results = lambda: self.show_results(find, nothing_found, cards_title)
        self.show_main_screen("global_search", "Search")
        
        # FIX: Use set_show_content(True) instead of set_show_sidebar(False)
        self.split_view.set_show_content(True)
        
        while child := self.search_results_list.get_first_child(): 
            self.search_results_list.remove(child)
            
        results = find()
        
        def add_header(title):
            row = Gtk.ListBoxRow()
            row.set_activatable(False); row.set_selectable(False)
            lbl = Gtk.Label(label=title, xalign=0, css_classes=["heading", "dim-label"])
            lbl.set_margin_top(15); lbl.set_margin_bottom(5); lbl.set_margin_start(10)
            row.set_child(lbl)
            self.search_results_list.append(row)

        def add_clickable_row(title, subtitle, icon_name, callback):
            # Titles are escaped, so 'P&L' becomes 'P&amp;L' safely
            row = Adw.ActionRow(title=GLib.markup_escape_text(title), subtitle=subtitle, activatable=True)
            row.add_suffix(Gtk.Image.new_from_icon_name(icon_name))
            row.connect("activated", callback)
            self.search_results_list.append(row)

        # 1. Deck Results
        if results['decks']:
            add_header("Decks")
            for deck in results['decks']:
                add_clickable_row(deck['name'], "Open Deck", "media-playback-start-symbolic",
                                  lambda r, d=deck['id']: self.open_study_session(d))

        # 2. Tag Results
        if results['tags']:
            add_header("Tags")
            for tag in results['tags']:
                add_clickable_row(f"#{tag}", "Show cards with this tag", "go-next-symbolic",
                                  lambda r, t=tag: self.on_tag_clicked(t))

        # 3. Card Results (last, because there can be many)
        if results['cards']:
            add_header(cards_title)
            self.add_card_results(results['cards'])

        if not any(results.values()):
            self.search_results_list.append(Adw.ActionRow(title="No results found", subtitle=GLib.markup_escape_text(nothing_found)))

    def add_card_results(self, cards):
        for res in cards[:self.CARDS_PER_PAGE]:
            # We escape the content so 'P&L' becomes 'P&amp;L' safely
            title = GLib.markup_escape_text(res['front'].replace("\n", " "))
            subtitle = GLib.markup_escape_text(f"{res['deck_name']} • {res['back']}".replace("\n", " "))

            row = Adw.ActionRow(title=title, subtitle=subtitle)
            row.set_subtitle_lines(1)
            row.set_title_lines(1)

            # 1. EDIT BUTTON -> Quick Edit Modal
            btn = Gtk.Button(icon_name="document-edit-symbolic", css_classes=["flat"], tooltip_text="Edit")
            btn.set_valign(Gtk.Align.CENTER)
            btn.connect("clicked", lambda b, c=res: self.quick_edit_card(c['deck_id'], c))
            row.add_suffix(btn)

            # 2. DOUBLE CLICK -> Edit Deck Screen with Flash
            ctrl = Gtk.GestureClick()
            ctrl.set_button(1) # Left click
            ctrl.connect("pressed", self.on_search_double_click, res['deck_id'], res['id'])
            row.add_controller(ctrl)

            self.search_results_list.append(row)

        rest = cards[self.CARDS_PER_PAGE:]
        if rest:
            more = Adw.ActionRow(title="Show more", subtitle=f"{len(rest):,} more cards", activatable=True)
            more.add_suffix(Gtk.Image.new_from_icon_name("pan-down-symbolic"))
            def on_more(row):
                position = row.get_index()
                self.search_results_list.remove(row)
                self.add_card_results(rest)
                self.search_results_list.get_row_at_index(position).grab_focus() # Keeps the scroll position
            more.connect("activated", on_more)
            self.search_results_list.append(more)

    def on_search_double_click(self, gesture, n_press, x, y, deck_id, card_id):
        if n_press == 2:
            self.open_editor(deck_id, highlight_id=card_id)
    
    def on_search_toggled(self, btn):
        # Just toggles visibility, doesn't clear immediately
        reveal = btn.get_active()
        self.search_revealer.set_reveal_child(reveal)
        if reveal: 
            self.search_entry.grab_focus()
        else:
            # Optional: Clear results when closing bar?
            # self.content_stack.set_visible_child_name("dashboard") 
            pass

    # --- THEME TOGGLE ---
    def on_theme_toggle(self, btn):
        manager = Adw.StyleManager.get_default()
        current = self.settings.get("theme", "system")
        if manager.get_dark():
            manager.set_color_scheme(Adw.ColorScheme.FORCE_LIGHT)
            self.settings["theme"] = "light"
        else:
            manager.set_color_scheme(Adw.ColorScheme.FORCE_DARK)
            self.settings["theme"] = "dark"
        db.save_settings(self.settings)

    # --- EDITOR & UTILS ---
    def open_editor(self, deck_id, highlight_id=None):
        # Pass the highlight_id to the constructor
        editor = deck_editor.DeckEditor(deck_id, self.go_back_to_dashboard, highlight_card_id=highlight_id)
        self.show_deck_screen(f"edit_{deck_id}", editor, "Edit Deck")
        self.split_view.set_show_content(True)

    def open_stats_view(self, deck_id):
        self.show_deck_screen(f"stats_{deck_id}", performance_view.PerformanceView(deck_id, None, self.go_back_to_dashboard), "Performance")
        self.split_view.set_show_content(True)

    # --- DIALOG WRAPPERS ---
    def on_new_deck_clicked(self, btn):
        d = Adw.MessageDialog(heading="New Deck", transient_for=self)
        d.add_response("cancel", "Cancel")
        d.add_response("create", "Create")
        d.set_response_appearance("create", Adw.ResponseAppearance.SUGGESTED)
        
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        entry = Gtk.Entry(placeholder_text="Deck Name")
        
        # FIX: Pressing Enter triggers the "create" response
        entry.connect("activate", lambda w: d.response("create"))

        cats = db.get_categories()
        sl = Gtk.StringList.new(cats)
        dd = Gtk.DropDown(model=sl)
        
        box.append(entry)
        box.append(dd)
        d.set_extra_child(box)
        
        def on_r(dlg, r):
            if r == "create" and entry.get_text():
                wanted = entry.get_text().strip()
                name = db.get_deck(db.create_empty_deck(wanted, cats[dd.get_selected()]))["name"]
                self.refresh_sidebar()
                if wanted and name != wanted:
                    self.toast_overlay.add_toast(Adw.Toast.new(GLib.markup_escape_text(f"That name is taken. Created “{name}” instead.")))
            dlg.close()
        d.connect("response", on_r)
        d.present()

    def on_new_category_clicked(self, btn):
        d = Adw.MessageDialog(heading="New Category", transient_for=self)
        d.add_response("cancel", "Cancel")
        d.add_response("create", "Create")
        entry = Gtk.Entry(placeholder_text="Category Name")

        # FIX: Pressing Enter triggers the "create" response
        entry.connect("activate", lambda w: d.response("create"))

        d.set_extra_child(entry)
        def on_r(dlg, r):
            if r=="create" and entry.get_text():
                db.add_category(entry.get_text())
                self.refresh_sidebar()
            dlg.close()
        d.connect("response", on_r)
        d.present()

    def on_delete_deck(self, deck_id):
        d = Adw.MessageDialog(heading="Delete Deck?", body="This cannot be undone. Your past reviews still count in the activity heatmap.", transient_for=self)
        d.add_response("cancel", "Cancel")
        d.add_response("delete", "Delete")
        d.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        def on_r(dlg, r):
            if r=="delete": 
                db.delete_deck(deck_id)
                self.refresh_sidebar()
                self.show_dashboard_silently()
                self.discard_deck_views(deck_id)
                
            dlg.close()
            
        d.connect("response", on_r)
        d.present()

    def on_delete_category(self, cat):
        d = Adw.MessageDialog(heading=f"Delete {cat}?", body="Decks will move to Uncategorized.", transient_for=self)
        d.add_response("cancel", "Cancel")
        d.add_response("delete", "Delete")
        d.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        def on_r(dlg, r):
            if r=="delete":
                db.delete_category(cat)
                self.refresh_sidebar()
            dlg.close()
        d.connect("response", on_r)
        d.present()

    def on_rename_deck(self, deck_id):
        d = Adw.MessageDialog(heading="Rename Deck", transient_for=self)
        d.add_response("cancel", "Cancel")
        d.add_response("rename", "Rename")
        d.set_response_appearance("rename", Adw.ResponseAppearance.SUGGESTED)
        old_name = db.get_deck(deck_id)["name"]
        entry = Gtk.Entry(text=old_name)
        
        # FIX: Pressing Enter triggers the "rename" response
        entry.connect("activate", lambda w: d.response("rename"))
        
        d.set_extra_child(entry)

        def on_r(dlg, r):
            if r=="rename" and entry.get_text().strip() not in ("", old_name):
                if db.rename_deck(deck_id, entry.get_text()):
                    self.discard_deck_views(deck_id) # They still show the old name
                else:
                    self.toast_overlay.add_toast(Adw.Toast.new("Couldn't rename: that name is taken."))
                self.refresh_sidebar()
            dlg.close()
        d.connect("response", on_r)
        d.present()

    def on_rename_category(self, old_name):
        d = Adw.MessageDialog(heading="Rename Category", transient_for=self)
        d.add_response("cancel", "Cancel")
        d.add_response("rename", "Rename")
        entry = Gtk.Entry(text=old_name)

        # FIX: Pressing Enter triggers the "rename" response
        entry.connect("activate", lambda w: d.response("rename"))

        d.set_extra_child(entry)
        def on_r(dlg, r):
            if r=="rename" and entry.get_text():
                if not db.rename_category(old_name, entry.get_text()):
                    self.toast_overlay.add_toast(Adw.Toast.new("Couldn't rename: that name is taken."))
                self.refresh_sidebar()
            dlg.close()
        d.connect("response", on_r)
        d.present()

    def on_move_deck(self, deck_id):
        dlg = Adw.MessageDialog(transient_for=self, heading="Move Deck")
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("move", "Move")
        dlg.set_response_appearance("move", Adw.ResponseAppearance.SUGGESTED)
        
        cats = db.get_categories()
        sl = Gtk.StringList.new(cats)
        dropdown = Gtk.DropDown(model=sl)
        
        # Pre-select current category
        curr = db.get_deck(deck_id)["category"]
        if curr in cats:
            dropdown.set_selected(cats.index(curr))
            
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.append(Gtk.Label(label="Select Category:", xalign=0))
        box.append(dropdown)
        dlg.set_extra_child(box)
        
        def on_resp(d, r):
            if r == "move":
                selected_cat = cats[dropdown.get_selected()]
                db.set_deck_category(deck_id, selected_cat)
                self.refresh_sidebar()
            d.close()
        dlg.connect("response", on_resp)
        dlg.present()

    # --- EXPORT / IMPORT / MISC ---
    
    def on_export_clicked(self, btn):
        all_decks = db.get_decks()
        if not all_decks:
            self.toast_overlay.add_toast(Adw.Toast.new("No decks to export."))
            return

        d = Adw.MessageDialog(heading="Export Deck", transient_for=self)
        d.add_response("cancel", "Cancel")
        d.add_response("export", "Export")
        d.set_response_appearance("export", Adw.ResponseAppearance.SUGGESTED)
        
        display_names = [deck["name"] for deck in all_decks]
        sl = Gtk.StringList.new(display_names)
        dd = Gtk.DropDown(model=sl)
        
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.append(Gtk.Label(label="Select deck to export:", xalign=0))
        box.append(dd)
        d.set_extra_child(box)
        
        def on_dialog_response(dlg, res):
            if res == "export":
                selected_idx = dd.get_selected()
                deck_id = all_decks[selected_idx]["id"]
                dlg.close()
                self.save_export_file(deck_id)
            else:
                dlg.close()
                
        d.connect("response", on_dialog_response)
        d.present()

    def save_export_file(self, deck_id):
        if hasattr(Gtk, "FileDialog"):
            d = Gtk.FileDialog()
            clean_name = db.get_deck(deck_id)["name"].replace("/", "-")
            d.set_initial_name(f"{clean_name}.csv")

            filters = Gio.ListStore.new(Gtk.FileFilter)
            f_csv = Gtk.FileFilter(); f_csv.set_name("CSV File"); f_csv.add_pattern("*.csv"); filters.append(f_csv)
            f_json = Gtk.FileFilter(); f_json.set_name("FlipStack JSON"); f_json.add_pattern("*.json"); filters.append(f_json)
            d.set_filters(filters); d.set_default_filter(f_csv)

            def on_save(d, res):
                try: 
                    f = d.save_finish(res)
                    if f:
                        dest_path = f.get_path()
                        success = False
                        if dest_path.endswith(".csv"): success = db.export_deck_to_csv(deck_id, dest_path)
                        elif dest_path.endswith(".json"): success = db.export_deck_to_json(deck_id, dest_path)
                        else: dest_path += ".csv"; success = db.export_deck_to_csv(deck_id, dest_path)
                            
                        if success: self.toast_overlay.add_toast(Adw.Toast.new("Export Successful"))
                        else: self.toast_overlay.add_toast(Adw.Toast.new("Export Failed"))
                except: pass
            d.save(self, None, on_save)

    def on_import_clicked(self, btn):
        if hasattr(Gtk, "FileDialog"):
            d = Gtk.FileDialog()
            def on_open(d, res):
                try: f = d.open_finish(res)
                except GLib.Error: return # Cancelled
                if f and f.get_path(): self.import_from(f.get_path())
            d.open(self, None, on_open)

    def import_from(self, path):
        name, ext = os.path.splitext(os.path.basename(path))
        name = name.replace("_", " ")
        importer = {".apkg": db.import_anki_apkg, ".csv": db.import_csv}.get(ext.lower())
        if not importer:
            message = "Import failed: choose a .csv or .apkg file."
        else:
            try:
                message = "Import Successful" if importer(path, name) else "Import failed: no cards found in this file."
            except db.UnsupportedAnkiFormat:
                message = "Import failed: in Anki, export again with “Support older Anki versions” ticked."
            except (OSError, db.DatabaseError) as e:
                print(f"Import failed: {e}")
                message = "Import failed: the deck couldn't be saved."
        self.refresh_sidebar()
        self.toast_overlay.add_toast(Adw.Toast.new(message))

    def on_backup_clicked(self, btn):
        if db.create_backup(): self.toast_overlay.add_toast(Adw.Toast.new("Backup Created"))
        else: self.toast_overlay.add_toast(Adw.Toast.new("Backup Failed"))

    def on_restore_clicked(self, btn):
        choose_backup(self, self.confirm_restore)

    def confirm_restore(self, path):
        d = Adw.MessageDialog(
            heading="Restore Backup?",
            body="Your current decks, media, history and settings will be replaced by the ones in this backup. A backup of your current data is made first.",
            transient_for=self)
        d.add_response("cancel", "Cancel")
        d.add_response("restore", "Restore")
        d.set_response_appearance("restore", Adw.ResponseAppearance.DESTRUCTIVE)
        def on_r(dlg, r):
            if r == "restore": self.restore_from(path)
        d.connect("response", on_r)
        d.present()

    def restore_from(self, path):
        if not db.restore_backup(path):
            self.toast_overlay.add_toast(Adw.Toast.new("Restore Failed"))
            return
        self.settings = db.load_settings()
        self.apply_theme_settings()
        self.apply_font_settings()
        self.update_sound_icon()
        self.show_dashboard_silently()
        self.discard_deck_views()
        self.refresh_sidebar()
        self.toast_overlay.add_toast(Adw.Toast.new("Backup Restored"))

    def update_sound_icon(self):
        icon = "audio-volume-high-symbolic" if self.settings.get("sound_enabled", True) else "audio-volume-muted-symbolic"
        self.btn_sound.set_icon_name(icon)

    def on_sound_toggle(self, btn):
        curr = self.settings.get("sound_enabled", True)
        self.settings["sound_enabled"] = not curr
        db.save_settings(self.settings)
        self.update_sound_icon()
        
    def show_welcome_dialog(self):
        # Determine if this is the First Run or just "Help"
        is_first_run = self.settings.get("first_run", True)
        
        title = "Welcome to FlipStack!" if is_first_run else "Help & Manual"
        d = Adw.MessageDialog(heading=title, transient_for=self)
        d.add_response("ok", "Got it")
        
        # 1. SCROLLABLE CONTAINER (Crucial for Mobile)
        # We wrap the content in a ScrolledWindow so it fits on short 600px screens.
        scroll = Gtk.ScrolledWindow()
        scroll.set_propagate_natural_height(True)
        scroll.set_max_content_height(450) # Limit height so it doesn't cover the whole desktop
        scroll.set_min_content_height(300)
        
        # 2. CLAMP (For readability)
        # Keeps text narrow on desktop, but fills width on mobile.
        clamp = Adw.Clamp(maximum_size=400)
        scroll.set_child(clamp)
        
        # 3. CONTENT BOX
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        content.set_margin_top(10); content.set_margin_bottom(10)
        content.set_margin_start(10); content.set_margin_end(10)
        clamp.set_child(content)

        # --- A. New User Banner (Only on first run) ---
        if is_first_run:
            banner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            banner.add_css_class("card") # Adds the nice background/border
            banner.set_margin_bottom(5)
            
            icon = Gtk.Image.new_from_icon_name("emblem-favorite-symbolic")
            icon.add_css_class("red-icon")
            icon.set_pixel_size(16)
            
            lbl_ban = Gtk.Label(label="<b>We created a 'Welcome to FlipStack' tutorial deck!</b>\nTry playing it to learn the basics.", use_markup=True, xalign=0)
            lbl_ban.set_wrap(True)
            
            banner.append(icon); banner.append(lbl_ban)
            content.append(banner)

        # --- Helper for Manual Sections ---
        def add_section(emoji_title, body_text):
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            
            lbl_t = Gtk.Label(label=f"<b>{emoji_title}</b>", use_markup=True, xalign=0)
            lbl_t.add_css_class("heading")
            
            lbl_b = Gtk.Label(label=body_text, use_markup=True, xalign=0)
            lbl_b.set_wrap(True) # <--- The key to mobile responsiveness
            lbl_b.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            lbl_b.add_css_class("dim-label") # Slightly dimmer for hierarchy
            
            box.append(lbl_t); box.append(lbl_b)
            content.append(box)

        # --- B. The Full Manual ---
        add_section("📚 Basics", 
            "Create Categories and Decks to organize your flashcards.\nUse tags (e.g. #history) to group cards across decks.")
        
        add_section("🧠 Study Modes", 
            "• <b>Standard:</b> Spaced Repetition (Leitner system) for efficient retention.\n• <b>Cram:</b> Review all cards instantly.\n• <b>Reverse:</b> Flip Question/Answer sides.\n• <b>Time Attack:</b> Know each answer before its time runs out. Only for practice, like Cram.")
        
        add_section("📊 Grading", 
            "• <b>Good (Green):</b> Card returns later.\n• <b>Hard (Yellow):</b> Card returns sooner.\n• <b>Miss (Red):</b> Card starts over, and is due again today.")
        
        # Combined Gestures & Keyboard for Mobile/Desktop context
        add_section("👆 Controls and Gestures", 
            "• <b>Tap / Space:</b> Flip Card\n• <b>Swipe Right / '1':</b> Good\n• <b>Swipe Up / '2':</b> Hard\n• <b>Swipe Left / '3':</b> Miss")

        add_section("🔤 Fonts", 
            "If you see boxes (□), the font doesn't support your language. Install a new font on your system, and the app will automatically detect it.")

        d.set_extra_child(scroll)
        d.present()
        
        # --- First Run Logic ---
        if is_first_run:
            self.settings["first_run"] = False
            db.save_settings(self.settings)
            db.create_tutorial_deck()
            self.refresh_sidebar()

    def quick_edit_card(self, deck_id, card_data):
        # We can leverage the DeckEditor logic by instantiating it temporarily
        # or we can simply use the deck_editor module if we refactored it. 
        # Since we didn't refactor DeckEditor.show_card_dialog to be static, 
        # we will manually instantiate a lightweight editor to reuse its dialog logic.
        
        # 1. Create a dummy editor instance (we won't add it to the UI)
        # We pass a dummy callback because we won't use the back button
        temp_editor = deck_editor.DeckEditor(deck_id, lambda: None)
        
        # 2. Hack: The editor needs to find the 'root' for the dialog. 
        # Since temp_editor isn't in the widget tree, get_root() returns None.
        # We can monkey-patch get_root or modify show_card_dialog. 
        # EASIER: Let's just manually override the transient parent in the dialog method? 
        # Actually, let's just copy the dialog logic here for safety and simplicity.
        
        # --- QUICK EDIT DIALOG LOGIC ---
        d = Adw.MessageDialog(heading="Edit Card", transient_for=self)
        d.set_modal(True)
        d.add_response("cancel", "Cancel")
        d.add_response("save", "Save")
        d.set_response_appearance("save", Adw.ResponseAppearance.SUGGESTED)
        
        # Load full card to get tags/images/etc (search results might be partial)
        full_deck = db.load_deck(deck_id)
        full_card = next((c for c in full_deck if c["id"] == card_data["id"]), None)
        if not full_card: return # Should not happen

        # ... (Reuse the exact UI building code from DeckEditor.show_card_dialog) ...
        # For brevity, I will summarize the connection:
        
        # [Insert the UI construction code: Front, Back, Hint, Tags, etc.]
        # You can copy the code from deck_editor.py -> show_card_dialog -> building 'box'
        # just make sure 'self' refers to FlipStackWindow for things like file picking if needed.
        
        # Simplified for this specific user request:
        # We will assume we construct the dialog 'd' with Entry 'tf' (front) and 'tb' (back).
        
        # Let's use the actual deck_editor module to avoid code duplication!
        # We can modify DeckEditor.show_card_dialog to accept an optional 'parent_window' arg.
        
        # BUT, for now, let's call the method on the temp_editor and fix the parent issue:
        def get_real_root(): return self
        temp_editor.get_root = get_real_root 
        
        # Override refresh_list to update OUR search results instead of the editor list
        def on_refresh():
            self.reload_results()
            
        temp_editor.refresh_list = on_refresh
        
        # Trigger the dialog
        temp_editor.show_card_dialog("edit", full_card)

class FlipStackApp(Adw.Application):
    def __init__(self):
        super().__init__(application_id="io.github.dagaza.FlipStack", flags=0)
    def do_activate(self):
        win = self.props.active_window
        if not win:
            try:
                db.open_library()
                win = FlipStackWindow(self)
            except db.LibraryError as e:
                win = LibraryErrorWindow(self, e)
        win.present()

def main():
    return FlipStackApp().run(sys.argv)

if __name__ == "__main__":
    sys.exit(main())
