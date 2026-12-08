import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from logmon import projects
from logmon.gui import app


class _Controller:
    def __init__(self, root):
        self.root = Path(root)
        self.project_dir = None
        self.session_dir = None

    def select_project(self, path):
        self.project_dir = Path(path)

    def new_project(self, name):
        info = projects.create_project(self.root, name)
        self.select_project(info.path)
        return info

    def new_session(self):
        info = projects.create_session(self.project_dir)
        self.session_dir = info.path
        return info


class _MessageBox:
    AcceptRole = "accept"
    ActionRole = "action"
    DestructiveRole = "destructive"
    selected_text = "Start new session"

    def __init__(self, _parent=None):
        self.buttons = {}

    def setWindowTitle(self, _text):
        pass

    def setText(self, _text):
        pass

    def setInformativeText(self, _text):
        pass

    def addButton(self, text, _role):
        button = object()
        self.buttons[text] = button
        return button

    def setEscapeButton(self, _button):
        pass

    def exec(self):
        pass

    def clickedButton(self):
        return self.buttons.get(self.selected_text)

    @staticmethod
    def critical(*_args):
        raise AssertionError("unexpected recovery error")


class StartupRecoveryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.old_project = projects.create_project(self.root, "Old project")
        self.old_session = projects.create_session(self.old_project.path, "Interrupted")
        self.window = SimpleNamespace(
            cfg=SimpleNamespace(out_dir=self.root),
            ctl=_Controller(self.root),
            open_project_session=lambda *_args: None,
            _new_source=lambda: None,
        )

    def tearDown(self):
        self.tmp.cleanup()

    def _show_prompt(self):
        with patch.object(app.QtWidgets, "QMessageBox", _MessageBox):
            app.MainWindow.startup_project_prompt(self.window)

    def test_start_new_session_closes_interrupted_session(self):
        _MessageBox.selected_text = "Start new session"
        self._show_prompt()

        self.assertEqual(projects.session_info(self.old_session.path).state, "ended")
        sessions = projects.list_sessions(self.old_project.path)
        self.assertEqual(len(sessions), 2)
        self.assertEqual(self.window.ctl.project_dir, self.old_project.path)

    def test_start_new_project_closes_interrupted_session(self):
        _MessageBox.selected_text = "Start new project"
        with patch.object(app.QtWidgets, "QMessageBox", _MessageBox), \
                patch.object(app.QtWidgets.QInputDialog, "getText", return_value=("Next project", True)):
            app.MainWindow.startup_project_prompt(self.window)

        self.assertEqual(projects.session_info(self.old_session.path).state, "ended")
        self.assertEqual(projects.project_info(self.window.ctl.project_dir).name, "Next project")
        self.assertEqual(len(projects.list_sessions(self.window.ctl.project_dir)), 1)

    def test_cancelling_new_project_keeps_interrupted_session(self):
        _MessageBox.selected_text = "Start new project"
        with patch.object(app.QtWidgets, "QMessageBox", _MessageBox), \
                patch.object(app.QtWidgets.QInputDialog, "getText", return_value=("", False)):
            app.MainWindow.startup_project_prompt(self.window)

        self.assertEqual(projects.session_info(self.old_session.path).state, "paused")
        self.assertIsNone(self.window.ctl.project_dir)


if __name__ == "__main__":
    unittest.main()
