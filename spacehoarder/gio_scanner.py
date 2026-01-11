# spacehoarder/gio_scanner.py
"""
GIO-based scanner for virtual filesystems (FTP, SMB, WebDAV, etc.)

This module provides network-optimized scanning using GIO's native protocol support.
It bypasses the kernel FUSE layer for better performance and reliability.

Scan Modes:
  - Deep Threading (_WorkQueueScanner): Work-queue based parallel scanning.
    All threads share a queue of directories, keeping all workers busy.
    Supports adaptive concurrency (ramps up/down based on server stability).
  
  - Single Threaded (_recursive_scan_gio): Simple recursive scan for debugging
    or servers that reject concurrent connections.

For local paths, use scanner.py (os.scandir/scandir-rs) instead.
"""

import os
import queue
import threading
import sys
import time

from . import models
from . import config
from . import gio_guards

# GIO imports
try:
    import gi
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gio, GLib
except (ImportError, ValueError):
    Gio = None
    GLib = None


# =============================================================================
# Deep Threading: Work-Queue Based Parallel Scanner
# =============================================================================

class _WorkQueueScanner:
    """
    Thread-safe work-queue based scanner for deep parallelization.
    All threads share a queue of directories to scan, keeping all workers busy.
    """
    def __init__(self, root_gfile, original_path, progress_callback, cancellable):
        self.root_gfile = root_gfile
        self.original_path = original_path
        self.progress_callback = progress_callback
        self.cancellable = cancellable
        
        self.work_queue = queue.Queue()
        self.seen_ids = set()
        self.seen_ids_lock = threading.Lock()
        
        self.results = {}
        self.results_lock = threading.Lock()
        
        self.pending_count = 0
        self.pending_lock = threading.Lock()
        self.done_event = threading.Event()
        
        if config.LAZY_ID_FETCH:
            self.attrs = "standard::name,standard::type,standard::size,standard::content-type"
        else:
            self.attrs = "standard::name,standard::type,standard::size,standard::id,standard::content-type"
        
        self.protocol = gio_guards.get_protocol(root_gfile)
        
        # Initialize Adaptive Manager
        min_load = config.ADAPTIVE_MIN_THREADS
        max_load = config.PROTOCOL_THREAD_LIMITS.get(self.protocol, config.MAX_SCAN_THREADS)
        self.adaptive_manager = gio_guards.AdaptiveConcurrencyManager(min_load, max_load)

        # Stats Tracking
        self.failed_paths = []
        self.failed_paths_lock = threading.Lock()
        self.start_time = 0
    
    def _increment_pending(self, count=1):
        with self.pending_lock:
            self.pending_count += count
    
    def _decrement_pending(self):
        with self.pending_lock:
            self.pending_count -= 1
            if self.pending_count == 0:
                self.done_event.set()
    
    def _check_cancelled(self):
        if self.cancellable and self.cancellable.is_cancelled():
            raise GLib.Error("Scan cancelled", code=Gio.IOErrorEnum.CANCELLED)
    
    def _worker(self):
        """Worker thread: pull directories from queue and scan them."""
        while True:
            try:
                work_item = self.work_queue.get(timeout=0.1)
            except queue.Empty:
                if self.done_event.is_set():
                    break
                continue
            
            if work_item is None:
                break
            
            gio_file, depth, parent_path = work_item
            
            # ADAPTIVE: Acquire Token
            self.adaptive_manager.acquire_permit()
            
            try:
                self._scan_directory(gio_file, depth, parent_path)
                # ADAPTIVE: Report Success
                self.adaptive_manager.report_success()
            except GLib.Error as e:
                # ADAPTIVE: Report Failure on critical errors
                if self.protocol in ["dav", "davs", "ftp"] and e.code == 0:
                     self.adaptive_manager.report_failure()
                
                if e.code == Gio.IOErrorEnum.CANCELLED:
                    break
            except Exception as ex:
                gio_guards.safe_print(f"[WARN] Worker exception: {ex}")
                self.adaptive_manager.report_failure()
            finally:
                # ADAPTIVE: Release Token
                self.adaptive_manager.release_permit()
                
                self._decrement_pending()
                self.work_queue.task_done()
    
    def _scan_directory(self, gio_file, depth, parent_path):
        """Scan a single directory and queue its subdirectories."""
        self._check_cancelled()
        
        current_path = gio_file.get_path() or gio_file.get_uri()
        
        if depth < 4:
            msg = f"[SCAN] {os.path.basename(current_path)}..."
            gio_guards.safe_print(f"{msg}{' ' * 30}", end='\r')
            if self.progress_callback:
                self.progress_callback(msg)
        
        # Deduplication check
        try:
            info = gio_guards.gio_with_retry(
                lambda: gio_file.query_info("standard::id", Gio.FileQueryInfoFlags.NONE, None),
                f"query_info({current_path})",
                feedback_manager=self.adaptive_manager
            )
            unique_id = info.get_attribute_string("standard::id")
            if unique_id:
                with self.seen_ids_lock:
                    if unique_id in self.seen_ids:
                        dup_model = models.DirModel(path=current_path, depth=depth)
                        dup_model.error = "Duplicate"
                        with self.results_lock:
                            if parent_path not in self.results:
                                self.results[parent_path] = []
                            self.results[parent_path].append(dup_model)
                        return
                    self.seen_ids.add(unique_id)
        except Exception:
            pass
        
        child_items = []
        total_size = 0
        subdirs_to_queue = []
        
        try:
            enumerator = gio_guards.gio_with_retry(
                lambda: gio_file.enumerate_children(self.attrs, Gio.FileQueryInfoFlags.NONE, self.cancellable),
                f"enumerate({current_path})",
                feedback_manager=self.adaptive_manager
            )
            
            for file_info in enumerator:
                self._check_cancelled()
                child_gfile = enumerator.get_child(file_info)
                file_type = file_info.get_file_type()
                child_path = child_gfile.get_path() or child_gfile.get_uri()
                
                if file_type == Gio.FileType.DIRECTORY:
                    # SNIFF_FIX: Check for misidentified files (e.g. .lnk shortcuts)
                    if gio_guards.is_misidentified_directory(file_info):
                        size = file_info.get_size()
                        file_model = models.FileModel(path=child_path, size=size, depth=depth + 1)
                        child_items.append(file_model)
                        total_size += size
                    else:
                        subdirs_to_queue.append((child_gfile, depth + 1, current_path))
                        child_model = models.DirModel(path=child_path, depth=depth + 1)
                        child_items.append(child_model)
                elif file_type == Gio.FileType.REGULAR:
                    size = file_info.get_size()
                    file_model = models.FileModel(path=child_path, size=size, depth=depth + 1)
                    child_items.append(file_model)
                    total_size += size
                    
        except GLib.Error as e:
            # AUTO-CORRECT: Handle files misreported as directories (FTP & WebDAV)
            is_generic_fail = (e.code == 0)
            is_not_dir = (e.code == Gio.IOErrorEnum.NOT_DIRECTORY)
            
            should_autocorrect = (
                config.AUTO_CORRECT_FILES and 
                (self.protocol in ["ftp", "dav", "davs"]) and 
                (is_not_dir or is_generic_fail)
            )

            if should_autocorrect:
                size = 0
                try:
                    f_info = gio_file.query_info("standard::size", Gio.FileQueryInfoFlags.NONE, None)
                    size = f_info.get_size()
                except Exception:
                    pass
                
                corrected_model = models.FileModel(path=current_path, size=size, depth=depth)
                with self.results_lock:
                    if parent_path not in self.results:
                        self.results[parent_path] = []
                    self.results[parent_path].append(corrected_model)
                
                gio_guards.safe_print(f"[INFO] Auto-corrected '{os.path.basename(current_path)}' from Dir -> File (Size: {size})")
                return

            # FTP-ONLY: Check for trailing whitespace
            folder_name = os.path.basename(current_path)
            if self.protocol == "ftp" and folder_name != folder_name.rstrip() and e.code == Gio.IOErrorEnum.NOT_DIRECTORY:
                gio_guards.safe_print(f"[WARN] Folder '{folder_name}' has trailing whitespace - this FTP server refused access.")

            error_model = models.DirModel(path=current_path, depth=depth)
            error_model.error = "is_a_file" if e.code == Gio.IOErrorEnum.NOT_DIRECTORY else e.message
            
            if e.code != Gio.IOErrorEnum.NOT_DIRECTORY:
                 with self.failed_paths_lock:
                     self.failed_paths.append(current_path)

            gio_guards.safe_print(f"[DEBUG] Error scanning '{os.path.basename(current_path)}': {e.message} (Code: {e.code})")
            
            # FTP-ONLY: Handle Root Rescue Logic
            is_root_error = (self.protocol == "ftp" and depth == 0 and (e.code == Gio.IOErrorEnum.NOT_SUPPORTED or e.code == Gio.IOErrorEnum.NOT_DIRECTORY))
            if is_root_error:
                gio_guards.safe_print(f"\n[WARN] Root enumeration failed in Deep Scanner (Code: {e.code}). Attempting rescue...")
                try:
                     rescue_items = _attempt_root_rescue(gio_file, depth, self.seen_ids, 
                                                       self.progress_callback, self.cancellable)
                     if rescue_items:
                         with self.results_lock:
                             if "__ROOT__" not in self.results:
                                 self.results["__ROOT__"] = []
                             self.results["__ROOT__"].extend(rescue_items)
                         return
                except Exception as rescue_exc:
                     gio_guards.safe_print(f"[WARN] Root rescue failed: {rescue_exc}")

            with self.results_lock:
                if parent_path not in self.results:
                    self.results[parent_path] = []
                self.results[parent_path].append(error_model)
            return
        
        with self.results_lock:
            if parent_path not in self.results:
                self.results[parent_path] = []
            dir_model = models.DirModel(path=current_path, depth=depth)
            dir_model.contains = child_items
            dir_model.size = total_size
            self.results[parent_path].append(dir_model)
        
        if subdirs_to_queue:
            self._increment_pending(len(subdirs_to_queue))
            for item in subdirs_to_queue:
                self.work_queue.put(item)
    
    def run(self) -> models.DirModel:
        """Execute the parallel scan and return the assembled tree."""
        root_path = self.original_path or self.root_gfile.get_path() or self.root_gfile.get_uri()
        
        self._increment_pending(1)
        self.work_queue.put((self.root_gfile, 0, "__ROOT__"))
        
        self.start_time = time.time()
        
        # Use protocol-specific thread limit if defined
        thread_count = config.PROTOCOL_THREAD_LIMITS.get(self.protocol, config.MAX_SCAN_THREADS)
        
        workers = []
        for _ in range(thread_count):
            t = threading.Thread(target=self._worker, daemon=True)
            t.start()
            workers.append(t)
        
        self.done_event.wait()
        
        for _ in workers:
            self.work_queue.put(None)
        for t in workers:
            t.join(timeout=1.0)
        
        gio_guards.safe_print("\n[SCAN] Deep Parallel Scan complete." + (' ' * 50))
        
        # FINAL REPORT
        duration = time.time() - self.start_time
        gio_guards.safe_print("\n" + "="*60)
        gio_guards.safe_print("SCAN SUMMARY")
        gio_guards.safe_print("="*60)
        gio_guards.safe_print(f"Time Taken  : {duration:.2f} seconds")
        gio_guards.safe_print(f"Errors Found: {len(self.failed_paths)}")
        
        if self.failed_paths:
            gio_guards.safe_print("\nFAILED PATHS (Copy-Paste to fix):")
            gio_guards.safe_print("-" * 30)
            for p in self.failed_paths:
                gio_guards.safe_print(f"'{p}'")
            gio_guards.safe_print("-" * 30)
        gio_guards.safe_print("="*60 + "\n")
        
        return self._assemble_tree(root_path)
    
    def _assemble_tree(self, root_path) -> models.DirModel:
        """Recursively assemble the tree and calculate sizes."""
        original_limit = sys.getrecursionlimit()
        sys.setrecursionlimit(max(original_limit, config.RECURSION_LIMIT))
        
        try:
            root_models = self.results.get("__ROOT__", [])
            if not root_models:
                return models.DirModel(path=root_path, depth=0)
            
            root_model = root_models[-1]
            self._aggregate_children(root_model)
            return root_model
        finally:
            sys.setrecursionlimit(original_limit)
    
    def _aggregate_children(self, dir_model):
        """Recursively attach children from results and calculate sizes."""
        if not isinstance(dir_model, models.DirModel):
            return
        
        current_path = dir_model.path
        child_results = self.results.get(current_path, [])
        
        # O(1) lookup instead of O(N) nested loop
        results_map = {r.path: r for r in child_results}
        
        updated_contains = []
        for child in dir_model.contains:
            actual = results_map.get(child.path)
            if actual:
                if isinstance(actual, models.DirModel):
                    self._aggregate_children(actual)
                updated_contains.append(actual)
            else:
                updated_contains.append(child)
        
        dir_model.contains = updated_contains
        total_size = sum(item.size for item in dir_model.contains)
        dir_model.size = total_size
        
        if config.SORT and dir_model.contains:
            dir_model.contains.sort(key=lambda x: x.size, reverse=True)


