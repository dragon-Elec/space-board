
import gi
import sys
import ctypes

try:
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk, Gdk
    import cairo 
    
    print("Pycairo imported successfully")
except ImportError as e:
    print(f"Import failed: {e}")
    sys.exit(1)

# Create a context
surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, 100, 100)
ctx = cairo.Context(surface) # This is a pycairo Context

print(f"Context: {ctx}")

# Solution for PyCairo < 1.17 (common in older distros)
# To get the pointer, usually we treat it as a C structure if we know the layout
# But let's check if there is an easier attribute.

print(f"Dir: {dir(ctx)}")

# Attempt 1: from_buffer trick? No.
# Attempt 2: Use ctypes to read the PycairoContext struct?
# struct PycairoContext { PyObject HEAD; cairo_t *ctx; };
# So the pointer should be at offset sizeof(PyObject).

class PycairoContext(ctypes.Structure):
    _fields_ = [
        ("ob_refcnt", ctypes.c_ssize_t),
        ("ob_type", ctypes.c_void_p),
        ("ctx", ctypes.c_void_p)
    ]

c_ctx = PycairoContext.from_address(id(ctx))
print(f"Extracted Pointer via ctypes: {c_ctx.ctx} (hex: {hex(c_ctx.ctx if c_ctx.ctx else 0)})")

# Sanity check: verify it's not null
if not c_ctx.ctx:
    print("Pointer is NULL!")
else:
    print("Pointer looks valid.")
