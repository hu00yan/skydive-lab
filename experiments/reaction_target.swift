// The target app for the live reaction harness.
//
// One window, one "Target" button (plus two distractors), driven by a seeded
// schedule. Every show/hide/move is written to the JSONL log with the wall
// clock time and the button's AX rectangle, and every AXPress received on the
// button writes a click receipt with the generation and slot that were visible
// at that instant. The harness joins its own observation times against this
// log; the app never knows what the harness is doing.
//
//   reaction_target --seed 20261225 --trials 36 --log /tmp/rt.jsonl

import AppKit
import Foundation

struct Options {
    var seed: UInt64 = 20261225
    var trials = 36
    var showCount = 24
    var cancelCount = 6
    var moveCount = 6
    var gapMin = 0.8
    var gapMax = 1.6
    var holdMin = 0.06
    var holdMax = 0.30
    var startDelay = 1.5
    var logPath = "/tmp/reaction-target.jsonl"
}

func parseOptions() -> Options {
    var o = Options()
    let a = CommandLine.arguments
    var i = 1
    while i < a.count {
        let key = a[i]
        func next() -> String {
            i += 1
            return i < a.count ? a[i] : ""
        }
        switch key {
        case "--seed": o.seed = UInt64(next()) ?? o.seed
        case "--trials":
            o.trials = Int(next()) ?? o.trials
            o.showCount = o.trials * 2 / 3
            o.cancelCount = (o.trials - o.showCount) / 2
            o.moveCount = o.trials - o.showCount - o.cancelCount
        case "--show-count": o.showCount = Int(next()) ?? o.showCount
        case "--cancel-count": o.cancelCount = Int(next()) ?? o.cancelCount
        case "--move-count": o.moveCount = Int(next()) ?? o.moveCount
        case "--gap-min": o.gapMin = Double(next()) ?? o.gapMin
        case "--gap-max": o.gapMax = Double(next()) ?? o.gapMax
        case "--hold-min": o.holdMin = Double(next()) ?? o.holdMin
        case "--hold-max": o.holdMax = Double(next()) ?? o.holdMax
        case "--start-delay": o.startDelay = Double(next()) ?? o.startDelay
        case "--log": o.logPath = next()
        default: break
        }
        i += 1
    }
    return o
}

struct SplitMix64 {
    var state: UInt64
    mutating func next() -> UInt64 {
        state &+= 0x9E3779B97F4A7C15
        var z = state
        z = (z ^ (z >> 30)) &* 0xBF58476D1CE4E5B9
        z = (z ^ (z >> 27)) &* 0x94D049BB133111EB
        return z ^ (z >> 31)
    }
    mutating func unit() -> Double {
        return Double(next() >> 11) / Double(1 << 53)
    }
    mutating func range(_ lo: Double, _ hi: Double) -> Double {
        return lo + (hi - lo) * unit()
    }
}

struct Step {
    let at: Double       // seconds on the relative schedule
    let kind: String     // show | cancel | move
    let gen: Int
}

let opt = parseOptions()
var rng = SplitMix64(state: opt.seed)

var kinds: [String] = []
kinds.append(contentsOf: Array(repeating: "show", count: opt.showCount))
kinds.append(contentsOf: Array(repeating: "cancel", count: opt.cancelCount))
kinds.append(contentsOf: Array(repeating: "move", count: opt.moveCount))
if kinds.count > 1 {
    for i in stride(from: kinds.count - 1, through: 1, by: -1) {
        let j = Int(rng.next() % UInt64(i + 1))
        kinds.swapAt(i, j)
    }
}

var schedule: [Step] = []
var cursor = 0.0
for (index, kind) in kinds.enumerated() {
    let gen = index + 1
    schedule.append(Step(at: cursor, kind: "show", gen: gen))
    if kind == "cancel" || kind == "move" {
        let hold = rng.range(opt.holdMin, opt.holdMax)
        schedule.append(Step(at: cursor + hold, kind: kind, gen: gen))
    }
    cursor += rng.range(opt.gapMin, opt.gapMax)
}
let endAt = cursor + 0.9

