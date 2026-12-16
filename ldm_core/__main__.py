"""`python -m ldm_core`: how the self-contained build starts LDM (LDM-#2714).

The macOS/Linux launcher runs `<install>/python/bin/python3 -I -m ldm_core`.
The exit status is main()'s, as the `ldm` console script and the shiv
zipapp's `ldm_core.cli:main` entry point give it.
"""

import sys

from ldm_core.cli import main

sys.exit(main())
