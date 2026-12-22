#!/usr/bin/env python3
# <swiftbar.hideAbout>true</swiftbar.hideAbout>
# <swiftbar.hideRunInTerminal>true</swiftbar.hideRunInTerminal>
# <swiftbar.hideLastUpdated>true</swiftbar.hideLastUpdated>
# <swiftbar.hideDisablePlugin>true</swiftbar.hideDisablePlugin>
# <swiftbar.hideSwiftBar>true</swiftbar.hideSwiftBar>
# <swiftbar.runInBash>false</swiftbar.runInBash>

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / ".lib"))
from caiyun import indoor_summary, main

if __name__ == "__main__":
    main(argos=False, indoor=indoor_summary())
