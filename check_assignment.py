
import sys
import os
try:
    import treemap_accelerator
except ImportError:
    sys.path.append(os.getcwd())
    import treemap_accelerator

# Create a dummy object to pass to Rust (needs size, name, contains)
class MockModel:
    def __init__(self):
        self.size = 100
        self.name = "mock"
        self.contains = []

model = MockModel()

# Run layout
try:
    rects = treemap_accelerator.calculate_layout(model, 100.0, 100.0, 10.0, 1.0)
    if rects:
        r = rects[0]
        # Try to assign a new attribute
        print("Attempting assignment...")
        r.name = "assigned_in_python"
        print("Assignment SUCCESS")
    else:
        print("No rects returned")
except Exception as e:
    print(f"Assignment FAILED: {e}")
