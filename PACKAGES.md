# Review a downloaded work package

A package is one plain OSS Sweep v1 task JSON file. It contains the objective, a pinned public source snapshot and optional issue context. Home generates one unverified proposal. You choose where to save it and whether to return it to the organizer. This flow needs no coordinator account, GitHub token or repository checkout.

## Try a local example

Use Python 3.13 or newer in the Home checkout. Create a synthetic example offline. Eleven items at ten per page should occupy two pages. The supplied function returns one.

```sh
python -m sweep_home.packages sample task.json
```

Inspect the JSON and [start a local model](LOCAL.md). Open **Work package** in the desktop app, select the JSON file and review the limits. Confirm the repository, commit and provider before continuing. Alternatively, run this command with the sample's task ID.

```sh
python -m sweep_home.packages run task.json result.json --provider local --limit 6000 --daily-limit 12000 --task-id 169161ac30aeb65af45a6a5e
```

The local provider uses the existing llama.cpp server at `127.0.0.1:8080`. The built-in sample works offline after model setup. A model may decline the task or produce an invalid edit. For a deterministic example without inference, run `python -m sweep_home --demo`.

## Use a public package

Obtain the task, its expected ID and the [maintainer’s permission permalink](COORDINATOR.md#verify-maintainer-permission) from a trusted organizer. Enter the permalink in **Consent URL** on the desktop or pass `--consent-url` on the command line. Both accept `OSS_SWEEP_HOME_CONSENT` as a default. Home checks GitHub directly before input counting, generation and file export, including retries. Only the exact built-in sample skips GitHub. The checks send the repository and comment identifier to GitHub. File mode cannot observe a coordinator’s local withdrawal or pause. Maintainers should edit or remove the public grant when withdrawing, and operators should update the shared exclusions. Check the original project, source files, issue comments, redistribution permission, attribution and AI contribution policy. Decline packages containing personal data, credentials, private code or suspected vulnerabilities. Task hashes detect changed contents. They cannot establish who supplied the task or whether maintainers agreed to participate.

The organizer can [prepare a snapshot with OSS Sweep](COORDINATOR.md#1-choose-the-project-and-prepare-the-task). Distribute the reviewed JSON and license notices only with permission. The same admission checks apply to downloaded and queued tasks. Home accepts GitHub snapshots under MIT, Apache-2.0, BSD-2-Clause, BSD-3-Clause, ISC, 0BSD or Zlib. It rejects closed issues and hints about disabled, collaborator-only or unrecognized pull request policies. Verify current project settings independently. Keep source context within 64 KiB and compact UTF-8 JSON within 128 KiB. The loader allows 1 MiB including whitespace. Use a file of at most 128 KiB for the Docker verifier.

Use the local command above with your downloaded filename and reviewed task ID. The optional `--task-id` pins the previously inspected snapshot. The desktop app also checks the ID again after confirmation. Neither flow executes downloaded code during generation.

For hosted inference, use the following command only when the project permits sharing with OpenAI. Replace `REVIEWED_ID` with the actual ID. The terminal prompts privately for a dedicated API key. OpenAI receives the objective, source files and issue context when counting input tokens, even if the full reservation later exceeds your limits. Generation can incur API charges.

```sh
python -m sweep_home.packages run task.json result.json --provider openai --task-id REVIEWED_ID --consent-url "https://github.com/OWNER/REPO/issues/123#issuecomment-456"
```

## Charges and recovery

The default caps are 6,000 tokens per package and 12,000 per UTC day. Home reserves the counted input plus 1,800 output tokens before generation. If the last permission check fails before generation, Home cancels the reservation. Retry the package when permission can be verified again. The ledger records reported usage even for invalid edits. Missing or uncertain usage keeps the full reservation for that UTC day. A reported overage halts new reservations. Unresolved or completed tasks remain blocked against repeat generation across restarts. Inspect the provider's records before investigating any unexpected charges.

Local models, hosted calls and team sessions share `budget.sqlite3` in the same profile. The state directory is `%LOCALAPPDATA%\OSS Sweep Home` on Windows and `$XDG_STATE_HOME/oss-sweep-home` on Linux, defaulting to `~/.local/state/oss-sweep-home`. Keep that directory private. Separate devices and profiles have independent budgets and duplicate checks. Organizers should assign each task to one volunteer.

Choose a new result filename. If writing fails after Home saves the proposal in `outbox.sqlite3`, retry the same task with a fresh destination and the local provider. Home validates and exports the pending result without contacting a model. Ignore any incomplete destination from the failed attempt. A crash before the pending record commits may leave a charge without a recoverable proposal. Keep exported files for review because Home removes the pending record after a successful write.

## Return the proposal

Inspect `result.json` before sharing it through the agreed review channel. It contains the task ID, repository, commit, a one-file diff, summary and risks. The validation status remains `not_run`. Send the result to the organizer for independent review. Keep keys, local databases and private correspondence on your PC.

The reviewer uses the original task and [a separately authored regression](VERIFY.md) to record the observed failure and the candidate outcome. The organizer then follows [OSS Sweep's independent review and publication checks](https://github.com/M-Colley/oss-sweep/blob/main/FLEET.md). Home never opens a pull request.
