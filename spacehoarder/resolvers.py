# spacehoarder/resolvers.py
"""
Path resolution strategies for converting FUSE/GVfs paths to native backend URIs.

Default: GMount resolution (bypasses kernel FUSE layer).
Fallback: Manual string parsing (for edge cases where GMount fails).
"""

import urllib.parse
from . import config

try:
    import gi
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gio, GLib
except (ImportError, ValueError):
    Gio = None
    GLib = None


# =============================================================================
# Strategy 1: GMount Resolution (Preferred)
# =============================================================================

def resolve_via_gmount(path: str) -> str | None:
    """
    Resolves a FUSE path to its native URI using GIO's Mount system.
    
    Returns the resolved URI string, or None if resolution fails.
    This is the preferred method as it bypasses the kernel FUSE layer entirely.
    """
    if not Gio:
        return None
    
    try:
        f = Gio.File.new_for_path(path)
        
        # Method 1: Try standard::target-uri attribute (most direct)
        try:
            info = f.query_info("standard::target-uri,standard::content-type", Gio.FileQueryInfoFlags.NONE, None)
            target_uri = info.get_attribute_string("standard::target-uri")
            if target_uri:
                return target_uri
        except Exception:
            pass
        
        # Method 2: Find the enclosing mount
        mount = f.find_enclosing_mount(None)
        if mount:
            root = mount.get_root()
            root_uri = root.get_uri()
            
            # Calculate the relative path from mount root to the requested path
            if f.equal(root):
                return root_uri
            
            # For subdirectories, we need to append the relative path
            root_path = root.get_path()
            if root_path and path.startswith(root_path):
                relative = path[len(root_path):]
                # Append to URI, ensuring proper path separator
                if not root_uri.endswith('/'):
                    root_uri += '/'
                return root_uri.rstrip('/') + relative
            
            # Fallback: just return the root URI
            return root_uri
            
    except Exception as e:
        if config.DEBUG_RESOLVERS:
            print(f"[RESOLVER] GMount failed for '{path}': {e}", flush=True)
    
    return None


# =============================================================================
# Strategy 2: Manual String Parsing (Fallback/Plugin)
# =============================================================================

def resolve_via_fuse_string_parse(path: str) -> str | None:
    """
    Fallback resolver that parses the GVfs FUSE path string manually.
    
    This works by extracting connection parameters from paths like:
    /run/user/1000/gvfs/ftp:host=192.168.1.5,user=anonymous/some/path
    
    Returns the constructed URI, or None if the path doesn't match the pattern.
    """
    if '/gvfs/ftp:host=' not in path:
        return None
    
    try:
        base_part = path.split('/gvfs/')[1]
        mount_signature = base_part.split('/')[0]
        sub_path = path[path.index(mount_signature) + len(mount_signature):]

        params = {}
        for pair in mount_signature.split(','):
            if '=' in pair:
                key, value = pair.split('=', 1)
                # Special handling for 'ftp:host'
                if key == 'ftp:host':
                    params['host'] = value
                else:
                    params[key] = value
        
        host = params.get('host')
        if not host:
            return None

        user = params.get('user')
        port = params.get('port')
        
        uri = "ftp://"
        if user:
            uri += f"{urllib.parse.quote(user, safe='')}@"
        uri += urllib.parse.quote(host, safe='')
        if port:
            uri += f":{port}"
        
        # Append sub_path or a trailing slash for the root.
        if sub_path:
            uri += sub_path
        else:
            uri += "/"
            
        return uri
    except Exception as e:
        if config.DEBUG_RESOLVERS:
            print(f"[RESOLVER] FUSE string parse failed for '{path}': {e}", flush=True)
        return None


# =============================================================================
# Public API
# =============================================================================

def resolve_path(path: str) -> str:
    """
    Resolves a FUSE/GVfs path to its native backend URI.
    
    Tries GMount first (preferred), then falls back to string parsing if enabled.
    Returns the original path unchanged if no resolution is possible.
    """
    # Strategy 1: GMount (always try if available)
    resolved = resolve_via_gmount(path)
    if resolved:
        if config.DEBUG_RESOLVERS:
            print(f"[RESOLVER] GMount: '{path}' -> '{resolved}'", flush=True)
        return resolved
    
    # Strategy 2: FUSE string parsing (fallback, can be disabled)
    if config.ENABLE_FUSE_FALLBACK:
        resolved = resolve_via_fuse_string_parse(path)
        if resolved:
            if config.DEBUG_RESOLVERS:
                print(f"[RESOLVER] FUSE Parse: '{path}' -> '{resolved}'", flush=True)
            return resolved
    
    # No resolution possible, return original
    return path
