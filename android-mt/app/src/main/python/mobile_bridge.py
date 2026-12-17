"""Thin mobile I/O adapter; conversion stays in workspace mt-export/update_mt.py."""
import base64
import copy
import datetime
import json
import os
from pathlib import PurePosixPath
import posixpath
import re
import traceback

import update_mt as tool
from qrs_profile import frames

def scrub(message):
    message = re.sub(r'https?://[^\s\"\'<>]+', '[URL 已隐藏]', str(message))
    return message[:3000]


def _rule_notice(skipped):
    return scrub('已跳过空规则集 ' + '、'.join(skipped)) if skipped else ''


def _encode_profile(config, name, skipped):
    text = json.dumps(config, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
    return {'config': text, 'frames': frames(text, name), 'rule_notice': _rule_notice(skipped)}


def rebuild_cached(snapshot):
    """Rebuild a legacy QR in memory. No source reader, downloader or output file."""
    try:
        result = json.loads(snapshot)
        config = json.loads(result['config'])
        skipped = tool.prune_empty_rule_sets(config)
        tool.validate(config, tool.schema_validator())
        profile = _encode_profile(config, result['name'], skipped)
        if skipped:
            result.setdefault('changes', []).append(profile['rule_notice'])
            if 'report' in result:
                result['report']['changes'] = result['changes']
        else:
            profile['rule_notice'] = result.get('rule_notice', '')
        result.update(profile)
        return json.dumps(result, ensure_ascii=False)
    except Exception as error:
        return _failure('离线生成二维码', error)


def run(bridge, source_path, profile_name, resolve_mode, keep_services, check_only=False, rules_base=''):
    stage = '初始化'
    try:
        def progress(value):
            nonlocal stage
            stage = value
            bridge.progress(value)

        def reader(path, label, *, document=False):
            # A document URI is opaque. Only normalize Android filesystem paths.
            value = path if document else posixpath.normpath(str(path))
            progress('读取：' + label + ('' if document else '\n' + value))
            if document or value.startswith('/'):
                encoded = bridge.readBase64(value)
            else:
                tool.require(tree, '主配置的授权仅覆盖该文件。请点「选择目录」授权相对规则所在的基准目录。')
                tool.require(value != '..' and not value.startswith('../'), '相对规则路径超出了所选目录')
                encoded = bridge.readRuleBase64(rules_base, value)
            raw = base64.b64decode(str(encoded), validate=True)
            try:
                return tool.parse_jsonc(raw.decode('utf-8-sig', errors='strict'), label)
            except UnicodeError:
                raise tool.ExportError(label + ': 文件不是 UTF-8') from None

        def fetch(url, user_agent):
            return base64.b64decode(str(bridge.fetchBase64(url, user_agent)), validate=True)

        tool.require(resolve_mode in ('ordinary', 'remove'), '无效 resolve 策略')
        document = source_path.startswith('content://')
        tree = rules_base.startswith('content://')
        tool.require((document or source_path.startswith('/')) and '\x00' not in source_path,
                     '请选择主配置文件或填写 Android 绝对路径')
        tool.require(not rules_base or ((tree or rules_base.startswith('/')) and '\x00' not in rules_base),
                     '请选择规则基准目录、填写 Android 绝对路径或留空')
        # Keep relative rules relative for a tree grant. Absolute rules always use normal file I/O.
        base = rules_base or ('' if document else posixpath.dirname(source_path))
        rule_context = PurePosixPath('' if tree else base) / '_config.json'
        source = reader(source_path, '主配置', document=document)
        tool.require(isinstance(source, dict), '源配置必须是 JSON 对象')
        config = copy.deepcopy(source)
        # Read rules first to surface path/root errors before subscription requests.
        skipped = tool.inline_rules(config, rule_context, None, reader=reader)
        progress('检查订阅和分组正则')
        tool.check_filters(source)
        if check_only:
            message = '配置和本地规则可读取，正则检查通过；未下载订阅。'
            if skipped:
                message += '\n' + _rule_notice(skipped)
            return json.dumps({'ok': True, 'checked': True, 'message': message}, ensure_ascii=False)
        progress('加载完整配置校验器')
        validator = tool.schema_validator()
        providers, audit = tool.load_providers(source, None, 40, fetch=fetch, progress=progress)
        progress('展开节点与分组')
        groups, count = tool.expand_nodes(config, providers)
        changes = tool.platform_cleanup(config, resolve_mode, bool(keep_services))
        if skipped:
            changes.append(_rule_notice(skipped))
        progress('校验配置、引用和链路循环')
        tool.validate(config, validator)
        progress('生成 MT 动态二维码')
        profile = _encode_profile(config, profile_name, skipped)
        generated = datetime.datetime.now(datetime.timezone.utc).isoformat()
        return json.dumps({'ok': True, 'generated_at': generated, 'name': profile_name,
                           'nodes': count, 'groups': len(groups), **profile, 'changes': changes,
                           'report': {'generated_at': generated, 'providers': audit, 'groups': groups,
                                      'changes': changes, 'schema': 'upstream v1.14.0',
                                      'validation': 'Schema + references + acyclicity; no core execution'}},
                          ensure_ascii=False)
    except Exception as error:
        return _failure(stage, error)


def _failure(stage, error):
    # Trace locations are useful; omit locals/source lines and arbitrary exception
    # messages from unexpected failures (which may include credentials).
    trace = '\n'.join(f'{os.path.basename(f.filename)}:{f.lineno} {f.name}'
                      for f in traceback.extract_tb(error.__traceback__))
    message = scrub(error) if isinstance(error, (tool.ExportError, ValueError)) else '操作失败，见下方阶段与类型；旧结果保留。'
    # Native I/O exposes controlled codes only; never include Java URL exceptions.
    codes = re.findall(r'MTB_[A-Z_]+(?::\d+)?', str(error))
    return json.dumps({'ok': False, 'stage': scrub(stage), 'message': message,
                       'code': codes[0] if codes else type(error).__name__, 'trace': trace},
                      ensure_ascii=False)
