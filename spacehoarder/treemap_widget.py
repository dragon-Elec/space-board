import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, Gdk, GLib, GObject

from . import config
from . import models
import math
from . import treemap_accelerator
import ctypes

class PycairoContext(ctypes.Structure):
    _fields_ = [
        ("ob_refcnt", ctypes.c_ssize_t),
        ("ob_type", ctypes.c_void_p),
        ("ctx", ctypes.c_void_p)
    ]

class TreemapWidget(Gtk.DrawingArea):
    """
    A self-contained widget for displaying a filesystem treemap.
    It handles its own drawing, layout calculation, tooltips, and clicks.
    """
    # --- Custom Signals ---
    __gsignals__ = {
        'directory-activated': (GObject.SIGNAL_RUN_FIRST, None, (str,)),
        'item-right-clicked': (GObject.SIGNAL_RUN_FIRST, None, (object, GObject.TYPE_PYOBJECT,))
    }

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.add_events(Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.POINTER_MOTION_MASK)
        self.set_has_tooltip(True)

        self._model = None
        self._file_rects = [] # List of FileRect objects (calculated layout)
        self._last_size = (0, 0)
        self._rust_model_cache = None # Cache for the Rust-side model representation

        self.connect("draw", self.on_draw)
        self.connect("query-tooltip", self.on_query_tooltip)
        self.connect("button-press-event", self.on_button_press_event)
        

    # --- Public API Methods ---
    def set_model(self, file_model):
        self._model = file_model
        self._file_rects = []
        self._last_size = (0, 0)
        self._message = None # Clear any previous message (e.g., "Scanning...")
        self._rust_model_cache = None # Reset cache
        
        # Pre-convert to Rust model immediately if valid
        if self._model and self._model.path:
             try:
                 print(f"Creating Rust cache for {self._model.path}...")
                 import time
                 t0 = time.time()
                 self._rust_model_cache = treemap_accelerator.RustLayoutModel(self._model)
                 t1 = time.time()
                 print(f"Rust cache created in {(t1-t0)*1000:.2f}ms")
             except Exception as e:
                 print(f"Failed to create Rust cache: {e}")
                 self._rust_model_cache = None

        self.queue_draw()

    def show_message(self, text):
        self._model = None
        self._file_rects = []
        self._message = text
        self.queue_draw()

    # --- GTK Signal Handlers and Overrides ---
    def on_draw(self, widget, cr):
        import time
        t0 = time.time()
        
        rect = self.get_allocation()
        width, height = rect.width, rect.height
        style_context = self.get_style_context()
        bg_color = style_context.get_background_color(Gtk.StateFlags.NORMAL)
        Gdk.cairo_set_source_rgba(cr, bg_color)
        cr.rectangle(0, 0, width, height)
        cr.fill()

        if self._message:
            self._draw_message(cr, width, height)
        elif self._model and self._model.size > 0:
            if (width, height) != self._last_size:
                self._last_size = (width, height)
                # We typically rely on 'draw_layout' for rendering, but we still need the rects 
                # for hit testing (mouse clicks, tooltips).
                # Since Rust is now fast (<1 ms layout), getting this list is cheap.
                self._file_rects = treemap_accelerator.calculate_layout(
                     self._rust_model_cache, 
                     float(width), 
                     float(height), 
                     2.0, # min_size
                     float(config.PAD),
                     len(config.COLORS)
                )

            if self._file_rects:
                # --- NATIVE RUST DRAWING ---
                try:
                    # Extract pointer from PyCairo context
                    # c_ctx = PycairoContext.from_address(id(cr))
                    # ctx_ptr = c_ctx.ctx
                    
                    # Safer approach if we aren't 100% sure of id() -> address mapping for extension types 
                    # (though it usually is true in CPython). 
                    # Using the check_cairo_ptr.py finding: id(ctx) seems to point to the struct.
                    c_ctx = PycairoContext.from_address(id(cr))
                    ctx_ptr = c_ctx.ctx
                    
                    if not ctx_ptr:
                        raise ValueError("Null Cairo pointer")

                    treemap_accelerator.draw_layout(
                        self._rust_model_cache,
                        ctx_ptr,
                        float(width), # Must pass width
                        float(height), # Must pass height
                        config.COLORS,
                        float(config.FONT_SIZE),
                        float(config.PAD)
                    )
                    # print("DEBUG: Rendered with Pure Rust!", flush=True) 

                except Exception as e:
                    print(f"Rust Drawing Failed: {e}. Falling back to Python.")
                    import traceback
                    traceback.print_exc()
                    self._draw_file_rects(cr)
        elif self._model is not None:
             self._draw_message(cr, width, height, f"Directory '{self._model.name}' is empty or inaccessible.")
             
        t1 = time.time()
        # Only print if it takes significant time (> 10ms)
        duration = (t1 - t0) * 1000
        if duration > 5:
            print(f"UI Draw: {len(self._file_rects)} rects in {duration:.2f}ms")
            
        return False

    def on_button_press_event(self, widget, event):
        if not self._file_rects or self._model is None: return False
        clicked_rect = self._find_rect_at_position(event.x, event.y)
        if not clicked_rect or not clicked_rect.model or not hasattr(clicked_rect.model, 'path'): return False

        if event.button == 1:
            if isinstance(clicked_rect.model, models.DirModel) and clicked_rect.model.path != self._model.path:
                self.emit("directory-activated", clicked_rect.model.path)
                return True
        elif event.button == 3:
            self.emit("item-right-clicked", clicked_rect.model, event)
            return True
        return False

    def on_query_tooltip(self, widget, x, y, keyboard_mode, tooltip):
        found_rect = self._find_rect_at_position(x, y)
        if not found_rect or not found_rect.model: return False

        size_str = self._format_size_for_display(found_rect.model.size)
        tooltip_text = f"{found_rect.model.name}\nSize: {size_str}"
        if isinstance(found_rect.model, models.DirModel) and hasattr(found_rect.model, 'contains'):
             tooltip_text += f"\nItems: {len(found_rect.model.contains)}"
        tooltip.set_text(tooltip_text)
        return True

    # --- Internal Helper and Drawing Methods ---
    def _find_rect_at_position(self, x, y):
        for fr in reversed(self._file_rects):
            if x >= fr.x and x < fr.x + fr.w and y >= fr.y and y < fr.y + fr.h:
                return fr
        return None

    def _draw_message(self, cr, width, height, custom_text=None):
        text = custom_text if custom_text is not None else self._message
        if not text: return
        
        style_context = self.get_style_context()
        fg_color = style_context.get_color(Gtk.StateFlags.NORMAL)
        Gdk.cairo_set_source_rgba(cr, fg_color)
        cr.select_font_face("Sans")
        cr.set_font_size(14)
        
        lines = text.split('\n')
        extents = [cr.text_extents(line) for line in lines]
        total_h = sum(e.height for e in extents) + (len(lines) - 1) * 4
        
        y = (height - total_h) / 2
        for i, line in enumerate(lines):
            e = extents[i]
            x = (width - e.width) / 2 - e.x_bearing
            cr.move_to(x, y - e.y_bearing)
            cr.show_text(line)
            y += e.height + 4

    def _draw_file_rects(self, cr):
        cr.select_font_face("Sans")
        cr.set_font_size(config.FONT_SIZE)
        style_context = self.get_style_context()

        # --- OPTIMIZATION: Hoist invariant calculations out of the loop ---
        # 1. Get theme text color once
        theme_text_rgba = style_context.get_color(Gtk.StateFlags.NORMAL)
        theme_text_lum = (0.299*theme_text_rgba.red + 0.587*theme_text_rgba.green + 0.114*theme_text_rgba.blue)
        
        # 2. Pre-calculate text colors for each palette color to avoid math per-rect
        # cache is a list of Gdk.RGBA or tuples suitable for cairo_set_source_rgba
        palette_text_colors = []
        if config.COLORS:
             for color in config.COLORS:
                 # color is (r, g, b) tuple
                 rect_fill_lum = (0.299*color[0] + 0.587*color[1] + 0.114*color[2])
                 # Logic: use theme color if contrast is good, else B&W
                 # Contrast check: same luminance polarity?
                 use_theme = (rect_fill_lum > 0.5) == (theme_text_lum < 0.5)
                 if use_theme:
                     palette_text_colors.append(theme_text_rgba)
                 else:
                     palette_text_colors.append(Gdk.RGBA(0.95,0.95,0.95,1.0) if rect_fill_lum < 0.5 else Gdk.RGBA(0.1,0.1,0.1,1.0))
        
        # fallback if no colors
        fallback_text_color = theme_text_rgba

        num_colors = len(config.COLORS) if config.COLORS else 0

        # Pre-allocate constants
        PAD = config.PAD
        FONT_SIZE = config.FONT_SIZE
        # Threshold for drawing text (skip tiny boxes)
        # Increased threshold to avoid drawing text that is too small to be useful
        TEXT_THRESHOLD = FONT_SIZE + 2 * PAD + 10 
        
        # CULLING THRESHOLD: 
        # If a box is smaller than this (in pixels), it is invisible to the eye.
        # Skipping it saves the GPU from processing "sub-pixel" garbage.
        CULL_SIZE = 2.0
        
        # AVERAGE CHAR WIDTH ESTIMATE
        # Used for fast python-side truncation instead of expensive Cairo measurement
        AVG_CHAR_WIDTH = FONT_SIZE * 0.6

        for f_rect in self._file_rects:
            # OPTIMIZATION: Size Culling
            # If the box is too small to be seen, skip it entirely.
            if f_rect.w < CULL_SIZE or f_rect.h < CULL_SIZE:
                continue

            # 3. Fast Color lookup
            idx = getattr(f_rect, 'colorIndex', getattr(f_rect, 'color_index', 0))
            
            # Determine background color
            if num_colors > 0:
                 safe_idx = idx % num_colors
                 bg_color = config.COLORS[safe_idx]
                 text_color_to_use = palette_text_colors[safe_idx]
            else:
                 bg_color = (0.7, 0.7, 0.7)
                 text_color_to_use = fallback_text_color

            # Draw Rectangle
            cr.set_source_rgb(*bg_color)
            cr.rectangle(f_rect.x, f_rect.y, f_rect.w, f_rect.h)
            cr.fill_preserve()
            
            # Draw Border (Simple multiplication is fast enough to minimize state changes)
            border_factor = 0.7
            cr.set_source_rgb(bg_color[0]*border_factor, bg_color[1]*border_factor, bg_color[2]*border_factor)
            cr.set_line_width(1.0)
            cr.stroke()

            # 4. Draw Text (Fast Estimation Mode)
            # Only attempt if the box is big enough to theoretically hold text
            if min(f_rect.w, f_rect.h) > TEXT_THRESHOLD:
                
                # Available width for text
                avail_w = f_rect.w - 2 * (PAD + 1)
                
                # Fast Estimate: How many chars fit?
                # Adjusted to 0.5 * FONT_SIZE to be less aggressive (fit more text)
                # This assumes a slightly tighter packing for "i", "l", etc.
                est_max_chars = int(avail_w / (FONT_SIZE * 0.5))
                
                if est_max_chars > 2:
                    Gdk.cairo_set_source_rgba(cr, text_color_to_use)
                    
                    # Python-side Truncation (Relaxed)
                    # We check against 'est_max_chars' primarily to skip HUGE strings
                    # If it's close, we let Cairo clip it naturally to avoid cutting off "fitting" text
                    if len(f_rect.name) > est_max_chars:
                          # Only add ".." if it's GROSSLY too long (e.g. 20% over)
                          # otherwise, let the clip handle the edge cases so we don't prematurely hide chars
                          if len(f_rect.name) > est_max_chars * 1.2:
                               if est_max_chars > 3:
                                   display_name = f_rect.name[:est_max_chars-2] + ".."
                               else:
                                   display_name = f_rect.name[:est_max_chars]
                          else:
                               display_name = f_rect.name
                    else:
                         display_name = f_rect.name

                    cr.save()
                    pad_plus_1 = PAD + 1
                    
                    # We still Clip for safety/visual polish (in case estimate is slightly off)
                    cr.rectangle(f_rect.x + pad_plus_1, f_rect.y + pad_plus_1, f_rect.w - 2 * pad_plus_1, f_rect.h - 2 * pad_plus_1)
                    cr.clip()
                    
                    text_x_pos = f_rect.x + pad_plus_1
                    text_y_baseline = f_rect.y + pad_plus_1 + FONT_SIZE
                    
                    cr.move_to(text_x_pos, text_y_baseline)
                    cr.show_text(display_name)
                    
                    cr.restore()
                
    def _format_size_for_display(self, size):
        if size <= 0: return "0 B"
        names = ("B", "KB", "MB", "GB", "TB")
        i = min(len(names)-1, int(math.floor(math.log(size, 1024))))
        s = round(size / math.pow(1024, i), 2)
        return f"{s} {names[i]}"

    # --- Layout Calculation Logic ---
    def _get_all_rects_for_model(self, model, size_tuple):
        if not model or not model.path: return []

        try:
            # Call Rust Accelerator!
            if self._rust_model_cache:
                # Use cached model -> ZERO overhead
                return treemap_accelerator.calculate_layout(
                    self._rust_model_cache, 
                    float(size_tuple[0]), 
                    float(size_tuple[1]), 
                    float(config.MIN_RECT_SIZE), 
                    float(config.PAD),
                    len(config.COLORS) if config.COLORS else 0
                )
            else:
                 # Fallback if cache creation failed
                 print("Warning: Using slow path (no cache)")
                 # We'd need a temporary conversion here if we supported it, 
                 # but for now let's just return empty or try to create on fly?
                 # Creating on fly:
                 self._rust_model_cache = treemap_accelerator.RustLayoutModel(model)
                 return treemap_accelerator.calculate_layout(
                    self._rust_model_cache, 
                    float(size_tuple[0]), 
                    float(size_tuple[1]), 
                    float(config.MIN_RECT_SIZE), 
                    float(config.PAD),
                    len(config.COLORS) if config.COLORS else 0
                )

        except Exception as e:
            print(f"Rust Layout Error: {e}")
            import traceback
            traceback.print_exc()
            return []

    # _compute_rects_recursive and _partition_space are no longer needed in Python!
    # They are now in Rust. We can remove them to clean up, or comment them out.
    # For now, I will remove them to prove it is gone.


    def _apply_single_item_padding(self, group, bound):
        if len(group) == 1:
            pad = config.PAD
            px, py, pw, ph = bound
            new_w = max(0.0, pw - 2 * pad)
            new_h = max(0.0, ph - 2 * pad)

            if new_w >= config.MIN_RECT_SIZE and new_h >= config.MIN_RECT_SIZE :
                 return (px + pad, py + pad, new_w, new_h)
            elif new_w > 0 and new_h > 0:
                 return (px + pad if pw > 2*pad else px,
                         py + pad if ph > 2*pad else py,
                         new_w, new_h)
        return bound
# --- END OF FILE ---
