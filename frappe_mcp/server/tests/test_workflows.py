import hashlib

import pytest

from frappe_mcp.server.workflows import Workflows


def _workflows(**skills):
    workflows = Workflows()
    for name, kwargs in skills.items():
        workflows.add(name, f'{name} description', f'{name} instructions', **kwargs)
    return workflows


@pytest.mark.parametrize(
    'name',
    ['', 'Upper', 'under_score', '-leading', 'trailing-', 'double--dash', 'a' * 65],
)
def test_rejects_invalid_skill_names(name):
    with pytest.raises(ValueError, match='Invalid skill name'):
        Workflows().add(name, 'description', 'instructions')


def test_accepts_longest_valid_name():
    workflows = Workflows()
    workflows.add('a' * 64, 'description', 'instructions')
    assert 'a' * 64 in workflows.skills


@pytest.mark.parametrize(
    ('description', 'instructions'),
    [(' ', 'instructions'), ('d' * 1025, 'instructions'), ('description', '\n')],
)
def test_requires_description_and_instructions(description, instructions):
    with pytest.raises(ValueError, match='description and instructions'):
        Workflows().add('guide', description, instructions)


@pytest.mark.parametrize(
    'path',
    ['SKILL.md', '', '/abs', 'a//b', './a', '../a', 'a/../b', 'a/.', 'a\\b'],
)
def test_rejects_unsafe_file_paths(path):
    with pytest.raises(ValueError, match='Invalid skill file path'):
        Workflows().add('guide', 'description', 'instructions', files={path: 'x'})


def test_rejects_files_over_portable_limits():
    too_many = {f'f{i}.txt': '' for i in range(512)}
    with pytest.raises(ValueError, match='size limits'):
        Workflows().add('guide', 'description', 'instructions', files=too_many)

    too_large = {'big.txt': 'x' * (16 * 1024 * 1024 + 1)}
    with pytest.raises(ValueError, match='size limits'):
        Workflows().add('guide', 'description', 'instructions', files=too_large)


def test_accepts_the_most_files_and_the_longest_description():
    workflows = Workflows()
    files = {f'f{i}.txt': '' for i in range(511)}  # SKILL.md is the 512th
    workflows.add('guide', 'd' * 1024, 'instructions', files=files)
    assert len(workflows.skills['guide'].resources) == 512


def test_rejects_duplicate_names_and_keeps_the_first():
    workflows = _workflows(guide={})
    with pytest.raises(ValueError, match='Duplicate'):
        workflows.add('guide', 'other', 'other')
    assert workflows.skills['guide'].description == 'guide description'


def test_manifest_lists_every_file_with_size_and_digest():
    workflows = _workflows(guide={'files': {'refs/Köln guide.md': 'Für', 'a.txt': 'b'}})
    manifest = workflows.handle('skills/list', {})['skills'][0]

    assert manifest['uri'] == 'skill://guide/SKILL.md'
    assert manifest['frontmatter'] == {
        'name': 'guide',
        'description': 'guide description',
    }
    by_uri = {entry['uri']: entry for entry in manifest['resources']}
    encoded = 'Für'.encode()
    assert by_uri['skill://guide/refs/K%C3%B6ln%20guide.md'] == {
        'uri': 'skill://guide/refs/K%C3%B6ln%20guide.md',
        'size': len(encoded),
        'digest': 'sha256:' + hashlib.sha256(encoded).hexdigest(),
    }
    assert set(by_uri) == {
        'skill://guide/SKILL.md',
        'skill://guide/refs/K%C3%B6ln%20guide.md',
        'skill://guide/a.txt',
    }


def test_skill_md_carries_json_quoted_frontmatter():
    workflows = Workflows()
    workflows.add('guide', 'Say "hi": now', 'Body')
    text = workflows.handle('resources/read', {'uri': 'skill://guide/SKILL.md'})[
        'contents'
    ][0]['text']
    assert text == '---\nname: "guide"\ndescription: "Say \\"hi\\": now"\n---\n\nBody\n'


def test_resources_list_names_and_mime_types():
    workflows = _workflows(guide={'files': {'refs/a.md': 'x', 'b.txt': 'y'}})
    resources = workflows.handle('resources/list', {})['resources']
    assert resources == [
        {'uri': 'skill://guide/SKILL.md', 'mimeType': 'text/markdown', 'name': 'guide'},
        {'uri': 'skill://guide/refs/a.md', 'mimeType': 'text/markdown', 'name': 'a.md'},
        {'uri': 'skill://guide/b.txt', 'mimeType': 'text/plain', 'name': 'b.txt'},
    ]


def test_skills_are_listed_in_name_order():
    workflows = _workflows(zeta={}, alpha={})
    names = [
        skill['frontmatter']['name']
        for skill in workflows.handle('skills/list', {})['skills']
    ]
    assert names == ['alpha', 'zeta']


def test_resource_templates_are_empty():
    assert _workflows(guide={}).handle('resources/templates/list', {}) == {
        'resourceTemplates': []
    }


def test_unknown_cursor_is_rejected():
    with pytest.raises(ValueError, match='Unknown cursor'):
        _workflows(guide={}).handle('resources/list', {'cursor': 'x'})


def test_hidden_skill_is_absent_from_every_method():
    workflows = _workflows(guide={'files': {'a.txt': 'x'}, 'visible': lambda: False})
    assert workflows.handle('skills/list', {}) == {'skills': []}
    assert workflows.handle('resources/list', {}) == {'resources': []}
    for method, uri in (
        ('skills/get', 'skill://guide/SKILL.md'),
        ('resources/read', 'skill://guide/a.txt'),
    ):
        with pytest.raises(ValueError, match='unavailable'):
            workflows.handle(method, {'uri': uri})


def test_visibility_is_checked_on_every_request():
    state = {'visible': True}
    workflows = _workflows(guide={'visible': lambda: state['visible']})
    assert workflows.handle('skills/list', {})['skills']
    state['visible'] = False
    assert workflows.handle('skills/list', {})['skills'] == []


@pytest.mark.parametrize(
    ('method', 'uri'),
    [
        ('skills/get', 'skill://guide/a.txt'),  # a file, not the skill entry
        ('skills/get', 'skill://other/SKILL.md'),
        ('resources/read', 'skill://guide/missing.txt'),
        ('resources/read', None),
        ('unknown/method', 'skill://guide/SKILL.md'),
    ],
)
def test_unknown_targets_are_unavailable(method, uri):
    workflows = _workflows(guide={'files': {'a.txt': 'x'}})
    with pytest.raises(ValueError, match='unavailable'):
        workflows.handle(method, {'uri': uri})
