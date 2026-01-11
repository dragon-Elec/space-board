
import sys
import os

# Add cwd to path so we can import spacehoarder
sys.path.insert(0, os.getcwd())

try:
    from spacehoarder import treemap_accelerator
    print("Accelerator imported successfully")
    print(f"Module: {treemap_accelerator}")
    print(f"Functions: {dir(treemap_accelerator)}")
    
    if hasattr(treemap_accelerator, 'draw_layout'):
        print("draw_layout function found!")
    else:
        print("ERROR: draw_layout missing!")
        sys.exit(1)
        
except ImportError as e:
    print(f"Import failed: {e}")
    sys.exit(1)
except Exception as e:
    print(f"Error: {e}")
    sys.exit(1)
