import AppKit

private final class Canvas: NSView {
    var clicks = 0
    var downs = 0
    var ups = 0
    var slider = 80
    var row = 0
    var column = 0
    var scrollEvents = 0
    var onScroll: (() -> Void)?
    var hovered = false
    var shiftClicks = 0
    var text = ""
    var submits = 0
    var keyDowns = 0
    var keyUps = 0
    var dragging = false
    var tracking: NSTrackingArea?
    let output: URL?

    init(frame: NSRect, name: String) {
        output = ProcessInfo.processInfo.environment["PAWLIVE_FIXTURE_STATE_DIR"]
            .map { URL(fileURLWithPath: $0).appendingPathComponent("\(name).json") }
        super.init(frame: frame)
        setAccessibilityElement(false)
        updateRecord(windowNumber: 0, x: 0, y: 0)
    }

    required init?(coder: NSCoder) { fatalError("programmatic fixture") }
    override var isFlipped: Bool { true }
    override var acceptsFirstResponder: Bool { true }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }

    override func updateTrackingAreas() {
        if let tracking { removeTrackingArea(tracking) }
        let area = NSTrackingArea(rect: bounds, options: [.activeAlways, .mouseMoved], owner: self)
        addTrackingArea(area)
        tracking = area
        super.updateTrackingAreas()
    }

    override func draw(_ dirtyRect: NSRect) {
        NSColor.controlBackgroundColor.setFill()
        bounds.fill()
        NSColor.systemBlue.setFill()
        CGRect(x: 5, y: 10, width: 105, height: 32).fill()
        let style: [NSAttributedString.Key: Any] = [
            .foregroundColor: NSColor.labelColor, .font: NSFont.systemFont(ofSize: 14),
        ]
        "点击 \(clicks)".draw(at: CGPoint(x: 18, y: 18), withAttributes: style)
        NSColor.systemGray.setFill()
        CGRect(x: 132, y: 24, width: 108, height: 4).fill()
        NSColor.systemOrange.setFill()
        CGRect(x: 127 + slider, y: 17, width: 10, height: 18).fill()
        "值 \(slider)".draw(at: CGPoint(x: 133, y: 43), withAttributes: style)
        for i in 0..<3 {
            "第 \(row+i) 行 · 第 \(column) 列".draw(at: CGPoint(x: 254, y: 8 + 21*i), withAttributes: style)
        }
    }

    private func note(_ event: NSEvent) {
        needsDisplay = true
        updateRecord(windowNumber: event.windowNumber,
                     x: event.locationInWindow.x, y: event.locationInWindow.y)
    }

    private func updateRecord(windowNumber: Int, x: CGFloat, y: CGFloat) {
        guard let output else { return }
        let data: [String: Any] = ["clicks": clicks, "downs": downs, "ups": ups, "slider": slider,
            "row": row, "column": column, "hovered": hovered, "window": windowNumber,
            "x": x, "y": y, "shiftClicks": shiftClicks, "text": text,
            "submits": submits, "keyDowns": keyDowns, "keyUps": keyUps]
        if let bytes = try? JSONSerialization.data(withJSONObject: data) {
            try? bytes.write(to: output, options: .atomic)
        }
    }

    override func mouseMoved(with event: NSEvent) {
        hovered = true
        note(event)
    }
    override func mouseDown(with event: NSEvent) {
        let point = convert(event.locationInWindow, from: nil)
        downs += 1
        dragging = point.x >= 120 && point.x < 246
        if point.x < 110 {
            clicks += 1
            if event.modifierFlags.contains(.shift) { shiftClicks += 1 }
            window?.makeFirstResponder(self)
        }
        note(event)
    }
    override func mouseDragged(with event: NSEvent) {
        if dragging {
            slider = Int(max(0, min(100, convert(event.locationInWindow, from: nil).x - 132)))
            note(event)
        }
    }
    override func mouseUp(with event: NSEvent) {
        ups += 1
        dragging = false
        note(event)
    }
    override func keyDown(with event: NSEvent) {
        keyDowns += 1
        if event.keyCode == 36 {
            submits += 1
        } else if let characters = event.characters {
            text += characters
        }
        note(event)
    }

    override func keyUp(with event: NSEvent) {
        keyUps += 1
        note(event)
    }

    override func scrollWheel(with event: NSEvent) {
        row = max(0, row - Int(event.scrollingDeltaY))
        column = max(0, column - Int(event.scrollingDeltaX))
        scrollEvents += 1
        note(event)
        onScroll?()
    }
}

private final class Fixture: NSObject {
    private let label = NSTextField(labelWithString: "0")
    private var observation: Timer?

