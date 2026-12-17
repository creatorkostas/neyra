"""Nuitka entrypoint: resolve embedded assets before application startup."""
from neyra.bundled import configure_bundled_runtime

if __name__ == "__main__":
    import sys
    if sys.argv[1:] == ["--meeting-runtime"]:
        from neyra.meeting_runtime import main
        main()
        raise SystemExit(0)
    configure_bundled_runtime()
    from neyra.main import main
    main()
