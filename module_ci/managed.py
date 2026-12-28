"""Keep the managed login and its write token in separate, repository-local steps."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess

from .adaptation import CLI_VERSION
from .policy import Run


def auth_path(env):
    run = Run('adapt', env['GITHUB_EVENT_NAME'], env['GITHUB_REF'], env['GITHUB_REPOSITORY'],
              env['GITHUB_ACTOR'], env['GITHUB_TRIGGERING_ACTOR'])
    if (not run.trusted or run.actor != env['GITHUB_REPOSITORY_OWNER']
            or not re.fullmatch(r'[A-Za-z0-9-]+/[A-Za-z0-9_.-]+', run.repository)):
        raise ValueError('Managed authentication requires an owner-triggered main run')
    home = Path(env['CODEX_HOME'])
    if home.parent.resolve() != Path(env['RUNNER_TEMP']).resolve() or home.is_symlink() or home.name == '..':
        raise ValueError('Expected a private directory in the runner temporary folder')
    return home / 'auth.json'


def checked(raw):
    try:
        auth = json.loads(raw)
        token = auth['tokens']['refresh_token']
        if auth['auth_mode'] == 'chatgpt' and isinstance(token, str) and token.strip():
            return raw
    except (ValueError, KeyError, TypeError):
        pass
    raise ValueError('Expected a dedicated managed account login') from None


def restore(env):
    path = auth_path(env)
    login = checked(env.get('CODEX_AUTH_JSON', ''))
    # A resumed session may already have populated the home with non-auth files.
    path.parent.mkdir(mode=0o700, exist_ok=True)
    path.parent.chmod(0o700)
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'w') as file:
        file.write(login)


def persist(env):
    path = auth_path(env)
    if not env.get('GH_TOKEN') or path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError('Missing write credential or invalid refreshed login file')
    login = checked(path.read_text())
    subprocess.run(['gh', 'secret', 'set', 'CODEX_AUTH_JSON', '--repo', env['GITHUB_REPOSITORY'],
                    '--env', 'codex-managed-auth'], input=login, text=True, check=True, timeout=60)


def remove(env):
    auth_path(env).unlink(missing_ok=True)


if __name__ == '__main__':
    commands = {'restore': restore, 'persist': persist, 'remove': remove, 'version': lambda _: print(CLI_VERSION)}
    parser = argparse.ArgumentParser()
    parser.add_argument('command', choices=commands)
    commands[parser.parse_args().command](os.environ)
