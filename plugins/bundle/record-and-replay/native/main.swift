import AppKit
import Darwin

@_silgen_name("qwenpaw_recorder_serve")
private func serveRecordingRequests() -> Int32

let app = NSApplication.shared
app.setActivationPolicy(.accessory)
app.finishLaunching()
DispatchQueue.global(qos: .userInitiated).async {
    exit(serveRecordingRequests())
}
app.run()
