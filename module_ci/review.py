"""Recheck an exact, already built patch before the caller may publish a draft."""
import argparse
import importlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from .adaptation import review_paths
from .command import admission, identity, install_environment, output, restore, transfer
from .contract import Context, fingerprint, invoke, load_profile, message, verify_response
from .publication import patch_tree


def review(profile, app, checkout, plan_dir, expected, patch, report):
    run = admission(profile)
    if run.operation != 'adapt' or not run.trusted or not expected:
        raise ValueError('Only an authorized adaptation can be reviewed')
    source = Context(plan_dir, plan_dir, profile)
    plan = restore(source, 'repair-plan.json', expected)
    if plan['profileSha'] != fingerprint(profile):
        raise ValueError('Application policy changed after authorization')
    bundle = plan['candidate']['bundle']
    source.verify(plan['context'])
    source.verify(bundle)
    base = identity()['sourceSha']
    head = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=checkout, text=True).strip()
    if head != base:
        raise ValueError('Review requires the original checkout')
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        ctx = Context(root, root, profile)
        transfer(source, root, [bundle['path'], plan['context']['path']])
        for path, name in [(patch, 'proposed.patch'), (report, 'post-check.json')]:
            if path.is_symlink() or not path.is_file():
                raise ValueError('Review inputs must be regular files')
            with ctx.file(name).open('xb') as dst, path.open('rb') as src:
                shutil.copyfileobj(src, dst)
        tree = patch_tree(checkout, base, ctx.file('proposed.patch'))
        raw = subprocess.check_output(['git', 'diff', '--no-renames', '--raw', '-z', base, tree], cwd=checkout)
        fields = raw.decode().split('\0')[:-1]
        for metadata in fields[::2]:
            if metadata.split()[1] not in ('000000', '100644', '100755'):
                raise ValueError('Patch may only update regular files')
        review_paths(profile['repair'], fields[1::2])
        request = message(profile['appId'], 'reviewPatch', dict(
            candidate=plan['candidate'], context=plan['context'], diff=ctx.ref('proposed.patch'),
            checkReport=ctx.ref('post-check.json')))
        decision = verify_response(request, invoke(request, ctx, app))
        if not decision['passed']:
            raise ValueError('Application rejected the patch: ' + decision['reason'])
        return dict(reason=decision['reason'], tree=tree, reportSha=decision['report']['sha256'])


def main():
    parser = argparse.ArgumentParser()
    for name in ('checkout', 'plan', 'patch', 'report'):
        parser.add_argument('--' + name, type=Path, required=True)
    args = parser.parse_args()
    out = os.getenv('GITHUB_OUTPUT')
    install_environment('review')
    profile = load_profile(os.environ['APP_ID'])
    app = importlib.import_module('ci.adapter').APPS[profile['appId']]
    decision = review(profile, app, args.checkout, args.plan, os.environ['REPAIR_SHA'], args.patch, args.report)
    output(out, reviewed_tree=decision['tree'])
    print('补丁复核通过', decision['reason'], decision['tree'], decision['reportSha'])


if __name__ == '__main__':
    main()
