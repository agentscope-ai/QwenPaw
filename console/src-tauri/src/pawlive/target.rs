use crate::desktop_ax::{ax_window_number, interactive_element_at_point};
use crate::desktop_media::Source;
use accessibility::{AXAttribute, AXUIElement};
use accessibility_sys::{
    kAXTrustedCheckOptionPrompt, AXIsProcessTrusted, AXIsProcessTrustedWithOptions,
};
use core_foundation::{
    base::{CFType, TCFType},
    boolean::CFBoolean,
    dictionary::{CFDictionary, CFDictionaryRef},
    number::CFNumber,
    string::{CFString, CFStringRef},
};
use core_graphics::{access::ScreenCaptureAccess, geometry::CGPoint, window::*};
use objc2_app_kit::{NSRunningApplication, NSWorkspace};
use serde::Serialize;

use super::LiveResult;

#[derive(Clone, Serialize)]
pub(super) struct Candidate {
    pub app: String,
    pub title: String,
    pub bundle: String,
    pub id: u32,
    #[serde(skip)]
    pub pid: i32,
    #[serde(skip)]
    launched: f64,
    #[serde(skip)]
    path: Option<std::path::PathBuf>,
}

#[derive(Clone)]
pub(super) struct Target {
    candidate: Candidate,
    pub foreground: bool,
    pub app: AXUIElement,
    identity: Option<AXUIElement>,
    pub window: Option<AXUIElement>,
    pub menu_trigger: Option<AXUIElement>,
    pub surface: Option<super::surface::Surface>,
    pub ticket: Option<super::local::Ticket>,
    pub menu_intent: Option<(std::time::Instant, Option<AXUIElement>)>,
}

pub(super) type WindowInfo = CFDictionary<CFString, CFType>;

/// Temporary layout for an explicitly sized script run. The window may have
/// been moved, replaced or resized by the user before the client disconnects.
pub(super) struct WindowResize {
    target: Target,
    original: Source,
    width: i32,
}

fn set_size(window: &AXUIElement, width: i32, height: i32) -> LiveResult<()> {
    use accessibility_sys::{kAXValueTypeCGSize, AXValueCreate};
    use core_graphics::geometry::CGSize;
    let size = CGSize::new(f64::from(width), f64::from(height));
    let value = unsafe { AXValueCreate(kAXValueTypeCGSize, (&size as *const CGSize).cast()) };
    if value.is_null() {
        return Err("invalid_action");
    }
    let value = unsafe { CFType::wrap_under_create_rule(value.cast()) };
    window.set_attribute(&attr("AXSize"), value).map_err(|_| "resize_unconfirmed")
}

impl Drop for WindowResize {
    fn drop(&mut self) {
        let mut expected = self.original;
        expected.bounds[2] = self.width;
        if let Some(window) = &self.target.identity {
            if desktop_ready() && ax_available()
                && self.target.current_source() == Ok(expected)
                && ax_window_number(window) == Some(expected.window_id)
            {
                let [_, _, w, h] = self.original.bounds;
                let _ = set_size(window, w, h);
            }
        }
    }
}

#[link(name = "CoreGraphics", kind = "framework")]
extern "C" {
    fn CGSessionCopyCurrentDictionary() -> CFDictionaryRef;
    fn CGPreflightPostEventAccess() -> bool;
    fn CGRequestPostEventAccess() -> bool;
}

pub(super) fn desktop_ready() -> bool {
    let raw = unsafe { CGSessionCopyCurrentDictionary() };
    if raw.is_null() {
        return false;
    }
    let session = unsafe { WindowInfo::wrap_under_create_rule(raw) };
    session
        .find(CFString::new("CGSSessionScreenIsLocked"))
        .is_none_or(|value| {
            value.downcast::<CFNumber>().and_then(|v| v.to_i64()) == Some(0)
                || value
                    .downcast::<CFBoolean>()
                    .is_some_and(|v| !bool::from(v))
        })
}

