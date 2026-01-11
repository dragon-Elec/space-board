# spacehoarder/gio_async.py
"""
Async GIO Scanner for virtual filesystems.

This module provides an asyncio-based scanner that uses GIO async APIs
for efficient network scanning. It offers:
- Explicit batching (reduced network chatter)
- Non-blocking waits (efficient resource usage)
- Full cancellation support

IMPORTANT: This module requires integration with a GLib MainLoop.
For GTK apps, use gbulb or GLib.idle_add to bridge asyncio.
"""

import os
import sys
import time
import asyncio

try:
    import gi
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gio, GLib
except (ImportError, ValueError):
    Gio = None
    GLib = None

from . import config
from . import models
from . import gio_guards


# =============================================================================
# Configuration
# =============================================================================

BATCH_SIZE = 100  # Files to fetch per next_files_async call


# =============================================================================
# Async GIO Scanner
# =============================================================================

class AsyncGioScanner:
    """
    Asyncio-based GIO scanner with batching and full cancellation support.
    """
    
    def __init__(self, root_uri: str, original_path: str = None,
                 progress_callback=None, cancellable: 'Gio.Cancellable' = None):
        """
        Initialize the async scanner.
        
        Args:
            root_uri: GIO-compatible URI (ftp://, dav://, smb://, file://)
            original_path: Original FUSE path (for model generation)
            progress_callback: Optional callback for progress updates
            cancellable: Optional Gio.Cancellable to abort the scan
        """
        self.root_uri = root_uri
        self.original_path = original_path
        self.progress_callback = progress_callback
        self.cancellable = cancellable or Gio.Cancellable.new()
        
        # Concurrency control
        self.concurrency = config.MAX_SCAN_THREADS
        self.sem = asyncio.Semaphore(self.concurrency)
        
        # Deduplication
        self.seen_ids = set()
        
        # Error tracking
        self.errors = []
        
        # Stats
        self.start_time = 0

    async def scan(self) -> 'models.DirModel':
        """
        Main entry point. Scans the root URI and returns a DirModel tree.
        """
        gio_guards.safe_print(f"[ASYNC] Starting scan: {self.root_uri}")
        gio_guards.safe_print(f"[ASYNC] Concurrency: {self.concurrency}")
        
        root_file = Gio.File.new_for_uri(self.root_uri)
        
        # Try to resolve GMount
        try:
            mount = root_file.find_enclosing_mount(None)
            if mount:
                root_file = mount.get_root()
                gio_guards.safe_print(f"[ASYNC] Resolved to GMount: {root_file.get_uri()}")
        except Exception as e:
            gio_guards.safe_print(f"[ASYNC] GMount resolution skipped: {e}")
        
        self.start_time = time.time()
        
        root_path = self.original_path or root_file.get_path() or root_file.get_uri()
        
        try:
            root_model = await self._scan_recursive(root_file, 0, root_path)
        except asyncio.CancelledError:
            gio_guards.safe_print("\n[ASYNC] Scan was cancelled.")
            root_model = models.DirModel(path=root_path, depth=0)
            root_model.error = "Cancelled"
        
        duration = time.time() - self.start_time
        
        # Summary
        gio_guards.safe_print(f"\n{'='*50}")
        gio_guards.safe_print(f"ASYNC SCAN COMPLETE")
        gio_guards.safe_print(f"{'='*50}")
        gio_guards.safe_print(f"Time:   {duration:.2f} seconds")
        gio_guards.safe_print(f"Size:   {root_model.size / (1024*1024):.2f} MB")
        gio_guards.safe_print(f"Errors: {len(self.errors)}")
        
        if self.errors:
            gio_guards.safe_print(f"\nError Details:")
            for err in self.errors[:10]:
                gio_guards.safe_print(f"  - {err}")
            if len(self.errors) > 10:
                gio_guards.safe_print(f"  ... and {len(self.errors) - 10} more")
        gio_guards.safe_print(f"{'='*50}\n")
        
        return root_model

    async def _scan_recursive(self, gio_file, depth: int, path: str) -> 'models.DirModel':
        """Recursively scan a directory and return a DirModel."""
        
        # Check cancellation
        if self.cancellable.is_cancelled():
            raise asyncio.CancelledError()
        
        dir_model = models.DirModel(path=path, depth=depth)
        
        # Semaphore covers entire method
        async with self.sem:
            if depth < 3:
                msg = f"[ASYNC] {os.path.basename(path)}"
                gio_guards.safe_print(f"{msg:<50}", end='\r')
                if self.progress_callback:
                    self.progress_callback(msg)
            
            # Deduplication check
            try:
                id_info = await self._query_info_async(gio_file, "standard::id")
                unique_id = id_info.get_attribute_string("standard::id") if id_info else None
                if unique_id:
                    if unique_id in self.seen_ids:
                        dir_model.error = "Duplicate"
                        return dir_model
                    self.seen_ids.add(unique_id)
            except Exception:
                pass
            
            # Enumerate children
            enumerator = None
            try:
                enumerator = await self._enumerate_children_async(gio_file)
            except Exception as e:
                self.errors.append(f"{path}: enumerate failed - {e}")
                dir_model.error = str(e)
                return dir_model
            
            # Process children
            child_items = []
            total_size = 0
            tasks = []
            
            try:
                while True:
                    if self.cancellable.is_cancelled():
                        raise asyncio.CancelledError()
                    
                    try:
                        file_infos = await self._next_files_async(enumerator, BATCH_SIZE)
                    except Exception as e:
                        self.errors.append(f"{path}: next_files failed - {e}")
                        break
                    
                    if not file_infos:
                        break
                    
                    for file_info in file_infos:
                        child_file = enumerator.get_child(file_info)
                        file_type = file_info.get_file_type()
                        child_path = child_file.get_path() or child_file.get_uri()
                        
                        if file_type == Gio.FileType.DIRECTORY:
                            # Content-type sniffing
                            if gio_guards.is_misidentified_directory(file_info):
                                size = file_info.get_size()
                                child_items.append(models.FileModel(path=child_path, size=size, depth=depth + 1))
                                total_size += size
                            else:
                                # Schedule subdirectory scan
                                task = asyncio.create_task(
                                    self._scan_recursive(child_file, depth + 1, child_path)
                                )
                                tasks.append(task)
                        elif file_type == Gio.FileType.REGULAR:
                            size = file_info.get_size()
                            child_items.append(models.FileModel(path=child_path, size=size, depth=depth + 1))
                            total_size += size
                
                # Wait for all subdirectory scans
                if tasks:
                    results = await asyncio.gather(*tasks, return_exceptions=True)
                    for result in results:
                        if isinstance(result, models.DirModel):
                            child_items.append(result)
                            total_size += result.size
                        elif isinstance(result, Exception):
                            self.errors.append(f"Task error: {result}")
                            
            finally:
                # Always close enumerator
                try:
                    if enumerator:
                        enumerator.close(None)
                except Exception:
                    pass
            
            # Sort if configured
            if config.SORT and child_items:
                child_items.sort(key=lambda x: x.size, reverse=True)
            
            dir_model.contains = child_items
            dir_model.size = total_size
            
        return dir_model

    # =========================================================================
    # Async Bridges: GIO Callbacks -> Python Futures
    # =========================================================================

    def _query_info_async(self, gio_file, attributes: str):
        """Async wrapper for query_info."""
        loop = asyncio.get_running_loop()
        future = loop.create_future()
        
        def callback(source, res, user_data):
            try:
                info = source.query_info_finish(res)
                loop.call_soon_threadsafe(future.set_result, info)
            except Exception as e:
                loop.call_soon_threadsafe(future.set_exception, e)
        
        gio_file.query_info_async(
            attributes,
            Gio.FileQueryInfoFlags.NONE,
            GLib.PRIORITY_DEFAULT,
            self.cancellable,
            callback,
            None
        )
        return future

    def _enumerate_children_async(self, gio_file):
        """Async wrapper for enumerate_children."""
        loop = asyncio.get_running_loop()
        future = loop.create_future()
        
        attributes = "standard::name,standard::type,standard::size,standard::content-type"
        if not config.LAZY_ID_FETCH:
            attributes += ",standard::id"
        
        def callback(source, res, user_data):
            try:
                enumerator = source.enumerate_children_finish(res)
                loop.call_soon_threadsafe(future.set_result, enumerator)
            except Exception as e:
                loop.call_soon_threadsafe(future.set_exception, e)
        
        gio_file.enumerate_children_async(
            attributes,
            Gio.FileQueryInfoFlags.NONE,
            GLib.PRIORITY_DEFAULT,
            self.cancellable,
            callback,
            None
        )
        return future

    def _next_files_async(self, enumerator, num_files: int):
        """Async wrapper for next_files (batch fetch)."""
        loop = asyncio.get_running_loop()
        future = loop.create_future()
        
        def callback(source, res, user_data):
            try:
                file_infos = source.next_files_finish(res)
                loop.call_soon_threadsafe(future.set_result, file_infos)
            except Exception as e:
                loop.call_soon_threadsafe(future.set_exception, e)
        
        enumerator.next_files_async(
            num_files,
            GLib.PRIORITY_DEFAULT,
            self.cancellable,
            callback,
            None
        )
        return future


