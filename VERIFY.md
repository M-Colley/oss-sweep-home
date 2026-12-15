# Run a reviewer-selected regression

Choose the original task packet, its volunteer result and a Python regression you wrote or reviewed. The script should check one documented behavior. If it observes the reported bug, print `EXPECTED-FAIL` on its own line and exit with code 1. If it observes the corrected behavior, print `EXPECTED-PASS` on its own line and exit with code 0. Let unexpected exceptions propagate. The runner treats them as execution errors.

Install the app and run a local Linux Docker engine. Install the pinned official image before running the verifier:

```text
docker pull python:3.14-slim@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e
python -m sweep_home.verify task.json result.json reviewer.py
```

The verifier stops if the pinned image is missing. `--image` accepts another digest-pinned official Python 3.14 slim image. `--timeout` sets the wall time per container, from 1 to 120 seconds. `--fail-marker` and `--pass-marker` set distinct marker lines. Both streams have a 32 KiB cap. The verifier uses fresh containers with networking disabled and passes the files over standard input. It mounts temporary filesystems for workspace files, uses an unprivileged user and keeps the root filesystem read-only. It uses no host bind mounts and passes no API credentials to the containers. Use a trusted local Docker engine.

The JSON report records both outcomes, input and snapshot SHA-256 hashes, the Linux architecture and the immutable image ID. Exit code 0 indicates that both observed results met the regression contract. Exit code 1 means the observations failed that contract. Exit code 2 indicates an input or setup error. Timeout and excessive output trigger forced container removal. If cleanup fails, the report names the container for inspection.

The verifier runs only the files in the bounded task snapshot. The reviewer script runs from the snapshot root and can import from it. Projects that require dependencies or omitted files may need a separate review environment. Review the patch independently because candidate code can interfere with a test. This evidence covers one regression on the recorded image. A person still decides whether to publish.
