import AppKit
import ApplicationServices
import Foundation
import FreefallCore

// MARK: - Drive mode: verify keyboard focus before 'type'
//
// In Drive mode typed text is posted as key events, so it lands in whatever
// has keyboard focus. Before this check a 'type' after a click that missed or
// was ignored (YouTube's search box while Brave's address bar still had
// focus) typed into the wrong field, and the line still reported success.
//
// Before a plain 'type', the executor now reads the focused element of the
// app that gets the keys and types only into an editable text input: the one
// under the point of the click just before, when there was one. When focus is
// not there yet it polls briefly, clicks that point once more (the same path
// and window checks as the first click), but only when the app's hit test says
// an editable text input is there, and polls again; otherwise nothing is
// clicked again, nothing is typed and the line fails with 'input_not_focused'. After typing into a
// readable field it checks the text is in the field's value, else it reports
// 'typed_text_not_seen' instead of success, and the brain stops the task. An
// app that does not answer Accessibility is never typed into blind: the line
// fails with 'input_not_focused' and nothing is typed.

/// The focused element as drive mode reads it. A testable seam over AXNode.
struct FocusedInput {
    var role: String
    var subrole: String
    /// A text input: text field, text area, search field or combo box, or
    /// editable web content (Chromium and WebKit report AXEditableAncestor).
    var editable: Bool
    var isSecure: Bool
    /// Quartz global points; nil when the app does not report one.
    var frame: CGRect?
    /// Title, label, placeholder or id (untrusted app text).
    var name: String
    var readValue: () -> String?
    /// The selected text, read before typing (nil: none or unreadable).
    var readSelectedText: () -> String? = { nil }
    /// Mail's compose body only: the text it shows, which its AXValue does
    /// not hold (WebAreaText). nil for every other input. Never logged.
    var readWebText: (() -> String?)?
    /// False when the input sits in a standard window behind its app's
    /// focused window (`AXSearch.inWindowBehind`): the app names it focused
    /// after AX focus, but keys go to the window in front. True when unknown.
    var inFrontWindow: () -> Bool
    /// The process the input belongs to: the app the keys are delivered to
    /// (`typed_bundle`, Executor.deliveredBundle). nil when unknown.
    var pid: pid_t?
    /// The input's accessibility identifier (untrusted app text; Safari's
    /// address bar: WEB_BROWSER_ADDRESS_AND_SEARCH_FIELD), for `focus_id`.
    var identifier: String = ""
    /// The app's own chrome: the walk up the input's parents reached the
    /// window with no AXWebArea on the way (AXSearch.chromeWalk): a
    /// browser's address bar is, a page's field is not, nil when the walk
    /// ended before the window. The brain's chrome marker (`focus_chrome`,
    /// gate.chrome_marked): a page cannot set it.
    var chrome: Bool?

    init(role: String, subrole: String = "", editable: Bool, isSecure: Bool = false, frame: CGRect? = nil,
         name: String = "", readValue: @escaping () -> String? = { nil }, readWebText: (() -> String?)? = nil,
         inFrontWindow: @escaping () -> Bool = { true }, pid: pid_t? = nil, identifier: String = "", chrome: Bool? = nil)
    {
        self.role = role
        self.subrole = subrole
        self.editable = editable
        self.isSecure = isSecure
        self.frame = frame
        self.name = name
        self.readValue = readValue
        self.readWebText = readWebText
        self.inFrontWindow = inFrontWindow
        self.pid = pid
        self.identifier = identifier
        self.chrome = chrome
    }

    init(_ node: AXNode) {
        role = node.role
        subrole = node.subrole
        isSecure = node.isSecure
        pid = node.pid
        identifier = node.identifier
        chrome = Self.chrome(of: node)
        // A web area takes typing only when it is Mail's compose body (an
        // empty one has no children, a value that can be set, and sits in a
        // window with the To or Subject field). A settable web area in any
        // other app is no text input.
        let composeBody = MailComposeBody.webAreaTakesTyping(node)
        editable = node.isText || node.attr("AXEditableAncestor") != nil || composeBody
        frame = node.frame
        name = [node.title, node.label, node.string("AXPlaceholderValue") ?? "", node.identifier]
            .first(where: { !$0.isEmpty }) ?? ""
        readValue = { node.value }
        readSelectedText = { node.string(kAXSelectedTextAttribute) }
        readWebText = composeBody && !isSecure ? { WebAreaText.read(node) } : nil
        inFrontWindow = { !AXSearch.inWindowBehind(node, app: AXNode.application(pid: node.pid)) }
    }

