import SwiftUI

@main
struct WatchSmokeApp: App {
    var body: some Scene {
        WindowGroup {
            Text("WATCH OK")
                .font(.system(.title3, design: .rounded, weight: .bold))
                .accessibilityIdentifier("watch-smoke-marker")
        }
    }
}
