//! Reuse a matching runtime or replace an older one under the launch lock.

use std::{fs::File, path::PathBuf, process::Stdio, time::Duration};

use fs2::FileExt;
use serde::Deserialize;
#[cfg(windows)]
use std::os::windows::process::CommandExt;

const TOKEN_HEADER: &str = "X-QwenPaw-Control-Token";

#[derive(Clone, Deserialize)]
pub(crate) struct Runtime {
    protocol: u32,
    version: String,
    instance: String,
    token: String,
    pub port: u16,
    mode: String,
    #[serde(skip)]
    client_id: String,
    #[serde(skip)]
    directory: PathBuf,
}

impl Runtime {
    pub async fn other_clients(&self) -> Result<usize, String> {
        #[derive(Deserialize)]
        struct Clients {
            other_clients: usize,
        }
        let clients = client()?
            .get(format!(
                "http://127.0.0.1:{}/api/runtime/clients",
                self.port
            ))
            .header(TOKEN_HEADER, &self.token)
            .header("X-QwenPaw-Client", &self.client_id)
            .timeout(Duration::from_secs(2))
            .send()
            .await
            .map_err(|err| err.to_string())?
            .error_for_status()
            .map_err(|err| err.to_string())?
            .json::<Clients>()
            .await
            .map_err(|err| err.to_string())?;
        Ok(clients.other_clients)
    }

    pub async fn stop(&self) -> Result<File, String> {
        let operation = lock_file(self.directory.join("launch.lock"))?;
        let deadline = std::time::Instant::now();
        while !try_lock(&operation)? {
            if deadline.elapsed() >= Duration::from_secs(5) {
                return Err("Runtime startup is in progress; try stopping again shortly".into());
            }
            tokio::time::sleep(Duration::from_millis(100)).await;
        }
        self.stop_locked().await?;
        Ok(operation)
    }

    /// The caller holds launch.lock throughout shutdown and replacement.
    async fn stop_locked(&self) -> Result<(), String> {
        let response = client()?
            .post(format!(
                "http://127.0.0.1:{}/api/runtime/shutdown",
                self.port
            ))
            .header(TOKEN_HEADER, &self.token)
            .header("X-QwenPaw-Client", &self.client_id)
            .timeout(Duration::from_secs(3))
            .send()
            .await
            .map_err(|err| err.to_string())?;
        if response.status() == reqwest::StatusCode::CONFLICT {
            return Err(super::OTHER_CLIENTS_ERROR.into());
        }
        // A stopping server can reject shutdown with 503. Its lifetime
        // locks, not the HTTP response, establish that it has fully exited.
        if response.status() != reqwest::StatusCode::SERVICE_UNAVAILABLE {
            response.error_for_status().map_err(|err| err.to_string())?;
        }
        let started = std::time::Instant::now();
        // A supervisor can have exited while Python is still alive. Both
        // leases must be released before replacing the bundled runtime files.
        for name in ["daemon.lock", "runtime.lock"] {
            let lock = lock_file(self.directory.join(name))?;
            while !try_lock(&lock)? {
                if started.elapsed() >= Duration::from_secs(60) {
                    return Err("Runtime did not finish shutting down within 60 seconds".into());
                }
                tokio::time::sleep(Duration::from_millis(100)).await;
            }
        }
        Ok(())
    }
}

pub(super) fn client() -> Result<reqwest::Client, String> {
    reqwest::Client::builder()
        .no_proxy()
        .connect_timeout(Duration::from_secs(1))
        .build()
        .map_err(|err| err.to_string())
}

pub(crate) fn directory() -> Result<PathBuf, String> {
    let home = dirs::home_dir().ok_or("Home directory unavailable")?;
    let working = std::env::var("QWENPAW_WORKING_DIR")
        .or_else(|_| std::env::var("COPAW_WORKING_DIR"))
        .ok()
        .filter(|path| !path.is_empty())
        .map(|path| {
            if path == "~" {
                home.clone()
            } else if let Some(rest) = path.strip_prefix("~/") {
                home.join(rest)
            } else {
                PathBuf::from(path)
            }
        })
        .unwrap_or_else(|| {
            let legacy = home.join(".copaw");
            if legacy.exists() {
                legacy
            } else {
                home.join(".qwenpaw")
            }
        });
    std::fs::create_dir_all(&working).map_err(|err| {
        format!(
            "Cannot create working directory {}: {err}",
            working.display()
        )
    })?;
    let working = strip_windows_verbatim_prefix(working.canonicalize().map_err(|err| {
        format!(
            "Cannot resolve working directory {}: {err}",
            working.display()
        )
    })?);
    let directory = working.join("runtime").join("shared");
    std::fs::create_dir_all(&directory).map_err(|err| {
        format!(
            "Cannot create shared runtime directory {}: {err}",
            directory.display()
        )
    })?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        std::fs::set_permissions(&directory, std::fs::Permissions::from_mode(0o700)).map_err(
            |err| {
                format!(
                    "Cannot set shared runtime permissions {}: {err}",
                    directory.display()
                )
            },
        )?;
    }
    Ok(directory)
}

