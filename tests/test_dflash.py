"""Small synthetic GGUF directories; no model weights or downloads."""
import struct

import pytest

from lmdash.library import Library
from test_library import gguf, string


def number(name, value):
    return name, 4, struct.pack('<I', value)


def target(folder, name='Example-7B', arch='example', extra=()):
    return gguf(folder / 'text.gguf', arch, name=name, extra=[
        number(arch + '.block_count', 32), number(arch + '.embedding_length', 64), *extra])


def assistant(path, *, name='Example-7B-assistant', variant=2, width=64, layer=29,
              tensors=(), block=16, top_k=4):
    fields = [number('dflash.embedding_length', width), number('dflash.block_size', block),
              ('dflash.target_layers', 9, struct.pack('<IQii', 5, 2, 1, layer))]
    shapes = {'fc.weight': (width * 2, width)}
    if variant == 2:
        fields += [number('dflash.selector_top_k', top_k), number('dflash.selector_rank', 8),
                   number('dflash.conv_kernel_size', 2), number('dflash.conv_group_size', 16)]
        shapes.update({'selector_hidden.weight': (width, 8), 'selector_successor.weight': (8, 100),
                       'selector_predecessor.weight': (8, 100)})
    shapes.update({key: (1,) for key in tensors})
    gguf(path, 'dflash', name=name, extra=fields, tensors=shapes)
    data = path.read_bytes()
    for key, shape in shapes.items():
        data = data.replace(string(key) + struct.pack('<IQ', 1, 1),
                            string(key) + struct.pack('<I', len(shape)) +
                            b''.join(struct.pack('<Q', n) for n in shape))
    path.write_bytes(data)
    return path


def test_only_matching_drafters_are_attachments(tmp_path):
    folder = tmp_path / 'model files'
    model = target(folder)
    projector = gguf(folder / 'mmproj.gguf', 'clip')
    first = assistant(folder / 'a.gguf', variant=1, block=8)
    second = assistant(folder / 'dflash' / 'test.gguf')
    assistant(folder / 'dflash-wrong.gguf', name='Unrelated-7B')
    assistant(folder / 'wrong-width.gguf', width=32)
    assistant(folder / 'bad-layer.gguf', layer=32)
    assistant(folder / 'duplicate.gguf', layer=1)
    assistant(folder / 'too-wide.gguf', top_k=12)
    assistant(folder / 'dspark.gguf', tensors=['markov_w1.weight'])
    assistant(folder / 'incomplete.gguf', variant=1, tensors=['selector_hidden.weight'])
    library = Library(tmp_path / 'catalog', folder, basic=True)
    assert library.scan() == {'scanned': 1, 'errors': []}
    [row] = library.models()
    assert row['path'] == str(model) and row['projectors'] == [str(projector)]
    assert row['drafters'] == [dict(path=str(first), variant='dflash', max_tokens=7),
                               dict(path=str(second), variant='dflash2', max_tokens=15)]
    with pytest.raises(ValueError, match='attachment'):
        library.add(str(first))
    second.unlink()
    assert library.models()[0]['drafters'] == row['drafters'][:1]
    model.unlink()
    assert library.models()[0]['drafters'] == []


DRAFT_FLAGS = ['-md', '--spec-draft-n-max', '--spec-draft-ngl', '--spec-draft-device',
               '-ctkd', '-ctvd', '--spec-draft-sampling']


def test_draft_support_uses_declared_variants_and_required_flags():
    from lmdash.engine import parse_capabilities, STARTER_VERSION, windows_features

    def caps(types, version='other', flags=DRAFT_FLAGS):
        return parse_capabilities(version, '\n'.join([*flags, '--spec-type none,draft-mtp,' + types,
                                  ' ' * 40 + '--spec-type draft-dflash2 is an example']))
    both = caps('draft-dflash,\n    draft-dflash2').describe()
    assert both['dflash2'] and both['dflash'] and both['draft_sampling'] and both['mtp']
    assert not caps('draft-dflash').describe()['dflash2']
    assert not caps('draft-dflash2').describe()['dflash']
    assert not caps('draft-dflash2', flags=DRAFT_FLAGS[1:]).describe()['dflash2']
    assert not caps('draft-dflash2', flags=DRAFT_FLAGS[:-1]).describe()['draft_sampling']
    pinned = windows_features(caps('draft-dflash,draft-dflash2', STARTER_VERSION))
    assert pinned['dflash'] and pinned['dflash2'] and pinned['draft_sampling']
    assert not windows_features(caps('draft-dflash', STARTER_VERSION))['dflash2']


