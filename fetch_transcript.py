#!/usr/bin/env python3
from __future__ import annotations

import sys

from summarise_skill import fetch_transcript as _impl

if __name__ == "__main__":
    raise SystemExit(_impl.main())

sys.modules[__name__] = _impl
