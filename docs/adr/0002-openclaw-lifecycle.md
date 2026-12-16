# Use OpenClaw's own installation and service commands

ASB will install OpenClaw on an existing Docker or Hetzner machine. ASB selects the machine, runs commands there and verifies the result. It delegates Node.js setup, gateway service management and logging to OpenClaw wherever the machine supports those operations.

Writing our own service definition would give ASB direct control over startup, but would also make ASB responsible for keeping it compatible with OpenClaw upgrades. Using OpenClaw's commands lets operators inspect and maintain the same installation from the agent shell.
