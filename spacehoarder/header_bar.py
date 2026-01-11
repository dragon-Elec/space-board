# spacehoarder/header_bar.py

import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, Pango, GLib

# Icon constants
ICON_OPEN = "document-open-symbolic"
ICON_UP = "go-up-symbolic"
ICON_REFRESH = "view-refresh-symbolic"
ICON_MENU = "open-menu-symbolic" # Icon for the new menu

class AppHeaderBar(Gtk.HeaderBar):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)

        self.set_show_close_button(True)

        # --- Create and pack standard buttons ---
        self.open_btn = Gtk.Button.new_from_icon_name(ICON_OPEN, Gtk.IconSize.BUTTON)
        self.open_btn.set_tooltip_text("Open Directory (Ctrl+O)")
        self.pack_start(self.open_btn)

        self.up_btn = Gtk.Button.new_from_icon_name(ICON_UP, Gtk.IconSize.BUTTON)
        self.up_btn.set_tooltip_text("Go Up (Alt+Up)")
        self.up_btn.set_sensitive(False)
        self.pack_start(self.up_btn)

        # --- Add the scan time label ---
        self.scan_time_label = Gtk.Label()
        self.scan_time_label.set_tooltip_text("Time taken for the last scan")
        # Add some space so it's not crammed against the next button
        self.scan_time_label.set_margin_end(10)
        self.pack_end(self.scan_time_label)

        # --- Create and pack the new options menu button ---
        self.options_menu_btn = Gtk.MenuButton.new()
        self.options_menu_btn.set_image(
            Gtk.Image.new_from_icon_name(ICON_MENU, Gtk.IconSize.BUTTON)
        )        
        self.options_menu_btn.set_tooltip_text("Application Options")
        
        # Build the menu that will pop up
        options_popover_menu = self._create_options_menu()
        self.options_menu_btn.set_popup(options_popover_menu)
        
        # Pack it at the end, before the refresh button
        self.pack_end(self.options_menu_btn)

        self.refresh_btn = Gtk.Button.new_from_icon_name(ICON_REFRESH, Gtk.IconSize.BUTTON)
        self.refresh_btn.set_tooltip_text("Rescan Current Path (F5)")
        self.refresh_btn.set_sensitive(False)
        self.pack_end(self.refresh_btn)

        # --- Create and set custom title widget ---
        title_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.main_title_label = Gtk.Label()
        self.main_title_label.get_style_context().add_class("title")
        title_box.pack_start(self.main_title_label, False, False, 0)

        self.path_label_subtitle = Gtk.Label()
        self.path_label_subtitle.get_style_context().add_class("subtitle")
        self.path_label_subtitle.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        title_box.pack_start(self.path_label_subtitle, False, False, 0)
        self.set_custom_title(title_box)

        # Set an initial title
        self.set_title_and_subtitle("SpaceHoarder", "No directory selected")
        self.update_scan_time(None) # Add this line

    def _create_options_menu(self):
        """Helper method to build the options menu structure."""
        menu = Gtk.Menu()

        # --- Scanner Engine Submenu ---
        scanner_submenu_item = Gtk.MenuItem.new_with_label("Scanner Engine")
        menu.append(scanner_submenu_item)

        scanner_submenu = Gtk.Menu()
        scanner_submenu_item.set_submenu(scanner_submenu)

        # Radio buttons for scanner choice
        self.scanner_radio_default = Gtk.RadioMenuItem.new_with_label(None, "Recommended (scandir_rs)")
        self.scanner_radio_default.connect("toggled", self.on_scanner_changed, "scandir_rs")
        scanner_submenu.append(self.scanner_radio_default)

        self.scanner_radio_legacy = Gtk.RadioMenuItem.new_with_label_from_widget(
            self.scanner_radio_default, "Legacy (os.scandir)"
        )
        self.scanner_radio_legacy.connect("toggled", self.on_scanner_changed, "os_walk")
        scanner_submenu.append(self.scanner_radio_legacy)
        

        
        # Set the default choice
        self.scanner_radio_default.set_active(True)

        menu.show_all()
        return menu

    def on_scanner_changed(self, radio_button, scanner_id):
        """Signal handler for when a scanner option is toggled."""
        # This function is called for both the item being deselected and selected.
        # We only care about the one being activated.
        if radio_button.get_active():
            print(f"Scanner selection changed to: {scanner_id}")
            from . import config # Late import to avoid circular dependency if any
            
            # Reset all flags first
            config.USE_SCANDIR_RS = False

            if scanner_id == "scandir_rs":
                config.USE_SCANDIR_RS = True
            else:
                # Legacy fallback is the default state when both are False
                pass

    def set_title_and_subtitle(self, title, subtitle):
        """Public method to update the title and subtitle."""
        self.main_title_label.set_markup(f"<big><b>{GLib.markup_escape_text(title)}</b></big>")
        if subtitle:
            self.path_label_subtitle.set_text(subtitle)
            self.path_label_subtitle.show()
        else:
            self.path_label_subtitle.hide()

    def update_scan_time(self, duration_seconds):
        """Updates the scan time label. Hides it if duration is None."""
        if duration_seconds is not None and duration_seconds > 0:
            # Use a smaller font for this metadata
            self.scan_time_label.set_markup(f"<small>({duration_seconds:.2f}s)</small>")
            self.scan_time_label.show()
        else:
            # Hide the label if there's no time to show
            self.scan_time_label.hide()
            
    def update_button_sensitivity(self, is_scanning, can_go_up, can_refresh):
        """Public method to control button states."""
        self.open_btn.set_sensitive(not is_scanning)
        self.up_btn.set_sensitive(not is_scanning and can_go_up)
        self.refresh_btn.set_sensitive(not is_scanning and can_refresh)
        # The options menu should also be disabled during a scan
        self.options_menu_btn.set_sensitive(not is_scanning)