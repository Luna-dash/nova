//! Work-area fitting follows the GAHub approach: physical work area -> logical
//! client size, accounting for DPI and measured window decorations.
use tauri::{LogicalSize, Manager, PhysicalPosition, WebviewWindow};

#[derive(Debug)]
struct Layout { width: f64, height: f64, min_width: f64, min_height: f64 }

fn layout(work: (f64, f64), decor: (f64, f64), requested: (f64, f64)) -> Layout {
    let max_w = (work.0 - decor.0 - 24.0).max(1.0);
    let max_h = (work.1 - decor.1 - 24.0).max(1.0);
    let min_width = 720.0_f64.min(max_w);
    let min_height = 480.0_f64.min(max_h);
    Layout {
        width: requested.0.clamp(min_width, max_w),
        height: requested.1.clamp(min_height, max_h),
        min_width, min_height,
    }
}

pub fn fit(window: &WebviewWindow, initial: bool) {
    // The OS owns maximized/minimized geometry; never shrink it on focus.
    if !initial && (window.is_maximized().unwrap_or(false) || window.is_minimized().unwrap_or(false)) { return; }
    let Some(monitor) = window.current_monitor().ok().flatten()
        .or_else(|| window.primary_monitor().ok().flatten()) else { return; };
    let scale = monitor.scale_factor();
    if !scale.is_finite() || scale <= 0.0 { return; }
    let work = monitor.work_area();
    let (Ok(outer), Ok(inner)) = (window.outer_size(), window.inner_size()) else { return; };
    let decor = (f64::from(outer.width.saturating_sub(inner.width)) / scale,
                 f64::from(outer.height.saturating_sub(inner.height)) / scale);
    let requested = if initial { (1280.0, 820.0) }
        else { (f64::from(inner.width) / scale, f64::from(inner.height) / scale) };
    let fit = layout((f64::from(work.size.width) / scale, f64::from(work.size.height) / scale), decor, requested);
    // Lower old limits BEFORE resizing, so a short work area cannot be rejected.
    let _ = window.set_min_size(Some(LogicalSize::new(fit.min_width, fit.min_height)));
    if window.is_maximized().unwrap_or(false) || window.is_fullscreen().unwrap_or(false) { return; }
    let _ = window.set_size(LogicalSize::new(fit.width, fit.height));
    let Ok(size) = window.outer_size() else { return; };
    let Ok(pos) = window.outer_position() else { return; };
    let left = work.position.x;
    let top = work.position.y;
    let right = left + work.size.width.saturating_sub(size.width) as i32;
    let bottom = top + work.size.height.saturating_sub(size.height) as i32;
    let (x, y) = if initial {
        (left + (right - left) / 2, top + (bottom - top) / 2)
    } else { (pos.x.clamp(left, right), pos.y.clamp(top, bottom)) };
    let _ = window.set_position(PhysicalPosition::new(x, y));
}

pub fn show_main(app: &tauri::App) {
    if let Some(window) = app.get_webview_window("main") {
        fit(&window, true);
        let _ = window.show();
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn large_screen_keeps_kiki_baseline() {
        let f = layout((1920.0, 1040.0), (15.0, 37.0), (1280.0, 820.0));
        assert_eq!((f.width, f.height), (1280.0, 820.0));
    }
    #[test]
    fn laptop_and_dpi_matrix_never_exceeds_work_area() {
        for (width, height, scale) in [(1366.0, 728.0, 1.0), (1920.0, 1040.0, 1.5),
            (1920.0, 1040.0, 2.0), (1280.0, 680.0, 1.25), (1024.0, 560.0, 1.0),
            (800.0, 400.0, 1.0), (2560.0, 1400.0, 2.0)] {
            let work = (width / scale, height / scale);
            let f = layout(work, (15.0, 37.0), (1280.0, 820.0));
            assert!(f.width + 15.0 + 24.0 <= work.0 + 0.01);
            assert!(f.height + 37.0 + 24.0 <= work.1 + 0.01);
            assert!(f.min_width <= f.width && f.min_height <= f.height);
        }
    }
    #[test]
    fn dpi_change_does_not_enlarge_user_window() {
        let f = layout((1920.0, 1040.0), (15.0, 37.0), (800.0, 500.0));
        assert_eq!((f.width, f.height), (800.0, 500.0));
    }
    #[test]
    fn tiny_work_area_lowers_minimum_instead_of_overflowing() {
        let f = layout((640.0, 360.0), (15.0, 37.0), (1280.0, 820.0));
        assert_eq!((f.width, f.height), (601.0, 299.0));
        assert_eq!((f.min_width, f.min_height), (601.0, 299.0));
    }
}