# =============================================================================
# Public API (matches gio_scanner.scan_with_gio signature)
# =============================================================================

def scan_async(scan_path: str, original_path: str, progress_callback=None, 
               cancellable=None) -> 'models.DirModel | None':
    """
    Async scanner entry point matching scan_with_gio signature.
    
    NOTE: This function runs an asyncio event loop with GLib pumping.
    For GTK integration, this should be called differently (via gbulb).
    """
    if not Gio:
        return None
    
    # Resolve URI
    real_uri = gio_guards.resolve_gvfs_uri(scan_path)
    if real_uri != scan_path:
        gio_guards.safe_print(f"[ASYNC] Resolved FUSE path '{scan_path}' -> '{real_uri}'")
    
    scanner = AsyncGioScanner(
        root_uri=real_uri,
        original_path=original_path,
        progress_callback=progress_callback,
        cancellable=cancellable
    )
    
    # Run with hybrid event loop (GLib + asyncio)
    # TODO: For GTK integration, use gbulb instead
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    
    async def run_scan():
        return await scanner.scan()
    
    scan_task = loop.create_task(run_scan())
    
    try:
        while not scan_task.done():
            # Check cancellation
            if cancellable and cancellable.is_cancelled():
                scan_task.cancel()
                break
            
            # Pump GLib events
            ctx = GLib.MainContext.default()
            while ctx.pending():
                ctx.iteration(False)
            
            # Advance asyncio
            loop.run_until_complete(asyncio.sleep(0.005))
        
        if scan_task.done() and not scan_task.cancelled():
            return scan_task.result()
        else:
            return None
            
    except KeyboardInterrupt:
        gio_guards.safe_print("\n[ASYNC] Interrupted by user.")
        return None
    finally:
        loop.close()
