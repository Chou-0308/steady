"""Steady 맥 앱 시작점 (PyInstaller가 이 파일로 앱을 만든다)."""
import sys

if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--selftest":
        from steady.selftest import run
        sys.exit(run(sys.argv[2]))
    from steady.gui import main
    sys.exit(main())
