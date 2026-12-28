"""Shared GitHub job boundaries. Only the publisher job owns repository write permission."""
import argparse
import importlib
import os
from pathlib import Path
import re
import shutil

from . import host, records
from .contract import Context, Fault, fingerprint, load_profile, loads, references, relative, validate
from .flow import Pipeline
from .policy import Run
from .redroid import Probe, SERIAL

FRAMEWORK = Path(__file__).resolve().parents[1]
ROOT = Path('work/runtime-smoke')
ARTIFACT = Path('work/module-ci')


def admission(profile):
    env = os.environ
    run = Run(env.get('OPERATION', 'verify'), env['GITHUB_EVENT_NAME'], env['GITHUB_REF'],
              env['GITHUB_REPOSITORY'], env['GITHUB_ACTOR'], env['GITHUB_TRIGGERING_ACTOR'],
              env.get('APK_URL', ''), env.get('MODULE_RUN_ID', ''), env.get('MODULE_ARTIFACT', ''),
              env.get('FORCE_RUNTIME') == 'true', env.get('CANDIDATE_MODE', 'latest'),
              env.get('PENDING_ADAPTATION') == 'true')
    run.validate(profile)
    if run.mode == 'latest' and any(env.get(key) for key in (
            'CHECKPOINT_RUN_ID', 'CHECKPOINT_KEY', 'CANDIDATE_ARTIFACT', 'SOURCE_HEAD')):
        raise ValueError('Latest discovery cannot use pinned inputs')
    if run.mode == 'checkpoint' and (not re.fullmatch('[1-9][0-9]*', env.get('CHECKPOINT_RUN_ID', ''))
                                     or not env.get('CHECKPOINT_KEY') or not env.get('CANDIDATE_ARTIFACT')
                                     or env.get('SOURCE_HEAD')):
        raise ValueError('Expected pinned checkpoint run, key and candidate')
    if run.mode == 'artifact' and (not re.fullmatch('[0-9a-f]{40}', env.get('SOURCE_HEAD', ''))
                                   or not env.get('CANDIDATE_ARTIFACT') or env.get('CHECKPOINT_RUN_ID')
                                   or env.get('CHECKPOINT_KEY')):
        raise ValueError('Independent verification requires the exact source commit')
    return run


def install_environment(stage):
    for key in list(os.environ):
        if (key in {'GH_TOKEN', 'GITHUB_TOKEN', 'GITHUB_OUTPUT', 'GITHUB_ENV', 'GITHUB_PATH',
                    'ACTIONS_ID_TOKEN_REQUEST_TOKEN'} or key.startswith('CODEX_')
                or (key == 'RUNTIME_TARGET' and stage != 'probe')):
            os.environ.pop(key, None)
    if stage == 'probe':
        os.environ.update(ANDROID_SERIAL=SERIAL, MODULE_CI_ADB='/usr/bin/adb')


def identity():
    e = os.environ
    return dict(protocol=1, appId=e['APP_ID'], runId=int(e['GITHUB_RUN_ID']),
                attempt=int(e['GITHUB_RUN_ATTEMPT']), frameworkSha=e['FRAMEWORK_SHA'],
                sourceSha=e.get('SOURCE_HEAD') or e['GITHUB_SHA'])


def handoff(ctx, path, payload):
    return ctx.write(path, dict(job=identity(), repository=os.environ['GITHUB_REPOSITORY'], data=payload))


def restore(ctx, path, expected=None):
    if not expected and os.getenv('GITHUB_ACTIONS') == 'true':
        raise ValueError('Missing artifact digest from producer job')
    if expected:
        ctx.verify({'path': path, 'sha256': expected})
    data = loads(relative(ctx.inputs, path).read_text())
    current = identity()
    producer = data['job']
    if (data['repository'] != os.environ['GITHUB_REPOSITORY']
            or not 1 <= producer['attempt'] <= current['attempt']
            or dict(producer, attempt=current['attempt']) != current):
        raise ValueError('Artifact producer does not match this run')
    return data['data']


def report(state, record='none'):
    public = {key: state[key] for key in ('verdict', 'phase', 'origin', 'reason', 'proof', 'reuseKey')
              if key in state}
    return validate('result', dict(**identity(), **public, record=record, repair='none'))