    /// The point is on the field, or within 'slack' points of it (a click on
    /// its padding or its search icon focuses it too).
    func holds(_ p: CGPoint, slack: CGFloat = Executor.focusPointSlack) -> Bool {
        guard let f = frame, f.width > 0, f.height > 0 else { return true }  // no frame: cannot tell, do not refuse
        return f.insetBy(dx: -slack, dy: -slack).contains(p)
    }

    /// textfield "Search", for errors; never the field's value.
    var describe: String {
        let r = (role.hasPrefix("AX") ? String(role.dropFirst(2)) : role).lowercased()
        let shown = String(name.prefix(60))
        if shown.isEmpty { return r.isEmpty ? "an unnamed element" : r }
        return "\(r.isEmpty ? "element" : r) \"\(shown)\""
    }

    /// For 'observed': role, names and markers, never the value.
    var report: [String: String] {
        var d = ["focus_role": role, "focus_editable": editable && !isSecure ? "true" : "false"]
        if !subrole.isEmpty { d["focus_subrole"] = subrole }
        if !name.isEmpty { d["focus_name"] = String(name.prefix(80)) }
        if !identifier.isEmpty { d["focus_id"] = String(identifier.prefix(80)) }
        if isSecure { d["focus_secure"] = "true" }
        if let chrome { d["focus_chrome"] = chrome ? "true" : "false" }
        return d
    }

    /// Whether `node` is its app's own chrome, from the roles of its parents
    /// up to the window (AXSearch.chromeWalk, which the focus reports use):
    /// true past no AXWebArea, false under one, nil when the walk ended first.
    static func chrome(of node: AXNode) -> Bool? {
        var ancestors: [String] = []
        var n: AXNode? = node.parent
        while let x = n, ancestors.count < AXSearch.chromeWalkLimit, x.role != "AXApplication" {
            AXUIElementSetMessagingTimeout(x.element, 0.2)
            ancestors.append(x.role)
            if x.role == "AXWindow" || x.role == "AXWebArea" { break }
            n = x.parent
        }
        return AXSearch.chromeWalk(focusRole: node.role, ancestors: ancestors)
    }
}

/// What reading keyboard focus gave.
enum FocusRead {
    /// The app does not answer Accessibility (or Freefall is not trusted).
    case unreadable
    /// The app answered: nothing has keyboard focus.
    case nothing
    case element(FocusedInput)
}

/// The outcome of the check before typing.
enum FocusCheck {
    case verified(FocusedInput)
    /// Accessibility cannot say: nothing is typed (input_not_focused).
    case unverifiable
    /// Nothing is typed; the reason, for the brain.
    case failed(String)
}

/// The left click just before, whose point typed text should land under.
struct PendingClick {
    let command: Command
    let mapping: Mapping
    let at: CGPoint
    let time: Double
}

extension Executor {
    /// Nothing was typed: no text input had keyboard focus.
    static let inputNotFocused = "input_not_focused"
    /// Keys went out, but the field does not show the text.
    static let typedTextNotSeen = "typed_text_not_seen"
    /// Why an unverifiable focus refuses the line.
    static let focusUnreadable = "this app does not tell Accessibility which field has keyboard focus"
    /// A click this close to a text field's frame still counts as on it.
    static let focusPointSlack: CGFloat = 24
    /// A click older than this (seconds) does not say where text should go.
    static let pendingClickTTL: Double = 15

