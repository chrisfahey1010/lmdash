from types import SimpleNamespace

from fastapi.testclient import TestClient

from lmdash.adapters import EngineCatalog, LlamaCpp
from lmdash.api import create_app


def backend(llama, *native):
    return SimpleNamespace(root=llama.binary.parent, engines=EngineCatalog(llama, *native))


def source(engine, *models):
    return SimpleNamespace(id=engine, models=lambda: list(models), describe=lambda: {'available': True})


def test_catalog_groups_same_checkpoint_without_merging_same_names(tmp_path):
    primary, ple, same_name = (tmp_path / name for name in ('primary.gguf', 'ple.gguf', 'other.gguf'))
    for path in (primary, ple, same_name):
        path.touch()
    alias = tmp_path / 'alias.gguf'
    alias.symlink_to(primary)
    local = {'id': 'local', 'name': 'Model · Quant', 'path': str(alias), 'available': True}
    llama = LlamaCpp(SimpleNamespace(models=lambda: [local]), tmp_path / 'llama-server',
                     probe=lambda _: {'available': True})
    rows = [{'id': f'strata:{profile}', 'engine': 'strata', 'name': local['name'], 'available': True,
             'profile': profile, 'weights': [str(path)], 'companions': [str(ple)]}
            for profile, path in [('base', primary), ('alternate', primary), ('different', same_name)]]
    maya = {'id': 'maya:inkling-2-mini', 'engine': 'maya', 'name': local['name'], 'available': True,
            'weights': [str(primary)], 'architecture': 'inkling2'}
    client = TestClient(create_app(backend=backend(llama, source('strata', *rows), source('maya', maya)), port=7878),
                        base_url='http://localhost:7878')
    response = client.get('/api/library').json()
    assert response['models'] == [local, *rows, maya]
    entries = response['model_entries']
    assert len(entries) == 3
    assert [row['targets'] for row in entries] == [
        {'llama.cpp': ['local'], 'maya': [maya['id']]},
        {'strata': ['strata:base', 'strata:alternate']},
        {'strata': ['strata:different']},
    ]
    assert len({row['id'] for row in entries}) == len(entries)
    assert entries[0]['gguf_path'] == str(primary)
    assert not entries[1].get('gguf_path')  # The native/PLE pair is not an ordinary GGUF split.


def test_old_installed_llama_build_blocks_inkling_without_blocking_other_builds(tmp_path):
    weights = tmp_path / 'Inkling.gguf'
    weights.touch()
    maya = {'id': 'maya:inkling-2-mini', 'engine': 'maya', 'name': 'Inkling 2 Mini', 'available': True,
            'weights': [str(weights)], 'architecture': 'inkling2'}
    old = 'version: 0.1.2-dev (build 10523, commit d59d455fd)'
    version = old
    llama = LlamaCpp(SimpleNamespace(models=lambda: []), tmp_path / 'llama-server',
                     probe=lambda _: {'available': True, 'version': version})
    client = TestClient(create_app(backend=backend(llama, source('maya', maya)), port=7878),
                        base_url='http://localhost:7878')
    entry, = client.get('/api/library').json()['model_entries']
    assert entry['targets'] == {'maya': [maya['id']]}
    assert 'inkling2' in entry['incompatible']['llama.cpp']
    version = 'version: custom Inkling build'
    trial, = client.get('/api/library').json()['model_entries']
    assert trial['id'] == entry['id']
    assert 'llama.cpp' not in trial.get('incompatible', {})
    assert trial['gguf_path'] == str(weights)
