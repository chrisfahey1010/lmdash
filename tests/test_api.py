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
