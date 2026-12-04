import shlex
from pathlib import Path
from types import SimpleNamespace

from lmdash.adapters import EngineCatalog, LlamaCpp


class DemoLibrary:
    def __init__(self):
        self.items = [{"id": "m1", "path": "/models/some model.gguf"}]
        self.saved = []

    def models(self):
        return self.items

    def add(self, path):
        return self.items[0]

    def scan(self):
        return {"seen": 1}

    def presets(self, model_id):
        return self.saved

    def save_preset(self, model_id, name, options, *, create_only):
        assert create_only
        row = {"id": "p1", "name": name, "options": options}
        self.saved.append(row)
        return row


def test_end_to_end_api_contract():
    from lmdash.api import create_app

    lib = DemoLibrary()
    launches = []

    def build(binary, model, opts):
        if opts.get("mtp"):
            raise ValueError("No MTP tensors")
        return [
            str(binary),
            "-m",
            model["path"],
            "--alias",
            "test model",
            "--port",
            str(opts["port"]),
        ]

    def launch(*args, configuration, engine, identity):
        assert (engine, identity) == ('llama.cpp', 'test model')
        launches.append((args, configuration))
        return {"state": "loading"}

    b = SimpleNamespace(
        library=lib,
        root=Path("/models"),
        engines=EngineCatalog(LlamaCpp(lib, Path("/bin/llama-server"), build=build,
                                       probe=lambda _: {"available": True})),
        gpu=lambda: None,
        services=lambda: [],
        control=lambda i, a: {"id": i},
        runs=SimpleNamespace(
            launch=launch,
            logs=lambda: ["line"],
            status=lambda: {"state": "idle"},
            stop=lambda run_id: {"state": "idle"},
        ),
    )
    app = create_app(backend=b, port=7878)
    with TestClient(
        app, base_url="http://localhost:7878", headers={"X-LMDash-Request": "1"}
    ) as c:
        assert c.get("/api/library").json()["models"] == lib.items
        status = c.get("/api/status").json()
        assert {key: value for key, value in status.items() if key != "ram"} == {
            "run": {"state": "idle"},
            "services": [],
            "services_status": "ready",
            "gpu": None,
        }
        assert c.get("/api/logs").json()["lines"] == ["line"]
        assert c.post("/api/library/scan", json={}).is_success
        assert c.post(
            "/api/library/add", json={"path": "/models/some model.gguf"}
        ).is_success
        body = {"model_id": "m1", "options": {"port": 8080}}
        r = c.post("/api/preview", json=body)
        assert r.is_success
        assert c.post("/api/preview", json={**body, "engine": "llama.cpp"}).json() == r.json()
        mismatched = c.post("/api/launch", json={**body, "engine": "maya"})
        assert mismatched.status_code == 422
        assert "does not belong" in mismatched.json()["detail"]
        assert not launches
        assert shlex.split(r.json()["command"]) == r.json()["argv"]
        assert c.post(
            "/api/presets/m1", json={"name": "Coding", "options": body["options"]}
        ).is_success
        assert c.get("/api/presets/m1").json()["presets"][0]["name"] == "Coding"
        assert c.post("/api/launch", json={**body, "expected_run_id": "abc"}).is_success
        assert launches == [((r.json()["argv"], "test model", 8080, "abc"), body)]
        assert c.post(
            "/api/launch", json={**body, "options": {"port": 7878}}
        ).is_client_error
        assert (
            c.post("/api/launch", json={**body, "options": {"mtp": True}}).json()[
                "detail"
            ]
            == "No MTP tensors"
        )
        assert len(launches) == 1
        assert c.post("/api/stop", json={"expected_run_id": "abc"}).is_success
        assert c.post("/api/stop", json={}).is_client_error
        assert c.get("/api/presets/notfound").status_code == 404
        assert c.post("/api/services/higgs/start", json={}).is_success


from fastapi.testclient import TestClient