# =============================================================================
# Root Rescue Logic
# =============================================================================

def _attempt_root_rescue(gio_file, depth, seen_ids, progress_callback, cancellable) -> list:
    """
    Attempt recovery when root enumeration fails.
    Strategies: Mount Discovery, then Root Probe.
    """
    found_items = []
    found_any = False
    
    try:
        uri_parts = gio_file.get_uri().split('/')
        base_uri_prefix = f"{uri_parts[0]}//{uri_parts[2]}"
        for mount in Gio.VolumeMonitor.get().get_mounts():
            if mount.get_root().get_uri().startswith(base_uri_prefix):
                child_model = _recursive_scan_gio(mount.get_root(), depth + 1, seen_ids, 
                                                  progress_callback=progress_callback, cancellable=cancellable)
                if child_model.error != "Duplicate" and (child_model.contains or child_model.size > 0):
                    found_items.append(child_model)
                    found_any = True
    except Exception as mount_exc:
        gio_guards.safe_print(f"\n[WARN] Mount discovery failed: {mount_exc}")

    if not found_any:
        gio_guards.safe_print("\n[WARN] Mount discovery found nothing. Falling back to probing...")
        for name in config.ANDROID_PROBE_DIRS:
            try:
                child = gio_file.get_child(name)
                child_model = _recursive_scan_gio(child, depth + 1, seen_ids, 
                                                  progress_callback=progress_callback, cancellable=cancellable)
                if child_model.error != "Duplicate" and (child_model.contains or child_model.size > 0):
                    found_items.append(child_model)
            except Exception:
                continue
    
    return found_items


