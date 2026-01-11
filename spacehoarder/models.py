# models.py
import os
import stat
from . import config

# --- FileRect Class ---
class FileRect:
    def __init__(self, x, y, w, h, name, colorIndex, isContainer, model=None):
        self.x = x
        self.y = y
        self.w = w
        self.h = h
        self.name = name
        self.colorIndex = colorIndex
        self.isContainer = isContainer
        self.model = model # Store the model (FileModel or DirModel)

# --- FileModel Class ---
class FileModel:
    def __init__(self, path, size, depth): # path is the full path to the file/dir
        self.path = path
        # self.name is for display, derived from the full path
        self.name = os.path.basename(path) if path else "Unknown"
        self.size = size
        self.depth = depth

    # This method is now primarily for creating the FileRect object,
    # x,y,w,h are determined by the layout algorithm.
    def getFileRect(self, x, y, w, h, isContainer):
        # Basic validation, layout algorithm should ensure this, but defensive check.
        if w < 1 or h < 1: # Simplified check, MIN_RECT_SIZE is handled by layout
            return None
        color_idx = self.depth % len(config.COLORS) if config.COLORS and len(config.COLORS) > 0 else 0
        # FileRect stores self.name (basename) for drawing, and self.model (which has .path)
        return FileRect(x, y, w, h, self.name, color_idx, isContainer, model=self)

    # addFileRects from FileModel is no longer needed, layout handles individual files.

# --- DirModel Class ---
class DirModel(FileModel):
    # ADD THIS REPLACEMENT __init__ METHOD
    def __init__(self, path, depth=0, contains=None, size=0):
        """
        A simple data-container constructor. It does NOT scan the filesystem.
        """
        super().__init__(path=path, size=size, depth=depth)
        self.contains = contains if contains is not None else []
        self.error = None