def test_basic_cpu_preset_previews_exactly_the_argv_launched(tmp_path):
    from lmdash.api import create_app
    from lmdash.library import Library
    from test_engine import CORE_FLAGS, fake_build
    from test_library import gguf

    root, inference_port, dashboard_port = tmp_path / 'models', 31677, 31678
    library = Library(tmp_path / 'db', root, basic=True, default_port=inference_port)
    # Even a model that historically got an advanced alias/preset and has a
    # projector or MTP available should get the same CPU/text-only defaults.
    stem = 'Qwen3.5-9B-HauhauCS-Q4_K_M'
    path = gguf(root / f'{stem}.gguf', layers=1, tensors=('blk.64.nextn.eh_proj.weight',))
    gguf(root / 'mmproj-F16.gguf', arch='clip')
    binary = fake_build(tmp_path / 'llama-server', CORE_FLAGS)
    llama = LlamaCpp(library, binary, basic=True, default_port=inference_port)
    launches = []

    def launch(argv, name, port, _, *, engine, identity, configuration):
        launches.append((argv, name, port, engine, identity, configuration))
        return {'state': 'loading'}

    backend = SimpleNamespace(library=library, root=root, engines=EngineCatalog(llama),
                              runs=SimpleNamespace(launch=launch))
    with TestClient(create_app(backend=backend, port=dashboard_port),
                    base_url=f'http://127.0.0.1:{dashboard_port}', headers={'X-LMDash-Request': '1'}) as c:
        engine = c.get('/api/library').json()['engine']
        assert engine['basic'] is True and engine['default_port'] == inference_port
        added = c.post('/api/library/add', json={'path': str(path)})
        assert added.is_success, added.text
        model = added.json()['model']
        assert model['name'] == stem and model['projectors'] and model['mtp'] == 'present'
        [preset] = c.get(f"/api/presets/{model['id']}").json()['presets']
        assert preset['name'] == 'CPU starter'
        options = preset['options']
        assert options == dict(alias=stem, context=2048, gpu_layers='0', port=inference_port,
                               mtp=False, draft_max=2, projector='', reasoning=None,
                               cache_k=None, cache_v=None, temperature=None, top_k=None,
                               top_p=None, min_p=None, repeat_penalty=None)
        body = {'model_id': model['id'], 'options': options}
        preview = c.post('/api/preview', json=body)
        assert preview.is_success, preview.text
        value = preview.json()
        argv = [str(binary), '-m', str(path), '--alias', stem, '--host', '127.0.0.1',
                '--port', str(inference_port), '-c', '2048', '-ngl', '0']
        assert value['argv'] == shlex.split(value['command']) == argv
        assert value['model_name'] == stem and value['port'] == inference_port
        assert c.post('/api/preview', json={**body, 'options': {k: v for k, v in options.items() if k != 'port'}}).json() == value
        assert c.post('/api/launch', json=body).json() == {'state': 'loading'}
        assert launches == [(argv, stem, inference_port, 'llama.cpp', stem, body)]
        copy = c.post(f"/api/presets/{model['id']}", json={'name': 'CPU duplicate', 'options': options})
        assert copy.is_success, copy.text
        assert copy.json()['preset']['options'] == options
        assert c.post('/api/library/scan', json={}).is_success
        assert c.get(f"/api/presets/{model['id']}").json()['presets'] == [preset, copy.json()['preset']]


