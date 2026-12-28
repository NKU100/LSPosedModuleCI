"""Recheck read-only proposals in a clean checkout before staging allowed paths."""
from pathlib import Path
import shutil
import subprocess
import tempfile

from .contract import digest, fingerprint, relative, validate


def input_digest(root, paths):
    entries = {}
    for name in paths:
        base = relative(root, name)
        if not base.exists():
            raise ValueError(f'Missing validation input: {name}')
        for file in base.rglob('*') if base.is_dir() else [base]:
            if '__pycache__' in file.parts or file.suffix == '.pyc':
                continue
            if file.is_symlink() or not (file.is_dir() or file.is_file()):
                raise ValueError('Non-regular validation input')
            if file.is_file():
                entries[file.relative_to(root).as_posix()] = digest(file)
    if not entries:
        raise ValueError('Empty validation inputs')
    return fingerprint(entries)


def _tree(folder):
    result = {}
    for path in folder.rglob('*'):
        if path.is_symlink():
            raise ValueError('Unexpected link in evidence archive')
        if path.is_file():
            result[path.relative_to(folder).as_posix()] = digest(path)
    return result


def proposal(ctx, directory, update):
    directory = Path(directory)
    original = _tree(directory)
    with tempfile.TemporaryDirectory() as temp:
        staged = Path(temp) / directory.name
        shutil.copytree(directory, staged)
        update(staged)
        changed = _tree(staged)
        changes = []
        for name in sorted(original.keys() | changed.keys()):
            if original.get(name) == changed.get(name):
                continue
            after = None
            if name in changed:
                target = f'proposed/{name}'
                path = ctx.file(target)
                path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(staged / name, path)
                after = ctx.ref(target)
            changes.append(dict(path=f'{directory.name}/{name}', beforeSha256=original.get(name), after=after))
        return changes


def apply(ctx, repository, action, changes):
    limits = ctx.profile['records']
    if not limits or action not in ('register', 'invalidate'):
        raise ValueError('Record updates disabled')
    if action == 'invalidate' and (not limits['invalidateOnRecheck'] or len(changes) != 1):
        raise ValueError('Expected one invalidation')
    plan = {}
    for change in changes:
        validate('change', change)
        name = change['path']
        target = relative(repository, name)
        evidence = any(name.startswith(d + '/') for d in limits['directories'])
        if (name in plan or not name.startswith('compatibility/') or
                not (evidence or name in limits['files'])):
            raise ValueError('Proposed path is outside record scope or repeated')
        if target.exists() and not target.is_file():
            raise ValueError('Non-file target')
        if (digest(target) if target.exists() else None) != change['beforeSha256']:
            raise ValueError('Stale record proposal')
        if action == 'invalidate':
            if not evidence or change['after'] or not target.is_file():
                raise ValueError('Can only invalidate a single existing evidence file')
            src = None
        else:
            if not change['after']:
                raise ValueError('Registration cannot delete evidence')
            src = ctx.verify(change['after'])
        plan[name] = (target, src)
    for target, source in plan.values():
        if source is None:
            target.unlink()
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
    return list(plan)


def publish(ctx, repository, expected, action, changes):
    def git(*args):
        return subprocess.check_output(['git', '-C', str(repository), *args]).decode().strip()

    def current():
        return (git('rev-parse', 'HEAD') == expected
                and git('ls-remote', '--exit-code', 'origin', 'refs/heads/main').split()[0] == expected)

    if not current():
        return 'deferred'
    if git('diff', '--cached', '--name-only'):
        raise ValueError('Dirty index in registration job')
    files = apply(ctx, repository, action, changes)
    if not files:
        return 'none'
    git('add', '--', *files)
    staged = git('diff', '--cached', '--name-only', '--no-renames', '-z').rstrip('\0').split('\0')
    if set(staged) != set(files):
        raise ValueError('Unexpected staged files')
    for change in changes:
        if change['after']:
            from hashlib import sha256
            raw = subprocess.check_output(['git', '-C', str(repository), 'show', ':' + change['path']])
            if sha256(raw).hexdigest() != change['after']['sha256']:
                raise ValueError('Staged record differs from the proposed bytes')
    if not current():
        return 'deferred'
    git('-c', 'user.name=github-actions[bot]',
        '-c', 'user.email=41898282+github-actions[bot]@users.noreply.github.com',
        'commit', '-m', f"{'Record' if action == 'register' else 'Invalidate'} {ctx.profile['appId']} runtime acceptance")
    git('push', 'origin', 'HEAD:refs/heads/main')
    return 'registered' if action == 'register' else 'invalidated'