    /// The process whose focused element HID keys reach, for the focus check
    /// before a Drive `type`: the app Accessibility names as focused
    /// system-wide (`focusedAppPID`; a panel such as Spotlight takes the
    /// keyboard while another app stays in front, and NSWorkspace keeps
    /// naming that app), never Freefall itself; else the app in front,
    /// `substituted`. A substituted read serves Drive's own check alone
    /// (never type into an unverified input): the app in front's focus is
    /// where the keyboard was, not where it is (verify 3j: Spotlight open
    /// over Safari while Accessibility named no focused app, Safari still
    /// naming its stale address bar), so it is no evidence of where the keys
    /// went, and the result then carries no account (no focus_verified,
    /// typed_bundle, typed_landed or focus_*). With no Accessibility the
    /// read in either fails closed (unverifiable).
    func keysFocus() -> (pid: pid_t?, substituted: Bool) {
        if let pid = focusedAppPID(), pid > 0, pid != ownPID { return (pid, false) }
        return (frontmostPID(), true)
    }

    /// The bundle id a type line's result names for the app its keys went
    /// to (`typed_bundle`): the process of the input that had the keyboard.
    /// The app in front's bundle as it is (keys_bundle names it anyway);
    /// another process's (a panel with the keyboard: Spotlight over Finder)
    /// only for a bundle under /System, not the data volume mounted at
    /// /System/Volumes, which SIP keeps for Apple's own: an app could name
    /// itself com.apple.Spotlight, but could not live there (the rule of
    /// client.state focus_app_bundle, ClientSession.panelBundle). Never
    /// Freefall itself; nil when the process, its bundle or its path is
    /// unknown, or the bundle is empty or over 255 characters.
    static func deliveredBundle(pid: pid_t?, front: pid_t?, own: pid_t, bundle: String?, url: URL?) -> String? {
        guard let pid, pid > 0, pid != own, let bundle, !bundle.isEmpty, bundle.count <= 255 else { return nil }
        if pid == front { return bundle }
        guard let url, ClientSession.systemBundlePath(url.standardizedFileURL.path) else { return nil }
        return bundle
    }

    /// The focused element of an app, through Accessibility.
    static func readAXFocus(_ pid: pid_t) -> FocusRead {
        guard AXIsProcessTrusted() else { return .unreadable }
        let app = AXUIElementCreateApplication(pid)
        AXUIElementSetMessagingTimeout(app, 0.5)
        var v: CFTypeRef?
        switch AXUIElementCopyAttributeValue(app, kAXFocusedUIElementAttribute as CFString, &v) {
        case .success:
            guard let v, CFGetTypeID(v) == AXUIElementGetTypeID() else { return .nothing }
            return .element(FocusedInput(AXNode(v as! AXUIElement)))
        case .noValue, .attributeUnsupported:
            return .nothing
        default:
            return .unreadable
        }
    }

    /// The element of an app at a Quartz global point, through Accessibility.
    static func readAXElement(_ pid: pid_t, at p: CGPoint) -> FocusRead {
        guard AXIsProcessTrusted() else { return .unreadable }
        let app = AXUIElementCreateApplication(pid)
        AXUIElementSetMessagingTimeout(app, 0.5)
        var out: AXUIElement?
        switch AXUIElementCopyElementAtPosition(app, Float(p.x), Float(p.y), &out) {
        case .success:
            guard let out else { return .nothing }
            return .element(FocusedInput(AXNode(out)))
        case .noValue:
            return .nothing
        default:
            return .unreadable
        }
    }

    /// Text worth checking focus for: something printable, not only Return or Tab.
    static func typesText(_ text: String) -> Bool {
        text.unicodeScalars.contains { !CharacterSet.controlCharacters.contains($0) }
    }

    /// Text whose arrival the field's value can show: no line break or other
    /// control character (Return may submit and clear the field, Tab moves
    /// focus), and short enough to read back.
    static func checksLanding(_ text: String) -> Bool {
        text.count <= 500 && typesText(text) && !text.unicodeScalars.contains { CharacterSet.controlCharacters.contains($0) }
    }

