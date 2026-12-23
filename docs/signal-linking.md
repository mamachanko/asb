# Linking a machine to Signal

## Link once per machine

Use a private interactive terminal. [New Hetzner machines](hetzner-agent-environment.md) include signal-cli 0.14.11+2. ASB supports the signal-cli 0.14.11 JSON-RPC interface, including builds with a `+` suffix. On other machines, make that release available to the guest agent first. ASB checks the version before requesting a code. Installation and upgrades are up to you.

Choose **Link Signal** on the ready screen after guided setup or later on the selected machine’s dashboard. Both use that machine directly. Press **Esc** on the ready screen to finish without linking.

From the command line, pass a name or ID or omit it in a terminal to [choose a machine](interactive-cli.md#choosing-a-machine). ASB uses the only eligible machine when all checks succeed. It asks before starting a stopped machine unless you pass `--start`.

```sh
asb machine signal-link sandbox
asb m signal-link
asb machine --project ./project signal-link MACHINE_ID
```

ASB [checks for an existing link](#existing-links). If a new link is needed, ASB opens a temporary page in your local browser. Check the machine and proposed device name. A linked device can send and receive messages as the bot. On the dedicated bot phone, open **Signal → Settings → Linked devices → Link a new device**, scan the QR and approve. Skip history transfer if offered. See [Signal’s linking guide](https://support.signal.org/hc/en-us/articles/360007320551-Linked-Devices). If the browser cannot open, ASB shows the same QR in your terminal. If the code is too wide, widen the window when prompted or press **Esc** to cancel. Keep the page and terminal scrollback private.

ASB renders the QR on your computer. The page listens only on loopback and asks the browser to avoid caching. Leave the command running while you scan. An expired code refreshes in place once ASB has checked that the previous scan did not complete. The page replaces the QR with the result and the listener closes. Return to the terminal to continue.

Press **Ctrl+C** in the terminal to cancel. Closing the tab alone leaves the command running. If you already scanned, check **Linked devices** on the phone before trying again. Machine setup stays complete.

The phone stays registered. Device credentials stay on the guest. ASB saves a device label, attempt ID and account identifier in the project inventory. Repeating the command verifies the same link without a scan. If ASB cannot verify an existing account, it leaves the account and OpenClaw alone. The device works independently of OpenClaw.

[ADR 0005](adr/0005-signal-device-lifecycle.md) explains why each machine gets its own device.

## What ASB connects

Use `asb machine signal-link sandbox` and `asb openclaw install sandbox --version latest` in either order. OpenClaw installation never asks for a phone scan. When both prerequisites are present, ASB verifies the device on that machine and installs or enables the official Signal plugin if needed. The guest runs the channel independently of your computer.

| When | Result |
| --- | --- |
| Link Signal first | The machine becomes a linked device. Installing OpenClaw later connects the channel. |
| Install OpenClaw first | Linking the machine connects the channel to its existing gateway. |
| Channel setup fails after linking | Keep the link and retry the channel step without scanning again. |
| Another known machine shares this account | Warn that both gateways could reply. Leave the other machine untouched. |

**Signal device linked** confirms phone approval and a verified guest device. **Signal channel connected** means OpenClaw reports a running channel with a live event stream and a successful probe of the guest's managed daemon. ASB sends no test message. In scripts, channel results go to stderr so installation keeps its gateway result on stdout.

If the channel fails, check the plugin and gateway, then run the recovery command ASB prints. ASB rechecks the device and retries the connection without another scan. If the managed Signal account failed to start and OpenClaw has stopped retrying, ASB requests a start for that account alone. It leaves custom transports, named accounts, disabled channels and conflicting plugin policies alone. If the configured account differs, check which phone authorized the link. Remove the displayed device from **Signal → Settings → Linked devices** on that phone if you scanned the wrong account.

Signal [delivers a copy to each linked device](https://signal.org/blog/a-synchronized-start-for-linked-devices/). The operator decides which gateways answer. The device list alone cannot tell ASB which gateways are running. ASB neither coordinates a handover nor requires access to the old machine.

ASB sets up the connection to the bot account. OpenClaw configuration determines who may reach the agent, how [pairing](https://docs.openclaw.ai/channels/pairing) works, which groups are enabled, where messages go and who can run commands. ASB preserves those rules and stores no approved senders of its own.

For example, the channel can be connected while OpenClaw still asks a new sender to pair. To test a reply, message the bot from a separate authorized account. [OpenClaw ignores the bot’s own messages](https://docs.openclaw.ai/channels/signal). The agent also needs a working model.

## Retry and recovery

After a dropped connection or cancellation, rerun `asb machine signal-link MACHINE_ID` in the same project. If the guest is still finishing the previous attempt, wait a few seconds and retry. ASB checks the machine, both copies of the saved association and the guest’s original device ID against the live device list. A verified approval resumes without another scan.

| Situation | What to do |
| --- | --- |
| Stopped or unreachable guest | Follow [the normal startup rules](interactive-cli.md). Wait for a verified connection. |
| QR expires | Wait for the replacement QR. ASB checks for an existing account before refreshing the code. |
| Uncertain result | Before scanning again, check the exact device name under **Signal → Settings → Linked devices** on the bot phone. A matching name alone cannot establish ownership. If ASB cannot verify approval or confirm expiry, it leaves the guest unchanged and withholds a new code. |
| Device revoked | Check the device list on the bot phone. ASB leaves the old profile in place and stops linking. |
| Wrong account detected | Remove the named device from **Linked devices** on the phone that approved the scan. ASB leaves the channel unchanged. |
| All five slots in use | On the primary bot phone, remove an obsolete device of your choice. Choose **Retry** in the terminal. |

### Existing links

ASB checks for an existing link both when you run `asb machine signal-link` and when you install OpenClaw later.

- If ASB can verify it created the link on this machine, it skips the QR and resumes any unfinished channel setup. This also covers a scan that succeeded just before the connection dropped.
- If someone linked the account manually or ASB cannot verify how it was linked, ASB explains what it found and stops Signal setup. It leaves the account and OpenClaw channel untouched and shows no new QR.

## Deleting a machine

After approved deletion, ASB shows the exact device label it saved when you linked the machine. Deletion works without the phone or a connection to the guest. The usual provider ownership and resource checks still apply.

1. On the bot phone, open **Signal → Settings → Linked devices**. [Remove the named device](https://support.signal.org/hc/en-us/articles/360007321111-Unlinking-devices) if it is still listed. Match the entire label, including the suffix in `ASB · sandbox · 7f31ae2c`. A new machine named `sandbox` gets its own suffix. Removing the old device frees one of the account’s [five linked-device slots](https://support.signal.org/hc/en-us/articles/360007320551-Linked-Devices).
2. In the same project, run `asb machine signal-cleanup` and select the device. If ASB shows **Link unconfirmed**, check the phone used for that scan. The link may have completed before ASB lost contact.
3. Confirm only after checking that the device is absent. This clears just that local reminder. ASB cannot verify removal with Signal.

You can return to cleanup later, even after deleting the last machine. Keep the project’s `.asb` directory. From elsewhere, use `asb machine --project ./project signal-cleanup`. Outside a terminal, the command lists pending reminders without changing them.

Automatic unlinking is deferred. The [Signal server](https://github.com/signalapp/Signal-Server/blob/6bfe101c7d9548995cde436e4c689a349d477f7b/service/src/main/java/org/whispersystems/textsecuregcm/grpc/DevicesGrpcService.java#L72-L87) allows a linked device to remove itself. [signal-cli 0.14.11](https://github.com/AsamK/signal-cli/blob/v0.14.11/lib/src/main/java/org/asamk/signal/manager/internal/ManagerImpl.java#L546-L551) restricts `removeDevice` to the primary device. [`unregister`](https://github.com/AsamK/signal-cli/blob/v0.14.11/lib/src/main/java/org/asamk/signal/manager/helper/AccountHelper.java#L653-L674) clears push registration and changes local state. It cannot confirm removal. The account deletion option would put the entire account at risk.

## How linking works

For a manual link today, open an interactive agent shell with `asb machine shell <machine>` and run `signal-cli link -n "ASB sandbox-7f31"` with a distinct name. [The command](https://github.com/AsamK/signal-cli/blob/v0.14.11/src/main/java/org/asamk/signal/commands/LinkCommand.java#L48-L60) prints a QR in a terminal and a link URI even without one. Registering a number again can displace the phone.

For ASB, [signal-cli’s JSON-RPC interface](https://github.com/AsamK/signal-cli/blob/v0.14.11/man/signal-cli-jsonrpc.5.adoc#L81-L146) provides a cleaner path.

1. Run one short-lived `signal-cli jsonRpc --receive-mode=manual` process as the guest agent, without an account argument. Check `listAccounts` first. Preserve existing accounts. After an interrupted scan, check for a completed link before offering another QR.
2. Render the short-lived `startLink` URI as a QR code locally. Keep it out of logs, inventory and scripted output. Call `finishLink` with that URI and the device name [in the same process](https://github.com/AsamK/signal-cli/issues/1712). The result identifies the bot account. Keep device credentials on the guest.
3. Close the setup process before handing the account to [OpenClaw’s Signal plugin](https://docs.openclaw.ai/channels/signal). OpenClaw can install it with `openclaw plugins install @openclaw/signal`. ASB configures the plugin’s `managed-native` transport to run the guest’s existing binary on `127.0.0.1:8080`. Keep that port private to the guest. On retry, ASB can check a device through the running daemon after verifying its gateway service, account and listener.
4. Report device linking, channel connectivity and the ability to reply separately. A [channel probe](https://github.com/openclaw/openclaw/blob/v2026.11.12/extensions/signal/src/probe.ts#L58-L79) can succeed without an authorized sender or a working model. A failed plugin install should be recoverable without another scan.

## Research behind the decision

### Can localhost manage the devices?

Signal assigns permissions to each client. The computer running ASB has no special role. The [server checks the caller](https://github.com/signalapp/Signal-Server/blob/6bfe101c7d9548995cde436e4c689a349d477f7b/service/src/main/java/org/whispersystems/textsecuregcm/controllers/DeviceController.java#L137-L211) when issuing a linking code or removing a device. These permissions apply within one account.

| Client | List devices | Authorize a new link | Remove a guest |
| --- | --- | --- | --- |
| Bot’s primary phone | Yes | Yes, scan and approve | Yes, even if the guest is offline |
| Extra linked client on the Mac | Yes | No | No |
| Guest’s own linked client | Yes | No | Itself only at the service level. The installed CLI lacks this operation. |
| Mac running signal-cli as the bot’s primary | Yes | Yes, directly via `addDevice` | Yes, via `removeDevice` |

Signal Desktop for the personal account and signal-cli for the bot should coexist on one Mac. The [Desktop profile](https://github.com/signalapp/Signal-Desktop/blob/2ad75a9dd52da7ff64b042232400183c406ed4a3/CONTRIBUTING.md#L186-L191) and [signal-cli data directory](https://github.com/AsamK/signal-cli/blob/v0.14.11/man/signal-cli.1.adoc#L61-L64) are separate. Two clients linked to the same account consume two slots. A personal Desktop link consumes none of the bot’s slots. ASB needs no access to the personal profile.

Adding a local bot client purely to observe the device list would cost one slot and deliver bot messages to another computer. A replacement guest can already [check the device list](https://github.com/AsamK/signal-cli/blob/v0.14.11/lib/src/main/java/org/asamk/signal/manager/internal/ManagerImpl.java#L487-L511) once linked. For instance, ASB could detect that the old device is gone after the operator removes it on the phone. Neither [Android](https://github.com/signalapp/Signal-Android/blob/main/app/src/main/java/org/thoughtcrime/securesms/DeviceProvisioningActivity.java#L23-L46) nor [iOS](https://github.com/signalapp/Signal-iOS/blob/main/Signal/URLs/UrlOpener.swift#L198-L223) uses an externally opened linking URL to approve the device directly.

### Why keep the bot phone as primary?

The phone can [use Wi-Fi without its original SIM](https://support.signal.org/hc/en-us/articles/360007318111-Can-I-use-Signal-when-I-travel). Keep control of the number for recovery and [open Signal on the phone at least once every 30 days](https://support.signal.org/hc/en-us/articles/360007320551-Linked-Devices).

Moving the primary registration to [signal-cli on the Mac](https://github.com/AsamK/signal-cli/blob/v0.14.11/man/signal-cli.1.adoc#L282-L306) would let ASB approve new links directly but would displace the phone. Sharing an [external daemon](https://docs.openclaw.ai/channels/signal#external-native-daemon-mode) across machines would tie messaging to the availability of another host. Each machine gets its own link so the operator can revoke it independently.

### Does Signal Login change the design?

[Signal Login](https://support.signal.org/hc/en-us/articles/11197884108826-Phone-Numberless-Registration-for-Android-beta) allows account creation without a phone number. Signal documents an Android beta flow with a one-time purchase, an account ID and a recovery key. [Passkeys and authenticator codes](https://support.signal.org/hc/en-us/articles/11228705649690-Two-factor-authentication-and-TOTP-Time-based-One-Time-Password) protect recovery. Device linking follows the same rules as for numbered accounts.

The [pinned CLI supports numberless linking](https://github.com/AsamK/signal-cli/blob/v0.14.11/man/signal-cli.1.adoc#L266-L276). It returns an account identifier (ACI) and a null number. [Recovering the account in signal-cli displaces the phone](https://github.com/AsamK/signal-cli/issues/2124#issuecomment-5759184896). ASB should never ask for recovery credentials to link a guest.

Signal Login currently requires [a new account](https://aboutsignal.com/news/signal-registration-without-a-phone-number-now-available/). [Signal’s recovery code](https://github.com/signalapp/Signal-Server/blob/6bfe101c7d9548995cde436e4c689a349d477f7b/service/src/main/java/org/whispersystems/textsecuregcm/storage/AccountsManager.java#L631-L648) preserves an existing phone number. The first version keeps the existing numbered bot account.

In an offline test of OpenClaw and its Signal plugin at 2026.12.17, [direct configuration](https://github.com/openclaw/openclaw/blob/v2026.12.17/extensions/signal/src/config-schema.ts#L181-L182) accepted a synthetic dashed ACI in `account` and `accountUuid`. The plugin preserved the identifier in an outgoing send request and an incoming event subscription against a simulated daemon. The [setup wizard](https://github.com/openclaw/openclaw/blob/v2026.12.17/extensions/signal/src/setup-core.ts#L84-L109) rejected one test identifier and converted another into a phone number. This test did not verify live numberless linking or messaging.

## Prior work

- [agent-sandboxes](https://github.com/mamachanko/agent-sandboxes/blob/main/link-signal.sh) runs a shell script over SSH, logs the raw URI to a temporary file and renders it with qrencode. Its [template](https://github.com/mamachanko/agent-sandboxes/blob/main/template.openclaw.json) supplies the bot account, trusted sender and group routes separately. Its [deletion target](https://github.com/mamachanko/agent-sandboxes/blob/main/Makefile#L89-L92) destroys the server without unlinking.
- [OpenClaw PR #127226](https://github.com/openclaw/openclaw/pull/127226) proposes the same single-process QR flow for a first account. It remains unmerged. [signal-cli-rest-api](https://github.com/bbernhard/signal-cli-rest-api#getting-started) also presents a QR, through an HTTP service that ASB can avoid by using the existing guest connection.
