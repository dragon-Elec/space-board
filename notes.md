# Optimization Tunables

The `treemap_widget.py` rendering loop has been highly optimized. 
Use these constants to trade off **Performance vs Visual Quality**.

## 1. Size Culling (Performance King)
**Line:** `CULL_SIZE = 2.0`
*   **What it does:** Skips drawing any box smaller than this pixel size.
*   **Effect:** Reducing this to `1.0` makes the graph "denser" but slower on big directories. Increasing to `3.0` makes it extremely fast but you lose small details (white gaps appear).
*   **Recommendation:** `2.0` is the sweet spot for 1080p. Use `1.0` for 4K.

## 2. Text Threshold (Readability)
**Line:** `TEXT_THRESHOLD = FONT_SIZE + 2 * PAD + 10`
*   **What it does:** Determines the minimum box size required to *attempt* drawing text.
*   **Effect:** Making this smaller tries to label tiny boxes (looks cluttered, hurts FPS). Making it larger cleans up the view and boosts FPS.

## 3. Text Estimator (Visual Polish)
**Line:** `est_max_chars = int(avail_w / (FONT_SIZE * 0.5))`
*   **Multiplier (`0.5`):** The "optimism" of the character width guess. 
    *   `0.6`: Conservative. Trims text early. Faster.
    *   `0.4`: Aggressive. Lets long text through. Slower (more hardware clipping needed).
*   **Buffer (`1.2`):** The `est_max_chars * 1.2` line allows strings that are *slightly* too long to pass through, relying on hardware clipping for natural cut-off.

## 4. Draw Loop (Loop Invariants)
**Warning:** The color math is explicitly moved **outside** the `for f_rect` loop.
If you change how colors work (e.g. make them depend on file size), you must be careful not to unnecessarily put heavy math back inside the loop.
