// CoveyMacHelper：Mac Use 插件放在 Mac 上的桌面助手。
//
// 为什么要单独一个 App：经 ssh 跑的命令归在 sshd 名下，拿不到辅助功能和屏幕录制权限；在非图形会话里问 System Events
// 还会一直卡到超时。所以桌面权限只给这一个 App：它作为 LaunchAgent 跑在用户的图形登录会话里（ProcessType=Interactive，
// 只在 Aqua 会话加载），开发机经 ssh 跑同一个程序的 call 子命令，把一行 JSON 请求经 ~/.covey/mac-helper.sock（0600）
// 交给它，它回一行 JSON。业务编排都在开发机的 mac_use.py 里，这里只做最薄的一层，改得越少，系统给的权限越不会失效。
//
// 护栏在这里独立再查一遍（mac_use.py 先查过一遍）：
//   1. 档位：~/.covey/mac-helper/policy.json 不是桌面操控档、或期限已过，就拒绝看屏幕、读控件树和一切操作；没有这个
//      文件、文件不是自己的或别人能写，都当静默档。期限按这台 Mac 自己的钟从文件修改时间算（ttl），办公主力机最多
//      30 分钟，闲置 Mac 最多 12 小时（开发机用的时候自动续），不受两台机器钟差影响。
//   2. 高危 App（终端、系统设置、钥匙串、密码管理器）按真实 bundle ID 和进程名认：写操作、读密码类 App 的窗口，都要带用户
//      批准的答案号；绝不记住放行。
//   3. 办公主力机（policy.workstation）每次写操作都要带答案号；锁屏或屏幕前没人登录时一律中止。
//   4. 要输入的文字只从 socket 里来；按坐标点之前核对这一点落在目标 App 最上面的窗口里，截图坐标按原分辨率换算、
//      缩放对不上就拒绝；审计日志只记动作、目标 bundle ID、字节数和结果，不记输入的文字、截图或控件里的内容。
//
// 子命令：serve（LaunchAgent 跑它）、call（开发机经 ssh 跑它转交请求）、request-permissions（安装时在 Mac 本机弹一次
// 系统授权）、version。只用系统自带框架，macOS 14 起。

import AppKit
import ApplicationServices
import CoreGraphics
import Foundation
import ImageIO
import ScreenCaptureKit
import UniformTypeIdentifiers

let helperVersion = "1.1.0"
let requestMax = 1 << 20           // 一个请求最多 1 MiB
let textMax = 20_000               // 一次最多输入这么多字
let auditMax: UInt64 = 1 << 20     // 审计日志超过 1 MiB 换一个文件
let defaultTimeout = 10.0          // 单次操作的默认上限（秒），开发机外层超时比它多留 10 秒
let longTimeout = 15.0             // 截屏、读控件树的上限
let capturesKept = 15.0 * 60       // 取回的截图文件在 Mac 上最多留这么久
let inboxKept = 60.0               // 带输入文字的请求文件没人取，最多留这么久
let workstationTTLMax = 30.0 * 60 + 120   // 办公主力机的桌面操控档最多 30 分钟（留 2 分钟误差）
let leaseTTLMax = 12.0 * 3600 + 300       // 闲置 Mac 的桌面操控档一次最多 12 小时，开发机用的时候自动续
let connectionsMax = 8             // 同时处理的连接数，多了直接回「忙」，不把线程池占满

// 高危 App：真实 bundle ID → 类别。改这张表时同步改 mac_use.py 的 HIGH_RISK_BUNDLES（有测试核对两边一致）。
// 终端类也包括能直接跑脚本的（脚本编辑器、自动操作、快捷指令）和带终端面板的编辑器；系统类包括系统授权框和「仍要打开」框。
let highRiskBundles: [String: String] = [
    "com.apple.terminal": "terminal",
    "com.googlecode.iterm2": "terminal",
    "dev.warp.warp-stable": "terminal",
    "com.mitchellh.ghostty": "terminal",
    "org.alacritty": "terminal",
    "net.kovidgoyal.kitty": "terminal",
    "com.github.wez.wezterm": "terminal",
    "com.apple.scripteditor2": "terminal",
    "com.apple.automator": "terminal",
    "com.apple.shortcuts": "terminal",
    "com.microsoft.vscode": "terminal",
    "com.todesktop.230313mzl4w4u92": "terminal",
    "com.apple.systempreferences": "system",
    "com.apple.securityagent": "system",
    "com.apple.usernotificationcenter": "system",
    "com.apple.coreservices.uiagent": "system",
    "com.apple.keychainaccess": "secrets",
    "com.apple.passwords": "secrets",
    "com.1password.1password": "secrets",
    "com.agilebits.onepassword7": "secrets",
    "com.bitwarden.desktop": "secrets",
    "com.lastpass.lastpass": "secrets",
    "com.dashlane.dashlane": "secrets",
    "org.keepassxc.keepassxc": "secrets",
]
// 同一批 App 的进程名（小写），bundle ID 改过或是同名的别的打包也拦住。
let highRiskNames: [String: String] = [
    "terminal": "terminal", "iterm2": "terminal", "iterm": "terminal", "warp": "terminal", "ghostty": "terminal",
    "alacritty": "terminal", "kitty": "terminal", "wezterm": "terminal", "wezterm-gui": "terminal",
    "script editor": "terminal", "automator": "terminal", "shortcuts": "terminal", "visual studio code": "terminal",
    "cursor": "terminal",
    "system settings": "system", "system preferences": "system", "systempreferences": "system",
    "securityagent": "system", "usernotificationcenter": "system", "coreservicesuiagent": "system",
    "keychain access": "secrets", "passwords": "secrets", "1password": "secrets", "1password 7": "secrets",
    "bitwarden": "secrets", "lastpass": "secrets", "dashlane": "secrets", "keepassxc": "secrets",
]

// MARK: - 基础

struct Refusal: Error {
    let code: String
    let kind: String      // blocked：护栏拦下；not_ready：环境没就绪；failed：做了但没成；bad_request：请求写错
    let message: String

    var reply: [String: Any] { ["ok": false, "error_code": code, "kind": kind, "message": message] }
}

func blocked(_ code: String, _ message: String) -> Refusal { Refusal(code: code, kind: "blocked", message: message) }
func notReady(_ code: String, _ message: String) -> Refusal { Refusal(code: code, kind: "not_ready", message: message) }
func failed(_ code: String, _ message: String) -> Refusal { Refusal(code: code, kind: "failed", message: message) }
func badRequest(_ message: String) -> Refusal { Refusal(code: "bad_request", kind: "bad_request", message: message) }

func log(_ text: String) {
    FileHandle.standardError.write(Data("[mac-helper] \(text)\n".utf8))
}

func encode(_ object: [String: Any]) -> Data {
    (try? JSONSerialization.data(withJSONObject: object, options: [.sortedKeys])) ?? Data("{\"ok\":false}".utf8)
}

func clip(_ text: String, _ limit: Int) -> String {
    text.count <= limit ? text : String(text.prefix(limit - 1)) + "…"
}

final class Box<T>: @unchecked Sendable {
    var value: T?
}

/// 等一个回调式的系统接口：最多等 seconds 秒，超时按 code 报错。
func waitFor<T>(_ seconds: Double, _ code: String, _ start: (@escaping (T?, Error?) -> Void) -> Void) throws -> T {
    let box = Box<Result<T, Error>>()
    let done = DispatchSemaphore(value: 0)
    start { value, error in
        if let value {
            box.value = .success(value)
        } else {
            box.value = .failure(error ?? failed(code, "系统没有返回结果"))
        }
        done.signal()
    }
    if done.wait(timeout: .now() + seconds) == .timedOut {
        throw failed(code, "\(Int(seconds)) 秒没完成")
    }
    switch box.value! {
    case .success(let value): return value
    case .failure(let error as Refusal): throw error
    case .failure(let error): throw failed(code, error.localizedDescription)
    }
}

