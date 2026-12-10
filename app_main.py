"""Steady 맥 앱 시작점 (PyInstaller가 이 파일로 앱을 만든다)."""
import sys

from steady.gui import main

if __name__ == "__main__":
    sys.exit(main())