def test_model_preview_and_launch_refuse_an_explicit_integration_port(tmp_path, monkeypatch):
    import sys
    from lmdash.__main__ import assemble
    from lmdash.api import create_app
    from lmdash.settings import Settings
    from lmdash.supervisor import Supervisor
    from test_engine import BASIC, CORE_FLAGS, fake_build
    from test_library import gguf
    from test_onboarding import listener, private_profile

    env = private_profile(tmp_path)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    bin_dir = Path(env['PATH'])
    bin_dir.mkdir()
    (bin_dir / 'python3').symlink_to(sys.executable)
    monkeypatch.setattr(Supervisor, 'detect', lambda: Supervisor())
    settings = Settings.load()
    settings.initialize()
    binary = fake_build(tmp_path / 'llama-server', CORE_FLAGS)
    with listener() as (_, dashboard), listener() as (_, inference), listener() as (_, integration):
        settings.config_path.write_text(f'version = 1\nport = {dashboard}\ninference_port = {inference}\n'
                                        f'kokoro_port = {integration}\nllama_binary = "{binary}"\n')
    backend = assemble(Settings.load())
    model = backend.library.add(str(gguf(tmp_path / 'model.gguf')))
    launched = []
    backend.runs.launch = lambda *args, **kwargs: launched.append(args) or {'state': 'loading'}
    with TestClient(create_app(backend=backend, port=dashboard, setup=backend.setup),
                    base_url=f'http://127.0.0.1:{dashboard}', headers={'X-LMDash-Request': '1'}) as client:
        checked = client.post('/api/setup/engine', json={'candidate_id': 'configured'})
        assert checked.is_success and checked.json()['engine']['reason'] == 'engine_capabilities_verified'
        body = {'model_id': model['id'], 'options': dict(BASIC, port=integration)}
        for route in ('preview', 'launch'):
            response = client.post('/api/' + route, json=body)
            assert response.status_code == 422 and 'integration' in response.json()['detail']
        assert not launched


def test_basic_api_distinguishes_missing_engine_from_unsupported_feature_without_launch(tmp_path):
    from lmdash.api import create_app
    from lmdash.library import Library
    from test_engine import BASIC, CORE_FLAGS, fake_build
    from test_library import gguf

    library = Library(tmp_path / 'db', None, basic=True)
    model = library.add(str(gguf(tmp_path / 'model.gguf')))
    binary = tmp_path / 'llama-server'
    backend = SimpleNamespace(library=library, engines=EngineCatalog(LlamaCpp(library, binary, basic=True)))
    with TestClient(create_app(backend=backend, port=31678), base_url='http://127.0.0.1:31678',
                    headers={'X-LMDash-Request': '1'}) as c:
        body = {'model_id': model['id'], 'options': dict(BASIC, cache_v='q8_0')}
        missing = c.post('/api/preview', json=body)
        assert missing.status_code == 422 and 'Cannot probe llama-server' in missing.json()['detail']
        fake_build(binary, CORE_FLAGS)
        unsupported = c.post('/api/preview', json=body)
        assert unsupported.status_code == 422
        assert 'Unsupported llama-server feature: value cache type.' in unsupported.json()['detail']
        # No supervisor exists in this fixture: rejected input must never reach it.
        assert c.post('/api/launch', json=body).json() == unsupported.json()
        for selector in ('basic', 'legacy'):
            options = dict(BASIC, **{selector: True})
            assert c.post('/api/preview', json={**body, 'options': options}).json()['detail'] == f'Unknown options: {selector}'


def test_save_overwrites_selected_preset_by_id_and_save_as_never_overwrites(tmp_path):
    from lmdash.api import create_app
    from lmdash.library import Library
    from test_engine import fake_build
    from test_library import gguf

    root = tmp_path / 'models'
    library = Library(tmp_path / 'db', root)
    model_id = library.add(str(gguf(root / 'model.gguf')))['id']
    other_id = library.add(str(gguf(root / 'other.gguf')))['id']
    [seed] = library.presets(model_id)
    [other] = library.presets(other_id)
    options = dict(seed['options'], context=2048)
    backend = SimpleNamespace(library=library, engines=EngineCatalog(LlamaCpp(library, fake_build(tmp_path / 'llama-server'))))
    with TestClient(create_app(backend=backend, port=7878), base_url='http://localhost:7878',
                    headers={'X-LMDash-Request': '1'}) as c:
        path = f'/api/presets/{model_id}'
        updated = c.post(f"{path}/{seed['id']}", json={'options': options})
        assert updated.is_success, updated.text
        changed = {**seed, 'options': options}
        assert updated.json()['preset'] == changed
        assert c.post(f"{path}/{other['id']}", json={'options': options}).status_code == 404
        assert c.post(f"{path}/{seed['id']}", json={'options': dict(options, context=0)}).status_code == 422
        copy = c.post(path, json={'name': 'Daily copy', 'options': options})
        assert copy.is_success, copy.text
        assert copy.json()['preset']['id'] != seed['id']
        duplicate = c.post(path, json={'name': 'daily COPY', 'options': dict(options, context=4096)})
        assert duplicate.status_code == 409
        assert c.post('/api/library/scan', json={}).is_success
        assert c.get(path).json()['presets'] == [changed, copy.json()['preset']]


