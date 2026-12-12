import sys
from bridge.gui import main

if __name__ == '__main__':
    if '--install-grade-browser' in sys.argv:
        from playwright.__main__ import main as playwright_main
        sys.argv = ['playwright', 'install', 'chromium']
        sys.exit(playwright_main())
    code=main()
    if code==73:
        import os
        os.environ['PYINSTALLER_RESET_ENVIRONMENT']='1'
        arguments=[sys.executable,*sys.argv[1:]] if getattr(sys,'frozen',False) else [sys.executable,__file__,*sys.argv[1:]]
        os.execv(sys.executable,arguments)
    sys.exit(code)
