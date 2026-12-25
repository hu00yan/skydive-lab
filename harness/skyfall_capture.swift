// skyfall-capture: ScreenCaptureKit frame grabber + tile change detector.
//
// Emits one JSON line per frame (timings), one per detected change event
// (timestamped), and a final stats line with process CPU time. Built and
// driven by harness/skyfall_capture.py; the probe window is only for
// experiments/capture_bench.py (a borderless window toggling black/white).

import AppKit
import CoreGraphics
import CoreMedia
import CoreVideo
import Darwin
import Foundation
import ScreenCaptureKit

// MARK: - JSON output

let outLock = NSLock()

func emit(_ obj: [String: Any]) {
    guard let data = try? JSONSerialization.data(withJSONObject: obj, options: []),
          let line = String(data: data, encoding: .utf8) else { return }
    outLock.lock()
    FileHandle.standardOutput.write((line + "\n").data(using: .utf8)!)
    outLock.unlock()
}

let startUptimeNs = DispatchTime.now().uptimeNanoseconds

func uptimeSec() -> Double {
    return Double(DispatchTime.now().uptimeNanoseconds) / 1e9
}

func wallSec() -> Double {
    return Date().timeIntervalSince1970
}

// MARK: - Options

struct Options {
    var fps: Double = 60
    var tile: Int = 32
    var threshold: Int = 12
    var minRatio: Double = 0.0
    var probeMs: Int = 0
    var probeW: Int = 480
    var probeH: Int = 320
    var maxSeconds: Double = 0
    var windowQuery: String? = nil
    var framesLog: Bool = true
    var region: [Int]? = nil
}

func parseOptions() -> Options {
    var o = Options()
    let args = CommandLine.arguments
    var i = 1
    while i < args.count {
        let a = args[i]
        func next() -> String? {
            if i + 1 < args.count {
                i += 1
                return args[i]
            }
            return nil
        }
        switch a {
        case "--fps": if let v = next(), let d = Double(v) { o.fps = d }
        case "--tile": if let v = next(), let n = Int(v) { o.tile = n }
        case "--threshold": if let v = next(), let n = Int(v) { o.threshold = n }
        case "--min-ratio": if let v = next(), let d = Double(v) { o.minRatio = d }
        case "--probe-ms": if let v = next(), let n = Int(v) { o.probeMs = n }
        case "--probe-w": if let v = next(), let n = Int(v) { o.probeW = n }
        case "--probe-h": if let v = next(), let n = Int(v) { o.probeH = n }
        case "--max-seconds": if let v = next(), let d = Double(v) { o.maxSeconds = d }
        case "--window": o.windowQuery = next()
        case "--no-frames": o.framesLog = false
        case "--region":
            if let v = next() {
                let parts = v.split(separator: ",").compactMap { Int($0) }
                if parts.count == 4 { o.region = parts }
            }
        default: break
        }
        i += 1
    }
    return o
}

// MARK: - Tile diff

final class TileDiff {
    let tile: Int
    let threshold: Int
    let minRatio: Double
    let cols: Int
    let rows: Int
    let totalTiles: Int
    let rx: Int
    let ry: Int
    let rw: Int
    let rh: Int
    private var prev: [Int]
    private var hasPrev = false

    init(width: Int, height: Int, tile: Int, threshold: Int, minRatio: Double, region: [Int]? = nil) {
        self.tile = tile
        self.threshold = threshold
        self.minRatio = minRatio
        var x0 = 0, y0 = 0, w = width, h = height
        if let r = region, r.count == 4 {
            x0 = max(0, min(r[0], width - 1))
            y0 = max(0, min(r[1], height - 1))
            w = max(1, min(r[2], width - x0))
            h = max(1, min(r[3], height - y0))
        }
        self.rx = x0
        self.ry = y0
        self.rw = w
        self.rh = h
        self.cols = (w + tile - 1) / tile
        self.rows = (h + tile - 1) / tile
        self.totalTiles = self.cols * self.rows
        self.prev = [Int](repeating: 0, count: self.totalTiles)
    }