fn lock_file(path: PathBuf) -> Result<File, String> {
    File::options()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .open(path)
        .map_err(|err| err.to_string())
}

fn try_lock(file: &File) -> Result<bool, String> {
    match file.try_lock_exclusive() {
        Ok(()) => Ok(true),
        Err(err) if err.raw_os_error() == fs2::lock_contended_error().raw_os_error() => Ok(false),
        Err(err) => Err(err.to_string()),
    }
}

pub(super) async fn connect(
    app: &tauri::AppHandle,
) -> Result<(Runtime, reqwest::Response), String> {
    let directory = directory()?;
    let started = std::time::Instant::now();
    // Serializes discovery and startup across desktop processes. The backend
    // separately holds runtime.lock, even if its launching client crashes.
    let launch_lock = lock_file(directory.join("launch.lock"))?;
    while !try_lock(&launch_lock)? {
        if started.elapsed() >= Duration::from_secs(180) {
            return Err("Timed out waiting for runtime startup".into());
        }
        tokio::time::sleep(Duration::from_millis(100)).await;
    }
    log::info!(
        "[backend] discovery admitted after {}ms",
        started.elapsed().as_millis()
    );
    let mut launched = false;
    let environment: std::collections::HashMap<_, _> =
        crate::runtime_env::collect(app).into_iter().collect();
    let payload = serde_json::json!({
        "client": "desktop",
        "installation": crate::updates::coordination::installation(app)?,
        "control_port": environment.get("QWENPAW_COMPUTER_USE_CONTROL_PORT").and_then(|port| port.parse::<u16>().ok()),
        "control_token": environment.get("QWENPAW_COMPUTER_USE_CONTROL_TOKEN").cloned().unwrap_or_default(),
    });
    let client = client()?;
    loop {
        if crate::tray::is_quitting(app) {
            return Err("Desktop client is closing".into());
        }
        if started.elapsed() >= Duration::from_secs(180) {
            return Err(format!(
                "Runtime did not become ready; see {}",
                directory.join("launcher.log").display()
            ));
        }
        // An existing runtime may finish exiting while discovery is polling.
        // Launch at most once here, including the interval before its daemon
        // acquires its lifetime lock.
        if !launched {
            crate::updates::coordination::ensure_available(app, &directory)?;
            let runtime_lock = lock_file(directory.join("daemon.lock"))?;
            if try_lock(&runtime_lock)? {
                FileExt::unlock(&runtime_lock).map_err(|err| err.to_string())?;
                let backend_lock = lock_file(directory.join("runtime.lock"))?;
                if try_lock(&backend_lock)? {
                    FileExt::unlock(&backend_lock).map_err(|err| err.to_string())?;
                    launch(app, &directory)?;
                    launched = true;
                }
            }
        }
        if let Ok(bytes) = std::fs::read(directory.join("runtime.json")) {
            if let Ok(mut runtime) = serde_json::from_slice::<Runtime>(&bytes) {
                if runtime.protocol != 1 || runtime.mode != "shared" {
                    return Err("The existing runtime cannot accept shared clients".into());
                }
                let request = client
                    .post(format!(
                        "http://127.0.0.1:{}/api/runtime/connect",
                        runtime.port
                    ))
                    .header(TOKEN_HEADER, &runtime.token)
                    .json(&payload);
                if let Ok(Ok(response)) =
                    tokio::time::timeout(Duration::from_secs(2), request.send()).await
                {
                    if response.status().is_success()
                        && response
                            .headers()
                            .get("X-QwenPaw-Instance")
                            .and_then(|value| value.to_str().ok())
                            == Some(runtime.instance.as_str())
                    {
                        runtime.client_id = response
                            .headers()
                            .get("X-QwenPaw-Client")
                            .and_then(|value| value.to_str().ok())
                            .ok_or("Missing desktop client identity")?
                            .to_owned();
                        runtime.directory = directory.clone();
                        // Release versions are synced from Python by
                        // sync_tauri_version.mjs during packaging.
                        // Development runs mutable Python source and uses the
                        // Cargo placeholder version, not a packaged release.
                        #[cfg(not(debug_assertions))]
                        {
                            let version = semver::Version::parse(&runtime.version)
                                .map_err(|err| format!("Invalid backend version: {err}"))?;
                            let current = &app.package_info().version;
                            let ordering = crate::updates::compare_pep440(&version, current)
                                .ok_or("Unsupported backend or desktop version")?;
                            match ordering {
                                std::cmp::Ordering::Greater => {
                                    return Err(format!(
                                        "A newer QwenPaw backend ({version}) is already running. \
                                         This desktop is {current}. Open or install the newer desktop version."
                                    ));
                                }
                                std::cmp::Ordering::Less => {
                                    if launched {
                                        return Err(format!(
                                            "The bundled backend ({version}) does not match this desktop ({current}). \
                                             Reinstall QwenPaw and retry."
                                        ));
                                    }
                                    log::info!(
                                        "[backend] replacing runtime {version} with {current}"
                                    );
                                    runtime.stop_locked().await?;
                                    drop(response);
                                    launch(app, &directory)?;
                                    launched = true;
                                    continue;
                                }
                                std::cmp::Ordering::Equal => {}
                            }
                        }
                        log::info!(
                            "[backend] shared runtime {} connected after {}ms (launched={launched})",
                            runtime.version,
                            started.elapsed().as_millis()
                        );
                        return Ok((runtime, response));
                    }
                }
            } else if !launched {
                return Err(
                    "Cannot read the running backend version. Quit the old QwenPaw service and retry."
                        .into(),
                );
            }
        }
        tokio::time::sleep(Duration::from_millis(200)).await;
    }
}

