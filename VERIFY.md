# Run a reviewer-selected regression

Choose the original task packet, its volunteer result and a Python regression you wrote or reviewed. The script should check one documented behavior. If it observes the reported bug, print `EXPECTED-FAIL` on its own line and exit with code 1. If it observes the corrected behavior, print `EXPECTED-PASS` on its own line and exit with code 0. Let unexpected exceptions propagate. The runner treats them as execution errors.

## Prepare the local engine

Start a trusted local Linux Docker engine. On macOS, install and start [Docker Desktop for your Mac](https://docs.docker.com/desktop/setup/install/mac-install/). Home checks the Docker Desktop application bundle, `~/.docker/bin`, `/usr/local/bin` and `/opt/homebrew/bin` before using the executable search path. This lets a Finder launch find Docker without Terminal configuration.

Check the current Docker context before downloading the image. [Docker Desktop on macOS](https://docs.docker.com/desktop/setup/install/mac-permission-requirements/#installing-symlinks) normally selects `desktop-linux` and uses the socket at `~/.docker/run/docker.sock`. The optional system socket symlink is unnecessary.

```sh
docker context show
docker context inspect --format '{{.Endpoints.docker.Host}}'
```

On macOS, expect a local path such as `unix:///Users/alex/.docker/run/docker.sock`. If Docker Desktop is running and the active context points elsewhere, check `docker context ls` and select the intended local context with `docker context use desktop-linux`. This changes the active Docker context for other clients too. Home rejects TCP and SSH endpoints. It never switches contexts.

The pinned official Python image index includes `linux/arm64/v8` for Apple silicon and `linux/amd64` for Intel Macs. To inspect these entries independently, run [`docker buildx imagetools inspect`](https://docs.docker.com/reference/cli/docker/buildx/imagetools/inspect/) with the image reference below. Pull the image once without a platform override.

```text
docker pull python:3.14-slim@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e
```

## Run and inspect the regression

Choose **Verify** in the desktop app and select the task, result and reviewer script. With Home installed as a Python package, you can also run the verifier from a terminal.

```text
python -m sweep_home.verify task.json result.json reviewer.py
```

The verifier stops if the pinned image is missing. `--image` accepts another digest-pinned official Python 3.14 slim image. `--timeout` sets the wall time per container, from 1 to 120 seconds. `--fail-marker` and `--pass-marker` set distinct marker lines. Both streams have a 32 KiB cap. The verifier uses fresh containers with networking disabled and passes the files over standard input. It mounts temporary filesystems for workspace files, uses an unprivileged user and keeps the root filesystem read-only. It uses no host bind mounts and passes no API credentials to the containers. Use a trusted local Docker engine.

The JSON report records both outcomes, input and snapshot SHA-256 hashes, the Linux architecture and the immutable image ID. Docker Desktop runs the tests inside its Linux VM. A macOS host therefore produces Linux evidence. Use separate native tests for platform-specific behavior. Exit code 0 indicates that both observed results met the regression contract. Exit code 1 means the observations failed that contract. Exit code 2 indicates an input or setup error. Timeout and excessive output trigger forced container removal. If cleanup fails, the report names the container for inspection.

The verifier runs only the files in the bounded task snapshot. The reviewer script runs from the snapshot root and can import from it. Projects that require dependencies or omitted files may need a separate review environment. Review the patch independently because candidate code can interfere with a test. This evidence covers one regression on the recorded image. A person still decides whether to publish.
