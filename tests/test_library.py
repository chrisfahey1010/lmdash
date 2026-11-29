import struct
from concurrent.futures import ThreadPoolExecutor

import pytest


def string(text):
    encoded = text.encode()
    return struct.pack('<Q', len(encoded)) + encoded


def gguf(path, arch='qwen35', layers=None, tensors=('token_embd.weight',), name=None, extra=()):
    """Small v3 header, metadata and tensor index; no real weights or user data."""
    kv = [("general.architecture", 8, string(arch)), *extra]
    if name is not None:
        kv.append(('general.name', 8, string(name)))
    if layers is not None:
        kv.append((arch + '.nextn_predict_layers', 4, struct.pack('<I', layers)))
    header = struct.pack('<4sIQQ', b'GGUF', 3, len(tensors), len(kv))
    meta = b''.join(string(k) + struct.pack('<I', t) + value for k, t, value in kv)
    index = b''.join(string(n) + struct.pack('<IQIQ', 1, 1, 0, i * 32)
                     for i, n in enumerate(tensors))
    payload = header + meta + index
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload + b'\x00' * (-len(payload) % 32 + 32 * len(tensors)))
    return path


def test_catalog_seeds_and_persists_verified_9b(tmp_path):
    from lmdash.library import Library
    root, db = tmp_path / 'models', tmp_path / 'storage' / 'library.db'
    path = gguf(root / 'one' / 'Qwen3.5-9B-HauhauCS-Q4_K_M.gguf')
    lib = Library(db, root)
    lib.scan()
    [model] = lib.models()
    assert model['architecture'] == 'qwen35' and model['mtp'] == 'absent'
    assert model['path'] == str(path) and model['available'] is True
    assert model['size_bytes'] == path.stat().st_size and model['projectors'] == []
    [preset] = lib.presets(model['id'])
    assert 'verified' in preset['name'].lower()
    assert preset['options'] == dict(alias='Qwen3.5-9B-Uncensored', context=65000,
        cache_k='q4_0', cache_v='q4_0', reasoning='off', gpu_layers='all',
        temperature=1.0, top_k=20, top_p=0.95, min_p=0, repeat_penalty=1.0,
        mtp=False, draft_max=2, projector='', port=8080)
    lib.scan()
    reopened = Library(db, root)
    assert reopened.models() == [model]
    assert reopened.presets(model['id']) == [preset]


def test_rescan_preserves_legacy_model_identity_and_uncustomized_presets(tmp_path):
    import json
    from lmdash.engine import build_argv
    from lmdash.library import Library
    from test_engine import fake_build

    db, root = tmp_path / 'legacy.sqlite3', tmp_path / 'models'
    model_file = gguf(root / 'Demo model.gguf')
    lib = Library(db, root)
    model = lib.add(str(model_file))
    [seed] = lib.presets(model['id'])
    model['name'] = 'Saved Demo display name'
    # A snapshot of an older automatic seed: same reserved name but older
    # values, plus a historical MTP recommendation that current metadata rejects.
    unchanged = {**seed, 'options': {**seed['options'], 'alias': 'private-demo',
                                      'context': 3072, 'port': 26547}}
    retired = {**seed, 'id': 'fixture-mtp', 'name': 'Suggested MTP · untested',
               'options': {**seed['options'], 'mtp': True}}
    with lib._db() as sql:
        sql.execute('UPDATE models SET data=? WHERE id=?', (json.dumps(model), model['id']))
        sql.execute('UPDATE presets SET options=? WHERE id=?', (json.dumps(unchanged['options']), seed['id']))
        sql.execute('INSERT INTO presets(id, model_id, name, options) VALUES (?, ?, ?, ?)',
                    (retired['id'], retired['model_id'], retired['name'], json.dumps(retired['options'])))
        assert [r[0] for r in sql.execute('SELECT customized FROM presets')] == [0, 0]

    binary = fake_build(tmp_path / 'llama-server')
    command = build_argv(binary, model, unchanged['options'])
    reopened = Library(db, root)
    assert reopened.scan()['scanned'] == 1
    assert reopened.presets(model['id']) == [unchanged, retired]
    assert reopened.models() == [model]
    assert build_argv(binary, reopened.models()[0], reopened.presets(model['id'])[0]['options']) == command
    basic = Library(db, root, basic=True, default_port=31677)
    assert basic.scan()['scanned'] == 1
    assert basic.models() == [model] and basic.presets(model['id']) == [unchanged, retired]


