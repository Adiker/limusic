import unittest
from sync import latest_releases, version


class VersionTests(unittest.TestCase):
    def test_order(self):
        tags = ['v1.4.0-rc.9', 'v1.4.0-rc.10', 'v1.4.0', 'v1.3.10']
        self.assertEqual(sorted(tags, key=version), [tags[3], tags[0], tags[1], tags[2]])

    def test_only_supported_published_releases(self):
        releases = [{'tag_name': 'v1.4.0-rc.10', 'draft': False},
                    {'tag_name': 'v1.4.0', 'draft': True},
                    {'tag_name': 'beta', 'draft': False},
                    {'tag_name': 'v1.3.0', 'draft': False}]
        self.assertEqual([r['tag_name'] for r in latest_releases(releases)], ['v1.4.0-rc.10', 'v1.3.0'])
        self.assertEqual(latest_releases([{'tag_name': 'beta'}]), [])

    def test_checks_stable_when_newer_rc_is_already_included(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        import sync
        current = []

        def fake_git(*args, **kwargs):
            if args[0] == 'fetch':
                current[:] = [args[-1].split('/')[-1]]
            if args[0] == 'rev-parse':
                return SimpleNamespace(stdout=current[0], stderr='', returncode=0)
            if args[0] == 'merge-base':
                return SimpleNamespace(stdout='', stderr='', returncode=0 if current[0] == 'v1.5.0-rc.1' else 1)
            return SimpleNamespace(stdout='', stderr='', returncode=0)

        candidates = latest_releases([{'tag_name': 'v1.5.0-rc.1'}, {'tag_name': 'v1.4.2'}])
        with patch.object(sync, 'git', side_effect=fake_git):
            release, sha = sync.find_pending(candidates, 'base')
        self.assertEqual((release['tag_name'], sha), ('v1.4.2', 'v1.4.2'))

class FlowTests(unittest.TestCase):
    def setUp(self):
        import os
        from unittest.mock import patch
        self.env = patch.dict(os.environ, {'GITHUB_REPOSITORY': 'owner/fork', 'DEFAULT_BRANCH': 'master'})
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_older_unmerged_stable_is_reported_without_downgrade(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        import sync
        calls = []

        def fake_gh(*args):
            if args[0] == 'api':
                return '[[{"tag_name":"v1.4.2","html_url":"https://example.test/release"}]]'
            raise AssertionError(args)

        def fake_git(*args, **kwargs):
            calls.append(args)
            output = '[package]\nversion = "1.5.0-rc.1"' if args[0] == 'show' else 'sha\n'
            return SimpleNamespace(stdout=output, stderr='', returncode=1 if args[0] == 'merge-base' else 0)

        with patch.object(sync, 'gh', side_effect=fake_gh), patch.object(sync, 'git', side_effect=fake_git), patch.object(sync, 'notice') as issue:
            sync.main()
        self.assertIn('without downgrading', issue.call_args.args[1])
        self.assertFalse(any(c[0] == 'push' for c in calls))

    def test_conflict_does_not_push(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        import sync
        calls = []

        def result(stdout='', returncode=0):
            return SimpleNamespace(stdout=stdout, stderr='', returncode=returncode)

        def fake_gh(*args):
            if args[0] == 'api':
                return '[[{"tag_name":"v1.4.0-rc.10","html_url":"https://example.test/release"}]]'
            if args[:2] == ('pr', 'list'):
                return '[]'
            raise AssertionError(args)

        def fake_git(*args, **kwargs):
            calls.append(args)
            if args[:2] == ('rev-parse', 'FETCH_HEAD^{commit}'):
                return result('upstream-sha\n')
            if args[:2] == ('rev-parse', 'origin/master'):
                return result('base-sha\n')
            if args[0] == 'show':
                return result('[package]\nversion = "1.4.0-rc.4"')
            if args[:2] == ('merge-base', '--is-ancestor'):
                return result(returncode=1)
            if args[0] == 'merge' and '--no-ff' in args:
                return result(returncode=1)
            if args[:2] == ('diff', '--name-only'):
                return result('src/conflict.rs\n')
            return result()

        with patch.object(sync, 'gh', side_effect=fake_gh), patch.object(sync, 'git', side_effect=fake_git), patch.object(sync, 'notice') as issue:
            with self.assertRaisesRegex(RuntimeError, 'merge failed'):
                sync.main()
        self.assertIn('src/conflict.rs', issue.call_args.args[1])
        self.assertFalse(any(c[0] == 'push' for c in calls))

    def test_workflow_permission_rejection_reports_action_without_creating_pr(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        import sync
        calls = []

        def fake_gh(*args):
            calls.append(args)
            if args[0] == 'api':
                return '[[{"tag_name":"v1.5.0-rc.1","html_url":"https://example.test/release"}]]'
            if args[:2] == ('pr', 'list'):
                return '[]'
            raise AssertionError(args)

        def fake_git(*args, **kwargs):
            if args[0] == 'show':
                return SimpleNamespace(stdout='[package]\nversion = "1.4.1"', stderr='', returncode=0)
            if args[0] == 'push':
                return SimpleNamespace(stdout='', stderr='workflow update requires workflows permission', returncode=1)
            return SimpleNamespace(stdout='sha\n' if args[0] == 'rev-parse' else '',
                                   stderr='', returncode=1 if args[0] == 'merge-base' else 0)

        with patch.object(sync, 'gh', side_effect=fake_gh), patch.object(sync, 'git', side_effect=fake_git), patch.object(sync, 'notice') as issue:
            with self.assertRaisesRegex(RuntimeError, 'Unable to push'):
                sync.main()
        self.assertIn('UPSTREAM_SYNC_TOKEN', issue.call_args.args[1])
        self.assertFalse(any(c[:2] == ('pr', 'create') for c in calls))

    def test_existing_manual_sync_branch_is_not_overwritten(self):
        import json
        from unittest.mock import patch
        from types import SimpleNamespace
        import sync
        calls = []
        pr = {'number': 42, 'headRefName': 'codex/sync-upstream-1.5.0-rc.1',
              'headRefOid': 'manual', 'body': ''}

        def fake_gh(*args):
            if args[0] == 'api':
                return '[[{"tag_name":"v1.5.0-rc.2","html_url":"https://example.test/release"}]]'
            if args[:2] == ('pr', 'list'):
                return json.dumps([pr])
            raise AssertionError(args)

        def fake_git(*args, **kwargs):
            calls.append(args)
            if args[0] == 'show':
                return SimpleNamespace(stdout='[package]\nversion = "1.4.0-rc.4"', stderr='', returncode=0)
            return SimpleNamespace(stdout='sha\n' if args[0] == 'rev-parse' else '',
                                   stderr='', returncode=1 if args[0] == 'merge-base' else 0)

        with patch.object(sync, 'gh', side_effect=fake_gh), patch.object(sync, 'git', side_effect=fake_git), patch.object(sync, 'notice') as issue:
            sync.main()
        issue.assert_called_once()
        self.assertFalse(any(c[0] == 'push' for c in calls))

    def test_manual_changes_are_not_overwritten(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        import sync
        calls = []
        pr = {'number': 42, 'headRefName': sync.BRANCH, 'headRefOid': 'manual',
              'body': '<!-- upstream-sync {"head":"old"} -->'}

        def fake_gh(*args):
            if args[0] == 'api':
                return '[[{"tag_name":"v1.4.0-rc.10","html_url":"https://example.test/release"}]]'
            if args[:2] == ('pr', 'list'):
                import json
                return json.dumps([pr])
            raise AssertionError(args)

        def fake_git(*args, **kwargs):
            calls.append(args)
            if args[0] == 'show':
                return SimpleNamespace(stdout='[package]\nversion = "1.4.0-rc.4"', stderr='', returncode=0)
            output = 'upstream-sha\n' if args[0] == 'rev-parse' else ''
            return SimpleNamespace(stdout=output, stderr='', returncode=1 if args[0] == 'merge-base' else 0)

        with patch.object(sync, 'gh', side_effect=fake_gh), patch.object(sync, 'git', side_effect=fake_git), patch.object(sync, 'notice') as issue:
            sync.main()
        issue.assert_called_once()
        self.assertFalse(any(c[0] == 'push' for c in calls))


    def test_only_safe_superseded_bot_heads_are_reusable(self):
        import json
        from types import SimpleNamespace
        from unittest.mock import patch
        import sync
        old, old_base, old_upstream, current = (c * 40 for c in 'abcd')

        def result(stdout='', returncode=0):
            return SimpleNamespace(stdout=stdout, stderr='', returncode=returncode)

        repo = 'owner/fork'
        for case in ('safe', 'unrelated', 'modified', 'human', 'raced', 'missing_ancestry',
                     'different_parents', 'conflict'):
            with self.subTest(case=case):
                calls = []
                meta = {'head': old, 'base': old_base, 'upstream': old_upstream}
                pr = {
                    'user': {'login': 'some-user' if case == 'human' else 'github-actions[bot]'},
                    'head': {'ref': sync.BRANCH, 'sha': current if case == 'modified' else old,
                             'repo': {'full_name': 'another/fork' if case == 'unrelated' else repo}},
                    'body': '<!-- upstream-sync ' + json.dumps(meta) + ' -->'
                }

                def fake_gh(*args):
                    calls.append(('gh', *args))
                    if args[:2] == ('api', '--paginate'):
                        return '[[{"tag_name":"v1.5.0-rc.4","html_url":"https://example.test/rc4"}]]'
                    if args[:2] == ('pr', 'list'):
                        return '[]'
                    if args[:2] == ('api', '--method'):
                        self.assertIn('head=owner:' + sync.BRANCH, args)
                        return json.dumps([pr])
                    if args[:2] == ('pr', 'create'):
                        return ''
                    raise AssertionError(args)

                def fake_git(*args, **kwargs):
                    calls.append(('git', *args))
                    if args[:2] == ('rev-parse', 'origin/master'):
                        return result(current)
                    if args[:2] == ('rev-parse', 'FETCH_HEAD^{commit}'):
                        return result('e' * 40)
                    if args[:2] == ('rev-parse', 'FETCH_HEAD'):
                        return result(current if case == 'raced' else old)
                    if args[:2] == ('show', '-s'):
                        return result(f'{old_base} {current if case == "different_parents" else old_upstream}')
                    if args[0] == 'show':
                        return result('[package]\nversion = "1.5.0-rc.3"')
                    if args[0] == 'ls-remote':
                        return result(f'{old}\trefs/heads/{sync.BRANCH}\n')
                    if args[:2] == ('merge-base', '--is-ancestor'):
                        return result(returncode=0 if args[2] == old_upstream and case != 'missing_ancestry' else 1)
                    if args[:2] == ('merge', '--no-ff'):
                        return result(returncode=1 if case == 'conflict' else 0)
                    if args[:2] == ('rev-parse', 'HEAD'):
                        return result('f' * 40)
                    return result()

                with patch.object(sync, 'gh', side_effect=fake_gh), patch.object(sync, 'git', side_effect=fake_git), patch.object(sync, 'notice'):
                    if case == 'safe':
                        sync.main()
                    else:
                        with self.assertRaisesRegex(RuntimeError, 'merge failed' if case == 'conflict' else 'refusing to overwrite'):
                            sync.main()
                pushes = [c for c in calls if c[:2] == ('git', 'push')]
                if case == 'safe':
                    self.assertEqual(len(pushes), 1)
                    self.assertIn(f'--force-with-lease=refs/heads/{sync.BRANCH}:{old}', pushes[0])
                else:
                    self.assertFalse(pushes)


if __name__ == '__main__':
    unittest.main()
