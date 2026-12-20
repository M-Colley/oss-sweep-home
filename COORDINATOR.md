# Run an invitation-only pilot

Use one operator-controlled PC and one local SQLite database. The coordinator distributes a bounded public source snapshot to an invited participant. It accepts a single untrusted edit for independent review. It has no publication endpoint, GitHub credential, model or command runner.

## 1. Choose the project and prepare the task

Get maintainer permission to share source and issue context with the pilot. Check the repository and owner contribution policies, AI-use terms, current pull request settings, license, assignments, open work and issue comments. Record the scope and permission reference privately. Exclude private projects, credentials, personal data and suspected vulnerabilities. Every invitee can request any queued project by its repository name.

Use Python 3.13 or newer. Run the following in an environment with [OSS Sweep](https://github.com/M-Colley/oss-sweep) available. Replace the repository, path and objective with one verified problem. For an existing issue, use the prepared task JSON identified by the issue run instead of its inventory manifest.

```sh
python -m oss_sweep prepare OWNER/REPO --kind bugfix --objective "Describe the observed failure and expected result" --file src/example.py --out task.json
python -m oss_sweep issues OWNER/REPO --issue 123 --prepare --skip-assigned --skip-linked-prs
```

Inspect the chosen task and confirm that every included file can be redistributed. Keep its license and attribution notices available to participants. Use an OSS Sweep v1 GitHub snapshot with an exact license identifier, up to 64 KiB of context and 128 KiB of compact UTF-8 JSON. The local input file can contain up to 1 MiB including whitespace. The pilot accepts MIT, Apache-2.0, BSD-2-Clause, BSD-3-Clause, ISC, 0BSD and Zlib. It rejects known disabled, collaborator-only and unrecognized PR policy hints. Hints can be stale or absent. The operator checks live eligibility before admission.

## Offer a file assignment

After confirming the requester's project role, record the opt-in link, issue, AI permissions, daily PR ceiling, review requirement and withdrawal process. Verify the task against the pinned upstream commit. Record the task ID and one named volunteer before sending the reviewed JSON file. Keep file assignments out of the team queue. An offline copy cannot be recalled or centrally metered. Recheck the assignment and consent before accepting a result. Compare the returned repository, revision and task ID, review the edit, and follow [the verification instructions](VERIFY.md). The reviewer supplies the regression independently.

When a maintainer withdraws, stop assigning tasks, notify active participants and hold any existing work. A request granting zero PRs stays local. Requests that require human review need a recorded independent verdict before submission. A volunteer or issue author cannot grant repository permissions on behalf of the maintainer.

## 2. Initialize, invite and enqueue

Run these commands from the Home checkout. Use a private state directory outside the checkout. Restrict access to the operator account, including on Windows. Keep the database and backups on local storage. Substitute your own paths, participant pseudonym and verified SPDX identifier.

```sh
python -m sweep_home.coordinator --db ../pilot/home.sqlite3 init
python -m sweep_home.coordinator --db ../pilot/home.sqlite3 invite worker-01
python -m sweep_home.coordinator --db ../pilot/home.sqlite3 enqueue task.json --consent --license MIT
python -m sweep_home.coordinator --db ../pilot/home.sqlite3 serve --port 8765
```

Create one invitation per participant. The command displays a 256-bit bearer key once. Give the key, public HTTPS root URL and repository name to that person privately. Keep keys out of shell arguments, URLs, screenshots and logs. Only the SHA-256 digest is stored. Revoke a lost key before reissuing the same name.

```sh
python -m sweep_home.coordinator --db ../pilot/home.sqlite3 revoke worker-01
```

Revocation blocks further calls and releases unfinished assignments immediately. Accepted work remains available for review. For a project withdrawal, stop service and remove public proxy access. Restart only with eligible work in a fresh database. A participant can retain an already downloaded copy.

## 3. Expose two HTTPS paths

The service binds only to `127.0.0.1:8765`. Keep it behind a trusted TLS reverse proxy on that same machine. Provide participants with a valid HTTPS origin. Configure the proxy to accept only POST requests to `/claim` and `/submit`. Forward the original `Authorization` and `Content-Type` headers and set the upstream `Host` to exactly `127.0.0.1:8765`, including the selected port. Reject browser origins. Disable request and payload logging, caching and redirects. Buffer requests, cap the body at 256 KiB, rate-limit clients, set timeouts and forward a single accurate `Content-Length`. The service handles one request at a time and rejects chunked and compressed bodies.

Use UTF-8 JSON with `Content-Type: application/json` and `Authorization: Bearer <key>`. The client sends `{"repository":"OWNER/REPO"}` to `/claim`. A successful response contains `task` and an opaque `lease`, or `{"task":null}` when no task is available. Each participant holds one active lease for 60 minutes. Repeating a claim for that repository returns the same assignment without extending it. Restarting the service preserves the deadline. Keep the system clock synchronized.

Submit `{"lease":"...","result":{...}}` to `/submit`. The coordinator checks the task ID, repository, base commit and proposed change. A result can contain at most 128 KiB of compact UTF-8 JSON. A successful response is `{"accepted":true}`. A retry with the same key, lease and result returns the same response even after expiry. A changed result, foreign lease or expired unfinished assignment receives HTTP 409. Discard stale work. A revoked or invalid key receives HTTP 401. For a transient service failure retry the identical submission. Never send another participant's key.

## 4. Export and independently verify

In a second terminal, choose a new destination for each export.

```sh
python -m sweep_home.coordinator --db ../pilot/home.sqlite3 export ../pilot/review-001
python -m oss_sweep import-result ../pilot/review-001/TASK_ID/task.json --result ../pilot/review-001/TASK_ID/proposal.json
```

Replace `TASK_ID` with the exported directory name. Each task directory contains the source task, the complete `result.json`, its extracted `proposal.json` and private `review.json` metadata. This metadata records the participant pseudonym and Unix timestamps for consent and submission. Export marks the handoff only after all writes succeed. Ignore a partially written directory after a failure and retry with a fresh path. Add `--all` to recover previously exported results. Reconcile repeat exports by task ID.

Import performs local checks. Treat all result text as untrusted. Keep the proposal author and reviewer separate. Reproduce the failure at the pinned base, prepare the candidate in an isolated checkout, then have a second person independently verify the committed patch. Collect matching Linux and Windows evidence. Follow the [OSS Sweep review and publication checks](https://github.com/M-Colley/oss-sweep/blob/main/FLEET.md) with a fresh reviewer verdict, separate evidence and the shared project limit. The private Home metadata cannot serve as a reviewer verdict.

Run `python -m unittest discover -s tests -p "test_coordinator.py" -v` for a temporary loopback exercise with a synthetic task and no external services.
