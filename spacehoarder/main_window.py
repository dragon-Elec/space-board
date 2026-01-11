import os
import subprocess
import threading
import math  # Moved to top-level import
import sys 
import time # Add this import
import gi
try:
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk, Gio, Gdk, Pango, GLib
except Exception as e:
    print(f"CRITICAL ERROR importing GTK in ui.py: {e}", flush=True)
    raise

try:
    from . import config  # The '.' means 'from the current package'
    from . import models
    from . import header_bar
    from . import scanner
    from . import treemap_widget
except ImportError as e:
    print(f"CRITICAL ui.py: Failed to import dependent modules (config/models): {e}", flush=True)
    raise


class SpaceHoarderApp(Gtk.Application):
    def __init__(self):
        super().__init__(
            application_id="com.example.spacehoarder",
            flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE
        )
        self.cli_file_to_open = None  # Renamed for clarity from self.file

    def do_activate(self):
        window = SpaceHoarderWindow(self)
        window.present()

    def do_command_line(self, command_line_obj):
        args_list = command_line_obj.get_arguments()
        if len(args_list) > 1:
            self.cli_file_to_open = args_list[1]
        else:
            self.cli_file_to_open = None
        self.activate()  # This will eventually call do_activate()
        return 0  # Indicate success

class SpaceHoarderWindow(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app)
        self.set_default_size(700, 500)
        self.set_icon_name("drive-harddisk-system")

        # Centralized scan state
        self.scan_state = {
            'active': False,          # True if a scan thread is running
            'error': None,            # Last scan error message string
            'current_path': None,     # Path of the currently displayed/scanned directory
            'target_path': None,      # Path currently being scanned (before it becomes current_path)
            'id_counter': 0,          # Monotonically increasing ID for scans
            'active_id': -1,          # ID of the scan we are waiting for results from
            'can_go_up': False        # True if current_path has a navigable parent
        }

        self.dirModel = None


        self._setup_ui_components()  # Helper for UI setup

        if app.cli_file_to_open is not None:
            # Schedule with GLib.idle_add to ensure window is ready
            GLib.idle_add(self.use_path, app.cli_file_to_open)
        else:
            self.header_bar.set_title_and_subtitle("SpaceHoarder", "No directory selected")
            self.drawing_area.show_message("Open a directory to visualize")
            
        self.show_all()

        # Theme change handling
        settings = Gtk.Settings.get_default()
        settings.connect("notify::gtk-application-prefer-dark-theme", self._on_theme_changed)
        settings.connect("notify::gtk-theme-name", self._on_theme_changed)

    def on_treemap_directory_activated(self, widget, path):
        """Called when the treemap widget emits 'directory-activated'."""
        self.use_path(path)

    def on_treemap_right_click(self, widget, item_model, event):
        """Called when the treemap widget emits 'item-right-clicked'."""
        self.show_context_menu(event, item_model)

    def _setup_ui_components(self):
        self.header_bar = header_bar.AppHeaderBar()
        self.set_titlebar(self.header_bar)

        # Connect signals to the buttons inside the new header bar
        self.header_bar.open_btn.connect("clicked", self.on_open_clicked)
        self.header_bar.up_btn.connect("clicked", self.on_up_clicked)
        self.header_bar.refresh_btn.connect("clicked", self.on_refresh_clicked)

        self.drawing_area = treemap_widget.TreemapWidget()
        self.drawing_area.connect("directory-activated", self.on_treemap_directory_activated)
        self.drawing_area.connect("item-right-clicked", self.on_treemap_right_click)

        main_vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        main_vbox.pack_start(self.drawing_area, True, True, 0)
        self.add(main_vbox)

    def _on_theme_changed(self, settings, param_spec):
        self.drawing_area.queue_draw()


    def on_refresh_clicked(self, button):
        if self.scan_state['current_path'] and not self.scan_state['active']:
            self.use_path(self.scan_state['current_path'], force_refresh=True)



    def on_open_clicked(self, button):
        action = Gtk.FileChooserAction.SELECT_FOLDER
        dialog = Gtk.FileChooserDialog(
            title="Pick a directory",
            transient_for=self,
            action=action
        )
        dialog.add_buttons(
            "_Cancel", Gtk.ResponseType.CANCEL,
            "_Open", Gtk.ResponseType.ACCEPT
        )
        dialog.set_modal(True)
        dialog.connect("response", self.on_dir_selected)
        dialog.show()

    def on_dir_selected(self, dialog, response_id):
        if response_id == Gtk.ResponseType.ACCEPT:
            # When opening a new directory from dialog, we force a scan? 
            # Usually yes, user wants fresh data. But if it was just scanned...
            # Standard app behavior: Open = Scan.
            self.use_path(dialog.get_filename(), force_refresh=True)
        dialog.destroy()

    def on_up_clicked(self, button):
        if self.scan_state['current_path'] and self.scan_state['can_go_up']:
            parent_path = os.path.dirname(self.scan_state['current_path'])
            if parent_path != self.scan_state['current_path']:
                # Going Up: Prefer cache if available
                self.use_path(parent_path, force_refresh=False)



    def show_context_menu(self, event, item_model):
        menu = Gtk.Menu()
        item_path = item_model.path

        open_item = Gtk.MenuItem.new_with_mnemonic("_Open")
        open_item.connect("activate", lambda w: self.on_context_open_item(item_path))
        menu.append(open_item)

        show_in_fm_item = Gtk.MenuItem.new_with_mnemonic("Show in _File Manager")
        show_in_fm_item.connect("activate", lambda w: self.on_context_show_in_fm(item_path))
        menu.append(show_in_fm_item)

        copy_path_item = Gtk.MenuItem.new_with_mnemonic("_Copy Path")
        copy_path_item.connect("activate", lambda w: self._on_context_copy_path(item_path))
        menu.append(copy_path_item)
        
        menu.append(Gtk.SeparatorMenuItem())

        trash_item = Gtk.MenuItem.new_with_mnemonic("Move to _Trash")
        trash_item.connect("activate", lambda w: self.on_context_move_to_trash(item_path))
        menu.append(trash_item)

        menu.show_all()
        menu.popup_at_pointer(event)

    def _on_context_copy_path(self, path_to_copy):
        clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        clipboard.set_text(path_to_copy, -1)

    def on_context_open_item(self, item_path):
        try:
            uri = Gio.File.new_for_path(item_path).get_uri()
            Gio.AppInfo.launch_default_for_uri_async(uri, None, None, None, None)
        except Exception as e:
            self.show_error_dialog("Error Opening Item", f"Could not open '{os.path.basename(item_path)}': {e}")

    def on_context_show_in_fm(self, item_path):
        """
        Shows the specified file/directory in the file manager with proper highlighting.
        Uses the org.freedesktop.FileManager1 D-Bus interface.
        """
        if not os.path.exists(item_path):
            self.show_error_dialog("Error", f"Path does not exist: {item_path}")
            return

        file_uri = GLib.filename_to_uri(item_path, None)
        if not file_uri:
            self.show_error_dialog("Error", f"Could not convert path to URI: {item_path}")
            return
            
        try:
            # Method 1: Using D-Bus connection directly (more reliable)
            connection = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            if connection:
                # Create proper GLib.Variant parameters
                uris_variant = GLib.Variant.new_strv([file_uri])
                startup_id_variant = GLib.Variant.new_string('')
                parameters = GLib.Variant.new_tuple(uris_variant, startup_id_variant)
                
                # Make the D-Bus call
                connection.call_sync(
                    'org.freedesktop.FileManager1',  # bus name
                    '/org/freedesktop/FileManager1', # object path
                    'org.freedesktop.FileManager1',  # interface name
                    'ShowItems',                     # method name
                    parameters,                      # parameters as GLib.Variant tuple
                    None,                            # reply type
                    Gio.DBusCallFlags.NONE,          # flags
                    -1,                              # timeout (-1 = default)
                    None                             # cancellable
                )
                return
                
        except GLib.Error as e:
            print(f"D-Bus call to FileManager1.ShowItems failed: {e}", file=sys.stderr)
            # Continue to fallback methods
        except Exception as e:
            print(f"Unexpected error using D-Bus: {e}", file=sys.stderr)
            # Continue to fallback methods
        
        # Method 2: Alternative approach using DBusProxy if the first method fails
        try:
            bus = Gio.DBusProxy.new_for_bus_sync(
                Gio.BusType.SESSION,
                Gio.DBusProxyFlags.NONE,
                None,
                'org.freedesktop.FileManager1',
                '/org/freedesktop/FileManager1',
                'org.freedesktop.FileManager1',
                None
            )
            
            # Call ShowItems with proper parameters (no third parameter)
            bus.ShowItems([file_uri], '')
            return
            
        except Exception as e:
            print(f"DBusProxy method also failed: {e}", file=sys.stderr)
            # Fall back to opening the containing directory
        
        # Fallback: Open containing directory without highlighting
        try:
            directory = os.path.dirname(item_path) if os.path.isfile(item_path) else item_path
            subprocess.run(['xdg-open', directory], check=True)
        except Exception as e:
            self.show_error_dialog("Error", 
                f"Could not show '{os.path.basename(item_path)}' in File Manager: {e}")

    def on_context_move_to_trash(self, item_path):
        if not item_path:
            return

        item_name = os.path.basename(item_path)
        dialog = Gtk.MessageDialog(
            transient_for=self,
            modal=True,
            destroy_with_parent=True,
            message_type=Gtk.MessageType.QUESTION,
            buttons=Gtk.ButtonsType.YES_NO,
            text=f"Move '{item_name}' to Trash?",
        )
        dialog.format_secondary_text(
            f"Are you sure you want to move this item to the trash?\nPath: {item_path}"
        )
        
        response = dialog.run()
        dialog.destroy()

        if response == Gtk.ResponseType.YES:
            try:
                gio_file = Gio.File.new_for_path(item_path)
                gio_file.trash_async(
                    GLib.PRIORITY_DEFAULT,
                    None,  # GCancellable
                    self._on_trash_completed,
                    {"path": item_path, "name": item_name}  # user_data
                )
            except Exception as e:
                self.show_error_dialog(
                    "Error Preparing Trash Operation",
                    f"Could not prepare to move '{item_name}' to trash: {e}"
                )

    def _on_trash_completed(self, source_object, res, user_data):
        item_path = user_data["path"]
        item_name = user_data["name"]
        gio_file = source_object

        try:
            success = gio_file.trash_finish(res)
            if success:
                if self.scan_state['current_path']:
                    GLib.idle_add(self.use_path, self.scan_state['current_path'])
            else:
                self.show_error_dialog(
                    "Error Trashing Item",
                    f"Failed to move '{item_name}' to trash. The operation did not report success."
                )
        except GLib.Error as e:
            self.show_error_dialog(
                f"Error Trashing '{item_name}'",
                f"Could not move '{item_name}' to trash: {e.message}"
            )
        except Exception as e:
            self.show_error_dialog(
                f"Unexpected Error Trashing '{item_name}'",
                f"An unexpected error occurred: {e}"
            )

    def show_error_dialog(self, title, message):
        dialog = Gtk.MessageDialog(
            transient_for=self, flags=0,
            message_type=Gtk.MessageType.ERROR,
            buttons=Gtk.ButtonsType.OK, text=title,
        )
        dialog.format_secondary_text(message)
        dialog.run()
        dialog.destroy()


    def use_path(self, path, force_refresh=False):
        print(f"\n[DEBUG] use_path called with: '{path}' (Fresh={force_refresh})")
        # Use GIO for the existence check to handle both native and virtual paths
        # correctly and avoid the "content-type" warnings on startup.
        try:
            gio_file = Gio.File.new_for_path(path)
            path_exists = gio_file.query_exists(None)
            print(f"[DEBUG] GIO check: path_exists = {path_exists}")
        except GLib.Error as e:
            # Handle cases where the path string itself is invalid for GIO
            print(f"[DEBUG] GIO check: GLib.Error: {e.message}")
            path_exists = False

        if not path_exists:
            if not self.is_visible(): 
                self.show_all()
            self.show_error_dialog("Path Not Found", f"The path '{path}' does not exist.")
            self.header_bar.set_title_and_subtitle("SpaceHoarder", "Path not found")
            self.scan_state['current_path'] = path
            self.scan_state['active'] = False
            self.scan_state['error'] = "Path not found"
            self.scan_state['can_go_up'] = (path != os.path.dirname(path))
            self.dirModel = None
            # self.fileRects = None  # REMOVED - This property is obsolete
            self._set_button_sensitivity()
            # CORRECTED: Tell the widget to show an explicit error message
            self.drawing_area.show_message(f"Error: Path not found\n{path}")
            return

        self.scan_state['id_counter'] += 1
        current_scan_id = self.scan_state['id_counter']

        self.scan_state['active_id'] = current_scan_id
        self.scan_state['target_path'] = path
        self.scan_state['active'] = True
        self.scan_state['error'] = None
        
        # Create a new Cancellable for this scan
        cancellable = Gio.Cancellable()
        self.scan_state["cancellable"] = cancellable

        base_name = os.path.basename(path) if path != "/" else "/"
        self.header_bar.set_title_and_subtitle(f"Scanning: {base_name}", path)
        self.header_bar.update_scan_time(None) # Add this line
        self._set_button_sensitivity()

        self.dirModel = None
        # CORRECTED: Tell the widget to display the "Scanning..." message
        # If it's a cached scan, this will flicker briefly or not at all, which is fine.
        # But if we know it's cached, maybe skip? We don't know yet if scanner will hit cache.
        self.drawing_area.show_message(f"Scanning {base_name}...")

        if not self.is_visible():
            self.show_all()

        thread = threading.Thread(target=self._perform_scan, args=(path, current_scan_id, force_refresh))
        thread.daemon = True
        thread.start()

    def _set_button_sensitivity(self):
        is_scanning = self.scan_state['active']
        can_go_up = self.scan_state['can_go_up']
        can_refresh = self.scan_state['current_path'] is not None
        self.header_bar.update_button_sensitivity(is_scanning, can_go_up, can_refresh)

    def _update_scan_progress_ui(self, path):
        """Idle callback to update UI with scan progress."""
        if self.scan_state['active']:
            self.header_bar.path_label_subtitle.set_text(path)
        return False

    def _perform_scan(self, path_to_scan, scan_id_for_this_thread, force_refresh):
        start_time = time.monotonic() # Add this
        
        last_update_time = 0
        def progress_cb(current_path):
             # Print to terminal for debugging/feedback (non-throttled or lightly throttled)
             # Using \r to update the same line, or just print() for a log.
             # User asked for "logging", so a log stream might be better, but for "stuck" checks, 
             # knowing the *current* file is key.
             # Let's print the path. To avoid spam, maybe we can print every X items or just rely on the throttle 
             # if we want to match UI. But user said "debugging happens through terminal".
             # Let's print it. To prevent 1000s of lines per second, we'll use the same throttle 
             # BUT print to stdout.
             
             nonlocal last_update_time
             now = time.monotonic()
             # Throttle updates to 10fps to avoid UI freeze and terminal spam
             if now - last_update_time > 0.1:
                 last_update_time = now
                 GLib.idle_add(self._update_scan_progress_ui, current_path)
                 print(f"[SCANNING] {current_path}", flush=True)

        scan_results = {
            "dir_model": None, "error": None, "path_scanned": path_to_scan,
            "scan_id": scan_id_for_this_thread, "can_go_up": False,
            "duration": 0 # Add this key
        }
        try:
            # This line can return None
            dir_model_instance = scanner.scan_directory(
                path_to_scan, 
                progress_callback=progress_cb,
                cancellable=self.scan_state["cancellable"],
                force_refresh=force_refresh
            )
            
            # --- FIX: Add this check for the None case ---
            if dir_model_instance is None:
                # This path was invalid (e.g., it was a file, or a broken symlink).
                # Set an error and let the UI update handle it.
                scan_results["error"] = "Path is not a valid directory."
                scan_results["can_go_up"] = (path_to_scan != os.path.dirname(path_to_scan))
            else:
                # This block only runs if the scan was successful and we have a valid model.
                scan_results["dir_model"] = dir_model_instance
                if dir_model_instance.path:
                     scan_results["can_go_up"] = (dir_model_instance.path != os.path.dirname(dir_model_instance.path))
                else:
                     scan_results["can_go_up"] = (path_to_scan != os.path.dirname(path_to_scan))

        except Exception as e:
            # Check if it was a cancellation
            if isinstance(e, GLib.Error) and e.code == Gio.IOErrorEnum.CANCELLED:
                 print(f"\n[INFO] Scan cancelled by user.", flush=True)
                 scan_results["error"] = "Scan Cancelled"
            else:
                 scan_results["error"] = str(e)
            scan_results["can_go_up"] = (path_to_scan != os.path.dirname(path_to_scan))

        scan_results["duration"] = time.monotonic() - start_time # Add this
        GLib.idle_add(self._update_ui_after_scan, scan_results)

    def _update_ui_after_scan(self, scan_results):
        received_scan_id = scan_results["scan_id"]
        path_scanned_by_thread = scan_results["path_scanned"]

        if received_scan_id != self.scan_state['active_id']:
            return GLib.SOURCE_REMOVE # Stale scan result

        self.scan_state['active'] = False
        self.dirModel = scan_results["dir_model"]
        self.scan_state['error'] = scan_results["error"]
        self.scan_state['can_go_up'] = scan_results["can_go_up"]

        if self.dirModel:
            self.scan_state['current_path'] = self.dirModel.path
            name = self.dirModel.name or os.path.basename(self.dirModel.path)
            self.header_bar.set_title_and_subtitle(f"SpaceHoarder: {name}", self.dirModel.path)
            self.drawing_area.set_model(self.dirModel) # Give the model to the widget
        else:
            self.scan_state['current_path'] = path_scanned_by_thread
            name = os.path.basename(path_scanned_by_thread) or "Error"
            self.header_bar.set_title_and_subtitle("SpaceHoarder: Error", path_scanned_by_thread)
            err_msg = self.scan_state['error'] or "Could not display path."
            self.drawing_area.show_message(f"Error scanning '{name}':\n{err_msg}") # Show error in widget

        # Add these two lines to update the scan time display
        scan_duration = scan_results.get("duration")
        self.header_bar.update_scan_time(scan_duration)

        self._set_button_sensitivity()
        return GLib.SOURCE_REMOVE # Important: remove source after execution

