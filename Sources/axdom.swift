// axdom — project a native macOS app's accessibility tree as a compact DOM,
// and act on it by ref (click / set / type / key / select).
//
//   axdom apps
//   axdom open <App>
//   axdom snapshot <App> [--raw] [--menus] [--rows N]
//   axdom menu <App> [MenuName]
//   axdom click <ref> [--mouse]
//   axdom set <ref> <text>
//   axdom type <text> [--ref <ref>] [--at end|caret] [--keys]
//   axdom key "<combo> [<combo> ...]" [--app <App>]   e.g. cmd+n | "tab tab return"
//   axdom select <ref> <text> [--nth N] | axdom select <ref> --at start|end
//   axdom read <ref>
//   (actions print only what changed; add --full for the whole DOM, --no-snap for nothing)
//
// Refs from the last snapshot are kept in ~/.axdom/last.json as child-index paths,
// re-resolved (and role-checked) at action time.

import Cocoa
import ApplicationServices
import Foundation

// MARK: - Options

var args = Array(CommandLine.arguments.dropFirst())
func flag(_ name: String) -> Bool {
    if let i = args.firstIndex(of: name) { args.remove(at: i); return true }
    return false
}
func option(_ name: String) -> String? {
    if let i = args.firstIndex(of: name), i + 1 < args.count {
        let v = args[i + 1]; args.removeSubrange(i...i + 1); return v
    }
    return nil
}

let optRaw = flag("--raw")
var optMenus = flag("--menus")
let optMouse = flag("--mouse")
let optNoSnap = flag("--no-snap")
let optFull = flag("--full")
let optRows = Int(option("--rows") ?? "") ?? 40
let optRef = option("--ref")
let optApp = option("--app")
let optAt = option("--at")
let optKeys = flag("--keys")
let optNth = Int(option("--nth") ?? "") ?? 1
let optRole = option("--role")
let optName = option("--name")
let optLimit = Int(option("--limit") ?? "") ?? 25
let optWeb = flag("--web")      // force Chromium accessibility on (any app, e.g. a Chromium browser)
let optNoWeb = flag("--no-web") // never touch it, even for Electron apps
let maxDepth = 60
let maxNodes = 5000

func die(_ msg: String) -> Never {
    FileHandle.standardError.write((msg + "\n").data(using: .utf8)!)
    exit(1)
}
func info(_ msg: String) {
    FileHandle.standardError.write(("# " + msg + "\n").data(using: .utf8)!)
}
func now() -> Double { Double(DispatchTime.now().uptimeNanoseconds) / 1e6 }

// MARK: - AX attribute fetching (batched: one IPC per element)

let ATTRS = ["AXRole", "AXSubrole", "AXTitle", "AXDescription", "AXValue", "AXPlaceholderValue",
             "AXEnabled", "AXFocused", "AXSelected", "AXPosition", "AXSize", "AXChildren", "AXIdentifier"]

struct Raw {
    var role = "", subrole = "", title = "", desc = "", value = "", placeholder = "", ident = ""
    var enabled = true, focused = false, selected = false
    var frame = CGRect.zero
    var children: [AXUIElement] = []
}

func isAXValue(_ v: AnyObject) -> Bool { CFGetTypeID(v) == AXValueGetTypeID() }

func stringish(_ v: AnyObject) -> String {
    if let s = v as? String { return s }
    if isAXValue(v) { return "" }
    if let n = v as? NSNumber { return n.stringValue }
    if let a = v as? NSAttributedString { return a.string }
    return ""
}

func fetch(_ el: AXUIElement) -> Raw {
    var r = Raw()
    var out: CFArray?
    let err = AXUIElementCopyMultipleAttributeValues(el, ATTRS as CFArray, AXCopyMultipleAttributeOptions(rawValue: 0), &out)
    guard err == .success, let arr = out as [AnyObject]?, arr.count == ATTRS.count else { return r }
    r.role = stringish(arr[0]); r.subrole = stringish(arr[1]); r.title = stringish(arr[2])
    r.desc = stringish(arr[3]); r.value = stringish(arr[4]); r.placeholder = stringish(arr[5])
    if let b = arr[6] as? Bool { r.enabled = b }
    if let b = arr[7] as? Bool { r.focused = b }
    if let b = arr[8] as? Bool { r.selected = b }
    var pt = CGPoint.zero, sz = CGSize.zero
    if isAXValue(arr[9]) { AXValueGetValue(arr[9] as! AXValue, .cgPoint, &pt) }
    if isAXValue(arr[10]) { AXValueGetValue(arr[10] as! AXValue, .cgSize, &sz) }
    r.frame = CGRect(origin: pt, size: sz)
    if let kids = arr[11] as? [AXUIElement] { r.children = kids }
    r.ident = stringish(arr[12])
    return r
}

func getAttr(_ el: AXUIElement, _ name: String) -> AnyObject? {
    var v: CFTypeRef?
    return AXUIElementCopyAttributeValue(el, name as CFString, &v) == .success ? v : nil
}

// MARK: - App lookup

