from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from module_ci.publication import Tracking, publish_draft, validate_managed_pr, owner_comments


class PublicationTests(unittest.TestCase):
    def setUp(self):
        self.tracker = Tracking(('example-module', 'old-label'))
        self.issue = dict(number=7, state='open', user=dict(login='github-actions[bot]', type='Bot'),
                          labels=[dict(name='old-label')], body='<!-- old-label:chat-42 -->')
        self.pr = dict(headRefName='adapt/key', state='OPEN', author=dict(login='owner'),
                       baseRefName='main', body='tracks #7', headRefOid='a'*40)

    def test_tracks_only_bot_issues_for_the_selected_app(self):
        untrusted = [dict(self.issue, number=1, user=dict(login='owner', type='User')),
                     dict(self.issue, number=2, pull_request={}),
                     dict(self.issue, number=3, labels=[]),
                     dict(self.issue, number=4, body='<!-- old-label:other-42 -->')]
        self.assertIsNone(self.tracker.pending_attempt(untrusted, 'chat'))
        self.assertEqual(self.tracker.pending_attempt(untrusted + [self.issue], 'chat'), self.issue)
        self.assertEqual(self.tracker.existing_attempt(untrusted + [self.issue], 'chat-42'), self.issue)
        with self.assertRaises(ValueError):
            self.tracker.existing_attempt([self.issue, self.issue], 'chat-42')

    def test_only_new_owner_feedback_is_forwarded(self):
        comments = [dict(id=i, user=dict(login='owner', type='User'), body=str(i)) for i in range(1,4)]
        comments.append(dict(id=4, user=dict(login='other', type='User'), body='not an instruction'))
        self.assertEqual([r['id'] for r in owner_comments(comments,'owner',1)], [2,3])

    def test_draft_must_still_be_the_expected_pr_and_commit(self):
        validate_managed_pr(self.pr,'adapt/key','owner/module',7,'a'*40)
        for kwargs in [dict(headRefOid='b'*40),dict(state='CLOSED'),dict(isCrossRepository=True),
                       dict(author=dict(login='someone')),dict(body='tracks #8'),dict(headRefName='main')]:
            with self.assertRaises(ValueError):
                validate_managed_pr(dict(self.pr,**kwargs),'adapt/key','owner/module',7,'a'*40)

    def test_new_draft_never_marks_ready_and_existing_branch_is_leased(self):
        with tempfile.TemporaryDirectory() as tmp, patch('subprocess.run') as run, \
                patch('subprocess.check_output',return_value=b'e'*40), \
                patch('module_ci.publication.patch_tree', return_value='e'*40):
            directory = Path(tmp)
            gh = Mock(return_value='url')
            for prior in [None, dict(self.pr,url='url',isDraft=False)]:
                run.reset_mock()
                gh.reset_mock()
                publish_draft('owner/module', directory, directory, 'adapt/key', prior, 'title',
                              directory/'body', ('test','test@example.invalid'), gh, expected_tree='e'*40)
                calls = [call.args for call in gh.call_args_list]
                pushes = [r.args[0] for r in run.call_args_list if r.args[0][:2]==['git','push']]
                self.assertEqual(len(pushes),1)
                self.assertEqual(pushes[0][-1], 'HEAD:refs/heads/adapt/key')
                if prior:
                    self.assertIn('--force-with-lease=refs/heads/adapt/key:' + 'a'*40,pushes[0])
                    self.assertIn('--undo',calls[0])
                    self.assertEqual(calls[-1][1], 'edit')
                else:
                    self.assertIn('--draft',calls[0])
                    self.assertNotIn('ready', calls[0])

    def test_replaced_patch_never_changes_a_pr_or_pushes(self):
        with tempfile.TemporaryDirectory() as tmp, patch('subprocess.run') as run, \
                patch('subprocess.check_output', return_value=b'c'*40), \
                patch('module_ci.publication.patch_tree', return_value='c'*40):
            directory = Path(tmp)
            for expected in ('', 'd'*40):
                gh = Mock()
                with self.assertRaisesRegex(ValueError, 'reviewed tree'):
                    publish_draft('owner/module', directory, directory, 'adapt/key',
                                  dict(self.pr,url='url',isDraft=False), 'title', directory/'body',
                                  ('test','test@example.invalid'), gh, expected_tree=expected)
                self.assertFalse(any(r.args[0][1] in ('commit', 'push') for r in run.call_args_list))
                gh.assert_not_called()

    def test_failed_draft_conversion_leaves_the_checkout_on_its_original_branch(self):
        with tempfile.TemporaryDirectory() as tmp, patch('subprocess.run') as run, \
                patch('subprocess.check_output', return_value=b'a'*40), \
                patch('module_ci.publication.patch_tree', return_value='a'*40):
            directory = Path(tmp)
            gh = Mock(side_effect=RuntimeError('draft failed'))
            with self.assertRaisesRegex(RuntimeError, 'draft failed'):
                publish_draft('owner/module', directory, directory, 'adapt/key',
                              dict(self.pr, url='url', isDraft=False), 'title', directory/'body',
                              ('test', 'test@example.invalid'), gh, expected_tree='a'*40)
            run.assert_not_called()