    func makeWindow(_ title: String, x: CGFloat) -> NSWindow {
        let rect = NSRect(x: x, y: 320, width: 420, height: 280)
        let window = NSWindow(
            contentRect: rect, styleMask: [.titled, .closable],
            backing: .buffered, defer: false
        )
        window.title = title
        window.isReleasedWhenClosed = false
        window.acceptsMouseMovedEvents = true

        let field = NSTextField(frame: NSRect(x: 25, y: 225, width: 370, height: 30))
        field.setAccessibilityLabel("正文")
        window.contentView?.addSubview(field)

        let button = NSButton(title: "加一", target: self, action: #selector(increment))
        button.frame = NSRect(x: 25, y: 170, width: 96, height: 32)
        window.contentView?.addSubview(button)

        label.frame = NSRect(x: 130, y: 174, width: 40, height: 24)
        label.setAccessibilityLabel("计数")
        window.contentView?.addSubview(label)

        let slider = NSSlider(value: 70, minValue: 10, maxValue: 100, target: nil, action: nil)
        slider.frame = NSRect(x: 181, y: 178, width: 192, height: 20)
        slider.setAccessibilityLabel("亮度")
        window.contentView?.addSubview(slider)

        let popup = NSPopUpButton(frame: NSRect(x: 25, y: 126, width: 165, height: 25))
        popup.setAccessibilityLabel("样式")
        popup.addItems(withTitles: ["样式 A", "样式 B"])
        window.contentView?.addSubview(popup)
        window.contentView?.addSubview(Canvas(frame: NSRect(x: 25, y: 21, width: 365, height: 91), name: title))
        if let directory = ProcessInfo.processInfo.environment["PAWLIVE_FIXTURE_STATE_DIR"] {
            let output = URL(fileURLWithPath: directory).appendingPathComponent("\(title)-controls.json")
            var last = Data()
            var becameActive = 0
            var wasActive = NSApp.isActive
            let sample = { (_: Timer?) in
                if NSApp.isActive && !wasActive { becameActive += 1 }
                wasActive = NSApp.isActive
                let record: [String: Any] = ["text": field.stringValue, "slider": slider.doubleValue,
                                             "option": popup.indexOfSelectedItem, "becameActive": becameActive]
                if let data = try? JSONSerialization.data(withJSONObject: record, options: .sortedKeys), data != last {
                    try? data.write(to: output, options: .atomic)
                    last = data
                }
            }
            sample(nil)
            observation = Timer.scheduledTimer(withTimeInterval: 0.05, repeats: true, block: sample)
        }

        window.orderFront(nil)
        return window
    }

    @objc private func increment() {
        label.stringValue = String(label.integerValue + 1)
    }
}

private final class LocalFixture: NSObject, NSTabViewDelegate {
    let window: NSWindow
    private let tabs: NSTabView
    private let output: URL
    private var scrollViews: [NSScrollView] = []
    private var canvases: [Canvas] = []
    private var becameActive = 0

    init(_ title: String, x: CGFloat, useAX: Bool, directory: String) {
        output = URL(fileURLWithPath: directory).appendingPathComponent("\(title)-local.json")
        let rect = NSRect(x: x, y: 320, width: 420, height: 300)
        window = NSWindow(contentRect: rect, styleMask: [.titled, .closable],
                          backing: .buffered, defer: false)
        let content = window.contentView!
        tabs = NSTabView(frame: content.bounds.insetBy(dx: 8, dy: 8))
        super.init()
        window.title = title
        window.isReleasedWhenClosed = false
        content.addSubview(tabs)

        for index in 1...3 {
            let item = NSTabViewItem(identifier: index)
            item.label = "Tab \(index)"
            if useAX {
                let scroll = NSScrollView(frame: tabs.contentRect)
                let document = NSTextView(frame: NSRect(x: 0, y: 0, width: 350, height: 5200))
                document.string = (1...240).map { "Document line \($0)" }.joined(separator: "\n")
                document.isEditable = false
                scroll.documentView = document
                scroll.hasVerticalScroller = true
                scroll.scrollerStyle = .legacy
                scroll.contentView.postsBoundsChangedNotifications = true
                NotificationCenter.default.addObserver(
                    self, selector: #selector(scrollChanged),
                    name: NSView.boundsDidChangeNotification, object: scroll.contentView
                )
                scrollViews.append(scroll)
                item.view = scroll
            } else {
                let canvas = Canvas(frame: tabs.contentRect, name: "\(title)-tab\(index)")
                canvas.onScroll = { [weak self] in self?.record() }
                canvases.append(canvas)
                item.view = canvas
            }
            tabs.addTabViewItem(item)
        }
        NotificationCenter.default.addObserver(
            self, selector: #selector(activated), name: NSApplication.didBecomeActiveNotification,
            object: nil
        )
        tabs.delegate = self
        window.orderFront(nil)
        record()
    }

    func tabView(_ tabView: NSTabView, didSelect tabViewItem: NSTabViewItem?) { record() }

    @objc private func activated() { becameActive += 1; record() }
    @objc private func scrollChanged() { record() }

    private func record() {
        guard let selected = tabs.selectedTabViewItem else { return }
        let index = tabs.indexOfTabViewItem(selected)
        let row = canvases.isEmpty ? Int(scrollViews[index].contentView.bounds.origin.y) : canvases[index].row
        let column = canvases.isEmpty ? 0 : canvases[index].column
        let data = ["selectedTab": index + 1, "row": row, "column": column,
                    "scrollEvents": canvases.reduce(0) { $0 + $1.scrollEvents },
                    "becameActive": becameActive, "window": window.windowNumber]
        if let bytes = try? JSONSerialization.data(withJSONObject: data) {
            try? bytes.write(to: output, options: .atomic)
        }
    }
}

let app = NSApplication.shared
app.setActivationPolicy(.accessory)
let env = ProcessInfo.processInfo.environment
if env["PAWLIVE_FIXTURE_LAYOUT"] == "local", let directory = env["PAWLIVE_FIXTURE_STATE_DIR"] {
    let a = LocalFixture("PawLive A", x: 80, useAX: true, directory: directory)
    let b = LocalFixture("PawLive B", x: 525, useAX: false, directory: directory)
    a.window.makeKey()
    withExtendedLifetime((a, b)) { app.run() }
} else {
    let fixtureA = Fixture()
    let fixtureB = Fixture()
    let windowB = fixtureB.makeWindow("PawLive B", x: 525)
    let windowA = fixtureA.makeWindow("PawLive A", x: 80)
    windowA.makeKey()
    withExtendedLifetime((fixtureA, fixtureB, windowA, windowB)) { app.run() }
}
