use pyo3::prelude::*;
use cairo::{Context, FontSlant, FontWeight};

/// Represents the simplified data we need from Python to do the math
struct LayoutNode {
    size: f64,
    _name: String,
    contains: Vec<LayoutNode>, // Recursive children
    original_py_obj: PyObject, // Keep a reference to the original Python object
}

impl LayoutNode {
    // Extract data from Python object dynamically
    fn from_py(item: &PyAny) -> PyResult<Self> {
        let size: f64 = item.getattr("size")?.extract()?;
        let name: String = item.getattr("name")?.extract()?;
        let contains_attr = item.getattr("contains");
        
        let mut children = Vec::new();
        if let Ok(c_list) = contains_attr {
            if let Ok(iter) = c_list.iter() {
                for child in iter {
                    children.push(LayoutNode::from_py(child?)?);
                }
            }
        }
        
        // Sort children by size (ascending) ONCE during creation.
        children.sort_by(|a, b| a.size.partial_cmp(&b.size).unwrap_or(std::cmp::Ordering::Equal));

        Ok(LayoutNode {
            size,
            _name: name,
            contains: children,
            original_py_obj: item.into(),
        })
    }
}

/// A cached model that holds the converted Rust tree.
#[pyclass]
struct RustLayoutModel {
    root: LayoutNode,
}

#[pymethods]
impl RustLayoutModel {
    #[new]
    fn new(root_model: &PyAny) -> PyResult<Self> {
        let root = LayoutNode::from_py(root_model)?;
        Ok(RustLayoutModel { root })
    }
}

// The Python object wrapper for results
#[pyclass]
struct CalculatedRect {
    #[pyo3(get)]
    x: f64,
    #[pyo3(get)]
    y: f64,
    #[pyo3(get)]
    w: f64,
    #[pyo3(get)]
    h: f64,
    #[pyo3(get)]
    name: String,
    #[pyo3(get)]
    color_index: usize,
    #[pyo3(get)]
    model: PyObject, 
}

#[pymethods]
impl CalculatedRect {
    #[new]
    fn new(x: f64, y: f64, w: f64, h: f64, name: String, color_index: usize, model: PyObject) -> Self {
        CalculatedRect { x, y, w, h, name, color_index, model }
    }
}

// Pure Rust struct for internal drawing (No Python overhead)
#[derive(Clone, Copy)]
struct PureRect<'a> {
    x: f64, y: f64, w: f64, h: f64,
    name: &'a str,
    color_index: usize,
    model: &'a PyObject,
}

// --- The Algorithms ---

trait LayoutProcessor<'a> {
    fn process(&mut self, rect: PureRect<'a>);
}

// Implementation for collecting Python objects
struct PythonCollector<'a> {
    results: &'a mut Vec<CalculatedRect>,
    py: Python<'a>,
}

impl<'a> LayoutProcessor<'a> for PythonCollector<'a> {
    fn process(&mut self, rect: PureRect<'a>) {
        self.results.push(CalculatedRect { 
            x: rect.x, y: rect.y, w: rect.w, h: rect.h, 
            name: rect.name.to_string(), 
            color_index: rect.color_index,
            model: rect.model.clone_ref(self.py) 
        });
    }
}

// Implementation for Batch Drawing
struct BatchDrawer<'a> {
    // We categorize rects into buckets based on their color_index
    // Just using a flat vector of vectors.
    // Assuming num_colors is small (< 20).
    buckets: Vec<Vec<PureRect<'a>>>,
}

impl<'a> LayoutProcessor<'a> for BatchDrawer<'a> {
    fn process(&mut self, r: PureRect<'a>) {
        // Culling (geometry)
        if r.w < 2.0 || r.h < 2.0 { return; }
        
        let idx = r.color_index;
        // Dynamically grow buckets if needed (though we aim to pre-size)
        while self.buckets.len() <= idx {
             self.buckets.push(Vec::new());
        }
        self.buckets[idx].push(r);
    }
}