@pytest.mark.parametrize('variant', [1, 2])
@pytest.mark.parametrize('basic,layers', [(True, 'all'), (True, '0'), (False, 'all')])
def test_drafter_argv_and_stale_file(tmp_path, variant, basic, layers):
    from lmdash.engine import build_argv
    from test_engine import BASELINE, FLAGS, fake_build

    file = target(tmp_path)
    path = assistant(tmp_path / 'draft model.gguf', variant=variant)
    library = Library(tmp_path / 'catalog', None, basic=basic)
    model = library.add(str(file))
    flags = [*FLAGS, *DRAFT_FLAGS]
    binary = fake_build(tmp_path / 'llama-server', flags, 'none,draft-dflash,draft-dflash2')
    options = dict(BASELINE, dflash=str(path), gpu_layers=layers, draft_max=7,
                   draft_sampling='probabilistic' if variant == 2 else 'greedy')
    argv = build_argv(binary, model, options, basic=basic)
    for flag, value in {'-md': str(path), '--spec-type': 'draft-dflash2' if variant == 2 else 'draft-dflash',
                        '--spec-draft-ngl': layers, '--spec-draft-n-max': '7', '-ctkd': 'f16', '-ctvd': 'f16',
                        '--spec-draft-sampling': options['draft_sampling']}.items():
        assert argv.count(flag) == 1 and argv[argv.index(flag) + 1] == value
    if layers == '0':
        assert argv[argv.index('--spec-draft-device') + 1] == 'none'
    else:
        assert '--spec-draft-device' not in argv
    for change in [dict(mtp=True), dict(dflash=str(file)), dict(draft_max=16), dict(dflash=''),
                   dict(dflash=True), dict(draft_sampling='random')]:
        with pytest.raises(ValueError):
            build_argv(binary, model, dict(options, **change), basic=basic)
    fake_build(binary, flags, 'none,draft-mtp')
    with pytest.raises(ValueError, match='DFlash'):
        build_argv(binary, model, options, basic=basic)
    fake_build(binary, flags, 'none,draft-dflash,draft-dflash2')
    path.write_bytes(b'replaced')
    with pytest.raises(ValueError, match='drafter'):
        build_argv(binary, model, options, basic=basic)
    plain = build_argv(binary, model, BASELINE, basic=basic)
    assert not set(plain).intersection(DRAFT_FLAGS)


EFFORT_MAP = """{%- set reasoning_effort = reasoning_effort | default('xhigh', true) -%}
{%- set reasoning_effort_map = {'low': 8, 'medium': 32, 'high': 256, 'xhigh': 512} -%}
{%- if not (reasoning_effort is string and reasoning_effort in reasoning_effort_map) -%}
    {{- raise_exception('Unsupported reasoning_effort') -}}
{%- endif -%}"""


def glimmer(folder):
    name = 'Muse-Glimmer-1.5-30B'
    path = target(folder, name, 'muse-glimmer', [('tokenizer.chat_template', 8, string(EFFORT_MAP)),
                                               ('tokenizer.ggml.pre', 8, string('inkling2'))])
    proj = gguf(folder / 'mmproj.gguf', 'clip', name=name,
                extra=[('clip.vision.projector_type', 8, string('muse-glimmer-1.5'))])
    draft = assistant(folder / 'dflash' / 'draft.gguf', name=name + '-assistant')
    return path, proj, draft


def test_glimmer_template_and_pinned_projector_policy(tmp_path):
    from lmdash.engine import STARTER_VERSION, build_argv
    from lmdash.library import _reasoning_effort
    from test_engine import BASIC, FLAGS, STARTER_FLAGS, fake_build
    path, proj, draft = glimmer(tmp_path)
    row = Library(tmp_path / 'catalog', None, basic=True).add(str(path))
    assert row['reasoning_effort'] == dict(default='xhigh', levels=['low', 'medium', 'high', 'xhigh'])
    assert not _reasoning_effort(EFFORT_MAP.replace('raise_exception', 'ignore'))
    assert not _reasoning_effort(EFFORT_MAP.replace("'low'", "'bogus'"))
    binary = fake_build(tmp_path / 'llama-server', [*FLAGS, *STARTER_FLAGS, *DRAFT_FLAGS, '--no-mmproj'],
                        'none,draft-dflash,draft-dflash2', version=STARTER_VERSION)
    opts = dict(BASIC, gpu_layers='all', dflash=str(draft), reasoning_effort='high')
    argv = build_argv(binary, row, dict(opts, projector=str(proj)), basic=True)
    assert 'draft-dflash2' in argv and '--mmproj' in argv
    fake_build(binary, flags=[*FLAGS, *DRAFT_FLAGS], types='none,draft-dflash',
               version='version: 1.0.0-dev (build 12359, commit b1b770d90)')
    with pytest.raises(ValueError, match='inkling2'):
        build_argv(binary, row, BASIC, basic=True)


TUNING = ['--fit', '-b', '-ub', '--cache-ram', '--load-mode', '--image-max-tokens', '--webui']


