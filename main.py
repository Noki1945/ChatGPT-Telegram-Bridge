import sys
from bridge.gui import main

if __name__ == '__main__':
    if '--install-grade-browser' in sys.argv:
        from playwright.__main__ import main as playwright_main
        sys.argv = ['playwright', 'install', 'chromium']
        sys.exit(playwright_main())
    sys.exit(main())
