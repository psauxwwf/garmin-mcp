"""CLI for managing multi-user API keys and credential directories.

Commands are exposed as ``garmin-mcp user <subcommand>`` and operate on the
shared user store in ``$GARMIN_MCP_DATA_DIR`` (default ``~/.garmin-mcp``).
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


def _print_new_key(name: str, key: str, heading: str) -> None:
    print(f"{heading} for user '{name}'.")
    print("API key (shown only once — save it now):")
    print(f"  {key}")


def _cmd_add(args: argparse.Namespace) -> None:
    try:
        key = users.add_user(args.name, is_cn=args.is_cn)
    except ValueError as exc:
        _fail(str(exc))

    print(f"Created user '{args.name}' ({_region(args.is_cn)}).")
    print("API key (shown only once — save it now):")
    print(f"  {key}")
    print()
    print("Use it in HTTP clients as: Authorization: Bearer <key>")
    print(f"Next: garmin-mcp auth {args.name}")


def _cmd_list(args: argparse.Namespace) -> None:
    try:
        records = users.load_users()
    except ValueError as exc:
        _fail(str(exc))

    if not records:
        print("No users configured.")
        return

    print(f"{'USER':<20} {'REGION':<10} {'TOKENS':<6} KEY_HASH_PREFIX")
    for name in sorted(records):
        record = records[name]
        try:
            has_tokens = users.user_has_tokens(name)
        except (ValueError, OSError):
            has_tokens = False
        print(
            f"{name:<20} {_region(record['is_cn']):<10} "
            f"{'yes' if has_tokens else 'no':<6} {record['key_sha256'][:12]}"
        )


def _cmd_rotate_key(args: argparse.Namespace) -> None:
    try:
        key = users.rotate_key(args.name)
    except (KeyError, ValueError) as exc:
        _fail(str(exc.args[0]) if exc.args else str(exc))

    _print_new_key(args.name, key, "Rotated API key")
    print("The old key stops working immediately.")


def _cmd_remove(args: argparse.Namespace) -> None:
    try:
        users.remove_user(args.name)
    except (KeyError, ValueError) as exc:
        _fail(str(exc.args[0]) if exc.args else str(exc))

    print(f"Removed user '{args.name}' (user record and tokens removed).")


def build_parser(prog: str | None = None) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog or "garmin-mcp user",
        description="Manage multi-user Garmin MCP accounts and API keys.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=f"""
Examples:
  # Create a user and print its API key once
  {prog or "garmin-mcp user"} add alice

  # Create a user on Garmin Connect China (garmin.cn)
  {prog or "garmin-mcp user"} add alice --is-cn

  # List users (names, region, token state, key hash prefix)
  {prog or "garmin-mcp user"} list

  # Replace a user's API key (old key stops working immediately)
  {prog or "garmin-mcp user"} rotate-key alice

  # Remove a user and their saved tokens
  {prog or "garmin-mcp user"} remove alice
        """,
    )
    subparsers = parser.add_subparsers(dest="command", metavar="COMMAND", required=True)

    add_parser = subparsers.add_parser(
        "add", help="Create a user and print its API key once"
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
        "list", help="List configured users (never prints plaintext keys)"
    )
    list_parser.set_defaults(handler=_cmd_list)

    rotate_parser = subparsers.add_parser(
        "rotate-key", help="Generate a new API key for a user"
    )
    rotate_parser.add_argument("name", help="Username")
    rotate_parser.set_defaults(handler=_cmd_rotate_key)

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
