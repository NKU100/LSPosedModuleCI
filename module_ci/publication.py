"""Trust checks and draft publication shared by per-application adaptation controllers."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile


def issue_status(issue):
    match = re.search(r"^Status: `([A-Z_]+)`$", issue.get("body") or "", re.MULTILINE)
    return match[1] if match else "ADAPTATION_RUNNING"


def trusted_attempt(issue):
    return (issue.get("user", {}).get("login") == "github-actions[bot]"
            and issue.get("user", {}).get("type") == "Bot"
            and "pull_request" not in issue)


def owner_comments(comments, owner, cursor=0):
    return sorted(({'id': c['id'], 'body': c['body'], 'url': c.get('html_url', '')}
                   for c in comments if c.get('user', {}).get('login') == owner
                   and c.get('user', {}).get('type') == 'User'
                   and c.get('id', 0) > cursor and (c.get('body') or '').strip()),
                  key=lambda c: c['id'])


def comment_cursor(body):
    match = re.search(r'^Consumed owner comment: `(\d+)`$', body or '', re.MULTILINE)
    return int(match[1]) if match else 0


@dataclass(frozen=True)
class Tracking:
    labels: tuple[str, ...]

    def tracking_markers(self, key):
        return tuple(f'<!-- {label}:{key} -->' for label in self.labels)

    def issue_candidate_key(self, issue):
        labels = '|'.join(re.escape(label) for label in self.labels)
        match = re.search(r'<!-- (?:' + labels + r'):([^ ]+) -->', issue.get('body') or '')
        return match[1] if match else ''

    def candidate_attempts(self, issues, key):
        markers = self.tracking_markers(key)
        return [issue for issue in issues if trusted_attempt(issue)
                and any(marker in (issue.get("body") or "") for marker in markers)]

    def labelled(self, issue):
        return any(label.get('name') in self.labels for label in issue.get('labels', []))

    def existing_attempt(self, issues, key):
        matches = [issue for issue in self.candidate_attempts(issues, key) if self.labelled(issue)]
        if len(matches) > 1:
            raise ValueError("Multiple trusted adaptation records match this APK key")
        return matches[0] if matches else None

    def pending_attempt(self, issues, app_id):
        matches = [issue for issue in issues if trusted_attempt(issue) and self.labelled(issue)
                   and issue.get("state") == "open"
                   and self.issue_candidate_key(issue).startswith(app_id + "-")
                   and issue_status(issue) != "RUNTIME_VERIFIED"]
        return min(matches, key=lambda issue: (issue.get("created_at", ""), issue.get("number", 0)),
                   default=None)


def managed_pr_author(author, owner):
    if not isinstance(author, dict):
        return False
    if author.get('is_bot') is True:
        return author.get('login') in {'github-actions[bot]', 'app/github-actions'}
    return author.get('login') == owner


PR_FIELDS = 'url,headRefName,headRefOid,state,baseRefName,author,body,isDraft,isCrossRepository'


def validate_managed_pr(pr, branch_prefix, repo, issue, expected_head='', allow_unlinked=False):
    branch = pr.get('headRefName', '')
    if not (branch == branch_prefix or re.fullmatch(re.escape(branch_prefix) + r'-run-[0-9]+', branch)):
        raise ValueError("Existing adaptation PR does not use the candidate's managed branch")
    links = re.findall(r'\btracks #([0-9]+)\b', pr.get('body') or '')
    if (pr.get('state') != 'OPEN' or pr.get('baseRefName') != 'main'
            or pr.get('isCrossRepository')
            or not managed_pr_author(pr.get('author'), repo.split('/')[0])
            or (links != [str(issue)] and not (allow_unlinked and not links))):
        raise ValueError('Existing adaptation PR is no longer a matching open managed PR')
    if expected_head and pr.get('headRefOid') != expected_head:
        raise ValueError('Existing adaptation PR changed after the last checkpoint')


def patch_tree(checkout, base, patch_path):
    """Reconstruct a checkpoint tree without changing the checkout or its index."""
    with tempfile.TemporaryDirectory() as temporary:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(temporary) / 'index'))
        subprocess.run(['git', 'read-tree', base], cwd=checkout, env=env, check=True)
        if Path(patch_path).stat().st_size:
            subprocess.run(['git', 'apply', '--cached', str(Path(patch_path).resolve())],
                           cwd=checkout, env=env, check=True, stderr=subprocess.PIPE)
        return subprocess.check_output(['git', 'write-tree'], cwd=checkout, env=env).decode().strip()


def recover_draft(repo, checkout, directory, resume, branch, issue, body, title, author, gh, pr_reference):
    """Reconcile an interrupted push/PR creation with an exact verified checkpoint tree."""
    prs = json.loads(gh('pr', 'list', '--repo', repo, '--head', branch, '--state', 'all',
                       '--json', PR_FIELDS))
    if len(prs) > 1:
        raise ValueError('Multiple adaptation PRs use the candidate branch')
    previous_pr = prs[0] if prs else None
    if previous_pr:
        validate_managed_pr(previous_pr, branch, repo, issue, allow_unlinked=True)
        if previous_pr['headRefName'] != branch:
            raise ValueError('Recovered adaptation PR has a different candidate branch')
        if not pr_reference('Adaptation PR: ' + previous_pr.get('url', ''), repo):
            raise ValueError('Recovered adaptation PR belongs to a different repository')
        if not re.findall(r'\btracks #([0-9]+)\b', previous_pr.get('body') or ''):
            checkpoint_runs = {resume.get('checkpointRunId', '')}
            checkpoint_runs.update(checkpoint.get('runId', '')
                                   for checkpoint in resume.get('publicationCheckpoints', []))
            if not any(re.fullmatch(r'[0-9]+', str(checkpoint_run))
                       and f'[Adaptation run](https://github.com/{repo}/actions/runs/{checkpoint_run})'
                       in previous_pr.get('body', '') for checkpoint_run in checkpoint_runs):
                raise ValueError('Unlinked adaptation PR does not match the checkpoint run')
    ref = 'refs/heads/' + branch
    refs = subprocess.check_output(['git', 'ls-remote', '--refs', 'origin', ref], cwd=checkout).decode().splitlines()
    if not refs:
        if previous_pr:
            raise ValueError('Recovered adaptation PR branch no longer exists')
        return '', None
    if len(refs) != 1 or refs[0].split()[1] != ref:
        raise ValueError('Candidate branch lookup is ambiguous')
    remote_head = refs[0].split()[0]
    if previous_pr and previous_pr['headRefOid'] != remote_head:
        raise ValueError('Recovered adaptation PR changed after branch lookup')
    subprocess.run(['git', 'fetch', '--quiet', '--no-tags', 'origin', ref], cwd=checkout, check=True)
    fetched_head = subprocess.check_output(['git', 'rev-parse', 'FETCH_HEAD'], cwd=checkout).decode().strip()
    if fetched_head != remote_head:
        raise ValueError('Candidate branch changed during recovery')
    checkpoints = resume.get('publicationCheckpoints') or [{
        'base': json.loads((directory / 'state.json').read_text())['base'],
        'tree': patch_tree(checkout, 'HEAD', directory / 'adaptation.patch'),
    }]
    commit = subprocess.check_output(['git', 'show', '-s', '--format=%P%n%T%n%an%n%ae%n%cn%n%ce%n%s',
                                      remote_head], cwd=checkout).decode().splitlines()
    expected_author = [*author, *author, title]
    if (commit[2:] != expected_author
            or commit[:2] not in [[checkpoint['base'], checkpoint['tree']] for checkpoint in checkpoints]):
        raise ValueError('Candidate branch does not match the published checkpoint commit')
    if previous_pr:
        url = previous_pr['url']
        if not previous_pr.get('isDraft'):
            gh('pr', 'ready', url, '--repo', repo, '--undo')
        gh('pr', 'edit', url, '--repo', repo, '--body-file', str(body))
    else:
        url = gh('pr', 'create', '--repo', repo, '--base', 'main', '--head', branch, '--draft',
                 '--title', title, '--body-file', str(body))
    previous_pr = json.loads(gh('pr', 'view', url, '--repo', repo, '--json', PR_FIELDS))
    validate_managed_pr(previous_pr, branch, repo, issue, remote_head)
    resume.update(existingPr=url, existingPrHead=remote_head)
    (directory / 'resume-context.json').write_text(json.dumps(resume, indent=2) + '\n')
    return url, previous_pr


def publish_draft(repo, checkout, directory, branch, previous_pr, title, body, author, gh, *, expected_tree):
    """Publish a reviewed patch as a draft; promotion belongs to independent verification."""
    existing_pr = previous_pr['url'] if previous_pr else ''
    if not re.fullmatch('[a-f0-9]{40}', expected_tree or ''):
        raise ValueError('Missing reviewed tree')
    if previous_pr and not previous_pr.get('isDraft'):
        if patch_tree(checkout, 'HEAD', directory / 'adaptation.patch') != expected_tree:
            raise ValueError('Proposed patch differs from reviewed tree')
        gh('pr', 'ready', existing_pr, '--repo', repo, '--undo')
    subprocess.run(["git", "switch", "--no-track", "-c", branch], cwd=checkout, check=True)
    subprocess.run(["git", "apply", "--index", str(directory / "adaptation.patch")], cwd=checkout, check=True)
    if subprocess.check_output(['git', 'write-tree'], cwd=checkout).decode().strip() != expected_tree:
        raise ValueError('Staged patch differs from reviewed tree')
    subprocess.run(["git", "config", "user.name", author[0]], cwd=checkout, check=True)
    subprocess.run(["git", "config", "user.email", author[1]], cwd=checkout, check=True)
    subprocess.run(["git", "commit", "-m", title], cwd=checkout, check=True)
    if previous_pr:
        lease = f"--force-with-lease=refs/heads/{branch}:{previous_pr['headRefOid']}"
        subprocess.run(["git", "push", lease, "origin", "HEAD:refs/heads/" + branch], cwd=checkout, check=True)
    else:
        subprocess.run(["git", "push", "origin", "HEAD:refs/heads/" + branch], cwd=checkout, check=True)
    if previous_pr:
        url = existing_pr
        gh("pr", "edit", url, "--repo", repo, "--title", title, "--body-file", str(body))
    else:
        url = gh("pr", "create", "--repo", repo, "--base", "main", "--head", branch, "--draft",
                 "--title", title, "--body-file", str(body))
    head_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=checkout).decode().strip()
    return url, head_sha
