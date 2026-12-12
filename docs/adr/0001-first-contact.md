# Trust the first SSH host key for each Hetzner machine

Accepted 2026-12-12 · [Issue #31](https://github.com/mamachanko/asb/issues/31)

ASB will use trust on first use (TOFU), following the original Agent Sandboxes project. This lets setup continue after creation without asking the operator to compare fingerprints or requiring ASB to read a graphical console.

## Decision

Before first login, check the recorded allocation and its current address against the authenticated Hetzner API. If those checks pass, accept the first SSH host key and save it in `.asb` against the stable machine ID. Apply the same rule if the first connection happens during resume.

On every subsequent connection, including resume, require the saved key. If the key changes, stop and preserve the record. Never silently replace the key or retry as a first connection. A new machine gets its own trust record even if it reuses a name or IP address. Keep SSH agent forwarding off by default.

## Accepted risk

Hetzner confirms the allocation and address. Those checks cannot prove who answered the first SSH connection. An attacker who intercepts or redirects that connection could cause ASB to trust an impostor. We accept that risk for personal, disposable machines in exchange for unattended setup. Revisit this decision if the threat model changes or Hetzner provides an authenticated host fingerprint directly.