pub(super) fn permissions() -> LiveResult<()> {
    if !desktop_ready() {
        return Err("desktop_locked");
    }
    if !ScreenCaptureAccess::default().preflight() {
        dispatch2::run_on_main(|_| {
            ScreenCaptureAccess::default().request();
        });
        return Err("screen_recording_permission_required");
    }
    Ok(())
}

pub(super) fn ax_available() -> bool {
    unsafe { AXIsProcessTrusted() }
}

pub(super) fn request_ax_access() {
    dispatch2::run_on_main(|_| {
        let key = unsafe { CFString::wrap_under_get_rule(kAXTrustedCheckOptionPrompt) };
        let options = CFDictionary::from_CFType_pairs(&[(key, CFBoolean::true_value())]);
        unsafe { AXIsProcessTrustedWithOptions(options.as_concrete_TypeRef()) };
    });
}

pub(super) fn post_permission() -> LiveResult<()> {
    if unsafe { CGPreflightPostEventAccess() } {
        return Ok(());
    }
    dispatch2::run_on_main(|_| {
        unsafe { CGRequestPostEventAccess() };
    });
    Err("event_post_permission_required")
}

fn windows(options: u32, relative: u32) -> Vec<WindowInfo> {
    let Some(list) = copy_window_info(options | kCGWindowListExcludeDesktopElements, relative)
    else {
        return vec![];
    };
    list.iter()
        .filter_map(|item| {
            let ptr = *item as CFDictionaryRef;
            (!ptr.is_null()).then(|| unsafe { WindowInfo::wrap_under_get_rule(ptr) })
        })
        .collect()
}

fn field(info: &WindowInfo, key: CFStringRef) -> Option<CFType> {
    let key = unsafe { CFString::wrap_under_get_rule(key) };
    Some(info.find(key)?.clone())
}

fn number(info: &WindowInfo, key: CFStringRef) -> Option<i64> {
    field(info, key)?.downcast::<CFNumber>()?.to_i64()
}

fn string(info: &WindowInfo, key: CFStringRef) -> Option<String> {
    Some(field(info, key)?.downcast::<CFString>()?.to_string())
}

fn bounds(info: &WindowInfo) -> Option<[i32; 4]> {
    let rect = unsafe { field(info, kCGWindowBounds) }?.downcast::<CFDictionary>()?;
    let rect = unsafe { WindowInfo::wrap_under_get_rule(rect.as_concrete_TypeRef()) };
    let value = |key| {
        rect.find(CFString::new(key))?
            .downcast::<CFNumber>()?
            .to_f64()
            .map(|value| value.round() as i32)
    };
    Some([value("X")?, value("Y")?, value("Width")?, value("Height")?])
}

pub(super) fn allowed_app(bundle: &str) -> bool {
    !bundle.starts_with("io.agentscope.qwenpaw")
        || bundle == "io.agentscope.qwenpaw.pawlive.fixture"
}

pub(super) fn resolve(app: &str, title: Option<&str>) -> Vec<Candidate> {
    resolve_open(Some(app), title)
}

pub(super) fn resolve_open(app: Option<&str>, title: Option<&str>) -> Vec<Candidate> {
    windows(kCGWindowListOptionOnScreenOnly, kCGNullWindowID)
        .iter()
        .filter_map(|info| unsafe {
            if number(info, kCGWindowLayer)? != 0 {
                return None;
            }
            let pid = i32::try_from(number(info, kCGWindowOwnerPID)?).ok()?;
            let running = NSRunningApplication::runningApplicationWithProcessIdentifier(pid)?;
            let bundle_id = running.bundleIdentifier()?.to_string();
            if !allowed_app(&bundle_id) {
                return None;
            }
            let name = running.localizedName()?.to_string();
            let title_value = string(info, kCGWindowName).unwrap_or_default();
            let url = running.bundleURL();
            let package = url.as_ref().and_then(|url| url.lastPathComponent());
            let path = url.and_then(|url| url.path()).map(|path| {
                crate::desktop_apps::canonical_app_path(std::path::Path::new(&path.to_string()))
            });
            if !app.is_none_or(|app| name.eq_ignore_ascii_case(app)
                || bundle_id.eq_ignore_ascii_case(app)
                || path
                    .as_ref()
                    .is_some_and(|path| app == format!("app:{}", path.display()))
                || package.is_some_and(|value| {
                    let package = value.to_string();
                    package
                        .strip_suffix(".app")
                        .unwrap_or(&package)
                        .eq_ignore_ascii_case(app)
                }))
                || title.is_some_and(|value| value != title_value)
            {
                return None;
            }
            Some(Candidate {
                app: name,
                title: title_value,
                bundle: bundle_id,
                pid,
                path,
                id: u32::try_from(number(info, kCGWindowNumber)?).ok()?,
                launched: running.launchDate()?.timeIntervalSinceReferenceDate(),
            })
        })
        .collect()
}

