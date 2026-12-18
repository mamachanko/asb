# ASB machines

ASB creates and manages machines for running agents.

## Language

**Machine**

A named environment managed by ASB. A **Machine** can be a Docker container or a cloud server.

**Local inventory ID**

The stable identifier of a **Local inventory**. A new inventory in the same directory has a different identity.

**Machine ID**

The stable identifier ASB assigns to a **Machine** in the project inventory.

**Recovery command**

A command ASB suggests to continue work on a selected **Machine**. The original **Local inventory ID** and **Machine ID** identify its target even if another machine later takes its name.

**Provider ID**

The identifier Docker assigns to a container or Hetzner assigns to a server. A **Machine** awaiting allocation can have a **Machine ID** before it has a **Provider ID**.

**Power state**

Whether a **Machine** is running, stopped or changing state, as reported by its provider. A running machine can still be unreachable.

**Last readiness check**

The most recent recorded assessment of whether a **Machine** was ready for agent use. Its result can outlive a change in **Power state**. Setup stays complete even if a later readiness check fails or a pending reboot temporarily blocks shell access.

**Agent environment**

The tools and shell configuration that ASB provides to the agent account on a Hetzner **Machine**.

**Host verification**

The check that a returning server presents the identity remembered for this **Machine**. It is separate from checking who may sign in.

**Hetzner project**

The billing and resource boundary selected by the active Hetzner API token when creating a **Machine**. A locally entered name cannot select or verify the project.

**Requested OpenClaw version**

The exact release the operator chose for a **Machine**. For a choice like `latest` or `beta`, this is the release the tag pointed to at selection time.

**Installed OpenClaw version**

The release reported by OpenClaw on a **Machine**. It can differ from the **Requested OpenClaw version**.

**OpenClaw recovery**

Completing an interrupted installation at the **Requested OpenClaw version** or restoring a gateway at the **Installed OpenClaw version**. Recovery preserves existing configuration and credentials.

**Gateway health**

The result of a live check of the OpenClaw gateway on a **Machine**. It is independent of the machine’s last readiness check.