func findApp(_ q: String) -> NSRunningApplication? {
    let apps = NSWorkspace.shared.runningApplications
    if let pid = Int32(q) { return NSRunningApplication(processIdentifier: pid) }
    let l = q.lowercased()
    // macOS can briefly list an app that is quitting/relaunching with pid -1; skip those.
    if let a = apps.first(where: { $0.processIdentifier > 0 &&
        ($0.localizedName?.lowercased() == l || $0.bundleIdentifier?.lowercased() == l) }) { return a }
    let p = Process(); let pipe = Pipe()
    p.executableURL = URL(fileURLWithPath: "/usr/bin/pgrep"); p.arguments = ["-x", q]; p.standardOutput = pipe
    try? p.run(); p.waitUntilExit()
    let out = String(data: pipe.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
    return out.split(separator: "\n").compactMap { Int32($0) }.lazy.compactMap { NSRunningApplication(processIdentifier: $0) }.first
}

// MARK: - Tree

final class Node {
    let el: AXUIElement; let raw: Raw; let path: [Int]
    var kids: [Node] = []
    var truncated = 0
    init(_ el: AXUIElement, _ raw: Raw, _ path: [Int]) { self.el = el; self.raw = raw; self.path = path }
}

var walked = 0
let LISTS: Set = ["AXOutline", "AXTable", "AXList"]

func build(_ el: AXUIElement, _ path: [Int], _ depth: Int) -> Node {
    let raw = fetch(el); walked += 1
    let n = Node(el, raw, path)
    if depth >= maxDepth || walked >= maxNodes { return n }
    var rows = 0
    for (i, c) in raw.children.enumerated() {
        if depth == 0 && !optMenus && !optRaw {
            // skip the menu bar at the app root unless asked
            if (getAttr(c, "AXRole") as? String) == "AXMenuBar" { continue }
        }
        if LISTS.contains(raw.role) && !optRaw {
            let role = getAttr(c, "AXRole") as? String ?? ""
            if role == "AXColumn" { continue }
            if role == "AXRow" {
                rows += 1
                if rows > optRows { n.truncated += 1; continue }
            }
        }
        n.kids.append(build(c, path + [i], depth + 1))
    }
    return n
}

// MARK: - Serialization

let INTERACTIVE: Set = ["AXButton", "AXTextField", "AXTextArea", "AXCheckBox", "AXRadioButton", "AXPopUpButton",
                        "AXMenuButton", "AXRow", "AXMenuItem", "AXMenuBarItem", "AXLink", "AXComboBox", "AXSlider",
                        "AXDisclosureTriangle", "AXIncrementor", "AXSearchField", "AXColorWell", "AXDateField"]
let COLLAPSE: Set = ["AXGroup", "AXScrollArea", "AXSplitGroup", "AXLayoutArea", "AXLayoutItem", "AXUnknown", "AXCell",
                     "AXOpaqueProviderGroup", "AXRadioGroup", "AXMenu"]
let DROP: Set = ["AXSplitter", "AXScrollBar", "AXValueIndicator", "AXGrowArea", "AXColumn", "AXHandle"]
let SHOW_VALUE: Set = ["AXTextField", "AXTextArea", "AXCheckBox", "AXRadioButton", "AXSlider", "AXComboBox",
                       "AXPopUpButton", "AXSearchField", "AXDateField", "AXIncrementor"]
let TAG: [String: String] = [
    "AXApplication": "app", "AXWindow": "window", "AXSheet": "sheet", "AXDialog": "dialog", "AXButton": "button",
    "AXTextField": "input", "AXTextArea": "textarea", "AXStaticText": "text", "AXRow": "row", "AXOutline": "outline",
    "AXTable": "table", "AXList": "list", "AXCheckBox": "checkbox", "AXRadioButton": "radio", "AXPopUpButton": "select",
    "AXMenuButton": "menubutton", "AXToolbar": "toolbar", "AXGroup": "group", "AXScrollArea": "scroll",
    "AXSplitGroup": "split", "AXLink": "a", "AXImage": "img", "AXMenuItem": "menuitem", "AXMenuBarItem": "menu",
    "AXMenuBar": "menubar", "AXMenu": "menu", "AXTabGroup": "tabs", "AXWebArea": "webarea", "AXHeading": "h",
    "AXComboBox": "combobox", "AXSlider": "slider", "AXDisclosureTriangle": "disclosure", "AXCell": "cell",
    "AXRadioGroup": "radiogroup", "AXPopover": "popover", "AXSearchField": "search",
]

struct RefEntry: Codable { let path: [Int]; let role: String; let label: String; var pid: Int32? = nil }
var emitPid: Int32? = nil  // set while emitting another process's elements (Open/Save panels)

/// Open and Save dialogs run in a separate macOS process (the AppKit panel service), so an app's own tree
/// doesn't contain them. These are the panel processes that currently show a window.
func openPanelApps() -> [NSRunningApplication] {
    NSWorkspace.shared.runningApplications.filter { a in
        guard a.processIdentifier > 0, (a.bundleIdentifier ?? "").lowercased().contains("openandsavepanelservice") else { return false }
        let el = AXUIElementCreateApplication(a.processIdentifier)
        AXUIElementSetMessagingTimeout(el, 1.0)
        return ((getAttr(el, "AXWindows") as? [AXUIElement]) ?? []).isEmpty == false
    }
}
func isPanelService(_ pid: Int32) -> Bool {
    (NSRunningApplication(processIdentifier: pid)?.bundleIdentifier ?? "").lowercased().contains("openandsavepanelservice")
}
struct RefFile: Codable {
    let pid: Int32; let app: String; let refs: [String: RefEntry]
    var keys: [String: String]? = nil   // element identity key -> ref, so refs stay stable across snapshots
    var text: String? = nil             // last emitted DOM, for diffs
}

var refs: [String: RefEntry] = [:]
var nextRef = 1
var out = ""
var prevKeys: [String: String] = [:]
var keys: [String: String] = [:]
var keySeen: [String: Int] = [:]

/// Stable ref: an element keeps its ref across snapshots as long as its identity
/// (role, label, row text, identifier, and occurrence among identical ones) is unchanged.
func stableRef(_ base: String) -> String {
    let n = keySeen[base, default: 0]; keySeen[base] = n + 1
    let key = "\(base)#\(n)"
    let id = prevKeys[key] ?? { let r = String(nextRef); nextRef += 1; return r }()
    keys[key] = id
    return id
}

func clip(_ s: String, _ n: Int) -> String {
    let t = s.replacingOccurrences(of: "\n", with: "⏎ ").trimmingCharacters(in: .whitespaces)
    return t.count <= n ? t : String(t.prefix(n)) + "…(+\(t.count - n))"
}
func esc(_ s: String) -> String { s.replacingOccurrences(of: "\"", with: "'") }
func label(_ r: Raw) -> String {
    if !r.title.isEmpty { return r.title }
    if !r.desc.isEmpty { return r.desc }
    // window chrome buttons carry their meaning only in the subrole
    if r.role == "AXButton", r.subrole.hasSuffix("Button") { return r.subrole.replacingOccurrences(of: "AX", with: "") }
    return ""
}
func tag(_ r: Raw) -> String {
    if r.subrole == "AXSearchField" { return "search" }
    return TAG[r.role] ?? r.role.replacingOccurrences(of: "AX", with: "").lowercased()
}
func dropped(_ n: Node) -> Bool {
    let r = n.raw
    if DROP.contains(r.role) { return true }
    if r.role == "AXImage" && label(r).isEmpty { return true }
    if r.role == "AXMenuItem" { return label(r).isEmpty }   // closed menus have zero frames; empty title = separator
    if r.role != "AXApplication" && r.frame.size == .zero && r.children.isEmpty && r.role != "AXStaticText" { return true }
    return false
}
/// true if subtree contains nothing actionable — can be flattened to text.
/// Nested rows (Notes wraps each list item in row > row) are merged into the outer row,
/// which is the one that actually responds to selection.
func textOnly(_ n: Node, inRow: Bool = false) -> Bool {
    let rowCtx = inRow || n.raw.role == "AXRow"
    for k in n.kids where !dropped(k) {
        if rowCtx && k.raw.role == "AXRow" { if !textOnly(k, inRow: true) { return false }; continue }
        if INTERACTIVE.contains(k.raw.role) || !textOnly(k, inRow: rowCtx) { return false }
    }
    return true
}
func texts(_ n: Node, _ acc: inout [String]) {
    for k in n.kids where !dropped(k) {
        if k.raw.role == "AXStaticText" {
            let t = clip(k.raw.value.isEmpty ? k.raw.title : k.raw.value, 80)
            if !t.isEmpty { acc.append(t) }
        } else if k.raw.role == "AXImage" {
            acc.append("[\(clip(label(k.raw), 40))]")
        } else { texts(k, &acc) }
    }
}
func line(_ d: Int, _ s: String) { out += String(repeating: "  ", count: d) + s + "\n" }

func emit(_ n: Node, _ d: Int) {
    if dropped(n) { return }
    let r = n.raw
    if r.role == "AXStaticText" {
        let t = clip(r.value.isEmpty ? r.title : r.value, 160)
        if !t.isEmpty { line(d, esc(t)) }
        return
    }
    let lab = label(r)
    let interactive = INTERACTIVE.contains(r.role) || r.subrole == "AXSearchField"
    if !interactive && COLLAPSE.contains(r.role) && lab.isEmpty {
        for k in n.kids { emit(k, d) }
        if n.truncated > 0 { line(d, "<!-- \(n.truncated) more rows -->") }
        return
    }
    var a = ""
    if interactive {
        var rowText = ""
        if r.role == "AXRow" { var acc: [String] = []; texts(n, &acc); rowText = acc.joined(separator: " · ") }
        let id = stableRef("\(r.role)|\(r.subrole)|\(lab)|\(rowText)|\(r.ident)")
        refs[id] = RefEntry(path: n.path, role: r.role, label: lab, pid: emitPid)
        a += " ref=\(id)"
    }
    if !lab.isEmpty { a += " label=\"\(esc(clip(lab, 60)))\"" }
    if SHOW_VALUE.contains(r.role) || r.subrole == "AXSearchField" {
        if !r.value.isEmpty { a += " value=\"\(esc(clip(r.value, r.role == "AXTextArea" ? 400 : 80)))\"" }
        if !r.placeholder.isEmpty && r.value.isEmpty { a += " placeholder=\"\(esc(clip(r.placeholder, 40)))\"" }
    }
    if !r.enabled { a += " disabled" }
    if r.focused { a += " focused" }
    if r.focused, r.role == "AXTextArea" || r.role == "AXTextField",
       let sel = getAttr(n.el, "AXSelectedText") as? String, !sel.isEmpty {
        a += " selection=\"\(esc(clip(sel, 60)))\""
    }
    if r.selected { a += " selected" }
    let t = tag(r)
    let live = n.kids.filter { !dropped($0) }
    if live.isEmpty && n.truncated == 0 { line(d, "<\(t)\(a)/>"); return }
    if textOnly(n) && n.truncated == 0 {
        var acc: [String] = []; texts(n, &acc)
        let body = acc.joined(separator: " · ")
        if body.isEmpty { line(d, "<\(t)\(a)/>") } else { line(d, "<\(t)\(a)>\(esc(clip(body, 200)))</\(t)>") }
        return
    }
    line(d, "<\(t)\(a)>")
    for k in n.kids { emit(k, d + 1) }
    if n.truncated > 0 { line(d + 1, "<!-- \(n.truncated) more rows -->") }
    line(d, "</\(t)>")
}

func emitRaw(_ n: Node, _ d: Int) {
    let r = n.raw
    var a = r.role
    if !r.subrole.isEmpty { a += "/\(r.subrole)" }
    if !r.title.isEmpty { a += " title=\"\(clip(r.title, 60))\"" }
    if !r.desc.isEmpty { a += " desc=\"\(clip(r.desc, 60))\"" }
    if !r.value.isEmpty { a += " value=\"\(clip(r.value, 60))\"" }
    if !r.ident.isEmpty { a += " id=\(r.ident)" }
    a += " @\(Int(r.frame.minX)),\(Int(r.frame.minY)) \(Int(r.frame.width))x\(Int(r.frame.height))"
    line(d, a)
    for k in n.kids { emitRaw(k, d + 1) }
}

let stateDir = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".axdom")
let refPath = stateDir.appendingPathComponent("last.json")

