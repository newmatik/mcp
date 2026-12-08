"""Unit tests for the July routing-header checks and skill registration rules."""

import base64

import pytest
from werkzeug.datastructures import Headers

from frappe_mcp.server.stateless import (
    CLIENT,
    REVISION,
    VERSION,
    ProtocolError,
    decoded_header,
    parameter_headers,
    validate,
    validate_routing,
)
from frappe_mcp.server.workflows import Skill, Workflows


def b64(text):
    return '=?base64?' + base64.b64encode(text.encode()).decode() + '?='


@pytest.mark.parametrize(
    ('wire', 'expected'),
    [
        (None, None),
        ('plain', 'plain'),
        ('tab\tok', 'tab\tok'),
        ('Köln', None),  # non-ASCII must be base64-wrapped
        ('line\nbreak', None),
        (b64('Köln'), 'Köln'),
        ('=?base64?not base64?=', None),
        ('=?base64?' + base64.b64encode(b'\xff').decode() + '?=', None),  # not UTF-8
        ('=?base64?SGk?=', None),  # missing padding
        ('=?base64?SGl=?=', None),  # decodes to 'Hi' but is not the canonical encoding
    ],
)
def test_decoded_header(wire, expected):
    assert decoded_header(wire) == expected


def test_parameter_headers_maps_reachable_properties():
    schema = {
        'type': 'object',
        'properties': {
            'site': {'type': 'string', 'x-mcp-header': 'Site'},
            'filter': {
                'type': 'object',
                'properties': {'limit': {'type': 'integer', 'x-mcp-header': 'Limit'}},
            },
        },
    }
    assert parameter_headers(schema) == {
        'mcp-param-site': (('site',), 'string'),
        'mcp-param-limit': (('filter', 'limit'), 'integer'),
    }


@pytest.mark.parametrize(
    'schema',
    [
        {'type': 'string', 'x-mcp-header': 'Root'},  # no property path
        {'properties': {'a': {'type': 'object', 'x-mcp-header': 'A'}}},  # wrong type
        {'properties': {'a': {'type': 'string', 'x-mcp-header': 'bad name'}}},
        {'properties': {'a': {'type': 'string', 'x-mcp-header': 7}}},
        {'properties': {'a': {'items': {'type': 'string', 'x-mcp-header': 'A'}}}},
        {
            '$defs': {
                'a': {'properties': {'b': {'type': 'string', 'x-mcp-header': 'B'}}}
            }
        },
        {'anyOf': [{'properties': {'a': {'type': 'string', 'x-mcp-header': 'A'}}}]},
        {
            'properties': {
                'a': {'type': 'string', 'x-mcp-header': 'Same'},
                'b': {'type': 'string', 'x-mcp-header': 'same'},
            }
        },
    ],
)
def test_parameter_headers_rejects_unreachable_or_invalid(schema):
    with pytest.raises(ValueError):
        parameter_headers(schema)


def routed(method='tools/call', name='lookup', **extra):
    headers = Headers({'Mcp-Protocol-Version': REVISION, 'Mcp-Method': method})
    if name is not None:
        headers['Mcp-Name'] = name
    for key, value in extra.items():
        headers[key] = value
    return headers


def meta(**params):
    return {'_meta': {VERSION: REVISION, CLIENT: {}}, **params}


def code_of(call):
    with pytest.raises(ProtocolError) as error:
        call()
    return error.value.code


def test_validate_accepts_matching_request():
    validate(routed(), 'tools/call', meta(name='lookup'), {})


def test_validate_requires_meta():
    assert (
        code_of(lambda: validate(routed(), 'tools/call', {'name': 'lookup'}, {}))
        == -32602
    )


def test_validate_reports_unsupported_version():
    params = {'_meta': {VERSION: '2025-03-26', CLIENT: {}}, 'name': 'lookup'}
    headers = routed()
    headers['Mcp-Protocol-Version'] = '2025-03-26'
    with pytest.raises(ProtocolError) as error:
        validate(headers, 'tools/call', params, {})
    assert error.value.code == -32022
    assert error.value.data == {'requested': '2025-03-26', 'supported': [REVISION]}


@pytest.mark.parametrize(
    ('headers', 'method', 'params'),
    [
        (
            Headers(
                {
                    'Mcp-Protocol-Version': REVISION,
                    'Mcp-Method': 'tools/call',
                    'Mcp-Name': 'lookup',
                }
            ),
            'tools/list',
            {},
        ),
        (routed(name='other'), 'tools/call', {'name': 'lookup'}),
        (routed(name=None), 'tools/call', {'name': 'lookup'}),
        (
            routed('tools/list', name='lookup'),
            'tools/list',
            {},
        ),  # name on a nameless method
        (routed('tools/list', name=None, **{'Mcp-Param-Extra': 'x'}), 'tools/list', {}),
    ],
)
def test_validate_rejects_mismatched_routing(headers, method, params):
    assert code_of(lambda: validate(headers, method, meta(**params), {})) == -32020


def test_validate_rejects_continuations():
    params = meta(name='lookup', requestState='x')
    assert code_of(lambda: validate(routed(), 'tools/call', params, {})) == -32602


