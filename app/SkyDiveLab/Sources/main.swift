import AppKit
import Foundation
import Security

let appSupportDir = FileManager.default.homeDirectoryForCurrentUser
    .appendingPathComponent("Library/Application Support/SkyDiveLab", isDirectory: true)
let configFileURL = appSupportDir.appendingPathComponent("config.json")
let logFileURL = appSupportDir.appendingPathComponent("skydivelab.log")
let keychainService = "ai.skydivelab.app"
let keychainAccount = "cloud-api-key"

func expandPath(_ path: String) -> String {
    (path as NSString).expandingTildeInPath
}

// MARK: - Config

struct Config: Codable {
    var mode: String = "hybrid"
    var repo_root: String = "~/mycode/skydive-lab"
    var python_path: String = "~/.capy/work/skydive-audio/venv/bin/python"
    var min_idle_seconds: Int = 300
    var local_model: String = "~/.capy/work/skyfall-models/MiniCPM4-0.5B-Q4_K_M.gguf"
    var local_port: Int = 18181
    var local_base_url: String = ""
    var cloud_base_url: String = "http://127.0.0.1:3425/v1"
    var cloud_model: String = "prime-inference/PrimeIntellect/INTELLECT-4-free"
    var planner_provider: String = "magpie"
    var antseed_base_url: String = "http://127.0.0.1:8379/v1"
    var antseed_model: String = "nvidia-nemotron-3-5-lightning-30b-a3b"
    var antseed_key_file: String = "~/.config/antseed/key.txt"
    var stt_engine: String = "mlx"

    enum CodingKeys: String, CodingKey {
        case mode, repo_root, python_path, min_idle_seconds
        case local_model, local_port, local_base_url
        case cloud_base_url, cloud_model, stt_engine
        case planner_provider, antseed_base_url, antseed_model, antseed_key_file
    }

    init() {}

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        mode = try c.decodeIfPresent(String.self, forKey: .mode) ?? "hybrid"
        repo_root = try c.decodeIfPresent(String.self, forKey: .repo_root) ?? "~/mycode/skydive-lab"
        python_path = try c.decodeIfPresent(String.self, forKey: .python_path)
            ?? "~/.capy/work/skydive-audio/venv/bin/python"
        min_idle_seconds = try c.decodeIfPresent(Int.self, forKey: .min_idle_seconds) ?? 300
        local_model = try c.decodeIfPresent(String.self, forKey: .local_model)
            ?? "~/.capy/work/skyfall-models/MiniCPM4-0.5B-Q4_K_M.gguf"
        local_port = try c.decodeIfPresent(Int.self, forKey: .local_port) ?? 18181
        local_base_url = try c.decodeIfPresent(String.self, forKey: .local_base_url) ?? ""
        cloud_base_url = try c.decodeIfPresent(String.self, forKey: .cloud_base_url)
            ?? "http://127.0.0.1:3425/v1"
        cloud_model = try c.decodeIfPresent(String.self, forKey: .cloud_model)
            ?? "prime-inference/PrimeIntellect/INTELLECT-4-free"
        planner_provider = try c.decodeIfPresent(String.self, forKey: .planner_provider) ?? "magpie"
        antseed_base_url = try c.decodeIfPresent(String.self, forKey: .antseed_base_url)
            ?? "http://127.0.0.1:8379/v1"
        antseed_model = try c.decodeIfPresent(String.self, forKey: .antseed_model)
            ?? "nvidia-nemotron-3-5-lightning-30b-a3b"
        antseed_key_file = try c.decodeIfPresent(String.self, forKey: .antseed_key_file)
            ?? "~/.config/antseed/key.txt"
        stt_engine = try c.decodeIfPresent(String.self, forKey: .stt_engine) ?? "mlx"
    }
}

func loadConfig() -> Config {
    guard let data = try? Data(contentsOf: configFileURL),
          let cfg = try? JSONDecoder().decode(Config.self, from: data) else {
        return Config()
    }
    return cfg
}

func saveConfig(_ cfg: Config) {
    try? FileManager.default.createDirectory(at: appSupportDir, withIntermediateDirectories: true)
    let enc = JSONEncoder()
    enc.outputFormatting = [.prettyPrinted, .sortedKeys]
    if let data = try? enc.encode(cfg) {
        try? data.write(to: configFileURL, options: .atomic)
    }
}

// MARK: - Keychain

