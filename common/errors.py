"""One family of errors for everything Harvest can get wrong on purpose.

Tools raise these; the MCP server turns any exception into a readable
{"error": ...} result for the model; the command-line scripts catch
HarvestError and print one plain line instead of a traceback (scripts/_cli.py).

Rule of thumb: raise a HarvestError when the person running Harvest can fix it
(a missing file, a missing key, a full disk, a spend cap). Let real bugs raise
whatever Python raises, so the traceback shows where.
"""


class HarvestError(RuntimeError):
    """Base class: something the person running Harvest can fix."""


class ArchiveError(HarvestError):
    """The MyChatArchive archive.db can't be opened or read as expected."""


class StoreError(HarvestError):
    """A Harvest-owned file (distillations, staging, ledgers) is missing or unsafe."""


class ConfigError(HarvestError):
    """A setting, key or path in config.py / .env is missing or wrong."""


class ImporterError(HarvestError):
    """MyChatArchive's own importer is missing, failed, or said something unexpected."""


class ExportFormatError(HarvestError):
    """An export file isn't a ChatGPT or Claude export we recognize."""


class DiskSpaceError(HarvestError):
    """Not enough free disk to go on safely (the plan's 5 GB rule)."""


class SpendCapReached(HarvestError):
    """A batch job stopped because the next model call would pass its spend cap."""
