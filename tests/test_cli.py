import os
import sys
import unittest
from unittest.mock import patch

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCE_ROOT = os.path.join(PROJECT_ROOT, "dot")
if SOURCE_ROOT not in sys.path:
    sys.path.insert(0, SOURCE_ROOT)

import cli


class CliPathTests(unittest.TestCase):
    def test_gui_and_settings_use_the_cli_installation_directory(self):
        with patch.object(cli.subprocess, "run") as run:
            cli.start_gui()
            self.assertEqual(
                run.call_args.args[0][1],
                os.path.join(SOURCE_ROOT, "main.py"),
            )

            cli.open_settings()
            self.assertEqual(
                run.call_args.args[0][1],
                os.path.join(SOURCE_ROOT, "show_window.py"),
            )

    def test_web_panel_uses_the_cli_installation_directory(self):
        with patch.object(cli, "_flask_installed", return_value=True), \
             patch.object(cli.threading, "Thread"), \
             patch.object(cli.subprocess, "run") as run:
            cli.start_web()

        self.assertEqual(
            run.call_args.args[0][1],
            os.path.join(SOURCE_ROOT, "web", "app.py"),
        )


if __name__ == "__main__":
    unittest.main()