    // Computes the sparse-grid luma mean per tile straight out of BGRA memory.
    private func grid(base: UnsafeRawPointer, bytesPerRow: Int, width: Int, height: Int) -> [Int] {
        var out = [Int](repeating: 0, count: totalTiles)
        let step = max(tile / 8, 1)
        for ty in 0..<rows {
            let y0 = ry + ty * tile
            let y1 = min(y0 + tile, ry + rh)
            for tx in 0..<cols {
                let x0 = rx + tx * tile
                let x1 = min(x0 + tile, rx + rw)
                var total = 0
                var count = 0
                var y = y0
                while y < y1 {
                    let row = base.advanced(by: y * bytesPerRow)
                    var x = x0
                    while x < x1 {
                        let p = row.advanced(by: x * 4)
                        let b = Int(p.load(fromByteOffset: 0, as: UInt8.self))
                        let g = Int(p.load(fromByteOffset: 1, as: UInt8.self))
                        let r = Int(p.load(fromByteOffset: 2, as: UInt8.self))
                        total += (r * 77 + g * 150 + b * 29) >> 8
                        count += 1
                        x += step
                    }
                    y += step
                }
                out[ty * cols + tx] = count > 0 ? total / count : 0
            }
        }
        return out
    }

    struct Result {
        let changed: Int
        let ratio: Double
        let bbox: [Int]?
        let first: Bool
    }

    func step(base: UnsafeRawPointer, bytesPerRow: Int, width: Int, height: Int) -> Result {
        let g = grid(base: base, bytesPerRow: bytesPerRow, width: width, height: height)
        if !hasPrev {
            prev = g
            hasPrev = true
            return Result(changed: 0, ratio: 0.0, bbox: nil, first: true)
        }
        var changed = 0
        var bx0 = cols, by0 = rows, bx1 = -1, by1 = -1
        prev.withUnsafeBufferPointer { p in
            g.withUnsafeBufferPointer { c in
                for ty in 0..<rows {
                    let rowBase = ty * cols
                    for tx in 0..<cols {
                        let i = rowBase + tx
                        let d = c[i] - p[i]
                        if (d >= threshold) || (d <= -threshold) {
                            changed += 1
                            if tx < bx0 { bx0 = tx }
                            if tx > bx1 { bx1 = tx }
                            if ty < by0 { by0 = ty }
                            if ty > by1 { by1 = ty }
                        }
                    }
                }
            }
        }
        var bbox: [Int]? = nil
        if changed > 0 {
            let x0 = rx + bx0 * tile
            let y0 = ry + by0 * tile
            let x1 = min(rx + (bx1 + 1) * tile, rx + rw)
            let y1 = min(ry + (by1 + 1) * tile, ry + rh)
            bbox = [x0, y0, x1, y1]
        }
        let ratio = Double(changed) / Double(totalTiles)
        prev = g
        return Result(changed: changed, ratio: ratio, bbox: bbox, first: false)
    }
}

// MARK: - SCStream output

final class FrameSink: NSObject, SCStreamOutput {
    let diff: TileDiff
    let framesLog: Bool
    var seq = 0
    var events = 0
    private let minRatio: Double

    init(diff: TileDiff, framesLog: Bool, minRatio: Double) {
        self.diff = diff
        self.framesLog = framesLog
        self.minRatio = minRatio
    }

    func stream(_ stream: SCStream, didOutputSampleBuffer sampleBuffer: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .screen else { return }
        let cbEntry = uptimeSec()
        guard let pb = CMSampleBufferGetImageBuffer(sampleBuffer) else { return }

        var statusRaw = SCFrameStatus.complete.rawValue
        if let arr = CMSampleBufferGetSampleAttachmentsArray(sampleBuffer, createIfNecessary: false) as? [[SCStreamFrameInfo: Any]],
           let first = arr.first,
           let s = first[.status] as? Int {
            statusRaw = s
        }
        let status = SCFrameStatus(rawValue: statusRaw)

        let pts = CMSampleBufferGetPresentationTimeStamp(sampleBuffer)
        let ptsSec = CMTimeGetSeconds(pts)
        let nowForPts = uptimeSec()
        let ptsComparable = ptsSec.isFinite && ptsSec > 0 && abs(nowForPts - ptsSec) < 3600.0

        if status != .complete {
            if framesLog {
                seq += 1
                emit(["type": "f", "seq": seq, "idle": true, "status": status?.rawValue ?? statusRaw,
                      "capture_ms": 0.0, "diff_ms": 0.0, "changed": 0, "ratio": 0.0])
            }
            return
        }

        CVPixelBufferLockBaseAddress(pb, .readOnly)
        defer { CVPixelBufferUnlockBaseAddress(pb, .readOnly) }
        guard let base = CVPixelBufferGetBaseAddress(pb) else { return }
        let bpr = CVPixelBufferGetBytesPerRow(pb)
        let w = CVPixelBufferGetWidth(pb)
        let h = CVPixelBufferGetHeight(pb)
        let tPix1 = uptimeSec()

        let tDiff0 = uptimeSec()
        let r = diff.step(base: base, bytesPerRow: bpr, width: w, height: h)
        let tDiff1 = uptimeSec()

        seq += 1
        let captureMs = (tPix1 - cbEntry) * 1000.0
        let diffMs = (tDiff1 - tDiff0) * 1000.0
        let cbSincePtsMs = ptsComparable ? (cbEntry - ptsSec) * 1000.0 : -1.0
        let emitSincePtsMs = ptsComparable ? (tDiff1 - ptsSec) * 1000.0 : -1.0

        if framesLog {
            emit(["type": "f", "seq": seq, "idle": false, "w": w, "h": h,
                  "t": tDiff1 - Double(startUptimeNs) / 1e9,
                  "capture_ms": captureMs, "diff_ms": diffMs,
                  "cb_since_pts_ms": cbSincePtsMs, "since_pts_ms": emitSincePtsMs,
                  "changed": r.changed, "ratio": r.ratio])
        }

        if !r.first && r.changed > 0 && r.ratio >= minRatio {
            events += 1
            var ev: [String: Any] = [
                "type": "event", "seq": seq, "event": events,
                "t_wall": wallSec(), "t_since_start": tDiff1 - (Double(startUptimeNs) / 1e9),
                "capture_ms": captureMs, "diff_ms": diffMs,
                "changed_tiles": r.changed, "total_tiles": diff.totalTiles,
                "ratio": r.ratio, "since_pts_ms": emitSincePtsMs,
            ]
            if let bb = r.bbox { ev["bbox"] = bb }
            emit(ev)
        }
    }
}

