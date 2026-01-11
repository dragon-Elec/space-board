# scanners/gio_async.py
"""
Async GIO Scanner Prototype (Fixed Version)

This is a standalone experimental scanner using Python asyncio with GIO async APIs.
It is designed to be merged into gio_scanner.py later, bringing its async benefits
(explicit batching, non-blocking waits) to the main scanner.

FIXES APPLIED:
1. Cancellable support - Can be cancelled via Gio.Cancellable
2. Clean event loop - Clear TODO for gbulb integration
3. Semaphore scope - Covers entire _scan_recursive, not just enumerate
4. FD leak prevention - try/finally for enumerator.close()
5. Deduplication - Uses seen_ids to prevent infinite loops
6. Error logging - Prints errors to stderr instead of silent return
"""

import os
import sys
import time
import asyncio
import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gio, GLib

# --- CONFIGURATION ---
CONCURRENCY_LIMIT = 16  # Max parallel directory scans
BATCH_SIZE = 100        # Files to fetch per next_files_async call
LAZY_FETCH = True       # Skip fetching standard::id upfront (fetch on demand)
# ---------------------


class AsyncGioScanner:
    def __init__(self, root_uri: str, concurrency: int = CONCURRENCY_LIMIT, 
                 cancellable: Gio.Cancellable = None):
        """
        Initialize the async scanner.
        
        Args:
            root_uri: Any GIO-compatible URI (ftp://, dav://, smb://, file://)
            concurrency: Max parallel directory scans
            cancellable: Optional Gio.Cancellable to abort the scan
        """
        self.root_uri = root_uri
        self.concurrency = concurrency
        self.sem = asyncio.Semaphore(concurrency)
        
        # FIX 1: Cancellable support
        self.cancellable = cancellable or Gio.Cancellable.new()
        
        # Stats
        self.total_size = 0
        self.file_count = 0
        self.dir_count = 0
        self.start_time = 0
        
        # FIX 5: Deduplication - Actually use this!
        self.seen_ids = set()
        
        # FIX 6: Error accumulation
        self.errors = []

    async def scan(self):
        """Main entry point. Scans the root URI and prints a summary."""
        print(f"[ASYNC] Starting scan: {self.root_uri}", file=sys.stderr)
        print(f"[ASYNC] Concurrency: {self.concurrency}", file=sys.stderr)
        
        root_file = Gio.File.new_for_uri(self.root_uri)
        
        # Try to resolve GMount (synchronous, simple for prototype)
        try:
            mount = root_file.find_enclosing_mount(None)
            if mount:
                root_file = mount.get_root()
                print(f"[ASYNC] Resolved to GMount: {root_file.get_uri()}", file=sys.stderr)
        except Exception as e:
            print(f"[ASYNC] GMount resolution skipped: {e}", file=sys.stderr)
        
        self.start_time = time.time()
        
        try:
            await self._scan_recursive(root_file, 0)
        except asyncio.CancelledError:
            print("\n[ASYNC] Scan was cancelled.", file=sys.stderr)
        
        duration = time.time() - self.start_time
        
        # Summary
        print(f"\n{'='*50}", file=sys.stderr)
        print(f"ASYNC SCAN COMPLETE", file=sys.stderr)
        print(f"{'='*50}", file=sys.stderr)
        print(f"Time:   {duration:.2f} seconds", file=sys.stderr)
        print(f"Size:   {self.total_size / (1024*1024):.2f} MB", file=sys.stderr)
        print(f"Files:  {self.file_count}", file=sys.stderr)
        print(f"Dirs:   {self.dir_count}", file=sys.stderr)
        print(f"Errors: {len(self.errors)}", file=sys.stderr)
        
        if self.errors:
            print(f"\nError Details:", file=sys.stderr)
            for err in self.errors[:10]:  # Limit output
                print(f"  - {err}", file=sys.stderr)
            if len(self.errors) > 10:
                print(f"  ... and {len(self.errors) - 10} more", file=sys.stderr)
        print(f"{'='*50}\n", file=sys.stderr)

    async def _scan_recursive(self, gio_file, depth: int):
        """Recursively scan a directory."""
        
        # Check cancellation
        if self.cancellable.is_cancelled():
            raise asyncio.CancelledError()
        
        # FIX 3: Semaphore covers ENTIRE method, not just enumerate
        async with self.sem:
            path = gio_file.get_path() or gio_file.get_uri()
            
            if depth < 3:
                print(f"[ASYNC] {os.path.basename(path):<50}", end='\r', file=sys.stderr)
            
            # FIX 5: Deduplication check
            try:
                id_info = await self._query_info_async(gio_file, "standard::id")
                unique_id = id_info.get_attribute_string("standard::id") if id_info else None
                if unique_id:
                    if unique_id in self.seen_ids:
                        # Already scanned this directory (symlink loop)
                        return
                    self.seen_ids.add(unique_id)
            except Exception:
                pass  # ID fetch is optional, continue without it
            
            # Enumerate children
            enumerator = None
            try:
                enumerator = await self._enumerate_children_async(gio_file)
            except Exception as e:
                # FIX 6: Log errors instead of silent return
                self.errors.append(f"{path}: enumerate failed - {e}")
                return
            
            # FIX 4: try/finally to ensure enumerator is closed
            tasks = []
            try:
                while True:
                    # Check cancellation before each batch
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
                        
                        if file_type == Gio.FileType.DIRECTORY:
                            self.dir_count += 1
                            task = asyncio.create_task(
                                self._scan_recursive(child_file, depth + 1)
                            )
                            tasks.append(task)
                        elif file_type == Gio.FileType.REGULAR:
                            self.file_count += 1
                            self.total_size += file_info.get_size()
                
                # Wait for all child tasks
                if tasks:
                    await asyncio.gather(*tasks, return_exceptions=True)
                    
            finally:
                # FIX 4: Always close enumerator
                try:
                    if enumerator:
                        enumerator.close(None)
                except Exception:
                    pass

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
            self.cancellable,  # FIX 1: Pass cancellable
            callback,
            None
        )
        return future

    def _enumerate_children_async(self, gio_file):
        """Async wrapper for enumerate_children."""
        loop = asyncio.get_running_loop()
        future = loop.create_future()
        
        attributes = "standard::name,standard::type,standard::size"
        if not LAZY_FETCH:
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
            self.cancellable,  # FIX 1: Pass cancellable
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
            self.cancellable,  # FIX 1: Pass cancellable
            callback,
            None
        )
        return future


