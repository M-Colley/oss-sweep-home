# Run an invitation-only pilot

Use one operator-controlled PC and one local SQLite database. The coordinator distributes a bounded public source snapshot to an invited participant. It accepts a single untrusted edit for independent review. It has no publication endpoint, GitHub credential, model or command runner.

## 1. Choose the project and prepare the task

Get maintainer permission to share source and issue context with the pilot. Check the repository and owner contribution policies, AI-use terms, current pull request settings, license, assignments, open work and issue comments. Record the permission reference and expiry. Keep internal review notes private. Exclude private projects, credentials, personal data and suspected vulnerabilities. Every invitee can request any queued project by its repository name.

Use Python 3.13 or newer. Run the following in an environment with [OSS Sweep](https://github.com/M-Colley/oss-sweep) available. Replace the repository, path and objective with one verified problem. For an existing issue, use the prepared task JSON identified by the issue run instead of its inventory manifest.

```sh
python -m oss_sweep prepare OWNER/REPO --kind bugfix --objective "Describe the observed failure and expected result" --file src/example.py --out task.json
python -m oss_sweep issues OWNER/REPO --issue 123 --prepare --skip-assigned --skip-linked-prs
```

Inspect the chosen task and confirm that every included file can be redistributed. Keep its license and attribution notices available to participants. Use an OSS Sweep v1 GitHub snapshot with an exact license identifier, up to 64 KiB of context and 128 KiB of compact UTF-8 JSON. The local input file can contain up to 1 MiB including whitespace. The pilot accepts MIT, Apache-2.0, BSD-2-Clause, BSD-3-Clause, ISC, 0BSD and Zlib. It rejects known disabled, collaborator-only and unrecognized PR policy hints. Hints can be stale or absent. The operator checks live eligibility before admission.

## Verify maintainer permission

Ask a project owner, member or collaborator to post one standalone comment on a public issue in the target repository. Use this exact format with the real project and an explicit, future UTC expiry.

```text
OSS Sweep consent v1 OWNER/REPO volunteer-proposals 2027-01-31T23:59:59Z
```

The `volunteer-proposals` scope allows the pilot to share bounded public snapshots with invited volunteers and their permitted model providers, accept proposed edits and export them for independent review. It grants no publication rights. Check the project's provider restrictions before assigning any work. A project that prohibits hosted inference should decline this pilot until the operator can enforce its restrictions. The publishing coordinator requires separate permission.

Copy the comment permalink from GitHub. Home makes an anonymous HTTPS request to the fixed GitHub API origin. It checks the comment ID, issue and repository URLs, user account type, association, exact permission text and expiry. It pins the evidence URL, numeric account ID and expiry. It rechecks them before queue admission, each initial or repeated assignment, each model or delivery check, submitted proposals including retries, review and export. GitHub outages, rate limits, redirects, changed authorization, missing evidence and expired permission block these operations. The operator should plan for several public API reads per assignment. Keep the system clock synchronized.

To withdraw permission, edit or remove the public grant comment. Notify the operator so they can run `withdraw` immediately. The command retires the old URL locally, cancels unfinished leases and holds all queued work and results. The operator can perform this step while GitHub is offline. Resuming a paused queue never restores a withdrawn grant. A replacement needs a new comment and a new `authorize` command. Check earlier work against the new scope before authorizing. Local commands cannot recall downloaded copies or stop a request already underway.

### Shared exclusions

Set `OSS_SWEEP_POLICY_FILE` to an absolute path on each coordinator and worker using the common policy. Use UTF-8 JSON with a single field and a maximum file size of 1 MiB. A UTF-8 byte order mark is accepted.

```json
{"exclude":["owner/*","other/project"]}
```

Match repository names case-insensitively. A wildcard covers every repository under the exact owner. Home rereads the file at each project check. Replace it atomically. A missing, unreadable or malformed configured file blocks distribution, inference and delivery. Keep this setting in the environment of the running service. An unset variable adds no exclusions. A temporary exclusion holds work. Use `withdraw` for a permanent withdrawal of an existing grant.

## Offer a file assignment

After confirming the requester's project role, record the opt-in link, issue, AI permissions, daily PR ceiling, review requirement and withdrawal process. Verify the task against the pinned upstream commit. Record the task ID and one named volunteer before sending the reviewed JSON file. Keep file assignments out of the team queue. An offline copy cannot be recalled or centrally metered. Recheck the assignment and consent before accepting a result. Compare the returned repository, revision and task ID, review the edit, and follow [the verification instructions](VERIFY.md). The reviewer supplies the regression independently.

When a maintainer withdraws, stop assigning tasks, notify active participants and hold any existing work. A request granting zero PRs stays local. Requests that require human review need a recorded independent verdict before submission. A volunteer or issue author cannot grant repository permissions on behalf of the maintainer.

## 2. Initialize, invite and enqueue

Run these commands from the Home checkout. Use a private state directory outside the checkout. Restrict access to the operator account, including on Windows. Keep the database and backups on local storage. Substitute your own paths, participant pseudonym and verified SPDX identifier.

Run `init` once for a new database. For an existing schema v1 or v2 database, stop the old server and make a private backup. Run `status` with the new coordinator before restarting the service. The first successful transaction upgrades the database to v3 and preserves members, leases, results, pauses and export history. Existing tasks stay on hold until you verify a new grant. Older coordinators reject v3. Upgrade volunteers and the reverse proxy before resuming the service. Restore the backup to roll back and reconcile any subsequent activity separately.

```sh
python -m sweep_home.coordinator --db ../pilot/home.sqlite3 init
python -m sweep_home.coordinator --db ../pilot/home.sqlite3 authorize OWNER/REPO "https://github.com/OWNER/REPO/issues/123#issuecomment-456"
python -m sweep_home.coordinator --db ../pilot/home.sqlite3 invite worker-01
python -m sweep_home.coordinator --db ../pilot/home.sqlite3 enqueue task.json --consent --license MIT
python -m sweep_home.coordinator --db ../pilot/home.sqlite3 serve --port 8765
```

The `--consent` checkbox records the operator’s review of this task. It cannot replace a maintainer grant. Create one invitation per participant. The command displays a 256-bit bearer key once. Give the key, public HTTPS root URL and repository name to that person privately. Keep keys out of shell arguments, URLs, screenshots and logs. Only the SHA-256 digest is stored. Revoke a lost key before reissuing the same name.

```sh
python -m sweep_home.coordinator --db ../pilot/home.sqlite3 revoke worker-01
```

Revocation blocks further calls and releases unfinished assignments immediately. Accepted work remains available for review. Keep a stable pseudonym for each person. Reissuing a key for the same case-insensitive name preserves that person's task exclusions.

### Monitor the queue and pause a project

Run these commands from a second terminal. Pause a project for temporary holds. Run `withdraw` for a revoked grant.

```sh
python -m sweep_home.coordinator --db ../pilot/home.sqlite3 status
python -m sweep_home.coordinator --db ../pilot/home.sqlite3 pause OWNER/REPO
python -m sweep_home.coordinator --db ../pilot/home.sqlite3 withdraw OWNER/REPO
```

`status` returns JSON counts without credentials, names or source. `members` counts active invitations. `queued`, `leased` and `awaiting_export` count unpaused work. Expired unfinished leases return to `queued`. Eligibility can vary by participant. `paused_repositories` and `paused_tasks` include local pauses, exclusions, expired grants and missing grants on queued projects. This local summary does not poll GitHub. Live verification can hold more work. `submitted` equals `pending` plus `approved` plus `rejected` across all projects, including held results. A proposal remains pending until an operator records a verdict.

A pause persists across restarts. It blocks enqueue, claims, new submissions, verdicts and every export for that repository, including `--all`. A paused claim returns `{"task":null}`. Existing lease deadlines still apply. An active lease can be released. A submission under an active lease receives HTTP 503 during the pause. The client can retry the identical saved result after resumption until expiry. Retries of previously accepted results also wait for permission. Notify active participants and hold any earlier exports separately. A pause cannot recall files, stop an inference already underway or revoke a downloaded copy.

Recheck consent and all queued work before running `python -m sweep_home.coordinator --db ../pilot/home.sqlite3 resume OWNER/REPO`. Keep a withdrawn project paused.

## 3. Expose four HTTPS paths

The service binds only to `127.0.0.1:8765`. Keep it behind a trusted TLS reverse proxy on that same machine. Provide participants with a valid HTTPS origin. Configure the proxy to accept only POST requests to `/claim`, `/check`, `/release` and `/submit`. Forward the original `Authorization`, `X-Sweep-Consent` and `Content-Type` headers and set the upstream `Host` to exactly `127.0.0.1:8765`, including the selected port. Reject browser origins. Disable request and payload logging, caching and redirects. Buffer requests, cap the body at 256 KiB, rate-limit clients, set timeouts and forward a single accurate `Content-Length`. The service handles one request at a time and rejects chunked and compressed bodies.

Use UTF-8 JSON with `Content-Type: application/json` and `Authorization: Bearer <key>`. The client sends `{"repository":"OWNER/REPO"}` to `/claim` with `X-Sweep-Consent: 1`. Legacy clients without this header receive HTTP 426. This version marker does not authenticate a worker. A successful response contains `task` and an opaque `lease`, or `{"task":null}` when no task is available. Each participant holds one active lease for 60 minutes. Repeating a claim for that repository returns the same assignment without extending it. Restarting the service preserves the deadline. Keep the system clock synchronized.

Before input counting and generation, the client sends `{"lease":"...","task_id":"...","action":"model"}` to `/check`. The client checks again with `"action":"delivery"` before transmitting a saved proposal. Only `{"allowed":true}` allows the next step. The server independently checks every submission, including those from old clients. Active holds return HTTP 503. Invalidated leases return HTTP 409.

Return an unfinished lease with `{"lease":"...","reason":"seen"}` at `/release`. A successful release returns `{"released":true}` and makes the task available to other eligible participants. Choose the reason from this table.

| Reason | Next assignment to the same participant |
| --- | --- |
| `seen` | Permanently skip this task. Use this for an existing local reservation or charge. |
| `budget` | Skip this task until the next UTC midnight. |
| `stop` | Allow immediate reassignment, including to the same participant. |

An expired, foreign, submitted or previously released lease receives HTTP 409. Invalid reasons receive HTTP 400. A release changes queue eligibility only. It never refunds a token reservation.

Submit `{"lease":"...","result":{...}}` to `/submit`. The coordinator checks the task ID, repository, base commit and proposed change. A result can contain at most 128 KiB of compact UTF-8 JSON. A successful response is `{"accepted":true}`. A retry with the same key, lease and result returns the same response after lease expiry while project permission remains active. A changed result, foreign lease or expired unfinished assignment receives HTTP 409. Discard stale work. A revoked or invalid key receives HTTP 401. For a transient service failure retry the identical submission. Never send another participant's key.

## 4. Export and independently verify

In a second terminal, choose a new destination for each export.

```sh
python -m sweep_home.coordinator --db ../pilot/home.sqlite3 export ../pilot/review-001
python -m oss_sweep import-result ../pilot/review-001/TASK_ID/task.json --result ../pilot/review-001/TASK_ID/proposal.json
```

Replace `TASK_ID` with the exported directory name. Each task directory contains the source task, the complete `result.json`, its extracted `proposal.json` and private `review.json` metadata. This metadata records the participant pseudonym and Unix timestamps for consent and submission. Export marks the handoff only after all writes succeed. Ignore a partially written directory after a failure and retry with a fresh path. Add `--all` to recover previously exported results. Reconcile repeat exports by task ID.

## 5. Record an independent verdict

Treat all result text as untrusted. Give a second person the exported `task.json` and `result.json` without changing the bytes. The reviewer inspects the diff, writes an independent regression and follows [the verification instructions](VERIFY.md) on a separate review machine. From the task folder, save the successful verifier output as UTF-8 JSON.

```sh
python -m sweep_home.verify task.json result.json reviewer.py > report.json
```

Obtain the verdict, original report and exact regression file directly from the reviewer through a trusted channel. Confirm that the reviewer and contributor are different people. The coordinator compares pseudonyms case-insensitively. Reports are unsigned. The operator must establish the reviewer's identity and confirm that the reviewer actually ran the test. The coordinator checks the pinned image reference, distinct markers, expected failure before the edit, success afterwards, container cleanup and SHA-256 digests of both exported files, both source snapshots and the reviewer script. It reads the evidence without executing the script. Keep the original script with the private review records.

Record one final verdict per exported task. Use the first command for an approved proposal or the second for a rejected proposal. Replace `TASK_ID` and the reviewer pseudonym. The coordinator refuses to overwrite a verdict.

```sh
python -m sweep_home.coordinator --db ../pilot/home.sqlite3 review TASK_ID --reviewer reviewer-02 --verdict approved --report report.json --regression reviewer.py
python -m sweep_home.coordinator --db ../pilot/home.sqlite3 review TASK_ID --reviewer reviewer-02 --verdict rejected
```

Run `python -m sweep_home.coordinator --db ../pilot/home.sqlite3 export ../pilot/audit-001 --all` to obtain updated records. The new `review.json` contains the state, reviewer and review timestamp. Approved records also include `report.json` and its SHA-256 digest. The original export remains unchanged.

Import performs local checks. Reproduce the failure at the pinned base, prepare the candidate in an isolated checkout, then have a second person independently verify the committed patch. Collect matching Linux and Windows evidence. Follow the [OSS Sweep review and publication checks](https://github.com/M-Colley/oss-sweep/blob/main/FLEET.md) with a fresh reviewer verdict, separate evidence and the shared project limit. A Home verdict records a local review. Publication remains a separate operator decision.

Run `python -m unittest tests.test_coordinator tests.test_admin -v` for temporary loopback requests, database upgrade and verdict checks using synthetic tasks and simulated Docker responses.
