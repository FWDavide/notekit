import AppKit
import ApplicationServices
import Foundation

/// Proving which note the keystrokes will reach, before sending any.
///
/// The previous design pasted into "whichever note is frontmost" and pushed the
/// job of picking it onto the human. That is why the restore drill was declined
/// rather than run: a focus slip overwrites a real note, and nothing checks.
///
/// The Accessibility API removes the guesswork. Notes exposes the open note as
/// an `AXTextArea` whose value is the note's own text, so the target can be
/// confirmed against what the database says that note contains. If it does not
/// match, no keystroke is sent at all.
enum Target {

    static func notesApp() throws -> NSRunningApplication {
        guard let app = NSWorkspace.shared.runningApplications.first(where: {
            $0.bundleIdentifier == "com.apple.Notes"
        }) else {
            throw BridgeError("Notes is not running")
        }
        return app
    }

    private static func attribute(_ element: AXUIElement, _ name: String) -> CFTypeRef? {
        var value: CFTypeRef?
        let err = AXUIElementCopyAttributeValue(element, name as CFString, &value)
        return err == .success ? value : nil
    }

    private static func children(_ element: AXUIElement) -> [AXUIElement] {
        (attribute(element, kAXChildrenAttribute as String) as? [AXUIElement]) ?? []
    }

    private static func role(_ element: AXUIElement) -> String {
        (attribute(element, kAXRoleAttribute as String) as? String) ?? ""
    }

    /// Notes' windows, main window first.
    static func windows() throws -> [AXUIElement] {
        guard AXIsProcessTrusted() else {
            throw BridgeError(
                "no Accessibility permission. Grant it to this terminal in "
                + "System Settings > Privacy & Security > Accessibility."
            )
        }
        let app = try notesApp()
        let root = AXUIElementCreateApplication(app.processIdentifier)
        let reported = (attribute(root, kAXWindowsAttribute as String)
            as? [AXUIElement]) ?? []

        // Validate what came back rather than trusting it. Notes' accessibility
        // tree can degrade into a cycle where AXWindows returns the application
        // element itself, with the application listed as its own child. Treating
        // that as a window sends the search down an infinite structure and the
        // failure reads as "no editor found", which points at the wrong problem.
        var windows = reported.filter { role($0) == kAXWindowRole as String }

        // AXWindows can come back empty while the window is there. Measured
        // with Notes open and another app frontmost: AXWindows held 0 windows
        // and the application's children only its menu bar, while
        // AXMainWindow and AXFocusedWindow both returned the main window. Ask
        // for those before concluding there is no window. Which note it shows
        // is still proved by its text, so this widens the search, not the
        // check.
        for name in [kAXMainWindowAttribute, kAXFocusedWindowAttribute] {
            guard let raw = attribute(root, name as String) else { continue }
            let window = raw as! AXUIElement
            if role(window) == kAXWindowRole as String,
               !windows.contains(where: { CFEqual($0, window) }) {
                windows.append(window)
            }
        }

        guard !windows.isEmpty else {
            if !reported.isEmpty {
                throw BridgeError(
                    "Notes' accessibility tree is in a bad state: it reports "
                    + "\(reported.count) window(s), none of which is a window. "
                    + "Quit and reopen Notes, then try again. The headless path "
                    + "is unaffected."
                )
            }
            throw BridgeError("Notes has no open window. Show the note first.")
        }

        // The main window first, since `show note id` and `open
        // applenotes:note/...` both target it.
        if let main = attribute(root, kAXMainWindowAttribute as String) {
            let mainWindow = main as! AXUIElement
            return [mainWindow] + windows.filter { !CFEqual($0, mainWindow) }
        }
        return windows
    }

    /// The editor holding the currently shown note.
    static func editor() throws -> AXUIElement {
        // Search every window, not just the first. Notes readily ends up with
        // several: a main window plus any note opened in its own window. Taking
        // windows.first finds an editor only by luck, and fails outright when
        // the first window happens to be one without one.
        let windows = try windows()
        for window in windows {
            if let area = find(window, depth: 0) {
                return area
            }
        }
        throw BridgeError(
            "could not find the note editor in any of Notes' \(windows.count) "
            + "window(s)"
        )
    }