def test_glimmer_one_click_recipe_is_optional_and_roundtrips(tmp_path):
    from types import SimpleNamespace
    from fastapi.testclient import TestClient
    from lmdash.adapters import EngineCatalog, LlamaCpp
    from lmdash.api import create_app
    from test_engine import FLAGS, STARTER_FLAGS, fake_build

    path, projector, draft = glimmer(tmp_path)
    flags = [*FLAGS, *STARTER_FLAGS, *TUNING, *DRAFT_FLAGS]
    binary = fake_build(tmp_path / 'llama-server', flags, 'none,draft-dflash2')
    lib = Library(tmp_path / 'catalog', None, basic=True, default_port=31677)
    key = lib.add(str(path))['id']
    llama = LlamaCpp(lib, binary, basic=True, default_port=31677)
    calls = []
    def launch(argv, *args, **kwargs):
        calls.append((argv, kwargs))
        return {'state': 'loading'}
    backend = SimpleNamespace(library=lib, root=None, engines=EngineCatalog(llama), runs=SimpleNamespace(launch=launch))
    with TestClient(create_app(backend=backend, port=31678), base_url='http://127.0.0.1:31678',
                    headers={'X-LMDash-Request': '1'}) as client:
        [model] = client.get('/api/library').json()['models']
        [seed] = lib.presets(key)
        assert 'dflash' not in seed['options'] and 'port' not in model['suggestion']['options']
        options = {**seed['options'], **model['suggestion']['options']}
        # Browser JSON serializes whole-number floats as integers.
        options.update(temperature=1, repeat_penalty=1)
        body = {'model_id': key, 'options': options}
        preview = client.post('/api/preview', json=body)
        assert preview.is_success, preview.text
        argv = preview.json()['argv']
        expected = {'-m': str(path), '--mmproj': str(projector), '--alias': 'muse-glimmer-1.5-30b',
                    '--host': '127.0.0.1', '--port': '31677', '--cors-origins': 'localhost',
                    '-c': '131072', '-np': '1', '-ngl': 'all', '--fit': 'off', '-fa': 'on',
                    '-ctk': 'f16', '-ctv': 'f16', '-b': '512', '-ub': '512', '--cache-ram': '2048',
                    '--reasoning': 'auto', '--reasoning-effort': 'high', '--temp': '1.0',
                    '--top-k': '64', '--top-p': '0.95', '--min-p': '0', '--repeat-penalty': '1.0',
                    '-md': str(draft), '--spec-type': 'draft-dflash2', '--spec-draft-ngl': 'all',
                    '--spec-draft-n-max': '7', '--spec-draft-sampling': 'probabilistic',
                    '-ctkd': 'f16', '-ctvd': 'f16', '--load-mode': 'dio', '--image-max-tokens': '2048'}
        switches = {'--offline', '--webui', '--jinja'}
        assert len(argv) == 1 + 2 * len(expected) + len(switches) and switches <= set(argv)
        assert all(argv[argv.index(k) + 1] == v for k, v in expected.items())
        assert client.post(f'/api/presets/{key}', json={'name':'My settings', 'options':options}).is_success
        assert not calls and lib.presets(key)[1]['options'] == options
        assert client.post('/api/launch', json=body).is_success and calls[0][0] == argv
        assert calls[0][1]['configuration'] == body
        draft.unlink()
        assert 'suggestion' not in client.get('/api/library').json()['models'][0]
        assert client.post('/api/launch', json=body).status_code == 422 and len(calls) == 1


@pytest.mark.parametrize('override', [dict(batch_size=True), dict(ubatch_size=1.5), dict(cache_ram=-1),
                                      dict(image_max_tokens=0), dict(fit_off='yes'), dict(load_mode='auto'),
                                      dict(batch_size=2, ubatch_size=3), dict(draft_sampling='greedy')])
def test_tuning_fields_are_typed(override):
    from lmdash.engine import validate_options
    from test_engine import BASIC
    with pytest.raises(ValueError):
        validate_options({**BASIC, **override}, basic=True)


def test_recheck_draft_before_switch_and_reject_missing_draft_at_submission(tmp_path):
    from lmdash.adapters import LlamaCpp
    from lmdash.runs import _validate
    from test_engine import BASIC, FLAGS, fake_build
    binary = fake_build(tmp_path / 'llama-server', [*FLAGS, *DRAFT_FLAGS], 'none,draft-dflash2')
    library = Library(tmp_path / 'catalog', None, basic=True)
    draft = assistant(tmp_path / 'draft.gguf')
    model = library.add(str(target(tmp_path)))
    spec = LlamaCpp(library, binary, basic=True).spec(model, dict(BASIC, dflash=str(draft)))
    assert spec.before_claim
    spec.before_claim()
    draft.unlink()
    with pytest.raises(ValueError, match='drafter'):
        spec.before_claim()
    with pytest.raises(ValueError, match='-md'):
        _validate(spec.argv, spec.model_name, spec.port, spec.engine)


def test_old_drafter_library_rows_are_not_targets(tmp_path):
    import json
    library = Library(tmp_path / 'catalog', None, basic=True)
    row = library.add(str(target(tmp_path)))
    row['architecture'] = 'dflash'
    with library._db() as db:
        db.execute('UPDATE models SET data=?', (json.dumps(row),))
    assert not library.models()
    assert library.presets(row['id'])  # No destructive migration.
