import json
import os
import secrets
import sys

USAGE = """\
usage: plamo-lt-bridge [--help] <command> [options]

With no command, starts the bridge server.  Server settings are given
through environment variables (see README.md, "Settings").

Commands:
  keygen     Generate a new API key
  keyset     Change the limits of an existing API key
  keydel     Delete an API key
  keyimport  Import API keys from a LibreTranslate api_keys.db
  help       Show this text

Run "plamo-lt-bridge <command> --help" for each command's options.
Changes to the keys file are picked up by the running bridge without a
restart (or send it SIGHUP to reload immediately).
"""

KEYGEN_USAGE = """\
usage: plamo-lt-bridge keygen [--keys-file FILE]
                              [--char-limit N] [--req-limit N]

Generates a new API key and prints it.  With --keys-file, the key is
also added to that file with the given limits.

  --keys-file FILE   API keys JSON file to add the key to
  --char-limit N     character limit for this key (-1 = use the global
                     setting; default when omitted)
  --req-limit N      requests per minute for this key (-1 = global)
"""

KEYSET_USAGE = """\
usage: plamo-lt-bridge keyset --keys-file FILE --key KEY
                              [--char-limit N] [--req-limit N]

Changes the limits of an existing key in the keys file.  Options that
are omitted keep their current values; -1 clears a limit back to the
global setting.
"""

KEYDEL_USAGE = """\
usage: plamo-lt-bridge keydel --keys-file FILE --key KEY

Removes a key from the keys file.
"""

KEYIMPORT_USAGE = """\
usage: plamo-lt-bridge keyimport --from-libretranslate DB
                                 --keys-file FILE [--dry-run]

Imports API keys from a LibreTranslate api_keys.db (SQLite) into the
keys file.  Imported keys overwrite entries with the same key in the
file; other entries are kept.  A NULL char_limit in the database (and
a req_limit of 0 or less) means "no per-key limit" and is imported as
such.  With --dry-run, prints what would be imported and writes
nothing.
"""


def _load_keys_file(path):
    if path and os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    return {}