// MARK: - Probe window

final class Probe {
    let window: NSWindow
    let intervalMs: Int
    var timer: DispatchSourceTimer?
    var flips = 0

    init(width: Int, height: Int, intervalMs: Int) {
        self.intervalMs = intervalMs
        let screen = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        let x = screen.minX + 80
        let y = screen.maxY - CGFloat(height) - 120
        let rect = NSRect(x: x, y: y, width: CGFloat(width), height: CGFloat(height))
        let w = NSWindow(contentRect: rect, styleMask: [.borderless], backing: .buffered, defer: false)
        w.isOpaque = true
        w.hasShadow = false
        w.backgroundColor = .black
        w.ignoresMouseEvents = true
        w.level = .floating
        w.collectionBehavior = [.canJoinAllSpaces, .stationary, .ignoresCycle]
        w.orderFrontRegardless()
        self.window = w
    }

    func start() {
        let t = DispatchSource.makeTimerSource(queue: .main)
        t.schedule(deadline: .now() + .milliseconds(intervalMs), repeating: .milliseconds(intervalMs))
        t.setEventHandler { [weak self] in
            guard let self = self else { return }
            self.flips += 1
            let on = self.flips % 2 == 1
            self.window.backgroundColor = on ? .white : .black
            emit(["type": "probe", "flip": self.flips, "on": on, "t_wall": wallSec()])
        }
        t.resume()
        self.timer = t
    }

    func stop() {
        timer?.cancel()
        timer = nil
        window.orderOut(nil)
    }
}

// MARK: - Main

let opts = parseOptions()

var statsEmitted = false
var sinkRef: FrameSink? = nil
var stream: SCStream
var probe: Probe? = nil
var totalFrames = 0
var totalEvents = 0
var finishOnce = false

func cpuSeconds() -> (Double, Double) {
    var ru = rusage()
    getrusage(RUSAGE_SELF, &ru)
    let user = Double(ru.ru_utime.tv_sec) + Double(ru.ru_utime.tv_usec) / 1e6
    let sys = Double(ru.ru_stime.tv_sec) + Double(ru.ru_stime.tv_usec) / 1e6
    return (user, sys)
}

func finish(_ code: Int32) {
    if finishOnce { return }
    finishOnce = true
    probe?.stop()
    let (u, s) = cpuSeconds()
    let wall = uptimeSec() - Double(startUptimeNs) / 1e9
    if !statsEmitted {
        statsEmitted = true
        emit(["type": "stats", "frames": sinkRef?.seq ?? 0, "events": sinkRef?.events ?? 0,
              "wall_s": wall, "user_s": u, "sys_s": s,
              "cpu_s": u + s, "cpu_pct": wall > 0 ? (u + s) / wall * 100.0 : 0.0,
              "fps_effective": wall > 0 ? Double(sinkRef?.seq ?? 0) / wall : 0.0])
    }
    fflush(stdout)
    exit(code)
}

signal(SIGPIPE, SIG_IGN)

// SIGINT / SIGTERM -> stats + exit
for sig in [SIGINT, SIGTERM] {
    signal(sig, SIG_IGN)
    let src = DispatchSource.makeSignalSource(signal: sig, queue: .main)
    src.setEventHandler { finish(0) }
    src.resume()
}

