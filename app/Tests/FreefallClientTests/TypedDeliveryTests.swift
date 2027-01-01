import ApplicationServices
import CoreGraphics
import Foundation
import Testing
@testable import FreefallClient
@testable import FreefallCore

/// A `type` line's result carries the client's own account of where its keys
/// went, captured in the action that delivered them (computer.command.results
/// observed: `typed_bundle` and `typed_landed`, beside the verified input's
/// `focus_role`, `focus_subrole` and `focus_name`). HID keys reach the system's
/// keyboard focus, which Spotlight's panel holds while another app stays in
/// front, so the input is read in the app Accessibility names as focused
/// system-wide, not the app NSWorkspace names in front. The brain scores the
/// Return after the agent's own query on this account alone: a focus read
/// after the fact shows where the keyboard is when it runs, not where the
/// typing went (verify 3d). The read-back is a verdict, never the text.
/// Offline: no AX, no capture.
@Suite struct TypedDeliveryTests {
    static let m = Mapping(shotW: 1000, shotH: 1000, display: DisplayGeometry(id: 1, x: 0, y: 0, widthPt: 1000, heightPt: 1000, scale: 1))
    static let finder: pid_t = 42
    static let spotlight: pid_t = 300
    static let spotlightBundle = "com.apple.Spotlight"
    static let spotlightURL = URL(fileURLWithPath: "/System/Library/CoreServices/Spotlight.app")
    static let finderURL = URL(fileURLWithPath: "/System/Library/CoreServices/Finder.app")

    /// Spotlight's search field as Accessibility shows it: a text field with
    /// the search subrole, its placeholder as its name, in Spotlight's
    /// process. Its value reads `before` once (before the keys), then `after`.
    static func field(pid: pid_t = spotlight, before: String? = "", after: String? = "Chrome",
                      role: String = "AXTextField", subrole: String = "AXSearchField", name: String = "Spotlight Search") -> FocusedInput {
        var reads = 0
        var f = FocusedInput(role: role, subrole: subrole, editable: true, frame: CGRect(x: 300, y: 200, width: 600, height: 44),
                             name: name, pid: pid)
        f.readValue = { reads += 1; return reads == 1 ? before : after }
        return f
    }

    /// A Drive executor with Finder in front and `keyboard` the app
    /// Accessibility names as focused system-wide (Spotlight's panel).
    func executor(keyboard: pid_t? = spotlight, focus: @escaping (pid_t) -> FocusRead,
                  read: ((pid_t) -> Void)? = nil) -> (Executor, RecordingPoster) {
        let poster = RecordingPoster()
        let ex = Executor(mode: .drive, poster: poster)
        ex.frontmostPID = { Self.finder }
        ex.focusedAppPID = { keyboard }
        ex.readFocus = { pid in read?(pid); return focus(pid) }
        ex.focusSleep = { _ in }
        ex.typesIntoSecureField = { false }  // the stub pids cannot be read
        ex.bundleOfPID = { pid in [Self.spotlight: Self.spotlightBundle, Self.finder: "com.apple.finder"][pid] }
        ex.bundleURLOfPID = { pid in [Self.spotlight: Self.spotlightURL, Self.finder: Self.finderURL][pid] }
        return (ex, poster)
    }

    func typed(_ poster: RecordingPoster) -> Bool { poster.log.contains { $0.0.kind == .unicode || $0.0.kind == .keyDown } }

