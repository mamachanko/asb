# ASB in Terminal

Start with the decision someone can make now. In a picker, show what is selected and what Enter will do. In setup, show what has finished and what is happening. In recovery, give one usable next step. Use machine names in the usual path. Reserve stable identifiers and inventory paths for recovery commands, details, scripts and ambiguous names.

## The frame

Render pickers below the shell prompt in the normal terminal buffer. Nested prompts share one block. Leave the cursor on the line below it, use relative moves for progress updates and erase only the block’s own lines. Keep command shortcuts, reports and outcomes in scrollback. Remove temporary prompts before a handoff or exit.

When a window shrinks, its terminal can move earlier rows into scrollback or wrap long lines again. ASB redraws the reachable rows it can identify as its own. Parts of an earlier frame may remain above the new one. Erasing those uncertain rows could remove earlier shell output.

Use the Rich helpers in [theme.py](../src/asb/theme.py). Keep `asb  /  Task` at the upper left. The title names the task, such as **Choose an offer** or **Review deletion**. Keep the current machine and its location together. Avoid repeating a page title as instructions. Separate sections with a blank row when space permits. Leave the final physical row free to avoid scrolling.

Use terminal cells for alignment and mouse targets. Recompute the visible rows and hit areas on resize. At 80 × 18 the primary action, current selection and cost must fit. Use spare height for more comparisons, a larger map, space between groups or more activity. Keep prices close to names even on a wide terminal. At smaller sizes collapse decoration first. When a decision depends on information that cannot fit, show the resize instruction and keep Esc available. Never enable billing while the estimate is hidden.

### Color and focus

| Cue | Role | Without color |
| --- | --- | --- |
| Violet | ASB, sections and architecture | Heading or architecture text |
| Mint | Verified, available primary action and price | Check mark, focus arrow or currency and period |
| Cyan | Information, shortcuts and RAM | Labels, bracketed keys and GB RAM |
| Orange | Attention and CPU | Warning text and vCPU |
| Yellow | Storage | GB disk |
| Coral | Irreversible action or loss | Delete or Erased |
| Muted blue-grey | Secondary context | Indentation and spacing |

Use dark text on a bright active button and light text on the inactive surface. Keep dim text for unavailable options. A marker identifies the selected row even while a separate arrow tracks a focused control. Use written states such as **Sold out** and **SSH unreachable**. Check with `NO_COLOR=1` and with ANSI color in a real terminal.

### Command help

Use the same unboxed layout in root help and public subcommand help. Accent `Usage:` in yellow and show the syntax with `asb`. Root help explains how to open Home and lists direct commands and aliases. Subcommand help lists the available commands, arguments and options. Keep each command example on one output line. Use the launcher from the current invocation.

### Navigation

- Arrows move through rows. Typing replaces the highlighted default name. Left and right move the insertion point.
- Tab and Shift-Tab move between actions. Enter activates the focused choice. Leave scrolling and selection to the terminal by default. With `ASB_MOUSE=1`, show click hints and use the reported cursor position to map clicks to visible rows and buttons. Ignore clicks when the position is uncertain. Show keys in brackets, with space before the action.
- Esc backs out of the current choice. At the ready screen both Esc and Ctrl+C mean Finish. Show that shortcut once, on the action itself.
- Keep ordinary flows quick. A charge requires a fresh confirmation after the entire review appears. Discard carried input. Explain the brief guard in place. If the quote changes, return to review.
- Deletion starts on Cancel. Tab to Delete and press Enter, or click Delete to focus it and click again to confirm. D opens details. Reset destructive focus on resize. Keep erased and retained items visible together.

## Choices and setup

Show accepted choices above the current question with **›**. While editing a name, keep the runtime visible and restore the last accepted name as an editable default. Leave out the pending name and anything that depends on it. Highlighting an option, entering invalid input and cancelling leave no new history.

On short terminals, collapse choices onto one line, then hide them before removing review details. If the Docker review still does not fit, keep Esc available and require a resize before creation. Clicks on the choices never activate a control below them.

During setup, mark verified steps with **✓** and show a spinner and elapsed time beside the active step. Leave the accepted settings, verified steps and outcome in scrollback once the operation ends. Clear temporary activity and controls even when opening a shell. After an interruption use the recovery command to resume the same machine. The resume screen shows which machine was selected and which checks have passed during this attempt.

## Waiting for a result

Give slow operations a name. If a terminal command is still waiting after about 250 ms, show a transient cyan spinner with a specific label such as “Checking gateway health…” or “Fetching gateway logs…”. Include elapsed time on longer waits. A fast command should leave no trace of the indicator. Use the same convention for provider lookups, diagnostics, release discovery and connection setup.

Clear the indicator before a prompt, an error, the first log output or a handoff to a shell. A quiet log stream is still connected. Stop animating once the stream takes over, including when following logs. Keep JSON, redirected output and CI free of animation. Restore the cursor and input mode on success, failure and interruption.

