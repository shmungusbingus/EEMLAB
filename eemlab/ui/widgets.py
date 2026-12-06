from pathlib import Path

from PySide6.QtWidgets import QFileDialog, QMenu, QPushButton, QToolButton


def button(layout, label, action):
    button = QPushButton(label)
    button.clicked.connect(lambda: action())
    layout.addWidget(button)


def menu_button(layout, label, actions):
    button = QToolButton()
    button.setText(label)
    button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
    menu = QMenu(button)
    for title, action in actions.items():
        menu.addAction(title, action)
    button.setMenu(menu)
    layout.addWidget(button)


def save_path(parent, title: str, suffix: str) -> Path | None:
    file, _ = QFileDialog.getSaveFileName(parent, title, filter=f"{suffix.upper()} (*.{suffix})")
    path = Path(file) if file else None
    return path.with_suffix(f".{suffix}") if path and not path.suffix else path


def open_path(parent, title: str, suffix: str) -> Path | None:
    file, _ = QFileDialog.getOpenFileName(parent, title, filter=f"{suffix.upper()} (*.{suffix})")
    return Path(file) if file else None
