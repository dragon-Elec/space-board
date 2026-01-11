# spacehoarder/scanner.py

import os
import sys
import subprocess # Added for crash detection
import stat as _stat
from . import models
from . import config

# --- LEARNING 1: Graceful Fallback Logic ---
# --- LEARNING 1: Graceful Fallback Logic ---
# Note: We now defer import to run-time based on config to avoid 'Illegal Instruction'
# crashes on older CPUs (AVX2 requirement of some scandir_rs builds).
HAVE_SCANDIR_RS = False # Initial state, checked lazily
CHECKED_SCANDIR_IMPORT = False

# --- CACHING STORAGE ---
# Dictionary to store cached DirModels. Key = Absolute Path of the root of the scan.
# We will use this to avoid rescanning when navigating DOWN or UP within a known tree.
_CACHED_ROOTS = {} 


Scandir = None
ReturnType = None

def _check_scandir_rs_compatibility():
    """
    Probes scandir_rs in a separate process to detect SIGILL (Illegal Instruction) 
    or other fatal import errors.
    Returns True if compatible, False otherwise.
    """
    print("INFO: Probing scandir_rs compatibility...", flush=True)
    try:
        # Run a tiny script that just imports the module.
        # If it crashes (SIGILL), the return code will be non-zero (often -4 on Linux).
        ret_code = subprocess.call(
            [sys.executable, "-c", "import scandir_rs"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL
        )
        if ret_code == 0:
            return True
        else:
            print(f"WARNING: scandir_rs probe failed with exit code {ret_code} (likely Illegal Instruction/crash).", flush=True)
            return False
    except Exception as e:
        print(f"WARNING: scandir_rs probe failed with error: {e}", flush=True)
        return False

# GIO imports
try:
    import gi
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gio, GLib
except (ImportError, ValueError):
    Gio = None
    GLib = None

from . import gio_scanner

def _find_in_cache(path: str) -> models.DirModel | None:
    """
    Attempts to find the requested path within our existing cached trees.
    Returns the DirModel for the specific sub-path if found, else None.
    """
    abs_path = os.path.abspath(path)
    
    # 1. Exact match (Root of a previous scan)
    if abs_path in _CACHED_ROOTS:
        print(f"[CACHE] Hit (Root): {abs_path}", flush=True)
        return _CACHED_ROOTS[abs_path]

    # 2. Sub-path match (Inside a previous scan)
    # Check if 'abs_path' is a child of any cached root
    best_match_root = None
    best_match_len = 0

    for root_path, root_model in _CACHED_ROOTS.items():
        # Check if abs_path starts with root_path
        # Append sep to ensure we don't match partial folder names (e.g. /foo vs /foobar)
        root_path_with_sep = os.path.join(root_path, "")
        if abs_path == root_path or abs_path.startswith(root_path_with_sep):
            # Verify we found a deeper/better root if multiple exist (unlikely but good practice)
            if len(root_path) > best_match_len:
                best_match_root = root_model
                best_match_len = len(root_path)

    if best_match_root:
        # Traverse the tree to find the sub-node
        # This is fast because it's in-memory
        wanted_rel = os.path.relpath(abs_path, best_match_root.path)
        if wanted_rel == ".":
             return best_match_root

        parts = wanted_rel.split(os.sep)
        current_node = best_match_root
        
        for part in parts:
            found_child = None
            if current_node.contains:
                for child in current_node.contains:
                    if child.name == part: # models.FileModel/DirModel have correct name (basename)
                         found_child = child
                         break
            
            if found_child and isinstance(found_child, models.DirModel):
                current_node = found_child
            else:
                # Path divergence or it's a file, or not found
                return None
        
        print(f"[CACHE] Hit (Sub-node): {abs_path} (found inside {best_match_root.path})", flush=True)
        return current_node
        
    return None

def scan_directory(path: str, progress_callback=None, cancellable=None, force_refresh=False) -> models.DirModel | None:
    """
    Public API for scanning. Dispatches to the fastest available and most robust implementation.
    progress_callback: Optional callable(str) -> None, called with the current path being scanned.
    force_refresh: If True, ignores cache and performs a fresh network/disk scan.
    """
    print(f"[DEBUG] scan_directory received: '{path}' (Refresh={force_refresh})")

    # --- CACHE CHECK ---
    if not force_refresh:
        cached_model = _find_in_cache(path)
        if cached_model:
            return cached_model

    print(f"[DEBUG] Cache Miss or Forced. Starting Scan...", flush=True)

    result_model = None
    is_native = True
    
    if Gio and GLib:
        try:
            is_native = Gio.File.new_for_path(path).is_native()
            print(f"[DEBUG] GIO is_native check: {is_native}")
        except GLib.Error as e:
            print(f"[DEBUG] GIO is_native check failed: {e.message}")
            is_native = True


        if not is_native:
            print("INFO: Non-native path detected. Using GIO scanner.")
            result_model = gio_scanner.scan_with_gio(path, original_path=path, 
                                             progress_callback=progress_callback, 
                                             cancellable=cancellable)
    
    # Check if result was found via GIO
    if not result_model:
        global HAVE_SCANDIR_RS, CHECKED_SCANDIR_IMPORT, Scandir, ReturnType


    if not result_model:
        # Lazy load check
        if config.USE_SCANDIR_RS and not CHECKED_SCANDIR_IMPORT:
            # Perform safety check first
            if _check_scandir_rs_compatibility():
                try:
                    from scandir_rs import Scandir, ReturnType
                    HAVE_SCANDIR_RS = True
                    print("INFO: scandir_rs loaded successfully.", flush=True)
                except ImportError:
                    HAVE_SCANDIR_RS = False
                    config.USE_SCANDIR_RS = False # Disable it to prevent future attempts
                    print("NOTE: 'scandir-rs' not found. Falling back to os.scandir.", flush=True)
                except Exception as e:
                    # Catch other potential loading errors
                    HAVE_SCANDIR_RS = False
                    config.USE_SCANDIR_RS = False
                    print(f"WARNING: Failed to load scandir_rs ({e}). Falling back.", flush=True)
            else:
                HAVE_SCANDIR_RS = False
                config.USE_SCANDIR_RS = False
                print("INFO: Automatically fell back to os.scandir due to compatibility issues.", flush=True)
                
            CHECKED_SCANDIR_IMPORT = True

        # Priority 0: Turbo/Multithreaded Scanner (Manual Override)


        if HAVE_SCANDIR_RS and config.USE_SCANDIR_RS:
            # Note: scandir_rs (version < X) might not support iteration/callbacks efficiently 
            # in the same way. For now, we only support detailed progress in fallback.
            # But we can at least signal the start.
            if progress_callback:
                progress_callback(path)
            print("INFO: Scanner engine: Recommended (scandir_rs)", flush=True)
            result_model = _scan_with_scandir_rs_optimized(path)
        else:
            # Using the excellent fallback implementation from your 'crouptd' example.
            print("INFO: Scanner engine: Legacy (os.scandir)", flush=True)
            result_model = _scan_with_os_scandir_fallback(path, progress_callback)
            
    # --- CACHE UPDATE ---
    if result_model:
        abs_path = os.path.abspath(path)
        # Update cache logic:
        # If we scanned a path that is a PARENT of something already cached, we should replace the child with this new parent
        # to ensure we don't have fragmented trees.
        # But efficiently, we just store this new scan.
        # If we scanned a CHILD of a known parent, we might want to attach it?
        # For simple robustness: Just store it. If a parent is scanned later, it overwrites/shadows since we check exact matches first?
        # Actually my _find_in_cache prefers deepest match? No, it prefers longest root?
        # Let's simple check:
        _CACHED_ROOTS[abs_path] = result_model
        
        # Cleanup: Remove any entries that are now contained within this new 'abs_path' (consolidate)
        # This keeps the cache clean and prevents "stale" sub-roots if we just rescanned usage whole parent.
        keys_to_remove = []
        path_with_sep = os.path.join(abs_path, "")
        for existing_key in _CACHED_ROOTS:
            if existing_key == abs_path: continue
            if existing_key.startswith(path_with_sep):
                keys_to_remove.append(existing_key)
        
        for k in keys_to_remove:
            del _CACHED_ROOTS[k]
            
    return result_model


def _calculate_dir_sizes_and_sort(directory: models.DirModel) -> int:
    """
    Shared helper: Recursively calculates directory sizes and sorts contents.
    """
    total_size = sum(
        _calculate_dir_sizes_and_sort(item) if isinstance(item, models.DirModel) else item.size
        for item in directory.contains
    )
    directory.size = total_size
    if config.SORT and directory.contains:
        directory.contains.sort(key=lambda x: x.size, reverse=True)
    return total_size

# --- High-Performance Scanner (Luxion Core + crouptd Features) ---

def _scan_with_scandir_rs_optimized(root_path: str) -> models.DirModel | None:
    """
    Optimized scanner using scandir_rs.Scandir combined with mount point
    detection and graceful error handling.
    """
    try:
        # Use abspath for robustness with relative paths like '.'
        resolved_path = os.path.abspath(root_path)
        if not os.path.isdir(resolved_path):
            return None
        # --- LEARNING 2: Mount Point Detection (Setup) ---
        root_stat = os.stat(resolved_path, follow_symlinks=False)
        root_device_id = root_stat.st_dev
    except OSError as e:
        print(f"Error resolving path '{root_path}': {e}", flush=True)
        return None

    root_model = models.DirModel(path=resolved_path, depth=0)
    dir_cache = {"": root_model}

    try:
        # Use ReturnType.Ext to get st_dev for mount point detection
        scanner = Scandir(resolved_path, return_type=ReturnType.Ext)
        results, errors = scanner.collect()

        for entry in results:
            rel_path = entry.path
            last_sep_idx = rel_path.rfind(os.sep)
            parent_rel_path = "" if last_sep_idx == -1 else rel_path[:last_sep_idx]
            parent_model = dir_cache.get(parent_rel_path)
            if not parent_model: continue

            full_path = os.path.join(resolved_path, rel_path)
            depth = rel_path.count(os.sep) + 1

            if entry.is_dir:
                # --- LEARNING 2: Mount Point Detection (Check) ---
                if entry.st_dev != root_device_id:
                    mount_model = models.DirModel(path=full_path, depth=depth, size=0)
                    mount_model.name += " (mount point)"
                    parent_model.contains.append(mount_model)
                    continue # Do not scan inside the mount point

                dir_model = models.DirModel(path=full_path, depth=depth)
                parent_model.contains.append(dir_model)
                dir_cache[rel_path] = dir_model
            elif entry.is_file:
                file_model = models.FileModel(path=full_path, size=entry.st_size, depth=depth)
                parent_model.contains.append(file_model)

        # --- LEARNING 3: In-UI Error Reporting ---
        for err_path, err_msg in errors:
            rel_path = os.path.relpath(err_path, resolved_path)
            parent_rel_path = os.path.dirname(rel_path)
            parent_model = dir_cache.get(parent_rel_path)
            if parent_model:
                depth = rel_path.count(os.sep) + 1
                error_model = models.FileModel(path=err_path, size=0, depth=depth)
                error_model.name = f"{os.path.basename(err_path)} (Inaccessible)"
                parent_model.contains.append(error_model)

    except Exception as e:
        print(f"FATAL SCANNER ERROR for path '{resolved_path}': {e}", flush=True)
        root_model.size = 0
        return root_model

    _calculate_dir_sizes_and_sort(root_model)
    return root_model

# --- Fallback Scanner (From 'crouptd' example) ---

def _scan_with_os_scandir_fallback(path: str, progress_callback=None) -> models.DirModel | None:
    """The fully optimized pure-Python scanner. Used as a fallback."""
    try:
        resolved_path = os.path.abspath(path)
        if not os.path.isdir(resolved_path):
            return None
        root_stat = os.stat(resolved_path, follow_symlinks=False)
        return _recursive_scan_fallback(resolved_path, 0, root_stat.st_dev, root_stat, progress_callback)
    except OSError as e:
        print(f"Error starting scan for '{path}': {e}", flush=True)
        return None

def _recursive_scan_fallback(current_path, depth, root_device_id, cur_stat, progress_callback=None):
    """The internal recursive logic for the optimized fallback scanner."""
    
    if progress_callback:
        progress_callback(current_path)

    # --- LEARNING 2 (Fallback): Mount Point Detection ---
    if cur_stat.st_dev != root_device_id:
        mount_model = models.DirModel(path=current_path, depth=depth, size=0)
        mount_model.name += " (mount point)"
        return mount_model

    dir_model = models.DirModel(path=current_path, depth=depth)
    total_size = 0
    child_items = []
    try:
        with os.scandir(current_path) as it:
            for entry in it:
                try:
                    if entry.is_symlink(): continue
                    st = entry.stat(follow_symlinks=False)
                    if _stat.S_ISDIR(st.st_mode):
                        child = _recursive_scan_fallback(entry.path, depth + 1, root_device_id, st, progress_callback)
                        if child:
                            child_items.append(child)
                            total_size += child.size
                    elif _stat.S_ISREG(st.st_mode):
                        file_model = models.FileModel(path=entry.path, size=st.st_size, depth=depth + 1)
                        child_items.append(file_model)
                        total_size += st.st_size
                except (OSError, PermissionError):
                    # --- LEARNING 3 (Fallback): In-UI Error Reporting ---
                    error_model = models.FileModel(path=entry.path, size=0, depth=depth + 1)
                    error_model.name = f"{entry.name} (Inaccessible)"
                    child_items.append(error_model)
                    continue
    except (OSError, PermissionError) as e:
        dir_model.error = str(e)

    if config.SORT:
        child_items.sort(key=lambda x: x.size, reverse=True)
    dir_model.contains = child_items
    dir_model.size = total_size
    return dir_model