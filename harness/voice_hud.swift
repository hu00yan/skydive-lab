// voice-hud: a small non-activating status pill for the voice command loop.
//
// Built and driven by harness/voice_command.py. Reads one JSON object per line
// on stdin and never takes focus (accessory app, non-activating panel,
// ignoresMouseEvents):
//
//   {"state":"listening"}            -> "listening..."
//   {"state":"heard","text":"..."}   -> the transcript
//   {"state":"done","text":"..."}    -> the result, hides itself after 3 s
//   {"state":"error","text":"..."}   -> the reason, hides itself after 4 s
//   {"state":"hide"}                 -> hide now
//
// The panel sits bottom-centre of the main screen. It is shown on whatever
// Space is active and never becomes key or main.

import AppKit
import Foundation

let WIDTH: CGFloat = 460
let HEIGHT: CGFloat = 58

final class HUD {
    let panel: NSPanel
    let label: NSTextField
    var hideWork: DispatchWorkItem?

    init() {
        let screen = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        let frame = NSRect(x: screen.midX - WIDTH / 2, y: screen.minY + 96, width: WIDTH, height: HEIGHT)
        panel = NSPanel(contentRect: frame,
                        styleMask: [.borderless, .nonactivatingPanel],
                        backing: .buffered, defer: false)
        panel.level = .statusBar
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = true
        panel.ignoresMouseEvents = true
        panel.hidesOnDeactivate = false
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .ignoresCycle]
        panel.isReleasedWhenClosed = false

        let blur = NSVisualEffectView(frame: NSRect(x: 0, y: 0, width: WIDTH, height: HEIGHT))
        blur.material = .hudWindow
        blur.blendingMode = .behindWindow
        blur.state = .active
        blur.wantsLayer = true
        blur.layer?.cornerRadius = 14
        blur.layer?.masksToBounds = true

        label = NSTextField(labelWithString: "")
        label.frame = NSRect(x: 18, y: 10, width: WIDTH - 36, height: HEIGHT - 20)
        label.autoresizingMask = [.width, .height]
        label.font = NSFont.systemFont(ofSize: 15, weight: .medium)
        label.textColor = .white
        label.lineBreakMode = .byTruncatingTail
        label.maximumNumberOfLines = 2
        label.alignment = .center

        blur.addSubview(label)
        panel.contentView = blur
    }

    func show(_ text: String, hideAfter: TimeInterval?) {
        hideWork?.cancel()
        hideWork = nil
        label.stringValue = text
        panel.orderFrontRegardless()
        if let delay = hideAfter {
            let work = DispatchWorkItem { [weak self] in self?.panel.orderOut(nil) }
            hideWork = work
            DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: work)
        }
    }

    func hide() {
        hideWork?.cancel()
        hideWork = nil
        panel.orderOut(nil)
    }
}

func handle(_ line: String, _ hud: HUD) {
    guard let data = line.data(using: .utf8),
          let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
          let state = obj["state"] as? String else { return }
    let text = (obj["text"] as? String) ?? ""
    switch state {
    case "listening":
        hud.show("● listening...", hideAfter: nil)
    case "heard":
        hud.show("“\(text)”", hideAfter: nil)
    case "done":
        hud.show("✓ \(text)", hideAfter: 3.0)
    case "error":
        hud.show("⚠︎ \(text)", hideAfter: 4.0)
    case "hide":
        hud.hide()
    default:
        break
    }
}

let app = NSApplication.shared
app.setActivationPolicy(.accessory)

let hud = HUD()

DispatchQueue.global(qos: .userInitiated).async {
    while let line = readLine(strippingNewline: true) {
        let trimmed = line.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty { continue }
        DispatchQueue.main.async { handle(trimmed, hud) }
    }
    DispatchQueue.main.async { hud.hide(); exit(0) }
}

app.run()
