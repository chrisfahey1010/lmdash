"""Golden argv transcribed from the working launch, not its commentary."""
from pathlib import Path

import pytest


BASELINE = dict(alias="Qwen3.5-9B-Uncensored", context=65000, cache_k="q4_0",
                cache_v="q4_0", reasoning="off", gpu_layers="all", temperature=1.0,
                top_k=20, top_p=0.95, min_p=0, repeat_penalty=1.0, mtp=False,
                draft_max=2, projector="", port=8080)
FLAGS = ("-m --alias -c -ctk -ctv --jinja --reasoning --reasoning-preserve -ngl -np "
         "--temp --top-k --top-p --min-p --repeat-penalty -fa --metrics --cors-origins "
         "--host --port --mmproj --reasoning-budget --reasoning-effort --spec-type --spec-draft-n-max").split()
BASIC = dict(alias='local model', context=2048, gpu_layers='0', port=31677)
CORE_FLAGS = ['-m', '--alias', '--host', '--port', '-c', '-ngl']
STARTER_FLAGS = ['-np', '-t', '-tb', '--threads-http', '--offline', '--no-webui']


def fake_build(path, flags=FLAGS, types="none,draft-mtp", *, version='version: test (build 1)', marker=None):
    help_text = "\n".join(flag + (" " + types if flag == "--spec-type" else " N")
                          for flag in flags)
    log = '' if marker is None else f'with open({str(marker)!r}, "a") as out: out.write(" ".join(sys.argv[1:]) + "\\n")\n'
    path.write_text("#!/usr/bin/env python3\nimport sys\n" + log +
                    f"if sys.argv[1:] == ['--version']: print({version!r}, file=sys.stderr)\n"
                    f"elif sys.argv[1:] == ['--help']: print({help_text!r})\n"
                    "else: sys.exit(1)\n")
    path.chmod(0o700)
    return path


@pytest.fixture
def inputs(tmp_path):
    binary = fake_build(tmp_path / "llama-server")
    path = tmp_path / "9B model.gguf"
    path.touch()
    return binary, dict(path=str(path), mtp="absent", available=True, projectors=[])


@pytest.mark.parametrize('layers', ['all', '00'])
def test_verified_9b_argv(inputs, layers):
    from lmdash.engine import build_argv
    binary, model = inputs
    assert build_argv(binary, model, dict(BASELINE, gpu_layers=layers)) == [
        str(binary), "-m", model["path"], "--alias", "Qwen3.5-9B-Uncensored",
        "-c", "65000", "-ctk", "q4_0", "-ctv", "q4_0", "--jinja", "--reasoning",
        "off", "--reasoning-preserve", "-ngl", layers, "-np", "1", "--temp", "1.0",
        "--top-k", "20", "--top-p", "0.95", "--min-p", "0", "--repeat-penalty",
        "1.0", "-fa", "on", "--metrics", "--cors-origins", "localhost", "--host",
        "127.0.0.1", "--port", "8080",
    ]


def test_basic_gguf_launch_works_with_supported_core_flags(inputs):
    from lmdash.engine import build_argv

    binary, model = inputs
    fake_build(binary, CORE_FLAGS)
    assert build_argv(binary, model, BASIC, basic=True) == [
        str(binary), '-m', model['path'], '--alias', 'local model',
        '--host', '127.0.0.1', '--port', '31677', '-c', '2048', '-ngl', '0',
    ]


def test_basic_launch_uses_advertised_starter_defaults_not_advanced_flags(inputs):
    from lmdash.engine import build_argv

    binary, model = inputs
    fake_build(binary, [*FLAGS, *STARTER_FLAGS])
    argv = build_argv(binary, model, BASIC, basic=True)
    assert argv == [
        str(binary), '-m', model['path'], '--alias', 'local model', '--host', '127.0.0.1',
        '--port', '31677', '-c', '2048', '-ngl', '0', '-np', '1', '-t', '4', '-tb', '4',
        '--threads-http', '2', '--offline', '--no-webui',
    ]


