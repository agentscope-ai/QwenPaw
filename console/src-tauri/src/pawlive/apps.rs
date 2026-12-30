use std::{
    collections::BTreeMap,
    ffi::CString,
    hash::{DefaultHasher, Hash, Hasher},
    io::Write,
    os::unix::ffi::OsStrExt,
    path::{Path, PathBuf},
    thread,
    time::{Duration, Instant},
};

use objc2_app_kit::NSWorkspace;
use objc2_foundation::{NSBundle, NSString};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use uuid::Uuid;

use crate::desktop_apps::{application_paths, canonical_app_path};

use super::{server, target, Candidate, LiveResult};

#[derive(Clone, Serialize)]
pub(super) struct AppCandidate {
    pub id: String,
    pub app: String,
    pub bundle: String,
    pub running: bool,
    #[serde(skip)]
    path: PathBuf,
}

impl AppCandidate {
    fn read(path: &Path, running_name: Option<String>) -> Option<Self> {
        let path = canonical_app_path(path);
        let metadata = NSBundle::bundleWithPath(&NSString::from_str(path.to_str()?))?;
        let bundle = metadata.bundleIdentifier()?.to_string();
        if !target::allowed_app(&bundle) {
            return None;
        }
        let running = running_name.is_some();
        let app = running_name.unwrap_or_else(|| {
            ["CFBundleDisplayName", "CFBundleName"]
                .iter()
                .find_map(|key| {
                    metadata
                        .objectForInfoDictionaryKey(&NSString::from_str(key))?
                        .downcast::<NSString>()
                        .ok()
                        .map(|name| name.to_string())
                })
                .unwrap_or_else(|| {
                    path.file_stem()
                        .unwrap_or_default()
                        .to_string_lossy()
                        .into()
                })
        });
        Some(Self {
            id: format!("app:{}", path.display()),
            app,
            bundle,
            running,
            path,
        })
    }

    fn names(&self) -> [&str; 3] {
        [
            &self.app,
            &self.bundle,
            self.path.file_stem().and_then(|s| s.to_str()).unwrap_or(""),
        ]
    }

    fn matches(&self, query: &str) -> bool {
        self.id == query
            || self
                .names()
                .iter()
                .any(|name| name.to_lowercase() == query.to_lowercase())
    }
}

pub(super) fn catalog() -> Vec<AppCandidate> {
    let mut apps = BTreeMap::new();
    for running in &*NSWorkspace::sharedWorkspace().runningApplications() {
        let Some(path) = running.bundleURL().and_then(|url| url.path()) else {
            continue;
        };
        if let Some(app) = AppCandidate::read(
            Path::new(&path.to_string()),
            running.localizedName().map(|s| s.to_string()),
        ) {
            apps.insert(app.path.clone(), app);
        }
    }
    for path in application_paths() {
        let path = canonical_app_path(&path);
        if let std::collections::btree_map::Entry::Vacant(entry) = apps.entry(path) {
            if let Some(app) = AppCandidate::read(entry.key(), None) {
                entry.insert(app);
            }
        }
    }
    apps.into_values().collect()
}

pub(super) fn list_apps(query: Option<&str>, cursor: Option<&str>) -> LiveResult<Value> {
    let query = query.unwrap_or_default();
    let lower = query.to_lowercase();
    let mut apps: Vec<_> = catalog()
        .into_iter()
        .filter(|app| {
            app.matches(query)
                || app
                    .names()
                    .iter()
                    .any(|name| name.to_lowercase().contains(&lower))
        })
        .collect();
    apps.sort_by_key(|app| {
        (
            !app.matches(query),
            !app.running,
            app.app.to_lowercase(),
            app.id.clone(),
        )
    });
    page("apps", query, &apps, cursor)
}

pub(super) fn resolve_app(query: &str) -> LiveResult<AppCandidate> {
    let mut matches = catalog().into_iter().filter(|app| app.matches(query));
    let first = matches.next().or_else(|| {
        let path = NSWorkspace::sharedWorkspace()
            .URLForApplicationWithBundleIdentifier(&NSString::from_str(query))?.path()?;
        AppCandidate::read(Path::new(&path.to_string()), None)
            .filter(|app| app.bundle.eq_ignore_ascii_case(query))
    }).ok_or("app_not_found")?;
    if matches.next().is_some() {
        return Err("ambiguous_app");
    }
    Ok(first)
}

