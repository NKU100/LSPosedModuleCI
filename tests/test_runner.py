import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from module_ci.command import admission, report, handoff, restore, install_environment
from module_ci.contract import Context, validate
from module_ci.host import signer
from tests.test_flow import PROFILE

ENV = dict(GITHUB_REPOSITORY='owner/repo', GITHUB_REF='refs/heads/main', GITHUB_ACTOR='owner',
           GITHUB_TRIGGERING_ACTOR='owner', GITHUB_EVENT_NAME='schedule', GITHUB_RUN_ID='137',
           GITHUB_RUN_ATTEMPT='1', GITHUB_SHA='a'*40, FRAMEWORK_SHA='d'*40, APP_ID='sample', OPERATION='track')


class RunnerTests(TestCase):
    def test_credentials_never_enter_business_handlers(self):
        with patch.dict(os.environ, dict(ENV, GH_TOKEN='write', GITHUB_TOKEN='repo', CODEX_AUTH_JSON='auth',
                                        RUNTIME_TARGET='target', GITHUB_OUTPUT='/private/output'), clear=True):
            install_environment('prepare')
            self.assertFalse(set(os.environ) & {'GH_TOKEN','GITHUB_TOKEN','CODEX_AUTH_JSON','RUNTIME_TARGET','GITHUB_OUTPUT'})

    def test_only_device_gets_runtime_target(self):
        with patch.dict(os.environ, dict(ENV, RUNTIME_TARGET='sample'), clear=True):
            install_environment('probe')
            self.assertEqual(os.environ['RUNTIME_TARGET'], 'sample')

    def test_artifact_cannot_be_replayed_across_app_or_commit(self):
        with TemporaryDirectory() as tmp, patch.dict(os.environ, ENV, clear=True):
            ctx = Context(Path(tmp), Path(tmp), PROFILE)
            state = dict(verdict='matched')
            handoff(ctx, 'state.json', state)
            self.assertEqual(restore(ctx, 'state.json'), state)
            for key in ('GITHUB_REPOSITORY','GITHUB_RUN_ID','GITHUB_SHA','FRAMEWORK_SHA','APP_ID'):
                with patch.dict(os.environ, {key:'99'}), self.assertRaises(ValueError):
                    restore(ctx, 'state.json')
            with patch.dict(os.environ, {'GITHUB_RUN_ATTEMPT':'2'}):
                self.assertEqual(restore(ctx, 'state.json'), state)

    def test_no_private_fields_in_terminal_result(self):
        with patch.dict(os.environ, ENV, clear=True):
            state = dict(verdict='unavailable', phase='probe', origin='none', reason='NETWORK_ERROR',
                         aid='private', credential='never', candidate={'url':'private-url'})
            result = report(state)
            validate('result', result)
            self.assertNotIn('private', json.dumps(result))
            self.assertNotIn('never', json.dumps(result))

    def test_unknown_source_cannot_be_selected_as_checkpoint(self):
        with patch.dict(os.environ, dict(ENV, CANDIDATE_MODE='checkpoint'), clear=True):
            with self.assertRaises(ValueError):
                admission(PROFILE)

    def test_signer_requires_exactly_one_pinned_signer(self):
        cert = 'Signer #1 certificate SHA-256 digest: ' + 'a'*64
        self.assertEqual(signer(cert, PROFILE), 'a'*64)
        for lines in [cert+'\nSigner #2 certificate SHA-256 digest: '+'b'*64, '', cert.replace('a'*64, 'f'*64)]:
            with self.assertRaises(ValueError):
                signer(lines, PROFILE)

    def test_standalone_host_and_apk_tools_need_no_jsonschema_install(self):
        import subprocess
        import sys
        subprocess.run([sys.executable, '-S', '-c',
                        'from module_ci import apk_inputs, redroid, adaptation, prepare_dexkit'], check=True)

    def test_artifact_and_checkpoint_inputs_cannot_be_combined(self):
        inputs = dict(ENV, OPERATION='verify', CANDIDATE_MODE='artifact', SOURCE_HEAD='f'*40,
                      CANDIDATE_ARTIFACT='candidate', MODULE_RUN_ID='83')
        with patch.dict(os.environ, inputs, clear=True):
            admission(PROFILE)
            for key in ('CHECKPOINT_KEY', 'CHECKPOINT_RUN_ID'):
                with patch.dict(os.environ, {key:'12'}), self.assertRaises(ValueError):
                    admission(PROFILE)

    def test_job_bindings_cannot_be_omitted_on_github(self):
        with TemporaryDirectory() as tmp, patch.dict(os.environ, dict(ENV, GITHUB_ACTIONS='true'), clear=True):
            ctx = Context(Path(tmp), Path(tmp), PROFILE)
            ref = handoff(ctx, 'state.json', {'verdict': 'matched'})
            self.assertEqual(restore(ctx, 'state.json', ref['sha256']), {'verdict': 'matched'})
            with self.assertRaises(ValueError):
                restore(ctx, 'state.json', '')

    def test_device_setup_failures_always_have_a_private_data_free_artifact(self):
        from types import SimpleNamespace
        from module_ci import command
        with TemporaryDirectory() as tmp, patch.dict(os.environ, ENV, clear=True):
            root = Path(tmp)
            ctx = Context(root, root, PROFILE)
            handoff(ctx,'state.json',dict(verdict='matched',build={}))
            def unavailable(context, state):
                raise OSError('sensitive business target')
            flow=SimpleNamespace(ctx=ctx,app=SimpleNamespace(restore=unavailable,evidence_files=lambda ctx:[]))
            with patch.object(command,'ARTIFACT',root/'artifacts'), self.assertRaises(OSError):
                command.probe(flow,None)
            path=root/'artifacts/evidence/runtime-smoke/probe-failure.json'
            self.assertEqual(json.loads(path.read_text()),dict(stage='restore', reason='PROBE_UNAVAILABLE'))
