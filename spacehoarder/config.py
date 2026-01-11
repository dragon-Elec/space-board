# config.py

MAX_LAYOUT_DEPTH = 16  # Max recursion depth for treemap layout
MIN_RECT_SIZE = 10.0  # Minimum width or height for a rectangle to be processed/drawn further (Spaceman uses 20, adjust as needed)
DIR_CONTENT_PADDING = 3.0 # Padding around the content area of a directory rectangle (Spaceman uses 3.0)
# Your existing FONT_SIZE = 8 and PAD = 1 will also be used.
# Example Palette:
# Dirs: Shades of Blue/Teal (first 5)
# Files: Shades of Green/Orange/Yellow (next 5)
COLORS_STRING = "A0D2DB,7A9E9F,4F6367,B4C5E4,899878," + \
                "F2D0A9,F4A261,E76F51,D8A7CA,A2D2FF"
# LightBlue1, SlateBlueish, DarkSlateGrayish, PeriwinkleLighter, SageGreen,
# PaleOrange, SandyBrown, BurntSienna, OrchidPink, LightSkyBlue

# If you want to strictly separate, you could do:
# DIR_COLORS_STRING = "A0D2DB,7A9E9F,4F6367,B4C5E4,899878"
# FILE_COLORS_STRING = "F2D0A9,F4A261,E76F51,D8A7CA,A2D2FF"
# And then combine/select them in models.py or ui.py.
# For now, the single string is fine, and ui.py can pick.

COLORS = []  # Populated by main.py
FONT_SIZE = 9 # Slightly increased for better readability
PAD = 2       # Increased padding for more breathing room
SORT = True
USE_SCANDIR_RS = True # Default to os.scandir as per user request

ANDROID_PROBE_DIRS = [
    # Core Android paths
    "storage", "sdcard", "emulated", "0", "self", "primary",
    # Media directories
    "DCIM", "Download", "Pictures", "Music", "Movies", "Documents",
    "Alarms", "Ringtones", "Notifications", "Podcasts",
    # App data
    "Android", "Android/data", "Android/obb", "Android/media",
    # Common apps
    "Telegram", "WhatsApp", "Signal",
    # Generic
    "pub", "public", "home", "data"
]
# Path Resolution Settings
DEBUG_RESOLVERS = False          # Set True to see resolver debug output
ENABLE_FUSE_FALLBACK = True      # Enable fallback string parsing if GMount fails

# Scanner Settings
LAZY_ID_FETCH = True
MAX_SCAN_THREADS = 4             # Thread count for GIO scanner
                                 # > 1 = Deep Threading (work-queue parallel)
                                 # = 1 = Single-threaded (debug/fallback)
PROTOCOL_THREAD_LIMITS = {       # Per-protocol overrides
    "dav": 4,    # MiXplorer WebDAV max ceiling (Adaptive scanner will scale 1..4)
    "davs": 4,
}
# Adaptive Concurrency (for Deep Threading mode)
ADAPTIVE_SCANNING = True         # True = ramp up/down based on server stability
                                 # False = fixed thread count (use MAX_SCAN_THREADS)
ADAPTIVE_MIN_THREADS = 1
ADAPTIVE_RAMP_UP_SUCCESSES = 3   # Successful scans required before adding a thread
ADAPTIVE_COOLDOWN_SECONDS = 0.5  # Pause all threads on error (prevents server overload)

RECURSION_LIMIT = 5000           # Tree assembly recursion limit (deep structures)
AUTO_CORRECT_FILES = True        # Convert "dirs that fail enumeration" to files
USE_ASYNC_SCANNER = False        # Experimental: use asyncio-based scanner

# Network Resilience Settings
GIO_TIMEOUT_SECONDS = 30         # Timeout for GIO operations (0 = disabled)
GIO_RETRY_COUNT = 2              # Number of retries for transient network errors
GIO_RETRY_BACKOFF = 1.5          # Exponential backoff multiplier (seconds: 1.5, 2.25, 3.375...)
GIO_RETRYABLE_ERRORS = [
    # Common transient errors worth retrying
    "TIMED_OUT",
    "HOST_NOT_FOUND", 
    "CONNECTION_REFUSED",
    "NETWORK_UNREACHABLE",
    "HOST_UNREACHABLE",
]

# Content Types to treat as files even if reported as directories
# (Fixes issues with .lnk files on WebDAV/FTP being recursed into)
MIME_TYPES_FORCE_FILE = [
    "application/x-ms-shortcut",
    "application/octet-stream",  # Generic binary (often misreported unkown files)
    "application/x-generic",     # GIO generic fallback
]