impl Candidate {
    pub fn observation_identity(&self) -> serde_json::Value {
        serde_json::json!({"id": self.id, "pid": self.pid, "launched": self.launched})
    }

    #[cfg(test)]
    pub fn test() -> Self {
        Self { app: String::new(), title: String::new(), bundle: String::new(),
            id: 1, pid: 1, launched: 0.0, path: None }
    }

    pub fn recheck(&self) -> LiveResult<Self> {
        resolve(&self.bundle, Some(&self.title))
            .into_iter()
            .find(|candidate| self.same_approval(candidate))
            .ok_or("target_changed")
    }

    pub fn same_window(&self, other: &Self) -> bool {
        self.id == other.id && self.pid == other.pid && self.launched == other.launched
            && self.bundle == other.bundle && self.path == other.path
    }

    pub fn same_approval(&self, other: &Self) -> bool {
        self.same_window(other) && self.title == other.title
    }
}

impl Target {
    pub fn fit_width(&self, original: Source, width: i32) -> LiveResult<Option<WindowResize>> {
        if !(320..=4096).contains(&width) {
            return Err("invalid_action");
        }
        if width <= original.bounds[2] {
            return Ok(None);
        }
        let window = self.identity.as_ref().filter(|w| settable(w, "AXSize"))
            .ok_or("resize_unsupported")?;
        if self.writable()? != original {
            return Err("stale_frame");
        }
        let restore = WindowResize { target: self.clone(), original, width };
        self.check_dispatch()?;
        set_size(window, width, original.bounds[3])?;
        Ok(Some(restore))
    }

    pub fn check_dispatch(&self) -> LiveResult<()> {
        self.ticket.as_ref().map_or(Ok(()), |ticket| ticket.check())
    }

    pub fn bind(candidate: Candidate) -> LiveResult<Self> {
        let app = AXUIElement::application(candidate.pid);
        let _ = app.set_messaging_timeout(0.12);
        let mut target = Self {
            candidate,
            foreground: false,
            app,
            identity: None,
            window: None,
            menu_trigger: None,
            surface: None,
            menu_intent: None,
            ticket: None,
        };
        target.source()?;
        target.refresh_ax();
        target.identity = target.window.clone();
        Ok(target)
    }

    pub fn refresh_ax(&mut self) {
        if !ax_available() {
            self.window = None;
        } else if self
            .window
            .as_ref()
            .is_none_or(|window| ax_window_number(window) != Some(self.candidate.id))
        {
            self.window = self
                .app
                .attribute(&AXAttribute::windows())
                .ok()
                .and_then(|windows| {
                    windows
                        .iter()
                        .take(32)
                        .find(|window| ax_window_number(window) == Some(self.candidate.id))
                        .map(|window| (*window).clone())
                });
        }
    }

    pub fn source(&self) -> LiveResult<Source> {
        self.check_dispatch()?;
        if super::server::stopped() {
            return Err("pawlive_stopped");
        }
        if !desktop_ready() {
            return Err("desktop_locked");
        }
        if !ScreenCaptureAccess::default().preflight() {
            return Err("permissions_revoked");
        }
        let current = self.current_source()?;
        if ax_available()
            && self
                .identity
                .as_ref()
                .is_some_and(|ax| ax_window_number(ax) != Some(current.window_id))
        {
            return Err("target_changed");
        }
        Ok(current)
    }