fn launch(app: &tauri::AppHandle, directory: &std::path::Path) -> Result<(), String> {
    let backend = super::command::create(app)?;
    let mut command =
        std::process::Command::new(std::env::current_exe().map_err(|err| err.to_string())?);
    command
        .arg("--agent-host")
        .arg(backend.get_program())
        .args(backend.get_args());
    if let Some(directory) = backend.get_current_dir() {
        command.current_dir(directory);
    }
    for (key, value) in backend.get_envs() {
        if let Some(value) = value {
            command.env(key, value);
        } else {
            command.env_remove(key);
        }
    }
    command.env("QWENPAW_DESKTOP_DAEMON_DIR", directory);
    command.env(
        "QWENPAW_DESKTOP_INSTALLATION_DIR",
        crate::updates::coordination::installation(app)?,
    );
    let log = File::options()
        .create(true)
        .append(true)
        .open(directory.join("launcher.log"))
        .map_err(|err| err.to_string())?;
    command
        .env(
            "QWENPAW_WORKING_DIR",
            directory
                .parent()
                .and_then(|path| path.parent())
                .ok_or("Missing data directory")?,
        )
        .env("QWENPAW_DESKTOP_APP", "1")
        .env("PYTHONUTF8", "1")
        .env("PYTHONIOENCODING", "utf-8")
        .env("PYTHONUNBUFFERED", "1")
        .env("PYTHONFAULTHANDLER", "1")
        .stdin(Stdio::null())
        .stdout(Stdio::from(log.try_clone().map_err(|err| err.to_string())?))
        .stderr(Stdio::from(log));
    #[cfg(unix)]
    {
        use std::os::unix::process::CommandExt;
        unsafe {
            command.pre_exec(|| {
                if libc::setsid() == -1 {
                    return Err(std::io::Error::last_os_error());
                }
                Ok(())
            });
        }
    }
    #[cfg(windows)]
    {
        // Detached console and breakaway prevent the launching shell's job or
        // console teardown from terminating a runtime used by other clients.
        command.creation_flags(0x00000008 | 0x00000200 | 0x01000000);
    }
    let child = command.spawn();
    #[cfg(windows)]
    let child = child.or_else(|error| {
        if error.raw_os_error() != Some(5) {
            return Err(error);
        }
        // Some launchers forbid job breakaway. The daemon can still outlive
        // its window, but remains subject to that launcher's job lifetime.
        log::warn!("[backend] detached launch denied; retrying without job breakaway");
        command.creation_flags(0x00000008 | 0x00000200).spawn()
    });
    let mut child = child.map_err(|err| format!("Cannot launch shared runtime: {err}"))?;
    log::info!("[backend] launched shared runtime pid={}", child.id());
    std::thread::spawn(move || {
        if let Err(err) = child.wait() {
            log::warn!("[backend] could not reap runtime launcher: {err}");
        }
    });
    Ok(())
}

