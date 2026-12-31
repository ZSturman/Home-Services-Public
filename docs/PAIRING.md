# Pairing an app

An invitation gives one device its own token, with only the permissions you approve. It works once and expires after five
minutes.

1. On the server run `connections invite` (below). It prints a `pairing_uri`.
2. In the app open **Pi Connection** and paste it, or scan it if you turned it into a QR code.
3. Check the server and the permissions, then choose **Connect**.

Revoke a device at any time with `connections revoke`. Its next request is refused. The device still needs a network path
to the server; pairing does not open one.

## Access and destination choices

Permissions use the existing server scopes. An invitation can approve a subset
of a registered preset; an app can subsequently toggle only within that
original approval. Disabling all feature scopes still permits authentication
and connection settings so they can be enabled again. Use Disconnect to revoke
the credential completely. Each device gets a separate credential; apps do not
share a universal token.

`upload_folder` and `camera_id` are **client preferences, not resource access
restrictions**. The server validates that the folder exists on the guarded Files
volume and that the camera is configured. It creates neither a folder nor a
camera. Applications must apply these defaults in their own adapters. An app
with file-read access still has access to the managed Files root; a camera
default does not hide other authorized cameras. Folder-scoped authorization,
per-app storage quotas and arbitrary filesystem destinations are not implemented.

## Protocol 1

The QR code and clipboard contain identical `homeservices://pair#<base64url-JSON>`
bytes. The JSON contains `protocol: 1`, `provider: "home-services"`, `base_url`,
`server_id`, `invitation_id`, `secret`, `preset`, and `expires_at`. The secret is
a 256-bit, five-minute invitation, **never a durable API token**. Only its hash
is stored. Treat an unused invitation as a temporary credential. A copied
invitation is removed from the Mac clipboard at expiry if it is still current.
Do not put real invitations or tokens in tickets, screenshots, Git or logs.

| Endpoint | Authorization | Behavior |
| --- | --- | --- |
| `POST /api/v1/pairing/preview` | `{invitation_id, secret}` in JSON | Server identity, name, preset, approved scopes and expiry; no token |
| `POST /api/v1/pairing/exchange` | Same proof plus `client_secret`, `device_name` in JSON | Issues one app token and connection receipt |
| `GET /api/v1/connection` | App's bearer token | Own connection, original approval, enabled scopes and preferences |
| `PATCH /api/v1/connection` | App's bearer token | Replace enabled `scopes` and/or `preferences`, bounded by original approval |
| `DELETE /api/v1/connection` | App's bearer token | Revoke own credential |

The client generates 32 cryptographically random bytes, base64url without
padding, as `client_secret`. Save that secret and invitation privately **before**
exchange. The resulting token has the existing format `hst_<token-id>.<client-secret>`.
Only hashes persist on the server. Until invitation expiry, the identical
invitation/client secret/device name can replay a dropped response. A different
claim returns `409 pairing_used`; revocation never resurrects a token. SQLite's
immediate transaction serializes competing claims, including separate gateway
processes. Clients must not generate a new secret for each retry.

Both POSTs are authenticated by the high-entropy invitation; no short numeric
code endpoint exists. Invitation proof never appears in an HTTP URL. The server
returns `Cache-Control: no-store` on pairing and connection responses, and the
access log records only method/path/status. The Apple client requires HTTPS,
refuses redirects, verifies server ID/address/preset, uses ephemeral networking
and stores both pending and completed credentials in per-app Keychain records.
Expired/cancelled invitations return `401 pairing_expired`; ordinary tokens
and all earlier endpoints remain compatible. Unmanaged tokens get 404 from
`/connection` until adopted, while their existing API calls continue working.

## Operator CLI

Run on the service host using its actual configuration. `invite` prints an
ephemeral secret for local QR rendering; other commands do not disclose secrets.

```sh
home-services --config /etc/home-services/config.toml connections catalog
home-services --config /etc/home-services/config.toml connections invite \
  --preset camera-monitor --name 'Camera Monitor · iPhone' \
  --base-url 'https://server.example.ts.net:8443'
home-services --config /etc/home-services/config.toml connections list
home-services --config /etc/home-services/config.toml connections cancel PAIR_ID
home-services --config /etc/home-services/config.toml connections adopt TOKEN_ID --preset camera-monitor
home-services --config /etc/home-services/config.toml connections update CONN_ID --scope cameras:read
home-services --config /etc/home-services/config.toml connections update CONN_ID --disable-all
home-services --config /etc/home-services/config.toml connections revoke CONN_ID
```

`update --scope` replaces the entire enabled set. Omit it to leave scopes alone.
`--preferences-json '{"camera_id":"actual-camera-id"}'` replaces preferences.
An existing token can be adopted only if active and every current scope fits
the selected preset. Adoption retains its secret, expiry and scopes. Its maximum
approval is its current scope set, not the preset's larger set. Do not adopt
admin credentials into an app.

## Use it in your own app

The Swift package in [`clients/HomeServicesConnection`](../clients/HomeServicesConnection) has no other dependencies.
Copy a version into your project; `clients/vendor.py` does this and records checksums. For an independent server that
wants the same pairing, see [`clients/PiConnectionBackend`](../clients/PiConnectionBackend). An app names its provider in
code; an invitation can never choose one.