    pub fn revalidate(&mut self) -> LiveResult<()> {
        self.source()?;
        let expected = self.identity.as_ref().ok_or("target_changed")?;
        let now = self
            .app
            .attribute(&AXAttribute::windows())
            .ok()
            .and_then(|windows| {
                windows
                    .iter()
                    .find(|window| ax_window_number(window) == Some(self.candidate.id))
                    .map(|window| (*window).clone())
            });
        if !now.is_some_and(|ax| ax.as_CFType() == expected.as_CFType()) {
            return Err("target_changed");
        }
        self.refresh_ax();
        Ok(())
    }

    pub fn had_ax_identity(&self) -> bool {
        self.identity.is_some()
    }

    pub fn has_ax_identity(&self) -> bool {
        ax_available() && self.identity.is_some()
    }

    pub fn candidate(&self) -> &Candidate {
        &self.candidate
    }

    pub fn current_source(&self) -> LiveResult<Source> {
        let Candidate {
            id, pid, launched, ..
        } = self.candidate;
        let app = NSRunningApplication::runningApplicationWithProcessIdentifier(pid)
            .ok_or("window_not_found")?;
        let launch = app
            .launchDate()
            .map(|date| date.timeIntervalSinceReferenceDate());
        if app.bundleIdentifier().map(|s| s.to_string()).as_deref() != Some(&self.candidate.bundle)
        {
            return Err("target_changed");
        }
        if launch != Some(launched) {
            return Err("window_not_found");
        }
        self.source_with_id(id)
    }

    pub fn source_with_id(&self, id: u32) -> LiveResult<Source> {
        window_source(id, self.candidate.pid)
    }
}

pub(super) fn observation_source(window: &super::observe::WindowSource) -> LiveResult<Source> {
    let app = NSRunningApplication::runningApplicationWithProcessIdentifier(window.pid)
        .ok_or("window_not_found")?;
    if app.launchDate().map(|d| d.timeIntervalSinceReferenceDate()) != Some(window.launched) {
        return Err("target_changed");
    }
    window_source(window.id, window.pid)
}

fn window_source(id: u32, pid: i32) -> LiveResult<Source> {
        let info = windows(kCGWindowListOptionIncludingWindow, id)
            .into_iter()
            .find(|info| unsafe {
                number(info, kCGWindowNumber) == Some(i64::from(id))
                    && number(info, kCGWindowOwnerPID) == Some(i64::from(pid))
                    && field(info, kCGWindowIsOnscreen)
                        .and_then(|v| v.downcast::<CFBoolean>())
                        .is_some_and(bool::from)
            })
            .ok_or("window_not_found")?;
        let bounds = bounds(&info).ok_or("window_not_found")?;
        if bounds[2] < 2 || bounds[3] < 2 {
            return Err("window_not_found");
        }
        Ok(Source {
            window_id: id,
            pid,
            bounds,
        })
}

impl Target {
    pub fn focus(&self) -> LiveResult<()> {
        let app = NSRunningApplication::runningApplicationWithProcessIdentifier(self.candidate.pid)
            .ok_or("window_not_found")?;
        let window = self.window.as_ref().ok_or("focus_failed")?;
        self.check_dispatch()?;
        crate::desktop_ax::request_window_focus(&self.app, window, &app);
        for _ in 0..25 {
            self.check_dispatch()?;
            match self.writable() {
                Ok(_) => return Ok(()),
                Err("focus_lost" | "window_focus_unverified") => {
                    std::thread::sleep(std::time::Duration::from_millis(20))
                }
                Err(err) => return Err(err),
            }
        }
        Err("focus_failed")
    }