    /// The editor, in any window, whose text passes `test`, with its window.
    ///
    /// Notes can hold several windows, each showing a different note. Reading
    /// only the main window's editor proved the wrong note on a live run: the
    /// marker being typed over was in the note, in another window, and the
    /// check refused because the main window showed something else. Asking
    /// every window for the editor that holds the target finds the right one,
    /// and the target is still proved by its text.
    static func editor(
        holding test: (String) -> Bool
    ) throws -> (window: AXUIElement, editor: AXUIElement, text: String) {
        let windows = try windows()
        for window in windows {
            guard let area = find(window, depth: 0) else { continue }
            let value = settledText(of: area)
            if test(value) { return (window, area, value) }
        }
        throw BridgeError(
            "none of Notes' \(windows.count) window(s) shows the note being "
            + "written. No keystrokes were sent."
        )
    }

    /// Make this window the one that takes the keys.
    static func raise(_ window: AXUIElement) {
        AXUIElementPerformAction(window, kAXRaiseAction as CFString)
        AXUIElementSetAttributeValue(window, kAXMainAttribute as CFString, kCFBooleanTrue)
        usleep(250_000)
    }

    private static func find(_ element: AXUIElement, depth: Int) -> AXUIElement? {
        if depth > 12 { return nil }
        if role(element) == "AXTextArea" { return element }
        for child in children(element) {
            if let found = find(child, depth: depth + 1) { return found }
        }
        return nil
    }

    static func text(of element: AXUIElement) -> String {
        (attribute(element, kAXValueAttribute as String) as? String) ?? ""
    }

    /// Read the editor's text only once it has stopped changing.
    ///
    /// Reading during a view transition returns a blend of the note being left
    /// and the one being opened, which shows up as a short run of stray
    /// characters on the front of the value. That is indistinguishable from a
    /// genuinely wrong note, so the target check fails and the paste is refused,
    /// which is safe but useless. Waiting for two identical consecutive reads
    /// removes the transitional case without weakening the check.
    static func settledText(of element: AXUIElement, attempts: Int = 8) -> String {
        var previous = text(of: element)
        for _ in 0..<attempts {
            usleep(300_000)
            let current = text(of: element)
            if current == previous && !current.isEmpty { return current }
            previous = current
        }
        return previous
    }

    /// Focus the editor and confirm focus actually landed there.
    static func focus(_ element: AXUIElement) throws {
        let err = AXUIElementSetAttributeValue(
            element, kAXFocusedAttribute as CFString, kCFBooleanTrue
        )
        guard err == .success else {
            throw BridgeError("could not focus the note editor, AX error \(err.rawValue)")
        }
        usleep(400_000)
        let app = try notesApp()
        let root = AXUIElementCreateApplication(app.processIdentifier)
        guard let focused = attribute(root, kAXFocusedUIElementAttribute as String) else {
            throw BridgeError("nothing is focused after asking for the editor")
        }
        let focusedElement = focused as! AXUIElement
        guard role(focusedElement) == "AXTextArea" else {
            throw BridgeError(
                "focus landed on \(role(focusedElement)), not the note editor. "
                + "Refusing to send keystrokes."
            )
        }
    }

    /// Ask System Events, which is what delivers the keys, so the answer and
    /// the delivery agree. Returns the result of the script, or nil.
    private static func systemEvents(_ source: String) -> String? {
        var errorInfo: NSDictionary?
        guard let script = NSAppleScript(source: source) else { return nil }
        let result = script.executeAndReturnError(&errorInfo)
        return errorInfo == nil ? result.stringValue : nil
    }

    /// The bundle identifier of the frontmost process, for error messages.
    static func frontmostName() -> String {
        systemEvents(
            "tell application \"System Events\" to get bundle identifier of "
            + "first process whose frontmost is true"
        ) ?? "unknown"
    }

    /// Whether Notes is frontmost, as System Events sees it.
    ///
    /// NSWorkspace.frontmostApplication is updated by notifications on a run
    /// loop this command-line tool never spins, so polling it kept returning
    /// the app that was frontmost when the bridge started. System Events
    /// answers fresh, and it is also what the Cmd chords go through.
    static func notesHasFocus() -> Bool {
        systemEvents(
            "tell application \"System Events\" to get frontmost of process \"Notes\""
        ) == "true"
    }

