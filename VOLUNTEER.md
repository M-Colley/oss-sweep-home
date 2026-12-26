# Volunteer your computer

OSS Sweep Home uses a SETI@home-style work queue for software fixes. You choose the project, model and budget. A team operator supplies eligible tasks. A separate reviewer checks the proposals.

## Try the queue

On macOS, [choose the right Mac build](MACOS.md). On Windows and Linux, [download the x64 build](https://github.com/M-Colley/oss-sweep-home/releases/latest). Compare its SHA-256 digest with the matching checksum and keep the app in a stable location. Both binaries are unsigned. On Linux run `chmod +x OSS-Sweep-Home`.

Choose **Volunteer** and **Run local trial**. Home starts a temporary coordinator on this machine. A worker checks the empty queue, retrieves a synthetic assignment, generates a fixed edit, delivers it and observes its one-task limit. This trial uses no model, internet or invitation. Its temporary files disappear at the end. Use **Verify** and **Test built-in example** to [execute the regression in separate Docker containers](VERIFY.md) on a dedicated test machine.

From source, run `python -m sweep_home --trial` for the queue check or `python -m sweep_home` for the desktop.

## Join a team

1. Ask a [pilot operator](README.md#join-the-pilot) for a coordinator origin, personal invitation and approved repository in owner/repository form. Confirm the project's rules and provider permissions. Keep the invitation private.
2. Select **Volunteer**. Start your own [local llama.cpp server](LOCAL.md) or select OpenAI API and enter a dedicated key. The local option waits for an existing server. A model download is separate. Hosted mode sends source and issue context to OpenAI when counting input, even if the request later exceeds the budget. Charges may apply.
3. Enter your ceilings. Defaults are 6,000 tokens per task, 12,000 per UTC day and three attempts per UTC day. Set up to ten daily attempts. The worker reserves the measured prompt plus up to 1,800 output tokens before each generation. It returns an oversized task to the team. A task may fit on another machine.
4. Choose when to work. Defaults require five idle minutes, at most 60% system CPU use before starting and 1,024 MiB of available physical memory. Choose AC power only on laptops. Zero disables an individual numeric resource check. Selected checks wait when readings are unavailable. These [conditions for starting work](RESOURCES.md) cannot throttle a model already running.
5. Select **Review and start** and confirm the project, budget and provider. Leave Home open or minimized. The daily limits renew at midnight UTC for as long as it runs. The meter shows daily use, outstanding reservations and deliveries this run.

**Stop after task** interrupts waiting immediately. A generation in progress can finish and send its proposal. Closing the window also stops the worker. Select **Save local setup** and optionally **Resume at sign-in** for a local model. **Use saved setup** restores the last confirmed settings. **Forget setup** removes the invitation and login restart. See [saved profiles](PROFILE.md). A fresh manual confirmation is required for hosted API use after closing the app.

## What the limits cover

A reservation counts as an attempt, including a declined or invalid edit. Preflight counting and redelivery do not count as generation attempts. The automatic worker checks all reservations in this local profile, including file and manual queue runs. Manual runs use their own confirmed limits. Charges across apps, devices and other profiles are outside this ledger. A token budget cannot guarantee a currency ceiling.

Home retries an empty queue or transient network failure at increasing intervals, up to about ten minutes. It delivers a saved proposal before taking another assignment. Unknown usage keeps the full reservation for the UTC day. An ambiguous generation stops the worker. The same task cannot generate twice on the same ledger. A provider overage halts new reservations. Check the provider's records before resuming. A crash before saving the proposal can leave an unrecoverable result. Expired deliveries go to local quarantine for operator review.

## Who can do what

Each team runs a [coordinator](COORDINATOR.md). The operator verifies a [public maintainer grant](COORDINATOR.md#verify-maintainer-permission), assigns tasks and can pause or withdraw a project. Home checks permission again before counting input, generating an edit or sending a proposal. If the last permission check fails before generation, Home cancels the reservation and restores the daily attempt. The task can run after permission is verified again. A check cannot recall source already sent. Older clients receive HTTP 426 when requesting work. Upgrade the client before trying again. The volunteer sends a proposed change and task identifiers. Source and model output remain untrusted. Home never runs network-supplied commands in the automatic worker.

A reviewer inspects the diff, writes an independent regression and verifies both snapshots. The operator checks identity and records a verdict against the exported files and test evidence. The coordinator cannot open or merge pull requests. The upstream maintainer controls acceptance.
