// voice-hotkey: one global keyboard shortcut -> one JSON line per press.
//
// Built and driven by harness/voice_command.py. A listen-only CGEventTap at
// the session tap: it sees every key-down wherever focus is (and sees
// synthetic CGEvent presses, which a Carbon RegisterEventHotKey does not),
// matches keycode + the required modifier set, swallows nothing and prints
//   {"type":"press","at":<unix seconds>,"key":"ctrl+alt+space"}
// on stdout (one line per press, unbuffered). stderr carries one JSON line
// for "ready" / "error" / "probe".
//
//   voice-hotkey --mods ctrl,alt --key space
//   voice-hotkey --probe          # create the tap, report, exit

import CoreGraphics
import Foundation

let outLock = NSLock()
let errLock = NSLock()

func writeLine(_ handle: FileHandle, _ obj: [String: Any]) {
    guard let data = try? JSONSerialization.data(withJSONObject: obj),
          let line = String(data: data, encoding: .utf8) else { return }
    handle.write((line + "\n").data(using: .utf8)!)
}

func emit(_ obj: [String: Any]) {
    outLock.lock()
    writeLine(FileHandle.standardOutput, obj)
    outLock.unlock()
}

func logLine(_ obj: [String: Any]) {
    errLock.lock()
    writeLine(FileHandle.standardError, obj)
    errLock.unlock()
}

let KEY_CODES: [String: UInt16] = [
    "space": 49, "tab": 48, "return": 36, "escape": 53,
    "a": 0, "d": 2, "j": 38, "k": 40, "v": 9, "`": 50,
    "f5": 96, "f13": 105, "f14": 107, "f15": 113,
]

let MOD_FLAGS: [String: CGEventFlags] = [
    "ctrl": .maskControl, "control": .maskControl,
    "alt": .maskAlternate, "opt": .maskAlternate, "option": .maskAlternate,
    "shift": .maskShift,
    "cmd": .maskCommand, "command": .maskCommand,
]

let ALL_MODS: CGEventFlags = [.maskControl, .maskAlternate, .maskShift, .maskCommand]

struct Options {
    var key = "space"
    var mods = "ctrl,alt"
    var probe = false
}

func parseOptions() -> Options {
    var o = Options()
    let args = CommandLine.arguments
    var i = 1
    while i < args.count {
        switch args[i] {
        case "--key":
            if i + 1 < args.count { o.key = args[i + 1].lowercased(); i += 1 }
        case "--mods":
            if i + 1 < args.count { o.mods = args[i + 1].lowercased(); i += 1 }
        case "--probe":
            o.probe = true
        default:
            break
        }
        i += 1
    }
    return o
}

let options = parseOptions()
let combo = "\(options.mods)+\(options.key)"

guard let keyCode = KEY_CODES[options.key] else {
    logLine(["type": "error", "error": "unknown key \(options.key)", "keys": Array(KEY_CODES.keys).sorted()])
    exit(2)
}

var required: CGEventFlags = []
for part in options.mods.split(separator: ",") {
    let name = String(part)
    guard let flag = MOD_FLAGS[name] else {
        logLine(["type": "error", "error": "unknown modifier \(name)", "mods": Array(MOD_FLAGS.keys).sorted()])
        exit(2)
    }
    required.insert(flag)
}

let gKeyCode = keyCode
let gRequired = required
let gCombo = combo

let callback: CGEventTapCallBack = { _, type, event, _ in
    if type == .keyDown {
        let code = UInt16(truncatingIfNeeded: event.getIntegerValueField(.keyboardEventKeycode))
        let flags = event.flags.intersection(ALL_MODS)
        let repeatEvent = event.getIntegerValueField(.keyboardEventAutorepeat) != 0
        if code == gKeyCode && flags == gRequired && !repeatEvent {
            emit(["type": "press", "at": Date().timeIntervalSince1970, "combo": gCombo])
        }
    }
    return Unmanaged.passUnretained(event)
}

guard let tap = CGEvent.tapCreate(tap: .cgSessionEventTap, place: .headInsertEventTap,
                                  options: .listenOnly, eventsOfInterest: (1 << CGEventType.keyDown.rawValue),
                                  callback: callback, userInfo: nil) else {
    logLine(["type": "error", "error": "CGEvent.tapCreate refused (Accessibility permission?)", "combo": combo])
    exit(1)
}

if options.probe {
    CGEvent.tapEnable(tap: tap, enable: true)
    logLine(["type": "probe", "ok": true, "combo": combo, "keyCode": Int(keyCode)])
    exit(0)
}

let source = CFMachPortCreateRunLoopSource(kCFAllocatorDefault, tap, 0)
CFRunLoopAddSource(CFRunLoopGetCurrent(), source, .commonModes)
CGEvent.tapEnable(tap: tap, enable: true)

logLine(["type": "ready", "combo": combo, "keyCode": Int(keyCode), "pid": Int(getpid())])
signal(SIGINT) { _ in exit(0) }
signal(SIGTERM) { _ in exit(0) }
signal(SIGPIPE, SIG_IGN)

CFRunLoopRun()
