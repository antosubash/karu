"""Command-line entrypoint for Karu."""

import click

from karu import __version__


@click.group(help="Karu full-stack Python web framework CLI.")
@click.version_option(version=__version__, prog_name="karu")
def main() -> None:
    """Root CLI group for Karu commands."""


@main.command()
def info() -> None:
    """Display basic framework information."""
    click.echo(f"karu {__version__}")
