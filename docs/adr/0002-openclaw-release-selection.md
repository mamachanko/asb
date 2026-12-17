# Let operators choose the OpenClaw release

Accepted 2026-12-17 · [Issue #80](https://github.com/mamachanko/asb/issues/80)

The original installer shipped with a single OpenClaw release pinned in ASB. Operators had to wait for an ASB update to install a newer release through ASB.

For fresh installations, ASB will let the operator choose a release interactively or supply a version explicitly. The picker will suggest the latest stable release. Existing scripts will need to supply a version so an unattended installation cannot silently adopt a new default.

ASB continues to pin and verify the installer scripts. This lets operators choose an OpenClaw release independently of changes to the code ASB runs to install it.

## Recovery

ASB will resolve `latest` or `beta` once and record the exact release before installation begins. An interrupted install can then resume at the same release even if the registry tag moves. Supplying an exact version directly also lets the operator bypass the release catalogue.

The operator can correct a failed release choice while the initial runtime installation is incomplete. Once the runtime is installed, recovery will preserve its version, configuration and credentials, even if the gateway has never started successfully. A request for a different version will stop with an explanation. This keeps a routine retry from becoming an upgrade or downgrade, which may require separate migration steps.
