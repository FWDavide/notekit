// swift-tools-version:5.9
import PackageDescription

// Two helpers, built together and used separately. notekit-bridge is the paste
// path and uses public API only. notekit-native loads Apple's private
// NotesShared through the NotesPrivate target and is used only when a command
// asks for it: building it does not enable it.
let package = Package(
    name: "notekit-bridge",
    platforms: [.macOS(.v13)],
    targets: [
        .executableTarget(name: "notekit-bridge", path: "Sources/notekit-bridge"),
        .target(
            name: "NotesPrivate",
            path: "Sources/NotesPrivate",
            linkerSettings: [.linkedFramework("CoreData"), .linkedFramework("AppKit")]
        ),
        .executableTarget(
            name: "notekit-native",
            dependencies: ["NotesPrivate"],
            path: "Sources/notekit-native"
        ),
    ]
)
