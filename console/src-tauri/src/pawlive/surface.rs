use accessibility::{AXAttribute, AXUIElement};
use core_foundation::base::TCFType;
use core_graphics::geometry::CGPoint;
use uuid::Uuid;

use crate::{desktop_ax::ax_window_number, desktop_media::Source};

use super::target::{attr, ax_string, Target};

#[derive(Clone)]
pub(super) struct Surface {
    pub id: String,
    pub kind: &'static str,
    pub node: AXUIElement,
    pub source: Option<Source>,
    pub inline: bool,
}

pub(super) fn children(node: &AXUIElement) -> impl Iterator<Item = AXUIElement> {
    node.attribute(&AXAttribute::children())
        .map(|nodes| {
            nodes
                .iter()
                .take(256)
                .map(|node| (*node).clone())
                .collect::<Vec<_>>()
        })
        .unwrap_or_default()
        .into_iter()
}

pub(super) fn descendant(node: &AXUIElement, root: &AXUIElement) -> bool {
    let mut current = node.clone();
    for _ in 0..32 {
        if current.as_CFType() == root.as_CFType() {
            return true;
        }
        let Ok(parent) = current.attribute(&AXAttribute::parent()) else {
            break;
        };
        current = parent;
    }
    false
}

impl Target {
    pub fn shown_menu(&self) -> Option<AXUIElement> {
        self.window.as_ref()?;
        let menu = self
            .app
            .attribute(&attr("AXShownMenuUIElement"))
            .ok()?
            .downcast::<AXUIElement>()?;
        (ax_string(&menu, "AXRole").as_deref() == Some("AXMenu")).then_some(menu)
    }

    pub fn note_menu_action(&mut self, previous: Option<AXUIElement>) {
        self.menu_intent = Some((std::time::Instant::now(), previous));
    }

    pub fn refresh_surface(&mut self) {
        let mut next = self.find_surface();
        if let (Some(next), Some(previous)) = (&mut next, self.surface.as_ref()) {
            if next.node.as_CFType() == previous.node.as_CFType() && next.source == previous.source
            {
                next.id.clone_from(&previous.id);
            }
        }
        self.surface = next;
    }

    pub fn find_surface(&self) -> Option<Surface> {
        let root = self.window.as_ref()?;
        let root_source = self.current_source().ok()?;
        let make = |node: AXUIElement, kind, shown: bool| {
            let number = ax_window_number(&node);
            let rect = super::ax::bounds(&node, root_source);
            let routed =
                rect.filter(|[_, _, w, h]| *w > 0.0 && *h > 0.0)
                    .and_then(|[x, y, w, h]| {
                        let left = f64::from(root_source.bounds[0]) + x;
                        let top = f64::from(root_source.bounds[1]) + y;
                        let window = self.window_at(CGPoint::new(left + w / 2.0, top + h / 2.0))?;
                        let [wx, wy, ww, wh] = window.bounds.map(f64::from);
                        // The AX menu was already associated with the root. For
                        // popups reporting their parent's CG number, match only the
                        // top process-owned window with the same menu geometry.
                        (window.window_id == root_source.window_id
                            || ((wx - left).abs() <= 12.0
                                && (wy - top).abs() <= 12.0
                                && (ww - w).abs() <= 24.0
                                && (wh - h).abs() <= 24.0))
                            .then_some(window)
                    });
            let source = number
                .filter(|id| *id != root_source.window_id)
                .and_then(|id| self.source_with_id(id).ok())
                .or_else(|| routed.filter(|s| s.window_id != root_source.window_id));
            let inline = source.is_none() && routed == Some(root_source);
            if source.is_none() && !shown && !inline {
                return None;
            }
            Some(Surface {
                id: Uuid::new_v4().simple().to_string(),
                kind,
                node,
                source,
                inline,
            })
        };
        let trigger = self
            .menu_trigger
            .as_ref()
            .filter(|node| descendant(node, root));
        if let Some(menu) = self.shown_menu() {
            let focused_here = self
                .app
                .attribute(&AXAttribute::focused_window())
                .ok()
                .is_some_and(|window| ax_window_number(&window) == Some(root_source.window_id));
            if descendant(&menu, root)
                || (focused_here
                    && (self.menu_intent.as_ref().is_some_and(|(t, previous)| {
                        t.elapsed().as_millis() < 900
                            && previous
                                .as_ref()
                                .is_none_or(|old| old.as_CFType() != menu.as_CFType())
                    }) || self
                        .surface
                        .as_ref()
                        .is_some_and(|s| s.node.as_CFType() == menu.as_CFType())))
            {
                return make(menu, "menu", true);
            }
        }
        if let Some(surface) = trigger.and_then(|trigger| {
            children(trigger)
                .filter(|node| ax_string(node, "AXRole").as_deref() == Some("AXMenu"))
                .find_map(|node| {
                    // An AppKit popup can expose its complete list while closed.
                    // A separate on-screen window proves these are actionable.
                    let separate =
                        ax_window_number(&node).is_some_and(|id| id != root_source.window_id);
                    let visible = node
                        .attribute(&attr("AXVisibleChildren"))
                        .ok()
                        .and_then(|v| v.downcast::<core_foundation::array::CFArray>())
                        .is_some_and(|v| !v.is_empty())
                        && super::ax::bounds(&node, root_source)
                            .is_some_and(|[_, _, w, h]| w > 1.0 && h > 1.0);
                    (separate || visible)
                        .then(|| make(node, "menu", visible))
                        .flatten()
                })
        }) {
            return Some(surface);
        }
        children(root).take(64).find_map(|node| {
            let kind = match ax_string(&node, "AXRole").as_deref() {
                Some("AXSheet") => "sheet",
                Some("AXPopover") => "popover",
                Some("AXWindow")
                    if ax_string(&node, "AXSubrole").as_deref() == Some("AXDialog") =>
                {
                    "dialog"
                }
                _ => return None,
            };
            make(node, kind, true)
        })
    }

    pub fn active_surface(&self) -> Option<&Surface> {
        self.surface.as_ref()
    }

    pub fn surface_current(&self, expected: &Surface) -> bool {
        self.find_surface().is_some_and(|current| {
            current.node.as_CFType() == expected.node.as_CFType()
                && current.source == expected.source
                && current.inline == expected.inline
        })
    }
}
