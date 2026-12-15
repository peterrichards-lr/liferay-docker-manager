"""The console says what happened, at the default verbosity.

LDM-#2718: a stage that raised an unexpected exception was reported only
through `logging`, which since LDM-#1669 reaches the trace log alone. The
console showed "The error above says which" with nothing above it.

LDM-#2719: a picker filter that matched was applied without a word, so the
redrawn list read as the question being asked again.

Both are asserted on real stdout/stderr (`capsys`), with `UI.*` left
unpatched: a test that patches `UI.error` cannot see whether the line
reaches the console, and that was exactly the defect.
"""

from pathlib import Path
from unittest.mock import patch

import pytest

from ldm_core.pipelines.base import Pipeline, PipelineContext, PipelineStage
from ldm_core.ui import UI


@pytest.fixture(autouse=True)
def _default_verbosity():
    saved = (UI.QUIET_MODE, UI.INFO_MODE, UI.VERBOSE)
    UI.QUIET_MODE, UI.INFO_MODE, UI.VERBOSE = False, False, False
    yield
    UI.QUIET_MODE, UI.INFO_MODE, UI.VERBOSE = saved


class _BoomStage(PipelineStage):
    @property
    def name(self) -> str:
        return "Synchronizing Assets"

    def execute(self, context: PipelineContext) -> None:
        raise OSError("boom")

    def rollback(self, context: PipelineContext) -> None:
        pass


def test_an_unexpected_stage_failure_names_the_stage_and_the_error(capsys):
    result = Pipeline("run", [_BoomStage()]).run(PipelineContext())

    assert result is False
    out = capsys.readouterr()
    console = out.out + out.err
    assert "Synchronizing Assets" in console
    assert "OSError: boom" in console
    # The traceback stays in the trace log, not on the console.
    assert "Traceback" not in console


def _manager():
    from ldm_core.handlers.base import BaseHandler

    manager = BaseHandler.__new__(BaseHandler)
    manager.non_interactive = False
    return manager


def _picker_output(capsys, roots, answers):
    with patch("ldm_core.ui.UI.ask", side_effect=answers):
        with pytest.raises(SystemExit):
            _manager().select_project_interactively(roots=roots)
    out = capsys.readouterr()
    return out.out + out.err


def test_a_filter_that_narrows_the_list_says_so(capsys):
    roots = [
        {"path": Path("/tmp/liferay-commerce"), "version": "2026.q4.0"},
        {"path": Path("/tmp/demo"), "version": "2026.q4.0"},
    ]
    console = _picker_output(capsys, roots, ["r", "q"])

    line = "Showing projects whose name contains 'r' (1 of 2)"
    assert line in console
    # Between the two prompts: after the first list, before the redraw.
    first, rest = console.split("=== Select Project ===", 2)[1:]
    assert line not in first
    assert line in rest.split("[1]")[0]


def test_a_filter_matching_every_project_is_reported_as_not_an_option(capsys):
    roots = [{"path": Path("/tmp/liferay-ai-commerce-accelerator"), "version": "x"}]
    console = _picker_output(capsys, roots, ["r", "q"])

    assert "'r' is not an option, and every project contains it" in console
    # The filter is dropped, so the prompt no longer shows it as current.
    assert "Current:" not in console