func keychainRead() -> String {
    let query: [String: Any] = [
        kSecClass as String: kSecClassGenericPassword,
        kSecAttrService as String: keychainService,
        kSecAttrAccount as String: keychainAccount,
        kSecReturnData as String: true,
        kSecMatchLimit as String: kSecMatchLimitOne,
    ]
    var item: CFTypeRef?
    let status = SecItemCopyMatching(query as CFDictionary, &item)
    guard status == errSecSuccess, let data = item as? Data else { return "" }
    return String(data: data, encoding: .utf8) ?? ""
}

func keychainWrite(_ value: String) {
    let base: [String: Any] = [
        kSecClass as String: kSecClassGenericPassword,
        kSecAttrService as String: keychainService,
        kSecAttrAccount as String: keychainAccount,
    ]
    SecItemDelete(base as CFDictionary)
    guard !value.isEmpty else { return }
    var add = base
    add[kSecValueData as String] = value.data(using: .utf8)!
    SecItemAdd(add as CFDictionary, nil)
}

// MARK: - Status pill

final class PillWindow {
    private let panel: NSPanel
    private let label: NSTextField
    private var hideWork: DispatchWorkItem?

    init() {
        let frame = NSRect(x: 0, y: 120, width: 320, height: 44)
        panel = NSPanel(contentRect: frame,
                        styleMask: [.borderless, .nonactivatingPanel],
                        backing: .buffered, defer: false)
        panel.isFloatingPanel = true
        panel.level = .statusBar
        panel.collectionBehavior = [.canJoinAllSpaces, .stationary, .ignoresCycle]
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = true
        panel.ignoresMouseEvents = true
        panel.hidesOnDeactivate = false

        let container = NSView(frame: NSRect(x: 0, y: 0, width: 320, height: 44))
        container.wantsLayer = true
        container.layer?.backgroundColor = NSColor(calibratedWhite: 0.08, alpha: 0.92).cgColor
        container.layer?.cornerRadius = 14
        container.layer?.masksToBounds = true

        label = NSTextField(labelWithString: "")
        label.font = NSFont.systemFont(ofSize: 14, weight: .medium)
        label.textColor = .white
        label.alignment = .center
        label.lineBreakMode = .byTruncatingTail
        label.translatesAutoresizingMaskIntoConstraints = false
        container.addSubview(label)
        NSLayoutConstraint.activate([
            label.leadingAnchor.constraint(equalTo: container.leadingAnchor, constant: 16),
            label.trailingAnchor.constraint(equalTo: container.trailingAnchor, constant: -16),
            label.centerYAnchor.constraint(equalTo: container.centerYAnchor),
        ])
        panel.contentView = container
    }

    func show(_ text: String, seconds: Double? = nil) {
        hideWork?.cancel()
        label.stringValue = text
        let width = min(max(220, CGFloat(text.count) * 8.5 + 44), 680)
        let screen = NSScreen.main ?? NSScreen.screens.first
        let sf = screen?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        let frame = NSRect(x: sf.midX - width / 2, y: sf.minY + 130,
                           width: width, height: 44)
        panel.setFrame(frame, display: true)
        panel.orderFrontRegardless()
        if let seconds = seconds {
            let work = DispatchWorkItem { [weak self] in self?.hide() }
            hideWork = work
            DispatchQueue.main.asyncAfter(deadline: .now() + seconds, execute: work)
        }
    }

    func hide() {
        hideWork?.cancel()
        panel.orderOut(nil)
    }
}

// MARK: - Harness runner

final class Runner {
    private var process: Process?
    private(set) var running = false
    var onEvent: (([String: Any]) -> Void)?
    var onExit: ((Int32) -> Void)?
    private var stdoutBuffer = Data()

    private let pyWrapper = "import os,sys\ntry:\n os.setsid()\nexcept OSError:\n pass\nos.execv(sys.executable, [sys.executable]+sys.argv[1:])"

    func start(config: Config) throws {
        stop()
        saveConfig(config)
        try FileManager.default.createDirectory(at: appSupportDir, withIntermediateDirectories: true)

        let repo = expandPath(config.repo_root)
        let python = expandPath(config.python_path)
        let exe = FileManager.default.isExecutableFile(atPath: python) ? python : "/opt/homebrew/bin/python3"
        guard FileManager.default.fileExists(atPath: repo) else {
            throw NSError(domain: "SkyDiveLab", code: 1, userInfo: [
                NSLocalizedDescriptionKey: "Repo folder not found: \(repo). Set it in Settings."])
        }

        let args: [String] = ["-c", pyWrapper, "-m", "harness.voice_command", "listen",
                              "--json", "--no-hud", "--mode", config.mode,
                              "--min-idle", String(config.min_idle_seconds),
                              "--config", configFileURL.path]

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: exe)
        proc.arguments = args
        proc.currentDirectoryURL = URL(fileURLWithPath: repo)
        var env = ProcessInfo.processInfo.environment
        env["SKYFALL_STT"] = config.stt_engine
        env["SKYFALL_CONFIG"] = configFileURL.path
        let key = keychainRead()
        if !key.isEmpty { env["SKYFALL_API_KEY"] = key }
        env["PYTHONUNBUFFERED"] = "1"
        proc.environment = env

