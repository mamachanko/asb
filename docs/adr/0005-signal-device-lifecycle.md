# Keep the bot phone primary and link each machine independently

Accepted 2026-12-21 · Revised 2026-12-23

The dedicated bot account stays on its primary phone. Each machine gets its own link so it can operate when the operator’s computer is offline. ASB offers [optional Signal linking](../signal-linking.md) after machine creation and later from the machine menu. It opens the QR code in a local browser by default to avoid terminal sizing and scrollback problems, with a terminal fallback and automatic expiry handling.

ASB connects the Signal channel once it has linked the machine and OpenClaw is installed, in either order. OpenClaw configuration owns sender access, pairing, groups, routing and permissions. ASB preserves those settings and keeps no separate list of approved senders.

ASB reuses a link only when it can verify that it created that link on the selected machine. This lets interrupted setup resume without another scan and prevents ASB from connecting a manually linked account to an agent.

## Consequences

Signal [delivers messages to every linked device](https://signal.org/blog/a-synchronized-start-for-linked-devices/). Operators decide which gateways answer. ASB warns about possible duplicate replies when it knows another machine shares the account. It never switches off a different gateway or transfers responsibility for replies.

The operator unlinks the named device on the bot phone. ASB shows the device name and removal instructions at deletion and retains a local reminder for unconfirmed cleanup. Approved infrastructure deletion proceeds even if the guest is unreachable. We deferred automatic removal because [signal-cli 0.14.11](https://github.com/AsamK/signal-cli/blob/v0.14.11/lib/src/main/java/org/asamk/signal/manager/internal/ManagerImpl.java#L546-L551) restricts it to the primary device and maintaining a custom client would complicate every upgrade.
