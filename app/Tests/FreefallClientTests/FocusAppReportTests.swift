import AppKit
import Foundation
import Testing
@testable import FreefallClient
@testable import FreefallCore

private final class FinderLikeApp: NSRunningApplication, @unchecked Sendable {
    override var localizedName: String? { "Finder Fixture 9b2c" }
    override var processIdentifier: pid_t { 4949 }
    override var bundleIdentifier: String? { "ai.freefall.finder-fixture-9b2c" }
    override var bundleURL: URL? { nil }
}

/// Spotlight's panel takes the keyboard without activating its app: while it
/// is open NSWorkspace still names the app that was in front, and a focus
/// read in that app finds nothing (Basics Bench run 1 in the Tart VM, build
/// ebec1b9: frontmost_app Finder, no ax_focus, and the brain's Return asked
/// as "the focused element is unknown"). The client now also names the app
/// Accessibility says has the keyboard, system-wide, when it is another than
/// the one in front (`focus_app_bundle`), and only a bundle under /System,
/// which no other app can be. The client keeps the bundle it last read and
/// every report carries it until a read replaces it, so beside it the report
/// names the last command the client had finished when that read began
/// (`focus_app_after`): the brain takes the bundle only from a read after its
/// own lines ran, never one carried over from before them (verify 3c found
/// the cached bundle republished after a Cmd+Space that closed Spotlight).
/// Offline: no AX, no capture.
@Suite struct FocusAppReportTests {
    static let spotlight = "com.apple.Spotlight"
    static let spotlightURL = URL(fileURLWithPath: "/System/Library/CoreServices/Spotlight.app")

    final class Sent: @unchecked Sendable {
        private let lock = NSLock()
        private var envs: [Envelope] = []
        func add(_ e: Envelope) { lock.lock(); envs.append(e); lock.unlock() }
        var states: [[String: JSONValue]] {
            lock.lock()
            defer { lock.unlock() }
            return envs.filter { $0.type == EventType.clientState }.compactMap { env in
                if case .object(let o) = env.data { return o }
                return nil
            }
        }
    }

    static func panel(focused: pid_t?, front: pid_t? = 200, bundle: String? = spotlight, url: URL? = spotlightURL) -> String? {
        ClientSession.panelBundle(focused: focused, front: front, own: 100, bundle: bundle, url: url)
    }