## Reports that update in place

Keep machine status in scrollback and return to the prompt without a keypress. Show the machine name and location or Docker context first. Add the Hetzner server type when available. Put provider power beside the name. Show recorded setup and readiness while checks run. Fill in the live provider result, then update the OpenClaw section as the gateway check completes. Keep pending output transient until the provider check succeeds so a fatal error can leave stdout empty.

Use relative times in the terminal. Show the last successful check separately when it adds information. Put full identifiers and local timestamps with a time zone in the details view. Make exceptions for identifiers needed to distinguish machines. Keep the existing plain report for redirected output.

Show the installed release once. Label an unverified installation target as requested. Use a neutral marker for an optional component that is absent or a check skipped on a stopped machine. Give the reason for an unknown result. A running server can have unreachable SSH, and a stopped container can have a passed last readiness check. Keep each result visible.

Give one useful next step when needed. Resolve machine access and setup problems before suggesting work on the gateway. Keep the current launcher and print the full recovery command on one copyable line. Include the absolute local inventory directory with `--project` and identify the selected machine by `INVENTORY_ID:MACHINE_ID`. A healthy report can end without a suggestion.

## Machine doctor

Show the machine, location and diagnosis time. Lead with urgent actions and gaps in coverage. Keep the readiness result separate. Show every recommendation with its next step. Group Ubuntu benchmark rules by assessment and retain each original result in the [full review](machine-doctor-cli.md). Use orange for attention, mint for verified facts and a visible focus marker with or without color.

Keep direct results in scrollback. Use the shared inline picker for an explicit review. Let the operator move from topic to check to evidence, filter by assessment and search by words or rule ID. Closing a saved review on the dashboard restores the selected machine and action.

## Guided and explicit installation

When an operator leaves the machine or release choice open in a terminal, keep selection, installation and the result in one guided flow. Skip choices that are already settled. When both are supplied, show progress inline and leave a brief result in scrollback. Keep required start authorisation separate from release selection.

Follow the creation progress style. Keep verified steps above the active operation and its elapsed time. Indent a short feed of actual activity below it and clear that feed on a step change. Filter credentials and sensitive output in every mode, including verbose output. When an operation is quiet, let the timer show that ASB is waiting.

Identify the machine and show gateway readiness with the verified release, account, loopback port and boot status. Release the installation lock and discard buffered input before focusing **Open terminal UI**. Offer **Open web UI**, **Open agent shell**, **View logs** for a snapshot and **Finish** for a short result in scrollback. When an interface request led to installation, skip the result menu and open the requested interface after rechecking the machine and gateway. Restore the terminal before handoff and return to the calling shell or menu when the action ends. After interruption, say what was verified, what could still be running remotely and how to retry the same release.

## Two visits

Compact offer excerpt, with illustrative monthly estimates including public IPs, from the offline fixture in [test_hetzner_picker.py](../tests/test_hetzner_picker.py).

```text
   PLAN         MONTHLY  LOCATION     ARCH
   cx23     4.60 EUR/mo  Falkenstein  x86   Sold out
 ▸ cpx02    6.54 EUR/mo  Helsinki     x86   ★
   cpx02    6.91 EUR/mo  Falkenstein  x86
```

The star marks the recommendation. Use exact values with independent logarithmic bars for CPU, RAM and disk. Each scale uses the visible offers, so changing the viewport can change bar lengths. Never read a capacity from a bar alone. Keep the city text beside the offer even when the map fits. Location lookup is opt-in. Show the login key source and fingerprint again on review, including when there was only one key.

Keep guided creation in one inline block until a shell starts, the user leaves or setup stops. Show verified steps above the active operation. Indent its output and clear that output when the step changes. After an interruption leave the machine name and resume command in scrollback, plus any billing warning. A successful exit leaves a short result. Restore terminal input and cursor state on every exit.

On return distinguish live provider state, SSH access and the last successful check. An unreachable machine can still be running. Give Retry SSH priority when access fails. Example excerpt from a failed check on a wide dashboard, with the map omitted.

```text
  ●  SSH unreachable
     Checked 12:08
  ✓  Hetzner           Running
  !  SSH as agent      Failed · Connection timed out
  ·  Host              Unknown
  ·  Agent environment Unknown

   ▸ Retry SSH      Close
[↑↓] Machine   [Tab] Actions   [Enter] Select   [Esc] Close
```

## Verification

Run `./scripts/verify`. For visual review use the simulated provider tests in [test_hetzner_cli.py](../tests/test_hetzner_cli.py) and the offer fixture at 80 × 18 and 152 × 44. Compare preferred and all offers, Tab focus, a withdrawn offer, a long key label, resizing during confirmation, a reboot, unreachable SSH and a cancelled deletion. Exercise both click and keyboard paths. Check redirected output separately. Keep help, scripted output, IDs and JSON free of interactive controls.