        let outPipe = Pipe()
        let errPipe = Pipe()
        proc.standardOutput = outPipe
        proc.standardError = errPipe
        proc.standardInput = FileHandle.nullDevice

        stdoutBuffer = Data()
        outPipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            guard !data.isEmpty else { return }
            self?.consume(data)
        }
        errPipe.fileHandleForReading.readabilityHandler = { handle in
            let data = handle.availableData
            guard !data.isEmpty, let text = String(data: data, encoding: .utf8) else { return }
            Self.appendLog(text)
        }
        proc.terminationHandler = { [weak self] p in
            Runner.appendLog("child exited: status \(p.terminationStatus) reason \(String(describing: p.terminationReason))\n")
            DispatchQueue.main.async {
                self?.running = false
                self?.process = nil
                self?.onExit?(p.terminationStatus)
            }
        }
        Runner.appendLog("launch: \(exe) \(args.joined(separator: " "))\n")
        do { try proc.run() } catch {
            Runner.appendLog("proc.run threw: \(error)\n")
            throw error
        }
        Runner.appendLog("pid \(proc.processIdentifier)\n")
        process = proc
        running = true
    }

    func stop() {
        guard let proc = process, proc.isRunning else { return }
        let pid = proc.processIdentifier
        kill(-pid, SIGTERM)
        DispatchQueue.global().asyncAfter(deadline: .now() + 2.0) {
            if proc.isRunning { kill(-pid, SIGKILL) }
        }
    }

    private func consume(_ data: Data) {
        stdoutBuffer.append(data)
        while let nl = stdoutBuffer.firstIndex(of: 0x0A) {
            let lineData = stdoutBuffer.subdata(in: stdoutBuffer.startIndex..<nl)
            stdoutBuffer.removeSubrange(stdoutBuffer.startIndex...nl)
            guard let line = String(data: lineData, encoding: .utf8),
                  let obj = try? JSONSerialization.jsonObject(with: Data(line.utf8)) as? [String: Any] else {
                continue
            }
            DispatchQueue.main.async { [weak self] in self?.onEvent?(obj) }
        }
    }

    static func appendLog(_ text: String) {
        try? FileManager.default.createDirectory(at: appSupportDir, withIntermediateDirectories: true)
        if let handle = try? FileHandle(forWritingTo: logFileURL) {
            handle.seekToEndOfFile()
            handle.write(text.data(using: .utf8) ?? Data())
            try? handle.close()
        } else {
            try? text.write(to: logFileURL, atomically: true, encoding: .utf8)
        }
    }
}

// MARK: - Settings window

final class SettingsController: NSObject {
    let window: NSWindow
    var modePopup = NSPopUpButton()
    var providerPopup = NSPopUpButton()
    var antseedBaseField = NSTextField()
    var antseedModelField = NSTextField()
    var antseedKeyFileField = NSTextField()
    var localModelField = NSTextField()
    var localBaseField = NSTextField()
    var cloudBaseField = NSTextField()
    var cloudModelField = NSTextField()
    var apiKeyField = NSSecureTextField()
    var pythonField = NSTextField()
    var repoField = NSTextField()
    var idleField = NSTextField()
    var sttPopup = NSPopUpButton()
    var onSave: ((Config) -> Void)?

    let modeValues = ["local", "hybrid", "cloud"]
    let providerValues = ["magpie", "antseed"]

