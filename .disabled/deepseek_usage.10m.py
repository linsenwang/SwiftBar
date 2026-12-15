#!/usr/bin/env python3
# <swiftbar.hideAbout>true</swiftbar.hideAbout>
# <swiftbar.hideRunInTerminal>true</swiftbar.hideRunInTerminal>
# <swiftbar.hideLastUpdated>true</swiftbar.hideLastUpdated>
# <swiftbar.hideDisablePlugin>true</swiftbar.hideDisablePlugin>
# <swiftbar.hideSwiftBar>true</swiftbar.hideSwiftBar>
# <swiftbar.runInBash>false</swiftbar.runInBash>

import sys
from pathlib import Path

base = Path(__file__).resolve().parent
if base.name in (".disabled", ".archive", ".argos"):
    base = base.parent
sys.path.insert(0, str(base / ".lib"))
from balances import main

if __name__ == "__main__":
    main(argos=False)