// MARK: - Web content in Electron (and, with --web, Chromium) apps
//
// Chromium builds its accessibility tree lazily, so an Electron app can expose nothing but its window
// buttons until an assistive tool asks. Electron documents the AXManualAccessibility attribute for
// exactly this (docs/tutorial/accessibility.md). It costs the app some performance, so it is set only
// for the target app, once per process (remembered by pid + launch time), and left on for its lifetime.

let webStatePath = stateDir.appendingPathComponent("web.json")

func isElectron(_ app: NSRunningApplication) -> Bool {
    guard let b = app.bundleURL else { return false }
    return FileManager.default.fileExists(atPath: b.appendingPathComponent("Contents/Frameworks/Electron Framework.framework").path)
}

func walkCount(_ appEl: AXUIElement) -> Int {
    walked = 0
    _ = build(appEl, [], 0)
    return walked
}

func ensureWebAccessibility(_ app: NSRunningApplication, _ appEl: AXUIElement) {
    if optNoWeb || !(optWeb || isElectron(app)) { return }
    let key = "\(app.processIdentifier):\(Int(app.launchDate?.timeIntervalSince1970 ?? 0))"
    var done = (try? Data(contentsOf: webStatePath)).flatMap { try? JSONDecoder().decode([String: Bool].self, from: $0) } ?? [:]
    if done[key] == true { return }
    let attr = "AXManualAccessibility" as CFString
    var settable = DarwinBoolean(false)
    let sErr = AXUIElementIsAttributeSettable(appEl, attr, &settable)
    if sErr == .cannotComplete { return }  // still launching: try again on the next call, don't remember
    let t0 = now()
    let before = walkCount(appEl)
    let err = AXUIElementSetAttributeValue(appEl, attr, kCFBooleanTrue)
    // Settle adaptively: re-walk until the tree stops changing (two equal counts), but give a tree that
    // hasn't moved yet a little longer; capped at 2 s. Only ever on the first enable for this process.
    var last = before, stable = 0, after = before
    if err == .success {
        while now() - t0 < 2000 {
            usleep(150_000)
            after = walkCount(appEl)
            stable = after == last ? stable + 1 : 0
            last = after
            if stable >= 1 && (after != before || now() - t0 > 600) { break }
        }
    }
    // Remember only final outcomes; transient errors (no permission yet, a messaging timeout) retry next call.
    if [.success, .attributeUnsupported, .notImplemented].contains(err) {
        done[key] = true
        // forget processes that have exited (or whose pid now belongs to a newer launch)
        done = done.filter { k, _ in
            let p = k.split(separator: ":")
            guard p.count == 2, let pid = Int32(p[0]), let a = NSRunningApplication(processIdentifier: pid) else { return false }
            return "\(Int(a.launchDate?.timeIntervalSince1970 ?? 0))" == p[1]
        }
        try? FileManager.default.createDirectory(at: stateDir, withIntermediateDirectories: true)
        try? JSONEncoder().encode(done).write(to: webStatePath)
    }
    info(String(format: "web accessibility for %@ (%@): %@, nodes %d -> %d in %.0fms",
                app.localizedName ?? "?", optWeb ? "--web" : "Electron",
                err == .success ? "on" : "not settable (\(err.rawValue), settable=\(settable.boolValue))", before, after, now() - t0))
}

