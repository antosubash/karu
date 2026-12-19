"""Phase 0 smoke tests for the Karu workspace skeleton."""

from click.testing import CliRunner

import karu
from karu.cli import main


def test_version_is_defined() -> None:
    assert isinstance(karu.__version__, str)
    assert "." in karu.__version__


def test_cli_version_option() -> None:
    runner = CliRunner()
    result = runner.invoke(main, ["--version"])

    assert result.exit_code == 0
    assert "karu" in result.output
    assert karu.__version__ in result.output
