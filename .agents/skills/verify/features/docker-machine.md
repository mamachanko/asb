# Verify Docker machine creation

Start Docker with Linux containers enabled. From the checkout, run the same probe as the Linux CI job.

```sh
ASB_TEST_DOCKER=1 uv run --locked pytest -q -s tests/test_machine_docker.py
```

The probe pulls the pinned image before it invokes the installed `asb` command with the 10-second CLI test timeout. Expect one passing test and a transcript with these observations.

- The first create exits 0 and prints the full ID of a running container. Docker reports the pinned image and the `io.github.mamachanko.asb.machine=docker-v1` label.
- A repeat create exits 0 with the same ID. After the probe stops the container, create starts it again and prints the same ID.
- Create against an unmanaged name exits 1 with empty stdout and a message that identifies the collision. Docker reports the original ID and state.
- The probe removes the uniquely named fixtures by their exact Docker IDs.

Run `uv run --locked asb machine create --help` to review the name argument and the required `--backend docker` option.