impl Runtime {
    pub(crate) fn read(directory: &std::path::Path) -> Result<Option<Self>, String> {
        if try_lock(&lock_file(directory.join("daemon.lock"))?)?
            && try_lock(&lock_file(directory.join("runtime.lock"))?)?
        {
            return Ok(None);
        }
        let bytes = std::fs::read(directory.join("runtime.json")).map_err(|e| e.to_string())?;
        let mut runtime: Self = serde_json::from_slice(&bytes).map_err(|e| e.to_string())?;
        if runtime.mode != "shared" || runtime.protocol != 1 {
            return Err("The existing runtime cannot coordinate an update".into());
        }
        runtime.directory = directory.to_path_buf();
        Ok(Some(runtime))
    }

    pub(crate) fn uses_directory(&self, directory: &std::path::Path) -> bool {
        self.directory == directory
    }

    pub(crate) async fn check_update_clients(&self, installation: &str) -> Result<(), String> {
        #[derive(Deserialize)]
        struct Client {
            client: String,
            installation: String,
        }
        #[derive(Deserialize)]
        struct Clients {
            clients: Vec<Client>,
        }
        let clients: Clients = client()?
            .get(format!(
                "http://127.0.0.1:{}/api/runtime/clients",
                self.port
            ))
            .header(TOKEN_HEADER, &self.token)
            .header("X-QwenPaw-Client", &self.client_id)
            .timeout(Duration::from_secs(3))
            .send()
            .await
            .map_err(|e| e.to_string())?
            .error_for_status()
            .map_err(|e| e.to_string())?
            .json()
            .await
            .map_err(|e| e.to_string())?;
        if clients
            .clients
            .iter()
            .any(|c| c.client != "desktop" || c.installation != installation)
        {
            return Err(
                "QwenPaw is connected to another app. Disconnect it before updating.".into(),
            );
        }
        Ok(())
    }

    #[cfg(windows)]
    pub(crate) fn mark_update(&self, installation: &std::path::Path) -> Result<(), String> {
        std::fs::write(
            self.directory.join("update-installation"),
            installation.to_string_lossy().as_bytes(),
        )
        .map_err(|e| e.to_string())
    }
}

#[cfg_attr(not(windows), allow(dead_code))]
fn normalize_windows_verbatim_str(raw: &str) -> Option<String> {
    if let Some(rest) = raw.strip_prefix(r"\\?\UNC\") {
        return Some(format!(r"\\{rest}"));
    }
    if let Some(rest) = raw.strip_prefix(r"\\?\") {
        let bytes = rest.as_bytes();
        if bytes.len() >= 3
            && bytes[0].is_ascii_alphabetic()
            && bytes[1] == b':'
            && (bytes[2] == b'\\' || bytes[2] == b'/')
        {
            return Some(rest.to_owned());
        }
    }
    None
}

fn strip_windows_verbatim_prefix(path: PathBuf) -> PathBuf {
    #[cfg(windows)]
    {
        if let Some(normalized) = path.to_str().and_then(normalize_windows_verbatim_str) {
            return PathBuf::from(normalized);
        }
    }
    path
}

#[cfg(test)]
mod tests {
    use super::normalize_windows_verbatim_str;

    #[test]
    fn strips_windows_verbatim_drive_prefix() {
        assert_eq!(
            normalize_windows_verbatim_str(r"\\?\C:\Users\runneradmin\.qwenpaw").as_deref(),
            Some(r"C:\Users\runneradmin\.qwenpaw")
        );
    }

    #[test]
    fn normalizes_windows_verbatim_unc_prefix() {
        assert_eq!(
            normalize_windows_verbatim_str(r"\\?\UNC\server\share\.qwenpaw").as_deref(),
            Some(r"\\server\share\.qwenpaw")
        );
    }

    #[test]
    fn preserves_non_drive_verbatim_and_regular_paths() {
        assert_eq!(
            normalize_windows_verbatim_str(r"\\?\Volume{1234}\.qwenpaw"),
            None
        );
        assert_eq!(
            normalize_windows_verbatim_str(r"C:\Users\runneradmin\.qwenpaw"),
            None
        );
    }
}