# =============================================================================
# Single-Threaded Recursive Scanner (Fallback/Debug)
# =============================================================================

def _recursive_scan_gio(gio_file, depth, seen_ids, original_path=None, progress_callback=None, cancellable=None) -> models.DirModel:
    """
    Recursive GIO scanner with deduplication and self-correction.
    Used as fallback when MAX_SCAN_THREADS=1, or for debugging.
    """
    current_path = original_path if original_path is not None else gio_file.get_path()
    dir_model = models.DirModel(path=current_path, depth=depth)
    child_items = []
    total_size = 0
    
    if config.LAZY_ID_FETCH:
        attributes = "standard::name,standard::type,standard::size,standard::content-type"
    else:
        attributes = "standard::name,standard::type,standard::size,standard::id,standard::content-type"

    if cancellable and cancellable.is_cancelled():
        raise GLib.Error("Scan cancelled by user", code=Gio.IOErrorEnum.CANCELLED)

    if depth < 4:
        msg = f"[SCAN] Processing: {os.path.basename(current_path)}..."
        gio_guards.safe_print(f"{msg}{' ' * 30}", end='\r')
        if progress_callback:
            progress_callback(msg)

    # Deduplication
    try:
        info = gio_guards.gio_with_retry(
            lambda: gio_file.query_info("standard::name,standard::type,standard::size,standard::id,standard::content-type", 
                                       Gio.FileQueryInfoFlags.NONE, None),
            f"query_info({os.path.basename(current_path)})"
        )
        unique_id = info.get_attribute_string("standard::id")
        if unique_id:
            if unique_id in seen_ids:
                dir_model.error = "Duplicate"
                return dir_model
            if info.get_file_type() == Gio.FileType.DIRECTORY:
                seen_ids.add(unique_id)
    except GLib.Error as e:
        dir_model.error = f"Query Info Error: {e.message}"
        return dir_model

    # Enumeration
    try:
        enumerator = gio_guards.gio_with_retry(
            lambda: gio_file.enumerate_children(attributes, Gio.FileQueryInfoFlags.NONE, cancellable),
            f"enumerate_children({os.path.basename(current_path)})"
        )
    except GLib.Error as e:
        if e.code == Gio.IOErrorEnum.NOT_DIRECTORY:
            dir_model.error = "is_a_file"
            return dir_model

        is_root_error = (depth == 0 and (e.code == Gio.IOErrorEnum.NOT_SUPPORTED or e.code == Gio.IOErrorEnum.NOT_DIRECTORY))
        if is_root_error:
            gio_guards.safe_print(f"\n[WARN] Root enumeration failed (Code: {e.code}). Attempting rescue...")
            rescue_items = _attempt_root_rescue(gio_file, depth, seen_ids, progress_callback, cancellable)
            if rescue_items:
                child_items.extend(rescue_items)
                total_size += sum(item.size for item in rescue_items)
            else:
                dir_model.error = e.message
        else:
            dir_model.error = e.message
        
        dir_model.contains = child_items
        dir_model.size = total_size
        if depth == 0:
            gio_guards.safe_print("\n[SCAN] Scan complete." + (' ' * 50))
        return dir_model

    # Iteration
    for file_info in enumerator:
        if cancellable and cancellable.is_cancelled():
            raise GLib.Error("Scan cancelled by user", code=Gio.IOErrorEnum.CANCELLED)
             
        child_gfile = enumerator.get_child(file_info)
        file_type = file_info.get_file_type()
        
        if file_type == Gio.FileType.DIRECTORY:
            # SNIFF_FIX: Check for misidentified files (e.g. .lnk shortcuts)
            if gio_guards.is_misidentified_directory(file_info):
                size = file_info.get_size()
                child_items.append(models.FileModel(path=child_gfile.get_path(), size=size, depth=depth + 1))
                total_size += size
                continue

            unique_id = None
            if config.LAZY_ID_FETCH:
                try:
                    id_info = child_gfile.query_info("standard::id", Gio.FileQueryInfoFlags.NONE, None)
                    unique_id = id_info.get_attribute_string("standard::id")
                except Exception:
                    pass
            else:
                unique_id = file_info.get_attribute_string("standard::id")

            if unique_id:
                if unique_id in seen_ids:
                    child_model = models.DirModel(path=child_gfile.get_path(), depth=depth + 1)
                    child_model.error = "Duplicate"
                    child_items.append(child_model)
                    continue 
                seen_ids.add(unique_id)

            child_model = _recursive_scan_gio(child_gfile, depth + 1, seen_ids, 
                                             progress_callback=progress_callback, cancellable=cancellable)
            
            if child_model.error == "is_a_file":
                msg = f"[INFO] '{os.path.basename(child_gfile.get_path())}' is a file, not a directory. Correcting."
                gio_guards.safe_print(f"\n{msg}")
                if progress_callback:
                    progress_callback(msg)
                try:
                    size = file_info.get_size()
                    file_model = models.FileModel(path=child_gfile.get_path(), size=size, depth=depth + 1)
                    child_items.append(file_model)
                    total_size += size
                except Exception as size_e:
                    gio_guards.safe_print(f"\n[WARN] Could not get size for corrected file: {size_e}")
            elif child_model.error != "Duplicate":
                child_items.append(child_model)
                total_size += child_model.size
                
        elif file_type == Gio.FileType.REGULAR:
            size = file_info.get_size()
            file_model = models.FileModel(path=child_gfile.get_path(), size=size, depth=depth + 1)
            child_items.append(file_model)
            total_size += size

    if config.SORT:
        child_items.sort(key=lambda x: x.size, reverse=True)
    dir_model.contains = child_items
    dir_model.size = total_size
    
    if depth == 0:
        gio_guards.safe_print("\n[SCAN] Scan complete." + (' ' * 50))
        
    return dir_model


