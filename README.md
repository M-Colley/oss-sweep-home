# OSS Sweep Home

[![Test and package](https://github.com/M-Colley/oss-sweep-home/actions/workflows/ci.yml/badge.svg)](https://github.com/M-Colley/oss-sweep-home/actions/workflows/ci.yml)

Volunteer a small amount of API usage or run a regression test on your PC. A coordinator assigns one documented problem at a time. A separate reviewer checks the proposed fix before anyone contacts the maintainer.

**[Download the desktop pilot for Windows or Linux](https://github.com/M-Colley/oss-sweep-home/releases/latest)** · [Run a team](COORDINATOR.md) · [Verify a fix](VERIFY.md)

The pilot uses invitation-only queues. Each group operates its own coordinator. The desktop app starts offline, has no preconfigured server and needs no GitHub credentials.

## Try it

1. Download the x64 executable and its matching SHA-256 file. On Windows, check `Get-FileHash .\OSS-Sweep-Home.exe` against the digest. On Linux, run `sha256sum -c OSS-Sweep-Home.sha256` and `chmod +x OSS-Sweep-Home`. The pilot executables are unsigned. Use source if you prefer to inspect and build it.
2. Open **Try a fix**. The example shows how the last item disappears when eleven items fill pages of ten. The app generates a diff from a fixed edit and checks every removed line. This step costs zero tokens.
3. Choose **Verify** to execute the example with Docker. Follow [the image setup](VERIFY.md). Choose **Test built-in example** and save a new JSON report. A passing report requires the expected failure on the original and the expected success on the patch. A setup error or an unrelated exception fails the check.

## Contribute to a project

Obtain the coordinator's HTTPS origin, your private invitation and a repository name from a project you trust. Enter these under **Contribute**. Supply your own dedicated [OpenAI API key](https://developers.openai.com/api/docs/quickstart). Keep it private. API usage can incur charges. The app uses [GPT-5.4 mini](https://developers.openai.com/api/docs/models/gpt-5.4-mini) through the Responses API. The project cannot choose the model, destination, quota or executable commands.

| Control | Starting value | Effect |
| --- | ---: | --- |
| Daily tokens | 12,000 | Applies to this local ledger across sessions. The day starts at midnight UTC. |
| Session tokens | 6,000 | Caps reservations during one confirmed run. |
| Maximum tasks | 1 | Choose up to ten. The client stops when the queue is empty. |
| Output per task | 1,800 | The provider receives a fixed maximum output count. |

You can lower the limits before starting. Confirm the project and budget. **Stop after task** prevents another assignment. Closing the app during a call lets it finish the current work. The client installs no service and never starts paid work at login.

The provider [counts the input](https://developers.openai.com/api/reference/resources/responses/subresources/input_tokens/methods/count) before generation. The app reserves that count plus the output maximum in SQLite. Both limits must cover the full reservation. The app records the provider's actual total after the call. Network failures and missing usage keep the full reservation. A reported overage stops subsequent work. The count request sends the source to OpenAI even if the final reservation cannot fit. The controls measure generation tokens per local ledger. They cannot enforce an account-wide currency limit across devices, other apps, changed settings or deleted state.

## Where the work goes

```mermaid
flowchart LR
    A[Maintainer-approved issue] --> B[Operator checks policy, duplicates and license]
    B --> C[OSS Sweep pins source and issue]
    C --> D[Coordinator grants one 60-minute assignment]
    D --> E[Volunteer checks local budget]
    E -->|Source and issue| F[OpenAI]
    F -->|One edit| G[PC checks patch against original text]
    G -->|Proposal only| H[Private review queue]
    H --> I[Independent reviewer selects a regression]
    I --> J[Original in container A]
    I --> K[Candidate in container B]
    J --> L{Expected failure and success?}
    K --> L
    L -->|No| M[Hold for investigation]
    L -->|Yes| N[Independent review and project CI]
    N --> O[Authorized OSS Sweep publisher]
```

The client supports small edits to one existing LF-terminated text file in a bounded public GitHub task. The reviewer runs a Python test against the included files with Docker on a dedicated machine. The two containers use the same Linux image. Full project builds, dependency installation and native Windows validation belong in separate project CI. No result grants publication rights. A coordinator reconciles submissions, respects project pauses and keeps one shared daily limit across the fleet.

## Privacy and recovery

The invitation goes to your chosen coordinator. Your API key goes only to the fixed OpenAI API origin. The client sends issue context and source to OpenAI with response storage disabled for generation. Review [provider data controls](https://developers.openai.com/api/docs/guides/your-data) before participating. The coordinator receives the proposed diff, summary, risks and task identifiers. It can associate proposals with your invitation and observe your connection address. Share only tasks cleared for public redistribution.

The app keeps local state in `%LOCALAPPDATA%\OSS Sweep Home` on Windows or `$XDG_STATE_HOME/oss-sweep-home` on Linux, defaulting to `~/.local/state/oss-sweep-home`. Keep this directory private. It contains token reservations and an outbox for undelivered proposals. It does not store provider keys or raw invitation keys.

After an interrupted delivery, rejoin with the same invitation and repository. The client tries the saved submission before spending again. An expired result moves to local quarantine for review. A task with an uncertain model response stays charged and cannot run again on the same ledger. Ask the operator to reconcile it. Stop the session and revoke the invitation to leave a team.

## Run from source

Use Python 3.13 or newer with Tk for the desktop. All runtime modules use the Python standard library.

```sh
python -m sweep_home
python -m sweep_home --demo
python -m unittest discover -s tests -v
```

The two Docker integration cases are opt-in. Linux CI pulls the pinned image and runs them. Build on each target OS in a clean environment with `python -m pip install -r build-requirements.txt` and `python scripts/build.py --output dist`. The build exercises the packaged demo and desktop startup. Linux needs a graphical display or Xvfb.

[OSS Sweep](https://github.com/M-Colley/oss-sweep) supplies the task and proposal format. The MIT-licensed text validators are extracted from [a pinned revision](https://github.com/M-Colley/oss-sweep/tree/acacb224574f2316710cf6e99427354e2bd8deb3) using `python scripts/snapshot_validators.py ../oss-sweep` and formatted with Ruff. See [its license](OSS-SWEEP-LICENSE) and [this project's MIT license](LICENSE).
