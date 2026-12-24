# ASB machines

ASB creates and manages machines for running agents.

## Language

**Machine**

A named environment managed by ASB. A **Machine** can be a Docker container or a cloud server.

**Machine setup**

The work of creating a **Machine** and verifying that its host and agent tools are ready for use. A **Machine** can finish setup without an OpenClaw installation.

**Resuming machine setup**

Continuing unfinished **Machine setup** on the same **Machine** from its last verified step.

**Local inventory**

The collection of **Machines** ASB tracks for a project on the operator’s computer. It can include both Docker and Hetzner machines.

**Local inventory ID**

The stable identifier of a **Local inventory**. A new inventory in the same directory has a different identity.

**Machine ID**

The stable identifier ASB assigns to a **Machine** in the **Local inventory**.

**Recovery command**

A command ASB suggests to continue work on a selected **Machine**. The original **Local inventory ID** and **Machine ID** identify its target even if another machine later takes its name.

**Deletion approval**

Permission to erase one **Machine** in its original **Local inventory**, including the provider resources and effects covered by the operator's choice.

**Provider ID**

The identifier Docker assigns to a container or Hetzner assigns to a server. A **Machine** awaiting allocation can have a **Machine ID** before it has a **Provider ID**.

**Power state**

Whether a **Machine** is running, stopped or changing state, as reported by its provider. A running machine can still be unreachable.

**Last readiness check**

The most recent recorded assessment of whether a **Machine** was ready for agent use. Its result can outlive a change in **Power state**. Setup stays complete even if a later readiness check fails or a pending reboot temporarily blocks shell access.

**Agent environment**

The tools and shell configuration that ASB provides to the agent account on a Hetzner **Machine**.

**Codex sign-in**

The login that lets the agent account on a **Machine** use Codex. OpenClaw can reuse this login when it shares the account’s Codex settings and conversations.

**Signal bot account**

The dedicated Signal identity that the operator messages from their personal account to reach an agent.

**Linked Signal device**

A Signal client authorized by the primary phone to send and receive messages as the **Signal bot account**. Several clients can run on one computer, each with its own device identity.

**Signal channel**

The connection through which OpenClaw exchanges messages using a **Linked Signal device**. A **Machine** can have a connected channel even when OpenClaw’s access rules prevent a particular sender from reaching the agent.

**Host verification**

The check that a returning server presents the identity remembered for this **Machine**. It is separate from checking who may sign in.

**Hetzner project**

The billing and resource boundary selected by the active Hetzner API token. Choosing a **Local inventory** cannot change which Hetzner resources the token can access.

**Requested OpenClaw version**

The exact release the operator chose for a **Machine**. For a choice like `latest` or `beta`, this is the release the tag pointed to at selection time.

**Installed OpenClaw version**

The release reported by the OpenClaw command on a **Machine**. It can differ from the **Requested OpenClaw version**.

**Running OpenClaw version**

The release reported by the gateway serving a **Machine**. It can differ from the **Installed OpenClaw version** while a restart is pending.

**OpenClaw upgrade**

A deliberate move to a newer OpenClaw release on one **Machine**. It is complete when the **Installed OpenClaw version** and **Running OpenClaw version** both match the approved release and **Gateway health** is good.

**OpenClaw update channel**

The saved preference OpenClaw uses to recommend releases on a **Machine**. Choosing an exact release for one upgrade leaves the channel unchanged.

**OpenClaw upgrade preview**

OpenClaw’s dry run for a **Machine**. It can report the target release, expected restarts, warnings or blockers. The preview and the actual **OpenClaw upgrade** can use different checks.

**Interrupted OpenClaw installation**

An OpenClaw installation that stopped before the runtime was verified. Once the runtime is verified, an unhealthy gateway can still require **OpenClaw recovery**.

**OpenClaw recovery**

Completing an **Interrupted OpenClaw installation** at the **Requested OpenClaw version** or restoring a gateway at the **Installed OpenClaw version**. Recovery preserves existing configuration and credentials.

**Gateway health**

The result of a live check of the OpenClaw gateway on a **Machine**. A gateway can be healthy without an **OpenClaw primary model**, independently of the machine’s last readiness check.

**OpenClaw primary model**

The model an OpenClaw agent uses by default for a new conversation. A model can appear in the gateway’s catalog without being the primary model.

**OpenClaw Control UI**

The browser interface for a **Machine**’s OpenClaw gateway. Operators can chat with agents and manage OpenClaw in the same interface.

**OpenClaw TUI**

OpenClaw’s terminal interface for chatting with agents on a **Machine**.

**Local model**

A model that generates replies on the same **Machine** as the OpenClaw gateway. On a Hetzner **Machine**, inference runs on that server.

**Starter model**

An optional **Local model** that ASB manages for a first conversation with OpenClaw before the operator signs in to a model provider.
