import AppKit
import Foundation
import NotesPrivate

/// notekit's native helper. Separate from notekit-bridge on purpose: the paste
/// bridge uses public API only, and a macOS update that breaks NotesShared must
/// not take it down too.
///
/// Commands take a JSON request on stdin and print one JSON object:
///
///   preflight                  frameworks and manifest, no store opened
///   notes-state                whether Notes.app is running
///   quit-notes                 ask Notes.app to quit and wait until it has
///   launch-notes               start Notes.app hidden, so it uploads
///   describe {note, replica, store_dir?}
///   finish {note, replica, expect_sha256, tags: [{name, target}],
///           links: [{note, target}], sizes: [{attachment, size}], store_dir?}
///
///   revive-tags {note, replica, tags: [name], store_dir?}
///   apply {note, replica, expect_sha256, result_sha256, ops: [...], store_dir?}
///           text edits in one save: replace {at, length, old, runs} and
///           link {at, length, url}, never over an attachment (protocol 4)
///
/// Every command that opens the store does so beside a running Notes.app, if
/// there is one, and Notes uploads the write on its own.
/// quit-notes is kept for the live tests' setup; notekit's CLI never quits
/// Notes.app.
///
/// Protocol 2 replaced protocol 1's insert-tags with finish, which writes tags
/// and View As sizes in one save. Protocol 3 writes with Notes.app open, where
/// 2 refused. Protocol 4 adds apply, for native text edits. Protocol 5 adds
/// checklist items to apply (the todo operation and the todo run styles), and
/// create, a new note through Notes' own factory.
///
/// Nothing here calls a private selector. That is NotesPrivate's job.

let protocolVersion = 5

func emit(_ payload: [String: Any]) -> Never {
    var out = payload
    out["protocol"] = protocolVersion
    let data = try! JSONSerialization.data(withJSONObject: out, options: [.sortedKeys])
    FileHandle.standardOutput.write(data)
    FileHandle.standardOutput.write("\n".data(using: .utf8)!)
    exit(out["ok"] as? Bool == true ? 0 : 1)
}

func fail(_ message: String, code: Int = 0) -> Never {
    emit(["ok": false, "error": message, "code": code])
}

func fail(_ error: Error) -> Never {
    let ns = error as NSError
    fail(ns.localizedDescription, code: ns.domain == NKErrorDomain ? ns.code : 0)
}

func request() -> [String: Any] {
    let data = FileHandle.standardInput.readDataToEndOfFile()
    guard !data.isEmpty,
          let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
    else { fail("expected a JSON request on stdin") }
    if let version = object["version"] as? Int, version != protocolVersion {
        fail("protocol version \(version) is not \(protocolVersion)")
    }
    return object
}

func session(_ req: [String: Any]) -> NKSession {
    guard let text = req["replica"] as? String, let replica = UUID(uuidString: text) else {
        fail("replica must be a UUID")
    }
    let directory = (req["store_dir"] as? String).map { URL(fileURLWithPath: $0, isDirectory: true) }
    do {
        return try NKSession(storeDirectory: directory, replicaID: replica)
    } catch { fail(error) }
}

enum NotesApp {
    static let bundle = "com.apple.Notes"

    static func pids() -> [pid_t] {
        NSRunningApplication.runningApplications(withBundleIdentifier: bundle)
            .map(\.processIdentifier)
            .filter { kill($0, 0) == 0 }
    }

    /// Quit and wait. A Notes.app that will not quit is a refusal, never a
    /// forced kill: it may be saving.
    static func quit(timeout: TimeInterval = 20) -> (wasRunning: Bool, quit: Bool) {
        let apps = NSRunningApplication.runningApplications(withBundleIdentifier: bundle)
        guard !apps.isEmpty else { return (false, true) }
        for app in apps { app.terminate() }
        let deadline = Date().addingTimeInterval(timeout)
        while Date() < deadline {
            // kill(pid, 0) answers fresh. NSRunningApplication's own state is
            // updated on a run loop this tool does not spin.
            if apps.allSatisfy({ kill($0.processIdentifier, 0) != 0 }) {
                usleep(500_000)
                return (true, true)
            }
            usleep(200_000)
        }
        return (true, false)
    }

