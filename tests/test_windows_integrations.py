import sys

import pytest

from test_windows_observation import local, client_for, ok


@pytest.mark.parametrize('service,image,path,body', [
    ('comfyui', 'comfyui.exe', '/system_stats', {'system': {}, 'devices': []}),
    ('kokoro', 'kokoro_server.exe', '/health', {'status': 'ok', 'voice_default': 'fixture'}),
    ('parakeet', 'hermes_parakeet_server.exe', '/health', {'ok': True, 'model_dir': 'fixture'}),
])
def test_windows_integration_explicit_only(local, service, image, path, body):
    s = local
    if service == 'parakeet':
        body = {**body, 'pid': s.pid}
    s.image, s.body = image, body
    url = f'/api/setup/integrations/{service}/'
    req = {'port': s.port}
    original = s.profile.read_config()
    assert ok(s.client.post(url + 'test', json=req))['state'] == 'running'
    assert original == s.profile.read_config()
    row = ok(s.client.post(url + 'connect', json=req))
    assert row['mode'] == 'observed' and row['actions'] == [] and row['port'] == s.port
    assert row.get('url') == (f'http://127.0.0.1:{s.port}/' if service == 'comfyui' else None)
    assert ok(s.client.get('/api/status'))['services'] == [row]
    for action in ('start', 'stop'):
        denied = s.client.post(f'/api/services/{service}/{action}', json={'expected_action_token': 'forged'})
        assert denied.status_code == 409 and denied.json()['reason'] == 'observe_only'
    assert ok(s.client.post('/api/setup/test-connection', json=req))['reason'] == 'port_conflicts_with_config'
    assert s.backend.setup.integration_port_reserved(s.port)
    s.created += 1
    assert 'url' not in ok(s.client.get('/api/status'))['services'][0]
    with client_for(s.profile) as (client, backend):
        saved = ok(client.get('/api/status'))['services'][0]
        assert saved['reason'] == 'endpoint_configured_not_checked' and saved['port'] == s.port
        assert s.requests == [path, path]
        assert ok(client.post(url + 'test', json=req)) == row
        s.body = {**body, 'pid': 413} if service == 'parakeet' else {}
        assert ok(client.post(url + 'test', json=req))['reason'] == 'wrong_api'
        assert ok(client.get('/api/status'))['services'][0]['state'] != 'running'
        assert client.post(url + 'disconnect', json={'port': s.port - 1}).status_code == 409
        ok(client.post(url + 'disconnect', json=req))
        assert not ok(client.get('/api/status'))['services'] and not backend.setup.integration_port_reserved(s.port)
    assert s.requests == [path] * 4


def test_unknown_busy_and_reserved_are_not_contacted(local):
    s = local
    url = '/api/setup/integrations/comfyui/test'
    s.image = 'python.exe'
    req = {'port': s.port}
    assert ok(s.client.post(url, json=req))['reason'] == 'unidentified_listener'
    with s.backend.runs._reserve():
        assert ok(s.client.get('/api/status'))['services_status'] == 'busy'
        assert s.client.post(url, json=req).status_code == 409
    assert ok(s.client.post(url, json={'port': 8080}))['reason'] == 'port_conflicts_with_config'
    assert s.connections == 0


def test_script_identification_requires_a_real_entrypoint(tmp_path, monkeypatch):
    from contextlib import nullcontext
    from lmdash import windows_observation as obs
    from lmdash import windows_profile as fs
    root = tmp_path / 'ComfyUI'
    root.mkdir()
    def existing(path):
        from pathlib import Path
        path = Path(path)
        if not path.exists():
            raise FileNotFoundError()
        return nullcontext(path)
    monkeypatch.setattr(fs, 'hold_local_file', existing)
    monkeypatch.setattr(fs, 'hold_local_directory', existing)
    script = root / 'main.py'
    script.touch()
    with pytest.raises(OSError):
        obs.script_service(['python.exe', str(script)])
    (root / 'server.py').touch()
    (root / 'comfy').mkdir()
    assert obs.script_service(['python.exe', '-s', str(script)]) == 'comfyui'
    assert obs.script_service(['python.exe', '-c', str(script)]) is None
    assert obs.script_service(['python.exe', 'main.py']) is None


