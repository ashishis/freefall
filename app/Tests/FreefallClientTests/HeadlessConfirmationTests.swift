import Foundation
import Testing
@testable import FreefallClient
import FreefallCore

@Suite struct HeadlessConfirmationTests {
    @Test func approvalRequiresThreeOptInsAndEligibleRequest() throws {
        let url = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: url) }
        let env = ["FREEFALL_HEADLESS_AUTO_CONFIRM": "1"]
        var request = ConfirmRequest(confirmID: "1", cmdID: nil, summary: "press delete", countdown: 60)
        request.auto_confirm_allowed = true

        func policy(_ flag: String?, _ environment: [String: String]) -> HeadlessConfirmation {
            HeadlessConfirmation(flag: flag, environment: environment, configURL: url)
        }
        #expect(!policy("yes", [:]).approves(request))
        #expect(!policy("yes", env).approves(request))
        for invalid in ["false", "1", "\"true\""] {
            try Data("headless_auto_confirm=\(invalid)".utf8).write(to: url)
            #expect(!policy("yes", env).approves(request))
        }
        try Data("headless_auto_confirm=true".utf8).write(to: url)
        #expect(!policy(nil, env).approves(request))
        #expect(!policy("yes", [:]).approves(request))
        let active = policy("yes", env)
        #expect(active.approves(request))

        request.summary = "press #1 (always asks: payment)"
        request.auto_confirm_allowed = false
        #expect(!active.approves(request))
        request.auto_confirm_allowed = nil
        #expect(!active.approves(request))
    }
}