pub(super) fn page<T: Serialize>(
    kind: &str,
    query: &str,
    values: &[T],
    cursor: Option<&str>,
) -> LiveResult<Value> {
    let mut hash = DefaultHasher::new();
    (kind, query).hash(&mut hash);
    let prefix = format!("{:016x}.", hash.finish());
    let offset = match cursor {
        Some(cursor) => cursor
            .strip_prefix(&prefix)
            .and_then(|n| n.parse::<usize>().ok())
            .ok_or("invalid_cursor")?,
        None => 0,
    };
    let end = offset.saturating_add(20).min(values.len());
    let page = values.get(offset..end).ok_or("invalid_cursor")?;
    Ok(json!({kind: page, "next_cursor": (end < values.len()).then(|| format!("{prefix}{end}"))}))
}

#[derive(Clone, Copy, Deserialize)]
#[serde(rename_all = "snake_case")]
pub(super) enum OpenKind {
    BlankRtf,
    Launch,
}

pub(super) struct OpenRequest {
    pub app: AppCandidate,
    document: Option<(String, PathBuf)>,
}

#[link(name = "pawlive_video", kind = "static")]
extern "C" {
    fn qp_open_in_background(
        app: *const std::ffi::c_char,
        bundle: *const std::ffi::c_char,
        document: *const std::ffi::c_char,
    ) -> i32;
}

impl OpenRequest {
    pub fn prepare(query: &str, kind: OpenKind) -> LiveResult<Self> {
        let app = resolve_app(query)?;
        let document = match kind {
            OpenKind::Launch => None,
            OpenKind::BlankRtf if app.bundle == "com.apple.TextEdit" => {
                let title = format!("PawLive-{}", &Uuid::new_v4().simple().to_string()[..12]);
                let path = std::env::temp_dir().join(format!("{title}.rtf"));
                Some((title, path))
            }
            OpenKind::BlankRtf => return Err("background_open_unsupported"),
        };
        Ok(Self { app, document })
    }

    pub fn describes_document(&self) -> bool {
        self.document.is_some()
    }

    pub fn describe(&self) -> Value {
        json!({
            "app": self.app.app, "bundle": self.app.bundle,
            "title": self.document.as_ref().map(|(title, _)| title.as_str()).unwrap_or("应用"),
            "operation": if self.describes_document() { "后台新建并操作这一份空白文稿" } else { "后台打开应用，选窗后分别授权" },
            "launch_only": !self.describes_document(),
        })
    }

    pub fn open(self, check: impl Fn() -> LiveResult<()>) -> Result<Vec<Candidate>, (&'static str, bool)> {
        let code = |path: &Path| {
            CString::new(path.as_os_str().as_bytes()).map_err(|_| ("invalid_action", false))
        };
        let app = code(&self.app.path)?;
        let bundle =
            CString::new(self.app.bundle.as_str()).map_err(|_| ("invalid_action", false))?;
        if AppCandidate::read(&self.app.path, None).is_none_or(|now| now.bundle != self.app.bundle)
        {
            return Err(("target_changed", false));
        }
        let document = self
            .document
            .as_ref()
            .map(|(_, path)| code(path))
            .transpose()?;
        target::permissions().map_err(|e| (e, false))?;
        check().map_err(|e| (e, false))?;
        if server::stopped() {
            return Err(("pawlive_stopped", false));
        }
        if let Some((_, path)) = &self.document {
            use std::os::unix::fs::OpenOptionsExt;
            let mut file = std::fs::OpenOptions::new()
                .write(true)
                .create_new(true)
                .mode(0o600)
                .open(path)
                .map_err(|_| ("document_creation_failed", false))?;
            file.write_all(br"{\rtf1\ansi }")
                .map_err(|_| ("document_creation_failed", true))?;
        }
        let pid = unsafe {
            qp_open_in_background(
                app.as_ptr(),
                bundle.as_ptr(),
                document
                    .as_ref()
                    .map_or(std::ptr::null(), |path| path.as_ptr()),
            )
        };
        if pid <= 0 {
            return Err(("background_open_failed", true));
        }
        let deadline = Instant::now() + Duration::from_secs(4);
        loop {
            let candidates: Vec<_> = target::resolve(&self.app.id, None)
                .into_iter()
                .filter(|c| {
                    c.pid == pid
                        && self.document.as_ref().is_none_or(|(title, _)| {
                            c.title == *title
                                || c.title.strip_suffix(".rtf") == Some(title.as_str())
                        })
                })
                .collect();
            if !candidates.is_empty() || Instant::now() >= deadline || server::stopped() || check().is_err() {
                return Ok(candidates);
            }
            thread::sleep(Duration::from_millis(65));
        }
    }
}
