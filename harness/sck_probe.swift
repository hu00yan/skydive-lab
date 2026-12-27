// sck_probe: ScreenCaptureKit shareable-content listing and single-shot
// capture by display or window, for measuring what SCK sees on this host.
// Built and driven by harness/vdisplay.py.
//
//   sck_probe list
//   sck_probe display <cg_display_id> <out.png>
//   sck_probe window <cg_window_id> <out.png>
//
// Prints one JSON line per call. Exit 0 ok, 2 usage/not found, 3 capture error.

import AppKit
import CoreGraphics
import Foundation
import ImageIO
import ScreenCaptureKit
import UniformTypeIdentifiers

func emit(_ obj: [String: Any]) {
    guard let data = try? JSONSerialization.data(withJSONObject: obj, options: []),
          let line = String(data: data, encoding: .utf8) else { return }
    FileHandle.standardOutput.write((line + "\n").data(using: .utf8)!)
    fflush(stdout)
}

func shareable() -> SCShareableContent? {
    let sem = DispatchSemaphore(value: 0)
    var result: SCShareableContent?
    var err: Error?
    SCShareableContent.getExcludingDesktopWindows(false, onScreenWindowsOnly: false) { c, e in
        result = c
        err = e
        sem.signal()
    }
    if sem.wait(timeout: .now() + 15) == .timedOut {
        emit(["event": "error", "message": "shareable content timeout"])
        return nil
    }
    if let e = err {
        emit(["event": "error", "message": "shareable content error: \(e)"])
        return nil
    }
    return result
}

func writePNG(_ image: CGImage, to path: String) -> Bool {
    let url = URL(fileURLWithPath: path) as CFURL
    guard let dest = CGImageDestinationCreateWithURL(url, UTType.png.identifier as CFString, 1, nil) else {
        return false
    }
    CGImageDestinationAddImage(dest, image, nil)
    return CGImageDestinationFinalize(dest)
}

func capture(_ filter: SCContentFilter, _ cfg: SCStreamConfiguration, _ out: String,
             _ info: [String: Any]) {
    let sem = DispatchSemaphore(value: 0)
    var got: CGImage?
    var err: Error?
    SCScreenshotManager.captureImage(contentFilter: filter, configuration: cfg) { img, e in
        got = img
        err = e
        sem.signal()
    }
    if sem.wait(timeout: .now() + 20) == .timedOut {
        emit(["event": "error", "message": "capture timeout"])
        exit(3)
    }
    if let e = err, got == nil {
        emit(["event": "error", "message": "capture error: \(e)"])
        exit(3)
    }
    guard let img = got else {
        emit(["event": "error", "message": "capture returned no image"])
        exit(3)
    }
    let ok = writePNG(img, to: out)
    var d = info
    d["event"] = "captured"
    d["path"] = out
    d["pixel_w"] = img.width
    d["pixel_h"] = img.height
    d["wrote"] = ok
    emit(d)
    exit(ok ? 0 : 3)
}

// A window filter (desktopIndependentWindow) reaches into CGS, which refuses to
// answer before the connection is initialized; touching NSApplication does that
// from a command-line tool without showing anything.
let app = NSApplication.shared
app.setActivationPolicy(.prohibited)

let args = CommandLine.arguments
guard args.count >= 2 else {
    emit(["event": "error", "message": "usage: sck_probe list|display|window"])
    exit(2)
}

if args[1] == "list" {
    guard let c = shareable() else { exit(2) }
    let displays: [[String: Any]] = c.displays.map { d in
        ["display_id": d.displayID, "width": d.width, "height": d.height,
         "frame_x": d.frame.origin.x, "frame_y": d.frame.origin.y,
         "frame_w": d.frame.size.width, "frame_h": d.frame.size.height]
    }
    let windows: [[String: Any]] = c.windows.map { w in
        ["window_id": w.windowID, "title": w.title ?? "", "application": w.owningApplication?.applicationName ?? "",
         "pid": w.owningApplication?.processID ?? 0, "layer": w.windowLayer,
         "frame_x": w.frame.origin.x, "frame_y": w.frame.origin.y,
         "frame_w": w.frame.size.width, "frame_h": w.frame.size.height, "on_screen": w.isOnScreen]
    }
    emit(["event": "list", "displays": displays, "windows": windows])
    exit(0)
}

if args.count >= 4 && args[1] == "display" {
    let wanted = CGDirectDisplayID(UInt32(args[2]) ?? 0)
    let out = args[3]
    guard let c = shareable() else { exit(2) }
    guard let d = c.displays.first(where: { $0.displayID == wanted }) else {
        emit(["event": "error", "message": "display \(wanted) not in SCShareableContent",
              "ids": c.displays.map { $0.displayID }])
        exit(2)
    }
    let filter = SCContentFilter(display: d, excludingWindows: [])
    let cfg = SCStreamConfiguration()
    let scale = Double(filter.pointPixelScale)
    cfg.width = Int((Double(d.width) * scale).rounded())
    cfg.height = Int((Double(d.height) * scale).rounded())
    cfg.showsCursor = false
    cfg.capturesAudio = false
    capture(filter, cfg, out, ["kind": "display", "display_id": d.displayID, "scale": scale])
}

if args.count >= 4 && args[1] == "window" {
    let wanted = CGWindowID(UInt32(args[2]) ?? 0)
    let out = args[3]
    guard let c = shareable() else { exit(2) }
    guard let w = c.windows.first(where: { $0.windowID == wanted }) else {
        emit(["event": "error", "message": "window \(wanted) not in SCShareableContent"])
        exit(2)
    }
    let filter = SCContentFilter(desktopIndependentWindow: w)
    let cfg = SCStreamConfiguration()
    let scale = Double(filter.pointPixelScale)
    cfg.width = max(1, Int((w.frame.width * scale).rounded()))
    cfg.height = max(1, Int((w.frame.height * scale).rounded()))
    cfg.showsCursor = false
    cfg.capturesAudio = false
    capture(filter, cfg, out, ["kind": "window", "window_id": w.windowID, "scale": scale,
                               "title": w.title ?? "", "application": w.owningApplication?.applicationName ?? ""])
}

emit(["event": "error", "message": "usage: sck_probe list|display|window"])
exit(2)
