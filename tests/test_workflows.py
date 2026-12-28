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