struct Places {
    let socket: String
    let state: String

    var policy: String { state + "/policy.json" }
    var audit: String { state + "/audit.jsonl" }
    var captures: String { state + "/out" }
    var inbox: String { state + "/inbox" }

    static func standard() -> Places {
        let home = NSHomeDirectory()
        return Places(socket: home + "/.covey/mac-helper.sock", state: home + "/.covey/mac-helper")
    }
}

/// 一个请求：入口处解析一次，取字段时按类型取，不认识的类型当没给。
struct Request {
    let raw: [String: Any]

    var action: String { raw["action"] as? String ?? "" }

    func string(_ key: String, max: Int = 512) -> String? {
        guard let text = raw[key] as? String else { return nil }
        return text.count <= max ? text : nil
    }

    func number(_ key: String) -> Double? {
        guard let value = raw[key] as? NSNumber, CFGetTypeID(value) != CFBooleanGetTypeID() else { return nil }
        let number = value.doubleValue
        return number.isFinite ? number : nil
    }

    func bool(_ key: String) -> Bool { raw[key] as? Bool ?? false }

    /// 窗口号、屏幕号这类非负整数：超出范围或不是整数就当没给（不能让坏输入把助手弄崩）。
    func id(_ key: String) -> UInt32? { number(key).flatMap { UInt32(exactly: $0) } }

    /// 限在 [low, high] 里的整数。
    func clamped(_ key: String, _ fallback: Double, _ low: Double, _ high: Double) -> Int {
        Int(min(max(number(key) ?? fallback, low), high))
    }

    /// 用户批准的答案号：开发机核对过是用户本人答的才会带上；这里只认格式，记进审计。
    var approval: String {
        guard let text = raw["approval"] as? String,
              text.range(of: "^[A-Za-z0-9._-]{1,64}$", options: .regularExpression) != nil else { return "" }
        return text
    }

    var timeout: Double { min(max(number("timeout") ?? defaultTimeout, 1), 60) }
}

// MARK: - 档位、会话、审计

struct Policy {
    let mode: String
    let ttl: Double
    let workstation: Bool
    let written: Double      // policy.json 在这台 Mac 上的修改时间

    static let silent = Policy(mode: "silent", ttl: 0, workstation: false, written: 0)

    /// 到期时刻：文件修改时间加 ttl，ttl 按办公主力机 30 分钟、闲置 Mac 12 小时封顶（手改的超长期限不算数）。
    var until: Double { written + min(ttl, workstation ? workstationTTLMax : leaseTTLMax) }

    var desktop: Bool { mode == "desktop" && ttl > 0 && Date().timeIntervalSince1970 < until }

    var json: [String: Any] {
        ["mode": mode, "until": until, "workstation": workstation, "effective": desktop ? "desktop" : "silent"]
    }
}

func readPolicy(_ places: Places) -> Policy {
    var info = stat()
    guard lstat(places.policy, &info) == 0, (info.st_mode & S_IFMT) == S_IFREG, info.st_uid == getuid(),
          info.st_mode & 0o022 == 0,
          let data = FileManager.default.contents(atPath: places.policy),
          let raw = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else {
        return .silent
    }
    let request = Request(raw: raw)
    let mode = request.string("mode") == "desktop" ? "desktop" : "silent"
    return Policy(mode: mode, ttl: max(request.number("ttl") ?? 0, 0), workstation: request.bool("workstation"),
                  written: Double(info.st_mtimespec.tv_sec))
}

/// active / locked / away / unknown：锁屏时会话带 CGSSessionScreenIsLocked，屏幕前没人登录时不在控制台上。
func sessionState() -> String {
    guard let session = CGSessionCopyCurrentDictionary() as? [String: Any] else { return "unknown" }
    if session["CGSSessionScreenIsLocked"] as? Bool == true { return "locked" }
    if session["kCGSSessionOnConsoleKey"] as? Bool != true { return "away" }
    return "active"
}

func requireActiveScreen() throws {
    switch sessionState() {
    case "active": return
    case "locked": throw notReady("screen_locked", "Mac 已锁屏，没动")
    case "away": throw notReady("screen_away", "Mac 屏幕前没人登录，没动")
    default: throw notReady("screen_unknown", "看不出 Mac 的登录会话，没动")
    }
}

final class Audit {
    private let path: String
    private let lock = NSLock()

    init(path: String) { self.path = path }

    /// 一行一次：只记动作、目标 bundle ID、输入的字节数、结果和答案号，绝不记输入的文字、截图或控件内容。
    func write(_ request: Request, ok: Bool, code: String) {
        var row: [String: Any] = ["at": Int(Date().timeIntervalSince1970), "action": request.action, "ok": ok]
        if let op = request.string("op", max: 32) { row["op"] = op }
        if let bundle = request.string("bundle_id", max: 200) { row["bundle_id"] = bundle }
        if let text = request.string("text", max: textMax) { row["payload_bytes"] = text.utf8.count }
        if !code.isEmpty { row["error_code"] = code }
        if !request.approval.isEmpty { row["approval"] = request.approval }
        var line = encode(row)
        line.append(10)
        lock.lock()
        defer { lock.unlock() }
        if let size = (try? FileManager.default.attributesOfItem(atPath: path))?[.size] as? UInt64, size > auditMax {
            _ = rename(path, path + ".1")
        }
        let fd = open(path, O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0o600)
        guard fd >= 0 else { return log("audit: cannot open (errno \(errno))") }
        line.withUnsafeBytes { _ = Darwin.write(fd, $0.baseAddress, $0.count) }
        close(fd)
    }
}

/// 操作期间让 Mac 别睡：caffeinate -dimsu -t 600 -w <助手 pid>，助手退出或 10 分钟没再操作就自己结束。
/// 办公主力机前面坐着人，只保持不睡（-ims），不压显示器休眠、不假装有人操作，用户自己的自动锁屏照常生效。
final class Awake {
    private var process: Process?
    private var started = Date.distantPast
    private let lock = NSLock()

    func hold(workstation: Bool) {
        lock.lock()
        defer { lock.unlock() }
        if let running = process, running.isRunning {
            if Date().timeIntervalSince(started) < 60 { return }
            running.terminate()
        }
        let next = Process()
        next.executableURL = URL(fileURLWithPath: "/usr/bin/caffeinate")
        next.arguments = [workstation ? "-ims" : "-dimsu", "-t", "600", "-w", String(getpid())]
        do {
            try next.run()
            process = next
            started = Date()
        } catch {
            log("caffeinate did not start: \(error.localizedDescription)")
        }
    }
}

// MARK: - App 与窗口

func appFor(_ request: Request) throws -> NSRunningApplication {
    guard let bundle = request.string("bundle_id", max: 200), !bundle.isEmpty else {
        throw badRequest("要写明目标 App 的 bundle_id")
    }
    guard let app = NSRunningApplication.runningApplications(withBundleIdentifier: bundle).first(where: { !$0.isTerminated })
    else { throw notReady("app_not_running", "\(bundle) 没在运行") }
    return app
}

