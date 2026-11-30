"""Owner account administration, run on this machine (from ``backend/``):

    .venv/bin/python -m aether_api.manage status
    .venv/bin/python -m aether_api.manage create-owner --username <name>
    .venv/bin/python -m aether_api.manage reset-password
    .venv/bin/python -m aether_api.manage revoke-sessions

The password is asked for interactively, twice, without echo. It is never
accepted as an argument or from a pipe (where ``ps``, shell history or a
script file would see it), so the commands refuse to run without a terminal.
Nothing prints, logs or stores the password; only its Argon2id hash is saved.

This is also the recovery procedure: a forgotten password is replaced with
``reset-password``, which ends every session. Access to this command is
access to the database, which is the real boundary here.
"""

from __future__ import annotations

import argparse
import getpass
import sys
from typing import Optional, Sequence

from sqlalchemy.exc import SQLAlchemyError

from .auth import AuthService, InvalidUsernameError, OwnerExistsError, OwnerMissingError, validate_username
from .audit import SYSTEM
from .config import Settings
from .database import Database, DatabaseUnavailableError
from .security import PasswordPolicyError


class NotInteractiveError(Exception):
    """No terminal: getpass could not hide the input."""


def _interactive() -> bool:
    return sys.stdin.isatty()


def _read_password() -> str:
    """Asks twice without echo. Raises NotInteractiveError without a terminal
    and PasswordPolicyError (whose message never contains the input) on a mismatch."""
    if not _interactive():
        raise NotInteractiveError()
    first = getpass.getpass("New password: ")
    if getpass.getpass("Repeat password: ") != first:
        raise PasswordPolicyError("The passwords do not match; nothing was changed.")
    return first


def main(argv: Optional[Sequence[str]] = None, database: Optional[Database] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m aether_api.manage", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status", help="whether an owner account exists")
    create = commands.add_parser("create-owner", help="create the single owner account")
    create.add_argument("--username", required=True)
    commands.add_parser("reset-password", help="set a new password; ends every session")
    commands.add_parser("revoke-sessions", help="end every owner session")
    args = parser.parse_args(argv)

    db = database or Database.from_environment()
    auth = AuthService(db, Settings.from_environment())
    try:
        if args.command == "status":
            print("owner account: " + ("exists" if auth.owner_exists() else "not created yet"))
        elif args.command == "create-owner":
            # Everything that can fail without the password is checked before asking for it.
            username = validate_username(args.username)
            if auth.owner_exists():
                raise OwnerExistsError()
            auth.create_owner(username, _read_password())
            print("Owner account created. Sign in at the dashboard.")
        elif args.command == "reset-password":
            if not auth.owner_exists():
                raise OwnerMissingError()
            ended = auth.reset_password(_read_password())
            print(f"Password changed; {ended} session(s) ended.")
        elif args.command == "revoke-sessions":
            print(f"{auth.revoke_all(SYSTEM, 'revoked_from_command_line')} session(s) ended.")
    except OwnerExistsError:
        print("An owner account already exists. Use reset-password to change its password.", file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        print("\nCancelled; nothing was changed.", file=sys.stderr)
        return 130
    except NotInteractiveError:
        print("Run this in a terminal: the password is only read interactively, never from a pipe.",
              file=sys.stderr)
        return 4
    except OwnerMissingError:
        print("No owner account exists yet. Use create-owner first.", file=sys.stderr)
        return 1
    except (PasswordPolicyError, InvalidUsernameError) as exc:
        print(f"Not accepted: {exc}", file=sys.stderr)
        return 2
    except DatabaseUnavailableError as exc:
        print(f"Database unavailable: {exc}", file=sys.stderr)
        return 3
    except SQLAlchemyError as exc:
        print(f"Database error: {db.safe_reason(exc)}", file=sys.stderr)
        return 3
    finally:
        if database is None:
            db.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main())
