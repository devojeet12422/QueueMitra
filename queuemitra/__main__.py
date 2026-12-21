"""Allow ``python3 -m queuemitra`` as a shortcut for the CLI demo."""

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