/// 按真实 bundle ID 和进程名认高危 App，返回类别（terminal / system / secrets），不是就 nil。
func riskOf(_ app: NSRunningApplication) -> String? {
    if let bundle = app.bundleIdentifier?.lowercased(), let risk = highRiskBundles[bundle] { return risk }
    let names = [app.localizedName, app.executableURL?.lastPathComponent,
                 app.bundleURL?.deletingPathExtension().lastPathComponent]
    for name in names.compactMap({ $0?.lowercased() }) {
        if let risk = highRiskNames[name] { return risk }
    }
    return nil
}

func riskOf(pid: pid_t) -> String? {
    NSRunningApplication(processIdentifier: pid).flatMap { riskOf($0) }
}

struct Window {
    let id: UInt32
    let pid: pid_t
    let layer: Int
    let bounds: CGRect
    let alpha: Double
    let owner: String
    let title: String
}

/// 屏幕上的窗口，从前到后。标题要屏幕录制权限才有，没有时是空的。
func onScreenWindows() -> [Window] {
    guard let rows = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID)
        as? [[String: Any]] else { return [] }
    return rows.compactMap { row in
        guard let id = (row[kCGWindowNumber as String] as? NSNumber)?.uint32Value,
              let pid = (row[kCGWindowOwnerPID as String] as? NSNumber)?.int32Value,
              let bounds = row[kCGWindowBounds as String] as? NSDictionary,
              let rect = CGRect(dictionaryRepresentation: bounds as CFDictionary) else { return nil }
        return Window(id: id, pid: pid, layer: (row[kCGWindowLayer as String] as? NSNumber)?.intValue ?? 0, bounds: rect,
                      alpha: (row[kCGWindowAlpha as String] as? NSNumber)?.doubleValue ?? 1,
                      owner: row[kCGWindowOwnerName as String] as? String ?? "",
                      title: row[kCGWindowName as String] as? String ?? "")
    }
}

func appWindows(_ pid: pid_t, _ windows: [Window]) -> [Window] {
    windows.filter { $0.pid == pid && $0.layer == 0 && $0.alpha > 0.01 && $0.bounds.width > 1 && $0.bounds.height > 1 }
}

func rectJSON(_ rect: CGRect) -> [Double] {
    [rect.origin.x, rect.origin.y, rect.size.width, rect.size.height].map { (Double($0) * 100).rounded() / 100 }
}

/// 点 point 所在的那块屏幕的缩放（物理像素 / 点）。
func scaleAt(_ point: CGPoint) -> Double? {
    var count: UInt32 = 0
    var display: CGDirectDisplayID = 0
    guard CGGetDisplaysWithPoint(point, 1, &display, &count) == .success, count > 0 else { return nil }
    return scaleOf(display)
}

func scaleOf(_ display: CGDirectDisplayID) -> Double {
    let bounds = CGDisplayBounds(display)
    guard let mode = CGDisplayCopyDisplayMode(display), bounds.width > 0 else { return 1 }
    return Double(mode.pixelWidth) / Double(bounds.width)
}

func displaysJSON() -> [[String: Any]] {
    var count: UInt32 = 0
    guard CGGetActiveDisplayList(0, nil, &count) == .success, count > 0 else { return [] }
    var ids = [CGDirectDisplayID](repeating: 0, count: Int(count))
    guard CGGetActiveDisplayList(count, &ids, &count) == .success else { return [] }
    return ids.prefix(Int(count)).map { id -> [String: Any] in
        let bounds = CGDisplayBounds(id)
        let mode = CGDisplayCopyDisplayMode(id)
        return ["id": Int(id), "main": CGDisplayIsMain(id) != 0, "frame": rectJSON(bounds),
                "pixel_width": mode?.pixelWidth ?? Int(CGDisplayPixelsWide(id)),
                "pixel_height": mode?.pixelHeight ?? Int(CGDisplayPixelsHigh(id)),
                "scale": scaleOf(id), "asleep": CGDisplayIsAsleep(id) != 0]
    }
}

// MARK: - 辅助功能（AXUIElement）

func axValue(_ element: AXUIElement, _ name: String) -> AnyObject? {
    var value: AnyObject?
    return AXUIElementCopyAttributeValue(element, name as CFString, &value) == .success ? value : nil
}

func axString(_ element: AXUIElement, _ name: String) -> String? {
    guard let text = axValue(element, name) as? String, !text.isEmpty else { return nil }
    return text
}

func axChildren(_ element: AXUIElement, _ name: String = "AXChildren") -> [AXUIElement] {
    axValue(element, name) as? [AXUIElement] ?? []
}

func axFrame(_ element: AXUIElement) -> CGRect? {
    guard let position = axValue(element, "AXPosition"), let size = axValue(element, "AXSize"),
          CFGetTypeID(position) == AXValueGetTypeID(), CFGetTypeID(size) == AXValueGetTypeID() else { return nil }
    var origin = CGPoint.zero
    var extent = CGSize.zero
    guard AXValueGetValue(position as! AXValue, .cgPoint, &origin),
          AXValueGetValue(size as! AXValue, .cgSize, &extent) else { return nil }
    return CGRect(origin: origin, size: extent)
}

func axActions(_ element: AXUIElement) -> [String] {
    var names: CFArray?
    guard AXUIElementCopyActionNames(element, &names) == .success, let list = names as? [String] else { return [] }
    return list
}

func requireAccessibility() throws {
    if !AXIsProcessTrusted() {
        throw notReady("no_accessibility", "助手还没有辅助功能权限：系统设置 › 隐私与安全性 › 辅助功能 里打开 CoveyMacHelper")
    }
}

func appElement(_ app: NSRunningApplication) -> AXUIElement {
    let element = AXUIElementCreateApplication(app.processIdentifier)
    AXUIElementSetMessagingTimeout(element, 2.0)
    return element
}

func sameFrame(_ a: CGRect, _ b: CGRect) -> Bool {
    abs(a.minX - b.minX) <= 2 && abs(a.minY - b.minY) <= 2 && abs(a.width - b.width) <= 2 && abs(a.height - b.height) <= 2
}

/// 一个 AX 窗口对应的屏幕窗口号（位置和大小一样的那个），对不上是 nil。
func windowNumber(_ window: AXUIElement, _ screen: [Window]) -> UInt32? {
    guard let frame = axFrame(window) else { return nil }
    return screen.first { sameFrame($0.bounds, frame) }?.id
}

/// 控件的路径编号：w<屏幕窗口号>/<子控件序号>/…（窗口顺序随焦点变，所以按窗口号认），认不出窗口号的用 x<序号>，
/// 菜单栏是 m/…。读控件树时给出，操作时照着找回同一个控件，再核对角色。
func resolve(_ app: AXUIElement, _ pid: pid_t, _ path: String) throws -> AXUIElement {
    let parts = path.split(separator: "/").map(String.init)
    guard let head = parts.first else { throw badRequest("控件编号是空的") }
    var element: AXUIElement
    if head == "m" {
        guard let bar = axValue(app, "AXMenuBar"), CFGetTypeID(bar) == AXUIElementGetTypeID() else {
            throw failed("element_stale", "这个 App 没有菜单栏")
        }
        element = bar as! AXUIElement
    } else if head.hasPrefix("w"), let number = UInt32(head.dropFirst()) {
        guard let target = onScreenWindows().first(where: { $0.id == number && $0.pid == pid }),
              let window = axChildren(app, "AXWindows").first(where: { axFrame($0).map { sameFrame($0, target.bounds) } ?? false })
        else { throw failed("element_stale", "窗口 \(head) 已经不在屏幕上了，重新读控件树") }
        element = window
    } else if head.hasPrefix("x"), let index = Int(head.dropFirst()) {
        let windows = axChildren(app, "AXWindows")
        guard index >= 0, index < windows.count else { throw failed("element_stale", "窗口 \(head) 已经不在了，重新读控件树") }
        element = windows[index]
    } else {
        throw badRequest("控件编号要以 w、x 或 m 开头")
    }
    for part in parts.dropFirst() {
        let children = axChildren(element)
        guard let index = Int(part), index >= 0, index < children.count else {
            throw failed("element_stale", "控件 \(path) 已经变了，重新读控件树")
        }
        element = children[index]
    }
    return element
}

