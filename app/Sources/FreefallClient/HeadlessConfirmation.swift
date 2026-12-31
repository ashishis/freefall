import Foundation
import FreefallCore

public struct HeadlessConfirmation: Sendable {
    public let enabled: Bool

    public init(flag: String?, environment: [String: String] = ProcessInfo.processInfo.environment,
                configURL: URL = FileManager.default.homeDirectoryForCurrentUser
                    .appendingPathComponent(".config/freefall/config.toml")) {
        enabled = flag == "yes" && environment["FREEFALL_HEADLESS_AUTO_CONFIRM"] == "1"
            && Self.userOptedIn(configURL)
    }

    // Read just the user file with the brain's TOML parser. Merged settings
    // would let the environment satisfy both opt-ins. Fail closed on errors.
    private static func userOptedIn(_ url: URL) -> Bool {
        let arguments = ["-I", "-S", "-c", """
            import pathlib, sys, tomllib
            p = pathlib.Path(sys.argv[1])
            if not p.is_file() or p.stat().st_size > 1048576:
                sys.exit(1)
            data = tomllib.loads(p.read_bytes().decode("utf-8-sig"))
            if data.get("headless_auto_confirm") is True:
                print("enabled")
            """, url.path]
        // The brain's own Python (3.11+, so tomllib is there): bundled in the
        // app, the recorded venv, or `uv run`. macOS's /usr/bin/python3 is 3.9
        // without tomllib, so `python3` on PATH is only the last resort.
        let brain = try? BrainLaunch.pythonCommand(
            arguments, install: BrainProcess.readInstall(), bundlePath: Bundle.main.bundlePath,
            uvCandidates: BrainProcess.uvCandidates, exists: { FileManager.default.fileExists(atPath: $0) })
        let reader = Process()
        reader.executableURL = URL(fileURLWithPath: brain?.executable ?? "/usr/bin/env")
        reader.arguments = brain?.arguments ?? (["python3"] + arguments)
        let output = Pipe()
        reader.standardOutput = output
        reader.standardError = FileHandle.nullDevice
        do { try reader.run() } catch { return false }
        let result = output.fileHandleForReading.readDataToEndOfFile()
        reader.waitUntilExit()
        return reader.terminationReason == .exit && reader.terminationStatus == 0
            && result == Data("enabled\n".utf8)
    }

    func approves(_ request: ConfirmRequest) -> Bool {
        enabled && request.auto_confirm_allowed == true
    }
}
