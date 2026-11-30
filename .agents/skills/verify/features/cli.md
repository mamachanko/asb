# CLI and machine workflow

## Drive command discovery

- Run `uv run --locked asb` and `uv run --locked asb machine`. Expect exit 2, command help, and a create example on stderr.
- Run both commands with `--help`. Expect exit 0 and help on stdout.
- Run `uv run --locked asb machine create </dev/null`. Expect exit 2 and an explicit create example.
- Run `uv run --locked asb doctor --json`. Expect one object with `asb`, `python`, `os`, and `arch` string fields.

## Drive the Docker workflow

Run the installed-wheel probe against a Linux Docker engine.

```sh
ASB_TEST_DOCKER=1 UV_PYTHON=3.12 uv run --locked pytest -q -s tests/test_machine_docker.py
```

Use a disposable project directory for terminal checks. Run `uv run --locked asb machine --project "$project" create` and decline the confirmation. Check that there is no inventory record. Run it again and confirm. Check the reported inventory and enter the operator shell with the printed command.

After stopping the container through Docker, run `machine shell` in the terminal. Decline once and check that Docker still reports a stopped container. Confirm on the next run and verify that the shell opens as `agent` in `/home/agent`. Remove the disposable container by its recorded Docker ID after verification.