struct TreeBudget {
    let maxNodes: Int
    let maxDepth: Int
    let maxChars: Int
    let maxVisits: Int
    let deadline: Date
    let query: String
    var nodes: [[String: Any]] = []
    var chars = 0
    var visited = 0
    var stopped = ""
}

func describe(_ element: AXUIElement, id: String, depth: Int) -> [String: Any] {
    var node: [String: Any] = ["id": id, "depth": depth, "role": axString(element, "AXRole") ?? ""]
    let subrole = axString(element, "AXSubrole")
    for (key, name) in [("title", "AXTitle"), ("description", "AXDescription"), ("identifier", "AXIdentifier"),
                        ("placeholder", "AXPlaceholderValue")] {
        if let text = axString(element, name) { node[key] = clip(text, 160) }
    }
    if let subrole { node["subrole"] = subrole }
    if subrole == "AXSecureTextField" {
        node["value_hidden"] = true          // 密码框的内容永远不读出来
    } else if let text = axValue(element, "AXValue") as? String, !text.isEmpty {
        node["value"] = clip(text, 200)
    } else if let number = axValue(element, "AXValue") as? NSNumber {
        node["value"] = number.doubleValue
    }
    if axValue(element, "AXEnabled") as? Bool == false { node["enabled"] = false }
    if axValue(element, "AXFocused") as? Bool == true { node["focused"] = true }
    if let frame = axFrame(element) { node["frame"] = rectJSON(frame) }
    let actions = axActions(element)
    if !actions.isEmpty { node["actions"] = Array(actions.prefix(6)) }
    return node
}

func matches(_ node: [String: Any], _ query: String) -> Bool {
    for key in ["title", "description", "identifier", "placeholder", "role", "subrole", "value"] {
        if let text = node[key] as? String, text.lowercased().contains(query) { return true }
    }
    return false
}

/// 深度优先读控件树，到了节点数、深度、字数或时间上限就停，停在哪由 stopped 说明（不悄悄截掉）。
func walk(_ element: AXUIElement, id: String, depth: Int, budget: inout TreeBudget) {
    if !budget.stopped.isEmpty { return }
    if budget.visited >= budget.maxVisits { budget.stopped = "max_visits"; return }
    if Date() > budget.deadline { budget.stopped = "deadline"; return }
    budget.visited += 1
    let node = describe(element, id: id, depth: depth)
    if budget.query.isEmpty || matches(node, budget.query) {
        let size = encode(node).count
        if budget.nodes.count >= budget.maxNodes { budget.stopped = "max_nodes"; return }
        if budget.chars + size > budget.maxChars { budget.stopped = "max_chars"; return }
        budget.nodes.append(node)
        budget.chars += size
    }
    if depth >= budget.maxDepth { return }
    for (index, child) in axChildren(element).enumerated() {
        walk(child, id: "\(id)/\(index)", depth: depth + 1, budget: &budget)
        if !budget.stopped.isEmpty { return }
    }
}

// MARK: - 截屏（ScreenCaptureKit，原分辨率）

func shareableContent() throws -> SCShareableContent {
    try waitFor(longTimeout, "capture_failed") { done in
        SCShareableContent.getExcludingDesktopWindows(false, onScreenWindowsOnly: true, completionHandler: done)
    }
}

func captureImage(_ filter: SCContentFilter, width: Int, height: Int) throws -> CGImage {
    let config = SCStreamConfiguration()
    config.width = width
    config.height = height
    config.showsCursor = false
    config.captureResolution = .best
    config.ignoreShadowsSingleWindow = true
    return try waitFor(longTimeout, "capture_failed") { done in
        SCScreenshotManager.captureImage(contentFilter: filter, configuration: config, completionHandler: done)
    }
}

func writeJPEG(_ image: CGImage, _ path: String) throws {
    guard let target = CGImageDestinationCreateWithURL(URL(fileURLWithPath: path) as CFURL,
                                                       UTType.jpeg.identifier as CFString, 1, nil) else {
        throw failed("capture_failed", "写不了截图文件")
    }
    CGImageDestinationAddImage(target, image, [kCGImageDestinationLossyCompressionQuality: 0.85] as CFDictionary)
    guard CGImageDestinationFinalize(target) else { throw failed("capture_failed", "写不了截图文件") }
}

/// 删掉 folder 里超过 age 秒没动的文件（取走以后没删干净的截图、没人取的请求文件）。
func dropOld(_ folder: String, _ age: Double) {
    let cutoff = Date().addingTimeInterval(-age)
    for name in (try? FileManager.default.contentsOfDirectory(atPath: folder)) ?? [] {
        let path = folder + "/" + name
        if let at = (try? FileManager.default.attributesOfItem(atPath: path))?[.modificationDate] as? Date, at < cutoff {
            try? FileManager.default.removeItem(atPath: path)
        }
    }
}

// MARK: - 前台操作（CGEvent）

let keyCodes: [String: CGKeyCode] = [
    "return": 36, "enter": 76, "tab": 48, "space": 49, "delete": 51, "backspace": 51, "forwarddelete": 117,
    "escape": 53, "esc": 53, "left": 123, "right": 124, "down": 125, "up": 126, "home": 115, "end": 119,
    "pageup": 116, "pagedown": 121,
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11, "q": 12, "w": 13,
    "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "=": 24, "9": 25,
    "7": 26, "-": 27, "8": 28, "0": 29, "]": 30, "o": 31, "u": 32, "[": 33, "i": 34, "p": 35, "l": 37, "j": 38,
    "'": 39, "k": 40, ";": 41, "\\": 42, ",": 43, "/": 44, "n": 45, "m": 46, ".": 47, "`": 50,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98, "f8": 100, "f9": 101, "f10": 109,
    "f11": 103, "f12": 111,
]
let modifierFlags: [String: CGEventFlags] = [
    "cmd": .maskCommand, "command": .maskCommand, "shift": .maskShift, "alt": .maskAlternate,
    "option": .maskAlternate, "opt": .maskAlternate, "ctrl": .maskControl, "control": .maskControl,
    "fn": .maskSecondaryFn,
]

func parseKeys(_ combo: String) throws -> (CGKeyCode, CGEventFlags) {
    var flags: CGEventFlags = []
    var key: CGKeyCode?
    for part in combo.lowercased().split(separator: "+").map({ $0.trimmingCharacters(in: .whitespaces) }) {
        if let flag = modifierFlags[part] {
            flags.insert(flag)
        } else if key == nil, let code = keyCodes[part] {
            key = code
        } else {
            throw badRequest("认不出按键 \(part)")
        }
    }
    guard let key else { throw badRequest("按键组合里没有主键") }
    return (key, flags)
}

let eventSource = CGEventSource(stateID: .hidSystemState)

func postMouse(_ type: CGEventType, _ point: CGPoint, _ button: CGMouseButton, clicks: Int64 = 1) {
    guard let event = CGEvent(mouseEventSource: eventSource, mouseType: type, mouseCursorPosition: point,
                              mouseButton: button) else { return }
    event.setIntegerValueField(.mouseEventClickState, value: clicks)
    event.post(tap: .cghidEventTap)
}