    override init() {
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 620, height: 560),
                          styleMask: [.titled, .closable], backing: .buffered, defer: false)
        window.title = "SkyDiveLab Settings"
        window.center()
        window.isReleasedWhenClosed = false
        super.init()
        buildUI()
    }

    func buildUI() {
        let content = NSView(frame: NSRect(x: 0, y: 0, width: 620, height: 560))
        window.contentView = content
        let grid = NSGridView(views: [])
        grid.rowSpacing = 10
        grid.columnSpacing = 12
        grid.translatesAutoresizingMaskIntoConstraints = false

        modePopup.addItems(withTitles: ["Local only", "Hybrid (local + cloud)", "Cloud API"])
        providerPopup.addItems(withTitles: ["Magpie (INTELLECT-4-free)", "Antseed gateway"])
        sttPopup.addItems(withTitles: ["mlx-whisper (local, fast)", "whisper.cpp (local)"])

        func row(_ label: String, _ view: NSView) -> [NSView] {
            let l = NSTextField(labelWithString: label)
            l.alignment = .right
            l.textColor = .secondaryLabelColor
            l.widthAnchor.constraint(equalToConstant: 150).isActive = true
            view.widthAnchor.constraint(greaterThanOrEqualToConstant: 400).isActive = true
            return [l, view]
        }

        grid.addRow(with: row("Mode", modePopup))
        grid.addRow(with: row("Local model (GGUF)", localModelField))
        grid.addRow(with: row("Local server URL", localBaseField))
        grid.addRow(with: row("Cloud planner", providerPopup))
        grid.addRow(with: row("Magpie base URL", cloudBaseField))
        grid.addRow(with: row("Magpie model", cloudModelField))
        grid.addRow(with: row("Magpie API key", apiKeyField))
        grid.addRow(with: row("Antseed base URL", antseedBaseField))
        grid.addRow(with: row("Antseed model", antseedModelField))
        grid.addRow(with: row("Antseed key file", antseedKeyFileField))
        grid.addRow(with: row("Python interpreter", pythonField))
        grid.addRow(with: row("skydive-lab folder", repoField))
        grid.addRow(with: row("Min idle (seconds)", idleField))
        grid.addRow(with: row("Speech recognition", sttPopup))
        content.addSubview(grid)

        let hint = NSTextField(labelWithString:
            "Cloud planner: Magpie uses the Keychain key; Antseed reads its local gateway key file. Local mode needs no key or network.")
        hint.font = NSFont.systemFont(ofSize: 11)
        hint.textColor = .secondaryLabelColor
        hint.translatesAutoresizingMaskIntoConstraints = false
        content.addSubview(hint)

        let saveButton = NSButton(title: "Save", target: self, action: #selector(save))
        saveButton.bezelStyle = .rounded
        saveButton.keyEquivalent = "\r"
        saveButton.translatesAutoresizingMaskIntoConstraints = false
        content.addSubview(saveButton)

        NSLayoutConstraint.activate([
            grid.topAnchor.constraint(equalTo: content.topAnchor, constant: 22),
            grid.leadingAnchor.constraint(equalTo: content.leadingAnchor, constant: 20),
            grid.trailingAnchor.constraint(equalTo: content.trailingAnchor, constant: -20),
            hint.topAnchor.constraint(equalTo: grid.bottomAnchor, constant: 14),
            hint.leadingAnchor.constraint(equalTo: content.leadingAnchor, constant: 22),
            saveButton.topAnchor.constraint(equalTo: hint.bottomAnchor, constant: 14),
            saveButton.trailingAnchor.constraint(equalTo: content.trailingAnchor, constant: -24),
        ])
    }

    func load(_ cfg: Config) {
        modePopup.selectItem(at: max(0, modeValues.firstIndex(of: cfg.mode) ?? 1))
        providerPopup.selectItem(at: max(0, providerValues.firstIndex(of: cfg.planner_provider) ?? 0))
        antseedBaseField.stringValue = cfg.antseed_base_url
        antseedModelField.stringValue = cfg.antseed_model
        antseedKeyFileField.stringValue = cfg.antseed_key_file
        localModelField.stringValue = cfg.local_model
        localBaseField.stringValue = cfg.local_base_url
        cloudBaseField.stringValue = cfg.cloud_base_url
        cloudModelField.stringValue = cfg.cloud_model
        apiKeyField.stringValue = keychainRead()
        pythonField.stringValue = cfg.python_path
        repoField.stringValue = cfg.repo_root
        idleField.stringValue = String(cfg.min_idle_seconds)
        sttPopup.selectItem(at: cfg.stt_engine == "mlx" ? 0 : 1)
    }

    @objc func save() {
        var cfg = Config()
        cfg.mode = modeValues[max(0, modePopup.indexOfSelectedItem)]
        cfg.local_model = localModelField.stringValue
        cfg.local_base_url = localBaseField.stringValue
        cfg.cloud_base_url = cloudBaseField.stringValue
        cfg.cloud_model = cloudModelField.stringValue
        cfg.planner_provider = providerValues[max(0, providerPopup.indexOfSelectedItem)]
        cfg.antseed_base_url = antseedBaseField.stringValue
        cfg.antseed_model = antseedModelField.stringValue
        cfg.antseed_key_file = antseedKeyFileField.stringValue
        cfg.python_path = pythonField.stringValue
        cfg.repo_root = repoField.stringValue
        cfg.min_idle_seconds = Int(idleField.stringValue) ?? 300
        cfg.stt_engine = sttPopup.indexOfSelectedItem == 0 ? "mlx" : "whisper.cpp"
        saveConfig(cfg)
        keychainWrite(apiKeyField.stringValue)
        window.orderOut(nil)
        onSave?(cfg)
    }
}

