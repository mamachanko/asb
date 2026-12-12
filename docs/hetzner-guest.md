# Verify the Ubuntu guest before setup

When ASB reports a Hetzner server ID, the VPS has been created and billing has started. Cloud-init runs on the VPS even if you close your terminal. ASB waits for you to verify the server’s identity before it signs in to check the updates or furnish the agent environment. Resume the recorded machine by name or ID.

Ubuntu generates a new Ed25519 SSH host key on first boot. The cloud-init seed
contains the machine name and stable asb ID, one operator public key, and the
rules for two separate login accounts. The operator keeps the private key on
their own machine. The provider API token stays with the provider client.

## First connection

1. Match the project, server ID and current SSH address to the machine record.
   The guide links to the authenticated Hetzner Console. Choose **Set Console
   project link** and enter the Console project URL or numeric ID to get a
   direct link to the server overview. Open the VNC console using the Console
   icon on that page. In a disposable VM, use the console for the VM you booted.
2. Read the `ASB machine` and `ASB host key` lines from the login screen. You can read these public lines before logging in. The host key identifies the server. The SSH key you chose during creation identifies you to that server. The
   first line must contain the stable asb ID from the record. The second line
   contains the SHA256 fingerprint of the guest's Ed25519 host public key.
3. Choose **Enter console banner** in the guide. Type or paste both lines and
   choose **Verify host identity and continue**. To finish later, save both
   lines in `host-key.txt` and run
   `asb machine create --resume NAME_OR_ID --host-key-console host-key.txt`
   from the same project directory.
   ASB compares the console fingerprint to the candidate key from the SSH probe.
   If the ID or key differs, recheck the selected server and its console.
4. If monitoring is interrupted after the key is verified, run
   `asb machine create --resume NAME_OR_ID`. This uses the verified key and
   checks cloud-init and the package outcome. A changed key stops SSH before login.

The host key is public. Read it through the provider or hypervisor console,
whose connection you already trust. SSH output is only a network-key candidate.
The provider-side identity and firewall checks are part of the allocation flow.

## Verify both roles

`verify_guest_access` uses separate SSH connections for `admin` and `agent`.
The guest starts with the hardened policy. It only admits the two explicit
accounts using public-key authentication, so there is no temporary SSH account
to retire. Both passwords are locked. `admin` verifies passwordless sudo and
the effective SSH policy. A fresh `agent` login verifies its user, home and
group, a nonwritable Docker socket, and the absence of a forwarded SSH agent.

## Reproduce the local proof

Boot a clean disposable Ubuntu 24.04 cloud image with a NoCloud seed. Generate a
fresh operator SSH key. Write `render_guest_cloud_config(GuestIdentity(name,
operator_public_key, machine_id))` to the seed's `user-data` and use a unique
`instance-id` in `meta-data`. Take the pin from the hypervisor console and use the
VM's assigned address for the first connection. Run `verify_guest_access` and
check `sudo -n cloud-init status --long` over the admin connection.

Try the same connection with a different machine ID and with a different pinned
host public key. Both should stop. To prove the second check blocks remote
execution, use a command that would write a marker, then confirm the marker is
absent over a connection with the correct pin. Test a new root SSH login with
the operator key and confirm it is rejected. This proof uses a local VM and no
provider credentials.