func click(_ point: CGPoint, op: String) {
    let right = op == "right_click"
    let (down, up): (CGEventType, CGEventType) = right ? (.rightMouseDown, .rightMouseUp) : (.leftMouseDown, .leftMouseUp)
    let button: CGMouseButton = right ? .right : .left
    postMouse(.mouseMoved, point, button)
    usleep(30_000)
    for count in 1...(op == "double_click" ? 2 : 1) {
        postMouse(down, point, button, clicks: Int64(count))
        usleep(20_000)
        postMouse(up, point, button, clicks: Int64(count))
        usleep(40_000)
    }
}

/// 按 Unicode 一段段打字（每段最多 16 个 UTF-16 码元，不拆开代理对），不经剪贴板。每段之前核对键盘焦点还在目标
/// App、屏幕没锁：中途弹出对话框或用户切走了，剩下的字不打进别处，停下并说打到了第几个字。
func typeText(_ text: String, _ pid: pid_t) throws {
    let units = Array(text.utf16)
    var start = 0
    while start < units.count {
        if focusedPid() != pid || sessionState() != "active" {
            let typed = String(decoding: units[0..<start], as: UTF16.self).count
            throw failed("interrupted", "打到第 \(typed) 个字时键盘焦点离开了目标 App（或屏幕锁了），后面的没打")
        }
        var end = min(start + 16, units.count)
        if end < units.count, UTF16.isLeadSurrogate(units[end - 1]) { end -= 1 }
        let chunk = Array(units[start..<end])
        for down in [true, false] {
            guard let event = CGEvent(keyboardEventSource: eventSource, virtualKey: 0, keyDown: down) else { continue }
            event.keyboardSetUnicodeString(stringLength: chunk.count, unicodeString: chunk)
            event.post(tap: .cghidEventTap)
        }
        usleep(8_000)
        start = end
    }
}

func pressKeys(_ key: CGKeyCode, _ flags: CGEventFlags) {
    for down in [true, false] {
        guard let event = CGEvent(keyboardEventSource: eventSource, virtualKey: key, keyDown: down) else { continue }
        event.flags = flags
        event.post(tap: .cghidEventTap)
        usleep(20_000)
    }
}

func scroll(_ point: CGPoint, dx: Int32, dy: Int32) {
    postMouse(.mouseMoved, point, .left)
    guard let event = CGEvent(scrollWheelEvent2Source: eventSource, units: .line, wheelCount: 2, wheel1: dy,
                              wheel2: dx, wheel3: 0) else { return }
    event.location = point
    event.post(tap: .cghidEventTap)
}

func focusedPid() -> pid_t? {
    guard let focused = axValue(AXUIElementCreateSystemWide(), "AXFocusedApplication"),
          CFGetTypeID(focused) == AXUIElementGetTypeID() else { return nil }
    var pid: pid_t = 0
    return AXUIElementGetPid(focused as! AXUIElement, &pid) == .success ? pid : nil
}

/// 把目标 App 提到前面（前台操作才用）：先经辅助功能设 AXFrontmost，再请系统激活，最多等 1.5 秒确认键盘焦点到了它。
func bringForward(_ app: NSRunningApplication) -> Bool {
    if focusedPid() == app.processIdentifier { return true }
    AXUIElementSetAttributeValue(appElement(app), "AXFrontmost" as CFString, kCFBooleanTrue)
    _ = app.activate(options: [])
    for _ in 0..<15 {
        usleep(100_000)
        if focusedPid() == app.processIdentifier { return true }
    }
    return false
}

/// 按坐标操作前的核对：这一点在目标 App 的某个窗口里（任何一层，菜单和弹出面板也算），而且这一点实际接收点击的是它：
/// 先按辅助功能的命中测试认（透明的浮层窗口不接点击，不会误判），认不出再退回看这一点最上面的屏幕窗口。
func checkPoint(_ point: CGPoint, _ app: NSRunningApplication) throws {
    let pid = app.processIdentifier
    let windows = onScreenWindows()
    guard windows.contains(where: { $0.pid == pid && $0.alpha > 0.01 && $0.bounds.contains(point) }) else {
        throw blocked("outside_window", "坐标 (\(Int(point.x)), \(Int(point.y))) 不在 \(app.bundleIdentifier ?? "目标 App") 的窗口里，没点")
    }
    var hit: AXUIElement?
    var owner: pid_t = 0
    if AXUIElementCopyElementAtPosition(AXUIElementCreateSystemWide(), Float(point.x), Float(point.y), &hit) == .success,
       let hit, AXUIElementGetPid(hit, &owner) == .success {
        if owner == pid { return }
        let name = NSRunningApplication(processIdentifier: owner)?.localizedName ?? "别的 App"
        throw blocked("occluded", "这一点被 \(name) 挡住了，没点")
    }
    guard let top = windows.first(where: { $0.alpha > 0.01 && $0.bounds.contains(point) }), top.pid == pid else {
        throw blocked("occluded", "这一点被别的窗口挡住了，没点")
    }
}

/// 按截图点的时候，截图里的那个窗口现在还得在原处、原大小，点也要落在它里面；挪过就重新截。
func checkShotWindow(_ request: Request, _ point: CGPoint, _ app: NSRunningApplication) throws {
    guard let number = request.id("shot_window") else { return }
    guard let window = onScreenWindows().first(where: { $0.id == number && $0.pid == app.processIdentifier }) else {
        throw blocked("window_moved", "截图里的那个窗口已经不在屏幕上了，重新截一张")
    }
    if let x = request.number("shot_x"), let y = request.number("shot_y"), let w = request.number("shot_w"),
       let h = request.number("shot_h"), !sameFrame(window.bounds, CGRect(x: x, y: y, width: w, height: h)) {
        throw blocked("window_moved", "截图以后窗口挪动或缩放过，重新截一张再点")
    }
    guard window.bounds.contains(point) else {
        throw blocked("outside_window", "这一点不在截图的那个窗口里，没点")
    }
}

/// 截图像素换算成屏幕坐标时用的缩放要和现在这块屏幕一致；不一致说明截图被缩过或屏幕缩放改了，坐标会错位。
func checkScale(_ request: Request, _ point: CGPoint) throws {
    guard let expected = request.number("shot_scale") else { return }
    guard let actual = scaleAt(point), abs(actual - expected) < 0.01 else {
        throw blocked("scale_mismatch", "截图的缩放和现在的屏幕对不上（截图 \(expected)），重新截一张再点")
    }
}

// MARK: - 动作

final class Helper {
    let places: Places
    let audit: Audit
    let awake = Awake()
    let gate = NSLock()    // 操作一次一个；ping、permissions、policy 不排队

    init(places: Places) {
        self.places = places
        self.audit = Audit(path: places.audit)
    }

    func handle(_ request: Request) -> [String: Any] {
        do {
            var reply = try run(request)
            reply["ok"] = true
            if request.action != "ping" { audit.write(request, ok: true, code: "") }
            return reply
        } catch let refusal as Refusal {
            audit.write(request, ok: false, code: refusal.code)
            return refusal.reply
        } catch {
            audit.write(request, ok: false, code: "failed")
            return failed("failed", error.localizedDescription).reply
        }
    }

