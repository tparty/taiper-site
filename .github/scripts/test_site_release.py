import copy
import hashlib
import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch
from site_release import select, selected_site, pack, unpack, admit, admit_main, deploy, deployment_config, verify_main_protection, verify_assets, deployment_tool, deployment_tokens
from subprocess import CompletedProcess


class SiteReleaseTests(unittest.TestCase):
    def setUp(self):
        mode = patch.dict('os.environ', {'SITE_RELEASE_MODE': 'tag'})
        mode.start(); self.addCleanup(mode.stop)
        worker = patch('site_release.build_worker', return_value={'source':'export default {fetch(){return new Response("fixture")}}', 'origin':'https://example.org','routes':['/']})
        worker.start(); self.addCleanup(worker.stop)
        delivery = patch('site_release.verify_delivery'); delivery.start(); self.addCleanup(delivery.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / 'site.json').write_text('{"origin":"https://example.org"}')
        self.site = {'id':'example','version':'0.1.0','account':'a'*32,'zone':'c'*32,'worker':'example-site',
            'environment':'site-production-example','origin':'https://example.org','domain':'example.org',
            'siteConfig':'site.json','appDirectory':'.','assetDirectory':'public','documentDirectory':'site','buildKind':'single'}
        self.contract = {'schemaVersion':1,'repository':'example/site','defaultBranch':'main',
                         'requiredWorkflows':['ci.yml'],'sites':[self.site]}
        self.env = {'GITHUB_SHA':'b'*40,'GITHUB_REPOSITORY':'example/site','GITHUB_REF_TYPE':'tag'}

    def test_exact_site_version_and_owned_origin(self):
        self.assertEqual(select(self.root,self.contract,'site/example/v0.1.0'),self.site)
        for tag in ['v0.1.0','site/other/v0.1.0','site/example/v0.2.0']:
            with self.assertRaises(ValueError): select(self.root,self.contract,tag)
        (self.root / 'site.json').write_text('{"origin":"https://other.example"}')
        with self.assertRaises(ValueError):select(self.root,self.contract,'site/example/v0.1.0')

    def test_main_admission_requires_successful_owner_ci_and_current_head(self):
        sha = 'b' * 40
        event = {'repository': {'full_name': 'example/site'}, 'workflow_run': {
            'head_repository': {'full_name': 'example/site'}, 'head_sha': sha,
            'head_branch': 'main', 'event': 'push', 'status': 'completed',
            'conclusion': 'success', 'run_attempt': 1, 'path': '.github/workflows/site.yml'}}
        event_file = self.root / 'event.json'
        env = {'GITHUB_REPOSITORY': 'example/site', 'GITHUB_EVENT_NAME': 'workflow_run',
               'GITHUB_EVENT_PATH': str(event_file), 'SITE_RELEASE_SOURCE_SHA': sha,
               'GH_TOKEN': 'synthetic'}
        contract = {**self.contract, 'requiredWorkflows': ['site.yml']}
        ci = {'workflow_runs': [{'path': '.github/workflows/site.yml', 'event': 'push',
              'head_branch': 'main', 'status': 'completed', 'conclusion': 'success'}]}
        def run(value, current=sha, runs=ci):
            event_file.write_text(json.dumps(value))
            with patch('site_release.subprocess.check_output', return_value=sha + '\n'), \
                    patch('site_release.request', side_effect=[{'object': {'sha': current}}, runs]):
                admit_main(self.root, contract, env)
        run(event)
        for key, value in [('head_branch', 'other'), ('conclusion', 'failure'),
                           ('head_sha', 'c' * 40), ('run_attempt', 2),
                           ('head_repository', {'full_name': 'other/site'})]:
            invalid = copy.deepcopy(event); invalid['workflow_run'][key] = value
            with self.assertRaises(ValueError): run(invalid)
        with self.assertRaises(ValueError): run(event, current='c' * 40)
        with self.assertRaises(ValueError): run(event, runs={'workflow_runs': []})

    def test_main_build_selection_uses_the_registered_site(self):
        self.assertEqual(selected_site(self.root, self.contract, {'SITE_RELEASE_MODE': 'main'}), self.site)
        with self.assertRaises(ValueError):
            selected_site(self.root, {**self.contract, 'sites': [self.site, self.site]}, {'SITE_RELEASE_MODE': 'main'})

    def test_deployment_config_preserves_existing_routing(self):
        config = deployment_config(self.site, {'worker': {'routes': ['/docs']}})
        self.assertNotIn('routes', config)
        self.assertNotIn('route', config)
        self.assertFalse(config['workers_dev'])
        self.assertFalse(config['preview_urls'])
        self.assertEqual(config['assets']['run_worker_first'], ['/docs'])

    def test_automatic_release_requires_pull_requests_and_all_declared_checks(self):
        contract = {**self.contract, 'requiredChecks': ['policy', 'site']}
        rules = [{'type': 'pull_request'}, {'type': 'required_status_checks', 'parameters': {
            'required_status_checks': [{'context': 'policy'}, {'context': 'site'}]}}]
        with patch('site_release.request', return_value=rules):
            verify_main_protection(contract, 'synthetic')
        for bad in [[], rules[:1], [rules[1]], [rules[0], {'type': 'required_status_checks', 'parameters': {'required_status_checks': [{'context': 'policy'}]}}]]:
            with patch('site_release.request', return_value=bad), self.assertRaises(ValueError):
                verify_main_protection(contract, 'synthetic')
        with self.assertRaises(ValueError): verify_main_protection(self.contract, 'synthetic')

    def test_automatic_release_requires_pull_requests_and_all_declared_checks(self):
        contract = {**self.contract, 'requiredChecks': ['policy', 'site']}
        metadata = {'ruleset_id': 1, 'ruleset_source_type': 'Repository', 'ruleset_source': 'example/site'}
        rules = [{**metadata, 'type': 'pull_request'}, {**metadata, 'type': 'required_status_checks', 'parameters': {
            'required_status_checks': [{'context': 'policy'}, {'context': 'site'}]}}]
        with patch('site_release.request', side_effect=[rules, {'enforcement': 'active', 'bypass_actors': []}, {'enforcement': 'active', 'bypass_actors': []}]):
            verify_main_protection(contract, 'synthetic')
        for bad in [[], rules[:1], [rules[1]], [rules[0], {'type': 'required_status_checks', 'parameters': {'required_status_checks': [{'context': 'policy'}]}}]]:
            with patch('site_release.request', return_value=bad), self.assertRaises(ValueError):
                verify_main_protection(contract, 'synthetic')
        with self.assertRaises(ValueError): verify_main_protection(self.contract, 'synthetic')
        with patch('site_release.request', side_effect=[rules, {'enforcement': 'active', 'bypass_actors': [{'actor_id': 1}]}]), self.assertRaises(ValueError):
            verify_main_protection(contract, 'synthetic')


    def test_output_traversal_symlink_and_environment_output_injection_rejected(self):
        for key,value in [('assetDirectory','../public'),('appDirectory','./\nother=bad'),('environment','site-production-x\nother=bad')]:
            contract=copy.deepcopy(self.contract);contract['sites'][0][key]=value
            with self.assertRaises(ValueError):select(self.root,contract,'site/example/v0.1.0')
        (self.root/'public').mkdir();(self.root/'public/index.html').symlink_to(self.root/'site.json')
        with self.assertRaises(ValueError):pack(self.root,self.site,'b'*40,self.root/'archive')

    def prepare(self):
        (self.root/'public').mkdir();(self.root/'public/index.html').write_text('<h1>Approved</h1>')
        digest=pack(self.root,self.site,'b'*40,self.root/'archive')
        return self.root/'archive/site.tgz',digest

    def test_archive_binds_all_asset_bytes_to_immutable_source_and_target(self):
        archive,digest=self.prepare();receipt=unpack(archive,digest,self.root/'verified')
        self.assertEqual(receipt['source'],'b'*40);self.assertEqual(receipt['site'],self.site)
        self.assertIn('.well-known/release.json',receipt['files'])
        with self.assertRaises(ValueError):unpack(archive,'c'*64,self.root/'bad')
        with self.assertRaises(ValueError):unpack(archive,digest,self.root/'verified')

    def test_archive_links_and_traversal_rejected_before_extraction(self):
        for name in ['../outside','assets/../../outside','/outside']:
            archive=self.root/'bad.tgz'
            with tarfile.open(archive,'w:gz') as out:
                info=tarfile.TarInfo(name);info.size=1;out.addfile(info,io.BytesIO(b'x'))
            digest=hashlib.sha256(archive.read_bytes()).hexdigest()
            with self.assertRaises(ValueError):unpack(archive,digest,self.root/'never-created')
            self.assertFalse((self.root/'never-created').exists())

    def test_source_admission_rejects_foreign_owner_before_git_or_network(self):
        with patch('site_release.subprocess.run') as run,patch('site_release.request') as request:
            with self.assertRaises(ValueError):admit(self.root,self.contract,{**self.env,'GITHUB_REPOSITORY':'fork/site'})
            run.assert_not_called();request.assert_not_called()

    def test_unprotected_environment_cannot_reach_cloudflare_or_deployment(self):
        _,digest=self.prepare()
        with patch.dict('os.environ',{**self.env,'GH_TOKEN':'synthetic-test-token'}),patch('site_release.request',return_value={'protection_rules':[]}) as request,patch('site_release.subprocess.run') as run:
            with self.assertRaises(ValueError):deploy(self.root,self.contract,self.site,self.root/'archive',digest)
            self.assertEqual(request.call_count,1);run.assert_not_called()

    def provider(self, already):
        def response(url, token=None):
            if '/environments/' in url:
                return {'protection_rules':[{'type':'required_reviewers','reviewers':[{'id':1}]}]}
            if url.endswith('/zones/'+'c'*32):
                return {'success':True,'result':{'name':'example.org','account':{'id':'a'*32},'status':'active'}}
            if '/dns_records?' in url:
                return {'success':True,'result':[],'result_info':{'total_pages':1}}
            if url.endswith('/domains'):
                return {'success':True,'result':[{'id':'domain','hostname':'example.org','service':'example-site','environment':'production'}]}
            if url.endswith('/deployments'):
                return {'success':True,'result':{'deployments':[{'versions':[{'version_id':'version','percentage':100}]}]}}
            if url.endswith('/subdomain'):
                return {'success':True,'result':{'enabled':False,'previews_enabled':False}}
            if url=='https://example.org/.well-known/release.json':
                return {'site':'example','purpose':'production','source_sha':'b'*40 if already else 'a'*40,**({'version':'0.1.0'} if already else {})}
            raise AssertionError('Unexpected API: '+url)
        return response

    def test_rerun_with_old_remote_marker_cannot_repeat_unknown_deployment(self):
        _,digest=self.prepare()
        env={**self.env,'GH_TOKEN':'synthetic-test-token','CLOUDFLARE_API_TOKEN':'synthetic-fixture-token','GITHUB_EVENT_NAME':'push','GITHUB_RUN_ATTEMPT':'2'}
        with patch.dict('os.environ',env),patch('site_release.request',side_effect=self.provider(False)),patch('site_release.subprocess.run') as run:
            with self.assertRaises(ValueError):deploy(self.root,self.contract,self.site,self.root/'archive',digest)
            run.assert_not_called()

    def test_new_main_commit_can_deploy_with_the_same_version(self):
        _, digest = self.prepare()
        provider = self.provider(False)
        provider_calls = []
        def response(url, token=None):
            if url == 'https://example.org/.well-known/release.json':
                return {'site': 'example', 'purpose': 'production', 'source_sha': 'a' * 40, 'version': '0.1.0'}
            self.assertEqual(token, 'synthetic-reader')
            provider_calls.append(url)
            return provider(url, token)
        env = {**self.env, 'SITE_RELEASE_MODE': 'main', 'SITE_RELEASE_SOURCE_SHA': 'b' * 40,
               'GH_TOKEN': 'synthetic', 'CLOUDFLARE_API_TOKEN': 'legacy-token',
               'CLOUDFLARE_WORKER_DEPLOY_TOKEN': 'synthetic-writer', 'CLOUDFLARE_OBSERVE_TOKEN': 'synthetic-reader',
               'GITHUB_EVENT_NAME': 'workflow_run', 'GITHUB_RUN_ATTEMPT': '1'}
        with patch.dict('os.environ', env), patch('site_release.request', side_effect=response), \
                patch('site_release.admit_main') as admission, patch('site_release.verify_main_protection'), patch('site_release.verify_assets'), \
                patch('site_release.deployment_tool', return_value=self.root/'wrangler'), \
                patch('site_release.subprocess.run') as run:
            deploy(self.root, self.contract, self.site, self.root/'archive', digest)
            admission.assert_called_once(); run.assert_called_once()
            child_env = run.call_args.kwargs['env']
            self.assertEqual(child_env['CLOUDFLARE_API_TOKEN'], 'synthetic-writer')
            for name in ['CLOUDFLARE_OBSERVE_TOKEN', 'CLOUDFLARE_WORKER_DEPLOY_TOKEN', 'GH_TOKEN']:
                self.assertNotIn(name, child_env)
            self.assertNotIn('synthetic-reader', child_env.values())
            self.assertNotIn('legacy-token', child_env.values())
        self.assertEqual(sum(u.endswith('/subdomain') for u in provider_calls), 2)

    def test_main_tokens_fail_closed_without_both_distinct_credentials(self):
        legacy = {'CLOUDFLARE_API_TOKEN': 'legacy'}
        self.assertEqual(deployment_tokens(False, legacy), ('legacy', 'legacy'))
        for env in [legacy, {**legacy, 'CLOUDFLARE_WORKER_DEPLOY_TOKEN': 'writer'},
                    {**legacy, 'CLOUDFLARE_OBSERVE_TOKEN': 'reader'},
                    {'CLOUDFLARE_WORKER_DEPLOY_TOKEN': 'same', 'CLOUDFLARE_OBSERVE_TOKEN': 'same'}]:
            with self.assertRaises(ValueError):
                deployment_tokens(True, env)

    def test_matching_production_is_verified_without_redeployment_on_manual_recovery(self):
        _,digest=self.prepare()
        env={**self.env,'GH_TOKEN':'synthetic-test-token','CLOUDFLARE_API_TOKEN':'synthetic-fixture-token','GITHUB_EVENT_NAME':'workflow_dispatch','GITHUB_RUN_ATTEMPT':'2'}
        with patch.dict('os.environ',env),patch('site_release.request',side_effect=self.provider(True)),patch('site_release.verify_assets') as verify,patch('site_release.subprocess.run') as run:
            deploy(self.root,self.contract,self.site,self.root/'archive',digest)
            verify.assert_called_once();run.assert_not_called()
        self.assertTrue(json.loads((self.root/'archive/acceptance.json').read_text())['verify_only'])

    def test_deployment_tool_must_be_pinned_locked_and_executable(self):
        (self.root/'package.json').write_text('{"devDependencies":{"wrangler":"4.149.0"}}')
        with self.assertRaises(ValueError):deployment_tool(self.root,self.site)
        (self.root/'pnpm-lock.yaml').write_text('lockfileVersion: 9.0')
        binary=self.root/'node_modules/.bin/wrangler';binary.parent.mkdir(parents=True)
        binary.write_text('#!/bin/sh\nexit 0\n')
        with self.assertRaises(ValueError):deployment_tool(self.root,self.site)
        binary.chmod(0o700)
        self.assertEqual(deployment_tool(self.root,self.site),binary)
        (self.root/'package.json').write_text('{"devDependencies":{"wrangler":"latest"}}')
        with self.assertRaises(ValueError):deployment_tool(self.root,self.site)

    def test_missing_tool_stops_before_operation_record_or_subprocess(self):
        _,digest=self.prepare()
        (self.root/'package.json').write_text('{"devDependencies":{}}')
        env={**self.env,'GH_TOKEN':'synthetic-test-token','CLOUDFLARE_API_TOKEN':'synthetic-fixture-token','GITHUB_EVENT_NAME':'push','GITHUB_RUN_ATTEMPT':'1'}
        with patch.dict('os.environ',env),patch('site_release.request',side_effect=self.provider(False)),patch('site_release.subprocess.run') as run:
            with self.assertRaises(ValueError):deploy(self.root,self.contract,self.site,self.root/'archive',digest)
            run.assert_not_called()
        self.assertFalse((self.root/'archive/operation.json').exists())

    def test_asset_readback_accepts_only_prepared_bytes_after_bounded_stale_reads(self):
        expected={'404.html':hashlib.sha256(b'approved fallback').hexdigest()}
        responses=[CompletedProcess([],0,b'stale page'),CompletedProcess([],0,b'approved fallback')]
        with patch('site_release.subprocess.run',side_effect=responses) as run,patch('site_release.time.sleep'):
            verify_assets('https://example.org',expected)
            self.assertEqual(run.call_count,2)
        with patch('site_release.subprocess.run',return_value=CompletedProcess([],0,b'wrong bytes')) as run,patch('site_release.time.sleep'):
            with self.assertRaises(ValueError):verify_assets('https://example.org',expected)
            self.assertEqual(run.call_count,5)


