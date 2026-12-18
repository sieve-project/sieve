"""Colored status lines for terminal output."""


class Color:
    HEADER = "\033[95m"
    OKBLUE = "\033[94m"
    OKCYAN = "\033[96m"
    OKGREEN = "\033[92m"
    WARNING = "\033[93m"
    FAIL = "\033[91m"
    ENDC = "\033[0m"
    BOLD = "\033[1m"
    UNDERLINE = "\033[4m"


def cprint(message: str, color: str) -> None:
    print(color + message + Color.ENDC)


def warn(message: str) -> None:
    cprint("[WARN] " + message, Color.WARNING)


def ok(message: str) -> None:
    cprint("[OK] " + message, Color.OKGREEN)


def fail(message: str) -> None:
    cprint("[FAIL] " + message, Color.FAIL)
