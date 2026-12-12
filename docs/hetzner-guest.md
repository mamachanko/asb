# Verify the Ubuntu guest before setup

Ubuntu generates a new Ed25519 SSH host key on first boot. The cloud-init seed
contains the machine name and stable asb ID, one operator public key, and the
rules for two separate login accounts. The operator keeps the private key on
their own machine. The provider API token stays with the provider client.

## First connection

1. Match the project, server ID and current SSH address to the machine record.
   Open the VNC console of that server in the authenticated Hetzner Cloud
   Console. In a disposable VM, use the hypervisor console for the VM you booted.
2. Read the `ASB machine` and `ASB host key` lines from the login screen. The
   first line must contain the stable asb ID from the record. The second line
   contains the SHA256 fingerprint of the guest's Ed25519 host public key.
3. Pass the two lines to `GuestSSH.from_console` with the recorded asb ID and the
   address obtained from the provider. The SSH probe retrieves a candidate public
   key without logging in. asb compares its fingerprint with the one from the
   console before saving or using the key. If the ID or key differs, recheck the
   selected provider server and its console before trying again.
4. Save the verified `host_public_key` with the machine record. Each connection
   uses this key in an isolated OpenSSH host file with strict checking and
   overrides disabled. A changed key stops the connection before login. Review
   the provider record and console before approving any replacement.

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
