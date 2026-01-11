# utils.py
import re

def hex2tuple(h_string):
    n = int(h_string, 16)
    return (n >> 16) / 255.0, ((n >> 8) & 0xFF) / 255.0, (n & 0xFF) / 255.0

def format_bytes(size_bytes):
    if size_bytes < 1024:
        return f"{size_bytes} B"
    elif size_bytes < 1024**2:
        return f"{size_bytes/1024:.2f} KB"
    elif size_bytes < 1024**3:
        return f"{size_bytes/1024**2:.2f} MB"
    elif size_bytes < 1024**4:
        return f"{size_bytes/1024**3:.2f} GB"
    else:
        return f"{size_bytes/1024**4:.2f} TB"
