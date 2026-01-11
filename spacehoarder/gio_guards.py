# spacehoarder/gio_guards.py
"""
Shared utilities for GIO-based scanners.

This module provides common functionality used by both the threaded
(gio_scanner.py) and async (gio_async.py) scanners:
- Retry logic for transient network errors
- Content-type sniffing for misidentified files
- Adaptive concurrency management
- Protocol detection
- Path resolution
"""

import time
import threading

from . import config
from . import resolvers

# GIO imports
try:
    import gi
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gio, GLib
except (ImportError, ValueError):
    Gio = None
    GLib = None


# =============================================================================
# Thread-Safe Printing
# =============================================================================

_print_lock = threading.Lock()

def safe_print(message: str, end: str = '\n', flush: bool = True):
    """Thread-safe print wrapper."""
    with _print_lock:
        print(message, end=end, flush=flush)


# =============================================================================
# Network Resilience
# =============================================================================

def is_retryable_error(error: 'GLib.Error') -> bool:
    """Check if a GLib error is worth retrying."""
    if not GLib:
        return False
    # Code 0 = FAILED (common with WebDAV parse errors)
    if error.code == 0:
        return True
    error_name = Gio.IOErrorEnum(error.code).value_nick.upper().replace('-', '_')
    return error_name in config.GIO_RETRYABLE_ERRORS


def gio_with_retry(operation_func, operation_name: str = "GIO operation", feedback_manager=None):
    """
    Wraps a GIO operation with retry logic.
    
    Args:
        operation_func: Callable that performs the GIO operation
        operation_name: Human-readable name for logging
        feedback_manager: Optional AdaptiveConcurrencyManager to signal failures
    
    Returns:
        The result of operation_func()
    
    Raises:
        GLib.Error: If all retries fail
    """
    last_error = None
    retried = False
    
    for attempt in range(config.GIO_RETRY_COUNT):
        try:
            result = operation_func()
            if retried:
                safe_print(f"[RETRY] {operation_name} succeeded on attempt {attempt + 1}")
            return result
        except GLib.Error as e:
            last_error = e
            if not is_retryable_error(e):
                raise
            
            # ADAPTIVE: Signal instability immediately on first error
            if feedback_manager:
                feedback_manager.report_failure()

            retried = True
            if attempt < config.GIO_RETRY_COUNT - 1:
                wait_time = config.GIO_RETRY_BACKOFF ** (attempt + 1)
                safe_print(f"[RETRY] {operation_name} failed ({e.message}). "
                          f"Attempt {attempt + 1}/{config.GIO_RETRY_COUNT}. "
                          f"Waiting {wait_time:.1f}s...")
                time.sleep(wait_time)
    
    safe_print(f"[FAIL] {operation_name} failed after {config.GIO_RETRY_COUNT} attempts")
    raise last_error


# =============================================================================
# Content-Type Sniffing
# =============================================================================

def is_misidentified_directory(file_info) -> bool:
    """
    Check if a directory should be treated as a file based on content-type.
    
    Some servers (WebDAV, FTP) incorrectly report .lnk files or binary
    files as directories. This function checks the content-type to
    detect such cases.
    """
    if not file_info:
        return False
    ctype = file_info.get_content_type()
    return ctype in config.MIME_TYPES_FORCE_FILE


# =============================================================================
# Protocol Detection
# =============================================================================

def get_protocol(gio_file) -> str:
    """Extract protocol from GIO file URI (e.g., 'ftp', 'dav', 'smb')."""
    uri = gio_file.get_uri()
    return uri.split("://")[0] if "://" in uri else "file"


# =============================================================================
# Path Resolution
# =============================================================================

def resolve_gvfs_uri(path: str) -> str:
    """Resolves a local FUSE path to its native backend URI."""
    return resolvers.resolve_path(path)


# =============================================================================
# Adaptive Concurrency Manager
# =============================================================================

class AdaptiveConcurrencyManager:
    """
    Manages a pool of permits (tokens) that grows/shrinks based on success/failure.
    Acts as a 'Smart Semaphore' for parallel scanners.
    """
    def __init__(self, min_threads: int, max_threads: int):
        self.min_threads = max(1, min_threads)
        self.max_threads = max(1, max_threads)
        
        # Current Concurrency State
        self.target_concurrency = self.max_threads if not config.ADAPTIVE_SCANNING else self.min_threads
        self.current_tokens = self.target_concurrency
        
        # Feedback State
        self.success_streak = 0
        self.cooldown_until = 0
        
        # Locks
        self.lock = threading.Lock()
        self.cond = threading.Condition(self.lock)
        
        safe_print(f"[ADAPTIVE] Initialized. Range: {self.min_threads}-{self.max_threads}. Start: {self.target_concurrency}")

    def acquire_permit(self):
        """
        Blocks until a permit is available. 
        Respects the current 'target_concurrency'.
        """
        with self.cond:
            while True:
                # 1. Check for Cool Down
                now = time.time()
                if now < self.cooldown_until:
                    wait_time = self.cooldown_until - now
                    self.cond.wait(timeout=wait_time)
                    continue

                # 2. Check for Token Availability
                if self.current_tokens > 0:
                    self.current_tokens -= 1
                    return
                
                # 3. Wait for a token to return
                self.cond.wait()

    def release_permit(self):
        """Returns a permit to the pool."""
        with self.cond:
            self.current_tokens += 1
            self.cond.notify()

    def report_success(self):
        """
        Signal that a scan operation succeeded. 
        Promotes ramp-up if enough successes accumulate.
        """
        if not config.ADAPTIVE_SCANNING:
            return

        with self.cond:
            self.success_streak += 1
            if self.success_streak >= config.ADAPTIVE_RAMP_UP_SUCCESSES:
                if self.target_concurrency < self.max_threads:
                    self.target_concurrency += 1
                    self.current_tokens += 1  # Inject a new token immediately
                    self.success_streak = 0
                    safe_print(f"[ADAPTIVE] Stability Good. Ramping UP to {self.target_concurrency} threads.")
                    self.cond.notify_all()

    def report_failure(self):
        """
        Signal that a scan operation failed (IOError, Parse Error).
        Triggers immediate backoff.
        """
        if not config.ADAPTIVE_SCANNING:
            return

        with self.cond:
            # Only backoff if we aren't already at minimum
            if self.target_concurrency > self.min_threads:
                new_target = max(self.min_threads, self.target_concurrency - 1)
                
                drop_amount = self.target_concurrency - new_target
                self.target_concurrency = new_target
                
                # Remove tokens from the pool (virtually)
                self.current_tokens -= drop_amount
                
                safe_print(f"[ADAPTIVE] Instability detected! Backing OFF to {self.target_concurrency} threads.")
            
            # Reset streak
            self.success_streak = 0
            
            # Trigger Cool Down
            self.cooldown_until = time.time() + config.ADAPTIVE_COOLDOWN_SECONDS
            self.cond.notify_all()