def transfer(ctx, destination, names):
    seen = set()
    for name in names:
        source = relative(ctx.inputs, name)
        if not source.exists():
            raise ValueError('Missing handoff file: ' + name)
        for path in source.rglob('*') if source.is_dir() else [source]:
            if path.is_symlink():
                raise ValueError('Links are not valid artifact inputs')
            if path.is_dir() or path in seen:
                continue
            if not path.is_file():
                raise ValueError('Irregular artifact file')
            seen.add(path)
            target = destination / path.relative_to(ctx.inputs)
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists():
                raise ValueError('Duplicate artifact destination')
            try:
                os.link(path, target)
            except OSError:
                shutil.copyfile(path, target)


def output(file, **values):
    for key, value in values.items():
        if '\n' in str(value) or '\r' in str(value) or not re.fullmatch('[a-z_]+', key):
            raise ValueError('Invalid job output')
        if file:
            with Path(file).open('a') as f:
                print(f'{key}={value}', file=f)


def summary(text):
    print(text, flush=True)
    if os.getenv('GITHUB_STEP_SUMMARY'):
        with Path(os.environ['GITHUB_STEP_SUMMARY']).open('a') as f:
            print(text + '\n', file=f)


def prepare(flow, out):
    ctx, app, run = flow.ctx, flow.app, flow.run
    if run.mode == 'latest':
        args = dict(source='explicit', url=run.url) if run.url else dict(source='latest')
        resolved = flow.call('resolve', **args)
        if run.url and resolved['url'] != run.url:
            raise ValueError('Explicit candidate URL changed')
        bundle = resolved['sourcePolicy']
    else:
        bundle = app.replay(ctx, run.mode)
    candidate = host.inspect(ctx, bundle)
    validation = fingerprint([identity()['frameworkSha'], app.validation_inputs(ctx)])
    state = flow.prepare(candidate, validation)
    ref = handoff(ctx, 'state.json', state)
    common = ['state.json', candidate['bundle']['path'], state['check']['report']['path']]
    if 'build' in state:
        common.append(state['build']['module']['path'])
        transfer(ctx, ARTIFACT / 'inputs', common + app.runtime_files(ctx, state))
    if 'recordId' in state:
        common.append(state['proof']['path'])
    transfer(ctx, ARTIFACT / 'report', common + app.report_files(ctx, state))
    status = {'matched':'PREPARED', 'verified':'PREPARED', 'incompatible':'INCOMPATIBLE'}.get(
        state['verdict'], 'UNAVAILABLE')
    output(out, state_sha=ref['sha256'], candidate_status=status, runtime=str('build' in state).lower(),
           acceptance_reused=str(state['origin'] == 'reused').lower(),
           version_name=candidate['versionName'], version_code=candidate['identity']['versionCode'],
           candidate_sha=candidate['identity']['apkFiles'][0]['sha256'],
           regression=state['check']['regression'].upper(), **app.metadata(ctx, state))
    if state['origin'] == 'reused':
        summary('静态检查和历史回归已完成，复用同一输入的验收证据，跳过模块构建及 ReDroid。')
    else:
        summary(f"候选检查 {status}，历史回归 {state['check']['regression']}。")


def probe(flow, out):
    ctx, app = flow.ctx, flow.app
    state = restore(ctx, 'state.json', os.getenv('STATE_SHA'))
    if state['verdict'] != 'matched' or 'build' not in state:
        raise ValueError('No device work was authorized')
    evidence = ARTIFACT / 'evidence/runtime-smoke'
    stage = 'restore'
    try:
        app.restore(ctx, state)
        flow.candidate(state['candidate'])
        for ref in references(state['build']):
            ctx.verify(ref)
        stage = 'boot'
        environment = Probe(ctx.outputs)
        with environment.session():
            stage = 'setup'
            with app.open_device(ctx, environment, state) as device:
                stage = 'probe'
                runtime = flow.probe(state, device)
        stage = 'handoff'
        ref = handoff(ctx, 'observations.json', runtime)
        transfer(ctx, evidence, ['observations.json', *(r['path'] for r in references(runtime))])
        output(out, observation_sha=ref['sha256'])
    except Exception as error:
        # Exception messages can contain signed URLs or a private scenario identifier.
        reason = error.code if isinstance(error, Fault) and re.fullmatch('[A-Z][A-Z0-9_]{0,63}', error.code) else 'PROBE_UNAVAILABLE'
        ctx.write('probe-failure.json', dict(stage=stage, reason=reason))
        transfer(ctx, evidence, ['probe-failure.json'])
        raise
    finally:
        transfer(ctx, evidence, app.evidence_files(ctx))