// MARK: - App delegate

final class AppDelegate: NSObject, NSApplicationDelegate {
    var statusItem: NSStatusItem!
    var runner = Runner()
    var config = Config()
    var pill = PillWindow()
    var settingsController: SettingsController?
    var stateText = "Starting…"
    var lastError: String?
    var stopping = false

    let modeTitles: [(String, String)] = [
        ("local", "Local only"),
        ("hybrid", "Hybrid (local + cloud)"),
        ("cloud", "Cloud API"),
    ]

    func applicationDidFinishLaunching(_ notification: Notification) {
        config = loadConfig()
        saveConfig(config)

        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        statusItem.button?.image = icon(running: false)
        statusItem.button?.toolTip = "SkyDiveLab"

        runner.onEvent = { [weak self] event in self?.handle(event) }
        runner.onExit = { [weak self] code in
            guard let self = self else { return }
            if code != 0 && !self.stopping {
                self.stateText = "Stopped — needs Accessibility permission?"
                self.pill.show("SkyDiveLab needs Accessibility permission (menu → Grant Accessibility Permission…)", seconds: 8)
                Runner.appendLog("exit \(code): Accessibility permission may be missing for the hotkey helper.\n")
            } else {
                self.stateText = "Stopped"
            }
            self.statusItem.button?.image = self.icon(running: false)
            self.rebuildMenu()
        }
        rebuildMenu()
        startRunner()
    }

    func icon(running: Bool) -> NSImage? {
        let name = running ? "waveform" : "mic"
        let img = NSImage(systemSymbolName: name, accessibilityDescription: "SkyDiveLab")
        img?.isTemplate = true
        return img
    }

    func startRunner() {
        stopping = false
        do {
            try runner.start(config: config)
            stateText = "Listening on \(hotkeyHint())"
            lastError = nil
        } catch {
            stateText = "Not running"
            lastError = error.localizedDescription
            Runner.appendLog("start failed: \(error.localizedDescription)\n")
            pill.show("SkyDiveLab: \(error.localizedDescription)", seconds: 5)
        }
        statusItem.button?.image = icon(running: runner.running)
        rebuildMenu()
    }

    func stopRunner() {
        stopping = true
        runner.stop()
        stateText = "Stopped"
        statusItem.button?.image = icon(running: false)
        rebuildMenu()
    }

    func hotkeyHint() -> String {
        "⌃⌥Space"
    }