// Core Recursive Logic
// Note: We need to bind the processor lifetime to the items lifetime
fn compute_recursive<'a, P: LayoutProcessor<'a>>(items: &'a [LayoutNode], bound: (f64, f64, f64, f64), depth: usize, processor: &mut P, min_size: f64, pad: f64, num_colors: usize) {
    let (cx, cy, cw, ch) = bound;
    if depth > 20 || cw < min_size || ch < min_size || items.is_empty() { return; }

    if items.len() == 1 {
        let item = &items[0];
        let color_index = if num_colors > 0 { depth % num_colors } else { 0 };
        
        processor.process(PureRect {
            x: cx, y: cy, w: cw, h: ch,
            name: &item._name,
            color_index,
            model: &item.original_py_obj
        });

        // Recurse
        if !item.contains.is_empty() {
            let header_h = 14.0 + 2.0 * pad;
            if ch > header_h + min_size {
                let child_bound = (cx + pad, cy + header_h, cw - 2.0*pad, ch - header_h - pad);
                if child_bound.2 >= min_size && child_bound.3 >= min_size {
                    compute_recursive(&item.contains, child_bound, depth + 1, processor, min_size, pad, num_colors);
                }
            }
        }
    } else {
        // Slice items (Zero Alloc)
        let mut start_idx = 0;
        while start_idx < items.len() && items[start_idx].size <= 0.0 {
            start_idx += 1;
        }
        
        let valid_items = &items[start_idx..];
        if valid_items.is_empty() { return; }

        let total_size: f64 = valid_items.iter().map(|i| i.size).sum();

        if total_size > 0.0 {
             let mut current_sum = 0.0;
             let mut split = 0;
             for (i, item) in valid_items.iter().enumerate() {
                if current_sum < total_size / 2.0 || i == 0 {
                    current_sum += item.size;
                    split = i + 1;
                } else { break; }
             }
             if split == valid_items.len() && valid_items.len() > 1 {
                 split -= 1;
                 current_sum -= valid_items[split].size;
             }
             
             let group_a = &valid_items[0..split];
             let group_b = &valid_items[split..];
             let ratio = current_sum / total_size;
             
             let (mut ba, mut bb); 
             if cw > ch { 
                 let wa = cw * ratio;
                 ba = (cx, cy, wa, ch);
                 bb = (cx + wa, cy, cw - wa, ch);
             } else {
                 let ha = ch * ratio;
                 ba = (cx, cy, cw, ha);
                 bb = (cx, cy + ha, cw, ch - ha);
             }
             
             let process_padding = |bound: (f64,f64,f64,f64), group: &[LayoutNode]| -> (f64,f64,f64,f64) {
                 if group.len() == 1 {
                     let (px, py, pw, ph) = bound;
                     let new_w = (pw - 2.0*pad).max(0.0);
                     let new_h = (ph - 2.0*pad).max(0.0);
                     if new_w >= min_size && new_h >= min_size { 
                        return (px+pad, py+pad, new_w, new_h); 
                     } else if new_w > 0.0 && new_h > 0.0 {
                        return (px+pad, py+pad, new_w, new_h);
                     }
                 }
                 bound
             };
             
             ba = process_padding(ba, group_a);
             bb = process_padding(bb, group_b);

             if !group_a.is_empty() { compute_recursive(group_a, ba, depth, processor, min_size, pad, num_colors); }
             if !group_b.is_empty() { compute_recursive(group_b, bb, depth, processor, min_size, pad, num_colors); }
        }
    }
}

// --- Exposed Functions ---

#[pyfunction]
fn calculate_layout(py: Python, rust_model_wrapper: &RustLayoutModel, width: f64, height: f64, min_size: f64, pad: f64, num_colors: usize) -> PyResult<Vec<CalculatedRect>> {
    let mut results = Vec::new();
    let mut collector = PythonCollector { results: &mut results, py };
    let slice = std::slice::from_ref(&rust_model_wrapper.root);
    compute_recursive(slice, (0.0, 0.0, width, height), 0, &mut collector, min_size, pad, num_colors);
    Ok(results)
}