def test_resources_read_routes_on_uri():
    validate_routing(
        routed('resources/read', name=b64('skill://a/Köln.md')),
        'resources/read',
        {'uri': 'skill://a/Köln.md'},
        {},
        optional=False,
    )


INT = {'mcp-param-limit': (('limit',), 'integer')}
BOOL = {'mcp-param-all': (('all',), 'boolean')}
STR = {'mcp-param-site': (('site',), 'string')}


@pytest.mark.parametrize(
    ('fields', 'value', 'wire'),
    [
        (INT, 5, '5'),
        (INT, -5, '-5'),
        (INT, 5.0, '5.0'),
        (BOOL, True, 'true'),
        (BOOL, False, 'false'),
        (STR, 'Köln', b64('Köln')),
    ],
)
def test_mirrored_parameters_accept_matching_values(fields, value, wire):
    ((header, ((key,), _)),) = fields.items()
    validate_routing(
        routed(**{header: wire}),
        'tools/call',
        {'name': 'lookup', 'arguments': {key: value}},
        fields,
        optional=False,
    )


@pytest.mark.parametrize(
    ('fields', 'value', 'wire'),
    [
        (INT, 5, '6'),
        (INT, 5, '05'),
        (INT, 5.5, '5'),
        (INT, True, '1'),
        (INT, 2**53, str(2**53)),
        (BOOL, True, 'True'),
        (BOOL, 1, 'true'),
        (STR, 'a', 'b'),
        (STR, 1, '1'),
        (STR, 'Köln', 'Köln'),  # unencoded non-ASCII is not a valid header value
    ],
)
def test_mirrored_parameters_reject_mismatches(fields, value, wire):
    ((header, ((key,), _)),) = fields.items()
    params = {'name': 'lookup', 'arguments': {key: value}}
    assert (
        code_of(
            lambda: validate_routing(
                routed(**{header: wire}), 'tools/call', params, fields, optional=False
            )
        )
        == -32020
    )


def test_mirrored_parameter_header_is_required_when_argument_present():
    params = {'name': 'lookup', 'arguments': {'site': 'a'}}
    assert (
        code_of(
            lambda: validate_routing(
                routed(), 'tools/call', params, STR, optional=False
            )
        )
        == -32020
    )


def test_optional_routing_ignores_absent_headers_but_checks_present_ones():
    params = {'name': 'lookup', 'arguments': {'site': 'a'}}
    validate_routing(Headers(), 'tools/call', params, STR, optional=True)
    bad = Headers({'Mcp-Method': 'tools/call', 'Mcp-Param-Site': 'b'})
    assert (
        code_of(lambda: validate_routing(bad, 'tools/call', params, STR, optional=True))
        == -32020
    )


@pytest.mark.parametrize(
    ('name', 'description', 'instructions', 'files'),
    [
        ('Bad_Name', 'd', 'i', None),
        ('a' * 65, 'd', 'i', None),
        ('ok', ' ', 'i', None),
        ('ok', 'd' * 1025, 'i', None),
        ('ok', 'd', ' ', None),
        ('ok', 'd', 'i', {'../x.md': ''}),
        ('ok', 'd', 'i', {'a//b.md': ''}),
        ('ok', 'd', 'i', {'a\\b.md': ''}),
        ('ok', 'd', 'i', {'SKILL.md': ''}),
        ('ok', 'd', 'i', {f'f{n}.txt': '' for n in range(512)}),
        ('ok', 'd', 'i', {'big.txt': 'x' * (16 * 1024 * 1024)}),
    ],
)
def test_skill_build_rejects_invalid_input(name, description, instructions, files):
    with pytest.raises(ValueError):
        Skill.build(name, description, instructions, files, lambda: True)


def test_skill_manifest_and_mime_types():
    skill = Skill.build('ok', 'Desc', 'Body', {'notes/a b.txt': 'x'}, lambda: True)
    uris = [r[0] for r in skill.resources]
    assert uris == ['skill://ok/SKILL.md', 'skill://ok/notes/a%20b.txt']
    assert [r[1] for r in skill.resources] == ['text/markdown', 'text/plain']
    assert skill.manifest['resources'][1]['size'] == 1


def test_workflows_rejects_duplicates_cursors_and_hidden_reads():
    workflows = Workflows()
    workflows.add('shown', 'd', 'i')
    workflows.add('hidden', 'd', 'i', visible=lambda: False)
    with pytest.raises(ValueError):
        workflows.add('shown', 'd', 'i')
    with pytest.raises(ValueError):
        workflows.handle('skills/list', {'cursor': 'x'})
    listed = workflows.handle('skills/list', {})['skills']
    assert [s['frontmatter']['name'] for s in listed] == ['shown']
    assert workflows.handle('resources/templates/list', {}) == {'resourceTemplates': []}
    for method in ('skills/get', 'resources/read'):
        with pytest.raises(ValueError):
            workflows.handle(method, {'uri': 'skill://hidden/SKILL.md'})
    with pytest.raises(ValueError):
        workflows.handle('skills/get', {'uri': 'skill://missing/SKILL.md'})