    /// Text with line breaks, the only control characters in it: Return goes
    /// out between its lines. `checksLanding` skips it, as Return may submit
    /// and clear the field; `linesLanded` checks it without counting a
    /// cleared field against it.
    static func checksLines(_ text: String) -> Bool {
        text.count <= 500 && typesText(text) && text.contains("\n")
            && text.unicodeScalars.allSatisfy { $0 == "\n" || !CharacterSet.controlCharacters.contains($0) }
    }

    /// What polling a field's value after typing text with line breaks said.
    /// `lines`, the line's own outcome: true when every nonempty line of the
    /// text is in the value once more than before the keys; false only when
    /// the value changed and kept what it had, yet a line of the text is not
    /// in it (Notes took the line breaks of "\nbutter\n" and dropped the
    /// letters, and the line still reported success, case real-236); nil
    /// when the value got shorter (Return sent the message and emptied the
    /// box), never changed, or could not be read: cannot tell, so a line that
    /// may have sent is never reported as not landed. `read`, the evidence
    /// verdict (`typed_landed`): Executor.readBack, the one standard, on the
    /// full text as typed, line breaks included, over the same reads; nil
    /// when the value was never read. The per-line count governs the line
    /// alone, never the verdict: "Chrome\nX" into an empty field that shows
    /// "ChromeX" (the line break lost) has every line in it and the typed
    /// text zero times, so the line passes and the verdict is false (verify
    /// 3f).
    struct LinesRead: Equatable {
        var lines: Bool?
        var read: ReadBack?
    }

    func linesLanded(_ text: String, before: String?, in field: FocusedInput, bundle: String? = nil) -> LinesRead {
        guard let before, !field.isSecure, typeLandWait > 0, !Self.valueHidesText(field, bundle: bundle) else { return LinesRead() }
        let lines = text.split(separator: "\n").map { Self.normalizeAXText(String($0)) }.filter { !$0.isEmpty }
        guard !lines.isEmpty else { return LinesRead() }
        let normBefore = Self.normalizeAXText(before)
        func landed(_ after: String) -> Bool {
            Set(lines).allSatisfy { line in
                let wanted = lines.filter { $0 == line }.count
                return Self.occurrenceCount(of: line, in: after) >= Self.occurrenceCount(of: line, in: normBefore) + wanted
            }
        }
        let polls = max(1, Int((typeLandWait * 1000 / 30).rounded()))
        var out = LinesRead()
        var changed = false
        for i in 0..<polls {
            if let raw = field.readValue() {
                let after = Self.normalizeAXText(raw)
                // The verdict: .landed once any read shows the whole text once
                // more than before the keys; else .shown over .notSeen.
                let read = Self.readBack(of: text, before: before, after: raw)
                if out.read != .landed, out.read == nil || read != .notSeen { out.read = read }
                if after.count < normBefore.count { return out }  // emptied or replaced: cannot tell, and nothing more lands
                if out.lines != true {
                    if landed(after) { out.lines = true } else if after != normBefore { changed = true }
                }
                // Done once the lines and the whole text landed. The lines
                // alone keep the polling on: the line break is the last key
                // out, and the field may show it a read later.
                if out.lines == true, out.read == .landed { return out }
            }
            if i < polls - 1 { focusSleep(30_000) }
        }
        if out.lines != true { out.lines = changed ? false : nil }
        return out
    }

    /// Poll the focus of the app that gets the keys until it is an editable
    /// input (under 'point' when given), for at most 'focusSettle' seconds.
    func waitForInputFocus(pid: () -> pid_t?, near point: CGPoint?) -> FocusCheck {
        let polls = max(1, Int((focusSettle * 1000 / 30).rounded()))
        var last: FocusRead = .nothing
        for i in 0..<polls {
            if let p = pid() {
                last = readFocus(p)
                switch last {
                case .unreadable:
                    return .unverifiable
                case .element(let f) where f.editable && (point.map { f.holds($0) } ?? true) && f.inFrontWindow():
                    return .verified(f)
                default:
                    break
                }
            }
            if i < polls - 1 { focusSleep(30_000) }
        }
        switch last {
        case .element(let f) where f.editable && !f.inFrontWindow():
            // Mail took AX focus on the body of a draft behind another draft;
            // the keys would reach the draft in front (case mail-005).
            return .failed("keyboard focus is in \(f.describe) in a window behind the one in front")
        case .element(let f) where f.editable:
            return .failed("keyboard focus is in \(f.describe), not the text field at the point clicked")
        case .element(let f):
            return .failed("keyboard focus is on \(f.describe), which is not a text field")
        default:
            return .failed("nothing has keyboard focus")
        }
    }

