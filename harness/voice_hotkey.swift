// voice-hotkey: one global keyboard shortcut -> one JSON line per press.
//
// Built and driven by harness/voice_command.py. A Carbon hotkey needs no
// Accessibility grant and no frontmost app: `RegisterEventHotKey` delivers
// kEventHotKeyPressed to this process wherever focus is, and we print
//   {"type":"press","at":<unix seconds>,"key":"ctrl+alt+space"}
// on stdout (one line per press, unbuffered). stderr carries one JSON line
// for "ready" / "error" / "probe".
//
//   voice-hotkey --mods ctrl,alt --key space
//   voice-hotkey --probe          # register, report, exit (no event loop)

import Carbon.HIToolbox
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

let KEY_CODES: [String: UInt32] = [
    "space": UInt32(kVK_Space),
    "tab": UInt32(kVK_Tab),
    "return": UInt32(kVK_Return),
    "escape": UInt32(kVK_Escape),
    "a": UInt32(kVK_ANSI_A), "d": UInt32(kVK_ANSI_D), "j": UInt32(kVK_ANSI_J),
    "k": UInt32(kVK_ANSI_K), "v": UInt32(kVK_ANSI_V), "`": UInt32(kVK_ANSI_Grave),
    "f5": UInt32(kVK_F5), "f13": UInt32(kVK_F13), "f14": UInt32(kVK_F14),
    "f15": UInt32(kVK_F15),
]

let MOD_MASKS: [String: UInt32] = [
    "ctrl": UInt32(controlKey), "control": UInt32(controlKey),
    "alt": UInt32(optionKey), "opt": UInt32(optionKey), "option": UInt32(optionKey),
    "shift": UInt32(shiftKey),
    "cmd": UInt32(cmdKey), "command": UInt32(cmdKey),
]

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

var modifiers: UInt32 = 0
for part in options.mods.split(separator: ",") {
    let name = String(part)
    guard let mask = MOD_MASKS[name] else {
        logLine(["type": "error", "error": "unknown modifier \(name)", "mods": Array(MOD_MASKS.keys).sorted()])
        exit(2)
    }
    modifiers |= mask
}

var gHotKeyRef: EventHotKeyRef?
var gHandlerRef: EventHandlerRef?

let hotKeyHandler: EventHandlerUPP = { _, event, _ in
    var hkID = EventHotKeyID()
    GetEventParameter(event, EventParamName(kEventParamDirectObject),
                      EventParamType(typeEventHotKeyID), nil,
                      MemoryLayout<EventHotKeyID>.size, nil, &hkID)
    emit(["type": "press", "at": Date().timeIntervalSince1970, "id": hkID.id])
    return noErr
}

var eventType = EventTypeSpec(eventClass: OSType(kEventClassKeyboard),
                              eventKind: UInt32(kEventHotKeyPressed))
InstallEventHandler(GetApplicationEventTarget(), hotKeyHandler, 1, &eventType, nil, &gHandlerRef)

let hotKeyID = EventHotKeyID(signature: OSType(0x5643_4D44), id: 1)  // 'VCMD'
let status = RegisterEventHotKey(keyCode, modifiers, hotKeyID,
                                 GetApplicationEventTarget(), 0, &gHotKeyRef)
if status != noErr {
    logLine(["type": "error", "error": "RegisterEventHotKey status \(status)", "combo": combo])
    exit(1)
}

if options.probe {
    CFRunLoopRunInMode(CFRunLoopMode.defaultMode, 0.2, false)
    logLine(["type": "probe", "ok": true, "combo": combo, "keyCode": Int(keyCode)])
    if let ref = gHotKeyRef { UnregisterEventHotKey(ref) }
    exit(0)
}

logLine(["type": "ready", "combo": combo, "keyCode": Int(keyCode), "pid": Int(getpid())])
signal(SIGINT) { _ in exit(0) }
signal(SIGTERM) { _ in exit(0) }
signal(SIGPIPE, SIG_IGN)

CFRunLoopRun()