# =============================================================================
# Main Entry Point (Standalone CLI)
# =============================================================================

async def main():
    if len(sys.argv) < 2:
        print("Usage: python3 gio_async.py <URI>", file=sys.stderr)
        print("Examples:", file=sys.stderr)
        print("  python3 gio_async.py ftp://192.168.1.5:2121/", file=sys.stderr)
        print("  python3 gio_async.py dav://192.168.1.5:8080/", file=sys.stderr)
        print("  python3 gio_async.py file:///home/user/Documents", file=sys.stderr)
        return
    
    uri = sys.argv[1]
    cancellable = Gio.Cancellable.new()
    scanner = AsyncGioScanner(uri, cancellable=cancellable)
    await scanner.scan()


if __name__ == "__main__":
    # FIX 2: Cleaner event loop with clear TODO
    #
    # TODO: For GTK integration, replace this with gbulb:
    #   import gbulb
    #   gbulb.install()
    #   asyncio.get_event_loop().run_until_complete(main())
    #
    # The current implementation uses a hybrid loop that manually pumps
    # GLib's MainContext. This works for standalone CLI but will conflict
    # with GTK's main loop in the real application.
    
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    
    scan_task = loop.create_task(main())
    
    try:
        # Hybrid Event Loop: Pump GLib context alongside asyncio
        while not scan_task.done():
            # Pump GLib events (required for GIO callbacks to fire)
            ctx = GLib.MainContext.default()
            while ctx.pending():
                ctx.iteration(False)
            
            # Advance asyncio (small sleep to yield)
            loop.run_until_complete(asyncio.sleep(0.005))  # 5ms tick
            
    except KeyboardInterrupt:
        print("\n[ASYNC] Interrupted by user.", file=sys.stderr)
    finally:
        loop.close()