def test_basic_launch_uses_known_advertised_aliases(inputs):
    from lmdash.engine import build_argv

    binary, model = inputs
    fake_build(binary, ['--model', '--alias', '--host', '--port', '--ctx-size', '--n-gpu-layers',
                        '--parallel', '--threads', '--threads-batch', '--no-ui'])
    assert build_argv(binary, model, BASIC, basic=True) == [
        str(binary), '--model', model['path'], '--alias', 'local model', '--host', '127.0.0.1',
        '--port', '31677', '--ctx-size', '2048', '--n-gpu-layers', '0', '--parallel', '1',
        '--threads', '4', '--threads-batch', '4', '--no-ui',
    ]


@pytest.mark.parametrize('layers', ['0', '00', '000', '0000'])
@pytest.mark.parametrize('missing', [None, '--offline', '--device', '--no-kv-offload', '--no-op-offload', '--no-mmproj'])
def test_pinned_cpu_build_requires_explicit_cpu_and_offline_flags(inputs, missing, layers):
    from lmdash.engine import build_argv

    binary, model = inputs
    pinned = ['--device', '--no-kv-offload', '--no-op-offload', '--no-mmproj']
    fake_build(binary, [flag for flag in [*CORE_FLAGS, *STARTER_FLAGS, *pinned] if flag != missing])
    binary.write_text(binary.read_text().replace('test (build 1)', '1.0.0-dev (build 12359, commit b1b770d90)'))
    options = dict(BASIC, gpu_layers=layers)
    if missing:
        with pytest.raises(ValueError, match=f'Unsupported.*{missing}'):
            build_argv(binary, model, options, basic=True)
        return
    argv = build_argv(binary, model, options, basic=True)
    assert argv[argv.index('-ngl') + 1] == layers
    assert argv[argv.index('--device') + 1] == 'none'
    assert {'--offline', '--no-kv-offload', '--no-op-offload', '--no-mmproj'} <= set(argv)


def test_basic_launch_never_drops_required_cpu_offload_setting(inputs):
    from lmdash.engine import build_argv

    binary, model = inputs
    fake_build(binary, CORE_FLAGS[:-1])
    with pytest.raises(ValueError, match=r'Unsupported.*GPU layers.*-ngl'):
        build_argv(binary, model, BASIC, basic=True)


@pytest.mark.parametrize('options, flag', [
    ({'cache_k': 'f16'}, '-ctk'), ({'cache_v': 'f16'}, '-ctv'),
    ({'reasoning': 'off'}, '--reasoning'), ({'reasoning_budget': 0}, '--reasoning-budget'),
    ({'reasoning_effort': 'low'}, '--reasoning-effort'), ({'temperature': 0}, '--temp'),
    ({'top_k': 0}, '--top-k'), ({'top_p': 0}, '--top-p'), ({'min_p': 0}, '--min-p'),
    ({'repeat_penalty': 1}, '--repeat-penalty'), ({'mtp': True}, '--spec-type'),
    ({'projector': '<projector>'}, '--mmproj'),
])
def test_basic_launch_rejects_explicit_unsupported_features(inputs, tmp_path, options, flag):
    from lmdash.engine import build_argv

    binary, model = inputs
    projector = tmp_path / 'vision projector.gguf'
    projector.touch()
    model.update(mtp='present', projectors=[str(projector)], reasoning_effort={'levels': ['low']})
    if 'projector' in options:
        options = {'projector': str(projector)}
    fake_build(binary, CORE_FLAGS)
    with pytest.raises(ValueError, match='Unsupported.*' + flag):
        build_argv(binary, model, dict(BASIC, **options), basic=True)
    fake_build(binary)
    assert flag in build_argv(binary, model, dict(BASIC, **options), basic=True)


