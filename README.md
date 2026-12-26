# OSS Sweep Home

[![Test and package](https://github.com/M-Colley/oss-sweep-home/actions/workflows/ci.yml/badge.svg)](https://github.com/M-Colley/oss-sweep-home/actions/workflows/ci.yml)

Volunteer an idle Windows, Linux or macOS computer for one approved open source project. Use a local model, contribute a limited number of API tokens or run a regression test. A coordinator assigns one documented problem at a time. A separate reviewer checks the proposed fix before anyone contacts the maintainer.

**[Download for Windows, Linux or macOS](https://github.com/M-Colley/oss-sweep-home/releases/latest)** · [Run a team](COORDINATOR.md) · [Verify a fix](VERIFY.md)

## Volunteer automatically

Open **Volunteer** and choose **Run local trial** to exercise a SETI@home-style queue on your PC without a model or credentials. A synthetic assignment travels through a temporary HTTP coordinator to the review queue. The worker stops at its daily task cap. [Start volunteering](VOLUNTEER.md).

For live work, enter a personal invitation and one repository. Set token and task limits. Home checks [idle time, power, CPU use and available memory](RESOURCES.md), waits for approved assignments and retries interrupted delivery. [Saving a profile and reopening at sign-in](PROFILE.md) are optional for local inference. Paid API keys stay in memory.

You can also open a downloaded JSON task on its own or run a finite team session. Each group operates its own coordinator. The app has no preconfigured server and needs no GitHub credentials.

## Try it

1. On a Mac, [choose the Apple silicon or Intel ZIP](MACOS.md). For Windows and Linux, download the x64 executable and its matching SHA-256 file. On Windows, check `Get-FileHash .\OSS-Sweep-Home.exe` against the digest. On Linux, run `sha256sum -c OSS-Sweep-Home.sha256` and `chmod +x OSS-Sweep-Home`. Windows and Linux builds are unsigned. The Mac app has an ad hoc signature and lacks Apple notarization. Use source if you prefer to inspect and build it.
2. Open **Try a fix**. The example shows how the last item disappears when eleven items fill pages of ten. The app generates a diff from a fixed edit and checks every removed line. This step costs zero tokens.
3. Choose **Verify** to execute the example with Docker. Follow [the image setup](VERIFY.md). Choose **Test built-in example** and save a new JSON report. A passing report requires the expected failure on the original and the expected success on the patch. A setup error or an unrelated exception fails the check.

## Run a downloaded package

[Download the sample task](https://github.com/M-Colley/oss-sweep-home/releases/download/v0.2.0/sweep-example.json) or use [the copy in this repository](examples/rounding/task.json). Choose **Work package**, select the file and set a maximum per package and per UTC day. Use a [local llama.cpp server](LOCAL.md) or an OpenAI API key. The default local option sends no key. Check the repository and revision, choose a new result filename and confirm. Inspect the proposal and return it through the agreed channel. There is no automatic upload in file mode.

The model counts input first. The client reserves that count plus 1,800 output tokens before requesting an edit. In our [local trial](examples/rounding/README.md) a 2,071-token limit blocked generation. A 2,072-token limit allowed it. Actual usage was 328 tokens. Test a new provider on a sample before offering live work. [File handling and recovery](PACKAGES.md) explain the shared ledger and retry rules.

## Join the pilot

- [Maintainers can opt in one public issue](https://github.com/M-Colley/oss-sweep-home/issues/new?title=%5BOpt-in%5D%20Request%20repository%20support&body=Repository%20URL%3A%0AIssue%20URL%3A%0AMy%20maintainer%20role%3A%0AContribution%20policy%20and%20AI%20permissions%3A%0AMaximum%20new%20PRs%20per%20UTC%20day%3A%0AHuman%20review%20requirements%3A). The operator confirms authority, AI permissions, scope and contact limits before work starts. A zero PR limit holds the proposal. Pause or withdraw in the same thread.
- [Volunteers can offer computing time or inference](https://github.com/M-Colley/oss-sweep-home/issues/new?title=%5BVolunteer%5D%20Offer%20computing%20time). Share public skills and availability. Keep credentials, machine names and private contact details out of GitHub.
- [Reviewers can offer independent checks](https://github.com/M-Colley/oss-sweep-home/issues/new?title=%5BReviewer%5D%20Offer%20independent%20review). Specify expertise, capacity and conflicts. The coordinator asks for review when project policy requires it or evidence conflicts.

GitHub requests are public. OSS Sweep coordinates assignments, maintains review procedures, reconciles duplicate work and manages one publication path. The maintainer decides what to accept.

## Verify project permission

The [maintainer grant](COORDINATOR.md#verify-maintainer-permission) specifies one public repository, the volunteer proposal scope and a UTC expiry. The coordinator checks the original GitHub comment before distributing work, accepting proposals or exporting results. Workers check with the coordinator before counting input, generating an edit and delivering a result. Downloaded packages check the public comment directly. The built-in synthetic demo stays offline. A separate approval governs publication.

Operators can apply [shared owner or repository exclusions](COORDINATOR.md#shared-exclusions) through `OSS_SWEEP_POLICY_FILE`. Upgrade the coordinator, client and reverse proxy together. Earlier tasks stay on hold until a maintainer grants permission.

## Join a team queue

Obtain the coordinator's HTTPS origin, your private invitation and a repository name from a project you trust. Enter these under **Team queue**. Choose a [local model](LOCAL.md) or supply your own dedicated [OpenAI API key](https://developers.openai.com/api/docs/quickstart). Keep it private. API usage can incur charges. The optional hosted mode uses [GPT-5.4 mini](https://developers.openai.com/api/docs/models/gpt-5.4-mini) through the Responses API. The project cannot choose the model, destination, quota or executable commands.

| Control | Starting value | Effect |
| --- | ---: | --- |
| Daily tokens | 12,000 | Applies to this local ledger across sessions. The day starts at midnight UTC. |
| Session tokens | 6,000 | Caps reservations during one confirmed run. |
| Maximum tasks | 1 | Choose up to ten. The client stops when the queue is empty. |
| Output per task | 1,800 | The provider receives a fixed maximum output count. |

You can lower the limits before starting. Confirm the project and budget. **Stop after task** prevents another assignment. Closing the app during a call lets it finish the current work. The client installs no service and never starts paid work at login.

In hosted mode, OpenAI [counts the input](https://developers.openai.com/api/reference/resources/responses/subresources/input_tokens/methods/count) before generation. The app reserves that count plus the output maximum in SQLite. Both limits must cover the full reservation. The app records the provider's actual total after the call. Network failures and missing usage keep the full reservation. A reported overage stops subsequent work. The count request sends the source to OpenAI even if the final reservation cannot fit. The controls measure generation tokens per local ledger. They cannot enforce an account-wide currency limit across devices, other apps, changed settings or deleted state.

## Where the work goes

```mermaid
flowchart LR
    A[Maintainer-approved issue] --> B[Operator checks policy, duplicates and license]
    B --> C[OSS Sweep pins source and issue]
    C --> D[Coordinator grants one 60-minute assignment]
    D --> E[Volunteer checks local budget]
    E -->|Source and issue| F[Local model or OpenAI]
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

In team mode the invitation goes to your chosen coordinator. In local inference mode the client contacts a model on 127.0.0.1. Your API key goes only to the fixed OpenAI API origin. In hosted mode the client sends issue context and source to OpenAI with response storage disabled for generation. Review [provider data controls](https://developers.openai.com/api/docs/guides/your-data) before participating. The coordinator receives the proposed diff, summary, risks and task identifiers. It can associate proposals with your invitation and observe your connection address. Share only tasks cleared for public redistribution.

The app keeps local state in `%LOCALAPPDATA%\OSS Sweep Home` on Windows, `~/Library/Application Support/OSS Sweep Home` on macOS, or `$XDG_STATE_HOME/oss-sweep-home` on Linux, defaulting to `~/.local/state/oss-sweep-home`. Keep this directory private. It contains token reservations and an outbox for undelivered proposals. Provider keys remain in memory. An optional [local profile](PROFILE.md) keeps the coordinator invitation in the OS credential store.

After an interrupted delivery, rejoin with the same invitation and repository. The client tries the saved submission before spending again. An expired result moves to local quarantine for review. A task with an uncertain model response stays charged and cannot run again on the same ledger. Ask the operator to reconcile it. Stop the session and revoke the invitation to leave a team.

## Run from source

Use Python 3.13 or newer with Tk for the desktop. All runtime modules use the Python standard library.

```sh
python -m sweep_home
python -m sweep_home --demo
python -m unittest discover -s tests -v
```

The Docker and local model integration cases are opt-in. Linux CI runs the Docker cases with a pinned image. The local model test requires a running server. Build on each target OS in a clean environment with `python -m pip install -r build-requirements.txt` and `python scripts/build.py --output dist`. The build exercises the packaged demo, volunteer trial and desktop startup. [Mac build instructions](MACOS.md) cover the native toolchain. Linux needs a graphical display or Xvfb.

[OSS Sweep](https://github.com/M-Colley/oss-sweep) supplies the task and proposal format. The MIT-licensed text validators are extracted from [a pinned revision](https://github.com/M-Colley/oss-sweep/tree/acacb224574f2316710cf6e99427354e2bd8deb3) using `python scripts/snapshot_validators.py ../oss-sweep` and formatted with Ruff. See [its license](OSS-SWEEP-LICENSE) and [this project's MIT license](LICENSE).
