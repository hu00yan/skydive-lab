// skyfall-clip: on-demand ScreenCaptureKit screenshots at four scopes.
//
// One JSON request per line on stdin, one JSON reply per line on stdout:
//
//   {"cmd":"capture","scope":"screen","out":"/tmp/a.png"}
//   {"cmd":"capture","scope":"window","window_id":1234,"out":"/tmp/a.png"}
//   {"cmd":"capture","scope":"app","app":"Finder","out":"/tmp/a.png"}
//   {"cmd":"capture","scope":"region","rect":[100,100,640,480],"out":"/tmp/a.png"}
//   {"cmd":"quit"}
//
// A reply carries the image pixel size, the display-point rect it covers, and
// the two timings inside the helper: capture_ms (SCScreenshotManager call) and
// encode_ms (PNG write). The caller measures the round trip itself.
//
// Compiled once by harness/skyfall_clip.py; kept as a long-lived process so a
// measurement does not pay process start or ScreenCaptureKit warm-up per shot.

import AppKit
import CoreGraphics
import Foundation
import ImageIO
import ScreenCaptureKit
import UniformTypeIdentifiers

let scale = NSScreen.main?.backingScaleFactor ?? 2.0
let displayPoints = NSScreen.main?.frame.size ?? CGSize(width: 0, height: 0)

func emit(_ obj: [String: Any]) {
    let data = try! JSONSerialization.data(withJSONObject: obj, options: [])
    FileHandle.standardOutput.write(data)
    FileHandle.standardOutput.write("\n".data(using: .utf8)!)
}

func savePNG(_ image: CGImage, to path: String) -> Int {
    let url = URL(fileURLWithPath: path)
    try? FileManager.default.createDirectory(at: url.deletingLastPathComponent(),
                                              withIntermediateDirectories: true)
    guard let dest = CGImageDestinationCreateWithURL(
        url as CFURL, UTType.png.identifier as CFString, 1, nil) else { return 0 }
    CGImageDestinationAddImage(dest, image, nil)
    CGImageDestinationFinalize(dest)
    return (try? FileManager.default.attributesOfItem(atPath: path)[.size] as? Int) ?? 0
}

func shareable() async throws -> SCShareableContent {
    try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
}

func pickWindow(_ content: SCShareableContent, app: String) -> SCWindow? {
    let wanted = app.lowercased()
    let wins = content.windows.filter { w in
        let owner = (w.owningApplication?.applicationName ?? "").lowercased()
        return owner == wanted || owner.contains(wanted)
    }.filter { $0.frame.width > 1 && $0.frame.height > 1 }
    return wins.max(by: { ($0.frame.width * $0.frame.height) < ($1.frame.width * $1.frame.height) })
}

func capture(_ req: [String: Any]) async throws -> [String: Any] {
    let scope = req["scope"] as? String ?? "screen"
    let out = req["out"] as? String ?? "/tmp/skyfall-clip.png"
    let content = try await shareable()
    guard let display = content.displays.first else {
        throw NSError(domain: "skyfall-clip", code: 1,
                      userInfo: [NSLocalizedDescriptionKey: "no display"])
    }
    var filter: SCContentFilter
    let config = SCStreamConfiguration()
    config.showsCursor = false
    config.capturesAudio = false
    var rect = [0, 0, Int(displayPoints.width), Int(displayPoints.height)]

    switch scope {
    case "window", "app":
        var window: SCWindow?
        if scope == "window" {
            let id = UInt32(req["window_id"] as? Int ?? -1)
            window = content.windows.first(where: { $0.windowID == id })
        } else {
            window = pickWindow(content, app: req["app"] as? String ?? "")
        }
        guard let win = window else {
            throw NSError(domain: "skyfall-clip", code: 2,
                          userInfo: [NSLocalizedDescriptionKey: "window not found"])
        }
        filter = SCContentFilter(desktopIndependentWindow: win)
        let f = win.frame
        rect = [Int(round(f.origin.x)), Int(round(displayPoints.height - f.origin.y - f.height)),
                Int(round(f.width)), Int(round(f.height))]
        config.width = Int(round(f.width * scale))
        config.height = Int(round(f.height * scale))
    case "region":
        filter = SCContentFilter(display: display, excludingWindows: [])
        let r = req["rect"] as? [Int] ?? rect
        let x = CGFloat(r[0]), y = CGFloat(r[1]), w = CGFloat(r[2]), h = CGFloat(r[3])
        // SCStreamConfiguration.sourceRect is top-left origin in display points
        // for the main display; it is applied after the display filter.
        config.sourceRect = CGRect(x: x, y: y, width: w, height: h)
        config.width = Int(round(w * scale))
        config.height = Int(round(h * scale))
        rect = [r[0], r[1], r[2], r[3]]
    default:
        filter = SCContentFilter(display: display, excludingWindows: [])
        config.width = Int(round(CGFloat(display.width) * scale))
        config.height = Int(round(CGFloat(display.height) * scale))
        rect = [0, 0, Int(round(displayPoints.width)), Int(round(displayPoints.height))]
    }

    let t0 = DispatchTime.now()
    let image = try await SCScreenshotManager.captureImage(contentFilter: filter,
                                                          configuration: config)
    let captureMs = Double(DispatchTime.now().uptimeNanoseconds - t0.uptimeNanoseconds) / 1e6
    let t1 = DispatchTime.now()
    let bytes = savePNG(image, to: out)
    let encodeMs = Double(DispatchTime.now().uptimeNanoseconds - t1.uptimeNanoseconds) / 1e6
    return ["ok": true, "scope": scope, "out": out,
            "width": image.width, "height": image.height,
            "rect": rect, "scale": scale,
            "capture_ms": captureMs, "encode_ms": encodeMs, "bytes": bytes]
}

while let line = readLine() {
    guard let data = line.data(using: .utf8),
          let req = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else {
        emit(["ok": false, "error": "bad request"])
        continue
    }
    if (req["cmd"] as? String) == "quit" { break }
    let sem = DispatchSemaphore(value: 0)
    Task {
        do {
            let reply = try await capture(req)
            emit(reply)
        } catch {
            emit(["ok": false, "error": "\(error)", "scope": req["scope"] ?? ""])
        }
        sem.signal()
    }
    sem.wait()
}
