"""包元信息与命令行入口。"""

__version__ = "0.30.0"


def main():
    from main import main as run_cli

    return run_cli()


__all__ = ["__version__", "main"]
