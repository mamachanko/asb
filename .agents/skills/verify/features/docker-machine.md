# Verify Docker machine creation

Start Docker with Linux containers enabled. From the checkout, run the same probe as the Linux CI job.

```sh
ASB_TEST_DOCKER=1 uv run --locked pytest -q -s tests/test_machine_docker.py
```

The probe pulls the pinned image before it invokes the installed `asb` command with the 10-second CLI test timeout. Expect exit 0, one passing test, and a transcript with these observations.

- The first `asb machine create --name NAME --backend docker --json` exits 0 and returns `name`, `backend`, `state`, and `id`. Docker confirms the full ID, running state, pinned image, and `io.github.mamachanko.asb.machine=docker-v1` label.
- A repeat create without `--backend` exits 0 with the same ID. After the probe stops the container, create starts it again and returns the same ID.
- Create against an unmanaged name exits 1 with empty stdout and a message that identifies the collision. Docker reports the original ID and state.
- The probe removes the uniquely named fixtures by their exact Docker IDs.

## Drive the guide in a terminal

Use the installed `asb` command. After `uv sync --locked`, you can put the checkout's installed command on `PATH` with `export PATH="$PWD/.venv/bin:$PATH"`.

1. Run `asb machine` and `asb machine create --help`. Expect exit 0, a first step in the group help, and `--name`, `--backend`, and `--json` in create help. Run `asb machine create </dev/null`. Expect exit 2 and an explicit invocation example on stderr.
2. Run `asb machine create` in a terminal. Choose the suggested name with Enter. Check the Docker backend, Ubuntu image, and file retention in the preview. Press Enter at the confirmation to cancel. Expect exit 0. Use `docker container ls --all` to confirm it created no container.
3. Repeat and accept the suggested name. Confirm creation, check the reported state and shell command, and use `docker container inspect` to verify the full ID and running state. Repeat with a unique edited name and verify that Docker used the edited name. Remove both fixtures by their full IDs.

## Verify shell completion

Launch a fresh interactive Bash 4.4 or newer shell with `bash --noprofile --norc -i`. Run `source <(asb --show-completion)` and `complete -p asb` to confirm registration. Press Tab after each partial command and check the result.

| Enter | Expect |
| --- | --- |
| `asb ma` | `machine` |
| `asb machine cr` | `create` |
| `asb machine create --na` | `--name` |
| `asb machine create --backend do` | `docker` |
