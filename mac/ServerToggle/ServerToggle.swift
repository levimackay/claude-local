import AppKit
import Foundation

let sshPath = "/usr/bin/ssh"
let host = "gamingpc"
let remoteScript = "C:\\llama\\server-ctl.ps1"

struct Reply: Codable {
    var ok: Bool?
    var state: String?
    var game: String?
    var model: String?
    var reason: String?
}

enum Command: String {
    case status, on, off

    var timeout: TimeInterval { self == .off ? 30 : 20 }
}

private final class Flag {
    private let lock = NSLock()
    private var value = false
    func set() { lock.lock(); value = true; lock.unlock() }
    var isSet: Bool { lock.lock(); defer { lock.unlock() }; return value }
}

// Blocking; callers keep it off the main thread. Returns nil when the PC can't be reached.
func runRemote(_ command: Command) -> Reply? {
    let process = Process()
    process.executableURL = URL(fileURLWithPath: sshPath)
    process.arguments = [
        "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", host,
        "pwsh", "-NoProfile", "-File", remoteScript, command.rawValue,
    ]
    let pipe = Pipe()
    process.standardOutput = pipe
    process.standardError = FileHandle.nullDevice
    process.standardInput = FileHandle.nullDevice

    do { try process.run() } catch { return nil }

    let timedOut = Flag()
    let killer = DispatchWorkItem {
        timedOut.set()
        process.terminate()
    }
    DispatchQueue.global().asyncAfter(deadline: .now() + command.timeout, execute: killer)

    let data = pipe.fileHandleForReading.readDataToEndOfFile()
    process.waitUntilExit()
    killer.cancel()
    if timedOut.isSet { return nil }

    let text = String(decoding: data, as: UTF8.self)
    guard let line = text.split(whereSeparator: \.isNewline).last(where: { $0.hasPrefix("{") }),
          let reply = try? JSONDecoder().decode(Reply.self, from: Data(line.utf8))
    else { return nil }
    return reply
}

if CommandLine.arguments.contains("--check") {
    if let r = runRemote(.status), r.ok == true {
        print("state=\(r.state ?? "unknown") game=\(r.game ?? "none") model=\(r.model ?? "none")")
    } else {
        print("unreachable")
    }
    exit(0)
}

enum ServerState {
    case checking, on, loading, off, unreachable
}

final class AppDelegate: NSObject, NSApplicationDelegate, NSMenuDelegate {
    private let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
    private let menu = NSMenu()
    private let queue = DispatchQueue(label: "servertoggle.ssh")

    private var state = ServerState.checking
    private var game: String?
    private var model: String?
    private var busy: String?
    private var failure: String?
    private var failureAt = Date.distantPast
    private var loadingSince: Date?
    private var nextPoll: DispatchWorkItem?

    func applicationDidFinishLaunching(_ notification: Notification) {
        menu.delegate = self
        menu.autoenablesItems = false
        item.menu = menu
        item.button?.toolTip = "Gaming PC model server"
        render()
        refresh()
    }

    func menuWillOpen(_ menu: NSMenu) {
        refresh()
    }

    private func refresh() {
        queue.async {
            let reply = runRemote(.status)
            DispatchQueue.main.async { self.apply(reply) }
        }
    }

    private func apply(_ reply: Reply?) {
        if let r = reply, r.ok == true {
            switch r.state {
            case "on": state = .on
            case "loading": state = .loading
            default: state = .off
            }
            game = r.game
            model = r.model
            if failure != nil, Date().timeIntervalSince(failureAt) > 60 { failure = nil }
        } else {
            state = .unreachable
            game = nil
            model = nil
        }
        if state == .loading {
            if loadingSince == nil { loadingSince = Date() }
        } else {
            loadingSince = nil
        }
        render()
        schedulePoll()
    }

    private func schedulePoll() {
        nextPoll?.cancel()
        var delay = 30.0
        if let since = loadingSince, Date().timeIntervalSince(since) < 240 { delay = 3 }
        let work = DispatchWorkItem { [weak self] in self?.refresh() }
        nextPoll = work
        DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: work)
    }

    private func perform(_ command: Command) {
        guard busy == nil else { return }
        busy = command == .on ? "Turning on…" : "Turning off…"
        failure = nil
        render()
        queue.async {
            let reply = runRemote(command)
            DispatchQueue.main.async {
                self.busy = nil
                if let r = reply {
                    if r.ok != true {
                        let why = r.reason ?? "unknown reason"
                        self.failure = "Didn't \(command == .on ? "start" : "stop"): \(why)"
                        self.failureAt = Date()
                    }
                } else {
                    self.failure = "Gaming PC didn't answer"
                    self.failureAt = Date()
                }
                self.render()
                self.refresh()
            }
        }
    }

    @objc private func turnOn() { perform(.on) }
    @objc private func turnOff() { perform(.off) }
    @objc private func refreshNow() { refresh() }
    @objc private func quit() { NSApp.terminate(nil) }

    private func render() {
        let symbol: String
        let title: String
        switch state {
        case .checking: symbol = "circle.dashed"; title = "Checking…"
        case .on: symbol = "circle.fill"; title = "Server on" + (model.map { " · \($0)" } ?? "")
        case .loading: symbol = "circle.dashed"; title = "Server starting…"
        case .off: symbol = "circle"; title = "Server off"
        case .unreachable: symbol = "exclamationmark.circle"; title = "Gaming PC unreachable"
        }
        let image = NSImage(systemSymbolName: symbol, accessibilityDescription: title)
        image?.isTemplate = true
        item.button?.image = image

        menu.removeAllItems()
        menu.addItem(label(busy ?? title))
        if let game = game { menu.addItem(label("Game running: \(game)")) }
        if let failure = failure { menu.addItem(label(failure)) }

        let canOn = state == .off && game == nil && busy == nil
        let canOff = (state == .on || state == .loading) && busy == nil
        menu.addItem(action("Turn Server On", #selector(turnOn), enabled: canOn))
        menu.addItem(action("Turn Server Off", #selector(turnOff), enabled: canOff))
        menu.addItem(.separator())
        menu.addItem(action("Refresh", #selector(refreshNow), enabled: true))
        menu.addItem(action("Quit", #selector(quit), enabled: true))
    }

    private func label(_ text: String) -> NSMenuItem {
        let i = NSMenuItem(title: text, action: nil, keyEquivalent: "")
        i.isEnabled = false
        return i
    }

    private func action(_ text: String, _ sel: Selector, enabled: Bool) -> NSMenuItem {
        let i = NSMenuItem(title: text, action: sel, keyEquivalent: "")
        i.target = self
        i.isEnabled = enabled
        return i
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.accessory)
app.run()
