# HomeServicesConnection

A standalone Swift package for iOS 17+ and macOS 14+. It contains the shared
QR/paste pairing protocol, Keychain credentials, iOS scanner and connection
settings screen. No external Swift dependencies; no sibling checkout required.
Server specification and rollout boundaries: [protocol and operations](https://github.com/ZSturman/Home-Services/blob/main/docs/PAIRING.md).

Vendor this directory into the **receiving app's repository** or distribute a
versioned package. Add its `HomeServicesConnection` product in Xcode. Do not
require a relative path into the Home Services checkout in a released app.

Create and retain one `PairingClient` for each provider profile. Handle initializer
errors in the app's normal connection-error screen; do not silently discard
Keychain failures. For example, in the host app's main-actor connection model:

```swift
import HomeServicesConnection

let pi = try PairingClient(
    expectedPreset: "camera-monitor",
    keychainService: "your.app.bundle.id.pi-connection"
)
// In the app's SwiftUI settings:
PiConnectionView(client: pi, deviceName: "My iPhone")
```

The host app must retain the client (for example via its app model). The view
observes that instance. For iOS scanning, add `NSCameraUsageDescription` to the
**host app's** Info.plist. Paste remains available if the camera is unavailable.
The scanner never records photos or sends camera frames to the Pi. Applications
also own their LAN privacy declarations, signing and platform entitlements.

Observe `client.$credential` and `client.$connection` in the existing provider
adapter. Pass `credential.base_url` and `credential.token` to its authenticated
HTTP requests; pin the saved `server_id` as with existing bootstrap connections.
Use the current connection's scopes to display available actions. Apply
`preferences["upload_folder"]` and `preferences["camera_id"]` in the app's own
flows. Those preferences are defaults, not folder/camera authorization limits.
Refresh when opening settings or returning to the foreground; a saved connection
does not by itself prove that the server is reachable. Use real adapter requests
to report success/failure; never mark data saved merely because pairing succeeded.

An interrupted exchange retains its original client secret privately so the
same claim can be retried. The screen includes **Retry Interrupted Connection**.
Do not log the invitation, credential, request body or Keychain contents.
`disconnect()` revokes remotely before deleting locally. `forget()` removes
local credentials only and is available when the server cannot be reached.

Retain existing manual credential/provider settings for old servers and direct
providers. Do not automatically replace a working connection or distribute one
token among apps. Use the default `.homeServices` provider for Home Services; an independent
backend defines its own `PairingProvider` with its own identifier and token prefix.
The host app supplies this constant; an invitation cannot select it. Independent
backends retain separate scoped credentials, server identity and storage.

```sh
swift test --package-path clients/HomeServicesConnection --scratch-path build/ConnectionPackage
```

Tests cover invitation decoding, server URL restrictions, app binding, protocol
and expiry. Server-side security and exchange tests live in `tests/test_connections.py`.
Keychain persistence and camera behavior still need signed-device acceptance.

For apps using existing adapters, embed `PiConnectionHost(preset:keychainService:provider:apply:)`.
Its callback must save credentials through the real provider's secure storage,
apply defaults without changing provider roots, and remove only the profile it owns.
It cancels a previous callback when credentials change. Async adapters must check
cancellation before committing connection state. Initial Keychain errors and
handoff errors are visible and retryable. Refresh when returning to the foreground.

Version: 1.0.0. Run `python3 clients/vendor.py /path/to/app/Vendor/HomeServicesConnection`
in the producer repository, then register that local package in the app's manifest.
`--check` checks byte-for-byte consistency. This is a source dependency only at
update time; released apps build without the producer checkout.