    /// The check before a drive-mode 'type': verify; else click the field
    /// again once (the same command, so the same window checks) and verify
    /// again. The second click goes out only when the app says an editable
    /// text input is at the point: a click that landed on Send, Pay or a
    /// toggle is never repeated (found in review).
    func verifyInputFocus(pid: () -> pid_t?, click: PendingClick?) -> FocusCheck {
        let first = waitForInputFocus(pid: pid, near: click?.at)
        guard case .failed(let why) = first, let click else { return first }
        guard let p = pid() else { return .failed("\(why); nothing was clicked again") }
        switch readElementAt(p, click.at) {
        case .element(let hit) where hit.editable:
            break
        case .element(let hit):
            return .failed("\(why); the point clicked is \(hit.describe), not a text field, so it was not clicked again")
        default:
            return .failed("\(why); Accessibility does not say what is at the point clicked, so it was not clicked again")
        }
        let again = execute(click.command, mapping: click.mapping)
        lastClickForFocus = nil
        guard again.ok else {
            return .failed("\(why); clicking the field again failed (\(again.error ?? "unknown error"))")
        }
        let second = waitForInputFocus(pid: pid, near: click.at)
        if case .failed(let still) = second { return .failed("\(still), even after clicking it again") }
        return second
    }

    /// A field whose value does not hold its text: VS Code's editor outside
    /// screen reader mode names itself "The editor is not accessible at this
    /// time. To enable screen reader optimized mode, ...", and its value
    /// never shows what was typed (case editor-006: the line went in and
    /// failed with typed_text_not_seen). Its landing is unknown, not "not seen".
    /// Only in VS Code itself (`bundle`, the app the keys went to): a web page
    /// or another app could name a field the same way to skip the check.
    static let vsCodeBundleID = "com.microsoft.VSCode"

    static func valueHidesText(_ field: FocusedInput, bundle: String?) -> Bool {
        guard bundle?.caseInsensitiveCompare(vsCodeBundleID) == .orderedSame else { return false }
        let name = field.name.lowercased()
        return name.contains("not accessible at this time") || name.contains("screen reader optimized mode")
    }

    /// The same text typed over a selection that held exactly it (Cmd+A,
    /// then the field's own text again: multi-005, real-237): the value
    /// cannot change, so the line passes when the value still holds the
    /// text. The verdict does not (`typed_landed` false, readBack .shown):
    /// the read-back shows no new occurrence, and cannot tell the keys from
    /// none at all. An empty or different selection, or a value without the
    /// text, does not count (lost keys in an append still fail).
    static func retypedSelection(_ text: String, selected: String?, after: String) -> Bool {
        guard let selected else { return false }
        let typed = normalizeAXText(text)
        guard !typed.isEmpty, normalizeAXText(selected) == typed else { return false }
        return normalizeAXText(after).contains(typed)
    }