def test_shards_are_one_entry_and_a_missing_part_blocks_launch(tmp_path):
    from lmdash.library import Library
    root = tmp_path / 'root'
    first = gguf(root / 'Mixture-00001-of-00002.gguf', layers=1)
    second = gguf(root / 'Mixture-00002-of-00002.gguf', tensors=('blk.64.nextn.eh_proj.weight',))
    lib = Library(tmp_path / 'data.db', root)
    added = lib.add(str(second))
    lib.scan()
    assert lib.models() == [added]
    assert added['path'] == str(first) and added['mtp'] == 'present'
    assert added['size_bytes'] == first.stat().st_size + second.stat().st_size
    assert added['available'] and 'nextn' in added['mtp_evidence']
    assert lib.presets(added['id'])[0]['options']['mtp'] is False
    first.unlink()
    lib.scan()
    [missing] = lib.models()
    assert missing['id'] == added['id'] and not missing['available']
    gguf(first, layers=1)
    lib.scan()
    [restored] = lib.models()
    assert restored['id'] == added['id'] and restored['available'] and restored['mtp'] == 'present'


def test_projectors_are_local_candidates_not_automatic_or_models(tmp_path):
    from lmdash.library import Library
    root = tmp_path / 'root'
    normal = gguf(root / 'release' / 'model.gguf', layers=1)
    named = gguf(normal.parent / 'Qwen-mmproj-F16.gguf', arch='clip')
    metadata_only = gguf(normal.parent / 'vision.gguf', arch='clip')
    gguf(root / 'other-release' / 'mmproj-F32.gguf', arch='clip')
    lib = Library(tmp_path / 'db', root)
    assert lib.add(str(normal))['projectors'] == sorted(map(str, (named, metadata_only)))
    lib.scan()
    [m] = lib.models()
    assert m['mtp'] == 'unknown'  # metadata alone is not sufficient evidence
    assert lib.presets(m['id'])[0]['options']['projector'] == ''
    with pytest.raises(ValueError, match='projector'):
        lib.add(str(metadata_only))


def test_custom_presets_survive_parallel_writes_and_rescan(tmp_path):
    from lmdash.library import Library
    root, db = tmp_path / 'r', tmp_path / 'db'
    path = gguf(root / 'model.gguf')
    lib = Library(db, root)
    m = lib.add(str(path))
    [seed] = lib.presets(m['id'])
    options = dict(seed['options'], context=2048)
    def save(i):
        peer = Library(db, root)
        peer.scan()
        return peer.save_preset(m['id'], f'Custom {i}', options)
    with ThreadPoolExecutor(max_workers=4) as executor:
        saved = list(executor.map(save, range(8)))
    assert len({p['id'] for p in saved}) == 8
    update = lib.save_preset(m['id'], 'Custom 2', dict(options, port=9090))
    assert update['id'] == saved[2]['id']
    assert {p['id'] for p in Library(db, root).presets(m['id'])} == {seed['id'], *(p['id'] for p in saved)}
    assert update in lib.presets(m['id']) and seed in lib.presets(m['id'])
    with pytest.raises(ValueError, match='name'):
        lib.save_preset(m['id'], seed['name'], options)
    with pytest.raises(ValueError, match='model'):
        lib.save_preset('unknown-id', 'Test', options)
    with pytest.raises(ValueError, match='context'):
        lib.save_preset(m['id'], 'Broken', dict(options, context=[]))


@pytest.mark.parametrize('stem, alias', [
    ('Qwen3.8-27B-UD-Q4_K_M', 'Qwen3.8-27B-Q4_K_M'),
    ('Qwen3.8-27B-Uncensored-HauhauCS-Aggressive-Q4_K_P', 'Qwen3.8-27B-Uncensored'),
])
def test_27b_suggestions_not_passed_off_as_verified(tmp_path, stem, alias):
    from lmdash.library import Library
    lib = Library(tmp_path / 'db', tmp_path)
    m = lib.add(str(gguf(tmp_path / f'{stem}.gguf', layers=1, tensors=('blk.64.nextn.eh_proj.weight',))))
    plain, mtp = lib.presets(m['id'])
    assert all('untested' in p['name'].lower() and p['options']['alias'] == alias for p in (plain, mtp))
    assert not plain['options']['mtp'] and mtp['options']['mtp']
    assert plain['options']['context'] <= 8192 and plain['options']['projector'] == ''


def test_catalog_reports_explicit_template_effort_not_a_filename_guess(tmp_path):
    import json
    from lmdash.library import Library

    lib = Library(tmp_path / 'db', tmp_path)
    template = (
        "{%- set resolved_reasoning_effort = reasoning_effort|default('xhigh') %}\n"
        "{%- if resolved_reasoning_effort not in ('xhigh', 'medium', 'low') %}"
        "{{ raise_exception('unsupported effort') }}{% endif %}"
    )
    supported = gguf(tmp_path / 'renamed.gguf', extra=[('tokenizer.chat_template', 8, string(template))])
    name_only = gguf(tmp_path / 'Qwen3.8-27B-UD-Q4_K_M.gguf')
    lib.scan()
    model = next(m for m in lib.models() if m['path'] == str(supported))
    effort = {'levels': ['low', 'medium', 'xhigh'], 'default': 'xhigh'}
    assert model['reasoning_effort'] == effort
    assert next(m for m in lib.models() if m['path'] == str(name_only))['reasoning_effort'] is None
    # A pre-upgrade catalog also exposes metadata without requiring a full rescan.
    del model['reasoning_effort']
    with lib._db() as db:
        db.execute('UPDATE models SET data=? WHERE id=?', (json.dumps(model), model['id']))
    assert next(m for m in lib.models() if m['id'] == model['id'])['reasoning_effort'] == effort


