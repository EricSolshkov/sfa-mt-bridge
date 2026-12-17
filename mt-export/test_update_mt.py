"""Offline tests: synthetic subscriptions only; no core or endpoint access."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import zipfile

import update_mt as tool


def node(tag, **extra):
    return dict(type='shadowsocks', tag=tag, server='192.0.2.1', server_port=443,
                method='chacha20-ietf-poly1305', password='synthetic-test-password', **extra)


def source():
    return {
        'dns': {'servers':[{'tag':'Local-Dns','type':'quic','server':'192.0.2.53'},
                            {'tag':'FakeDns','type':'fakeip','inet4_range':'198.18.0.0/15','inet6_range':'fc00::/18'}],
                'rules':[{'query_type':['A','AAAA'],'server':'FakeDns'}]},
        'inbounds':[{'type':'tun','tag':'tun','address':['172.19.0.1/24','fdfe:dcba:9876::1/126'],
                     'stack':'system','dns_mode':'hijack','auto_route':True,'auto_redirect':True,'interface_name':'source'}],
        'outbounds':[{'type':'direct','tag':'Direct'},
                     {'type':'selector','tag':'Proxy','providers':['P']}],
        'outbound_providers':[{'type':'remote','tag':'P','url':'https://example.invalid/sub?token=never-log-this'}],
        'route':{'final':'Proxy','default_domain_resolver':{'server':'Local-Dns'},
                 'rules':[{'action':'resolve','match_only':True}], 'concurrent_dial':True},
        'experimental':{'urltest_unified_delay':True}
    }


class ExportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.validator = tool.schema_validator()

    def test_jsonc_preserves_urls_regex_and_rejects_duplicate_keys(self):
        value = tool.parse_jsonc('{"url":"https://a/b//c",/* hi */"x":[1,],}', 'test')
        self.assertEqual(value,{'url':'https://a/b//c','x':[1]})
        with self.assertRaises(tool.ExportError): tool.parse_jsonc('{"a":1,"a":2}', 'test')

    def test_go_flags_and_exclusion(self):
        nodes = [node('美国 A'),node('US dmit'),node('🇺🇸 Hawaii'),node('美国 DMIT')]
        result = tool.filtered(nodes,'美国|(?i)DMIT','(?i)DMIT$')
        self.assertEqual([x['tag'] for x in result],['美国 A'])

    def test_yuu_lookahead_and_unicode(self):
        nodes = [node('🇺🇸 LAX(dMit)'), node('🇺🇸 LAX(Frontier)'), node('🇯🇵 Tokyo'), node('🇺🇸 Hawaii')]
        for term, keep in [('DMIT',1), ('Frontier',0)]:
            self.assertEqual(tool.filtered(nodes, f'^(?!.*(?i:{term})).*🇺🇸.*$'), [nodes[keep], nodes[3]])
        self.assertEqual(tool.filtered([node('東京'),node('abcabc')], r'^\p{Lo}+$'), [node('東京')])
        self.assertEqual(tool.filtered(nodes, r'(LAX).*\1'), [])
        self.assertEqual(tool.filtered([node('abcabc')],r'^(\w+)\1$'), [node('abcabc')])

    def test_yuu_exclude_first_and_timeout(self):
        slow = [node('a'*5000+'!')]
        self.assertEqual(tool.filtered(slow, '^(a+)+$', '!'), [])
        with self.assertRaisesRegex(tool.ExportError, 'include .*100 ms'):
            tool.filtered(slow, '^(a+)+$')

    def test_fixed_members_are_not_filtered(self):
        config = {'outbounds':[{'type':'direct','tag':'Direct'},
                  {'type':'selector','tag':'Emby','outbounds':['Direct'],'providers':['P'],'include':'AWS'}]}
        tool.expand_nodes(config,{'P':[node('AWS'),node('Other')]})
        self.assertEqual(config['outbounds'][1]['outbounds'],['Direct','P :: AWS'])

    def test_same_provider_detour_is_renamed(self):
        config = {'outbounds':[{'type':'direct','tag':'Direct'}]}
        tool.expand_nodes(config,{'P':[node('first',detour='second'),node('second')]})
        self.assertEqual(config['outbounds'][1]['detour'],'P :: second')

    def test_duplicate_and_ambiguous_names(self):
        with self.assertRaises(tool.ExportError):
            tool.provider_nodes({'outbounds':[node('A'),node('A')]},'P')
        config = {'outbounds':[{'type':'selector','tag':'Group','outbounds':['A']}]}
        with self.assertRaises(tool.ExportError):
            tool.expand_nodes(config,{'P':[node('A')],'Q':[node('A')]})

    def test_empty_group_stops_export(self):
        config = {'outbounds':[{'type':'selector','tag':'Group','providers':['P'],'include':'no-match'}]}
        with self.assertRaises(tool.ExportError): tool.expand_nodes(config,{'P':[node('A')]})

    def test_cycle_and_missing_reference(self):
        config = {'dns':{},'route':{},'outbounds':[
            {'type':'selector','tag':'Group','outbounds':['N']},node('N',detour='Group')]}
        with self.assertRaises(tool.ExportError): tool.check_references(config)
        config['outbounds'][1]['detour']='missing'
        with self.assertRaises(tool.ExportError): tool.check_references(config)

    def test_platform_cleanup_keeps_doq_and_dual_stack(self):
        config=source()
        guard={'type':'logical','mode':'and','rules':[{'ip_version':6},
               {'default_interface_address':'2000::/3','invert':True}],'action':'reject'}
        self.assertTrue(tool.is_ipv6_guard(dict(guard, no_drop=True)))
        self.assertFalse(tool.is_ipv6_guard(dict(guard, no_drop=True, domain='example.invalid')))
        config['route']['rules'].insert(0,dict(guard, no_drop=True))
        tool.platform_cleanup(config,'ordinary',False)
        self.assertEqual(config['dns']['servers'][0]['type'],'quic')
        self.assertEqual(config['dns']['rules'][0]['query_type'],['A','AAAA'])
        self.assertEqual(config['inbounds'][0]['address'][1],'fdfe:dcba:9876::1/126')
        self.assertEqual(config['inbounds'][0]['stack'],'system')
        self.assertNotIn('auto_redirect',config['inbounds'][0])
        self.assertEqual(config['route']['rules'],[{'action':'resolve','server':'Local-Dns'}])

    def test_unknown_fields_fail_without_password_disclosure(self):
        config=source()
        tool.expand_nodes(config,{'P':[node('A',unsupported='TOP-SECRET')]})
        tool.platform_cleanup(config,'ordinary',False)
        with self.assertRaises(tool.ExportError) as error: tool.validate(config,self.validator)
        self.assertNotIn('TOP-SECRET',str(error.exception))
        self.assertNotIn('synthetic-test-password',str(error.exception))

    def test_failed_download_keeps_last_good_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory=Path(tmp); config=directory/'source.json'; out=directory/'output.json'
            config.write_text(json.dumps(source()),encoding='utf8'); out.write_text('LAST-GOOD',encoding='utf8')
            opener=mock.Mock(); opener.open.side_effect=OSError('contains-secret-url')
            with mock.patch.object(tool.urllib.request,'build_opener',return_value=opener):
                with self.assertRaises(tool.ExportError) as error:
                    tool.main(['--config',str(config),'--output',str(out)])
            self.assertEqual(out.read_text(encoding='utf-8'),'LAST-GOOD')
            self.assertNotIn('secret-url',str(error.exception))
            self.assertNotIn('never-log-this',str(error.exception))

    def test_output_cannot_overwrite_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory=Path(tmp); config=directory/'source.json'
            snapshots=directory/'snapshots'; snapshots.mkdir()
            config.write_text(json.dumps(source()),encoding='utf8')
            snapshot=snapshots/'P.json'; snapshot.write_text('PROTECTED',encoding='utf8')
            with self.assertRaises(tool.ExportError):
                tool.main(['--config',str(config),'--output',str(snapshot),'--snapshots',str(snapshots)])
            self.assertEqual(snapshot.read_text(encoding='utf-8'),'PROTECTED')

    def test_https_downgrade_blocked_before_redirect(self):
        handler=tool.HTTPSOnlyRedirect()
        with self.assertRaises(tool.ExportError):
            handler.redirect_request(None,None,302,'',{},'http://example.invalid/token')

    def test_inline_rule_import_and_remove_resolve(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory=Path(tmp); config=source()
            (directory/'RuleProviders').mkdir()
            (directory/'RuleProviders'/'local.json').write_text(
                '{"version":3,"rules":[{"domain_suffix":["example.com",],},],}',encoding='utf8')
            config['route']['rule_set']=[{'type':'local','tag':['local'],'format':'source','path':'RuleProviders/{tag}.json'}]
            tool.inline_rules(config,directory/'config.json',None)
            self.assertEqual(config['route']['rule_set'],[{'type':'inline','tag':'local','rules':[{'domain_suffix':['example.com']}]}])
            tool.platform_cleanup(config,'remove',False)
            self.assertEqual(config['route']['rules'],[])

    def test_skip_empty_local_rules_without_broadening_routes(self):
        config = source()
        config['route']['rule_set'] = [
            {'type':'remote','tag':['one','two'],'url':'https://example.invalid/{tag}.srs'},
            {'type':'local','tag':['filter','custom-direct','blank'],'path':'rules/{tag}.json'}]
        config['route']['rules'] = [
            {'rule_set':'custom-direct','outbound':'Direct'},
            {'rule_set':['custom-direct','blank'],'port':443,'outbound':'Direct'},
            {'rule_set':'two','outbound':'Proxy'}]
        config['dns']['rules'] = [{'rule_set':['filter','custom-direct'],'server':'Local-Dns'}]
        config['inbounds'][0].update(route_address_set=['two','blank'], route_exclude_address_set='blank')
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp)/'input.zip'
            with zipfile.ZipFile(archive,'w') as z:
                z.writestr('rules/filter.json','{"version":3,"rules":[{},{"domain_suffix":["test.invalid"],"domain":[]}]}')
                z.writestr('rules/custom-direct.json',
                           '{"version":3,"rules":[{"domain":[],"domain_suffix":[],"domain_keyword":[],}]}')
                z.writestr('rules/blank.json','{"version":3,"rules":[]}')
            skipped = tool.inline_rules(config, Path(tmp)/'source.json', archive)
        self.assertEqual(skipped, ['custom-direct','blank'])
        self.assertEqual([s['tag'] for s in config['route']['rule_set']], [['one','two'],'filter'])
        self.assertEqual(config['route']['rule_set'][1]['rules'], [{'domain_suffix':['test.invalid'],'domain':[]}])
        self.assertEqual(config['route']['rules'], [{'rule_set':'two','outbound':'Proxy'}])
        self.assertEqual(config['dns']['rules'], [{'rule_set':['filter'],'server':'Local-Dns'}])
        self.assertEqual(config['inbounds'][0]['route_address_set'], ['two'])
        self.assertNotIn('route_exclude_address_set',config['inbounds'][0])
        tool.expand_nodes(config, {'P':[node('A')]})
        tool.platform_cleanup(config,'ordinary',False)
        tool.validate(config,self.validator)

    def test_existing_inline_and_nested_empty_conditions(self):
        config = source()
        valid = {'port':0}
        empty = {'type':'default','ip_cidr':[],'invert':False}
        config['route']['rule_set'] = [
            {'tag':'missing'},
            {'type':'inline','tag':'empty','rules':[]},
            {'type':'','tag':'and','rules':[{'type':'logical','mode':'and','rules':[valid,empty]}]},
            {'tag':'or','rules':[{'type':'logical','mode':'or','rules':[empty,valid]}]}]
        config['route']['rules'] = [
            {'type':'logical','mode':'and','rules':[{'network':'tcp'},{'rule_set':'and'}],'outbound':'Direct'}]
        config['dns']['rules'] = [
            {'type':'logical','mode':'or','rules':[{'rule_set':'missing'},{'rule_set':['empty','or']}],'server':'Local-Dns'}]
        self.assertEqual(tool.inline_rules(config,Path('source.json'),None), ['missing','empty','and'])
        self.assertEqual(config['route']['rule_set'], [
            {'tag':'or','rules':[{'type':'logical','mode':'or','rules':[valid]}]}])
        self.assertEqual(config['route']['rules'], [])
        self.assertEqual(config['dns']['rules'][0]['rules'], [{'rule_set':['or']}])

    def test_inverted_empty_condition_fails_safely(self):
        config = source()
        config['route']['rule_set'] = [{'tag':'empty','rules':[{}]}]
        config['route']['rules'] = [{'rule_set':'empty','invert':True,'outbound':'Direct'}]
        with self.assertRaisesRegex(tool.ExportError, 'invert'):
            tool.inline_rules(config, Path('source.json'), None)

    def test_invalid_rules_are_not_treated_as_empty_placeholders(self):
        for document in [{'version':3}, {'version':3,'rules':None}, {'version':3,'rules':[None]},
                         {'version':9,'rules':[]}, {'version':3,'rules':[{'typo':[]}]}]:
            with self.subTest(document=document), self.assertRaises(tool.ExportError):
                config = source()
                config['route']['rule_set'] = [{'type':'local','tag':'A','path':'A.json'}]
                tool.inline_rules(config, Path('source.json'), None, reader=lambda *_: document)
                tool.expand_nodes(config, {'P':[node('A')]})
                tool.platform_cleanup(config,'ordinary',False)
                tool.validate(config,self.validator)

    def test_duplicate_empty_tag_does_not_hide_conflict(self):
        config = source()
        config['route']['rule_set'] = [{'tag':'A','rules':[]},{'tag':'A','rules':[{'network':'tcp'}]}]
        with self.assertRaisesRegex(tool.ExportError,'duplicate'):
            tool.inline_rules(config, Path('source.json'), None)

    def test_validation_rejects_unprocessed_empty_inline_sets(self):
        config = source()
        tool.expand_nodes(config, {'P':[node('A')]})
        tool.platform_cleanup(config,'ordinary',False)
        for definition in [{'tag':'A'}, {'tag':'B','type':'inline','rules':[]}]:
            config['route']['rule_set'] = [definition]
            with self.assertRaisesRegex(tool.ExportError,'empty inline rule-set'):
                tool.validate(config,self.validator)

    def test_offline_export_keeps_naive_and_never_fetches(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory=Path(tmp); config=directory/'source.json'; out=directory/'output.json'
            snapshots=directory/'snapshots'; snapshots.mkdir()
            config.write_text(json.dumps(source()),encoding='utf8')
            snapshots.joinpath('P.json').write_text(json.dumps({'outbounds':[node('SS'),{
                'type':'naive','tag':'Naive','server':'192.0.2.2','server_port':443,
                'username':'test','password':'test','tls':{'enabled':True}}]}),encoding='utf8')
            opener=mock.Mock(); opener.open.side_effect=AssertionError('network forbidden in offline test')
            with mock.patch.object(tool.urllib.request,'build_opener',return_value=opener):
                tool.main(['--config',str(config),'--output',str(out),'--snapshots',str(snapshots)])
            self.assertFalse(opener.open.called)
            result=json.loads(out.read_text(encoding='utf8'))
            self.assertEqual(result['outbounds'][-1]['type'],'naive')
            self.assertEqual(result['route']['rules'][0]['server'],'Local-Dns')
            tool.validate(result,self.validator)


if __name__=='__main__': unittest.main()
