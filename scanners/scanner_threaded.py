import os
import stat as _stat
import concurrent.futures
from . import models
from . import config

class ThreadedScanner:
    def __init__(self, root_path, progress_callback=None):
        self.root_path = os.path.abspath(root_path)
        self.progress_callback = progress_callback
        self.root_device_id = None
        self.futures = []
        
    def scan(self):
        if not os.path.exists(self.root_path):
            return None
            
        try:
            root_stat = os.stat(self.root_path, follow_symlinks=False)
            self.root_device_id = root_stat.st_dev
        except OSError as e:
            print(f"Error resolving path '{self.root_path}': {e}", flush=True)
            return None

        # Create root model
        root_model = models.DirModel(path=self.root_path, depth=0)
        
        # We use a ThreadPoolExecutor to parallelize directory reading.
        # This is extremely effective for high-latency network mounts.
        thread_count = getattr(config, 'THREAD_COUNT', 32)
        print(f"INFO: Starting Multithreaded Scan with {thread_count} threads...", flush=True)
        
        with concurrent.futures.ThreadPoolExecutor(max_workers=thread_count) as executor:
            # We process the root directory first to kick things off
            future = executor.submit(self._process_directory, self.root_path, 0, root_model, executor)
            # Wait for the root task (which recursively submits others)
            # Note: We can't just wait for 'future' because it submits children.
            # We need a robust way to wait for ALL tasks.
            # A simple recursive approach inside workers works best if we pass the executor down.
            future.result()
            
        _calculate_dir_sizes_and_sort(root_model)
        return root_model

    def _process_directory(self, current_path, depth, dir_model, executor):
        """
        Worker function running in a thread.
        Scans 'current_path' and populates 'dir_model'.
        Submits new tasks to 'executor' for any subdirectories found.
        """
        if self.progress_callback:
            try:
                self.progress_callback(current_path)
            except Exception:
                pass # Swallow callback errors to protect the scan

        total_size = 0
        child_items = []
        sub_futures = []

        try:
            with os.scandir(current_path) as it:
                for entry in it:
                    try:
                        if entry.is_symlink():
                            continue # Ignore symlinks strictly
                            
                        st = entry.stat(follow_symlinks=False)
                        
                        # Mount point detection
                        if st.st_dev != self.root_device_id:
                            mount_model = models.DirModel(path=entry.path, depth=depth+1, size=0)
                            mount_model.name += " (mount point)"
                            child_items.append(mount_model)
                            continue

                        if _stat.S_ISDIR(st.st_mode):
                            # Create the model for the child dir
                            child_dir_model = models.DirModel(path=entry.path, depth=depth+1)
                            child_items.append(child_dir_model)
                            
                            # SUBMIT ASYNC TASK for this subdirectory
                            # verify config.MAX_LAYOUT_DEPTH if needed, but for scanning we usually go deep?
                            # Let's just recurse.
                            future = executor.submit(self._process_directory, entry.path, depth+1, child_dir_model, executor)
                            sub_futures.append(future)
                            
                        elif _stat.S_ISREG(st.st_mode):
                            file_model = models.FileModel(path=entry.path, size=st.st_size, depth=depth+1)
                            child_items.append(file_model)
                            total_size += st.st_size
                            
                    except (OSError, PermissionError):
                        error_model = models.FileModel(path=entry.path, size=0, depth=depth+1)
                        error_model.name = f"{entry.name} (Inaccessible)"
                        child_items.append(error_model)
                        continue
                        
        except (OSError, PermissionError) as e:
            dir_model.error = str(e)

        # Wait for all sub-tasks spawned by this directory to complete
        # This turns the recursion into a "parallel depth-first" traversal where a thread waits for its children.
        # NOTE: This is slightly inefficient as it blocks a thread while children run, 
        # but with 32 threads it's usually fine and much simpler than a global queue.
        # For a truly non-blocking queue, we'd need a more complex manager.
        for future in sub_futures:
            # We add child directory sizes to our total
            # The child task updates the child_model in-place, but doesn't return size.
            # We need to re-sum or have the future return size.
            # Let's make _process_directory return the total size of that subtree (excluding what's already in model)
            # Actually, _calculate_dir_sizes_and_sort handles the final summing universally. 
            # So we don't need to sum here! We just populate the tree.
            future.result()

        dir_model.contains = child_items
        # Size will be calculated in the final pass
        return

def _calculate_dir_sizes_and_sort(directory):
    # Re-using the logic from scanner.py, duplicated here to be self-contained or imported.
    # To keep this file independent, I'll paste a simple version.
    total_size = sum(
        _calculate_dir_sizes_and_sort(item) if isinstance(item, models.DirModel) else item.size
        for item in directory.contains
    )
    directory.size = total_size
    if config.SORT and directory.contains:
        directory.contains.sort(key=lambda x: x.size, reverse=True)
    return total_size

def scan_network_optimized(path, progress_callback=None):
    scanner = ThreadedScanner(path, progress_callback)
    return scanner.scan()
