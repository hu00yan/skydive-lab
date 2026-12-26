// skyfall-audio-capture: AVAudioEngine microphone tap -> 16 kHz mono s16le PCM.
//
// Built and driven by harness/skyfall_audio.py. stdout carries raw PCM only
// (little-endian int16, mono, `--rate` Hz); stderr carries one JSON line per
// control message ("ready", "error", "stats") so the audio pipe needs no
// framing layer. The default input device is the microphone macOS routes to
// the process; microphone TCC applies to this binary's parent.

import AVFoundation
import Foundation

let outLock = NSLock()
let errLock = NSLock()

func logLine(_ obj: [String: Any]) {
    guard let data = try? JSONSerialization.data(withJSONObject: obj),
          let line = String(data: data, encoding: .utf8) else { return }
    errLock.lock()
    FileHandle.standardError.write((line + "\n").data(using: .utf8)!)
    errLock.unlock()
}

struct Options {
    var rate: Double = 16000
    var frameMs: Int = 30
    var maxSeconds: Double = 0
}

func parseOptions() -> Options {
    var o = Options()
    let args = CommandLine.arguments
    var i = 1
    while i < args.count {
        let a = args[i]
        func next() -> String? {
            guard i + 1 < args.count else { return nil }
            i += 1
            return args[i]
        }
        switch a {
        case "--rate": if let v = next(), let d = Double(v) { o.rate = d }
        case "--frame-ms": if let v = next(), let n = Int(v) { o.frameMs = max(5, n) }
        case "--max-seconds": if let v = next(), let d = Double(v) { o.maxSeconds = d }
        default: break
        }
        i += 1
    }
    return o
}

func micStatus() -> String {
    switch AVCaptureDevice.authorizationStatus(for: .audio) {
    case .authorized: return "authorized"
    case .denied: return "denied"
    case .restricted: return "restricted"
    case .notDetermined: return "notDetermined"
    @unknown default: return "unknown"
    }
}

final class Counter {
    private let lock = NSLock()
    private var n: Int64 = 0
    private var frames: Int64 = 0
    func add(_ samples: Int) {
        lock.lock()
        n += Int64(samples)
        frames += 1
        lock.unlock()
    }
    func snapshot() -> (Int64, Int64) {
        lock.lock()
        defer { lock.unlock() }
        return (n, frames)
    }
}

let opts = parseOptions()
let counter = Counter()
let startedAt = Date()

if CommandLine.arguments.contains("--status") {
    logLine(["type": "status", "mic": micStatus()])
    exit(0)
}

// If macOS is holding the start behind a permission prompt the caller must
// answer, report it instead of hanging: the Python side turns this into a
// PermissionPending error.
final class Flag {
    private let lock = NSLock()
    private var v = false
    func set() { lock.lock(); v = true; lock.unlock() }
    func get() -> Bool { lock.lock(); defer { lock.unlock() }; return v }
}
let running = Flag()
let watchdog = DispatchWorkItem {
    if running.get() { return }
    logLine(["type": "error", "message": "start timed out after 4 s; microphone permission prompt likely pending", "mic": micStatus()])
    exit(3)
}
DispatchQueue.global().asyncAfter(deadline: .now() + 4.0, execute: watchdog)

logLine(["type": "starting", "mic": micStatus()])
let engine = AVAudioEngine()
let input = engine.inputNode
logLine(["type": "debug", "step": "inputNode"])
let hw = input.outputFormat(forBus: 0)
logLine(["type": "debug", "step": "format", "hw_rate": hw.sampleRate, "hw_channels": hw.channelCount])
if hw.sampleRate <= 0 || hw.channelCount == 0 {
    logLine(["type": "error", "message": "no input device (hw format \(hw))", "mic": micStatus()])
    exit(2)
}
guard let outFormat = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: opts.rate,
                                    channels: 1, interleaved: true),
      let converter = AVAudioConverter(from: hw, to: outFormat) else {
    logLine(["type": "error", "message": "cannot build converter \(hw) -> 16k mono int16"])
    exit(2)
}

input.installTap(onBus: 0, bufferSize: 480, format: hw) { buffer, _ in
    let cap = AVAudioFrameCount(Double(buffer.frameLength) * opts.rate / hw.sampleRate) + 64
    guard let out = AVAudioPCMBuffer(pcmFormat: outFormat, frameCapacity: cap) else { return }
    var fed = false
    var err: NSError?
    converter.reset()
    _ = converter.convert(to: out, error: &err) { _, status in
        if fed {
            status.pointee = .endOfStream
            return nil
        }
        fed = true
        status.pointee = .haveData
        return buffer
    }
    if let err = err {
        logLine(["type": "error", "message": "convert: \(err.localizedDescription)"])
        return
    }
    let n = Int(out.frameLength)
    guard n > 0, let p = out.int16ChannelData?[0] else { return }
    let data = Data(bytes: p, count: n * 2)
    outLock.lock()
    FileHandle.standardOutput.write(data)
    outLock.unlock()
    counter.add(n)
}

var stopped = false
func finish(_ code: Int32) {
    if stopped { return }
    stopped = true
    input.removeTap(onBus: 0)
    engine.stop()
    let (samples, frames) = counter.snapshot()
    logLine(["type": "stats", "samples": samples, "frames": frames,
             "wall_s": Date().timeIntervalSince(startedAt),
             "user_s": 0.0, "sys_s": 0.0])
    exit(code)
}

signal(SIGINT) { _ in exit(0) }
signal(SIGTERM) { _ in exit(0) }

engine.prepare()
do {
    try engine.start()
} catch {
    logLine(["type": "error", "message": "start: \(error.localizedDescription)", "mic": micStatus()])
    exit(2)
}

running.set()
logLine(["type": "ready", "rate": opts.rate, "frame_ms": opts.frameMs,
         "hw_rate": hw.sampleRate, "hw_channels": hw.channelCount,
         "mic": micStatus(), "t_wall": Date().timeIntervalSince1970])

if opts.maxSeconds > 0 {
    DispatchQueue.main.asyncAfter(deadline: .now() + opts.maxSeconds) { finish(0) }
}

RunLoop.main.run()