    func run(_ request: Request) throws -> [String: Any] {
        switch request.action {
        case "ping":
            return ["version": helperVersion, "pid": Int(getpid())]
        case "permissions":
            return ["version": helperVersion, "accessibility": AXIsProcessTrusted(),
                    "screen_recording": CGPreflightScreenCaptureAccess(), "session": sessionState(),
                    "policy": readPolicy(places).json, "bundle_id": Bundle.main.bundleIdentifier ?? ""]
        case "policy":
            return ["policy": readPolicy(places).json]
        case "screen_state", "capture", "ax_tree", "ax_act", "gui_act":
            let policy = readPolicy(places)
            guard policy.desktop else {
                throw blocked("silent_mode", "这台 Mac 现在是静默档（或桌面操控档的限时已过），助手不看屏幕、不动界面")
            }
            // 请求带着 call 端写的截止时刻：排队等锁等过了，开发机那头已经放弃，这时再点、再打字就成了重复操作
            let now = Date().timeIntervalSince1970
            let expires = request.number("expires_at") ?? now + 20
            guard gate.lock(before: Date(timeIntervalSince1970: min(expires, now + 20))) else {
                throw failed("busy", "助手正在做上一件事，稍后再试")
            }
            defer { gate.unlock() }
            if Date().timeIntervalSince1970 > expires {
                throw failed("expired", "排到的时候开发机那头已经不等了，没做")
            }
            switch request.action {
            case "screen_state": return try screenState()
            case "capture": return try capture(request, policy)
            case "ax_tree": return try tree(request)
            case "ax_act": return try axAct(request, policy)
            default: return try guiAct(request, policy)
            }
        default:
            throw badRequest("不认识的动作 \(request.action)")
        }
    }

    func requireApproval(_ request: Request, _ why: String) throws {
        if request.approval.isEmpty { throw blocked("needs_approval", why) }
    }

    /// 写操作的放行：高危 App 永远要答案号；办公主力机每次写都要答案号。
    func checkWrite(_ request: Request, _ app: NSRunningApplication, _ policy: Policy) throws {
        if let risk = riskOf(app) {
            try requireApproval(request, "\(app.bundleIdentifier ?? app.localizedName ?? "这个 App") 是高危 App（\(risk)），每次都要用户批准")
        }
        if policy.workstation {
            try requireApproval(request, "这台是办公主力机，桌面上的每个写操作都要用户批准")
        }
    }

    func screenState() throws -> [String: Any] {
        try requireActiveScreen()
        let windows = onScreenWindows()
        var apps: [pid_t: NSRunningApplication] = [:]
        let rows: [[String: Any]] = windows.filter { $0.layer == 0 && $0.alpha > 0.01 }.prefix(60).map { window in
            let app = apps[window.pid] ?? NSRunningApplication(processIdentifier: window.pid)
            apps[window.pid] = app
            var row: [String: Any] = ["id": Int(window.id), "app": window.owner, "bundle_id": app?.bundleIdentifier ?? "",
                                      "frame": rectJSON(window.bounds)]
            if !window.title.isEmpty, app.flatMap({ riskOf($0) }) != "secrets" { row["title"] = clip(window.title, 120) }
            return row
        }
        var front: [String: Any] = [:]
        if let pid = focusedPid(), let app = NSRunningApplication(processIdentifier: pid) {
            front = ["bundle_id": app.bundleIdentifier ?? "", "name": app.localizedName ?? "", "pid": Int(pid)]
        }
        let shown = windows.filter { $0.layer == 0 && $0.alpha > 0.01 }.count
        return ["session": sessionState(), "displays": displaysJSON(), "frontmost": front, "windows": rows,
                "windows_total": shown, "windows_omitted": max(0, shown - rows.count)]
    }

    func capture(_ request: Request, _ policy: Policy) throws -> [String: Any] {
        try requireActiveScreen()
        guard CGPreflightScreenCaptureAccess() else {
            throw notReady("no_screen_recording", "助手还没有屏幕录制权限：系统设置 › 隐私与安全性 › 屏幕与系统录音 里打开 CoveyMacHelper")
        }
        let windows = onScreenWindows()
        let content = try shareableContent()
        let filter: SCContentFilter
        let frame: CGRect
        var info: [String: Any]
        if request.bool("full") {
            let wanted = request.id("display_id") ?? CGMainDisplayID()
            guard let display = content.displays.first(where: { $0.displayID == wanted }) else {
                throw notReady("no_display", "没有这块屏幕")
            }
            frame = CGDisplayBounds(wanted)
            let secrets = windows.filter { $0.alpha > 0.01 && $0.bounds.intersects(frame) && riskOf(pid: $0.pid) == "secrets" }
            if !secrets.isEmpty {
                try requireApproval(request, "屏幕上开着密码类 App（\(secrets[0].owner)）的窗口，整屏截图要用户批准")
            }
            filter = SCContentFilter(display: display, excludingWindows: [])
            info = ["kind": "display", "display_id": Int(wanted)]
        } else {
            let app = try appFor(request)
            if riskOf(app) == "secrets" {
                try requireApproval(request, "\(app.bundleIdentifier ?? "这个 App") 是密码类 App，截它的窗口要用户批准")
            }
            let own = appWindows(app.processIdentifier, windows)
            let wanted = request.id("window_id")
            guard let picked = wanted == nil ? own.first : own.first(where: { $0.id == wanted }) else {
                throw notReady("no_window", "\(app.bundleIdentifier ?? "这个 App") 没有看得见的窗口")
            }
            guard let window = content.windows.first(where: { $0.windowID == picked.id }) else {
                throw notReady("no_window", "这个窗口已经不在屏幕上了")
            }
            frame = picked.bounds
            filter = SCContentFilter(desktopIndependentWindow: window)
            info = ["kind": "window", "window_id": Int(picked.id), "bundle_id": app.bundleIdentifier ?? ""]
        }
        awake.hold(workstation: policy.workstation)
        let scale = Double(filter.pointPixelScale)
        let image = try captureImage(filter, width: Int((frame.width * scale).rounded()),
                                     height: Int((frame.height * scale).rounded()))
        try FileManager.default.createDirectory(atPath: places.captures, withIntermediateDirectories: true)
        dropOld(places.captures, capturesKept)
        let path = places.captures + "/cap-\(UUID().uuidString.lowercased()).jpg"
        try writeJPEG(image, path)
        info["path"] = path
        info["origin"] = [Double(frame.origin.x), Double(frame.origin.y)]
        info["size"] = [Double(frame.width), Double(frame.height)]
        info["width_px"] = image.width
        info["height_px"] = image.height
        // 实际像素宽和点宽之比才是换算坐标用的缩放，按它算，不按请求时估的
        info["scale"] = frame.width > 0 ? Double(image.width) / Double(frame.width) : scale
        return info
    }

    func tree(_ request: Request) throws -> [String: Any] {
        try requireActiveScreen()
        try requireAccessibility()
        let app = try appFor(request)
        if riskOf(app) == "secrets" {
            try requireApproval(request, "\(app.bundleIdentifier ?? "这个 App") 是密码类 App，读它的控件要用户批准")
        }
        let element = appElement(app)
        var budget = TreeBudget(
            maxNodes: request.clamped("max_nodes", 400, 1, 1500),
            maxDepth: request.clamped("max_depth", 30, 1, 60),
            maxChars: request.clamped("max_chars", 60_000, 2_000, 400_000),
            maxVisits: 20_000, deadline: Date().addingTimeInterval(min(request.timeout, longTimeout)),
            query: (request.string("query", max: 200) ?? "").lowercased())
        let screen = onScreenWindows().filter { $0.pid == app.processIdentifier }
        let wanted = request.id("window_id")
        if request.raw["window_id"] != nil, wanted.map({ id in screen.contains { $0.id == id } }) != true {
            throw notReady("no_window", "这个窗口已经不在屏幕上了")
        }
        for (index, window) in axChildren(element, "AXWindows").enumerated() {
            let number = windowNumber(window, screen)
            if let wanted, number != wanted { continue }
            walk(window, id: number.map { "w\($0)" } ?? "x\(index)", depth: 0, budget: &budget)
        }
        if request.bool("menus"), budget.stopped.isEmpty,
           let bar = axValue(element, "AXMenuBar"), CFGetTypeID(bar) == AXUIElementGetTypeID() {
            walk(bar as! AXUIElement, id: "m", depth: 0, budget: &budget)
        }
        return ["bundle_id": app.bundleIdentifier ?? "", "pid": Int(app.processIdentifier), "nodes": budget.nodes,
                "visited": budget.visited, "truncated": !budget.stopped.isEmpty, "stopped": budget.stopped]
    }

