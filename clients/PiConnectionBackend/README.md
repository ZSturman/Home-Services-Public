# Protocol-1 backend adapter

Two standalone Python 3.11+ standard-library modules for an independent Pi
service. `pairing_core.py` is byte-identical to Home Services' protocol engine;
`pairing_sqlite.py` supplies a separate SQLite/token adapter, management CLI and
request dispatcher. Neither imports a sibling checkout or Home Services runtime.

```python
from pairing_sqlite import SQLiteConnections, manage

permissions = {"example:read": "Read this service's data"}
connections = SQLiteConnections(
    "/private/service-state/connections.sqlite3",
    provider="example-service", token_prefix="ext_",
    presets={"example-app": ["example:read"]}, permissions=permissions,
)
# For local/SSH administration:
manage(connections)
```

Mount the preview/exchange and own-connection dispatcher in the service's API.
Authenticate using this store and enforce scopes on every existing feature
endpoint. Leave legacy authentication available during migration. Validate the
service's private-network boundary and use HTTPS at its existing tailnet ingress.
Never mount the management CLI as a public administrative route.

The receiving app supplies the matching provider/preset and token prefix in code.
Invitations cannot choose an arbitrary provider. Each service retains its own
server ID, credentials, state, data ownership and lifecycle. Folder/camera defaults
need a service-specific validation hook; the generic adapter refuses them.

Vendoring/update: `python3 clients/vendor.py /path/to/backend --backend` from the
producer repository. Only the two Python modules and `PAIRING_VENDORED.json`
are written; the service README/configuration are preserved. The deployed Opportunity Review and Casino Exit modules are
reference adapters, with separate HTTP/scope fixtures. Register a new adapter in
the Mac console's SSH backend list; adding an app to an existing backend requires
only its preset and receiving bridge. See the producer's `docs/PAIRING.md` and
`docs/PAIRING_ROLLOUT.md` for the protocol, current implementations and acceptance.