def test_probe_uses_help_and_detects_replaced_build(inputs):
    from lmdash.engine import build_argv, capabilities
    binary, model = inputs
    caps = capabilities(binary)
    assert caps['available'] and caps['mtp'] and 'build 1' in caps['version']
    fake_build(binary, [f for f in FLAGS if f != '--reasoning'], types='none,draft-simple')
    assert not capabilities(binary)['mtp']
    with pytest.raises(ValueError, match='--reasoning'):
        build_argv(binary, model, BASELINE)


def test_reasoning_effort_is_an_optional_template_default(inputs):
    from lmdash.engine import build_argv, capabilities
    binary, model = inputs
    model['reasoning_effort'] = {'levels': ['low', 'medium', 'xhigh'], 'default': 'xhigh'}
    assert capabilities(binary)['reasoning_effort']
    for level in model['reasoning_effort']['levels']:
        argv = build_argv(binary, model, dict(BASELINE, reasoning='auto', reasoning_effort=level))
        assert argv[argv.index('--reasoning') + 1] == 'auto'
        assert argv[argv.index('--reasoning-effort') + 1] == level
    assert '--reasoning-effort' not in build_argv(binary, model, dict(BASELINE, reasoning='on', reasoning_effort=None))
    with pytest.raises(ValueError, match='template'):
        build_argv(binary, model, dict(BASELINE, reasoning='on', reasoning_effort='high'))
    with pytest.raises(ValueError, match='template'):
        build_argv(binary, dict(model, reasoning_effort=None), dict(BASELINE, reasoning='on', reasoning_effort='low'))
    with pytest.raises(ValueError, match='off'):
        build_argv(binary, model, dict(BASELINE, reasoning_effort='low'))
    fake_build(binary, [flag for flag in FLAGS if flag != '--reasoning-effort'])
    assert not capabilities(binary)['reasoning_effort']
    with pytest.raises(ValueError, match='--reasoning-effort'):
        build_argv(binary, model, dict(BASELINE, reasoning='on', reasoning_effort='low'))


def test_missing_binary_has_actionable_error(inputs):
    from lmdash.engine import build_argv, capabilities
    binary, model = inputs
    binary.unlink()
    caps = capabilities(binary)
    assert not caps['available'] and not caps['mtp'] and caps['error']
    with pytest.raises(ValueError, match='llama-server'):
        build_argv(binary, model, BASELINE)


def test_mtp_budget_projector_are_explicit(inputs, tmp_path):
    from lmdash.engine import build_argv
    binary, model = inputs
    projector = tmp_path / 'image projector.gguf'
    projector.touch()
    model.update(mtp='present', projectors=[str(projector)])
    opts = dict(BASELINE, mtp=True, projector=str(projector), reasoning='on', reasoning_budget=8192)
    argv = build_argv(binary, model, opts)
    for flag, value in [('--spec-type', 'draft-mtp'), ('--spec-draft-n-max', '2'),
                        ('--mmproj', str(projector)), ('--reasoning-budget', '8192')]:
        assert argv[argv.index(flag) + 1] == value
    for status in ('absent', 'unknown'):
        with pytest.raises(ValueError, match='MTP'):
            build_argv(binary, dict(model, mtp=status), opts)
    fake_build(binary, types='none')
    with pytest.raises(ValueError, match='draft-mtp'):
        build_argv(binary, model, opts)


@pytest.mark.parametrize('change', [
    {'reasoning': 'yes'}, {'context': '4096'}, {'context': True}, {'context': -1},
    {'mtp': 1}, {'port': 65536}, {'alias': '--help'}, {'alias': 'a\nb'},
    {'cache_k': 'random'}, {'cache_v': '--host'}, {'gpu_layers': '-2'},
    {'draft_max': 0}, {'reasoning_budget': -2}, {'top_p': 1.5}, {'min_p': -0.1},
    {'temperature': float('nan')}, {'top_k': 2.5}, {'repeat_penalty': -1},
    {'host': '0.0.0.0'}, {'extra_flags': ['--flash-attn']},
])
def test_rejects_invalid_options(inputs, change):
    from lmdash.engine import build_argv
    binary, model = inputs
    with pytest.raises(ValueError, match=next(iter(change))):
        build_argv(binary, model, dict(BASELINE, **change))