# =============================================================================
# GIO Scanner Public API
# =============================================================================

def scan_with_gio(scan_path: str, original_path: str, progress_callback=None, cancellable=None) -> models.DirModel | None:
    """
    Scanner using GIO. Auto-resolves FUSE paths to Native URIs.
    Main entry point for FTP/SMB/WebDAV scanning.
    
    Dispatch Logic:
      - USE_ASYNC_SCANNER=True  → Async scanner (experimental)
      - MAX_SCAN_THREADS > 1    → Deep Threading (work-queue parallel)
      - MAX_SCAN_THREADS = 1    → Single-threaded recursive
    """
    if not Gio:
        return None
    
    # ASYNC SCANNER (Experimental)
    if config.USE_ASYNC_SCANNER:
        from . import gio_async
        gio_guards.safe_print(f"[INFO] Using Async Scanner (Experimental)")
        return gio_async.scan_async(scan_path, original_path, progress_callback, cancellable)

    try:
        real_uri = gio_guards.resolve_gvfs_uri(scan_path)
        
        if real_uri != scan_path:
            gio_guards.safe_print(f"[DEBUG] Resolved FUSE path '{scan_path}' -> '{real_uri}'")
        
        gio_file = Gio.File.new_for_uri(real_uri)
        seen_ids = set()

        try:
            # DEEP THREADING (Parallel)
            if config.MAX_SCAN_THREADS > 1:
                gio_guards.safe_print(f"[INFO] Starting Deep Parallel Scan (Threads: {config.MAX_SCAN_THREADS})")
                scanner = _WorkQueueScanner(gio_file, original_path, progress_callback, cancellable)
                return scanner.run()
            
            # SINGLE THREADED (Fallback/Debug)
            else:
                gio_guards.safe_print(f"[INFO] Starting Single-Threaded Scan")
                return _recursive_scan_gio(gio_file, 0, seen_ids, original_path=original_path, 
                                          progress_callback=progress_callback, cancellable=cancellable)
        
        except GLib.Error as e:
            if e.code == Gio.IOErrorEnum.NOT_DIRECTORY or e.code == Gio.IOErrorEnum.NOT_SUPPORTED:
                gio_guards.safe_print(f"\n[WARN] Root enumeration failed (Code: {e.code}). Attempting rescue...")
                child_items = []
                total_size = 0
                rescue_items = _attempt_root_rescue(gio_file, 0, seen_ids, progress_callback, cancellable)
                
                current_path = original_path if original_path is not None else gio_file.get_path()
                dir_model = models.DirModel(path=current_path, depth=0)
                
                if rescue_items:
                    child_items.extend(rescue_items)
                    total_size += sum(item.size for item in rescue_items)
                    dir_model.contains = child_items
                    dir_model.size = total_size
                    return dir_model
                else:
                    dir_model.error = e.message
                    return dir_model
            else:
                raise
        except OSError as e:
            gio_guards.safe_print(f"[WARN] Failed to scan root via GIO: {e}")
            raise
    except GLib.Error as e:
        if e.code == Gio.IOErrorEnum.CANCELLED:
            raise e
        raise OSError(f"GIO Error: {e.message}") from e
    except Exception:
        raise
