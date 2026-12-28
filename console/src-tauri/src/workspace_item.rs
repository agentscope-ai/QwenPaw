//! Tauri commands that hand a workspace file to the operating system.
//!
//! The renderer never supplies a filesystem path. It names a file relative to
//! a workspace root, and the local backend applies its containment checks and
//! returns the resolved location.

use std::{collections::HashMap, path::PathBuf};

use reqwest::Url;
use serde::Deserialize;

use crate::external_link::fetch_from_local_resolver;

const LOCAL_FILE_PATH: &str = "/api/workspace/local-file";
/// Error code the console maps to a "show it in the folder instead" message.
const LAUNCHABLE_FILE_ERROR: &str = "launchable_file";

#[derive(Debug, Deserialize)]
struct LocalFileResponse {
    uri: String,
    launchable: bool,
}

/// Open a workspace file with the application the OS associates with it.
#[tauri::command]
pub(crate) async fn open_workspace_item(
    url: String,
    headers: Option<HashMap<String, String>>,
) -> Result<(), String> {
    let path = openable_path(resolve_local_file(&url, headers).await?)?;
    // Wait for the launcher on the blocking pool so Unix reaps the child.
    run_blocking(move || open::that(path).map_err(Into::into)).await
}

/// Select a workspace file in Finder, Explorer, or the Linux file manager.
#[tauri::command]
pub(crate) async fn reveal_workspace_item(
    url: String,
    headers: Option<HashMap<String, String>>,
) -> Result<(), String> {
    let path = local_path(&resolve_local_file(&url, headers).await?.uri)?;
    run_blocking(move || tauri_plugin_opener::reveal_item_in_dir(path)).await
}

async fn resolve_local_file(
    url: &str,
    headers: Option<HashMap<String, String>>,
) -> Result<LocalFileResponse, String> {
    fetch_from_local_resolver(url, LOCAL_FILE_PATH, headers).await
}

/// The OS handoff can wait on D-Bus or COM, so keep it off the async runtime.
async fn run_blocking(
    action: impl FnOnce() -> Result<(), tauri_plugin_opener::Error> + Send + 'static,
) -> Result<(), String> {
    tauri::async_runtime::spawn_blocking(action)
        .await
        .map_err(|err| format!("workspace file action failed: {err}"))?
        .map_err(|err| {
            log::warn!("[workspace-item] OS handoff failed: {err}");
            err.to_string()
        })
}

/// Opening a program would run it, so only documents get past this point.
fn openable_path(file: LocalFileResponse) -> Result<PathBuf, String> {
    if file.launchable {
        return Err(LAUNCHABLE_FILE_ERROR.into());
    }
    local_path(&file.uri)
}

fn local_path(uri: &str) -> Result<PathBuf, String> {
    let parsed = Url::parse(uri).map_err(|err| format!("invalid workspace file URI: {err}"))?;
    if parsed.scheme() != "file" {
        return Err("workspace file URI protocol is not supported".into());
    }
    parsed
        .to_file_path()
        .map_err(|()| "workspace file URI is not a local path".into())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{
        io::{Read, Write},
        net::TcpListener,
    };

    #[cfg(windows)]
    const REPORT: (&str, &str) = (
        "file:///C:/work/%E6%8A%A5%E5%91%8A%20%231.docx",
        "C:\\work\\报告 #1.docx",
    );
    #[cfg(not(windows))]
    const REPORT: (&str, &str) = (
        "file:///work/%E6%8A%A5%E5%91%8A%20%231.docx",
        "/work/报告 #1.docx",
    );

    fn file(uri: &str, launchable: bool) -> LocalFileResponse {
        LocalFileResponse {
            uri: uri.into(),
            launchable,
        }
    }

    /// Serve one canned response and return the URL plus the received request.
    fn serve_once(status: &'static str, body: String) -> (String, std::thread::JoinHandle<String>) {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let url = format!(
            "http://{}{LOCAL_FILE_PATH}?path=a.docx&root=project",
            listener.local_addr().unwrap()
        );
        let server = std::thread::spawn(move || {
            let (mut stream, _) = listener.accept().unwrap();
            let mut request = Vec::new();
            let mut chunk = [0; 1024];
            while !request.windows(4).any(|part| part == b"\r\n\r\n") {
                let read = stream.read(&mut chunk).unwrap();
                assert!(read > 0, "client closed before sending its headers");
                request.extend_from_slice(&chunk[..read]);
            }
            write!(
                stream,
                "HTTP/1.1 {status}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
                body.len()
            )
            .unwrap();
            String::from_utf8(request).unwrap()
        });
        (url, server)
    }

    #[test]
    fn decodes_the_file_uri_to_a_native_path() {
        assert_eq!(local_path(REPORT.0).unwrap(), PathBuf::from(REPORT.1));
        assert_eq!(
            openable_path(file(REPORT.0, false)).unwrap(),
            PathBuf::from(REPORT.1)
        );
    }

    #[test]
    fn refuses_to_open_a_launchable_file() {
        assert_eq!(
            openable_path(file(REPORT.0, true)).unwrap_err(),
            LAUNCHABLE_FILE_ERROR
        );
    }

    #[test]
    fn rejects_non_file_uris() {
        assert!(local_path("https://example.com/a.docx").is_err());
        assert!(local_path("/work/a.docx").is_err());
    }

    #[test]
    fn resolves_through_the_local_backend_with_the_request_headers() {
        let body = serde_json::json!({"uri": REPORT.0, "launchable": false}).to_string();
        let (url, server) = serve_once("200 OK", body);
        let headers = HashMap::from([("X-Chat-Id".to_string(), "chat-1".to_string())]);

        let resolved =
            tauri::async_runtime::block_on(resolve_local_file(&url, Some(headers))).unwrap();

        assert_eq!(resolved.uri, REPORT.0);
        assert!(!resolved.launchable);
        let request = server.join().unwrap().to_ascii_lowercase();
        assert!(request.contains("x-chat-id: chat-1"));
    }

    #[test]
    fn reports_a_path_the_backend_rejects() {
        let (url, server) = serve_once("400 Bad Request", "{}".into());
        let error = tauri::async_runtime::block_on(resolve_local_file(&url, None)).unwrap_err();
        server.join().unwrap();
        assert!(error.contains("400"));
    }

    #[test]
    fn rejects_other_hosts_and_endpoints() {
        for url in [
            "http://example.com/api/workspace/local-file?path=a.docx",
            "https://127.0.0.1/api/workspace/local-file?path=a.docx",
            "http://127.0.0.1:1/api/workspace/html-file-uri?path=a.html",
            "file:///api/workspace/local-file",
        ] {
            let error = tauri::async_runtime::block_on(resolve_local_file(url, None)).unwrap_err();
            assert!(!error.contains("request failed"), "{url}: {error}");
        }
    }
}
