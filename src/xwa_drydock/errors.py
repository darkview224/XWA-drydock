"""Errors that end a command with a message instead of a traceback."""


class XwaError(Exception):
    """Something the user can act on. The message is shown as it is."""


class UnsafePathError(XwaError):
    """A path in a package or a mod list would leave the folder it belongs to."""


class PackageError(XwaError):
    """A mod package is damaged, or uses something this tool doesn't support."""


class ScriptError(PackageError):
    """A command in a component's script.txt is wrong or failed."""


class DownloadError(XwaError):
    """A download failed or its content is not what was expected."""


class Cancelled(XwaError):
    """The user answered no."""
