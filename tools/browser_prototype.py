"""Run only the owned localhost browser compatibility fixture."""
import asyncio
import json
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from bridge.web_browser.prototype import self_test
if __name__=='__main__': print(json.dumps(asyncio.run(self_test())))
