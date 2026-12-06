import os
import sys
import traceback
from pathlib import Path


def start(root):
    if sys.argv[1:] != ["--check-startup"]:
        from eemlab.cli.commands import main

        return main(["--project", str(root), "gui"])

    from PySide6.QtWidgets import QApplication

    from eemlab.storage.project import Project
    from eemlab.ui.main_window import MainWindow

    app = QApplication([])
    project = Project(root)
    try:
        window = MainWindow(project)
        window.show()
        app.processEvents()
        if not window.isVisible() or window.selector.tree.topLevelItemCount() != 0:
            raise RuntimeError("The test project must open with an empty measurement list")
        window.close()
        app.processEvents()
        return 0
    finally:
        project.close()


if __name__ == "__main__":
    directory = Path(os.environ["LOCALAPPDATA"]) / "EEM Lab"
    directory.mkdir(parents=True, exist_ok=True)
    if sys.stderr is None:
        sys.stderr = (directory / "startup.log").open("a", encoding="utf-8", buffering=1)
    if sys.stdout is None:
        sys.stdout = sys.stderr
    try:
        status = start(directory / "eem-project")
    except Exception:
        traceback.print_exc()
        status = 1
    raise SystemExit(status)
