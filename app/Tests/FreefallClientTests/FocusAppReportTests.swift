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
/// which no other app can be. Offline: no AX, no capture.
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
        #expect(Self.panel(focused: 300, url: URL(fileURLWithPath: "/Users/me/System/Spotlight.app")) == nil)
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
        state.focus_app_bundle = Self.spotlight
        obj = try JSONSerialization.jsonObject(with: JSONEncoder().encode(state)) as? [String: Any]
        #expect(obj?["focus_app_bundle"] as? String == Self.spotlight)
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
        // Spotlight closed: the keyboard is the app in front's again, and the
        // report says so by leaving the field out.
        s.readFocusApp = { _ in nil }
        let again = try await report(s, sent)
        #expect(again["focus_app_bundle"] == nil && again["frontmost_app"] == .string("Finder Fixture 9b2c"))
        #expect(sent.states.count == 2)
    }

    @MainActor @Test func privateModeNeverNamesThePanel() async throws {
        // Keys go to the shared app's process there, never to a panel, and
        // another app's identity is not sent.
        let (s, sent, _) = session(private: true)
        s.readFocusApp = { _ in Self.spotlight }
        s.lastFocusApp = Self.spotlight
        let report = try await report(s, sent)
        #expect(report["focus_app_bundle"] == nil)
        #expect(s.lastFocusApp == nil, "no process shared: nothing read")
    }
}