/// Sheets, dialogs and popovers that are open right now. Agents tend to fight the window behind an
/// open dialog (e.g. Keynote's Go To Slide), so snapshots name them first.
func openDialogs(_ n: Node, _ acc: inout [String]) {
    let r = n.raw
    let kind: String? = r.role == "AXSheet" ? "sheet" : r.role == "AXPopover" ? "popover"
        : (r.role == "AXWindow" && (r.subrole == "AXDialog" || r.subrole == "AXSystemDialog")) ? "dialog" : nil
    if let k = kind {
        var t: [String] = []
        if label(r).isEmpty { texts(n, &t) }
        let name = label(r).isEmpty ? (t.first ?? "") : label(r)
        acc.append(name.isEmpty ? k : "\(k) \"\(esc(clip(name, 50)))\"")
    }
    for k in n.kids { openDialogs(k, &acc) }
}

var lastDialogs: [String] = []

func snapshot(_ app: NSRunningApplication, diff: Bool = false, label what: String = "", quiet: Bool = false) {
    let appEl = AXUIElementCreateApplication(app.processIdentifier)
    AXUIElementSetMessagingTimeout(appEl, 2.0)
    ensureWebAccessibility(app, appEl)
    let t0 = now()
    walked = 0; refs = [:]; out = ""; keys = [:]; keySeen = [:]
    let prev = (try? Data(contentsOf: refPath)).flatMap { try? JSONDecoder().decode(RefFile.self, from: $0) }
    let samePid = prev?.pid == app.processIdentifier
    prevKeys = samePid ? (prev?.keys ?? [:]) : [:]
    nextRef = (prevKeys.values.compactMap { Int($0) }.max() ?? 0) + 1
    let root = build(appEl, [], 0)
    let t1 = now()
    if optRaw { emitRaw(root, 0) } else { emit(root, 0) }
    var panelNames: [String] = []
    if !optRaw {
        for pa in openPanelApps() {
            let proot = build(AXUIElementCreateApplication(pa.processIdentifier), [], 0)
            emitPid = pa.processIdentifier
            out += "<panel label=\"Open/Save dialog (separate process)\">\n"
            for k in proot.kids { emit(k, 1) }
            out += "</panel>\n"
            emitPid = nil
            panelNames.append("Open/Save dialog")
        }
    }
    try? FileManager.default.createDirectory(at: stateDir, withIntermediateDirectories: true)
    let rf = RefFile(pid: app.processIdentifier, app: app.localizedName ?? "", refs: refs, keys: keys, text: out)
    try? JSONEncoder().encode(rf).write(to: refPath)
    var printed = out
    if diff && samePid && !optFull, let old = prev?.text {
        printed = diffText(old, out, what)
    }
    var dialogs: [String] = []
    if !optRaw { openDialogs(root, &dialogs) }
    dialogs += panelNames
    lastDialogs = dialogs
    if !dialogs.isEmpty {
        printed = "<!-- open now: \(dialogs.joined(separator: ", ")); deal with it first -->\n" + printed
    }
    if quiet { return }
    print(printed, terminator: "")
    info(String(format: "snapshot %@: %d nodes walked in %.0fms, serialized in %.0fms, %d refs, %d chars (%d printed)",
                app.localizedName ?? "?", walked, t1 - t0, now() - t1, refs.count, out.count, printed.count))
}

func indentOf(_ l: Substring) -> Int { l.prefix { $0 == " " }.count }

/// Only what changed since the previous snapshot, with each change's parent elements as context.
/// Falls back to the full DOM when most of the screen changed.
func diffText(_ old: String, _ new: String, _ what: String) -> String {
    let a = old.split(separator: "\n", omittingEmptySubsequences: false)
    let b = new.split(separator: "\n", omittingEmptySubsequences: false)
    let d = b.difference(from: a)
    var removed: [Int] = [], inserted: [Int] = []
    for c in d {
        switch c {
        case .remove(let o, _, _): removed.append(o)
        case .insert(let o, _, _): inserted.append(o)
        }
    }
    if removed.isEmpty && inserted.isEmpty { return "<!-- \(what): no visible change -->\n" }
    if removed.count + inserted.count > b.count / 2 {
        return "<!-- \(what): most of the UI changed, full DOM follows -->\n" + new
    }
    var res = "<!-- \(what): changes only (- gone, + new); refs not shown are unchanged and still valid -->\n"
    for o in removed.sorted() where !a[o].trimmingCharacters(in: .whitespaces).isEmpty {
        let l = String(a[o]); res += "-" + (l.count > 90 ? String(l.prefix(90)) + "…" : l) + "\n"
    }
    var shown = Set<Int>()
    for o in inserted.sorted() {
        if b[o].trimmingCharacters(in: .whitespaces).isEmpty { continue }
        // parent chain as context
        var ctx: [Int] = []
        var ind = indentOf(b[o]); var j = o - 1
        while j >= 0 && ind > 0 {
            let ij = indentOf(b[j])
            if ij < ind && b[j].hasPrefix(String(repeating: " ", count: ij) + "<") && !b[j].hasPrefix(String(repeating: " ", count: ij) + "</") {
                ctx.append(j); ind = ij
            }
            j -= 1
        }
        for c in ctx.reversed() where !shown.contains(c) && !inserted.contains(c) { res += " " + b[c] + "\n"; shown.insert(c) }
        res += "+" + b[o] + "\n"; shown.insert(o)
    }
    return res
}

// MARK: - Ref resolution

func loadRefs() -> RefFile {
    guard let d = try? Data(contentsOf: refPath), let rf = try? JSONDecoder().decode(RefFile.self, from: d)
    else { die("no snapshot yet — run `axdom snapshot <App>` first") }
    return rf
}