def test_only_available_models_and_listed_existing_projectors(inputs, tmp_path):
    from lmdash.engine import build_argv
    binary, model = inputs
    path = tmp_path / 'foreign.gguf'
    path.touch()
    opts = dict(BASELINE, projector=str(path))
    with pytest.raises(ValueError, match='projector'):
        build_argv(binary, model, opts)
    model['projectors'] = [str(path)]
    path.unlink()
    with pytest.raises(ValueError, match='projector'):
        build_argv(binary, model, opts)
    with pytest.raises(ValueError, match='available|missing'):
        build_argv(binary, dict(model, available=False), BASELINE)
    Path(model['path']).unlink()
    with pytest.raises(ValueError, match='available|missing'):
        build_argv(binary, model, BASELINE)


def test_file_replaced_after_selection_requires_rescan(inputs, tmp_path):
    from lmdash.engine import build_argv
    from lmdash.library import Library
    import struct
    binary, _ = inputs
    path = tmp_path / 'changed.gguf'
    text = lambda b: struct.pack('<Q', len(b)) + b
    path.write_bytes(struct.pack('<4sIQQ', b'GGUF', 3, 1, 1) + text(b'general.architecture') +
                     struct.pack('<I', 8) + text(b'llama') + text(b'output.weight') +
                     struct.pack('<IQIQ', 1, 1, 0, 0) + bytes(64))
    model = Library(tmp_path / 'db', tmp_path).add(str(path))
    assert build_argv(binary, model, BASELINE)
    path.write_bytes(b'not even a GGUF now')
    with pytest.raises(ValueError, match='[Rr]escan'):
        build_argv(binary, model, BASELINE)


@pytest.mark.parametrize('basic', [False, True])
@pytest.mark.parametrize('positive,negative', [('--ui', '--no-ui'), ('--webui', '--no-webui')])
def test_webui_is_explicit_local_and_capability_checked(inputs, basic, positive, negative):
    from lmdash.engine import build_argv, capabilities
    binary, model = inputs
    base = BASIC if basic else BASELINE
    fake_build(binary, FLAGS + [positive, negative])
    assert capabilities(binary)['webui'] is True
    for enable in (None, False, True):
        options = base if enable is None else dict(base, webui=enable)
        argv = build_argv(binary, model, options, basic=basic)
        assert argv[argv.index('--host') + 1] == '127.0.0.1'
        if enable:
            assert argv[argv.index('--cors-origins') + 1] == 'localhost'
        assert argv.count(positive if enable else negative) == 1
        assert (negative if enable else positive) not in argv
    fake_build(binary, FLAGS + [negative])
    assert not capabilities(binary)['webui']
    with pytest.raises(ValueError, match='WebUI'):
        build_argv(binary, model, dict(base, webui=True), basic=basic)
    for bad in (None, 1, 'false'):
        with pytest.raises(ValueError, match='webui must be a boolean'):
            build_argv(binary, model, dict(base, webui=bad), basic=basic)


def test_guided_starter_is_plain_text_on_both_platforms(inputs):
    from lmdash.engine import (LlamaCapabilities, STARTER_VERSION, pinned_cpu_starter_argv,
                               windows_cpu_starter_argv, supports_windows_cpu_starter)
    binary, model = inputs
    flags = (*CORE_FLAGS, *STARTER_FLAGS, '--device', '--no-kv-offload', '--no-op-offload', '--no-mmproj')
    assert not supports_windows_cpu_starter(LlamaCapabilities(STARTER_VERSION, flags, False))
    checked = LlamaCapabilities(STARTER_VERSION, (*flags, '--reasoning', '--webui'), True)
    argv = pinned_cpu_starter_argv(binary, model, port=30991)
    assert argv == windows_cpu_starter_argv(binary, model, port=30991, checked=checked)
    assert argv[argv.index('--reasoning') + 1] == 'off'
    assert '--no-webui' in argv and '--webui' not in argv and '--spec-type' not in argv
