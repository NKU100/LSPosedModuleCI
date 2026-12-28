from pathlib import Path
import tempfile
import unittest

import yaml

from module_ci.contract import Context
from module_ci.command import ROOT, ARTIFACT, transfer


class WorkflowIntegrationTests(unittest.TestCase):
    def test_downloaded_smoke_manifest_is_where_judge_reads_it(self):
        workflow = Path(__file__).parents[1] / '.github/workflows/compatibility.yml'
        jobs = yaml.safe_load(workflow.read_text())['jobs']
        def transfer_root(job, action):
            return Path(next(s['with']['path'] for s in jobs[job]['steps']
                             if s.get('uses', '').startswith('actions/' + action + '-artifact@')
                             and s['with']['name'].endswith('-runtime-smoke')))
        with tempfile.TemporaryDirectory() as temp:
            source, target = Path(temp) / 'smoke', Path(temp) / 'result'
            ctx = Context(source / ROOT, source / ROOT, {})
            ctx.write('observations.json', {'off': 'a', 'on': 'b'})
            transfer(ctx, source / ARTIFACT / 'evidence/runtime-smoke', ['observations.json'])
            import shutil
            shutil.copytree(source / transfer_root('smoke', 'upload'), target / transfer_root('result','download'))
            self.assertTrue((target / ROOT / 'observations.json').is_file())

    def test_independent_patch_artifacts_cannot_shadow_initial_evidence(self):
        jobs = yaml.safe_load((Path(__file__).parents[1] / '.github/workflows/compatibility.yml').read_text())['jobs']
        producers = {s['with']['name'] for job in jobs.values() for s in job['steps']
                     if s.get('uses','').startswith('actions/upload-artifact')}
        consumers = {s['with']['name'] for job in jobs.values() for s in job['steps']
                     if s.get('uses','').startswith('actions/download-artifact')}
        for name in ('runtime-candidate-report-input-', 'runtime-redroid-inputs-', '-runtime-smoke'):
            artifact, = [key for key in producers if name in key]
            self.assertIn(artifact, consumers)
            self.assertIn('candidate_mode', artifact)
            self.assertIn('independent-', artifact)
        for field in ('badge_outcome', 'badge_build_outcome', 'badge_check_outcome'):
            self.assertIn(field, jobs['prepare']['outputs'])

    def test_independent_runtime_uses_the_tested_source(self):
        jobs = yaml.safe_load((Path(__file__).parents[1] / '.github/workflows/compatibility.yml').read_text())['jobs']
        for stage in ('prepare','smoke','result'):
            checkout = next(step for step in jobs[stage]['steps']
                            if step.get('uses','').startswith('actions/checkout'))
            if stage == 'smoke':
                # The device runs the original controller against the independently built module.
                self.assertNotIn('source_head', checkout['with']['ref'])
                self.assertIn('github.sha', checkout['with']['ref'])
            else:
                self.assertIn('inputs.source_head || github.sha', checkout['with']['ref'])
            self.assertFalse(checkout['with']['persist-credentials'])
