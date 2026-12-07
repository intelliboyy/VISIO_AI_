"""Entry point of the packaged Windows backend (`visio-backend.exe`, built by packaging/visio-backend.spec)."""
import multiprocessing
import sys

if __name__ == "__main__":
    multiprocessing.freeze_support()
    from app.desktop import main
    sys.exit(main())
