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
    args = parser.parse_args()
    if args.demo:
        data = sample_result()
        if sys.stdout is not None:
            print(json.dumps(data, indent=2))
        return 0
    from .desktop import launch

    return launch(args.smoke_gui)


if __name__ == "__main__":
    raise SystemExit(main())