func resolve(_ ref: String) -> (AXUIElement, RefEntry, RefFile) {
    let rf = loadRefs()
    guard let e = rf.refs[ref] else { die("ref \(ref) is not in the current UI — run `axdom snapshot` to see it") }
    var el = AXUIElementCreateApplication(e.pid ?? rf.pid)
    AXUIElementSetMessagingTimeout(el, 2.0)
    for i in e.path {
        guard let kids = getAttr(el, "AXChildren") as? [AXUIElement], i < kids.count
        else { die("stale ref \(ref) — UI changed, re-snapshot") }
        el = kids[i]
    }
    if (getAttr(el, "AXRole") as? String) != e.role { die("stale ref \(ref) — UI changed, re-snapshot") }
    return (el, e, rf)
}

func focusedPid() -> Int32? {
    let sys = AXUIElementCreateSystemWide()
    guard let v = getAttr(sys, "AXFocusedApplication"), CFGetTypeID(v) == AXUIElementGetTypeID() else { return nil }
    var pid: pid_t = 0
    AXUIElementGetPid(v as! AXUIElement, &pid)
    return pid
}

/// Bring the app to the front before synthesizing input. macOS may refuse a background
/// process's activate(), so also ask via AX, then verify — and refuse to send keystrokes
/// if some other app would receive them.
func activate(_ pid: Int32) {
    if let f = focusedPid(), f == pid || isPanelService(f) { return }
    let name = NSRunningApplication(processIdentifier: pid)?.localizedName ?? "app"
    AXUIElementSetAttributeValue(AXUIElementCreateApplication(pid), "AXFrontmost" as CFString, kCFBooleanTrue)
    NSRunningApplication(processIdentifier: pid)?.activate()
    for _ in 0..<30 {
        if focusedPid() == pid { usleep(80_000); return }
        usleep(50_000)
    }
    // Benchmark-only escape hatch for the screenshot baseline: a computer-use agent clicks whatever
    // is on screen, even when a helper process (open panel, popover) holds focus. Never set by axdom users.
    if ProcessInfo.processInfo.environment["AXDOM_NO_FOCUS_CHECK"] == "1" { return }
    die("could not bring \(name) to the front; refusing to send input to another app")
}

/// Insert text through the accessibility API (no keystrokes, works with the app in the
/// background). Returns false if the element doesn't support it or the value didn't change.
func axInsert(_ el: AXUIElement, _ text: String, atEnd: Bool) -> Bool {
    var settable = DarwinBoolean(false)
    guard AXUIElementIsAttributeSettable(el, "AXSelectedText" as CFString, &settable) == .success, settable.boolValue
    else { return false }
    let before = (getAttr(el, "AXValue") as? String) ?? ""
    var t = text
    if atEnd {
        var r = CFRange(location: before.utf16.count, length: 0)
        guard let rv = AXValueCreate(.cfRange, &r),
              AXUIElementSetAttributeValue(el, "AXSelectedTextRange" as CFString, rv) == .success else { return false }
        if before.hasSuffix("\n") && t.hasPrefix("\n") { t.removeFirst() }
    }
    guard AXUIElementSetAttributeValue(el, "AXSelectedText" as CFString, t as CFString) == .success else { return false }
    for _ in 0..<10 {
        usleep(50_000)
        if ((getAttr(el, "AXValue") as? String) ?? "") != before { return true }
    }
    return false
}

// MARK: - Input synthesis

func mouseClick(_ p: CGPoint) {
    let src = CGEventSource(stateID: .hidSystemState)
    for type in [CGEventType.mouseMoved, .leftMouseDown, .leftMouseUp] {
        CGEvent(mouseEventSource: src, mouseType: type, mouseCursorPosition: p, mouseButton: .left)?.post(tap: .cghidEventTap)
        usleep(30_000)
    }
}

func typeText(_ s: String) {
    // One event per character, like a person typing. Newlines and tabs go out as real Return/Tab
    // presses so the app reacts (new list item, next table cell, title -> body).
    // Multi-character events right after an app creates a field (e.g. Notes' cmd+n) can be dropped
    // whole: the field isn't ready yet. So the first few characters go slower.
    var n = 0
    for ch in s {
        if ch == "\n" || ch == "\t" {
            pressKey(ch == "\n" ? "return" : "tab"); usleep(30_000)
        } else {
            typeChunk(String(ch))
            usleep(n < 3 ? 40_000 : 6_000)
        }
        n += 1
    }
}

func typeChunk(_ s: String) {
    let src = CGEventSource(stateID: .hidSystemState)
    let units = Array(s.utf16)
    var i = 0
    while i < units.count {
        let chunk = Array(units[i..<min(i + 16, units.count)])
        for down in [true, false] {
            let ev = CGEvent(keyboardEventSource: src, virtualKey: 0, keyDown: down)
            // Explicitly no modifiers: otherwise a typed character can inherit a modifier from a key combo
            // sent just before (e.g. Cmd from cmd+n) and turn into a shortcut (Cmd+K, Cmd+E, ...) instead of text.
            ev?.flags = []
            chunk.withUnsafeBufferPointer { ev?.keyboardSetUnicodeString(stringLength: chunk.count, unicodeString: $0.baseAddress) }
            ev?.post(tap: .cghidEventTap)
        }
        i += 16
        if i < units.count { usleep(8_000) }
    }
}

let KEYCODES: [String: CGKeyCode] = [
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11, "q": 12, "w": 13,
    "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "=": 24, "9": 25,
    "7": 26, "-": 27, "8": 28, "0": 29, "]": 30, "o": 31, "u": 32, "[": 33, "i": 34, "p": 35, "l": 37, "j": 38,
    "'": 39, "k": 40, ";": 41, "\\": 42, ",": 43, "/": 44, "n": 45, "m": 46, ".": 47,
    "return": 36, "enter": 36, "tab": 48, "space": 49, "delete": 51, "backspace": 51, "escape": 53, "esc": 53,
    "left": 123, "right": 124, "down": 125, "up": 126, "home": 115, "end": 119, "pageup": 116, "pagedown": 121,
    "forwarddelete": 117,
]

func pressKey(_ combo: String) {
    var flags = CGEventFlags()
    var key: CGKeyCode?
    for part in combo.lowercased().split(separator: "+").map(String.init) {
        switch part {
        case "cmd", "command": flags.insert(.maskCommand)
        case "shift": flags.insert(.maskShift)
        case "alt", "opt", "option": flags.insert(.maskAlternate)
        case "ctrl", "control": flags.insert(.maskControl)
        default:
            guard let k = KEYCODES[part] else { die("unknown key '\(part)'") }
            key = k
        }
    }
    guard let k = key else { die("no key in combo '\(combo)'") }
    let src = CGEventSource(stateID: .hidSystemState)
    for down in [true, false] {
        let ev = CGEvent(keyboardEventSource: src, virtualKey: k, keyDown: down)
        ev?.flags = flags
        ev?.post(tap: .cghidEventTap)
        usleep(20_000)
    }
}