#[pyfunction]
fn draw_layout(
    _py: Python, 
    rust_model_wrapper: &RustLayoutModel,
    ctx_ptr: usize,
    width: f64, 
    height: f64,
    colors: Vec<(f64, f64, f64)>,
    font_size: f64,
    pad: f64
) -> PyResult<()> {
    // 1. Collect Rects via Recursion
    // This is essentially "free" (~5ms)
    
    let mut drawer = BatchDrawer {
        buckets: vec![Vec::new(); colors.len()],
    };
    
    let slice = std::slice::from_ref(&rust_model_wrapper.root);
    compute_recursive(slice, (0.0, 0.0, width, height), 0, &mut drawer, 2.0, pad, colors.len());
    
    // 2. Setup Context
    let ctx = unsafe { Context::from_raw_none(ctx_ptr as *mut cairo_sys::cairo_t) };
    ctx.select_font_face("Sans", FontSlant::Normal, FontWeight::Normal);
    ctx.set_font_size(font_size);
    let text_threshold = font_size + 2.0 * pad + 10.0;
    
    // Fallback color
    let fallback = (0.7, 0.7, 0.7);

    // 3. Batch Rendering Pass
    for (idx, bucket) in drawer.buckets.iter().enumerate() {
        if bucket.is_empty() { continue; }
        
        let bg = if idx < colors.len() { colors[idx] } else { fallback };
        
        // --- Geometry Pass ---
        // A. Batch Rectangle Construction
        for r in bucket {
             ctx.rectangle(r.x, r.y, r.w, r.h);
        }
        
        // B. Batch Fill (One Draw Call!)
        ctx.set_source_rgb(bg.0, bg.1, bg.2);
        let _ = ctx.fill_preserve();
        
        // C. Batch Stroke (One Draw Call!)
        ctx.set_source_rgb(bg.0 * 0.7, bg.1 * 0.7, bg.2 * 0.7);
        ctx.set_line_width(1.0);
        let _ = ctx.stroke();
        
        // --- Text Pass (Inside loop to use local grouping? Or separate?)
        // Drawing text is state-heavy (glyph atlas).
        // Let's draw text for this bucket while we are at it.
        // We typically want high contrast text.
        let lum = 0.299*bg.0 + 0.587*bg.1 + 0.114*bg.2;
        if lum < 0.5 { ctx.set_source_rgb(0.95, 0.95, 0.95); }
        else { ctx.set_source_rgb(0.1, 0.1, 0.1); }
        
        for r in bucket {
             if r.w.min(r.h) > text_threshold {
                 let avail_w = r.w - 2.0 * (pad + 1.0);
                 let est_chars = (avail_w / (font_size * 0.5)) as usize;
                 
                 if est_chars > 2 {
                    let name_len = r.name.chars().count();
                    
                    // Tiny save/restore local to this text item to handle clipping
                    let _ = ctx.save();
                    let p = pad + 1.0;
                    ctx.rectangle(r.x + p, r.y + p, r.w - 2.0*p, r.h - 2.0*p);
                    let _ = ctx.clip();
                    ctx.new_path(); // Clear clip path from context? No, clip is additive.
                    
                    ctx.move_to(r.x + p, r.y + p + font_size);
                    
                    if name_len > est_chars {
                        if name_len > (est_chars as f64 * 1.2) as usize {
                             let end = if est_chars > 2 { est_chars - 2 } else { est_chars };
                             let truncated: String = r.name.chars().take(end).collect();
                             let display = format!("{}..", truncated);
                             let _ = ctx.show_text(&display);
                        } else {
                            let _ = ctx.show_text(r.name);
                        }
                    } else {
                        let _ = ctx.show_text(r.name);
                    }
                    let _ = ctx.restore();
                 }
             }
        }
    }
    
    Ok(())
}

#[pymodule]
fn treemap_accelerator(_py: Python, m: &PyModule) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(calculate_layout, m)?)?;
    m.add_function(wrap_pyfunction!(draw_layout, m)?)?;
    m.add_class::<CalculatedRect>()?;
    m.add_class::<RustLayoutModel>()?;
    Ok(())
}
