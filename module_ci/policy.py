"""Admission rules for one application in the calling repository."""
from dataclasses import dataclass
import re
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Run:
    operation: str
    event: str
    ref: str
    repository: str
    actor: str
    rerunner: str
    url: str = ''
    module_run_id: str = ''
    module_artifact: str = ''
    force: bool = False
    mode: str = 'latest'
    pending: bool = False

    @property
    def trusted(self):
        return (self.event in ('schedule', 'workflow_dispatch') and self.ref == 'refs/heads/main'
                and self.actor == self.rerunner == self.repository.partition('/')[0]
                and bool(self.actor) and '/' in self.repository)

    @property
    def official(self):
        return (self.trusted and self.mode == 'latest' and not self.pending and not self.url
                and not self.module_run_id and not self.module_artifact)

    def validate(self, profile):
        if self.operation not in ('verify', 'track', 'adapt'):
            raise ValueError('Unsupported operation')
        if self.operation != 'verify' and not self.trusted:
            raise ValueError('Only the repository owner on main may write')
        if self.operation == 'track' and (not profile['records'] or not self.official):
            raise ValueError('Tracking requires official discovery and record support')
        if self.operation == 'adapt' and not profile['repair']:
            raise ValueError('Adaptation has not been configured')
        if self.mode not in ('latest', 'checkpoint', 'artifact'):
            raise ValueError('Invalid candidate mode')
        if self.mode == 'checkpoint' and (self.operation != 'adapt' or self.url or self.module_run_id):
            raise ValueError('Invalid checkpoint parameters')
        if self.mode == 'artifact' and (not self.module_run_id or self.url or self.operation != 'verify'):
            raise ValueError('Independent verification requires a pinned module and candidate')
        if self.module_run_id and (not re.fullmatch('[1-9][0-9]*', self.module_run_id)
                                   or self.operation != 'verify'):
            raise ValueError('Only verification may reuse an exact module')
        if self.module_artifact and (not self.module_run_id or not re.fullmatch(
                '[A-Za-z0-9_.-]{1,160}', self.module_artifact)):
            raise ValueError('Invalid module artifact')
        if self.url:
            source = urlsplit(self.url)
            if (source.scheme != 'https' or not source.hostname or source.username is not None
                    or source.fragment or re.search(r'[\s\\\x00-\x1f]', self.url)):
                raise ValueError('Expected an HTTPS source')

    def reusable(self, profile):
        return (self.official and self.event == 'schedule' and self.operation in ('adapt', 'track')
                and profile['reuse'] == 'scheduled' and bool(profile['records']) and not self.force)

    def mutation(self, profile, verdict, origin):
        records = profile['records']
        if (not records or self.operation not in ('adapt', 'track') or not self.official
                or origin != 'fresh'):
            return None
        if verdict == 'verified':
            return 'register'
        if (self.force and self.event == 'workflow_dispatch' and records['invalidateOnRecheck']
                and verdict in ('rejected', 'incompatible')):
            return 'invalidate'
        return None


def decision(profile, candidate, regression):
    if candidate not in ('matched', 'incompatible') or regression not in (
            'passed', 'partial', 'failed', 'unavailable'):
        raise ValueError('Unexpected static outcome')
    if regression == 'failed':
        return 'rejected'
    if regression == 'unavailable' or (
            regression == 'partial' and not profile['checks']['allowMissingHistorical']):
        return 'unavailable'
    return candidate


def repair_allowed(run, profile, verdict):
    repair = profile['repair']
    return (run.trusted and run.operation == 'adapt' and verdict == 'incompatible'
            and run.mode != 'artifact' and not run.module_run_id and bool(repair)
            and (not run.url or repair['allowExplicitUrl']))
