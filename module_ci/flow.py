"""One compatibility pipeline. APK matching and historical regression precede every build."""
from .contract import Fault, fingerprint, invoke, message, validate, verify_response
from .policy import decision, repair_allowed


class Pipeline:
    def __init__(self, ctx, app, run):
        self.ctx, self.app, self.run = ctx, app, run
        self.profile = validate('profile', ctx.profile)
        run.validate(self.profile)

    def call(self, operation, **payload):
        req = message(self.profile['appId'], operation, payload)
        return verify_response(req, invoke(req, self.ctx, self.app))

    def candidate(self, candidate):
        validate('candidate', candidate)
        identity = candidate['identity']
        if (candidate['signerSha256'] not in self.profile['signers'] or
                identity['packageName'] != self.profile['packageName']):
            raise ValueError('Unexpected package or signing certificate')
        refs = self.ctx.read(candidate['bundle'])['apks']
        if [ref['sha256'] for ref in refs] != [row['sha256'] for row in identity['apkFiles']]:
            raise ValueError('APK bundle does not match ordered candidate identity')
        for ref in refs:
            self.ctx.verify(ref)

    def prepare(self, candidate, validation_key):
        self.candidate(candidate)
        check = self.call('check', candidate=candidate)
        outcome = decision(self.profile, check['candidate'], check['regression'])
        key = fingerprint([candidate['identity'], candidate['signerSha256'], candidate['abi'],
                           self.profile, validation_key, check['checkKey']])
        state = dict(candidate=candidate, check=check, reuseKey=key, phase='check',
                     verdict=outcome, reason=check['reason'], origin='fresh', proof=check['report'])
        if outcome != 'matched':
            if outcome == 'unavailable':
                state.update(origin='none')
            if outcome != 'incompatible':
                state.update(reason='REGRESSION_' + check['regression'].upper())
            return state
        inputs = dict(candidate=candidate, checkReport=check['report'])
        if self.run.reusable(self.profile):
            lookup = self.call('lookup', **inputs, reuseKey=key)
            if lookup['hit']:
                state.update(verdict='verified', origin='reused', phase='lookup',
                             reason='ACCEPTANCE_REUSED', proof=lookup['proof'], recordId=lookup['recordId'])
                return state
        state['build'] = self.call('build', **inputs, variant='hosted')
        self.candidate(candidate)
        return state

    def plan_repair(self, state):
        if not repair_allowed(self.run, self.profile, state['verdict']):
            return None
        check = state['check']
        static = decision(self.profile, check['candidate'], check['regression'])
        expected = {'check': 'incompatible', 'judge': 'matched'}
        if state['origin'] != 'fresh' or static != expected.get(state['phase']):
            raise ValueError('A repair requires a fresh rejection after historical checks')
        self.candidate(state['candidate'])
        return self.call('planRepair', phase=state['phase'], candidate=state['candidate'],
                         checkReport=check['report'], proof=state['proof'])

    def probe(self, state, device):
        if state['verdict'] != 'matched' or state['phase'] != 'check':
            raise ValueError('Only a fresh static match may start a device')
        self.candidate(state['candidate'])
        payload = dict(candidate=state['candidate'], checkReport=state['check']['report'], **state['build'])
        observed, states = {}, {}
        self.ctx.device = device
        for phase, key in [('off', 'baseline'), ('on', 'enabled')]:
            control = states[phase] = device.ensure(phase)
            if control['enabled'] is not (phase == 'on'):
                raise Fault('unavailable', 'MODULE_CONTROL_UNCONFIRMED')
            result = self.call('probe', **payload, phase=phase, **observed)
            observed[key] = result['observations']
        report = {'states': states, 'module': payload['module'], 'identity': payload['candidate']['identity'],
                  'checkReport': payload['checkReport'], **observed}
        return dict(deviceReport=self.ctx.write('device.json', report), **observed)

    def judge(self, state, runtime):
        common = dict(candidate=state['candidate'], module=state['build']['module'],
                      checkReport=state['check']['report'])
        device = self.ctx.read(runtime['deviceReport'])
        if (state['verdict'] != 'matched' or device['identity'] != common['candidate']['identity']
                or device['states']['off']['enabled'] is not False or device['states']['on']['enabled'] is not True
                or any(device[key] != common[key] for key in ('module', 'checkReport'))
                or any(device[key] != runtime[key] for key in ('baseline', 'enabled'))):
            raise ValueError('Observations do not match the prepared candidate')
        result = self.call('judge', **common, **runtime)
        return dict(state, **result, phase='judge',
                    origin='none' if result['verdict'] == 'unavailable' else 'fresh')
