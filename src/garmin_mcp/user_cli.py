"""CLI for managing multi-user accounts, login passwords and credential dirs.

Commands are exposed as ``garmin-mcp user <subcommand>`` and operate on the
shared user store in ``$GARMIN_MCP_DATA_DIR`` (default ``~/.garmin-mcp``).
The one-time secret printed for each user is the password entered on the
server's OAuth login page.
"""

import argparse
import sys
from typing import NoReturn

from garmin_mcp import users


def _fail(message: str) -> NoReturn:
    print(f"Error: {message}", file=sys.stderr)
    sys.exit(1)


def _region(is_cn: bool) -> str:
    return "garmin.cn" if is_cn else "garmin.com"


def _print_new_password(name: str, password: str, heading: str) -> None:
    print(f"{heading} for user '{name}'.")
    print("Login password (shown only once — save it now):")
    print(f"  {password}")


def _cmd_add(args: argparse.Namespace) -> None:
    try:
        password = users.add_user(args.name, is_cn=args.is_cn)
    except ValueError as exc:
        _fail(str(exc))

    print(f"Created user '{args.name}' ({_region(args.is_cn)}).")
    print("Login password (shown only once — save it now):")
    print(f"  {password}")
    print()
    print("Enter it on the server's OAuth login page when an MCP client connects.")
    print(f"Next: garmin-mcp auth {args.name}")


def _cmd_list(args: argparse.Namespace) -> None:
    try:
        records = users.load_users()
    except ValueError as exc:
        _fail(str(exc))

    if not records:
        print("No users configured.")
        return

    print(f"{'USER':<20} {'REGION':<10} {'TOKENS':<6} PASSWORD_HASH_PREFIX")
    for name in sorted(records):
        record = records[name]
        try:
            has_tokens = users.user_has_tokens(name)
        except (ValueError, OSError):
            has_tokens = False
        print(
            f"{name:<20} {_region(record['is_cn']):<10} "
            f"{'yes' if has_tokens else 'no':<6} {record['password_sha256'][:12]}"
        )


def _cmd_rotate_password(args: argparse.Namespace) -> None:
    try:
        password = users.rotate_password(args.name)
    except (KeyError, ValueError) as exc:
        _fail(str(exc.args[0]) if exc.args else str(exc))

    _print_new_password(args.name, password, "Rotated login password")
    print(
        "The old login password stops working for new OAuth sign-ins immediately; "
        "already-issued access tokens remain valid until they expire or are revoked."
    )


def _cmd_remove(args: argparse.Namespace) -> None:
    try:
        users.remove_user(args.name)
    except (KeyError, ValueError) as exc:
        _fail(str(exc.args[0]) if exc.args else str(exc))

    print(f"Removed user '{args.name}' (user record and tokens removed).")


def build_parser(prog: str | None = None) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog or "garmin-mcp user",
        description="Manage multi-user Garmin MCP accounts and OAuth login passwords.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=f"""
Examples:
  # Create a user and print its OAuth login password once
  {prog or "garmin-mcp user"} add alice

  # Create a user on Garmin Connect China (garmin.cn)
  {prog or "garmin-mcp user"} add alice --is-cn

  # List users (names, region, token state, password hash prefix)
  {prog or "garmin-mcp user"} list

  # Replace a user's OAuth login password
  {prog or "garmin-mcp user"} rotate-password alice

  # Remove a user and their saved tokens
  {prog or "garmin-mcp user"} remove alice
        """,
    )
    subparsers = parser.add_subparsers(dest="command", metavar="COMMAND", required=True)

    add_parser = subparsers.add_parser(
        "add", help="Create a user and print its OAuth login password once"
    )
    add_parser.add_argument(
        "name", help="Username (lowercase letters, digits, '_' or '-')"
    )
    add_parser.add_argument(
        "--is-cn",
        action="store_true",
        help="Use Garmin Connect China (garmin.cn) instead of the international version",
    )
    add_parser.set_defaults(handler=_cmd_add)

    list_parser = subparsers.add_parser(
        "list", help="List configured users (never prints plaintext passwords)"
    )
    list_parser.set_defaults(handler=_cmd_list)

    rotate_parser = subparsers.add_parser(
        "rotate-password",
        help="Generate a new OAuth login password for a user",
    )
    rotate_parser.add_argument("name", help="Username")
    rotate_parser.set_defaults(handler=_cmd_rotate_password)

    remove_parser = subparsers.add_parser(
        "remove", help="Remove a user and their token directory"
    )
    remove_parser.add_argument("name", help="Username")
    remove_parser.set_defaults(handler=_cmd_remove)

    return parser


def main(argv: list[str] | None = None, prog: str | None = None) -> None:
    """Main entry point for ``garmin-mcp user`` subcommands."""
    parser = build_parser(prog)
    args = parser.parse_args(argv)
    args.handler(args)


if __name__ == "__main__":
    main()
