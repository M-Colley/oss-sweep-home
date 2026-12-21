# OSS Sweep Home for Mac

Open **Apple menu > About This Mac**. Match the chip or processor to a file on the [release page](https://github.com/M-Colley/oss-sweep-home/releases/latest).

| Your Mac | Download |
| --- | --- |
| Apple silicon, including the M series | `OSS-Sweep-Home-macos-arm64.zip` |
| Intel processor | `OSS-Sweep-Home-macos-x86_64.zip` |

Download the matching `.zip.sha256` file into the same folder. In Terminal, run the matching command from that folder.

```sh
shasum -a 256 -c OSS-Sweep-Home-macos-arm64.zip.sha256
shasum -a 256 -c OSS-Sweep-Home-macos-x86_64.zip.sha256
```

Check for `OK` before extracting the ZIP in Finder. Move **OSS Sweep Home.app** to Applications before launching it. The ZIP preserves the app's internal links. Keep the entire app together.

The application has an ad hoc signature. It lacks an Apple Developer ID signature and Apple notarization. [Apple's Gatekeeper](https://support.apple.com/en-us/102445) may block the downloaded application. Keep your security settings in place. The source option below also runs the desktop client.

## Try it

Choose **Volunteer** and **Run local trial**. The app creates an isolated queue, delivers one practice proposal and checks the daily stop. This trial uses a fixed edit. It needs no external service, Docker or model.

For ongoing work, [choose a project](VOLUNTEER.md) and obtain a private invitation. Select a [local model](LOCAL.md) or enter your own OpenAI API key. Hosted mode sends the supplied issue and source to OpenAI and can incur charges. The local model runs separately. Home waits for its server on the loopback address.

[Resource checks](RESOURCES.md) use the active Mac desktop, CPU counters, available memory and power source. [Saved local profiles](PROFILE.md) use Keychain. Sign-in restart is optional. Leave the app in its chosen location after enabling restart. Use **Forget setup** before moving it or removing the app. A new profile stores usage and unsent proposals in `~/Library/Application Support/OSS Sweep Home`. Earlier source users with an existing ledger keep their previous state directory.

The [verification workflow](VERIFY.md) requires a local Docker engine. Its evidence describes execution inside Linux containers. Native Mac tests for a particular project still require that project's macOS test environment.

## Run from source

Download the source ZIP for the same release. Extract it and open Terminal in its top-level folder. Use a current [Python.org macOS installer](https://www.python.org/downloads/macos/) with Python 3.13 or newer and Tk.

```sh
python3 -m sweep_home --trial
python3 -m sweep_home
```

## Build locally

Use native Python for the target chip and install the Xcode command line tools. The build uses Swift and AppKit for the icon. It creates a Finder application, verifies the extracted archive and runs the demo, queue trial and GUI checks.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install --only-binary=:all: -r build-requirements.txt
.venv/bin/python -m unittest discover -s tests
.venv/bin/python scripts/build.py --output dist
```
