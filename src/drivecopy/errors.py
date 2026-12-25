"""Errors whose message is ready to be shown to the user."""


class DrivecopyError(Exception):
    """Something the user has to know about stopped the command."""


class AuthError(DrivecopyError):
    """Google access is missing, expired or revoked."""

    def __init__(self) -> None:
        super().__init__(
            "No hay acceso a tu cuenta de Google, o venció. "
            "Corré `drivecopy setup` para autorizarla."
        )


class DiskError(DrivecopyError):
    """The external disk is not usable."""


class SelectionError(DrivecopyError):
    """The requested folder or profile does not exist."""


class UsageError(DrivecopyError):
    """The options of a command do not make sense together."""