    func axAct(_ request: Request, _ policy: Policy) throws -> [String: Any] {
        try requireActiveScreen()
        try requireAccessibility()
        let app = try appFor(request)
        try checkWrite(request, app, policy)
        guard let path = request.string("element", max: 200) else { throw badRequest("要写明控件编号 element") }
        guard let expected = request.string("role", max: 64), !expected.isEmpty else {
            throw badRequest("要带控件的角色 role（读控件树时给的），对不上就不动")
        }
        let element = try resolve(appElement(app), app.processIdentifier, path)
        let role = axString(element, "AXRole") ?? ""
        if expected != role {
            throw failed("element_stale", "控件 \(path) 现在是 \(role)，不是 \(expected)，重新读控件树")
        }
        let op = request.string("op", max: 32) ?? ""
        awake.hold(workstation: policy.workstation)
        let result: AXError
        switch op {
        case "press": result = AXUIElementPerformAction(element, "AXPress" as CFString)
        case "confirm": result = AXUIElementPerformAction(element, "AXConfirm" as CFString)
        case "show_menu": result = AXUIElementPerformAction(element, "AXShowMenu" as CFString)
        case "raise": result = AXUIElementPerformAction(element, "AXRaise" as CFString)
        case "focus": result = AXUIElementSetAttributeValue(element, "AXFocused" as CFString, kCFBooleanTrue)
        case "set_value":
            guard let text = request.string("text", max: textMax) else { throw badRequest("set_value 要带 text") }
            var settable = DarwinBoolean(false)
            guard AXUIElementIsAttributeSettable(element, "AXValue" as CFString, &settable) == .success,
                  settable.boolValue else {
                throw failed("not_settable", "控件 \(path)（\(role)）不能直接写值，改用前台输入")
            }
            result = AXUIElementSetAttributeValue(element, "AXValue" as CFString, text as CFString)
        default:
            throw badRequest("后台操作只有 press、confirm、show_menu、raise、focus、set_value")
        }
        guard result == .success else {
            throw failed("ax_failed", "控件 \(path)（\(role)）没接受 \(op)（AXError \(result.rawValue)），可以改用前台操作")
        }
        return ["element": path, "role": role, "op": op, "foreground": false]
    }

    func guiAct(_ request: Request, _ policy: Policy) throws -> [String: Any] {
        try requireActiveScreen()
        try requireAccessibility()
        let app = try appFor(request)
        try checkWrite(request, app, policy)
        let op = request.string("op", max: 32) ?? ""
        var point: CGPoint?
        if let x = request.number("x"), let y = request.number("y") { point = CGPoint(x: x, y: y) }
        switch op {
        case "click", "double_click", "right_click", "scroll":
            guard let point else { throw badRequest("\(op) 要带屏幕坐标 x、y（点）") }
            try checkScale(request, point)
            try checkShotWindow(request, point, app)
            do {
                try checkPoint(point, app)
            } catch let refusal as Refusal where refusal.code == "occluded" {
                // 只在被别的窗口挡住时才把目标 App 提到前面；点不在它窗口里就直接拒绝，不白抢前台
                guard bringForward(app) else { throw blocked("not_frontmost", "没能把目标 App 提到前面，没点") }
                try checkPoint(point, app)
            }
            awake.hold(workstation: policy.workstation)
            if op == "scroll" {
                scroll(point, dx: Int32(request.clamped("dx", 0, -50, 50)), dy: Int32(request.clamped("dy", -3, -50, 50)))
            } else {
                click(point, op: op)
            }
        case "type", "key":
            let keys: (CGKeyCode, CGEventFlags)? = try op == "key" ? parseKeys(request.string("keys", max: 64) ?? "") : nil
            let text = op == "type" ? request.string("text", max: textMax) : nil
            if op == "type", (text ?? "").isEmpty { throw badRequest("type 要带 text") }
            guard bringForward(app) else { throw blocked("not_frontmost", "没能把目标 App 提到前面，没输入") }
            // 提到前面之后再按真实焦点核对一次：焦点在高危 App 上（比如突然弹出的系统授权框）就不打字
            if let pid = focusedPid(), pid != app.processIdentifier {
                throw blocked("not_frontmost", "键盘焦点不在目标 App 上，没输入")
            }
            awake.hold(workstation: policy.workstation)
            if let text { try typeText(text, app.processIdentifier) }
            if let keys { pressKeys(keys.0, keys.1) }
        default:
            throw badRequest("前台操作只有 click、double_click、right_click、scroll、type、key")
        }
        return ["op": op, "foreground": true, "bundle_id": app.bundleIdentifier ?? ""]
    }
}

// MARK: - Unix socket

func socketAddress(_ path: String) -> sockaddr_un? {
    var address = sockaddr_un()
    address.sun_family = sa_family_t(AF_UNIX)
    let bytes = Array(path.utf8)
    guard bytes.count < MemoryLayout.size(ofValue: address.sun_path) else { return nil }
    withUnsafeMutableBytes(of: &address.sun_path) { raw in
        for (index, byte) in bytes.enumerated() { raw[index] = byte }
        raw[bytes.count] = 0
    }
    address.sun_len = UInt8(MemoryLayout<sockaddr_un>.size)
    return address
}

func withAddress<T>(_ address: sockaddr_un, _ body: (UnsafePointer<sockaddr>, socklen_t) -> T) -> T {
    var copy = address
    return withUnsafePointer(to: &copy) { pointer in
        pointer.withMemoryRebound(to: sockaddr.self, capacity: 1) { body($0, socklen_t(MemoryLayout<sockaddr_un>.size)) }
    }
}

func setReadTimeout(_ fd: Int32, _ seconds: Double) {
    var value = timeval(tv_sec: Int(seconds), tv_usec: Int32((seconds - seconds.rounded(.down)) * 1_000_000))
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &value, socklen_t(MemoryLayout<timeval>.size))
}

func setWriteTimeout(_ fd: Int32, _ seconds: Double) {
    var value = timeval(tv_sec: Int(seconds), tv_usec: 0)
    setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &value, socklen_t(MemoryLayout<timeval>.size))
}

/// 读到第一个换行为止（不含换行）；超过 limit 或对方没发完就断了返回 nil。
func readLine(_ fd: Int32, limit: Int) -> Data? {
    var data = Data()
    var buffer = [UInt8](repeating: 0, count: 65_536)
    while data.count <= limit {
        let count = read(fd, &buffer, buffer.count)
        if count <= 0 { return nil }
        data.append(buffer, count: count)
        if let end = data.firstIndex(of: 10) { return data.prefix(upTo: end) }
    }
    return nil
}

func writeAll(_ fd: Int32, _ data: Data) {
    data.withUnsafeBytes { raw in
        var offset = 0
        while offset < raw.count {
            let sent = Darwin.write(fd, raw.baseAddress! + offset, raw.count - offset)
            if sent <= 0 { return }
            offset += sent
        }
    }
}

