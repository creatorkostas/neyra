"""Nuitka entrypoint: resolve embedded assets before application startup."""
from neyra.bundled import configure_bundled_runtime

if __name__ == "__main__":
    import os
    import sys
    # A windowed build has no console, and download progress bars write to it.
    for stream in ("stdout", "stderr"):
        if getattr(sys, stream) is None:
            setattr(sys, stream, open(os.devnull, "w", encoding="utf-8"))
    if sys.argv[1:] == ["--meeting-runtime"]:
        from neyra.meeting_runtime import main
        main()
        raise SystemExit(0)
    configure_bundled_runtime()
    from neyra.main import main
    main()
