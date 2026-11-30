import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from vinyl_labels import cli, config


class WorkflowCliTests(unittest.TestCase):
    def test_workflow_runs_stages_in_order(self):
        calls = []

        def fake_run(command, arguments=()):
            calls.append((command, list(arguments)))
            return 0

        with patch.object(cli, "run", side_effect=fake_run):
            status = cli.run_workflow([
                "--steps", "fetch,beatport,bandcamp,spotify,analyze,render",
                "--limit", "4", "--pace", "0",
            ])

        self.assertEqual(status, 0)
        self.assertEqual(
            [command for command, _arguments in calls],
            ["fetch", "beatport", "bandcamp", "spotify", "analyze", "render"],
        )
        self.assertEqual(calls[1][1], ["4"])
        self.assertEqual(calls[4][1], ["4", "--pace", "0.0"])

    def test_workflow_stops_at_first_failed_stage(self):
        with patch.object(cli, "run", side_effect=[0, 3]) as run:
            status = cli.run_workflow([
                "--steps", "fetch,spotify,analyze,beatport,render",
                "--skip-spotify", "--skip-analyze",
            ])

        self.assertEqual(status, 3)
        self.assertEqual([call.args[0] for call in run.call_args_list], ["fetch", "beatport"])

    def test_workflow_can_pause_for_editor_then_render_and_dry_run_print(self):
        with patch.object(cli, "run", return_value=0) as run:
            status = cli.run_workflow(["--steps", "print-test,edit,render", "--all"])

        self.assertEqual(status, 0)
        self.assertEqual(
            [call.args for call in run.call_args_list],
            [("edit", ["--finish-review"]), ("render", ["--all"]), ("print", ["--test"])],
        )

    def test_workflow_configuration_and_cli_override(self):
        with (
            patch("vinyl_labels.config.WORKFLOW_STAGES", ("bandcamp",)),
            patch.object(cli, "run", return_value=0) as run,
        ):
            self.assertEqual(cli.run_workflow([]), 0)
            self.assertEqual(cli.run_workflow(["--steps", "render"]), 0)
        self.assertEqual([call.args[0] for call in run.call_args_list], ["bandcamp", "render"])

    def test_json_preferences_override_only_present_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            self.assertEqual(config.load_settings(path)["label_visual"], "discogs_qr")
            path.write_text(
                '{"_comments": {"show_styles": "Hide release styles."},'
                ' "label_visual": "artwork", "show_styles": false}',
                encoding="utf-8",
            )
            settings = config.load_settings(path)

        self.assertEqual(settings["label_visual"], "artwork")
        self.assertIs(settings["show_styles"], False)
        self.assertIn("render", settings["workflow_stages"])
        self.assertNotIn("_comments", settings)

    def test_json_preferences_reject_string_boolean(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text('{"show_styles": "false"}', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "config.json: show_styles must be true or false"):
                config.load_settings(path)

    def test_workflow_rejects_non_positive_limit(self):
        with (
            self.assertRaises(SystemExit) as raised,
            contextlib.redirect_stderr(io.StringIO()),
        ):
            cli.run_workflow(["--limit", "0"])

        self.assertEqual(raised.exception.code, 2)

    def test_check_runs_lint_and_tests(self):
        with patch.object(
            cli.subprocess,
            "run",
            side_effect=[SimpleNamespace(returncode=0), SimpleNamespace(returncode=0)],
        ) as run:
            status = cli.main(["check"])

        self.assertEqual(status, 0)
        self.assertEqual(run.call_count, 2)
        self.assertIn("ruff", run.call_args_list[0].args[0])
        self.assertIn("unittest", run.call_args_list[1].args[0])


if __name__ == "__main__":
    unittest.main()