def test_refresh_one_models_projectors_preserves_presets_and_does_not_scan_library(tmp_path):
    from lmdash.api import create_app
    from lmdash.library import Library
    from test_engine import fake_build
    from test_library import gguf

    root = tmp_path / 'models'
    library = Library(tmp_path / 'db', root)
    model = library.add(str(gguf(root / 'release' / 'model.gguf')))
    model_id = model['id']
    options = library.presets(model_id)[0]['options']
    library.save_preset(model_id, 'Custom', dict(options, context=2048))
    original = library.presets(model_id)
    projector = gguf(root / 'release' / 'mmproj-F16.gguf', arch='clip')
    gguf(root / 'unrelated' / 'new.gguf')
    backend = SimpleNamespace(library=library, engines=EngineCatalog(LlamaCpp(library, fake_build(tmp_path / 'llama-server'))))
    with TestClient(create_app(backend=backend, port=7878), base_url='http://localhost:7878',
                    headers={'X-LMDash-Request': '1'}) as c:
        assert c.post('/api/library/unknown/refresh', json={}).status_code == 404
        refreshed = c.post(f'/api/library/{model_id}/refresh', json={})
        assert refreshed.is_success, refreshed.text
        assert refreshed.json()['model']['projectors'] == [str(projector)]
        assert len(library.models()) == 1
        assert library.presets(model_id) == original
        preview = c.post('/api/preview', json={'model_id': model_id, 'options': dict(options, projector=str(projector))})
        assert preview.is_success, preview.text
        argv = preview.json()['argv']
        assert argv[argv.index('--mmproj') + 1] == str(projector)


def test_restored_gguf_is_rechecked_in_place_without_scanning_or_changing_presets(tmp_path):
    from lmdash.api import create_app
    from lmdash.library import Library
    from test_engine import fake_build
    from test_library import gguf

    root = tmp_path / 'models'
    library = Library(tmp_path / 'db', root, basic=True)
    file = gguf(root / 'model.gguf')
    model_id = library.add(str(file))['id']
    presets = library.presets(model_id)
    gguf(root / 'unrelated.gguf')
    backend = SimpleNamespace(library=library, root=root,
                              engines=EngineCatalog(LlamaCpp(library, fake_build(tmp_path / 'llama-server'))))
    saved = file.read_bytes()
    file.unlink()
    with TestClient(create_app(backend=backend, port=7878), base_url='http://localhost:7878',
                    headers={'X-LMDash-Request': '1'}) as c:
        def only_model():
            [model] = c.get('/api/library').json()['models']
            assert model['id'] == model_id
            return model

        missing = only_model()
        assert not missing['available'] and missing['file_issue'] == 'missing'
        endpoint = f'/api/library/{model_id}/refresh'
        failed = c.post(endpoint, json={})
        assert failed.status_code == 422
        assert 'restore' in failed.json()['detail'].lower()
        file.write_bytes(saved)
        changed = only_model()
        assert not changed['available'] and changed['file_issue'] == 'changed'
        assert only_model() == changed
        repaired = c.post(endpoint, json={})
        assert repaired.is_success, repaired.text
        assert only_model()['available']
        assert not only_model().get('file_issue')
        assert library.presets(model_id) == presets


