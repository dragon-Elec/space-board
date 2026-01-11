# spacehoarder/scanner.py

import os
import sys
from . import models
from . import config

try:
    from scandir_rs import Scandir, ReturnType
except ImportError:
    print("CRITICAL: 'scandir_rs' library not found.", file=sys.stderr)
    print("Please install it using: pip install scandir_rs", file=sys.stderr)
    sys.exit(1)

def _calculate_dir_sizes_and_sort(directory: models.DirModel) -> int:
    """
    Recursively calculates the size of a directory model by summing the sizes
    of its children. This is a post-order traversal. It also sorts the contents.

    Args:
        directory: The DirModel object to process.

    Returns:
        The calculated total size of the directory.
    """
    # Sum the size of all children, recursively calling for subdirectories
    total_size = sum(
        _calculate_dir_sizes_and_sort(item) if isinstance(item, models.DirModel) else item.size
        for item in directory.contains
    )
    directory.size = total_size

    # Sort the contents of the directory by size (descending) after sizes are finalized
    if config.SORT and directory.contains:
        directory.contains.sort(key=lambda x: x.size, reverse=True)

    return total_size

def scan_directory(root_path: str) -> models.DirModel | None:
    """
    Scans a directory using the high-performance scandir_rs library and builds
    a hierarchical tree of DirModel and FileModel objects.

    This version is heavily optimized to minimize Python overhead by:
    1. Using a directory cache keyed by relative paths to avoid expensive path joining for lookups.
    2. Using fast string `rfind()` instead of `os.path.dirname()` to find the parent path.
    """
    if not os.path.isdir(root_path):
        return None

    root_path = os.path.normpath(root_path)
    
    # --- Pass 1: Build the Tree Structure (Optimized) ---
    root_model = models.DirModel(path=root_path, depth=0)
    
    # OPTIMIZATION: Cache is keyed by the *relative path* from the root.
    # The root's relative path is an empty string. This avoids costly os.path.join for lookups.
    dir_cache = {"": root_model}

    try:
        scanner = Scandir(root_path, return_type=ReturnType.Base)
        results, errors = scanner.collect()

        if errors:
            # Non-fatal errors are printed but don't stop the process.
            for path, err in errors:
                print(f"Scan Warning: {path} -> {err}", file=sys.stderr)

        for entry in results:
            rel_path = entry.path
            
            # OPTIMIZATION: Use fast string slicing with rfind to get the parent's relative path.
            # This is significantly faster than os.path.dirname().
            last_sep_idx = rel_path.rfind(os.sep)
            if last_sep_idx == -1:
                parent_rel_path = "" # Child of the root directory
            else:
                parent_rel_path = rel_path[:last_sep_idx]

            parent_model = dir_cache.get(parent_rel_path)
            if not parent_model:
                # This can happen if a parent directory was unreadable.
                # We skip this entry as we cannot place it in the tree.
                continue

            # OPTIMIZATION: Calculate depth from the relative path, which is faster.
            depth = rel_path.count(os.sep) + 1
            full_path = os.path.join(root_path, rel_path)

            if entry.is_dir:
                dir_model = models.DirModel(path=full_path, depth=depth)
                parent_model.contains.append(dir_model)
                dir_cache[rel_path] = dir_model # Add new dir to cache using its relative path
            
            elif entry.is_file:
                file_model = models.FileModel(path=full_path, size=entry.st_size, depth=depth)
                parent_model.contains.append(file_model)

    except Exception as e:
        print(f"FATAL SCANNER ERROR for path '{root_path}': {e}", file=sys.stderr)
        root_model.size = 0
        return root_model

    # --- Pass 2: Calculate Directory Sizes and Sort ---
    _calculate_dir_sizes_and_sort(root_model)

    return root_model