def test_authorized_portable_job_rejects_drift_and_stops_only_its_own_worker(tmp_path, monkeypatch):
    from contextlib import contextmanager
    from pathlib import Path
    from lmdash import windows_profile as fs, windows_process as process
    from lmdash.windows_runtime import WindowsConfig
    from test_windows_runtime import _portable_profile, _portable_path
    from test_windows_cpu_starter import Worker, PORT, free_port, port_available

    root = tmp_path / 'Portable λ'
    main = root / 'ComfyUI' / 'main.py'
    python = root / 'python_embeded' / 'python.exe'
    for file in (main, python, main.with_name('server.py')):
        file.parent.mkdir(exist_ok=True, parents=True)
        file.write_bytes(b'trusted fixture')
    port = free_port()
    launches = []

    @contextmanager
    def hold(path):
        info = Path(path).stat()
        yield Path(path), (info.st_ino, info.st_mtime_ns)

    def spawn(argv, cwd):
        assert argv[:3] == (str(python), '-s', str(main)) and cwd == python.parent
        assert argv[argv.index('--listen') + 1] == '127.0.0.1'
        assert argv[argv.index('--port') + 1] == str(port)
        assert '--disable-all-custom-nodes' in argv
        launches.append(Worker(port))
        if len(launches) == 2:
            launches[-1].listener_owned = False  # simulate a slow first bind
        return launches[-1]

    monkeypatch.setattr(fs, 'hold_local_file_identity', hold)
    monkeypatch.setattr(fs, 'validate_profile_path', _portable_path)
    monkeypatch.setattr(process, 'port_available', port_available)
    monkeypatch.setattr(process, 'launch', spawn)
    monkeypatch.setattr(process, '_start', lambda *a: pytest.fail('Use the owned launcher with drained stdio.'))
    with _portable_profile(tmp_path / 'profile') as profile:
        config = WindowsConfig(profile, PORT)
        before = profile.read_config()
        plan = config.comfyui(str(root), port, None)
        assert before == profile.read_config() and not launches
        config.comfyui(str(root), port, plan['review_id'])
        with client_for(profile) as (client, backend):
            def row():
                return ok(client.get('/api/status'))['services'][0]

            def control(action, token):
                return client.post('/api/services/comfyui/' + action, json={'expected_action_token': token})

            service = backend.runs.comfy
            backend.runs.comfy = None
            assert row()['mode'] == 'managed' and not row()['actions']
            backend.runs.comfy = service
            start = row()
            assert start['actions'] == ['start'] and not launches
            assert control('start', 'forged').status_code == 409
            assert client.post('/api/setup/integrations/comfyui/disconnect', json={'port': port}).status_code == 409
            other = Worker(port)
            try:
                assert control('start', start['action_token']).status_code == 409
                assert other.alive() and not launches and not other.requests
            finally:
                other.stop()
            ok(control('start', row()['action_token']))
            running = row()
            assert running['state'] == 'running' and running['actions'] == ['stop']
            assert control('stop', start['action_token']).status_code == 409
            assert launches[0].alive() and not launches[0].requests
            ok(control('stop', running['action_token']))
            assert not launches[0].alive() and port_available(port)
            old = row()['action_token']
            replacement = main.with_suffix('.new')
            replacement.write_bytes(b'changed fixture')
            replacement.replace(main)
            assert control('start', old).status_code == 409
            assert control('start', row()['action_token']).status_code == 409
            main.write_bytes(b'trusted fixture')
            ok(control('start', row()['action_token']))
            assert control('stop', running['action_token']).status_code == 409
            worker = launches[-1]
            assert row()['state'] == 'loading'
            service.deadline = 0
            failed = row()
            assert failed['state'] == 'failed' and 'url' not in failed
            worker.listener_owned = True
            assert row()['state'] == 'failed'  # a late bind must not resurrect a timed-out invocation
            with monkeypatch.context() as patch:
                def timeout():
                    raise TimeoutError('fixture Job still active')
                patch.setattr(worker, 'stop', timeout)
                assert control('stop', failed['action_token']).status_code == 409
                assert row()['action_token'] == failed['action_token'] and service.held is not None
            ok(control('stop', failed['action_token']))
            assert not worker.alive() and service.held is None and port_available(port)
            ok(control('start', row()['action_token']))
            launches[-1].stop()
            failed = row()
            assert failed['state'] == 'failed' and failed['actions'] == ['stop']
            ok(control('stop', failed['action_token']))
            ok(control('start', row()['action_token']))
        assert not launches[-1].alive() and port_available(port)
        with client_for(profile) as (client, _):
            assert ok(client.get('/api/status'))['services'][0]['actions'] == ['start']
        assert len(launches) == 4