    @Test func theInputIsReadInTheAppWithTheKeyboardAndThatAppIsNamed() {
        var readIn: [pid_t] = []
        let (ex, poster) = executor(focus: { _ in .element(Self.field()) }, read: { readIn.append($0) })
        let out = ex.execute(.type(text: "Chrome"), mapping: Self.m)
        #expect(out.ok && typed(poster), "\(out.error ?? "")")
        #expect(!readIn.isEmpty && readIn.allSatisfy { $0 == Self.spotlight }, "read in Spotlight, never in Finder: \(readIn)")
        #expect(out.observed["typed_bundle"] == Self.spotlightBundle)
        #expect(out.observed["typed_landed"] == "true")
        #expect(out.observed["focus_verified"] == "true" && out.observed["focus_role"] == "AXTextField"
            && out.observed["focus_subrole"] == "AXSearchField" && out.observed["focus_name"] == "Spotlight Search")
    }

    @Test func theAppInFrontIsNamedWhateverItsPath() {
        // Notes in front has the keyboard, installed under /Applications: the
        // app in front needs no path rule (keys_bundle names it anyway).
        let (ex, _) = executor(keyboard: Self.finder, focus: { _ in .element(Self.field(pid: Self.finder, subrole: "", name: "Name")) })
        ex.bundleOfPID = { _ in "com.apple.Notes" }
        ex.bundleURLOfPID = { _ in URL(fileURLWithPath: "/Applications/Notes.app") }
        let out = ex.execute(.type(text: "Chrome"), mapping: Self.m)
        #expect(out.ok && out.observed["typed_bundle"] == "com.apple.Notes" && out.observed["typed_landed"] == "true")
    }

    @Test func aPanelOutsideSystemIsNotNamed() {
        // Another launcher's panel has the keyboard: typed into (the brain
        // allowed the line on what it knew), its text read back, but its
        // app is not vouched for. Nor is the data volume under /System/Volumes.
        for path in ["/Applications/Alfred 5.app", "/System/Volumes/Data/Applications/Spotlight.app"] {
            let (ex, poster) = executor(focus: { _ in .element(Self.field()) })
            ex.bundleURLOfPID = { _ in URL(fileURLWithPath: path) }
            let out = ex.execute(.type(text: "Chrome"), mapping: Self.m)
            #expect(out.ok && typed(poster) && out.observed["typed_bundle"] == nil, "\(path)")
            #expect(out.observed["typed_landed"] == "true", "\(path)")
        }
    }

    @Test func theReadBackIsAVerdictNeverTheText() {
        // The field shows the text: true. Read, and it does not: the line
        // fails as before, and says false. Unreadable: no verdict at all.
        let (shown, _) = executor(focus: { _ in .element(Self.field()) })
        let ok = shown.execute(.type(text: "Chrome"), mapping: Self.m)
        #expect(ok.ok && ok.observed["typed_landed"] == "true")
        #expect(!ok.observed.values.contains { $0.contains("Chrome") }, "\(ok.observed)")

        let (unseen, _) = executor(focus: { _ in .element(Self.field(after: "")) })
        unseen.typeLandWait = 0.06
        let failed = unseen.execute(.type(text: "Chrome"), mapping: Self.m)
        #expect(!failed.ok && failed.error?.hasPrefix(Executor.typedTextNotSeen) == true)
        #expect(failed.observed["typed_landed"] == "false" && failed.observed["typed_bundle"] == Self.spotlightBundle)

        let (unread, _) = executor(focus: { _ in .element(Self.field(before: nil, after: nil)) })
        let blind = unread.execute(.type(text: "Chrome"), mapping: Self.m)
        #expect(blind.ok && blind.observed["typed_landed"] == nil && blind.observed["typed_bundle"] == Self.spotlightBundle)
    }

    @Test func theFrontAppIsReadWhenAccessibilityNamesNoApp() {
        var readIn: [pid_t] = []
        let (ex, _) = executor(keyboard: nil, focus: { _ in .element(Self.field(pid: Self.finder, subrole: "", name: "Name")) },
                               read: { readIn.append($0) })
        let out = ex.execute(.type(text: "Chrome"), mapping: Self.m)
        #expect(out.ok && readIn == [Self.finder] && out.observed["typed_bundle"] == "com.apple.finder", "\(readIn)")
    }

    @Test func freefallItselfIsNeverTheAppWithTheKeyboard() {
        // Accessibility names Freefall's own process (its command box): the
        // app in front is read, as before.
        var readIn: [pid_t] = []
        let (ex, _) = executor(keyboard: ProcessInfo.processInfo.processIdentifier,
                               focus: { _ in .element(Self.field(pid: Self.finder, subrole: "", name: "Name")) }, read: { readIn.append($0) })
        _ = ex.execute(.type(text: "Chrome"), mapping: Self.m)
        #expect(readIn == [Self.finder], "\(readIn)")
    }

    @Test func theNamedAppIsTheInputsOwnProcessUnderTheSystemRule() {
        let own: pid_t = 100
        func named(_ pid: pid_t?, front: pid_t? = 42, bundle: String? = Self.spotlightBundle, url: URL? = Self.spotlightURL) -> String? {
            Executor.deliveredBundle(pid: pid, front: front, own: own, bundle: bundle, url: url)
        }
        #expect(named(300) == Self.spotlightBundle, "Spotlight's panel over the app in front")
        #expect(named(42, bundle: "com.apple.Notes", url: URL(fileURLWithPath: "/Applications/Notes.app")) == "com.apple.Notes", "the app in front")
        #expect(named(300, url: URL(fileURLWithPath: "/Applications/Alfred 5.app")) == nil, "a panel outside /System")
        #expect(named(300, url: URL(fileURLWithPath: "/System/Volumes/Data/Applications/Spotlight.app")) == nil, "the data volume")
        #expect(named(300, url: URL(fileURLWithPath: "/System/Library/CoreServices/../CoreServices/Spotlight.app")) == Self.spotlightBundle)
        #expect(named(300, url: URL(fileURLWithPath: "/Applications/../System/Library/CoreServices/Spotlight.app")) == Self.spotlightBundle)
        #expect(named(300, url: URL(fileURLWithPath: "/System/../Applications/Spotlight.app")) == nil, "a path that leaves /System")
        #expect(named(300, url: nil) == nil, "an unreadable path")
        #expect(named(nil) == nil && named(0) == nil && named(own) == nil, "no process, or Freefall itself")
        #expect(named(300, bundle: "") == nil && named(300, bundle: String(repeating: "x", count: 256)) == nil)
        #expect(named(300, bundle: nil) == nil)
        #expect(named(300, front: nil) == Self.spotlightBundle, "no app in front known: the rule still vouches")
    }

    @Test func aBackgroundTypeNamesTheTargetAndItsReadBack() {
        final class TypingPoster: EventPoster {
            var value = "Draft: "
            func post(_ e: OSEvent, to target: PostTarget) throws { if e.kind == .unicode, let t = e.text { value += t } }
        }
        let poster = TypingPoster()
        let ex = Executor(mode: .background, poster: poster)
        ex.axTypeSettleTimeout = 0.03
        ex.axTypeSleep = { _ in }
        ex.bundleOfPID = { $0 == 42 ? "com.apple.Notes" : nil }
        let field = Executor.AXTextField(readValue: { poster.value }, isSettable: { _ in false }, set: { _, _ in false })
        let out = ex.backgroundTypeFallback("Hi", planned: [OSEvent(.unicode, text: "Hi")], pid: 42, field: field)
        #expect(out.ok && out.observed["typed_bundle"] == "com.apple.Notes" && out.observed["typed_landed"] == "true", "\(out.observed)")
        // Read, and without the text: false. No field to read: no verdict.
        let stuck = Executor.AXTextField(readValue: { "Draft: " }, isSettable: { _ in false }, set: { _, _ in false })
        let lost = ex.backgroundTypeFallback("Hi", planned: [], pid: 42, field: stuck)
        #expect(!lost.ok && lost.observed["typed_landed"] == "false" && lost.observed["typed_bundle"] == "com.apple.Notes")
        let blind = ex.backgroundTypeFallback("Hi", planned: [], pid: 42, field: nil)
        #expect(blind.ok && blind.observed["typed_landed"] == nil && blind.observed["typed_bundle"] == "com.apple.Notes")
    }

    @Test func anAXInsertNamesTheFieldsAppAndItsReadBack() {
        let ex = Executor(mode: .background, poster: RecordingPoster())
        ex.axTypeSettleTimeout = 0.03
        ex.axTypeSleep = { _ in }
        ex.bundleOfPID = { $0 == 42 ? "com.apple.Notes" : nil }
        var value = "hello"
        var field = Executor.AXTextField(readValue: { value }, isSettable: { $0 == kAXValueAttribute }, set: { _, v in value = v; return true })
        field.pid = 42
        let out = ex.axType("hello", field: field, planned: [])
        #expect(out?.ok == true && out?.observed["typed_bundle"] == "com.apple.Notes" && out?.observed["typed_landed"] == "true")
        // A field whose process is unknown names no app; the verdict stands.
        var orphan = Executor.AXTextField(readValue: { value }, isSettable: { $0 == kAXValueAttribute }, set: { _, v in value = v; return true })
        orphan.pid = nil
        let unnamed = ex.axType("hello", field: orphan, planned: [])
        #expect(unnamed?.ok == true && unnamed?.observed["typed_bundle"] == nil && unnamed?.observed["typed_landed"] == "true")
    }
}