def test_external_file_removal_and_replacement_invalidate_cached_evidence(tmp_path):
    from lmdash.engine import build_argv
    from lmdash.library import Library
    from test_engine import fake_build
    root, db = tmp_path / 'scan', tmp_path / 'db'
    root.mkdir()
    other = gguf(tmp_path / 'external' / 'Mixed.gguf', layers=1, tensors=('blk.10.nextn.norm.weight',))
    lib = Library(db, root)
    model = lib.add(str(other))
    saved = lib.presets(model['id'])
    draft = next(p['options'] for p in saved if p['options']['mtp'])
    other.unlink()
    assert not Library(db, root).models()[0]['available']
    gguf(other)
    assert not lib.models()[0]['available']
    lib.scan()
    [fresh] = lib.models()
    assert fresh['id'] == model['id'] and fresh['available'] and fresh['mtp'] == 'absent'
    assert lib.presets(fresh['id']) == saved
    with pytest.raises(ValueError, match='MTP requires verified'):
        build_argv(fake_build(tmp_path / 'llama-server'), fresh, draft)


def test_malformed_gguf_keeps_catalog_usable_and_does_not_claim_absence(tmp_path):
    from lmdash.library import Library
    lib = Library(tmp_path / 'db', tmp_path)
    gguf(tmp_path / 'healthy.gguf')
    bad = tmp_path / 'damaged.gguf'
    bad.write_bytes(struct.pack('<4sIQQ', b'GGUF', 3, 1, 1) + struct.pack('<Q', 2**63))
    junk = tmp_path / 'impostor.gguf'
    junk.write_text('not gguf')
    lib.scan()
    by_name = {m['name']: m for m in lib.models()}
    assert set(by_name) == {'healthy', 'damaged'}
    m = by_name['damaged']
    assert not m['available'] and m['mtp'] == 'unknown' and m['error']
    with pytest.raises(ValueError, match='GGUF'):
        lib.add(str(junk))


def test_disagrees_with_declared_shard_count(tmp_path):
    from lmdash.library import Library
    lib = Library(tmp_path / 'db', tmp_path)
    renamed = gguf(tmp_path / 'renamed.gguf', extra=[('split.count', 2, struct.pack('<H', 4))])
    m = lib.add(str(renamed))
    assert not m['available'] and 'shard' in m['error']


def test_snapshot_symlink_preserves_gguf_name_and_local_projector(tmp_path):
    from lmdash.library import Library
    root = tmp_path / 'snapshot'
    root.mkdir()
    blob = gguf(tmp_path / 'blobs' / '123456')
    model, projector = root / 'Chat.gguf', root / 'mmproj.gguf'
    model.symlink_to(blob)
    projector.symlink_to(gguf(tmp_path / 'blobs' / '7890', arch='clip'))
    lib = Library(tmp_path / 'db', root)
    lib.scan()
    [m] = lib.models()
    assert m['path'] == str(model) and m['projectors'] == [str(projector)]


def test_generic_projector_is_not_offered_across_unrelated_models(tmp_path):
    from lmdash.library import Library
    root = tmp_path / 'shared'
    gguf(root / 'alpaca.gguf', arch='llama')
    gguf(root / 'qwen.gguf', arch='qwen35')
    gguf(root / 'mmproj.gguf', arch='clip')
    lib = Library(tmp_path / 'db', root)
    lib.scan()
    assert len(lib.models()) == 2
    assert all(m['projectors'] == [] for m in lib.models())


def test_replaced_projector_requires_rescan_only_for_vision(tmp_path):
    from lmdash.library import Library
    from lmdash.engine import build_argv
    from test_engine import fake_build
    projector = gguf(tmp_path / 'mmproj.gguf', arch='clip')
    lib = Library(tmp_path / 'db', tmp_path)
    m = lib.add(str(gguf(tmp_path / 'model.gguf')))
    options = lib.presets(m['id'])[0]['options']
    binary = fake_build(tmp_path / 'llama-server')
    projector.write_text('not a projector')
    assert build_argv(binary, m, options)
    with pytest.raises(ValueError, match='projector'):
        build_argv(binary, m, dict(options, projector=str(projector)))