final class AppDelegate: NSObject, NSApplicationDelegate {
    var window: NSWindow!
    var target: NSButton!
    var timer: Timer?
    var handle: FileHandle?
    var t0: Double = 0
    var cursor = 0
    var currentGen = 0
    var slot = 0
    let slotA = NSPoint(x: 80, y: 120)
    let slotB = NSPoint(x: 220, y: 80)

    func log(_ fields: [String: Any]) {
        var event = fields
        event["t"] = Date().timeIntervalSince1970
        if let data = try? JSONSerialization.data(withJSONObject: event, options: []) {
            handle?.write(data)
            handle?.write(Data("\n".utf8))
        }
    }

    func axRect() -> [Int] {
        let inWindow = target.convert(target.bounds, to: nil)
        let onScreen = window.convertToScreen(inWindow)
        let screenHeight = NSScreen.main?.frame.height ?? 0
        return [Int(onScreen.minX.rounded()),
                Int((screenHeight - onScreen.maxY).rounded()),
                Int(onScreen.width.rounded()),
                Int(onScreen.height.rounded())]
    }

    func announceChange() {
        NSAccessibility.post(element: window as Any, notification: .layoutChanged)
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        let size = NSSize(width: 560, height: 320)
        window = NSWindow(contentRect: NSRect(origin: .zero, size: size),
                          styleMask: [.titled, .closable, .miniaturizable],
                          backing: .buffered, defer: false)
        window.title = "Skydive Reaction Target"
        window.isReleasedWhenClosed = false

        let content = NSView(frame: NSRect(origin: .zero, size: size))
        window.contentView = content

        let heading = NSTextField(labelWithString: "Reaction target window")
        heading.frame = NSRect(x: 24, y: 270, width: 300, height: 22)
        content.addSubview(heading)

        let help = NSButton(title: "Help", target: nil, action: nil)
        help.frame = NSRect(x: 420, y: 250, width: 100, height: 32)
        help.bezelStyle = .rounded
        content.addSubview(help)

        let reset = NSButton(title: "Reset", target: nil, action: nil)
        reset.frame = NSRect(x: 420, y: 205, width: 100, height: 32)
        reset.bezelStyle = .rounded
        content.addSubview(reset)

        target = NSButton(title: "Target", target: self, action: #selector(targetClicked))
        target.frame = NSRect(origin: slotA, size: NSSize(width: 110, height: 36))
        target.bezelStyle = .rounded
        target.isHidden = true
        content.addSubview(target)

        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)

        FileManager.default.createFile(atPath: opt.logPath, contents: nil)
        handle = FileHandle(forWritingAtPath: opt.logPath)
        log(["ev": "ready", "title": window.title, "seed": Int(opt.seed), "trials": opt.trials])

        t0 = Date().timeIntervalSince1970 + opt.startDelay
        timer = Timer.scheduledTimer(withTimeInterval: 0.002, repeats: true) { [weak self] _ in
            self?.tick()
        }
    }

    func tick() {
        let elapsed = Date().timeIntervalSince1970 - t0
        while cursor < schedule.count && schedule[cursor].at <= elapsed {
            let step = schedule[cursor]
            cursor += 1
            switch step.kind {
            case "show":
                currentGen = step.gen
                slot = 0
                target.frame.origin = slotA
                target.isHidden = false
                log(["ev": "show", "gen": step.gen, "slot": 0, "ax": axRect()])
                announceChange()
            case "cancel":
                if currentGen == step.gen && !target.isHidden {
                    target.isHidden = true
                    log(["ev": "hide", "gen": step.gen])
                    announceChange()
                }
            case "move":
                if currentGen == step.gen && !target.isHidden {
                    slot = 1
                    target.frame.origin = slotB
                    log(["ev": "move", "gen": step.gen, "slot": 1, "ax": axRect()])
                    announceChange()
                }
            default:
                break
            }
        }
        if elapsed >= endAt && cursor >= schedule.count {
            timer?.invalidate()
            timer = nil
            log(["ev": "end"])
            try? handle?.close()
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.6) {
                NSApp.terminate(nil)
            }
        }
    }

    @objc func targetClicked() {
        let visible = !target.isHidden
        log(["ev": "click", "gen": currentGen, "slot": slot, "visible": visible, "ax": axRect()])
        if visible {
            target.isHidden = true
            log(["ev": "dismiss", "gen": currentGen])
            announceChange()
        }
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
