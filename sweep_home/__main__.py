"""Desktop entry point. The demo never opens a network connection."""

import argparse
import json
import sys

from .protocol import sample_result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    flags = parser.add_mutually_exclusive_group()
    flags.add_argument("--demo", action="store_true", help="Generate a synthetic proposal offline")
    flags.add_argument("--smoke-gui", action="store_true", help=argparse.SUPPRESS)
    flags.add_argument(
        "--resume", action="store_true", help="Resume a saved local worker with sign-in enabled"
    )
    flags.add_argument(
        "--trial", action="store_true", help="Exercise a temporary loopback queue without a model"
    )
    args = parser.parse_args()
    if args.trial:
        from .trial import run_trial

        trial = run_trial()
        if sys.stdout is not None:
            print(json.dumps(trial))
        return 0
    if args.demo:
        data = sample_result()
        if sys.stdout is not None:
            print(json.dumps(data, indent=2))
        return 0
    from .desktop import launch

    return launch(args.smoke_gui, resume=args.resume)


if __name__ == "__main__":
    raise SystemExit(main())