    /// Bring Notes to the front and wait until it is, or fail with no key sent.
    ///
    /// `set frontmost` through System Events, the call every earlier working
    /// run used. An Apple Event `activate` and NSRunningApplication.activate
    /// both left Notes behind another app on live runs.
    static func bringToFront() throws {
        for _ in 0..<3 {
            if !notesHasFocus() {
                _ = systemEvents(
                    "tell application \"System Events\" to set frontmost of "
                    + "process \"Notes\" to true"
                )
            }
            for _ in 0..<10 {
                if notesHasFocus() { usleep(200_000); return }
                usleep(100_000)
            }
        }
        throw BridgeError(
            "Notes did not come to the front; \(frontmostName()) is in front. "
            + "No keystrokes were sent."
        )
    }

    /// Compare what is on screen with what the database says the note holds.
    ///
    /// Whitespace is normalised because the editor's rendering of the text is
    /// not byte-identical to the stored text, but the leading run is stable and
    /// that is enough to tell one note from another.
    static func matches(onScreen: String, expected: String, prefixLength: Int = 120) -> Bool {
        func normalise(_ value: String) -> String {
            value.replacingOccurrences(of: "\u{fffc}", with: "")
                .components(separatedBy: .whitespacesAndNewlines)
                .filter { !$0.isEmpty }
                .joined(separator: " ")
        }
        let a = normalise(onScreen)
        let b = normalise(expected)
        if a.isEmpty || b.isEmpty { return false }
        let n = min(prefixLength, min(a.count, b.count))
        guard n > 0 else { return false }
        return a.prefix(n) == b.prefix(n)
    }

    /// The markers on screen that the database's text no longer holds.
    ///
    /// A marker (`QZ`, six capitals, two digits, `ZQ`, made by notekit's
    /// tags.mark) on screen but not in the database means the editor has not
    /// yet shown the note's last save: the native helper replaced it with a tag
    /// or a chip, and Notes merges that save on its own time. Pasting into such
    /// an editor raced that merge, and the merge won: in live runs, a rollback
    /// paste never reached the database. The prefix check above cannot see it,
    /// since it ignores U+FFFC.
    static func staleMarkers(onScreen: String, expected: String) -> [String] {
        guard let pattern = try? NSRegularExpression(pattern: "QZ[A-Z]{6}[0-9]{2}ZQ") else {
            return []
        }
        let range = NSRange(onScreen.startIndex..., in: onScreen)
        return pattern.matches(in: onScreen, range: range).compactMap { match in
            Range(match.range, in: onScreen).map { String(onScreen[$0]) }
        }.filter { !expected.contains($0) }
    }

    /// Send Select All then Paste to Notes.
    ///
    /// This uses System Events rather than synthesising CGEvents directly. The
    /// CGEvent route silently dropped the Command modifier here, so instead of
    /// pasting it **typed the letters "a" and "v" into the note**. The target
    /// check caught it, which is the only reason it was found rather than
    /// shipped, but a keystroke method that can degrade into typing junk into a
    /// note is not one to keep.
    ///
    /// System Events is the path the earlier Safari-based script used, and it
    /// applies modifiers reliably.
    ///
    /// System Events sends keys to whichever app is frontmost, not to Notes, so
    /// the caller brings Notes to the front and proves focus first, and the
    /// script checks again before each key. Without that, a paste in the live
    /// tag test sent its select-all and paste somewhere other than Notes: the
    /// note it was proved against never changed.
    static func selectAllAndPaste() throws {
        let source = """
        tell application "System Events"
            tell process "Notes"
                if frontmost is false then error "Notes is not frontmost, no keys sent"
                keystroke "a" using command down
                delay 0.3
                if frontmost is false then error "Notes lost the front after select all"
                keystroke "v" using command down
            end tell
        end tell
        """
        var errorInfo: NSDictionary?
        guard let script = NSAppleScript(source: source) else {
            throw BridgeError("could not build the keystroke script")
        }
        script.executeAndReturnError(&errorInfo)
        if let errorInfo {
            throw BridgeError("keystrokes failed: \(errorInfo)")
        }
        usleep(600_000)
    }
}
