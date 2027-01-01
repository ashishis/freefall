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

    @Test func theFrontAppIsReadWhenAccessibilityNamesNoAppButIsNoEvidence() {
        // Verify 3j: the system-wide focused-application read answered nothing
        // while Spotlight held the keyboard over Safari, and the app in front
        // still named its stale field as focused. Drive still reads the app in
        // front for its own check and types (never into an unverified input),
        // but that focus is where the keyboard was, not where it is: the
        // result names no app, no field and no verdict.
        var readIn: [pid_t] = []
        let (ex, poster) = executor(keyboard: nil, focus: { _ in .element(Self.field(pid: Self.finder, subrole: "", name: "Name")) },
                                    read: { readIn.append($0) })
        let out = ex.execute(.type(text: "Chrome"), mapping: Self.m)
        #expect(out.ok && typed(poster) && readIn == [Self.finder], "\(out.error ?? "") \(readIn)")
        #expect(out.observed["focus_verified"] == nil && out.observed["typed_bundle"] == nil && out.observed["typed_landed"] == nil,
                "\(out.observed)")
        #expect(out.observed["focus_role"] == nil && out.observed["focus_name"] == nil && out.observed["focus_editable"] == nil)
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

    // MARK: The read-back verdict means a new occurrence landed (verify 3e)

    /// Verify 3e's reproduction. The field already held the query, and its
    /// value changed only by unrelated text: the read-back establishes
    /// nothing about the typed text, so the verdict is not true. The line
    /// passes as it did (the field shows the text); the Return after it
    /// forces, as after any read-back that is not true.
    @Test func textAlreadyInTheFieldThatChangedOnlyElsewhereIsNotLanded() {
        let (ex, poster) = executor(focus: { _ in .element(Self.field(before: "Chrome", after: "ChromeX")) })
        ex.typeLandWait = 0.06
        let out = ex.execute(.type(text: "Chrome"), mapping: Self.m)
        #expect(typed(poster) && out.ok, "\(out.error ?? "")")
        #expect(out.observed["typed_landed"] == "false" && out.observed["typed_bundle"] == Self.spotlightBundle, "\(out.observed)")
    }

    /// The query typed where the field already showed it: true once the
    /// value holds one more occurrence than it did before the keys.
    @Test func oneMoreOccurrenceThanBeforeTheKeysIsLanded() {
        let (ex, _) = executor(focus: { _ in .element(Self.field(before: "Chrome", after: "ChromeChrome")) })
        let out = ex.execute(.type(text: "Chrome"), mapping: Self.m)
        #expect(out.ok && out.observed["typed_landed"] == "true", "\(out.error ?? "") \(out.observed)")
        // Keys arrive one by one: a read midway shows the text once, as
        // before the keys; the landing is in a later read within the window.
        var reads = 0
        var slow = Self.field()
        slow.readValue = { reads += 1; return ["Chrome", "ChromeC", "ChromeChr", "ChromeChrome"][min(reads - 1, 3)] }
        let (late, _) = executor(focus: { _ in .element(slow) })
        #expect(late.execute(.type(text: "Chrome"), mapping: Self.m).observed["typed_landed"] == "true")
    }

    /// An unchanged field: read back, and no new occurrence. The verdict is
    /// false and the line fails as before (typed_text_not_seen).
    @Test func anUnchangedFieldIsNotLanded() {
        let (ex, _) = executor(focus: { _ in .element(Self.field(before: "Chrome", after: "Chrome")) })
        ex.typeLandWait = 0.06
        let out = ex.execute(.type(text: "Chrome"), mapping: Self.m)
        #expect(!out.ok && out.error?.hasPrefix(Executor.typedTextNotSeen) == true)
        #expect(out.observed["typed_landed"] == "false" && out.observed["typed_bundle"] == Self.spotlightBundle, "\(out.observed)")
    }

    /// Typing over a selection that held the text: Cmd+L selected the whole
    /// address and the URL typed is inside it; or Cmd+A, then the field's
    /// own text again. The line passes as before (the field shows the
    /// text), but the read-back shows no new occurrence: the verdict is
    /// false, never true, whatever the selection held.
    @Test func aReplacedSelectionPassesTheLineWithoutTheVerdict() {
        let bar = Self.field(pid: Self.finder, before: "https://www.youtube.com/", after: "youtube.com", subrole: "",
                             name: "Address and search bar")
        let (ex, _) = executor(keyboard: Self.finder, focus: { _ in .element(bar) })
        ex.typeLandWait = 0.06
        let out = ex.execute(.type(text: "youtube.com"), mapping: Self.m)
        #expect(out.ok && out.observed["typed_landed"] == "false", "\(out.error ?? "") \(out.observed)")

        var retyped = Self.field(before: "Chrome", after: "Chrome")
        retyped.readSelectedText = { "Chrome" }
        let (again, _) = executor(focus: { _ in .element(retyped) })
        again.typeLandWait = 0.06
        let same = again.execute(.type(text: "Chrome"), mapping: Self.m)
        #expect(same.ok && same.observed["typed_landed"] == "false", "\(same.error ?? "") \(same.observed)")
    }

    /// The Background fallback already holds the standard (the model for the
    /// other paths): the query already in the field, changed only elsewhere,
    /// is not delivered; one more occurrence is.
    @Test func aBackgroundTypeOverTextAlreadyThereIsNotLanded() {
        final class ElsewherePoster: EventPoster {
            var value = "Chrome"
            func post(_ e: OSEvent, to target: PostTarget) throws { if e.kind == .unicode { value = "ChromeX" } }
        }
        let elsewhere = ElsewherePoster()
        let ex = Executor(mode: .background, poster: elsewhere)
        ex.axTypeSettleTimeout = 0.03
        ex.axTypeSleep = { _ in }
        ex.bundleOfPID = { $0 == 42 ? "com.apple.Notes" : nil }
        let field = Executor.AXTextField(readValue: { elsewhere.value }, isSettable: { _ in false }, set: { _, _ in false })
        let out = ex.backgroundTypeFallback("Chrome", planned: [OSEvent(.unicode, text: "Chrome")], pid: 42, field: field)
        #expect(!out.ok && out.observed["typed_landed"] == "false", "\(out.observed)")

        final class AppendingPoster: EventPoster {
            var value = "Chrome"
            func post(_ e: OSEvent, to target: PostTarget) throws { if e.kind == .unicode, let t = e.text { value += t } }
        }
        let appending = AppendingPoster()
        let landing = Executor(mode: .background, poster: appending)
        landing.axTypeSettleTimeout = 0.03
        landing.axTypeSleep = { _ in }
        let twice = Executor.AXTextField(readValue: { appending.value }, isSettable: { _ in false }, set: { _, _ in false })
        let landed = landing.backgroundTypeFallback("Chrome", planned: [OSEvent(.unicode, text: "Chrome")], pid: 42, field: twice)
        #expect(landed.ok && landed.observed["typed_landed"] == "true", "\(landed.observed)")
    }

    /// The AX insert, on its selected-text write: the same standard. A write
    /// that took but shows no new occurrence (it replaced a selection that
    /// held the text) is not landed, and is never written again as an append.
    @Test func anAXInsertOverTextAlreadyThereIsNotLanded() {
        let ex = Executor(mode: .background, poster: RecordingPoster())
        ex.axTypeSettleTimeout = 0.03
        ex.axTypeSleep = { _ in }
        ex.bundleOfPID = { $0 == 42 ? "com.apple.Notes" : nil }
        var value = "Chrome"
        var writes: [String] = []
        var field = Executor.AXTextField(readValue: { value }, isSettable: { _ in true },
                                         set: { attr, _ in writes.append(attr); value = "ChromeX"; return true })
        field.pid = 42
        let out = ex.axType("Chrome", field: field, planned: [])
        #expect(out?.ok == true && out?.observed["typed_landed"] == "false", "\(String(describing: out?.observed))")
        #expect(writes == [kAXSelectedTextAttribute], "never appended over it: \(writes)")
        #expect(out?.observed["typed_bundle"] == "com.apple.Notes")

        value = "Chrome"
        var landing = Executor.AXTextField(readValue: { value }, isSettable: { $0 == kAXSelectedTextAttribute },
                                           set: { _, t in value += t; return true })
        landing.pid = 42
        #expect(ex.axType("Chrome", field: landing, planned: [])?.observed["typed_landed"] == "true")

        // A write that claims success and changes nothing: no verdict of true
        // (the whole-value write is tried, as before; not settable here).
        let stuck = Executor.AXTextField(readValue: { "Chrome" }, isSettable: { $0 == kAXSelectedTextAttribute }, set: { _, _ in true })
        #expect(ex.axType("Chrome", field: stuck, planned: []) == nil)
    }

    // MARK: Every verdict producer under the read-back standard (verify 3f)

    /// Verify 3f's reproduction. Text with a line break is checked line by
    /// line for the line's own pass or fail (Return may send and clear the
    /// field, so a cleared field is never counted against it). That per-line
    /// count is not the verdict: "Chrome\nX" into an empty field that shows
    /// "ChromeX" (the line break lost) has every line in it, and the full
    /// typed text zero times. The line passes as today; the verdict is false.
    @Test func linesThatLandedWithoutTheLineBreakAreNotLanded() {
        let (ex, poster) = executor(focus: { _ in .element(Self.field(before: "", after: "ChromeX")) })
        ex.typeLandWait = 0.06
        let out = ex.execute(.type(text: "Chrome\nX"), mapping: Self.m)
        #expect(typed(poster) && out.ok, "\(out.error ?? "")")
        #expect(out.observed["typed_landed"] == "false" && out.observed["typed_bundle"] == Self.spotlightBundle, "\(out.observed)")
    }

    /// The genuine multiline case: the field keeps the line break and shows
    /// the full typed text once more than before the keys. True, also when
    /// the lines are there a read before the whole text is (the line break
    /// is the last key out, and a read can fall between).
    @Test func theWholeTextWithItsLineBreakIsLanded() {
        let area = Self.field(pid: Self.finder, before: "", after: "Chrome\nX", role: "AXTextArea", subrole: "", name: "")
        let (ex, _) = executor(keyboard: Self.finder, focus: { _ in .element(area) })
        let out = ex.execute(.type(text: "Chrome\nX"), mapping: Self.m)
        #expect(out.ok && out.observed["typed_landed"] == "true", "\(out.error ?? "") \(out.observed)")

        var reads = 0
        var late = Self.field(pid: Self.finder, role: "AXTextArea", subrole: "", name: "")
        late.readValue = { reads += 1; return ["draft", "drafthello", "drafthello\n"][min(reads - 1, 2)] }
        let (slow, _) = executor(keyboard: Self.finder, focus: { _ in .element(late) })
        let sent = slow.execute(.type(text: "hello\n"), mapping: Self.m)
        #expect(sent.ok && sent.observed["typed_landed"] == "true", "\(sent.error ?? "") \(sent.observed)")
    }

    /// A multiline type whose field did not change, or emptied (Return sent
    /// the message), passes the line as today (the read cannot tell), and
    /// was read back without a new occurrence of the text: the verdict is
    /// false, never absent or true. One more occurrence of the whole text
    /// than before the keys is true.
    @Test func anUnchangedOrClearedMultilineFieldIsNotLanded() {
        func area(before: String, after: String) -> FocusedInput {
            Self.field(pid: Self.finder, before: before, after: after, role: "AXTextArea", subrole: "", name: "")
        }
        let (same, _) = executor(keyboard: Self.finder, focus: { _ in .element(area(before: "Chrome\nX", after: "Chrome\nX")) })
        same.typeLandWait = 0.06
        let unchanged = same.execute(.type(text: "Chrome\nX"), mapping: Self.m)
        #expect(unchanged.ok && unchanged.observed["typed_landed"] == "false", "\(unchanged.error ?? "") \(unchanged.observed)")

        let (chat, _) = executor(keyboard: Self.finder, focus: { _ in .element(area(before: "draft", after: "")) })
        chat.typeLandWait = 0.06
        let sent = chat.execute(.type(text: " hello\n"), mapping: Self.m)
        #expect(sent.ok && sent.observed["typed_landed"] == "false", "\(sent.error ?? "") \(sent.observed)")

        let (twice, _) = executor(keyboard: Self.finder, focus: { _ in .element(area(before: "Chrome\nX", after: "Chrome\nXChrome\nX")) })
        let again = twice.execute(.type(text: "Chrome\nX"), mapping: Self.m)
        #expect(again.ok && again.observed["typed_landed"] == "true", "\(again.error ?? "") \(again.observed)")
    }

    /// The Background fallback judges the line on the text before a trailing
    /// line break (a single-line field ends editing on it, ClientTests), and
    /// the verdict on the whole text as typed: a field that ends editing
    /// shows "cats" for "cats\n" (the line passes, the verdict is false); one
    /// that keeps the line break lands it, also a read after the text before
    /// it showed.
    @Test func aBackgroundTypeWithATrailingLineBreakIsJudgedOnTheWholeText() {
        final class SubmitPoster: EventPoster {
            var value = ""
            func post(_ e: OSEvent, to target: PostTarget) throws { if e.kind == .unicode, let t = e.text { value += t.filter { !$0.isNewline } } }
        }
        let submit = SubmitPoster()
        let ex = Executor(mode: .background, poster: submit)
        ex.axTypeSettleTimeout = 0.02
        ex.axTypeSleep = { _ in }
        let single = Executor.AXTextField(readValue: { submit.value }, isSettable: { _ in false }, set: { _, _ in false })
        let submitted = ex.backgroundTypeFallback("cats\n", planned: [OSEvent(.unicode, text: "cats\n")], pid: 42, field: single)
        #expect(submitted.ok && submitted.observed["typed_landed"] == "false", "\(submitted.observed)")

        final class KeepingPoster: EventPoster {
            var value = ""
            func post(_ e: OSEvent, to target: PostTarget) throws { if e.kind == .unicode, let t = e.text { value += t } }
        }
        let keeping = KeepingPoster()
        let area = Executor(mode: .background, poster: keeping)
        area.axTypeSettleTimeout = 0.02
        area.axTypeSleep = { _ in }
        let field = Executor.AXTextField(readValue: { keeping.value }, isSettable: { _ in false }, set: { _, _ in false })
        let kept = area.backgroundTypeFallback("cats\n", planned: [OSEvent(.unicode, text: "cats\n")], pid: 42, field: field)
        #expect(kept.ok && kept.observed["typed_landed"] == "true", "\(kept.observed)")

        var reads = 0
        let late = Executor.AXTextField(readValue: { reads += 1; return ["", "cats", "cats\n"][min(reads - 1, 2)] },
                                        isSettable: { _ in false }, set: { _, _ in false })
        let later = area.backgroundTypeFallback("cats\n", planned: [OSEvent(.unicode, text: "cats\n")], pid: 42, field: late)
        #expect(later.ok && later.observed["typed_landed"] == "true", "\(later.observed)")
    }

    /// The Background fallback's failure branch (the poll on the text before
    /// its trailing line break never matched, so the line fails as today)
    /// takes its verdict from the classifier on the whole text as typed,
    /// against the after-values it read, never a bare "false". The field held
    /// "cats" and the keys replaced it with "cats\n" (Cmd+A, the same word,
    /// a Return the field keeps): no new "cats", one new "cats\n", true. A
    /// field that never changes is false through the same classifier.
    @Test func aBackgroundFailureBranchTakesItsVerdictFromTheClassifier() {
        final class ReplacingPoster: EventPoster {
            var value = "cats"
            func post(_ e: OSEvent, to target: PostTarget) throws { if e.kind == .unicode, let t = e.text { value = t } }
        }
        let replacing = ReplacingPoster()
        let ex = Executor(mode: .background, poster: replacing)
        ex.axTypeSettleTimeout = 0.02
        ex.axTypeSleep = { _ in }
        let replaced = Executor.AXTextField(readValue: { replacing.value }, isSettable: { _ in false }, set: { _, _ in false })
        let whole = ex.backgroundTypeFallback("cats\n", planned: [OSEvent(.unicode, text: "cats\n")], pid: 42, field: replaced)
        #expect(!whole.ok && whole.error == "type_not_delivered", "\(whole.error ?? "") \(whole.observed)")
        #expect(whole.observed["typed_landed"] == "true", "\(whole.observed)")

        let still = Executor.AXTextField(readValue: { "draft" }, isSettable: { _ in false }, set: { _, _ in false })
        let unchanged = ex.backgroundTypeFallback("cats\n", planned: [OSEvent(.unicode, text: "cats\n")], pid: 42, field: still)
        #expect(!unchanged.ok && unchanged.observed["typed_landed"] == "false", "\(unchanged.error ?? "") \(unchanged.observed)")
    }

    /// A Background type whose field returned no value on any read after the
    /// keys was never read back: the line fails as today, the app is still
    /// named, and there is no verdict, not "false" (false means a read-back
    /// happened and showed no new occurrence). The same when the field read
    /// before the keys but not after them.
    @Test func aBackgroundTypeNeverReadBackCarriesNoVerdict() {
        let ex = Executor(mode: .background, poster: RecordingPoster())
        ex.axTypeSettleTimeout = 0.02
        ex.axTypeSleep = { _ in }
        ex.bundleOfPID = { $0 == 42 ? "com.apple.Notes" : nil }
        let unreadable = Executor.AXTextField(readValue: { nil }, isSettable: { _ in false }, set: { _, _ in false })
        let blind = ex.backgroundTypeFallback("Chrome", planned: [OSEvent(.unicode, text: "Chrome")], pid: 42, field: unreadable)
        #expect(!blind.ok && blind.error == "type_not_delivered", "\(blind.error ?? "") \(blind.observed)")
        #expect(blind.observed["typed_landed"] == nil && blind.observed["typed_bundle"] == "com.apple.Notes", "\(blind.observed)")

        var reads = 0
        let lost = Executor.AXTextField(readValue: { reads += 1; return reads == 1 ? "" : nil },
                                        isSettable: { _ in false }, set: { _, _ in false })
        let afterLost = ex.backgroundTypeFallback("cats\n", planned: [OSEvent(.unicode, text: "cats\n")], pid: 42, field: lost)
        #expect(!afterLost.ok && afterLost.observed["typed_landed"] == nil, "\(afterLost.error ?? "") \(afterLost.observed)")
    }

    @Test func theInputsIdentifierAndChromeMarkerTravelWithTheAccount() {
        // Safari's address bar as captured live (round 9): the app in front,
        // its identifier, the chrome walk true; the bar held "about:blank"
        // selected and showed the address after the keys.
        var bar = Self.field(pid: Self.finder, before: "about:blank", after: "https://example.com", subrole: "",
                             name: "smart search field")
        bar.identifier = "WEB_BROWSER_ADDRESS_AND_SEARCH_FIELD"
        bar.chrome = true
        let (ex, _) = executor(keyboard: Self.finder, focus: { _ in .element(bar) })
        ex.bundleOfPID = { _ in "com.apple.Safari" }
        let out = ex.execute(.type(text: "https://example.com"), mapping: Self.m)
        #expect(out.ok && out.observed["typed_landed"] == "true" && out.observed["typed_bundle"] == "com.apple.Safari", "\(out.observed)")
        #expect(out.observed["focus_id"] == "WEB_BROWSER_ADDRESS_AND_SEARCH_FIELD" && out.observed["focus_chrome"] == "true")
        #expect(out.observed["focus_subrole"] == nil && out.observed["focus_name"] == "smart search field")
        // A page's field under the web area: the marker says so.
        var page = Self.field(pid: Self.finder, subrole: "", name: "")
        page.chrome = false
        let (ex2, _) = executor(keyboard: Self.finder, focus: { _ in .element(page) })
        let out2 = ex2.execute(.type(text: "Chrome"), mapping: Self.m)
        #expect(out2.observed["focus_chrome"] == "false" && out2.observed["focus_id"] == nil && out2.observed["focus_name"] == nil)
        // A walk that ended before the window: no marker either way.
        let (ex3, _) = executor(keyboard: Self.finder, focus: { _ in .element(Self.field(pid: Self.finder)) })
        #expect(ex3.execute(.type(text: "Chrome"), mapping: Self.m).observed["focus_chrome"] == nil)
    }
}