func parseRequest(_ data: Data) throws -> Request {
    guard let raw = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else {
        throw badRequest("请求不是 JSON 对象")
    }
    return Request(raw: raw)
}

func serve(_ places: Places) -> Never {
    umask(0o077)
    signal(SIGPIPE, SIG_IGN)
    let socketDir = (places.socket as NSString).deletingLastPathComponent
    for folder in [socketDir, places.state, places.captures, places.inbox] {
        try? FileManager.default.createDirectory(atPath: folder, withIntermediateDirectories: true,
                                                 attributes: [.posixPermissions: 0o700])
    }
    guard let address = socketAddress(places.socket) else {
        log("socket path too long")
        exit(2)
    }
    unlink(places.socket)
    let listener = socket(AF_UNIX, SOCK_STREAM, 0)
    guard listener >= 0, withAddress(address, { bind(listener, $0, $1) }) == 0 else {
        log("bind failed (errno \(errno))")
        exit(2)
    }
    chmod(places.socket, 0o600)
    guard listen(listener, 16) == 0 else {
        log("listen failed (errno \(errno))")
        exit(2)
    }
    AXUIElementSetMessagingTimeout(AXUIElementCreateSystemWide(), 2.0)   // 被卡住的 App 最多拖 2 秒
    let helper = Helper(places: places)
    dropOld(places.inbox, 0)       // 上次留下的请求文件里可能有要输入的文字，起来先清掉
    let slots = DispatchSemaphore(value: connectionsMax)
    let acceptor = Thread {
        while true {
            let client = accept(listener, nil, nil)
            if client < 0 {
                usleep(100_000)
                continue
            }
            guard slots.wait(timeout: .now()) == .success else {
                var data = encode(failed("busy", "助手手上的请求太多，稍后再试").reply)
                data.append(10)
                setWriteTimeout(client, 2)
                writeAll(client, data)
                close(client)
                continue
            }
            DispatchQueue.global(qos: .userInitiated).async {
                answer(client, helper)
                slots.signal()
            }
        }
    }
    acceptor.start()
    log("version \(helperVersion) listening, accessibility=\(AXIsProcessTrusted()) screen=\(CGPreflightScreenCaptureAccess())")
    RunLoop.main.run()
    exit(0)
}

func answer(_ client: Int32, _ helper: Helper) {
    defer { close(client) }
    var uid: uid_t = 0
    var gid: gid_t = 0
    guard getpeereid(client, &uid, &gid) == 0, uid == getuid() else { return }   // 只认同一个用户的连接
    setReadTimeout(client, 5)
    setWriteTimeout(client, 5)
    dropOld(helper.places.inbox, inboxKept)
    let reply: [String: Any]
    if let line = readLine(client, limit: requestMax) {
        do {
            reply = helper.handle(try parseRequest(line))
        } catch let refusal as Refusal {
            reply = refusal.reply
        } catch {
            reply = badRequest("请求读不了").reply
        }
    } else {
        reply = badRequest("请求太大或没发完").reply
    }
    var data = encode(reply)
    data.append(10)
    writeAll(client, data)
}

/// 开发机经 ssh 跑的那一头：把请求（命令行里的 JSON，或 inbox 里的请求文件，读完立刻删）交给助手，原样打印回答。
func call(_ places: Places, _ args: [String]) -> Int32 {
    var payload: Data
    if args.first == "--file", args.count == 2 {
        // covey device run 不经 shell，~ 和相对路径（相对家目录）都在这里展开
        var path = (args[1] as NSString).expandingTildeInPath
        if !path.hasPrefix("/") { path = FileManager.default.currentDirectoryPath + "/" + path }
        path = (path as NSString).standardizingPath
        guard path.hasPrefix(places.inbox + "/") else {
            print(String(decoding: encode(badRequest("请求文件只认 \(places.inbox) 里的").reply), as: UTF8.self))
            return 4
        }
        guard let data = FileManager.default.contents(atPath: path) else {
            print(String(decoding: encode(badRequest("请求文件读不了").reply), as: UTF8.self))
            return 4
        }
        unlink(path)        // 里面可能有要输入的文字：读到内存就删，不在 Mac 上留
        payload = data
    } else if args.count == 1 {
        payload = Data(args[0].utf8)
    } else {
        print(String(decoding: encode(badRequest("用法：call '<JSON>' 或 call --file <请求文件>").reply), as: UTF8.self))
        return 4
    }
    let parsed = try? parseRequest(payload)
    let timeout = (parsed?.timeout ?? defaultTimeout) + 5
    if var raw = parsed?.raw {
        // 截止时刻按这台 Mac 的钟算：call 最多等这么久，助手排队等锁等过了就不再做
        raw["expires_at"] = Date().timeIntervalSince1970 + timeout - 5
        payload = encode(raw)
    }
    guard let address = socketAddress(places.socket) else { return 4 }
    let fd = socket(AF_UNIX, SOCK_STREAM, 0)
    defer { close(fd) }
    guard fd >= 0, withAddress(address, { connect(fd, $0, $1) }) == 0 else {
        print(String(decoding: encode(notReady("helper_not_running", "桌面助手没在运行").reply), as: UTF8.self))
        return 3
    }
    setReadTimeout(fd, timeout)
    payload.append(10)
    writeAll(fd, payload)
    guard let line = readLine(fd, limit: 16 << 20) else {
        print(String(decoding: encode(failed("helper_timeout", "助手 \(Int(timeout)) 秒没回答").reply), as: UTF8.self))
        return 5
    }
    print(String(decoding: line, as: UTF8.self))
    return 0
}

/// 安装脚本在 Mac 本机经 `open -n` 拉起它一次：以助手自己的身份弹系统授权框，并打开对应的系统设置页。
func requestPermissions() -> Never {
    let trusted = AXIsProcessTrustedWithOptions(["AXTrustedCheckOptionPrompt": true] as CFDictionary)
    var screen = CGPreflightScreenCaptureAccess()
    if !screen { screen = CGRequestScreenCaptureAccess() }
    let pane = !trusted ? "Privacy_Accessibility" : (!screen ? "Privacy_ScreenCapture" : "")
    if !pane.isEmpty, let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?\(pane)") {
        _ = NSWorkspace.shared.open(url)
    }
    print(String(decoding: encode(["ok": true, "accessibility": trusted, "screen_recording": screen]), as: UTF8.self))
    // 等一会儿再退：系统授权框挂在这个进程上，马上退出框会跟着消失
    RunLoop.main.run(until: Date().addingTimeInterval(trusted && screen ? 0.5 : 20))
    exit(0)
}

func runMain() -> Never {
    var args = Array(CommandLine.arguments.dropFirst())
    var places = Places.standard()
    // 只给临时目录里的冒烟测试用：换个 socket 和状态目录，不碰 ~/.covey
    if args.count >= 3, args[1] == "--root" {
        let root = (args[2] as NSString).standardizingPath
        places = Places(socket: root + "/mac-helper.sock", state: root + "/mac-helper")
        args.removeSubrange(1...2)
    }
    switch args.first {
    case "serve":
        serve(places)
    case "call":
        exit(call(places, Array(args.dropFirst())))
    case "request-permissions":
        requestPermissions()
    case "version":
        print(String(decoding: encode(["ok": true, "version": helperVersion]), as: UTF8.self))
        exit(0)
    default:
        FileHandle.standardError.write(Data("用法：CoveyMacHelper serve | call '<JSON>' | call --file <请求文件> | request-permissions | version\n".utf8))
        exit(1)
    }
}

runMain()