let sem = DispatchSemaphore(value: 0)
var shareable: SCShareableContent? = nil
var shareErr: Error? = nil

SCShareableContent.getExcludingDesktopWindows(false, onScreenWindowsOnly: true) { content, err in
    shareable = content
    shareErr = err
    sem.signal()
}
let waitRes = sem.wait(timeout: .now() + 15)
if waitRes == .timedOut || shareable == nil {
    emit(["type": "error", "message": "shareable content unavailable: \(shareErr.map { String(describing: $0) } ?? "timeout")"])
    exit(2)
}
let content = shareable!

let filter: SCContentFilter
let cfg = SCStreamConfiguration()
var frameW = 0
var frameH = 0

if let query = opts.windowQuery {
    guard let win = content.windows.first(where: { ($0.title ?? "").contains(query) }) else {
        emit(["type": "error", "message": "no window matching \(query)"])
        exit(2)
    }
    filter = SCContentFilter(desktopIndependentWindow: win)
    let scale = NSScreen.main?.backingScaleFactor ?? 2.0
    frameW = Int(win.frame.width * scale)
    frameH = Int(win.frame.height * scale)
} else {
    guard let display = content.displays.first else {
        emit(["type": "error", "message": "no display"])
        exit(2)
    }
    filter = SCContentFilter(display: display, excludingWindows: [])
    let scale = Double(filter.pointPixelScale)
    frameW = Int((Double(display.width) * scale).rounded())
    frameH = Int((Double(display.height) * scale).rounded())
}

cfg.width = frameW
cfg.height = frameH
cfg.minimumFrameInterval = CMTime(value: 1, timescale: CMTimeScale(max(opts.fps.rounded(), 1)))
cfg.pixelFormat = kCVPixelFormatType_32BGRA
cfg.showsCursor = false
cfg.queueDepth = 5
cfg.capturesAudio = false
cfg.scalesToFit = false

let diff = TileDiff(width: frameW, height: frameH, tile: opts.tile, threshold: opts.threshold, minRatio: opts.minRatio, region: opts.region)
let sink = FrameSink(diff: diff, framesLog: opts.framesLog, minRatio: opts.minRatio)
sinkRef = sink
stream = SCStream(filter: filter, configuration: cfg, delegate: nil)
let queue = DispatchQueue(label: "skyfall.capture", qos: .userInteractive)

do {
    try stream.addStreamOutput(sink, type: .screen, sampleHandlerQueue: queue)
} catch {
    emit(["type": "error", "message": "addStreamOutput failed: \(error)"])
    exit(2)
}

let startSem = DispatchSemaphore(value: 0)
var startErr: Error? = nil
stream.startCapture { err in
    startErr = err
    startSem.signal()
}
if startSem.wait(timeout: .now() + 15) == .timedOut || startErr != nil {
    emit(["type": "error", "message": "startCapture failed: \(startErr.map { String(describing: $0) } ?? "timeout")"])
    exit(2)
}

var probeRect: [Int]? = nil
// Probe window (experiment) toggles a known on-screen change.
if opts.probeMs > 0 {
    let app = NSApplication.shared
    app.setActivationPolicy(.accessory)
    let p = Probe(width: opts.probeW, height: opts.probeH, intervalMs: opts.probeMs)
    probe = p
    let scale = Double(filter.pointPixelScale)
    let fullH = Double(NSScreen.main?.frame.height ?? 0)
    let f = p.window.frame
    let px = Int((Double(f.minX) * scale).rounded())
    let py = Int(((fullH - Double(f.maxY)) * scale).rounded())
    let pw = Int((Double(f.width) * scale).rounded())
    let ph = Int((Double(f.height) * scale).rounded())
    probeRect = [px, py, pw, ph]
    p.start()
}

emit(["type": "ready", "display_w": frameW, "display_h": frameH, "fps": opts.fps,
      "tile": opts.tile, "threshold": opts.threshold, "min_ratio": opts.minRatio,
      "cols": diff.cols, "rows": diff.rows, "total_tiles": diff.totalTiles,
      "region": [diff.rx, diff.ry, diff.rw, diff.rh],
      "probe_rect": probeRect ?? [],
      "t_wall": wallSec(), "t_since_start": uptimeSec() - Double(startUptimeNs) / 1e9])

if opts.maxSeconds > 0 {
    DispatchQueue.main.asyncAfter(deadline: .now() + opts.maxSeconds) {
        finish(0)
    }
}

RunLoop.main.run()
