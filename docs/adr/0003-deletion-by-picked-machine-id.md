# Allow a deliberate machine selection to authorize deletion with --yes

Accepted 2026-12-17 · [Issue #96](https://github.com/mamachanko/asb/issues/96)

ASB will accept an interactive machine selection in place of a typed machine ID for `machine delete --yes` and its shorthand `machine delete -y`. This lets operators skip the separate review without looking up and copying an ID.

A name can be reused. The picker will bind the choice to the stable machine ID and make clear that selecting the machine authorizes deletion. Even a single candidate requires an explicit selection. ASB will still check ownership and resources before deleting anything.

The picker starts with no machine selected. To **Delete permanently**, move to a machine and press Enter, or click the same machine twice. This prevents a stray Enter or single click from erasing a machine when there is no separate review.

Scripts must supply the stable machine ID with `--yes`. A name alone cannot authorize deletion with `--yes` in any mode. Choosing a suggested correction for a mistyped name discards the original authorization and opens the usual deletion review. Without `--yes`, selecting a machine always leads to review.
