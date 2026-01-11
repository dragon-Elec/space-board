# spacehoarder/scanner.py

import os
import sys
import stat as _stat
from . import models
from . import config

# --- LEARNING 1: Graceful Fallback Logic ---
try:
    from scandir_rs import Scandir, ReturnType
    HAVE_SCANDIR_RS = True
    print("INFO: Using fast scanner (scandir-rs).", flush=True)
except ImportError:
    HAVE_SCANDIR_RS = False
    print("NOTE: 'scandir-rs' not found. Falling back to slower standard library scanner.", flush=True)
    print("      For a significant speed-up, run: pip install scandir_rs", flush=True)

def scan_directory(path: str) -> models.DirModel | None:
    """
    Public API for scanning. Dispatches to the fastest available and most robust implementation.
    """
    if HAVE_SCANDIR_RS:
        return _scan_with_scandir_rs_optimized(path)
    else:
        # Using the excellent fallback implementation from your 'crouptd' example.
        return _scan_with_os_scandir_fallback(path)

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

def _scan_with_os_scandir_fallback(path: str) -> models.DirModel | None:
    """The fully optimized pure-Python scanner. Used as a fallback."""
    try:
        resolved_path = os.path.abspath(path)
        if not os.path.isdir(resolved_path):
            return None
        root_stat = os.stat(resolved_path, follow_symlinks=False)
        return _recursive_scan_fallback(resolved_path, 0, root_stat.st_dev, root_stat)
    except OSError as e:
        print(f"Error starting scan for '{path}': {e}", flush=True)
        return None

def _recursive_scan_fallback(current_path, depth, root_device_id, cur_stat):
    """The internal recursive logic for the optimized fallback scanner."""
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
                        child = _recursive_scan_fallback(entry.path, depth + 1, root_device_id, st)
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