    pub fn writable(&self) -> LiveResult<Source> {
        let source = self.source()?;
        let front = NSWorkspace::sharedWorkspace()
            .frontmostApplication()
            .ok_or("desktop_unavailable")?;
        let active = front.processIdentifier() == source.pid;
        if self.foreground {
            if !active {
                return Err("focus_lost");
            }
            let focused = self.app.attribute(&AXAttribute::focused_window())
                .map_err(|_| "window_focus_unverified")?;
            let id = ax_window_number(&focused);
            // Some attached panels have an AX identity but no CG window number.
            if id != Some(source.window_id) && !self.active_surface().is_some_and(|panel| {
                panel.source.is_some_and(|s| Some(s.window_id) == id)
                    || (focused.as_CFType() == panel.node.as_CFType() && self.surface_current(panel))
            }) {
                return Err("window_focus_unverified");
            }
        } else if active {
            return Err("target_in_use");
        }
        Ok(source)
    }

    pub fn action_source(&self, expected: Source) -> LiveResult<Source> {
        let root = self.source()?;
        if root.window_id == expected.window_id {
            return Ok(root);
        }
        self.retained_surface(expected)
    }

    pub fn retained_surface(&self, expected: Source) -> LiveResult<Source> {
        let surface = self
            .active_surface()
            .filter(|surface| surface.source == Some(expected))
            .ok_or("stale_frame")?;
        if !self.surface_current(surface) {
            return Err("stale_frame");
        }
        self.source_with_id(expected.window_id)
    }

    pub fn route(&self, expected: Source, point: CGPoint) -> LiveResult<()> {
        self.route_pointer(expected, point, false)
    }

    pub fn route_pointer(
        &self,
        expected: Source,
        point: CGPoint,
        system: bool,
    ) -> LiveResult<()> {
        self.writable()?;
        if self.action_source(expected)? != expected {
            return Err("stale_frame");
        }
        if !self.routes_to(expected, point)
            || system && hit_window(point) != Some(expected.window_id)
        {
            return Err("ambiguous_route");
        }
        Ok(())
    }

    pub fn routes_to(&self, expected: Source, point: CGPoint) -> bool {
        self.window_at(point)
            .is_some_and(|source| source.window_id == expected.window_id)
    }

    pub fn window_at(&self, point: CGPoint) -> Option<Source> {
        let pid = self.candidate.pid;
        let window = windows(kCGWindowListOptionOnScreenOnly, kCGNullWindowID)
            .into_iter()
            .filter(|info| unsafe { number(info, kCGWindowOwnerPID) == Some(i64::from(pid)) })
            .find(|info| {
                bounds(info).is_none_or(|[left, top, width, height]| {
                    let [left, top, width, height] = [left, top, width, height].map(f64::from);
                    point.x >= left
                        && point.x < left + width
                        && point.y >= top
                        && point.y < top + height
                })
            })?;
        let window_id = u32::try_from(unsafe { number(&window, kCGWindowNumber) }?).ok()?;
        Some(Source {
            window_id,
            pid,
            bounds: bounds(&window)?,
        })
    }

    pub fn owns(&self, node: &AXUIElement) -> bool {
        self.window
            .as_ref()
            .is_some_and(|root| super::surface::descendant(node, root))
            || self.surface.as_ref().is_some_and(|surface| {
                super::surface::descendant(node, &surface.node) && self.surface_current(surface)
            })
    }
}

fn hit_window(point: CGPoint) -> Option<u32> {
    let hit = interactive_element_at_point(point)?;
    ax_window_number(&hit).or_else(|| {
        let window = hit
            .attribute(&attr("AXWindow"))
            .ok()?
            .downcast::<AXUIElement>()?;
        ax_window_number(&window)
    })
}

pub(super) fn attr(name: &str) -> AXAttribute<CFType> {
    AXAttribute::new(&CFString::new(name))
}
pub(super) fn ax_string(ax: &AXUIElement, name: &str) -> Option<String> {
    Some(
        ax.attribute(&attr(name))
            .ok()?
            .downcast::<CFString>()?
            .to_string(),
    )
}
pub(super) fn settable(ax: &AXUIElement, name: &str) -> bool {
    ax.is_settable(&attr(name)).unwrap_or(false)
}
pub(super) fn is_text(ax: &AXUIElement) -> bool {
    matches!(
        ax_string(ax, "AXRole").as_deref(),
        Some("AXTextField" | "AXTextArea")
    ) && ax_string(ax, "AXSubrole").as_deref() != Some("AXSecureTextField")
}