    /// After typing: poll the field's value for the text (Executor.readBack,
    /// the one standard). `.landed` as soon as a read shows one more
    /// occurrence of the text than before the keys. Else, once the window
    /// ends: `.shown` when a read showed the text in a changed value, or the
    /// same text over a selection that held exactly it (the line passes, the
    /// verdict is false); `.notSeen` when every read did neither (the line
    /// fails); nil when the value could not be read (nothing to check). A
    /// read midway through the keys can show the text once, as before them,
    /// so the polling goes on for the new occurrence. Mail's compose body is
    /// read through its text instead (`webBefore`: that text before typing).
    /// A body whose text could not be read before typing is not landed: a
    /// signature or a quoted reply may already hold the line, and without the
    /// before read that would pass as the typed text.
    func textLanded(_ text: String, before: String?, webBefore: String? = nil, in field: FocusedInput,
                    bundle: String? = nil, selected: String? = nil) -> ReadBack?
    {
        if let readWeb = field.readWebText, !field.isSecure, typeLandWait > 0 {
            guard let webBefore else { return .notSeen }
            return webTextLanded(text, before: webBefore, read: readWeb)
        }
        guard let before, !field.isSecure, typeLandWait > 0, !Self.valueHidesText(field, bundle: bundle) else { return nil }  // 0 turns the check off
        let polls = max(1, Int((typeLandWait * 1000 / 30).rounded()))
        var readable = false
        var shown = false
        for i in 0..<polls {
            if let after = field.readValue() {
                readable = true
                switch Self.readBack(of: text, before: before, after: after) {
                case .landed: return .landed
                case .shown: shown = true
                case .notSeen: if Self.retypedSelection(text, selected: selected, after: after) { shown = true }
                }
            }
            if i < polls - 1 { focusSleep(30_000) }
        }
        return shown ? .shown : readable ? .notSeen : nil
    }

    /// Mail's compose body: its AXValue stays "" whatever it shows, so its
    /// text is polled instead. Landed only when that text shows the typed
    /// text once more than before; read but without it, or never readable,
    /// is not seen (typed_text_not_seen), never unknown.
    func webTextLanded(_ text: String, before: String, read: () -> String?) -> ReadBack {
        let polls = max(1, Int((typeLandWait * 1000 / 30).rounded()))
        for i in 0..<polls {
            if let after = read(), Self.readBack(of: text, before: before, after: after) == .landed { return .landed }
            if i < polls - 1 { focusSleep(30_000) }
        }
        return .notSeen
    }

    /// After a drive-mode click: the editable input it focused, when one
    /// shows up within 'clickFocusWait' seconds. Goes to the brain's safety
    /// gate, which otherwise cannot tell a search field from a Send button.
    /// 'at': the click's point; nil after a key press (Cmd+L, Tab), where
    /// the focused input is reported wherever it is.
    /// The field with keyboard focus before a key, for `focusAfterPress`:
    /// in the process the keys are bound to (`pid`), else the app in front.
    func focusBeforePress(pid bound: pid_t?) -> FocusedInput? {
        guard let pid = bound ?? frontmostPID(), case .element(let f) = readFocus(pid) else { return nil }
        return f
    }

    /// After a key that may move focus (Cmd+L, Tab): where it went, only once
    /// it is another field than before the key. Right after Tab the app can
    /// still report the field the Tab left, which must never pass as the
    /// field the next keys go to (found in review). `focus_changed` tells
    /// the brain the client saw focus move.
    func focusAfterPress(before: FocusedInput?) -> [String: String] {
        let polls = max(1, Int((clickFocusWait * 1000 / 30).rounded()))
        for i in 0..<polls {
            guard let pid = frontmostPID() else { return [:] }
            switch readFocus(pid) {
            case .unreadable:
                return [:]
            case .element(let f) where f.editable && !f.isSecure && !(before.map { Self.sameField($0, f) } ?? false):
                var r = f.report
                r["focus_changed"] = "true"
                return r
            default:
                break
            }
            if i < polls - 1 { focusSleep(30_000) }
        }
        return [:]
    }

    /// The same element as far as Accessibility tells: role, subrole, name
    /// and frame.
    static func sameField(_ a: FocusedInput, _ b: FocusedInput) -> Bool {
        a.role == b.role && a.subrole == b.subrole && a.name == b.name && a.frame == b.frame
    }

    func focusAfterClick(at p: CGPoint?) -> [String: String] {
        let polls = max(1, Int((clickFocusWait * 1000 / 30).rounded()))
        for i in 0..<polls {
            guard let pid = frontmostPID() else { return [:] }
            switch readFocus(pid) {
            case .unreadable:
                return [:]
            case .element(let f) where f.editable && !f.isSecure && (p.map { f.holds($0) } ?? true):
                return f.report
            default:
                break
            }
            if i < polls - 1 { focusSleep(30_000) }
        }
        return [:]
    }
}