    /// Start Notes.app without bringing it to the front.
    static func launchHidden() -> Bool {
        let open = Process()
        open.executableURL = URL(fileURLWithPath: "/usr/bin/open")
        open.arguments = ["-g", "-j", "-b", bundle]
        do { try open.run() } catch { return false }
        open.waitUntilExit()
        return open.terminationStatus == 0
    }
}

let command = CommandLine.arguments.count > 1 ? CommandLine.arguments[1] : ""

switch command {

case "preflight":
    do {
        var report = try NKSession.preflight() as? [String: Any] ?? [:]
        report["ok"] = true
        emit(report)
    } catch { fail(error) }

case "notes-state":
    emit(["ok": true, "running": !NotesApp.pids().isEmpty])

case "quit-notes":
    let result = NotesApp.quit()
    if !result.quit { fail("Notes.app did not quit within 20 seconds") }
    emit(["ok": true, "was_running": result.wasRunning])

case "launch-notes":
    emit(["ok": NotesApp.launchHidden()])

case "describe":
    let req = request()
    guard let note = req["note"] as? String else { fail("note is required") }
    do {
        var out = try session(req).describeNote(note) as? [String: Any] ?? [:]
        out["ok"] = true
        emit(out)
    } catch { fail(error) }

case "finish":
    let req = request()
    let tags = req["tags"] as? [[String: Any]] ?? []
    let links = req["links"] as? [[String: Any]] ?? []
    let sizes = req["sizes"] as? [[String: Any]] ?? []
    guard let note = req["note"] as? String,
          let sha = req["expect_sha256"] as? String,
          !(tags.isEmpty && links.isEmpty && sizes.isEmpty)
    else { fail("note, expect_sha256 and at least one tag, link or size are required") }
    do {
        var out = try session(req).finishNote(note, tags: tags, links: links, sizes: sizes,
                                              expectingTextSHA256: sha)
            as? [String: Any] ?? [:]
        out["ok"] = true
        emit(out)
    } catch { fail(error) }

case "revive-tags":
    let req = request()
    let names = req["tags"] as? [String] ?? []
    guard let note = req["note"] as? String, !names.isEmpty else {
        fail("note and at least one tag are required")
    }
    do {
        var out = try session(req).reviveTags(names, ofNote: note) as? [String: Any] ?? [:]
        out["ok"] = true
        emit(out)
    } catch { fail(error) }

case "apply":
    let req = request()
    let ops = req["ops"] as? [[String: Any]] ?? []
    guard let note = req["note"] as? String,
          let sha = req["expect_sha256"] as? String,
          let result = req["result_sha256"] as? String,
          !ops.isEmpty
    else { fail("note, expect_sha256, result_sha256 and at least one operation are required") }
    do {
        var out = try session(req).apply(toNote: note, operations: ops,
                                         expectingTextSHA256: sha, resultTextSHA256: result)
            as? [String: Any] ?? [:]
        out["ok"] = true
        emit(out)
    } catch { fail(error) }

case "create":
    let req = request()
    let runs = req["runs"] as? [[String: Any]] ?? []
    guard let folder = req["folder"] as? String,
          let result = req["result_sha256"] as? String,
          !runs.isEmpty
    else { fail("folder, result_sha256 and at least one run are required") }
    do {
        var out = try session(req).createNote(inFolder: folder, runs: runs, resultTextSHA256: result)
            as? [String: Any] ?? [:]
        out["ok"] = true
        emit(out)
    } catch { fail(error) }

default:
    fail("unknown command \(command.debugDescription). Use preflight, notes-state, "
         + "quit-notes, launch-notes, describe, finish, revive-tags, apply or create.")
}
