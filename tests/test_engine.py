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


def fake_build(path, flags=FLAGS, types="none,draft-mtp"):
    help_text = "\n".join(flag + (" " + types if flag == "--spec-type" else " N")
                          for flag in flags)
    path.write_text("#!/usr/bin/env python3\nimport sys\n"
                    "if sys.argv[1:] == ['--version']: print('version: test (build 1)', file=sys.stderr)\n"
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


def test_verified_9b_argv(inputs):
    from lmdash.engine import build_argv
    binary, model = inputs
    assert build_argv(binary, model, BASELINE) == [
        str(binary), "-m", model["path"], "--alias", "Qwen3.5-9B-Uncensored",
        "-c", "65000", "-ctk", "q4_0", "-ctv", "q4_0", "--jinja", "--reasoning",
        "off", "--reasoning-preserve", "-ngl", "all", "-np", "1", "--temp", "1.0",
        "--top-k", "20", "--top-p", "0.95", "--min-p", "0", "--repeat-penalty",
        "1.0", "-fa", "on", "--metrics", "--cors-origins", "localhost", "--host",
        "127.0.0.1", "--port", "8080",
    ]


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
