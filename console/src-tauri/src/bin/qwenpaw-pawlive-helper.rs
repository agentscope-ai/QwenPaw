//! AppKit owns the main thread for the helper's lifetime.

#[cfg(target_os = "macos")]
#[path = "../desktop_apps.rs"]
mod desktop_apps;
#[cfg(target_os = "macos")]
#[path = "../desktop_ax.rs"]
mod desktop_ax;
#[cfg(target_os = "macos")]
#[path = "../desktop_keys.rs"]
mod desktop_keys;
#[cfg(target_os = "macos")]
#[path = "../desktop_media/mod.rs"]
mod desktop_media;
#[cfg(target_os = "macos")]
#[path = "../pawlive/mod.rs"]
mod pawlive;

#[cfg(target_os = "macos")]
fn main() {
    let app =
        objc2_app_kit::NSApplication::sharedApplication(objc2::MainThreadMarker::new().unwrap());
    app.finishLaunching();
    std::thread::spawn(|| {
        let status = match pawlive::serve() {
            Ok(()) => 0,
            Err(error) => {
                eprintln!("PawLive helper: {error}");
                1
            }
        };
        std::process::exit(status);
    });
    app.run();
}

#[cfg(not(target_os = "macos"))]
fn main() {
    eprintln!("PawLive requires macOS");
    std::process::exit(2);
}
