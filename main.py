"""Entry point for STORM (`python main.py`): launches the web application."""
import sys


def main(argv=None) -> int:
    from webapp.__main__ import main as webapp_main
    return webapp_main(argv)


if __name__ == "__main__":
    sys.exit(main())