class AgentDeliveryTests(unittest.TestCase):
    def test_entry_builder_refuses_wrong_origin_and_platform_rule_overflow(self):
        from site_release import build_worker
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            site = {'appDirectory':'.', 'documentDirectory':'site', 'origin':'https://example.org'}
            good = {'source':'export default {}', 'origin':'https://example.org', 'routes':['/']}
            for value in [dict(good, origin='https://other.example'), dict(good, routes=['/p'+str(n) for n in range(101)])]:
                with patch('site_release.subprocess.run', return_value=CompletedProcess([],0,json.dumps(value),'')):
                    with self.assertRaises(ValueError):build_worker(root, site)

    def test_inner_entry_hash_is_required_even_if_outer_archive_hash_matches(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);(root/'public').mkdir();(root/'public/index.html').write_text('approved')
            site={'id':'example','domain':'example.org','version':'0.1.0','assetDirectory':'public'}
            with patch('site_release.build_worker',return_value={'source':'reviewed entry','routes':['/']}):
                pack(root,site,'b'*40,root/'release')
            modified=root/'modified.tgz'
            with tarfile.open(root/'release/site.tgz') as original, tarfile.open(modified,'w:gz') as target:
                for member in original:
                    content=b'changed entry' if member.name=='worker.mjs' else original.extractfile(member).read() if member.isfile() else None
                    if content is not None:member.size=len(content)
                    target.addfile(member,io.BytesIO(content) if content is not None else None)
            with self.assertRaises(ValueError):unpack(modified,hashlib.sha256(modified.read_bytes()).hexdigest(),root/'verified')

    def test_negotiated_readback_rejects_html_and_stale_markdown(self):
        from site_release import verify_delivery
        body=b'# Public guide'
        receipt={'files':{'raw/index.md':hashlib.sha256(body).hexdigest()},'worker':{'routes':['/']}}
        class Reply:
            status=200
            def __init__(self,url,text,mime):
                self.url=url;self.text=text;self.headers={'Content-Type':mime,'Vary':'Accept','Content-Signal':'ai-train=yes'}
            def read(self,_limit):return self.text
            def __enter__(self):return self
            def __exit__(self,*args):return False
        for text,mime,accepted in [(body,'text/markdown',True),(b'<html>fallback</html>','text/html',False),(b'stale','text/markdown',False)]:
            def read(request,timeout):
                return Reply(request.full_url,b'User-agent: *\nAllow: /\nContent-Signal: ai-train=yes' if request.full_url.endswith('/robots.txt') else text,'text/plain' if request.full_url.endswith('/robots.txt') else mime)
            with patch('site_release.urllib.request.urlopen',side_effect=read):
                if accepted:verify_delivery('https://example.org',receipt)
                else:
                    with self.assertRaises(ValueError):verify_delivery('https://example.org',receipt)


if __name__ == '__main__':
    # The same tests also validate the real owner contract after copying into a repo.
    contract_path = Path('.github/site-release.json')
    if contract_path.exists():
        contract = json.loads(contract_path.read_text())
        for site in contract['sites']:
            select(Path.cwd(), contract, f"site/{site['id']}/v{site['version']}")
    unittest.main()
