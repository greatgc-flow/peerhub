"""Compatibility entry point for the packaged launch option probe."""

from peerhub.extensions.launch_probe import main


if __name__ == "__main__":
    raise SystemExit(main())