func center(_ el: AXUIElement) -> CGPoint? {
    let r = fetch(el)
    guard r.frame.size != .zero else { return nil }
    return CGPoint(x: r.frame.midX, y: r.frame.midY)
}

func actionNames(_ el: AXUIElement) -> [String] {
    var names: CFArray?
    AXUIElementCopyActionNames(el, &names)
    return (names as? [String]) ?? []
}

func afterAction(_ pid: Int32, _ what: String, _ t0: Double) {
    info(String(format: "%@ in %.0fms", what, now() - t0))
    if optNoSnap { return }
    usleep(350_000)
    guard let app = NSRunningApplication(processIdentifier: pid) else { return }
    snapshot(app, diff: true, label: what)
}

// MARK: - Commands

guard let cmd = args.first else {
    die("usage: axdom apps | open <App> | snapshot <App> | click <ref> | set <ref> <text> | type <text> [--ref r] | key <combo> [--app A]")
}
args.removeFirst()

switch cmd {
case "apps":
    for a in NSWorkspace.shared.runningApplications where a.activationPolicy == .regular {
        print("\(a.processIdentifier)\t\(a.localizedName ?? "?")\t\(a.bundleIdentifier ?? "")\(a.isActive ? "\t(active)" : "")")
    }

case "open":
    guard let name = args.first else { die("usage: axdom open <App>") }
    let p = Process(); p.executableURL = URL(fileURLWithPath: "/usr/bin/open"); p.arguments = ["-a", name]
    try? p.run(); p.waitUntilExit()
    for _ in 0..<50 { if findApp(name) != nil { break }; usleep(100_000) }
    guard let app = findApp(name) else { die("could not open \(name)") }
    usleep(600_000)
    snapshot(app)

case "snapshot":
    guard let name = args.first ?? optApp, let app = findApp(name) else { die("app not running: \(args.first ?? "")") }
    snapshot(app)

case "click":
    guard let ref = args.first else { die("usage: axdom click <ref>") }
    let t0 = now()
    let (el, e, rf) = resolve(ref)
    var how = ""
    if !optMouse && e.role == "AXRow"
        && AXUIElementSetAttributeValue(el, "AXSelected" as CFString, kCFBooleanTrue) == .success {
        how = "AXSelected"
    } else if !optMouse && actionNames(el).contains("AXPress")
        && AXUIElementPerformAction(el, "AXPress" as CFString) == .success {
        how = "AXPress"
    } else if let p = center(el) {
        activate(rf.pid); mouseClick(p); how = "mouse@\(Int(p.x)),\(Int(p.y))"
    } else { die("could not click ref \(ref)") }
    afterAction(rf.pid, "click \(ref) via \(how)", t0)

case "set":
    guard args.count >= 2 else { die("usage: axdom set <ref> <text>") }
    let t0 = now()
    let (el, e, rf) = resolve(args[0])
    let current = getAttr(el, "AXValue")
    let numericRoles: Set = ["AXSlider", "AXIncrementor", "AXValueIndicator", "AXLevelIndicator", "AXStepper"]
    if numericRoles.contains(e.role) || current is NSNumber && !(current is String) {
        // Sliders and steppers take a number: "50", "50%" (of the range) or "0.5".
        let raw = args[1].trimmingCharacters(in: .whitespaces)
        let pct = raw.hasSuffix("%")
        guard let v = Double(pct ? String(raw.dropLast()) : raw) else { die("set: '\(args[1])' is not a number") }
        let lo = (getAttr(el, "AXMinValue") as? NSNumber)?.doubleValue ?? 0
        let hi = (getAttr(el, "AXMaxValue") as? NSNumber)?.doubleValue ?? 100
        let target = pct ? lo + (hi - lo) * v / 100 : v
        var how = "value"
        if AXUIElementSetAttributeValue(el, "AXValue" as CFString, NSNumber(value: target)) != .success {
            // Not settable: step towards the target with increment / decrement actions.
            how = "steps"
            for _ in 0..<200 {
                let cur = (getAttr(el, "AXValue") as? NSNumber)?.doubleValue ?? target
                if abs(cur - target) <= max((hi - lo) / 200, 0.0001) { break }
                let act = cur < target ? "AXIncrement" : "AXDecrement"
                if AXUIElementPerformAction(el, act as CFString) != .success { break }
                let next = (getAttr(el, "AXValue") as? NSNumber)?.doubleValue ?? cur
                if (cur < target && next >= target) || (cur > target && next <= target) || next == cur { break }
            }
        }
        let now_ = (getAttr(el, "AXValue") as? NSNumber)?.doubleValue
        afterAction(rf.pid, "set \(args[0]) to \(now_.map { String(format: "%g", $0) } ?? "?") via \(how) (range \(String(format: "%g", lo))–\(String(format: "%g", hi)))", t0)
    } else {
        let err = AXUIElementSetAttributeValue(el, "AXValue" as CFString, args[1] as CFString)
        if err != .success { die("set failed (\(err.rawValue)) — try `type --ref`") }
        afterAction(rf.pid, "set \(args[0])", t0)
    }

case "type":
    // Default: insert through accessibility (fast, works with the app in the background, but
    // bypasses the app's typing behaviour). --keys: real keystrokes, so the app formats as you
    // type (Notes title on the first line, "- " lists, Tab between table cells, autocomplete).
    // --ref N targets element N: at its end unless it is focused (then at the caret); --at overrides.
    guard let raw = args.first else { die("usage: axdom type <text> [--ref r] [--at end|caret] [--keys]") }
    let text = raw.replacingOccurrences(of: "\\n", with: "\n").replacingOccurrences(of: "\\t", with: "\t")
    let t0 = now()
    let textRoles: Set = ["AXTextArea", "AXTextField", "AXComboBox", "AXSearchField"]
    var pid: Int32
    var actPid: Int32 = 0
    var target: AXUIElement?
    var focusWarning = ""
    if let r = optRef {
        let (el, e, rf) = resolve(r); pid = rf.pid; actPid = e.pid ?? rf.pid; target = el
    } else {
        pid = optApp.flatMap { findApp($0)?.processIdentifier } ?? loadRefs().pid
        actPid = pid
        let appEl = AXUIElementCreateApplication(pid)
        func focusedEl() -> AXUIElement? {
            guard let f = getAttr(appEl, "AXFocusedUIElement"), CFGetTypeID(f) == AXUIElementGetTypeID() else { return nil }
            return (f as! AXUIElement)
        }
        if optKeys {
            // Wait briefly (up to ~1.5 s) for a text input to have focus before sending keystrokes.
            var ready = false
            for _ in 0..<30 {
                if let f = focusedEl(), textRoles.contains((getAttr(f, "AXRole") as? String) ?? "") { ready = true; break }
                usleep(50_000)
            }
            // Still type (keys are legitimate for non-text targets, e.g. Calculator), but say so clearly.
            if !ready {
                let role = focusedEl().flatMap { getAttr($0, "AXRole") as? String } ?? "nothing"
                focusWarning = " — WARNING: no text field had focus (keys went to \(role.replacingOccurrences(of: "AX", with: "").lowercased())); click the field or pass --ref N"
            }
        }
        target = focusedEl()
    }
    var how = "keystrokes"
    let focused = target.map { (getAttr($0, "AXFocused") as? Bool) ?? false } ?? false
    let atEnd = optAt.map { $0 == "end" } ?? (optRef != nil && !focused)
    if !optKeys, let el = target, axInsert(el, text, atEnd: atEnd) {
        how = "AX insert" + (atEnd ? " at end" : " at caret")
    } else {
        activate(actPid)
        if optKeys, let el = target, textRoles.contains((getAttr(el, "AXRole") as? String) ?? "") {
            // Give the field real keyboard focus with one mouse click, the way a person would. An app can
            // report a text area as focused while keystrokes still go elsewhere (after Notes' cmd+n they go
            // to the sidebar, whose type-to-select swallows them). Click near the bottom of the field, usually
            // empty space, so no checkbox or link is hit, then restore the caret/selection it had.
            let r = fetch(el)
            if r.frame.size != .zero {
                let saved = getAttr(el, "AXSelectedTextRange")
                mouseClick(CGPoint(x: r.frame.midX, y: r.frame.maxY - min(12, r.frame.height / 2)))
                usleep(120_000)
                if let s = saved, CFGetTypeID(s) == AXValueGetTypeID() {
                    AXUIElementSetAttributeValue(el, "AXSelectedTextRange" as CFString, s)
                }
            }
        } else if let el = target, optRef != nil, !focused,
                  AXUIElementSetAttributeValue(el, "AXFocused" as CFString, kCFBooleanTrue) != .success, let p = center(el) {
            mouseClick(p)
        }
        if let el = target, atEnd, let v = getAttr(el, "AXValue") as? String {
            var r = CFRange(location: v.utf16.count, length: 0)
            if let rv = AXValueCreate(.cfRange, &r) { AXUIElementSetAttributeValue(el, "AXSelectedTextRange" as CFString, rv) }
        }
        usleep(150_000)  // let a just-created or just-focused field get ready for input
        // An empty field can have no value at all: treat that as "" so the landed-text check still runs.
        let before: String? = target.map { (getAttr($0, "AXValue") as? String) ?? "" }
        typeText(text)
        usleep(150_000)
        if let el = target, let b = before {
            // Check every typed line landed (skip text with tabs: those fill other fields or table cells).
            // Ignore whitespace (apps reformat input, e.g. Contacts shows 96910380 as "96910 380"), and give
            // the app up to ~1 s to report the new value: some update what accessibility sees with a delay.
            let lines = text.split(separator: "\n").map(String.init).filter { !$0.isEmpty }
            let squash: (String) -> String = { $0.filter { !$0.isWhitespace } }
            var after = b
            var missing: [String] = []
            let appEl = AXUIElementCreateApplication(actPid)
            for _ in 0..<10 {
                after = (getAttr(el, "AXValue") as? String) ?? b
                // Some fields hand typing to a separate editor element that takes focus (Contacts' phone
                // field); the original element never reports the new text. Read the focused one too.
                if let f = getAttr(appEl, "AXFocusedUIElement"), CFGetTypeID(f) == AXUIElementGetTypeID(),
                   let fv = getAttr(f as! AXUIElement, "AXValue") as? String, fv != after {
                    after = after + "\n" + fv
                }
                let a = squash(after)
                missing = text.contains("\t") ? [] : lines.filter { !a.contains(squash($0)) }
                if after != b && missing.isEmpty { break }
                usleep(100_000)
            }
            if after == b {
                how = "keystrokes — WARNING: element value unchanged, text may not have landed"
            } else if !missing.isEmpty {
                how = "keystrokes — WARNING: only part of the text landed; missing: " +
                      missing.map { "'\(clip($0, 40))'" }.joined(separator: ", ")
            }
        }
    }
    afterAction(pid, "type \(text.count) chars via \(how)\(focusWarning)", t0)

case "select":
    // Select text inside a text element (to then format it via a menu or key), or place the caret.
    guard let ref = args.first else { die("usage: axdom select <ref> <text> [--nth N] | axdom select <ref> --at start|end") }
    let t0 = now()
    let (el, _, rf) = resolve(ref)
    let value = (getAttr(el, "AXValue") as? String) ?? ""
    let u = Array(value.utf16)
    var range = CFRange(location: 0, length: 0)
    if args.count >= 2 {
        let needle = Array(args[1].replacingOccurrences(of: "\\n", with: "\n").utf16)
        var found = 0, loc = -1, i = 0
        while !needle.isEmpty && i + needle.count <= u.count {
            if Array(u[i..<i + needle.count]) == needle { found += 1; if found == optNth { loc = i; break } }
            i += 1
        }
        if loc < 0 { die("text not found in ref \(ref) (occurrence \(optNth)); `axdom read \(ref)` shows its full text") }
        range = CFRange(location: loc, length: needle.count)
    } else if optAt == "end" {
        range = CFRange(location: u.count, length: 0)
    } else if optAt != "start" {
        die("usage: axdom select <ref> <text> [--nth N] | axdom select <ref> --at start|end")
    }
    AXUIElementSetAttributeValue(el, "AXFocused" as CFString, kCFBooleanTrue)
    guard let rv = AXValueCreate(.cfRange, &range),
          AXUIElementSetAttributeValue(el, "AXSelectedTextRange" as CFString, rv) == .success
    else { die("ref \(ref) does not support text selection") }
    afterAction(rf.pid, "select \(range.length) chars at \(range.location)", t0)

case "find":
    // Search instead of a whole snapshot: elements whose tag/role and text match, with their refs.
    // Refs are the same ones a snapshot would give (and become the current snapshot's refs).
    guard let name = args.first ?? optApp, let app = findApp(name) else { die("usage: axdom find <App> [--role R] [--name text] [--limit N]") }
    if optRole == nil && optName == nil { die("find: give --role and/or --name") }
    snapshot(app, quiet: true)
    let role = optRole.map { $0.lowercased().replacingOccurrences(of: "ax", with: "") }
    let needle = optName?.lowercased()
    var hits: [String] = []
    for l in out.split(separator: "\n") {
        let t = l.trimmingCharacters(in: .whitespaces)
        guard t.hasPrefix("<"), !t.hasPrefix("</"), !t.hasPrefix("<!--") else { continue }
        let tag = String(t.dropFirst().prefix { $0.isLetter }).lowercased()
        if let r = role, tag != r, !(r == "input" && tag == "search"), !(r == "textarea" && tag == "input") { continue }
        if let n = needle, !t.lowercased().contains(n) { continue }
        hits.append(t)
    }
    if !lastDialogs.isEmpty { print("<!-- open now: \(lastDialogs.joined(separator: ", ")); deal with it first -->") }
    for h in hits.prefix(optLimit) { print(h) }
    print("<!-- \(hits.count) match\(hits.count == 1 ? "" : "es")\(hits.count > optLimit ? ", first \(optLimit) shown (--limit N)" : "") -->")
    if hits.isEmpty {
        print("<!-- Not every control is exposed (e.g. Music's volume popover). The app's menus often have the command: axdom menu \(app.localizedName ?? name) -->")
    }

case "read":
    // Full text of an element (snapshots clip long values).
    guard let ref = args.first else { die("usage: axdom read <ref>") }
    let (el, e, _) = resolve(ref)
    let r = fetch(el)
    var acc: [String] = []
    if r.value.isEmpty { let n = Node(el, r, e.path); n.kids = r.children.enumerated().map { build($1, e.path + [$0], 1) }; texts(n, &acc) }
    print(r.value.isEmpty ? acc.joined(separator: "\n") : r.value)

case "key":
    guard let combo = args.first else { die("usage: axdom key \"<combo> [<combo> ...]\" [--app App]") }
    let t0 = now()
    let pid = optApp.flatMap { findApp($0)?.processIdentifier } ?? loadRefs().pid
    activate(pid)
    // several combos in one call: "tab tab return", "cmd+a delete"
    for c in combo.split(separator: " ").map(String.init) where !c.isEmpty {
        if focusedPid() != pid { die("\(NSRunningApplication(processIdentifier: pid)?.localizedName ?? "app") lost focus; stopped before '\(c)'") }
        pressKey(c); usleep(60_000)
    }
    afterAction(pid, "key \(combo)", t0)

// --- baseline (screenshot + coordinates), used only for benchmarking against the DOM approach ---
case "shot":
    // Full main display scaled to 1280px wide (what computer-use agents typically see).
    // Image pixel coordinates are what `mouse` takes.
    guard args.count >= 2, let app = findApp(args[0]) else { die("usage: axdom shot <App> <out.png>") }
    let t0 = now()
    activate(app.processIdentifier)
    let screenW = NSScreen.screens.first?.frame.width ?? 1440
    let screenH = NSScreen.screens.first?.frame.height ?? 900
    let cap = Process(); cap.executableURL = URL(fileURLWithPath: "/usr/sbin/screencapture")
    cap.arguments = ["-x", "-m", args[1]]; try? cap.run(); cap.waitUntilExit()
    let width = 1280.0
    let rs = Process(); rs.executableURL = URL(fileURLWithPath: "/usr/bin/sips")
    rs.arguments = ["--resampleWidth", String(Int(width)), args[1]]
    rs.standardOutput = FileHandle.nullDevice; try? rs.run(); rs.waitUntilExit()
    try? FileManager.default.createDirectory(at: stateDir, withIntermediateDirectories: true)
    try? JSONSerialization.data(withJSONObject: ["pid": app.processIdentifier, "x": 0, "y": 0, "scale": Double(screenW) / width])
        .write(to: stateDir.appendingPathComponent("shot.json"))
    info(String(format: "shot %dx%d px in %.0fms → %@", Int(width), Int(width * Double(screenH / screenW)), now() - t0, args[1]))

case "mouse":
    // click at window-relative point coordinates taken from the last `shot`
    guard args.count >= 2, let px = Double(args[0]), let py = Double(args[1]),
          let d = try? Data(contentsOf: stateDir.appendingPathComponent("shot.json")),
          let o = try? JSONSerialization.jsonObject(with: d) as? [String: Any],
          let pid = o["pid"] as? Int32 else { die("usage: axdom mouse <x> <y>   (after `axdom shot`)") }
    let ox = (o["x"] as? Double) ?? 0, oy = (o["y"] as? Double) ?? 0, sc = (o["scale"] as? Double) ?? 1
    activate(pid)
    mouseClick(CGPoint(x: ox + px * sc, y: oy + py * sc))
    info("mouse click at \(Int(px)),\(Int(py))")

case "menu":
    // progressive disclosure: `menu App` lists top-level menus, `menu App File` prints that menu.
    // Its refs are added to the current snapshot's refs instead of replacing them.
    guard let name = args.first, let app = findApp(name) else { die("usage: axdom menu <App> [MenuName]") }
    let want = args.count > 1 ? args[1].lowercased() : nil
    optMenus = true
    let appEl = AXUIElementCreateApplication(app.processIdentifier)
    AXUIElementSetMessagingTimeout(appEl, 2.0)
    let prev = (try? Data(contentsOf: refPath)).flatMap { try? JSONDecoder().decode(RefFile.self, from: $0) }
    let samePid = prev?.pid == app.processIdentifier
    prevKeys = samePid ? (prev?.keys ?? [:]) : [:]
    nextRef = (prevKeys.values.compactMap { Int($0) }.max() ?? 0) + 1
    keys = [:]; keySeen = [:]; refs = [:]; out = ""
    let root = build(appEl, [], 0)
    guard let bar = root.kids.first(where: { $0.raw.role == "AXMenuBar" }) else { die("no menu bar") }
    if let w = want {
        guard let m = bar.kids.first(where: { $0.raw.title.lowercased() == w }) else {
            die("no menu '\(args[1])'; menus: " + bar.kids.map { $0.raw.title }.filter { !$0.isEmpty }.joined(separator: ", "))
        }
        emit(m, 0)
    } else {
        out = "menus: " + bar.kids.map { $0.raw.title }.filter { !$0.isEmpty }.joined(separator: " | ") + "\n"
    }
    var mergedRefs = samePid ? (prev?.refs ?? [:]) : [:]
    for (k, v) in refs { mergedRefs[k] = v }
    var mergedKeys = samePid ? (prev?.keys ?? [:]) : [:]
    for (k, v) in keys { mergedKeys[k] = v }
    try? FileManager.default.createDirectory(at: stateDir, withIntermediateDirectories: true)
    try? JSONEncoder().encode(RefFile(pid: app.processIdentifier, app: app.localizedName ?? "", refs: mergedRefs,
                                      keys: mergedKeys, text: samePid ? prev?.text : nil)).write(to: refPath)
    print(out, terminator: "")

default:
    die("unknown command \(cmd)")
}