def test_remove_gguf_stays_out_of_scans_until_explicitly_added_again(tmp_path):
    from lmdash.api import create_app
    from lmdash.library import Library
    from test_library import gguf

    root = tmp_path / 'models'
    db = tmp_path / 'db'
    library = Library(db, root)
    file = gguf(root / 'retired.gguf')
    model_id = library.add(str(file))['id']
    lib_bytes = file.read_bytes()
    options = library.presets(model_id)[0]['options']
    library.save_preset(model_id, 'My preset', dict(options, context=2048))
    original_presets = library.presets(model_id)
    other_id = library.add(str(gguf(root / 'other.gguf')))['id']
    backend = SimpleNamespace(library=library, root=root,
                              engines=EngineCatalog(LlamaCpp(library, None)))
    with TestClient(create_app(backend=backend, port=7878), base_url='http://localhost:7878',
                    headers={'X-LMDash-Request': '1'}) as c:
        response = c.post('/api/library/remove', json={'model_ids': [model_id]})
        assert response.is_success, response.text
        assert response.json() == {'removed': [model_id]}
        assert {m['id'] for m in c.get('/api/library').json()['models']} == {other_id}
        assert c.post(f'/api/library/{model_id}/refresh', json={}).status_code == 404
        assert c.get(f'/api/presets/{model_id}').status_code == 404
        reopened = Library(db, root)
        assert reopened.scan()['scanned'] == 1
        assert [m['id'] for m in reopened.models()] == [other_id]
        assert file.read_bytes() == lib_bytes
        assert c.post('/api/library/add', json={'path': str(file)}).json()['model']['id'] == model_id
        assert c.get(f'/api/presets/{model_id}').json()['presets'] == original_presets


def test_restore_can_use_removed_gguf_without_adding_it_back(tmp_path):
    from lmdash.api import create_app
    from lmdash.library import Library
    from test_engine import fake_build
    from test_library import gguf

    library = Library(tmp_path / 'db', None)
    file = gguf(tmp_path / 'previous.gguf')
    model_id = library.add(str(file))['id']
    configuration = {'model_id': model_id, 'options': library.presets(model_id)[0]['options']}

    def restore(run_id, build):
        assert run_id == 'failed-switch'
        spec = build(configuration, 8080)
        assert spec.argv[spec.argv.index('-m') + 1] == str(file)
        return {'run_id': 'restored-previous'}

    backend = SimpleNamespace(library=library, root=None, runs=SimpleNamespace(restore=restore),
                              engines=EngineCatalog(LlamaCpp(library, fake_build(tmp_path / 'llama-server'))))
    with TestClient(create_app(backend=backend, port=7878), base_url='http://localhost:7878',
                    headers={'X-LMDash-Request': '1'}) as c:
        assert c.post('/api/library/remove', json={'model_ids': [model_id]}).is_success
        assert c.post('/api/preview', json=configuration).status_code == 404
        response = c.post('/api/restore', json={'expected_run_id': 'failed-switch'})
        assert response.is_success, response.text
        assert response.json()['run_id'] == 'restored-previous'
        assert c.get('/api/library').json()['models'] == []


def test_remove_requires_known_gguf_ids_and_the_local_request_header(tmp_path):
    from lmdash.api import create_app
    from lmdash.library import Library
    from test_library import gguf

    library = Library(tmp_path / 'db', None)
    model_id = library.add(str(gguf(tmp_path / 'model.gguf')))['id']
    backend = SimpleNamespace(library=library)
    with TestClient(create_app(backend=backend, port=7878), base_url='http://localhost:7878') as c:
        path = '/api/library/remove'
        marker = {'X-LMDash-Request': '1'}
        assert c.post(path, json={'model_ids': [model_id]}).status_code == 403
        assert c.post(path, json={'model_ids': []}, headers=marker).status_code == 422
        assert c.post(path, json={'path': str(tmp_path)}, headers=marker).status_code == 422
        assert c.post(path, json={'model_ids': [model_id, 'strata:profile']}, headers=marker).status_code == 404
        assert [model['id'] for model in library.models()] == [model_id]


def test_local_only_and_no_cross_origin_actions():
    from lmdash.api import create_app

    app = create_app(backend=object(), port=7878)
    with TestClient(app, base_url="http://127.0.0.1:7878") as c:
        assert c.get("/api/health").json() == {"app": "lmdash", "status": "ok"}
        assert (
            c.get("/api/health", headers={"Host": "other.example:7878"}).status_code
            == 403
        )
        for headers in (
            {},
            {"X-LMDash-Request": "1", "Origin": "http://localhost:3333"},
        ):
            assert (
                c.post("/api/library/scan", json={}, headers=headers).status_code == 403
            )
        r = c.get("/api/health")
        assert r.headers["x-frame-options"] == "DENY"
