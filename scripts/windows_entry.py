"""PyInstaller entry point (absolute import also works inside the frozen executable)."""

from ovgme_builder.desktop import main

if __name__ == "__main__":
    raise SystemExit(main())