    @Test func theAppWithTheKeyboardIsNamedOnlyWhenItIsAnotherThanTheOneInFront() {
        #expect(Self.panel(focused: 300) == Self.spotlight, "Spotlight's panel over the app in front")
        let finder = URL(fileURLWithPath: "/System/Library/CoreServices/Finder.app")
        #expect(Self.panel(focused: 200, bundle: "com.apple.finder", url: finder) == nil, "the app in front has the keys")
        #expect(Self.panel(focused: 100, bundle: "ai.freefall.app", url: URL(fileURLWithPath: "/Applications/Freefall.app")) == nil,
                "never Freefall itself")
        #expect(Self.panel(focused: nil) == nil && Self.panel(focused: 0) == nil, "Accessibility could not tell")
        #expect(Self.panel(focused: 300, front: nil) == Self.spotlight, "no app in front known: the keyboard's owner still is")
    }

    @Test func onlyABundleUnderSystemIsNamed() {
        // An app that calls itself Spotlight cannot live under /System (SIP):
        // the bundle id alone is no proof, and neither is a path that only
        // starts there (the data volume is mounted at /System/Volumes).
        #expect(Self.panel(focused: 300, url: URL(fileURLWithPath: "/Applications/Spotlight.app")) == nil)
        #expect(Self.panel(focused: 300, url: URL(fileURLWithPath: "/Volumes/Fixture/System/Spotlight.app")) == nil)
        #expect(Self.panel(focused: 300, url: URL(fileURLWithPath: "/System/Volumes/Data/Applications/Spotlight.app")) == nil)
        #expect(Self.panel(focused: 300, url: URL(fileURLWithPath: "/System/../Applications/Spotlight.app")) == nil,
                "the standardized path decides")
        #expect(Self.panel(focused: 300, url: nil) == nil)
        #expect(Self.panel(focused: 300, bundle: "") == nil)
        #expect(Self.panel(focused: 300, bundle: String(repeating: "a", count: 256)) == nil)
        #expect(ClientSession.systemBundlePath("/System/Applications/Utilities/Terminal.app"))
        #expect(!ClientSession.systemBundlePath("/System/Volumes/Data/Applications/Foo.app"))
        #expect(!ClientSession.systemBundlePath("/Applications/Foo.app"))
    }

    @Test func clientStateEncodesTheFieldOnlyWhenSet() throws {
        var state = ClientState(held: [], frontmostApp: "Finder", pointerX: 0, pointerY: 0)
        state.frontmost_bundle = "com.apple.finder"
        state.keys_bundle = "com.apple.finder"
        var obj = try JSONSerialization.jsonObject(with: JSONEncoder().encode(state)) as? [String: Any]
        #expect(obj?["focus_app_bundle"] == nil)
        #expect(obj?["focus_app_after"] == nil)
        state.focus_app_bundle = Self.spotlight
        state.focus_app_after = "c_000000000001"
        obj = try JSONSerialization.jsonObject(with: JSONEncoder().encode(state)) as? [String: Any]
        #expect(obj?["focus_app_bundle"] as? String == Self.spotlight)
        #expect(obj?["focus_app_after"] as? String == "c_000000000001")
        #expect(obj?["frontmost_app"] as? String == "Finder" && obj?["keys_bundle"] as? String == "com.apple.finder")
    }

    @MainActor
    func session(private isPrivate: Bool = false) -> (ClientSession, Sent, NSRunningApplication) {
        var cfg = SessionConfig()
        cfg.captureEnabled = false
        cfg.inputTap = false
        cfg.mode = .drive
        if isPrivate {
            cfg.captureMode = .app
            cfg.targetApp = "Finder Fixture 9b2c"
        }
        let s = ClientSession(config: cfg)
        let finder: NSRunningApplication = FinderLikeApp()
        s.frontmostApp = { finder }
        s.appForAX = { _, _ in finder }
        s.readFocusNow = { _ in nil }  // nothing has focus in Finder while Spotlight's panel has the keys
        s.readFocusContainer = { _ in nil }
        s.focusReadTrusted = { true }
        s.lastRanCmd = "c_000000000001"  // the cmd+space
        // The periodic read stays off (see ActivationReportTests).
        s.readingFocus = true
        let sent = Sent()
        s.connection.sentTap = { sent.add($0) }
        return (s, sent, finder)
    }

    /// A forced report with focus read now (the activation path), and the
    /// last client.state it sent.
    @MainActor
    func report(_ s: ClientSession, _ sent: Sent) async throws -> [String: JSONValue] {
        var done = false
        s.reportFocusNow { done = true }
        for _ in 0..<200 where !done { try await Task.sleep(nanoseconds: 10_000_000) }
        #expect(done)
        return try #require(sent.states.last)
    }

    @MainActor @Test func spotlightWithTheKeyboardIsReportedBesideTheAppInFront() async throws {
        let (s, sent, finder) = session()
        s.readFocusApp = { front in front == finder.processIdentifier ? Self.spotlight : nil }
        let first = try await report(s, sent)
        #expect(first["frontmost_app"] == .string("Finder Fixture 9b2c"), "NSWorkspace still names the app that was in front")
        #expect(first["ax_focus"] == nil, "nothing focused in that app")
        #expect(first["focus_app_bundle"] == .string(Self.spotlight))
        #expect(first["focus_app_after"] == .string("c_000000000001"), "read after the cmd+space finished")
        // Spotlight closed: the keyboard is the app in front's again, and the
        // report says so by leaving the field out, and its marker with it.
        s.readFocusApp = { _ in nil }
        let again = try await report(s, sent)
        #expect(again["focus_app_bundle"] == nil && again["focus_app_after"] == nil)
        #expect(again["frontmost_app"] == .string("Finder Fixture 9b2c"))
        #expect(sent.states.count == 2)
    }

    @MainActor @Test func eachReadIsMarkedWithTheLastCommandFinishedWhenItBegan() async throws {
        let (s, sent, _) = session()
        s.readFocusApp = { _ in Self.spotlight }
        let first = try await report(s, sent)
        #expect(first["focus_app_after"] == .string("c_000000000001"))
        // The query typed (the next command finished), Spotlight still has
        // the keys: the same bundle, read again, now marked with the query.
        // The marker alone is a change worth a report: the brain waits for a
        // read after the query before it takes Spotlight as open.
        s.lastRanCmd = "c_000000000002"
        let second = try await report(s, sent)
        #expect(second["focus_app_bundle"] == .string(Self.spotlight))
        #expect(second["focus_app_after"] == .string("c_000000000002"))
        #expect(sent.states.count == 2)
    }

    @MainActor @Test func aForcedReportWithoutAReadKeepsTheOldMarker() async throws {
        // Accessibility lost after the first read: the activation path then
        // publishes without reading, and the cached bundle goes out with the
        // marker of the read that produced it, not the command just run. The
        // brain sees the read predates its shortcut and takes nothing from it.
        let (s, sent, _) = session()
        s.readFocusApp = { _ in Self.spotlight }
        _ = try await report(s, sent)
        s.focusReadTrusted = { false }
        s.readFocusApp = { _ in Issue.record("no read without Accessibility"); return nil }
        s.lastRanCmd = "c_000000000002"
        s.lastState = nil  // so the unchanged report goes out for the test to read
        let stale = try await report(s, sent)
        #expect(stale["focus_app_bundle"] == .string(Self.spotlight))
        #expect(stale["focus_app_after"] == .string("c_000000000001"), "the read's command, not the last one run")
    }

    /// `reportStateNow` (before an ask) and the last client.state it sent.
    @MainActor
    func stateNow(_ s: ClientSession, _ sent: Sent) async throws -> [String: JSONValue] {
        var done = false
        s.reportStateNow { done = true }
        for _ in 0..<200 where !done { try await Task.sleep(nanoseconds: 10_000_000) }
        #expect(done)
        return try #require(sent.states.last)
    }

    @MainActor @Test func theReportBeforeAnAskMarksItsReadOrKeepsTheOldMarker() async throws {
        let (s, sent, _) = session()
        s.readFocusApp = { _ in Self.spotlight }
        let read = try await stateNow(s, sent)
        #expect(read["focus_app_bundle"] == .string(Self.spotlight) && read["focus_app_after"] == .string("c_000000000001"))
        // Without Accessibility the report reads nothing and says so: the
        // cached bundle keeps the marker of the read that produced it.
        s.focusReadTrusted = { false }
        s.readFocusApp = { _ in Issue.record("no read without Accessibility"); return nil }
        s.lastRanCmd = "c_000000000002"
        let stale = try await stateNow(s, sent)
        #expect(stale["focus_app_bundle"] == .string(Self.spotlight) && stale["focus_app_after"] == .string("c_000000000001"))
    }

    /// A tick of the periodic report (`publishState`), waited for until its
    /// read finished, and with it any read the report it forced started (a
    /// forced report reads again when nothing is reading): a tick issued
    /// while a read is in flight reads nothing.
    @MainActor
    func tick(_ s: ClientSession) async throws {
        s.publishState()
        for _ in 0..<500 where s.readingFocus { try await Task.sleep(nanoseconds: 10_000_000) }
        #expect(!s.readingFocus)
    }

    @MainActor @Test func thePeriodicReadMarksTheBundleAndPublishesWhenEitherMoved() async throws {
        let (s, sent, _) = session()
        s.readingFocus = false  // the periodic read runs in this test, through the replaceable reads
        s.readMenuSnapshot = { _ in nil }
        s.readFocusApp = { _ in Self.spotlight }
        // The tick reports the state as last read (no panel yet) and starts a
        // read; the read finds Spotlight and the report goes out at once.
        try await tick(s)
        let opened = try #require(sent.states.last)
        #expect(sent.states.count == 2)
        #expect(opened["focus_app_bundle"] == .string(Self.spotlight) && opened["focus_app_after"] == .string("c_000000000001"))
        // The query typed, Spotlight still with the keys: the tick's own
        // report has nothing new, its read re-marks the bundle, and that
        // alone goes out now, not a tick later.
        s.lastRanCmd = "c_000000000002"
        try await tick(s)
        let remarked = try #require(sent.states.last)
        #expect(sent.states.count == 3)
        #expect(remarked["focus_app_bundle"] == .string(Self.spotlight) && remarked["focus_app_after"] == .string("c_000000000002"))
        // Spotlight closed: the read finds no panel, and the report leaves
        // both fields out.
        s.readFocusApp = { _ in nil }
        try await tick(s)
        let closed = try #require(sent.states.last)
        #expect(sent.states.count == 4)
        #expect(closed["focus_app_bundle"] == nil && closed["focus_app_after"] == nil)
    }

    @MainActor @Test func privateModeNeverNamesThePanel() async throws {
        // Keys go to the shared app's process there, never to a panel, and
        // another app's identity is not sent.
        let (s, sent, _) = session(private: true)
        s.readFocusApp = { _ in Self.spotlight }
        s.lastFocusApp = Self.spotlight
        s.lastFocusAppAfter = "c_000000000001"
        let report = try await report(s, sent)
        #expect(report["focus_app_bundle"] == nil && report["focus_app_after"] == nil)
        #expect(s.lastFocusApp == nil && s.lastFocusAppAfter == nil, "no process shared: nothing read")
    }
}
