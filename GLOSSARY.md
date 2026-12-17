# ASB machines

ASB creates and manages machines for running agents.

## Language

**Machine**

A named environment managed by ASB. A **Machine** can be a Docker container or a cloud server.

**Agent runtime**

Software installed on a **Machine** to run agents. OpenClaw is the first **Agent runtime** supported by ASB.

**OpenClaw gateway**

The service that accepts requests for OpenClaw on a **Machine**. The gateway can be ready before an agent has access to a model.

**Agent environment**

The tools and shell configuration that ASB provides to the agent account on a Hetzner **Machine**.

**Host verification**

The check that a returning server presents the identity remembered for this **Machine**. It is separate from checking who may sign in.

**Hetzner project**

The billing and resource boundary selected by the active Hetzner API token when creating a **Machine**. A locally entered name cannot select or verify the project.
