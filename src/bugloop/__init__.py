"""In-app bug reports for Django, linked to the server error behind them."""

__version__ = "0.1.0"
__all__ = ["capture_exception"]


def capture_exception(exc, request=None):
    """Record an error the project catches itself. Never raises.

    Pass the request so that a report sent from the same page can be linked to it.
    """
    from .capture import capture_exception as capture

    return capture(exc, request)