def judge(flow, out):
    ctx, app, run = flow.ctx, flow.app, flow.run
    state = restore(ctx, 'state.json', os.getenv('STATE_SHA'))
    if state['verdict'] == 'matched':
        if not ctx.file('observations.json').is_file() or os.getenv('PROBE_OUTCOME', 'success') != 'success':
            state = dict(state, verdict='unavailable', phase='probe', origin='none', reason='PROBE_UNAVAILABLE')
            if ctx.file('probe-failure.json').is_file():
                state['proof'] = ctx.ref('probe-failure.json')
                failure = ctx.read(state['proof'])
                if re.fullmatch('[A-Z][A-Z0-9_]{0,63}', failure['reason']):
                    state['reason'] = failure['reason']
        else:
            runtime = restore(ctx, 'observations.json', os.getenv('OBSERVATION_SHA'))
            state = flow.judge(state, runtime)
    action = run.mutation(ctx.profile, state['verdict'], state['origin']) if state['phase'] == 'judge' else None
    if action:
        changes = flow.call('record', candidate=state['candidate'], action=action, reuseKey=state['reuseKey'],
                            proof=state['proof'], checkReport=state['check']['report'],
                            targetSha=identity()['sourceSha'])['changes']
        if changes:
            proposal = dict(result=report(state), action=action, changes=changes)
            ref = handoff(ctx, 'proposal.json', proposal)
            transfer(ctx, ARTIFACT / 'proposal', ['proposal.json', *(r['path'] for r in references(changes))])
            output(out, proposal_sha=ref['sha256'])
    attrs = app.outcome(ctx, state)
    plan = flow.plan_repair(state)
    allowed = plan is not None and plan['eligible']
    result = report(state)
    if allowed:
        authorization = dict(candidate=state['candidate'], context=plan['context'],
                             profileSha=fingerprint(ctx.profile))
        ref = handoff(ctx, 'repair-plan.json', authorization)
        transfer(ctx, ARTIFACT / 'result/repair',
                 [ref['path'], *(r['path'] for r in references(authorization))])
        output(out, repair_sha=ref['sha256'])
    elif plan is not None:
        result.update(repair='blocked', reason=plan['reason'])
        validate('result', result)
    ctx.write('result.json', result)
    transfer(ctx, ARTIFACT / 'result', ['result.json', *(r['path'] for r in references(result))])
    output(out, verdict=result['verdict'], origin=result['origin'], eligible=str(allowed).lower(), **attrs)
    summary(f"验收 {result['verdict']} · {result['phase']} · {result['reason']}")
    return result['verdict'] == 'verified' or allowed


def register(ctx, run, out):
    proposal = restore(ctx, 'proposal.json', os.environ['PROPOSAL_SHA'])
    result = validate('result', proposal['result'])
    action = run.mutation(ctx.profile, result['verdict'], result['origin'])
    if not action or proposal['action'] != action or result['phase'] != 'judge':
        raise ValueError('Unauthorized record change')
    status = records.publish(ctx, Path.cwd(), identity()['sourceSha'], action, proposal['changes'])
    output(out, record=status)
    summary(f'登记结果 {status}')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('stage', choices=['prepare', 'probe', 'judge', 'register'])
    stage = parser.parse_args().stage
    out = os.getenv('GITHUB_OUTPUT')
    profile = load_profile(os.environ['APP_ID'])
    run = admission(profile)
    ctx = Context(ROOT, ROOT, profile)
    ctx.outputs.mkdir(exist_ok=True, parents=True)
    if stage == 'register':
        register(ctx, run, out)
        return
    install_environment(stage)
    app = importlib.import_module('ci.adapter').APPS[profile['appId']]
    flow = Pipeline(ctx, app, run)
    if stage == 'prepare':
        try:
            prepare(flow, out)
        except Exception:
            if hasattr(app, 'prepare_error'):
                output(out, **app.prepare_error(ctx))
            raise
    elif stage == 'probe':
        probe(flow, out)
    elif not judge(flow, out):
        raise SystemExit(1)


if __name__ == '__main__':
    main()