@pytest.mark.skipif(sys.platform != 'win32', reason='native Windows NTFS, TCP and Job lifecycle')
def test_native_portable_job_stop_and_quit(tmp_path):
    """Use the test interpreter, not a real ComfyUI installation or an external service."""
    from pathlib import Path
    from shutil import copyfile
    from lmdash.windows_process import port_available
    from lmdash.windows_profile import open_profile
    from lmdash.windows_runtime import WindowsConfig
    from test_windows_cpu_starter import PORT, free_port
    from test_windows_real_starter import assert_settled, poll, track_listener
    from test_windows_runtime import _foreign_listener

    root = tmp_path / 'Portable λ'
    embedded, app = root / 'python_embeded', root / 'ComfyUI'
    embedded.mkdir(parents=True)
    app.mkdir()
    base = Path(sys.base_prefix)
    runtime = f'python{sys.version_info.major}{sys.version_info.minor}'
    copyfile(sys._base_executable, embedded / 'python.exe')
    copyfile(base / (runtime + '.dll'), embedded / (runtime + '.dll'))
    for dll in base.glob('vcruntime*.dll'):
        copyfile(dll, embedded / dll.name)
    (embedded / (runtime + '._pth')).write_text(
        f"{base / 'Lib'}\n{base / 'DLLs'}\n", encoding='utf-8')
    (app / 'server.py').write_text('# fixture', encoding='utf-8')
    (app / 'main.py').write_text("""import socket, sys, time
assert '--disable-all-custom-nodes' in sys.argv
host = sys.argv[sys.argv.index('--listen') + 1]
assert host == '127.0.0.1'
with socket.socket() as listener:
    listener.bind((host, int(sys.argv[sys.argv.index('--port') + 1])))
    listener.listen()
    time.sleep(90)
""", encoding='utf-8')
    profile_path = tmp_path / 'Job profile'
    port = free_port()
    with open_profile(profile_path) as profile:
        plan = WindowsConfig(profile, PORT).comfyui(str(root), port, None)
    with open_profile(profile_path) as profile:
        WindowsConfig(profile, PORT).comfyui(str(root), port, plan['review_id'])
    with _foreign_listener() as (foreign, accepted), open_profile(profile_path) as profile:
        for action in ('stop', 'quit'):
            with client_for(profile) as (client, backend):
                def current():
                    return ok(client.get('/api/status'))['services'][0]

                def control(verb, token):
                    return ok(client.post('/api/services/comfyui/' + verb, json={'expected_action_token': token}))

                start = current()
                assert start['actions'] == ['start'] and start['port'] == port
                control('start', start['action_token'])
                row = poll(current, lambda r: r['state'] != 'loading', 20)
                assert row['state'] == 'running' and row['actions'] == ['stop']
                assert backend.runs.comfy.process.owns_listener(port)
                with track_listener(port) as tracked:
                    if action == 'stop':
                        assert control('stop', row['action_token'])['state'] == 'stopped'
                    else:
                        backend.runs.close()
                    assert_settled(port, tracked)
            assert port_available(port) and not port_available(foreign) and not accepted
