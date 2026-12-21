# Verify the Ubuntu guest before setup

When ASB reports a Hetzner server ID, the VPS has been created and billing has started. Cloud-init runs on the VPS even if you close your terminal. ASB verifies the allocation and records the guest’s first SSH host key before it signs in to check updates and furnish the agent environment. Resume the recorded machine by name or ID.

Ubuntu generates a new Ed25519 SSH host key on first boot. The cloud-init seed
contains the machine name and stable asb ID, one operator public key, and the
rules for two separate login accounts. The operator keeps the private key on
their own machine. The provider API token stays with the provider client.

## First connection

ASB checks that the Hetzner API reports the recorded server, ownership and SSH
address and that the local OpenTofu state binds the expected resources. It waits
up to one minute for an Ed25519 host key, then saves that key under the machine’s
stable ASB ID before attempting any login. If discovery or setup is interrupted,
set `HCLOUD_TOKEN` to a token from the original Hetzner project and run
`asb machine create --resume NAME_OR_ID` in a fresh terminal from the same
inventory directory. This also resumes older unpinned records. ASB checks the
original allocation before connecting and reads first-boot results from the
guest. SSH requires the saved key on every connection after pinning and stops
if it changes. When the agent environment is ready, run
`asb machine shell NAME_OR_ID` to sign in as the unprivileged agent.

The Hetzner API verifies the allocation. A party intercepting the initial SSH
connection could present its own key and cause ASB to trust it. ASB accepts this
risk for personal, disposable machines to allow unattended setup. See the
[host key decision](adr/0001-first-contact.md).

To check the first key against the console, save the `ASB machine` and
`ASB host key` lines from the authenticated Hetzner Console login screen in
`host-key.txt`. Then run
`asb machine create --resume NAME_OR_ID --host-key-console host-key.txt`.
ASB checks the stable ASB ID and the Ed25519 fingerprint before login.

## Follow setup

Cloud-init prepares the guest and runs the first security update. ASB checks
both results over SSH. Package messages appear in batches as ASB polls the
guest. A quiet interval can mean the current package is still installing.

If Ubuntu requests a restart during setup, ASB saves a checkpoint and waits
for the server to return with the same SSH identity and a new boot ID. If you
lose the connection, resume from the same inventory. ASB checks the saved
restart before continuing. If the server never restarts, inspect it in
Hetzner Console before restarting it manually and resuming.

Once the host and agent checks pass, press Enter to open the agent shell or
Esc to finish. With `ASB_MOUSE=1` you can also click either action.

## Use the admin login

Run `asb machine shell NAME_OR_ID --admin` to sign in as `admin` with the
machine’s saved host key and selected login key. Run `sudo -i` to start a root
shell when needed. Type `exit` to leave the root shell, then `exit` again to
return to your local terminal.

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