def _save_keys_file(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def _parse(argv, usage, allowed):
    """Tiny option parser: returns (opts, error)."""
    opts = {}
    args = list(argv)
    while args:
        arg = args.pop(0)
        if arg in ("-h", "--help"):
            print(usage)
            raise SystemExit(0)
        if arg not in allowed or not args:
            return None, f"unknown or incomplete option: {arg}"
        opts[allowed[arg]] = args.pop(0)
    return opts, None


def _keygen(argv):
    opts, err = _parse(
        argv,
        KEYGEN_USAGE,
        {"--keys-file": "keys_file", "--char-limit": "char_limit",
         "--req-limit": "req_limit"},
    )
    if err:
        print(err, file=sys.stderr)
        print(KEYGEN_USAGE, file=sys.stderr)
        return 2
    limits = {}
    for name in ("char_limit", "req_limit"):
        if name in opts:
            limits[name] = int(opts[name])
    key = secrets.token_urlsafe(24)
    if opts.get("keys_file"):
        data = _load_keys_file(opts["keys_file"])
        data[key] = limits
        _save_keys_file(opts["keys_file"], data)
        print(f"added to {opts['keys_file']}")
    print(key)
    return 0


def _keyset(argv):
    opts, err = _parse(
        argv,
        KEYSET_USAGE,
        {"--keys-file": "keys_file", "--key": "key",
         "--char-limit": "char_limit", "--req-limit": "req_limit"},
    )
    if err or "keys_file" not in opts or "key" not in opts:
        print(err or "keyset requires --keys-file and --key", file=sys.stderr)
        print(KEYSET_USAGE, file=sys.stderr)
        return 2
    data = _load_keys_file(opts["keys_file"])
    key = opts["key"]
    if key not in data:
        print(f"key not found: {key}", file=sys.stderr)
        return 1
    entry = dict(data.get(key) or {})
    for name in ("char_limit", "req_limit"):
        if name in opts:
            value = int(opts[name])
            if value < 0:
                entry.pop(name, None)  # back to the global setting
            else:
                entry[name] = value
    data[key] = entry
    _save_keys_file(opts["keys_file"], data)
    print(f"updated {key}: {json.dumps(entry)}")
    return 0


def _keydel(argv):
    opts, err = _parse(
        argv, KEYDEL_USAGE, {"--keys-file": "keys_file", "--key": "key"}
    )
    if err or "keys_file" not in opts or "key" not in opts:
        print(err or "keydel requires --keys-file and --key", file=sys.stderr)
        print(KEYDEL_USAGE, file=sys.stderr)
        return 2
    data = _load_keys_file(opts["keys_file"])
    if opts["key"] not in data:
        print(f"key not found: {opts['key']}", file=sys.stderr)
        return 1
    del data[opts["key"]]
    _save_keys_file(opts["keys_file"], data)
    print(f"removed {opts['key']}")
    return 0


def read_libretranslate_keys(db_path):
    """Read a LibreTranslate api_keys.db into keys-file format.

    Returns {api_key: {"req_limit": N, "char_limit": N}} with unset
    limits omitted.  Raises ValueError with a readable message on any
    problem; nothing is written anywhere.
    """
    import sqlite3

    if not os.path.exists(db_path):
        raise ValueError(f"database file not found: {db_path}")
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            tables = {r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            if "api_keys" not in tables:
                raise ValueError("no api_keys table in the database")
            columns = {r[1] for r in conn.execute(
                "PRAGMA table_info(api_keys)")}
            if "api_key" not in columns or "req_limit" not in columns:
                raise ValueError(
                    "api_keys table lacks api_key/req_limit columns")
            select = "api_key, req_limit"
            if "char_limit" in columns:  # older databases may not have it
                select += ", char_limit"
            rows = conn.execute(f"SELECT {select} FROM api_keys").fetchall()
        finally:
            conn.close()
    except ValueError:
        raise
    except Exception as e:
        raise ValueError(f"could not read the database: {e}") from e

    imported = {}
    for row in rows:
        api_key, req_limit = row[0], row[1]
        char_limit = row[2] if len(row) > 2 else None
        entry = {}
        if isinstance(req_limit, int) and req_limit > 0:
            entry["req_limit"] = req_limit
        if isinstance(char_limit, int) and char_limit > 0:
            entry["char_limit"] = char_limit
        imported[api_key] = entry
    return imported


def _keyimport(argv):
    dry_run = "--dry-run" in argv
    argv = [a for a in argv if a != "--dry-run"]
    opts, err = _parse(
        argv,
        KEYIMPORT_USAGE,
        {"--from-libretranslate": "from_libretranslate",
         "--keys-file": "keys_file"},
    )
    if err or "from_libretranslate" not in opts or "keys_file" not in opts:
        print(err or "keyimport requires --from-libretranslate and "
                     "--keys-file", file=sys.stderr)
        print(KEYIMPORT_USAGE, file=sys.stderr)
        return 2
    try:
        imported = read_libretranslate_keys(opts["from_libretranslate"])
    except ValueError as e:
        print(f"keyimport: {e}", file=sys.stderr)
        return 1
    if dry_run:
        for key in sorted(imported):
            masked = key[:4] + "..." if len(key) > 4 else key
            print(f"{masked}: {json.dumps(imported[key])}")
        print(f"{len(imported)} keys would be imported (dry run)")
        return 0
    data = _load_keys_file(opts["keys_file"])
    data.update(imported)
    _save_keys_file(opts["keys_file"], data)
    print(f"imported {len(imported)} keys into {opts['keys_file']}")
    return 0


def main():
    argv = sys.argv[1:]
    if argv and argv[0] in ("-h", "--help", "help"):
        print(USAGE)
        return
    if argv and argv[0] == "keygen":
        raise SystemExit(_keygen(argv[1:]))
    if argv and argv[0] == "keyset":
        raise SystemExit(_keyset(argv[1:]))
    if argv and argv[0] == "keydel":
        raise SystemExit(_keydel(argv[1:]))
    if argv and argv[0] == "keyimport":
        raise SystemExit(_keyimport(argv[1:]))
    if argv and argv[0].startswith("-"):
        print(f"unknown option: {argv[0]}", file=sys.stderr)
        print(USAGE, file=sys.stderr)
        raise SystemExit(2)
    if argv:
        print(f"unknown command: {argv[0]}", file=sys.stderr)
        print(USAGE, file=sys.stderr)
        raise SystemExit(2)
    from .app import serve
    from .config import Config

    serve(Config.from_env())


if __name__ == "__main__":
    main()