    func rebuildMenu() {
        let menu = NSMenu()
        let status = NSMenuItem(title: "SkyDiveLab — \(stateText)", action: nil, keyEquivalent: "")
        status.isEnabled = false
        menu.addItem(status)
        if let err = lastError {
            let e = NSMenuItem(title: "⚠︎ \(err)", action: nil, keyEquivalent: "")
            e.isEnabled = false
            menu.addItem(e)
        }
        menu.addItem(.separator())
        let toggleTitle = runner.running ? "Stop Listening" : "Start Listening"
        let toggleItem = NSMenuItem(title: toggleTitle, action: #selector(toggleRun), keyEquivalent: "s")
        toggleItem.target = self
        menu.addItem(toggleItem)
        let modeItem = NSMenuItem(title: "Mode", action: nil, keyEquivalent: "")
        let modeMenu = NSMenu()
        for (value, title) in modeTitles {
            let item = NSMenuItem(title: title, action: #selector(chooseMode(_:)), keyEquivalent: "")
            item.target = self
            item.representedObject = value
            item.state = config.mode == value ? .on : .off
            modeMenu.addItem(item)
        }
        modeItem.submenu = modeMenu
        menu.addItem(modeItem)
        menu.addItem(.separator())
        let settingsItem = NSMenuItem(title: "Settings…", action: #selector(openSettings), keyEquivalent: ",")
        settingsItem.target = self
        menu.addItem(settingsItem)
        let axItem = NSMenuItem(title: "Grant Accessibility Permission…",
                                action: #selector(openAccessibility), keyEquivalent: "")
        axItem.target = self
        menu.addItem(axItem)
        let logItem = NSMenuItem(title: "Open Log", action: #selector(openLog), keyEquivalent: "")
        logItem.target = self
        menu.addItem(logItem)
        menu.addItem(.separator())
        let quitItem = NSMenuItem(title: "Quit SkyDiveLab", action: #selector(quit), keyEquivalent: "q")
        quitItem.target = self
        menu.addItem(quitItem)
        statusItem.menu = menu
    }

    @objc func toggleRun() {
        if runner.running { stopRunner() } else { startRunner() }
    }

    @objc func chooseMode(_ sender: NSMenuItem) {
        guard let value = sender.representedObject as? String else { return }
        config.mode = value
        saveConfig(config)
        if runner.running { startRunner() } else { rebuildMenu() }
        pill.show("SkyDiveLab mode: \(modeTitles.first { $0.0 == value }?.1 ?? value)", seconds: 2)
    }

    @objc func openSettings() {
        if settingsController == nil {
            let controller = SettingsController()
            controller.onSave = { [weak self] cfg in
                guard let self = self else { return }
                self.config = cfg
                if self.runner.running { self.startRunner() } else { self.rebuildMenu() }
            }
            settingsController = controller
        }
        settingsController?.load(config)
        settingsController?.window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    @objc func openLog() {
        NSWorkspace.shared.open(logFileURL)
    }

    @objc func openAccessibility() {
        let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility")!
        NSWorkspace.shared.open(url)
    }

    @objc func quit() {
        runner.stop()
        NSApp.terminate(nil)
    }

    func handle(_ event: [String: Any]) {
        let kind = event["kind"] as? String ?? ""
        switch kind {
        case "ready":
            stateText = "Listening on \(hotkeyHint())"
            rebuildMenu()
        case "listening":
            stateText = "Listening…"
            pill.show("Listening…")
        case "transcript":
            let text = event["text"] as? String ?? ""
            stateText = "Heard: \(text)"
            pill.show("Heard: \(text)")
        case "running":
            stateText = "Working…"
            pill.show("Working…")
        case "done":
            let status = event["status"] as? String ?? "error"
            let instruction = event["instruction"] as? String ?? ""
            let ok = event["steps_ok"] as? Int ?? 0
            let total = event["steps_total"] as? Int ?? 0
            let reason = event["reason"] as? String ?? ""
            let calls = event["planner_calls"] as? Int ?? 0
            let network = event["planner_network"] as? Bool ?? false
            let suffix = "\(total > 0 ? "\(ok)/\(total) steps" : reason)"
                + (calls > 0 ? " · \(calls) model call\(calls == 1 ? "" : "s")" : "")
                + (network ? " · net" : "")
            if status == "done" {
                pill.show("✓ \(instruction) — \(suffix)", seconds: 4)
            } else {
                pill.show("✗ \(status): \(instruction) — \(suffix)", seconds: 6)
            }
            stateText = "Listening on \(hotkeyHint())"
            rebuildMenu()
        case "error":
            let reason = event["reason"] as? String ?? "unknown error"
            lastError = reason
            pill.show("Error: \(reason)", seconds: 5)
            rebuildMenu()
        case "no-speech":
            pill.show("No speech heard", seconds: 2)
        case "busy":
            pill.show("Still working…", seconds: 1.5)
        case "stopped":
            stateText = "Stopped"
            rebuildMenu()
        default:
            break
        }
    }

    func applicationWillTerminate(_ notification: Notification) {
        runner.stop()
    }
}

// MARK: - Entry point

let args = CommandLine.arguments
if args.contains("--print-config") {
    print(expandPath(loadConfig().repo_root))
    exit(0)
}

let app = NSApplication.shared
app.setActivationPolicy(.accessory)
let delegate = AppDelegate()
app.delegate = delegate

signal(SIGTERM, SIG_IGN)
signal(SIGINT, SIG_IGN)
var signalSources: [DispatchSourceSignal] = []
for sig in [SIGTERM, SIGINT] {
    let source = DispatchSource.makeSignalSource(signal: sig, queue: .main)
    source.setEventHandler {
        delegate.runner.stop()
        exit(0)
    }
    signalSources.append(source)
    source.resume()
}

app.run()
